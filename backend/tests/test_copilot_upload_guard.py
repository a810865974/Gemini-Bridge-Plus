"""Unit tests for Copilot Web joint DOM + CDP Network upload guard and send verification."""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gemini_bridge.gembridge_ext.copilot_web import upload_guard as ug
from gemini_bridge.gembridge_ext.gemini_web.cdp_client import CdpSession


class _FakeCdpWithEvents:
    def __init__(self) -> None:
        self._event_handlers: dict[str, list] = {}
        self.sent: list[str] = []

    def on_event(self, method: str, handler) -> None:
        self._event_handlers.setdefault(method, []).append(handler)

    def off_event(self, method: str, handler) -> None:
        hs = self._event_handlers.get(method) or []
        if handler in hs:
            hs.remove(handler)

    def emit(self, method: str, params: dict) -> None:
        for h in list(self._event_handlers.get(method) or []):
            h(params)

    async def send(self, method: str, params=None, timeout: float = 5.0):
        self.sent.append(method)
        return {}


class TestCopilotUploadGuard(unittest.TestCase):
    def test_cdp_session_off_event(self) -> None:
        sess = CdpSession("ws://127.0.0.1:9222/devtools/page/abc")
        cb = lambda _p: None  # noqa: E731
        sess.on_event("Network.requestWillBeSent", cb)
        self.assertIn(cb, sess._event_handlers["Network.requestWillBeSent"])
        sess.off_event("Network.requestWillBeSent", cb)
        self.assertNotIn("Network.requestWillBeSent", sess._event_handlers)

    def test_upload_request_filter_and_monitor_lifecycle(self) -> None:
        self.assertTrue(ug.is_copilot_upload_request("PUT", "https://tenant-my.sharepoint.com/_api/v2.0/drive/items/upload"))
        self.assertTrue(ug.is_copilot_upload_request("POST", "https://graph.microsoft.com/v1.0/me/drive/createUploadSession"))
        self.assertFalse(ug.is_copilot_upload_request("GET", "https://tenant-my.sharepoint.com/_api/v2.0/drive/items/upload"))
        self.assertFalse(ug.is_copilot_upload_request("POST", "https://events.data.microsoft.com/OneCollector/1.0/upload"))

        async def _run() -> None:
            cdp = _FakeCdpWithEvents()
            async with ug.CopilotUploadMonitor(cdp) as mon:
                self.assertIn("Network.enable", cdp.sent)
                cdp.emit("Network.requestWillBeSent", {
                    "requestId": "r1",
                    "request": {"method": "PUT", "url": "https://tenant-my.sharepoint.com/drive/upload"},
                })
                self.assertEqual(mon.in_flight, {"r1"})
                cdp.emit("Network.loadingFinished", {"requestId": "r1"})
                self.assertEqual(mon.in_flight, set())
                self.assertEqual(mon.completed_chunks, 1)
            self.assertIn("Network.disable", cdp.sent)
            self.assertEqual(cdp._event_handlers.get("Network.requestWillBeSent"), [])

        asyncio.run(_run())

    def test_wait_for_upload_ready_keeps_waiting_while_uploading_then_succeeds(self) -> None:
        now = {"t": 100.0}
        step = {"i": 0}
        progress: list[str] = []
        cdp = _FakeCdpWithEvents()
        mon = ug.CopilotUploadMonitor(cdp)
        mon.in_flight.add("req-upload-1")

        async def _fake_eval(_expr: str, timeout: float = 3.0):
            step["i"] += 1
            now["t"] += 5.0  # 6 steps = 30s > 12s idle timeout
            if step["i"] <= 5:
                return {"allPresent": True, "busy": True, "progressSig": f"{step['i'] * 20}%", "sendDisabled": True}
            mon.in_flight.clear()
            mon.completed_chunks += 1
            return {"allPresent": True, "busy": False, "progressSig": "", "sendDisabled": False}

        cdp.eval = _fake_eval
        with patch.object(ug.time, "monotonic", side_effect=lambda: now["t"]), \
             patch.object(ug, "_sleep_or_cancel", new=AsyncMock(return_value=False)):
            res = asyncio.run(ug.wait_for_upload_ready(
                cdp, ["repo-archive"], mon, idle_timeout_s=12.0, max_wait_s=120.0, on_progress=progress.append,
            ))
        self.assertTrue(res["ok"])
        self.assertEqual(res["reason"], "ready")
        self.assertTrue(any("正在上传附件" in msg for msg in progress))

    def test_wait_for_upload_ready_times_out_after_12s_idle(self) -> None:
        now = {"t": 100.0}
        cdp = _FakeCdpWithEvents()
        mon = ug.CopilotUploadMonitor(cdp)

        async def _fake_eval(_expr: str, timeout: float = 3.0):
            now["t"] += 4.0
            return {"allPresent": False, "busy": False, "progressSig": "", "sendDisabled": True}

        cdp.eval = _fake_eval
        with patch.object(ug.time, "monotonic", side_effect=lambda: now["t"]), \
             patch.object(ug, "_sleep_or_cancel", new=AsyncMock(return_value=False)):
            res = asyncio.run(ug.wait_for_upload_ready(cdp, ["repo-archive"], mon, idle_timeout_s=12.0))
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "upload_idle_timeout")

    def test_click_send_and_verify_waits_for_enabled_and_detects_unsent(self) -> None:
        # Case 1: Send button disabled initially, becomes clickable on 2nd poll and clears box.
        calls = {"send": 0}

        async def _eval_wait(expr: str, timeout: float = 3.0):
            if "('send')" in expr:
                calls["send"] += 1
                return {"clicked": calls["send"] >= 2}
            return {"boxLen": 0, "generating": True, "sendFound": True, "sendDisabled": False}

        cdp = AsyncMock()
        cdp.eval = _eval_wait
        with patch.object(ug, "_sleep_or_cancel", new=AsyncMock(return_value=False)):
            ok, err = asyncio.run(ug.click_send_and_verify(cdp, click_send_js="(m)=>({clicked:true})", wait_send_ready_s=5.0))
        self.assertTrue(ok)
        self.assertEqual(err, "")

        # Case 2: Click returns clicked=True but box never clears -> reports error without a 2nd click.
        stuck_clicks = {"n": 0}

        async def _eval_stuck(expr: str, timeout: float = 3.0):
            if "('send')" in expr:
                stuck_clicks["n"] += 1
                return {"clicked": True}
            return {"boxLen": 500, "generating": False, "sendFound": True, "sendDisabled": False}

        cdp2 = AsyncMock()
        cdp2.eval = _eval_stuck
        with patch.object(ug, "_sleep_or_cancel", new=AsyncMock(return_value=False)):
            ok2, err2 = asyncio.run(ug.click_send_and_verify(cdp2, click_send_js="(m)=>({clicked:true})", wait_send_ready_s=1.0))
        self.assertFalse(ok2)
        self.assertIn("未清空", err2)
        self.assertEqual(stuck_clicks["n"], 1)

        # Case 3: CDP error during post-click verification must NOT report sent=True.
        async def _eval_err(expr: str, timeout: float = 3.0):
            if "('send')" in expr:
                return {"clicked": True}
            raise RuntimeError("cdp eval failed")

        cdp3 = AsyncMock()
        cdp3.eval = _eval_err
        with patch.object(ug, "_sleep_or_cancel", new=AsyncMock(return_value=False)):
            ok3, err3 = asyncio.run(ug.click_send_and_verify(cdp3, click_send_js="(m)=>({clicked:true})", wait_send_ready_s=1.0))
        self.assertFalse(ok3)
        self.assertIn("无法确认", err3)

    def test_slow_clear_clicks_once_and_cancel_returns_empty_error(self) -> None:
        # Once disabled button becomes enabled and clicked, slow box clear must NOT re-click Send.
        clicks = {"n": 0}
        ver_polls = {"n": 0}

        async def _eval_slow_clear(expr: str, timeout: float = 3.0):
            if "('send')" in expr:
                clicks["n"] += 1
                return {"clicked": clicks["n"] >= 2}
            ver_polls["n"] += 1
            return {"boxLen": 0 if ver_polls["n"] >= 3 else 400, "generating": False, "sendFound": True, "sendDisabled": False}

        cdp = AsyncMock()
        cdp.eval = _eval_slow_clear
        with patch.object(ug, "_sleep_or_cancel", new=AsyncMock(return_value=False)):
            ok, err = asyncio.run(ug.click_send_and_verify(cdp, click_send_js="(m)=>({clicked:true})", wait_send_ready_s=5.0))
        self.assertTrue(ok)
        self.assertEqual(err, "")
        self.assertEqual(clicks["n"], 2)  # 1st attempt disabled, 2nd attempt clicked once — no 3rd click

        # Cancelling during post-click verification returns (False, "") rather than raising an error message.
        ev = asyncio.Event()

        async def _sleep_cancel(_s, _ev=None):
            ev.set()
            return True

        cdp_c = AsyncMock()
        cdp_c.eval = AsyncMock(side_effect=[{"clicked": True}, {"boxLen": 100, "generating": False}])
        with patch.object(ug, "_sleep_or_cancel", side_effect=_sleep_cancel):
            ok_c, err_c = asyncio.run(ug.click_send_and_verify(cdp_c, click_send_js="(m)=>({clicked:true})", cancel_event=ev))
        self.assertFalse(ok_c)
        self.assertEqual(err_c, "")

    def test_monitor_aenter_cancel_does_not_leak_listeners(self) -> None:
        cdp = _FakeCdpWithEvents()

        async def _cancel_send(method, params=None, timeout=5.0):
            raise asyncio.CancelledError()

        cdp.send = _cancel_send

        async def _run() -> None:
            with self.assertRaises(asyncio.CancelledError):
                async with ug.CopilotUploadMonitor(cdp):
                    pass

        asyncio.run(_run())
        self.assertEqual(cdp._event_handlers, {})

    def test_verify_sent_rejects_stale_generating_and_missing_or_empty_box(self) -> None:
        # 1. Leftover generating=True from prior turn with uncleared box must NOT pass as sent.
        async def _eval_stale_gen(expr: str, timeout: float = 3.0):
            if "('send')" in expr:
                return {"clicked": True}
            return {"boxFound": True, "boxLen": 320, "msgCount": 4, "generating": True}

        cdp1 = AsyncMock()
        cdp1.eval = _eval_stale_gen
        with patch.object(ug, "_sleep_or_cancel", new=AsyncMock(return_value=False)):
            ok1, err1 = asyncio.run(
                ug.click_send_and_verify(
                    cdp1,
                    click_send_js="(m)=>({clicked:true})",
                    pre_state={"boxFound": True, "boxLen": 320, "msgCount": 4, "generating": True},
                )
            )
        self.assertFalse(ok1)
        self.assertIn("未清空", err1)

        # 2. Missing textbox (boxFound=False) or pre_box_len=0 without msgCount growth must NOT pass as sent.
        async def _eval_missing_box(expr: str, timeout: float = 3.0):
            if "('send')" in expr:
                return {"clicked": True}
            return {"boxFound": False, "boxLen": 0, "msgCount": 4, "generating": False}

        cdp2 = AsyncMock()
        cdp2.eval = _eval_missing_box
        with patch.object(ug, "_sleep_or_cancel", new=AsyncMock(return_value=False)):
            ok2, _ = asyncio.run(
                ug.click_send_and_verify(
                    cdp2,
                    click_send_js="(m)=>({clicked:true})",
                    pre_state={"boxFound": True, "boxLen": 0, "msgCount": 4, "generating": False},
                )
            )
        self.assertFalse(ok2)

        # 3. msgCount increment confirms sent even if pre_generating was True.
        async def _eval_msg_grew(expr: str, timeout: float = 3.0):
            if "('send')" in expr:
                return {"clicked": True}
            return {"boxFound": True, "boxLen": 10, "msgCount": 5, "generating": True}

        cdp3 = AsyncMock()
        cdp3.eval = _eval_msg_grew
        with patch.object(ug, "_sleep_or_cancel", new=AsyncMock(return_value=False)):
            ok3, err3 = asyncio.run(
                ug.click_send_and_verify(
                    cdp3,
                    click_send_js="(m)=>({clicked:true})",
                    pre_state={"boxFound": True, "boxLen": 320, "msgCount": 4, "generating": True},
                )
            )
        self.assertTrue(ok3)
        self.assertEqual(err3, "")


if __name__ == "__main__":
    unittest.main()
