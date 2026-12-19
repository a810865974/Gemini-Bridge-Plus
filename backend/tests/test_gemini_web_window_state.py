"""Tests for Gemini Web browser window state detection, secondary desktop mode, and hub ops."""
from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gemini_bridge.gembridge_ext.gemini_web import chrome_pool
from gemini_bridge.gembridge_ext.multi_engine.config import (
    get_multi_engine_config,
    save_multi_engine_config,
)
from gemini_bridge.gembridge_ext.multi_engine.gemini_web_runner import (
    build_chrome_pool_config,
    get_gemini_web_window_states,
)
from gemini_bridge.gembridge_ext.hub_native_ops import (
    _op_gemini_web_move_secondary_desktop,
    _op_gemini_web_window_states,
)


class TestGeminiWebWindowState(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_secondary_desktop_config_round_trip(self) -> None:
        saved = save_multi_engine_config(self.state_dir, {"geminiWebWindowMode": "secondary_desktop"})
        self.assertEqual(saved["geminiWebWindowMode"], "secondary_desktop")
        loaded = get_multi_engine_config(self.state_dir)
        self.assertEqual(loaded["geminiWebWindowMode"], "secondary_desktop")
        pool_cfg = build_chrome_pool_config(loaded, engine="gemini_web")
        self.assertFalse(pool_cfg.foreground)
        self.assertEqual(pool_cfg.window_mode, "secondary_desktop")
        self.assertEqual(chrome_pool._effective_window_mode(pool_cfg), "secondary_desktop")

    def test_secondary_desktop_create_tab_never_activates_foreground(self) -> None:
        from gemini_bridge.gembridge_ext.gemini_web import cdp_client

        # Even if foreground=True is manually passed with secondary_desktop, _effective_window_mode stays background
        cfg = chrome_pool.ChromePoolConfig(port=9333, foreground=True, window_mode="secondary_desktop")
        self.assertEqual(chrome_pool._effective_window_mode(cfg), "secondary_desktop")

        # background=True must NEVER silently fall back to foreground PUT /json/new
        with patch.object(cdp_client, "get_cdp_version", new=AsyncMock(side_effect=RuntimeError("ws down"))), patch.object(
            cdp_client.httpx, "AsyncClient", side_effect=AssertionError("must not call /json/new")
        ):
            with self.assertRaises(cdp_client.CdpError):
                asyncio.run(cdp_client.create_tab("https://gemini.google.com/app", port=9333, background=True))

    def test_inspect_chrome_window_state_all_four_states(self) -> None:
        cfg = chrome_pool.ChromePoolConfig(port=9333)
        with patch.object(chrome_pool, "_cdp_available", new=AsyncMock(return_value=False)):
            st = asyncio.run(chrome_pool.inspect_chrome_window_state(cfg))
            self.assertEqual(st["windowState"], "closed")
            self.assertFalse(st["cdpRunning"])

        with patch.object(chrome_pool, "_cdp_available", new=AsyncMock(return_value=True)), \
             patch.object(chrome_pool.os, "name", "nt"):
            with patch.object(chrome_pool, "_windows_find_chrome_windows", return_value=[
                {"hwnd": 101, "minimized": True, "onCurrentDesktop": True},
            ]):
                st = asyncio.run(chrome_pool.inspect_chrome_window_state(cfg))
                self.assertEqual(st["windowState"], "minimized")

            with patch.object(chrome_pool, "_windows_find_chrome_windows", return_value=[
                {"hwnd": 102, "minimized": False, "onCurrentDesktop": True},
            ]):
                st = asyncio.run(chrome_pool.inspect_chrome_window_state(cfg))
                self.assertEqual(st["windowState"], "current_desktop")

            with patch.object(chrome_pool, "_windows_find_chrome_windows", return_value=[
                {"hwnd": 103, "minimized": False, "onCurrentDesktop": False},
            ]):
                st = asyncio.run(chrome_pool.inspect_chrome_window_state(cfg))
                self.assertEqual(st["windowState"], "other_desktop")

    def test_move_chrome_to_secondary_desktop_launch_and_fallback(self) -> None:
        cfg = chrome_pool.ChromePoolConfig(port=9333, window_mode="minimized")
        captured: dict[str, chrome_pool.ChromePoolConfig] = {}

        async def fake_ensure(c: chrome_pool.ChromePoolConfig, *, skip_initial_probe: bool = False) -> bool:
            captured["cfg"] = c
            return True

        with patch.object(chrome_pool, "_cdp_available", new=AsyncMock(return_value=False)), \
             patch.object(chrome_pool, "ensure_chrome_running", side_effect=fake_ensure), \
             patch.object(chrome_pool, "inspect_chrome_window_state", new=AsyncMock(return_value={
                 "windowState": "other_desktop", "cdpRunning": True,
             })):
            res = asyncio.run(chrome_pool.move_chrome_to_secondary_desktop(cfg))
        self.assertTrue(res["ok"])
        self.assertTrue(res["launched"])
        self.assertTrue(res["moved"])
        self.assertEqual(captured["cfg"].window_mode, "secondary_desktop")

        with patch.object(chrome_pool, "_cdp_available", new=AsyncMock(return_value=True)), \
             patch.object(chrome_pool.os, "name", "nt"), \
             patch.object(chrome_pool, "_windows_move_to_secondary_desktop", return_value={
                 "ok": False, "moved": False, "reason": "unsupported_windows_build",
             }), \
             patch.object(chrome_pool, "inspect_chrome_window_state", new=AsyncMock(return_value={
                 "windowState": "current_desktop", "cdpRunning": True,
             })):
            res = asyncio.run(chrome_pool.move_chrome_to_secondary_desktop(cfg))
        self.assertFalse(res["ok"])
        self.assertFalse(res["moved"])
        self.assertIn("Win+Tab", res["message"])

    def test_runner_and_hub_window_state_ops(self) -> None:
        save_multi_engine_config(self.state_dir, {"geminiWebPort": 9333, "geminiWeb2Port": 9334})
        with patch(
            "gemini_bridge.gembridge_ext.multi_engine.gemini_web_runner.inspect_chrome_window_state",
            new=AsyncMock(side_effect=[
                {"windowState": "other_desktop", "cdpRunning": True, "hwndCount": 1},
                {"windowState": "closed", "cdpRunning": False, "hwndCount": 0},
            ]),
        ):
            res = asyncio.run(get_gemini_web_window_states(get_multi_engine_config(self.state_dir)))
        self.assertTrue(res["ok"])
        self.assertEqual(res["states"]["gemini_web"]["windowState"], "other_desktop")
        self.assertEqual(res["states"]["gemini_web_2"]["windowState"], "closed")

        with patch(
            "gemini_bridge.gembridge_ext.multi_engine.gemini_web_runner.move_gemini_web_to_secondary_desktop",
            new=AsyncMock(return_value={"ok": True, "moved": True, "windowState": "other_desktop"}),
        ) as move_mock:
            out = _op_gemini_web_move_secondary_desktop({"engine": "gemini_web_2"}, self.state_dir)
        self.assertTrue(out["ok"])
        self.assertEqual(out.get("windowMode"), "secondary_desktop")
        self.assertEqual(get_multi_engine_config(self.state_dir)["geminiWebWindowMode"], "secondary_desktop")
        self.assertEqual(move_mock.call_args.kwargs["engine"], "gemini_web_2")

        with patch(
            "gemini_bridge.gembridge_ext.multi_engine.gemini_web_runner.get_gemini_web_window_states",
            new=AsyncMock(return_value={"ok": True, "states": {"gemini_web": {"windowState": "current_desktop"}}}),
        ):
            out2 = _op_gemini_web_window_states({}, self.state_dir)
        self.assertTrue(out2["ok"])
        self.assertEqual(out2["states"]["gemini_web"]["windowState"], "current_desktop")

    def test_virtual_desktop_internal_manager_vtable_slots(self) -> None:
        from gemini_bridge.gembridge_ext.gemini_web import virtual_desktop

        by_label = {spec[1]: spec for spec in virtual_desktop._INTERNAL_MANAGER_SPECS}
        # Win11 24H2: CreateDesktop is slot 11 (slot 10 is SwitchDesktopAndMoveForegroundView).
        self.assertEqual(by_label["win11_24h2"][5:], (7, 11))
        # Win11 22H2: GetDesktops is slot 8, CreateDesktop is slot 11.
        self.assertEqual(by_label["win11_22h2"][5:], (8, 11))

    def test_choose_model_dynamic_tiers_and_version_prefix_normalization(self) -> None:
        from gemini_bridge.gembridge_ext.gemini_web import driver as gw_driver

        models = [
            {"testId": "auto", "title": "自动", "subtitle": "根据需求调整回答", "label": "自动", "locked": False, "isWebAuto": True},
            {"testId": "m1", "title": "日常帮助", "subtitle": "4 Hydrogen", "label": "日常帮助 4 Hydrogen", "locked": False, "isWebAuto": False},
            {"testId": "m2", "title": "更深入的分析", "subtitle": "Neon", "label": "更深入的分析 Neon", "locked": False, "isWebAuto": False},
        ]
        res = gw_driver.GeminiWebResult(False, "")
        self.assertEqual(gw_driver._choose_model(models, "fast", res, strict=True)["testId"], "m1")
        self.assertEqual(gw_driver._choose_model(models, "deep", res, strict=True)["testId"], "m2")
        # Version-prefix normalized strict match ("4 Neon" -> "Neon")
        self.assertEqual(gw_driver._choose_model(models, "4 Neon", res, strict=True)["testId"], "m2")
        # Single unlocked model gracefully maps both fast and deep to the sole model
        only_one = [models[0], models[1], {**models[2], "locked": True}]
        self.assertEqual(gw_driver._choose_model(only_one, "deep", res, strict=True)["testId"], "m1")

    def test_should_bring_to_front_blocks_non_foreground_and_other_desktop(self) -> None:
        from gemini_bridge.gembridge_ext.gemini_web import driver as gw_driver
        from gemini_bridge.gembridge_ext.gemini_web.chrome_pool import ChromePoolConfig, ChromeTabPool

        for mode in ("minimized", "secondary_desktop", ""):
            cfg = ChromePoolConfig(window_mode=mode)
            d = gw_driver.GeminiWebDriver(ChromeTabPool(cfg), cfg)
            self.assertFalse(asyncio.run(d._should_bring_to_front()))

        cfg_fg = ChromePoolConfig(window_mode="foreground")
        d_fg = gw_driver.GeminiWebDriver(ChromeTabPool(cfg_fg), cfg_fg)
        with (
            patch.object(gw_driver.os, "name", "nt"),
            patch.object(gw_driver, "is_chrome_on_current_desktop", return_value=False),
        ):
            self.assertFalse(asyncio.run(d_fg._should_bring_to_front()))
        with (
            patch.object(gw_driver.os, "name", "nt"),
            patch.object(gw_driver, "is_chrome_on_current_desktop", return_value=True),
        ):
            self.assertTrue(asyncio.run(d_fg._should_bring_to_front()))
        with patch.object(gw_driver.os, "name", "posix"):
            self.assertTrue(asyncio.run(d_fg._should_bring_to_front()))


if __name__ == "__main__":
    unittest.main()
