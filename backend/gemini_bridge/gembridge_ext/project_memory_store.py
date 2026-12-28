"""Project-local memory. The registry is the only authority for workspace roots."""
from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid

from . import hud_card_marks
from .project_memory_search import _literal, build_recall, fallback_bigrams, rank_candidates, split_query
from .workspace_memory import _workspace_key

UNASSIGNED = "__unassigned__"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS scope_identity(
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), project_id TEXT NOT NULL, workspace_key TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS modules(
 module_id TEXT PRIMARY KEY, parent_id TEXT REFERENCES modules, name TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('candidate','active','removed')),
 merged_into TEXT REFERENCES modules, CHECK(module_id IS NOT merged_into));
CREATE UNIQUE INDEX IF NOT EXISTS live_names ON modules(ifnull(parent_id,''),name COLLATE NOCASE)
 WHERE merged_into IS NULL;
CREATE TABLE IF NOT EXISTS module_aliases(
 module_id TEXT REFERENCES modules, alias TEXT COLLATE NOCASE, PRIMARY KEY(module_id,alias));
CREATE TABLE IF NOT EXISTS memory_cycles(
 cycle_id TEXT PRIMARY KEY, card_key TEXT NOT NULL, chat_id TEXT NOT NULL,
 started_at REAL NOT NULL, occurred_at REAL NOT NULL, time_source TEXT NOT NULL,
 kind_flags TEXT NOT NULL, excerpt TEXT NOT NULL, source_hash TEXT NOT NULL,
 boundary TEXT NOT NULL, visible INTEGER NOT NULL DEFAULT 1, shared INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS by_time ON memory_cycles(visible,occurred_at DESC);
CREATE INDEX IF NOT EXISTS by_card ON memory_cycles(card_key,chat_id);
CREATE TABLE IF NOT EXISTS cycle_sources(
 cycle_id TEXT REFERENCES memory_cycles ON DELETE CASCADE, position INTEGER, source_type TEXT,
 source_id TEXT, occurred_at REAL, payload TEXT NOT NULL, PRIMARY KEY(cycle_id,position));
CREATE INDEX IF NOT EXISTS by_source_time ON cycle_sources(occurred_at,cycle_id);
CREATE TABLE IF NOT EXISTS cycle_digests(
 cycle_id TEXT PRIMARY KEY REFERENCES memory_cycles ON DELETE CASCADE, status TEXT DEFAULT 'pending',
 digest_json TEXT, input_mode TEXT, source_hash TEXT, source_turn_count INTEGER, used_turn_count INTEGER,
 model TEXT, generated_at REAL, error_code TEXT, schema_version INTEGER DEFAULT 1, manual INTEGER DEFAULT 0,
 total_tokens INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_digest_ready ON cycle_digests(cycle_id) WHERE status='ready';
CREATE TABLE IF NOT EXISTS cycle_modules(
 cycle_id TEXT REFERENCES memory_cycles ON DELETE CASCADE, module_id TEXT REFERENCES modules,
 locked INTEGER NOT NULL DEFAULT 0, method TEXT NOT NULL DEFAULT 'auto', PRIMARY KEY(cycle_id,module_id));
CREATE INDEX IF NOT EXISTS by_module ON cycle_modules(module_id,cycle_id);
CREATE TABLE IF NOT EXISTS event_files(
 cycle_id TEXT REFERENCES memory_cycles ON DELETE CASCADE, source_id TEXT, path TEXT COLLATE NOCASE,
 change_kind TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(cycle_id,source_id,path));
CREATE INDEX IF NOT EXISTS by_path ON event_files(path,cycle_id);
"""


def resolve_scope(state_dir, project_id):
    state = Path(state_dir).resolve()
    if not isinstance(project_id, str) or not project_id.strip() or project_id != project_id.strip():
        raise ValueError("Explicit project_id required")
    if project_id == UNASSIGNED:
        return UNASSIGNED, ""
    registry = json.loads((state / "projects.json").read_text(encoding="utf-8-sig"))
    project = registry["projects"].get(project_id)
    root = (project.get("root") or project.get("path")) if isinstance(project, dict) else None
    if not root or not Path(root).is_absolute():
        raise ValueError("Unknown project or invalid workspace")
    key = _workspace_key(root)
    return hashlib.sha256(f"{project_id}\0{key}".encode()).hexdigest(), key


def _path(value):
    return str(value).replace("\\", "/").removeprefix("./")


_KIND_RANK = {"": 0, "modified": 1, "added": 2, "deleted": 3}


def merge_file_kind(current, incoming):
    inc = incoming if incoming in ("added", "modified", "deleted") else ""
    return inc if _KIND_RANK.get(inc, 0) > _KIND_RANK.get(current, 0) else current


def tally_file_counts(path_kinds):
    counts = {"modified": 0, "added": 0, "deleted": 0}
    for kind in path_kinds.values():
        counts[kind if kind in counts else "modified"] += 1
    return counts


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _resolve(db, module_id):
    seen = set()
    while module_id not in seen:
        seen.add(module_id)
        row = db.execute("SELECT * FROM modules WHERE module_id=?", (module_id,)).fetchone()
        if not row:
            raise ValueError("Unknown module")
        if not row["merged_into"]:
            return row
        module_id = row["merged_into"]
    raise ValueError("Circular module redirect")


def _module_ids(db, module_id):
    mid = _resolve(db, module_id)["module_id"]
    return [mid, *(r[0] for r in db.execute(
        "SELECT module_id FROM modules WHERE parent_id=? AND merged_into IS NULL", (mid,)))]


class ProjectMemoryStore:
    def __init__(self, state_dir, project_id):
        self.state = Path(state_dir).resolve()
        self.project_id = project_id
        self.scope, self.workspace_key = resolve_scope(self.state, project_id)
        self.db_path = self.state / "project_memory" / self.scope / "memory.sqlite3"
        self._guard()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection(write=True, init=True) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(_SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            ef_cols = {r[1] for r in db.execute("PRAGMA table_info(event_files)").fetchall()}
            if "change_kind" not in ef_cols:
                db.execute("ALTER TABLE event_files ADD COLUMN change_kind TEXT NOT NULL DEFAULT ''")
            digest_cols = {r[1] for r in db.execute("PRAGMA table_info(cycle_digests)")}
            if "total_tokens" not in digest_cols:
                db.execute("ALTER TABLE cycle_digests ADD COLUMN total_tokens INTEGER NOT NULL DEFAULT 0")
            db.execute("INSERT OR IGNORE INTO scope_identity VALUES(1,?,?)", (project_id, self.workspace_key))
            self._identity(db)
            self._create_fts(db)
            repaired = db.execute("""UPDATE cycle_digests SET status='ready'
                WHERE status='pending' AND digest_json IS NOT NULL AND trim(digest_json)!=''""")
            if repaired.rowcount:
                self._index(db)

    def _guard(self):
        for suffix in ("", "-wal", "-shm", "-journal"):
            file = Path(str(self.db_path) + suffix)
            if file.resolve() != file or file.is_symlink() or (file.exists() and file.stat().st_nlink > 1):
                raise ValueError("Unsafe project memory path")

    def _identity(self, db):
        if tuple(db.execute("SELECT project_id,workspace_key FROM scope_identity").fetchone()) != (
                self.project_id, self.workspace_key):
            raise ValueError("Wrong project memory database")

    @contextmanager
    def connection(self, *, write=False, init=False):
        self._guard()
        if resolve_scope(self.state, self.project_id) != (self.scope, self.workspace_key):
            raise ValueError("Workspace binding changed")
        db = sqlite3.connect(self.db_path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                if not init:
                    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                    self._identity(db)
                yield db
        finally:
            db.close()

    def create_module(self, name, parent_id=None, *, status="candidate"):
        name = name.strip()
        if not name or self.project_id == UNASSIGNED:
            raise ValueError("A named project module is required")
        mid = uuid.uuid4().hex
        with self.connection(write=True) as db:
            if parent_id is not None:
                parent = _resolve(db, parent_id)
                if parent["parent_id"] or parent["status"] == "removed":
                    raise ValueError("Only two levels are allowed")
                parent_id = parent["module_id"]
            db.execute("INSERT INTO modules VALUES(?,?,?,?,NULL)", (mid, parent_id, name, status))
        return mid

    def get_module(self, module_id):
        with self.connection() as db:
            item = dict(_resolve(db, module_id))
            item["aliases"] = [r[0] for r in db.execute(
                "SELECT alias FROM module_aliases WHERE module_id=? ORDER BY alias", (item["module_id"],))]
            return item

    def rename_module(self, module_id, name):
        if not name.strip():
            raise ValueError("Empty name")
        with self.connection(write=True) as db:
            row = _resolve(db, module_id)
            mid = row["module_id"]
            db.execute("INSERT OR IGNORE INTO module_aliases VALUES(?,?)", (mid, row["name"]))
            db.execute("UPDATE modules SET name=? WHERE module_id=?", (name.strip(), mid))

    def set_module_status(self, module_id, status):
        with self.connection(write=True) as db:
            mid = _resolve(db, module_id)["module_id"]
            db.execute("UPDATE modules SET status=? WHERE module_id=?", (status, mid))

    def remove_module(self, module_id):
        with self.connection(write=True) as db:
            mid = _resolve(db, module_id)["module_id"]
            db.execute("UPDATE modules SET status='removed' WHERE module_id=?", (mid,))
            db.execute("UPDATE modules SET status='removed' WHERE parent_id=? AND status!='removed'", (mid,))

    def restore_module(self, module_id):
        with self.connection(write=True) as db:
            row = _resolve(db, module_id)
            mid = row["module_id"]
            if row["parent_id"]:
                parent = _resolve(db, row["parent_id"])
                if parent["status"] == "removed":
                    db.execute("UPDATE modules SET status='active' WHERE module_id=?", (parent["module_id"],))
            db.execute("UPDATE modules SET status='active' WHERE module_id=?", (mid,))

    def merge_modules(self, source_id, target_id):
        with self.connection(write=True) as db:
            src, dst = _resolve(db, source_id), _resolve(db, target_id)
            a, b = src["module_id"], dst["module_id"]
            if a == b or bool(src["parent_id"]) != bool(dst["parent_id"]) or dst["status"] == "removed":
                raise ValueError("Invalid module merge")
            # A conflicting child name aborts the whole transaction.
            db.execute("UPDATE modules SET parent_id=? WHERE parent_id=?", (b, a))
            db.execute("INSERT OR IGNORE INTO module_aliases VALUES(?,?)", (b, src["name"]))
            db.execute("INSERT OR IGNORE INTO module_aliases SELECT ?,alias FROM module_aliases WHERE module_id=?",
                       (b, a))
            db.execute("DELETE FROM module_aliases WHERE module_id=?", (a,))
            db.execute("""INSERT INTO cycle_modules SELECT cycle_id,?,locked,method FROM cycle_modules
                WHERE module_id=? ON CONFLICT(cycle_id,module_id) DO UPDATE SET
                method=CASE WHEN excluded.locked THEN excluded.method ELSE method END,
                locked=max(locked,excluded.locked)""", (b, a))
            db.execute("DELETE FROM cycle_modules WHERE module_id=?", (a,))
            db.execute("UPDATE modules SET merged_into=? WHERE module_id=? OR merged_into=?", (b, a, a))
            return b

    def assign_card(self, card_key, module_ids, *, locked=True, chat_id=None, clear_auto=False):
        with self.connection(write=True) as db:
            rows = db.execute("SELECT cycle_id,chat_id FROM memory_cycles WHERE card_key=? AND visible=1 "
                              "AND (? IS NULL OR chat_id=?)", (card_key, chat_id, chat_id)).fetchall()
            if len({r[1] for r in rows}) != 1:
                raise ValueError("Missing or ambiguous card")
            modules = [_resolve(db, mid) for mid in module_ids]
            if (not modules and (locked or not clear_auto)) or any(m["status"] == "removed" for m in modules):
                raise ValueError("Select a live module")
            previous = set()
            for cid, _ in rows:
                if not locked and db.execute("SELECT 1 FROM cycle_modules WHERE cycle_id=? AND locked", (cid,)).fetchone():
                    continue
                if not locked:
                    previous.update(mid for mid, in db.execute(
                        "SELECT module_id FROM cycle_modules WHERE cycle_id=?", (cid,)))
                db.execute("DELETE FROM cycle_modules WHERE cycle_id=?", (cid,))
                db.executemany("INSERT OR IGNORE INTO cycle_modules VALUES(?,?,?,?)", [
                    (cid, m["module_id"], int(locked), "manual" if locked else "auto") for m in modules])
            # Only prune displaced candidates, leaves before parents. Keep merge targets intact.
            for mid, in db.execute("""SELECT module_id FROM modules WHERE status='candidate'
                    AND merged_into IS NULL AND module_id IN (SELECT value FROM json_each(?))
                    ORDER BY parent_id IS NULL""", (_json(sorted(previous)),)).fetchall():
                if not db.execute("""SELECT 1 FROM cycle_modules WHERE module_id=?
                        UNION ALL SELECT 1 FROM modules WHERE parent_id=? OR merged_into=?""", (mid, mid, mid)).fetchone():
                    db.execute("DELETE FROM module_aliases WHERE module_id=?", (mid,))
                    db.execute("DELETE FROM modules WHERE module_id=?", (mid,))
            for m in modules:
                mid = m["module_id"]
                count = db.execute("""SELECT count(*) FROM (SELECT DISTINCT chat_id,card_key
                    FROM memory_cycles JOIN cycle_modules USING(cycle_id) WHERE visible AND module_id=?)""",
                                   (mid,)).fetchone()[0]
                if locked or count >= 2:
                    db.execute("UPDATE modules SET status='active' WHERE module_id=? AND status='candidate'", (mid,))

    @staticmethod
    def _create_fts(db):
        try:
            db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5("
                       "cycle_id UNINDEXED, body, tokenize='trigram')")
        except sqlite3.OperationalError as exc:
            if "tokenizer" not in str(exc):
                raise
            db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(cycle_id UNINDEXED,body)")

    @classmethod
    def _index(cls, db, cid=None):
        sql = ("""INSERT INTO memory_fts(rowid,cycle_id,body) SELECT c.rowid,c.cycle_id, c.excerpt || char(10) ||
            coalesce(CASE WHEN d.status='ready' THEN d.digest_json END,'') FROM memory_cycles c
            LEFT JOIN cycle_digests d USING(cycle_id) WHERE c.visible""")
        try:
            if cid is None:
                db.execute("DELETE FROM memory_fts")
            else:
                db.execute("DELETE FROM memory_fts WHERE rowid=(SELECT rowid FROM memory_cycles WHERE cycle_id=?)", (cid,))
            db.execute(sql + (" AND c.cycle_id=?" if cid else ""), (cid,) if cid else ())
        except sqlite3.DatabaseError:
            db.execute("DROP TABLE IF EXISTS memory_fts")
            cls._create_fts(db)
            db.execute(sql)

    def rebuild_derived_index(self):
        with self.connection(write=True) as db:
            self._index(db)

    def write_cycle(self, db, fact):
        if fact["project_id"] != self.project_id:
            raise ValueError("Cross-project cycle")
        cid = fact["cycle_id"]
        fingerprint = hashlib.sha256(_json(fact).encode()).hexdigest()
        old = db.execute("SELECT source_hash,visible FROM memory_cycles WHERE cycle_id=?", (cid,)).fetchone()
        if old and old[0] == fingerprint and old[1]:
            return False
        db.execute("""INSERT INTO memory_cycles VALUES(?,?,?,?,?,?,?,?,?,?,1,?)
            ON CONFLICT(cycle_id) DO UPDATE SET started_at=excluded.started_at,occurred_at=excluded.occurred_at,
            time_source=excluded.time_source,kind_flags=excluded.kind_flags,excerpt=excluded.excerpt,
            source_hash=excluded.source_hash,boundary=excluded.boundary,visible=1,shared=excluded.shared""",
                   (cid, fact["card_key"], fact["chat_id"], fact["started_at"], fact["occurred_at"],
                    fact["time_source"], _json(fact["kind_flags"]), fact["excerpt"], fingerprint,
                    fact["boundary"], int(fact.get("shared", False))))
        db.execute("DELETE FROM cycle_sources WHERE cycle_id=?", (cid,))
        db.execute("DELETE FROM event_files WHERE cycle_id=?", (cid,))
        for pos, src in enumerate(fact["sources"]):
            db.execute("INSERT INTO cycle_sources VALUES(?,?,?,?,?,?)",
                       (cid, pos, src["type"], src["id"], src["at"], _json(src)))
            raw_kinds = src.get("file_kinds") if isinstance(src.get("file_kinds"), dict) else {}
            norm_kinds = {_path(k).casefold(): str(v or "").strip().lower() for k, v in raw_kinds.items()}
            db.executemany(
                "INSERT OR IGNORE INTO event_files(cycle_id,source_id,path,change_kind) VALUES(?,?,?,?)",
                [(cid, src["id"], p, norm_kinds.get(p.casefold(), ""))
                 for raw in src.get("changed_files", []) if (p := _path(raw))],
            )
        db.execute("""UPDATE cycle_digests SET status='pending' WHERE cycle_id=?
            AND (digest_json IS NULL OR trim(digest_json)='')""", (cid,))
        if not old:
            db.execute("""INSERT OR IGNORE INTO cycle_modules SELECT ?,module_id,1,'manual'
                FROM cycle_modules JOIN memory_cycles USING(cycle_id)
                WHERE chat_id=? AND card_key=? AND locked AND visible""", (cid, fact["chat_id"], fact["card_key"]))
        self._index(db, cid)
        return True

    def upsert_cycle(self, fact):
        with self.connection(write=True) as db:
            return self.write_cycle(db, fact)

    def _marked(self, rows, starred_only=False):
        items = [dict(r) for r in rows]
        marks = hud_card_marks.get_marks_map(self.state, [r["card_key"] for r in items if not r["shared"]])
        for item in items:
            mark = {} if item["shared"] else marks.get(item["card_key"], {})
            item.update(starred=bool(mark.get("starred")), note=mark.get("note", ""))
        return [r for r in items if r["starred"]] if starred_only else items

    def _read(self, db, rows):
        return self._complete(db, self._marked(rows))

    @staticmethod
    def _complete(db, items, *, include_files=True, include_modules=True, include_file_kinds=False):
        for item in items:
            if isinstance(item.get("kind_flags"), str):
                item["kind_flags"] = json.loads(item["kind_flags"])
            if include_files:
                item["changed_files"] = []
                item["file_counts"] = {"modified": 0, "added": 0, "deleted": 0}
                if include_file_kinds:
                    item["_file_kinds"] = {}
            if include_modules:
                item["module_ids"] = []
        ids = {r["cycle_id"]: r for r in items}
        keys = list(ids)
        has_kind = include_files and any(r[1] == "change_kind" for r in db.execute("PRAGMA table_info(event_files)"))
        for start in range(0, len(keys), 400):
            batch = _json(keys[start:start + 400])
            if include_files:
                by_cycle = defaultdict(dict)
                names_by_cycle = defaultdict(dict)
                sql = ("SELECT cycle_id,path,change_kind FROM event_files WHERE cycle_id IN "
                       "(SELECT value FROM json_each(?)) ORDER BY path"
                       if has_kind else
                       "SELECT cycle_id,path,'' FROM event_files WHERE cycle_id IN "
                       "(SELECT value FROM json_each(?)) ORDER BY path")
                for cid, path, kind in db.execute(sql, (batch,)):
                    low = path.casefold()
                    names_by_cycle[cid].setdefault(low, path)
                    by_cycle[cid][low] = merge_file_kind(by_cycle[cid].get(low, ""), str(kind or "").strip().lower())
                for cid, kind_map in by_cycle.items():
                    ids[cid]["changed_files"] = sorted(names_by_cycle[cid].values())
                    ids[cid]["file_counts"] = tally_file_counts(kind_map)
                    if include_file_kinds:
                        ids[cid]["_file_kinds"] = kind_map
            if include_modules:
                for cid, mid in db.execute("SELECT cycle_id,module_id FROM cycle_modules WHERE cycle_id IN "
                                           "(SELECT value FROM json_each(?)) ORDER BY module_id", (batch,)):
                    ids[cid]["module_ids"].append(mid)
        return items

    @staticmethod
    def _select_cycles(summarized_only, include_excerpt, ranked=False):
        columns = "c.*" if include_excerpt else (
            "c.cycle_id,c.card_key,c.chat_id,c.started_at,c.occurred_at,c.time_source,"
            "c.kind_flags,c.source_hash,c.boundary,c.visible,c.shared")
        join = ""
        if summarized_only:
            columns += ", d.status AS _d_status, d.digest_json AS _d_json, d.input_mode AS _d_input_mode, d.model AS _d_model"
            join = " INNER JOIN cycle_digests d ON d.cycle_id=c.cycle_id AND d.status='ready'"
        elif ranked:
            columns += ", d.digest_json"
            join = " LEFT JOIN cycle_digests d ON d.cycle_id=c.cycle_id AND d.status='ready'"
        return "SELECT " + columns + " FROM memory_cycles c" + join + " WHERE "  # noqa: S608

    @staticmethod
    def _take_digests(items, digest_rows):
        for item in items:
            row = dict(status=item.pop("_d_status"), digest_json=item.pop("_d_json"),
                       input_mode=item.pop("_d_input_mode"), model=item.pop("_d_model"))
            if digest_rows is not None:
                digest_rows[item["cycle_id"]] = row

    def _ranked(self, db, sql, args, plan, starred_only, *, include_excerpt):
        schema = db.execute("SELECT sql FROM sqlite_master WHERE name='memory_fts'").fetchone()[0]

        def search(terms, *, relax):
            clause, params = build_recall(terms, has_trigram="trigram" in schema, literal_only=plan.literal_only)
            rows = self._marked(db.execute(sql + " AND " + clause, args + params), starred_only)
            for row in rows:
                if "_d_json" in row:
                    row["digest_json"] = row["_d_json"]
            return rank_candidates(rows, terms, allow_relaxation=relax, include_excerpt=include_excerpt)

        items = search(plan.terms, relax=True)
        if not items:
            grams = fallback_bigrams(plan.terms, plan.literal_only)
            if grams:
                return search(grams, relax=False)
        return items

    def search_memory(self, query="", *, module_id=None, path_prefix="", starred_only=False,
                      limit=100, offset=0, exact_path=False, summarized_only=False,
                      include_excerpt: bool = True, search_scope: str | None = None, hydrate: bool = True,
                      digest_rows=None):
        if search_scope not in (None, "summary", "all"):
            raise ValueError("Expected search_scope summary or all")
        scope = search_scope or ("summary" if summarized_only else "all")
        with self.connection() as db:
            plan = split_query(query or "")
            where, args = ["c.visible=1"], []
            if module_id:
                where.append("c.cycle_id IN (SELECT cycle_id FROM cycle_modules WHERE module_id IN "
                             "(SELECT value FROM json_each(?)))")
                args.append(_json(_module_ids(db, module_id)))
            if path_prefix:
                path = _path(path_prefix)
                op = "path=?" if exact_path else "path LIKE ? ESCAPE '\\'"
                where.append("c.cycle_id IN (SELECT cycle_id FROM event_files WHERE " + op + ")")
                args.append(path if exact_path else _literal(path) + "%")
            sql = self._select_cycles(summarized_only, include_excerpt or (bool(plan.terms) and scope == "all"), bool(plan.terms))
            sql += " AND ".join(where)
            if plan.terms:
                items = self._ranked(db, sql, args, plan, starred_only, include_excerpt=scope == "all")
            else:
                sql += " ORDER BY c.occurred_at DESC,c.cycle_id"
                if not starred_only and limit is not None:
                    sql += " LIMIT ? OFFSET ?"
                    args.extend([max(0, limit), max(0, offset)])
                items = self._marked(db.execute(sql, args), starred_only)
            if (plan.terms or starred_only) and limit is not None:
                items = items[max(0, offset):max(0, offset) + max(0, limit)]
            if summarized_only:
                self._take_digests(items, digest_rows)
            if not include_excerpt:
                for item in items:
                    item.pop("excerpt", None)
            return self._complete(db, items) if hydrate else items

    def query_by_file_path(self, path, **kwargs):
        if not path:
            raise ValueError("Missing path")
        return self.search_memory(path_prefix=path, exact_path=True, **kwargs)

    def query_module_timeline(self, module_id, **kwargs):
        return self.search_memory(module_id=module_id, **kwargs)

    def get_cycle_detail(self, cycle_id):
        with self.connection() as db:
            rows = self._read(db, db.execute("SELECT * FROM memory_cycles WHERE cycle_id=? AND visible", (cycle_id,)))
            if not rows:
                return None
            item = rows[0]
            sources = [json.loads(r[0]) for r in db.execute(
                "SELECT payload FROM cycle_sources WHERE cycle_id=? ORDER BY position", (cycle_id,))]
            item.update(sources=sources,
                        ordered_turn_refs=[s["id"] for s in sources if s["type"] == "turn"],
                        job_refs=[s["id"] for s in sources if s["type"] == "job"])
            item["assignments"] = [dict(r) for r in db.execute(
                "SELECT module_id,locked,method FROM cycle_modules WHERE cycle_id=?", (cycle_id,))]
            digest = db.execute("SELECT * FROM cycle_digests WHERE cycle_id=?", (cycle_id,)).fetchone()
            item["digest"] = dict(digest) if digest else None
            return item

    def query_day_summary(self, day, *, module_id=None, summarized_only=False, view="full", digest_rows=None):
        day = date.fromisoformat(day) if isinstance(day, str) else day
        start, end = (datetime.combine(d, datetime.min.time()).timestamp() for d in (day, day + timedelta(days=1)))
        with self.connection() as db:
            ids = _json(_module_ids(db, module_id)) if module_id else None
            sql = self._select_cycles(summarized_only, False)
            rows = db.execute(sql + """c.visible AND c.cycle_id IN
                (SELECT cycle_id FROM cycle_sources WHERE occurred_at>=? AND occurred_at<?)
                AND (? IS NULL OR c.cycle_id IN (SELECT cycle_id FROM cycle_modules WHERE module_id IN
                (SELECT value FROM json_each(?)))) ORDER BY c.occurred_at,c.cycle_id""", (start, end, ids, ids))
            items = self._complete(db, self._marked(rows), include_files=False)
            if summarized_only:
                self._take_digests(items, digest_rows)
            events = defaultdict(list)
            selected = {item["cycle_id"] for item in items}
            for cid, payload in db.execute("SELECT cycle_id,payload FROM cycle_sources WHERE occurred_at>=? "
                                           "AND occurred_at<? ORDER BY occurred_at,position", (start, end)):
                if cid in selected:
                    events[cid].append(json.loads(payload))
            counts = defaultdict(int)
            for item in items:
                sources = events[item["cycle_id"]]
                files, kind_map = {}, {}
                for s in sources:
                    rk = s.get("file_kinds") if isinstance(s.get("file_kinds"), dict) else {}
                    nk = {_path(k).casefold(): str(v or "").strip().lower() for k, v in rk.items()}
                    for raw in s.get("changed_files", []):
                        p = _path(raw)
                        if not p:
                            continue
                        low = p.casefold()
                        files.setdefault(low, p)
                        kind_map[low] = merge_file_kind(kind_map.get(low, ""), nk.get(low, ""))
                if view == "catalog":
                    item["changedFilesCount"] = len(files)
                else:
                    item["changed_files"] = sorted(files.values())
                    item["file_counts"] = tally_file_counts(kind_map)
                if view == "full":
                    item["sources"] = sources
                if view == "full" or (view == "catalog" and not summarized_only):
                    item["excerpt"] = "\n".join(s["excerpt"] for s in sources if s.get("excerpt"))
                item.update(occurred_at=sources[-1]["at"], started_at=sources[0]["at"],
                            kind_flags=sorted({k for s in sources for k in s["kind_flags"]}))
                for s in sources:
                    for kind in s["kind_flags"]:
                        counts[kind] += 1
            return {"day": day.isoformat(), "counts": dict(counts), "cycles": items}

    def query_overview(self, *, include_removed=False, summarized_only=False):
        with self.connection() as db:
            nodes = {r["module_id"]: dict(r) for r in db.execute(
                "SELECT * FROM modules WHERE merged_into IS NULL ORDER BY name")
                if include_removed or r["status"] != "removed"}
            cards = defaultdict(set)
            for node in nodes.values():
                node.update(children=[], last_change=None, last_discussion=None)
            for node in nodes.values():
                if node["parent_id"] in nodes:
                    nodes[node["parent_id"]]["children"].append(node)
            rows = db.execute("""SELECT module_id,chat_id,card_key,shared,
                max(CASE WHEN EXISTS(SELECT 1 FROM json_each(s.payload,'$.kind_flags') WHERE value='change')
                    THEN s.occurred_at END) AS changed,
                max(CASE WHEN EXISTS(SELECT 1 FROM json_each(s.payload,'$.kind_flags') WHERE value='discussion')
                    THEN s.occurred_at END) AS discussed
                FROM cycle_modules JOIN memory_cycles USING(cycle_id) JOIN cycle_sources s USING(cycle_id) WHERE visible
                AND (?=0 OR cycle_id IN (SELECT cycle_id FROM cycle_digests WHERE status='ready'))
                GROUP BY module_id,chat_id,card_key,shared""", (summarized_only,)).fetchall()
            marks = hud_card_marks.get_marks_map(self.state, [r["card_key"] for r in rows if not r["shared"]])
            stars = defaultdict(set)
            for mid, chat, card, shared, changed, discussed in rows:
                if mid not in nodes:
                    continue
                for key in (mid, nodes[mid]["parent_id"]):
                    if key not in nodes:
                        continue
                    cards[key].add((chat, card))
                    if not shared and marks.get(card, {}).get("starred"):
                        stars[key].add((chat, card))
                    for field, ts in (("last_change", changed), ("last_discussion", discussed)):
                        if ts is not None:
                            nodes[key][field] = max(nodes[key][field] or ts, ts)
            for mid, node in nodes.items():
                node.update(card_count=len(cards[mid]), starred_count=len(stars[mid]))

            def shown(node):
                return not summarized_only or node["status"] != "candidate" or node["card_count"]

            return [{**n, "children": [c for c in n["children"] if shown(c)]}
                    for n in nodes.values() if not n["parent_id"] and shown(n)]
