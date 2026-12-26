"""Host chat image materialization (CDP Cookie + httpx download & in-page blob/data fallback)."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlparse

import httpx

from .chat_transcripts import _MAX_MEDIA_BYTES, save_chat_media_bytes
from .gemini_web.cdp_client import CdpSession

logger = logging.getLogger(__name__)

_MAX_SYNC_MEDIA_ITEMS = 8
_MAX_MEDIA_EDGE_PX = 1280
_GEMINI_REFERER = "https://gemini.google.com/"
_ALLOWED_MEDIA_HOST_SUFFIXES = ("googleusercontent.com", "google.com", "gstatic.com")
_DATA_URL_RE = re.compile(r"^data:image/(webp|png|jpeg|jpg);base64,([A-Za-z0-9+/=\s]+)$", re.IGNORECASE)

_FETCH_IMAGE_DATA_URL_JS = r"""
async (src, maxEdge) => {
    const blobToDataUrl = (blob) => new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : '');
        reader.onerror = () => reject(new Error('read_failed'));
        reader.readAsDataURL(blob);
    });
    const resp = await fetch(src, src.startsWith('data:') ? undefined : { credentials: 'include' });
    if (!resp.ok) return null;
    const blob = await resp.blob();
    if (!blob || blob.size <= 0 || blob.size > 2000000) return null;
    try {
        if (typeof createImageBitmap === 'function') {
            const bmp = await createImageBitmap(blob);
            try {
                const scale = Math.min(1, maxEdge / Math.max(bmp.width || 1, bmp.height || 1));
                const w = Math.max(1, Math.round(bmp.width * scale));
                const h = Math.max(1, Math.round(bmp.height * scale));
                if (typeof OffscreenCanvas !== 'undefined') {
                    const oc = new OffscreenCanvas(w, h);
                    const ctx = oc.getContext('2d');
                    if (ctx) {
                        ctx.drawImage(bmp, 0, 0, w, h);
                        const outBlob = await oc.convertToBlob({ type: 'image/webp', quality: 0.82 });
                        if (outBlob && outBlob.size > 0) return await blobToDataUrl(outBlob);
                    }
                } else if (typeof document !== 'undefined') {
                    const cv = document.createElement('canvas');
                    cv.width = w;
                    cv.height = h;
                    const ctx = cv.getContext('2d');
                    if (ctx) {
                        ctx.drawImage(bmp, 0, 0, w, h);
                        const url = cv.toDataURL('image/webp', 0.82);
                        if (url && url.startsWith('data:image/')) return url;
                    }
                }
            } finally {
                if (typeof bmp.close === 'function') bmp.close();
            }
        }
    } catch (_) {}
    return await blobToDataUrl(blob);
}
"""


def _is_allowed_media_https_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        if parsed.port not in (None, 443) or parsed.username is not None:
            return False
    except ValueError:
        return False
    if parsed.scheme.lower() != "https" or "\\" in url:
        return False
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False
    return any(host == suffix or host.endswith(f".{suffix}") for suffix in _ALLOWED_MEDIA_HOST_SUFFIXES)


def _decode_data_url_image(data_url: Any) -> tuple[bytes, str] | None:
    if not isinstance(data_url, str) or len(data_url) > 4 * ((_MAX_MEDIA_BYTES + 2) // 3) + 64:
        return None
    m = _DATA_URL_RE.match(data_url.strip())
    if not m:
        return None
    ext = m.group(1).lower()
    if ext == "jpeg":
        ext = "jpg"
    try:
        raw = base64.b64decode(m.group(2), validate=True)
    except Exception:
        return None
    return (raw, ext) if 0 < len(raw) <= _MAX_MEDIA_BYTES and _detect_image_ext(raw) == ext else None


def _detect_image_ext(raw: bytes) -> str | None:
    if not raw:
        return None
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "webp"
    return None


async def _fetch_https_image(sess: CdpSession, src: str, timeout: float) -> tuple[bytes, str] | None:
    if not _is_allowed_media_https_url(src):
        return None
    cookie_res = await sess.send("Network.getCookies", {"urls": [src]}, timeout=min(1.5, timeout))
    cookies = cookie_res.get("cookies") if isinstance(cookie_res, dict) else None
    cookie_parts: list[str] = []
    if isinstance(cookies, list):
        for c in cookies:
            if not isinstance(c, dict):
                continue
            name = str(c.get("name") or "").strip()
            val = str(c.get("value") or "")
            if name:
                cookie_parts.append(f"{name}={val}")
    headers = {"Referer": _GEMINI_REFERER}
    if cookie_parts:
        headers["Cookie"] = "; ".join(cookie_parts)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=True) as client:
        async with client.stream("GET", src, headers=headers) as resp:
            if resp.status_code != 200 or int(resp.headers.get("content-length", 0)) > _MAX_MEDIA_BYTES:
                return None
            content = bytearray()
            async for chunk in resp.aiter_bytes(chunk_size=65536):
                if len(content) + len(chunk) > _MAX_MEDIA_BYTES:
                    return None
                content.extend(chunk)
    raw = bytes(content)
    ext = _detect_image_ext(raw)
    return (raw, ext) if ext else None


async def _fetch_inpage_image(sess: CdpSession, src: str, timeout: float) -> tuple[bytes, str] | None:
    expr = f"({_FETCH_IMAGE_DATA_URL_JS})({json.dumps(src)}, {_MAX_MEDIA_EDGE_PX})"
    data_url = await sess.eval(expr, await_promise=True, timeout=timeout)
    return _decode_data_url_image(data_url)


async def materialize_turn_media(
    sess: CdpSession,
    state_dir: Path,
    turns: list[dict[str, Any]],
    deadline: float,
) -> None:
    """Download extracted turn images (CDP Cookie + httpx for https; in-page for blob/data) to chat_media/."""
    loop = asyncio.get_running_loop()
    fetched = 0
    src_cache: dict[str, str] = {}
    for turn in turns:
        if not isinstance(turn, dict):
            continue
        raw_media = turn.pop("raw_media", None)
        if not isinstance(raw_media, list) or not raw_media:
            continue
        saved_items: list[dict[str, Any]] = []
        for item in raw_media:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "").strip().lower()
            src = str(item.get("src") or "").strip()
            if role not in ("user", "assistant") or not src:
                continue
            rel_path = src_cache.get(src)
            if rel_path is None:
                if fetched >= _MAX_SYNC_MEDIA_ITEMS or loop.time() >= deadline - 0.6:
                    continue
                fetched += 1
                try:
                    timeout = max(0.5, min(2.5, deadline - loop.time()))
                    lower_src = src.lower()
                    if lower_src.startswith("https://"):
                        decoded = await _fetch_https_image(sess, src, timeout)
                    elif lower_src.startswith(("blob:", "data:image/")):
                        decoded = await _fetch_inpage_image(sess, src, timeout)
                    else:
                        decoded = None
                    if decoded is None:
                        continue
                    rel_path = save_chat_media_bytes(state_dir, decoded[0], ext=decoded[1])
                    src_cache[src] = rel_path
                except Exception as exc:
                    logger.debug("host_chat_media skipped: %s", type(exc).__name__)
                    continue
            saved_items.append(
                {
                    "role": role,
                    "path": rel_path,
                    "alt": str(item.get("alt") or ""),
                    "width": item.get("width"),
                    "height": item.get("height"),
                }
            )
        if saved_items:
            turn["media"] = saved_items
