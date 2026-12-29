"""Regression coverage for live MCP policy and stable tool contracts."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from gemini_bridge import service
from gemini_bridge.gembridge_ext import ai_reviewer, effective_policy, hub_mcp_tools
from gemini_bridge.gembridge_ext.multi_engine import config, pilot_policy as pilot
from gemini_bridge.gembridge_ext.multi_engine.job_finalizer import finalize_terminal_job


class EffectivePolicyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        pilot.reset_turn_reminder_cache()
        self.addCleanup(pilot.reset_turn_reminder_cache)

    def test_scout_modes(self):
        for ready, read, audit, disabled, expected in (
            (False, "smart", "smart", False, ("off", "off")),
            (True, "off", "off", False, ("off", "off")),
            (True, "off", "smart", False, ("off", "smart")),
            (True, "smart", "off", False, ("smart", "off")),
            (True, "all", "all", False, ("all", "all")),
            (True, "all", "all", True, ("off", "off")),
        ):
            cfg = {"scoutReadMode": read, "scoutAuditMode": audit}
            plugins = {"builtin_project_inspect"} if disabled else set()
            with self.subTest(cfg=cfg, ready=ready, disabled=disabled), patch.object(
                ai_reviewer, "is_flash_model_ready", return_value=(ready, cfg, ""),
            ), patch.object(effective_policy, "get_disabled_builtin_plugins", return_value=plugins):
                policy = effective_policy.resolve_effective_policy(self.state)
                self.assertEqual((policy.scout_read_mode, policy.scout_audit_mode), expected)
                self.assertEqual(policy.scout_available, expected != ("off", "off"))
                reminder, _ = pilot.build_turn_dispatch_reminder(self.state)
                self.assertEqual("[SCOUT]" in reminder, expected[0] != "off")
                self.assertEqual("[侦察复核]" in pilot.build_host_self_audit_hint(self.state), expected[1] != "off")

    def test_collab_switches(self):
        for mode, disabled in (("off", set()), ("auto", {"builtin_multi_engine"})):
            with patch.object(effective_policy, "get_disabled_builtin_plugins", return_value=disabled):
                policy = effective_policy.resolve_effective_policy(self.state, cfg={"mode": mode})
                self.assertFalse(policy.collab_enabled)
                self.assertFalse(policy.codex_auto_call or policy.agy_auto_call)
                self.assertFalse(policy.gemini_web_auto_call or policy.copilot_web_auto_call)
                self.assertIn("多模型协作=关（主控自行处理，显式指定除外）", pilot.build_policy_constraint_line(policy))

    def test_manual_review_and_commit(self):
        cfg = {"codexAutoCall": False, "agyAutoCall": False, "geminiWebClosedLoopReview": "off"}
        line = pilot.build_policy_constraint_line(cfg)
        self.assertIn("手动引擎=codex/agy", line)
        self.assertIn("仅启用Copilot", line)
        self.assertIn("自动提交=关", line)
        line = pilot.build_policy_constraint_line(dict(cfg, copilotWebEnabled=False, gitAutoCommit=True))
        self.assertIn("外审=关", line)
        self.assertIn("自动提交=开", line)

    def test_same_turn_restores_last_policy(self):
        disabled = set()
        with patch.object(effective_policy, "get_disabled_builtin_plugins", return_value=disabled):
            for off in (False, True, False):
                if off:
                    disabled.add("builtin_multi_engine")
                else:
                    disabled.clear()
                result = pilot.attach_turn_first_call_reminder(self.state, raw={}, turn_key="live")
                self.assertEqual("多模型协作=关" in result["dispatchReminder"], off)
                self.assertEqual("engines=off" in result["pilotGuard"], off)
                self.assertEqual(pilot.attach_turn_first_call_reminder(self.state, raw={}, turn_key="live"), {})

    def test_reader_errors(self):
        for module, name in ((config, "get_multi_engine_config"), (effective_policy, "get_disabled_builtin_plugins")):
            with patch.object(module, name, side_effect=OSError):
                policy = effective_policy.resolve_effective_policy(self.state)
                self.assertFalse(policy.collab_enabled or policy.scout_available or policy.git_auto_commit)
                self.assertIn("外审=关", pilot.build_turn_dispatch_reminder(self.state)[0])
                self.assertIn("engines=off", pilot.build_write_tool_pilot_guard(self.state))

    def test_terminal_audit_independent_of_external_review(self):
        for audit in ("all", "off"):
            cfg = {"scoutReadMode": "off", "scoutAuditMode": audit}
            with patch.object(ai_reviewer, "is_flash_model_ready", return_value=(True, cfg, "")):
                job = dict(badge="b", engine="codex", readonly=False, notes=[], changedFiles=["a.py"])
                result = finalize_terminal_job(
                    Mock(state=self.state), job, final_status="completed", final_digest="", assistant_text="",
                    diff_info={}, verify_summary="", active_watchdog=None, engine_invoked=True,
                    save_session_fn=Mock(), now_iso_fn=lambda: "", format_efficiency_fn=Mock(),
                    get_config_fn=Mock(return_value={"mode": "off"}),
                )
                notes = " ".join(result["notes"])
                self.assertNotIn("agent_consult", notes)
                self.assertEqual("[侦察复核]" in notes, audit == "all")

    def test_stable_instructions_and_delegate_contract(self):
        instructions = service.server_instructions()
        self.assertNotIn("Primary tools", instructions)
        self.assertNotIn("up to 10 concurrent questions", instructions)
        tools = {}
        ctx = Mock()
        ctx.mcp.tool.return_value = lambda fn: tools.setdefault(fn.__name__, fn)
        hub_mcp_tools._register_multi_engine_tools(ctx, Mock(), Mock())
        desc = tools["agent_delegate"].__doc__
        self.assertIn('engine="auto"', desc)
        self.assertIn("仅用户明确指定引擎时", desc)
        self.assertNotIn("explicit_override=True", desc)
        self.assertNotIn("conserve AGY", desc)
