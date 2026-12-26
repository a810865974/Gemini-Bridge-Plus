"""Durable per-card work and transcript revisions in the same SQLite database."""
from __future__ import annotations

from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from .redactor import redact_text

LEASE_SECONDS = 90.0
LOAD_OLDER_LEASE_SECONDS = 270.0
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
    has_more_history INTEGER NOT NULL DEFAULT 0,
    load_older INTEGER NOT NULL DEFAULT 0,
    pending_attachments TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(chat_id, card_id)
);
CREATE INDEX IF NOT EXISTS idx_card_sync_due ON card_sync(status, next_attempt_at);
"""


def hidden_ops_actions_sql(conn: sqlite3.Connection) -> tuple[str, tuple[str, ...]]:
    from .ops_groups import HIDDEN_OPS_ACTIONS

    cols = {r[1] for r in conn.execute("PRAGMA table_info(activity)")}
    if "action" not in cols or not HIDDEN_OPS_ACTIONS:
        return "", ()
    actions = tuple(sorted(HIDDEN_OPS_ACTIONS))
    placeholders = ",".join("?" for _ in actions)
    return f" AND COALESCE(action, '') NOT IN ({placeholders})", actions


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


def saved_media_for_card(directory, chat_id, card_id):
    from .chat_transcripts import _parse_media_json

    rows = _read(
        directory,
        "SELECT turn_hash,media_json FROM chat_turns WHERE chat_id=? AND task_group_id=?",
        (chat_id, card_id),
    )
    return {r["turn_hash"]: _parse_media_json(r["media_json"]) for r in rows}


def _merge_media_tags(*groups) -> list[str]:
    """Merge attachment tags by (kind, tag), keeping max count for images=N."""
    max_images: dict[str, int] = {}
    others: set[str] = set()
    for group in groups:
        parts = group.split(",") if isinstance(group, str) else group
        for part in parts:
            token = str(part or "").strip()
            if not token:
                continue
            kind, _, tag = token.partition(":")
            if kind.startswith("images=") and kind[7:].isdecimal():
                n = int(kind[7:])
                if n > max_images.get(tag, 0):
                    max_images[tag] = n
            else:
                others.add(token)
    for tag, n in max_images.items():
        others.add(f"images={n}:{tag}" if tag else f"images={n}")
    return sorted(others)


def merge_previous_media_needs(
    directory, chat_id: str, card: str, previous: list[str], card_saved: dict[str, list[dict]], missing: set[str],
) -> None:
    """Carry forward unmet previous attachment requirements per turn tag or legacy card level."""
    norm_prev = _merge_media_tags(previous)
    merged_saved = dict(card_saved)
    db_failed = False
    if any(":" in p and not any(k.startswith(p.partition(":")[2]) for k in merged_saved) for p in norm_prev):
        try:
            merged_saved.update(saved_media_for_card(directory, chat_id, card))
        except sqlite3.Error:
            db_failed = True
    c_items = list(merged_saved.values())
    unmet: set[str] = set()
    for part in norm_prev:
        kind, _, tag = part.partition(":")
        if tag:
            matched = next((items for k, items in merged_saved.items() if k.startswith(tag)), None)
            if matched is None:
                if db_failed or kind == "canvas" or (kind.startswith("images=") and kind[7:].isdecimal()):
                    unmet.add(part)
                continue
            if kind == "canvas" and not any(m.get("kind") == "file" for m in matched):
                unmet.add(part)
            elif kind.startswith("images=") and kind[7:].isdecimal():
                if sum(m.get("kind") != "file" for m in matched) < int(kind[7:]):
                    unmet.add(part)
        elif kind == "canvas" and not any(m.get("kind") == "file" for items in c_items for m in items):
            unmet.add("canvas")
        elif kind.startswith("images=") and kind[7:].isdecimal():
            req_imgs = int(kind[7:])
            max_saved = max((sum(m.get("kind") != "file" for m in items) for items in c_items), default=0)
            if max_saved < req_imgs:
                unmet.add(part)
    combined = _merge_media_tags(missing, unmet)
    missing.clear()
    missing.update(combined)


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
        "has_more_history": 0, "load_older": 0, "pending_attachments": "",
    }


def _lookup(conn, chat_id, card_id):
    return conn.execute("SELECT * FROM card_sync WHERE chat_id=? AND card_id=?", (chat_id, card_id)).fetchone()


def _row_flag(row, name: str) -> bool:
    return bool(row and name in row.keys() and row[name])


def _row_str(row, name: str) -> str:
    return str(row[name] or "") if (row and name in row.keys()) else ""


def _save(conn, chat_id, card_id, status, now, *, target="", reason="", count=0, due=0,
          lease=0, token="", manual=False, has_more=False, load_older=False,
          pending_attachments="", expected=None):
    # BEGIN IMMEDIATE serializes the revision increment with the guarded write.
    revision = bump_revision(conn)
    values = (
        target, status, reason, count, due, lease, token, revision, now,
        int(bool(manual)), int(bool(has_more)), int(bool(load_older)), str(pending_attachments or ""),
        chat_id, card_id,
    )
    if expected is None:
        conn.execute("""
            INSERT INTO card_sync(target_turn_id,status,reason,attempt_count,next_attempt_at,lease_until,
                                  attempt_id,revision,updated_ts,manual,has_more_history,load_older,
                                  pending_attachments,chat_id,card_id)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, values)
    else:
        changed = conn.execute("""
            UPDATE card_sync SET target_turn_id=?,status=?,reason=?,attempt_count=?,next_attempt_at=?,
                lease_until=?,attempt_id=?,revision=?,updated_ts=?,manual=?,has_more_history=?,load_older=?,
                pending_attachments=?
            WHERE chat_id=? AND card_id=? AND attempt_id=?
        """, (*values, expected))
        if not changed.rowcount:
            raise RuntimeError("lost_card_sync_attempt")


def queue_card(directory, chat_id, card_id, target, *, manual=False, load_older=False, delay=0.0, settled=False, chat_title=""):
    now = time.time()
    title = redact_text(chat_title, state_dir=directory) if chat_title else ""
    is_manual = bool(manual or load_older)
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
            if not is_manual and row["status"] in ("done", "error", "partial"):
                return
            if not (is_manual or settled) and row["status"] in ("retrying", "waiting"):
                return
            target = target or row["target_turn_id"]
            if row["status"] == "queued":
                delay = min(delay, row["next_attempt_at"] - now)
        pending_att = _row_str(row, "pending_attachments") or (
            row["reason"] if row and row["status"] == "partial" else ""
        )
        _save(conn, chat_id, card_id, "queued", now, target=target, due=now + delay,
              reason=row["reason"] if row and row["status"] in ("partial", "queued") else "",
              manual=is_manual or bool(row and row["manual"]),
              has_more=_row_flag(row, "has_more_history"),
              load_older=bool(load_older) or (_row_flag(row, "load_older") and not settled),
              pending_attachments=pending_att,
              count=row["attempt_count"] if row and not is_manual else 0,
              expected=row["attempt_id"] if row else None)
        if title:
            conn.execute("UPDATE card_sync SET chat_title=? WHERE chat_id=? AND card_id=?", (title, chat_id, card_id))


def mark_card_partial(state_dir: Path, chat_id: str, card_id: str, reason: str):
    """Record missing attachments found while collecting another card."""
    with _write(state_dir) as conn:
        row = _lookup(conn, chat_id, card_id)
        if row and row["status"] == "syncing":
            return
        prev_raw = _row_str(row, "pending_attachments") or (
            row["reason"] if row and row["status"] == "partial" else ""
        )
        raw_pending = ",".join(_merge_media_tags(prev_raw, str(reason or "")))
        _save(conn, chat_id, card_id, "partial", time.time(),
              reason=redact_text(raw_pending, state_dir=state_dir)[:160],
              target=row["target_turn_id"] if row else "",
              count=row["attempt_count"] if row else 0,
              has_more=_row_flag(row, "has_more_history"),
              load_older=_row_flag(row, "load_older"),
              pending_attachments=raw_pending,
              expected=row["attempt_id"] if row else None)


def set_card_has_more_history(state_dir: Path, chat_id: str, card_id: str, has_more: bool) -> None:
    """Persist has_more_history flag for a card outside the currently leased batch."""
    if not chat_id or not card_id:
        return
    flag = bool(has_more)
    with _write(state_dir) as conn:
        row = _lookup(conn, chat_id, card_id)
        if row and row["status"] == "syncing":
            return
        if row and _row_flag(row, "has_more_history") == flag:
            return
        status = row["status"] if row else "done"
        _save(conn, chat_id, card_id, status, time.time(),
              target=row["target_turn_id"] if row else "",
              reason=row["reason"] if row else "",
              count=row["attempt_count"] if row else 0,
              due=row["next_attempt_at"] if row else 0,
              lease=row["lease_until"] if row else 0,
              token=row["attempt_id"] if row else "",
              manual=_row_flag(row, "manual"),
              has_more=flag,
              load_older=_row_flag(row, "load_older"),
              pending_attachments=_row_str(row, "pending_attachments"),
              expected=row["attempt_id"] if row else None)


def next_due(directory) -> float | None:
    rows = _read(directory, """
        SELECT MIN(CASE WHEN status='syncing' THEN lease_until ELSE next_attempt_at END) AS due
        FROM card_sync WHERE status IN ('queued','retrying','waiting','syncing')
    """)
    return rows[0]["due"] if rows else None


def _call_wait_reason(wait_reason, row, directory, now):
    try:
        return wait_reason(row, directory, now)
    except TypeError:
        try:
            return wait_reason(row, directory)
        except TypeError:
            return wait_reason(row)


def claim_batch(directory, now, wait_reason, *, fallback=30.0) -> list[dict]:
    """Lease one conversation, leaving unrelated cards and active leases intact."""
    batch = []
    batch_key: tuple[str, bool, bool] | None = None
    with _write(directory) as conn:
        rows = conn.execute("""
            SELECT * FROM card_sync WHERE
                (status IN ('queued','retrying','waiting') AND next_attempt_at<=?)
                OR (status='syncing' AND lease_until<=?)
            ORDER BY next_attempt_at,revision
        """, (now, now)).fetchall()
        for row in rows:
            cid, card = row["chat_id"], row["card_id"]
            want_older = _row_flag(row, "load_older")
            want_targeted = bool(row["manual"] or row["status"] == "retrying" or _has_later_card(conn, cid, card))
            row_key = (cid, want_older, want_targeted)
            if batch_key is not None and row_key != batch_key:
                continue
            reason = "" if row["manual"] else _call_wait_reason(wait_reason, row, directory, now)
            count = row["attempt_count"]
            if row["status"] == "syncing":
                count = max(0, count - 1)  # replace the interrupted attempt
            has_more = _row_flag(row, "has_more_history")
            pending_att = _row_str(row, "pending_attachments")
            lease_sec = LOAD_OLDER_LEASE_SECONDS if want_older else LEASE_SECONDS
            _save(conn, cid, card, "waiting" if reason else "syncing", now,
                  target=row["target_turn_id"], count=count if reason else count + 1,
                  reason=reason or (row["reason"] if row["manual"] and row["status"] != "retrying" else ""),
                  due=now + fallback if reason else 0,
                  lease=0 if reason else now + lease_sec, token="" if reason else uuid4().hex,
                  manual=row["manual"], has_more=has_more, load_older=want_older,
                  pending_attachments=pending_att, expected=row["attempt_id"])
            if not reason:
                job = dict(_lookup(conn, cid, card))
                # Only a missing body or a completed wait can be resolved by stored text.
                can_skip = (not job["manual"] and row["status"] != "partial" and not pending_att
                            and row["reason"] in ("", "target_turn_missing", "generating", "awaiting_consent", "tool_running"))
                if can_skip and _recorded(conn, job):
                    _save(conn, cid, card, "done", now, target=job["target_turn_id"],
                          count=count, token=job["attempt_id"], has_more=has_more, load_older=False,
                          pending_attachments="", expected=job["attempt_id"])
                else:
                    # A later recorded activity can hide this card behind the newest DOM anchor.
                    job["targeted"] = want_targeted
                    batch.append(job)
                    batch_key = row_key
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


def finish_attempt(directory, job, *, reason="", missing=None, has_more_history=None,
                   retry_delays=(2.0, 5.0, 12.0), now=None) -> bool:
    now = time.time() if now is None else now
    cid, card = job["chat_id"], job["card_id"]
    with _write(directory) as conn:
        row = _lookup(conn, cid, card)
        if not row or row["status"] != "syncing" or row["attempt_id"] != job["attempt_id"]:
            return False
        count = row["attempt_count"]
        due = 0
        next_more = _row_flag(row, "has_more_history")
        next_older = False
        prev_pending = _row_str(row, "pending_attachments")
        next_pending = prev_pending
        if not reason and _recorded(conn, row):
            # A failed re-read of a partial card cannot certify its existing body as complete.
            if missing is None:
                next_pending = prev_pending or (row["reason"] if row["status"] == "partial" else "")
                reason = redact_text(next_pending, state_dir=directory)[:160] if next_pending else row["reason"]
            else:
                next_pending = ",".join(_merge_media_tags(str(missing)))
                reason = redact_text(next_pending, state_dir=directory)[:160] if next_pending else ""
            status = "partial" if (next_pending or reason) else "done"
            if has_more_history is not None:
                next_more = bool(has_more_history)
        else:
            reason = redact_text(reason or "target_turn_missing", state_dir=directory)[:160]
            if 0 < count <= len(retry_delays):
                status, due = "retrying", now + retry_delays[count - 1]
                next_older = _row_flag(row, "load_older")
            else:
                status, reason = "error", f"retry_exhausted:{reason}"
        _save(conn, cid, card, status, now, target=row["target_turn_id"], reason=reason,
              count=count, due=due, manual=row["manual"], has_more=next_more, load_older=next_older,
              pending_attachments=next_pending, token=row["attempt_id"], expected=job["attempt_id"])
        return True
