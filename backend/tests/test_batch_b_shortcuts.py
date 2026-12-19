"""Regression tests for Batch B MCP shortcuts (agent_consult batch engines & project_inspect expand_hits)."""
from __future__ import annotations

import ast
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gemini_bridge.gembridge_ext import hub_bridge  # noqa: E402
from gemini_bridge.gembridge_ext.model_result import project_result  # noqa: E402
from gemini_bridge.gembridge_ext.multi_engine import MultiEngineManager  # noqa: E402
from gemini_bridge.gembridge_ext.power_pack import project_inspect_impl  # noqa: E402
from gemini_bridge.gembridge_ext.workspace_index import get_shared_workspace_index  # noqa: E402


def _make_fake_ctx(proj_dir: Path, project_id: str = "demo"):
    registered: dict[str, Any] = {}
    resolvers: dict[str, Any] = {}

    class _FakeMCP:
        def tool(self, *args, **kwargs):
            def _dec(fn):
                registered[fn.__name__] = fn
                return fn

            return _dec

    class _FakeProjects:
        config = {"projects": {project_id: {"root": str(proj_dir)}}}

        def select(self, project=None, worktree=None):
            return (project or project_id, None, proj_dir)

        def path(self, root, rel):
            return (Path(root) / rel).resolve()

    class _FakeCtx:
        mcp = _FakeMCP()
        projects = _FakeProjects()
        metadata: list[dict[str, Any]] = []
        capabilities: dict[str, Any] = {}
        shutdown: list[Any] = []

        def register_tools(self, actions, resolver_fn):
            for act in actions:
                resolvers[act] = resolver_fn

    return _FakeCtx(), registered, resolvers


class TestAgentConsultBatchEngines(unittest.TestCase):
    def test_batch_engines_concurrent_start_and_shared_wait(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            proj_dir = Path(tmp) / "proj"
            state_dir.mkdir()
            proj_dir.mkdir()

            ctx, registered, _ = _make_fake_ctx(proj_dir, project_id="proj_1")
            hub_bridge.register_extensions(ctx, state_dir)

            started_calls: list[dict[str, Any]] = []

            async def _fake_start_job(self_mgr, **kwargs):
                started_calls.append(kwargs)
                eng = kwargs["engine"]
                return {
                    "jobId": f"j_{eng}",
                    "status": "running",
                    "engine": eng,
                    "badge": f"{eng} · test",
                }

            async def _fake_wait_for_jobs(job_ids, **kwargs):
                return [
                    {
                        "jobId": jid,
                        "status": "completed",
                        "engine": jid.removeprefix("j_"),
                        "badge": f"{jid} · done",
                        "digest": f"result for {jid}",
                        "promptPreview": "hidden_from_model",
                    }
                    for jid in job_ids
                ]

            with (
                patch.object(MultiEngineManager, "start_job", new=_fake_start_job),
                patch.object(
                    MultiEngineManager,
                    "wait_for_jobs",
                    new=AsyncMock(side_effect=_fake_wait_for_jobs),
                ) as mock_wait,
            ):
                res = asyncio.run(
                    registered["agent_consult"](
                        prompt="review architecture",
                        engines=["codex", "AGY", "codex"],
                        wait_sec=12,
                        wait_mode="any",
                    )
                )

            self.assertTrue(res["ok"])
            self.assertTrue(res["allDone"])
            self.assertIn("pilotGuard", res)
            self.assertEqual([c["engine"] for c in started_calls], ["codex", "agy"])
            for call in started_calls:
                self.assertEqual(call["wait_sec"], 0)
                self.assertTrue(call["readonly"])

            mock_wait.assert_awaited_once()
            wait_args, wait_kwargs = mock_wait.call_args
            self.assertEqual(wait_args[0], ["j_codex", "j_agy"])
            self.assertEqual(wait_kwargs["wait_sec"], 12)
            self.assertEqual(wait_kwargs["wait_mode"], "any")
            self.assertEqual(wait_kwargs["project_id"], "proj_1")

            self.assertEqual([j["engine"] for j in res["jobs"]], ["codex", "agy"])
            self.assertEqual([j["status"] for j in res["jobs"]], ["completed", "completed"])
            self.assertNotIn("waitError", res)
            for j in res["jobs"]:
                self.assertNotIn("promptPreview", j)

            # Verify compatibility with model_result.project_result
            projected = project_result("agent_consult", res)
            self.assertTrue(projected["ok"])
            self.assertEqual(len(projected["jobs"]), 2)

    def test_batch_wait_failure_preserves_started_jobs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx, registered, _ = _make_fake_ctx(root)
            state_dir = root / "state"
            state_dir.mkdir()
            hub_bridge.register_extensions(ctx, state_dir)

            async def start_job(self_mgr, **kwargs):
                engine = kwargs["engine"]
                status = "completed" if engine == "codex" else "running"
                return {"jobId": f"j_{engine}", "engine": engine, "status": status}

            with (
                patch.object(MultiEngineManager, "start_job", new=start_job),
                patch.object(MultiEngineManager, "wait_for_jobs", side_effect=RuntimeError("wait failed")),
            ):
                res = asyncio.run(
                    registered["agent_consult"](prompt="review", engines=["codex", "agy"], wait_sec=5)
                )

            self.assertTrue(res["ok"])
            self.assertFalse(res["allDone"])
            self.assertEqual(res["waitError"], "wait failed")
            self.assertEqual(
                [(job["jobId"], job["status"]) for job in res["jobs"]],
                [("j_codex", "completed"), ("j_agy", "running")],
            )

    def test_batch_all_done_requires_terminal_statuses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx, registered, _ = _make_fake_ctx(root)
            state_dir = root / "state"
            state_dir.mkdir()
            hub_bridge.register_extensions(ctx, state_dir)

            terminal = ("completed", "failed", "cancelled", "interrupted")
            for status in (*terminal, "queued", "pending", "starting", "done"):
                jobs = [
                    {"jobId": "j_codex", "engine": "codex", "status": "completed"},
                    {"jobId": "j_agy", "engine": "agy", "status": status},
                ]
                with (
                    self.subTest(status=status),
                    patch.object(MultiEngineManager, "start_job", new=AsyncMock(side_effect=jobs)),
                ):
                    res = asyncio.run(
                        registered["agent_consult"](prompt="review", engines=["codex", "agy"], wait_sec=0)
                    )
                    self.assertEqual(res["allDone"], status in terminal)

    def test_batch_engines_wait_sec_zero_returns_initial_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            proj_dir = Path(tmp) / "proj"
            state_dir.mkdir()
            proj_dir.mkdir()

            ctx, registered, _ = _make_fake_ctx(proj_dir)
            hub_bridge.register_extensions(ctx, state_dir)

            async def _fake_start_job(self_mgr, **kwargs):
                eng = kwargs["engine"]
                return {"jobId": f"j_{eng}", "status": "running", "engine": eng}

            with (
                patch.object(MultiEngineManager, "start_job", new=_fake_start_job),
                patch.object(MultiEngineManager, "wait_for_jobs", new_callable=AsyncMock) as mock_wait,
            ):
                res = asyncio.run(
                    registered["agent_consult"](
                        prompt="quick check",
                        engines=["codex", "agy"],
                        wait_sec=0,
                    )
                )

            self.assertTrue(res["ok"])
            self.assertFalse(res["allDone"])
            mock_wait.assert_not_awaited()
            self.assertEqual([j["jobId"] for j in res["jobs"]], ["j_codex", "j_agy"])

    def test_batch_engines_partial_failure_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            proj_dir = Path(tmp) / "proj"
            state_dir.mkdir()
            proj_dir.mkdir()

            ctx, registered, _ = _make_fake_ctx(proj_dir)
            hub_bridge.register_extensions(ctx, state_dir)

            async def _fake_start_job(self_mgr, **kwargs):
                eng = kwargs["engine"]
                if eng == "codex":
                    raise RuntimeError("codex offline")
                return {"jobId": f"j_{eng}", "status": "running", "engine": eng}

            async def _fake_wait_for_jobs(job_ids, **kwargs):
                return [{"jobId": jid, "status": "completed", "engine": "agy"} for jid in job_ids]

            with (
                patch.object(MultiEngineManager, "start_job", new=_fake_start_job),
                patch.object(
                    MultiEngineManager,
                    "wait_for_jobs",
                    new=AsyncMock(side_effect=_fake_wait_for_jobs),
                ) as mock_wait,
            ):
                res = asyncio.run(
                    registered["agent_consult"](
                        prompt="compare approaches",
                        engines=["codex", "agy"],
                        wait_sec=10,
                    )
                )

            self.assertTrue(res["ok"])
            self.assertTrue(res["allDone"])
            self.assertEqual(len(res["jobs"]), 2)
            self.assertEqual(res["jobs"][0]["engine"], "codex")
            self.assertEqual(res["jobs"][0]["status"], "failed")
            self.assertIn("codex offline", res["jobs"][0]["error"])
            self.assertEqual(res["jobs"][1]["engine"], "agy")
            self.assertEqual(res["jobs"][1]["status"], "completed")
            self.assertEqual(mock_wait.call_args.args[0], ["j_agy"])

    def test_batch_engines_rejects_auto_and_invalid_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            proj_dir = Path(tmp) / "proj"
            state_dir.mkdir()
            proj_dir.mkdir()

            ctx, registered, _ = _make_fake_ctx(proj_dir)
            hub_bridge.register_extensions(ctx, state_dir)

            res_auto = asyncio.run(
                registered["agent_consult"](prompt="hello", engines=["codex", "auto"])
            )
            self.assertIs(res_auto.get("ok"), False)
            self.assertIn("auto", res_auto.get("error", "").lower())

            res_bad_type = asyncio.run(
                registered["agent_consult"](prompt="hello", engines=["codex", 123])
            )
            self.assertIs(res_bad_type.get("ok"), False)

            res_blank = asyncio.run(
                registered["agent_consult"](prompt="hello", engines=["  ", ""])
            )
            self.assertIs(res_blank.get("ok"), False)

    def test_single_engine_backward_compatibility(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            proj_dir = Path(tmp) / "proj"
            state_dir.mkdir()
            proj_dir.mkdir()

            ctx, registered, _ = _make_fake_ctx(proj_dir)
            hub_bridge.register_extensions(ctx, state_dir)

            with (
                patch.object(
                    MultiEngineManager,
                    "start_job",
                    new_callable=AsyncMock,
                    return_value={"jobId": "j_single", "status": "done", "engine": "codex"},
                ) as mock_start,
                patch.object(MultiEngineManager, "wait_for_jobs", new_callable=AsyncMock) as mock_wait,
            ):
                res_none = asyncio.run(
                    registered["agent_consult"](prompt="ping", engine="codex", wait_sec=7)
                )
                res_empty = asyncio.run(
                    registered["agent_consult"](prompt="ping", engine="codex", engines=[], wait_sec=7)
                )

            self.assertEqual(res_none["jobId"], "j_single")
            self.assertEqual(res_empty["jobId"], "j_single")
            self.assertNotIn("jobs", res_none)
            self.assertNotIn("jobs", res_empty)
            self.assertEqual(mock_start.await_count, 2)
            for call in mock_start.call_args_list:
                self.assertEqual(call.kwargs["wait_sec"], 7)
            mock_wait.assert_not_awaited()

    def test_resolve_multi_engine_badge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            proj_dir = Path(tmp) / "proj"
            state_dir.mkdir()
            proj_dir.mkdir()

            ctx, _, resolvers = _make_fake_ctx(proj_dir)
            hub_bridge.register_extensions(ctx, state_dir)

            resolver_fn = resolvers["agent_consult"]

            class _FakeResolver:
                projects = ctx.projects

            scope_multi = resolver_fn(
                _FakeResolver(),
                "cid-1",
                "agent_consult",
                {"engines": ["codex", "agy", "gemini_web", "CODEX"]},
            )
            self.assertIn("[Codex + AGY + Gemini Web]", scope_multi.summary())

            scope_single = resolver_fn(
                _FakeResolver(),
                "cid-1",
                "agent_consult",
                {"engine": "codex", "effort": "high"},
            )
            self.assertIn("[Codex · high]", scope_single.summary())


class TestProjectInspectExpandHits(unittest.TestCase):
    def test_search_query_with_expand_hits_outline_and_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "worker_mod.py"
            src.write_text(
                "class Alpha:\n"
                "    def run(self, x: int) -> int:\n"
                "        return x + 1\n"
                "\n"
                "def helper(name: str) -> str:\n"
                "    return f'hi {name}'\n",
                encoding="utf-8",
            )

            res = project_inspect_impl(
                root,
                search_query="worker_mod",
                expand_hits={
                    "limit": 2,
                    "outline": True,
                    "symbols": ["Alpha.run", "helper"],
                },
            )

            self.assertTrue(res["ok"])
            self.assertEqual(res["search_hits"], ["worker_mod.py"])
            self.assertIn("expanded_hits", res)
            self.assertEqual(len(res["expanded_hits"]), 1)

            hit = res["expanded_hits"][0]
            self.assertEqual(hit["path"], "worker_mod.py")
            self.assertTrue(hit["sha256"])
            self.assertTrue(hit.get("outline"))
            syms = hit.get("symbols") or []
            self.assertEqual([s["symbol"] for s in syms], ["Alpha.run", "helper"])
            self.assertIn("return x + 1", syms[0]["content"])
            self.assertIn("return f'hi {name}'", syms[1]["content"])

    def test_grep_queries_with_expand_hits_fallback_and_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lines_a = [f"val_{i} = '{'x' * 60}'" for i in range(1, 80)]
            lines_a[39] = "TARGET_TOKEN = 'found_here'"
            (root / "alpha.py").write_text("\n".join(lines_a) + "\n", encoding="utf-8")

            lines_b = [f"other_{i} = '{'y' * 60}'" for i in range(1, 80)]
            lines_b[19] = "TARGET_TOKEN = 'second_file'"
            (root / "beta.py").write_text("\n".join(lines_b) + "\n", encoding="utf-8")

            res = project_inspect_impl(
                root,
                grep_queries=["TARGET_TOKEN"],
                expand_hits={
                    "limit": 2,
                    "outline": False,
                    "fallback_lines": 20,
                    "max_total_chars": 1000,
                },
            )

            self.assertTrue(res["ok"])
            expanded = res.get("expanded_hits") or []
            self.assertEqual(len(expanded), 2)

            first = expanded[0]
            self.assertIn("snippet", first)
            self.assertIn("TARGET_TOKEN", first["snippet"]["content"])
            self.assertGreaterEqual(first["snippet"]["anchor_line"], 1)

            total_snippet_chars = sum(
                len((item.get("snippet") or {}).get("content") or "")
                for item in expanded
            )
            self.assertLessEqual(total_snippet_chars, 1000)
            self.assertTrue(any(item.get("truncated") for item in expanded))

    def test_expand_hits_reuses_single_ast_parse(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "calc.py").write_text(
                "def compute(a: int, b: int) -> int:\n"
                "    return a * b\n"
                "\n"
                "def other() -> int:\n"
                "    return 42\n",
                encoding="utf-8",
            )
            get_shared_workspace_index().clear()
            real_parse = ast.parse
            parse_calls = 0

            def _counting_parse(*args, **kwargs):
                nonlocal parse_calls
                parse_calls += 1
                return real_parse(*args, **kwargs)

            with patch("ast.parse", side_effect=_counting_parse):
                res = project_inspect_impl(
                    root,
                    search_query="calc.py",
                    expand_hits={"outline": True, "symbols": ["compute", "other"]},
                )

            self.assertEqual(parse_calls, 1)
            self.assertEqual(len(res["expanded_hits"][0]["symbols"]), 2)

    def test_without_expand_hits_omits_expanded_hits_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "plain.py").write_text("x = 1\n", encoding="utf-8")

            res = project_inspect_impl(root, search_query="plain.py")
            self.assertTrue(res["ok"])
            self.assertNotIn("expanded_hits", res)

    def test_hub_tool_project_inspect_passes_expand_hits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            proj_dir = Path(tmp) / "proj"
            state_dir.mkdir()
            proj_dir.mkdir()
            (proj_dir / "sample.py").write_text("def greet():\n    return 'ok'\n", encoding="utf-8")

            ctx, registered, _ = _make_fake_ctx(proj_dir)
            hub_bridge.register_extensions(ctx, state_dir)

            res = asyncio.run(
                registered["project_inspect"](
                    search_query="sample.py",
                    expand_hits={"outline": True, "symbols": ["greet"]},
                )
            )
            self.assertTrue(res["ok"])
            self.assertEqual(len(res.get("expanded_hits") or []), 1)
            self.assertEqual(res["expanded_hits"][0]["symbols"][0]["symbol"], "greet")

    def test_expand_hits_non_finite_numeric_params_do_not_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sample.py").write_text("def ok_fn():\n    return 1\n", encoding="utf-8")
            for bad_val in (float("inf"), float("-inf"), float("nan"), True, None, "bad"):
                with self.subTest(bad_val=bad_val):
                    res = project_inspect_impl(
                        root,
                        search_query="sample.py",
                        expand_hits={
                            "limit": bad_val,
                            "fallback_lines": bad_val,
                            "max_total_chars": bad_val,
                            "outline": "false",
                        },
                    )
                    self.assertTrue(res["ok"])
                    self.assertEqual(len(res["expanded_hits"]), 1)

    def test_expand_hits_isolates_ast_recursion_error_per_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a_deep.py").write_text("val = 1 + 2\n", encoding="utf-8")
            (root / "b_good.py").write_text("def healthy():\n    return 42\n", encoding="utf-8")
            orig_parse = ast.parse

            def flaky_parse(source, *args, **kwargs):
                if "val = 1 + 2" in source:
                    raise RecursionError("simulated deep expression")
                return orig_parse(source, *args, **kwargs)

            with patch.object(ast, "parse", side_effect=flaky_parse):
                res = project_inspect_impl(
                    root,
                    search_query="*.py",
                    expand_hits={"limit": 3, "outline": True, "symbols": ["healthy"], "fallback_lines": 5},
                )
            self.assertTrue(res["ok"])
            by_path = {item["path"]: item for item in res["expanded_hits"]}
            self.assertIn("a_deep.py", by_path)
            self.assertIn("snippet", by_path["a_deep.py"])
            self.assertIn("b_good.py", by_path)
            self.assertEqual(by_path["b_good.py"]["symbols"][0]["symbol"], "healthy")

    def test_expand_hits_grep_fallback_preserves_anchor_line_under_long_preceding_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lines = [f"prefix_{i} = '{'x' * 200}'" for i in range(1, 40)]
            lines.append("TARGET_TOKEN = 'found_here'")
            lines.extend([f"suffix_{i} = 'ok'" for i in range(41, 55)])
            (root / "long_lines.py").write_text("\n".join(lines) + "\n", encoding="utf-8")

            res = project_inspect_impl(
                root,
                grep_queries=["TARGET_TOKEN"],
                expand_hits={"outline": False, "fallback_lines": 20, "max_total_chars": 1000},
            )
            self.assertTrue(res["ok"])
            snip = res["expanded_hits"][0]["snippet"]
            self.assertEqual(snip["anchor_line"], 40)
            self.assertLessEqual(snip["start_line"], 40)
            self.assertGreaterEqual(snip["end_line"], 40)
            self.assertIn("TARGET_TOKEN", snip["content"])
            self.assertLessEqual(len(snip["content"]), 1000)
            self.assertTrue(snip.get("truncated"))


if __name__ == "__main__":
    unittest.main()
