"""Unit tests for CopilotWebDriver model-selector polling and slow-menu resilience."""
from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from gemini_bridge.gembridge_ext.copilot_web.driver import CopilotWebDriver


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


if __name__ == "__main__":
    unittest.main()
