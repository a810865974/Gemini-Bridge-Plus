"""Fault injection at the job runner's lifecycle boundaries."""
import asyncio
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from gemini_bridge.gembridge_ext.multi_engine import delegate_guard, job_runner, manager  # noqa: E402


class TestJobRunnerLifecycle(unittest.TestCase):
    def _patch(self, target, name, value, *, create=False):
        patcher = patch.object(target, name, value, create=create)
        patcher.start()
        self.addCleanup(patcher.stop)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        tmp_path = Path(temp.name).resolve()
        self.mgr = mgr = Mock(state=tmp_path, _jobs={}, _workers=set(), _done_events={}, _cancel_events={}, _models_cache=None)
        mgr._get_latest_5h_quotas.return_value = {}
        mgr._format_badge.return_value = "test"
        mgr._build_l0_digest.return_value = "digest"
        mgr._summarize_hud_text = AsyncMock()
        mgr._generate_hud_title = AsyncMock()
        mgr._start_hud_worker.side_effect = lambda coro: coro.close()
        mgr.codex.run_turn = AsyncMock(return_value={
            "threadId": "thread", "status": "completed", "assistantText": "ok",
            "tokenUsage": {"inputTokens": 7, "outputTokens": 2},
        })
        mgr.lock = threading.Lock()
        mgr.log = Mock(closed=False, failed=False)
        mgr.log.finish.return_value = ""
        self._patch(job_runner, "RawLog", Mock(return_value=mgr.log))
        self._patch(job_runner, "_get_write_lock", Mock(return_value=mgr.lock))
        self._patch(job_runner, "capture_baselines", Mock(return_value={}))
        self._patch(job_runner, "get_multi_engine_config", Mock(return_value={}))
        self._patch(job_runner, "_build_job_prompt", Mock(return_value="prompt"))

    def _run(self, *, engine="codex", readonly=False, **kwargs):
        mgr = self.mgr
        cfg = {}
        result = asyncio.run(job_runner.run_start_job(
            mgr, project_id="demo", project_root=mgr.state, prompt="prompt", readonly=readonly,
            explicit_override=True, _resolved_params=(engine, "model", "low", cfg), **kwargs,
        ))
        key = result["jobId"]
        self.assertTrue(mgr._done_events[key].is_set())
        job = mgr._jobs[key]
        self.assertEqual(result["status"], job["status"])
        self.assertNotEqual(job["status"], "running")
        self.assertTrue(job["finishedAt"] and job["finishedTs"])
        return job

    def test_raw_log_init_failure(self):
        self._initialization_failure("RawLog")

    def test_lock_lookup_failure(self):
        self._initialization_failure("_get_write_lock")

    def test_log_context_init_failure(self):
        self._initialization_failure("current_log")

    def _initialization_failure(self, hook):
        mgr = self.mgr
        failure = Mock(side_effect=RuntimeError("init failed"))
        self._patch(job_runner, hook, Mock(set=failure) if hook == "current_log" else failure)
        job = self._run()
        self.assertEqual((job["status"], job["error"]), ("failed", "init failed"))
        mgr.codex.run_turn.assert_not_called()
        if hook != "RawLog":
            mgr.log.finish.assert_called_once_with(1)

    def test_lock_conflict_and_engine_failure(self):
        mgr = self.mgr
        mgr.lock.acquire()
        try:
            self.assertEqual(self._run()["status"], "failed")
            mgr.codex.run_turn.assert_not_called()
            self.assertTrue(mgr.lock.locked())
        finally:
            mgr.lock.release()
        mgr.codex.run_turn.side_effect = RuntimeError("engine failed")
        self.assertEqual(self._run()["error"], "engine failed")
        self.assertFalse(mgr.lock.locked())
        mgr.codex.run_turn.side_effect = None
        self.assertEqual(self._run()["status"], "completed")
        self.assertFalse(mgr.lock.locked())

    def test_engine_failure_replaces_finalizing_progress(self):
        self.mgr.codex.run_turn.return_value = {"status": "failed", "error": "rate limited"}
        job = self._run()
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["progress"], f"[{job['badge']}] 失败: rate limited")

    def test_cancelled_finalizer_publishes_terminal_fields(self):
        finalize = Mock(side_effect=asyncio.CancelledError())
        self._patch(job_runner, "finalize_terminal_job", finalize)
        job = self._run()
        finalize.assert_called_once()
        self.assertEqual(job["status"], "failed")
        self.assertGreater(job["finishedTs"], 0)
        self.assertEqual(job["progress"], f"[{job['badge']}] failed")

    def test_cancel_without_verify(self):
        self._interruption_without_verify("cancel")

    def test_timeout_without_verify(self):
        self._interruption_without_verify("timeout")

    def test_missing_lineage_rounds_ignore_turn_count_and_only_increment_retry_on_failure(self):
        for readonly, last_status, expected in (
            (False, "completed", (8, 0, 0)),
            (False, "failed", (8, 1, 0)),
            (False, "error", (8, 1, 0)),
            (True, "completed", (8, 0, 1)),
        ):
            with self.subTest(readonly=readonly, last_status=last_status):
                notes = []
                rounds = job_runner._compute_lineage_rounds(
                    cfg={}, readonly=readonly, effective_conv_id="thread",
                    prev_sess={"turnCount": 7, "readonly": readonly, "lastStatus": last_status},
                    handoff_source_sess=None, relay_clean="", prompt_notes=notes,
                )
                self.assertEqual(rounds, expected)
                if not readonly and last_status == "completed":
                    self.assertEqual(notes, [])

    def test_run_verify_cmds_runs_all_commands_even_after_failure(self):
        calls = []

        async def fake_cmd(_cwd, cmd, cancel_event=None):
            calls.append(cmd)
            return (1, "first failed") if cmd == "cmd1" else (0, "second ok")

        self.mgr._run_verify_cmd = fake_cmd
        rc, out = asyncio.run(job_runner.run_verify_cmds(self.mgr, self.mgr.state, ["cmd1", "cmd2"]))
        self.assertEqual(calls, ["cmd1", "cmd2"])
        self.assertEqual(rc, 1)
        self.assertIn("first failed", out)
        self.assertIn("second ok", out)

    def test_watchdog_without_verify(self):
        self._interruption_without_verify("watchdog")

    def _interruption_without_verify(self, cause):
        mgr = self.mgr
        watchdog = Mock(steps=1)
        watchdog.observe_progress_message.return_value = Mock(tripped=True, reason="loop", detail="repeat")
        watchdog.format_efficiency_summary.side_effect = RuntimeError("watchdog summary")
        self._patch(job_runner, "ProgressLeaseWatchdog", Mock(return_value=watchdog))

        async def execute(**options):
            if cause == "timeout":
                raise TimeoutError("deadline")
            if cause == "watchdog":
                options["on_progress"]("repeat")
            else:
                options["cancel_event"].set()
            return {"status": "completed", "threadId": "thread"}

        mgr.codex.run_turn.side_effect = execute
        job = self._run(readonly=True)
        expected = {"cancel": ("interrupted", ""), "timeout": ("failed", "timeout"),
                    "watchdog": ("interrupted", "watchdog_tripped")}
        self.assertEqual((job["status"], job["errorKind"]), expected[cause])
        if cause == "watchdog":
            watchdog.observe_progress_message.assert_called_once_with("repeat")
            self.assertIn("watchdog summary", str(job["notes"]))
            mgr._save_session_entry.assert_called_once()

    def test_cleanup_order_despite_log_failures(self):
        mgr = self.mgr
        events = []
        context = Mock()
        context.reset.side_effect = RuntimeError("reset failed")
        self._patch(job_runner, "current_log", context)
        mgr.log.finish.side_effect = RuntimeError("finish failed")
        job_runner.capture_baselines.return_value = {"a": {}}
        cp = Mock()
        cp.active_context.return_value = {}

        def collect(*args):
            events.append(("collect", mgr.lock.locked()))
            return {"changedFiles": ["a"]}, ["preimage"]

        def finish(*args, **kwargs):
            events.append(("checkpoint", mgr.lock.locked()))
            return "checkpoint"

        def hud(coro):
            coro.close()
            job = next(iter(mgr._jobs.values()))
            events.append(("hud", job["status"], mgr._done_events[job["jobId"]].is_set()))

        self._patch(job_runner, "collect_changes", collect)
        self._patch(job_runner, "is_token_saving_enabled", Mock(return_value=False), create=True)
        self._patch(job_runner, "compact_command_output", Mock(return_value={}), create=True)
        cp.finish_delegate.side_effect = finish

        async def verify(*args, **kwargs):
            events.append(("verify", mgr.lock.locked()))
            return 0, ""

        mgr._run_verify_cmds = verify
        mgr._save_session_entry.side_effect = lambda *a: events.append(("session", mgr.lock.locked()))
        mgr._persist_usage_record.side_effect = lambda *a, **kw: events.append(("usage", mgr.lock.locked()))
        mgr._start_hud_worker.side_effect = hud
        job = self._run(cp_store=cp, verify_cmds=["verify"])
        self.assertTrue(job["checkpointId"] == "checkpoint" and not mgr.lock.locked())
        self.assertTrue("reset failed" in str(job["notes"]) and "finish failed" in str(job["notes"]))
        self.assertEqual(events, [
            ("hud", "running", False), ("verify", True), ("collect", True), ("checkpoint", True),
            ("session", False), ("usage", False), *[("hud", "completed", True)] * 3,
        ])

    def test_efficiency_failure(self):
        self._independent_terminal_steps("efficiency")

    def test_review_failure(self):
        self._independent_terminal_steps("review")

    def test_digest_failure(self):
        self._independent_terminal_steps("digest")

    def test_session_failure(self):
        self._independent_terminal_steps("session")

    def test_usage_failure(self):
        self._independent_terminal_steps("usage")

    def _independent_terminal_steps(self, fault):
        mgr = self.mgr
        job_runner.capture_baselines.return_value = {"a": {}}
        self._patch(job_runner, "collect_changes", Mock(return_value=({"changedFiles": ["a"]}, [])))
        formatter = Mock(return_value="summary")
        classify = Mock(return_value=("smart", "skip"))
        self._patch(job_runner.ProgressLeaseWatchdog, "format_efficiency_summary", formatter)
        self._patch(delegate_guard, "classify_closed_loop_review", classify)
        steps = {
            "efficiency": formatter, "review": classify, "digest": mgr._build_l0_digest,
            "session": mgr._save_session_entry, "usage": mgr._persist_usage_record,
        }
        steps[fault].side_effect = RuntimeError(f"fault-{fault}")
        job = self._run()
        self.assertEqual(job["status"], "completed")
        self.assertIn(f"fault-{fault}", str(job["notes"]))
        for name, step in steps.items():
            if name == "review":
                self.assertEqual(step.call_count, 1 if fault == "review" else 2)
            else:
                step.assert_called_once()
        saved = mgr._save_session_entry.call_args.args[1]
        self.assertEqual(saved["lastStatus"], "completed")
        self.assertEqual(saved["lastDigest"], job["digest"])
        self.assertEqual(job["digest"], "fault-digest" if fault == "digest" else "digest")
        self.assertEqual(mgr._persist_usage_record.call_args.args[0], job)

    def test_idle_resume_failure(self):
        self._resume_failure_replays_usage("codex", "idleRetried")

    def test_permission_resume_failure(self):
        self._resume_failure_replays_usage("agy", "permissionRetried")

    def _resume_failure_replays_usage(self, engine, flag):
        mgr = self.mgr
        trigger = {"idleTimedOut": True} if engine == "codex" else {"errorKind": "permission_denied"}
        execute = AsyncMock(side_effect=[
            dict(trigger, status="failed", threadId="old", tokenUsage={"inputTokens": 10, "outputTokens": 2}),
            RuntimeError("resume failed"),
            {"threadId": "new", "status": "completed", "tokenUsage": {"inputTokens": 5, "outputTokens": 1}},
        ])
        mgr.codex.run_turn = execute
        self._patch(job_runner, "run_agy_headless", execute)
        job = self._run(engine=engine, readonly=True)
        key = "thread_id" if engine == "codex" else "conversation_id"
        self.assertEqual([call.kwargs[key] for call in execute.await_args_list], ["", "old", ""])
        self.assertTrue(job[flag] and job["threadId"] == "new" and job["status"] == "completed")
        self.assertEqual(job["tokenUsage"]["inputTokens"], 15)
        self.assertEqual(job["tokenUsage"]["outputTokens"], 3)
        if engine == "agy":
            self.assertIn("Do NOT call", execute.await_args_list[-1].kwargs["prompt"])

    def test_write_lock_release_failure_still_publishes_terminal_state(self):
        bad_lock = Mock()
        bad_lock.acquire.return_value = True
        bad_lock.release.side_effect = RuntimeError("release boom")
        self._patch(job_runner, "_get_write_lock", Mock(return_value=bad_lock))
        job = self._run(readonly=False)
        bad_lock.acquire.assert_called_once_with(blocking=False)
        bad_lock.release.assert_called_once_with()
        self.assertEqual(job["status"], "completed")
        self.assertTrue(any("release boom" in str(n) for n in job["notes"]))

    def test_post_run_quota_failure_after_done_preserves_terminal_state(self):
        mgr = self.mgr
        quota_calls = []
        bg_tasks = []

        async def fail_quota(engine):
            job = next(iter(mgr._jobs.values()))
            quota_calls.append((engine, mgr._done_events[job["jobId"]].is_set(), job["status"]))
            raise RuntimeError("quota fetch failed")

        mgr._capture_post_run_quota = AsyncMock(side_effect=fail_quota)
        mgr._start_hud_worker.side_effect = lambda coro: bg_tasks.append(asyncio.create_task(coro))

        async def scenario():
            cfg = {}
            result = await job_runner.run_start_job(
                mgr, project_id="demo", project_root=mgr.state, prompt="prompt", readonly=True,
                explicit_override=True, _resolved_params=("codex", "model", "low", cfg),
            )
            await asyncio.gather(*bg_tasks)
            return result

        result = asyncio.run(scenario())
        key = result["jobId"]
        job = mgr._jobs[key]
        self.assertTrue(mgr._done_events[key].is_set())
        self.assertEqual(quota_calls, [("codex", True, "completed")])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(job["status"], "completed")
        self.assertIsNone(job["quotaAfter"])
        mgr._update_usage_quota_after.assert_not_called()

    def test_concurrent_cancel_and_completion_stabilizes_as_interrupted(self):
        mgr = self.mgr
        observed_statuses = []
        late_progress = []

        async def scenario():
            turn_started = asyncio.Event()
            allow_finish = asyncio.Event()

            async def racing_turn(**options):
                late_progress.append(options["on_progress"])
                turn_started.set()
                await allow_finish.wait()
                return {
                    "threadId": "thread", "status": "completed", "assistantText": "ok",
                    "tokenUsage": {"inputTokens": 7, "outputTokens": 2},
                }

            mgr.codex.run_turn = AsyncMock(side_effect=racing_turn)
            mgr._run_verify_cmds = AsyncMock(return_value=(0, ""))
            mgr._save_session_entry.side_effect = lambda _cid, entry: observed_statuses.append(
                ("session", entry["lastStatus"]),
            )
            mgr._persist_usage_record.side_effect = lambda rec, **_kw: observed_statuses.append(
                ("usage", rec["status"]),
            )

            cfg = {}
            run_task = asyncio.create_task(job_runner.run_start_job(
                mgr, project_id="demo", project_root=mgr.state, prompt="prompt", readonly=False,
                explicit_override=True, verify_cmds=["echo ok"],
                _resolved_params=("codex", "model", "low", cfg),
            ))
            try:
                await asyncio.wait_for(turn_started.wait(), timeout=10.0)
                job_id = next(iter(mgr._cancel_events))
                # Trigger cancellation and completion concurrently on the same event-loop turn.
                mgr._cancel_events[job_id].set()
                allow_finish.set()
                result = await asyncio.wait_for(run_task, timeout=10.0)
            finally:
                allow_finish.set()
                if not run_task.done():
                    run_task.cancel()
                    try:
                        await run_task
                    except BaseException:
                        pass
            # Late progress callback after terminal publication must never flip status back to running.
            late_progress[0]("late progress")
            return result

        result = asyncio.run(scenario())
        key = result["jobId"]
        job = mgr._jobs[key]
        self.assertTrue(mgr._done_events[key].is_set())
        self.assertEqual(result["status"], "interrupted")
        self.assertEqual(job["status"], "interrupted")
        self.assertNotEqual(job["status"], "running")
        self.assertEqual(observed_statuses, [("session", "interrupted"), ("usage", "interrupted")])
        mgr._run_verify_cmds.assert_not_awaited()

    def test_concurrent_gemini_web_slot_reservation_and_preflight_release(self):
        real_mgr = manager.MultiEngineManager(self.mgr.state)
        real_mgr._start_hud_worker = Mock(side_effect=lambda coro: coro.close())
        real_mgr._persist_usage_record = Mock()
        real_mgr._capture_post_run_quota = AsyncMock(return_value=None)
        cfg = {
            "mode": "auto",
            "codexEnabled": False,
            "agyEnabled": False,
            "geminiWebEnabled": True,
            "geminiWeb2Enabled": True,
            "copilotWebEnabled": False,
            "geminiWebModelPolicy": "auto",
            "geminiWebEffortPolicy": "auto",
            "geminiWebSwitchThresholdPct": 20,
        }
        self._patch(manager, "get_multi_engine_config", Mock(return_value=cfg))
        self._patch(
            job_runner,
            "run_gemini_web_consult",
            AsyncMock(return_value={"status": "completed", "threadId": "gw-t2", "assistantText": "ok"}),
        )

        async def scenario():
            first_in_preflight = asyncio.Event()
            second_in_preflight = asyncio.Event()
            release_first = asyncio.Event()
            release_second = asyncio.Event()
            picked_engines: list[str] = []

            orig_prepare_prompt = job_runner._JobRunState._prepare_prompt

            async def fake_prepare_prompt(state, *args, **kwargs):
                picked_engines.append(state.eng)
                if len(picked_engines) == 1:
                    self.assertEqual(real_mgr._slot_inflight, {"1": 1, "2": 0})
                    self.assertEqual(len(real_mgr._jobs), 0)
                    first_in_preflight.set()
                    await release_first.wait()
                    raise RuntimeError("preflight boom")
                self.assertEqual(real_mgr._slot_inflight, {"1": 1, "2": 1})
                second_in_preflight.set()
                await release_second.wait()
                return await orig_prepare_prompt(state, *args, **kwargs)

            with patch.object(job_runner._JobRunState, "_prepare_prompt", new=fake_prepare_prompt):
                t1 = asyncio.create_task(real_mgr.start_job(
                    project_id="demo", project_root=real_mgr.state,
                    prompt="slot task 1", engine="gemini_web", readonly=True,
                ))
                await asyncio.wait_for(first_in_preflight.wait(), timeout=5.0)
                t2 = asyncio.create_task(real_mgr.start_job(
                    project_id="demo", project_root=real_mgr.state,
                    prompt="slot task 2", engine="gemini_web", readonly=True,
                ))
                await asyncio.wait_for(second_in_preflight.wait(), timeout=5.0)
                self.assertEqual(picked_engines, ["gemini_web", "gemini_web_2"])
                self.assertEqual(real_mgr._slot_inflight, {"1": 1, "2": 1})

                release_first.set()
                with self.assertRaisesRegex(RuntimeError, "preflight boom"):
                    await asyncio.wait_for(t1, timeout=5.0)
                self.assertEqual(real_mgr._slot_inflight, {"1": 0, "2": 1})

                release_second.set()
                res2 = await asyncio.wait_for(t2, timeout=5.0)
                self.assertEqual(res2["engine"], "gemini_web_2")
                self.assertEqual(res2["status"], "completed")
                self.assertEqual(real_mgr._slot_inflight, {"1": 0, "2": 0})

        asyncio.run(scenario())
        real_mgr.release_gemini_web_slot("gemini_web")
        self.assertEqual(real_mgr._slot_inflight, {"1": 0, "2": 0})

    def test_gemini_web_worker_cancelled_before_first_step_releases_slot_and_marks_interrupted(self):
        real_mgr = manager.MultiEngineManager(self.mgr.state)
        real_mgr._start_hud_worker = Mock(side_effect=lambda coro: coro.close())
        real_mgr._persist_usage_record = Mock()
        real_mgr._capture_post_run_quota = AsyncMock(return_value=None)
        cfg = {
            "mode": "auto",
            "codexEnabled": False,
            "agyEnabled": False,
            "geminiWebEnabled": True,
            "geminiWeb2Enabled": False,
            "copilotWebEnabled": False,
            "geminiWebModelPolicy": "auto",
            "geminiWebEffortPolicy": "auto",
            "geminiWebSwitchThresholdPct": 20,
        }
        self._patch(manager, "get_multi_engine_config", Mock(return_value=cfg))
        consult_mock = AsyncMock(return_value={"status": "completed", "threadId": "gw-1", "assistantText": "ok"})
        self._patch(job_runner, "run_gemini_web_consult", consult_mock)

        class CancelOnAddSet(set):
            def add(self, task):
                super().add(task)
                task.cancel()

        real_mgr._workers = CancelOnAddSet()

        async def scenario():
            res = await real_mgr.start_job(
                project_id="demo",
                project_root=real_mgr.state,
                prompt="cancel before first worker step",
                engine="gemini_web",
                readonly=True,
            )
            return res

        res = asyncio.run(scenario())
        job_id = res["jobId"]
        job = real_mgr._jobs[job_id]
        self.assertEqual(res["status"], "interrupted")
        self.assertEqual(job["status"], "interrupted")
        self.assertGreater(job["finishedTs"], 0.0)
        self.assertTrue(real_mgr._done_events[job_id].is_set())
        self.assertEqual(real_mgr._slot_inflight, {"1": 0, "2": 0})
        self.assertEqual(len(real_mgr._workers), 0)
        consult_mock.assert_not_awaited()

        # Also verify pre-worker failure after job registration rolls back registries and slot.
        real_mgr._workers = set()
        real_mgr._prune_jobs = Mock(side_effect=RuntimeError("prune boom"))
        with self.assertRaisesRegex(RuntimeError, "prune boom"):
            asyncio.run(real_mgr.start_job(
                project_id="demo",
                project_root=real_mgr.state,
                prompt="fail before worker creation",
                engine="gemini_web",
                readonly=True,
            ))
        self.assertEqual(real_mgr._slot_inflight, {"1": 0, "2": 0})
        self.assertEqual(set(real_mgr._jobs.keys()), {job_id})
        self.assertEqual(set(real_mgr._cancel_events.keys()), {job_id})
        self.assertEqual(set(real_mgr._done_events.keys()), {job_id})


class TestBuildJobPromptReviewFlag(unittest.TestCase):
    def test_build_job_prompt_review_flag_guards(self) -> None:
        import tempfile
        from types import SimpleNamespace
        from gemini_bridge.gembridge_ext.multi_engine.delegate_guard import EXTERNAL_REVIEW_CHECKLIST_HINT

        with tempfile.TemporaryDirectory() as tmp:
            base = dict(
                norm_verify_cmds=[],
                target_files=None,
                anchors=None,
                eng="gemini_web",
                project_root=Path(tmp),
                compact_prompt=False,
                inject_repo_map=False,
                project_id="demo",
                session_route=SimpleNamespace(handoff_block=""),
                auto_outline_block="",
                guard_enabled=False,
                tracked_files=[],
                prompt_max_chars=120_000,
            )
            p_hit = job_runner._build_job_prompt(
                **base, readonly=True, review=True, effective_conv_id="", relay_clean="", is_roundtable=False, visible_prompt="请审查 diff",
            )
            self.assertIn(EXTERNAL_REVIEW_CHECKLIST_HINT, p_hit)

            for label, overrides in [
                ("review_false", dict(readonly=True, review=False, effective_conv_id="", relay_clean="", is_roundtable=False, visible_prompt="普通咨询")),
                ("write_job", dict(readonly=False, review=True, effective_conv_id="", relay_clean="", is_roundtable=False, visible_prompt="改代码")),
                ("followup", dict(readonly=True, review=True, effective_conv_id="conv-1", relay_clean="", is_roundtable=False, visible_prompt="复审")),
                ("relay_roundtable", dict(readonly=True, review=True, effective_conv_id="", relay_clean="peer reply", is_roundtable=False, visible_prompt="讨论")),
                ("take_roundtable", dict(readonly=True, review=True, effective_conv_id="", relay_clean="", is_roundtable=True, visible_prompt="讨论")),
                ("dedup", dict(readonly=True, review=True, effective_conv_id="", relay_clean="", is_roundtable=False, visible_prompt="检查多余过程/过度实现")),
            ]:
                out = job_runner._build_job_prompt(**base, **overrides)
                self.assertNotIn(EXTERNAL_REVIEW_CHECKLIST_HINT, out, msg=f"unexpected hint for {label}")


if __name__ == "__main__":
    unittest.main()
