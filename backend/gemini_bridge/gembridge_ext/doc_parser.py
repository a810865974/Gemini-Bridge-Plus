"""Local Office and PDF extraction, including optional RapidOCR and visual pages."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import io
from pathlib import Path
import posixpath
import re
import threading
import time
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

MAX_DOC_BYTES = 64 * 1024 * 1024  # 64 MiB
SUPPORTED_DOC_EXTS = frozenset({".pdf", ".docx", ".xlsx", ".pptx"})


_PDF_OCR_MIN_IMG_SIDE = 80
_PDF_OCR_MIN_IMG_AREA = 10_000
_PDF_OCR_MAX_IMG_PIXELS = 25_000_000
_PDF_OCR_MAX_UNITS = 32
_PDF_OCR_TIME_BUDGET_SEC = 22.0
_PDF_OCR_SCAN_TEXT_THRESHOLD = 20
_PDF_OCR_SCAN_DPI = 150
_PDF_OCR_SCAN_MAX_DIM = 1800
_PDF_OCR_MAX_IMG_BYTES = 16 * 1024 * 1024
_PDF_OCR_MIN_SCORE = 0.4
_PDF_VISUAL_LOW_OCR_SCORE = 0.75
_PDF_VISUAL_LOW_TEXT_LEN = 120
_PDF_VISUAL_DENSE_DRAWINGS = 80
_PDF_VISUAL_AUTO_MAX_PAGES = 4
_PDF_VISUAL_EXPLICIT_MAX_PAGES = 6
_PDF_VISUAL_DPI = 150
_PDF_VISUAL_MAX_DIM = 1600
_PDF_VISUAL_JPEG_QUALITY = 88
_PDF_VISUAL_SINGLE_MAX_BYTES = 1536 * 1024  # 1.5 MiB per page
_PDF_VISUAL_AUTO_MAX_BYTES = 4 * 1024 * 1024  # 4 MiB total for auto-attached pages
_PDF_VISUAL_EXPLICIT_MAX_BYTES = 5 * 1024 * 1024  # 5 MiB total for explicit pages

_RAPIDOCR_LOCK = threading.Lock()
_RAPIDOCR_CALL_LOCK = threading.Lock()
_RAPIDOCR_ENGINE: Any = None
_RAPIDOCR_LOAD_ERROR: str | None = None
_RAPIDOCR_PROVIDER: str | None = None
_PDF_OCR_CACHE_LOCK = threading.Lock()
_PDF_OCR_CACHE_MAX = 512
_PDF_OCR_CACHE: OrderedDict[tuple[Any, ...], tuple[str, float | None]] = OrderedDict()
_PDF_OCR_CLS_RETRY_THRESHOLD = 0.65


def _ocr_cache_get(key: tuple[Any, ...]) -> tuple[bool, tuple[str, float | None]]:
    with _PDF_OCR_CACHE_LOCK:
        val = _PDF_OCR_CACHE.get(key)
        if val is None:
            return False, ("", None)
        _PDF_OCR_CACHE.move_to_end(key)
        return True, val


def _ocr_cache_put(key: tuple[Any, ...], val: tuple[str, float | None]) -> None:
    with _PDF_OCR_CACHE_LOCK:
        _PDF_OCR_CACHE[key] = val
        _PDF_OCR_CACHE.move_to_end(key)
        while len(_PDF_OCR_CACHE) > _PDF_OCR_CACHE_MAX:
            _PDF_OCR_CACHE.popitem(last=False)


def _pixmap_to_ocr_input(pix: Any) -> Any:
    try:
        import numpy as np

        if getattr(pix, "n", 0) == 3 and pix.width > 0 and pix.height > 0:
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
            return np.ascontiguousarray(arr[:, :, ::-1])
    except Exception:
        pass
    return pix.tobytes("png")


def _has_dml_provider() -> bool:
    try:
        import onnxruntime as ort

        return "DmlExecutionProvider" in (ort.get_available_providers() or ())
    except Exception:
        return False


def _get_rapidocr() -> tuple[Any, str | None]:
    global _RAPIDOCR_ENGINE, _RAPIDOCR_LOAD_ERROR, _RAPIDOCR_PROVIDER
    if _RAPIDOCR_ENGINE is not None or _RAPIDOCR_LOAD_ERROR is not None:
        return _RAPIDOCR_ENGINE, _RAPIDOCR_LOAD_ERROR
    with _RAPIDOCR_LOCK:
        if _RAPIDOCR_ENGINE is not None or _RAPIDOCR_LOAD_ERROR is not None:
            return _RAPIDOCR_ENGINE, _RAPIDOCR_LOAD_ERROR
        try:
            from rapidocr_onnxruntime import RapidOCR

            if _has_dml_provider():
                try:
                    _RAPIDOCR_ENGINE = RapidOCR(det_use_dml=True, cls_use_dml=True, rec_use_dml=True)
                    _RAPIDOCR_PROVIDER = "directml"
                except Exception:
                    _RAPIDOCR_ENGINE = RapidOCR()
                    _RAPIDOCR_PROVIDER = "cpu"
            else:
                _RAPIDOCR_ENGINE = RapidOCR()
                _RAPIDOCR_PROVIDER = "cpu"
        except Exception as exc:
            _RAPIDOCR_LOAD_ERROR = str(exc)
    return _RAPIDOCR_ENGINE, _RAPIDOCR_LOAD_ERROR


def _run_rapidocr(ocr_engine: Any, img_input: Any, *, use_cls: bool = False) -> tuple[str, float | None]:
    if img_input is None:
        return "", None
    if isinstance(img_input, (bytes, bytearray, memoryview)):
        if not img_input or len(img_input) > _PDF_OCR_MAX_IMG_BYTES:
            return "", None
    else:
        nbytes = getattr(img_input, "nbytes", 0)
        if nbytes <= 0 or nbytes > (_PDF_OCR_MAX_IMG_BYTES * 4):
            return "", None
    with _RAPIDOCR_CALL_LOCK:
        try:
            result, _ = ocr_engine(img_input, use_cls=use_cls)
        except TypeError:
            result, _ = ocr_engine(img_input)
    if not result:
        return "", None
    lines: list[str] = []
    scores: list[float] = []
    for item in result:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        text = str(item[1] or "").strip()
        if not text:
            continue
        score_val: float | None = None
        if len(item) >= 3 and item[2] is not None:
            try:
                score_val = float(item[2])
            except (TypeError, ValueError):
                score_val = None
        if score_val is not None:
            scores.append(score_val)
            if score_val < _PDF_OCR_MIN_SCORE:
                continue
        lines.append(text)
    avg_score = (sum(scores) / len(scores)) if scores else None
    return "\n".join(lines).strip(), avg_score


def _flatten_alpha_to_white_png(png_bytes: bytes) -> bytes:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(png_bytes)) as im:
            if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                rgba = im.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                out = io.BytesIO()
                bg.save(out, format="PNG")
                return out.getvalue()
    except Exception:
        pass
    return png_bytes


def _extract_embedded_image_bytes(fitz_mod: Any, doc: Any, xref: int) -> bytes | None:
    try:
        info = doc.extract_image(xref)
    except Exception:
        return None
    if not isinstance(info, dict):
        return None
    w = int(info.get("width") or 0)
    h = int(info.get("height") or 0)
    if (
        w < _PDF_OCR_MIN_IMG_SIDE
        or h < _PDF_OCR_MIN_IMG_SIDE
        or (w * h) < _PDF_OCR_MIN_IMG_AREA
        or (w * h) > _PDF_OCR_MAX_IMG_PIXELS
    ):
        return None
    ext = str(info.get("ext") or "").lower()
    cs = int(info.get("colorspace") or 0)
    smask = int(info.get("smask") or 0)
    raw = info.get("image")
    # Only pass raw bytes directly for opaque Gray/RGB non-alpha formats without external SMask.
    if (
        ext in ("jpg", "jpeg", "bmp", "webp")
        and cs in (1, 3)
        and smask == 0
        and isinstance(raw, (bytes, bytearray))
    ):
        if 0 < len(raw) <= _PDF_OCR_MAX_IMG_BYTES:
            return bytes(raw)
        return None
    pix = None
    mask_pix = None
    merged = None
    rgb = None
    try:
        pix = fitz_mod.Pixmap(doc, xref)
        if smask > 0:
            try:
                mask_pix = fitz_mod.Pixmap(doc, smask)
                if mask_pix.width == pix.width and mask_pix.height == pix.height:
                    merged = fitz_mod.Pixmap(pix, mask_pix)
                    pix = merged
            except Exception:
                pass
        if pix.n - pix.alpha > 3:
            rgb = fitz_mod.Pixmap(fitz_mod.csRGB, pix)
            pix = rgb
        if pix.alpha:
            data = _flatten_alpha_to_white_png(pix.tobytes("png"))
        else:
            data = pix.tobytes("png")
        return data if 0 < len(data) <= _PDF_OCR_MAX_IMG_BYTES else None
    except Exception:
        return None
    finally:
        rgb = None
        merged = None
        mask_pix = None
        pix = None


def _resolve_page_range(total: int, start_page: int, end_page: int | None, max_pages: int) -> tuple[int, int]:
    first = max(1, int(start_page))
    cap = max(1, int(max_pages))
    if end_page is not None:
        req_end = int(end_page)
        if req_end < first:
            raise ValueError(f"end_page ({req_end}) cannot be less than start_page ({first}).")
    else:
        req_end = first + cap - 1
    if total <= 0 or first > total:
        return first, first - 1
    last = min(total, req_end, first + cap - 1)
    return first, last


def _pdf_page_numbers(total: int, start_page: int, end_page: int | None, max_pages: int) -> range:
    first, last = _resolve_page_range(total, start_page, end_page, max_pages)
    return range(first, last + 1)


def _pdf_page_metadata(total: int, pages: range) -> dict[str, int | None]:
    return {
        "total_pages": total,
        "start_page": pages.start,
        "end_page": pages[-1] if pages else None,
        "parsed_pages": len(pages),
        "next_page": pages.stop if pages and pages.stop <= total else None,
    }


def _ocr_candidate(text_length: int, has_images: bool, drawing_count: int) -> str | None:
    if text_length < _PDF_OCR_SCAN_TEXT_THRESHOLD and (has_images or drawing_count > 0):
        return "scan"
    return "images" if has_images else None


def _ocr_budget_status(budget: OcrBudget | None, next_page: int | None = None) -> dict[str, Any]:
    # The text-only pypdf fallback never starts an OCR budget.
    return {"ocr_truncated": budget.truncated if budget is not None else False, "ocr_next_page": next_page}


def _extract_pdf_pypdf(
    path: Path,
    max_pages: int,
    *,
    ocr: bool,
    start_page: int = 1,
    end_page: int | None = None,
) -> tuple[str, dict[str, Any]]:
    try:
        from pypdf import PdfReader
    except Exception as exc:
        raise RuntimeError(
            f"PDF 解析需要 pymupdf 或 pypdf（当前环境均未安装）：{exc}。可执行 uv pip install pymupdf rapidocr-onnxruntime。"
        ) from exc
    reader = PdfReader(str(path))
    if reader.is_encrypted:
        try:
            decrypted = reader.decrypt("")
        except Exception as exc:
            raise ValueError("PDF is password-protected and cannot be parsed.") from exc
        if not decrypted:
            raise ValueError("PDF is password-protected and cannot be parsed.")
    total = len(reader.pages)
    pages = _pdf_page_numbers(total, start_page, end_page, max_pages)
    parts: list[str] = []
    for page_num in pages:
        try:
            txt = (reader.pages[page_num - 1].extract_text() or "").strip()
        except Exception:
            txt = ""
        if txt:
            parts.append(f"--- Page {page_num}/{total} ---\n{txt}")
    return "\n\n".join(parts), {
        "doc_type": "pdf",
        "engine": "pypdf",
        **_pdf_page_metadata(total, pages),
        "ocr_enabled": bool(ocr),
        "ocr_available": False,
        "ocr_pages": 0,
        "ocr_images": 0,
        **_ocr_budget_status(None),
    }


def _encode_pdf_visual_page(fitz_mod: Any, page: Any) -> tuple[bytes, int, int]:
    rect = page.rect
    max_side = max(float(rect.width or 0.0), float(rect.height or 0.0), 1.0)
    base_scale = min(_PDF_VISUAL_DPI / 72.0, _PDF_VISUAL_MAX_DIM / max_side)
    data = b""
    width = 0
    height = 0
    for attempt in range(2):
        pix = None
        try:
            scale = base_scale if attempt == 0 else base_scale * 0.75
            quality = _PDF_VISUAL_JPEG_QUALITY if attempt == 0 else 78
            pix = page.get_pixmap(
                matrix=fitz_mod.Matrix(scale, scale),
                colorspace=fitz_mod.csRGB,
                alpha=False,
            )
            width = int(pix.width)
            height = int(pix.height)
            data = pix.tobytes("jpeg", jpg_quality=quality)
        finally:
            pix = None
        if data and len(data) <= _PDF_VISUAL_SINGLE_MAX_BYTES:
            break
    return data, width, height


def _collect_visual_pdf_pages(
    fitz_mod: Any,
    doc: Any,
    selected: list[tuple[int, str]],
    *,
    max_pages: int,
    max_total_bytes: int,
    collect_images: list[dict[str, Any]],
    pre_rendered: dict[int, tuple[bytes, int, int]] | None = None,
) -> tuple[list[int], list[int], list[dict[str, Any]]]:
    attached: list[int] = []
    remaining: list[int] = []
    skipped: list[dict[str, Any]] = []
    total_bytes = 0
    for page_num, reason in selected:
        if len(attached) >= max_pages:
            remaining.append(page_num)
            continue
        try:
            cached = pre_rendered.pop(page_num, None) if pre_rendered else None
            if cached is not None:
                data, width, height = cached
            else:
                data, width, height = _encode_pdf_visual_page(fitz_mod, doc[page_num - 1])
        except Exception as exc:
            skipped.append({"page": page_num, "reason": "render_error", "detail": str(exc)[:160]})
            continue
        if not data or len(data) > _PDF_VISUAL_SINGLE_MAX_BYTES:
            skipped.append({"page": page_num, "reason": "exceeds_single_page_limit", "bytes": len(data)})
            continue
        if (total_bytes + len(data)) > max_total_bytes:
            remaining.append(page_num)
            continue
        total_bytes += len(data)
        attached.append(page_num)
        collect_images.append({
            "page": page_num,
            "reason": reason,
            "mime_type": "image/jpeg",
            "width": width,
            "height": height,
            "bytes": len(data),
            "data": data,
        })
    return attached, remaining, skipped


@dataclass
class OcrBudget:
    max_units: int
    time_budget_sec: float
    units: int = 0
    truncated: bool = False
    started_at: float | None = None

    def ok(self) -> bool:
        if self.units >= self.max_units or (
            self.started_at is not None and time.monotonic() - self.started_at >= self.time_budget_sec
        ):
            self.truncated = True
        return not self.truncated

    def run_with_cls_retry(
        self, engine: Any, ocr_input: Any, *, run_fn=_run_rapidocr,
        threshold: float = _PDF_OCR_CLS_RETRY_THRESHOLD,
    ) -> tuple[str, float | None, bool]:
        """Return text, confidence and whether the first pass completed."""
        if not self.ok():
            return "", None, False
        if self.started_at is None:
            self.started_at = time.monotonic()
        try:
            text, score = run_fn(engine, ocr_input, use_cls=False)
        except Exception:
            return "", None, False
        finally:
            self.units += 1

        if score is not None and score < threshold and self.ok():
            try:
                retry_text, retry_score = run_fn(engine, ocr_input, use_cls=True)
            except Exception:
                return text, score, True
            finally:
                self.units += 1
            if retry_text and retry_score is not None and retry_score > score:
                return retry_text, retry_score, True
        return text, score, True


def _cache_ocr_visual_jpeg(
    pix: Any, page_num: int, cache: dict[int, tuple[bytes, int, int]], visual_pages: list[int] | None,
) -> None:
    if pix is None or (visual_pages is not None and page_num not in visual_pages):
        return
    if visual_pages is None and len(cache) >= _PDF_VISUAL_AUTO_MAX_PAGES * 2:
        return
    width, height = int(pix.width), int(pix.height)
    if max(width, height) > max(_PDF_VISUAL_MAX_DIM, _PDF_OCR_SCAN_MAX_DIM):
        return
    try:
        data = pix.tobytes("jpeg", jpg_quality=_PDF_VISUAL_JPEG_QUALITY)
        if data and len(data) <= _PDF_VISUAL_SINGLE_MAX_BYTES:
            cache[page_num] = (data, width, height)
    except Exception:
        pass


def _ocr_pdf_scan_page(
    fitz: Any, page: Any, *, page_num: int, base_scale: float, file_sig: tuple[str, int, int],
    engine: Any, budget: OcrBudget, collect_images: list[dict[str, Any]] | None,
    pre_jpegs: dict[int, tuple[bytes, int, int]], visual_pages: list[int] | None,
) -> tuple[bool, bool, float, str, float | None]:
    t_page = time.perf_counter()
    use_cache = engine is _RAPIDOCR_ENGINE
    cache_key = ("scan", file_sig, page_num, _PDF_OCR_SCAN_DPI, _PDF_OCR_SCAN_MAX_DIM, _RAPIDOCR_PROVIDER or "cpu")
    hit, cached_val = _ocr_cache_get(cache_key) if use_cache else (False, ("", None))
    completed, (scan_txt, scan_score) = hit, (cached_val if hit else ("", None))
    if not hit and budget.ok():
        pix = None
        try:
            rect = page.rect
            max_side = max(float(rect.width or 0.0), float(rect.height or 0.0), 1.0)
            scale = min(base_scale, _PDF_OCR_SCAN_MAX_DIM / max_side)
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
            if collect_images is not None:
                _cache_ocr_visual_jpeg(pix, page_num, pre_jpegs, visual_pages)
            scan_txt, scan_score, completed = budget.run_with_cls_retry(
                engine, _pixmap_to_ocr_input(pix), run_fn=_run_rapidocr
            )
            if completed and use_cache:
                _ocr_cache_put(cache_key, (scan_txt, scan_score))
        except Exception:
            pass
        finally:
            pix = None
    return completed, bool(hit), (time.perf_counter() - t_page) * 1000.0, scan_txt, scan_score


def _ocr_pdf_embedded_images(
    fitz: Any, doc: Any, page_imgs: list[Any], *, page_num: int,
    engine: Any, budget: OcrBudget, seen_xrefs: set[int],
) -> tuple[int, int, float, list[float], int, list[str], bool]:
    t_page = time.perf_counter()
    use_cache = engine is _RAPIDOCR_ENGINE
    done = cached = ocr_chars = img_idx = 0
    scores: list[float] = []
    sections: list[str] = []
    truncated_here = False
    for img_info in page_imgs:
        xref = int(img_info[0]) if img_info else 0
        if xref <= 0 or xref in seen_xrefs:
            continue
        seen_xrefs.add(xref)
        img_bytes = _extract_embedded_image_bytes(fitz, doc, xref)
        if not img_bytes:
            continue
        img_cache_key = ("img", hashlib.blake2b(img_bytes, digest_size=16).hexdigest(), _RAPIDOCR_PROVIDER or "cpu")
        hit, cached_val = _ocr_cache_get(img_cache_key) if use_cache else (False, ("", None))
        if hit:
            img_txt, img_score = cached_val
            cached += 1
        else:
            img_txt, img_score, completed = budget.run_with_cls_retry(engine, img_bytes, run_fn=_run_rapidocr)
            if not completed:
                if budget.truncated:
                    truncated_here = True
                    break
                continue
            if use_cache:
                _ocr_cache_put(img_cache_key, (img_txt, img_score))
        done += 1
        if img_score is not None:
            scores.append(img_score)
        if img_txt:
            ocr_chars += len(img_txt)
            img_idx += 1
            sections.append(f"[OCR · Page {page_num} · Image {img_idx}]\n{img_txt}")
    return done, cached, (time.perf_counter() - t_page) * 1000.0, scores, ocr_chars, sections, truncated_here


def _resolve_pdf_visual_pages(
    fitz: Any, doc: Any, *, total: int, visual_candidates: list[tuple[int, int, str]],
    visual_pages: list[int] | None, collect_images: list[dict[str, Any]] | None,
    pre_jpegs: dict[int, tuple[bytes, int, int]],
) -> tuple[list[int], list[int], list[int], list[dict[str, Any]]]:
    visual_candidates.sort(key=lambda item: (-item[0], item[1]))
    suggested_pages = [p for _, p, _ in visual_candidates]
    if collect_images is None:
        return suggested_pages, [], suggested_pages, []
    if visual_pages is None:
        selected = [(p, reason) for _, p, reason in visual_candidates]
        attached, remaining, skipped = _collect_visual_pdf_pages(
            fitz, doc, selected, max_pages=_PDF_VISUAL_AUTO_MAX_PAGES,
            max_total_bytes=_PDF_VISUAL_AUTO_MAX_BYTES, collect_images=collect_images, pre_rendered=pre_jpegs,
        )
        return suggested_pages, attached, remaining, skipped
    if len(visual_pages) > 0:
        seen_vp: set[int] = set()
        explicit_selected: list[tuple[int, str]] = []
        for raw_p in visual_pages:
            try:
                p = int(raw_p)
            except (TypeError, ValueError):
                continue
            if 1 <= p <= total and p not in seen_vp:
                seen_vp.add(p)
                explicit_selected.append((p, "explicit_request"))
        attached, remaining, skipped = _collect_visual_pdf_pages(
            fitz, doc, explicit_selected, max_pages=_PDF_VISUAL_EXPLICIT_MAX_PAGES,
            max_total_bytes=_PDF_VISUAL_EXPLICIT_MAX_BYTES, collect_images=collect_images, pre_rendered=pre_jpegs,
        )
        return suggested_pages, attached, remaining, skipped
    return suggested_pages, [], suggested_pages, []


def _extract_pdf(
    path: Path,
    max_pages: int,
    *,
    ocr: bool = True,
    start_page: int = 1,
    end_page: int | None = None,
    visual_pages: list[int] | None = None,
    collect_images: list[dict[str, Any]] | None = None,
) -> tuple[str, dict[str, Any]]:
    try:
        import fitz  # PyMuPDF
    except Exception:
        if visual_pages:
            raise RuntimeError(
                "PDF 页面视觉直读需要 pymupdf（当前环境未安装）。可执行 uv pip install pymupdf rapidocr-onnxruntime。"
            )
        return _extract_pdf_pypdf(
            path,
            max_pages=max_pages,
            ocr=ocr,
            start_page=start_page,
            end_page=end_page,
        )

    ocr_engine: Any = None
    ocr_available = False
    ocr_err: str | None = None
    ocr_checked = False
    ocr_init_ms = 0
    ocr_elapsed_ms_total = 0.0
    ocr_page_ms: list[dict[str, Any]] = []

    def _ensure_ocr() -> Any:
        nonlocal ocr_engine, ocr_available, ocr_err, ocr_checked, ocr_init_ms, ocr_elapsed_ms_total
        if not ocr:
            return None
        if not ocr_checked:
            ocr_checked = True
            t0 = time.perf_counter()
            ocr_engine, ocr_err = _get_rapidocr()
            dt_ms = (time.perf_counter() - t0) * 1000.0
            ocr_init_ms = int(round(dt_ms))
            ocr_elapsed_ms_total += dt_ms
            ocr_available = ocr_engine is not None
        return ocr_engine

    parts: list[str] = []
    image_pages: list[int] = []
    visual_candidates: list[tuple[int, int, str]] = []  # (priority, page_num, reason)
    ocr_pages = 0
    ocr_images = 0
    budget = OcrBudget(_PDF_OCR_MAX_UNITS, _PDF_OCR_TIME_BUDGET_SEC)
    ocr_next_page: int | None = None
    seen_xrefs: set[int] = set()
    pre_jpegs: dict[int, tuple[bytes, int, int]] = {}

    try:
        st = path.stat()
        file_sig = (str(path.resolve()), int(st.st_size), int(st.st_mtime_ns))
    except OSError:
        file_sig = (str(path), 0, 0)
    ocr_cache_hits = 0

    with fitz.open(str(path)) as doc:
        if doc.is_encrypted and not doc.authenticate(""):
            raise ValueError("PDF is password-protected and cannot be parsed.")
        total = len(doc)
        pages = _pdf_page_numbers(total, start_page, end_page, max_pages)
        base_scale = _PDF_OCR_SCAN_DPI / 72.0

        for page_num in pages:
            i = page_num - 1
            page = doc[i]
            try:
                native_txt = (page.get_text("text") or "").strip()
            except Exception:
                native_txt = ""

            page_sections: list[str] = []
            if native_txt:
                page_sections.append(native_txt)

            try:
                page_imgs = page.get_images(full=True) or []
            except Exception:
                page_imgs = []
            drawing_count = 0
            if len(native_txt) < 400:
                try:
                    drawing_count = len(page.get_drawings() or ())
                except Exception:
                    drawing_count = 0
            candidate = _ocr_candidate(len(native_txt), bool(page_imgs), drawing_count)
            if candidate or drawing_count >= _PDF_VISUAL_DENSE_DRAWINGS:
                image_pages.append(i + 1)

            page_ocr_scores: list[float] = []
            page_ocr_chars = 0
            if ocr:
                if budget.truncated:
                    if candidate and ocr_next_page is None:
                        ocr_next_page = page_num
                elif candidate == "scan":
                    engine = _ensure_ocr()
                    if engine is not None:
                        completed, hit, page_dt_ms, scan_txt, scan_score = _ocr_pdf_scan_page(
                            fitz, page, page_num=page_num, base_scale=base_scale, file_sig=file_sig,
                            engine=engine, budget=budget, collect_images=collect_images,
                            pre_jpegs=pre_jpegs, visual_pages=visual_pages,
                        )
                        if completed:
                            if hit:
                                ocr_cache_hits += 1
                            ocr_elapsed_ms_total += page_dt_ms
                            ocr_page_ms.append({"page": page_num, "ms": int(round(page_dt_ms)), "cached": hit})
                            ocr_pages += 1
                            if scan_score is not None:
                                page_ocr_scores.append(scan_score)
                            if scan_txt:
                                page_ocr_chars += len(scan_txt)
                                page_sections.append(f"[OCR · Page {i + 1}]\n{scan_txt}")
                        elif budget.truncated and ocr_next_page is None:
                            ocr_next_page = page_num
                elif candidate == "images":
                    engine = _ensure_ocr()
                    if engine is not None:
                        done, cached, page_dt_ms, img_scores, img_chars, img_sections, truncated_here = (
                            _ocr_pdf_embedded_images(
                                fitz, doc, page_imgs, page_num=page_num,
                                engine=engine, budget=budget, seen_xrefs=seen_xrefs,
                            )
                        )
                        if truncated_here and ocr_next_page is None:
                            ocr_next_page = page_num
                        ocr_images += done
                        ocr_cache_hits += cached
                        page_ocr_scores.extend(img_scores)
                        page_ocr_chars += img_chars
                        page_sections.extend(img_sections)
                        if done > 0:
                            ocr_elapsed_ms_total += page_dt_ms
                            ocr_page_ms.append({
                                "page": page_num,
                                "ms": int(round(page_dt_ms)),
                                "cached": cached == done,
                            })

            # Score whether this page likely needs direct multimodal vision inspection
            total_page_chars = len(native_txt) + page_ocr_chars
            avg_ocr_score = (sum(page_ocr_scores) / len(page_ocr_scores)) if page_ocr_scores else None
            if avg_ocr_score is not None and avg_ocr_score < _PDF_VISUAL_LOW_OCR_SCORE:
                visual_candidates.append((3, i + 1, "low_ocr_confidence"))
            elif candidate and total_page_chars < _PDF_VISUAL_LOW_TEXT_LEN:
                visual_candidates.append((2, i + 1, "image_heavy_low_text"))
            elif drawing_count >= _PDF_VISUAL_DENSE_DRAWINGS:
                visual_candidates.append((1, i + 1, "dense_vector_diagram"))

            if page_sections:
                parts.append(f"--- Page {i + 1}/{total} ---\n" + "\n\n".join(page_sections))

        suggested_pages, visual_attached, visual_remaining, visual_skipped = _resolve_pdf_visual_pages(
            fitz, doc, total=total, visual_candidates=visual_candidates,
            visual_pages=visual_pages, collect_images=collect_images, pre_jpegs=pre_jpegs,
        )

    meta: dict[str, Any] = {
        "doc_type": "pdf",
        "engine": "pymupdf",
        **_pdf_page_metadata(total, pages),
        "image_pages": image_pages,
        "ocr_enabled": bool(ocr),
        "ocr_available": ocr_available if ocr_checked else None,
        "ocr_provider": _RAPIDOCR_PROVIDER if (ocr_checked and ocr_available) else None,
        "ocr_pages": ocr_pages,
        "ocr_images": ocr_images,
        "ocr_cache_hits": ocr_cache_hits,
        "ocr_elapsed_ms": int(round(ocr_elapsed_ms_total)),
        "ocr_init_ms": ocr_init_ms,
        **_ocr_budget_status(budget, ocr_next_page),
        "visual_pages_suggested": suggested_pages,
        "visual_pages_attached": visual_attached,
        "visual_pages_remaining": visual_remaining,
    }
    if ocr_page_ms:
        meta["ocr_page_ms"] = ocr_page_ms
    if visual_skipped:
        meta["visual_pages_skipped"] = visual_skipped
    if ocr_err:
        meta["ocr_note"] = f"RapidOCR unavailable: {ocr_err}"
    return "\n\n".join(parts), meta


_MAX_OOXML_MEMBER_BYTES = 16 * 1024 * 1024  # 16 MiB per XML entry
_MAX_OOXML_TOTAL_BYTES = 64 * 1024 * 1024   # 64 MiB cumulative per OOXML archive
_MAX_DOCX_ROW_CELLS = 64


def _read_zip_member(zf: zipfile.ZipFile, name: str, budget: list[int]) -> bytes:
    """Read one ZIP member with per-member and cumulative uncompressed byte caps."""
    info = zf.getinfo(name)
    limit = min(_MAX_OOXML_MEMBER_BYTES, budget[0])
    if limit <= 0 or info.file_size > limit:
        raise ValueError(f"OOXML archive member exceeds safe size limit: {name}")
    with zf.open(info, "r") as fh:
        data = fh.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"OOXML archive member exceeds safe uncompressed limit: {name}")
    budget[0] -= len(data)
    return data


def _xlsx_text_without_rph(elem: ET.Element, s_ns: str) -> str:
    """Extract SpreadsheetML <t> text while skipping <rPh> CJK phonetic/ruby runs."""
    rph_tag, t_tag = f"{s_ns}rPh", f"{s_ns}t"
    parts, stack = [], [elem]
    while stack:
        node = stack.pop()
        if node.tag == rph_tag:
            continue
        if node.tag == t_tag and node.text:
            parts.append(node.text)
        if len(node):
            stack.extend(reversed(list(node)))
    return "".join(parts)


def _resolve_ooxml_target(base_dir: str, target: str, target_mode: str = "") -> str:
    if (target_mode or "").strip().lower() == "external":
        return ""
    raw = (target or "").strip().replace("\\", "/")
    if not raw or "://" in raw:
        return ""
    joined = raw.lstrip("/") if raw.startswith("/") else f"{base_dir}/{raw}"
    norm = posixpath.normpath(joined).lstrip("/")
    return "" if norm.startswith("..") or norm == "." else norm


def _pptx_ordered_slides(zf: zipfile.ZipFile, budget: list[int]) -> list[tuple[int, str]]:
    """Return slides in presentation.xml sldIdLst visual order, falling back to slideN.xml order."""
    names = set(zf.namelist())
    p_ns = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
    r_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
    if "ppt/presentation.xml" in names and "ppt/_rels/presentation.xml.rels" in names:
        try:
            rel_map = {
                rid: tgt
                for rel in ET.fromstring(_read_zip_member(zf, "ppt/_rels/presentation.xml.rels", budget))
                if (rid := rel.attrib.get("Id", ""))
                and (tgt := _resolve_ooxml_target("ppt", rel.attrib.get("Target", ""), rel.attrib.get("TargetMode", "")))
            }
            ordered, seen, unresolved = [], set(), False
            for sld_id in ET.fromstring(_read_zip_member(zf, "ppt/presentation.xml", budget)).iter(f"{p_ns}sldId"):
                target = rel_map.get(sld_id.attrib.get(f"{r_ns}id", ""), "")
                if target in names and target not in seen:
                    seen.add(target)
                    ordered.append((len(ordered) + 1, target))
                elif target not in seen:
                    unresolved = True
            if ordered and not unresolved:
                return ordered
        except ET.ParseError:
            pass
    slides = [(int(m.group(1)), nm) for nm in names if (m := re.match(r"^ppt/slides/slide(\d+)\.xml$", nm))]
    slides.sort(key=lambda x: x[0])
    return slides


def _extract_docx(path: Path) -> tuple[str, dict[str, Any]]:
    w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    blocks: list[str] = []
    para_count = 0
    table_count = 0
    budget = [_MAX_OOXML_TOTAL_BYTES]
    with zipfile.ZipFile(path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError("Invalid .docx archive: missing word/document.xml")
        root = ET.fromstring(_read_zip_member(zf, "word/document.xml", budget))
    body = root.find(f"{w_ns}body")
    if body is None:
        return "", {"doc_type": "docx", "paragraphs": 0, "tables": 0}

    def _collect(elem: ET.Element) -> str:
        out: list[str] = []
        for node in elem.iter():
            if node.tag == f"{w_ns}t" and node.text:
                out.append(node.text)
            elif node.tag == f"{w_ns}tab":
                out.append("\t")
            elif node.tag in (f"{w_ns}br", f"{w_ns}cr"):
                out.append("\n")
        return "".join(out).strip()

    for child in body:
        if child.tag == f"{w_ns}p":
            txt = _collect(child)
            if txt:
                para_count += 1
                blocks.append(txt)
        elif child.tag == f"{w_ns}tbl":
            table_count += 1
            rows_md: list[str] = []
            for r_idx, tr in enumerate(child.findall(f"{w_ns}tr")):
                cells = [" ".join(_collect(tc).split()).replace("|", "\\|") for tc in tr.findall(f"{w_ns}tc")[:_MAX_DOCX_ROW_CELLS]]
                if cells:
                    rows_md.append("| " + " | ".join(cells) + " |")
                    if r_idx == 0:
                        rows_md.append("| " + " | ".join("---" for _ in cells) + " |")
            if rows_md:
                blocks.append("\n".join(rows_md))
    return "\n\n".join(blocks), {"doc_type": "docx", "paragraphs": para_count, "tables": table_count}


def _col_letters_to_idx(ref: str) -> int | None:
    m = re.match(r"^([A-Za-z]+)", ref or "")
    if not m:
        return None
    idx = 0
    for ch in m.group(1).upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _extract_xlsx(path: Path, max_sheets: int = 12, max_rows: int = 300) -> tuple[str, dict[str, Any]]:
    s_ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    r_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
    budget = [_MAX_OOXML_TOTAL_BYTES]
    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            sst = ET.fromstring(_read_zip_member(zf, "xl/sharedStrings.xml", budget))
            for si in sst.findall(f"{s_ns}si"):
                shared.append(_xlsx_text_without_rph(si, s_ns))
        rel_map: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            for rel in ET.fromstring(_read_zip_member(zf, "xl/_rels/workbook.xml.rels", budget)):
                rid = rel.attrib.get("Id", "")
                tgt = _resolve_ooxml_target("xl", rel.attrib.get("Target", ""), rel.attrib.get("TargetMode", ""))
                if rid and tgt:
                    rel_map[rid] = tgt
        sheets: list[tuple[str, str]] = []
        if "xl/workbook.xml" in names:
            for sh in ET.fromstring(_read_zip_member(zf, "xl/workbook.xml", budget)).iter(f"{s_ns}sheet"):
                title = sh.attrib.get("name", "Sheet")
                target = rel_map.get(sh.attrib.get(f"{r_ns}id", ""), "")
                if target in names:
                    sheets.append((title, target))
        if not sheets:
            for nm in sorted(names):
                if re.match(r"^xl/worksheets/sheet\d+\.xml$", nm):
                    sheets.append((Path(nm).stem, nm))
        sections: list[str] = []
        for title, target in sheets[:max_sheets]:
            root = ET.fromstring(_read_zip_member(zf, target, budget))
            rows_lines: list[str] = []
            for r_num, row in enumerate(root.iter(f"{s_ns}row"), 1):
                if r_num > max_rows:
                    rows_lines.append(f"…（仅展示前 {max_rows} 行）")
                    break
                cells: dict[int, str] = {}
                max_col = -1
                next_col = 0
                for c in row.findall(f"{s_ns}c"):
                    parsed_col = _col_letters_to_idx(c.attrib.get("r", ""))
                    col_i = next_col if parsed_col is None else parsed_col
                    next_col = col_i + 1
                    ctype = c.attrib.get("t", "")
                    val = ""
                    if ctype == "s":
                        v = c.find(f"{s_ns}v")
                        if v is not None and v.text is not None:
                            try:
                                val = shared[int(v.text)]
                            except (ValueError, IndexError):
                                val = v.text
                    elif ctype == "inlineStr":
                        val = _xlsx_text_without_rph(c, s_ns)
                    else:
                        v = c.find(f"{s_ns}v")
                        if v is not None and v.text is not None:
                            val = v.text
                    val = " ".join(val.split()).replace("|", "\\|")
                    if val:
                        cells[col_i] = val
                        if col_i > max_col:
                            max_col = col_i
                if max_col >= 0:
                    w = min(max_col + 1, 24)
                    rows_lines.append("| " + " | ".join(cells.get(i, "") for i in range(w)) + " |")
                    if len(rows_lines) == 1:
                        rows_lines.append("| " + " | ".join("---" for _ in range(w)) + " |")
            if rows_lines:
                sections.append(f"### Sheet: {title}\n" + "\n".join(rows_lines))
    return "\n\n".join(sections), {
        "doc_type": "xlsx",
        "total_sheets": len(sheets),
        "parsed_sheets": min(len(sheets), max_sheets),
    }


def _extract_pptx(
    path: Path,
    max_slides: int = 80,
    *,
    start_page: int = 1,
    end_page: int | None = None,
) -> tuple[str, dict[str, Any]]:
    a_ns = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    budget = [_MAX_OOXML_TOTAL_BYTES]
    with zipfile.ZipFile(path, "r") as zf:
        slides = _pptx_ordered_slides(zf, budget)
        total = len(slides)
        first_slide, last_slide = _resolve_page_range(total, start_page, end_page, max_slides)
        parsed_count = max(0, last_slide - first_slide + 1)
        parts: list[str] = []
        for idx, nm in slides[first_slide - 1 : last_slide] if parsed_count > 0 else []:
            root = ET.fromstring(_read_zip_member(zf, nm, budget))
            paras = [
                "".join(t.text or "" for t in p.iter(f"{a_ns}t")).strip()
                for p in root.iter(f"{a_ns}p")
            ]
            paras = [p for p in paras if p]
            if paras:
                parts.append(f"--- Slide {idx}/{total} ---\n" + "\n".join(paras))
    return "\n\n".join(parts), {
        "doc_type": "pptx",
        "total_slides": total,
        "start_page": first_slide,
        "end_page": last_slide if parsed_count > 0 else None,
        "parsed_slides": parsed_count,
        "next_page": (last_slide + 1) if parsed_count > 0 and last_slide < total else None,
    }


def parse_doc_impl(
    raw_path: str,
    *,
    project_root: Path | None = None,
    blocked_roots: tuple[Path, ...] = (),
    path_guard: Any = None,
    start_char: int = 0,
    max_chars: int = 24_000,
    start_page: int = 1,
    end_page: int | None = None,
    max_pages: int = 40,
    ocr: bool = True,
    visual_pages: list[int] | None = None,
    collect_images: list[dict[str, Any]] | None = None,
    question: str = "",
    state_dir: Path | None = None,
) -> dict[str, Any]:
    # Import only at call time so power_pack can re-export this module.
    from .power_pack import _is_blocked_path, _safe_resolve_in_root

    raw = str(raw_path or "").strip()
    if not raw:
        raise ValueError("Document path cannot be empty.")
    if project_root is not None:
        target = _safe_resolve_in_root(
            project_root,
            raw,
            path_guard=path_guard,
            blocked_roots=blocked_roots,
        )
    else:
        p = Path(raw)
        if any(part.casefold() == ".git" for part in p.parts):
            raise PermissionError("Git metadata is not a project document.")
        target = p.resolve()
        if any(part.casefold() == ".git" for part in target.parts):
            raise PermissionError("Git metadata is not a project document.")
        if _is_blocked_path(target, blocked_roots):
            raise PermissionError("Refused: cannot read documents inside Gemini Bridge internal state directory.")
    if not target.is_file():
        raise FileNotFoundError(f"Document not found: {target}")
    ext = target.suffix.casefold()
    if ext not in SUPPORTED_DOC_EXTS:
        raise ValueError(
            f"Unsupported document format {ext!r}. Supported: {', '.join(sorted(SUPPORTED_DOC_EXTS))}."
        )
    fsize = target.stat().st_size
    if fsize > MAX_DOC_BYTES:
        raise ValueError(f"Document exceeds {MAX_DOC_BYTES // (1024 * 1024)} MiB limit.")

    offset = max(0, int(start_char))
    clean_q = str(question or "").strip()
    effective_visual_pages = [] if ((offset > 0 or clean_q) and visual_pages is None) else visual_pages
    if ext == ".pdf":
        full_text, meta = _extract_pdf(
            target,
            max_pages=max_pages,
            ocr=ocr,
            start_page=start_page,
            end_page=end_page,
            visual_pages=effective_visual_pages,
            collect_images=collect_images,
        )
    elif ext == ".docx":
        full_text, meta = _extract_docx(target)
    elif ext == ".xlsx":
        full_text, meta = _extract_xlsx(target)
    else:
        full_text, meta = _extract_pptx(target, max_slides=max_pages, start_page=start_page, end_page=end_page)

    limit = max(1000, min(int(max_chars), 60_000))
    if clean_q:
        from .text_question_filter import filter_text_by_question

        filtered = filter_text_by_question(
            full_text,
            question=clean_q,
            state_dir=state_dir,
            start_char=offset,
            max_return_chars=limit,
            raw_fallback_chars=limit,
            source_label=target.name,
        )
        return {"ok": True, "path": str(target), "bytes": fsize, **meta, **filtered}
    chunk = full_text[offset : offset + limit]
    has_more = (offset + len(chunk)) < len(full_text)
    return {
        "ok": True,
        "path": str(target),
        "bytes": fsize,
        **meta,
        "total_chars": len(full_text),
        "start_char": offset,
        "returned_chars": len(chunk),
        "next_char": (offset + len(chunk)) if has_more else None,
        "content": chunk,
    }
