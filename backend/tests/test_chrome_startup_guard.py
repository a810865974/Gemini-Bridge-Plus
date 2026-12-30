"""Regression tests for single-Chrome startup lock, CDP retry, and alive-PID guard."""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gemini_bridge.gembridge_ext.gemini_web import chrome_pool, chrome_window
from gemini_bridge.gembridge_ext.gemini_web.cdp_client import CdpError
from gemini_bridge.gembridge_ext.gemini_web.chrome_pool import ChromePoolConfig


class TestChromeStartupGuard(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_same_port_different_profile_serialized_by_lock(self) -> None:
        state = {"cdp_up": False}
        events: list[str] = []
        popen_calls: list[list[str]] = []
        first_entered = asyncio.Event()
        release_first = asyncio.Event()

        async def fake_avail(_port: int, *, timeout: float = 1.5) -> bool:
            if not first_entered.is_set():
                events.append("first:probe_enter")
                first_entered.set()
                await release_first.wait()
            else:
                events.append("probe")
            return state["cdp_up"]

        def fake_popen(args, **_kw):
            events.append("popen")
            popen_calls.append(list(args))
            state["cdp_up"] = True
            return object()

        gemini_cfg = ChromePoolConfig(
            port=9239,
            profile_dir=Path("profile_a"),
            chrome_path="chrome.exe",
            startup_url="https://gemini.google.com/app",
        )
        copilot_cfg = ChromePoolConfig(
            port=9239,
            profile_dir=Path("profile_b"),
            chrome_path="chrome.exe",
            startup_url="https://copilot.cloud.microsoft/",
        )

        with patch.object(chrome_pool, "_cdp_available", side_effect=fake_avail), \
             patch.object(chrome_pool, "_windows_find_chrome_pids", return_value=set()), \
             patch.object(chrome_pool, "_CDP_RETRY_DELAY_S", 0.0), \
             patch.object(chrome_pool.subprocess, "Popen", side_effect=fake_popen):
            task_a = asyncio.create_task(chrome_pool.ensure_chrome_running(gemini_cfg))
            await first_entered.wait()
            task_b = asyncio.create_task(chrome_pool.ensure_chrome_running(copilot_cfg))
            await asyncio.sleep(0)
            # While task_a holds the port lock, task_b must not enter _cdp_available.
            self.assertEqual(events, ["first:probe_enter"])
            release_first.set()
            res_a, res_b = await asyncio.gather(task_a, task_b)

        self.assertEqual(len(popen_calls), 1)
        self.assertEqual((res_a, res_b), (True, False))

    async def test_concurrent_same_profile_different_port_serialized_by_lock(self) -> None:
        cdp_up: dict[int, bool] = {9248: False, 9249: False}
        probe_ports: list[int] = []
        first_entered = asyncio.Event()
        release_first = asyncio.Event()

        async def fake_avail(port: int, *, timeout: float = 1.5) -> bool:
            probe_ports.append(port)
            if port == 9248 and not first_entered.is_set():
                first_entered.set()
                await release_first.wait()
            return cdp_up[port]

        def fake_popen(args, **_kw):
            for arg in args:
                if arg.startswith("--remote-debugging-port="):
                    cdp_up[int(arg.split("=", 1)[1])] = True
            return object()

        shared_profile = Path("shared_chrome_profile")
        cfg_a = ChromePoolConfig(port=9248, profile_dir=shared_profile, chrome_path="chrome.exe")
        cfg_b = ChromePoolConfig(port=9249, profile_dir=shared_profile, chrome_path="chrome.exe")

        with patch.object(chrome_pool, "_cdp_available", side_effect=fake_avail), \
             patch.object(chrome_pool, "_windows_find_chrome_pids", return_value=set()), \
             patch.object(chrome_pool, "_CDP_RETRY_DELAY_S", 0.0), \
             patch.object(chrome_pool.subprocess, "Popen", side_effect=fake_popen):
            task_a = asyncio.create_task(chrome_pool.ensure_chrome_running(cfg_a))
            await first_entered.wait()
            task_b = asyncio.create_task(chrome_pool.ensure_chrome_running(cfg_b))
            await asyncio.sleep(0)
            # While task_a holds the shared profile lock, task_b must be blocked before probing port 9249.
            self.assertEqual(probe_ports, [9248])
            release_first.set()
            res_a, res_b = await asyncio.gather(task_a, task_b)

        self.assertEqual((res_a, res_b), (True, True))
        first_9249 = probe_ports.index(9249)
        last_9248 = len(probe_ports) - 1 - probe_ports[::-1].index(9248)
        self.assertGreater(first_9249, last_9248)

    async def test_cdp_available_uses_hardened_default_timeout(self) -> None:
        mock_version = AsyncMock(return_value={"Browser": "Chrome/130"})
        with patch.object(chrome_pool, "get_cdp_version", new=mock_version):
            ok = await chrome_pool._cdp_available(9222)
        self.assertTrue(ok)
        mock_version.assert_awaited_once_with(9222, timeout=1.5)

    async def test_transient_cdp_timeout_retries_without_popen(self) -> None:
        cfg = ChromePoolConfig(port=9240, profile_dir=Path("transient_profile"), chrome_path="chrome.exe")
        with patch.object(chrome_pool, "_cdp_available", new=AsyncMock(side_effect=[False, True])) as mock_avail, \
             patch.object(chrome_pool, "_CDP_RETRY_DELAY_S", 0.0), \
             patch.object(chrome_pool, "_windows_find_chrome_pids") as mock_pids, \
             patch.object(chrome_pool.subprocess, "Popen") as mock_popen:
            launched = await chrome_pool.ensure_chrome_running(cfg)

        self.assertFalse(launched)
        self.assertEqual(mock_avail.await_count, 2)
        mock_pids.assert_not_called()
        mock_popen.assert_not_called()

    async def test_skip_initial_probe_still_reprobes_cdp_under_lock(self) -> None:
        cfg = ChromePoolConfig(port=9244, profile_dir=Path("skip_probe_ready"), chrome_path="chrome.exe")
        with patch.object(chrome_pool, "_cdp_available", new=AsyncMock(return_value=True)) as mock_avail, \
             patch.object(chrome_pool, "_windows_find_chrome_pids") as mock_pids, \
             patch.object(chrome_pool.subprocess, "Popen") as mock_popen:
            launched = await chrome_pool.ensure_chrome_running(cfg, skip_initial_probe=True)

        self.assertFalse(launched)
        self.assertEqual(mock_avail.await_count, 1)
        mock_pids.assert_not_called()
        mock_popen.assert_not_called()

    async def test_skip_initial_probe_guards_alive_pid_in_bring_chrome_to_front(self) -> None:
        cfg = ChromePoolConfig(port=9245, profile_dir=Path("skip_probe_alive"), chrome_path="chrome.exe")
        with patch.object(chrome_pool, "_is_windows", return_value=True), \
             patch.object(
                 chrome_pool,
                 "_cdp_available",
                 new=AsyncMock(side_effect=[False, False, True]),
             ) as mock_avail, \
             patch.object(chrome_pool, "_windows_find_chrome_pids", return_value={5555}) as mock_pids, \
             patch.object(chrome_pool, "_ALIVE_RECOVERY_POLL_S", 0.0), \
             patch.object(chrome_pool, "_windows_browser_action", return_value=1) as mock_restore, \
             patch.object(
                 chrome_pool,
                 "inspect_chrome_window_state",
                 new=AsyncMock(return_value={"windowState": "current_desktop"}),
             ), \
             patch.object(chrome_pool.subprocess, "Popen") as mock_popen:
            res = await chrome_pool.bring_chrome_to_front(cfg)

        self.assertTrue(res["ok"])
        self.assertFalse(res["launched"])
        self.assertEqual(res["restored"], 1)
        self.assertEqual(mock_avail.await_count, 3)
        mock_pids.assert_called_once()
        mock_restore.assert_called_once_with(cfg, terminate=False)
        mock_popen.assert_not_called()

    async def test_alive_chrome_process_recovers_without_popen(self) -> None:
        cfg = ChromePoolConfig(port=9241, profile_dir=Path("alive_recover"), chrome_path="chrome.exe")
        with patch.object(chrome_pool, "_is_windows", return_value=True), \
             patch.object(
                 chrome_pool,
                 "_cdp_available",
                 new=AsyncMock(side_effect=[False, False, False, True]),
             ) as mock_avail, \
             patch.object(chrome_pool, "_windows_find_chrome_pids", return_value={4321}) as mock_pids, \
             patch.object(chrome_pool, "_CDP_RETRY_DELAY_S", 0.0), \
             patch.object(chrome_pool, "_ALIVE_RECOVERY_POLL_S", 0.0), \
             patch.object(chrome_pool.subprocess, "Popen") as mock_popen:
            launched = await chrome_pool.ensure_chrome_running(cfg)

        self.assertFalse(launched)
        self.assertEqual(mock_avail.await_count, 4)
        self.assertGreaterEqual(mock_pids.call_count, 1)
        mock_popen.assert_not_called()

    async def test_alive_chrome_process_exits_during_recovery_proceeds_to_popen(self) -> None:
        cfg = ChromePoolConfig(port=9246, profile_dir=Path("alive_exits"), chrome_path="chrome.exe")
        with patch.object(chrome_pool, "_is_windows", return_value=True), \
             patch.object(
                 chrome_pool,
                 "_cdp_available",
                 new=AsyncMock(side_effect=[False, False, False, True]),
             ) as mock_avail, \
             patch.object(chrome_pool, "_windows_find_chrome_pids", side_effect=[{1234}, set()]) as mock_pids, \
             patch.object(chrome_pool, "_CDP_RETRY_DELAY_S", 0.0), \
             patch.object(chrome_pool, "_ALIVE_RECOVERY_POLL_S", 0.0), \
             patch.object(chrome_pool.subprocess, "Popen") as mock_popen:
            launched = await chrome_pool.ensure_chrome_running(cfg)

        self.assertTrue(launched)
        self.assertEqual(mock_pids.call_count, 2)
        self.assertEqual(mock_avail.await_count, 4)
        mock_popen.assert_called_once()

    async def test_alive_chrome_process_unresponsive_raises_cdp_error_without_popen(self) -> None:
        cfg = ChromePoolConfig(port=9242, profile_dir=Path("alive_hung"), chrome_path="chrome.exe")
        clock = {"now": 100.0}

        def fake_monotonic() -> float:
            return clock["now"]

        async def fake_sleep(delay: float) -> None:
            clock["now"] += delay

        with patch.object(chrome_pool, "_is_windows", return_value=True), \
             patch.object(chrome_pool, "_cdp_available", new=AsyncMock(return_value=False)), \
             patch.object(chrome_pool, "_windows_find_chrome_pids", return_value={8899}), \
             patch.object(chrome_pool, "monotonic", side_effect=fake_monotonic), \
             patch.object(chrome_pool.asyncio, "sleep", side_effect=fake_sleep), \
             patch.object(chrome_pool.subprocess, "Popen") as mock_popen:
            with self.assertRaises(CdpError) as ctx:
                await chrome_pool.ensure_chrome_running(cfg)

        self.assertIn("8899", str(ctx.exception))
        self.assertIn("9242", str(ctx.exception))
        mock_popen.assert_not_called()

    def test_windows_find_chrome_windows_reuses_find_chrome_pids(self) -> None:
        cfg = ChromePoolConfig(port=9243, profile_dir=Path("empty_profile"))
        with patch.object(chrome_window.os, "name", "nt"), \
             patch.object(chrome_window, "_windows_find_chrome_pids", return_value=set()) as mock_pids:
            windows = chrome_window._windows_find_chrome_windows(cfg)
        self.assertEqual(windows, [])
        mock_pids.assert_called_once_with(cfg)

    async def test_acquire_tab_cleans_up_new_tab_on_failure(self) -> None:
        cfg = ChromePoolConfig(port=9244, profile_dir=Path("pool_err"))
        pool = chrome_pool.ChromeTabPool(cfg)

        # Case 1: session acquire raises after create_tab -> closes tab & discards _owned_tabs.
        with patch.object(chrome_pool, "ensure_chrome_running", new=AsyncMock(return_value=False)), \
             patch.object(chrome_pool, "list_gemini_tabs", new=AsyncMock(return_value=[])), \
             patch.object(chrome_pool, "create_tab", new=AsyncMock(return_value={"id": "new-1", "wsUrl": "ws://mock/1"})), \
             patch.object(pool._sessions, "acquire", new=AsyncMock(side_effect=RuntimeError("cdp boom"))), \
             patch.object(pool._sessions, "close_tab", new=AsyncMock()) as sess_close, \
             patch.object(chrome_pool, "close_tab", new=AsyncMock(return_value=True)) as tab_close:
            with self.assertRaisesRegex(RuntimeError, "cdp boom"):
                await pool.acquire_tab()
        sess_close.assert_awaited_once_with("new-1")
        tab_close.assert_awaited_once_with("new-1", 9244)
        self.assertNotIn("new-1", pool._owned_tabs)
        self.assertNotIn("new-1", pool._busy)

        # Case 2: check_cooldown raises after create_tab and close_tab fails -> keeps tab in _owned_tabs for later reap.
        async def _acquire_then_cooldown(*_args, **_kwargs):
            pool.trigger_cooldown("rate_limited", 30.0)
            return object()

        with patch.object(chrome_pool, "ensure_chrome_running", new=AsyncMock(return_value=False)), \
             patch.object(chrome_pool, "list_gemini_tabs", new=AsyncMock(return_value=[])), \
             patch.object(chrome_pool, "create_tab", new=AsyncMock(return_value={"id": "new-2", "wsUrl": "ws://mock/2"})), \
             patch.object(pool._sessions, "acquire", new=AsyncMock(side_effect=_acquire_then_cooldown)), \
             patch.object(pool._sessions, "close_tab", new=AsyncMock()) as sess_close2, \
             patch.object(chrome_pool, "close_tab", new=AsyncMock(return_value=False)) as tab_close2:
            with self.assertRaises(chrome_pool.RateLimitedError):
                await pool.acquire_tab()
        sess_close2.assert_awaited_once_with("new-2")
        tab_close2.assert_awaited_once_with("new-2", 9244)
        self.assertIn("new-2", pool._owned_tabs)
        self.assertNotIn("new-2", pool._busy)


if __name__ == "__main__":
    unittest.main()
