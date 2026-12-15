"""Tests for Gemini Web hardening: connector pill activation, paste/chunked input, dirty tab reset, and 1x refusal retry."""
from __future__ import annotations

import asyncio
import unittest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

from gemini_bridge.gembridge_ext.gemini_web import chrome_pool, driver
from gemini_bridge.gembridge_ext.gemini_web.cdp_client import CdpError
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
    async def lease_tab(self, preferred_tab_id=None, new_chat=False):
        yield TabLease(self._fake_tab_id, "ws://127.0.0.1/devtools/page/1", self._fake_cdp, True, 0.0, 0.0)


class ChromePoolHardeningTests(unittest.TestCase):
    def test_dirty_tab_forces_new_chat_and_clears_on_consume(self) -> None:
        pool = ChromeTabPool(ChromePoolConfig())
        self.assertFalse(pool.is_dirty("t1"))
        self.assertFalse(pool.decide_new_chat("t1", "5", has_explicit_conversation_id=True))

        pool.mark_dirty("t1")
        self.assertTrue(pool.is_dirty("t1"))
        self.assertTrue(pool.decide_new_chat("t1", "5", has_explicit_conversation_id=True))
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
                return avail_calls["n"] > 1

            def fake_popen(args, **_kw):
                captured.append(list(args))
                return object()

            with patch.object(chrome_pool, "_cdp_available", side_effect=fake_avail), \
                 patch.object(chrome_pool.subprocess, "Popen", side_effect=fake_popen):
                launched = await chrome_pool.ensure_chrome_running(cfg)
            self.assertTrue(launched)

            with patch.object(chrome_pool, "_cdp_available", new=AsyncMock(return_value=True)):
                launched_again = await chrome_pool.ensure_chrome_running(cfg)
            self.assertFalse(launched_again)

            # bring_chrome_to_front must not double-probe _cdp_available before Popen.
            probe_calls = {"n": 0}

            async def fake_probe(_port: int) -> bool:
                probe_calls["n"] += 1
                return probe_calls["n"] >= 2

            with patch.object(chrome_pool, "_cdp_available", side_effect=fake_probe), \
                 patch.object(chrome_pool.subprocess, "Popen", side_effect=fake_popen):
                res = await chrome_pool.bring_chrome_to_front(cfg)
            self.assertTrue(res["ok"] and res["launched"])
            self.assertEqual(probe_calls["n"], 2)  # 1 initial check + 1 post-Popen readiness check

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
                await driver._submit(cdp, "t1", "@Gemini Bridge\n- 项目：Demo\n\n请审查", pool, res)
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
                    await driver._submit(cdp_lost, "t2", "@Gemini Bridge 请审查", pool_lost, res_lost)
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

            async def fake_read(_cdp, _tid):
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
                 patch.object(driver, "read_net_tap_turn", new=always_refuse), \
                 patch.object(driver, "clear_net_tap_turn", new=AsyncMock()), \
                 patch.object(driver, "_select_mode_and_level", new=AsyncMock()), \
                 patch.object(driver.asyncio, "sleep", new=AsyncMock()):
                res2 = await drv2.ask("review code", tab_id="tab_1", new_chat=False)

            self.assertFalse(res2.ok)
            self.assertEqual(res2.status, "refused")
            self.assertTrue(res2.refusal_retried)
            self.assertTrue(pool2.is_dirty("tab_1"))

            # Scenario C: F03 CancelledError during _submit MUST still mark tab dirty
            cdp3 = _FakeCdp(eval_handler=eval_handler)
            pool3 = _FakePool(cdp3)
            drv3 = driver.GeminiWebDriver(pool=pool3)
            with patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver, "_select_mode_and_level", new=AsyncMock()), \
                 patch.object(driver, "_submit", new=AsyncMock(side_effect=asyncio.CancelledError())), \
                 patch.object(driver, "clear_net_tap_turn", new=AsyncMock()):
                with self.assertRaises(asyncio.CancelledError):
                    await drv3.ask("review code", tab_id="tab_1", new_chat=False)
            self.assertTrue(pool3.is_dirty("tab_1"))

            # Scenario D: R2-03 _stream exception while page is still generating -> marks tab dirty
            def eval_generating(expr: str):
                if "ready:" in expr:
                    return {"url": "https://gemini.google.com/app", "ready": True, "count": 1, "generating": True, "nonempty": False}
                return eval_handler(expr)

            cdp4 = _FakeCdp(eval_handler=eval_generating)
            pool4 = _FakePool(cdp4)
            drv4 = driver.GeminiWebDriver(pool=pool4)
            with patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                 patch.object(driver, "begin_net_tap_turn", new=AsyncMock(return_value={"ok": True})), \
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

                async def fail_read(_cdp, _tid):
                    calls_e["after_submit"] = True
                    raise CdpError("tap lost")

                with patch.object(driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})), \
                     patch.object(driver, "begin_net_tap_turn", new=AsyncMock(return_value={"ok": True})), \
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


if __name__ == "__main__":
    unittest.main()
