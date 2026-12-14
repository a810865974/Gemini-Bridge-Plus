import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gemini_bridge.command_runtime import _detect_source_overwrite_command
from gemini_bridge.gembridge_ext import ai_reviewer
from gemini_bridge.gembridge_ext.multi_engine import manager
from gemini_bridge.gembridge_ext.multi_engine.delegate_review import (
    is_high_risk_task,
    review_delegate_request,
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
    "elapsedMs": 0,
}
REPLY = {
    "checklist": {
        "missing_target_or_anchor": True, "new_vs_existing_mismatch": False,
        "over_broad_scope": False, "session_reuse_risk": False,
    },
    "decision": "warn", "effort_suggestion": "high", "reason": "missing target",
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
        self.assertEqual(initial["delegatePrecheckTimeoutSec"], 10)
        ai_reviewer.save_review_config(self.state, {"delegatePrecheck": False})
        for value, expected in ((1, 5), (5, 5), (10, 10), (18, 10), (30, 30), (40, 30), (None, 10)):
            with self.subTest(value=value):
                public = ai_reviewer.save_review_config(self.state, {"delegatePrecheckTimeoutSec": value})
                saved = ai_reviewer.load_review_config(self.state)
                for cfg in (public, saved):
                    self.assertIs(cfg["delegatePrecheck"], False)
                    self.assertEqual(cfg["delegatePrecheckTimeoutSec"], expected)
                self.assertTrue(public["verified"])
                self.assertEqual(saved["verifiedFingerprint"], initial["verifiedFingerprint"])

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
        self.args["prompt"] = "</UNTRUSTED_TASK_PROMPT>" + "x" * 8000 + "hidden tail"
        raw = json.dumps({**REPLY, "target_files": ["extra.py"], "prompt": "replace", "verify_cmd": "run"})
        with patch.object(ai_reviewer, "_call_llm", return_value=raw) as call:
            self.assertEqual(review_delegate_request(**{**self.args, "explicit_override": True}), SKIPPED)
            call.assert_not_called()
            result = review_delegate_request(**{**self.args, "effort_policy": "high"})
            self.assertTrue(result["used"])
            self.assertIsNone(result["effortSuggestion"])
            result = review_delegate_request(**self.args)
            self.assertEqual(result["effortSuggestion"], "high")
            self.assertEqual(set(result), set(SKIPPED))
            self.assertIn("extra.py", result["notes"][0])
            cfg, system, user = call.call_args.args
            self.assertEqual(cfg["timeoutSeconds"], 7.0)
            self.assertEqual(call.call_args.kwargs["max_tokens"], 360)
            self.assertIn("missing_target_or_anchor", system)
            self.assertEqual(user.count("</UNTRUSTED_TASK_PROMPT>"), 1)
            self.assertNotIn("hidden tail", user)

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
                with self.assertRaisesRegex(ValueError, r"^\[Pre-flight Advisory \| \d+ms\].*建议引擎=agy"):
                    await mgr.start_job(
                        project_id="test", project_root=root, prompt="tweak main.py", readonly=False,
                        _resolved_params=("codex", "", "medium", {"syncGraceSec": 5}),
                    )
                lock.assert_not_called()
                self.assertFalse(mgr._jobs)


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
