"""Joint DOM + CDP Network upload monitor and send-verification helpers for Copilot Web."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Callable
from urllib.parse import urlparse

from ..gemini_web.cdp_helpers import _sleep_or_cancel

logger = logging.getLogger(__name__)

UPLOAD_IDLE_TIMEOUT_S = 0.0
UPLOAD_MAX_WAIT_S = 30.0
UPLOAD_MIN_BYTES_PER_SEC = 100 * 1024
SEND_READY_WAIT_S = 10.0
UPLOAD_FAILED_BUSY_GRACE_S = 3.0


def compute_transfer_timeout_s(total_bytes: int = 0) -> float:
    return max(UPLOAD_MAX_WAIT_S, float(max(0, int(total_bytes))) / float(UPLOAD_MIN_BYTES_PER_SEC))

_UPLOAD_HOST_HINTS = (
    "sharepoint.com",
    "onedrive",
    "graph.microsoft.com",
    "substrate.office.com",
    "copilot.cloud.microsoft",
    "microsoftpersonalcontent.com",
)
_TELEMETRY_HOST_HINTS = (
    "events.data.microsoft.com",
    "aria.microsoft.com",
    "vortex.data.microsoft.com",
    "telemetry",
)


def is_copilot_upload_request(method: str, url: str) -> bool:
    """Return True if a CDP Network request looks like a Copilot/OneDrive file upload."""
    if str(method or "").upper() not in ("POST", "PUT"):
        return False
    low = str(url or "").lower()
    if not low.startswith(("http://", "https://")):
        return False
    host = (urlparse(low).hostname or "").lower()
    if any(noise in host for noise in _TELEMETRY_HOST_HINTS):
        return False
    if "/telemetry" in low or "/logs" in low:
        return False
    if any(h in host for h in _UPLOAD_HOST_HINTS):
        if any(k in low for k in (
            "upload", "content", "drive", "files", "attachment", "document",
            "session", "items", "_api/", "sharepoint",
        )):
            return True
    return False


class CopilotUploadMonitor:
    """Tracks in-flight Copilot/OneDrive upload requests on a single CDP tab."""

    def __init__(self, cdp: Any, *, deadline: float | None = None) -> None:
        self._cdp = cdp
        self._deadline = deadline
        self._active = False
        self._network_enabled = False
        self.in_flight: set[str] = set()
        self.completed_chunks: int = 0
        self.failed_count: int = 0
        self.last_net_activity_ts: float = 0.0

    def _rem(self, cap: float) -> float | None:
        if self._deadline is None:
            return cap
        rem = self._deadline - time.monotonic()
        return min(cap, rem) if rem > 0.0 else None

    def _on_request(self, params: dict[str, Any]) -> None:
        req = params.get("request") if isinstance(params, dict) else None
        if not isinstance(req, dict):
            return
        req_id = str(params.get("requestId") or "")
        if not req_id:
            return
        if is_copilot_upload_request(str(req.get("method") or ""), str(req.get("url") or "")):
            self.in_flight.add(req_id)
            self.last_net_activity_ts = time.monotonic()

    def _on_finished(self, params: dict[str, Any]) -> None:
        req_id = str(params.get("requestId") or "") if isinstance(params, dict) else ""
        if req_id and req_id in self.in_flight:
            self.in_flight.discard(req_id)
            self.completed_chunks += 1
            self.last_net_activity_ts = time.monotonic()

    def _on_failed(self, params: dict[str, Any]) -> None:
        req_id = str(params.get("requestId") or "") if isinstance(params, dict) else ""
        if req_id and req_id in self.in_flight:
            self.in_flight.discard(req_id)
            self.failed_count += 1
            self.last_net_activity_ts = time.monotonic()

    async def __aenter__(self) -> "CopilotUploadMonitor":
        # Only subscribe on real CdpSession-like objects with a dict _event_handlers store.
        if not isinstance(getattr(self._cdp, "_event_handlers", None), dict):
            return self
        on_fn = getattr(self._cdp, "on_event", None)
        if not callable(on_fn):
            return self
        t = self._rem(2.0)
        if t is not None:
            try:
                await self._cdp.send("Network.enable", {}, timeout=t)
                self._network_enabled = True
            except Exception:
                self._network_enabled = False
        on_fn("Network.requestWillBeSent", self._on_request)
        on_fn("Network.loadingFinished", self._on_finished)
        on_fn("Network.loadingFailed", self._on_failed)
        self._active = True
        return self

    async def __aexit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        if self._active:
            off_fn = getattr(self._cdp, "off_event", None)
            if callable(off_fn):
                off_fn("Network.requestWillBeSent", self._on_request)
                off_fn("Network.loadingFinished", self._on_finished)
                off_fn("Network.loadingFailed", self._on_failed)
            self._active = False
        if self._network_enabled:
            t = self._rem(1.5)
            if t is not None:
                try:
                    await self._cdp.send("Network.disable", {}, timeout=t)
                except Exception:
                    pass
            self._network_enabled = False


def _upload_dom_probe_js(stems: list[str]) -> str:
    stems_json = json.dumps(stems, ensure_ascii=False)
    return f"""(() => {{
  const stems = {stems_json};
  const scope = document.querySelector('[data-testid="chat-input-wrapper"], .fai-ChatInput') || document.body;
  const txt = (scope?.innerText || '').toLowerCase();
  const allPresent = stems.every(s => txt.includes(s));
  const bars = scope ? [...scope.querySelectorAll('[role="progressbar"], [aria-busy="true"], progress')] : [];
  const busy = bars.length > 0;
  const progressSig = bars.map(el => (el.getAttribute('aria-valuenow') || el.getAttribute('value') || el.innerText || '')).join('|');
  const sendBtn = [...document.querySelectorAll('button')].find(b =>
    /发送|submit|send/i.test(b.getAttribute('aria-label') || b.title || '')
  );
  const sendDisabled = !!(sendBtn && (sendBtn.disabled || sendBtn.getAttribute('aria-disabled') === 'true'));
  return {{ allPresent, busy, progressSig, sendDisabled }};
}})()"""


async def wait_for_upload_ready(
    cdp: Any,
    stems: list[str],
    monitor: CopilotUploadMonitor,
    *,
    idle_timeout_s: float = UPLOAD_IDLE_TIMEOUT_S,
    max_wait_s: float | None = None,
    total_bytes: int = 0,
    cancel_event: asyncio.Event | None = None,
    deadline: float | None = None,
    on_progress: Callable[[str], None] | None = None,
    sleep_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Wait for file upload using DOM status + CDP in-flight uploads; timeout scales as max(30s, bytes/100KB)."""
    sleeper = sleep_fn or _sleep_or_cancel
    start = time.monotonic()
    last_activity = start
    last_progress_sig = ""
    last_chunks = monitor.completed_chunks
    last_report_ts = 0.0
    failed_busy_since: float | None = None
    eff_max_wait = float(max_wait_s) if (max_wait_s is not None and max_wait_s > 0.0) else compute_transfer_timeout_s(total_bytes)
    hard_deadline = start + max(float(idle_timeout_s or 0.0), eff_max_wait)
    if deadline is not None:
        hard_deadline = min(hard_deadline, deadline)

    probe_js = _upload_dom_probe_js(stems)
    while True:
        now = time.monotonic()
        if cancel_event is not None and cancel_event.is_set():
            return {"ok": False, "reason": "cancelled"}
        rem_hard = hard_deadline - now
        if rem_hard <= 0.0:
            return {"ok": False, "reason": "upload_max_timeout"}
        if await sleeper(min(0.5, rem_hard), cancel_event):
            return {"ok": False, "reason": "cancelled"}
        now = time.monotonic()
        rem_eval = hard_deadline - now
        if rem_eval <= 0.0:
            return {"ok": False, "reason": "upload_max_timeout"}
        try:
            st = await cdp.eval(probe_js, timeout=min(3.0, rem_eval))
        except Exception:
            st = None
        if st is not None and not isinstance(st, dict):
            if bool(st):
                return {"ok": True, "reason": "ready"}
            st = {}
        elif not isinstance(st, dict):
            st = {}

        all_present = bool(st.get("allPresent"))
        dom_busy = bool(st.get("busy"))
        prog_sig = str(st.get("progressSig") or "")
        in_flight_n = len(monitor.in_flight)
        chunks_now = monitor.completed_chunks

        if all_present and not dom_busy and in_flight_n == 0:
            rem_settle = hard_deadline - time.monotonic()
            if rem_settle > 0.0:
                if await sleeper(min(0.4, rem_settle), cancel_event):
                    return {"ok": False, "reason": "cancelled"}
            return {"ok": True, "reason": "ready"}

        prog_changed = prog_sig != last_progress_sig or chunks_now > last_chunks
        if prog_sig != last_progress_sig:
            last_progress_sig = prog_sig
        if chunks_now > last_chunks:
            last_chunks = chunks_now

        if monitor.failed_count > 0 and in_flight_n == 0 and not all_present and not prog_changed:
            if not dom_busy:
                return {
                    "ok": False,
                    "reason": "upload_network_failed",
                    "allPresent": all_present,
                    "failedNet": monitor.failed_count,
                }
            if failed_busy_since is None:
                failed_busy_since = now
            elif (now - failed_busy_since) >= UPLOAD_FAILED_BUSY_GRACE_S:
                return {
                    "ok": False,
                    "reason": "upload_network_failed",
                    "allPresent": all_present,
                    "failedNet": monitor.failed_count,
                }
        else:
            failed_busy_since = None

        is_uploading = dom_busy or in_flight_n > 0 or prog_changed
        if is_uploading:
            last_activity = now
            if on_progress and (now - last_report_ts) >= 3.0:
                last_report_ts = now
                detail = f"在途上传 {in_flight_n} 个" if in_flight_n else "附件处理中"
                if chunks_now:
                    detail += f"，已完成分片 {chunks_now}"
                try:
                    on_progress(f"Copilot 正在上传附件（{detail}）...")
                except Exception:
                    pass
        elif idle_timeout_s > 0.0 and (now - last_activity) >= idle_timeout_s:
            logger.info(
                "copilot_upload_idle_timeout idle_s=%.1f all_present=%s in_flight=%s failed=%s",
                now - last_activity, all_present, in_flight_n, monitor.failed_count,
            )
            return {
                "ok": False,
                "reason": "upload_idle_timeout",
                "allPresent": all_present,
                "failedNet": monitor.failed_count,
            }


COPILOT_MSG_SELECTOR = (
    '[data-testid="user-message"], [data-testid="copilot-message"], '
    '[data-testid="copilot-message-div"], .fai-CopilotMessage[role="article"], '
    '.fai-UserMessage[role="article"], [data-content="user-message"], [data-content="ai-message"]'
)

_SEND_VERIFY_JS = (
    r"""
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
  const stopBtn = [...document.querySelectorAll('button')].find(b =>
    vis(b) && /停止响应|停止生成|stop responding|stop generating/i.test(b.getAttribute('aria-label') || b.innerText || '')
  );
  const sendBtn = [...document.querySelectorAll('button')].find(b =>
    vis(b) && /发送|submit|send/i.test(b.getAttribute('aria-label') || b.title || '')
  );
  const msgCount = document.querySelectorAll('"""
    + COPILOT_MSG_SELECTOR
    + r"""').length;
  return {
    boxFound: !!box,
    boxLen: (box?.innerText || '').trim().length,
    msgCount,
    generating: !!stopBtn,
    sendFound: !!sendBtn,
    sendDisabled: !!(sendBtn && (sendBtn.disabled || sendBtn.getAttribute('aria-disabled') === 'true')),
  };
})()
"""
)


def _extract_pre_state(click_res: Any, fallback: dict[str, Any] | None) -> dict[str, Any] | None:
    if isinstance(fallback, dict):
        return fallback
    if not isinstance(click_res, dict):
        return None
    if not any(k in click_res for k in ("preBoxLen", "preMsgCount", "preGenerating")):
        return None
    out: dict[str, Any] = {}
    if isinstance(click_res.get("preBoxLen"), int) and not isinstance(click_res.get("preBoxLen"), bool):
        out["boxLen"] = click_res["preBoxLen"]
    if isinstance(click_res.get("preMsgCount"), int) and not isinstance(click_res.get("preMsgCount"), bool):
        out["msgCount"] = click_res["preMsgCount"]
    if "preGenerating" in click_res:
        out["generating"] = bool(click_res["preGenerating"])
    return out or None


async def _verify_sent_state(
    cdp: Any,
    *,
    cancel_event: asyncio.Event | None,
    deadline: float | None,
    pre_state: dict[str, Any] | None = None,
    polls: int = 8,
    interval_s: float = 0.3,
) -> str:
    """Return 'sent', 'unsent', 'unknown', or 'stopped' after a send action."""
    def _stopped() -> bool:
        return (cancel_event is not None and cancel_event.is_set()) or (
            deadline is not None and time.monotonic() >= deadline
        )

    def _rem(cap: float) -> float:
        if deadline is None:
            return cap
        return max(0.05, min(cap, deadline - time.monotonic()))

    pre_box_len = pre_state.get("boxLen") if isinstance(pre_state, dict) and isinstance(pre_state.get("boxLen"), int) else None
    pre_generating = bool(pre_state.get("generating")) if isinstance(pre_state, dict) else False
    pre_msg_count = pre_state.get("msgCount") if isinstance(pre_state, dict) and isinstance(pre_state.get("msgCount"), int) else None

    saw_valid = False
    for idx in range(max(1, polls)):
        if idx > 0:
            if await _sleep_or_cancel(interval_s, cancel_event) or _stopped():
                return "stopped"
        elif _stopped():
            return "stopped"
        try:
            ver = await cdp.eval(_SEND_VERIFY_JS, timeout=_rem(2.0))
        except Exception:
            if _stopped():
                return "stopped"
            continue
        if not isinstance(ver, dict) or "boxLen" not in ver:
            continue
        saw_valid = True
        box_found = ver.get("boxFound", True) is True
        box_cleared = box_found and ver.get("boxLen", 0) == 0 and (pre_box_len is None or pre_box_len > 0)
        msg_grew = (
            pre_msg_count is not None
            and isinstance(ver.get("msgCount"), int)
            and ver["msgCount"] > pre_msg_count
        )
        gen_started = bool(ver.get("generating")) and not pre_generating
        if box_cleared or msg_grew or gen_started:
            return "sent"
    if _stopped():
        return "stopped"
    return "unsent" if saw_valid else "unknown"


async def click_send_and_verify(
    cdp: Any,
    *,
    click_send_js: str,
    wait_send_ready_s: float = SEND_READY_WAIT_S,
    cancel_event: asyncio.Event | None = None,
    deadline: float | None = None,
    pre_state: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Wait for Send button to enable, click Send (or Enter), and verify the textbox cleared or generation started."""
    def _stopped() -> bool:
        return (cancel_event is not None and cancel_event.is_set()) or (
            deadline is not None and time.monotonic() >= deadline
        )

    def _rem(cap: float) -> float:
        if deadline is None:
            return cap
        return max(0.05, min(cap, deadline - time.monotonic()))

    if _stopped():
        return False, ""

    clicked = await cdp.eval(f"({click_send_js})('send')", timeout=_rem(3.0))
    # Legacy mock compatibility: bare bool True skips extra _SEND_VERIFY_JS eval calls.
    if clicked is True:
        return True, ""
    effective_pre = _extract_pre_state(clicked, pre_state)
    was_clicked = bool(clicked.get("clicked")) if isinstance(clicked, dict) else bool(clicked)
    if not was_clicked:
        # Send button was not clickable (likely temporarily disabled while attachment finalizes).
        ready_end = time.monotonic() + max(0.5, float(wait_send_ready_s))
        if deadline is not None:
            ready_end = min(ready_end, deadline)
        while time.monotonic() < ready_end:
            if await _sleep_or_cancel(0.4, cancel_event) or _stopped():
                return False, ""
            retry_res = await cdp.eval(f"({click_send_js})('send')", timeout=_rem(3.0))
            if retry_res is True:
                return True, ""
            effective_pre = _extract_pre_state(retry_res, pre_state) or effective_pre
            if bool(retry_res.get("clicked")) if isinstance(retry_res, dict) else bool(retry_res):
                was_clicked = True
                break

    if was_clicked:
        state = await _verify_sent_state(
            cdp, cancel_event=cancel_event, deadline=deadline, pre_state=effective_pre, polls=8, interval_s=0.3,
        )
        if state == "sent":
            return True, ""
        if state == "stopped":
            return False, ""
        if state == "unknown":
            return False, "Copilot 发送后状态校验异常，无法确认消息是否发出。"
        return False, "Copilot 发送后输入框未清空，消息可能未成功发出。"

    # Last fallback: Enter key + verify.
    if _stopped():
        return False, ""
    await cdp.send("Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13}, timeout=_rem(2.0))
    await cdp.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13}, timeout=_rem(2.0))
    if await _sleep_or_cancel(0.4, cancel_event) or _stopped():
        return False, ""
    state_end = await _verify_sent_state(
        cdp, cancel_event=cancel_event, deadline=deadline, pre_state=effective_pre, polls=3, interval_s=0.3,
    )
    if state_end == "sent":
        return True, ""
    if state_end == "stopped":
        return False, ""
    if state_end == "unknown":
        return False, "Copilot 回车发送后状态校验异常，无法确认消息是否发出。"
    return False, "Copilot 发送按钮不可用且回车发送未生效，消息未发出。"
