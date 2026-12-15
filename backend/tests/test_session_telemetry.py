"""Unit tests for Phase 2 session telemetry: first-call cache, AGY usage/read hooks, and lineage persistence."""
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

from gemini_bridge.gembridge_ext.multi_engine import manager as manager_mod
from gemini_bridge.gembridge_ext.multi_engine.agy_runner import _agy_event
from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager, VALID_SESSION_POLICIES
from gemini_bridge.gembridge_ext.multi_engine.runtime import TurnRuntime
from gemini_bridge.gembridge_ext.multi_engine.usage import TurnUsage


class TestSessionTelemetry(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.repo = self.root / "repo"
        self.state.mkdir(parents=True, exist_ok=True)
        (self.repo / "src").mkdir(parents=True, exist_ok=True)
        (self.repo / "src" / "alpha.py").write_text("print('alpha')\n", encoding="utf-8")
        (self.repo / "src" / "beta.py").write_text("print('beta')\n", encoding="utf-8")
        self.outside_file = self.root / "outside.txt"
        self.outside_file.write_text("secret\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_codex_resume_first_call_zero_cache_then_high_cache(self) -> None:
        prev = {
            "lastCumulativeUsage": {
                "inputTokens": 20_000,
                "cachedInputTokens": 10_000,
                "outputTokens": 500,
                "totalTokens": 20_500,
            }
        }
        tu = TurnUsage("codex", prev)
        # Step 1: 0% cache hit
        tu.update(
            {"inputTokens": 25_000, "cachedInputTokens": 0, "outputTokens": 300, "totalTokens": 25_300},
            {"inputTokens": 45_000, "cachedInputTokens": 10_000, "outputTokens": 800, "totalTokens": 45_800},
        )
        # Step 2: 95% cache hit
        tu.update(
            {"inputTokens": 26_000, "cachedInputTokens": 24_700, "outputTokens": 400, "totalTokens": 26_400},
            {"inputTokens": 71_000, "cachedInputTokens": 34_700, "outputTokens": 1_200, "totalTokens": 72_200},
        )
        fields = tu.session_fields()
        self.assertEqual(fields["firstCallCacheHitPct"], 0.0)
        self.assertTrue(fields["firstCallUsageReliable"])
        self.assertEqual(fields["firstCallInputTokens"], 25_000)
        self.assertEqual(fields["firstCallCachedInputTokens"], 0)
        self.assertEqual(fields["lastCallInputTokens"], 26_000)
        self.assertEqual(fields["contextSource"], "observed")
        self.assertEqual(fields["contextConfidence"], "high")

    def test_agy_single_step_vs_summary_only_usage_and_read_hook(self) -> None:
        # Single-step AGY sample (raw != cumulative) -> observed/high & inp + cached
        tu_step = TurnUsage("agy", None)
        tu_step.update(
            {"input_tokens": 8_000, "cache_read_tokens": 12_000, "output_tokens": 200},
            None,
        )
        fields_step = tu_step.session_fields()
        self.assertEqual(fields_step["contextSource"], "observed")
        self.assertEqual(fields_step["contextConfidence"], "high")
        self.assertEqual(fields_step["lastCallInputTokens"], 20_000)
        self.assertFalse(fields_step["firstCallUsageReliable"])

        # Summary-only AGY sample (raw=None, cumulative=u) -> unknown/low & lastCallInputTokens is None
        tu_summary = TurnUsage("agy", None)
        tu_summary.update(
            None,
            {"input_tokens": 8_000, "cache_read_tokens": 12_000, "output_tokens": 200},
        )
        fields_summary = tu_summary.session_fields()
        self.assertEqual(fields_summary["contextSource"], "unknown")
        self.assertEqual(fields_summary["contextConfidence"], "low")
        self.assertIsNone(fields_summary["lastCallInputTokens"])
        self.assertEqual(fields_summary["turnConsumedInputTokens"], 20_000)

        # Verify _agy_event dispatches step usage as single-step, result usage as cumulative, and read_file via on_file_read
        read_events: list[dict] = []
        tu_wire = TurnUsage("agy", {"lastCumulativeUsage": {"inputTokens": 1_000, "cachedInputTokens": 0, "outputTokens": 50}})
        cumulative_box: list = [None]

        def _on_cum(raw):
            cumulative_box[0] = raw

        def _on_tok(raw):
            tu_wire.update(raw, cumulative_box[0])

        turn = TurnRuntime(
            "agy",
            "agy_s1",
            "gemini-4-neon-medium",
            on_text=None,
            on_progress=None,
            on_event=None,
            on_token_usage=_on_tok,
            on_cumulative_usage=_on_cum,
            on_file_read=read_events.append,
        )
        _agy_event(turn, {
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "state": "COMPLETED",
                "tool_name": "read_file",
                "tool_info": {"parameters": {"Path": "src/alpha.py"}},
                "usage": {"input_tokens": 3_000, "cache_read_tokens": 7_000, "output_tokens": 100},
            },
        })
        self.assertIsNone(tu_wire.total)
        self.assertTrue(tu_wire.session_fields()["usageGap"])
        self.assertEqual(tu_wire.last["inputTokens"], 3_000)
        _agy_event(turn, {
            "event": "result",
            "result": {
                "response": "done",
                "usage": {"input_tokens": 9_000, "cache_read_tokens": 21_000, "output_tokens": 300},
            },
        })
        self.assertEqual(read_events, [{"path": "src/alpha.py"}])
        turn_res = turn.result()
        self.assertIsNot(turn_res["tokenUsage"], turn_res["cumulativeTokenUsage"])
        self.assertEqual(turn_res["tokenUsage"]["input_tokens"], 3_000)
        self.assertEqual(turn_res["cumulativeTokenUsage"]["input_tokens"], 9_000)
        wire_fields = tu_wire.session_fields()
        self.assertEqual(wire_fields["contextSource"], "observed")
        self.assertEqual(wire_fields["lastCallInputTokens"], 10_000)
        self.assertEqual(wire_fields["lastUsage"]["inputTokens"], 3_000)
        self.assertEqual(wire_fields["lastUsage"]["cachedInputTokens"], 7_000)
        self.assertEqual(wire_fields["lastCumulativeUsage"]["inputTokens"], 9_000)
        self.assertFalse(wire_fields["usageGap"])
        self.assertTrue(wire_fields["firstCallUsageReliable"])
        self.assertEqual(wire_fields["firstCallInputTokens"], 10_000)
        self.assertEqual(wire_fields["firstCallCachedInputTokens"], 7_000)
        self.assertEqual(wire_fields["firstCallCacheHitPct"], 70.0)

    def test_manager_persists_lineage_telemetry_observed_reads_and_session_policy(self) -> None:
        self.assertEqual(
            VALID_SESSION_POLICIES,
            {"auto", "resume", "fresh_with_handoff", "fresh_clean"},
        )
        mgr = MultiEngineManager(self.state)
        fake_quota = AsyncMock(return_value={"agy5h": 95})

        async def fake_agy_turn1(**kwargs):
            on_file_read = kwargs.get("on_file_read")
            if callable(on_file_read):
                on_file_read({"path": "src/alpha.py"})
                on_file_read({"path": "src"})
                on_file_read({"path": str(self.outside_file)})
            on_tok = kwargs.get("on_token_usage")
            if callable(on_tok):
                on_tok({"input_tokens": 4_000, "cache_read_tokens": 0, "output_tokens": 150})
            return {
                "status": "completed",
                "threadId": "agy_thr_1",
                "assistantText": "Turn 1 completed.",
                "tokenUsage": {"input_tokens": 4_000, "cache_read_tokens": 0, "output_tokens": 150},
                "cumulativeTokenUsage": {"input_tokens": 4_000, "cache_read_tokens": 0, "output_tokens": 150},
            }

        async def fake_agy_turn2(**kwargs):
            on_file_read = kwargs.get("on_file_read")
            if callable(on_file_read):
                on_file_read({"path": "src/beta.py"})
            on_tok = kwargs.get("on_token_usage")
            if callable(on_tok):
                on_tok({"input_tokens": 2_000, "cache_read_tokens": 6_000, "output_tokens": 100})
            return {
                "status": "completed",
                "threadId": "agy_thr_1",
                "assistantText": "Turn 2 completed.",
                "tokenUsage": {"input_tokens": 2_000, "cache_read_tokens": 6_000, "output_tokens": 100},
                "cumulativeTokenUsage": {"input_tokens": 6_000, "cache_read_tokens": 6_000, "output_tokens": 250},
            }

        with patch.object(manager_mod, "run_agy_headless", side_effect=fake_agy_turn1), patch.object(
            mgr, "_capture_post_run_quota", fake_quota
        ):
            res1 = asyncio.run(
                mgr.start_job(
                    project_id="demo",
                    project_root=self.repo,
                    prompt="edit src/alpha.py",
                    engine="agy",
                    readonly=False,
                    effort="medium",
                    target_files=["src/alpha.py"],
                    explicit_override=True,
                    session_policy="fresh_with_handoff",
                    wait_sec=10,
                )
            )
        self.assertEqual(res1["status"], "completed")
        self.assertEqual(mgr._jobs[res1["jobId"]]["sessionPolicy"], "fresh_with_handoff")

        sess1 = mgr._get_session_entry("agy_thr_1")
        self.assertIsNotNone(sess1)
        self.assertEqual(sess1["lineageId"], "agy_thr_1")
        self.assertEqual(sess1["lineageRetryRound"], 0)
        self.assertEqual(sess1["lineageDiscussRound"], 0)
        self.assertEqual(sess1["rotatedFrom"], "")
        self.assertIsNone(sess1["resumeIdleSeconds"])
        self.assertEqual(sess1["lastStatus"], "completed")
        self.assertEqual(sess1["declaredFiles"], ["src/alpha.py"])
        self.assertIn("src/alpha.py", sess1["observedReadFiles"])
        self.assertNotIn("src", sess1["observedReadFiles"])
        self.assertNotIn("outside.txt", sess1["observedReadFiles"])
        alpha_meta = sess1["observedReadFiles"]["src/alpha.py"]
        self.assertIsInstance(alpha_meta["mtimeNs"], str)
        self.assertEqual(alpha_meta["size"], (self.repo / "src" / "alpha.py").stat().st_size)

        # Backdate updatedTs to verify resumeIdleSeconds calculation on resume
        sess1["updatedTs"] = time.time() - 45.0
        mgr._save_session_entry("agy_thr_1", sess1)

        with patch.object(manager_mod, "run_agy_headless", side_effect=fake_agy_turn2), patch.object(
            mgr, "_capture_post_run_quota", fake_quota
        ):
            res2 = asyncio.run(
                mgr.start_job(
                    project_id="demo",
                    project_root=self.repo,
                    prompt="follow up on src/beta.py",
                    engine="agy",
                    readonly=False,
                    effort="medium",
                    conversation_id="agy_thr_1",
                    target_files=["src/beta.py"],
                    explicit_override=True,
                    session_policy="invalid_policy_value",
                    wait_sec=10,
                )
            )
        self.assertEqual(res2["status"], "completed")
        self.assertEqual(mgr._jobs[res2["jobId"]]["sessionPolicy"], "auto")

        sess2 = mgr._get_session_entry("agy_thr_1")
        self.assertIsNotNone(sess2)
        self.assertEqual(sess2["lineageId"], "agy_thr_1")
        self.assertEqual(sess2["lineageRetryRound"], 1)
        self.assertEqual(sess2["lineageDiscussRound"], 0)
        self.assertEqual(sess2["rotatedFrom"], "")
        self.assertIsInstance(sess2["resumeIdleSeconds"], float)
        self.assertGreaterEqual(sess2["resumeIdleSeconds"], 40.0)
        self.assertEqual(sess2["lastStatus"], "completed")
        self.assertEqual(sess2["declaredFiles"], ["src/beta.py"])
        self.assertIn("src/alpha.py", sess2["observedReadFiles"])
        self.assertIn("src/beta.py", sess2["observedReadFiles"])
        self.assertIsInstance(sess2["observedReadFiles"]["src/beta.py"]["mtimeNs"], str)

        # Turn 3: resumed consult on same session must preserve lineageRetryRound=1 while incrementing lineageDiscussRound=1
        with patch.object(manager_mod, "run_agy_headless", side_effect=fake_agy_turn2), patch.object(
            mgr, "_capture_post_run_quota", fake_quota
        ):
            res3 = asyncio.run(
                mgr.start_job(
                    project_id="demo",
                    project_root=self.repo,
                    prompt="consult follow up",
                    engine="agy",
                    readonly=True,
                    effort="medium",
                    conversation_id="agy_thr_1",
                    explicit_override=True,
                    wait_sec=10,
                )
            )
        self.assertEqual(res3["status"], "completed")
        sess3 = mgr._get_session_entry("agy_thr_1")
        self.assertIsNotNone(sess3)
        self.assertEqual(sess3["lineageRetryRound"], 1)
        self.assertEqual(sess3["lineageDiscussRound"], 1)


if __name__ == "__main__":
    unittest.main()
