"""Wake a directory worker for durable native (chat_id, rid) & card jobs and share CDP work per chat."""
from __future__ import annotations

import asyncio
from contextlib import closing
import logging
from pathlib import Path
import sqlite3
import threading
import time

from . import chat_sync_store as store, gemini_client_state, turn_binding
from .chat_dom_identity import normalize_rid

logger = logging.getLogger(__name__)
_LOCK = threading.Lock()
_WORKERS: dict[Path, threading.Event] = {}


def _target(base: Path, cid: str, card: str, turn: str) -> tuple[str, str]:
    """Resolve (card_id, rid) via persisted turn_cards first, then activity fallback."""
    ctrl = base / "control.sqlite3"
    norm_turn = normalize_rid(turn, chat_id=cid) or turn
    if not card and not norm_turn:
        return "", ""
    if cid and ctrl.is_file() and (not card or card.startswith("ops_")):
        with closing(sqlite3.connect(f"{ctrl.as_uri()}?mode=ro", uri=True, timeout=1.0)) as conn:
            mappings = turn_binding.get_chat_card_mappings(conn, cid)
            if norm_turn and norm_turn in mappings:
                mapped_card = mappings[norm_turn]["card_id"]
                if not card or card == mapped_card:
                    return mapped_card, norm_turn
            if card:
                for rid, info in mappings.items():
                    if info.get("card_id") == card and (not norm_turn or norm_turn == rid):
                        return card, rid
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='activity'").fetchone():
                hide_sql, hide_params = store.hidden_ops_actions_sql(conn)
                row = conn.execute(f"""
                    SELECT 'ops_' || MIN(seq) AS card, turn_id FROM activity
                    WHERE chat_id=? AND turn_id!='' AND (?='' OR turn_id=?){hide_sql}
                    GROUP BY turn_id HAVING (?='' OR 'ops_' || MIN(seq)=?)
                    ORDER BY MIN(seq) DESC LIMIT 1
                """, (cid, norm_turn, norm_turn, *hide_params, card, card)).fetchone()  # noqa: S608
                if row:
                    return str(row[0]), str(row[1])
    if not card and norm_turn:
        card = f"turn:{norm_turn}"
    return card, norm_turn


def _switched_to_later_turn(base: Path | None, cid: str, target_tid: str, snap_tid: str) -> bool:
    if not snap_tid or not target_tid or snap_tid == target_tid:
        return False
    ctrl = base / "control.sqlite3" if base is not None else None
    if not cid or ctrl is None or not ctrl.is_file():
        return True
    try:
        with closing(sqlite3.connect(f"{ctrl.as_uri()}?mode=ro", uri=True, timeout=0.5)) as conn:
            mappings = turn_binding.get_chat_card_mappings(conn, cid)
            snap_seq = mappings[snap_tid]["first_visible_seq"] if snap_tid in mappings else None
            target_seq = mappings[target_tid]["first_visible_seq"] if target_tid in mappings else None
            if (snap_seq is None or target_seq is None) and conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='activity'"
            ).fetchone():
                hide_sql, hide_params = store.hidden_ops_actions_sql(conn)
                if snap_seq is None:
                    r = conn.execute(
                        f"SELECT MAX(seq) FROM activity WHERE chat_id=? AND turn_id=?{hide_sql}",  # noqa: S608
                        (cid, snap_tid, *hide_params),
                    ).fetchone()
                    snap_seq = r[0] if r else None
                if target_seq is None:
                    r = conn.execute(
                        f"SELECT MIN(seq) FROM activity WHERE chat_id=? AND turn_id=?{hide_sql}",  # noqa: S608
                        (cid, target_tid, *hide_params),
                    ).fetchone()
                    target_seq = r[0] if r else None
    except sqlite3.Error:
        return False
    if snap_seq is not None and target_seq is not None:
        return int(snap_seq) > int(target_seq)
    return snap_seq is None


_SNAPSHOT_FRESHNESS_SEC = 20.0


def _has_active_tool_call(base: Path | None, cid: str, target_tid: str = "") -> bool:
    ctrl = base / "control.sqlite3" if base is not None else None
    if not cid or ctrl is None or not ctrl.is_file():
        return False
    try:
        with closing(sqlite3.connect(f"{ctrl.as_uri()}?mode=ro", uri=True, timeout=0.5)) as conn:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(active_tool_calls)")}
            if not cols:
                return False
            chat_clauses: list[str] = []
            chat_params: list[str] = []
            if "observed_chat_id" in cols:
                chat_clauses.append("observed_chat_id = ?")
                chat_params.append(cid)
            if "chat_path" in cols:
                chat_clauses.append("chat_path LIKE ?")
                chat_params.append(f"%/{cid}")
            if target_tid and "turn_id" in cols:
                clauses = ["turn_id = ?"]
                params = [target_tid]
                if chat_clauses:
                    clauses.append(f"(COALESCE(turn_id, '') = '' AND ({' OR '.join(chat_clauses)}))")
                    params.extend(chat_params)
            else:
                clauses = list(chat_clauses)
                params = list(chat_params)
                if "turn_id" in cols:
                    clauses.append(
                        "(turn_id IS NOT NULL AND turn_id != '' AND turn_id IN "
                        "(SELECT DISTINCT turn_id FROM activity WHERE chat_id = ? AND turn_id != ''))"
                    )
                    params.append(cid)
            if not clauses:
                return False
            row = conn.execute(
                f"SELECT 1 FROM active_tool_calls WHERE {' OR '.join(clauses)} LIMIT 1",  # noqa: S608
                params,
            ).fetchone()
            return row is not None
    except sqlite3.Error:
        return False


def _wait_reason(row, base: Path | None = None, now: float | None = None):
    cid = str(row["chat_id"] or "").strip()
    target_tid = str(row["target_turn_id"] or "").strip()
    snap = gemini_client_state.get_chat_snapshot(cid, max_age=_SNAPSHOT_FRESHNESS_SEC, now=now)
    if snap and (snap.get("awaitingConsent") or snap.get("isGenerating")):
        snap_tid = str(snap.get("turnId") or "").strip()
        if not _switched_to_later_turn(base, cid, target_tid, snap_tid):
            return "awaiting_consent" if snap.get("awaitingConsent") else "generating"
    if _has_active_tool_call(base, cid, target_tid):
        return "tool_running"
    return ""


_COLLECT_TIMEOUT_SEC = 80.0
_COLLECT_LOAD_OLDER_TIMEOUT_SEC = 255.0


def _collect(base, batch):
    from . import host_chat_sync

    first = batch[0]
    hook = host_chat_sync._HOST_CHAT_SYNC_HOOK
    if hook is not None:
        return hook(base, first["card_id"])
    cid = first["chat_id"]
    snap = gemini_client_state.get_chat_snapshot(cid) or {}
    load_older = any(job.get("load_older") for job in batch)
    timeout_sec = _COLLECT_LOAD_OLDER_TIMEOUT_SEC if load_older else _COLLECT_TIMEOUT_SEC

    async def _run_sync():
        return await asyncio.wait_for(
            host_chat_sync.sync_host_chat_once(
                base, chat_id=cid, chat_title=first["chat_title"] or snap.get("chatTitle", ""),
                targeted=any(job["manual"] or job.get("targeted") for job in batch),
                load_older=load_older, jobs=batch,
            ),
            timeout=timeout_sec,
        )

    return asyncio.run(_run_sync())


def run_due_once(state_dir: Path, *, now=None) -> int:
    """Claim one batch. No SQLite transaction spans browser or hook calls."""
    base = Path(state_dir).resolve()
    batch = store.claim_batch(base, time.time() if now is None else now, _wait_reason)
    if not batch:
        return 0
    reason = ""
    attachments: dict[str, str] = {}
    has_more: dict[str, bool] = {}
    per_rid_errors: dict[str, str] = {}
    order_verified = True
    try:
        result = _collect(base, batch)
        if isinstance(result, dict):
            attachments = result.get("attachments", {})
            has_more = result.get("has_more_history", {})
            order_verified = bool(result.get("order_verified", True))
            raw_per_rid = result.get("per_rid_errors")
            if isinstance(raw_per_rid, dict):
                batch_cid = str(batch[0]["chat_id"] or "")
                per_rid_errors = {
                    (normalize_rid(k, chat_id=batch_cid) or str(k).strip()): str(v or "").strip()
                    for k, v in raw_per_rid.items()
                    if str(k or "").strip() and str(v or "").strip()
                }
            if result.get("ok") is False:
                reason = str(result.get("reason") or "collection_failed")
    except Exception as exc:
        reason = type(exc).__name__
    for job in batch:
        card_key = job["card_id"]
        rid_key = job.get("rid") or job.get("target_turn_id") or ""
        norm_rid = normalize_rid(rid_key, chat_id=job["chat_id"]) or rid_key
        missing = attachments.get(card_key) if card_key in attachments else attachments.get(norm_rid)
        store.finish_attempt(
            base, job, reason=reason, now=now,
            missing=missing,
            has_more_history=has_more.get(card_key),
            per_rid_error=per_rid_errors.get(norm_rid, ""),
            defer_preceding=not order_verified,
        )
    return len(batch)


def _worker(base: Path, wake: threading.Event) -> None:
    from .host_chat_sync import _is_host_chat_sync_enabled

    try:
        wake.wait(0.05)
        while True:
            wake.clear()
            try:
                due = store.next_due(base)
                if due is None or not _is_host_chat_sync_enabled(base)[0]:
                    with _LOCK:
                        if wake.is_set():
                            continue
                        _WORKERS.pop(base, None)
                    return
                delay = due - time.time()
                if delay > 0:
                    wake.wait(delay)
                else:
                    run_due_once(base)
            except sqlite3.Error as exc:
                logger.debug("chat queue unavailable: %s", type(exc).__name__)
                wake.wait(2.0)
    finally:
        with _LOCK:
            if _WORKERS.get(base) is wake:
                del _WORKERS[base]


def _wake(base: Path) -> bool:
    with _LOCK:
        if base in _WORKERS:
            _WORKERS[base].set()
            return False
        wake = _WORKERS[base] = threading.Event()
        try:
            threading.Thread(target=_worker, args=(base, wake), name="host-chat-sync", daemon=True).start()
        except Exception:
            del _WORKERS[base]
            raise
        return True


def resume_pending(state_dir: Path) -> None:
    """Recover a previous process's queue, including leases that expire later."""
    base = Path(state_dir).resolve()
    with _LOCK:
        if base in _WORKERS:
            return
    if store.next_due(base) is not None:
        from .host_chat_sync import _is_host_chat_sync_enabled

        if _is_host_chat_sync_enabled(base)[0]:
            _wake(base)


def enqueue_card_sync(
    state_dir: Path, *, chat_id: str, card_id: str = "", target_turn_id: str = "",
    manual: bool = False, load_older: bool = False, delay_sec: float = 0.0,
    settled: bool = False, chat_title: str = "",
) -> bool:
    """Persist before signaling. The return value reports a newly started worker."""
    from .host_chat_sync import _is_host_chat_sync_enabled

    base = Path(state_dir).resolve()
    if not _is_host_chat_sync_enabled(base)[0]:
        return False
    cid = chat_id.strip()
    if not card_id and not target_turn_id:
        snap = gemini_client_state.get_chat_snapshot(cid) or {}
        if snap.get("identityStatus") == "confirmed":
            target_turn_id = str(snap.get("turnId") or "")
    if not card_id.strip() and not target_turn_id.strip():
        return False
    card, turn = _target(base, cid, card_id.strip(), target_turn_id.strip())
    if not card and not turn:
        return False
    store.queue_card(base, cid, card, turn, manual=manual, load_older=load_older, settled=settled,
                     chat_title=chat_title, delay=max(0.0, min(30.0, float(delay_sec))))
    return _wake(base)
