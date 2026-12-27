"""Tests for local HUD card star and note marks SQLite storage."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
import unittest.mock

from gemini_bridge.gembridge_ext import hub_hud_ops, hub_native_ops, hud_card_marks


class TestHudCardMarks(unittest.TestCase):
    def test_read_and_annotate_do_not_create_db_when_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            mark = hud_card_marks.get_card_mark(state, "turn_1")
            self.assertEqual(mark["starred"], False)
            self.assertEqual(mark["note"], "")

            cards = [{"id": "ops_1", "orgKey": "turn_1"}, {"id": "ops_2"}]
            hud_card_marks.annotate_cards(state, cards)
            self.assertEqual(cards[0]["starred"], False)
            self.assertEqual(cards[0]["note"], "")
            self.assertEqual(cards[1]["starred"], False)
            self.assertEqual(cards[1]["note"], "")
            self.assertFalse((state / hud_card_marks.DB_FILENAME).exists())

    def test_wal_schema_and_note_star_linkage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            res = hud_card_marks.set_card_note(state, card_key="turn_a", note="  第一行\r\n第二行  ")
            self.assertTrue(res["ok"])
            self.assertTrue(res["starred"])
            self.assertEqual(res["note"], "第一行\n第二行")

            db_path = state / hud_card_marks.DB_FILENAME
            self.assertTrue(db_path.is_file())
            with closing(sqlite3.connect(db_path)) as conn:
                mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
                self.assertEqual(str(mode).lower(), "wal")
                cols = [r[1] for r in conn.execute("PRAGMA table_info(card_marks)").fetchall()]
                self.assertEqual(cols, ["card_key", "starred", "note", "updated_ts"])

            # Clearing note must NOT unstar
            cleared = hud_card_marks.set_card_note(state, card_key="turn_a", note="   ")
            self.assertTrue(cleared["ok"])
            self.assertTrue(cleared["starred"])
            self.assertEqual(cleared["note"], "")

            persisted = hud_card_marks.get_card_mark(state, "turn_a")
            self.assertTrue(persisted["starred"])
            self.assertEqual(persisted["note"], "")

            # Clearing note on a never-starred card keeps starred=False
            empty_res = hud_card_marks.set_card_note(state, card_key="turn_never", note="")
            self.assertFalse(empty_res["starred"])
            self.assertEqual(empty_res["note"], "")

    def test_toggle_star_preserves_note(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            hud_card_marks.set_card_note(state, card_key="turn_b", note="关键排查结论")
            unstarred = hud_card_marks.set_card_starred(state, card_key="turn_b", starred=False)
            self.assertFalse(unstarred["starred"])
            self.assertEqual(unstarred["note"], "关键排查结论")

            restarred = hud_card_marks.set_card_starred(state, card_key="turn_b", starred=True)
            self.assertTrue(restarred["starred"])
            self.assertEqual(restarred["note"], "关键排查结论")

            # Standalone star without note leaves note empty
            only_star = hud_card_marks.set_card_starred(state, card_key="turn_c", starred=True)
            self.assertTrue(only_star["starred"])
            self.assertEqual(only_star["note"], "")

    def test_batch_annotate_and_native_ops(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            self.assertIn("hud.card.star", hub_native_ops.NATIVE_OPS)
            self.assertIn("hud.card.note", hub_native_ops.NATIVE_OPS)

            sig_before = hud_card_marks.marks_state_sig(state)
            ver_before = hub_hud_ops._hud_state_version(
                state, {"lang": "zh-CN"}, instance=None, store=None, active_chat=None
            )

            r_star = hub_native_ops.handle_native_op(
                "hud.card.star", {"key": "turn_1", "starred": True}, state
            )
            self.assertTrue(r_star["ok"])
            self.assertTrue(r_star["starred"])

            r_note = hub_native_ops.handle_native_op(
                "hud.card.note", {"key": "turn_2", "note": "待复查边界条件"}, state
            )
            self.assertTrue(r_note["ok"])
            self.assertTrue(r_note["starred"])
            self.assertEqual(r_note["note"], "待复查边界条件")

            sig_after = hud_card_marks.marks_state_sig(state)
            ver_after = hub_hud_ops._hud_state_version(
                state, {"lang": "zh-CN"}, instance=None, store=None, active_chat=None
            )
            self.assertNotEqual(sig_before, sig_after)
            self.assertNotEqual(ver_before, ver_after)

            cards = [
                {"id": "ops_1", "orgKey": "turn_1"},
                {"id": "ops_2", "orgKey": "turn_2"},
                {"id": "ops_3", "orgKey": "turn_3"},
            ]
            hud_card_marks.annotate_cards(state, cards)
            self.assertEqual((cards[0]["starred"], cards[0]["note"]), (True, ""))
            self.assertEqual((cards[1]["starred"], cards[1]["note"]), (True, "待复查边界条件"))
            self.assertEqual((cards[2]["starred"], cards[2]["note"]), (False, ""))

            # Canonical key alignment: id-only row does not shadow orgKey, and card without orgKey falls back to id
            hud_card_marks.set_card_note(state, card_key="ops_legacy", note="旧id记录")
            mixed = [
                {"id": "ops_legacy", "orgKey": "turn_new"},
                {"id": "ops_legacy"},
            ]
            hud_card_marks.annotate_cards(state, mixed)
            self.assertEqual((mixed[0]["starred"], mixed[0]["note"]), (False, ""))
            self.assertEqual((mixed[1]["starred"], mixed[1]["note"]), (True, "旧id记录"))

    def test_empty_card_key_raises_value_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with self.assertRaises(ValueError):
                hud_card_marks.set_card_starred(state, card_key="   ", starred=True)
            with self.assertRaises(ValueError):
                hud_card_marks.set_card_note(state, card_key="", note="hello")
            with self.assertRaises(ValueError):
                hub_native_ops.handle_native_op("hud.card.star", {"key": "", "starred": True}, state)
            with self.assertRaises(ValueError):
                hub_native_ops.handle_native_op("hud.card.star", {"key": "turn_1", "starred": "false"}, state)
            with self.assertRaises(ValueError):
                hub_native_ops.handle_native_op("hud.card.star", {"key": "turn_1", "starred": 1}, state)

    def test_max_note_len_empty_cleanup_and_read_error_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            db_path = state / hud_card_marks.DB_FILENAME
            # No-op unstar / empty note when DB does not exist must not create DB
            self.assertTrue(hud_card_marks.set_card_starred(state, card_key="t0", starred=False)["ok"])
            self.assertTrue(hud_card_marks.set_card_note(state, card_key="t0", note="   ")["ok"])
            self.assertFalse(db_path.exists())

            # MAX_NOTE_LEN truncation
            long_note = "x" * (hud_card_marks.MAX_NOTE_LEN + 250)
            saved = hud_card_marks.set_card_note(state, card_key="t1", note=long_note)
            self.assertEqual(len(saved["note"]), hud_card_marks.MAX_NOTE_LEN)

            # Clearing both note and star deletes the empty row
            hud_card_marks.set_card_note(state, card_key="t1", note="")
            hud_card_marks.set_card_starred(state, card_key="t1", starred=False)
            with closing(sqlite3.connect(db_path)) as conn:
                cnt = conn.execute("SELECT COUNT(*) FROM card_marks WHERE card_key = ?", ("t1",)).fetchone()[0]
                self.assertEqual(cnt, 0)

            # Transient SQLite read error logs warning and falls back to last-known-good cache
            hud_card_marks.set_card_note(state, card_key="t2", note="保底缓存")
            with unittest.mock.patch.object(
                hud_card_marks, "_connect_ro", side_effect=sqlite3.OperationalError("database is locked")
            ):
                with self.assertLogs(hud_card_marks._LOGGER, level="WARNING"):
                    fallback_map = hud_card_marks.get_marks_map(state, ["t2"])
                    fallback_one = hud_card_marks.get_card_mark(state, "t2")
            self.assertEqual(fallback_map["t2"], {"starred": True, "note": "保底缓存"})
            self.assertEqual((fallback_one["starred"], fallback_one["note"]), (True, "保底缓存"))

            # LRU cache eviction keeps per-path cache bounded and refreshes recency on read hits
            with unittest.mock.patch.object(hud_card_marks, "_MAX_CACHED_KEYS_PER_PATH", 2):
                hud_card_marks.set_card_starred(state, card_key="k1", starred=True)
                hud_card_marks.set_card_starred(state, card_key="k2", starred=True)
                self.assertTrue(hud_card_marks.get_card_mark(state, "k1")["starred"])
                hud_card_marks.set_card_starred(state, card_key="k3", starred=True)
                bucket = hud_card_marks._LAST_GOOD_MARKS_BY_PATH.get(str(db_path.resolve()), {})
                self.assertEqual(list(bucket.keys()), ["k1", "k3"])


if __name__ == "__main__":
    unittest.main()
