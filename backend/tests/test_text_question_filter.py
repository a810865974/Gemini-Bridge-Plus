"""Regression tests for text_question_filter and its parse_doc / browser_read_tab hooks."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import zipfile

from gemini_bridge.gembridge_ext import browser_reader, doc_parser, text_question_filter


def _make_minimal_docx(path: Path, paragraphs: list[str]) -> None:
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", xml)


class _FakeCdpSession:
    def __init__(self, eval_result: dict, events: list[str] | None = None) -> None:
        self._eval_result = eval_result
        self._events = events if events is not None else []

    async def connect(self, timeout: float = 5.0) -> None:
        self._events.append("connect")

    async def eval(self, expr: str, timeout: float = 10.0) -> dict:
        self._events.append("eval")
        return self._eval_result

    async def close(self) -> None:
        self._events.append("close")


class TextQuestionFilterTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.fake_cfg = {
            "provider": "openai",
            "baseUrl": "https://example.invalid/v1",
            "model": "gemini-2.5-flash",
            "apiKey": "test-key",
            "timeoutSeconds": 20,
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_empty_window_skips_llm(self) -> None:
        with mock.patch.object(text_question_filter.ai_reviewer, "_call_llm") as m_llm:
            res = text_question_filter.filter_text_by_question(
                "   \n\t  ",
                question="What is inside?",
                state_dir=self.tmp_dir,
            )
        m_llm.assert_not_called()
        self.assertTrue(res["filtered"])
        self.assertEqual(res["scanned_range"], [0, 7])
        self.assertFalse(res["truncated"])
        self.assertIsNone(res["next_char"])
        self.assertEqual(res["pagination_hint"], "")
        self.assertEqual(res["returned_chars"], len(res["content"]))

    def test_single_chunk_precise_filter(self) -> None:
        text = "Header info.\nRelease date: 2026-11-15.\nFooter noise."
        with (
            mock.patch.object(
                text_question_filter.ai_reviewer,
                "is_flash_model_ready",
                return_value=(True, self.fake_cfg, ""),
            ),
            mock.patch.object(
                text_question_filter.ai_reviewer,
                "_call_llm",
                return_value=json.dumps({"answer": "Release date is 2026-11-15."}),
            ) as m_llm,
        ):
            res = text_question_filter.filter_text_by_question(
                text,
                question="When is the release date?",
                state_dir=self.tmp_dir,
                source_label="release.docx",
            )
        self.assertEqual(m_llm.call_count, 1)
        self.assertTrue(res["filtered"])
        self.assertEqual(res["filter_model"], "gemini-2.5-flash")
        self.assertEqual(res["content"], "Release date is 2026-11-15.")
        self.assertEqual(res["returned_chars"], len(res["content"]))
        self.assertEqual(res["scanned_range"], [0, len(text)])
        self.assertEqual(res["scanned_chars"], len(text))
        self.assertEqual(res["total_chars"], len(text))
        self.assertFalse(res["truncated"])
        self.assertIsNone(res["next_char"])
        self.assertEqual(res["pagination_hint"], "")

    def test_multi_chunk_hits_target_beyond_50k(self) -> None:
        prefix = "filler line.\n" * 4_200  # ~54,600 chars
        marker = "CRITICAL_TARGET_52K: latency=17.4ms"
        full_text = prefix + marker + ("\ntrailing noise." * 400)
        self.assertGreater(len(prefix), 50_000)

        def _fake_llm(_cfg, _sys, user_prompt, max_tokens=None):
            if marker in user_prompt:
                return json.dumps({"matched": True, "evidence": marker})
            return json.dumps({"matched": False, "evidence": "NO_MATCH"})

        with (
            mock.patch.object(
                text_question_filter.ai_reviewer,
                "is_flash_model_ready",
                return_value=(True, self.fake_cfg, ""),
            ),
            mock.patch.object(
                text_question_filter.ai_reviewer,
                "_call_llm",
                side_effect=_fake_llm,
            ) as m_llm,
        ):
            res = text_question_filter.filter_text_by_question(
                full_text,
                question="What is the latency?",
                state_dir=self.tmp_dir,
            )
        self.assertGreaterEqual(m_llm.call_count, 3)
        self.assertTrue(res["filtered"])
        self.assertIn("latency=17.4ms", res["content"])
        self.assertEqual(res["scanned_range"], [0, len(full_text)])
        self.assertFalse(res["truncated"])
        self.assertIsNone(res["next_char"])

    def test_partial_chunk_failure(self) -> None:
        reviewer = text_question_filter.ai_reviewer
        for reply, expected in [
            ("NO_MATCH", "部分分块扫描失败（1/2 块异常），其余分块未找到与该问题直接相关的内容。"),
            (json.dumps({"matched": True, "evidence": "found"}), "found"),
        ]:
            with (
                mock.patch.object(reviewer, "is_flash_model_ready", return_value=(True, self.fake_cfg, "")),
                mock.patch.object(reviewer, "_call_llm", side_effect=[TimeoutError(), reply]),
            ):
                result = text_question_filter.filter_text_by_question(
                    "x" * 2000, question="find", state_dir=self.tmp_dir, chunk_chars=1000,
                )
            self.assertTrue(result["partial_failure"])
            self.assertEqual(result["failed_chunks"], 1)
            self.assertEqual(result["content"], expected)

    def test_multi_chunk_synthesizes_multiple_hits(self) -> None:
        part1 = "FACT_A: alpha=100\n" + ("x" * 26_000)
        part2 = "\nFACT_B: beta=200\n"
        full_text = part1 + part2

        def _fake_llm(_cfg, sys_prompt, user_prompt, max_tokens=None):
            if "synthesize" in sys_prompt.lower():
                return json.dumps({"answer": "alpha=100 and beta=200"})
            if "FACT_A" in user_prompt:
                return json.dumps({"matched": True, "evidence": "FACT_A: alpha=100"})
            if "FACT_B" in user_prompt:
                return json.dumps({"matched": True, "evidence": "FACT_B: beta=200"})
            return "NO_MATCH"

        with (
            mock.patch.object(
                text_question_filter.ai_reviewer,
                "is_flash_model_ready",
                return_value=(True, self.fake_cfg, ""),
            ),
            mock.patch.object(
                text_question_filter.ai_reviewer,
                "_call_llm",
                side_effect=_fake_llm,
            ) as m_llm,
        ):
            res = text_question_filter.filter_text_by_question(
                full_text,
                question="List alpha and beta",
                state_dir=self.tmp_dir,
            )
        self.assertEqual(m_llm.call_count, 3)  # 2 chunks + 1 synthesis
        self.assertTrue(res["filtered"])
        self.assertEqual(res["content"], "alpha=100 and beta=200")

    def test_scan_budget_pagination_and_resume(self) -> None:
        head = "a" * 135_000
        needle = "LATE_SECTION_ANSWER: budget=42M"
        full_text = head + needle + ("b" * 5_000)

        def _fake_llm(_cfg, _sys, user_prompt, max_tokens=None):
            if needle in user_prompt:
                return json.dumps({"matched": True, "evidence": needle})
            return json.dumps({"matched": False, "evidence": "NO_MATCH"})

        with (
            mock.patch.object(
                text_question_filter.ai_reviewer,
                "is_flash_model_ready",
                return_value=(True, self.fake_cfg, ""),
            ),
            mock.patch.object(
                text_question_filter.ai_reviewer,
                "_call_llm",
                side_effect=_fake_llm,
            ),
        ):
            r1 = text_question_filter.filter_text_by_question(
                full_text,
                question="What is the budget?",
                state_dir=self.tmp_dir,
            )
            self.assertTrue(r1["filtered"])
            self.assertEqual(r1["scanned_range"], [0, 120_000])
            self.assertEqual(r1["scanned_chars"], 120_000)
            self.assertTrue(r1["truncated"])
            self.assertEqual(r1["next_char"], 120_000)
            self.assertIn("start_char=120000", r1["pagination_hint"])

            r2 = text_question_filter.filter_text_by_question(
                full_text,
                question="What is the budget?",
                state_dir=self.tmp_dir,
                start_char=r1["next_char"],
            )
            self.assertTrue(r2["filtered"])
            self.assertEqual(r2["scanned_range"], [120_000, len(full_text)])
            self.assertFalse(r2["truncated"])
            self.assertIsNone(r2["next_char"])
            self.assertEqual(r2["pagination_hint"], "")
            self.assertIn("budget=42M", r2["content"])

    def test_end_to_end_secret_redaction(self) -> None:
        in_sample = "sk-proj-secretvalue1234567890abcdef"
        q_sample = "ghp_1234567890abcdefghij123456"
        out_sample = "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop"
        seen_prompts: list[str] = []

        def _fake_llm(_cfg, _sys, user_prompt, max_tokens=None):
            seen_prompts.append(user_prompt)
            return json.dumps({"answer": f"Found token: {out_sample}"})

        with (
            mock.patch.object(
                text_question_filter.ai_reviewer,
                "is_flash_model_ready",
                return_value=(True, self.fake_cfg, ""),
            ),
            mock.patch.object(
                text_question_filter.ai_reviewer,
                "_call_llm",
                side_effect=_fake_llm,
            ),
        ):
            res = text_question_filter.filter_text_by_question(
                f'Config key={in_sample} and password="TopSecret99!"',
                question=f"Check {q_sample}",
                state_dir=self.tmp_dir,
            )
        self.assertEqual(len(seen_prompts), 1)
        self.assertNotIn(in_sample, seen_prompts[0])
        self.assertNotIn("TopSecret99!", seen_prompts[0])
        self.assertNotIn(q_sample, seen_prompts[0])
        self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", res["content"])
        self.assertNotIn(q_sample, res["question"])
        self.assertIn("[REDACTED]", res["content"])

    def test_graceful_fallback_when_model_not_ready_or_error(self) -> None:
        text = "A" * 3_000
        # 1. state_dir is None
        r_none = text_question_filter.filter_text_by_question(
            text,
            question="summary",
            state_dir=None,
            max_return_chars=1_200,
            raw_fallback_chars=1_200,
        )
        self.assertFalse(r_none["filtered"])
        self.assertEqual(r_none["filter_fallback_reason"], "model_not_ready")
        self.assertEqual(len(r_none["content"]), 1_200)
        self.assertTrue(r_none["truncated"])
        self.assertEqual(r_none["next_char"], 1_200)

        # 2. model not verified
        with mock.patch.object(
            text_question_filter.ai_reviewer,
            "is_flash_model_ready",
            return_value=(False, None, "not_tested"),
        ):
            r_unready = text_question_filter.filter_text_by_question(
                text,
                question="summary",
                state_dir=self.tmp_dir,
                max_return_chars=1_000,
                raw_fallback_chars=1_000,
            )
        self.assertFalse(r_unready["filtered"])
        self.assertEqual(r_unready["filter_fallback_reason"], "model_not_ready")
        self.assertEqual(len(r_unready["content"]), 1_000)

        # 3. LLM raises exception
        with (
            mock.patch.object(
                text_question_filter.ai_reviewer,
                "is_flash_model_ready",
                return_value=(True, self.fake_cfg, ""),
            ),
            mock.patch.object(
                text_question_filter.ai_reviewer,
                "_call_llm",
                side_effect=RuntimeError("upstream timeout"),
            ),
        ):
            r_err = text_question_filter.filter_text_by_question(
                text,
                question="summary",
                state_dir=self.tmp_dir,
                max_return_chars=1_500,
                raw_fallback_chars=1_500,
            )
        self.assertFalse(r_err["filtered"])
        self.assertEqual(r_err["filter_fallback_reason"], "filter_error")
        self.assertEqual(len(r_err["content"]), 1_500)

    def test_parse_doc_empty_question_zero_regression(self) -> None:
        doc_path = self.tmp_dir / "sample.docx"
        _make_minimal_docx(doc_path, ["Hello world", "Second paragraph"])
        with mock.patch.object(text_question_filter.ai_reviewer, "_call_llm") as m_llm:
            res = doc_parser.parse_doc_impl(str(doc_path), question="   ", state_dir=self.tmp_dir)
        m_llm.assert_not_called()
        self.assertTrue(res["ok"])
        self.assertEqual(res["doc_type"], "docx")
        self.assertNotIn("filtered", res)
        self.assertIn("Hello world", res["content"])

    def test_parse_doc_question_filters_and_skips_auto_visual_pages(self) -> None:
        doc_path = self.tmp_dir / "report.docx"
        _make_minimal_docx(doc_path, ["Overview", "Budget approved: $5.2M"])
        with (
            mock.patch.object(
                text_question_filter.ai_reviewer,
                "is_flash_model_ready",
                return_value=(True, self.fake_cfg, ""),
            ),
            mock.patch.object(
                text_question_filter.ai_reviewer,
                "_call_llm",
                return_value=json.dumps({"answer": "Approved budget is $5.2M."}),
            ),
        ):
            res = doc_parser.parse_doc_impl(
                str(doc_path),
                question="What is the approved budget?",
                state_dir=self.tmp_dir,
            )
        self.assertTrue(res["ok"])
        self.assertTrue(res["filtered"])
        self.assertEqual(res["doc_type"], "docx")
        self.assertIn("$5.2M", res["content"])

        pdf_path = self.tmp_dir / "spec.pdf"
        pdf_path.write_bytes(b"%PDF-1.4\n")
        captured_visual_pages: list[object] = []

        def _fake_extract_pdf(_target, **kwargs):
            captured_visual_pages.append(kwargs.get("visual_pages"))
            return "Spec text: voltage=24V", {"doc_type": "pdf", "total_pages": 1}

        with (
            mock.patch.object(doc_parser, "_extract_pdf", side_effect=_fake_extract_pdf),
            mock.patch.object(
                text_question_filter.ai_reviewer,
                "is_flash_model_ready",
                return_value=(True, self.fake_cfg, ""),
            ),
            mock.patch.object(
                text_question_filter.ai_reviewer,
                "_call_llm",
                return_value=json.dumps({"answer": "voltage=24V"}),
            ),
        ):
            doc_parser.parse_doc_impl(str(pdf_path), question="Voltage?", state_dir=self.tmp_dir)
            doc_parser.parse_doc_impl(str(pdf_path), question="Voltage?", visual_pages=[1], state_dir=self.tmp_dir)
        self.assertEqual(captured_visual_pages, [[], [1]])

    def test_browser_read_tab_text_empty_question_and_filtered_closes_cdp_first(self) -> None:
        target = {
            "id": "tab-1",
            "type": "page",
            "title": "Docs",
            "url": "https://example.com/docs",
            "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/tab-1",
        }
        eval_data = {
            "title": "Docs",
            "url": "https://example.com/docs",
            "text": "Welcome. Server port is 8765.",
        }

        # 1. Empty question: zero regression
        events_raw: list[str] = []
        with (
            mock.patch.object(browser_reader, "list_targets", new=mock.AsyncMock(return_value=[target])),
            mock.patch.object(browser_reader, "CdpSession", return_value=_FakeCdpSession(eval_data, events_raw)),
            mock.patch.object(text_question_filter.ai_reviewer, "_call_llm") as m_llm,
        ):
            raw_res = asyncio.run(browser_reader.read_browser_tab_impl("tab-1", mode="text", question=""))
        m_llm.assert_not_called()
        self.assertTrue(raw_res["ok"])
        self.assertEqual(raw_res["mode"], "text")
        self.assertNotIn("filtered", raw_res)
        self.assertIn("8765", raw_res["content"])

        # 2. Non-empty question: CDP closes BEFORE LLM runs
        events_q: list[str] = []

        def _ordered_llm(_cfg, _sys, _prompt, max_tokens=None):
            events_q.append("llm")
            return json.dumps({"answer": "Port is 8765."})

        with (
            mock.patch.object(browser_reader, "list_targets", new=mock.AsyncMock(return_value=[target])),
            mock.patch.object(browser_reader, "CdpSession", return_value=_FakeCdpSession(eval_data, events_q)),
            mock.patch.object(
                text_question_filter.ai_reviewer,
                "is_flash_model_ready",
                return_value=(True, self.fake_cfg, ""),
            ),
            mock.patch.object(
                text_question_filter.ai_reviewer,
                "_call_llm",
                side_effect=_ordered_llm,
            ),
        ):
            q_res = asyncio.run(
                browser_reader.read_browser_tab_impl(
                    "tab-1",
                    mode="text",
                    question="What is the server port?",
                    state_dir=self.tmp_dir,
                )
            )
        self.assertEqual(events_q, ["connect", "eval", "close", "llm"])
        self.assertTrue(q_res["ok"])
        self.assertEqual(q_res["mode"], "text")
        self.assertTrue(q_res["filtered"])
        self.assertEqual(q_res["content"], "Port is 8765.")

    def test_browser_read_tab_sensitive_url_blocks_before_llm(self) -> None:
        # Case 1: target URL itself is blocked
        blocked_target = {
            "id": "tab-auth",
            "type": "page",
            "title": "Sign in",
            "url": "https://accounts.google.com/signin",
            "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/tab-auth",
        }
        with (
            mock.patch.object(browser_reader, "list_targets", new=mock.AsyncMock(return_value=[blocked_target])),
            mock.patch.object(text_question_filter.ai_reviewer, "_call_llm") as m_llm,
        ):
            with self.assertRaises(PermissionError):
                asyncio.run(
                    browser_reader.read_browser_tab_impl(
                        "tab-auth",
                        mode="text",
                        question="Read page",
                        state_dir=self.tmp_dir,
                    )
                )
        m_llm.assert_not_called()

        # Case 2: redirected actual_url is blocked
        redirect_target = {
            "id": "tab-redir",
            "type": "page",
            "title": "App",
            "url": "https://example.com/start",
            "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/tab-redir",
        }
        eval_redirect = {
            "title": "PayPal Checkout",
            "url": "https://www.paypal.com/checkout/now",
            "text": "Secret payment data",
        }
        events: list[str] = []
        with (
            mock.patch.object(browser_reader, "list_targets", new=mock.AsyncMock(return_value=[redirect_target])),
            mock.patch.object(browser_reader, "CdpSession", return_value=_FakeCdpSession(eval_redirect, events)),
            mock.patch.object(text_question_filter.ai_reviewer, "_call_llm") as m_llm2,
        ):
            with self.assertRaises(PermissionError):
                asyncio.run(
                    browser_reader.read_browser_tab_impl(
                        "tab-redir",
                        mode="text",
                        question="Read payment",
                        state_dir=self.tmp_dir,
                    )
                )
        m_llm2.assert_not_called()
        self.assertIn("close", events)


if __name__ == "__main__":
    unittest.main()
