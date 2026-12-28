"""End-to-end desktop memory operations against isolated local databases."""
from contextlib import closing
from datetime import date
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from gemini_bridge.gembridge_ext import hud_card_marks, project_memory_distiller
from gemini_bridge.gembridge_ext.hub_native_ops import handle_native_op
from gemini_bridge.gembridge_ext.project_memory_store import UNASSIGNED


class ProjectMemoryStage3Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name).resolve()
        projects = {pid: {"root": str(self.state / pid)} for pid in ("A", "B")}
        (self.state / "projects.json").write_text(json.dumps({"projects": projects}), encoding="utf-8")

    def request(self, op, pid="A", **params):
        return handle_native_op("memory." + op, {"projectId": pid, **params}, self.state)

    def call(self, op, pid="A", **params):
        result = self.request(op, pid, **params)
        self.assertTrue(result["ok"], result)
        self.assertEqual(pid, result["projectId"])
        return result

    def seed(self):
        ts = 1_770_000_000
        entries = [("one", "A", "hud.js"), ("two", "A", "hud.jsx"), ("other", "B", "private.py")]
        with closing(sqlite3.connect(self.state / "control.sqlite3")) as db, db:
            db.executescript("""
                CREATE TABLE activity(seq INTEGER PRIMARY KEY,project,chat_id,turn_id,job_id,created);
                CREATE TABLE engine_usage_records(job_id,project_id,finished_ts,readonly,
                    status,changed_files_json,ui_summary);
            """)
            for key, pid, path in entries:
                db.execute("INSERT INTO activity VALUES(NULL,?,?,?,?,?)", (pid, key, key, key, ts))
                db.execute("INSERT INTO engine_usage_records VALUES(?,?,?,0,'done',?,'完成')",
                           (key, pid, ts, json.dumps([path])))
        with closing(sqlite3.connect(self.state / "chat_transcripts.sqlite3")) as db, db:
            db.execute("""CREATE TABLE chat_turns(id INTEGER PRIMARY KEY,chat_id,turn_id,
                task_group_id,user_text,assistant_text,created_ts,order_verified)""")
            for key, _, _ in entries:
                db.execute("INSERT INTO chat_turns VALUES(NULL,?,?,?,?,?,?,1)",
                           (key, key, key, "question" + key, "回答", ts - 10))

    def create(self, name, parent=None):
        return self.call("module.create", name=name, parentId=parent)["moduleId"]

    def test_empty_reads_and_required_scope(self):
        data = self.call("overview")
        self.assertEqual(data["projects"], ["A", "B", UNASSIGNED])
        self.assertEqual(data["tree"], [])
        self.assertEqual(data["stats"], dict(totalCards=0, starredCount=0, readyDigestCount=0, moduleCount=0))
        self.assertEqual(self.call("timeline")["items"], [])
        self.assertEqual(self.call("overview", UNASSIGNED)["tree"], [])
        self.assertFalse(self.request("module.create", UNASSIGNED, name="X")["ok"])
        self.assertFalse(self.request("card.assign", UNASSIGNED, cardKey="x", moduleIds=["x"])["ok"])
        self.assertFalse(handle_native_op("memory.overview", {}, self.state)["ok"])
        self.assertFalse(self.request("sync", "../A")["ok"])
        self.assertFalse((self.state / "project_memory").exists())

    def test_modules_and_conflict_rollback(self):
        a, b = self.create("Alpha"), self.create("Beta")
        child = self.create("Cards", a)
        self.create("Cards", b)
        failure = self.request("module.merge", sourceId=a, targetId=b)
        self.assertFalse(failure["ok"])
        self.assertEqual(failure["error"]["code"], "merge_conflict")
        self.assertEqual(self.call("overview")["tree"], [])
        self.assertEqual(self.call("overview", summarizedOnly=False)["stats"]["moduleCount"], 4)
        self.call("module.rename", moduleId=child, name="Archive")
        self.call("module.merge", sourceId=a, targetId=b)
        root, = self.call("overview", summarizedOnly=False)["tree"]
        self.assertEqual(root["aliases"], ["Alpha"])
        self.assertEqual(root["children"][0]["aliases"], ["Cards"])
        self.call("module.remove", moduleId=b)
        self.assertEqual(self.call("overview", summarizedOnly=False)["tree"], [])
        removed = self.call("overview", includeRemoved=True, summarizedOnly=False)
        self.assertEqual(removed["tree"][0]["status"], "removed")
        self.call("module.restore", moduleId=b)
        self.assertEqual(self.call("overview", summarizedOnly=False)["tree"][0]["status"], "active")

    def test_filters_day_and_isolation(self):
        self.seed()
        self.assertEqual(self.call("sync")["count"], 2)
        self.assertEqual(self.call("overview", "B", sync=True, summarizedOnly=False)["stats"]["totalCards"], 1)
        hud_card_marks.set_card_starred(self.state, card_key="one", starred=True)
        self.assertEqual(self.call("overview")["stats"]["starredCount"], 0)
        self.assertEqual(self.call("overview", summarizedOnly=False)["stats"]["starredCount"], 1)
        self.assertEqual(len(self.call("timeline", pathPrefix="hud.js")["items"]), 2)
        self.assertEqual(len(self.call("timeline", limit=1, offset=1)["items"]), 1)
        for params in (dict(starredOnly=True), dict(query="questionone"), dict(pathPrefix="hud.js", exactPath=True)):
            item, = self.call("timeline", **params)["items"]
            self.assertEqual(item["card_key"], "one")
        cid = item["cycle_id"]
        self.assertEqual(self.call("detail", cycleId=cid)["detail"]["job_refs"], ["one"])
        self.assertFalse(self.request("detail", "B", cycleId=cid)["ok"])
        self.assertEqual(self.call("timeline", "B", query="questionone")["items"], [])
        self.assertEqual(self.call("timeline", pathPrefix="private.py")["items"], [])
        mid = self.create("HUD")
        self.assertFalse(self.request("module.rename", "B", moduleId=mid, name="Bad")["ok"])
        self.assertFalse(self.request("card.assign", "B", cardKey="other", moduleIds=[mid])["ok"])
        self.assertEqual(self.call("overview", "B")["tree"], [])
        self.assertEqual(len(list(self.state.glob("project_memory/*/memory.sqlite3"))), 2)

    def test_locked_card_and_persisted_digest(self):
        self.seed()
        self.call("sync")
        mid = self.create("Manual")
        self.call("card.assign", cardKey="one", chatId="one", moduleIds=[mid])
        digest = dict(title="标题", conclusion="DigestNeedle", decisions=["缓存"],
                      modules=[dict(domain="HUD", feature="Cards")])
        expected = {**digest, "tags": []}
        ai = project_memory_distiller.ai_reviewer
        with patch.object(ai, "is_flash_model_ready", return_value=(True, {"model": "flash-test"}, None)), \
                patch.object(ai, "_call_llm", return_value=json.dumps(digest)):
            self.call("card.distill", cardKey="one", chatId="one", force=True)
        item, = self.call("timeline", moduleId=mid, query="DigestNeedle")["items"]
        self.assertEqual(item["moduleNames"], ["Manual"])
        self.assertEqual(item["digest"], dict(status="ready", digest=expected, inputMode="full", model="flash-test"))
        summary = self.call("day", day=date.fromtimestamp(1_770_000_000).isoformat(), moduleId=mid)
        self.assertEqual(summary["counts"]["change"], 1)
        event, = summary["cycles"]
        self.assertEqual(event["digest"], item["digest"])
        self.assertEqual(event["moduleNames"], ["Manual"])
        detail = self.call("detail", cycleId=item["cycle_id"])["detail"]
        self.assertEqual(detail["digest"], item["digest"])
        self.assertEqual(detail["assignments"], [dict(module_id=mid, locked=1, method="manual")])
        self.assertEqual(self.call("overview")["stats"]["readyDigestCount"], 1)
