"""Unit tests for manual bubble AI summary retry and concurrency guards."""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gemini_bridge.control_store import Store
from gemini_bridge.gembridge_ext import ai_reviewer
from gemini_bridge.gembridge_ext.multi_engine.hud_summarizer import (
    HudSummarizer,
    _MANUAL_RETRY_INFLIGHT,
    _MANUAL_RETRY_LOCK,
)


class BubbleRetrySummaryTests(unittest.TestCase):
    def _seed_job(self, state: Path, job_id: str = "me_retry_01") -> Store:
        store = Store(state / "control.sqlite3")
        store.record_engine_usage({
            "jobId": job_id,
            "engine": "gemini_web",
            "model": "4 Hydrogen",
            "status": "completed",
            "createdTs": 100.0,
            "finishedTs": 110.0,
            "promptPreview": "短提问",
            "summaryPreview": "无 P0/P1/P2，通过",
        })
        return store

    def test_retry_failed_and_skipped_short_prompt_and_take(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            store = self._seed_job(state, "me_retry_p1")
            self.assertTrue(store.update_engine_usage_prompt_summary("me_retry_p1", "", "", "failed"))
            self.assertTrue(store.update_engine_usage_take_summary("me_retry_p1", "", "", "skipped_short"))

            summarizer = HudSummarizer(state)
            fake_cfg = {"model": "qwen3.8-flash", "apiKey": "k", "baseUrl": "https://x"}
            with (
                patch.object(ai_reviewer, "is_flash_model_ready", return_value=(True, fake_cfg, "")),
                patch.object(ai_reviewer, "_call_llm", return_value=json.dumps({"summary": "补生成摘要成功"})),
            ):
                res_p = asyncio.run(summarizer.retry_summary("me_retry_p1", "prompt", "短提问"))
                res_t = asyncio.run(summarizer.retry_summary("me_retry_p1", "take", "独立观点"))

            self.assertTrue(res_p["ok"])
            self.assertEqual(res_p["summary"], "补生成摘要成功")
            self.assertTrue(res_t["ok"])
            self.assertEqual(res_t["summary"], "补生成摘要成功")
            with store.read_snapshot() as db:
                rec = dict(db.execute(
                    "SELECT prompt_ui_summary_status, take_ui_summary_status FROM engine_usage_records WHERE job_id=?",
                    ("me_retry_p1",),
                ).fetchone())
            self.assertEqual(rec["prompt_ui_summary_status"], "ready")
            self.assertEqual(rec["take_ui_summary_status"], "ready")

    def test_retry_does_not_overwrite_ready_and_blocks_concurrent_duplicate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            store = self._seed_job(state, "me_retry_ready")
            store.update_engine_usage_summary("me_retry_ready", "已有摘要", "qwen3.8-flash", "ready")

            summarizer = HudSummarizer(state)
            fake_cfg = {"model": "qwen3.8-flash", "apiKey": "k", "baseUrl": "https://x"}
            with patch.object(ai_reviewer, "is_flash_model_ready", return_value=(True, fake_cfg, "")):
                res = asyncio.run(summarizer.retry_summary("me_retry_ready", "reply", "无 P0/P1/P2，通过"))
            self.assertFalse(res["ok"])
            with store.read_snapshot() as db:
                rec = dict(db.execute(
                    "SELECT ui_summary_status, ui_summary FROM engine_usage_records WHERE job_id=?",
                    ("me_retry_ready",),
                ).fetchone())
            self.assertEqual(rec["ui_summary_status"], "ready")
            self.assertEqual(rec["ui_summary"], "已有摘要")

            with _MANUAL_RETRY_LOCK:
                _MANUAL_RETRY_INFLIGHT.add(("me_retry_busy", "reply"))
            try:
                with patch.object(ai_reviewer, "is_flash_model_ready", return_value=(True, fake_cfg, "")):
                    busy = asyncio.run(summarizer.retry_summary("me_retry_busy", "reply", "正文"))
                self.assertFalse(busy["ok"])
                self.assertIn("总结中", busy["error"])
            finally:
                with _MANUAL_RETRY_LOCK:
                    _MANUAL_RETRY_INFLIGHT.discard(("me_retry_busy", "reply"))

    def test_ops_groups_merge_prefers_ready_summary_over_stale_live_failed(self):
        from gemini_bridge.gembridge_ext.ops_groups import _match_engine_usage

        step = {"id": "1", "action": "agent_consult", "jobId": "me_merge_1", "status": "ok", "summary": "consult"}
        live_stale = {
            "jobId": "me_merge_1",
            "engine": "copilot_web",
            "status": "completed",
            "promptUiSummary": "",
            "promptUiSummaryModel": "",
            "promptUiSummaryStatus": "failed",
        }
        sql_ready = {
            "jobId": "me_merge_1",
            "engine": "copilot_web",
            "status": "completed",
            "promptUiSummary": "已完成的提示词摘要",
            "promptUiSummaryModel": "qwen3.8-flash",
            "promptUiSummaryStatus": "ready",
        }
        matched = _match_engine_usage([step], [live_stale, sql_ready])
        self.assertIn(id(step), matched)
        self.assertEqual(matched[id(step)]["promptUiSummaryStatus"], "ready")
        self.assertEqual(matched[id(step)]["promptUiSummary"], "已完成的提示词摘要")

    def test_call_llm_extracts_http_400_json_message_and_hud_skips_retry(self):
        import io
        import urllib.error

        err_body = json.dumps({
            "error": {"code": "10030811", "message": "当前提问包含受限信息，无法生成回复。"}
        }).encode("utf-8")
        http_err = urllib.error.HTTPError(
            "https://example.invalid/v1/chat/completions", 400, "", {}, io.BytesIO(err_body),
        )
        cfg = {
            "provider": "openai",
            "baseUrl": "https://example.invalid/v1",
            "model": "qwen3.8-flash",
            "apiKey": "k",
            "timeoutSeconds": 10.0,
        }
        with patch("urllib.request.urlopen", side_effect=http_err):
            with self.assertRaises(ai_reviewer.LlmHttpError) as ctx:
                ai_reviewer._call_llm(cfg, "sys", "usr")
        self.assertEqual(ctx.exception.code, 400)
        self.assertIn("HTTP 400: 当前提问包含受限信息，无法生成回复。", str(ctx.exception))

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            store = self._seed_job(state, "me_retry_400")
            store.update_engine_usage_prompt_summary("me_retry_400", "", "", "failed")
            summarizer = HudSummarizer(state)
            with (
                patch.object(ai_reviewer, "is_flash_model_ready", return_value=(True, cfg, "")),
                patch.object(
                    ai_reviewer, "_call_llm",
                    side_effect=ai_reviewer.LlmHttpError(400, "当前提问包含受限信息，无法生成回复。"),
                ) as mock_llm,
            ):
                res = asyncio.run(summarizer.retry_summary("me_retry_400", "prompt", "触发审核的文本"))
            self.assertFalse(res["ok"])
            self.assertIn("当前提问包含受限信息", res["error"])
            self.assertEqual(mock_llm.call_count, 1)


if __name__ == "__main__":
    unittest.main()
