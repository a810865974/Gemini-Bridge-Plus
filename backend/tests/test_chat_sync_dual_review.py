"""Regression tests for Round 1 concurrent dual-review (P1-01/02/04 & P2 cleanup)."""
from __future__ import annotations

import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from gemini_bridge.gembridge_ext import (
    chat_dom_extract,
    chat_sync_scheduler as scheduler,
    chat_sync_store as store,
    chat_transcripts as transcripts,
    gemini_client_state as client_state,
    host_chat_sync,
    turn_binding,
)
from gemini_bridge.gembridge_ext.multi_engine.config import save_multi_engine_config


class ChatSyncDualReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        client_state.reset_turn_epoch_state(clear_snapshots=True)
        self.addCleanup(lambda: client_state.reset_turn_epoch_state(clear_snapshots=True))

    def test_p1_01_merge_turn_batches_preserves_repeated_qa_in_disjoint_batches(self) -> None:
        # Turn 1 and Turn 3 have identical content ("继续" / "好的") in two non-overlapping batches.
        older_a = [
            {"user_text": "继续", "assistant_text": "好的", "responseIndex": 0},
            {"user_text": "step2", "assistant_text": "ans2", "responseIndex": 1},
        ]
        existing_a = [
            {"user_text": "继续", "assistant_text": "好的", "responseIndex": 0},
            {"user_text": "step4", "assistant_text": "ans4", "responseIndex": 1},
        ]
        merged_a, grew_a = chat_dom_extract.merge_turn_batches(older_a, existing_a)
        self.assertTrue(grew_a)
        self.assertEqual([t["user_text"] for t in merged_a], ["继续", "step2", "继续", "step4"])
        self.assertEqual([t["responseIndex"] for t in merged_a], [0, 1, 2, 3])

        # Identical turn at non-overlapping interior/tail position is also preserved.
        older_b = [
            {"user_text": "继续", "assistant_text": "好的", "responseIndex": 0},
            {"user_text": "step2", "assistant_text": "ans2", "responseIndex": 1},
        ]
        existing_b = [
            {"user_text": "step3", "assistant_text": "ans3", "responseIndex": 0},
            {"user_text": "继续", "assistant_text": "好的", "responseIndex": 1},
        ]
        merged_b, grew_b = chat_dom_extract.merge_turn_batches(older_b, existing_b)
        self.assertTrue(grew_b)
        self.assertEqual([t["user_text"] for t in merged_b], ["继续", "step2", "step3", "继续"])
        self.assertEqual([t["responseIndex"] for t in merged_b], [0, 1, 2, 3])

        # Genuine contiguous suffix-prefix overlap still deduplicates cleanly.
        older_c = [
            {"user_text": "t0", "assistant_text": "a0", "responseIndex": 0},
            {"user_text": "继续", "assistant_text": "好的", "responseIndex": 1},
        ]
        existing_c = [
            {"user_text": "继续", "assistant_text": "好的", "responseIndex": 0},
            {"user_text": "t2", "assistant_text": "a2", "responseIndex": 1},
        ]
        merged_c, grew_c = chat_dom_extract.merge_turn_batches(older_c, existing_c)
        self.assertTrue(grew_c)
        self.assertEqual([t["user_text"] for t in merged_c], ["t0", "继续", "t2"])
        self.assertEqual([t["responseIndex"] for t in merged_c], [0, 1, 2])

    def test_p1_01_merge_turn_batches_preserves_cross_card_and_media_only_repeats(self) -> None:
        # Cross-card identical Q&A separated by distinct tool turns.
        older_card = [
            {"user_text": "继续", "assistant_text": "收到", "responseIndex": 0},
            {"user_text": "tool_ops_10", "assistant_text": "done_10", "responseIndex": 1},
        ]
        existing_card = [
            {"user_text": "继续", "assistant_text": "收到", "responseIndex": 0},
            {"user_text": "tool_ops_20", "assistant_text": "done_20", "responseIndex": 1},
        ]
        merged_card, grew_card = chat_dom_extract.merge_turn_batches(older_card, existing_card)
        self.assertTrue(grew_card)
        self.assertEqual([t["user_text"] for t in merged_card], ["继续", "tool_ops_10", "继续", "tool_ops_20"])
        self.assertEqual([t["responseIndex"] for t in merged_card], [0, 1, 2, 3])

        # Image-only and canvas/attachment-only identical turns across disjoint batches.
        older_media = [
            {"user_text": "", "assistant_text": "", "image_key": "img_dup_key", "responseIndex": 0},
            {"user_text": "mid_img", "assistant_text": "desc", "responseIndex": 1},
        ]
        existing_media = [
            {"user_text": "", "assistant_text": "", "image_key": "img_dup_key", "responseIndex": 0},
            {"user_text": "", "assistant_text": "", "has_canvas": True, "responseIndex": 1},
        ]
        merged_media, grew_media = chat_dom_extract.merge_turn_batches(older_media, existing_media)
        self.assertTrue(grew_media)
        self.assertEqual(len(merged_media), 4)
        self.assertEqual([t["responseIndex"] for t in merged_media], [0, 1, 2, 3])

        older_canvas = [
            {"user_text": "画布", "assistant_text": "", "has_canvas": True, "responseIndex": 0},
            {"user_text": "mid_canvas", "assistant_text": "ok", "responseIndex": 1},
        ]
        existing_canvas = [
            {"user_text": "画布", "assistant_text": "", "has_canvas": True, "responseIndex": 0},
            {"user_text": "end_canvas", "assistant_text": "done", "responseIndex": 1},
        ]
        merged_canvas, grew_canvas = chat_dom_extract.merge_turn_batches(older_canvas, existing_canvas)
        self.assertTrue(grew_canvas)
        self.assertEqual([t["user_text"] for t in merged_canvas], ["画布", "mid_canvas", "画布", "end_canvas"])
        self.assertEqual([t["responseIndex"] for t in merged_canvas], [0, 1, 2, 3])

    def test_p1_02_load_older_skips_later_unrecorded_card_and_collects_target_card(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_skip_later"
            url = f"https://gemini.google.com/u/0/app/{cid}"
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            t10 = "aa10000000000010"
            t20 = "aa10000000000020"
            t30 = "aa10000000000030"
            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                conn.executescript("""
                    CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT, action TEXT);
                    CREATE TABLE active_tool_calls(turn_id TEXT);
                """)
                conn.executemany(
                    "INSERT INTO activity VALUES (?,?,?,?,?)",
                    [
                        (10, cid, t10, "tool_10", "read_file"),
                        (20, cid, t20, "tool_20", "read_file"),
                        (30, cid, t30, "tool_30", "read_file"),
                    ],
                )
                turn_binding.ensure_tables(conn)
                turn_binding.register_card_seq(conn, chat_id=cid, rid=t10, seq=10)
                turn_binding.register_card_seq(conn, chat_id=cid, rid=t20, seq=20)
                turn_binding.register_card_seq(conn, chat_id=cid, rid=t30, seq=30)
                conn.commit()
            # ops_20 already recorded its anchor; ops_30 has 4+ unrecorded batches after ops_20.
            transcripts.upsert_turns(
                base,
                chat_id=cid,
                turns=[{"rid": t20, "user_text": "tool_20", "assistant_text": "ans_20", "task_group_id": "ops_20", "created_ts": 200.0}],
            )
            store.set_card_has_more_history(base, cid, "ops_20", True)

            timeline = [
                (t10, "tool_10", "ans_10"),
                ("aa10000000000021", "u20_1", "a20_1"),
                ("aa10000000000022", "u20_2", "a20_2"),
                (t20, "tool_20", "ans_20"),
                ("aa10000000000031", "u30_1", "a30_1"),
                ("aa10000000000032", "u30_2", "a30_2"),
                ("aa10000000000033", "u30_3", "a30_3"),
                ("aa10000000000034", "u30_4", "a30_4"),
                (t30, "tool_30", "ans_30"),
            ]

            def snap_from(start: int, *, at_top: bool = False) -> dict:
                turns = [
                    {"rid": rid, "user_text": u, "assistant_text": a, "turn_status": "settled", "responseIndex": idx}
                    for idx, (rid, u, a) in enumerate(timeline[start:])
                ]
                return {"url": url, "title": "SkipLater", "turns": turns, "at_top": at_top, "hydrated": True}

            scroll_ok = {"scrolled": True, "atTop": False, "beforeTop": 600, "scrollTop": 0, "scrollHeight": 1800}
            pos = {"idx": len(timeline) - 1}

            async def fake_eval(expr: str, **_kwargs):
                if "scrollTop = 0" in expr:
                    pos["idx"] = max(0, pos["idx"] - 1)
                    return scroll_ok
                return snap_from(pos["idx"], at_top=False)

            sess = AsyncMock()
            sess.eval.side_effect = fake_eval
            with (
                patch.object(scheduler, "_wake"),
                patch.object(host_chat_sync, "create_tab", AsyncMock(return_value={"id": "tab1", "webSocketDebuggerUrl": "ws1"})),
                patch.object(host_chat_sync, "close_tab", AsyncMock()),
                patch.object(host_chat_sync, "CdpSession", return_value=sess),
                patch.object(host_chat_sync, "_trigger_chat_summary_async"),
            ):
                scheduler.enqueue_card_sync(base, chat_id=cid, card_id="ops_20", manual=True, load_older=True)
                self.assertEqual(scheduler.run_due_once(base), 1)

            st = transcripts.get_card_sync_state(base, cid, "ops_20")
            self.assertEqual((st["status"], st["has_more_history"], st["load_older"]), ("done", 0, 0))
            stored = [t["user_text"] for t in transcripts.list_turns_for_card(base, task_group_id="ops_20", chat_id=cid)]
            self.assertEqual(stored, ["u20_1", "u20_2", "tool_20"])

    def test_p1_02_load_older_returns_no_progress_instead_of_marking_done_when_target_not_reached(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_no_progress"
            url = f"https://gemini.google.com/u/0/app/{cid}"
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            t20 = "bb20000000000020"
            t30 = "bb20000000000030"
            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                conn.executescript("""
                    CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT, action TEXT);
                    CREATE TABLE active_tool_calls(turn_id TEXT);
                """)
                conn.executemany(
                    "INSERT INTO activity VALUES (?,?,?,?,?)",
                    [(20, cid, t20, "tool_20", "read_file"), (30, cid, t30, "tool_30", "read_file")],
                )
                turn_binding.ensure_tables(conn)
                turn_binding.register_card_seq(conn, chat_id=cid, rid=t20, seq=20)
                turn_binding.register_card_seq(conn, chat_id=cid, rid=t30, seq=30)
                conn.commit()
            transcripts.upsert_turns(
                base,
                chat_id=cid,
                turns=[{"rid": t20, "user_text": "tool_20", "assistant_text": "ans_20", "task_group_id": "ops_20", "created_ts": 200.0}],
            )
            store.set_card_has_more_history(base, cid, "ops_20", True)

            # Simulate 30 unrecorded batches of ops_30 so scroll_cap (24) is hit before ops_20 is ever reached.
            scroll_ok = {"scrolled": True, "atTop": False, "beforeTop": 600, "scrollTop": 0, "scrollHeight": 1800}
            count = {"n": 0}

            async def fake_eval(expr: str, **_kwargs):
                if "scrollTop = 0" in expr:
                    count["n"] += 1
                    return scroll_ok
                turns = [
                    {"rid": f"bb20000000001{i:03x}", "user_text": f"u30_{i}", "assistant_text": f"a30_{i}", "turn_status": "settled", "responseIndex": idx}
                    for idx, i in enumerate(range(30 - count["n"], 30))
                ] + [{"rid": t30, "user_text": "tool_30", "assistant_text": "ans_30", "turn_status": "settled", "responseIndex": count["n"]}]
                return {"url": url, "title": "Unreached", "turns": turns, "at_top": False, "hydrated": True}

            sess = AsyncMock()
            sess.eval.side_effect = fake_eval
            with (
                patch.object(scheduler, "_wake"),
                patch.object(host_chat_sync, "create_tab", AsyncMock(return_value={"id": "tab2", "webSocketDebuggerUrl": "ws2"})),
                patch.object(host_chat_sync, "close_tab", AsyncMock()),
                patch.object(host_chat_sync, "CdpSession", return_value=sess),
                patch.object(host_chat_sync, "_trigger_chat_summary_async"),
            ):
                res = asyncio.run(host_chat_sync.sync_host_chat_once(
                    base, chat_id=cid, task_group_id="ops_20", load_older=True,
                ))
                self.assertFalse(res["ok"])
                self.assertEqual(res["reason"], "load_older_no_progress")

                count["n"] = 0
                scheduler.enqueue_card_sync(base, chat_id=cid, card_id="ops_20", manual=True, load_older=True)
                self.assertEqual(scheduler.run_due_once(base), 1)

            st = transcripts.get_card_sync_state(base, cid, "ops_20")
            self.assertEqual(st["status"], "retrying")
            self.assertEqual(st["reason"], "load_older_no_progress")
            self.assertEqual((st["has_more_history"], st["load_older"]), (1, 1))

    def test_p1_04_cold_idle_history_chat_switch_skips_turn_settled_and_dirty_sync_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            events: list[dict] = []

            def on_event(evt: dict) -> None:
                events.append(evt)
                if evt["type"] == "turn_settled":
                    scheduler.enqueue_card_sync(
                        base, chat_id=evt["chatId"], chat_title=evt["chatTitle"],
                        target_turn_id=evt["turnId"], settled=True,
                    )

            self.addCleanup(client_state.subscribe_state_events(on_event))
            with patch.object(scheduler, "_wake") as mock_wake:
                # Restart/first idle observation of historical chat_x, then switch directly to chat_y.
                client_state.publish_observation(
                    "chat_x", "Old Chat", "/u/0/app/chat_x",
                    turn_prompt="历史旧问题", is_generating=False, dom_turn_seq=5, tab_instance_id="uia-desktop",
                )
                client_state.publish_observation(
                    "chat_x", "Old Chat", "/u/0/app/chat_x",
                    turn_prompt="历史旧问题", is_generating=False, dom_turn_seq=5, tab_instance_id="uia-desktop",
                )
                client_state.publish_observation(
                    "chat_y", "Other Chat", "/u/0/app/chat_y",
                    turn_prompt="另一个历史问题", is_generating=False, dom_turn_seq=2, tab_instance_id="uia-desktop",
                )
                # Switching back and forth without generating or turn progression never emits turn_settled.
                client_state.publish_observation(
                    "chat_x", "Old Chat", "/u/0/app/chat_x",
                    turn_prompt="历史旧问题", is_generating=False, dom_turn_seq=5, tab_instance_id="uia-desktop",
                )
                client_state.publish_observation(
                    "chat_y", "Other Chat", "/u/0/app/chat_y",
                    turn_prompt="另一个历史问题", is_generating=False, dom_turn_seq=2, tab_instance_id="uia-desktop",
                )
                self.assertEqual(events, [])
                mock_wake.assert_not_called()
                self.assertEqual(transcripts.list_card_sync_states(base, "chat_x"), [])
                self.assertEqual(transcripts.list_card_sync_states(base, "chat_y"), [])

    def test_p1_04_active_or_progressed_chat_switch_still_emits_turn_settled(self) -> None:
        events: list[dict] = []
        self.addCleanup(client_state.subscribe_state_events(events.append))

        # 1. Chat that generated in-process still emits turn_settled on switch.
        gen_snap = client_state.publish_observation(
            "chat_gen", turn_id="cc00000000000001", turn_prompt="live_q", is_generating=True,
        )
        client_state.publish_observation(
            "chat_idle", turn_id="cc00000000000002", turn_prompt="idle_q", is_generating=False,
        )
        self.assertEqual([e for e in events if e["type"] == "turn_settled"], [{"type": "turn_settled", **gen_snap}])

        # 2. Chat that advanced to a new native RID in-process emits both turns on progression + switch.
        events.clear()
        t1 = client_state.publish_observation(
            "chat_prog", turn_id="cc00000000000011", turn_prompt="q1", dom_turn_seq=1, tab_instance_id="t1",
        )
        t2 = client_state.publish_observation(
            "chat_prog", turn_id="cc00000000000012", turn_prompt="q2", dom_turn_seq=2, tab_instance_id="t1",
        )
        client_state.publish_observation(
            "chat_idle", turn_id="cc00000000000002", turn_prompt="idle_q", is_generating=False,
        )
        self.assertEqual(
            [e for e in events if e["type"] == "turn_settled"],
            [{"type": "turn_settled", **t1}, {"type": "turn_settled", **t2}],
        )

        # 3. Cold idle chat that subsequently starts a tool call emits turn_settled on switch.
        events.clear()
        client_state.publish_observation(
            "chat_tool", turn_id="cc00000000000021", turn_prompt="run", is_generating=False,
        )
        tid = client_state.notify_turn_tool_start("chat_tool", "run")
        client_state.publish_observation(
            "chat_idle", turn_id="cc00000000000002", turn_prompt="idle_q", is_generating=False,
        )
        settled_events = [e for e in events if e["type"] == "turn_settled"]
        self.assertEqual(len(settled_events), 1)
        self.assertEqual((settled_events[0]["chatId"], settled_events[0]["turnId"]), ("chat_tool", tid))

    def test_p2_cleanup_shared_js_and_removed_dead_symbols(self) -> None:
        self.assertFalse(hasattr(transcripts, "recorded_card_hashes"))
        self.assertFalse(hasattr(transcripts, "storage_turn_hash"))
        self.assertFalse(hasattr(host_chat_sync, "notify_turn_settled"))
        self.assertFalse(hasattr(host_chat_sync, "_epoch_num"))
        self.assertFalse(hasattr(host_chat_sync, "_apply_epoch_targets"))
        self.assertFalse(hasattr(host_chat_sync, "_assign_turn_groups"))
        self.assertFalse(hasattr(scheduler, "_epoch_num"))
        self.assertIn(chat_dom_extract._DOM_SHARED_JS, chat_dom_extract._EXTRACT_TURNS_JS)
        self.assertIn(chat_dom_extract._DOM_SHARED_JS, chat_dom_extract._SCROLL_OLDER_JS)

    def test_has_more_history_button_gated_to_recent_10_cards(self) -> None:
        from gemini_bridge.gembridge_ext import hub_chat_ops

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_recent10"
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                conn.execute(
                    "CREATE TABLE activity (seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, "
                    "turn_prompt TEXT, action TEXT, ts REAL)"
                )
                conn.execute("CREATE TABLE active_tool_calls (turn_id TEXT)")
                conn.executemany(
                    "INSERT INTO activity VALUES (?, ?, ?, ?, 'read_file', ?)",
                    [(i * 10, cid, f"T{i}@{i}", f"q{i}", float(i * 10)) for i in range(1, 13)],
                )
                conn.commit()
            # Card ops_10 (1st) is outside recent 10; ops_30 (3rd) and ops_120 (12th) are inside recent 10.
            store.set_card_has_more_history(base, cid, "ops_10", True)
            store.set_card_has_more_history(base, cid, "ops_30", True)

            cards = [
                {"id": "ops_10", "chatId": cid, "isActive": False},
                {"id": "ops_30", "chatId": cid, "isActive": False},
            ]
            hub_chat_ops._annotate_chat_catch_up(base, cards)
            self.assertNotIn("chatSyncState", cards[0])
            self.assertTrue(cards[1]["chatSyncState"]["hasMoreHistory"])

            old_detail = hub_chat_ops._detail_chat_payload(base, cards[0])
            recent_detail = hub_chat_ops._detail_chat_payload(base, cards[1])
            self.assertFalse(old_detail["chatSyncState"]["hasMoreHistory"])
            self.assertTrue(recent_detail["chatSyncState"]["hasMoreHistory"])

            with patch.object(scheduler, "enqueue_card_sync") as mock_enq:
                hub_chat_ops._handle_detail_chat_action(base, cards[0], {"loadOlder": True})
                mock_enq.assert_not_called()
                hub_chat_ops._handle_detail_chat_action(base, cards[1], {"loadOlder": True})
                mock_enq.assert_called_once_with(base, chat_id=cid, card_id="ops_30", manual=True, load_older=True)

    def test_ops_groups_uses_persisted_turn_cards_for_concurrent_out_of_order_starts(self) -> None:
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        rid = "dd00000000016009"
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = Path(tmp) / "control.sqlite3"
            with closing(sqlite3.connect(ctrl)) as conn:
                turn_binding.ensure_tables(conn)
                turn_binding.register_card_seq(conn, chat_id="chat_conc", rid=rid, seq=16009)
                conn.commit()
            recent = [
                {
                    "id": "16009", "action": "project_inspect", "status": "succeeded",
                    "chatId": "chat_conc", "turnId": rid, "turnPrompt": "check",
                    "startedAt": "2026-12-27T07:17:05.050Z", "createdAt": "2026-12-27T07:17:05.100Z",
                },
                {
                    "id": "16010", "action": "project_inspect", "status": "succeeded",
                    "chatId": "chat_conc", "turnId": rid, "turnPrompt": "check",
                    "startedAt": "2026-12-27T07:17:05.010Z", "createdAt": "2026-12-27T07:17:05.150Z",
                },
            ]
            res = build_ops_groups([], recent, control_db=ctrl)
        self.assertEqual(len(res["items"]), 1)
        card = res["items"][0]
        self.assertEqual(card["id"], "ops_16009")
        self.assertEqual([s["id"] for s in card["steps"]], ["16010", "16009"])

    def test_live_tab_partial_hit_survives_bg_fallback_timeout_and_merges_on_bg_success(self) -> None:
        from gemini_bridge.gembridge_ext import chat_turn_jobs as turn_jobs

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})

            # 1. Live tab hits RID B (missing RID A); background tab fallback for A times out -> B settles done, only A errors.
            cid1 = "chat_live_partial_to"
            url1 = f"https://gemini.google.com/u/0/app/{cid1}"
            rid_a, rid_b = "aa55000000000001", "aa55000000000002"
            with patch.object(scheduler, "_wake"):
                scheduler.enqueue_card_sync(base, chat_id=cid1, target_turn_id=rid_a, settled=True)
                scheduler.enqueue_card_sync(base, chat_id=cid1, target_turn_id=rid_b, settled=True)
            live_sess = AsyncMock()
            live_sess.eval.return_value = {
                "url": url1, "title": "LivePartial", "hydrated": True, "at_top": True,
                "turns": [{"rid": rid_b, "user_text": "qb", "assistant_text": "ab", "turn_status": "settled", "responseIndex": 0}],
            }
            with (
                patch.object(chat_dom_extract.asyncio, "sleep", AsyncMock()),
                patch.object(host_chat_sync, "_find_live_chat_ws", AsyncMock(return_value="ws://live1")),
                patch.object(host_chat_sync, "CdpSession", return_value=live_sess),
                patch.object(host_chat_sync, "create_tab", AsyncMock(side_effect=TimeoutError("bg_tab_timeout"))),
                patch.object(host_chat_sync, "_trigger_chat_summary_async"),
                patch.object(host_chat_sync.collect, "_FIRST_RENDER_TIMEOUT_SEC", 0.05),
            ):
                self.assertEqual(scheduler.run_due_once(base), 2)
            jb = turn_jobs.get_turn_job(base, cid1, rid_b)
            ja = turn_jobs.get_turn_job(base, cid1, rid_a)
            self.assertEqual(jb["status"], "done")
            self.assertEqual((ja["status"], ja["reason"]), ("retrying", "bg_fallback_timeout"))
            with closing(sqlite3.connect(base / "chat_transcripts.sqlite3")) as conn:
                saved_rids = [r[0] for r in conn.execute("SELECT rid FROM chat_turns WHERE chat_id=?", (cid1,)).fetchall()]
            self.assertEqual(saved_rids, [rid_b])

            # 2. When background fallback succeeds for missing A, merged results settle BOTH A and B cleanly.
            cid2 = "chat_live_partial_ok"
            url2 = f"https://gemini.google.com/u/0/app/{cid2}"
            rid_a2, rid_b2 = "aa55000000000011", "aa55000000000012"
            with patch.object(scheduler, "_wake"):
                scheduler.enqueue_card_sync(base, chat_id=cid2, target_turn_id=rid_a2, settled=True)
                scheduler.enqueue_card_sync(base, chat_id=cid2, target_turn_id=rid_b2, settled=True)
            live_sess2 = AsyncMock()
            live_sess2.eval.return_value = {
                "url": url2, "title": "LiveMerge", "hydrated": True, "at_top": True,
                "turns": [{"rid": rid_b2, "user_text": "qb2", "assistant_text": "ab2", "turn_status": "settled", "responseIndex": 0}],
            }
            bg_sess2 = AsyncMock()
            bg_sess2.eval.return_value = {
                "url": url2, "title": "LiveMerge", "hydrated": True, "at_top": True,
                "turns": [{"rid": rid_a2, "user_text": "qa2", "assistant_text": "aa2", "turn_status": "settled", "responseIndex": 0}],
            }
            with (
                patch.object(chat_dom_extract.asyncio, "sleep", AsyncMock()),
                patch.object(host_chat_sync, "_find_live_chat_ws", AsyncMock(return_value="ws://live2")),
                patch.object(host_chat_sync, "CdpSession", side_effect=[live_sess2, bg_sess2]),
                patch.object(host_chat_sync, "create_tab", AsyncMock(return_value={"id": "bg2", "webSocketDebuggerUrl": "ws://bg2"})),
                patch.object(host_chat_sync, "close_tab", AsyncMock()),
                patch.object(host_chat_sync, "_trigger_chat_summary_async"),
                patch.object(host_chat_sync.collect, "_FIRST_RENDER_TIMEOUT_SEC", 0.05),
            ):
                self.assertEqual(scheduler.run_due_once(base), 2)
            self.assertEqual(turn_jobs.get_turn_job(base, cid2, rid_a2)["status"], "done")
            self.assertEqual(turn_jobs.get_turn_job(base, cid2, rid_b2)["status"], "done")

    def test_live_and_bg_merge_restores_anchor_order_and_blocks_unverified_cross_snapshot_folding(self) -> None:
        from gemini_bridge.gembridge_ext import chat_turn_jobs as turn_jobs

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})

            # 1. With shared anchor M: live has [M, B(pure)], bg has [A(tool ops_80), M] -> restores A -> B, B not swallowed.
            cid_anchor = "chat_anchor_order"
            url_anchor = f"https://gemini.google.com/u/0/app/{cid_anchor}"
            rid_a, rid_m, rid_b = "aa66000000000001", "aa66000000000002", "aa66000000000003"
            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                turn_binding.ensure_tables(conn)
                turn_binding.register_card_seq(conn, chat_id=cid_anchor, rid=rid_a, seq=80)
                conn.commit()
            with patch.object(scheduler, "_wake"):
                scheduler.enqueue_card_sync(base, chat_id=cid_anchor, card_id="ops_80", target_turn_id=rid_a, settled=True)
                scheduler.enqueue_card_sync(base, chat_id=cid_anchor, target_turn_id=rid_b, settled=True)
            live_sess = AsyncMock()
            live_sess.eval.return_value = {
                "url": url_anchor, "title": "AnchorOrder", "hydrated": True, "at_top": False,
                "turns": [
                    {"rid": rid_m, "user_text": "qm", "assistant_text": "am", "turn_status": "settled", "responseIndex": 0},
                    {"rid": rid_b, "user_text": "qb", "assistant_text": "ab", "turn_status": "settled", "responseIndex": 1},
                ],
            }
            bg_sess = AsyncMock()
            bg_sess.eval.return_value = {
                "url": url_anchor, "title": "AnchorOrder", "hydrated": True, "at_top": True,
                "turns": [
                    {"rid": rid_a, "user_text": "qa", "assistant_text": "aa", "turn_status": "settled", "responseIndex": 0},
                    {"rid": rid_m, "user_text": "qm", "assistant_text": "am", "turn_status": "settled", "responseIndex": 1},
                ],
            }
            with (
                patch.object(chat_dom_extract.asyncio, "sleep", AsyncMock()),
                patch.object(host_chat_sync, "_find_live_chat_ws", AsyncMock(return_value="ws://live_a")),
                patch.object(host_chat_sync, "CdpSession", side_effect=[live_sess, bg_sess]),
                patch.object(host_chat_sync, "create_tab", AsyncMock(return_value={"id": "bg_a", "webSocketDebuggerUrl": "ws://bg_a"})),
                patch.object(host_chat_sync, "close_tab", AsyncMock()),
                patch.object(host_chat_sync, "_trigger_chat_summary_async"),
                patch.object(host_chat_sync.collect, "_FIRST_RENDER_TIMEOUT_SEC", 0.05),
            ):
                self.assertEqual(scheduler.run_due_once(base), 2)
            self.assertEqual(
                [t["rid"] for t in transcripts.list_turns_for_card(base, task_group_id="ops_80", chat_id=cid_anchor)],
                [rid_a],
            )
            self.assertEqual(turn_jobs.get_turn_job(base, cid_anchor, rid_a)["status"], "done")
            self.assertEqual(turn_jobs.get_turn_job(base, cid_anchor, rid_b)["status"], "done")

            # 2. Without shared anchor: live has [B(pure)], bg has [A(tool ops_81)] -> order unverified, B NOT swallowed into A.
            cid_no_anchor = "chat_no_anchor_order"
            url_no_anchor = f"https://gemini.google.com/u/0/app/{cid_no_anchor}"
            rid_a2, rid_b2 = "aa66000000000011", "aa66000000000012"
            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                turn_binding.ensure_tables(conn)
                turn_binding.register_card_seq(conn, chat_id=cid_no_anchor, rid=rid_a2, seq=81)
                conn.commit()
            with patch.object(scheduler, "_wake"):
                scheduler.enqueue_card_sync(base, chat_id=cid_no_anchor, card_id="ops_81", target_turn_id=rid_a2, settled=True)
                scheduler.enqueue_card_sync(base, chat_id=cid_no_anchor, target_turn_id=rid_b2, settled=True)
            live_sess2 = AsyncMock()
            live_sess2.eval.return_value = {
                "url": url_no_anchor, "title": "NoAnchor", "hydrated": True, "at_top": False,
                "turns": [{"rid": rid_b2, "user_text": "qb2", "assistant_text": "ab2", "turn_status": "settled", "responseIndex": 0}],
            }
            bg_sess2 = AsyncMock()
            bg_sess2.eval.return_value = {
                "url": url_no_anchor, "title": "NoAnchor", "hydrated": True, "at_top": True,
                "turns": [{"rid": rid_a2, "user_text": "qa2", "assistant_text": "aa2", "turn_status": "settled", "responseIndex": 0}],
            }
            with (
                patch.object(chat_dom_extract.asyncio, "sleep", AsyncMock()),
                patch.object(host_chat_sync, "_find_live_chat_ws", AsyncMock(return_value="ws://live_b")),
                patch.object(host_chat_sync, "CdpSession", side_effect=[live_sess2, bg_sess2]),
                patch.object(host_chat_sync, "create_tab", AsyncMock(return_value={"id": "bg_b", "webSocketDebuggerUrl": "ws://bg_b"})),
                patch.object(host_chat_sync, "close_tab", AsyncMock()),
                patch.object(host_chat_sync, "_trigger_chat_summary_async"),
                patch.object(host_chat_sync.collect, "_FIRST_RENDER_TIMEOUT_SEC", 0.05),
            ):
                self.assertEqual(scheduler.run_due_once(base), 2)
            self.assertEqual(
                [t["rid"] for t in transcripts.list_turns_for_card(base, task_group_id="ops_81", chat_id=cid_no_anchor)],
                [rid_a2],
            )
            self.assertEqual(turn_jobs.get_turn_job(base, cid_no_anchor, rid_a2)["status"], "done")
            self.assertEqual(turn_jobs.get_turn_job(base, cid_no_anchor, rid_b2)["status"], "done")

            # 3. Direct unit check: shared anchors restore A -> B; conflicting anchors mark order_verified=False.
            merged_ok, meta_ok = host_chat_sync._merge_live_and_bg_results(
                base, cid_anchor,
                [{"rid": rid_b, "user_text": "qb", "assistant_text": "ab"}], {"dom_rid_order": [rid_m, rid_b]},
                [{"rid": rid_a, "user_text": "qa", "assistant_text": "aa"}], {"dom_rid_order": [rid_a, rid_m]},
            )
            self.assertTrue(meta_ok["order_verified"])
            self.assertEqual([t["rid"] for t in merged_ok], [rid_a, rid_b])
            _, meta_conflict = host_chat_sync._merge_live_and_bg_results(
                base, cid_anchor,
                [{"rid": rid_b, "user_text": "qb", "assistant_text": "ab"}], {"dom_rid_order": [rid_m, rid_a, rid_b]},
                [{"rid": rid_a, "user_text": "qa", "assistant_text": "aa"}], {"dom_rid_order": [rid_a, rid_m]},
            )
            self.assertFalse(meta_conflict["order_verified"])

    def test_candidate_switch_replaces_body_summary_assistant_media_and_rejects_stale_explicit_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_cand_switch"
            rid = "aa77000000000001"
            u_img = {"role": "user", "path": "chat_media/11111111111111111111111111111111.png", "alt": "u"}
            a_old_img = {"role": "assistant", "path": "chat_media/22222222222222222222222222222222.png", "alt": "old"}
            a_old_canvas = {
                "role": "assistant", "kind": "file",
                "path": "chat_media/33333333333333333333333333333333.md", "alt": "canvas",
            }
            a_new_img = {"role": "assistant", "path": "chat_media/44444444444444444444444444444444.png", "alt": "new"}

            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[{
                    "rid": rid, "user_text": "draw chart", "assistant_text": "old draft text",
                    "ai_summary": "old summary", "sampled_ts": 200.0, "response_id": "rc_1",
                    "media": [u_img, a_old_img, a_old_canvas],
                }],
            )

            # 1. Switch rc_1 -> rc_2 where rc_2 is image-only (assistant_text=""):
            #    replaces text with "", clears old summary, drops old assistant media/canvas, preserves user media.
            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[{
                    "rid": rid, "user_text": "draw chart", "assistant_text": "",
                    "sampled_ts": 250.0, "response_id": "rc_2", "media": [a_new_img],
                }],
            )
            with closing(sqlite3.connect(base / "chat_transcripts.sqlite3")) as conn:
                row = conn.execute(
                    "SELECT assistant_text, ai_summary, media_json, content_updated_ts, response_id "
                    "FROM chat_turns WHERE chat_id=? AND rid=?",
                    (cid, rid),
                ).fetchone()
            self.assertEqual((row[0], row[1], row[3], row[4]), ("", "", 250.0, "rc_2"))
            media_items = json.loads(row[2])
            self.assertEqual([(m["role"], m["path"]) for m in media_items], [("user", u_img["path"]), ("assistant", a_new_img["path"])])

            # 2. explicit_refresh=True with older sampled_ts (100 < 250) must NOT overwrite or regress content_updated_ts.
            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[{
                    "rid": rid, "user_text": "draw chart", "assistant_text": "stale delayed text",
                    "ai_summary": "stale summary", "sampled_ts": 100.0, "response_id": "rc_0",
                    "explicit_refresh": True, "media": [a_old_img],
                }],
            )
            with closing(sqlite3.connect(base / "chat_transcripts.sqlite3")) as conn:
                row2 = conn.execute(
                    "SELECT assistant_text, ai_summary, media_json, content_updated_ts, response_id "
                    "FROM chat_turns WHERE chat_id=? AND rid=?",
                    (cid, rid),
                ).fetchone()
            self.assertEqual((row2[0], row2[1], row2[3], row2[4]), ("", "", 250.0, "rc_2"))
            self.assertEqual(
                [(m["role"], m["path"]) for m in json.loads(row2[2])],
                [("user", u_img["path"]), ("assistant", a_new_img["path"])],
            )

            # 3. Switching rc_2 -> rc_3 with media=[] drops old assistant media so _save_attachments re-fetches.
            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[{
                    "rid": rid, "user_text": "draw chart", "assistant_text": "",
                    "sampled_ts": 300.0, "response_id": "rc_3", "media": [],
                }],
            )
            with closing(sqlite3.connect(base / "chat_transcripts.sqlite3")) as conn:
                row3 = conn.execute(
                    "SELECT media_json, content_updated_ts, response_id FROM chat_turns WHERE chat_id=? AND rid=?",
                    (cid, rid),
                ).fetchone()
            self.assertEqual((row3[1], row3[2]), (300.0, "rc_3"))
            self.assertEqual([(m["role"], m["path"]) for m in json.loads(row3[0])], [("user", u_img["path"])])

    def test_unverified_order_boundary_persists_across_late_bind_until_verified_snapshot(self) -> None:
        from gemini_bridge.gembridge_ext import chat_turn_jobs as turn_jobs

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            cid = "chat_unverified_late_bind"
            url = f"https://gemini.google.com/u/0/app/{cid}"
            rid_b, rid_a = "aa88000000000001", "aa88000000000002"
            with patch.object(scheduler, "_wake"):
                scheduler.enqueue_card_sync(base, chat_id=cid, target_turn_id=rid_b, settled=True)
                scheduler.enqueue_card_sync(base, chat_id=cid, target_turn_id=rid_a, settled=True)
            live_sess = AsyncMock()
            live_sess.eval.return_value = {
                "url": url, "title": "UnverifiedPersist", "hydrated": True, "at_top": False,
                "turns": [{"rid": rid_b, "user_text": "qb", "assistant_text": "ab", "turn_status": "settled", "responseIndex": 0}],
            }
            bg_sess = AsyncMock()
            bg_sess.eval.return_value = {
                "url": url, "title": "UnverifiedPersist", "hydrated": True, "at_top": True,
                "turns": [{"rid": rid_a, "user_text": "qa", "assistant_text": "aa", "turn_status": "settled", "responseIndex": 0}],
            }
            with (
                patch.object(chat_dom_extract.asyncio, "sleep", AsyncMock()),
                patch.object(host_chat_sync, "_find_live_chat_ws", AsyncMock(return_value="ws://live_uv")),
                patch.object(host_chat_sync, "CdpSession", side_effect=[live_sess, bg_sess]),
                patch.object(host_chat_sync, "create_tab", AsyncMock(return_value={"id": "bg_uv", "webSocketDebuggerUrl": "ws://bg_uv"})),
                patch.object(host_chat_sync, "close_tab", AsyncMock()),
                patch.object(host_chat_sync, "_trigger_chat_summary_async"),
                patch.object(host_chat_sync.collect, "_FIRST_RENDER_TIMEOUT_SEC", 0.05),
            ):
                self.assertEqual(scheduler.run_due_once(base), 2)
            with closing(sqlite3.connect(base / "chat_transcripts.sqlite3")) as conn:
                ov_before = dict(conn.execute("SELECT rid, order_verified FROM chat_turns WHERE chat_id=?", (cid,)).fetchall())
            self.assertEqual(ov_before, {rid_b: 0, rid_a: 0})

            # Late-binding ops_82 to A via queue_turn_job MUST NOT swallow unverified pure-chat B.
            turn_jobs.queue_turn_job(base, cid, rid_a, card_id="ops_82")
            self.assertEqual(
                [t["rid"] for t in transcripts.list_turns_for_card(base, task_group_id="ops_82", chat_id=cid)],
                [rid_a],
            )

            # Writing a verified snapshot promotes order_verified to 1 and lifts the boundary.
            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[
                    {"rid": rid_b, "user_text": "qb", "assistant_text": "ab"},
                    {"rid": rid_a, "user_text": "qa", "assistant_text": "aa"},
                ],
                verified_dom_order=[rid_b, rid_a],
            )
            with closing(sqlite3.connect(base / "chat_transcripts.sqlite3")) as conn:
                ov_after = dict(conn.execute("SELECT rid, order_verified FROM chat_turns WHERE chat_id=?", (cid,)).fetchall())
            self.assertEqual(ov_after, {rid_b: 1, rid_a: 1})
            transcripts.sync_card_turn_members(
                base, chat_id=cid, memberships={"ops_82": [{"rid": rid_a}]}, include_prior_pure_chat=True,
            )
            self.assertEqual(
                [t["rid"] for t in transcripts.list_turns_for_card(base, task_group_id="ops_82", chat_id=cid)],
                [rid_b, rid_a],
            )

    def test_streaming_stale_and_cross_candidate_snapshots_cannot_pollute_body_or_media(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_stream_guard"
            rid = "aa99000000000001"
            u_img = {"role": "user", "path": "chat_media/11111111111111111111111111111111.png", "alt": "u"}
            b_img = {"role": "assistant", "path": "chat_media/22222222222222222222222222222222.png", "alt": "cand_b"}
            a_img = {"role": "assistant", "path": "chat_media/33333333333333333333333333333333.png", "alt": "cand_a"}

            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[{
                    "rid": rid, "user_text": "render", "assistant_text": "",
                    "sampled_ts": 200.0, "response_id": "rc_b", "media": [u_img, b_img],
                }],
            )
            # 1. Stale streaming snapshot from candidate A (sampled_ts=100 < 200) must not pollute body or media.
            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[{
                    "rid": rid, "user_text": "render", "assistant_text": "stale cand A streaming text",
                    "ai_summary": "stale sum", "sampled_ts": 100.0, "response_id": "rc_a",
                    "turn_status": "streaming", "media": [a_img],
                }],
            )
            # 2. Non-stale cross-candidate streaming snapshot (sampled_ts=250, rc_a != rc_b) must also be rejected.
            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[{
                    "rid": rid, "user_text": "render", "assistant_text": "newer cand A streaming text",
                    "ai_summary": "other sum", "sampled_ts": 250.0, "response_id": "rc_a",
                    "pending": True, "media": [a_img],
                }],
            )
            with closing(sqlite3.connect(base / "chat_transcripts.sqlite3")) as conn:
                row = conn.execute(
                    "SELECT assistant_text, ai_summary, media_json, content_updated_ts, response_id "
                    "FROM chat_turns WHERE chat_id=? AND rid=?",
                    (cid, rid),
                ).fetchone()
            self.assertEqual((row[0], row[1], row[3], row[4]), ("", "", 200.0, "rc_b"))
            self.assertEqual(
                [(m["role"], m["path"]) for m in json.loads(row[2])],
                [("user", u_img["path"]), ("assistant", b_img["path"])],
            )

    def test_single_turn_resample_keeps_order_unverified_until_common_verified_dom_order(self) -> None:
        from gemini_bridge.gembridge_ext import chat_turn_jobs as turn_jobs

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            cid = "chat_verified_dom_order_p1_2"
            rid_a, rid_b = "aa99000000000101", "aa99000000000102"

            # 1. Ingest [B(pure), A(unowned)] in reversed order without shared anchors (order_verified=0).
            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[
                    {"rid": rid_b, "user_text": "qb", "assistant_text": "ab", "created_ts": 100.0, "order_verified": 0},
                    {"rid": rid_a, "user_text": "qa", "assistant_text": "aa", "created_ts": 101.0, "order_verified": 0},
                ],
            )
            # 2. Single-turn resample of A (without order_verified and with partial verified_dom_order=[A])
            #    and single-turn resample of B MUST NOT prematurely promote order_verified to 1.
            transcripts.upsert_turns(base, chat_id=cid, turns=[{"rid": rid_a, "user_text": "qa", "assistant_text": "aa2"}])
            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[{"rid": rid_a, "user_text": "qa", "assistant_text": "aa2"}],
                verified_dom_order=[rid_a],
            )
            transcripts.upsert_turns(base, chat_id=cid, turns=[{"rid": rid_b, "user_text": "qb", "assistant_text": "ab2"}])
            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[{"rid": rid_b, "user_text": "qb", "assistant_text": "ab2"}],
                verified_dom_order=[rid_b],
            )
            with closing(sqlite3.connect(base / "chat_transcripts.sqlite3")) as conn:
                ov_mid = dict(conn.execute("SELECT rid, order_verified FROM chat_turns WHERE chat_id=?", (cid,)).fetchall())
            self.assertEqual(ov_mid, {rid_a: 0, rid_b: 0})

            # Late-binding ops_88 to A while unverified MUST NOT swallow B.
            turn_jobs.queue_turn_job(base, cid, rid_a, card_id="ops_88")
            self.assertEqual(store.claim_batch(base, 9_999_999_999.0, lambda *_: ""), [])
            self.assertEqual(
                [t["rid"] for t in transcripts.list_turns_for_card(base, task_group_id="ops_88", chat_id=cid)],
                [rid_a],
            )

            # 3. Common verified snapshot [A, B] rewrites created_ts to A < B and promotes order_verified=1 atomically.
            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[
                    {"rid": rid_a, "user_text": "qa", "assistant_text": "aa2"},
                    {"rid": rid_b, "user_text": "qb", "assistant_text": "ab2"},
                ],
                verified_dom_order=[rid_a, rid_b],
            )
            with closing(sqlite3.connect(base / "chat_transcripts.sqlite3")) as conn:
                rows_after = {
                    r[0]: (r[1], r[2])
                    for r in conn.execute(
                        "SELECT rid, created_ts, order_verified FROM chat_turns WHERE chat_id=?", (cid,)
                    ).fetchall()
                }
            self.assertEqual((rows_after[rid_a][1], rows_after[rid_b][1]), (1, 1))
            self.assertLess(rows_after[rid_a][0], rows_after[rid_b][0])
            self.assertAlmostEqual(rows_after[rid_a][0], 100.0, places=6)
            self.assertAlmostEqual(rows_after[rid_b][0], 101.0, places=6)

            # With true order restored (A < B), syncing/late-binding A STILL does not swallow trailing pure-chat B.
            transcripts.sync_card_turn_members(
                base, chat_id=cid, memberships={"ops_88": [{"rid": rid_a}]}, include_prior_pure_chat=True,
            )
            self.assertEqual(
                [t["rid"] for t in transcripts.list_turns_for_card(base, task_group_id="ops_88", chat_id=cid)],
                [rid_a],
            )

            # 4. External row C at 100.0002 must NOT be overtaken when correcting [A, B] at 100.0000 / 100.0001.
            cid_ext = "chat_ext_bound"
            r_b, r_a, r_c = "aa77000000000011", "aa77000000000012", "aa77000000000013"
            transcripts.upsert_turns(
                base, chat_id=cid_ext,
                turns=[
                    {"rid": r_b, "user_text": "qb", "assistant_text": "ab", "created_ts": 100.0000, "order_verified": 0},
                    {"rid": r_a, "user_text": "qa", "assistant_text": "aa", "created_ts": 100.0001, "order_verified": 0},
                    {"rid": r_c, "user_text": "qc", "assistant_text": "ac", "created_ts": 100.0002, "order_verified": 1},
                ],
            )
            transcripts.upsert_turns(
                base, chat_id=cid_ext,
                turns=[{"rid": r_a, "user_text": "qa", "assistant_text": "aa"}, {"rid": r_b, "user_text": "qb", "assistant_text": "ab"}],
                verified_dom_order=[r_a, r_b],
            )
            with closing(sqlite3.connect(base / "chat_transcripts.sqlite3")) as conn:
                ext_rows = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT rid, created_ts, order_verified FROM chat_turns WHERE chat_id=?", (cid_ext,)).fetchall()}
            self.assertLess(ext_rows[r_a][0], ext_rows[r_b][0])
            self.assertLess(ext_rows[r_b][0], ext_rows[r_c][0])

            # 5. Cross-tab merge flags ambiguous_gap whenever BOTH sides have unique DOM RIDs between shared anchors.
            rx, ry = "aa77000000000021", "aa77000000000022"
            _, ok_gap = host_chat_sync._merge_verified_rid_order([rx, r_a, ry], [rx, r_b, ry], {rx}, {ry})
            self.assertFalse(ok_gap)


if __name__ == "__main__":
    unittest.main()
