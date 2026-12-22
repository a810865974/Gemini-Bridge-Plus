"""Unit tests for Phase 2: spill:<hex> handle closure and NonSseGZipMiddleware."""

from __future__ import annotations

import asyncio
import gzip
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import types
import unittest
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gemini_bridge.command_runtime import Job, _format_check_item  # noqa: E402
from gemini_bridge.files import _read_file_chunk, add_file_tools  # noqa: E402
from gemini_bridge.gembridge_ext.gzip_middleware import NonSseGZipMiddleware  # noqa: E402
from gemini_bridge.gembridge_ext.raw_log import RawLog  # noqa: E402
from gemini_bridge.gembridge_ext.spill_store import (  # noqa: E402
    clear_spills,
    register_spill,
    resolve_spill,
)
from gemini_bridge.permission_scope import Resolver  # noqa: E402


class _FakeMCP:
    def __init__(self, cid: str | None = None):
        self.tools: dict = {}
        self._cid = cid
        self.permissions = types.SimpleNamespace(
            current_call=lambda: (self._cid, None, 1) if self._cid is not None else None
        )
        self._tool_manager = types.SimpleNamespace(get_tool=lambda name: self.tools.get(name))

    def tool(self, **_kwargs):
        def _decorator(fn):
            self.tools[fn.__name__] = fn
            return fn

        return _decorator


class TestSpillStoreAndLoop(unittest.TestCase):
    def setUp(self):
        clear_spills()

    def tearDown(self):
        clear_spills()

    def test_register_and_resolve_same_cid(self):
        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = Path(tmp) / "cmd_logs"
            logs_dir.mkdir()
            log_file = logs_dir / "cmd_1.log"
            log_file.write_text("hello spill log\n", encoding="utf-8")

            handle = register_spill(log_file, "cid-alpha")
            self.assertRegex(handle, r"^spill:[0-9a-f]{6}$")
            self.assertEqual(resolve_spill(handle, "cid-alpha"), log_file.resolve())
            self.assertEqual(resolve_spill(handle.upper(), "cid-alpha"), log_file.resolve())

    def test_cross_cid_raises_permission_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = Path(tmp) / "cmd_logs"
            logs_dir.mkdir()
            log_file = logs_dir / "cmd_2.log"
            log_file.write_text("secret output\n", encoding="utf-8")

            handle = register_spill(log_file, "cid-owner")
            with self.assertRaises(PermissionError):
                resolve_spill(handle, "cid-other")
            with self.assertRaises(PermissionError):
                resolve_spill(handle, None)

    def test_unknown_malformed_and_outside_dir_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / "other_dir" / "cmd_3.log"
            outside.parent.mkdir()
            outside.write_text("outside\n", encoding="utf-8")

            with self.assertRaises(ValueError):
                register_spill(outside, "cid-a")

            self.assertIsNone(resolve_spill("spill:deadbe", "cid-a"))
            self.assertIsNone(resolve_spill("spill:../../etc/passwd", "cid-a"))
            self.assertIsNone(resolve_spill("spill:123", "cid-a"))
            self.assertIsNone(resolve_spill("spill:zzzzzz", "cid-a"))
            self.assertIsNone(resolve_spill("not-a-spill", "cid-a"))

    def test_symlink_escape_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = Path(tmp) / "cmd_logs"
            logs_dir.mkdir()
            outside = Path(tmp) / "secret.txt"
            outside.write_text("top secret", encoding="utf-8")
            link = logs_dir / "escape.log"
            try:
                os.symlink(outside, link)
            except (OSError, NotImplementedError):
                self.skipTest("Symlink creation requires elevated privileges on this host.")

            with self.assertRaises(ValueError):
                register_spill(link, "cid-a")

    def test_raw_log_job_command_result_and_read_file_pagination(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            logs_dir = state_dir / "cmd_logs"
            project_dir = root / "project"
            project_dir.mkdir()

            raw_log = RawLog(logs_dir, cid="cid-loop", project="demo")
            payload = "".join(f"line-{i:04d}: payload-data\n" for i in range(300))
            raw_log.write(payload)
            published = raw_log.finish(threshold=100)
            self.assertIsNotNone(published)
            self.assertIsNotNone(raw_log.handle)
            self.assertTrue(re.fullmatch(r"spill:[0-9a-f]{6}", raw_log.handle))
            expected_lines = len(Path(published).read_text(encoding="utf-8").splitlines())
            self.assertEqual(raw_log.lines, expected_lines)

            fake_proc = types.SimpleNamespace(returncode=0)
            job = Job(
                id="job-1",
                cid="cid-loop",
                project="demo",
                cwd=project_dir,
                proc=fake_proc,
                command="echo test",
                log=raw_log,
            )
            job.done.set()
            res = job.result(compact=False)
            self.assertEqual(res.full_log_path, published)
            self.assertEqual(res.full_log_lines, expected_lines)
            self.assertEqual(res.spill_handle, raw_log.handle)

            check_item = _format_check_item("echo test", res, compact=True)
            self.assertEqual(check_item.get("spill_handle"), raw_log.handle)

            mcp = _FakeMCP(cid="cid-loop")
            add_file_tools(mcp, project_dir, state_dir)
            read_file = mcp.tools["read_file"]

            page1 = read_file(path=raw_log.handle.upper(), offset=0, max_bytes=256)
            self.assertIn("=== STDOUT ===", page1["content"])
            self.assertIsNotNone(page1["next_offset"])
            self.assertEqual(page1["next_offset"], 256)

            page2 = read_file(path=raw_log.handle, offset=page1["next_offset"], max_bytes=512)
            self.assertTrue(len(page2["content"]) > 0)
            self.assertNotEqual(page1["content"], page2["content"])

            mcp._cid = "cid-intruder"
            with self.assertRaises(PermissionError):
                read_file(path=raw_log.handle, offset=0, max_bytes=256)

    def test_empty_cid_and_file_replacement_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            logs_dir = state_dir / "cmd_logs"
            logs_dir.mkdir(parents=True)
            project_dir = root / "project"
            project_dir.mkdir()
            log_file = logs_dir / "cmd_replace.log"
            log_file.write_text("original log\n", encoding="utf-8")

            with self.assertRaises(ValueError):
                register_spill(log_file, None, project="projA")
            with self.assertRaises(ValueError):
                register_spill(log_file, "   ", project="projA")

            raw_no_cid = RawLog(logs_dir, cid=None, project="projA")
            raw_no_cid.write("x" * 200)
            self.assertIsNotNone(raw_no_cid.finish(threshold=50))
            self.assertIsNone(raw_no_cid.handle)

            handle = register_spill(log_file, "cid-safe", project="projA")
            swapped = logs_dir / "cmd_swapped.tmp"
            swapped.write_text("swapped content\n", encoding="utf-8")
            os.replace(swapped, log_file)
            self.assertIsNone(resolve_spill(handle, "cid-safe"))

            mcp = _FakeMCP(cid="cid-safe")
            add_file_tools(mcp, project_dir, state_dir)
            with self.assertRaises(FileNotFoundError):
                mcp.tools["read_file"](path=handle, offset=0, max_bytes=128)
            with self.assertRaises(FileNotFoundError):
                _read_file_chunk(log_file, 0, 128, "utf8", expected_identity=(0, 0))

    def test_raw_log_lines_exact_with_cr_crlf_and_mixed_streams(self):
        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = Path(tmp) / "cmd_logs"
            raw_log = RawLog(logs_dir, cid="cid-lines", project="projA")
            raw_log.write("10%\r50%\r")
            raw_log.write("\n100%\r\nno-trailing-nl")
            raw_log.write("err-1\rerr-2\nerr-tail", stderr=True)
            published = raw_log.finish(threshold=10)
            self.assertIsNotNone(published)
            expected = len(Path(published).read_text(encoding="utf-8").splitlines())
            self.assertEqual(raw_log.lines, expected)

    def test_permission_scope_resolver_binds_spill_to_command_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs_dir = root / "cmd_logs"
            logs_dir.mkdir()
            log_file = logs_dir / "cmd_scope.log"
            log_file.write_text("scoped spill log\n", encoding="utf-8")
            handle_b = register_spill(log_file, "cid-scope", project="projB")
            handle_no_proj = register_spill(log_file, "cid-scope")

            def _select(proj=None, worktree=None, checkouts=None):
                name = proj or "projA"
                if name not in ("projA", "projB"):
                    raise ValueError(f"Unknown project: {name}")
                return (name, {}, root / name)

            projects = types.SimpleNamespace(
                config={
                    "projects": {
                        "projA": {"root": str(root / "projA")},
                        "projB": {"root": str(root / "projB")},
                    }
                },
                select=_select,
                checkouts=lambda r: set(),
                guard=lambda p: Path(p),
            )
            store = types.SimpleNamespace(directory=root)
            resolver = Resolver(projects, store, {})

            scope = resolver.resolve("cid-scope", "read_file", {"path": handle_b.upper()})
            self.assertEqual(scope.project, "projB")
            self.assertEqual(scope.permissions, ("read",))
            self.assertEqual(scope.targets, [str(log_file.resolve())])

            with self.assertRaises(PermissionError):
                resolver.resolve("cid-scope", "read_file", {"path": handle_no_proj})

            with self.assertRaises(PermissionError):
                resolver.resolve("cid-other", "read_file", {"path": handle_b})

            unknown_handle = next(
                f"spill:{i:06x}" for i in range(16) if f"spill:{i:06x}" not in {handle_b, handle_no_proj}
            )
            with self.assertRaises(FileNotFoundError):
                resolver.resolve("cid-scope", "read_file", {"path": unknown_handle})


async def _run_asgi(
    app,
    *,
    method: str = "GET",
    path: str = "/mcp",
    headers: list[tuple[bytes, bytes]] | None = None,
) -> tuple[int, list[tuple[bytes, bytes]], list[bytes]]:
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": headers or [],
    }
    status_code = 0
    resp_headers: list[tuple[bytes, bytes]] = []
    chunks: list[bytes] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        nonlocal status_code, resp_headers
        if message["type"] == "http.response.start":
            status_code = message["status"]
            resp_headers = list(message.get("headers") or [])
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    await app(scope, receive, send)
    return status_code, resp_headers, chunks


def _header_map(headers: list[tuple[bytes, bytes]]) -> dict[str, str]:
    return {k.decode("latin1").lower(): v.decode("latin1") for k, v in headers}


class TestNonSseGZipMiddleware(unittest.IsolatedAsyncioTestCase):
    async def test_large_json_compressed_and_decompressed(self):
        payload = json.dumps({"items": [{"id": i, "text": "hello world " * 5} for i in range(40)]}).encode("utf-8")
        self.assertGreaterEqual(len(payload), 1024)

        async def inner(scope, receive, send):
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(payload)).encode("ascii")),
                ],
            })
            await send({"type": "http.response.body", "body": payload, "more_body": False})

        app = NonSseGZipMiddleware(inner, min_bytes=1024)
        status, headers, chunks = await _run_asgi(
            app, headers=[(b"accept-encoding", b"deflate, gzip")]
        )
        hdrs = _header_map(headers)
        body = b"".join(chunks)

        self.assertEqual(status, 200)
        self.assertEqual(hdrs.get("content-encoding"), "gzip")
        self.assertEqual(int(hdrs["content-length"]), len(body))
        self.assertEqual(hdrs.get("vary"), "Accept-Encoding")
        self.assertLess(len(body), len(payload))
        self.assertEqual(gzip.decompress(body), payload)

    async def test_over_100kb_json_compressed_via_thread(self):
        payload = json.dumps({"data": "abcdefghij" * 12000}).encode("utf-8")
        self.assertGreater(len(payload), 100_000)

        async def inner(scope, receive, send):
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json")],
            })
            await send({"type": "http.response.body", "body": payload, "more_body": False})

        app = NonSseGZipMiddleware(inner)
        with mock.patch("gemini_bridge.gembridge_ext.gzip_middleware.asyncio.to_thread", wraps=asyncio.to_thread) as spy:
            status, headers, chunks = await _run_asgi(app, headers=[(b"accept-encoding", b"gzip")])
            spy.assert_awaited_once()
        hdrs = _header_map(headers)
        body = b"".join(chunks)

        self.assertEqual(status, 200)
        self.assertEqual(hdrs.get("content-encoding"), "gzip")
        self.assertEqual(gzip.decompress(body), payload)

    async def test_small_response_not_compressed(self):
        payload = b'{"ok":true}'

        async def inner(scope, receive, send):
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json")],
            })
            await send({"type": "http.response.body", "body": payload, "more_body": False})

        app = NonSseGZipMiddleware(inner, min_bytes=1024)
        status, headers, chunks = await _run_asgi(app, headers=[(b"accept-encoding", b"gzip")])
        hdrs = _header_map(headers)

        self.assertEqual(status, 200)
        self.assertNotIn("content-encoding", hdrs)
        self.assertEqual(b"".join(chunks), payload)

    async def test_sse_strict_passthrough_without_buffering(self):
        chunk1_received = asyncio.Event()
        received_chunks: list[bytes] = []
        resp_headers: list[tuple[bytes, bytes]] = []

        async def sse_app(scope, receive, send):
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream; charset=utf-8")],
            })
            await send({"type": "http.response.body", "body": b"data: chunk-1\n\n" * 100, "more_body": True})
            await asyncio.wait_for(chunk1_received.wait(), timeout=2.0)
            await send({"type": "http.response.body", "body": b"data: chunk-2\n\n", "more_body": False})

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            if message["type"] == "http.response.start":
                resp_headers.extend(message.get("headers") or [])
            elif message["type"] == "http.response.body":
                received_chunks.append(message.get("body", b""))
                if len(received_chunks) == 1:
                    chunk1_received.set()

        scope = {
            "type": "http",
            "method": "POST",
            "path": "/mcp",
            "headers": [(b"accept-encoding", b"gzip")],
        }
        app = NonSseGZipMiddleware(sse_app, min_bytes=16)
        await app(scope, receive, send)

        hdrs = _header_map(resp_headers)
        self.assertNotIn("content-encoding", hdrs)
        self.assertEqual(len(received_chunks), 2)
        self.assertTrue(received_chunks[0].startswith(b"data: chunk-1"))
        self.assertEqual(received_chunks[1], b"data: chunk-2\n\n")

    async def test_head_request_not_compressed(self):
        payload = b"x" * 2048

        async def inner(scope, receive, send):
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/plain")],
            })
            await send({"type": "http.response.body", "body": payload, "more_body": False})

        app = NonSseGZipMiddleware(inner, min_bytes=1024)
        status, headers, chunks = await _run_asgi(
            app, method="HEAD", headers=[(b"accept-encoding", b"gzip")]
        )
        hdrs = _header_map(headers)
        self.assertEqual(status, 200)
        self.assertNotIn("content-encoding", hdrs)
        self.assertEqual(b"".join(chunks), payload)

    async def test_gzip_q_zero_not_compressed(self):
        payload = b"y" * 2048

        async def inner(scope, receive, send):
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/plain")],
            })
            await send({"type": "http.response.body", "body": payload, "more_body": False})

        app = NonSseGZipMiddleware(inner, min_bytes=1024)
        for ae in (b"gzip;q=0", b"br, gzip; q=0.0"):
            _, headers, chunks = await _run_asgi(app, headers=[(b"accept-encoding", ae)])
            hdrs = _header_map(headers)
            self.assertNotIn("content-encoding", hdrs)
            self.assertEqual(hdrs.get("vary"), "Accept-Encoding")
            self.assertEqual(b"".join(chunks), payload)

    async def test_existing_content_encoding_passthrough(self):
        payload = b"z" * 2048

        async def inner(scope, receive, send):
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-encoding", b"br"),
                ],
            })
            await send({"type": "http.response.body", "body": payload, "more_body": False})

        app = NonSseGZipMiddleware(inner, min_bytes=1024)
        _, headers, chunks = await _run_asgi(app, headers=[(b"accept-encoding", b"gzip")])
        hdrs = _header_map(headers)
        self.assertEqual(hdrs.get("content-encoding"), "br")
        self.assertEqual(b"".join(chunks), payload)

    async def test_vary_header_merged_without_overwrite_or_duplicate(self):
        payload = b"v" * 2048

        async def inner_origin(scope, receive, send):
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"text/plain"),
                    (b"vary", b"Origin"),
                ],
            })
            await send({"type": "http.response.body", "body": payload, "more_body": False})

        app1 = NonSseGZipMiddleware(inner_origin, min_bytes=1024)
        _, headers1, _ = await _run_asgi(app1, headers=[(b"accept-encoding", b"gzip")])
        self.assertEqual(_header_map(headers1).get("vary"), "Origin, Accept-Encoding")

        async def inner_dup(scope, receive, send):
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"text/plain"),
                    (b"vary", b"Origin, Accept-Encoding"),
                ],
            })
            await send({"type": "http.response.body", "body": payload, "more_body": False})

        app2 = NonSseGZipMiddleware(inner_dup, min_bytes=1024)
        _, headers2, _ = await _run_asgi(app2, headers=[(b"accept-encoding", b"gzip")])
        self.assertEqual(_header_map(headers2).get("vary"), "Origin, Accept-Encoding")

        async def inner_star(scope, receive, send):
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"text/plain"),
                    (b"vary", b"*"),
                ],
            })
            await send({"type": "http.response.body", "body": payload, "more_body": False})

        app3 = NonSseGZipMiddleware(inner_star, min_bytes=1024)
        _, headers3, _ = await _run_asgi(app3, headers=[(b"accept-encoding", b"gzip")])
        self.assertEqual(_header_map(headers3).get("vary"), "*")

    async def test_attachment_and_max_bytes_overflow_passthrough(self):
        chunk1_sent = asyncio.Event()
        received: list[bytes] = []

        async def attachment_app(scope, receive, send):
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"text/plain"),
                    (b"content-disposition", b'attachment; filename="big.txt"'),
                ],
            })
            await send({"type": "http.response.body", "body": b"A" * 2048, "more_body": True})
            await asyncio.wait_for(chunk1_sent.wait(), timeout=2.0)
            await send({"type": "http.response.body", "body": b"B" * 2048, "more_body": False})

        async def send_attach(message):
            if message["type"] == "http.response.body":
                received.append(message.get("body", b""))
                if len(received) == 1:
                    chunk1_sent.set()

        scope = {"type": "http", "method": "GET", "path": "/download/x", "headers": [(b"accept-encoding", b"gzip")]}
        await NonSseGZipMiddleware(attachment_app, min_bytes=16)(scope, lambda: None, send_attach)
        self.assertEqual(len(received), 2)

        async def overflow_app(scope, receive, send):
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/plain")],
            })
            await send({"type": "http.response.body", "body": b"1" * 1500, "more_body": True})
            await send({"type": "http.response.body", "body": b"2" * 1500, "more_body": True})
            await send({"type": "http.response.body", "body": b"3" * 500, "more_body": False})

        app_cap = NonSseGZipMiddleware(overflow_app, min_bytes=16, max_bytes=2000)
        status, headers, chunks = await _run_asgi(app_cap, headers=[(b"accept-encoding", b"gzip")])
        hdrs = _header_map(headers)
        self.assertEqual(status, 200)
        self.assertNotIn("content-encoding", hdrs)
        self.assertEqual(hdrs.get("vary"), "Accept-Encoding")
        self.assertEqual(chunks, [b"1" * 1500, b"2" * 1500, b"3" * 500])

        oversized = b"X" * 8192

        async def single_oversized_chunk_app(scope, receive, send):
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/plain")],
            })
            await send({"type": "http.response.body", "body": b"H" * 100, "more_body": True})
            await send({"type": "http.response.body", "body": oversized, "more_body": False})

        _, big_headers, big_chunks = await _run_asgi(
            NonSseGZipMiddleware(single_oversized_chunk_app, min_bytes=16, max_bytes=1024),
            headers=[(b"accept-encoding", b"gzip")],
        )
        self.assertNotIn("content-encoding", _header_map(big_headers))
        self.assertEqual(big_chunks, [b"H" * 100, oversized])

    async def test_etag_weakened_accept_ranges_stripped_and_206_bypassed(self):
        payload = b"e" * 2048

        async def etag_app(scope, receive, send):
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"text/plain"),
                    (b"etag", b'"abc123"'),
                    (b"accept-ranges", b"bytes"),
                ],
            })
            await send({"type": "http.response.body", "body": payload, "more_body": False})

        _, headers, chunks = await _run_asgi(
            NonSseGZipMiddleware(etag_app, min_bytes=1024),
            headers=[(b"accept-encoding", b"gzip")],
        )
        hdrs = _header_map(headers)
        self.assertEqual(hdrs.get("content-encoding"), "gzip")
        self.assertEqual(hdrs.get("etag"), 'W/"abc123"')
        self.assertNotIn("accept-ranges", hdrs)
        self.assertEqual(gzip.decompress(b"".join(chunks)), payload)

        async def range_app(scope, receive, send):
            await send({
                "type": "http.response.start",
                "status": 206,
                "headers": [
                    (b"content-type", b"text/plain"),
                    (b"content-range", b"bytes 0-2047/4096"),
                ],
            })
            await send({"type": "http.response.body", "body": payload, "more_body": False})

        status, r_headers, r_chunks = await _run_asgi(
            NonSseGZipMiddleware(range_app, min_bytes=1024),
            headers=[(b"accept-encoding", b"gzip")],
        )
        r_hdrs = _header_map(r_headers)
        self.assertEqual(status, 206)
        self.assertNotIn("content-encoding", r_hdrs)
        self.assertEqual(b"".join(r_chunks), payload)


if __name__ == "__main__":
    unittest.main()
