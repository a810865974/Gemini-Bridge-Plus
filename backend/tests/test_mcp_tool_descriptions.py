import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mcp.types import Tool

from gemini_bridge.gembridge_ext import ai_reviewer, project_scout
from gemini_bridge.gembridge_ext.builtin_plugins import set_builtin_plugin_enabled
from gemini_bridge.gembridge_ext.tool_descriptions import render_tool_descriptions
from gemini_bridge.permission_engine import ProtectedMCP


class ToolDescriptionsTests(unittest.IsolatedAsyncioTestCase):
    def test_render_isolated_across_calls_and_directories(self):
        scout = Tool(name="project_scout", description="侦察。", inputSchema={})
        other = Tool(name="other", inputSchema={})
        tools = [scout, other]
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)

            def ready(directory):
                read = "off" if directory == state else "smart"
                return True, {"scoutReadMode": read, "scoutAuditMode": "smart"}, ""

            with patch.object(ai_reviewer, "is_flash_model_ready", ready):
                with patch.object(project_scout, "MAX_SCOUT_CONCURRENCY", 0):
                    plain = render_tool_descriptions(tools, state / "other")
                    self.assertEqual(plain[0].description, "侦察。")
                    self.assertIsNot(plain[1], other)
                    self.assertIsNone(plain[1].description)
                with patch.object(project_scout, "MAX_SCOUT_CONCURRENCY", 7):
                    first = render_tool_descriptions(tools, state)[0]
                    second = render_tool_descriptions(tools, state)[0]
                    self.assertIsNot(first, scout)
                    self.assertIsNot(first, second)
                    self.assertEqual(first.description, second.description)
                    for token in ("7", "截断", "dropped_questions", "当前仅用于写后复核"):
                        self.assertEqual(first.description.count(token), 1)
                    self.assertNotIn("写后复核", render_tool_descriptions(tools, state / "other")[0].description)
        self.assertEqual(scout.description, "侦察。")
        self.assertEqual(plain[0].description, scout.description)

    async def test_live_visibility_and_registered_doc(self):
        mcp = ProtectedMCP("visibility")

        @mcp.tool()
        def project_scout() -> str:
            """侦察。"""
            return ""

        ready = True, {"scoutReadMode": "off", "scoutAuditMode": "smart"}, ""
        with tempfile.TemporaryDirectory() as tmp, patch.object(ai_reviewer, "is_flash_model_ready", return_value=ready):
            state = Path(tmp)
            mcp.permissions = SimpleNamespace(store=SimpleNamespace(directory=state))
            for enabled in (True, False, True):
                set_builtin_plugin_enabled(state, "builtin_project_inspect", enabled)
                tools = {tool.name: tool for tool in await mcp.list_tools()}
                self.assertEqual("project_scout" in tools, enabled)
                if enabled:
                    self.assertEqual(tools["project_scout"].description.count("当前仅用于写后复核"), 1)
        self.assertEqual(project_scout.__doc__, "侦察。")
        self.assertEqual(mcp._tool_manager.get_tool("project_scout").description, "侦察。")
