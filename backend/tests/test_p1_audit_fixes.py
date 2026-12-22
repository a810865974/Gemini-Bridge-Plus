"""Regression tests for P1 full-repo audit fixes (gemini_web restart race & job_runner replay usage)."""
from __future__ import annotations

import asyncio
import threading
import unittest
from unittest.mock import MagicMock, patch

from gemini_bridge.gembridge_ext.multi_engine import gemini_web_runner as gwr
from gemini_bridge.gembridge_ext.multi_engine.usage import TurnUsage


class TestP1AuditFixes(unittest.TestCase):
    def test_restart_gemini_web_chrome_drains_pool_and_blocks_concurrent_get_driver(self) -> None:
        events: list[str] = []
        release_restart = threading.Event()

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
            await asyncio.to_thread(release_restart.wait, 5.0)
            events.append("restart_end")
            return {"ok": True}

        async def _run() -> None:
            fake_drv = MagicMock()
            fake_drv.pool = _FakePool()
            with gwr._STATE_LOCK:
                gwr._DRIVERS["gemini_web"] = fake_drv
                gwr._RESTARTING_ENGINES.clear()

            with patch.object(gwr, "restart_chrome", side_effect=_fake_restart_chrome):
                restart_task = asyncio.create_task(gwr.restart_gemini_web_chrome(engine="gemini_web"))
                await asyncio.sleep(0.05)
                self.assertIn("drain_and_close", events)
                self.assertIn("restart_start", events)

                # Concurrent get_gemini_web_driver must wait until restart finishes
                get_task = asyncio.create_task(gwr.get_gemini_web_driver(engine="gemini_web"))
                await asyncio.sleep(0.05)
                self.assertFalse(get_task.done())

                release_restart.set()
                res = await restart_task
                self.assertTrue(res["ok"])
                new_drv = await get_task
                self.assertIsNotNone(new_drv)
                self.assertIsNot(new_drv, fake_drv)

            await gwr.close_gemini_web_driver("gemini_web")
            with gwr._STATE_LOCK:
                gwr._DRIVERS["gemini_web"] = None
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

    def test_backfill_post_run_quota_syncs_session_deltas(self) -> None:
        import tempfile
        from pathlib import Path
        from gemini_bridge.gembridge_ext.multi_engine.job_runner import _JobRunState
        from gemini_bridge.gembridge_ext.multi_engine.session_store import SessionStore

        with tempfile.TemporaryDirectory() as td:
            store = SessionStore(Path(td))
            store.save_session_entry("tid_q1", {"turnCount": 2, "lastDelta5h": 0.0, "cumDelta5h": 3.0, "lastStatus": "completed"})

            runner = object.__new__(_JobRunState)
            runner.eng = "codex"
            runner.job_id = "job_1"
            runner.quota_before_5h = 90
            runner.current_turn = 2
            runner.job = {"threadId": "tid_q1"}
            runner.mgr = MagicMock()

            async def _fake_capture(_eng: str):
                return {"codex5h": 85}

            runner.mgr._capture_post_run_quota = _fake_capture
            runner.mgr._update_usage_quota_after = lambda _jid, _q: None
            runner.mgr._apply_session_quota_delta = store.apply_session_quota_delta

            asyncio.run(runner._backfill_post_run_quota())
            entry = store.get_session_entry("tid_q1") or {}
            self.assertEqual(entry["lastDelta5h"], 5.0)
            self.assertEqual(entry["cumDelta5h"], 8.0)

            # Simulate newer turn B saving turnCount=3 before stale turn A backfills
            store.save_session_entry("tid_q1", {"turnCount": 3, "lastDelta5h": 2.0, "cumDelta5h": 10.0, "lastStatus": "completed"})
            self.assertTrue(store.apply_session_quota_delta("tid_q1", 4.0, turn_count=2))
            after = store.get_session_entry("tid_q1") or {}
            self.assertEqual(after["turnCount"], 3)
            self.assertEqual(after["lastDelta5h"], 2.0)
            self.assertEqual(after["cumDelta5h"], 14.0)

    def test_move_file_blocks_git_hooks_persistence_target(self) -> None:
        from pathlib import Path
        from gemini_bridge.files import rename_without_overwriting

        with self.assertRaises(PermissionError):
            rename_without_overwriting(Path("E:/repo/a.txt"), Path("E:/repo/.git/hooks/pre-commit"))


if __name__ == "__main__":
    unittest.main()
