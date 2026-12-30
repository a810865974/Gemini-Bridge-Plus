"""Independent card and discussion generation, automatic selection and desktop reads."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from gemini_bridge.control_store import Store
from gemini_bridge.gembridge_ext import hub_hud_ops, project_memory_distiller as memory
from gemini_bridge.gembridge_ext.project_memory_cycles import _clean, _evidence
from gemini_bridge.gembridge_ext.project_memory_ops import MEMORY_OP_HANDLERS, read_project_memory
from gemini_bridge.gembridge_ext.project_memory_store import ProjectMemoryStore


class Stage5Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name).resolve()
        registry = {"projects": {"A": {"root": str(self.state / "root")}}}
        (self.state / "projects.json").write_text(json.dumps(registry), encoding="utf-8")
        self.card = dict(title="整理记忆", conclusion="按卡片归组", decisions=["保留来源"],
                         modules=[dict(domain="记忆系统", feature="")])
        self.discussion = dict(summary="比较方案", points=["去重", " 去重 "])
        self.ready = self.enter_patch("is_flash_model_ready", (True, {"model": "stub"}, None))
        self.model = self.enter_patch("_call_llm", json.dumps(self.card))
        self.now = time.time() - 100

    def enter_patch(self, name, value):
        stub = patch.object(memory.ai_reviewer, name, return_value=value)
        self.addCleanup(stub.stop)
        return stub.start()

    def turn(self, tid, offset, path=None, key="work", chat="chat"):
        at = self.now + offset
        with closing(sqlite3.connect(self.state / "chat_transcripts.sqlite3")) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS chat_turns(id INTEGER PRIMARY KEY,chat_id,turn_id,
                task_group_id,user_text,assistant_text,created_ts,order_verified)""")
            rid = db.execute("INSERT INTO chat_turns VALUES(NULL,?,?,?,?,?,?,1)",
                             (chat, tid, key, tid, "reply", at)).lastrowid
        if path:
            with closing(sqlite3.connect(self.state / "control.sqlite3")) as db, db:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS activity(seq INTEGER PRIMARY KEY,project,chat_id,turn_id,job_id,created);
                    CREATE TABLE IF NOT EXISTS engine_usage_records(job_id,project_id,finished_ts,readonly,
                        status,changed_files_json,ui_summary);
                """)
                db.execute("INSERT INTO activity VALUES(NULL,'A',?,?,?,?)", (chat, tid, tid, at))
                db.execute("INSERT INTO engine_usage_records VALUES(?,'A',?,0,'done',?,'完成')",
                           (tid, at + 1, json.dumps([path])))
        return rid

    def generate(self, **kwargs):
        return memory.distill_card_memory(self.state, "A", "work", "chat", **kwargs)

    def native(self, op, **params):
        result = MEMORY_OP_HANDLERS["memory." + op](dict(projectId="A", **params), self.state)
        self.assertTrue(result["ok"], result)
        return result

    def detail_store(self):
        store = Store(self.state / "control.sqlite3", persistent_pool=False)
        with store.tx() as db:
            db.execute("INSERT INTO connections(id,label) VALUES('c','test')")
            db.executemany("""INSERT INTO activity(seq,cid,project,chat_id,turn_id,job_id,action,
                status,created,summary,log) VALUES(?,'c','A','chat',?,?,?,'completed',?,'done','')""", [
                (42, "abc@1", "me_1", "project_inspect", self.now),
                (43, "hidden", "me_hidden", "policy.save", self.now + 1),
            ])
        store.record_engine_usage(dict(jobId="me_old", projectId="A", status="done",
                                       startedTs=self.now, finishedTs=self.now + 1))
        return store

    def test_module_detail_ids_require_visible_activity(self):
        self.detail_store()
        mid = self.native("module.create", name="记忆系统")["moduleId"]
        expected = {
            "ops_42": "ops_42", "activity:42": "activity:42", "abc@1": "ops_turn:abc@1",
            "job:me_1": "job:me_1", "job:me_old": "", "chat_turn:abc@1": "",
            "ops_43": "", "activity:43": "", "hidden": "", "job:me_hidden": "", "": "",
        }
        items = [dict(card_key=key, cycle_id=str(i), module_ids=[], chat_id="chat")
                 for i, key in enumerate(expected)]
        with patch.object(ProjectMemoryStore, "search_memory", return_value=items):
            result = read_project_memory(self.state, "A", "module", dict(moduleId=mid, groupByCard=True))
        self.assertTrue(result["ok"], result)
        self.assertEqual({item["card_key"]: item["detailTaskId"] for item in result["items"]}, expected)

    def test_ops_detail_memory_anchors(self):
        store = self.detail_store()
        rows, _ = store.activity_for_detail(job_id="me_1")
        self.assertIn("42", [row["id"] for row in rows])
        with patch.object(hub_hud_ops.multi_engine, "get_multi_engine_manager") as manager, \
                patch.object(hub_hud_ops, "_detail_chat_payload", return_value={}):
            manager.return_value.list_jobs.return_value = []
            for key in ("ops_42", "ops_turn:abc@1", "abc@1", "activity:42", "job:me_1"):
                with self.subTest(key=key):
                    card = hub_hud_ops.read_ops("ops.detail", {"groupId": key}, self.state)["card"]
                    self.assertIsNotNone(card)
                    self.assertEqual(card["turnId"], "abc@1")
            result = hub_hud_ops.read_ops("ops.detail", {"groupId": "job:me_old"}, self.state)
            self.assertIsNone(result["card"])

    def test_job_prompt_redaction_and_conflict(self):
        self.turn("edit", 0, "one.py")
        preview = f"  检查 {self.state}  "
        expected = _clean(self.state, preview.strip())
        with closing(sqlite3.connect(self.state / "control.sqlite3")) as db, db:
            db.execute("ALTER TABLE engine_usage_records ADD COLUMN prompt_preview TEXT")
            db.execute("UPDATE engine_usage_records SET prompt_preview=?", (preview,))
        self.generate()
        with ProjectMemoryStore(self.state, "A").connection() as db:
            payload, = db.execute("SELECT payload FROM cycle_sources WHERE source_type='job'").fetchone()
        self.assertEqual(json.loads(payload)["prompt"], expected)
        evidence = json.loads(self.model.call_args.args[2])["evidence"]
        self.assertEqual([s["prompt"] for s in evidence if "prompt" in s], [expected])
        job = dict(job_id="edit", finished_ts=self.now, prompt_preview=preview)
        self.assertNotIn("prompt", _evidence(self.state, {}, job, conflict=True))

    def test_module_prompt_and_file_hints(self):
        self.assertNotIn("记忆系统", memory._SYSTEM)
        paths = ["desktop_ui.py", "ui/index.html", "ui/panel.js", "tests/test_foo.py",
                 "tests/helper.py", "scripts/test_snapshot.py", "snapshot_store.py"]
        for i, path in enumerate(paths):
            self.turn(f"edit{i}", i * 5, path)
        self.native("sync")
        store = ProjectMemoryStore(self.state, "A")
        active = store.create_module("数据库", status="active")
        draft = store.create_module("草稿", status="active")
        store.create_module("空模块", status="active")
        store.assign_card("work", [active, draft], locked=False, chat_id="chat")
        with store.connection() as db:
            db.execute("UPDATE modules SET status='candidate' WHERE module_id=?", (draft,))
            db.commit()
        hints = memory._hints(store, paths)
        self.assertEqual(hints["fileCandidates"], {"snapshot_store.py": ["数据库"]})
        self.assertIn("空模块", [node["name"] for node in hints["tree"]])

    def test_summary_reads_live_module_assignment(self):
        self.turn("implement", 0, "one.py")
        self.turn("followup", 5, "two.py")
        original = self.native("module.create", name="记忆系统")["moduleId"]
        generated = self.generate()
        cached = memory.get_card_memory_summary(self.state, "A", "work", "chat")
        for result in (generated, cached):
            self.assertEqual(result["assignedModules"], [
                dict(moduleId=original, name="记忆系统", label="记忆系统", locked=False)])
            self.assertFalse(result["moduleLocked"])

        store = ProjectMemoryStore(self.state, "A")
        root = store.create_module("数据库", status="active")
        child = store.create_module("快照", root, status="active")
        store.assign_card("work", [root, child], locked=True, chat_id="chat")
        view = self.generate(mode="view")
        self.assertEqual(view["assignedModules"], [
            dict(moduleId=child, name="快照", label="数据库 / 快照", locked=True)])
        self.assertTrue(view["moduleLocked"])
        self.assertFalse(view["needsModuleConfirm"])
        self.assertEqual(view["modules"], self.card["modules"])
        self.assertEqual(view["suggestedModules"], ["记忆系统"])
        self.assertIn("- 数据库 / 快照", view["markdown"])
        self.assertNotIn("- 记忆系统", view["markdown"])
        self.model.assert_called_once()

    def test_single_call_and_reclassification(self):
        self.turn("implement", 0, "one.py")
        self.native("module.create", name="记忆系统")
        result = self.generate(manual=False)
        self.assertFalse(result["hasDiscussionSummary"])
        self.model.assert_called_once()
        store = ProjectMemoryStore(self.state, "A")
        root, = store.query_overview()
        self.assertEqual((root["name"], root["children"], root["card_count"]), ("记忆系统", [], 1))
        self.card["modules"] = [dict(domain="侧栏卡片", feature="")]
        self.native("module.create", name="侧栏卡片")
        self.model.return_value = json.dumps(self.card)
        manual_result = self.generate(force=True, manual=True)
        self.assertTrue(manual_result["ok"])
        self.assertFalse(manual_result["hasDiscussionSummary"])
        root, = store.query_overview()
        self.assertEqual(root["name"], "侧栏卡片")
        with self.assertRaises(ValueError):
            memory._validate({**self.card, "tags": ["自由造词"]}, enforce_tags=True)
        self.assertEqual(memory._validate({**self.card, "tags": ["自由造词"]}, enforce_tags=False)["tags"], ["自由造词"])

    def test_unmatched_then_create_and_lock(self):
        self.turn("implement", 0, "one.py")
        result = self.generate()
        store = ProjectMemoryStore(self.state, "A")
        self.assertFalse(store.query_overview())
        item = dict(projectId="A", chatId="chat", id="work")
        memory.annotate_card_digests(self.state, [item])
        for data in (result, item, self.generate(mode="view")):
            self.assertTrue(data["needsModuleConfirm"])
            self.assertEqual(data["suggestedModules"], ["记忆系统"])
            self.assertEqual(data["assignedModules"], [])
            self.assertFalse(data["moduleLocked"])
        self.assertIn("## 所属功能\n- 记忆系统", result["markdown"])
        confirmed = self.native("card.confirm_module", cardKey="work", action="create", name="记忆系统")
        self.assertFalse(confirmed["needsModuleConfirm"])
        self.assertEqual(confirmed["moduleName"], "记忆系统")
        mid = confirmed["moduleId"]
        self.assertEqual(store.get_module(mid)["status"], "active")
        with store.connection() as db:
            self.assertEqual([tuple(r) for r in db.execute("SELECT module_id,locked FROM cycle_modules")], [(mid, 1)])
        self.assertFalse(self.generate(mode="view")["needsModuleConfirm"])
        memory.annotate_card_digests(self.state, [item])
        self.assertFalse(item["needsModuleConfirm"])

    def test_set_multiple_existing_and_new_modules(self):
        self.turn("implement", 0, "one.py")
        self.generate()
        ids = [self.native("module.create", name=n)["moduleId"] for n in ("搜索", "侧栏")]
        params = dict(action="set", cardKey="work", chatId="chat")
        result = self.native("card.confirm_module", **params, moduleIds=[*ids, ids[0]])
        self.assertEqual(result["moduleId"], ids[0])
        self.assertCountEqual([m["moduleId"] for m in result["assignedModules"]], ids)
        result = self.native("card.confirm_module", **params, moduleIds=ids[:1],
                             names=["认证 / 登录", "日志", " ", "日志"])
        self.assertFalse(result["needsModuleConfirm"])
        modules = result["assignedModules"]
        self.assertCountEqual([m["label"] for m in modules], ["搜索", "认证 / 登录", "日志"])
        self.assertTrue(all(m["locked"] for m in modules))
        self.assertEqual(modules, self.generate(mode="view")["assignedModules"])

    def test_set_rejects_empty_assignment(self):
        self.turn("implement", 0, "one.py")
        self.generate()
        result = MEMORY_OP_HANDLERS["memory.card.confirm_module"](
            dict(projectId="A", cardKey="work", action="set", moduleIds=[], names=["", " "]), self.state)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["message"], "Select or enter at least one module")

    def test_match_learns_alias_for_next_card(self):
        self.turn("implement", 0, "one.py")
        self.generate()
        mid = self.native("module.create", name="记忆系统")["moduleId"]
        self.native("module.create", name="侧栏")
        self.native("card.confirm_module", action="match", cardKey="work", chatId="chat",
                    moduleId=mid, aliases=["记忆模块", "侧栏", "记忆模块"])
        store = ProjectMemoryStore(self.state, "A")
        self.assertEqual(store.get_module(mid)["aliases"], ["记忆模块"])
        self.turn("next", 10, "two.py", key="other")
        self.card["modules"][0]["domain"] = "记忆模块"
        self.model.return_value = json.dumps(self.card)
        result = memory.distill_card_memory(self.state, "A", "other", "chat")
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["needsModuleConfirm"])
        with store.connection() as db:
            row, = db.execute("""SELECT module_id,locked FROM cycle_modules JOIN memory_cycles USING(cycle_id)
                WHERE card_key='other'""")
            self.assertEqual(tuple(row), (mid, 0))

    def test_document_domain_and_file_tag_share_root(self):
        self.turn("implement", 0, "one.py")
        store = ProjectMemoryStore(self.state, "A")
        self.model.return_value = json.dumps({**self.card, "modules": [dict(domain="文档", feature="")]})
        result = self.generate(force=True)
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["needsModuleConfirm"])
        doc, = store.query_overview()
        self.assertEqual((doc["name"], doc["status"], doc["card_count"]), ("文档", "active", 1))
        confirmed = self.native("card.confirm_module", action="doc", cardKey="work")
        self.assertEqual(confirmed["moduleId"], doc["module_id"])

    def test_host_patch_files(self):
        self.turn("patch", 0)
        self.turn("fallback", 30, key="second")
        with closing(sqlite3.connect(self.state / "control.sqlite3")) as db, db:
            db.execute("""CREATE TABLE activity(seq INTEGER PRIMARY KEY,project,chat_id,turn_id,
                created,action,status,summary,log,call_id)""")
            db.executemany("""INSERT INTO activity VALUES(NULL,'A','chat',?,?,
                'patch_project_files','completed',?,?,?)""", [
                ("patch", self.now, "ignored.py", "", "first"),
                ("fallback", self.now + 30, r"修改 · src\b.py", "src/b.py, ./src/c.py", "second"),
            ])
        directory = self.state / "checkpoints"
        directory.mkdir()
        cp = dict(project="A", callId="first", files=[dict(path=str(self.state / "root" / "src" / "a.py")),
                                                      "src/a.py"])
        (directory / "cp_test.json").write_text(json.dumps(cp), encoding="utf-8")
        self.native("sync")
        latest, first = self.native("timeline")["items"]
        self.assertEqual(first["changed_files"], ["src/a.py"])
        self.assertEqual(set(latest["changed_files"]), {"src/b.py", "src/c.py"})

    def test_separate_inputs_and_grouped_timeline(self):
        self.turn("proposal", 0, key="ideas")
        self.turn("inspect-options", 5, key="research")
        self.turn("implement", 10, "one.py")
        self.turn("followup", 20, "two.py")
        self.turn("unrelated", 30, "three.py", key="other")
        with closing(sqlite3.connect(self.state / "control.sqlite3")) as db, db:
            db.execute("ALTER TABLE activity ADD COLUMN action")
            db.execute("INSERT INTO activity VALUES(NULL,'A','chat','inspect-options',NULL,?,'project_inspect')",
                       (self.now + 6,))
        self.native("sync")
        with ProjectMemoryStore(self.state, "A").connection() as db:
            flags = [json.loads(r[0]) for r in db.execute(
                "SELECT kind_flags FROM memory_cycles WHERE visible AND card_key='work'")]
        self.assertTrue(any("pre_discussion" in f for f in flags))
        item_pre = dict(projectId="A", chatId="chat", id="work")
        memory.annotate_card_digests(self.state, [item_pre])
        self.assertTrue(item_pre["hasPreDiscussion"])
        self.native("module.create", name="empty")
        self.native("module.create", name="记忆系统")
        self.assertEqual(self.native("overview")["tree"], [])
        self.model.side_effect = [json.dumps(self.card), json.dumps(self.discussion)]
        result = self.generate()
        first, second = self.model.call_args_list
        self.assertNotIn("proposal", first.args[2])
        self.assertNotIn("inspect-options", first.args[2])
        self.assertIn("implement", first.args[2])
        self.assertIn("proposal", second.args[2])
        self.assertIn("inspect-options", second.args[2])
        self.assertIn("implement", second.args[2])
        self.assertTrue(result["hasDiscussionSummary"])
        self.assertEqual(result["discussion"]["points"], ["去重"])
        self.assertIn("## 讨论思路", result["markdown"])
        self.native("sync")
        item = dict(projectId="A", chatId="chat", id="work")
        memory.annotate_card_digests(self.state, [item])
        self.assertTrue(item["hasDiscussionSummary"])
        overview = self.native("overview")
        self.assertEqual(overview["stats"]["totalCards"], 1)
        root, = overview["tree"]
        self.assertEqual(root["card_count"], 1)
        self.assertEqual(len(self.native("timeline")["items"]), 3)
        params = dict(summarizedOnly=True, groupByCard=True, limit=1)
        card, = self.native("timeline", **params)["items"]
        self.assertEqual(set(card["changed_files"]), {"one.py", "two.py"})
        self.assertEqual(card["moduleNames"], ["记忆系统"])
        self.assertEqual(card["occurred_at"], self.now + 21)
        self.assertTrue(card["hasDiscussionSummary"])
        self.assertEqual(self.native("timeline", offset=1, **params)["items"], [])

    def test_discussion_failure_preserves_card(self):
        for i in range(12):
            self.turn(f"proposal-{i}", i, key="ideas")
        self.turn("implement", 20, "one.py")
        self.model.side_effect = [json.dumps(self.card), TimeoutError(), '{"points":[]}']
        result = self.generate()
        self.assertEqual([c.args[0]["timeoutSeconds"] for c in self.model.call_args_list], [120, 120, 60])
        self.assertNotIn("proposal-0", self.model.call_args.args[2])
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["hasDiscussionSummary"])
        self.assertIsNone(self.generate(mode="view")["discussion"])

    def test_changed_files_keep_summary_until_refresh(self):
        self.turn("implement", 0, "one.py")
        self.native("module.create", name="记忆系统")
        self.assertTrue(self.generate(manual=False)["ok"])
        with closing(sqlite3.connect(self.state / "control.sqlite3")) as db, db:
            db.execute("UPDATE engine_usage_records SET changed_files_json=?",
                       (json.dumps(["one.py", "two.py"]),))
        store = ProjectMemoryStore(self.state, "A")
        self.native("sync")
        with store.connection() as db:
            row, = memory._rows(db, ["work"], "chat")
            self.assertEqual(row["status"], "ready")
            self.assertNotEqual(row["source_hash"], row["digest_hash"])
        root, = store.query_overview(summarized_only=True)
        self.assertEqual(root["card_count"], 1)
        item = dict(projectId="A", chatId="chat", id="work")
        memory.annotate_card_digests(self.state, [item])
        self.assertTrue(item["hasAiSummary"])
        self.assertEqual(self.generate(mode="view")["changedFiles"], ["one.py", "two.py"])
        self.model.assert_called_once()
        with store.connection(write=True) as db:
            db.execute("UPDATE cycle_digests SET status='pending'")
        self.native("sync")
        self.assertTrue(self.generate(mode="view")["cached"])
        self.assertFalse(self.generate(mode="generate", force=False)["cached"])
        self.assertEqual(self.model.call_count, 2)

    def test_readonly_work_joins_new_and_frozen_changes(self):
        self.turn("existing", 10, "one.py", chat="frozen")
        for chat in ("fresh", "frozen"):
            self.turn("inspect-" + chat, 20, "unused.py", key="ideas", chat=chat)
        with closing(sqlite3.connect(self.state / "control.sqlite3")) as db, db:
            db.execute("""UPDATE engine_usage_records SET readonly=1,changed_files_json='[]'
                WHERE job_id LIKE 'inspect-%'""")
        self.native("sync")
        store = ProjectMemoryStore(self.state, "A")
        with store.connection(write=True) as db:
            db.execute("UPDATE memory_cycles SET boundary='work' WHERE card_key='ideas'")
            existing, = memory._rows(db, ["work"], "frozen")
        self.turn("new", 30, "two.py", chat="fresh")
        with closing(sqlite3.connect(self.state / "chat_transcripts.sqlite3")) as db, db:
            db.execute("UPDATE chat_turns SET created_ts=? WHERE turn_id='inspect-frozen'", (self.now,))
        with closing(sqlite3.connect(self.state / "control.sqlite3")) as db, db:
            db.execute("UPDATE engine_usage_records SET finished_ts=? WHERE job_id='inspect-frozen'",
                       (self.now + 1,))
        self.native("sync")
        with store.connection() as db:
            for chat in ("fresh", "frozen"):
                self.assertFalse(memory._rows(db, ["ideas"], chat))
                row, = memory._rows(db, ["work"], chat)
                if chat == "frozen":
                    self.assertEqual(row["cycle_id"], existing["cycle_id"])
                self.assertIn("pre_discussion", json.loads(row["kind_flags"]))
                turns = db.execute("""SELECT payload FROM cycle_sources WHERE cycle_id=?
                    AND source_type='turn' ORDER BY position""", (row["cycle_id"],))
                self.assertEqual([json.loads(t[0])["origin"] for t in turns], ["pre_discussion", "card"])
        self.assertEqual(memory.sync_project_memory_facts(self.state, "A")["updated"], 0)

    def test_auto_notify_only_after_successful_generation(self):
        rid = self.turn("implement", 0, "one.py")
        notify = Mock(side_effect=RuntimeError("desktop closed"))
        memory.set_memory_change_notifier(notify)
        self.addCleanup(memory.set_memory_change_notifier, None)
        memory._auto_batch(self.state, [rid])
        self.assertTrue(self.generate(mode="view")["ok"])
        memory._auto_batch(self.state, [rid])
        notify.assert_called_once_with()
        followup = self.turn("followup", 10, "two.py")
        self.native("sync")
        self.assertTrue(self.generate(mode="view")["cached"])
        memory._auto_batch(self.state, [followup])
        self.assertEqual(notify.call_count, 2)
        self.assertEqual(self.model.call_count, 2)

    def test_rows_matches_unscoped_job_card_when_chat_id_passed(self):
        self.turn("work", 0, "one.py", chat="chat")
        self.native("sync")
        store = memory.ProjectMemoryStore(self.state, "A")
        with store.connection(write=True) as db:
            db.execute(
                "INSERT INTO memory_cycles (cycle_id, card_key, chat_id, started_at, occurred_at, time_source, "
                "kind_flags, excerpt, source_hash, boundary, visible, shared) "
                "VALUES ('cyc-job-1', 'job:me_test_1', '', 1, 1, 'finished_ts', '[\"change\"]', 'job done', 'h1', 'work', 1, 0)"
            )
            db.execute(
                "INSERT INTO memory_cycles (cycle_id, card_key, chat_id, started_at, occurred_at, time_source, "
                "kind_flags, excerpt, source_hash, boundary, visible, shared) "
                "VALUES ('cyc-ops-1', 'ops_empty_chat', '', 1, 1, 'finished_ts', '[\"change\"]', 'ops done', 'h2', 'work', 1, 0)"
            )
            db.commit()
        with store.connection() as db:
            matched = memory._rows(db, ["job:me_test_1"], "some-chat")
            self.assertEqual([r["cycle_id"] for r in matched], ["cyc-job-1"])
            # Non-job cards must stay strictly isolated by chat_id.
            self.assertEqual(memory._rows(db, ["ops_empty_chat"], "some-chat"), [])

    def test_auto_queue(self):
        old = self.turn("old", -7200, "old.py", key="old")
        new = self.turn("implement", 0, "one.py")
        talk = self.turn("talk", 10, key="conversation")
        self.turn("outside", 20, "outside.py", key="outside")
        with patch.object(memory.threading.Thread, "start") as start:
            memory.trigger_auto_distill_for_turns(self.state, [old, new, talk])
            memory.trigger_auto_distill_for_turns(self.state, [new])
            start.assert_called_once()
            memory._auto_worker()
        self.model.assert_called_once()
        with ProjectMemoryStore(self.state, "A").connection() as db:
            row, = db.execute("SELECT card_key,manual,status FROM memory_cycles JOIN cycle_digests USING(cycle_id)")
            self.assertEqual(tuple(row), ("work", 0, "ready"))
        self.ready.return_value = False, None, None
        pre = self.turn("pre-chat", 25, key="pre-chat")
        disabled = self.turn("disabled", 30, "no.py", key="disabled")
        memory._auto_batch(self.state, [pre, disabled])
        self.model.assert_called_once()
        with ProjectMemoryStore(self.state, "A").connection() as db:
            flag, = db.execute("SELECT kind_flags FROM memory_cycles WHERE visible AND card_key='disabled'").fetchone()
            self.assertIn("pre_discussion", json.loads(flag))

    def test_regenerate_failure_preserves_ready_digest_and_boundary(self):
        self.turn("implement", 0, "one.py")
        first = self.generate(manual=False)
        self.assertTrue(first["ok"])
        store = ProjectMemoryStore(self.state, "A")
        with store.connection() as db:
            boundary_before, = db.execute("SELECT boundary FROM memory_cycles WHERE card_key='work'").fetchone()
        self.assertEqual(boundary_before, "work")
        self.model.side_effect = TimeoutError("upstream timeout")
        failed = self.generate(mode="regenerate", force=True, manual=True)
        self.assertFalse(failed["ok"])
        view = self.generate(mode="view")
        self.assertTrue(view["ok"])
        self.assertEqual(view["digest"]["title"], self.card["title"])
        self.assertEqual(len(store.search_memory("按卡片归组")), 1)
        with store.connection() as db:
            boundary_after, = db.execute("SELECT boundary FROM memory_cycles WHERE card_key='work'").fetchone()
        self.assertEqual(boundary_after, "work")

    def test_manual_flag_preserved_and_auto_worker_keeps_requeued_turns(self):
        rid = self.turn("implement", 0, "one.py")
        self.assertTrue(self.generate(manual=True)["ok"])
        self.turn("followup", 10, "two.py")
        self.native("sync")
        self.assertTrue(self.generate(force=True, manual=False)["ok"])
        with ProjectMemoryStore(self.state, "A").connection() as db:
            manuals = [r[0] for r in db.execute("SELECT manual FROM cycle_digests")]
        self.assertTrue(any(m == 1 for m in manuals))

        seen_batches = []

        def fake_batch(state, batch):
            seen_batches.append(set(batch))
            if len(seen_batches) == 1:
                memory.trigger_auto_distill_for_turns(state, [rid])

        with patch.object(memory, "_auto_batch", side_effect=fake_batch), \
             patch.object(memory.threading.Thread, "start") as start:
            memory.trigger_auto_distill_for_turns(self.state, [rid])
            start.assert_called_once()
            memory._auto_worker()
        self.assertEqual(seen_batches, [{rid}, {rid}])

    def test_module_split_cascade_remove_and_auto_restore(self):
        self.turn("implement", 0, "one.py")
        self.assertTrue(self.generate()["ok"])
        confirmed = self.native("card.confirm_module", cardKey="work", chatId="chat", action="create", name="认证 / 登录")
        self.assertEqual(confirmed["moduleName"], "认证 / 登录")
        child_id = confirmed["moduleId"]
        store = ProjectMemoryStore(self.state, "A")
        parent_id = store.get_module(child_id)["parent_id"]
        self.assertIsNotNone(parent_id)
        self.assertEqual(store.get_module(parent_id)["name"], "认证")
        self.assertEqual(self.generate(mode="view")["assignedModules"][0]["label"], "认证 / 登录")

        self.native("module.remove", moduleId=parent_id)
        self.assertEqual(store.get_module(parent_id)["status"], "removed")
        self.assertEqual(store.get_module(child_id)["status"], "removed")
        self.assertEqual(self.generate(mode="view")["assignedModules"], [])
        self.native("module.restore", moduleId=child_id)
        self.assertEqual(store.get_module(parent_id)["status"], "active")
        self.assertEqual(store.get_module(child_id)["status"], "active")
        self.native("module.remove", moduleId=parent_id)

        restored_parent = self.native("module.create", name="认证")["moduleId"]
        self.assertEqual(restored_parent, parent_id)
        self.assertEqual(store.get_module(parent_id)["status"], "active")
        reconfirmed = self.native("card.confirm_module", cardKey="work", chatId="chat", action="create", name="认证 / 登录")
        self.assertEqual(reconfirmed["moduleId"], child_id)
        self.assertEqual(reconfirmed["moduleName"], "认证 / 登录")
        self.assertEqual(store.get_module(child_id)["status"], "active")

    def test_host_changes_utf8_sig_path_fallback_and_checkpoint_cache(self):
        (self.state / "projects.json").write_text(
            json.dumps({"projects": {"A": {"path": str(self.state / "root")}}}),
            encoding="utf-8-sig",
        )
        self.turn("patch", 0)
        with closing(sqlite3.connect(self.state / "control.sqlite3")) as db, db:
            db.execute("""CREATE TABLE activity(seq INTEGER PRIMARY KEY,project,chat_id,turn_id,
                created,action,status,summary,log,call_id)""")
            db.execute("""INSERT INTO activity VALUES(NULL,'A','chat','patch',?,
                'patch_project_files','completed','ignored.py','','cp1')""", (self.now,))
        cp_dir = self.state / "checkpoints"
        cp_dir.mkdir()
        cp_file = cp_dir / "cp_cached.json"
        cp_file.write_text(json.dumps(dict(project="A", callId="cp1",
                                           files=[dict(path=str(self.state / "root" / "src" / "bom.py"))])),
                           encoding="utf-8-sig")
        self.native("sync")
        self.assertEqual(self.native("timeline")["items"][0]["changed_files"], ["src/bom.py"])
        with patch.object(Path, "read_text", side_effect=AssertionError("checkpoint should hit cache")):
            from gemini_bridge.gembridge_ext import project_memory_cycles as cycles
            meta = cycles._checkpoint_meta(cp_file)
            self.assertEqual(meta["files"], [str(self.state / "root" / "src" / "bom.py")])

    def test_detail_task_ids_ascii_digits_uri_and_comma_job_ids(self):
        from gemini_bridge.gembridge_ext import project_memory_ops

        hash_dir = self.state / "dir#hash"
        hash_dir.mkdir()
        store = Store(hash_dir / "control.sqlite3", persistent_pool=False)
        with store.tx() as db:
            db.execute("INSERT INTO connections(id,label) VALUES('c','test')")
            db.executemany("""INSERT INTO activity(seq,cid,project,chat_id,turn_id,job_id,action,
                status,created,summary,log) VALUES(?,'c','A','chat',?,?,?,'completed',?,'done','')""", [
                (42, "t1", "me_a,me_b", "project_inspect", self.now),
                (43, "t2", "me_c, me_d", "project_inspect", self.now + 1),
                (44, "t3", "me_h1,me_h2", "policy.save", self.now + 2),
            ])
        expected = {
            "ops_42": "ops_42", "activity:42": "activity:42",
            "ops_\u0664\u0662": "", "activity:\u0664\u0662": "",
            "job:me_a": "job:me_a", "job:me_b": "job:me_b", "job:me_d": "job:me_d",
            "job:me_": "", "job:me_h2": "",
        }
        items = [dict(card_key=k) for k in expected]
        project_memory_ops._resolve_detail_task_ids(hash_dir, items)
        self.assertEqual({item["card_key"]: item["detailTaskId"] for item in items}, expected)

        rows_b, _ = store.activity_for_detail(job_id="me_b")
        rows_d, _ = store.activity_for_detail(job_id="me_d")
        rows_partial, _ = store.activity_for_detail(job_id="me_")
        self.assertIn("42", [row["id"] for row in rows_b])
        self.assertIn("43", [row["id"] for row in rows_d])
        self.assertEqual(rows_partial, [])

        matched = hub_hud_ops._find_ops_detail_card(
            [{"id": "g1", "turnId": "t1", "steps": [{"jobId": "me_a, me_b"}]}], "job:me_b", {}
        )
        self.assertEqual(matched["id"], "g1")
        with patch.object(hub_hud_ops.multi_engine, "get_multi_engine_manager") as manager, \
                patch.object(hub_hud_ops, "_detail_chat_payload", return_value={}):
            manager.return_value.list_jobs.return_value = []
            card = hub_hud_ops.read_ops("ops.detail", {"groupId": "job:me_b"}, hash_dir)["card"]
            self.assertIsNotNone(card)
            self.assertEqual(card["turnId"], "t1")
