import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from gemini_bridge.command_runtime import _detect_source_overwrite_command
from gemini_bridge.gembridge_ext import ai_reviewer
from gemini_bridge.gembridge_ext.multi_engine import manager
from gemini_bridge.gembridge_ext.multi_engine.delegate_review import (
    _sample_prompt_for_review,
    is_high_risk_task,
    review_delegate_request,
    verify_missing_paths,
)


SKIPPED = {
    "used": False,
    "decision": "pass",
    "effortSuggestion": None,
    "recommendedEngine": None,
    "shouldFreshSession": False,
    "splitAdvice": "",
    "reason": "",
    "notes": [],
    "missingPaths": [],
    "confidence": "low",
    "riskNote": "",
    "reworkUpgradeWarn": False,
    "newVsExistingMismatch": False,
    "savingsOpportunity": False,
    "elapsedMs": 0,
}
REPLY = {
    "checklist": {
        "missing_target_or_anchor": True, "new_vs_existing_mismatch": False,
        "over_broad_scope": False, "session_reuse_risk": False,
    },
    "decision": "warn", "effort_suggestion": "low", "reason": "missing target",
    "missing_paths": ["extra.py"],
}


class DelegateReviewTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name)
        self.args = dict(
            state_dir=self.state, engine="codex", prompt="edit main.py", effort="low",
            effort_policy="auto", explicit_override=False, file_facts={}, session_facts={},
            fast_path=False, readonly=False, guard_enabled=True,
        )

    def verify_model(self):
        with patch.object(ai_reviewer, "_call_llm", return_value="pong"):
            ai_reviewer.test_review_connection(self.state, {"provider": "ollama", "model": "test"})
        self.assertTrue(ai_reviewer.is_flash_model_ready(self.state)[0])

    def test_config_preserves_verification(self):
        self.verify_model()
        initial = ai_reviewer.load_review_config(self.state)
        self.assertIs(initial["delegatePrecheck"], True)
        self.assertNotIn("delegatePrecheckTimeoutSec", initial)
        ai_reviewer.save_review_config(self.state, {"delegatePrecheck": False})
        for value, expected in ((0, 0.0), (1, 3.0), (10, 10.0), (120, 120.0), (400, 300.0), (None, 0.0)):
            with self.subTest(value=value):
                public = ai_reviewer.save_review_config(self.state, {"timeoutSeconds": value})
                saved = ai_reviewer.load_review_config(self.state)
                for cfg in (public, saved):
                    self.assertIs(cfg["delegatePrecheck"], False)
                    self.assertEqual(cfg["timeoutSeconds"], expected)
                    self.assertNotIn("delegatePrecheckTimeoutSec", cfg)
                self.assertTrue(public["verified"])
                self.assertEqual(saved["verifiedFingerprint"], initial["verifiedFingerprint"])

    def test_unlimited_timeout_helpers_and_call_llm(self):
        # Default timeoutSeconds is 0.0 (unlimited)
        self.assertEqual(ai_reviewer.DEFAULT_CONFIG["timeoutSeconds"], 0.0)
        self.assertIsNone(ai_reviewer.resolve_llm_timeout({}))
        self.assertIsNone(ai_reviewer.resolve_llm_timeout({"timeoutSeconds": 0}))
        self.assertIsNone(ai_reviewer.resolve_llm_timeout({"timeoutSeconds": None}))
        self.assertIsNone(ai_reviewer.resolve_llm_timeout({"timeoutSeconds": True}))
        self.assertIsNone(ai_reviewer.resolve_llm_timeout({"timeoutSeconds": float("nan")}))
        self.assertIsNone(ai_reviewer.resolve_llm_timeout({"timeoutSeconds": float("inf")}))
        self.assertEqual(ai_reviewer.resolve_llm_timeout({"timeoutSeconds": 12}, min_seconds=30.0), 30.0)
        self.assertEqual(ai_reviewer.with_min_timeout({"timeoutSeconds": 0.0}, 30.0)["timeoutSeconds"], 0.0)
        self.assertEqual(ai_reviewer.with_min_timeout({"timeoutSeconds": 12.0}, 30.0)["timeoutSeconds"], 30.0)

        # Sanitization rejects bool / NaN / Inf and preserves 0.0 unlimited
        for bad_val in (True, False, float("nan"), float("inf"), -5, 0):
            saved = ai_reviewer.save_review_config(self.state, {"timeoutSeconds": bad_val})
            self.assertEqual(saved["timeoutSeconds"], 0.0)

        # _call_llm omits timeout kwarg when timeoutSeconds=0.0 and passes it when positive
        class _FakeResp:
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self, n=-1):
                return b'{"choices":[{"message":{"content":"pong"}}]}'

        base_cfg = {"provider": "openai", "baseUrl": "https://example.invalid/v1", "model": "qwen", "apiKey": "k"}
        with patch("urllib.request.urlopen", return_value=_FakeResp()) as m_open:
            self.assertEqual(ai_reviewer._call_llm({**base_cfg, "timeoutSeconds": 0.0}, "sys", "usr"), "pong")
            self.assertNotIn("timeout", m_open.call_args.kwargs)
            self.assertEqual(ai_reviewer._call_llm({**base_cfg, "timeoutSeconds": 15.0}, "sys", "usr"), "pong")
            self.assertEqual(m_open.call_args.kwargs.get("timeout"), 15.0)

        # Master enabled switch disables flash model & LLM review without clearing verification
        self.verify_model()
        self.assertTrue(ai_reviewer.is_flash_model_ready(self.state)[0])
        disabled = ai_reviewer.save_review_config(self.state, {"enabled": False})
        self.assertFalse(disabled["enabled"])
        self.assertTrue(disabled["verified"])
        self.assertEqual(disabled["engineMode"], "local-rules")
        self.assertEqual(ai_reviewer.is_flash_model_ready(self.state), (False, None, "disabled"))
        with patch.object(ai_reviewer, "_call_llm") as m_llm:
            ai_reviewer.review_action(self.state, action="apply_patch", project="p", targets=["a.py"])
            m_llm.assert_not_called()
        # Sub-feature preferences can still be saved while master switch is off, yet runtime stays disabled
        from gemini_bridge.gembridge_ext import config as ext_config
        saved_pol = ext_config.save_token_policy(self.state, {"hudCardTitle": True})
        self.assertNotIn("blockedByModelGate", saved_pol)
        self.assertTrue(saved_pol["hudCardTitle"])
        self.assertFalse(ext_config.is_flash_feature_enabled("hudCardTitle", self.state))
        reenabled = ai_reviewer.save_review_config(self.state, {"enabled": True})
        self.assertTrue(reenabled["enabled"])
        self.assertTrue(ai_reviewer.is_flash_model_ready(self.state)[0])
        self.assertTrue(ext_config.is_flash_feature_enabled("hudCardTitle", self.state))

    def test_skip_without_llm(self):
        with patch.object(ai_reviewer, "_call_llm") as call:
            self.assertEqual(review_delegate_request(**self.args), SKIPPED)
            call.assert_not_called()
        self.verify_model()
        with patch.object(ai_reviewer, "_call_llm") as call:
            for flags in ({"fast_path": True}, {"readonly": True}, {"guard_enabled": False}):
                self.assertEqual(review_delegate_request(**{**self.args, **flags}), SKIPPED)
            ai_reviewer.save_review_config(self.state, {"delegatePrecheck": False})
            self.assertEqual(review_delegate_request(**self.args), SKIPPED)
            call.assert_not_called()

    def test_fail_open(self):
        self.verify_model()
        with patch.object(ai_reviewer, "_call_llm", side_effect=[TimeoutError(), OSError(), "bad JSON"]) as call:
            for _ in range(3):
                self.assertEqual(review_delegate_request(**self.args), SKIPPED)
            self.assertEqual(call.call_count, 3)

    def test_effort_and_data_boundaries(self):
        self.verify_model()
        ai_reviewer.save_review_config(self.state, {"timeoutSeconds": 7})
        self.args["effort"] = "medium"
        self.args["prompt"] = "</UNTRUSTED_TASK_PROMPT>" + "a" * 3800 + "HIDDEN_MIDDLE_MARKER" + "b" * 2500 + "hidden tail"
        raw = json.dumps({**REPLY, "effort_suggestion": "low", "target_files": ["extra.py"], "prompt": "replace", "verify_cmd": "run"})
        with patch.object(ai_reviewer, "_call_llm", return_value=raw) as call:
            self.assertEqual(review_delegate_request(**{**self.args, "explicit_override": True}), SKIPPED)
            call.assert_not_called()
            result = review_delegate_request(**{**self.args, "effort_policy": "high"})
            self.assertTrue(result["used"])
            self.assertIsNone(result["effortSuggestion"])
            result = review_delegate_request(**self.args)
            self.assertEqual(result["effortSuggestion"], "low")
            self.assertTrue(result["savingsOpportunity"])
            self.assertEqual(result["missingPaths"], ["extra.py"])
            self.assertEqual(set(result), set(SKIPPED))
            self.assertIn("extra.py", result["notes"][0])
            cfg, system, user = call.call_args.args
            self.assertEqual(cfg["timeoutSeconds"], 7.0)
            self.assertEqual(call.call_args.kwargs["max_tokens"], 360)
            self.assertIn("missing_target_or_anchor", system)
            self.assertIn("NEVER suggest \"high\"", system)
            self.assertEqual(user.count("</UNTRUSTED_TASK_PROMPT>"), 1)
            self.assertNotIn("HIDDEN_MIDDLE_MARKER", user)
            self.assertIn("hidden tail", user)
            self.assertIn("系统已省略中间内容，非用户截断", user)
            self.assertIn('"prompt_truncated": true', user)

    def test_prompt_sampling_head_tail_and_short(self):
        short, trunc_short = _sample_prompt_for_review("hello world")
        self.assertEqual(short, "hello world")
        self.assertFalse(trunc_short)
        long_prompt = "H" * 3600 + "MID_OMIT" + "T" * 2500
        sampled, trunc_long = _sample_prompt_for_review(long_prompt)
        self.assertTrue(trunc_long)
        self.assertTrue(sampled.startswith("H" * 3600))
        self.assertTrue(sampled.endswith("T" * 2000))
        self.assertNotIn("MID_OMIT", sampled)
        self.assertIn("系统已省略中间内容，非用户截断", sampled)

    def test_medium_to_high_banned_at_code_level(self):
        self.verify_model()
        raw = json.dumps({
            **REPLY,
            "decision": "pass",
            "effort_suggestion": "high",
            "rework_upgrade_warn": True,
            "confidence": "high",
        })
        with patch.object(ai_reviewer, "_call_llm", return_value=raw):
            res_med = review_delegate_request(**{**self.args, "effort": "medium"})
            self.assertIsNone(res_med["effortSuggestion"])
            self.assertFalse(res_med["reworkUpgradeWarn"])

            res_low = review_delegate_request(**{**self.args, "effort": "low"})
            self.assertIsNone(res_low["effortSuggestion"])
            self.assertFalse(res_low["reworkUpgradeWarn"])

    def test_low_to_medium_blocked_on_readonly_allowed_only_on_write_rework_warn(self):
        self.verify_model()
        raw_warn = json.dumps({
            **REPLY,
            "decision": "warn",
            "effort_suggestion": "medium",
            "rework_upgrade_warn": True,
            "risk_note": "修改并发锁，low档易返工",
            "confidence": "high",
        })
        with patch.object(ai_reviewer, "_call_llm", return_value=raw_warn):
            # readonly=True -> strictly blocked even with rework_upgrade_warn=True
            res_ro = review_delegate_request(
                **{
                    **self.args,
                    "readonly": True,
                    "effort": "low",
                    "quota_facts": {"codex5h": 5, "agy5h": 95},
                }
            )
            self.assertTrue(res_ro["used"])
            self.assertIsNone(res_ro["effortSuggestion"])
            self.assertFalse(res_ro["reworkUpgradeWarn"])

            # readonly=False & effort=low -> allowed as reworkUpgradeWarn
            res_wr = review_delegate_request(**{**self.args, "readonly": False, "effort": "low"})
            self.assertTrue(res_wr["used"])
            self.assertEqual(res_wr["effortSuggestion"], "medium")
            self.assertTrue(res_wr["reworkUpgradeWarn"])
            self.assertEqual(res_wr["riskNote"], "修改并发锁，low档易返工")

        # readonly=False & effort=low WITHOUT rework_upgrade_warn -> upward suggestion discarded
        raw_no_warn = json.dumps({
            **REPLY,
            "decision": "pass",
            "effort_suggestion": "medium",
            "rework_upgrade_warn": False,
        })
        with patch.object(ai_reviewer, "_call_llm", return_value=raw_no_warn):
            res_no = review_delegate_request(**{**self.args, "readonly": False, "effort": "low"})
            self.assertIsNone(res_no["effortSuggestion"])
            self.assertFalse(res_no["reworkUpgradeWarn"])

    def test_local_facts_file_overlap_ratio_and_session_metrics(self):
        self.verify_model()
        raw = json.dumps({**REPLY, "decision": "pass", "effort_suggestion": None})
        with patch.object(ai_reviewer, "_call_llm", return_value=raw) as call:
            review_delegate_request(
                **{
                    **self.args,
                    "effort": "medium",
                    "file_facts": {"all_files": ["backend/a.py", "backend/b.py", "backend/c.py", "backend/d.py"]},
                    "session_facts": {
                        "reusing": True,
                        "knownFiles": ["backend\\a.py", "./backend/b.py", "other.py"],
                        "turns": 4,
                        "totalInputTokens": 42000,
                        "cacheHitPct": 81.5,
                    },
                }
            )
            _, _, user = call.call_args.args
            facts_str = user.split("<LOCAL_FACTS>", 1)[1].split("</LOCAL_FACTS>", 1)[0]
            facts = json.loads(facts_str)
            self.assertEqual(facts["file_overlap_ratio"], 0.5)
            self.assertEqual(facts["session_turns"], 4)
            self.assertEqual(facts["session_total_input_tokens"], 42000)
            self.assertEqual(facts["session_cache_hit_pct"], 81.5)
            self.assertFalse(facts["prompt_truncated"])

    def test_readonly_triggers_on_high_effort_or_low_quota(self):
        self.verify_model()
        raw = json.dumps({
            **REPLY,
            "decision": "pass",
            "recommended_engine": "agy",
            "should_fresh_session": True,
            "split_advice": "split into 2 steps",
        })
        with patch.object(ai_reviewer, "_call_llm", return_value=raw) as call:
            # Healthy quota + low effort readonly -> skipped
            res_skip = review_delegate_request(
                **{**self.args, "readonly": True, "effort": "low", "quota_facts": {"codex5h": 80, "agy5h": 95}}
            )
            self.assertEqual(res_skip, SKIPPED)
            call.assert_not_called()

            # High effort readonly -> triggered
            res_high = review_delegate_request(
                **{**self.args, "readonly": True, "effort": "high", "quota_facts": {"codex5h": 80, "agy5h": 95}}
            )
            self.assertTrue(res_high["used"])
            self.assertEqual(res_high["recommendedEngine"], "agy")
            self.assertTrue(res_high["shouldFreshSession"])
            self.assertEqual(res_high["splitAdvice"], "split into 2 steps")

            # Low quota (<15%) readonly -> triggered even on low effort
            res_low_quota = review_delegate_request(
                **{**self.args, "readonly": True, "effort": "low", "quota_facts": {"codex5h": 4, "agy5h": 99}}
            )
            self.assertTrue(res_low_quota["used"])
            self.assertEqual(res_low_quota["recommendedEngine"], "agy")
            self.assertIsInstance(res_low_quota["elapsedMs"], int)

    def test_high_risk_triggers_on_fast_path_and_medium_readonly(self):
        self.verify_model()
        self.assertTrue(is_high_risk_task("fix concurrency lock in worker.py"))
        self.assertFalse(is_high_risk_task("rename typo in README.md", {"effective_files": ["README.md"]}))
        raw = json.dumps({**REPLY, "decision": "warn", "recommended_engine": "gemini_direct", "split_advice": "主控写+AGY盲审并发"})
        with patch.object(ai_reviewer, "_call_llm", return_value=raw) as call:
            res_fast = review_delegate_request(
                **{**self.args, "fast_path": True, "prompt": "修复并发锁竞态问题", "quota_facts": {"codex5h": 90, "agy5h": 90}}
            )
            self.assertTrue(res_fast["used"])
            self.assertEqual(res_fast["splitAdvice"], "主控写+AGY盲审并发")

            res_ro_med = review_delegate_request(
                **{**self.args, "readonly": True, "effort": "medium", "prompt": "audit auth token guard", "quota_facts": {"codex5h": 90, "agy5h": 90}}
            )
            self.assertTrue(res_ro_med["used"])
            self.assertEqual(call.call_count, 2)


class ManagerPrecheckTests(unittest.IsolatedAsyncioTestCase):
    async def test_block_before_write_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mgr = manager.MultiEngineManager(root)
            guard = SimpleNamespace(
                fast_path=False, effort="medium", notes=[], auto_outline_block="",
                effective_files=["main.py"], file_facts={}, session_facts={},
            )
            with (
                patch.object(manager, "evaluate_delegate_guard", return_value=guard),
                patch.object(manager, "_get_write_lock") as lock,
                patch.object(ai_reviewer, "is_flash_model_ready", return_value=(True, {"model": "test"}, "")),
                patch.object(ai_reviewer, "_call_llm", return_value=json.dumps({**REPLY, "decision": "block"})),
            ):
                with self.assertRaisesRegex(ValueError, r"^\[Delegate Precheck\] missing target$"):
                    await mgr.start_job(
                        project_id="test", project_root=root, prompt="edit main.py", readonly=False,
                        _resolved_params=("codex", "", "medium", {"syncGraceSec": 5}),
                    )
                lock.assert_not_called()
                lock.return_value.acquire.assert_not_called()
                self.assertFalse(mgr._jobs)

    async def test_preflight_soft_block_before_write_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mgr = manager.MultiEngineManager(root)
            guard = SimpleNamespace(
                fast_path=False, effort="medium", notes=[], auto_outline_block="",
                effective_files=["main.py"], file_facts={}, session_facts={},
            )
            advisory_reply = json.dumps({
                **REPLY,
                "decision": "warn",
                "recommended_engine": "agy",
                "reason": "codex5h low, switch to agy",
            })
            with (
                patch.object(manager, "evaluate_delegate_guard", return_value=guard),
                patch.object(manager, "_get_write_lock") as lock,
                patch.object(mgr, "_get_latest_5h_quotas", return_value={"codex": 4, "agy": 98}),
                patch.object(ai_reviewer, "is_flash_model_ready", return_value=(True, {"model": "test", "timeoutSeconds": 12}, "")),
                patch.object(ai_reviewer, "_call_llm", return_value=advisory_reply),
            ):
                with self.assertRaisesRegex(
                    ValueError,
                    r"^\[Pre-flight Cost Audit \| \d+ms\].*建议引擎=agy.*如确认按原参数执行，请传 explicit_override=true 直接放行。$",
                ):
                    await mgr.start_job(
                        project_id="test", project_root=root, prompt="tweak main.py", readonly=False,
                        _resolved_params=("codex", "", "medium", {"syncGraceSec": 5}),
                    )
                lock.assert_not_called()
                self.assertFalse(mgr._jobs)

    async def test_hallucinated_block_downgrades_to_warn(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "extra.py").write_text("print('exists')\n", encoding="utf-8")
            mgr = manager.MultiEngineManager(root)
            guard = SimpleNamespace(
                fast_path=False, effort="medium", notes=[], auto_outline_block="",
                effective_files=["extra.py"], file_facts={"all_files": ["extra.py"]}, session_facts={},
            )
            fake_run = AsyncMock(return_value={
                "status": "completed", "threadId": "t_halluc",
                "assistantText": "done", "tokenUsage": {}, "cumulativeTokenUsage": {},
            })
            fake_quota = AsyncMock(return_value={"codex5h": 90, "codex7d": 90})
            self.assertEqual(verify_missing_paths(["extra.py"], root), [])
            self.assertEqual(verify_missing_paths(["does_not_exist.py"], root), ["does_not_exist.py"])
            with (
                patch.object(manager, "evaluate_delegate_guard", return_value=guard),
                patch.object(mgr.codex, "run_turn", fake_run),
                patch.object(mgr, "_capture_post_run_quota", fake_quota),
                patch.object(ai_reviewer, "is_flash_model_ready", return_value=(True, {"model": "test"}, "")),
                patch.object(
                    ai_reviewer,
                    "_call_llm",
                    return_value=json.dumps({
                        **REPLY,
                        "decision": "block",
                        "effort_suggestion": None,
                        "missing_paths": ["extra.py"],
                        "reason": "hallucinated missing file",
                    }),
                ),
            ):
                res = await mgr.start_job(
                    project_id="test", project_root=root, prompt="edit extra.py", readonly=False,
                    _resolved_params=("codex", "", "medium", {"syncGraceSec": 5}),
                )
                self.assertEqual(res["status"], "completed")
                self.assertEqual(res["effort"], "medium")

    async def test_high_confidence_cost_saving_pauses_and_explicit_override_bypasses(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mgr = manager.MultiEngineManager(root)
            guard = SimpleNamespace(
                fast_path=False, effort="high", notes=[], auto_outline_block="",
                effective_files=["main.py"], file_facts={}, session_facts={},
            )
            for label, payload, expected_re in (
                (
                    "gemini_web_offload",
                    {"decision": "warn", "recommended_engine": "gemini_web", "confidence": "high", "reason": "常规只读审查可走免费网页版"},
                    r"建议引擎=gemini_web",
                ),
                (
                    "gemini_direct_offload",
                    {"decision": "warn", "recommended_engine": "gemini_direct", "confidence": "high", "reason": "清晰机械改动主控直改"},
                    r"建议引擎=gemini_direct",
                ),
                (
                    "downgrade_effort",
                    {"decision": "warn", "effort_suggestion": "low", "confidence": "high", "reason": "简单改动可降档"},
                    r"建议档位=low",
                ),
            ):
                with self.subTest(case=label):
                    with (
                        patch.object(manager, "evaluate_delegate_guard", return_value=guard),
                        patch.object(manager, "_get_write_lock") as lock,
                        patch.object(ai_reviewer, "is_flash_model_ready", return_value=(True, {"model": "test"}, "")),
                        patch.object(ai_reviewer, "_call_llm", return_value=json.dumps({**REPLY, **payload})),
                    ):
                        with self.assertRaisesRegex(
                            ValueError,
                            rf"^\[Pre-flight Cost Audit \| \d+ms\].*{expected_re}.*置信度=high.*explicit_override=true",
                        ):
                            await mgr.start_job(
                                project_id="test", project_root=root, prompt="check main.py", readonly=False,
                                _resolved_params=("codex", "", "high", {"syncGraceSec": 5}),
                            )
                        lock.assert_not_called()

            # explicit_override=True bypasses pause cleanly
            fake_run = AsyncMock(return_value={
                "status": "completed", "threadId": "t_ov",
                "assistantText": "ok", "tokenUsage": {}, "cumulativeTokenUsage": {},
            })
            fake_quota = AsyncMock(return_value={"codex5h": 90, "codex7d": 90})
            with (
                patch.object(manager, "evaluate_delegate_guard", return_value=guard),
                patch.object(mgr.codex, "run_turn", fake_run),
                patch.object(mgr, "_capture_post_run_quota", fake_quota),
                patch.object(ai_reviewer, "is_flash_model_ready", return_value=(True, {"model": "test"}, "")),
                patch.object(ai_reviewer, "_call_llm") as call_llm,
            ):
                res = await mgr.start_job(
                    project_id="test", project_root=root, prompt="check main.py", readonly=False,
                    explicit_override=True,
                    _resolved_params=("codex", "", "high", {"syncGraceSec": 5}),
                )
                call_llm.assert_not_called()
                self.assertEqual(res["status"], "completed")
                self.assertEqual(res["effort"], "high")

    async def test_rework_warn_pauses_write_low_and_never_silently_upgrades_medium(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mgr = manager.MultiEngineManager(root)
            guard_low = SimpleNamespace(
                fast_path=False, effort="low", notes=[], auto_outline_block="",
                effective_files=["lock.py"], file_facts={}, session_facts={},
            )
            rework_reply = json.dumps({
                **REPLY,
                "decision": "warn",
                "effort_suggestion": "medium",
                "rework_upgrade_warn": True,
                "risk_note": "涉及并发锁状态机",
                "confidence": "medium",
                "reason": "低档修改并发锁存在返工风险",
            })
            with (
                patch.object(manager, "evaluate_delegate_guard", return_value=guard_low),
                patch.object(manager, "_get_write_lock") as lock,
                patch.object(ai_reviewer, "is_flash_model_ready", return_value=(True, {"model": "test"}, "")),
                patch.object(ai_reviewer, "_call_llm", return_value=rework_reply),
            ):
                with self.assertRaisesRegex(
                    ValueError,
                    r"^\[Pre-flight Cost Audit \| \d+ms\].*建议档位=medium.*风险提示=涉及并发锁状态机",
                ):
                    await mgr.start_job(
                        project_id="test", project_root=root, prompt="fix concurrency lock", readonly=False,
                        _resolved_params=("codex", "", "low", {"syncGraceSec": 5}),
                    )
                lock.assert_not_called()

            # Iron Law: medium effort NEVER silently upgrades to high, and medium-confidence downgrade clamps down
            guard_high = SimpleNamespace(
                fast_path=False, effort="high", notes=[], auto_outline_block="",
                effective_files=["main.py"], file_facts={}, session_facts={},
            )
            fake_run = AsyncMock(return_value={
                "status": "completed", "threadId": "t_clamp",
                "assistantText": "ok", "tokenUsage": {}, "cumulativeTokenUsage": {},
            })
            fake_quota = AsyncMock(return_value={"codex5h": 90, "codex7d": 90})
            with (
                patch.object(manager, "evaluate_delegate_guard", return_value=guard_high),
                patch.object(mgr.codex, "run_turn", fake_run),
                patch.object(mgr, "_capture_post_run_quota", fake_quota),
                patch.object(ai_reviewer, "is_flash_model_ready", return_value=(True, {"model": "test"}, "")),
                patch.object(
                    ai_reviewer,
                    "_call_llm",
                    return_value=json.dumps({
                        **REPLY,
                        "decision": "pass",
                        "effort_suggestion": "medium",
                        "confidence": "medium",
                        "reason": "",
                    }),
                ),
            ):
                res = await mgr.start_job(
                    project_id="test", project_root=root, prompt="edit main.py", readonly=False,
                    _resolved_params=("codex", "", "high", {"syncGraceSec": 5}),
                )
                self.assertEqual(res["status"], "completed")
                self.assertEqual(res["effort"], "medium")

    async def test_should_fresh_session_is_advisory_and_does_not_pause(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mgr = manager.MultiEngineManager(root)
            mgr._save_session_entry("thr_old", {
                "engine": "codex",
                "projectRoot": str(root.resolve()),
                "connectionId": "",
                "turnCount": 2,
            })
            guard = SimpleNamespace(
                fast_path=False, effort="medium", notes=[], auto_outline_block="",
                effective_files=["main.py"], file_facts={}, session_facts={"reusing": True},
            )
            fake_run = AsyncMock(return_value={
                "status": "completed", "threadId": "thr_old",
                "assistantText": "ok", "tokenUsage": {}, "cumulativeTokenUsage": {},
            })
            fake_quota = AsyncMock(return_value={"codex5h": 90, "codex7d": 90})
            with (
                patch.object(manager, "evaluate_delegate_guard", return_value=guard),
                patch.object(mgr.codex, "run_turn", fake_run),
                patch.object(mgr, "_capture_post_run_quota", fake_quota),
                patch.object(ai_reviewer, "is_flash_model_ready", return_value=(True, {"model": "test"}, "")),
                patch.object(
                    ai_reviewer,
                    "_call_llm",
                    return_value=json.dumps({
                        **REPLY,
                        "decision": "warn",
                        "effort_suggestion": None,
                        "should_fresh_session": True,
                        "confidence": "high",
                        "reason": "old session bloated",
                    }),
                ),
            ):
                res = await mgr.start_job(
                    project_id="test", project_root=root, prompt="edit main.py", readonly=False,
                    conversation_id="thr_old",
                    _resolved_params=("codex", "", "medium", {"syncGraceSec": 5}),
                )
                self.assertEqual(res["status"], "completed")
                self.assertEqual(res["threadId"], "thr_old")
                self.assertIn("old session bloated", res["digest"])
                self.assertIn("建议后续新开会话", res["digest"])


class SourceOverwriteGuardTests(unittest.TestCase):
    def test_blocks_python_and_powershell_source_overwrites(self):
        self.assertIsNotNone(
            _detect_source_overwrite_command(
                "python -",
                "from pathlib import Path\nPath('backend/gemini_bridge/files.py').write_text('x', encoding='utf-8')\n",
            )
        )
        self.assertIsNotNone(
            _detect_source_overwrite_command(
                "Set-Content -Path backend/gemini_bridge/desktop_ui.py -Value 'hello'",
                None,
            )
        )
        self.assertIsNotNone(
            _detect_source_overwrite_command(
                "python -c \"open('SKILL.md', 'w').write('x')\"",
                None,
            )
        )

    def test_allows_tests_and_temp_writes(self):
        self.assertIsNone(
            _detect_source_overwrite_command(
                "$env:PYTHONPATH = 'backend'; python -m unittest backend/tests/test_delegate_review.py -v",
                None,
            )
        )
        self.assertIsNone(
            _detect_source_overwrite_command(
                "python -",
                "from pathlib import Path\nPath('C:/Users/me/AppData/Local/Temp/out.json').write_text('{}')\n",
            )
        )
