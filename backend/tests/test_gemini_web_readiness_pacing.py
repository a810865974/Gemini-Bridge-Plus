"""Tests for Gemini Web cold-load double-ready confirmation, send pacing jitter, and focus emulation release."""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gemini_bridge.gembridge_ext.gemini_web import chrome_pool, driver
from gemini_bridge.gembridge_ext.gemini_web.cdp_client import CdpError
from gemini_bridge.gembridge_ext.gemini_web.chrome_pool import ChromePoolConfig, ChromeTabPool, TabLease


class PacingJitterTests(unittest.TestCase):
    def test_mark_sent_applies_jitter_within_bounds(self):
        pool = ChromeTabPool(ChromePoolConfig(max_tabs=1, min_send_interval_s=4.0))
        with patch.object(chrome_pool, "monotonic", return_value=100.0):
            with patch.object(chrome_pool.random, "uniform", return_value=1.0) as uni:
                pool.mark_sent()
                uni.assert_called_once_with(1.0, 1.45)
                self.assertAlmostEqual(pool._next_send, 104.0)
            with patch.object(chrome_pool.random, "uniform", return_value=1.45):
                pool.mark_sent()
                self.assertAlmostEqual(pool._next_send, 105.8)
            samples = set()
            for _ in range(30):
                pool.mark_sent()
                self.assertGreaterEqual(pool._next_send, 104.0)
                self.assertLessEqual(pool._next_send, 105.8)
                samples.add(round(pool._next_send, 6))
            self.assertGreater(len(samples), 1)

    def test_mark_sent_zero_or_negative_interval_has_no_jitter(self):
        for interval in (0.0, -2.0):
            pool = ChromeTabPool(ChromePoolConfig(max_tabs=1, min_send_interval_s=interval))
            with (
                patch.object(chrome_pool, "monotonic", return_value=100.0),
                patch.object(chrome_pool.random, "uniform") as uni,
            ):
                pool.mark_sent()
                uni.assert_not_called()
                self.assertEqual(pool._next_send, 100.0)


class ReadinessAndFocusTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 100.0
        self.cfg = ChromePoolConfig(max_tabs=1, idle_reload_s=0)
        self.pool = ChromeTabPool(self.cfg)
        self.cdp = Mock()
        self.cdp.send = AsyncMock(return_value={})
        self.cdp.eval = AsyncMock(side_effect=self._evaluate)
        self.cdp.set_file_input_files = AsyncMock(return_value={"ok": True})
        self.state = dict(ready=True, mode_ready=True, ui_settled=True, url=chrome_pool.APP_URL, count=0, nonempty=True)
        self.enterContext(patch.object(driver, "monotonic", side_effect=lambda: self.now))
        self.enterContext(patch.object(chrome_pool, "monotonic", side_effect=lambda: self.now))
        self.sleep = self.enterContext(patch.object(asyncio, "sleep", side_effect=self._advance))
        self.enterContext(patch.object(driver, "_human_sleep", side_effect=lambda lo, hi: self._advance(lo)))
        self.install = self.enterContext(patch.object(driver, "install_net_tap", return_value={"installed": True}))
        self.begin = self.enterContext(patch.object(driver, "begin_net_tap_turn", return_value={"ok": True}))
        self.enterContext(patch.object(driver, "_poll_stream_snapshot", return_value=None))
        self.read = self.enterContext(patch.object(driver, "read_net_tap_turn", return_value={
            "done": True, "text": "ok", "sawRequest": True,
        }))
        self.clear = self.enterContext(patch.object(driver, "clear_net_tap_turn"))

    def _advance(self, seconds):
        self.now += seconds

    def _evaluate(self, script):
        if script == driver._STATE:
            return self.state.copy()
        if "return point(first(" in script:
            return {"x": 10, "y": 20}
        if "return document.activeElement === box" in script:
            return True
        if script == driver._OPEN_MENU:
            return None
        raise AssertionError(script)

    def _focus_events(self):
        return [
            c.args[1]
            for c in self.cdp.send.await_args_list
            if c.args[0] == "Emulation.setFocusEmulationEnabled"
        ]

    async def test_ready_cold_load_requires_two_consecutive_ready_polls(self):
        ready_state = dict(ready=True, mode_ready=True, ui_settled=True, url=chrome_pool.APP_URL)
        not_ready_state = dict(ready=False, mode_ready=False, ui_settled=False, url=chrome_pool.APP_URL)
        seq = [
            ready_state,
            not_ready_state,
            ready_state,
            CdpError("Execution context was destroyed"),
            ready_state,
            ready_state,
        ]
        state_mock = AsyncMock(side_effect=seq)
        lease = TabLease(tab_id="cold", ws_url="ws://cold", cdp=self.cdp, reused=False, idle_seconds=0.0, created_at=0.0)
        result = driver.GeminiWebResult(False, "")

        with patch.object(driver, "_state", state_mock):
            did_load = await driver._ready(lease, self.cfg, result, new_chat=False)

        self.assertTrue(did_load)
        self.assertEqual(state_mock.await_count, 6)
        self.install.assert_awaited_once_with(self.cdp)
        sleep_args = [c.args[0] for c in self.sleep.await_args_list]
        self.assertEqual(sleep_args, [0.2, 0.2, 0.2, 0.2, 0.2, driver._POST_LOAD_SETTLE_S])

    async def test_ready_hot_reuse_passes_on_first_ready_poll(self):
        state_mock = AsyncMock(return_value=dict(ready=True, mode_ready=True, ui_settled=True, url=chrome_pool.APP_URL))
        lease = TabLease(tab_id="hot", ws_url="ws://hot", cdp=self.cdp, reused=True, idle_seconds=1.0, created_at=0.0)
        result = driver.GeminiWebResult(False, "")

        with patch.object(driver, "_state", state_mock):
            did_load = await driver._ready(lease, self.cfg, result, new_chat=False)

        self.assertFalse(did_load)
        self.assertEqual(state_mock.await_count, 1)
        self.sleep.assert_not_awaited()
        self.install.assert_awaited_once_with(self.cdp)

    async def test_ask_releases_focus_emulation_in_finally(self):
        self.enterContext(patch.object(chrome_pool, "ensure_chrome_running"))
        self.enterContext(patch.object(chrome_pool, "list_gemini_tabs", return_value=[{"id": "a", "wsUrl": "ws://a"}]))
        self.enterContext(patch.object(self.pool._sessions, "acquire", return_value=self.cdp))
        self.enterContext(patch.object(chrome_pool.random, "uniform", return_value=1.0))

        web_driver = driver.GeminiWebDriver(self.pool)
        result = await web_driver.ask("hello", new_chat=False)

        self.assertTrue(result.ok)
        focus_events = self._focus_events()
        self.assertIn({"enabled": True}, focus_events)
        self.assertEqual(focus_events[-1], {"enabled": False})

    async def test_lease_tab_always_releases_on_focus_cancel_or_error(self):
        self.enterContext(patch.object(chrome_pool, "ensure_chrome_running"))
        self.enterContext(patch.object(chrome_pool, "list_gemini_tabs", return_value=[{"id": "a", "wsUrl": "ws://a"}]))
        self.enterContext(patch.object(self.pool._sessions, "acquire", return_value=self.cdp))

        # 1. CancelledError during focus disable must still release the tab
        self.cdp.send = AsyncMock(side_effect=asyncio.CancelledError())
        with self.assertRaises(asyncio.CancelledError):
            async with self.pool.lease_tab():
                pass
        self.assertEqual(self.pool._busy, {})

        # 2. CdpError during focus disable is swallowed and tab is released
        self.cdp.send = AsyncMock(side_effect=CdpError("closed"))
        async with self.pool.lease_tab():
            pass
        self.assertEqual(self.pool._busy, {})

    def test_resolve_tab_reset_state_opens_new_chat_without_tab_id(self):
        self.assertEqual(
            driver._resolve_tab_reset_state(self.pool, "a", None, True, False),
            (False, True, "new_chat"),
        )
        self.assertEqual(
            driver._resolve_tab_reset_state(self.pool, "a", "a", False, False),
            (False, False, ""),
        )


    async def test_mode_menu_none_or_malformed_eval_raises_cdp_error(self):
        self.enterContext(patch.object(driver, "_human_sleep", AsyncMock()))
        cdp = Mock()
        cdp.send = AsyncMock(return_value={})
        cdp.eval = AsyncMock(side_effect=[{"text": "Fast", "aria": ""}, None])
        menu = driver._ModeMenu(cdp)
        with self.assertRaises(CdpError):
            await menu.models()

        cdp2 = Mock()
        cdp2.send = AsyncMock(return_value={})
        cdp2.eval = AsyncMock(side_effect=[True, None])
        menu2 = driver._ModeMenu(cdp2)
        with self.assertRaises(CdpError):
            await menu2.levels()

        cdp3 = Mock()
        cdp3.eval = AsyncMock(return_value=False)
        self.assertEqual(await driver._ModeMenu(cdp3).levels(), [])

    async def test_net_tap_disabled_does_not_block_ready_or_submission(self):
        import os
        from gemini_bridge.gembridge_ext.gemini_web import net_tap

        with (
            patch.dict(os.environ, {"GEMINI_WEB_NET_TAP": "0"}),
            patch.object(driver, "install_net_tap", new=net_tap.install_net_tap),
            patch.object(driver, "begin_net_tap_turn", new=net_tap.begin_net_tap_turn),
        ):
            lease = TabLease("tab-dis", "ws://tab-dis", self.cdp, False, 0.0, 0.0)
            result = driver.GeminiWebResult(False, "")
            did_load = await driver._ready(lease, self.cfg, result, new_chat=False)
            self.assertTrue(did_load)

            cdp_sub = Mock()
            cdp_sub.eval = AsyncMock(return_value={"x": 10, "y": 10})
            self.enterContext(patch.object(driver, "_click", AsyncMock()))
            await driver._dispatch_submission(cdp_sub, "t1", None, self.pool, result)

        with patch.dict(os.environ, {"GEMINI_WEB_NET_TAP": "1"}):
            lease_fail = TabLease("tab-en", "ws://tab-en", self.cdp, False, 0.0, 0.0)
            with patch.object(driver, "install_net_tap", AsyncMock(return_value={"installed": False, "error": "boom"})):
                with self.assertRaises(CdpError):
                    await driver._ready(lease_fail, self.cfg, driver.GeminiWebResult(False, ""), new_chat=False)

            cdp_fail = Mock()
            cdp_fail.eval = AsyncMock(return_value={"ok": False})
            with patch.object(driver, "begin_net_tap_turn", AsyncMock(return_value={"ok": False})):
                with self.assertRaises(CdpError):
                    await driver._dispatch_submission(cdp_fail, "t2", None, self.pool, driver.GeminiWebResult(False, ""))


if __name__ == "__main__":
    unittest.main()
