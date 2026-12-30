"""Resilience tests for HUD refresh pipeline: hud_rev triggers, chat_revision error sentinel, and per-window broadcast."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gemini_bridge import desktop_ui, native_host
from gemini_bridge.control_store import Store, clear_store_cache
from gemini_bridge.gembridge_ext import hub_hud_ops, multi_engine


class TestHudRefreshResilience(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db_path = self.root / "control.sqlite3"

    def tearDown(self) -> None:
        clear_store_cache()
        self._tmp.cleanup()

    def test_fresh_db_v3_and_turn_binding_triggers_advance_hud_rev(self) -> None:
        store = Store(self.db_path, persistent_pool=False)
        instance = "inst-resilience"
        with store.tx() as db:
            db.execute("INSERT INTO catalogs VALUES (?, ?)", (instance, '{"projects": {}}'))

        with store.read_snapshot() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 4)
            rev0 = hub_hud_ops.read_hud_rev(db)
        self.assertIsNotNone(rev0)

        with (
            patch.object(native_host, "health", return_value=(instance, {"origin": instance})),
            patch.object(multi_engine, "get_multi_engine_manager") as manager,
            patch.object(hub_hud_ops, "_active_chat_for_hud", return_value=None),
        ):
            manager.return_value.list_jobs.return_value = []
            initial = hub_hud_ops.hud_batch(self.root, {"lang": "zh-CN"})
            ver0 = initial["stateVersion"]
            self.assertEqual(
                hub_hud_ops.hud_batch(self.root, {"lang": "zh-CN", "ifNoneMatch": ver0}),
                {"unchanged": True, "stateVersion": ver0},
            )

            # Mutating turn_cards must bump hud_rev and invalidate hud.batch ETag.
            with store.tx() as db:
                db.execute(
                    "INSERT INTO turn_cards(chat_id, rid, first_visible_seq, card_id, org_key, created_ts) "
                    "VALUES ('c1', 'r1', 1, 'ops_1', '', 100.0)"
                )
            with store.read_snapshot() as db:
                rev1 = hub_hud_ops.read_hud_rev(db)
            self.assertGreater(rev1, rev0)

            after_insert = hub_hud_ops.hud_batch(self.root, {"lang": "zh-CN", "ifNoneMatch": ver0})
            self.assertFalse(after_insert.get("unchanged"))
            self.assertNotEqual(after_insert["stateVersion"], ver0)

            # UPDATE & DELETE on turn_cards and INSERT/DELETE on pending_tool_bindings also bump hud_rev.
            with store.tx() as db:
                db.execute("UPDATE turn_cards SET card_id='ops_2' WHERE chat_id='c1' AND rid='r1'")
            with store.read_snapshot() as db:
                rev2 = hub_hud_ops.read_hud_rev(db)
            self.assertGreater(rev2, rev1)

            with store.tx() as db:
                db.execute("DELETE FROM turn_cards WHERE chat_id='c1' AND rid='r1'")
            with store.read_snapshot() as db:
                rev3 = hub_hud_ops.read_hud_rev(db)
            self.assertGreater(rev3, rev2)

            with store.tx() as db:
                db.execute(
                    "INSERT INTO pending_tool_bindings(call_id, chat_id, tab_instance_id, dom_turn_seq, submission_seq, created_ts, boot_id) "
                    "VALUES ('call-1', 'c1', 'tab-1', 1, 1, 100.0, 'boot-1')"
                )
            with store.read_snapshot() as db:
                rev4 = hub_hud_ops.read_hud_rev(db)
            self.assertGreater(rev4, rev3)

            with store.tx() as db:
                db.execute("DELETE FROM pending_tool_bindings WHERE call_id='call-1'")
            with store.read_snapshot() as db:
                rev5 = hub_hud_ops.read_hud_rev(db)
            self.assertGreater(rev5, rev4)

    def test_legacy_v2_db_upgrades_to_v3_and_creates_turn_binding_triggers(self) -> None:
        conn = sqlite3.connect(self.db_path)
        conn.executescript(
            """
            CREATE TABLE state_meta(k TEXT PRIMARY KEY, v INTEGER NOT NULL DEFAULT 0);
            INSERT INTO state_meta(k, v) VALUES ('hud_rev', 10);
            CREATE TABLE turn_cards(
                chat_id TEXT NOT NULL, rid TEXT NOT NULL, first_visible_seq INTEGER NOT NULL,
                card_id TEXT NOT NULL, org_key TEXT NOT NULL DEFAULT '', created_ts REAL NOT NULL,
                PRIMARY KEY(chat_id, rid)
            );
            CREATE TABLE pending_tool_bindings(
                call_id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, tab_instance_id TEXT NOT NULL DEFAULT '',
                dom_turn_seq INTEGER, submission_seq INTEGER NOT NULL DEFAULT 0,
                created_ts REAL NOT NULL, boot_id TEXT NOT NULL DEFAULT ''
            );
            PRAGMA user_version = 2;
            """
        )
        conn.close()

        store = Store(self.db_path, persistent_pool=False)
        with store.read_snapshot() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 4)
            triggers = {
                row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()
            }
            for tbl in ("turn_cards", "pending_tool_bindings"):
                for ev in ("insert", "update", "delete"):
                    self.assertIn(f"trg_hud_rev_{tbl}_{ev}", triggers)
            rev0 = hub_hud_ops.read_hud_rev(db)

        with store.tx() as db:
            db.execute(
                "INSERT INTO turn_cards(chat_id, rid, first_visible_seq, card_id, org_key, created_ts) "
                "VALUES ('c_up', 'r_up', 1, 'ops_1', '', 100.0)"
            )
        with store.read_snapshot() as db:
            self.assertGreater(hub_hud_ops.read_hud_rev(db), rev0)

    def test_chat_revision_error_uses_unique_sentinel_and_never_false_unchanged(self) -> None:
        store = Store(self.db_path, persistent_pool=False)
        instance = "inst-chat-err"
        with store.tx() as db:
            db.execute("INSERT INTO catalogs VALUES (?, ?)", (instance, '{"projects": {}}'))

        with (
            patch.object(native_host, "health", return_value=(instance, {"origin": instance})),
            patch.object(multi_engine, "get_multi_engine_manager") as manager,
            patch.object(hub_hud_ops, "_active_chat_for_hud", return_value=None),
            patch.object(hub_hud_ops, "get_chat_revision", side_effect=sqlite3.OperationalError("database is locked")),
        ):
            manager.return_value.list_jobs.return_value = []
            ver1 = hub_hud_ops._hud_state_version(
                self.root, {"lang": "zh-CN"}, instance=instance, store=store, active_chat=None,
            )
            ver2 = hub_hud_ops._hud_state_version(
                self.root, {"lang": "zh-CN"}, instance=instance, store=store, active_chat=None,
            )
            self.assertNotEqual(ver1, ver2)

            res = hub_hud_ops.hud_batch(self.root, {"lang": "zh-CN", "ifNoneMatch": ver1})
            self.assertFalse(res.get("unchanged"))
            self.assertNotEqual(res["stateVersion"], ver1)

    def test_approval_watcher_transient_chat_revision_error_does_not_overwrite_last_sig(self) -> None:
        Store(self.db_path, persistent_pool=False)
        events: list[dict] = []
        watcher = desktop_ui.ApprovalWatcher(
            self.root,
            on_new_pending=lambda _ids: None,
            on_all_cleared=lambda: None,
            on_state_change=events.append,
        )
        try:
            with patch("gemini_bridge.gembridge_ext.chat_transcripts.get_chat_revision", return_value=5):
                watcher.poll_once()
            self.assertEqual(getattr(watcher, "_last_chat_sig", None), 5)
            self.assertEqual(events, [])

            with patch(
                "gemini_bridge.gembridge_ext.chat_transcripts.get_chat_revision",
                side_effect=RuntimeError("transient lock"),
            ):
                watcher.poll_once()
            self.assertEqual(getattr(watcher, "_last_chat_sig", None), 5)
            self.assertEqual(events, [])

            with patch("gemini_bridge.gembridge_ext.chat_transcripts.get_chat_revision", return_value=6):
                watcher.poll_once()
            self.assertEqual(getattr(watcher, "_last_chat_sig", None), 6)
            self.assertEqual(len(events), 1)
        finally:
            watcher.stop()

    def test_coalescer_slow_window_does_not_block_hud_window_and_supports_unhashable_targets(self) -> None:
        slow_entered = threading.Event()
        release_slow = threading.Event()
        slow_calls: list[str] = []
        hud_calls: list[str] = []
        hud_first_done = threading.Event()
        slow_second_done = threading.Event()

        def _slow_eval(js: str) -> None:
            slow_calls.append(js)
            if len(slow_calls) == 1:
                slow_entered.set()
                release_slow.wait(timeout=3.0)
            else:
                slow_second_done.set()

        def _hud_eval(js: str) -> None:
            hud_calls.append(js)
            hud_first_done.set()

        # SimpleNamespace is unhashable in Python; coalescer must key slots by id(win).
        slow_win = SimpleNamespace(evaluate_js=_slow_eval)
        hud_win = SimpleNamespace(evaluate_js=_hud_eval)
        coalescer = desktop_ui.StateBroadcastCoalescer(lambda: [slow_win, hud_win])
        try:
            coalescer.submit({"reason": "state"})
            self.assertTrue(slow_entered.wait(timeout=2.0))
            # HUD must complete immediately even while slow_win is blocked inside evaluate_js.
            self.assertTrue(hud_first_done.wait(timeout=1.0))
            self.assertEqual(len(hud_calls), 1)

            # While slow_win is blocked, coalesce multiple pending updates into one trailing delivery.
            coalescer.submit({"reason": "quota", "engine": "codex"})
            coalescer.submit({"reason": "state"})
            release_slow.set()
            self.assertTrue(slow_second_done.wait(timeout=2.0))

            prefix = "(window.__gbOnStateChanged ? window.__gbOnStateChanged("
            suffix = ") : (window.__gbRefreshArchive && window.__gbRefreshArchive()))"
            second_payload = json.loads(slow_calls[1].removeprefix(prefix).removesuffix(suffix))
            self.assertEqual(second_payload["reason"], "quota")
            self.assertEqual(second_payload["engine"], "codex")
        finally:
            release_slow.set()
            coalescer.stop()


if __name__ == "__main__":
    unittest.main()
