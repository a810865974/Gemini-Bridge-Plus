"""Tests for frozen orgKey stability across turnId -> 16-hex native RID upgrades."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from gemini_bridge.gembridge_ext import hud_card_marks, hud_org, turn_identity_upgrade


class TestTurnOrgKeyStability(unittest.TestCase):
    def test_card_org_key_precedence_and_freeze_does_not_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            res1 = hud_org.freeze_card_org_keys(
                state,
                {
                    " ops_10 ": " legacy_hash@1 ",
                    "1111222233334444": "legacy_hash@1",
                    "": "ignored",
                    "ops_empty": "   ",
                },
            )
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["added"], 2)
            self.assertEqual(res1["total"], 2)

            # Second freeze must NOT overwrite existing frozen mappings
            res2 = hud_org.freeze_card_org_keys(
                state,
                {
                    "ops_10": "new_value_must_not_overwrite",
                    "ops_11": "legacy_hash@2",
                },
            )
            self.assertEqual(res2["added"], 1)
            self.assertEqual(res2["total"], 3)

            org = hud_org.load_hud_org(state)
            self.assertEqual(
                org["cardOrgKeyMap"],
                {
                    "ops_10": "legacy_hash@1",
                    "1111222233334444": "legacy_hash@1",
                    "ops_11": "legacy_hash@2",
                },
            )

            # Precedence: explicit orgKey > cardOrgKeyMap[id] > cardOrgKeyMap[turnId] > turnId > id
            self.assertEqual(
                hud_org.card_org_key({"id": "ops_10", "turnId": "1111222233334444", "orgKey": "explicit"}, org),
                "explicit",
            )
            self.assertEqual(
                hud_org.card_org_key({"id": "ops_10", "turnId": "9999888877776666"}, org),
                "legacy_hash@1",
            )
            self.assertEqual(
                hud_org.card_org_key({"id": "turn:1111222233334444", "turnId": "1111222233334444"}, org),
                "legacy_hash@1",
            )
            self.assertEqual(
                hud_org.card_org_key({"id": "ops_99", "turnId": "abcdef0123456789"}, org),
                "abcdef0123456789",
            )
            self.assertEqual(hud_org.card_org_key({"id": "ops_99"}, org), "ops_99")

    def test_frozen_org_key_preserves_star_note_rename_archive_and_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            legacy_starred = "a1b2c3d4e5f6@1"
            legacy_archived = "b2c3d4e5f607@2"
            legacy_deleted = "c3d4e5f60718@3"

            hud_card_marks.set_card_note(state, card_key=legacy_starred, note="关键回归备忘")
            hud_org.rename_hud_item(state, scope="card", key=legacy_starred, title="我的自定义标题")
            hud_org.set_hud_archived(state, scope="card", key=legacy_archived, archived=True)
            hud_org.mark_hud_deleted(state, scope="card", key=legacy_deleted)

            hud_org.freeze_card_org_keys(
                state,
                {
                    "ops_500": legacy_starred,
                    "1111222233334444": legacy_starred,
                    "ops_501": legacy_archived,
                    "5555666677778888": legacy_archived,
                    "ops_502": legacy_deleted,
                    "9999aaaabbbbcccc": legacy_deleted,
                },
            )
            org = hud_org.load_hud_org(state)

            # Cards now carry upgraded 16-hex native RIDs as turnId
            upgraded_cards = [
                {
                    "id": "ops_500",
                    "turnId": "1111222233334444",
                    "chatId": "chat_main",
                    "title": "自动提取标题",
                    "ts": 1000.0,
                },
                {
                    "id": "ops_501",
                    "turnId": "5555666677778888",
                    "chatId": "chat_main",
                    "title": "已归档卡片",
                    "ts": 1001.0,
                },
                {
                    "id": "ops_502",
                    "turnId": "9999aaaabbbbcccc",
                    "chatId": "chat_main",
                    "title": "已删除卡片",
                    "ts": 1002.0,
                },
                {
                    "id": "turn:1111222233334444",
                    "turnId": "1111222233334444",
                    "chatId": "chat_main",
                    "title": "纯 RID 查找路径",
                    "ts": 1003.0,
                },
            ]

            active, archived_count = hud_org.apply_hud_org(upgraded_cards, org, archived_only=False)
            archived, archived_count_2 = hud_org.apply_hud_org(upgraded_cards, org, archived_only=True)
            hud_card_marks.annotate_cards(state, active)

            self.assertEqual(archived_count, 1)
            self.assertEqual(archived_count_2, 1)
            self.assertEqual([c["id"] for c in active], ["ops_500", "turn:1111222233334444"])
            self.assertEqual([c["id"] for c in archived], ["ops_501"])

            # ops_500 keeps frozen orgKey, rename, star, and note
            card_500 = active[0]
            self.assertEqual(card_500["orgKey"], legacy_starred)
            self.assertEqual(card_500["title"], "我的自定义标题")
            self.assertTrue(card_500["starred"])
            self.assertEqual(card_500["note"], "关键回归备忘")

            # RID-only match also resolves frozen orgKey, rename, star, and note
            card_rid = active[1]
            self.assertEqual(card_rid["orgKey"], legacy_starred)
            self.assertEqual(card_rid["title"], "我的自定义标题")
            self.assertTrue(card_rid["starred"])
            self.assertEqual(card_rid["note"], "关键回归备忘")

            # ops_501 stays archived with frozen orgKey; ops_502 stays deleted
            self.assertEqual(archived[0]["orgKey"], legacy_archived)
            self.assertTrue(archived[0]["archived"])
            all_ids = {c["id"] for c in active + archived}
            self.assertNotIn("ops_502", all_ids)

    def test_end_to_end_upgrade_freezes_legacy_org_keys_for_hud_marks_and_org(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with closing(sqlite3.connect(state / "control.sqlite3")) as conn:
                conn.execute(
                    "CREATE TABLE activity(seq INTEGER PRIMARY KEY, action TEXT, chat_id TEXT, turn_id TEXT, turn_prompt TEXT)"
                )
                conn.execute(
                    "INSERT INTO activity VALUES (88, 'read_file', 'chat_z', 'legacy88hash@1', 'test prompt')"
                )
                conn.commit()
            with closing(sqlite3.connect(state / "chat_transcripts.sqlite3")) as conn:
                conn.execute(
                    """
                    CREATE TABLE chat_turns(
                        id INTEGER PRIMARY KEY,
                        chat_id TEXT NOT NULL,
                        task_group_id TEXT NOT NULL DEFAULT '',
                        turn_id TEXT NOT NULL DEFAULT '',
                        rid TEXT NOT NULL DEFAULT '',
                        turn_hash TEXT NOT NULL,
                        user_text TEXT NOT NULL,
                        assistant_text TEXT NOT NULL,
                        created_ts REAL NOT NULL
                    )
                    """
                )
                conn.execute(
                    "INSERT INTO chat_turns VALUES (1, 'chat_z', 'ops_88', '1234567890abcdef', '', 'h1', 'q', 'a', 1.0)"
                )
                conn.commit()

            hud_card_marks.set_card_note(state, card_key="legacy88hash@1", note="升级后必须保留的备注")
            hud_org.rename_hud_item(state, scope="card", key="legacy88hash@1", title="升级后保留的名称")

            res = turn_identity_upgrade.run_turn_identity_upgrade(state)
            self.assertTrue(res["ok"])
            self.assertEqual(res["summary"]["frozenOrgKeys"], 2)

            org = hud_org.load_hud_org(state)
            visible, _ = hud_org.apply_hud_org(
                [{"id": "ops_88", "turnId": "1234567890abcdef", "chatId": "chat_z", "title": "raw"}],
                org,
            )
            hud_card_marks.annotate_cards(state, visible)
            self.assertEqual(visible[0]["orgKey"], "legacy88hash@1")
            self.assertEqual(visible[0]["title"], "升级后保留的名称")
            self.assertTrue(visible[0]["starred"])
            self.assertEqual(visible[0]["note"], "升级后必须保留的备注")

    def test_org_key_provenance_priority_and_same_tier_conflict_reporting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with closing(sqlite3.connect(state / "control.sqlite3")) as conn:
                conn.execute(
                    "CREATE TABLE activity(seq INTEGER PRIMARY KEY, action TEXT, chat_id TEXT, turn_id TEXT, turn_prompt TEXT)"
                )
                # Card ops_100's own activity turn_id is lexicographically LARGER than folded pure-chat turn_id.
                conn.execute("INSERT INTO activity VALUES (100, 'read_file', 'chat_p', 'zzz_tool_turn@1', 'tool prompt')")
                conn.commit()
            with closing(sqlite3.connect(state / "chat_transcripts.sqlite3")) as conn:
                conn.executescript(
                    """
                    CREATE TABLE chat_turns(
                        id INTEGER PRIMARY KEY, chat_id TEXT NOT NULL, task_group_id TEXT NOT NULL DEFAULT '',
                        turn_id TEXT NOT NULL DEFAULT '', rid TEXT NOT NULL DEFAULT '',
                        turn_hash TEXT NOT NULL, user_text TEXT NOT NULL, assistant_text TEXT NOT NULL, created_ts REAL NOT NULL
                    );
                    CREATE TABLE card_sync(
                        chat_id TEXT NOT NULL, card_id TEXT NOT NULL, target_turn_id TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'done', reason TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY(chat_id, card_id)
                    );
                    """
                )
                # Folded pure-chat row under ops_100 with lexicographically smaller legacy turn_id
                conn.execute("INSERT INTO chat_turns VALUES (1, 'chat_p', 'ops_100', 'aaa_folded_pure@1', '', 'h1', 'p1', 'a1', 1.0)")
                conn.execute("INSERT INTO chat_turns VALUES (2, 'chat_p', 'ops_100', '1111222233334444', '1111222233334444', 'h2', 'p2', 'a2', 2.0)")
                # Conflicting same-tier card_sync targets for ops_200 across two chats (no activity/cardOrgKeyMap/card_id ref)
                conn.execute("INSERT INTO card_sync VALUES ('chat_1', 'ops_200', 'sync_key_a@1', 'done', '')")
                conn.execute("INSERT INTO card_sync VALUES ('chat_2', 'ops_200', 'sync_key_b@1', 'done', '')")
                conn.commit()

            for k in ("aaa_folded_pure@1", "zzz_tool_turn@1", "sync_key_a@1", "sync_key_b@1"):
                hud_card_marks.set_card_starred(state, card_key=k, starred=True)

            res = turn_identity_upgrade.run_turn_identity_upgrade(state)
            org = hud_org.load_hud_org(state)
            # Provenance priority: activity turn_id beats folded pure-chat turn_id despite 'zzz' > 'aaa'.
            self.assertEqual(org["cardOrgKeyMap"].get("ops_100"), "zzz_tool_turn@1")
            self.assertEqual(org["cardOrgKeyMap"].get("1111222233334444"), "zzz_tool_turn@1")
            # Same-tier conflict skips auto-freezing ops_200 and records conflict in diagnostics.
            self.assertNotIn("ops_200", org["cardOrgKeyMap"])
            conflicts = res["diagnostics"]["org_key_conflicts"]
            self.assertEqual(len(conflicts), 1)
            self.assertEqual(conflicts[0]["card_id"], "ops_200")
            self.assertEqual(conflicts[0]["tier"], "card_sync")
            self.assertEqual(conflicts[0]["candidates"], ["sync_key_a@1", "sync_key_b@1"])


if __name__ == "__main__":
    unittest.main()
