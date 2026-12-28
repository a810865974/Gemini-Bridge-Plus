"""Local visual inspection tool (inspect_visual) powered by the configured Flash VLM.

Renders local images or PDF pages (with optional normalized crop_box 300-DPI vector
re-rendering and 0..1 coordinate grid overlay) in memory, queries the verified
OpenAI-compatible Flash multimodal model (e.g. Qwen3.8-Flash), and returns structured
text plus a multi-use temporary download URL.
"""
from __future__ import annotations

import base64
import io
import json
import logging
from pathlib import Path
import shlex
import time
from typing import Any, Callable
import urllib.error
import urllib.request
import uuid

from . import ai_reviewer

_SUPPORTED_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"})
_VISUAL_MAX_DIM = 3840
_VISUAL_MAX_BYTES = 8 * 1024 * 1024
_VISUAL_MAX_INPUT_BYTES = 50 * 1024 * 1024
_VISUAL_MAX_IMAGE_PIXELS = 40_000_000
_VISUAL_DEFAULT_FULL_DPI = 150
_VISUAL_DEFAULT_CROP_DPI = 300
_VISUAL_MIN_DPI = 72
_VISUAL_MAX_DPI = 400
_VISUAL_DOWNLOAD_TTL = 900
_VISUAL_MAX_USES = 3

_SYSTEM_PROMPT = (
    "You are a precise technical visual inspector. "
    "Answer the user's question based strictly on what is visible in the image. "
    "Transcribe exact numbers, units, symbols, and part codes verbatim. "
    "If any tiny text or label is too blurry to read with certainty, mark it as [模糊] instead of guessing."
)


def _resolve_target_path(
    raw_path: str,
    *,
    project_root: Path,
    blocked_roots: tuple[Path, ...] = (),
    path_guard: Callable[[Path, str], Path] | None = None,
) -> Path:
    from .power_pack import _safe_resolve_in_root

    resolved = _safe_resolve_in_root(
        project_root,
        raw_path,
        path_guard=path_guard,
        blocked_roots=blocked_roots,
    )
    if not resolved.is_file():
        raise FileNotFoundError(f"File not found: {resolved}")
    return resolved


def _validate_crop_box(crop_box: list[float] | tuple[float, ...] | None) -> tuple[float, float, float, float] | None:
    if crop_box is None:
        return None
    if not isinstance(crop_box, (list, tuple)) or len(crop_box) != 4:
        raise ValueError("crop_box must be a 4-element list [x0, y0, x1, y1] normalized in [0.0, 1.0].")
    vals = [float(v) for v in crop_box]
    x0, y0, x1, y1 = vals
    if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
        raise ValueError("crop_box coordinates must satisfy 0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0.")
    return (x0, y0, x1, y1)


def _apply_grid_overlay(pil_img: Any) -> Any:
    from PIL import Image, ImageDraw

    base = pil_img.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    w, h = base.size
    line_color = (220, 40, 40, 110)
    label_bg = (255, 255, 255, 195)
    label_fg = (180, 20, 20, 235)
    for i in range(1, 10):
        frac = i / 10.0
        x = int(round(w * frac))
        y = int(round(h * frac))
        draw.line([(x, 0), (x, h)], fill=line_color, width=1)
        draw.line([(0, y), (w, y)], fill=line_color, width=1)
        lbl = f"{frac:.1f}"
        draw.rectangle([x + 2, 2, x + 28, 16], fill=label_bg)
        draw.text((x + 4, 3), lbl, fill=label_fg)
        draw.rectangle([2, y + 2, 28, y + 16], fill=label_bg)
        draw.text((4, y + 3), lbl, fill=label_fg)
    return Image.alpha_composite(base, overlay).convert("RGB")


def _encode_pil_jpeg(pil_img: Any, *, max_dim: int = _VISUAL_MAX_DIM, max_bytes: int = _VISUAL_MAX_BYTES) -> tuple[bytes, int, int]:
    from PIL import Image

    img = pil_img
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        img = bg
    elif img.mode != "RGB":
        img = img.convert("RGB")

    w, h = img.size
    if max(w, h) > max_dim:
        scale = max_dim / float(max(w, h))
        img = img.resize((max(1, int(round(w * scale))), max(1, int(round(h * scale)))), Image.LANCZOS)

    data = b""
    for quality in (88, 78, 68):
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        data = buf.getvalue()
        if len(data) <= max_bytes:
            break
    if len(data) > max_bytes:
        w2, h2 = img.size
        img = img.resize((max(1, int(w2 * 0.75)), max(1, int(h2 * 0.75))), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=75, optimize=True)
        data = buf.getvalue()
    return data, int(img.size[0]), int(img.size[1])


def _render_visual_jpeg(
    target: Path,
    *,
    page: int | None,
    crop_box: tuple[float, float, float, float] | None,
    dpi: int | None,
    grid_overlay: bool,
) -> tuple[bytes, int, int, dict[str, Any]]:
    ext = target.suffix.lower()
    fsize = target.stat().st_size
    if fsize > _VISUAL_MAX_INPUT_BYTES:
        raise ValueError(
            f"Visual file exceeds {_VISUAL_MAX_INPUT_BYTES // (1024 * 1024)} MiB input limit ({fsize} bytes)."
        )
    if ext == ".pdf":
        try:
            import pymupdf as fitz
        except ImportError:
            try:
                import fitz  # type: ignore[no-redef]
            except ImportError as exc:
                raise RuntimeError("PDF 视觉精读需要 pymupdf（当前环境未安装）。") from exc

        eff_dpi = int(dpi) if dpi is not None else (_VISUAL_DEFAULT_CROP_DPI if crop_box else _VISUAL_DEFAULT_FULL_DPI)
        eff_dpi = max(_VISUAL_MIN_DPI, min(_VISUAL_MAX_DPI, eff_dpi))
        with fitz.open(str(target)) as doc:
            if doc.is_encrypted and not doc.authenticate(""):
                raise ValueError("PDF is password-protected and cannot be inspected.")
            total = len(doc)
            if total <= 0:
                raise ValueError("PDF has no pages.")
            pno = 1 if page is None else int(page)
            if pno < 1 or pno > total:
                raise ValueError(f"page must be between 1 and {total} (got {pno}).")
            pg = doc[pno - 1]
            rect = pg.rect
            clip = None
            if crop_box is not None:
                x0, y0, x1, y1 = crop_box
                clip = fitz.Rect(
                    rect.x0 + rect.width * x0,
                    rect.y0 + rect.height * y0,
                    rect.x0 + rect.width * x1,
                    rect.y0 + rect.height * y1,
                )
                target_w = max(float(clip.width), 1.0)
                target_h = max(float(clip.height), 1.0)
            else:
                target_w = max(float(rect.width), 1.0)
                target_h = max(float(rect.height), 1.0)
            scale = min(eff_dpi / 72.0, _VISUAL_MAX_DIM / max(target_w, target_h))
            pix = pg.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, colorspace=fitz.csRGB, alpha=False)
            try:
                if grid_overlay:
                    from PIL import Image

                    pil_im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                    pil_im = _apply_grid_overlay(pil_im)
                    data, w, h = _encode_pil_jpeg(pil_im)
                else:
                    data = pix.tobytes("jpeg", jpg_quality=88)
                    w, h = int(pix.width), int(pix.height)
                    if len(data) > _VISUAL_MAX_BYTES:
                        from PIL import Image

                        pil_im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                        data, w, h = _encode_pil_jpeg(pil_im)
            finally:
                pix = None
        return data, w, h, {"doc_type": "pdf", "page": pno, "total_pages": total, "dpi": eff_dpi}

    if ext in _SUPPORTED_IMAGE_EXTS:
        from PIL import Image

        try:
            with Image.open(target) as im:
                w0, h0 = im.size
                if w0 <= 0 or h0 <= 0:
                    raise ValueError(f"Invalid image dimensions: {w0}x{h0}.")
                if w0 * h0 > _VISUAL_MAX_IMAGE_PIXELS:
                    raise ValueError(
                        f"Image exceeds {_VISUAL_MAX_IMAGE_PIXELS:,} pixel limit ({w0}x{h0} = {w0 * h0:,} px)."
                    )
                work = im.copy()
        except Image.DecompressionBombError as exc:
            raise ValueError(f"Image exceeds safe pixel decompression limit: {exc}") from exc
        if crop_box is not None:
            x0, y0, x1, y1 = crop_box
            w0, h0 = work.size
            box = (
                int(round(w0 * x0)),
                int(round(h0 * y0)),
                max(int(round(w0 * x1)), int(round(w0 * x0)) + 1),
                max(int(round(h0 * y1)), int(round(h0 * y0)) + 1),
            )
            work = work.crop(box)
        if grid_overlay:
            work = _apply_grid_overlay(work)
        data, w, h = _encode_pil_jpeg(work)
        return data, w, h, {"doc_type": "image", "page": None, "total_pages": None, "dpi": None}

    raise ValueError(f"Unsupported visual file type: {ext or '(none)'}")


def _call_flash_vlm(
    cfg: dict[str, Any],
    *,
    jpeg_bytes: bytes,
    question: str,
    max_tokens: int = 2048,
) -> tuple[str, dict[str, Any], int]:
    base_url = str(cfg.get("baseUrl") or cfg.get("apiBase") or "").rstrip("/")
    model = str(cfg.get("model") or "").strip()
    api_key = str(cfg.get("apiKey") or "").strip()
    if not base_url or not model:
        raise RuntimeError("轻量小模型未配置完整（缺少 baseUrl 或 model）。")

    url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    b64 = base64.b64encode(jpeg_bytes).decode("ascii")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    timeout_s = ai_reviewer.resolve_llm_timeout(cfg)

    def _post(include_thinking_flag: bool) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": question},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    ],
                },
            ],
            "temperature": 0,
        }
        if max_tokens is not None and int(max_tokens) > 0:
            payload["max_tokens"] = int(max_tokens)
        if include_thinking_flag:
            payload["enable_thinking"] = False
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        open_kwargs: dict[str, Any] = {"timeout": timeout_s} if timeout_s is not None else {}
        with urllib.request.urlopen(req, **open_kwargs) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))

    def _read_http_error(exc: urllib.error.HTTPError) -> str:
        try:
            return exc.read().decode("utf-8", errors="replace")[:400]
        except Exception:
            return ""

    t0 = time.perf_counter()
    try:
        body = _post(include_thinking_flag=True)
    except urllib.error.HTTPError as exc:
        err_text = _read_http_error(exc)
        if exc.code == 400 and "enable_thinking" in err_text:
            try:
                body = _post(include_thinking_flag=False)
            except urllib.error.HTTPError as exc2:
                err_text2 = _read_http_error(exc2)
                raise RuntimeError(f"视觉小模型请求失败 (HTTP {exc2.code}): {err_text2 or exc2.reason}") from exc2
        else:
            raise RuntimeError(f"视觉小模型请求失败 (HTTP {exc.code}): {err_text or exc.reason}") from exc
    elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
    choices = body.get("choices") or []
    msg = (choices[0].get("message") or {}) if choices and isinstance(choices[0], dict) else {}
    answer = str(msg.get("content") or "").strip()
    if not answer and msg.get("reasoning_content"):
        answer = str(msg.get("reasoning_content") or "").strip()
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    return answer, usage, elapsed_ms


def inspect_visual_impl(
    path: str,
    question: str,
    *,
    project_root: Path,
    state_dir: Path,
    blocked_roots: tuple[Path, ...] = (),
    path_guard: Callable[[Path, str], Path] | None = None,
    page: int | None = None,
    crop_box: list[float] | tuple[float, ...] | None = None,
    dpi: int | None = None,
    grid_overlay: bool = False,
    cache_dir: Path | None = None,
    cleanup_fn: Callable[[Path], None] | None = None,
    write_bytes_fn: Callable[[Path, bytes, bool], None] | None = None,
    issuer: str | None = None,
    create_download_ticket: Callable[..., str] | None = None,
) -> dict[str, Any]:
    clean_q = str(question or "").strip()
    if not clean_q:
        raise ValueError("question cannot be empty.")

    ready, cfg, reason = ai_reviewer.is_flash_model_ready(state_dir)
    if not ready or cfg is None:
        raise RuntimeError(f"请先在控制台配置并测通轻量小模型（当前状态: {reason or 'not_ready'}）。")

    target = _resolve_target_path(
        path,
        project_root=project_root,
        blocked_roots=blocked_roots,
        path_guard=path_guard,
    )
    norm_crop = _validate_crop_box(crop_box)
    jpeg_bytes, width, height, render_meta = _render_visual_jpeg(
        target,
        page=page,
        crop_box=norm_crop,
        dpi=dpi,
        grid_overlay=bool(grid_overlay),
    )

    answer, usage, elapsed_ms = _call_flash_vlm(cfg, jpeg_bytes=jpeg_bytes, question=clean_q)
    result: dict[str, Any] = {
        "ok": True,
        "path": str(target),
        "doc_type": render_meta["doc_type"],
        "page": render_meta["page"],
        "total_pages": render_meta["total_pages"],
        "dpi": render_meta["dpi"],
        "crop_box": list(norm_crop) if norm_crop is not None else None,
        "grid_overlay": bool(grid_overlay),
        "width": width,
        "height": height,
        "bytes": len(jpeg_bytes),
        "model": str(cfg.get("model") or ""),
        "elapsed_ms": elapsed_ms,
        "usage": usage,
        "answer": answer,
    }

    if cache_dir is not None and issuer and callable(create_download_ticket):
        try:
            if callable(cleanup_fn):
                cleanup_fn(cache_dir)
            cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            tag = f"p{render_meta['page']}" if render_meta["page"] is not None else "img"
            out_file = cache_dir / f"visual-{tag}-{uuid.uuid4().hex[:12]}.jpg"
            if callable(write_bytes_fn):
                write_bytes_fn(out_file, jpeg_bytes, False)
            else:
                out_file.write_bytes(jpeg_bytes)
            try:
                ticket = create_download_ticket(str(out_file), _VISUAL_DOWNLOAD_TTL, max_uses=_VISUAL_MAX_USES)
                actual_uses = _VISUAL_MAX_USES
            except TypeError:
                ticket = create_download_ticket(str(out_file), _VISUAL_DOWNLOAD_TTL)
                actual_uses = 1
            url = f"{issuer}/download/{ticket}"
            result.update({
                "download_url": url,
                "expires_in_seconds": _VISUAL_DOWNLOAD_TTL,
                "max_uses": actual_uses,
                "example_curl": f"curl -fsSL -o visual_{tag}.jpg {shlex.quote(url)}",
            })
        except Exception:
            logging.getLogger(__name__).warning("Failed to persist inspect_visual download preview", exc_info=True)

    return result
