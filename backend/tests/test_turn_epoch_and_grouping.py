"""Unit tests for Turn Epoch state machine, same-turnId grouping, and chatState passthrough."""
from __future__ import annotations

import os
import tempfile
import time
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

    def test_same_turn_id_never_splits_after_soft_seal_and_long_wait(self) -> None:
        base_ts = 1_760_000_000.0
        tid = probe.compute_turn_id("chat_1", "实现多引擎菜单并发布")
        activity = [
            _act(1, "read_file", base_ts, chat_id="chat_1", turn_id=tid, turn_prompt="实现多引擎菜单并发布"),
            _act(2, "workspace_memory_update", base_ts + 10, chat_id="chat_1", turn_id=tid, turn_prompt="实现多引擎菜单并发布"),
            _act(3, "git_ship", base_ts + 20, chat_id="chat_1", turn_id=tid, turn_prompt="实现多引擎菜单并发布"),
            _act(4, "agent_consult", base_ts + 25, chat_id="chat_1", turn_id=tid, turn_prompt="实现多引擎菜单并发布", job_id="me_100_abcd"),
            _act(5, "agent_job_status", base_ts + 150, chat_id="chat_1", turn_id=tid, turn_prompt="实现多引擎菜单并发布", job_id="me_100_abcd"),
            # 160s after git_ship (> 90s SEALED_IDLE_GAP_SECONDS)
            _act(6, "apply_patch", base_ts + 180, chat_id="chat_1", turn_id=tid, turn_prompt="实现多引擎菜单并发布"),
        ]
        res = build_ops_groups(
            [],
            activity,
            active_chat={"chatId": "chat_1", "turnId": tid, "isGenerating": True},
        )
        self.assertEqual(res["count"], 1, "Same chatId + turnId must stay in one card even after soft-seal + >90s wait")
        card = res["items"][0]
        self.assertEqual(card["turnId"], tid)
        self.assertTrue(card["isActive"], "Card must remain active while active_chat.isGenerating=True for same turnId")

    def test_soft_sealed_card_stays_active_while_generating_past_120s(self) -> None:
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

    def test_repeated_short_prompt_splits_after_4s_idle_settle(self) -> None:
        base = probe.compute_turn_id("chat_short", "好的")
        probe.set_cached_gemini_chat("chat_short", turn_prompt="好的", is_generating=True, now=100.0)
        tid1 = probe.get_active_gemini_chat()["turnId"]
        self.assertTrue(tid1.startswith(f"{base}@"))

        # Reply finishes: first idle observation at t=105.0 (< 4s -> not settled yet)
        probe.set_cached_gemini_chat("chat_short", turn_prompt="好的", is_generating=False, now=105.0)
        probe.set_cached_gemini_chat("chat_short", turn_prompt="好的", is_generating=False, now=108.0)
        # Still < 4s elapsed since idle_since_ts=105.0; resuming generation keeps tid1
        probe.set_cached_gemini_chat("chat_short", turn_prompt="好的", is_generating=True, now=108.5)
        self.assertEqual(probe.get_active_gemini_chat()["turnId"], tid1)

        # Now actually finish and stay idle >= 4.0s
        probe.set_cached_gemini_chat("chat_short", turn_prompt="好的", is_generating=False, now=110.0)
        probe.set_cached_gemini_chat("chat_short", turn_prompt="好的", is_generating=False, now=114.5)
        # Second "好的" starts generating -> must mint a new turnId
        probe.set_cached_gemini_chat("chat_short", turn_prompt="好的", is_generating=True, now=115.0)
        tid2 = probe.get_active_gemini_chat()["turnId"]
        self.assertNotEqual(tid2, tid1)
        self.assertTrue(tid2.startswith(f"{base}@"))

        # Verify ops_groups renders them as 2 distinct cards even if only 5s apart
        base_ts = 1_760_000_000.0
        res = build_ops_groups(
            [],
            [
                _act(1, "read_file", base_ts, chat_id="chat_short", turn_id=tid1, turn_prompt="好的"),
                _act(2, "read_file", base_ts + 5, chat_id="chat_short", turn_id=tid2, turn_prompt="好的"),
            ],
        )
        self.assertEqual(res["count"], 2)

    def test_non_consecutive_repeated_short_prompt_mints_new_turn_id(self) -> None:
        base = probe.compute_turn_id("chat_gap", "好的")
        probe.set_cached_gemini_chat("chat_gap", turn_prompt="好的", is_generating=True, now=100.0)
        tid1 = probe.get_active_gemini_chat()["turnId"]
        probe.set_cached_gemini_chat("chat_gap", turn_prompt="好的", is_generating=False, reply_settled=True, now=105.0)
        # Intermediate Q&A turn overwrites current base_tid in _CHAT_TURN_STATE
        probe.set_cached_gemini_chat("chat_gap", turn_prompt="刚刚缓存有接上么", is_generating=False, reply_settled=True, now=120.0)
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

    def test_explicit_busy_and_awaiting_consent_prevent_premature_settle(self) -> None:
        probe.set_cached_gemini_chat("chat_guard", turn_prompt="好的", is_generating=True, busy=True, now=200.0)
        tid1 = probe.get_active_gemini_chat()["turnId"]

        # Even after 10s with isGenerating=False, explicit busy=True blocks settle
        probe.set_cached_gemini_chat("chat_guard", turn_prompt="好的", is_generating=False, busy=True, now=201.0)
        probe.set_cached_gemini_chat("chat_guard", turn_prompt="好的", is_generating=False, busy=True, now=211.0)
        probe.set_cached_gemini_chat("chat_guard", turn_prompt="好的", is_generating=True, busy=True, now=212.0)
        self.assertEqual(probe.get_active_gemini_chat()["turnId"], tid1)

        # Release busy, but mark awaiting_consent=True -> still must not settle
        probe.set_cached_gemini_chat(
            "chat_guard", turn_prompt="好的", is_generating=False, awaiting_consent=True, busy=False, now=220.0
        )
        probe.set_cached_gemini_chat(
            "chat_guard", turn_prompt="好的", is_generating=False, awaiting_consent=True, busy=False, now=235.0
        )
        probe.set_cached_gemini_chat("chat_guard", turn_prompt="好的", is_generating=True, busy=False, now=236.0)
        self.assertEqual(probe.get_active_gemini_chat()["turnId"], tid1)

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

    def test_dom_turn_seq_multi_tab_reload_and_busy_do_not_false_split(self) -> None:
        probe.set_cached_gemini_chat(
            "chat_mt", turn_prompt="好的", is_generating=True, dom_turn_seq=1, tab_instance_id="tab_a", busy=False, now=310.0
        )
        tid1 = probe.get_active_gemini_chat()["turnId"]

        # Different tabInstanceId -> must only update recorded (tab, seq), never split
        probe.set_cached_gemini_chat(
            "chat_mt", turn_prompt="好的", is_generating=True, dom_turn_seq=5, tab_instance_id="tab_b", busy=False, now=311.0
        )
        self.assertEqual(probe.get_active_gemini_chat()["turnId"], tid1)

        # Sequence reset/decrease on same tab -> never split
        probe.set_cached_gemini_chat(
            "chat_mt", turn_prompt="好的", is_generating=True, dom_turn_seq=1, tab_instance_id="tab_b", busy=False, now=312.0
        )
        self.assertEqual(probe.get_active_gemini_chat()["turnId"], tid1)

        # Strictly increasing on same tab while busy=True -> never split
        probe.set_cached_gemini_chat(
            "chat_mt", turn_prompt="好的", is_generating=True, dom_turn_seq=2, tab_instance_id="tab_b", busy=True, now=313.0
        )
        self.assertEqual(probe.get_active_gemini_chat()["turnId"], tid1)

        # Once busy clears and same tab strictly increases -> splits cleanly
        probe.set_cached_gemini_chat(
            "chat_mt", turn_prompt="好的", is_generating=True, dom_turn_seq=3, tab_instance_id="tab_b", busy=False, now=314.0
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
        # Long 25s thinking gap with is_generating=False and reply_settled=False must NOT split while dom_turn_seq stays 10
        probe.set_cached_gemini_chat(
            "chat_seq_hold", turn_prompt="胶囊不变，算了", is_generating=False,
            reply_settled=False, dom_turn_seq=10, tab_instance_id="uia-desktop", now=525.0,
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

    def test_same_tab_same_dom_turn_seq_does_not_split_on_subagent_reply_settled_flicker(self) -> None:
        probe.set_cached_gemini_chat(
            "chat_subagent", turn_prompt="重新扫描调查所有文件", is_generating=True,
            dom_turn_seq=12, tab_instance_id="uia-desktop", now=600.0,
        )
        tid1 = probe.get_active_gemini_chat()["turnId"]
        # Subagent callback pause: reply_settled briefly flickers True while dom_turn_seq stays 12.
        probe.set_cached_gemini_chat(
            "chat_subagent", turn_prompt="重新扫描调查所有文件", is_generating=False,
            reply_settled=True, dom_turn_seq=12, tab_instance_id="uia-desktop", now=620.0,
        )
        # Main chat resumes generating on the exact same dom_turn_seq -> must keep tid1.
        probe.set_cached_gemini_chat(
            "chat_subagent", turn_prompt="重新扫描调查所有文件", is_generating=True,
            reply_settled=False, dom_turn_seq=12, tab_instance_id="uia-desktop", now=635.0,
        )
        self.assertEqual(probe.get_active_gemini_chat()["turnId"], tid1)

    def test_reply_settled_labels_exclude_codeblock_copy_buttons(self) -> None:
        self.assertNotIn("复制", probe._REPLY_SETTLED_LABELS)
        self.assertNotIn("copy", probe._REPLY_SETTLED_LABELS)
        self.assertIn("答得好", probe._REPLY_SETTLED_LABELS)
        self.assertIn("good response", probe._REPLY_SETTLED_LABELS)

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

    def test_no_turn_id_fallback_preserves_90s_soft_seal(self) -> None:
        base_ts = 1_760_000_000.0
        activity = [
            _act(1, "git_ship", base_ts, chat_id="chat_legacy", turn_id="", turn_prompt=""),
            _act(2, "read_file", base_ts + 100, chat_id="chat_legacy", turn_id="", turn_prompt=""),
        ]
        res = build_ops_groups([], activity)
        self.assertEqual(res["count"], 2, "Legacy steps without turnId must still split after 90s soft-seal")

    def test_store_active_call_guard_and_notify_turn_tool_start(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "control.sqlite3"
            store = Store(db_path, persistent_pool=False)
            try:
                probe.set_cached_gemini_chat("chat_store", turn_prompt="好的", is_generating=True, now=400.0)
                tid1 = probe.get_active_gemini_chat()["turnId"]
                with store.tx() as db:
                    call_id = store.start_tool_call(
                        db, "inst1", "proj_a", "read_file", chat_path="/app/chat_store"
                    )
                # While call_id is in active_tool_calls, explicit busy from Store prevents settle
                self.assertTrue(store._has_active_turn_work("chat_store"))
                probe.set_cached_gemini_chat(
                    "chat_store", turn_prompt="好的", is_generating=False,
                    busy=store._has_active_turn_work("chat_store"), now=401.0,
                )
                probe.set_cached_gemini_chat(
                    "chat_store", turn_prompt="好的", is_generating=False,
                    busy=store._has_active_turn_work("chat_store"), now=410.0,
                )
                probe.set_cached_gemini_chat(
                    "chat_store", turn_prompt="好的", is_generating=True,
                    busy=store._has_active_turn_work("chat_store"), now=411.0,
                )
                self.assertEqual(probe.get_active_gemini_chat()["turnId"], tid1)

                # Even if settled flag were set elsewhere, starting a concurrent tool call while busy=True never splits
                probe.set_cached_gemini_chat(
                    "chat_store", turn_prompt="好的", is_generating=False, reply_settled=True, busy=False, now=412.0,
                )
                with store.tx() as db:
                    call_id_concurrent = store.start_tool_call(
                        db, "inst1", "proj_a", "read_file", chat_path="/app/chat_store"
                    )
                    row_concurrent = Store.tool_call(db, "inst1", call_id_concurrent)
                self.assertIsNotNone(row_concurrent)
                self.assertEqual(row_concurrent["turn_id"], tid1)
                store.finish_tool_call("inst1", call_id_concurrent, "succeeded")

                # Close all active tool calls, settle via reply_settled, then next start_tool_call mints new turnId
                store.finish_tool_call("inst1", call_id, "succeeded")
                self.assertFalse(store._has_active_turn_work("chat_store"))
                probe.set_cached_gemini_chat(
                    "chat_store", turn_prompt="好的", is_generating=False, reply_settled=True,
                    busy=store._has_active_turn_work("chat_store"), now=415.0,
                )
                with store.tx() as db:
                    call_id_2 = Store.start_tool_call(
                        db, "inst1", "proj_a", "read_file", chat_path="/app/chat_store"
                    )
                    row2 = Store.tool_call(db, "inst1", call_id_2)
                self.assertIsNotNone(row2)
                self.assertNotEqual(row2["turn_id"], tid1)
                self.assertTrue(str(row2["turn_id"]).startswith(f"{tid1.partition('@')[0]}@"))
            finally:
                store.close()

    def test_native_host_dashboard_get_ingests_chat_state(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            # Invalid chatState type rejected
            bad = native_host.dispatch(
                {"v": 1, "op": "dashboard.get", "chatPath": "/app/chat_nh", "chatState": "bad"},
                directory=state_dir,
            )
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["error"]["code"], "invalid_request")

            # Valid chatState ingested into gemini_chat_probe
            ok1 = native_host.dispatch(
                {
                    "v": 1,
                    "op": "dashboard.get",
                    "chatPath": "/app/chat_nh",
                    "chatState": {
                        "chatId": "chat_nh",
                        "chatTitle": "扩展透传测试",
                        "turnPrompt": "继续",
                        "isGenerating": True,
                        "awaitingConsent": False,
                        "domTurnSeq": 1,
                        "tabInstanceId": "tab_nh",
                    },
                },
                directory=state_dir,
            )
            self.assertTrue(ok1["ok"])
            snap1 = probe.get_active_gemini_chat()
            self.assertEqual(snap1["chatId"], "chat_nh")
            self.assertTrue(snap1["isGenerating"])
            tid1 = snap1["turnId"]
            base_nh = probe.compute_turn_id("chat_nh", "继续")
            self.assertTrue(tid1.startswith(f"{base_nh}@"))

            # Next turn with same prompt + same tabInstanceId + incremented domTurnSeq -> new turnId immediately
            ok2 = native_host.dispatch(
                {
                    "v": 1,
                    "op": "dashboard.get",
                    "chatPath": "/app/chat_nh",
                    "chatState": {
                        "chatId": "chat_nh",
                        "turnPrompt": "继续",
                        "isGenerating": True,
                        "awaitingConsent": False,
                        "domTurnSeq": 2,
                        "tabInstanceId": "tab_nh",
                    },
                },
                directory=state_dir,
            )
            self.assertTrue(ok2["ok"])
            snap2 = probe.get_active_gemini_chat()
            self.assertNotEqual(snap2["turnId"], tid1)
            self.assertTrue(snap2["turnId"].startswith(f"{base_nh}@"))

    def test_cross_process_ext_chat_state_file_sync(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            with mock.patch.dict(os.environ, {"GEMINI_BRIDGE_STATE_DIR": str(state_dir)}):
                res1 = native_host.dispatch(
                    {
                        "v": 1,
                        "op": "dashboard.get",
                        "chatPath": "/app/chat_xproc",
                        "chatState": {
                            "chatId": "chat_xproc",
                            "chatTitle": "跨进程测试",
                            "turnPrompt": "继续",
                            "isGenerating": True,
                            "awaitingConsent": False,
                            "domTurnSeq": 1,
                            "tabInstanceId": "tab_xp",
                        },
                    },
                    directory=state_dir,
                )
                self.assertTrue(res1["ok"])
                self.assertTrue((state_dir / "ext_chat_state.json").is_file())

                # Simulate separate MCP/HUD process with empty in-memory cache
                probe.clear_cached_gemini_chat()
                self.assertIsNone(probe.peek_cached_gemini_chat())
                snap1 = probe.get_active_gemini_chat()
                self.assertIsNotNone(snap1)
                self.assertEqual(snap1["chatId"], "chat_xproc")
                self.assertTrue(snap1["isGenerating"])
                tid1 = snap1["turnId"]
                base_xp = probe.compute_turn_id("chat_xproc", "继续")
                self.assertTrue(tid1.startswith(f"{base_xp}@"))

                # Simulate native_host writing domTurnSeq=2 to disk without touching Process B memory
                probe.persist_extension_chat_state(
                    state_dir,
                    {
                        "chatId": "chat_xproc",
                        "turnPrompt": "继续",
                        "isGenerating": True,
                        "awaitingConsent": False,
                        "domTurnSeq": 2,
                        "tabInstanceId": "tab_xp",
                    },
                    chat_path="/app/chat_xproc",
                )
                snap2 = probe.get_active_gemini_chat()
                self.assertNotEqual(snap2["turnId"], tid1)
                self.assertTrue(snap2["turnId"].startswith(f"{base_xp}@"))

    def test_store_guard_chat_isolation_and_fail_closed_on_db_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "control.sqlite3"
            store = Store(db_path, persistent_pool=False)
            try:
                now = time.time()
                with store.tx() as db:
                    db.execute(
                        "INSERT INTO chat_sessions(cid,chat_path,token,mode,revision) VALUES (?,?,?,?,1)",
                        ("conn_a", "/app/chat_a", "tok_a", "inherit"),
                    )
                    db.execute(
                        """INSERT INTO approvals(id,instance,cid,project,action,targets,impact,diff,args,snapshot,
                           revision,created,expires,status,compact_result,omit_diff,session_token)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,0,?)""",
                        ("appr_a", "inst1", "conn_a", "proj_a", "run_command", "[]", "cmd", "", "{}", "{}",
                         1, now, now + 300, "pending", "tok_a"),
                    )
                self.assertTrue(store._has_active_turn_work("chat_a"))
                self.assertFalse(store._has_active_turn_work("chat_b"), "Chat A approval must not pollute Chat B")

                # Fail-closed on SQLite error
                with mock.patch.object(store, "read_snapshot", side_effect=RuntimeError("sqlite locked")):
                    self.assertTrue(store._has_active_turn_work("chat_b"))

                # Global weakref guard registry has been completely eliminated
                self.assertFalse(hasattr(probe, "_TURN_ACTIVITY_GUARDS"))
                self.assertFalse(hasattr(probe, "register_turn_activity_guard"))
                self.assertFalse(hasattr(probe, "unregister_turn_activity_guard"))
                self.assertFalse(hasattr(store, "_register_turn_activity_guard"))

                # native_host extension ingestion passes store._has_active_turn_work(cid) as explicit busy
                probe.set_cached_gemini_chat(
                    "chat_a", turn_prompt="继续", is_generating=True, dom_turn_seq=1, tab_instance_id="tab_a", now=600.0
                )
                tid_a = probe.get_active_gemini_chat()["turnId"]
                native_host._ingest_extension_chat_state(
                    {
                        "chatId": "chat_a",
                        "turnPrompt": "继续",
                        "isGenerating": True,
                        "domTurnSeq": 2,
                        "tabInstanceId": "tab_a",
                    },
                    directory=Path(td),
                    store=store,
                )
                self.assertEqual(probe.get_active_gemini_chat()["turnId"], tid_a)
            finally:
                store.close()

    def test_store_event_hybrid_method_and_callable_busy_probe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "control.sqlite3"
            store = Store(db_path, persistent_pool=False)
            try:
                probe.set_cached_gemini_chat(
                    "chat_evt", turn_prompt="继续修复", is_generating=True, now=700.0
                )
                expected_tid = probe.get_active_gemini_chat()["turnId"]

                # Both instance call (store.event) and class call (Store.event) must succeed
                # on an idle DB without AttributeError on _has_running_multi_engine_work.
                with store.tx() as db:
                    store.event(db, "aid1", "conn_1", "proj_a", "read_file", "ok", "summary1")
                    Store.event(db, "aid2", "conn_1", "proj_a", "read_file", "ok", "summary2")

                with store.tx() as db:
                    rows = db.execute(
                        "SELECT summary, chat_id, turn_id FROM activity ORDER BY rowid ASC"
                    ).fetchall()
                self.assertEqual(len(rows), 2)
                for row in rows:
                    self.assertEqual(row["chat_id"], "chat_evt")
                    self.assertEqual(row["turn_id"], expected_tid)

                # Callable busy argument is evaluated with the resolved chatId
                seen_cids: list[str] = []

                def _busy_cb(cid: str) -> bool:
                    seen_cids.append(cid)
                    return True

                probe.set_cached_gemini_chat(
                    "chat_evt", turn_prompt="继续修复", is_generating=False, busy=_busy_cb, now=701.0
                )
                probe.set_cached_gemini_chat(
                    "chat_evt", turn_prompt="继续修复", is_generating=False, busy=_busy_cb, now=720.0
                )
                probe.set_cached_gemini_chat(
                    "chat_evt", turn_prompt="继续修复", is_generating=True, busy=_busy_cb, now=721.0
                )
                self.assertEqual(seen_cids, ["chat_evt", "chat_evt", "chat_evt"])
                self.assertEqual(probe.get_active_gemini_chat(busy=_busy_cb)["turnId"], expected_tid)
                self.assertEqual(seen_cids[-1], "chat_evt")
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
