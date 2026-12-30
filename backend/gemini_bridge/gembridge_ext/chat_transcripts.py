"""Persistent local SQLite storage facade, media writers, and read-only search for host chat transcripts."""
from __future__ import annotations

from contextlib import closing
import hashlib
import os
from pathlib import Path
import tempfile
import threading
from typing import Any

from .chat_sync_store import (
    bump_revision,
    get_card_sync_state as get_card_sync_state,
    get_chat_revision as get_chat_revision,
    list_card_sync_states as list_card_sync_states,
)
from .chat_turn_store import (
    _ATTACHMENT_REL_RE as _ATTACHMENT_REL_RE,
    _DB_FILENAME as _DB_FILENAME,
    _MEDIA_REL_RE as _MEDIA_REL_RE,
    _connect as _connect,
    _db_path as _db_path,
    _escape_like,
    _get_lock as _get_lock,
    _normalize_text,
    _parse_media_json as _parse_media_json,
    _reader as _reader,
    _row_to_dict,
    _sanitize_media_items as _sanitize_media_items,
    _table_exists,
    attach_card_to_recorded_rid as attach_card_to_recorded_rid,
    compute_turn_hash as compute_turn_hash,
    list_turns_for_card as list_turns_for_card,
    sync_card_turn_members as sync_card_turn_members,
    upsert_turns as upsert_turns,
)
from .redactor import redact_text

_MEDIA_DIRNAME = "chat_media"
_MAX_MEDIA_BYTES = 2_000_000
_MAX_FILE_BYTES = 10_000_000
_ALLOWED_FILE_EXTS = frozenset({
    "html", "md", "txt", "json", "csv", "css", "svg", "pdf", "docx", "xlsx", "pptx", "py", "js", "ts",
})
_ALLOWED_MEDIA_EXTS = frozenset({"webp", "png", "jpg", "jpeg"})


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


def search_chat_log(state_dir: Path, query: str = "", chat_id: str = "", limit: int = 8) -> dict[str, Any]:
    from .gemini_chat_probe import peek_cached_gemini_chat

    cid = str(chat_id or "").strip()
    if not cid:
        cached = peek_cached_gemini_chat(max_age=30.0) or {}
        cid = str(cached.get("chatId") or "").strip()
    if not cid:
        return {"ok": False, "error": "no_active_chat", "count": 0, "turns": []}
    try:
        rows = search_turns(state_dir, query, chat_id=cid, limit=limit)
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "count": 0, "turns": []}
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


def recent_turn_rids(state_dir: Path, chat_id: str, *, limit: int = 20) -> set[str]:
    db = _db_path(state_dir)
    cid = str(chat_id or "").strip()
    if not cid or not db.exists():
        return set()
    with closing(_reader(db)) as conn:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(chat_turns)")}
        if "rid" not in cols:
            return set()
        rows = conn.execute(
            "SELECT rid FROM chat_turns WHERE chat_id=? AND rid!='' ORDER BY created_ts DESC, id DESC LIMIT ?",
            (cid, max(1, int(limit))),
        )
        return {str(r["rid"]) for r in rows if r["rid"]}


def recent_turn_hashes(state_dir: Path, chat_id: str) -> set[str]:
    db = _db_path(state_dir)
    cid = str(chat_id or "").strip()
    if not cid or not db.exists():
        return set()
    with closing(_reader(db)) as conn:
        rows = conn.execute(
            "SELECT turn_hash, user_text, assistant_text FROM chat_turns "
            "WHERE chat_id=? ORDER BY created_ts DESC, id DESC LIMIT 10",
            (cid,),
        )
        out: set[str] = set()
        for row in rows:
            out.add(compute_turn_hash(row["user_text"], row["assistant_text"], already_redacted=True))
            if not row["assistant_text"]:
                out.add(str(row["turn_hash"]))
        return out


def recorded_card_turns(state_dir: Path, chat_id: str) -> list[dict[str, Any]]:
    """Return chronologically ordered persisted turns for chat_id, including card_turn_members links."""
    db = _db_path(state_dir)
    cid = str(chat_id or "").strip()
    if not cid or not db.exists():
        return []
    with closing(_reader(db)) as conn:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(chat_turns)")}
        rid_sel = "rid" if "rid" in cols else "'' AS rid"
        members_by_row: dict[int, list[str]] = {}
        if _table_exists(conn, "card_turn_members"):
            for mrow in conn.execute(
                "SELECT turn_row_id, card_id FROM card_turn_members WHERE chat_id=?", (cid,)
            ):
                members_by_row.setdefault(int(mrow["turn_row_id"]), []).append(str(mrow["card_id"]))
        rows = conn.execute(
            f"SELECT id, task_group_id, turn_id, {rid_sel}, turn_hash, user_text, assistant_text "  # noqa: S608
            "FROM chat_turns WHERE chat_id=? ORDER BY created_ts ASC, id ASC",
            (cid,),
        )
        items: list[dict[str, Any]] = []
        for row in rows:
            norm = compute_turn_hash(row["user_text"], row["assistant_text"], already_redacted=True)
            row_id = int(row["id"])
            items.append({
                "id": str(row_id),
                "task_group_id": str(row["task_group_id"] or ""),
                "member_cards": members_by_row.get(row_id, []),
                "turn_id": str(row["turn_id"] or ""),
                "rid": str(row["rid"] or ""),
                "turn_hash": str(row["turn_hash"] or ""),
                "content_hash": norm,
            })
        return items


def earliest_card_turn_ts(state_dir: Path, chat_id: str, task_group_id: str) -> float | None:
    db = _db_path(state_dir)
    cid = str(chat_id or "").strip()
    gid = str(task_group_id or "").strip()
    if not cid or not gid or not db.exists():
        return None
    with closing(_reader(db)) as conn:
        ts_vals: list[float] = []
        row = conn.execute(
            "SELECT MIN(created_ts) AS ts FROM chat_turns WHERE chat_id=? AND task_group_id=?",
            (cid, gid),
        ).fetchone()
        if row is not None and row["ts"] is not None:
            ts_vals.append(float(row["ts"]))
        if _table_exists(conn, "card_turn_members"):
            mrow = conn.execute(
                "SELECT MIN(t.created_ts) AS ts FROM card_turn_members m "
                "JOIN chat_turns t ON t.id = m.turn_row_id WHERE m.chat_id=? AND m.card_id=?",
                (cid, gid),
            ).fetchone()
            if mrow is not None and mrow["ts"] is not None:
                ts_vals.append(float(mrow["ts"]))
    return min(ts_vals) if ts_vals else None


def prev_card_latest_ts(state_dir: Path, chat_id: str, task_group_id: str, before_ts: float) -> float | None:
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
        tokens = list(dict.fromkeys(clean_query.split()))
        if len(tokens) > 8:
            raise ValueError("too_many_terms")
        for token in tokens:
            pattern = f"%{_escape_like(token)}%"
            clauses.append(
                "(user_text LIKE ? ESCAPE '\\' OR assistant_text LIKE ? ESCAPE '\\' "
                "OR ai_summary LIKE ? ESCAPE '\\' OR chat_title LIKE ? ESCAPE '\\')"
            )
            params.extend([pattern, pattern, pattern, pattern])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with closing(_reader(db)) as conn:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(chat_turns)")}
        rid_sel = "rid" if "rid" in cols else "'' AS rid"
        sql = (
            f"SELECT id, chat_id, chat_title, task_group_id, {rid_sel}, turn_hash, "  # noqa: S608
            "user_text, assistant_text, ai_summary, media_json, created_ts "
            f"FROM chat_turns {where_sql} ORDER BY created_ts DESC, id DESC LIMIT ?"
        )
        params.append(clamped_limit)
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_dict(r) for r in rows]
