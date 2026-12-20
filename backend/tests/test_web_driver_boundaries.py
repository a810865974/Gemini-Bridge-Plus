"""CDP retry, cancellation and session ownership boundaries."""

import asyncio
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

from gemini_bridge.gembridge_ext.copilot_web import driver as copilot
from gemini_bridge.gembridge_ext.gemini_web import driver as gemini


class GeminiBoundaries(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(gemini, "is_net_tap_enabled", return_value=True))

    async def test_single_eval_recheck(self):
        fresh = {"count": 2, "last_text_len": 5}
        valid_turn = {"installed": True, "found": True}
        for snapshot, expected in (
            ({"state": fresh, "domText": "hello"}, "recovered"),
            ({"state": {"generating": True}}, "recovered"),
            ({"state": {"loading_ui": True}}, "recovered"),
            ({"state": {"count": 2, "media": 1}}, "recovered"),
            ({"state": {**fresh, "status_hint": "Searching files"}}, "recovered"),
            ({"state": {"count": 1, "status_hint": "Searching files"}}, "safe_to_retry"),
            ({"state": {"count": 1, "dom_error_ui": True, "generating": True}}, "recovered"),
            ({"state": {**fresh, "dom_error_ui": True, "generating": True}}, "safe_to_retry"),
            ({"state": {}, "mcpCard": {"found": True}}, "recovered"),
            ({"turn": {"textLength": 1}}, "recovered"),
            ({"turn": {"thoughtsLength": 4}}, "recovered"),
            ({"state": fresh, "domText": "Something went wrong"}, "safe_to_retry"),
            ({"state": {**fresh, "status_hint": "Gemini said"}}, "safe_to_retry"),
            ({"turn": {"thoughtsLength": 3}}, "unknown"),
            ({"state": {"count": 1, "media": 1}}, "safe_to_retry"),
            ({"state": {"count": 2, "dom_error_ui": True}, "domText": "error"}, "safe_to_retry"),
            ({"state": {}}, "unknown"),
            ({"state": {"count": None}}, "unknown"),
            ({"state": {"count": True}}, "unknown"),
            ({"state": {"count": "2"}}, "unknown"),
            ({"state": {"count": 2, "media": [1]}}, "safe_to_retry"),
            ({"state": {"count": 2, "media": "abc"}}, "safe_to_retry"),
            ({"state": {"count": 2}, "turn": {"textLength": "abc"}}, "safe_to_retry"),
            ({"state": {"count": 2}, "turn": {"thoughtsLength": [1]}}, "safe_to_retry"),
            ({"state": None, "turn": None}, "unknown"),
            ({"state": None, "turn": {**valid_turn, "textLength": 0, "thoughtsLength": 0}}, "unknown"),
            ({"state": None, "turn": {**valid_turn, "textLength": 12}}, "recovered"),
            ({"state": None, "turn": {"installed": False, "found": False}}, "unknown"),
            ({"state": None, "turn": {"installed": True, "found": False}}, "unknown"),
            ({"state": None, "turn": {"installed": False}}, "unknown"),
        ):
            with self.subTest(snapshot=snapshot):
                cdp = AsyncMock()
                cdp.eval.return_value = snapshot
                data = await gemini._poll_empty_recheck_snapshot(cdp, "task", 1)
                cdp.eval.assert_awaited_once()
                expr = cdp.eval.await_args.args[0]
                for part in (gemini._STATE, gemini._READ_LAST_DOM_TEXT, "summaryOnly: true", "mcpCard"):
                    self.assertIn(part, expr)
                self.assertEqual(gemini._classify_empty_recheck(data, 1, 3), expected)

    async def test_snapshot_updates_result(self):
        cdp = AsyncMock()
        result = gemini.GeminiWebResult(False, "")
        state = {"url": "test", "visibility": "visible", "viewport": "800x600"}
        cdp.eval.return_value = {"state": state}
        await gemini._poll_empty_recheck_snapshot(cdp, "task", 1, result=result)
        cdp.eval.assert_awaited_once()
        self.assertEqual((result.url, result.page_visibility, result.viewport), ("test", "visible", "800x600"))

    async def test_snapshot_propagates_state_errors(self):
        for state, error in (({"login": True}, gemini._LoginRequired), ({"httpStatus": 429}, gemini.RateLimitedError)):
            for fallback in (False, True):
                with self.subTest(state=state, fallback=fallback):
                    cdp = AsyncMock()
                    cdp.eval.return_value = state if fallback else {"state": state}
                    with patch.object(gemini, "is_net_tap_enabled", return_value=not fallback):
                        with self.assertRaises(error):
                            await gemini._poll_empty_recheck_snapshot(
                                cdp, "task", 1, result=gemini.GeminiWebResult(False, ""),
                            )

    async def test_stale_error_allows_card_outside_last_response(self):
        cdp = AsyncMock()
        cdp.eval.side_effect = [{"count": 1, "dom_error_ui": True}, {}]
        with (
            patch.object(gemini, "is_net_tap_enabled", return_value=False),
            patch.object(gemini, "_detect_mcp_approval_card", return_value={"found": True}) as detect,
        ):
            snapshot = await gemini._poll_empty_recheck_snapshot(cdp, "task", 1)
        detect.assert_awaited_once_with(cdp, include_last=False)
        self.assertEqual(gemini._classify_empty_recheck(snapshot, 1, 0), "recovered")

    async def test_fallback_snapshot_invalid_count_classifies_unknown(self):
        for bad_count in ("abc", [1], 2.5, True):
            with self.subTest(bad_count=bad_count):
                cdp = AsyncMock()
                cdp.eval.return_value = {"count": bad_count, "last_text_len": 10}
                with (
                    patch.object(gemini, "is_net_tap_enabled", return_value=False),
                    patch.object(gemini, "_read_turn", AsyncMock(return_value=None)),
                    patch.object(gemini, "_detect_mcp_approval_card", AsyncMock(return_value=None)),
                ):
                    snapshot = await gemini._poll_empty_recheck_snapshot(cdp, "task", 1)
                self.assertEqual(gemini._classify_empty_recheck(snapshot, 1, 0), "unknown")

    async def test_fallback_snapshot_invalid_last_text_len_does_not_crash(self):
        for bad_len in ([1], "abc", True):
            with self.subTest(bad_len=bad_len):
                cdp = AsyncMock()
                cdp.eval.return_value = {"count": 2, "last_text_len": bad_len}
                with (
                    patch.object(gemini, "is_net_tap_enabled", return_value=False),
                    patch.object(gemini, "_read_turn", AsyncMock(return_value=None)),
                    patch.object(gemini, "_detect_mcp_approval_card", AsyncMock(return_value=None)),
                ):
                    snapshot = await gemini._poll_empty_recheck_snapshot(cdp, "task", 1)
                cdp.eval.assert_awaited_once()
                self.assertEqual(gemini._classify_empty_recheck(snapshot, 1, 0), "safe_to_retry")

    async def run_attempt(self, reason, snapshot=None, cancel=None):
        self.cdp = AsyncMock()
        self.pool = Mock(config=SimpleNamespace(window_mode="background"), send_lock=asyncio.Lock())
        self.pool.is_dirty.return_value = False
        self.pool.wait_pacing = AsyncMock()
        self.pool.lease_tab.return_value = nullcontext(SimpleNamespace(tab_id="tab", cdp=self.cdp))
        driver = gemini.GeminiWebDriver(self.pool)
        self.retry_queries = []
        self.attempts = []

        def evaluate(expr, **kwargs):
            if expr == gemini._STATE:
                return {"count": 1, "ready": True}
            if "mcpCard" in expr:
                if isinstance(snapshot, Exception):
                    raise snapshot
                return snapshot
            if "summaryOnly" in expr:
                return {"thoughtsLength": 3}
            if "return point(first('button.send-button" in expr:
                return {"x": 1, "y": 1}
            self.retry_queries.append(expr)
            return None

        self.cdp.eval.side_effect = evaluate

        async def stream(cdp, tid, result, *args, **kwargs):
            self.attempts.append((tid, result.status, result.error, result.text, result.thoughts,
                                  result.rid, result.rcid, result.protocol))
            if len(self.attempts) == 1:
                result.status = reason
                result.error = result.text = result.thoughts = "old"
                result.rid = result.rcid = result.protocol = "old"
                result.zero_signal_fresh = False
                result.net_tap_diag = ["first", "attempt1:kept"]
            else:
                result.text = "done"
                result.net_tap_diag = ["second"]

        def delay(*args):
            if cancel is not None:
                asyncio.get_running_loop().call_soon(cancel.set)
                return 10
            return 0

        driver._stream = stream
        self.submit = AsyncMock(wraps=gemini._dispatch_submission)
        self.begin = AsyncMock(return_value={"ok": True})
        with (
            patch.multiple(
                gemini, _ready=AsyncMock(), _select_mode_and_level=AsyncMock(),
                _prepare_submission=AsyncMock(return_value=None), _dispatch_submission=self.submit,
                _click=AsyncMock(),
                _try_stop_generation=AsyncMock(), clear_net_tap_turn=AsyncMock(),
                begin_net_tap_turn=self.begin,
            ),
            patch.object(gemini.random, "uniform", side_effect=delay),
        ):
            return await driver.ask("hello", complexity="standard", cancel_event=cancel)

    async def test_unknown_skips_button_and_resubmit(self):
        for snapshot in (None, gemini.CdpError("disconnected"), {"turn": {"installed": True, "found": False}}):
            with self.subTest(snapshot=snapshot):
                result = await self.run_attempt("empty_response", snapshot)
                self.assertEqual(result.status, "empty_response", result.error)
                self.assertIn("empty_recheck:unknown_skip_retry", result.net_tap_diag)
                self.assertFalse(self.retry_queries)
                self.submit.assert_awaited_once()
                self.begin.assert_awaited_once_with(self.cdp, self.attempts[0][0])

    async def test_recovery_keeps_original_turn(self):
        result = await self.run_attempt("empty_response", {"turn": {"thoughtsLength": 4}})
        self.assertEqual((result.status, result.error, result.text), ("ok", "", "done"))
        self.assertEqual(self.attempts[0][0], self.attempts[1][0])
        self.submit.assert_awaited_once()
        self.assertFalse(self.retry_queries)

    async def test_resubmit_state_errors_prevent_second_send(self):
        for error, status in (
            (gemini._LoginRequired("login"), "login_required"),
            (gemini.RateLimitedError(30, "limited"), "rate_limited"),
        ):
            with self.subTest(status=status):
                states = [{"count": 1}, error]
                with patch.object(gemini, "_state", side_effect=states):
                    result = await self.run_attempt("empty_response", {"state": {"count": 2}})
                self.assertEqual(result.status, status, result.error)
                self.submit.assert_awaited_once()
                self.begin.assert_awaited_once_with(self.cdp, self.attempts[0][0])

    async def test_resubmit_resets_result_and_keeps_diagnostics(self):
        for reason in ("zero_signal_stall", "empty_response"):
            with self.subTest(reason=reason):
                result = await self.run_attempt(reason, {"state": {"count": 2}})
                self.assertEqual(result.status, "ok", result.error)
                self.assertEqual(self.submit.await_count, 2)
                self.assertEqual(self.pool.mark_sent.call_count, 2)
                first, second = self.attempts
                self.assertNotEqual(first[0], second[0])
                self.assertEqual(self.begin.await_args_list, [call(self.cdp, attempt[0]) for attempt in self.attempts])
                self.assertEqual(second[1:], ("ok", "", "", "", "", "", ""))
                self.assertEqual(result.zero_signal_fresh, reason == "zero_signal_stall")
                self.assertEqual(result.zero_signal_retried, reason == "zero_signal_stall")
                self.assertEqual(result.empty_retried, reason == "empty_response")
                self.assertEqual(result.net_tap_diag, ["attempt1:first", "attempt1:kept", "second"])

    async def test_cancel_during_backoff(self):
        result = await self.run_attempt("empty_response", cancel=asyncio.Event())
        self.assertEqual(result.status, "cancelled", result.error)
        self.submit.assert_awaited_once()
        self.begin.assert_awaited_once_with(self.cdp, self.attempts[0][0])
        self.assertFalse(self.retry_queries)

    async def test_snapshot_js_deduplicates_mcp_approval_card_detector(self):
        cdp = AsyncMock()
        cdp.eval.return_value = {"state": {"count": 1}, "turn": {"installed": True, "found": True}}
        await gemini._poll_stream_snapshot(cdp, "task", 1)
        stream_expr = cdp.eval.await_args.args[0]
        self.assertEqual(stream_expr.count("const PROVIDER_RE ="), 1)
        self.assertEqual(stream_expr.count("const collectButtons ="), 1)
        self.assertIn("const detectCard =", stream_expr)
        self.assertIn("detectCard(fresh)", stream_expr)

        cdp.eval.reset_mock()
        await gemini._poll_empty_recheck_snapshot(cdp, "task", 1)
        recheck_expr = cdp.eval.await_args.args[0]
        self.assertEqual(recheck_expr.count("const PROVIDER_RE ="), 1)
        self.assertEqual(recheck_expr.count("const collectButtons ="), 1)
        self.assertIn("const detectCard =", recheck_expr)
        self.assertIn("detectCard(!!fresh)", recheck_expr)


class CopilotBoundaries(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.driver = copilot.CopilotWebDriver()
        self.driver._acquire_tab = AsyncMock(return_value={"wsUrl": "ws://test", "id": "tab", "url": "test"})
        self.driver._submit_prompt = AsyncMock()
        self.sessions = self.enterContext(patch.object(copilot, "CdpSession"))
        self.enterContext(patch.object(copilot, "_POLL_INTERVAL_S", 0))
        self.enterContext(patch.object(copilot, "_SETTLE_GRACE_S", 0))

    async def test_disconnect_closes_session_and_unlocks(self):
        for method in ("connect", "eval"):
            for error in (copilot.CdpError, ConnectionResetError):
                with self.subTest(method=method, error=error):
                    cdp = self.sessions.return_value = AsyncMock()
                    getattr(cdp, method).side_effect = error("disconnected")
                    with self.assertRaises(error):
                        await self.driver.ask("hello")
                    cdp.close.assert_awaited_once()
                    self.assertFalse(self.driver._lock().locked())

    async def test_cancel_before_lock(self):
        cancel = asyncio.Event()
        cancel.set()
        with patch.object(copilot, "time", wraps=copilot.time) as clock:
            clock.perf_counter.side_effect = [1.0, 1.125]
            async with self.driver._lock():
                async with asyncio.timeout(1):
                    result = await self.driver.ask("hello", cancel_event=cancel)
        self.assertEqual((result.status, result.tab_id, result.elapsed_ms), ("cancelled", "", 125))
        self.driver._acquire_tab.assert_not_awaited()

    async def test_cancel_waiting_for_previous_generation(self):
        cancel = asyncio.Event()
        cdp = self.sessions.return_value = AsyncMock()

        def busy(*args, **kwargs):
            asyncio.get_running_loop().call_soon(cancel.set)
            return {"ready": True, "generating": True}

        cdp.eval.side_effect = busy
        with patch.object(copilot, "time", wraps=copilot.time) as clock:
            clock.perf_counter.side_effect = [1.0, 1.25]
            result = await self.driver.ask("hello", cancel_event=cancel)
        self.assertEqual((result.status, result.tab_id, result.elapsed_ms), ("cancelled", "tab", 250))
        self.driver._submit_prompt.assert_not_awaited()
        cdp.eval.assert_awaited_once()
        cdp.close.assert_awaited_once()
        self.assertFalse(self.driver._lock().locked())

    async def test_model_selection_propagates_cdp_disconnect(self):
        cdp = self.sessions.return_value = AsyncMock()
        cdp.eval.side_effect = [{"ready": True, "model_label": "自动"}, copilot.CdpError("disconnected")]
        with self.assertRaises(copilot.CdpError):
            await self.driver.ask("hello")
        self.driver._submit_prompt.assert_not_awaited()
        cdp.close.assert_awaited_once()
        self.assertFalse(self.driver._lock().locked())

    async def test_deadline_at_model_confirmation_skips_packaging(self):
        cdp = self.sessions.return_value = AsyncMock()
        cdp.eval.return_value = {"ready": True, "model_label": "自动"}
        with patch.object(copilot, "time", wraps=copilot.time) as clock, \
             patch.object(copilot, "build_repo_archive_pdf") as package:
            clock.monotonic.return_value = 10.0

            async def confirm(*args, deadline, **kwargs):
                clock.monotonic.return_value = deadline
                return "深度思考"

            with patch.object(self.driver, "_select_model", side_effect=confirm) as select:
                result = await self.driver.ask("hello", timeout_s=1, attach_repo_root=".")
        self.assertEqual(select.await_args.kwargs["deadline"], 11.0)
        self.assertEqual(result.status, "timeout")
        package.assert_not_called()
        self.driver._submit_prompt.assert_not_awaited()

    async def test_model_deadline_closes_menu_and_skips_packaging(self):
        cdp = self.sessions.return_value = AsyncMock()
        cdp.eval.side_effect = [{"ready": True, "model_label": "自动"}, {"x": 30, "y": 20}]
        with patch.object(copilot, "time", wraps=copilot.time) as clock, \
             patch.object(copilot, "build_repo_archive_pdf") as package:
            clock.monotonic.return_value = 10.0

            async def sleep(delay, cancel_event):
                clock.monotonic.return_value += delay
                return False

            with patch.object(copilot, "_sleep_or_cancel", side_effect=sleep) as wait:
                result = await self.driver.ask("hello", timeout_s=0.25, attach_repo_root=".")
            wait.assert_awaited_once_with(0.25, None)
        self.assertEqual(result.status, "timeout")
        self.assertEqual(cdp.eval.await_count, 2)
        self.assertEqual(cdp.eval.await_args.kwargs["timeout"], 0.25)
        self.assertEqual(cdp.send.await_args.args[1]["key"], "Escape")
        package.assert_not_called()
        self.driver._submit_prompt.assert_not_awaited()
        cdp.close.assert_awaited_once()

    async def test_cancel_interrupts_model_selection_without_retry(self):
        cancel = asyncio.Event()
        cdp = self.sessions.return_value = AsyncMock()
        cdp.eval.side_effect = [{"ready": True, "model_label": "自动"}, {"x": 30, "y": 20}]

        def send(method, params, **kwargs):
            if params.get("type") == "mouseReleased":
                asyncio.get_running_loop().call_soon(cancel.set)

        cdp.send.side_effect = send
        result = await self.driver.ask("hello", cancel_event=cancel)
        self.assertEqual((result.status, result.tab_id, result.error), ("cancelled", "tab", ""))
        self.assertEqual(cdp.eval.await_count, 2)
        escape = [c.args[1]["type"] for c in cdp.send.await_args_list if c.args[1].get("key") == "Escape"]
        self.assertEqual(escape, ["rawKeyDown", "keyUp"])
        self.driver._submit_prompt.assert_not_awaited()
        cdp.close.assert_awaited_once()
        self.assertFalse(self.driver._lock().locked())

    async def test_cancel_interrupts_upload_wait(self):
        cancel = asyncio.Event()
        cdp = self.sessions.return_value = AsyncMock()
        cdp.eval.return_value = {"ready": True, "model_label": "深度思考"}

        def send(method, *args, **kwargs):
            if method == "DOM.setFileInputFiles":
                asyncio.get_running_loop().call_soon(cancel.set)
            return {"root": {"nodeId": 1}, "nodeId": 2}

        cdp.send.side_effect = send
        async with asyncio.timeout(2):
            result = await self.driver.ask("hello", files=[__file__], cancel_event=cancel)
        self.assertEqual((result.status, result.tab_id), ("cancelled", "tab"))
        cdp.eval.assert_awaited_once()
        self.driver._submit_prompt.assert_not_awaited()
        cdp.close.assert_awaited_once()

    async def test_forced_cancel_stops_before_close_even_if_cancelled_again(self):
        cdp = self.sessions.return_value = AsyncMock()
        waiting, stopping, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def evaluate(expr, **kwargs):
            if expr.endswith("('stop')"):
                stopping.set()
                await release.wait()
                return True
            return {"ready": True, "model_label": "深度思考"}

        async def wait_response(*args, **kwargs):
            waiting.set()
            await asyncio.Event().wait()

        cdp.eval.side_effect = evaluate
        self.driver._submit_prompt.return_value = True
        self.driver._wait_response = wait_response
        async with asyncio.timeout(3):
            task = asyncio.create_task(self.driver.ask("hello"))
            await waiting.wait()
            task.cancel()
            await stopping.wait()
            task.cancel()
            await asyncio.sleep(0)
            cdp.close.assert_not_awaited()
            self.assertTrue(self.driver._lock().locked())
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(sum(c.args[0].endswith("('stop')") for c in cdp.eval.await_args_list), 1)
        cdp.close.assert_awaited_once()
        self.assertFalse(self.driver._lock().locked())

    async def test_forced_cancel_before_submission_skips_stop(self):
        cdp = self.sessions.return_value = AsyncMock()
        cdp.eval.return_value = {"ready": True, "model_label": "深度思考"}
        entering = asyncio.Event()

        async def submit(*args, **kwargs):
            entering.set()
            await asyncio.Event().wait()

        self.driver._submit_prompt.side_effect = submit
        async with asyncio.timeout(3):
            task = asyncio.create_task(self.driver.ask("hello"))
            await entering.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertFalse(any(c.args[0].endswith("('stop')") for c in cdp.eval.await_args_list))
        cdp.close.assert_awaited_once()
        self.assertFalse(self.driver._lock().locked())

    async def test_collapsed_activity_heartbeat_prevents_false_stall(self):
        from gemini_bridge.gembridge_ext.copilot_web.driver import CopilotWebDriver

        now = {"t": 100.0}
        step = {"i": 0}
        progress: list[str] = []

        class _ReasoningCdp:
            async def eval(self, expr: str, timeout: float = 5.0):
                step["i"] += 1
                idx = step["i"]
                if idx <= 6:
                    now["t"] += 50.0
                    return {
                        "url": "https://copilot.cloud.microsoft/c/1", "login": False, "ready": True,
                        "count": 2, "reply_text": "正在检查…", "reply_text_omitted": False,
                        "reply_sig": "5:abc", "activity_sig": f"{10 + idx}:{200 * idx}:h{idx}",
                        "activity_len": 200 * idx, "done_toolbar": False, "has_retry": False,
                        "generating": True, "thinking_text": "", "model_label": "深度思考",
                    }
                now["t"] += 2.0
                return {
                    "url": "https://copilot.cloud.microsoft/c/1", "login": False, "ready": True,
                    "count": 2, "reply_text": "无 P0/P1/P2，通过", "reply_text_omitted": False,
                    "reply_sig": "12:done", "activity_sig": "30:2000:done", "activity_len": 2000,
                    "done_toolbar": True, "has_retry": False, "generating": False,
                    "thinking_text": "", "model_label": "深度思考",
                }

        drv = CopilotWebDriver(port=9222, stall_timeout_s=20.0)
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver.time.monotonic", side_effect=lambda: now["t"]), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver._sleep_or_cancel", new=AsyncMock(return_value=False)):
            status, text, _model, _url, err = await drv._wait_response(
                _ReasoningCdp(), baseline_count=1, prev_text="", timeout_s=600.0, on_progress=progress.append,
            )
        self.assertEqual((status, text, err), ("ok", "无 P0/P1/P2，通过", ""))
        self.assertTrue(any("深度推理中" in msg for msg in progress))

    async def test_activity_sig_ignored_when_not_generating_and_progress_error_isolated(self):
        from gemini_bridge.gembridge_ext.copilot_web.driver import CopilotWebDriver

        now = {"t": 100.0}
        step = {"i": 0}

        class _SettleCdp:
            async def eval(self, expr: str, timeout: float = 5.0):
                step["i"] += 1
                idx = step["i"]
                now["t"] += 1.0
                if idx <= 2:
                    return {
                        "url": "https://copilot.cloud.microsoft/c/1", "login": False, "ready": True,
                        "count": 2, "reply_text": "正在检查…", "reply_text_omitted": False,
                        "reply_sig": "5:abc", "activity_sig": f"10:{200 * idx}:gen{idx}",
                        "activity_len": 200 * idx, "done_toolbar": False, "has_retry": False,
                        "generating": True, "thinking_text": "", "model_label": "深度思考",
                    }
                # Not generating anymore; activity_sig keeps mutating (e.g. toolbar hover) but must not reset settle.
                return {
                    "url": "https://copilot.cloud.microsoft/c/1", "login": False, "ready": True,
                    "count": 2, "reply_text": "最终回答", "reply_text_omitted": False,
                    "reply_sig": "4:done", "activity_sig": f"12:{500 + idx}:post{idx}",
                    "activity_len": 500 + idx, "done_toolbar": True, "has_retry": False,
                    "generating": False, "thinking_text": "", "model_label": "深度思考",
                }

        def _boom(_msg: str) -> None:
            raise RuntimeError("progress callback failed")

        drv = CopilotWebDriver(port=9222, stall_timeout_s=20.0)
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver.time.monotonic", side_effect=lambda: now["t"]), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver._sleep_or_cancel", new=AsyncMock(return_value=False)):
            status, text, _model, _url, err = await drv._wait_response(
                _SettleCdp(), baseline_count=1, prev_text="", timeout_s=60.0, on_progress=_boom,
            )
        self.assertEqual((status, text, err), ("ok", "最终回答", ""))
        self.assertLessEqual(step["i"], 6)

    async def test_cancel_coinciding_with_completed_reply_skips_stop(self):
        cancel = asyncio.Event()
        cdp = self.sessions.return_value = AsyncMock()
        cdp.eval.return_value = {"ready": True, "model_label": "深度思考"}

        async def completed(*args, **kwargs):
            cancel.set()
            return "ok", "answer", "", "", ""

        self.driver._wait_response = completed
        result = await self.driver.ask("hello", cancel_event=cancel)
        self.assertEqual(result.status, "cancelled")
        self.assertFalse(any(c.args[0].endswith("('stop')") for c in cdp.eval.await_args_list))
        cdp.close.assert_awaited_once()

    async def test_ready_poll_stops_stale_generation_once(self):
        cdp = self.sessions.return_value = AsyncMock()
        elapsed = 0.0
        stops = []

        async def advance(seconds, event):
            nonlocal elapsed
            elapsed += seconds
            return False

        def evaluate(expr, **kwargs):
            if expr.endswith("('stop')"):
                stops.append(elapsed)
                return True
            return {"ready": True, "generating": elapsed < 3 or not stops, "model_label": "深度思考"}

        cdp.eval.side_effect = evaluate
        self.driver._wait_response = AsyncMock(return_value=("ok", "answer", "", "", ""))
        with patch.object(copilot, "time", wraps=copilot.time) as clock, \
                patch.object(copilot, "_sleep_or_cancel", advance):
            clock.monotonic.side_effect = lambda: elapsed
            result = await self.driver.ask("hello")
        self.assertTrue(result.ok)
        self.assertEqual(len(stops), 1)
        self.assertTrue(2 <= stops[0] < 2.5)
        self.driver._submit_prompt.assert_awaited_once()
        cdp.close.assert_awaited_once()

    async def test_cancel_while_polling(self):
        cancel = asyncio.Event()
        cdp = self.sessions.return_value = AsyncMock()

        def evaluate(expr, **kwargs):
            if expr.endswith("('stop')"):
                raise copilot.CdpError("stop unavailable")
            if self.driver._submit_prompt.await_count:
                cancel.set()
                return {"generating": True}
            return {"ready": True, "model_label": "深度思考"}

        cdp.eval.side_effect = evaluate
        with patch.object(copilot, "time", wraps=copilot.time) as clock:
            clock.perf_counter.side_effect = [1.0, 1.5]
            result = await self.driver.ask("hello", cancel_event=cancel, timeout_s=1)
        self.assertEqual((result.status, result.tab_id, result.elapsed_ms), ("cancelled", "tab", 500))
        self.assertTrue(cdp.eval.await_args.args[0].endswith("('stop')"))
        self.assertEqual(cdp.mock_calls[-1], call.close())
        cdp.close.assert_awaited_once()
        self.assertFalse(self.driver._lock().locked())

    async def test_cancel_before_retry_stops_without_retrying(self):
        cancel = asyncio.Event()
        cdp = self.sessions.return_value = AsyncMock()
        cdp.eval.side_effect = [{"ready": True, "model_label": "深度思考"}, True]

        async def stalled(*args, **kwargs):
            cancel.set()
            return "stalled", "partial", "", "", "stalled"

        self.driver._wait_response = stalled
        result = await self.driver.ask("hello", cancel_event=cancel)
        self.assertEqual((result.status, result.text, result.error), ("cancelled", "partial", ""))
        self.assertFalse(result.retried)
        self.assertEqual(cdp.eval.await_count, 2)
        self.assertTrue(cdp.eval.await_args.args[0].endswith("('stop')"))
        cdp.close.assert_awaited_once()

    async def test_concurrent_calls_serialize_through_close(self):
        entered, release = asyncio.Event(), asyncio.Event()
        first, second = AsyncMock(), AsyncMock()
        self.sessions.side_effect = [first, second]

        async def hold_first():
            entered.set()
            await release.wait()

        first.close.side_effect = hold_first
        for session, text in ((first, "one"), (second, "two")):
            done = {"count": 1, "reply_text": text, "done_toolbar": True}
            session.eval.side_effect = [{"ready": True, "model_label": "深度思考"}, done, done]

        async with asyncio.timeout(3):
            one = asyncio.create_task(self.driver.ask("first"))
            await entered.wait()
            two = asyncio.create_task(self.driver.ask("second"))
            await asyncio.sleep(0)
            try:
                self.driver._acquire_tab.assert_awaited_once()
                second.connect.assert_not_awaited()
            finally:
                release.set()
            results = await asyncio.gather(one, two)
        self.assertEqual([(r.status, r.text) for r in results], [("ok", "one"), ("ok", "two")])
        second.close.assert_awaited_once()
        self.assertFalse(self.driver._lock().locked())

    async def test_generating_without_thinking_text_waits_at_239s_and_stalls_at_240s(self):
        cdp = AsyncMock()
        cdp.eval.side_effect = [
            {"count": 1, "generating": True, "thinking_text": "", "reply_text": ""},
            {"count": 1, "generating": False, "done_toolbar": True, "reply_text": "done"},
            {"count": 1, "generating": False, "done_toolbar": True, "reply_text": "done"},
        ]
        ticks = iter([0.0, 0.0, 239.0, 239.0, 239.0, 240.0, 240.0, 240.0, 240.0, 241.0, 241.0, 241.0, 241.0])
        with patch.object(copilot.time, "monotonic", side_effect=lambda: next(ticks, 242.0)):
            status, text, _, _, err = await self.driver._wait_response(
                cdp, baseline_count=0, prev_text="", timeout_s=300.0,
            )
        self.assertEqual((status, text, err), ("ok", "done", ""))

        cdp_stall = AsyncMock()
        cdp_stall.eval.side_effect = [
            {"count": 1, "generating": True, "thinking_text": "", "reply_text": ""},
        ]
        stall_ticks = iter([0.0, 0.0, 240.0, 240.0])
        with patch.object(copilot.time, "monotonic", side_effect=lambda: next(stall_ticks, 240.0)):
            status, text, _, _, err = await self.driver._wait_response(
                cdp_stall, baseline_count=0, prev_text="", timeout_s=300.0,
            )
        self.assertEqual((status, text), ("stalled", ""))
        self.assertIn("240s", err)

    async def test_not_generating_stalls_at_90s(self):
        cdp = AsyncMock()
        cdp.eval.side_effect = [
            {"count": 1, "generating": False, "thinking_text": "", "reply_text": ""},
        ]
        ticks = iter([0.0, 0.0, 90.0, 90.0])
        with patch.object(copilot.time, "monotonic", side_effect=lambda: next(ticks, 90.0)):
            status, text, _, _, err = await self.driver._wait_response(
                cdp, baseline_count=0, prev_text="", timeout_s=300.0,
            )
        self.assertEqual((status, text), ("stalled", ""))
        self.assertIn("90s", err)

    async def test_adaptive_poll_interval_scales_and_resets(self):
        sleeps: list[float] = []

        async def fake_sleep(seconds: float, _cancel=None) -> bool:
            sleeps.append(round(seconds, 2))
            return False

        cdp = AsyncMock()
        cdp.eval.side_effect = [
            # 1) Waiting for first response -> 0.35s
            {"count": 0, "generating": False, "done_toolbar": False, "reply_text": ""},
            # 2) Text actively changing -> 0.45s
            {"count": 1, "generating": True, "done_toolbar": False, "reply_text": "hello"},
            # 3) Generating, text steady for 5s -> 0.9s
            {"count": 1, "generating": True, "done_toolbar": False, "reply_text": None, "reply_text_omitted": True},
            # 4) Generating, text steady for 20s -> 1.5s
            {"count": 1, "generating": True, "done_toolbar": False, "reply_text": None, "reply_text_omitted": True},
            # 5) Approaching completion (done_toolbar=True, first settle check) -> resets to 0.4s
            {"count": 1, "generating": False, "done_toolbar": True, "reply_text": "hello"},
            # 6) Settled -> returns ok
            {"count": 1, "generating": False, "done_toolbar": True, "reply_text": "hello"},
        ]
        # Monotonic sequence aligned to calls inside _wait_response
        ticks = iter([
            0.0, 0.0,                      # deadline, last_change
            0.5, 0.5, 0.5,                 # poll 1: while, eval_timeout, now (unchanged=0.5 -> 0.35)
            1.0, 1.0, 1.0, 1.0,            # poll 2: while, eval_timeout, last_change=1.0, now=1.0 (changed -> 0.45)
            6.0, 6.0, 6.0,                 # poll 3: while, eval_timeout, now=6.0 (unchanged=5.0 -> 0.9)
            21.0, 21.0, 21.0,              # poll 4: while, eval_timeout, now=21.0 (unchanged=20.0 -> 1.5)
            22.0, 22.0, 22.0, 22.0,        # poll 5: while, eval_timeout, settled_since=22.0, now=22.0 (near_done -> 0.4)
            24.0, 24.0, 24.0,              # poll 6: while, eval_timeout, settled check -> ok
        ])
        with (
            patch.object(copilot, "_POLL_INTERVAL_S", 0.4),
            patch.object(copilot, "_SETTLE_GRACE_S", 1.0),
            patch.object(copilot, "_sleep_or_cancel", side_effect=fake_sleep),
            patch.object(copilot.time, "monotonic", side_effect=lambda: next(ticks, 25.0)),
        ):
            status, text, _, _, err = await self.driver._wait_response(
                cdp, baseline_count=0, prev_text="", timeout_s=300.0,
            )
        self.assertEqual((status, text, err), ("ok", "hello", ""))
        self.assertEqual(sleeps, [0.35, 0.45, 0.9, 1.5, 0.4])

    async def test_prev_len_omission_preserves_last_text(self):
        seen_exprs: list[str] = []
        seen_texts: list[str] = []
        responses = iter([
            {"count": 1, "generating": True, "done_toolbar": False, "reply_text": "hello world", "reply_sig": "11:abcd1234", "reply_text_omitted": False},
            {"count": 1, "generating": True, "done_toolbar": False, "reply_text": None, "reply_sig": "11:abcd1234", "reply_text_omitted": True, "reply_len": 11},
            {"count": 1, "generating": False, "done_toolbar": True, "reply_text": "hello world!", "reply_sig": "12:ef567890", "reply_text_omitted": False},
            {"count": 1, "generating": False, "done_toolbar": True, "reply_text": "hello world!", "reply_sig": "12:ef567890", "reply_text_omitted": False},
        ])

        async def fake_eval(expr, timeout=5.0):
            seen_exprs.append(expr)
            return next(responses)

        cdp = AsyncMock()
        cdp.eval.side_effect = fake_eval
        status, text, _, _, err = await self.driver._wait_response(
            cdp, baseline_count=0, prev_text="", timeout_s=30.0, on_text=seen_texts.append,
        )
        self.assertEqual((status, text, err), ("ok", "hello world!", ""))
        self.assertEqual(seen_texts, ["hello world", "hello world!"])
        self.assertTrue(seen_exprs[0].endswith("(null)"))
        self.assertTrue(seen_exprs[1].endswith('("11:abcd1234")'))
        self.assertTrue(seen_exprs[2].endswith('("11:abcd1234")'))
        self.assertTrue(seen_exprs[3].endswith('("12:ef567890")'))

    async def test_equal_length_text_replacement_refreshes_last_text_and_last_change(self):
        seen_exprs: list[str] = []
        seen_texts: list[str] = []
        responses = iter([
            {"count": 1, "generating": False, "done_toolbar": False, "reply_text": "hello", "reply_sig": "5:aaaa1111", "reply_text_omitted": False},
            {"count": 1, "generating": False, "done_toolbar": False, "reply_text": "world", "reply_sig": "5:bbbb2222", "reply_text_omitted": False},
            {"count": 1, "generating": False, "done_toolbar": False, "reply_text": None, "reply_sig": "5:bbbb2222", "reply_text_omitted": True},
            {"count": 1, "generating": False, "done_toolbar": False, "reply_text": None, "reply_sig": "5:bbbb2222", "reply_text_omitted": True},
            # Forced full refresh reveals actual new progress -> resumes instead of premature stalled
            {"count": 1, "generating": False, "done_toolbar": True, "reply_text": "world-final", "reply_sig": "11:cccc3333", "reply_text_omitted": False},
            {"count": 1, "generating": False, "done_toolbar": True, "reply_text": "world-final", "reply_sig": "11:cccc3333", "reply_text_omitted": False},
        ])

        cur_time = [0.0]
        poll_times = [1.0, 50.0, 139.0, 140.0, 140.5, 141.6]

        async def fake_eval(expr, timeout=5.0):
            idx = len(seen_exprs)
            if idx < len(poll_times):
                cur_time[0] = poll_times[idx]
            seen_exprs.append(expr)
            return next(responses)

        cdp = AsyncMock()
        cdp.eval.side_effect = fake_eval
        with (
            patch.object(copilot, "_SETTLE_GRACE_S", 1.0),
            patch.object(copilot.time, "monotonic", side_effect=lambda: cur_time[0]),
        ):
            status, text, _, _, err = await self.driver._wait_response(
                cdp, baseline_count=0, prev_text="", timeout_s=300.0, on_text=seen_texts.append,
            )
        self.assertEqual((status, text, err), ("ok", "world-final", ""))
        self.assertEqual(seen_texts, ["hello", "world", "world-final"])
        self.assertTrue(seen_exprs[0].endswith("(null)"))
        self.assertTrue(seen_exprs[1].endswith('("5:aaaa1111")'))
        self.assertTrue(seen_exprs[2].endswith('("5:bbbb2222")'))
        self.assertTrue(seen_exprs[3].endswith('("5:bbbb2222")'))
        self.assertTrue(seen_exprs[4].endswith("(null)"))

    async def test_generating_stall_over_240s_with_unchanged_refresh_returns_stalled(self):
        for done_toolbar in (False, True):
            with self.subTest(done_toolbar=done_toolbar):
                seen_exprs: list[str] = []
                responses = iter([
                    {"count": 1, "generating": True, "done_toolbar": done_toolbar, "reply_text": "partial", "reply_sig": "7:11112222", "reply_text_omitted": False},
                    {"count": 1, "generating": True, "done_toolbar": done_toolbar, "reply_text": None, "reply_sig": "7:11112222", "reply_text_omitted": True},
                    # Forced full refresh returns identical text and still generating -> must stall, not loop
                    {"count": 1, "generating": True, "done_toolbar": done_toolbar, "reply_text": "partial", "reply_sig": "7:11112222", "reply_text_omitted": False},
                ])
                cur_time = [0.0]
                poll_times = [1.0, 242.0, 242.1]

                async def fake_eval(expr, timeout=5.0, _seen=seen_exprs, _resp=responses, _ct=cur_time, _pt=poll_times):
                    idx = len(_seen)
                    if idx < len(_pt):
                        _ct[0] = _pt[idx]
                    _seen.append(expr)
                    return next(_resp)

                cdp = AsyncMock()
                cdp.eval.side_effect = fake_eval
                with patch.object(copilot.time, "monotonic", side_effect=lambda _ct=cur_time: _ct[0]):
                    status, text, _, _, err = await self.driver._wait_response(
                        cdp, baseline_count=0, prev_text="", timeout_s=600.0,
                    )
                self.assertEqual(status, "stalled")
                self.assertEqual(text, "partial")
                self.assertIn("240s", err)
                self.assertEqual(len(seen_exprs), 3)
                self.assertTrue(seen_exprs[2].endswith("(null)"))

    async def test_deadline_exhausted_skips_extra_refresh_and_clamps_20ms_budget(self):
        from pathlib import Path

        # 1. When deadline expires after an omitted poll, no extra CDP refresh is issued.
        cdp_exp = AsyncMock()
        eval_timeouts: list[float] = []
        cur_t = [0.0]

        async def fake_eval_exp(expr, timeout=5.0):
            eval_timeouts.append(float(timeout))
            cur_t[0] = 10.0  # exhaust deadline immediately
            return {
                "count": 1, "generating": True, "done_toolbar": False,
                "reply_text": None, "reply_sig": "5:aaaa1111", "reply_text_omitted": True,
            }

        cdp_exp.eval.side_effect = fake_eval_exp
        with patch.object(copilot.time, "monotonic", side_effect=lambda: cur_t[0]):
            status, _, _, _, _ = await self.driver._wait_response(
                cdp_exp, baseline_count=0, prev_text="", timeout_s=10.0,
            )
        self.assertEqual(status, "timeout")
        self.assertEqual(cdp_exp.eval.call_count, 1)

        # 2. With 20ms remaining budget, neither _wait_response nor _upload_files exceeds 0.02s.
        cdp_20ms = AsyncMock()
        t_20ms: list[float] = []

        async def fake_eval_20ms(expr, timeout=5.0):
            t_20ms.append(float(timeout))
            return {"count": 1, "generating": False, "done_toolbar": True, "reply_text": "ok"}

        cdp_20ms.eval.side_effect = fake_eval_20ms
        ticks_20ms = iter([0.0, 0.0, 9.98, 9.98, 9.98, 10.01])
        with (
            patch.object(copilot, "_SETTLE_GRACE_S", 0.0),
            patch.object(copilot.time, "monotonic", side_effect=lambda: next(ticks_20ms, 10.01)),
        ):
            await self.driver._wait_response(cdp_20ms, baseline_count=0, prev_text="", timeout_s=10.0)
        self.assertTrue(t_20ms and all(t <= 0.02 + 1e-6 for t in t_20ms))

        cdp_up = AsyncMock()
        up_timeouts: list[float] = []

        async def fake_send_20ms(method, params=None, timeout=5.0):
            up_timeouts.append(float(timeout))
            if method == "Runtime.evaluate":
                return {"result": {"objectId": "obj-20ms"}}
            return {}

        cdp_up.send.side_effect = fake_send_20ms
        cdp_up.eval.return_value = True
        with (
            patch.object(copilot, "_sleep_or_cancel", AsyncMock(return_value=False)),
            patch.object(copilot.time, "monotonic", return_value=10.0),
        ):
            await self.driver._upload_files(cdp_up, [Path(__file__)], deadline=10.02)
        self.assertTrue(up_timeouts and all(t <= 0.02 + 1e-6 for t in up_timeouts))

    async def test_adaptive_poll_clamps_sleep_near_deadline_and_captures_final_response(self):
        from pathlib import Path

        sleeps: list[float] = []

        async def fake_sleep(seconds: float, _cancel=None) -> bool:
            sleeps.append(round(seconds, 2))
            return False

        cdp = AsyncMock()
        cdp.eval.side_effect = [
            {"count": 1, "generating": True, "done_toolbar": False, "reply_text": ""},
            {"count": 1, "generating": True, "done_toolbar": False, "reply_text": ""},
            {"count": 1, "generating": False, "done_toolbar": True, "reply_text": "late finish", "reply_sig": "11:deadbeef"},
            {"count": 1, "generating": False, "done_toolbar": True, "reply_text": "late finish", "reply_sig": "11:deadbeef"},
        ]
        ticks = iter([
            0.0, 0.0,                      # deadline=30.0, last_change=0.0
            28.5, 28.5, 28.5,              # poll 1: rem=1.5 < 3.0 -> clamp 1.5s poll to 0.35s
            29.8, 29.8, 29.8,              # poll 2: rem=0.2 -> clamp to 0.15s
            29.95, 29.95, 29.95, 29.95, 29.95,  # poll 3: late completion arrives before deadline
            29.96, 29.96, 29.96,           # poll 4: settled -> ok
        ])
        with (
            patch.object(copilot, "_POLL_INTERVAL_S", 0.4),
            patch.object(copilot, "_SETTLE_GRACE_S", 0.0),
            patch.object(copilot, "_sleep_or_cancel", side_effect=fake_sleep),
            patch.object(copilot.time, "monotonic", side_effect=lambda: next(ticks, 29.99)),
        ):
            status, text, _, _, err = await self.driver._wait_response(
                cdp, baseline_count=0, prev_text="", timeout_s=30.0,
            )
        self.assertEqual((status, text, err), ("ok", "late finish", ""))
        self.assertEqual(sleeps, [0.35, 0.15, 0.0])

        # Verify _upload_files clamps CDP timeouts to the remaining deadline budget.
        cdp_up = AsyncMock()
        recorded_timeouts: list[tuple[str, float]] = []

        async def fake_send(method, params=None, timeout=5.0):
            recorded_timeouts.append((method, float(timeout)))
            if method == "Runtime.evaluate":
                return {"result": {"objectId": "obj-1"}}
            return {}

        cdp_up.send.side_effect = fake_send
        cdp_up.eval.return_value = True
        with (
            patch.object(copilot, "_sleep_or_cancel", AsyncMock(return_value=False)),
            patch.object(copilot.time, "monotonic", return_value=10.0),
        ):
            await self.driver._upload_files(cdp_up, [Path(__file__)], deadline=10.5)
        self.assertEqual(
            [m for m, _ in recorded_timeouts],
            ["Runtime.evaluate", "DOM.setFileInputFiles", "Runtime.releaseObject"],
        )
        for method, t_val in recorded_timeouts:
            self.assertLessEqual(t_val, 0.5, msg=f"{method} exceeded deadline budget: {t_val}")

    async def test_upload_files_prefers_object_id_without_full_dom_tree(self):
        from pathlib import Path

        cdp = AsyncMock()
        sent_calls: list[tuple[str, dict]] = []

        async def fake_send(method, params=None, timeout=5.0):
            sent_calls.append((method, dict(params or {})))
            if method == "Runtime.evaluate":
                return {"result": {"type": "object", "subtype": "node", "objectId": "obj-file-1"}}
            return {}

        cdp.send.side_effect = fake_send
        cdp.eval.return_value = True
        with patch.object(copilot, "_sleep_or_cancel", AsyncMock(return_value=False)):
            await self.driver._upload_files(cdp, [Path(__file__)])
        methods = [m for m, _ in sent_calls]
        self.assertNotIn("DOM.getDocument", methods)
        self.assertIn("DOM.setFileInputFiles", methods)
        set_files_params = next(p for m, p in sent_calls if m == "DOM.setFileInputFiles")
        self.assertEqual(set_files_params["objectId"], "obj-file-1")
        self.assertEqual(set_files_params["files"], [str(Path(__file__).resolve())])
        self.assertIn("Runtime.releaseObject", methods)
