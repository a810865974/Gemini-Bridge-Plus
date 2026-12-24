"""Tests for pre-send trailing punctuation trim and edit-prompt retry flow."""
from __future__ import annotations

from contextlib import asynccontextmanager
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from gemini_bridge.gembridge_ext.gemini_web import dom_scripts as dom
from gemini_bridge.gembridge_ext.gemini_web import driver as drv
from gemini_bridge.gembridge_ext.gemini_web import edit_retry
from gemini_bridge.gembridge_ext.gemini_web.chrome_pool import ChromePoolConfig


class _EditRetryCdp:
    def __init__(
        self,
        *,
        edit_pt: dict | None = None,
        focus_ok: bool = True,
        update_pt: dict | None = None,
        cancel_pt: dict | None = None,
    ) -> None:
        self.edit_pt = edit_pt
        self.focus_ok = focus_ok
        self.update_pt = update_pt
        self.cancel_pt = cancel_pt
        self.sent: list[tuple[str, dict]] = []
        self.evals: list[str] = []

    async def send(self, method: str, params: dict | None = None, **_kw):
        self.sent.append((method, dict(params or {})))
        return {}

    async def eval(self, expr: str, **_kw):
        self.evals.append(expr)
        if expr == dom.EDIT_PROMPT_POINT:
            return self.edit_pt
        if expr == dom.FOCUS_EDIT_PROMPT_END:
            return self.focus_ok
        if expr == dom.UPDATE_PROMPT_POINT:
            return self.update_pt
        if expr == dom.CANCEL_EDIT_PROMPT_POINT:
            return self.cancel_pt
        return None


class TestGeminiWebEditRetry(unittest.IsolatedAsyncioTestCase):
    async def test_trim_trailing_punctuation_before_send(self) -> None:
        cdp = _EditRetryCdp()
        press = AsyncMock()
        self.assertTrue(
            await edit_retry.trim_trailing_punctuation_before_send(cdp, "请审查代码。", press_key_fn=press)
        )
        press.assert_awaited_once_with(cdp, "Backspace", 8, jitter=True)

        # Trailing whitespace/newline after punctuation is also trimmed.
        press.reset_mock()
        self.assertTrue(
            await edit_retry.trim_trailing_punctuation_before_send(cdp, "请审查代码。\n", press_key_fn=press)
        )
        self.assertEqual(press.await_count, 2)

        press.reset_mock()
        for no_trim in ("hello world", "。", " 。", " 。\n", "   "):
            self.assertFalse(
                await edit_retry.trim_trailing_punctuation_before_send(cdp, no_trim, press_key_fn=press)
            )
        press.assert_not_awaited()

    async def test_trim_trailing_punctuation_focuses_verifies_and_falls_back_to_dom_delete(self) -> None:
        bodies = iter(["请审查代码。", "请审查代码。", "请审查代码"])

        class _FallbackCdp(_EditRetryCdp):
            async def eval(self, expr: str, **_kw):
                self.evals.append(expr)
                if expr == dom.DELETE_BACKWARD_IN_EDITOR:
                    return True
                return await super().eval(expr, **_kw)

        cdp = _FallbackCdp()
        press = AsyncMock()
        focus = AsyncMock(return_value=True)
        read_body = AsyncMock(side_effect=lambda: next(bodies))

        self.assertTrue(
            await edit_retry.trim_trailing_punctuation_before_send(
                cdp,
                "请审查代码。",
                press_key_fn=press,
                focus_end_fn=focus,
                read_body_fn=read_body,
            )
        )
        focus.assert_awaited_once_with(cdp)
        press.assert_awaited_once_with(cdp, "Backspace", 8, jitter=True)
        self.assertIn(dom.DELETE_BACKWARD_IN_EDITOR, cdp.evals)

    async def test_trim_trailing_punctuation_fails_closed_on_readback_none_or_focus_loss(self) -> None:
        cdp = _EditRetryCdp()
        press = AsyncMock()
        focus = AsyncMock(return_value=True)
        # 1) read_body_fn returns None before Backspace -> abort without pressing Backspace
        self.assertFalse(
            await edit_retry.trim_trailing_punctuation_before_send(
                cdp, "请审查代码。", press_key_fn=press, focus_end_fn=focus, read_body_fn=AsyncMock(return_value=None),
            )
        )
        press.assert_not_awaited()
        focus.assert_not_awaited()

        # 2) focus_end_fn returns False -> abort without pressing Backspace
        self.assertFalse(
            await edit_retry.trim_trailing_punctuation_before_send(
                cdp, "请审查代码。", press_key_fn=press, focus_end_fn=AsyncMock(return_value=False),
                read_body_fn=AsyncMock(return_value="请审查代码。"),
            )
        )
        press.assert_not_awaited()

        # 3) body_after turns None mid-loop -> stop immediately without DOM fallback
        mid_bodies = iter(["请审查代码。", None])
        self.assertFalse(
            await edit_retry.trim_trailing_punctuation_before_send(
                cdp, "请审查代码。", press_key_fn=press, focus_end_fn=AsyncMock(return_value=True),
                read_body_fn=AsyncMock(side_effect=lambda: next(mid_bodies)),
            )
        )
        press.assert_awaited_once()
        self.assertNotIn(dom.DELETE_BACKWARD_IN_EDITOR, cdp.evals)

        # 4) Editor body has extra trailing newline beyond written_text -> handled by CDP Backspace without DOM fallback
        press.reset_mock()
        nl_bodies = iter(["请审查代码。\n", "请审查代码。", "请审查代码"])
        self.assertTrue(
            await edit_retry.trim_trailing_punctuation_before_send(
                cdp, "请审查代码。", press_key_fn=press, focus_end_fn=AsyncMock(return_value=True),
                read_body_fn=AsyncMock(side_effect=lambda: next(nl_bodies)),
            )
        )
        self.assertEqual(press.await_count, 2)
        self.assertNotIn(dom.DELETE_BACKWARD_IN_EDITOR, cdp.evals)

    async def test_press_key_backspace_uses_raw_key_down_and_delete_backward_command(self) -> None:
        cdp = _EditRetryCdp()
        await drv._press_key(cdp, "Backspace", 8)
        self.assertEqual(len(cdp.sent), 2)
        down_method, down_params = cdp.sent[0]
        up_method, up_params = cdp.sent[1]
        self.assertEqual(down_method, "Input.dispatchKeyEvent")
        self.assertEqual(down_params["type"], "rawKeyDown")
        self.assertEqual(down_params["nativeVirtualKeyCode"], 8)
        self.assertEqual(down_params["commands"], ["deleteBackward"])
        self.assertEqual(up_method, "Input.dispatchKeyEvent")
        self.assertEqual(up_params["type"], "keyUp")

    def test_first_response_times_record_once_reset_and_format(self) -> None:
        from gemini_bridge.gembridge_ext.multi_engine import gemini_web_runner as gwr

        res = drv.GeminiWebResult(ok=True, text="测试通过", elapsed_s=23.4, model_applied="Neon")
        drv._record_first_response_times(res, 100.0, 102.6, has_signal=True, has_text=False)
        drv._record_first_response_times(res, 100.0, 114.2, has_signal=True, has_text=True)
        drv._record_first_response_times(res, 100.0, 120.0, has_signal=True, has_text=True)
        self.assertAlmostEqual(res.first_signal_s or 0.0, 2.6, places=2)
        self.assertAlmostEqual(res.first_text_s or 0.0, 14.2, places=2)

        out = gwr._build_consult_output(
            "gemini_web",
            "Gemini Web",
            {"model": "neon", "effort": "low", "complexity": "light"},
            "hello",
            res,
            status="completed",
            error_kind="",
        )
        self.assertIn("firstSig=2.6s firstText=14.2s elapsed=23.4s", out["rawLog"])
        self.assertEqual(out["geminiWebMeta"]["firstSignalS"], 2.6)
        self.assertEqual(out["geminiWebMeta"]["firstTextS"], 14.2)

        drv._reset_retry_result(res)
        self.assertIsNone(res.first_signal_s)
        self.assertIsNone(res.first_text_s)

    async def test_try_edit_prompt_retry_clicks_edit_inserts_period_and_updates(self) -> None:
        edit_pt = {"x": 100, "y": 50, "width": 36, "height": 36}
        update_pt = {"x": 200, "y": 90, "width": 72, "height": 48}
        cdp = _EditRetryCdp(edit_pt=edit_pt, focus_ok=True, update_pt=update_pt)
        pool = MagicMock()
        result = drv.GeminiWebResult(False, "", status="zero_signal_stall", rid="r1", rcid="rc1")
        submit_state = {"in_progress": False, "submitted": True}
        clicks: list[dict] = []

        async def _fake_click(_cdp, pt, **_kw):
            clicks.append(pt)

        ok, new_tid = await edit_retry.try_edit_prompt_retry(
            cdp,
            pool,
            result,
            cur_task_id="old-tid",
            submit_state=submit_state,
            retry_reason="zero_signal_stall",
            prev_rid="r1",
            prev_rcid="rc1",
            click_fn=_fake_click,
            human_sleep_fn=AsyncMock(),
            check_fn=lambda _x: None,
            reset_retry_result_fn=drv._reset_retry_result,
            clear_turn_fn=AsyncMock(),
            begin_turn_fn=AsyncMock(return_value={"ok": True}),
        )
        self.assertTrue(ok)
        self.assertNotEqual(new_tid, "old-tid")
        self.assertEqual(clicks, [edit_pt, update_pt])
        self.assertIn(("Input.insertText", {"text": "。"}), cdp.sent)
        self.assertTrue(result.zero_signal_retried)
        self.assertTrue(result.zero_signal_fresh)
        self.assertEqual(result.status, "ok")
        self.assertFalse(submit_state["in_progress"])
        pool.check_cooldown.assert_called_once()
        pool.mark_sent.assert_called_once()

    async def test_try_edit_prompt_retry_cancels_when_update_unavailable(self) -> None:
        edit_pt = {"x": 100, "y": 50, "width": 36, "height": 36}
        cancel_pt = {"x": 150, "y": 90, "width": 72, "height": 48}
        cdp = _EditRetryCdp(edit_pt=edit_pt, focus_ok=True, update_pt=None, cancel_pt=cancel_pt)
        pool = MagicMock()
        result = drv.GeminiWebResult(False, "", status="zero_signal_stall")
        submit_state = {"in_progress": False, "submitted": True}
        clicks: list[dict] = []

        async def _fake_click(_cdp, pt, **_kw):
            clicks.append(pt)

        with patch.object(edit_retry.asyncio, "sleep", new=AsyncMock()):
            ok, tid = await edit_retry.try_edit_prompt_retry(
                cdp,
                pool,
                result,
                cur_task_id="old-tid",
                submit_state=submit_state,
                retry_reason="zero_signal_stall",
                click_fn=_fake_click,
                human_sleep_fn=AsyncMock(),
                check_fn=lambda _x: None,
                reset_retry_result_fn=drv._reset_retry_result,
                clear_turn_fn=AsyncMock(),
                begin_turn_fn=AsyncMock(return_value={"ok": True}),
            )
        self.assertFalse(ok)
        self.assertEqual(tid, "old-tid")
        self.assertEqual(clicks, [edit_pt, cancel_pt])
        pool.mark_sent.assert_not_called()

    async def test_zero_signal_stall_prefers_edit_prompt_retry_and_preserves_baseline(self) -> None:
        cdp = _EditRetryCdp(
            edit_pt={"x": 100, "y": 50, "width": 36, "height": 36},
            focus_ok=True,
            update_pt={"x": 200, "y": 90, "width": 72, "height": 48},
        )

        class _Pool:
            send_lock = drv.asyncio.Lock()
            dirty: set[str] = set()

            async def wait_pacing(self):
                return None

            def check_cooldown(self):
                return None

            def mark_sent(self):
                return None

            def is_dirty(self, _tab_id: str) -> bool:
                return False

            def mark_dirty(self, tab_id: str):
                self.dirty.add(tab_id)

            @asynccontextmanager
            async def lease_tab(self, *a, **kw):
                yield drv.TabLease("tab-1", "ws://1", cdp, True, 0.0, 0.0)

        d = drv.GeminiWebDriver(_Pool(), ChromePoolConfig(min_send_interval_s=0.0))
        seen_baselines: list[int] = []

        async def fake_stream(self_drv, _cdp, _tid, res, *a, baseline=0, **kw):
            seen_baselines.append(baseline)
            if len(seen_baselines) == 1:
                res.status = "zero_signal_stall"
            else:
                res.status = "ok"
                res.text = "edited-retry-ok"

        state_seq = iter([
            {"count": 0, "ready": True, "generating": False},
            {"count": 1, "ready": True, "generating": False},
        ])
        mock_prepare = AsyncMock(return_value=None)
        mock_dispatch = AsyncMock()
        with (
            patch.object(drv, "_ready", new=AsyncMock(return_value={"count": 0, "ready": True, "generating": False})),
            patch.object(drv, "_state", new=AsyncMock(side_effect=lambda *a, **kw: next(state_seq))),
            patch.object(drv, "_select_mode_and_level", new=AsyncMock()),
            patch.object(drv, "_prepare_submission", new=mock_prepare),
            patch.object(drv, "_dispatch_submission", new=mock_dispatch),
            patch.object(drv, "_try_stop_generation", new=AsyncMock()) as mock_stop,
            patch.object(drv, "_click", new=AsyncMock()),
            patch.object(drv, "_human_sleep", new=AsyncMock()),
            patch.object(drv, "clear_net_tap_turn", new=AsyncMock()),
            patch.object(drv, "begin_net_tap_turn", new=AsyncMock(return_value={"ok": True})),
            patch.object(drv.GeminiWebDriver, "_stream", fake_stream),
        ):
            r = await d.ask("请检查代码。")

        self.assertTrue(r.ok)
        self.assertEqual(r.text, "edited-retry-ok")
        self.assertTrue(r.zero_signal_retried)
        self.assertEqual(seen_baselines, [0, 0])
        self.assertEqual(mock_prepare.await_count, 1)
        self.assertEqual(mock_dispatch.await_count, 1)
        mock_stop.assert_awaited_once()

    async def test_try_edit_prompt_retry_error_paths_cancel_and_clear_turn(self) -> None:
        edit_pt = {"x": 100, "y": 50, "width": 36, "height": 36}
        update_pt = {"x": 200, "y": 90, "width": 72, "height": 48}
        cancel_pt = {"x": 150, "y": 90, "width": 72, "height": 48}
        clicks: list[dict] = []

        async def _fake_click(_cdp, pt, **_kw):
            clicks.append(pt)

        # 1) focus_ok=False -> cancels edit and returns False
        cdp1 = _EditRetryCdp(edit_pt=edit_pt, focus_ok=False, cancel_pt=cancel_pt)
        with patch.object(edit_retry.asyncio, "sleep", new=AsyncMock()):
            ok1, tid1 = await edit_retry.try_edit_prompt_retry(
                cdp1, MagicMock(), drv.GeminiWebResult(False, ""), cur_task_id="t1",
                submit_state={"in_progress": False}, retry_reason="empty_response",
                click_fn=_fake_click, human_sleep_fn=AsyncMock(), check_fn=lambda _x: None,
                reset_retry_result_fn=drv._reset_retry_result, clear_turn_fn=AsyncMock(),
                begin_turn_fn=AsyncMock(return_value={"ok": True}),
            )
        self.assertFalse(ok1)
        self.assertEqual(tid1, "t1")
        self.assertEqual(clicks, [edit_pt, cancel_pt])

        # 2) Input.insertText raises -> cancels edit and returns False for fallback
        clicks.clear()
        cdp2 = _EditRetryCdp(edit_pt=edit_pt, focus_ok=True, cancel_pt=cancel_pt)

        async def _fail_send(method: str, params: dict | None = None, **_kw):
            if method == "Input.insertText":
                raise drv.CdpError("insert failed")
            return {}

        cdp2.send = _fail_send
        ok2, tid2 = await edit_retry.try_edit_prompt_retry(
            cdp2, MagicMock(), drv.GeminiWebResult(False, ""), cur_task_id="t2",
            submit_state={"in_progress": False}, retry_reason="empty_response",
            click_fn=_fake_click, human_sleep_fn=AsyncMock(), check_fn=lambda _x: None,
            reset_retry_result_fn=drv._reset_retry_result, clear_turn_fn=AsyncMock(),
            begin_turn_fn=AsyncMock(return_value={"ok": True}),
        )
        self.assertFalse(ok2)
        self.assertEqual(tid2, "t2")
        self.assertEqual(clicks, [edit_pt, cancel_pt])

        # 3) Exception after begin_turn_fn -> clears new_task_id and cancels edit
        clicks.clear()
        cdp3 = _EditRetryCdp(edit_pt=edit_pt, focus_ok=True, update_pt=update_pt, cancel_pt=cancel_pt)
        pool3 = MagicMock()
        pool3.check_cooldown.side_effect = drv.CdpError("cooldown")
        clear_mock = AsyncMock()
        with self.assertRaises(drv.CdpError):
            await edit_retry.try_edit_prompt_retry(
                cdp3, pool3, drv.GeminiWebResult(False, ""), cur_task_id="t3",
                submit_state={"in_progress": False}, retry_reason="empty_response",
                click_fn=_fake_click, human_sleep_fn=AsyncMock(), check_fn=lambda _x: None,
                reset_retry_result_fn=drv._reset_retry_result, clear_turn_fn=clear_mock,
                begin_turn_fn=AsyncMock(return_value={"ok": True}),
            )
        self.assertEqual(clear_mock.await_count, 2)
        self.assertEqual(clicks, [edit_pt, cancel_pt])

        # 4) begin_turn_fn itself raises -> still clears new_task_id and cancels edit
        clicks.clear()
        clear_mock2 = AsyncMock()
        with self.assertRaises(drv.CdpError):
            await edit_retry.try_edit_prompt_retry(
                cdp3, MagicMock(), drv.GeminiWebResult(False, ""), cur_task_id="t4",
                submit_state={"in_progress": False}, retry_reason="empty_response",
                click_fn=_fake_click, human_sleep_fn=AsyncMock(), check_fn=lambda _x: None,
                reset_retry_result_fn=drv._reset_retry_result, clear_turn_fn=clear_mock2,
                begin_turn_fn=AsyncMock(side_effect=drv.CdpError("begin failed")),
            )
        self.assertEqual(clear_mock2.await_count, 2)
        self.assertEqual(clicks, [edit_pt, cancel_pt])

        # 5) CancelledError during edit-session sleep -> cancels edit and re-raises
        clicks.clear()
        with self.assertRaises(drv.asyncio.CancelledError):
            await edit_retry.try_edit_prompt_retry(
                cdp3, MagicMock(), drv.GeminiWebResult(False, ""), cur_task_id="t5",
                submit_state={"in_progress": False}, retry_reason="empty_response",
                click_fn=_fake_click, human_sleep_fn=AsyncMock(side_effect=drv.asyncio.CancelledError()),
                check_fn=lambda _x: None, reset_retry_result_fn=drv._reset_retry_result,
                clear_turn_fn=AsyncMock(), begin_turn_fn=AsyncMock(return_value={"ok": True}),
            )
        self.assertEqual(clicks, [edit_pt, cancel_pt])

    async def test_click_redo_button_retry_and_cleanup_on_error(self) -> None:
        retry_pt = {"x": 10, "y": 20, "width": 30, "height": 30}
        confirm_pt = {"x": 40, "y": 50, "width": 60, "height": 30}
        cdp = _EditRetryCdp()
        cdp.eval = AsyncMock(return_value=confirm_pt)
        pool = MagicMock()
        res = drv.GeminiWebResult(False, "", status="empty_response")
        clicks: list[dict] = []

        async def _fake_click(_cdp, pt, **_kw):
            clicks.append(pt)

        new_tid = await edit_retry.click_redo_button_retry(
            cdp, pool, res, retry_pt=retry_pt, cur_task_id="old",
            submit_state={"in_progress": False}, retry_reason="empty_response",
            click_fn=_fake_click, human_sleep_fn=AsyncMock(), check_fn=lambda _x: None,
            reset_retry_result_fn=drv._reset_retry_result, clear_turn_fn=AsyncMock(),
            begin_turn_fn=AsyncMock(return_value={"ok": True}),
        )
        self.assertNotEqual(new_tid, "old")
        self.assertEqual(clicks, [retry_pt, confirm_pt])
        self.assertTrue(res.empty_retried)

        clear_mock = AsyncMock()
        pool_err = MagicMock()
        pool_err.check_cooldown.side_effect = drv.CdpError("cooldown")
        with self.assertRaises(drv.CdpError):
            await edit_retry.click_redo_button_retry(
                cdp, pool_err, res, retry_pt=retry_pt, cur_task_id="old",
                submit_state={"in_progress": False}, retry_reason="empty_response",
                click_fn=_fake_click, human_sleep_fn=AsyncMock(), check_fn=lambda _x: None,
                reset_retry_result_fn=drv._reset_retry_result, clear_turn_fn=clear_mock,
                begin_turn_fn=AsyncMock(return_value={"ok": True}),
            )
        self.assertEqual(clear_mock.await_count, 2)

    async def test_empty_response_edit_prompt_retry_does_not_double_resubmit(self) -> None:
        cdp = _EditRetryCdp(
            edit_pt={"x": 100, "y": 50, "width": 36, "height": 36},
            focus_ok=True,
            update_pt={"x": 200, "y": 90, "width": 72, "height": 48},
        )

        class _Pool:
            send_lock = drv.asyncio.Lock()
            dirty: set[str] = set()

            async def wait_pacing(self):
                return None

            def check_cooldown(self):
                return None

            def mark_sent(self):
                return None

            def is_dirty(self, _tab_id: str) -> bool:
                return False

            def mark_dirty(self, tab_id: str):
                self.dirty.add(tab_id)

            @asynccontextmanager
            async def lease_tab(self, *a, **kw):
                yield drv.TabLease("tab-1", "ws://1", cdp, True, 0.0, 0.0)

        d = drv.GeminiWebDriver(_Pool(), ChromePoolConfig(min_send_interval_s=0.0))
        calls = [0]

        async def fake_stream(self_drv, _cdp, _tid, res, *a, **kw):
            calls[0] += 1
            if calls[0] == 1:
                res.status = "empty_response"
            else:
                res.status = "ok"
                res.text = "empty-edit-recovered"

        mock_prepare = AsyncMock(return_value=None)
        mock_dispatch = AsyncMock()
        with (
            patch.object(drv, "_ready", new=AsyncMock(return_value={"count": 0, "ready": True, "generating": False})),
            patch.object(drv, "_state", new=AsyncMock(return_value={"count": 0, "ready": True, "generating": False})),
            patch.object(drv, "_select_mode_and_level", new=AsyncMock()),
            patch.object(drv, "_prepare_submission", new=mock_prepare),
            patch.object(drv, "_dispatch_submission", new=mock_dispatch),
            patch.object(drv, "_try_stop_generation", new=AsyncMock()),
            patch.object(drv, "_poll_empty_recheck_snapshot", new=AsyncMock(return_value={})),
            patch.object(drv, "_classify_empty_recheck", return_value="retry"),
            patch.object(drv, "_read_turn", new=AsyncMock(return_value={})),
            patch.object(drv, "_click", new=AsyncMock()),
            patch.object(drv, "_human_sleep", new=AsyncMock()),
            patch.object(drv, "_sleep_or_cancel", new=AsyncMock(return_value=False)),
            patch.object(drv, "clear_net_tap_turn", new=AsyncMock()),
            patch.object(drv, "begin_net_tap_turn", new=AsyncMock(return_value={"ok": True})),
            patch.object(drv.GeminiWebDriver, "_stream", fake_stream),
        ):
            r = await d.ask("请检查代码。")

        self.assertTrue(r.ok)
        self.assertEqual(r.text, "empty-edit-recovered")
        self.assertTrue(r.empty_retried)
        self.assertEqual(mock_prepare.await_count, 1)
        self.assertEqual(mock_dispatch.await_count, 1)

    async def test_try_edit_prompt_retry_submits_with_enter_without_clicking_update(self) -> None:
        edit_pt = {"x": 100, "y": 50, "width": 36, "height": 36}
        update_pt = {"x": 200, "y": 90, "width": 72, "height": 48}
        cdp = _EditRetryCdp(edit_pt=edit_pt, focus_ok=True, update_pt=update_pt)
        pool = MagicMock()
        result = drv.GeminiWebResult(False, "", status="zero_signal_stall", rid="r1", rcid="rc1")
        submit_state = {"in_progress": False, "submitted": True}
        clicks: list[dict] = []
        keys: list[tuple[str, int]] = []

        async def _fake_click(_cdp, pt, **_kw):
            clicks.append(pt)

        async def _fake_press(_cdp, key, vk, **_kw):
            keys.append((key, vk))
            cdp.update_pt = None  # Simulate edit box closing on Enter

        with patch.object(edit_retry.asyncio, "sleep", new=AsyncMock()):
            ok, _tid = await edit_retry.try_edit_prompt_retry(
                cdp, pool, result, cur_task_id="old-tid", submit_state=submit_state,
                retry_reason="zero_signal_stall", prev_rid="r1", prev_rcid="rc1",
                click_fn=_fake_click, press_key_fn=_fake_press, human_sleep_fn=AsyncMock(),
                check_fn=lambda _x: None, reset_retry_result_fn=drv._reset_retry_result,
                clear_turn_fn=AsyncMock(), begin_turn_fn=AsyncMock(return_value={"ok": True}),
            )
        self.assertTrue(ok)
        self.assertEqual(keys, [("Enter", 13)])
        self.assertEqual(clicks, [edit_pt])

    async def test_try_edit_prompt_retry_falls_back_to_click_when_enter_keeps_editor_open(self) -> None:
        edit_pt = {"x": 100, "y": 50, "width": 36, "height": 36}
        update_pt = {"x": 200, "y": 90, "width": 72, "height": 48}
        shifted_pt = {"x": 200, "y": 114, "width": 72, "height": 48}
        cdp = _EditRetryCdp(edit_pt=edit_pt, focus_ok=True, update_pt=update_pt)
        pool = MagicMock()
        result = drv.GeminiWebResult(False, "", status="zero_signal_stall")
        submit_state = {"in_progress": False, "submitted": True}
        clicks: list[dict] = []
        poll_count = [0]
        orig_eval = cdp.eval

        async def _eval_with_transient_err(expr: str, **kw):
            if expr == dom.UPDATE_PROMPT_POINT and submit_state["in_progress"]:
                poll_count[0] += 1
                if poll_count[0] == 1:
                    raise RuntimeError("transient cdp timeout")
                return shifted_pt
            return await orig_eval(expr, **kw)

        cdp.eval = _eval_with_transient_err  # type: ignore[method-assign]
        press = AsyncMock()

        async def _fake_click(_cdp, pt, **_kw):
            clicks.append(pt)

        with patch.object(edit_retry.asyncio, "sleep", new=AsyncMock()):
            ok, _tid = await edit_retry.try_edit_prompt_retry(
                cdp, pool, result, cur_task_id="old-tid", submit_state=submit_state,
                retry_reason="zero_signal_stall", click_fn=_fake_click, press_key_fn=press,
                human_sleep_fn=AsyncMock(), check_fn=lambda _x: None,
                reset_retry_result_fn=drv._reset_retry_result, clear_turn_fn=AsyncMock(),
                begin_turn_fn=AsyncMock(return_value={"ok": True}),
            )
        self.assertTrue(ok)
        press.assert_awaited_once_with(cdp, "Enter", 13, jitter=True)
        self.assertEqual(clicks, [edit_pt, shifted_pt])

    async def test_second_attempt_zero_signal_stops_at_same_timeout_without_retrying_again(self) -> None:
        from gemini_bridge.gembridge_ext.gemini_web.chrome_pool import ChromeTabPool

        cfg = ChromePoolConfig(stall_timeout_s=90, no_output_stall_s=180)
        d = drv.GeminiWebDriver(ChromeTabPool(cfg), cfg)
        res = drv.GeminiWebResult(False, "", status="ok", model_applied="Neon", zero_signal_retried=True)
        clock = [1000.0]

        async def _fake_sleep(_dt: float) -> None:
            clock[0] += 10.0

        snap = {
            "turn": {"installed": True, "found": True, "sawRequest": True, "sawActivity": True, "chunkCount": 2},
            "state": {"count": 0, "generating": True, "loading_ui": False, "last_text_len": 0, "status_hint": ""},
            "mcpCard": None,
        }
        cdp = MagicMock()
        cdp.eval = AsyncMock(return_value=snap)
        with (
            patch.object(drv, "monotonic", side_effect=lambda: clock[0]),
            patch.object(drv.asyncio, "sleep", side_effect=_fake_sleep),
        ):
            await d._stream(cdp, "tid-2", res, baseline=0, download_media=False, cancel_event=None)
        self.assertEqual(res.status, "stalled")
        self.assertIn("重试后仍零输出停滞超过 32s", res.error)

    def test_canned_and_tool_unavailable_refusal_detection(self) -> None:
        self.assertTrue(drv._is_canned_refusal("我无法提供这方面的帮助，因为我只是一个语言模型。"))
        self.assertTrue(drv._is_canned_refusal("我只是一个大语言模型，无法完成这个操作。"))
        tool_samples = [
            "当前会话未挂载本地仓库读取或 Git 检索工具（可用工具调用额度为 0），请直接粘贴 diff。",
            "本轮工具调用额度已耗尽（`0 remaining`），无法调用 `git_read` 与 `project_inspect`。",
            "当前会话环境未挂载本地仓库读取工具（无法调用 `git_read`），请贴入源码。",
            "无法完成本次盲审：当前轮次工具调用已达上限（剩余 0 次），未能执行本地 `git_read`。",
        ]
        for sample in tool_samples:
            self.assertFalse(drv._is_canned_refusal(sample))
            self.assertFalse(drv._is_canned_refusal(sample, connector_activated=False))
            self.assertTrue(drv._is_canned_refusal(sample, connector_activated=True))
        for safe in (
            "无 P0/P1/P2，通过。复核了剩余 0 次场景。",
            "**无 P0/P1/P2，通过**，已核验 0 remaining 分支。",
            "## 审查结论\n本次修改修复了剩余 0 次工具调用的判定。",
            "本轮还有 10 remaining 次工具调用额度，已完成检查。",
            "当前轮次工具调用额度已耗尽（剩余 0 次）" + ("正文分析" * 300),
        ):
            self.assertFalse(drv._is_canned_refusal(safe, connector_activated=True), msg=safe[:40])

    async def test_zero_signal_retry_followed_by_tool_unavailable_refusal_marks_refused_and_dirty(self) -> None:
        edit_pt = {"x": 100, "y": 50, "width": 36, "height": 36}
        update_pt = {"x": 200, "y": 90, "width": 72, "height": 48}
        cdp = _EditRetryCdp(edit_pt=edit_pt, focus_ok=True, update_pt=update_pt)
        pool = MagicMock()
        pool.send_lock = MagicMock()
        pool.send_lock.__aenter__ = AsyncMock(return_value=None)
        pool.send_lock.__aexit__ = AsyncMock(return_value=None)
        pool.wait_pacing = AsyncMock()
        lease = MagicMock(cdp=cdp, tab_id="tab-refuse-1")

        @asynccontextmanager
        async def _fake_lease(*_a, **_kw):
            yield lease

        pool.lease_tab = _fake_lease
        d = drv.GeminiWebDriver(pool, ChromePoolConfig(min_send_interval_s=0.0))
        calls = [0]

        async def fake_stream(self_drv, _cdp, _tid, res, *a, **kw):
            calls[0] += 1
            res.connector_activated = True
            if calls[0] == 1:
                res.status = "zero_signal_stall"
            else:
                res.status = "ok"
                res.text = "当前会话未挂载本地仓库读取或 Git 检索工具（可用工具调用额度为 0），无法审阅。"

        with (
            patch.object(drv, "_ready", new=AsyncMock(return_value={"count": 0, "ready": True, "generating": False})),
            patch.object(drv, "_state", new=AsyncMock(return_value={"count": 0, "ready": True, "generating": False})),
            patch.object(drv, "_select_mode_and_level", new=AsyncMock()),
            patch.object(drv, "_prepare_submission", new=AsyncMock(return_value="Gemini Bridge")),
            patch.object(drv, "_dispatch_submission", new=AsyncMock()),
            patch.object(drv, "_try_stop_generation", new=AsyncMock()),
            patch.object(drv, "_click", new=AsyncMock()),
            patch.object(drv, "_press_key", new=AsyncMock()),
            patch.object(drv, "_human_sleep", new=AsyncMock()),
            patch.object(drv, "_sleep_or_cancel", new=AsyncMock(return_value=False)),
            patch.object(drv, "clear_net_tap_turn", new=AsyncMock()),
            patch.object(drv, "begin_net_tap_turn", new=AsyncMock(return_value={"ok": True})),
            patch.object(drv.GeminiWebDriver, "_stream", fake_stream),
        ):
            r = await d.ask("@Gemini Bridge 请盲审代码。")

        self.assertEqual(calls[0], 2)
        self.assertEqual(r.status, "refused")
        self.assertIn("已安全重试 1 次仍被拒答", r.error)
        pool.mark_dirty.assert_called_once_with("tab-refuse-1")


if __name__ == "__main__":
    unittest.main()
