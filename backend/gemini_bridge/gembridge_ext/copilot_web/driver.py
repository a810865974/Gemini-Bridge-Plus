"""Lightweight DOM-driven CDP driver for Microsoft Copilot Web (copilot.cloud.microsoft).

Reuses an existing Copilot tab or creates one in the background on cold start.
Never calls Page.bringToFront or foreground /json/new, preserving Windows
Virtual Desktop 2 isolation.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
from pathlib import Path
import subprocess
import tempfile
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
from ..gemini_web.cdp_helpers import _safe_int, _sleep_or_cancel
from .chat_pruner import COPILOT_HOSTS, extract_copilot_chat_id
from .downloads import extract_copilot_blob_downloads
from .repo_archive import _ARCHIVE_TRACKER, CHANGES_DIFF_ARCNAME, embed_changes_diff_in_zip
from .upload_guard import COPILOT_MSG_SELECTOR, CopilotUploadMonitor, click_send_and_verify, wait_for_upload_ready

COPILOT_HOME_URL = "https://copilot.cloud.microsoft/"
_SETTLE_GRACE_S = 1.0
_RETRY_ERROR_GRACE_S = 3.0
_POLL_INTERVAL_S = 0.4
_EXISTING_TAB_READY_TIMEOUT_S = 15.0
_COLD_OPEN_READY_TIMEOUT_S = 35.0
_MAX_REPO_ZIP_BYTES = 40 * 1024 * 1024
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_MODEL_ALIASES = {
    "auto": ("auto", "自动"),
    "fast": ("fast", "low", "quick", "快速", "快速响应"),
    "deep": ("deep", "high", "medium", "xhigh", "max", "ultra", "think", "thinking", "深度", "深度思考"),
}
_MODEL_TIERS = {alias: tier for tier, aliases in _MODEL_ALIASES.items() for alias in aliases}
_TIER_KEYWORDS = {
    "auto": ("自动", "auto"),
    "fast": ("快速响应", "quick response", "fast"),
    "deep": ("深度思考", "think deeper", "deep"),
}
_MODEL_TIER_KEYWORDS = {alias: _TIER_KEYWORDS[tier] for alias, tier in _MODEL_TIERS.items()}


def normalize_copilot_model(model: str) -> str:
    name = str(model or "").strip()
    return _MODEL_TIERS.get(name.lower(), name)


def copilot_model_label(model: str) -> str:
    name = normalize_copilot_model(model)
    return _TIER_KEYWORDS.get(name, (name,))[0]


def _resolve_model_keywords(model: str) -> tuple[str, ...]:
    key = str(model or "").strip().lower()
    return _MODEL_TIER_KEYWORDS.get(key, (key,) if key else ())


def _clamp_poll_sleep(poll_s: float, rem: float) -> float | None:
    if rem <= 0.0:
        return None
    if poll_s <= 0.0:
        return 0.0
    if rem < 3.0:
        poll_s = min(poll_s, 0.35)
    return min(poll_s, max(0.0, rem - 0.05))


def _is_new_copilot_turn(count: int, baseline_count: int, text: str, prev_text: str) -> bool:
    return count > baseline_count or (count > 0 and bool(text) and text != prev_text)


def _sync_omitted_snapshot_state(
    fresh: dict[str, Any],
    *,
    baseline_count: int,
    prev_text: str,
    was_generating: bool,
    deadline: float,
    state: dict[str, Any],
    on_text: Callable[[str], None] | None,
) -> bool:
    state["last_omitted"] = False
    f_count = _safe_int(fresh.get("count"), coerce=True)
    f_text = str(fresh.get("reply_text") or "").strip()
    f_generating = bool(fresh.get("generating"))
    f_done_toolbar = bool(fresh.get("done_toolbar"))
    if not _is_new_copilot_turn(f_count, baseline_count, f_text, prev_text):
        return False
    progressed = False
    if f_text:
        sig_val = fresh.get("reply_sig")
        state["last_sig"] = sig_val if isinstance(sig_val, str) and sig_val else None
    if f_text != state["last_text"]:
        state["last_text"] = f_text
        state["last_change"] = time.monotonic()
        state["settled_since"] = None
        state["retry_err_since"] = None
        progressed = True
        if on_text and f_text:
            try:
                on_text(f_text)
            except Exception:
                pass
    if f_generating and not was_generating:
        state["last_change"] = time.monotonic()
        state["retry_err_since"] = None
        state["settled_since"] = None
        progressed = True
    elif f_text and f_done_toolbar and not f_generating:
        state["retry_err_since"] = None
        if state["settled_since"] is None:
            state["settled_since"] = time.monotonic()
        progressed = True
    return progressed and time.monotonic() < deadline


def _model_timeout(deadline: float | None, limit: float) -> float:
    if deadline is None:
        return limit
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return min(limit, remaining)


async def _poll_eval_dict(
    cdp: CdpSession,
    expr: str,
    *,
    max_wait_s: float,
    interval_s: float = 0.15,
    cancel_event: asyncio.Event | None = None,
    deadline: float | None = None,
) -> dict[str, Any] | None:
    """Poll a CDP eval expression until it returns a dict or times out."""
    poll_end = time.monotonic() + max_wait_s
    max_attempts = max(1, int(max_wait_s / max(interval_s, 0.05)) + 1)
    for attempt in range(max_attempts):
        if cancel_event is not None and cancel_event.is_set():
            return None
        rem = poll_end - time.monotonic()
        if rem <= 0:
            return None
        try:
            res = await cdp.eval(expr, timeout=_model_timeout(deadline, min(3.0, rem)))
        except TimeoutError:
            if deadline is not None and time.monotonic() >= deadline:
                raise
            return None
        if isinstance(res, dict):
            return res
        rem = poll_end - time.monotonic()
        if rem <= 0 or attempt + 1 >= max_attempts:
            return None
        if await _sleep_or_cancel(_model_timeout(deadline, min(interval_s, rem)), cancel_event):
            return None
    return None


async def _poll_model_menu(
    cdp: CdpSession,
    sub_js: str,
    target_js: str,
    *,
    max_wait_s: float = 2.5,
    interval_s: float = 0.15,
    cancel_event: asyncio.Event | None = None,
    deadline: float | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Wait for Copilot's model dropdown to render either a submenu trigger or the target item."""
    poll_end = time.monotonic() + max_wait_s
    max_attempts = max(1, int(max_wait_s / max(interval_s, 0.05)) + 1)
    for attempt in range(max_attempts):
        if cancel_event is not None and cancel_event.is_set():
            return None, None
        rem = poll_end - time.monotonic()
        if rem <= 0:
            return None, None
        try:
            sub = await cdp.eval(sub_js, timeout=_model_timeout(deadline, min(3.0, rem)))
        except TimeoutError:
            if deadline is not None and time.monotonic() >= deadline:
                raise
            return None, None
        if isinstance(sub, dict):
            return sub, None
        if cancel_event is not None and cancel_event.is_set():
            return None, None
        rem = poll_end - time.monotonic()
        if rem <= 0:
            return None, None
        try:
            target = await cdp.eval(target_js, timeout=_model_timeout(deadline, min(3.0, rem)))
        except TimeoutError:
            if deadline is not None and time.monotonic() >= deadline:
                raise
            return None, None
        if isinstance(target, dict):
            return None, target
        rem = poll_end - time.monotonic()
        if rem <= 0 or attempt + 1 >= max_attempts:
            return None, None
        if await _sleep_or_cancel(_model_timeout(deadline, min(interval_s, rem)), cancel_event):
            return None, None
    return None, None


def _resolve_archive_tree(root: Path) -> str:
    """Return a Git tree-ish reflecting the live working tree (or HEAD when clean)."""
    import os

    try:
        st = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(root),
            capture_output=True,
            check=False,
            timeout=15,
            creationflags=_CREATE_NO_WINDOW,
        )
    except (subprocess.TimeoutExpired, OSError):
        return "HEAD"
    if st.returncode != 0 or not (st.stdout or b"").strip():
        return "HEAD"
    fd, tmp_idx = tempfile.mkstemp(prefix="arcpilot-git-idx-")
    try:
        os.close(fd)
        os.unlink(tmp_idx)
    except OSError:
        pass
    env = {**os.environ, "GIT_INDEX_FILE": tmp_idx}
    try:
        r_read = subprocess.run(
            ["git", "read-tree", "HEAD"],
            cwd=str(root),
            env=env,
            capture_output=True,
            check=False,
            timeout=15,
            creationflags=_CREATE_NO_WINDOW,
        )
        if r_read.returncode != 0:
            return "HEAD"
        r_add = subprocess.run(
            ["git", "add", "-A"],
            cwd=str(root),
            env=env,
            capture_output=True,
            check=False,
            timeout=20,
            creationflags=_CREATE_NO_WINDOW,
        )
        if r_add.returncode != 0:
            return "HEAD"
        r_tree = subprocess.run(
            ["git", "write-tree"],
            cwd=str(root),
            env=env,
            capture_output=True,
            check=False,
            timeout=15,
            creationflags=_CREATE_NO_WINDOW,
        )
        tree_oid = (r_tree.stdout or b"").decode("utf-8", errors="replace").strip()
        return tree_oid if r_tree.returncode == 0 and tree_oid else "HEAD"
    except (subprocess.TimeoutExpired, OSError):
        return "HEAD"
    finally:
        for cleanup_path in (tmp_idx, f"{tmp_idx}.lock"):
            try:
                Path(cleanup_path).unlink(missing_ok=True)
            except OSError:
                pass


def build_repo_archive_pdf(
    repo_root: str | Path,
    *,
    output_path: str | Path | None = None,
    diff_text: str = "",
) -> Path:
    """Pack a git repository working tree (or HEAD when clean) into a ZIP embedded inside a 1-page PDF."""
    root = Path(repo_root).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Repository directory not found: {root}")
    tree_ref = _resolve_archive_tree(root)
    proc = subprocess.run(
        ["git", "archive", "--format=zip", tree_ref],
        cwd=str(root),
        capture_output=True,
        check=False,
        timeout=30,
        creationflags=_CREATE_NO_WINDOW,
    )
    if proc.returncode != 0 or not proc.stdout:
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git archive failed for {root}: {err or f'exit={proc.returncode}'}")
    zip_bytes = embed_changes_diff_in_zip(proc.stdout, diff_text) if diff_text else proc.stdout
    if len(zip_bytes) > _MAX_REPO_ZIP_BYTES:
        raise ValueError(f"Repository archive too large ({len(zip_bytes)} bytes > {_MAX_REPO_ZIP_BYTES} limit)")

    import pymupdf

    zip_name = f"{root.name}.zip"
    created_tmp = output_path is None
    if output_path is not None:
        out_pdf = Path(output_path)
    else:
        fd, tmp_name = tempfile.mkstemp(prefix=f"{root.name}-archive-", suffix=".pdf")
        try:
            import os
            os.close(fd)
        except Exception:
            pass
        out_pdf = Path(tmp_name)

    doc = pymupdf.open()
    try:
        page = doc.new_page()
        diff_hint = f"\nIncludes '{CHANGES_DIFF_ARCNAME}' (working-tree unified diff vs HEAD) at archive root." if diff_text else ""
        page.insert_text(
            (72, 72),
            f"{root.name} Repository Archive Container\n\n"
            f"Embedded ZIP attachment: '{zip_name}' (PDF /EmbeddedFiles).\n"
            f"Extract with Python PyMuPDF (fitz) or pypdf, then unpack with zipfile.{diff_hint}",
            fontsize=11,
        )
        doc.embfile_add(
            zip_name,
            zip_bytes,
            filename=zip_name,
            ufilename=zip_name,
            desc=f"Git HEAD archive of {root.name}",
        )
        doc.save(str(out_pdf))
    except Exception:
        if created_tmp:
            try:
                out_pdf.unlink(missing_ok=True)
            except Exception:
                pass
        raise
    finally:
        doc.close()
    return out_pdf


def is_copilot_url(url: str) -> bool:
    try:
        parsed = urlparse(str(url or "").strip())
    except Exception:
        return False
    if (parsed.scheme or "").lower() not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    return host in COPILOT_HOSTS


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


async def get_copilot_web_status(port: int = DEFAULT_CDP_PORT, *, timeout_s: float = 8.0) -> dict[str, Any]:
    """Read-only CDP connectivity and Copilot tab readiness probe (never sends prompts or opens tabs)."""
    eff_port = int(port or DEFAULT_CDP_PORT)
    binary = f"cdp:{eff_port}"
    t0 = time.monotonic()
    deadline = t0 + max(0.5, float(timeout_s or 8.0))

    def _result(ok: bool, message: str) -> dict[str, Any]:
        return {
            "ok": ok,
            "engine": "copilot_web",
            "binary": binary,
            "latencyMs": int((time.monotonic() - t0) * 1000),
            "message": message,
        }

    try:
        list_timeout = min(3.0, max(0.5, deadline - time.monotonic()))
        tabs = await list_copilot_tabs(eff_port, timeout=list_timeout)
    except Exception as exc:
        return _result(False, f"Chrome CDP 未启动或不可达（127.0.0.1:{eff_port}）：{exc}")

    if not tabs:
        return _result(False, f"Chrome CDP 已可达（端口 {eff_port}），但未打开 Copilot 标签页")

    last_err = "已发现 Copilot 标签页，但输入框尚未就绪，请确认页面已加载完成"
    for tab in tabs:
        rem = deadline - time.monotonic()
        if rem <= 0.05:
            break
        cdp = CdpSession(tab["wsUrl"])
        try:
            await cdp.connect(timeout=min(4.0, rem))
            rem2 = deadline - time.monotonic()
            if rem2 <= 0.05:
                break
            st = await cdp.eval(_COPILOT_STATE_JS, timeout=min(4.0, rem2))
        except Exception as exc:
            last_err = f"已发现 Copilot 标签页，但状态探测失败：{exc}"
            continue
        finally:
            try:
                await cdp.close()
            except Exception:
                pass
        if isinstance(st, dict) and st.get("ready"):
            ms = int((time.monotonic() - t0) * 1000)
            model_lbl = str(st.get("model_label") or "").strip()
            model_hint = f"，模式：{model_lbl}" if model_lbl else ""
            return _result(True, f"Copilot Web 已就绪（{ms}ms{model_hint}）")
        if isinstance(st, dict) and st.get("login"):
            last_err = "Copilot 需要登录，请在浏览器中完成微软账号登录"
    return _result(False, last_err)


_COPILOT_STATE_FN_JS = r"""
(prevSig) => {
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
  const replyNodes = last ? [...last.querySelectorAll('[data-testid="markdown-reply"]')] : [];
  const replyText = replyNodes.length
    ? replyNodes.map(n => (n.innerText || '').trim()).filter(Boolean).join('\n\n')
    : ((last?.querySelector('.fai-CopilotMessage__content')?.innerText || '').trim());
  const actionsBar = last && last.querySelector('.fai-CopilotMessage__actions[role="toolbar"], [data-testid="CopyButtonTestId"]');
  const hasCopyBtn = !!(last && last.querySelector('[data-testid="CopyButtonTestId"]'));
  const hasRetryBtn = !!(last && [...last.querySelectorAll('button')].some(b => vis(b) && /重试|try again|retry|regenerate/i.test(b.getAttribute('aria-label') || b.innerText || '')));
  const stopBtn = [...document.querySelectorAll('button')].find(b => vis(b) && /停止响应|停止生成|stop responding|stop generating/i.test(b.getAttribute('aria-label') || b.innerText || ''));
  const thinkingRe = /^(?:正在思考|正在推理|正在检查|正在分析|正在运行|已推理|思考中|Thinking|Reasoning|Analyzing|Checking|Running|Searching)/i;
  const thinkingNode = last && [...last.querySelectorAll('button, span, div')].find(el => {
    if (el.children.length > 2) return false;
    if (el.closest && el.closest('[data-testid="markdown-reply"]')) return false;
    const t = (el.textContent || '').trim();
    if (!t || t.length > 40 || !thinkingRe.test(t)) return false;
    return vis(el);
  });
  const modelBtn = document.querySelector('button[aria-label*="模型选择器"], button[aria-label*="model selector" i]');
  const doneToolbar = !!(actionsBar && vis(actionsBar)) || hasCopyBtn;
  const generating = !!stopBtn;
  const done = doneToolbar && !generating;
  let h = 2166136261;
  for (let i = 0; i < replyText.length; i++) {
    h ^= replyText.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  const sig = replyText.length + ':' + (h >>> 0).toString(16);
  let actText = '';
  if (last) {
    const tw = document.createTreeWalker(last, NodeFilter.SHOW_TEXT);
    let tn;
    while ((tn = tw.nextNode())) {
      if (actionsBar && actionsBar.contains(tn)) continue;
      actText += tn.nodeValue || '';
    }
  }
  const actionsDomCount = actionsBar ? (actionsBar.querySelectorAll('*').length + 1) : 0;
  const domCount = last ? Math.max(0, last.querySelectorAll('*').length - actionsDomCount) : 0;
  const actLen = actText.length;
  let ah = 2166136261 ^ domCount;
  for (let i = 0; i < actText.length; i++) {
    ah ^= actText.charCodeAt(i);
    ah = Math.imul(ah, 16777619);
  }
  const activitySig = last ? (domCount + ':' + actLen + ':' + (ah >>> 0).toString(16)) : '';
  const hasBlobDownloads = !!(last && [...last.querySelectorAll('a[download][href^="blob:"]')].some(
    a => a.getAttribute('data-testid') !== 'fl-link' && !a.classList.contains('sef-entity-link')
  ));
  const omitText = typeof prevSig === 'string' && prevSig.length > 0 && sig === prevSig && !done;
  return {
    url: location.href || '',
    documentStart: performance.timeOrigin,
    login: /login\.microsoftonline\.com|login\.live\.com/i.test(location.hostname || ''),
    ready: document.readyState === 'complete' && !!(box && vis(box)),
    count: responses.length,
    reply_text: omitText ? null : replyText,
    reply_text_omitted: omitText,
    reply_len: replyText.length,
    reply_sig: sig,
    activity_sig: activitySig,
    activity_len: actLen,
    has_blob_downloads: hasBlobDownloads,
    done_toolbar: doneToolbar,
    has_retry: hasRetryBtn,
    generating,
    thinking_text: (thinkingNode?.innerText || thinkingNode?.textContent || '').trim(),
    model_label: (modelBtn?.innerText || modelBtn?.getAttribute('aria-label') || '').trim().slice(0, 40),
  };
}
"""


def _copilot_state_js(prev_sig: str | None = None) -> str:
    arg = json.dumps(prev_sig) if isinstance(prev_sig, str) and prev_sig else "null"
    return f"({_COPILOT_STATE_FN_JS})({arg})"


_COPILOT_STATE_JS = _copilot_state_js(None)


def _compute_poll_interval(
    *,
    is_new_turn: bool,
    changed: bool,
    generating: bool,
    near_done: bool,
    has_error: bool,
    unchanged_s: float,
) -> float:
    base = max(0.0, float(_POLL_INTERVAL_S))
    if base <= 0.0:
        return 0.0
    scale = base / 0.4
    if has_error or near_done:
        target = 0.4
    elif changed:
        target = 0.45
    elif not is_new_turn:
        if unchanged_s >= 15.0:
            target = 1.5
        elif unchanged_s >= 5.0:
            target = 0.9
        else:
            target = 0.35
    elif unchanged_s >= 15.0:
        target = 1.5
    elif generating and unchanged_s >= 3.0:
        target = 0.9
    else:
        target = 0.45
    return target * scale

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
  if (mode === 'stop') {
    const btn = [...document.querySelectorAll('button')].find(b =>
      vis(b) && !b.disabled && /停止响应|停止生成|stop responding|stop generating/i.test(
        b.getAttribute('aria-label') || b.innerText || b.title || '')
    );
    if (btn) btn.click();
    return !!btn;
  }
  if (mode === 'send') {
    const box = document.querySelector(
      'span[role="textbox"].fai-EditorInput__input, [data-testid="chat-input-wrapper"] [role="textbox"], [role="textbox"][aria-label*="Copilot" i]'
    );
    const stopBtn = [...document.querySelectorAll('button')].find(b =>
      vis(b) && /停止响应|停止生成|stop responding|stop generating/i.test(b.getAttribute('aria-label') || b.innerText || '')
    );
    const preMsgCount = document.querySelectorAll('__COPILOT_MSG_SELECTOR__').length;
    const preBoxLen = (box?.innerText || '').trim().length;
    const btn = [...document.querySelectorAll('button')].find(b =>
      vis(b) && !b.disabled && b.getAttribute('aria-disabled') !== 'true'
      && /发送|submit|send/i.test(b.getAttribute('aria-label') || b.title || '')
    );
    if (btn) btn.click();
    return { clicked: !!btn, preBoxLen, preMsgCount, preGenerating: !!stopBtn };
  }
  const responses = [...document.querySelectorAll('[data-testid="copilot-message-div"], .fai-CopilotMessage[role="article"]')].filter(vis);
  const last = responses.length ? responses[responses.length - 1] : null;
  const btn = last && [...last.querySelectorAll('button')].find(b =>
    vis(b) && !b.disabled && /重试|try again|retry|regenerate/i.test(b.getAttribute('aria-label') || b.innerText || '')
  );
  if (btn) { btn.click(); return true; }
  return false;
})
""".replace("__COPILOT_MSG_SELECTOR__", COPILOT_MSG_SELECTOR)


@dataclass
class CopilotWebResult:
    status: str = "ok"  # ok | login_required | stalled | timeout | empty_response | cancelled | error
    text: str = ""
    error: str = ""
    tab_id: str = ""
    url: str = ""
    model_label: str = ""
    elapsed_ms: int = 0
    retried: bool = False
    downloaded_files: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "ok" and bool(self.text)


def _emit_turn_progress(
    *,
    cur_text: str,
    last_text: str,
    thinking_text: str,
    last_thinking: str,
    activity_sig: str,
    last_activity_sig: str,
    activity_len: int,
    last_activity_report_ts: float,
    generating: bool,
    on_text: Callable[[str], None] | None,
    on_progress: Callable[[str], None] | None,
) -> tuple[bool, str, str, str, float, float | None]:
    """Process visible text, thinking header, and collapsed DOM activity heartbeat."""
    changed = False
    change_ts: float | None = None

    def _safe_progress(msg: str) -> None:
        if on_progress:
            try:
                on_progress(msg)
            except Exception:
                pass

    if cur_text != last_text:
        last_text = cur_text
        change_ts = time.monotonic()
        changed = True
        if on_text and cur_text:
            try:
                on_text(cur_text)
            except Exception:
                pass
        if cur_text:
            _safe_progress(f"Copilot 正在生成（已输出 {len(cur_text)} 字）...")
    if thinking_text and thinking_text != last_thinking:
        last_thinking = thinking_text
        if change_ts is None:
            change_ts = time.monotonic()
        changed = True
        _safe_progress(f"Copilot：{thinking_text}")
    if activity_sig and activity_sig != last_activity_sig:
        had_prev = bool(last_activity_sig)
        last_activity_sig = activity_sig
        if generating:
            if change_ts is None:
                change_ts = time.monotonic()
            changed = True
            if had_prev and (change_ts - last_activity_report_ts) >= 3.0:
                last_activity_report_ts = change_ts
                _safe_progress(f"Copilot 深度推理中（折叠推理内容 {activity_len} 字）...")
    return changed, last_text, last_thinking, last_activity_sig, last_activity_report_ts, change_ts


class CopilotWebDriver:
    """Persistent single-tab Copilot Web driver sharing the local Chrome CDP port."""

    _LOOP_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[int, asyncio.Lock]] = WeakKeyDictionary()

    def __init__(self, *, port: int = DEFAULT_CDP_PORT, stall_timeout_s: float = 0.0) -> None:
        self.port = int(port or DEFAULT_CDP_PORT)
        raw_stall = float(stall_timeout_s or 0.0)
        self.stall_timeout_s = 0.0 if raw_stall <= 0.0 else max(20.0, raw_stall)
        self._last_turn_has_downloads = False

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
            "_created": True,
        }

    async def _route_chat(self, cdp: CdpSession, tab: dict, new_chat: bool, target_url: str) -> None:
        destination = COPILOT_HOME_URL if new_chat else target_url.strip()
        if not destination:
            return
        if not new_chat and not extract_copilot_chat_id(destination):
            raise CdpError("无效的 Copilot 续聊地址。")
        tab["_new_chat"] = new_chat
        tab["_target"] = destination
        if new_chat and tab.get("_created"):
            return
        current = await cdp.eval("location.href", timeout=3.0)
        tab["_prior_chat"] = extract_copilot_chat_id(current)
        if not new_chat and (
            current == destination
            or (
                isinstance(current, str)
                and urlparse(current).hostname == urlparse(destination).hostname
                and tab["_prior_chat"] == extract_copilot_chat_id(destination)
            )
        ):
            return
        tab["_previous_document"] = await cdp.eval("performance.timeOrigin", timeout=3.0)
        result = await cdp.send("Page.navigate", {"url": destination}, timeout=8.0)
        if result.get("errorText"):
            raise CdpError(result["errorText"])
        tab.update(url=destination, _created=new_chat)

    @staticmethod
    def _check_chat(tab: dict, state: dict) -> None:
        if not tab.get("_target"):
            return
        url = str(state.get("url") or "")
        if tab["_new_chat"]:
            if (not is_copilot_url(url) or urlparse(url).path.rstrip("/").lower() not in ("", "/home", "/chat", "/chats")
                    or state.get("count") or state.get("generating")):
                raise CdpError(f"未确认 Copilot 已进入空白对话，已中止发送（当前页：{url or 'unknown'}）。")
        elif (urlparse(url).hostname != urlparse(tab["_target"]).hostname
              or extract_copilot_chat_id(url) != extract_copilot_chat_id(tab["_target"])):
            raise CdpError("Copilot 当前对话与续聊目标不一致。")

    async def _cdp_click(self, cdp: CdpSession, x: float, y: float, deadline: float | None = None) -> None:
        await cdp.send(
            "Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y}, timeout=_model_timeout(deadline, 2.0),
        )
        await cdp.send(
            "Input.dispatchMouseEvent",
            {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1},
            timeout=_model_timeout(deadline, 2.0),
        )
        await cdp.send(
            "Input.dispatchMouseEvent",
            {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1},
            timeout=_model_timeout(deadline, 2.0),
        )

    async def _select_model(
        self, cdp: CdpSession, model: str, current_label: str = "", cancel_event: asyncio.Event | None = None,
        deadline: float | None = None,
    ) -> str:
        keywords = _resolve_model_keywords(model)
        if not keywords or (cancel_event is not None and cancel_event.is_set()):
            return current_label
        cur_low = str(current_label or "").lower()
        if cur_low and any(k in cur_low for k in keywords):
            return current_label
        focus_timeout = _model_timeout(deadline, 2.0)
        try:
            await cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True}, timeout=focus_timeout)
        except Exception:
            pass
        for attempt in range(3):
            if cancel_event is not None and cancel_event.is_set():
                return current_label
            if attempt > 0 and await _sleep_or_cancel(_model_timeout(deadline, 1.0), cancel_event):
                return current_label
            after = await self._select_model_once(cdp, keywords, cancel_event=cancel_event, deadline=deadline)
            if cancel_event is not None and cancel_event.is_set():
                return current_label
            _model_timeout(deadline, 3.0)
            if any(k in after.lower() for k in keywords):
                return after
        raise RuntimeError(f"目标模式为 {keywords[0]}，当前模式为 {after or '未知'}")

    async def _select_model_once(
        self, cdp: CdpSession, keywords: tuple[str, ...], cancel_event: asyncio.Event | None = None,
        deadline: float | None = None,
    ) -> str:
        if cancel_event is not None and cancel_event.is_set():
            return ""
        btn = await cdp.eval(
            r"""(() => {
                const b = document.querySelector('button[aria-label*="模型选择器"], button[aria-label*="model selector" i]');
                if (!b) return null;
                const r = b.getBoundingClientRect();
                if (r.width < 2 || r.height < 2) return null;
                return {x: r.x + r.width / 2, y: r.y + r.height / 2, text: (b.innerText || '').trim()};
            })()""",
            timeout=_model_timeout(deadline, 3.0),
        )
        if not isinstance(btn, dict) or (cancel_event is not None and cancel_event.is_set()):
            return ""
        label = str(btn.get("text") or "")
        if any(k in label.lower() for k in keywords):
            return label
        await self._cdp_click(cdp, float(btn["x"]), float(btn["y"]), deadline=deadline)
        menu_opened = True
        try:
            if await _sleep_or_cancel(_model_timeout(deadline, 0.25), cancel_event):
                return ""
            sub_js = r"""(() => {
                const el = [...document.querySelectorAll('[role="menuitem"], .fui-MenuItem')].find(item => {
                    const r = item.getBoundingClientRect();
                    return r.width > 2 && r.height > 2 && item.getAttribute('aria-haspopup') === 'menu';
                });
                if (!el) return null;
                const r = el.getBoundingClientRect();
                return {x: r.x + r.width / 2, y: r.y + r.height / 2};
            })()"""
            kw_json = json.dumps(list(keywords), ensure_ascii=False)
            target_js = f"""(() => {{
                    const kws = {kw_json};
                    const items = [...document.querySelectorAll('[role="menuitemradio"], [role="menuitem"], [role="option"]')];
                    const match = items.find(el => {{
                        if (el.getAttribute('aria-haspopup') === 'menu') return false;
                        const r = el.getBoundingClientRect();
                        if (r.width < 2 || r.height < 2) return false;
                        const txt = (el.innerText || el.getAttribute('aria-label') || '').toLowerCase();
                        return kws.some(k => txt.includes(k));
                    }});
                    if (!match) return null;
                    const r = match.getBoundingClientRect();
                    return {{x: r.x + r.width / 2, y: r.y + r.height / 2}};
                }})()"""
            sub, target = await _poll_model_menu(
                cdp, sub_js, target_js, max_wait_s=2.5, interval_s=0.15,
                cancel_event=cancel_event, deadline=deadline,
            )
            if cancel_event is not None and cancel_event.is_set():
                return ""
            if isinstance(sub, dict):
                await cdp.send(
                    "Input.dispatchMouseEvent",
                    {"type": "mouseMoved", "x": float(sub["x"]), "y": float(sub["y"])},
                    timeout=_model_timeout(deadline, 2.0),
                )
                if await _sleep_or_cancel(_model_timeout(deadline, 0.35), cancel_event):
                    return ""
                target = await cdp.eval(target_js, timeout=_model_timeout(deadline, 3.0))
                if cancel_event is not None and cancel_event.is_set():
                    return ""
                if not isinstance(target, dict):
                    await self._cdp_click(cdp, float(sub["x"]), float(sub["y"]), deadline=deadline)
                    if await _sleep_or_cancel(_model_timeout(deadline, 0.15), cancel_event):
                        return ""
                    target = await _poll_eval_dict(
                        cdp, target_js, max_wait_s=1.5, interval_s=0.15,
                        cancel_event=cancel_event, deadline=deadline,
                    )
                    if cancel_event is not None and cancel_event.is_set():
                        return ""
            if isinstance(target, dict):
                await self._cdp_click(cdp, float(target["x"]), float(target["y"]), deadline=deadline)
                menu_opened = False
                if await _sleep_or_cancel(_model_timeout(deadline, 0.35), cancel_event):
                    return ""
        finally:
            if menu_opened:
                try:
                    async with asyncio.timeout(0.8):
                        for event_type in ("rawKeyDown", "keyUp"):
                            await cdp.send(
                                "Input.dispatchKeyEvent",
                                {"type": event_type, "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27},
                                timeout=0.8,
                            )
                except Exception:
                    pass
        if cancel_event is not None and cancel_event.is_set():
            return ""
        after = await cdp.eval(
            r"""(() => {
                const b = document.querySelector('button[aria-label*="模型选择器"], button[aria-label*="model selector" i]');
                return b ? (b.innerText || b.getAttribute('aria-label') || '').trim().slice(0, 40) : '';
            })()""",
            timeout=_model_timeout(deadline, 3.0),
        )
        return str(after or "")

    async def _upload_files(
        self,
        cdp: CdpSession,
        files: list[Path],
        cancel_event: asyncio.Event | None = None,
        deadline: float | None = None,
        on_progress: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        resolved = [str(p.resolve()) for p in files if p.is_file()]
        if not resolved:
            return {"ok": True, "reason": "no_files"}

        def _rem_timeout(cap: float) -> float | None:
            if deadline is None:
                return cap
            rem = deadline - time.monotonic()
            if rem <= 0.0:
                return None
            return min(cap, rem)

        async with CopilotUploadMonitor(cdp, deadline=deadline) as monitor:
            selector = 'input[type="file"]#upload-file-button, input[type="file"]'
            object_id = ""
            eval_t = _rem_timeout(3.0)
            if eval_t is None:
                return {"ok": False, "reason": "deadline_exceeded"}
            try:
                eval_res = await cdp.send(
                    "Runtime.evaluate",
                    {
                        "expression": f"document.querySelector({json.dumps(selector)})",
                        "returnByValue": False,
                    },
                    timeout=eval_t,
                )
                if isinstance(eval_res, dict):
                    result_obj = eval_res.get("result")
                    if isinstance(result_obj, dict):
                        object_id = str(result_obj.get("objectId") or "")
            except Exception:
                object_id = ""
            if cancel_event is not None and cancel_event.is_set():
                return {"ok": False, "reason": "cancelled"}
            if deadline is not None and time.monotonic() >= deadline:
                return {"ok": False, "reason": "deadline_exceeded"}
            uploaded = False
            if object_id:
                try:
                    set_t = _rem_timeout(10.0)
                    if set_t is None:
                        return {"ok": False, "reason": "deadline_exceeded"}
                    await cdp.send("DOM.setFileInputFiles", {"objectId": object_id, "files": resolved}, timeout=set_t)
                    uploaded = True
                except Exception:
                    uploaded = False
                finally:
                    rel_t = _rem_timeout(2.0)
                    if rel_t is not None:
                        try:
                            await cdp.send("Runtime.releaseObject", {"objectId": object_id}, timeout=rel_t)
                        except Exception:
                            pass
            if not uploaded:
                if cancel_event is not None and cancel_event.is_set():
                    return {"ok": False, "reason": "cancelled"}
                dom_en_t = _rem_timeout(3.0)
                if dom_en_t is None:
                    return {"ok": False, "reason": "deadline_exceeded"}
                await cdp.send("DOM.enable", {}, timeout=dom_en_t)
                doc_t = _rem_timeout(5.0)
                if doc_t is None:
                    return {"ok": False, "reason": "deadline_exceeded"}
                root = await cdp.send("DOM.getDocument", {"depth": -1}, timeout=doc_t)
                root_id = int((root.get("root") or {}).get("nodeId") or 0)
                if not root_id:
                    raise CdpError("Cannot query DOM document root for Copilot file upload.")
                q_t = _rem_timeout(3.0)
                if q_t is None:
                    return {"ok": False, "reason": "deadline_exceeded"}
                q = await cdp.send(
                    "DOM.querySelector",
                    {"nodeId": root_id, "selector": selector},
                    timeout=q_t,
                )
                nid = int(q.get("nodeId") or 0)
                if not nid:
                    raise CdpError("Copilot file input element not found.")
                if cancel_event is not None and cancel_event.is_set():
                    return {"ok": False, "reason": "cancelled"}
                set_t = _rem_timeout(10.0)
                if set_t is None:
                    return {"ok": False, "reason": "deadline_exceeded"}
                await cdp.send("DOM.setFileInputFiles", {"nodeId": nid, "files": resolved}, timeout=set_t)
            stems = [Path(f).stem.lower() for f in resolved]
            total_bytes = 0
            for f in resolved:
                try:
                    total_bytes += Path(f).stat().st_size
                except OSError:
                    pass
            return await wait_for_upload_ready(
                cdp, stems, monitor, total_bytes=total_bytes, cancel_event=cancel_event, deadline=deadline,
                on_progress=on_progress, sleep_fn=_sleep_or_cancel,
            )

    async def _submit_prompt(
        self,
        cdp: CdpSession,
        prompt: str,
        cancel_event: asyncio.Event | None = None,
        deadline: float | None = None,
    ) -> bool:
        def _stopped() -> bool:
            return (cancel_event is not None and cancel_event.is_set()) or (
                deadline is not None and time.monotonic() >= deadline
            )

        if _stopped():
            return False
        try:
            await cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True}, timeout=2.0)
        except Exception:
            pass
        focused = await cdp.eval(_FOCUS_INPUT_JS, timeout=3.0)
        if not focused:
            raise CdpError("Copilot input textbox not found or not focusable.")
        if _stopped():
            return False
        await cdp.send("Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8}, timeout=2.0)
        await cdp.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8}, timeout=2.0)
        await cdp.send("Input.insertText", {"text": prompt}, timeout=5.0)
        if await _sleep_or_cancel(0.15, cancel_event):
            return False
        if _stopped():
            return False
        self._send_dispatched = True
        ok, err_msg = await click_send_and_verify(
            cdp, click_send_js=_CLICK_SEND_OR_RETRY_JS, cancel_event=cancel_event, deadline=deadline,
        )
        if not ok and err_msg:
            raise CdpError(err_msg)
        return ok

    def _sync_state_meta(self, st: dict[str, Any], last_url: str, last_model: str) -> tuple[str, str]:
        if st.get("url"):
            last_url = str(st.get("url") or "")
        if st.get("model_label"):
            last_model = str(st.get("model_label") or "")
        if "has_blob_downloads" in st:
            self._last_turn_has_downloads = bool(st.get("has_blob_downloads"))
        return last_url, last_model

    async def _refresh_if_omitted(
        self,
        cdp: CdpSession,
        *,
        baseline_count: int,
        prev_text: str,
        deadline: float,
        cancel_event: asyncio.Event | None,
        was_generating: bool,
        state: dict[str, Any],
        on_text: Callable[[str], None] | None,
    ) -> bool:
        """Force a full snapshot if the latest poll omitted text."""
        if not state["last_omitted"] or (cancel_event is not None and cancel_event.is_set()):
            return False
        rem = deadline - time.monotonic()
        if rem <= 0.0:
            return False
        try:
            fresh = await cdp.eval(_copilot_state_js(None), timeout=min(1.5, rem))
        except Exception:
            return False
        if not isinstance(fresh, dict):
            return False
        state["last_url"], state["last_model"] = self._sync_state_meta(fresh, state["last_url"], state["last_model"])
        if fresh.get("reply_text_omitted"):
            return False
        return _sync_omitted_snapshot_state(
            fresh,
            baseline_count=baseline_count,
            prev_text=prev_text,
            was_generating=was_generating,
            deadline=deadline,
            state=state,
            on_text=on_text,
        )

    async def _wait_response(
        self,
        cdp: CdpSession,
        *,
        baseline_count: int,
        prev_text: str,
        timeout_s: float,
        cancel_event: asyncio.Event | None = None,
        on_progress: Callable[[str], None] | None = None,
        on_text: Callable[[str], None] | None = None,
    ) -> tuple[str, str, str, str, str]:
        """Return (status, text, model_label, latest_url, error)."""
        self._last_turn_has_downloads = False
        deadline = (time.monotonic() + timeout_s) if (timeout_s and timeout_s > 0.0) else float("inf")
        last_thinking = ""
        last_activity_sig = ""
        last_activity_report_ts = 0.0
        st_ctx: dict[str, Any] = {
            "last_change": time.monotonic(),
            "last_text": "",
            "last_sig": None,
            "last_omitted": False,
            "last_model": "",
            "last_url": "",
            "settled_since": None,
            "retry_err_since": None,
        }

        while time.monotonic() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                return "cancelled", st_ctx["last_text"], st_ctx["last_model"], st_ctx["last_url"], ""
            rem = deadline - time.monotonic()
            if rem <= 0.0:
                break
            try:
                st = await cdp.eval(_copilot_state_js(st_ctx["last_sig"]), timeout=min(5.0, rem))
            except TimeoutError:
                if time.monotonic() >= deadline:
                    break
                raise
            if cancel_event is not None and cancel_event.is_set():
                return "cancelled", st_ctx["last_text"], st_ctx["last_model"], st_ctx["last_url"], ""
            if not isinstance(st, dict):
                poll_s = _compute_poll_interval(
                    is_new_turn=bool(st_ctx["last_text"]),
                    changed=False, generating=False, near_done=False, has_error=True, unchanged_s=0.0,
                )
                sleep_s = _clamp_poll_sleep(poll_s, deadline - time.monotonic())
                if sleep_s is None:
                    break
                if await _sleep_or_cancel(sleep_s, cancel_event):
                    return "cancelled", st_ctx["last_text"], st_ctx["last_model"], st_ctx["last_url"], ""
                continue
            st_ctx["last_url"], st_ctx["last_model"] = self._sync_state_meta(st, st_ctx["last_url"], st_ctx["last_model"])
            if st.get("login"):
                return "login_required", "", st_ctx["last_model"], st_ctx["last_url"], "Copilot 会话需要登录，请在浏览器中完成微软账号登录后重试。"
            count = _safe_int(st.get("count"), coerce=True)
            reply_omitted = bool(st.get("reply_text_omitted"))
            st_ctx["last_omitted"] = reply_omitted
            cur_text = st_ctx["last_text"] if reply_omitted else str(st.get("reply_text") or "").strip()
            thinking_text = str(st.get("thinking_text") or "").strip()
            generating = bool(st.get("generating"))
            done_toolbar = bool(st.get("done_toolbar"))
            has_retry = bool(st.get("has_retry"))

            changed = False
            is_new_turn = _is_new_copilot_turn(count, baseline_count, cur_text, prev_text)
            if is_new_turn:
                if not reply_omitted:
                    sig_val = st.get("reply_sig")
                    st_ctx["last_sig"] = (sig_val if isinstance(sig_val, str) and sig_val else None) if cur_text else None
                changed, st_ctx["last_text"], last_thinking, last_activity_sig, last_activity_report_ts, change_ts = _emit_turn_progress(
                    cur_text=cur_text, last_text=st_ctx["last_text"],
                    thinking_text=thinking_text, last_thinking=last_thinking,
                    activity_sig=str(st.get("activity_sig") or ""), last_activity_sig=last_activity_sig,
                    activity_len=_safe_int(st.get("activity_len"), coerce=True),
                    last_activity_report_ts=last_activity_report_ts,
                    generating=generating, on_text=on_text, on_progress=on_progress,
                )
                if changed:
                    st_ctx["last_change"] = change_ts if change_ts is not None else time.monotonic()
                    st_ctx["settled_since"] = None
                    st_ctx["retry_err_since"] = None
                if has_retry and not generating and not done_toolbar:
                    if st_ctx["retry_err_since"] is None:
                        st_ctx["retry_err_since"] = time.monotonic()
                    elif (time.monotonic() - st_ctx["retry_err_since"]) >= _RETRY_ERROR_GRACE_S:
                        if await self._refresh_if_omitted(
                            cdp, baseline_count=baseline_count, prev_text=prev_text, deadline=deadline,
                            cancel_event=cancel_event, was_generating=generating, state=st_ctx, on_text=on_text,
                        ):
                            continue
                        return "empty_response", st_ctx["last_text"] or cur_text, st_ctx["last_model"], st_ctx["last_url"], "Copilot 生成异常中止（页面出现重试按钮）"
                else:
                    st_ctx["retry_err_since"] = None
                if cur_text and not generating and done_toolbar:
                    if st_ctx["settled_since"] is None:
                        st_ctx["settled_since"] = time.monotonic()
                    elif (time.monotonic() - st_ctx["settled_since"]) >= _SETTLE_GRACE_S:
                        return "ok", cur_text, st_ctx["last_model"], st_ctx["last_url"], ""
                else:
                    st_ctx["settled_since"] = None
            else:
                st_ctx["retry_err_since"] = None
                if not st_ctx["last_text"]:
                    st_ctx["last_sig"] = None
                if generating:
                    changed, _, last_thinking, last_activity_sig, last_activity_report_ts, change_ts = _emit_turn_progress(
                        cur_text="", last_text="",
                        thinking_text=thinking_text, last_thinking=last_thinking,
                        activity_sig=str(st.get("activity_sig") or ""), last_activity_sig=last_activity_sig,
                        activity_len=_safe_int(st.get("activity_len"), coerce=True),
                        last_activity_report_ts=last_activity_report_ts,
                        generating=generating, on_text=None, on_progress=on_progress,
                    )
                    if changed:
                        st_ctx["last_change"] = change_ts if change_ts is not None else time.monotonic()
            now = time.monotonic()
            unchanged_s = max(0.0, now - st_ctx["last_change"])
            if self.stall_timeout_s > 0.0:
                eff_stall_s = max(self.stall_timeout_s, 240.0) if generating else self.stall_timeout_s
                if unchanged_s >= eff_stall_s:
                    if await self._refresh_if_omitted(
                        cdp, baseline_count=baseline_count, prev_text=prev_text, deadline=deadline,
                        cancel_event=cancel_event, was_generating=generating, state=st_ctx, on_text=on_text,
                    ):
                        continue
                    return "stalled", st_ctx["last_text"], st_ctx["last_model"], st_ctx["last_url"], f"Copilot 超过 {int(eff_stall_s)}s 未完成生成"
            poll_s = _compute_poll_interval(
                is_new_turn=is_new_turn, changed=changed, generating=generating,
                near_done=st_ctx["settled_since"] is not None or done_toolbar,
                has_error=st_ctx["retry_err_since"] is not None, unchanged_s=unchanged_s,
            )
            sleep_s = _clamp_poll_sleep(poll_s, deadline - now)
            if sleep_s is None:
                break
            if await _sleep_or_cancel(sleep_s, cancel_event):
                return "cancelled", st_ctx["last_text"], st_ctx["last_model"], st_ctx["last_url"], ""

        return "timeout", st_ctx["last_text"], st_ctx["last_model"], st_ctx["last_url"], f"Copilot 响应超时（>{int(timeout_s)}s）"

    @staticmethod
    async def _stop_generation(cdp: CdpSession) -> None:
        try:
            async with asyncio.timeout(1.2):
                await cdp.eval(f"({_CLICK_SEND_OR_RETRY_JS})('stop')", timeout=1.0)
        except Exception:
            pass

    async def _finish_session(self, cdp: CdpSession, stop: bool) -> None:
        try:
            if stop:
                await self._stop_generation(cdp)
        finally:
            await cdp.close()

    async def _wait_chat_ready(self, cdp, tab, cancel_event, total_deadline, t0, cancelled, timed_out):
        started = time.monotonic()
        cold = tab.get("_created") or "_previous_document" in tab
        ready_wait_s = _COLD_OPEN_READY_TIMEOUT_S if cold else _EXISTING_TAB_READY_TIMEOUT_S
        ready_deadline = min(started + ready_wait_s, total_deadline)
        stopped = False
        st0: dict[str, Any] = {}
        while time.monotonic() < ready_deadline:
            if cancel_event is not None and cancel_event.is_set():
                return cancelled()
            if time.monotonic() >= total_deadline:
                return timed_out(str(st0.get("url") or tab["url"]))
            try:
                cand = await cdp.eval(_COPILOT_STATE_JS, timeout=4.0)
            except CdpError:
                if not cold:
                    raise
                cand = None
            if cancel_event is not None and cancel_event.is_set():
                return cancelled()
            if isinstance(cand, dict) and cand.get("documentStart") != tab.get("_previous_document", -1):
                st0 = cand
                if st0.get("login"):
                    return CopilotWebResult(
                        status="login_required",
                        error="Copilot 需要登录，请在浏览器中完成微软账号登录。",
                        tab_id=tab["id"],
                        url=str(st0.get("url") or tab["url"]),
                        elapsed_ms=int((time.perf_counter() - t0) * 1000),
                    )
                if st0.get("ready") or st0.get("generating"):
                    self._check_chat(tab, st0)
                if st0.get("ready") and not st0.get("generating"):
                    return st0
                if st0.get("generating") and not stopped and time.monotonic() >= started + 2.0:
                    stopped = True
                    await self._stop_generation(cdp)
            if await _sleep_or_cancel(0.4, cancel_event):
                return cancelled()
        else:
            if time.monotonic() >= total_deadline:
                return timed_out(str(st0.get("url") or tab["url"]))
            return CopilotWebResult(
                status="error",
                error="Copilot 页面输入框未就绪，请确认标签页已加载完成。",
                tab_id=tab["id"],
                url=str(st0.get("url") or tab["url"]),
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
            )

    async def _prepare_and_submit(
        self, cdp: CdpSession, tab: dict[str, Any], clean_prompt: str, model: str,
        files: list[str | Path] | None, attach_repo_root: str | Path | None,
        cancel_event: asyncio.Event | None, on_progress: Callable[[str], None] | None,
        total_deadline: float, t0: float, cancelled: Callable[[], CopilotWebResult],
        timed_out: Callable[[str], CopilotWebResult],
        on_model_applied: Callable[[str, str], None] | None = None,
        attach_target_files: list[str] | None = None,
    ) -> dict[str, Any] | CopilotWebResult:
        tab_id = tab.get("id") or ""
        st0 = await self._wait_chat_ready(cdp, tab, cancel_event, total_deadline, t0, cancelled, timed_out)
        if isinstance(st0, CopilotWebResult):
            return st0
        model = str(model or "").strip() or "deep"
        try:
            applied_label = await self._select_model(
                cdp, model, str(st0.get("model_label") or ""),
                cancel_event=cancel_event, deadline=total_deadline,
            )
        except CdpError:
            raise
        except TimeoutError:
            return timed_out(str(st0.get("url") or tab["url"]))
        except Exception as exc:
            if cancel_event is not None and cancel_event.is_set():
                return cancelled()
            return CopilotWebResult(
                status="error", error=f"Copilot 模式切换失败：{exc}",
                tab_id=tab_id, url=str(st0.get("url") or tab["url"]),
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
            )
        if cancel_event is not None and cancel_event.is_set():
            return cancelled()
        if on_model_applied:
            resolved_label = str(applied_label or "").strip() or copilot_model_label(model)
            if resolved_label:
                try:
                    on_model_applied(resolved_label, "")
                except Exception:
                    pass

        if time.monotonic() >= total_deadline:
            return timed_out(str(st0.get("url") or tab["url"]))
        upload_paths: list[Path] = [Path(f) for f in (files or []) if str(f or "").strip()]
        tmp_repo_pdf: Path | None = None
        effective_prompt = clean_prompt
        self._pending_archive_commit = None
        try:
            if attach_repo_root:
                if on_progress:
                    on_progress("正在打包仓库为 PDF 附件并上传至 Copilot...")
                try:
                    cid = extract_copilot_chat_id(st0.get("url"))
                    archive_key = f"{tab_id}:{cid}" if cid else tab_id
                    plan = await asyncio.to_thread(
                        _ARCHIVE_TRACKER.prepare, self.port, archive_key, attach_repo_root,
                        tab_created=bool(tab.get("_created")), full_builder=build_repo_archive_pdf,
                        target_files=attach_target_files,
                    )
                    if plan.pdf_path is not None:
                        tmp_repo_pdf = plan.pdf_path
                        upload_paths.append(tmp_repo_pdf)
                    if plan.prompt_prefix:
                        effective_prompt = plan.prompt_prefix + clean_prompt
                    self._pending_archive_commit = (archive_key, Path(attach_repo_root), plan.hashes)
                except (FileNotFoundError, RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
                    if tab.get("_new_chat"):
                        raise CdpError(f"新对话全量仓库 PDF 打包失败：{exc}") from exc
                    if on_progress:
                        on_progress(f"仓库 PDF 打包跳过（{exc}），继续纯文本提问...")
                    tmp_repo_pdf = None
            if cancel_event is not None and cancel_event.is_set():
                return cancelled()
            if time.monotonic() >= total_deadline:
                return timed_out(str(st0.get("url") or tab["url"]))
            if upload_paths:
                up_res = await self._upload_files(
                    cdp, upload_paths, cancel_event=cancel_event, deadline=total_deadline, on_progress=on_progress,
                )
                if isinstance(up_res, dict) and not up_res.get("ok"):
                    reason = str(up_res.get("reason") or "")
                    if reason == "cancelled" or (cancel_event is not None and cancel_event.is_set()):
                        return cancelled()
                    if reason == "deadline_exceeded":
                        return timed_out(str(st0.get("url") or tab["url"]))
                    if reason == "upload_max_timeout":
                        return CopilotWebResult(
                            status="timeout",
                            error="Copilot 附件上传超时，已中止发送以避免干等。",
                            tab_id=tab_id,
                            url=str(st0.get("url") or tab["url"]),
                            elapsed_ms=int((time.perf_counter() - t0) * 1000),
                        )
                    err_detail = "上传网络请求失败" if reason == "upload_network_failed" else (reason or "上传未就绪")
                    return CopilotWebResult(
                        status="error",
                        error=f"Copilot 附件上传未就绪（{err_detail}），已中止发送以避免干等。",
                        tab_id=tab_id,
                        url=str(st0.get("url") or tab["url"]),
                        elapsed_ms=int((time.perf_counter() - t0) * 1000),
                    )
                if on_progress:
                    try:
                        on_progress("附件已上传就绪，正在发送提示词...")
                    except Exception:
                        pass
            if cancel_event is not None and cancel_event.is_set():
                return cancelled()
            if time.monotonic() >= total_deadline:
                return timed_out(str(st0.get("url") or tab["url"]))
            if tab.get("_target"):
                latest_state = await cdp.eval(_COPILOT_STATE_JS, timeout=4.0)
                self._check_chat(tab, latest_state if isinstance(latest_state, dict) else {})
            submitted = await self._submit_prompt(
                cdp, effective_prompt, cancel_event=cancel_event, deadline=total_deadline
            )
            if not submitted:
                if cancel_event is not None and cancel_event.is_set():
                    return cancelled()
                return timed_out(str(st0.get("url") or tab["url"]))
            if on_progress:
                try:
                    on_progress("已发送至 Copilot，等待响应...")
                except Exception:
                    pass
        finally:
            if tmp_repo_pdf is not None:
                try:
                    tmp_repo_pdf.unlink(missing_ok=True)
                except Exception:
                    pass
        return st0

    async def _close_turn(self, cdp, stop, cancellation):
        # Keep the port locked until Stop and close finish, even on a second cancel.
        cleanup = asyncio.create_task(self._finish_session(cdp, stop))
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError as exc:
                cancellation = cancellation or exc
            except Exception:
                break
        if cancellation is not None:
            if not cleanup.cancelled():
                cleanup.exception()
            raise cancellation
        cleanup.result()

    async def ask(
        self,
        prompt: str,
        *,
        new_chat: bool = False,
        target_url: str = "",
        model: str = "deep",
        files: list[str | Path] | None = None,
        attach_repo_root: str | Path | None = None,
        attach_target_files: list[str] | None = None,
        timeout_s: float = 0.0,
        cancel_event: asyncio.Event | None = None,
        on_progress: Callable[[str], None] | None = None,
        on_text: Callable[[str], None] | None = None,
        on_model_applied: Callable[[str, str], None] | None = None,
    ) -> CopilotWebResult:
        clean_prompt = str(prompt or "").strip()
        if not clean_prompt:
            raise ValueError("prompt cannot be empty.")

        t0 = time.perf_counter()
        total_deadline = (time.monotonic() + timeout_s) if (timeout_s and timeout_s > 0.0) else float("inf")
        tab_id = ""
        status = ""

        def cancelled() -> CopilotWebResult:
            return CopilotWebResult(status="cancelled", tab_id=tab_id, elapsed_ms=int((time.perf_counter() - t0) * 1000))

        def timed_out(url: str = "") -> CopilotWebResult:
            nonlocal status
            status = "timeout"
            return CopilotWebResult(
                status="timeout", error=f"Copilot 响应超时（>{int(timeout_s)}s）",
                tab_id=tab_id, url=url, elapsed_ms=int((time.perf_counter() - t0) * 1000),
            )

        if cancel_event is not None and cancel_event.is_set():
            return cancelled()
        lock = self._lock()
        if total_deadline < float("inf"):
            lock_remaining = total_deadline - time.monotonic()
            if lock_remaining <= 0.0:
                return timed_out()
            try:
                async with asyncio.timeout(lock_remaining):
                    await lock.acquire()
            except TimeoutError:
                return timed_out()
        else:
            await lock.acquire()
        try:
            if cancel_event is not None and cancel_event.is_set():
                return cancelled()
            if time.monotonic() >= total_deadline:
                return timed_out()
            tab = await self._acquire_tab()
            tab_id = tab.get("id") or ""
            if cancel_event is not None and cancel_event.is_set():
                return cancelled()
            ws_url = tab.get("wsUrl") or ""
            if not ws_url:
                return CopilotWebResult(
                    status="error", error="Copilot tab has no WebSocket URL.",
                    tab_id=tab_id, elapsed_ms=int((time.perf_counter() - t0) * 1000),
                )
            cdp = CdpSession(ws_url)
            self._send_dispatched = False
            response_done = False
            cancellation: asyncio.CancelledError | None = None
            try:
                await cdp.connect(timeout=8.0)
                if time.monotonic() >= total_deadline:
                    return timed_out(str(tab.get("url") or ""))
                await self._route_chat(cdp, tab, new_chat, target_url)
                prepared = await self._prepare_and_submit(
                    cdp, tab, clean_prompt, model, files, attach_repo_root, cancel_event,
                    on_progress, total_deadline, t0, cancelled, timed_out,
                    on_model_applied=on_model_applied,
                    attach_target_files=attach_target_files,
                )
                if isinstance(prepared, CopilotWebResult):
                    status = prepared.status
                    return prepared
                self._send_dispatched = True
                st0 = prepared
                baseline_count = _safe_int(st0.get("count"), coerce=True)
                prev_text = str(st0.get("reply_text") or "").strip()
                remaining = total_deadline - time.monotonic()
                if remaining <= 0:
                    if cancel_event is not None and cancel_event.is_set():
                        return cancelled()
                    return timed_out(str(st0.get("url") or tab["url"]))
                status, text, model_label, latest_url, err = await self._wait_response(
                    cdp, baseline_count=baseline_count, prev_text=prev_text, timeout_s=remaining,
                    cancel_event=cancel_event, on_progress=on_progress, on_text=on_text,
                )
                retried = False
                if status in ("stalled", "empty_response") and not (cancel_event and cancel_event.is_set()):
                    remaining = total_deadline - time.monotonic()
                    if remaining <= 0:
                        status, err = "timeout", timed_out().error
                    elif await cdp.eval(f"({_CLICK_SEND_OR_RETRY_JS})('retry')", timeout=3.0):
                        retried = True
                        remaining = total_deadline - time.monotonic()
                        if remaining <= 0:
                            status, err = "timeout", timed_out().error
                        else:
                            status, text, model_label, latest_url, err = await self._wait_response(
                                cdp, baseline_count=baseline_count, prev_text=prev_text,
                                timeout_s=(remaining if remaining < float("inf") else 0.0), cancel_event=cancel_event,
                                on_progress=on_progress, on_text=on_text,
                            )
                response_done = status == "ok"
                pending = getattr(self, "_pending_archive_commit", None)
                cid = extract_copilot_chat_id(latest_url)
                if new_chat and cid and cid == tab.get("_prior_chat"):
                    raise CdpError("Copilot 返回了原对话，已取消登记。")
                if new_chat and pending and cid:
                    pending = (f"{tab_id}:{cid}", *pending[1:])
                _ARCHIVE_TRACKER.finalize_turn(self.port, pending, status=status, text=text)
                downloaded_files: list[dict[str, Any]] = []
                if cancel_event is not None and cancel_event.is_set():
                    status, err = "cancelled", ""
                elif status == "ok" and self._last_turn_has_downloads:
                    dl_rem = 15.0 if total_deadline == float("inf") else max(3.0, min(15.0, total_deadline - time.monotonic()))
                    try:
                        downloaded_files = await extract_copilot_blob_downloads(cdp, timeout_s=dl_rem)
                    except Exception:
                        downloaded_files = []
                return CopilotWebResult(
                    status=status, text=text, error=err, tab_id=tab["id"],
                    url=latest_url or str(st0.get("url") or tab["url"]),
                    model_label=model_label, elapsed_ms=int((time.perf_counter() - t0) * 1000),
                    retried=retried, downloaded_files=downloaded_files,
                )
            except asyncio.CancelledError as exc:
                cancellation = exc
                raise
            finally:
                stop = self._send_dispatched and not response_done and (
                    cancellation is not None
                    or (cancel_event is not None and cancel_event.is_set())
                    or status in ("timeout", "stalled")
                )
                await self._close_turn(cdp, stop, cancellation)
        finally:
            lock.release()
