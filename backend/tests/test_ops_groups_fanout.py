"""Unit tests for concurrent fan-out agent_consult expansion in ops_groups."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gemini_bridge.gembridge_ext.ops_groups import (
    _extract_step_job_id,
    _extract_step_job_ids,
    build_ops_groups,
)


class OpsGroupsFanoutTests(unittest.TestCase):
    def test_extract_step_job_ids_dedupes_in_order(self) -> None:
        step = {
            "jobId": "me_100_aaaa",
            "jobRef": {"jobId": "me_100_bbbb"},
            "summary": "fanout me_100_aaaa, me_100_cccc",
            "log": "started ME_100_DDDD and me_100_bbbb",
        }
        self.assertEqual(
            _extract_step_job_ids(step),
            ["me_100_aaaa", "me_100_bbbb", "me_100_cccc", "me_100_dddd"],
        )
        self.assertEqual(_extract_step_job_id(step), "me_100_aaaa")

    def test_extract_step_job_ids_empty(self) -> None:
        self.assertEqual(_extract_step_job_ids({"summary": "no job id here"}), [])
        self.assertEqual(_extract_step_job_id({"summary": "no job id here"}), "")
        self.assertEqual(
            _extract_step_job_ids({"jobId": "me_100_aaaa,me_100_bbbb,me_100_cccc"}),
            ["me_100_aaaa", "me_100_bbbb", "me_100_cccc"],
        )

    def test_fanout_recovers_missing_sibling_jobs_from_batch_poll(self) -> None:
        jids = ["me_500_1111", "me_500_2222", "me_500_3333"]
        engines = ["agy", "gemini_web", "copilot_web"]
        activity = [
            {
                "id": "act_root",
                "callId": "call_root",
                "action": "agent_consult",
                "projectId": "proj_1",
                "chatId": "chat_1",
                "turnId": "turn_1",
                "status": "succeeded",
                "createdAt": "2026-12-23T05:53:53Z",
                "jobId": jids[1],
                "summary": "[AGY + Gemini Web + Copilot Web] 只读协同分析",
                "log": "",
            },
            {
                "id": "act_poll",
                "callId": "call_poll",
                "action": "agent_job_status",
                "projectId": "proj_1",
                "chatId": "chat_1",
                "turnId": "turn_1",
                "status": "succeeded",
                "createdAt": "2026-12-23T05:54:30Z",
                "summary": f"批量查询协同任务 (3) {', '.join(jids)}",
            },
        ]
        engine_usage = [
            {
                "jobId": jid,
                "engine": eng,
                "status": "failed" if eng == "gemini_web" else "completed",
                "readonly": True,
                "projectId": "proj_1",
                "startedTs": 1798005232.0 + i,
                "finishedTs": 1798005380.0 + i,
            }
            for i, (eng, jid) in enumerate(zip(engines, jids, strict=True))
        ]
        res = build_ops_groups([], activity, engine_usage=engine_usage, limit=0)
        group = res["items"][0]
        root_steps = [s for s in group["steps"] if s["action"] == "agent_consult"]
        self.assertEqual(len(root_steps), 3)
        self.assertEqual([s["jobId"] for s in root_steps], jids)
        self.assertEqual([s["engine"] for s in root_steps], engines)

    def test_fanout_consult_expands_all_four_engines_and_folds_poll(self) -> None:
        jids = ["me_200_1111", "me_200_2222", "me_200_3333", "me_200_4444"]
        engines = ["gemini_web", "copilot_web", "agy", "codex"]
        activity = [
            {
                "id": "act_root",
                "callId": "call_root",
                "action": "agent_consult",
                "projectId": "proj_1",
                "chatId": "chat_1",
                "turnId": "turn_1",
                "status": "ok",
                "createdAt": "2026-12-20T12:00:00Z",
                "summary": f"并发咨询 {', '.join(engines)}",
                "log": " | ".join(f"{eng}={jid}" for eng, jid in zip(engines, jids, strict=True)),
            },
            {
                "id": "act_poll",
                "callId": "call_poll",
                "action": "agent_job_status",
                "projectId": "proj_1",
                "chatId": "chat_1",
                "turnId": "turn_1",
                "status": "ok",
                "createdAt": "2026-12-20T12:00:10Z",
                "summary": f"轮询 {', '.join(jids)}",
                "log": f"jobs={','.join(jids)} done",
            },
        ]
        engine_usage = [
            {
                "jobId": jid,
                "engine": eng,
                "model": f"{eng}-model",
                "status": "completed",
                "readonly": True,
                "projectId": "proj_1",
                "startedTs": 1797768000.0 + i,
                "finishedTs": 1797768010.0 + i,
                "durationMs": 10000 + i * 100,
                "tokenUsage": {
                    "inputTokens": 100 * (i + 1),
                    "outputTokens": 20 * (i + 1),
                    "totalTokens": 120 * (i + 1),
                },
            }
            for i, (eng, jid) in enumerate(zip(engines, jids, strict=True))
        ]

        res = build_ops_groups([], activity, engine_usage=engine_usage, limit=0)
        self.assertEqual(len(res["items"]), 1)
        group = res["items"][0]

        root_steps = [s for s in group["steps"] if s["action"] == "agent_consult"]
        self.assertEqual(len(root_steps), 4)
        self.assertEqual([s["jobId"] for s in root_steps], jids)
        self.assertEqual([s["engine"] for s in root_steps], engines)
        self.assertEqual(len({s["id"] for s in root_steps}), 4)
        self.assertEqual(root_steps[0]["id"], "act_root")

        poll_steps = [s for s in group["steps"] if s["action"] == "agent_job_status"]
        self.assertEqual(len(poll_steps), 1)
        self.assertTrue(poll_steps[0].get("hiddenInSteps"))

        usage = group["usageSummary"]
        self.assertEqual(usage["runs"], 4)
        self.assertEqual(set(usage["byEngine"]), set(engines))
        self.assertEqual(usage["totalTokens"], 120 + 240 + 360 + 480)
        self.assertEqual(group["displayStepCount"], 4)
        for s in group["steps"]:
            self.assertNotIn("_fanoutJobId", s)

    def test_single_job_consult_regression_unchanged(self) -> None:
        activity = [
            {
                "id": "act_single",
                "callId": "call_single",
                "action": "agent_consult",
                "projectId": "proj_1",
                "chatId": "chat_1",
                "turnId": "turn_1",
                "status": "ok",
                "createdAt": "2026-12-20T12:00:00Z",
                "summary": "[codex] 单引擎咨询 me_300_aaaa",
                "log": "jobId=me_300_aaaa",
            },
            {
                "id": "act_single_poll",
                "callId": "call_single_poll",
                "action": "agent_job_status",
                "projectId": "proj_1",
                "chatId": "chat_1",
                "turnId": "turn_1",
                "status": "ok",
                "createdAt": "2026-12-20T12:00:05Z",
                "summary": "轮询 me_300_aaaa",
            },
        ]
        engine_usage = [
            {
                "jobId": "me_300_aaaa",
                "engine": "codex",
                "status": "completed",
                "readonly": True,
                "projectId": "proj_1",
                "startedTs": 1797768000.0,
                "finishedTs": 1797768005.0,
                "tokenUsage": {"inputTokens": 50, "outputTokens": 10, "totalTokens": 60},
            }
        ]

        res = build_ops_groups([], activity, engine_usage=engine_usage, limit=0)
        self.assertEqual(len(res["items"]), 1)
        group = res["items"][0]
        root_steps = [s for s in group["steps"] if s["action"] == "agent_consult"]
        self.assertEqual(len(root_steps), 1)
        self.assertEqual(root_steps[0]["id"], "act_single")
        self.assertEqual(root_steps[0]["jobId"], "me_300_aaaa")
        self.assertEqual(root_steps[0]["engine"], "codex")
        self.assertEqual(group["usageSummary"]["runs"], 1)
        self.assertEqual(group["displayStepCount"], 1)

    def test_fanout_strips_mismatched_job_ref_and_propagates_partial_poll_context(self) -> None:
        j1, j2 = "me_1797774000001_aaaa01", "me_1797774000002_bbbb02"
        activity = [
            {
                "id": "act_fan_partial",
                "action": "agent_consult",
                "status": "completed",
                "createdAt": "2026-12-20T13:30:00Z",
                "projectId": "proj",
                "connectionId": "conn1",
                "chatId": "",
                "turnId": "",
                "engine": "gemini_web",
                "model": "Neon",
                "jobRef": {"jobId": j1, "engine": "gemini_web"},
                "summary": f"fanout {j1} {j2}",
            },
            {
                "id": "act_poll_j1",
                "action": "agent_job_status",
                "status": "completed",
                "createdAt": "2026-12-20T13:30:10Z",
                "projectId": "proj",
                "connectionId": "conn1",
                "chatId": "chat_99",
                "chatTitle": "Fanout Chat",
                "turnId": "turn_99",
                "summary": f"poll {j1}",
            },
        ]
        # Only j1 has persisted engine_usage; j2 is missing (in-flight / not yet persisted)
        usage = [
            {
                "jobId": j1,
                "engine": "gemini_web",
                "model": "Neon",
                "status": "completed",
                "startedTs": 1797773400.0,
                "finishedTs": 1797773420.0,
                "projectId": "proj",
            },
        ]
        groups = build_ops_groups([], activity, engine_usage=usage, limit=0)["items"]
        # Both sibling clones stay in ONE group (context propagated from j1 poll to j2)
        self.assertEqual(len(groups), 1)
        roots = [s for s in groups[0]["steps"] if s["action"] == "agent_consult"]
        self.assertEqual(len(roots), 2)
        by_jid = {s["jobId"]: s for s in roots}
        self.assertEqual(by_jid[j1]["chatId"], "chat_99")
        self.assertEqual(by_jid[j2]["chatId"], "chat_99")
        # j2 must NOT inherit j1's mismatched jobRef or engine/model
        self.assertNotIn("jobRef", by_jid[j2])
        self.assertNotEqual(by_jid[j2].get("engine"), "gemini_web")


if __name__ == "__main__":
    unittest.main()
