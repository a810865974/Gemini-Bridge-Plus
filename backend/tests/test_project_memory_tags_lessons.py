"""Regression tests for 3-tag derivation, is_review tracking, and event_files change_kind/file_counts."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from gemini_bridge.control_store import Store
from gemini_bridge.gembridge_ext import project_memory_cycles as cycles
from gemini_bridge.gembridge_ext import project_memory_distiller as distiller
from gemini_bridge.gembridge_ext import project_memory_ops as ops
from gemini_bridge.gembridge_ext.project_memory_store import ProjectMemoryStore


class ProjectMemoryTagsAndFileCountsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name).resolve()
        (self.state / "projects.json").write_text(
            json.dumps({"projects": {"A": {"root": str(self.state / "root")}}}),
            encoding="utf-8",
        )
        self.base_card = {
            "title": "修复记忆库标签判定",
            "conclusion": "落地极简三标签与文件变更类型统计",
            "decisions": ["取消动作类标签"],
            "modules": [{"domain": "记忆系统", "feature": ""}],
        }

    def test_is_review_column_migration_and_persistence(self):
        db_path = self.state / "control.sqlite3"
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute("""CREATE TABLE engine_usage_records(
                job_id TEXT PRIMARY KEY, started_ts REAL NOT NULL, finished_ts REAL NOT NULL,
                project_id TEXT, engine TEXT NOT NULL, model TEXT, effort TEXT,
                readonly INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL,
                duration_ms INTEGER NOT NULL DEFAULT 0, input_tokens INTEGER NOT NULL DEFAULT 0,
                cached_input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0,
                reasoning_tokens INTEGER NOT NULL DEFAULT 0, total_tokens INTEGER NOT NULL DEFAULT 0,
                cache_hit_pct REAL, quota_after_json TEXT, thread_id TEXT, summary_preview TEXT,
                prompt_preview TEXT, full_log_path TEXT, ui_summary TEXT DEFAULT '',
                ui_summary_model TEXT DEFAULT '', ui_summary_status TEXT DEFAULT '',
                ui_review_json TEXT NOT NULL DEFAULT '', prompt_ui_summary TEXT DEFAULT '',
                prompt_ui_summary_model TEXT DEFAULT '', prompt_ui_summary_status TEXT DEFAULT '',
                take_ui_summary TEXT NOT NULL DEFAULT '', take_ui_summary_model TEXT DEFAULT '',
                take_ui_summary_status TEXT DEFAULT '', ui_title TEXT DEFAULT '',
                ui_title_model TEXT DEFAULT '', ui_title_status TEXT DEFAULT '',
                assistant_preview TEXT DEFAULT '', changed_files_json TEXT DEFAULT '',
                sub_steps_json TEXT DEFAULT ''
            )""")
        store = Store(db_path, persistent_pool=False)
        store.record_engine_usage({
            "jobId": "job-rev", "projectId": "A", "engine": "gemini_web",
            "startedTs": 100.0, "finishedTs": 105.0, "status": "completed", "isReview": True,
        })
        store.record_engine_usage({
            "jobId": "job-plain", "projectId": "A", "engine": "codex",
            "startedTs": 110.0, "finishedTs": 115.0, "status": "completed", "isReview": False,
        })
        with closing(sqlite3.connect(db_path)) as db:
            rows = dict(db.execute("SELECT job_id, is_review FROM engine_usage_records").fetchall())
        self.assertEqual(rows, {"job-rev": 1, "job-plain": 0})

    def test_evidence_review_commit_and_multi_activity_merge(self):
        preview_src = cycles._evidence(
            self.state,
            {"seq": 1, "action": "preview_diff", "status": "completed", "created": 100},
            {"job_id": "j1", "finished_ts": 101, "status": "completed", "is_review": 0,
             "ui_review_json": json.dumps({"error": "failed"})},
            conflict=False,
        )
        self.assertNotIn("review", preview_src["kind_flags"])

        rev_src = cycles._evidence(
            self.state,
            {"seq": 2, "action": "agent_consult", "status": "completed", "created": 100},
            {"job_id": "j2", "finished_ts": 102, "status": "completed", "engine": "gemini_web", "is_review": 1},
            conflict=False,
        )
        self.assertIn("review", rev_src["kind_flags"])
        self.assertEqual(rev_src["engine"], "gemini_web")

        failed_rev = cycles._evidence(
            self.state,
            {"seq": 3, "action": "agent_consult", "status": "failed", "created": 100},
            {"job_id": "j3", "finished_ts": 103, "status": "failed", "is_review": 1},
            conflict=False,
        )
        self.assertNotIn("review", failed_rev["kind_flags"])

        partial_ship = cycles._evidence(
            self.state,
            {"seq": 4, "action": "git_ship", "status": "partial", "created": 104, "summary": "git_ship"},
            {},
            conflict=False,
        )
        self.assertIn("commit", partial_ship["kind_flags"])

        failed_ship = cycles._evidence(
            self.state,
            {"seq": 5, "action": "git_ship", "status": "failed", "created": 105, "summary": "git_ship"},
            {},
            conflict=False,
        )
        self.assertNotIn("commit", failed_ship["kind_flags"])

        control = {
            "chat_sessions": [],
            "engine_usage_records": [{
                "job_id": "j-multi", "project_id": "A", "engine": "codex", "is_review": 0,
                "started_ts": 200, "finished_ts": 210, "readonly": 0, "status": "completed",
                "changed_files_json": json.dumps(["backend/app.py"]),
                "sub_steps_json": "", "ui_summary": "done", "summary_preview": "",
                "ui_review_json": "", "prompt_preview": "",
            }],
            "activity": [
                {"seq": 10, "project": "A", "chat_id": "c1", "turn_id": "t1", "job_id": "j-multi",
                 "action": "code_review", "status": "completed", "created": 201, "summary": "review", "log": ""},
                {"seq": 11, "project": "A", "chat_id": "c1", "turn_id": "t1", "job_id": "j-multi",
                 "action": "git_ship", "status": "completed", "created": 205, "summary": "git_ship", "log": ""},
                {"seq": 12, "project": "A", "chat_id": "c1", "turn_id": "t1", "job_id": "j-multi",
                 "action": "agent_job_status", "status": "completed", "created": 209, "summary": "status", "log": ""},
            ],
        }
        _, work = cycles._work(self.state, control)
        merged = work["c1", "t1"][0][1]
        self.assertIn("review", merged["kind_flags"])
        self.assertIn("commit", merged["kind_flags"])

    def test_ui_file_and_deterministic_3_tag_derivation_priority(self):
        self.assertEqual(distiller.FIXED_TAGS, ("审核", "提交", "UI调整"))
        for ui_path in ("desktop_ui_v2/panel_memory.js", "desktop_ui_v2/hud.css",
                        "extension/src/popup.js", "web/App.tsx", "views/main.html"):
            self.assertTrue(distiller._is_ui_file(ui_path), ui_path)
        for non_ui in ("backend/app.py", "extension/test_frontend.mjs", "extension/build.mjs",
                       "desktop_ui_v2/tests/panel.test.js", "desktop_ui_v2/manifest.json",
                       "vite.config.ts", "desktop_ui_v2/test_helper.js", "ui/foo_test.js"):
            self.assertFalse(distiller._is_ui_file(non_ui), non_ui)

        pre_only = [{"origin": "pre_discussion", "kind_flags": ["review", "commit"]}]
        self.assertEqual(distiller._derive_tags(["backend/a.py"], pre_only), [])

        card_sources = [
            {"origin": "card", "kind_flags": ["change", "commit"]},
            {"origin": "card", "kind_flags": ["review"]},
        ]
        tags = distiller._derive_tags(["backend/a.py", "desktop_ui_v2/panel_memory.css"], card_sources)
        self.assertEqual(tags, ["审核", "提交", "UI调整"])

    def test_strict_4_fields_empty_tags_markdown_and_schema_v2(self):
        with self.assertRaises(ValueError):
            distiller._validate({**self.base_card, "lessons": ["不再支持"]})
        with self.assertRaises(ValueError):
            distiller._validate({**self.base_card, "tags": ["经验教训"]}, enforce_tags=True)
        self.assertEqual(distiller._validate({**self.base_card, "tags": []}, enforce_tags=True)["tags"], [])

        row = {"input_mode": "full", "model": "flash", "source_turn_count": 1, "used_turn_count": 1}
        conf = {"needsModuleConfirm": False, "suggestedModules": [], "assignedModules": [], "moduleLocked": False}
        resp_empty = distiller._response(row, {**self.base_card, "tags": []}, ["a.py"], False, conf)
        self.assertNotIn("## 标签", resp_empty["markdown"])

        resp_tagged = distiller._response(row, {**self.base_card, "tags": ["审核", "提交"]}, ["a.py"], False, conf)
        self.assertIn("## 标签\n- 审核\n- 提交", resp_tagged["markdown"])

        old_row = {"status": "ready", "schema_version": 1, "digest_json": json.dumps({**self.base_card, "tags": []}),
                   "source_hash": "h", "digest_hash": "h", "generated_at": 1.0}
        self.assertEqual(distiller._cached_row([old_row], allow_stale=True), (None, None))
        self.assertEqual(distiller._cached_row([old_row], allow_stale=False), (None, None))

    def test_commit_commands_and_file_boundaries(self):
        for command in ("pull", "merge", "status"):
            self.assertFalse(cycles._is_commit_activity("git_exec", "completed", command, "ahead by 1 commit"))
        self.assertFalse(cycles._is_commit_activity("run_command", "completed", "echo git commit", "try git commit"))
        self.assertTrue(cycles._is_commit_activity("git_exec", "completed", "commit -m fix"))
        self.assertTrue(cycles._is_commit_activity("run_command", "completed", "git commit -m fix"))
        summary = "data.py [D]\na.py [D]\nsrc/a.py [A]\nother/b.py [D]\nc.py [A]"
        self.assertEqual(cycles._job_file_kinds({"summary_preview": summary},
                                               ["src/a.py", "src/b.py", "src/c.py", "ta.py"]),
                         {"src/a.py": "added", "src/b.py": "modified", "src/c.py": "added", "ta.py": "modified"})

    def test_checkpoint_kind_merge(self):
        folder = self.state / "checkpoints"
        folder.mkdir()
        for i, (name, existed) in enumerate([("src/a.py", False), ("src/a.py", True), ("SRC/A.py", True)]):
            (folder / f"{i}.json").write_text(json.dumps({
                "action": "write_project_files", "project": "A", "callId": "write", "ts": 100,
                "files": [{"path": str(self.state / "root" / name), "existed": existed}],
            }), encoding="utf-8")
        activity = dict(seq=1, project="A", action="write_project_files", status="completed",
                        created=100, call_id="write")
        cycles._host_changes(self.state, [activity])
        self.assertEqual(list(activity["host_file_kinds"].values()), ["added"])

    def test_event_files_change_kind_migration_and_card_file_counts(self):
        # Verify host checkpoint extraction (added / modified / deleted) and job summary_preview parsing.
        cp_dir = self.state / "checkpoints"
        cp_dir.mkdir()
        (cp_dir / "cp_write.json").write_text(json.dumps({
            "action": "write_project_files", "project": "A", "callId": "c-write", "ts": 100.0,
            "files": [
                {"path": str(self.state / "root" / "src" / "new.py"), "existed": False},
                {"path": str(self.state / "root" / "src" / "edit.py"), "existed": True},
            ],
        }), encoding="utf-8")
        acts = [
            {"seq": 1, "project": "A", "action": "write_project_files", "status": "completed",
             "created": 100.0, "call_id": "c-write", "summary": "", "log": ""},
            {"seq": 2, "project": "A", "action": "delete_file", "status": "completed",
             "created": 105.0, "call_id": "c-del", "summary": "src/old.py", "log": ""},
        ]
        cycles._host_changes(self.state, acts)
        self.assertEqual(acts[0]["host_file_kinds"], {"src/new.py": "added", "src/edit.py": "modified"})
        self.assertEqual(acts[1]["host_file_kinds"], {"src/old.py": "deleted"})

        job_kinds = cycles._job_file_kinds(
            {"summary_preview": "src/a.py [A +15]\nsrc/b.py [D -8]\nsrc/c.py [M +2/-1]"},
            ["src/a.py", "src/b.py", "src/c.py"],
        )
        self.assertEqual(job_kinds, {"src/a.py": "added", "src/b.py": "deleted", "src/c.py": "modified"})

        # Verify event_files.change_kind migration on legacy DB and card-level deduplicated file_counts.
        store = ProjectMemoryStore(self.state, "A")
        with store.connection(write=True) as db:
            db.execute("DROP TABLE event_files")
            db.execute("""CREATE TABLE event_files(
                cycle_id TEXT REFERENCES memory_cycles ON DELETE CASCADE,
                source_id TEXT, path TEXT COLLATE NOCASE, PRIMARY KEY(cycle_id,source_id,path))""")
        store = ProjectMemoryStore(self.state, "A")
        with store.connection() as db:
            cols = {r[1] for r in db.execute("PRAGMA table_info(event_files)")}
        self.assertIn("change_kind", cols)

        # Two cycles under the same card: c1 adds new.py & modifies edit.py; c2 deletes new.py & leaves legacy.py empty-kind.
        f1 = {
            "project_id": "A", "cycle_id": "c1", "card_key": "card1", "chat_id": "chat",
            "started_at": 100, "occurred_at": 100, "time_source": "job", "kind_flags": ["change"],
            "excerpt": "part1", "boundary": "work", "shared": False,
            "sources": [{"type": "job", "id": "s1", "at": 100,
                         "changed_files": ["src/new.py", "src/edit.py"],
                         "file_kinds": {"src/new.py": "added", "src/edit.py": "modified"}}],
        }
        f2 = {
            "project_id": "A", "cycle_id": "c2", "card_key": "card1", "chat_id": "chat",
            "started_at": 110, "occurred_at": 110, "time_source": "job", "kind_flags": ["change"],
            "excerpt": "part2", "boundary": "work", "shared": False,
            "sources": [{"type": "job", "id": "s2", "at": 110,
                         "changed_files": ["SRC/New.py", "src/legacy.py", "src/added2.py"],
                         "file_kinds": {"SRC/New.py": "deleted", "src/added2.py": "added"}}],
        }
        with store.connection(write=True) as db:
            store.write_cycle(db, f1)
            store.write_cycle(db, f2)
            for cid in ("c1", "c2"):
                db.execute("INSERT INTO cycle_digests(cycle_id,status,digest_json,schema_version) VALUES(?,'ready',?,2)",
                           (cid, json.dumps({**self.base_card, "tags": []}, ensure_ascii=False)))
                store._index(db, cid)

        res = ops.read_project_memory(self.state, "A", "search", {"view": "timeline", "groupByCard": True, "summarizedOnly": True})
        self.assertTrue(res["ok"], res)
        card, = res["items"]
        self.assertNotIn("_file_kinds", card)
        # Unique files: src/new.py (deleted overrides added), src/edit.py (modified), src/legacy.py ('' -> modified), src/added2.py (added)
        self.assertEqual(len(card["changed_files"]), 4)
        self.assertEqual(card["file_counts"], {"modified": 2, "added": 1, "deleted": 1})
        self.assertEqual(sum(card["file_counts"].values()), len(card["changed_files"]))

    def test_unsummarized_turnless_work_cycle_not_frozen_before_turn_arrives(self):
        store = ProjectMemoryStore(self.state, "A")
        orphan_fact = {
            "project_id": "A", "cycle_id": "c-orphan", "card_key": "raw_tid_1", "chat_id": "chat",
            "started_at": 100, "occurred_at": 100, "time_source": "finished_ts", "kind_flags": ["change"],
            "excerpt": "job done", "boundary": "work", "shared": False,
            "sources": [
                {"type": "turn", "id": "t-pre", "at": 90, "origin": "pre_discussion", "changed_files": []},
                {"type": "job", "id": "job-1", "at": 100, "origin": "card", "changed_files": ["a.py", "b.py"]},
            ],
        }
        with_turn_fact = {
            "project_id": "A", "cycle_id": "c-bound", "card_key": "ops_1", "chat_id": "chat",
            "started_at": 200, "occurred_at": 200, "time_source": "finished_ts", "kind_flags": ["change"],
            "excerpt": "turn bound", "boundary": "work", "shared": False,
            "sources": [
                {"type": "turn", "id": "t-2", "at": 200, "changed_files": []},
                {"type": "job", "id": "job-2", "at": 201, "changed_files": ["c.py"]},
            ],
        }
        with store.connection(write=True) as db:
            store.write_cycle(db, orphan_fact)
            store.write_cycle(db, with_turn_fact)
            frozen, _ = cycles._previous(db)
        self.assertNotIn(("chat", "job", "job-1"), frozen)
        self.assertIn(("chat", "job", "job-2"), frozen)
        self.assertIn(("chat", "turn", "t-2"), frozen)

        with patch.object(distiller, "sync_project_memory_facts"):
            with store.connection(write=True) as db:
                db.execute("""INSERT INTO cycle_digests(cycle_id,status,digest_json,source_hash,schema_version)
                              SELECT cycle_id,'ready','{}',source_hash,1 FROM memory_cycles WHERE cycle_id='c-bound'""")
            rows = distiller._auto_cards(self.state, "A", ["t-2"])
            self.assertEqual([tuple(row) for row in rows], [("chat", "ops_1")])
            with store.connection(write=True) as db:
                db.execute("UPDATE cycle_digests SET schema_version=?", (distiller.SCHEMA_VERSION,))
            self.assertEqual(distiller._auto_cards(self.state, "A", ["t-2"]), [])


if __name__ == "__main__":
    unittest.main()
