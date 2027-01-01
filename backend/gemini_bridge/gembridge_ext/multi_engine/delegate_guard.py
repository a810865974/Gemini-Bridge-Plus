"""Physical file and session facts for workspace delegation."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any

from . import pilot_policy as _pilot_policy
from .pilot_policy import (  # noqa: F401
    EXTERNAL_REVIEW_CHECKLIST_HINT,
    HOST_SELF_AUDIT_HINT,
    REVIEW_CHECKLIST_ITEMS,
    TURN_DISPATCH_REMINDER,
    _SEEN_PILOT_GUARD_VALUES,
    _SEEN_REMINDER_KEYS,
    _SEEN_REMINDER_LOCK,
    _SEEN_REMINDER_MAX,
    _SEEN_SELF_AUDIT_KEYS,
    _claim_turn_slot,
    _resolve_turn_reminder_key,
    build_policy_constraint_line,
    build_turn_dispatch_reminder,
    build_write_tool_pilot_guard,
    format_pilot_guard_watermark,
    policy_fingerprint,
    reset_turn_reminder_cache,
    set_host_quota_refresh_hook,
    trigger_host_quota_refresh_async,
)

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


def _has_active_plan_in_plan_mode(state_dir: Path | None, session: Any = None) -> bool:
    if state_dir is None:
        return False
    try:
        from ..plan_gate import get_plan_mode

        if get_plan_mode(state_dir) == "off":
            return False
        project_id = str(session.get("project") or "") if isinstance(session, dict) else ""
        return _pilot_policy._active_plan_for_prompt(state_dir, project_id=project_id) is not None
    except Exception:
        return False


def _claim_audit_hint(state_dir, session, turn_key):
    if _has_active_plan_in_plan_mode(state_dir, session):
        return ""
    try:
        modes = _pilot_policy.effective_scout_modes(state_dir)
    except Exception:
        modes = False, "off", "off"
    ready, _, audit = modes
    if _claim_turn_slot(_SEEN_SELF_AUDIT_KEYS, (ready, audit), session=session, turn_key=turn_key):
        return _pilot_policy.build_host_self_audit_hint(state_dir, modes=modes)
    return ""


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
        if audit_decision == "needed" and (hint := _claim_audit_hint(state_dir, session, turn_key)):
            parts.append(hint)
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
        if audit_decision == "needed" and (hint := _claim_audit_hint(state_dir, session, turn_key)):
            raw["selfAuditHint"] = hint
    return raw


def attach_turn_first_call_reminder(
    state_dir: Path | None, *, raw: Any, session: Any = None, turn_key: str | None = None,
) -> Any:
    """Attach a 1-shot dispatch reminder (and live pilotGuard) on the first MCP call of each turn/policy."""
    return _pilot_policy.attach_turn_first_call_reminder(
        state_dir, raw=raw, session=session, turn_key=turn_key, max_entries=_SEEN_REMINDER_MAX,
    )


def attach_tool_pilot_guards(
    state_dir: Path | None, *, tool_name: str, args: dict[str, Any] | None,
    scope: Any, raw: Any, session: Any = None, tool: Any = None,
    turn_key: str | None = None,
) -> Any:
    if turn_key is None:
        turn_key = _pilot_policy.resolve_turn_reminder_key(session=session)
    raw = attach_write_tool_pilot_guard(
        state_dir, tool_name=tool_name, args=args, scope=scope, raw=raw, session=session,
        turn_key=turn_key,
    )
    schema = getattr(getattr(tool, "fn_metadata", None), "output_schema", None)
    if isinstance(schema, dict) and schema.get("additionalProperties") is False:
        return raw
    return attach_turn_first_call_reminder(state_dir, raw=raw, session=session, turn_key=turn_key)
