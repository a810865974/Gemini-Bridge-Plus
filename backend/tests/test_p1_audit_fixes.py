"""Regression tests for P1 full-repo audit fixes (gemini_web restart race & job_runner replay usage)."""
from __future__ import annotations

import asyncio
import unittest
from unittest.mock import MagicMock, patch

from gemini_bridge.gembridge_ext.multi_engine import gemini_web_runner as gwr
from gemini_bridge.gembridge_ext.multi_engine.usage import TurnUsage


class TestP1AuditFixes(unittest.TestCase):
    def test_restart_gemini_web_chrome_drains_pool_and_blocks_concurrent_get_driver(self) -> None:
        events: list[str] = []
        release_restart = asyncio.Event()

        class _FakePool:
            def __init__(self) -> None:
                self._draining = False
                self._closed = False

            async def drain_and_close(self) -> None:
                events.append("drain_and_close")
                self._draining = True
                self._closed = True

        async def _fake_restart_chrome(pool, cfg):
            events.append("restart_start")
            await release_restart.wait()
            events.append("restart_end")
            return {"ok": True}

        async def _run() -> None:
            loop = asyncio.get_running_loop()
            fake_drv = MagicMock()
            fake_drv.pool = _FakePool()
            with gwr._STATE_LOCK:
                gwr._set_slot_unlocked("gemini_web", fake_drv, loop)
                gwr._RESTARTING_ENGINES.clear()

            with patch.object(gwr, "restart_chrome", side_effect=_fake_restart_chrome):
                restart_task = asyncio.create_task(gwr.restart_gemini_web_chrome(engine="gemini_web"))
                await asyncio.sleep(0.02)
                self.assertIn("drain_and_close", events)
                self.assertIn("restart_start", events)

                # Concurrent get_gemini_web_driver must wait until restart finishes
                get_task = asyncio.create_task(gwr.get_gemini_web_driver(engine="gemini_web"))
                await asyncio.sleep(0.03)
                self.assertFalse(get_task.done())

                release_restart.set()
                res = await restart_task
                self.assertTrue(res["ok"])
                new_drv = await get_task
                self.assertIsNotNone(new_drv)
                self.assertIsNot(new_drv, fake_drv)

            with gwr._STATE_LOCK:
                gwr._set_slot_unlocked("gemini_web", None, None)
                gwr._RESTARTING_ENGINES.clear()

        asyncio.run(_run())
        self.assertEqual(events, ["drain_and_close", "restart_start", "restart_end"])

    def test_retry_readonly_turn_clears_effective_conv_id_preserving_replay_usage(self) -> None:
        from gemini_bridge.gembridge_ext.multi_engine.job_runner import _JobRunState

        runner = object.__new__(_JobRunState)
        runner.eng = "codex"
        runner.effective_conv_id = "old_conv_123"
        runner.prev_sess = {"conversationId": "old_conv_123"}
        runner.usage = TurnUsage("codex", None)
        runner.cumulative = None
        runner.replay_prior_usage = None
        runner.observed_read_meta = {"a.py": {"mtimeNs": 1}}
        runner.cancel_ev = asyncio.Event()
        runner.prompt = "check code"
        runner.job = {"notes": []}
        runner.cfg = {}
        runner.trip_decision = None
        runner.mgr = MagicMock()
        runner.mgr.state = MagicMock()

        async def _fake_run(session_id: str, prompt: str) -> dict:
            if session_id == "old_conv_123":
                raise RuntimeError("resume_failed")
            self.assertEqual(session_id, "")
            runner.usage.update(
                {"inputTokens": 1200, "outputTokens": 300},
                None,
            )
            return {
                "status": "completed",
                "threadId": "new_conv_456",
                "stdout": "done",
                "stderr": "",
                "tokenUsage": None,
            }

        runner._run = _fake_run
        runner._set_hud_progress = lambda _msg: None

        async def _run() -> None:
            res, replay_sid = await runner._retry_readonly_turn(
                {"status": "failed", "idleTimedOut": True, "tokenUsage": None},
                "old_conv_123",
                "resume prompt",
                "replay prompt",
            )
            self.assertEqual(replay_sid, "")
            self.assertEqual(runner.effective_conv_id, "")
            runner.result = res
            runner.final_status = "completed"
            runner._apply_result(replay_sid)
            self.assertEqual(runner.usage.last_call_input_tokens, 1200)
            self.assertEqual(runner.usage.context_source, "observed")

        asyncio.run(_run())

    def test_session_record_ignores_non_finite_or_future_updated_ts(self) -> None:
        from gemini_bridge.gembridge_ext.multi_engine.job_runner import _safe_resume_idle_seconds

        for bad_ts in (float("nan"), float("-inf"), float("inf"), 10**400, 9_999_999_999.0, True, "bad"):
            self.assertIsNone(_safe_resume_idle_seconds(bad_ts, 1700000000.0))
        self.assertEqual(_safe_resume_idle_seconds(1699999900.0, 1700000000.0), 100.0)


if __name__ == "__main__":
    unittest.main()
