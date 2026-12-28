"""Unit tests for per-turn/per-session 1-shot MCP dispatch reminder."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gemini_bridge.gembridge_ext import gemini_chat_probe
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
                return_value={"chatId": "chat-1", "turnId": "turn-a"},
            ):
                r1 = dg.attach_turn_first_call_reminder(state, raw={"ok": True})
                r2 = dg.attach_turn_first_call_reminder(state, raw={"ok": True})
            self.assertTrue(str(r1.get("dispatchReminder") or "").startswith(dg.TURN_DISPATCH_REMINDER))
            self.assertIn("[POLICY]", str(r1.get("dispatchReminder") or ""))
            self.assertIn("[PILOT_GUARD |", str(r1.get("pilotGuard") or ""))
            self.assertNotIn("dispatchReminder", r2)
            self.assertNotIn("pilotGuard", r2)

            with patch.object(
                gemini_chat_probe, "peek_cached_gemini_chat",
                return_value={"chatId": "chat-1", "turnId": "turn-b"},
            ):
                r3 = dg.attach_turn_first_call_reminder(state, raw={"ok": True})
            self.assertTrue(str(r3.get("dispatchReminder") or "").startswith(dg.TURN_DISPATCH_REMINDER))

    def test_falls_back_to_session_token_when_turn_id_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with patch.object(gemini_chat_probe, "peek_cached_gemini_chat", return_value=None):
                r1 = dg.attach_turn_first_call_reminder(state, raw={"ok": True}, session={"token": "GB-AAA"})
                r2 = dg.attach_turn_first_call_reminder(state, raw={"ok": True}, session={"token": "GB-AAA"})
                r3 = dg.attach_turn_first_call_reminder(state, raw={"ok": True}, session={"token": "GB-BBB"})
                r_empty = dg.attach_turn_first_call_reminder(state, raw={"ok": True}, session=None)
            self.assertIn("dispatchReminder", r1)
            self.assertNotIn("dispatchReminder", r2)
            self.assertIn("dispatchReminder", r3)
            self.assertNotIn("dispatchReminder", r_empty)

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
                return_value={"chatId": "chatB", "turnId": "turnB1"},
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
