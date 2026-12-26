"""Shared Gemini observations and their consumers."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import MagicMock, Mock, patch

from gemini_bridge.gembridge_ext import auto_mention, host_chat_sync, hub_hud_ops
from gemini_bridge.gembridge_ext import gemini_chat_probe as probe
from gemini_bridge.gembridge_ext import gemini_client_state as state
from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups


class GeminiClientStateTests(unittest.TestCase):
    def setUp(self):
        probe.clear_cached_gemini_chat()
        self.addCleanup(probe.clear_cached_gemini_chat)
        self.events = []
        self.addCleanup(state.subscribe_state_events(self.events.append))

    def test_switching_chats_preserves_independent_snapshots(self):
        first = state.publish_observation("chat_a", "Alpha", "/app/chat_a", turn_prompt="One", is_generating=True)
        second = state.publish_observation("chat_b", "Beta", turn_prompt="Two")
        self.assertGreater(second["revision"], first["revision"])
        self.assertEqual(state.get_active_snapshot(), second)
        self.assertEqual(state.get_chat_snapshot("chat_a"), first)
        self.assertEqual(first["phase"], "generating")
        self.assertEqual(second["phase"], "idle")
        self.assertEqual(second["source"], "manual")
        state.publish_observation("chat_a", reply_settled=True, activate=False)
        self.assertEqual(probe.peek_cached_chat_id(), "chat_b")
        self.assertEqual(state.get_chat_snapshot("chat_a")["chatTitle"], "Alpha")
        self.assertEqual(state.get_chat_snapshot("chat_a")["turnId"], first["turnId"])
        self.assertEqual(state.get_chat_snapshot("chat_b"), second)
        self.assertEqual({s["chatId"] for s in state.list_chat_snapshots()}, {"chat_a", "chat_b"})

    def test_reads_are_detached_and_do_not_probe_or_publish(self):
        published = state.publish_observation("chat_a", turn_prompt="One", is_generating=True)
        revision = state.get_snapshot_revision()
        busy = Mock()
        with (
            patch.object(probe, "_sync_extension_chat_state_from_disk") as sync,
            patch.object(probe, "probe_gemini_chat_uia") as uia,
        ):
            for snap in (
                published, state.get_active_snapshot(), state.peek_active_snapshot(),
                state.get_chat_snapshot("chat_a"), state.list_chat_snapshots()[0],
                probe.peek_cached_gemini_chat(busy=busy),
            ):
                snap["turnPrompt"] = "changed"
            self.assertEqual(probe.peek_cached_chat_id(), "chat_a")
            self.assertEqual(state.get_active_snapshot()["turnPrompt"], "One")
            self.assertEqual(state.get_snapshot_revision(), revision)
            self.assertEqual(self.events, [])
            sync.assert_not_called()
            uia.assert_not_called()
            busy.assert_not_called()

    def test_stale_uia_cannot_settle_or_advance_an_epoch(self):
        first = state.publish_observation("chat_a", turn_prompt="One", is_generating=True)

        def slow_probe():
            state.publish_observation("chat_b", turn_prompt="Two")
            return {"chatId": "chat_a", "turnPrompt": "Late", "replySettled": True}

        with patch.object(probe, "probe_gemini_chat_uia", side_effect=slow_probe):
            latest = probe.get_active_gemini_chat(force=True)
        self.assertEqual(latest["chatId"], "chat_b")
        self.assertEqual(state.get_snapshot_revision(), first["revision"] + 1)
        self.assertEqual(state.get_chat_snapshot("chat_a"), first)
        self.assertEqual(self.events, [])
        resumed = state.publish_observation("chat_a", turn_prompt="One", is_generating=True)
        self.assertEqual(resumed["turnId"], first["turnId"])

    def test_uia_flags_and_effective_phase(self):
        raw = {
            "chatId": "chat_a", "turnPrompt": "One", "replySettled": True,
            "awaitingConsent": True, "domTurnSeq": 0, "tabInstanceId": "uia-desktop",
        }
        with patch.object(probe, "probe_gemini_chat_uia", return_value=raw):
            snap = probe.get_active_gemini_chat(force=True)
        for key, value in {**raw, "replySettled": False}.items():
            self.assertEqual(snap[key], value)
        self.assertEqual(snap["phase"], "waiting_consent")
        self.assertEqual(snap["source"], "uia")
        self.assertEqual(self.events, [])
        done = state.publish_observation("chat_a", reply_settled=True)
        self.assertEqual(done["phase"], "settled")
        self.assertTrue(done["replySettled"])
        self.assertEqual(self.events[0]["turnId"], done["turnId"])
        self.assertEqual(state.publish_observation()["phase"], "unknown")

    def test_short_replies_across_switch_and_repeated_prompt_settle_once(self):
        def settled(seq):
            return state.publish_observation(
                "chat_a", turn_prompt="继续", dom_turn_seq=seq, tab_instance_id="tab", reply_settled=True,
            )

        historical = settled(1)
        settled(1)
        state.publish_observation("chat_b", turn_prompt="历史", reply_settled=True)
        self.assertEqual(self.events, [])
        short = settled(2)
        self.assertNotEqual(short["turnId"], historical["turnId"])
        settled(2)
        state.publish_observation("chat_a", dom_turn_seq=2, tab_instance_id="tab", is_generating=True)
        settled(2)
        other = state.publish_observation("chat_b", turn_prompt="新问题", reply_settled=True)
        self.assertEqual(
            [(evt["type"], evt["chatId"], evt["turnId"]) for evt in self.events],
            [("turn_settled", "chat_a", short["turnId"]), ("turn_settled", "chat_b", other["turnId"])],
        )

    def test_status_only_settlement_retains_explicit_id_and_commits_before_callback(self):
        received = []

        def consume(event):
            received.append(state.get_chat_snapshot(event["chatId"]))
            event["turnId"] = "modified"

        cancel = state.subscribe_state_events(consume)
        self.addCleanup(cancel)
        state.publish_observation("chat_a", turn_id="first", is_generating=True)
        first = state.publish_observation("chat_a", reply_settled=True)
        self.assertEqual(first["turnId"], "first")
        self.assertEqual(received, [first])
        cancel()
        state.publish_observation("chat_a", turn_id="second", reply_settled=True)
        self.assertEqual(received, [first])
        self.assertEqual([event["turnId"] for event in self.events], ["first", "second"])

    def test_disk_import_keeps_all_fresh_timestamps_and_skips_replays(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            now = time.time()
            for cid, age in (("chat_old", 30), ("chat_a", 6), ("chat_b", 1)):
                probe.persist_extension_chat_state(
                    directory, {"chatId": cid, "turnPrompt": cid, "isGenerating": True}, now=now - age,
                )
            self.assertTrue(probe._sync_extension_chat_state_from_disk(directory))
            self.assertIsNone(state.get_chat_snapshot("chat_old"))
            self.assertEqual(state.get_chat_snapshot("chat_a")["observedAt"], now - 6)
            self.assertEqual(state.get_chat_snapshot("chat_b")["source"], "extension")
            self.assertEqual(probe.peek_cached_chat_id(), "chat_b")
            self.assertIsNone(state.peek_active_snapshot(max_age=0.5))
            rev = state.get_snapshot_revision()
            probe.persist_extension_chat_state(directory, {"chatId": "chat_a", "replySettled": True}, now=now - 7)
            self.assertFalse(probe._sync_extension_chat_state_from_disk(directory))
            self.assertEqual(state.get_snapshot_revision(), rev)
            self.assertEqual(self.events, [])

    def test_editor_uses_only_fresh_matching_generation_flag(self):
        state.publish_observation("chat_a", is_generating=True)
        state.publish_observation("chat_b", is_generating=False)
        state.publish_observation("chat_c", is_generating=True, observed_at=time.time() - 3)
        with patch.object(auto_mention, "uia_is_generating", return_value=False) as fallback:
            self.assertTrue(auto_mention._editor_is_generating("/app/chat_a"))
            self.assertFalse(auto_mention._editor_is_generating("/app/chat_b"))
            fallback.assert_not_called()
            self.assertFalse(auto_mention._editor_is_generating("/app/chat_c"))
            self.assertFalse(auto_mention._editor_is_generating("/app/missing"))
            self.assertEqual(fallback.call_count, 2)
        sm = auto_mention.AutoMentionStateMachine(enabled=True, all_chats=True)
        snap = auto_mention.EditorProbeSnapshot(
            chat_key="/app/chat_a", editor_found=True, editor_focused=True, window_foreground=True, is_generating=True,
        )
        self.assertFalse(sm.evaluate(snap, now=10))
        self.assertTrue(sm.evaluate(replace(snap, is_generating=False), now=10.1))

    def test_hud_isolates_same_turn_id_in_two_chats(self):
        rows = []
        for cid in ("chat_a", "chat_b"):
            state.publish_observation(cid, turn_id="same", is_generating=cid == "chat_a")
            rows.append({
                "id": cid, "chatId": cid, "turnId": "same", "action": "read_file",
                "status": "succeeded", "createdAt": "2026-02-01T00:00:00Z",
            })
        snaps = hub_hud_ops._active_chat_for_hud(probe=False)
        cards = build_ops_groups([], rows, active_chat=snaps)["items"]
        self.assertEqual({g["chatId"]: g["isActive"] for g in cards}, {"chat_a": True, "chat_b": False})
        state.publish_observation("chat_a", turn_id="same", reply_settled=True, activate=False)
        cards = build_ops_groups([], rows, active_chat=hub_hud_ops._active_chat_for_hud(probe=False))["items"]
        self.assertFalse(any(g["isActive"] for g in cards))

    def test_terminal_tools_notify_original_chat_after_completion(self):
        from gemini_bridge.control_store import Store
        from gemini_bridge.permission_engine import Permissions

        permissions = Permissions.__new__(Permissions)
        permissions.store = MagicMock(path=Path("fixture/control.sqlite3"))
        permissions.store._call_context = Store._call_context
        permissions.store.tool_call.return_value = {
            "chat_path": "/app/chat_a", "observed_chat_id": None,
            "chat_title": "", "turn_id": "turn_a", "turn_prompt": "",
        }
        permissions.store.requested_stops.return_value = []
        permissions.instance = "instance"
        permissions.local_jobs = {"job": (None, lambda: "succeeded")}
        permissions.background_jobs = {}
        with patch.object(host_chat_sync, "notify_tool_finished") as notify:
            for job, background in (("job", True), ("foreground", False)):
                permissions._record_execution(
                    "connection", "read_file", {}, Mock(project="project"), None, job,
                    "succeeded", "running" if background else "succeeded", None, None, None,
                    background=background,
                )
            notify.assert_called_once_with(Path("fixture"), chat_id="chat_a", turn_id="turn_a")
        state.publish_observation("chat_b", turn_id="turn_b")
        with (
            patch.object(host_chat_sync, "notify_tool_finished") as notify,
            patch("gemini_bridge.permission_engine.asyncio.sleep", side_effect=asyncio.CancelledError),
            self.assertRaises(asyncio.CancelledError),
        ):
            asyncio.run(permissions.monitor_jobs())
        permissions.store.finish_tool_call.assert_called_once_with("instance", "job", "succeeded", background=True)
        notify.assert_called_once_with(Path("fixture"), chat_id="chat_a", turn_id="turn_a")
        from gemini_bridge.gembridge_ext import chat_sync_scheduler

        with patch.object(chat_sync_scheduler, "enqueue_card_sync") as enqueue:
            host_chat_sync.notify_tool_finished(Path("fixture"), chat_id="chat_a", turn_id="turn_a")
            enqueue.assert_called_once_with(Path("fixture"), chat_id="chat_a", target_turn_id="turn_a")

    def test_permission_engine_resolves_real_sqlite_row_without_chat_id_column(self):
        import sqlite3
        from gemini_bridge.control_store import Store
        from gemini_bridge.permission_engine import Permissions

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT '/app/chat_real' AS chat_path, NULL AS observed_chat_id, "
            "'Title' AS chat_title, 'turn_real' AS turn_id, 'Prompt' AS turn_prompt"
        ).fetchone()
        conn.close()

        permissions = Permissions.__new__(Permissions)
        permissions.store = MagicMock(path=Path("fixture/control.sqlite3"))
        permissions.store._call_context = Store._call_context
        permissions.store.tool_call.return_value = row
        permissions.instance = "instance"
        permissions.local_jobs = {}
        permissions.background_jobs = {}
        with patch.object(host_chat_sync, "notify_tool_finished") as notify:
            permissions._record_execution(
                "connection", "read_file", {}, Mock(project="project"), None, "call_1",
                "succeeded", "succeeded", None, None, None, background=False,
            )
            notify.assert_called_once_with(Path("fixture"), chat_id="chat_real", turn_id="turn_real")

    def test_cross_restart_repeated_prompt_mints_distinct_epoch_turn_id(self):
        base = probe.compute_turn_id("chat_restart", "继续")
        first = state.publish_observation("chat_restart", turn_prompt="继续", is_generating=True)
        state.reset_turn_epoch_state(clear_snapshots=True)
        second = state.publish_observation("chat_restart", turn_prompt="继续", is_generating=True)
        self.assertTrue(first["turnId"].startswith(f"{base}@"))
        self.assertTrue(second["turnId"].startswith(f"{base}@"))
        self.assertNotEqual(first["turnId"], second["turnId"])

    def test_tool_start_before_observation_reuses_turn_and_does_not_split_on_seq(self):
        # Tool starts with no prior page snapshot -> initializes _Turn without KeyError and reuses it.
        tid1 = state.notify_turn_tool_start("chat_early", "新问题")
        self.assertTrue(tid1.startswith(f"{probe.compute_turn_id('chat_early', '新问题')}@"))
        self.assertEqual(state.notify_turn_tool_start("chat_early", "新问题"), tid1)
        # Prior turn had tab/seq; tool starts a new prompt turn before page observation arrives with higher seq.
        state.publish_observation(
            "chat_race", turn_prompt="旧问题", is_generating=False, reply_settled=True,
            dom_turn_seq=5, tab_instance_id="t1", now=10.0,
        )
        tid_new = state.notify_turn_tool_start("chat_race", "新问题")
        snap = state.publish_observation(
            "chat_race", turn_prompt="新问题", is_generating=True,
            dom_turn_seq=6, tab_instance_id="t1", now=11.0,
        )
        self.assertEqual(snap["turnId"], tid_new)
        # Explicit turn_id without prompt never mints an empty-base '@suffix'.
        tid_exp = state.notify_turn_tool_start("chat_exp", "", turn_id="explicit_1@abc")
        self.assertEqual(tid_exp, "explicit_1@abc")
        state.publish_observation("chat_exp", turn_id="explicit_1@abc", is_generating=False, reply_settled=True, now=20.0)
        tid_next = state.notify_turn_tool_start("chat_exp", "", busy=False)
        self.assertTrue(tid_next.startswith("explicit_1@"))
        self.assertNotEqual(tid_next, tid_exp)
