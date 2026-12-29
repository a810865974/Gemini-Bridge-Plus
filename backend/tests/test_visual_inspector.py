"""Unit tests for visual_inspector (inspect_visual) powered by the configured Flash VLM."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw
import pymupdf

from gemini_bridge.gembridge_ext import visual_inspector
from gemini_bridge.gembridge_ext.hub_mcp_tools import _register_core_tools


class VisualInspectorTests(unittest.TestCase):
    def test_inspect_visual_pdf_crop_grid_and_download_ticket(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            state = Path(tmp) / "state"
            cache = (state / "pdf_visual_cache").resolve()
            root.mkdir()
            state.mkdir()

            pdf_path = root / "manual.pdf"
            doc = pymupdf.open()
            p1 = doc.new_page(width=595, height=842)
            p1.insert_text((72, 100), "AKZ329-T PRESSURE 1.6 MPa", fontsize=18)
            doc.save(str(pdf_path))
            doc.close()

            captured_calls: list[dict] = []

            def fake_call(cfg, *, jpeg_bytes, question, max_tokens=2048, state_dir=None):
                captured_calls.append({"model": cfg["model"], "bytes": len(jpeg_bytes), "question": question})
                return "P1=1.6 MPa", {"total_tokens": 120}, 420

            tickets: list[tuple[str, int, int]] = []

            def fake_ticket(p: str, ttl: int, *, max_uses: int = 1) -> str:
                tickets.append((p, ttl, max_uses))
                return "tok_vis_1"

            fake_cfg = {"baseUrl": "https://vlm.example/v1", "model": "Qwen3.8-Flash", "apiKey": "k", "timeoutSeconds": 30}
            with patch.object(visual_inspector.ai_reviewer, "is_flash_model_ready", return_value=(True, fake_cfg, "")), \
                 patch.object(visual_inspector, "_call_flash_vlm", side_effect=fake_call):
                res = visual_inspector.inspect_visual_impl(
                    "manual.pdf",
                    "读取压力数值",
                    project_root=root,
                    state_dir=state,
                    blocked_roots=(state.resolve(),),
                    page=1,
                    crop_box=[0.0, 0.0, 0.8, 0.3],
                    dpi=300,
                    grid_overlay=True,
                    cache_dir=cache,
                    issuer="https://bridge.example",
                    create_download_ticket=fake_ticket,
                )

            self.assertTrue(res["ok"])
            self.assertEqual(res["doc_type"], "pdf")
            self.assertEqual(res["page"], 1)
            self.assertEqual(res["total_pages"], 1)
            self.assertEqual(res["dpi"], 300)
            self.assertEqual(res["crop_box"], [0.0, 0.0, 0.8, 0.3])
            self.assertTrue(res["grid_overlay"])
            self.assertEqual(res["answer"], "P1=1.6 MPa")
            self.assertEqual(res["model"], "Qwen3.8-Flash")
            self.assertEqual(res["max_uses"], 3)
            self.assertTrue(res["download_url"].startswith("https://bridge.example/download/tok_vis_1"))
            self.assertEqual(len(tickets), 1)
            self.assertTrue(Path(tickets[0][0]).is_file())
            self.assertEqual(Path(tickets[0][0]).parent, cache)
            self.assertGreater(captured_calls[0]["bytes"], 500)

    def test_inspect_visual_image_crop_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            state = Path(tmp) / "state"
            root.mkdir()
            state.mkdir()

            img_path = root / "panel.png"
            im = Image.new("RGB", (400, 200), (255, 255, 255))
            ImageDraw.Draw(im).rectangle([20, 20, 380, 180], outline=(0, 0, 0), width=4)
            im.save(img_path)

            fake_cfg = {"baseUrl": "https://vlm.example/v1", "model": "Qwen3.8-Flash", "apiKey": "k"}
            with patch.object(visual_inspector.ai_reviewer, "is_flash_model_ready", return_value=(True, fake_cfg, "")), \
                 patch.object(visual_inspector, "_call_flash_vlm", return_value=("OK", {}, 100)):
                res = visual_inspector.inspect_visual_impl(
                    "panel.png",
                    "describe",
                    project_root=root,
                    state_dir=state,
                    crop_box=[0.1, 0.1, 0.9, 0.9],
                )
                self.assertEqual(res["doc_type"], "image")
                self.assertEqual(res["width"], 320)
                self.assertEqual(res["height"], 160)

                with self.assertRaises(ValueError):
                    visual_inspector.inspect_visual_impl(
                        "panel.png", "   ", project_root=root, state_dir=state,
                    )
                with self.assertRaises(ValueError):
                    visual_inspector.inspect_visual_impl(
                        "panel.png", "q", project_root=root, state_dir=state, crop_box=[0.8, 0.1, 0.2, 0.9],
                    )

            with patch.object(visual_inspector.ai_reviewer, "is_flash_model_ready", return_value=(False, None, "disabled")):
                with self.assertRaises(RuntimeError):
                    visual_inspector.inspect_visual_impl("panel.png", "q", project_root=root, state_dir=state)

    def test_mcp_inspect_visual_tool_registration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            state = Path(tmp) / "state"
            root.mkdir()
            state.mkdir()
            img_path = root / "shot.png"
            Image.new("RGB", (120, 80), (240, 240, 240)).save(img_path)

            reg_tools: dict = {}

            class _FakeMcp:
                def tool(self, **_kw):
                    def _dec(fn):
                        reg_tools[fn.__name__] = fn
                        return fn
                    return _dec

            guard_calls: list[tuple[Path, str]] = []

            def _fake_path_guard(base: Path, raw: str) -> Path:
                guard_calls.append((base, raw))
                return (Path(base) / raw).resolve()

            fake_ctx = SimpleNamespace(
                mcp=_FakeMcp(),
                projects=SimpleNamespace(
                    select=lambda p, _=None: (p or "proj", "Proj", root),
                    path=_fake_path_guard,
                ),
                auth=SimpleNamespace(issuer="https://bridge.example", create_download_ticket=lambda p, ttl, **kw: "t1"),
                generated_downloads=lambda *a, **kw: None,
                cleanup=[],
            )
            _register_core_tools(fake_ctx, state, None, None, None, None)
            self.assertIn("inspect_visual", reg_tools)

            fake_cfg = {"baseUrl": "https://vlm.example/v1", "model": "Qwen3.8-Flash", "apiKey": "k"}
            with patch.object(visual_inspector.ai_reviewer, "is_flash_model_ready", return_value=(True, fake_cfg, "")), \
                 patch.object(visual_inspector, "_call_flash_vlm", return_value=("verified", {"total_tokens": 50}, 210)):
                out = asyncio.run(reg_tools["inspect_visual"](path="shot.png", question="check"))
            self.assertIsInstance(out, dict)
            self.assertTrue(out["ok"])
            self.assertEqual(out["answer"], "verified")
            self.assertIn("download_url", out)
            self.assertEqual(len(guard_calls), 1)
            self.assertEqual(guard_calls[0][1], "shot.png")
            # Ensure JSON serializable
            self.assertIn("verified", json.dumps(out, ensure_ascii=False))

    def test_security_boundaries_and_flash_vlm_http_retry(self) -> None:
        import io
        import urllib.error

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            state = root / "_state"
            outside = Path(tmp) / "outside.png"
            root.mkdir()
            state.mkdir()
            secret_img = state / "secret.png"
            Image.new("RGB", (40, 40), (255, 255, 255)).save(outside)
            Image.new("RGB", (40, 40), (255, 255, 255)).save(secret_img)

            fake_cfg = {"baseUrl": "https://vlm.example/v1", "model": "Qwen3.8-Flash", "apiKey": "sec-token"}
            with patch.object(visual_inspector.ai_reviewer, "is_flash_model_ready", return_value=(True, fake_cfg, "")):
                with self.assertRaises(PermissionError):
                    visual_inspector.inspect_visual_impl(
                        "../outside.png", "q", project_root=root, state_dir=state, blocked_roots=(state.resolve(),),
                    )
                with self.assertRaises(PermissionError):
                    visual_inspector.inspect_visual_impl(
                        "_state/secret.png", "q", project_root=root, state_dir=state, blocked_roots=(state.resolve(),),
                    )
                git_dir = root / ".GIT"
                git_dir.mkdir(exist_ok=True)
                Image.new("RGB", (20, 20), (255, 255, 255)).save(git_dir / "leak.png")
                with self.assertRaises(PermissionError):
                    visual_inspector.inspect_visual_impl(
                        ".GIT/leak.png", "q", project_root=root, state_dir=state, blocked_roots=(state.resolve(),),
                    )
                normal_img = root / "normal.png"
                Image.new("RGB", (60, 60), (255, 255, 255)).save(normal_img)
                with patch.object(visual_inspector, "_VISUAL_MAX_INPUT_BYTES", 10):
                    with self.assertRaises(ValueError):
                        visual_inspector.inspect_visual_impl(
                            "normal.png", "q", project_root=root, state_dir=state,
                        )
                with patch.object(visual_inspector, "_VISUAL_MAX_IMAGE_PIXELS", 1000):
                    with self.assertRaises(ValueError):
                        visual_inspector.inspect_visual_impl(
                            "normal.png", "q", project_root=root, state_dir=state,
                        )

        # Verify _call_flash_vlm: sends Authorization header, enable_thinking=False, falls back on HTTP 400
        seen_reqs: list[tuple[dict, dict]] = []

        class _FakeResp:
            def __init__(self, payload: dict):
                self._raw = json.dumps(payload).encode("utf-8")

            def read(self, _n: int = -1) -> bytes:
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=30):
            body = json.loads(req.data.decode("utf-8"))
            seen_reqs.append((dict(req.header_items()), body))
            if len(seen_reqs) == 1:
                raise urllib.error.HTTPError(
                    req.full_url, 400, "Bad Request", {}, io.BytesIO(b'{"error":"unknown field enable_thinking"}')
                )
            return _FakeResp({"choices": [{"message": {"content": "", "reasoning_content": "fallback_ans"}}], "usage": {"total_tokens": 12}})

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            ans, usage, _ms = visual_inspector._call_flash_vlm(
                fake_cfg, jpeg_bytes=b"\xff\xd8\xff\xe0", question="read it",
            )
        self.assertEqual(ans, "fallback_ans")
        self.assertEqual(usage["total_tokens"], 12)
        self.assertEqual(len(seen_reqs), 2)
        self.assertEqual(seen_reqs[0][0].get("Authorization"), "Bearer sec-token")
        self.assertIs(seen_reqs[0][1].get("enable_thinking"), False)
        self.assertNotIn("enable_thinking", seen_reqs[1][1])


if __name__ == "__main__":
    unittest.main()
