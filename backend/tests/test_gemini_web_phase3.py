"""Phase 3 integration tests: wiring native gemini_web into MultiEngineManager."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from gemini_bridge.gembridge_ext import hub_bridge
from gemini_bridge.gembridge_ext.gemini_web import ChromeTabPool, GeminiWebDriver, GeminiWebResult
from gemini_bridge.gembridge_ext.multi_engine import gemini_web_runner as runner
from gemini_bridge.gembridge_ext.multi_engine.common import VALID_ENGINES
from gemini_bridge.gembridge_ext.multi_engine.config import (
    get_multi_engine_config,
    save_multi_engine_config,
)
from gemini_bridge.gembridge_ext.multi_engine.gemini_web_runner import run_gemini_web_consult
from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager


class _FakeDriver:
    def __init__(self, result: GeminiWebResult | None = None, delay: float = 0.0) -> None:
        self.calls: list[dict] = []
        self._result = result or GeminiWebResult(
            ok=True,
            text="Native Gemini Web reply!",
            thoughts="brief thought",
            status="ok",
            source="net_tap",
            protocol="process_session",
            tab_id="tab-abc",
            url="https://gemini.google.com/app/c123",
            cid="c123",
            rid="r456",
            thinking_level_applied="low",
            elapsed_s=1.2,
        )
        self._delay = delay

    async def ask(self, prompt: str, **kwargs) -> GeminiWebResult:
        self.calls.append({"prompt": prompt, **kwargs})
        cancel_ev: asyncio.Event | None = kwargs.get("cancel_event")
        if self._delay > 0:
            if cancel_ev is not None:
                try:
                    await asyncio.wait_for(cancel_ev.wait(), timeout=self._delay)
                    return GeminiWebResult(ok=False, text="", status="cancelled", tab_id="tab-abc")
                except asyncio.TimeoutError:
                    pass
            else:
                await asyncio.sleep(self._delay)
        return self._result


class TestGeminiWebPhase3Integration(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._tmp.name) / "state"
        self.project_dir = Path(self._tmp.name) / "proj"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.project_dir.mkdir(parents=True, exist_ok=True)
        self.mgr = MultiEngineManager(self.state_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_valid_engines_and_config_persistence(self) -> None:
        self.assertIn("gemini_web", VALID_ENGINES)
        cfg = get_multi_engine_config(self.state_dir)
        self.assertTrue(cfg["geminiWebEnabled"])
        self.assertEqual(cfg["geminiWebEffortPolicy"], "auto")

        updated = save_multi_engine_config(
            self.state_dir,
            {"geminiWebEnabled": False, "geminiWebEffortPolicy": "medium"},
        )
        self.assertFalse(updated["geminiWebEnabled"])
        self.assertEqual(updated["geminiWebEffortPolicy"], "medium")

    def test_web_settings_round_trip_and_pool_conversion(self) -> None:
        settings = {
            "geminiWebWindowMode": "foreground", "geminiWebIdleReloadMin": 12,
            "geminiWebReuseChatLimit": "20", "geminiWebMaxTabs": 3,
            "geminiWebMinSendIntervalSec": 7, "geminiWebCooldownSec": 80,
            "geminiWebTimeoutSec": 0, "geminiWebStallTimeoutSec": 70,
            "geminiWebPort": 9333, "geminiWebProfileDir": r"C:\Web Profile",
            "geminiWebChromePath": r"C:\Browser\chrome.exe",
        }
        save_multi_engine_config(self.state_dir, settings)
        cfg = get_multi_engine_config(self.state_dir)
        self.assertEqual({k: cfg[k] for k in settings}, settings)
        pool = runner.build_chrome_pool_config(cfg)
        self.assertTrue(pool.foreground)
        self.assertEqual((pool.idle_reload_s, pool.max_tabs, pool.min_send_interval_s), (720, 3, 7))
        self.assertEqual((pool.cooldown_s, pool.stall_timeout_s, pool.port), (80, 70, 9333))
        self.assertEqual(pool.profile_dir, Path(settings["geminiWebProfileDir"]))
        self.assertEqual(pool.chrome_path, settings["geminiWebChromePath"])

    def test_web_bounds_and_invalid_modes(self) -> None:
        bounds = {
            "geminiWebIdleReloadMin": (1, 10080), "geminiWebMaxTabs": (1, 4),
            "geminiWebMinSendIntervalSec": (3, 60), "geminiWebCooldownSec": (30, 600),
            "geminiWebTimeoutSec": (30, 1800), "geminiWebStallTimeoutSec": (30, 600),
            "geminiWebPort": (1024, 65535),
        }
        for index, value in enumerate((-1, 100000)):
            cfg = save_multi_engine_config(self.state_dir, dict.fromkeys(bounds, value))
            for key, limits in bounds.items():
                self.assertEqual(cfg[key], limits[index], key)
        for mode in ("hidden", "headless"):
            cfg = save_multi_engine_config(self.state_dir, {
                "geminiWebWindowMode": mode, "geminiWebIdleReloadMin": 0,
                "geminiWebTimeoutSec": 0, "geminiWebReuseChatLimit": "invalid",
            })
            self.assertEqual(cfg["geminiWebWindowMode"], "minimized")
            self.assertEqual(cfg["geminiWebReuseChatLimit"], "auto")
            self.assertEqual(cfg["geminiWebTimeoutSec"], 0)
            self.assertEqual(runner.build_chrome_pool_config(cfg).idle_reload_s, 0)

    def test_reuse_chat_limits(self) -> None:
        for limit, count in (("1", 1), ("5", 5), ("20", 20), ("auto", 10)):
            with self.subTest(limit=limit):
                cfg = save_multi_engine_config(self.state_dir, {"geminiWebReuseChatLimit": limit})
                self.assertEqual(cfg["geminiWebReuseChatLimit"], limit)
                pool = ChromeTabPool()
                for _ in range(count):
                    self.assertEqual(pool.decide_new_chat("a", limit, False), limit == "1")
                    pool.record_turn("a", False)
                self.assertTrue(pool.decide_new_chat("a", limit, False))
                self.assertFalse(pool.decide_new_chat("a", limit, True))
                self.assertEqual(pool.decide_new_chat("b", limit, False), limit == "1")

    def test_disabled_even_with_override(self) -> None:
        save_multi_engine_config(self.state_dir, {"geminiWebEnabled": False})
        for override in (False, True):
            with self.assertRaisesRegex(ValueError, "Gemini Web 引擎已在设置中关闭"):
                self.mgr._resolve_params(engine="gemini_web", readonly=True, effort="auto",
                                         model="", explicit_override=override)

    def test_hub_save_updates_live_driver_or_invalidates_it(self) -> None:
        for key, value in (("geminiWebPort", 9333), ("geminiWebProfileDir", "profile"),
                           ("geminiWebChromePath", "browser.exe")):
            drv = GeminiWebDriver()
            with patch.object(runner, "_DRIVER", drv):
                saved = hub_bridge.handle_native_op("multi_engine.config.save", {"config": {
                    "geminiWebMaxTabs": 4, "geminiWebIdleReloadMin": 0,
                }}, self.state_dir)
                self.assertIs(runner._DRIVER, drv)
                self.assertIs(drv.config, drv.pool.config)
                self.assertEqual((drv.config.max_tabs, drv.config.idle_reload_s), (4, 0))
                runner.sync_gemini_web_config({**saved, key: value})
                self.assertIsNone(runner._DRIVER)

    def test_hub_window_ops(self) -> None:
        save_multi_engine_config(self.state_dir, {"geminiWebPort": 9333})
        for suffix, helper in (("show_window", "show_gemini_web_window"),
                               ("restart_chrome", "restart_gemini_web_chrome")):
            op = f"multi_engine.gemini_web.{suffix}"
            self.assertIn(op, hub_bridge.NATIVE_OPS)
            with patch.object(runner, helper, return_value={"ok": True}) as action:
                self.assertEqual(hub_bridge.handle_native_op(op, {}, self.state_dir), {"ok": True})
                action.assert_awaited_once()
                self.assertEqual(action.await_args.args[0]["geminiWebPort"], 9333)

    async def test_restart_clears_driver_on_failure(self) -> None:
        drv = await runner.get_gemini_web_driver()
        with patch.object(runner, "restart_chrome", side_effect=TimeoutError) as restart:
            with self.assertRaises(TimeoutError):
                await runner.restart_gemini_web_chrome({"geminiWebPort": 9333})
            self.assertIs(restart.await_args.args[0], drv.pool)
            self.assertEqual(restart.await_args.args[1].port, 9333)
            self.assertIsNone(runner._DRIVER)

    async def test_web_effort_and_timeout_precedence(self) -> None:
        fake = _FakeDriver()
        for effort, timeout, expected in (("auto", None, 0), ("follow_web", 180, 180), ("high", 45, 45)):
            _, _, resolved, _ = self.mgr._resolve_params(
                engine="gemini_web", readonly=True, effort=effort, model="", explicit_override=False)
            await run_gemini_web_consult(prompt="hello", effort=resolved, timeout_sec=timeout,
                                         config={"geminiWebTimeoutSec": 0}, driver=fake)
            self.assertEqual(fake.calls[-1]["thinking_level"], "high" if effort == "high" else "auto")
            self.assertEqual(fake.calls[-1]["timeout_s"], expected)

    def test_rejects_write_delegate_on_gemini_web(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            self.mgr._resolve_params(
                engine="gemini_web",
                readonly=False,
                effort="low",
                model="",
                explicit_override=True,
            )
        self.assertIn("只读", str(ctx.exception))

    async def test_runner_maps_effort_and_session_reuse(self) -> None:
        fake = _FakeDriver()
        res1 = await run_gemini_web_consult(prompt="hello", effort="xhigh", driver=fake)
        self.assertEqual(res1["status"], "completed")
        self.assertEqual(res1["threadId"], "tab-abc")
        self.assertEqual(res1["assistantText"], "Native Gemini Web reply!")
        self.assertEqual(fake.calls[0]["thinking_level"], "high")
        self.assertTrue(fake.calls[0]["new_chat"])
        self.assertIsNone(fake.calls[0]["tab_id"])

        res2 = await run_gemini_web_consult(
            prompt="follow up", effort="medium", conversation_id="tab-abc", driver=fake
        )
        self.assertEqual(res2["status"], "completed")
        self.assertEqual(fake.calls[1]["thinking_level"], "medium")
        self.assertFalse(fake.calls[1]["new_chat"])
        self.assertEqual(fake.calls[1]["tab_id"], "tab-abc")

    async def test_manager_start_job_consult_and_followup(self) -> None:
        save_multi_engine_config(self.state_dir, {"geminiWebTimeoutSec": 0})
        fake = _FakeDriver()
        with patch(
            "gemini_bridge.gembridge_ext.multi_engine.gemini_web_runner.get_gemini_web_driver",
            new=AsyncMock(return_value=fake),
        ):
            r1 = await self.mgr.start_job(
                project_id="proj",
                project_root=self.project_dir,
                prompt="Review this architecture",
                engine="gemini_web",
                readonly=True,
                effort="low",
                wait_sec=5,
                connection_id="conn-1",
            )
            self.assertEqual(r1["status"], "completed")
            self.assertEqual(fake.calls[0]["timeout_s"], 0)
            self.assertEqual(r1["badge"], "Gemini Web · low")
            self.assertEqual(r1["threadId"], "tab-abc")
            self.assertIn("Native Gemini Web reply!", r1["digest"])

            r2 = await self.mgr.start_job(
                project_id="proj",
                project_root=self.project_dir,
                prompt="Second question",
                engine="gemini_web",
                readonly=True,
                effort="medium",
                conversation_id="tab-abc",
                wait_sec=5,
                connection_id="conn-1",
            )
            self.assertEqual(r2["status"], "completed")
            self.assertFalse(fake.calls[1]["new_chat"])
            self.assertEqual(fake.calls[1]["tab_id"], "tab-abc")

    async def test_manager_propagates_rate_limited_and_cancel(self) -> None:
        rl_driver = _FakeDriver(
            GeminiWebResult(ok=False, text="", status="rate_limited", error="HTTP 429", tab_id="tab-1")
        )
        with patch(
            "gemini_bridge.gembridge_ext.multi_engine.gemini_web_runner.get_gemini_web_driver",
            new=AsyncMock(return_value=rl_driver),
        ):
            r = await self.mgr.start_job(
                project_id="proj",
                project_root=self.project_dir,
                prompt="hi",
                engine="gemini_web",
                readonly=True,
                wait_sec=5,
            )
            self.assertEqual(r["status"], "failed")
            self.assertEqual(r["errorKind"], "rate_limited")

        slow_driver = _FakeDriver(delay=5.0)
        with patch(
            "gemini_bridge.gembridge_ext.multi_engine.gemini_web_runner.get_gemini_web_driver",
            new=AsyncMock(return_value=slow_driver),
        ):
            task = asyncio.create_task(
                self.mgr.start_job(
                    project_id="proj",
                    project_root=self.project_dir,
                    prompt="slow task",
                    engine="gemini_web",
                    readonly=True,
                    wait_sec=10,
                )
            )
            for _ in range(40):
                if slow_driver.calls:
                    break
                await asyncio.sleep(0.05)
            self.assertTrue(slow_driver.calls)
            running_ids = [jid for jid, j in self.mgr._jobs.items() if j["status"] == "running"]
            self.assertEqual(len(running_ids), 1)
            self.mgr.cancel_job(running_ids[0])
            final = await asyncio.wait_for(task, timeout=3.0)
            self.assertEqual(final["status"], "interrupted")
            await self.mgr.close()

    async def test_test_engine_gemini_web_status(self) -> None:
        save_multi_engine_config(self.state_dir, {"geminiWebPort": 9333})
        with patch(
            "gemini_bridge.gembridge_ext.multi_engine.gemini_web_runner.get_cdp_version",
            new=AsyncMock(return_value={"Browser": "Chrome/135.0"}),
        ), patch(
            "gemini_bridge.gembridge_ext.multi_engine.gemini_web_runner.list_gemini_tabs",
            new=AsyncMock(return_value=[{"id": "t1"}]),
        ):
            st = await self.mgr.test_engine("gemini_web")
            self.assertTrue(st["ok"])
            self.assertEqual(st["engine"], "gemini_web")
            self.assertEqual(st["port"], 9333)
            self.assertEqual(st["geminiTabs"], 1)


if __name__ == "__main__":
    unittest.main()
