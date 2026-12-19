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
            "turnId": ops_groups.compute_turn_id("chat_restored", "Run restored task"),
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


if __name__ == "__main__":
    unittest.main()
