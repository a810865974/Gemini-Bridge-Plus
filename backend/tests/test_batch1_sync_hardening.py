"""Unit tests for Batch 1 sync hardening: file_cards slimming, scope_instructions, Store.tx retry."""

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gemini_bridge import control_store
from gemini_bridge.control_store import Store
from gemini_bridge.file_cards import FILE_CARD_INSTRUCTIONS, FileCards
from gemini_bridge.gembridge_ext import scope_instructions
from gemini_bridge.gembridge_ext.scope_instructions import (
    MAX_INSTRUCTION_BYTES,
    attach_checkout_instructions,
    clear_instruction_cache,
)


class TestFileCardsSlimming(unittest.TestCase):
    def test_publish_omits_top_level_file_cards_and_instruction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "sample.py"
            target.write_text("print('ok')\n", encoding="utf-8")
            store = Store(root / "control.sqlite3")
            fc = FileCards(store, "https://example.invalid")
            result = {"path": str(target)}
            chat_path = "/app/batch1-slim-test"

            fc.publish("read_file", result, {"path": chat_path})

            self.assertNotIn("file_cards", result)
            self.assertIn("file_card_reply", result)
            self.assertEqual(set(result["file_card_reply"].keys()), {"block"})
            self.assertNotIn("instruction", result["file_card_reply"])

            opening, version, payload, closing = result["file_card_reply"]["block"].splitlines()
            self.assertEqual((opening, version, closing), ("```text", "GB_FILES_V1", "```"))
            entries = json.loads(payload)["files"]
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["label"], "sample.py")
            self.assertEqual(fc.path_for(entries[0]["fileRef"], chat_path), str(target))

    def test_instructions_reference_block_without_top_level_file_cards(self):
        self.assertIn("file_card_reply.block", FILE_CARD_INSTRUCTIONS)
        self.assertNotIn("file_cards", FILE_CARD_INSTRUCTIONS)


class TestScopeInstructions(unittest.TestCase):
    def setUp(self):
        clear_instruction_cache()

    def tearDown(self):
        clear_instruction_cache()

    def test_first_delivery_dedup_change_and_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root_a = Path(tmp) / "proj_a"
            root_b = Path(tmp) / "proj_b"
            root_a.mkdir()
            root_b.mkdir()
            (root_a / "GEMINI.md").write_text("Rule A v1\n", encoding="utf-8")
            (root_b / "GEMINI.md").write_text("Rule B v1\n", encoding="utf-8")

            # 1. First delivery for (cid-1, root_a)
            res1 = {}
            attach_checkout_instructions(res1, root_a, "cid-1")
            expected_sha_v1 = hashlib.sha256(b"Rule A v1").hexdigest()
            self.assertEqual(res1["project_instructions"], "Rule A v1")
            self.assertEqual(res1["project_instructions_sha256"], expected_sha_v1)
            self.assertNotIn("project_instructions_unchanged", res1)

            # 2. Second delivery for same (cid-1, root_a): deduped
            res2 = {}
            attach_checkout_instructions(res2, root_a, "cid-1")
            self.assertNotIn("project_instructions", res2)
            self.assertEqual(res2["project_instructions_sha256"], expected_sha_v1)
            self.assertIs(res2["project_instructions_unchanged"], True)

            # 3. Different cid on same checkout gets full text
            res_other_cid = {}
            attach_checkout_instructions(res_other_cid, root_a, "cid-2")
            self.assertEqual(res_other_cid["project_instructions"], "Rule A v1")
            self.assertEqual(res_other_cid["project_instructions_sha256"], expected_sha_v1)
            self.assertNotIn("project_instructions_unchanged", res_other_cid)

            # 4. Same cid on different checkout gets full text
            res_other_checkout = {}
            attach_checkout_instructions(res_other_checkout, root_b, "cid-1")
            self.assertEqual(res_other_checkout["project_instructions"], "Rule B v1")
            self.assertNotIn("project_instructions_unchanged", res_other_checkout)

            # 5. Modifying GEMINI.md re-delivers updated text for (cid-1, root_a)
            (root_a / "GEMINI.md").write_text("Rule A v2\n", encoding="utf-8")
            res3 = {}
            attach_checkout_instructions(res3, root_a, "cid-1")
            expected_sha_v2 = hashlib.sha256(b"Rule A v2").hexdigest()
            self.assertEqual(res3["project_instructions"], "Rule A v2")
            self.assertEqual(res3["project_instructions_sha256"], expected_sha_v2)
            self.assertNotIn("project_instructions_unchanged", res3)

            # 6. Empty cid always returns full text without dedup omission
            for _ in range(2):
                res_anon = {}
                attach_checkout_instructions(res_anon, root_a, None)
                self.assertEqual(res_anon["project_instructions"], "Rule A v2")
                self.assertEqual(res_anon["project_instructions_sha256"], expected_sha_v2)
                self.assertNotIn("project_instructions_unchanged", res_anon)

    def test_over_4kb_delivered_and_over_16kb_utf8_safe_truncation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # > 4096 bytes (6000 bytes) must NOT be silently dropped
            mid_text = "A" * 6000
            (root / "GEMINI.md").write_text(mid_text, encoding="utf-8")
            res_mid = {}
            attach_checkout_instructions(res_mid, root, "cid-size")
            self.assertEqual(res_mid["project_instructions"], mid_text)
            self.assertEqual(
                res_mid["project_instructions_sha256"],
                hashlib.sha256(mid_text.encode("utf-8")).hexdigest(),
            )

            # > 16384 bytes with multi-byte UTF-8 CJK characters
            large_text = "规" * 7000  # 21000 UTF-8 bytes
            (root / "GEMINI.md").write_text(large_text, encoding="utf-8")
            res_large = {}
            attach_checkout_instructions(res_large, root, "cid-size")
            delivered = res_large["project_instructions"]
            self.assertIn("truncated", delivered)
            self.assertLessEqual(len(delivered.encode("utf-8")), MAX_INSTRUCTION_BYTES)
            self.assertNotIn("\ufffd", delivered)
            self.assertEqual(
                res_large["project_instructions_sha256"],
                hashlib.sha256(delivered.encode("utf-8")).hexdigest(),
            )

            # Non-UTF-8 bytes expanding to 3-byte U+FFFD must still stay <= MAX_INSTRUCTION_BYTES
            (root / "GEMINI.md").write_bytes(b"\xff" * 12000)
            res_non_utf8 = {}
            attach_checkout_instructions(res_non_utf8, root, cid=None)
            self.assertIn("project_instructions", res_non_utf8)
            self.assertLessEqual(
                len(res_non_utf8["project_instructions"].encode("utf-8")),
                MAX_INSTRUCTION_BYTES,
            )

    def test_identity_mismatch_toctou_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gemini_md = root / "GEMINI.md"
            gemini_md.write_text("original", encoding="utf-8")
            fake_fstat = SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_dev=0, st_ino=0)
            with patch("gemini_bridge.gembridge_ext.scope_instructions.os.fstat", return_value=fake_fstat):
                res = {}
                attach_checkout_instructions(res, root, cid="cid-toctou")
            self.assertNotIn("project_instructions", res)

    def test_symlink_and_reparse_point_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            outside = Path(tmp) / "outside.md"
            outside.write_text("Secret instructions\n", encoding="utf-8")
            gemini_md = root / "GEMINI.md"

            # Real symlink test when host OS/privileges permit creating symlinks
            try:
                gemini_md.symlink_to(outside)
            except OSError:
                gemini_md.write_text("Regular instructions\n", encoding="utf-8")
            else:
                res_real = {}
                attach_checkout_instructions(res_real, root, "cid-sym")
                self.assertNotIn("project_instructions", res_real)
                self.assertNotIn("project_instructions_sha256", res_real)
                gemini_md.unlink()
                gemini_md.write_text("Regular instructions\n", encoding="utf-8")

            # Deterministic symlink check via is_symlink()
            with patch.object(Path, "is_symlink", return_value=True):
                res_sym = {}
                attach_checkout_instructions(res_sym, root, "cid-sym-mock")
                self.assertNotIn("project_instructions", res_sym)

            # Deterministic Windows reparse point check via lstat st_file_attributes & 0x400
            fake_lstat = SimpleNamespace(
                st_mode=stat.S_IFREG | 0o644,
                st_file_attributes=0x400,
            )
            with patch.object(Path, "is_symlink", return_value=False), patch.object(
                Path, "lstat", return_value=fake_lstat
            ):
                res_reparse = {}
                attach_checkout_instructions(res_reparse, root, "cid-reparse")
                self.assertNotIn("project_instructions", res_reparse)

    def test_lru_eviction_and_clear_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "GEMINI.md").write_text("LRU rule\n", encoding="utf-8")
            with patch.object(scope_instructions, "_MAX_CACHE_ENTRIES", 2):
                attach_checkout_instructions({}, root, "cid-a")
                attach_checkout_instructions({}, root, "cid-b")
                attach_checkout_instructions({}, root, "cid-c")  # evicts cid-a
                res_a = {}
                attach_checkout_instructions(res_a, root, "cid-a")
                self.assertEqual(res_a["project_instructions"], "LRU rule")
                self.assertNotIn("project_instructions_unchanged", res_a)


class _FakeConn:
    def __init__(self, fail_begins: int = 0, fail_error: str = "database is locked"):
        self.fail_begins = fail_begins
        self.fail_error = fail_error
        self.begin_calls = 0
        self.entered = 0
        self.exited_with_exc = []

    def execute(self, sql, *args, **kwargs):
        if sql == "BEGIN IMMEDIATE":
            self.begin_calls += 1
            if self.begin_calls <= self.fail_begins:
                raise sqlite3.OperationalError(self.fail_error)
        return None

    def __enter__(self):
        self.entered += 1
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.exited_with_exc.append(exc_type)
        return False


class TestStoreTxRetry(unittest.TestCase):
    def test_begin_immediate_retries_transient_lock_then_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "control.sqlite3")
            fake_db = _FakeConn(fail_begins=2)
            sleeps = []

            @contextmanager
            def fake_borrow(*, readonly=False):
                self.assertFalse(readonly)
                yield fake_db

            with patch.object(store, "_borrow_conn", side_effect=fake_borrow), patch.object(
                control_store.time, "sleep", side_effect=sleeps.append
            ):
                body_runs = 0
                with store.tx() as db:
                    self.assertIs(db, fake_db)
                    body_runs += 1

            self.assertEqual(fake_db.begin_calls, 3)
            self.assertEqual(body_runs, 1)
            self.assertEqual(sleeps, [0.02, 0.04])
            self.assertEqual(fake_db.exited_with_exc, [None])

    def test_body_database_locked_is_never_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "control.sqlite3")
            fake_db = _FakeConn(fail_begins=0)
            sleeps = []

            @contextmanager
            def fake_borrow(*, readonly=False):
                yield fake_db

            body_runs = 0
            with patch.object(store, "_borrow_conn", side_effect=fake_borrow), patch.object(
                control_store.time, "sleep", side_effect=sleeps.append
            ):
                with self.assertRaises(sqlite3.OperationalError):
                    with store.tx():
                        body_runs += 1
                        raise sqlite3.OperationalError("database is locked")

            self.assertEqual(fake_db.begin_calls, 1)
            self.assertEqual(body_runs, 1)
            self.assertEqual(sleeps, [])
            self.assertEqual(fake_db.exited_with_exc, [sqlite3.OperationalError])

    def test_non_busy_operational_error_does_not_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "control.sqlite3")
            fake_db = _FakeConn(fail_begins=5, fail_error="disk I/O error")
            sleeps = []

            @contextmanager
            def fake_borrow(*, readonly=False):
                yield fake_db

            with patch.object(store, "_borrow_conn", side_effect=fake_borrow), patch.object(
                control_store.time, "sleep", side_effect=sleeps.append
            ):
                with self.assertRaises(sqlite3.OperationalError):
                    with store.tx():
                        pass

            self.assertEqual(fake_db.begin_calls, 1)
            self.assertEqual(sleeps, [])


if __name__ == "__main__":
    unittest.main()
