"""Unit tests for Phase 3: telemetry-driven session routing and handoff rotation."""
from __future__ import annotations

import asyncio
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from gemini_bridge.gembridge_ext.multi_engine import job_runner
from gemini_bridge.gembridge_ext.multi_engine.delegate_guard import collect_session_facts
from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager
from gemini_bridge.gembridge_ext.multi_engine.session_router import (
    RESUME_CACHE_MISS_THRESHOLD_PCT,
    decide_session_route,
)


class TestSessionRouter(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.repo = self.root / "repo"
        self.state.mkdir(parents=True, exist_ok=True)
        (self.repo / "src").mkdir(parents=True, exist_ok=True)
        self.alpha = self.repo / "src" / "alpha.py"
        self.beta = self.repo / "src" / "beta.py"
        self.gamma = self.repo / "src" / "gamma.py"
        self.alpha.write_text("print('alpha')\n", encoding="utf-8")
        self.beta.write_text("print('beta')\n", encoding="utf-8")
        self.gamma.write_text("print('gamma')\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_explicit_policies_resume_fresh_clean_and_fresh_with_handoff(self) -> None:
        now = time.time()
        prev = {
            "engine": "agy",
            "contextSource": "observed",
            "lastCallInputTokens": 250_000,
            "updatedTs": now - 7200,
            "lastStatus": "failed",
            "lineageId": "lin_1",
            "turnCount": 3,
            "lineageRetryRound": 2,
            "lineageDiscussRound": 1,
            "lastDigest": "Previous summary conclusions.",
            "declaredFiles": ["src/alpha.py"],
        }

        # resume always honors explicit resume even if all auto-rotate signals are firing
        d_res = decide_session_route(
            policy="resume",
            engine="agy",
            prev_sess=prev,
            conv_id="thr_old",
            project_root=self.repo,
            tracked_files=["src/alpha.py"],
            now_ts=now,
        )
        self.assertEqual(d_res.action, "resume")
        self.assertEqual(d_res.effective_conv_id, "thr_old")
        self.assertEqual(d_res.rotated_from, "")
        self.assertEqual(d_res.handoff_block, "")

        # fresh_clean drops conv_id with no handoff block
        d_clean = decide_session_route(
            policy="fresh_clean",
            engine="agy",
            prev_sess=prev,
            conv_id="thr_old",
            project_root=self.repo,
            now_ts=now,
        )
        self.assertEqual(d_clean.action, "fresh_clean")
        self.assertEqual(d_clean.effective_conv_id, "")
        self.assertEqual(d_clean.rotated_from, "thr_old")
        self.assertEqual(d_clean.handoff_block, "")

        # fresh_with_handoff drops conv_id and injects structured handoff
        d_ho = decide_session_route(
            policy="fresh_with_handoff",
            engine="agy",
            prev_sess=prev,
            conv_id="thr_old",
            project_root=self.repo,
            now_ts=now,
        )
        self.assertEqual(d_ho.action, "fresh_with_handoff")
        self.assertEqual(d_ho.effective_conv_id, "")
        self.assertEqual(d_ho.rotated_from, "thr_old")
        self.assertIn("Previous summary conclusions.", d_ho.handoff_block)
        self.assertIn("src/alpha.py", d_ho.handoff_block)

    def test_auto_policy_zero_auto_rotation_across_all_signals(self) -> None:
        now = time.time()
        healthy = {
            "engine": "agy",
            "contextSource": "observed",
            "lastCallInputTokens": 45_000,
            "updatedTs": now - 120,
            "lastStatus": "completed",
            "lastDigest": "All good.",
            "declaredFiles": ["src/alpha.py"],
        }

        for label, engine, sess in (
            ("healthy", "agy", healthy),
            ("high_context_agy", "agy", {**healthy, "lastCallInputTokens": 500_000}),
            ("high_context_codex", "codex", {**healthy, "lastCallInputTokens": 250_000}),
            ("idle_expired", "codex", {**healthy, "updatedTs": now - 7200}),
            ("prev_failed", "codex", {**healthy, "lastStatus": "failed"}),
            ("gemini_web_idle", "gemini_web", {**healthy, "updatedTs": now - 7200, "taskId": "old"}),
        ):
            with self.subTest(case=label):
                dec = decide_session_route(
                    policy="auto",
                    engine=engine,
                    prev_sess=sess,
                    conv_id="thr_1",
                    project_root=self.repo,
                    tracked_files=["src/alpha.py"],
                    now_ts=now,
                    active_task_id="new",
                )
                self.assertEqual(dec.action, "resume")
                self.assertEqual(dec.effective_conv_id, "thr_1")
                self.assertEqual(dec.note, "")

        # External file edits also resume cleanly
        self.alpha.write_text("print('alpha modified externally')\n", encoding="utf-8")
        d_ext = decide_session_route(
            policy="auto",
            engine="agy",
            prev_sess=healthy,
            conv_id="thr_1",
            project_root=self.repo,
            tracked_files=["src/alpha.py"],
            now_ts=now,
        )
        self.assertEqual(d_ext.action, "resume")
        self.assertEqual(d_ext.effective_conv_id, "thr_1")

    def test_delegate_guard_uses_observed_agy_context(self) -> None:
        facts_obs = collect_session_facts(
            {"contextSource": "observed", "lastCallInputTokens": 95_000},
            "agy_1",
            "agy",
        )
        self.assertEqual(facts_obs["lastCallInputTokens"], 95_000)

        facts_unk = collect_session_facts(
            {"contextSource": "unknown", "lastCallInputTokens": 95_000},
            "agy_1",
            "agy",
        )
        self.assertIsNone(facts_unk["lastCallInputTokens"])

    def test_manager_end_to_end_handoff_rotation_preserves_lineage_and_injects_digest(self) -> None:
        mgr = MultiEngineManager(self.state)
        fake_quota = AsyncMock(return_value={"agy5h": 92})
        captured_calls: list[dict] = []

        async def fake_agy_turn1(**kwargs):
            captured_calls.append({"conversation_id": kwargs.get("conversation_id"), "prompt": kwargs.get("prompt")})
            on_tok = kwargs.get("on_token_usage")
            if callable(on_tok):
                on_tok({"input_tokens": 5_000, "cache_read_tokens": 0, "output_tokens": 100})
            return {
                "status": "completed",
                "threadId": "agy_thr_origin",
                "assistantText": "Turn 1 found root cause in src/alpha.py.",
                "tokenUsage": {"input_tokens": 5_000, "cache_read_tokens": 0, "output_tokens": 100},
                "cumulativeTokenUsage": {"input_tokens": 5_000, "cache_read_tokens": 0, "output_tokens": 100},
            }

        async def fake_agy_turn2(**kwargs):
            captured_calls.append({"conversation_id": kwargs.get("conversation_id"), "prompt": kwargs.get("prompt")})
            return {
                "status": "completed",
                "threadId": "agy_thr_rotated",
                "assistantText": "Turn 2 applied fix cleanly.",
                "tokenUsage": {"input_tokens": 3_000, "cache_read_tokens": 0, "output_tokens": 80},
                "cumulativeTokenUsage": {"input_tokens": 3_000, "cache_read_tokens": 0, "output_tokens": 80},
            }

        with patch.object(job_runner, "run_agy_headless", side_effect=fake_agy_turn1), patch.object(
            mgr, "_capture_post_run_quota", fake_quota
        ):
            r1 = asyncio.run(
                mgr.start_job(
                    project_id="demo",
                    project_root=self.repo,
                    prompt="inspect src/alpha.py",
                    engine="agy",
                    readonly=False,
                    effort="medium",
                    target_files=["src/alpha.py"],
                    explicit_override=True,
                    wait_sec=10,
                )
            )
        self.assertEqual(r1["status"], "completed")

        # Explicit fresh_with_handoff rotates to a new session while preserving lineage and injecting handoff digest
        origin_sess = mgr._get_session_entry("agy_thr_origin")
        self.assertIsNotNone(origin_sess)

        with patch.object(job_runner, "run_agy_headless", side_effect=fake_agy_turn2), patch.object(
            mgr, "_capture_post_run_quota", fake_quota
        ):
            r2 = asyncio.run(
                mgr.start_job(
                    project_id="demo",
                    project_root=self.repo,
                    prompt="fix src/alpha.py",
                    engine="agy",
                    readonly=False,
                    effort="medium",
                    conversation_id="agy_thr_origin",
                    target_files=["src/alpha.py"],
                    explicit_override=True,
                    session_policy="fresh_with_handoff",
                    wait_sec=10,
                )
            )
        self.assertEqual(r2["status"], "completed")
        # Must have rotated to a fresh underlying session (conversation_id == "") and injected handoff digest
        self.assertEqual(captured_calls[1]["conversation_id"], "")
        self.assertIn("[Session Handoff from previous session agy_thr_origin", captured_calls[1]["prompt"])
        self.assertIn("Turn 1 found root cause in src/alpha.py.", captured_calls[1]["prompt"])
        self.assertIn("src/alpha.py", captured_calls[1]["prompt"])

        job2 = mgr._jobs[r2["jobId"]]
        self.assertEqual(job2["sessionRoute"]["action"], "fresh_with_handoff")
        self.assertEqual(job2["sessionRoute"]["rotatedFrom"], "agy_thr_origin")
        self.assertIn("policy_fresh_with_handoff", job2["sessionRoute"]["reasons"])

        # Persisted rotated session preserves lineageId, does NOT increment lineageRetryRound after a completed turn
        sess2 = mgr._get_session_entry("agy_thr_rotated")
        self.assertIsNotNone(sess2)
        self.assertEqual(sess2["lineageId"], "agy_thr_origin")
        self.assertEqual(sess2["lineageRetryRound"], 0)
        self.assertEqual(sess2["rotatedFrom"], "agy_thr_origin")
        self.assertIsNone(sess2["resumeIdleSeconds"])
        self.assertEqual(sess2["turnCount"], 1)

    def test_file_edits_between_turns_still_resume_under_auto_policy(self) -> None:
        mgr = MultiEngineManager(self.state)
        fake_quota = AsyncMock(return_value={"agy5h": 92})
        captured_cids: list[str] = []

        async def fake_agy_turn1(**kwargs):
            captured_cids.append(str(kwargs.get("conversation_id") or ""))
            self.alpha.write_text("print('alpha self-edited')\n", encoding="utf-8")
            self.beta.unlink()
            return {
                "status": "completed",
                "threadId": "agy_self_1",
                "assistantText": "Edited alpha and deleted beta.",
                "tokenUsage": {"input_tokens": 4_000, "cache_read_tokens": 0, "output_tokens": 100},
                "cumulativeTokenUsage": {"input_tokens": 4_000, "cache_read_tokens": 0, "output_tokens": 100},
            }

        async def fake_agy_turn2(**kwargs):
            captured_cids.append(str(kwargs.get("conversation_id") or ""))
            return {
                "status": "completed",
                "threadId": "agy_self_1",
                "assistantText": "Follow-up resumed.",
                "tokenUsage": {"input_tokens": 4_500, "cache_read_tokens": 3_000, "output_tokens": 90},
                "cumulativeTokenUsage": {"input_tokens": 8_500, "cache_read_tokens": 3_000, "output_tokens": 190},
            }

        fake_diff = {"changedFiles": ["src/alpha.py", "src/beta.py"], "diffSummary": "", "diffTruncated": False}
        with patch.object(job_runner, "run_agy_headless", side_effect=fake_agy_turn1), patch.object(
            job_runner, "capture_baselines", return_value={"_test": True}
        ), patch.object(
            job_runner, "collect_changes", return_value=(fake_diff, [])
        ), patch.object(mgr, "_capture_post_run_quota", fake_quota):
            r1 = asyncio.run(
                mgr.start_job(
                    project_id="demo",
                    project_root=self.repo,
                    prompt="edit src/alpha.py and remove src/beta.py",
                    engine="agy",
                    readonly=False,
                    effort="medium",
                    target_files=["src/alpha.py", "src/beta.py"],
                    explicit_override=True,
                    wait_sec=10,
                )
            )
        self.assertEqual(r1["status"], "completed")
        sess1 = mgr._get_session_entry("agy_self_1")
        self.assertNotIn("observedReadFiles", sess1)

        # Even after an external edit to src/alpha.py, auto policy still resumes cleanly
        self.alpha.write_text("print('alpha edited externally by host')\n", encoding="utf-8")
        with patch.object(job_runner, "run_agy_headless", side_effect=fake_agy_turn2), patch.object(
            mgr, "_capture_post_run_quota", fake_quota
        ):
            r2 = asyncio.run(
                mgr.start_job(
                    project_id="demo",
                    project_root=self.repo,
                    prompt="follow up on src/alpha.py",
                    engine="agy",
                    readonly=False,
                    effort="medium",
                    conversation_id="agy_self_1",
                    target_files=["src/alpha.py"],
                    explicit_override=True,
                    session_policy="auto",
                    wait_sec=10,
                )
            )
        self.assertEqual(r2["status"], "completed")
        self.assertEqual(captured_cids[1], "agy_self_1")
        self.assertEqual(mgr._jobs[r2["jobId"]]["sessionRoute"]["action"], "resume")

    def test_readonly_discuss_round_strictly_monotonic_across_resume_and_handoff(self) -> None:
        mgr = MultiEngineManager(self.state)
        fake_quota = AsyncMock(return_value={"agy5h": 92})
        tids = iter(["disc_1", "disc_1", "disc_2", "disc_2"])

        async def fake_agy(**kwargs):
            tid = next(tids)
            return {
                "status": "completed",
                "threadId": tid,
                "assistantText": f"Reply on {tid}",
                "tokenUsage": {"input_tokens": 2_000, "cache_read_tokens": 0, "output_tokens": 50},
                "cumulativeTokenUsage": {"input_tokens": 2_000, "cache_read_tokens": 0, "output_tokens": 50},
            }

        with patch.object(job_runner, "run_agy_headless", side_effect=fake_agy), patch.object(
            mgr, "_capture_post_run_quota", fake_quota
        ):
            # Turn 1: new readonly consult -> lineageDiscussRound == 1
            r1 = asyncio.run(mgr.start_job(
                project_id="demo", project_root=self.repo, prompt="round 1",
                engine="agy", readonly=True, effort="medium", explicit_override=True, wait_sec=10,
            ))
            self.assertEqual(mgr._get_session_entry("disc_1")["lineageDiscussRound"], 1)

            # Turn 2: resume -> lineageDiscussRound == 2
            r2 = asyncio.run(mgr.start_job(
                project_id="demo", project_root=self.repo, prompt="round 2",
                engine="agy", readonly=True, effort="medium", conversation_id="disc_1",
                explicit_override=True, wait_sec=10,
            ))
            self.assertEqual(mgr._get_session_entry("disc_1")["lineageDiscussRound"], 2)
            self.assertTrue(any("第 2 轮" in n or "2/" in n for n in mgr._jobs[r2["jobId"]]["notes"]))

            # Turn 3: fresh_with_handoff -> new thread disc_2, lineageDiscussRound == 3
            r3 = asyncio.run(mgr.start_job(
                project_id="demo", project_root=self.repo, prompt="round 3",
                engine="agy", readonly=True, effort="medium", conversation_id="disc_1",
                session_policy="fresh_with_handoff", explicit_override=True, wait_sec=10,
            ))
            self.assertEqual(mgr._get_session_entry("disc_2")["lineageDiscussRound"], 3)
            self.assertTrue(any("第 3 轮" in n or "3/" in n for n in mgr._jobs[r3["jobId"]]["notes"]))

            # Turn 4: resume disc_2 -> lineageDiscussRound == 4 (must NOT regress to 2!)
            r4 = asyncio.run(mgr.start_job(
                project_id="demo", project_root=self.repo, prompt="round 4",
                engine="agy", readonly=True, effort="medium", conversation_id="disc_2",
                explicit_override=True, wait_sec=10,
            ))
            self.assertEqual(mgr._get_session_entry("disc_2")["lineageDiscussRound"], 4)
            self.assertTrue(any("第 4 轮" in n or "4/" in n for n in mgr._jobs[r4["jobId"]]["notes"]))

    def test_write_lock_conflict_does_not_pollute_healthy_session_status(self) -> None:
        mgr = MultiEngineManager(self.state)
        mgr._save_session_entry("healthy_thr", {
            "engine": "agy",
            "model": "gemini-4-neon-medium",
            "readonly": False,
            "projectId": "demo",
            "projectRoot": str(self.repo.resolve()),
            "connectionId": "",
            "updatedTs": time.time(),
            "turnCount": 1,
            "lineageId": "healthy_thr",
            "lineageRetryRound": 0,
            "lineageDiscussRound": 0,
            "lastStatus": "completed",
            "lastDigest": "Healthy digest.",
            "contextSource": "observed",
            "lastCallInputTokens": 10_000,
        })
        lock = job_runner._get_write_lock(self.repo)
        self.assertTrue(lock.acquire(blocking=False))
        try:
            r = asyncio.run(mgr.start_job(
                project_id="demo",
                project_root=self.repo,
                prompt="edit src/alpha.py",
                engine="agy",
                readonly=False,
                effort="medium",
                model="gemini-4-neon-medium",
                conversation_id="healthy_thr",
                explicit_override=True,
                wait_sec=10,
            ))
            self.assertEqual(r["status"], "failed")
        finally:
            lock.release()

        sess = mgr._get_session_entry("healthy_thr")
        self.assertEqual(sess["lastStatus"], "completed")
        self.assertEqual(sess["lastDigest"], "Healthy digest.")
        self.assertEqual(sess["turnCount"], 1)

    def test_model_effort_suffix_does_not_break_session_resume(self) -> None:
        mgr = MultiEngineManager(self.state)
        root_key = str(self.repo.resolve())
        mgr._save_session_entry("thr_mdl", {
            "engine": "agy",
            "model": "gemini-4-neon-medium",
            "projectRoot": root_key,
            "connectionId": "",
        })
        # Same base model with different effort suffix -> resumes cleanly
        notes_same: list[str] = []
        cid_same, _, _, route_same = job_runner._resolve_session_and_route(
            mgr,
            conversation_id="thr_mdl",
            connection_id="",
            project_root=self.repo,
            project_root_key=root_key,
            eng="agy",
            mdl="gemini-4-neon-high",
            norm_session_policy="auto",
            prompt="continue",
            target_files=None,
            anchors=None,
            prompt_notes=notes_same,
        )
        self.assertEqual(cid_same, "thr_mdl")
        self.assertEqual(route_same.action, "resume")
        self.assertEqual(notes_same, [])

        # Different base model -> opens new session
        notes_diff: list[str] = []
        cid_diff, _, _, route_diff = job_runner._resolve_session_and_route(
            mgr,
            conversation_id="thr_mdl",
            connection_id="",
            project_root=self.repo,
            project_root_key=root_key,
            eng="agy",
            mdl="gemini-4-carbon-high",
            norm_session_policy="auto",
            prompt="continue",
            target_files=None,
            anchors=None,
            prompt_notes=notes_diff,
        )
        self.assertEqual(cid_diff, "")
        self.assertEqual(route_diff.action, "new")
        self.assertTrue(any("切换为" in n for n in notes_diff))

    def test_resume_cache_miss_emits_soft_note_without_forcing_rotation(self) -> None:
        now = time.time()
        miss_sess = {
            "engine": "agy",
            "contextSource": "observed",
            "lastCallInputTokens": 40_000,
            "updatedTs": now - 60.0,
            "lastStatus": "completed",
            "lastResumeCacheMiss": True,
        }
        d_miss = decide_session_route(
            policy="auto",
            engine="agy",
            prev_sess=miss_sess,
            conv_id="thr_miss",
            project_root=self.repo,
            now_ts=now,
        )
        self.assertEqual(d_miss.action, "resume")
        self.assertEqual(d_miss.effective_conv_id, "thr_miss")
        self.assertIn("缓存命中率低于 50%", d_miss.note)

        # Non-bool persisted values must not falsely emit the soft cache-miss note
        for non_bool in ("false", "true", 1, 0, None):
            d_non_bool = decide_session_route(
                policy="auto",
                engine="agy",
                prev_sess={**miss_sess, "lastResumeCacheMiss": non_bool},
                conv_id="thr_non_bool",
                project_root=self.repo,
                now_ts=now,
            )
            self.assertEqual(d_non_bool.action, "resume")
            self.assertEqual(d_non_bool.note, "")

        # End-to-end persistence of lastResumeCacheMiss across new -> resumed(miss) -> resumed(with soft note)
        mgr = MultiEngineManager(self.state)
        fake_quota = AsyncMock(return_value={"agy5h": 92})
        captured_cids: list[str] = []

        async def fake_turn1(**kwargs):
            captured_cids.append(str(kwargs.get("conversation_id") or ""))
            return {
                "status": "completed",
                "threadId": "cm_thr_1",
                "assistantText": "Turn 1.",
                "tokenUsage": {"input_tokens": 10_000, "cache_read_tokens": 0, "output_tokens": 50},
                "cumulativeTokenUsage": {"input_tokens": 10_000, "cache_read_tokens": 0, "output_tokens": 50},
            }

        async def fake_turn2(**kwargs):
            captured_cids.append(str(kwargs.get("conversation_id") or ""))
            on_tok = kwargs.get("on_token_usage")
            if callable(on_tok):
                # 10% cache hit (< 50% threshold) on resumed call
                on_tok({"input_tokens": 12_000, "cache_read_tokens": 1_200, "output_tokens": 50})
            return {
                "status": "completed",
                "threadId": "cm_thr_1",
                "assistantText": "Turn 2 cache miss.",
                "tokenUsage": {"input_tokens": 12_000, "cache_read_tokens": 1_200, "output_tokens": 50},
                "cumulativeTokenUsage": {"input_tokens": 22_000, "cache_read_tokens": 1_200, "output_tokens": 100},
            }

        async def fake_turn3(**kwargs):
            captured_cids.append(str(kwargs.get("conversation_id") or ""))
            return {
                "status": "completed",
                "threadId": "cm_thr_1",
                "assistantText": "Turn 3 resumed.",
                "tokenUsage": {"input_tokens": 8_000, "cache_read_tokens": 6_000, "output_tokens": 50},
                "cumulativeTokenUsage": {"input_tokens": 30_000, "cache_read_tokens": 7_200, "output_tokens": 150},
            }

        with patch.object(job_runner, "run_agy_headless", side_effect=fake_turn1), patch.object(
            mgr, "_capture_post_run_quota", fake_quota
        ):
            r1 = asyncio.run(
                mgr.start_job(
                    project_id="demo", project_root=self.repo, prompt="turn 1",
                    engine="agy", readonly=True, effort="low", explicit_override=True, wait_sec=10,
                )
            )
        self.assertEqual(r1["status"], "completed")
        self.assertFalse(mgr._get_session_entry("cm_thr_1")["lastResumeCacheMiss"])

        with patch.object(job_runner, "run_agy_headless", side_effect=fake_turn2), patch.object(
            mgr, "_capture_post_run_quota", fake_quota
        ):
            r2 = asyncio.run(
                mgr.start_job(
                    project_id="demo", project_root=self.repo, prompt="turn 2",
                    engine="agy", readonly=True, effort="low", conversation_id="cm_thr_1",
                    explicit_override=True, session_policy="auto", wait_sec=10,
                )
            )
        self.assertEqual(r2["status"], "completed")
        self.assertEqual(captured_cids[1], "cm_thr_1")
        self.assertNotIn("shadowCost", mgr._jobs[r2["jobId"]]["sessionRoute"])
        sess1_after = mgr._get_session_entry("cm_thr_1")
        self.assertTrue(sess1_after["firstCallUsageReliable"])
        self.assertLess(sess1_after["firstCallCacheHitPct"], RESUME_CACHE_MISS_THRESHOLD_PCT)
        self.assertTrue(sess1_after["lastResumeCacheMiss"])

        with patch.object(job_runner, "run_agy_headless", side_effect=fake_turn3), patch.object(
            mgr, "_capture_post_run_quota", fake_quota
        ):
            r3 = asyncio.run(
                mgr.start_job(
                    project_id="demo", project_root=self.repo, prompt="turn 3",
                    engine="agy", readonly=True, effort="low", conversation_id="cm_thr_1",
                    explicit_override=True, session_policy="auto", wait_sec=10,
                )
            )
        self.assertEqual(r3["status"], "completed")
        self.assertEqual(captured_cids[2], "cm_thr_1")
        self.assertEqual(mgr._jobs[r3["jobId"]]["sessionRoute"]["action"], "resume")
        self.assertTrue(any("缓存命中率低于 50%" in n for n in mgr._jobs[r3["jobId"]]["notes"]))


if __name__ == "__main__":
    unittest.main()
