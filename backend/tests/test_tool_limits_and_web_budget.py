"""Unit tests for tool limit alignment, patch self-healing, include_diff defaults, and Gemini Web 11-round budget."""
from __future__ import annotations

import asyncio
import hashlib
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from mcp.server.fastmcp import FastMCP
from pydantic import ValidationError

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from gemini_bridge import project_edit
from gemini_bridge.control_store import Store
from gemini_bridge.gembridge_ext import hub_mcp_tools
from gemini_bridge.gembridge_ext.hub_mcp_tools import (
    _make_multi_engine_scope_resolver,
    _project_inspect_summary,
)
from gemini_bridge.gembridge_ext.multi_engine import job_runner
from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager
from gemini_bridge.gembridge_ext.multi_engine.prompt_hygiene import _build_gemini_web_prefix
from gemini_bridge.gembridge_ext.multi_engine.session_router import (
    decide_session_route,
    detect_gemini_web_tool_exhausted,
)
from gemini_bridge.gembridge_ext.power_pack import project_inspect_impl
from gemini_bridge.permission_engine import Permissions, ProtectedMCP
from gemini_bridge.project_edit import Edit, PatchFile, _limit_batch_edits, plan_patches


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class TestPatchLimitsAndSelfHealing(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_patch_and_write_batch_limits(self) -> None:
        # 24 edits in a single PatchFile allowed; 25 rejected
        ok_edits = [Edit(old_text=f"a{i}", new_text=f"b{i}") for i in range(24)]
        pf = PatchFile(path="a.py", edits=ok_edits)
        self.assertEqual(len(pf.edits), 24)
        with self.assertRaises(ValidationError):
            PatchFile(path="a.py", edits=[Edit(old_text=f"a{i}", new_text=f"b{i}") for i in range(25)])

        # 64 total edits across 16 files allowed; 65 rejected
        files_64 = [PatchFile(path=f"f{i}.py", edits=[Edit(old_text=f"o{j}", new_text=f"n{j}") for j in range(4)]) for i in range(16)]
        self.assertEqual(len(_limit_batch_edits(files_64)), 16)
        files_65 = [*files_64[:-1], PatchFile(path="f15.py", edits=[Edit(old_text=f"o{j}", new_text=f"n{j}") for j in range(5)])]
        with self.assertRaisesRegex(ValueError, "at most 64 edits"):
            _limit_batch_edits(files_65)

        # Schema maxItems for patch_project_files (16) and write_project_files (10)
        mcp = FastMCP("limits-check")
        project_edit.add_edit_tools(mcp, None)
        patch_tool = mcp._tool_manager.get_tool("patch_project_files")
        write_tool = mcp._tool_manager.get_tool("write_project_files")
        self.assertEqual(patch_tool.parameters["properties"]["files"]["maxItems"], 16)
        self.assertEqual(write_tool.parameters["properties"]["files"]["maxItems"], 10)
        self.assertIn("64", patch_tool.description)
        self.assertIn("256KiB", write_tool.description)

    def test_mismatch_and_stale_sha_self_healing_snippets(self) -> None:
        lines = [f"line_{i} = {i}\n" for i in range(1, 25)]
        content = "".join(lines)
        target = self.root / "sample.py"
        target.write_bytes(content.encode("utf-8"))
        sha = _sha(content)

        # old_text mismatch returns ±6-line snippet and current_sha256
        item_bad = PatchFile(path="sample.py", edits=[Edit(old_text="line_12 = 999", new_text="line_12 = 0", start_line=12)])
        with self.assertRaises(ValueError) as ctx_mismatch:
            plan_patches([target], [item_bad], dry_run=False)
        msg = str(ctx_mismatch.exception)
        self.assertIn(f"current_sha256={sha[:16]}", msg)
        self.assertIn("6 | line_6 = 6", msg)
        self.assertIn("18 | line_18 = 18", msg)

        # Stale sha256 with start_line returns current sha256 + nearby ±6 lines
        item_stale = PatchFile(
            path="sample.py",
            expected_sha256="0" * 16,
            edits=[Edit(old_text="line_12 = 12", new_text="line_12 = 0", start_line=12)],
        )
        with self.assertRaises(ValueError) as ctx_stale:
            plan_patches([target], [item_stale], dry_run=False)
        stale_msg = str(ctx_stale.exception)
        self.assertIn(f"Current sha256={sha}", stale_msg)
        self.assertIn("6 | line_6 = 6", stale_msg)
        self.assertIn("18 | line_18 = 18", stale_msg)

        # Multi-file batch error truncation <= 4000 chars (+ header)
        many_paths = []
        many_items = []
        for idx in range(12):
            p = self.root / f"big_{idx}.py"
            body = "".join(f"var_{idx}_{ln} = '{'x' * 70}'\n" for ln in range(1, 20))
            p.write_text(body, encoding="utf-8")
            many_paths.append(p)
            many_items.append(
                PatchFile(path=p.name, edits=[Edit(old_text=f"var_{idx}_10 = 'wrong'", new_text="ok", start_line=10)])
            )
        with self.assertRaises(ValueError) as ctx_trunc:
            plan_patches(many_paths, many_items, dry_run=False)
        self.assertIn("[errors truncated to 4000 chars]", str(ctx_trunc.exception))
        self.assertLessEqual(len(str(ctx_trunc.exception)), 4120)


class TestIncludeDiffDefaultsAndSchema(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.checkout = self.root / "repo"
        self.state = self.root / "state"
        self.checkout.mkdir()
        self.state.mkdir()
        import os
        if os.name == "nt":
            self.enterContext(patch.object(Path, "home", return_value=self.root / "_fake_home"))
            self.enterContext(patch.dict(os.environ, {
                "LOCALAPPDATA": str(self.root / "_local"),
                "APPDATA": str(self.root / "_roaming"),
            }))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_perm_mcp(self):
        import json
        from gemini_bridge.project_registry import Projects

        mcp = ProtectedMCP("diff-test")
        cfg = self.state / "projects.json"
        cfg.write_text(json.dumps({"default": "demo", "projects": {
            "demo": {"root": str(self.checkout), "tasks": {}, "instructions": []},
        }}), encoding="utf-8")
        projects = Projects(cfg, self.root, self.state)
        project_edit.add_edit_tools(mcp, projects)

        class _FakeAuth:
            issuer = "https://example.invalid"
            ticket_binding = None

            def connections(self):
                return {"c1": "Test"}

        class _FakePlugins:
            tools = {}
            metadata = []
            capabilities = {}

            def allows_download(self, *_a, **_kw):
                return False

        perms = Permissions(mcp, projects, _FakeAuth(), self.state / "control.sqlite3", _FakePlugins())
        import json

        with perms.store.tx() as db:
            db.execute(
                "INSERT OR REPLACE INTO policies(cid, project, revision, data) VALUES(?, ?, 1, ?)",
                ("c1", "demo", json.dumps({"read": "allow", "write": "allow"})),
            )
        return mcp, perms

    def test_schema_descriptions_and_patch_batch_default_diff_folding(self) -> None:
        mcp, perms = self._make_perm_mcp()
        tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
        patch_props = tools["patch_project_files"].inputSchema["properties"]
        apply_props = tools["apply_patch"].inputSchema["properties"]
        self.assertIn("description", patch_props["include_diff"])
        self.assertIn("默认 false", patch_props["include_diff"]["description"])
        self.assertIn("description", patch_props["compact_result"])
        self.assertIn("默认 true", apply_props["include_diff"]["description"])

        # Prepare a multi-line file so diffSummary is strictly smaller than unified diff
        f = self.checkout / "mod.py"
        before = "".join(f"x_{i} = {i}\n" for i in range(1, 20))
        f.write_text(before, encoding="utf-8")
        old_block = "".join(f"x_{i} = {i}\n" for i in range(5, 16))
        new_block = "".join(f"x_{i} = {i * 10}\n" for i in range(5, 16))

        # 1. dry_run=True keeps full diff by default
        dry = asyncio.run(perms.call("c1", "patch_project_files", {
            "files": [{"path": "mod.py", "edits": [{"old_text": old_block, "new_text": new_block}]}],
            "dry_run": True,
        }))
        dry_data = dry.structuredContent
        self.assertIn("diff", dry_data)
        self.assertNotIn("diffSummary", dry_data)

        # 2. dry_run=False with omitted include_diff defaults to folding diff into diffSummary
        written = asyncio.run(perms.call("c1", "patch_project_files", {
            "files": [{"path": "mod.py", "edits": [{"old_text": old_block, "new_text": new_block}]}],
        }))
        written_data = written.structuredContent
        self.assertNotIn("diff", written_data)
        self.assertIn("diffSummary", written_data)
        self.assertTrue(written_data["diffSummary"]["diffOmitted"])

        # 3. Explicit include_diff=True restores full diff
        with_diff = asyncio.run(perms.call("c1", "patch_project_files", {
            "files": [{"path": "mod.py", "edits": [{"old_text": new_block, "new_text": old_block}]}],
            "include_diff": True,
        }))
        self.assertIn("diff", with_diff.structuredContent)

        # 4. apply_patch still keeps full diff by default
        import json
        single = asyncio.run(perms.call("c1", "apply_patch", {
            "path": "mod.py",
            "edits": [{"old_text": old_block, "new_text": new_block}],
        }))
        single_data = single.structuredContent or json.loads(single.content[0].text)
        self.assertIn("diff", single_data)


class TestInspectLimitsAndScopeAlignment(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_expand_hits_limit_up_to_12(self) -> None:
        for i in range(15):
            (self.root / f"mod_{i:02d}.py").write_text(f"def fn_{i}():\n    return {i}\n", encoding="utf-8")
        res = project_inspect_impl(
            self.root,
            search_query="mod_*.py",
            expand_hits={"limit": 12, "outline": True, "max_total_chars": 32_000},
        )
        self.assertEqual(len(res["expanded_hits"]), 12)
        res_clamped = project_inspect_impl(
            self.root,
            search_query="mod_*.py",
            expand_hits={"limit": 20, "outline": True, "max_total_chars": 32_000},
        )
        self.assertEqual(len(res_clamped["expanded_hits"]), 12)

    def test_summary_and_scope_resolvers_no_premature_truncation(self) -> None:
        # _project_inspect_summary reports full +N count for >8 read_items and >6 grep_queries
        summary = _project_inspect_summary({
            "read_items": [{"path": f"f{i}.py"} for i in range(12)],
            "grep_queries": [f"tok_{i}" for i in range(10)],
        })
        self.assertIn("+10", summary)  # 12 - 2 shown
        self.assertIn("+8", summary)   # 10 - 2 shown

        # resolve_power_pack collects >8 read_items (up to 24) and agent_delegate retains >16 target_files
        mcp = FastMCP("scope-check")
        registered = {}

        class _FakeProjects:
            def __init__(self, root: Path) -> None:
                self.root = root
                self.config = {"projects": {"demo": {"path": str(root)}}}
                self.checkouts = {"demo": [root]}
                self.protected = ()

            def select(self, project=None, worktree=None, checkouts=None):
                return "demo", {}, self.root

            def path(self, root: Path, rel: str) -> Path:
                return (root / rel).resolve()

        for i in range(20):
            (self.root / f"f{i}.py").write_text(f"v = {i}\n", encoding="utf-8")

        projects = _FakeProjects(self.root)
        ctx = SimpleNamespace(
            mcp=mcp,
            projects=projects,
            register_tools=lambda actions, fn: [registered.setdefault(a, fn) for a in actions],
            metadata=[],
            capabilities={},
            cleanup=[],
        )
        me_mgr = SimpleNamespace(resolve_engine_route=lambda **_kw: ("codex", "", ""))
        hub_mcp_tools._register_scope_resolvers(ctx, None, me_mgr)
        hub_mcp_tools._register_core_tools(ctx, self.root / "state", None, None, None, None)
        hub_mcp_tools._register_scout_tools(ctx, self.root / "state")
        hub_mcp_tools._register_multi_engine_tools(ctx, None, me_mgr)

        resolver = SimpleNamespace(projects=projects)
        inspect_scope = registered["project_inspect"](
            resolver, "c1", "project_inspect", {"read_items": [{"path": f"f{i}.py"} for i in range(15)]}
        )
        self.assertEqual(len(inspect_scope.targets), 15)

        del_resolver = _make_multi_engine_scope_resolver(me_mgr)
        del_scope = del_resolver(
            resolver, "c1", "agent_delegate", {"target_files": [f"f{i}.py" for i in range(20)]}
        )
        self.assertEqual(len(del_scope.targets), 20)

        # Verify schema constraints on clamped parameters
        insp_tool = mcp._tool_manager.get_tool("project_inspect")
        self.assertIn("<=12", insp_tool.description)
        self.assertIn("1..12", insp_tool.description)
        status_props = mcp._tool_manager.get_tool("agent_job_status").parameters["properties"]
        self.assertEqual(status_props["wait_sec"]["maximum"], 40)
        self.assertEqual(status_props["tail_chars"]["minimum"], 200)
        self.assertEqual(status_props["tail_chars"]["maximum"], 16000)
        mem_props = mcp._tool_manager.get_tool("workspace_memory_update").parameters["properties"]
        self.assertEqual(mem_props["mode"]["enum"], ["replace", "append"])


class TestGeminiWebBudgetAndDeadSessionGuard(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.repo = self.root / "repo"
        self.state.mkdir()
        self.repo.mkdir()
        (self.repo / "app.py").write_text("x = 1\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_gemini_web_prefix_rules(self) -> None:
        ro_first = _build_gemini_web_prefix(
            readonly=True, target_files=["app.py"], anchors=None,
            is_followup=False, project_root=self.repo, project_name="demo",
        )
        self.assertIn("11 轮", ro_first)
        self.assertIn("R08", ro_first)
        self.assertNotIn("写入纪律", ro_first)

        wr_first = _build_gemini_web_prefix(
            readonly=False, target_files=["app.py"], anchors=None,
            is_followup=False, project_root=self.repo, project_name="demo",
        )
        self.assertIn("11 轮", wr_first)
        self.assertIn("严格不相交", wr_first)
        self.assertIn("严禁同轮并发修改同一文件", wr_first)

        followup = _build_gemini_web_prefix(
            readonly=False, target_files=["app.py"], anchors=None,
            is_followup=True, project_root=self.repo, project_name="demo",
        )
        self.assertIn("剩余往返有限", followup)
        self.assertNotIn("11 轮", followup)

    def test_detect_exhausted_and_activity_clustering(self) -> None:
        # Legitimate write turn with 0 changes and 2 calls is NOT exhausted
        ex_ok, r_ok = detect_gemini_web_tool_exhausted(
            engine="gemini_web", readonly=False, changed_files=[],
            result={"geminiWebMeta": {"toolRounds": 2, "toolCalls": 2}},
        )
        self.assertFalse(ex_ok)
        self.assertEqual(r_ok, 2)

        # Write turn with 0 changes and 8 calls IS exhausted
        ex_wr, _ = detect_gemini_web_tool_exhausted(
            engine="gemini_web", readonly=False, changed_files=[],
            result={"geminiWebMeta": {"toolRounds": 5, "toolCalls": 8}},
        )
        self.assertTrue(ex_wr)

        # Readonly turn with 10 rounds IS exhausted
        ex_ro, r_ro = detect_gemini_web_tool_exhausted(
            engine="gemini_web", readonly=True, changed_files=[],
            result={"geminiWebMeta": {"toolRounds": 10, "toolCalls": 15}},
        )
        self.assertTrue(ex_ro)
        self.assertEqual(r_ro, 10)

        # Activity table clustering: 10 rounds separated by 5s, with 2 concurrent calls in round 1
        Store(self.state / "control.sqlite3")
        base_ts = 1_700_000_000.0
        conn = sqlite3.connect(str(self.state / "control.sqlite3"))
        try:
            conn.execute(
                "INSERT INTO activity(cid, project, action, status, created, started) VALUES (?,?,?,?,?,?)",
                ("c1", "demo", "project_inspect", "succeeded", base_ts + 0.5, base_ts + 0.2),
            )
            conn.execute(
                "INSERT INTO activity(cid, project, action, status, created, started) VALUES (?,?,?,?,?,?)",
                ("c1", "demo", "project_inspect", "succeeded", base_ts + 0.8, base_ts + 0.5),
            )
            for idx in range(1, 10):
                t = base_ts + idx * 5.0
                conn.execute(
                    "INSERT INTO activity(cid, project, action, status, created, started) VALUES (?,?,?,?,?,?)",
                    ("c1", "demo", "project_inspect", "succeeded", t + 0.2, t),
                )
            conn.commit()
        finally:
            conn.close()

        ex_db, r_db = detect_gemini_web_tool_exhausted(
            engine="gemini_web", readonly=True, changed_files=[], result={},
            state_dir=self.state, created_ts=base_ts, finished_ts=base_ts + 60.0, connection_id="c1",
        )
        self.assertTrue(ex_db)
        self.assertEqual(r_db, 10)

    def test_dead_session_forces_fresh_with_handoff_end_to_end(self) -> None:
        prev = {
            "engine": "gemini_web",
            "webToolExhausted": True,
            "lastToolRounds": 11,
            "lastDigest": "Inspected app.py but ran out of rounds.",
            "declaredFiles": ["app.py"],
        }
        for pol in ("auto", "resume"):
            dec = decide_session_route(
                policy=pol, engine="gemini_web", prev_sess=prev, conv_id="tab_dead",
            )
            self.assertEqual(dec.action, "fresh_with_handoff")
            self.assertEqual(dec.effective_conv_id, "")
            self.assertEqual(dec.rotated_from, "tab_dead")
            self.assertIn("gemini_web_tool_exhausted", dec.reasons)
            self.assertIn("Skip broad exploration", dec.handoff_block)

        # End-to-end manager test: Turn 1 exhausts 11 rounds -> chatUrl cleared, Turn 2 auto-rotates
        mgr = MultiEngineManager(self.state)
        calls: list[dict] = []

        async def fake_web_turn(**kwargs):
            calls.append(dict(kwargs))
            if len(calls) == 1:
                return {
                    "status": "completed",
                    "threadId": "gw_tab_1",
                    "chatUrl": "https://gemini.google.com/app/dead12345678",
                    "assistantText": "Reached tool limit before editing.",
                    "geminiWebMeta": {"toolRounds": 11, "toolCalls": 11},
                }
            return {
                "status": "completed",
                "threadId": "gw_tab_2",
                "chatUrl": "https://gemini.google.com/app/fresh98765432",
                "assistantText": "Applied edits cleanly.",
                "geminiWebMeta": {"toolRounds": 3, "toolCalls": 5},
            }

        with patch.object(job_runner, "run_gemini_web_consult", side_effect=fake_web_turn), patch.object(
            mgr, "_capture_post_run_quota", AsyncMock(return_value=None)
        ):
            r1 = asyncio.run(mgr.start_job(
                project_id="demo", project_root=self.repo, prompt="edit app.py",
                engine="gemini_web", readonly=False, target_files=["app.py"],
                explicit_override=True, wait_sec=10,
            ))
            self.assertEqual(r1["status"], "completed")
            sess1 = mgr._get_session_entry("gw_tab_1")
            self.assertTrue(sess1["webToolExhausted"])
            self.assertEqual(sess1["lastToolRounds"], 11)
            self.assertEqual(sess1["chatUrl"], "")

            r2 = asyncio.run(mgr.start_job(
                project_id="demo", project_root=self.repo, prompt="finish editing app.py",
                engine="gemini_web", readonly=False, conversation_id="gw_tab_1",
                target_files=["app.py"], session_policy="resume",
                explicit_override=True, wait_sec=10,
            ))
            self.assertEqual(r2["status"], "completed")
            self.assertEqual(calls[1]["conversation_id"], "")
            self.assertTrue(calls[1]["force_new_chat"])
            self.assertEqual(calls[1]["target_url"], "")
            self.assertIn("Skip broad exploration", calls[1]["prompt"])


if __name__ == "__main__":
    unittest.main()
