"""Local owner control plane. SQLite write transactions arbitrate every approval decision."""

import functools
import hashlib
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import tempfile
import threading
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from .command_policy import command_allow_options, command_prefix, valid_prefixes
from .control_store_usage import (
    compact_sub_steps_json, fetch_rows_by_job_ids, is_stale_gemini_web_row, usage_row_to_dict,
)
from .gembridge_ext import gemini_client_state, plan_store, turn_binding
from .i18n import load_ui_lang_pref, resolve_lang, t
from .note_routing import NoteRouting, Problem, stamp
from .settings import read_json

MODES = {"allow", "ai_auto", "ai_assist", "ask", "deny"}
SESSION_MODES = {"inherit", "readonly", "ask", "disabled"}
KEYS = {"read", "write", "delete", "push", "power"}
TTL = 600

_STORE_SCHEMA_LOCK = threading.Lock()
_STORE_SCHEMA_CACHE: dict[tuple[str, int], int] = {}
_STORE_CACHE_LOCK = threading.Lock()
_STORE_CACHE: dict[tuple[str, str], tuple["Store", tuple[int, int] | None]] = {}
_RO_CONN_TOKEN_LOCK = threading.Lock()
_RO_CONN_TOKEN_SEQ = 0
logger = logging.getLogger(__name__)


def _next_ro_conn_token() -> int:
    global _RO_CONN_TOKEN_SEQ
    with _RO_CONN_TOKEN_LOCK:
        _RO_CONN_TOKEN_SEQ += 1
        return _RO_CONN_TOKEN_SEQ


def _store_cache_key(path, note_instance: str = "") -> tuple[str, str] | None:
    raw = str(path or "")
    if not raw or raw == ":memory:" or raw.startswith("file:"):
        return None
    return (os.path.normcase(os.path.abspath(raw)), str(note_instance or ""))


def _store_file_identity(path) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (int(st.st_ino), int(getattr(st, "st_ctime_ns", 0)))


def _sqlite_file_key(path) -> tuple[str, int] | None:
    raw = str(path or "")
    if not raw or raw == ":memory:" or raw.startswith("file:"):
        return None
    try:
        resolved = Path(raw).resolve()
        st = os.stat(resolved)
    except OSError:
        return None
    if st.st_size <= 0:
        return None
    return (str(resolved), int(st.st_ino))


def _is_sqlite_busy(exc: sqlite3.OperationalError) -> bool:
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def _is_temp_db_path(path) -> bool:
    raw = str(path or "")
    if not raw or raw == ":memory:" or raw.startswith("file:"):
        return True
    try:
        resolved = Path(raw).resolve()
        tmp_root = Path(tempfile.gettempdir()).resolve()
        return resolved == tmp_root or tmp_root in resolved.parents
    except OSError:
        return True


class _LocalConnHolder:
    """Per-thread SQLite connection holder; closes its own connections when the thread exits."""

    __slots__ = ("rw", "ro", "rw_in_use", "ro_in_use", "rw_epoch", "ro_epoch", "ro_token")

    def __init__(self) -> None:
        self.rw: sqlite3.Connection | None = None
        self.ro: sqlite3.Connection | None = None
        self.rw_in_use: bool = False
        self.ro_in_use: bool = False
        self.rw_epoch: int = -1
        self.ro_epoch: int = -1
        self.ro_token: int = 0

    def close_slot(self, attr: str) -> None:
        conn = getattr(self, attr, None)
        setattr(self, attr, None)
        if attr == "ro":
            self.ro_token = 0
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def close_all(self, *, skip_in_use: bool = False) -> None:
        for attr in ("rw", "ro"):
            if skip_in_use and getattr(self, f"{attr}_in_use", False):
                continue
            self.close_slot(attr)

    def __del__(self) -> None:
        self.close_all(skip_in_use=False)


class _HybridStoreMethod:
    """Allows a Store helper to work identically as Store.fn(db, ...) and store.fn(db, ...)."""

    def __init__(self, fn):
        self._fn = fn

    def __get__(self, inst, owner=None):
        return functools.partial(self._fn, inst)


_HUD_REV_TRIGGER_TABLES = (
    "activity",
    "approvals",
    "active_tool_calls",
    "engine_usage_records",
    "engine_live_prompts",
    "connections",
    "current_links",
    "chat_sessions",
    "policies",
    "owner_notes",
    "last_tool_calls",
    "turn_cards",
    "pending_tool_bindings",
    "plans",
)

_SCHEMA_BASE_DDL = """
    BEGIN IMMEDIATE;
    CREATE TABLE IF NOT EXISTS state_meta(k TEXT PRIMARY KEY, v INTEGER NOT NULL DEFAULT 0);
    INSERT OR IGNORE INTO state_meta(k, v) VALUES ('hud_rev', 0);
    CREATE TABLE IF NOT EXISTS connections(id TEXT PRIMARY KEY,label TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS catalogs(instance TEXT PRIMARY KEY,data TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS current_links(instance TEXT,cid TEXT,PRIMARY KEY(instance,cid));
    CREATE TABLE IF NOT EXISTS chat_sessions(
        cid TEXT NOT NULL, chat_path TEXT NOT NULL, token TEXT NOT NULL UNIQUE,
        mode TEXT NOT NULL DEFAULT 'inherit', project TEXT, revision INTEGER NOT NULL DEFAULT 1,
        PRIMARY KEY(cid,chat_path));
    CREATE TABLE IF NOT EXISTS policies(cid TEXT,project TEXT,revision INTEGER,data TEXT,
        PRIMARY KEY(cid,project));
    CREATE TABLE IF NOT EXISTS approvals(
        id TEXT PRIMARY KEY, instance TEXT, cid TEXT, project TEXT, action TEXT,
        targets TEXT, impact TEXT, diff TEXT, args TEXT, snapshot TEXT, revision INTEGER,
        created REAL, expires REAL, status TEXT, result TEXT, session_token TEXT,
        compact_result INTEGER NOT NULL DEFAULT 0, omit_diff INTEGER NOT NULL DEFAULT 0);
    CREATE INDEX IF NOT EXISTS approvals_state ON approvals(instance,status);
    CREATE INDEX IF NOT EXISTS idx_approvals_status_expires ON approvals(status, expires);
    CREATE INDEX IF NOT EXISTS idx_approvals_created ON approvals(created DESC);
    CREATE TABLE IF NOT EXISTS owner_notes(
        id TEXT PRIMARY KEY, cid TEXT NOT NULL, text TEXT NOT NULL, mode TEXT NOT NULL,
        status TEXT NOT NULL, created_at REAL NOT NULL, delivered_at REAL, delivered_tool TEXT,
        sender TEXT NOT NULL DEFAULT 'owner', instance TEXT NOT NULL DEFAULT '',
        session_token TEXT, scope TEXT NOT NULL DEFAULT 'unassigned');
    CREATE INDEX IF NOT EXISTS owner_notes_queue ON owner_notes(status,created_at);
    CREATE INDEX IF NOT EXISTS owner_note_route ON owner_notes(instance,scope,created_at);
    CREATE TABLE IF NOT EXISTS note_deliveries(
        note_id TEXT NOT NULL, cid TEXT NOT NULL, recipient TEXT NOT NULL,
        PRIMARY KEY(note_id,cid,recipient));
    CREATE TABLE IF NOT EXISTS reply_bindings(
        reply_id TEXT PRIMARY KEY, instance TEXT NOT NULL, cid TEXT NOT NULL,
        session_token TEXT NOT NULL, agent_from TEXT NOT NULL, expires REAL NOT NULL,
        note_id TEXT);
    CREATE INDEX IF NOT EXISTS reply_expiry ON reply_bindings(expires);
    CREATE TABLE IF NOT EXISTS activity(
        seq INTEGER PRIMARY KEY AUTOINCREMENT, aid TEXT, cid TEXT, project TEXT,
        action TEXT, status TEXT, created REAL, summary TEXT, log TEXT,
        job_id TEXT, chat_id TEXT, chat_title TEXT, turn_id TEXT,
        turn_prompt TEXT, call_id TEXT, started REAL, card_id TEXT);
    CREATE INDEX IF NOT EXISTS idx_activity_chat_seq ON activity(chat_id, seq DESC);
    CREATE INDEX IF NOT EXISTS idx_activity_turn_id ON activity(turn_id);
    CREATE INDEX IF NOT EXISTS idx_activity_aid ON activity(aid) WHERE aid IS NOT NULL;
    CREATE INDEX IF NOT EXISTS idx_activity_call_id ON activity(call_id) WHERE call_id IS NOT NULL;
    CREATE TABLE IF NOT EXISTS active_tool_calls(
        instance TEXT NOT NULL, id TEXT NOT NULL, project TEXT NOT NULL,
        action TEXT NOT NULL, started REAL NOT NULL, summary TEXT, chat_path TEXT,
        connection_id TEXT, job_id TEXT, observed_chat_id TEXT,
        chat_title TEXT, turn_id TEXT, turn_prompt TEXT, card_id TEXT,
        PRIMARY KEY(instance,id));
    CREATE TABLE IF NOT EXISTS local_job_controls(
        instance TEXT, id TEXT, approval_id TEXT, cid TEXT, requested INTEGER DEFAULT 0,
        finished REAL, outcome TEXT, PRIMARY KEY(instance,id));
    CREATE TABLE IF NOT EXISTS last_tool_calls(
        instance TEXT PRIMARY KEY, id TEXT NOT NULL, project TEXT NOT NULL,
        action TEXT NOT NULL, status TEXT NOT NULL, finished REAL NOT NULL, summary TEXT, chat_path TEXT);
    CREATE TABLE IF NOT EXISTS handles(
        id TEXT, kind TEXT, cid TEXT, project TEXT, permission TEXT, target TEXT,
        session_token TEXT, PRIMARY KEY(id,kind));
    CREATE TABLE IF NOT EXISTS window_captures(
        path TEXT PRIMARY KEY, cid TEXT NOT NULL, project TEXT NOT NULL, expires REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS engine_usage_records(
        job_id TEXT PRIMARY KEY,
        started_ts REAL NOT NULL,
        finished_ts REAL NOT NULL,
        project_id TEXT,
        engine TEXT NOT NULL,
        model TEXT,
        effort TEXT,
        readonly INTEGER NOT NULL DEFAULT 1,
        status TEXT NOT NULL,
        duration_ms INTEGER NOT NULL DEFAULT 0,
        input_tokens INTEGER NOT NULL DEFAULT 0,
        cached_input_tokens INTEGER NOT NULL DEFAULT 0,
        output_tokens INTEGER NOT NULL DEFAULT 0,
        reasoning_tokens INTEGER NOT NULL DEFAULT 0,
        total_tokens INTEGER NOT NULL DEFAULT 0,
        cache_hit_pct REAL,
        quota_after_json TEXT,
        thread_id TEXT,
        summary_preview TEXT,
        prompt_preview TEXT,
        full_log_path TEXT,
        ui_summary TEXT DEFAULT '',
        ui_summary_model TEXT DEFAULT '',
        ui_summary_status TEXT DEFAULT '',
        ui_review_json TEXT NOT NULL DEFAULT '',
        prompt_ui_summary TEXT DEFAULT '',
        prompt_ui_summary_model TEXT DEFAULT '',
        prompt_ui_summary_status TEXT DEFAULT '',
        take_ui_summary TEXT NOT NULL DEFAULT '',
        take_ui_summary_model TEXT NOT NULL DEFAULT '',
        take_ui_summary_status TEXT NOT NULL DEFAULT '',
        ui_title TEXT DEFAULT '',
        ui_title_model TEXT DEFAULT '',
        ui_title_status TEXT DEFAULT '',
        assistant_preview TEXT DEFAULT '',
        changed_files_json TEXT DEFAULT '',
        sub_steps_json TEXT DEFAULT '',
        is_review INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS engine_usage_ts ON engine_usage_records(finished_ts DESC);
    CREATE INDEX IF NOT EXISTS idx_engine_usage_project_ts ON engine_usage_records(project_id, finished_ts DESC);
    CREATE INDEX IF NOT EXISTS idx_engine_usage_started_ts ON engine_usage_records(started_ts DESC);
    CREATE INDEX IF NOT EXISTS idx_engine_usage_running ON engine_usage_records(finished_ts) WHERE status='running';
    CREATE TABLE IF NOT EXISTS engine_live_prompts(
        job_id TEXT PRIMARY KEY, runtime_key TEXT NOT NULL, projection_json TEXT NOT NULL
    );
    DROP INDEX IF EXISTS idx_activity_chat_id;
    COMMIT;
"""


def _hud_rev_trigger_ddl() -> str:
    nl = chr(10)
    stmts = nl.join(
        f"CREATE TRIGGER IF NOT EXISTS trg_hud_rev_{tbl}_{ev} "
        f"AFTER {ev.upper()} ON {tbl} BEGIN "
        "INSERT INTO state_meta(k, v) VALUES ('hud_rev', 1) "
        "ON CONFLICT(k) DO UPDATE SET v = v + 1; END;"
        for tbl in _HUD_REV_TRIGGER_TABLES
        for ev in ("insert", "update", "delete")
    )
    return f"BEGIN IMMEDIATE;{nl}{stmts}{nl}PRAGMA user_version = 4;{nl}COMMIT;"


class Store(NoteRouting):
    def __init__(self, path, *, note_instance="", persistent_pool: bool | None = None):
        self.note_instance = note_instance
        self.path = path
        self.directory = Path(path).parent
        self._persistent_pool = (not _is_temp_db_path(path)) if persistent_pool is None else bool(persistent_pool)
        self._conn_local = threading.local()
        self._conn_lock = threading.Lock()
        self._pool_epoch = 0
        self._closed = False
        self._cache_key: tuple[str, str] | None = None
        self._stale_reap_lock = threading.Lock()
        self._stale_reap_failures: int = 0
        self._last_stale_reap_warn_ts: float = 0.0
        self._ensure_schema()

    def _local_holder(self) -> _LocalConnHolder:
        holder = getattr(self._conn_local, "holder", None)
        if holder is None:
            holder = _LocalConnHolder()
            self._conn_local.holder = holder
        return holder

    def close(self) -> None:
        turn_binding.detach_store(self)
        with self._conn_lock:
            self._closed = True
            self._pool_epoch += 1
            cur_epoch = self._pool_epoch
        holder = getattr(self._conn_local, "holder", None)
        if holder is not None:
            for attr in ("rw", "ro"):
                if not getattr(holder, f"{attr}_in_use", False):
                    holder.close_slot(attr)
                    setattr(holder, f"{attr}_epoch", cur_epoch)
        cache_key = getattr(self, "_cache_key", None)
        if cache_key is not None:
            with _STORE_CACHE_LOCK:
                entry = _STORE_CACHE.get(cache_key)
                if entry is not None and entry[0] is self:
                    _STORE_CACHE.pop(cache_key, None)

    def current_ro_conn_token(self, db: Any = None) -> int | None:
        """Return a unique token for the current thread's persistent read-only connection, or None."""
        if not self._persistent_pool or self._closed:
            return None
        holder = getattr(self._conn_local, "holder", None)
        if holder is None or not holder.ro_in_use or holder.ro is None:
            return None
        if db is not None and holder.ro is not db:
            return None
        return holder.ro_token or None

    @contextmanager
    def _borrow_conn(self, *, readonly: bool = False):
        if not self._persistent_pool:
            with closing(self._connect(readonly=readonly)) as db:
                yield db
            return
        holder = self._local_holder()
        attr = "ro" if readonly else "rw"
        in_use_attr = f"{attr}_in_use"
        epoch_attr = f"{attr}_epoch"
        if getattr(holder, in_use_attr, False):
            with closing(self._connect(readonly=readonly)) as db:
                yield db
            return
        cur_epoch = self._pool_epoch
        if getattr(holder, epoch_attr) != cur_epoch:
            holder.close_slot(attr)
            setattr(holder, epoch_attr, cur_epoch)
        db = getattr(holder, attr, None)
        if db is not None:
            try:
                if db.in_transaction:
                    db.rollback()
            except sqlite3.Error:
                holder.close_slot(attr)
                db = None
        if db is None:
            db = self._connect(readonly=readonly)
            setattr(holder, attr, db)
            if attr == "ro":
                holder.ro_token = _next_ro_conn_token()
        setattr(holder, in_use_attr, True)
        try:
            yield db
        except sqlite3.Error:
            try:
                if db.in_transaction:
                    db.rollback()
            except sqlite3.Error:
                holder.close_slot(attr)
            raise
        finally:
            setattr(holder, in_use_attr, False)
            if getattr(holder, epoch_attr) != self._pool_epoch:
                holder.close_slot(attr)
                setattr(holder, epoch_attr, self._pool_epoch)

    def _connect(self, *, readonly: bool = False) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA synchronous=NORMAL")
        db.execute("PRAGMA cache_size=-16384")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA mmap_size=67108864")
        if readonly:
            db.execute("PRAGMA query_only=ON")
        return db

    def _is_schema_current(self, key: tuple[str, int] | None) -> bool:
        if key is None:
            return False
        cached_ver = _STORE_SCHEMA_CACHE.get(key)
        if cached_ver is None:
            return False
        try:
            with closing(self._connect(readonly=True)) as db:
                cur_ver = int(db.execute("PRAGMA schema_version").fetchone()[0] or 0)
            return cur_ver > 0 and cur_ver == cached_ver
        except sqlite3.Error:
            return False

    def _ensure_schema(self) -> None:
        for attempt in range(25):
            try:
                self._ensure_schema_once()
                return
            except sqlite3.OperationalError as exc:
                if not _is_sqlite_busy(exc) or attempt == 24:
                    raise
                time.sleep(min(0.01 * (attempt + 1), 0.1))

    def _ensure_schema_once(self) -> None:
        key = _sqlite_file_key(self.path)
        if self._is_schema_current(key):
            return
        with _STORE_SCHEMA_LOCK:
            key = _sqlite_file_key(self.path)
            if self._is_schema_current(key):
                return
            with closing(self._connect(readonly=False)) as db:
                mode = db.execute("PRAGMA journal_mode").fetchone()
                if not mode or mode[0].lower() != "wal":
                    db.execute("PRAGMA journal_mode=WAL")
                db.execute("PRAGMA journal_size_limit=67108864")
                cur_user_ver = int(db.execute("PRAGMA user_version").fetchone()[0] or 0)
                db.executescript(_SCHEMA_BASE_DDL)
                for table in ("active_tool_calls", "activity"):
                    if "card_id" not in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN card_id TEXT")
                db.execute("CREATE INDEX IF NOT EXISTS idx_activity_card ON activity(card_id, seq)")
                db.execute("CREATE INDEX IF NOT EXISTS idx_activity_owner_start ON activity"
                           "(chat_id, COALESCE(started,created) DESC, seq DESC) WHERE card_id IS NOT NULL")
                db.execute("CREATE INDEX IF NOT EXISTS idx_activity_job ON activity(job_id) WHERE job_id IS NOT NULL")
                turn_binding.ensure_tables(db)
                plan_store.ensure_tables(db)
                db.commit()
                db.executescript(_hud_rev_trigger_ddl())
                usage_cols = {row[1] for row in db.execute("PRAGMA table_info(engine_usage_records)").fetchall()}
                for col, ddl in (("sub_steps_json", "TEXT DEFAULT ''"), ("is_review", "INTEGER NOT NULL DEFAULT 0")):
                    if col not in usage_cols:
                        db.execute(f"ALTER TABLE engine_usage_records ADD COLUMN {col} {ddl}")
                if cur_user_ver < 4:
                    db.execute("PRAGMA optimize")
                schema_ver = int(db.execute("PRAGMA schema_version").fetchone()[0] or 0)
            new_key = _sqlite_file_key(self.path)
            if new_key is not None and schema_ver > 0:
                _STORE_SCHEMA_CACHE[new_key] = schema_ver

    @staticmethod
    def _bump_state_meta(db, key: str = "ui_meta") -> None:
        db.execute(
            "INSERT INTO state_meta(k, v) VALUES (?, 1) ON CONFLICT(k) DO UPDATE SET v = v + 1",
            (key,),
        )
        if key == "ui_meta":
            db.execute(
                "INSERT INTO state_meta(k, v) VALUES ('hud_rev', 1) ON CONFLICT(k) DO UPDATE SET v = v + 1"
            )

    _TX_BEGIN_BACKOFFS = (0.02, 0.04, 0.08, 0.16, 0.32)
    _TX_BEGIN_MAX_ELAPSED = 4.5

    @contextmanager
    def tx(self):
        committed = False
        turn_binding.enter_tx(self)
        try:
            with self._borrow_conn(readonly=False) as db:
                deadline = time.monotonic() + self._TX_BEGIN_MAX_ELAPSED
                for delay in (*self._TX_BEGIN_BACKOFFS, None):
                    try:
                        db.execute("BEGIN IMMEDIATE")
                        break
                    except sqlite3.OperationalError as exc:
                        if not _is_sqlite_busy(exc) or delay is None or time.monotonic() >= deadline:
                            raise
                        time.sleep(delay)
                with db:
                    yield db
                committed = True
        finally:
            turn_binding.exit_tx(self, committed=committed)

    def read_tx(self):
        return self.read_snapshot()

    def language(self):
        return resolve_lang(load_ui_lang_pref(self.directory))

    def _text(self, key, **kwargs):
        return t(key, directory=self.directory, **kwargs)

    _SHORT_SESSION_TICKET_RE = re.compile(r"^GB-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}$")

    @staticmethod
    def _generate_session_ticket() -> str:
        raw = secrets.token_hex(6).upper()
        return f"GB-{raw[0:4]}-{raw[4:8]}-{raw[8:12]}"

    @classmethod
    def _ensure_short_session_ticket(cls, db, token: str) -> str:
        if isinstance(token, str) and cls._SHORT_SESSION_TICKET_RE.fullmatch(token):
            return token
        new_token = cls._generate_session_ticket()
        db.execute("UPDATE chat_sessions SET token=? WHERE token=?", (new_token, token))
        db.execute("UPDATE approvals SET session_token=? WHERE session_token=?", (new_token, token))
        db.execute("UPDATE owner_notes SET session_token=? WHERE session_token=?", (new_token, token))
        db.execute("UPDATE reply_bindings SET session_token=? WHERE session_token=?", (new_token, token))
        db.execute("UPDATE handles SET session_token=? WHERE session_token=?", (new_token, token))
        return new_token

    @staticmethod
    def _promote_draft_calls(db, instance, draft_path, path):
        # Reconcile the provisional UIA sample in the same transaction as the ticket.
        chat_id = path.rsplit("/", 1)[-1]
        turn_binding.clear_draft_conflict_pending(
            db, instance=instance, draft_path=draft_path, target_chat_id=chat_id,
        )
        db.execute(
            """UPDATE active_tool_calls SET chat_title=NULL, turn_id=NULL, turn_prompt=NULL, card_id=NULL
               WHERE instance=? AND chat_path=? AND observed_chat_id IS NOT NULL AND observed_chat_id<>?""",
            (instance, draft_path, chat_id),
        )
        db.execute("UPDATE active_tool_calls SET chat_path=?, observed_chat_id=NULL WHERE instance=? AND chat_path=?",
                   (path, instance, draft_path))
        if db.execute("SELECT 1 FROM active_tool_calls WHERE instance=? AND chat_path=? AND card_id IS NULL LIMIT 1",
                      (instance, path)).fetchone():
            db.execute("UPDATE active_tool_calls SET card_id=? WHERE instance=? AND chat_path=? AND card_id IS NULL",
                       (gemini_client_state.execution_card(chat_id), instance, path))
        db.execute("UPDATE last_tool_calls SET chat_path=? WHERE instance=? AND chat_path=?",
                   (path, instance, draft_path))

    @staticmethod
    def _migrate_session_owner(db, instance, old_cid, new_cid, token):
        if old_cid == new_cid:
            return
        db.execute(
            "UPDATE owner_notes SET cid=? WHERE instance=? AND session_token=?",
            (new_cid, instance, token),
        )
        db.execute(
            "UPDATE reply_bindings SET cid=? WHERE instance=? AND session_token=?",
            (new_cid, instance, token),
        )

    @staticmethod
    def is_gemini_sibling(db, cid_a, cid_b, *, instance=None):
        if not isinstance(cid_a, str) or not isinstance(cid_b, str):
            return False
        if cid_a == cid_b:
            return True
        if instance is not None:
            return bool(db.execute(
                "SELECT 1 FROM connections a "
                "JOIN current_links cla ON cla.cid = a.id AND cla.instance = ? "
                "JOIN current_links clb ON clb.cid = ? AND clb.instance = ? "
                "JOIN connections b ON b.id = clb.cid "
                "WHERE a.id = ? AND a.label LIKE 'Gemini%' AND b.label LIKE 'Gemini%' LIMIT 1",
                (instance, cid_b, instance, cid_a),
            ).fetchone())
        return bool(db.execute(
            "SELECT 1 FROM connections a "
            "JOIN current_links cla ON cla.cid = a.id "
            "JOIN current_links clb ON clb.cid = ? AND clb.instance = cla.instance "
            "JOIN connections b ON b.id = clb.cid "
            "WHERE a.id = ? AND a.label LIKE 'Gemini%' AND b.label LIKE 'Gemini%' LIMIT 1",
            (cid_b, cid_a),
        ).fetchone())

    @classmethod
    def approval_accessible(cls, db, row, cid, *, session=None):
        if row["cid"] == cid:
            return True
        if not session or not session.get("token"):
            return False
        row_token = row["session_token"]
        if row_token is None and row["snapshot"]:
            try:
                snap = json.loads(row["snapshot"])
            except ValueError:
                snap = None
            if isinstance(snap, dict) and isinstance(snap.get("session"), dict):
                row_token = snap["session"].get("token")
        if not row_token or row_token != session["token"]:
            return False
        return (
            cls.is_gemini_sibling(db, cid, row["cid"], instance=row["instance"])
            and cls.resolve_chat_session(db, cid, row_token) is not None
        )

    def chat_ticket(self, instance, cid, path, draft_token=None, *, lookup_only=False):
        """Local control plane only. The first registration opts this connection into ticket checks."""
        permanent = isinstance(path, str) and re.fullmatch(r"/(?:u/\d+/)?app/[\w-]{1,160}", path)
        if not permanent and not (isinstance(path, str) and re.fullmatch(r"draft:[0-9a-f-]{36}", path)):
            raise Problem("invalid_request", self._text("session.invalid_path"))
        if not isinstance(cid, str) or (draft_token is not None and not isinstance(draft_token, str)):
            raise Problem("invalid_request", self._text("session.invalid_connection_or_draft"))
        with self.tx() as db:
            if not db.execute("SELECT 1 FROM current_links WHERE instance=? AND cid=?", (instance, cid)).fetchone():
                raise Problem("not_found", self._text("session.connection_unavailable"))
            row = db.execute(
                "SELECT token, mode, project, revision FROM chat_sessions WHERE cid=? AND chat_path=?", (cid, path)
            ).fetchone()
            if row:
                if draft_token and row["token"] != draft_token:
                    raise Problem("conflict", self._text("session.draft_mismatch"))
                tok = row["token"] if lookup_only else self._ensure_short_session_ticket(db, row["token"])
                return {
                    "sessionToken": tok,
                    "mode": row["mode"],
                    "project": row["project"],
                    "revision": row["revision"],
                }
            if lookup_only:
                return {"sessionToken": None}
            is_gemini_target = bool(
                db.execute("SELECT 1 FROM connections WHERE id=? AND label LIKE 'Gemini%'", (cid,)).fetchone()
            )
            if draft_token:
                draft = self.get_chat_session(db, cid, draft_token)
                if draft and draft["path"].startswith("draft:"):
                    if permanent:
                        db.execute("UPDATE chat_sessions SET chat_path=? WHERE cid=? AND token=?", (path, cid, draft_token))
                        self._promote_draft_calls(db, instance, draft["path"], path)
                    tok = self._ensure_short_session_ticket(db, draft_token)
                    return {
                        "sessionToken": tok,
                        "mode": draft["mode"],
                        "project": draft["project"],
                        "revision": draft["revision"],
                    }
                if permanent and is_gemini_target:
                    prior = db.execute(
                        "SELECT cs.cid, cs.chat_path, cs.token, cs.mode, cs.project, cs.revision, src.label "
                        "FROM chat_sessions cs "
                        "LEFT JOIN connections src ON src.id = cs.cid "
                        "WHERE cs.token = ? LIMIT 1",
                        (draft_token,),
                    ).fetchone()
                    if prior is None:
                        token = self._generate_session_ticket()
                        db.execute(
                            "INSERT INTO chat_sessions(cid,chat_path,token,mode,revision) VALUES (?,?,?,'inherit',1)",
                            (cid, path, token),
                        )
                        return {"sessionToken": token, "mode": "inherit", "project": None, "revision": 1}
                    src_is_gemini = isinstance(prior["label"], str) and prior["label"].startswith("Gemini")
                    if src_is_gemini and (prior["chat_path"] == path or prior["chat_path"].startswith("draft:")):
                        prior_active = bool(
                            db.execute(
                                "SELECT 1 FROM current_links WHERE instance=? AND cid=?",
                                (instance, prior["cid"]),
                            ).fetchone()
                        )
                        if prior_active:
                            # Keep active same-instance sibling ownership consistent; only promote draft paths.
                            if prior["chat_path"].startswith("draft:"):
                                existing_perm = db.execute(
                                    "SELECT token FROM chat_sessions WHERE cid=? AND chat_path=?",
                                    (prior["cid"], path),
                                ).fetchone()
                                if existing_perm and existing_perm["token"] != draft_token:
                                    raise Problem("conflict", self._text("session.draft_mismatch"))
                                db.execute(
                                    "UPDATE chat_sessions SET chat_path=? WHERE cid=? AND token=?",
                                    (path, prior["cid"], draft_token),
                                )
                                self._promote_draft_calls(db, instance, prior["chat_path"], path)
                            tok = self._ensure_short_session_ticket(db, draft_token)
                            return {
                                "sessionToken": tok,
                                "mode": prior["mode"],
                                "project": prior["project"],
                                "revision": prior["revision"],
                            }
                        db.execute(
                            "UPDATE chat_sessions SET cid=?, chat_path=? WHERE token=?",
                            (cid, path, draft_token),
                        )
                        self._migrate_session_owner(db, instance, prior["cid"], cid, draft_token)
                        if prior["chat_path"].startswith("draft:"):
                            self._promote_draft_calls(db, instance, prior["chat_path"], path)
                        tok = self._ensure_short_session_ticket(db, draft_token)
                        return {
                            "sessionToken": tok,
                            "mode": prior["mode"],
                            "project": prior["project"],
                            "revision": prior["revision"],
                        }
                key = "session.ticket_mismatch" if permanent else "session.draft_wrong_connection"
                raise Problem("conflict", self._text(key))
            if permanent and is_gemini_target:
                stale = db.execute(
                    "SELECT cs.cid, cs.token, cs.mode, cs.project, cs.revision "
                    "FROM chat_sessions cs "
                    "JOIN connections src ON src.id = cs.cid "
                    "WHERE cs.chat_path = ? AND src.label LIKE 'Gemini%' "
                    "AND cs.cid NOT IN (SELECT cid FROM current_links WHERE instance = ?) "
                    "ORDER BY cs.rowid DESC LIMIT 1",
                    (path, instance),
                ).fetchone()
                if stale:
                    db.execute("UPDATE chat_sessions SET cid=? WHERE token=?", (cid, stale["token"]))
                    self._migrate_session_owner(db, instance, stale["cid"], cid, stale["token"])
                    tok = self._ensure_short_session_ticket(db, stale["token"])
                    return {
                        "sessionToken": tok,
                        "mode": stale["mode"],
                        "project": stale["project"],
                        "revision": stale["revision"],
                    }
            token = self._generate_session_ticket()
            db.execute(
                "INSERT INTO chat_sessions(cid,chat_path,token,mode,revision) VALUES (?,?,?,'inherit',1)",
                (cid, path, token),
            )
            return {"sessionToken": token, "mode": "inherit", "project": None, "revision": 1}

    @staticmethod
    def get_chat_session(db, cid, token):
        if not isinstance(token, str):
            return None
        row = db.execute(
            "SELECT cid, chat_path, token, mode, project, revision FROM chat_sessions WHERE cid=? AND token=?", (cid, token)
        ).fetchone()
        if not row:
            return None
        return {
            "cid": row["cid"],
            "path": row["chat_path"],
            "token": row["token"],
            "mode": row["mode"],
            "project": row["project"],
            "revision": row["revision"],
        }

    @classmethod
    def resolve_chat_session(cls, db, cid, token):
        if session := cls.get_chat_session(db, cid, token):
            return session
        if isinstance(token, str) and token:
            row = db.execute(
                "SELECT cs.cid, cs.chat_path, cs.token, cs.mode, cs.project, cs.revision "
                "FROM chat_sessions cs "
                "JOIN connections target ON target.id=? "
                "JOIN current_links cl_target ON cl_target.cid=target.id "
                "JOIN current_links cl_src ON cl_src.cid=cs.cid AND cl_src.instance=cl_target.instance "
                "JOIN connections src ON src.id=cs.cid "
                "WHERE cs.token=? AND target.label LIKE 'Gemini%' AND src.label LIKE 'Gemini%' "
                "LIMIT 1",
                (cid, token),
            ).fetchone()
            if row:
                return {
                    "cid": row["cid"],
                    "path": row["chat_path"],
                    "token": row["token"],
                    "mode": row["mode"],
                    "project": row["project"],
                    "revision": row["revision"],
                }
        return None

    def _skip_session_ticket_enabled(self) -> bool:
        raw = str(self.path or "")
        if not raw or raw == ":memory:" or raw.startswith("file:"):
            return False
        from .gembridge_ext.desktop_prefs import load_desktop_prefs

        return bool(load_desktop_prefs(Path(raw).parent).get("skipSessionTicket", False))

    def check_chat_ticket(self, cid, token):
        with self.read_snapshot() as db:
            if token is None and not db.execute("SELECT 1 FROM chat_sessions WHERE cid=? LIMIT 1", (cid,)).fetchone():
                return None
            if session := self.resolve_chat_session(db, cid, token):
                return session
        if self._skip_session_ticket_enabled():
            return None
        raise PermissionError(self._text("session.ticket_required"))

    def _stale_session_approvals(self, db, instance, token):
        for apr in db.execute(
            "SELECT * FROM approvals WHERE instance=? AND status IN ('pending','approved')", (instance,)
        ).fetchall():
            if apr["session_token"] == token:
                self.finish(db, apr, "stale", self._text("activity.session_changed"))
                continue
            try:
                snap = json.loads(apr["snapshot"]) if apr["snapshot"] else None
            except ValueError:
                snap = None
            if isinstance(snap, dict) and isinstance(snap.get("session"), dict) and snap["session"].get("token") == token:
                self.finish(db, apr, "stale", self._text("activity.session_changed"))

    def set_chat_mode(self, instance, cid, path, mode):
        if not isinstance(cid, str) or not isinstance(path, str) or mode not in SESSION_MODES:
            raise Problem("invalid_request", self._text("session.invalid_mode"))
        with self.tx() as db:
            if not db.execute("SELECT 1 FROM current_links WHERE instance=? AND cid=?", (instance, cid)).fetchone():
                raise Problem("not_found", self._text("session.connection_unavailable"))
            row = db.execute(
                "UPDATE chat_sessions SET mode=?, revision=revision+1 WHERE cid=? AND chat_path=? "
                "RETURNING token, mode, project, revision",
                (mode, cid, path),
            ).fetchone()
            if not row:
                raise Problem("not_found", self._text("session.no_ticket"))
            self._stale_session_approvals(db, instance, row["token"])
            return {
                "cid": cid,
                "path": path,
                "mode": row["mode"],
                "project": row["project"],
                "revision": row["revision"],
            }

    def set_chat_project(self, instance, cid, path, project, *, projects=None):
        if not isinstance(cid, str) or not isinstance(path, str) or (project is not None and not isinstance(project, str)):
            raise Problem("invalid_request", self._text("session.invalid_project"))
        bound = project.strip() if isinstance(project, str) else None
        if not bound:
            bound = None
        if bound is not None and projects is not None and bound not in projects:
            raise Problem("not_found", self._text("workspace.not_found", project_id=bound))
        with self.tx() as db:
            if not db.execute("SELECT 1 FROM current_links WHERE instance=? AND cid=?", (instance, cid)).fetchone():
                raise Problem("not_found", self._text("session.connection_unavailable"))
            row = db.execute(
                "UPDATE chat_sessions SET project=?, revision=revision+1 WHERE cid=? AND chat_path=? "
                "RETURNING token, mode, project, revision",
                (bound, cid, path),
            ).fetchone()
            if not row:
                raise Problem("not_found", self._text("session.no_ticket"))
            self._stale_session_approvals(db, instance, row["token"])
            return {
                "cid": cid,
                "path": path,
                "mode": row["mode"],
                "project": row["project"],
                "revision": row["revision"],
            }

    def list_chat_sessions(self, instance, chat_path: str | None = None):
        with self.read_tx() as db:
            select = (
                "SELECT cid, chat_path, mode, project, revision FROM chat_sessions "
                "WHERE cid IN (SELECT cid FROM current_links WHERE instance=?) "
                "AND chat_path NOT LIKE 'draft:%'"
            )
            rows = db.execute(select + " ORDER BY rowid DESC LIMIT 50", (instance,)).fetchall()
            if isinstance(chat_path, str) and chat_path and not chat_path.startswith("draft:"):
                seen = {(r["cid"], r["chat_path"]) for r in rows}
                extra = db.execute(
                    select + " AND chat_path=? ORDER BY rowid DESC",
                    (instance, chat_path),
                ).fetchall()
                for r in extra:
                    key = (r["cid"], r["chat_path"])
                    if key not in seen:
                        rows.append(r)
                        seen.add(key)
            return [
                {
                    "cid": r["cid"],
                    "path": r["chat_path"],
                    "mode": r["mode"],
                    "project": r["project"],
                    "revision": r["revision"],
                }
                for r in rows
            ]

    def register_catalog(self, instance, config, links):
        with self.tx() as db:
            # A previous server could have exited during an invocation.
            db.execute("DELETE FROM active_tool_calls WHERE instance=?", (instance,))
            db.execute("DELETE FROM local_job_controls WHERE instance=?", (instance,))
            db.execute("DELETE FROM current_links WHERE instance<>?", (instance,))
            for row in db.execute(
                "SELECT * FROM approvals WHERE instance<>? AND status IN ('pending','approved')",
                (instance,),
            ).fetchall():
                self.finish(db, row, "stale", self._text("activity.connection_changed"))
            previous = db.execute("SELECT data FROM catalogs WHERE instance=?", (instance,)).fetchone()
            if previous:
                old = json.loads(previous["data"])
                if old.get("plugins", []) != config.get("plugins", []):
                    self.reset_plugin_grants(db, links)
                for project, spec in old["projects"].items():
                    if spec != config["projects"].get(project):
                        for cid in links:
                            policy = {key: "deny" for key in KEYS}
                            policy.update(
                                connectionId=cid,
                                tasks={},
                                plugins={},
                                command="deny",
                                commandAllowPrefixes=[],
                            )
                            db.execute(
                                "UPDATE policies SET revision=revision+1,data=? WHERE cid=? AND project=?",
                                (json.dumps(policy), cid, project),
                            )
                        rows = db.execute(
                            "SELECT * FROM approvals WHERE instance=? AND project=? AND status IN ('pending','approved')",
                            (instance, project),
                        ).fetchall()
                        for row in rows:
                            self.finish(db, row, "stale", self._text("activity.project_changed"))
            db.execute("INSERT OR REPLACE INTO catalogs VALUES (?,?)", (instance, json.dumps(config)))

    def reset_plugin_grants(self, db, links):
        for cid in links:
            for row in db.execute("SELECT * FROM policies WHERE cid=?", (cid,)).fetchall():
                policy = json.loads(row["data"])
                if policy.get("plugins"):
                    policy["plugins"] = {}
                    db.execute(
                        "UPDATE policies SET revision=revision+1,data=? WHERE cid=? AND project=?",
                        (json.dumps(policy), cid, row["project"]),
                    )
                    self.stale_approvals(db, cid, row["project"])

    def catalog(self, instance):
        with self.read_snapshot() as db:
            row = db.execute("SELECT data FROM catalogs WHERE instance=?", (instance,)).fetchone()
        if not row:
            raise Problem("unavailable", self._text("approval.catalog_unavailable"))
        return json.loads(row[0])

    def sync_links(self, instance, links):
        normalized = {str(cid): str(label) for cid, label in links.items()}
        with self.tx() as db:
            old_rows = db.execute(
                "SELECT cl.cid, c.label FROM current_links cl "
                "LEFT JOIN connections c ON c.id = cl.cid "
                "WHERE cl.instance=?",
                (instance,),
            ).fetchall()
            old_active = {str(row[0]) for row in old_rows}
            old_labels = {
                str(row[0]): str(row[1])
                for row in old_rows
                if row[1] is not None
            }
            if old_active == set(normalized) and old_labels == normalized:
                return
            db.execute("DELETE FROM current_links WHERE instance=?", (instance,))
            db.executemany("INSERT OR REPLACE INTO connections VALUES (?,?)", normalized.items())
            db.executemany("INSERT INTO current_links VALUES (?,?)", ((instance, cid) for cid in normalized))
            self._bump_state_meta(db)

    @staticmethod
    def policy(db, cid, project):
        row = db.execute(
            "SELECT revision,data FROM policies WHERE cid=? AND project=?", (cid, project)
        ).fetchone()
        return (row[0], json.loads(row[1])) if row else (0, {})

    def save(self, project, policy, revision, projects, plugins, *, commands=False):
        if not isinstance(project, str) or project not in projects or not isinstance(policy, dict):
            raise Problem("invalid_policy", self._text("approval.invalid_policy"))
        tasks = policy.get("tasks")
        plugin_modes = policy.get("plugins")
        required = KEYS | {"tasks", "plugins", "connectionId"}
        allowed = required | ({"command", "commandAllowPrefixes"} if commands else set())
        if (
            not required <= set(policy) <= allowed
            or type(revision) is not int
            or not isinstance(policy["connectionId"], str)
            or any(policy[k] not in MODES for k in KEYS)
            or ("command" in policy and policy["command"] not in MODES)
            or ("commandAllowPrefixes" in policy and not valid_prefixes(policy["commandAllowPrefixes"]))
            or not isinstance(tasks, dict)
            or set(tasks) - set(projects[project]["tasks"])
            or any(v not in MODES for v in tasks.values())
            or not isinstance(plugin_modes, dict)
            or set(plugin_modes) - plugins
            or any(v not in MODES for v in plugin_modes.values())
        ):
            raise Problem("invalid_policy", self._text("approval.invalid_policy_options"))
        cid = policy["connectionId"]
        with self.tx() as db:
            if not db.execute("SELECT 1 FROM current_links WHERE cid=?", (cid,)).fetchone():
                raise Problem("unknown_connection", self._text("approval.unknown_connection"))
            saved_revision, previous = self.policy(db, cid, project)
            if saved_revision != revision:
                raise Problem("revision_conflict", self._text("approval.policy_revision_conflict"))
            policy = dict(policy)
            if commands:
                policy.setdefault("command", previous.get("command", "ask"))
                policy.setdefault("commandAllowPrefixes", previous.get("commandAllowPrefixes", []))
            db.execute(
                "INSERT OR REPLACE INTO policies VALUES (?,?,?,?)",
                (cid, project, revision + 1, json.dumps(policy)),
            )
            self.event(
                db,
                None,
                cid,
                project,
                "policy.save",
                "succeeded",
                self._text("activity.policy_saved", revision=revision + 1),
            )
            self.stale_approvals(db, cid, project)
        return {"projectId": project, "policy": policy, "revision": revision + 1}

    def stale_approvals(self, db, cid, project, keep=None):
        for row in db.execute(
            """SELECT * FROM approvals
            WHERE cid=? AND project=? AND status IN ('pending','approved') AND id IS NOT ?""",
            (cid, project, keep),
        ).fetchall():
            self.finish(db, row, "stale", self._text("approval.policy_changed"))

    @_HybridStoreMethod
    def event(
        self,
        db,
        aid,
        cid,
        project,
        action,
        status,
        summary,
        log=None,
        *,
        chat_id=None,
        chat_title=None,
        turn_id=None,
        turn_prompt=None,
        call_id=None,
        call=None, card_id=None,
    ):
        if call is None and call_id:
            call = db.execute("SELECT * FROM active_tool_calls WHERE id=? LIMIT 1", (call_id,)).fetchone()
        if call is not None:
            chat_id, chat_title, turn_id, turn_prompt = Store._call_context(call)
            card_id = (call["card_id"] if "card_id" in call.keys() else None) or card_id
            call_id = call_id or call["id"]
        elif not card_id and (call_id or aid):
            anchor = db.execute(
                "SELECT chat_id,card_id,turn_id,turn_prompt FROM activity WHERE "
                "((call_id=? AND ? IS NOT NULL) OR (aid=? AND ? IS NOT NULL)) AND card_id IS NOT NULL "
                "ORDER BY seq DESC LIMIT 1", (call_id, call_id, aid, aid),
            ).fetchone()
            if anchor and (not chat_id or chat_id == anchor["chat_id"]):
                chat_id = chat_id or anchor["chat_id"]
                card_id = anchor["card_id"] or card_id
                turn_id = turn_id or anchor["turn_id"]
                turn_prompt = turn_prompt or anchor["turn_prompt"]
        if not card_id and chat_id:
            mapped = turn_binding.get_card_mapping(db, chat_id, turn_id) if turn_id else None
            card_id = gemini_client_state.execution_card(chat_id, turn_id or "", preferred=mapped["card_id"] if mapped else "")
        cur = db.execute(
            """INSERT INTO activity(aid,cid,project,action,status,created,summary,log,
               chat_id,chat_title,turn_id,turn_prompt,call_id,started,job_id,card_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (aid, cid, project, action, status, time.time(), summary, log, chat_id, chat_title,
             turn_id, turn_prompt, call_id, call["started"] if call is not None else None,
             call["job_id"] if call is not None and "job_id" in call.keys() else None, card_id),
        )
        if chat_id and turn_id and cur.lastrowid:
            turn_binding.on_activity_inserted(db, chat_id=chat_id, turn_id=turn_id, action=action, seq=cur.lastrowid, card_id=card_id)

    @staticmethod
    def _approval_chat_id(db, *, session_token=None, snapshot=None) -> str | None:
        from .gembridge_ext.gemini_chat_probe import parse_gemini_chat_url

        snap = snapshot
        if isinstance(snap, str) and snap:
            try:
                snap = json.loads(snap)
            except ValueError:
                snap = None
        if isinstance(snap, dict) and isinstance(snap.get("session"), dict):
            if cid := parse_gemini_chat_url(snap["session"].get("path")):
                return cid
        if isinstance(session_token, str) and session_token:
            row = db.execute("SELECT chat_path FROM chat_sessions WHERE token=? LIMIT 1", (session_token,)).fetchone()
            if row is not None and (cid := parse_gemini_chat_url(row["chat_path"])):
                return cid
        return None

    def finish(self, db, row, status, summary, result=None, log=None, **call_context):
        db.execute(
            """UPDATE approvals SET status=?,result=?,
               impact=coalesce(CASE WHEN json_valid(snapshot) THEN json_extract(snapshot,'$.displayImpact') ELSE NULL END,impact),
               args=NULL,snapshot=NULL WHERE id=?""",
            (status, result, row["id"]),
        )
        if call_context.get("call") is None and not call_context.get("chat_id"):
            keys = row.keys()
            call_context["chat_id"] = self._approval_chat_id(
                db,
                session_token=row["session_token"] if "session_token" in keys else None,
                snapshot=row["snapshot"] if "snapshot" in keys else None,
            )
        self.event(db, row["id"], row["cid"], row["project"], row["action"], status, summary, log, **call_context)

    def expire(self, db):
        for row in db.execute(
            "SELECT * FROM approvals WHERE expires<=? AND status IN ('pending','approved')",
            (time.time(),),
        ).fetchall():
            self.finish(db, row, "expired", self._text("activity.expired"))

    def expire_if_needed(self):
        with self.read_snapshot() as db:
            if not self._has_expired_approvals(db, time.time()):
                return
        with self.tx() as db:
            self.expire(db)

    def enqueue(
        self, db, instance, cid, project, action, targets, impact, diff, args, signature, revision,
        *, project_asks=True, display_impact=None, lang=None, compact_result=False, omit_diff=False,
    ):
        self.expire(db)
        if (
            db.execute(
                "SELECT count(*) FROM approvals WHERE status IN ('pending','approved','running')"
            ).fetchone()[0]
            >= 64
        ):
            raise Problem("queue_full", self._text("approval.queue_full"))
        if isinstance(signature, dict) and signature.get("permissions"):
            lang = lang or self.language()
            options = []
            if project_asks:
                if action == "run_command":
                    _, policy = self.policy(db, cid, project)
                    options = command_allow_options(
                        command_prefix(args["command"]), policy.get("commandAllowPrefixes", []), lang=lang,
                    )
                else:
                    options = [{
                        "decision": "allow_all",
                        "label": t("approval.allow_all.label", lang=lang),
                        "hint": t("approval.allow_all.hint", lang=lang),
                    }]
            signature = dict(signature, allowOptions=options)
            if display_impact is not None and display_impact != impact:
                # Keep impact itself stable for execution revalidation, including older approvals.
                signature["displayImpact"] = display_impact
        aid, now = uuid.uuid4().hex, time.time()
        sess_token = (
            signature["session"].get("token")
            if isinstance(signature, dict) and isinstance(signature.get("session"), dict)
            else None
        )
        db.execute(
            """INSERT INTO approvals(id,instance,cid,project,action,targets,impact,diff,args,snapshot,
               revision,created,expires,status,compact_result,omit_diff,session_token)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                aid,
                instance,
                cid,
                project,
                action,
                json.dumps(targets),
                impact,
                diff,
                json.dumps(args),
                json.dumps(signature),
                revision,
                now,
                now + TTL,
                "pending",
                int(compact_result),
                int(omit_diff),
                sess_token,
            ),
        )
        self.event(
            db, aid, cid, project, action, "pending",
            display_impact if display_impact is not None else impact,
            chat_id=self._approval_chat_id(db, session_token=sess_token, snapshot=signature),
        )
        return aid

    @staticmethod
    def _safe_json(raw, expected_type, default):
        if not raw:
            return default() if callable(default) else default
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return default() if callable(default) else default
        if not isinstance(parsed, expected_type):
            return default() if callable(default) else default
        return parsed

    @staticmethod
    def item(row):
        targets = Store._safe_json(row["targets"], list, list)
        cwd = str(targets[0]) if targets and targets[0] is not None else ""
        impact = row["display_impact"] if row["display_impact"] is not None else row["impact"]
        item = {
            "id": row["id"],
            "connectionId": row["cid"],
            "source": row["label"],
            "action": row["action"],
            "projectId": row["project"],
            "targets": targets,
            "diff": row["diff"],
            "impact": impact,
            "createdAt": stamp(row["created"]),
            "expiresAt": stamp(row["expires"]),
            "status": "running" if row["status"] == "approved" else row["status"],
        }
        if row["status"] == "pending":
            item["allowOptions"] = Store._safe_json(row["allow_options"], list, list)
        if row["action"] == "run_command" and row["args"]:
            parsed_args = Store._safe_json(row["args"], dict, dict)
            raw_cmd = parsed_args.get("command")
            command = raw_cmd if isinstance(raw_cmd, str) else ""
            risk = "normal" if (command and command_prefix(command)) else "high"
            item.update(command=command, cwd=cwd, risk=risk)
            if row["reply_notice"]:
                item["impact"] = f'{item["impact"]} · {row["reply_notice"]}' if item["impact"] else str(row["reply_notice"])
        elif row["action"] == "run_checks" and row["args"]:
            parsed_args = Store._safe_json(row["args"], dict, dict)
            raw_cmds = parsed_args.get("commands")
            commands = raw_cmds if isinstance(raw_cmds, list) else []
            joined = "\n".join(str(c).strip() for c in commands if str(c).strip())
            risk = "normal" if (commands and all(isinstance(c, str) and command_prefix(c) for c in commands)) else "high"
            item.update(command=joined, commands=commands, cwd=cwd, risk=risk)
            if row["reply_notice"]:
                item["impact"] = f'{item["impact"]} · {row["reply_notice"]}' if item["impact"] else str(row["reply_notice"])
        if "ai_review" in row.keys() and row["ai_review"]:
            parsed_review = Store._safe_json(row["ai_review"], dict, None)
            if parsed_review is not None:
                item["aiReview"] = parsed_review
        return item

    def decide(self, aid, decision, cid=None, *, instance=None, session=None):
        state = {
            "allow_once": "approved",
            "allow_similar": "approved",
            "allow_all": "approved",
            "deny": "denied",
            "cancel": "cancelled",
        }.get(decision)
        if not state or (cid is not None and decision != "cancel"):
            raise Problem("invalid_decision", self._text("approval.invalid_decision"))
        with self.tx() as db:
            self.expire(db)
            query = """SELECT a.*,
                              CASE WHEN json_valid(a.snapshot) THEN json_extract(a.snapshot,'$.replyNotice') ELSE NULL END AS reply_notice,
                              CASE WHEN json_valid(a.snapshot) THEN json_extract(a.snapshot,'$.displayImpact') ELSE NULL END AS display_impact,
                              CASE WHEN json_valid(a.snapshot) THEN json_extract(a.snapshot,'$.aiReview') ELSE NULL END AS ai_review,
                              c.label
                       FROM approvals a JOIN connections c ON c.id=a.cid WHERE a.id=?"""
            row = db.execute(query, (aid,)).fetchone()
            if not row or (cid is not None and not self.approval_accessible(db, row, cid, session=session)) or (
                instance is not None and row["instance"] != instance
            ):
                raise Problem("not_found", self._text("approval.unknown_request"))
            if row["status"] != "pending" and not (
                state == "cancelled" and row["status"] == "approved"
            ):
                raise Problem("already_decided", self._text("approval.already_decided"))
            if decision in ("allow_all", "allow_similar"):
                self.allow_all(db, row, instance, decision)
            elif state == "approved":
                db.execute("UPDATE approvals SET status=? WHERE id=?", (state, aid))
                self.event(
                    db, aid, row["cid"], row["project"], row["action"], "approved",
                    self._text("activity.allow_once"),
                    chat_id=self._approval_chat_id(db, session_token=row["session_token"], snapshot=row["snapshot"]),
                )
            else:
                key = "activity.denied" if state == "denied" else "activity.cancelled"
                self.finish(db, row, state, self._text(key))
            return self.item(db.execute(query, (aid,)).fetchone())

    def allow_all(self, db, row, instance, decision="allow_all"):
        aid, cid, project = row["id"], row["cid"], row["project"]
        if row["instance"] != instance or not db.execute(
            "SELECT 1 FROM current_links WHERE instance=? AND cid=?", (instance, cid)
        ).fetchone():
            raise Problem("unknown_connection", self._text("approval.connection_unavailable"))

        revision, policy = self.policy(db, cid, project)
        if revision != row["revision"]:
            raise Problem("revision_conflict", self._text("approval.policy_changed"))

        snapshot = self._safe_json(row["snapshot"], dict, None)
        if not isinstance(snapshot, dict) or not snapshot.get("permissions"):
            raise Problem(
                "approval_refresh_required",
                self._text("approval.policy_changed"),
            )
        if snapshot.get("allowOptions") == []:
            raise Problem("invalid_decision", self._text("approval.only_once"))

        changed = []
        if row["action"] == "run_command":
            parsed_args = self._safe_json(row["args"], dict, dict)
            raw_cmd = parsed_args.get("command")
            command = raw_cmd if isinstance(raw_cmd, str) else ""
            policy = {
                **dict.fromkeys(KEYS, "deny"), "connectionId": cid, "tasks": {},
                "plugins": {}, "command": "ask", "commandAllowPrefixes": [], **policy,
            }
            if policy["command"] not in ("ask", "ai_assist", "ai_auto"):
                raise Problem("revision_conflict", self._text("approval.command_permission_changed"))
            if decision == "allow_similar":
                prefix = command_prefix(command)
                prefixes = policy["commandAllowPrefixes"]
                if prefix is None or prefix in prefixes or len(prefixes) >= 64:
                    raise Problem("invalid_decision", self._text("approval.command_prefix_ineligible"))
                policy["commandAllowPrefixes"] = [*prefixes, prefix]
                changed.append(self._text("activity.similar_command", prefix=prefix))
            else:
                policy["command"] = "allow"
                changed.append(self._text("activity.all_commands"))
        elif decision == "allow_similar":
            raise Problem("invalid_decision", self._text("approval.simple_commands_only"))
        else:
            if "command" in snapshot["permissions"]:
                policy = {
                    **dict.fromkeys(KEYS, "deny"), "connectionId": cid, "tasks": {},
                    "plugins": {}, "command": "ask", "commandAllowPrefixes": [], **policy,
                }
            for permission in dict.fromkeys(snapshot["permissions"]):
                if permission.startswith("task:"):
                    modes, key = policy["tasks"], permission[5:]
                elif permission.startswith("plugin:"):
                    modes, key = policy["plugins"], permission[7:]
                elif permission in KEYS or permission == "command":
                    modes, key = policy, permission
                else:
                    raise Problem("invalid_policy", self._text("approval.unknown_permission"))
                mode = modes.get(key)
                if mode == "allow":
                    continue
                if mode not in ("ask", "ai_assist", "ai_auto"):
                    raise Problem("revision_conflict", self._text("approval.required_permissions_changed"))
                modes[key] = "allow"
                changed.append(permission)
            if not changed:
                raise Problem("revision_conflict", self._text("approval.permissions_already_updated"))

        revision += 1
        snapshot["decision"] = decision
        db.execute(
            "INSERT OR REPLACE INTO policies VALUES (?,?,?,?)",
            (cid, project, revision, json.dumps(policy)),
        )
        db.execute(
            "UPDATE approvals SET status='approved',revision=?,snapshot=? WHERE id=?",
            (revision, json.dumps(snapshot), aid),
        )
        self.event(
            db, aid, cid, project, "policy.save", "succeeded",
            self._text("activity.permissions_allowed", permissions=", ".join(changed), revision=revision),
        )
        self.event(
            db, aid, cid, project, row["action"], "approved",
            self._text("activity.allow_all") if decision == "allow_all" else self._text("activity.allow_similar"),
            chat_id=self._approval_chat_id(db, session_token=row["session_token"], snapshot=snapshot),
        )
        self.stale_approvals(db, cid, project, keep=aid)

    @staticmethod
    def _call_context(row):
        """Use the same identity for active and completed calls, even after draft promotion."""
        from .gembridge_ext.gemini_chat_probe import parse_gemini_chat_url

        path = row["chat_path"] or ""
        observed = row["observed_chat_id"] if "observed_chat_id" in row.keys() else None
        chat_id = parse_gemini_chat_url(path)
        if observed:
            if path.startswith("draft:"):
                chat_id = observed
            elif observed != chat_id:
                return chat_id, None, None, None
        return chat_id, row["chat_title"], row["turn_id"], row["turn_prompt"]

    @staticmethod
    def _active_context(row):
        chat, title, turn, prompt = Store._call_context(row)
        return {key: value for key, value in (
            ("chatId", chat if row["observed_chat_id"] else None),
            ("cardId", row["card_id"] if "card_id" in row.keys() else None),
            ("chatTitle", title), ("turnId", turn), ("turnPrompt", prompt),
        ) if value}

    @_HybridStoreMethod
    def start_tool_call(
        self, db, instance, project, action, summary=None, *,
        chat_path=None, chat_title=None, turn_id=None, turn_prompt=None,
        connection_id=None, job_id=None, card_id=None,
    ):
        if job_id and not card_id:
            origin = turn_binding.job_origin(db, job_id, chat_path)
            if origin:
                chat_path, chat_title, turn_id, turn_prompt, card_id = origin
        chat_path, chat_title, turn_id, turn_prompt, observed, pending_meta, card_id = turn_binding.resolve_tool_start(
            conn=db, card_id=card_id or "",
            chat_path=chat_path, chat_title=chat_title, turn_id=turn_id, turn_prompt=turn_prompt,
        )
        call_id = uuid.uuid4().hex
        db.execute(
            """INSERT INTO active_tool_calls(instance,id,project,action,started,summary,chat_path,
               chat_title,turn_id,turn_prompt,connection_id,job_id,observed_chat_id,card_id)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (instance, call_id, project, action, time.time(), summary, chat_path, chat_title,
             turn_id, turn_prompt, connection_id, job_id, observed, card_id or None),
        )
        if pending_meta and not turn_id:
            turn_binding.record_pending_call(db, call_id=call_id, store=self, **pending_meta)
        return call_id

    def bind_local_job(self, instance, call_id, approval_id, cid):
        with self.tx() as db:
            db.execute("INSERT INTO local_job_controls(instance,id,approval_id,cid) VALUES (?,?,?,?)",
                       (instance, call_id, approval_id, cid))

    def requested_stops(self, instance):
        with closing(self._connect(readonly=True)) as db:
            return {row[0] for row in db.execute(
                "SELECT id FROM local_job_controls WHERE instance=? AND requested=1 AND outcome IS NULL",
                (instance,),
            )}

    def stop_call(self, instance, call_id):
        if not isinstance(call_id, str) or len(call_id) != 32:
            raise Problem("invalid_request", self._text("activity.invalid_call_id"))
        with self.tx() as db:
            # Keep completed acknowledgements briefly for concurrent native callers.
            db.execute("DELETE FROM local_job_controls WHERE finished<?",
                       (time.time() - 60,))
            changed = db.execute(
                "UPDATE local_job_controls SET requested=1 WHERE instance=? AND id=? AND outcome IS NULL",
                (instance, call_id),
            ).rowcount
            if not changed:
                raise Problem("not_found", self._text("activity.call_not_stoppable"))
        deadline = time.monotonic() + 8
        with closing(self._connect(readonly=True)) as db:
            while time.monotonic() < deadline:
                row = db.execute("SELECT outcome FROM local_job_controls WHERE instance=? AND id=?",
                                 (instance, call_id)).fetchone()
                if row is None or row[0] is not None:
                    if row and row[0] == "interrupted":
                        return {"id": call_id, "stopped": True, "status": "interrupted"}
                    raise Problem("already_finished", self._text("activity.job_already_finished"))
                time.sleep(.04)
        raise Problem("stop_pending", self._text("activity.stop_pending"))

    @staticmethod
    def tool_call(db, instance, call_id):
        return db.execute(
            "SELECT * FROM active_tool_calls WHERE instance=? AND id=?", (instance, call_id),
        ).fetchone()

    def finish_tool_call(self, instance, call_id, status, *, background=False):
        with self.tx() as db:
            row = self.tool_call(db, instance, call_id)
            if row is None:
                return
            if background:
                job = db.execute("SELECT approval_id,cid FROM local_job_controls WHERE instance=? AND id=?",
                                 (instance, call_id)).fetchone()
                if job:
                    if job["approval_id"] and status in ("interrupted", "failed"):
                        # The earlier success receipt only returned a background job ID.
                        db.execute("UPDATE approvals SET status=?,result=NULL WHERE id=? AND status='succeeded'",
                                   (status, job["approval_id"]))
                    label = self._text(f"activity.status.{status}")
                    self.event(db, job["approval_id"], job["cid"], row["project"], row["action"],
                               status, f"{row['action']} · {label}", call_id=call_id, call=row)
            self.close_tool_call(db, row, status)

    @staticmethod
    def close_tool_call(db, row, status):
        instance, call_id = row["instance"], row["id"]
        finished = time.time()
        db.execute("DELETE FROM active_tool_calls WHERE instance=? AND id=?", (instance, call_id))
        db.execute("DELETE FROM local_job_controls WHERE instance=? AND id=? AND requested=0",
                   (instance, call_id))
        db.execute("UPDATE local_job_controls SET outcome=?,finished=? WHERE instance=? AND id=?",
                   (status, finished, instance, call_id))
        db.execute(
            "INSERT OR REPLACE INTO last_tool_calls"
            "(instance,id,project,action,status,finished,summary,chat_path) VALUES (?,?,?,?,?,?,?,?)",
            (instance, call_id, row["project"], row["action"], status, finished, row["summary"], row["chat_path"]),
        )

    @staticmethod
    def _has_expired_approvals(db, now: float) -> bool:
        return (
            db.execute(
                "SELECT 1 FROM approvals WHERE expires<=? AND status IN ('pending','approved') LIMIT 1",
                (now,),
            ).fetchone()
            is not None
        )

    def _read_dashboard(self, db, instance):
        last = db.execute("SELECT * FROM last_tool_calls WHERE instance=?", (instance,)).fetchone()
        return {
            "activeCalls": [
                {
                    "id": row["id"], "action": row["action"], "projectId": row["project"],
                    "startedAt": stamp(row["started"]),
                    **({"connectionId": row["connection_id"]} if row["connection_id"] else {}),
                    **({"jobId": row["job_id"]} if row["job_id"] else {}),
                    **({"summary": row["summary"]} if row["summary"] else {}),
                    **({"sessionPath": row["chat_path"]} if row["chat_path"] else {}),
                    **self._active_context(row),
                    **({"stoppable": True} if row["stoppable"] else {}),
                    **({"approvalId": row["approval_id"]} if row["approval_id"] else {}),
                }
                for row in db.execute(
                    "SELECT a.*, j.id IS NOT NULL AS stoppable, j.approval_id FROM active_tool_calls a "
                    "LEFT JOIN local_job_controls j USING(instance,id) WHERE a.instance=? ORDER BY a.started DESC,a.id",
                    (instance,),
                )
            ],
            "lastToolCall": {
                "id": last["id"], "action": last["action"], "projectId": last["project"],
                "status": last["status"], "createdAt": stamp(last["finished"]),
                **({"summary": last["summary"]} if last["summary"] else {}),
                **({"sessionPath": last["chat_path"]} if last["chat_path"] else {}),
            } if last is not None else None,
            "connections": [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM connections WHERE id IN (SELECT cid FROM current_links) ORDER BY label,id"
                )
            ],
            "policies": [
                {
                    "projectId": r["project"],
                    "policy": json.loads(r["data"]),
                    "revision": r["revision"],
                }
                for r in db.execute(
                    "SELECT * FROM policies WHERE cid IN (SELECT cid FROM current_links)"
                )
            ],
            "pendingCount": db.execute(
                "SELECT count(*) FROM approvals WHERE status='pending'"
            ).fetchone()[0],
        }

    def active_calls(self, instance, *, snapshot=None) -> list[dict]:
        """Lightweight read-only fetch of active_tool_calls without dashboard's 5-table scan or expiry tx."""
        if snapshot is None:
            with self.read_snapshot() as db:
                return self.active_calls(instance, snapshot=db)
        return [
            {
                "id": row["id"], "action": row["action"], "projectId": row["project"],
                "startedAt": stamp(row["started"]),
                **({"connectionId": row["connection_id"]} if row["connection_id"] else {}),
                **({"jobId": row["job_id"]} if row["job_id"] else {}),
                **({"summary": row["summary"]} if row["summary"] else {}),
                **({"sessionPath": row["chat_path"]} if row["chat_path"] else {}),
                **self._active_context(row),
                **({"stoppable": True} if row["stoppable"] else {}),
                **({"approvalId": row["approval_id"]} if row["approval_id"] else {}),
            }
            for row in snapshot.execute(
                "SELECT a.*, j.id IS NOT NULL AS stoppable, j.approval_id FROM active_tool_calls a "
                "LEFT JOIN local_job_controls j USING(instance,id) WHERE a.instance=? ORDER BY a.started DESC,a.id",
                (instance,),
            )
        ]

    def dashboard(self, instance):
        now = time.time()
        with self.read_snapshot() as db:
            if not self._has_expired_approvals(db, now):
                return self._read_dashboard(db, instance)
        with self.tx() as db:
            self.expire(db)
        with self.read_snapshot() as db:
            return self._read_dashboard(db, instance)

    def _read_approvals(self, db, bound: int):
        items, size, last = [], 0, None
        sel = (
            "SELECT a.rowid AS seq,a.id,a.cid,a.project,a.action,a.targets,a.diff,a.impact,a.created,a.expires,a.status,"
            "CASE WHEN json_valid(a.snapshot) THEN json_extract(a.snapshot,'$.replyNotice') ELSE NULL END AS reply_notice,"
            "CASE WHEN json_valid(a.snapshot) THEN json_extract(a.snapshot,'$.displayImpact') ELSE NULL END AS display_impact,"
            "CASE WHEN json_valid(a.snapshot) THEN json_extract(a.snapshot,'$.allowOptions') ELSE NULL END AS allow_options,"
            "CASE WHEN json_valid(a.snapshot) THEN json_extract(a.snapshot,'$.aiReview') ELSE NULL END AS ai_review,"
            "CASE WHEN a.action IN ('run_command','run_checks') THEN a.args END AS args,c.label "
            "FROM approvals a JOIN connections c ON c.id=a.cid"
        )
        merged = {
            int(r["seq"]): r
            for r in (
                *db.execute(f"{sel} WHERE a.status IN ('pending','approved','running') ORDER BY a.created DESC LIMIT 80").fetchall(),
                *db.execute(f"{sel} ORDER BY a.created DESC LIMIT 80").fetchall(),
            )
        }
        top = sorted(merged.values(), key=lambda r: (r["status"] in ("pending", "approved", "running"), float(r["created"] or 0.0)), reverse=True)[:80]
        for row in sorted((r for r in top if int(r["seq"]) < bound), key=lambda r: int(r["seq"]), reverse=True):
            try:
                item = self.item(row)
                size += len(json.dumps(item))
            except Exception:
                logger.warning("Skipping corrupt approval row id=%s", row["id"] if "id" in row.keys() else None, exc_info=True)
                continue
            if size > 800_000 and items:
                return {"items": items, "nextCursor": last}
            items.append(item)
            last = str(row["seq"])
        return {"items": items, "nextCursor": None}

    def approvals(self, cursor=None):
        bound = self.cursor_bound(cursor, directory=self.directory)
        now = time.time()
        with self.read_snapshot() as db:
            if not self._has_expired_approvals(db, now):
                return self._read_approvals(db, bound)
        with self.tx() as db:
            self.expire(db)
        with self.read_snapshot() as db:
            return self._read_approvals(db, bound)

    @staticmethod
    def cursor_bound(cursor, *, directory=None):
        if cursor is not None and (
            not isinstance(cursor, str)
            or not cursor.isascii()
            or not cursor.isdigit()
            or len(cursor) > 18
        ):
            raise Problem("invalid_cursor", t("activity.invalid_cursor", directory=directory))
        return int(cursor) if cursor else 2**63 - 1

    @contextmanager
    def read_snapshot(self):
        with self._borrow_conn(readonly=True) as db:
            db.execute("BEGIN")
            try:
                yield db
            finally:
                try:
                    db.rollback()
                except sqlite3.Error:
                    pass

    @staticmethod
    def _activity_row_to_dict(r) -> dict:
        keys = r.keys()
        return {
            "id": str(r["seq"]),
            **({"jobId": r["job_id"]} if r["job_id"] else {}),
            "approvalId": r["aid"],
            "connectionId": r["cid"],
            "source": r["label"],
            "projectId": r["project"],
            "action": r["action"],
            "status": r["status"],
            "createdAt": stamp(r["created"]),
            "summary": r["summary"],
            "log": r["log"] or "",
            **({"callId": r["call_id"]} if r["call_id"] else {}),
            **({"startedAt": stamp(r["started"])} if r["started"] is not None else {}),
            **({"chatId": r["chat_id"]} if "chat_id" in keys and r["chat_id"] else {}),
            **({"chatTitle": r["chat_title"]} if "chat_title" in keys and r["chat_title"] else {}),
            **({"cardId": r["card_id"]} if "card_id" in keys and r["card_id"] else {}),
            **({"turnId": r["turn_id"]} if "turn_id" in keys and r["turn_id"] else {}),
            **({"turnPrompt": r["turn_prompt"]} if "turn_prompt" in keys and r["turn_prompt"] else {}),
        }

    @staticmethod
    def _activity_select_cols(include_log: bool) -> str:
        if include_log:
            return "a.*,c.label"
        return (
            "a.seq,a.aid,a.cid,a.project,a.action,a.status,a.created,a.summary,"
            "CASE WHEN a.action IN "
            "('git_exec','git_ship','ctl_report','agent_consult','agent_delegate','agent_job_status','agent_job_cancel') "
            "THEN substr(coalesce(a.log,''), 1, 256) ELSE '' END AS log,"
            "a.job_id,a.chat_id,a.chat_title,a.card_id,a.turn_id,a.turn_prompt,a.call_id,a.started,c.label"
        )

    def activity(self, cursor, limit=30, *, snapshot=None, include_log: bool = True):
        if snapshot is None:
            with self.read_snapshot() as db:
                return self.activity(cursor, limit, snapshot=db, include_log=include_log)
        bound = self.cursor_bound(cursor, directory=self.directory)
        page_size = max(1, min(200, int(limit or 30)))
        cols = self._activity_select_cols(include_log)
        sql = f"SELECT {cols} FROM activity a JOIN connections c ON c.id=a.cid WHERE seq<? ORDER BY seq DESC LIMIT ?"
        rows = snapshot.execute(sql, (bound, page_size + 1)).fetchall()
        return {
            "items": [self._activity_row_to_dict(r) for r in rows[:page_size]],
            "nextCursor": str(rows[page_size - 1]["seq"]) if len(rows) > page_size else None,
        }

    def activity_for_detail(
        self,
        *,
        seq: int | None = None,
        turn_id: str | None = None,
        chat_id: str | None = None,
        call_id: str | None = None,
        job_id: str | None = None,
        snapshot=None,
        include_log: bool = True,
    ) -> tuple[list[dict], tuple[float, float] | None]:
        """Targeted indexed activity fetch for a single ops.detail card (~3ms vs full-table scan)."""
        if snapshot is None:
            with self.read_snapshot() as db:
                return self.activity_for_detail(
                    seq=seq, turn_id=turn_id, chat_id=chat_id, call_id=call_id, job_id=job_id,
                    snapshot=db, include_log=include_log,
                )
        cols = self._activity_select_cols(include_log)
        resolved_turn = str(turn_id or "").strip()
        resolved_call = str(call_id or "").strip()
        if seq is None and resolved_call:
            anchor = snapshot.execute(
                "SELECT seq, turn_id, chat_id FROM activity WHERE call_id=? ORDER BY seq DESC LIMIT 1",
                (resolved_call,),
            ).fetchone()
            if anchor is not None:
                seq = int(anchor["seq"])
                if not resolved_turn and anchor["turn_id"]:
                    resolved_turn = str(anchor["turn_id"]).strip()
        resolved_job = str(job_id or "").strip()
        if seq is None and not resolved_turn and resolved_job:
            anchor = snapshot.execute(
                "SELECT seq, turn_id, chat_id FROM activity WHERE job_id=? ORDER BY seq DESC LIMIT 1",
                (resolved_job,),
            ).fetchone()
            if anchor is None:
                anchor = snapshot.execute(
                    "SELECT seq, turn_id, chat_id FROM activity "
                    "WHERE instr(',' || replace(coalesce(job_id, ''), ' ', '') || ',', ',' || ? || ',') > 0 "
                    "ORDER BY seq DESC LIMIT 1",
                    (resolved_job,),
                ).fetchone()
            if anchor is not None:
                seq = int(anchor["seq"])
                resolved_turn = str(anchor["turn_id"] or "").strip()
        if seq is not None and not resolved_turn:
            anchor = snapshot.execute(
                "SELECT seq, turn_id, chat_id, created, started FROM activity WHERE seq=?",
                (int(seq),),
            ).fetchone()
            if anchor is not None and anchor["turn_id"]:
                resolved_turn = str(anchor["turn_id"]).strip()

        by_seq: dict[int, Any] = {}
        owner = snapshot.execute("SELECT card_id FROM activity WHERE seq=?", (seq,)).fetchone() if seq else None
        card = owner[0] if owner else None
        if not card and resolved_turn and chat_id:
            card = (turn_binding.get_card_mapping(snapshot, chat_id, resolved_turn) or {}).get("card_id")
        if resolved_turn or card:
            t_rows = snapshot.execute(
                f"SELECT {cols} FROM activity a JOIN connections c ON c.id=a.cid "
                "WHERE (a.card_id=? OR (a.turn_id=? AND (? IS NULL OR a.card_id IS NULL))) "
                "AND (? IS NULL OR a.chat_id=?) ORDER BY a.seq DESC LIMIT 250",
                (card, resolved_turn or None, card, chat_id or None, chat_id or None),
            ).fetchall()
            for r in t_rows:
                by_seq[int(r["seq"])] = r
            if by_seq:
                min_seq = min(by_seq)
                max_seq = max(by_seq)
                # Include nearby seq window so concurrent gemini_web clone sub-steps & follow-ups fold in,
                # but bound the window when a turn_id spans thousands of rows across a long session.
                if max_seq - min_seq <= 160 and (seq is None or min_seq <= int(seq) <= max_seq):
                    lo, hi = max(0, min_seq - 30), max_seq + 60
                elif seq is not None:
                    lo, hi = max(0, int(seq) - 60), int(seq) + 90
                else:
                    lo, hi = max(0, max_seq - 120), max_seq + 60
                near_rows = snapshot.execute(
                    f"SELECT {cols} FROM activity a JOIN connections c ON c.id=a.cid "
                    "WHERE a.seq BETWEEN ? AND ? ORDER BY a.seq DESC",
                    (lo, hi),
                ).fetchall()
                for r in near_rows:
                    by_seq[int(r["seq"])] = r
        elif seq is not None:
            near_rows = snapshot.execute(
                f"SELECT {cols} FROM activity a JOIN connections c ON c.id=a.cid "
                "WHERE a.seq BETWEEN ? AND ? ORDER BY a.seq DESC",
                (max(0, int(seq) - 80), int(seq) + 80),
            ).fetchall()
            for r in near_rows:
                by_seq[int(r["seq"])] = r
        else:
            return [], None

        if not by_seq:
            return [], None
        ordered_rows = [by_seq[k] for k in sorted(by_seq, reverse=True)]
        ts_vals: list[float] = []
        for r in ordered_rows:
            if r["started"] is not None:
                ts_vals.append(float(r["started"]))
            if r["created"] is not None:
                ts_vals.append(float(r["created"]))
        window = (min(ts_vals), max(ts_vals)) if ts_vals else None
        return [self._activity_row_to_dict(r) for r in ordered_rows], window

    def activity_per_chat(
        self,
        *,
        default_turns_per_chat: int,
        chat_turn_limits: dict[str, int] | None = None,
        max_chats: int = 30,
        archived_chats: set[str] | None = None,
        archived_cards: set[str] | None = None,
        hidden_actions: set[str] | None = None,
        include_log: bool = False,
        snapshot=None,
    ) -> tuple[list[dict], dict[str, bool], bool]:
        """Fetch top N turns independently for each non-archived chat conversation."""
        if snapshot is None:
            with self.read_snapshot() as db:
                return self.activity_per_chat(
                    default_turns_per_chat=default_turns_per_chat,
                    chat_turn_limits=chat_turn_limits,
                    max_chats=max_chats,
                    archived_chats=archived_chats,
                    archived_cards=archived_cards,
                    hidden_actions=hidden_actions,
                    include_log=include_log,
                    snapshot=db,
                )
        cols = self._activity_select_cols(include_log)
        arch_chats = archived_chats or set()
        arch_cards = archived_cards or set()
        hidden = hidden_actions or set()
        limits_map = chat_turn_limits or {}
        base_turns = max(1, int(default_turns_per_chat or 20))
        raw_chat_rows = snapshot.execute(
            "SELECT chat_id, MAX(seq) AS max_seq FROM activity GROUP BY chat_id"
        ).fetchall()
        max_seq_by_cid: dict[str, int] = {}
        for cr in raw_chat_rows:
            cid_key = str(cr["chat_id"] or "")
            mseq = int(cr["max_seq"] or 0)
            prev = max_seq_by_cid.get(cid_key)
            if prev is None or mseq > prev:
                max_seq_by_cid[cid_key] = mseq

        active_cids: list[str] = []
        has_more_chats = False
        for cid_key, _mseq in sorted(max_seq_by_cid.items(), key=lambda kv: kv[1], reverse=True):
            if cid_key and cid_key in arch_chats:
                continue
            if len(active_cids) >= max_chats:
                has_more_chats = True
                break
            active_cids.append(cid_key)

        combined_by_seq: dict[int, dict] = {}
        chat_has_more: dict[str, bool] = {}
        for cid_key in active_cids:
            req_lim = limits_map.get(cid_key)
            target_turns = max(1, int(req_lim or base_turns))
            turn_stop = target_turns + 4
            row_cap = min(15000, max(300, target_turns * 35))
            seen_turns: set[str] = set()
            fetched = 0
            cursor_seq: int | None = None
            more_in_chat = False
            while fetched < row_cap:
                page_sz = min(200, row_cap - fetched)
                if cid_key:
                    if cursor_seq is None:
                        rows = snapshot.execute(
                            f"SELECT {cols} FROM activity a JOIN connections c ON c.id=a.cid "
                            "WHERE a.chat_id=? ORDER BY a.seq DESC LIMIT ?",
                            (cid_key, page_sz + 1),
                        ).fetchall()
                    else:
                        rows = snapshot.execute(
                            f"SELECT {cols} FROM activity a JOIN connections c ON c.id=a.cid "
                            "WHERE a.chat_id=? AND a.seq<? ORDER BY a.seq DESC LIMIT ?",
                            (cid_key, cursor_seq, page_sz + 1),
                        ).fetchall()
                else:
                    lim = page_sz + 1
                    seq_cond = " AND a.seq<?" if cursor_seq is not None else ""
                    null_params = (cursor_seq, lim) if cursor_seq is not None else (lim,)
                    null_rows = snapshot.execute(
                        f"SELECT {cols} FROM activity a JOIN connections c ON c.id=a.cid "
                        f"WHERE a.chat_id IS NULL{seq_cond} ORDER BY a.seq DESC LIMIT ?",
                        null_params,
                    ).fetchall()
                    empty_rows = snapshot.execute(
                        f"SELECT {cols} FROM activity a JOIN connections c ON c.id=a.cid "
                        f"WHERE a.chat_id=''{seq_cond} ORDER BY a.seq DESC LIMIT ?",
                        null_params,
                    ).fetchall()
                    rows = sorted((*null_rows, *empty_rows), key=lambda r: int(r["seq"]), reverse=True)[:lim]
                has_next_page = len(rows) > page_sz
                batch = rows[:page_sz]
                if not batch:
                    break
                for r in batch:
                    item = self._activity_row_to_dict(r)
                    combined_by_seq[int(r["seq"])] = item
                    fetched += 1
                    if str(item.get("action") or "") in hidden:
                        continue
                    tid = str(item.get("turnId") or "")
                    owner = item.get("cardId")
                    if (tid and tid in arch_cards) or (owner and owner in arch_cards):
                        continue
                    if owner or tid:
                        seen_turns.add(owner or tid)
                    else:
                        seen_turns.add(f"unassigned:{int(r['seq'])}")
                cursor_seq = int(batch[-1]["seq"])
                if len(seen_turns) >= turn_stop:
                    more_in_chat = has_next_page or len(seen_turns) > target_turns
                    break
                if not has_next_page:
                    more_in_chat = False
                    break
                more_in_chat = True
            chat_has_more[cid_key] = more_in_chat

        items = [combined_by_seq[k] for k in sorted(combined_by_seq, reverse=True)]
        return items, chat_has_more, has_more_chats

    def activity_for_archive(
        self,
        *,
        archived_chats: set[str] | None = None,
        archived_cards: set[str] | None = None,
        include_log: bool = False,
        limit: int = 5000,
        snapshot=None,
    ) -> list[dict]:
        """Indexed fetch of activity rows belonging to archived chats or archived turn IDs."""
        chats = sorted({str(c).strip() for c in (archived_chats or set()) if str(c or "").strip()})
        cards = sorted({str(t).strip() for t in (archived_cards or set()) if str(t or "").strip()})
        if not chats and not cards:
            return []
        if snapshot is None:
            with self.read_snapshot() as db:
                return self.activity_for_archive(
                    archived_chats=archived_chats, archived_cards=archived_cards,
                    include_log=include_log, limit=limit, snapshot=db,
                )
        cols = self._activity_select_cols(include_log)
        cap = max(1, min(10000, int(limit or 5000)))
        by_seq: dict[int, Any] = {}
        for col, vals in (("chat_id", chats), ("turn_id", cards), ("card_id", cards)):
            for i in range(0, len(vals), 400):
                chunk = vals[i:i + 400]
                marks = ",".join("?" for _ in chunk)
                for r in snapshot.execute(
                    f"SELECT {cols} FROM activity a JOIN connections c ON c.id=a.cid "
                    f"WHERE a.{col} IN ({marks}) ORDER BY a.seq DESC LIMIT ?",
                    (*chunk, cap),
                ).fetchall():
                    by_seq[int(r["seq"])] = r
        return [self._activity_row_to_dict(by_seq[k]) for k in sorted(by_seq, reverse=True)[:cap]]

    def delete_activity(
        self,
        *,
        ids: list[str] | None = None,
        chat_id: str | None = None,
        turn_id: str | None = None,
    ) -> int:
        """Delete matching rows from activity log (never touches local workspace files)."""
        deleted = 0
        with self.tx() as db:
            if chat_id:
                cur = db.execute("DELETE FROM activity WHERE chat_id=?", (str(chat_id),))
                deleted += int(cur.rowcount or 0)
            if turn_id:
                cur = db.execute("DELETE FROM activity WHERE turn_id=?", (str(turn_id),))
                deleted += int(cur.rowcount or 0)
            clean_ids = [int(x) for x in (ids or []) if str(x).isdigit()]
            if clean_ids:
                placeholders = ",".join("?" for _ in clean_ids)
                cur = db.execute(f"DELETE FROM activity WHERE seq IN ({placeholders})", clean_ids)
                deleted += int(cur.rowcount or 0)
        return deleted

    def record_engine_usage(self, record: dict) -> None:
        """Persist one multi-engine run's token usage and post-run remaining quota snapshot."""
        job_id = str(record.get("jobId") or record.get("job_id") or "").strip()
        if not job_id:
            return
        usage = record.get("tokenUsage") if isinstance(record.get("tokenUsage"), dict) else {}
        quota_after = record.get("quotaAfter") if isinstance(record.get("quotaAfter"), dict) else None
        started_ts = float(record.get("startedTs") or record.get("createdTs") or time.time())
        finished_ts = float(record.get("finishedTs") or time.time())
        duration_ms = int(record.get("durationMs") or max(0, round((finished_ts - started_ts) * 1000)))
        input_tok = int(usage.get("inputTokens") or 0)
        cached_tok = int(usage.get("cachedInputTokens") or 0)
        output_tok = int(usage.get("outputTokens") or 0)
        reasoning_tok = int(usage.get("reasoningTokens") or 0)
        total_tok = int(usage.get("totalTokens") or (input_tok + output_tok))
        cache_hit_pct = usage.get("cacheHitPct")
        if cache_hit_pct is None and input_tok > 0:
            cache_hit_pct = round((cached_tok / input_tok) * 100.0, 1)
        quota_json = json.dumps(quota_after, ensure_ascii=False) if quota_after else None
        summary_preview = str(record.get("summaryPreview") or "")[:24000]
        prompt_preview = str(record.get("promptPreview") or "")[:16000]
        full_log_path = str(record.get("fullLogPath") or "")[:500]
        prompt_summary = tuple(str(record.get(key) or "") for key in (
            "promptUiSummary", "promptUiSummaryModel", "promptUiSummaryStatus",
        ))
        take_summary = tuple(str(record.get(key) or "") for key in (
            "takeUiSummary", "takeUiSummaryModel", "takeUiSummaryStatus",
        ))
        with self.tx() as db:
            summary = db.execute(
                """SELECT ui_summary, ui_summary_model, ui_summary_status, ui_review_json,
                          prompt_ui_summary, prompt_ui_summary_model, prompt_ui_summary_status,
                          take_ui_summary, take_ui_summary_model, take_ui_summary_status,
                          ui_title, ui_title_model, ui_title_status
                   FROM engine_usage_records WHERE job_id=?""",
                (job_id,),
            ).fetchone()
            summary_fields = list(summary or ("",) * 13)
            if prompt_summary[2] and summary_fields[6] in ("", None, "pending"):
                summary_fields[4:7] = prompt_summary
            if take_summary[2] and summary_fields[9] in ("", None, "pending"):
                summary_fields[7:10] = take_summary
            db.execute(
                """INSERT OR REPLACE INTO engine_usage_records(
                    job_id, started_ts, finished_ts, project_id, engine, model, effort,
                    readonly, status, duration_ms, input_tokens, cached_input_tokens,
                    output_tokens, reasoning_tokens, total_tokens, cache_hit_pct,
                    quota_after_json, thread_id, summary_preview, prompt_preview, full_log_path,
                    ui_summary, ui_summary_model, ui_summary_status, ui_review_json,
                    prompt_ui_summary, prompt_ui_summary_model, prompt_ui_summary_status,
                    take_ui_summary, take_ui_summary_model, take_ui_summary_status,
                    ui_title, ui_title_model, ui_title_status, assistant_preview, changed_files_json, sub_steps_json, is_review
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    job_id,
                    started_ts,
                    finished_ts,
                    str(record.get("projectId") or ""),
                    str(record.get("engine") or ""),
                    str(record.get("model") or ""),
                    str(record.get("effort") or ""),
                    1 if record.get("readonly", True) else 0,
                    str(record.get("status") or "completed"),
                    duration_ms,
                    input_tok,
                    cached_tok,
                    output_tok,
                    reasoning_tok,
                    total_tok,
                    float(cache_hit_pct) if isinstance(cache_hit_pct, (int, float)) else None,
                    quota_json,
                    str(record.get("threadId") or ""),
                    summary_preview,
                    prompt_preview,
                    full_log_path,
                    *summary_fields,
                    str(record.get("assistantPreview") or "")[:24000],
                    json.dumps(record.get("changedFiles") or [], ensure_ascii=False),
                    compact_sub_steps_json(record.get("subSteps")),
                    1 if record.get("isReview") else 0,
                ),
            )
            db.execute("DELETE FROM engine_live_prompts WHERE job_id=?", (job_id,))
            self._bump_state_meta(db)

    def update_engine_usage_summary(
        self,
        job_id: str,
        summary: str,
        model: str,
        status: str,
        review: dict | None = None,
        *,
        allow_retry: bool = False,
    ) -> bool:
        review_json = json.dumps(review, ensure_ascii=False) if isinstance(review, dict) and review else ""
        with self.tx() as db:
            if allow_retry:
                updated = db.execute(
                    """UPDATE engine_usage_records
                       SET ui_summary=?, ui_summary_model=?, ui_summary_status=?, ui_review_json=?
                       WHERE job_id=? AND ui_summary_status != 'ready'""",
                    (summary, model, status, review_json, job_id),
                ).rowcount > 0
            else:
                updated = db.execute(
                    """UPDATE engine_usage_records
                       SET ui_summary=?, ui_summary_model=?, ui_summary_status=?, ui_review_json=?
                       WHERE job_id=?""",
                    (summary, model, status, review_json, job_id),
                ).rowcount > 0
            if updated:
                self._bump_state_meta(db)
            return updated

    @staticmethod
    def _parse_review_json(raw: Any) -> dict | None:
        if not raw:
            return None
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            return None
        return parsed if isinstance(parsed, dict) else None

    def update_engine_usage_prompt_summary(
        self, job_id: str, summary: str, model: str, status: str, *, allow_retry: bool = False,
    ) -> bool:
        with self.tx() as db:
            return self._update_engine_usage_prompt_summary(db, job_id, summary, model, status, allow_retry=allow_retry)

    @classmethod
    def _update_engine_usage_prompt_summary(
        cls, db, job_id: str, summary: str, model: str, status: str, *, allow_retry: bool = False,
    ) -> bool:
        if allow_retry:
            updated = db.execute(
                """UPDATE engine_usage_records
                   SET prompt_ui_summary=?, prompt_ui_summary_model=?, prompt_ui_summary_status=?
                   WHERE job_id=? AND prompt_ui_summary_status != 'ready'""",
                (summary, model, status, job_id),
            ).rowcount > 0
        else:
            updated = db.execute(
                """UPDATE engine_usage_records
                   SET prompt_ui_summary=?, prompt_ui_summary_model=?, prompt_ui_summary_status=?
                   WHERE job_id=? AND (prompt_ui_summary_status IN ('', 'pending') OR ? != 'pending')""",
                (summary, model, status, job_id, status),
            ).rowcount > 0
        if updated:
            cls._bump_state_meta(db)
        return updated

    def update_engine_usage_take_summary(
        self, job_id: str, summary: str, model: str, status: str, *, allow_retry: bool = False,
    ) -> bool:
        with self.tx() as db:
            return self._update_engine_usage_take_summary(db, job_id, summary, model, status, allow_retry=allow_retry)

    @classmethod
    def _update_engine_usage_take_summary(
        cls, db, job_id: str, summary: str, model: str, status: str, *, allow_retry: bool = False,
    ) -> bool:
        if allow_retry:
            updated = db.execute(
                """UPDATE engine_usage_records
                   SET take_ui_summary=?, take_ui_summary_model=?, take_ui_summary_status=?
                   WHERE job_id=? AND take_ui_summary_status != 'ready'""",
                (summary, model, status, job_id),
            ).rowcount > 0
        else:
            updated = db.execute(
                """UPDATE engine_usage_records
                   SET take_ui_summary=?, take_ui_summary_model=?, take_ui_summary_status=?
                   WHERE job_id=? AND (take_ui_summary_status IN ('', 'pending') OR ? != 'pending')""",
                (summary, model, status, job_id, status),
            ).rowcount > 0
        if updated:
            cls._bump_state_meta(db)
        return updated

    def engine_live_runtime_key(self) -> str:
        runtime = read_json(self.directory / "runtime.json", {})
        nonce = str(runtime.get("nonce") or "") if isinstance(runtime, dict) else ""
        return hashlib.sha256(nonce.encode("utf-8")).hexdigest() if nonce else ""

    def publish_engine_prompt_summary(self, projection: dict, runtime_key: str, call_id: str = "") -> None:
        job_id = projection["jobId"]
        has_prompt = "promptUiSummaryStatus" in projection
        has_take = "takeUiSummaryStatus" in projection
        with self.tx() as db:
            exists_in_usage = db.execute(
                "SELECT 1 FROM engine_usage_records WHERE job_id=?",
                (job_id,),
            ).fetchone() is not None
            if exists_in_usage:
                if has_prompt:
                    self._update_engine_usage_prompt_summary(
                        db,
                        job_id,
                        str(projection.get("promptUiSummary") or ""),
                        str(projection.get("promptUiSummaryModel") or ""),
                        str(projection.get("promptUiSummaryStatus") or ""),
                    )
                if has_take:
                    self._update_engine_usage_take_summary(
                        db,
                        job_id,
                        str(projection.get("takeUiSummary") or ""),
                        str(projection.get("takeUiSummaryModel") or ""),
                        str(projection.get("takeUiSummaryStatus") or ""),
                    )
                return
            if runtime_key != self.engine_live_runtime_key():
                return
            db.execute("DELETE FROM engine_live_prompts WHERE runtime_key<>?", (runtime_key,))
            existing_row = db.execute(
                "SELECT projection_json FROM engine_live_prompts WHERE job_id=? AND runtime_key=?",
                (job_id, runtime_key),
            ).fetchone()
            merged: dict = {}
            if existing_row and existing_row["projection_json"]:
                try:
                    parsed = json.loads(existing_row["projection_json"])
                    if isinstance(parsed, dict):
                        merged = parsed
                except Exception:
                    merged = {}
            summary_keys = {
                "promptUiSummary", "promptUiSummaryModel", "promptUiSummaryStatus",
                "takeUiSummary", "takeUiSummaryModel", "takeUiSummaryStatus",
            }
            for k, v in projection.items():
                if k in summary_keys:
                    continue
                if k in ("model", "effort") and k in merged:
                    old_norm = str(merged.get(k) or "").strip().lower()
                    new_norm = str(v or "").strip().lower()
                    if new_norm == "auto" and old_norm != "auto":
                        continue
                if (
                    k not in merged
                    or v not in (None, "")
                    or (k == "effort" and str(merged.get("effort") or "").strip().lower() == "auto" and v == "")
                ):
                    merged[k] = v
            for fields in (
                ("promptUiSummary", "promptUiSummaryModel", "promptUiSummaryStatus"),
                ("takeUiSummary", "takeUiSummaryModel", "takeUiSummaryStatus"),
            ):
                status_key = fields[2]
                if status_key in projection:
                    new_status = str(projection.get(status_key) or "")
                    old_status = str(merged.get(status_key) or "")
                    if new_status and (old_status in ("", "pending") or new_status != "pending"):
                        for fk in fields:
                            merged[fk] = str(projection.get(fk) or "")
            db.execute(
                "INSERT OR REPLACE INTO engine_live_prompts(job_id, runtime_key, projection_json) VALUES (?,?,?)",
                (job_id, runtime_key, json.dumps(merged, ensure_ascii=False)),
            )
            if call_id:
                cur_row = db.execute("SELECT job_id FROM active_tool_calls WHERE id=?", (call_id,)).fetchone()
                if cur_row is not None:
                    existing_raw = str(cur_row["job_id"] or "").strip()
                    existing_ids = [s.strip() for s in existing_raw.split(",") if s.strip()]
                    if job_id not in existing_ids:
                        new_val = ",".join([*existing_ids, job_id]) if existing_ids else job_id
                        db.execute("UPDATE active_tool_calls SET job_id=? WHERE id=?", (new_val, call_id))
            self._bump_state_meta(db)

    def list_live_engine_prompts(self, *, snapshot=None) -> list[dict]:
        from contextlib import nullcontext
        runtime_key = self.engine_live_runtime_key()
        with (nullcontext(snapshot) if snapshot is not None else self.read_snapshot()) as db:
            rows = db.execute("SELECT projection_json FROM engine_live_prompts WHERE runtime_key=?", (runtime_key,))
            return [json.loads(row["projection_json"]) for row in rows]

    def update_engine_usage_title(self, job_id: str, title: str, model: str, status: str) -> bool:
        with self.tx() as db:
            updated = db.execute(
                """UPDATE engine_usage_records SET ui_title=?, ui_title_model=?, ui_title_status=?
                   WHERE job_id=?""",
                (title, model, status, job_id),
            ).rowcount > 0
            if updated:
                self._bump_state_meta(db)
            return updated

    def reap_stale_gemini_web_usage(self, *, max_age_sec: float = 1800.0) -> int:
        """Close out stale gemini_web rows stuck in 'running' past max_age_sec."""
        cutoff = time.time() - max(60.0, float(max_age_sec or 1800.0))
        with self.tx() as db:
            cur = db.execute(
                """
                UPDATE engine_usage_records
                   SET status = CASE
                                    WHEN trim(coalesce(summary_preview, '')) != '' THEN 'completed'
                                    ELSE 'interrupted'
                                END
                 WHERE engine IN ('gemini_web', 'gemini_web_2')
                   AND status = 'running'
                   AND finished_ts > 0
                   AND finished_ts < ?
                """,
                (cutoff,),
            )
            updated = int(cur.rowcount or 0)
            if updated:
                self._bump_state_meta(db)
            return updated

    def list_engine_usage(
        self, *, limit: int = 200, project_id: str | None = None, job_ids: set[str] | None = None,
        include_handoff_content: bool = False, include_previews: bool = True,
        time_window: tuple[float, float] | None = None, snapshot=None,
    ) -> list[dict]:
        """List persisted multi-engine token usage & post-run remaining quota records (newest first)."""
        raw_limit = 200 if limit is None or isinstance(limit, bool) else limit
        try:
            parsed_limit = int(raw_limit)
        except (TypeError, ValueError, OverflowError):
            parsed_limit = 200
        cap = max(1, min(1000, parsed_limit or 200))
        valid_window: tuple[float, float] | None = None
        if isinstance(time_window, (tuple, list)) and len(time_window) == 2:
            t0_raw, t1_raw = time_window
            if not isinstance(t0_raw, bool) and not isinstance(t1_raw, bool):
                try:
                    t_start, t_end = float(t0_raw), float(t1_raw)
                except (TypeError, ValueError, OverflowError):
                    pass
                else:
                    if math.isfinite(t_start) and math.isfinite(t_end):
                        valid_window = (t_start, t_end)
        now_ts = time.time()
        select_cols = (
            "*"
            if include_previews
            else (
                "job_id, started_ts, finished_ts, project_id, engine, model, effort, readonly, "
                "status, duration_ms, input_tokens, cached_input_tokens, output_tokens, "
                "reasoning_tokens, total_tokens, cache_hit_pct, quota_after_json, thread_id, "
                "full_log_path, ui_summary, ui_summary_model, ui_summary_status, ui_review_json, "
                "prompt_ui_summary, prompt_ui_summary_model, prompt_ui_summary_status, "
                "take_ui_summary, take_ui_summary_model, take_ui_summary_status, "
                "ui_title, ui_title_model, ui_title_status, changed_files_json, "
                "CASE WHEN trim(coalesce(summary_preview, '')) != '' THEN 1 ELSE 0 END AS _has_summary"
            )
        )
        from contextlib import nullcontext
        ctx = nullcontext(snapshot) if snapshot is not None else self.read_snapshot()
        with ctx as db:
            if valid_window is not None:
                by_jid: dict[str, Any] = {}
                t_start, t_end = valid_window
                project_clause = " AND project_id = ?" if project_id else ""
                p_args = (str(project_id),) if project_id else ()
                win_rows = db.execute(
                    f"SELECT {select_cols} FROM engine_usage_records WHERE job_id IN ("
                    f"SELECT job_id FROM engine_usage_records WHERE finished_ts BETWEEN ? AND ?{project_clause} "
                    "UNION "
                    f"SELECT job_id FROM engine_usage_records WHERE started_ts BETWEEN ? AND ?{project_clause}"
                    ") ORDER BY finished_ts DESC LIMIT ?",
                    (t_start, t_end, *p_args, t_start, t_end, *p_args, cap),
                ).fetchall()
                for row in win_rows:
                    by_jid[str(row["job_id"])] = row
                if job_ids:
                    for row in fetch_rows_by_job_ids(db, select_cols, job_ids):
                        by_jid[str(row["job_id"])] = row
                rows = list(by_jid.values())
            elif job_ids is not None:
                rows = fetch_rows_by_job_ids(db, select_cols, job_ids)
            elif project_id:
                rows = db.execute(
                    f"SELECT {select_cols} FROM engine_usage_records WHERE project_id=? ORDER BY finished_ts DESC LIMIT ?",
                    (str(project_id), cap),
                ).fetchall()
            else:
                rows = db.execute(
                    f"SELECT {select_cols} FROM engine_usage_records ORDER BY finished_ts DESC LIMIT ?",
                    (cap,),
                ).fetchall()
        if job_ids:
            if project_id:
                rows = [row for row in rows if row["project_id"] == str(project_id)]
            rows.sort(key=lambda row: row["finished_ts"], reverse=True)
        has_stale_gw = False
        out: list[dict] = []
        for r in rows:
            row_status = r["status"] or ""
            if is_stale_gemini_web_row(r, now_ts):
                has_stale_gw = True
                has_summary = (
                    bool(str(r["summary_preview"] or "").strip())
                    if include_previews
                    else bool(r["_has_summary"])
                )
                row_status = "completed" if has_summary else "interrupted"
            out.append(usage_row_to_dict(
                r, row_status=row_status, include_previews=include_previews,
                include_handoff_content=include_handoff_content,
                parse_review_json=self._parse_review_json, stamp_fn=stamp,
            ))
        if has_stale_gw:
            try:
                self.reap_stale_gemini_web_usage(max_age_sec=1800.0)
            except Exception as exc:
                should_warn = False
                with self._stale_reap_lock:
                    self._stale_reap_failures += 1
                    failure_count = self._stale_reap_failures
                    warn_now = time.monotonic()
                    if failure_count == 1 or (warn_now - self._last_stale_reap_warn_ts) >= 60.0:
                        self._last_stale_reap_warn_ts = warn_now
                        should_warn = True
                if should_warn:
                    logger.warning(
                        "reap_stale_gemini_web_usage failed (%s: %s); total failures=%d",
                        type(exc).__name__,
                        exc,
                        failure_count,
                    )
        return out


_STORE_CLS = Store


def get_store(path, note_instance: str = "") -> Store:
    """Return a cached process-wide Store instance for (normalized path, note_instance)."""
    inst = str(note_instance or "")
    if Store is not _STORE_CLS:
        return Store(path, note_instance=inst)
    key = _store_cache_key(path, inst)
    if key is None:
        return Store(path, note_instance=inst)
    norm_path = key[0]
    evicted: Store | None = None
    try:
        with _STORE_CACHE_LOCK:
            entry = _STORE_CACHE.get(key)
            if entry is not None:
                cached_store, cached_ident = entry
                cur_ident = _store_file_identity(norm_path)
                if (
                    not cached_store._closed
                    and cached_ident is not None
                    and cur_ident == cached_ident
                ):
                    return cached_store
                _STORE_CACHE.pop(key, None)
                evicted = cached_store
            store = Store(path, note_instance=inst)
            store._cache_key = key
            _STORE_CACHE[key] = (store, _store_file_identity(norm_path))
            return store
    finally:
        if evicted is not None:
            try:
                evicted.close()
            except Exception:
                pass


def clear_store_cache(path=None) -> None:
    """Evict and close cached Store instances (all, or those matching path)."""
    evicted: list[Store] = []
    norm_target = (
        os.path.normcase(os.path.abspath(str(path)))
        if path is not None and str(path)
        else None
    )
    with _STORE_CACHE_LOCK:
        if norm_target is None:
            evicted = [entry[0] for entry in _STORE_CACHE.values()]
            _STORE_CACHE.clear()
        else:
            for key in [k for k in _STORE_CACHE if k[0] == norm_target]:
                entry = _STORE_CACHE.pop(key, None)
                if entry is not None:
                    evicted.append(entry[0])
    for store in evicted:
        try:
            store.close()
        except Exception:
            pass
