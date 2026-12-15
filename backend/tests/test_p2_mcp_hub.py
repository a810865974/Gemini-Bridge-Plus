"""P2 tests for MCP server process cleanup with Windows job objects."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch

from gemini_bridge.gembridge_ext import win_job


class TestWinJobObject(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_close_kills_assigned_process(self) -> None:
        job = win_job.create_server_job_object()
        self.assertIsNotNone(job)
        proc = None
        try:
            proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
            self.assertTrue(job.assign_pid(proc.pid))
            self.assertIsNone(proc.poll())
            job.close()
            self.assertIsNotNone(proc.wait(timeout=5))
            job.close()
        finally:
            job.close()
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

    def test_invalid_pids_and_closed_job(self) -> None:
        kernel32 = MagicMock()
        job = win_job.WinJobObject(42, kernel32)
        self.addCleanup(job.close)
        for pid in (0, -1, True, False, 0x100000001):
            with self.subTest(pid=pid):
                self.assertFalse(job.assign_pid(pid))
        job.close()
        job.close()
        self.assertFalse(job.assign_pid(os.getpid()))
        self.assertFalse(job.terminate())
        kernel32.OpenProcess.assert_not_called()
        kernel32.TerminateJobObject.assert_not_called()
        kernel32.CloseHandle.assert_called_once_with(42)

    def test_assignment_error_closes_process_handle(self) -> None:
        kernel32 = MagicMock()
        kernel32.OpenProcess.return_value = 43
        kernel32.AssignProcessToJobObject.side_effect = OSError("assignment failed")
        job = win_job.WinJobObject(42, kernel32)
        self.addCleanup(job.close)
        self.assertFalse(job.assign_pid(123))
        kernel32.OpenProcess.assert_called_once_with(0x0101, False, 123)
        kernel32.AssignProcessToJobObject.assert_called_once_with(42, 43)
        kernel32.CloseHandle.assert_called_once_with(43)

    def test_failed_setup_closes_job_handle(self) -> None:
        kernel32 = MagicMock()
        kernel32.CreateJobObjectW.return_value = 42
        kernel32.SetInformationJobObject.return_value = 0
        with (
            patch.object(os, "name", "nt"),
            patch.object(win_job, "_load_kernel32", return_value=kernel32),
        ):
            self.assertIsNone(win_job.create_server_job_object())
        kernel32.CloseHandle.assert_called_once_with(42)

    def test_non_windows_returns_none(self) -> None:
        with patch.object(os, "name", "posix"), patch.object(win_job, "_load_kernel32") as load:
            self.assertIsNone(win_job.create_server_job_object())
        load.assert_not_called()

    def test_extended_limit_information_size(self) -> None:
        expected = 144 if ctypes.sizeof(ctypes.c_void_p) == 8 else 112
        self.assertEqual(ctypes.sizeof(win_job.JOBOBJECT_EXTENDED_LIMIT_INFORMATION), expected)


class TestMcpHubSearchAutoInlineAndJobLifecycle(unittest.IsolatedAsyncioTestCase):
    def _make_hub_with_tools(self, tools: list[dict]) -> object:
        import tempfile
        from pathlib import Path
        from gemini_bridge.gembridge_ext.mcp_hub import McpHub

        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        hub = McpHub(home_dir=Path(td.name))
        hub._servers = {
            "demo": {
                "enabled": True,
                "mode": "catalog",
                "command": "python",
                "args": [],
                "cached_tools": tools,
            }
        }
        return hub

    def test_search_tools_auto_inline_bounded_schema(self) -> None:
        small_tools = [
            {
                "name": f"tool_{i}",
                "description": f"desc {i}",
                "inputSchema": {"type": "object", "properties": {"x": {"type": "string"}}, "required": ["x"]},
            }
            for i in range(4)
        ]
        hub = self._make_hub_with_tools(small_tools)

        # <= 3 matches & small schema -> auto-inlined when include_schema is None
        res_small = hub.search_tools(query="tool_1", include_schema=None)
        self.assertTrue(res_small["include_schema"])
        self.assertTrue(res_small.get("schema_auto_inlined"))
        self.assertIn("inputSchema", res_small["tools"][0])

        # > 3 matches -> NOT auto-inlined
        res_many = hub.search_tools(query="tool_", include_schema=None)
        self.assertEqual(res_many["returned"], 4)
        self.assertFalse(res_many["include_schema"])
        self.assertNotIn("schema_auto_inlined", res_many)
        self.assertNotIn("inputSchema", res_many["tools"][0])

        # Explicit include_schema=False overrides auto-inline even for 1 small match
        res_false = hub.search_tools(query="tool_1", include_schema=False)
        self.assertFalse(res_false["include_schema"])
        self.assertNotIn("inputSchema", res_false["tools"][0])

        # Explicit include_schema=True forces schema even for 4 matches
        res_true = hub.search_tools(query="tool_", include_schema=True)
        self.assertTrue(res_true["include_schema"])
        self.assertNotIn("schema_auto_inlined", res_true)
        self.assertIn("inputSchema", res_true["tools"][0])

        # Huge schema (> 4000 chars) on 1 tool -> NOT auto-inlined
        big_hub = self._make_hub_with_tools([
            {
                "name": "huge_tool",
                "description": "huge",
                "inputSchema": {"type": "object", "properties": {"blob": {"type": "string", "description": "a" * 4500}}},
            }
        ])
        res_huge = big_hub.search_tools(query="huge_tool", include_schema=None)
        self.assertFalse(res_huge["include_schema"])
        self.assertNotIn("schema_auto_inlined", res_huge)
        self.assertNotIn("inputSchema", res_huge["tools"][0])

    async def test_terminate_process_terminates_and_closes_job_object(self) -> None:
        import asyncio
        from unittest.mock import AsyncMock
        from gemini_bridge.gembridge_ext.mcp_hub import _ServerRuntime

        hub = self._make_hub_with_tools([])
        hub.grace_shutdown_sec = 0.05
        rt = _ServerRuntime(name="demo")
        fake_job = MagicMock()
        fake_job.terminate.return_value = True
        fake_proc = MagicMock()
        fake_proc.returncode = None
        fake_proc.stdin = None
        fake_proc.wait = AsyncMock(side_effect=[asyncio.TimeoutError(), 0])
        fake_proc.kill = MagicMock()
        rt.process = fake_proc
        rt.pid = 99999
        rt.job_object = fake_job

        with patch.object(hub, "_kill_tree_fn") as mock_kill_tree:
            await hub._terminate_process(rt)

        self.assertIsNone(rt.job_object)
        fake_job.terminate.assert_called_once()
        fake_job.close.assert_called_once()
        mock_kill_tree.assert_not_called()

        # When job.terminate() returns False, fallback to _kill_tree_fn(pid)
        rt2 = _ServerRuntime(name="demo2")
        fake_job2 = MagicMock()
        fake_job2.terminate.return_value = False
        fake_proc2 = MagicMock()
        fake_proc2.returncode = None
        fake_proc2.stdin = None
        fake_proc2.wait = AsyncMock(side_effect=[asyncio.TimeoutError(), 0])
        fake_proc2.kill = MagicMock()
        rt2.process = fake_proc2
        rt2.pid = 88888
        rt2.job_object = fake_job2

        with patch.object(hub, "_kill_tree_fn") as mock_kill_tree2:
            await hub._terminate_process(rt2)

        fake_job2.terminate.assert_called_once()
        fake_job2.close.assert_called_once()
        mock_kill_tree2.assert_called_once_with(88888)
