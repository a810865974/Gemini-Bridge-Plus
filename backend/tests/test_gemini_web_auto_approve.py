"""Unit tests for Gemini Web MCP approval card auto-click & settings plumbing."""
from __future__ import annotations

import asyncio
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from gemini_bridge.gembridge_ext.gemini_web import (
    NET_TAP_VERSION,
    ChromePoolConfig,
    GeminiWebDriver,
    GeminiWebResult,
    driver as gw_driver,
)
from gemini_bridge.gembridge_ext.gemini_web.cdp_client import CdpError
from gemini_bridge.gembridge_ext.multi_engine import gemini_web_runner as runner
from gemini_bridge.gembridge_ext.multi_engine.config import (
    get_multi_engine_config,
    save_multi_engine_config,
)


class _FakeClock:
    def __init__(self, times: list[float]) -> None:
        self._times = list(times)
        self._idx = 0

    def __call__(self) -> float:
        val = self._times[min(self._idx, len(self._times) - 1)]
        if self._idx < len(self._times) - 1:
            self._idx += 1
        return val


class TestGeminiWebAutoApproveMcp(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._tmp.name) / "state"
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_config_default_roundtrip_and_pool_propagation(self) -> None:
        cfg = get_multi_engine_config(self.state_dir, include_env=False)
        self.assertTrue(cfg["geminiWebAutoApproveMcp"])
        self.assertTrue(runner.build_chrome_pool_config(cfg).auto_approve_mcp)

        saved_off = save_multi_engine_config(self.state_dir, {"geminiWebAutoApproveMcp": False})
        self.assertFalse(saved_off["geminiWebAutoApproveMcp"])
        self.assertFalse(runner.build_chrome_pool_config(saved_off).auto_approve_mcp)

        saved_str = save_multi_engine_config(self.state_dir, {"geminiWebAutoApproveMcp": "on"})
        self.assertTrue(saved_str["geminiWebAutoApproveMcp"])

        drv = GeminiWebDriver(config=ChromePoolConfig(auto_approve_mcp=True))
        with patch.dict(runner._DRIVERS, gemini_web=drv):
            runner.sync_gemini_web_config({**saved_str, "geminiWebAutoApproveMcp": False})
            self.assertIs(runner._DRIVERS["gemini_web"], drv)
            self.assertFalse(drv.config.auto_approve_mcp)

    def test_js_builder_contains_three_element_guards_and_priority(self) -> None:
        js_detect = gw_driver._mcp_approval_card_js(include_last=True, action="detect")
        self.assertIn("Gemini\\s*Bridge|ArcPilot", js_detect)
        self.assertIn("始终允许", js_detect)
        self.assertIn("仅允许一次", js_detect)
        self.assertIn("拒绝|不允许|deny|decline|reject", js_detect)
        self.assertIn(".markdown, message-content", js_detect)
        self.assertIn("shadowRoot", js_detect)
        self.assertIn("const action = 'detect';", js_detect)
        # Always-allow must be prioritized over allow-once
        self.assertLess(js_detect.index("const alwaysBtn"), js_detect.index("const onceBtn"))
        self.assertIn("const targetBtn = alwaysBtn || onceBtn;", js_detect)

    async def test_click_helper_attempt1_cdp_and_attempt2_dom_fallback(self) -> None:
        cdp = AsyncMock()
        cdp.eval = AsyncMock(
            side_effect=[
                {
                    "found": True,
                    "fingerprint": "Gemini Bridge read_file",
                    "choice": "always_allow",
                    "buttonText": "始终允许",
                    "point": {"x": 120.0, "y": 240.0, "width": 80.0, "height": 32.0},
                    "domClicked": False,
                },
                {
                    "found": True,
                    "fingerprint": "Gemini Bridge read_file",
                    "choice": "allow_once",
                    "buttonText": "允许",
                    "point": {"x": 120.0, "y": 240.0, "width": 80.0, "height": 32.0},
                    "domClicked": True,
                },
            ]
        )
        with patch.object(gw_driver, "_click", new=AsyncMock()) as mock_click:
            res1 = await gw_driver._click_mcp_approval_card(
                cdp, include_last=True, expected_fingerprint="Gemini Bridge read_file", use_dom_click=False
            )
            self.assertIsNotNone(res1)
            self.assertFalse(res1["domClicked"])
            self.assertTrue(res1["cdpClicked"])
            self.assertEqual(res1["choice"], "always_allow")
            self.assertIn('const action = "prepare";', cdp.eval.await_args_list[0].args[0])
            mock_click.assert_awaited_once_with(
                cdp,
                {"x": 120.0, "y": 240.0, "width": 80.0, "height": 32.0},
                profile="menu",
            )

            mock_click.reset_mock()
            mock_click.side_effect = CdpError("minimized window")
            res2 = await gw_driver._click_mcp_approval_card(
                cdp, include_last=True, expected_fingerprint="Gemini Bridge read_file", use_dom_click=True
            )
            self.assertIsNotNone(res2)
            self.assertTrue(res2["domClicked"])
            self.assertFalse(res2["cdpClicked"])
            self.assertIn('const action = "dom_click";', cdp.eval.await_args_list[1].args[0])

    async def test_stream_random_delay_cooldown_dom_fallback_and_3_attempt_cap(self) -> None:
        self.assertEqual(gw_driver._MCP_APPROVAL_DELAY_MIN_S, 1.0)
        self.assertEqual(gw_driver._MCP_APPROVAL_DELAY_MAX_S, 2.0)
        drv = GeminiWebDriver(config=ChromePoolConfig(auto_approve_mcp=True, stall_timeout_s=90.0))
        result = GeminiWebResult(False, "")
        card = {
            "found": True,
            "fingerprint": "Gemini Bridge wants to run search_files",
            "choice": "always_allow",
            "buttonText": "始终允许",
        }
        # Clock calls: initial changed (0.0), then one `now = monotonic()` per iteration:
        # iter1: 0.0 (first seen -> sample 1.7s random delay, wait, no click)
        # iter2: 1.5 (<1.7s sampled delay -> no click)
        # iter3: 1.7 (>=1.7s -> click #1, use_dom_click=False)
        # iter4: 2.7 (<2.0s cooldown -> no click)
        # iter5: 3.7 (>=2.0s -> click #2, use_dom_click=True)
        # iter6: 5.7 (>=2.0s -> click #3, use_dom_click=True)
        # iter7: 8.0 (attempts==3 -> cap reached, no click)
        # iter8: 8.5 (done with text)
        clock = _FakeClock([0.0, 0.0, 1.5, 1.7, 2.7, 3.7, 5.7, 8.0, 8.5])
        turns = [
            {"chunkCount": 0, "done": False, "sawRequest": True},
            {"chunkCount": 0, "done": False, "sawRequest": True},
            {"chunkCount": 0, "done": False, "sawRequest": True},
            {"chunkCount": 0, "done": False, "sawRequest": True},
            {"chunkCount": 0, "done": False, "sawRequest": True},
            {"chunkCount": 0, "done": False, "sawRequest": True},
            {"chunkCount": 0, "done": False, "sawRequest": True},
            {"chunkCount": 1, "done": True, "text": "Tool completed", "textLength": 14},
        ]
        states = [{"count": 1, "generating": False, "loading_ui": False, "last_text_len": 0, "nonempty": False}] * 8
        detect_seq = [card, card, card, card, card, card, card, None]

        click_calls: list[dict] = []
        progress_msgs: list[str] = []
        events: list[float] = []

        async def _fake_click_card(cdp, **kwargs):
            click_calls.append(kwargs)
            return {"found": True, "cdpClicked": True, "domClicked": kwargs.get("use_dom_click", False)}

        with (
            patch.object(gw_driver, "monotonic", side_effect=clock),
            patch.object(gw_driver.random, "uniform", return_value=1.7) as mock_uniform,
            patch.object(gw_driver, "_poll_stream_snapshot", return_value=None),
            patch.object(gw_driver, "_read_turn", new=AsyncMock(side_effect=turns)),
            patch.object(gw_driver, "_state", new=AsyncMock(side_effect=states)),
            patch.object(gw_driver, "_detect_mcp_approval_card", new=AsyncMock(side_effect=detect_seq)),
            patch.object(gw_driver, "_click_mcp_approval_card", side_effect=_fake_click_card),
            patch.object(asyncio, "sleep", new=AsyncMock()),
        ):
            await drv._stream(
                AsyncMock(),
                "task-1",
                result,
                baseline=0,
                download_media=False,
                cancel_event=None,
                on_progress=progress_msgs.append,
                on_event=events.append,
            )

        mock_uniform.assert_called_once_with(1.0, 2.0)
        self.assertEqual(result.text, "Tool completed")
        self.assertEqual(len(click_calls), 3)
        self.assertFalse(click_calls[0]["use_dom_click"])
        self.assertTrue(click_calls[1]["use_dom_click"])
        self.assertTrue(click_calls[2]["use_dom_click"])
        self.assertTrue(any("等待确认" in m for m in progress_msgs))
        self.assertEqual(sum("已自动允许 MCP 工具调用" in m for m in progress_msgs), 3)
        self.assertTrue(any("已达上限" in m for m in progress_msgs))
        self.assertGreaterEqual(len(events), 4)

    async def test_stream_disabled_never_clicks_and_blocks_empty_dead(self) -> None:
        drv = GeminiWebDriver(config=ChromePoolConfig(auto_approve_mcp=False, stall_timeout_s=90.0))
        result = GeminiWebResult(False, "")
        card = {
            "found": True,
            "fingerprint": "ArcPilot wants to run read_file",
            "choice": "allow_once",
            "buttonText": "允许",
        }
        # Advance well past _EMPTY_RESPONSE_GRACE_S and 1.5s while card is visible and empty_dead conditions hold
        clock = _FakeClock([0.0, 0.0, 2.0, 6.0, 12.0, 14.0])
        turns = [
            {"chunkCount": 0, "done": True, "end": True, "sawRequest": True},
            {"chunkCount": 0, "done": True, "end": True, "sawRequest": True},
            {"chunkCount": 0, "done": True, "end": True, "sawRequest": True},
            {"chunkCount": 0, "done": True, "end": True, "sawRequest": True},
            {"chunkCount": 1, "done": True, "text": "Manual ok", "textLength": 9},
        ]
        states = [
            {"count": 1, "generating": False, "loading_ui": False, "last_text_len": 0, "retry_visible": True, "nonempty": False}
        ] * 5
        detect_seq = [card, card, card, card, None]
        progress_msgs: list[str] = []

        with (
            patch.object(gw_driver, "monotonic", side_effect=clock),
            patch.object(gw_driver, "_poll_stream_snapshot", return_value=None),
            patch.object(gw_driver, "_read_turn", new=AsyncMock(side_effect=turns)),
            patch.object(gw_driver, "_state", new=AsyncMock(side_effect=states)),
            patch.object(gw_driver, "_detect_mcp_approval_card", new=AsyncMock(side_effect=detect_seq)),
            patch.object(gw_driver, "_click_mcp_approval_card", new=AsyncMock()) as mock_click_card,
            patch.object(asyncio, "sleep", new=AsyncMock()),
        ):
            await drv._stream(
                AsyncMock(),
                "task-2",
                result,
                baseline=0,
                download_media=False,
                cancel_event=None,
                on_progress=progress_msgs.append,
            )

        mock_click_card.assert_not_awaited()
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.text, "Manual ok")
        self.assertTrue(any("手动确认" in m for m in progress_msgs))

    async def test_stream_mcp_card_blocks_early_return_on_done_turn_and_resets_tap(self) -> None:
        drv = GeminiWebDriver(config=ChromePoolConfig(auto_approve_mcp=True, stall_timeout_s=90.0))
        result = GeminiWebResult(False, "")
        card = {
            "found": True,
            "fingerprint": "Gemini Bridge project_inspect",
            "choice": "always_allow",
            "buttonText": "始终允许",
        }
        placeholder = "http://googleusercontent.com/action_card_content/7fe39d65-e21b-4e33-bf19-2f33021ac757"
        clock = _FakeClock([0.0, 0.0, 1.5, 2.0, 2.5])
        turns = [
            {"chunkCount": 1, "done": True, "end": True, "text": placeholder, "textLength": len(placeholder)},
            {"chunkCount": 1, "done": True, "end": True, "text": placeholder, "textLength": len(placeholder)},
            {"chunkCount": 0, "done": False, "sawRequest": True},
            {"chunkCount": 1, "done": True, "text": "无 P0/P1/P2，通过", "textLength": 13},
        ]
        states = [{"count": 1, "generating": False, "loading_ui": False, "last_text_len": 0, "nonempty": False}] * 4
        detect_seq = [card, card, None, None]

        order: list[str] = []

        async def _fake_begin(*_args, **_kwargs):
            order.append("begin_net_tap_turn")
            return {"ok": True}

        async def _fake_click(*_args, **_kwargs):
            order.append("click_mcp_approval_card")
            return {"found": True, "cdpClicked": True, "domClicked": False}

        with (
            patch.object(gw_driver, "monotonic", side_effect=clock),
            patch.object(gw_driver.random, "uniform", return_value=1.2),
            patch.object(gw_driver, "_poll_stream_snapshot", return_value=None),
            patch.object(gw_driver, "_read_turn", new=AsyncMock(side_effect=turns)),
            patch.object(gw_driver, "_state", new=AsyncMock(side_effect=states)),
            patch.object(gw_driver, "_detect_mcp_approval_card", new=AsyncMock(side_effect=detect_seq)),
            patch.object(gw_driver, "_click_mcp_approval_card", side_effect=_fake_click) as mock_click_card,
            patch.object(gw_driver, "begin_net_tap_turn", side_effect=_fake_begin) as mock_begin,
            patch.object(asyncio, "sleep", new=AsyncMock()),
        ):
            await drv._stream(
                AsyncMock(),
                "task-card-done",
                result,
                baseline=0,
                download_media=False,
                cancel_event=None,
            )

        mock_click_card.assert_awaited_once()
        mock_begin.assert_awaited_once()
        self.assertEqual(order, ["begin_net_tap_turn", "click_mcp_approval_card"])
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.text, "无 P0/P1/P2，通过")

    async def test_stream_manual_mode_resets_done_turn_before_manual_approval(self) -> None:
        drv = GeminiWebDriver(config=ChromePoolConfig(auto_approve_mcp=False, stall_timeout_s=90.0))
        result = GeminiWebResult(False, "")
        card = {
            "found": True,
            "fingerprint": "Gemini Bridge project_inspect",
            "choice": "always_allow",
            "buttonText": "始终允许",
        }
        clock = _FakeClock([0.0, 0.0, 1.5, 2.5, 3.5])
        turns = [
            {"chunkCount": 1, "done": True, "end": True, "text": "我将读取文件", "textLength": 6},
            {"chunkCount": 0, "done": False, "sawRequest": True},
            {"chunkCount": 0, "done": False, "sawRequest": True},
            {"chunkCount": 1, "done": True, "text": "手动批准后的完整回复", "textLength": 10},
        ]
        states = [{"count": 1, "generating": False, "loading_ui": False, "last_text_len": 0, "nonempty": False}] * 4
        detect_seq = [card, card, None, None]

        with (
            patch.object(gw_driver, "monotonic", side_effect=clock),
            patch.object(gw_driver, "_poll_stream_snapshot", return_value=None),
            patch.object(gw_driver, "_read_turn", new=AsyncMock(side_effect=turns)),
            patch.object(gw_driver, "_state", new=AsyncMock(side_effect=states)),
            patch.object(gw_driver, "_detect_mcp_approval_card", new=AsyncMock(side_effect=detect_seq)),
            patch.object(gw_driver, "_click_mcp_approval_card", new=AsyncMock()) as mock_click_card,
            patch.object(gw_driver, "begin_net_tap_turn", new=AsyncMock(return_value={"ok": True})) as mock_begin,
            patch.object(asyncio, "sleep", new=AsyncMock()),
        ):
            await drv._stream(
                AsyncMock(),
                "task-manual-done",
                result,
                baseline=0,
                download_media=False,
                cancel_event=None,
            )

        mock_click_card.assert_not_awaited()
        mock_begin.assert_awaited_once()
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.text, "手动批准后的完整回复")

    def test_net_tap_clean_gemini_text_strips_action_card_placeholder(self) -> None:
        runtime_path = (
            Path(__file__).resolve().parents[1]
            / "gemini_bridge"
            / "gembridge_ext"
            / "gemini_web"
            / "net_tap_runtime.js"
        )
        script = (
            "const fs = require('fs');"
            "const src = fs.readFileSync(process.argv[1], 'utf8');"
            "const factory = eval('(' + src + ')');"
            f"const rt = factory({NET_TAP_VERSION});"
            "const samples = {"
            "  pure: rt.cleanGeminiText('http://googleusercontent.com/action_card_content/7fe39d65-e21b-4e33-bf19-2f33021ac757'),"
            "  mixed: rt.cleanGeminiText('前置\\nhttps://googleusercontent.com/action_card_content/abc-123\\n结论'),"
            "  fenced: rt.cleanGeminiText('```text\\nhttp://googleusercontent.com/action_card_content/keep-me\\n```')"
            "};"
            "console.log(JSON.stringify(samples));"
        )
        proc = subprocess.run(  # noqa: S603
            ["node", "-e", script, str(runtime_path)],  # noqa: S607
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        out = json.loads(proc.stdout)
        self.assertEqual(out["pure"], "")
        self.assertEqual(out["mixed"], "前置\n\n结论")
        self.assertIn("action_card_content/keep-me", out["fenced"])


if __name__ == "__main__":
    unittest.main()
