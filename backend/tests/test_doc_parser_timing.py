from __future__ import annotations

import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


class TestDocParserOcrTiming(unittest.TestCase):
    def test_parse_doc_ocr_elapsed_ms_and_per_page_timings(self) -> None:
        import fitz
        from PIL import Image, ImageDraw
        from gemini_bridge.gembridge_ext import doc_parser
        from gemini_bridge.gembridge_ext.power_pack import parse_doc_impl

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            img = Image.new("RGB", (320, 120), "white")
            ImageDraw.Draw(img).text((12, 40), "SCAN 2026", fill="black")
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            doc = fitz.open()
            p1 = doc.new_page(width=400, height=200)
            p1.insert_image(fitz.Rect(20, 20, 340, 140), stream=buf.getvalue())
            doc.save(str(root / "scan_timing.pdf"))
            doc.close()

            def _fake_engine(_b, **_kw):
                return [[None, "SCAN 2026", 0.96]], None

            with (
                patch.object(doc_parser, "_RAPIDOCR_ENGINE", _fake_engine),
                patch.object(doc_parser, "_get_rapidocr", return_value=(_fake_engine, None)),
            ):
                res_cold = parse_doc_impl("scan_timing.pdf", project_root=root, ocr=True, visual_pages=[])
                res_warm = parse_doc_impl("scan_timing.pdf", project_root=root, ocr=True, visual_pages=[])
            res_off = parse_doc_impl("scan_timing.pdf", project_root=root, ocr=False, visual_pages=[])

            self.assertIsInstance(res_cold["ocr_elapsed_ms"], int)
            self.assertIsInstance(res_cold["ocr_init_ms"], int)
            self.assertGreaterEqual(res_cold["ocr_elapsed_ms"], 0)
            self.assertEqual(len(res_cold.get("ocr_page_ms") or []), 1)
            self.assertEqual(res_cold["ocr_page_ms"][0]["page"], 1)
            self.assertFalse(res_cold["ocr_page_ms"][0]["cached"])

            self.assertEqual(res_warm["ocr_cache_hits"], 1)
            self.assertEqual(len(res_warm.get("ocr_page_ms") or []), 1)
            self.assertTrue(res_warm["ocr_page_ms"][0]["cached"])

            self.assertEqual(res_off["ocr_elapsed_ms"], 0)
            self.assertEqual(res_off["ocr_init_ms"], 0)
            self.assertNotIn("ocr_page_ms", res_off)


if __name__ == "__main__":
    unittest.main()
