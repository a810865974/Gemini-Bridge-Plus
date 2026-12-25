"""Regression tests for 2026-12-26 upstream sync Batch 1 & Batch 2."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from gemini_bridge.desktop_ui import ApprovalWatcher
from gemini_bridge.files import _upload_url_payload
from gemini_bridge.gembridge_ext import doc_parser, mcp_discovery, redactor


class TestUpstreamSyncBatch(unittest.TestCase):
    def test_upload_url_payload_includes_streaming_post_example(self) -> None:
        payload = _upload_url_payload("https://example.test/upload/t1", Path("C:/tmp/a.bin"), True, 600)
        self.assertIn("curl -fsS -T", payload["example_curl"])
        self.assertIn("-X POST", payload["example_curl_post"])
        self.assertIn("application/octet-stream", payload["example_curl_post"])

    def test_mcp_discovery_fallback_version_synced(self) -> None:
        with (
            patch("gemini_bridge.gembridge_ext.__version__", ""),
            patch.dict("sys.modules", {"gateway": None}),
        ):
            self.assertEqual(mcp_discovery._resolve_hub_client_version(), "0.13.1")

    def test_wakeup_oserror_is_throttled_and_does_not_fire_callback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wake = root / "desktop_wakeup"
            wake.write_text("1", encoding="utf-8")
            fired: list[int] = []
            watcher = ApprovalWatcher(root, lambda *_: None, lambda: None, on_wakeup=lambda: fired.append(1))
            with (
                patch.object(Path, "unlink", side_effect=PermissionError("locked")),
                patch("gemini_bridge.desktop_ui.logger.warning") as warn_mock,
            ):
                watcher._check_wakeup()
                watcher._check_wakeup()
            self.assertEqual(fired, [])
            self.assertEqual(warn_mock.call_count, 1)

    def test_wakeup_file_not_found_returns_silently(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "desktop_wakeup").write_text("1", encoding="utf-8")
            fired: list[int] = []
            watcher = ApprovalWatcher(root, lambda *_: None, lambda: None, on_wakeup=lambda: fired.append(1))
            with (
                patch.object(Path, "unlink", side_effect=FileNotFoundError("already consumed")),
                patch("gemini_bridge.desktop_ui.logger.warning") as warn_mock,
            ):
                watcher._check_wakeup()
            self.assertEqual(fired, [])
            warn_mock.assert_not_called()

    def test_xlsx_skips_rph_and_aligns_sparse_cells_without_ref(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            xlsx = Path(td) / "sample.xlsx"
            shared_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<si><t>東京</t><rPh sb=\"0\" eb=\"2\"><t>トウキョウ</t></rPh></si>"
                "</sst>"
            )
            sheet_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<sheetData><row r=\"1\">"
                '<c t="s"><v>0</v></c>'
                '<c t="inlineStr"><is><t>大阪</t><rPh sb="0" eb="2"><t>オオサカ</t></rPh></is></c>'
                '<c r="D1" t="inlineStr"><is><t>ColD</t></is></c>'
                "</row></sheetData></worksheet>"
            )
            with zipfile.ZipFile(xlsx, "w") as zf:
                zf.writestr("xl/sharedStrings.xml", shared_xml)
                zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
            text, meta = doc_parser._extract_xlsx(xlsx)
            self.assertEqual(meta["doc_type"], "xlsx")
            self.assertIn("| 東京 | 大阪 |  | ColD |", text)
            self.assertNotIn("トウキョウ", text)
            self.assertNotIn("オオサカ", text)

    def test_pptx_respects_presentation_xml_slide_order(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pptx = Path(td) / "reordered.pptx"
            pres_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
                ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<p:sldIdLst><p:sldId id="256" r:id="rId2"/><p:sldId id="257" r:id="rId1"/></p:sldIdLst>'
                "</p:presentation>"
            )
            rels_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Target="./slides/slide1.xml"/>'
                '<Relationship Id="rId2" Target="slides/../slides/slide2.xml"/>'
                "</Relationships>"
            )
            slide_tpl = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
                ' xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                "<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld>"
                "</p:sld>"
            )
            with zipfile.ZipFile(pptx, "w") as zf:
                zf.writestr("ppt/presentation.xml", pres_xml)
                zf.writestr("ppt/_rels/presentation.xml.rels", rels_xml)
                zf.writestr("ppt/slides/slide1.xml", slide_tpl.format(text="SECOND_VISUAL"))
                zf.writestr("ppt/slides/slide2.xml", slide_tpl.format(text="FIRST_VISUAL"))
            text, meta = doc_parser._extract_pptx(pptx)
            self.assertEqual(meta["total_slides"], 2)
            self.assertLess(text.index("FIRST_VISUAL"), text.index("SECOND_VISUAL"))

            # Broken presentation.xml or unresolved target falls back cleanly to slideN.xml order
            broken_pptx = Path(td) / "broken.pptx"
            with zipfile.ZipFile(broken_pptx, "w") as zf:
                zf.writestr("ppt/presentation.xml", "<broken")
                zf.writestr("ppt/_rels/presentation.xml.rels", rels_xml)
                zf.writestr("ppt/slides/slide1.xml", slide_tpl.format(text="S1"))
                zf.writestr("ppt/slides/slide2.xml", slide_tpl.format(text="S2"))
            fb_text, fb_meta = doc_parser._extract_pptx(broken_pptx)
            self.assertEqual(fb_meta["total_slides"], 2)
            self.assertLess(fb_text.index("S1"), fb_text.index("S2"))

    def test_ooxml_zip_caps_and_docx_row_cell_limit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            docx = Path(td) / "bomb.docx"
            with zipfile.ZipFile(docx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("word/document.xml", "A" * 2048)
            with patch.object(doc_parser, "_MAX_OOXML_MEMBER_BYTES", 512):
                with self.assertRaises(ValueError):
                    doc_parser._extract_docx(docx)
            with patch.object(doc_parser, "_MAX_OOXML_TOTAL_BYTES", 512):
                with self.assertRaises(ValueError):
                    doc_parser._extract_docx(docx)

            wide = Path(td) / "wide.docx"
            cells = "".join(f"<w:tc><w:p><w:r><w:t>C{i}</w:t></w:r></w:p></w:tc>" for i in range(80))
            doc_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                f"<w:body><w:tbl><w:tr>{cells}</w:tr></w:tbl></w:body></w:document>"
            )
            with zipfile.ZipFile(wide, "w") as zf:
                zf.writestr("word/document.xml", doc_xml)
            wide_text, _ = doc_parser._extract_docx(wide)
            self.assertIn("C63", wide_text)
            self.assertNotIn("C64", wide_text)

    def test_redactor_masks_google_api_key_and_json_bearer(self) -> None:
        fake_key = "AIza" + "SyAbCdEfGhIjKlMnOpQrStUvWxYz012345-"
        sample = f'key={fake_key} "Authorization": "Bearer super_secret_token_value_1234"'
        out = redactor.redact_text(sample)
        self.assertNotIn(fake_key, out)
        self.assertNotIn("super_secret_token_value_1234", out)
        self.assertIn("[REDACTED]", out)


if __name__ == "__main__":
    unittest.main()
