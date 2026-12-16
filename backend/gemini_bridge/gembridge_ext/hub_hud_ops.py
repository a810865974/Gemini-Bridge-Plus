"""HUD batch reads, operation cards, and archived activity."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import time
from typing import Any

from ..settings import read_json
from .checkpoints import CheckpointStore
from .multi_engine.common import LIVE_PREVIEW_CHARS


@lru_cache(maxsize=8)
def _hud_checkpoint_store(root: Path) -> CheckpointStore:
    return CheckpointStore(root)


def _hud_read(read, *args, **kwargs):
    try:
        return read(*args, **kwargs)
    except Exception:
        return None


def _active_chat_for_hud(*, probe: bool = True) -> dict[str, Any] | None:
    try:
        from .gemini_chat_probe import get_active_gemini_chat, peek_cached_gemini_chat
        return get_active_gemini_chat(max_age=1.5) if probe else peek_cached_gemini_chat(max_age=5.0)
    except Exception:
        return None


def _load_hud_max_items(directory: Path) -> int:
    """Return configured max activity rows for Sidecar HUD (0 = unlimited, default 300)."""
    raw = read_json(directory / "desktop_prefs.json", {})
    if isinstance(raw, dict) and "hudMaxItems" in raw and raw.get("hudMaxItems") not in (None, ""):
        try:
            val = int(raw.get("hudMaxItems"))
            if val >= 0:
                return min(val, 100000)
        except (TypeError, ValueError):
            pass
    return 300


def _resolve_hud_limit(directory: Path, request: dict[str, Any]) -> tuple[int, int]:
    """Return (card_limit, fetch_limit) where 0 means unlimited."""
    req_raw = request.get("limit")
    if req_raw not in (None, ""):
        req_lim = int(req_raw)
        if req_lim <= 0:
            return 0, 0
        return req_lim, max(req_lim, 80)
    max_items = _load_hud_max_items(directory)
    if max_items == 0:
        return 0, 0
    card_lim = max(40, max_items)
    return card_lim, max(card_lim, 80)


def _hud_cards(page: dict[str, Any], org: dict[str, Any], limit: int, *, apply_hud_org) -> dict[str, Any]:
    filtered, archived_count = apply_hud_org(page.get("items") or [], org, archived_only=False)
    items = filtered if limit <= 0 else filtered[:limit]
    return {
        **page,
        "items": items,
        "count": len(items),
        "activeCount": sum(1 for item in items if item.get("isActive")),
        "archivedCount": archived_count,
    }


def _ops_activity(directory: Path, store, *, get_multi_engine_manager) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    max_items = _load_hud_max_items(directory)
    activity: list[dict[str, Any]] = []
    if store is not None:
        target = 100000 if max_items == 0 else max_items
        cursor = None
        from contextlib import nullcontext
        with (store.read_snapshot() if hasattr(store, "read_snapshot") else nullcontext()) as snapshot:
            options = {"snapshot": snapshot} if snapshot is not None else {}
            while len(activity) < target:
                page_sz = min(200, target - len(activity))
                page = _hud_read(lambda: store.activity(cursor, limit=page_sz, **options))
                if not isinstance(page, dict) or not page.get("items"):
                    break
                activity.extend(page["items"])
                cursor = page.get("nextCursor")
                if not cursor:
                    break
    usage_limit = 5000 if max_items == 0 else max(240, max_items)
    usage = (_hud_read(store.list_engine_usage, limit=usage_limit) or []) if store is not None else []
    live_jobs = _hud_read(lambda: get_multi_engine_manager(directory).list_jobs(limit=60, include_running=True)) or []
    return activity, [*live_jobs, *usage]


def hud_batch(
    directory: Path,
    request: dict[str, Any],
    *,
    _ops_activity,
    _hud_cards,
    load_hud_org,
    build_ops_groups,
    build_unified_timeline,
) -> dict[str, Any]:
    from ..control_store import Store
    from ..native_host import dashboard, health

    instance, service = _hud_read(health, directory) or (None, {})
    ctrl_path = directory / "control.sqlite3"
    store = _hud_read(Store, ctrl_path, note_instance=instance or "") if _hud_read(ctrl_path.is_file) else None
    status = _hud_read(dashboard, directory, store if instance else None, instance, service)
    approvals = _hud_read(store.approvals) if instance and store is not None else None

    org = _hud_read(load_hud_org, directory)
    checkpoints = _hud_read(lambda: _hud_checkpoint_store((directory / "checkpoints").resolve()).list_checkpoints(limit=100))
    limits = _hud_read(lambda: _resolve_hud_limit(directory, request))
    ops = timeline = None
    if org is not None and checkpoints is not None and limits is not None:
        limit, fetch_limit = limits

        def read_ops() -> dict[str, Any]:
            activity, usage = _ops_activity(directory, store)
            grouped = build_ops_groups(
                (status or {}).get("activeCalls") or [], activity, checkpoints=checkpoints,
                engine_usage=usage, limit=fetch_limit, lang=str(request.get("lang") or "zh-CN"),
                include_heavy_previews=False, active_chat=_active_chat_for_hud(),
            )
            return _hud_cards(grouped, org, limit)

        def read_timeline() -> dict[str, Any]:
            tl_limit = 10000 if fetch_limit <= 0 else fetch_limit
            page = build_unified_timeline(directory, None, limit=tl_limit, checkpoints=checkpoints)
            return _hud_cards(page, org, limit)

        ops = _hud_read(read_ops)
        timeline = _hud_read(read_timeline)
    return {"dashboard": status, "approvals": approvals, "ops": ops, "timeline": timeline}


def read_ops_live(directory: Path, request: dict[str, Any], *, get_multi_engine_manager) -> dict[str, Any]:
    requested = request.get("jobIds")
    if requested is not None and not isinstance(requested, list):
        raise ValueError("jobIds must be a list")
    manager = get_multi_engine_manager(directory)
    if requested is None:
        job_ids = [job["jobId"] for job in manager.list_jobs(limit=0, include_running=True)]
    else:
        job_ids = dict.fromkeys(jid.strip() for jid in requested if isinstance(jid, str) and jid.strip())

    jobs = []
    needs_full_refresh = False
    now = time.time()
    live_prompts_by_id: dict[str, dict[str, Any]] | None = None

    def _get_live_prompts() -> dict[str, dict[str, Any]]:
        nonlocal live_prompts_by_id
        if live_prompts_by_id is not None:
            return live_prompts_by_id
        live_prompts_by_id = {}
        ctrl_path = directory / "control.sqlite3"
        if ctrl_path.is_file():
            try:
                from ..control_store import Store

                for row in Store(ctrl_path).list_live_engine_prompts():
                    jid = str(row.get("jobId") or "").strip()
                    if jid:
                        live_prompts_by_id[jid] = row
            except Exception:
                pass
        return live_prompts_by_id

    for job_id in job_ids:
        job = manager.get_job(job_id)
        running = bool(job and job.get("status") == "running" and not job.get("finishedTs"))
        if not running:
            if requested is None:
                continue
            needs_full_refresh = True
        lp: dict[str, Any] | None = None
        if job is None:
            lp = _get_live_prompts().get(job_id)
            if lp is None:
                continue
            src = lp
        else:
            src = job
            has_take_pending = src.get("takeUiSummaryStatus") == "pending" or (
                "[[GEMINI_TAKE]]" in str(src.get("promptPreview") or "")
                and src.get("takeUiSummaryStatus") not in ("ready", "skipped_short")
            )
            if src.get("promptUiSummaryStatus") not in ("ready", "skipped_short") or has_take_pending:
                lp = _get_live_prompts().get(job_id)
        started = src.get("startedTs") or src.get("createdTs") or 0.0
        finished = src.get("finishedTs") or 0.0
        duration = src.get("durationMs")
        if duration is None:
            duration = max(0, int(((finished or now) - started) * 1000)) if started else 0
        progress = src.get("progress") or ""
        live_text = src.get("liveText") or ""
        summary = str(src.get("summaryPreview") or src.get("digest") or "")[:LIVE_PREVIEW_CHARS]
        p_status = str(src.get("promptUiSummaryStatus") or "")
        p_summary = str(src.get("promptUiSummary") or "")
        p_model = str(src.get("promptUiSummaryModel") or "")
        if lp is not None and lp.get("promptUiSummaryStatus") and p_status in ("", "pending"):
            p_status = str(lp.get("promptUiSummaryStatus") or "")
            p_summary = str(lp.get("promptUiSummary") or "")
            p_model = str(lp.get("promptUiSummaryModel") or "")
        t_status = str(src.get("takeUiSummaryStatus") or "")
        t_summary = str(src.get("takeUiSummary") or "")
        t_model = str(src.get("takeUiSummaryModel") or "")
        if lp is not None and lp.get("takeUiSummaryStatus") and t_status in ("", "pending"):
            t_status = str(lp.get("takeUiSummaryStatus") or "")
            t_summary = str(lp.get("takeUiSummary") or "")
            t_model = str(lp.get("takeUiSummaryModel") or "")
        jobs.append({
            "jobId": job_id,
            "engine": src.get("engine") or "",
            "model": src.get("model") or "",
            "effort": src.get("effort") or "",
            "status": src.get("status") or "",
            "progress": progress,
            "liveText": live_text,
            "summaryPreview": summary or live_text or (progress if running else ""),
            "durationMs": duration,
            "tokenUsage": src.get("tokenUsage"),
            "quotaAfter": src.get("quotaAfter"),
            "fullLogPath": src.get("fullLogPath") or "",
            "startedTs": started,
            "finishedTs": finished,
            "promptUiSummary": p_summary,
            "promptUiSummaryModel": p_model,
            "promptUiSummaryStatus": p_status,
            "takeUiSummary": t_summary,
            "takeUiSummaryModel": t_model,
            "takeUiSummaryStatus": t_status,
        })
    return {"groupId": request.get("groupId"), "jobs": jobs, "needsFullRefresh": needs_full_refresh}


def read_ops(
    op: str,
    request: dict[str, Any],
    directory: Path,
    *,
    _ops_activity,
    _hud_cards,
    load_hud_org,
    build_ops_groups,
    build_unified_timeline,
    apply_hud_org,
) -> dict[str, Any]:
    from ..control_store import Store
    from ..native_host import health

    active_calls: list[dict[str, Any]] = []
    store = None
    ctrl_path = directory / "control.sqlite3"
    if ctrl_path.is_file():
        instance, _service = health(directory)
        store = Store(ctrl_path, note_instance=instance or "")
        if instance:
            try:
                active_calls = store.dashboard(instance).get("activeCalls") or []
            except Exception:
                active_calls = []
    recent_activity, engine_usage = _ops_activity(directory, store)
    cp_store = _hud_checkpoint_store((directory / "checkpoints").resolve())
    cps = cp_store.list_checkpoints(limit=100)
    lang = str(request.get("lang") or "zh-CN")
    org = load_hud_org(directory)
    if op == "ops.groups":
        limit, fetch_limit = _resolve_hud_limit(directory, request)
        grouped = build_ops_groups(
            active_calls, recent_activity, checkpoints=cps, engine_usage=engine_usage,
            limit=fetch_limit, lang=lang, include_heavy_previews=False,
            active_chat=_active_chat_for_hud(),
        )
        return _hud_cards(grouped, org, limit)
    if op == "hud.archive.list":
        grouped = build_ops_groups(active_calls, recent_activity, checkpoints=cps, engine_usage=engine_usage, limit=120, lang=lang)
        arch_ops, _ = apply_hud_org(grouped.get("items") or [], org, archived_only=True)
        raw_tl = build_unified_timeline(directory, cp_store, limit=120)
        arch_tl, _ = apply_hud_org(raw_tl.get("items") or [], org, archived_only=True)
        return {
            "ops": arch_ops,
            "timeline": arch_tl,
            "archivedChats": org.get("archivedChats") or [],
            "archivedCards": org.get("archivedCards") or [],
        }
    group_id = str(request.get("groupId") or "").strip()
    grouped = build_ops_groups(
        active_calls, recent_activity, checkpoints=cps, engine_usage=engine_usage,
        limit=0, lang=lang, active_chat=_active_chat_for_hud(probe=False),
    )
    # Allow viewing details for both active and archived items
    active_items, _ = apply_hud_org(grouped.get("items") or [], org, archived_only=False)
    arch_items, _ = apply_hud_org(grouped.get("items") or [], org, archived_only=True)
    items = [*active_items, *arch_items]
    card = next((x for x in items if x.get("id") == group_id), None)
    if card is None and group_id.startswith("ops_") and group_id != "ops_":
        step_id = group_id.removeprefix("ops_")
        call_id = step_id.removeprefix("live_")
        card = next((item for item in items if any(
            step.get("id") in (step_id, call_id)
            or step.get("callId") == call_id
            or step_id in step.get("aliases", ())
            or call_id in step.get("aliases", ())
            for step in item["steps"]
        )), None)
        if card is None:
            chat_id = request.get("chatId")
            turn_id = request.get("turnId")
            job_ids = request.get("jobIds")
            matches = [item for item in items if not chat_id or item.get("chatId") == chat_id]
            jobs = [item for item in matches if isinstance(job_ids, list) and any(
                job_id in job_ids
                for step in item["steps"]
                if (job_id := step.get("jobId") or (step.get("jobRef") or {}).get("jobId"))
            )]
            turns = [item for item in matches if turn_id and item.get("turnId") == turn_id]
            if len(jobs) == 1:
                card = jobs[0]
            elif len(turns) == 1:
                card = turns[0]
    if card is None and items and not group_id:
        card = items[0]
    diffs: list[dict[str, Any]] = []
    if card and card.get("checkpointIds"):
        diff_res = cp_store.diff_checkpoints_batch(card["checkpointIds"])
        diffs = (diff_res.get("diffs") or []) if isinstance(diff_res, dict) else []
    return {"card": card, "diffs": diffs}
