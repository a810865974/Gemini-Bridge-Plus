"""Host chat media, attachments, and catch-up eligibility."""
from __future__ import annotations

import asyncio
import base64
from collections import deque
from contextlib import closing
import http.client
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from gemini_bridge.desktop_ui import LocalStaticAssetServer
from gemini_bridge.gembridge_ext import chat_sync_scheduler, host_chat_media, host_chat_sync, hub_chat_ops, hub_hud_ops
from gemini_bridge.gembridge_ext.chat_transcripts import (
    _sanitize_media_items,
    list_turns_for_card,
    save_chat_file_bytes,
    save_chat_media_bytes,
    upsert_turns,
)
from gemini_bridge.gembridge_ext.multi_engine.config import save_multi_engine_config


class HostChatMediaTests(unittest.TestCase):
    def test_chat_file_storage_and_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for ext in "html md txt json csv css svg pdf docx xlsx pptx py js ts".split():
                path = save_chat_file_bytes(root, b"abc", ext)
                self.assertEqual(path, f"chat_media/900150983cd24fb0d6963f7d28e17f72.{ext}")
                self.assertEqual((root / path).read_bytes(), b"abc")
                item = dict(role="assistant", kind="file", path=path, alt=f"demo.{ext}", ext=ext)
                self.assertEqual(_sanitize_media_items([item, dict(item, path="../" + path)]), [item])
            for ext in ("exe", "ps1", "bat", "cmd", "vbs", "msi"):
                with self.assertRaises(ValueError):
                    save_chat_file_bytes(root, b"abc", ext)
            for data in (b"", b"x" * 10_000_001):
                with self.assertRaises(ValueError):
                    save_chat_file_bytes(root, data, "txt")

    def test_open_chat_file_windows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            paths = {ext: save_chat_file_bytes(root, b"demo", ext) for ext in ("html", "pdf", "js")}
            with (
                patch.object(hub_chat_ops.sys, "platform", "win32"),
                patch.object(hub_chat_ops.os, "startfile", create=True) as start,
                patch.object(hub_chat_ops.webbrowser, "open") as browse,
                patch.object(hub_chat_ops.subprocess, "Popen") as reveal,
            ):
                for path in paths.values():
                    self.assertTrue(hub_chat_ops.open_chat_file({"path": path}, root)["ok"])
                for path in ("../" + paths["js"], paths["js"] + ".exe", paths["js"][:-2] + "ts"):
                    self.assertFalse(hub_chat_ops.open_chat_file({"path": path}, root)["ok"])
                browse.assert_called_once_with((root / paths["html"]).as_uri())
                start.assert_called_once_with(str(root / paths["pdf"]))
                reveal.assert_called_once_with(["explorer", f"/select,{root / paths['js']}"])

    def test_canvas_capture_preserves_images_and_turn(self) -> None:
        async def capture(root):
            image = {"role": "user", "path": "chat_media/" + "b" * 32 + ".png"}
            turns = [{"media": [image]}, {}]
            sess = AsyncMock()
            encoded = base64.b64encode(b"<!DOCTYPE html>").decode()
            sess.eval.return_value = [{"index": 0, "name": "", "data": encoded}]
            await host_chat_media.materialize_canvas_files(sess, root, turns, asyncio.get_running_loop().time() + 5)
            self.assertEqual(turns[0]["media"][0], image)
            file = turns[0]["media"][1]
            self.assertEqual((file["kind"], file["alt"], file["ext"]), ("file", "Canvas.html", "html"))
            self.assertEqual((root / file["path"]).read_bytes(), b"<!DOCTYPE html>")
            self.assertNotIn("media", turns[1])

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(capture(Path(tmp)))

    def test_recent_chat_catch_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            with closing(sqlite3.connect(base / "control.sqlite3")) as db:
                db.executescript("""
                    CREATE TABLE activity(seq INTEGER, chat_id TEXT, turn_id TEXT);
                    CREATE TABLE active_tool_calls(turn_id TEXT);
                    INSERT INTO active_tool_calls VALUES ('12');
                    INSERT INTO activity VALUES (13, 'b', '13'), (14, 'a', '1');
                """)
                db.executemany("INSERT INTO activity VALUES (?, 'a', ?)", [(i, str(i)) for i in range(1, 13)])
                db.commit()
            upsert_turns(base, chat_id="a", turns=[{"task_group_id": "ops_11", "user_text": "saved"}])

            def eligible():
                cards = [{"id": f"ops_{i}", "chatId": "b" if i == 13 else "a"} for i in (1, 2, 11, 12, 13)]
                hub_chat_ops._annotate_chat_catch_up(base, cards)
                for card in cards:
                    state = hub_chat_ops._detail_chat_payload(base, card)["chatSyncState"]
                    self.assertEqual(state["canCatchUp"], bool(card.get("chatCanCatchUp")))
                return [card["id"] for card in cards if card.get("chatCanCatchUp")]

            self.assertEqual(eligible(), ["ops_2", "ops_13"])
            with patch.object(chat_sync_scheduler, "_wake") as trigger:
                req = {"groupId": "ops_2", "chatId": "a", "chatOnly": True}
                hub_hud_ops.read_ops("ops.detail", dict(req, loadOlder=True), base)
                trigger.assert_not_called()
                result = hub_hud_ops.read_ops("ops.detail", dict(req, catchUp=True), base)
                trigger.assert_called_once_with(base.resolve())
                self.assertEqual(result["chatSyncState"]["status"], "queued")
                self.assertEqual(eligible(), ["ops_13"])
            save_multi_engine_config(base, {"hostChatSyncEnabled": False})
            self.assertEqual(eligible(), [])

    def test_initial_batch_without_scrolling(self):
        with tempfile.TemporaryDirectory() as tmp:
            sess = AsyncMock()
            turns = [
                {"rid": f"{i + 1:016x}", "user_text": str(i), "assistant_text": "answer", "turn_status": "settled"}
                for i in range(9)
            ]
            sess.eval.return_value = {"url": "https://gemini.google.com/app/livechat123", "hydrated": True, "turns": turns}

            async def collect():
                return await host_chat_sync._collect_turns_from_tab(
                    sess, Path(tmp), set(), "livechat123", asyncio.get_running_loop().time() + 15,
                )

            self.assertEqual(asyncio.run(collect()), (turns, "", False))
            sess.eval.assert_awaited_once()

    def test_chat_media_dedup_and_static_server_security(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            img_bytes = b"RIFF\x00\x00\x00\x00WEBPfake-image-payload"
            rel1 = save_chat_media_bytes(state_dir, img_bytes, ext="WEBP")
            rel2 = save_chat_media_bytes(state_dir, img_bytes, ext=".webp")
            self.assertEqual(rel1, rel2)
            self.assertRegex(rel1, r"^chat_media/[0-9a-f]{32}\.webp$")
            self.assertEqual(len(list((state_dir / "chat_media").iterdir())), 1)
            with self.assertRaises(ValueError):
                save_chat_media_bytes(state_dir, b"", ext="webp")
            with self.assertRaises(ValueError):
                save_chat_media_bytes(state_dir, img_bytes, ext="svg")

            upsert_turns(state_dir, chat_id="c_mig", task_group_id="ops_m", turns=[{"user_text": "first"}])
            upsert_turns(
                state_dir,
                chat_id="c_mig",
                chat_title="旧表",
                task_group_id="ops_m",
                turns=[
                    {
                        "user_text": "看这张图",
                        "assistant_text": "好的",
                        "media": [
                            {"role": "user", "path": rel1, "alt": "截图", "width": 640, "height": 480},
                            {"role": "assistant", "path": "../secret.webp", "alt": "bad"},
                            {"role": "system", "path": rel1, "alt": "bad-role"},
                        ],
                    }
                ],
            )
            rows = list_turns_for_card(state_dir, task_group_id="ops_m", chat_id="c_mig")
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["media"], [])
            self.assertEqual(len(rows[1]["media"]), 1)
            self.assertEqual(rows[1]["media"][0]["path"], rel1)
            self.assertEqual(rows[1]["media"][0]["role"], "user")

            # Verify LocalStaticAssetServer serves valid chat_media and rejects traversal/invalid names.
            ui_dir = state_dir / "ui"
            ui_dir.mkdir()
            (ui_dir / "index.html").write_text("ok", encoding="utf-8")
            (state_dir / "secret.txt").write_text("top-secret", encoding="utf-8")
            server = LocalStaticAssetServer(ui_dir, media_dir=state_dir / "chat_media")
            server.start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3.0)
                try:
                    conn.request("GET", f"/{rel1}")
                    resp = conn.getresponse()
                    body = resp.read()
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(body, img_bytes)
                    self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
                    self.assertEqual(resp.getheader("Content-type"), "image/webp")

                    for bad_path in (
                        "/chat_media/../secret.txt",
                        "/chat_media/invalid.webp",
                        f"/{rel1.replace('.webp', '.svg')}",
                    ):
                        conn.request("GET", bad_path)
                        bad_resp = conn.getresponse()
                        bad_resp.read()
                        self.assertIn(bad_resp.status, (403, 404))
                finally:
                    conn.close()
            finally:
                server.stop()

    def test_host_chat_media_cdp_cookie_download_and_security_filters(self) -> None:
        png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRfake-png"
        webp_bytes = b"RIFF\x12\x00\x00\x00WEBPfake-webp"
        seen_cookie_urls: list[str] = []
        seen_redirects = []
        seen_headers: dict[str, dict[str, str]] = {}

        class _FakeSess:
            async def send(self, method: str, params: dict | None = None, *, timeout: float = 2.0) -> dict:
                if method == "Network.getCookies":
                    url = str((params or {}).get("urls", [""])[0])
                    seen_cookie_urls.append(url)
                    return {"cookies": [{"name": "SID", "value": "tok123"}, {"name": "HSID", "value": "h456"}]}
                return {}

            async def eval(self, expr: str, *, await_promise: bool = False, timeout: float = 2.0) -> None:
                return None

        class _FakeResp:
            def __init__(self, status_code: int, content: bytes, content_type: str) -> None:
                self.status_code = status_code
                self.content = content
                self.headers = {"content-type": content_type}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def aiter_bytes(self, **kwargs):
                yield self.content
                if len(self.content) > 2_000_000:
                    raise AssertionError("oversized response must stop immediately")

        class _FakeClient:
            def __init__(self, *args, **kwargs) -> None:
                seen_redirects.append(kwargs["follow_redirects"])

            async def __aenter__(self) -> _FakeClient:
                return self

            async def __aexit__(self, exc_type, exc, tb) -> None:
                return None

            def stream(self, method, url: str, headers: dict[str, str] | None = None) -> _FakeResp:
                seen_headers[url] = dict(headers or {})
                if url.endswith("/redirect"):
                    return _FakeResp(302, png_bytes, "image/png")
                if url.endswith("/oversize"):
                    return _FakeResp(200, png_bytes + bytes(2_000_000), "image/png")
                if url.endswith("/fake"):
                    return _FakeResp(200, b"not png", "image/png")
                if url.endswith("/shot.png"):
                    return _FakeResp(200, png_bytes, "image/png")
                if url.endswith("/gen.webp"):
                    return _FakeResp(200, webp_bytes, "application/octet-stream")
                return _FakeResp(200, b"<html>login</html>", "text/html")

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            turns = [
                {
                    "user_text": "看图",
                    "assistant_text": "生成了",
                    "raw_media": [
                        {"role": "user", "src": "https://lh3.googleusercontent.com/shot.png", "alt": "截图"},
                        {"role": "assistant", "src": "https://lh3.googleusercontent.com/gen.webp", "alt": "生成图"},
                        {"role": "assistant", "src": "https://lh3.googleusercontent.com/login", "alt": "非图片"},
                        {"role": "user", "src": "https://evil.example/ssrf.png", "alt": "非法域"},
                    ],
                }
            ]

            async def _run() -> None:
                deadline = asyncio.get_running_loop().time() + 10.0
                with patch.object(host_chat_media.httpx, "AsyncClient", _FakeClient):
                    for path in ("redirect", "oversize", "fake"):
                        url = "https://lh3.googleusercontent.com/" + path
                        self.assertIsNone(await host_chat_media._fetch_https_image(_FakeSess(), url, 1))
                    await host_chat_media.materialize_turn_media(_FakeSess(), state_dir, turns, deadline)

            asyncio.run(_run())
            self.assertEqual(seen_redirects, [False] * 6)
            self.assertNotIn("raw_media", turns[0])
            media = turns[0].get("media") or []
            self.assertEqual(len(media), 2)
            self.assertEqual(media[0]["role"], "user")
            self.assertRegex(media[0]["path"], r"^chat_media/[0-9a-f]{32}\.png$")
            self.assertEqual((state_dir / media[0]["path"]).read_bytes(), png_bytes)
            self.assertEqual(media[1]["role"], "assistant")
            self.assertRegex(media[1]["path"], r"^chat_media/[0-9a-f]{32}\.webp$")
            self.assertEqual((state_dir / media[1]["path"]).read_bytes(), webp_bytes)
            self.assertNotIn("https://evil.example/ssrf.png", seen_cookie_urls)
            self.assertNotIn("https://evil.example/ssrf.png", seen_headers)
            self.assertEqual(
                seen_headers["https://lh3.googleusercontent.com/shot.png"].get("Cookie"),
                "SID=tok123; HSID=h456",
            )
            self.assertEqual(
                seen_headers["https://lh3.googleusercontent.com/shot.png"].get("Referer"),
                "https://gemini.google.com/",
            )

    def test_live_tab_fast_path_and_anchor_miss_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            save_multi_engine_config(
                state_dir,
                {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True, "geminiWeb2Port": 9223},
            )
            chat_id = "livechat123"
            chat_url = f"https://gemini.google.com/u/0/app/{chat_id}"
            upsert_turns(
                state_dir,
                chat_id=chat_id,
                turns=[{"user_text": "@ArcPilot q1", "assistant_text": "a1"}],
            )
            created_calls: list[str] = []
            closed_calls: list[str] = []

            class _LiveSess:
                def __init__(self, ws_url: str) -> None:
                    self.ws_url = ws_url
                    self.evals = 0

                async def connect(self, timeout: float = 2.0) -> None:
                    return None

                async def eval(self, expr: str, timeout: float = 2.0):
                    self.evals += 1
                    return {
                        "url": chat_url,
                        "generating": False,
                        "title": "Live Chat",
                        "turns": [
                            {"user_text": "ArcPilot q1", "assistant_text": "a1", "raw_media": []},
                            {"user_text": "@ArcPilot q2", "assistant_text": "a2", "raw_media": []},
                        ],
                    }

                async def close(self) -> None:
                    return None

            async def _fake_targets(port: int, timeout: float = 2.0):
                return [{"type": "page", "url": chat_url, "webSocketDebuggerUrl": "ws://127.0.0.1:9223/page/live"}]

            async def _fake_create(url: str, **kwargs):
                created_calls.append(url)
                return {"id": "bg_1", "webSocketDebuggerUrl": "ws://127.0.0.1:9223/page/bg"}

            async def _fake_close(tab_id: str, **kwargs):
                closed_calls.append(tab_id)

            with (
                patch.object(host_chat_sync, "_trigger_chat_summary_async"),
                patch.object(host_chat_sync, "materialize_canvas_files", new_callable=AsyncMock) as canvas,
                patch.object(host_chat_sync, "list_targets", side_effect=_fake_targets),
                patch.object(host_chat_sync, "CdpSession", _LiveSess),
                patch.object(host_chat_sync, "create_tab", side_effect=_fake_create),
                patch.object(host_chat_sync, "close_tab", side_effect=_fake_close),
            ):
                res = asyncio.run(host_chat_sync.sync_host_chat_once(state_dir, chat_id=chat_id))
            self.assertTrue(res["ok"])
            self.assertEqual(res["inserted"], 1)
            canvas.assert_not_awaited()
            self.assertEqual(created_calls, [])
            self.assertEqual(closed_calls, [])

    def test_high_res_media_candidates_upgrade_and_fallback(self):
        cands = host_chat_media._high_res_media_candidates(
            "https://lh3.googleusercontent.com/gg-dl/abc123=w512-h384-rj?alr=yes"
        )
        self.assertEqual(
            cands,
            [
                "https://lh3.googleusercontent.com/gg-dl/abc123=s0?alr=yes",
                "https://lh3.googleusercontent.com/gg-dl/abc123=s2048?alr=yes",
                "https://lh3.googleusercontent.com/gg-dl/abc123=w512-h384-rj?alr=yes",
            ],
        )
        self.assertEqual(
            host_chat_media._high_res_media_candidates("https://lh3.googleusercontent.com/gg-dl/abc123=s0"),
            ["https://lh3.googleusercontent.com/gg-dl/abc123=s0"],
        )
        self.assertEqual(
            host_chat_media._high_res_media_candidates("https://gemini.google.com/foo=s512"),
            ["https://gemini.google.com/foo=s512"],
        )
        self.assertEqual(
            host_chat_media._high_res_media_candidates("https://lh3.google.com/gg/AATV_token"),
            [
                "https://lh3.google.com/gg/AATV_token=s0",
                "https://lh3.google.com/gg/AATV_token=s2048",
                "https://lh3.google.com/gg/AATV_token",
            ],
        )
        self.assertEqual(
            host_chat_media._high_res_media_candidates("https://lh3.google.com/gg-dl/AATV_token"),
            [
                "https://lh3.google.com/gg-dl/AATV_token=s0",
                "https://lh3.google.com/gg-dl/AATV_token=s2048",
                "https://lh3.google.com/gg-dl/AATV_token",
            ],
        )
        self.assertEqual(
            host_chat_media._high_res_media_candidates("https://lh3.google.com/gg/"),
            ["https://lh3.google.com/gg/"],
        )
        self.assertEqual(
            host_chat_media._high_res_media_candidates("https://lh3.google.com/gg/AATV_token/"),
            ["https://lh3.google.com/gg/AATV_token/"],
        )
        self.assertEqual(
            host_chat_media._high_res_media_candidates("https://lh3.google.com/gg/AATV_token=rj"),
            ["https://lh3.google.com/gg/AATV_token=rj"],
        )

    def test_late_canvas_merges_with_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = dict(role="user", path="chat_media/" + "a" * 32 + ".png", alt="first")
            canvas = dict(role="assistant", kind="file", path=save_chat_file_bytes(root, b"demo", "html"),
                          alt="Canvas.html", ext="html")
            turn = dict(user_text="question", task_group_id="ops_1")
            for media in ([image], [canvas, dict(image, alt="duplicate")], [canvas]):
                upsert_turns(root, chat_id="c", turns=[dict(turn, media=media)])
            row, = list_turns_for_card(root, task_group_id="ops_1", chat_id="c")
            self.assertEqual(row["media"], [image, canvas])

    def test_high_res_failure_uses_remaining_budget(self):
        src = "https://lh3.googleusercontent.com/image=s512"
        result = (b"image", "png")
        once = AsyncMock(side_effect=[OSError("network"), None, result])
        with (
            patch.object(host_chat_media.httpx, "AsyncClient", return_value=AsyncMock()),
            patch.object(host_chat_media, "_fetch_https_image_once", once),
        ):
            self.assertEqual(asyncio.run(host_chat_media._fetch_https_image(AsyncMock(), src, 3)), result)
        calls = once.await_args_list
        self.assertEqual([c.args[2] for c in calls], host_chat_media._high_res_media_candidates(src))
        self.assertTrue(0 < calls[2].args[3] <= calls[1].args[3] <= calls[0].args[3] <= 3)

    def test_background_capture_shares_sync_deadline(self):
        async def sync(root, seconds):
            start = asyncio.get_running_loop().time()
            result = await host_chat_sync._sync_host_chat_impl(
                root, port=9223, task_group_id="ops_1", timeout_s=seconds,
            )
            self.assertTrue(result["ok"])
            return start + seconds

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(host_chat_sync, "_resolve_target_chat", return_value=("c", "url", "title")),
            patch.object(host_chat_sync, "_try_collect_live_tab", return_value=None),
            patch.object(host_chat_sync, "create_tab", return_value={"id": "1", "webSocketDebuggerUrl": "ws"}),
            patch.object(host_chat_sync, "CdpSession", return_value=AsyncMock()),
            patch.object(host_chat_sync, "close_tab", new_callable=AsyncMock),
            patch.object(host_chat_sync, "_collect_turns_from_tab",
                         return_value=([{"user_text": "q", "has_canvas": True, "raw_media": [
                             {"role": "assistant", "src": "blob:picture"},
                         ]}], "", False)),
            patch.object(host_chat_sync, "_trigger_chat_summary_async"),
            patch.object(host_chat_sync, "materialize_turn_media", new_callable=AsyncMock) as images,
            patch.object(host_chat_sync, "materialize_canvas_files", new_callable=AsyncMock) as canvas,
        ):
            asyncio.run(sync(Path(tmp), 0.5))
            images.assert_not_awaited()
            canvas.assert_not_awaited()
            end = asyncio.run(sync(Path(tmp), 4))
            images.assert_awaited_once()
            canvas.assert_awaited_once()
            self.assertAlmostEqual(images.await_args.args[-1], end - 1.6, delta=0.2)
            self.assertAlmostEqual(canvas.await_args.args[-1], end, delta=0.1)

    def test_summary_queue_deduplicates_and_bounds_batches(self):
        root = Path("state")
        queue = deque(maxlen=3)
        with (
            patch.object(host_chat_sync, "_SUMMARY_QUEUE", queue),
            patch.object(host_chat_sync.threading, "Thread") as thread,
            patch.object(host_chat_sync, "_summarize_inserted_turns", new_callable=AsyncMock) as summarize,
        ):
            for ids in ([1, 1], [1], [1, 2], [3], [4, 5]):
                host_chat_sync._trigger_chat_summary_async(root, ids)
            thread.assert_called_once()
            thread.return_value.start.assert_called_once()
            thread.call_args.kwargs["target"]()
            self.assertEqual([c.args for c in summarize.await_args_list], [(root, [1]), (root, [2, 3]), (root, [4, 5])])
            self.assertFalse(queue)
