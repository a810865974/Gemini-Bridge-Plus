"""Tests for native RID storage coexistence, failed-tool barriers, natural batches, and deep history."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from gemini_bridge.gembridge_ext import (
    chat_sync_scheduler as scheduler,
    chat_sync_store as store,
    chat_transcripts as transcripts,
    chat_turn_jobs as turn_jobs,
    chat_turn_store as turn_store,
    host_chat_grouping as grouping,
    host_chat_sync,
    turn_binding,
)
from gemini_bridge.gembridge_ext.multi_engine.config import save_multi_engine_config


class ChatNaturalBatchesTests(unittest.TestCase):
    def test_identical_content_different_rids_coexist_after_legacy_schema_migration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_coexist"
            # Seed a legacy DB with inline UNIQUE(chat_id, turn_hash) and no rid column.
            db_path = base / "chat_transcripts.sqlite3"
            with closing(sqlite3.connect(db_path)) as conn:
                conn.executescript("""
                    CREATE TABLE chat_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                    INSERT INTO chat_meta VALUES ('chat_revision', '1');
                    CREATE TABLE chat_turns (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL,
                        chat_title TEXT NOT NULL DEFAULT '', task_group_id TEXT NOT NULL DEFAULT '',
                        turn_id TEXT NOT NULL DEFAULT '', turn_hash TEXT NOT NULL,
                        user_text TEXT NOT NULL, assistant_text TEXT NOT NULL,
                        ai_summary TEXT NOT NULL DEFAULT '', media_json TEXT NOT NULL DEFAULT '[]',
                        created_ts REAL NOT NULL, UNIQUE(chat_id, turn_hash)
                    );
                    CREATE TABLE card_sync (
                        chat_id TEXT NOT NULL, chat_title TEXT NOT NULL DEFAULT '', card_id TEXT NOT NULL,
                        target_turn_id TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,
                        reason TEXT NOT NULL DEFAULT '', attempt_count INTEGER NOT NULL DEFAULT 0,
                        next_attempt_at REAL NOT NULL DEFAULT 0, lease_until REAL NOT NULL DEFAULT 0,
                        attempt_id TEXT NOT NULL DEFAULT '', revision INTEGER NOT NULL,
                        updated_ts REAL NOT NULL, manual INTEGER NOT NULL DEFAULT 0,
                        PRIMARY KEY(chat_id, card_id)
                    );
                """)
            rid_a = "aaaa000000000001"
            rid_b = "aaaa000000000002"
            res = transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[
                    {"rid": rid_a, "user_text": "继续", "assistant_text": "好的", "task_group_id": "ops_10"},
                    {"rid": rid_b, "user_text": "继续", "assistant_text": "好的", "task_group_id": "ops_20"},
                ],
            )
            self.assertEqual(res["inserted"], 2)
            # Idempotent re-upsert skips both.
            dup = transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[
                    {"rid": rid_a, "user_text": "继续", "assistant_text": "好的", "task_group_id": "ops_10"},
                    {"rid": rid_b, "user_text": "继续", "assistant_text": "好的", "task_group_id": "ops_20"},
                ],
            )
            self.assertEqual(dup["inserted"], 0)
            self.assertEqual([t["rid"] for t in transcripts.list_turns_for_card(base, task_group_id="ops_10", chat_id=cid)], [rid_a])
            self.assertEqual([t["rid"] for t in transcripts.list_turns_for_card(base, task_group_id="ops_20", chat_id=cid)], [rid_b])

    def test_failed_and_active_tool_turns_are_never_swallowed_into_next_card(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_barrier"
            rid_pure1 = "bbbb000000000001"
            rid_failed = "bbbb000000000002"
            rid_active = "bbbb000000000003"
            rid_pure2 = "bbbb000000000004"
            rid_card20 = "bbbb000000000005"

            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                conn.executescript("""
                    CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT, action TEXT);
                    CREATE TABLE active_tool_calls(observed_chat_id TEXT, chat_path TEXT, turn_id TEXT);
                """)
                turn_binding.ensure_tables(conn)
                turn_binding.register_card_seq(conn, chat_id=cid, rid=rid_card20, seq=20)
                conn.execute("INSERT INTO active_tool_calls VALUES (?, ?, ?)", (cid, f"/u/0/app/{cid}", rid_active))
                conn.commit()

            # Simulate an independent failed tool sync job for rid_failed (even without activity row).
            turn_jobs.queue_turn_job(base, cid, rid_failed, card_id="ops_10")
            job, = store.claim_batch(base, 9e12, lambda *_: "")
            store.finish_attempt(base, job, reason="cdp_down", retry_delays=())
            self.assertEqual(store.get_card_sync_state(base, cid, "ops_10")["status"], "error")

            dom_turns = [
                {"rid": rid_pure1, "user_text": "p1", "assistant_text": "ap1", "turn_status": "settled"},
                {"rid": rid_failed, "user_text": "failed_tool", "assistant_text": "af", "turn_status": "settled"},
                {"rid": rid_active, "user_text": "active_tool", "assistant_text": "aa", "turn_status": "settled"},
                {"rid": rid_pure2, "user_text": "p2", "assistant_text": "ap2", "turn_status": "settled"},
                {"rid": rid_card20, "user_text": "tool20", "assistant_text": "at20", "turn_status": "settled"},
            ]
            ownership = grouping.load_chat_turn_ownership(base, cid)
            memberships = grouping.assign_turn_ownership_and_batches(base, cid, dom_turns, ownership=ownership)
            transcripts.upsert_turns(base, chat_id=cid, turns=dom_turns)
            turn_store.sync_card_turn_members(
                base, chat_id=cid, memberships=memberships, barrier_rids=ownership["barrier_rids"],
            )

            # ops_20 gets ONLY pure2 + tool20; failed_tool, active_tool, and pure1 before them are strictly excluded.
            ops20_rids = [t["rid"] for t in transcripts.list_turns_for_card(base, task_group_id="ops_20", chat_id=cid)]
            self.assertEqual(ops20_rids, [rid_pure2, rid_card20])
            self.assertNotIn(rid_failed, ops20_rids)
            self.assertNotIn(rid_active, ops20_rids)

    def test_unlimited_pure_chat_natural_batch_stored_via_card_turn_members_and_load_older(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_natural9"
            url = f"https://gemini.google.com/u/0/app/{cid}"
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            rid_prev = "cccc000000000000"
            rid_next = "cccc0000000000ff"
            pure_rids = [f"cccc0000000000{i:02x}" for i in range(1, 10)]  # 9 pure-chat turns (> 5 cap)

            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                conn.executescript("""
                    CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT, action TEXT);
                    CREATE TABLE active_tool_calls(turn_id TEXT);
                """)
                turn_binding.ensure_tables(conn)
                turn_binding.register_card_seq(conn, chat_id=cid, rid=rid_prev, seq=10)
                turn_binding.register_card_seq(conn, chat_id=cid, rid=rid_next, seq=20)
                conn.commit()

            # Seed ops_10 + initial screen with tail 4 pure-chat turns + ops_20.
            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[{"rid": rid_prev, "user_text": "tool10", "assistant_text": "a10", "task_group_id": "ops_10"}],
            )
            first_screen = [
                {"rid": pure_rids[i], "user_text": f"pure_{i}", "assistant_text": f"ap_{i}", "turn_status": "settled", "responseIndex": idx}
                for idx, i in enumerate(range(5, 9))
            ] + [{"rid": rid_next, "user_text": "tool20", "assistant_text": "a20", "turn_status": "settled", "responseIndex": 4}]
            full_window = (
                [{"rid": rid_prev, "user_text": "tool10", "assistant_text": "a10", "turn_status": "settled", "responseIndex": 0}]
                + [
                    {"rid": pure_rids[i], "user_text": f"pure_{i}", "assistant_text": f"ap_{i}", "turn_status": "settled", "responseIndex": i + 1}
                    for i in range(9)
                ]
                + [{"rid": rid_next, "user_text": "tool20", "assistant_text": "a20", "turn_status": "settled", "responseIndex": 10}]
            )

            sess1 = AsyncMock()
            sess1.eval.return_value = {"url": url, "title": "Nat9", "turns": first_screen, "at_top": False, "hydrated": True}
            with (
                patch.object(scheduler, "_wake"),
                patch.object(host_chat_sync, "_try_collect_live_tab", AsyncMock(return_value=None)),
                patch.object(host_chat_sync, "create_tab", AsyncMock(return_value={"id": "t1", "webSocketDebuggerUrl": "ws1"})),
                patch.object(host_chat_sync, "close_tab", AsyncMock()),
                patch.object(host_chat_sync, "CdpSession", return_value=sess1),
                patch.object(host_chat_sync, "_trigger_chat_summary_async"),
            ):
                scheduler.enqueue_card_sync(base, chat_id=cid, card_id="ops_20")
                self.assertEqual(scheduler.run_due_once(base), 1)
            st1 = transcripts.get_card_sync_state(base, cid, "ops_20")
            self.assertEqual((st1["status"], st1["has_more_history"]), ("done", 1))

            # Click loadOlder -> fetches all 9 pure-chat turns back to ops_10 barrier and clears has_more_history.
            sess2 = AsyncMock()
            sess2.eval.side_effect = [
                {"url": url, "title": "Nat9", "turns": first_screen, "at_top": False, "hydrated": True},
                {"scrolled": True, "atTop": False, "beforeTop": 500, "scrollTop": 0, "scrollHeight": 2000},
                {"url": url, "title": "Nat9", "turns": full_window, "at_top": False, "hydrated": True},
            ]
            with (
                patch.object(scheduler, "_wake"),
                patch.object(host_chat_sync, "create_tab", AsyncMock(return_value={"id": "t2", "webSocketDebuggerUrl": "ws2"})),
                patch.object(host_chat_sync, "close_tab", AsyncMock()),
                patch.object(host_chat_sync, "CdpSession", return_value=sess2),
                patch.object(host_chat_sync, "_trigger_chat_summary_async"),
            ):
                scheduler.enqueue_card_sync(base, chat_id=cid, card_id="ops_20", manual=True, load_older=True)
                self.assertEqual(scheduler.run_due_once(base), 1)

            st2 = transcripts.get_card_sync_state(base, cid, "ops_20")
            self.assertEqual((st2["status"], st2["has_more_history"], st2["load_older"]), ("done", 0, 0))
            turns_20 = transcripts.list_turns_for_card(base, task_group_id="ops_20", chat_id=cid)
            self.assertEqual([t["rid"] for t in turns_20], [*pure_rids, rid_next])
            # Pure-chat rows retain task_group_id='' in chat_turns (linked purely through card_turn_members).
            self.assertTrue(all(t["task_group_id"] == "" for t in turns_20[:-1]))
            self.assertEqual(turns_20[-1]["task_group_id"], "ops_20")

    def test_merge_ordered_member_ids_preserves_valid_interior_members(self) -> None:
        existing = [(1, "r1", 10.0), (2, "r2", 20.0), (3, "r3", 30.0), (4, "r4", 40.0)]
        incomplete = [(1, "r1", 10.0), (3, "r3", 30.0), (4, "r4", 40.0)]
        self.assertEqual(
            turn_store._merge_ordered_member_ids(existing, incomplete),
            [(1, "r1"), (2, "r2"), (3, "r3"), (4, "r4")],
        )
        # Prepended earlier turn + missing interior B still preserves B in exact order.
        with_prepend = [(0, "r0", 5.0), (1, "r1", 10.0), (3, "r3", 30.0), (4, "r4", 40.0)]
        self.assertEqual(
            turn_store._merge_ordered_member_ids(existing, with_prepend),
            [(0, "r0"), (1, "r1"), (2, "r2"), (3, "r3"), (4, "r4")],
        )

    def test_native_rid_refresh_updates_longer_body_turn_hash_and_invalidates_stale_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_refresh"
            rid = "eeee000000000301"
            first = [{"rid": rid, "user_text": "short q", "assistant_text": "short a", "ai_summary": "old summary"}]
            transcripts.upsert_turns(base, chat_id=cid, turns=first)

            # Shorter incoming streaming preview must NOT clobber longer body or clear ai_summary.
            shorter = [{"rid": rid, "user_text": "q", "assistant_text": "a", "turn_status": "streaming"}]
            transcripts.upsert_turns(base, chat_id=cid, turns=shorter)
            with closing(sqlite3.connect(base / "chat_transcripts.sqlite3")) as conn:
                row1 = conn.execute(
                    "SELECT user_text, assistant_text, ai_summary, turn_hash FROM chat_turns WHERE chat_id=? AND rid=?",
                    (cid, rid),
                ).fetchone()
            self.assertEqual((row1[0], row1[1], row1[2]), ("short q", "short a", "old summary"))
            self.assertEqual(shorter[0]["_storage_hash"], row1[3])

            # Longer incoming reply updates text, recomputes turn_hash, and clears stale ai_summary.
            longer = [{"rid": rid, "user_text": "short q expanded", "assistant_text": "short a much longer reply"}]
            transcripts.upsert_turns(base, chat_id=cid, turns=longer)
            with closing(sqlite3.connect(base / "chat_transcripts.sqlite3")) as conn:
                row2 = conn.execute(
                    "SELECT user_text, assistant_text, ai_summary, turn_hash FROM chat_turns WHERE chat_id=? AND rid=?",
                    (cid, rid),
                ).fetchone()
            expected_hash = turn_store.compute_turn_hash("short q expanded", "short a much longer reply", already_redacted=True)
            self.assertEqual(row2, ("short q expanded", "short a much longer reply", "", expected_hash))
            self.assertEqual(longer[0]["_storage_hash"], expected_hash)

    def test_pending_bindings_or_control_db_error_defers_folding_preceding_unowned_turns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_pending_barrier"
            rid_unowned = "ffff000000000401"
            rid_tool = "ffff000000000402"
            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                turn_binding.ensure_tables(conn)
                turn_binding.register_card_seq(conn, chat_id=cid, rid=rid_tool, seq=40)
                turn_binding.record_pending_call(
                    conn, call_id="c_pending", chat_id=cid, tab_instance_id="t1", dom_turn_seq=1, submission_seq=1,
                )
                conn.commit()

            # 1. Natural batching does NOT fold unowned preceding turn while pending bindings exist.
            dom_turns = [
                {"rid": rid_unowned, "user_text": "maybe pending tool", "assistant_text": "a1", "turn_status": "settled"},
                {"rid": rid_tool, "user_text": "later tool", "assistant_text": "a2", "turn_status": "settled"},
            ]
            ownership = grouping.load_chat_turn_ownership(base, cid)
            self.assertTrue(ownership["has_pending_bindings"])
            self.assertTrue(grouping.is_barrier_turn(dom_turns[0], ownership, chat_id=cid))
            memberships = grouping.assign_turn_ownership_and_batches(base, cid, dom_turns, ownership=ownership)
            self.assertEqual([t["rid"] for t in memberships["ops_40"]], [rid_tool])

            # 2. Late-bind queue_turn_job also defers preceding unowned turns while pending bindings exist.
            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[
                    {"rid": rid_unowned, "user_text": "maybe pending tool", "assistant_text": "a1", "created_ts": 10.0},
                    {"rid": rid_tool, "user_text": "later tool", "assistant_text": "a2", "created_ts": 20.0},
                ],
            )
            with store._write(base) as conn:
                turn_jobs._save_job(conn, cid, rid_tool, "done", 30.0, card_id="")
            turn_jobs.queue_turn_job(base, cid, rid_tool, card_id="ops_40")
            self.assertEqual(
                [t["rid"] for t in transcripts.list_turns_for_card(base, task_group_id="ops_40", chat_id=cid)],
                [rid_tool],
            )

            # 3. Control DB read error conservatively treats has_pending_bindings = True.
            with patch.object(grouping.sqlite3, "connect", side_effect=sqlite3.OperationalError("locked")):
                _, _, err_pending = grouping._read_control_ownership(base, cid)
            self.assertTrue(err_pending)

    def test_pending_bindings_defers_folding_without_closing_has_more_history_or_stop_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_pending_has_more"
            rid_prev_tool = "ffff000000000500"
            rid_pure1 = "ffff000000000501"
            rid_pure2 = "ffff000000000502"
            rid_tool = "ffff000000000503"
            ownership = {
                "rid_to_card": {rid_prev_tool: "ops_10", rid_tool: "ops_40"},
                "active_tool_rids": set(),
                "has_pending_bindings": True,
                "failed_tool_rids": set(),
                "barrier_rids": {rid_prev_tool, rid_tool},
            }
            turns_no_prior = [
                {"rid": rid_pure1, "user_text": "p1", "assistant_text": "a1", "turn_status": "settled"},
                {"rid": rid_pure2, "user_text": "p2", "assistant_text": "a2", "turn_status": "settled"},
                {"rid": rid_tool, "user_text": "t40", "assistant_text": "at40", "turn_status": "settled"},
            ]
            # Default is_barrier_turn defers folding, while confirmed boundary check ignores pending defer.
            self.assertTrue(grouping.is_barrier_turn(turns_no_prior[0], ownership, chat_id=cid))
            self.assertFalse(
                grouping.is_barrier_turn(turns_no_prior[0], ownership, chat_id=cid, include_pending_defer=False)
            )
            memberships = grouping.assign_turn_ownership_and_batches(base, cid, turns_no_prior, ownership=ownership)
            self.assertEqual([t["rid"] for t in memberships["ops_40"]], [rid_tool])

            # stop_check must NOT stop at unowned pure chat when has_pending_bindings=True,
            # and compute_targeted_has_more keeps has_more_history=True even at_top=True when deferred pure chat exists.
            stop_check, _ = grouping.make_load_older_probes(
                base, cid, {"ops_40"}, set(), set(), set(), set(), ownership,
            )
            self.assertFalse(stop_check(turns_no_prior))
            self.assertEqual(
                grouping.compute_targeted_has_more(cid, turns_no_prior, ("ops_40",), at_top=False, ownership=ownership),
                {"ops_40": True},
            )
            deferred_at_top: set[str] = set()
            self.assertEqual(
                grouping.compute_targeted_has_more(
                    cid, turns_no_prior, ("ops_40",), at_top=True, ownership=ownership, deferred_out=deferred_at_top,
                ),
                {"ops_40": True},
            )
            self.assertEqual(deferred_at_top, {"ops_40"})

            # Even after a confirmed prior barrier, deferred pure chat between ops_10 and ops_40 keeps has_more=True.
            turns_with_prior = [
                {"rid": rid_prev_tool, "user_text": "t10", "assistant_text": "at10", "turn_status": "settled"},
                *turns_no_prior,
            ]
            self.assertTrue(stop_check(turns_with_prior))
            self.assertEqual(
                grouping.compute_targeted_has_more(cid, turns_with_prior, ("ops_40",), at_top=True, ownership=ownership),
                {"ops_40": True},
            )

            # When at_top=True and NO deferred pure chat precedes ops_40, has_more_history closes cleanly.
            deferred_clean: set[str] = set()
            turns_clean = [
                {"rid": rid_prev_tool, "user_text": "t10", "assistant_text": "at10", "turn_status": "settled"},
                turns_no_prior[-1],
            ]
            self.assertEqual(
                grouping.compute_targeted_has_more(
                    cid, turns_clean, ("ops_40",), at_top=True, ownership=ownership, deferred_out=deferred_clean,
                ),
                {"ops_40": False},
            )
            self.assertEqual(deferred_clean, set())


if __name__ == "__main__":
    unittest.main()
