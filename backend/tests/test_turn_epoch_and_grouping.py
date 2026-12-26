"""Turn identity, tool attribution and card grouping."""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from gemini_bridge import native_host
from gemini_bridge.control_store import Store
from gemini_bridge.gembridge_ext import gemini_chat_probe as probe
from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _act(
    seq: int,
    action: str,
    ts: float,
    *,
    chat_id: str = "chat_demo",
    turn_id: str = "",
    turn_prompt: str = "",
    status: str = "succeeded",
    summary: str = "",
    job_id: str = "",
    project_id: str = "proj_a",
    conn_id: str = "conn_1",
) -> dict:
    row = {
        "id": str(seq),
        "callId": f"call_{seq}",
        "action": action,
        "status": status,
        "createdAt": _iso(ts),
        "startedAt": _iso(ts),
        "summary": summary or action,
        "log": "",
        "projectId": project_id,
        "connectionId": conn_id,
        "chatId": chat_id,
        "turnId": turn_id,
        "turnPrompt": turn_prompt,
    }
    if job_id:
        row["jobId"] = job_id
    return row


class TestTurnEpochAndGrouping(unittest.TestCase):
    def setUp(self) -> None:
        probe.clear_cached_gemini_chat()
        probe.reset_turn_epoch_state()

    def tearDown(self) -> None:
        probe.clear_cached_gemini_chat()
        probe.reset_turn_epoch_state()

    def test_same_turn_id_never_splits_after_long_wait(self) -> None:
        base_ts = 1_760_000_000.0
        tid = probe.compute_turn_id("chat_1", "实现多引擎菜单并发布")
        activity = [
            _act(1, "read_file", base_ts, chat_id="chat_1", turn_id=tid, turn_prompt="实现多引擎菜单并发布"),
            _act(2, "workspace_memory_update", base_ts + 10, chat_id="chat_1", turn_id=tid, turn_prompt="实现多引擎菜单并发布"),
            _act(3, "git_ship", base_ts + 20, chat_id="chat_1", turn_id=tid, turn_prompt="实现多引擎菜单并发布"),
            _act(4, "agent_consult", base_ts + 25, chat_id="chat_1", turn_id=tid, turn_prompt="实现多引擎菜单并发布", job_id="me_100_abcd"),
            _act(5, "agent_job_status", base_ts + 150, chat_id="chat_1", turn_id=tid, turn_prompt="实现多引擎菜单并发布", job_id="me_100_abcd"),
            _act(6, "apply_patch", base_ts + 1800, chat_id="chat_1", turn_id=tid, turn_prompt="实现多引擎菜单并发布"),
        ]
        res = build_ops_groups(
            [],
            activity,
            active_chat={"chatId": "chat_1", "turnId": tid, "isGenerating": True},
        )
        self.assertEqual(res["count"], 1)
        card = res["items"][0]
        self.assertEqual(card["turnId"], tid)
        self.assertTrue(card["isActive"], "Card must remain active while active_chat.isGenerating=True for same turnId")

    def test_card_stays_active_while_generating_after_git_ship(self) -> None:
        old_ts = 1_760_000_000.0
        tid = probe.compute_turn_id("chat_active", "分批提交后继续审核")
        activity = [
            _act(1, "git_ship", old_ts, chat_id="chat_active", turn_id=tid, turn_prompt="分批提交后继续审核"),
        ]
        res = build_ops_groups(
            [],
            activity,
            active_chat={"chatId": "chat_active", "turnId": tid, "isGenerating": True},
        )
        self.assertEqual(res["count"], 1)
        self.assertTrue(res["items"][0]["isActive"])

    def test_agent_job_status_advances_newest_ts_for_checkpoints_and_order(self) -> None:
        base_ts = 1_760_000_000.0
        tid_a = probe.compute_turn_id("chat_order", "长耗时子引擎任务")
        tid_b = probe.compute_turn_id("chat_order", "中间短任务")
        activity = [
            _act(1, "agent_delegate", base_ts, chat_id="chat_order", turn_id=tid_a, turn_prompt="长耗时子引擎任务", job_id="me_200_1234"),
            _act(2, "read_file", base_ts + 50, chat_id="chat_order", turn_id=tid_b, turn_prompt="中间短任务"),
            _act(3, "agent_job_status", base_ts + 200, chat_id="chat_order", turn_id=tid_a, turn_prompt="长耗时子引擎任务", job_id="me_200_1234"),
        ]
        cp = {
            "id": "cp_late",
            "project": "proj_a",
            "action": "apply_patch",
            "createdAt": _iso(base_ts + 195),
            "files": [{"path": "backend/a.py"}],
        }
        res = build_ops_groups([], activity, checkpoints=[cp])
        self.assertEqual(res["count"], 2)
        # Group A's _newestTs was advanced to base_ts+200 by agent_job_status, so it sorts first and captures cp_late.
        self.assertEqual(res["items"][0]["turnId"], tid_a)
        self.assertIn("cp_late", res["items"][0]["checkpointIds"])

    def test_long_thinking_pause_without_sequence_keeps_card(self) -> None:
        probe.set_cached_gemini_chat("chat_short", turn_prompt="好的", is_generating=True, now=100)
        first = probe.get_active_gemini_chat()["turnId"]
        probe.set_cached_gemini_chat("chat_short", now=101)
        probe.set_cached_gemini_chat("chat_short", now=126)
        self.assertEqual(probe.notify_turn_tool_start("chat_short", "好的"), first)
        probe.set_cached_gemini_chat("chat_short", turn_prompt="好的", is_generating=True, now=127)
        self.assertEqual(probe.get_active_gemini_chat()["turnId"], first)

    def test_non_consecutive_repeated_short_prompt_mints_new_turn_id(self) -> None:
        base = probe.compute_turn_id("chat_gap", "好的")
        probe.set_cached_gemini_chat("chat_gap", turn_prompt="好的", is_generating=True, now=100.0)
        tid1 = probe.get_active_gemini_chat()["turnId"]
        probe.set_cached_gemini_chat("chat_gap", turn_prompt="好的", is_generating=False, now=105.0)
        probe.set_cached_gemini_chat("chat_gap", turn_prompt="刚刚缓存有接上么", is_generating=False, now=120.0)
        # Later turn repeats "好的" -> must mint a new epoch turnId instead of reusing tid1
        probe.set_cached_gemini_chat("chat_gap", turn_prompt="好的", is_generating=True, now=140.0)
        tid2 = probe.get_active_gemini_chat()["turnId"]
        self.assertNotEqual(tid2, tid1)
        self.assertTrue(tid2.startswith(f"{base}@"))

        base_ts = 1_760_000_000.0
        res = build_ops_groups(
            [],
            [
                _act(1, "read_file", base_ts, chat_id="chat_gap", turn_id=tid1, turn_prompt="好的"),
                _act(2, "read_file", base_ts + 40, chat_id="chat_gap", turn_id=tid2, turn_prompt="好的"),
            ],
        )
        self.assertEqual(res["count"], 2)

    def test_dom_turn_seq_change_splits_immediately_with_zero_delay(self) -> None:
        probe.set_cached_gemini_chat(
            "chat_dom", turn_prompt="好的", is_generating=True, dom_turn_seq=1, tab_instance_id="tab_dom", now=300.0
        )
        tid1 = probe.get_active_gemini_chat()["turnId"]

        # Same prompt, same tabInstanceId, strictly increasing dom_turn_seq -> new turnId immediately
        probe.set_cached_gemini_chat(
            "chat_dom", turn_prompt="好的", is_generating=True, dom_turn_seq=2, tab_instance_id="tab_dom", now=300.0
        )
        tid2 = probe.get_active_gemini_chat()["turnId"]
        self.assertNotEqual(tid2, tid1)
        self.assertTrue(tid2.startswith(f"{tid1.partition('@')[0]}@"))

    def test_dom_turn_seq_rebases_after_tab_switch_and_reload(self) -> None:
        probe.set_cached_gemini_chat(
            "chat_mt", turn_prompt="好的", is_generating=True, dom_turn_seq=1, tab_instance_id="tab_a", now=310.0
        )
        tid1 = probe.get_active_gemini_chat()["turnId"]

        # Different tabInstanceId -> must only update recorded (tab, seq), never split
        probe.set_cached_gemini_chat(
            "chat_mt", turn_prompt="好的", is_generating=True, dom_turn_seq=5, tab_instance_id="tab_b", now=311.0
        )
        self.assertEqual(probe.get_active_gemini_chat()["turnId"], tid1)

        # Sequence reset/decrease on same tab -> never split
        probe.set_cached_gemini_chat(
            "chat_mt", turn_prompt="好的", is_generating=True, dom_turn_seq=1, tab_instance_id="tab_b", now=312.0
        )
        self.assertEqual(probe.get_active_gemini_chat()["turnId"], tid1)

        probe.set_cached_gemini_chat(
            "chat_mt", turn_prompt="好的", is_generating=True, dom_turn_seq=2, tab_instance_id="tab_b", now=313.0
        )
        tid2 = probe.get_active_gemini_chat()["turnId"]
        self.assertNotEqual(tid2, tid1)
        self.assertTrue(tid2.startswith(f"{tid1.partition('@')[0]}@"))

    def test_same_tab_same_dom_turn_seq_does_not_idle_split(self) -> None:
        probe.set_cached_gemini_chat(
            "chat_seq_hold", turn_prompt="胶囊不变，算了", is_generating=True,
            dom_turn_seq=10, tab_instance_id="uia-desktop", now=500.0,
        )
        tid1 = probe.get_active_gemini_chat()["turnId"]
        probe.set_cached_gemini_chat("chat_seq_hold", is_generating=False, now=500.5)
        probe.set_cached_gemini_chat(
            "chat_seq_hold", turn_prompt="胶囊不变，算了", is_generating=False,
            dom_turn_seq=10, tab_instance_id="uia-desktop", now=525.0,
        )
        self.assertEqual(probe.notify_turn_tool_start("chat_seq_hold", "胶囊不变，算了"), tid1)
        # Once dom_turn_seq advances to 11, it splits immediately
        probe.set_cached_gemini_chat(
            "chat_seq_hold", turn_prompt="胶囊不变，算了", is_generating=True,
            dom_turn_seq=11, tab_instance_id="uia-desktop", now=530.0,
        )
        tid2 = probe.get_active_gemini_chat()["turnId"]
        self.assertNotEqual(tid2, tid1)
        self.assertTrue(tid2.startswith(f"{tid1.partition('@')[0]}@"))

    def test_late_completed_agent_job_status_does_not_bump_old_card_to_top(self) -> None:
        base_ts = 1_760_000_000.0
        tid_a = probe.compute_turn_id("chat_late", "很久之前的任务")
        tid_b = probe.compute_turn_id("chat_late", "较新的任务")
        activity = [
            _act(1, "agent_delegate", base_ts, chat_id="chat_late", turn_id=tid_a, turn_prompt="很久之前的任务", job_id="me_old_1"),
            _act(2, "read_file", base_ts + 100, chat_id="chat_late", turn_id=tid_b, turn_prompt="较新的任务"),
            _act(3, "agent_job_status", base_ts + 3600, chat_id="chat_late", turn_id=tid_a, turn_prompt="很久之前的任务", job_id="me_old_1"),
        ]
        res = build_ops_groups([], activity)
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["items"][0]["turnId"], tid_b, "Stale completed agent_job_status >1800s later must not pull old card above newer card")

    def test_legacy_gap_and_no_generating_guess(self) -> None:
        activity = [
            _act(1, "git_ship", 1000, turn_prompt="旧记录"),
            _act(2, "file_access_scope", 1600),
            _act(3, "read_file", 2201),
        ]
        with mock.patch("gemini_bridge.gembridge_ext.ops_groups.time.time", return_value=2202):
            result = build_ops_groups([], activity, active_chat={"chatId": "chat_demo", "isGenerating": True})
        self.assertEqual([card["stepCount"] for card in result["items"]], [1, 2])
        self.assertEqual(result["activeCount"], 0)

    def test_interleaved_turns_rejoin_by_chat_and_turn(self) -> None:
        result = build_ops_groups([], [
            _act(1, "read_file", 1000, turn_id="A"),
            _act(2, "read_file", 1001, turn_id="B"),
            _act(3, "read_file", 1002, turn_id="A", chat_id="other"),
            _act(4, "read_file", 2000, turn_id="A", conn_id="reconnected"),
        ])
        self.assertEqual(result["count"], 3)
        self.assertEqual([s["id"] for s in result["items"][0]["steps"]], ["1", "4"])

    def test_missing_chat_keeps_distinct_turn_ids_separate(self) -> None:
        result = build_ops_groups([], [
            _act(1, "read_file", 1000, chat_id=""),
            _act(2, "read_file", 1001, chat_id="", turn_id="A"),
            _act(3, "read_file", 1002, chat_id="", turn_id="B"),
        ])
        self.assertEqual([card["turnId"] for card in result["items"]], ["B", "A"])

    def test_running_tool_does_not_block_next_turn(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = Store(Path(td) / "control.sqlite3", persistent_pool=False)
            try:
                def start(seq):
                    probe.set_cached_gemini_chat(
                        "chat_store", turn_prompt="好的", dom_turn_seq=seq, tab_instance_id="tab",
                    )
                    with store.tx() as db:
                        key = store.start_tool_call(db, "inst1", "proj_a", "read_file", chat_path="/app/chat_store")
                        return Store.tool_call(db, "inst1", key)["turn_id"]

                with mock.patch.object(probe, "get_active_gemini_chat", wraps=probe.get_active_gemini_chat) as fetch:
                    first = start(1)
                    self.assertTrue(first)
                    self.assertEqual(start(1), first)
                    self.assertNotEqual(start(2), first)
                    self.assertEqual(fetch.call_args_list, [mock.call(max_age=0.25)] * 3)
            finally:
                store.close()

    def test_dashboard_does_not_overwrite_desktop_observation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            probe.set_cached_gemini_chat("desktop", turn_prompt="继续")
            before = probe.peek_cached_gemini_chat()
            reply = native_host.dispatch(
                {"v": 1, "op": "dashboard.get", "chatPath": "/app/other", "chatState": {"chatId": "other"}},
                directory=Path(td),
            )
            self.assertTrue(reply["ok"])
            self.assertEqual(probe.peek_cached_gemini_chat(), before)

    def test_store_events_without_call_do_not_inherit_foreground(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = Store(Path(td) / "control.sqlite3", persistent_pool=False)
            try:
                probe.set_cached_gemini_chat("chat_evt", "前台", turn_prompt="继续修复", is_generating=True)
                with store.tx() as db, mock.patch.object(probe, "get_active_gemini_chat") as fetch:
                    store.event(db, None, "conn", "p", "policy.save", "ok", "saved")
                    Store.event(db, "a", "conn", "p", "read_file", "expired", "expired")
                    fetch.assert_not_called()
                    rows = db.execute("SELECT chat_id, chat_title, turn_id, turn_prompt FROM activity").fetchall()
                    self.assertEqual([tuple(row) for row in rows], [(None,) * 4] * 2)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
