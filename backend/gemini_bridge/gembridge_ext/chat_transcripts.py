"""Persistent local SQLite storage and read-only search for host chat transcripts."""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time
from typing import Any

from .chat_sync_store import (
    SCHEMA_SQL as _SYNC_SCHEMA_SQL, bump_revision,
    get_card_sync_state as get_card_sync_state, get_chat_revision as get_chat_revision,
    list_card_sync_states as list_card_sync_states,
)
from .redactor import redact_text

_DB_FILENAME = "chat_transcripts.sqlite3"
_MEDIA_DIRNAME = "chat_media"
_MAX_MEDIA_BYTES = 2_000_000
_MAX_FILE_BYTES = 10_000_000
_ALLOWED_FILE_EXTS = frozenset({"html", "md", "txt", "json", "csv", "css", "svg", "pdf", "docx", "xlsx", "pptx", "py", "js", "ts"})
_ATTACHMENT_REL_RE = re.compile(
    r"^chat_media/[0-9a-f]{32}\.(?:webp|png|jpe?g|html|md|txt|json|csv|css|svg|pdf|docx|xlsx|pptx|py|js|ts)$"
)
_ALLOWED_MEDIA_EXTS = frozenset({"webp", "png", "jpg", "jpeg"})
_MEDIA_REL_RE = re.compile(r"^chat_media/[0-9a-f]{32}\.(?:webp|png|jpe?g)$")
_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.Lock] = {}

_NEWLINE_RE = re.compile(r"\r\n?")
_HASH_MENTION_RE = re.compile(
    r"^(?:\s*@?(?:ArcPilot|LocalPilot|Gemini\s+Bridge(?:\s+Plus)?)(?=$|[\s,，:：、\u4e00-\u9fff])[\s,，:：、]*)+",
    re.IGNORECASE,
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS chat_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL,
    chat_title TEXT NOT NULL DEFAULT '',
    task_group_id TEXT NOT NULL DEFAULT '',
    turn_id TEXT NOT NULL DEFAULT '',
    turn_hash TEXT NOT NULL,
    user_text TEXT NOT NULL,
    assistant_text TEXT NOT NULL,
    ai_summary TEXT NOT NULL DEFAULT '',
    media_json TEXT NOT NULL DEFAULT '[]',
    created_ts REAL NOT NULL,
    UNIQUE(chat_id, turn_hash)
);
CREATE INDEX IF NOT EXISTS idx_chat_turns_chat_id_desc
    ON chat_turns(chat_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_chat_turns_group_id_asc
    ON chat_turns(task_group_id, id ASC);
CREATE INDEX IF NOT EXISTS idx_chat_turns_chat_ts_id
    ON chat_turns(chat_id, created_ts DESC, id DESC);
"""


def _db_path(state_dir: Path) -> Path:
    return Path(state_dir).resolve() / _DB_FILENAME


def _get_lock(db_path: Path) -> threading.Lock:
    key = str(db_path)
    with _LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PATH_LOCKS[key] = lock
        return lock


def _reader(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=1.0)
    conn.row_factory = sqlite3.Row
    return conn


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=2.0)
    try:
        conn.row_factory = sqlite3.Row
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='card_sync'").fetchone():
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA_SQL + _SYNC_SCHEMA_SQL)
            if "turn_id" not in {r["name"] for r in conn.execute("PRAGMA table_info(chat_turns)")}:
                conn.execute("ALTER TABLE chat_turns ADD COLUMN turn_id TEXT NOT NULL DEFAULT ''")
            conn.commit()
        else:
            sync_cols = {r["name"] for r in conn.execute("PRAGMA table_info(card_sync)")}
            migrations = [
                f"ALTER TABLE card_sync ADD COLUMN {col} INTEGER NOT NULL DEFAULT 0"
                for col in ("has_more_history", "load_older")
                if col not in sync_cols
            ]
            if "pending_attachments" not in sync_cols:
                migrations.append("ALTER TABLE card_sync ADD COLUMN pending_attachments TEXT NOT NULL DEFAULT ''")
            if not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_chat_turns_chat_ts_id'"
            ).fetchone():
                migrations.append(
                    "CREATE INDEX IF NOT EXISTS idx_chat_turns_chat_ts_id "
                    "ON chat_turns(chat_id, created_ts DESC, id DESC)"
                )
            if migrations:
                conn.execute("BEGIN IMMEDIATE")
                for stmt in migrations:
                    conn.execute(stmt)
                conn.commit()
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn
    except Exception:
        conn.close()
        raise


def _normalize_text(text: str) -> str:
    return _NEWLINE_RE.sub("\n", str(text or "")).strip()


def compute_turn_hash(
    user_text: str,
    assistant_text: str,
    *,
    state_dir: Path | None = None,
    already_redacted: bool = False,
) -> str:
    """Compute a stable 32-hex sha256 fingerprint for a normalized (user, assistant) turn."""
    u_raw = str(user_text or "")
    a_raw = str(assistant_text or "")
    if not already_redacted:
        u_raw = redact_text(u_raw, state_dir=state_dir)
        a_raw = redact_text(a_raw, state_dir=state_dir)
    u_norm = " ".join(_HASH_MENTION_RE.sub("", u_raw).split()) or " ".join(u_raw.split())
    a_norm = " ".join(a_raw.split())
    payload = f"{u_norm}\0{a_norm}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:32]


def storage_turn_hash(turn_hash: str, turn_id: str = "") -> str:
    tid = str(turn_id or "").strip()
    if "@" in tid:
        return compute_turn_hash(f"{turn_hash}\x00{tid}", "", already_redacted=True)
    return turn_hash


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def save_chat_media_bytes(state_dir: Path, data: bytes, *, ext: str = "webp") -> str:
    """Deduplicate and atomically persist chat image bytes under <state_dir>/chat_media/."""
    if not isinstance(data, (bytes, bytearray)):
        raise ValueError("media data must be bytes")
    raw = bytes(data)
    if not (0 < len(raw) <= _MAX_MEDIA_BYTES):
        raise ValueError(f"media size out of bounds: {len(raw)}")
    clean_ext = str(ext or "").strip().lower().lstrip(".")
    if clean_ext not in _ALLOWED_MEDIA_EXTS:
        raise ValueError(f"unsupported media extension: {ext!r}")
    digest = hashlib.sha256(raw).hexdigest()[:32]
    media_dir = Path(state_dir).resolve() / _MEDIA_DIRNAME
    media_dir.mkdir(parents=True, exist_ok=True)
    target = media_dir / f"{digest}.{clean_ext}"
    if not target.is_file():
        tmp = media_dir / f".{digest}.{clean_ext}.{threading.get_ident()}.tmp"
        try:
            tmp.write_bytes(raw)
            os.replace(tmp, target)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
    return f"{_MEDIA_DIRNAME}/{digest}.{clean_ext}"


def save_chat_file_bytes(state_dir: Path, data: bytes, ext: str) -> str:
    if ext not in _ALLOWED_FILE_EXTS:
        raise ValueError("unsupported attachment extension")
    if not isinstance(data, bytes) or not 0 < len(data) <= _MAX_FILE_BYTES:
        raise ValueError("invalid attachment data or size")
    base = Path(state_dir).resolve()
    folder = base / _MEDIA_DIRNAME
    folder.mkdir(parents=True, exist_ok=True)
    if folder.resolve() != folder:
        raise ValueError("invalid attachment directory")
    name = f"{hashlib.md5(data, usedforsecurity=False).hexdigest()}.{ext}"
    target = folder / name
    if not target.is_file() or target.is_symlink():
        tmp = tempfile.NamedTemporaryFile(dir=folder, delete=False)
        try:
            with tmp:
                tmp.write(data)
            os.replace(tmp.name, target)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    return f"{_MEDIA_DIRNAME}/{name}"


def _sanitize_media_items(items: Any, *, state_dir: Path | None = None) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        return []
    cleaned: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip().lower()
        if role not in ("user", "assistant"):
            continue
        is_file = item.get("kind") == "file"
        rel_path = str(item.get("path") or "")
        if not is_file:
            rel_path = rel_path.strip()
        if not (_ATTACHMENT_REL_RE if is_file else _MEDIA_REL_RE).fullmatch(rel_path):
            continue
        key = (role, rel_path)
        if key in seen:
            continue
        seen.add(key)
        raw_alt = str(item.get("alt") or "")
        safe_alt = _normalize_text(redact_text(raw_alt, state_dir=state_dir))[:200] if raw_alt else ""
        entry: dict[str, Any] = {"role": role, "path": rel_path, "alt": safe_alt}
        if is_file:
            entry.update(kind="file", ext=rel_path.rsplit(".", 1)[1])
            cleaned.append(entry)
            continue
        for dim in ("width", "height"):
            val = item.get(dim)
            if isinstance(val, bool) or val is None:
                continue
            try:
                ival = int(val)
            except (TypeError, ValueError):
                continue
            if ival > 0:
                entry[dim] = ival
        cleaned.append(entry)
    return cleaned


def _parse_media_json(raw: Any) -> list[dict[str, Any]]:
    if not raw or not isinstance(raw, str):
        return []
    try:
        parsed = json.loads(raw)
    except Exception:
        return []
    return _sanitize_media_items(parsed)


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    raw_media = row["media_json"]
    return {
        "id": int(row["id"]),
        "chat_id": str(row["chat_id"]),
        "chat_title": str(row["chat_title"]),
        "task_group_id": str(row["task_group_id"]),
        "turn_hash": str(row["turn_hash"]),
        "user_text": str(row["user_text"]),
        "assistant_text": str(row["assistant_text"]),
        "ai_summary": str(row["ai_summary"]),
        "media": _parse_media_json(raw_media),
        "created_ts": float(row["created_ts"]),
    }


def _recent_hash_entries(conn, chat_id: str) -> dict[str, tuple[str, str, float]]:
    rows = conn.execute(
        "SELECT turn_hash,task_group_id,created_ts,user_text,assistant_text FROM chat_turns "
        "WHERE chat_id=? ORDER BY created_ts DESC, id DESC LIMIT 10",
        (chat_id,),
    )
    result: dict[str, tuple[str, str, float]] = {}
    for row in rows:
        gid = str(row["task_group_id"] or "")
        ts = float(row["created_ts"])
        key = compute_turn_hash(row["user_text"], row["assistant_text"], already_redacted=True)
        if not row["assistant_text"]:
            result.setdefault(row["turn_hash"], (row["turn_hash"], gid, ts))
        result.setdefault(key, (row["turn_hash"], gid, ts))
    return result


def _recent_hashes(conn, chat_id: str) -> dict[str, str]:
    return {key: entry[0] for key, entry in _recent_hash_entries(conn, chat_id).items()}


def recent_turn_hashes(state_dir: Path, chat_id: str) -> set[str]:
    db = _db_path(state_dir)
    if not db.exists():
        return set()
    with closing(_reader(db)) as conn:
        return set(_recent_hashes(conn, chat_id))


def recorded_card_turns(state_dir: Path, chat_id: str) -> list[dict[str, str]]:
    """Return chronologically ordered persisted turns for chat_id."""
    db = _db_path(state_dir)
    cid = str(chat_id or "").strip()
    if not cid or not db.exists():
        return []
    with closing(_reader(db)) as conn:
        rows = conn.execute(
            "SELECT task_group_id,turn_id,turn_hash,user_text,assistant_text "
            "FROM chat_turns WHERE chat_id=? ORDER BY created_ts ASC, id ASC",
            (cid,),
        )
        items: list[dict[str, str]] = []
        for row in rows:
            norm = compute_turn_hash(row["user_text"], row["assistant_text"], already_redacted=True)
            items.append({
                "task_group_id": str(row["task_group_id"] or ""),
                "turn_id": str(row["turn_id"] or ""),
                "turn_hash": str(row["turn_hash"] or ""),
                "content_hash": norm,
            })
        return items


def earliest_card_turn_ts(state_dir: Path, chat_id: str, task_group_id: str) -> float | None:
    """Return the earliest created_ts stored for a card, or None if empty."""
    db = _db_path(state_dir)
    cid = str(chat_id or "").strip()
    gid = str(task_group_id or "").strip()
    if not cid or not gid or not db.exists():
        return None
    with closing(_reader(db)) as conn:
        row = conn.execute(
            "SELECT MIN(created_ts) AS ts FROM chat_turns WHERE chat_id=? AND task_group_id=?",
            (cid, gid),
        ).fetchone()
    return float(row["ts"]) if row is not None and row["ts"] is not None else None


def prev_card_latest_ts(state_dir: Path, chat_id: str, task_group_id: str, before_ts: float) -> float | None:
    """Return the latest created_ts of any other card strictly before before_ts."""
    db = _db_path(state_dir)
    cid = str(chat_id or "").strip()
    gid = str(task_group_id or "").strip()
    if not cid or not gid or not db.exists():
        return None
    with closing(_reader(db)) as conn:
        row = conn.execute(
            "SELECT MAX(created_ts) AS ts FROM chat_turns "
            "WHERE chat_id=? AND task_group_id!='' AND task_group_id!=? AND created_ts<?",
            (cid, gid, float(before_ts)),
        ).fetchone()
    return float(row["ts"]) if row is not None and row["ts"] is not None else None


def neighbor_card_ts_bounds(state_dir: Path, chat_id: str, task_group_id: str) -> tuple[float | None, float | None]:
    """Return (prev_max_ts, next_min_ts) for an ops_<seq> card not yet stored in chat_turns."""
    db = _db_path(state_dir)
    cid = str(chat_id or "").strip()
    gid = str(task_group_id or "").strip()
    if not cid or not gid.startswith("ops_") or not gid[4:].isdecimal() or not db.exists():
        return None, None
    seq = int(gid[4:])
    with closing(_reader(db)) as conn:
        prev_row = conn.execute(
            "SELECT MAX(created_ts) AS ts FROM chat_turns "
            "WHERE chat_id=? AND task_group_id GLOB 'ops_[0-9]*' AND CAST(substr(task_group_id,5) AS INTEGER)<?",
            (cid, seq),
        ).fetchone()
        next_row = conn.execute(
            "SELECT MIN(created_ts) AS ts FROM chat_turns "
            "WHERE chat_id=? AND task_group_id GLOB 'ops_[0-9]*' AND CAST(substr(task_group_id,5) AS INTEGER)>?",
            (cid, seq),
        ).fetchone()
    prev_ts = float(prev_row["ts"]) if prev_row is not None and prev_row["ts"] is not None else None
    next_ts = float(next_row["ts"]) if next_row is not None and next_row["ts"] is not None else None
    return prev_ts, next_ts


def pending_turns(state_dir: Path, chat_id: str) -> tuple[int, list[dict[str, Any]]]:
    """Only the unbound suffix may carry forward. Older overflow stays searchable."""
    db = _db_path(state_dir)
    if not db.exists():
        return 0, []
    with closing(_reader(db)) as conn:
        last = conn.execute(
            "SELECT id,created_ts,task_group_id FROM chat_turns "
            "WHERE chat_id=? AND task_group_id!='' ORDER BY created_ts DESC, id DESC LIMIT 1",
            (chat_id,),
        ).fetchone()
        group = last["task_group_id"].removeprefix("ops_") if last else ""
        if last:
            rows = conn.execute(
                "SELECT id,user_text FROM chat_turns WHERE chat_id=? AND task_group_id='' "
                "AND (created_ts>? OR (created_ts=? AND id>?)) ORDER BY created_ts ASC, id ASC",
                (chat_id, last["created_ts"], last["created_ts"], last["id"]),
            )
        else:
            rows = conn.execute(
                "SELECT id,user_text FROM chat_turns WHERE chat_id=? AND task_group_id='' "
                "ORDER BY created_ts ASC, id ASC",
                (chat_id,),
            )
        return int(group) if group.isdecimal() else 0, [dict(row) for row in rows]


def bind_late_groups(state_dir: Path, chat_id: str, pending: list[dict[str, Any]]) -> None:
    matches = [r for r in pending if r.get("task_group_id")]
    if not matches:
        return
    db = _db_path(state_dir)
    with _get_lock(db), closing(_connect(db)) as conn:
        for row in matches:
            group = row["task_group_id"]
            updated = conn.execute(
                "UPDATE chat_turns SET task_group_id=?,turn_id=? WHERE id=? AND chat_id=? AND task_group_id=''",
                (group, row["turn_id"], row["id"], chat_id),
            )
            if updated.rowcount:
                _bind_pending(conn, chat_id, group, row["id"])
        if conn.total_changes:
            bump_revision(conn)
        conn.commit()


def _bind_pending(conn, chat_id: str, group_id: str, own_id: int) -> None:
    # Bind all unbound pure-chat turns after the previous card into this card.
    own = conn.execute("SELECT created_ts FROM chat_turns WHERE id=?", (own_id,)).fetchone()
    if own is None:
        return
    own_ts = own["created_ts"]
    prev = conn.execute("""
        SELECT id, created_ts FROM chat_turns
        WHERE chat_id=? AND task_group_id!='' AND task_group_id!=?
          AND (created_ts<? OR (created_ts=? AND id<?))
        ORDER BY created_ts DESC, id DESC LIMIT 1
    """, (chat_id, group_id, own_ts, own_ts, own_id)).fetchone()
    if prev is None:
        conn.execute("""
            UPDATE chat_turns SET task_group_id=?
            WHERE chat_id=? AND task_group_id=''
              AND (created_ts<? OR (created_ts=? AND id<?))
        """, (group_id, chat_id, own_ts, own_ts, own_id))
    else:
        prev_ts, prev_id = prev["created_ts"], prev["id"]
        conn.execute("""
            UPDATE chat_turns SET task_group_id=?
            WHERE chat_id=? AND task_group_id=''
              AND (created_ts<? OR (created_ts=? AND id<?))
              AND (created_ts>? OR (created_ts=? AND id>?))
        """, (group_id, chat_id, own_ts, own_ts, own_id, prev_ts, prev_ts, prev_id))


def _group_conflicts_with_owner(
    conn: sqlite3.Connection, chat_id: str, group: str, turn_ts: float, owner_gid: str, owner_ts: float,
) -> bool:
    if not group:
        return False
    if owner_gid:
        return owner_gid != group
    if turn_ts < owner_ts:
        return True
    if group.startswith("ops_") and group[4:].isdecimal():
        later = conn.execute(
            "SELECT 1 FROM chat_turns WHERE chat_id=? AND task_group_id GLOB 'ops_[0-9]*' "
            "AND CAST(substr(task_group_id,5) AS INTEGER)>? LIMIT 1",
            (chat_id, int(group[4:])),
        ).fetchone()
        if later is not None:
            return True
    return False


def _resolve_storage_hash(
    conn: sqlite3.Connection,
    chat_id: str,
    item: dict[str, Any],
    redacted_user: str,
    redacted_assistant: str,
    safe_media: list[dict[str, Any]],
    turn_id: str,
    group: str,
    turn_ts: float,
    known_entries: dict[str, tuple[str, str, float]],
) -> str:
    recorded_hash = str(item.get("_storage_hash") or item.get("_recorded_hash") or "").strip()
    if recorded_hash:
        return recorded_hash
    base_hash = compute_turn_hash(redacted_user, redacted_assistant, already_redacted=True)
    if not redacted_assistant and item.get("image_key"):
        base_hash = str(item["image_key"])
    elif not redacted_user and not redacted_assistant:
        base_hash = compute_turn_hash("", " ".join(m["path"] for m in safe_media), already_redacted=True)
    if "@" not in turn_id:
        entry = known_entries.get(base_hash)
        if entry is not None:
            stored_hash, owner_gid, owner_ts = entry
            if not _group_conflicts_with_owner(conn, chat_id, group, turn_ts, owner_gid, owner_ts):
                return stored_hash
            return storage_turn_hash(base_hash, f"{turn_id or 'turn'}@{group}")
        if group:
            row = conn.execute(
                "SELECT task_group_id, created_ts FROM chat_turns WHERE chat_id=? AND turn_hash=? LIMIT 1",
                (chat_id, base_hash),
            ).fetchone()
            if row is not None and _group_conflicts_with_owner(
                conn, chat_id, group, turn_ts, str(row["task_group_id"] or ""), float(row["created_ts"]),
            ):
                return storage_turn_hash(base_hash, f"{turn_id or 'turn'}@{group}")
    return storage_turn_hash(base_hash, turn_id)


def upsert_turns(
    state_dir: Path,
    *,
    chat_id: str,
    chat_title: str = "",
    turns: list[dict[str, Any]],
    task_group_id: str = "",
) -> dict[str, Any]:
    """Redact and idempotently persist chat turns into <state_dir>/chat_transcripts.sqlite3."""
    from .gemini_chat_probe import compute_turn_id

    clean_chat_id = str(chat_id or "").strip()
    total = len(turns) if isinstance(turns, list) else 0
    if not clean_chat_id or total == 0:
        return {"inserted": 0, "skipped": total, "total": total, "inserted_ids": []}

    base = Path(state_dir).resolve()
    db = _db_path(base)
    safe_title = _normalize_text(redact_text(str(chat_title or ""), state_dir=base))
    clean_group_id = str(task_group_id or "").strip()
    inserted = 0
    skipped = 0
    inserted_ids: list[int] = []

    with _get_lock(db), closing(_connect(db)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        known_entries = _recent_hash_entries(conn, clean_chat_id)
        for item in turns:
            if not isinstance(item, dict):
                skipped += 1
                continue
            raw_user = str(item.get("user_text") if "user_text" in item else item.get("user") or "")
            raw_assistant = str(
                item.get("assistant_text") if "assistant_text" in item else item.get("assistant") or ""
            )
            redacted_user = _normalize_text(redact_text(raw_user, state_dir=base))
            redacted_assistant = _normalize_text(redact_text(raw_assistant, state_dir=base))
            safe_media = _sanitize_media_items(item.get("media"), state_dir=base)
            if not redacted_user and not redacted_assistant and not (safe_media or item.get("raw_media")):
                skipped += 1
                continue
            raw_summary = str(item.get("ai_summary") or "")
            safe_summary = _normalize_text(redact_text(raw_summary, state_dir=base)) if raw_summary else ""
            group = str(item.get("task_group_id", clean_group_id) or "").strip()
            turn_id = str(item.get("turn_id") or compute_turn_id(clean_chat_id, raw_user))
            raw_ts = item.get("created_ts")
            try:
                turn_ts = float(raw_ts) if raw_ts is not None and float(raw_ts) > 0 else time.time()
            except (TypeError, ValueError):
                turn_ts = time.time()
            turn_hash = _resolve_storage_hash(
                conn, clean_chat_id, item, redacted_user, redacted_assistant, safe_media,
                turn_id, group, turn_ts, known_entries,
            )
            item["_storage_hash"] = turn_hash
            media_json = json.dumps(safe_media, ensure_ascii=False, separators=(",", ":"))
            cur = conn.execute(
                """
                INSERT INTO chat_turns (
                    chat_id, chat_title, task_group_id, turn_id, turn_hash,
                    user_text, assistant_text, ai_summary, media_json, created_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(chat_id,turn_hash) DO NOTHING
                """,
                (
                    clean_chat_id,
                    safe_title,
                    group,
                    turn_id,
                    turn_hash,
                    redacted_user,
                    redacted_assistant,
                    safe_summary,
                    media_json,
                    turn_ts,
                ),
            )
            if cur.rowcount > 0:
                inserted += 1
                own_id = int(cur.lastrowid)
                inserted_ids.append(own_id)
            else:
                skipped += 1
                if not group and not safe_media:
                    continue
                row = conn.execute("SELECT id,task_group_id,media_json FROM chat_turns WHERE chat_id=? AND turn_hash=?",
                                   (clean_chat_id, turn_hash)).fetchone()
                own_id = row["id"]
                media_json = row["media_json"]
                if safe_media:
                    existing = _parse_media_json(media_json)
                    seen = {(m["role"], m["path"]) for m in existing}
                    existing.extend(m for m in safe_media if (m["role"], m["path"]) not in seen)
                    media_json = json.dumps(existing, ensure_ascii=False, separators=(",", ":"))
                conn.execute("""
                    UPDATE chat_turns SET task_group_id=COALESCE(NULLIF(task_group_id,''),?),
                        turn_id=CASE WHEN task_group_id='' OR (task_group_id=? AND turn_id='')
                                     THEN COALESCE(NULLIF(?,''),turn_id) ELSE turn_id END,
                        media_json=? WHERE id=?
                """, (group, group, turn_id, media_json, own_id))
                if row["task_group_id"]:
                    continue
            if group and item.get("bind_pending"):
                _bind_pending(conn, clean_chat_id, group, own_id)
        bump_revision(conn)
        conn.commit()

    return {"inserted": inserted, "skipped": skipped, "total": total, "inserted_ids": inserted_ids}


def update_turn_summary(state_dir: Path, turn_id: int, ai_summary: str, *, only_empty: bool = False) -> bool:
    """Redact and update ai_summary for a persisted turn id."""
    try:
        clean_id = int(turn_id)
    except (TypeError, ValueError):
        return False
    if clean_id <= 0:
        return False
    base = Path(state_dir).resolve()
    db = _db_path(base)
    if not db.exists():
        return False
    safe_summary = _normalize_text(redact_text(str(ai_summary or ""), state_dir=base))
    with _get_lock(db), closing(_connect(db)) as conn:
        cur = conn.execute(
            "UPDATE chat_turns SET ai_summary = ? WHERE id = ? AND (?=0 OR ai_summary='')",
            (safe_summary, clean_id, only_empty),
        )
        if cur.rowcount:
            bump_revision(conn)
        conn.commit()
        return cur.rowcount > 0


def get_latest_hash(state_dir: Path, chat_id: str) -> str | None:
    """Return the most recently stored turn_hash for chat_id, or None."""
    clean_chat_id = str(chat_id or "").strip()
    if not clean_chat_id:
        return None
    db = _db_path(Path(state_dir))
    if not db.exists():
        return None
    with closing(_reader(db)) as conn:
        row = conn.execute(
            "SELECT turn_hash FROM chat_turns WHERE chat_id = ? ORDER BY created_ts DESC, id DESC LIMIT 1",
            (clean_chat_id,),
        ).fetchone()
    return str(row["turn_hash"]) if row is not None else None


def search_turns(
    state_dir: Path,
    query: str = "",
    *,
    chat_id: str = "",
    task_group_id: str = "",
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Search locally persisted chat turns by keyword, chat_id, or task_group_id."""
    try:
        clamped_limit = max(1, min(30, int(limit)))
    except (TypeError, ValueError):
        clamped_limit = 8

    db = _db_path(Path(state_dir))
    if not db.exists():
        return []

    clauses: list[str] = []
    params: list[Any] = []

    clean_chat_id = str(chat_id or "").strip()
    if clean_chat_id:
        clauses.append("chat_id = ?")
        params.append(clean_chat_id)

    clean_group_id = str(task_group_id or "").strip()
    if clean_group_id:
        clauses.append("task_group_id = ?")
        params.append(clean_group_id)

    clean_query = str(query or "").strip()
    if clean_query:
        pattern = f"%{_escape_like(clean_query)}%"
        clauses.append(
            "(user_text LIKE ? ESCAPE '\\' OR assistant_text LIKE ? ESCAPE '\\' OR chat_title LIKE ? ESCAPE '\\')"
        )
        params.extend([pattern, pattern, pattern])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = (
        "SELECT id, chat_id, chat_title, task_group_id, turn_hash, "
        "user_text, assistant_text, ai_summary, media_json, created_ts "
        f"FROM chat_turns {where_sql} ORDER BY created_ts DESC, id DESC LIMIT ?"
    )
    params.append(clamped_limit)

    with closing(_reader(db)) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_dict(r) for r in rows]


def search_chat_log(state_dir: Path, query: str = "", chat_id: str = "", limit: int = 8) -> dict[str, Any]:
    from .gemini_chat_probe import peek_cached_gemini_chat

    cid = str(chat_id or "").strip()
    if not cid:
        cached = peek_cached_gemini_chat(max_age=30.0) or {}
        cid = str(cached.get("chatId") or "").strip()
    if not cid:
        return {"ok": False, "error": "no_active_chat", "count": 0, "turns": []}
    rows = search_turns(state_dir, query, chat_id=cid, limit=limit)
    fields = ("chat_id", "user_text", "assistant_text", "ai_summary", "created_ts")
    return {"ok": True, "count": len(rows), "turns": [{k: r[k] for k in fields} for r in rows]}


def get_turn(state_dir: Path, turn_id: int) -> dict[str, Any] | None:
    db = _db_path(state_dir)
    if not db.exists():
        return None
    with closing(_reader(db)) as conn:
        row = conn.execute("SELECT * FROM chat_turns WHERE id=?", (turn_id,)).fetchone()
    return _row_to_dict(row) if row else None


def list_turns_for_group(state_dir: Path, task_group_id: str) -> list[dict[str, Any]]:
    return list_turns_for_card(state_dir, task_group_id=task_group_id)


def list_turns_for_card(state_dir: Path, *, task_group_id: str, chat_id: str = "") -> list[dict[str, Any]]:
    db = _db_path(state_dir)
    group = str(task_group_id or "").strip()
    cid = str(chat_id or "").strip()
    if not group or not db.exists():
        return []
    with closing(_reader(db)) as conn:
        rows = conn.execute(
            "SELECT * FROM chat_turns WHERE task_group_id=? AND (?='' OR chat_id=?) ORDER BY created_ts ASC, id ASC",
            (group, cid, cid),
        ).fetchall()
    return [_row_to_dict(row) for row in rows]
