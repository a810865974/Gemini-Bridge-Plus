"""Tests for dual-generation native RID identity, data-turn-status settlement, and zero feedback dependency."""
from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from gemini_bridge.gembridge_ext import chat_dom_extract as dom, chat_dom_identity as identity

CID = "a1b2c3d4e5f67890"
URL = f"https://gemini.google.com/u/0/app/{CID}"
RID_1 = "1111222233334444"
RID_2 = "5555666677778888"


class NativeRidDomTests(unittest.IsolatedAsyncioTestCase):
    def test_normalize_rid_supports_react_angular_and_excludes_chat_id(self) -> None:
        self.assertEqual(identity.normalize_rid("ABCDEF0123456789"), "abcdef0123456789")
        self.assertEqual(identity.normalize_rid("r_ABCDEF0123456789"), "abcdef0123456789")
        self.assertEqual(
            identity.normalize_rid("model-response-message-contentr_0123456789abcdef"),
            "0123456789abcdef",
        )
        self.assertEqual(
            identity.normalize_rid("message-content-id-r_0123456789abcdef"),
            "0123456789abcdef",
        )
        # Reject chat_id root collision and non-16-hex strings.
        self.assertEqual(identity.normalize_rid(CID, chat_id=CID), "")
        self.assertEqual(identity.normalize_rid(CID.upper(), chat_id=CID), "")
        self.assertEqual(identity.normalize_rid("short123"), "")
        self.assertEqual(identity.normalize_rid("not_hex_16_chars"), "")

    def test_extract_js_has_dual_dom_identity_and_zero_feedback_dependency(self) -> None:
        script = dom._EXTRACT_TURNS_JS
        for forbidden in (
            "has_feedback",
            "答得好",
            "答得不好",
            "good response",
            "bad response",
            "thumbs up",
            "thumbs down",
            "STOP_SEL",
        ):
            self.assertNotIn(forbidden, script)
        for required in (
            "extractNativeRid",
            "nearestHexAncestor",
            "isSingleTurnContainer",
            "pageChatId",
            ".conversation-container[id]",
            "model-response-message-contentr_",
            "message-content-id-r_",
            "data-turn-status",
            "readTurnStatus",
            "turn_status",
            "hydrated",
        ):
            self.assertIn(required, script)

    def test_is_turn_settled_rules_streaming_settled_and_fingerprint(self) -> None:
        # 1. streaming ALWAYS blocks even with identical fingerprints.
        streaming = {"rid": RID_1, "assistant_text": "hello", "turn_status": "streaming", "pending": False}
        fp = identity.turn_fingerprint(streaming, 0)
        self.assertFalse(identity.is_turn_settled(streaming, prev_fp=fp, curr_fp=fp))

        # 2. settled with text, media, or canvas confirms immediately without prev_fp.
        self.assertTrue(identity.is_turn_settled({"rid": RID_1, "assistant_text": "done", "turn_status": "settled"}))
        self.assertTrue(identity.is_turn_settled({
            "rid": RID_1, "assistant_text": "", "raw_media": [{"role": "assistant", "src": "blob:1"}],
            "turn_status": "settled",
        }))
        self.assertTrue(identity.is_turn_settled({
            "rid": RID_1, "assistant_text": "", "has_canvas": True, "turn_status": "settled",
        }))
        self.assertFalse(identity.is_turn_settled({"rid": RID_1, "assistant_text": "", "turn_status": "settled"}))

        # 3. Without data-turn-status: requires non-pending and consecutive identical fingerprints.
        no_status = {"rid": RID_1, "assistant_text": "legacy angular reply", "turn_status": "", "pending": False}
        fp2 = identity.turn_fingerprint(no_status, 0)
        self.assertFalse(identity.is_turn_settled(no_status, prev_fp=None, curr_fp=fp2))
        self.assertTrue(identity.is_turn_settled(no_status, prev_fp=fp2, curr_fp=fp2))
        self.assertFalse(identity.is_turn_settled({**no_status, "pending": True}, prev_fp=fp2, curr_fp=fp2))

    async def test_wait_for_turns_distinguishes_hydration_visibility_and_streaming(self) -> None:
        # Case 1: page_not_hydrated
        sess_blank = AsyncMock()
        sess_blank.eval.return_value = {"url": URL, "turns": [], "hydrated": False}
        meta_blank: dict = {}
        with patch.object(dom.asyncio, "sleep", AsyncMock()):
            with self.assertRaisesRegex(TimeoutError, "page_not_hydrated"):
                await dom.wait_for_turns(
                    sess_blank, CID, asyncio.get_running_loop().time() + 0.05,
                    target_ids=[RID_1], meta=meta_blank,
                )
        self.assertEqual(meta_blank["error"], "page_not_hydrated")

        # Case 2: unrelated settled turn never satisfies target_ids -> target_rid_not_visible
        sess_other = AsyncMock()
        sess_other.eval.return_value = {
            "url": URL, "hydrated": True, "at_top": True,
            "turns": [{"rid": RID_2, "user_text": "other", "assistant_text": "ok", "turn_status": "settled", "responseIndex": 0}],
        }
        with patch.object(dom.asyncio, "sleep", AsyncMock()):
            with self.assertRaisesRegex(TimeoutError, "target_rid_not_visible"):
                await dom.wait_for_turns(
                    sess_other, CID, asyncio.get_running_loop().time() + 0.05,
                    target_ids=[RID_1],
                )

        # Case 3: target RID is visible but streaming -> target_rid_streaming
        sess_stream = AsyncMock()
        sess_stream.eval.return_value = {
            "url": URL, "hydrated": True, "at_top": True,
            "turns": [{"rid": RID_1, "user_text": "q", "assistant_text": "partial", "turn_status": "streaming", "responseIndex": 0}],
        }
        with patch.object(dom.asyncio, "sleep", AsyncMock()):
            with self.assertRaisesRegex(TimeoutError, "target_rid_streaming"):
                await dom.wait_for_turns(
                    sess_stream, CID, asyncio.get_running_loop().time() + 0.05,
                    target_ids=[RID_1],
                )

    async def test_wait_for_turns_accepts_settled_without_feedback_and_fingerprint_without_status(self) -> None:
        # Settled React turn without any feedback field confirms in 1 eval even when later turn is streaming.
        sess = AsyncMock()
        target = {"rid": RID_1, "user_text": "q1", "assistant_text": "a1", "turn_status": "settled", "responseIndex": 0}
        later = {"rid": RID_2, "user_text": "q2", "assistant_text": "part", "turn_status": "streaming", "responseIndex": 1}
        sess.eval.return_value = {"url": URL, "hydrated": True, "at_top": True, "turns": [target, later]}
        turns, _ = await dom.wait_for_turns(sess, CID, asyncio.get_running_loop().time() + 3.0, target_ids=[RID_1])
        self.assertEqual([t["rid"] for t in turns], [RID_1])
        sess.eval.assert_awaited_once()

        # Legacy Angular turn with empty turn_status confirms after 2 identical fingerprints.
        angular = {"rid": RID_1, "user_text": "q1", "assistant_text": "a1", "turn_status": "", "pending": False, "responseIndex": 0}
        sess_ang = AsyncMock()
        sess_ang.eval.side_effect = [
            {"url": URL, "hydrated": True, "at_top": True, "turns": [angular]},
            {"url": URL, "hydrated": True, "at_top": True, "turns": [angular]},
        ]
        with patch.object(dom.asyncio, "sleep", AsyncMock()):
            turns_ang, _ = await dom.wait_for_turns(
                sess_ang, CID, asyncio.get_running_loop().time() + 3.0, target_ids=[RID_1],
            )
        self.assertEqual([t["rid"] for t in turns_ang], [RID_1])
        self.assertEqual(sess_ang.eval.await_count, 2)


if __name__ == "__main__":
    unittest.main()
