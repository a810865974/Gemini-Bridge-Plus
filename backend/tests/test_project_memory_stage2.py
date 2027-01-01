"""Stage 2 card digests, using real cycle reconciliation and a stub model."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from gemini_bridge.gembridge_ext import hud_ai_summary as hud
from gemini_bridge.gembridge_ext import project_memory_distiller as memory
from gemini_bridge.gembridge_ext.project_memory_store import ProjectMemoryStore, UNASSIGNED


class ProjectMemoryStage2Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name).resolve()
        (self.state / "projects.json").write_text(json.dumps({
            "projects": {"A": {"root": str(self.state / "root")}, "B": {"root": str(self.state / "other")}}
        }), encoding="utf-8")
        self.cfg = {"model": "flash-test", "timeoutSeconds": 0.0}
        self.digest = {"title": "修复项目摘要", "conclusion": "已完成 DigestNeedle", "decisions": ["保留缓存"],
                       "modules": [{"domain": "HUD", "feature": "Cards"}]}
        ready = patch.object(memory.ai_reviewer, "is_flash_model_ready", return_value=(True, self.cfg, None))
        self.ready = ready.start()
        self.addCleanup(ready.stop)
        llm = patch.object(memory.ai_reviewer, "_call_llm", return_value=json.dumps(self.digest))
        self.llm = llm.start()
        self.addCleanup(llm.stop)

    def seed(self, key="one", count=1, pid="A", files=("hud.js",)):
        with closing(sqlite3.connect(self.state / "control.sqlite3")) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS activity(seq INTEGER PRIMARY KEY,project,chat_id,turn_id,job_id,created);
                CREATE TABLE IF NOT EXISTS engine_usage_records(job_id,project_id,finished_ts,readonly,
                    status,changed_files_json,ui_summary);
            """)
            db.execute("INSERT INTO activity VALUES(NULL,?,?,?,?,?)", (pid, key, key, key, 100))
            # Keep every turn in the card evidence for the retry and turn-count tests.
            db.executemany("INSERT INTO activity VALUES(NULL,?,?,?,?,?)",
                           [(pid, key, f"{key}-{i}", None, i + 1) for i in range(count - 1)])
            db.execute("INSERT INTO engine_usage_records VALUES(?,?,100,0,'done',?,'完成')",
                       (key, pid, json.dumps(files)))
        with closing(sqlite3.connect(self.state / "chat_transcripts.sqlite3")) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS chat_turns(id INTEGER PRIMARY KEY, chat_id,turn_id,
                task_group_id,user_text,assistant_text,created_ts,order_verified)""")
            for i in range(count):
                tid = key if i == count - 1 else f"{key}-{i}"
                db.execute("INSERT INTO chat_turns VALUES(NULL,?,?,?,?,?,?,1)",
                           (key, tid, key, f"question-{i}", "回答", i + 1))

    def generate(self, key="one", **kwargs):
        return memory.distill_card_memory(self.state, "A", key, key, **kwargs)

    def test_full_persistence_search_and_zero_model_view(self):
        self.seed(count=3)
        before = memory.digests_state_sig(self.state)
        result = self.generate()
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["cached"])
        self.assertEqual(result["changedFiles"], ["hud.js"])
        expected = {**self.digest, "tags": []}
        self.assertEqual(result["digest"], expected)
        self.assertEqual(self.llm.call_args_list[0].args[0]["timeoutSeconds"], 120.0)
        self.assertEqual(self.cfg["timeoutSeconds"], 0.0)
        self.assertNotEqual(before, memory.digests_state_sig(self.state))
        store = ProjectMemoryStore(self.state, "A")
        self.assertEqual(store.search_memory("DigestNeedle")[0]["card_key"], "one")
        with store.connection() as db:
            row = db.execute("SELECT * FROM cycle_digests").fetchone()
            self.assertEqual((row["status"], row["input_mode"], row["manual"], row["schema_version"]),
                             ("ready", "full", 1, memory.SCHEMA_VERSION))
            self.assertEqual((row["source_turn_count"], row["used_turn_count"], row["error_code"]), (3, 3, ""))
            self.assertEqual(
                row["source_hash"],
                db.execute("SELECT source_hash FROM memory_cycles WHERE cycle_id=?", (row["cycle_id"],)).fetchone()[0],
            )
            self.assertEqual(json.loads(row["digest_json"]), expected)
        self.ready.reset_mock()
        self.llm.reset_mock()
        for cached in (self.generate(), self.generate(mode="view", force=True),
                       memory.get_card_memory_summary(self.state, "A", "one")):
            self.assertTrue(cached["cached"])
            self.assertEqual(cached["markdown"], result["markdown"])
        self.ready.assert_not_called()
        self.llm.assert_not_called()

    def test_retry_usage_persisted_and_cached(self):
        self.seed()
        responses = [("{}", {"total_tokens": 11}), (json.dumps(self.digest), {"total_tokens": 31})]
        with patch.object(memory.ai_reviewer, "call_llm_with_usage", side_effect=responses) as llm:
            result = self.generate()
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["totalTokens"], 42)
            cached = self.generate()
            self.assertTrue(cached["cached"])
            self.assertEqual(cached["totalTokens"], 42)
            self.assertEqual(llm.call_count, 2)
        with ProjectMemoryStore(self.state, "A").connection() as db:
            self.assertEqual(db.execute("SELECT total_tokens FROM cycle_digests").fetchone()[0], 42)

    def test_legacy_digest_readonly_then_migration(self):
        self.seed()
        result = self.generate()
        self.assertTrue(result["ok"], result)
        store = ProjectMemoryStore(self.state, "A")
        with store.connection(write=True) as db:
            db.execute("ALTER TABLE cycle_digests DROP COLUMN total_tokens")
        self.llm.reset_mock()
        cached = self.generate(mode="view")
        self.assertEqual(cached["totalTokens"], 0)
        self.assertEqual(cached["markdown"], result["markdown"])
        with store.connection() as db:
            self.assertNotIn("total_tokens", {r[1] for r in db.execute("PRAGMA table_info(cycle_digests)")})
        with ProjectMemoryStore(self.state, "A").connection() as db:
            self.assertEqual(db.execute("SELECT total_tokens FROM cycle_digests").fetchone()[0], 0)
        self.llm.assert_not_called()

    def test_retry_uses_last_ten_turns(self):
        self.seed(count=14)
        for exc in (TimeoutError(), RuntimeError("HTTP 413"), ValueError("context too long")):
            with self.subTest(exc=exc):
                self.llm.reset_mock()
                self.llm.side_effect = [exc, json.dumps(self.digest), json.dumps({"summary": "思路", "points": []})]
                result = self.generate(force=True)
                self.assertTrue(result["ok"], result)
                self.assertEqual((result["inputMode"], result["turnCount"], result["usedTurnCount"]),
                                 ("recent_10", 14, 10))
                self.assertEqual([c.args[0]["timeoutSeconds"] for c in self.llm.call_args_list[:2]], [120.0, 60.0])
                self.assertNotIn("question-3", self.llm.call_args_list[1].args[2])
                self.assertIn("question-4", self.llm.call_args_list[1].args[2])
                self.assertIn("近10轮降级", result["markdown"])

    def test_double_failure_persisted(self):
        self.seed()
        self.llm.side_effect = TimeoutError("private detail")
        result = self.generate()
        self.assertFalse(result["ok"])
        self.assertNotIn("private detail", str(result))
        self.assertEqual(self.llm.call_count, 2)
        with ProjectMemoryStore(self.state, "A").connection() as db:
            row = db.execute("SELECT status,error_code FROM cycle_digests").fetchone()
            self.assertEqual(tuple(row), ("failed", result["error"]["code"]))
        self.assertFalse(self.generate(mode="view")["ok"])
        self.assertEqual(self.llm.call_count, 2)

    def test_strict_schema(self):
        for invalid in ({"extra": 1}, {"title": " "}, {"conclusion": 1}, {"decisions": [None]},
                        {"tags": "bad"}, {"modules": {}}, {"modules": [{"domain": "D"}]},
                        {"modules": [{"domain": "D", "feature": None}]}, {"discussion": {"summary": "missing points"}}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                memory._validate({**self.digest, **invalid})
        with self.assertRaises(ValueError):
            memory._validate({"title": "标题"})
        self.seed()
        self.llm.return_value = json.dumps({**self.digest, "modules": []})
        self.assertTrue(self.generate()["ok"])

    def test_file_tag_routes_to_doc_except_unassigned(self):
        self.seed()
        self.llm.return_value = json.dumps({**self.digest, "modules": [{"domain": "文档", "feature": ""}]})
        self.assertTrue(self.generate()["ok"])
        doc, = ProjectMemoryStore(self.state, "A").query_overview()
        self.assertEqual((doc["name"], doc["status"], doc["card_count"]), ("文档", "active", 1))
        self.seed("unknown", pid="")
        self.llm.return_value = json.dumps(self.digest)
        result = hud._hud_ai_summary(self.state, {"scope": "card", "cardId": "unknown", "chatId": "unknown"})
        self.assertTrue(result["ok"], result)
        self.assertFalse(ProjectMemoryStore(self.state, UNASSIGNED).query_overview())

    def test_promotion_aliases_redirects_and_lock(self):
        self.seed()
        self.seed("two")
        store = ProjectMemoryStore(self.state, "A")
        store.create_module("Cards", store.create_module("HUD"))
        self.generate()
        self.generate(mode="regenerate")
        domain, = store.query_overview()
        child, = domain["children"]
        self.assertEqual((domain["status"], child["status"]), ("candidate", "candidate"))
        store.rename_module(domain["module_id"], "Console")
        target = store.create_module("Timeline", domain["module_id"])
        store.merge_modules(child["module_id"], target)
        self.llm.reset_mock()
        self.llm.return_value = json.dumps({**self.digest, "modules": [{"domain": "hud", "feature": "CARDS"}]})
        self.assertTrue(self.generate("two")["ok"])
        self.assertIn("HUD", self.llm.call_args_list[0].args[2])
        domain, = store.query_overview()
        child, = domain["children"]
        self.assertEqual(child["module_id"], target)
        self.assertEqual((domain["status"], child["status"]), ("active", "active"))
        self.assertTrue(self.generate()["cached"])
        manual = store.create_module("Manual")
        store.assign_card("one", [manual])
        self.generate(force=True)
        self.assertEqual(store.search_memory(module_id=manual)[0]["module_ids"], [manual])

    def test_shared_hub_filtered_from_candidates(self):
        for key in ("a", "b", "c", "d"):
            self.seed(key, files=("hud.js", "specific.py") if key in ("a", "d") else ("hud.js",))
        memory.sync_project_memory_facts(self.state, "A")
        store = ProjectMemoryStore(self.state, "A")
        for key in ("a", "b", "c"):
            store.assign_card(key, [store.create_module(key)])
        removed = store.create_module("removed-domain")
        store.remove_module(removed)
        self.generate("d")
        prompt = json.loads(self.llm.call_args_list[0].args[2])
        self.assertEqual(prompt["fileCandidates"], {"specific.py": ["a"]})
        self.assertNotIn("removed-domain", str(prompt["tree"]))

    def test_hud_scope_routing_and_readonly_annotations(self):
        item = {"id": "one", "orgKey": "legacy", "chatId": "one", "projectId": "A"}
        memory.annotate_card_digests(self.state, [item])
        memory.digests_state_sig(self.state)
        self.assertFalse((self.state / "project_memory").exists())
        self.seed()
        req = {"scope": "card", "cardId": "one", "key": "legacy", "chatId": "one", "projectId": "A"}
        with patch.object(hud, "_hud_ai_cards", return_value=([{"chatKey": "group", "id": "one"}], {}, {})) as cards:
            self.assertTrue(hud._hud_ai_summary(self.state, req)["ok"])
            calls = self.llm.call_count
            self.assertTrue(hud._hud_ai_summary(self.state, {**req, "mode": "view"})["cached"])
            cards.assert_not_called()
            self.assertEqual(self.llm.call_count, calls)
            self.llm.return_value = '{"markdown":"# Handoff"}'
            with patch.object(hud, "_hud_ai_turns", return_value=(["chat"], 0)):
                result = hud._hud_ai_summary(self.state, {"scope": "chat", "key": "group"})
            self.assertEqual(result["markdown"], "# Handoff")
            cards.assert_called_once()
        other = {**item, "projectId": "B"}
        before = {p for p in self.state.rglob("*") if p.name != "memory.sqlite3-shm"}
        memory.annotate_card_digests(self.state, [item, other])
        self.assertEqual(before, {p for p in self.state.rglob("*") if p.name != "memory.sqlite3-shm"})
        self.assertTrue(item["hasAiSummary"])
        self.assertFalse(item["hasDiscussionSummary"])
        self.assertEqual(item["aiSummaryTitle"], self.digest["title"])
        self.assertEqual(item["aiSummaryModules"], self.digest["modules"])
        self.assertEqual(item["aiSummaryTags"], [])
        self.assertFalse(other["hasAiSummary"])

    def test_host_direct_edit_card_without_turn_id_matches_card_id(self):
        with closing(sqlite3.connect(self.state / "control.sqlite3")) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS activity(
                    seq INTEGER PRIMARY KEY, project, action, status, created, summary, log, chat_id, turn_id, card_id
                );
            """)
            db.executemany(
                "INSERT INTO activity VALUES(NULL,?,?,?,?,?,?,?,?,?)",
                [
                    ("A", "apply_patch", "done", 101, "patch a.py", "a.py", "chat-direct", "", "ops_direct_1"),
                    ("A", "apply_patch", "done", 102, "patch b.py", "b.py", "chat-direct", "", "ops_direct_1"),
                ],
            )
        result = memory.distill_card_memory(
            self.state, "A", "ops_direct_1", "chat-direct", card_id="ops_direct_1", turn_id="",
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["digest"], {**self.digest, "tags": []})
        store = ProjectMemoryStore(self.state, "A")
        with store.connection() as db:
            rows = db.execute("SELECT card_key FROM memory_cycles WHERE visible").fetchall()
        self.assertEqual([r[0] for r in rows], ["ops_direct_1", "ops_direct_1"])
        cached = memory.distill_card_memory(
            self.state, "A", "ops_direct_1", "chat-direct", mode="view", card_id="ops_direct_1", turn_id="",
        )
        self.assertTrue(cached["ok"] and cached["cached"], cached)


class CallLlmUsageTests(unittest.TestCase):
    def test_call_llm_with_usage(self):
        cfg = {"baseUrl": "https://example.invalid", "model": "small", "apiKey": ""}
        cases = [
            ("openai", {"choices": [{"message": {"content": "ok"}}],
                        "usage": {"prompt_tokens": 7, "completion_tokens": 3}}, 10),
            ("gemini", {"candidates": [{"content": {"parts": [{"text": "ok"}]}}],
                        "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 3,
                                          "totalTokenCount": 14}}, 14),
        ]
        for provider, payload, total in cases:
            with self.subTest(provider=provider), patch("urllib.request.urlopen") as http:
                http.return_value.__enter__.return_value.read.return_value = json.dumps(payload).encode("utf-8")
                text, usage = memory.ai_reviewer.call_llm_with_usage(
                    {**cfg, "provider": provider}, "system", "user",
                )
                self.assertEqual(text, "ok")
                self.assertEqual(usage, {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": total})
        with patch.object(memory.ai_reviewer, "_call_llm", return_value="mock"):
            self.assertEqual(memory.ai_reviewer.call_llm_with_usage(cfg, "system", "user"), ("mock", {}))

    def test_hud_ai_summary_chat_total_tokens(self):
        from gemini_bridge.gembridge_ext import hud_ai_summary

        cfg = {"provider": "openai", "baseUrl": "https://example.invalid", "model": "small", "apiKey": ""}
        cards = [{"chatKey": "c1", "chatId": "chat-1", "id": "t1"}]
        md = "## 总结\n已完成"
        with (
            patch.object(hud_ai_summary.ai_reviewer, "is_flash_model_ready", return_value=(True, cfg, "")),
            patch.object(hud_ai_summary, "_hud_ai_cards", return_value=(cards, {}, {})),
            patch.object(hud_ai_summary, "_hud_ai_turns", return_value=(["[T01/1] 核对"], 0)),
            patch.object(hud_ai_summary.ai_reviewer, "call_llm_with_usage",
                         return_value=(json.dumps({"markdown": md}), {"total_tokens": 456})),
        ):
            res = hud_ai_summary._hud_ai_summary(Path("."), {"scope": "chat", "key": "c1", "chatId": "chat-1"})
        self.assertTrue(res["ok"])
        self.assertEqual(res["totalTokens"], 456)
