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
        cfg_after = get_multi_engine_config(self.state_dir)
        self.assertEqual(cfg_after["geminiWeb2WindowMode"], "secondary_desktop")
        self.assertEqual(cfg_after["geminiWebWindowMode"], "minimized")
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

    def test_move_window_to_secondary_desktop_fixed_index1_and_idempotent(self) -> None:
        import ctypes as ct
        from gemini_bridge.gembridge_ext.gemini_web import virtual_desktop as vd

        fake_mgr = ct.c_void_p(0x1000)
        fake_view = ct.c_void_p(0x2000)
        fake_d1 = ct.c_void_p(0x3001)
        fake_spec = ("{IID}", "win11_24h2", False, 4, 6, 7, 11)
        move_calls: list[tuple[int, int]] = []

        def fake_vtable_fn(obj, slot, restype, *argtypes):
            if slot == 6:  # GetCurrentDesktop -> returns same ptr as index 1
                def _get_cur(_m, out_ptr):
                    out_ptr._obj.value = 0x3001
                    return 0
                return _get_cur
            if slot == 4:  # MoveWindowToDesktop
                def _move(_m, view_p, desk_p):
                    move_calls.append((view_p.value, desk_p.value))
                    return 0
                return _move
            raise AssertionError(f"unexpected slot {slot}")

        # Case 1: User is on Desktop 2 AND window is already on Desktop 2 -> alreadyOnTarget, no move, never index 0
        with patch.object(vd.os, "name", "nt"), \
             patch.object(vd, "_ComScope"), \
             patch.object(vd, "_co_create_instance", return_value=ct.c_void_p(0x500)), \
             patch.object(vd, "_acquire_internal_manager", return_value=(fake_mgr, fake_spec)), \
             patch.object(vd, "_get_view_for_hwnd", return_value=fake_view), \
             patch.object(vd, "_get_desktop_at", return_value=(fake_d1, False)) as get_desk, \
             patch.object(vd, "_vtable_fn", side_effect=fake_vtable_fn), \
             patch.object(vd, "_com_same_object", return_value=True), \
             patch.object(vd, "is_window_on_current_desktop", return_value=True), \
             patch.object(vd, "_com_release"):
            res = vd.move_window_to_secondary_desktop(777)
        self.assertTrue(res["ok"] and res["moved"] and res["alreadyOnTarget"])
        self.assertEqual(res["targetIndex"], 1)
        self.assertEqual(move_calls, [])
        get_desk.assert_called_once_with(fake_mgr, fake_spec, 1, create_if_missing=True)

        # Case 2: User is on Desktop 2, window is on Desktop 1 -> moves to fixed index 1 (never index 0)
        with patch.object(vd.os, "name", "nt"), \
             patch.object(vd, "_ComScope"), \
             patch.object(vd, "_co_create_instance", return_value=ct.c_void_p(0x500)), \
             patch.object(vd, "_acquire_internal_manager", return_value=(fake_mgr, fake_spec)), \
             patch.object(vd, "_get_view_for_hwnd", return_value=fake_view), \
             patch.object(vd, "_get_desktop_at", return_value=(fake_d1, False)) as get_desk2, \
             patch.object(vd, "_vtable_fn", side_effect=fake_vtable_fn), \
             patch.object(vd, "_com_same_object", return_value=True), \
             patch.object(vd, "is_window_on_current_desktop", return_value=False), \
             patch.object(vd, "_com_release"):
            res2 = vd.move_window_to_secondary_desktop(777)
        self.assertTrue(res2["ok"] and res2["moved"] and not res2["alreadyOnTarget"])
        self.assertEqual(move_calls, [(0x2000, 0x3001)])
        get_desk2.assert_called_once_with(fake_mgr, fake_spec, 1, create_if_missing=True)

    def test_move_window_to_current_desktop_releases_com_pointers(self) -> None:
        import ctypes as ct
        from gemini_bridge.gembridge_ext.gemini_web import virtual_desktop as vd

        fake_mgr = ct.c_void_p(0x1000)
        fake_view = ct.c_void_p(0x2000)
        fake_spec = ("{IID}", "win11_24h2", False, 4, 6, 7, 11)
        released: list[int] = []

        def fake_vtable_fn(obj, slot, restype, *argtypes):
            if slot == 6:
                def _get_cur(_m, out_ptr):
                    out_ptr._obj.value = 0x4001
                    return 0
                return _get_cur
            if slot == 4:
                return lambda _m, _v, _d: 0
            raise AssertionError(f"unexpected slot {slot}")

        with patch.object(vd.os, "name", "nt"), \
             patch.object(vd, "_ComScope"), \
             patch.object(vd, "_co_create_instance", return_value=ct.c_void_p(0x500)), \
             patch.object(vd, "_acquire_internal_manager", return_value=(fake_mgr, fake_spec)), \
             patch.object(vd, "_get_view_for_hwnd", return_value=fake_view), \
             patch.object(vd, "_vtable_fn", side_effect=fake_vtable_fn), \
             patch.object(vd, "_com_release", side_effect=lambda p: released.append(p.value) if p else None):
            ok = vd.move_window_to_current_desktop(888)
        self.assertTrue(ok)
        self.assertIn(0x4001, released)

    def test_copilot_cold_start_uses_copilot_url_and_secondary_move_no_skip(self) -> None:
        from gemini_bridge.gembridge_ext.copilot_web.driver import COPILOT_HOME_URL
        from gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner import _build_copilot_pool_config

        self.assertEqual(_build_copilot_pool_config({}, 9222).startup_url, COPILOT_HOME_URL)
        self.assertEqual(chrome_pool.ChromePoolConfig().startup_url, chrome_pool.APP_URL)

        cfg = chrome_pool.ChromePoolConfig(port=9222)
        with patch.object(chrome_pool.os, "name", "nt"), \
             patch.object(chrome_pool, "_windows_find_chrome_windows", return_value=[
                 {"hwnd": 101, "minimized": False, "onCurrentDesktop": False},
             ]), \
             patch.object(chrome_pool, "move_window_to_secondary_desktop", return_value={"moved": True}) as move, \
             patch("ctypes.WinDLL", create=True):
            result = chrome_pool._windows_move_to_secondary_desktop(cfg)
        self.assertTrue(result["moved"])
        move.assert_called_once_with(101, create_if_missing=True)

    def test_reap_owned_blank_tabs_respects_warm_strict_waiters_and_errors(self) -> None:
        pool = chrome_pool.ChromeTabPool()
        pool._owned_tabs.update({"stale_blank", "warm_blank", "strict_blank", "chat_tab", "busy_tab"})
        pool._released["stale_blank"] = 10.0
        pool._released["warm_blank"] = 99.0
        pool._strict_waiters["strict_blank"] = 1
        pool._busy["busy_tab"] = object()
        tabs = [
            {"id": "stale_blank", "url": chrome_pool.APP_URL},
            {"id": "warm_blank", "url": chrome_pool.APP_URL},
            {"id": "strict_blank", "url": chrome_pool.APP_URL},
            {"id": "chat_tab", "url": chrome_pool.APP_URL + "/real_chat"},
            {"id": "busy_tab", "url": chrome_pool.APP_URL},
            {"id": "manual_blank", "url": chrome_pool.APP_URL},
        ]
        with patch.object(chrome_pool, "list_gemini_tabs", new=AsyncMock(return_value=tabs)), \
             patch.object(chrome_pool, "close_tab", new=AsyncMock(return_value=True)) as close_mock, \
             patch.object(pool._sessions, "close_tab", new=AsyncMock()):
            asyncio.run(pool._reap_owned_blank_tabs())
        close_mock.assert_awaited_once_with("stale_blank", pool.config.port)
        self.assertNotIn("stale_blank", pool._owned_tabs)
        self.assertIn("warm_blank", pool._owned_tabs)
        self.assertIn("strict_blank", pool._owned_tabs)
        self.assertIn("chat_tab", pool._owned_tabs)
        self.assertEqual(pool._reaping_tabs, set())

        # Errors in close_tab must be isolated and leave _reaping_tabs clean.
        pool._owned_tabs.add("err_blank")
        pool._released["err_blank"] = 1.0
        tabs_err = [
            {"id": "err_blank", "url": chrome_pool.APP_URL},
            {"id": "warm_blank", "url": chrome_pool.APP_URL},
        ]
        with patch.object(chrome_pool, "list_gemini_tabs", new=AsyncMock(return_value=tabs_err)), \
             patch.object(chrome_pool, "close_tab", new=AsyncMock(side_effect=RuntimeError("cdp err"))):
            asyncio.run(pool._reap_owned_blank_tabs(keep_tab_id="warm_blank"))
        self.assertEqual(pool._reaping_tabs, set())
        self.assertIn("err_blank", pool._owned_tabs)

    def test_reap_rechecks_url_before_close_and_drain_waits_for_reaping(self) -> None:
        pool = chrome_pool.ChromeTabPool()
        pool._owned_tabs.update({"navigated", "warm"})
        pool._released["navigated"] = 10.0
        pool._released["warm"] = 50.0
        initial_tabs = [
            {"id": "navigated", "url": chrome_pool.APP_URL},
            {"id": "warm", "url": chrome_pool.APP_URL},
        ]
        # User navigates `navigated` to a real conversation before close_tab executes.
        after_nav_tabs = [
            {"id": "navigated", "url": chrome_pool.APP_URL + "/user_chat"},
            {"id": "warm", "url": chrome_pool.APP_URL},
        ]
        with patch.object(chrome_pool, "list_gemini_tabs", new=AsyncMock(side_effect=[initial_tabs, after_nav_tabs])), \
             patch.object(chrome_pool, "close_tab", new=AsyncMock(return_value=True)) as close_mock:
            asyncio.run(pool._reap_owned_blank_tabs(keep_tab_id="warm"))
        close_mock.assert_not_awaited()
        self.assertEqual(pool._reaping_tabs, set())

        # drain_and_close must wait until in-flight _reaping_tabs finishes.
        async def _check_drain() -> bool:
            p2 = chrome_pool.ChromeTabPool()
            p2._reaping_tabs.add("r1")
            drain_task = asyncio.create_task(p2.drain_and_close())
            await asyncio.sleep(0.02)
            still_waiting = not drain_task.done()
            async with p2._lock:
                p2._reaping_tabs.clear()
                p2._changed.set()
            await drain_task
            return still_waiting

        self.assertTrue(asyncio.run(_check_drain()))


if __name__ == "__main__":
    unittest.main()
