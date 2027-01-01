"""Unit tests for Plan A: Auto-Mention state machine, bottom-center pill geometry, and desktop prefs."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from gemini_bridge.desktop_ui import DEFAULT_DESKTOP_PREFS, sanitize_desktop_prefs
from gemini_bridge.gembridge_ext.auto_mention import (
    DEFAULT_MENTION_PREFIX,
    MAX_ACTIVATED_CHATS,
    AutoMentionStateMachine,
    EditorProbeSnapshot,
    is_mention_only_text,
    is_persistent_chat_key,
    normalize_chat_key,
    sanitize_mention_prefix,
    text_has_mention,
)
from gemini_bridge.gembridge_ext.mention_pill import (
    PILL_BASE_HEIGHT,
    PILL_BASE_WIDTH,
    compute_bottom_center_pill_rect,
)
from gemini_bridge.gembridge_ext.win32_dock import Win32DockFollower


def _blank_focused_snap(
    chat_key: str = "/app/chat1234",
    *,
    foreground: bool = True,
    editor_found: bool = True,
    editor_focused: bool = True,
    editor_blank: bool = True,
    editor_text: str = "",
    has_mention: bool = False,
    is_generating: bool = False,
    turn_id: str = "",
    dom_turn_seq: int | None = None,
    tab_instance_id: str = "",
    submission_seq: int = 0,
) -> EditorProbeSnapshot:
    return EditorProbeSnapshot(
        chat_key=chat_key,
        editor_found=editor_found,
        editor_focused=editor_focused,
        editor_blank=editor_blank,
        editor_text=editor_text,
        has_mention=has_mention,
        is_generating=is_generating,
        window_foreground=foreground,
        turn_id=turn_id,
        dom_turn_seq=dom_turn_seq,
        tab_instance_id=tab_instance_id,
        submission_seq=submission_seq,
    )


class TestChatKeyAndPrefixHelpers(unittest.TestCase):
    def test_normalize_chat_key(self) -> None:
        self.assertEqual(normalize_chat_key("https://gemini.google.com/app/abc123def?hl=zh#top"), "/app/abc123def")
        self.assertEqual(normalize_chat_key("https://gemini.google.com/u/1/app/xyz9876"), "/app/xyz9876")
        self.assertEqual(normalize_chat_key("https://gemini.google.com/app"), "/app")
        self.assertEqual(normalize_chat_key("https://gemini.google.com/u/0/app/"), "/app")
        self.assertEqual(normalize_chat_key("/app/chat_0001"), "/app/chat_0001")
        self.assertEqual(normalize_chat_key("/app"), "/app")
        self.assertEqual(normalize_chat_key("https://example.com/other"), "")
        self.assertEqual(normalize_chat_key(""), "")
        self.assertEqual(normalize_chat_key(None), "")

    def test_is_persistent_chat_key(self) -> None:
        self.assertTrue(is_persistent_chat_key("/app/abcd1234"))
        self.assertTrue(is_persistent_chat_key("https://gemini.google.com/app/abcd1234"))
        self.assertFalse(is_persistent_chat_key("/app"))
        self.assertFalse(is_persistent_chat_key("https://gemini.google.com/app"))
        self.assertFalse(is_persistent_chat_key(""))

    def test_prefix_and_mention_detection(self) -> None:
        self.assertEqual(sanitize_mention_prefix("  @ArcPilot "), "ArcPilot")
        self.assertEqual(sanitize_mention_prefix("@@@"), DEFAULT_MENTION_PREFIX)
        self.assertEqual(len(sanitize_mention_prefix("x" * 90)), 48)
        self.assertTrue(text_has_mention("@ArcPilot check this", "ArcPilot"))
        self.assertTrue(text_has_mention("@arcpilot ", "ArcPilot"))
        self.assertFalse(text_has_mention("hello world", "ArcPilot"))
        self.assertTrue(is_mention_only_text("  @ArcPilot \u200b ", "ArcPilot"))
        self.assertFalse(is_mention_only_text("@ArcPilot hello", "ArcPilot"))


class TestAutoMentionStateMachine(unittest.TestCase):
    def test_activation_and_all_chats_and_enabled_toggle(self) -> None:
        sm = AutoMentionStateMachine(enabled=True, all_chats=False, prefix="ArcPilot")
        snap = _blank_focused_snap("/app/chat_aaaa")
        self.assertFalse(sm.evaluate(snap, now=10.0))

        sm.activate_chat("/app/chat_aaaa")
        self.assertTrue(sm.is_chat_active("/app/chat_aaaa"))
        self.assertTrue(sm.evaluate(snap, now=12.0))

        # Global disable blocks even active chat
        sm.enabled = False
        self.assertFalse(sm.is_chat_active("/app/chat_aaaa"))
        self.assertFalse(sm.evaluate(snap, now=20.0))

        # All-chats mode activates arbitrary chat when enabled
        sm.enabled = True
        sm.all_chats = True
        self.assertTrue(sm.is_chat_active("/app/chat_bbbb"))
        self.assertTrue(sm.evaluate(_blank_focused_snap("/app/chat_bbbb"), now=25.0))

    def test_app_to_persistent_chat_inheritance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "auto_mention_chats.json"
            sm = AutoMentionStateMachine(state_path=state_path, enabled=True)
            sm.evaluate(_blank_focused_snap("/app"), now=1.0)
            self.assertTrue(sm.toggle_chat("/app"))
            self.assertTrue(sm.is_chat_active("/app"))

            # User creates a new chat and URL transitions from /app -> /app/newchat99
            self.assertTrue(sm.evaluate(_blank_focused_snap("/app/newchat99"), now=5.0))
            self.assertTrue(sm.is_chat_active("/app/newchat99"))
            self.assertFalse(sm.is_chat_active("/app"))

            # Reload from disk confirms /app/newchat99 was persisted
            reloaded = AutoMentionStateMachine(state_path=state_path, enabled=True)
            self.assertTrue(reloaded.is_chat_active("/app/newchat99"))
            self.assertIn("/app/newchat99", reloaded.activated_chats)

    def test_auto_activate_on_active_calls(self) -> None:
        sm = AutoMentionStateMachine(enabled=True, all_chats=False)
        snap = _blank_focused_snap("/app/chat_tool1", editor_blank=False, editor_text="working")
        self.assertFalse(sm.is_chat_active("/app/chat_tool1"))
        self.assertFalse(sm.evaluate(snap, has_active_calls=True, now=10.0))
        self.assertTrue(sm.is_chat_active("/app/chat_tool1"))
        # Once blank & idle, auto-injects
        self.assertTrue(sm.evaluate(_blank_focused_snap("/app/chat_tool1"), now=15.0))

    def test_manual_backspace_backoff_and_recovery(self) -> None:
        sm = AutoMentionStateMachine(enabled=True, all_chats=False, cooldown_sec=1.8)
        chat = "/app/chat_back1"
        sm.activate_chat(chat)

        # 1. Fresh injection happens
        self.assertTrue(sm.evaluate(_blank_focused_snap(chat), now=10.0))
        # 2. Editor now contains only '@ArcPilot '
        self.assertFalse(
            sm.evaluate(
                _blank_focused_snap(chat, editor_blank=False, editor_text="@ArcPilot ", has_mention=True),
                now=10.5,
            )
        )
        # 3. User deletes '@ArcPilot ' (even quickly or while generating/backspacing) -> stays suppressed for this turn!
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat, editor_blank=False, editor_text="@ArcP"), now=10.7))
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat, editor_blank=False, editor_text="@A"), now=10.8))
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat, is_generating=True), now=10.9))
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat, is_generating=True), now=20.0))
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat, is_generating=False), now=25.0))

        # 4a. Flickering is_generating during active tool calls does NOT re-inject in the same turn.
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat, is_generating=True), has_active_calls=True, now=26.0))
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat, is_generating=False), has_active_calls=True, now=27.0))
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat, is_generating=True), has_active_calls=True, now=28.0))

        # 4b. Authoritative submission_seq tracking: editing/clearing drafts or deleting from head while generating NEVER re-injects until submission_seq advances.
        r1 = "a1b2c3d4e5f60001"
        r2 = "a1b2c3d4e5f60002"
        r3 = "a1b2c3d4e5f60003"
        r4 = "a1b2c3d4e5f60004"
        r5 = "a1b2c3d4e5f60005"
        # First turn submission_seq 0 -> 1 unlocks once when editor is blank
        self.assertTrue(
            sm.evaluate(_blank_focused_snap(chat, is_generating=True, dom_turn_seq=1, tab_instance_id="t1", turn_id=r1, submission_seq=1), now=30.0)
        )
        # While generating in turn 1, user types draft or deletes from head ("ArcPilot" -> "Pilot" -> "") -> must stay suppressed!
        self.assertFalse(
            sm.evaluate(_blank_focused_snap(chat, editor_blank=False, editor_text="draft text", is_generating=True, dom_turn_seq=1, tab_instance_id="t1", turn_id=r1, submission_seq=1), now=30.2)
        )
        self.assertFalse(
            sm.evaluate(_blank_focused_snap(chat, is_generating=True, dom_turn_seq=1, tab_instance_id="t1", turn_id=r1, submission_seq=1), now=32.5)
        )
        self.assertFalse(
            sm.evaluate(_blank_focused_snap(chat, editor_blank=False, editor_text="ArcPilot ", is_generating=True, dom_turn_seq=1, tab_instance_id="t1", turn_id=r1, submission_seq=1), now=32.6)
        )
        self.assertFalse(
            sm.evaluate(_blank_focused_snap(chat, is_generating=True, dom_turn_seq=1, tab_instance_id="t1", turn_id=r1, submission_seq=1), now=35.0)
        )
        # Only actual submission_seq=2 unlocks once (and subsequent RID confirmation does NOT double-inject).
        self.assertTrue(
            sm.evaluate(_blank_focused_snap(chat, is_generating=True, dom_turn_seq=2, tab_instance_id="t1", turn_id="", submission_seq=2), now=37.0)
        )
        self.assertFalse(
            sm.evaluate(_blank_focused_snap(chat, is_generating=True, dom_turn_seq=2, tab_instance_id="t1", turn_id=r2, submission_seq=2), now=37.2)
        )
        self.assertFalse(
            sm.evaluate(_blank_focused_snap(chat, is_generating=False, dom_turn_seq=2, tab_instance_id="t1", turn_id=r2, submission_seq=2), now=39.5)
        )

        # 4c. Next turn with identical prompt text (submission_seq 2 -> 3, pending -> confirmed) unlocks ONCE on pending and NEVER re-triggers on RID arrival.
        self.assertTrue(
            sm.evaluate(_blank_focused_snap(chat, is_generating=True, dom_turn_seq=3, tab_instance_id="t1", turn_id="", submission_seq=3), now=40.0)
        )
        self.assertFalse(
            sm.evaluate(_blank_focused_snap(chat, is_generating=True, dom_turn_seq=3, tab_instance_id="t1", turn_id=r3, submission_seq=3), now=42.5)
        )
        self.assertFalse(
            sm.evaluate(_blank_focused_snap(chat, is_generating=False, dom_turn_seq=3, tab_instance_id="t1", turn_id=r3, submission_seq=3), now=45.0)
        )

        # 4d. Failed SendInput rolls back consumption so retry succeeds after cooldown.
        self.assertTrue(
            sm.evaluate(_blank_focused_snap(chat, is_generating=True, dom_turn_seq=4, tab_instance_id="t1", turn_id=r4, submission_seq=4), now=50.0)
        )
        sm.rollback_failed_inject(chat)
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat, dom_turn_seq=4, tab_instance_id="t1", turn_id=r4, submission_seq=4), now=51.0))
        self.assertTrue(sm.evaluate(_blank_focused_snap(chat, dom_turn_seq=4, tab_instance_id="t1", turn_id=r4, submission_seq=4), now=52.0))

        # 4e. Direct new confirmed RID with submission_seq advance unlocks cleanly once.
        self.assertTrue(
            sm.evaluate(_blank_focused_snap(chat, is_generating=True, dom_turn_seq=5, tab_instance_id="t1", turn_id=r5, submission_seq=5), now=55.0)
        )

        # 4f. Once submission_seq tracking is active, turn_id/dom_seq fluctuations without submission_seq advance NEVER reset consumption.
        self.assertFalse(
            sm.evaluate(_blank_focused_snap(chat, is_generating=True, dom_turn_seq=5, tab_instance_id="t1", turn_id="", submission_seq=5), now=57.0)
        )
        self.assertFalse(
            sm.evaluate(_blank_focused_snap(chat, is_generating=True, dom_turn_seq=6, tab_instance_id="t1", turn_id=r4, submission_seq=5), now=59.0)
        )
        self.assertFalse(
            sm.evaluate(_blank_focused_snap(chat, is_generating=False, dom_turn_seq=6, tab_instance_id="t1", turn_id=r5, submission_seq=0), now=61.0)
        )
        self.assertTrue(
            sm.evaluate(_blank_focused_snap(chat, is_generating=True, dom_turn_seq=6, tab_instance_id="t1", turn_id="", submission_seq=6), now=63.0)
        )

    def test_pure_uia_fallback_and_manual_mention_baseline_guard(self) -> None:
        # Tier 3 pure UIA fallback: clearing draft while generating does NOT re-inject; sending from idle DOES unlock once.
        sm = AutoMentionStateMachine(enabled=True, all_chats=False, cooldown_sec=1.0)
        chat = "/app/chat_uia_only"
        sm.activate_chat(chat)
        self.assertTrue(sm.evaluate(_blank_focused_snap(chat), now=10.0))
        # Draft typed & cleared while AI is already generating -> no re-inject
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat, editor_blank=False, editor_text="abc", is_generating=True), now=11.0))
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat, is_generating=True), now=13.0))
        # Draft typed while idle, then sent (blank + generating) -> unlocks once
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat, editor_blank=False, editor_text="real msg", is_generating=False), now=15.0))
        self.assertTrue(sm.evaluate(_blank_focused_snap(chat, is_generating=True), now=16.5))
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat, is_generating=True), now=18.5))

        # Mid-chat manual mention / toggle baseline guard: None -> 3 must NOT falsely advance turn.
        chat2 = "/app/chat_mid_toggle"
        sm.activate_chat(chat2)
        sm.mark_manual_mention(chat2, now=20.0)
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat2, is_generating=True, submission_seq=3), now=22.0))
        self.assertTrue(sm.evaluate(_blank_focused_snap(chat2, is_generating=True, submission_seq=4), now=24.0))

        # Cross-tab reload resets stale submission_seq baseline so new tab starting at 0 -> 1 still unlocks.
        chat3 = "/app/chat_reload"
        sm.activate_chat(chat3)
        self.assertTrue(sm.evaluate(_blank_focused_snap(chat3, tab_instance_id="tab1", submission_seq=5), now=30.0))
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat3, tab_instance_id="tab2", submission_seq=0), now=32.0))
        self.assertTrue(sm.evaluate(_blank_focused_snap(chat3, tab_instance_id="tab2", submission_seq=1), now=34.0))

    def test_gating_cooldown_generating_approvals_unfocused(self) -> None:
        sm = AutoMentionStateMachine(enabled=True, all_chats=True, cooldown_sec=1.8)
        chat = "/app/chat_gate1"
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat, foreground=False), now=10.0))
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat, editor_focused=False), now=10.0))
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat, editor_found=False), now=10.0))
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat), has_pending_approvals=True, now=10.0))
        self.assertFalse(
            sm.evaluate(_blank_focused_snap(chat, editor_blank=True, has_mention=True), now=10.0)
        )

        # Injects immediately even while generating, then respects cooldown on next turn.
        self.assertTrue(sm.evaluate(_blank_focused_snap(chat, is_generating=True, dom_turn_seq=1, tab_instance_id="t1"), now=10.0))
        sm.evaluate(_blank_focused_snap(chat, editor_blank=False, editor_text="draft", dom_turn_seq=1, tab_instance_id="t1"), now=10.5)
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat, is_generating=True, dom_turn_seq=2, tab_instance_id="t1"), now=11.0))
        self.assertTrue(sm.evaluate(_blank_focused_snap(chat, dom_turn_seq=2, tab_instance_id="t1"), now=12.0))

    def test_persistence_round_trip_and_max_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "auto_mention_chats.json"
            sm = AutoMentionStateMachine(state_path=state_path)
            for idx in range(MAX_ACTIVATED_CHATS + 15):
                sm.activate_chat(f"/app/chat_{idx:04d}")
            self.assertEqual(len(sm.activated_chats), MAX_ACTIVATED_CHATS)
            self.assertNotIn("/app/chat_0000", sm.activated_chats)
            self.assertIn(f"/app/chat_{MAX_ACTIVATED_CHATS + 14:04d}", sm.activated_chats)

            raw = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(len(raw["activatedChats"]), MAX_ACTIVATED_CHATS)

            sm2 = AutoMentionStateMachine(state_path=state_path)
            self.assertEqual(sm2.activated_chats, sm.activated_chats)

    def test_manual_deactivate_blocks_active_calls_reactivation(self) -> None:
        sm = AutoMentionStateMachine()
        chat = "/app/chat_optout"
        sm.activate_chat(chat)
        self.assertTrue(sm.is_chat_active(chat))
        # User clicks Auto-@ OFF -> must stay off even when MCP tool calls run
        self.assertFalse(sm.toggle_chat(chat))
        self.assertFalse(sm.is_chat_active(chat))
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat), has_active_calls=True, now=10.0))
        self.assertFalse(sm.is_chat_active(chat))
        # User clicks Auto-@ ON again -> reactivates cleanly
        self.assertTrue(sm.toggle_chat(chat))
        self.assertTrue(sm.is_chat_active(chat))
        self.assertEqual(sm.current_chat_key, chat)
        self.assertTrue(sm.evaluate(_blank_focused_snap(chat), now=12.0))
        # Failed SendInput rollback clears manual-delete tracking while preserving cooldown
        sm.rollback_failed_inject(chat)
        self.assertFalse(sm.evaluate(_blank_focused_snap(chat), now=13.0))
        self.assertTrue(sm.evaluate(_blank_focused_snap(chat), now=14.0))


class TestPillGeometryAndPrefs(unittest.TestCase):
    def test_compute_bottom_center_pill_rect_normal(self) -> None:
        x, y, w, h = compute_bottom_center_pill_rect((100, 50, 1100, 850), PILL_BASE_WIDTH, PILL_BASE_HEIGHT, 4)
        self.assertEqual((x, y, w, h), (510, 818, 180, 28))

    def test_compute_bottom_center_pill_rect_maximized(self) -> None:
        x, y, w, h = compute_bottom_center_pill_rect((0, 0, 1920, 1040), PILL_BASE_WIDTH, PILL_BASE_HEIGHT, 4)
        self.assertEqual((x, y, w, h), (870, 1008, 180, 28))

    def test_compute_bottom_center_pill_rect_narrow_clamped(self) -> None:
        x, y, w, h = compute_bottom_center_pill_rect((200, 100, 280, 500), PILL_BASE_WIDTH, PILL_BASE_HEIGHT, 4)
        self.assertEqual((x, y, w, h), (200, 468, 180, 28))

    def test_compute_bottom_center_pill_rect_dpi_scaled(self) -> None:
        x, y, w, h = compute_bottom_center_pill_rect((0, 0, 1600, 900), 222, 36, 6)
        self.assertEqual((x, y, w, h), (689, 858, 222, 36))

    def test_sanitize_desktop_prefs_auto_mention_keys(self) -> None:
        defaults = sanitize_desktop_prefs({})
        self.assertTrue(defaults["autoMentionPillVisible"])
        self.assertFalse(defaults["autoMentionAllChats"])
        self.assertEqual(defaults["autoMentionPrefix"], "ArcPilot")
        self.assertEqual(DEFAULT_DESKTOP_PREFS["autoMentionPrefix"], "ArcPilot")

        custom = sanitize_desktop_prefs({
            "autoMentionPillVisible": False,
            "autoMentionAllChats": True,
            "autoMentionPrefix": "  @LocalPilot  ",
        })
        self.assertFalse(custom["autoMentionPillVisible"])
        self.assertTrue(custom["autoMentionAllChats"])
        self.assertEqual(custom["autoMentionPrefix"], "LocalPilot")

        fallback = sanitize_desktop_prefs({"autoMentionPrefix": "   @@@   "})
        self.assertEqual(fallback["autoMentionPrefix"], "ArcPilot")

        long_pref = sanitize_desktop_prefs({"autoMentionPrefix": "A" * 100})
        self.assertEqual(len(long_pref["autoMentionPrefix"]), 48)

    def test_dock_follower_target_bounds_callback_hook(self) -> None:
        events: list[tuple[int, tuple[int, int, int, int] | None, bool]] = []
        follower = Win32DockFollower(
            get_hud_hwnd=lambda: 0,
            get_exclude_hwnds=lambda: set(),
            on_target_bounds=lambda h, r, v: events.append((h, r, v)),
        )
        follower._emit_target_bounds(12345, (10, 20, 910, 720), True)
        follower._emit_target_bounds(0, None, False)
        self.assertEqual(events, [(12345, (10, 20, 910, 720), True), (0, None, False)])

        # Callback exceptions must never propagate
        follower.set_on_target_bounds(lambda _h, _r, _v: (_ for _ in ()).throw(RuntimeError("boom")))
        follower._emit_target_bounds(1, (0, 0, 100, 100), True)


if __name__ == "__main__":
    unittest.main()
