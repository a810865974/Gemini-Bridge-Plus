"""Shared Gemini observations and their consumers."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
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

    def _settled_events(self):
        return [e for e in self.events if e["type"] == "turn_settled"]

    def test_switching_chats_preserves_independent_snapshots(self):
        first = state.publish_observation(
            "chat_a", "Alpha", "/app/chat_a", turn_id="0000000000000001", turn_prompt="One", is_generating=True,
        )
        second = state.publish_observation(
            "chat_b", "Beta", turn_id="0000000000000002", turn_prompt="Two",
        )
        self.assertGreater(second["revision"], first["revision"])
        self.assertEqual(state.get_active_snapshot(), second)
        self.assertEqual(state.get_chat_snapshot("chat_a"), first)
        self.assertEqual(first["phase"], "generating")
        self.assertEqual(second["phase"], "idle")
        self.assertEqual(second["source"], "manual")
        state.publish_observation("chat_a", activate=False)
        self.assertEqual(probe.peek_cached_chat_id(), "chat_b")
        self.assertEqual(state.get_chat_snapshot("chat_a")["chatTitle"], "Alpha")
        self.assertEqual(state.get_chat_snapshot("chat_a")["turnId"], first["turnId"])
        self.assertEqual(state.get_chat_snapshot("chat_b"), second)
        self.assertEqual({s["chatId"] for s in state.list_chat_snapshots()}, {"chat_a", "chat_b"})

    def test_reads_are_detached_and_do_not_probe_or_publish(self):
        published = state.publish_observation(
            "chat_a", turn_id="0000000000000001", turn_prompt="One", is_generating=True,
        )
        self.events.clear()
        revision = state.get_snapshot_revision()
        with patch.object(probe, "probe_gemini_chat_uia") as uia:
            for snap in (
                published, state.get_active_snapshot(), state.peek_active_snapshot(),
                state.get_chat_snapshot("chat_a"), state.list_chat_snapshots()[0],
                probe.peek_cached_gemini_chat(),
            ):
                snap["turnPrompt"] = "changed"
            self.assertEqual(probe.peek_cached_chat_id(), "chat_a")
            self.assertEqual(state.get_active_snapshot()["turnPrompt"], "One")
            self.assertEqual(state.get_snapshot_revision(), revision)
            self.assertEqual(self.events, [])
            uia.assert_not_called()

    def test_stale_uia_cannot_settle_or_advance_an_epoch(self):
        first = state.publish_observation(
            "chat_a", turn_id="0000000000000001", turn_prompt="One", is_generating=True,
        )

        def slow_probe():
            state.publish_observation("chat_b", turn_id="0000000000000002", turn_prompt="Two")
            return {"chatId": "chat_a", "turnId": "0000000000000009", "identityStatus": "confirmed", "turnPrompt": "Late"}

        with patch.object(probe, "probe_gemini_chat_uia", side_effect=slow_probe):
            latest = probe.get_active_gemini_chat(force=True)
        self.assertEqual(latest["chatId"], "chat_b")
        self.assertEqual(state.get_snapshot_revision(), first["revision"] + 1)
        self.assertEqual(state.get_chat_snapshot("chat_a"), first)
        self.assertEqual(self._settled_events(), [{"type": "turn_settled", **first}])
        resumed = state.publish_observation(
            "chat_a", turn_id="0000000000000001", turn_prompt="One", is_generating=True,
        )
        self.assertEqual(resumed["turnId"], first["turnId"])

    def test_uia_flags_and_effective_phase(self):
        raw = {
            "chatId": "chat_a", "turnId": "0000000000000001", "identityStatus": "confirmed",
            "turnPrompt": "One",
            "awaitingConsent": True, "domTurnSeq": 0, "tabInstanceId": "uia-desktop",
        }
        with patch.object(probe, "probe_gemini_chat_uia", return_value=raw):
            snap = probe.get_active_gemini_chat(force=True)
        for key, value in raw.items():
            self.assertEqual(snap[key], value)
        self.assertEqual(snap["phase"], "waiting_consent")
        self.assertEqual(snap["source"], "uia")
        self.assertEqual(self._settled_events(), [])
        self.assertEqual(state.publish_observation("chat_a")["phase"], "idle")
        self.assertEqual(self._settled_events(), [])
        self.assertEqual(state.publish_observation()["phase"], "unknown")

    def test_fast_replies_and_chat_switch_emit_previous_snapshot(self):
        def observe(seq, rid):
            return state.publish_observation(
                "chat_a", turn_id=rid, identity_status="confirmed",
                turn_prompt="继续", dom_turn_seq=seq, tab_instance_id="tab",
            )

        first = observe(1, "0000000000000001")
        second = observe(2, "0000000000000002")
        self.assertNotEqual(first["turnId"], second["turnId"])
        latest = observe(2, "0000000000000002")
        self.assertEqual(second["turnId"], latest["turnId"])
        bg = state.publish_observation(
            "chat_b", turn_id="0000000000000003", turn_prompt="后台", activate=False,
        )
        self.assertEqual(self._settled_events(), [{"type": "turn_settled", **first}])
        state.publish_observation("chat_b", turn_id="0000000000000004", turn_prompt="新问题")
        self.assertEqual(self._settled_events(), [
            {"type": "turn_settled", **first},
            {"type": "turn_settled", **latest},
            {"type": "turn_settled", **bg},
        ])
        self.assertEqual(state.get_chat_snapshot("chat_a"), latest)

    def test_stable_generation_edge_is_read_only_and_committed_before_callback(self):
        received = []

        def consume(event):
            if event["type"] == "turn_settled":
                received.append(state.get_chat_snapshot(event["chatId"]))
            event["turnId"] = "modified"

        self.addCleanup(state.subscribe_state_events(consume))
        state.publish_observation("chat_a", turn_id="first", is_generating=True, now=0)
        state.publish_observation("chat_a", now=1)
        state.publish_observation("chat_a", awaiting_consent=True, now=3)
        state.publish_observation("chat_a", now=7)
        state.publish_observation("chat_a", is_generating=True, now=8)
        state.publish_observation("chat_a", now=9)
        state.publish_observation("chat_a", now=10.49)
        self.assertEqual(self._settled_events(), [])
        idle = state.publish_observation("chat_a", now=10.5)
        self.assertEqual(received, [idle])
        self.assertEqual(idle["turnId"], "first")
        self.assertEqual(state.get_chat_snapshot("chat_a"), idle)
        state.publish_observation("chat_a", now=34)
        resumed = state.publish_observation("chat_a", is_generating=True, now=35)
        self.assertEqual(resumed["turnId"], "first")
        self.assertEqual(self._settled_events(), [{"type": "turn_settled", **idle}])

    def test_sequence_without_tab_wakes_sync_without_splitting_card(self):
        first = state.publish_observation(
            "chat_a", turn_id="0000000000000001", turn_prompt="继续", dom_turn_seq=1,
        )
        second = state.publish_observation(
            "chat_a", turn_id="0000000000000001", turn_prompt="继续", dom_turn_seq=2,
        )
        self.assertEqual(second["turnId"], first["turnId"])
        self.assertEqual(self._settled_events(), [])

    def test_stale_observation_cannot_trigger_sync(self):
        first = state.publish_observation(
            "chat_a", turn_id="0000000000000001", turn_prompt="新", observed_at=10,
            dom_turn_seq=1, tab_instance_id="tab",
        )
        self.events.clear()
        self.assertIsNone(state.publish_observation(
            "chat_a", turn_id="0000000000000002", turn_prompt="旧", observed_at=9,
            dom_turn_seq=2, tab_instance_id="tab",
        ))
        self.assertEqual(state.get_chat_snapshot("chat_a"), first)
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
        self.assertTrue(sm.evaluate(snap, now=10))
        self.assertFalse(sm.evaluate(replace(snap, is_generating=False), now=10.1))

    def test_uia_wide_reply_reaches_prompt_and_skips_permission(self):
        import ctypes
        from gemini_bridge.gembridge_ext import gemini_uia as uia

        # Document 1 has children 2..700, scanned from the end.
        properties = {
            2: {uia.UIA_NAME_PROP: "你说 旧问题"},
            3: {uia.UIA_NAME_PROP: "你说 继续"},
            4: {uia.UIA_AUTOMATION_ID_PROP: "user-query-content-42"},
            5: {uia.UIA_NAME_PROP: "你说 允许一次"},
            6: {uia.UIA_AUTOMATION_ID_PROP: "user-query-content-43"},
            7: {uia.UIA_CLASS_NAME_PROP: "thinking-header"},
            8: {uia.UIA_NAME_PROP: "正在等待你输入"},
            700: {uia.UIA_NAME_PROP: "Good response"},
        }
        released = []

        def vtable(_ptr, index, *_types):
            def read(_owner, *args):
                if index == 14:
                    result = 1000
                elif index == 5:
                    result = 700 if args[0].value == 1 else None
                else:
                    result = args[0].value - 1 if args[0].value > 2 else None
                ctypes.cast(args[-1], ctypes.POINTER(ctypes.c_void_p))[0] = result
                return 0
            return read

        args = (
            ctypes, None, ctypes.c_void_p(1), vtable, lambda p: released.append(p.value),
            lambda node, prop: properties.get(node.value, {}).get(prop, ""),
        )
        info = uia.uia_extract_latest_turn_info(*args, is_permission_choice=probe.permission_choice)
        self.assertEqual(info, ("你说 继续", True, True, 42))
        self.assertCountEqual(released, [*range(3, 701), 1000])
        self.assertTrue(uia.uia_is_generating(*args))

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
        state.publish_observation("chat_a", turn_id="same", activate=False)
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

    def test_cross_restart_repeated_prompt_uses_native_rid_without_epoch(self):
        first = state.publish_observation(
            "chat_restart", turn_id="aaaa1111bbbb2222", turn_prompt="继续", is_generating=True,
        )
        state.reset_turn_epoch_state(clear_snapshots=True)
        second = state.publish_observation(
            "chat_restart", turn_id="cccc3333dddd4444", turn_prompt="继续", is_generating=True,
        )
        self.assertEqual(first["turnId"], "aaaa1111bbbb2222")
        self.assertEqual(second["turnId"], "cccc3333dddd4444")
        self.assertNotIn("@", first["turnId"])
        self.assertNotIn("@", second["turnId"])
        self.assertNotEqual(first["turnId"], second["turnId"])

    def test_tool_start_preserves_confirmed_rid_and_returns_empty_while_pending(self):
        # Without confirmed RID, tool start never hashes prompt text.
        self.assertEqual(state.notify_turn_tool_start("chat_early", "新问题"), "")
        state.publish_observation(
            "chat_a", turn_id="1111222233334444", turn_prompt="旧问题", dom_turn_seq=5, tab_instance_id="t1",
        )
        self.assertEqual(state.notify_turn_tool_start("chat_a", "新问题"), "1111222233334444")
        # Advancing dom_turn_seq without RID enters pending and clears turnId.
        pending = state.publish_observation("chat_a", turn_prompt="新问题", dom_turn_seq=6, tab_instance_id="t1")
        self.assertEqual(pending["turnId"], "")
        self.assertEqual(pending["identityStatus"], "pending")
        self.assertEqual(state.notify_turn_tool_start("chat_a", "新问题"), "")
        # Explicit RID confirmation sticks.
        self.assertEqual(state.notify_turn_tool_start("chat_a", turn_id="5555666677778888"), "5555666677778888")
        self.assertEqual(state.publish_observation("chat_a")["turnId"], "5555666677778888")
        self.assertEqual(state.notify_turn_tool_start("chat_a"), "5555666677778888")
