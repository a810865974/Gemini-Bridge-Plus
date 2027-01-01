"""Unit tests for MCP reminders deduplicated by confirmed turn."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gemini_bridge.gembridge_ext import ai_reviewer, gemini_chat_probe
from gemini_bridge.gembridge_ext.multi_engine import pilot_policy as policy
from gemini_bridge.gembridge_ext.multi_engine import delegate_guard as dg


class TestTurnFirstCallReminder(unittest.TestCase):
    def setUp(self) -> None:
        dg.reset_turn_reminder_cache()

    def tearDown(self) -> None:
        dg.reset_turn_reminder_cache()

    def test_fires_once_per_live_turn_id_and_retriggers_on_next_reply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with patch.object(
                gemini_chat_probe, "peek_cached_gemini_chat",
                return_value={"chatId": "chat-1", "turnId": "turn-a", "identityStatus": "confirmed"},
            ):
                r1 = dg.attach_turn_first_call_reminder(state, raw={"ok": True})
                r2 = dg.attach_turn_first_call_reminder(state, raw={"ok": True})
            self.assertTrue(str(r1.get("dispatchReminder") or "").startswith(dg.TURN_DISPATCH_REMINDER))
            self.assertNotIn("[SCOUT]", r1["dispatchReminder"])
            self.assertIn("[POLICY]", str(r1.get("dispatchReminder") or ""))
            self.assertIn("[PILOT_GUARD |", str(r1.get("pilotGuard") or ""))
            self.assertNotIn("dispatchReminder", r2)
            self.assertNotIn("pilotGuard", r2)

            with patch.object(
                gemini_chat_probe, "peek_cached_gemini_chat",
                return_value={"chatId": "chat-1", "turnId": "turn-b", "identityStatus": "confirmed"},
            ):
                r3 = dg.attach_turn_first_call_reminder(state, raw={"ok": True})
            self.assertTrue(str(r3.get("dispatchReminder") or "").startswith(dg.TURN_DISPATCH_REMINDER))

    def test_independent_scout_slots_and_profile_switch_in_same_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)

            def reminder():
                return dg.attach_turn_first_call_reminder(state, raw={}, turn_key="live").get("dispatchReminder", "")

            def audit():
                return dg.attach_write_tool_pilot_guard(
                    state, tool_name="apply_patch", args={}, scope=None, turn_key="live",
                    raw={"path": "app.py", "diff": "+x"},
                ).get("selfAuditHint", "")

            self.assertNotIn("[SCOUT]", reminder())
            self.assertEqual(audit(), policy.HOST_SELF_AUDIT_HINT)
            with patch.object(ai_reviewer, "_call_llm", return_value='{"ok": true}'):
                result = ai_reviewer.test_review_connection(state, {"model": "tiny", "apiKey": "test"})
            self.assertTrue(result["verified"])
            self.assertIn(policy.SCOUT_READ_HINTS["smart"], reminder())
            self.assertIn(policy.SCOUT_AUDIT_HINTS["smart"], audit())
            ai_reviewer.save_review_config(state, {"scoutReadMode": "all"})
            self.assertIn(policy.SCOUT_READ_HINTS["all"], reminder())
            self.assertEqual(audit(), "")
            ai_reviewer.save_review_config(state, {"scoutAuditMode": "all"})
            self.assertEqual(reminder(), "")
            self.assertIn(policy.SCOUT_AUDIT_HINTS["all"], audit())
            ai_reviewer.save_review_config(state, {"profile": {"id": "draft"}, "activeProfileId": "draft"})
            self.assertIn("[POLICY]", reminder())
            self.assertEqual(audit(), policy.HOST_SELF_AUDIT_HINT)
            ai_reviewer.save_review_config(state, {"activeProfileId": "default"})
            self.assertIn(policy.SCOUT_READ_HINTS["all"], reminder())
            self.assertIn(policy.SCOUT_AUDIT_HINTS["all"], audit())
            ai_reviewer.save_review_config(state, {"scoutReadMode": "off", "scoutAuditMode": "off"})
            self.assertEqual(reminder().splitlines()[0], policy.TURN_DISPATCH_REMINDER)
            self.assertEqual(audit(), policy.HOST_SELF_AUDIT_HINT)
            self.assertEqual((reminder(), audit()), ("", ""))

    def test_unconfirmed_stale_turn_never_reuses_confirmed_slot(self) -> None:
        session = {"token": "GB-AAA"}
        cached = {"chatId": "chat-1", "turnId": "old", "identityStatus": "confirmed"}
        with patch.object(gemini_chat_probe, "peek_cached_gemini_chat", return_value=cached):
            def reminder():
                return dg.attach_turn_first_call_reminder(None, raw={}, session=session)

            self.assertIn("dispatchReminder", reminder())
            self.assertNotIn("dispatchReminder", reminder())
            cached["identityStatus"] = "unknown"
            self.assertIn("dispatchReminder", reminder())
            # Immediate repeat within unknown-turn suppression window is suppressed (anti-spam)
            self.assertNotIn("dispatchReminder", reminder())
            del cached["identityStatus"]
            with patch.object(policy, "_UNKNOWN_TURN_SUPPRESS_SEC", 0.0):
                self.assertIn("dispatchReminder", reminder())

    def test_write_guards_use_captured_turn_and_never_fall_back_to_session(self) -> None:
        session = {"token": "GB-AAA"}
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)

            def write(key=None):
                return dg.attach_tool_pilot_guards(
                    state, tool_name="apply_patch", args={}, scope=None, session=session,
                    raw={"path": "app.py", "diff": "+x"}, turn_key=key,
                )

            fields = {"dispatchReminder", "selfAuditHint", "pilotGuard"}
            with patch.object(gemini_chat_probe, "peek_cached_gemini_chat") as peek:
                for cached in (None, {"identityStatus": "confirmed", "turnId": ""}):
                    policy.reset_turn_reminder_cache()
                    peek.return_value = cached
                    self.assertEqual(policy.resolve_turn_reminder_key(session), "")
                    self.assertTrue(fields <= write().keys())
                    # Immediate repeat with empty turn_key suppresses dispatchReminder within TTL
                    second = write()
                    self.assertNotIn("dispatchReminder", second)
                    self.assertTrue({"selfAuditHint", "pilotGuard"} <= second.keys())
                self.assertIn("dispatchReminder", dg.attach_turn_first_call_reminder(None, raw={}))

                policy.reset_turn_reminder_cache()
                peek.return_value = {"identityStatus": "confirmed", "turnId": "first"}
                key = policy.resolve_turn_reminder_key(session)
                peek.return_value = {"identityStatus": "confirmed", "turnId": "next"}
                peek.reset_mock()
                self.assertTrue(fields <= write(key).keys())
                self.assertTrue(fields.isdisjoint(write(key)))
                self.assertTrue(fields <= write("").keys())
                with patch.object(policy, "_UNKNOWN_TURN_SUPPRESS_SEC", 0.0):
                    self.assertTrue(fields <= write().keys())

    def test_smart_scout_guidance_and_audit_line_break(self) -> None:
        self.assertEqual(
            policy.SCOUT_READ_HINTS["smart"],
            "[SCOUT] 定点查证用 project_inspect；摸清范围、排查遗漏、追查未知根因或多方向调查，"
            "先派 project_scout 并发探查，再按需用 project_inspect 核实细节。定点查证一轮未清，转派 project_scout。"
            "改≥3文件或改公共符号/配置键/UI ID后，交稿前必派 project_scout(mode=verify) 查断链。",
        )
        self.assertIn("小模型复核", policy.TURN_DISPATCH_REMINDER)
        self.assertEqual(
            policy.SCOUT_AUDIT_HINTS["smart"],
            "[侦察复核] 本轮改动≥3个源码文件，或涉及导出符号、签名、公共字段、配置键、CSS、i18n，"
            "或新增关键异常/降级分支，须派 project_scout 核查全仓断链、旧行为残留（含 tests/mock/patch）"
            "及新增分支漏测。多目标按改动符号或模块拆成 questions 并发查，每条聚焦一项并附相关旧行为摘要，"
            "禁单题包揽全仓排查。未证实的关键外部假设逐条 verify。",
        )
        for mode in ("smart", "all"):
            hint = policy.SCOUT_AUDIT_HINTS[mode]
            self.assertTrue(hint.startswith("[侦察复核] "))
            for token in ("questions", "旧行为摘要", "单题"):
                self.assertIn(token, hint)
            self.assertEqual(
                policy.build_host_self_audit_hint(None, modes=(True, "smart", mode)),
                policy.HOST_SELF_AUDIT_HINT + "\n" + hint,
            )

    def test_preserves_non_dict_and_existing_pilot_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            self.assertEqual(dg.attach_turn_first_call_reminder(state, raw=[1, 2], turn_key="k0"), [1, 2])
            self.assertEqual(
                dg.attach_turn_first_call_reminder(None, raw="plain", turn_key="k1-none"),
                f"plain\n{dg.TURN_DISPATCH_REMINDER}",
            )
            plain_out = dg.attach_turn_first_call_reminder(state, raw="plain", turn_key="k1")
            self.assertIn(dg.TURN_DISPATCH_REMINDER, plain_out)
            self.assertIn("[POLICY]", plain_out)
            self.assertIn("[PILOT_GUARD |", plain_out)
            raw = {"ok": True, "pilotGuard": "[PILOT_GUARD | custom]"}
            out = dg.attach_turn_first_call_reminder(state, raw=raw, turn_key="k2")
            self.assertEqual(out["pilotGuard"], "[PILOT_GUARD | custom]")
            self.assertTrue(str(out["dispatchReminder"]).startswith(dg.TURN_DISPATCH_REMINDER))
            self.assertNotIn("dispatchReminder", raw)

    def test_cross_session_isolation_probe_error_combo_and_concurrency(self) -> None:
        from concurrent.futures import ThreadPoolExecutor

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with patch.object(
                gemini_chat_probe, "peek_cached_gemini_chat",
                return_value={"chatId": "chatB", "turnId": "turnB1", "identityStatus": "confirmed"},
            ):
                ra = dg.attach_turn_first_call_reminder(
                    state, raw={"ok": True}, session={"token": "tokA", "path": "/app/chatA"},
                )
                rb = dg.attach_turn_first_call_reminder(
                    state, raw={"ok": True}, session={"token": "tokB", "path": "/app/chatB"},
                )
            self.assertIn("dispatchReminder", ra)
            self.assertIn("dispatchReminder", rb)

            with patch.object(gemini_chat_probe, "peek_cached_gemini_chat", side_effect=RuntimeError("uia err")):
                r_err = dg.attach_turn_first_call_reminder(state, raw={"ok": True}, session={"token": "tokErr"})
            self.assertIn("dispatchReminder", r_err)

            with patch.object(gemini_chat_probe, "peek_cached_gemini_chat", return_value=None):
                patched = dg.attach_tool_pilot_guards(
                    state,
                    tool_name="apply_patch",
                    args={"path": "backend/app.py"},
                    scope=None,
                    raw={"written": True, "changed": True, "path": "backend/app.py", "diff": "+x\n"},
                    session={"token": "tokWrite"},
                )
            self.assertIn("dispatchReminder", patched)
            self.assertIn("review=", str(patched.get("pilotGuard") or ""))

            with ThreadPoolExecutor(max_workers=6) as pool:
                outs = list(pool.map(
                    lambda _: dg.attach_turn_first_call_reminder(state, raw={"ok": True}, turn_key="race-k"),
                    range(6),
                ))
            self.assertEqual(sum("dispatchReminder" in o for o in outs), 1)

            with patch.object(dg, "_SEEN_REMINDER_MAX", 2):
                dg.reset_turn_reminder_cache()
                self.assertIn("dispatchReminder", dg.attach_turn_first_call_reminder(state, raw={}, turn_key="e1"))
                self.assertIn("dispatchReminder", dg.attach_turn_first_call_reminder(state, raw={}, turn_key="e2"))
                self.assertIn("dispatchReminder", dg.attach_turn_first_call_reminder(state, raw={}, turn_key="e3"))
                self.assertIn("dispatchReminder", dg.attach_turn_first_call_reminder(state, raw={}, turn_key="e1"))

    def test_write_watermarks_dedup_within_turn_and_emit_on_upgrade(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            # First write (.css -> skip) emits pilotGuard without selfAuditHint.
            w1 = dg.attach_write_tool_pilot_guard(
                state, tool_name="apply_patch", args={"path": "ui/a.css"}, scope=None,
                raw={"written": True, "changed": True, "path": "ui/a.css", "diff": "+a\n"}, turn_key="t-dedup",
            )
            self.assertIn("pilotGuard", w1)
            self.assertNotIn("selfAuditHint", w1)
            # Second write (.py -> needed) upgrades pilotGuard and emits selfAuditHint once.
            w2 = dg.attach_write_tool_pilot_guard(
                state, tool_name="apply_patch", args={"path": "backend/app.py"}, scope=None,
                raw={"written": True, "changed": True, "path": "backend/app.py", "diff": "+x\n"}, turn_key="t-dedup",
            )
            self.assertIn("pilotGuard", w2)
            self.assertEqual(w2.get("selfAuditHint"), dg.HOST_SELF_AUDIT_HINT)
            # Third write (same .py -> identical needed pilotGuard) suppresses both duplicates.
            w3 = dg.attach_write_tool_pilot_guard(
                state, tool_name="apply_patch", args={"path": "backend/app2.py"}, scope=None,
                raw={"written": True, "changed": True, "path": "backend/app2.py", "diff": "+y\n"}, turn_key="t-dedup",
            )
            self.assertNotIn("pilotGuard", w3)
            self.assertNotIn("selfAuditHint", w3)


if __name__ == "__main__":
    unittest.main()
