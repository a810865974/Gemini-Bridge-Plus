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

        # Visual mode must also block pre-screenshot and post-screenshot redirects to sensitive URLs
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            fake_cfg = {"baseUrl": "https://vlm.example/v1", "model": "Qwen3.8-Flash", "apiKey": "k"}

            class _MidRedirectSess(_FakeSess):
                def __init__(self, ws_url: str) -> None:
                    super().__init__(ws_url)
                    self._calls = 0

                async def eval(self, expr: str, timeout: float = 5.0):
                    self._calls += 1
                    if self._calls == 1:
                        return {"title": "Docs", "url": "https://copilot.cloud.microsoft/home"}
                    return {"title": "Sign in", "url": "https://accounts.google.com/v3/signin"}

            with patch.object(browser_reader, "list_targets", new=AsyncMock(return_value=fake_targets)), \
                 patch.object(browser_reader.ai_reviewer, "is_flash_model_ready", return_value=(True, fake_cfg, "")), \
                 patch.object(browser_reader.visual_inspector, "_call_flash_vlm") as mock_vlm:
                with patch.object(browser_reader, "CdpSession", _RedirectSess):
                    with self.assertRaises(PermissionError):
                        asyncio.run(
                            browser_reader.read_browser_tab_impl(
                                "t1", mode="visual", question="check", port=9222, state_dir=state
                            )
                        )
                with patch.object(browser_reader, "CdpSession", _MidRedirectSess):
                    with self.assertRaises(PermissionError):
                        asyncio.run(
                            browser_reader.read_browser_tab_impl(
                                "t1", mode="visual", question="check", port=9222, state_dir=state
                            )
                        )
                mock_vlm.assert_not_called()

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
                if "menuitemradio" in expr:
                    return {"x": 680, "y": 220}
                if "fui-MenuItem" in expr:
                    return None
                if "模型选择器" in expr and "reply_text" not in expr:
                    if "slice(0, 40)" in expr:
                        return "深度思考"
                    return {"x": 300, "y": 24, "text": "自动"}
                poll_step["n"] += 1
                if poll_step["n"] == 1:
                    return {"url": "https://copilot.cloud.microsoft/home", "login": False, "ready": True, "count": 1, "reply_text": "你好", "done_toolbar": True, "generating": False, "model_label": "自动"}
                if poll_step["n"] == 2:
                    return {"url": "https://copilot.cloud.microsoft/home", "login": False, "ready": True, "count": 2, "reply_text": "正在回答...", "done_toolbar": False, "generating": True, "model_label": "深度思考"}
                return {"url": "https://copilot.cloud.microsoft/home", "login": False, "ready": True, "count": 2, "reply_text": "最终完整答复", "done_toolbar": True, "generating": False, "model_label": "深度思考"}

            async def close(self) -> None:
                pass

        fake_tabs = [{"id": "c1", "title": "Microsoft Copilot", "url": "https://copilot.cloud.microsoft/home", "wsUrl": "ws://127.0.0.1:9222/c1"}]
        drv = CopilotWebDriver(port=9222)
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver.list_copilot_tabs", new=AsyncMock(return_value=fake_tabs)), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver.CdpSession", _FakeCdp), \
             patch.object(drv, "_select_model", wraps=drv._select_model) as select_model, \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver._SETTLE_GRACE_S", 0.01), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver._POLL_INTERVAL_S", 0.01):
            res = asyncio.run(drv.ask("测试提问"))

        self.assertEqual(select_model.await_args.args[1:], ("deep", "自动"))
        self.assertLess(sent_methods.index("Emulation.setFocusEmulationEnabled"), sent_methods.index("Input.dispatchMouseEvent"))
        self.assertLess(sent_methods.index("Input.dispatchMouseEvent"), sent_methods.index("Input.insertText"))
        self.assertTrue(res.ok)
        self.assertEqual(res.text, "最终完整答复")
        self.assertEqual(res.model_label, "深度思考")
        self.assertNotIn("Page.bringToFront", sent_methods)
        self.assertIn("Emulation.setFocusEmulationEnabled", sent_methods)
        self.assertIn("Input.insertText", sent_methods)

    def test_empty_model_stops_before_submit_if_deep_switch_fails(self) -> None:
        drv = CopilotWebDriver(port=9222)
        tab = {"id": "c1", "url": "https://copilot.cloud.microsoft/home", "wsUrl": "ws://localhost/c1"}
        cdp = AsyncMock()
        cdp.eval.return_value = {"ready": True, "model_label": "自动"}
        with patch.object(drv, "_acquire_tab", new=AsyncMock(return_value=tab)), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver.CdpSession", return_value=cdp), \
             patch.object(drv, "_select_model_once", new=AsyncMock(return_value="自动")) as attempt, \
             patch.object(drv, "_submit_prompt", new=AsyncMock()) as submit:
            result = asyncio.run(drv.ask("测试提问", model=""))
        self.assertEqual(result.status, "error")
        self.assertIn("深度思考", result.error)
        self.assertEqual(attempt.await_count, 3)
        submit.assert_not_awaited()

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
            res = asyncio.run(drv.ask("retry test", model="auto"))
            self.assertTrue(res.ok)
            self.assertTrue(res.retried)
            self.assertEqual(retried_click["n"], 1)
            self.assertEqual(res.url, "https://copilot.cloud.microsoft/chats/new1")
            res2 = asyncio.run(drv.ask("second loop test"))
            self.assertTrue(res2.ok)

    def test_copilot_state_js_skips_markdown_reply_and_supports_prev_sig(self) -> None:
        from gemini_bridge.gembridge_ext.copilot_web.driver import _copilot_state_js

        js = _copilot_state_js("42:abcd")
        self.assertTrue(js.endswith('("42:abcd")'))
        self.assertIn("closest('[data-testid=\"markdown-reply\"]')", js)
        self.assertIn("reply_text_omitted", js)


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
            self.assertEqual(mgr._format_badge("copilot_web", "deep", ""), "Copilot Web · 深度思考")
            for model, effort, expected in (
                ("", "", "deep"), ("", "deep", "deep"), ("", "fast", "fast"),
                ("", "auto", "auto"), (" fast ", "deep", "fast"), ("auto", "fast", "auto"),
            ):
                with self.subTest(model=model, effort=effort):
                    params = mgr._resolve_params(
                        engine="copilot_web", readonly=True, effort=effort, model=model, explicit_override=True,
                    )
                    self.assertEqual(params[:3], ("copilot_web", expected, ""))
            self.assertEqual(mgr._format_badge("copilot_web", "深度思考", ""), "Copilot Web · 深度思考")
            for tier, label, aliases in (
                ("deep", "深度思考", ("deep", "high", "medium", "xhigh", "max", "ultra", "think", "thinking", "深度", "深度思考")),
                ("fast", "快速响应", ("fast", "low", "quick", "快速", "快速响应")),
                ("auto", "自动", ("auto", "自动")),
            ):
                for alias in aliases:
                    with self.subTest(alias=alias):
                        params = mgr._resolve_params(
                            engine="copilot_web", readonly=True, effort=alias, model="", explicit_override=True,
                        )
                        self.assertEqual(params[:3], ("copilot_web", tier, ""))
                        self.assertEqual(mgr._format_badge("copilot_web", alias, ""), f"Copilot Web · {label}")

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
            "gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner.ensure_chrome_running",
            new=AsyncMock(return_value=False),
        ), patch(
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
            "gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner.ensure_chrome_running",
            new=AsyncMock(return_value=False),
        ), patch(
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

    def test_copilot_web_runner_default_timeout_and_cancel_passthrough(self):
        from gemini_bridge.gembridge_ext.copilot_web.driver import CopilotWebResult
        from gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner import run_copilot_web_consult

        ok_res = CopilotWebResult(status="ok", text="done", tab_id="tab-1")

        async def _run_default():
            ev = asyncio.Event()
            mock_ask = AsyncMock(return_value=ok_res)
            with patch(
                "gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner.ensure_chrome_running",
                new=AsyncMock(return_value=False),
            ), patch(
                "gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner.CopilotWebDriver.ask",
                new=mock_ask,
            ):
                out = await run_copilot_web_consult(prompt="default timeout", cancel_event=ev)
            return out, mock_ask, ev

        out_default, mock_default, ev_default = asyncio.run(_run_default())
        self.assertEqual(out_default["status"], "completed")
        self.assertEqual(mock_default.call_args.kwargs["timeout_s"], 0.0)
        self.assertEqual(mock_default.call_args.kwargs["model"], "deep")
        self.assertIs(mock_default.call_args.kwargs["cancel_event"], ev_default)

        async def _slow_ensure(*_a, **_kw):
            await asyncio.sleep(0.06)
            return False

        mock_slow = AsyncMock(return_value=ok_res)
        with patch("gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner.ensure_chrome_running", new=_slow_ensure), \
             patch("gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner.CopilotWebDriver.ask", new=mock_slow):
            out_slow = asyncio.run(run_copilot_web_consult(prompt="slow chrome launch", timeout_sec=0))
        self.assertEqual(out_slow["status"], "completed")
        self.assertEqual(mock_slow.call_args.kwargs["timeout_s"], 0.0)

        mock_explicit = AsyncMock(return_value=ok_res)
        with patch(
            "gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner.ensure_chrome_running",
            new=AsyncMock(return_value=False),
        ), patch(
            "gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner.CopilotWebDriver.ask",
            new=mock_explicit,
        ):
            out_explicit = asyncio.run(run_copilot_web_consult(prompt="explicit timeout", timeout_sec=45, model=" "))
        self.assertEqual(mock_explicit.call_args.kwargs["model"], "deep")
        self.assertEqual(out_explicit["status"], "completed")
        self.assertEqual(mock_explicit.call_args.kwargs["timeout_s"], 45.0)

        cancelled_res = CopilotWebResult(status="cancelled", tab_id="tab-2")
        with patch(
            "gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner.ensure_chrome_running",
            new=AsyncMock(return_value=False),
        ), patch(
            "gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner.CopilotWebDriver.ask",
            new=AsyncMock(return_value=cancelled_res),
        ):
            out_cancelled = asyncio.run(run_copilot_web_consult(prompt="driver cancelled"))
        self.assertEqual(out_cancelled["status"], "interrupted")
        self.assertEqual(out_cancelled["errorKind"], "cancelled")

    def test_upload_guard_failed_network_with_stuck_dom_busy_exits_fast(self):
        from types import SimpleNamespace
        from gemini_bridge.gembridge_ext.copilot_web import upload_guard

        class _FakeCdp:
            async def eval(self, _js, timeout=3.0):
                return {"allPresent": False, "busy": True, "progressSig": "p:0"}

        monitor, clock = SimpleNamespace(in_flight=set(), completed_chunks=0, failed_count=1), [100.0]
        async def _fake_sleep(sec, _ev=None):
            clock[0] += float(sec)
            return False

        with patch.object(upload_guard.time, "monotonic", side_effect=lambda: clock[0]):
            res = asyncio.run(upload_guard.wait_for_upload_ready(_FakeCdp(), ["repo.pdf"], monitor, total_bytes=1024 * 1024, sleep_fn=_fake_sleep))
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "upload_network_failed")
        self.assertLess(clock[0] - 100.0, 10.0)

    def test_copilot_total_deadline_submit_cancel_and_graceful_partial_text(self):
        from gemini_bridge.gembridge_ext.copilot_web.driver import CopilotWebDriver, CopilotWebResult
        from gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner import run_copilot_web_consult

        # 1. Unified total_deadline budget: retry stage uses remaining <= total_deadline - now
        now = {"t": 100.0}
        wait_timeouts: list[float] = []

        class _BudgetCdp:
            def __init__(self, ws_url: str):
                self.ws_url = ws_url

            async def connect(self, timeout: float = 8.0) -> None:
                pass

            async def eval(self, expr: str, timeout: float = 5.0):
                if "'retry'" in expr:
                    return True
                return {"url": "https://copilot.cloud.microsoft/c/1", "login": False, "ready": True, "generating": False, "count": 0, "reply_text": "", "model_label": "深度思考"}

            async def send(self, method: str, params: dict, timeout: float = 5.0):
                return {}

            async def close(self) -> None:
                pass

        async def _fake_wait(self_drv, cdp, *, baseline_count, prev_text, timeout_s, cancel_event=None, on_progress=None, on_text=None):
            wait_timeouts.append(timeout_s)
            if len(wait_timeouts) == 1:
                now["t"] += 85.0
                return "stalled", "", "", "https://copilot.cloud.microsoft/c/1", "stalled"
            return "ok", "recovered", "深度思考", "https://copilot.cloud.microsoft/c/1", ""

        fake_tabs = [{"id": "c-budget", "title": "Copilot", "url": "https://copilot.cloud.microsoft/home", "wsUrl": "ws://127.0.0.1:9222/c"}]
        drv = CopilotWebDriver(port=9222)
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver.list_copilot_tabs", new=AsyncMock(return_value=fake_tabs)), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver.CdpSession", _BudgetCdp), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver.time.monotonic", side_effect=lambda: now["t"]), \
             patch.object(CopilotWebDriver, "_submit_prompt", new=AsyncMock(return_value=True)), \
             patch.object(CopilotWebDriver, "_wait_response", new=_fake_wait):
            res_budget = asyncio.run(drv.ask("hello", timeout_s=100.0))
        self.assertEqual(res_budget.status, "ok")
        self.assertTrue(res_budget.retried)
        self.assertEqual(wait_timeouts, [100.0, 15.0])

        # 2. _submit_prompt cancels mid-submission without clicking send or pressing Enter
        sent_methods: list[tuple[str, dict]] = []
        eval_exprs: list[str] = []

        async def _run_submit_cancel():
            ev = asyncio.Event()

            class _CancelSubmitCdp:
                async def send(self, method: str, params: dict, timeout: float = 5.0):
                    sent_methods.append((method, params))
                    if method == "Input.insertText":
                        ev.set()
                    return {}

                async def eval(self, expr: str, timeout: float = 5.0):
                    eval_exprs.append(expr)
                    return True

            return await drv._submit_prompt(_CancelSubmitCdp(), "hello", cancel_event=ev)

        submitted = asyncio.run(_run_submit_cancel())
        self.assertFalse(submitted)
        self.assertFalse(any("'send'" in e for e in eval_exprs))
        self.assertFalse(any(m == "Input.dispatchKeyEvent" and p.get("key") == "Enter" for m, p in sent_methods))

        # 3. run_copilot_web_consult preserves partial text & tab_id on graceful cancel within grace period
        async def _run_graceful_cancel():
            ev = asyncio.Event()

            async def _slow_ask(self_drv, *args, **kwargs):
                await ev.wait()
                await asyncio.sleep(0.01)
                return CopilotWebResult(status="cancelled", tab_id="tab-grace", text="部分流式文本")

            async def _trigger_cancel():
                await asyncio.sleep(0.01)
                ev.set()

            with patch(
                "gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner.ensure_chrome_running",
                new=AsyncMock(return_value=False),
            ), patch.object(CopilotWebDriver, "ask", new=_slow_ask):
                trigger_task = asyncio.create_task(_trigger_cancel())
                try:
                    return await run_copilot_web_consult(prompt="graceful", cancel_event=ev)
                finally:
                    await trigger_task

        out_grace = asyncio.run(_run_graceful_cancel())
        self.assertEqual(out_grace["status"], "interrupted")
        self.assertEqual(out_grace["errorKind"], "cancelled")
        self.assertEqual(out_grace["threadId"], "tab-grace")
        self.assertEqual(out_grace["assistantText"], "部分流式文本")

        # 4. Preparation exhausting timeout_s returns timeout without calling _submit_prompt
        prep_now = {"t": 200.0}

        class _SlowPrepCdp:
            def __init__(self, ws_url: str):
                self.ws_url = ws_url

            async def connect(self, timeout: float = 8.0) -> None:
                prep_now["t"] += 20.0

            async def close(self) -> None:
                pass

        mock_submit = AsyncMock(return_value=True)
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver.list_copilot_tabs", new=AsyncMock(return_value=fake_tabs)), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver.CdpSession", _SlowPrepCdp), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver.time.monotonic", side_effect=lambda: prep_now["t"]), \
             patch.object(CopilotWebDriver, "_submit_prompt", new=mock_submit):
            res_prep_timeout = asyncio.run(drv.ask("hello", timeout_s=10.0))
        self.assertEqual(res_prep_timeout.status, "timeout")
        mock_submit.assert_not_awaited()

        # 5. Exhausting total_deadline after Input.insertText returns timeout without clicking send
        sub_now = {"t": 300.0}
        sub_evals: list[str] = []
        sub_sends: list[tuple[str, dict]] = []

        class _SubmitTimeoutCdp:
            def __init__(self, ws_url: str):
                self.ws_url = ws_url

            async def connect(self, timeout: float = 8.0) -> None:
                pass

            async def eval(self, expr: str, timeout: float = 5.0):
                sub_evals.append(expr)
                if "ready" in expr and "reply_text" in expr:
                    return {"url": "https://copilot.cloud.microsoft/c/1", "login": False, "ready": True, "generating": False, "count": 0, "reply_text": "", "model_label": "深度思考"}
                return True

            async def send(self, method: str, params: dict, timeout: float = 5.0):
                sub_sends.append((method, params))
                if method == "Input.insertText":
                    sub_now["t"] += 20.0
                return {}

            async def close(self) -> None:
                pass

        with patch("gemini_bridge.gembridge_ext.copilot_web.driver.list_copilot_tabs", new=AsyncMock(return_value=fake_tabs)), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver.CdpSession", _SubmitTimeoutCdp), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver.time.monotonic", side_effect=lambda: sub_now["t"]), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver._sleep_or_cancel", new=AsyncMock(return_value=False)):
            res_sub_timeout = asyncio.run(drv.ask("hello", timeout_s=10.0))
        self.assertEqual(res_sub_timeout.status, "timeout")
        self.assertFalse(any("'send'" in e for e in sub_evals))
        self.assertFalse(any(m == "Input.dispatchKeyEvent" and p.get("key") == "Enter" for m, p in sub_sends))

    def test_copilot_repo_pdf_timeout_skips_upload(self):
        from gemini_bridge.gembridge_ext.copilot_web.driver import CopilotWebDriver

        pdf_now = {"t": 400.0}

        class _PdfCdp:
            def __init__(self, ws_url: str):
                self.ws_url = ws_url

            async def connect(self, timeout: float = 8.0) -> None:
                pass

            async def eval(self, expr: str, timeout: float = 5.0):
                return {"url": "https://copilot.cloud.microsoft/c/1", "login": False, "ready": True, "generating": False, "count": 0, "reply_text": "", "model_label": "深度思考"}

            async def send(self, method: str, params: dict, timeout: float = 5.0):
                return {}

            async def close(self) -> None:
                pass

        def _slow_pdf(root, output_path):
            pdf_now["t"] += 20.0
            Path(output_path).write_bytes(b"%PDF-1.4\n")
            return Path(output_path)

        fake_tabs = [{"id": "c-budget", "title": "Copilot", "url": "https://copilot.cloud.microsoft/home", "wsUrl": "ws://127.0.0.1:9222/c"}]
        drv = CopilotWebDriver(port=9222)
        mock_upload = AsyncMock()
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver.list_copilot_tabs", new=AsyncMock(return_value=fake_tabs)), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver.CdpSession", _PdfCdp), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver.time.monotonic", side_effect=lambda: pdf_now["t"]), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver.build_repo_archive_pdf", side_effect=_slow_pdf), \
             patch.object(CopilotWebDriver, "_upload_files", new=mock_upload):
            res_pdf_timeout = asyncio.run(drv.ask("hello", attach_repo_root=Path("."), timeout_s=10.0))
        self.assertEqual(res_pdf_timeout.status, "timeout")
        mock_upload.assert_not_awaited()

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
        self.assertIn("深度思考", _resolve_model_keywords("high"))
        for effort in ("medium", "xhigh", "max", "ultra"):
            self.assertEqual(_resolve_model_keywords(effort), _resolve_model_keywords("deep"))
        self.assertIn("快速响应", _resolve_model_keywords("low"))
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

            # Dirty working tree (uncommitted edit + untracked file) must be included in the archive PDF
            (repo / "hello.py").write_text("print('dirty')\n", encoding="utf-8")
            (repo / "untracked.py").write_text("x = 1\n", encoding="utf-8")
            out_dirty = Path(tmp) / "dirty.pdf"
            build_repo_archive_pdf(repo, output_path=out_dirty)
            doc_dirty = pymupdf.open(str(out_dirty))
            try:
                raw_dirty = doc_dirty.embfile_get("sample_repo.zip")
                with zipfile.ZipFile(io.BytesIO(raw_dirty)) as zf:
                    self.assertEqual(zf.read("hello.py").decode("utf-8").strip(), "print('dirty')")
                    self.assertIn("untracked.py", zf.namelist())
            finally:
                doc_dirty.close()

        # Test 2-level model switching via mocked CDP
        sent: list[tuple[str, dict]] = []

        class _ModelCdp:
            searches = 0
            reads = 0

            async def send(self, method: str, params: dict, timeout: float = 5.0):
                sent.append((method, params))
                return {}

            async def eval(self, expr: str, timeout: float = 5.0):
                if "aria-haspopup" in expr and "fui-MenuItem" in expr:
                    return {"x": 400, "y": 90}
                if "menuitemradio" in expr:
                    self.searches += 1
                    if self.searches == 1:
                        return None
                    return {"x": 680, "y": 220}
                if "slice(0, 40)" in expr:
                    self.reads += 1
                    return "自动" if self.reads == 1 else "深度思考"
                return {"x": 300, "y": 24, "text": "自动"}

        drv = CopilotWebDriver(port=9222)
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver.asyncio.sleep", new=AsyncMock()):
            applied_label = asyncio.run(drv._select_model(_ModelCdp(), "deep", "自动"))
        self.assertEqual(applied_label, "深度思考")
        self.assertEqual(sent[0], ("Emulation.setFocusEmulationEnabled", {"enabled": True}))
        presses = [p["x"] for m, p in sent if m == "Input.dispatchMouseEvent" and p["type"] == "mousePressed"]
        self.assertEqual(presses, [300, 400, 680, 300, 680])

        # Test runner attaches repo PDF by default when project_root is set, and skips only on __NO_REPO_PDF__
        mock_ask = AsyncMock(return_value=CopilotWebResult(status="ok", text="ok", model_label="深度思考"))
        with patch(
            "gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner.ensure_chrome_running",
            new=AsyncMock(return_value=False),
        ), patch("gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner.CopilotWebDriver.ask", mock_ask):
            asyncio.run(
                run_copilot_web_consult(
                    prompt="review repo",
                    model="deep",
                    project_root=Path("."),
                )
            )
            self.assertEqual(mock_ask.call_args.kwargs["model"], "deep")
            self.assertEqual(mock_ask.call_args.kwargs["attach_repo_root"], Path("."))

            asyncio.run(
                run_copilot_web_consult(
                    prompt="quick chat",
                    project_root=Path("."),
                    target_files=["__NO_REPO_PDF__"],
                )
            )
            self.assertIsNone(mock_ask.call_args.kwargs["attach_repo_root"])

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

    def test_get_copilot_web_status_and_cold_start_runner(self):
        from gemini_bridge.gembridge_ext.copilot_web.driver import (
            CopilotWebDriver,
            CopilotWebResult,
            get_copilot_web_status,
        )
        from gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner import run_copilot_web_consult

        # 1. CDP unreachable
        with patch(
            "gemini_bridge.gembridge_ext.copilot_web.driver.list_copilot_tabs",
            new=AsyncMock(side_effect=ConnectionRefusedError("refused")),
        ):
            res_down = asyncio.run(get_copilot_web_status(port=9222))
        self.assertFalse(res_down["ok"])
        self.assertEqual(res_down["engine"], "copilot_web")
        self.assertEqual(res_down["binary"], "cdp:9222")
        self.assertIn("未启动", res_down["message"])

        # 2. CDP reachable, no Copilot tab
        with patch(
            "gemini_bridge.gembridge_ext.copilot_web.driver.list_copilot_tabs",
            new=AsyncMock(return_value=[]),
        ):
            res_notab = asyncio.run(get_copilot_web_status(port=9222))
        self.assertFalse(res_notab["ok"])
        self.assertIn("未打开 Copilot 标签页", res_notab["message"])

        # 3. Copilot tab ready
        closed = {"n": 0}

        class _ReadyCdp:
            def __init__(self, ws_url: str):
                self.ws_url = ws_url

            async def connect(self, timeout: float = 4.0) -> None:
                pass

            async def eval(self, expr: str, timeout: float = 4.0):
                return {"url": "https://copilot.cloud.microsoft/", "login": False, "ready": True, "model_label": "深度思考"}

            async def close(self) -> None:
                closed["n"] += 1

        fake_tabs = [{"id": "c1", "title": "Copilot", "url": "https://copilot.cloud.microsoft/", "wsUrl": "ws://127.0.0.1:9222/c1"}]
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver.list_copilot_tabs", new=AsyncMock(return_value=fake_tabs)), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver.CdpSession", _ReadyCdp):
            res_ok = asyncio.run(get_copilot_web_status(port=9222))
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["binary"], "cdp:9222")
        self.assertIn("已就绪", res_ok["message"])
        self.assertIn("深度思考", res_ok["message"])
        self.assertEqual(closed["n"], 1)

        # 4. Controlled cold start passes chrome_path & profile_dir to ensure_chrome_running
        progress: list[str] = []
        mock_ensure = AsyncMock(return_value=True)
        mock_ask = AsyncMock(return_value=CopilotWebResult(status="ok", text="cold-ok"))
        with patch("gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner.ensure_chrome_running", new=mock_ensure), \
             patch("gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner.CopilotWebDriver.ask", new=mock_ask):
            out = asyncio.run(
                run_copilot_web_consult(
                    prompt="cold start",
                    config={
                        "geminiWebPort": 9333,
                        "geminiWebChromePath": "C:/Chrome/chrome.exe",
                        "geminiWebProfileDir": "C:/profile",
                    },
                    on_progress=progress.append,
                )
            )
        self.assertEqual(out["status"], "completed")
        pool_cfg = mock_ensure.call_args.args[0]
        self.assertEqual(pool_cfg.port, 9333)
        self.assertEqual(pool_cfg.chrome_path, "C:/Chrome/chrome.exe")
        self.assertEqual(pool_cfg.profile_dir, Path("C:/profile"))
        self.assertTrue(any("已后台启动 Chrome" in p for p in progress))

        # 5. _acquire_tab marks newly created tabs for extended readiness wait
        drv = CopilotWebDriver(port=9222)
        with patch("gemini_bridge.gembridge_ext.copilot_web.driver.list_copilot_tabs", new=AsyncMock(return_value=[])), \
             patch("gemini_bridge.gembridge_ext.copilot_web.driver.create_tab", new=AsyncMock(return_value={"id": "new1", "url": "https://copilot.cloud.microsoft/", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/new1"})):
            tab = asyncio.run(drv._acquire_tab())
        self.assertTrue(tab.get("_created"))

    def test_check_chat_accepts_home_blank_page_and_rejects_existing_chat(self):
        from gemini_bridge.gembridge_ext.copilot_web.driver import CopilotWebDriver
        from gemini_bridge.gembridge_ext.gemini_web.cdp_client import CdpError

        tab = {"_target": "https://copilot.cloud.microsoft/", "_new_chat": True}
        for blank_url in (
            "https://copilot.cloud.microsoft/",
            "https://copilot.cloud.microsoft/home",
            "https://copilot.cloud.microsoft/HOME/",
            "https://copilot.cloud.microsoft/chat",
            "https://copilot.cloud.microsoft/chats",
        ):
            CopilotWebDriver._check_chat(tab, {"url": blank_url, "count": 0, "generating": False})

        with self.assertRaisesRegex(CdpError, r"未确认 Copilot 已进入空白对话.*chats/abc123"):
            CopilotWebDriver._check_chat(
                tab, {"url": "https://copilot.cloud.microsoft/chats/abc123", "count": 0, "generating": False}
            )
        with self.assertRaisesRegex(CdpError, r"未确认 Copilot 已进入空白对话"):
            CopilotWebDriver._check_chat(
                tab, {"url": "https://copilot.cloud.microsoft/home", "count": 1, "generating": False}
            )


if __name__ == "__main__":
    unittest.main()
