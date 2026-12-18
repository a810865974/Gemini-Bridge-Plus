"""Phase 2 tests. All browser, CDP and clock interactions are simulated."""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from gemini_bridge.gembridge_ext.gemini_web import (
    ChromePoolConfig, ChromeTabPool, GeminiWebDriver, RateLimitedError, chrome_pool, driver,
    GeminiWebResult, classify_gemini_web_complexity, probe_mode_menu, resolve_gemini_web_route,
)
from gemini_bridge.gembridge_ext.multi_engine import gemini_web_runner


class RouteTests(unittest.TestCase):
    def test_complexity_and_defaults(self):
        for size, complexity, model, effort in (
            (299, "light", "hydrogen", "medium"), (300, "standard", "neon", "medium"),
            (1500, "standard", "neon", "medium"), (1501, "heavy", "carbon", "high"),
        ):
            self.assertEqual(resolve_gemini_web_route("  " + "a" * size + "\n"), {
                "complexity": complexity, "model": model, "effort": effort,
            })
        for word in ("审计", "对比权衡", "ROOT Cause", "Proof", "架构"):
            self.assertEqual(classify_gemini_web_complexity(word), "heavy")
        for word in ("盲审", "评审", "code review", "blind review"):
            self.assertEqual(classify_gemini_web_complexity(word), "light")

    def test_independent_overrides(self):
        for alias in ("xhigh", "max", "ULTRA"):
            self.assertEqual(resolve_gemini_web_route(
                "hi", model_policy="4 Hydrogen", effort_policy="low",
                explicit_model=" web_auto ", explicit_effort=alias,
            ), {"complexity": "light", "model": "web_auto", "effort": "high"})
        self.assertEqual(resolve_gemini_web_route(
            "audit", model_policy="web_auto", effort_policy="low", explicit_effort="auto",
        ), {"complexity": "heavy", "model": "web_auto", "effort": "low"})

    @unittest.skipUnless(shutil.which("node"), "Node required for DOM expression test")
    def test_dom_lock_signals(self):
        script = r"""
const getComputedStyle = () => ({visibility:'visible'});
const rows = ['auto','plain','icon','upsell_carbon','aria','disabled'].map(id => ({
    innerText: id === 'auto' ? '自动\n根据需求调整回答' : '代码和复杂工作\n4 Carbon',
    getClientRects: () => [1],
    getAttribute: key => ({'data-test-id':id,'aria-disabled':String(id === 'aria')}[key]),
    matches: selector => (id === 'aria' && selector.includes('[aria-disabled="true"]'))
        || (id === 'disabled' && selector.includes('[disabled]')),
    querySelector: selector => id === 'icon' && selector === 'mat-icon[fonticon="lock"]'
}));
const document = {querySelectorAll:s => s === 'gem-menu-item[role="menuitemradio"]' ? rows : []};
console.log(JSON.stringify(""" + driver._READ_MODELS + "));"
        proc = subprocess.run(["node", "-"], input=script, encoding="utf-8", capture_output=True, timeout=5)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        models = json.loads(proc.stdout)["models"]
        self.assertTrue(models[0]["isWebAuto"])
        self.assertEqual(models[1]["subtitle"], "4 Carbon")
        self.assertEqual([m["locked"] for m in models], [False, False, True, True, True, True])


class LaunchTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_minimized_unless_foreground(self):
        for foreground in (False, True):
            with self.subTest(foreground=foreground), patch.object(
                chrome_pool, "_cdp_available", side_effect=[False, True]
            ), patch.object(chrome_pool.subprocess, "Popen") as popen:
                cfg = ChromePoolConfig(chrome_path="chrome.exe", foreground=foreground)
                await chrome_pool.ensure_chrome_running(cfg)
                self.assertEqual("--start-minimized" in popen.call_args.args[0], not foreground)


class BrowserMock(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 100.0
        self.pool = ChromeTabPool(ChromePoolConfig(max_tabs=1))
        self.cdp = Mock()
        self.cdp.send = AsyncMock(return_value={})
        self.cdp.eval = AsyncMock(side_effect=self.evaluate)
        self.cdp.set_file_input_files = AsyncMock(return_value={"ok": True})
        self.state = dict(ready=True, url=chrome_pool.APP_URL, count=0, nonempty=True)
        self.tabs = [{"id": key, "wsUrl": "ws://" + key} for key in ("a", "b")]
        self.enterContext(patch.object(chrome_pool.subprocess, "Popen", side_effect=AssertionError))
        self.ensure = self.enterContext(patch.object(chrome_pool, "ensure_chrome_running"))
        self.enterContext(patch.object(chrome_pool, "list_gemini_tabs", return_value=self.tabs))
        self.create = self.enterContext(patch.object(chrome_pool, "create_tab", return_value={
            "id": "new", "webSocketDebuggerUrl": "ws://new",
        }))
        self.enterContext(patch.object(self.pool._sessions, "acquire", return_value=self.cdp))
        for module in (driver, chrome_pool):
            self.enterContext(patch.object(module, "monotonic", side_effect=lambda: self.now))
        self.sleep = self.enterContext(patch.object(asyncio, "sleep", side_effect=self.advance))
        self.enterContext(patch.object(driver, "_human_sleep", side_effect=lambda lo, hi: self.advance(lo)))
        self.install = self.enterContext(patch.object(driver, "install_net_tap", return_value={"installed": True}))
        self.begin = self.enterContext(patch.object(driver, "begin_net_tap_turn", return_value={"ok": True}))
        self.read = self.enterContext(patch.object(driver, "read_net_tap_turn", return_value={
            "done": True, "text": "hello", "sawRequest": True,
        }))
        self.clear = self.enterContext(patch.object(driver, "clear_net_tap_turn"))
        self.driver = GeminiWebDriver(self.pool)

    def advance(self, seconds):
        self.now += seconds

    def evaluate(self, script):
        if script == driver._STATE:
            return self.state.copy()
        if "return point(first(" in script:
            return {"x": 10, "y": 20}
        if "return document.activeElement === box" in script:
            return True
        if script == driver._OPEN_MENU:
            return None
        raise AssertionError(script)

    def events(self, method):
        return [c.args[1] for c in self.cdp.send.await_args_list if c.args[0] == method]


class PoolTests(BrowserMock):
    async def test_preferred_capacity_and_release(self):
        async with self.pool.lease_tab("b") as first:
            self.assertTrue(first.reused)
            self.assertEqual(first.tab_id, "b")
            entered = asyncio.Event()

            async def acquire():
                entered.set()
                return await self.pool.acquire_tab("b")

            waiter = asyncio.create_task(acquire())
            await entered.wait()
            self.assertFalse(waiter.done())
            self.create.assert_not_awaited()
        self.advance(8)
        second = await asyncio.wait_for(waiter, 1)
        self.assertEqual(second.idle_seconds, 8)
        await self.pool.release_tab(first)
        self.assertEqual(self.pool.get_status()["busy"], 1)
        await self.pool.release_tab(second)
        self.tabs.clear()
        async with self.pool.lease_tab() as new:
            self.assertFalse(new.reused)
            self.assertEqual(new.ws_url, "ws://new")
            self.create.assert_awaited_once_with(chrome_pool.APP_URL, self.pool.config.port, background=True)

    async def test_pacing_and_cooldown(self):
        await asyncio.gather(self.pool.wait_pacing(), self.pool.wait_pacing())
        self.sleep.assert_awaited_once_with(4.0)
        self.pool.trigger_cooldown("quota")
        with self.assertRaises(RateLimitedError) as caught:
            await self.pool.acquire_tab()
        self.assertEqual(caught.exception.remaining_s, 120)
        self.assertEqual(caught.exception.reason, "quota")
        self.ensure.assert_not_awaited()
        self.advance(120)
        self.assertEqual(self.pool.cooldown_remaining_s(), 0)

    async def test_pacing_rechecks_late_enter(self):
        await self.pool.wait_pacing()

        def late_enter(delay):
            if self.now == 100:
                self.advance(1)
                self.pool.mark_sent()
                delay -= 1
            self.advance(delay)

        self.sleep.side_effect = late_enter
        await self.pool.wait_pacing()
        self.assertEqual(self.now, 105)


class ModeMenuTests(BrowserMock):
    def setUp(self):
        super().setUp()
        self.models = [
            dict(testId=f"id-{i}", title=title, subtitle=sub, label=f"{title} {sub}",
                 selected=i == 1, locked=i == 3, isWebAuto=i == 0)
            for i, (title, sub) in enumerate((
                ("自动", "根据需求调整回答"), ("日常帮助", "4 Hydrogen"),
                ("更深入的分析", "4 Neon"), ("代码和复杂工作", "4 Carbon"),
            ))
        ]
        self.levels = [dict(level=level, label=label, subtitle="", locked=False, selected=i == 1)
                       for i, (level, label) in enumerate((("low", "低"), ("medium", "中"), ("high", "高")))]
        self.picks = []
        self.depth = 0
        self.opens = 0

    def evaluate(self, script):
        if script == driver._OPEN_MENU:
            self.depth = 1
            self.opens += 1
            return {"text": "Hydrogen", "aria": ""}
        if script == driver._READ_MODELS:
            self.assertEqual(self.depth, 1)
            return {"models": self.models, "hasThinkingSubmenu": not self.models[0]["selected"]}
        if script == driver._OPEN_THINKING:
            self.assertEqual(self.depth, 1)
            self.depth = 2
            return True
        if script == driver._READ_LEVELS:
            return self.levels if self.depth == 2 else []
        if script == driver._HAS_OPEN_MODELS:
            return self.depth >= 1
        if "const target = " in script:
            rows = self.models if self.depth == 1 else self.levels
            choice = next(row for row in rows if script == driver._pick_script(row))
            self.assertFalse(choice["locked"])
            self.picks.append(choice["label"])
            for row in rows:
                row["selected"] = row is choice
            self.depth = 0
            return True
        return super().evaluate(script)

    async def test_read_only_probe(self):
        info = await probe_mode_menu(self.cdp)
        self.assertEqual((info["currentMode"], info["currentThinkingLevel"]), ("Hydrogen", "medium"))
        self.assertTrue(info["hasThinkingSubmenu"])
        self.assertEqual((info["models"], info["thinkingLevels"]), (self.models, self.levels))
        self.assertFalse(self.picks)
        self.assertEqual([e["key"] for e in self.events("Input.dispatchKeyEvent")], ["Escape"] * 4)

    async def test_probe_closes_both_menus_on_error(self):
        def fail_levels(script):
            if script == driver._READ_LEVELS:
                raise driver.CdpError("read failed")
            return self.evaluate(script)

        self.cdp.eval.side_effect = fail_levels
        with self.assertRaisesRegex(driver.CdpError, "read failed"):
            await probe_mode_menu(self.cdp)
        self.assertEqual([e["type"] for e in self.events("Input.dispatchKeyEvent")], ["keyDown", "keyUp"] * 2)

    async def test_locked_and_renamed_fallback_and_reopen(self):
        result = await self.driver.ask("architecture audit")
        self.assertTrue(result.ok, result.error)
        self.assertEqual((result.model_applied, result.thinking_level_applied), ("4 Neon", "high"))
        self.assertEqual(self.picks, ["更深入的分析 4 Neon", "高"])
        self.assertIn("4 Carbon 已上锁", result.model_warning)
        self.assertIn("4 Neon", result.model_warning)
        # Switch model (1st open) + open once to verify switch & pick thinking level (2nd open);
        # never reopen a 3rd time after picking the thinking level.
        self.assertEqual(self.opens, 2)
        self.opens = 0
        # When model is already selected (4 Neon) and only thinking level changes, open menu only once.
        result = await self.driver.ask("hi", model="retired", thinking_level="low")
        self.assertEqual((result.model_applied, result.thinking_level_applied), ("4 Neon", "low"))
        self.assertIn("retired", result.model_warning)
        self.assertEqual(self.opens, 1)

    async def test_web_auto_without_thinking(self):
        result = await self.driver.ask("hi", model="web_auto")
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.model_applied, "自动")
        self.assertEqual(result.thinking_level_applied, "")
        self.assertTrue(result.thinking_level_warning)
        self.assertEqual(len(self.events("Input.dispatchKeyEvent")), 2)

    async def test_followup_skip_escalation_and_explicit_choices(self):
        first = await self.driver.ask("hi")
        self.assertTrue(first.ok, first.error)
        skipped = await self.driver.ask("more", tab_id=first.tab_id)
        self.assertTrue(skipped.ok, skipped.error)
        self.assertEqual(self.opens, 1)
        self.assertEqual(skipped.model_applied, "4 Hydrogen")
        harder = await self.driver.ask("a" * 300, tab_id=first.tab_id)
        self.assertEqual(harder.model_applied, "4 Neon")
        forced = await self.driver.ask("hi", tab_id=first.tab_id, model="id-1", thinking_level="low")
        self.assertEqual((forced.model_applied, forced.thinking_level_applied), ("4 Hydrogen", "low"))

    async def test_locked_level_is_not_applied(self):
        self.levels[2]["locked"] = True
        result = GeminiWebResult(False, "")
        await driver._select_mode_and_level(self.cdp, target_model="hydrogen", target_effort="high", result=result)
        self.assertFalse(self.picks)
        self.assertEqual(result.thinking_level_applied, "")
        self.assertTrue(result.thinking_level_warning)


class DriverTests(BrowserMock):
    async def test_stream_upload_new_chat_and_unconfirmed_level(self):
        self.read.side_effect = [
            {"sawRequest": True, "thoughts": "thinking"},
            {"done": True, "text": "answer", "protocol": "process_session", "cid": "c"},
        ]
        result = await self.driver.ask("hello", new_chat=True, files=["sample.txt"], thinking_level="high")
        self.assertTrue(result.ok, result.error)
        self.assertEqual((result.text, result.thoughts, result.cid), ("answer", "thinking", "c"))
        self.assertEqual((result.source, result.protocol), ("net_tap", "process_session"))
        self.assertTrue(result.thinking_level_warning)
        self.assertEqual(result.thinking_level_applied, "")
        self.assertEqual(self.events("Page.navigate"), [{"url": chrome_pool.APP_URL}])
        self.cdp.set_file_input_files.assert_awaited_once()
        self.clear.assert_awaited_once_with(*self.begin.await_args.args)
        self.assertEqual(self.pool.get_status()["busy"], 0)

    async def test_limits_take_precedence_over_completion(self):
        for signal in ({"httpStatus": 429}, {"httpStatus": 403}, {"error": "rate_limited"},
                       {"status": "rate_limited"}, {"rate_limited": True}):
            with self.subTest(signal=signal):
                self.read.return_value = dict(done=True, text="partial", **signal)
                result = await self.driver.ask("once")
                self.assertFalse(result.ok)
                self.assertEqual(result.status, "rate_limited")
                self.assertGreater(self.pool.cooldown_remaining_s(), 0)
                self.assertEqual(self.events("Input.dispatchKeyEvent"), [])
                self.advance(121)

    async def test_login_before_reload(self):
        self.state.update(login=True, ready=False)
        result = await self.driver.ask("hello")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "login_required")
        self.assertFalse(self.events("Page.reload"))
        self.begin.assert_not_awaited()
        self.clear.assert_awaited_once()

    async def test_idle_reload_once(self):
        async with self.pool.lease_tab():
            pass
        self.advance(3601)
        result = await self.driver.ask("hello")
        self.assertTrue(result.ok, result.error)
        self.assertEqual(self.events("Page.reload"), [{"ignoreCache": False}])
        self.install.assert_awaited_once_with(self.cdp)

    async def test_idle_reload_disabled(self):
        self.pool.config.idle_reload_s = 0
        async with self.pool.lease_tab():
            pass
        self.advance(86400)
        result = await self.driver.ask("hello")
        self.assertTrue(result.ok, result.error)
        self.assertFalse(self.events("Page.reload"))

    async def test_runner_counts_only_successful_turns_on_leased_tab(self):
        cfg = {"geminiWebReuseChatLimit": "5"}
        with patch.object(gemini_web_runner, "get_gemini_web_driver", return_value=self.driver):
            for _ in range(4):
                await gemini_web_runner.run_gemini_web_consult(prompt="hello", config=cfg)
            self.read.side_effect = TimeoutError()
            failed = await gemini_web_runner.run_gemini_web_consult(prompt="fail", config=cfg)
            self.assertEqual(failed["status"], "failed")
            self.read.side_effect = None
            await gemini_web_runner.run_gemini_web_consult(prompt="fifth", config=cfg)
            self.assertFalse(self.events("Page.navigate"))
            await gemini_web_runner.run_gemini_web_consult(prompt="sixth", config=cfg)
            self.assertEqual(self.events("Page.navigate"), [{"url": chrome_pool.APP_URL}])

    async def test_never_ready(self):
        self.state.update(ready=False)
        result = await self.driver.ask("hello")
        self.assertEqual(result.status, "timeout")
        self.assertEqual(len(self.events("Page.reload")), 1)
        self.begin.assert_not_awaited()

    async def test_cancel_during_stream(self):
        event = asyncio.Event()

        def cancel(*args):
            event.set()
            return {"sawRequest": True}

        self.read.side_effect = cancel
        result = await self.driver.ask("hello", cancel_event=event)
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "cancelled")
        self.read.assert_awaited_once()
        self.clear.assert_awaited_once()
        self.assertEqual(self.pool.get_status()["busy"], 0)

    async def test_media_and_thought_progress_reset_stall_timer(self):
        def progress(*args):
            self.advance(30)
            self.state.update(count=1, media=1 + int(self.now >= 190))
            return {"sawRequest": True, "thoughts": "a" if self.now < 250 else "ab"}

        self.read.side_effect = progress
        result = await self.driver.ask("image")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "stalled")
        self.assertTrue(240 <= result.elapsed_s < 270, result.elapsed_s)
        self.assertEqual(len(self.events("Input.insertText")), 1)
        self.assertEqual([k["type"] for k in self.events("Input.dispatchKeyEvent")], ["keyDown", "keyUp"])
        self.assertFalse(self.events("Input.dispatchMouseEvent"))
        self.begin.assert_awaited_once()

    async def test_no_output_stall_and_single_enter(self):
        def pending(*args):
            if self.now >= 101:
                self.advance(30)
            return {"sawRequest": False}

        self.read.side_effect = pending
        result = await self.driver.ask("once")
        self.assertEqual(result.status, "stalled")
        self.assertFalse(result.ok)
        self.assertTrue(150 <= result.elapsed_s < 180)
        keys = self.events("Input.dispatchKeyEvent")
        self.assertEqual([k["type"] for k in keys], ["keyDown", "keyUp"])
        self.assertEqual(len(self.events("Input.insertText")), 1)
        mouse = self.events("Input.dispatchMouseEvent")
        self.assertGreaterEqual(len(mouse), 3)
        self.assertEqual([m["type"] for m in mouse[-2:]], ["mousePressed", "mouseReleased"])
        self.assertTrue(all(m["type"] == "mouseMoved" for m in mouse[:-2]))

    async def test_timeout_no_resubmission(self):
        self.read.side_effect = TimeoutError()
        result = await self.driver.ask("once")
        self.assertEqual(result.status, "timeout")
        self.assertFalse(result.ok)
        self.begin.assert_awaited_once()
        self.clear.assert_awaited_once()
        self.assertEqual([k["type"] for k in self.events("Input.dispatchKeyEvent")], ["keyDown", "keyUp"])
        self.assertFalse(self.events("Input.dispatchMouseEvent"))

    def test_no_device_override_or_permission_actions(self):
        for module in (chrome_pool, driver):
            source = Path(module.__file__).read_text(encoding="utf-8").lower()
            for forbidden in ("emulation.setdevicemetricsoverride", "runtime.enable", "page.enable",
                              "always allow", "始终允许"):
                self.assertNotIn(forbidden, source)
