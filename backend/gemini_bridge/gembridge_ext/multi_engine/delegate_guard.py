"""Physical file and session facts for workspace delegation."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
import asyncio
import math
from pathlib import Path
import re
import threading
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

_KNOWN_PATH_EXTS = frozenset({
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".html", ".htm", ".css", ".scss", ".less", ".vue", ".svelte",
    ".json", ".yaml", ".yml", ".toml", ".md", ".txt", ".sql",
    ".go", ".rs", ".java", ".kt", ".cs", ".cpp", ".c", ".h", ".hpp",
    ".sh", ".ps1", ".bat", ".cmd", ".xml", ".ini", ".cfg",
    ".prisma", ".proto", ".gd", ".tscn",
})

_PROMPT_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_@/\\-])"
    r"((?:(?:[A-Za-z]:)?[/\\]{1,2})?[A-Za-z0-9_.-]+(?:[/\\][A-Za-z0-9_.-]+)*\.[A-Za-z][A-Za-z0-9]{0,7})"
    r"(?![A-Za-z0-9_])"
)
_URL_PREFIX_RE = re.compile(r"https?://\S+", re.IGNORECASE)


@dataclass
class DelegateGuardDecision:
    effort: str
    effective_files: list[str]
    notes: list[str] = field(default_factory=list)
    auto_outline_block: str = ""
    file_facts: dict[str, Any] = field(default_factory=dict)
    session_facts: dict[str, Any] = field(default_factory=dict)


def _normalize_repo_rel_path(
    raw: str, project_root: Path | None, out_of_root: list[str] | None = None,
) -> str | None:
    def outside() -> None:
        if out_of_root is not None:
            out_of_root.append(raw)

    s = str(raw or "").strip().strip("`'\"()[]<>,;:")
    if not s or "://" in s:
        return None
    s = s.replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    if not s:
        return None
    if project_root is None:
        if s.startswith("/") or re.match(r"^[A-Za-z]:", s):
            return outside()
        depth = 0
        for part in Path(s).parts:
            depth += -1 if part == ".." else 1
            if depth < 0:
                return outside()
        return s
    try:
        root = project_root.resolve()
        p = Path(s)
        if re.match(r"^[A-Za-z]:", s) and not p.is_absolute():
            return outside()
        cand = p.resolve() if p.is_absolute() else (root / p).resolve()
        if not cand.is_relative_to(root):
            return outside()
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


def _file_fact(rel: str, root: Path | None) -> dict[str, Any]:
    fact = {"path": rel, "status": "missing", "lines": 0, "symbols": []}
    if root is None:
        return fact
    path = root / rel
    try:
        if path.is_file():
            ext = path.suffix.lower()
            with path.open(encoding="utf-8", errors="replace") as stream:
                if ext not in _REPO_MAP_CODE_EXTS and ext != ".py":
                    fact.update(status="existing", lines=sum(1 for _ in stream))
                    return fact
                text = stream.read()
            fact.update(status="existing", lines=text.count("\n") + int(bool(text) and not text.endswith("\n")))
            if ext == ".py":
                fact["symbols"] = _extract_python_symbols(text, max_syms=8)
            else:
                fact["symbols"] = _extract_regex_symbols(text, ext, max_syms=8)
        elif not path.exists() and path.parent.is_dir():
            fact["status"] = "new_candidate"
    except OSError:
        pass
    return fact


def collect_file_facts(
    *,
    prompt: str,
    project_root: Path | None,
    target_files: list[str] | None,
    anchors: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    out_of_root: list[str] = []

    def normalize(paths: list[str]) -> list[str]:
        result = []
        for raw in paths:
            raw = str(raw or "").strip()
            rel = _normalize_repo_rel_path(raw, project_root, out_of_root)
            if rel:
                result.append(rel)
        return _dedup_paths(result)

    declared = normalize(target_files or [])
    anchored = normalize([a.get("path", "") for a in anchors or [] if isinstance(a, dict)])
    cleaned = _URL_PREFIX_RE.sub(" ", prompt or "")
    mentioned = normalize([
        match.group(1) for match in _PROMPT_PATH_RE.finditer(cleaned)
        if Path(match.group(1)).suffix.lower() in _KNOWN_PATH_EXTS
    ])
    all_files = _dedup_paths(declared + anchored + mentioned)
    return {
        "declared_targets": declared,
        "anchor_files": anchored,
        "mentioned_files": mentioned,
        "all_files": all_files,
        "files": [_file_fact(rel, project_root) for rel in all_files],
        "out_of_root": _dedup_paths(out_of_root),
    }


def resolve_effective_files(
    *,
    prompt: str,
    project_root: Path | None,
    target_files: list[str] | None,
    anchors: list[dict[str, Any]] | None,
) -> list[str]:
    return collect_file_facts(
        prompt=prompt, project_root=project_root, target_files=target_files, anchors=anchors,
    )["all_files"]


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


def collect_session_facts(
    prev_sess: dict[str, Any] | None, effective_conv_id: str, engine: str,
) -> dict[str, Any]:
    session = prev_sess or {}

    def tokens(key: str) -> int | None:
        value = session.get(key)
        if type(value) is int and value >= 0:
            return value
        if isinstance(value, float) and value.is_integer() and value >= 0:
            return int(value)
        return None

    turn = tokens("turnConsumedInputTokens")
    ctx_src = session.get("contextSource")
    if ctx_src is not None:
        live_ctx = tokens("lastCallInputTokens") if ctx_src == "observed" else None
    else:
        live_ctx = None if (engine or "").strip().lower() == "agy" else tokens("lastCallInputTokens")
    return {
        "conversationId": effective_conv_id,
        "lastCallInputTokens": live_ctx,
        "turnConsumedInputTokens": turn if turn is not None else tokens("lastTurnInputTokens"),
        "knownFiles": list(session.get("readFiles") or []),
    }


def check_hard_limits(
    file_facts: dict[str, Any], prompt_chars: int,
    max_prompt_chars: int = 120_000,
) -> None:
    outside = file_facts.get("out_of_root")
    if outside:
        raise ValueError(f"[Delegate Guard] 路径越界: {', '.join(outside)}")
    if prompt_chars > max_prompt_chars:
        raise ValueError(f"[Delegate Guard] prompt 字符数 {prompt_chars} 超过上限 {max_prompt_chars}")


def evaluate_delegate_guard(
    *,
    engine: str,
    prompt: str,
    project_root: Path | None,
    target_files: list[str] | None,
    anchors: list[dict[str, Any]] | None,
    effort: str,
    prev_sess: dict[str, Any] | None,
    effective_conv_id: str,
    readonly: bool = False,
) -> DelegateGuardDecision:
    facts = collect_file_facts(
        prompt=prompt, project_root=project_root, target_files=target_files, anchors=anchors,
    )
    session = collect_session_facts(prev_sess, effective_conv_id, engine)
    if not readonly:
        check_hard_limits(facts, len(prompt or ""))
    eff = str(effort or "medium").strip().lower()
    block, outlined = build_auto_outline_for_large_files(
        effective_files=facts["all_files"], anchors=anchors, project_root=project_root,
    )
    notes: list[str] = []
    if outlined:
        notes.append(f"已自动为 {len(outlined)} 个未锚定大文件注入符号大纲。")
    return DelegateGuardDecision(
        effort=eff,
        effective_files=facts["all_files"],
        notes=notes,
        auto_outline_block=block,
        file_facts=facts,
        session_facts=session,
    )


_DOC_EXTS = {".md", ".txt", ".rst"}
_STYLE_EXTS = {".css", ".scss", ".less", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".ico", ".gif"}
_HIGH_RISK_BASENAMES = {
    "manager.py", "job_runner.py", "codex_rpc.py", "driver.py", "win32_dock.py",
    "desktop_ui.py", "control_store.py", "checkpoints.py", "mcp_hub.py",
    "hub_mcp_tools.py", "server.py", "delegate_guard.py", "delegate_review.py",
    "ai_reviewer.py", "command_policy.py", "permission_engine.py",
}


def classify_closed_loop_review(
    mode: Any,
    *,
    gemini_web_enabled: bool = True,
    changed_files: list[str] | tuple[str, ...] = (),
    diff_lines: int | None = None,
) -> tuple[str, str]:
    """Deterministic closed-loop review classification for post-edit routing.

    Returns (watermark_tag, decision) where decision is one of: 'off', 'skip', 'needed'.
    """
    from .config import normalize_closed_loop_review_mode

    norm_mode = normalize_closed_loop_review_mode(mode, "smart")
    if norm_mode == "off":
        return "off", "off"
    if not gemini_web_enabled:
        return "off(unavailable)", "off"

    norm_paths = [str(p or "").strip().replace("\\", "/") for p in (changed_files or ()) if str(p or "").strip()]
    if not norm_paths:
        return norm_mode, "needed" if norm_mode == "all" else "skip"

    def _is_doc(p: str) -> bool:
        low = p.lower()
        name = low.rsplit("/", 1)[-1]
        return name == ".gitignore" or Path(low).suffix in _DOC_EXTS

    def _is_style_or_copy(p: str) -> bool:
        low = p.lower()
        name = low.rsplit("/", 1)[-1]
        if name == "panel_i18n.js" or "/locales/" in f"/{low}":
            return True
        return Path(low).suffix in _STYLE_EXTS

    def _is_high_risk(p: str) -> bool:
        low = p.lower()
        name = low.rsplit("/", 1)[-1]
        if name in _HIGH_RISK_BASENAMES:
            return True
        return any(tok in name for tok in ("permission", "security", "auth", "policy"))

    if all(_is_doc(p) for p in norm_paths):
        return f"{norm_mode}:skip(doc)", "skip"

    if norm_mode == "all":
        return "all:needed", "needed"

    # smart mode
    if any(_is_high_risk(p) for p in norm_paths):
        return "smart:needed(high)", "needed"

    non_doc = [p for p in norm_paths if not _is_doc(p)]
    if all(_is_style_or_copy(p) for p in non_doc):
        return "smart:skip(style)", "skip"
    if (
        all(_is_style_or_copy(p) or Path(p.lower()).suffix == ".html" for p in non_doc)
        and diff_lines is not None
        and 0 < diff_lines <= 20
    ):
        return "smart:skip(style)", "skip"
    if len(non_doc) >= 3:
        return "smart:needed(high)", "needed"
    return "smart:needed(logic)", "needed"


def build_review_policy(
    mode: Any, *, gemini_web_enabled: bool = True, changed_files=(),
    diff_lines: int | None = None, verify_exit_code: int | None = None, job_id: str = "",
    final_status: str = "completed",
    copilot_mode: Any = None, copilot_web_enabled: bool | None = None,
) -> dict[str, str]:
    from .config import normalize_closed_loop_review_mode

    mode = normalize_closed_loop_review_mode(mode, "smart")
    verification = "not_run" if verify_exit_code is None else "passed" if verify_exit_code == 0 else "failed"
    skip_reason = ""
    if final_status != "completed":
        skip_reason = "not_completed"
    elif not changed_files:
        skip_reason = "no_changes"
    elif verification == "failed":
        skip_reason = "verification_failed"
    if skip_reason:
        out = {
            "mode": mode, "decision": "skip", "reason": skip_reason, "verification": verification,
            "jobId": job_id, "tag": "",
        }
        if copilot_mode is not None:
            out["cwTag"] = ""
            out["cwDecision"] = "skip"
        return out
    tag, decision = classify_closed_loop_review(
        mode, gemini_web_enabled=gemini_web_enabled, changed_files=changed_files, diff_lines=diff_lines,
    )
    if mode == "off":
        reason = "disabled_by_config"
    elif not gemini_web_enabled:
        reason = "review_engine_unavailable"
    else:
        reason = tag.partition("(")[2].rstrip(")") or "all"
    out = {
        "mode": mode, "decision": decision, "reason": reason, "verification": verification,
        "jobId": job_id, "tag": tag,
    }
    if copilot_mode is not None:
        cw_tag, cw_decision = classify_closed_loop_review(
            copilot_mode,
            gemini_web_enabled=bool(copilot_web_enabled),
            changed_files=changed_files,
            diff_lines=diff_lines,
        )
        out["cwTag"] = cw_tag
        out["cwDecision"] = cw_decision
    return out


def _count_unified_diff_lines(diff_text: str) -> int:
    if not diff_text:
        return 0
    return sum(
        1 for ln in diff_text.splitlines()
        if (ln.startswith("+") and not ln.startswith("+++"))
        or (ln.startswith("-") and not ln.startswith("---"))
    )


def build_write_tool_pilot_guard(
    state_dir: Path,
    *,
    changed_files: list[str] | tuple[str, ...] = (),
    diff_lines: int | None = None,
) -> str:
    """Lightweight real-time PILOT_GUARD watermark for direct file-edit tools."""
    from .config import get_multi_engine_config

    cfg = get_multi_engine_config(state_dir, include_env=False)
    web_on = bool(cfg.get("geminiWebEnabled", True) or cfg.get("geminiWeb2Enabled", False))
    cw_on = bool(cfg.get("copilotWebEnabled", True))
    review_tag, _ = classify_closed_loop_review(
        cfg.get("geminiWebClosedLoopReview", "smart"),
        gemini_web_enabled=web_on,
        changed_files=changed_files,
        diff_lines=diff_lines,
    )
    cw_review_tag, _ = classify_closed_loop_review(
        cfg.get("copilotWebClosedLoopReview", "smart"),
        gemini_web_enabled=cw_on,
        changed_files=changed_files,
        diff_lines=diff_lines,
    )
    return format_pilot_guard_watermark(
        codex_enabled=bool(cfg.get("codexEnabled", True)),
        agy_enabled=bool(cfg.get("agyEnabled", True)),
        gemini_web_enabled=web_on,
        copilot_web_enabled=cw_on,
        closed_loop_review=review_tag,
        copilot_closed_loop_review=cw_review_tag,
    )


def attach_write_tool_pilot_guard(
    state_dir: Path, *, tool_name: str, args: dict[str, Any] | None,
    scope: Any, raw: Any, session: Any = None, turn_key: str | None = None,
) -> Any:
    """Attach live PILOT_GUARD watermark to direct file-write tool outputs (deduped per turn)."""
    if tool_name not in {"apply_patch", "write_file", "patch_project_files", "write_project_files"}:
        return raw
    req_args = args if isinstance(args, dict) else {}

    if tool_name == "write_file":
        if not isinstance(raw, str):
            return raw
        targets = getattr(scope, "targets", None) or ()
        path_str = str(req_args.get("path") or (targets[0] if targets else "")).strip()
        if not path_str:
            return raw
        content = str(req_args.get("content") or "")
        line_count = len(content.splitlines()) if content else 0
        wm = build_write_tool_pilot_guard(state_dir, changed_files=[path_str], diff_lines=line_count)
        _, audit_decision = classify_closed_loop_review(
            "smart", changed_files=[path_str], diff_lines=line_count, gemini_web_enabled=True,
        )
        parts = [raw]
        if _claim_turn_slot(_SEEN_PILOT_GUARD_VALUES, wm, session=session, turn_key=turn_key):
            parts.append(wm)
        if audit_decision == "needed" and _claim_turn_slot(_SEEN_SELF_AUDIT_KEYS, True, session=session, turn_key=turn_key):
            parts.append(HOST_SELF_AUDIT_HINT)
        return "\n".join(parts)

    if not isinstance(raw, dict):
        return raw

    changed_paths: list[str] = []
    diff_lines: int | None = None

    if tool_name == "apply_patch":
        if raw.get("written") is False or raw.get("changed") is False:
            return raw
        if isinstance(raw.get("path"), str) and raw["path"]:
            changed_paths.append(raw["path"])
        diff_lines = None if raw.get("diff_truncated") else _count_unified_diff_lines(str(raw.get("diff") or ""))
    elif tool_name == "patch_project_files":
        if raw.get("written") is False:
            return raw
        item_diff = 0
        for item in (raw.get("files") or []):
            if not isinstance(item, dict) or item.get("changed") is False:
                continue
            p = str(item.get("path") or "").strip()
            if p:
                changed_paths.append(p)
                item_diff += _count_unified_diff_lines(str(item.get("diff") or ""))
        if raw.get("diff_truncated"):
            diff_lines = None
        else:
            top_diff = _count_unified_diff_lines(str(raw.get("diff") or ""))
            diff_lines = top_diff if top_diff > 0 else item_diff
    elif tool_name == "write_project_files":
        ok_paths: list[str] = []
        for item in (raw.get("results") or []):
            if isinstance(item, dict) and item.get("ok") is True:
                p = str(item.get("path") or "").strip()
                if p:
                    ok_paths.append(p)
        if not ok_paths:
            return raw
        changed_paths = ok_paths
        norm_ok = {p.replace("\\", "/").lower() for p in ok_paths}
        total_lines = 0
        for f_arg in (req_args.get("files") or []):
            if not isinstance(f_arg, dict):
                continue
            fp = str(f_arg.get("path") or "").strip().replace("\\", "/").lower()
            if fp and (fp in norm_ok or any(ok.endswith(f"/{fp}") or ok == fp for ok in norm_ok)):
                txt = str(f_arg.get("content") or "")
                total_lines += len(txt.splitlines()) if txt else 0
        diff_lines = total_lines if total_lines > 0 else None

    if changed_paths:
        wm = build_write_tool_pilot_guard(state_dir, changed_files=changed_paths, diff_lines=diff_lines)
        if _claim_turn_slot(_SEEN_PILOT_GUARD_VALUES, wm, session=session, turn_key=turn_key):
            raw["pilotGuard"] = wm
        _, audit_decision = classify_closed_loop_review(
            "smart", changed_files=changed_paths, diff_lines=diff_lines, gemini_web_enabled=True,
        )
        if audit_decision == "needed" and _claim_turn_slot(_SEEN_SELF_AUDIT_KEYS, True, session=session, turn_key=turn_key):
            raw["selfAuditHint"] = HOST_SELF_AUDIT_HINT
    return raw


REVIEW_CHECKLIST_ITEMS = "死代码、重复逻辑/调用、不合理限制、多余过程/过度实现"
HOST_SELF_AUDIT_HINT = (
    f"[自审] 交稿前确认自检全绿并逐文件通读所有改动diff与新建文件源码（禁跳大文件）：调用链上下游、高频短路、{REVIEW_CHECKLIST_ITEMS}"
)
EXTERNAL_REVIEW_CHECKLIST_HINT = f"[代码审查附加核查] {REVIEW_CHECKLIST_ITEMS}"
TURN_DISPATCH_REMINDER = (
    "[REMINDER] 识别到任务(含宿主只读/方案确认)文末必附引用块，仅纯聊天问答省略（每项一行，6全角空格分隔，无·/冒号/理由/额度）："
    "> `任务名`　　　　　　低/中/高难度　　　　　　<执行方>编写/只读　　　　　　<审核模型+档位>审核或无审核（去_web、Copilot省deep；含待批方案/分批规划时须逐行列拟派各批，禁只写本轮调研，禁写待定，执行后对齐实测）"
)
_SEEN_REMINDER_LOCK = threading.Lock()
_SEEN_REMINDER_KEYS: OrderedDict[str, bool] = OrderedDict()
_SEEN_SELF_AUDIT_KEYS: OrderedDict[str, bool] = OrderedDict()
_SEEN_PILOT_GUARD_VALUES: OrderedDict[str, str] = OrderedDict()
_SEEN_REMINDER_MAX = 256
_HOST_QUOTA_REFRESH_LOCK = threading.Lock()
_HOST_QUOTA_REFRESH_INFLIGHT: set[str] = set()
_HOST_QUOTA_REFRESH_HOOK: Callable[[Path], Any] | None = None


def set_host_quota_refresh_hook(hook: Callable[[Path], Any] | None) -> None:
    """Register or clear a testable callback for async host quota refreshes."""
    global _HOST_QUOTA_REFRESH_HOOK
    _HOST_QUOTA_REFRESH_HOOK = hook


def _run_host_quota_refresh(base: Path) -> None:
    hook = _HOST_QUOTA_REFRESH_HOOK
    if hook is not None:
        hook(base)
        return
    from .manager import get_multi_engine_manager
    mgr = get_multi_engine_manager(base)
    asyncio.run(mgr.get_dual_quota(force=True, engine="gemini_web_2"))


def trigger_host_quota_refresh_async(state_dir: Path | None) -> bool:
    """Non-blocking single-flight background refresh of gemini_web_2 (/usage) quota when enabled."""
    if state_dir is None:
        return False
    try:
        from .config import get_multi_engine_config
        cfg = get_multi_engine_config(state_dir, include_env=False)
    except Exception:
        return False
    from .common import is_host_quota_enabled
    if not is_host_quota_enabled(cfg):
        return False
    base = Path(state_dir).resolve()
    dir_key = str(base)
    with _HOST_QUOTA_REFRESH_LOCK:
        if dir_key in _HOST_QUOTA_REFRESH_INFLIGHT:
            return False
        _HOST_QUOTA_REFRESH_INFLIGHT.add(dir_key)

    def _worker() -> None:
        try:
            _run_host_quota_refresh(base)
        except Exception as exc:
            import logging
            logging.getLogger(__name__).debug("host quota refresh failed: %s", exc)
        finally:
            with _HOST_QUOTA_REFRESH_LOCK:
                _HOST_QUOTA_REFRESH_INFLIGHT.discard(dir_key)

    thread = threading.Thread(target=_worker, name="host-quota-refresh", daemon=True)
    try:
        thread.start()
    except Exception:
        with _HOST_QUOTA_REFRESH_LOCK:
            _HOST_QUOTA_REFRESH_INFLIGHT.discard(dir_key)
        return False
    return True


def _resolve_turn_reminder_key(session: Any = None, turn_key: str | None = None) -> str:
    explicit = str(turn_key or "").strip()
    if explicit:
        return explicit
    tok = str(session.get("token") or "").strip() if isinstance(session, dict) else ""
    sess_path = str(session.get("path") or "").strip() if isinstance(session, dict) else ""
    try:
        from ..gemini_chat_probe import parse_gemini_chat_url, peek_cached_gemini_chat
        sess_cid = parse_gemini_chat_url(sess_path) if sess_path else ""
        cached = peek_cached_gemini_chat(max_age=5.0, busy=True)
        if isinstance(cached, dict):
            tid = str(cached.get("turnId") or "").strip()
            cid = str(cached.get("chatId") or "").strip()
            if tid and (not sess_cid or not cid or cid == sess_cid):
                return f"turn:{tok}:{cid}:{tid}" if tok else f"turn:{cid}:{tid}"
    except Exception:
        pass
    if tok:
        return f"sess:{tok}"
    return ""


def _claim_turn_slot(
    cache: OrderedDict[str, Any], value: Any, *, session: Any = None, turn_key: str | None = None,
) -> bool:
    key = _resolve_turn_reminder_key(session=session, turn_key=turn_key)
    if not key:
        return True
    with _SEEN_REMINDER_LOCK:
        if key in cache and cache[key] == value:
            cache.move_to_end(key)
            return False
        cache[key] = value
        cache.move_to_end(key)
        while len(cache) > _SEEN_REMINDER_MAX:
            cache.popitem(last=False)
    return True


def reset_turn_reminder_cache() -> None:
    with _SEEN_REMINDER_LOCK:
        _SEEN_REMINDER_KEYS.clear()
        _SEEN_SELF_AUDIT_KEYS.clear()
        _SEEN_PILOT_GUARD_VALUES.clear()


def attach_turn_first_call_reminder(
    state_dir: Path | None, *, raw: Any, session: Any = None, turn_key: str | None = None,
) -> Any:
    """Attach a 1-shot dispatch reminder (and live pilotGuard) on the first MCP call of each turn/session."""
    if not isinstance(raw, (dict, str)):
        return raw
    key = _resolve_turn_reminder_key(session=session, turn_key=turn_key)
    if not key:
        return raw
    if not _claim_turn_slot(_SEEN_REMINDER_KEYS, True, turn_key=key):
        return raw
    if state_dir is not None:
        try:
            from ..host_chat_sync import trigger_host_chat_sync_async
            trigger_host_chat_sync_async(state_dir)
        except Exception:
            pass
        trigger_host_quota_refresh_async(state_dir)
    if isinstance(raw, str):
        return f"{raw}\n{TURN_DISPATCH_REMINDER}"
    out = dict(raw)
    out.setdefault("dispatchReminder", TURN_DISPATCH_REMINDER)
    if "pilotGuard" not in out and state_dir is not None:
        try:
            wm = build_write_tool_pilot_guard(state_dir)
            if _claim_turn_slot(_SEEN_PILOT_GUARD_VALUES, wm, turn_key=key):
                out["pilotGuard"] = wm
        except Exception:
            pass
    return out


def attach_tool_pilot_guards(
    state_dir: Path | None, *, tool_name: str, args: dict[str, Any] | None,
    scope: Any, raw: Any, session: Any = None, tool: Any = None,
) -> Any:
    raw = attach_write_tool_pilot_guard(
        state_dir, tool_name=tool_name, args=args, scope=scope, raw=raw, session=session,
    )
    schema = getattr(getattr(tool, "fn_metadata", None), "output_schema", None)
    if isinstance(schema, dict) and schema.get("additionalProperties") is False:
        return raw
    return attach_turn_first_call_reminder(state_dir, raw=raw, session=session)


def format_pilot_guard_watermark(
    *,
    codex_5h: int | float | None = None,
    agy_5h: int | float | None = None,
    codex_enabled: bool = True,
    agy_enabled: bool = True,
    gemini_web_enabled: bool = True,
    copilot_web_enabled: bool | None = None,
    closed_loop_review: str | bool | None = None,
    copilot_closed_loop_review: str | bool | None = None,
) -> str:
    if not codex_enabled and not agy_enabled and not gemini_web_enabled and not copilot_web_enabled:
        return "[PILOT_GUARD | engines=off]"
    segments = []
    for name, enabled, value in (("codex", codex_enabled, codex_5h), ("agy", agy_enabled, agy_5h)):
        if enabled:
            percent = "?"
            if type(value) in (int, float) and math.isfinite(value):
                percent = f"{max(0, min(100, round(value)))}%"
            segments.append(f"{name}5h={percent}")
        else:
            segments.append(f"{name}=off")
    segments.append(f"web={'on' if gemini_web_enabled else 'off'}")
    if copilot_web_enabled is not None:
        segments.append(f"cw={'on' if copilot_web_enabled else 'off'}")
    if closed_loop_review is not None:
        if not gemini_web_enabled:
            rev_tag = "off"
        elif isinstance(closed_loop_review, bool):
            rev_tag = "smart" if closed_loop_review else "off"
        else:
            rev_tag = str(closed_loop_review).strip() or "off"
        segments.append(f"review={rev_tag}")
    if copilot_closed_loop_review is not None:
        if not copilot_web_enabled:
            cw_rev_tag = "off"
        elif isinstance(copilot_closed_loop_review, bool):
            cw_rev_tag = "smart" if copilot_closed_loop_review else "off"
        else:
            cw_rev_tag = str(copilot_closed_loop_review).strip() or "off"
        segments.append(f"cwReview={cw_rev_tag}")
    return "[PILOT_GUARD | " + " | ".join(segments) + "]"
