"""Tests for keeping HUD turn cards active while Gemini Web is still generating."""
from __future__ import annotations

import time
import unittest

from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups


def _iso_offset(offset_sec: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + offset_sec))


class TestHudGeneratingState(unittest.TestCase):
    def test_matching_turn_stays_active_between_tool_calls(self) -> None:
        acts = [
            {
                "id": "a1",
                "action": "read_lines",
                "status": "succeeded",
                "createdAt": _iso_offset(-120),
                "chatId": "chat_1",
                "chatTitle": "Dev",
                "turnId": "turn_old",
                "turnPrompt": "old question",
            },
            {
                "id": "a2",
                "action": "read_lines",
                "status": "succeeded",
                "createdAt": _iso_offset(-5),
                "chatId": "chat_1",
                "chatTitle": "Dev",
                "turnId": "turn_cur",
                "turnPrompt": "current question",
            },
        ]
        # Between tool calls: active_calls is empty, but Gemini UI still shows Stop button.
        res = build_ops_groups(
            [],
            acts,
            active_chat={"chatId": "chat_1", "turnId": "turn_cur", "isGenerating": True},
        )
        by_turn = {g["turnId"]: g for g in res["items"]}
        self.assertTrue(by_turn["turn_cur"]["isActive"])
        self.assertEqual(by_turn["turn_cur"]["status"], "in_progress")
        self.assertFalse(by_turn["turn_old"]["isActive"])
        self.assertEqual(by_turn["turn_old"]["status"], "completed")
        self.assertEqual(res["activeCount"], 1)

    def test_new_turn_without_tools_does_not_reactivate_previous_turn(self) -> None:
        acts = [
            {
                "id": "a2",
                "action": "read_lines",
                "status": "succeeded",
                "createdAt": _iso_offset(-5),
                "chatId": "chat_1",
                "chatTitle": "Dev",
                "turnId": "turn_prev",
                "turnPrompt": "prev question",
            },
        ]
        res = build_ops_groups(
            [],
            acts,
            active_chat={"chatId": "chat_1", "turnId": "turn_brand_new", "isGenerating": True},
        )
        self.assertFalse(res["items"][0]["isActive"])
        self.assertEqual(res["items"][0]["status"], "completed")

    def test_turn_completes_once_generating_stops(self) -> None:
        acts = [
            {
                "id": "a2",
                "action": "read_lines",
                "status": "succeeded",
                "createdAt": _iso_offset(-5),
                "chatId": "chat_1",
                "chatTitle": "Dev",
                "turnId": "turn_cur",
                "turnPrompt": "current question",
            },
        ]
        res = build_ops_groups(
            [],
            acts,
            active_chat={"chatId": "chat_1", "turnId": "turn_cur", "isGenerating": False},
        )
        self.assertFalse(res["items"][0]["isActive"])
        self.assertEqual(res["items"][0]["status"], "completed")


if __name__ == "__main__":
    unittest.main()
