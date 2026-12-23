"""Phase 1 tests for SQLite indexes, lightweight HUD queries, hud.batch ETag, and ApprovalWatcher."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gemini_bridge import desktop_ui, native_host
from gemini_bridge.control_store import Store
from gemini_bridge.gembridge_ext import hub_bridge, hub_hud_ops, multi_engine, ops_groups, task_progress
from gemini_bridge.gembridge_ext.checkpoints import CheckpointStore


class TestHudPerfPhase1(unittest.TestCase):
    def test_secondary_indexes_created(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "control.sqlite3"
            Store(db_path)
            conn = sqlite3.connect(db_path)
            try:
                indexes = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='index'"
                    ).fetchall()
                }
                expected = {
                    "idx_approvals_status_expires",
                    "idx_approvals_created",
                    "idx_activity_chat_seq",
                    "idx_activity_turn_id",
                    "idx_activity_aid",
                    "idx_activity_call_id",
                    "idx_engine_usage_project_ts",
                    "idx_engine_usage_started_ts",
                    "idx_engine_usage_running",
                }
                self.assertTrue(expected.issubset(indexes), f"Missing indexes: {expected - indexes}")

                app_cols = [
                    row[2] for row in conn.execute("PRAGMA index_info(idx_approvals_status_expires)").fetchall()
                ]
                self.assertEqual(app_cols, ["status", "expires"])

                eu_cols = [
                    row[2] for row in conn.execute("PRAGMA index_info(idx_engine_usage_project_ts)").fetchall()
                ]
                self.assertEqual(eu_cols, ["project_id", "finished_ts"])
            finally:
                conn.close()

    def test_activity_and_engine_usage_lightweight_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "control.sqlite3")
            store.sync_links("inst-1", {"cid-1": "Gemini · demo"})
            with store.tx() as db:
                db.execute(
                    """INSERT INTO activity
                       (aid, cid, project, action, status, created, summary, log, job_id, chat_id, chat_title, turn_id, turn_prompt, call_id, started)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        "aid-1", "cid-1", "demo", "run_command", "ok", 1700000010.0,
                        "ran unit tests", "X" * 4096, "job-1", "chat-1", "Chat Title",
                        "turn-1", "please run tests", "call-1", 1700000005.0,
                    ),
                )
            store.record_engine_usage({
                "jobId": "me_1700000001_abcd12",
                "engine": "codex",
                "model": "gpt-5.4",
                "effort": "medium",
                "readonly": False,
                "projectId": "demo",
                "status": "completed",
                "startedTs": 1700000001.0,
                "finishedTs": 1700000009.0,
                "durationMs": 8000,
                "tokenUsage": {"inputTokens": 100, "outputTokens": 50, "totalTokens": 150},
                "summaryPreview": "S" * 2048,
                "promptPreview": "P" * 2048,
                "assistantPreview": "A" * 2048,
                "changedFiles": ["a.py"],
            })
            store.update_engine_usage_title("me_1700000001_abcd12", "轻量测试标题", "small", "ready")

            # activity(include_log=False) drops log while keeping core metadata
            act_light = store.activity(None, limit=10, include_log=False)["items"]
            self.assertEqual(len(act_light), 1)
            self.assertEqual(act_light[0]["log"], "")
            self.assertEqual(act_light[0]["summary"], "ran unit tests")
            self.assertEqual(act_light[0]["chatId"], "chat-1")
            self.assertEqual(act_light[0]["turnId"], "turn-1")
            self.assertEqual(act_light[0]["jobId"], "job-1")

            # activity(include_log=True) default preserves full log
            act_full = store.activity(None, limit=10)["items"]
            self.assertEqual(act_full[0]["log"], "X" * 4096)

            # Soft-seal / agent actions keep up to 256-char log prefix when include_log=False
            with store.tx() as db:
                db.execute(
                    """INSERT INTO activity
                       (aid, cid, project, action, status, created, summary, log, job_id, chat_id, chat_title, turn_id, turn_prompt, call_id, started)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        "aid-git", "cid-1", "demo", "git_exec", "ok", 1700000012.0,
                        "git commit", "committed " + ("Z" * 512), "", "chat-1", "Chat Title",
                        "turn-1", "please commit", "call-2", 1700000011.0,
                    ),
                )
            act_light2 = store.activity(None, limit=10, include_log=False)["items"]
            git_item = next(item for item in act_light2 if item["action"] == "git_exec")
            self.assertEqual(len(git_item["log"]), 256)
            self.assertTrue(git_item["log"].startswith("committed "))

            # list_engine_usage(include_previews=False) drops preview texts while keeping metadata
            usage_light = store.list_engine_usage(
                limit=10, include_handoff_content=True, include_previews=False
            )
            self.assertEqual(len(usage_light), 1)
            self.assertEqual(usage_light[0]["summaryPreview"], "")
            self.assertEqual(usage_light[0]["promptPreview"], "")
            self.assertEqual(usage_light[0]["assistantPreview"], "")
            self.assertEqual(usage_light[0]["jobId"], "me_1700000001_abcd12")
            self.assertEqual(usage_light[0]["model"], "gpt-5.4")
            self.assertEqual(usage_light[0]["uiTitle"], "轻量测试标题")
            self.assertEqual(usage_light[0]["changedFiles"], ["a.py"])
            self.assertEqual(usage_light[0]["tokenUsage"]["totalTokens"], 150)

            # list_engine_usage(include_previews=True) default preserves full previews
            usage_full = store.list_engine_usage(limit=10, include_handoff_content=True)
            self.assertEqual(usage_full[0]["summaryPreview"], "S" * 2048)
            self.assertEqual(usage_full[0]["promptPreview"], "P" * 2048)
            self.assertEqual(usage_full[0]["assistantPreview"], "A" * 2048)

    def test_hud_batch_timeline_opt_in_and_etag_short_circuit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            instance = "inst-hud"
            store = Store(state / "control.sqlite3")
            with store.tx() as db:
                db.execute("INSERT INTO catalogs VALUES (?, ?)", (instance, '{"projects": {}}'))
                store.start_tool_call(
                    db, instance, "demo", "read_file", chat_path="/app/chat_1", turn_id="turn_1",
                )
            target = state / "sample.py"
            target.write_text("x = 1\n", encoding="utf-8")
            CheckpointStore(state / "checkpoints").capture(
                [target], project="demo", chat_id="chat_1", turn_id="turn_1",
            )

            with (
                patch.object(native_host, "health", return_value=(instance, {"origin": instance})),
                patch.object(multi_engine, "get_multi_engine_manager") as manager,
                patch.object(hub_hud_ops, "_active_chat_for_hud", return_value={"chatId": "chat_1", "turnId": "turn_1", "isGenerating": False}),
            ):
                manager.return_value.list_jobs.return_value = []

                # 1. Default hud_batch skips build_unified_timeline and returns stateVersion
                with (
                    patch.object(task_progress, "build_unified_timeline", wraps=task_progress.build_unified_timeline) as tl_mock,
                    patch.object(hub_hud_ops, "load_hud_max_items", wraps=hub_hud_ops.load_hud_max_items) as max_mock,
                ):
                    res_default = hub_bridge._hud_batch(state, {"limit": 10, "lang": "zh-CN"})
                    tl_mock.assert_not_called()
                    self.assertEqual(max_mock.call_count, 1)
                self.assertIsNone(res_default["timeline"])
                self.assertIsNotNone(res_default["ops"])
                ver1 = res_default.get("stateVersion")
                self.assertTrue(isinstance(ver1, str) and ver1.startswith("v1:"))

                # 2. ifNoneMatch matching current stateVersion short-circuits with unchanged=True
                with (
                    patch.object(native_host, "dashboard") as dash_mock,
                    patch.object(ops_groups, "build_ops_groups") as ops_mock,
                    patch.object(task_progress, "build_unified_timeline") as tl_mock2,
                ):
                    res_304 = hub_bridge._hud_batch(
                        state, {"limit": 10, "lang": "zh-CN", "ifNoneMatch": ver1}
                    )
                    self.assertEqual(res_304, {"unchanged": True, "stateVersion": ver1})
                    dash_mock.assert_not_called()
                    ops_mock.assert_not_called()
                    tl_mock2.assert_not_called()

                # 3. includeTimeline=True computes timeline and produces a distinct stateVersion
                with patch.object(task_progress, "build_unified_timeline", wraps=task_progress.build_unified_timeline) as tl_mock3:
                    res_tl = hub_bridge._hud_batch(
                        state, {"limit": 10, "lang": "zh-CN", "includeTimeline": True}
                    )
                    tl_mock3.assert_called_once()
                self.assertIsNotNone(res_tl["timeline"])
                self.assertNotEqual(res_tl["stateVersion"], ver1)

                # 4. After DB mutation, stale ifNoneMatch does NOT short-circuit
                store.record_engine_usage({
                    "jobId": "me_1700000099_xyz123",
                    "engine": "codex",
                    "model": "gpt-5.4",
                    "effort": "low",
                    "readonly": True,
                    "projectId": "demo",
                    "status": "completed",
                    "startedTs": 1700000090.0,
                    "finishedTs": 1700000099.0,
                })
                res_after = hub_bridge._hud_batch(
                    state, {"limit": 10, "lang": "zh-CN", "ifNoneMatch": ver1}
                )
                self.assertNotIn("unchanged", res_after)
                self.assertNotEqual(res_after["stateVersion"], ver1)
                self.assertIsNotNone(res_after["ops"])

                # When includeTimeline=True, mutating task_progress.json must bust stateVersion
                tl_res1 = hub_bridge._hud_batch(state, {"limit": 10, "lang": "zh-CN", "includeTimeline": True})
                tl_ver1 = tl_res1["stateVersion"]
                (state / "task_progress.json").write_text('{"items":[]}', encoding="utf-8")
                tl_res2 = hub_bridge._hud_batch(
                    state,
                    {"limit": 10, "lang": "zh-CN", "includeTimeline": True, "ifNoneMatch": tl_ver1},
                )
                self.assertNotIn("unchanged", tl_res2)
                self.assertNotEqual(tl_res2["stateVersion"], tl_ver1)

    def test_approval_watcher_reuses_conn_short_circuits_and_backs_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            store = Store(state / "control.sqlite3")
            events: list[dict] = []
            watcher = desktop_ui.ApprovalWatcher(
                state,
                on_new_pending=lambda _ids: None,
                on_all_cleared=lambda: None,
                on_state_change=events.append,
                interval=0.35,
            )
            try:
                with patch.object(desktop_ui.sqlite3, "connect", wraps=sqlite3.connect) as connect_spy:
                    # First poll initializes connection and baseline state
                    self.assertEqual(watcher.poll_once(), set())
                    self.assertEqual(connect_spy.call_count, 1)
                    first_conn = watcher._ro_conn
                    self.assertIsNotNone(first_conn)

                    # Trace SQL on the persistent connection to verify PRAGMA data_version short-circuit
                    traced_sql: list[str] = []
                    first_conn.set_trace_callback(traced_sql.append)

                    # Second idle poll must reuse connection and skip heavy table queries
                    self.assertEqual(watcher.poll_once(), set())
                    self.assertEqual(connect_spy.call_count, 1)
                    self.assertIs(watcher._ro_conn, first_conn)
                    self.assertTrue(
                        any("data_version" in s.lower() for s in traced_sql),
                        f"Expected PRAGMA data_version check, got: {traced_sql}",
                    )
                    self.assertFalse(
                        any("from state_meta" in s.lower() or "from approvals" in s.lower() for s in traced_sql),
                        f"Idle poll should short-circuit heavy queries, got: {traced_sql}",
                    )

                    # 10 consecutive idle rounds trigger backoff to 1.5s
                    for _ in range(9):
                        watcher.poll_once()
                    self.assertGreaterEqual(watcher._idle_rounds, 10)
                    self.assertAlmostEqual(watcher._current_interval, 1.5, places=3)

                    # Mutating DB advances PRAGMA data_version, fires on_state_change, and resets interval
                    traced_sql.clear()
                    store.record_engine_usage({
                        "jobId": "me_1700000123_conn01",
                        "engine": "codex",
                        "model": "gpt-5.4",
                        "effort": "medium",
                        "readonly": False,
                        "projectId": "demo",
                        "status": "completed",
                        "startedTs": 1700000120.0,
                        "finishedTs": 1700000123.0,
                    })
                    watcher.poll_once()
                    ro_connects = [
                        call for call in connect_spy.call_args_list
                        if call.args and "mode=ro" in str(call.args[0])
                    ]
                    self.assertEqual(len(ro_connects), 1)
                    self.assertIs(watcher._ro_conn, first_conn)
                    self.assertEqual(events, [{"reason": "quota", "engine": "codex"}])
                    self.assertEqual(watcher._idle_rounds, 0)
                    self.assertAlmostEqual(watcher._current_interval, 0.35, places=3)
                    self.assertTrue(
                        any("from state_meta" in s.lower() for s in traced_sql),
                        f"Expected hud_rev poll after DB mutation, got: {traced_sql}",
                    )
            finally:
                watcher.stop()
                self.assertIsNone(watcher._ro_conn)


if __name__ == "__main__":
    unittest.main()
