"""Pending tool-call turn binding and immutable (chat_id, rid) -> card_id mapping in control.sqlite3."""
from __future__ import annotations

from contextlib import closing
import logging
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any
import uuid
import weakref

from . import gemini_client_state

logger = logging.getLogger(__name__)
PENDING_TTL_SEC = 600.0
_BOOT_ID = uuid.uuid4().hex[:16]

_REGISTRY_LOCK = threading.Lock()
_REGISTRY_GEN = 0
# chat_id -> {(norm_db_path_str, store_id_or_0): (weakref_or_None, Path, gen)}
_PENDING_TARGETS_BY_CHAT: dict[str, dict[tuple[str, int], tuple[weakref.ref[Any] | None, Path, int]]] = {}
_TLS = threading.local()


def _tls_tx_depths() -> dict[int, int]:
    depths = getattr(_TLS, "tx_depths", None)
    if depths is None:
        depths = {}
        _TLS.tx_depths = depths
    return depths


def _tls_pending_chats() -> dict[int, set[str]]:
    chats = getattr(_TLS, "tx_pending_chats", None)
    if chats is None:
        chats = {}
        _TLS.tx_pending_chats = chats
    return chats


def _tls_deferred_events() -> dict[int, list[dict[str, Any]]]:
    events = getattr(_TLS, "tx_deferred_events", None)
    if events is None:
        events = {}
        _TLS.tx_deferred_events = events
    return events


def _is_in_tx(store: Any) -> bool:
    return store is not None and _tls_tx_depths().get(id(store), 0) > 0


def enter_tx(store: Any) -> None:
    """Track active Store.tx() depth on the current thread to prevent nested write transactions."""
    if store is None:
        return
    sid = id(store)
    depths = _tls_tx_depths()
    depths[sid] = depths.get(sid, 0) + 1


def exit_tx(store: Any, *, committed: bool) -> None:
    """Run deferred post-commit turn confirmations after the outermost Store.tx() commits."""
    if store is None:
        return
    sid = id(store)
    depths = _tls_tx_depths()
    depth = depths.get(sid, 0)
    if depth > 1:
        depths[sid] = depth - 1
        return
    depths.pop(sid, None)
    deferred = _tls_deferred_events().pop(sid, [])
    pending_chats = _tls_pending_chats().pop(sid, set())
    if not committed or getattr(store, "_closed", False):
        return
    for event in deferred:
        _reconcile_store_for_event(store, event)
    for cid in pending_chats:
        snap = gemini_client_state.get_chat_snapshot(cid)
        if snap and snap.get("identityStatus") == "confirmed" and snap.get("turnId"):
            _reconcile_store_for_event(store, snap)


def ensure_tables(conn: sqlite3.Connection) -> None:
    """Create pending_tool_bindings and turn_cards tables (transaction-safe, no implicit COMMIT)."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS pending_tool_bindings(
            call_id TEXT PRIMARY KEY,
            chat_id TEXT NOT NULL,
            tab_instance_id TEXT NOT NULL DEFAULT '',
            dom_turn_seq INTEGER,
            submission_seq INTEGER NOT NULL DEFAULT 0,
            created_ts REAL NOT NULL,
            card_id TEXT NOT NULL DEFAULT '', boot_id TEXT NOT NULL DEFAULT ''
        )
        """
    )
    cols = {r[1] for r in conn.execute("PRAGMA table_info(pending_tool_bindings)")}
    if "card_id" not in cols:
        conn.execute("ALTER TABLE pending_tool_bindings ADD COLUMN card_id TEXT NOT NULL DEFAULT ''")
    if "boot_id" not in cols:
        conn.execute("ALTER TABLE pending_tool_bindings ADD COLUMN boot_id TEXT NOT NULL DEFAULT ''")
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_pending_tool_bindings_chat
            ON pending_tool_bindings(chat_id, submission_seq, dom_turn_seq)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS turn_cards(
            chat_id TEXT NOT NULL,
            rid TEXT NOT NULL,
            first_visible_seq INTEGER NOT NULL,
            card_id TEXT NOT NULL,
            org_key TEXT NOT NULL DEFAULT '',
            created_ts REAL NOT NULL,
            PRIMARY KEY(chat_id, rid)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_turn_cards_chat_seq
            ON turn_cards(chat_id, first_visible_seq)
        """
    )


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
        (table_name,),
    ).fetchone()
    return row is not None


def _active_tool_calls_columns(conn: sqlite3.Connection) -> set[str]:
    if not _table_exists(conn, "active_tool_calls"):
        return set()
    return {str(row[1]) for row in conn.execute("PRAGMA table_info(active_tool_calls)").fetchall()}


def _hidden_actions() -> frozenset[str]:
    from .ops_groups import HIDDEN_OPS_ACTIONS

    return frozenset(HIDDEN_OPS_ACTIONS)


def is_visible_ops_action(action: str | None) -> bool:
    return str(action or "").strip() not in _hidden_actions()


def _conn_db_path(conn: sqlite3.Connection) -> Path | None:
    try:
        for row in conn.execute("PRAGMA database_list").fetchall():
            if str(row[1]) == "main":
                raw = str(row[2] or "").strip()
                if raw and raw != ":memory:":
                    return Path(raw)
    except sqlite3.Error:
        return None
    return None


def _norm_path_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _store_target_key(store: Any) -> tuple[str, int] | None:
    raw = str(getattr(store, "path", "") or "")
    if not raw or raw == ":memory:" or raw.startswith("file:"):
        return None
    return (_norm_path_key(Path(raw)), id(store))


def _register_pending_target(chat_id: str, conn: sqlite3.Connection, store: Any = None) -> None:
    global _REGISTRY_GEN
    db_path: Path | None = None
    store_ref: weakref.ref[Any] | None = None
    store_id = 0
    if store is not None and getattr(store, "path", None):
        raw = str(store.path)
        if raw and raw != ":memory:" and not raw.startswith("file:"):
            db_path = Path(raw)
            store_id = id(store)
            try:
                store_ref = weakref.ref(store)
            except TypeError:
                store_ref = None
    if db_path is None:
        db_path = _conn_db_path(conn)
    if db_path is None:
        return
    key = (_norm_path_key(db_path), store_id)
    with _REGISTRY_LOCK:
        _REGISTRY_GEN += 1
        _PENDING_TARGETS_BY_CHAT.setdefault(chat_id, {})[key] = (store_ref, db_path, _REGISTRY_GEN)


def detach_store(store: Any) -> None:
    """Remove a closing Store instance from the in-memory pending-confirmation registry."""
    target_key = _store_target_key(store)
    if target_key is None:
        return
    with _REGISTRY_LOCK:
        for cid in list(_PENDING_TARGETS_BY_CHAT.keys()):
            targets = _PENDING_TARGETS_BY_CHAT.get(cid)
            if not targets:
                continue
            targets.pop(target_key, None)
            if not targets:
                _PENDING_TARGETS_BY_CHAT.pop(cid, None)


def clear_draft_conflict_pending(
    conn: sqlite3.Connection,
    *,
    instance: str,
    draft_path: str,
    target_chat_id: str,
) -> int:
    """Drop pending_tool_bindings for draft calls whose provisional observed_chat_id conflicts."""
    if not _table_exists(conn, "pending_tool_bindings") or not _table_exists(conn, "active_tool_calls"):
        return 0
    cur = conn.execute(
        """
        DELETE FROM pending_tool_bindings
        WHERE call_id IN (
            SELECT id FROM active_tool_calls
            WHERE instance=? AND chat_path=? AND observed_chat_id IS NOT NULL AND observed_chat_id<>?
        )
        """,
        (instance, draft_path, target_chat_id),
    )
    return max(0, int(cur.rowcount or 0))


def _call_has_explicit_turn_id(conn: sqlite3.Connection, call_id: str) -> bool:
    if _table_exists(conn, "active_tool_calls"):
        row = conn.execute(
            "SELECT turn_id FROM active_tool_calls WHERE id=? AND COALESCE(turn_id, '') != '' LIMIT 1",
            (call_id,),
        ).fetchone()
        if row is not None:
            return True
    if _table_exists(conn, "activity"):
        row = conn.execute(
            "SELECT turn_id FROM activity WHERE call_id=? AND COALESCE(turn_id, '') != '' LIMIT 1",
            (call_id,),
        ).fetchone()
        if row is not None:
            return True
    return False


def _row_matches_turn(
    row_tab: str,
    row_dom_seq: int | None,
    row_sub_seq: int,
    *,
    tab: str,
    dom_seq: int | None,
    sub_seq: int,
) -> bool:
    """Only legacy calls without an execution owner need the full observation tuple."""
    if (row_sub_seq <= 0 and row_dom_seq is None) or (sub_seq <= 0 and dom_seq is None):
        return False
    return row_tab == tab and row_sub_seq == sub_seq and row_dom_seq == dom_seq


def _prune_stale_pending(
    conn: sqlite3.Connection, chat_id: str = "", current_submission_seq: int = 0,
    now: float | None = None, ttl_sec: float = PENDING_TTL_SEC,
) -> int:
    if not _table_exists(conn, "pending_tool_bindings"):
        return 0
    cutoff = (time.time() if now is None else float(now)) - float(ttl_sec)
    cid, sub = str(chat_id or "").strip(), max(0, int(current_submission_seq or 0))
    clauses, params = ["created_ts < ?"], [cutoff]
    if cid and sub > 0:
        clauses.append("(chat_id = ? AND boot_id = ? AND card_id='' AND submission_seq > 0 AND submission_seq < ?)")
        params.extend([cid, _BOOT_ID, sub])
    cur = conn.execute(f"DELETE FROM pending_tool_bindings WHERE {' OR '.join(clauses)}", params)  # noqa: S608
    return max(0, int(cur.rowcount or 0))


def has_active_pending_bindings(
    conn: sqlite3.Connection, chat_id: str, *, now: float | None = None, ttl_sec: float = PENDING_TTL_SEC,
) -> bool:
    if not chat_id or not _table_exists(conn, "pending_tool_bindings"):
        return False
    cutoff = (time.time() if now is None else float(now)) - float(ttl_sec)
    return conn.execute(
        "SELECT 1 FROM pending_tool_bindings WHERE chat_id=? AND created_ts>=? LIMIT 1",
        (chat_id, cutoff),
    ).fetchone() is not None


def record_pending_call(
    conn: sqlite3.Connection,
    *,
    call_id: str,
    chat_id: str,
    tab_instance_id: str = "",
    dom_turn_seq: int | None = None,
    submission_seq: int = 0,
    now: float | None = None,
    store: Any = None, card_id: str = "",
) -> bool:
    """Record a tool call started before native RID confirmation; re-checks latest confirmed state."""
    cid = str(chat_id or "").strip()
    call_key = str(call_id or "").strip()
    seq_val = dom_turn_seq if type(dom_turn_seq) is int and dom_turn_seq >= 0 else None
    sub_val = max(0, int(submission_seq or 0))
    if not cid or not call_key or (not card_id and seq_val is None and sub_val <= 0):
        return False
    ensure_tables(conn)
    ts = time.time() if now is None else float(now)
    _prune_stale_pending(conn, chat_id=cid, now=ts)
    if _call_has_explicit_turn_id(conn, call_key):
        return False
    tab = str(tab_instance_id or "").strip()
    conn.execute(
        """
        INSERT OR REPLACE INTO pending_tool_bindings(
            call_id, chat_id, tab_instance_id, dom_turn_seq, submission_seq, created_ts, boot_id, card_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (call_key, cid, tab, seq_val, sub_val, ts, _BOOT_ID, card_id),
    )
    _register_pending_target(cid, conn, store=store)

    # Guard against race where turn_confirmed fired before this pending row was registered.
    if store is not None and _is_in_tx(store):
        _tls_pending_chats().setdefault(id(store), set()).add(cid)
    else:
        snap = gemini_client_state.get_chat_snapshot(cid)
        if snap and snap.get("identityStatus") == "confirmed" and snap.get("turnId"):
            confirm_pending_for_turn(
                conn,
                chat_id=cid,
                rid=str(snap["turnId"]), card_id=snap.get("cardId", ""),
                tab_instance_id=str(snap.get("tabInstanceId") or ""),
                dom_turn_seq=snap.get("domTurnSeq"),
                submission_seq=int(snap.get("submissionSeq") or 0),
                now=now,
            )
    return True


def register_card_seq(
    conn: sqlite3.Connection,
    *,
    chat_id: str,
    rid: str,
    seq: int,
    org_key: str = "", card_id: str = "",
    now: float | None = None,
) -> str:
    """Persist and return the immutable card_id for (chat_id, rid) using seq only for untagged history."""
    cid = str(chat_id or "").strip()
    norm_rid = str(rid or "").strip()
    seq_int = int(seq or 0)
    if not cid or not norm_rid or seq_int <= 0:
        return ""
    ensure_tables(conn)
    default_card = card_id or f"ops_{seq_int}"
    ts = time.time() if now is None else float(now)
    conn.execute(
        """
        INSERT OR IGNORE INTO turn_cards(
            chat_id, rid, first_visible_seq, card_id, org_key, created_ts
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (cid, norm_rid, seq_int, default_card, str(org_key or "").strip(), ts),
    )
    row = conn.execute(
        "SELECT card_id FROM turn_cards WHERE chat_id=? AND rid=?",
        (cid, norm_rid),
    ).fetchone()
    return str(row[0]) if row else default_card


def on_activity_inserted(
    conn: sqlite3.Connection,
    *,
    chat_id: str,
    turn_id: str,
    action: str | None,
    seq: int, card_id: str = "",
) -> str:
    """Register turn_cards mapping when a visible activity row already has confirmed chat_id + turn_id."""
    if not chat_id or not turn_id or not is_visible_ops_action(action):
        return ""
    return register_card_seq(conn, chat_id=chat_id, rid=turn_id, seq=seq, card_id=card_id)


def _active_call_matches_chat(
    chat_path: str | None,
    observed_chat_id: str | None,
    target_chat_id: str,
) -> bool:
    from . import gemini_chat_probe

    path = str(chat_path or "").strip()
    observed = str(observed_chat_id or "").strip()
    if path.startswith("draft:"):
        return observed == target_chat_id
    parsed = gemini_chat_probe.parse_gemini_chat_url(path)
    if observed and observed != parsed:
        return False
    return parsed == target_chat_id


def _update_active_call_turn_id(
    conn: sqlite3.Connection,
    active_cols: set[str],
    *,
    call_id: str,
    chat_id: str,
    rid: str,
) -> int:
    if "chat_path" in active_cols:
        has_obs = "observed_chat_id" in active_cols
        if has_obs:
            rows = conn.execute(
                "SELECT chat_path, observed_chat_id FROM active_tool_calls WHERE id=? AND COALESCE(turn_id, '') = ''",
                (call_id,),
            ).fetchall()
        else:
            rows = [
                (r[0], None)
                for r in conn.execute(
                    "SELECT chat_path FROM active_tool_calls WHERE id=? AND COALESCE(turn_id, '') = ''",
                    (call_id,),
                ).fetchall()
            ]
        updated = 0
        for row_path, row_obs in rows:
            if not _active_call_matches_chat(row_path, row_obs, chat_id):
                continue
            if has_obs:
                cur = conn.execute(
                    """
                    UPDATE active_tool_calls SET turn_id=?
                    WHERE id=? AND COALESCE(turn_id, '') = ''
                      AND COALESCE(chat_path, '') = ? AND COALESCE(observed_chat_id, '') = ?
                    """,
                    (rid, call_id, str(row_path or ""), str(row_obs or "")),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE active_tool_calls SET turn_id=?
                    WHERE id=? AND COALESCE(turn_id, '') = '' AND COALESCE(chat_path, '') = ?
                    """,
                    (rid, call_id, str(row_path or "")),
                )
            updated += max(0, int(cur.rowcount or 0))
        return updated

    cur = conn.execute(
        "UPDATE active_tool_calls SET turn_id=? WHERE id=? AND COALESCE(turn_id, '') = ''",
        (rid, call_id),
    )
    return max(0, int(cur.rowcount or 0))


def confirm_pending_for_turn(
    conn: sqlite3.Connection,
    *,
    chat_id: str,
    rid: str, card_id: str = "",
    tab_instance_id: str = "",
    dom_turn_seq: int | None = None,
    submission_seq: int = 0,
    now: float | None = None,
) -> dict[str, Any]:
    """Backfill matching pending calls across active_tool_calls & activity with strict chat_id guards."""
    cid = str(chat_id or "").strip()
    norm_rid = str(rid or "").strip()
    empty = {"confirmed_call_ids": [], "updated_active": 0, "updated_activity": 0, "card_id": ""}
    if not cid or not norm_rid:
        return empty
    ensure_tables(conn)
    tab = str(tab_instance_id or "").strip()
    dom_seq = dom_turn_seq if type(dom_turn_seq) is int and dom_turn_seq >= 0 else None
    sub_seq = max(0, int(submission_seq or 0))
    _prune_stale_pending(conn, chat_id=cid, current_submission_seq=sub_seq, now=now)

    rows = conn.execute(
        """
        SELECT call_id, tab_instance_id, dom_turn_seq, submission_seq, card_id
        FROM pending_tool_bindings
        WHERE chat_id=? AND (boot_id='' OR boot_id=?)
        ORDER BY created_ts ASC, call_id ASC
        """,
        (cid, _BOOT_ID),
    ).fetchall()
    matched_ids = [
        str(r[0])
        for r in rows
        if (r[4] == card_id if r[4] and card_id else _row_matches_turn(
            str(r[1] or ""), r[2], int(r[3] or 0), tab=tab, dom_seq=dom_seq, sub_seq=sub_seq,
        ))
    ]
    if not matched_ids:
        return empty

    active_cols = _active_tool_calls_columns(conn)
    has_activity = _table_exists(conn, "activity")
    updated_active = 0
    updated_activity = 0

    for call_id in matched_ids:
        if active_cols:
            updated_active += _update_active_call_turn_id(
                conn, active_cols, call_id=call_id, chat_id=cid, rid=norm_rid,
            )
        if has_activity:
            cur = conn.execute(
                """
                UPDATE activity
                SET turn_id=?
                WHERE call_id=? AND chat_id=? AND COALESCE(turn_id, '') = ''
                """,
                (norm_rid, call_id, cid),
            )
            updated_activity += max(0, int(cur.rowcount or 0))
        conn.execute("DELETE FROM pending_tool_bindings WHERE call_id=?", (call_id,))

    owner = card_id or next((r[4] for r in rows if r[4] and r[0] in matched_ids), "")
    card_id = ""
    if has_activity:
        act_rows = conn.execute(
            "SELECT seq, action FROM activity WHERE chat_id=? AND turn_id=? ORDER BY seq ASC",
            (cid, norm_rid),
        ).fetchall()
        for act_seq, act_action in act_rows:
            if act_seq is not None and is_visible_ops_action(act_action):
                card_id = register_card_seq(conn, chat_id=cid, rid=norm_rid, seq=int(act_seq), now=now, card_id=owner)
                break

    return {
        "confirmed_call_ids": matched_ids,
        "updated_active": updated_active,
        "updated_activity": updated_activity,
        "card_id": card_id,
    }


def get_card_mapping(conn: sqlite3.Connection, chat_id: str, rid: str) -> dict[str, Any] | None:
    """Return the persisted turn_cards mapping for (chat_id, rid), or None."""
    cid = str(chat_id or "").strip()
    norm_rid = str(rid or "").strip()
    if not cid or not norm_rid or not _table_exists(conn, "turn_cards"):
        return None
    row = conn.execute(
        """
        SELECT chat_id, rid, first_visible_seq, card_id, org_key, created_ts
        FROM turn_cards
        WHERE chat_id=? AND rid=?
        """,
        (cid, norm_rid),
    ).fetchone()
    if row is None:
        return None
    return {
        "chat_id": str(row[0]),
        "rid": str(row[1]),
        "first_visible_seq": int(row[2]),
        "card_id": str(row[3]),
        "org_key": str(row[4] or ""),
        "created_ts": float(row[5]),
    }


def get_chat_card_mappings(conn: sqlite3.Connection, chat_id: str) -> dict[str, dict[str, Any]]:
    """Return all turn_cards mappings for chat_id keyed by rid in chronological first_visible_seq order."""
    cid = str(chat_id or "").strip()
    if not cid or not _table_exists(conn, "turn_cards"):
        return {}
    rows = conn.execute(
        """
        SELECT chat_id, rid, first_visible_seq, card_id, org_key, created_ts
        FROM turn_cards
        WHERE chat_id=?
        ORDER BY first_visible_seq ASC, rid ASC
        """,
        (cid,),
    ).fetchall()
    return {
        str(r[1]): {
            "chat_id": str(r[0]),
            "rid": str(r[1]),
            "first_visible_seq": int(r[2]),
            "card_id": str(r[3]),
            "org_key": str(r[4] or ""),
            "created_ts": float(r[5]),
        }
        for r in rows
    }


def job_origin(conn, job_id, chat_path):
    """Look up the launch context before a poll can borrow a newer chat submission."""
    from .gemini_chat_probe import parse_gemini_chat_url

    cid = parse_gemini_chat_url(chat_path or "")
    for table, path, order in (("activity", "'/app/' || chat_id", "seq"),
                               ("active_tool_calls", "chat_path", "started")):
        for predicate in ("job_id=?", "instr(',' || job_id || ',', ',' || ? || ',') > 0 AND job_id IS NOT NULL"):
            row = conn.execute(
                f"SELECT {path},chat_title,turn_id,turn_prompt,card_id FROM {table} "  # noqa: S608
                f"WHERE {predicate} AND card_id IS NOT NULL ORDER BY {order} LIMIT 1", (job_id,),
            ).fetchone()
            if row and row[0] and (not cid or parse_gemini_chat_url(row[0]) == cid):
                return tuple(row)
    return None


def resolve_tool_start(
    *, chat_path: str | None, chat_title: str | None, turn_id: str | None, turn_prompt: str | None,
    card_id: str = "", conn: sqlite3.Connection | None = None,
) -> tuple[str | None, str | None, str | None, str | None, str | None, dict[str, Any] | None, str]:
    """Capture the execution owner once. Unknown snapshots never supply a native RID."""
    from . import gemini_chat_probe as probe

    provisional = not chat_path or chat_path.startswith("draft:")
    observed = pending = None
    cid = "" if provisional else probe.parse_gemini_chat_url(chat_path)
    if card_id and cid:
        return chat_path, chat_title, turn_id, turn_prompt, None, None, card_id
    ctx = {}
    if provisional or not (chat_title and turn_id and turn_prompt):
        try:
            ctx = probe.get_active_gemini_chat(max_age=0.25) or {}
        except Exception as exc:
            logger.debug("resolve_tool_start context lookup failed: %s", exc)
    active = str(ctx.get("chatId") or "").strip()
    if provisional and active:
        cid = active
        if not chat_path:
            chat_path = f"/app/{cid}"
        else:
            observed = cid
    if not cid:
        return chat_path, chat_title, turn_id, turn_prompt, observed, None, card_id
    if active != cid:
        ctx = {}
    status = ctx.get("identityStatus")
    caller_supplied_prompt = turn_prompt is not None
    rid = ctx.get("turnId") if status == "confirmed" else ""
    if turn_id and turn_id != rid:
        ctx = {}
        status = ""
    if ctx:
        chat_title = chat_title if chat_title is not None else ctx.get("chatTitle") or None
        turn_prompt = turn_prompt if turn_prompt is not None else ctx.get("turnPrompt") or None
        if status in ("confirmed", "pending"):
            resolved = rid
            try:
                resolved = probe.notify_turn_tool_start(cid, turn_prompt or "", turn_id=rid or "")
            except Exception as exc:
                logger.debug("tool start notification failed: %s", exc)
            if turn_id is None:
                turn_id = resolved if status == "confirmed" else ""
    mapped = get_card_mapping(conn, cid, turn_id) if conn is not None and turn_id else None
    if conn is not None and not turn_id and status != "pending" and not ctx.get("turnId"):
        # Recover a recent cold unknown observation without gluing onto ancient historical cards.
        previous = conn.execute(
            "SELECT card_id FROM activity WHERE chat_id=? AND card_id IS NOT NULL "
            "AND COALESCE(started,created) >= ? "
            "ORDER BY COALESCE(started,created) DESC, seq DESC LIMIT 1",
            (cid, time.time() - 600.0),
        ).fetchone()
        if previous:
            mapped = {"card_id": previous[0]}
    card_id = card_id or gemini_client_state.execution_card(
        cid, turn_id or "", preferred=mapped["card_id"] if mapped else "", captured=ctx.get("cardId", ""),
        unknown_fallback=(status == "unknown"),
    )
    if status == "unknown" and not caller_supplied_prompt and ctx.get("cardId") and card_id != ctx.get("cardId"):
        turn_prompt = None
    if status == "pending" and not turn_id:
        pending = dict(chat_id=cid, tab_instance_id=ctx.get("tabInstanceId") or "",
                       dom_turn_seq=ctx.get("domTurnSeq"), submission_seq=ctx.get("submissionSeq") or 0,
                       card_id=card_id)
    return chat_path, chat_title, turn_id, turn_prompt, observed, pending, card_id


def _prune_registry_entries(chat_id: str, stale_entries: list[tuple[tuple[str, int], int]]) -> None:
    if not stale_entries:
        return
    with _REGISTRY_LOCK:
        bucket = _PENDING_TARGETS_BY_CHAT.get(chat_id)
        if not bucket:
            return
        for key, captured_gen in stale_entries:
            cur = bucket.get(key)
            if cur is not None and cur[2] == captured_gen:
                bucket.pop(key, None)
        if not bucket:
            _PENDING_TARGETS_BY_CHAT.pop(chat_id, None)


def _reconcile_store_for_event(store: Any, event: dict[str, Any]) -> None:
    cid = str(event.get("chatId") or "").strip()
    rid = str(event.get("turnId") or "").strip()
    target_key = _store_target_key(store)
    if not cid or not rid or target_key is None or getattr(store, "_closed", False):
        return
    with _REGISTRY_LOCK:
        entry = (_PENDING_TARGETS_BY_CHAT.get(cid) or {}).get(target_key)
    if entry is None:
        return
    captured_gen = entry[2]
    should_prune = False
    try:
        with store.tx() as conn:
            confirm_pending_for_turn(
                conn,
                chat_id=cid,
                rid=rid, card_id=event.get("cardId", ""),
                tab_instance_id=str(event.get("tabInstanceId") or "").strip(),
                dom_turn_seq=event.get("domTurnSeq"),
                submission_seq=int(event.get("submissionSeq") or 0),
            )
            should_prune = not has_active_pending_bindings(conn, cid)
    except Exception as exc:
        logger.debug("post-commit pending backfill failed for %s: %s", cid, exc)
        return
    if should_prune:
        _prune_registry_entries(cid, [(target_key, captured_gen)])


def _on_state_event(event: dict[str, Any]) -> None:
    if event.get("type") not in ("turn_confirmed", "turn_settled"):
        return
    cid = str(event.get("chatId") or "").strip()
    rid = str(event.get("turnId") or "").strip()
    if not cid or not rid:
        return
    with _REGISTRY_LOCK:
        targets = list((_PENDING_TARGETS_BY_CHAT.get(cid) or {}).items())
    if not targets:
        return

    tab = str(event.get("tabInstanceId") or "").strip()
    dom_seq = event.get("domTurnSeq")
    sub_seq = int(event.get("submissionSeq") or 0)
    stale_entries: list[tuple[tuple[str, int], int]] = []

    for key, (store_ref, db_path, captured_gen) in targets:
        if store_ref is not None:
            store = store_ref()
            if store is None or getattr(store, "_closed", False):
                stale_entries.append((key, captured_gen))
                continue
            if _is_in_tx(store):
                _tls_deferred_events().setdefault(id(store), []).append(dict(event))
                continue
            _reconcile_store_for_event(store, event)
        else:
            if not db_path.is_file():
                stale_entries.append((key, captured_gen))
                continue
            try:
                should_prune = False
                with closing(sqlite3.connect(db_path, timeout=5)) as conn:
                    conn.execute("PRAGMA busy_timeout=5000")
                    conn.execute("BEGIN IMMEDIATE")
                    with conn:
                        confirm_pending_for_turn(
                            conn,
                            chat_id=cid,
                            rid=rid, card_id=event.get("cardId", ""),
                            tab_instance_id=tab,
                            dom_turn_seq=dom_seq,
                            submission_seq=sub_seq,
                        )
                        should_prune = not has_active_pending_bindings(conn, cid)
                if should_prune:
                    stale_entries.append((key, captured_gen))
            except Exception as exc:
                logger.debug("turn_confirmed file backfill failed for %s: %s", cid, exc)

    _prune_registry_entries(cid, stale_entries)


gemini_client_state.subscribe_state_events(_on_state_event)
