"""Tests for card_id single-source-of-truth orgKey stability across turnId changes."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from gemini_bridge.gembridge_ext import hud_card_marks, hud_org


class TestTurnOrgKeyStability(unittest.TestCase):
    def test_card_org_key_uses_card_id_exclusively(self) -> None:
        self.assertEqual(
            hud_org.card_org_key({"id": "ops_10", "cardId": "card_10", "turnId": "1111222233334444", "orgKey": "legacy"}),
            "card_10",
        )
        self.assertEqual(
            hud_org.card_org_key({"id": "ops_99", "turnId": "abcdef0123456789"}),
            "ops_99",
        )
        self.assertEqual(hud_org.card_org_key({"id": "ops_99"}), "ops_99")
        self.assertFalse(hasattr(hud_org, "freeze_card_org_keys"))

    def test_card_id_key_preserves_star_note_rename_archive_and_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            hud_card_marks.set_card_note(state, card_key="card_500", note="关键回归备忘")
            hud_org.rename_hud_item(state, scope="card", key="card_500", title="我的自定义标题")
            hud_org.set_hud_archived(state, scope="card", key="card_501", archived=True)
            hud_org.mark_hud_deleted(state, scope="card", key="card_502")

            org = hud_org.load_hud_org(state)
            self.assertNotIn("cardOrgKeyMap", org)

            upgraded_cards = [
                {
                    "id": "card_500",
                    "cardId": "card_500",
                    "turnId": "1111222233334444",
                    "chatId": "chat_main",
                    "title": "自动提取标题",
                    "ts": 1000.0,
                },
                {
                    "id": "card_501",
                    "cardId": "card_501",
                    "turnId": "1111222233334444",
                    "chatId": "chat_main",
                    "title": "已归档卡片",
                    "ts": 1001.0,
                },
                {
                    "id": "card_502",
                    "cardId": "card_502",
                    "turnId": "1111222233334444",
                    "chatId": "chat_main",
                    "title": "已删除卡片",
                    "ts": 1002.0,
                },
            ]

            active, archived_count = hud_org.apply_hud_org(upgraded_cards, org, archived_only=False)
            archived, archived_count_2 = hud_org.apply_hud_org(upgraded_cards, org, archived_only=True)
            hud_card_marks.annotate_cards(state, active)

            self.assertEqual(archived_count, 1)
            self.assertEqual(archived_count_2, 1)
            self.assertEqual([c["id"] for c in active], ["card_500"])
            self.assertEqual([c["id"] for c in archived], ["card_501"])

            card_500 = active[0]
            self.assertEqual(card_500["orgKey"], "card_500")
            self.assertEqual(card_500["title"], "我的自定义标题")
            self.assertTrue(card_500["starred"])
            self.assertEqual(card_500["note"], "关键回归备忘")

            self.assertEqual(archived[0]["orgKey"], "card_501")
            self.assertTrue(archived[0]["archived"])
            all_ids = {c["id"] for c in active + archived}
            self.assertNotIn("card_502", all_ids)


if __name__ == "__main__":
    unittest.main()
