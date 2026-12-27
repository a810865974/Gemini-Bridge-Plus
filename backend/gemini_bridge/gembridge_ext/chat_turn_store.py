"""Native (chat_id, rid) SQLite turn storage, migrations, and card_turn_members display batches."""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any

from .chat_dom_identity import normalize_rid
from .redactor import redact_text

_DB_FILENAME = "chat_transcripts.sqlite3"
_ATTACHMENT_REL_RE = re.compile(
    r"^chat_media/[0-9a-f]{32}\.(?:webp|png|jpe?g|html|md|txt|json|csv|css|svg|pdf|docx|xlsx|pptx|py|js|ts)$"
)
_MEDIA_REL_RE = re.compile(r"^chat_media/[0-9a-f]{32}\.(?:webp|png|jpe?g)$")
_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.Lock] = {}

_NEWLINE_RE = re.compile(r"\r\n?")
_HASH_MENTION_RE = re.compile(
    r"^(?:\s*@?(?:ArcPilot|LocalPilot|Gemini\s+Bridge(?:\s+Plus)?)(?=$|[\s,，:：、\u4e00-\u9fff])[\s,，:：、]*)+",
    re.IGNORECASE,
)

_CHAT_TURNS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS chat_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL,
    chat_title TEXT NOT NULL DEFAULT '', task_group_id TEXT NOT NULL DEFAULT '',
    turn_id TEXT NOT NULL DEFAULT '', rid TEXT NOT NULL DEFAULT '',
    turn_hash TEXT NOT NULL, user_text TEXT NOT NULL, assistant_text TEXT NOT NULL,
    ai_summary TEXT NOT NULL DEFAULT '', media_json TEXT NOT NULL DEFAULT '[]',
    created_ts REAL NOT NULL, content_updated_ts REAL NOT NULL DEFAULT 0,
    response_id TEXT NOT NULL DEFAULT '', order_verified INTEGER NOT NULL DEFAULT 1
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_chat_turns_chat_rid ON chat_turns(chat_id, rid) WHERE rid != '';
CREATE UNIQUE INDEX IF NOT EXISTS idx_chat_turns_legacy_hash ON chat_turns(chat_id, turn_hash) WHERE rid = '';
CREATE INDEX IF NOT EXISTS idx_chat_turns_chat_hash ON chat_turns(chat_id, turn_hash);
CREATE INDEX IF NOT EXISTS idx_chat_turns_chat_id_desc ON chat_turns(chat_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_chat_turns_group_id_asc ON chat_turns(task_group_id, id ASC);
CREATE INDEX IF NOT EXISTS idx_chat_turns_chat_ts_id ON chat_turns(chat_id, created_ts DESC, id DESC);
CREATE TABLE IF NOT EXISTS card_turn_members (
    chat_id TEXT NOT NULL, card_id TEXT NOT NULL, turn_row_id INTEGER NOT NULL,
    rid TEXT NOT NULL DEFAULT '', seq_order INTEGER NOT NULL,
    PRIMARY KEY(chat_id, card_id, turn_row_id)
);
CREATE INDEX IF NOT EXISTS idx_card_turn_members_card_seq ON card_turn_members(chat_id, card_id, seq_order ASC, turn_row_id ASC);
"""


def _db_path(state_dir: Path) -> Path:
    return Path(state_dir).resolve() / _DB_FILENAME


def _get_lock(db_path: Path) -> threading.Lock:
    with _LOCKS_GUARD:
        return _PATH_LOCKS.setdefault(str(db_path), threading.Lock())


def _reader(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=1.0)
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1", (name,)
    ).fetchone() is not None


def _chat_turns_needs_rebuild(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='chat_turns'").fetchone()
    return row is not None and "UNIQUE" in str(row["sql"] or "").upper()


def _rebuild_chat_turns_table(conn: sqlite3.Connection) -> None:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(chat_turns)")}
    turn_id_expr = "turn_id" if "turn_id" in cols else "''"
    rid_expr = "rid" if "rid" in cols else "''"
    cts_expr = "content_updated_ts" if "content_updated_ts" in cols else "0"
    resp_expr = "response_id" if "response_id" in cols else "''"
    ov_expr = "order_verified" if "order_verified" in cols else "1"
    conn.execute("""
        CREATE TABLE chat_turns__new (
            id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL,
            chat_title TEXT NOT NULL DEFAULT '', task_group_id TEXT NOT NULL DEFAULT '',
            turn_id TEXT NOT NULL DEFAULT '', rid TEXT NOT NULL DEFAULT '',
            turn_hash TEXT NOT NULL, user_text TEXT NOT NULL, assistant_text TEXT NOT NULL,
            ai_summary TEXT NOT NULL DEFAULT '', media_json TEXT NOT NULL DEFAULT '[]',
            created_ts REAL NOT NULL, content_updated_ts REAL NOT NULL DEFAULT 0,
            response_id TEXT NOT NULL DEFAULT '', order_verified INTEGER NOT NULL DEFAULT 1
        )
    """)
    conn.execute(f"""
        INSERT INTO chat_turns__new (
            id, chat_id, chat_title, task_group_id, turn_id, rid, turn_hash,
            user_text, assistant_text, ai_summary, media_json, created_ts, content_updated_ts, response_id, order_verified
        )
        SELECT id, chat_id, chat_title, task_group_id, {turn_id_expr}, {rid_expr}, turn_hash,
               user_text, assistant_text, ai_summary, media_json, created_ts, {cts_expr}, {resp_expr}, {ov_expr}
        FROM chat_turns
    """)  # noqa: S608
    conn.execute("DROP TABLE chat_turns")
    conn.execute("ALTER TABLE chat_turns__new RENAME TO chat_turns")


def _migrate_existing_schema(conn: sqlite3.Connection) -> None:
    from .chat_sync_store import SCHEMA_SQL as sync_schema_sql
    from .chat_turn_jobs import TURN_JOBS_SCHEMA_SQL

    needs_rebuild = _chat_turns_needs_rebuild(conn)
    turn_cols = {r["name"] for r in conn.execute("PRAGMA table_info(chat_turns)")}
    sync_cols = {r["name"] for r in conn.execute("PRAGMA table_info(card_sync)")}
    missing_turns = [
        f"ALTER TABLE chat_turns ADD COLUMN {col} {ddl}"
        for col, ddl in (
            ("turn_id", "TEXT NOT NULL DEFAULT ''"),
            ("rid", "TEXT NOT NULL DEFAULT ''"),
            ("content_updated_ts", "REAL NOT NULL DEFAULT 0"),
            ("response_id", "TEXT NOT NULL DEFAULT ''"),
            ("order_verified", "INTEGER NOT NULL DEFAULT 1"),
        )
        if col not in turn_cols
    ]
    missing_sync = [
        f"ALTER TABLE card_sync ADD COLUMN {col} INTEGER NOT NULL DEFAULT 0"
        for col in ("has_more_history", "load_older")
        if col not in sync_cols
    ]
    if "pending_attachments" not in sync_cols:
        missing_sync.append("ALTER TABLE card_sync ADD COLUMN pending_attachments TEXT NOT NULL DEFAULT ''")
    need_members = not _table_exists(conn, "card_turn_members")
    need_jobs = not _table_exists(conn, "turn_sync_jobs")
    idx_names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    need_idx = not {"idx_chat_turns_chat_rid", "idx_chat_turns_chat_ts_id"}.issubset(idx_names)

    if not (needs_rebuild or missing_turns or missing_sync or need_members or need_jobs or need_idx):
        return

    conn.execute("BEGIN IMMEDIATE")
    if needs_rebuild:
        _rebuild_chat_turns_table(conn)
    else:
        for stmt in missing_turns:
            conn.execute(stmt)
    for stmt in missing_sync:
        conn.execute(stmt)
    for sql_block in (_CHAT_TURNS_SCHEMA_SQL, sync_schema_sql, TURN_JOBS_SCHEMA_SQL):
        for stmt in sql_block.split(";"):
            clean = stmt.strip()
            if clean:
                conn.execute(clean)
    conn.commit()


def _connect(db_path: Path) -> sqlite3.Connection:
    from .chat_sync_store import SCHEMA_SQL as sync_schema_sql
    from .chat_turn_jobs import TURN_JOBS_SCHEMA_SQL

    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=2.0)
    try:
        conn.row_factory = sqlite3.Row
        if not _table_exists(conn, "card_sync"):
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(
                "BEGIN IMMEDIATE;\n" + _CHAT_TURNS_SCHEMA_SQL + sync_schema_sql + TURN_JOBS_SCHEMA_SQL
            )
            conn.commit()
        else:
            _migrate_existing_schema(conn)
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
        rel_path = str(item.get("path") or "") if is_file else str(item.get("path") or "").strip()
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
            if not isinstance(val, bool) and val is not None:
                try:
                    if (ival := int(val)) > 0:
                        entry[dim] = ival
                except (TypeError, ValueError):
                    pass
        cleaned.append(entry)
    return cleaned


def _parse_media_json(raw: Any) -> list[dict[str, Any]]:
    if not raw or not isinstance(raw, str):
        return []
    try:
        return _sanitize_media_items(json.loads(raw))
    except Exception:
        return []


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    keys = set(row.keys())
    return {
        "id": int(row["id"]), "chat_id": str(row["chat_id"]), "chat_title": str(row["chat_title"]),
        "task_group_id": str(row["task_group_id"]), "rid": str(row["rid"]) if "rid" in keys else "",
        "turn_hash": str(row["turn_hash"]), "user_text": str(row["user_text"]),
        "assistant_text": str(row["assistant_text"]), "ai_summary": str(row["ai_summary"]),
        "media": _parse_media_json(row["media_json"]), "created_ts": float(row["created_ts"]),
    }


def _merge_media_json(
    existing_json: str, safe_media: list[dict[str, Any]], *, replace_assistant: bool = False,
) -> str:
    if not replace_assistant and not safe_media:
        return existing_json
    existing = _parse_media_json(existing_json)
    if replace_assistant:
        existing = [m for m in existing if str(m.get("role") or "").lower() == "user"]
    seen = {(m["role"], m["path"]) for m in existing}
    existing.extend(m for m in safe_media if (m["role"], m["path"]) not in seen)
    return json.dumps(existing, ensure_ascii=False, separators=(",", ":"))


def _legacy_recent_hashes(conn: sqlite3.Connection, chat_id: str) -> dict[str, str]:
    rows = conn.execute(
        "SELECT turn_hash, user_text, assistant_text FROM chat_turns "
        "WHERE chat_id=? AND rid='' ORDER BY created_ts DESC, id DESC LIMIT 10",
        (chat_id,),
    )
    out: dict[str, str] = {}
    for row in rows:
        key = compute_turn_hash(row["user_text"], row["assistant_text"], already_redacted=True)
        if not row["assistant_text"]:
            out.setdefault(row["turn_hash"], row["turn_hash"])
        out.setdefault(key, row["turn_hash"])
    return out


def _resolve_turn_content(
    old_user: str, old_asst: str, old_content_ts: float, old_resp_id: str, old_summary: str,
    redacted_user: str, redacted_assistant: str, safe_summary: str,
    sampled_ts: float, incoming_resp_id: str, is_streaming: bool, explicit_refresh: bool,
) -> tuple[str, str, str, float, str, bool, bool]:
    is_stale = bool(old_content_ts > 0.0 and sampled_ts > 0.0 and sampled_ts < old_content_ts)
    reject_incoming = bool(
        is_streaming and old_resp_id and incoming_resp_id and old_resp_id != incoming_resp_id
    )
    if is_stale or reject_incoming:
        return old_user, old_asst, old_summary, old_content_ts, old_resp_id, False, True
    candidate_switched = bool(
        not is_streaming and old_resp_id and incoming_resp_id and old_resp_id != incoming_resp_id
    )
    if not candidate_switched and not redacted_assistant:
        final_asst = old_asst
    elif candidate_switched or not old_asst:
        final_asst = redacted_assistant
    elif is_streaming:
        can_grow = sampled_ts >= old_content_ts and len(redacted_assistant) > len(old_asst)
        final_asst = redacted_assistant if can_grow else old_asst
    else:
        final_asst = redacted_assistant
    if not redacted_user:
        final_user = old_user
    elif is_streaming:
        can_u = not old_user or (sampled_ts >= old_content_ts and len(redacted_user) > len(old_user))
        final_user = redacted_user if can_u else old_user
    else:
        can_u = not old_user or len(redacted_user) > len(old_user) or explicit_refresh
        final_user = redacted_user if can_u else old_user
    asst_changed = final_asst != old_asst
    resp_changed = bool(not is_streaming and incoming_resp_id and incoming_resp_id != old_resp_id)
    final_summary = safe_summary or ("" if (candidate_switched or asst_changed or resp_changed) else old_summary)
    final_resp_id = incoming_resp_id if (not is_streaming and incoming_resp_id) else old_resp_id
    should_bump_ts = sampled_ts > 0.0 and (
        candidate_switched or asst_changed or resp_changed or (not old_asst and final_asst)
        or (not is_streaming and sampled_ts > old_content_ts and bool(final_asst or final_resp_id))
    )
    final_content_ts = max(old_content_ts, sampled_ts) if should_bump_ts else old_content_ts
    return final_user, final_asst, final_summary, final_content_ts, final_resp_id, candidate_switched, False


def _upsert_single_turn(
    conn: sqlite3.Connection, *, chat_id: str, chat_title: str, group: str, turn_id: str, rid: str,
    turn_hash: str, redacted_user: str, redacted_assistant: str, safe_summary: str,
    safe_media: list[dict[str, Any]], turn_ts: float, sampled_ts: float, incoming_resp_id: str,
    is_streaming: bool, explicit_refresh: bool, order_verified: int, legacy_hashes: dict[str, str],
) -> tuple[int, bool, str]:
    media_json = json.dumps(safe_media, ensure_ascii=False, separators=(",", ":"))
    if rid:
        row = conn.execute(
            "SELECT id, task_group_id, turn_id, turn_hash, user_text, assistant_text, ai_summary, "
            "media_json, content_updated_ts, response_id FROM chat_turns WHERE chat_id=? AND rid=?",
            (chat_id, rid),
        ).fetchone()
        if row is None:
            init_cts = sampled_ts if (redacted_assistant or incoming_resp_id or safe_media) else 0.0
            cur = conn.execute(
                "INSERT INTO chat_turns (chat_id, chat_title, task_group_id, turn_id, rid, turn_hash, "
                "user_text, assistant_text, ai_summary, media_json, created_ts, content_updated_ts, "
                "response_id, order_verified) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    chat_id, chat_title, group, turn_id or rid, rid, turn_hash,
                    redacted_user, redacted_assistant, safe_summary, media_json, turn_ts,
                    init_cts, incoming_resp_id, order_verified,
                ),
            )
            return int(cur.lastrowid), True, turn_hash
        own_id = int(row["id"])
        old_user, old_asst = str(row["user_text"] or ""), str(row["assistant_text"] or "")
        final_user, final_asst, final_summary, final_cts, final_resp_id, switched, keep_existing = _resolve_turn_content(
            old_user, old_asst, float(row["content_updated_ts"] or 0.0), str(row["response_id"] or ""),
            str(row["ai_summary"] or ""), redacted_user, redacted_assistant, safe_summary,
            sampled_ts, incoming_resp_id, is_streaming, explicit_refresh,
        )
        if (final_user != old_user or final_asst != old_asst) and (final_user or final_asst):
            final_hash = compute_turn_hash(final_user, final_asst, already_redacted=True)
        elif switched and not final_user and not final_asst:
            final_hash = turn_hash
        else:
            final_hash = str(row["turn_hash"] or "") or turn_hash
        merged_media = row["media_json"] if keep_existing else _merge_media_json(
            row["media_json"], safe_media, replace_assistant=switched,
        )
        conn.execute(
            "UPDATE chat_turns SET task_group_id = COALESCE(NULLIF(task_group_id, ''), ?), "
            "turn_id = COALESCE(NULLIF(turn_id, ''), ?), turn_hash = ?, user_text = ?, assistant_text = ?, "
            "ai_summary = ?, media_json = ?, content_updated_ts = ?, response_id = ?, "
            "order_verified = MIN(order_verified, ?) WHERE id = ?",
            (group, turn_id or rid, final_hash, final_user, final_asst, final_summary,
             merged_media, final_cts, final_resp_id, 1 if keep_existing else order_verified, own_id),
        )
        return own_id, False, final_hash

    resolved_hash = legacy_hashes.get(turn_hash, turn_hash)
    row = conn.execute(
        "SELECT id, task_group_id, turn_id, media_json FROM chat_turns WHERE chat_id=? AND rid='' AND turn_hash=?",
        (chat_id, resolved_hash),
    ).fetchone()
    if row is None:
        cur = conn.execute(
            "INSERT INTO chat_turns (chat_id, chat_title, task_group_id, turn_id, rid, turn_hash, "
            "user_text, assistant_text, ai_summary, media_json, created_ts, content_updated_ts, "
            "response_id, order_verified) VALUES (?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                chat_id, chat_title, group, turn_id, resolved_hash, redacted_user, redacted_assistant,
                safe_summary, media_json, turn_ts, sampled_ts if redacted_assistant else 0.0,
                incoming_resp_id, order_verified,
            ),
        )
        legacy_hashes.setdefault(turn_hash, resolved_hash)
        return int(cur.lastrowid), True, resolved_hash
    own_id = int(row["id"])
    merged_media = _merge_media_json(row["media_json"], safe_media)
    conn.execute(
        "UPDATE chat_turns SET task_group_id = COALESCE(NULLIF(task_group_id, ''), ?), "
        "turn_id = CASE WHEN task_group_id = '' OR (task_group_id = ? AND turn_id = '') "
        "THEN COALESCE(NULLIF(?, ''), turn_id) ELSE turn_id END, media_json = ?, "
        "order_verified = MIN(order_verified, ?) WHERE id = ?",
        (group, group, turn_id, merged_media, order_verified, own_id),
    )
    return own_id, False, resolved_hash


def _apply_verified_dom_order(
    conn: sqlite3.Connection, chat_id: str, verified_dom_order: list[str] | tuple[str, ...],
) -> None:
    v_order = list(dict.fromkeys(
        nr for raw in verified_dom_order if (nr := normalize_rid(raw, chat_id=chat_id))
    ))
    if not v_order:
        return
    unverified_rids = {
        str(r["rid"] or "")
        for r in conn.execute("SELECT rid FROM chat_turns WHERE chat_id=? AND order_verified=0", (chat_id,)).fetchall()
    }
    if not unverified_rids or not unverified_rids.issubset(set(v_order)):
        return
    placeholders = ",".join("?" for _ in v_order)
    rows = conn.execute(
        f"SELECT id, rid, created_ts FROM chat_turns WHERE chat_id=? AND rid IN ({placeholders})",  # noqa: S608
        (chat_id, *v_order),
    ).fetchall()
    by_rid = {str(r["rid"]): (int(r["id"]), float(r["created_ts"])) for r in rows}
    present = [r for r in v_order if r in by_rid]
    if not present:
        return
    ph = ",".join("?" for _ in present)
    sorted_ts = sorted(by_rid[r][1] for r in present)
    min_ts, max_ts = sorted_ts[0], sorted_ts[-1]
    if conn.execute(
        f"SELECT 1 FROM chat_turns WHERE chat_id=? AND rid NOT IN ({ph}) AND created_ts>=? AND created_ts<=? LIMIT 1",  # noqa: S608
        (chat_id, *present, min_ts, max_ts),
    ).fetchone() is not None:
        return
    if len(set(sorted_ts)) == len(sorted_ts):
        new_ts = sorted_ts
    else:
        nxt = conn.execute(
            f"SELECT MIN(created_ts) FROM chat_turns WHERE chat_id=? AND rid NOT IN ({ph}) AND created_ts>?",  # noqa: S608
            (chat_id, *present, max_ts),
        ).fetchone()
        next_ext = float(nxt[0]) if (nxt and nxt[0] is not None) else None
        step = 0.001 if next_ext is None else min(0.001, (next_ext - min_ts) / (len(present) + 1))
        new_ts = [min_ts + idx * step for idx in range(len(present))] if step > 0.0 else []
        if not new_ts or any(new_ts[i] >= new_ts[i + 1] for i in range(len(new_ts) - 1)) or (next_ext is not None and new_ts[-1] >= next_ext):
            return
    conn.executemany(
        "UPDATE chat_turns SET created_ts=?, order_verified=1 WHERE id=?",
        [(new_ts[idx], by_rid[r][0]) for idx, r in enumerate(present)],
    )


def _positive_float(raw: Any, default: float) -> float:
    try:
        val = float(raw) if raw is not None else 0.0
    except (TypeError, ValueError):
        return default
    return val if val > 0.0 else default


def upsert_turns(
    state_dir: Path,
    *,
    chat_id: str,
    chat_title: str = "",
    turns: list[dict[str, Any]],
    task_group_id: str = "",
    verified_dom_order: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Redact and idempotently persist chat turns keyed by native (chat_id, rid)."""
    from .chat_sync_store import bump_revision

    clean_chat_id = str(chat_id or "").strip()
    total = len(turns) if isinstance(turns, list) else 0
    if not clean_chat_id or total == 0:
        return {"inserted": 0, "skipped": total, "total": total, "inserted_ids": []}

    base = Path(state_dir).resolve()
    db = _db_path(base)
    safe_title = _normalize_text(redact_text(str(chat_title or ""), state_dir=base))
    clean_group_id = str(task_group_id or "").strip()
    inserted, skipped, inserted_ids = 0, 0, []

    with _get_lock(db), closing(_connect(db)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        legacy_hashes = _legacy_recent_hashes(conn, clean_chat_id)
        for item in turns:
            if not isinstance(item, dict):
                skipped += 1
                continue
            raw_user = str(item.get("user_text") if "user_text" in item else item.get("user") or "")
            raw_assistant = str(item.get("assistant_text") if "assistant_text" in item else item.get("assistant") or "")
            redacted_user = _normalize_text(redact_text(raw_user, state_dir=base))
            redacted_assistant = _normalize_text(redact_text(raw_assistant, state_dir=base))
            safe_media = _sanitize_media_items(item.get("media"), state_dir=base)
            if not redacted_user and not redacted_assistant and not (
                safe_media or item.get("raw_media") or item.get("has_canvas")
            ):
                skipped += 1
                continue
            raw_summary = str(item.get("ai_summary") or "")
            safe_summary = _normalize_text(redact_text(raw_summary, state_dir=base)) if raw_summary else ""
            group = str(item.get("task_group_id", clean_group_id) or "").strip()
            rid = normalize_rid(item.get("rid"), chat_id=clean_chat_id) or normalize_rid(item.get("turn_id"), chat_id=clean_chat_id)
            turn_id = rid or str(item.get("turn_id") or "").strip()
            now_ts = time.time()
            turn_ts = _positive_float(item.get("created_ts"), now_ts)
            sampled_ts = _positive_float(item.get("sampled_ts"), now_ts)
            incoming_resp_id = str(item.get("response_id") or item.get("candidate_id") or "").strip()
            is_streaming = bool(item.get("pending") or str(item.get("turn_status") or "").lower() == "streaming")
            explicit_refresh = bool(item.get("explicit_refresh"))
            raw_ov = item.get("order_verified")
            order_verified = 0 if (raw_ov is False or raw_ov == 0) else 1
            base_hash = compute_turn_hash(redacted_user, redacted_assistant, already_redacted=True)
            if not redacted_assistant and item.get("image_key"):
                base_hash = str(item["image_key"])
            elif not redacted_user and not redacted_assistant:
                base_hash = compute_turn_hash("", " ".join(m["path"] for m in safe_media), already_redacted=True)

            own_id, is_new, stored_hash = _upsert_single_turn(
                conn, chat_id=clean_chat_id, chat_title=safe_title, group=group, turn_id=turn_id, rid=rid,
                turn_hash=base_hash, redacted_user=redacted_user, redacted_assistant=redacted_assistant,
                safe_summary=safe_summary, safe_media=safe_media, turn_ts=turn_ts, sampled_ts=sampled_ts,
                incoming_resp_id=incoming_resp_id, is_streaming=is_streaming,
                explicit_refresh=explicit_refresh, order_verified=order_verified, legacy_hashes=legacy_hashes,
            )
            item["_row_id"], item["_storage_hash"] = own_id, stored_hash
            if rid:
                item["rid"] = rid
            if is_new:
                inserted += 1
                inserted_ids.append(own_id)
            else:
                skipped += 1
        if verified_dom_order:
            _apply_verified_dom_order(conn, clean_chat_id, verified_dom_order)
        bump_revision(conn)
        conn.commit()

    return {"inserted": inserted, "skipped": skipped, "total": total, "inserted_ids": inserted_ids}


def _sort_member_gap(
    e_gap: list[tuple[int, str, float]], n_gap: list[tuple[int, str, float]],
) -> list[tuple[int, str]]:
    if not e_gap:
        return [(row_id, r) for row_id, r, _ in n_gap]
    if not n_gap:
        return [(row_id, r) for row_id, r, _ in e_gap]
    combined = [(row_id, r, ts, 0, i) for i, (row_id, r, ts) in enumerate(e_gap)]
    combined.extend((row_id, r, ts, 1, i) for i, (row_id, r, ts) in enumerate(n_gap))
    combined.sort(key=lambda item: (item[2], item[3], item[4]))
    return [(row_id, r) for row_id, r, _, _, _ in combined]


def _merge_ordered_member_ids(
    existing: list[tuple[int, str, float]],
    new_items: list[tuple[int, str, float]],
) -> list[tuple[int, str]]:
    if not existing:
        return [(row_id, r) for row_id, r, _ in new_items]
    if not new_items:
        return [(row_id, r) for row_id, r, _ in existing]
    new_pos = {row_id: i for i, (row_id, _, _) in enumerate(new_items)}
    anchors: list[tuple[int, int]] = []
    last_n = -1
    for e_idx, (row_id, _, _) in enumerate(existing):
        n_idx = new_pos.get(row_id)
        if n_idx is not None and n_idx > last_n:
            anchors.append((e_idx, n_idx))
            last_n = n_idx
    if not anchors:
        raw = _sort_member_gap(existing, new_items)
    else:
        anchor_ids = {existing[e_i][0] for e_i, _ in anchors}
        raw = []
        prev_e, prev_n = -1, -1
        for cur_e, cur_n in anchors:
            e_gap = [it for it in existing[prev_e + 1 : cur_e] if it[0] not in anchor_ids]
            n_gap = [it for it in new_items[prev_n + 1 : cur_n] if it[0] not in anchor_ids]
            raw.extend(_sort_member_gap(e_gap, n_gap))
            e_item, n_item = existing[cur_e], new_items[cur_n]
            raw.append((e_item[0], n_item[1] or e_item[1]))
            prev_e, prev_n = cur_e, cur_n
        raw.extend(_sort_member_gap(
            [it for it in existing[prev_e + 1 :] if it[0] not in anchor_ids],
            [it for it in new_items[prev_n + 1 :] if it[0] not in anchor_ids],
        ))
    seen: set[int] = set()
    out: list[tuple[int, str]] = []
    for row_id, r in raw:
        if row_id not in seen:
            seen.add(row_id)
            out.append((row_id, r))
    return out


def _resolve_member_row(conn: sqlite3.Connection, chat_id: str, item: dict[str, Any]) -> tuple[int, str, float] | None:
    row_id = item.get("_row_id")
    if isinstance(row_id, int) and row_id > 0:
        row = conn.execute(
            "SELECT id, rid, created_ts FROM chat_turns WHERE id=? AND chat_id=?", (row_id, chat_id)
        ).fetchone()
        if row is not None:
            return int(row["id"]), str(row["rid"] or ""), float(row["created_ts"])
    rid = normalize_rid(item.get("rid") or item.get("turn_id"), chat_id=chat_id)
    if rid:
        row = conn.execute(
            "SELECT id, rid, created_ts FROM chat_turns WHERE chat_id=? AND rid=?", (chat_id, rid)
        ).fetchone()
        if row is not None:
            return int(row["id"]), str(row["rid"] or ""), float(row["created_ts"])
    shash = str(item.get("_storage_hash") or "").strip()
    if shash:
        row = conn.execute(
            "SELECT id, rid, created_ts FROM chat_turns WHERE chat_id=? AND turn_hash=? ORDER BY id DESC LIMIT 1",
            (chat_id, shash),
        ).fetchone()
        if row is not None:
            return int(row["id"]), str(row["rid"] or ""), float(row["created_ts"])
    return None


def _preceding_pure_chat_rows(
    conn: sqlite3.Connection, chat_id: str, anchor_id: int, anchor_ts: float, barrier_rids: set[str],
) -> list[tuple[int, str, float]]:
    own = conn.execute("SELECT order_verified FROM chat_turns WHERE id=?", (anchor_id,)).fetchone()
    if own is None or int(own["order_verified"]) == 0:
        return []
    out: list[tuple[int, str, float]] = []
    for row in conn.execute(
        "SELECT id, rid, task_group_id, created_ts, order_verified FROM chat_turns "
        "WHERE chat_id=? AND (created_ts<? OR (created_ts=? AND id<?)) "
        "ORDER BY created_ts DESC, id DESC",
        (chat_id, anchor_ts, anchor_ts, anchor_id),
    ):
        if str(row["task_group_id"] or "") or int(row["order_verified"]) == 0:
            break
        rrid = str(row["rid"] or "")
        if rrid and rrid in barrier_rids:
            break
        out.append((int(row["id"]), rrid, float(row["created_ts"])))
    out.reverse()
    return out


def _merge_card_members_in_tx(
    conn: sqlite3.Connection,
    cid: str,
    card_id: str,
    new_items: list[tuple[int, str, float]],
    barriers: set[str],
) -> bool:
    existing_rows = conn.execute(
        """
        SELECT m.turn_row_id, m.rid, t.task_group_id, t.created_ts
        FROM card_turn_members m
        JOIN chat_turns t ON t.id = m.turn_row_id
        WHERE m.chat_id=? AND m.card_id=?
        ORDER BY m.seq_order ASC, t.created_ts ASC, m.turn_row_id ASC
        """,
        (cid, card_id),
    ).fetchall()
    valid_existing = [
        (int(r["turn_row_id"]), str(r["rid"] or ""), float(r["created_ts"]))
        for r in existing_rows
        if (not r["task_group_id"] or r["task_group_id"] == card_id)
        and not (r["rid"] and r["rid"] in barriers and r["task_group_id"] != card_id)
    ]
    merged = _merge_ordered_member_ids(valid_existing, new_items)
    old_pairs = [(int(r["turn_row_id"]), str(r["rid"] or "")) for r in existing_rows]
    if merged == old_pairs:
        return False
    conn.execute("DELETE FROM card_turn_members WHERE chat_id=? AND card_id=?", (cid, card_id))
    conn.executemany(
        "INSERT INTO card_turn_members(chat_id, card_id, turn_row_id, rid, seq_order) VALUES (?, ?, ?, ?, ?)",
        [(cid, card_id, row_id, r, idx) for idx, (row_id, r) in enumerate(merged)],
    )
    return True


def sync_card_turn_members(
    state_dir: Path,
    *,
    chat_id: str,
    memberships: dict[str, list[dict[str, Any]]],
    barrier_rids: set[str] | frozenset[str] = frozenset(),
    include_prior_pure_chat: bool = False,
) -> None:
    """Persist display-batch members into card_turn_members without mutating pure-chat task_group_id."""
    from .chat_sync_store import bump_revision

    cid = str(chat_id or "").strip()
    if not cid or not memberships:
        return
    base = Path(state_dir).resolve()
    db = _db_path(base)
    barriers = set(barrier_rids)
    with _get_lock(db), closing(_connect(db)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        changed = False
        for card_id, turns in memberships.items():
            clean_card = str(card_id or "").strip()
            if not clean_card or not turns:
                continue
            new_resolved: list[tuple[int, str, float]] = []
            seen_new: set[int] = set()
            for item in turns:
                res = _resolve_member_row(conn, cid, item)
                if res is not None and res[0] not in seen_new:
                    seen_new.add(res[0])
                    new_resolved.append(res)
            if not new_resolved:
                continue
            if include_prior_pure_chat:
                prior = _preceding_pure_chat_rows(
                    conn, cid, new_resolved[0][0], new_resolved[0][2], barriers,
                )
                extra = [r for r in prior if r[0] not in seen_new]
                if extra:
                    new_resolved = extra + new_resolved
            if _merge_card_members_in_tx(conn, cid, clean_card, new_resolved, barriers):
                changed = True
        if changed:
            bump_revision(conn)
        conn.commit()


def attach_card_to_recorded_rid(
    conn: sqlite3.Connection, chat_id: str, rid: str, card_id: str, *,
    barrier_rids: set[str] | frozenset[str] = frozenset(), defer_preceding: bool = False,
) -> bool:
    """Bind a late-arriving tool card_id to an already persisted native RID row + prior pure chat."""
    norm_rid = normalize_rid(rid, chat_id=chat_id)
    if not chat_id or not norm_rid or not card_id or card_id.startswith("turn:"):
        return False
    row = conn.execute(
        "SELECT id, task_group_id, created_ts FROM chat_turns WHERE chat_id=? AND rid=?", (chat_id, norm_rid),
    ).fetchone()
    if row is None:
        return False
    own_id, own_ts = int(row["id"]), float(row["created_ts"])
    if not row["task_group_id"]:
        conn.execute(
            "UPDATE chat_turns SET task_group_id=?, turn_id=COALESCE(NULLIF(turn_id,''), ?) WHERE id=? AND task_group_id=''",
            (card_id, norm_rid, own_id),
        )
    elif row["task_group_id"] != card_id:
        return False
    barriers = set(barrier_rids)
    prior = [] if defer_preceding else _preceding_pure_chat_rows(conn, chat_id, own_id, own_ts, barriers)
    _merge_card_members_in_tx(conn, chat_id, card_id, [*prior, (own_id, norm_rid, own_ts)], barriers)
    return True


def list_turns_for_card(state_dir: Path, *, task_group_id: str, chat_id: str = "") -> list[dict[str, Any]]:
    """Return card turns in natural chronological order, preferring card_turn_members with legacy fallback."""
    db = _db_path(state_dir)
    group, cid = str(task_group_id or "").strip(), str(chat_id or "").strip()
    if not group or not db.exists():
        return []
    out: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    with closing(_reader(db)) as conn:
        row_groups = [conn.execute(
            "SELECT t.* FROM card_turn_members m JOIN chat_turns t ON t.id = m.turn_row_id "
            "WHERE m.card_id = ? AND (? = '' OR m.chat_id = ?) AND (t.task_group_id = '' OR t.task_group_id = ?) "
            "ORDER BY m.seq_order ASC, t.created_ts ASC, t.id ASC", (group, cid, cid, group),
        ).fetchall()] if _table_exists(conn, "card_turn_members") else []
        row_groups.append(conn.execute(
            "SELECT * FROM chat_turns WHERE task_group_id=? AND (?='' OR chat_id=?) ORDER BY created_ts ASC, id ASC",
            (group, cid, cid),
        ).fetchall())
        for rows in row_groups:
            for row in rows:
                if (rid_int := int(row["id"])) not in seen_ids:
                    seen_ids.add(rid_int)
                    out.append(_row_to_dict(row))
    return out
