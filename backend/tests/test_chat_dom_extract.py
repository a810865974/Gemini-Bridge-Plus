"""Per-response completion, historical collection and isolated attachment recovery."""
from __future__ import annotations

import asyncio
import base64
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from gemini_bridge.gembridge_ext import (
    chat_dom_extract as dom,
    chat_sync_scheduler as scheduler,
    chat_sync_store as store,
    chat_transcripts as transcripts,
    host_chat_sync as sync,
    hub_chat_ops,
    turn_binding,
)
from gemini_bridge.gembridge_ext.multi_engine.config import save_multi_engine_config

CID = "chat123"
URL = f"https://gemini.google.com/u/0/app/{CID}"
RIDS = {ch: f"{i:016x}" for i, ch in enumerate("ABCD", 1)}


def reply(prompt, index=0, **fields):
    rid = fields.pop("rid", RIDS.get(prompt, f"999900000000{index + 1:04x}"))
    turn_status = fields.pop("turn_status", "settled")
    return dict(
        rid=rid, user_text=prompt, assistant_text=f"answer {prompt}",
        responseIndex=index, turn_status=turn_status, **fields,
    )


def snapshot(*turns):
    return {"url": URL, "hydrated": True, "at_top": True, "turns": list(turns)}


class CompletionTests(unittest.IsolatedAsyncioTestCase):
    def test_local_dom_signals(self):
        script = dom._EXTRACT_TURNS_JS
        for token in ("STOP_SEL", "stop-button", "Stop response", "停止回答", "pageGenerating",
                      "has_feedback", "答得好", "答得不好", "good response", "bad response",
                      "thumbs up", "thumbs down"):
            self.assertNotIn(token, script)
        for token in ("thinking-header:not(.done)", "previousElementSibling", "nextElementSibling",
                      "mat-mdc-button-disabled", "disabled", "修改", "edit", "SPIN_SEL", "some(visible)",
                      "extractNativeRid", "data-turn-status", "turn_status",
                      "followed", "has_canvas", "immersive-entry-chip", "canvas-entry-chip", "canvas-card", "画布"):
            self.assertIn(token, script)

    async def test_settled_status_confirms_target_while_later_response_is_streaming(self):
        session = AsyncMock()
        target = reply("B")
        session.eval.return_value = snapshot(target, reply("C", 1, turn_status="streaming", pending=True))
        turns, _ = await dom.wait_for_turns(session, CID, asyncio.get_running_loop().time() + 3,
                                            target_ids=[RIDS["B"]])
        self.assertEqual(turns, [target])
        session.eval.assert_awaited_once()

    async def test_streaming_repeat_prompt_with_distinct_rid_does_not_block_settled_target(self):
        target = reply("B", 0, rid=RIDS["B"])
        later_same_prompt = reply("B", 1, rid="aaaa000000009999", turn_status="streaming", pending=True)
        session = AsyncMock()
        session.eval.side_effect = [snapshot(target, later_same_prompt)]
        result, _ = await dom.wait_for_turns(
            session, CID, asyncio.get_running_loop().time() + 3,
            target_ids=[RIDS["B"]],
        )
        self.assertEqual(result, [target])
        session.eval.assert_awaited_once()

    async def test_stability_resets_on_blocked_changed_or_reindexed_response(self):
        session = AsyncMock()
        turn = dict(reply("B", rid="", turn_status=""))
        final = dict(turn, responseIndex=1, followed=True, raw_media=[{"src": "blob:1"}])
        session.eval.side_effect = [snapshot(t) for t in (
            dict(turn, assistant_text="streaming"), turn, dict(turn, pending=True),
            turn, dict(turn, responseIndex=1), dict(final, followed=False), final, final,
        )]
        with patch.object(dom.asyncio, "sleep", new_callable=AsyncMock):
            turns, _ = await dom.wait_for_turns(session, CID, asyncio.get_running_loop().time() + 3)
        self.assertEqual(turns, [final])
        self.assertEqual(session.eval.await_count, 8)


class TargetedSyncTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        save_multi_engine_config(self.base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
        with closing(sqlite3.connect(self.base / "control.sqlite3")) as conn:
            conn.executescript("""
                CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT);
                CREATE TABLE active_tool_calls(turn_id TEXT);
            """)
            conn.executemany("INSERT INTO activity VALUES (?,?,?,?)", [
                (i, CID, RIDS[prompt], prompt)
                for i, prompt in enumerate("ABCD", 1)
            ])
            turn_binding.ensure_tables(conn)
            for i, prompt in enumerate("ABCD", 1):
                turn_binding.register_card_seq(conn, chat_id=CID, rid=RIDS[prompt], seq=i)
            conn.commit()
        self.live = AsyncMock()
        self.background = AsyncMock()
        self.enterContext(patch.object(scheduler, "_wake"))
        self.enterContext(patch.object(scheduler.gemini_client_state, "get_chat_snapshot", return_value=None))
        self.enterContext(patch.object(sync, "_find_live_chat_ws", return_value="live"))
        self.enterContext(patch.object(sync, "_trigger_chat_summary_async"))
        self.enterContext(patch.object(sync, "CdpSession", side_effect={"live": self.live, "temp": self.background}.__getitem__))
        self.create = self.enterContext(patch.object(sync, "create_tab", return_value={
            "id": "isolated", "webSocketDebuggerUrl": "temp",
        }))
        self.close = self.enterContext(patch.object(sync, "close_tab", new_callable=AsyncMock))

    def collect(self, manual=False):
        scheduler.enqueue_card_sync(self.base, chat_id=CID, card_id="ops_2", manual=manual)
        self.assertEqual(scheduler.run_due_once(self.base), 1)
        return store.get_card_sync_state(self.base, CID, "ops_2")

    def recorded(self):
        return transcripts.list_turns_for_card(self.base, chat_id=CID, task_group_id="ops_2")

    def test_scheduler_recovers_b_behind_c_and_d_without_inserting_a(self):
        turns = [reply(prompt, i) for i, prompt in enumerate("ABCD")]
        transcripts.upsert_turns(self.base, chat_id=CID, turns=[
            dict(turns[i], task_group_id=f"ops_{i + 1}") for i in (2, 3)
        ])
        anchors = transcripts.recent_turn_hashes(self.base, CID)
        anchor_rids = transcripts.recent_turn_rids(self.base, CID)
        self.assertEqual(sync._slice_new_turns(self.base, turns, anchors, anchor_rids=anchor_rids), ([], True))
        self.live.eval.return_value = snapshot(*turns)
        self.assertEqual(self.collect()["status"], "done")
        self.assertEqual([t["assistant_text"] for t in self.recorded()], ["answer B"])
        self.assertFalse(transcripts.list_turns_for_group(self.base, "ops_1"))
        self.create.assert_not_awaited()

    def test_single_unrelated_turn_is_never_assigned_to_requested_card(self):
        self.live.eval.return_value = self.background.eval.return_value = snapshot(reply("unrelated"))
        with patch.object(sync, "wait_for_turns", return_value=([reply("unrelated")], "")):
            self.assertEqual(self.collect(manual=True)["status"], "retrying")
        self.assertEqual(self.recorded(), [])

    def test_canvas_failure_preserves_body_and_manual_retry_uses_only_isolated_tab(self):
        self.live.eval.return_value = snapshot(reply("B", 4, has_canvas=True))
        rendered = snapshot(reply("B", 1, has_canvas=True))
        data = base64.b64encode(b"<html>test</html>").decode()
        self.background.eval.side_effect = [rendered, TimeoutError(), rendered,
                                            [{"index": 0, "name": "page.html", "data": data}]]
        state = self.collect()
        self.assertEqual(state["status"], "partial")
        self.assertEqual(self.recorded()[0]["assistant_text"], "answer B")
        card = {"chatId": CID, "id": "ops_2"}
        hub_chat_ops._annotate_chat_catch_up(self.base, [card])
        self.assertTrue(card["chatCanCatchUp"])
        detail = hub_chat_ops._detail_chat_payload(self.base, card)["chatSyncState"]
        self.assertTrue(detail["canCatchUp"])
        self.assertEqual(detail["revision"], state["revision"])
        self.assertEqual(self.collect(manual=True)["status"], "done")
        turn, = self.recorded()
        self.assertEqual(turn["media"][0]["kind"], "file")
        self.assertEqual(self.create.await_count, 2)
        self.assertTrue(all(c.kwargs["background"] for c in self.create.await_args_list))
        self.assertEqual([c.args[0] for c in self.close.await_args_list], ["isolated", "isolated"])
        self.assertEqual(self.background.close.await_count, 2)
        self.assertIn(")([1],", self.background.eval.await_args.args[0])
        self.assertTrue(all(c.args[0] == dom._EXTRACT_TURNS_JS for c in self.live.eval.await_args_list))
        self.collect(manual=True)
        self.assertEqual(self.create.await_count, 2)

    def test_image_failure_and_exhausted_budget_are_partial(self):
        self.live.eval.return_value = snapshot(reply("B", raw_media=[{"src": "blob:missing", "role": "assistant"}]))
        with patch.object(sync, "materialize_turn_media", side_effect=TimeoutError):
            self.assertEqual(self.collect()["status"], "partial")
        self.assertEqual(self.recorded()[0]["assistant_text"], "answer B")
        store.queue_card(self.base, CID, "ops_1", RIDS["A"])
        with patch.object(sync, "_try_collect_live_tab", return_value=(
            self.live, [dict(reply("A", has_canvas=True), task_group_id="ops_1")], "",
        )):
            result = asyncio.run(sync._sync_host_chat_impl(
                self.base, port=9223, task_group_id="", chat_id=CID, timeout_s=0.5,
            ))
        self.assertTrue(result["ok"])
        self.assertEqual(store.get_card_sync_state(self.base, CID, "ops_1")["status"], "partial")
        self.create.assert_not_awaited()
