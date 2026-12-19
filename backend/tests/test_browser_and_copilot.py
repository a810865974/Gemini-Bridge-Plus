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
                if step["n"] in (2, 3):
                    return {"url": "https://copilot.cloud.microsoft/chats/new1", "login": False, "ready": True, "count": 1, "reply_text": "", "done_toolbar": False, "has_retry": True, "generating": False, "model_label": "自动"}
                if step["n"] <= 6:
                    return {"url": "https://copilot.cloud.microsoft/chats/new1", "login": False, "ready": True, "count": 1, "reply_text": "重试成功答复", "done_toolbar": True, "has_retry": False, "generating": False, "model_label": "深度思考"}
                return {"url": "https://copilot.cloud.microsoft/chats/new1", "login": False, "ready": True, "count": 2, "reply_text": "第二轮答复", "done_toolbar": True, "has_retry": False, "generating": False, "model_label": "深度思考"}

            async def close(self) -> None:
                pass

        fake_tabs = [{"id": "c1", "title": "Copilot", "url": "https://copilot.cloud.microsoft/home", "wsUrl": "ws://127.0.0.1:9222/c1"}]
        drv = CopilotWebDriver(port=9222)
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver.list_copilot_tabs", new=AsyncMock(return_value=fake_tabs)), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver.CdpSession", _RetryCdp), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver._SETTLE_GRACE_S", 0.01), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver._RETRY_ERROR_GRACE_S", 0.01), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver._POLL_INTERVAL_S", 0.01):
            # Run in two separate asyncio.run() event loops to verify WeakKeyDictionary lock safety
            res = asyncio.run(drv.ask("retry test"))
            self.assertTrue(res.ok)
            self.assertTrue(res.retried)
            self.assertEqual(retried_click["n"], 1)
            self.assertEqual(res.url, "https://copilot.cloud.microsoft/chats/new1")
            res2 = asyncio.run(drv.ask("second loop test"))
            self.assertTrue(res2.ok)


class TestCopilotMultiEngineIntegration(unittest.TestCase):
    def test_config_roundtrip_and_routing(self):
        import tempfile
        from gemini_bridge.gembridge_ext.multi_engine.common import VALID_ENGINES, is_web_engine
        from gemini_bridge.gembridge_ext.multi_engine.config import (
            get_multi_engine_config,
            save_multi_engine_config,
        )
        from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager

        self.assertIn("copilot_web", VALID_ENGINES)
        self.assertTrue(is_web_engine("copilot_web"))
        self.assertTrue(is_web_engine("gemini_web"))
        self.assertFalse(is_web_engine("codex"))

        from gemini_bridge.gembridge_ext.multi_engine.prompt_hygiene import build_hygiene_prefix
        self.assertEqual(
            build_hygiene_prefix(
                target_files=["a.py"],
                anchors=[{"path": "a.py", "lines": "1-10"}],
                readonly=True,
                engine="copilot_web",
                is_followup=False,
                inject_repo_map=True,
            ),
            "",
        )

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            cfg0 = get_multi_engine_config(state)
            self.assertTrue(cfg0["copilotWebEnabled"])

            mgr = MultiEngineManager(state)
            eng, auto_routed, _ = mgr.resolve_engine_route(engine="copilot_web", readonly=True, cfg=cfg0)
            self.assertEqual(eng, "copilot_web")
            self.assertFalse(auto_routed)

            with self.assertRaises(ValueError):
                mgr.resolve_engine_route(engine="copilot_web", readonly=False, cfg=cfg0)

            self.assertEqual(mgr._format_badge("copilot_web", "", ""), "Copilot Web")
            self.assertEqual(mgr._format_badge("copilot_web", "深度思考", ""), "Copilot Web · 深度思考")

            cfg_off = save_multi_engine_config(state, {"copilotWebEnabled": False})
            self.assertFalse(cfg_off["copilotWebEnabled"])
            with self.assertRaises(ValueError):
                mgr.resolve_engine_route(engine="copilot_web", readonly=True, cfg=cfg_off)

            cfg_only_cw = save_multi_engine_config(
                state,
                {
                    "codexEnabled": False,
                    "agyEnabled": False,
                    "geminiWebEnabled": False,
                    "geminiWeb2Enabled": False,
                    "copilotWebEnabled": True,
                },
            )
            with self.assertRaises(RuntimeError):
                mgr.resolve_engine_route(engine="auto", readonly=True, cfg=cfg_only_cw)
            eng_explicit, is_auto, _ = mgr.resolve_engine_route(engine="copilot_web", readonly=True, cfg=cfg_only_cw)
            self.assertEqual(eng_explicit, "copilot_web")
            self.assertFalse(is_auto)

    def test_copilot_web_runner_ok_login_and_cancel(self):
        from gemini_bridge.gembridge_ext.copilot_web.driver import CopilotWebResult
        from gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner import run_copilot_web_consult

        applied: list[tuple[str, str]] = []
        streamed: list[str] = []

        ok_res = CopilotWebResult(
            status="ok",
            text="Copilot 分析结论",
            tab_id="tab-99",
            url="https://copilot.cloud.microsoft/chats/abc",
            model_label="深度思考",
            elapsed_ms=1234,
        )
        with patch(
            "gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner.CopilotWebDriver.ask",
            new=AsyncMock(return_value=ok_res),
        ):
            out = asyncio.run(
                run_copilot_web_consult(
                    prompt="帮我看一下这个设计",
                    on_model_applied=lambda m, e: applied.append((m, e)),
                    on_text=lambda t: streamed.append(t),
                )
            )
        self.assertEqual(out["status"], "completed")
        self.assertEqual(out["threadId"], "tab-99")
        self.assertEqual(out["assistantText"], "Copilot 分析结论")
        self.assertEqual(applied, [("深度思考", "")])
        self.assertEqual(streamed, ["Copilot 分析结论"])

        login_res = CopilotWebResult(status="login_required", error="需要登录")
        with patch(
            "gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner.CopilotWebDriver.ask",
            new=AsyncMock(return_value=login_res),
        ):
            out_login = asyncio.run(run_copilot_web_consult(prompt="hi"))
        self.assertEqual(out_login["status"], "failed")
        self.assertEqual(out_login["errorKind"], "login_required")

        async def _run_cancel():
            ev = asyncio.Event()
            ev.set()
            return await run_copilot_web_consult(prompt="cancel me", cancel_event=ev)

        out_cancel = asyncio.run(_run_cancel())
        self.assertEqual(out_cancel["status"], "interrupted")
        self.assertEqual(out_cancel["errorKind"], "cancelled")

    def test_copilot_model_switch_and_repo_pdf_packager(self):
        import io
        import subprocess
        import tempfile
        import zipfile
        import pymupdf
        from gemini_bridge.gembridge_ext.copilot_web.driver import (
            CopilotWebDriver,
            CopilotWebResult,
            _resolve_model_keywords,
            build_repo_archive_pdf,
        )
        from gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner import run_copilot_web_consult

        self.assertIn("深度思考", _resolve_model_keywords("deep"))
        self.assertIn("快速响应", _resolve_model_keywords("fast"))
        self.assertIn("自动", _resolve_model_keywords("auto"))

        # Test build_repo_archive_pdf on a tiny temp git repository
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "sample_repo"
            repo.mkdir()
            (repo / "hello.py").write_text("print('hi')\n", encoding="utf-8")
            subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(repo), check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), check=True, capture_output=True)
            subprocess.run(["git", "add", "hello.py"], cwd=str(repo), check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

            out_pdf = Path(tmp) / "out.pdf"
            res_pdf = build_repo_archive_pdf(repo, output_path=out_pdf)
            self.assertEqual(res_pdf, out_pdf)
            doc = pymupdf.open(str(out_pdf))
            try:
                self.assertIn("sample_repo.zip", doc.embfile_names())
                raw_zip = doc.embfile_get("sample_repo.zip")
                with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
                    self.assertIn("hello.py", zf.namelist())
                    self.assertEqual(zf.read("hello.py").decode("utf-8").strip(), "print('hi')")
            finally:
                doc.close()

        # Test 2-level model switching via mocked CDP
        sent: list[tuple[str, dict]] = []

        class _ModelCdp:
            async def send(self, method: str, params: dict, timeout: float = 5.0):
                sent.append((method, params))
                return {}

            async def eval(self, expr: str, timeout: float = 5.0):
                if "aria-haspopup" in expr and "fui-MenuItem" in expr:
                    return {"x": 400, "y": 90}
                if "menuitemradio" in expr:
                    return {"x": 680, "y": 220}
                if "slice(0, 40)" in expr:
                    return "深度思考"
                return {"x": 300, "y": 24, "text": "自动"}

        drv = CopilotWebDriver(port=9222)
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver.asyncio.sleep", new=AsyncMock()):
            applied_label = asyncio.run(drv._select_model(_ModelCdp(), "deep", "自动"))
        self.assertEqual(applied_label, "深度思考")
        mouse_events = [p.get("type") for m, p in sent if m == "Input.dispatchMouseEvent"]
        self.assertGreaterEqual(mouse_events.count("mousePressed"), 2)

        # Test runner forwards model & attach_repo_root when __REPO_PDF__ is requested
        mock_ask = AsyncMock(return_value=CopilotWebResult(status="ok", text="ok", model_label="深度思考"))
        with patch("gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner.CopilotWebDriver.ask", mock_ask):
            asyncio.run(
                run_copilot_web_consult(
                    prompt="review repo",
                    model="deep",
                    project_root=Path("."),
                    target_files=["__REPO_PDF__"],
                )
            )
        self.assertEqual(mock_ask.call_args.kwargs["model"], "deep")
        self.assertEqual(mock_ask.call_args.kwargs["attach_repo_root"], Path("."))

    def test_session_store_persistence_status_and_copilot_connect_cleanup_streaming(self):
        import tempfile
        from gemini_bridge.gembridge_ext.copilot_web.driver import CopilotWebDriver
        from gemini_bridge.gembridge_ext.multi_engine.session_store import SessionStore

        # 1. SessionStore records persistence failure and clears it on subsequent success
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            with patch(
                "gemini_bridge.gembridge_ext.multi_engine.session_store.write_json",
                side_effect=PermissionError("disk readonly"),
            ):
                store.save_session_entry("conv-1", {"engine": "codex", "updatedTs": 1.0})
            st_fail = store.persistence_status()
            self.assertFalse(st_fail["ok"])
            self.assertEqual(st_fail["failure_count"], 1)
            self.assertIn("sessions", st_fail["errors"])

            store.save_session_entry("conv-1", {"engine": "codex", "updatedTs": 2.0})
            st_ok = store.persistence_status()
            self.assertTrue(st_ok["ok"])
            self.assertEqual(st_ok["failure_count"], 1)
            self.assertEqual(st_ok["errors"], {})

        # 2. CopilotWebDriver closes CDP even when connect() raises
        closed = {"n": 0}

        class _FailConnectCdp:
            def __init__(self, ws_url: str):
                self.ws_url = ws_url

            async def connect(self, timeout: float = 8.0) -> None:
                raise RuntimeError("handshake failed")

            async def close(self) -> None:
                closed["n"] += 1

        fake_tabs = [{"id": "c1", "title": "Copilot", "url": "https://copilot.cloud.microsoft/home", "wsUrl": "ws://127.0.0.1:9222/c1"}]
        drv = CopilotWebDriver(port=9222)
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver.list_copilot_tabs", new=AsyncMock(return_value=fake_tabs)), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver.CdpSession", _FailConnectCdp):
            with self.assertRaisesRegex(RuntimeError, "handshake failed"):
                asyncio.run(drv.ask("hello"))
        self.assertEqual(closed["n"], 1)

        # 3. CopilotWebDriver streams on_text during _wait_response
        chunks_seen: list[str] = []
        poll_n = {"n": 0}

        class _StreamCdp:
            async def eval(self, expr: str, timeout: float = 5.0):
                poll_n["n"] += 1
                if poll_n["n"] == 1:
                    return {"url": "https://copilot.cloud.microsoft/c/1", "login": False, "count": 1, "reply_text": "第一段", "done_toolbar": False, "has_retry": False, "generating": True, "model_label": "深度思考"}
                return {"url": "https://copilot.cloud.microsoft/c/1", "login": False, "count": 1, "reply_text": "第一段+完整回复", "done_toolbar": True, "has_retry": False, "generating": False, "model_label": "深度思考"}

        with patch("gemini_bridge.gembridge_ext.copilot_web.driver._SETTLE_GRACE_S", 0.01), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver._POLL_INTERVAL_S", 0.01):
            st, txt, _, _, _ = asyncio.run(
                drv._wait_response(_StreamCdp(), baseline_count=0, prev_text="", timeout_s=5.0, on_text=chunks_seen.append)
            )
        self.assertEqual(st, "ok")
        self.assertEqual(txt, "第一段+完整回复")
        self.assertEqual(chunks_seen, ["第一段", "第一段+完整回复"])


if __name__ == "__main__":
    unittest.main()
