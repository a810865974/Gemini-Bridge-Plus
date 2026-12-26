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
_SYNC_STATUS_GUARD = threading.Lock()
_SYNC_STATUS_BY_DIR: dict[str, dict[str, Any]] = {}
_SYNC_ACTIVE_TTL_SEC = 20.0
_SYNC_ERROR_TTL_SEC = 120.0
_VALID_SYNC_STATUSES = frozenset({"syncing", "done", "error", "idle"})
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
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='chat_turns'").fetchone():
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA_SQL)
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


def _recent_hashes(conn, chat_id: str) -> dict[str, str]:
    rows = conn.execute(
        "SELECT turn_hash,user_text,assistant_text FROM chat_turns WHERE chat_id=? ORDER BY id DESC LIMIT 10",
        (chat_id,),
    )
    result = {}
    for row in rows:
        key = compute_turn_hash(row["user_text"], row["assistant_text"], already_redacted=True)
        if not row["assistant_text"]:
            result.setdefault(row["turn_hash"], row["turn_hash"])
        result.setdefault(key, row["turn_hash"])
    return result


def recent_turn_hashes(state_dir: Path, chat_id: str) -> set[str]:
    db = _db_path(state_dir)
    if not db.exists():
        return set()
    with closing(_reader(db)) as conn:
        return set(_recent_hashes(conn, chat_id))


def pending_turns(state_dir: Path, chat_id: str) -> tuple[int, list[dict[str, Any]]]:
    """Only the unbound suffix may carry forward. Older overflow stays searchable."""
    db = _db_path(state_dir)
    if not db.exists():
        return 0, []
    with closing(_reader(db)) as conn:
        last = conn.execute(
            "SELECT id,task_group_id FROM chat_turns WHERE chat_id=? AND task_group_id!='' ORDER BY id DESC LIMIT 1",
            (chat_id,),
        ).fetchone()
        group = last["task_group_id"].removeprefix("ops_") if last else ""
        rows = conn.execute(
            "SELECT id,user_text FROM chat_turns WHERE chat_id=? AND task_group_id='' AND id>? ORDER BY id",
            (chat_id, last["id"] if last else 0),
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
                "UPDATE chat_turns SET task_group_id=? WHERE id=? AND chat_id=? AND task_group_id=''",
                (group, row["id"], chat_id),
            )
            if updated.rowcount:
                _bind_pending(conn, chat_id, group, row["id"])
        conn.commit()


def _bind_pending(conn, chat_id: str, group_id: str, own_id: int) -> None:
    # Never reach across a prior card, including when more than five turns were pending.
    conn.execute("""
        UPDATE chat_turns SET task_group_id=? WHERE id IN (
            SELECT id FROM chat_turns WHERE chat_id=? AND task_group_id='' AND id<?
            AND id>COALESCE((SELECT MAX(id) FROM chat_turns
                WHERE chat_id=? AND task_group_id!='' AND id<?),0)
            ORDER BY id DESC LIMIT 5
        )
    """, (group_id, chat_id, own_id, chat_id, own_id))


def upsert_turns(
    state_dir: Path,
    *,
    chat_id: str,
    chat_title: str = "",
    turns: list[dict[str, Any]],
    task_group_id: str = "",
) -> dict[str, Any]:
    """Redact and idempotently persist chat turns into <state_dir>/chat_transcripts.sqlite3."""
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
        known = _recent_hashes(conn, clean_chat_id)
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
            turn_hash = compute_turn_hash(redacted_user, redacted_assistant, already_redacted=True)
            raw_summary = str(item.get("ai_summary") or "")
            safe_summary = _normalize_text(redact_text(raw_summary, state_dir=base)) if raw_summary else ""
            group = str(item.get("task_group_id", clean_group_id) or "").strip()
            if not redacted_assistant and item.get("image_key"):
                turn_hash = str(item["image_key"])
            elif not redacted_user and not redacted_assistant:
                turn_hash = compute_turn_hash("", " ".join(m["path"] for m in safe_media), already_redacted=True)
            else:
                turn_hash = known.get(turn_hash, turn_hash)
            raw_ts = item.get("created_ts")
            try:
                turn_ts = float(raw_ts) if raw_ts is not None and float(raw_ts) > 0 else time.time()
            except (TypeError, ValueError):
                turn_ts = time.time()
            media_json = json.dumps(safe_media, ensure_ascii=False, separators=(",", ":"))
            cur = conn.execute(
                """
                INSERT INTO chat_turns (
                    chat_id, chat_title, task_group_id, turn_hash,
                    user_text, assistant_text, ai_summary, media_json, created_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(chat_id,turn_hash) DO NOTHING
                """,
                (
                    clean_chat_id,
                    safe_title,
                    group,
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
                        media_json=? WHERE id=?
                """, (group, media_json, own_id))
                if row["task_group_id"]:
                    continue
            if group and item.get("bind_pending"):
                _bind_pending(conn, clean_chat_id, group, own_id)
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
            "SELECT turn_hash FROM chat_turns WHERE chat_id = ? ORDER BY id DESC LIMIT 1",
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
        f"FROM chat_turns {where_sql} ORDER BY id DESC LIMIT ?"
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


def record_sync_status(
    state_dir: Path,
    *,
    status: str,
    task_group_id: str = "",
    chat_id: str = "",
    reason: str = "",
) -> None:
    """Record the latest in-memory host chat sync status for state_dir."""
    clean_status = str(status or "").strip().lower()
    if clean_status not in _VALID_SYNC_STATUSES:
        clean_status = "idle"
    key = str(Path(state_dir).resolve())
    entry = {
        "status": clean_status,
        "reason": redact_text(str(reason or ""), state_dir=state_dir)[:160],
        "taskGroupId": str(task_group_id or "").strip(),
        "chatId": str(chat_id or "").strip(),
        "ts": time.time(),
    }
    with _SYNC_STATUS_GUARD:
        _SYNC_STATUS_BY_DIR[key] = entry


def get_sync_status(
    state_dir: Path,
    *,
    task_group_id: str = "",
    chat_id: str = "",
) -> dict[str, Any]:
    """Return the latest in-memory host chat sync status for state_dir/card."""
    key = str(Path(state_dir).resolve())
    with _SYNC_STATUS_GUARD:
        entry = dict(_SYNC_STATUS_BY_DIR.get(key) or {})
    q_group = str(task_group_id or "").strip()
    q_chat = str(chat_id or "").strip()
    if not entry:
        return {"status": "idle", "reason": "", "taskGroupId": "", "chatId": "", "ts": 0.0}
    age = max(0.0, time.time() - float(entry.get("ts") or 0.0))
    status = str(entry.get("status") or "idle")
    if age > (_SYNC_ACTIVE_TTL_SEC if status == "syncing" else _SYNC_ERROR_TTL_SEC):
        return {"status": "idle", "reason": "", "taskGroupId": "", "chatId": "", "ts": 0.0}

    rec_group = str(entry.get("taskGroupId") or "").strip()
    rec_chat = str(entry.get("chatId") or "").strip()
    if ((q_group and rec_group and q_group != rec_group) or
            (q_chat and rec_chat and q_chat != rec_chat) or
            ((q_group or q_chat) and not (rec_group or rec_chat))):
        return {"status": "idle", "reason": "", "taskGroupId": "", "chatId": "", "ts": 0.0}
    return entry
