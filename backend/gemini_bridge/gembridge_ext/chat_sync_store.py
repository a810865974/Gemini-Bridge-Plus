"""Durable card-level history state and unified sync store over turn_sync_jobs + card_sync."""
from __future__ import annotations

from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
import time
from typing import Any
from uuid import uuid4

from . import chat_turn_jobs as turn_jobs
from .chat_dom_identity import normalize_rid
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
    from .chat_turn_store import _connect, _db_path, _get_lock

    db = _db_path(directory)
    with _get_lock(db), closing(_connect(db)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        yield conn


def _read(directory, sql, params=()):
    from .chat_turn_store import _db_path, _reader

    db = _db_path(directory)
    if not db.is_file():
        return []
    with closing(_reader(db)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='card_sync'").fetchone():
            return []
        return [dict(row) for row in conn.execute(sql, params)]


def saved_media(directory, chat_id, keys):
    from .chat_turn_store import _db_path, _parse_media_json, _reader

    clean_keys = [str(k) for k in (keys or ()) if k]
    if not clean_keys:
        return {}
    db = _db_path(directory)
    if not db.is_file():
        return {}
    key_set = set(clean_keys)
    placeholders = ",".join("?" for _ in clean_keys)
    with closing(_reader(db)) as conn:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(chat_turns)")}
        if "rid" in cols:
            rows = conn.execute(
                f"SELECT rid, turn_hash, media_json FROM chat_turns "  # noqa: S608
                f"WHERE chat_id=? AND (rid IN ({placeholders}) OR turn_hash IN ({placeholders}))",
                (chat_id, *clean_keys, *clean_keys),
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT '' AS rid, turn_hash, media_json FROM chat_turns "  # noqa: S608
                f"WHERE chat_id=? AND turn_hash IN ({placeholders})",
                (chat_id, *clean_keys),
            ).fetchall()
    out: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        items = _parse_media_json(row["media_json"])
        rid = str(row["rid"] or "")
        thash = str(row["turn_hash"] or "")
        if rid and rid in key_set:
            out[rid] = items
        if thash and thash in key_set and (not rid or thash not in out):
            out[thash] = items
    return out


def saved_media_for_card(directory, chat_id, card_id):
    from .chat_turn_store import _db_path, _parse_media_json, _reader, _table_exists

    db = _db_path(directory)
    if not db.is_file():
        return {}
    out: dict[str, list[dict[str, Any]]] = {}
    with closing(_reader(db)) as conn:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(chat_turns)")}
        rid_sel = "t.rid" if "rid" in cols else "'' AS rid"
        if _table_exists(conn, "card_turn_members"):
            mrows = conn.execute(
                f"SELECT {rid_sel}, t.turn_hash, t.media_json FROM card_turn_members m "  # noqa: S608
                "JOIN chat_turns t ON t.id = m.turn_row_id WHERE m.chat_id=? AND m.card_id=?",
                (chat_id, card_id),
            ).fetchall()
            for row in mrows:
                key = str(row["rid"] or "") or str(row["turn_hash"] or "")
                if key:
                    out[key] = _parse_media_json(row["media_json"])
        rid_sel_plain = "rid" if "rid" in cols else "'' AS rid"
        rows = conn.execute(
            f"SELECT {rid_sel_plain}, turn_hash, media_json FROM chat_turns "  # noqa: S608
            "WHERE chat_id=? AND task_group_id=?",
            (chat_id, card_id),
        ).fetchall()
        for row in rows:
            key = str(row["rid"] or "") or str(row["turn_hash"] or "")
            if key:
                out.setdefault(key, _parse_media_json(row["media_json"]))
    return out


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


def _control_card_to_rid(state_dir: Path, chat_id: str) -> dict[str, str]:
    ctrl = Path(state_dir).resolve() / "control.sqlite3"
    if not chat_id or not ctrl.is_file():
        return {}
    from . import turn_binding

    out: dict[str, str] = {}
    try:
        with closing(sqlite3.connect(f"{ctrl.as_uri()}?mode=ro", uri=True, timeout=0.2)) as conn:
            for rid, info in turn_binding.get_chat_card_mappings(conn, chat_id).items():
                cid = str(info.get("card_id") or "")
                if cid and rid:
                    out[cid] = rid
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='activity'").fetchone():
                hide_sql, hide_params = hidden_ops_actions_sql(conn)
                rows = conn.execute(
                    f"SELECT 'ops_' || MIN(seq) AS card, turn_id FROM activity "  # noqa: S608
                    f"WHERE chat_id=? AND turn_id!='' {hide_sql} GROUP BY turn_id",
                    (chat_id, *hide_params),
                ).fetchall()
                for card, tid in rows:
                    if card and tid:
                        out.setdefault(str(card), str(tid))
    except (OSError, sqlite3.Error):
        return {}
    return out


def _merge_card_and_turn_state(card_row: dict[str, Any] | None, turn_row: dict[str, Any] | None,
                               chat_id: str, card_id: str) -> dict[str, Any]:
    if card_row is None and turn_row is None:
        return {
            "chat_id": chat_id, "card_id": card_id, "status": "missing", "reason": "",
            "target_turn_id": "", "attempt_id": "", "attempt_count": 0, "next_attempt_at": 0,
            "lease_until": 0, "revision": 0, "updated_ts": 0, "manual": 0,
            "has_more_history": 0, "load_older": 0, "pending_attachments": "",
        }
    if turn_row is None:
        return dict(card_row)
    if card_row is None:
        return {k: v for k, v in turn_row.items() if k != "_source"} | {"card_id": card_id}
    if card_row.get("status") == "error" and str(card_row.get("reason") or "") == "card_attach_conflict":
        card_target = turn_jobs.normalize_job_rid(card_row.get("target_turn_id"), chat_id=chat_id)
        turn_rid = turn_jobs.normalize_job_rid(turn_row.get("rid") or turn_row.get("target_turn_id"), chat_id=chat_id)
        turn_card = str(turn_row.get("card_id") or "").strip()
        same_card = (not turn_card) or (turn_card == card_id)
        superseded = (
            same_card
            and bool(turn_rid)
            and bool(card_target)
            and turn_rid != card_target
            and turn_row.get("status") in ("done", "partial", "queued", "syncing", "retrying", "waiting")
            and float(turn_row.get("updated_ts") or 0) >= float(card_row.get("updated_ts") or 0)
        )
        if not superseded:
            return dict(card_row)
    card_older_active = bool(
        card_row.get("load_older")
        and card_row.get("status") in ("queued", "syncing", "retrying", "waiting")
    ) or (
        card_row.get("status") == "error"
        and "load_older" in str(card_row.get("reason") or "")
        and turn_row.get("status") not in ("syncing", "queued")
        and int(card_row.get("revision") or 0) >= int(turn_row.get("revision") or 0)
    )
    primary = card_row if card_older_active else turn_row
    merged = {k: v for k, v in primary.items() if k != "_source"}
    merged["card_id"] = card_id
    merged["target_turn_id"] = str(turn_row.get("rid") or card_row.get("target_turn_id") or "")
    merged["has_more_history"] = int(bool(card_row.get("has_more_history")))
    merged["load_older"] = int(bool(card_row.get("load_older")))
    merged["revision"] = max(int(card_row.get("revision") or 0), int(turn_row.get("revision") or 0))
    return merged


def list_card_sync_states(state_dir: Path, chat_id: str, card_ids=None) -> list[dict]:
    cid = str(chat_id or "").strip()
    card_id_list = list(card_ids) if card_ids is not None else None
    if card_id_list is not None and not card_id_list:
        return []
    if card_id_list is not None:
        uniq_ids = list(dict.fromkeys(str(c) for c in card_id_list if c))
        if not uniq_ids:
            return []
        card_rows: dict[str, dict[str, Any]] = {}
        for i in range(0, len(uniq_ids), 400):
            chunk = uniq_ids[i : i + 400]
            ph = ",".join("?" for _ in chunk)
            for r in _read(
                state_dir,
                f"SELECT * FROM card_sync WHERE chat_id=? AND card_id IN ({ph})",  # noqa: S608
                (cid, *chunk),
            ):
                card_rows[r["card_id"]] = r
    else:
        card_rows = {r["card_id"]: r for r in _read(state_dir, "SELECT * FROM card_sync WHERE chat_id=?", (cid,))}
    tjobs = turn_jobs.read_turn_jobs(state_dir, cid)
    by_rid = {j["rid"]: j for j in tjobs if j.get("rid")}
    by_card = {j["card_id"]: j for j in tjobs if j.get("card_id")}
    ctrl_map: dict[str, str] | None = None

    def find_turn_job(card: str, c_row: dict[str, Any] | None) -> dict[str, Any] | None:
        nonlocal ctrl_map
        if card.startswith("turn:"):
            return by_rid.get(turn_jobs.normalize_job_rid(card[5:], chat_id=cid))
        if card in by_card:
            return by_card[card]
        clean_card = str(card or "").strip()

        def _compatible(hit: dict[str, Any] | None) -> dict[str, Any] | None:
            if hit is None:
                return None
            hit_card = str(hit.get("card_id") or "").strip()
            if hit_card and not hit_card.startswith("turn:") and clean_card and hit_card != clean_card:
                return None
            return hit

        if c_row and c_row.get("target_turn_id"):
            hit = _compatible(by_rid.get(turn_jobs.normalize_job_rid(c_row["target_turn_id"], chat_id=cid)))
            if hit is not None:
                return hit
        if by_rid:
            if ctrl_map is None:
                ctrl_map = _control_card_to_rid(state_dir, cid)
            mapped_rid = ctrl_map.get(card, "")
            if mapped_rid:
                return _compatible(by_rid.get(turn_jobs.normalize_job_rid(mapped_rid, chat_id=cid)))
        return None

    if card_id_list is not None:
        result = []
        for card in card_id_list:
            c_row = card_rows.get(card)
            t_row = find_turn_job(card, c_row)
            if c_row is not None or t_row is not None:
                result.append(_merge_card_and_turn_state(c_row, t_row, cid, card))
        return result

    all_cards = list(dict.fromkeys([*card_rows.keys(), *by_card.keys()]))
    return [_merge_card_and_turn_state(card_rows.get(c), find_turn_job(c, card_rows.get(c)), cid, c) for c in all_cards]


get_chat_sync_states = list_card_sync_states


def get_card_sync_state(state_dir: Path, chat_id: str, card_id: str) -> dict:
    rows = list_card_sync_states(state_dir, chat_id, [card_id])
    return rows[0] if rows else _merge_card_and_turn_state(None, None, chat_id, card_id)


def _lookup(conn, chat_id, card_id):
    return conn.execute("SELECT * FROM card_sync WHERE chat_id=? AND card_id=?", (chat_id, card_id)).fetchone()


def _row_flag(row, name: str) -> bool:
    return bool(row and name in row.keys() and row[name])


def _row_str(row, name: str) -> str:
    return str(row[name] or "") if (row and name in row.keys()) else ""


def _save(conn, chat_id, card_id, status, now, *, target="", reason="", count=0, due=0,
          lease=0, token="", manual=False, has_more=False, load_older=False,
          pending_attachments="", expected=None):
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


def _upsert_card_has_more_in_tx(
    conn: sqlite3.Connection, chat_id: str, card_id: str, has_more: bool, now: float, *, target: str = "",
) -> None:
    row = _lookup(conn, chat_id, card_id)
    if row is not None:
        if row["status"] == "syncing" or _row_flag(row, "has_more_history") == has_more:
            return
        conn.execute(
            "UPDATE card_sync SET has_more_history=?, updated_ts=?, target_turn_id=COALESCE(NULLIF(target_turn_id,''),?) "
            "WHERE chat_id=? AND card_id=?",
            (int(has_more), now, target, chat_id, card_id),
        )
        return
    if not has_more:
        return
    revision = bump_revision(conn)
    conn.execute(
        """
        INSERT INTO card_sync(target_turn_id,status,reason,attempt_count,next_attempt_at,lease_until,
                              attempt_id,revision,updated_ts,manual,has_more_history,load_older,
                              pending_attachments,chat_id,card_id)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (target, "done", "", 0, 0, 0, "", revision, now, 0, 1, 0, "", chat_id, card_id),
    )


def queue_card(directory, chat_id, card_id, target, *, manual=False, load_older=False, delay=0.0, settled=False, chat_title=""):
    clean_target = str(target or "").strip()
    if clean_target and not load_older:
        turn_jobs.queue_turn_job(
            directory, chat_id, clean_target,
            card_id=card_id, manual=bool(manual), delay=delay, settled=settled, chat_title=chat_title,
        )
        if card_id and (manual or settled):
            with _write(directory) as conn:
                crow = _lookup(conn, chat_id, card_id)
                if crow and crow["status"] == "error" and "load_older" in str(crow["reason"] or ""):
                    if _row_flag(crow, "has_more_history"):
                        _save(
                            conn, chat_id, card_id, "done", time.time(),
                            target=clean_target or crow["target_turn_id"],
                            has_more=True, load_older=False,
                            pending_attachments=_row_str(crow, "pending_attachments"),
                            expected=crow["attempt_id"],
                        )
                    else:
                        conn.execute("DELETE FROM card_sync WHERE chat_id=? AND card_id=?", (chat_id, card_id))
                        bump_revision(conn)
        return
    now = time.time()
    title = redact_text(chat_title, state_dir=directory) if chat_title else ""
    is_manual = bool(manual or load_older)
    with _write(directory) as conn:
        row = _lookup(conn, chat_id, card_id)
        if row:
            if row["status"] == "syncing":
                return
            if not is_manual and row["status"] in ("done", "error", "partial"):
                return
            if not (is_manual or settled) and row["status"] in ("retrying", "waiting"):
                return
            clean_target = clean_target or row["target_turn_id"]
            if row["status"] == "queued":
                delay = min(delay, row["next_attempt_at"] - now)
        pending_att = _row_str(row, "pending_attachments") or (
            row["reason"] if row and row["status"] == "partial" else ""
        )
        if not pending_att and clean_target:
            trow = turn_jobs._lookup_job(conn, chat_id, turn_jobs.normalize_job_rid(clean_target, chat_id=chat_id))
            if trow is not None:
                pending_att = str(trow["pending_attachments"] or "")
        _save(conn, chat_id, card_id, "queued", now, target=clean_target, due=now + delay,
              reason=row["reason"] if row and row["status"] in ("partial", "queued") else "",
              manual=is_manual or bool(row and row["manual"]),
              has_more=_row_flag(row, "has_more_history"),
              load_older=bool(load_older) or (_row_flag(row, "load_older") and not settled),
              pending_attachments=pending_att,
              count=row["attempt_count"] if row and not is_manual else 0,
              expected=row["attempt_id"] if row else None)
        if title:
            conn.execute("UPDATE card_sync SET chat_title=? WHERE chat_id=? AND card_id=?", (title, chat_id, card_id))


def mark_card_partial(state_dir: Path, chat_id: str, card_id: str, reason: str, *, rid: str = ""):
    """Record missing attachments on the owning turn_sync_jobs row or card_sync fallback."""
    target_rid = rid or (card_id[5:] if card_id.startswith("turn:") else "")
    if turn_jobs.mark_turn_partial(state_dir, chat_id, target_rid, reason, card_id=card_id):
        return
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


def set_cards_has_more_history(
    directory: Path,
    chat_id: str,
    updates: dict[str, bool],
    *,
    attempt_id: str | int | None = None,
) -> int:
    """Batch-persist has_more_history flags in one transaction without disturbing syncing rows."""
    if not chat_id or not updates:
        return 0
    cleaned = {str(cid): bool(flag) for cid, flag in updates.items() if cid and not str(cid).startswith("turn:")}
    if not cleaned:
        return 0
    changed = 0
    now = time.time()
    exp_attempt = None if attempt_id is None else str(attempt_id)
    with _write(directory) as conn:
        keys = list(cleaned.keys())
        existing: dict[str, Any] = {}
        for i in range(0, len(keys), 400):
            chunk = keys[i : i + 400]
            ph = ",".join("?" for _ in chunk)
            for r in conn.execute(
                f"SELECT * FROM card_sync WHERE chat_id=? AND card_id IN ({ph})",  # noqa: S608
                (chat_id, *chunk),
            ).fetchall():
                existing[r["card_id"]] = r
        for card_id, flag in cleaned.items():
            row = existing.get(card_id)
            if row and row["status"] == "syncing":
                continue
            if exp_attempt is not None and (not row or str(row["attempt_id"] or "") != exp_attempt):
                continue
            if row and _row_flag(row, "has_more_history") == flag:
                continue
            _save(
                conn, chat_id, card_id, row["status"] if row else "done", now,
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
                expected=row["attempt_id"] if row else None,
            )
            changed += 1
    return changed


def set_card_has_more_history(state_dir: Path, chat_id: str, card_id: str, has_more: bool) -> None:
    """Persist has_more_history flag for a card without disturbing active turn jobs."""
    if chat_id and card_id and not card_id.startswith("turn:"):
        set_cards_has_more_history(state_dir, chat_id, {card_id: bool(has_more)})


def next_due(directory) -> float | None:
    from .chat_turn_store import _db_path, _reader, _table_exists

    db = _db_path(directory)
    if not db.is_file():
        return None
    dues: list[float] = []
    with closing(_reader(db)) as conn:
        for table in ("card_sync", "turn_sync_jobs"):
            if not _table_exists(conn, table):
                continue
            row = conn.execute(
                f"SELECT MIN(CASE WHEN status='syncing' THEN lease_until ELSE next_attempt_at END) AS due "  # noqa: S608
                f"FROM {table} WHERE status IN ('queued','retrying','waiting','syncing')"
            ).fetchone()
            if row is not None and row["due"] is not None:
                dues.append(float(row["due"]))
    return min(dues) if dues else None


def _call_wait_reason(wait_reason, row, directory, now):
    try:
        return wait_reason(row, directory, now)
    except TypeError:
        try:
            return wait_reason(row, directory)
        except TypeError:
            return wait_reason(row)


def _recorded(conn, row):
    target = str(row["target_turn_id"] or "")
    norm_rid = normalize_rid(target, chat_id=str(row["chat_id"] or ""))
    if norm_rid:
        if conn.execute(
            "SELECT 1 FROM chat_turns WHERE chat_id=? AND rid=? LIMIT 1", (row["chat_id"], norm_rid)
        ).fetchone():
            return True
    if row["card_id"].startswith("turn:") and target:
        return conn.execute(
            "SELECT 1 FROM chat_turns WHERE chat_id=? AND turn_id=? LIMIT 1", (row["chat_id"], target)
        ).fetchone()
    return conn.execute("""
        SELECT 1 FROM chat_turns WHERE chat_id=? AND task_group_id=? AND (?='' OR turn_id=?) LIMIT 1
    """, (row["chat_id"], row["card_id"], target, target)).fetchone()


def claim_batch(directory, now, wait_reason, *, fallback=30.0) -> list[dict]:
    """Lease one conversation batch across turn_sync_jobs and card_sync, keeping batch modes isolated."""
    batch: list[dict[str, Any]] = []
    batch_key: tuple[str, bool, bool] | None = None
    with _write(directory) as conn:
        t_rows = [
            ("turn_job", float(r["next_attempt_at"]), int(r["revision"]), r)
            for r in conn.execute(
                """
                SELECT * FROM turn_sync_jobs WHERE
                    (status IN ('queued','retrying','waiting') AND next_attempt_at<=?)
                    OR (status='syncing' AND lease_until<=?)
                """,
                (now, now),
            ).fetchall()
        ]
        c_rows = [
            ("card_sync", float(r["next_attempt_at"]), int(r["revision"]), r)
            for r in conn.execute(
                """
                SELECT * FROM card_sync WHERE
                    (status IN ('queued','retrying','waiting') AND next_attempt_at<=?)
                    OR (status='syncing' AND lease_until<=?)
                """,
                (now, now),
            ).fetchall()
        ]
        candidates = sorted([*t_rows, *c_rows], key=lambda item: (item[1], item[2]))
        for source, _, _, row in candidates:
            cid = str(row["chat_id"])
            if source == "turn_job":
                want_older = False
                if batch_key is not None and (cid != batch_key[0] or want_older != batch_key[1]):
                    continue
                is_forced_target = bool(row["manual"] or row["status"] == "retrying")
                if batch_key is not None and not batch_key[2] and is_forced_target:
                    continue
                card = str(row["card_id"] or "")
                later = False if is_forced_target else turn_jobs.has_later_card(conn, cid, card)
                want_targeted = bool(is_forced_target or later)
                row_key = (cid, want_older, want_targeted)
                if batch_key is not None and row_key != batch_key:
                    continue
                job = turn_jobs.claim_turn_job_row(
                    conn, directory, row, now, wait_reason, fallback=fallback, has_later=later,
                )
                if job is not None:
                    batch.append(job)
                    batch_key = row_key
                continue

            want_older = _row_flag(row, "load_older")
            if batch_key is not None and (cid != batch_key[0] or want_older != batch_key[1]):
                continue
            is_forced_target = bool(row["manual"] or row["status"] == "retrying")
            if batch_key is not None and not batch_key[2] and is_forced_target:
                continue
            card = str(row["card_id"])
            want_targeted = bool(is_forced_target or turn_jobs.has_later_card(conn, cid, card))
            row_key = (cid, want_older, want_targeted)
            if batch_key is not None and row_key != batch_key:
                continue
            reason = "" if row["manual"] else _call_wait_reason(wait_reason, row, directory, now)
            count = int(row["attempt_count"] or 0)
            if row["status"] == "syncing":
                count = max(0, count - 1)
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
                job["_source"] = "card_sync"
                can_skip = (not job["manual"] and row["status"] != "partial" and not pending_att
                            and row["reason"] in ("", "target_turn_missing", "generating", "awaiting_consent", "tool_running"))
                if can_skip and _recorded(conn, job):
                    _save(conn, cid, card, "done", now, target=job["target_turn_id"],
                          count=count, token=job["attempt_id"], has_more=has_more, load_older=False,
                          pending_attachments="", expected=job["attempt_id"])
                else:
                    job["targeted"] = want_targeted
                    batch.append(job)
                    batch_key = row_key
    return batch


def finish_attempt(directory, job, *, reason="", per_rid_error="", missing=None, has_more_history=None,
                   defer_preceding=False, retry_delays=turn_jobs.DEFAULT_CHAT_RETRY_DELAYS, now=None) -> bool:
    if job.get("_source") == "turn_job":
        return turn_jobs.finish_turn_job(
            directory, job, reason=reason, per_rid_error=per_rid_error, missing=missing,
            has_more_history=has_more_history, defer_preceding=defer_preceding,
            retry_delays=retry_delays, now=now,
        )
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
        is_recorded = bool(_recorded(conn, row))
        eff_reason = reason or (per_rid_error if (per_rid_error and (row["manual"] or prev_pending or not is_recorded)) else "")
        if not eff_reason and is_recorded:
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
            reason = redact_text(eff_reason or "target_turn_missing", state_dir=directory)[:160]
            status, due, reason = turn_jobs.compute_retry_outcome(count, now, retry_delays, reason)
            if status == "retrying":
                next_older = _row_flag(row, "load_older")
        _save(conn, cid, card, status, now, target=row["target_turn_id"], reason=reason,
              count=count, due=due, manual=row["manual"], has_more=next_more, load_older=next_older,
              pending_attachments=next_pending, token=row["attempt_id"], expected=job["attempt_id"])
        return True
