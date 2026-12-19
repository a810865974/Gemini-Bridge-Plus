"""Unit tests for universal Chrome CDP browser_reader and CopilotWebDriver."""
from __future__ import annotations

import asyncio
import base64
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from gemini_bridge.gembridge_ext import browser_reader
from gemini_bridge.gembridge_ext.copilot_web import CopilotWebDriver, is_copilot_url


class BrowserReaderTests(unittest.TestCase):
    def test_url_privacy_blocklist(self) -> None:
        self.assertTrue(browser_reader.check_url_read_allowed("https://copilot.cloud.microsoft/chats/123")[0])
        self.assertTrue(browser_reader.check_url_read_allowed("https://docs.python.org/3/")[0])
        self.assertFalse(browser_reader.check_url_read_allowed("https://login.microsoftonline.com/common")[0])
        self.assertFalse(browser_reader.check_url_read_allowed("https://accounts.google.com/signin")[0])
        self.assertFalse(browser_reader.check_url_read_allowed("https://www.paypal.com/checkout")[0])
        self.assertFalse(browser_reader.check_url_read_allowed("chrome://settings")[0])
        self.assertFalse(browser_reader.check_url_read_allowed("file:///C:/secret.txt")[0])

    def test_list_and_read_tab_text_and_visual(self) -> None:
        fake_targets = [
            {"id": "t1", "type": "page", "title": "Microsoft Copilot", "url": "https://copilot.cloud.microsoft/home", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/t1"},
            {"id": "t2", "type": "page", "title": "Sign In", "url": "https://login.microsoftonline.com/oauth", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/t2"},
        ]

        class _FakeSess:
            def __init__(self, ws_url: str) -> None:
                self.ws_url = ws_url

            async def connect(self, timeout: float = 5.0) -> None:
                pass

            async def eval(self, expr: str, timeout: float = 5.0):
                return {"title": "Microsoft Copilot", "url": "https://copilot.cloud.microsoft/home", "text": "Hello from Copilot tab!"}

            async def send(self, method: str, params=None, timeout: float = 5.0):
                if method == "Page.captureScreenshot":
                    return {"data": base64.b64encode(b"\xff\xd8\xff\xe0fakejpg").decode("ascii")}
                return {}

            async def close(self) -> None:
                pass

        with patch.object(browser_reader, "list_targets", new=AsyncMock(return_value=fake_targets)):
            listed = asyncio.run(browser_reader.list_browser_tabs_impl(port=9222))
        self.assertTrue(listed["ok"])
        self.assertEqual(listed["count"], 2)
        self.assertTrue(listed["tabs"][0]["readable"])
        self.assertFalse(listed["tabs"][1]["readable"])

        with patch.object(browser_reader, "list_targets", new=AsyncMock(return_value=fake_targets)), \
             patch.object(browser_reader, "CdpSession", _FakeSess):
            res_txt = asyncio.run(browser_reader.read_browser_tab_impl("t1", mode="text", port=9222))
            self.assertTrue(res_txt["ok"])
            self.assertEqual(res_txt["content"], "Hello from Copilot tab!")

            with self.assertRaises(PermissionError):
                asyncio.run(browser_reader.read_browser_tab_impl("t2", mode="text", port=9222))

            with tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp) / "state"
                cache = (state / "pdf_visual_cache").resolve()
                state.mkdir()
                fake_cfg = {"baseUrl": "https://vlm.example/v1", "model": "Qwen3.8-Flash", "apiKey": "k"}
                with patch.object(browser_reader.ai_reviewer, "is_flash_model_ready", return_value=(True, fake_cfg, "")), \
                     patch.object(browser_reader.visual_inspector, "_call_flash_vlm", return_value=("Chart shows 42%", {"total_tokens": 90}, 320)):
                    res_vis = asyncio.run(
                        browser_reader.read_browser_tab_impl(
                            "t1",
                            mode="visual",
                            question="What does the chart show?",
                            port=9222,
                            state_dir=state,
                            cache_dir=cache,
                            issuer="https://bridge.example",
                            create_download_ticket=lambda p, ttl, **kw: "tok_tab_1",
                        )
                    )
                self.assertTrue(res_vis["ok"])
                self.assertEqual(res_vis["answer"], "Chart shows 42%")
                self.assertEqual(res_vis["max_uses"], 3)
                self.assertTrue(res_vis["download_url"].startswith("https://bridge.example/download/tok_tab_1"))

            # Pagination, invalid args, unknown tab, and TOCTOU redirect to sensitive login page
            with self.assertRaises(ValueError):
                asyncio.run(browser_reader.read_browser_tab_impl("t1", mode="visual", question="  ", port=9222))
            with self.assertRaises(LookupError):
                asyncio.run(browser_reader.read_browser_tab_impl("missing_id", mode="text", port=9222))

        class _RedirectSess(_FakeSess):
            async def eval(self, expr: str, timeout: float = 5.0):
                return {"title": "SSO", "url": "https://login.microsoftonline.com/common/oauth2", "text": "secret"}

        with patch.object(browser_reader, "list_targets", new=AsyncMock(return_value=fake_targets)), \
             patch.object(browser_reader, "CdpSession", _RedirectSess):
            with self.assertRaises(PermissionError):
                asyncio.run(browser_reader.read_browser_tab_impl("t1", mode="text", port=9222))

        class _LongSess(_FakeSess):
            async def eval(self, expr: str, timeout: float = 5.0):
                return {"title": "Docs", "url": "https://copilot.cloud.microsoft/home", "text": "A" * 1200}

        with patch.object(browser_reader, "list_targets", new=AsyncMock(return_value=fake_targets)), \
             patch.object(browser_reader, "CdpSession", _LongSess):
            page1 = asyncio.run(browser_reader.read_browser_tab_impl("t1", mode="text", start_char=0, max_chars=500, port=9222))
            self.assertTrue(page1["truncated"])
            self.assertEqual(page1["next_char"], 500)
            self.assertEqual(len(page1["content"]), 500)


class CopilotWebDriverTests(unittest.TestCase):
    def test_is_copilot_url(self) -> None:
        self.assertTrue(is_copilot_url("https://copilot.cloud.microsoft/home"))
        self.assertTrue(is_copilot_url("https://copilot.microsoft.com/chats/1"))
        self.assertFalse(is_copilot_url("https://gemini.google.com/app"))

    def test_copilot_driver_reuses_tab_and_waits_for_toolbar(self) -> None:
        sent_methods: list[str] = []
        poll_step = {"n": 0}

        class _FakeCdp:
            def __init__(self, ws_url: str) -> None:
                self.ws_url = ws_url

            async def connect(self, timeout: float = 5.0) -> None:
                pass

            async def send(self, method: str, params=None, timeout: float = 5.0):
                sent_methods.append(method)
                return {}

            async def eval(self, expr: str, timeout: float = 5.0):
                if "document.activeElement === box" in expr:
                    return True
                if "('send')" in expr:
                    return True
                poll_step["n"] += 1
                if poll_step["n"] == 1:
                    return {"url": "https://copilot.cloud.microsoft/home", "login": False, "ready": True, "count": 1, "reply_text": "你好", "done_toolbar": True, "generating": False, "model_label": "深度思考"}
                if poll_step["n"] == 2:
                    return {"url": "https://copilot.cloud.microsoft/home", "login": False, "ready": True, "count": 2, "reply_text": "正在回答...", "done_toolbar": False, "generating": True, "model_label": "深度思考"}
                return {"url": "https://copilot.cloud.microsoft/home", "login": False, "ready": True, "count": 2, "reply_text": "最终完整答复", "done_toolbar": True, "generating": False, "model_label": "深度思考"}

            async def close(self) -> None:
                pass

        fake_tabs = [{"id": "c1", "title": "Microsoft Copilot", "url": "https://copilot.cloud.microsoft/home", "wsUrl": "ws://127.0.0.1:9222/c1"}]
        drv = CopilotWebDriver(port=9222)
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver.list_copilot_tabs", new=AsyncMock(return_value=fake_tabs)), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver.CdpSession", _FakeCdp), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver._SETTLE_GRACE_S", 0.01), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver._POLL_INTERVAL_S", 0.01):
            res = asyncio.run(drv.ask("测试提问"))

        self.assertTrue(res.ok)
        self.assertEqual(res.text, "最终完整答复")
        self.assertEqual(res.model_label, "深度思考")
        self.assertNotIn("Page.bringToFront", sent_methods)
        self.assertIn("Emulation.setFocusEmulationEnabled", sent_methods)
        self.assertIn("Input.insertText", sent_methods)

    def test_copilot_driver_fast_retry_and_multi_loop_lock(self) -> None:
        retried_click = {"n": 0}
        step = {"n": 0}

        class _RetryCdp:
            def __init__(self, ws_url: str) -> None:
                pass

            async def connect(self, timeout: float = 5.0) -> None:
                pass

            async def send(self, method: str, params=None, timeout: float = 5.0):
                return {}

            async def eval(self, expr: str, timeout: float = 5.0):
                if "document.activeElement === box" in expr:
                    return True
                if "('send')" in expr:
                    return True
                if "('retry')" in expr:
                    retried_click["n"] += 1
                    return True
                step["n"] += 1
                if step["n"] == 1:
                    return {"url": "https://copilot.cloud.microsoft/home", "login": False, "ready": True, "count": 0, "reply_text": "", "done_toolbar": False, "has_retry": False, "generating": False, "model_label": "自动"}
                if step["n"] == 2:
                    return {"url": "https://copilot.cloud.microsoft/chats/new1", "login": False, "ready": True, "count": 1, "reply_text": "", "done_toolbar": False, "has_retry": True, "generating": False, "model_label": "自动"}
                if step["n"] <= 5:
                    return {"url": "https://copilot.cloud.microsoft/chats/new1", "login": False, "ready": True, "count": 1, "reply_text": "重试成功答复", "done_toolbar": True, "has_retry": False, "generating": False, "model_label": "深度思考"}
                return {"url": "https://copilot.cloud.microsoft/chats/new1", "login": False, "ready": True, "count": 2, "reply_text": "第二轮答复", "done_toolbar": True, "has_retry": False, "generating": False, "model_label": "深度思考"}

            async def close(self) -> None:
                pass

        fake_tabs = [{"id": "c1", "title": "Copilot", "url": "https://copilot.cloud.microsoft/home", "wsUrl": "ws://127.0.0.1:9222/c1"}]
        drv = CopilotWebDriver(port=9222)
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver.list_copilot_tabs", new=AsyncMock(return_value=fake_tabs)), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver.CdpSession", _RetryCdp), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver._SETTLE_GRACE_S", 0.01), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver._POLL_INTERVAL_S", 0.01):
            # Run in two separate asyncio.run() event loops to verify WeakKeyDictionary lock safety
            res = asyncio.run(drv.ask("retry test"))
            self.assertTrue(res.ok)
            self.assertTrue(res.retried)
            self.assertEqual(retried_click["n"], 1)
            self.assertEqual(res.url, "https://copilot.cloud.microsoft/chats/new1")
            res2 = asyncio.run(drv.ask("second loop test"))
            self.assertTrue(res2.ok)


if __name__ == "__main__":
    unittest.main()
