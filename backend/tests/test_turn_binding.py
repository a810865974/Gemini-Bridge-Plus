"""Unit tests for pending tool-call turn binding and immutable turn_cards mapping."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from gemini_bridge.control_store import Store
from gemini_bridge.gembridge_ext import gemini_chat_probe as probe
from gemini_bridge.gembridge_ext import gemini_client_state as client_state
from gemini_bridge.gembridge_ext import host_chat_grouping, turn_binding

RID_A = "0000111122223333"
RID_B = "4444555566667777"
RID_OTHER = "88889999aaaabbbb"


class TestTurnBinding(unittest.TestCase):
    def setUp(self) -> None:
        probe.clear_cached_gemini_chat()
        self.addCleanup(probe.clear_cached_gemini_chat)

    def test_early_tool_calls_backfill_active_and_completed_activity_on_turn_confirmed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = Store(Path(td) / "control.sqlite3", persistent_pool=False)
            self.addCleanup(store.close)

            # Enter pending state (user just submitted, no RID yet).
            client_state.publish_observation(
                "chat_bind",
                "Bind Chat",
                "/app/chat_bind",
                identity_status="pending",
                turn_prompt="请读取文件",
                dom_turn_seq=7,
                tab_instance_id="uia-desktop",
                is_generating=True,
            )

            with store.tx() as db:
                # 1. Hidden policy.save activity with pending call (should be skipped by MIN(seq) for card_id).
                call_hidden = store.start_tool_call(
                    db, "inst", "proj", "policy.save", chat_path="/app/chat_bind",
                )
                row_hidden = Store.tool_call(db, "inst", call_hidden)
                self.assertEqual(row_hidden["turn_id"], "")
                store.event(db, None, "conn", "proj", "policy.save", "succeeded", "saved", call_id=call_hidden, call=row_hidden)

                # 2. Early tool call that finishes BEFORE RID arrives.
                call_done = store.start_tool_call(
                    db, "inst", "proj", "read_file", chat_path="/app/chat_bind",
                )
                row_done = Store.tool_call(db, "inst", call_done)
                self.assertEqual(row_done["turn_id"], "")
                store.event(db, None, "conn", "proj", "read_file", "succeeded", "read a.py", call_id=call_done, call=row_done)
                db.execute("DELETE FROM active_tool_calls WHERE id=?", (call_done,))

                # 3. Early tool call still running when RID arrives.
                call_live = store.start_tool_call(
                    db, "inst", "proj", "search_files", chat_path="/app/chat_bind",
                )
                self.assertEqual(Store.tool_call(db, "inst", call_live)["turn_id"], "")

                # 4. Separate call already bound to another RID must NEVER be overwritten or queued pending.
                call_other = store.start_tool_call(
                    db, "inst", "proj", "write_file", chat_path="/app/chat_bind", turn_id=RID_OTHER,
                )
                self.assertFalse(
                    turn_binding.record_pending_call(
                        db, call_id=call_other, chat_id="chat_bind", dom_turn_seq=7, submission_seq=1,
                    )
                )
                store.event(
                    db, None, "conn", "proj", "write_file", "succeeded", "other",
                    call_id=call_other, call=Store.tool_call(db, "inst", call_other),
                )

            # Confirm native RID via client_state -> subscriber backfills in transaction automatically.
            client_state.publish_observation(
                "chat_bind",
                "Bind Chat",
                "/app/chat_bind",
                turn_id=RID_A,
                identity_status="confirmed",
                turn_prompt="请读取文件",
                dom_turn_seq=7,
                tab_instance_id="uia-desktop",
                is_generating=True,
            )

            with store.tx() as db:
                # Pending table is drained for this submission.
                pending_left = db.execute("SELECT COUNT(*) FROM pending_tool_bindings").fetchone()[0]
                self.assertEqual(pending_left, 0)

                # Still-active tool call got backfilled with RID_A.
                self.assertEqual(Store.tool_call(db, "inst", call_live)["turn_id"], RID_A)
                # Other call kept RID_OTHER untouched.
                self.assertEqual(Store.tool_call(db, "inst", call_other)["turn_id"], RID_OTHER)

                # Completed activities got backfilled, while other RID row stayed untouched.
                acts = {
                    row["call_id"]: (row["seq"], row["turn_id"], row["action"])
                    for row in db.execute("SELECT seq, call_id, turn_id, action FROM activity").fetchall()
                }
                self.assertEqual(acts[call_done][1], RID_A)
                self.assertEqual(acts[call_hidden][1], RID_A)
                self.assertEqual(acts[call_other][1], RID_OTHER)

                # turn_cards maps (chat_bind, RID_A) to first VISIBLE activity seq (call_done, not policy.save).
                mapping = turn_binding.get_card_mapping(db, "chat_bind", RID_A)
                self.assertIsNotNone(mapping)
                self.assertEqual(mapping["first_visible_seq"], acts[call_done][0])
                self.assertEqual(mapping["card_id"], row_done["card_id"])
                self.assertEqual(row_done["card_id"], Store.tool_call(db, "inst", call_live)["card_id"])

    def test_confirm_never_overwrites_non_empty_turn_id_or_mismatched_submission(self) -> None:
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        turn_binding.ensure_tables(conn)
        conn.executescript(
            """
            CREATE TABLE active_tool_calls(instance TEXT, id TEXT PRIMARY KEY, turn_id TEXT);
            CREATE TABLE activity(seq INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT, turn_id TEXT, action TEXT, call_id TEXT);
            """
        )
        conn.execute("INSERT INTO active_tool_calls VALUES ('i', 'c_keep', ?)", (RID_OTHER,))
        conn.execute("INSERT INTO activity(chat_id, turn_id, action, call_id) VALUES ('chat_x', ?, 'read_file', 'c_keep')", (RID_OTHER,))
        conn.execute("INSERT INTO active_tool_calls VALUES ('i', 'c_sub1', '')")
        conn.execute("INSERT INTO activity(chat_id, turn_id, action, call_id) VALUES ('chat_x', '', 'read_file', 'c_sub1')")
        conn.execute("INSERT INTO active_tool_calls VALUES ('i', 'c_sub2', '')")
        conn.execute("INSERT INTO activity(chat_id, turn_id, action, call_id) VALUES ('chat_x', '', 'read_file', 'c_sub2')")

        # Force-insert c_keep directly into pending_tool_bindings to verify SQL guard never overwrites RID_OTHER.
        conn.execute(
            "INSERT INTO pending_tool_bindings("
            "call_id, chat_id, tab_instance_id, dom_turn_seq, submission_seq, created_ts, boot_id"
            ") VALUES ('c_keep', 'chat_x', 't1', 1, 1, 100.0, ?)",
            (turn_binding._BOOT_ID,),
        )
        turn_binding.record_pending_call(
            conn, call_id="c_sub1", chat_id="chat_x", tab_instance_id="t1", dom_turn_seq=1, submission_seq=1, now=101.0,
        )
        turn_binding.record_pending_call(
            conn, call_id="c_sub2", chat_id="chat_x", tab_instance_id="t1", dom_turn_seq=2, submission_seq=2, now=102.0,
        )

        res = turn_binding.confirm_pending_for_turn(
            conn, chat_id="chat_x", rid=RID_A, tab_instance_id="t1", dom_turn_seq=1, submission_seq=1, now=105.0,
        )
        self.assertEqual(res["updated_active"], 1)
        self.assertEqual(res["updated_activity"], 1)
        self.assertEqual(
            conn.execute("SELECT turn_id FROM active_tool_calls WHERE id='c_keep'").fetchone()[0],
            RID_OTHER,
        )
        self.assertEqual(
            conn.execute("SELECT turn_id FROM activity WHERE call_id='c_keep'").fetchone()[0],
            RID_OTHER,
        )
        self.assertEqual(
            conn.execute("SELECT turn_id FROM active_tool_calls WHERE id='c_sub1'").fetchone()[0],
            RID_A,
        )
        # c_sub2 belongs to submission 2 and remains pending until submission 2 confirms.
        self.assertEqual(
            conn.execute("SELECT turn_id FROM active_tool_calls WHERE id='c_sub2'").fetchone()[0],
            "",
        )
        self.assertEqual(
            conn.execute("SELECT call_id FROM pending_tool_bindings").fetchall(),
            [("c_sub2",)],
        )

    def test_concurrent_out_of_order_turn_cards_keeps_first_visible_seq_immutable(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "control.sqlite3"
            store = Store(db_path, persistent_pool=False)
            self.addCleanup(store.close)

            # First write establishes ops_42; subsequent lower and higher seqs must never mutate it.
            with store.tx() as db:
                first_card = turn_binding.register_card_seq(db, chat_id="chat_c", rid=RID_A, seq=42)
                self.assertEqual(first_card, "ops_42")
                self.assertEqual(turn_binding.register_card_seq(db, chat_id="chat_c", rid=RID_A, seq=10), "ops_42")
                self.assertEqual(turn_binding.register_card_seq(db, chat_id="chat_c", rid=RID_A, seq=99), "ops_42")

            # Concurrent out-of-order writers on a fresh RID_B all converge to the same single card_id.
            def _write(seq: int) -> str:
                with store.tx() as conn:
                    return turn_binding.register_card_seq(conn, chat_id="chat_c", rid=RID_B, seq=seq)

            with ThreadPoolExecutor(max_workers=6) as pool:
                results = list(pool.map(_write, [50, 12, 35, 8, 99, 21]))
            self.assertEqual(len(set(results)), 1)

            with store.tx() as db:
                mappings = turn_binding.get_chat_card_mappings(db, "chat_c")
                self.assertEqual(set(mappings.keys()), {RID_A, RID_B})
                self.assertEqual(mappings[RID_A]["card_id"], "ops_42")
                self.assertEqual(mappings[RID_B]["card_id"], results[0])

    def test_start_tool_call_keeps_confirmed_rid_even_when_prompt_text_differs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = Store(Path(td) / "control.sqlite3", persistent_pool=False)
            self.addCleanup(store.close)

            client_state.publish_observation(
                "chat_prompt_diff",
                "Prompt Diff",
                "/app/chat_prompt_diff",
                turn_id=RID_A,
                identity_status="confirmed",
                turn_prompt="短预览文本",
                dom_turn_seq=3,
                tab_instance_id="uia-desktop",
                is_generating=True,
            )
            with store.tx() as db:
                call_id = store.start_tool_call(
                    db,
                    "inst",
                    "proj",
                    "read_file",
                    chat_path="/app/chat_prompt_diff",
                    turn_prompt="完全不同的 3000 字长提示词",
                )
                row = Store.tool_call(db, "inst", call_id)
                self.assertEqual(row["turn_id"], RID_A)

    def test_cross_chat_mismatch_and_unknown_snapshot_never_leak_rid(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = Store(Path(td) / "control.sqlite3", persistent_pool=False)
            self.addCleanup(store.close)

            client_state.publish_observation(
                "chat_a",
                "Chat A",
                "/app/chat_a",
                turn_id=RID_A,
                identity_status="confirmed",
                turn_prompt="A prompt",
                dom_turn_seq=1,
                tab_instance_id="uia-desktop",
                is_generating=True,
            )
            # 1. Cross-chat mismatch: chat_path=/app/chat_b must NEVER inherit chat_a's RID_A.
            with store.tx() as db:
                call_b = store.start_tool_call(db, "inst", "proj", "read_file", chat_path="/app/chat_b")
                self.assertIsNone(Store.tool_call(db, "inst", call_b)["turn_id"])

            # 2. Unknown snapshot preserves historical metadata for display, but must NEVER bind RID_A or flip to confirmed.
            client_state.publish_observation("chat_a", identity_status="unknown", is_generating=False)
            with store.tx() as db:
                call_u = store.start_tool_call(db, "inst", "proj", "read_file", chat_path="/app/chat_a")
                self.assertIsNone(Store.tool_call(db, "inst", call_u)["turn_id"])
                self.assertEqual(db.execute("SELECT COUNT(*) FROM pending_tool_bindings").fetchone()[0], 0)
            self.assertEqual(client_state.get_chat_snapshot("chat_a")["identityStatus"], "unknown")

    def test_strict_non_wildcard_matching_and_cross_chat_update_guards(self) -> None:
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        turn_binding.ensure_tables(conn)
        conn.executescript(
            """
            CREATE TABLE active_tool_calls(
                instance TEXT, id TEXT PRIMARY KEY, chat_path TEXT, observed_chat_id TEXT, turn_id TEXT
            );
            CREATE TABLE activity(
                seq INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT, turn_id TEXT, action TEXT, call_id TEXT
            );
            """
        )
        # Missing anchors cannot be recorded as wildcard pending calls.
        self.assertFalse(
            turn_binding.record_pending_call(conn, call_id="c_no_anchor", chat_id="chat_a")
        )

        # Partial/missing seq, submission_seq, or tab must NEVER match as wildcards.
        turn_binding.record_pending_call(
            conn, call_id="c_missing_tab", chat_id="chat_a", tab_instance_id="", dom_turn_seq=5, submission_seq=1,
        )
        turn_binding.record_pending_call(
            conn, call_id="c_missing_seq", chat_id="chat_a", tab_instance_id="t1", dom_turn_seq=None, submission_seq=1,
        )
        turn_binding.record_pending_call(
            conn, call_id="c_missing_sub", chat_id="chat_a", tab_instance_id="t1", dom_turn_seq=5, submission_seq=0,
        )
        for cid_call in ("c_missing_tab", "c_missing_seq", "c_missing_sub"):
            conn.execute("INSERT INTO active_tool_calls VALUES ('i', ?, '/app/chat_a', NULL, '')", (cid_call,))
        res_none = turn_binding.confirm_pending_for_turn(
            conn, chat_id="chat_a", rid=RID_A, tab_instance_id="t1", dom_turn_seq=5, submission_seq=1,
        )
        self.assertEqual(res_none["confirmed_call_ids"], [])

        # Cross-chat SQL guard: even if pending row says chat_a, active/activity rows belonging to chat_b are never modified.
        conn.execute("INSERT INTO active_tool_calls VALUES ('i', 'c_wrong_chat', '/app/chat_b', NULL, '')")
        conn.execute("INSERT INTO activity(chat_id, turn_id, action, call_id) VALUES ('chat_b', '', 'read_file', 'c_wrong_chat')")
        turn_binding.record_pending_call(
            conn, call_id="c_wrong_chat", chat_id="chat_a", tab_instance_id="t1", dom_turn_seq=5, submission_seq=1,
        )
        res_guard = turn_binding.confirm_pending_for_turn(
            conn, chat_id="chat_a", rid=RID_A, tab_instance_id="t1", dom_turn_seq=5, submission_seq=1,
        )
        self.assertEqual(res_guard["updated_active"], 0)
        self.assertEqual(res_guard["updated_activity"], 0)
        self.assertEqual(
            conn.execute("SELECT turn_id FROM active_tool_calls WHERE id='c_wrong_chat'").fetchone()[0],
            "",
        )
        self.assertEqual(
            conn.execute("SELECT turn_id FROM activity WHERE call_id='c_wrong_chat'").fetchone()[0],
            "",
        )

    def test_draft_promotion_conflict_clears_stale_pending_binding(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = Store(Path(td) / "control.sqlite3", persistent_pool=False)
            self.addCleanup(store.close)

            client_state.publish_observation(
                "chat_a",
                "Chat A",
                "/app/chat_a",
                identity_status="pending",
                turn_prompt="Draft turn",
                dom_turn_seq=4,
                tab_instance_id="uia-desktop",
                is_generating=True,
            )
            with store.tx() as db:
                call_id = store.start_tool_call(db, "inst", "proj", "read_file", chat_path="draft:d1")
                self.assertEqual(db.execute("SELECT COUNT(*) FROM pending_tool_bindings").fetchone()[0], 1)
                Store._promote_draft_calls(db, "inst", "draft:d1", "/app/chat_b")
                self.assertEqual(db.execute("SELECT COUNT(*) FROM pending_tool_bindings").fetchone()[0], 0)

            client_state.publish_observation(
                "chat_a",
                "Chat A",
                "/app/chat_a",
                turn_id=RID_A,
                identity_status="confirmed",
                turn_prompt="Draft turn",
                dom_turn_seq=4,
                tab_instance_id="uia-desktop",
                is_generating=True,
            )
            with store.tx() as db:
                row = Store.tool_call(db, "inst", call_id)
                self.assertEqual(row["chat_path"], "/app/chat_b")
                self.assertIsNone(row["turn_id"])

    def test_post_commit_reconcile_race_busy_retry_and_generation_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = Store(Path(td) / "control.sqlite3", persistent_pool=False)
            self.addCleanup(store.close)

            # 1. turn_confirmed fired INSIDE store.tx() defers to post-commit (no nested write tx).
            client_state.publish_observation(
                "chat_race",
                "Race",
                "/app/chat_race",
                identity_status="pending",
                turn_prompt="q1",
                dom_turn_seq=1,
                tab_instance_id="uia-desktop",
                is_generating=True,
            )
            with store.tx() as db:
                call_1 = store.start_tool_call(db, "inst", "proj", "read_file", chat_path="/app/chat_race")
                client_state.publish_observation(
                    "chat_race",
                    "Race",
                    "/app/chat_race",
                    turn_id=RID_A,
                    identity_status="confirmed",
                    turn_prompt="q1",
                    dom_turn_seq=1,
                    tab_instance_id="uia-desktop",
                    is_generating=True,
                )
                # Not yet committed -> still '' inside the open transaction.
                self.assertEqual(Store.tool_call(db, "inst", call_1)["turn_id"], "")
            # Immediately backfilled after tx commit!
            with store.tx() as db:
                self.assertEqual(Store.tool_call(db, "inst", call_1)["turn_id"], RID_A)

            # 2. Pending call recorded AFTER RID_A already confirmed immediately reconciles on commit.
            with store.tx() as db:
                call_late = store.start_tool_call(
                    db, "inst", "proj", "read_file", chat_path="/app/chat_race", turn_id="",
                )
                turn_binding.record_pending_call(
                    db,
                    call_id=call_late,
                    chat_id="chat_race",
                    tab_instance_id="uia-desktop",
                    dom_turn_seq=1,
                    submission_seq=1,
                    store=store,
                )
            with store.tx() as db:
                self.assertEqual(Store.tool_call(db, "inst", call_late)["turn_id"], RID_A)

            # 3. Transient SQLite busy failure keeps registry entry alive so subsequent retry succeeds.
            client_state.publish_observation(
                "chat_busy",
                "Busy",
                "/app/chat_busy",
                identity_status="pending",
                turn_prompt="q2",
                dom_turn_seq=2,
                tab_instance_id="uia-desktop",
                is_generating=True,
                now=0.0,
            )
            with store.tx() as db:
                call_busy = store.start_tool_call(db, "inst", "proj", "read_file", chat_path="/app/chat_busy")
            real_confirm = turn_binding.confirm_pending_for_turn
            with patch.object(
                turn_binding,
                "confirm_pending_for_turn",
                side_effect=sqlite3.OperationalError("database is locked"),
            ):
                client_state.publish_observation(
                    "chat_busy",
                    "Busy",
                    "/app/chat_busy",
                    turn_id=RID_B,
                    identity_status="confirmed",
                    turn_prompt="q2",
                    dom_turn_seq=2,
                    tab_instance_id="uia-desktop",
                    is_generating=False,
                    now=1.0,
                )
            # Pending marker was preserved; next turn_settled retries idempotently and backfills!
            self.assertIs(turn_binding.confirm_pending_for_turn, real_confirm)
            client_state.publish_observation(
                "chat_busy",
                "Busy",
                "/app/chat_busy",
                turn_id=RID_B,
                identity_status="confirmed",
                turn_prompt="q2",
                dom_turn_seq=2,
                tab_instance_id="uia-desktop",
                is_generating=False,
                now=3.0,
            )
            with store.tx() as db:
                self.assertEqual(Store.tool_call(db, "inst", call_busy)["turn_id"], RID_B)

            # 4. Registry generation guard prevents stale prune from removing a newer registration.
            with store.tx() as db:
                turn_binding._register_pending_target("chat_gen", db, store=store)
                target_key = turn_binding._store_target_key(store)
                gen_old = turn_binding._PENDING_TARGETS_BY_CHAT["chat_gen"][target_key][2]
                turn_binding._register_pending_target("chat_gen", db, store=store)
                gen_new = turn_binding._PENDING_TARGETS_BY_CHAT["chat_gen"][target_key][2]
            self.assertGreater(gen_new, gen_old)
            turn_binding._prune_registry_entries("chat_gen", [(target_key, gen_old)])
            self.assertIn(target_key, turn_binding._PENDING_TARGETS_BY_CHAT.get("chat_gen", {}))
            turn_binding._prune_registry_entries("chat_gen", [(target_key, gen_new)])
            self.assertNotIn("chat_gen", turn_binding._PENDING_TARGETS_BY_CHAT)

    def test_pending_bindings_boot_id_ttl_and_submission_advance_pruning(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ctrl = base / "control.sqlite3"
            conn = sqlite3.connect(ctrl)
            self.addCleanup(conn.close)
            now_ts = time.time()
            # 1. Pre-boot legacy schema without boot_id column -> migrated via ALTER TABLE; legacy rows ignored & pruned.
            conn.executescript(
                """
                CREATE TABLE pending_tool_bindings(
                    call_id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, tab_instance_id TEXT NOT NULL DEFAULT '',
                    dom_turn_seq INTEGER, submission_seq INTEGER NOT NULL DEFAULT 0, created_ts REAL NOT NULL
                );
                CREATE TABLE active_tool_calls(instance TEXT, id TEXT PRIMARY KEY, chat_path TEXT, turn_id TEXT);
                CREATE TABLE activity(seq INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT, turn_id TEXT, action TEXT, call_id TEXT);
                INSERT INTO activity(chat_id, turn_id, action, call_id) VALUES ('chat_p', '', 'read_file', 'c_legacy');
                """
            )
            conn.execute(
                "INSERT INTO pending_tool_bindings VALUES ('c_legacy', 'chat_p', 't1', 1, 1, ?)",
                (now_ts,),
            )
            conn.commit()
            # Non-expired legacy row is still visible as an active barrier regardless of boot_id.
            self.assertTrue(host_chat_grouping._read_control_ownership(base, "chat_p")[2])
            turn_binding.ensure_tables(conn)
            conn.commit()
            self.assertTrue(turn_binding.has_active_pending_bindings(conn, "chat_p", now=now_ts))
            # Clear legacy row by TTL expiry so we can test cross-process boot_id cleanly.
            conn.execute("UPDATE pending_tool_bindings SET created_ts=? WHERE call_id='c_legacy'", (now_ts - 700.0,))
            conn.commit()
            self.assertFalse(turn_binding.has_active_pending_bindings(conn, "chat_p", now=now_ts))

            # 2. Cross-process boot_id mismatch does NOT prune valid pending rows and remains visible as barrier.
            orig_boot = turn_binding._BOOT_ID
            self.addCleanup(setattr, turn_binding, "_BOOT_ID", orig_boot)
            turn_binding._BOOT_ID = "boot_prev_0001"
            conn.execute("INSERT INTO activity(chat_id, turn_id, action, call_id) VALUES ('chat_p', '', 'read_file', 'c_old_boot')")
            turn_binding.record_pending_call(
                conn, call_id="c_old_boot", chat_id="chat_p", tab_instance_id="t1",
                dom_turn_seq=1, submission_seq=1, now=now_ts,
            )
            conn.commit()
            # Same boot_id sees active pending binding; expired c_legacy was pruned by TTL.
            self.assertTrue(host_chat_grouping._read_control_ownership(base, "chat_p")[2])
            self.assertEqual(conn.execute("SELECT call_id FROM pending_tool_bindings").fetchall(), [("c_old_boot",)])
            # Simulate second process with a different boot_id.
            turn_binding._BOOT_ID = "boot_next_0002"
            self.assertTrue(host_chat_grouping._read_control_ownership(base, "chat_p")[2])
            self.assertTrue(turn_binding.has_active_pending_bindings(conn, "chat_p", now=now_ts + 5.0))
            res_other = turn_binding.confirm_pending_for_turn(
                conn, chat_id="chat_p", rid=RID_A, tab_instance_id="t1",
                dom_turn_seq=1, submission_seq=1, now=now_ts + 5.0,
            )
            self.assertEqual(res_other["confirmed_call_ids"], [])
            self.assertEqual(conn.execute("SELECT turn_id FROM activity WHERE call_id='c_old_boot'").fetchone()[0], "")
            # Valid non-expired row from boot_prev_0001 MUST NOT be deleted by boot_next_0002!
            self.assertEqual(conn.execute("SELECT call_id FROM pending_tool_bindings").fetchall(), [("c_old_boot",)])
            # Once TTL expires, boot_next_0002 safely prunes c_old_boot.
            turn_binding._prune_stale_pending(conn, chat_id="chat_p", now=now_ts + 700.0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM pending_tool_bindings").fetchone()[0], 0)

            # 3. TTL expiry (>600s) prunes stale same-boot pending row without binding.
            conn.execute("INSERT INTO active_tool_calls VALUES ('i', 'c_ttl', '/app/chat_p', '')")
            turn_binding.record_pending_call(
                conn, call_id="c_ttl", chat_id="chat_p", tab_instance_id="t1",
                dom_turn_seq=2, submission_seq=1, now=now_ts - 700.0,
            )
            conn.commit()
            self.assertFalse(turn_binding.has_active_pending_bindings(conn, "chat_p", now=now_ts))
            res_ttl = turn_binding.confirm_pending_for_turn(
                conn, chat_id="chat_p", rid=RID_A, tab_instance_id="t1",
                dom_turn_seq=2, submission_seq=1, now=now_ts,
            )
            self.assertEqual(res_ttl["confirmed_call_ids"], [])
            self.assertEqual(conn.execute("SELECT turn_id FROM active_tool_calls WHERE id='c_ttl'").fetchone()[0], "")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM pending_tool_bindings").fetchone()[0], 0)

            # 4. Advancing submission_seq prunes orphaned earlier submission rows in the same chat.
            conn.execute("INSERT INTO active_tool_calls VALUES ('i', 'c_orphan', '/app/chat_p', '')")
            conn.execute("INSERT INTO active_tool_calls VALUES ('i', 'c_cur', '/app/chat_p', '')")
            turn_binding.record_pending_call(
                conn, call_id="c_orphan", chat_id="chat_p", tab_instance_id="t1",
                dom_turn_seq=3, submission_seq=1, now=now_ts,
            )
            turn_binding.record_pending_call(
                conn, call_id="c_cur", chat_id="chat_p", tab_instance_id="t1",
                dom_turn_seq=4, submission_seq=2, now=now_ts + 1.0,
            )
            res_adv = turn_binding.confirm_pending_for_turn(
                conn, chat_id="chat_p", rid=RID_B, tab_instance_id="t1",
                dom_turn_seq=4, submission_seq=2, now=now_ts + 2.0,
            )
            self.assertEqual(res_adv["confirmed_call_ids"], ["c_cur"])
            self.assertEqual(conn.execute("SELECT turn_id FROM active_tool_calls WHERE id='c_orphan'").fetchone()[0], "")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM pending_tool_bindings").fetchone()[0], 0)
            conn.close()


if __name__ == "__main__":
    unittest.main()
