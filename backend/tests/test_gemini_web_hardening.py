"""Tests for Gemini Web hardening: connector pill activation, paste/chunked input, dirty tab reset, and 1x refusal retry."""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from gemini_bridge.gembridge_ext.gemini_web import chrome_pool, driver, net_tap
from gemini_bridge.gembridge_ext.gemini_web.cdp_client import CdpError, CdpSession
from gemini_bridge.gembridge_ext.gemini_web.chrome_pool import ChromePoolConfig, ChromeTabPool, TabLease


class _FakeCdp:
    def __init__(self, *, eval_handler=None, send_handler=None):
        self.eval_handler = eval_handler
        self.send_handler = send_handler
        self.calls: list[tuple[str, object]] = []
        self.is_connected = True

    async def eval(self, expr: str, **_kw):
        self.calls.append(("eval", expr))
        if self.eval_handler:
            return self.eval_handler(expr)
        return None

    async def send(self, method: str, params=None, **_kw):
        self.calls.append((method, params or {}))
        if self.send_handler:
            return self.send_handler(method, params or {})
        return {}


class _FakePool(ChromeTabPool):
    def __init__(self, cdp: _FakeCdp, tab_id: str = "tab_1"):
        super().__init__(ChromePoolConfig(min_send_interval_s=0.0, cooldown_s=60.0))
        self._fake_cdp = cdp
        self._fake_tab_id = tab_id

    @asynccontextmanager
    async def lease_tab(self, preferred_tab_id=None, new_chat=False, strict_affinity=False):
        yield TabLease(self._fake_tab_id, "ws://127.0.0.1/devtools/page/1", self._fake_cdp, True, 0.0, 0.0)


class ChromePoolHardeningTests(unittest.TestCase):
    def test_dirty_tab_forces_new_chat_and_clears_on_consume(self) -> None:
        pool = ChromeTabPool(ChromePoolConfig())
        self.assertFalse(pool.is_dirty("t1"))
        self.assertFalse(pool.decide_new_chat("t1", has_explicit_conversation_id=True))

        pool.mark_dirty("t1")
        self.assertTrue(pool.is_dirty("t1"))
        self.assertTrue(pool.decide_new_chat("t1", has_explicit_conversation_id=True))
        self.assertTrue(pool.consume_dirty("t1"))
        self.assertFalse(pool.is_dirty("t1"))
        self.assertFalse(pool.consume_dirty("t1"))

    def test_ensure_chrome_running_omits_unsupported_automation_flag(self) -> None:
        captured: list[list[str]] = []
        cfg = ChromePoolConfig(port=9229, chrome_path="C:/Chrome/chrome.exe")

        async def run() -> None:
            avail_calls = {"n": 0}

            async def fake_avail(_port: int) -> bool:
                avail_calls["n"] += 1
                return avail_calls["n"] > 2

            def fake_popen(args, **_kw):
                captured.append(list(args))
                return object()

            with patch.object(chrome_pool, "_cdp_available", side_effect=fake_avail), \
                 patch.object(chrome_pool, "_windows_find_chrome_pids", return_value=set()), \
                 patch.object(chrome_pool.subprocess, "Popen", side_effect=fake_popen):
                launched = await chrome_pool.ensure_chrome_running(cfg)
            self.assertTrue(launched)

            with patch.object(chrome_pool, "_cdp_available", new=AsyncMock(return_value=True)):
                launched_again = await chrome_pool.ensure_chrome_running(cfg)
            self.assertFalse(launched_again)

            # bring_chrome_to_front skips retry delay but still re-probes once under startup lock before Popen.
            probe_calls = {"n": 0}

            async def fake_probe(_port: int) -> bool:
                probe_calls["n"] += 1
                return probe_calls["n"] >= 3

            with patch.object(chrome_pool, "_cdp_available", side_effect=fake_probe), \
                 patch.object(chrome_pool, "_windows_find_chrome_pids", return_value=set()), \
                 patch.object(chrome_pool.subprocess, "Popen", side_effect=fake_popen):
                res = await chrome_pool.bring_chrome_to_front(cfg)
            self.assertTrue(res["ok"] and res["launched"])
            self.assertEqual(probe_calls["n"], 3)  # 1 caller check + 1 locked re-probe + 1 post-Popen check

        asyncio.run(run())
        self.assertEqual(len(captured), 2)
        self.assertNotIn("--enable-automation", captured[0])
        self.assertNotIn("--disable-blink-features=AutomationControlled", captured[0])

    def test_acquire_tab_cold_launch_not_marked_reused(self) -> None:
        async def run() -> None:
            pool = ChromeTabPool(ChromePoolConfig(port=9234))
            fake_cdp = _FakeCdp()
            with patch.object(chrome_pool, "ensure_chrome_running", new=AsyncMock(return_value=True)), \
                 patch.object(chrome_pool, "list_gemini_tabs", new=AsyncMock(return_value=[
                     {"id": "cold_1", "wsUrl": "ws://127.0.0.1:9234/cold_1", "url": chrome_pool.APP_URL},
                 ])), \
                 patch.object(pool._sessions, "acquire", new=AsyncMock(return_value=fake_cdp)):
                lease = await pool.acquire_tab(new_chat=True)
                self.assertFalse(lease.reused)
                await pool.release_tab(lease)

            with patch.object(chrome_pool, "ensure_chrome_running", new=AsyncMock(return_value=False)), \
                 patch.object(chrome_pool, "list_gemini_tabs", new=AsyncMock(return_value=[
                     {"id": "cold_1", "wsUrl": "ws://127.0.0.1:9234/cold_1", "url": chrome_pool.APP_URL},
                 ])), \
                 patch.object(pool._sessions, "acquire", new=AsyncMock(return_value=fake_cdp)):
                lease2 = await pool.acquire_tab(new_chat=True)
                self.assertTrue(lease2.reused)
                await pool.release_tab(lease2)

        asyncio.run(run())


class InputAndRefusalHelperTests(unittest.TestCase):
    def test_split_connector_prefix_boundaries_and_hyphen_preservation(self) -> None:
        # F04: preserve leading '-' on next line
        name, body = driver._split_connector_prefix("@Gemini Bridge\n- 项目：demo\n- 关注文件：a.py")
        self.assertEqual(name, "Gemini Bridge")
        self.assertEqual(body, "- 项目：demo\n- 关注文件：a.py")

        # F04: boundary prevents matching @Gemini BridgeX
        name2, body2 = driver._split_connector_prefix("@Gemini BridgeX 请检查文件")
        self.assertIsNone(name2)
        self.assertEqual(body2, "@Gemini BridgeX 请检查文件")

        # Same-line punctuation separator still stripped cleanly
        name3, body3 = driver._split_connector_prefix("@Gemini Bridge: 请审查")
        self.assertEqual(name3, "Gemini Bridge")
        self.assertEqual(body3, "请审查")

    def test_is_canned_refusal(self) -> None:
        self.assertTrue(driver._is_canned_refusal("请恕我爱莫能助，我只是一个语言模型，不能理解或回复你的这个问题。"))
        self.assertTrue(driver._is_canned_refusal("抱歉，由于程序代码的局限，我没法办到。"))
        self.assertTrue(driver._is_canned_refusal("I'm just a language model, so I can't help with that."))
        # F06: Short analytical/quoted reply mentioning refusal phrase must NOT trigger retry.
        self.assertFalse(driver._is_canned_refusal("日志中的 “I'm just a language model” 是模型拒答模板，建议增加对应识别规则。"))
        self.assertFalse(driver._is_canned_refusal("短复审：`我只是一个语言模型` 属于误判负例。"))

    def test_body_matches_expected_preserves_newlines_and_indentation(self) -> None:
        # R2-04: Collapsing Python multi-line code into a single line MUST fail verification.
        expected = "if ready:\n    execute()\nfinish()"
        self.assertTrue(driver._body_matches_expected("if ready:\r\n    execute()\r\nfinish()\n", expected))
        self.assertFalse(driver._body_matches_expected("if ready: execute() finish()", expected))
        self.assertFalse(driver._body_matches_expected("if ready:\nexecute()\nfinish()", expected))
        # Rich-editor Quill auto-list conversion strips '- ' / '1. ' prefixes and collapses blank lines.
        md_prompt = "请分析以下文件：\n\n- 超大文件 Top 2：\n  1. a.py (9000 行)\n  2. b.py (7600 行)\n"
        quill_dom = "请分析以下文件：\n超大文件 Top 2：\na.py (9000 行)\nb.py (7600 行)"
        self.assertTrue(driver._body_matches_expected(quill_dom, md_prompt))
        # Missing/truncated list item MUST still fail.
        self.assertFalse(driver._body_matches_expected("请分析以下文件：\n超大文件 Top 2：\na.py (9000 行)", md_prompt))

    def test_insert_prompt_text_integrity_partial_paste_and_chunked_fallback(self) -> None:
        async def run() -> None:
            # 1) Short text -> single Input.insertText
            cdp1 = _FakeCdp()
            res1 = driver.GeminiWebResult(False, "")
            await driver._insert_prompt_text(cdp1, "hello world", res1)
            self.assertEqual(res1.input_method, "insert_text")
            inserts1 = [p["text"] for m, p in cdp1.calls if m == "Input.insertText"]
            self.assertEqual(inserts1, ["hello world"])

            long_text = "line of code\n" * 45

            # 2) Long text + paste_event replaces selected text cleanly -> exact match succeeds
            buf2 = {"text": "old text " * 80}

            def eval2(expr: str):
                if "ClipboardEvent" in expr:
                    buf2["text"] = long_text
                    return {"dispatched": True}
                if "box.value ?? box.innerText" in expr:
                    return buf2["text"]
                return None

            cdp2 = _FakeCdp(eval_handler=eval2)
            res2 = driver.GeminiWebResult(False, "")
            await driver._insert_prompt_text(cdp2, long_text, res2)
            self.assertEqual(res2.input_method, "paste_event")
            self.assertFalse([m for m, _ in cdp2.calls if m == "Input.insertText"])

            # 3) F01: Partial paste (60% or 30%) MUST NOT silently pass; clears editor & falls back to chunked exact match
            buf3 = {"text": ""}

            def eval3(expr: str):
                if "ClipboardEvent" in expr:
                    buf3["text"] = long_text[: int(len(long_text) * 0.6)]
                    return {"dispatched": True}
                if "execCommand('delete'" in expr:
                    buf3["text"] = ""
                    return True
                if "box.value ?? box.innerText" in expr:
                    return buf3["text"]
                return None

            def send3(method: str, params: dict):
                if method == "Input.insertText":
                    buf3["text"] += params["text"]
                return {}

            cdp3 = _FakeCdp(eval_handler=eval3, send_handler=send3)
            res3 = driver.GeminiWebResult(False, "")
            with patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                await driver._insert_prompt_text(cdp3, long_text, res3)
            self.assertEqual(res3.input_method, "chunked_insert_text")
            self.assertEqual(buf3["text"], long_text)

            # 4) R2-02: Fail-closed when body_after is None after chunked insert
            cdp4 = _FakeCdp(eval_handler=lambda expr: {"dispatched": False} if "ClipboardEvent" in expr else None)
            res4 = driver.GeminiWebResult(False, "")
            with patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                with self.assertRaises(CdpError):
                    await driver._insert_prompt_text(cdp4, long_text, res4)

            # 5) R2-02: Paste succeeds in text but hasPill=False -> _read_editor_body returns None -> fails closed
            cdp5 = _FakeCdp(eval_handler=lambda expr: {"hasPill": False, "bodyText": long_text} if "hasPill" in expr else None)
            self.assertIsNone(await driver._read_editor_body(cdp5, "Gemini Bridge"))

        asyncio.run(run())


class ConnectorAndDriverFlowTests(unittest.TestCase):
    def test_activate_connector_success_stale_body_and_fail_fast(self) -> None:
        async def run() -> None:
            # 1) F02: Existing pill WITH stale body MUST clear and re-activate instead of appending
            state = {"hasPill": True, "bodyText": "stale draft from previous turn", "cleared": False}

            def eval_stale(expr: str):
                if "hasPill" in expr:
                    return {"hasPill": state["hasPill"], "bodyText": state["bodyText"]}
                if "nonConnectorRe" in expr:
                    return {"x": 120, "y": 240}
                if "role=\"menu\"" in expr:
                    return False
                if "execCommand('delete'" in expr:
                    state["hasPill"] = False
                    state["bodyText"] = ""
                    state["cleared"] = True
                    return True
                if "filter(visible)" in expr and "map(e =>" in expr:
                    return []
                if "document.activeElement === box" in expr:
                    return True
                if "send-button" in expr:
                    return {"x": 500, "y": 500}
                return None

            def send_stale(method: str, params: dict):
                if method == "Input.dispatchMouseEvent" and params.get("type") == "mouseReleased" and params.get("x") == 120:
                    state["hasPill"] = True
                elif method == "Input.insertText" and params.get("text") != "@":
                    state["bodyText"] += params["text"]
                return {}

            cdp = _FakeCdp(eval_handler=eval_stale, send_handler=send_stale)
            pool = _FakePool(cdp)
            res = driver.GeminiWebResult(False, "")
            with patch.object(driver, "begin_net_tap_turn", new=AsyncMock(return_value={"ok": True})), \
                 patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                connector = await driver._prepare_submission(cdp, "@Gemini Bridge\n- 项目：Demo\n\n请审查", res)
                await driver._dispatch_submission(cdp, "t1", connector, pool, res)
            self.assertTrue(state["cleared"])
            self.assertTrue(res.connector_activated)
            self.assertNotIn("stale draft", state["bodyText"])
            self.assertTrue(state["bodyText"].lstrip().startswith("- 项目：Demo"))

            # 2) Fail-fast when connector option never appears
            def eval_missing(expr: str):
                if "hasPill" in expr:
                    return {"hasPill": False, "bodyText": ""}
                if "nonConnectorRe" in expr:
                    return None
                if "document.activeElement === box" in expr:
                    return True
                return []

            cdp_fail = _FakeCdp(eval_handler=eval_missing)
            res_fail = driver.GeminiWebResult(False, "")
            t_seq = iter([0.0, 0.0, 0.1, 0.3, 2.0, 2.5])
            with patch.object(driver, "monotonic", side_effect=lambda: next(t_seq, 9.0)), \
                 patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                with self.assertRaises(CdpError):
                    await driver._activate_connector(cdp_fail, "Gemini Bridge", res_fail)
            self.assertFalse(res_fail.connector_activated)
            self.assertIn("Gemini Bridge", res_fail.connector_warning)

            # 3) R3-01: Pill disappears while waiting for send button (after insertText succeeded) -> abort before _click
            pill_alive = {"ok": True}
            send_polls = {"n": 0}

            def eval_lost_pill(expr: str):
                if "hasPill" in expr:
                    return {"hasPill": pill_alive["ok"], "bodyText": ""}
                if "document.activeElement === box" in expr:
                    return True
                if "send-button" in expr:
                    send_polls["n"] += 1
                    if send_polls["n"] == 1:
                        # Pill disappears while waiting for send button to enable
                        pill_alive["ok"] = False
                        return None
                    return {"x": 500, "y": 500}
                if "ready:" in expr:
                    return {"url": "https://gemini.google.com/app", "ready": True, "count": 0, "generating": False, "nonempty": True}
                return None

            cdp_lost = _FakeCdp(eval_handler=eval_lost_pill)
            pool_lost = _FakePool(cdp_lost)
            res_lost = driver.GeminiWebResult(False, "")
            with patch.object(driver, "begin_net_tap_turn", new=AsyncMock(return_value={"ok": True})), \
                 patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                with self.assertRaises(CdpError):
                    connector = await driver._prepare_submission(cdp_lost, "@Gemini Bridge 请审查", res_lost)
                    await driver._dispatch_submission(cdp_lost, "t2", connector, pool_lost, res_lost)
            self.assertFalse(res_lost.connector_activated)
            self.assertIn("胶囊丢失", res_lost.connector_warning)
            self.assertFalse(any(m == "Input.dispatchMouseEvent" and p.get("x") == 500 for m, p in cdp_lost.calls))

        asyncio.run(run())

    def test_dirty_tab_cancelled_error_and_refusal_retry_semantics(self) -> None:
        async def run() -> None:
            # Scenario A: 1st reply is canned refusal -> clicks Regenerate once -> 2nd reply succeeds
            turns = [
                {"done": True, "text": "请恕我爱莫能助，我只是一个语言模型，不能理解或回复你的这个问题。", "protocol": "process_session"},
                {"done": True, "text": "复审通过（无 P0/P1/P2）", "protocol": "process_session"},
            ]
            turn_idx = {"i": 0}
            pacing_calls = {"n": 0}

            def eval_handler(expr: str):
                if "ready:" in expr:
                    return {"url": "https://gemini.google.com/app", "ready": True, "count": 1, "generating": False, "nonempty": False}
                if "Regenerate" in expr:
                    # F07: Regenerate button lookup MUST happen after wait_pacing() (2nd call)
                    return {"x": 300 + pacing_calls["n"], "y": 400}
                if "send-button" in expr:
                    return {"x": 500, "y": 500}
                if "document.activeElement === box" in expr:
                    return True
                return None

            async def fake_read(_cdp, _tid, *, summary_only):
                return turns[min(turn_idx["i"], len(turns) - 1)]

            cdp = _FakeCdp(eval_handler=eval_handler)
            pool = _FakePool(cdp)
            pool.mark_dirty("tab_1")
            orig_pacing = pool.wait_pacing

            async def pacing_wrap():
                pacing_calls["n"] += 1
                await orig_pacing()

            pool.wait_pacing = pacing_wrap
            drv = driver.GeminiWebDriver(pool=pool)

            orig_send = cdp.send

            async def send_wrap(method, params=None, **kw):
                if method == "Input.dispatchMouseEvent" and (params or {}).get("type") == "mouseReleased" and (params or {}).get("x") == 302:
                    turn_idx["i"] = 1
                return await orig_send(method, params, **kw)

            cdp.send = send_wrap

            with patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver, "begin_net_tap_turn", new=AsyncMock(return_value={"ok": True})), \
                 patch.object(driver, "is_net_tap_enabled", return_value=False), \
                 patch.object(driver, "read_net_tap_turn", side_effect=fake_read), \
                 patch.object(driver, "clear_net_tap_turn", new=AsyncMock()), \
                 patch.object(driver, "_select_mode_and_level", new=AsyncMock()), \
                 patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                res = await drv.ask("review code", tab_id="tab_1", new_chat=False)

            self.assertTrue(res.ok, res.error)
            self.assertEqual(res.status, "ok")
            self.assertTrue(res.refusal_retried)
            self.assertEqual(res.tab_reset_reason, "dirty_tab")
            self.assertFalse(pool.is_dirty("tab_1"))
            self.assertEqual(res.text, "复审通过（无 P0/P1/P2）")
            self.assertTrue(any(m == "Page.navigate" for m, _ in cdp.calls))

            # Scenario B: Both 1st and 2nd replies are canned refusals -> status="refused" + tab marked dirty
            cdp2 = _FakeCdp(eval_handler=eval_handler)
            pool2 = _FakePool(cdp2)
            drv2 = driver.GeminiWebDriver(pool=pool2)
            always_refuse = AsyncMock(return_value={"done": True, "text": "由于程序代码的局限，我没法办到。", "protocol": "process_session"})
            with patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver, "begin_net_tap_turn", new=AsyncMock(return_value={"ok": True})), \
                 patch.object(driver, "is_net_tap_enabled", return_value=False), \
                 patch.object(driver, "read_net_tap_turn", new=always_refuse), \
                 patch.object(driver, "clear_net_tap_turn", new=AsyncMock()), \
                 patch.object(driver, "_select_mode_and_level", new=AsyncMock()), \
                 patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                res2 = await drv2.ask("review code", tab_id="tab_1", new_chat=False)

            self.assertFalse(res2.ok)
            self.assertEqual(res2.status, "refused")
            self.assertTrue(res2.refusal_retried)
            self.assertTrue(pool2.is_dirty("tab_1"))

            # Scenario C: F03 CancelledError during dispatch MUST still mark tab dirty
            cdp3 = _FakeCdp(eval_handler=eval_handler)
            pool3 = _FakePool(cdp3)
            drv3 = driver.GeminiWebDriver(pool=pool3)
            with patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver, "_select_mode_and_level", new=AsyncMock()), \
                 patch.object(driver, "_prepare_submission", return_value=None), \
                 patch.object(driver, "_dispatch_submission", new=AsyncMock(side_effect=asyncio.CancelledError())), \
                 patch.object(driver, "clear_net_tap_turn", new=AsyncMock()):
                with self.assertRaises(asyncio.CancelledError):
                    await drv3.ask("review code", tab_id="tab_1", new_chat=False)
            self.assertTrue(pool3.is_dirty("tab_1"))

            # Scenario D: R2-03 _stream exception while page is still generating -> marks tab dirty
            calls_d = {"submitted": False}

            def eval_generating(expr: str):
                if "ready:" in expr:
                    return {
                        "url": "https://gemini.google.com/app",
                        "ready": True,
                        "count": 1,
                        "generating": calls_d["submitted"],
                        "nonempty": False,
                    }
                return eval_handler(expr)

            async def begin_d(*_a, **_kw):
                calls_d["submitted"] = True
                return {"ok": True}

            cdp4 = _FakeCdp(eval_handler=eval_generating)
            pool4 = _FakePool(cdp4)
            drv4 = driver.GeminiWebDriver(pool=pool4)
            with patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver, "begin_net_tap_turn", side_effect=begin_d), \
                 patch.object(driver, "is_net_tap_enabled", return_value=False), \
                 patch.object(driver, "read_net_tap_turn", new=AsyncMock(side_effect=CdpError("tap lost"))), \
                 patch.object(driver, "clear_net_tap_turn", new=AsyncMock()), \
                 patch.object(driver, "_select_mode_and_level", new=AsyncMock()), \
                 patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                res4 = await drv4.ask("review code", tab_id="tab_1", new_chat=False)
            self.assertFalse(res4.ok)
            self.assertTrue(pool4.is_dirty("tab_1"))

            # Scenario E: R3-02 _stream exception while page returns {} or ready=False -> marks tab dirty
            for bad_state in ({}, {"ready": False, "generating": False}):
                def make_eval(bs):
                    def _ev(expr: str):
                        if "ready:" in expr:
                            if not calls_e["after_submit"]:
                                return {"url": "https://gemini.google.com/app", "ready": True, "count": 1, "generating": False, "nonempty": False}
                            return bs
                        return eval_handler(expr)
                    return _ev

                calls_e = {"after_submit": False}
                cdp5 = _FakeCdp(eval_handler=make_eval(bad_state))
                pool5 = _FakePool(cdp5)
                drv5 = driver.GeminiWebDriver(pool=pool5)

                async def fail_read(_cdp, _tid, *, summary_only):
                    calls_e["after_submit"] = True
                    raise CdpError("tap lost")

                with patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                     patch.object(driver, "begin_net_tap_turn", new=AsyncMock(return_value={"ok": True})), \
                     patch.object(driver, "is_net_tap_enabled", return_value=False), \
                     patch.object(driver, "read_net_tap_turn", side_effect=fail_read), \
                     patch.object(driver, "clear_net_tap_turn", new=AsyncMock()), \
                     patch.object(driver, "_select_mode_and_level", new=AsyncMock()), \
                     patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                    res5 = await drv5.ask("review code", tab_id="tab_1", new_chat=False)
                self.assertFalse(res5.ok)
                self.assertTrue(pool5.is_dirty("tab_1"))

        asyncio.run(run())

    def test_ready_waits_for_new_document_and_mode_hydration_after_reload(self) -> None:
        async def run() -> None:
            states = iter([
                # Initial pre-navigate state
                {"url": "https://gemini.google.com/app/old", "ready": True, "stale_page": False, "mode_ready": True, "ui_settled": True},
                # Right after Page.navigate: stale_page is still True (old doc not unloaded yet)
                {"url": "https://gemini.google.com/app", "ready": True, "stale_page": True, "mode_ready": True, "ui_settled": True},
                # New doc loaded, box exists, but Angular mode selector not hydrated yet
                {"url": "https://gemini.google.com/app", "ready": True, "stale_page": False, "mode_ready": False, "ui_settled": False},
                # Mode selector ready, but left sidebar / spinner still loading
                {"url": "https://gemini.google.com/app", "ready": True, "stale_page": False, "mode_ready": True, "ui_settled": False},
                # Fully hydrated & settled
                {"url": "https://gemini.google.com/app", "ready": True, "stale_page": False, "mode_ready": True, "ui_settled": True},
            ])
            eval_count = {"state": 0, "marked": 0}

            def eval_handler(expr: str):
                if "window.__gbPreReload = 1" in expr:
                    eval_count["marked"] += 1
                    return 1
                if "stale_page" in expr:
                    eval_count["state"] += 1
                    return next(states)
                return None

            cdp = _FakeCdp(eval_handler=eval_handler)
            lease = chrome_pool.TabLease(
                tab_id="tab_1", ws_url="ws://127.0.0.1:9222/tab_1", cdp=cdp, created_at=0.0, reused=True, idle_seconds=0.0,
            )
            cfg = chrome_pool.ChromePoolConfig()
            res = driver.GeminiWebResult(False, "")
            with patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                await driver._ready(lease, cfg, res, new_chat=True)
            self.assertEqual(eval_count["marked"], 1)
            self.assertEqual(eval_count["state"], 5)
            self.assertTrue(any(m == "Page.navigate" for m, _ in cdp.calls))

        asyncio.run(run())

    def test_tab_id_fallback_forces_reset_and_strict_model_label_fallback(self) -> None:
        async def run() -> None:
            # 1) P0 #3: Requesting tab_missing while pool leases tab_other MUST force reset=True (tab_changed)
            def eval_handler(expr: str):
                if "ready:" in expr:
                    return {"url": "https://gemini.google.com/app", "ready": True, "count": 1, "generating": False, "nonempty": False}
                if "send-button" in expr:
                    return {"x": 500, "y": 500}
                if "document.activeElement === box" in expr:
                    return True
                return None

            cdp = _FakeCdp(eval_handler=eval_handler)
            pool = _FakePool(cdp, tab_id="tab_other")
            drv = driver.GeminiWebDriver(pool=pool)
            with patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver, "begin_net_tap_turn", new=AsyncMock(return_value={"ok": True})), \
                 patch.object(driver, "is_net_tap_enabled", return_value=False), \
                 patch.object(driver, "read_net_tap_turn", new=AsyncMock(return_value={"done": True, "text": "ok", "protocol": "process_session"})), \
                 patch.object(driver, "clear_net_tap_turn", new=AsyncMock()), \
                 patch.object(driver, "_select_mode_and_level", new=AsyncMock()), \
                 patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                res = await drv.ask("follow up", tab_id="tab_missing", new_chat=False)
            self.assertTrue(res.ok, res.error)
            self.assertEqual(res.tab_id, "tab_other")
            self.assertEqual(res.tab_reset_reason, "tab_changed")
            self.assertTrue(any(m == "Page.navigate" for m, _ in cdp.calls))

            # 2) P1 #7: strict_model=True succeeds when matched model has empty testId (label fallback)
            models = [
                {"testId": "", "title": "更深入的分析", "subtitle": "4 Neon", "label": "更深入的分析 4 Neon",
                 "selected": True, "locked": False, "isWebAuto": False},
            ]

            def eval_menu(expr: str):
                if expr == driver._OPEN_MENU:
                    return {"text": "4 Neon", "aria": ""}
                if expr == driver._READ_MODELS:
                    return {"models": models, "hasThinkingSubmenu": False}
                return None

            cdp_menu = _FakeCdp(eval_handler=eval_menu)
            res_menu = driver.GeminiWebResult(False, "")
            with patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                await driver._select_mode_and_level(
                    cdp_menu, target_model="4 Neon", target_effort="medium",
                    result=res_menu, strict_model=True,
                )
            self.assertEqual(res_menu.model_applied, "4 Neon")
            self.assertEqual(res_menu.model_warning, "")

        asyncio.run(run())

    def test_refusal_retry_passes_allow_rid_ignore_rcid_and_preserves_baseline(self) -> None:
        async def run() -> None:
            begin_calls: list[dict] = []
            turn_idx = {"i": 0}
            turns = [
                {"done": True, "text": "请恕我爱莫能助，我只是一个语言模型。", "rid": "r_same", "rcid": "rc_old", "protocol": "process_session"},
                {"done": True, "text": "正常回复内容", "rid": "r_same", "rcid": "rc_new", "protocol": "process_session"},
            ]

            async def fake_begin(_cdp, tid, *, allow_rid=None, ignore_rcid=None):
                begin_calls.append({"tid": tid, "allow_rid": allow_rid, "ignore_rcid": ignore_rcid})
                return {"ok": True}

            async def fake_read(_cdp, _tid, *, summary_only=False):
                snap = dict(turns[min(turn_idx["i"], len(turns) - 1)])
                if summary_only:
                    return {
                        **snap,
                        "summaryOnly": True,
                        "textLength": len(snap["text"]),
                        "thoughtsLength": 0,
                        "text": "",
                        "thoughts": "",
                    }
                return snap

            def eval_handler(expr: str):
                if "ready:" in expr:
                    # count stays 1 on in-place Redo (baseline was 0 -> fresh remains True)
                    return {"url": "https://gemini.google.com/app", "ready": True, "count": 1, "generating": False, "nonempty": False}
                if "Regenerate" in expr:
                    return {"x": 310, "y": 410}
                if "send-button" in expr:
                    return {"x": 500, "y": 500}
                if "document.activeElement === box" in expr:
                    return True
                return None

            cdp = _FakeCdp(eval_handler=eval_handler)
            orig_send = cdp.send

            async def send_wrap(method, params=None, **kw):
                if method == "Input.dispatchMouseEvent" and (params or {}).get("type") == "mouseReleased" and (params or {}).get("x") == 310:
                    turn_idx["i"] = 1
                return await orig_send(method, params, **kw)

            cdp.send = send_wrap
            pool = _FakePool(cdp)
            drv = driver.GeminiWebDriver(pool=pool)
            with patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver, "begin_net_tap_turn", side_effect=fake_begin), \
                 patch.object(driver, "is_net_tap_enabled", return_value=False), \
                 patch.object(driver, "read_net_tap_turn", side_effect=fake_read), \
                 patch.object(driver, "clear_net_tap_turn", new=AsyncMock()), \
                 patch.object(driver, "_select_mode_and_level", new=AsyncMock()), \
                 patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                res = await drv.ask("review code", tab_id="tab_1", new_chat=False)

            self.assertTrue(res.ok, res.error)
            self.assertTrue(res.refusal_retried)
            self.assertEqual(res.text, "正常回复内容")
            self.assertEqual(res.rid, "r_same")
            self.assertEqual(res.rcid, "rc_new")
            self.assertEqual(len(begin_calls), 2)
            self.assertEqual(begin_calls[1]["allow_rid"], "r_same")
            self.assertEqual(begin_calls[1]["ignore_rcid"], "rc_old")

        asyncio.run(run())

    def test_release_tab_lock_safety_and_cdp_send_wraps_oserror(self) -> None:
        async def run() -> None:
            # 1) release_tab must hold _lock and close dead session before removing from _busy
            pool = ChromeTabPool(ChromePoolConfig(max_tabs=1))
            dead_cdp = _FakeCdp()
            dead_cdp.is_connected = False
            lease = TabLease("tab_race", "ws://127.0.0.1:9222/tab_race", dead_cdp, True, 0.0, 0.0)
            pool._busy["tab_race"] = lease
            busy_during_close: list[bool] = []

            async def fake_close_tab(tid: str) -> None:
                busy_during_close.append(tid in pool._busy)

            with patch.object(pool._sessions, "close_tab", side_effect=fake_close_tab):
                await pool.release_tab(lease)
            self.assertEqual(busy_during_close, [True])
            self.assertNotIn("tab_race", pool._busy)

            # 2) CdpSession.send wraps OSError from ws.send into CdpError
            sess = CdpSession("ws://127.0.0.1:9222/devtools/page/1")

            class _BrokenWs:
                async def send(self, _payload: str) -> None:
                    raise OSError("socket broken")

            sess._ws = _BrokenWs()
            sess._closed = False
            with self.assertRaises(CdpError) as ctx:
                await sess.send("Runtime.evaluate", {"expression": "1"})
            self.assertIn("socket broken", str(ctx.exception))

        asyncio.run(run())

    @unittest.skipUnless(shutil.which("node"), "Node required for net_tap_runtime.js tests")
    def test_net_tap_runtime_overflow_nul_filter_and_redo_rid(self) -> None:
        runtime_path = Path(net_tap.__file__).with_name("net_tap_runtime.js")
        js = f"""
const fs = require('fs');
const src = fs.readFileSync({json.dumps(str(runtime_path))}, 'utf8');
const factory = eval('(' + src + ')');
const rt = factory(5);

// 1) P0 #1: createProcessSessionParser.drain() must trigger onOverflow on >8MB incomplete length-prefixed frame
let overflowed = false;
const p1 = rt.createProcessSessionParser(() => {{}}, () => {{ overflowed = true; }});
p1.push('100\\n[' + 'a'.repeat(8 * 1024 * 1024 + 16));
if (!overflowed) throw new Error('expected overflow on incomplete length-prefixed frame');

// 2) P0 #2: pbExtractTextField filters NUL / C0 control chars in nested protobuf and cleanGeminiText strips NUL
function encodeVarint(n) {{
  const out = [];
  do {{
    let b = n & 0x7f;
    n >>>= 7;
    if (n) b |= 0x80;
    out.push(b);
  }} while (n);
  return out;
}}
function fieldLD(f, bytes) {{
  return [...encodeVarint((f << 3) | 2), ...encodeVarint(bytes.length), ...bytes];
}}
function fieldVarint(f, v) {{
  return [...encodeVarint((f << 3) | 0), ...encodeVarint(v)];
}}
const utf8 = s => [...Buffer.from(s, 'utf8')];
// Nested f=2 with f=1 text + f=2 varint 0 (contains 0x00 NUL byte) + pure binary NUL blob
const textNestedWithNul = [...fieldLD(1, utf8('hello clean')), ...fieldVarint(2, 0)];
const pureBinaryWithNul = [0x00, 0x01, 0x02, 0x00];
const idSub = [...fieldLD(1, utf8('cid_1')), ...fieldLD(2, utf8('rid_1'))];
const cand5 = [
  ...fieldLD(1, utf8('rcid_1')),
  ...fieldLD(2, textNestedWithNul),
  ...fieldLD(2, pureBinaryWithNul),
];
const inner = [...fieldLD(2, idSub), ...fieldLD(5, cand5)];
const wrap4 = fieldLD(4, inner);
const candWrap = [...fieldVarint(1, 1), ...fieldLD(4, wrap4)];
const f7 = fieldLD(1, candWrap);
const f2 = fieldLD(7, f7);
const b64 = Buffer.from(fieldLD(2, f2)).toString('base64');

const events = [];
const p2 = rt.createProcessSessionParser(ev => events.push(ev));
const frame = JSON.stringify([[1, [b64]]]);
p2.push(frame.length + '\\n' + frame);
p2.flush();
if (!events.length || !events[0].parsed) throw new Error('expected parsed proto event');
if (events[0].parsed.text !== 'hello clean') throw new Error('unexpected proto text: ' + JSON.stringify(events[0].parsed.text));
if (events[0].parsed.text.includes('\\u0000')) throw new Error('NUL leaked into proto text');
if (rt.cleanGeminiText('a\\u0000b') !== 'ab') throw new Error('cleanGeminiText did not strip NUL');

// 3) P1 #6 & P2 #1: allowRid / ignoreRcid real frame injection + cross-turn late-frame isolation
const enc = new TextEncoder();
function makeStreamResp(rid, rcid, text) {{
  const inner = JSON.stringify([null, ['cid_1', rid], null, null, [[rcid, [text]]]]);
  const outer = JSON.stringify([['wrb.fr', null, inner]]);
  const wire = ")]}}'\\n\\n" + outer.length + '\\n' + outer + '\\n';
  let sent = false;
  return Promise.resolve({{
    ok: true,
    status: 200,
    clone() {{
      return {{
        body: {{
          getReader() {{
            return {{
              read() {{
                if (sent) return Promise.resolve({{ done: true, value: undefined }});
                sent = true;
                return Promise.resolve({{ done: false, value: enc.encode(wire) }});
              }},
              cancel() {{ return Promise.resolve(); }},
            }};
          }},
        }},
      }};
    }},
  }});
}}
(async () => {{
  let nextResp = null;
  const g = {{
    fetch: () => nextResp,
    XMLHttpRequest: null,
  }};
  rt.attachToGlobals(g);
  // Turn 1: produces rid_old / rcid_old (simulate clearTurn NOT called before Redo)
  rt.beginTurn('t1');
  nextResp = makeStreamResp('rid_old', 'rcid_old', 'old refusal');
  await g.fetch('https://gemini.google.com/_/BardChatUi/data/assistant.lamda.BardFrontendService/StreamGenerate');
  await new Promise(r => setTimeout(r, 20));
  if (rt.getTurn('t1').rid !== 'rid_old') throw new Error('expected t1 rid_old');
  // Turn 2 (Redo): allowRid=rid_old, ignoreRcid=rcid_old, server returns rid_new
  rt.beginTurn('t2', {{ allowRid: 'rid_old', ignoreRcid: 'rcid_old' }});
  const snap = rt.getTurn('t2', {{ summaryOnly: true }});
  if (!snap.summaryOnly || snap.thoughtsLength !== 0 || snap.textLength !== 0) {{
    throw new Error('unexpected summaryOnly snapshot: ' + JSON.stringify(snap));
  }}
  nextResp = makeStreamResp('rid_new', 'rcid_new', 'redo answer');
  await g.fetch('https://gemini.google.com/_/BardChatUi/data/assistant.lamda.BardFrontendService/StreamGenerate');
  await new Promise(r => setTimeout(r, 20));
  if (rt.getTurn('t2').text !== 'redo answer') throw new Error('expected redo answer');
  // Turn 3 (normal): late frame carrying rid_old MUST be rejected
  rt.beginTurn('t3');
  nextResp = makeStreamResp('rid_old', 'rcid_late', 'stale ghost');
  await g.fetch('https://gemini.google.com/_/BardChatUi/data/assistant.lamda.BardFrontendService/StreamGenerate');
  await new Promise(r => setTimeout(r, 20));
  if (rt.getTurn('t3').text !== '') throw new Error('stale rid_old leaked into t3: ' + rt.getTurn('t3').text);
  console.log('OK');
}})().catch(e => {{ console.error(e); process.exit(1); }});
"""
        proc = subprocess.run(["node", "-"], input=js, encoding="utf-8", capture_output=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "OK")

    def test_release_tab_shielded_on_cancel_and_probe_preserves_idle(self) -> None:
        async def run() -> None:
            pool = chrome_pool.ChromeTabPool()
            fake_cdp = SimpleNamespace(is_connected=True)
            lease = chrome_pool.TabLease("t_cancel", "ws://x", fake_cdp, True, 0.0, 0.0)
            pool._busy["t_cancel"] = lease
            # Hold _lock while starting release_tab, then cancel release_tab caller.
            await pool._lock.acquire()
            rel_task = asyncio.create_task(pool.release_tab(lease))
            await asyncio.sleep(0.02)
            rel_task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await rel_task
            pool._lock.release()
            await asyncio.sleep(0.05)
            self.assertNotIn("t_cancel", pool._busy)
            self.assertTrue(pool._changed.is_set())

            # Probe lease must preserve prior _released timestamp even on disconnect.
            pool._released["t_probe"] = 123.0
            probe_cdp = SimpleNamespace(is_connected=True)
            with patch.object(pool._sessions, "acquire", new=AsyncMock(return_value=probe_cdp)), \
                 patch.object(pool._sessions, "close_tab", new=AsyncMock()) as close_tab:
                async with pool.try_lease_existing_tab([{"id": "t_probe", "wsUrl": "ws://p"}]) as probe_lease:
                    self.assertIsNotNone(probe_lease)
                    self.assertIn("t_probe", pool._busy)
                    probe_cdp.is_connected = False
            self.assertNotIn("t_probe", pool._busy)
            self.assertEqual(pool._released.get("t_probe"), 123.0)
            close_tab.assert_awaited_once_with("t_probe")

        asyncio.run(run())

    def test_summary_only_hydration_failure_never_returns_ok_empty(self) -> None:
        async def run() -> None:
            async def fake_read(_cdp, _tid, *, summary_only=False):
                if summary_only:
                    return {
                        "found": True,
                        "summaryOnly": True,
                        "done": True,
                        "textLength": 42,
                        "thoughtsLength": 0,
                        "text": "",
                        "thoughts": "",
                    }
                return {"found": False, "error": "CDP read timeout"}

            def eval_handler(expr: str):
                if "ready:" in expr:
                    return {"url": "https://gemini.google.com/app", "ready": True, "count": 1, "generating": False, "nonempty": False}
                if "send-button" in expr:
                    return {"x": 500, "y": 500}
                if "document.activeElement === box" in expr:
                    return True
                return None

            cdp = _FakeCdp(eval_handler=eval_handler)
            pool = _FakePool(cdp)
            drv = driver.GeminiWebDriver(pool=pool)
            with patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver, "begin_net_tap_turn", new=AsyncMock(return_value={"ok": True})), \
                 patch.object(driver, "is_net_tap_enabled", return_value=False), \
                 patch.object(driver, "read_net_tap_turn", side_effect=fake_read), \
                 patch.object(driver, "clear_net_tap_turn", new=AsyncMock()), \
                 patch.object(driver, "_select_mode_and_level", new=AsyncMock()), \
                 patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                res = await drv.ask("hello", tab_id="tab_1", new_chat=False)
            self.assertFalse(res.ok)
            self.assertEqual(res.status, "error")
            self.assertIn("CDP read timeout", res.error)

        asyncio.run(run())

    def test_fallback_enter_skips_when_recheck_unknown(self) -> None:
        async def run() -> None:
            reads = [
                {"found": True, "summaryOnly": True, "sawRequest": False, "done": False},
                {"found": False, "summaryOnly": True},
                {"found": True, "summaryOnly": True, "incomplete": True},
                {"found": True, "summaryOnly": True, "done": True, "textLength": 2, "thoughtsLength": 0},
                {"found": True, "done": True, "text": "ok", "thoughts": ""},
            ]
            idx = 0

            async def fake_read(_cdp, _tid, *, summary_only=False):
                nonlocal idx
                if not summary_only:
                    return {"found": True, "done": True, "text": "ok", "thoughts": ""}
                val = reads[min(idx, len(reads) - 1)]
                idx += 1
                return val

            def eval_handler(expr: str):
                if "ready:" in expr:
                    return {"url": "https://gemini.google.com/app", "ready": True, "count": 1, "generating": False, "nonempty": True}
                if "send-button" in expr:
                    return {"x": 500, "y": 500}
                if "document.activeElement === box" in expr:
                    return True
                return None

            cdp = _FakeCdp(eval_handler=eval_handler)
            pool = _FakePool(cdp)
            drv = driver.GeminiWebDriver(pool=pool)
            t = 100.0

            def fake_mono():
                nonlocal t
                t += 2.0
                return t

            with patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver, "begin_net_tap_turn", new=AsyncMock(return_value={"ok": True})), \
                 patch.object(driver, "is_net_tap_enabled", return_value=False), \
                 patch.object(driver, "read_net_tap_turn", side_effect=fake_read), \
                 patch.object(driver, "clear_net_tap_turn", new=AsyncMock()), \
                 patch.object(driver, "_select_mode_and_level", new=AsyncMock()), \
                 patch.object(driver, "_enter", new=AsyncMock()) as enter_mock, \
                 patch.object(driver, "monotonic", side_effect=fake_mono), \
                 patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                res = await drv.ask("hello", tab_id="tab_1", new_chat=False)
            self.assertTrue(res.ok, res.error)
            enter_mock.assert_not_awaited()

        asyncio.run(run())

    def test_cross_loop_driver_waits_for_active_lease_and_probe_uses_shared_pool(self) -> None:
        import threading
        from gemini_bridge.gembridge_ext.multi_engine import gemini_web_runner as runner

        loop_a = asyncio.new_event_loop()
        ready_a = threading.Event()
        release_a = threading.Event()
        closed_a = threading.Event()
        order: list[str] = []

        async def hold_on_a():
            drv_a = await runner.get_gemini_web_driver(ChromePoolConfig(port=9555))
            fake_cdp = SimpleNamespace(is_connected=True)
            lease = TabLease("tab_a", "ws://a", fake_cdp, True, 0.0, 0.0)
            drv_a.pool._busy["tab_a"] = lease
            orig_close = drv_a.pool._close_all_locked

            async def wrapped_close():
                await orig_close()
                order.append("closed_a")
                closed_a.set()

            drv_a.pool._close_all_locked = wrapped_close
            ready_a.set()
            await asyncio.to_thread(release_a.wait, 5.0)
            order.append("releasing_a")
            await drv_a.pool.release_tab(lease)

        def run_a():
            asyncio.set_event_loop(loop_a)
            loop_a.create_task(hold_on_a())
            loop_a.run_forever()

        t_a = threading.Thread(target=run_a, daemon=True)
        t_a.start()
        self.assertTrue(ready_a.wait(5.0))

        async def run_b():
            async def release_soon():
                await asyncio.sleep(0.05)
                release_a.set()

            rel = asyncio.create_task(release_soon())
            drv_b = await runner.get_gemini_web_driver(ChromePoolConfig(port=9555))
            order.append("acquired_b")
            await rel
            self.assertTrue(closed_a.is_set())
            self.assertEqual(order, ["releasing_a", "closed_a", "acquired_b"])
            await runner.close_gemini_web_driver()

            # When the primary slot is empty, _probe_existing_tab must not populate it with default config;
            # it runs the fallback probe path guarded by _FALLBACK_PROBES[port].
            seen_fallback: list[tuple[bool, int]] = []

            class _FakeCdp:
                def __init__(self, _ws: str):
                    pass

                async def connect(self, timeout: float = 1.0):
                    return None

                async def close(self):
                    return None

            async def fake_probe_menu(_cdp):
                seen_fallback.append((runner._DRIVERS["gemini_web"] is None, runner._FALLBACK_PROBES.get(9555, 0)))
                return {"ok": True}

            with patch.object(runner, "CdpSession", _FakeCdp), \
                 patch.object(runner, "probe_mode_menu", side_effect=fake_probe_menu):
                info = await runner._probe_existing_tab(9555, [{"id": "tab_p", "wsUrl": "ws://p"}])
            self.assertTrue(info["ok"])
            self.assertEqual(seen_fallback, [(True, 1)])
            self.assertIsNone(runner._DRIVERS["gemini_web"])
            self.assertEqual(runner._FALLBACK_PROBES.get(9555, 0), 0)

        try:
            asyncio.run(run_b())
        finally:
            loop_a.call_soon_threadsafe(loop_a.stop)
            t_a.join(timeout=3.0)
            loop_a.close()

    def test_pool_draining_blocks_new_leases_and_recovers_on_cancel(self) -> None:
        async def run() -> None:
            pool = chrome_pool.ChromeTabPool()
            fake_cdp = SimpleNamespace(is_connected=True)
            lease = chrome_pool.TabLease("t_busy", "ws://b", fake_cdp, True, 0.0, 0.0)
            pool._busy["t_busy"] = lease

            drain_task = asyncio.create_task(pool.drain_and_close())
            await asyncio.sleep(0.02)
            self.assertTrue(pool._draining)
            self.assertFalse(pool._closed)

            with self.assertRaisesRegex(RuntimeError, "draining or closed"):
                await pool.acquire_tab()
            async with pool.try_lease_existing_tab([{"id": "t_other", "wsUrl": "ws://o"}]) as probe_lease:
                self.assertIsNone(probe_lease)

            # Cancelling drain_and_close before close must restore pool usability.
            drain_task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await drain_task
            self.assertFalse(pool._draining)
            self.assertFalse(pool._closed)
            with patch.object(pool._sessions, "acquire", new=AsyncMock(return_value=fake_cdp)):
                async with pool.try_lease_existing_tab([{"id": "t_other", "wsUrl": "ws://o"}]) as probe_lease:
                    self.assertIsNotNone(probe_lease)

            # Cancelling one of two concurrent drain_and_close tasks must keep _draining=True.
            drain_1 = asyncio.create_task(pool.drain_and_close())
            drain_2 = asyncio.create_task(pool.drain_and_close())
            await asyncio.sleep(0.02)
            drain_1.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await drain_1
            self.assertTrue(pool._draining)
            self.assertFalse(pool._closed)
            with self.assertRaisesRegex(RuntimeError, "draining or closed"):
                await pool.acquire_tab()

            # Release busy lease and let drain_2 finish -> permanently closed.
            await pool.release_tab(lease)
            await drain_2
            self.assertTrue(pool._closed)
            with self.assertRaisesRegex(RuntimeError, "draining or closed"):
                await pool.acquire_tab()

        asyncio.run(run())

    def test_same_loop_get_driver_waits_while_old_pool_draining(self) -> None:
        from gemini_bridge.gembridge_ext.multi_engine import gemini_web_runner as runner

        async def run() -> None:
            await runner.close_gemini_web_driver()
            drv1 = await runner.get_gemini_web_driver(ChromePoolConfig(port=9557))
            fake_cdp = SimpleNamespace(is_connected=True)
            lease = TabLease("t_same", "ws://s", fake_cdp, True, 0.0, 0.0)
            drv1.pool._busy["t_same"] = lease

            close_task = asyncio.create_task(runner.close_gemini_web_driver())
            await asyncio.sleep(0.02)
            self.assertTrue(drv1.pool._draining)

            get_task = asyncio.create_task(runner.get_gemini_web_driver(ChromePoolConfig(port=9557)))
            await asyncio.sleep(0.03)
            # Must NOT create a replacement driver while drv1 is still draining with an active lease.
            self.assertFalse(get_task.done())

            await drv1.pool.release_tab(lease)
            await close_task
            drv2 = await get_task
            self.assertTrue(drv1.pool._closed)
            self.assertIsNot(drv2, drv1)
            await runner.close_gemini_web_driver()

        asyncio.run(run())

    def test_concurrent_first_get_driver_and_fallback_probe_timeout(self) -> None:
        import threading
        from gemini_bridge.gembridge_ext.multi_engine import gemini_web_runner as runner

        async def run() -> None:
            await runner.close_gemini_web_driver()
            # 1) Fallback probe timeout must reject get_gemini_web_driver (never bypass mutex).
            with runner._FALLBACK_PROBE_COND:
                runner._FALLBACK_PROBES[9556] = 1
            try:
                with patch.object(runner, "_wait_fallback_probes_sync", return_value=False):
                    with self.assertRaises(TimeoutError):
                        await runner.get_gemini_web_driver(ChromePoolConfig(port=9556))
            finally:
                with runner._FALLBACK_PROBE_COND:
                    runner._FALLBACK_PROBES.pop(9556, None)
                    runner._FALLBACK_PROBE_COND.notify_all()

            # 2) Two threads racing on first get_gemini_web_driver must end with a single owner.
            barrier = threading.Barrier(2)
            results: list[object] = []

            def worker():
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                try:
                    barrier.wait(timeout=3.0)
                    drv = loop.run_until_complete(runner.get_gemini_web_driver(ChromePoolConfig(port=9556)))
                    results.append(drv)
                finally:
                    loop.close()

            t1 = threading.Thread(target=worker)
            t2 = threading.Thread(target=worker)
            t1.start()
            t2.start()
            t1.join(timeout=5.0)
            t2.join(timeout=5.0)
            self.assertEqual(len(results), 2)
            # The surviving global driver must be one of the two, and the displaced one (if any) closed or not active.
            self.assertIn(runner._DRIVERS["gemini_web"], results)
            await runner.close_gemini_web_driver()

        asyncio.run(run())

    def test_connector_long_text_skips_paste_and_human_click(self) -> None:
        async def run() -> None:
            sent: list[tuple[str, dict]] = []
            evals: list[str] = []
            long_body = "line\n" * 60 + "x" * 900

            class _FakeCdp:
                async def send(self, method: str, params: dict, **_kw):
                    sent.append((method, dict(params)))
                    return {}

                async def eval(self, script: str, **_kw):
                    evals.append(script)
                    if "hasPill" in script:
                        return {"hasPill": True, "bodyText": long_body}
                    return True

            cdp = _FakeCdp()
            res = driver.GeminiWebResult(ok=True, text="")
            with patch.object(driver, "_human_sleep", new=AsyncMock()):
                await driver._insert_prompt_text(cdp, long_body, res, connector_name="Gemini Bridge")
            self.assertEqual(res.input_method, "chunked_insert_text")
            self.assertFalse(any("ClipboardEvent" in s for s in evals))
            self.assertTrue(any(m == "Input.insertText" for m, _ in sent))

            # Human-like _click must never pass width/height to CDP and must emit move -> press -> release.
            sent.clear()
            with patch.object(driver, "_human_sleep", new=AsyncMock()):
                await driver._click(cdp, {"x": 400, "y": 300, "width": 40, "height": 40}, profile="menu")
                await driver._click(cdp, {"x": 600, "y": 500, "width": 48, "height": 48}, profile="button")
            mouse_events = [p for m, p in sent if m == "Input.dispatchMouseEvent"]
            self.assertGreaterEqual(len(mouse_events), 8)
            for ev in mouse_events:
                self.assertNotIn("width", ev)
                self.assertNotIn("height", ev)
            self.assertIn(cdp, driver._LAST_MOUSE_POS)
            driver._clear_mouse_pos(cdp)
            self.assertNotIn(cdp, driver._LAST_MOUSE_POS)

            # Cancellation between mousePressed and mouseReleased must still emit mouseReleased.
            sent.clear()
            cancel_on_press = [0]

            async def flaky_sleep(_lo: float, _hi: float):
                if any(p.get("type") == "mousePressed" for _, p in sent):
                    cancel_on_press[0] += 1
                    raise asyncio.CancelledError()

            with patch.object(driver, "_human_sleep", side_effect=flaky_sleep):
                with self.assertRaises(asyncio.CancelledError):
                    await driver._click(cdp, {"x": 100, "y": 200}, profile="button")
            self.assertEqual(cancel_on_press[0], 1)
            types = [p["type"] for m, p in sent if m == "Input.dispatchMouseEvent"]
            self.assertEqual(types[-2:], ["mousePressed", "mouseReleased"])

        asyncio.run(run())

    def test_drain_and_close_waits_for_close_all_and_no_waiter_leak(self) -> None:
        async def run() -> None:
            pool = ChromeTabPool(ChromePoolConfig(max_tabs=1))
            close_started = asyncio.Event()
            allow_finish = asyncio.Event()
            order: list[str] = []

            async def slow_close():
                close_started.set()
                await allow_finish.wait()
                order.append("sessions_closed")

            pool._sessions.close_all = slow_close

            async def waiter(name: str):
                await pool.drain_and_close()
                order.append(f"{name}_done")

            t1 = asyncio.create_task(waiter("w1"))
            await close_started.wait()
            t2 = asyncio.create_task(waiter("w2"))
            await asyncio.sleep(0.02)
            # Neither waiter may return before _close_all_locked completes.
            self.assertFalse(t1.done())
            self.assertFalse(t2.done())

            allow_finish.set()
            await asyncio.gather(t1, t2)
            self.assertEqual(order[0], "sessions_closed")
            self.assertEqual(pool._drain_waiters, 0)
            self.assertTrue(pool._closed)

        asyncio.run(run())

    def test_redo_selector_supports_chinese_and_scoped_refresh_icon(self) -> None:
        from gemini_bridge.gembridge_ext.gemini_web import dom_scripts
        src = (
            Path(driver.__file__).read_text(encoding="utf-8")
            + "\n"
            + Path(dom_scripts.__file__).read_text(encoding="utf-8")
        )
        self.assertIn('button[aria-label*="重做"]', src)
        self.assertIn('button[aria-label*="重試"]', src)
        self.assertIn('if (!btn && last)', src)
        self.assertIn('last.querySelectorAll(\'button:has(mat-icon[fonticon="refresh"])\')', src)
        self.assertIn('gem-menu-item[role="menuitem"][data-test-id="regenerate-option"]', src)
        self.assertTrue(driver._is_canned_refusal("我是一个文本 AI，这超出了我的能力范围。"))
        self.assertTrue(driver._is_canned_refusal("我只会生成文本，你提出的问题超出了我的程序逻辑范畴。"))
        self.assertTrue(driver._is_canned_refusal("I'm a text-based AI, and that is outside of my capabilities."))

    def test_no_default_hard_timeout_and_stop_generating_before_reset(self) -> None:
        from gemini_bridge.gembridge_ext.multi_engine.common import DEFAULT_CONFIG
        import inspect

        self.assertNotIn("geminiWebTimeoutSec", DEFAULT_CONFIG)
        self.assertNotIn("defaultTimeoutSec", DEFAULT_CONFIG)
        sig = inspect.signature(driver.GeminiWebDriver.ask)
        self.assertEqual(sig.parameters["timeout_s"].default, 0.0)

        async def run() -> None:
            events: list[str] = []
            generating_flag = {"active": True}

            def eval_handler(expr: str):
                if "ready:" in expr:
                    return {
                        "url": "https://gemini.google.com/app",
                        "ready": True,
                        "count": 1,
                        "generating": generating_flag["active"],
                        "nonempty": False,
                    }
                if "button.stop-button" in expr:
                    return {"x": 42, "y": 42}
                return None

            cdp = _FakeCdp(eval_handler=eval_handler)
            orig_send = cdp.send

            async def wrapped_send(method: str, params=None, **kw):
                if method == "Page.navigate":
                    events.append("navigate")
                return await orig_send(method, params, **kw)

            cdp.send = wrapped_send  # type: ignore[method-assign]
            lease = TabLease(
                tab_id="tab_1",
                ws_url="ws://fake",
                cdp=cdp,
                created_at=0.0,
                reused=True,
                idle_seconds=0.0,
            )
            res = driver.GeminiWebResult(False, "")

            async def fake_click(_cdp, _pt, **kw):
                events.append(f"stop_click:{kw.get('profile')}")
                generating_flag["active"] = False

            with patch.object(driver, "_click", side_effect=fake_click), \
                 patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                await driver._ready(lease, ChromePoolConfig(), res, new_chat=True)

            self.assertEqual(events[:2], ["stop_click:menu", "navigate"])

            # new_chat=False while page is generating must also stop before returning ready
            events.clear()
            generating_flag["active"] = True
            with patch.object(driver, "_click", side_effect=fake_click), \
                 patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                await driver._ready(lease, ChromePoolConfig(), res, new_chat=False)

            self.assertEqual(events, ["stop_click:menu"])

            # ask() exiting via CancelledError after submission must attempt to stop generation
            stop_mock = AsyncMock(return_value=True)
            cdp2 = _FakeCdp(eval_handler=lambda expr: (
                {"url": "https://gemini.google.com/app", "ready": True, "count": 1, "generating": False, "nonempty": False}
                if "ready:" in expr else None
            ))
            pool2 = _FakePool(cdp2)
            drv2 = driver.GeminiWebDriver(pool=pool2)
            with patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver, "_select_mode_and_level", new=AsyncMock()), \
                 patch.object(driver, "_prepare_submission", return_value=None), \
                 patch.object(driver, "_dispatch_submission", new=AsyncMock()), \
                 patch.object(driver, "_try_stop_generation", new=stop_mock), \
                 patch.object(driver, "clear_net_tap_turn", new=AsyncMock()), \
                 patch.object(drv2, "_stream", new=AsyncMock(side_effect=asyncio.CancelledError())):
                with self.assertRaises(asyncio.CancelledError):
                    await drv2.ask("review code", tab_id="tab_1", new_chat=False)
            stop_mock.assert_awaited_once_with(cdp2, check_state=True)
            self.assertTrue(pool2.is_dirty("tab_1"))

            # ask() exiting via CdpError after submission must also attempt to stop generation
            stop_mock2 = AsyncMock(return_value=True)
            pool3 = _FakePool(cdp2)
            drv3 = driver.GeminiWebDriver(pool=pool3)
            with patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver, "_select_mode_and_level", new=AsyncMock()), \
                 patch.object(driver, "_prepare_submission", return_value=None), \
                 patch.object(driver, "_dispatch_submission", new=AsyncMock()), \
                 patch.object(driver, "_try_stop_generation", new=stop_mock2), \
                 patch.object(driver, "clear_net_tap_turn", new=AsyncMock()), \
                 patch.object(drv3, "_stream", new=AsyncMock(side_effect=CdpError("tap lost"))):
                res3 = await drv3.ask("review code", tab_id="tab_1", new_chat=False)
            self.assertFalse(res3.ok)
            stop_mock2.assert_awaited_once_with(cdp2, check_state=True)

        asyncio.run(run())

    def test_ready_spa_new_chat_avoids_reload_and_falls_back_when_dirty_or_idle(self) -> None:
        async def run() -> None:
            # 1) Normal new_chat on reused /app/old_cid -> clicks SPA new-chat button, 0 Page.navigate / Page.reload
            clicked = {"n": 0}
            spa_states = iter([
                {"url": "https://gemini.google.com/app/old_cid", "ready": True, "stale_page": False, "generating": False, "nonempty": False, "count": 2, "mode_ready": True, "ui_settled": True},
                {"url": "https://gemini.google.com/app", "ready": True, "stale_page": False, "generating": False, "nonempty": False, "count": 0, "mode_ready": True, "ui_settled": True},
            ])

            def eval_spa(expr: str):
                if "new-chat-button" in expr and "point(btn)" in expr:
                    return {"x": 40, "y": 120, "width": 80, "height": 32}
                if "stale_page" in expr:
                    return next(spa_states)
                return None

            async def fake_click(_cdp, _pt, profile="menu"):
                clicked["n"] += 1

            cdp1 = _FakeCdp(eval_handler=eval_spa)
            lease1 = TabLease("tab_1", "ws://127.0.0.1/1", cdp1, reused=True, idle_seconds=30.0, created_at=0.0)
            res1 = driver.GeminiWebResult(False, "")
            with patch.object(driver, "_click", side_effect=fake_click), \
                 patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                await driver._ready(lease1, ChromePoolConfig(idle_reload_s=3600.0), res1, new_chat=True)
            self.assertEqual(clicked["n"], 1)
            self.assertEqual(res1.url, "https://gemini.google.com/app")
            self.assertFalse(any(m in ("Page.navigate", "Page.reload") for m, _ in cdp1.calls))

            # 2) Already clean empty /app page -> 0 clicks, 0 Page.navigate, 0 Page.reload
            clicked_clean = {"n": 0}
            cdp2 = _FakeCdp(eval_handler=lambda expr: (
                {"url": "https://gemini.google.com/app", "ready": True, "stale_page": False, "generating": False, "nonempty": False, "count": 0, "mode_ready": True, "ui_settled": True}
                if "stale_page" in expr else None
            ))
            lease2 = TabLease("tab_1", "ws://127.0.0.1/1", cdp2, reused=True, idle_seconds=10.0, created_at=0.0)
            res2 = driver.GeminiWebResult(False, "")
            with patch.object(driver, "_click", new=AsyncMock(side_effect=lambda *_a, **_k: clicked_clean.__setitem__("n", clicked_clean["n"] + 1))), \
                 patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                await driver._ready(lease2, ChromePoolConfig(idle_reload_s=3600.0), res2, new_chat=True)
            self.assertEqual(clicked_clean["n"], 0)
            self.assertFalse(any(m in ("Page.navigate", "Page.reload") for m, _ in cdp2.calls))

            # 3) Dirty tab (force_reload=True) -> skips SPA (_click not called) and forces Page.navigate
            dirty_click = AsyncMock()
            dirty_states = iter([
                {"url": "https://gemini.google.com/app", "ready": True, "stale_page": False, "generating": False, "nonempty": False, "count": 0, "mode_ready": True, "ui_settled": True},
                {"url": "https://gemini.google.com/app", "ready": True, "stale_page": False, "generating": False, "nonempty": False, "count": 0, "mode_ready": True, "ui_settled": True},
            ])
            cdp3 = _FakeCdp(eval_handler=lambda expr: next(dirty_states) if "stale_page" in expr else None)
            lease3 = TabLease("tab_1", "ws://127.0.0.1/1", cdp3, reused=True, idle_seconds=5.0, created_at=0.0)
            res3 = driver.GeminiWebResult(False, "")
            with patch.object(driver, "_click", new=dirty_click), \
                 patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                await driver._ready(lease3, ChromePoolConfig(idle_reload_s=3600.0), res3, new_chat=True, force_reload=True)
            dirty_click.assert_not_awaited()
            self.assertTrue(any(m == "Page.navigate" for m, _ in cdp3.calls))

            # 4) Idle expired (idle_seconds > idle_reload_s) -> skips SPA (_click not called) and forces Page.navigate
            idle_click = AsyncMock()
            idle_states = iter([
                {"url": "https://gemini.google.com/app", "ready": True, "stale_page": False, "generating": False, "nonempty": False, "count": 0, "mode_ready": True, "ui_settled": True},
                {"url": "https://gemini.google.com/app", "ready": True, "stale_page": False, "generating": False, "nonempty": False, "count": 0, "mode_ready": True, "ui_settled": True},
            ])
            cdp4 = _FakeCdp(eval_handler=lambda expr: next(idle_states) if "stale_page" in expr else None)
            lease4 = TabLease("tab_1", "ws://127.0.0.1/1", cdp4, reused=True, idle_seconds=3700.0, created_at=0.0)
            res4 = driver.GeminiWebResult(False, "")
            with patch.object(driver, "_click", new=idle_click), \
                 patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                await driver._ready(lease4, ChromePoolConfig(idle_reload_s=3600.0), res4, new_chat=True)
            idle_click.assert_not_awaited()
            self.assertTrue(any(m == "Page.navigate" for m, _ in cdp4.calls))

            # 5) SPA click fails (button missing) -> falls back to Page.navigate
            fb_states = iter([
                {"url": "https://gemini.google.com/app/old_cid", "ready": True, "stale_page": False, "generating": False, "nonempty": False, "count": 2, "mode_ready": True, "ui_settled": True},
                {"url": "https://gemini.google.com/app", "ready": True, "stale_page": False, "generating": False, "nonempty": False, "count": 0, "mode_ready": True, "ui_settled": True},
            ])
            cdp5 = _FakeCdp(eval_handler=lambda expr: next(fb_states) if "stale_page" in expr else None)
            lease5 = TabLease("tab_1", "ws://127.0.0.1/1", cdp5, reused=True, idle_seconds=10.0, created_at=0.0)
            res5 = driver.GeminiWebResult(False, "")
            with patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                await driver._ready(lease5, ChromePoolConfig(idle_reload_s=3600.0), res5, new_chat=True)
            self.assertTrue(any(m == "Page.navigate" for m, _ in cdp5.calls))

            # 6) /app with residual draft (nonempty=True) where SPA click doesn't clear draft -> falls back to Page.navigate
            draft_ticks = {"n": 0}
            draft_now = {"t": 0.0}

            def eval_draft(expr: str):
                if "new-chat-button" in expr and "point(btn)" in expr:
                    return {"x": 40, "y": 120, "width": 80, "height": 32}
                if "stale_page" in expr:
                    draft_ticks["n"] += 1
                    if draft_ticks["n"] <= 3:
                        return {"url": "https://gemini.google.com/app", "ready": True, "stale_page": False, "generating": False, "nonempty": True, "count": 0, "mode_ready": True, "ui_settled": True}
                    return {"url": "https://gemini.google.com/app", "ready": True, "stale_page": False, "generating": False, "nonempty": False, "count": 0, "mode_ready": True, "ui_settled": True}
                return None

            async def fake_draft_sleep(_s):
                draft_now["t"] += 1.5

            cdp6 = _FakeCdp(eval_handler=eval_draft)
            lease6 = TabLease("tab_1", "ws://127.0.0.1/1", cdp6, reused=True, idle_seconds=10.0, created_at=0.0)
            res6 = driver.GeminiWebResult(False, "")
            with patch.object(driver, "_click", new=AsyncMock()), \
                 patch.object(driver, "monotonic", side_effect=lambda: draft_now["t"]), \
                 patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver.asyncio, "sleep", side_effect=fake_draft_sleep):
                await driver._ready(lease6, ChromePoolConfig(idle_reload_s=3600.0), res6, new_chat=True)
            self.assertTrue(any(m == "Page.navigate" for m, _ in cdp6.calls))

            # 7) Fatal errors during SPA poll (_LoginRequired, RateLimitedError, fatal CdpError) propagate without Page.navigate
            for err_kind in ("login", "rate_limited", "fatal_cdp"):
                calls_n = {"n": 0}

                def eval_err(expr: str, _kind=err_kind, _cnt=calls_n):
                    if "new-chat-button" in expr and "point(btn)" in expr:
                        return {"x": 40, "y": 120, "width": 80, "height": 32}
                    if "stale_page" in expr:
                        _cnt["n"] += 1
                        if _cnt["n"] == 1:
                            return {"url": "https://gemini.google.com/app/old_cid", "ready": True, "stale_page": False, "generating": False, "nonempty": False, "count": 1, "mode_ready": True, "ui_settled": True}
                        if _kind == "login":
                            return {"url": "https://accounts.google.com/signin", "ready": False, "login": True}
                        if _kind == "rate_limited":
                            return {"url": "https://gemini.google.com/app", "ready": False, "rate_limited": True}
                        raise CdpError("WebSocket closed")
                    return None

                cdp_err = _FakeCdp(eval_handler=eval_err)
                lease_err = TabLease("tab_1", "ws://127.0.0.1/1", cdp_err, reused=True, idle_seconds=10.0, created_at=0.0)
                res_err = driver.GeminiWebResult(False, "")
                expected_exc = (
                    driver._LoginRequired if err_kind == "login"
                    else (driver.RateLimitedError if err_kind == "rate_limited" else CdpError)
                )
                with patch.object(driver, "_click", new=AsyncMock()), \
                     patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                     patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                    with self.assertRaises(expected_exc):
                        await driver._ready(lease_err, ChromePoolConfig(idle_reload_s=3600.0), res_err, new_chat=True)
                self.assertFalse(any(m == "Page.navigate" for m, _ in cdp_err.calls))

        asyncio.run(run())

    def test_empty_response_dead_state_auto_retries_once_and_emits_progress(self) -> None:
        async def run() -> None:
            now = {"t": 100.0}
            attempt = {"n": 0}
            progress_msgs: list[str] = []
            event_ts: list[float] = []

            async def fake_sleep(_s):
                now["t"] += 2.5

            async def fake_read(_cdp, _tid, *, summary_only=False):
                if attempt["n"] == 0:
                    return {
                        "found": True,
                        "summaryOnly": summary_only,
                        "sawRequest": True,
                        "done": False,
                        "end": False,
                        "textLength": 0,
                        "thoughtsLength": 0,
                        "chunkCount": 0,
                    }
                if summary_only:
                    return {
                        "found": True,
                        "summaryOnly": True,
                        "sawRequest": True,
                        "done": True,
                        "textLength": 8,
                        "thoughtsLength": 0,
                        "chunkCount": 2,
                    }
                return {
                    "found": True,
                    "done": True,
                    "text": "恢复后的正常回复",
                    "protocol": "process_session",
                }

            submitted = {"v": False}

            async def fake_submit(*_args, **_kwargs):
                submitted["v"] = True

            def eval_handler(expr: str):
                if "ready:" in expr:
                    if not submitted["v"]:
                        return {
                            "url": "https://gemini.google.com/app/c1",
                            "ready": True,
                            "nonempty": False,
                            "count": 0,
                            "media": 0,
                            "downloads": 0,
                            "generating": False,
                            "loading_ui": False,
                            "retry_visible": False,
                            "last_text_len": 0,
                            "status_hint": "",
                        }
                    if attempt["n"] == 0:
                        return {
                            "url": "https://gemini.google.com/app/c1",
                            "ready": True,
                            "nonempty": False,
                            "count": 1,
                            "media": 0,
                            "downloads": 0,
                            "generating": False,
                            "loading_ui": False,
                            "retry_visible": True,
                            "last_text_len": 0,
                            "status_hint": "",
                        }
                    return {
                        "url": "https://gemini.google.com/app/c1",
                        "ready": True,
                        "nonempty": False,
                        "count": 1,
                        "media": 0,
                        "downloads": 0,
                        "generating": False,
                        "loading_ui": False,
                        "retry_visible": False,
                        "last_text_len": 8,
                        "status_hint": "",
                    }
                if 'fonticon="refresh"' in expr and "point(btn)" in expr:
                    return {"x": 50, "y": 50, "width": 24, "height": 24}
                if "regenerate-option" in expr:
                    return None
                return None

            async def fake_click(_cdp, _pt, *, profile="button"):
                attempt["n"] += 1

            cdp = _FakeCdp(eval_handler=eval_handler)
            pool = _FakePool(cdp)
            drv = driver.GeminiWebDriver(pool=pool)

            with patch.object(driver, "_ready", new=AsyncMock()), \
                 patch.object(driver, "_select_mode_and_level", new=AsyncMock()), \
                 patch.object(driver, "_prepare_submission", return_value=None), \
                 patch.object(driver, "_dispatch_submission", side_effect=fake_submit), \
                 patch.object(driver, "_click", side_effect=fake_click), \
                 patch.object(driver, "begin_net_tap_turn", new=AsyncMock(return_value={"ok": True})), \
                 patch.object(driver, "clear_net_tap_turn", new=AsyncMock()), \
                 patch.object(driver, "is_net_tap_enabled", return_value=False), \
                 patch.object(driver, "_read_turn", side_effect=fake_read), \
                 patch.object(driver, "monotonic", side_effect=lambda: now["t"]), \
                 patch.object(driver.asyncio, "sleep", side_effect=fake_sleep), \
                 patch.object(driver, "_human_sleep", new=AsyncMock()):
                res = await drv.ask(
                    "check empty dead state",
                    on_progress=progress_msgs.append,
                    on_event=event_ts.append,
                )

            self.assertTrue(res.ok, res.error)
            self.assertEqual(res.text, "恢复后的正常回复")
            self.assertTrue(res.empty_retried)
            self.assertFalse(res.refusal_retried)
            self.assertEqual(attempt["n"], 1)
            self.assertTrue(any("空响应" in m for m in progress_msgs), progress_msgs)
            self.assertTrue(event_ts)

        asyncio.run(run())

    def test_empty_response_does_not_false_trigger_when_connecting_and_fails_cleanly_after_retry(self) -> None:
        async def run() -> None:
            # 1) Active connector/loading status must NOT be treated as empty_response
            now = {"t": 200.0}
            ticks = {"n": 0}
            progress_msgs: list[str] = []

            async def fake_sleep(_s):
                now["t"] += 2.5

            async def fake_read(_cdp, _tid, *, summary_only=False):
                ticks["n"] += 1
                if ticks["n"] < 4:
                    return {
                        "found": True,
                        "summaryOnly": summary_only,
                        "sawRequest": True,
                        "done": False,
                        "textLength": 0,
                        "thoughtsLength": 0,
                        "chunkCount": 0,
                    }
                if summary_only:
                    return {
                        "found": True,
                        "summaryOnly": True,
                        "sawRequest": True,
                        "done": True,
                        "textLength": 6,
                        "thoughtsLength": 0,
                        "chunkCount": 1,
                    }
                return {"found": True, "done": True, "text": "连接完成后回复", "protocol": "process_session"}

            def eval_connecting(expr: str):
                if "ready:" in expr:
                    still_connecting = ticks["n"] < 4
                    return {
                        "url": "https://gemini.google.com/app/c2",
                        "ready": True,
                        "nonempty": False,
                        "count": 1,
                        "media": 0,
                        "downloads": 0,
                        "generating": still_connecting,
                        "loading_ui": still_connecting,
                        "retry_visible": False,
                        "last_text_len": 0 if still_connecting else 6,
                        "status_hint": "正在连接 Gemini Bridge" if still_connecting else "",
                    }
                return None

            cdp = _FakeCdp(eval_handler=eval_connecting)
            pool = _FakePool(cdp)
            drv = driver.GeminiWebDriver(pool=pool)
            with patch.object(driver, "_ready", new=AsyncMock()), \
                 patch.object(driver, "_select_mode_and_level", new=AsyncMock()), \
                 patch.object(driver, "_prepare_submission", return_value=None), \
                 patch.object(driver, "_dispatch_submission", new=AsyncMock()), \
                 patch.object(driver, "clear_net_tap_turn", new=AsyncMock()), \
                 patch.object(driver, "is_net_tap_enabled", return_value=False), \
                 patch.object(driver, "_read_turn", side_effect=fake_read), \
                 patch.object(driver, "monotonic", side_effect=lambda: now["t"]), \
                 patch.object(driver.asyncio, "sleep", side_effect=fake_sleep):
                res = await drv.ask("slow connector", on_progress=progress_msgs.append)
            self.assertTrue(res.ok, res.error)
            self.assertFalse(res.empty_retried)
            self.assertTrue(any("正在连接 Gemini Bridge" in m for m in progress_msgs), progress_msgs)

            # 2) Repeated empty dead state after 1x retry fails with status=empty_response and marks tab dirty
            now2 = {"t": 300.0}
            retries = {"n": 0}

            async def fake_sleep2(_s):
                now2["t"] += 2.5

            async def fake_read_always_empty(_cdp, _tid, *, summary_only=False):
                return {
                    "found": True,
                    "summaryOnly": summary_only,
                    "sawRequest": True,
                    "done": True,
                    "textLength": 0,
                    "thoughtsLength": 0,
                    "chunkCount": 0,
                }

            submitted2 = {"v": False}

            async def fake_submit2(*_args, **_kwargs):
                submitted2["v"] = True

            def eval_always_dead(expr: str):
                if "ready:" in expr:
                    return {
                        "url": "https://gemini.google.com/app/c3",
                        "ready": True,
                        "nonempty": False,
                        "count": 1 if submitted2["v"] else 0,
                        "media": 0,
                        "downloads": 0,
                        "generating": False,
                        "loading_ui": False,
                        "retry_visible": submitted2["v"],
                        "last_text_len": 0,
                        "status_hint": "",
                    }
                if 'fonticon="refresh"' in expr and "point(btn)" in expr:
                    return {"x": 50, "y": 50, "width": 24, "height": 24}
                return None

            async def count_click(_cdp, _pt, *, profile="button"):
                retries["n"] += 1

            cdp2 = _FakeCdp(eval_handler=eval_always_dead)
            pool2 = _FakePool(cdp2)
            drv2 = driver.GeminiWebDriver(pool=pool2)
            with patch.object(driver, "_ready", new=AsyncMock()), \
                 patch.object(driver, "_select_mode_and_level", new=AsyncMock()), \
                 patch.object(driver, "_prepare_submission", return_value=None), \
                 patch.object(driver, "_dispatch_submission", side_effect=fake_submit2), \
                 patch.object(driver, "_click", side_effect=count_click), \
                 patch.object(driver, "begin_net_tap_turn", new=AsyncMock(return_value={"ok": True})), \
                 patch.object(driver, "clear_net_tap_turn", new=AsyncMock()), \
                 patch.object(driver, "is_net_tap_enabled", return_value=False), \
                 patch.object(driver, "_read_turn", side_effect=fake_read_always_empty), \
                 patch.object(driver, "monotonic", side_effect=lambda: now2["t"]), \
                 patch.object(driver.asyncio, "sleep", side_effect=fake_sleep2), \
                 patch.object(driver, "_human_sleep", new=AsyncMock()):
                res2 = await drv2.ask("always dead")
            self.assertFalse(res2.ok)
            self.assertEqual(res2.status, "empty_response")
            self.assertTrue(res2.empty_retried)
            self.assertEqual(retries["n"], 1)
            self.assertIn("重试 1 次", res2.error)
            self.assertTrue(pool2.is_dirty("tab_1"))

            # 2b) Inline stopped/error bubble (last_dom_text_len > 0, no retry button) aborts immediately and resubmits once
            now3 = {"t": 0.0}
            submits3 = {"n": 0}

            async def fake_sleep3(sec: float):
                now3["t"] += sec

            async def fake_submit3(_cdp, _tid, _connector, _pool, _result):
                submits3["n"] += 1

            async def fake_read3(_cdp, _tid, summary_only=True):
                if submits3["n"] >= 2:
                    return {
                        "ok": True, "done": True, "end": True,
                        "text": "Recovered answer", "textLen": 16,
                        "thoughtsLen": 0, "chunks": 1, "sawRequest": True,
                    }
                return {"ok": True, "done": False, "end": False, "textLen": 0, "thoughtsLen": 0, "chunks": 0, "sawRequest": True}

            def eval_stopped_bubble(expr: str):
                if expr == driver._STATE:
                    return {
                        "ready": True, "url": "https://gemini.google.com/app/test",
                        "count": submits3["n"],
                        "generating": False, "loading_ui": False,
                        "dom_error_ui": False,
                        "retry_visible": False,
                        "last_text_len": 10 if submits3["n"] == 1 else 16,
                        "nonempty": False, "media": 0, "downloads": 0,
                    }
                if expr == driver._READ_LAST_DOM_TEXT:
                    return "你已让系统停止这条回答" if submits3["n"] == 1 else "Recovered answer"
                if "regenerate" in expr or "redo" in expr:
                    return None
                return None

            cdp3 = _FakeCdp(eval_handler=eval_stopped_bubble)
            pool3 = _FakePool(cdp3)
            drv3 = driver.GeminiWebDriver(pool=pool3)
            with patch.object(driver, "_ready", new=AsyncMock()), \
                 patch.object(driver, "_select_mode_and_level", new=AsyncMock()), \
                 patch.object(driver, "_prepare_submission", return_value=None), \
                 patch.object(driver, "_dispatch_submission", side_effect=fake_submit3), \
                 patch.object(driver, "begin_net_tap_turn", new=AsyncMock(return_value={"ok": True})), \
                 patch.object(driver, "clear_net_tap_turn", new=AsyncMock()), \
                 patch.object(driver, "is_net_tap_enabled", return_value=False), \
                 patch.object(driver, "_read_turn", side_effect=fake_read3), \
                 patch.object(driver, "monotonic", side_effect=lambda: now3["t"]), \
                 patch.object(driver.asyncio, "sleep", side_effect=fake_sleep3), \
                 patch.object(driver, "_human_sleep", new=AsyncMock()):
                res3 = await drv3.ask("stopped bubble test")
            self.assertTrue(res3.ok)
            self.assertEqual(res3.text, "Recovered answer")
            self.assertTrue(res3.empty_retried)
            self.assertEqual(submits3["n"], 2)
            self.assertLess(now3["t"], 20.0)

            # 3) P1: _select_mode_and_level closes remaining main menu when picking level closes only submenu
            models = [
                {"testId": "id-2", "title": "更深入的分析", "subtitle": "4 Neon", "label": "更深入的分析 4 Neon",
                 "selected": True, "locked": False, "isWebAuto": False},
            ]
            levels = [
                {"level": "medium", "label": "中", "subtitle": "", "selected": True, "locked": False},
                {"level": "high", "label": "高", "subtitle": "", "selected": False, "locked": False},
            ]
            picked = {"v": False}

            def eval_partial_close(expr: str):
                if expr == driver._OPEN_MENU:
                    return {"text": "4 Neon", "aria": ""}
                if expr == driver._READ_MODELS:
                    return {"models": models, "hasThinkingSubmenu": True}
                if expr == driver._OPEN_THINKING:
                    return True
                if expr == driver._READ_LEVELS:
                    return [] if picked["v"] else levels
                if expr == driver._HAS_OPEN_MODELS:
                    return True
                if "const target = " in expr:
                    picked["v"] = True
                    return True
                return None

            cdp3 = _FakeCdp(eval_handler=eval_partial_close)
            res3 = driver.GeminiWebResult(False, "")
            with patch.object(driver, "_human_sleep", new=AsyncMock()):
                await driver._select_mode_and_level(
                    cdp3, target_model="neon", target_effort="high", result=res3,
                )
            self.assertEqual(res3.thinking_level_applied, "high")
            esc_keys = [p.get("key") for m, p in cdp3.calls if m == "Input.dispatchKeyEvent"]
            self.assertEqual(esc_keys, ["Escape", "Escape"])

            # 4) Adaptive mouse throttling short-circuits 20+ step animation on minimized 1Hz compositor
            clock = {"t": 500.0}
            step_cost = {"dt": 0.9}
            mouse_moves: list[dict] = []

            class _SlowMouseCdp:
                async def send(self, method: str, params=None, **_kw):
                    if method == "Input.dispatchMouseEvent":
                        mouse_moves.append(dict(params or {}))
                        clock["t"] += step_cost["dt"]
                    return {}

            slow_cdp = _SlowMouseCdp()
            with patch.object(driver, "monotonic", side_effect=lambda: clock["t"]), \
                 patch.object(driver, "_human_sleep", new=AsyncMock()):
                pos = await driver._move_mouse_smooth(
                    slow_cdp, 10.0, 10.0, 200.126, 200.454, steps=30, step_delay=(0.01, 0.015),
                )
                self.assertEqual(pos, (200.13, 200.45))
                self.assertEqual(driver._LAST_MOUSE_POS.get(slow_cdp), (200.13, 200.45))
                self.assertEqual(len(mouse_moves), 2)
                self.assertEqual((mouse_moves[-1]["x"], mouse_moves[-1]["y"]), (200.13, 200.45))
                # Subsequent move while still in TTL uses 1 direct step
                mouse_moves.clear()
                await driver._move_mouse_smooth(
                    slow_cdp, 200.0, 200.0, 300.0, 300.0, steps=30, step_delay=(0.01, 0.015),
                )
                self.assertEqual(len(mouse_moves), 1)
                self.assertEqual((mouse_moves[-1]["x"], mouse_moves[-1]["y"]), (300.0, 300.0))
                # _clear_mouse_pos clears both position and throttle state
                driver._clear_mouse_pos(slow_cdp)
                self.assertNotIn(slow_cdp, driver._LAST_MOUSE_POS)
                self.assertNotIn(slow_cdp, driver._MOUSE_THROTTLED_UNTIL)
                # Cumulative CDP time branch: 0.08s/step (< 0.12s) hits 0.6s at step 8 -> jumps directly (9 moves)
                step_cost["dt"] = 0.08
                mouse_moves.clear()
                await driver._move_mouse_smooth(
                    slow_cdp, 10.0, 10.0, 250.0, 250.0, steps=30, step_delay=(0.01, 0.015),
                )
                self.assertEqual(len(mouse_moves), 9)
                self.assertEqual((mouse_moves[-1]["x"], mouse_moves[-1]["y"]), (250.0, 250.0))
                # Once compositor speeds up (< 50ms), throttle flag clears and smooth steps resume
                step_cost["dt"] = 0.01
                mouse_moves.clear()
                await driver._move_mouse_smooth(
                    slow_cdp, 300.0, 300.0, 350.0, 350.0, steps=5, step_delay=(0.01, 0.015),
                )
                self.assertEqual(len(mouse_moves), 1)
                mouse_moves.clear()
                await driver._move_mouse_smooth(
                    slow_cdp, 350.0, 350.0, 400.0, 400.0, steps=5, step_delay=(0.01, 0.015),
                )
                self.assertEqual(len(mouse_moves), 5)

                # Non-weakrefable cdp object degrades cleanly without TypeError
                class _NoWeakRefCdp:
                    __slots__ = ()

                    async def send(self, method: str, params=None, **_kw):
                        if method == "Input.dispatchMouseEvent":
                            clock["t"] += 0.2
                        return {}

                no_weak = _NoWeakRefCdp()
                pos2 = await driver._move_mouse_smooth(
                    no_weak, 0.0, 0.0, 123.456, 78.901, steps=10, step_delay=(0.01, 0.015),
                )
                self.assertEqual(pos2, (123.46, 78.9))
                driver._clear_mouse_pos(no_weak)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
