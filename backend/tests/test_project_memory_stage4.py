"""Project-only MCP reads and maintenance with real SQLite stores and a stub model."""
from datetime import date, datetime
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from gemini_bridge.gembridge_ext import hub_mcp_tools, hud_card_marks, project_memory_ops
from gemini_bridge.gembridge_ext import project_memory_backfill as jobs
from gemini_bridge.gembridge_ext import project_memory_distiller as distiller
from gemini_bridge.gembridge_ext.hub_native_ops import handle_native_op
from gemini_bridge.gembridge_ext.project_memory_cycles import _fact
from gemini_bridge.gembridge_ext.project_memory_store import ProjectMemoryStore, UNASSIGNED, resolve_scope
from gemini_bridge.permission_scope import Scope


class Stage4Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name).resolve()
        projects = {pid: {"root": str(self.state / pid)} for pid in ("A", "B")}
        (self.state / "projects.json").write_text(json.dumps({"projects": projects}), encoding="utf-8")
        self.store = ProjectMemoryStore(self.state, "A")
        self.answer = json.dumps(dict(title="Summary", conclusion="DigestNeedle", decisions=["Keep"],
                                      modules=[dict(domain="HUD", feature="Cards")], tags=["新增"]))
        ready = patch.object(distiller.ai_reviewer, "is_flash_model_ready", return_value=(True, {"model": "stub"}, None))
        self.ready = ready.start()
        self.addCleanup(ready.stop)
        model = patch.object(distiller.ai_reviewer, "_call_llm", return_value=self.answer)
        self.model = model.start()
        self.addCleanup(model.stop)

    def seed(self, key, order=0, path="", pid="A"):
        store = self.store if pid == "A" else ProjectMemoryStore(self.state, pid)
        source = dict(type="turn", id=key, at=1770000000 + order, time_source="created_ts",
                      kind_flags=["change" if path else "discussion"], excerpt="question " + key,
                      changed_files=[path] if path else [])
        fact = _fact(pid, key, key, [source], "anchor")
        store.upsert_cycle(fact)
        return fact["cycle_id"]

    def native(self, op, **params):
        result = handle_native_op("memory." + op, dict(projectId="A", **params), self.state)
        self.assertTrue(result["ok"], result)
        return result

    def memory_tool(self):
        ctx = Mock()
        ctx.projects.select.side_effect = lambda project, _: (project or "A", None, None)
        tools, scopes = {}, {}
        ctx.mcp.tool.side_effect = lambda **kw: lambda fn: tools.setdefault(fn.__name__, fn)
        ctx.register_tools.side_effect = lambda names, fn: scopes.update(dict.fromkeys(names, fn))
        hub_mcp_tools._register_project_memory(ctx, self.state)
        hub_mcp_tools._register_scope_resolvers(ctx, Mock(), Mock())
        read = tools["project_memory"]
        self.assertTrue(ctx.mcp.tool.call_args.kwargs["annotations"].readOnlyHint)
        self.assertEqual(scopes["project_memory"](ctx, "", "project_memory", {"project": "B"}),
                         Scope("B", ("read",), [], "project_memory"))
        return read

    def test_project_memory(self):
        read = self.memory_tool()
        other = self.state / "project_memory" / resolve_scope(self.state, "B")[0]
        self.assertFalse(other.exists())
        self.assertEqual(read(project="B")["tree"], [])
        self.assertFalse(other.exists())
        cid = self.seed("alpha", path="one.py")
        self.seed("private", pid="B")
        mid = self.store.create_module("Domain")
        self.store.assign_card("alpha", [mid])
        overview = read(sync=True, summarized_only=False)
        self.assertEqual(read()["stats"]["totalCards"], 0)
        self.assertEqual(read("search")["items"], [])
        native_overview = self.native("overview")
        self.assertEqual(native_overview["stats"]["totalCards"], 0)
        self.assertEqual([(n["module_id"], n["card_count"]) for n in native_overview["tree"]], [(mid, 0)])
        self.assertEqual(overview["stats"]["totalCards"], 1)
        self.assertNotIn("projects", overview)
        self.assertEqual(overview["tree"][0]["module_id"], mid)
        self.assertEqual(read("module", module_id=mid, summarized_only=False)["items"][0]["cycle_id"], cid)
        self.assertEqual(read("day")["day"], date.today().isoformat())
        day = datetime.fromtimestamp(1770000000).date().isoformat()
        cycle, = read("day", day=day, summarized_only=False, view="full")["cycles"]
        self.assertEqual(cycle["card_key"], "alpha")
        self.assertTrue(cycle["sources"])
        self.assertIn("alpha", cycle["excerpt"])
        hit, = read("search", query="alpha", path_prefix="one.py", exact_path=True, summarized_only=False)["items"]
        self.assertEqual(hit["cycle_id"], cid)
        self.assertIn("alpha", hit["excerpt"])
        self.assertNotIn("excerptTruncated", hit)
        self.assertEqual(read("detail", cycle_id=cid)["detail"]["card_key"], "alpha")
        self.assertEqual(read("search", query="private", summarized_only=False)["items"], [])
        self.assertEqual(read("search", project="B", query="alpha", summarized_only=False)["items"], [])
        self.assertFalse(read("detail", project="B", cycle_id=cid)["ok"])
        self.assertFalse(read("module", project="B", module_id=mid)["ok"])
        self.assertEqual(read("bootstrap")["error"]["code"], "invalid_action")

    def test_memory_catalog_pages_and_detail(self):
        read = self.memory_tool()
        other = self.seed("other", 0, "other.py")
        first = self.seed("multi", 1, "a.py")
        source = dict(type="turn", id="second", at=1770000002, time_source="created_ts",
                      kind_flags=["change"], excerpt="followup", changed_files=["a.py", "b.py"])
        second = _fact("A", "multi", "multi", [source], "anchor")
        self.store.upsert_cycle(second)
        digest = dict(json.loads(self.answer), conclusion="长" * 121, discussion={"summary": "why"})
        with self.store.connection(write=True) as db:
            for cid in (first, second["cycle_id"], other):
                db.execute("INSERT INTO cycle_digests(cycle_id,status,digest_json) VALUES(?,'ready',?)",
                           (cid, json.dumps(digest)))
                self.store._index(db, cid)
        with patch.object(project_memory_ops, "_resolve_detail_task_ids") as resolve, patch.object(
                ProjectMemoryStore, "_complete", wraps=ProjectMemoryStore._complete) as complete:
            page = read("search", limit=1)
            resolve.assert_not_called()
            complete.assert_called_once()
            self.assertFalse(complete.call_args.kwargs["include_files"])
            self.assertEqual([r["cycle_id"] for r in complete.call_args.args[1]], [second["cycle_id"], first])
        self.assertEqual((page["hasMore"], page["nextOffset"]), (True, 1))
        card, = page["items"]
        self.assertEqual(set(card), {"cycle_id", "card_key", "chat_id", "occurred_at", "moduleNames",
                                     "starred", "note", "hasDiscussionSummary", "changedFilesCount",
                                     "title", "tags", "conclusion"})
        self.assertEqual(card["changedFilesCount"], 2)
        self.assertEqual(card["conclusion"], "长" * 120 + "…")
        self.assertTrue(card["hasDiscussionSummary"])
        last = read("search", limit=1, offset=page["nextOffset"])
        self.assertEqual((last["hasMore"], last["nextOffset"]), (False, None))
        self.assertEqual([r["cycle_id"] for r in last["items"]], [other])
        cycles = read("search", group_by_card=False, limit=2)
        self.assertEqual((cycles["hasMore"], cycles["nextOffset"]), (True, 2))
        self.assertEqual([r["cycle_id"] for r in cycles["items"]], [second["cycle_id"], first])
        self.assertFalse(read("search", view="invalid")["ok"])
        self.assertEqual(read("search", query="followup")["items"], [])
        timeline, = read("search", query="followup", search_scope="all", view="timeline")["items"]
        self.assertNotIn("excerpt", timeline)
        self.assertEqual(timeline["digest"]["digest"], digest)
        self.assertEqual(timeline["changed_files"], ["a.py", "b.py"])
        self.assertTrue({"detailTaskId", "module_ids", "kind_flags", "started_at"} <= timeline.keys())
        with self.store.connection(write=True) as db:
            db.execute("DELETE FROM cycle_digests WHERE cycle_id=?", (second["cycle_id"],))
            self.store._index(db, second["cycle_id"])
        for view in ("catalog", "timeline", "full"):
            hit, = read("search", summarized_only=False, limit=1, view=view)["items"]
            self.assertEqual((hit["cycle_id"], hit["digestCycleId"]), (second["cycle_id"], first))
            self.assertEqual("excerpt" in hit, view == "full")
        detail = read("detail", cycle_id=hit["digestCycleId"])["detail"]
        self.assertTrue(detail["sources"])
        self.assertIn("multi", detail["excerpt"])
        self.assertEqual(detail["digest"]["digest"], digest)

    def test_memory_day_views(self):
        read = self.memory_tool()
        self.seed("ready", path="one.py")
        self.assertEqual(self.native("bootstrap")["succeeded"], 1)
        self.seed("raw", 1)
        day = datetime.fromtimestamp(1770000000).date().isoformat()
        for view in ("catalog", "timeline", "full"):
            result = read("day", day=day, view=view)
            self.assertEqual(result["day"], day)
            self.assertEqual(result["counts"], {"change": 1})
            cycle, = result["cycles"]
            self.assertEqual("sources" in cycle, view == "full")
            self.assertEqual("excerpt" in cycle, view == "full")
            self.assertEqual("digest" in cycle, view != "catalog")
            if view == "catalog":
                self.assertEqual((cycle["title"], cycle["changedFilesCount"]), ("Summary", 1))
        source = dict(type="turn", id="long", at=1770000002, time_source="created_ts",
                      kind_flags=["discussion"], excerpt="文" * 201, changed_files=[])
        self.store.upsert_cycle(_fact("A", "long", "long", [source], "anchor"))
        result = read("day", day=day, summarized_only=False)
        self.assertEqual(result["counts"], {"change": 1, "discussion": 2})
        preview = result["cycles"][-1]
        self.assertEqual(preview["excerpt"], "文" * 200)
        self.assertTrue(preview["excerptTruncated"])
        self.assertNotIn("sources", preview)

    def test_bootstrap(self):
        self.seed("star")
        self.seed("note", 1)
        self.seed("other", 2, "other.js")
        self.seed("repeat", 3, "main.js")
        self.seed("change", 4, "main.js")
        self.seed("discussion", 5)
        hud_card_marks.set_card_starred(self.state, card_key="star", starred=True)
        hud_card_marks.set_card_note(self.state, card_key="note", note="important")
        with patch.object(distiller, "distill_card_memory", wraps=distiller.distill_card_memory) as generate:
            result = self.native("bootstrap", maxCards=4)
            self.assertEqual((result["selected"], result["succeeded"]), (4, 4), result)
            self.assertEqual([c.args[2] for c in generate.call_args_list], ["note", "star", "change", "other"])
        self.assertFalse(self.store.query_overview())
        self.assertFalse(jobs.bootstrap_project_tree(self.state, UNASSIGNED)["ok"])
        self.ready.return_value = False, None, None
        result = jobs.bootstrap_project_tree(self.state, "A")
        self.assertEqual(result["error"]["code"], "ai_model_not_ready")
        self.assertEqual((result["selected"], result["failed"]), (2, 1))

    def wait_status(self, state):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            status = self.native("backfill.status")
            if status["state"] == state and not status["currentCardKey"]:
                return status
            time.sleep(0.01)
        self.fail(str(status))

    def block_first(self):
        entered, release = threading.Event(), threading.Event()

        def respond(*args, **kwargs):
            entered.set()
            release.wait(10)
            return self.answer

        self.model.side_effect = respond
        self.addCleanup(jobs.cancel_backfill, self.state, "A")
        self.addCleanup(release.set)
        self.assertEqual(self.native("backfill.start")["state"], "running")
        self.assertTrue(entered.wait(10))
        return release

    def test_pause_resume(self):
        self.seed("ready")
        self.native("bootstrap")
        cid = self.seed("locked", 2)
        self.seed("last", 1)
        mid = self.store.create_module("Manual")
        self.store.assign_card("locked", [mid], locked=True)
        self.model.reset_mock()
        with patch.object(distiller, "distill_card_memory", wraps=distiller.distill_card_memory) as generate:
            release = self.block_first()
            self.assertEqual(jobs.get_backfill_status(self.state, "B")["state"], "idle")
            self.assertEqual(self.native("backfill.pause")["currentCardKey"], "locked")
            release.set()
            self.assertEqual(self.wait_status("paused")["processed"], 1)
            self.native("backfill.start")
            status = self.wait_status("completed")
            self.assertEqual((status["total"], status["processed"], status["succeeded"]), (2, 2, 2))
            self.assertEqual([c.args[2] for c in generate.call_args_list], ["locked", "last"])
        self.assertEqual(self.store.get_cycle_detail(cid)["assignments"],
                         [dict(module_id=mid, locked=1, method="manual")])

    def test_cancel(self):
        self.seed("first", 2)
        self.seed("last", 1)
        release = self.block_first()
        self.native("backfill.cancel")
        release.set()
        self.assertEqual(self.wait_status("cancelled")["processed"], 1)
        self.assertEqual(self.model.call_count, 1)
        jobs.start_backfill(self.state, "A", step_delay=0)
        self.assertEqual(self.wait_status("completed")["succeeded"], 1)

    def test_rebuild(self):
        self.assertEqual(jobs.rebuild_project_index(self.state, "B"), {"ok": True, "rebuilt": False})
        cid = self.seed("one")
        self.native("bootstrap")
        mid = self.store.create_module("Manual")
        self.store.rename_module(mid, "Renamed")
        self.store.merge_modules(self.store.create_module("Old"), mid)
        self.store.assign_card("one", [mid])
        hud_card_marks.set_card_starred(self.state, card_key="one", starred=True)
        hud_card_marks.set_card_note(self.state, card_key="one", note="keep")

        def snapshot():
            with self.store.connection() as db:
                return [[tuple(r) for r in db.execute("SELECT * FROM " + table + " ORDER BY rowid")]  # noqa: S608
                        for table in ("modules", "module_aliases", "cycle_modules", "cycle_digests")]

        before = snapshot()
        self.assertTrue(all(before))
        with self.store.connection(write=True) as db:
            db.execute("DELETE FROM memory_fts")
        self.assertEqual(self.store.search_memory("DigestNeedle"), [])
        self.assertTrue(self.native("rebuild_index")["rebuilt"])
        self.assertEqual(snapshot(), before)
        hit = self.store.search_memory("DigestNeedle", starred_only=True)[0]
        self.assertEqual((hit["cycle_id"], hit["note"]), (cid, "keep"))

    def test_partial_ready_card_is_backfilled(self):
        self.seed("multi", order=1, path="a.py")
        self.assertEqual(self.native("bootstrap")["succeeded"], 1)
        self.assertEqual(jobs._pending(self.store), [])
        extra_src = dict(type="turn", id="multi-2", at=1770000010, time_source="created_ts",
                         kind_flags=["change"], excerpt="followup multi", changed_files=["b.py"])
        self.store.upsert_cycle(_fact("A", "multi", "multi", [extra_src], "anchor"))
        self.assertEqual([r["card_key"] for r in jobs._pending(self.store)], ["multi"])
        self.model.reset_mock()
        outcome, error = jobs._distill(self.store, "multi", "multi")
        self.assertEqual((outcome, error), ("succeeded", None))
        self.model.assert_called_once()
        self.assertEqual(jobs._pending(self.store), [])

    def test_active_empty_module_visible_without_ready_cards(self):
        active_id = self.store.create_module("预建模块", status="active")
        self.store.create_module("候选模块", status="candidate")
        overview = self.native("overview")
        self.assertEqual(overview["stats"]["totalCards"], 0)
        self.assertEqual([(n["module_id"], n["name"], n["card_count"]) for n in overview["tree"]],
                         [(active_id, "预建模块", 0)])
