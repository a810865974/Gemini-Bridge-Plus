"""Stateless pre-flight guardrails for multi-engine workspace delegation (`agent_delegate`).

Zero external dependencies, zero LLM tokens:
- Asymmetric baselines for Codex vs AGY.
- 4-tier dynamic water-pressure valve driven by latest real 5h quota (`codex5h` / `agy5h`).
- Effective file set resolution with prompt path extraction & 0-token `suggested_batches`.
- Smart session-reuse seal with `handoff_digest` (protects AGY hot cache, blocks dirty Codex prefixes).
- Automatic symbol-outline injection for unanchored large files (>300 lines, capped at 2500 chars).
- 1-line `[PILOT_GUARD | ...]` control-plane watermark.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import Any

from .prompt_hygiene import (
    _REPO_MAP_CODE_EXTS,
    _extract_python_symbols,
    _extract_regex_symbols,
)

# ---------------------------------------------------------------------------
# Constants & Baselines
# ---------------------------------------------------------------------------

LARGE_FILE_MIN_LINES = 300
AUTO_OUTLINE_MAX_CHARS = 2500
AUTO_OUTLINE_MAX_FILE_BYTES = 512_000
HANDOFF_DIGEST_MAX_CHARS = 1500
SESSION_READ_FILES_CAP = 50
FALLBACK_HEAVY_TURNS = 4
HIGH_EFFORTS = frozenset({"high", "xhigh", "max", "ultra"})

_KNOWN_PATH_EXTS = frozenset({
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".html", ".htm", ".css", ".scss", ".less", ".vue", ".svelte",
    ".json", ".yaml", ".yml", ".toml", ".md", ".txt", ".sql",
    ".go", ".rs", ".java", ".kt", ".cs", ".cpp", ".c", ".h", ".hpp",
    ".sh", ".ps1", ".bat", ".cmd", ".xml", ".ini", ".cfg",
    ".prisma", ".proto", ".gd", ".tscn",
})

_PROMPT_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_@:/\\-])"
    r"([A-Za-z0-9_.-]+(?:[/\\][A-Za-z0-9_.-]+)*\.[A-Za-z][A-Za-z0-9]{0,7})"
    r"(?![A-Za-z0-9_])"
)
_URL_PREFIX_RE = re.compile(r"https?://\S+", re.IGNORECASE)


@dataclass(frozen=True)
class EngineWaterPolicy:
    engine: str
    tier: str  # "abundant" | "caution" | "survival" | "redline"
    remaining_5h: int | None
    max_files: int
    max_live_input_tokens: int
    cum_delta_5h_seal: float
    single_delta_5h_seal: float
    clamp_high_to_medium: bool
    high_effort_max_files: int | None


@dataclass
class DelegateGuardDecision:
    effort: str
    effective_files: list[str]
    notes: list[str] = field(default_factory=list)
    auto_outline_block: str = ""
    policy: EngineWaterPolicy | None = None
    normalized_plan: list[dict[str, Any]] = field(default_factory=list)


def resolve_engine_water_policy(engine: str, remaining_5h: int | float | None) -> EngineWaterPolicy:
    """Compute effective thresholds for `engine` under the 4-tier quota water-pressure valve."""
    eng = str(engine or "codex").strip().lower()
    rem: int | None = None
    if isinstance(remaining_5h, (int, float)) and not isinstance(remaining_5h, bool):
        rem = max(0, min(100, int(round(float(remaining_5h)))))

    if rem is None or rem > 55:
        tier = "abundant"
    elif rem >= 30:
        tier = "caution"
    elif rem >= 15:
        tier = "survival"
    else:
        tier = "redline"

    if eng == "agy":
        if tier == "abundant":
            return EngineWaterPolicy("agy", tier, rem, 12, 160_000, 10.0, 8.0, False, None)
        if tier == "caution":
            return EngineWaterPolicy("agy", tier, rem, 10, 160_000, 8.0, 8.0, False, None)
        if tier == "survival":
            return EngineWaterPolicy("agy", tier, rem, 6, 160_000, 5.0, 8.0, False, None)
        return EngineWaterPolicy("agy", tier, rem, 2, 160_000, 5.0, 8.0, False, None)

    # Default: codex
    if tier == "abundant":
        return EngineWaterPolicy("codex", tier, rem, 6, 80_000, 6.0, 8.0, False, 4)
    if tier == "caution":
        return EngineWaterPolicy("codex", tier, rem, 4, 80_000, 4.0, 8.0, True, 4)
    if tier == "survival":
        return EngineWaterPolicy("codex", tier, rem, 3, 40_000, 2.0, 8.0, True, 4)
    return EngineWaterPolicy("codex", tier, rem, 2, 40_000, 2.0, 8.0, True, 4)


# ---------------------------------------------------------------------------
# Path Normalization, Prompt Extraction & 0-Token Batching
# ---------------------------------------------------------------------------

def _normalize_repo_rel_path(raw: str, project_root: Path | None) -> str | None:
    s = str(raw or "").strip().strip("`'\"()[]<>,;:")
    if not s or "://" in s:
        return None
    s = s.replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    if not s:
        return None
    if project_root is None:
        return s
    try:
        root = project_root.resolve()
        p = Path(s)
        cand = p.resolve() if p.is_absolute() else (root / p).resolve()
        if not cand.is_relative_to(root):
            return None
        rel = cand.relative_to(root).as_posix()
        return rel if rel and rel != "." else None
    except (OSError, RuntimeError, ValueError):
        return None


def _dedup_paths(paths: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for p in paths:
        key = p.lower()
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def extract_verified_repo_paths(prompt: str, project_root: Path | None) -> list[str]:
    """Extract candidate file paths from prompt and keep only real repo files or valid new-file targets."""
    if not prompt or project_root is None:
        return []
    try:
        root = project_root.resolve()
        if not root.is_dir():
            return []
    except OSError:
        return []

    cleaned = _URL_PREFIX_RE.sub(" ", str(prompt))
    found: list[str] = []
    for m in _PROMPT_PATH_RE.finditer(cleaned):
        raw = m.group(1).strip(".")
        if not raw:
            continue
        ext = Path(raw).suffix.lower()
        if ext not in _KNOWN_PATH_EXTS:
            continue
        rel = _normalize_repo_rel_path(raw, root)
        if not rel:
            continue
        cand = root / rel
        try:
            if cand.is_file() or ("/" in rel and cand.parent.is_dir()):
                found.append(rel)
        except OSError:
            continue
    return _dedup_paths(found)


def resolve_effective_files(
    *,
    prompt: str,
    project_root: Path | None,
    target_files: list[str] | None,
    anchors: list[dict[str, Any]] | None,
) -> list[str]:
    """Build deduplicated effective file list; falls back to prompt extraction when target_files is empty."""
    norm_targets: list[str] = []
    for raw in target_files or ():
        rel = _normalize_repo_rel_path(str(raw or ""), project_root)
        if rel:
            norm_targets.append(rel)

    norm_anchors: list[str] = []
    for a in anchors or ():
        if isinstance(a, dict) and a.get("path"):
            rel = _normalize_repo_rel_path(str(a.get("path") or ""), project_root)
            if rel:
                norm_anchors.append(rel)

    if norm_targets:
        return _dedup_paths(norm_targets + norm_anchors)
    prompt_paths = extract_verified_repo_paths(prompt, project_root)
    return _dedup_paths(norm_anchors + prompt_paths)


def _classify_batch_group(rel_path: str) -> str:
    low = rel_path.lower()
    name = low.rsplit("/", 1)[-1]
    if "/tests/" in f"/{low}" or "/test/" in f"/{low}" or name.startswith("test_") or ".test." in name or ".spec." in name:
        return "tests"
    ext = Path(name).suffix.lower()
    if (
        low.startswith(("desktop_ui", "extension/", "frontend/", "web/", "ui/"))
        or ext in {".html", ".htm", ".css", ".scss", ".less", ".vue", ".svelte", ".jsx", ".tsx"}
    ):
        return "frontend"
    if low.startswith("backend/") or ext in {".py", ".go", ".rs", ".java", ".sql"}:
        parts = rel_path.split("/")
        if len(parts) >= 3:
            return f"{parts[0]}/{parts[1]}"
        return "backend"
    parts = rel_path.split("/")
    return parts[0] if len(parts) > 1 else "root"


def build_suggested_batches(files: list[str], max_batch_size: int) -> list[dict[str, Any]]:
    """Group files by directory/role into 0-token suggested batches each <= max_batch_size."""
    cap = max(1, int(max_batch_size))
    buckets: dict[str, list[str]] = {}
    for f in files:
        grp = _classify_batch_group(f)
        buckets.setdefault(grp, []).append(f)

    batches: list[dict[str, Any]] = []
    idx = 1
    for grp, members in buckets.items():
        for i in range(0, len(members), cap):
            batches.append({
                "batch": idx,
                "group": grp,
                "files": members[i : i + cap],
            })
            idx += 1
    return batches


# ---------------------------------------------------------------------------
# Auto-Outline Injection for Unanchored Large Files
# ---------------------------------------------------------------------------

def build_auto_outline_for_large_files(
    *,
    effective_files: list[str],
    anchors: list[dict[str, Any]] | None,
    project_root: Path | None,
    min_lines: int = LARGE_FILE_MIN_LINES,
    max_chars: int = AUTO_OUTLINE_MAX_CHARS,
) -> tuple[str, list[str]]:
    """Extract compact symbol outlines for existing unanchored code files > min_lines (0 tokens)."""
    if not effective_files or project_root is None:
        return "", []
    try:
        root = project_root.resolve()
        if not root.is_dir():
            return "", []
    except OSError:
        return "", []

    anchored: set[str] = set()
    for a in anchors or ():
        if isinstance(a, dict) and a.get("path"):
            rel = _normalize_repo_rel_path(str(a.get("path") or ""), root)
            if rel:
                anchored.add(rel.lower())

    header = (
        "- Auto-extracted outlines for unanchored large files "
        f"(>{min_lines} lines; jump directly to matched lines instead of dumping whole files):"
    )
    lines: list[str] = [header]
    used = len(header)
    outlined_files: list[str] = []

    for rel in effective_files:
        if rel.lower() in anchored:
            continue
        fp = root / rel
        try:
            if not fp.is_file():
                continue
            ext = fp.suffix.lower()
            if ext not in _REPO_MAP_CODE_EXTS:
                continue
            st = fp.stat()
            if st.st_size <= 0 or st.st_size > AUTO_OUTLINE_MAX_FILE_BYTES:
                continue
            text = fp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        line_count = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
        if line_count <= min_lines:
            continue

        syms = (
            _extract_python_symbols(text, max_syms=12)
            if ext == ".py"
            else _extract_regex_symbols(text, ext, max_syms=12)
        )
        if not syms:
            continue

        entry = f"  - {rel} ({line_count}L): {', '.join(syms)}"
        if used + 1 + len(entry) > max_chars:
            remaining = max_chars - used - 1
            if remaining >= 48:
                lines.append(entry[: remaining - 3].rstrip() + "...")
                outlined_files.append(rel)
            break
        lines.append(entry)
        used += 1 + len(entry)
        outlined_files.append(rel)

    if not outlined_files:
        return "", []
    block = "\n".join(lines)
    if len(block) > max_chars:
        block = block[: max_chars - 3].rstrip() + "..."
    return block, outlined_files


# ---------------------------------------------------------------------------
# Session Telemetry Helpers & Handoff Digest
# ---------------------------------------------------------------------------

def _session_last_turn_input_tokens(prev_sess: dict[str, Any], engine: str) -> int:
    direct = prev_sess.get("lastTurnInputTokens")
    if isinstance(direct, (int, float)) and not isinstance(direct, bool) and direct > 0:
        return int(direct)
    last_usage = prev_sess.get("lastUsage")
    if isinstance(last_usage, dict):
        inp = int(last_usage.get("inputTokens") or 0)
        cached = int(last_usage.get("cachedInputTokens") or 0)
        if engine == "agy":
            return inp + cached
        return inp or int(last_usage.get("totalTokens") or 0)
    return 0


def _build_handoff_digest(prev_sess: dict[str, Any], max_chars: int = HANDOFF_DIGEST_MAX_CHARS) -> str:
    raw_digest = str(prev_sess.get("lastDigest") or "").strip()
    read_files = [str(p).strip() for p in (prev_sess.get("readFiles") or []) if str(p).strip()]
    parts: list[str] = []
    if read_files:
        shown = ", ".join(read_files[:12])
        extra = f" (+{len(read_files) - 12})" if len(read_files) > 12 else ""
        parts.append(f"前序涉及文件: {shown}{extra}")
    if raw_digest:
        budget = max(200, max_chars - sum(len(p) + 2 for p in parts))
        excerpt = raw_digest if len(raw_digest) <= budget else raw_digest[: budget - 3].rstrip() + "..."
        parts.append(excerpt)
    return "\n".join(parts)[:max_chars]


# ---------------------------------------------------------------------------
# Structured Execution Plan Validation (Anti-Pseudo-Coupling)
# ---------------------------------------------------------------------------

_EXEC_PLAN_MAX_PHASES = 3
_EXEC_PLAN_MAX_FILES_PER_PHASE = 6
_NO_DEP_TOKENS = frozenset({"", "none", "null", "n/a", "na", "无", "independent", "独立", "-"})


def _file_stem_core(rel_path: str) -> str:
    name = rel_path.lower().rsplit("/", 1)[-1]
    stem = name.rsplit(".", 1)[0] if "." in name else name
    for prefix in ("test_",):
        if stem.startswith(prefix):
            stem = stem[len(prefix):]
    for suffix in (".test", ".spec", "_test", "_spec"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
    return stem


def _dir_prefixes(rel_path: str) -> set[str]:
    parts = [p for p in rel_path.lower().split("/")[:-1] if p]
    out: set[str] = set()
    cur = ""
    for part in parts:
        cur = f"{cur}/{part}" if cur else part
        out.add(cur)
    return out


def validate_execution_plan(
    execution_plan: Any,
    *,
    project_root: Path | None = None,
) -> list[dict[str, Any]]:
    """0-Token structural & coupling validation for multi-phase `execution_plan`."""
    if not isinstance(execution_plan, list) or not execution_plan:
        raise ValueError(
            "[Delegate Guard] `execution_plan` 不能为空；请提供 1–3 个阶段，每阶段包含 `files`（1–6 个）与 `intent`。"
        )
    if len(execution_plan) > _EXEC_PLAN_MAX_PHASES:
        raise ValueError(
            f"[Delegate Guard] `execution_plan` 总阶段数（{len(execution_plan)}）超过上限 {_EXEC_PLAN_MAX_PHASES}；"
            "请先只派发前序阶段。"
        )

    normalized: list[dict[str, Any]] = []
    prior_phase_tokens: set[str] = set()
    prior_files: list[str] = []
    prior_dirs: set[str] = set()
    prior_stems: set[str] = set()

    for idx, raw_phase in enumerate(execution_plan):
        phase_num = idx + 1
        if not isinstance(raw_phase, dict):
            raise ValueError(f"[Delegate Guard] `execution_plan` 第 {phase_num} 阶段必须为对象。")

        raw_files = raw_phase.get("files")
        if not isinstance(raw_files, list) or not raw_files:
            raise ValueError(f"[Delegate Guard] `execution_plan` 第 {phase_num} 阶段缺少非空 `files` 列表。")
        phase_files: list[str] = []
        for rf in raw_files:
            rel = _normalize_repo_rel_path(str(rf or ""), project_root)
            if rel:
                phase_files.append(rel)
        phase_files = _dedup_paths(phase_files)
        if not phase_files:
            raise ValueError(f"[Delegate Guard] `execution_plan` 第 {phase_num} 阶段 `files` 中无有效仓库路径。")
        if len(phase_files) > _EXEC_PLAN_MAX_FILES_PER_PHASE:
            raise ValueError(
                f"[Delegate Guard] `execution_plan` 第 {phase_num} 阶段包含 {len(phase_files)} 个文件，"
                f"超过单阶段上限 {_EXEC_PLAN_MAX_FILES_PER_PHASE}；请继续拆分。"
            )

        intent = str(raw_phase.get("intent") or raw_phase.get("summary") or "").strip()
        if not intent:
            raise ValueError(f"[Delegate Guard] `execution_plan` 第 {phase_num} 阶段缺少 `intent`/`summary`。")

        phase_id = str(raw_phase.get("id") or raw_phase.get("name") or f"phase_{phase_num}").strip()

        raw_deps = raw_phase.get("depends_on")
        deps_list: list[str] = []
        if isinstance(raw_deps, (str, int)):
            s = str(raw_deps).strip()
            if s:
                deps_list = [s]
        elif isinstance(raw_deps, list):
            deps_list = [str(x).strip() for x in raw_deps if str(x or "").strip()]

        if idx >= 1:
            clean_deps = [d for d in deps_list if d.lower() not in _NO_DEP_TOKENS]
            if not clean_deps:
                raise ValueError(
                    f"[Delegate Guard] 检测到伪耦合多需求打包：`execution_plan` 第 {phase_num} 阶段未声明有效 `depends_on`。"
                    "若各阶段彼此独立，请勿合并派发，先只执行 Phase 1。"
                )

            prior_files_lower = {f.lower() for f in prior_files}
            valid_dep_ref = False
            explicit_file_or_stem_ref = False
            for d in clean_deps:
                dl = d.lower().replace("\\", "/")
                if dl in prior_phase_tokens:
                    valid_dep_ref = True
                if dl in prior_files_lower or any(pf.endswith("/" + dl) or pf == dl for pf in prior_files_lower):
                    valid_dep_ref = True
                    explicit_file_or_stem_ref = True
                elif any(len(st) >= 3 and st in dl for st in prior_stems):
                    valid_dep_ref = True
                    explicit_file_or_stem_ref = True

            if not valid_dep_ref:
                raise ValueError(
                    f"[Delegate Guard] `execution_plan` 第 {phase_num} 阶段的 `depends_on`（{clean_deps}）"
                    "未指向任何前序阶段或前序文件，判定为伪耦合打包；请先只派发 Phase 1。"
                )

            cur_dirs: set[str] = set()
            cur_stems: set[str] = set()
            for pf in phase_files:
                cur_dirs.update(_dir_prefixes(pf))
                st = _file_stem_core(pf)
                if len(st) >= 3:
                    cur_stems.add(st)

            has_file_overlap = bool({f.lower() for f in phase_files} & prior_files_lower)
            has_dir_coupling = bool(cur_dirs & prior_dirs)
            has_stem_coupling = bool(cur_stems & prior_stems)

            if not (has_file_overlap or has_dir_coupling or has_stem_coupling or explicit_file_or_stem_ref):
                raise ValueError(
                    f"[Delegate Guard] 检测到伪耦合多需求打包：`execution_plan` 第 {phase_num} 阶段（{', '.join(phase_files[:4])}）"
                    "与前序阶段既无共同目录/模块也无显式文件/符号依赖关联；请拆分为独立派发，先只执行 Phase 1。"
                )
            deps_list = clean_deps

        normalized.append({
            "phase": phase_num,
            "id": phase_id,
            "intent": intent,
            "files": phase_files,
            "depends_on": deps_list,
        })

        prior_phase_tokens.update({
            str(phase_num),
            f"phase_{phase_num}",
            f"phase {phase_num}",
            f"phase-{phase_num}",
            f"p{phase_num}",
            phase_id.lower(),
        })
        prior_files.extend(phase_files)
        for pf in phase_files:
            prior_dirs.update(_dir_prefixes(pf))
            st = _file_stem_core(pf)
            if len(st) >= 3:
                prior_stems.add(st)

    return normalized


# ---------------------------------------------------------------------------
# Main Guardrail Evaluator
# ---------------------------------------------------------------------------

def evaluate_delegate_guard(
    *,
    engine: str,
    prompt: str,
    project_root: Path | None,
    target_files: list[str] | None,
    anchors: list[dict[str, Any]] | None,
    effort: str,
    effort_policy: str,
    prev_sess: dict[str, Any] | None,
    effective_conv_id: str,
    quotas_5h: dict[str, int | None] | None = None,
    enabled_engines: dict[str, bool] | None = None,
    execution_plan: list[dict[str, Any]] | None = None,
) -> DelegateGuardDecision:
    """Evaluate all delegate guardrails. Raises ValueError on hard-block."""
    eng = str(engine or "codex").strip().lower()
    other_eng = "agy" if eng == "codex" else "codex"
    qmap = quotas_5h or {}
    emap = enabled_engines or {"codex": True, "agy": True}

    policy = resolve_engine_water_policy(eng, qmap.get(eng))
    effective_files = resolve_effective_files(
        prompt=prompt,
        project_root=project_root,
        target_files=target_files,
        anchors=anchors,
    )
    eff = str(effort or "medium").strip().lower()
    epolicy = str(effort_policy or "auto").strip().lower()
    notes: list[str] = []
    normalized_plan: list[dict[str, Any]] = []

    if execution_plan is not None and policy.tier != "redline":
        normalized_plan = validate_execution_plan(execution_plan, project_root=project_root)
        plan_files = _dedup_paths([f for ph in normalized_plan for f in ph["files"]])
        if plan_files:
            effective_files = _dedup_paths(effective_files + plan_files)

    # 1. File count hard guardrail (bypassed only via validated execution_plan outside redline)
    if len(effective_files) > policy.max_files:
        if normalized_plan and policy.tier != "redline":
            notes.append(
                f"已通过 `execution_plan` 强耦合分阶段校验（共 {len(normalized_plan)} 阶段，{len(effective_files)} 文件），"
                "将由服务端串行分阶段执行并启用中途油表闸门。"
            )
        else:
            batches = build_suggested_batches(effective_files, policy.max_files)
            batches_json = json.dumps(batches, ensure_ascii=False)
            quota_hint = f"{policy.remaining_5h}%" if policy.remaining_5h is not None else "未知(按丰水期)"
            switch_hint = ""
            if policy.tier == "redline" and emap.get(other_eng, True):
                other_q = qmap.get(other_eng)
                if other_q is None or other_q >= 30:
                    other_q_str = f"{other_q}%" if other_q is not None else "丰水"
                    switch_hint = f" 当前 {eng} 已进入红线期（5h 剩余 {quota_hint}），建议直接改派 {other_eng}（5h 剩余 {other_q_str}）。"
            plan_hint = (
                ""
                if policy.tier == "redline"
                else "\n若确为强耦合跨文件改动，可提供分阶段 `execution_plan`（每段 1–6 文件并从第 2 阶段起标明 `depends_on`）。"
            )
            raise ValueError(
                f"[Delegate Guard] {eng} 当前处于「{policy.tier}」水位（5h 剩余 {quota_hint}），"
                f"单轮写盘上限为 {policy.max_files} 个文件，本次涉及 {len(effective_files)} 个文件，已本地拦截（0 Token）。"
                f"{switch_hint}\n"
                f"请先只派发 Batch 1（不要重试全部文件），建议拆批如下：\n"
                f"suggested_batches={batches_json}{plan_hint}"
            )

    # 2. Smart session reuse gate (only when resuming an existing session)
    if effective_conv_id and isinstance(prev_sess, dict):
        last_input = _session_last_turn_input_tokens(prev_sess, eng)
        cum_delta = float(prev_sess.get("cumDelta5h") or 0.0)
        last_delta = float(prev_sess.get("lastDelta5h") or 0.0)
        turn_count = int(prev_sess.get("turnCount") or 0)
        read_files = [
            str(p).replace("\\", "/").strip()
            for p in (prev_sess.get("readFiles") or [])
            if str(p).strip()
        ]

        reasons: list[str] = []
        has_telemetry = (last_input > 0) or (cum_delta > 0.0) or (last_delta > 0.0)
        if last_input > policy.max_live_input_tokens:
            reasons.append(f"活前缀已达 {last_input:,} tokens（{eng} 上限 {policy.max_live_input_tokens:,}）")
        if cum_delta >= policy.cum_delta_5h_seal:
            reasons.append(f"会话累计掉血 {cum_delta:.1f}%（{eng} 封存线 {policy.cum_delta_5h_seal:.1f}%）")
        if last_delta >= policy.single_delta_5h_seal:
            reasons.append(f"上轮单次异常掉血 {last_delta:.1f}%（封存线 {policy.single_delta_5h_seal:.1f}%）")
        if not has_telemetry and turn_count >= FALLBACK_HEAVY_TURNS:
            reasons.append(f"历史会话轮次已达 {turn_count} 轮（无遥测兜底封存）")

        if read_files and effective_files and len(effective_files) >= 3:
            prev_set = {p.lower() for p in read_files}
            cur_set = {p.lower() for p in effective_files}
            if prev_set.isdisjoint(cur_set):
                reasons.append(f"本次目标文件（{len(effective_files)} 个）与前序会话已读文件交集为 0")

        is_micro_fix = len(effective_files) <= 2 and eff in ("low", "medium")
        if reasons:
            if is_micro_fix:
                notes.append(f"复用重会话执行微修（{'；'.join(reasons)}），后续非微修任务请不传 conversation_id 新开会话。")
            else:
                handoff = _build_handoff_digest(prev_sess, max_chars=HANDOFF_DIGEST_MAX_CHARS)
                handoff_block = f"\nhandoff_digest:\n{handoff}" if handoff else ""
                raise ValueError(
                    f"[Delegate Guard] 会话 {effective_conv_id} 已触发封存门禁（{'；'.join(reasons)}），"
                    f"继续复用做多文件/高档编辑会按工具调用次数倍增输入消耗，已本地拦截（0 Token）。\n"
                    f"请不传 conversation_id 新开会话，并将已确认结论与 anchors 写入 prompt。{handoff_block}"
                )

    # 3. Effort auto-clamping (Codex high+ -> medium under caution/survival/redline or >4 files or <50% quota)
    if eng == "codex" and epolicy == "auto" and eff in HIGH_EFFORTS:
        should_clamp = False
        clamp_reason = ""
        if policy.clamp_high_to_medium:
            should_clamp = True
            clamp_reason = f"codex5h={policy.remaining_5h}% ({policy.tier})"
        elif policy.remaining_5h is not None and policy.remaining_5h < 50:
            should_clamp = True
            clamp_reason = f"codex5h={policy.remaining_5h}% (<50%)"
        elif policy.high_effort_max_files is not None and len(effective_files) > policy.high_effort_max_files:
            should_clamp = True
            clamp_reason = f"文件数={len(effective_files)} (>4)"
        if should_clamp:
            old_eff = eff
            eff = "medium"
            notes.append(
                f"已自动将 Codex effort 从 {old_eff} 钳位为 medium（触发条件：{clamp_reason}），以防长链推理失控。"
            )

    # 4. Auto-inject symbol outlines for unanchored large files (>300 lines, capped at 2500 chars)
    auto_outline_block, outlined_files = build_auto_outline_for_large_files(
        effective_files=effective_files,
        anchors=anchors,
        project_root=project_root,
    )
    if outlined_files:
        notes.append(
            f"已自动为 {len(outlined_files)} 个未锚定大文件（>{LARGE_FILE_MIN_LINES}行）注入符号大纲，下次可直接传 anchors 进一步省 Token。"
        )

    return DelegateGuardDecision(
        effort=eff,
        effective_files=effective_files,
        notes=notes,
        auto_outline_block=auto_outline_block,
        policy=policy,
        normalized_plan=normalized_plan,
    )


# ---------------------------------------------------------------------------
# Stateless Control-Plane Watermark
# ---------------------------------------------------------------------------

def format_pilot_guard_watermark(
    *,
    codex_5h: int | float | None = None,
    agy_5h: int | float | None = None,
    codex_enabled: bool = True,
    agy_enabled: bool = True,
) -> str:
    """Return a compact 1-line real-time guardrail watermark (~30-40 tokens)."""
    segments: list[str] = []
    if codex_enabled:
        cp = resolve_engine_water_policy("codex", codex_5h)
        q_str = f"{cp.remaining_5h}%" if cp.remaining_5h is not None else "?"
        if cp.tier == "redline":
            tag = f"<={cp.max_files}f, REDLINE"
        elif cp.clamp_high_to_medium:
            tag = f"<={cp.max_files}f, med"
        else:
            tag = f"<={cp.max_files}f, hi<=4f"
        segments.append(f"codex5h={q_str} ({tag})")

    if agy_enabled:
        ap = resolve_engine_water_policy("agy", agy_5h)
        q_str = f"{ap.remaining_5h}%" if ap.remaining_5h is not None else "?"
        if ap.tier == "redline":
            tag = f"<={ap.max_files}f, REDLINE"
        else:
            tag = f"<={ap.max_files}f, hot-cache OK"
        segments.append(f"agy5h={q_str} ({tag})")

    if not segments:
        return "[PILOT_GUARD | engines=off]"
    return "[PILOT_GUARD | " + " | ".join(segments) + "]"
