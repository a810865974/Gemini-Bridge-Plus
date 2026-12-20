"""Unit tests for Copilot Web same-origin blob download extraction."""
from __future__ import annotations

import asyncio
import base64
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gemini_bridge.gembridge_ext.copilot_web.downloads import (
    extract_copilot_blob_downloads,
    format_downloaded_files_note,
    sanitize_download_filename,
    summarize_downloaded_files,
)
from gemini_bridge.gembridge_ext.copilot_web.driver import CopilotWebResult
from gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner import _format_result


class TestCopilotDownloads(unittest.TestCase):
    def test_sanitize_download_filename(self) -> None:
        self.assertEqual(sanitize_download_filename("下载 arcpilot_probe.txt"), "arcpilot_probe.txt")
        self.assertEqual(sanitize_download_filename("Download fix.patch"), "fix.patch")
        self.assertEqual(sanitize_download_filename("../../evil:name?.txt"), "evil_name_.txt")
        self.assertEqual(sanitize_download_filename("CON.txt"), "_CON.txt")
        self.assertEqual(sanitize_download_filename("   "), "attachment.bin")

    def test_extract_text_binary_oversized_and_collision(self) -> None:
        patch_bytes = b"--- a/foo.py\n+++ b/foo.py\n"
        bin_bytes = b"\x89PNG\r\n\x1a\n\x00\x01"
        cdp = AsyncMock()
        cdp.eval = AsyncMock(return_value=[
            {
                "ok": True,
                "name": "下载 demo.patch",
                "contentType": "application/octet-stream",
                "size": len(patch_bytes),
                "b64": base64.b64encode(patch_bytes).decode("ascii"),
            },
            {
                "ok": True,
                "name": "demo.patch",
                "contentType": "text/plain",
                "size": len(patch_bytes),
                "b64": base64.b64encode(patch_bytes).decode("ascii"),
            },
            {
                "ok": True,
                "name": "shot.png",
                "contentType": "image/png",
                "size": len(bin_bytes),
                "b64": base64.b64encode(bin_bytes).decode("ascii"),
            },
            {
                "ok": False,
                "name": "huge.zip",
                "skipped": "too_large",
                "size": 50_000_000,
            },
            {
                "ok": True,
                "name": "corrupt.txt",
                "size": 4,
                "b64": "!!!not-base64!!!",
            },
        ])
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            items = asyncio.run(extract_copilot_blob_downloads(cdp, dest_dir=dest))
            self.assertEqual(len(items), 4)
            self.assertEqual(items[0]["name"], "demo.patch")
            self.assertEqual(items[0]["inlineText"], patch_bytes.decode("utf-8"))
            self.assertEqual(Path(items[0]["path"]).read_bytes(), patch_bytes)
            self.assertEqual(items[1]["name"], "demo_1.patch")
            self.assertEqual(items[2]["name"], "shot.png")
            self.assertNotIn("inlineText", items[2])
            self.assertEqual(items[3]["skipped"], "too_large")
            self.assertEqual(items[3]["path"], "")

            note = format_downloaded_files_note(items)
            self.assertIn("[Copilot 下载附件]", note)
            self.assertIn("```diff", note)
            self.assertIn("huge.zip（已跳过：too_large", note)

            meta = summarize_downloaded_files(items)
            self.assertEqual(len(meta), 4)
            self.assertTrue(all("inlineText" not in m for m in meta))

    def test_extract_empty_creates_no_directory(self) -> None:
        cdp = AsyncMock()
        cdp.eval = AsyncMock(return_value=[])
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "should_not_exist"
            items = asyncio.run(extract_copilot_blob_downloads(cdp, dest_dir=dest))
            self.assertEqual(items, [])
            self.assertFalse(dest.exists())

    def test_runner_format_result_includes_downloaded_files(self) -> None:
        res = CopilotWebResult(
            status="ok",
            text="已生成补丁",
            tab_id="tab-1",
            downloaded_files=[
                {
                    "name": "arcpilot_probe.txt",
                    "path": "C:/tmp/arcpilot_probe.txt",
                    "size": 26,
                    "contentType": "application/octet-stream",
                    "inlineText": "arcpilot-download-probe-ok",
                }
            ],
        )
        out = _format_result(res, 9222, "probe")
        self.assertIn("arcpilot-download-probe-ok", out["assistantText"])
        self.assertIn("[Copilot 下载附件]", out["assistantText"])
        self.assertEqual(len(out["copilotWebMeta"]["downloadedFiles"]), 1)
        self.assertNotIn("inlineText", out["copilotWebMeta"]["downloadedFiles"][0])


if __name__ == "__main__":
    unittest.main()
