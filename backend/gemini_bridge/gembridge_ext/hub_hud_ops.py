"""HUD batch reads, operation cards, and archived activity."""
from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import threading
import time
from typing import Any

from . import hud_card_marks, hud_org, live_file_index, multi_engine, ops_groups, plan_gate, plan_store, project_memory_distiller, task_progress
from .chat_sync_scheduler import resume_pending
from .chat_transcripts import get_chat_revision
from .hub_chat_ops import _annotate_chat_catch_up, _detail_chat_payload, _handle_detail_chat_action
from .checkpoints import CheckpointStore
from .desktop_prefs import load_hud_max_items
from .multi_engine.common import LIVE_PREVIEW_CHARS, QUOTA_CACHE_FILENAME
from .multi_engine.live_file_diff import build_live_file_diff, resolve_safe_live_path


@lru_cache(maxsize=8)
def _hud_checkpoint_store(root: Path) -> CheckpointStore:
    return CheckpointStore(root)


def _hud_read(read, *args, **kwargs):
    try:
        return read(*args, **kwargs)
    except Exception:
        return None


def _active_chat_for_hud(*, probe: bool = True) -> ops_groups.ChatSnapshots:
    try:
        from .gemini_chat_probe import get_active_gemini_chat, peek_cached_gemini_chat
        from .gemini_client_state import list_chat_snapshots

        active = get_active_gemini_chat(max_age=1.5) if probe else peek_cached_gemini_chat(max_age=5.0)
        # Bound stale Stop indicators when a background tab disappears without a final observation.
        cutoff = time.time() - 180.0
        background = [
            snap for snap in list_chat_snapshots()
            if snap["isGenerating"] and snap["observedAt"] >= cutoff and snap["chatId"] != (active or {}).get("chatId")
        ]
        return [*background, active] if active else background
    except Exception:
        return None


def _parse_chat_limits(raw: Any) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for k, v in raw.items():
        key = str(k or "").strip()
        if not key:
            continue
        try:
            lim = int(v)
        except (TypeError, ValueError):
            continue
        if lim > 0:
            out[key] = min(2000, lim)
    return out


def _chat_bucket_key(item: dict[str, Any]) -> str:
    ck = str(item.get("chatKey") or "").strip()
    if ck:
        return ck
    cid = str(item.get("chatId") or "").strip()
    if cid:
        return cid
    title = str(item.get("chatTitle") or "").strip()
    if title:
        return f"title:{title}"
    return "legacy"


def _build_group_cards(
    hud_cards_fn,
    grouped: dict[str, Any],
    org: dict[str, Any],
    limit: int,
    *,
    max_items: int,
    meta: dict[str, Any],
    per_chat: bool,
    chat_limits: dict[str, int],
) -> dict[str, Any]:
    return hud_cards_fn(
        grouped,
        org,
        limit,
        page_size=max_items,
        db_has_more=bool(meta.get("hasMoreActivity")),
        per_chat=per_chat,
        chat_limits=chat_limits or None,
        chat_db_has_more=meta.get("chatHasMore") if isinstance(meta.get("chatHasMore"), dict) else None,
    )


def _stat_sig(path: Path) -> tuple[int, int]:
    try:
        st = path.stat()
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return (0, 0)


_HUD_STATE_VER_CACHE_LOCK = threading.Lock()
# Maps (db_path_norm, conn_token) -> (data_version, next_pending_exp, db_sig, non_db_key, version_str)
_HUD_STATE_VER_CACHE: dict[
    tuple[str, int], tuple[int, float | None, tuple[Any, ...], tuple[Any, ...], str]
] = {}
_HUD_STATE_VER_CACHE_MAX = 64
_CHAT_REV_ERR_LOCK = threading.Lock()
_CHAT_REV_ERR_SEQ = 0


def _next_err_ns() -> int:
    global _CHAT_REV_ERR_SEQ
    now_ns = time.monotonic_ns()
    with _CHAT_REV_ERR_LOCK:
        if now_ns <= _CHAT_REV_ERR_SEQ:
            now_ns = _CHAT_REV_ERR_SEQ + 1
        _CHAT_REV_ERR_SEQ = now_ns
        return now_ns

def read_sqlite_data_version(conn) -> int:
    """Read SQLite PRAGMA data_version as a lightweight cross-connection mutation counter."""
    row = conn.execute("PRAGMA data_version").fetchone()
    return int(row[0] or 0) if row else 0


def read_hud_rev(conn) -> int | None:
    """Read the unified monotonic HUD revision counter from state_meta (None if unmigrated)."""
    try:
        row = conn.execute("SELECT v FROM state_meta WHERE k='hud_rev'").fetchone()
        return int(row[0] or 0) if row is not None else None
    except Exception:
        return None


def _query_hud_db_sig(db, now_ts: float) -> tuple[tuple[Any, ...], float | None]:
    hud_rev = read_hud_rev(db)
    rev_token: Any = hud_rev if hud_rev is not None else ("dv", read_sqlite_data_version(db))
    try:
        row = db.execute(
            "SELECT MIN(expires) FROM approvals WHERE status='pending' AND expires>?",
            (now_ts,),
        ).fetchone()
        next_exp = float(row[0]) if (row is not None and row[0] is not None) else None
    except Exception:
        next_exp = None
    return (rev_token, next_exp), next_exp


def _hash_hud_state_version(
    lang: str,
    limit_norm: str,
    per_chat: bool,
    chat_limits_norm: list[tuple[str, int]],
    max_chats_norm: str,
    include_timeline: bool,
    instance_str: str,
    chat_sig: Any,
    db_sig: tuple[Any, ...],
    live_jobs_sig: list[tuple[str, str, str]],
    file_sigs: list[tuple[Any, Any]],
) -> str:
    payload = json.dumps(
        [
            lang, limit_norm, per_chat, chat_limits_norm, max_chats_norm, include_timeline,
            instance_str, chat_sig, db_sig, live_jobs_sig, file_sigs,
        ],
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return "v1:" + hashlib.sha1(payload.encode("ascii")).hexdigest()[:16]


def _live_jobs_state_sig(directory: Path, get_multi_engine_manager) -> tuple[tuple[str, str, str], ...]:
    if get_multi_engine_manager is None:
        return ()

    def _read() -> tuple[tuple[str, str, str], ...]:
        mgr = get_multi_engine_manager(directory)
        sig_fn = getattr(mgr, "jobs_state_signature", None)
        if callable(sig_fn):
            return tuple(sig_fn(limit=60, include_running=True))
        live_jobs = mgr.list_jobs(limit=60, include_running=True) or []
        return tuple(
            (str(j.get("jobId") or ""), str(j.get("status") or ""), str(j.get("progress") or ""))
            for j in live_jobs
            if isinstance(j, dict)
        )

    return _hud_read(_read) or ()


def _hud_state_version(
    directory: Path,
    request: dict[str, Any],
    *,
    instance: str | None,
    store,
    active_chat: ops_groups.ChatSnapshots,
    get_multi_engine_manager=None,
) -> str:
    """Compute a lightweight ETag/version signature for hud.batch 304 short-circuiting."""
    lang = str(request.get("lang") or "zh-CN")
    req_limit = request.get("limit")
    limit_norm = "" if req_limit in (None, "") else str(req_limit)
    per_chat = bool(request.get("perChat"))
    chat_limits_norm = sorted(_parse_chat_limits(request.get("chatLimits")).items())
    max_chats_raw = request.get("maxChats")
    max_chats_norm = "" if max_chats_raw in (None, "") else str(max_chats_raw)
    include_timeline = bool(request.get("includeTimeline"))
    instance_str = str(instance or "")
    snapshots = [active_chat] if isinstance(active_chat, dict) else active_chat or []
    chat_sig = tuple(
        (str(snap.get("chatId") or ""), str(snap.get("turnId") or ""), bool(snap.get("isGenerating")))
        for snap in snapshots
    )

    live_jobs_sig = _live_jobs_state_sig(directory, get_multi_engine_manager)

    chat_rev = _hud_read(get_chat_revision, directory)
    chat_rev_sig: Any = chat_rev if chat_rev is not None else ("err", _next_err_ns())
    file_sigs = [
        ("chat_revision", chat_rev_sig),
        ("live_files_rev", _hud_read(live_file_index.files_rev) or 0),
        ("waiting_plan_id", _hud_read(plan_gate.get_waiting_plan_id) or ""),
        ("plan_project", str(request.get("projectId") or "").strip()),
        _stat_sig(directory / "projects.json"),
        _stat_sig(directory / "desktop_prefs.json"),
        _stat_sig(directory / "hud_org.json"),
        hud_card_marks.marks_state_sig(directory),
        project_memory_distiller.digests_state_sig(directory),
        _stat_sig(directory / QUOTA_CACHE_FILENAME),
        _stat_sig(directory / "checkpoints"),
    ]
    if include_timeline:
        file_sigs.append(_stat_sig(directory / "task_progress.json"))

    non_db_key = (
        lang, limit_norm, per_chat, tuple(chat_limits_norm), max_chats_norm,
        include_timeline, instance_str, chat_sig, tuple(live_jobs_sig), tuple(file_sigs),
    )

    db_sig: tuple[Any, ...] = ()
    cache_key: tuple[str, int] | None = None
    data_ver = 0
    next_exp: float | None = None
    if store is not None and hasattr(store, "read_snapshot"):
        try:
            now_ts = time.time()
            with store.read_snapshot() as db:
                conn_token = (
                    store.current_ro_conn_token(db)
                    if hasattr(store, "current_ro_conn_token")
                    else None
                )
                if conn_token is not None:
                    db_path_norm = os.path.normcase(
                        os.path.abspath(str(getattr(store, "path", directory / "control.sqlite3")))
                    )
                    cache_key = (db_path_norm, conn_token)
                    data_ver = read_sqlite_data_version(db)
                    if data_ver > 0:
                        with _HUD_STATE_VER_CACHE_LOCK:
                            cached = _HUD_STATE_VER_CACHE.get(cache_key)
                        if (
                            cached is not None
                            and cached[0] == data_ver
                            and (cached[1] is None or now_ts < cached[1])
                        ):
                            if cached[3] == non_db_key:
                                return cached[4]
                            ver = _hash_hud_state_version(
                                lang, limit_norm, per_chat, chat_limits_norm, max_chats_norm,
                                include_timeline, instance_str, chat_sig, cached[2],
                                live_jobs_sig, file_sigs,
                            )
                            with _HUD_STATE_VER_CACHE_LOCK:
                                _HUD_STATE_VER_CACHE[cache_key] = (
                                    data_ver, cached[1], cached[2], non_db_key, ver,
                                )
                            return ver
                db_sig, next_exp = _query_hud_db_sig(db, now_ts)
        except Exception:
            cache_key = None
            db_sig = (_stat_sig(directory / "control.sqlite3"), _stat_sig(directory / "control.sqlite3-wal"))
    else:
        db_sig = (_stat_sig(directory / "control.sqlite3"), _stat_sig(directory / "control.sqlite3-wal"))

    ver = _hash_hud_state_version(
        lang, limit_norm, per_chat, chat_limits_norm, max_chats_norm,
        include_timeline, instance_str, chat_sig, db_sig, live_jobs_sig, file_sigs,
    )
    if cache_key is not None and data_ver > 0:
        with _HUD_STATE_VER_CACHE_LOCK:
            if len(_HUD_STATE_VER_CACHE) >= _HUD_STATE_VER_CACHE_MAX and cache_key not in _HUD_STATE_VER_CACHE:
                _HUD_STATE_VER_CACHE.pop(next(iter(_HUD_STATE_VER_CACHE)), None)
            _HUD_STATE_VER_CACHE[cache_key] = (data_ver, next_exp, db_sig, non_db_key, ver)
    return ver


def _resolve_hud_limit(
    directory: Path, request: dict[str, Any], *, max_items: int | None = None
) -> tuple[int, int]:
    """Return (card_limit, fetch_limit) where 0 means unlimited."""
    req_raw = request.get("limit")
    card_lim = (
        int(req_raw)
        if req_raw not in (None, "")
        else (load_hud_max_items(directory) if max_items is None else max_items)
    )
    if card_lim <= 0:
        return 0, 0
    return card_lim, card_lim + 16


def _build_hud_card_page(
    page: dict[str, Any],
    items: list[dict[str, Any]],
    *,
    archived_count: int,
    has_more: bool,
    page_size: int | None = None,
    limit: int = 0,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        **page,
        "items": items,
        "count": len(items),
        "activeCount": sum(1 for item in items if item.get("isActive")),
        "archivedCount": archived_count,
        "hasMore": has_more,
    }
    if extra:
        out.update(extra)
    if page_size is not None:
        out["pageSize"] = int(page_size)
    if limit > 0:
        out["cardLimit"] = int(limit)
    return out


def _hud_cards(
    page: dict[str, Any],
    org: dict[str, Any],
    limit: int,
    *,
    apply_hud_org=None,
    page_size: int | None = None,
    db_has_more: bool = False,
    per_chat: bool = False,
    chat_limits: dict[str, int] | None = None,
    chat_db_has_more: dict[str, bool] | None = None,
) -> dict[str, Any]:
    apply_fn = apply_hud_org or hud_org.apply_hud_org
    filtered, archived_count = apply_fn(page.get("items") or [], org, archived_only=False)
    if per_chat:
        limits_map = chat_limits or {}
        db_more_map = chat_db_has_more or {}
        counts_by_bucket: dict[str, int] = {}
        overflow_by_bucket: dict[str, bool] = {}
        raw_cid_by_bucket: dict[str, str] = {}
        items: list[dict[str, Any]] = []
        for item in filtered:
            bkey = _chat_bucket_key(item)
            raw_cid = str(item.get("chatId") or "")
            raw_cid_by_bucket.setdefault(bkey, raw_cid)
            cap = int(limits_map.get(bkey) or (limits_map.get(raw_cid) if raw_cid else 0) or limit)
            seen = counts_by_bucket.get(bkey, 0)
            if cap <= 0 or seen < cap:
                items.append(item)
                counts_by_bucket[bkey] = seen + 1
            else:
                overflow_by_bucket[bkey] = True
        chat_has_more: dict[str, bool] = {}
        for bkey, raw_cid in raw_cid_by_bucket.items():
            if overflow_by_bucket.get(bkey) or db_more_map.get(raw_cid) or (not raw_cid and db_more_map.get("")):
                chat_has_more[bkey] = True
        return _build_hud_card_page(
            page,
            items,
            archived_count=archived_count,
            has_more=False,
            page_size=page_size,
            limit=limit,
            extra={
                "hasMoreChats": bool(db_has_more),
                "perChat": True,
                "chatHasMore": chat_has_more,
            },
        )

    items = filtered if limit <= 0 else filtered[:limit]
    has_more = bool(limit > 0 and (len(filtered) > limit or db_has_more))
    return _build_hud_card_page(
        page,
        items,
        archived_count=archived_count,
        has_more=has_more,
        page_size=page_size,
        limit=limit,
    )


def _split_job_ids(raw: Any) -> list[str]:
    items = raw if isinstance(raw, (list, tuple, set)) else [raw]
    out: list[str] = []
    for val in items:
        for part in str(val or "").split(","):
            jid = part.strip()
            if jid and jid not in out:
                out.append(jid)
    return out


def _ops_activity_for_detail(
    directory: Path, store, detail_query: dict[str, Any], *, mgr_fn, include_heavy: bool, meta: dict[str, Any] | None, snapshot=None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]] | None:
    in_active = bool(detail_query.get("inActiveCalls"))
    has_anchor = detail_query.get("seq") is not None or any(
        detail_query.get(key) for key in ("cardId", "turnId", "callId", "jobId")
    )
    if in_active and detail_query.get("seq") is None and not detail_query.get("turnId") and not detail_query.get("cardId"):
        detail_activity, ts_window = [], None
    elif has_anchor:
        detail_res = _hud_read(
            lambda: store.activity_for_detail(
                card_id=detail_query.get("cardId"), seq=detail_query.get("seq"),
                turn_id=detail_query.get("turnId"), chat_id=detail_query.get("chatId"),
                call_id=detail_query.get("callId"), job_id=detail_query.get("jobId"),
                include_log=include_heavy, snapshot=snapshot,
            )
        )
        if not (isinstance(detail_res, tuple) and len(detail_res) == 2):
            return None
        detail_activity, ts_window = detail_res
    else:
        return None
    if not detail_activity and not in_active:
        return [], []
    job_ids: set[str] = set(_split_job_ids(detail_query.get("jobIds")))
    for row in detail_activity:
        job_ids.update(_split_job_ids(row.get("jobId")))
    win = (ts_window[0] - 120.0, ts_window[1] + 1800.0) if ts_window else None
    if win is not None:
        usage = _hud_read(store.list_engine_usage, limit=200, job_ids=(job_ids or None), time_window=win, include_previews=include_heavy, snapshot=snapshot) or []
    elif job_ids:
        usage = _hud_read(store.list_engine_usage, limit=200, job_ids=job_ids, include_previews=include_heavy, snapshot=snapshot) or []
    else:
        usage = []
    live_jobs = _hud_read(lambda: mgr_fn(directory).list_jobs(limit=60, include_running=True)) or []
    live_prompts = _hud_read(lambda: store.list_live_engine_prompts(snapshot=snapshot)) or []
    if meta is not None:
        meta["detailFastPath"] = True
    return detail_activity, [*live_jobs, *usage, *live_prompts]


def _ops_activity(
    directory: Path,
    store,
    *,
    get_multi_engine_manager=None,
    include_heavy: bool = True,
    max_items: int | None = None,
    card_limit: int | None = None,
    meta: dict[str, Any] | None = None,
    org: dict[str, Any] | None = None,
    detail_query: dict[str, Any] | None = None,
    per_chat: bool = False,
    chat_limits: dict[str, int] | None = None,
    max_chats: int | None = None,
    snapshot=None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    mgr_fn = get_multi_engine_manager or multi_engine.get_multi_engine_manager
    if detail_query is not None and store is not None and hasattr(store, "activity_for_detail"):
        fast = _ops_activity_for_detail(
            directory, store, detail_query, mgr_fn=mgr_fn,
            include_heavy=include_heavy, meta=meta, snapshot=snapshot,
        )
        if fast is not None:
            return fast

    resolved_cards = (
        card_limit
        if card_limit is not None
        else (load_hud_max_items(directory) if max_items is None else max_items)
    )
    activity: list[dict[str, Any]] = []
    db_has_more = False
    if store is not None:
        from .ops_groups import HIDDEN_OPS_ACTIONS
        archived_chats_only: set[str] = set()
        archived_chats: set[str] = set()
        archived_cards: set[str] = set()
        if isinstance(org, dict):
            archived_chats_only = {str(k) for k in (org.get("archivedChats") or [])}
            archived_chats = archived_chats_only | {
                str(k) for k in (org.get("deletedChats") or [])
            }
            archived_cards = {str(k) for k in (org.get("archivedCards") or [])} | {
                str(k) for k in (org.get("deletedCards") or [])
            }
        if per_chat and resolved_cards > 0 and hasattr(store, "activity_per_chat"):
            per_res = _hud_read(
                lambda: store.activity_per_chat(
                    default_turns_per_chat=resolved_cards,
                    chat_turn_limits=chat_limits,
                    max_chats=max(1, min(200, int(max_chats or 30))),
                    archived_chats=archived_chats_only,
                    archived_cards=archived_cards,
                    hidden_actions=HIDDEN_OPS_ACTIONS,
                    include_log=include_heavy,
                )
            )
            if isinstance(per_res, tuple) and len(per_res) == 3:
                activity, chat_db_has_more, db_has_more = per_res
                if meta is not None:
                    meta["chatHasMore"] = chat_db_has_more
                    meta["hasMoreActivity"] = db_has_more
            else:
                per_chat = False
        if not (per_chat and resolved_cards > 0 and hasattr(store, "activity_per_chat")):
            unlimited = resolved_cards <= 0
            hard_cap = 100000
            row_cap = hard_cap if unlimited else min(hard_cap, max(600, resolved_cards * 35))
            turn_target = 0 if unlimited else (resolved_cards + 12)
            seen_turns: set[tuple[str, str]] = set()
            cursor = None
            from contextlib import nullcontext
            snap_ctx = nullcontext(snapshot) if snapshot is not None else (
                store.read_snapshot() if hasattr(store, "read_snapshot") else nullcontext()
            )
            with snap_ctx as act_snap:
                while len(activity) < row_cap:
                    page_sz = min(200, row_cap - len(activity))
                    page = _hud_read(lambda cur=cursor, lim=page_sz: store.activity(
                        cur, limit=lim, snapshot=act_snap, include_log=include_heavy,
                    ))
                    if not isinstance(page, dict) or not page.get("items"):
                        cursor = None
                        break
                    items = page["items"]
                    activity.extend(items)
                    cursor = page.get("nextCursor")
                    if not cursor:
                        break
                    if turn_target > 0:
                        for it in items:
                            if str(it.get("action") or "") in HIDDEN_OPS_ACTIONS:
                                continue
                            chat_id = str(it.get("chatId") or "")
                            card_id = str(it.get("cardId") or "").strip()
                            if chat_id and chat_id in archived_chats:
                                continue
                            if card_id and card_id in archived_cards:
                                continue
                            if card_id:
                                seen_turns.add((chat_id, card_id))
                            else:
                                seen_turns.add((chat_id, f"unassigned:{it.get('id') or it.get('seq') or len(seen_turns)}"))
                        if len(seen_turns) >= turn_target:
                            break
            db_has_more = bool(cursor) and len(activity) < hard_cap
    if meta is not None and "hasMoreActivity" not in meta:
        meta["hasMoreActivity"] = db_has_more
    usage_limit = (
        5000
        if resolved_cards <= 0
        else min(5000, max(240, resolved_cards * 6, (len(activity) // 2) if per_chat else 0))
    )
    if store is not None:
        usage = _hud_read(
            store.list_engine_usage, limit=usage_limit, include_previews=include_heavy, snapshot=snapshot,
        ) or []
        live_prompts = _hud_read(lambda: store.list_live_engine_prompts(snapshot=snapshot)) or []
    else:
        usage = []
        live_prompts = []
    live_jobs = _hud_read(lambda: mgr_fn(directory).list_jobs(limit=60, include_running=True)) or []
    return activity, [*live_jobs, *usage, *live_prompts]


def _query_ops_group_cards(
    directory: Path,
    store,
    request: dict[str, Any],
    *,
    active_calls: list[dict[str, Any]],
    checkpoints: list[dict[str, Any]],
    org: dict[str, Any],
    limit: int,
    max_items: int,
    active_chat: ops_groups.ChatSnapshots,
    ops_act,
    groups_fn,
    cards_fn,
    ops_kwargs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    per_chat = bool(request.get("perChat"))
    chat_limits = _parse_chat_limits(request.get("chatLimits"))
    req_max_chats = request.get("maxChats")
    max_chats: int | None = None
    if req_max_chats not in (None, "") and not isinstance(req_max_chats, bool):
        try:
            max_chats = max(1, min(200, int(req_max_chats)))
        except (TypeError, ValueError):
            max_chats = None
    meta: dict[str, Any] = {}
    activity, usage = ops_act(
        directory,
        store,
        include_heavy=False,
        max_items=max_items,
        card_limit=limit,
        meta=meta,
        org=org,
        per_chat=per_chat,
        chat_limits=chat_limits or None,
        max_chats=max_chats,
        **(ops_kwargs or {}),
    )
    grouped = groups_fn(
        active_calls,
        activity,
        checkpoints=checkpoints,
        engine_usage=usage,
        limit=0,
        lang=str(request.get("lang") or "zh-CN"),
        include_heavy_previews=False,
        active_chat=active_chat, control_db=directory / "control.sqlite3",
    )
    result = _build_group_cards(
        cards_fn,
        grouped,
        org,
        limit,
        max_items=max_items,
        meta=meta,
        per_chat=per_chat,
        chat_limits=chat_limits,
    )
    _annotate_chat_catch_up(directory, result.get("items") or [])
    hud_card_marks.annotate_cards(directory, result.get("items") or [])
    project_memory_distiller.annotate_card_digests(directory, result.get("items") or [])
    return result


def hud_batch(
    directory: Path,
    request: dict[str, Any],
    *,
    ops_activity_fn=None,
    hud_cards_fn=None,
    load_hud_org_fn=None,
    build_ops_groups_fn=None,
    build_unified_timeline_fn=None,
    get_multi_engine_manager_fn=None,
) -> dict[str, Any]:
    from ..control_store import get_store
    from ..native_host import dashboard, health

    ops_act = ops_activity_fn or _ops_activity
    cards_fn = hud_cards_fn or _hud_cards
    org_loader = load_hud_org_fn or hud_org.load_hud_org
    groups_fn = build_ops_groups_fn or ops_groups.build_ops_groups
    timeline_fn = build_unified_timeline_fn or task_progress.build_unified_timeline
    mgr_fn = get_multi_engine_manager_fn or multi_engine.get_multi_engine_manager

    instance, service = _hud_read(health, directory) or (None, {})
    ctrl_path = directory / "control.sqlite3"
    store = _hud_read(get_store, ctrl_path, note_instance=instance or "") if _hud_read(ctrl_path.is_file) else None

    _hud_read(resume_pending, directory)
    active_chat = _active_chat_for_hud()
    current_ver = _hud_state_version(
        directory,
        request,
        instance=instance,
        store=store,
        active_chat=active_chat,
        get_multi_engine_manager=mgr_fn,
    )
    client_ver = str(request.get("ifNoneMatch") or request.get("stateVersion") or "").strip()
    if client_ver and client_ver == current_ver:
        return {"unchanged": True, "stateVersion": current_ver}

    status = _hud_read(dashboard, directory, store if instance else None, instance, service)
    approvals = _hud_read(store.approvals) if instance and store is not None else None

    org = _hud_read(org_loader, directory)
    checkpoints = _hud_read(lambda: _hud_checkpoint_store((directory / "checkpoints").resolve()).list_checkpoints(limit=100, copy=False))
    max_items = _hud_read(load_hud_max_items, directory)
    limits = _hud_read(lambda: _resolve_hud_limit(directory, request, max_items=max_items))
    include_timeline = bool(request.get("includeTimeline"))
    ops = timeline = None
    if org is not None and checkpoints is not None and limits is not None:
        limit, fetch_limit = limits
        ops_kwargs = {"get_multi_engine_manager": mgr_fn} if ops_activity_fn is None else None

        def read_batch_ops() -> dict[str, Any]:
            return _query_ops_group_cards(
                directory,
                store,
                request,
                active_calls=(status or {}).get("activeCalls") or [],
                checkpoints=checkpoints,
                org=org,
                limit=limit,
                max_items=max_items,
                active_chat=active_chat,
                ops_act=ops_act,
                groups_fn=groups_fn,
                cards_fn=cards_fn,
                ops_kwargs=ops_kwargs,
            )

        def read_timeline() -> dict[str, Any]:
            tl_limit = 10000 if fetch_limit <= 0 else fetch_limit
            page = timeline_fn(directory, None, limit=tl_limit, checkpoints=checkpoints)
            return cards_fn(page, org, limit)

        ops = _hud_read(read_batch_ops)
        if include_timeline:
            timeline = _hud_read(read_timeline)
    plan_summary = _hud_read(plan_store.get_plan_summary, directory, str(request.get("projectId") or ""))
    return {
        "dashboard": status,
        "approvals": approvals,
        "ops": ops,
        "timeline": timeline,
        "planSummary": plan_summary,
        "stateVersion": current_ver,
    }


def read_ops_live(directory: Path, request: dict[str, Any], *, get_multi_engine_manager=None) -> dict[str, Any]:
    requested = request.get("jobIds")
    if requested is not None and not isinstance(requested, list):
        raise ValueError("jobIds must be a list")
    mgr_fn = get_multi_engine_manager or multi_engine.get_multi_engine_manager
    manager = mgr_fn(directory)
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
                from ..control_store import get_store

                for row in get_store(ctrl_path).list_live_engine_prompts():
                    jid = str(row.get("jobId") or "").strip()
                    if jid:
                        live_prompts_by_id[jid] = row
            except Exception:
                pass
        return live_prompts_by_id

    for job_id in job_ids:
        live_file_index.refresh_job(job_id)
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
            "liveChangedFiles": list(src.get("liveChangedFiles") or []),
            "subSteps": list(src.get("subSteps") or []),
        })
    group_id = str(request.get("groupId") or "")
    group = live_file_index.get_group(directory, group_id)
    payload = group.payload(jobs) if group else {
        "filesRev": live_file_index.files_rev(), "filesNeedDetail": bool(group_id),
        "liveChangedFiles": [dict(item, jobId=job["jobId"]) for job in jobs if job["status"] == "running"
                             for item in job["liveChangedFiles"] if isinstance(item, dict)],
    }
    return {"groupId": request.get("groupId"), "jobs": jobs, "needsFullRefresh": needs_full_refresh,
            **payload}


def read_ops_live_file_diff(
    directory: Path,
    request: dict[str, Any],
    *,
    get_multi_engine_manager=None,
) -> dict[str, Any]:
    job_id = str(request.get("jobId") or "").strip()
    rel_path = str(request.get("path") or "").strip()
    if not job_id and request.get("groupId") and rel_path:
        group = live_file_index.get_group(directory, str(request["groupId"]))
        if not group:
            raise PermissionError("No active file index for group")
        return group.file_diff(rel_path)
    if not job_id or not rel_path:
        raise ValueError("jobId and path are required")
    mgr_fn = get_multi_engine_manager or multi_engine.get_multi_engine_manager
    manager = mgr_fn(directory)
    job = manager.get_job(job_id)
    if not job:
        raise ValueError(f"Job not found: {job_id}")
    if job.get("readonly"):
        raise PermissionError("Readonly job has no live file diff")
    if str(job.get("status") or "").strip().lower() != "running":
        raise ValueError("Live file diff is only available for running jobs")
    raw_root = str(job.get("projectRoot") or "").strip()
    if not raw_root:
        raise ValueError("Job has no projectRoot")
    project_root = Path(raw_root)
    resolved_pair = resolve_safe_live_path(project_root, rel_path)
    if resolved_pair is None:
        raise PermissionError(f"Path outside project root: {rel_path!r}")
    _, target_rel = resolved_pair
    allowed: set[str] = set()
    for item in job.get("liveChangedFiles") or []:
        p = item.get("path") if isinstance(item, dict) else item
        pair = resolve_safe_live_path(project_root, str(p or "")) if p else None
        if pair is not None:
            allowed.add(pair[1])
    for p in job.get("changedFiles") or []:
        pair = resolve_safe_live_path(project_root, str(p or "")) if p else None
        if pair is not None:
            allowed.add(pair[1])
    if target_rel not in allowed:
        raise PermissionError(f"Path not in job changed files: {target_rel!r}")
    return build_live_file_diff(
        project_root,
        target_rel,
        baseline_cache=job.get("_liveBaselineCache"),
        baselines=job.get("_liveBaselines"),
    )


def _find_ops_detail_card(
    items: list[dict[str, Any]],
    group_id: str,
    request: dict[str, Any],
) -> dict[str, Any] | None:
    found = next((x for x in items if x.get("id") == group_id), None)
    if found is None and group_id and (group_id.startswith("ops_turn:") or not group_id.startswith("ops_")):
        if group_id.startswith("activity:") and group_id[9:].isdigit():
            step_id = group_id[9:]
            return next((item for item in items if any(
                str(step.get("id") or "") == step_id or step_id in step.get("aliases", ())
                for step in item["steps"]
            )), None)
        chat_id = request.get("chatId")
        matches = (item for item in items if not chat_id or item.get("chatId") == chat_id)
        if group_id.startswith("job:"):
            jid = group_id[4:].strip()
            return next((item for item in matches if jid and any(
                jid in _split_job_ids([step.get("jobId"), (step.get("jobRef") or {}).get("jobId")])
                for step in item["steps"]
            )), None)
        if group_id.startswith("ops_turn:"):
            target_turn = group_id.removeprefix("ops_turn:").strip()
            return next((item for item in matches if target_turn and item.get("turnId") == target_turn), None)
        return None
    if found is None and group_id.startswith("ops_") and group_id != "ops_":
        step_id = group_id.removeprefix("ops_")
        call_id = step_id.removeprefix("live_")
        found = next((item for item in items if any(
            step.get("id") in (step_id, call_id)
            or step.get("callId") == call_id
            or step_id in step.get("aliases", ())
            or call_id in step.get("aliases", ())
            for step in item["steps"]
        )), None)
        if found is None:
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
                found = jobs[0]
            elif len(turns) == 1:
                found = turns[0]
    if found is None and items and not group_id:
        found = items[0]
    return found


def _build_ops_detail_query(
    group_id: str,
    request: dict[str, Any],
    active_calls: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if not (group_id or request.get("turnId")):
        return None
    seq_val: int | None = None
    if group_id.startswith("ops_") and group_id[4:].isdigit():
        seq_val = int(group_id[4:])
    q_turn = str(request.get("turnId") or "").strip()
    q_chat = str(request.get("chatId") or "").strip()
    q_jobs = _split_job_ids(request.get("jobIds"))
    if group_id.startswith("ops_live_"):
        live_cid = group_id.removeprefix("ops_live_")
        in_active = False
        for ac in active_calls:
            if str(ac.get("id") or "") == live_cid or str(ac.get("callId") or "") == live_cid:
                in_active = True
                q_turn = q_turn or str(ac.get("turnId") or "").strip()
                q_chat = q_chat or str(ac.get("chatId") or "").strip()
                for jid in _split_job_ids(ac.get("jobId")):
                    if jid not in q_jobs:
                        q_jobs.append(jid)
                break
        return {
            "seq": None,
            "turnId": q_turn or None,
            "chatId": q_chat or None,
            "callId": live_cid or None,
            "inActiveCalls": in_active,
            "jobIds": q_jobs,
        }
    q_card = ""
    q_job = ""
    if group_id.startswith("ops_turn:"):
        q_turn = q_turn or group_id.removeprefix("ops_turn:").strip()
    elif group_id.startswith("activity:") and group_id[9:].isdigit():
        seq_val = int(group_id[9:])
    elif group_id.startswith("job:"):
        q_job = group_id[4:].strip()
        if q_job and q_job not in q_jobs:
            q_jobs.append(q_job)
    elif group_id and not group_id.startswith("chat_turn:"):
        q_card = group_id
    if q_card or seq_val is not None or q_turn or q_job:
        return {"cardId": q_card or None, "seq": seq_val, "turnId": q_turn or None,
                "chatId": q_chat or None, "jobId": q_job or None, "jobIds": q_jobs}
    return None


_DETAIL_WRITE_ACTIONS = frozenset({
    "apply_patch", "patch_project_files", "write_file", "write_project_files",
    "delete_file", "move_file", "create_directory", "agent_delegate", "checkpoints_restore",
})


def _read_local_instance_id(directory: Path) -> str | None:
    try:
        raw = json.loads((directory / "runtime.json").read_text(encoding="utf-8"))
        return str(raw.get("origin") or "").strip() or None if isinstance(raw, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def _load_detail_checkpoints(
    cp_store: CheckpointStore, activity: list[dict[str, Any]], usage: list[dict[str, Any]],
    active_calls: list[dict[str, Any]], request: dict[str, Any],
) -> list[dict[str, Any]]:
    explicit_ids = list(dict.fromkeys(
        cid for raw in (*(request.get("checkpointIds") or ()), *(u.get("checkpointId") for u in usage if isinstance(u, dict)))
        if (cid := str(raw or "").strip()) and "/" not in cid and "\\" not in cid and ".." not in cid
    ))
    has_write = any(str(r.get("action") or "") in _DETAIL_WRITE_ACTIONS for r in (*activity, *active_calls) if isinstance(r, dict))
    if not explicit_ids and not has_write:
        return []
    if explicit_ids and not has_write:
        out: list[dict[str, Any]] = []
        for cid in explicit_ids:
            if (path := cp_store.root / f"{cid}.json").is_file():
                if (summary := _hud_read(cp_store._checkpoint_summary, path)) is not None:
                    out.append(summary)
        return out
    projects = {p for r in (*activity, *active_calls) if isinstance(r, dict) and (p := str(r.get("project") or "").strip())}
    return cp_store.list_checkpoints(limit=30, project=(next(iter(projects)) if len(projects) == 1 else None), copy=False)


def _read_ops_detail(
    request: dict[str, Any], directory: Path, *,
    ops_activity_fn=None, load_hud_org_fn=None, build_ops_groups_fn=None, apply_hud_org_fn=None,
) -> dict[str, Any]:
    from contextlib import nullcontext
    from ..control_store import get_store

    group_id = str(request.get("groupId") or "").strip()
    if request.get("chatOnly") is True:
        card = {"id": group_id, "chatId": str(request.get("chatId") or "").strip()}
        if not card["id"] or not card["chatId"]:
            raise ValueError("missing chat scope")
        _handle_detail_chat_action(directory, card, request)
        return _detail_chat_payload(directory, card)

    org_loader = load_hud_org_fn or hud_org.load_hud_org
    groups_fn = build_ops_groups_fn or ops_groups.build_ops_groups
    apply_org = apply_hud_org_fn or hud_org.apply_hud_org
    lang = str(request.get("lang") or "zh-CN")
    instance = _read_local_instance_id(directory)
    ctrl_path = directory / "control.sqlite3"
    store = get_store(ctrl_path, note_instance=instance or "") if ctrl_path.is_file() else None

    active_calls: list[dict[str, Any]] = []
    activity: list[dict[str, Any]] = []
    usage: list[dict[str, Any]] = []
    snap_ctx = store.read_snapshot() if (store is not None and hasattr(store, "read_snapshot")) else nullcontext(None)
    with snap_ctx as detail_snap:
        if instance and store is not None:
            active_calls = _hud_read(
                lambda: store.active_calls(instance, snapshot=detail_snap) if detail_snap is not None else store.active_calls(instance)
            ) or []
        detail_query = _build_ops_detail_query(group_id, request, active_calls)
        if ops_activity_fn is not None:
            activity, usage = ops_activity_fn(directory, store, include_heavy=True, card_limit=0, detail_query=detail_query)
        elif detail_query is not None and store is not None and hasattr(store, "activity_for_detail"):
            fast = _ops_activity_for_detail(
                directory, store, detail_query, mgr_fn=multi_engine.get_multi_engine_manager,
                include_heavy=True, meta=None, snapshot=detail_snap,
            )
            if fast is not None:
                activity, usage = fast

    cp_store = _hud_checkpoint_store((directory / "checkpoints").resolve())
    card: dict[str, Any] | None = None
    if activity or active_calls:
        cps = _load_detail_checkpoints(cp_store, activity, usage, active_calls, request)
        grouped = groups_fn(
            active_calls, activity, checkpoints=cps, engine_usage=usage,
            limit=0, lang=lang, active_chat=_active_chat_for_hud(probe=False), control_db=ctrl_path,
        )
        items = grouped.get("items") or []
        org = org_loader(directory)
        active, _ = apply_org(items, org, archived_only=False)
        archived, _ = apply_org(items, org, archived_only=True)
        card = _find_ops_detail_card([*active, *archived], group_id, request)

    if card and card.get("id"):
        live_file_index.register_group(cp_store, card)
    diffs: list[dict[str, Any]] = []
    extra: dict[str, Any] = {}
    if request.get("includeDiffs") is not False and card and card.get("checkpointIds"):
        diff_res = cp_store.diff_checkpoints_batch(card["checkpointIds"])
        if isinstance(diff_res, dict):
            diffs = diff_res.get("diffs") or []
            if isinstance(diff_res.get("checkpointIds"), list):
                extra["checkpointIds"] = diff_res["checkpointIds"]
    return {"card": card, "diffs": diffs, **extra, **_detail_chat_payload(directory, card)}


def read_ops(
    op: str,
    request: dict[str, Any],
    directory: Path,
    *,
    ops_activity_fn=None,
    hud_cards_fn=None,
    load_hud_org_fn=None,
    build_ops_groups_fn=None,
    build_unified_timeline_fn=None,
    apply_hud_org_fn=None,
) -> dict[str, Any]:
    if op == "ops.detail":
        return _read_ops_detail(
            request, directory,
            ops_activity_fn=ops_activity_fn,
            load_hud_org_fn=load_hud_org_fn,
            build_ops_groups_fn=build_ops_groups_fn,
            apply_hud_org_fn=apply_hud_org_fn,
        )

    from ..control_store import get_store
    from ..native_host import health

    ops_act = ops_activity_fn or _ops_activity
    cards_fn = hud_cards_fn or _hud_cards
    org_loader = load_hud_org_fn or hud_org.load_hud_org
    groups_fn = build_ops_groups_fn or ops_groups.build_ops_groups
    timeline_fn = build_unified_timeline_fn or task_progress.build_unified_timeline
    apply_org = apply_hud_org_fn or hud_org.apply_hud_org

    active_calls: list[dict[str, Any]] = []
    store = None
    instance = None
    ctrl_path = directory / "control.sqlite3"
    if ctrl_path.is_file():
        instance, _service = health(directory)
        store = get_store(ctrl_path, note_instance=instance or "")
        if instance:
            try:
                active_calls = store.active_calls(instance)
            except Exception:
                active_calls = []
    max_items = load_hud_max_items(directory)
    limit, fetch_limit = _resolve_hud_limit(directory, request, max_items=max_items)
    org = org_loader(directory)
    cp_store = _hud_checkpoint_store((directory / "checkpoints").resolve())
    cps = cp_store.list_checkpoints(limit=100, copy=False)
    lang = str(request.get("lang") or "zh-CN")
    if op == "ops.groups":
        return _query_ops_group_cards(
            directory, store, request,
            active_calls=active_calls, checkpoints=cps, org=org, limit=limit, max_items=max_items,
            active_chat=_active_chat_for_hud(), ops_act=ops_act, groups_fn=groups_fn, cards_fn=cards_fn,
        )
    if op == "hud.archive.list":
        arch_chats = {str(k).strip() for k in (org.get("archivedChats") or []) if str(k or "").strip()}
        arch_cards = {str(k).strip() for k in (org.get("archivedCards") or []) if str(k or "").strip()}
        if not arch_chats and not arch_cards:
            return {"ops": [], "timeline": [], "archivedChats": [], "archivedCards": []}
        if ops_activity_fn is None and store is not None and hasattr(store, "activity_for_archive"):
            recent_activity = _hud_read(
                lambda: store.activity_for_archive(
                    archived_chats=arch_chats, archived_cards=arch_cards, include_log=False,
                )
            ) or []
            arch_jids = {jid for r in recent_activity for jid in _split_job_ids(r.get("jobId"))}
            usage = _hud_read(store.list_engine_usage, limit=500, job_ids=arch_jids, include_previews=False) or [] if arch_jids else []
            live_jobs = _hud_read(lambda: multi_engine.get_multi_engine_manager(directory).list_jobs(limit=60, include_running=True)) or []
            engine_usage = [*live_jobs, *usage]
        else:
            recent_activity, engine_usage = ops_act(
                directory, store, include_heavy=False, max_items=max_items, card_limit=0, org=None,
            )
        grouped = groups_fn(active_calls, recent_activity, checkpoints=cps, engine_usage=engine_usage, limit=120, lang=lang, include_heavy_previews=False, control_db=directory / "control.sqlite3")
        arch_ops, _ = apply_org(grouped.get("items") or [], org, archived_only=True)
        raw_tl = timeline_fn(directory, None, limit=120, checkpoints=cps)
        arch_tl, _ = apply_org(raw_tl.get("items") or [], org, archived_only=True)
        return {
            "ops": arch_ops,
            "timeline": arch_tl,
            "archivedChats": org.get("archivedChats") or [],
            "archivedCards": org.get("archivedCards") or [],
        }
    return {"card": None, "diffs": []}
