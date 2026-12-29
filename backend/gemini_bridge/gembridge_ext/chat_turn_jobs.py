"""Unique (chat_id, rid) body/media sync job queue in chat_transcripts.sqlite3."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import time
from typing import Any
from uuid import uuid4

from .chat_dom_identity import normalize_rid
from .redactor import redact_text

TURN_LEASE_SECONDS = 90.0
DEFAULT_CHAT_RETRY_DELAYS: tuple[float, ...] = (2.0, 5.0, 12.0)


def compute_retry_outcome(
    count: int,
    now: float,
    retry_delays: tuple[float, ...],
    reason: str,
) -> tuple[str, float, str]:
    """Compute (status, next_attempt_at, final_reason) from attempt count and retry delays."""
    if 0 < count <= len(retry_delays):
        return "retrying", now + retry_delays[count - 1], reason
    return "error", 0.0, f"retry_exhausted:{reason}"


def _card_sync_table_exists(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='card_sync' LIMIT 1"
    ).fetchone() is not None

TURN_JOBS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS turn_sync_jobs (
    chat_id TEXT NOT NULL,
    rid TEXT NOT NULL,
    chat_title TEXT NOT NULL DEFAULT '',
    card_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK(status IN
        ('missing','waiting','queued','syncing','retrying','partial','done','error')),
    reason TEXT NOT NULL DEFAULT '',
    attempt_count INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    lease_until REAL NOT NULL DEFAULT 0,
    attempt_id TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL,
    updated_ts REAL NOT NULL,
    manual INTEGER NOT NULL DEFAULT 0,
    pending_attachments TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(chat_id, rid)
);
CREATE INDEX IF NOT EXISTS idx_turn_sync_jobs_due ON turn_sync_jobs(status, next_attempt_at);
CREATE INDEX IF NOT EXISTS idx_turn_sync_jobs_card ON turn_sync_jobs(chat_id, card_id);
"""


def normalize_job_rid(raw: Any, *, chat_id: str = "") -> str:
    """Normalize 16-hex native RIDs to lowercase; preserve non-empty legacy turn IDs."""
    text = str(raw or "").strip()
    if not text:
        return ""
    return normalize_rid(text, chat_id=chat_id) or text


def _clean_card_id(card_id: str) -> str:
    clean = str(card_id or "").strip()
    return "" if clean.startswith("turn:") else clean


def _lookup_job(conn: sqlite3.Connection, chat_id: str, rid: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM turn_sync_jobs WHERE chat_id=? AND rid=?", (chat_id, rid)
    ).fetchone()


def _lookup_job_by_card(conn: sqlite3.Connection, chat_id: str, card_id: str) -> sqlite3.Row | None:
    clean_card = _clean_card_id(card_id)
    if not clean_card:
        return None
    return conn.execute(
        "SELECT * FROM turn_sync_jobs WHERE chat_id=? AND card_id=? ORDER BY revision DESC LIMIT 1",
        (chat_id, clean_card),
    ).fetchone()


def _save_job(
    conn: sqlite3.Connection,
    chat_id: str,
    rid: str,
    status: str,
    now: float,
    *,
    card_id: str = "",
    reason: str = "",
    count: int = 0,
    due: float = 0.0,
    lease: float = 0.0,
    token: str = "",
    manual: bool = False,
    pending_attachments: str = "",
    chat_title: str = "",
    expected: str | None = None,
) -> int:
    from .chat_sync_store import bump_revision

    revision = bump_revision(conn)
    if expected is None:
        conn.execute(
            """
            INSERT INTO turn_sync_jobs (
                chat_id, rid, chat_title, card_id, status, reason, attempt_count,
                next_attempt_at, lease_until, attempt_id, revision, updated_ts,
                manual, pending_attachments
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                chat_id, rid, chat_title, card_id, status, reason, count,
                due, lease, token, revision, now, int(bool(manual)), str(pending_attachments or ""),
            ),
        )
    else:
        changed = conn.execute(
            """
            UPDATE turn_sync_jobs
            SET card_id=?, status=?, reason=?, attempt_count=?, next_attempt_at=?,
                lease_until=?, attempt_id=?, revision=?, updated_ts=?, manual=?,
                pending_attachments=?, chat_title=CASE WHEN ?!='' THEN ? ELSE chat_title END
            WHERE chat_id=? AND rid=? AND attempt_id=?
            """,
            (
                card_id, status, reason, count, due, lease, token, revision, now,
                int(bool(manual)), str(pending_attachments or ""), chat_title, chat_title,
                chat_id, rid, expected,
            ),
        )
        if not changed.rowcount:
            raise RuntimeError("lost_turn_sync_attempt")
    return revision


def _recorded_turn(conn: sqlite3.Connection, chat_id: str, rid: str, card_id: str) -> bool:
    norm_rid = normalize_rid(rid, chat_id=chat_id)
    if norm_rid:
        return conn.execute(
            "SELECT 1 FROM chat_turns WHERE chat_id=? AND rid=? LIMIT 1", (chat_id, norm_rid)
        ).fetchone() is not None
    clean_card = _clean_card_id(card_id)
    if clean_card:
        return conn.execute(
            "SELECT 1 FROM chat_turns WHERE chat_id=? AND task_group_id=? AND turn_id=? LIMIT 1",
            (chat_id, clean_card, rid),
        ).fetchone() is not None
    return conn.execute(
        "SELECT 1 FROM chat_turns WHERE chat_id=? AND turn_id=? LIMIT 1", (chat_id, rid)
    ).fetchone() is not None


def has_later_card(conn: sqlite3.Connection, cid: str, card_id: str) -> bool:
    if not card_id.startswith("ops_") or not card_id[4:].isdecimal():
        return False
    return bool(conn.execute(
        """
        SELECT 1 FROM chat_turns WHERE chat_id=? AND task_group_id GLOB 'ops_[0-9]*'
        AND CAST(substr(task_group_id,5) AS INTEGER) >= ? LIMIT 1
        """,
        (cid, int(card_id[4:])),
    ).fetchone())


def _collect_late_bind_barriers(
    conn: sqlite3.Connection, directory: Path, chat_id: str, exclude_rid: str,
) -> tuple[set[str], bool]:
    from . import host_chat_grouping

    barriers: set[str] = set()
    for row in conn.execute(
        "SELECT rid FROM turn_sync_jobs WHERE chat_id=? AND card_id!='' "
        "AND card_id NOT LIKE 'turn:%' AND rid!=?",
        (chat_id, exclude_rid),
    ).fetchall():
        norm = normalize_job_rid(row["rid"], chat_id=chat_id)
        if norm and norm != exclude_rid:
            barriers.add(norm)
    if _card_sync_table_exists(conn):
        for row in conn.execute(
            "SELECT target_turn_id FROM card_sync WHERE chat_id=? AND card_id LIKE 'ops_%' "
            "AND target_turn_id!=''",
            (chat_id,),
        ).fetchall():
            norm = normalize_job_rid(row["target_turn_id"], chat_id=chat_id)
            if norm and norm != exclude_rid:
                barriers.add(norm)
    rid_to_card, active_rids, has_pending = host_chat_grouping._read_control_ownership(directory, chat_id)
    for raw_rid in (*rid_to_card.keys(), *active_rids):
        norm = normalize_job_rid(raw_rid, chat_id=chat_id)
        if norm and norm != exclude_rid:
            barriers.add(norm)
    return barriers, bool(has_pending)


def _attach_tool_card_if_needed(
    conn: sqlite3.Connection, directory: Path, chat_id: str, rid: str, card_id: str,
    *, defer_preceding: bool = False,
) -> bool:
    from .chat_turn_store import attach_card_to_recorded_rid

    clean_card = _clean_card_id(card_id)
    if not clean_card:
        return True
    norm_rid = normalize_rid(rid, chat_id=chat_id)
    if not norm_rid:
        return True
    barriers, has_pending = _collect_late_bind_barriers(conn, directory, chat_id, norm_rid)
    return attach_card_to_recorded_rid(
        conn, chat_id, norm_rid, clean_card,
        barrier_rids=barriers, defer_preceding=bool(has_pending or defer_preceding),
    )


def _job_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    rid = str(row["rid"] or "")
    card_id = str(row["card_id"] or "") or (f"turn:{rid}" if rid else "")
    return {
        "chat_id": str(row["chat_id"]),
        "rid": rid,
        "chat_title": str(row["chat_title"] or ""),
        "card_id": card_id,
        "target_turn_id": rid,
        "status": str(row["status"]),
        "reason": str(row["reason"] or ""),
        "attempt_count": int(row["attempt_count"] or 0),
        "next_attempt_at": float(row["next_attempt_at"] or 0),
        "lease_until": float(row["lease_until"] or 0),
        "attempt_id": str(row["attempt_id"] or ""),
        "revision": int(row["revision"] or 0),
        "updated_ts": float(row["updated_ts"] or 0),
        "manual": int(row["manual"] or 0),
        "has_more_history": 0,
        "load_older": 0,
        "pending_attachments": str(row["pending_attachments"] or ""),
        "_source": "turn_job",
    }


def _record_card_attach_conflict(
    conn: sqlite3.Connection,
    chat_id: str,
    card_id: str,
    rid: str,
    chat_title: str,
    now: float,
    manual: bool,
) -> None:
    from .chat_sync_store import bump_revision

    existing = conn.execute(
        "SELECT status, target_turn_id FROM card_sync WHERE chat_id=? AND card_id=? LIMIT 1",
        (chat_id, card_id),
    ).fetchone()
    if existing is None:
        rev = bump_revision(conn)
        conn.execute(
            """
            INSERT INTO card_sync (
                chat_id, chat_title, card_id, target_turn_id, status, reason,
                attempt_count, next_attempt_at, lease_until, attempt_id,
                revision, updated_ts, manual, has_more_history, load_older, pending_attachments
            ) VALUES (?, ?, ?, ?, 'error', 'card_attach_conflict', 0, 0, 0, '', ?, ?, ?, 0, 0, '')
            """,
            (chat_id, chat_title, card_id, rid, rev, now, int(bool(manual))),
        )
        return
    if str(existing["status"] or "") == "syncing":
        return
    raw_target = str(existing["target_turn_id"] or "")
    existing_target = normalize_job_rid(raw_target, chat_id=chat_id)
    if existing_target and existing_target != rid:
        return
    rev = bump_revision(conn)
    conn.execute(
        "UPDATE card_sync SET status='error', reason='card_attach_conflict', "
        "target_turn_id=CASE WHEN target_turn_id='' THEN ? ELSE target_turn_id END, "
        "revision=?, updated_ts=? "
        "WHERE chat_id=? AND card_id=? AND status!='syncing' AND (target_turn_id='' OR target_turn_id=?)",
        (rid, rev, now, chat_id, card_id, raw_target),
    )


def _clear_stale_card_attach_conflict(
    conn: sqlite3.Connection, chat_id: str, card_id: str, new_rid: str, now: float,
    *, min_updated_ts: float | None = None,
) -> None:
    from .chat_sync_store import bump_revision

    clean_card = _clean_card_id(card_id)
    norm_new = normalize_job_rid(new_rid, chat_id=chat_id)
    if not chat_id or not clean_card or not norm_new:
        return
    if not _card_sync_table_exists(conn):
        return
    row = conn.execute(
        "SELECT status, reason, target_turn_id, updated_ts FROM card_sync WHERE chat_id=? AND card_id=? LIMIT 1",
        (chat_id, clean_card),
    ).fetchone()
    if row is None or str(row["status"] or "") != "error" or str(row["reason"] or "") != "card_attach_conflict":
        return
    if min_updated_ts is not None and float(min_updated_ts) < float(row["updated_ts"] or 0.0):
        return
    old_target = normalize_job_rid(row["target_turn_id"], chat_id=chat_id)
    if old_target and old_target == norm_new:
        return
    rev = bump_revision(conn)
    conn.execute(
        "UPDATE card_sync SET status='done', reason='', target_turn_id=?, revision=?, updated_ts=? "
        "WHERE chat_id=? AND card_id=? AND status='error' AND reason='card_attach_conflict'",
        (norm_new, rev, now, chat_id, clean_card),
    )


def queue_turn_job(
    directory: Path,
    chat_id: str,
    rid: str,
    *,
    card_id: str = "",
    manual: bool = False,
    delay: float = 0.0,
    settled: bool = False,
    chat_title: str = "",
) -> None:
    """Enqueue or bind a unique (chat_id, rid) body/media sync job without duplicating pure-chat & tool tracks."""
    from .chat_sync_store import _write, bump_revision

    clean_cid = str(chat_id or "").strip()
    clean_rid = normalize_job_rid(rid, chat_id=clean_cid)
    if not clean_cid or not clean_rid:
        return
    clean_card = _clean_card_id(card_id)
    now = time.time()
    title = redact_text(chat_title, state_dir=directory) if chat_title else ""

    with _write(directory) as conn:
        row = _lookup_job(conn, clean_cid, clean_rid)
        if row is not None:
            prev_card = str(row["card_id"] or "")
            merged_card = clean_card or prev_card
            card_changed = bool(clean_card and clean_card != prev_card)
            requeue_missing = False
            if card_changed and row["status"] in ("done", "partial"):
                if _attach_tool_card_if_needed(conn, directory, clean_cid, clean_rid, merged_card):
                    conn.execute(
                        "UPDATE turn_sync_jobs SET card_id=? WHERE chat_id=? AND rid=?",
                        (merged_card, clean_cid, clean_rid),
                    )
                    _clear_stale_card_attach_conflict(conn, clean_cid, merged_card, clean_rid, now)
                elif not _recorded_turn(conn, clean_cid, clean_rid, merged_card):
                    conn.execute(
                        "UPDATE turn_sync_jobs SET card_id=? WHERE chat_id=? AND rid=?",
                        (merged_card, clean_cid, clean_rid),
                    )
                    requeue_missing = True
                else:
                    if not prev_card:
                        _save_job(
                            conn, clean_cid, clean_rid, "error", now,
                            card_id=merged_card, reason="card_attach_conflict",
                            count=int(row["attempt_count"] or 0),
                            manual=bool(manual or row["manual"]),
                            pending_attachments=str(row["pending_attachments"] or ""),
                            chat_title=title,
                            expected=str(row["attempt_id"] or ""),
                        )
                    else:
                        _record_card_attach_conflict(conn, clean_cid, clean_card, clean_rid, title, now, manual)
                    return
            elif card_changed:
                conn.execute(
                    "UPDATE turn_sync_jobs SET card_id=? WHERE chat_id=? AND rid=?",
                    (merged_card, clean_cid, clean_rid),
                )
            if row["status"] == "syncing":
                if card_changed:
                    bump_revision(conn)
                return
            if not manual and not requeue_missing and row["status"] in ("done", "error", "partial"):
                if merged_card and row["status"] in ("done", "partial"):
                    if card_changed:
                        _clear_stale_card_attach_conflict(conn, clean_cid, merged_card, clean_rid, now)
                    elif conn.execute(
                        "SELECT 1 FROM chat_turns WHERE chat_id=? AND rid=? AND task_group_id=? LIMIT 1",
                        (clean_cid, clean_rid, merged_card),
                    ).fetchone() is not None:
                        _clear_stale_card_attach_conflict(
                            conn, clean_cid, merged_card, clean_rid, now,
                            min_updated_ts=float(row["updated_ts"] or 0.0),
                        )
                if card_changed:
                    bump_revision(conn)
                return
            if not (manual or settled) and row["status"] in ("retrying", "waiting"):
                if card_changed:
                    bump_revision(conn)
                return
            if row["status"] == "queued":
                delay = min(delay, float(row["next_attempt_at"]) - now)
            pending_att = str(row["pending_attachments"] or "") or (
                str(row["reason"] or "") if row["status"] == "partial" else ""
            )
            _save_job(
                conn, clean_cid, clean_rid, "queued", now,
                card_id=merged_card,
                due=now + delay,
                reason=str(row["reason"] or "") if row["status"] in ("partial", "queued") else "",
                manual=bool(manual or row["manual"]),
                pending_attachments=pending_att,
                count=0 if (manual or requeue_missing) else int(row["attempt_count"] or 0),
                chat_title=title,
                expected=str(row["attempt_id"] or ""),
            )
            return

        inherited_att = ""
        if clean_card:
            crow = conn.execute(
                "SELECT status, reason, pending_attachments FROM card_sync WHERE chat_id=? AND card_id=?",
                (clean_cid, clean_card),
            ).fetchone()
            if crow is not None:
                inherited_att = str(crow["pending_attachments"] or "") or (
                    str(crow["reason"] or "") if crow["status"] == "partial" else ""
                )
        _save_job(
            conn, clean_cid, clean_rid, "queued", now,
            card_id=clean_card, due=now + delay, manual=bool(manual),
            pending_attachments=inherited_att, chat_title=title,
        )


def mark_turn_partial(
    state_dir: Path, chat_id: str, rid: str, reason: str, *, card_id: str = "",
) -> bool:
    """Mark a (chat_id, rid) turn job as partial with merged attachment tags."""
    from .chat_sync_store import _merge_media_tags, _write

    clean_cid = str(chat_id or "").strip()
    clean_rid = normalize_job_rid(rid, chat_id=clean_cid)
    clean_card = _clean_card_id(card_id)
    with _write(state_dir) as conn:
        row = _lookup_job(conn, clean_cid, clean_rid) if clean_rid else None
        if row is None and clean_card:
            row = _lookup_job_by_card(conn, clean_cid, clean_card)
            if row is not None:
                clean_rid = str(row["rid"])
        if not clean_rid:
            return False
        prev_raw = (str(row["pending_attachments"] or "") or (
            str(row["reason"] or "") if row and row["status"] == "partial" else ""
        )) if row is not None else ""
        raw_pending = ",".join(_merge_media_tags(prev_raw, str(reason or "")))
        if row is not None and row["status"] == "syncing":
            if raw_pending != str(row["pending_attachments"] or ""):
                conn.execute(
                    "UPDATE turn_sync_jobs SET pending_attachments=?, updated_ts=? WHERE chat_id=? AND rid=?",
                    (raw_pending, time.time(), clean_cid, clean_rid),
                )
            return True
        _save_job(
            conn, clean_cid, clean_rid, "partial", time.time(),
            card_id=clean_card or (str(row["card_id"] or "") if row is not None else ""),
            reason=redact_text(raw_pending, state_dir=state_dir)[:160],
            count=int(row["attempt_count"] or 0) if row is not None else 0,
            pending_attachments=raw_pending,
            expected=str(row["attempt_id"] or "") if row is not None else None,
        )
        return True


def read_turn_jobs(state_dir: Path, chat_id: str) -> list[dict[str, Any]]:
    from .chat_turn_store import _db_path, _reader, _table_exists

    db = _db_path(state_dir)
    if not db.is_file():
        return []
    with closing(_reader(db)) as conn:
        if not _table_exists(conn, "turn_sync_jobs"):
            return []
        rows = conn.execute(
            "SELECT * FROM turn_sync_jobs WHERE chat_id=? ORDER BY revision ASC",
            (str(chat_id or "").strip(),),
        ).fetchall()
        return [_job_row_to_dict(r) for r in rows]


def get_turn_job(state_dir: Path, chat_id: str, rid: str) -> dict[str, Any] | None:
    from .chat_turn_store import _db_path, _reader, _table_exists

    clean_cid = str(chat_id or "").strip()
    clean_rid = normalize_job_rid(rid, chat_id=clean_cid)
    db = _db_path(state_dir)
    if not clean_cid or not clean_rid or not db.is_file():
        return None
    with closing(_reader(db)) as conn:
        if not _table_exists(conn, "turn_sync_jobs"):
            return None
        row = _lookup_job(conn, clean_cid, clean_rid)
        return _job_row_to_dict(row) if row is not None else None


def claim_turn_job_row(
    conn: sqlite3.Connection,
    directory: Path,
    row: sqlite3.Row,
    now: float,
    wait_reason,
    *,
    fallback: float = 30.0,
    has_later: bool | None = None,
) -> dict[str, Any] | None:
    """Attempt to lease one due turn_sync_jobs row inside an active BEGIN IMMEDIATE transaction."""
    from .chat_sync_store import _call_wait_reason

    cid = str(row["chat_id"])
    rid = str(row["rid"])
    card_id = str(row["card_id"] or "")
    row_dict = _job_row_to_dict(row)
    reason = "" if row["manual"] else _call_wait_reason(wait_reason, row_dict, directory, now)
    count = int(row["attempt_count"] or 0)
    if row["status"] == "syncing":
        count = max(0, count - 1)
    pending_att = str(row["pending_attachments"] or "")
    token = "" if reason else uuid4().hex
    _save_job(
        conn, cid, rid, "waiting" if reason else "syncing", now,
        card_id=card_id,
        count=count if reason else count + 1,
        reason=reason or (str(row["reason"] or "") if row["manual"] and row["status"] != "retrying" else ""),
        due=now + fallback if reason else 0.0,
        lease=0.0 if reason else now + TURN_LEASE_SECONDS,
        token=token,
        manual=bool(row["manual"]),
        pending_attachments=pending_att,
        expected=str(row["attempt_id"] or ""),
    )
    if reason:
        return None
    leased = _lookup_job(conn, cid, rid)
    if leased is None:
        return None
    latest_card_id = str(leased["card_id"] or "")
    job = _job_row_to_dict(leased)
    can_skip = (
        not job["manual"] and row["status"] != "partial" and not pending_att
        and row["reason"] in ("", "target_turn_missing", "generating", "awaiting_consent", "tool_running")
    )
    if can_skip and _recorded_turn(conn, cid, rid, latest_card_id):
        if _attach_tool_card_if_needed(conn, directory, cid, rid, latest_card_id):
            _save_job(
                conn, cid, rid, "done", now,
                card_id=latest_card_id, count=count, token=job["attempt_id"],
                pending_attachments="", expected=job["attempt_id"],
            )
            _clear_stale_card_attach_conflict(conn, cid, latest_card_id, rid, now)
            return None
    later = has_later_card(conn, cid, latest_card_id) if has_later is None else bool(has_later)
    job["targeted"] = bool(row["manual"] or row["status"] == "retrying" or later)
    return job


def finish_turn_job(
    directory: Path,
    job: dict[str, Any],
    *,
    reason: str = "",
    per_rid_error: str = "",
    missing: str | None = None,
    has_more_history: bool | None = None,
    defer_preceding: bool = False,
    retry_delays: tuple[float, ...] = DEFAULT_CHAT_RETRY_DELAYS,
    now: float | None = None,
) -> bool:
    """Finalize a leased (chat_id, rid) attempt guarded by attempt_id."""
    from .chat_sync_store import _merge_media_tags, _upsert_card_has_more_in_tx, _write

    stamp = time.time() if now is None else float(now)
    cid = str(job.get("chat_id") or "")
    rid = str(job.get("rid") or job.get("target_turn_id") or "")
    with _write(directory) as conn:
        row = _lookup_job(conn, cid, rid)
        if not row or row["status"] != "syncing" or row["attempt_id"] != job.get("attempt_id"):
            return False
        count = int(row["attempt_count"] or 0)
        latest_card_id = str(row["card_id"] or "")
        due = 0.0
        prev_pending = str(row["pending_attachments"] or "")
        next_pending = prev_pending
        is_recorded = _recorded_turn(conn, cid, rid, latest_card_id)
        eff_reason = reason
        if not eff_reason and per_rid_error and (row["manual"] or prev_pending or not is_recorded):
            eff_reason = per_rid_error
        if not eff_reason and is_recorded and _attach_tool_card_if_needed(
            conn, directory, cid, rid, latest_card_id, defer_preceding=defer_preceding,
        ):
            if missing is None:
                next_pending = prev_pending or (str(row["reason"] or "") if row["status"] == "partial" else "")
                final_reason = redact_text(next_pending, state_dir=directory)[:160] if next_pending else str(row["reason"] or "")
            else:
                next_pending = ",".join(_merge_media_tags(str(missing)))
                final_reason = redact_text(next_pending, state_dir=directory)[:160] if next_pending else ""
            status = "partial" if (next_pending or final_reason) else "done"
            if latest_card_id:
                _clear_stale_card_attach_conflict(conn, cid, latest_card_id, rid, stamp)
            if has_more_history is not None and latest_card_id:
                _upsert_card_has_more_in_tx(conn, cid, latest_card_id, bool(has_more_history), stamp, target=rid)
        else:
            fallback_why = "card_attach_conflict" if (not eff_reason and is_recorded) else "target_turn_missing"
            final_reason = redact_text(eff_reason or fallback_why, state_dir=directory)[:160]
            status, due, final_reason = compute_retry_outcome(count, stamp, retry_delays, final_reason)
        _save_job(
            conn, cid, rid, status, stamp,
            card_id=latest_card_id, reason=final_reason, count=count, due=due,
            manual=bool(row["manual"]), pending_attachments=next_pending,
            token=str(row["attempt_id"]), expected=str(job["attempt_id"]),
        )
        return True
