"""Unit tests for CopilotWebDriver model-selector polling and slow-menu resilience."""
from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from gemini_bridge.gembridge_ext.copilot_web.driver import (
    CopilotWebDriver,
    _poll_eval_dict,
    _poll_model_menu,
)


class TestCopilotModelSwitch(unittest.TestCase):
    def test_slow_two_level_dropdown_and_submenu_succeeds_on_first_attempt(self) -> None:
        sent: list[tuple[str, dict]] = []

        class _SlowTwoLevelCdp:
            sub_polls = 0
            target_polls = 0
            sub_clicked = False
            target_clicked = False

            async def send(self, method: str, params: dict, timeout: float = 5.0):
                sent.append((method, params))
                if method == "Input.dispatchMouseEvent" and params.get("type") == "mousePressed":
                    if params.get("x") == 400:
                        self.sub_clicked = True
                    elif params.get("x") == 680:
                        self.target_clicked = True
                return {}

            async def eval(self, expr: str, timeout: float = 5.0):
                if "aria-haspopup" in expr and "fui-MenuItem" in expr:
                    self.sub_polls += 1
                    # Simulate Fluent UI menu taking ~0.6s (4 polls) to render after clicking btn
                    return {"x": 400, "y": 90} if self.sub_polls >= 4 else None
                if "menuitemradio" in expr:
                    if not self.sub_clicked:
                        return None
                    self.target_polls += 1
                    # Simulate submenu taking 3 polls to render after clicking sub
                    return {"x": 680, "y": 220} if self.target_polls >= 3 else None
                if "slice(0, 40)" in expr:
                    return "深度思考" if self.target_clicked else "自动"
                return {"x": 300, "y": 24, "text": "自动"}

        cdp = _SlowTwoLevelCdp()
        drv = CopilotWebDriver(port=9222)
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver._sleep_or_cancel", new=AsyncMock(return_value=False)):
            label = asyncio.run(drv._select_model(cdp, "deep", "自动"))

        self.assertEqual(label, "深度思考")
        self.assertEqual(cdp.sub_polls, 4)
        self.assertEqual(cdp.target_polls, 3)
        presses = [p["x"] for m, p in sent if m == "Input.dispatchMouseEvent" and p["type"] == "mousePressed"]
        # Succeeded on attempt 1: click btn (300) -> click sub (400) -> click target (680)
        self.assertEqual(presses, [300, 400, 680])

    def test_slow_one_level_dropdown_clicks_target_directly(self) -> None:
        sent: list[tuple[str, dict]] = []

        class _SlowOneLevelCdp:
            target_polls = 0
            target_clicked = False

            async def send(self, method: str, params: dict, timeout: float = 5.0):
                sent.append((method, params))
                if method == "Input.dispatchMouseEvent" and params.get("type") == "mousePressed" and params.get("x") == 520:
                    self.target_clicked = True
                return {}

            async def eval(self, expr: str, timeout: float = 5.0):
                if "aria-haspopup" in expr and "fui-MenuItem" in expr:
                    return None
                if "menuitemradio" in expr:
                    self.target_polls += 1
                    return {"x": 520, "y": 160} if self.target_polls >= 4 else None
                if "slice(0, 40)" in expr:
                    return "深度思考" if self.target_clicked else "自动"
                return {"x": 300, "y": 24, "text": "自动"}

        cdp = _SlowOneLevelCdp()
        drv = CopilotWebDriver(port=9222)
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver._sleep_or_cancel", new=AsyncMock(return_value=False)):
            label = asyncio.run(drv._select_model(cdp, "deep", "自动"))

        self.assertEqual(label, "深度思考")
        self.assertEqual(cdp.target_polls, 4)
        presses = [p["x"] for m, p in sent if m == "Input.dispatchMouseEvent" and p["type"] == "mousePressed"]
        self.assertEqual(presses, [300, 520])

    def test_cancel_during_menu_poll_exits_cleanly_with_escape(self) -> None:
        sent: list[tuple[str, dict]] = []
        cancel_ev = asyncio.Event()

        class _CancelCdp:
            evals = 0

            async def send(self, method: str, params: dict, timeout: float = 5.0):
                sent.append((method, params))
                return {}

            async def eval(self, expr: str, timeout: float = 5.0):
                if "aria-haspopup" in expr and "fui-MenuItem" in expr:
                    self.evals += 1
                    if self.evals >= 2:
                        cancel_ev.set()
                    return None
                if "menuitemradio" in expr:
                    return None
                return {"x": 300, "y": 24, "text": "自动"}

        drv = CopilotWebDriver(port=9222)
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver._sleep_or_cancel", new=AsyncMock(return_value=False)):
            label = asyncio.run(drv._select_model(_CancelCdp(), "deep", "自动", cancel_event=cancel_ev))

        self.assertEqual(label, "自动")
        esc_events = [p for m, p in sent if m == "Input.dispatchKeyEvent" and p.get("key") == "Escape"]
        self.assertEqual(len(esc_events), 2)

    def test_poll_helpers_clamp_local_eval_timeout_and_respect_global_deadline(self) -> None:
        timeouts: list[float] = []

        class _SlowTimeoutCdp:
            async def eval(self, expr: str, timeout: float = 5.0):
                timeouts.append(timeout)
                raise TimeoutError

        # Local poll timeout expires while global deadline still has plenty of time -> returns None
        res_dict = asyncio.run(
            _poll_eval_dict(_SlowTimeoutCdp(), "expr", max_wait_s=0.4, deadline=10**12)
        )
        self.assertIsNone(res_dict)
        self.assertEqual(len(timeouts), 1)
        self.assertLessEqual(timeouts[0], 0.45)

        timeouts.clear()
        sub, target = asyncio.run(
            _poll_model_menu(_SlowTimeoutCdp(), "sub", "target", max_wait_s=0.5, deadline=10**12)
        )
        self.assertIsNone(sub)
        self.assertIsNone(target)
        self.assertEqual(len(timeouts), 1)
        self.assertLessEqual(timeouts[0], 0.55)

        # Global deadline already exceeded -> re-raises TimeoutError
        with self.assertRaises(TimeoutError):
            asyncio.run(_poll_eval_dict(_SlowTimeoutCdp(), "expr", max_wait_s=0.4, deadline=0.0))

    def test_wait_response_detects_new_turn_when_virtual_scroll_shrinks_count(self) -> None:
        class _VirtualizedCdp:
            async def eval(self, expr: str, timeout: float = 5.0):
                return {
                    "url": "https://copilot.cloud.microsoft/chat/conversation/1",
                    "login": False,
                    "ready": True,
                    "count": 6,  # Shrunk below baseline_count=8 after virtual scroll unmounts older turns
                    "reply_text": "Round 1 独立盲审完成",
                    "reply_text_omitted": False,
                    "reply_sig": "15:abc",
                    "activity_sig": "10:15:abc",
                    "activity_len": 15,
                    "has_blob_downloads": False,
                    "done_toolbar": True,
                    "has_retry": True,
                    "generating": False,
                    "thinking_text": "已推理 43秒",
                    "model_label": "深度思考",
                }

        drv = CopilotWebDriver(port=9222)
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver._SETTLE_GRACE_S", 0.01), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver._POLL_INTERVAL_S", 0.01):
            st, txt, model_label, _, err = asyncio.run(
                drv._wait_response(
                    _VirtualizedCdp(),
                    baseline_count=8,
                    prev_text="上一轮的回复内容",
                    timeout_s=5.0,
                )
            )
        self.assertEqual(st, "ok")
        self.assertEqual(txt, "Round 1 独立盲审完成")
        self.assertEqual(model_label, "深度思考")
        self.assertEqual(err, "")

    def test_wait_response_fast_fails_retry_button_under_virtual_scroll(self) -> None:
        class _VirtualizedRetryCdp:
            async def eval(self, expr: str, timeout: float = 5.0):
                return {
                    "url": "https://copilot.cloud.microsoft/chat/conversation/1",
                    "login": False,
                    "ready": True,
                    "count": 6,  # Shrunk below baseline_count=8
                    "reply_text": "部分输出后中断",
                    "reply_text_omitted": False,
                    "reply_sig": "7:err",
                    "activity_sig": "5:7:err",
                    "activity_len": 7,
                    "has_blob_downloads": False,
                    "done_toolbar": False,
                    "has_retry": True,
                    "generating": False,
                    "thinking_text": "",
                    "model_label": "深度思考",
                }

        drv = CopilotWebDriver(port=9222)
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver._RETRY_ERROR_GRACE_S", 0.01), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver._POLL_INTERVAL_S", 0.01):
            st, txt, _, _, err = asyncio.run(
                drv._wait_response(
                    _VirtualizedRetryCdp(),
                    baseline_count=8,
                    prev_text="上一轮的回复内容",
                    timeout_s=5.0,
                )
            )
        self.assertEqual(st, "empty_response")
        self.assertEqual(txt, "部分输出后中断")
        self.assertIn("重试按钮", err)

    def test_wait_response_tracks_thinking_progress_under_virtual_scroll(self) -> None:
        progress_seen: list[str] = []
        poll_n = {"n": 0}

        class _VirtualizedThinkingCdp:
            async def eval(self, expr: str, timeout: float = 5.0):
                poll_n["n"] += 1
                if poll_n["n"] <= 2:
                    return {
                        "url": "https://copilot.cloud.microsoft/chat/conversation/1",
                        "login": False,
                        "ready": True,
                        "count": 6,  # Below baseline_count=8 while thinking
                        "reply_text": "",
                        "reply_text_omitted": False,
                        "reply_sig": "0:0",
                        "activity_sig": f"10:{poll_n['n']}:abc",
                        "activity_len": poll_n["n"] * 20,
                        "has_blob_downloads": False,
                        "done_toolbar": False,
                        "has_retry": False,
                        "generating": True,
                        "thinking_text": f"正在思考 {poll_n['n']}秒",
                        "model_label": "深度思考",
                    }
                return {
                    "url": "https://copilot.cloud.microsoft/chat/conversation/1",
                    "login": False,
                    "ready": True,
                    "count": 6,
                    "reply_text": "思考后的完整结论",
                    "reply_text_omitted": False,
                    "reply_sig": "8:done",
                    "activity_sig": "15:8:done",
                    "activity_len": 8,
                    "has_blob_downloads": False,
                    "done_toolbar": True,
                    "has_retry": False,
                    "generating": False,
                    "thinking_text": "已推理 5秒",
                    "model_label": "深度思考",
                }

        drv = CopilotWebDriver(port=9222)
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver._SETTLE_GRACE_S", 0.01), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver._POLL_INTERVAL_S", 0.01):
            st, txt, _, _, _ = asyncio.run(
                drv._wait_response(
                    _VirtualizedThinkingCdp(),
                    baseline_count=8,
                    prev_text="上一轮的回复内容",
                    timeout_s=5.0,
                    on_progress=progress_seen.append,
                )
            )
        self.assertEqual(st, "ok")
        self.assertEqual(txt, "思考后的完整结论")
        self.assertTrue(any("正在思考" in p for p in progress_seen))

    def test_ask_stops_generation_on_timeout_or_stalled(self) -> None:
        stop_calls: list[bool] = []

        class _TimeoutCdp:
            def __init__(self, ws_url: str) -> None:
                self.ws_url = ws_url

            async def connect(self, timeout: float = 8.0) -> None:
                return None

            async def eval(self, expr: str, timeout: float = 5.0):
                if ")('stop')" in expr:
                    stop_calls.append(True)
                    return True
                if ")('retry')" in expr:
                    return False
                return {
                    "url": "https://copilot.cloud.microsoft/chat/1",
                    "login": False,
                    "ready": True,
                    "count": 1,
                    "reply_text": "旧回复",
                    "done_toolbar": True,
                    "generating": False,
                    "model_label": "深度思考",
                }

            async def close(self) -> None:
                return None

        drv = CopilotWebDriver(port=9222)
        fake_tabs = [{"id": "t1", "wsUrl": "ws://127.0.0.1:9222/devtools/page/t1", "url": "https://copilot.cloud.microsoft/chat/1"}]
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver.list_copilot_tabs", new=AsyncMock(return_value=fake_tabs)), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver.CdpSession", _TimeoutCdp), \
             patch.object(CopilotWebDriver, "_submit_prompt", new=AsyncMock(return_value=True)), \
             patch.object(
                 CopilotWebDriver, "_wait_response",
                 new=AsyncMock(return_value=("stalled", "", "深度思考", "https://copilot.cloud.microsoft/chat/1", "stalled")),
             ):
            res = asyncio.run(drv.ask("hello", timeout_s=30.0))
        self.assertEqual(res.status, "stalled")
        self.assertEqual(len(stop_calls), 1)


if __name__ == "__main__":
    unittest.main()
