"""Unit tests for Phase-1 multi-engine delegate guardrails."""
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

from gemini_bridge.control_store import Store
from gemini_bridge.gembridge_ext.multi_engine.config import (
    get_multi_engine_config,
    save_multi_engine_config,
)
from gemini_bridge.gembridge_ext.multi_engine.delegate_guard import (
    AUTO_OUTLINE_MAX_CHARS,
    build_auto_outline_for_large_files,
    build_write_tool_pilot_guard,
    evaluate_delegate_guard,
    format_pilot_guard_watermark,
    check_hard_limits,
    collect_file_facts,
    collect_session_facts,
    is_fast_path,
    resolve_effective_files,
)
from gemini_bridge.gembridge_ext.multi_engine.manager import (
    MultiEngineManager,
    _merge_replay_usage,
)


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

    def test_low_quota_and_session_deltas_do_not_change_effort_or_files(self) -> None:
        files = [f"backend/app/mod_{i}.py" for i in range(1, 14)]
        for engine in ("codex", "agy"):
            with self.subTest(engine=engine):
                decision = evaluate_delegate_guard(
                    engine=engine, prompt="edit backend/app/mod_14.py", project_root=self.repo,
                    target_files=files, anchors=None, effort="high",
                    prev_sess={"cumDelta5h": 90, "lastDelta5h": 30, "readFiles": ["other.js"]},
                    effective_conv_id="session",
                )
                self.assertEqual(decision.effort, "high")
                self.assertEqual(decision.effective_files, files + ["backend/app/mod_14.py"])
                self.assertEqual(decision.file_facts["all_files"], decision.effective_files)
                self.assertEqual(decision.session_facts["knownFiles"], ["other.js"])
                self.assertFalse(decision.fast_path)
                self.assertEqual(decision.notes, [])

    def test_file_sources_are_additive_and_keep_missing_paths(self) -> None:
        first, second = "backend/app/mod_1.py", "backend/app/mod_2.py"
        new, missing = "backend/app/new.py", "absent/ghost.py"
        args = dict(
            project_root=self.repo, target_files=[first],
            anchors=[{"path": first}, {"path": new}],
            prompt=f"edit {second}, {first}, {missing}. See https://example.com/fake.py",
        )
        facts = collect_file_facts(**args)
        self.assertEqual(facts["declared_targets"], [first])
        self.assertEqual(facts["anchor_files"], [first, new])
        self.assertEqual(facts["mentioned_files"], [second, first, missing])
        self.assertEqual(facts["all_files"], [first, new, second, missing])
        self.assertEqual(resolve_effective_files(**args), facts["all_files"])
        self.assertEqual([f["status"] for f in facts["files"]],
                         ["existing", "new_candidate", "existing", "missing"])
        self.assertEqual(facts["files"][0]["lines"], 2)
        self.assertEqual(facts["files"][0]["symbols"], ["def func_1:L1"])
        self.assertEqual(facts["out_of_root"], [])

    def test_out_of_root_from_every_source(self) -> None:
        outside = str(self.tmp_path / "outside.py")
        facts = collect_file_facts(
            prompt=r"edit ../prompt.py and ..\other.py", project_root=self.repo,
            target_files=["../target.py"], anchors=[{"path": outside}],
        )
        self.assertEqual(facts["all_files"], [])
        self.assertCountEqual(facts["out_of_root"], ["../target.py", outside, "../prompt.py", r"..\other.py"])
        with self.assertRaisesRegex(ValueError, r"\[Delegate Guard\]"):
            check_hard_limits(facts, 0)

    def test_file_and_prompt_limits_do_not_truncate(self) -> None:
        paths = [f"backend/app/item_{i}.py" for i in range(21)]
        facts = collect_file_facts(
            prompt=paths[-1], project_root=self.repo, target_files=paths[:-1], anchors=None,
        )
        self.assertEqual(facts["all_files"], paths)
        self.assertEqual(len(facts["files"]), 21)
        # Default has no hard file-count cap; explicit max_files still enforces if requested
        check_hard_limits(facts, 0)
        with self.assertRaisesRegex(ValueError, r"\[Delegate Guard\]"):
            check_hard_limits(facts, 0, max_files=20)
        at_limit = {"all_files": paths[:-1]}
        check_hard_limits(at_limit, 120_000)
        with self.assertRaisesRegex(ValueError, r"\[Delegate Guard\]"):
            check_hard_limits(at_limit, 120_001)

    def test_live_input_tokens_above_160k_warns_without_hard_blocking(self) -> None:
        session = {"lastTurnInputTokens": 300_000, "lastUsage": {"inputTokens": 400_000}}
        legacy = collect_session_facts(session, "id", "codex")
        self.assertIsNone(legacy["lastCallInputTokens"])
        self.assertEqual(legacy["turnConsumedInputTokens"], 300_000)
        session.update(lastCallInputTokens=160_001, turnConsumedInputTokens=250_000)
        codex = collect_session_facts(session, "id", "codex")
        self.assertEqual(codex["turnConsumedInputTokens"], 250_000)
        decision = evaluate_delegate_guard(
            engine="codex", prompt="edit backend/app/mod_1.py", project_root=self.repo,
            target_files=["backend/app/mod_1.py"], anchors=None, effort="medium",
            prev_sess=session, effective_conv_id="id",
        )
        self.assertTrue(any("160,001" in n for n in decision.notes))
        agy = collect_session_facts(session, "id", "agy")
        self.assertIsNone(agy["lastCallInputTokens"])

    def test_fast_path_boundaries(self) -> None:
        def fast(paths: list[str], effort: str = "medium", live: int | None = None) -> bool:
            facts = collect_file_facts(prompt="", project_root=self.repo, target_files=paths, anchors=None)
            return is_fast_path(facts, effort, {"lastCallInputTokens": live})

        pair = ["backend/app/mod_1.py", "backend/app/mod_2.py"]
        path = self.repo / pair[0]
        path.write_text("# line\n" * 1198, encoding="utf-8")
        self.assertTrue(fast(pair))
        self.assertTrue(fast(pair, live=80_000))
        self.assertFalse(fast(pair, live=80_001))
        for effort in ("high", "xhigh", "max", "ultra"):
            self.assertFalse(fast(pair, effort))
        self.assertFalse(fast([]))
        self.assertFalse(fast(["backend/app/new.py"]))
        self.assertFalse(fast(["absent/missing.py"]))
        self.assertFalse(fast([f"backend/app/mod_{i}.py" for i in range(2, 5)]))
        path.write_text("# line\n" * 1199, encoding="utf-8")
        self.assertFalse(fast(pair))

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

        facts = collect_file_facts(
            prompt="", project_root=self.repo, target_files=large_files, anchors=None,
        )
        self.assertEqual(len(facts["files"][0]["symbols"]), 8)
        self.assertEqual(facts["files"][0]["lines"], 419)

    def test_watermark_format(self) -> None:
        self.assertEqual(
            format_pilot_guard_watermark(codex_5h=45, agy_5h=70),
            "[PILOT_GUARD | codex5h=45% | agy5h=70% | web=on]",
        )
        self.assertEqual(
            format_pilot_guard_watermark(codex_5h=5, agy_enabled=False),
            "[PILOT_GUARD | codex5h=5% | agy=off | web=on]",
        )
        self.assertEqual(
            format_pilot_guard_watermark(codex_enabled=False),
            "[PILOT_GUARD | codex=off | agy5h=? | web=on]",
        )
        self.assertEqual(
            format_pilot_guard_watermark(codex_enabled=False, agy_enabled=False, gemini_web_enabled=True),
            "[PILOT_GUARD | codex=off | agy=off | web=on]",
        )
        self.assertEqual(
            format_pilot_guard_watermark(codex_enabled=False, agy_enabled=False, gemini_web_enabled=False),
            "[PILOT_GUARD | engines=off]",
        )
        self.assertEqual(
            format_pilot_guard_watermark(
                codex_enabled=False, agy_enabled=False, gemini_web_enabled=False, copilot_web_enabled=True
            ),
            "[PILOT_GUARD | codex=off | agy=off | web=off | cw=on]",
        )
        self.assertEqual(
            format_pilot_guard_watermark(
                codex_enabled=False, agy_enabled=False, gemini_web_enabled=False, copilot_web_enabled=False
            ),
            "[PILOT_GUARD | engines=off]",
        )
        save_multi_engine_config(
            self.state,
            {"codexEnabled": False, "agyEnabled": False, "geminiWebEnabled": False, "copilotWebEnabled": True},
        )
        self.assertIn("cw=on", build_write_tool_pilot_guard(self.state, changed_files=["a.py"]))
        save_multi_engine_config(
            self.state,
            {"codexEnabled": True, "agyEnabled": True, "geminiWebEnabled": True, "copilotWebEnabled": False},
        )
        self.assertIn("cw=off", build_write_tool_pilot_guard(self.state, changed_files=["a.py"]))

    async def _start_and_check_backfill(self, mgr, expected_quota, **kwargs):
        result = await mgr.start_job(**kwargs)
        # Keep the loop alive after done_ev so the usage update can finish.
        await asyncio.gather(*mgr._hud_summary_workers)
        job_id = result["jobId"]
        self.assertEqual(mgr._jobs[job_id]["quotaAfter"], expected_quota)
        rows = Store(self.state / "control.sqlite3").list_engine_usage(job_ids={job_id})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["quotaAfter"], expected_quota)
        return result

    def test_fixed_guard_and_manager_end_to_end_delta_persistence(self) -> None:
        cfg_default = get_multi_engine_config(self.state)
        self.assertNotIn("delegateGuardrails", cfg_default)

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
                self._start_and_check_backfill(
                    mgr, fake_quota.return_value,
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
            # Backfill must not rewrite the session saved at completion.
            self.assertEqual(sess["lastDelta5h"], 0.0)
            self.assertEqual(sess["cumDelta5h"], 0.0)
            self.assertIn("backend/app/mod_1.py", sess["readFiles"])
            self.assertTrue(bool(sess["lastDigest"]))

        saved = save_multi_engine_config(self.state, {"delegateGuardrails": False})
        self.assertNotIn("delegateGuardrails", saved)
        with patch.object(mgr.codex, "run_turn", fake_run), patch.object(
            mgr, "_capture_post_run_quota", fake_quota
        ):
            res_legacy = asyncio.run(
                mgr.start_job(
                    project_id="demo",
                    project_root=self.repo,
                    prompt="edit 8 files",
                    engine="codex",
                    readonly=False,
                    effort="high",
                    target_files=[f"backend/app/mod_{i}.py" for i in range(1, 9)],
                    wait_sec=10,
                )
            )
            self.assertEqual(res_legacy["status"], "completed")
            self.assertEqual(res_legacy["effort"], "high")
            self.assertIn("[PILOT_GUARD |", res_legacy["pilotGuard"])

    def test_merge_replay_usage_preserves_prior_attempt_tokens(self) -> None:
        first = {
            "inputTokens": 60_000,
            "cachedInputTokens": 30_000,
            "outputTokens": 1_200,
            "reasoningTokens": 300,
            "totalTokens": 61_200,
            "cacheHitPct": 50.0,
        }
        second = {
            "inputTokens": 40_000,
            "cachedInputTokens": 30_000,
            "outputTokens": 800,
            "reasoningTokens": 200,
            "totalTokens": 40_800,
            "cacheHitPct": 75.0,
        }
        merged = _merge_replay_usage(first, second)
        self.assertIsNotNone(merged)
        assert merged is not None
        self.assertEqual(merged["inputTokens"], 100_000)
        self.assertEqual(merged["cachedInputTokens"], 60_000)
        self.assertEqual(merged["outputTokens"], 2_000)
        self.assertEqual(merged["reasoningTokens"], 500)
        self.assertEqual(merged["totalTokens"], 102_000)
        self.assertEqual(merged["cacheHitPct"], 60.0)

        self.assertEqual(_merge_replay_usage(None, second), second)
        self.assertEqual(_merge_replay_usage(first, None), first)
        self.assertIsNone(_merge_replay_usage(None, None))

    def test_readonly_replay_preserves_tokens_and_emits_efficiency_telemetry(self) -> None:
        mgr = MultiEngineManager(self.state)
        mgr._latest_5h_quota["codex"] = 85

        attempt = {"n": 0}

        async def fake_run_turn(**kwargs):
            attempt["n"] += 1
            on_token_usage = kwargs.get("on_token_usage")
            on_cum = kwargs.get("on_cumulative_usage")
            if attempt["n"] == 1:
                u1 = {"inputTokens": 50_000, "cachedInputTokens": 25_000, "outputTokens": 500, "totalTokens": 50_500}
                if on_cum:
                    on_cum(u1)
                if on_token_usage:
                    on_token_usage(u1)
                return {
                    "status": "failed",
                    "idleTimedOut": True,
                    "threadId": "",
                    "error": "idle timeout",
                    "tokenUsage": u1,
                    "cumulativeTokenUsage": u1,
                }
            u2 = {"inputTokens": 30_000, "cachedInputTokens": 15_000, "outputTokens": 400, "totalTokens": 30_400}
            if on_cum:
                on_cum(u2)
            if on_token_usage:
                on_token_usage(u2)
            return {
                "status": "completed",
                "threadId": "thr_replay_2",
                "assistantText": "Readonly analysis complete.",
                "tokenUsage": u2,
                "cumulativeTokenUsage": u2,
            }

        fake_quota = AsyncMock(return_value={"codex5h": 83, "codex7d": 92})
        with patch.object(mgr.codex, "run_turn", side_effect=fake_run_turn), patch.object(
            mgr, "_capture_post_run_quota", fake_quota
        ):
            res = asyncio.run(
                self._start_and_check_backfill(
                    mgr, fake_quota.return_value,
                    project_id="demo",
                    project_root=self.repo,
                    prompt="analyze mod_1.py",
                    engine="codex",
                    readonly=True,
                    effort="low",
                    wait_sec=10,
                )
            )
            self.assertEqual(attempt["n"], 2)
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["tokenUsage"]["inputTokens"], 80_000)
            self.assertEqual(res["tokenUsage"]["cachedInputTokens"], 40_000)
            self.assertEqual(res["tokenUsage"]["outputTokens"], 900)
            self.assertIn("[效率体检]", res["digest"])
            self.assertIn("累计输入 80,000", res["digest"])
            self.assertNotIn("5h额度参考", res["digest"])

    def test_write_job_high_tokens_warns_without_tripping_watchdog(self) -> None:
        mgr = MultiEngineManager(self.state)

        async def fake_run_turn(**kwargs):
            on_token_usage = kwargs.get("on_token_usage")
            on_cum = kwargs.get("on_cumulative_usage")
            cancel_ev = kwargs.get("cancel_event")
            big_u = {"inputTokens": 305_000, "cachedInputTokens": 200_000, "outputTokens": 1_000, "totalTokens": 306_000}
            if on_cum:
                on_cum(big_u)
            if on_token_usage:
                on_token_usage(big_u)
            self.assertFalse(cancel_ev.is_set())
            return {
                "status": "completed",
                "threadId": "thr_cap_1",
                "assistantText": "done",
                "tokenUsage": big_u,
                "cumulativeTokenUsage": big_u,
            }

        fake_quota = AsyncMock(return_value={"codex5h": 70, "codex7d": 90})
        with patch.object(mgr.codex, "run_turn", side_effect=fake_run_turn), patch.object(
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
            self.assertEqual(res["errorKind"], "")
            self.assertIn("[Token 观察]", res["digest"])
            self.assertIn("[效率体检]", res["digest"])


if __name__ == "__main__":
    unittest.main()
