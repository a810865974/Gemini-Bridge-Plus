"""Read-only universal Chrome CDP tab listing and page reader (text + Flash VLM visual).

Reuses the existing local Chrome CDP endpoint (default port 9222) without stealing
focus or switching Windows virtual desktops. Never accesses cookies, localStorage,
or password inputs, and blocks sensitive authentication/banking origins by default.
"""
from __future__ import annotations

import asyncio
import base64
import logging
from pathlib import Path
import shlex
from typing import Any, Callable
from urllib.parse import urlparse
import uuid

from . import ai_reviewer, redactor, visual_inspector
from .gemini_web.cdp_client import DEFAULT_CDP_PORT, CdpError, CdpSession, list_targets
from .multi_engine.config import get_multi_engine_config
from .text_question_filter import filter_text_by_question
from .visual_download import (
    DEFAULT_VISUAL_DOWNLOAD_TTL,
    DEFAULT_VISUAL_MAX_USES,
    persist_visual_download,
    prepare_visual_cache,
)

_BLOCKED_SCHEMES = frozenset({"chrome", "chrome-extension", "edge", "about", "devtools", "file", "view-source"})
_BLOCKED_HOST_SUFFIXES = (
    "accounts.google.com",
    "login.microsoftonline.com",
    "login.live.com",
    "appleid.apple.com",
    "signin.aws.amazon.com",
    "1password.com",
    "bitwarden.com",
    "lastpass.com",
    "dashlane.com",
    "paypal.com",
    "stripe.com",
    "alipay.com",
    "tenpay.com",
    "icbc.com.cn",
    "ccb.com",
    "cmbchina.com",
    "abchina.com",
    "boc.cn",
    "bankofchina.com",
)
_BLOCKED_PATH_HINTS = ("/signin", "/login", "/oauth", "/auth/login", "/checkout", "/pay/")

_EXTRACT_TEXT_JS = r"""
(() => {
  const skipTags = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'SVG', 'CANVAS', 'TEMPLATE', 'IFRAME']);
  const isVisible = el => {
    if (!el || !el.getBoundingClientRect) return false;
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden' || s.opacity === '0') return false;
    if (s.display === 'contents') return true;
    const r = el.getBoundingClientRect();
    return r.width > 0 || r.height > 0;
  };
  const chunks = [];
  const walk = (root, depth) => {
    if (!root || depth > 48) return;
    const children = root.childNodes || [];
    for (const node of children) {
      if (node.nodeType === 3) {
        const t = (node.nodeValue || '').replace(/\s+/g, ' ').trim();
        if (t) chunks.push(t);
      } else if (node.nodeType === 1) {
        const tag = node.tagName;
        if (skipTags.has(tag)) continue;
        if (tag === 'INPUT' && String(node.type || '').toLowerCase() === 'password') continue;
        if (node.getAttribute && node.getAttribute('aria-hidden') === 'true') continue;
        if (!isVisible(node)) continue;
        if (tag === 'SLOT' && typeof node.assignedNodes === 'function') {
          const assigned = node.assignedNodes({ flatten: true });
          if (assigned && assigned.length) {
            for (const an of assigned) {
              if (an.nodeType === 3) {
                const t = (an.nodeValue || '').replace(/\s+/g, ' ').trim();
                if (t) chunks.push(t);
              } else if (an.nodeType === 1) {
                walk(an, depth + 1);
              }
            }
          } else {
            walk(node, depth + 1);
          }
        } else if (node.shadowRoot) {
          walk(node.shadowRoot, depth + 1);
        } else {
          walk(node, depth + 1);
        }
        if (/^(P|DIV|LI|TR|H[1-6]|SECTION|ARTICLE|BLOCKQUOTE|PRE|BR)$/.test(tag)) {
          chunks.push('\n');
        }
      }
    }
  };
  const mainRoot = document.querySelector('main, [role="main"], article') || document.body;
  walk(mainRoot, 0);
  if (!chunks.length && mainRoot !== document.body) {
    walk(document.body, 0);
  }
  let text = chunks
    .join(' ')
    .replace(/[ \t]*\n[ \t]*/g, '\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
  if (!text) {
    text = String((mainRoot && mainRoot.innerText) || (document.body && document.body.innerText) || '')
      .replace(/\n{3,}/g, '\n\n')
      .trim();
  }
  return {
    title: document.title || '',
    url: location.href || '',
    text,
  };
})()
"""


def _resolve_cdp_port(port: int | None, state_dir: Path | None) -> int:
    if port is not None and int(port) > 0:
        return int(port)
    if state_dir is not None:
        try:
            cfg = get_multi_engine_config(state_dir)
            p = int(cfg.get("geminiWebPort") or DEFAULT_CDP_PORT)
            if p > 0:
                return p
        except Exception:
            pass
    return DEFAULT_CDP_PORT


def check_url_read_allowed(url: str) -> tuple[bool, str]:
    raw = str(url or "").strip()
    if not raw:
        return False, "empty_url"
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme in _BLOCKED_SCHEMES or scheme not in ("http", "https"):
        return False, f"blocked_scheme:{scheme or 'none'}"
    host = (parsed.hostname or "").lower()
    if not host:
        return False, "missing_host"
    for suffix in _BLOCKED_HOST_SUFFIXES:
        if host == suffix or host.endswith("." + suffix):
            return False, f"sensitive_host:{suffix}"
    path = (parsed.path or "").lower()
    for hint in _BLOCKED_PATH_HINTS:
        if hint in path:
            return False, f"sensitive_path:{hint}"
    return True, ""


async def list_browser_tabs_impl(
    *,
    port: int | None = None,
    state_dir: Path | None = None,
    timeout: float = 3.0,
) -> dict[str, Any]:
    cdp_port = _resolve_cdp_port(port, state_dir)
    targets = await list_targets(cdp_port, timeout=timeout)
    tabs: list[dict[str, Any]] = []
    for t in targets:
        if t.get("type") != "page":
            continue
        url = str(t.get("url") or "")
        allowed, reason = check_url_read_allowed(url)
        tabs.append({
            "tab_id": str(t.get("id") or ""),
            "title": str(t.get("title") or ""),
            "url": url,
            "readable": allowed,
            "block_reason": "" if allowed else reason,
        })
    return {
        "ok": True,
        "port": cdp_port,
        "count": len(tabs),
        "tabs": tabs,
    }


def _persist_visual_preview(
    *,
    clean_id: str,
    jpeg_bytes: bytes,
    cache_dir: Path,
    cleanup_fn: Callable[[Path], None] | None,
    write_bytes_fn: Callable[[Path, bytes, bool], None] | None,
    issuer: str,
    create_download_ticket: Callable[..., str],
) -> dict[str, Any]:
    prepare_visual_cache(cache_dir, cleanup_fn=cleanup_fn)
    _, ticket, actual_uses = persist_visual_download(
        cache_dir,
        f"tab-{clean_id[:8]}-{uuid.uuid4().hex[:8]}.jpg",
        jpeg_bytes,
        create_download_ticket=create_download_ticket,
        ttl=DEFAULT_VISUAL_DOWNLOAD_TTL,
        max_uses=DEFAULT_VISUAL_MAX_USES,
        write_bytes_fn=write_bytes_fn,
    )
    dl_url = f"{issuer}/download/{ticket}"
    return {
        "download_url": dl_url,
        "expires_in_seconds": DEFAULT_VISUAL_DOWNLOAD_TTL,
        "max_uses": actual_uses,
        "example_curl": f"curl -fsSL -o tab_shot.jpg {shlex.quote(dl_url)}",
    }


async def _build_text_tab_response(
    *,
    full_text: str,
    page_title: str,
    actual_url: str,
    cdp_port: int,
    clean_id: str,
    clean_q: str,
    start_char: int,
    max_chars: int,
    state_dir: Path | None,
) -> dict[str, Any]:
    sc = max(0, int(start_char or 0))
    mc = max(500, min(100_000, int(max_chars or 24_000)))
    base = {
        "ok": True,
        "mode": "text",
        "port": cdp_port,
        "tab_id": clean_id,
        "title": page_title,
        "url": actual_url,
    }
    if not clean_q:
        sliced = full_text[sc : sc + mc]
        truncated = (sc + mc) < len(full_text)
        return {
            **base,
            "total_chars": len(full_text),
            "start_char": sc,
            "next_char": (sc + len(sliced)) if truncated else None,
            "truncated": truncated,
            "content": sliced,
        }
    filtered = await asyncio.to_thread(
        filter_text_by_question,
        full_text,
        question=clean_q,
        state_dir=state_dir,
        start_char=sc,
        max_return_chars=mc,
        raw_fallback_chars=mc,
        source_label=page_title or actual_url,
    )
    return {**base, **filtered}


async def _attach_tab_state_guards(sess: Any) -> None:
    if hasattr(sess, "on_event") and hasattr(sess, "fail_pending"):
        sess.on_event("Inspector.targetCrashed", lambda _p: sess.fail_pending(CdpError("Browser tab crashed (renderer unresponsive).")))
        sess.on_event("Inspector.detached", lambda p: sess.fail_pending(CdpError(f"Browser tab detached ({p.get('reason') or 'closed'}).")))
        sess.on_event("Page.javascriptDialogOpening", lambda p: sess.fail_pending(CdpError(f"Browser tab blocked by JS dialog ({p.get('type') or 'dialog'}).")))
    if not hasattr(sess, "send"):
        return
    try:
        await sess.send("Page.enable", timeout=3.0)
    except CdpError as exc:
        if "timed out" in str(exc).lower():
            raise CdpError("Browser tab unresponsive (blocked by modal dialog or hung renderer).") from exc
    except Exception:
        pass


async def read_browser_tab_impl(
    tab_id: str,
    *,
    mode: str = "text",
    question: str = "",
    start_char: int = 0,
    max_chars: int = 24_000,
    port: int | None = None,
    state_dir: Path | None = None,
    cache_dir: Path | None = None,
    cleanup_fn: Callable[[Path], None] | None = None,
    write_bytes_fn: Callable[[Path, bytes, bool], None] | None = None,
    issuer: str | None = None,
    create_download_ticket: Callable[..., str] | None = None,
    timeout: float = 0.0,
) -> dict[str, Any]:
    clean_id = str(tab_id or "").strip()
    if not clean_id:
        raise ValueError("tab_id is required.")
    clean_mode = str(mode or "text").strip().lower()
    if clean_mode not in ("text", "visual"):
        raise ValueError("mode must be 'text' or 'visual'.")
    clean_q = str(question or "").strip()
    if clean_mode == "visual" and not clean_q:
        raise ValueError("question is required when mode='visual'.")

    cdp_port = _resolve_cdp_port(port, state_dir)
    op_timeout: float | None = float(timeout) if (timeout and float(timeout) > 0.0) else None
    list_t = 5.0 if op_timeout is None else min(5.0, op_timeout)
    conn_t = 8.0 if op_timeout is None else min(8.0, op_timeout)
    targets = await list_targets(cdp_port, timeout=list_t)
    target = next((t for t in targets if t.get("type") == "page" and str(t.get("id") or "") == clean_id), None)
    if target is None:
        raise LookupError(f"Browser tab not found on port {cdp_port}: {clean_id}")

    url = str(target.get("url") or "")
    if url.lower().startswith("chrome-error://"):
        raise CdpError(f"Browser tab failed to load ({url}).")
    allowed, reason = check_url_read_allowed(url)
    if not allowed:
        raise PermissionError(f"Reading this page is blocked for privacy/security ({reason}): {url}")
    ws_url = str(target.get("webSocketDebuggerUrl") or "")
    if not ws_url:
        raise CdpError(f"Tab {clean_id} has no WebSocket debugger URL.")

    text_payload: tuple[str, str, str] | None = None
    sess = CdpSession(ws_url)
    await sess.connect(timeout=conn_t)
    try:
        await _attach_tab_state_guards(sess)
        if clean_mode == "text":
            data = await sess.eval(_EXTRACT_TEXT_JS, timeout=op_timeout)
            if not isinstance(data, dict):
                raise CdpError("Failed to extract page text from tab.")
            actual_url = str(data.get("url") or url)
            allowed2, reason2 = check_url_read_allowed(actual_url)
            if not allowed2:
                raise PermissionError(f"Reading this page is blocked for privacy/security ({reason2}): {actual_url}")
            text_payload = (
                str(data.get("text") or ""),
                str(data.get("title") or target.get("title") or ""),
                actual_url,
            )
        else:
            # mode == "visual": silent CDP screenshot -> Flash VLM
            if state_dir is None:
                raise RuntimeError("state_dir is required for visual browser inspection.")
            ready, cfg, vlm_reason = ai_reviewer.is_flash_model_ready(state_dir)
            if not ready or cfg is None:
                raise RuntimeError(f"请先在控制台配置并测通轻量小模型（当前状态: {vlm_reason or 'not_ready'}）。")

            async def _verify_live_page() -> tuple[str, str]:
                meta = await sess.eval("({url: location.href, title: document.title})", timeout=op_timeout)
                if not isinstance(meta, dict):
                    raise CdpError("Failed to verify live browser tab URL for visual inspection.")
                live_url = str(meta.get("url") or "").strip()
                if not live_url:
                    raise CdpError("Browser tab returned empty URL for visual inspection.")
                ok_live, reason_live = check_url_read_allowed(live_url)
                if not ok_live:
                    raise PermissionError(f"Reading this page is blocked for privacy/security ({reason_live}): {live_url}")
                return live_url, str(meta.get("title") or "")

            before_url, _ = await _verify_live_page()
            shot = await sess.send("Page.captureScreenshot", {"format": "jpeg", "quality": 85}, timeout=op_timeout)
            raw_b64 = str((shot or {}).get("data") or "")
            if not raw_b64:
                raise CdpError("Page.captureScreenshot returned empty image data.")
            actual_url, actual_title = await _verify_live_page()
            if actual_url != before_url:
                raise PermissionError(
                    f"Browser tab navigated during visual capture ({before_url} -> {actual_url}); screenshot discarded."
                )
            jpeg_bytes = base64.b64decode(raw_b64)
    finally:
        await sess.close()

    if text_payload is not None:
        full_text, page_title, actual_url = text_payload
        return await _build_text_tab_response(
            full_text=full_text,
            page_title=page_title,
            actual_url=actual_url,
            cdp_port=cdp_port,
            clean_id=clean_id,
            clean_q=clean_q,
            start_char=start_char,
            max_chars=max_chars,
            state_dir=state_dir,
        )

    safe_visual_q = redactor.redact_text(clean_q, state_dir=state_dir)
    answer, usage, elapsed_ms = await asyncio.to_thread(
        visual_inspector._call_flash_vlm,
        cfg,
        jpeg_bytes=jpeg_bytes,
        question=safe_visual_q,
    )
    out: dict[str, Any] = {
        "ok": True,
        "mode": "visual",
        "port": cdp_port,
        "tab_id": clean_id,
        "title": actual_title or str(target.get("title") or ""),
        "url": actual_url,
        "bytes": len(jpeg_bytes),
        "model": str(cfg.get("model") or ""),
        "elapsed_ms": elapsed_ms,
        "usage": usage,
        "answer": answer,
    }
    if cache_dir is not None and issuer and callable(create_download_ticket):
        try:
            out.update(
                await asyncio.to_thread(
                    _persist_visual_preview,
                    clean_id=clean_id,
                    jpeg_bytes=jpeg_bytes,
                    cache_dir=cache_dir,
                    cleanup_fn=cleanup_fn,
                    write_bytes_fn=write_bytes_fn,
                    issuer=issuer,
                    create_download_ticket=create_download_ticket,
                )
            )
        except Exception:
            logging.getLogger(__name__).warning("Failed to persist browser_read_tab preview", exc_info=True)
    return out
