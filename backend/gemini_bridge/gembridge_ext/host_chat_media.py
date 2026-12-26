"""Host chat image materialization (CDP Cookie + httpx download & in-page blob/data fallback)."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from pathlib import Path
import re
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

import httpx

from .chat_transcripts import _MAX_FILE_BYTES, _MAX_MEDIA_BYTES, save_chat_file_bytes, save_chat_media_bytes
from .gemini_web.cdp_client import CdpSession

logger = logging.getLogger(__name__)

_MAX_SYNC_MEDIA_ITEMS = 8
_MAX_MEDIA_EDGE_PX = 1280
_GEMINI_REFERER = "https://gemini.google.com/"
_ALLOWED_MEDIA_HOST_SUFFIXES = ("googleusercontent.com", "google.com", "gstatic.com")
_DATA_URL_RE = re.compile(r"^data:image/(webp|png|jpeg|jpg);base64,([A-Za-z0-9+/=\s]+)$", re.IGNORECASE)
_GOOGLE_IMG_HOST_RE = re.compile(r"^(?:.+\.)?googleusercontent\.com$|^lh\d+\.google\.com$", re.IGNORECASE)
_GOOGLE_IMG_SIZE_RE = re.compile(r"=(?:[swh]\d+)(?:-[a-z0-9]+)*$", re.IGNORECASE)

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


async def _cookie_header_for_url(sess: CdpSession, url: str, timeout: float) -> dict[str, str]:
    cookie_res = await sess.send("Network.getCookies", {"urls": [url]}, timeout=min(1.5, timeout))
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
    return headers


def _high_res_media_candidates(src: str) -> list[str]:
    """Upgrade Google thumbnail URLs (suffix replacement or bare /gg/ paths) to full/high-res with fallback."""
    try:
        parsed = urlparse(src)
    except ValueError:
        return [src]
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not _GOOGLE_IMG_HOST_RE.match(host):
        return [src]
    path = parsed.path or ""
    tail = path.rsplit("/", 1)[-1]
    m = _GOOGLE_IMG_SIZE_RE.search(path)
    if m:
        suffix = m.group(0).lower()
        if suffix == "=s0" or suffix.startswith("=s0-"):
            return [src]
        prefix = path[: m.start()]
    elif path.startswith(("/gg/", "/gg-dl/")) and tail and "=" not in tail:
        prefix = path
    else:
        return [src]
    out: list[str] = []
    for target in ("=s0", "=s2048"):
        candidate = urlunparse(parsed._replace(path=f"{prefix}{target}"))
        if candidate != src and candidate not in out:
            out.append(candidate)
    out.append(src)
    return out


async def _fetch_https_image_once(
    client: httpx.AsyncClient, sess: CdpSession, src: str, timeout: float
) -> tuple[bytes, str] | None:
    cur_url = src
    for _ in range(4):
        if not _is_allowed_media_https_url(cur_url):
            return None
        headers = await _cookie_header_for_url(sess, cur_url, timeout)
        async with client.stream("GET", cur_url, headers=headers) as resp:
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = str(resp.headers.get("location") or "").strip()
                if not loc:
                    return None
                cur_url = urljoin(cur_url, loc)
                continue
            try:
                clen = int(resp.headers.get("content-length") or 0)
            except ValueError:
                clen = 0
            if resp.status_code != 200 or clen > _MAX_MEDIA_BYTES:
                return None
            content = bytearray()
            async for chunk in resp.aiter_bytes(chunk_size=65536):
                if len(content) + len(chunk) > _MAX_MEDIA_BYTES:
                    return None
                content.extend(chunk)
            raw = bytes(content)
            ext = _detect_image_ext(raw)
            return (raw, ext) if ext else None
    return None


async def _fetch_https_image(sess: CdpSession, src: str, timeout: float) -> tuple[bytes, str] | None:
    if not _is_allowed_media_https_url(src):
        return None
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=True) as client:
        for candidate in _high_res_media_candidates(src):
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            per_try = min(12.0, remaining)
            try:
                fetched = await asyncio.wait_for(
                    _fetch_https_image_once(client, sess, candidate, per_try), per_try,
                )
            except Exception:
                continue
            if fetched is not None:
                return fetched
    return None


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
        # Retain completed items if another image consumes the remaining budget.
        saved_items = turn.setdefault("media", [])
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
                    timeout = max(0.5, min(18.0, deadline - loop.time()))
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


_CANVAS_EXPORT_JS = r"""
async (indices, budget, maxBytes) => {
    const end = performance.now() + budget;
    const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden';
    const label = el => [el.innerText, el.title, el.getAttribute('aria-label')].filter(Boolean).join(' ');
    const find = (root, selector, pattern) => [...root.querySelectorAll(selector)]
        .find(el => visible(el) && !el.disabled && pattern.test(label(el)));
    const buttons = 'button,[role="button"]';
    const exportButton = () => find(document, buttons, /导出|\bExport\b/i);
    const menuItems = '[role="menuitem"],.mat-mdc-menu-item,[role="menu"] button,.cdk-overlay-pane button,[role="option"]';
    const wait = async (probe, ms) => {
        const until = Math.min(end, performance.now() + ms);
        while (performance.now() < until) {
            const value = probe();
            if (value) return value;
            await new Promise(resolve => setTimeout(resolve, 50));
        }
    };
    const roots = [...document.querySelectorAll('model-response')];
    const sel = '[data-message-author-role="model"],[data-test-id*="model-response"]';
    if (!roots.length) roots.push(...[...document.querySelectorAll(sel)].filter(n => !n.parentElement?.closest(sel)));
    const targets = [];
    for (let i = indices.length - 1; i >= 0; i--) {
        const root = roots[indices[i] ?? roots.length - indices.length + i];
        if (!root) continue;
        const card = root.querySelector('immersive-entry-chip,canvas-entry-chip,[data-test-id*="canvas-card"],.canvas-card')
            || find(root, buttons, /\bCanvas\b|画布/i);
        if (card) targets.push([i, card.querySelector(buttons) || card]);
    }
    const results = [];
    for (const [index, card] of targets) {
        if (performance.now() >= end - 300) break;
        card.click();
        await new Promise(resolve => setTimeout(resolve, 180));
        const button = await wait(exportButton, 1300);
        if (!button) continue;
        const proto = HTMLAnchorElement.prototype;
        const ownClick = Object.getOwnPropertyDescriptor(proto, 'click');
        const create = URL.createObjectURL, click = proto.click;
        const blobs = new Map();
        let capture;
        function hookCreate(blob) {
            const url = create.call(this, blob);
            if (blob instanceof Blob) blobs.set(url, blob);
            return url;
        }
        function hookClick(...args) {
            const blob = blobs.get(this.href);
            if (!blob || !this.hasAttribute('download')) return click.apply(this, args);
            capture = {blob, name: this.download};
        }
        try {
            URL.createObjectURL = hookCreate;
            proto.click = hookClick;
            if (proto.click !== hookClick || URL.createObjectURL !== hookCreate) break;
            const existing = new Set([...document.querySelectorAll(buttons)].filter(visible));
            button.click();
            const item = await wait(() => capture || find(document, menuItems, /下载代码|\bDownload\b/i)
                || [...document.querySelectorAll(buttons)].find(el => !existing.has(el) && visible(el)
                    && /下载代码|\bDownload\b/i.test(label(el))), 850);
            if (!item) break;
            if (!capture) item.click();
            if (!await wait(() => capture, 1700)) break;
        } finally {
            if (URL.createObjectURL === hookCreate) URL.createObjectURL = create;
            if (proto.click === hookClick) {
                if (ownClick) Object.defineProperty(proto, 'click', ownClick);
                else delete proto.click;
            }
        }
        if (!capture.blob.size || capture.blob.size > maxBytes) continue;
        const data = await new Promise(resolve => {
            const reader = new FileReader();
            reader.onloadend = () => resolve(reader.result);
            reader.readAsDataURL(capture.blob);
        });
        if (data) results.push({index, name: capture.name, data: data.split(',').pop()});
    }
    return results;
}
"""


async def materialize_canvas_files(
    sess: CdpSession, state_dir: Path, turns: list[dict[str, Any]], deadline: float,
) -> None:
    remaining = deadline - asyncio.get_running_loop().time()
    if not turns or remaining <= 0.5:
        return
    indices = json.dumps([turn.get("responseIndex") for turn in turns])
    expr = f"({_CANVAS_EXPORT_JS})({indices}, {int(remaining * 1000) - 450}, {_MAX_FILE_BYTES})"
    results = await sess.eval(expr, await_promise=True, timeout=remaining)
    if not isinstance(results, list):
        return
    for result in results:
        try:
            index = result["index"]
            if not 0 <= index < len(turns):
                continue
            data = base64.b64decode(result["data"], validate=True)
            name = re.split(r"[/\\]", result["name"])[-1].strip()
            ext = Path(name).suffix.lower().lstrip(".")
            if not ext and data[:256].removeprefix(b"\xef\xbb\xbf").lstrip().lower().startswith((b"<!doctype html", b"<html")):
                ext = "html"
                name = (name or "Canvas") + ".html"
            path = save_chat_file_bytes(state_dir, data, ext)
            turns[index].setdefault("media", []).append(
                {"role": "assistant", "kind": "file", "path": path, "alt": name, "ext": ext}
            )
        except (ValueError, TypeError, KeyError, OSError) as exc:
            logger.debug("canvas file skipped: %s", type(exc).__name__)
