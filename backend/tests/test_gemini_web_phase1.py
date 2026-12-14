"""Phase 1 unit tests for native Gemini Web CDP client & v4 net_tap runtime."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import unittest
from unittest.mock import patch

import websockets

from gemini_bridge.gembridge_ext.gemini_web.cdp_client import (
    CdpError,
    CdpSession,
    CdpSessionPool,
    is_gemini_page_url,
)
from gemini_bridge.gembridge_ext.gemini_web.net_tap import (
    NET_TAP_VERSION,
    begin_net_tap_turn,
    build_net_tap_install_script,
    clear_net_tap_turn,
    install_net_tap,
    read_net_tap_turn,
)


class _MockCdpServer:
    """Loopback WebSocket server speaking a minimal CDP subset."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self._script_seq = 0
        self._server = None
        self.port: int = 0
        self.fail_set_files = False
        self.missing_input = False

    async def __aenter__(self) -> "_MockCdpServer":
        self._server = await websockets.serve(self._handler, "127.0.0.1", 0)
        sock = self._server.sockets[0]
        self.port = sock.getsockname()[1]
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    @property
    def ws_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/devtools/page/test-tab"

    async def _handler(self, ws) -> None:
        async for raw in ws:
            msg = json.loads(raw)
            msg_id = msg["id"]
            method = msg["method"]
            params = msg.get("params") or {}
            self.calls.append((method, params))

            if method == "Test.hang":
                await asyncio.sleep(5.0)
                continue

            if method == "Test.emitEvent":
                await ws.send(json.dumps({
                    "method": "Custom.ping",
                    "params": {"n": params.get("n", 1)},
                }))
                await ws.send(json.dumps({"id": msg_id, "result": {"emitted": True}}))
                continue

            if method == "Test.error":
                await ws.send(json.dumps({
                    "id": msg_id,
                    "error": {"code": -32000, "message": "boom"},
                }))
                continue

            if method == "Runtime.evaluate":
                expr = params.get("expression", "")
                if expr == "THROW_JS":
                    await ws.send(json.dumps({
                        "id": msg_id,
                        "result": {
                            "exceptionDetails": {
                                "text": "Uncaught",
                                "exception": {"description": "ReferenceError: x is not defined"},
                            }
                        },
                    }))
                elif "document.querySelector" in expr:
                    if self.missing_input:
                        await ws.send(json.dumps({"id": msg_id, "result": {"result": {"type": "object", "subtype": "null"}}}))
                    else:
                        await ws.send(json.dumps({"id": msg_id, "result": {"result": {"objectId": "obj-42"}}}))
                else:
                    await ws.send(json.dumps({"id": msg_id, "result": {"result": {"value": {"echo": expr}}}}))
                continue

            if method == "DOM.setFileInputFiles":
                if self.fail_set_files:
                    await ws.send(json.dumps({
                        "id": msg_id,
                        "error": {"code": -32000, "message": "invalid file"},
                    }))
                else:
                    await ws.send(json.dumps({"id": msg_id, "result": {}}))
                continue

            if method == "Runtime.releaseObject":
                await ws.send(json.dumps({"id": msg_id, "result": {}}))
                continue

            if method == "Page.addScriptToEvaluateOnNewDocument":
                self._script_seq += 1
                await ws.send(json.dumps({"id": msg_id, "result": {"identifier": f"scr-{self._script_seq}"}}))
                continue

            if method == "Page.removeScriptToEvaluateOnNewDocument":
                await ws.send(json.dumps({"id": msg_id, "result": {}}))
                continue

            await ws.send(json.dumps({"id": msg_id, "result": {"ok": True}}))


class TestCdpSessionAndPool(unittest.IsolatedAsyncioTestCase):
    async def test_eval_error_and_timeout_cleanup(self) -> None:
        async with _MockCdpServer() as srv:
            sess = CdpSession(srv.ws_url)
            await sess.connect(timeout=3.0)
            try:
                val = await sess.eval("1+1")
                self.assertEqual(val, {"echo": "1+1"})

                with self.assertRaises(CdpError) as ctx:
                    await sess.eval("THROW_JS")
                self.assertIn("ReferenceError", str(ctx.exception))

                with self.assertRaises(CdpError) as ctx2:
                    await sess.send("Test.error")
                self.assertIn("boom", str(ctx2.exception))

                with self.assertRaises(CdpError) as ctx3:
                    await sess.send("Test.hang", timeout=0.15)
                self.assertIn("timed out", str(ctx3.exception))
                self.assertEqual(len(sess._pending), 0)
            finally:
                await sess.close()

    async def test_set_file_input_files_always_releases_object(self) -> None:
        async with _MockCdpServer() as srv:
            sess = CdpSession(srv.ws_url)
            await sess.connect(timeout=3.0)
            try:
                ok_res = await sess.set_file_input_files("input[type=file]", ["C:\\a.txt"])
                self.assertTrue(ok_res["ok"])
                methods = [m for m, _ in srv.calls]
                self.assertIn("DOM.setFileInputFiles", methods)
                self.assertIn("Runtime.releaseObject", methods)

                srv.calls.clear()
                srv.fail_set_files = True
                with self.assertRaises(CdpError):
                    await sess.set_file_input_files("input[type=file]", ["C:\\bad.txt"])
                methods_after_err = [m for m, _ in srv.calls]
                self.assertIn("Runtime.releaseObject", methods_after_err)

                srv.calls.clear()
                srv.fail_set_files = False
                srv.missing_input = True
                nf = await sess.set_file_input_files("input[type=file]", ["C:\\a.txt"])
                self.assertFalse(nf["ok"])
                self.assertEqual(nf["reason"], "input_not_found")
                self.assertNotIn("Runtime.releaseObject", [m for m, _ in srv.calls])
            finally:
                await sess.close()

    async def test_install_script_once_deduplicates_and_upgrades(self) -> None:
        async with _MockCdpServer() as srv:
            sess = CdpSession(srv.ws_url)
            await sess.connect(timeout=3.0)
            try:
                id1 = await sess.install_script_once("tap", "console.log(1);")
                id2 = await sess.install_script_once("tap", "console.log(1);")
                self.assertEqual(id1, "scr-1")
                self.assertEqual(id2, "scr-1")
                add_calls = [m for m, _ in srv.calls if m == "Page.addScriptToEvaluateOnNewDocument"]
                self.assertEqual(len(add_calls), 1)

                id3 = await sess.install_script_once("tap", "console.log(2);")
                self.assertEqual(id3, "scr-2")
                rem_calls = [p for m, p in srv.calls if m == "Page.removeScriptToEvaluateOnNewDocument"]
                self.assertEqual(rem_calls, [{"identifier": "scr-1"}])
            finally:
                await sess.close()

    async def test_loopback_validation_and_strict_gemini_url(self) -> None:
        with self.assertRaises(CdpError):
            CdpSession("ws://evil.example.com:9222/devtools/page/1")
        with self.assertRaises(CdpError):
            CdpSession("http://127.0.0.1:9222/devtools/page/1")
        self.assertTrue(is_gemini_page_url("https://gemini.google.com/app"))
        self.assertFalse(is_gemini_page_url("http://gemini.google.com/app"))
        self.assertFalse(is_gemini_page_url("https://evil.com/?ref=gemini.google.com"))

    async def test_concurrent_connect_and_script_dedup_and_bad_json(self) -> None:
        async with _MockCdpServer() as srv:
            sess = CdpSession(srv.ws_url)
            try:
                await asyncio.gather(*(sess.connect(timeout=3.0) for _ in range(10)))
                ids = await asyncio.gather(
                    *(sess.install_script_once("tap", "console.log('hi');") for _ in range(10))
                )
                self.assertEqual(set(ids), {"scr-1"})
                add_calls = [m for m, _ in srv.calls if m == "Page.addScriptToEvaluateOnNewDocument"]
                self.assertEqual(len(add_calls), 1)

                with self.assertRaises(TypeError):
                    await sess.send("Test.bad", {"unserializable": object()})
                self.assertEqual(len(sess._pending), 0)
            finally:
                await sess.close()

    async def test_events_and_session_pool_reuse(self) -> None:
        async with _MockCdpServer() as srv:
            pool = CdpSessionPool()
            try:
                s1 = await pool.acquire("tab-1", srv.ws_url)
                s2 = await pool.acquire("tab-1", srv.ws_url)
                self.assertIs(s1, s2)

                got: list[int] = []
                done = asyncio.Event()

                async def _on_ping(params: dict) -> None:
                    got.append(int(params["n"]))
                    done.set()

                s1.on_event("Custom.ping", _on_ping)
                await s1.send("Test.emitEvent", {"n": 7})
                await asyncio.wait_for(done.wait(), timeout=2.0)
                self.assertEqual(got, [7])

                await s1.close()
                s3 = await pool.acquire("tab-1", srv.ws_url)
                self.assertIsNot(s1, s3)
                self.assertTrue(s3.is_connected)
            finally:
                await pool.close_all()


class _FakeCdpForNetTap:
    def __init__(self) -> None:
        self.scripts: list[tuple[str, str]] = []
        self.evals: list[str] = []
        self.installed_ver = 0

    async def install_script_once(self, key: str, source: str, *, timeout: float = 5.0) -> str:
        self.scripts.append((key, source))
        return "scr-tap"

    async def eval(self, expression: str, *, timeout: float = 5.0, **kwargs):
        self.evals.append(expression)
        if "attachToGlobals" in expression:
            self.installed_ver = NET_TAP_VERSION
            return {"installed": True, "already": False, "version": NET_TAP_VERSION}
        if ".version" in expression:
            return self.installed_ver
        if ".beginTurn(" in expression:
            return {"ok": True, "taskId": "t1"}
        if ".getTurn(" in expression:
            return {"installed": True, "found": True, "completed": True, "text": "hello"}
        return None


class TestNetTapBridgeAndJsRuntime(unittest.IsolatedAsyncioTestCase):
    async def test_python_bridge_install_begin_read_clear(self) -> None:
        fake = _FakeCdpForNetTap()
        res = await begin_net_tap_turn(fake, "t1")
        self.assertTrue(res["ok"])
        self.assertEqual(len(fake.scripts), 1)
        self.assertEqual(fake.scripts[0][0], "gemini_web_net_tap")

        turn = await read_net_tap_turn(fake, "t1", summary_only=True)
        self.assertTrue(turn["completed"])
        self.assertEqual(turn["text"], "hello")
        self.assertTrue(any("summaryOnly: true" in e for e in fake.evals))

        await clear_net_tap_turn(fake, "t1")
        self.assertTrue(any(".clearTurn(" in e for e in fake.evals))

    async def test_disabled_via_env(self) -> None:
        fake = _FakeCdpForNetTap()
        with patch.dict(os.environ, {"GEMINI_WEB_NET_TAP": "0"}):
            r1 = await install_net_tap(fake)
            r2 = await begin_net_tap_turn(fake, "t1")
            r3 = await read_net_tap_turn(fake, "t1")
            self.assertTrue(r1["disabled"])
            self.assertTrue(r2["disabled"])
            self.assertTrue(r3["disabled"])
            self.assertEqual(len(fake.evals), 0)

    def test_js_runtime_stealth_and_stale_get_isolation(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available for JS runtime verification")

        install_script = build_net_tap_install_script()
        harness = f"""
const listeners = new Map();
class FakeXHR {{
  constructor() {{
    this.readyState = 0;
    this.status = 0;
    this.responseText = '';
    this._listeners = new Map();
  }}
  addEventListener(type, fn) {{
    const list = this._listeners.get(type) || [];
    list.push(fn);
    this._listeners.set(type, list);
  }}
  removeEventListener(type, fn) {{
    const list = this._listeners.get(type) || [];
    this._listeners.set(type, list.filter(x => x !== fn));
  }}
  open(method, url) {{
    this._m = method;
    this._u = url;
  }}
  send(body) {{
    this._b = body;
  }}
  emit(type) {{
    for (const fn of (this._listeners.get(type) || [])) fn.call(this);
  }}
}}
globalThis.XMLHttpRequest = FakeXHR;
globalThis.fetch = async () => ({{ ok: true, status: 200, clone: () => ({{ body: null }}) }});

const beforeKeys = new Set(Object.keys(globalThis));
const installRes = {install_script};
const afterKeys = Object.keys(globalThis).filter(k => !beforeKeys.has(k));
const api = globalThis[Symbol.for('__lp_nt_api__')];

// 1. Start a WebChannel GET BEFORE beginTurn (simulates stale pre-turn stream)
const staleXhr = new FakeXHR();
staleXhr.open('GET', 'https://gemini.google.com/v1/processSession?RID=rpc&SID=1');
staleXhr.send(null);

// 2. Begin a fresh turn AFTER staleXhr opened, and send its POST request
api.beginTurn('turn-fresh');
const postXhr = new FakeXHR();
postXhr.open('POST', 'https://gemini.google.com/v1/processSession?RID=1&SID=1');
postXhr.send('prompt');

// 3. Stale XHR fails with 429 -> must NOT pollute turn-fresh
staleXhr.readyState = 4;
staleXhr.status = 429;
staleXhr.emit('load');
staleXhr.emit('loadend');
const afterStale = api.getTurn('turn-fresh');

// 4. Fresh XHR opened AFTER beginTurn fails with 429 -> MUST record httpStatus 429
const freshXhr = new FakeXHR();
freshXhr.open('GET', 'https://gemini.google.com/v1/processSession?RID=rpc&SID=2');
freshXhr.send(null);
freshXhr.readyState = 4;
freshXhr.status = 429;
freshXhr.emit('load');
freshXhr.emit('loadend');
const afterFresh = api.getTurn('turn-fresh');

console.log(JSON.stringify({{
  installRes,
  leakedKeys: afterKeys,
  version: api && api.version,
  staleHttpStatus: afterStale.httpStatus,
  staleError: afterStale.error,
  freshHttpStatus: afterFresh.httpStatus,
  freshError: afterFresh.error,
  xhrOwnKeys: Object.keys(freshXhr).filter(k => k.includes('gwb') || k.includes('lp_')),
}}));
"""
        proc = subprocess.run(
            [node, "-"],
            input=harness,
            text=True,
            capture_output=True,
            timeout=15,
            check=True,
        )
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(out["installRes"]["installed"])
        self.assertEqual(out["version"], NET_TAP_VERSION)
        self.assertEqual(out["leakedKeys"], [])
        self.assertEqual(out["xhrOwnKeys"], [])
        self.assertEqual(out["staleHttpStatus"], 0)
        self.assertIsNone(out["staleError"])
        self.assertEqual(out["freshHttpStatus"], 429)
        self.assertEqual(out["freshError"], "processSession HTTP 429")


if __name__ == "__main__":
    unittest.main()
