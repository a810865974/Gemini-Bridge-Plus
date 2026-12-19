"""Lightweight DOM-driven CDP driver for Microsoft Copilot Web (copilot.cloud.microsoft).

Reuses the existing local Chrome CDP instance (default port 9222) and reuses a
single persistent Copilot conversation tab by default (temporary_chat=False).
Never calls Page.bringToFront or foreground /json/new, preserving Windows
Virtual Desktop 2 isolation.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import time
from typing import Any, Callable
from urllib.parse import urlparse
from weakref import WeakKeyDictionary

from ..gemini_web.cdp_client import (
    DEFAULT_CDP_PORT,
    CdpError,
    CdpSession,
    create_tab,
    list_targets,
)

COPILOT_HOME_URL = "https://copilot.cloud.microsoft/"
_COPILOT_HOSTS = frozenset({"copilot.cloud.microsoft", "m365.cloud.microsoft", "copilot.microsoft.com"})
_SETTLE_GRACE_S = 1.2
_POLL_INTERVAL_S = 0.4


def is_copilot_url(url: str) -> bool:
    try:
        parsed = urlparse(str(url or "").strip())
    except Exception:
        return False
    if (parsed.scheme or "").lower() not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    return host in _COPILOT_HOSTS


async def list_copilot_tabs(port: int = DEFAULT_CDP_PORT, *, timeout: float = 3.0) -> list[dict[str, Any]]:
    targets = await list_targets(port, timeout=timeout)
    out: list[dict[str, Any]] = []
    for t in targets:
        if t.get("type") != "page":
            continue
        url = str(t.get("url") or "")
        ws = str(t.get("webSocketDebuggerUrl") or "")
        if is_copilot_url(url) and ws:
            out.append({
                "id": str(t.get("id") or ""),
                "title": str(t.get("title") or ""),
                "url": url,
                "wsUrl": ws,
            })
    return out


_COPILOT_STATE_JS = r"""
(() => {
  const vis = el => {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    const s = getComputedStyle(el);
    return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
  };
  const box = document.querySelector(
    'span[role="textbox"].fai-EditorInput__input, [data-testid="chat-input-wrapper"] [role="textbox"], [role="textbox"][aria-label*="Copilot" i]'
  );
  const responses = [...document.querySelectorAll('[data-testid="copilot-message-div"], .fai-CopilotMessage[role="article"]')].filter(vis);
  const last = responses.length ? responses[responses.length - 1] : null;
  const replyNode = last && (
    last.querySelector('[data-testid="markdown-reply"]')
    || last.querySelector('.fai-CopilotMessage__content')
  );
  const replyText = (replyNode?.innerText || '').trim();
  const actionsBar = last && last.querySelector('.fai-CopilotMessage__actions[role="toolbar"], [data-testid="CopyButtonTestId"]');
  const hasCopyBtn = !!(last && last.querySelector('[data-testid="CopyButtonTestId"]'));
  const hasRetryBtn = !!(last && [...last.querySelectorAll('button')].some(b => vis(b) && /重试|try again|retry|regenerate/i.test(b.getAttribute('aria-label') || b.innerText || '')));
  const stopBtn = [...document.querySelectorAll('button')].find(b => vis(b) && /停止响应|停止生成|stop responding|stop generating/i.test(b.getAttribute('aria-label') || b.innerText || ''));
  const modelBtn = document.querySelector('button[aria-label*="模型选择器"], button[aria-label*="model selector" i]');
  return {
    url: location.href || '',
    login: /login\.microsoftonline\.com|login\.live\.com/i.test(location.hostname || ''),
    ready: document.readyState === 'complete' && !!(box && vis(box)),
    count: responses.length,
    reply_text: replyText,
    reply_len: replyText.length,
    done_toolbar: !!(actionsBar && vis(actionsBar)) || hasCopyBtn,
    has_retry: hasRetryBtn,
    generating: !!stopBtn,
    model_label: (modelBtn?.innerText || modelBtn?.getAttribute('aria-label') || '').trim().slice(0, 40),
  };
})()
"""

_FOCUS_INPUT_JS = r"""
(() => {
  const box = document.querySelector(
    'span[role="textbox"].fai-EditorInput__input, [data-testid="chat-input-wrapper"] [role="textbox"], [role="textbox"][aria-label*="Copilot" i]'
  );
  if (!box) return false;
  box.focus();
  try {
    const sel = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(box);
    sel.removeAllRanges();
    sel.addRange(range);
  } catch {}
  return document.activeElement === box || box.contains(document.activeElement);
})()
"""

_CLICK_SEND_OR_RETRY_JS = r"""
((mode) => {
  const vis = el => {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    const s = getComputedStyle(el);
    return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
  };
  if (mode === 'send') {
    const btn = [...document.querySelectorAll('button')].find(b =>
      vis(b) && !b.disabled && b.getAttribute('aria-disabled') !== 'true'
      && /发送|submit|send/i.test(b.getAttribute('aria-label') || b.title || '')
    );
    if (btn) { btn.click(); return true; }
    return false;
  }
  const responses = [...document.querySelectorAll('[data-testid="copilot-message-div"], .fai-CopilotMessage[role="article"]')].filter(vis);
  const last = responses.length ? responses[responses.length - 1] : null;
  const btn = last && [...last.querySelectorAll('button')].find(b =>
    vis(b) && !b.disabled && /重试|try again|retry|regenerate/i.test(b.getAttribute('aria-label') || b.innerText || '')
  );
  if (btn) { btn.click(); return true; }
  return false;
})
"""


@dataclass
class CopilotWebResult:
    status: str = "ok"  # ok | login_required | stalled | timeout | empty_response | error
    text: str = ""
    error: str = ""
    tab_id: str = ""
    url: str = ""
    model_label: str = ""
    elapsed_ms: int = 0
    retried: bool = False

    @property
    def ok(self) -> bool:
        return self.status == "ok" and bool(self.text)


class CopilotWebDriver:
    """Persistent single-tab Copilot Web driver sharing the local Chrome CDP port."""

    _LOOP_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[int, asyncio.Lock]] = WeakKeyDictionary()

    def __init__(self, *, port: int = DEFAULT_CDP_PORT, stall_timeout_s: float = 90.0) -> None:
        self.port = int(port or DEFAULT_CDP_PORT)
        self.stall_timeout_s = max(20.0, float(stall_timeout_s or 90.0))

    def _lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        per_port = self._LOOP_LOCKS.setdefault(loop, {})
        lock = per_port.get(self.port)
        if lock is None:
            lock = asyncio.Lock()
            per_port[self.port] = lock
        return lock

    async def _acquire_tab(self, *, timeout: float = 8.0) -> dict[str, Any]:
        tabs = await list_copilot_tabs(self.port, timeout=min(5.0, timeout))
        if tabs:
            return tabs[0]
        created = await create_tab(COPILOT_HOME_URL, self.port, background=True, timeout=timeout)
        return {
            "id": str(created.get("id") or ""),
            "title": str(created.get("title") or ""),
            "url": str(created.get("url") or COPILOT_HOME_URL),
            "wsUrl": str(created.get("wsUrl") or created.get("webSocketDebuggerUrl") or ""),
        }

    async def _submit_prompt(self, cdp: CdpSession, prompt: str) -> None:
        try:
            await cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True}, timeout=2.0)
        except Exception:
            pass
        focused = await cdp.eval(_FOCUS_INPUT_JS, timeout=3.0)
        if not focused:
            raise CdpError("Copilot input textbox not found or not focusable.")
        await cdp.send("Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8}, timeout=2.0)
        await cdp.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8}, timeout=2.0)
        await cdp.send("Input.insertText", {"text": prompt}, timeout=5.0)
        await asyncio.sleep(0.15)
        clicked = await cdp.eval(f"({_CLICK_SEND_OR_RETRY_JS})('send')", timeout=3.0)
        if not clicked:
            await cdp.send("Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13}, timeout=2.0)
            await cdp.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13}, timeout=2.0)

    async def _wait_response(
        self,
        cdp: CdpSession,
        *,
        baseline_count: int,
        prev_text: str,
        timeout_s: float,
        on_progress: Callable[[str], None] | None = None,
    ) -> tuple[str, str, str, str, str]:
        """Return (status, text, model_label, latest_url, error)."""
        deadline = time.monotonic() + timeout_s
        last_change = time.monotonic()
        last_text = ""
        last_model = ""
        last_url = ""
        settled_since: float | None = None

        while time.monotonic() < deadline:
            st = await cdp.eval(_COPILOT_STATE_JS, timeout=5.0)
            if not isinstance(st, dict):
                await asyncio.sleep(_POLL_INTERVAL_S)
                continue
            if st.get("url"):
                last_url = str(st.get("url") or "")
            if st.get("model_label"):
                last_model = str(st.get("model_label") or "")
            if st.get("login"):
                return "login_required", "", last_model, last_url, "Copilot 会话需要登录，请在浏览器中完成微软账号登录后重试。"
            count = int(st.get("count") or 0)
            cur_text = str(st.get("reply_text") or "").strip()
            generating = bool(st.get("generating"))
            done_toolbar = bool(st.get("done_toolbar"))
            has_retry = bool(st.get("has_retry"))

            is_new_turn = count > baseline_count or (count == baseline_count and bool(cur_text) and cur_text != prev_text)
            if is_new_turn:
                if cur_text != last_text:
                    last_text = cur_text
                    last_change = time.monotonic()
                    settled_since = None
                    if on_progress and cur_text:
                        on_progress(f"Copilot 正在生成（已输出 {len(cur_text)} 字）...")
                if has_retry and not generating and (not cur_text or not done_toolbar):
                    return "empty_response", cur_text, last_model, last_url, "Copilot 生成异常中止（页面出现重试按钮）"
                if cur_text and not generating and done_toolbar:
                    if settled_since is None:
                        settled_since = time.monotonic()
                    elif (time.monotonic() - settled_since) >= _SETTLE_GRACE_S:
                        return "ok", cur_text, last_model, last_url, ""
            elif has_retry and not generating and count > baseline_count:
                return "empty_response", "", last_model, last_url, "Copilot 返回空响应（页面出现重试按钮）"
            if (time.monotonic() - last_change) >= self.stall_timeout_s:
                return "stalled", last_text, last_model, last_url, f"Copilot 超过 {int(self.stall_timeout_s)}s 未完成生成"
            await asyncio.sleep(_POLL_INTERVAL_S)

        return "timeout", last_text, last_model, last_url, f"Copilot 响应超时（>{int(timeout_s)}s）"

    async def ask(
        self,
        prompt: str,
        *,
        timeout_s: float = 180.0,
        on_progress: Callable[[str], None] | None = None,
    ) -> CopilotWebResult:
        clean_prompt = str(prompt or "").strip()
        if not clean_prompt:
            raise ValueError("prompt cannot be empty.")

        t0 = time.perf_counter()
        async with self._lock():
            tab = await self._acquire_tab()
            ws_url = tab.get("wsUrl") or ""
            if not ws_url:
                return CopilotWebResult(status="error", error="Copilot tab has no WebSocket URL.")
            cdp = CdpSession(ws_url)
            await cdp.connect(timeout=8.0)
            try:
                # Wait briefly for page input ready (up to 15s for newly opened tab)
                ready_deadline = time.monotonic() + 15.0
                st0: dict[str, Any] = {}
                while time.monotonic() < ready_deadline:
                    cand = await cdp.eval(_COPILOT_STATE_JS, timeout=4.0)
                    if isinstance(cand, dict):
                        st0 = cand
                        if st0.get("login"):
                            return CopilotWebResult(
                                status="login_required",
                                error="Copilot 需要登录，请在浏览器中完成微软账号登录。",
                                tab_id=tab["id"],
                                url=str(st0.get("url") or tab["url"]),
                                elapsed_ms=int((time.perf_counter() - t0) * 1000),
                            )
                        if st0.get("ready"):
                            break
                    await asyncio.sleep(0.4)
                if not st0.get("ready"):
                    return CopilotWebResult(
                        status="error",
                        error="Copilot 页面输入框未就绪，请确认标签页已加载完成。",
                        tab_id=tab["id"],
                        url=str(st0.get("url") or tab["url"]),
                        elapsed_ms=int((time.perf_counter() - t0) * 1000),
                    )

                baseline_count = int(st0.get("count") or 0)
                prev_text = str(st0.get("reply_text") or "").strip()
                await self._submit_prompt(cdp, clean_prompt)
                status, text, model_label, latest_url, err = await self._wait_response(
                    cdp,
                    baseline_count=baseline_count,
                    prev_text=prev_text,
                    timeout_s=timeout_s,
                    on_progress=on_progress,
                )
                retried = False
                if status in ("stalled", "empty_response"):
                    clicked_retry = await cdp.eval(f"({_CLICK_SEND_OR_RETRY_JS})('retry')", timeout=3.0)
                    if clicked_retry:
                        retried = True
                        status, text, model_label, latest_url, err = await self._wait_response(
                            cdp,
                            baseline_count=baseline_count,
                            prev_text=prev_text,
                            timeout_s=min(timeout_s, 120.0),
                            on_progress=on_progress,
                        )
                return CopilotWebResult(
                    status=status,
                    text=text,
                    error=err,
                    tab_id=tab["id"],
                    url=latest_url or str(st0.get("url") or tab["url"]),
                    model_label=model_label,
                    elapsed_ms=int((time.perf_counter() - t0) * 1000),
                    retried=retried,
                )
            finally:
                await cdp.close()
