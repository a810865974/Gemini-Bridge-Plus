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

    def test_substeps_in_memory_o1_update_and_terminal_close(self) -> None:
        import tempfile
        from pathlib import Path
        from gemini_bridge.gembridge_ext.multi_engine.job_runner import _JobRunState
        from gemini_bridge.gembridge_ext.multi_engine.runtime import TurnRuntime

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = object.__new__(_JobRunState)
            state.project_root = root
            state.badge = "AGY"
            state.active_watchdog = None
            state.cancel_ev = asyncio.Event()
            state.final_status = "failed"
            state.job = {"jobId": "me_sub_1", "status": "running", "subSteps": []}

            rt = TurnRuntime(
                "agy", "", "m", on_text=None, on_progress=state._on_progress,
                on_event=None, on_token_usage=None, on_tool_result=state._on_tool_result,
            )
            rt.progress("reasoning")
            rt.progress_for_step("tc_1", "command", command="pytest -q", name="run_command", started=True)
            rt.progress_for_step("tc_2", "tool", name="edit_file", params={"path": str(root / "a.py")}, paths=[str(root / "a.py")])
            self.assertEqual(len(state.job["subSteps"]), 2)
            self.assertEqual(state._substep_index, {"tc_1": 0, "tc_2": 1})
            self.assertTrue(state.job["subSteps"][0]["running"])

            rt.progress_for_step("tc_1", "command_done", command="pytest -q", name="run_command", failed=True)
            rt.tool_result(kind="command", name="run_command", command="pytest -q", exit_code=2, operation_id="tc_1")
            self.assertEqual(len(state.job["subSteps"]), 2)
            self.assertEqual(state.job["subSteps"][0]["status"], "error")
            self.assertEqual(state.job["subSteps"][0]["exitCode"], 2)
            self.assertFalse(state.job["subSteps"][0]["running"])

            state._close_running_substeps()
            self.assertFalse(state.job["subSteps"][1]["running"])
            self.assertEqual(state.job["subSteps"][1]["status"], "error")
            self.assertEqual(state.job["subSteps"][1]["paths"], ["a.py"])

    def test_ops_live_and_control_store_substeps_roundtrip(self) -> None:
        import tempfile
        from pathlib import Path
        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext.hub_hud_ops import read_ops_live

        sample_steps = [
            {"id": "c1", "callId": "c1", "action": "read_file", "summary": "demo.py", "status": "ok",
             "running": False, "createdAt": "2026-12-25T10:00:00Z", "durationMs": 12, "paths": ["demo.py"], "exitCode": None},
        ]
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            fake_mgr = MagicMock()
            fake_mgr.get_job.return_value = {
                "jobId": "me_live_sub", "engine": "codex", "status": "running",
                "createdTs": 100.0, "finishedTs": 0.0, "subSteps": sample_steps,
            }
            live = read_ops_live(d, {"jobIds": ["me_live_sub"]}, get_multi_engine_manager=lambda _p: fake_mgr)
            self.assertEqual(len(live["jobs"]), 1)
            self.assertEqual(live["jobs"][0]["subSteps"], sample_steps)

            store = Store(d / "control.sqlite3")
            store.record_engine_usage({
                "jobId": "me_live_sub", "engine": "codex", "status": "completed",
                "startedTs": 100.0, "finishedTs": 102.0, "subSteps": sample_steps,
            })
            with_prev = store.list_engine_usage(job_ids={"me_live_sub"}, include_previews=True)
            self.assertEqual(with_prev[0]["subSteps"], sample_steps)
            no_prev = store.list_engine_usage(job_ids={"me_live_sub"}, include_previews=False)
            self.assertEqual(no_prev[0]["subSteps"], [])

    def test_agy_acp_terminal_usage_does_not_double_count(self) -> None:
        tu = TurnUsage("agy", None)
        live_sample = {
            "inputTokens": 308663,
            "cachedReadTokens": 1533886,
            "outputTokens": 21987,
            "totalTokens": 1864536,
            "_stepKey": "acp_turn",
        }
        tu.update(live_sample, None)
        terminal_sample = {
            "inputTokens": 308663,
            "cachedReadTokens": 1533886,
            "outputTokens": 21987,
            "totalTokens": 1864536,
        }
        final_usage = tu.update(terminal_sample, None)
        self.assertEqual(final_usage["inputTokens"], 308663)
        self.assertEqual(final_usage["cachedInputTokens"], 1533886)
        self.assertEqual(final_usage["outputTokens"], 21987)
        self.assertEqual(final_usage["totalTokens"], 1864536)

    def test_substep_edge_cases_paths_no_op_id_and_failed_preservation(self) -> None:
        from gemini_bridge.gembridge_ext.multi_engine.runtime import (
            TurnRuntime,
            _normalize_substep_paths,
            record_substep_progress,
            record_substep_result,
        )

        norm = _normalize_substep_paths(
            ["../../outside.txt", "./.github/workflows/ci.yml", ".gitignore", "/etc/passwd"],
            None, None,
        )
        self.assertEqual(norm, [".github/workflows/ci.yml", ".gitignore"])

        job: dict = {"subSteps": []}
        idx_map: dict[str, int] = {}
        started_map: dict[str, float] = {}
        seq_box = [0]
        rt = TurnRuntime(
            "agy", "", "m", on_text=None,
            on_progress=lambda m: record_substep_progress(
                job, m, idx_map, started_map, seq_box,
                project_root=None, resolve_path_fn=None, now_iso_fn=lambda: "2026-12-25T10:00:00Z",
            ),
            on_event=None, on_token_usage=None,
            on_tool_result=lambda e: record_substep_result(job, e, idx_map, started_map),
        )
        # No operationId: command_done before tool_result still records exitCode=2 & error
        rt.progress("command", command="pytest", name="run_command", started=True)
        rt.progress("command_done", command="pytest", name="run_command", failed=False)
        rt.tool_result(kind="command", name="run_command", command="pytest", exit_code=2)
        self.assertEqual(job["subSteps"][0]["exitCode"], 2)
        self.assertEqual(job["subSteps"][0]["status"], "error")

        # Explicit failed=True not downgraded by exit_code=0
        rt.progress_for_step("c_err", "command", command="cmd2", name="run_command", started=True)
        rt.progress_for_step("c_err", "command_done", command="cmd2", name="run_command", failed=True)
        rt.tool_result(kind="command", name="run_command", command="cmd2", exit_code=0, operation_id="c_err", failed=True)
        self.assertEqual(job["subSteps"][1]["status"], "error")

        # Unknown non-empty operationId must NOT misattribute to another running command
        rt.progress_for_step("c_run", "command", command="cmd3", name="run_command", started=True)
        rt.tool_result(kind="command", name="run_command", command="other", exit_code=7, operation_id="c_unknown")
        self.assertTrue(job["subSteps"][2]["running"])
        self.assertIsNone(job["subSteps"][2]["exitCode"])


if __name__ == "__main__":
    unittest.main()
