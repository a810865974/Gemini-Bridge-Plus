"""Real-time multi-engine policy watermarks, turn reminders, and policy constraints."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
import asyncio
import math
from pathlib import Path
import threading
import time
from typing import Any

from ..effective_policy import EffectivePolicy, effective_scout_modes, resolve_effective_policy
from .scene_prompts import REVIEW_SOP_SCENE_PROMPT, ROUNDTABLE_SCENE_PROMPT

REVIEW_CHECKLIST_ITEMS = "死代码、重复逻辑/调用、不合理限制、多余过程/过度实现"
HOST_SELF_AUDIT_HINT = "[自审] 交稿前确认自检全绿，逐文件通读全部 diff 与新建源码，核对调用链上下游、高频短路、死代码、重复逻辑/调用、不合理限制及过度实现。"
_SCOUT_POST_EDIT_VERIFY_HINT = "改≥3文件或改公共符号/配置键/UI ID后，交稿前必派 project_scout(mode=verify) 查断链。"
SCOUT_READ_HINTS = {
    "smart": f"[SCOUT] 定点查证用 project_inspect；摸清范围、排查遗漏、追查未知根因或多方向调查，先派 project_scout 并发探查，再按需用 project_inspect 核实细节。定点查证一轮未清，转派 project_scout。{_SCOUT_POST_EDIT_VERIFY_HINT}",
    "all": f"[SCOUT] 跨模块、改公共契约、凭现象排障或规划前，必先派 project_scout 并发摸清相关实现、复用点与全仓消费方，免重复查记忆；仅明确局部单点小修免用。{_SCOUT_POST_EDIT_VERIFY_HINT}",
    "off": "",
}
_SCOUT_AUDIT_SPLIT_RULE = "多目标按改动符号或模块拆成 questions 并发查，每条聚焦一项并附相关旧行为摘要，禁单题包揽全仓排查。"
SCOUT_AUDIT_HINTS = {
    "smart": (
        "[侦察复核] 本轮改动≥3个源码文件，或涉及导出符号、签名、公共字段、配置键、CSS、i18n，或新增关键异常/降级分支，"
        f"须派 project_scout 核查全仓断链、旧行为残留（含 tests/mock/patch）及新增分支漏测。{_SCOUT_AUDIT_SPLIT_RULE}未证实的关键外部假设逐条 verify。"
    ),
    "all": (
        "[侦察复核] 所有逻辑改动必派 project_scout 核查全仓断链、旧行为残留（含 tests/mock/patch）及新增分支漏测，仅查适用项。"
        f"{_SCOUT_AUDIT_SPLIT_RULE}未证实的关键假设逐条 verify。"
    ),
    "off": "",
}
EXTERNAL_REVIEW_CHECKLIST_HINT = f"[代码审查附加核查] {REVIEW_CHECKLIST_ITEMS}"
TURN_DISPATCH_REMINDER = (
    "[REMINDER] 识别到任务(含宿主只读/方案确认)文末必附引用块，仅纯聊天问答省略（每项一行，6全角空格分隔，无·/冒号/理由/额度）："
    "> `任务名`　　　　　　低/中/高难度　　　　　　<执行方>编写/只读　　　　　　<审核模型+档位>审核/小模型复核/无审核（去_web、Copilot省deep；涉及小模型侦察复核时须标明小模型复核或<外审>+小模型复核；凡含方案规划或询问要不要改时，必另起行列拟执行项，禁只写本轮调研，禁写待定，执行后对齐实测）"
)
ROUTE_OFF_LINE = (
    "[ROUTE] 新任务独立分级，历史点名不继承：低难宿主直做；中难预计≤11轮优先分身(gemini_web)；"
    "高难或超分身能力按授权选Codex/AGY，本轮显式指定优先。"
)
ACTIVE_PLAN_LOCK_LINE = (
    "[PLAN_LOCK] 批准安排优先于默认路由，按锁定执行方与范围施工；变更须先 plan_upsert 重审，缺核验不得结单。"
)
PENDING_PLAN_RULE_LINE = "[PLAN_PENDING] 审批前仅只读调查，需求变化同步 plan_upsert，禁止提前写码。"

_SEEN_REMINDER_LOCK = threading.Lock()
_SEEN_REMINDER_KEYS: OrderedDict[str, Any] = OrderedDict()
_SEEN_SCENE_SLOTS: OrderedDict[tuple[str, str], bool] = OrderedDict()
_SEEN_UNKNOWN_REMINDERS: OrderedDict[tuple[str, Any], float] = OrderedDict()
_SEEN_SELF_AUDIT_KEYS: OrderedDict[str, tuple[bool, str]] = OrderedDict()
_SEEN_PILOT_GUARD_VALUES: OrderedDict[str, str] = OrderedDict()
_SEEN_REMINDER_MAX = 256
_UNKNOWN_TURN_SUPPRESS_SEC = 15.0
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


def trigger_host_quota_refresh_async(
    state_dir: Path | None,
    *,
    trigger: str = "",
    chat_id: str = "",
    turn_id: str = "",
) -> bool:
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

    if trigger or chat_id or turn_id:
        try:
            from .host_quota_history import set_pending_quota_context

            set_pending_quota_context(base, trigger=trigger, chat_id=chat_id, turn_id=turn_id)
        except Exception:
            pass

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
    if turn_key is not None:
        return str(turn_key).strip()
    tok = str(session.get("token") or "").strip() if isinstance(session, dict) else ""
    sess_path = str(session.get("path") or "").strip() if isinstance(session, dict) else ""
    try:
        from ..gemini_chat_probe import parse_gemini_chat_url, peek_cached_gemini_chat
        sess_cid = parse_gemini_chat_url(sess_path) if sess_path else ""
        cached = peek_cached_gemini_chat(max_age=5.0)
        if isinstance(cached, dict):
            tid = str(cached.get("turnId") or "").strip()
            cid = str(cached.get("chatId") or "").strip()
            confirmed = str(cached.get("identityStatus") or "").strip().lower() == "confirmed"
            if tid and confirmed and (not sess_cid or not cid or cid == sess_cid):
                return f"turn:{tok}:{cid}:{tid}" if tok else f"turn:{cid}:{tid}"
    except Exception:
        pass
    return ""


def resolve_turn_reminder_key(session: Any = None) -> str:
    """Capture the turn before tool execution, including an unconfirmed empty key."""
    return _resolve_turn_reminder_key(session=session)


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
        _SEEN_SCENE_SLOTS.clear()
        _SEEN_UNKNOWN_REMINDERS.clear()
        _SEEN_SELF_AUDIT_KEYS.clear()
        _SEEN_PILOT_GUARD_VALUES.clear()


def _get_plan_mode(state_dir: Path | None) -> str:
    if state_dir is None:
        return "off"
    try:
        from ..plan_gate import get_plan_mode
        return str(get_plan_mode(state_dir) or "off").strip().lower() or "off"
    except Exception:
        return "off"


def _claim_scene_slot(turn_key: str, slot: str, *, max_entries: int | None = None) -> bool:
    if not turn_key or not slot:
        return False
    cap = _SEEN_REMINDER_MAX if max_entries is None else max(1, int(max_entries))
    skey = (turn_key, slot)
    with _SEEN_REMINDER_LOCK:
        if skey in _SEEN_SCENE_SLOTS:
            _SEEN_SCENE_SLOTS.move_to_end(skey)
            return False
        _SEEN_SCENE_SLOTS[skey] = True
        while len(_SEEN_SCENE_SLOTS) > cap:
            _SEEN_SCENE_SLOTS.popitem(last=False)
    return True


def _claim_unknown_turn_slot(session_token: str, fp: Any, *, max_entries: int | None = None) -> bool:
    cap = _SEEN_REMINDER_MAX if max_entries is None else max(1, int(max_entries))
    ttl, now, ukey = max(0.0, float(_UNKNOWN_TURN_SUPPRESS_SEC)), time.monotonic(), (session_token, fp)
    with _SEEN_REMINDER_LOCK:
        prev = _SEEN_UNKNOWN_REMINDERS.get(ukey)
        if prev is not None and ttl > 0.0 and (now - prev) < ttl:
            _SEEN_UNKNOWN_REMINDERS.move_to_end(ukey)
            return False
        _SEEN_UNKNOWN_REMINDERS[ukey] = now
        _SEEN_UNKNOWN_REMINDERS.move_to_end(ukey)
        while len(_SEEN_UNKNOWN_REMINDERS) > cap:
            _SEEN_UNKNOWN_REMINDERS.popitem(last=False)
    return True


def _parse_turn_key(turn_key: str) -> tuple[str, str]:
    raw = str(turn_key or "").strip()
    if raw.startswith("turn:"):
        parts = raw.split(":")
        if len(parts) >= 4:
            return parts[2].strip(), ":".join(parts[3:]).strip()
        if len(parts) == 3:
            return parts[1].strip(), parts[2].strip()
    return "", raw


def _read_verified_scene_hints(turn_key: str, *, session: Any = None) -> tuple[str, ...]:
    key_cid, key_tid = _parse_turn_key(turn_key)
    if not key_tid:
        return ()
    sess_path = str(session.get("path") or "").strip() if isinstance(session, dict) else ""
    try:
        from ..gemini_chat_probe import parse_gemini_chat_url, peek_cached_gemini_chat
        sess_cid = parse_gemini_chat_url(sess_path) if sess_path else ""
        cached = peek_cached_gemini_chat(max_age=5.0)
        if not isinstance(cached, dict) or str(cached.get("identityStatus") or "").strip().lower() != "confirmed":
            return ()
        if not (bool(cached.get("isGenerating")) or bool(cached.get("awaitingConsent"))):
            return ()
        snap_cid, snap_tid = str(cached.get("chatId") or "").strip(), str(cached.get("turnId") or "").strip()
        if not snap_tid or snap_tid != key_tid or (key_cid and snap_cid != key_cid) or (sess_cid and snap_cid != sess_cid):
            return ()
        return tuple(str(h).strip().lower() for h in (cached.get("sceneHints") or ()) if str(h).strip())
    except Exception:
        return ()


def _active_plan_needs_ext_review(plan: dict[str, Any] | None) -> bool:
    if not isinstance(plan, dict) or not plan.get("id") or str(plan.get("status") or "").strip().lower() != "active":
        return False
    cv = int(plan.get("change_version") or 0)
    if cv <= 0:
        return False
    try:
        from ..plan_policy import resolve_effective_reviews
        req_ext = resolve_effective_reviews(plan).get("required_ext_engines") or []
        stamps = plan.get("ext_review_stamps") or {}
        return bool(req_ext) and any(int(stamps.get(eng) or 0) != cv for eng in req_ext)
    except Exception:
        return False


def build_host_self_audit_hint(state_dir: Path | None, *, modes=None) -> str:
    try:
        _, _, audit = modes or effective_scout_modes(state_dir)
        audit_hint = SCOUT_AUDIT_HINTS[audit]
        return f"{HOST_SELF_AUDIT_HINT}\n{audit_hint}" if audit_hint else HOST_SELF_AUDIT_HINT
    except Exception:
        return HOST_SELF_AUDIT_HINT


def _active_plan_for_prompt(state_dir: Path | None, *, project_id: str = "") -> dict[str, Any] | None:
    if state_dir is None:
        return None
    try:
        from .. import plan_store

        return plan_store.get_active_plan(state_dir, project_id)
    except Exception:
        return None


def _pending_plan_for_prompt(state_dir: Path | None, *, project_id: str = "") -> dict[str, Any] | None:
    if state_dir is None:
        return None
    try:
        from .. import plan_store

        for p in plan_store.list_plans(state_dir, project_id=project_id, include_archived=False):
            if p.get("status") == "pending_approval":
                return p
        return None
    except Exception:
        return None


def _pending_plan_fp(plan: dict[str, Any] | None) -> tuple[str, int]:
    if not isinstance(plan, dict) or not plan.get("id"):
        return ("", 0)
    return (str(plan["id"]), int(plan.get("revision") or 1))


def build_pending_plan_line(plan: dict[str, Any] | None) -> str:
    if not isinstance(plan, dict) or not plan.get("id"):
        return ""
    pid = str(plan["id"])
    rev = int(plan.get("revision") or 1)
    title = str(plan.get("title") or "").strip()[:36]
    return f"[PENDING_PLAN #{pid}@{rev} | {title} | 待审批(改方案须同步plan_upsert)]"


def _active_plan_fp(plan: dict[str, Any] | None) -> tuple[str, int, str, str, str, str]:
    if not isinstance(plan, dict) or not plan.get("id"):
        return ("", 0, "", "", "", "")
    in_prog = next(
        (s for s in (plan.get("steps") or []) if isinstance(s, dict) and s.get("status") == "in_progress"),
        None,
    )
    step_id = str(in_prog.get("id") or "") if in_prog else ""
    return (
        str(plan["id"]),
        int(plan.get("approved_revision") or 0),
        str(plan.get("status") or ""),
        step_id,
        str(plan.get("review_timing") or "end"),
        str(plan.get("commit_mode") or "manual"),
    )


def build_active_plan_line(plan: dict[str, Any] | None) -> str:
    if not isinstance(plan, dict) or not plan.get("id"):
        return ""
    pid = str(plan["id"])
    arev = int(plan.get("approved_revision") or 0)
    title = str(plan.get("title") or "").strip()[:36]
    raw_commit = str(plan.get("commit_mode") or "manual").strip().lower()
    commit_label = "逐段提" if raw_commit == "auto_step" else "完工提" if raw_commit in ("auto_end", "auto") else "手动"
    raw_timing = str(plan.get("review_timing") or "end").strip().lower()
    timing_label = "逐段审" if raw_timing == "per_step" else "统一审"
    in_prog = next(
        (s for s in (plan.get("steps") or []) if isinstance(s, dict) and s.get("status") == "in_progress"),
        None,
    )
    author = str((in_prog.get("author_engine") if in_prog else "") or plan.get("author_engine") or "auto").strip()
    step_revs = in_prog.get("reviewer_engines") if isinstance(in_prog, dict) else None
    if isinstance(step_revs, list) and step_revs:
        reviewer = "+".join(str(x).strip() for x in step_revs if str(x).strip()) or "无"
    else:
        reviewer = str(plan.get("reviewer_engine") or "无").strip() or "无"
    step_part = ""
    if in_prog:
        sid = str(in_prog.get("id") or "")
        stitle = str(in_prog.get("title") or "").strip()[:24]
        note = str(in_prog.get("note") or "").strip()
        if note.startswith("[中断"):
            step_part = f" | 续做={sid}:{stitle}"
        else:
            step_part = f" | 进行中={sid}:{stitle}"
    return f"[ACTIVE_PLAN #{pid}@{arev} | {title} | 写={author} | 核={reviewer} | 审={timing_label} | 提={commit_label}{step_part}]"


def policy_fingerprint(
    cfg: dict[str, Any] | EffectivePolicy,
    state_dir: Path | None = None,
    *,
    active_plan: dict[str, Any] | None = None,
    pending_plan: dict[str, Any] | None = None,
    project_id: str = "",
    plan_mode: str | None = None,
) -> tuple[Any, ...]:
    """Write-side Scout audit changes have their own deduplication slot."""
    policy = cfg if isinstance(cfg, EffectivePolicy) else resolve_effective_policy(state_dir, cfg=cfg)
    plan = active_plan if active_plan is not None else _active_plan_for_prompt(state_dir, project_id=project_id)
    pending = pending_plan if pending_plan is not None else _pending_plan_for_prompt(state_dir, project_id=project_id)
    pm = str(plan_mode).strip().lower() if plan_mode is not None else _get_plan_mode(state_dir)
    base = (
        policy.collab_mode, policy.collab_plugin_enabled,
        policy.codex_enabled, policy.codex_auto_call, policy.agy_enabled, policy.agy_auto_call,
        policy.gemini_web_enabled, policy.copilot_web_enabled,
        policy.review_mode, policy.cw_review_mode, policy.git_auto_commit,
        policy.scout_plugin_enabled, policy.scout_read_mode,
        pm,
    )
    pfp = _active_plan_fp(plan)
    ppfp = _pending_plan_fp(pending)
    extra = tuple(x for x in (pfp if pfp[0] else None, ("pending", *ppfp) if ppfp[0] else None) if x is not None)
    return (*base, *extra) if extra else base


def build_policy_constraint_line(
    cfg: dict[str, Any] | EffectivePolicy,
    *,
    active_plan: dict[str, Any] | None = None,
) -> str:
    policy = cfg if isinstance(cfg, EffectivePolicy) else resolve_effective_policy(None, cfg=cfg)
    gw_rev = policy.review_mode if policy.gemini_web_enabled else "off"
    cw_rev = policy.cw_review_mode if policy.copilot_web_enabled else "off"
    has_plan = isinstance(active_plan, dict) and bool(active_plan.get("id"))
    parts: list[str] = []
    if not policy.collab_enabled:
        parts.append("多模型协作=关（主控自行处理，显式指定除外）")
    if not has_plan:
        if gw_rev == "off" and cw_rev == "off":
            parts.append("外审=关（规划/分工块禁主动列外审，核验仅写无审核/自核，显式要求除外）")
        elif gw_rev == "off":
            parts.append("外审=单路（仅启用Copilot，已关闭路径禁主动列审）")
        elif cw_rev == "off":
            parts.append("外审=单路（仅启用Gemini，已关闭路径禁主动列审）")

    manual_engines: list[str] = []
    if policy.codex_enabled and not policy.codex_auto_call:
        manual_engines.append("codex")
    if policy.agy_enabled and not policy.agy_auto_call:
        manual_engines.append("agy")
    if manual_engines:
        parts.append(f"手动引擎={'/'.join(manual_engines)}（仅显式指定时调用）")

    if not has_plan:
        if policy.git_auto_commit:
            parts.append("自动提交=开（仅限本轮验证通过的本地改动，不含 push/amend/reset）")
        else:
            parts.append("自动提交=关（仅显式指令时提交）")

    return ("[POLICY] " + "｜".join(parts)) if parts else ""


def build_turn_dispatch_reminder(
    state_dir: Path | None,
    *,
    policy: EffectivePolicy | None = None,
    project_id: str = "",
) -> tuple[str, tuple[Any, ...] | None]:
    """Return dynamic dispatchReminder text and behavioral policy fingerprint."""
    if state_dir is None:
        return TURN_DISPATCH_REMINDER, None
    policy = policy or resolve_effective_policy(state_dir)
    plan_mode = _get_plan_mode(state_dir)
    active_plan = _active_plan_for_prompt(state_dir, project_id=project_id)
    pending_plan = _pending_plan_for_prompt(state_dir, project_id=project_id)
    plan_line = build_active_plan_line(active_plan)
    pending_line = build_pending_plan_line(pending_plan)
    scout = SCOUT_READ_HINTS[policy.scout_read_mode]
    policy_line = build_policy_constraint_line(policy, active_plan=active_plan)
    if plan_mode == "off":
        lines: tuple[str, ...] = (TURN_DISPATCH_REMINDER, ROUTE_OFF_LINE, plan_line, pending_line, scout, policy_line)
    elif active_plan is not None:
        lines = (TURN_DISPATCH_REMINDER, plan_line, ACTIVE_PLAN_LOCK_LINE, scout, policy_line)
    elif pending_plan is not None:
        lines = (TURN_DISPATCH_REMINDER, pending_line, PENDING_PLAN_RULE_LINE, scout, policy_line)
    else:
        no_plan_line = (
            f"[PLAN_MODE|{plan_mode}] 新任务独立分级（低宿主/中≤11轮分身/高按授权选引擎），"
            "先只读侦察必要范围，写前须经 plan_upsert(submit=True) 明确文件/执行方/审核方/提交方式，审批激活后执行。"
        )
        lines = (TURN_DISPATCH_REMINDER, no_plan_line, scout, policy_line)
    fp = policy_fingerprint(
        policy, state_dir, active_plan=active_plan, pending_plan=pending_plan, project_id=project_id, plan_mode=plan_mode,
    )
    return "\n".join(filter(None, lines)), fp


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
    plan_mode: str | None = None,
) -> str:
    pm = str(plan_mode).strip() if plan_mode is not None else ""
    if not codex_enabled and not agy_enabled and not gemini_web_enabled and not copilot_web_enabled:
        off_segs = ["engines=off"]
        if git_auto_commit is not None:
            off_segs.append(f"gitCommit={'auto' if git_auto_commit else 'manual'}")
        if pm:
            off_segs.append(f"planMode={pm}")
        return "[PILOT_GUARD | " + " | ".join(off_segs) + "]"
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
    if pm:
        segments.append(f"planMode={pm}")
    return "[PILOT_GUARD | " + " | ".join(segments) + "]"


def build_write_tool_pilot_guard(
    state_dir: Path,
    *,
    policy: EffectivePolicy | None = None,
    changed_files: list[str] | tuple[str, ...] = (),
    diff_lines: int | None = None,
) -> str:
    """Lightweight real-time PILOT_GUARD watermark for direct file-edit tools."""
    from .delegate_guard import classify_closed_loop_review

    policy = policy or resolve_effective_policy(state_dir)
    web_on = policy.gemini_web_enabled
    cw_on = policy.copilot_web_enabled
    review_tag, _ = classify_closed_loop_review(
        policy.review_mode,
        gemini_web_enabled=web_on,
        changed_files=changed_files,
        diff_lines=diff_lines,
    )
    cw_review_tag, _ = classify_closed_loop_review(
        policy.cw_review_mode,
        gemini_web_enabled=cw_on,
        changed_files=changed_files,
        diff_lines=diff_lines,
    )
    from ..plan_gate import get_plan_mode

    return format_pilot_guard_watermark(
        codex_enabled=policy.codex_enabled,
        agy_enabled=policy.agy_enabled,
        gemini_web_enabled=web_on,
        copilot_web_enabled=cw_on,
        closed_loop_review=review_tag,
        copilot_closed_loop_review=cw_review_tag,
        codex_auto_call=policy.codex_auto_call,
        agy_auto_call=policy.agy_auto_call,
        git_auto_commit=policy.git_auto_commit,
        plan_mode=get_plan_mode(state_dir),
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
    policy = resolve_effective_policy(state_dir) if state_dir is not None else None
    project_id = str(session.get("project") or "") if isinstance(session, dict) else ""
    reminder_text, fp = build_turn_dispatch_reminder(state_dir, policy=policy, project_id=project_id)
    if key:
        policy_claimed = _claim_turn_slot(_SEEN_REMINDER_KEYS, ("policy", fp), turn_key=key, max_entries=max_entries)
    else:
        sess_tok = str(session.get("token") or "").strip() if isinstance(session, dict) else ""
        policy_claimed = _claim_unknown_turn_slot(sess_tok, fp, max_entries=max_entries)

    scene_lines: list[str] = []
    if key:
        hints = _read_verified_scene_hints(key, session=session)
        active_plan = _active_plan_for_prompt(state_dir, project_id=project_id)
        if "roundtable" in hints and _claim_scene_slot(key, "roundtable", max_entries=max_entries):
            scene_lines.append(ROUNDTABLE_SCENE_PROMPT)
        if ("review" in hints or _active_plan_needs_ext_review(active_plan)) and _claim_scene_slot(
            key, "review", max_entries=max_entries
        ):
            scene_lines.append(REVIEW_SOP_SCENE_PROMPT)

    blocks = ([reminder_text] if policy_claimed else []) + scene_lines
    if not blocks:
        return raw
    combined_text = "\n".join(blocks)
    if policy_claimed and state_dir is not None:
        trigger_host_quota_refresh_async(state_dir, trigger="mcp_first_call")

    def _next_pilot_guard() -> str:
        if not policy_claimed or state_dir is None:
            return ""
        try:
            wm = build_write_tool_pilot_guard(state_dir, policy=policy)
            if _claim_turn_slot(_SEEN_PILOT_GUARD_VALUES, wm, turn_key=key, max_entries=max_entries):
                return wm
        except Exception:
            pass
        return ""

    if isinstance(raw, str):
        wm = "" if "[PILOT_GUARD |" in raw else _next_pilot_guard()
        return f"{raw}\n{combined_text}\n{wm}" if wm else f"{raw}\n{combined_text}"
    if is_content_list:
        has_wm = any("[PILOT_GUARD |" in item for item in raw if isinstance(item, str))
        wm = "" if has_wm else _next_pilot_guard()
        block = f"{combined_text}\n{wm}" if wm else combined_text
        return [*raw, block]
    out = dict(raw)
    out.setdefault("dispatchReminder", combined_text)
    if "pilotGuard" not in out:
        wm = _next_pilot_guard()
        if wm:
            out["pilotGuard"] = wm
    return out
