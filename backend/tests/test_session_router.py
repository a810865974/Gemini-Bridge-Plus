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

from gemini_bridge.gembridge_ext.multi_engine import manager as manager_mod
from gemini_bridge.gembridge_ext.multi_engine.delegate_guard import collect_session_facts
from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager
from gemini_bridge.gembridge_ext.multi_engine.session_router import (
    AUTO_ROTATE_CONTEXT_TOKENS,
    AUTO_ROTATE_IDLE_SECONDS,
    decide_session_route,
    detect_stale_observed_files,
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

        # Observed high context -> auto-rotate with handoff
        high_ctx = {**healthy, "lastCallInputTokens": AUTO_ROTATE_CONTEXT_TOKENS}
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

        # gemini_web auto always resumes (never auto-rotates on CLI heuristics)
        d_gw = decide_session_route(
            policy="auto",
            engine="gemini_web",
            prev_sess=idle_sess,
            conv_id="gw_1",
            project_root=self.repo,
            now_ts=now,
        )
        self.assertEqual(d_gw.action, "resume")
        self.assertEqual(d_gw.effective_conv_id, "gw_1")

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

        with patch.object(manager_mod, "run_agy_headless", side_effect=fake_agy_turn1), patch.object(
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

        with patch.object(manager_mod, "run_agy_headless", side_effect=fake_agy_turn2), patch.object(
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
        with patch.object(manager_mod, "run_agy_headless", side_effect=fake_agy_turn1), patch.object(
            manager_mod, "capture_baselines", return_value={"_test": True}
        ), patch.object(
            manager_mod, "collect_changes", return_value=(fake_diff, [])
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
        with patch.object(manager_mod, "run_agy_headless", side_effect=fake_agy_turn2), patch.object(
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

        with patch.object(manager_mod, "run_agy_headless", side_effect=fake_agy), patch.object(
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
        lock = manager_mod._get_write_lock(self.repo)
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


if __name__ == "__main__":
    unittest.main()
