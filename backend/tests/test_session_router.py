"""Unit tests for Phase 3: telemetry-driven session routing, stale-file detection, and handoff rotation."""
from __future__ import annotations

import asyncio
import os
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
    AGY_CONTROLLED_RESUME_MAX_IDLE_SECONDS,
    AGY_CONTROLLED_RESUME_MAX_TOKENS,
    AUTO_ROTATE_CONTEXT_TOKENS,
    AUTO_ROTATE_IDLE_SECONDS,
    RESUME_CACHE_MISS_THRESHOLD_PCT,
    _format_rotation_note,
    decide_session_route,
    detect_stale_observed_files,
    estimate_session_cost,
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

    def _stat_meta(self, fp: Path) -> dict[str, object]:
        st = os.stat(fp)
        return {"mtimeNs": str(st.st_mtime_ns), "size": int(st.st_size)}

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
            "observedReadFiles": {"src/alpha.py": self._stat_meta(self.alpha)},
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

    def test_auto_policy_signals_context_idle_failed_and_stale_files(self) -> None:
        now = time.time()
        healthy = {
            "engine": "agy",
            "contextSource": "observed",
            "lastCallInputTokens": 45_000,
            "updatedTs": now - 120,
            "lastStatus": "completed",
            "lastDigest": "All good.",
            "observedReadFiles": {"src/alpha.py": self._stat_meta(self.alpha)},
        }

        # Healthy session -> resume
        d_ok = decide_session_route(
            policy="auto",
            engine="agy",
            prev_sess=healthy,
            conv_id="thr_1",
            project_root=self.repo,
            tracked_files=["src/alpha.py"],
            now_ts=now,
        )
        self.assertEqual(d_ok.action, "resume")
        self.assertEqual(d_ok.effective_conv_id, "thr_1")

        # Unknown contextSource with high number must NOT auto-rotate on context_high
        unknown_ctx = {**healthy, "contextSource": "unknown", "lastCallInputTokens": 250_000}
        d_unk = decide_session_route(
            policy="auto",
            engine="agy",
            prev_sess=unknown_ctx,
            conv_id="thr_1",
            project_root=self.repo,
            tracked_files=["src/alpha.py"],
            now_ts=now,
        )
        self.assertEqual(d_unk.action, "resume")

        # Observed high context -> auto-rotate with handoff (AGY hard cap 450k; Codex 180k)
        high_ctx = {**healthy, "lastCallInputTokens": AGY_CONTROLLED_RESUME_MAX_TOKENS}
        d_ctx = decide_session_route(
            policy="auto",
            engine="agy",
            prev_sess=high_ctx,
            conv_id="thr_1",
            project_root=self.repo,
            tracked_files=["src/alpha.py"],
            now_ts=now,
        )
        self.assertEqual(d_ctx.action, "fresh_with_handoff")
        self.assertIn("context_high", d_ctx.reasons)

        # Idle expired -> auto-rotate with handoff
        idle_sess = {**healthy, "updatedTs": now - AUTO_ROTATE_IDLE_SECONDS - 10}
        d_idle = decide_session_route(
            policy="auto",
            engine="codex",
            prev_sess=idle_sess,
            conv_id="thr_1",
            project_root=self.repo,
            tracked_files=["src/alpha.py"],
            now_ts=now,
        )
        self.assertEqual(d_idle.action, "fresh_with_handoff")
        self.assertIn("idle_expired", d_idle.reasons)

        # Previous failed -> auto-rotate with handoff
        failed_sess = {**healthy, "lastStatus": "failed"}
        d_fail = decide_session_route(
            policy="auto",
            engine="codex",
            prev_sess=failed_sess,
            conv_id="thr_1",
            project_root=self.repo,
            now_ts=now,
        )
        self.assertEqual(d_fail.action, "fresh_with_handoff")
        self.assertIn("prev_failed", d_fail.reasons)

        # External modification of observed target file -> stale_observed_files
        self.alpha.write_text("print('alpha modified externally')\n", encoding="utf-8")
        stale = detect_stale_observed_files(healthy, self.repo)
        self.assertEqual(stale, ["src/alpha.py"])
        d_stale = decide_session_route(
            policy="auto",
            engine="agy",
            prev_sess=healthy,
            conv_id="thr_1",
            project_root=self.repo,
            tracked_files=["src/alpha.py"],
            now_ts=now,
        )
        self.assertEqual(d_stale.action, "fresh_with_handoff")
        self.assertIn("stale_observed_files", d_stale.reasons)
        self.assertIn("src/alpha.py", d_stale.handoff_block)

        # gemini_web auto rotates to fresh_clean when idle >= 30min; explicit resume still forces reuse
        d_gw = decide_session_route(
            policy="auto",
            engine="gemini_web",
            prev_sess=idle_sess,
            conv_id="gw_1",
            project_root=self.repo,
            now_ts=now,
        )
        self.assertEqual(d_gw.action, "fresh_clean")
        self.assertEqual(d_gw.effective_conv_id, "")
        self.assertIn("idle_expired", d_gw.reasons)

        d_gw_resume = decide_session_route(
            policy="resume",
            engine="gemini_web",
            prev_sess=idle_sess,
            conv_id="gw_1",
            project_root=self.repo,
            now_ts=now,
        )
        self.assertEqual(d_gw_resume.action, "resume")
        self.assertEqual(d_gw_resume.effective_conv_id, "gw_1")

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
            on_file_read = kwargs.get("on_file_read")
            if callable(on_file_read):
                on_file_read({"path": "src/alpha.py"})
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

        # Externally modify src/alpha.py so auto policy detects stale_observed_files
        self.alpha.write_text("print('alpha changed outside')\n", encoding="utf-8")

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
                    session_policy="auto",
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
        self.assertIn("stale_observed_files", job2["sessionRoute"]["reasons"])

        # Persisted rotated session preserves lineageId, increments lineageRetryRound, and records rotatedFrom
        sess2 = mgr._get_session_entry("agy_thr_rotated")
        self.assertIsNotNone(sess2)
        self.assertEqual(sess2["lineageId"], "agy_thr_origin")
        self.assertEqual(sess2["lineageRetryRound"], 1)
        self.assertEqual(sess2["rotatedFrom"], "agy_thr_origin")
        self.assertIsNone(sess2["resumeIdleSeconds"])
        self.assertEqual(sess2["turnCount"], 1)

    def test_self_edit_modify_and_delete_do_not_trigger_false_stale_rotation(self) -> None:
        mgr = MultiEngineManager(self.state)
        fake_quota = AsyncMock(return_value={"agy5h": 92})
        captured_cids: list[str] = []

        async def fake_agy_turn1(**kwargs):
            captured_cids.append(str(kwargs.get("conversation_id") or ""))
            on_file_read = kwargs.get("on_file_read")
            if callable(on_file_read):
                on_file_read({"path": "src/alpha.py"})
                on_file_read({"path": "src/beta.py"})
            # Simulate agent modifying alpha.py and deleting beta.py during Turn 1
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
        self.assertIn("src/alpha.py", sess1["observedReadFiles"])
        self.assertNotIn("src/beta.py", sess1["observedReadFiles"])

        # Turn 2 must resume cleanly (NOT falsely rotate on stale_observed_files)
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

    def test_estimate_session_cost_difficulty_cache_and_breakeven(self) -> None:
        base_sess = {
            "engine": "agy",
            "contextSource": "observed",
            "lastCallInputTokens": 260_000,
            "firstCallUsageReliable": True,
            "firstCallCacheHitPct": 90.0,
        }
        low_est = estimate_session_cost("agy", base_sess, effort="low", readonly=True, tracked_files=["a.py"])
        med_est = estimate_session_cost("agy", base_sess, effort="medium", tracked_files=["a.py", "b.py"])
        high_est = estimate_session_cost("agy", base_sess, effort="high", tracked_files=["a.py"])
        many_files_est = estimate_session_cost(
            "agy", base_sess, effort="low", readonly=True, tracked_files=[f"f{i}.py" for i in range(6)]
        )

        self.assertEqual(low_est["difficulty"], "low")
        self.assertEqual(low_est["expectedSteps"], 2)
        self.assertEqual(low_est["recommendedAction"], "resume")
        self.assertLess(low_est["resumeCostEst"], low_est["freshCostEst"])

        self.assertEqual(med_est["difficulty"], "medium")
        self.assertEqual(med_est["expectedSteps"], 6)

        self.assertEqual(high_est["difficulty"], "high")
        self.assertEqual(high_est["expectedSteps"], 11)
        self.assertEqual(high_est["recommendedAction"], "fresh_with_handoff")
        self.assertGreater(high_est["resumeCostEst"], high_est["freshCostEst"])

        self.assertEqual(many_files_est["difficulty"], "high")

        # At 300k, low difficulty favors resume while high difficulty favors fresh_with_handoff
        high_ctx = {**base_sess, "lastCallInputTokens": 300_000}
        low_300 = estimate_session_cost("agy", high_ctx, effort="low", readonly=True, tracked_files=["a.py"])
        high_300 = estimate_session_cost("agy", high_ctx, effort="high", tracked_files=["a.py"])
        self.assertEqual(low_300["recommendedAction"], "resume")
        self.assertEqual(high_300["recommendedAction"], "fresh_with_handoff")
        self.assertLess(low_300["resumeCostEst"], high_300["resumeCostEst"])
        # Exact break-even algebra: C * ((1 - h) * (1 - alpha) + k * alpha)
        self.assertEqual(low_300["resumeCostEst"], round(300_000 * ((1.0 - 0.90) * (1.0 - 0.10) + 2 * 0.10)))

        # Unreliable telemetry falls back to engine prior (codex=0.90, agy=0.85)
        unreliable = {**base_sess, "firstCallUsageReliable": False, "firstCallCacheHitPct": 10.0}
        self.assertAlmostEqual(estimate_session_cost("agy", unreliable)["cacheHitEst"], 0.85, places=4)
        self.assertAlmostEqual(estimate_session_cost("codex", unreliable)["cacheHitEst"], 0.90, places=4)

        # Idle decay gently reduces hit estimate with a 0.1 floor
        decayed = estimate_session_cost("agy", base_sess, idle_seconds=1800.0)
        self.assertAlmostEqual(decayed["cacheHitEst"], 0.90 * 0.7, places=4)

        # Stale, idle-expired, or prior cache miss forces cacheHitEst to 0.0
        self.assertEqual(estimate_session_cost("agy", base_sess, stale=True)["cacheHitEst"], 0.0)
        self.assertEqual(
            estimate_session_cost("agy", base_sess, idle_seconds=AUTO_ROTATE_IDLE_SECONDS)["cacheHitEst"], 0.0
        )
        miss_est = estimate_session_cost("agy", {**base_sess, "lastResumeCacheMiss": True})
        self.assertEqual(miss_est["cacheHitEst"], 0.0)
        self.assertTrue(miss_est["prevCacheMiss"])

    def test_agy_controlled_resume_sampling_and_boundaries(self) -> None:
        now = time.time()
        sample_sess = {
            "engine": "agy",
            "contextSource": "observed",
            "lastCallInputTokens": 260_000,
            "firstCallUsageReliable": False,
            "updatedTs": now - 120.0,
            "lastStatus": "completed",
            "observedReadFiles": {"src/alpha.py": self._stat_meta(self.alpha)},
        }

        # Allowed at default 180k threshold: AGY 260k (< 450k), idle < 1200s, low difficulty recommends resume
        d_sample = decide_session_route(
            policy="auto",
            engine="agy",
            prev_sess=sample_sess,
            conv_id="agy_sample",
            project_root=self.repo,
            tracked_files=["src/alpha.py"],
            now_ts=now,
            effort="low",
            readonly=True,
        )
        self.assertEqual(d_sample.action, "resume")
        self.assertEqual(d_sample.effective_conv_id, "agy_sample")
        self.assertEqual(d_sample.reasons, ["agy_controlled_resume_sample"])
        self.assertIsNotNone(d_sample.shadow_cost)
        self.assertEqual(d_sample.shadow_cost["recommendedAction"], "resume")

        # Blocked: context >= 450k
        d_450 = decide_session_route(
            policy="auto",
            engine="agy",
            prev_sess={**sample_sess, "lastCallInputTokens": AGY_CONTROLLED_RESUME_MAX_TOKENS},
            conv_id="agy_sample",
            project_root=self.repo,
            tracked_files=["src/alpha.py"],
            now_ts=now,
            context_rotate_tokens=100_000,
            effort="low",
            readonly=True,
        )
        self.assertEqual(d_450.action, "fresh_with_handoff")
        self.assertIn("context_high", d_450.reasons)

        # Blocked: idle >= 1200s
        d_idle = decide_session_route(
            policy="auto",
            engine="agy",
            prev_sess={**sample_sess, "updatedTs": now - AGY_CONTROLLED_RESUME_MAX_IDLE_SECONDS},
            conv_id="agy_sample",
            project_root=self.repo,
            tracked_files=["src/alpha.py"],
            now_ts=now,
            context_rotate_tokens=100_000,
            effort="low",
            readonly=True,
        )
        self.assertEqual(d_idle.action, "fresh_with_handoff")
        self.assertIn("context_high", d_idle.reasons)

        # Blocked: high difficulty makes shadow_cost recommend fresh_with_handoff
        d_high = decide_session_route(
            policy="auto",
            engine="agy",
            prev_sess=sample_sess,
            conv_id="agy_sample",
            project_root=self.repo,
            tracked_files=["src/alpha.py"],
            now_ts=now,
            context_rotate_tokens=100_000,
            effort="high",
            readonly=False,
        )
        self.assertEqual(d_high.action, "fresh_with_handoff")
        self.assertEqual(d_high.shadow_cost["recommendedAction"], "fresh_with_handoff")

        # Blocked: invalid, missing, non-finite, or future updatedTs must not allow AGY controlled resume
        for bad_ts in (None, True, float("nan"), float("inf"), now + 60.0):
            bad_sess = dict(sample_sess)
            if bad_ts is None:
                bad_sess.pop("updatedTs", None)
            else:
                bad_sess["updatedTs"] = bad_ts
            d_bad_ts = decide_session_route(
                policy="auto",
                engine="agy",
                prev_sess=bad_sess,
                conv_id="agy_sample",
                project_root=self.repo,
                tracked_files=["src/alpha.py"],
                now_ts=now,
                effort="low",
                readonly=True,
            )
            self.assertEqual(d_bad_ts.action, "fresh_with_handoff")
            self.assertIn("context_high", d_bad_ts.reasons)

        # Codex keeps rotating on context_high while attaching shadow_cost
        d_codex = decide_session_route(
            policy="auto",
            engine="codex",
            prev_sess={**sample_sess, "engine": "codex"},
            conv_id="codex_thr",
            project_root=self.repo,
            tracked_files=["src/alpha.py"],
            now_ts=now,
            context_rotate_tokens=100_000,
            effort="low",
            readonly=True,
        )
        self.assertEqual(d_codex.action, "fresh_with_handoff")
        self.assertIn("context_high", d_codex.reasons)
        self.assertIsNotNone(d_codex.shadow_cost)

    def test_resume_cache_miss_triggers_immediate_rotation_and_persists(self) -> None:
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
        self.assertEqual(d_miss.action, "fresh_with_handoff")
        self.assertIn("resume_cache_miss", d_miss.reasons)
        self.assertIn("上轮续接缓存命中率过低，自动止损轮换", d_miss.note)
        self.assertIn(
            "上轮续接缓存命中率过低，自动止损轮换",
            _format_rotation_note("fresh_with_handoff", ["resume_cache_miss"], [], miss_sess),
        )

        # Non-bool persisted values must not falsely trigger resume_cache_miss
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
            self.assertNotIn("resume_cache_miss", d_non_bool.reasons)
            self.assertFalse(d_non_bool.shadow_cost["prevCacheMiss"])

        # End-to-end persistence of lastResumeCacheMiss across new -> resumed(miss) -> rotated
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
                "threadId": "cm_thr_2",
                "assistantText": "Turn 3 fresh.",
                "tokenUsage": {"input_tokens": 8_000, "cache_read_tokens": 0, "output_tokens": 50},
                "cumulativeTokenUsage": {"input_tokens": 8_000, "cache_read_tokens": 0, "output_tokens": 50},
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
        self.assertIn("shadowCost", mgr._jobs[r2["jobId"]]["sessionRoute"])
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
        self.assertEqual(captured_cids[2], "")
        self.assertEqual(mgr._jobs[r3["jobId"]]["sessionRoute"]["action"], "fresh_with_handoff")
        self.assertIn("resume_cache_miss", mgr._jobs[r3["jobId"]]["sessionRoute"]["reasons"])
        self.assertFalse(mgr._get_session_entry("cm_thr_2")["lastResumeCacheMiss"])


if __name__ == "__main__":
    unittest.main()
