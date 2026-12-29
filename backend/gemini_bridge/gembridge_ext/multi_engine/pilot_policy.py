"""Real-time multi-engine policy watermarks, turn reminders, and policy constraints."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
import asyncio
import math
from pathlib import Path
import threading
from typing import Any

REVIEW_CHECKLIST_ITEMS = "死代码、重复逻辑/调用、不合理限制、多余过程/过度实现"
HOST_SELF_AUDIT_HINT = (
    f"[自审] 交稿前确认自检全绿并逐文件通读所有改动diff与新建文件源码（禁跳大文件）：调用链上下游、高频短路、{REVIEW_CHECKLIST_ITEMS}；"
    '跨3+文件或改公共契约时，可用 project_scout 并发扫未改邻近文件的同款重复/死代码/漏改调用方（存疑项补 mode="verify" 反证）'
)
EXTERNAL_REVIEW_CHECKLIST_HINT = f"[代码审查附加核查] {REVIEW_CHECKLIST_ITEMS}"
TURN_DISPATCH_REMINDER = (
    "[REMINDER] 识别到任务(含宿主只读/方案确认)文末必附引用块，仅纯聊天问答省略（每项一行，6全角空格分隔，无·/冒号/理由/额度）："
    "> `任务名`　　　　　　低/中/高难度　　　　　　<执行方>编写/只读　　　　　　<审核模型+档位>审核或无审核（去_web、Copilot省deep；凡含方案规划或询问要不要改时，必另起行列拟执行项，禁只写本轮调研，禁写待定，执行后对齐实测）"
)

_SEEN_REMINDER_LOCK = threading.Lock()
_SEEN_REMINDER_KEYS: OrderedDict[str, Any] = OrderedDict()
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
        cached = peek_cached_gemini_chat(max_age=5.0)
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
    cache: OrderedDict[str, Any],
    value: Any,
    *,
    session: Any = None,
    turn_key: str | None = None,
    max_entries: int | None = None,
) -> bool:
    key = _resolve_turn_reminder_key(session=session, turn_key=turn_key)
    if not key:
        return True
    cap = _SEEN_REMINDER_MAX if max_entries is None else max(1, int(max_entries))
    with _SEEN_REMINDER_LOCK:
        if key in cache and cache[key] == value:
            cache.move_to_end(key)
            return False
        cache[key] = value
        cache.move_to_end(key)
        while len(cache) > cap:
            cache.popitem(last=False)
    return True


def reset_turn_reminder_cache() -> None:
    with _SEEN_REMINDER_LOCK:
        _SEEN_REMINDER_KEYS.clear()
        _SEEN_SELF_AUDIT_KEYS.clear()
        _SEEN_PILOT_GUARD_VALUES.clear()


def _effective_review_mode(enabled: bool, raw_mode: Any) -> str:
    if not enabled:
        return "off"
    if isinstance(raw_mode, bool):
        return "smart" if raw_mode else "off"
    mode = str(raw_mode if raw_mode is not None else "off").strip().lower()
    return mode if mode in ("off", "smart", "all") else "off"


def policy_fingerprint(cfg: dict[str, Any]) -> tuple[Any, ...]:
    """Stable fingerprint of behavioral policy switches (excludes volatile quotas)."""
    web_on = bool(cfg.get("geminiWebEnabled", True) or cfg.get("geminiWeb2Enabled", False))
    cw_on = bool(cfg.get("copilotWebEnabled", True))
    return (
        bool(cfg.get("codexEnabled", True)),
        bool(cfg.get("codexAutoCall", True)),
        bool(cfg.get("agyEnabled", True)),
        bool(cfg.get("agyAutoCall", True)),
        web_on,
        cw_on,
        _effective_review_mode(web_on, cfg.get("geminiWebClosedLoopReview", "smart")),
        _effective_review_mode(cw_on, cfg.get("copilotWebClosedLoopReview", "smart")),
        bool(cfg.get("gitAutoCommit", False)),
    )


def build_policy_constraint_line(cfg: dict[str, Any]) -> str:
    """Build concise, formal policy constraints derived from live multi-engine config."""
    web_on = bool(cfg.get("geminiWebEnabled", True) or cfg.get("geminiWeb2Enabled", False))
    cw_on = bool(cfg.get("copilotWebEnabled", True))
    gw_rev = _effective_review_mode(web_on, cfg.get("geminiWebClosedLoopReview", "smart"))
    cw_rev = _effective_review_mode(cw_on, cfg.get("copilotWebClosedLoopReview", "smart"))

    parts: list[str] = []
    if gw_rev == "off" and cw_rev == "off":
        parts.append("外审=关（规划/分工块禁主动列外审，核验仅写无审核/自核，显式要求除外）")
    elif gw_rev == "off":
        parts.append("外审=单路（仅启用Copilot，已关闭路径禁主动列审）")
    elif cw_rev == "off":
        parts.append("外审=单路（仅启用Gemini，已关闭路径禁主动列审）")

    manual_engines: list[str] = []
    if bool(cfg.get("codexEnabled", True)) and not bool(cfg.get("codexAutoCall", True)):
        manual_engines.append("codex")
    if bool(cfg.get("agyEnabled", True)) and not bool(cfg.get("agyAutoCall", True)):
        manual_engines.append("agy")
    if manual_engines:
        parts.append(f"手动引擎={'/'.join(manual_engines)}（仅显式指定时调用）")

    if bool(cfg.get("gitAutoCommit", False)):
        parts.append("自动提交=开（仅限本轮验证通过的本地改动，不含 push/amend/reset）")
    else:
        parts.append("自动提交=关（仅显式指令时提交）")

    return "[POLICY] " + "｜".join(parts)


def build_turn_dispatch_reminder(state_dir: Path | None) -> tuple[str, tuple[Any, ...] | None]:
    """Return dynamic dispatchReminder text and behavioral policy fingerprint."""
    if state_dir is None:
        return TURN_DISPATCH_REMINDER, None
    try:
        from .config import get_multi_engine_config
        cfg = get_multi_engine_config(state_dir, include_env=False)
    except Exception:
        return TURN_DISPATCH_REMINDER, None
    return f"{TURN_DISPATCH_REMINDER}\n{build_policy_constraint_line(cfg)}", policy_fingerprint(cfg)


def format_pilot_guard_watermark(
    *,
    codex_5h: int | float | None = None,
    agy_5h: int | float | None = None,
    web_5h: int | float | None = None,
    codex_enabled: bool = True,
    agy_enabled: bool = True,
    gemini_web_enabled: bool = True,
    copilot_web_enabled: bool | None = None,
    closed_loop_review: str | bool | None = None,
    copilot_closed_loop_review: str | bool | None = None,
    codex_auto_call: bool | None = None,
    agy_auto_call: bool | None = None,
    git_auto_commit: bool | None = None,
) -> str:
    if not codex_enabled and not agy_enabled and not gemini_web_enabled and not copilot_web_enabled:
        if git_auto_commit is not None:
            git_tag = "auto" if git_auto_commit else "manual"
            return f"[PILOT_GUARD | engines=off | gitCommit={git_tag}]"
        return "[PILOT_GUARD | engines=off]"
    segments = []
    for name, enabled, value, auto_call in (
        ("codex", codex_enabled, codex_5h, codex_auto_call),
        ("agy", agy_enabled, agy_5h, agy_auto_call),
    ):
        if enabled:
            percent = "?"
            if type(value) in (int, float) and math.isfinite(value):
                percent = f"{max(0, min(100, round(value)))}%"
            segments.append(f"{name}5h={percent}")
            if auto_call is False:
                segments.append(f"{name}Auto=manual")
        else:
            segments.append(f"{name}=off")
    if gemini_web_enabled:
        if type(web_5h) in (int, float) and math.isfinite(web_5h):
            segments.append(f"web5h={max(0, min(100, round(web_5h)))}%")
        else:
            segments.append("web=on")
    else:
        segments.append("web=off")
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
    if git_auto_commit is not None:
        segments.append(f"gitCommit={'auto' if git_auto_commit else 'manual'}")
    return "[PILOT_GUARD | " + " | ".join(segments) + "]"


def build_write_tool_pilot_guard(
    state_dir: Path,
    *,
    changed_files: list[str] | tuple[str, ...] = (),
    diff_lines: int | None = None,
) -> str:
    """Lightweight real-time PILOT_GUARD watermark for direct file-edit tools."""
    from .config import get_multi_engine_config
    from .delegate_guard import classify_closed_loop_review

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
        codex_auto_call=bool(cfg.get("codexAutoCall", True)),
        agy_auto_call=bool(cfg.get("agyAutoCall", True)),
        git_auto_commit=bool(cfg.get("gitAutoCommit", False)),
    )


def _is_mcp_content_list(raw: Any) -> bool:
    return isinstance(raw, list) and len(raw) > 0 and isinstance(raw[0], str)


def attach_turn_first_call_reminder(
    state_dir: Path | None,
    *,
    raw: Any,
    session: Any = None,
    turn_key: str | None = None,
    max_entries: int | None = None,
) -> Any:
    """Attach a 1-shot dispatch reminder (and live pilotGuard) on the first MCP call of each turn/policy."""
    is_content_list = _is_mcp_content_list(raw)
    if not isinstance(raw, (dict, str)) and not is_content_list:
        return raw
    key = _resolve_turn_reminder_key(session=session, turn_key=turn_key)
    if not key:
        return raw
    reminder_text, fp = build_turn_dispatch_reminder(state_dir)
    if not _claim_turn_slot(_SEEN_REMINDER_KEYS, ("policy", fp), turn_key=key, max_entries=max_entries):
        return raw
    if state_dir is not None:
        trigger_host_quota_refresh_async(state_dir)

    def _next_pilot_guard() -> str:
        if state_dir is None:
            return ""
        try:
            wm = build_write_tool_pilot_guard(state_dir)
            if _claim_turn_slot(_SEEN_PILOT_GUARD_VALUES, wm, turn_key=key, max_entries=max_entries):
                return wm
        except Exception:
            pass
        return ""

    if isinstance(raw, str):
        wm = "" if "[PILOT_GUARD |" in raw else _next_pilot_guard()
        return f"{raw}\n{reminder_text}\n{wm}" if wm else f"{raw}\n{reminder_text}"
    if is_content_list:
        has_wm = any("[PILOT_GUARD |" in item for item in raw if isinstance(item, str))
        wm = "" if has_wm else _next_pilot_guard()
        block = f"{reminder_text}\n{wm}" if wm else reminder_text
        return [*raw, block]
    out = dict(raw)
    out.setdefault("dispatchReminder", reminder_text)
    if "pilotGuard" not in out:
        wm = _next_pilot_guard()
        if wm:
            out["pilotGuard"] = wm
    return out
