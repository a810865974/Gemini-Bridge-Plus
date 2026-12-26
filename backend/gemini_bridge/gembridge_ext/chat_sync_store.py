"""Durable per-card work and transcript revisions in the same SQLite database."""
from __future__ import annotations

from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from .redactor import redact_text

LEASE_SECONDS = 90.0
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS chat_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT OR IGNORE INTO chat_meta VALUES ('chat_revision', '0');
CREATE TABLE IF NOT EXISTS card_sync (
    chat_id TEXT NOT NULL,
    chat_title TEXT NOT NULL DEFAULT '',
    card_id TEXT NOT NULL,
    target_turn_id TEXT NOT NULL DEFAULT '',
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
    PRIMARY KEY(chat_id, card_id)
);
CREATE INDEX IF NOT EXISTS idx_card_sync_due ON card_sync(status, next_attempt_at);
"""


def bump_revision(conn: sqlite3.Connection) -> int:
    conn.execute("UPDATE chat_meta SET value=value+1 WHERE key='chat_revision'")
    return int(conn.execute("SELECT value FROM chat_meta WHERE key='chat_revision'").fetchone()[0])


@contextmanager
def _write(directory):
    from .chat_transcripts import _connect, _db_path, _get_lock

    db = _db_path(directory)
    with _get_lock(db), closing(_connect(db)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        yield conn


def _read(directory, sql, params=()):
    from .chat_transcripts import _db_path, _reader

    db = _db_path(directory)
    if not db.is_file():
        return []
    with closing(_reader(db)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='card_sync'").fetchone():
            return []
        return [dict(row) for row in conn.execute(sql, params)]


def saved_media(directory, chat_id, keys):
    from .chat_transcripts import _parse_media_json

    if not keys:
        return {}
    placeholders = ",".join("?" for _ in keys)
    rows = _read(directory, f"""
        SELECT turn_hash,media_json FROM chat_turns WHERE chat_id=? AND turn_hash IN ({placeholders})
    """, (chat_id, *keys))
    return {r["turn_hash"]: _parse_media_json(r["media_json"]) for r in rows}


def get_chat_revision(state_dir: Path) -> int:
    rows = _read(state_dir, "SELECT value FROM chat_meta WHERE key='chat_revision'")
    return int(rows[0]["value"]) if rows else 0


def list_card_sync_states(state_dir: Path, chat_id: str, card_ids=None) -> list[dict]:
    sql = "SELECT * FROM card_sync WHERE chat_id=?"
    ids = tuple(card_ids or ())
    if card_ids is not None:
        if not ids:
            return []
        sql += " AND card_id IN (" + ",".join("?" for _ in ids) + ")"
    return _read(state_dir, sql, (chat_id, *ids))


def get_card_sync_state(state_dir: Path, chat_id: str, card_id: str) -> dict:
    rows = list_card_sync_states(state_dir, chat_id, [card_id])
    return rows[0] if rows else {
        "chat_id": chat_id, "card_id": card_id, "status": "missing", "reason": "",
        "target_turn_id": "", "attempt_id": "", "attempt_count": 0, "next_attempt_at": 0,
        "lease_until": 0, "revision": 0, "updated_ts": 0, "manual": 0,
    }


def _lookup(conn, chat_id, card_id):
    return conn.execute("SELECT * FROM card_sync WHERE chat_id=? AND card_id=?", (chat_id, card_id)).fetchone()


def _save(conn, chat_id, card_id, status, now, *, target="", reason="", count=0, due=0,
          lease=0, token="", manual=False, expected=None):
    # BEGIN IMMEDIATE serializes the revision increment with the guarded write.
    revision = bump_revision(conn)
    values = (target, status, reason, count, due, lease, token, revision, now, manual, chat_id, card_id)
    if expected is None:
        conn.execute("""
            INSERT INTO card_sync(target_turn_id,status,reason,attempt_count,next_attempt_at,lease_until,
                                  attempt_id,revision,updated_ts,manual,chat_id,card_id)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        """, values)
    else:
        changed = conn.execute("""
            UPDATE card_sync SET target_turn_id=?,status=?,reason=?,attempt_count=?,next_attempt_at=?,
                lease_until=?,attempt_id=?,revision=?,updated_ts=?,manual=?
            WHERE chat_id=? AND card_id=? AND attempt_id=?
        """, (*values, expected))
        if not changed.rowcount:
            raise RuntimeError("lost_card_sync_attempt")


def queue_card(directory, chat_id, card_id, target, *, manual=False, delay=0.0, settled=False, chat_title=""):
    now = time.time()
    title = redact_text(chat_title, state_dir=directory) if chat_title else ""
    with _write(directory) as conn:
        if settled and target and card_id == f"turn:{target}":
            waiting = conn.execute("""
                SELECT card_id FROM card_sync WHERE chat_id=? AND target_turn_id=?
                AND status IN ('waiting','retrying','queued') ORDER BY revision DESC LIMIT 1
            """, (chat_id, target)).fetchone()
            if waiting:
                card_id = waiting["card_id"]
        row = _lookup(conn, chat_id, card_id)
        if row:
            if row["status"] == "syncing":
                return
            if not manual and row["status"] in ("done", "error", "partial"):
                return
            if not (manual or settled) and row["status"] in ("retrying", "waiting"):
                return
            target = target or row["target_turn_id"]
            if row["status"] == "queued":
                delay = min(delay, row["next_attempt_at"] - now)
        _save(conn, chat_id, card_id, "queued", now, target=target, due=now + delay,
              reason=row["reason"] if row and row["status"] in ("partial", "queued") else "",
              manual=manual or bool(row and row["manual"]),
              count=row["attempt_count"] if row and not manual else 0,
              expected=row["attempt_id"] if row else None)
        if title:
            conn.execute("UPDATE card_sync SET chat_title=? WHERE chat_id=? AND card_id=?", (title, chat_id, card_id))


def mark_card_partial(state_dir: Path, chat_id: str, card_id: str, reason: str):
    """Record missing attachments found while collecting another card."""
    with _write(state_dir) as conn:
        row = _lookup(conn, chat_id, card_id)
        if row and row["status"] == "syncing":
            return
        _save(conn, chat_id, card_id, "partial", time.time(),
              reason=redact_text(reason, state_dir=state_dir)[:160],
              target=row["target_turn_id"] if row else "",
              count=row["attempt_count"] if row else 0,
              expected=row["attempt_id"] if row else None)


def next_due(directory) -> float | None:
    rows = _read(directory, """
        SELECT MIN(CASE WHEN status='syncing' THEN lease_until ELSE next_attempt_at END) AS due
        FROM card_sync WHERE status IN ('queued','retrying','waiting','syncing')
    """)
    return rows[0]["due"] if rows else None


def claim_batch(directory, now, wait_reason, *, fallback=30.0) -> list[dict]:
    """Lease one conversation, leaving unrelated cards and active leases intact."""
    batch = []
    with _write(directory) as conn:
        rows = conn.execute("""
            SELECT * FROM card_sync WHERE
                (status IN ('queued','retrying','waiting') AND next_attempt_at<=?)
                OR (status='syncing' AND lease_until<=?)
            ORDER BY next_attempt_at,revision
        """, (now, now)).fetchall()
        for row in rows:
            cid, card = row["chat_id"], row["card_id"]
            if batch and cid != batch[0]["chat_id"]:
                continue
            reason = "" if row["manual"] else wait_reason(row)
            count = row["attempt_count"]
            if row["status"] == "syncing":
                count = max(0, count - 1)  # replace the interrupted attempt
            _save(conn, cid, card, "waiting" if reason else "syncing", now,
                  target=row["target_turn_id"], count=count if reason else count + 1,
                  reason=reason or (row["reason"] if row["manual"] and row["status"] != "retrying" else ""),
                  due=now + fallback if reason else 0,
                  lease=0 if reason else now + LEASE_SECONDS, token="" if reason else uuid4().hex,
                  manual=row["manual"], expected=row["attempt_id"])
            if not reason:
                job = dict(_lookup(conn, cid, card))
                # Only a missing body or a completed wait can be resolved by stored text.
                can_skip = (not job["manual"] and row["status"] != "partial"
                            and row["reason"] in ("", "target_turn_missing", "generating", "awaiting_consent"))
                if can_skip and _recorded(conn, job):
                    _save(conn, cid, card, "done", now, target=job["target_turn_id"],
                          count=count, token=job["attempt_id"], expected=job["attempt_id"])
                else:
                    # A later recorded activity can hide this card behind the newest DOM anchor.
                    job["targeted"] = row["status"] == "retrying" or _has_later_card(conn, cid, card)
                    batch.append(job)
    return batch


def _has_later_card(conn, cid, card):
    if not card.startswith("ops_") or not card[4:].isdecimal():
        return False
    return bool(conn.execute("""
        SELECT 1 FROM chat_turns WHERE chat_id=? AND task_group_id GLOB 'ops_[0-9]*'
        AND CAST(substr(task_group_id,5) AS INTEGER) >= ? LIMIT 1
    """, (cid, int(card[4:]))).fetchone())


def _recorded(conn, row):
    target = row["target_turn_id"]
    if row["card_id"].startswith("turn:") and target:
        # A settled conversation turn must match its exact turn_id (including @epoch) so history cannot short-circuit a repeat prompt.
        return conn.execute("SELECT 1 FROM chat_turns WHERE chat_id=? AND turn_id=? LIMIT 1",
                            (row["chat_id"], target)).fetchone()
    return conn.execute("""
        SELECT 1 FROM chat_turns WHERE chat_id=? AND task_group_id=? AND (?='' OR turn_id=?) LIMIT 1
    """, (row["chat_id"], row["card_id"], target, target)).fetchone()


def finish_attempt(directory, job, *, reason="", missing=None, retry_delays=(2.0, 5.0, 12.0), now=None) -> bool:
    now = time.time() if now is None else now
    cid, card = job["chat_id"], job["card_id"]
    with _write(directory) as conn:
        row = _lookup(conn, cid, card)
        if not row or row["status"] != "syncing" or row["attempt_id"] != job["attempt_id"]:
            return False
        count = row["attempt_count"]
        due = 0
        if not reason and _recorded(conn, row):
            # A failed re-read of a partial card cannot certify its existing body as complete.
            reason = row["reason"] if missing is None else missing
            status = "partial" if reason else "done"
        else:
            reason = redact_text(reason or "target_turn_missing", state_dir=directory)[:160]
            if 0 < count <= len(retry_delays):
                status, due = "retrying", now + retry_delays[count - 1]
            else:
                status, reason = "error", f"retry_exhausted:{reason}"
        _save(conn, cid, card, status, now, target=row["target_turn_id"], reason=reason,
              count=count, due=due, manual=row["manual"], token=row["attempt_id"], expected=job["attempt_id"])
        return True


def record_sync_status(state_dir: Path, *, status: str, task_group_id="", chat_id="", reason="", attempt_id=""):
    """Legacy publisher. Only the owner of a running attempt can finish it."""
    cid, card = chat_id.strip(), task_group_id.strip()
    status = status.strip().lower()
    if not card or status not in {"syncing", "done", "error", "partial"}:
        return
    now = time.time()
    with _write(state_dir) as conn:
        row = _lookup(conn, cid, card)
        if row and (not attempt_id or row["attempt_id"] != attempt_id or row["status"] != "syncing"):
            return
        if not row and attempt_id:
            return
        target = row["target_turn_id"] if row else ""
        if status == "done" and not _recorded(conn, {
            "chat_id": cid, "card_id": card, "target_turn_id": target,
        }):
            return
        token = attempt_id or uuid4().hex
        _save(conn, cid, card, status, now, reason=redact_text(reason, state_dir=state_dir)[:160],
              target=target, count=row["attempt_count"] if row else 1,
              lease=now + LEASE_SECONDS if status == "syncing" else 0,
              token=token, expected=attempt_id if row else None)
        return token


def get_sync_status(state_dir: Path, *, task_group_id="", chat_id="") -> dict:
    card, cid = task_group_id.strip(), chat_id.strip()
    rows = _read(state_dir, """
        SELECT * FROM card_sync WHERE (?='' OR chat_id=?) AND (?='' OR card_id=?)
        ORDER BY revision DESC LIMIT 1
    """, (cid, cid, card, card))
    if not rows:
        return {"status": "idle", "reason": "", "taskGroupId": "", "chatId": "", "ts": 0.0}
    row = rows[0]
    return {"status": row["status"], "reason": row["reason"], "taskGroupId": row["card_id"],
            "chatId": row["chat_id"], "ts": row["updated_ts"]}
