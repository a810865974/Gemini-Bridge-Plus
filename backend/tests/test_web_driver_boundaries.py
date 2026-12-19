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

    async def test_snapshot_updates_result_with_custom_submit(self):
        cdp = AsyncMock()
        result = gemini.GeminiWebResult(False, "")
        state = {"url": "test", "visibility": "visible", "viewport": "800x600"}
        cdp.eval.return_value = {"state": state}
        with patch.object(gemini, "_submit", AsyncMock()):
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
        with patch.object(gemini, "_detect_mcp_approval_card", return_value={"found": True}) as detect:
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

    async def run_attempt(self, reason, snapshot=None, cancel=None, *, legacy=False):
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
        self.submit = AsyncMock() if legacy else AsyncMock(wraps=gemini._dispatch_submission)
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
            patch.object(gemini, "_submit", self.submit) if legacy else nullcontext(),
            patch.object(gemini, "_detect_mcp_approval_card", AsyncMock(return_value=None))
            if legacy else nullcontext(),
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
                states = [{"count": 1}, {"count": 2}, error]
                with patch.object(gemini, "_state", side_effect=states):
                    result = await self.run_attempt("empty_response", legacy=True)
                self.assertEqual(result.status, status, result.error)
                self.submit.assert_awaited_once()
                self.begin.assert_not_awaited()

    async def test_resubmit_resets_result_and_keeps_diagnostics(self):
        for reason in ("zero_signal_stall", "empty_response"):
            for legacy in (False, True):
                with self.subTest(reason=reason, legacy=legacy):
                    result = await self.run_attempt(reason, {"state": {"count": 2}}, legacy=legacy)
                    self.assertEqual(result.status, "ok", result.error)
                    self.assertEqual(self.submit.await_count, 2)
                    self.assertEqual(self.pool.mark_sent.call_count, 2)
                    first, second = self.attempts
                    self.assertNotEqual(first[0], second[0])
                    expected = [second] if legacy else [first, second]
                    self.assertEqual(self.begin.await_args_list, [call(self.cdp, attempt[0]) for attempt in expected])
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

    async def test_cancel_interrupts_upload_wait(self):
        cancel = asyncio.Event()
        cdp = self.sessions.return_value = AsyncMock()
        cdp.eval.return_value = {"ready": True}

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

    async def test_cancel_while_polling(self):
        cancel = asyncio.Event()
        cdp = self.sessions.return_value = AsyncMock()

        def evaluate(expr, **kwargs):
            if expr.endswith("('stop')"):
                raise copilot.CdpError("stop unavailable")
            if self.driver._submit_prompt.await_count:
                cancel.set()
                return {"generating": True}
            return {"ready": True}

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
        cdp.eval.side_effect = [{"ready": True}, True]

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
            session.eval.side_effect = [{"ready": True}, done, done]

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
