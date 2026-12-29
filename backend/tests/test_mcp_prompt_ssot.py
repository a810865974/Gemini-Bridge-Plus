import ast
import inspect
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mcp.server.fastmcp import FastMCP

from gemini_bridge import command_runtime, files, power_tools, project_edit, project_tree
from gemini_bridge.gembridge_ext import hub_mcp_tools, project_scout


CORE = """
create_download_urls read_file read_image write_file read_lines read_project_files
apply_patch patch_project_files write_project_files search_files run_checks run_command
command_status project_memory workspace_memory_read workspace_memory_update chat_log_search
parse_doc inspect_visual browser_list_tabs browser_read_tab checkpoints_restore project_scout
shutdown_pc suspend_pc
""".split()
# Batch 2 budget for the core catalog, excluding platform-specific shell instructions.
MAX_DESCRIPTION_CHARS = 2000
FORBIDDEN = ("Primary", "explicit_override=True", "up to 10",
             "requires local approval", "prompts local Diff approval")


def registered_tools(root):
    mcp = FastMCP("prompt-ssot")
    ctx = SimpleNamespace(mcp=mcp, register_tools=lambda *_: None, shutdown=[])
    state = root / "state"
    files.add_file_tools(mcp, root, state, upload_issuer="https://example.invalid",
                         create_download_ticket=lambda *_: None)
    project_edit.add_edit_tools(mcp, None)
    project_tree.add_search(mcp, None)
    command_runtime.register_commands(ctx)
    hub_mcp_tools._register_core_tools(ctx, state, None, None, None, None)
    hub_mcp_tools._register_project_memory(ctx, state)
    hub_mcp_tools._register_chat_log_tools(ctx, state)
    hub_mcp_tools._register_scout_tools(ctx, state)
    with patch.object(power_tools.atexit, "register"):
        power_tools.add_power_tools(mcp, queue=SimpleNamespace(grace=17, close=lambda: None))
    return {name: mcp._tool_manager.get_tool(name) for name in CORE}


class PromptSSOTTests(unittest.TestCase):
    def test_static_tool_descriptions(self):
        for module in (files, project_edit, project_tree, command_runtime, hub_mcp_tools, power_tools):
            tree = ast.parse(inspect.getsource(module))
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if not any(isinstance(d, ast.Call) and getattr(d.func, "attr", "") == "tool"
                           for d in node.decorator_list):
                    continue
                for token in FORBIDDEN:
                    self.assertNotIn(token, ast.get_docstring(node) or "", node.name)

    def test_registered_descriptions_and_schema_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            tools = registered_tools(Path(tmp))
        total = 0
        for name, tool in tools.items():
            self.assertIsNotNone(tool, name)
            description = tool.description
            self.assertTrue(description, name)
            for token in FORBIDDEN:
                self.assertNotIn(token, description, name)
            if name == "run_command":
                description = description.removesuffix(command_runtime._windows_shell_hint()[0])
            if name in ("shutdown_pc", "suspend_pc"):
                self.assertIn("17 秒", description)
            total += len(description)
            properties = tool.parameters["properties"]
            for key, parameter in inspect.signature(tool.fn).parameters.items():
                with self.subTest(tool=name, parameter=key):
                    field = properties[key]
                    if parameter.default is inspect.Parameter.empty:
                        self.assertNotIn("default", field)
                    else:
                        self.assertIn("default", field)
                        self.assertEqual(field["default"], parameter.default)
        self.assertLessEqual(total, MAX_DESCRIPTION_CHARS)

    def test_scout_wait_hint_uses_live_default(self):
        job = dict(done=threading.Event(), lanes=[], start=time.monotonic(), dropped_questions=0)
        with patch.object(project_scout, "DEFAULT_WAIT_SEC", 13):
            result = project_scout._wait(job, "pending", 0)
            self.assertIn(f"wait_sec={project_scout.DEFAULT_WAIT_SEC}", result["hint"])

    def test_scout_reports_applied_limit(self):
        ready = True, {"scoutReadMode": "smart", "scoutAuditMode": "smart"}, ""
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(project_scout.ai_reviewer, "is_flash_model_ready", return_value=ready),
            patch.object(project_scout, "run_tool_loop", return_value={"answer": "ok"}),
            patch.object(project_scout, "build_scout_tool_executor"),
            patch.object(project_scout.redactor, "redact_text", return_value="question"),
        ):
            result = project_scout.project_scout_impl(
                Path(tmp), Path(tmp), "demo", questions=["a", "b", "c"], max_concurrency=1,
                http_client=object(),
            )
        self.assertEqual(result["max_concurrency"], 1)
        self.assertEqual(result["dropped_questions"], 2)
        self.assertTrue(result["ok"])
