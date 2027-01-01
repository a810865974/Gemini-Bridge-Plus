"""Regression tests for real-time policy constraints, gitAutoCommit, and watermark/reminder guards."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from gemini_bridge.gembridge_ext.multi_engine import delegate_guard as dg
from gemini_bridge.gembridge_ext.multi_engine.config import (
    get_multi_engine_config,
    save_multi_engine_config,
)
from gemini_bridge.gembridge_ext.multi_engine.pilot_policy import (
    build_policy_constraint_line,
    build_write_tool_pilot_guard,
    format_pilot_guard_watermark,
)
from gemini_bridge.gembridge_ext.multi_engine.codex_rpc import _build_codex_spawn_env
from gemini_bridge.gembridge_ext.multi_engine.quota_models import QuotaModelsManager


class TestPolicyGuard(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name)
        dg.reset_turn_reminder_cache()

    def tearDown(self) -> None:
        dg.reset_turn_reminder_cache()
        self._tmp.cleanup()

    def test_git_auto_commit_default_and_persistence(self) -> None:
        cfg_default = get_multi_engine_config(self.state, include_env=False)
        self.assertIs(cfg_default["gitAutoCommit"], False)

        saved_on = save_multi_engine_config(self.state, {"gitAutoCommit": True})
        self.assertIs(saved_on["gitAutoCommit"], True)
        self.assertIs(get_multi_engine_config(self.state, include_env=False)["gitAutoCommit"], True)

        saved_off = save_multi_engine_config(self.state, {"gitAutoCommit": False})
        self.assertIs(saved_off["gitAutoCommit"], False)

    def test_watermark_manual_auto_call_and_engines_off_preserves_git_commit(self) -> None:
        self.assertEqual(
            format_pilot_guard_watermark(
                codex_enabled=False,
                agy_enabled=False,
                gemini_web_enabled=False,
                copilot_web_enabled=False,
                git_auto_commit=True,
            ),
            "[PILOT_GUARD | engines=off | gitCommit=auto]",
        )
        self.assertEqual(
            format_pilot_guard_watermark(
                codex_enabled=False,
                agy_enabled=False,
                gemini_web_enabled=False,
                copilot_web_enabled=False,
                git_auto_commit=False,
            ),
            "[PILOT_GUARD | engines=off | gitCommit=manual]",
        )
        wm = format_pilot_guard_watermark(
            codex_5h=80,
            agy_5h=50,
            codex_enabled=True,
            agy_enabled=True,
            codex_auto_call=False,
            agy_auto_call=False,
            gemini_web_enabled=True,
            copilot_web_enabled=True,
            closed_loop_review="off",
            copilot_closed_loop_review="off",
            git_auto_commit=True,
        )
        self.assertIn("codexAuto=manual", wm)
        self.assertIn("agyAuto=manual", wm)
        self.assertIn("gitCommit=auto", wm)

    def test_policy_constraint_line_variants(self) -> None:
        both_off = build_policy_constraint_line({
            "codexEnabled": True,
            "codexAutoCall": False,
            "agyEnabled": True,
            "agyAutoCall": True,
            "geminiWebEnabled": True,
            "geminiWebClosedLoopReview": "off",
            "copilotWebEnabled": True,
            "copilotWebClosedLoopReview": "off",
            "gitAutoCommit": False,
        })
        self.assertTrue(both_off.startswith("[POLICY] "))
        self.assertIn("外审=关（规划/分工块禁主动列外审，核验仅写无审核/自核，显式要求除外）", both_off)
        self.assertIn("手动引擎=codex（仅显式指定时调用）", both_off)
        self.assertIn("自动提交=关（仅显式指令时提交）", both_off)

        single_copilot = build_policy_constraint_line({
            "geminiWebEnabled": True,
            "geminiWebClosedLoopReview": "off",
            "copilotWebEnabled": True,
            "copilotWebClosedLoopReview": "smart",
            "gitAutoCommit": True,
        })
        self.assertIn("外审=单路（仅启用Copilot，已关闭路径禁主动列审）", single_copilot)
        self.assertIn("自动提交=开（仅限本轮验证通过的本地改动，不含 push/amend/reset）", single_copilot)

        single_gemini = build_policy_constraint_line({
            "geminiWebEnabled": True,
            "geminiWebClosedLoopReview": "smart",
            "copilotWebEnabled": False,
            "copilotWebClosedLoopReview": "smart",
            "gitAutoCommit": False,
        })
        self.assertIn("外审=单路（仅启用Gemini，已关闭路径禁主动列审）", single_gemini)

    def test_first_call_reminder_supports_str_dict_and_mcp_content_list(self) -> None:
        save_multi_engine_config(
            self.state,
            {"geminiWebClosedLoopReview": "off", "copilotWebClosedLoopReview": "off", "gitAutoCommit": True},
        )
        # str
        out_str = dg.attach_turn_first_call_reminder(self.state, raw="ok", turn_key="t-str")
        self.assertIn(dg.TURN_DISPATCH_REMINDER, out_str)
        self.assertIn("外审=关", out_str)
        self.assertIn("gitCommit=auto", out_str)
        self.assertEqual(dg.attach_turn_first_call_reminder(self.state, raw="ok2", turn_key="t-str"), "ok2")

        # dict
        out_dict = dg.attach_turn_first_call_reminder(self.state, raw={"ok": True}, turn_key="t-dict")
        self.assertIn("外审=关", out_dict["dispatchReminder"])
        self.assertIn("gitCommit=auto", out_dict["pilotGuard"])

        # list (e.g. parse_doc [json_str, Image])
        sentinel_img = object()
        original = ['{"text":"hello"}', sentinel_img]
        out_list = dg.attach_turn_first_call_reminder(self.state, raw=original, turn_key="t-list")
        self.assertEqual(len(original), 2)
        self.assertEqual(len(out_list), 3)
        self.assertIs(out_list[1], sentinel_img)
        self.assertIn("外审=关", out_list[2])
        self.assertIn("gitCommit=auto", out_list[2])
        # Second call with same policy deduplicates.
        self.assertEqual(dg.attach_turn_first_call_reminder(self.state, raw=original, turn_key="t-list"), original)

    def test_policy_fingerprint_change_reinjects_in_same_turn(self) -> None:
        save_multi_engine_config(
            self.state,
            {"geminiWebClosedLoopReview": "smart", "copilotWebClosedLoopReview": "smart", "gitAutoCommit": False},
        )
        r1 = dg.attach_turn_first_call_reminder(self.state, raw={"ok": True}, turn_key="t-live")
        self.assertIn("自动提交=关", r1["dispatchReminder"])
        self.assertIn("gitCommit=manual", r1["pilotGuard"])

        r2 = dg.attach_turn_first_call_reminder(self.state, raw={"ok": True}, turn_key="t-live")
        self.assertNotIn("dispatchReminder", r2)
        self.assertNotIn("pilotGuard", r2)

        # User toggles settings mid-session -> fingerprint changes -> immediate re-injection.
        save_multi_engine_config(
            self.state,
            {"geminiWebClosedLoopReview": "off", "copilotWebClosedLoopReview": "off", "gitAutoCommit": True},
        )
        r3 = dg.attach_turn_first_call_reminder(self.state, raw={"ok": True}, turn_key="t-live")
        self.assertIn("外审=关", r3["dispatchReminder"])
        self.assertIn("自动提交=开", r3["dispatchReminder"])
        self.assertIn("gitCommit=auto", r3["pilotGuard"])

    def test_pilot_guard_includes_realtime_plan_mode(self) -> None:
        self.assertNotIn("planMode=", format_pilot_guard_watermark(codex_5h=80))
        self.assertIn("planMode=strict", format_pilot_guard_watermark(codex_5h=80, plan_mode="strict"))
        self.assertEqual(
            format_pilot_guard_watermark(
                codex_enabled=False, agy_enabled=False, gemini_web_enabled=False,
                copilot_web_enabled=False, git_auto_commit=False, plan_mode="major",
            ),
            "[PILOT_GUARD | engines=off | gitCommit=manual | planMode=major]",
        )
        qm = QuotaModelsManager(state=self.state)
        save_multi_engine_config(self.state, {"planMode": "off"})
        self.assertIn("planMode=off", build_write_tool_pilot_guard(self.state))
        self.assertIn("planMode=off", qm.get_pilot_guard_watermark())

        save_multi_engine_config(self.state, {"planMode": "strict"})
        self.assertIn("planMode=strict", build_write_tool_pilot_guard(self.state))
        self.assertIn("planMode=strict", qm.get_pilot_guard_watermark())

    def test_codex_spawn_env_appends_safe_directory_idempotently(self) -> None:
        env_empty = _build_codex_spawn_env({})
        self.assertEqual(env_empty["GIT_CONFIG_COUNT"], "1")
        self.assertEqual(env_empty["GIT_CONFIG_KEY_0"], "safe.directory")
        self.assertEqual(env_empty["GIT_CONFIG_VALUE_0"], "*")

        existing = {
            "PATH": "/usr/bin",
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "core.autocrlf",
            "GIT_CONFIG_VALUE_0": "false",
            "GIT_CONFIG_KEY_1": "user.name",
            "GIT_CONFIG_VALUE_1": "tester",
        }
        appended = _build_codex_spawn_env(existing)
        self.assertEqual(appended["GIT_CONFIG_COUNT"], "3")
        self.assertEqual(appended["GIT_CONFIG_KEY_0"], "core.autocrlf")
        self.assertEqual(appended["GIT_CONFIG_KEY_1"], "user.name")
        self.assertEqual(appended["GIT_CONFIG_KEY_2"], "safe.directory")
        self.assertEqual(appended["GIT_CONFIG_VALUE_2"], "*")

        # Idempotent when safe.directory=* already present
        again = _build_codex_spawn_env(appended)
        self.assertEqual(again["GIT_CONFIG_COUNT"], "3")


if __name__ == "__main__":
    unittest.main()
