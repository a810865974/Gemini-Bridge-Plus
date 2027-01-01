"""Local SQLite store for HUD task card stars and personal notes."""
from __future__ import annotations

from collections.abc import Iterable
from contextlib import closing
import logging
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any

_LOGGER = logging.getLogger(__name__)
DB_FILENAME = "hud_card_marks.sqlite3"
MAX_NOTE_LEN = 2000

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS card_marks (
    card_key TEXT PRIMARY KEY,
    starred INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    updated_ts REAL NOT NULL
);
"""

_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.Lock] = {}
_REV_BY_PATH: dict[str, int] = {}
_MAX_CACHED_PATHS = 8
_MAX_CACHED_KEYS_PER_PATH = 2048
_LAST_GOOD_MARKS_BY_PATH: dict[str, dict[str, dict[str, Any]]] = {}


def _db_path(directory: Path) -> Path:
    return Path(directory).resolve() / DB_FILENAME


def _get_lock(db_path: Path) -> threading.Lock:
    key = str(db_path)
    with _LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PATH_LOCKS[key] = lock
        return lock


def _bump_rev(db_path: Path) -> None:
    key = str(db_path)
    with _LOCKS_GUARD:
        _REV_BY_PATH[key] = _REV_BY_PATH.get(key, 0) + 1


def _stat_pair(path: Path) -> tuple[int, int]:
    try:
        st = path.stat()
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return (0, 0)


def marks_state_sig(directory: Path) -> tuple[int, int, int, int, int]:
    """Return a lightweight change signature for hud.batch stateVersion invalidation."""
    db_path = _db_path(directory)
    with _LOCKS_GUARD:
        mem_rev = _REV_BY_PATH.get(str(db_path), 0)
    if not db_path.is_file():
        return (0, 0, 0, 0, mem_rev)
    db_m, db_s = _stat_pair(db_path)
    wal_m, wal_s = _stat_pair(Path(f"{db_path}-wal"))
    return (db_m, db_s, wal_m, wal_s, mem_rev)


def _normalize_key(card_key: str) -> str:
    clean = str(card_key or "").strip()
    if not clean:
        raise ValueError("Invalid card_key")
    return clean


def _normalize_note(note: Any) -> str:
    return str(note or "").replace("\r\n", "\n").replace("\r", "\n").strip()[:MAX_NOTE_LEN]


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=2.0)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(_SCHEMA_SQL)
        return conn
    except Exception:
        conn.close()
        raise


def _connect_ro(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=1.0)
    conn.row_factory = sqlite3.Row
    return conn


def _touch_cache_bucket_locked(path_key: str) -> dict[str, dict[str, Any]]:
    bucket = _LAST_GOOD_MARKS_BY_PATH.pop(path_key, None)
    if bucket is None:
        bucket = {}
    _LAST_GOOD_MARKS_BY_PATH[path_key] = bucket
    while len(_LAST_GOOD_MARKS_BY_PATH) > _MAX_CACHED_PATHS:
        _LAST_GOOD_MARKS_BY_PATH.pop(next(iter(_LAST_GOOD_MARKS_BY_PATH)))
    return bucket


def _put_bucket_entry_locked(bucket: dict[str, dict[str, Any]], card_key: str, entry: dict[str, Any]) -> None:
    bucket.pop(card_key, None)
    bucket[card_key] = entry
    while len(bucket) > _MAX_CACHED_KEYS_PER_PATH:
        bucket.pop(next(iter(bucket)))


def _cache_set_mark(db_path: Path, card_key: str, *, starred: bool, note: str, updated_ts: float = 0.0) -> None:
    path_key = str(db_path)
    with _LOCKS_GUARD:
        bucket = _touch_cache_bucket_locked(path_key)
        if not starred and not note:
            bucket.pop(card_key, None)
        else:
            _put_bucket_entry_locked(
                bucket,
                card_key,
                {"starred": bool(starred), "note": str(note), "updatedTs": float(updated_ts)},
            )


def _cache_get_mark(db_path: Path, card_key: str) -> dict[str, Any] | None:
    path_key = str(db_path)
    with _LOCKS_GUARD:
        bucket = _LAST_GOOD_MARKS_BY_PATH.get(path_key)
        if not bucket or card_key not in bucket:
            return None
        _touch_cache_bucket_locked(path_key)
        cached = bucket.pop(card_key)
        bucket[card_key] = cached
        return dict(cached)


def _cache_clear(db_path: Path) -> None:
    with _LOCKS_GUARD:
        _LAST_GOOD_MARKS_BY_PATH.pop(str(db_path), None)


def get_card_mark(directory: Path, card_key: str) -> dict[str, Any]:
    """Read star and note state for a single card without creating the DB if absent."""
    key = _normalize_key(card_key)
    db_path = _db_path(directory)
    if not db_path.is_file():
        _cache_clear(db_path)
        return {"key": key, "starred": False, "note": "", "updatedTs": 0.0}
    try:
        with closing(_connect_ro(db_path)) as conn:
            row = conn.execute(
                "SELECT starred, note, updated_ts FROM card_marks WHERE card_key = ?",
                (key,),
            ).fetchone()
    except sqlite3.Error as exc:
        _LOGGER.warning("Failed to read card mark for %s from %s: %s", key, db_path, exc)
        cached = _cache_get_mark(db_path, key)
        if cached is not None:
            return {
                "key": key,
                "starred": bool(cached.get("starred")),
                "note": str(cached.get("note") or ""),
                "updatedTs": float(cached.get("updatedTs") or 0.0),
            }
        return {"key": key, "starred": False, "note": "", "updatedTs": 0.0}
    if row is None:
        _cache_set_mark(db_path, key, starred=False, note="")
        return {"key": key, "starred": False, "note": "", "updatedTs": 0.0}
    starred = bool(row["starred"])
    note = str(row["note"] or "")
    updated_ts = float(row["updated_ts"] or 0.0)
    _cache_set_mark(db_path, key, starred=starred, note=note, updated_ts=updated_ts)
    return {
        "key": key,
        "starred": starred,
        "note": note,
        "updatedTs": updated_ts,
    }


def set_card_starred(directory: Path, *, card_key: str, starred: bool) -> dict[str, Any]:
    """Toggle card star state while preserving any existing personal note."""
    key = _normalize_key(card_key)
    flag = 1 if starred else 0
    now = time.time()
    db_path = _db_path(directory)
    with _get_lock(db_path):
        if flag == 0 and not db_path.is_file():
            _cache_clear(db_path)
            return {"ok": True, "key": key, "starred": False, "note": "", "updatedTs": now}
        with closing(_connect(db_path)) as conn:
            row = conn.execute(
                "SELECT note FROM card_marks WHERE card_key = ?",
                (key,),
            ).fetchone()
            note = str(row["note"] or "") if row is not None else ""
            if flag == 0 and not note:
                conn.execute("DELETE FROM card_marks WHERE card_key = ?", (key,))
            else:
                conn.execute(
                    """
                    INSERT INTO card_marks (card_key, starred, note, updated_ts)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(card_key) DO UPDATE SET
                        starred = excluded.starred,
                        updated_ts = excluded.updated_ts
                    """,
                    (key, flag, note, now),
                )
            conn.commit()
        _cache_set_mark(db_path, key, starred=bool(flag), note=note, updated_ts=now)
        _bump_rev(db_path)
    return {
        "ok": True,
        "key": key,
        "starred": bool(flag),
        "note": note,
        "updatedTs": now,
    }


def set_card_note(directory: Path, *, card_key: str, note: str) -> dict[str, Any]:
    """Save or clear a card note.

    Non-empty notes automatically star the card; clearing a note leaves star state intact.
    """
    key = _normalize_key(card_key)
    clean_note = _normalize_note(note)
    now = time.time()
    db_path = _db_path(directory)
    with _get_lock(db_path):
        if not clean_note and not db_path.is_file():
            _cache_clear(db_path)
            return {"ok": True, "key": key, "starred": False, "note": "", "updatedTs": now}
        with closing(_connect(db_path)) as conn:
            row = conn.execute(
                "SELECT starred FROM card_marks WHERE card_key = ?",
                (key,),
            ).fetchone()
            existing_starred = int(row["starred"] or 0) if row is not None else 0
            next_starred = 1 if clean_note else existing_starred
            if next_starred == 0 and not clean_note:
                conn.execute("DELETE FROM card_marks WHERE card_key = ?", (key,))
            else:
                conn.execute(
                    """
                    INSERT INTO card_marks (card_key, starred, note, updated_ts)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(card_key) DO UPDATE SET
                        starred = excluded.starred,
                        note = excluded.note,
                        updated_ts = excluded.updated_ts
                    """,
                    (key, next_starred, clean_note, now),
                )
            conn.commit()
        _cache_set_mark(db_path, key, starred=bool(next_starred), note=clean_note, updated_ts=now)
        _bump_rev(db_path)
    return {
        "ok": True,
        "key": key,
        "starred": bool(next_starred),
        "note": clean_note,
        "updatedTs": now,
    }


def get_marks_map(directory: Path, card_keys: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Batch-read star and note records for the given card keys."""
    unique_keys = list(dict.fromkeys(str(k or "").strip() for k in card_keys if str(k or "").strip()))
    if not unique_keys:
        return {}
    db_path = _db_path(directory)
    if not db_path.is_file():
        _cache_clear(db_path)
        return {}
    out: dict[str, dict[str, Any]] = {}
    try:
        with closing(_connect_ro(db_path)) as conn:
            for idx in range(0, len(unique_keys), 400):
                chunk = unique_keys[idx : idx + 400]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT card_key, starred, note FROM card_marks WHERE card_key IN ({placeholders})",  # noqa: S608
                    chunk,
                ).fetchall()
                for row in rows:
                    out[str(row["card_key"])] = {
                        "starred": bool(row["starred"]),
                        "note": str(row["note"] or ""),
                    }
    except sqlite3.Error as exc:
        _LOGGER.warning("Failed to batch-read card marks from %s: %s", db_path, exc)
        path_key = str(db_path)
        with _LOCKS_GUARD:
            bucket = _LAST_GOOD_MARKS_BY_PATH.get(path_key)
            if not bucket:
                return {}
            _touch_cache_bucket_locked(path_key)
            fallback: dict[str, dict[str, Any]] = {}
            for k in unique_keys:
                if k in bucket:
                    entry = bucket.pop(k)
                    bucket[k] = entry
                    fallback[k] = {"starred": bool(entry["starred"]), "note": str(entry["note"] or "")}
            return fallback
    with _LOCKS_GUARD:
        bucket = _touch_cache_bucket_locked(str(db_path))
        for k in unique_keys:
            if k in out:
                _put_bucket_entry_locked(bucket, k, {"starred": out[k]["starred"], "note": out[k]["note"]})
            else:
                bucket.pop(k, None)
    return out


def annotate_cards(directory: Path, cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Batch-annotate HUD card dicts in place with local `starred` and `note` fields."""
    if not cards:
        return cards
    lookup_keys: list[str] = []
    for card in cards:
        if not isinstance(card, dict):
            continue
        primary = str(card.get("orgKey") or card.get("cardId") or card.get("id") or "").strip()
        if primary:
            lookup_keys.append(primary)
    marks = get_marks_map(directory, lookup_keys)
    for card in cards:
        if not isinstance(card, dict):
            continue
        primary = str(card.get("orgKey") or card.get("cardId") or card.get("id") or "").strip()
        mark = marks.get(primary) if primary else None
        card["starred"] = bool(mark["starred"]) if mark else False
        card["note"] = str(mark["note"]) if mark else ""
    return cards
