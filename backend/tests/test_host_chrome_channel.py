"""Tests for port-9223 HostChromeChannel: cold-start, single-tab invariant, idle reap, lock mutex, windowMode decoupling."""
from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gemini_bridge.gembridge_ext.gemini_web import host_channel, usage_quota  # noqa: E402
from gemini_bridge.gembridge_ext.gemini_web.host_channel import HostChromeChannel  # noqa: E402
from gemini_bridge.gembridge_ext.hub_native_ops import _op_gemini_web_move_secondary_desktop  # noqa: E402
from gemini_bridge.gembridge_ext.multi_engine.config import (  # noqa: E402
    get_multi_engine_config,
    save_multi_engine_config,
)
from gemini_bridge.gembridge_ext.multi_engine.gemini_web_runner import build_chrome_pool_config  # noqa: E402


class _FakeCdpSession:
    def __init__(self, ws_url: str, *, on_send=None, eval_result="") -> None:
        self.ws_url = ws_url
        self._on_send = on_send
        self._eval_result = eval_result
        self.sent: list[tuple[str, dict | None]] = []
        self.connected = False
        self.closed = False

    async def connect(self, timeout: float = 8.0) -> "_FakeCdpSession":
        self.connected = True
        return self

    async def send(self, method: str, params: dict | None = None, *, timeout: float | None = 15.0):
        self.sent.append((method, params))
        if self._on_send is not None:
            return self._on_send(self.ws_url, method, params)
        return {"success": True}

    async def eval(self, _expr: str, **_kwargs):
        return self._eval_result

    async def close(self) -> None:
        self.closed = True


class TestHostChromeChannel(unittest.IsolatedAsyncioTestCase):
    def tearDown(self) -> None:
        host_channel.reset_host_channels()

    async def test_cold_start_respects_gemini_web2_enabled_and_uses_secondary_desktop(self) -> None:
        ch = HostChromeChannel(port=9223, idle_reap_sec=0)
        captured_cfg = []

        async def _fake_ensure(pool_cfg):
            captured_cfg.append(pool_cfg)
            return True

        with (
            patch.object(host_channel, "_is_cdp_ready", AsyncMock(return_value=False)),
            patch.object(host_channel, "ensure_chrome_running", side_effect=_fake_ensure) as ensure_mock,
        ):
            ok_off = await ch._ensure_chrome(cfg={"geminiWeb2Enabled": False}, auto_launch=True)
            self.assertFalse(ok_off)
            ensure_mock.assert_not_awaited()

            ok_no_auto = await ch._ensure_chrome(cfg={"geminiWeb2Enabled": True}, auto_launch=False)
            self.assertFalse(ok_no_auto)
            ensure_mock.assert_not_awaited()

            ok_on = await ch._ensure_chrome(
                cfg={"geminiWeb2Enabled": True, "geminiWeb2Port": 9223}, auto_launch=True,
            )
            self.assertTrue(ok_on)
            ensure_mock.assert_awaited_once()
            self.assertEqual(captured_cfg[0].port, 9223)
            self.assertEqual(captured_cfg[0].window_mode, "secondary_desktop")

    async def test_single_tab_reuse_dedup_extras_and_navigate_in_place(self) -> None:
        ch = HostChromeChannel(port=9223, idle_reap_sec=0)
        closed_targets: list[str] = []
        navigated_urls: list[str] = []

        def _on_send(_ws, method, params):
            if method == "Target.closeTarget":
                closed_targets.append(params["targetId"])
            elif method == "Page.navigate":
                navigated_urls.append(params["url"])
            return {"success": True}

        targets_pass1 = [
            {"id": "t_keep", "type": "page", "url": "https://gemini.google.com/u/0/app/chatA",
             "webSocketDebuggerUrl": "ws://127.0.0.1:9223/devtools/page/t_keep"},
            {"id": "t_dup1", "type": "page", "url": "https://gemini.google.com/u/0/app/chatA",
             "webSocketDebuggerUrl": "ws://127.0.0.1:9223/devtools/page/t_dup1"},
            {"id": "t_dup2", "type": "page", "url": "https://gemini.google.com/app/chatOld",
             "webSocketDebuggerUrl": "ws://127.0.0.1:9223/devtools/page/t_dup2"},
        ]
        targets_pass2 = [targets_pass1[0]]

        with (
            patch.object(host_channel, "_is_cdp_ready", AsyncMock(return_value=True)),
            patch.object(host_channel, "get_cdp_version", AsyncMock(
                return_value={"webSocketDebuggerUrl": "ws://127.0.0.1:9223/devtools/browser/1"},
            )),
            patch.object(host_channel, "list_targets", AsyncMock(side_effect=[targets_pass1, targets_pass2])),
            patch.object(host_channel, "create_tab", AsyncMock()) as create_mock,
            patch.object(host_channel, "CdpSession", side_effect=lambda ws: _FakeCdpSession(ws, on_send=_on_send)),
        ):
            async with ch.lease_chat_tab("https://gemini.google.com/u/0/app/chatA") as sess1:
                self.assertEqual(ch._chat_tab_id, "t_keep")
                self.assertTrue(sess1.connected)
            self.assertEqual(closed_targets, ["t_dup1", "t_dup2"])
            self.assertEqual(navigated_urls, [])

            async with ch.lease_chat_tab("https://gemini.google.com/u/0/app/chatB") as sess2:
                self.assertEqual(ch._chat_tab_id, "t_keep")
                self.assertEqual(ch._chat_tab_url, "https://gemini.google.com/u/0/app/chatB")
                self.assertTrue(sess2.connected)
            self.assertEqual(navigated_urls, ["https://gemini.google.com/u/0/app/chatB"])
            create_mock.assert_not_awaited()

    async def test_idle_reap_creates_about_blank_and_closes_chat_tab_via_browser_ws(self) -> None:
        ch = HostChromeChannel(port=9223, idle_reap_sec=0.04)
        events: list[tuple[str, str]] = []

        def _on_send(_ws, method, params):
            if method == "Target.closeTarget":
                events.append(("closeTarget", params["targetId"]))
            return {"success": True}

        async def _fake_create(url, **_kw):
            events.append(("create_tab", url))
            return {"id": "blank_1", "url": url, "webSocketDebuggerUrl": "ws://127.0.0.1:9223/devtools/page/blank_1"}

        targets = [
            {"id": "chat_1", "type": "page", "url": "https://gemini.google.com/u/0/app/c1",
             "webSocketDebuggerUrl": "ws://127.0.0.1:9223/devtools/page/chat_1"},
        ]

        with (
            patch.object(host_channel, "_is_cdp_ready", AsyncMock(return_value=True)),
            patch.object(host_channel, "get_cdp_version", AsyncMock(
                return_value={"webSocketDebuggerUrl": "ws://127.0.0.1:9223/devtools/browser/1"},
            )),
            patch.object(host_channel, "list_targets", AsyncMock(return_value=targets)),
            patch.object(host_channel, "create_tab", side_effect=_fake_create),
            patch.object(host_channel, "CdpSession", side_effect=lambda ws: _FakeCdpSession(ws, on_send=_on_send)),
        ):
            async with ch.lease_chat_tab("https://gemini.google.com/u/0/app/c1"):
                self.assertEqual(ch._chat_tab_id, "chat_1")
            await asyncio.sleep(0.12)

        self.assertEqual(events, [("create_tab", "about:blank"), ("closeTarget", "chat_1")])
        self.assertEqual(ch._chat_tab_id, "")
        self.assertEqual(ch._chat_tab_url, "")

    async def test_channel_lock_serializes_chat_and_usage_and_preserves_chat_tab(self) -> None:
        ch = HostChromeChannel(port=9223, idle_reap_sec=0)
        timeline: list[str] = []
        closed_targets: list[str] = []

        def _on_send(_ws, method, params):
            if method == "Target.closeTarget":
                closed_targets.append(params["targetId"])
            return {"success": True}

        async def _fake_create(url, **_kw):
            tid = "usage_1" if "usage" in url else "chat_1"
            return {"id": tid, "url": url, "webSocketDebuggerUrl": f"ws://127.0.0.1:9223/devtools/page/{tid}"}

        with (
            patch.object(host_channel, "_is_cdp_ready", AsyncMock(return_value=True)),
            patch.object(host_channel, "get_cdp_version", AsyncMock(
                return_value={"webSocketDebuggerUrl": "ws://127.0.0.1:9223/devtools/browser/1"},
            )),
            patch.object(host_channel, "list_targets", AsyncMock(return_value=[])),
            patch.object(host_channel, "create_tab", side_effect=_fake_create),
            patch.object(host_channel, "CdpSession", side_effect=lambda ws: _FakeCdpSession(ws, on_send=_on_send)),
        ):
            async def _chat_job():
                async with ch.lease_chat_tab("https://gemini.google.com/u/0/app/c1"):
                    timeline.append("chat_start")
                    await asyncio.sleep(0.05)
                    timeline.append("chat_end")

            async def _usage_job():
                await asyncio.sleep(0.01)
                async with ch.lease_usage_tab(usage_quota.USAGE_URL):
                    timeline.append("usage_start")
                    timeline.append("usage_end")

            await asyncio.gather(_chat_job(), _usage_job())

        self.assertEqual(timeline, ["chat_start", "chat_end", "usage_start", "usage_end"])
        self.assertEqual(closed_targets, ["usage_1"])
        self.assertEqual(ch._chat_tab_id, "chat_1")

    async def test_usage_quota_routes_9223_via_host_channel_with_auto_launch(self) -> None:
        sample = "用量限额\n当前用量\n已使用 20%\n重置时间：14:00\n每周限额\n已使用 10%\n"
        fake_ch = AsyncMock()

        async def _fake_run(_url, fn, *, cfg=None, auto_launch=False, timeout_s=8.0):
            self.assertTrue(auto_launch)
            return await fn(_FakeCdpSession("ws://127.0.0.1:9223/page/u", eval_result=sample))

        fake_ch.run_with_usage_tab.side_effect = _fake_run
        with patch.object(host_channel, "get_host_channel", return_value=fake_ch):
            res = await usage_quota.fetch_gemini_web_quota(
                port=9223, auto_launch=True, cfg={"geminiWeb2Enabled": True, "geminiWeb2Port": 9223},
            )
        self.assertTrue(res["ok"])
        self.assertEqual(res["web5h"]["remaining"], 80)
        self.assertEqual(res["web7d"]["remaining"], 90)

    def test_gemini_web2_window_mode_is_decoupled_from_9222(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            cfg = get_multi_engine_config(state, include_env=False)
            self.assertEqual(cfg["geminiWebWindowMode"], "minimized")
            self.assertEqual(cfg["geminiWeb2WindowMode"], "secondary_desktop")

            pool1 = build_chrome_pool_config(cfg, engine="gemini_web")
            pool2 = build_chrome_pool_config(cfg, engine="gemini_web_2")
            self.assertEqual(pool1.window_mode, "minimized")
            self.assertEqual(pool2.window_mode, "secondary_desktop")

            save_multi_engine_config(state, {"geminiWebWindowMode": "foreground", "geminiWeb2WindowMode": "minimized"})
            with patch(
                "gemini_bridge.gembridge_ext.multi_engine.gemini_web_runner.move_gemini_web_to_secondary_desktop",
                new=AsyncMock(return_value={"ok": True, "moved": True, "windowState": "other_desktop"}),
            ):
                res = _op_gemini_web_move_secondary_desktop({"engine": "gemini_web_2"}, state)
            self.assertTrue(res["ok"])
            after = get_multi_engine_config(state, include_env=False)
            self.assertEqual(after["geminiWeb2WindowMode"], "secondary_desktop")
            self.assertEqual(after["geminiWebWindowMode"], "foreground")


    async def test_lease_chat_tab_evicts_hung_tab_on_cdp_timeout(self) -> None:
        ch = HostChromeChannel(port=9223, idle_reap_sec=0)
        closed_targets: list[str] = []
        created_urls: list[str] = []
        tabs = [{
            "id": "t_hung", "type": "page",
            "url": "https://gemini.google.com/app/chatA",
            "webSocketDebuggerUrl": "ws://127.0.0.1:9223/page/t_hung",
        }]

        async def _fake_close(_port, ids, *, timeout=3.0):
            closed_targets.extend(ids)
            tabs[:] = [t for t in tabs if t["id"] not in ids]

        async def _fake_create(url, *, port=9223, background=True, timeout=5.0):
            created_urls.append(url)
            tid = "t_blank" if url == "about:blank" else "t_fresh"
            tab = {"id": tid, "type": "page", "url": url, "webSocketDebuggerUrl": f"ws://127.0.0.1:9223/page/{tid}"}
            tabs.append(tab)
            return tab

        with (
            patch.object(ch, "_ensure_chrome", new=AsyncMock(return_value=True)),
            patch.object(host_channel, "list_targets", new=AsyncMock(side_effect=lambda *_a, **_kw: list(tabs))),
            patch.object(host_channel, "_close_targets_via_browser_ws", side_effect=_fake_close),
            patch.object(host_channel, "create_tab", side_effect=_fake_create),
            patch.object(host_channel, "CdpSession", side_effect=lambda ws: _FakeCdpSession(ws)),
        ):
            with self.assertRaises(host_channel.CdpError):
                async with ch.lease_chat_tab("https://gemini.google.com/app/chatA"):
                    raise host_channel.CdpError("CDP Runtime.evaluate timed out after 2.0s")
            self.assertEqual(closed_targets, ["t_hung"])
            self.assertEqual(ch._chat_tab_id, "")
            self.assertIn("about:blank", created_urls)

            async with ch.lease_chat_tab("https://gemini.google.com/app/chatA") as sess:
                self.assertEqual(ch._chat_tab_id, "t_fresh")
                self.assertTrue(sess.connected)


if __name__ == "__main__":
    unittest.main()
