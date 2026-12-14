"""Unit tests for Phase-1 multi-engine delegate guardrails."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gemini_bridge.gembridge_ext.multi_engine.config import (
    get_multi_engine_config,
    save_multi_engine_config,
)
from gemini_bridge.gembridge_ext.multi_engine.delegate_guard import (
    AUTO_OUTLINE_MAX_CHARS,
    build_auto_outline_for_large_files,
    evaluate_delegate_guard,
    extract_verified_repo_paths,
    format_pilot_guard_watermark,
    resolve_engine_water_policy,
)
from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager


def _make_sample_repo(root: Path) -> None:
    (root / "backend" / "app").mkdir(parents=True, exist_ok=True)
    (root / "backend" / "tests").mkdir(parents=True, exist_ok=True)
    (root / "desktop_ui_v2").mkdir(parents=True, exist_ok=True)
    for i in range(1, 16):
        (root / "backend" / "app" / f"mod_{i}.py").write_text(
            f"def func_{i}():\n    return {i}\n",
            encoding="utf-8",
        )
    for i in range(1, 4):
        (root / "backend" / "tests" / f"test_mod_{i}.py").write_text(
            f"def test_case_{i}():\n    assert True\n",
            encoding="utf-8",
        )
    for i in range(1, 4):
        (root / "desktop_ui_v2" / f"view_{i}.js").write_text(
            f"export function render_{i}() {{ return {i}; }}\n",
            encoding="utf-8",
        )


class TestDelegateGuard(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.repo = self.tmp_path / "repo"
        self.state = self.tmp_path / "state"
        self.repo.mkdir()
        self.state.mkdir()
        _make_sample_repo(self.repo)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_asymmetric_file_limits_codex_6_vs_agy_12(self) -> None:
        files_6 = [f"backend/app/mod_{i}.py" for i in range(1, 7)]
        files_7 = [f"backend/app/mod_{i}.py" for i in range(1, 8)]
        files_12 = [f"backend/app/mod_{i}.py" for i in range(1, 13)]
        files_13 = [f"backend/app/mod_{i}.py" for i in range(1, 14)]

        # Codex allows 6, blocks 7 under abundant quota
        dec_c6 = evaluate_delegate_guard(
            engine="codex",
            prompt="update 6 files",
            project_root=self.repo,
            target_files=files_6,
            anchors=None,
            effort="medium",
            effort_policy="auto",
            prev_sess=None,
            effective_conv_id="",
            quotas_5h={"codex": 80, "agy": 80},
        )
        self.assertEqual(len(dec_c6.effective_files), 6)
        self.assertEqual(dec_c6.effort, "medium")

        with self.assertRaises(ValueError) as ctx_c7:
            evaluate_delegate_guard(
                engine="codex",
                prompt="update 7 files",
                project_root=self.repo,
                target_files=files_7,
                anchors=None,
                effort="medium",
                effort_policy="auto",
                prev_sess=None,
                effective_conv_id="",
                quotas_5h={"codex": 80, "agy": 80},
            )
        self.assertIn("suggested_batches=", str(ctx_c7.exception))

        # AGY allows 12, blocks 13 under abundant quota
        dec_a12 = evaluate_delegate_guard(
            engine="agy",
            prompt="update 12 files",
            project_root=self.repo,
            target_files=files_12,
            anchors=None,
            effort="high",
            effort_policy="auto",
            prev_sess=None,
            effective_conv_id="",
            quotas_5h={"codex": 80, "agy": 80},
        )
        self.assertEqual(len(dec_a12.effective_files), 12)
        self.assertEqual(dec_a12.effort, "high")

        with self.assertRaises(ValueError) as ctx_a13:
            evaluate_delegate_guard(
                engine="agy",
                prompt="update 13 files",
                project_root=self.repo,
                target_files=files_13,
                anchors=None,
                effort="medium",
                effort_policy="auto",
                prev_sess=None,
                effective_conv_id="",
                quotas_5h={"codex": 80, "agy": 80},
            )
        self.assertIn("suggested_batches=", str(ctx_a13.exception))

    def test_prompt_path_extraction_prevents_omitted_target_files_bypass(self) -> None:
        prompt = (
            "Please refactor https://example.com/fake.py and non_existent/ghost.py plus these real files: "
            "backend/app/mod_1.py, backend/app/mod_2.py, backend/app/mod_3.py, "
            "backend/app/mod_4.py, backend/app/mod_5.py, "
            "desktop_ui_v2/view_1.js, desktop_ui_v2/view_2.js, "
            "backend/tests/test_mod_1.py, backend/tests/test_mod_2.py."
        )
        extracted = extract_verified_repo_paths(prompt, self.repo)
        self.assertEqual(len(extracted), 9)
        self.assertNotIn("non_existent/ghost.py", extracted)

        with self.assertRaises(ValueError) as ctx:
            evaluate_delegate_guard(
                engine="codex",
                prompt=prompt,
                project_root=self.repo,
                target_files=None,
                anchors=None,
                effort="medium",
                effort_policy="auto",
                prev_sess=None,
                effective_conv_id="",
                quotas_5h={"codex": 90, "agy": 90},
            )
        msg = str(ctx.exception)
        self.assertIn("suggested_batches=", msg)
        raw_json = msg.split("suggested_batches=", 1)[1].splitlines()[0].strip()
        batches = json.loads(raw_json)
        self.assertTrue(len(batches) >= 2)
        self.assertTrue(all(len(b["files"]) <= 6 for b in batches))
        groups = {b["group"] for b in batches}
        self.assertIn("frontend", groups)
        self.assertIn("tests", groups)

    def test_four_tier_water_pressure_and_codex_high_effort_clamping(self) -> None:
        # Tier 1 (>55%): Codex high allowed for <=4 files, clamped for 5 files
        dec_hi_ok = evaluate_delegate_guard(
            engine="codex",
            prompt="edit 4",
            project_root=self.repo,
            target_files=[f"backend/app/mod_{i}.py" for i in range(1, 5)],
            anchors=None,
            effort="high",
            effort_policy="auto",
            prev_sess=None,
            effective_conv_id="",
            quotas_5h={"codex": 70, "agy": 80},
        )
        self.assertEqual(dec_hi_ok.effort, "high")

        dec_hi_clamp_5f = evaluate_delegate_guard(
            engine="codex",
            prompt="edit 5",
            project_root=self.repo,
            target_files=[f"backend/app/mod_{i}.py" for i in range(1, 6)],
            anchors=None,
            effort="high",
            effort_policy="auto",
            prev_sess=None,
            effective_conv_id="",
            quotas_5h={"codex": 70, "agy": 80},
        )
        self.assertEqual(dec_hi_clamp_5f.effort, "medium")
        self.assertTrue(any("钳位为 medium" in n for n in dec_hi_clamp_5f.notes))

        # Tier 2 (30%-55%): Codex max 4 files, clamps high -> medium even for 2 files
        dec_caution = evaluate_delegate_guard(
            engine="codex",
            prompt="edit 2",
            project_root=self.repo,
            target_files=["backend/app/mod_1.py", "backend/app/mod_2.py"],
            anchors=None,
            effort="high",
            effort_policy="auto",
            prev_sess=None,
            effective_conv_id="",
            quotas_5h={"codex": 53, "agy": 80},
        )
        self.assertEqual(dec_caution.effort, "medium")

        with self.assertRaises(ValueError):
            evaluate_delegate_guard(
                engine="codex",
                prompt="edit 5 in caution",
                project_root=self.repo,
                target_files=[f"backend/app/mod_{i}.py" for i in range(1, 6)],
                anchors=None,
                effort="medium",
                effort_policy="auto",
                prev_sess=None,
                effective_conv_id="",
                quotas_5h={"codex": 40, "agy": 80},
            )

        # Tier 3 (15%-30%): Codex max 3 files, live prefix 40_000
        p_surv = resolve_engine_water_policy("codex", 20)
        self.assertEqual((p_surv.tier, p_surv.max_files, p_surv.max_live_input_tokens, p_surv.cum_delta_5h_seal),
                         ("survival", 3, 40_000, 2.0))

        # Tier 4 (<15% redline): max 2 files, suggests switching to abundant other engine
        with self.assertRaises(ValueError) as ctx_red:
            evaluate_delegate_guard(
                engine="codex",
                prompt="edit 3 in redline",
                project_root=self.repo,
                target_files=["backend/app/mod_1.py", "backend/app/mod_2.py", "backend/app/mod_3.py"],
                anchors=None,
                effort="medium",
                effort_policy="auto",
                prev_sess=None,
                effective_conv_id="",
                quotas_5h={"codex": 10, "agy": 78},
                enabled_engines={"codex": True, "agy": True},
            )
        self.assertIn("改派 agy", str(ctx_red.exception))

    def test_session_reuse_seal_with_handoff_and_agy_hot_cache_allowed(self) -> None:
        # Codex cumDelta5h >= 6.0% blocks multi-file reuse and includes handoff_digest
        heavy_codex_sess = {
            "turnCount": 3,
            "lastTurnInputTokens": 85_000,
            "cumDelta5h": 6.5,
            "lastDelta5h": 3.5,
            "readFiles": ["backend/app/mod_1.py", "backend/app/mod_2.py"],
            "lastDigest": "Confirmed root cause in mod_1.py L42; plan is to add guard.",
        }
        with self.assertRaises(ValueError) as ctx_seal:
            evaluate_delegate_guard(
                engine="codex",
                prompt="continue editing 3 files",
                project_root=self.repo,
                target_files=["backend/app/mod_1.py", "backend/app/mod_2.py", "backend/app/mod_3.py"],
                anchors=None,
                effort="medium",
                effort_policy="auto",
                prev_sess=heavy_codex_sess,
                effective_conv_id="sess_codex_1",
                quotas_5h={"codex": 80, "agy": 80},
            )
        err = str(ctx_seal.exception)
        self.assertIn("handoff_digest:", err)
        self.assertIn("Confirmed root cause in mod_1.py L42", err)

        # Micro-fix (<=2 files, medium) on heavy session is allowed with soft note
        dec_micro = evaluate_delegate_guard(
            engine="codex",
            prompt="tiny follow-up fix",
            project_root=self.repo,
            target_files=["backend/app/mod_1.py"],
            anchors=None,
            effort="medium",
            effort_policy="auto",
            prev_sess=heavy_codex_sess,
            effective_conv_id="sess_codex_1",
            quotas_5h={"codex": 80, "agy": 80},
        )
        self.assertTrue(any("微修" in n for n in dec_micro.notes))

        # AGY hot cache (3% + 3% = 6% < 10%, 120K < 160K, overlapping files) is ALLOWED!
        agy_hot_sess = {
            "turnCount": 2,
            "lastTurnInputTokens": 120_000,
            "cumDelta5h": 6.0,
            "lastDelta5h": 3.0,
            "readFiles": ["backend/app/mod_1.py", "backend/app/mod_2.py", "backend/app/mod_3.py"],
            "lastDigest": "AGY hot cache analysis",
        }
        dec_agy = evaluate_delegate_guard(
            engine="agy",
            prompt="implement on hot cache",
            project_root=self.repo,
            target_files=["backend/app/mod_1.py", "backend/app/mod_2.py", "backend/app/mod_3.py"],
            anchors=None,
            effort="medium",
            effort_policy="auto",
            prev_sess=agy_hot_sess,
            effective_conv_id="sess_agy_1",
            quotas_5h={"codex": 80, "agy": 80},
        )
        self.assertEqual(dec_agy.effort, "medium")
        self.assertEqual(dec_agy.notes, [])

        # Disjoint readFiles on >=3 files triggers fresh-session block
        disjoint_sess = {
            "turnCount": 1,
            "lastTurnInputTokens": 20_000,
            "cumDelta5h": 1.0,
            "lastDelta5h": 1.0,
            "readFiles": ["desktop_ui_v2/view_1.js"],
            "lastDigest": "UI inspection",
        }
        with self.assertRaises(ValueError) as ctx_disjoint:
            evaluate_delegate_guard(
                engine="agy",
                prompt="edit unrelated backend files",
                project_root=self.repo,
                target_files=["backend/app/mod_1.py", "backend/app/mod_2.py", "backend/app/mod_3.py"],
                anchors=None,
                effort="medium",
                effort_policy="auto",
                prev_sess=disjoint_sess,
                effective_conv_id="sess_agy_2",
                quotas_5h={"codex": 80, "agy": 80},
            )
        self.assertIn("交集为 0", str(ctx_disjoint.exception))

    def test_auto_outline_injection_for_large_files_capped_at_2500_chars(self) -> None:
        # Create 4 large Python files (>300 lines each) with many functions
        large_files: list[str] = []
        for idx in range(1, 5):
            rel = f"backend/app/large_{idx}.py"
            body = "\n".join(
                f"def very_descriptive_function_name_{idx}_{n}():\n" + "    x = 1\n" * 18
                for n in range(1, 22)
            )
            (self.repo / rel).write_text(body, encoding="utf-8")
            large_files.append(rel)

        # Anchor large_1.py so it should be skipped by auto-outline
        block, outlined = build_auto_outline_for_large_files(
            effective_files=large_files + ["backend/app/mod_1.py"],
            anchors=[{"path": "backend/app/large_1.py", "lines": "1-30"}],
            project_root=self.repo,
        )
        self.assertNotIn("backend/app/large_1.py", outlined)
        self.assertNotIn("backend/app/mod_1.py", outlined)
        self.assertIn("backend/app/large_2.py", outlined)
        self.assertIn("def very_descriptive_function_name_2_1:L1", block)
        self.assertLessEqual(len(block), AUTO_OUTLINE_MAX_CHARS)

    def test_watermark_format(self) -> None:
        wm = format_pilot_guard_watermark(codex_5h=53, agy_5h=78, codex_enabled=True, agy_enabled=True)
        self.assertEqual(
            wm,
            "[PILOT_GUARD | codex5h=53% (<=4f, med) | agy5h=78% (<=12f, hot-cache OK)]",
        )
        wm_red = format_pilot_guard_watermark(codex_5h=10, agy_5h=80, codex_enabled=True, agy_enabled=False)
        self.assertEqual(wm_red, "[PILOT_GUARD | codex5h=10% (<=2f, REDLINE)]")

    def test_config_switch_and_manager_end_to_end_delta_persistence(self) -> None:
        cfg_default = get_multi_engine_config(self.state)
        self.assertTrue(cfg_default["delegateGuardrails"])

        mgr = MultiEngineManager(self.state)
        mgr._latest_5h_quota["codex"] = 80

        fake_run = AsyncMock(
            return_value={
                "status": "completed",
                "threadId": "thr_e2e_1",
                "assistantText": "Implemented changes cleanly.",
                "tokenUsage": {"inputTokens": 24_000, "outputTokens": 800, "totalTokens": 24_800},
                "cumulativeTokenUsage": {"inputTokens": 24_000, "outputTokens": 800, "totalTokens": 24_800},
            }
        )
        fake_quota = AsyncMock(return_value={"codex5h": 76, "codex7d": 90})

        with patch.object(mgr.codex, "run_turn", fake_run), patch.object(
            mgr, "_capture_post_run_quota", fake_quota
        ):
            res = asyncio.run(
                mgr.start_job(
                    project_id="demo",
                    project_root=self.repo,
                    prompt="edit mod_1.py",
                    engine="codex",
                    readonly=False,
                    effort="medium",
                    target_files=["backend/app/mod_1.py"],
                    wait_sec=10,
                )
            )
            self.assertEqual(res["status"], "completed")
            self.assertIn("[PILOT_GUARD |", res["pilotGuard"])

            sess = mgr._get_session_entry("thr_e2e_1")
            self.assertIsNotNone(sess)
            self.assertEqual(sess["lastTurnInputTokens"], 24_000)
            self.assertEqual(sess["lastDelta5h"], 4.0)
            self.assertEqual(sess["cumDelta5h"], 4.0)
            self.assertIn("backend/app/mod_1.py", sess["readFiles"])
            self.assertTrue(bool(sess["lastDigest"]))

        # Disabling delegateGuardrails allows >6 files on Codex
        save_multi_engine_config(self.state, {"delegateGuardrails": False})
        with patch.object(mgr.codex, "run_turn", fake_run), patch.object(
            mgr, "_capture_post_run_quota", fake_quota
        ):
            res_off = asyncio.run(
                mgr.start_job(
                    project_id="demo",
                    project_root=self.repo,
                    prompt="edit 8 files with guard off",
                    engine="codex",
                    readonly=False,
                    effort="high",
                    target_files=[f"backend/app/mod_{i}.py" for i in range(1, 9)],
                    wait_sec=10,
                )
            )
            self.assertEqual(res_off["status"], "completed")
            self.assertEqual(res_off["effort"], "high")


if __name__ == "__main__":
    unittest.main()
