"""Project memory stage 1 integration tests with local, isolated SQLite fixtures."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from gemini_bridge.gembridge_ext import hud_card_marks
from gemini_bridge.gembridge_ext import project_memory_cycles as cycles
from gemini_bridge.gembridge_ext.project_memory_store import ProjectMemoryStore, UNASSIGNED


class ProjectMemoryStage1Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name).resolve()
        self.base = datetime(2026, 1, 10, 8).timestamp()
        self.registry = {"projects": {key: {"root": str(self.state / key)} for key in ("A", "B")}}
        self.save_registry()
        self.control = sqlite3.connect(self.state / "control.sqlite3")
        self.chat = sqlite3.connect(self.state / "chat_transcripts.sqlite3")
        self.addCleanup(self.control.close)
        self.addCleanup(self.chat.close)
        self.control.executescript("""
            CREATE TABLE activity(seq INTEGER PRIMARY KEY,project,chat_id,turn_id,job_id,created,action,status,summary);
            CREATE TABLE engine_usage_records(job_id TEXT PRIMARY KEY,project_id,finished_ts,readonly,
                status,changed_files_json,sub_steps_json,ui_summary,ui_review_json);
            CREATE TABLE chat_sessions(chat_path,project);
        """)
        self.chat.executescript("""
            CREATE TABLE chat_turns(id INTEGER PRIMARY KEY,chat_id,turn_id,task_group_id,rid,
                user_text,assistant_text,created_ts,order_verified);
            CREATE TABLE card_turn_members(chat_id,card_id,turn_row_id,seq_order);
        """)

    def save_registry(self):
        (self.state / "projects.json").write_text(json.dumps(self.registry), encoding="utf-8")

    def turn(self, text, *, chat="chat", tid="", group="", hour=0, verified=1, member=None):
        rid = self.chat.execute("""INSERT INTO chat_turns(chat_id,turn_id,task_group_id,rid,user_text,
            assistant_text,created_ts,order_verified) VALUES(?,?,?,?,?,?,?,?)""",
                                (chat, tid, group, "rid-" + str(self.chat.total_changes), text,
                                 "答复", self.base + 3600 * hour, verified)).lastrowid
        if member:
            self.chat.execute("INSERT INTO card_turn_members VALUES(?,?,?,?)", (chat, member, rid, rid))
        return rid

    def job(self, pid, tid, text, *, chat="chat", hour=1, files=("hud.js",), readonly=False,
            action="execute", status="completed"):
        jid = "job-" + str(self.control.total_changes)
        ts = self.base + hour * 3600
        self.control.execute("INSERT INTO activity VALUES(NULL,?,?,?,?,?,?,?,?)",
                             (pid, chat, tid, jid, ts, action, status, text))
        self.control.execute("INSERT INTO engine_usage_records VALUES(?,?,?,?,?,?,?,?,?)",
                             (jid, pid, ts, int(readonly), status, json.dumps(files), "[]", text, ""))
        return jid

    def sync(self, pid="A"):
        self.control.commit()
        self.chat.commit()
        cycles.sync_project_memory_facts(self.state, pid)
        return ProjectMemoryStore(self.state, pid)

    def detail(self, store, query=""):
        rows = store.search_memory(query)
        self.assertEqual(len(rows), 1)
        return store.get_cycle_detail(rows[0]["cycle_id"])

    def test_physical_isolation_and_scope_guard(self):
        for pid in ("A", "B"):
            self.turn("需求" + pid, chat=pid, tid="task")
            self.job(pid, "task", "改动" + pid, chat=pid)
        a, b = self.sync(), self.sync("B")
        self.assertNotEqual(a.db_path, b.db_path)
        for store, pid, other in ((a, "A", "B"), (b, "B", "A")):
            self.assertEqual(store.db_path.parent.parent, self.state / "project_memory")
            self.assertEqual(len(store.query_by_file_path("hud.js")), 1)
            self.assertEqual(store.search_memory("改动" + other), [])
            mid = store.create_module("收藏备注")
            store.assign_card("task", [mid])
            self.assertIn("需求" + pid, store.query_module_timeline(mid)[0]["excerpt"])
            with store.connection() as db:
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        with self.assertRaises(ValueError):
            b.get_module(a.query_overview()[0]["module_id"])
        with self.assertRaises(ValueError):
            ProjectMemoryStore(self.state, "../../unregistered")
        self.registry["projects"]["A"]["root"] = str(self.state / "other")
        self.save_registry()
        self.assertNotEqual(ProjectMemoryStore(self.state, "A").db_path, a.db_path)
        with self.assertRaises(ValueError):
            a.query_overview()

    def test_project_switch_and_unassigned(self):
        self.turn("无绑定闲聊", chat="other")
        self.turn("甲正文", tid="a")
        self.job("A", "a", "甲工作")
        self.turn("归属不确定", hour=2)
        self.turn("乙正文", tid="b", hour=3)
        self.job("B", "b", "乙工作", hour=4)
        a, b, u = self.sync(), self.sync("B"), self.sync(UNASSIGNED)
        self.assertEqual(u.db_path.parent.name, UNASSIGNED)
        self.assertTrue(u.search_memory("无绑定闲聊"))
        self.assertTrue(u.search_memory("归属不确定"))
        self.assertFalse(a.search_memory("乙正文"))
        self.assertFalse(b.search_memory("甲正文"))
        for store in (a, b):
            self.assertFalse(store.search_memory("归属不确定"))
            self.assertFalse(store.search_memory("无绑定闲聊"))
        with self.assertRaises(ValueError):
            u.create_module("不允许")

    def test_same_card_split_and_ambiguous_reply(self):
        self.turn("仅甲可见", tid="first", member="shared")
        self.turn("仅乙可见", tid="second", member="shared")
        self.job("A", "first", "甲任务", files=["a.py"])
        self.job("B", "second", "乙任务", files=["b.py"])
        hud_card_marks.set_card_note(self.state, card_key="shared", note="整卡私密备注")
        a, b = self.sync(), self.sync("B")
        for store, allowed, forbidden, path in ((a, "仅甲可见", "仅乙可见", "a.py"),
                                                (b, "仅乙可见", "仅甲可见", "b.py")):
            item = self.detail(store)
            self.assertEqual(item["card_key"], "shared")
            self.assertEqual(item["note"], "")
            self.assertIn(allowed, item["excerpt"])
            self.assertNotIn(forbidden, item["excerpt"])
            self.assertEqual(item["changed_files"], [path])
        self.turn("两项目混合正文", tid="both")
        self.job("A", "both", "甲独立证据")
        self.job("B", "both", "乙独立证据")
        for pid in ("A", "B"):
            self.assertFalse(self.sync(pid).search_memory("混合正文"))
        self.assertTrue(self.sync(UNASSIGNED).search_memory("混合正文"))

    def test_unique_history_and_reclassification(self):
        self.control.execute("INSERT INTO chat_sessions VALUES('/app/chat','A')")
        self.turn("唯一项目纯讨论")
        store = self.sync()
        self.assertTrue(store.search_memory("唯一项目纯讨论"))
        self.job("B", "new", "新增第二项目")
        self.assertFalse(self.sync().search_memory("唯一项目纯讨论"))
        self.assertTrue(self.sync(UNASSIGNED).search_memory("唯一项目纯讨论"))

    def test_frozen_members_and_incremental_sync(self):
        t1 = self.turn("第一轮讨论")
        t2 = self.turn("第二轮实施", tid="work", hour=1)
        jid = self.job("A", "work", "落盘", hour=2)
        a = self.sync()
        original = self.detail(a)
        self.assertEqual(original["ordered_turn_refs"], [t1, t2])
        self.assertEqual([s["origin"] for s in original["sources"]], ["pre_discussion", "card", "card"])
        self.assertEqual(original["job_refs"], [jid])
        self.assertEqual(original["time_source"], "finished_ts")
        self.assertEqual(cycles.sync_project_memory_facts(self.state, "A")["updated"], 0)
        self.turn("迟到补录", hour=0.5)
        self.turn("新一轮", tid="work2", hour=4)
        self.job("A", "work2", "后续补丁", hour=5)
        self.sync()
        detail = a.get_cycle_detail(original["cycle_id"])
        self.assertEqual(detail["ordered_turn_refs"], [t1, t2])
        self.assertEqual(detail["sources"], original["sources"])
        self.assertNotIn("迟到补录", detail["excerpt"])
        self.assertEqual(len(a.search_memory("后续补丁")), 1)
        self.chat.execute("UPDATE chat_turns SET assistant_text='更新的回复' WHERE id=?", (t2,))
        self.sync()
        current = a.get_cycle_detail(original["cycle_id"])
        self.assertNotEqual(current["source_hash"], original["source_hash"])
        self.assertIn("更新的回复", current["excerpt"])

    def test_barriers_maximum_span_and_readonly(self):
        self.turn("最早", hour=0)
        self.turn("中间", hour=7)
        self.turn("超出跨度", hour=13)
        self.turn("顺序未知", verified=0, hour=14)
        last = self.turn("审查文件 hud.js", tid="audit", hour=15)
        self.job("A", "audit", "仅调研", hour=16, readonly=True, action="code_review")
        a = self.sync()
        self.assertEqual(len(a.search_memory()), 3)
        self.assertFalse(a.search_memory("顺序未知"))
        item = self.detail(a, "仅调研")
        self.assertEqual(item["ordered_turn_refs"], [last])
        self.assertEqual(item["changed_files"], [])
        self.assertNotIn("change", item["kind_flags"])
        self.assertEqual(item["boundary"], "discussion")
        self.assertNotIn("pre_discussion", item["kind_flags"])
        self.assertIn("review", item["kind_flags"])
        self.assertFalse(a.query_by_file_path("hud.js"))
        for row in a.search_memory():
            self.assertLessEqual(row["occurred_at"] - row["started_at"], 43200)

    def test_star_and_manual_anchor(self):
        self.turn("之前")
        anchor = self.turn("锚点正文", tid="pinned", hour=1)
        hud_card_marks.set_card_starred(self.state, card_key="pinned", starred=True)
        self.turn("之后", tid="exec", hour=2)
        self.job("A", "exec", "工作", hour=3)
        a = self.sync()
        item = self.detail(a, "锚点正文")
        self.assertEqual(item["ordered_turn_refs"], [anchor])
        with a.connection(write=True) as db:
            db.execute("INSERT INTO cycle_digests(cycle_id,manual) VALUES(?,1)", (item["cycle_id"],))
        hud_card_marks.set_card_starred(self.state, card_key="pinned", starred=False)
        self.sync()
        self.assertEqual(self.detail(a, "锚点正文")["boundary"], "anchor")

    def test_search_fts_paths_marks_and_combination(self):
        self.turn("收藏备注模块 100%_ [X] a*b", tid="feature")
        self.job("A", "feature", "原生响应标识", files=[r"src\hud.js", "src/other.py"])
        self.job("A", "different", "另一项", files=["src2/hud.js"])
        a = self.sync()
        mid = a.create_module("侧栏")
        a.assign_card("feature", [mid])
        self.assertEqual(len(a.search_memory("原生响应")), 1)
        self.assertEqual(len(a.search_memory("备注")), 1)
        for term in ("%", "_", "[X]", "a*b"):
            self.assertEqual(len(a.search_memory(term)), 1)
        self.assertFalse(a.search_memory('" OR *'))
        self.assertEqual(len(a.query_by_file_path("src/hud.js")), 1)
        self.assertFalse(a.search_memory(path_prefix="src%"))
        filters = dict(module_id=mid, path_prefix="src/", query="收藏备注", starred_only=True)
        self.assertEqual(a.search_memory(**filters), [])
        hud_card_marks.set_card_starred(self.state, card_key="feature", starred=True)
        hud_card_marks.set_card_note(self.state, card_key="feature", note="最新备注")
        self.assertEqual(a.search_memory(**filters)[0]["note"], "最新备注")
        self.assertEqual(a.query_overview()[0]["starred_count"], 1)
        self.assertFalse(a.search_memory("最新备注"))
        hud_card_marks.set_card_starred(self.state, card_key="feature", starred=False)
        self.assertEqual(a.search_memory(**filters), [])

    def test_merge_redirect_lock_aliases_and_rebuild(self):
        self.turn("卡片正文", tid="card")
        self.job("A", "card", "修改收藏")
        a = self.sync()
        parent = a.create_module("侧栏", status="active")
        old = a.create_module("收藏", parent)
        dest = a.create_module("收藏备注", parent)
        other = a.create_module("其他", parent)
        with self.assertRaises(ValueError):
            a.create_module("第三层", old)
        a.assign_card("card", [old, dest])
        self.assertEqual(a.query_overview()[0]["card_count"], 1)
        a.rename_module(old, "星标")
        self.assertEqual(a.get_module(old)["module_id"], old)
        a.merge_modules(old, dest)
        self.assertEqual(set(a.get_module(old)["aliases"]), {"收藏", "星标"})
        self.assertEqual(a.get_module(old)["module_id"], dest)
        with self.assertRaises(ValueError):
            a.merge_modules(dest, old)
        with self.assertRaises(ValueError):
            a.merge_modules(parent, dest)
        a.assign_card("card", [other], locked=False)
        a.rebuild_derived_index()
        record = self.detail(a, "修改收藏")
        self.assertEqual(record["module_ids"], [dest])
        self.assertEqual(record["assignments"][0]["locked"], 1)
        self.assertEqual(len(a.query_module_timeline(old)), 1)
        self.assertIn("收藏", a.get_module(dest)["aliases"])
        a.remove_module(dest)
        self.assertEqual(a.get_module(dest)["status"], "removed")
        self.assertTrue(a.query_module_timeline(dest))
        self.assertNotIn(dest, [n["module_id"] for n in a.query_overview()[0]["children"]])
        a.restore_module(dest)
        self.assertEqual(a.get_module(dest)["status"], "active")

    def test_domain_merge_conflict_rolls_back(self):
        a = self.sync()
        x, y = a.create_module("甲"), a.create_module("乙")
        m = a.create_module("同名", x)
        n = a.create_module("同名", y)
        with self.assertRaises(sqlite3.IntegrityError):
            a.merge_modules(x, y)
        self.assertEqual(a.get_module(m)["parent_id"], x)
        self.assertEqual(a.get_module(x)["module_id"], x)
        a.rename_module(n, "独立功能")
        a.merge_modules(x, y)
        self.assertEqual(a.get_module(m)["parent_id"], y)

    def test_two_distinct_cards_promote_and_one_card_counts_once(self):
        self.job("A", "one", "任务一")
        self.job("A", "one", "任务二", hour=2)
        self.job("A", "two", "任务三", hour=3)
        a = self.sync()
        mid = a.create_module("候选")
        a.assign_card("one", [mid], locked=False)
        self.assertEqual(a.get_module(mid)["status"], "candidate")
        a.assign_card("two", [mid], locked=False)
        self.assertEqual(a.get_module(mid)["status"], "active")
        self.assertEqual(a.query_overview()[0]["card_count"], 2)

    def test_day_uses_actual_source_dates(self):
        self.turn('昨天讨论包含 "change" 字面量', tid="task", hour=15)
        self.job("A", "task", "今天执行", hour=17)
        a = self.sync()
        mid = a.create_module("跨日")
        a.assign_card("task", [mid])
        yesterday = a.query_day_summary("2026-01-10", module_id=mid)
        today = a.query_day_summary("2026-01-11", module_id=mid)
        self.assertEqual(yesterday["counts"], {"discussion": 1})
        self.assertEqual(today["counts"], {"change": 1})
        self.assertEqual(yesterday["cycles"][0]["changed_files"], [])
        self.assertEqual(today["cycles"][0]["changed_files"], ["hud.js"])
        self.assertEqual(a.query_overview()[0]["last_discussion"], self.base + 15 * 3600)
        self.assertEqual(a.query_overview()[0]["last_change"], self.base + 17 * 3600)
        self.turn('纯讨论提到 "change" 但无改动', tid="pure", hour=19)
        self.control.execute("INSERT INTO chat_sessions VALUES('/app/chat','A')")
        a = self.sync()
        m2 = a.create_module("纯讨论")
        a.assign_card("pure", [m2])
        pure_node = next(n for n in a.query_overview() if n["module_id"] == m2)
        self.assertIsNone(pure_node["last_change"])
        self.assertEqual(pure_node["last_discussion"], self.base + 19 * 3600)

    def test_redaction_and_no_model_dependency(self):
        self.turn("需求 secret_fixture", tid="test")
        self.job("A", "test", "结果 secret_fixture")
        self.control.execute("UPDATE engine_usage_records SET sub_steps_json='secret_fixture'")
        with patch.object(cycles, "redact_text", side_effect=lambda text, **kw: text.replace(
                "secret_fixture", "[REDACTED]")), patch("urllib.request.urlopen", side_effect=AssertionError):
            store = self.sync()
            item = self.detail(store)
            self.assertNotIn("secret_fixture", json.dumps(item))
            self.assertTrue(store.search_memory("REDACTED"))
            self.assertFalse(store.search_memory("secret_fixture"))
            self.assertEqual(store.query_day_summary("2026-01-10")["counts"]["change"], 1)
            store.rebuild_derived_index()
            self.assertFalse(store.search_memory("secret_fixture"))

    def test_atomic_rollback_on_invalid_source(self):
        self.job("A", "test", "原始内容")
        store = self.sync()
        item = self.detail(store)
        item.update(project_id="A", excerpt="不能留下的半成品")
        item["sources"].append({})
        with self.assertRaises(KeyError):
            store.upsert_cycle(item)
        self.assertTrue(store.search_memory("原始内容"))
        self.assertFalse(store.search_memory("半成品"))
        with closing(sqlite3.connect(store.db_path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM cycle_sources").fetchone()[0], 1)
