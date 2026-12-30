"""Per-card ownership, shared collection, retries and recovery without a browser."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from gemini_bridge.gembridge_ext import (
    chat_sync_scheduler as scheduler,
    chat_sync_store as store,
    chat_transcripts as transcripts,
    gemini_client_state,
    host_chat_sync,
    hub_chat_ops,
    hub_hud_ops,
)
from gemini_bridge.gembridge_ext.multi_engine.config import save_multi_engine_config


class CardSyncSchedulerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        save_multi_engine_config(self.base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
        with closing(sqlite3.connect(self.base / "control.sqlite3")) as conn:
            conn.executescript("""
                CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT);
                CREATE TABLE active_tool_calls(turn_id TEXT);
                INSERT INTO activity VALUES (1,'c','A','a'), (2,'c','B','b'), (3,'c','C','c'), (4,'c','A','a');
            """)
        self.wake = self.enterContext(patch.object(scheduler, "_wake"))
        self.collect = self.enterContext(patch.object(scheduler, "_collect", return_value={"ok": True, "inserted": 0}))
        self.snapshot = self.enterContext(patch.object(gemini_client_state, "get_chat_snapshot", return_value=None))

    def state(self, card):
        return transcripts.get_card_sync_state(self.base, "c", card)

    def enqueue(self, card, **kwargs):
        scheduler.enqueue_card_sync(self.base, chat_id="c", card_id=card, **kwargs)

    def write(self, card, turn):
        return transcripts.upsert_turns(
            self.base, chat_id="c", task_group_id=card,
            turns=[{"turn_id": turn, "user_text": turn, "assistant_text": "answer"}],
        )["inserted_ids"][0]

    def test_card_status_and_catch_up_are_independent(self):
        self.write("ops_2", "B")
        store.queue_card(self.base, "c", "ops_1", "A")
        store.queue_card(self.base, "c", "ops_2", "B")
        store.queue_card(self.base, "c", "ops_3", "C")
        jobs = {
            j["card_id"]: j
            for _ in range(2)
            for j in store.claim_batch(self.base, 9e12, lambda *_: "")
        }
        store.finish_attempt(self.base, jobs["ops_3"], reason="boom", retry_delays=())
        cards = [{"chatId": "c", "id": f"ops_{n}"} for n in range(1, 4)]
        hub_chat_ops._annotate_chat_catch_up(self.base, cards)
        self.assertEqual([card["id"] for card in cards if card.get("chatCanCatchUp")], ["ops_3"])
        detail = [hub_chat_ops._detail_chat_payload(self.base, card)["chatSyncState"] for card in cards]
        self.assertEqual([s["status"] for s in detail], ["syncing", "done", "error"])
        self.assertEqual([s["canCatchUp"] for s in detail], [False, False, True])
        self.assertEqual(transcripts.get_card_sync_state(self.base, "other", "ops_1")["status"], "missing")

    def test_manual_requests_share_capture_and_verify_separately(self):
        for card in ("ops_1", "ops_2"):
            result = hub_hud_ops.read_ops("ops.detail", {
                "chatId": "c", "groupId": card, "catchUp": True, "chatOnly": True,
            }, self.base)
            self.assertEqual(result["chatSyncState"]["status"], "queued")
        rows = transcripts.list_card_sync_states(self.base, "c")
        self.assertEqual({(r["card_id"], r["target_turn_id"]) for r in rows}, {("ops_1", "A"), ("ops_2", "B")})
        self.collect.side_effect = lambda *_: self.write("ops_1", "A")
        self.assertEqual(scheduler.run_due_once(self.base), 2)
        self.collect.assert_called_once()
        self.assertEqual(self.state("ops_1")["status"], "done")
        self.assertEqual(self.state("ops_2")["status"], "retrying")

    def test_empty_increment_retries_three_times_then_errors(self):
        self.enqueue("ops_1")
        now = self.state("ops_1")["next_attempt_at"]
        for count, delay in enumerate((2, 5, 12), start=1):
            self.assertEqual(scheduler.run_due_once(self.base, now=now), 1)
            state = self.state("ops_1")
            self.assertEqual((state["status"], state["attempt_count"]), ("retrying", count))
            self.assertEqual(state["next_attempt_at"], now + delay)
            now += delay
            self.assertEqual(scheduler.run_due_once(self.base, now=now - 0.5), 0)
        scheduler.run_due_once(self.base, now=now)
        state = self.state("ops_1")
        self.assertEqual((state["status"], state["attempt_count"]), ("error", 4))
        self.assertEqual(state["reason"], "retry_exhausted:target_turn_missing")
        self.assertIsNone(store.next_due(self.base))
        self.enqueue("ops_1", manual=True)
        self.assertEqual(self.state("ops_1")["attempt_count"], 0)

    def test_shared_partial_preserves_target_and_respects_active_lease(self):
        self.enqueue("ops_1")
        self.write("ops_1", "A")
        scheduler.run_due_once(self.base)
        self.assertEqual(self.state("ops_1")["status"], "done")
        revision = store.get_chat_revision(self.base)
        store.mark_card_partial(self.base, "c", "ops_1", "canvas")
        row = self.state("ops_1")
        self.assertEqual((row["status"], row["reason"], row["target_turn_id"]), ("partial", "canvas", "A"))
        self.assertEqual(row["revision"], revision + 1)
        self.enqueue("ops_1", manual=True)
        job, = store.claim_batch(self.base, store.next_due(self.base), scheduler._wait_reason)
        store.mark_card_partial(self.base, "c", "ops_1", "images=1")
        self.assertEqual(self.state("ops_1")["revision"], job["revision"])
        self.assertTrue(store.finish_attempt(self.base, job))
        self.assertEqual(self.state("ops_1")["status"], "partial")

    def test_conversation_rid_requires_exact_turn_not_history(self):
        rid1 = "1111000000000001"
        rid2 = "1111000000000002"
        self.write("", rid1)
        store.queue_card(self.base, "c", f"turn:{rid2}", rid2)
        scheduler.run_due_once(self.base)
        self.collect.assert_called_once()
        self.assertEqual(self.state(f"turn:{rid2}")["status"], "retrying")
        self.collect.side_effect = lambda *_: self.write("", rid2)
        scheduler.run_due_once(self.base, now=self.state(f"turn:{rid2}")["next_attempt_at"])
        self.assertEqual(self.state(f"turn:{rid2}")["status"], "done")

    def test_failed_capture_retries_even_with_stored_body(self):
        self.enqueue("ops_1")
        job, = store.claim_batch(self.base, store.next_due(self.base), scheduler._wait_reason)
        self.write("ops_1", "A")
        store.finish_attempt(self.base, job, reason="TimeoutError")
        self.collect.side_effect = TimeoutError
        for _ in range(3):
            row = self.state("ops_1")
            self.assertEqual((row["status"], row["reason"]), ("retrying", "TimeoutError"))
            self.assertEqual(scheduler.run_due_once(self.base, now=row["next_attempt_at"]), 1)
        row = self.state("ops_1")
        self.assertEqual((row["status"], row["reason"]), ("error", "retry_exhausted:TimeoutError"))

    def test_wrong_turn_in_group_does_not_satisfy_target(self):
        self.write("ops_1", "A@previous")
        self.enqueue("ops_1")
        scheduler.run_due_once(self.base)
        self.assertEqual(self.state("ops_1")["status"], "retrying")
        self.write("ops_1", "A")
        scheduler.run_due_once(self.base, now=store.next_due(self.base))
        self.assertEqual(self.state("ops_1")["status"], "done")
        self.collect.assert_called_once()

    def test_expired_lease_recovered_and_old_failure_cannot_overwrite_success(self):
        self.enqueue("ops_1")
        old, = store.claim_batch(self.base, store.next_due(self.base), scheduler._wait_reason)
        self.wake.reset_mock()
        scheduler.resume_pending(self.base)
        self.wake.assert_called_once_with(self.base)
        self.assertEqual(scheduler.run_due_once(self.base, now=old["lease_until"] - 1), 0)
        self.collect.side_effect = lambda *_: self.write("ops_1", "A")
        self.assertEqual(scheduler.run_due_once(self.base, now=old["lease_until"]), 1)
        done = self.state("ops_1")
        self.assertNotEqual(done["attempt_id"], old["attempt_id"])
        self.assertEqual(done["status"], "done")
        revision = transcripts.get_chat_revision(self.base)
        self.assertFalse(store.finish_attempt(self.base, old, reason="timeout"))
        self.assertEqual(self.state("ops_1"), done)
        self.assertEqual(transcripts.get_chat_revision(self.base), revision)

    def test_revision_tracks_queue_body_summary_and_completion(self):
        revisions = [transcripts.get_chat_revision(self.base)]
        self.assertFalse((self.base / "chat_transcripts.sqlite3").exists())
        self.enqueue("ops_1")
        revisions.append(transcripts.get_chat_revision(self.base))
        job, = store.claim_batch(self.base, store.next_due(self.base), scheduler._wait_reason)
        revisions.append(transcripts.get_chat_revision(self.base))
        tid = self.write("ops_1", "A")
        revisions.append(transcripts.get_chat_revision(self.base))
        self.assertTrue(transcripts.update_turn_summary(self.base, tid, "摘要"))
        revisions.append(transcripts.get_chat_revision(self.base))
        self.assertTrue(store.finish_attempt(self.base, job))
        revisions.append(transcripts.get_chat_revision(self.base))
        self.assertEqual(revisions, list(range(6)))
        self.assertEqual(self.state("ops_1")["revision"], revisions[-1])

    def test_generation_and_consent_wait_only_for_target_and_settlement_wakes(self):
        self.snapshot.return_value = {"turnId": "A", "isGenerating": True}
        host_chat_sync.notify_tool_finished(self.base, chat_id="c", turn_id="A")
        self.enqueue("ops_2")
        self.assertEqual(scheduler.run_due_once(self.base), 1)
        self.assertEqual(self.state("ops_1")["status"], "waiting")
        self.assertEqual(self.state("ops_1")["attempt_count"], 0)
        self.assertEqual(self.state("ops_2")["status"], "retrying")
        self.snapshot.return_value = {"turnId": "A", "awaitingConsent": True}
        wake_at = self.state("ops_1")["next_attempt_at"]
        scheduler.run_due_once(self.base, now=wake_at)
        scheduler.run_due_once(self.base, now=wake_at)
        self.assertEqual(self.state("ops_1")["reason"], "awaiting_consent")
        self.snapshot.return_value = {"turnId": "A", "identityStatus": "confirmed"}
        self.wake.reset_mock()
        scheduler.enqueue_card_sync(self.base, chat_id="c", settled=True)
        self.wake.assert_called_once_with(self.base)
        self.assertEqual(self.state("ops_1")["status"], "queued")
        self.collect.side_effect = lambda *_: self.write("ops_1", "A")
        scheduler.run_due_once(self.base)
        self.assertEqual(self.state("ops_1")["status"], "done")

    def test_manual_wake_interrupts_backoff(self):
        self.enqueue("ops_1")
        self.collect.side_effect = TimeoutError
        scheduler.run_due_once(self.base)
        before = self.state("ops_1")
        self.assertEqual(before["reason"], "TimeoutError")
        self.snapshot.return_value = {"turnId": "A", "isGenerating": True}
        self.enqueue("ops_1", manual=True)
        self.assertLess(store.next_due(self.base), before["next_attempt_at"])
        self.collect.side_effect = lambda *_: self.write("ops_1", "A")
        scheduler.run_due_once(self.base)
        self.assertEqual(self.state("ops_1")["status"], "done")

    def test_settlement_interrupts_worker_wait_without_polling(self):
        self.snapshot.return_value = {"turnId": "A", "isGenerating": True}
        self.enqueue("ops_1")
        self.collect.side_effect = lambda *_: self.write("ops_1", "A")
        sleeping = threading.Event()
        signal = threading.Event()
        original_wait = signal.wait

        def observe_wait(timeout):
            if timeout > 1:
                sleeping.set()
            return original_wait(timeout)

        self.wake.side_effect = lambda _: signal.set()
        with patch.object(signal, "wait", side_effect=observe_wait):
            worker = threading.Thread(target=scheduler._worker, args=(self.base, signal), daemon=True)
            worker.start()
            try:
                self.assertTrue(sleeping.wait(2))
                self.assertEqual(self.state("ops_1")["status"], "waiting")
                self.collect.assert_not_called()
                self.snapshot.return_value = {"turnId": "A", "identityStatus": "confirmed"}
                scheduler.enqueue_card_sync(self.base, chat_id="c", settled=True)
                worker.join(2)
                self.assertFalse(worker.is_alive())
                self.assertEqual(self.state("ops_1")["status"], "done")
            finally:
                if worker.is_alive():
                    save_multi_engine_config(self.base, {"hostChatSyncEnabled": False})
                    signal.set()
                    worker.join(2)

    def test_identical_prompt_and_reply_preserve_distinct_rids(self):
        rid1 = "2222000000000001"
        rid2 = "2222000000000002"
        first = transcripts.upsert_turns(
            self.base, chat_id="c",
            turns=[{"rid": rid1, "user_text": "ping", "assistant_text": "pong"}],
        )
        second = transcripts.upsert_turns(
            self.base, chat_id="c",
            turns=[{"rid": rid2, "user_text": "ping", "assistant_text": "pong"}],
        )
        dup = transcripts.upsert_turns(
            self.base, chat_id="c",
            turns=[{"rid": rid2, "user_text": "ping", "assistant_text": "pong"}],
        )
        self.assertEqual(first["inserted"], 1)
        self.assertEqual(second["inserted"], 1)
        self.assertEqual(dup["inserted"], 0)
        with closing(sqlite3.connect(self.base / "chat_transcripts.sqlite3")) as conn:
            rids = [r[0] for r in conn.execute("SELECT rid FROM chat_turns WHERE chat_id='c' ORDER BY id")]
        self.assertEqual(rids, [rid1, rid2])

    def test_targeted_retry_collects_native_rid_virtual_turn(self):
        import asyncio

        rid = "3333000000000001"
        fake_turns = [{"rid": rid, "user_text": "ping", "assistant_text": "pong", "turn_status": "settled"}]

        async def fake_wait(*_args, **_kwargs):
            return list(fake_turns), "Title"

        with patch.object(host_chat_sync, "wait_for_turns", side_effect=fake_wait):
            turns, title, found = asyncio.run(
                host_chat_sync._collect_turns_from_tab(
                    None, self.base, set(), "c", 9999999999.0,
                    targeted=True, cards=(f"turn:{rid}",), target_ids=(rid,),
                )
            )
        self.assertEqual(title, "Title")
        self.assertFalse(found)
        self.assertEqual(len(turns), 1)
        self.assertEqual(turns[0]["rid"], rid)

    def test_targeted_retry_collects_multiple_rids_same_prompt(self):
        import asyncio

        rid1, rid2 = "3333000000000002", "3333000000000003"
        fake_turns = [
            {"rid": rid1, "user_text": "ping", "assistant_text": "r1", "turn_status": "settled"},
            {"rid": rid2, "user_text": "ping", "assistant_text": "r2", "turn_status": "settled"},
        ]

        async def fake_wait(*_args, **_kwargs):
            return [dict(t) for t in fake_turns], "Title"

        with patch.object(host_chat_sync, "wait_for_turns", side_effect=fake_wait):
            turns, _, _ = asyncio.run(
                host_chat_sync._collect_turns_from_tab(
                    None, self.base, set(), "c", 9999999999.0,
                    targeted=True, cards=(f"turn:{rid2}", f"turn:{rid1}"), target_ids=(rid2, rid1),
                )
            )
        self.assertEqual([t["rid"] for t in turns], [rid1, rid2])

    def test_rid_turn_attachments_match_saved_media(self):
        import asyncio

        rid = "4444000000000001"
        rel_path = transcripts.save_chat_media_bytes(self.base, b"\x89PNG\r\n\x1a\n", ext="png")
        turn = {
            "rid": rid,
            "user_text": "ping",
            "assistant_text": "pong",
            "raw_media": [{"role": "assistant", "url": "https://example.com/a.png"}],
            "media": [{"role": "assistant", "kind": "image", "path": rel_path, "name": "img1.png"}],
        }
        transcripts.upsert_turns(self.base, chat_id="c", turns=[turn])
        missing = asyncio.run(
            host_chat_sync._save_attachments(
                self.base, "c", "Title", [turn], None, True, 9223, "https://gemini.google.com/app/c",
                9999999999.0, {},
            )
        )
        self.assertEqual(missing.get(f"turn:{rid}", ""), "")

    def test_hidden_ops_actions_excluded_from_card_id_alignment(self):
        from gemini_bridge.gembridge_ext import host_chat_grouping

        cid = "hidden_chat"
        rid = "5555000000000001"
        with closing(sqlite3.connect(self.base / "control.sqlite3")) as conn:
            conn.executescript("""
                DROP TABLE activity;
                CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT, action TEXT);
            """)
            conn.executemany(
                "INSERT INTO activity VALUES (?,?,?,?,?)",
                [
                    (10, cid, rid, "check files", "policy.save"),
                    (11, cid, rid, "check files", "policy.update"),
                    (12, cid, rid, "check files", "read_file"),
                ],
            )
            conn.commit()
            self.assertEqual(hub_chat_ops._recent_chat_groups(conn, cid), {"ops_12"})
        self.assertEqual(scheduler._target(self.base, cid, "", rid), ("ops_12", rid))
        turns = [{"rid": rid, "user_text": "check files", "assistant_text": "done"}]
        host_chat_grouping.assign_turn_ownership_and_batches(self.base, cid, turns)
        self.assertEqual(turns[0]["task_group_id"], "ops_12")

    def test_wait_reason_blocks_on_active_tool_calls_and_ambiguous_generation(self):
        with closing(sqlite3.connect(self.base / "control.sqlite3")) as conn:
            conn.executescript("""
                DROP TABLE active_tool_calls;
                CREATE TABLE active_tool_calls(observed_chat_id TEXT, chat_path TEXT, turn_id TEXT);
                INSERT INTO active_tool_calls VALUES ('c', '/u/0/app/c', 'A');
            """)
            conn.commit()
        self.enqueue("ops_1")
        self.assertEqual(scheduler.run_due_once(self.base), 0)
        st = self.state("ops_1")
        self.assertEqual((st["status"], st["reason"]), ("waiting", "tool_running"))

        # Clearing active_tool_calls still waits when snapshot is generating without a confirmed later turn.
        with closing(sqlite3.connect(self.base / "control.sqlite3")) as conn:
            conn.execute("DELETE FROM active_tool_calls")
            conn.commit()
        self.snapshot.return_value = {"turnId": "", "isGenerating": True}
        self.assertEqual(scheduler.run_due_once(self.base, now=st["next_attempt_at"]), 0)
        st2 = self.state("ops_1")
        self.assertEqual((st2["status"], st2["reason"]), ("waiting", "generating"))

        # Once idle, collection proceeds normally.
        self.snapshot.return_value = {"turnId": "A", "isGenerating": False}
        self.collect.side_effect = lambda *_: self.write("ops_1", "A")
        self.assertEqual(scheduler.run_due_once(self.base, now=st2["next_attempt_at"]), 1)
        self.assertEqual(self.state("ops_1")["status"], "done")

class CardSyncCollectTimeoutTests(unittest.TestCase):
    def test_collect_outer_timeout_routes_to_retry(self):
        import asyncio

        self.assertEqual(scheduler._COLLECT_TIMEOUT_SEC, 80.0)
        self.assertEqual(scheduler._COLLECT_LOAD_OLDER_TIMEOUT_SEC, 255.0)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                conn.executescript("""
                    CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT);
                    CREATE TABLE active_tool_calls(turn_id TEXT);
                    INSERT INTO activity VALUES (1,'c','A','a');
                """)

            async def _hang(*_a, **_kw):
                await asyncio.sleep(5.0)

            with patch.object(scheduler, "_wake"), \
                 patch.object(gemini_client_state, "get_chat_snapshot", return_value=None), \
                 patch.object(host_chat_sync, "_HOST_CHAT_SYNC_HOOK", None), \
                 patch.object(host_chat_sync, "sync_host_chat_once", side_effect=_hang), \
                 patch.object(scheduler, "_COLLECT_TIMEOUT_SEC", 0.05):
                scheduler.enqueue_card_sync(base, chat_id="c", card_id="ops_1")
                now = transcripts.get_card_sync_state(base, "c", "ops_1")["next_attempt_at"]
                self.assertEqual(scheduler.run_due_once(base, now=now), 1)
            st = transcripts.get_card_sync_state(base, "c", "ops_1")
            self.assertEqual(st["status"], "retrying")
            self.assertEqual(st["reason"], "TimeoutError")
