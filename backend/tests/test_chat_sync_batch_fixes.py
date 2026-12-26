"""Regression tests for Batch A/B review fixes (P1-01..P1-07, P2-01..P2-09)."""
from __future__ import annotations

import asyncio
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from gemini_bridge.control_store import Store
from gemini_bridge.gembridge_ext import (
    chat_dom_extract,
    chat_sync_scheduler as scheduler,
    chat_sync_store as store,
    chat_transcripts as transcripts,
    gemini_chat_probe as probe,
    gemini_client_state as client_state,
    host_chat_sync,
    hub_chat_ops,
)
from gemini_bridge.gembridge_ext.multi_engine.config import save_multi_engine_config
from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


class ChatSyncBatchFixesTests(unittest.TestCase):
    def setUp(self) -> None:
        probe.clear_cached_gemini_chat()
        self.addCleanup(probe.clear_cached_gemini_chat)

    def test_p1_01_load_older_backfill_preserves_latest_window_and_pending_binding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_ts_order"
            transcripts.upsert_turns(
                base,
                chat_id=cid,
                turns=[
                    {"user_text": "t10", "assistant_text": "a10", "task_group_id": "ops_10", "created_ts": 100.0},
                    {"user_text": "t50", "assistant_text": "a50", "task_group_id": "ops_50", "created_ts": 200.0},
                    {"user_text": "p1", "assistant_text": "ap1", "created_ts": 210.0},
                    {"user_text": "p2", "assistant_text": "ap2", "created_ts": 220.0},
                ],
            )
            latest_before = transcripts.get_latest_hash(base, cid)
            backfill = [
                {"user_text": f"old_{i}", "assistant_text": f"aold_{i}", "task_group_id": "ops_10"}
                for i in range(12)
            ]
            host_chat_sync._stamp_older_timestamps(base, cid, backfill)
            transcripts.upsert_turns(base, chat_id=cid, turns=backfill)

            self.assertEqual(transcripts.get_latest_hash(base, cid), latest_before)
            recent = transcripts.recent_turn_hashes(base, cid)
            self.assertIn(transcripts.compute_turn_hash("p2", "ap2", already_redacted=True), recent)
            self.assertIn(transcripts.compute_turn_hash("t50", "a50", already_redacted=True), recent)

            floor, pending = transcripts.pending_turns(base, cid)
            self.assertEqual(floor, 50)
            self.assertEqual([r["user_text"] for r in pending], ["p1", "p2"])

            transcripts.upsert_turns(
                base,
                chat_id=cid,
                turns=[
                    {
                        "user_text": "t80",
                        "assistant_text": "a80",
                        "task_group_id": "ops_80",
                        "created_ts": 250.0,
                        "bind_pending": True,
                    }
                ],
            )
            bound = [t["user_text"] for t in transcripts.list_turns_for_card(base, task_group_id="ops_80", chat_id=cid)]
            self.assertEqual(bound, ["p1", "p2", "t80"])

            # Clamping between two closely spaced cards keeps backfilled timestamps inside (100.0, 100.002).
            transcripts.upsert_turns(
                base,
                chat_id=cid,
                turns=[{"user_text": "t20", "assistant_text": "a20", "task_group_id": "ops_20", "created_ts": 100.002}],
            )
            tight = [
                {"user_text": f"mid_{i}", "assistant_text": f"amid_{i}", "task_group_id": "ops_20"}
                for i in range(5)
            ]
            host_chat_sync._stamp_older_timestamps(base, cid, tight)
            stamped = [t["created_ts"] for t in tight]
            self.assertTrue(all(100.0 < ts < 100.002 for ts in stamped))
            self.assertEqual(stamped, sorted(stamped))

            # R2 P1-01: targeted catch-up of a completely missing older card (ops_5) must not swallow latest pending.
            base2 = Path(tmp).resolve() / "missing_old"
            base2.mkdir()
            t5 = probe.compute_turn_id(cid, "tool_5")
            t20 = probe.compute_turn_id(cid, "tool_20")
            with closing(sqlite3.connect(base2 / "control.sqlite3")) as conn:
                conn.executescript("""
                    CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT, action TEXT);
                    CREATE TABLE active_tool_calls(turn_id TEXT);
                """)
                conn.executemany(
                    "INSERT INTO activity VALUES (?,?,?,?,?)",
                    [(5, cid, t5, "tool_5", "read_file"), (20, cid, t20, "tool_20", "read_file")],
                )
                conn.commit()
            transcripts.upsert_turns(
                base2,
                chat_id=cid,
                turns=[
                    {"user_text": "tool_20", "assistant_text": "a20", "task_group_id": "ops_20", "turn_id": t20, "created_ts": 200.0},
                    {"user_text": "tail_1", "assistant_text": "at1", "created_ts": 210.0},
                    {"user_text": "tail_2", "assistant_text": "at2", "created_ts": 220.0},
                ],
            )
            latest_tail = transcripts.get_latest_hash(base2, cid)
            older_dom = [
                {"user_text": "chat_before_5", "assistant_text": "acb5"},
                {"user_text": "tool_5", "assistant_text": "a5"},
            ]
            host_chat_sync._assign_turn_groups(base2, cid, older_dom, targeted=True)
            self.assertTrue(all(not t.get("bind_pending") for t in older_dom))
            host_chat_sync._stamp_older_timestamps(base2, cid, older_dom)
            self.assertTrue(all(t["created_ts"] < 200.0 for t in older_dom))
            transcripts.upsert_turns(base2, chat_id=cid, turns=older_dom)
            self.assertEqual(transcripts.get_latest_hash(base2, cid), latest_tail)
            floor2, pending2 = transcripts.pending_turns(base2, cid)
            self.assertEqual(floor2, 20)
            self.assertEqual([r["user_text"] for r in pending2], ["tail_1", "tail_2"])
            self.assertEqual(
                [t["user_text"] for t in transcripts.list_turns_for_card(base2, task_group_id="ops_5", chat_id=cid)],
                ["chat_before_5", "tool_5"],
            )

    def test_r3_p1_01_targeted_old_card_does_not_borrow_same_text_latest_pending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_pending_same_text"
            t5 = probe.compute_turn_id(cid, "tool_5")
            t20 = probe.compute_turn_id(cid, "tool_20")
            ep_tail = f"{probe.compute_turn_id(cid, '继续')}@tail1"
            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                conn.executescript("""
                    CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT, action TEXT);
                    CREATE TABLE active_tool_calls(turn_id TEXT);
                """)
                conn.executemany(
                    "INSERT INTO activity VALUES (?,?,?,?,?)",
                    [(5, cid, t5, "tool_5", "read_file"), (20, cid, t20, "tool_20", "read_file")],
                )
                conn.commit()
            transcripts.upsert_turns(
                base,
                chat_id=cid,
                turns=[
                    {"user_text": "tool_20", "assistant_text": "a20", "task_group_id": "ops_20", "turn_id": t20, "created_ts": 200.0},
                    {"user_text": "继续", "assistant_text": "好的", "turn_id": ep_tail, "created_ts": 210.0},
                ],
            )
            with closing(sqlite3.connect(base / "chat_transcripts.sqlite3")) as conn:
                conn.row_factory = sqlite3.Row
                before_pending = dict(conn.execute(
                    "SELECT turn_hash, task_group_id, turn_id, created_ts FROM chat_turns WHERE chat_id=? AND task_group_id=''",
                    (cid,),
                ).fetchone())

            older_dom = [
                {"user_text": "继续", "assistant_text": "好的"},
                {"user_text": "tool_5", "assistant_text": "a5"},
            ]
            host_chat_sync._assign_turn_groups(base, cid, older_dom, targeted=True)
            self.assertNotIn("_recorded_hash", older_dom[0])
            host_chat_sync._stamp_older_timestamps(base, cid, older_dom)
            transcripts.upsert_turns(base, chat_id=cid, turns=older_dom)

            with closing(sqlite3.connect(base / "chat_transcripts.sqlite3")) as conn:
                conn.row_factory = sqlite3.Row
                after_pending = dict(conn.execute(
                    "SELECT turn_hash, task_group_id, turn_id, created_ts FROM chat_turns WHERE chat_id=? AND turn_hash=?",
                    (cid, before_pending["turn_hash"]),
                ).fetchone())
            self.assertEqual(after_pending, before_pending)
            ops5_turns = transcripts.list_turns_for_card(base, task_group_id="ops_5", chat_id=cid)
            self.assertEqual([t["user_text"] for t in ops5_turns], ["继续", "tool_5"])
            self.assertNotEqual(ops5_turns[0]["turn_hash"], before_pending["turn_hash"])
            self.assertLess(ops5_turns[0]["created_ts"], 200.0)

    def test_p1_02_load_older_skips_recorded_batches_across_multiple_clicks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_6batches"
            url = f"https://gemini.google.com/u/0/app/{cid}"
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            t_last = probe.compute_turn_id(cid, "tool_end")
            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                conn.executescript("""
                    CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT, action TEXT);
                    CREATE TABLE active_tool_calls(turn_id TEXT);
                """)
                conn.execute("INSERT INTO activity VALUES (20,?,?,?,?)", (cid, t_last, "tool_end", "read_file"))
                conn.commit()
            transcripts.upsert_turns(
                base,
                chat_id=cid,
                turns=[{"user_text": "tool_end", "assistant_text": "done", "task_group_id": "ops_20", "turn_id": t_last}],
            )
            store.set_card_has_more_history(base, cid, "ops_20", True)

            def make_snap(start_idx: int, *, at_top: bool) -> dict:
                turns = [
                    {"user_text": f"b_{i}", "assistant_text": f"ab_{i}", "has_feedback": True, "responseIndex": idx}
                    for idx, i in enumerate(range(start_idx, 6))
                ] + [{"user_text": "tool_end", "assistant_text": "done", "has_feedback": True, "responseIndex": 6 - start_idx}]
                return {"url": url, "title": "MultiBatch", "turns": turns, "at_top": at_top}

            scroll_ok = {"scrolled": True, "atTop": False, "beforeTop": 500, "scrollTop": 0, "scrollHeight": 1500}
            # Click 1: collects b_5, b_4, b_3 (3 new batches), still has more history.
            sess1 = AsyncMock()
            sess1.eval.side_effect = [
                make_snap(6, at_top=False),
                scroll_ok, make_snap(5, at_top=False),
                scroll_ok, make_snap(4, at_top=False),
                scroll_ok, make_snap(3, at_top=False),
            ]
            # Click 2: starts from fresh tab, skips recorded b_5..b_3, loads b_2..b_1 and hits real top.
            sess2 = AsyncMock()
            sess2.eval.side_effect = [
                make_snap(6, at_top=False),
                scroll_ok, make_snap(5, at_top=False),
                scroll_ok, make_snap(4, at_top=False),
                scroll_ok, make_snap(3, at_top=False),
                scroll_ok, make_snap(2, at_top=False),
                scroll_ok, make_snap(1, at_top=False),
                {"scrolled": False, "atTop": True},
            ]
            sessions = iter([sess1, sess2])
            with (
                patch.object(scheduler, "_wake"),
                patch.object(host_chat_sync, "create_tab", AsyncMock(return_value={"id": "tab", "webSocketDebuggerUrl": "ws"})),
                patch.object(host_chat_sync, "close_tab", AsyncMock()),
                patch.object(host_chat_sync, "CdpSession", side_effect=lambda *_: next(sessions)),
                patch.object(host_chat_sync, "_trigger_chat_summary_async"),
            ):
                scheduler.enqueue_card_sync(base, chat_id=cid, card_id="ops_20", manual=True, load_older=True)
                self.assertEqual(scheduler.run_due_once(base), 1)
                st1 = transcripts.get_card_sync_state(base, cid, "ops_20")
                self.assertEqual((st1["status"], st1["has_more_history"]), ("done", 1))
                self.assertEqual(
                    [t["user_text"] for t in transcripts.list_turns_for_card(base, task_group_id="ops_20", chat_id=cid)],
                    ["b_3", "b_4", "b_5", "tool_end"],
                )

                scheduler.enqueue_card_sync(base, chat_id=cid, card_id="ops_20", manual=True, load_older=True)
                self.assertEqual(scheduler.run_due_once(base), 1)
                st2 = transcripts.get_card_sync_state(base, cid, "ops_20")
                self.assertEqual((st2["status"], st2["has_more_history"]), ("done", 0))
                self.assertEqual(
                    [t["user_text"] for t in transcripts.list_turns_for_card(base, task_group_id="ops_20", chat_id=cid)],
                    ["b_1", "b_2", "b_3", "b_4", "b_5", "tool_end"],
                )

    def test_r2_p1_03_load_older_exceeds_24_batches_dynamically(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base_long = Path(tmp).resolve()
            cid = "chat_28batches"
            url = f"https://gemini.google.com/u/0/app/{cid}"
            t_last = probe.compute_turn_id(cid, "tool_end")
            scroll_ok = {"scrolled": True, "atTop": False, "beforeTop": 500, "scrollTop": 0, "scrollHeight": 1500}
            save_multi_engine_config(base_long, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            with closing(sqlite3.connect(base_long / "control.sqlite3")) as conn:
                conn.executescript("""
                    CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT, action TEXT);
                    CREATE TABLE active_tool_calls(turn_id TEXT);
                """)
                conn.execute("INSERT INTO activity VALUES (20,?,?,?,?)", (cid, t_last, "tool_end", "read_file"))
                conn.commit()
            transcripts.upsert_turns(
                base_long,
                chat_id=cid,
                turns=[
                    {"user_text": f"hist_{i}", "assistant_text": f"ah_{i}", "task_group_id": "ops_20", "created_ts": 100.0 + i}
                    for i in range(4, 30)
                ] + [{"user_text": "tool_end", "assistant_text": "done", "task_group_id": "ops_20", "turn_id": t_last, "created_ts": 200.0}],
            )
            store.set_card_has_more_history(base_long, cid, "ops_20", True)
            step = {"start": 30}

            async def long_eval(expr: str, **_kwargs):
                if "scrollTop = 0" in expr:
                    if step["start"] <= 1:
                        return {"scrolled": False, "atTop": True}
                    step["start"] -= 1
                    return scroll_ok
                turns = [
                    {"user_text": f"hist_{i}", "assistant_text": f"ah_{i}", "has_feedback": True, "responseIndex": idx}
                    for idx, i in enumerate(range(step["start"], 30))
                ] + [{"user_text": "tool_end", "assistant_text": "done", "has_feedback": True, "responseIndex": 30 - step["start"]}]
                return {"url": url, "title": "Long28", "turns": turns, "at_top": False}

            sess_long = AsyncMock()
            sess_long.eval.side_effect = long_eval
            with (
                patch.object(scheduler, "_wake"),
                patch.object(host_chat_sync, "create_tab", AsyncMock(return_value={"id": "tabL", "webSocketDebuggerUrl": "wsL"})),
                patch.object(host_chat_sync, "close_tab", AsyncMock()),
                patch.object(host_chat_sync, "CdpSession", return_value=sess_long),
                patch.object(host_chat_sync, "_trigger_chat_summary_async"),
            ):
                scheduler.enqueue_card_sync(base_long, chat_id=cid, card_id="ops_20", manual=True, load_older=True)
                self.assertEqual(scheduler.run_due_once(base_long), 1)
            stored_texts = [t["user_text"] for t in transcripts.list_turns_for_card(base_long, task_group_id="ops_20", chat_id=cid)]
            self.assertEqual(stored_texts[:3], ["hist_1", "hist_2", "hist_3"])

    def test_p1_03_stale_generating_snapshot_expires_after_chat_switch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            t0 = time.time()
            old_snap = client_state.publish_observation("c_old", turn_prompt="old_q", is_generating=True, observed_at=t0)
            client_state.publish_observation("c_new", turn_prompt="new_q", observed_at=t0 + 1.0)
            store.queue_card(base, "c_old", f"turn:{old_snap['turnId']}", old_snap["turnId"], settled=True)

            with patch.object(scheduler, "_collect", return_value={"ok": True}) as mock_collect:
                self.assertEqual(scheduler.run_due_once(base, now=t0 + 5.0), 0)
                st_wait = transcripts.get_card_sync_state(base, "c_old", f"turn:{old_snap['turnId']}")
                self.assertEqual((st_wait["status"], st_wait["reason"]), ("waiting", "generating"))
                mock_collect.assert_not_called()

                # On the 30s fallback wakeup (age=35s > 20s freshness window), stale generating flag expires.
                self.assertEqual(scheduler.run_due_once(base, now=st_wait["next_attempt_at"]), 1)
                mock_collect.assert_called_once()

    def test_p1_04_and_p2_01_turn_transitions_avoid_split_and_fake_epoch_and_emit_prompt_switch(self) -> None:
        events: list[dict] = []
        self.addCleanup(client_state.subscribe_state_events(events.append))

        # 1. Forward P1-04 + P2-01: prompt changes with seq=None -> emits A, next frame (B, 11) keeps same B epoch.
        a = client_state.publish_observation("c1", turn_prompt="A", dom_turn_seq=10, tab_instance_id="t1")
        b1 = client_state.publish_observation("c1", turn_prompt="B")
        self.assertNotEqual(b1["turnId"], a["turnId"])
        self.assertEqual([e["turnId"] for e in events], [a["turnId"]])

        b2 = client_state.publish_observation("c1", turn_prompt="B", dom_turn_seq=11, tab_instance_id="t1")
        self.assertEqual(b2["turnId"], b1["turnId"])
        self.assertEqual(len(events), 1)

        # Next genuine seq advance with repeated prompt splits properly.
        b3 = client_state.publish_observation("c1", turn_prompt="B", dom_turn_seq=12, tab_instance_id="t1")
        self.assertNotEqual(b3["turnId"], b2["turnId"])
        self.assertEqual([e["turnId"] for e in events], [a["turnId"], b2["turnId"]])

        # 2. Reverse P1-04: seq advances before prompt arrives -> no fake epoch using old prompt.
        events.clear()
        empty_adv = client_state.publish_observation("c1", dom_turn_seq=13, tab_instance_id="t1")
        self.assertEqual(empty_adv["turnId"], "")
        self.assertEqual(empty_adv["turnPrompt"], "")
        self.assertEqual([e["turnId"] for e in events], [b3["turnId"]])

        c_turn = client_state.publish_observation("c1", turn_prompt="C", dom_turn_seq=13, tab_instance_id="t1")
        self.assertTrue(c_turn["turnId"].startswith(f"{probe.compute_turn_id('c1', 'C')}@"))
        self.assertEqual(len(events), 1)

        # 3. Pure prompt change with unchanged seq emits previous turn settled,
        # and subsequent seq bump (A/10 -> B/10 -> B/11) confirms B without splitting epoch (R2 P1-04).
        d_turn = client_state.publish_observation("c1", turn_prompt="D", dom_turn_seq=13, tab_instance_id="t1")
        self.assertNotEqual(d_turn["turnId"], c_turn["turnId"])
        self.assertEqual([e["turnId"] for e in events], [b3["turnId"], c_turn["turnId"]])

        d_confirmed = client_state.publish_observation("c1", turn_prompt="D", dom_turn_seq=14, tab_instance_id="t1")
        self.assertEqual(d_confirmed["turnId"], d_turn["turnId"])
        self.assertEqual(len(events), 2)

        d_repeat = client_state.publish_observation("c1", turn_prompt="D", dom_turn_seq=15, tab_instance_id="t1")
        self.assertNotEqual(d_repeat["turnId"], d_confirmed["turnId"])
        self.assertEqual([e["turnId"] for e in events], [b3["turnId"], c_turn["turnId"], d_confirmed["turnId"]])

    def test_r3_p2_01_seq_pending_confirm_clears_on_settle_rewind_and_tab_change(self) -> None:
        # 1. After A/10 -> B/10 settles (>1.5s), a subsequent B/11 must mint a new epoch.
        client_state.publish_observation("c_life", turn_prompt="A", dom_turn_seq=10, tab_instance_id="t1", now=0.0)
        b_start = client_state.publish_observation(
            "c_life", turn_prompt="B", is_generating=True, dom_turn_seq=10, tab_instance_id="t1", now=0.1,
        )
        client_state.publish_observation("c_life", turn_prompt="B", dom_turn_seq=10, tab_instance_id="t1", now=1.0)
        client_state.publish_observation("c_life", turn_prompt="B", dom_turn_seq=10, tab_instance_id="t1", now=2.6)
        b_next = client_state.publish_observation("c_life", turn_prompt="B", dom_turn_seq=11, tab_instance_id="t1", now=3.0)
        self.assertNotEqual(b_next["turnId"], b_start["turnId"])

        # 2. Sequence rewind clears pending confirmation so a later increment splits properly.
        client_state.publish_observation("c_rew", turn_prompt="A", dom_turn_seq=10, tab_instance_id="t1", now=10.0)
        b_rew = client_state.publish_observation("c_rew", turn_prompt="B", dom_turn_seq=10, tab_instance_id="t1", now=10.1)
        client_state.publish_observation("c_rew", turn_prompt="B", dom_turn_seq=5, tab_instance_id="t1", now=10.2)
        b_after_rew = client_state.publish_observation("c_rew", turn_prompt="B", dom_turn_seq=6, tab_instance_id="t1", now=10.3)
        self.assertNotEqual(b_after_rew["turnId"], b_rew["turnId"])

        # 3. Tab change clears pending confirmation.
        client_state.publish_observation("c_tab", turn_prompt="A", dom_turn_seq=10, tab_instance_id="t1", now=20.0)
        b_tab = client_state.publish_observation("c_tab", turn_prompt="B", dom_turn_seq=10, tab_instance_id="t1", now=20.1)
        client_state.publish_observation("c_tab", turn_prompt="B", dom_turn_seq=10, tab_instance_id="t2", now=20.2)
        b_tab_next = client_state.publish_observation("c_tab", turn_prompt="B", dom_turn_seq=11, tab_instance_id="t2", now=20.3)
        self.assertNotEqual(b_tab_next["turnId"], b_tab["turnId"])

    def test_p1_05_targeted_restore_keeps_epoch_hash_beyond_10_and_avoids_repeat_misbind(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_epoch_dedup"
            t10 = probe.compute_turn_id(cid, "tool_10")
            t50 = probe.compute_turn_id(cid, "tool_50")
            ep_old = f"{probe.compute_turn_id(cid, '继续')}@ep1"
            ep_new = f"{probe.compute_turn_id(cid, '继续')}@ep2"
            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                conn.executescript("""
                    CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT, action TEXT);
                    CREATE TABLE active_tool_calls(turn_id TEXT);
                """)
                conn.executemany(
                    "INSERT INTO activity VALUES (?,?,?,?,?)",
                    [(10, cid, t10, "tool_10", "read_file"), (50, cid, t50, "tool_50", "read_file")],
                )
                conn.commit()

            seed = [
                {"user_text": "继续", "assistant_text": "好的", "task_group_id": "ops_10", "turn_id": ep_old, "created_ts": 100.0},
                {"user_text": "tool_10", "assistant_text": "res_10", "task_group_id": "ops_10", "turn_id": t10, "created_ts": 101.0},
            ] + [
                {"user_text": f"pad_{i}", "assistant_text": f"apad_{i}", "task_group_id": "ops_50", "created_ts": 110.0 + i}
                for i in range(12)
            ] + [
                {"user_text": "继续", "assistant_text": "好的", "task_group_id": "ops_50", "turn_id": ep_new, "created_ts": 130.0},
                {"user_text": "tool_50", "assistant_text": "res_50", "task_group_id": "ops_50", "turn_id": t50, "created_ts": 131.0},
            ]
            transcripts.upsert_turns(base, chat_id=cid, turns=seed)

            dom = [
                {"user_text": "继续", "assistant_text": "好的"},
                {"user_text": "tool_10", "assistant_text": "res_10"},
                {"user_text": "继续", "assistant_text": "好的"},
                {"user_text": "tool_50", "assistant_text": "res_50"},
            ]
            host_chat_sync._assign_turn_groups(base, cid, dom, targeted=True)
            self.assertEqual([d["task_group_id"] for d in dom], ["ops_10", "ops_10", "ops_50", "ops_50"])
            self.assertEqual(dom[0]["turn_id"], ep_old)
            self.assertEqual(dom[2]["turn_id"], ep_new)
            res = transcripts.upsert_turns(base, chat_id=cid, turns=dom)
            self.assertEqual(res["inserted"], 0)

            # A brand-new repeat turn right before ops_50 (without ops_10 in DOM) must not be stolen by ops_10.
            base2 = Path(tmp).resolve() / "fresh"
            base2.mkdir()
            with closing(sqlite3.connect(base2 / "control.sqlite3")) as conn:
                conn.executescript("""
                    CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT, action TEXT);
                    CREATE TABLE active_tool_calls(turn_id TEXT);
                """)
                conn.executemany(
                    "INSERT INTO activity VALUES (?,?,?,?,?)",
                    [(10, cid, t10, "tool_10", "read_file"), (50, cid, t50, "tool_50", "read_file")],
                )
                conn.commit()
            transcripts.upsert_turns(
                base2,
                chat_id=cid,
                turns=[
                    {"user_text": "继续", "assistant_text": "好的", "task_group_id": "ops_10", "turn_id": ep_old, "created_ts": 100.0},
                    {"user_text": "tool_10", "assistant_text": "res_10", "task_group_id": "ops_10", "turn_id": t10, "created_ts": 101.0},
                ],
            )
            slice_50 = [
                {"user_text": "继续", "assistant_text": "好的"},
                {"user_text": "tool_50", "assistant_text": "res_50"},
            ]
            host_chat_sync._assign_turn_groups(base2, cid, slice_50, targeted=True)
            self.assertEqual([d["task_group_id"] for d in slice_50], ["ops_50", "ops_50"])
            # R2 P1-02: persisting duplicate content into ops_50 must keep both ops_10 and ops_50 intact.
            res50 = transcripts.upsert_turns(base2, chat_id=cid, turns=slice_50)
            self.assertEqual(res50["inserted"], 2)
            self.assertEqual(
                [t["user_text"] for t in transcripts.list_turns_for_card(base2, task_group_id="ops_10", chat_id=cid)],
                ["继续", "tool_10"],
            )
            self.assertEqual(
                [t["user_text"] for t in transcripts.list_turns_for_card(base2, task_group_id="ops_50", chat_id=cid)],
                ["继续", "tool_50"],
            )

    def test_r3_p1_02_duplicate_content_cards_isolate_storage_hash_and_attachments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_dup_media"
            img_10 = transcripts.save_chat_media_bytes(base, b"\x89PNG\r\n\x1a\nimg10", ext="png")
            file_50 = transcripts.save_chat_file_bytes(base, b"<html>card50</html>", "html")

            t10 = {
                "user_text": "相同正文", "assistant_text": "相同回复", "task_group_id": "ops_10",
                "created_ts": 100.0, "has_canvas": True,
                "media": [{"role": "assistant", "path": img_10, "alt": "img10"}],
            }
            transcripts.upsert_turns(base, chat_id=cid, turns=[t10])
            t50 = {
                "user_text": "相同正文", "assistant_text": "相同回复", "task_group_id": "ops_50",
                "created_ts": 200.0, "has_canvas": True,
                "media": [{"role": "assistant", "kind": "file", "path": file_50, "alt": "c50.html"}],
            }
            transcripts.upsert_turns(base, chat_id=cid, turns=[t50])

            self.assertTrue(t10.get("_storage_hash"))
            self.assertTrue(t50.get("_storage_hash"))
            self.assertNotEqual(t10["_storage_hash"], t50["_storage_hash"])

            with patch.object(host_chat_sync, "materialize_canvas_files", AsyncMock()):
                miss_10 = asyncio.run(host_chat_sync._save_attachments(
                    base, cid, "Title", [t10], None, False, 9223, f"https://gemini.google.com/u/0/app/{cid}", 9e12, {},
                ))
                miss_50 = asyncio.run(host_chat_sync._save_attachments(
                    base, cid, "Title", [t50], None, False, 9223, f"https://gemini.google.com/u/0/app/{cid}", 9e12, {},
                ))
            self.assertEqual(miss_10["ops_10"], f"canvas:{t10['_storage_hash'][:12]}")
            self.assertEqual(miss_50["ops_50"], "")
            rows_10 = transcripts.list_turns_for_card(base, task_group_id="ops_10", chat_id=cid)
            rows_50 = transcripts.list_turns_for_card(base, task_group_id="ops_50", chat_id=cid)
            self.assertEqual([m["path"] for m in rows_10[0]["media"]], [img_10])
            self.assertEqual([m["path"] for m in rows_50[0]["media"]], [file_50])

    def test_p1_06_approvals_resolve_session_chat_id_and_never_shift_turn_card_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cstore = Store(base / "control.sqlite3", persistent_pool=False)
            self.addCleanup(cstore.close)
            cstore.sync_links("inst1", {"conn1": "Gemini Desktop"})
            ticket = cstore.chat_ticket("inst1", "conn1", "/u/0/app/chat_approv")
            client_state.publish_observation("chat_other_fg", turn_prompt="foreground", is_generating=True)

            with cstore.tx() as db:
                aid = cstore.enqueue(
                    db, "inst1", "conn1", "proj1", "run_command", ["."], "run test", "",
                    {"command": "echo hi"}, {"permissions": ["command"], "session": {"token": ticket["sessionToken"], "path": "/u/0/app/chat_approv"}},
                    0,
                )
            cstore.decide(aid, "allow_once", instance="inst1")
            with cstore.read_snapshot() as db:
                rows = db.execute("SELECT status, chat_id, turn_id FROM activity WHERE aid=? ORDER BY seq", (aid,)).fetchall()
            self.assertEqual([(r["status"], r["chat_id"], r["turn_id"]) for r in rows], [
                ("pending", "chat_approv", None),
                ("approved", "chat_approv", None),
            ])

            # Grouping: approval without turnId must not merge into a tagged turn or shift ops_101 to ops_100.
            t1 = probe.compute_turn_id("chat_a", "run build")
            activity = [
                {
                    "id": "100", "action": "run_command", "status": "pending",
                    "createdAt": _iso(1000.0), "projectId": "p1", "connectionId": "c1",
                    "chatId": "", "turnId": "", "summary": "pending",
                },
                {
                    "id": "101", "action": "run_command", "status": "succeeded",
                    "createdAt": _iso(1005.0), "projectId": "p1", "connectionId": "c1",
                    "chatId": "chat_a", "turnId": t1, "turnPrompt": "run build", "summary": "ok",
                },
                {
                    "id": "102", "action": "run_command", "status": "approved",
                    "createdAt": _iso(1010.0), "projectId": "p1", "connectionId": "c1",
                    "chatId": "chat_a", "turnId": "", "summary": "approved",
                },
            ]
            cards = build_ops_groups([], activity)["items"]
            turn_cards = [c for c in cards if c["turnId"] == t1]
            self.assertEqual(len(turn_cards), 1)
            self.assertEqual(turn_cards[0]["id"], "ops_101")
            self.assertEqual([s["id"] for s in turn_cards[0]["steps"]], ["101"])

    def test_p1_07_load_older_timeout_never_forces_at_top_when_dom_says_false(self) -> None:
        cid = "chat_slow"
        url = f"https://gemini.google.com/u/0/app/{cid}"
        initial = [{"user_text": "q1", "assistant_text": "a1", "has_feedback": True, "responseIndex": 0}]

        async def run_case(dom_at_top: bool, deadline_offset: float) -> dict:
            async def fake_eval(expr: str, **_kwargs):
                if "scrollTop = 0" in expr:
                    return {"scrolled": True, "atTop": False}
                return {"url": url, "title": "Slow", "turns": initial, "at_top": dom_at_top}

            sess = AsyncMock()
            sess.eval.side_effect = fake_eval
            meta: dict = {}
            loop = asyncio.get_running_loop()
            await chat_dom_extract.load_older_batches(
                sess, cid, initial, loop.time() + deadline_offset, max_batches=1, meta=meta,
            )
            return meta

        with patch.object(chat_dom_extract, "_OLDER_BATCH_WAIT_SEC", 0.06):
            slow_meta = asyncio.run(run_case(False, 5.0))
            self.assertFalse(slow_meta["at_top"])
            self.assertTrue(slow_meta["timed_out"])

            real_top_meta = asyncio.run(run_case(True, 5.0))
            self.assertTrue(real_top_meta["at_top"])
            self.assertFalse(real_top_meta["timed_out"])

        # Deadline shorter than _OLDER_BATCH_WAIT_SEC must treat as timed_out even if snap says at_top=True.
        with patch.object(chat_dom_extract, "_OLDER_BATCH_WAIT_SEC", 2.0):
            trunc_meta = asyncio.run(run_case(True, 0.7))
            self.assertFalse(trunc_meta["at_top"])
            self.assertTrue(trunc_meta["timed_out"])
            self.assertTrue(trunc_meta["no_progress"])

        # R2 P2-03: short container with active top loader must not report atTop: true.
        self.assertIn("hasTopLoader", chat_dom_extract._SCROLL_OLDER_JS)
        self.assertIn("atTop: false, hasTopLoader: true", chat_dom_extract._SCROLL_OLDER_JS)
        with patch.object(chat_dom_extract, "_OLDER_BATCH_WAIT_SEC", 0.06):
            async def run_loader() -> dict:
                async def loader_eval(expr: str, **_kwargs):
                    if "scrollTop = 0" in expr:
                        return {"scrolled": False, "atTop": False, "hasTopLoader": True, "scrollTop": 0, "scrollHeight": 400}
                    return {"url": url, "title": "Short", "turns": initial, "at_top": False}

                sess_loader = AsyncMock()
                sess_loader.eval.side_effect = loader_eval
                meta_loader: dict = {}
                loop = asyncio.get_running_loop()
                await chat_dom_extract.load_older_batches(
                    sess_loader, cid, initial, loop.time() + 5.0, max_batches=1, meta=meta_loader,
                )
                return meta_loader

            meta_loader = asyncio.run(run_loader())
            self.assertFalse(meta_loader["at_top"])
            self.assertTrue(meta_loader["no_progress"])

    def test_p2_04_and_p2_05_per_turn_active_tool_and_batch_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                conn.executescript("""
                    CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT);
                    CREATE TABLE active_tool_calls(observed_chat_id TEXT, chat_path TEXT, turn_id TEXT);
                    INSERT INTO activity VALUES (1,'c','T1@1','q1'), (2,'c','T2@2','q2'), (3,'c','T3@3','q3');
                    INSERT INTO active_tool_calls VALUES ('c', '/app/c', 'T2@2');
                """)
                conn.commit()
            self.assertFalse(scheduler._has_active_tool_call(base, "c", "T1@1"))
            self.assertTrue(scheduler._has_active_tool_call(base, "c", "T2@2"))
            self.assertTrue(scheduler._has_active_tool_call(base, "c", "T2"))

            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                conn.execute("INSERT INTO active_tool_calls VALUES ('c', '/app/c', '')")
                conn.commit()
            self.assertTrue(scheduler._has_active_tool_call(base, "c", "T1@1"))

            # P2-05: auto, manual, and load_older jobs are claimed in separate batches.
            store.queue_card(base, "c", "ops_1", "T1@1", manual=True)
            store.queue_card(base, "c", "ops_2", "T2@2", manual=False)
            store.queue_card(base, "c", "ops_3", "T3@3", manual=True, load_older=True)
            b1 = store.claim_batch(base, 9e12, lambda *_: "")
            b2 = store.claim_batch(base, 9e12, lambda *_: "")
            b3 = store.claim_batch(base, 9e12, lambda *_: "")
            self.assertEqual([j["card_id"] for j in b1], ["ops_1"])
            self.assertEqual([j["card_id"] for j in b2], ["ops_2"])
            self.assertEqual([j["card_id"] for j in b3], ["ops_3"])
            self.assertFalse(b2[0]["targeted"])

            # R2 P2-01: two queued auto jobs split into separate batches when one hits _has_later_card().
            base_split = Path(tmp).resolve() / "split_later"
            base_split.mkdir()
            transcripts.upsert_turns(
                base_split,
                chat_id="c",
                turns=[{"user_text": "u2", "assistant_text": "a2", "task_group_id": "ops_2", "turn_id": "T2@2"}],
            )
            store.queue_card(base_split, "c", "ops_1", "T1@1", manual=False)
            store.queue_card(base_split, "c", "ops_3", "T3@3", manual=False)
            sb1 = store.claim_batch(base_split, 9e12, lambda *_: "")
            sb2 = store.claim_batch(base_split, 9e12, lambda *_: "")
            self.assertEqual([j["card_id"] for j in sb1], ["ops_1"])
            self.assertTrue(sb1[0]["targeted"])
            self.assertEqual([j["card_id"] for j in sb2], ["ops_3"])
            self.assertFalse(sb2[0]["targeted"])

    def test_p2_06_and_p2_07_disabled_flag_busy_guard_and_multi_turn_partial_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_partial"
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": False})
            store.set_card_has_more_history(base, cid, "ops_10", True)
            payload = hub_chat_ops._detail_chat_payload(base, {"id": "ops_10", "chatId": cid, "isActive": False})
            self.assertFalse(payload["chatSyncState"]["enabled"])
            self.assertFalse(payload["chatSyncState"]["hasMoreHistory"])

            # Busy card ignores concurrent catchUp.
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            store.queue_card(base, cid, "ops_10", "T10", manual=True, load_older=True)
            with patch.object(scheduler, "enqueue_card_sync") as mock_enq:
                hub_chat_ops._handle_detail_chat_action(base, {"id": "ops_10", "chatId": cid}, {"catchUp": True})
                mock_enq.assert_not_called()

            # Multi-turn card with partial="canvas": saving canvas on turn 3 clears partial without failing on text turns 1-2.
            rel_file = transcripts.save_chat_file_bytes(base, b"<html>ok</html>", "html")
            turns = [
                {"user_text": "u1", "assistant_text": "a1", "task_group_id": "ops_10", "responseIndex": 0},
                {"user_text": "u2", "assistant_text": "a2", "task_group_id": "ops_10", "responseIndex": 1},
                {
                    "user_text": "u3",
                    "assistant_text": "a3",
                    "task_group_id": "ops_10",
                    "responseIndex": 2,
                    "has_canvas": True,
                    "media": [{"role": "assistant", "kind": "file", "path": rel_file, "alt": "demo.html"}],
                },
            ]
            transcripts.upsert_turns(base, chat_id=cid, turns=turns)
            missing = asyncio.run(
                host_chat_sync._save_attachments(
                    base, cid, "Title", turns, None, False, 9223, f"https://gemini.google.com/u/0/app/{cid}",
                    9e12, {"ops_10": "canvas"},
                )
            )
            self.assertEqual(missing.get("ops_10", ""), "")

            # If no turn in the card has a file saved, card-level fallback preserves partial="canvas".
            text_only = [
                {"user_text": "u1", "assistant_text": "a1", "task_group_id": "ops_20", "responseIndex": 0},
            ]
            transcripts.upsert_turns(base, chat_id=cid, turns=text_only)
            still_missing = asyncio.run(
                host_chat_sync._save_attachments(
                    base, cid, "Title", text_only, None, False, 9223, f"https://gemini.google.com/u/0/app/{cid}",
                    9e12, {"ops_20": "canvas"},
                )
            )
            self.assertEqual(still_missing.get("ops_20", ""), "canvas")

            # R2 P2-02: two canvas turns where turn 1 is saved and turn 2 is missing and not re-rendered keeps partial.
            t1_canvas = {
                "user_text": "c1", "assistant_text": "ac1", "task_group_id": "ops_30", "responseIndex": 0,
                "has_canvas": True, "media": [{"role": "assistant", "kind": "file", "path": rel_file, "alt": "c1.html"}],
            }
            t2_canvas = {
                "user_text": "c2", "assistant_text": "ac2", "task_group_id": "ops_30", "responseIndex": 1,
                "has_canvas": True,
            }
            transcripts.upsert_turns(base, chat_id=cid, turns=[t1_canvas, t2_canvas])
            with patch.object(host_chat_sync, "materialize_canvas_files", AsyncMock()):
                first_missing = asyncio.run(
                    host_chat_sync._save_attachments(
                        base, cid, "Title", [t1_canvas, t2_canvas], None, False, 9223,
                        f"https://gemini.google.com/u/0/app/{cid}", 9e12, {},
                    )
                )
            need_token = first_missing["ops_30"]
            self.assertTrue(need_token.startswith("canvas:"))
            # Retry only sees turn 1 (which already has a saved canvas); turn 2's token must remain unmet.
            retry_missing = asyncio.run(
                host_chat_sync._save_attachments(
                    base, cid, "Title", [t1_canvas], None, False, 9223,
                    f"https://gemini.google.com/u/0/app/{cid}", 9e12, {"ops_30": need_token},
                )
            )
            self.assertEqual(retry_missing["ops_30"], need_token)

    def test_p2_09_merge_turn_batches_refreshes_overlapping_response_indices(self) -> None:
        existing = [
            {"user_text": "u2", "assistant_text": "a2", "responseIndex": 0},
            {"user_text": "u3", "assistant_text": "a3", "responseIndex": 1},
        ]
        older_full = [
            {"user_text": "u0", "assistant_text": "a0", "responseIndex": 0},
            {"user_text": "u1", "assistant_text": "a1", "responseIndex": 1},
            {"user_text": "u2", "assistant_text": "a2", "responseIndex": 2},
            {"user_text": "u3", "assistant_text": "a3", "responseIndex": 3},
        ]
        merged, grew = chat_dom_extract.merge_turn_batches(older_full, existing)
        self.assertTrue(grew)
        self.assertEqual([t["user_text"] for t in merged], ["u0", "u1", "u2", "u3"])
        self.assertEqual([t["responseIndex"] for t in merged], [0, 1, 2, 3])

        # Partial overlap also shifts non-overlapping tail indices without collision.
        older_partial = older_full[:3]
        merged2, grew2 = chat_dom_extract.merge_turn_batches(older_partial, existing)
        self.assertTrue(grew2)
        self.assertEqual([t["user_text"] for t in merged2], ["u0", "u1", "u2", "u3"])
        self.assertEqual([t["responseIndex"] for t in merged2], [0, 1, 2, 3])

        # R2 P2-04: non-contiguous responseIndex after filtering pending turns must not collide.
        non_contig_existing = [
            {"user_text": "u2", "assistant_text": "a2", "responseIndex": 2},
            {"user_text": "u3", "assistant_text": "a3", "responseIndex": 4},
        ]
        non_contig_older = [
            {"user_text": "u0", "assistant_text": "a0", "responseIndex": 0},
            {"user_text": "u2", "assistant_text": "a2", "responseIndex": 5},
        ]
        merged3, grew3 = chat_dom_extract.merge_turn_batches(non_contig_older, non_contig_existing)
        self.assertTrue(grew3)
        self.assertEqual([t["user_text"] for t in merged3], ["u0", "u2", "u3"])
        self.assertEqual([t["responseIndex"] for t in merged3], [0, 5, 7])

    def test_r3_p2_02_pending_attachments_survives_retry_error_and_exceeds_160_chars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_att_persist"
            transcripts.upsert_turns(
                base,
                chat_id=cid,
                turns=[{"user_text": "u1", "assistant_text": "a1", "task_group_id": "ops_10", "turn_id": "T10"}],
            )
            tags = [f"canvas:{i:012x}" for i in range(1, 13)]
            long_needs = ",".join(tags)
            self.assertGreater(len(long_needs), 200)

            store.mark_card_partial(base, cid, "ops_10", long_needs)
            st0 = transcripts.get_card_sync_state(base, cid, "ops_10")
            self.assertEqual(st0["status"], "partial")
            self.assertEqual(st0["pending_attachments"], long_needs)

            # Retry 1 hits a CDP TimeoutError: pending_attachments must survive intact.
            store.queue_card(base, cid, "ops_10", "T10", manual=True)
            job1, = store.claim_batch(base, 9e12, lambda *_: "")
            self.assertEqual(job1["pending_attachments"], long_needs)
            self.assertTrue(store.finish_attempt(base, job1, reason="TimeoutError", now=100.0))
            st1 = transcripts.get_card_sync_state(base, cid, "ops_10")
            self.assertEqual((st1["status"], st1["reason"]), ("retrying", "TimeoutError"))
            self.assertEqual(st1["pending_attachments"], long_needs)

            # Retry 2 clears reason on claim, preserves pending_attachments, and keeps partial when missing turns are absent.
            job2, = store.claim_batch(base, st1["next_attempt_at"], lambda *_: "")
            self.assertEqual(job2["reason"], "")
            self.assertEqual(job2["pending_attachments"], long_needs)
            other_turn = {"user_text": "u1", "assistant_text": "a1", "task_group_id": "ops_10", "turn_id": "T10"}
            missing = asyncio.run(host_chat_sync._save_attachments(
                base, cid, "Title", [other_turn], None, False, 9223,
                f"https://gemini.google.com/u/0/app/{cid}", 9e12, {"ops_10": job2["pending_attachments"]},
            ))
            self.assertTrue(store.finish_attempt(base, job2, missing=missing["ops_10"], now=200.0))
            st2 = transcripts.get_card_sync_state(base, cid, "ops_10")
            self.assertEqual(st2["status"], "partial")
            self.assertEqual(st2["pending_attachments"], long_needs)

    def test_r3_p2_03_deep_history_load_older_expands_budget_while_normal_stays_65s(self) -> None:
        total_shallow, loc_shallow = chat_dom_extract.compute_load_older_budgets(4)
        self.assertEqual((total_shallow, loc_shallow), (65.0, 20.0))
        total_deep, loc_deep = chat_dom_extract.compute_load_older_budgets(40)
        self.assertGreater(total_deep, 65.0)
        self.assertGreater(loc_deep, 20.0)
        total_cap, _ = chat_dom_extract.compute_load_older_budgets(500)
        self.assertLessEqual(total_cap, 240.0)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_deep40"
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            transcripts.upsert_turns(
                base,
                chat_id=cid,
                turns=[
                    {"user_text": f"d_{i}", "assistant_text": f"ad_{i}", "task_group_id": "ops_10", "created_ts": 100.0 + i}
                    for i in range(40)
                ],
            )
            captured: list[tuple[float, float | None]] = []

            async def fake_collect(_sess, _dir, _anc, _cid, deadline, **kwargs):
                captured.append((deadline - asyncio.get_running_loop().time(), kwargs.get("locate_budget_s")))
                return [], "Deep", False

            with (
                patch.object(host_chat_sync, "_try_collect_live_tab", AsyncMock(return_value=None)),
                patch.object(host_chat_sync, "create_tab", AsyncMock(return_value={"id": "t", "webSocketDebuggerUrl": "ws"})),
                patch.object(host_chat_sync, "close_tab", AsyncMock()),
                patch.object(host_chat_sync, "CdpSession", return_value=AsyncMock()),
                patch.object(host_chat_sync, "_collect_turns_from_tab", side_effect=fake_collect),
            ):
                asyncio.run(host_chat_sync.sync_host_chat_once(base, chat_id=cid, load_older=True))
                asyncio.run(host_chat_sync.sync_host_chat_once(base, chat_id=cid, load_older=False))

            self.assertGreater(captured[0][0], 90.0)
            self.assertEqual(captured[0][1], 60.0)
            self.assertLessEqual(captured[1][0], 65.5)
            self.assertIsNone(captured[1][1])

        # Locate phase timeout reports timeout_phase="locate" and no_progress=True.
        async def run_locate_timeout() -> dict:
            meta: dict = {}
            loop = asyncio.get_running_loop()
            await chat_dom_extract.load_older_batches(
                AsyncMock(), "c_loc", [{"user_text": "u", "assistant_text": "a", "responseIndex": 0}],
                loop.time() + 60.0, locate_deadline=loop.time() + 0.1, meta=meta,
            )
            return meta

        loc_meta = asyncio.run(run_locate_timeout())
        self.assertTrue(loc_meta["timed_out"])
        self.assertEqual(loc_meta["timeout_phase"], "locate")
        self.assertTrue(loc_meta["no_progress"])

    def test_r4_p1_01_image_only_turn_uses_cross_card_and_pending_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_img_only_iso"
            img = transcripts.save_chat_media_bytes(base, b"\x89PNG\r\n\x1a\nimgonly", ext="png")
            t20 = {"user_text": "画图", "assistant_text": "", "image_key": "img_dup_k1", "task_group_id": "ops_20", "created_ts": 200.0, "media": [{"role": "assistant", "path": img}]}
            pend = {"user_text": "画图2", "assistant_text": "", "image_key": "img_pend_k2", "created_ts": 260.0, "media": [{"role": "assistant", "path": img}]}
            transcripts.upsert_turns(base, chat_id=cid, turns=[t20, pend])
            t50 = {"user_text": "画图", "assistant_text": "", "image_key": "img_dup_k1", "task_group_id": "ops_50", "created_ts": 250.0, "media": [{"role": "assistant", "path": img}]}
            t5 = {"user_text": "画图2", "assistant_text": "", "image_key": "img_pend_k2", "task_group_id": "ops_5", "created_ts": 199.0, "media": [{"role": "assistant", "path": img}]}
            self.assertEqual(transcripts.upsert_turns(base, chat_id=cid, turns=[t50])["inserted"], 1)
            self.assertEqual(transcripts.upsert_turns(base, chat_id=cid, turns=[t5])["inserted"], 1)
            self.assertNotEqual(t20["_storage_hash"], t50["_storage_hash"])
            self.assertNotEqual(pend["_storage_hash"], t5["_storage_hash"])
            with closing(sqlite3.connect(base / "chat_transcripts.sqlite3")) as conn:
                row = conn.execute("SELECT task_group_id, created_ts FROM chat_turns WHERE chat_id=? AND turn_hash=?", (cid, pend["_storage_hash"])).fetchone()
            self.assertEqual(row, ("", 260.0))

    def test_r4_p2_01_and_p2_02_partial_merges_tags_and_fail_closed_on_db_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base, cid = Path(tmp).resolve(), "chat_partial_merge"
            store.mark_card_partial(base, cid, "ops_10", "canvas:aaa111222333")
            store.mark_card_partial(base, cid, "ops_10", "images=1:bbb444555666")
            store.mark_card_partial(base, cid, "ops_10", "images=3:bbb444555666")
            self.assertEqual(transcripts.get_card_sync_state(base, cid, "ops_10")["pending_attachments"], "canvas:aaa111222333,images=3:bbb444555666")
            # Same-tag image count upgrades rather than downgrading when DOM only reports 1 image or 1 image is saved.
            dom_miss = {"images=1:bbb444555666"}
            store.merge_previous_media_needs(
                base, cid, "ops_10", ["images=3:bbb444555666"],
                {"bbb444555666ffff": [{"role": "assistant", "path": "chat_media/0123456789abcdef0123456789abcdef.png"}]},
                dom_miss,
            )
            self.assertEqual(dom_miss, {"images=3:bbb444555666"})
            missing: set[str] = set()
            with patch.object(store, "saved_media_for_card", side_effect=sqlite3.OperationalError("locked")):
                store.merge_previous_media_needs(base, cid, "ops_10", ["canvas:aaa111222333", "images=3:bbb444555666"], {}, missing)
            self.assertEqual(missing, {"canvas:aaa111222333", "images=3:bbb444555666"})

    def test_r4_p2_03_slow_deep_history_locate_borrows_total_budget_with_collect_floor(self) -> None:
        from types import SimpleNamespace

        cid, url = "chat_slow_deep", "https://gemini.google.com/u/0/app/chat_slow_deep"
        initial = [{"user_text": "end", "assistant_text": "a_end", "has_feedback": True, "responseIndex": 0}]

        async def run_sim(recorded_batches: int) -> tuple[list[dict], dict]:
            clock, step = [1000.0], [recorded_batches + 1]
            recorded_users = {f"r_{i}" for i in range(1, recorded_batches + 1)}

            async def fake_eval(expr: str, **_kwargs):
                if "scrollTop = 0" in expr:
                    clock[0] += 1.8
                    step[0] -= 1
                    return {"scrolled": True, "atTop": False}
                turns = [
                    {"user_text": f"r_{i}" if i >= 1 else "new_unrec", "assistant_text": f"a_{i}", "has_feedback": True, "responseIndex": idx}
                    for idx, i in enumerate(range(step[0], recorded_batches + 1))
                ] + [{"user_text": "end", "assistant_text": "a_end", "has_feedback": True, "responseIndex": recorded_batches + 1 - step[0]}]
                return {"url": url, "title": "DeepSlow", "turns": turns, "at_top": False}

            sess, meta = AsyncMock(), {}
            sess.eval.side_effect = fake_eval
            with (
                patch.object(chat_dom_extract.asyncio, "get_running_loop", return_value=SimpleNamespace(time=lambda: clock[0])),
                patch.object(chat_dom_extract.asyncio, "sleep", AsyncMock()),
            ):
                merged = await chat_dom_extract.load_older_batches(
                    sess, cid, initial, deadline=1105.0, locate_deadline=1060.0, max_batches=1, max_total_scrolls=60,
                    has_unrecorded=lambda added: any(t["user_text"] not in recorded_users for t in added), meta=meta,
                )
            return merged, meta

        merged_ok, meta_ok = asyncio.run(run_sim(40))
        self.assertEqual((meta_ok["new_batches"], meta_ok["timed_out"], merged_ok[0]["user_text"]), (1, False, "new_unrec"))
        _, meta_cap = asyncio.run(run_sim(50))
        self.assertEqual((meta_cap["timed_out"], meta_cap["timeout_phase"], meta_cap["no_progress"]), (True, "locate", True))


if __name__ == "__main__":
    unittest.main()
