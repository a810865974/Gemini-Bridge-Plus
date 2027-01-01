"""Unit tests for the native 16-hex RID tri-state machine in gemini_client_state."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from gemini_bridge.gembridge_ext import gemini_chat_probe as probe
from gemini_bridge.gembridge_ext import gemini_client_state as state
from gemini_bridge.gembridge_ext import turn_binding

RID_1 = "a1b2c3d4e5f60001"
RID_2 = "a1b2c3d4e5f60002"
RID_3 = "a1b2c3d4e5f60003"


class TestNativeTurnState(unittest.TestCase):
    def setUp(self) -> None:
        probe.clear_cached_gemini_chat()
        self.addCleanup(probe.clear_cached_gemini_chat)
        self.events: list[dict] = []
        self.addCleanup(state.subscribe_state_events(self.events.append))

    def test_same_confirmed_rid_never_splits_on_prompt_expansion_or_seq_reset(self) -> None:
        short_prompt = "请帮我重构整个轮次状态机" * 4  # ~48-91 chars preview
        long_prompt = short_prompt + "，补充完整需求细节" * 200

        s1 = state.publish_observation(
            "chat_1",
            turn_id=RID_1,
            identity_status="confirmed",
            turn_prompt=short_prompt,
            dom_turn_seq=10,
            tab_instance_id="uia-desktop",
            is_generating=True,
            now=10.0,
        )
        self.assertEqual(s1["turnId"], RID_1)
        self.assertEqual(s1["identityStatus"], "confirmed")
        self.assertEqual([e["type"] for e in self.events], ["turn_confirmed"])
        self.events.clear()

        # Prompt expands from short snippet to full 3000+ chars -> same RID, no split, no events.
        s2 = state.publish_observation(
            "chat_1",
            turn_id=RID_1,
            identity_status="confirmed",
            turn_prompt=long_prompt,
            dom_turn_seq=10,
            tab_instance_id="uia-desktop",
            is_generating=True,
            now=10.5,
        )
        self.assertEqual(s2["turnId"], RID_1)
        self.assertEqual(s2["submissionSeq"], s1["submissionSeq"])
        self.assertNotEqual(s2["turnPrompt"], s1["turnPrompt"])
        self.assertEqual(self.events, [])

        # DOM seq reset after page reload with same RID -> still same turn, no split.
        s3 = state.publish_observation(
            "chat_1",
            turn_id=RID_1,
            identity_status="confirmed",
            turn_prompt=long_prompt,
            dom_turn_seq=0,
            tab_instance_id="uia-desktop",
            is_generating=True,
            now=11.0,
        )
        self.assertEqual(s3["turnId"], RID_1)
        self.assertEqual(s3["domTurnSeq"], 0)
        self.assertEqual(self.events, [])

    def test_pending_to_confirmed_emits_submission_started_only_once(self) -> None:
        p1 = state.publish_observation(
            "chat_p",
            identity_status="pending",
            turn_prompt="第一步",
            dom_turn_seq=1,
            tab_instance_id="uia-desktop",
            is_generating=True,
            now=1.0,
        )
        self.assertEqual(p1["turnId"], "")
        self.assertEqual(p1["identityStatus"], "pending")
        self.assertEqual(p1["submissionSeq"], 1)
        self.assertEqual([e["type"] for e in self.events], ["submission_started"])
        self.assertEqual(state.notify_turn_tool_start("chat_p", "第一步"), "")

        # Repeated pending sample for same seq does NOT re-emit submission_started.
        p2 = state.publish_observation(
            "chat_p",
            identity_status="pending",
            turn_prompt="第一步",
            dom_turn_seq=1,
            tab_instance_id="uia-desktop",
            is_generating=True,
            now=1.2,
        )
        self.assertEqual(p2["submissionSeq"], 1)
        self.assertEqual([e["type"] for e in self.events], ["submission_started"])

        # Pending -> confirmed emits turn_confirmed ONLY, never a second submission_started.
        c1 = state.publish_observation(
            "chat_p",
            turn_id=RID_1,
            identity_status="confirmed",
            turn_prompt="第一步",
            dom_turn_seq=1,
            tab_instance_id="uia-desktop",
            is_generating=True,
            now=1.5,
        )
        self.assertEqual(c1["turnId"], RID_1)
        self.assertEqual(c1["identityStatus"], "confirmed")
        self.assertEqual(c1["submissionSeq"], 1)
        self.assertEqual([e["type"] for e in self.events], ["submission_started", "turn_confirmed"])
        self.assertEqual(self.events[1]["turnId"], RID_1)
        self.assertEqual(self.events[1]["submissionSeq"], 1)
        self.assertEqual(self.events[1]["domTurnSeq"], 1)
        self.assertEqual(self.events[1]["tabInstanceId"], "uia-desktop")
        self.assertEqual(state.notify_turn_tool_start("chat_p", "第一步"), RID_1)

        # Next submission enters pending: clears turnId immediately (never borrows RID_1).
        self.events.clear()
        p_next = state.publish_observation(
            "chat_p",
            identity_status="pending",
            turn_prompt="第二步",
            dom_turn_seq=2,
            tab_instance_id="uia-desktop",
            is_generating=True,
            now=2.0,
        )
        self.assertEqual(p_next["turnId"], "")
        self.assertEqual(p_next["identityStatus"], "pending")
        self.assertEqual(p_next["submissionSeq"], 2)
        self.assertEqual([e["type"] for e in self.events], ["turn_settled", "submission_started"])
        self.assertEqual(self.events[0]["turnId"], RID_1)
        self.assertEqual(state.notify_turn_tool_start("chat_p", "第二步"), "")

    def test_repeated_identical_prompt_with_different_rids_splits_cleanly(self) -> None:
        s1 = state.publish_observation(
            "chat_dup",
            turn_id=RID_1,
            identity_status="confirmed",
            turn_prompt="继续",
            dom_turn_seq=5,
            tab_instance_id="uia-desktop",
            is_generating=False,
            now=10.0,
        )
        self.events.clear()

        s2 = state.publish_observation(
            "chat_dup",
            turn_id=RID_2,
            identity_status="confirmed",
            turn_prompt="继续",
            dom_turn_seq=6,
            tab_instance_id="uia-desktop",
            is_generating=False,
            now=11.0,
        )
        self.assertEqual(s1["turnId"], RID_1)
        self.assertEqual(s2["turnId"], RID_2)
        self.assertNotIn("@", s1["turnId"])
        self.assertNotIn("@", s2["turnId"])
        self.assertEqual(s2["submissionSeq"], s1["submissionSeq"] + 1)
        self.assertEqual(
            [e["type"] for e in self.events],
            ["turn_settled", "submission_started", "turn_confirmed"],
        )
        self.assertEqual(self.events[0]["turnId"], RID_1)
        self.assertEqual(self.events[2]["turnId"], RID_2)

    def _start_unknown_tool(self, now: float) -> tuple[str, str | None]:
        ctx = state.get_chat_snapshot("chat_u")
        self.assertEqual(ctx["identityStatus"], "unknown")
        with patch.object(probe, "get_active_gemini_chat", return_value=ctx), patch.object(state.time, "time", return_value=now):
            _, _, _, prompt, _, _, card = turn_binding.resolve_tool_start(
                chat_path=None, chat_title=None, turn_id=None, turn_prompt=None,
            )
        return card, prompt

    def test_transient_unknown_keeps_live_card(self) -> None:
        state.publish_observation("chat_u", turn_id=RID_1, turn_prompt="原始问题", is_generating=True, observed_at=10)
        card = state.execution_card("chat_u", RID_1, now=10)
        state.publish_observation("chat_u", identity_status="unknown", observed_at=11)
        self.assertEqual(self._start_unknown_tool(12), (card, "原始问题"))

    def test_unknown_tool_after_settlement_gets_clean_card(self) -> None:
        first = state.publish_observation("chat_u", turn_id=RID_1, turn_prompt="原始问题", is_generating=True, now=1)
        state.publish_observation("chat_u", turn_id=RID_1, is_generating=False, now=2)
        state.publish_observation("chat_u", turn_id=RID_1, is_generating=False, now=5)
        self.assertEqual(self.events[-1]["type"], "turn_settled")
        state.publish_observation("chat_u", identity_status="unknown")
        card, prompt = self._start_unknown_tool(6)
        self.assertNotEqual(card, first["cardId"])
        self.assertIsNone(prompt)
        self.assertEqual(state.get_chat_snapshot("chat_u")["turnPrompt"], "")

    def test_unknown_tool_after_idle_timeout_gets_clean_card(self) -> None:
        state.publish_observation("chat_u", identity_status="unknown", turn_prompt="原始问题", observed_at=10)
        old_card, _ = self._start_unknown_tool(10)
        state.publish_observation("chat_u", identity_status="unknown", observed_at=610)
        card, prompt = self._start_unknown_tool(611)
        self.assertNotEqual(card, old_card)
        self.assertIsNone(prompt)
        snap = state.get_chat_snapshot("chat_u")
        self.assertEqual((snap["cardId"], snap["turnPrompt"], snap["turnTitle"]), (card, "", ""))

    def test_unknown_new_prompt_rotates_card_immediately(self) -> None:
        first = state.publish_observation("chat_u", turn_id=RID_1, turn_prompt="原始问题")
        second = state.publish_observation("chat_u", identity_status="unknown", turn_prompt="新的问题")
        self.assertNotEqual(second["cardId"], first["cardId"])

    def test_unknown_preserves_metadata_and_never_splits_or_settles(self) -> None:
        s1 = state.publish_observation(
            "chat_u",
            "Alpha",
            "/app/chat_u",
            turn_id=RID_1,
            identity_status="confirmed",
            turn_prompt="原始问题",
            dom_turn_seq=8,
            tab_instance_id="uia-desktop",
            is_generating=True,
            now=0.0,
        )
        self.events.clear()

        # Unknown observations (e.g. UIA timeout or conflicting RIDs) must not split or settle.
        u1 = state.publish_observation(
            "chat_u",
            identity_status="unknown",
            is_generating=False,
            now=1.0,
        )
        u2 = state.publish_observation(
            "chat_u",
            identity_status="unknown",
            is_generating=False,
            now=5.0,
        )
        for snap in (u1, u2):
            self.assertEqual(snap["identityStatus"], "unknown")
            self.assertEqual(snap["chatTitle"], "Alpha")
            self.assertEqual(snap["turnId"], RID_1)
            self.assertEqual(snap["turnPrompt"], "原始问题")
            self.assertEqual(snap["domTurnSeq"], 8)
            self.assertEqual(snap["submissionSeq"], s1["submissionSeq"])
        self.assertEqual(self.events, [])
        # While unknown, tool start must NOT inherit stale RID or flip snapshot to confirmed.
        self.assertEqual(state.notify_turn_tool_start("chat_u", "原始问题"), "")
        self.assertEqual(state.get_chat_snapshot("chat_u")["identityStatus"], "unknown")
        # Partial update without confirmed RID keeps identityStatus unknown.
        u3 = state.publish_observation("chat_u", is_generating=False, now=5.5)
        self.assertEqual(u3["identityStatus"], "unknown")
        self.assertEqual(self.events, [])

        # Recovery with the same RID resumes without splitting and settles cleanly once idle.
        r1 = state.publish_observation(
            "chat_u",
            turn_id=RID_1,
            identity_status="confirmed",
            dom_turn_seq=8,
            tab_instance_id="uia-desktop",
            is_generating=False,
            now=6.0,
        )
        self.assertEqual(r1["identityStatus"], "confirmed")
        self.assertEqual(self.events, [])
        r2 = state.publish_observation(
            "chat_u",
            turn_id=RID_1,
            identity_status="confirmed",
            dom_turn_seq=8,
            tab_instance_id="uia-desktop",
            is_generating=False,
            now=7.6,
        )
        self.assertEqual(r2["turnId"], RID_1)
        self.assertEqual(self.events, [{"type": "turn_settled", **r2}])

        # Direct next RID after RID_1 already settled must NOT emit duplicate turn_settled for RID_1.
        self.events.clear()
        s3 = state.publish_observation(
            "chat_u",
            turn_id=RID_3,
            identity_status="confirmed",
            turn_prompt="下一问",
            dom_turn_seq=9,
            tab_instance_id="uia-desktop",
            is_generating=True,
            now=8.0,
        )
        self.assertEqual(s3["turnId"], RID_3)
        self.assertEqual(
            [e["type"] for e in self.events],
            ["submission_started", "turn_confirmed"],
        )

    def test_same_turn_rid_disappearance_downgrades_to_unknown_without_ghost_submission(self) -> None:
        s1 = state.publish_observation(
            "chat_ghost",
            turn_id=RID_1,
            identity_status="confirmed",
            turn_prompt="稳定问题",
            dom_turn_seq=10,
            tab_instance_id="uia-desktop",
            is_generating=True,
            now=1.0,
        )
        self.events.clear()

        # Same doc + same dom_turn_seq suddenly misses RID -> downgrades to unknown, never bumps submissionSeq.
        lost = state.publish_observation(
            "chat_ghost",
            identity_status="pending",
            turn_prompt="稳定问题",
            dom_turn_seq=10,
            tab_instance_id="uia-desktop",
            is_generating=True,
            now=1.2,
        )
        self.assertEqual(lost["identityStatus"], "unknown")
        self.assertEqual(lost["submissionSeq"], s1["submissionSeq"])
        self.assertEqual(lost["turnId"], RID_1)
        self.assertEqual(self.events, [])

        # RID reappears on same turn -> back to confirmed with zero duplicate events.
        back = state.publish_observation(
            "chat_ghost",
            turn_id=RID_1,
            identity_status="confirmed",
            turn_prompt="稳定问题",
            dom_turn_seq=10,
            tab_instance_id="uia-desktop",
            is_generating=True,
            now=1.5,
        )
        self.assertEqual(back["identityStatus"], "confirmed")
        self.assertEqual(back["submissionSeq"], s1["submissionSeq"])
        self.assertEqual(back["turnId"], RID_1)
        self.assertEqual(self.events, [])

    def test_pending_generating_evidence_preserves_settled_edge_and_deduplicates_settled(self) -> None:
        state.publish_observation(
            "chat_edge",
            identity_status="pending",
            turn_prompt="快速回答",
            dom_turn_seq=1,
            tab_instance_id="uia-desktop",
            is_generating=True,
            now=0.0,
        )
        self.events.clear()

        # First confirmed arrives already idle -> must still arm debounce from pending generating evidence.
        c1 = state.publish_observation(
            "chat_edge",
            turn_id=RID_1,
            identity_status="confirmed",
            turn_prompt="快速回答",
            dom_turn_seq=1,
            tab_instance_id="uia-desktop",
            is_generating=False,
            now=1.0,
        )
        self.assertEqual([e["type"] for e in self.events], ["turn_confirmed"])
        self.assertEqual(c1["turnId"], RID_1)

        c2 = state.publish_observation(
            "chat_edge",
            turn_id=RID_1,
            identity_status="confirmed",
            turn_prompt="快速回答",
            dom_turn_seq=1,
            tab_instance_id="uia-desktop",
            is_generating=False,
            now=2.6,
        )
        self.assertEqual([e["type"] for e in self.events], ["turn_confirmed", "turn_settled"])
        self.assertEqual(self.events[1]["turnId"], c2["turnId"])

        # Advancing to next turn or switching chats must NOT re-emit turn_settled for RID_1.
        self.events.clear()
        state.publish_observation(
            "chat_edge",
            identity_status="pending",
            turn_prompt="下一问",
            dom_turn_seq=2,
            tab_instance_id="uia-desktop",
            is_generating=True,
            now=3.0,
        )
        self.assertEqual([e["type"] for e in self.events], ["submission_started"])
        state.publish_observation(
            "chat_other",
            turn_id=RID_2,
            identity_status="confirmed",
            turn_prompt="其他会话",
            now=4.0,
        )
        settled_rids = [e["turnId"] for e in self.events if e["type"] == "turn_settled"]
        self.assertNotIn(RID_1, settled_rids)

    def test_cold_start_idle_explicit_pending_establishes_baseline_without_submission_started(self) -> None:
        # Cold-start idle explicit pending must NOT bump submissionSeq or emit submission_started.
        b1 = state.publish_observation(
            "chat_cold_idle",
            identity_status="pending",
            turn_prompt="基线问题",
            dom_turn_seq=5,
            tab_instance_id="uia-desktop",
            is_generating=False,
            awaiting_consent=False,
            now=1.0,
        )
        self.assertEqual(b1["identityStatus"], "pending")
        self.assertEqual(b1["submissionSeq"], 0)
        self.assertEqual(b1["domTurnSeq"], 5)
        self.assertEqual(b1["tabInstanceId"], "uia-desktop")
        self.assertEqual(b1["turnPrompt"], "基线问题")
        self.assertEqual(self.events, [])

        # Repeated idle pending sample at same seq still stays at baseline without emitting.
        b2 = state.publish_observation(
            "chat_cold_idle",
            identity_status="pending",
            turn_prompt="基线问题",
            dom_turn_seq=5,
            tab_instance_id="uia-desktop",
            is_generating=False,
            now=1.5,
        )
        self.assertEqual(b2["submissionSeq"], 0)
        self.assertEqual(self.events, [])

        # Once generating=True occurs, submissionSeq increments and submission_started emits normally.
        g1 = state.publish_observation(
            "chat_cold_idle",
            identity_status="pending",
            turn_prompt="基线问题",
            dom_turn_seq=5,
            tab_instance_id="uia-desktop",
            is_generating=True,
            now=2.0,
        )
        self.assertEqual(g1["submissionSeq"], 1)
        self.assertEqual([e["type"] for e in self.events], ["submission_started"])

        # Also verify cold-start idle pending followed by seq_advanced emits submission_started.
        self.events.clear()
        state.publish_observation(
            "chat_cold_adv",
            identity_status="pending",
            turn_prompt="旧基线",
            dom_turn_seq=3,
            tab_instance_id="uia-desktop",
            is_generating=False,
            now=1.0,
        )
        self.assertEqual(self.events, [])
        adv = state.publish_observation(
            "chat_cold_adv",
            identity_status="pending",
            turn_prompt="新问题",
            dom_turn_seq=4,
            tab_instance_id="uia-desktop",
            is_generating=False,
            now=2.0,
        )
        self.assertEqual(adv["submissionSeq"], 1)
        self.assertEqual([e["type"] for e in self.events], ["submission_started"])


if __name__ == "__main__":
    unittest.main()
