import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from gemini_bridge.gembridge_ext.gemini_web import driver as drv
from gemini_bridge.gembridge_ext.gemini_web.chrome_pool import ChromePoolConfig, ChromeTabPool


class _FakeCDP:
    pass


class TestGeminiWebStallFix(unittest.IsolatedAsyncioTestCase):
    def _make_driver(self, *, stall_s: float = 90.0, no_output_s: float = 150.0) -> drv.GeminiWebDriver:
        cfg = ChromePoolConfig(
            stall_timeout_s=stall_s,
            no_output_stall_s=no_output_s,
            min_send_interval_s=0.0,
        )
        return drv.GeminiWebDriver(ChromeTabPool(cfg), cfg)

    async def test_metadata_only_chunks_do_not_reset_stall_timer_and_record_snapshot(self):
        d = self._make_driver(stall_s=90.0, no_output_s=150.0)
        result = drv.GeminiWebResult(ok=False, text="")
        chunks = [0]
        clock = [1000.0]
        events: list[float] = []

        async def fake_sleep(dt: float):
            clock[0] += 10.0

        async def fake_read_turn(cdp, task_id, summary_only=True):
            if summary_only:
                chunks[0] += 1
            return {
                "found": True,
                "summaryOnly": summary_only,
                "done": False,
                "protocol": "process_session",
                "sawRequest": True,
                "sawActivity": True,
                "chunkCount": chunks[0],
                "textLength": 0,
                "thoughtsLength": 0,
                "diag": None if summary_only else ["wc_get_err:TypeError"],
            }

        async def fake_state(cdp, res):
            return {
                "count": 1,
                "media": 0,
                "generating": True,
                "loading_ui": True,
                "status_hint": "",
                "last_text_len": 0,
                "retry_visible": False,
                "nonempty": False,
            }

        with (
            patch.object(drv, "monotonic", side_effect=lambda: clock[0]),
            patch.object(drv.asyncio, "sleep", side_effect=fake_sleep),
            patch.object(drv, "_read_turn", side_effect=fake_read_turn),
            patch.object(drv, "_state", side_effect=fake_state),
            patch.object(drv, "_detect_mcp_approval_card", new=AsyncMock(return_value=None)),
        ):
            await asyncio.wait_for(
                d._stream(
                    _FakeCDP(),
                    "tid-1",
                    result,
                    baseline=0,
                    download_media=False,
                    cancel_event=None,
                    on_event=events.append,
                ),
                timeout=2.0,
            )

        self.assertEqual(result.status, "stalled")
        self.assertGreaterEqual(chunks[0], 10, "Metadata-only chunks grew but must not keep stall timer alive")
        # Outer watchdog keepalive must stop after 30s when there is zero real output
        self.assertTrue(events, "Expected initial keepalive events during first 30s")
        self.assertLess(max(events) - 1000.0, 30.0, f"Keepalive renewed past 30s with zero output: {events}")
        self.assertTrue(
            any(x.startswith("stall_snap:proto=process_session") and "chunks=" in x for x in result.net_tap_diag),
            f"Expected stall_snap in net_tap_diag, got {result.net_tap_diag}",
        )
        self.assertIn("wc_get_err:TypeError", result.net_tap_diag)

    async def test_failed_mcp_approval_click_does_not_emit_approved_or_reset_stall(self):
        d = self._make_driver(stall_s=90.0, no_output_s=150.0)
        result = drv.GeminiWebResult(ok=False, text="")
        progress_msgs: list[str] = []
        clock = [2000.0]

        async def fake_sleep(dt: float):
            clock[0] += 10.0

        async def fake_read_turn(cdp, task_id, summary_only=True):
            return {
                "found": True,
                "summaryOnly": summary_only,
                "done": False,
                "protocol": "process_session",
                "sawRequest": True,
                "sawActivity": True,
                "chunkCount": 1,
                "textLength": 0,
                "thoughtsLength": 0,
            }

        async def fake_state(cdp, res):
            return {
                "count": 1,
                "media": 0,
                "generating": True,
                "loading_ui": False,
                "status_hint": "",
                "last_text_len": 0,
                "retry_visible": False,
                "nonempty": False,
            }

        with (
            patch.object(drv, "monotonic", side_effect=lambda: clock[0]),
            patch.object(drv.asyncio, "sleep", side_effect=fake_sleep),
            patch.object(drv, "_MCP_APPROVAL_DELAY_MIN_S", 0.0),
            patch.object(drv, "_MCP_APPROVAL_DELAY_MAX_S", 0.0),
            patch.object(drv, "_read_turn", side_effect=fake_read_turn),
            patch.object(drv, "_state", side_effect=fake_state),
            patch.object(
                drv,
                "_detect_mcp_approval_card",
                new=AsyncMock(return_value={"found": True, "fingerprint": "fp-1"}),
            ),
            patch.object(
                drv,
                "_click_mcp_approval_card",
                new=AsyncMock(return_value={"found": True, "cdpClicked": False, "domClicked": False}),
            ),
        ):
            await asyncio.wait_for(
                d._stream(
                    _FakeCDP(),
                    "tid-2",
                    result,
                    baseline=0,
                    download_media=False,
                    cancel_event=None,
                    on_progress=progress_msgs.append,
                ),
                timeout=2.0,
            )

        self.assertEqual(result.status, "stalled")
        self.assertFalse(
            any("已自动允许" in m for m in progress_msgs),
            f"Must not report approved when click failed: {progress_msgs}",
        )


if __name__ == "__main__":
    unittest.main()
