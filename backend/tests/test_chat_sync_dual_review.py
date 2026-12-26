"""Regression tests for Round 1 concurrent dual-review (P1-01/02/04 & P2 cleanup)."""
from __future__ import annotations

import asyncio
from contextlib import closing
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
    gemini_chat_probe as probe,
    gemini_client_state as client_state,
    host_chat_sync,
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
            t10 = probe.compute_turn_id(cid, "tool_10")
            t20 = probe.compute_turn_id(cid, "tool_20")
            t30 = probe.compute_turn_id(cid, "tool_30")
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
                conn.commit()
            # ops_20 already recorded its anchor; ops_30 has 4+ unrecorded batches after ops_20.
            transcripts.upsert_turns(
                base,
                chat_id=cid,
                turns=[{"user_text": "tool_20", "assistant_text": "ans_20", "task_group_id": "ops_20", "turn_id": t20, "created_ts": 200.0}],
            )
            store.set_card_has_more_history(base, cid, "ops_20", True)

            timeline = [
                ("tool_10", "ans_10"),
                ("u20_1", "a20_1"),
                ("u20_2", "a20_2"),
                ("tool_20", "ans_20"),
                ("u30_1", "a30_1"),
                ("u30_2", "a30_2"),
                ("u30_3", "a30_3"),
                ("u30_4", "a30_4"),
                ("tool_30", "ans_30"),
            ]

            def snap_from(start: int, *, at_top: bool = False) -> dict:
                turns = [
                    {"user_text": u, "assistant_text": a, "has_feedback": True, "responseIndex": idx}
                    for idx, (u, a) in enumerate(timeline[start:])
                ]
                return {"url": url, "title": "SkipLater", "turns": turns, "at_top": at_top}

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
            t20 = probe.compute_turn_id(cid, "tool_20")
            t30 = probe.compute_turn_id(cid, "tool_30")
            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                conn.executescript("""
                    CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT, action TEXT);
                    CREATE TABLE active_tool_calls(turn_id TEXT);
                """)
                conn.executemany(
                    "INSERT INTO activity VALUES (?,?,?,?,?)",
                    [(20, cid, t20, "tool_20", "read_file"), (30, cid, t30, "tool_30", "read_file")],
                )
                conn.commit()
            transcripts.upsert_turns(
                base,
                chat_id=cid,
                turns=[{"user_text": "tool_20", "assistant_text": "ans_20", "task_group_id": "ops_20", "turn_id": t20, "created_ts": 200.0}],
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
                    {"user_text": f"u30_{i}", "assistant_text": f"a30_{i}", "has_feedback": True, "responseIndex": idx}
                    for idx, i in enumerate(range(30 - count["n"], 30))
                ] + [{"user_text": "tool_30", "assistant_text": "ans_30", "has_feedback": True, "responseIndex": count["n"]}]
                return {"url": url, "title": "Unreached", "turns": turns, "at_top": False}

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
        gen_snap = client_state.publish_observation("chat_gen", turn_prompt="live_q", is_generating=True)
        client_state.publish_observation("chat_idle", turn_prompt="idle_q", is_generating=False)
        self.assertEqual(events, [{"type": "turn_settled", **gen_snap}])

        # 2. Chat that advanced to a new turn in-process (fast reply) emits both turns on progression + switch.
        events.clear()
        t1 = client_state.publish_observation("chat_prog", turn_prompt="q1", dom_turn_seq=1, tab_instance_id="t1")
        t2 = client_state.publish_observation("chat_prog", turn_prompt="q2", dom_turn_seq=2, tab_instance_id="t1")
        client_state.publish_observation("chat_idle", turn_prompt="idle_q", is_generating=False)
        self.assertEqual(events, [{"type": "turn_settled", **t1}, {"type": "turn_settled", **t2}])

        # 3. Cold idle chat that subsequently starts a tool call emits turn_settled on switch.
        events.clear()
        client_state.publish_observation("chat_tool", turn_prompt="run", is_generating=False)
        tid = client_state.notify_turn_tool_start("chat_tool", "run")
        client_state.publish_observation("chat_idle", turn_prompt="idle_q", is_generating=False)
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0]["chatId"], events[0]["turnId"]), ("chat_tool", tid))

    def test_p2_cleanup_shared_js_and_removed_dead_symbols(self) -> None:
        self.assertFalse(hasattr(transcripts, "recorded_card_hashes"))
        self.assertFalse(hasattr(host_chat_sync, "notify_turn_settled"))
        self.assertFalse(hasattr(host_chat_sync, "_epoch_num"))
        self.assertEqual(scheduler._epoch_num("turn_x@2a"), int("2a", 36))
        self.assertIn(chat_dom_extract._DOM_SHARED_JS, chat_dom_extract._EXTRACT_TURNS_JS)
        self.assertIn(chat_dom_extract._DOM_SHARED_JS, chat_dom_extract._SCROLL_OLDER_JS)


if __name__ == "__main__":
    unittest.main()
