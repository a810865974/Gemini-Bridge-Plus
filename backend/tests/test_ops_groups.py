import unittest
from unittest.mock import patch

from gemini_bridge.gembridge_ext import ops_groups


class OpsGroupsPerfTests(unittest.TestCase):
    def test_build_ops_groups_skips_second_followup_index_when_root_context_unchanged(self):
        root = {
            "id": "1",
            "callId": "call_root_1",
            "action": "agent_delegate",
            "status": "ok",
            "createdAt": "2026-04-01T10:00:00Z",
            "projectId": "proj1",
            "connectionId": "conn1",
            "chatId": "chat_existing",
            "chatTitle": "Existing",
            "turnId": "turn_1",
            "turnPrompt": "Run task",
            "jobId": "job_abc123",
            "summary": "delegated job_abc123",
        }
        poll = {
            "id": "2",
            "callId": "call_poll_1",
            "action": "agent_job_status",
            "status": "ok",
            "createdAt": "2026-04-01T10:00:05Z",
            "projectId": "proj1",
            "connectionId": "conn1",
            "chatId": "chat_existing",
            "chatTitle": "Existing Chat Full Title",
            "turnId": "turn_1",
            "turnPrompt": "Run task",
            "jobId": "job_abc123",
            "summary": "status job_abc123",
        }
        with patch.object(
            ops_groups, "_index_engine_followups", wraps=ops_groups._index_engine_followups
        ) as idx_spy:
            res = ops_groups.build_ops_groups([], [root, poll], limit=20)
        self.assertEqual(idx_spy.call_count, 1)
        self.assertEqual(len(res["items"]), 1)

    def test_build_ops_groups_reindexes_followups_when_root_chat_id_restored(self):
        root = {
            "id": "1",
            "callId": "call_root_2",
            "action": "agent_delegate",
            "status": "ok",
            "createdAt": "2026-04-01T10:00:00Z",
            "projectId": "proj1",
            "connectionId": "conn1",
            "chatId": "",
            "chatTitle": "",
            "turnId": "",
            "turnPrompt": "Run restored task",
            "jobId": "job_restore99",
            "summary": "delegated job_restore99",
        }
        poll = {
            "id": "2",
            "callId": "call_poll_2",
            "action": "agent_job_status",
            "status": "ok",
            "createdAt": "2026-04-01T10:00:05Z",
            "projectId": "proj1",
            "connectionId": "conn1",
            "chatId": "chat_restored",
            "chatTitle": "Restored Chat",
            "turnId": "aabbccdd00112233",
            "turnPrompt": "Run restored task",
            "jobId": "job_restore99",
            "summary": "status job_restore99",
        }
        with patch.object(
            ops_groups, "_index_engine_followups", wraps=ops_groups._index_engine_followups
        ) as idx_spy:
            res = ops_groups.build_ops_groups([], [root, poll], limit=20)
        self.assertEqual(idx_spy.call_count, 2)
        self.assertEqual(len(res["items"]), 1)
        self.assertEqual(res["items"][0]["chatId"], "chat_restored")

    def test_build_ops_groups_skips_restore_and_reindex_when_no_followups(self):
        step = {
            "id": "1",
            "callId": "call_plain_1",
            "action": "read_file",
            "status": "ok",
            "createdAt": "2026-04-01T10:00:00Z",
            "projectId": "proj1",
            "connectionId": "conn1",
            "chatId": "chat_1",
            "turnId": "turn_1",
            "summary": "read foo.py",
        }
        with (
            patch.object(
                ops_groups, "_index_engine_followups", wraps=ops_groups._index_engine_followups
            ) as idx_spy,
            patch.object(
                ops_groups, "_restore_root_context", wraps=ops_groups._restore_root_context
            ) as restore_spy,
        ):
            res = ops_groups.build_ops_groups([], [step], limit=20)
        self.assertEqual(idx_spy.call_count, 1)
        restore_spy.assert_not_called()
        self.assertEqual(len(res["items"]), 1)

    def test_changed_files_set_dedup_preserves_order_and_normalizes_separators(self):
        root = {
            "id": "1",
            "callId": "call_gw_root",
            "action": "agent_delegate",
            "status": "ok",
            "createdAt": "2026-04-01T10:00:00Z",
            "projectId": "proj1",
            "connectionId": "conn1",
            "chatId": "main_chat",
            "turnId": "turn_main",
            "jobId": "gw_job_1",
            "summary": "delegate gw_job_1",
        }
        sub1 = {
            "id": "2",
            "callId": "call_sub_1",
            "action": "apply_patch",
            "status": "ok",
            "createdAt": "2026-04-01T10:00:02Z",
            "projectId": "proj1",
            "connectionId": "conn1",
            "chatId": "alt_thread_1",
            "summary": "应用补丁 · src\\a.py, src/b.py",
        }
        sub2 = {
            "id": "3",
            "callId": "call_sub_2",
            "action": "apply_patch",
            "status": "ok",
            "createdAt": "2026-04-01T10:00:04Z",
            "projectId": "proj1",
            "connectionId": "conn1",
            "chatId": "alt_thread_1",
            "summary": "应用补丁 · src\\b.py, src/c.py, src/a.py",
        }
        usage = [
            {
                "jobId": "gw_job_1",
                "engine": "gemini_web",
                "threadId": "alt_thread_1",
                "projectId": "proj1",
                "status": "completed",
                "startedTs": 1775037600.0,
                "finishedTs": 1775037610.0,
                "changedFiles": ["src/a.py"],
            }
        ]
        res = ops_groups.build_ops_groups([], [root, sub1, sub2], engine_usage=usage, limit=20)
        self.assertEqual(len(res["items"]), 1)
        steps = res["items"][0].get("steps") or []
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0].get("changedFiles"), ["src/a.py", "src/b.py", "src/c.py"])
        self.assertEqual(len(steps[0].get("subSteps") or []), 2)
        self.assertEqual(res["items"][0]["fileCount"], 3)
        self.assertEqual(res["items"][0]["files"], ["src/a.py", "src/b.py", "src/c.py"])

    def test_file_count_survives_pruned_checkpoints_and_dedups_against_existing(self):
        act_delegate = {
            "id": 1, "action": "agent_delegate", "status": "ok",
            "projectId": "proj1", "chatId": "c1", "turnId": "t1",
            "createdAt": "2026-04-01T10:00:00Z", "summary": "Codex · me_1700000000000_abcdef",
            "log": "job_id=me_1700000000000_abcdef",
        }
        act_direct = {
            "id": 2, "action": "apply_patch", "status": "ok",
            "projectId": "proj1", "chatId": "c1", "turnId": "t1",
            "createdAt": "2026-04-01T10:00:05Z", "summary": "apply_patch · src/host.py",
        }
        usage = [{
            "jobId": "me_1700000000000_abcdef", "action": "agent_delegate", "engine": "codex", "projectId": "proj1",
            "status": "completed", "startedTs": 1775037600.0, "finishedTs": 1775037604.0,
            "changedFiles": ["src/a.py", "src/b.py"],
        }]
        # Pruned checkpoints: fileCount still populated from DB usage + host direct edit
        pruned = ops_groups.build_ops_groups([], [act_delegate, act_direct], checkpoints=[], engine_usage=usage, limit=10)
        card_pruned = pruned["items"][0]
        self.assertEqual(card_pruned["fileCount"], 3)
        self.assertEqual(card_pruned["files"], ["src/a.py", "src/b.py", "src/host.py"])
        self.assertFalse(card_pruned["canRollback"])

        # Intact checkpoint with absolute path deduplicates against relative changedFiles
        cps = [{
            "id": "cp_1", "action": "agent_delegate", "project": "proj1",
            "chatId": "c1", "turnId": "t1", "createdAt": "2026-04-01T10:00:02Z",
            "files": [{"path": "E:\\repo\\src\\a.py"}],
        }]
        intact = ops_groups.build_ops_groups([], [act_delegate, act_direct], checkpoints=cps, engine_usage=usage, limit=10)
        card_intact = intact["items"][0]
        self.assertEqual(card_intact["fileCount"], 3)
        self.assertEqual(card_intact["files"], ["E:\\repo\\src\\a.py", "src/b.py", "src/host.py"])
        self.assertTrue(card_intact["canRollback"])

    def test_collect_group_files_keeps_distinct_relative_paths(self):
        g = {
            "checkpoints": [{"files": [{"path": "E:\\repo\\src\\a.py"}]}],
            "steps": [{
                "changedFiles": ["a.py", "src/a.py", "README.md", "docs/README.md"],
                "jobRef": {"changedFiles": ["E:\\repo\\x\\m.py", "E:\\repo\\y\\m.py", "src\\a.py"]},
            }],
        }
        files = ops_groups._collect_group_files(g)
        self.assertEqual(
            files,
            ["E:\\repo\\src\\a.py", "README.md", "docs/README.md", "E:\\repo\\x\\m.py", "E:\\repo\\y\\m.py"],
        )
        rel_only = ops_groups._collect_group_files({
            "steps": [{"changedFiles": ["a.py", "src/a.py", "README.md", "docs/README.md"]}]
        })
        self.assertEqual(rel_only, ["a.py", "src/a.py", "README.md", "docs/README.md"])

    def test_running_delegate_skips_unfinalized_checkpoint_and_tracks_live_files(self):
        pre_files = [{"path": f"E:\\repo\\src\\f{i}.py"} for i in range(29)]
        g_start = {
            "isActive": True,
            "checkpoints": [
                {"id": "cp_del", "action": "agy_delegate", "finalized": False, "files": pre_files},
                {"id": "cp_host", "action": "apply_patch", "finalized": True, "files": [{"path": "E:\\repo\\src\\host.py"}]},
            ],
            "steps": [{
                "action": "agent_delegate",
                "running": True,
                "jobStatus": "running",
                "checkpointId": "cp_del",
                "liveChangedFiles": [],
            }],
        }
        self.assertEqual(ops_groups._collect_group_files(g_start), ["E:\\repo\\src\\host.py"])

        g_start["steps"][0]["liveChangedFiles"] = [
            {"path": "src/f0.py", "state": "editing"},
            {"path": "src/f1.py", "state": "edited"},
            {"path": "src/host.py", "state": "edited"},
        ]
        self.assertEqual(
            ops_groups._collect_group_files(g_start),
            ["E:\\repo\\src\\host.py", "src/f0.py", "src/f1.py"],
        )

        # Once finished, finalized pruned checkpoint + changedFiles take over cleanly
        g_done = {
            "isActive": False,
            "checkpoints": [
                {"id": "cp_del", "action": "agy_delegate", "finalized": True, "files": [{"path": "E:\\repo\\src\\f0.py"}]},
            ],
            "steps": [{
                "action": "agent_delegate",
                "running": False,
                "jobStatus": "completed",
                "checkpointId": "cp_del",
                "changedFiles": ["src/f0.py", "src/f1.py"],
                "liveChangedFiles": [{"path": "src/reverted.py", "state": "edited"}],
            }],
        }
        self.assertEqual(ops_groups._collect_group_files(g_done), ["E:\\repo\\src\\f0.py", "src/f1.py"])

    def test_completed_async_poll_resolves_prior_running_history_outcome(self):
        group = {
            "isActive": True,
            "steps": [
                {"action": "project_scout", "status": "running", "running": False},
                {"action": "project_scout", "status": "succeeded", "running": False},
            ],
        }
        ops_groups._resolve_card_error_state(group)
        self.assertEqual([s["outcome"] for s in group["steps"]], ["ok", "ok"])

        # Inactive card also clears stale historical non-engine running status
        stale = {
            "isActive": False,
            "steps": [{"action": "project_scout", "status": "running", "running": False}],
        }
        ops_groups._resolve_card_error_state(stale)
        self.assertEqual(stale["steps"][0]["outcome"], "ok")


if __name__ == "__main__":
    unittest.main()
