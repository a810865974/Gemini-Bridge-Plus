"""Unit tests for Phase-2 Progress-Lease watchdog, execution_plan, and mid-flight gate."""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gemini_bridge.gembridge_ext.multi_engine.delegate_guard import (
    evaluate_delegate_guard,
    validate_execution_plan,
)
from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager
from gemini_bridge.gembridge_ext.multi_engine.progress_watchdog import (
    ProgressLeaseWatchdog,
    format_budget_hint,
    normalize_error_fingerprint,
)


def _make_repo(root: Path) -> None:
    (root / "backend" / "app").mkdir(parents=True, exist_ok=True)
    (root / "backend" / "tests").mkdir(parents=True, exist_ok=True)
    (root / "docs").mkdir(parents=True, exist_ok=True)
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    for i in range(1, 10):
        (root / "backend" / "app" / f"mod_{i}.py").write_text(
            f"def fn_{i}():\n    return {i}\n",
            encoding="utf-8",
        )
    for i in range(1, 4):
        (root / "backend" / "tests" / f"test_mod_{i}.py").write_text(
            f"def test_fn_{i}():\n    assert True\n",
            encoding="utf-8",
        )
    (root / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
    (root / "scripts" / "tool.py").write_text("print('hi')\n", encoding="utf-8")


class TestProgressWatchdog(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.repo = self.tmp_path / "repo"
        self.state = self.tmp_path / "state"
        self.repo.mkdir()
        self.state.mkdir()
        _make_repo(self.repo)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_read_grace_and_target_coverage_resets_stall(self) -> None:
        wd = ProgressLeaseWatchdog(["a.py", "b.py"])
        self.assertEqual(wd.read_grace_steps, 5)  # 2 + 3
        self.assertEqual(wd.hard_step_fuse, 24)

        # 5 read steps stay inside grace period -> stall_steps == 0
        for _ in range(5):
            dec = wd.record_step("read")
            self.assertFalse(dec.tripped)
        self.assertEqual(wd.stall_steps, 0)

        # 4 stall steps after grace -> still not tripped (<5)
        for _ in range(4):
            dec = wd.record_step("read")
            self.assertFalse(dec.tripped)
        self.assertEqual(wd.stall_steps, 4)

        # Touching a newly covered declared target resets stall_steps to 0!
        dec = wd.record_file_change("a.py", content_hash="h1")
        self.assertFalse(dec.tripped)
        self.assertEqual(wd.stall_steps, 0)

    def test_stall_trips_after_five_idle_steps_post_grace(self) -> None:
        wd = ProgressLeaseWatchdog(["a.py"])
        # Grace = 1 + 3 = 4 steps
        for _ in range(4):
            self.assertFalse(wd.record_step("read").tripped)
        for _ in range(4):
            self.assertFalse(wd.record_step("read").tripped)
        dec = wd.record_step("read")
        self.assertTrue(dec.tripped)
        self.assertEqual(dec.reason, "stall")

    def test_churn_edit_count_and_aba_oscillation(self) -> None:
        # 1. Cumulative >= 4 edits to same file
        wd_cnt = ProgressLeaseWatchdog(["a.py"])
        self.assertFalse(wd_cnt.record_file_change("a.py", content_hash="h1").tripped)
        self.assertFalse(wd_cnt.record_file_change("a.py", content_hash="h2").tripped)
        self.assertFalse(wd_cnt.record_file_change("a.py", content_hash="h3").tripped)
        dec_cnt = wd_cnt.record_file_change("a.py", content_hash="h4")
        self.assertTrue(dec_cnt.tripped)
        self.assertEqual(dec_cnt.reason, "churn")

        # 2. A -> B -> A oscillation trips immediately on 3rd state
        wd_osc = ProgressLeaseWatchdog(["a.py"])
        self.assertFalse(wd_osc.record_file_change("a.py", content_hash="hash_A").tripped)
        self.assertFalse(wd_osc.record_file_change("a.py", content_hash="hash_B").tripped)
        dec_osc = wd_osc.record_file_change("a.py", content_hash="hash_A")
        self.assertTrue(dec_osc.tripped)
        self.assertEqual(dec_osc.reason, "churn")
        self.assertIn("A -> B -> A", dec_osc.detail)

    def test_error_fingerprint_loop_and_progress_on_changed_error(self) -> None:
        fp1 = normalize_error_fingerprint(
            "2026-12-14T10:00:01Z File C:\\Users\\me\\AppData\\Local\\Temp\\run_1.py:42: TypeError: bad arg at 0x7ff1234"
        )
        fp2 = normalize_error_fingerprint(
            "2026-12-14T10:01:55Z File C:\\Users\\me\\AppData\\Local\\Temp\\run_9.py:88: TypeError: bad arg at 0x7ff9999"
        )
        self.assertEqual(fp1, fp2)

        # Different error changes reset consecutive count and clear stall
        wd = ProgressLeaseWatchdog(["a.py"])
        self.assertFalse(wd.record_command_result(1, "TypeError: foo at line 10").tripped)
        self.assertFalse(wd.record_command_result(1, "TypeError: foo at line 20").tripped)
        self.assertFalse(wd.record_command_result(1, "ValueError: bar at line 30").tripped)
        self.assertEqual(wd.consecutive_same_error, 1)
        self.assertEqual(wd.stall_steps, 0)
        # Transition failed -> succeeded also clears stall
        self.assertFalse(wd.record_command_result(0, "OK").tripped)
        self.assertEqual(wd.stall_steps, 0)

        # Same error 3 times in a row trips error_loop
        self.assertFalse(wd.record_command_result(1, "AssertionError: x != y at line 12").tripped)
        self.assertFalse(wd.record_command_result(1, "AssertionError: x != y at line 99").tripped)
        dec = wd.record_command_result(1, "AssertionError: x != y at line 105")
        self.assertTrue(dec.tripped)
        self.assertEqual(dec.reason, "error_loop")

    def test_unplanned_scope_creep_ignores_lockfiles_and_pycache(self) -> None:
        wd = ProgressLeaseWatchdog(["a.py", "b.py", "c.py"])  # threshold = max(3, ceil(1.05)) = 3
        self.assertFalse(wd.record_file_change("package-lock.json", content_hash="l1").tripped)
        self.assertFalse(wd.record_file_change("backend/__pycache__/a.cpython-311.pyc", content_hash="p1").tripped)
        self.assertFalse(wd.record_file_change("extra1.py", content_hash="e1").tripped)
        self.assertFalse(wd.record_file_change("extra2.py", content_hash="e2").tripped)
        dec = wd.record_file_change("extra3.py", content_hash="e3")
        self.assertTrue(dec.tripped)
        self.assertEqual(dec.reason, "scope_creep")

    def test_budget_hint_format(self) -> None:
        hint = format_budget_hint(["a.py", "b.py"])
        self.assertIn("2 declared target file(s)", hint)
        self.assertIn("fails twice", hint)

    def test_execution_plan_rejects_pseudo_coupling_and_allows_true_coupling(self) -> None:
        # 1. Pseudo-coupling: disjoint dirs (docs/ vs scripts/) with lip-service depends_on
        pseudo_plan = [
            {"files": ["docs/guide.md"], "intent": "update docs"},
            {"files": ["scripts/tool.py"], "intent": "rewrite unrelated script", "depends_on": ["phase_1"]},
        ]
        with self.assertRaises(ValueError) as ctx_pseudo:
            validate_execution_plan(pseudo_plan, project_root=self.repo)
        self.assertIn("伪耦合", str(ctx_pseudo.exception))

        # 2. Missing depends_on on Phase 2 -> rejected
        missing_dep = [
            {"files": ["backend/app/mod_1.py"], "intent": "step 1"},
            {"files": ["backend/app/mod_2.py"], "intent": "step 2"},
        ]
        with self.assertRaises(ValueError):
            validate_execution_plan(missing_dep, project_root=self.repo)

        # 3. True coupling: 8 files (> Codex 6-file cap) split into 2 coupled phases -> allowed!
        coupled_plan = [
            {
                "files": [f"backend/app/mod_{i}.py" for i in range(1, 5)],
                "intent": "implement core module changes",
            },
            {
                "files": [
                    "backend/app/mod_5.py",
                    "backend/app/mod_6.py",
                    "backend/tests/test_mod_1.py",
                    "backend/tests/test_mod_2.py",
                ],
                "intent": "wire callers and add regression tests",
                "depends_on": ["phase_1"],
            },
        ]
        dec = evaluate_delegate_guard(
            engine="codex",
            prompt="coupled refactor across 8 files",
            project_root=self.repo,
            target_files=[f"backend/app/mod_{i}.py" for i in range(1, 7)]
            + ["backend/tests/test_mod_1.py", "backend/tests/test_mod_2.py"],
            anchors=None,
            effort="medium",
            effort_policy="auto",
            prev_sess=None,
            effective_conv_id="",
            quotas_5h={"codex": 80, "agy": 80},
            execution_plan=coupled_plan,
        )
        self.assertEqual(len(dec.normalized_plan), 2)
        self.assertEqual(len(dec.effective_files), 8)

    def test_mid_flight_gate_continues_when_healthy_and_pauses_on_heavy_bleed(self) -> None:
        coupled_plan = [
            {
                "files": [f"backend/app/mod_{i}.py" for i in range(1, 5)],
                "intent": "phase 1 core",
            },
            {
                "files": [
                    "backend/app/mod_5.py",
                    "backend/app/mod_6.py",
                    "backend/tests/test_mod_1.py",
                ],
                "intent": "phase 2 tests",
                "depends_on": ["phase_1"],
            },
        ]

        # Case A: Phase 1 delta_5h = 3.0% (< 8.0%) -> auto-resumes thread for Phase 2
        mgr_ok = MultiEngineManager(self.state)
        mgr_ok._latest_5h_quota["codex"] = 80
        seen_threads: list[str] = []

        async def fake_run_ok(**kwargs):
            seen_threads.append(kwargs.get("thread_id", ""))
            return {
                "status": "completed",
                "threadId": "thr_phase_ok",
                "assistantText": f"done call {len(seen_threads)}",
                "tokenUsage": {"inputTokens": 12_000, "outputTokens": 400, "totalTokens": 12_400},
                "cumulativeTokenUsage": {"inputTokens": 12_000 * len(seen_threads), "outputTokens": 400, "totalTokens": 12_400 * len(seen_threads)},
            }

        quota_seq_ok = AsyncMock(side_effect=[{"codex5h": 77}, {"codex5h": 75}])
        with patch.object(mgr_ok.codex, "run_turn", side_effect=fake_run_ok), patch.object(
            mgr_ok, "_capture_post_run_quota", quota_seq_ok
        ):
            res_ok = asyncio.run(
                mgr_ok.start_job(
                    project_id="demo",
                    project_root=self.repo,
                    prompt="two-phase coupled work",
                    engine="codex",
                    readonly=False,
                    effort="medium",
                    execution_plan=coupled_plan,
                    wait_sec=10,
                )
            )
        self.assertEqual(res_ok["status"], "completed")
        self.assertEqual(seen_threads, ["", "thr_phase_ok"])
        self.assertIn("[Phase 1/2]", res_ok["digest"])
        self.assertIn("[Phase 2/2]", res_ok["digest"])

        # Case B: Phase 1 delta_5h = 9.0% (>= 8.0%) -> Mid-Flight Gate pauses before Phase 2
        mgr_stop = MultiEngineManager(self.state)
        mgr_stop._latest_5h_quota["codex"] = 80
        stop_calls = 0

        async def fake_run_stop(**kwargs):
            nonlocal stop_calls
            stop_calls += 1
            return {
                "status": "completed",
                "threadId": "thr_phase_stop",
                "assistantText": "phase 1 done",
                "tokenUsage": {"inputTokens": 30_000, "outputTokens": 900, "totalTokens": 30_900},
                "cumulativeTokenUsage": {"inputTokens": 30_000, "outputTokens": 900, "totalTokens": 30_900},
            }

        quota_seq_stop = AsyncMock(return_value={"codex5h": 71})  # 80 -> 71 = 9% bleed!
        with patch.object(mgr_stop.codex, "run_turn", side_effect=fake_run_stop), patch.object(
            mgr_stop, "_capture_post_run_quota", quota_seq_stop
        ):
            res_stop = asyncio.run(
                mgr_stop.start_job(
                    project_id="demo",
                    project_root=self.repo,
                    prompt="two-phase heavy bleed",
                    engine="codex",
                    readonly=False,
                    effort="medium",
                    execution_plan=coupled_plan,
                    wait_sec=10,
                )
            )
        self.assertEqual(stop_calls, 1)
        self.assertEqual(res_stop["status"], "completed")
        self.assertIn("中途油表闸门", res_stop["digest"])


if __name__ == "__main__":
    unittest.main()
