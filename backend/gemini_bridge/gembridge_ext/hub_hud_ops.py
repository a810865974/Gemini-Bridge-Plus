"""HUD batch reads, operation cards, and archived activity."""
from __future__ import annotations

from functools import lru_cache
import hashlib
import inspect
import json
import os
from pathlib import Path
import threading
import time
from typing import Any

from ..settings import read_json
from .checkpoints import CheckpointStore
from .multi_engine.common import LIVE_PREVIEW_CHARS, QUOTA_CACHE_FILENAME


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


_HUD_PAGE_SIZES = (20, 50, 100)
_DEFAULT_HUD_PAGE_SIZE = 20


def _normalize_hud_page_size(value: Any, *, default: int = _DEFAULT_HUD_PAGE_SIZE) -> int:
    try:
        val = int(value)
    except (TypeError, ValueError):
        return default
    if val <= 0:
        return default
    if val in _HUD_PAGE_SIZES:
        return val
    if val <= 35:
        return 20
    if val <= 75:
        return 50
    return 100


def _load_hud_max_items(directory: Path) -> int:
    """Return configured card page size for Sidecar HUD (20 / 50 / 100, default 20)."""
    raw = read_json(directory / "desktop_prefs.json", {})
    if isinstance(raw, dict) and "hudMaxItems" in raw and raw.get("hudMaxItems") not in (None, ""):
        return _normalize_hud_page_size(raw.get("hudMaxItems"), default=_DEFAULT_HUD_PAGE_SIZE)
    return _DEFAULT_HUD_PAGE_SIZE


def _supported_kwargs(fn) -> tuple[frozenset[str], bool]:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return frozenset(), False
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    return frozenset(sig.parameters), has_var_kw


def _supports_kwarg(fn, name: str) -> bool:
    params, has_var_kw = _supported_kwargs(fn)
    return has_var_kw or name in params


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


def _call_ops_activity(
    ops_activity_fn,
    directory: Path,
    store,
    *,
    include_heavy: bool,
    max_items: int | None = None,
    card_limit: int | None = None,
    meta: dict[str, Any] | None = None,
    org: dict[str, Any] | None = None,
    detail_query: dict[str, Any] | None = None,
    per_chat: bool = False,
    chat_limits: dict[str, int] | None = None,
    max_chats: int | None = None,
):
    params, has_var_kw = _supported_kwargs(ops_activity_fn)
    candidates = (
        ("include_heavy", include_heavy, True),
        ("max_items", max_items, max_items is not None),
        ("card_limit", card_limit, card_limit is not None),
        ("meta", meta, meta is not None),
        ("org", org, org is not None),
        ("detail_query", detail_query, detail_query is not None),
        ("per_chat", True, bool(per_chat)),
        ("chat_limits", chat_limits, bool(chat_limits)),
        ("max_chats", max_chats, max_chats is not None),
    )
    kwargs = {
        key: val
        for key, val, enabled in candidates
        if enabled and (has_var_kw or key in params)
    }
    return ops_activity_fn(directory, store, **kwargs)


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
    params, has_var_kw = _supported_kwargs(hud_cards_fn)
    if per_chat and (has_var_kw or "per_chat" in params):
        return hud_cards_fn(
            grouped,
            org,
            limit,
            page_size=max_items,
            db_has_more=bool(meta.get("hasMoreActivity")),
            per_chat=True,
            chat_limits=chat_limits or None,
            chat_db_has_more=meta.get("chatHasMore") if isinstance(meta.get("chatHasMore"), dict) else None,
        )
    if has_var_kw or "page_size" in params:
        return hud_cards_fn(
            grouped,
            org,
            limit,
            page_size=max_items,
            db_has_more=bool(meta.get("hasMoreActivity")),
        )
    return hud_cards_fn(grouped, org, limit)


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

_HUD_DB_SIG_SQL = (
    "SELECT "
    "(SELECT COUNT(*) FROM activity), "
    "(SELECT COALESCE(MAX(seq), 0) FROM activity), "
    "(SELECT COUNT(*) FROM active_tool_calls), "
    "(SELECT COALESCE(MAX(finished), 0) FROM last_tool_calls), "
    "(SELECT COUNT(*) FROM approvals WHERE status='pending' AND expires>?), "
    "(SELECT MIN(expires) FROM approvals WHERE status='pending' AND expires>?), "
    "(SELECT COALESCE(MAX(rowid), 0) FROM engine_usage_records), "
    "(SELECT v FROM state_meta WHERE k='ui_meta'), "
    "(SELECT COUNT(*) FROM engine_live_prompts), "
    "(SELECT COALESCE(SUM(LENGTH(projection_json)), 0) FROM engine_live_prompts), "
    "(SELECT COUNT(*) FROM connections), "
    "(SELECT COUNT(*) FROM owner_notes), "
    "(SELECT COALESCE(MAX(rowid), 0) FROM owner_notes), "
    "(SELECT COALESCE(SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END), 0) FROM owner_notes), "
    "(SELECT COUNT(*) FROM chat_sessions), "
    "(SELECT COALESCE(SUM(revision), 0) FROM chat_sessions)"
)


def _query_hud_db_sig(db, now_ts: float) -> tuple[tuple[Any, ...], float | None]:
    try:
        row = db.execute(_HUD_DB_SIG_SQL, (now_ts, now_ts)).fetchone()
        if row is not None and len(row) >= 16:
            db_sig = (
                int(row[0] or 0),
                int(row[1] or 0),
                int(row[2] or 0),
                round(float(row[3] or 0.0), 3),
                int(row[4] or 0),
                int(row[6] or 0),
                int(row[7] or 0) if row[7] is not None else 0,
                (int(row[8] or 0), int(row[9] or 0)),
                int(row[10] or 0),
                (int(row[11] or 0), int(row[12] or 0), int(row[13] or 0)),
                (int(row[14] or 0), int(row[15] or 0)),
            )
            next_exp = float(row[5]) if row[5] is not None else None
            return db_sig, next_exp
    except Exception:
        pass
    act_row = db.execute("SELECT COUNT(*), COALESCE(MAX(seq), 0) FROM activity").fetchone()
    act_total = int(act_row[0] or 0) if act_row else 0
    max_act = int(act_row[1] or 0) if act_row else 0
    act_cnt = int(db.execute("SELECT COUNT(*) FROM active_tool_calls").fetchone()[0] or 0)
    max_last = round(float(db.execute("SELECT COALESCE(MAX(finished), 0) FROM last_tool_calls").fetchone()[0] or 0.0), 3)
    pending_cnt = int(
        db.execute(
            "SELECT COUNT(*) FROM approvals WHERE status='pending' AND expires>?",
            (now_ts,),
        ).fetchone()[0]
        or 0
    )
    try:
        u_row = db.execute("SELECT COALESCE(MAX(rowid), 0) FROM engine_usage_records").fetchone()
        max_usage = int(u_row[0] or 0) if u_row else 0
    except Exception:
        max_usage = 0
    try:
        m_row = db.execute("SELECT v FROM state_meta WHERE k='ui_meta'").fetchone()
        ui_meta = int(m_row[0] or 0) if m_row else 0
    except Exception:
        ui_meta = 0
    try:
        lp_row = db.execute(
            "SELECT COUNT(*), COALESCE(SUM(LENGTH(projection_json)), 0) FROM engine_live_prompts"
        ).fetchone()
        live_sig = (int(lp_row[0] or 0), int(lp_row[1] or 0)) if lp_row else (0, 0)
    except Exception:
        live_sig = (0, 0)
    try:
        conn_cnt = int(db.execute("SELECT COUNT(*) FROM connections").fetchone()[0] or 0)
    except Exception:
        conn_cnt = 0
    try:
        note_row = db.execute(
            "SELECT COUNT(*), COALESCE(MAX(rowid), 0), "
            "COALESCE(SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END), 0) "
            "FROM owner_notes"
        ).fetchone()
        note_sig = (
            (int(note_row[0] or 0), int(note_row[1] or 0), int(note_row[2] or 0))
            if note_row else (0, 0, 0)
        )
    except Exception:
        note_sig = (0, 0, 0)
    try:
        cs_row = db.execute("SELECT COUNT(*), COALESCE(SUM(revision), 0) FROM chat_sessions").fetchone()
        cs_sig = (int(cs_row[0] or 0), int(cs_row[1] or 0)) if cs_row else (0, 0)
    except Exception:
        cs_sig = (0, 0)
    return (
        act_total, max_act, act_cnt, max_last, pending_cnt, max_usage,
        ui_meta, live_sig, conn_cnt, note_sig, cs_sig,
    ), None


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
    file_sigs: list[tuple[int, int]],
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


def _hud_state_version(
    directory: Path,
    request: dict[str, Any],
    *,
    instance: str | None,
    store,
    active_chat: dict[str, Any] | None,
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
    chat_sig = (
        (
            str(active_chat.get("chatId") or ""),
            str(active_chat.get("turnId") or ""),
            bool(active_chat.get("isGenerating")),
        )
        if isinstance(active_chat, dict)
        else None
    )

    live_jobs_sig: list[tuple[str, str, str]] = []
    if get_multi_engine_manager is not None:
        live_jobs = _hud_read(lambda: get_multi_engine_manager(directory).list_jobs(limit=60, include_running=True)) or []
        for j in live_jobs:
            if isinstance(j, dict):
                live_jobs_sig.append((
                    str(j.get("jobId") or ""),
                    str(j.get("status") or ""),
                    str(j.get("progress") or ""),
                ))

    file_sigs = [
        _stat_sig(directory / "projects.json"),
        _stat_sig(directory / "desktop_prefs.json"),
        _stat_sig(directory / "hud_org.json"),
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
                    dv_row = db.execute("PRAGMA data_version").fetchone()
                    data_ver = int(dv_row[0] or 0) if dv_row else 0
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
    if req_raw not in (None, ""):
        req_lim = int(req_raw)
        if req_lim <= 0:
            return 0, 0
        return req_lim, req_lim + 16
    page_size = _load_hud_max_items(directory) if max_items is None else max_items
    if page_size <= 0:
        return 0, 0
    return page_size, page_size + 16


def _hud_cards(
    page: dict[str, Any],
    org: dict[str, Any],
    limit: int,
    *,
    apply_hud_org,
    page_size: int | None = None,
    db_has_more: bool = False,
    per_chat: bool = False,
    chat_limits: dict[str, int] | None = None,
    chat_db_has_more: dict[str, bool] | None = None,
) -> dict[str, Any]:
    filtered, archived_count = apply_hud_org(page.get("items") or [], org, archived_only=False)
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
        has_more_chats = bool(db_has_more)
        out: dict[str, Any] = {
            **page,
            "items": items,
            "count": len(items),
            "activeCount": sum(1 for item in items if item.get("isActive")),
            "archivedCount": archived_count,
            "hasMore": False,
            "hasMoreChats": has_more_chats,
            "perChat": True,
            "chatHasMore": chat_has_more,
        }
        if page_size is not None:
            out["pageSize"] = int(page_size)
        if limit > 0:
            out["cardLimit"] = int(limit)
        return out

    items = filtered if limit <= 0 else filtered[:limit]
    has_more = bool(limit > 0 and (len(filtered) > limit or db_has_more))
    out = {
        **page,
        "items": items,
        "count": len(items),
        "activeCount": sum(1 for item in items if item.get("isActive")),
        "archivedCount": archived_count,
        "hasMore": has_more,
    }
    if page_size is not None:
        out["pageSize"] = int(page_size)
    if limit > 0:
        out["cardLimit"] = int(limit)
    return out


def _ops_activity(
    directory: Path,
    store,
    *,
    get_multi_engine_manager,
    include_heavy: bool = True,
    max_items: int | None = None,
    card_limit: int | None = None,
    meta: dict[str, Any] | None = None,
    org: dict[str, Any] | None = None,
    detail_query: dict[str, Any] | None = None,
    per_chat: bool = False,
    chat_limits: dict[str, int] | None = None,
    max_chats: int | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if detail_query is not None and store is not None and hasattr(store, "activity_for_detail"):
        detail_res = _hud_read(
            lambda: store.activity_for_detail(
                seq=detail_query.get("seq"),
                turn_id=detail_query.get("turnId"),
                chat_id=detail_query.get("chatId"),
                include_log=include_heavy,
            )
        )
        if isinstance(detail_res, tuple) and len(detail_res) == 2 and detail_res[0]:
            detail_activity, ts_window = detail_res
            job_ids: set[str] = {
                str(j).strip() for j in (detail_query.get("jobIds") or []) if str(j or "").strip()
            }
            for row in detail_activity:
                jid = str(row.get("jobId") or "").strip()
                if jid:
                    job_ids.add(jid)
            win = (ts_window[0] - 120.0, ts_window[1] + 1800.0) if ts_window else None
            if win is not None and _supports_kwarg(store.list_engine_usage, "time_window"):
                usage = _hud_read(
                    store.list_engine_usage,
                    limit=200,
                    job_ids=(job_ids or None),
                    time_window=win,
                    include_previews=include_heavy,
                ) or []
            else:
                usage = _hud_read(store.list_engine_usage, limit=200, include_previews=include_heavy) or []
            live_jobs = _hud_read(
                lambda: get_multi_engine_manager(directory).list_jobs(limit=60, include_running=True)
            ) or []
            if meta is not None:
                meta["detailFastPath"] = True
            return detail_activity, [*live_jobs, *usage]

    resolved_cards = (
        card_limit
        if card_limit is not None
        else (_load_hud_max_items(directory) if max_items is None else max_items)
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
            with (store.read_snapshot() if hasattr(store, "read_snapshot") else nullcontext()) as snapshot:
                options: dict[str, Any] = {"snapshot": snapshot} if snapshot is not None else {}
                if not include_heavy and _supports_kwarg(store.activity, "include_log"):
                    options["include_log"] = False
                while len(activity) < row_cap:
                    page_sz = min(200, row_cap - len(activity))
                    page = _hud_read(lambda: store.activity(cursor, limit=page_sz, **options))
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
                            turn_id = str(it.get("turnId") or "")
                            if chat_id and chat_id in archived_chats:
                                continue
                            if turn_id and turn_id in archived_cards:
                                continue
                            if turn_id:
                                seen_turns.add((chat_id, turn_id))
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
        if not include_heavy and _supports_kwarg(store.list_engine_usage, "include_previews"):
            usage = _hud_read(store.list_engine_usage, limit=usage_limit, include_previews=False) or []
        else:
            usage = _hud_read(store.list_engine_usage, limit=usage_limit) or []
    else:
        usage = []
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
    get_multi_engine_manager=None,
) -> dict[str, Any]:
    from ..control_store import get_store
    from ..native_host import dashboard, health

    captured_ns = time.monotonic_ns()
    instance, service = _hud_read(health, directory) or (None, {})
    ctrl_path = directory / "control.sqlite3"
    store = _hud_read(get_store, ctrl_path, note_instance=instance or "") if _hud_read(ctrl_path.is_file) else None

    active_chat = _active_chat_for_hud()
    current_ver = _hud_state_version(
        directory,
        request,
        instance=instance,
        store=store,
        active_chat=active_chat,
        get_multi_engine_manager=get_multi_engine_manager,
    )
    client_ver = str(request.get("ifNoneMatch") or request.get("stateVersion") or "").strip()
    if client_ver and client_ver == current_ver:
        return {"unchanged": True, "stateVersion": current_ver}

    status = _hud_read(dashboard, directory, store if instance else None, instance, service)
    approvals = _hud_read(store.approvals) if instance and store is not None else None

    org = _hud_read(load_hud_org, directory)
    checkpoints = _hud_read(lambda: _hud_checkpoint_store((directory / "checkpoints").resolve()).list_checkpoints(limit=100))
    max_items = _hud_read(_load_hud_max_items, directory)
    limits = _hud_read(lambda: _resolve_hud_limit(directory, request, max_items=max_items))
    per_chat = bool(request.get("perChat"))
    chat_limits = _parse_chat_limits(request.get("chatLimits"))
    req_max_chats = request.get("maxChats")
    max_chats = max(1, min(200, int(req_max_chats))) if req_max_chats not in (None, "") else None
    include_timeline = bool(request.get("includeTimeline"))
    ops = timeline = None
    if org is not None and checkpoints is not None and limits is not None:
        limit, fetch_limit = limits

        def read_ops() -> dict[str, Any]:
            meta: dict[str, Any] = {}
            activity, usage = _call_ops_activity(
                _ops_activity,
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
            )
            grouped = build_ops_groups(
                (status or {}).get("activeCalls") or [], activity, checkpoints=checkpoints,
                engine_usage=usage, limit=0, lang=str(request.get("lang") or "zh-CN"),
                include_heavy_previews=False, active_chat=active_chat,
            )
            return _build_group_cards(
                _hud_cards,
                grouped,
                org,
                limit,
                max_items=max_items,
                meta=meta,
                per_chat=per_chat,
                chat_limits=chat_limits,
            )

        def read_timeline() -> dict[str, Any]:
            tl_limit = 10000 if fetch_limit <= 0 else fetch_limit
            page = build_unified_timeline(directory, None, limit=tl_limit, checkpoints=checkpoints)
            return _hud_cards(page, org, limit)

        ops = _hud_read(read_ops)
        if include_timeline:
            timeline = _hud_read(read_timeline)
    result = {
        "dashboard": status,
        "approvals": approvals,
        "ops": ops,
        "timeline": timeline,
        "stateVersion": current_ver,
    }
    if (
        not request.get("_skipDeltaTracker")
        and isinstance(ops, dict)
        and request.get("limit") in (None, "")
        and not chat_limits
        and max_chats is None
        and not request.get("includeTimeline")
    ):
        _HUD_DELTA_TRACKER.update(
            directory,
            str(request.get("lang") or "zh-CN"),
            result,
            captured_ns=captured_ns,
        )
    return result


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
                from ..control_store import get_store

                for row in get_store(ctrl_path).list_live_engine_prompts():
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
    from ..control_store import get_store
    from ..native_host import health

    active_calls: list[dict[str, Any]] = []
    store = None
    ctrl_path = directory / "control.sqlite3"
    if ctrl_path.is_file():
        instance, _service = health(directory)
        store = get_store(ctrl_path, note_instance=instance or "")
        if instance:
            try:
                active_calls = store.active_calls(instance)
            except Exception:
                active_calls = []
    max_items = _load_hud_max_items(directory)
    limit, fetch_limit = _resolve_hud_limit(directory, request, max_items=max_items)
    org = load_hud_org(directory)
    cp_store = _hud_checkpoint_store((directory / "checkpoints").resolve())
    cps = cp_store.list_checkpoints(limit=100, copy=False)
    lang = str(request.get("lang") or "zh-CN")
    if op == "ops.groups":
        per_chat = bool(request.get("perChat"))
        chat_limits = _parse_chat_limits(request.get("chatLimits"))
        req_max_chats = request.get("maxChats")
        max_chats = max(1, min(200, int(req_max_chats))) if req_max_chats not in (None, "") else None
        meta: dict[str, Any] = {}
        recent_activity, engine_usage = _call_ops_activity(
            _ops_activity,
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
        )
        grouped = build_ops_groups(
            active_calls, recent_activity, checkpoints=cps, engine_usage=engine_usage,
            limit=0, lang=lang, include_heavy_previews=False,
            active_chat=_active_chat_for_hud(),
        )
        return _build_group_cards(
            _hud_cards,
            grouped,
            org,
            limit,
            max_items=max_items,
            meta=meta,
            per_chat=per_chat,
            chat_limits=chat_limits,
        )
    if op == "hud.archive.list":
        recent_activity, engine_usage = _call_ops_activity(
            _ops_activity,
            directory,
            store,
            include_heavy=True,
            max_items=max_items,
            card_limit=0,
            org=None,
        )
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

    def _find_detail_card(items: list[dict[str, Any]]) -> dict[str, Any] | None:
        found = next((x for x in items if x.get("id") == group_id), None)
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

    detail_query: dict[str, Any] | None = None
    if group_id or request.get("turnId"):
        seq_val: int | None = None
        if group_id.startswith("ops_") and group_id[4:].isdigit():
            seq_val = int(group_id[4:])
        q_turn = str(request.get("turnId") or "").strip()
        q_chat = str(request.get("chatId") or "").strip()
        q_jobs = [str(j) for j in (request.get("jobIds") or []) if str(j or "").strip()]
        if not q_turn and group_id.startswith("ops_live_"):
            live_cid = group_id.removeprefix("ops_live_")
            for ac in active_calls:
                if str(ac.get("id") or "") == live_cid or str(ac.get("callId") or "") == live_cid:
                    q_turn = str(ac.get("turnId") or "").strip()
                    q_chat = q_chat or str(ac.get("chatId") or "").strip()
                    if ac.get("jobId"):
                        q_jobs.append(str(ac.get("jobId")))
                    break
        if seq_val is not None or q_turn:
            detail_query = {
                "seq": seq_val,
                "turnId": q_turn or None,
                "chatId": q_chat or None,
                "jobIds": q_jobs,
            }

    detail_meta: dict[str, Any] = {}
    recent_activity, engine_usage = _call_ops_activity(
        _ops_activity,
        directory,
        store,
        include_heavy=True,
        max_items=max_items,
        card_limit=0,
        meta=detail_meta,
        org=None,
        detail_query=detail_query,
    )
    active_chat_cached = _active_chat_for_hud(probe=False)
    grouped = build_ops_groups(
        active_calls, recent_activity, checkpoints=cps, engine_usage=engine_usage,
        limit=0, lang=lang, active_chat=active_chat_cached,
    )
    # Allow viewing details for both active and archived items
    active_items, _ = apply_hud_org(grouped.get("items") or [], org, archived_only=False)
    arch_items, _ = apply_hud_org(grouped.get("items") or [], org, archived_only=True)
    items = [*active_items, *arch_items]
    card = _find_detail_card(items)
    if card is None and detail_meta.get("detailFastPath"):
        # Seamless fallback to full scan if targeted window missed an edge-case card
        recent_activity, engine_usage = _call_ops_activity(
            _ops_activity,
            directory,
            store,
            include_heavy=True,
            max_items=max_items,
            card_limit=0,
            org=None,
        )
        grouped = build_ops_groups(
            active_calls, recent_activity, checkpoints=cps, engine_usage=engine_usage,
            limit=0, lang=lang, active_chat=active_chat_cached,
        )
        active_items, _ = apply_hud_org(grouped.get("items") or [], org, archived_only=False)
        arch_items, _ = apply_hud_org(grouped.get("items") or [], org, archived_only=True)
        items = [*active_items, *arch_items]
        card = _find_detail_card(items)
    diffs: list[dict[str, Any]] = []
    include_diffs = request.get("includeDiffs") is not False
    if include_diffs and card and card.get("checkpointIds"):
        diff_res = cp_store.diff_checkpoints_batch(card["checkpointIds"])
        diffs = (diff_res.get("diffs") or []) if isinstance(diff_res, dict) else []
    return {"card": card, "diffs": diffs}


_HUD_DELTA_MAX_UPSERTS = 12
_HUD_DELTA_MAX_BYTES = 65536
_HUD_DELTA_MAX_ENTRIES = 16


def _stable_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class HudDeltaTracker:
    """Thread-safe per-(directory, lang) baseline snapshot store for HUD delta pushes."""

    def __init__(self, *, max_entries: int = _HUD_DELTA_MAX_ENTRIES) -> None:
        self._lock = threading.Lock()
        self._max_entries = max(1, int(max_entries))
        self._snapshots: dict[tuple[str, str], dict[str, Any]] = {}

    @staticmethod
    def _key(directory: Path, lang: str) -> tuple[str, str]:
        return (str(Path(directory).resolve()), str(lang or "zh-CN"))

    @staticmethod
    def build_snapshot(
        batch: dict[str, Any],
        *,
        captured_ns: int | None = None,
        prev_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if not isinstance(batch, dict):
            return None
        ops = batch.get("ops")
        if not isinstance(ops, dict):
            return None
        items = ops.get("items") or []
        cards_by_id: dict[str, tuple[str, dict[str, Any]]] = {}
        order_ids: list[str] = []
        for card in items:
            if not isinstance(card, dict):
                continue
            cid = str(card.get("id") or "").strip()
            if not cid:
                continue
            order_ids.append(cid)
            cards_by_id[cid] = (_stable_json(card), card)
        dashboard = batch.get("dashboard")
        if isinstance(dashboard, dict):
            projects_json = _stable_json(dashboard.get("projects"))
        elif prev_snapshot is not None:
            projects_json = str(prev_snapshot.get("projectsJson") or "null")
        else:
            projects_json = "null"
        approvals = batch.get("approvals")
        if approvals is not None:
            approvals_json = _stable_json(approvals)
        elif prev_snapshot is not None:
            approvals_json = str(prev_snapshot.get("approvalsJson") or "null")
        else:
            approvals_json = "null"
        return {
            "stateVersion": str(batch.get("stateVersion") or ""),
            "capturedNs": int(captured_ns) if captured_ns is not None else time.monotonic_ns(),
            "cardsById": cards_by_id,
            "orderIds": order_ids,
            "archivedCount": int(ops.get("archivedCount") or 0),
            "hasMore": bool(ops.get("hasMore")),
            "hasMoreChats": bool(ops.get("hasMoreChats")),
            "perChat": bool(ops.get("perChat")),
            "chatHasMore": dict(ops.get("chatHasMore") or {}) if isinstance(ops.get("chatHasMore"), dict) else {},
            "pageSize": int(ops.get("pageSize") or 0),
            "projectsJson": projects_json,
            "approvalsJson": approvals_json,
        }

    def get(self, directory: Path, lang: str = "zh-CN") -> dict[str, Any] | None:
        key = self._key(directory, lang)
        with self._lock:
            snap = self._snapshots.get(key)
            return dict(snap) if snap is not None else None

    def set_snapshot(self, directory: Path, lang: str, snapshot: dict[str, Any]) -> bool:
        key = self._key(directory, lang)
        incoming_ns = int(snapshot.get("capturedNs") or 0)
        with self._lock:
            existing = self._snapshots.get(key)
            if existing is not None:
                existing_ns = int(existing.get("capturedNs") or 0)
                if incoming_ns and existing_ns and incoming_ns < existing_ns:
                    return False
            elif len(self._snapshots) >= self._max_entries:
                oldest = next(iter(self._snapshots))
                self._snapshots.pop(oldest, None)
            self._snapshots[key] = snapshot
            return True

    def update(
        self,
        directory: Path,
        lang: str,
        batch: dict[str, Any],
        *,
        captured_ns: int | None = None,
    ) -> dict[str, Any] | None:
        snap = self.build_snapshot(batch, captured_ns=captured_ns)
        if snap is None:
            return None
        if not self.set_snapshot(directory, lang, snap):
            return None
        return snap

    def clear(self, directory: Path | None = None, lang: str | None = None) -> None:
        with self._lock:
            if directory is None:
                self._snapshots.clear()
                return
            resolved = str(Path(directory).resolve())
            if lang is not None:
                self._snapshots.pop((resolved, str(lang or "zh-CN")), None)
                return
            for key in [k for k in self._snapshots if k[0] == resolved]:
                self._snapshots.pop(key, None)


_HUD_DELTA_TRACKER = HudDeltaTracker()


def build_hud_delta(
    directory: Path,
    *,
    lang: str = "zh-CN",
    _hud_batch_fn=None,
    tracker: HudDeltaTracker | None = None,
) -> dict[str, Any] | None:
    """Compute a compact dirty-card delta against the last full hud_batch baseline."""
    norm_lang = str(lang or "zh-CN")
    active_tracker = tracker if tracker is not None else _HUD_DELTA_TRACKER
    prev = active_tracker.get(directory, norm_lang)
    if prev is None:
        return None

    batch_fn = _hud_batch_fn
    if batch_fn is None:
        from . import hub_bridge
        batch_fn = hub_bridge._hud_batch

    prev_ver = str(prev.get("stateVersion") or "")
    captured_ns = time.monotonic_ns()
    batch_req: dict[str, Any] = {"lang": norm_lang, "ifNoneMatch": prev_ver, "_skipDeltaTracker": True}
    if prev.get("perChat"):
        batch_req["perChat"] = True
    try:
        batch = batch_fn(directory, batch_req)
    except Exception:
        return None
    if not isinstance(batch, dict) or batch.get("unchanged"):
        return None

    new_snap = active_tracker.build_snapshot(batch, captured_ns=captured_ns, prev_snapshot=prev)
    if new_snap is None:
        return None
    if not active_tracker.set_snapshot(directory, norm_lang, new_snap):
        return None

    prev_cards = prev["cardsById"]
    new_cards = new_snap["cardsById"]
    upserts: list[dict[str, Any]] = []
    for cid in new_snap["orderIds"]:
        new_json, new_card = new_cards[cid]
        prev_entry = prev_cards.get(cid)
        if prev_entry is None or prev_entry[0] != new_json:
            upserts.append(new_card)

    if len(upserts) > _HUD_DELTA_MAX_UPSERTS:
        return None

    if new_snap.get("pageSize") != prev.get("pageSize"):
        return None

    removed_ids = [cid for cid in prev["orderIds"] if cid not in new_cards]
    dashboard = batch.get("dashboard")
    approvals = batch.get("approvals")

    delta: dict[str, Any] = {
        "mode": "delta",
        "lang": norm_lang,
        "prevStateVersion": prev_ver,
        "stateVersion": new_snap["stateVersion"],
        "upserts": upserts,
        "removedIds": removed_ids,
        "orderIds": list(new_snap["orderIds"]),
        "archivedCount": new_snap["archivedCount"],
        "hasMore": bool(new_snap.get("hasMore")),
    }
    if new_snap.get("perChat"):
        delta["perChat"] = True
        delta["hasMoreChats"] = bool(new_snap.get("hasMoreChats"))
        delta["chatHasMore"] = dict(new_snap.get("chatHasMore") or {})
    if new_snap.get("pageSize"):
        delta["pageSize"] = int(new_snap["pageSize"])
    if isinstance(dashboard, dict):
        delta["activeCalls"] = list(dashboard.get("activeCalls") or [])
        if new_snap["projectsJson"] != prev["projectsJson"]:
            projects = dashboard.get("projects")
            delta["projects"] = projects if projects is not None else []
    if approvals is not None and new_snap["approvalsJson"] != prev["approvalsJson"]:
        delta["approvals"] = approvals

    if len(json.dumps(delta, ensure_ascii=False).encode("utf-8")) > _HUD_DELTA_MAX_BYTES:
        return None
    return delta
