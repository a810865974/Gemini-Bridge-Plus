"""One-shot Gemini Web submissions over a leased CDP session."""
from __future__ import annotations

import asyncio
import inspect
import json
import math
import os
import random
import re
import tempfile
import uuid
import weakref
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic
from typing import Any, Literal
from urllib.parse import urlparse

from .cdp_client import CdpError, CdpSession
from .chrome_pool import (
    APP_URL,
    ChromePoolConfig,
    ChromeTabPool,
    RateLimitedError,
    TabLease,
    is_chrome_on_current_desktop,
)
from .net_tap import (
    begin_net_tap_turn,
    build_read_net_tap_turn_expr,
    clear_net_tap_turn,
    install_net_tap,
    is_net_tap_enabled,
    read_net_tap_turn,
)


OVERSIZED_PROMPT_ATTACH_CHARS = 18_000


def _oversized_prompt_threshold() -> int:
    raw = os.environ.get("GEMINI_WEB_ATTACH_PROMPT_CHARS", "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    return OVERSIZED_PROMPT_ATTACH_CHARS


def _prepare_oversized_prompt_attachment(prompt: str, task_id: str) -> tuple[str, Path | None]:
    """When prompt exceeds threshold, spill body to a temp UTF-8 .txt attachment while preserving @Connector prefix."""
    threshold = _oversized_prompt_threshold()
    if threshold <= 0 or len(prompt) < threshold:
        return prompt, None
    connector_name, body = _split_connector_prefix(prompt)
    payload_text = body if connector_name else prompt
    if not payload_text.strip():
        return prompt, None
    tmp_path: Path | None = None
    try:
        tmp_dir = Path(tempfile.gettempdir()) / "arcpilot_web_prompts"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            try:
                os.chmod(tmp_dir, 0o700)
            except OSError:
                pass
        fd, raw_path = tempfile.mkstemp(
            prefix=f"prompt_{task_id[:12]}_",
            suffix=".txt",
            dir=str(tmp_dir),
        )
        tmp_path = Path(raw_path)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload_text)
    except OSError:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        return prompt, None
    prefix = f"@{connector_name} " if connector_name else ""
    wrapper = (
        f"{prefix}完整提示词内容较长（{len(payload_text)} 字符），已作为 UTF-8 文本附件 `{tmp_path.name}` 上传。"
        "请先完整读取附件内容，再严格按其中的指令与格式要求执行并回复。"
    )
    return wrapper, tmp_path


@dataclass
class GeminiWebResult:
    ok: bool
    text: str
    thoughts: str = ""
    status: Literal[
        "ok", "rate_limited", "login_required", "stalled", "timeout", "cancelled", "refused", "empty_response", "error"
    ] = "ok"
    error: str = ""
    source: str = ""
    protocol: str = ""
    tab_id: str = ""
    url: str = ""
    cid: str = ""
    rid: str = ""
    rcid: str = ""
    thinking_level_applied: str = ""
    thinking_level_warning: str = ""
    media_paths: list[str] = field(default_factory=list)
    elapsed_s: float = 0.0
    model_applied: str = ""
    model_warning: str = ""
    retry_after_sec: float | None = None
    connector_activated: bool | None = None
    connector_warning: str = ""
    input_method: str = ""
    tab_reset_reason: str = ""
    refusal_retried: bool = False
    empty_retried: bool = False
    zero_signal_retried: bool = False
    zero_signal_fresh: bool = True
    page_visibility: str = ""
    viewport: str = ""
    net_tap_diag: list[str] = field(default_factory=list)


_HEAVY = re.compile(
    r"审计|架构|排错|根因|严格检查|深度分析|推导|证明|重构方案|对比权衡|"
    r"audit|architecture|root\s*cause|deep\s*analysis|proof", re.I,
)
_ROUTES = {"light": ("fast", "medium"), "standard": ("deep", "medium"), "heavy": ("deep", "high")}


def classify_gemini_web_complexity(prompt: str) -> Literal["light", "standard", "heavy"]:
    text = prompt.strip()
    if len(text) > 1500 or _HEAVY.search(text):
        return "heavy"
    return "light" if len(text) < 300 else "standard"


def resolve_gemini_web_route(
    prompt: str, *, model_policy: str = "auto", effort_policy: str = "auto",
    explicit_model: str = "", explicit_effort: str = "",
) -> dict[str, str]:
    complexity = classify_gemini_web_complexity(prompt)
    default_model, default_effort = _ROUTES[complexity]
    model = (explicit_model or "").strip()
    if not model or model.lower() == "auto":
        model = (model_policy or "").strip()
    if not model or model.lower() == "auto":
        model = default_model
    effort = (explicit_effort or "").strip().lower()
    if effort in ("xhigh", "max", "ultra"):
        effort = "high"
    if effort not in ("low", "medium", "high"):
        effort = (effort_policy or "").strip().lower()
    if effort not in ("low", "medium", "high"):
        effort = default_effort
    return {"complexity": complexity, "model": model, "effort": effort}


# Expressions run in an IIFE. Never keep DOM nodes on the page's global object.
_DOM = """
const visible = e => e && e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
const first = s => [...document.querySelectorAll(s)].find(visible);
const box = first('rich-textarea [contenteditable=true], [role=textbox][contenteditable=true], textarea');
const responses = [...document.querySelectorAll('model-response')];
const last = responses.at(-1);
const downloads = () => [...(last?.querySelectorAll(
    'button[aria-label*="Download" i],button[aria-label*="下载"],button[data-test-id*="download"]'
) || [])].filter(visible);
const point = e => {
    if (!e || e.disabled || e.getAttribute('aria-disabled') === 'true') return null;
    e.scrollIntoView({block:'center',behavior:'instant'});
    const r = e.getBoundingClientRect(), x = r.x+r.width/2, y = r.y+r.height/2;
    return e.contains(document.elementFromPoint(x,y)) ? {x, y, width: r.width, height: r.height} : null;
};
"""


def _js(body: str) -> str:
    return "(() => {" + _DOM + body + "})()"


_STATE = _js(r"""
const alert = first('[role=alert], .error-message, .response-error')?.innerText || '';
const signIn = !box && (first('a[href*="accounts.google.com/ServiceLogin"], a[href*="accounts.google.com/signin"], button[aria-label="Sign in"], button[aria-label="登录"]')
    || [...document.querySelectorAll('button,a')].some(e => visible(e) && /^(sign in|登录)$/i.test(e.innerText.trim())));
const modeReady = !!first('button[data-test-id="bard-mode-menu-button"], button.input-area-switch');
const sidebarReady = !!first('bard-sidenav, side-navigation-content, [data-test-id="new-chat-button"], [data-test-id="conversation"], nav, [role="navigation"]');
const loadingUi = !!first('mat-spinner, mat-progress-bar, [role="progressbar"]');
const domErrorUi = !!(last && [...last.querySelectorAll('[role="alert"], .error-message, .response-error')].some(visible));
const retryVisible = !!(last && (
    [...last.querySelectorAll(
        'button[aria-label*="Redo" i], button[aria-label*="Regenerate" i], '
        + 'button[aria-label*="重做"], button[aria-label*="重試"], '
        + 'button[aria-label*="重试"], button[aria-label*="重新生成"], '
        + 'button[data-test-id*="regenerate"], button[data-test-id*="redo"]'
    )].some(visible)
    || [...last.querySelectorAll('button:has(mat-icon[fonticon="refresh"])')].some(visible)
));
const isThoughtNode = e => !!e.closest('model-thoughts, .thoughts-container, [data-test-id*="thought"]');
const lastBody = last && [...last.querySelectorAll('message-content .markdown, message-content, .model-response-text, .markdown')]
    .find(e => !isThoughtNode(e) && visible(e));
const lastTextLen = (lastBody?.innerText || '').trim().length;
const statusEl = last && [...last.querySelectorAll(
    'tool-use-chip, extension-chip, model-thoughts button, .thinking-header, '
    + '[data-test-id*="thinking"], [data-test-id*="extension"], [aria-live="polite"], [role="status"]'
)].find(e => visible(e) && (e.innerText || '').trim());
const statusHint = (statusEl?.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 80);
return {
    url: location.href,
    ready: document.readyState === 'complete' && !!box && location.hostname === 'gemini.google.com',
    stale_page: !!window.__gbPreReload,
    mode_ready: modeReady,
    ui_settled: modeReady && sidebarReady && !loadingUi,
    loading_ui: loadingUi,
    login: location.hostname === 'accounts.google.com',
    sign_in_prompt: !!signIn,
    rate_limited: /rate_limited|too many requests|rate limit|HTTP\s*(403|429)|请求过于频繁|达到.*上限/i.test(alert),
    nonempty: !!(box?.value ?? box?.innerText ?? '').trim(),
    count: responses.length,
    media: last?.querySelectorAll('generated-image, generated-video, .markdown img[src], video, audio').length || 0,
    downloads: downloads().length,
    generating: !!first('button.stop-button, button[aria-label*="Stop response" i], button[aria-label*="停止回答"]'),
    dom_error_ui: domErrorUi,
    retry_visible: retryVisible,
    last_text_len: lastTextLen,
    status_hint: statusHint,
    visibility: document.visibilityState || '',
    viewport: (window.innerWidth || 0) + 'x' + (window.innerHeight || 0)
};
""")
_DOM_FALLBACK_GRACE_S = 2.5
_DOM_INLINE_ERROR_RE = re.compile(
    r"^(?:something went wrong|an error occurred|you stopped this response|"
    r"出了点问题|发生了错误|你已停止生成此回答|您已停止生成此回答|"
    r"你已让系统停止这条回答|您已让系统停止这条回答)",
    re.IGNORECASE,
)
_TOOL_ACTIVE_HINT_RE = re.compile(
    r"(?:gemini\s*bridge|extension|tool|连接|插件|调用|执行)",
    re.IGNORECASE,
)
_READ_LAST_DOM_TEXT = _js("""
const isThoughtNode = e => !!e.closest('model-thoughts, .thoughts-container, [data-test-id*="thought"]');
const lastBody = last && [...last.querySelectorAll('message-content .markdown, message-content, .model-response-text, .markdown')]
    .find(e => !isThoughtNode(e) && visible(e));
return (lastBody?.innerText || '').trim();
""")
_MENU = r"""
const trigger = first('button[data-test-id="bard-mode-menu-button"], button.input-area-switch');
const items = role => [...document.querySelectorAll('gem-menu-item[role="'+role+'"]')].filter(visible);
const lines = e => (e.innerText || e.getAttribute('aria-label') || '').split(/\n+/)
    .map(s => s.trim()).filter(s => s && !/^(check|lock|arrow_right)$/.test(s));
const thinking = items('menuitem').find(e => /^(思考等级|thinking level)$/i.test(lines(e)[0]));
const radios = items('menuitemradio').map(e => {
    const [title = '', ...rest] = lines(e);
    const subtitle = rest.join(' '), label = [title, subtitle].filter(Boolean).join(' ');
    const testId = e.getAttribute('data-test-id') || e.getAttribute('testId') || '';
    const selected = e.getAttribute('aria-checked') === 'true' || !!e.querySelector('mat-icon[fonticon="check"]');
    const locked = !!e.querySelector('mat-icon[fonticon="lock"]') || testId.includes('upsell_')
        || e.matches('[aria-disabled="true"], [disabled]') || !!e.disabled;
    const level = ({'低':'low','中':'medium','高':'high',low:'low',medium:'medium',high:'high'})[title.toLowerCase()];
    return {e, level, data:{testId, title, subtitle, label, selected, locked, isWebAuto:/^(自动|auto)$/i.test(title)}};
});
"""
_OPEN_MENU = _js(_MENU + """
if (!trigger) return null;
const text = trigger.innerText.trim(), aria = trigger.getAttribute('aria-label') || '';
if (!radios.length) trigger.click();
return {text, aria};
""")
_READ_MODELS = _js(_MENU + """
return {models: radios.filter(r => !r.level).map(r => r.data), hasThinkingSubmenu: !!thinking};
""")
_OPEN_THINKING = _js(_MENU + """
if (!thinking) return false;
if (!radios.some(r => r.level)) thinking.click();
return true;
""")
_READ_LEVELS = _js(_MENU + """
return radios.filter(r => r.level).map(({level, data}) => ({
    level, label:data.title, subtitle:data.subtitle, selected:data.selected, locked:data.locked
}));
""")
_HAS_OPEN_MODELS = _js(_MENU + "return radios.some(r => !r.level);")


def _pick_script(item):
    return _js(_MENU + "const target = " + json.dumps(item) + ";" + """
const row = radios.find(({level, data}) => target.level ? level === target.level :
    !level && (target.testId ? data.testId === target.testId : data.label === target.label));
if (!row || row.data.locked) return false;
if (!row.data.selected) row.e.click();
return true;
""")


_LIMIT = re.compile(r"HTTP\s*(?:403|429)|status[^0-9]{0,8}(?:403|429)|rate[_ -]limited|too many requests", re.I)
_NEW_CHAT_PATH_RE = re.compile(r"(?:/u/\d+)?/app/?$")
_DOWNLOAD_FILE_TIMEOUT_S = 30.0
_CONNECTOR_PREFIX_RE = re.compile(
    r"^\s*@Gemini[ \t]+Bridge(?=$|\s|[:：,-])(?:[ \t]*[:：,-])?[ \t]*(?:\r?\n)*",
    re.I,
)
_CANNED_REFUSAL_RE = re.compile(
    r"^(?:(?:抱歉|对不起|很抱歉)[，,：:\s]*)?(?:"
    r"请恕我爱莫能助|我只?是一个(?:语言模型|文本\s*AI)|我只会生成文本|这超出了我的能力范围|"
    r"由于程序代码的局限[，,]?我没法办到|作为一个语言模型[，,]?我无法"
    r")|^(?:(?:sorry|apologies)[,:\s]+)?(?:"
    r"i(?:'m|\s+am)\s+(?:just\s+)?a\s+(?:language\s+model|text-based\s+ai)|"
    r"i\s+(?:can\s+)?only\s+generate\s+text|"
    r"as\s+a\s+language\s+model,\s*i\s+can'?t|i\s+can'?t\s+help\s+with\s+that"
    r")",
    re.I,
)
_REFUSAL_QUOTE_OR_ANALYSIS_RE = re.compile(r'["“”「」『』`]|日志|复审|模板|建议|引用')
_PASTE_THRESHOLD_CHARS = 500
_PASTE_THRESHOLD_NEWLINES = 10
_CHUNK_MAX_CHARS = 4000
_CHUNK_MAX_LINES = 120
_READY_TIMEOUT_S = 10.0
_RELOAD_READY_TIMEOUT_S = 30.0
_HYDRATION_GRACE_S = 15.0
_STALE_NAV_GRACE_S = 3.0
_POST_LOAD_SETTLE_S = 0.8
_EMPTY_RESPONSE_GRACE_S = 4.0
_EMPTY_SHELL_GRACE_S = 8.0
_PROGRESS_HEARTBEAT_S = 4.0
_GENERIC_STATUS_HINT_RE = re.compile(r"^(?:gemini\s*(?:说|said)|model|assistant)$", re.IGNORECASE)
_MARKDOWN_LIST_PREFIX_RE = re.compile(r"^[ \t]*(?:[-*•]|\d+[.)])[ \t]+(.*)$")


def _is_canned_refusal(text: str) -> bool:
    s = str(text or "").strip()
    if not s or len(s) > 260:
        return False
    if _REFUSAL_QUOTE_OR_ANALYSIS_RE.search(s):
        return False
    return bool(_CANNED_REFUSAL_RE.match(s))


def _split_connector_prefix(prompt: str) -> tuple[str | None, str]:
    m = _CONNECTOR_PREFIX_RE.match(prompt or "")
    if not m:
        return None, prompt
    return "Gemini Bridge", (prompt or "")[m.end():]


def _normalize_editor_text(text: str) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ").replace("\ufeff", "").strip()


def _chunk_text(text: str) -> list[str]:
    if not text:
        return []
    chunks: list[str] = []
    buf: list[str] = []
    buf_chars = 0
    buf_lines = 0
    for piece in text.splitlines(keepends=True):
        while piece:
            if len(piece) > _CHUNK_MAX_CHARS:
                if buf:
                    chunks.append("".join(buf))
                    buf, buf_chars, buf_lines = [], 0, 0
                chunks.append(piece[:_CHUNK_MAX_CHARS])
                piece = piece[_CHUNK_MAX_CHARS:]
                continue
            if buf and (buf_chars + len(piece) > _CHUNK_MAX_CHARS or buf_lines >= _CHUNK_MAX_LINES):
                chunks.append("".join(buf))
                buf, buf_chars, buf_lines = [], 0, 0
            buf.append(piece)
            buf_chars += len(piece)
            buf_lines += 1
            piece = ""
    if buf:
        chunks.append("".join(buf))
    return chunks


def _is_new_chat_url(url: str) -> bool:
    if not url:
        return False
    parsed = urlparse(url)
    return parsed.scheme == "https" and (parsed.hostname or "").lower() == "gemini.google.com" and bool(
        _NEW_CHAT_PATH_RE.fullmatch(parsed.path or "")
    )


class _LoginRequired(Exception):
    pass


def _check(data: dict) -> None:
    if not isinstance(data, dict):
        return
    http_status = data.get("httpStatus")
    if isinstance(http_status, int) and http_status in (403, 429):
        raise RateLimitedError(0, f"HTTP {http_status} {data.get('error') or ''}".strip())
    message = f"{data.get('status', '')} {data.get('error') or ''}"
    if data.get("rate_limited") or _LIMIT.search(message):
        raise RateLimitedError(0, message.strip() or "rate_limited")
    if data.get("login") or data.get("login_required") or data.get("status") == "login_required":
        raise _LoginRequired("Gemini sign-in required")


def _apply_state_to_result(state: Any, result: GeminiWebResult) -> dict[str, Any]:
    if not isinstance(state, dict):
        raise CdpError("Execution context unavailable")
    result.url = state.get("url") or result.url
    if state.get("visibility"):
        result.page_visibility = str(state["visibility"])
    if state.get("viewport"):
        result.viewport = str(state["viewport"])
    _check(state)
    return state


async def _state(cdp, result):
    state = await cdp.eval(_STATE)
    return _apply_state_to_result(state, result)


async def _mark_pre_reload(cdp) -> None:
    try:
        await cdp.eval("window.__gbPreReload = 1")
    except Exception:
        pass


def _is_transient_ready_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    if _LIMIT.search(msg):
        return False
    return "context" in msg or "timed out" in msg or "timeout" in msg


_STOP_BTN_SEL = 'button.stop-button, button[aria-label*="Stop response" i], button[aria-label*="停止回答"]'


async def _try_stop_generation(cdp: CdpSession, *, check_state: bool = False) -> bool:
    try:
        if check_state:
            st0 = await asyncio.wait_for(cdp.eval(_STATE), timeout=1.0)
            if isinstance(st0, dict) and not st0.get("generating"):
                return False
        pt = await asyncio.wait_for(
            cdp.eval(_js(f"return point(first({_STOP_BTN_SEL!r}));")),
            timeout=1.5,
        )
        if not pt:
            return False
        await asyncio.wait_for(_click(cdp, pt, profile="menu"), timeout=4.0)
        deadline = monotonic() + 1.5
        while monotonic() < deadline:
            await asyncio.sleep(0.15)
            try:
                st = await asyncio.wait_for(cdp.eval(_STATE), timeout=1.0)
                if isinstance(st, dict) and not st.get("generating"):
                    return True
            except Exception:
                break
        return True
    except Exception:
        pass
    return False


async def _try_spa_new_chat(cdp: CdpSession, result: GeminiWebResult) -> tuple[bool, dict]:
    """Click Gemini Web's in-page SPA 'New chat' button to start a fresh chat without full page reload."""
    try:
        pt = await asyncio.wait_for(
            cdp.eval(_js(r"""
                const btn = first(
                    '[data-test-id="new-chat-button"] button, [data-test-id="new-chat-button"] a, '
                    + '[data-test-id="new-chat-button"]'
                ) || [...document.querySelectorAll('button, a')].find(
                    e => visible(e) && /^(?:发起新对话|新对话|新建对话|新增對話|新對話|new chat)$/i.test(
                        (e.getAttribute('aria-label') || e.innerText || '').trim()
                    )
                ) || first(
                    'bard-sidenav a[href="/app"], bard-sidenav a[href="/app/"], '
                    + 'side-navigation-content a[href="/app"], side-navigation-content a[href="/app/"], '
                    + 'nav a[href="/app"], nav a[href="/app/"]'
                );
                return point(btn);
            """)),
            timeout=2.0,
        )
        if not pt:
            return False, {}
        await asyncio.wait_for(_click(cdp, pt, profile="menu"), timeout=4.0)
        confirm_deadline = monotonic() + 2.5
        last_state: dict = {}
        while monotonic() < confirm_deadline:
            await asyncio.sleep(0.15)
            try:
                st = await asyncio.wait_for(_state(cdp, result), timeout=1.5)
            except (_LoginRequired, RateLimitedError):
                raise
            except CdpError as exc:
                if not _is_transient_ready_error(exc):
                    raise
                continue
            except TimeoutError:
                continue
            last_state = st
            if (
                bool(st.get("ready"))
                and not st.get("stale_page")
                and not st.get("generating")
                and not st.get("nonempty")
                and int(st.get("count") or 0) == 0
                and _is_new_chat_url(result.url)
            ):
                return True, st
        return False, last_state
    except (_LoginRequired, RateLimitedError):
        raise
    except CdpError as exc:
        if not _is_transient_ready_error(exc):
            raise
        return False, {}
    except Exception:
        return False, {}


async def _ready(lease: TabLease, cfg, result, new_chat, *, force_reload: bool = False):
    cdp = lease.cdp
    try:
        await cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True}, timeout=2.0)
    except Exception:
        pass
    try:
        state = await _state(cdp, result)
    except CdpError as exc:
        if not _is_transient_ready_error(exc):
            raise
        state = {}
    navigated = False
    did_load = not lease.reused
    idle_expired = cfg.idle_reload_s > 0 and lease.idle_seconds > cfg.idle_reload_s
    if new_chat and lease.reused:
        if state.get("generating"):
            await _try_stop_generation(cdp)
            if not force_reload and not idle_expired:
                try:
                    state = await _state(cdp, result)
                except CdpError as exc:
                    if not _is_transient_ready_error(exc):
                        raise
                    state = {}
        need_navigate = force_reload or idle_expired
        if not need_navigate:
            already_clean = (
                bool(state.get("ready"))
                and not state.get("stale_page")
                and not state.get("generating")
                and not state.get("nonempty")
                and int(state.get("count") or 0) == 0
                and _is_new_chat_url(result.url)
            )
            if not already_clean:
                spa_ok, spa_state = await _try_spa_new_chat(cdp, result)
                if spa_ok:
                    state = spa_state
                else:
                    need_navigate = True
        if need_navigate:
            await _mark_pre_reload(cdp)
            nav = await cdp.send("Page.navigate", {"url": APP_URL})
            _check(nav)
            if nav.get("errorText"):
                raise CdpError(nav["errorText"])
            _clear_mouse_pos(cdp)
            navigated = True
            did_load = True
            state = {}
    elif not new_chat and state.get("generating"):
        await _try_stop_generation(cdp)
        try:
            state = await _state(cdp, result)
        except CdpError as exc:
            if not _is_transient_ready_error(exc):
                raise
            state = {}
    for attempt in range(2):
        if attempt or navigated or cfg.idle_reload_s <= 0 or lease.idle_seconds <= cfg.idle_reload_s:
            loop_start = monotonic()
            deadline = loop_start + (_RELOAD_READY_TIMEOUT_S if did_load else _READY_TIMEOUT_S)
            first_ready_at: float | None = None
            while True:
                base_ready = (
                    bool(state.get("ready"))
                    and not state.get("stale_page")
                    and not state.get("generating")
                    and (not new_chat or _is_new_chat_url(result.url))
                )
                if base_ready:
                    ui_ready = state.get("mode_ready") is not False and state.get("ui_settled") is not False
                    if not ui_ready:
                        now_t = monotonic()
                        if first_ready_at is None:
                            first_ready_at = now_t
                        ui_ready = now_t - first_ready_at >= _HYDRATION_GRACE_S
                    if ui_ready:
                        if did_load:
                            await asyncio.sleep(_POST_LOAD_SETTLE_S)
                        installed = await install_net_tap(cdp)
                        _check(installed)
                        if not installed.get("installed"):
                            raise CdpError(installed.get("error") or "Network tap unavailable")
                        return
                elif did_load and state.get("stale_page") and monotonic() - loop_start >= _STALE_NAV_GRACE_S:
                    # Same-URL Page.navigate did not trigger an actual document unload; fall through to Page.reload.
                    break
                if monotonic() >= deadline:
                    break
                await asyncio.sleep(0.2)
                try:
                    state = await _state(cdp, result)
                except CdpError as exc:
                    if not _is_transient_ready_error(exc):
                        raise
        if not attempt:
            if state.get("sign_in_prompt"):
                raise _LoginRequired("Gemini sign-in required")
            if state.get("generating"):
                await _try_stop_generation(cdp)
            await _mark_pre_reload(cdp)
            _check(await cdp.send("Page.reload", {"ignoreCache": False}))
            _clear_mouse_pos(cdp)
            did_load = True
            state = {}
    if state.get("sign_in_prompt"):
        raise _LoginRequired("Gemini sign-in required")
    raise TimeoutError("Gemini editor did not become ready")


class _ModeMenu:
    def __init__(self, cdp: CdpSession):
        self.cdp = cdp
        self.depth = 0
        self.current = ""

    async def models(self):
        trigger = await self.cdp.eval(_OPEN_MENU)
        if not trigger:
            raise CdpError("找不到 Gemini 模式选择器")
        self.depth = max(self.depth, 1)
        self.current = trigger["text"] or trigger["aria"]
        await _human_sleep(0.28, 0.45)
        menu = await self.cdp.eval(_READ_MODELS)
        if not menu["models"]:
            raise CdpError("未读取到 Gemini 模型选项")
        return menu

    async def levels(self):
        if not await self.cdp.eval(_OPEN_THINKING):
            return []
        self.depth = 2
        await _human_sleep(0.28, 0.45)
        return await self.cdp.eval(_READ_LEVELS)

    async def pick(self, item):
        if not await self.cdp.eval(_pick_script(item)):
            raise CdpError("选项已失效或上锁")
        await _human_sleep(0.28, 0.45)

    async def close(self):
        try:
            for _ in range(self.depth):
                await _press_key(self.cdp, "Escape", 27, timeout=1.0)
        except Exception:
            pass


async def probe_mode_menu(cdp: CdpSession) -> dict[str, Any]:
    menu = _ModeMenu(cdp)
    try:
        info = await menu.models()
        levels = await menu.levels() if info["hasThinkingSubmenu"] else []
        return {
            "ok": True, "currentMode": menu.current, **info, "thinkingLevels": levels,
            "currentThinkingLevel": next((x["level"] for x in levels if x["selected"]), ""),
        }
    finally:
        await menu.close()


_TIER_FAST = frozenset({"fast", "light", "tier:fast", "tier:light"})
_TIER_DEEP = frozenset({"deep", "heavy", "strong", "tier:deep", "tier:heavy", "tier:strong"})
_VER_PREFIX_RE = re.compile(r"^(?:gemini\s+)?\d+(?:\.\d+)?\s+", re.I)


def _norm_model_name(text: str) -> str:
    return _VER_PREFIX_RE.sub("", str(text or "").strip().casefold())


def _model_label(item):
    return item["title"] if item["isWebAuto"] else item["subtitle"] or item["label"]


def _choose_model(models, target, result, *, strict: bool = False):
    key = target.casefold().strip()
    if key in _TIER_FAST or key in _TIER_DEEP:
        unlocked = [m for m in models if not m["locked"] and not m["isWebAuto"]]
        if not unlocked:
            unlocked = [m for m in models if not m["locked"]]
        if unlocked:
            return unlocked[0] if key in _TIER_FAST else unlocked[-1]
        result.model_warning = f"未找到可用模型（目标档位 {target}）"
        return None
    if key == "web_auto":
        match = next((m for m in models if m["isWebAuto"]), None)
    else:
        match = next((m for m in models if m["testId"] == target), None)
        if not match:
            if strict:
                exact = [
                    m for m in models
                    if any(m[field].strip().casefold() == key for field in ("subtitle", "title", "label"))
                ]
                if len(exact) == 1:
                    match = exact[0]
                elif not exact:
                    norm_key = _norm_model_name(key)
                    norm_exact = [
                        m for m in models
                        if norm_key and any(
                            _norm_model_name(m[field]) == norm_key
                            for field in ("subtitle", "title", "label")
                        )
                    ]
                    match = norm_exact[0] if len(norm_exact) == 1 else None
            else:
                match = next((m for m in models if any(
                    key in m[field].casefold() for field in ("subtitle", "title", "label")
                )), None)
    if match and not match["locked"]:
        return match
    reason = f"{_model_label(match)} 已上锁" if match else f"未找到模型 {target}"
    if strict:
        result.model_warning = reason
        return None
    prefer_fast = _norm_model_name(key) in ("hydrogen", "flash")
    available = [m for m in (models if prefer_fast else reversed(models)) if not m["locked"]]
    fallback = next((m for m in available if not m["isWebAuto"]), available[0] if available else None)
    result.model_warning = reason + (f"，已自动降级为 {_model_label(fallback)}" if fallback else "，无可用模型")
    return fallback


async def _select_mode_and_level(cdp, *, target_model: str, target_effort: str,
                                 result: GeminiWebResult, skip_if_followup: bool = False,
                                 strict_model: bool = False):
    if skip_if_followup and not strict_model:
        return
    menu = _ModeMenu(cdp)
    model_confirmed = False
    try:
        info = await menu.models()
        model = _choose_model(info["models"], target_model, result, strict=strict_model)
        if not model:
            if strict_model:
                raise CdpError(result.model_warning or f"指定模型 {target_model} 不可用")
            result.thinking_level_warning = "未选择可用模型，跳过思考等级"
            return
        if not model["selected"]:
            await menu.pick(model)
            # Picking a model closes the dropdown in Gemini Web.
            menu.depth = 0
            info = await menu.models()
        selected = next((m for m in info["models"] if m["selected"]), None)
        if selected:
            result.model_applied = _model_label(selected)
        expected_id = model.get("testId") or ""
        if strict_model:
            confirmed = bool(
                selected and (
                    selected.get("testId") == expected_id
                    if expected_id
                    else _model_label(selected) == _model_label(model)
                )
            )
        else:
            confirmed = bool(selected and _model_label(selected) == _model_label(model))
        if not confirmed:
            warning = f"无法确认已切换为 {_model_label(model)}，当前模式为 {menu.current}"
            result.model_warning = "，".join(filter(None, (result.model_warning, warning)))
            if strict_model:
                raise CdpError(warning)
        else:
            model_confirmed = True
        if not info["hasThinkingSubmenu"]:
            result.thinking_level_warning = "当前模式没有思考等级子菜单"
            return
        levels = await menu.levels()
        choice = next((x for x in levels if x["level"] == target_effort and not x["locked"]), None)
        if not choice:
            result.thinking_level_warning = f"无法确认思考等级 {target_effort}"
            return
        if choice["selected"]:
            result.thinking_level_applied = target_effort
            return
        await menu.pick(choice)
        # Picking a thinking level normally closes the menus; only verify in-place if still open,
        # without reopening the mode menu and thinking submenu a second time.
        remaining = await cdp.eval(_READ_LEVELS)
        if remaining:
            if any(x["selected"] and x["level"] == target_effort for x in remaining):
                result.thinking_level_applied = target_effort
            else:
                result.thinking_level_warning = f"无法确认思考等级 {target_effort}"
        else:
            models_still_open = bool(await cdp.eval(_HAS_OPEN_MODELS))
            menu.depth = 1 if models_still_open else 0
            result.thinking_level_applied = target_effort
    except CdpError as exc:
        if _LIMIT.search(str(exc)) or (strict_model and not model_confirmed):
            raise
        if not result.model_applied:
            result.model_warning = "，".join(filter(None, (result.model_warning, str(exc))))
        result.thinking_level_warning = f"无法确认思考等级 {target_effort}（{exc}）"
    finally:
        await menu.close()


async def _press_key(
    cdp, key: str, vk: int, *, timeout: float | None = None, jitter: bool = False,
) -> None:
    kwargs = {"timeout": timeout} if timeout is not None else {}
    await cdp.send("Input.dispatchKeyEvent", {
        "type": "keyDown", "key": key, "code": key, "windowsVirtualKeyCode": vk,
    }, **kwargs)
    if jitter:
        await _human_sleep(0.035, 0.115)
    await cdp.send("Input.dispatchKeyEvent", {
        "type": "keyUp", "key": key, "code": key, "windowsVirtualKeyCode": vk,
    }, **kwargs)


_LAST_MOUSE_POS: weakref.WeakKeyDictionary[Any, tuple[float, float]] = weakref.WeakKeyDictionary()
_MOUSE_THROTTLED_UNTIL: weakref.WeakKeyDictionary[Any, float] = weakref.WeakKeyDictionary()
_MOUSE_STEP_SLOW_S = 0.12
_MOUSE_THROTTLE_TTL_S = 15.0


def _clear_mouse_pos(cdp: Any) -> None:
    try:
        _LAST_MOUSE_POS.pop(cdp, None)
        _MOUSE_THROTTLED_UNTIL.pop(cdp, None)
    except TypeError:
        pass


async def _human_sleep(lo: float, hi: float) -> None:
    await asyncio.sleep(random.uniform(lo, hi))


async def _move_mouse_smooth(
    cdp: Any,
    sx: float,
    sy: float,
    tx: float,
    ty: float,
    *,
    steps: int,
    step_delay: tuple[float, float],
) -> tuple[float, float]:
    throttled = False
    try:
        throttled = _MOUSE_THROTTLED_UNTIL.get(cdp, 0.0) > monotonic()
    except TypeError:
        pass
    if throttled:
        steps = 1
    arc = random.uniform(-0.18, 0.18)
    cx = (sx + tx) / 2.0 - (ty - sy) * arc
    cy = (sy + ty) / 2.0 + (tx - sx) * arc
    cdp_elapsed = 0.0
    step_dt = 0.0
    for i in range(1, steps + 1):
        if i == steps:
            px, py = tx, ty
        else:
            u = i / steps
            t = u * u * (3.0 - 2.0 * u)
            omt = 1.0 - t
            px = max(0.0, omt * omt * sx + 2.0 * omt * t * cx + t * t * tx + random.uniform(-0.8, 0.8))
            py = max(0.0, omt * omt * sy + 2.0 * omt * t * cy + t * t * ty + random.uniform(-0.8, 0.8))
        step_t0 = monotonic()
        await cdp.send("Input.dispatchMouseEvent", {
            "type": "mouseMoved", "x": round(px, 2), "y": round(py, 2), "pointerType": "mouse",
        })
        step_dt = monotonic() - step_t0
        cdp_elapsed += step_dt
        if step_dt >= _MOUSE_STEP_SLOW_S or (i < steps and cdp_elapsed >= 0.6):
            try:
                _MOUSE_THROTTLED_UNTIL[cdp] = monotonic() + _MOUSE_THROTTLE_TTL_S
            except TypeError:
                pass
            if i < steps:
                # Compositor is throttled (e.g. minimized Windows Chrome at 1Hz); jump directly to target.
                await cdp.send("Input.dispatchMouseEvent", {
                    "type": "mouseMoved", "x": round(tx, 2), "y": round(ty, 2), "pointerType": "mouse",
                })
            break
        if i < steps:
            await _human_sleep(*step_delay)
    else:
        if throttled and step_dt < 0.05:
            try:
                _MOUSE_THROTTLED_UNTIL.pop(cdp, None)
            except TypeError:
                pass
    final_x, final_y = round(tx, 2), round(ty, 2)
    try:
        _LAST_MOUSE_POS[cdp] = (final_x, final_y)
    except TypeError:
        pass
    return final_x, final_y


async def _warmup_mouse_if_fresh(cdp: Any) -> None:
    try:
        if cdp in _LAST_MOUSE_POS:
            return
    except TypeError:
        return
    try:
        box_pt = await cdp.eval(_js("return box ? point(box) : null;"))
    except Exception:
        return
    if not isinstance(box_pt, dict) or not isinstance(box_pt.get("width"), (int, float)):
        return
    tx = float(box_pt["x"]) + random.uniform(-25.0, 25.0)
    ty = float(box_pt["y"]) + random.uniform(-10.0, 10.0)
    theta = random.uniform(0.0, 2.0 * math.pi)
    dist = random.uniform(160.0, 280.0)
    sx = max(5.0, tx + math.cos(theta) * dist)
    sy = max(5.0, ty + math.sin(theta) * dist)
    try:
        await _move_mouse_smooth(
            cdp, sx, sy, max(5.0, tx), max(5.0, ty),
            steps=random.randint(18, 26), step_delay=(0.010, 0.015),
        )
    except Exception:
        pass


async def _click(cdp, point, *, profile: Literal["button", "menu"] = "button"):
    if not point:
        raise CdpError("Button unavailable or obscured")
    tx = float(point["x"])
    ty = float(point["y"])
    w = point.get("width")
    h = point.get("height")
    if isinstance(w, (int, float)) and isinstance(h, (int, float)) and w > 0 and h > 0:
        jx = min(float(w) * 0.12, 5.0)
        jy = min(float(h) * 0.12, 5.0)
        tx += random.uniform(-jx, jx)
        ty += random.uniform(-jy, jy)

    try:
        prev = _LAST_MOUSE_POS.get(cdp)
    except TypeError:
        prev = None

    if profile == "menu":
        if prev is not None and 20.0 <= math.hypot(prev[0] - tx, prev[1] - ty) <= 220.0:
            sx, sy = prev
        else:
            theta = random.uniform(0.0, 2.0 * math.pi)
            dist = random.uniform(40.0, 100.0)
            sx = max(0.0, tx + math.cos(theta) * dist)
            sy = max(0.0, ty + math.sin(theta) * dist)
        steps = random.randint(14, 22)
        step_delay = (0.010, 0.015)
        hover_delay = (0.045, 0.085)
        press_delay = (0.050, 0.090)
    else:
        if prev is not None:
            dx = prev[0] - tx
            dy = prev[1] - ty
            d = math.hypot(dx, dy)
            if d < 1.0:
                theta = random.uniform(0.0, 2.0 * math.pi)
                dist = random.uniform(120.0, 240.0)
                sx = max(0.0, tx + math.cos(theta) * dist)
                sy = max(0.0, ty + math.sin(theta) * dist)
            else:
                clamped = min(max(d, 100.0), 260.0)
                scale = clamped / d
                sx = max(0.0, tx + dx * scale)
                sy = max(0.0, ty + dy * scale)
        else:
            theta = random.uniform(0.0, 2.0 * math.pi)
            dist = random.uniform(120.0, 240.0)
            sx = max(0.0, tx + math.cos(theta) * dist)
            sy = max(0.0, ty + math.sin(theta) * dist)
        steps = random.randint(24, 38)
        step_delay = (0.010, 0.016)
        hover_delay = (0.060, 0.120)
        press_delay = (0.055, 0.100)

    final_x, final_y = await _move_mouse_smooth(
        cdp, sx, sy, tx, ty, steps=steps, step_delay=step_delay,
    )
    await _human_sleep(*hover_delay)
    await cdp.send("Input.dispatchMouseEvent", {
        "type": "mousePressed", "x": final_x, "y": final_y,
        "button": "left", "buttons": 1, "clickCount": 1, "pointerType": "mouse",
    })
    released = False
    try:
        await _human_sleep(*press_delay)
        await cdp.send("Input.dispatchMouseEvent", {
            "type": "mouseReleased", "x": final_x, "y": final_y,
            "button": "left", "buttons": 0, "clickCount": 1, "pointerType": "mouse",
        })
        released = True
    finally:
        if not released:
            try:
                await cdp.send("Input.dispatchMouseEvent", {
                    "type": "mouseReleased", "x": final_x, "y": final_y,
                    "button": "left", "buttons": 0, "clickCount": 1, "pointerType": "mouse",
                })
            except BaseException:
                pass


def _inspect_connector_pill_js(name: str) -> str:
    return _js(
        "const target = " + json.dumps(name.strip().lower()) + ";"
        """
        if (!box) return {hasPill: false, bodyText: ''};
        if ('value' in box && box.tagName === 'TEXTAREA') {
            const v = String(box.value || '');
            const hasPill = v.toLowerCase().includes('\\ufeff' + target + '\\ufeff');
            const body = hasPill ? v.replace(new RegExp('\\ufeff' + target.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&') + '\\ufeff', 'ig'), '') : v;
            return {hasPill, bodyText: body.replace(/[\\ufeff\\u00a0]/g, ' ').trim()};
        }
        const norm = s => (s || '').replace(/[\\ufeff@]/g, '').replace(/\\s+/g, ' ').trim().toLowerCase();
        const raw = (box.textContent || '');
        const rawLower = raw.toLowerCase();
        const chips = [...box.querySelectorAll('[contenteditable="false"], .ql-mention, [data-mention], span.mention')];
        const matchedChips = new Set(chips.filter(el => norm(el.textContent) === target));
        const hasPill = rawLower.includes('\\ufeff' + target + '\\ufeff') || matchedChips.size > 0;
        const blocks = new Set(['P', 'DIV', 'LI', 'PRE', 'BLOCKQUOTE']);
        const pillRe = new RegExp('\\ufeff' + target.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&') + '\\ufeff', 'ig');
        const walk = node => {
            if (!node) return '';
            if (node.nodeType === 3) return (node.nodeValue || '').replace(pillRe, '').replace(/\\ufeff/g, '');
            if (node.nodeType !== 1) return '';
            if (matchedChips.has(node)) return '';
            if (node.tagName === 'BR') return '\\n';
            const parts = [];
            for (const ch of node.childNodes) {
                if (ch.nodeType === 1 && blocks.has(ch.tagName)) {
                    const sub = walk(ch).replace(/\\n$/, '');
                    parts.push({block: true, text: sub});
                } else {
                    parts.push({block: false, text: walk(ch)});
                }
            }
            let out = '';
            for (let i = 0; i < parts.length; i++) {
                if (i > 0 && (parts[i].block || parts[i - 1].block)) out += '\\n';
                out += parts[i].text;
            }
            return out;
        };
        const body = walk(box).replace(/\\u00a0/g, ' ').trim();
        return {hasPill, bodyText: body};
        """
    )


def _find_connector_option_js(name: str, skip_keys: list[str]) -> str:
    return _js(
        "const target = " + json.dumps(name.strip().lower()) + ";"
        "const skip = new Set(" + json.dumps(skip_keys) + ");"
        """
        const nonConnectorRe = /^(upload|google drive|photos|image|file|上传|图片|文件|云端硬盘|相册)/i;
        const norm = s => (s || '').replace(/^@+/, '').replace(/\\s+/g, ' ').trim().toLowerCase();
        const els = [...document.querySelectorAll('[role="menuitem"], [role="option"]')].filter(e => {
            if (!visible(e)) return false;
            if (e.closest('footer, nav, [role="navigation"]')) return false;
            return true;
        });
        for (const e of els) {
            const txt = (e.innerText || e.getAttribute('aria-label') || '').trim();
            if (!txt) continue;
            const firstLine = txt.split(/\\n+/)[0].trim();
            const key = norm(firstLine);
            if (!key || skip.has(key) || nonConnectorRe.test(firstLine)) continue;
            if (key === target) {
                const pt = point(e);
                if (pt) return pt;
            }
        }
        return null;
        """
    )


def _pill_state(raw: object) -> tuple[bool, str]:
    if isinstance(raw, dict):
        return bool(raw.get("hasPill")), str(raw.get("bodyText") or "")
    return bool(raw), ""


async def _clear_editor(cdp) -> bool:
    return bool(await cdp.eval(_js("""
        if (!box || location.hostname !== 'gemini.google.com') return false;
        box.focus();
        if (box.select) {
            box.value = '';
        } else {
            const range = document.createRange();
            range.selectNodeContents(box);
            const sel = getSelection();
            sel.removeAllRanges();
            sel.addRange(range);
            try { document.execCommand('delete', false); } catch {}
            const caret = document.createRange();
            caret.setStart(box, 0);
            caret.collapse(true);
            sel.removeAllRanges();
            sel.addRange(caret);
        }
        return document.activeElement === box;
    """)))


async def _focus_after_pill(cdp) -> bool:
    return bool(await cdp.eval(_js("""
        if (!box || location.hostname !== 'gemini.google.com') return false;
        box.focus();
        if (!box.select) {
            const range = document.createRange();
            const lastNode = box.lastElementChild || box;
            range.selectNodeContents(lastNode);
            range.collapse(false);
            const sel = getSelection();
            sel.removeAllRanges();
            sel.addRange(range);
        }
        return document.activeElement === box;
    """)))


async def _activate_connector(cdp, connector_name: str, result: GeminiWebResult) -> None:
    has_pill, body_text = _pill_state(await cdp.eval(_inspect_connector_pill_js(connector_name)))
    if has_pill and not body_text:
        result.connector_activated = True
        return
    # Dismiss any open menu and clear editor so '@' is typed at offset 0 (also clears stale draft body).
    has_menu = await cdp.eval(_js("return !!first('[role=\"menu\"]');"))
    if has_menu:
        await _press_key(cdp, "Escape", 27, timeout=1.5)
        await asyncio.sleep(0.08)
    for attempt in range(2):
        pre_keys = await cdp.eval(_js("""
            const norm = s => (s || '').replace(/^@+/, '').replace(/\\s+/g, ' ').trim().toLowerCase();
            return [...document.querySelectorAll('[role="menuitem"], [role="option"]')]
                .filter(e => visible(e) && !e.closest('footer, nav, [role="navigation"]'))
                .map(e => norm((e.innerText || e.getAttribute('aria-label') || '').split(/\\n+/)[0]))
                .filter(Boolean);
        """)) or []
        if not await _clear_editor(cdp):
            raise CdpError("Cannot focus Gemini editor for connector activation")
        await cdp.send("Input.insertText", {"text": "@"})
        deadline = monotonic() + (1.8 if attempt == 0 else 2.2)
        poked = False
        matched_pt = None
        start_t = monotonic()
        while monotonic() < deadline:
            matched_pt = await cdp.eval(_find_connector_option_js(connector_name, pre_keys))
            if matched_pt:
                break
            if not poked and monotonic() - start_t >= 0.25:
                poked = True
                await cdp.eval(_js("""
                    if (!box) return;
                    box.focus();
                    try { box.dispatchEvent(new InputEvent('input', {inputType: 'insertText', data: '@', bubbles: true})); } catch {}
                    try { document.dispatchEvent(new Event('selectionchange')); } catch {}
                    try { box.dispatchEvent(new KeyboardEvent('keyup', {key: '@', bubbles: true})); } catch {}
                """))
            await asyncio.sleep(0.12)
        if matched_pt:
            await _click(cdp, matched_pt, profile="menu")
            mount_deadline = monotonic() + 0.45
            while monotonic() < mount_deadline:
                mounted, _ = _pill_state(await cdp.eval(_inspect_connector_pill_js(connector_name)))
                if mounted:
                    result.connector_activated = True
                    return
                await asyncio.sleep(0.08)
        if attempt == 0:
            try:
                await _press_key(cdp, "Escape", 27, timeout=1.0)
                await _clear_editor(cdp)
            except Exception:
                pass
            await asyncio.sleep(1.2)
    # Fail-fast: clean up stray '@' and dismiss menu so we don't send plain text.
    try:
        await _press_key(cdp, "Escape", 27, timeout=1.0)
        await _clear_editor(cdp)
    except Exception:
        pass
    result.connector_activated = False
    result.connector_warning = (
        f"未检测到 {connector_name} 扩展菜单/胶囊（请确认该 Chrome Profile 已登录并启用 {connector_name} 关联应用）"
    )
    raise CdpError(result.connector_warning)


def _body_matches_expected(actual_body: str, expected: str) -> bool:
    norm_actual = _normalize_editor_text(actual_body)
    norm_expected = _normalize_editor_text(expected)
    if norm_actual == norm_expected:
        return True
    # Rich-editor tolerance: Quill/ProseMirror auto-converts Markdown list prefixes
    # ("- item", "  1. item") into <ul><li>/<ol><li> and may collapse blank lines between blocks,
    # while still preserving every line's content and non-list indentation.
    actual_lines = [ln for ln in norm_actual.split("\n") if ln.strip()]
    expected_lines = [ln for ln in norm_expected.split("\n") if ln.strip()]
    if len(actual_lines) != len(expected_lines):
        return False
    for a_line, e_line in zip(actual_lines, expected_lines):
        if a_line.rstrip() == e_line.rstrip():
            continue
        m_exp = _MARKDOWN_LIST_PREFIX_RE.match(e_line)
        if m_exp and a_line.strip() == m_exp.group(1).strip():
            continue
        return False
    return True


async def _read_editor_body(cdp, connector_name: str | None) -> str | None:
    if connector_name:
        raw = await cdp.eval(_inspect_connector_pill_js(connector_name))
        if not isinstance(raw, dict) or not raw.get("hasPill"):
            return None
        return str(raw.get("bodyText") or "")
    raw = await cdp.eval(_js("if (!box) return null; return String(box.value ?? box.innerText ?? box.textContent ?? '');"))
    return raw if isinstance(raw, str) else None


async def _insert_prompt_text(
    cdp, text: str, result: GeminiWebResult, *, connector_name: str | None = None
) -> None:
    norm = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not norm:
        result.input_method = "empty"
        return
    if len(norm) < _PASTE_THRESHOLD_CHARS and norm.count("\n") < _PASTE_THRESHOLD_NEWLINES:
        await cdp.send("Input.insertText", {"text": norm})
        result.input_method = "insert_text"
        return
    # Skip synthetic ClipboardEvent('paste') when a @connector pill is mounted:
    # untrusted paste events can corrupt Quill/Angular mention-blot metadata and stall submission.
    paste_res = None
    if not connector_name:
        paste_res = await cdp.eval(_js(
            "const payload = " + json.dumps(norm) + ";"
            """
            if (!box) return {dispatched: false};
            box.focus();
            try {
                const dt = new DataTransfer();
                dt.setData('text/plain', payload);
                const ev = new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true});
                box.dispatchEvent(ev);
            } catch (e) {
                return {dispatched: false};
            }
            return {dispatched: true};
            """
        ))
    if isinstance(paste_res, dict) and paste_res.get("dispatched"):
        # Poll briefly for Quill async paste handling and verify full text integrity (and pill presence).
        for _ in range(5):
            body_now = await _read_editor_body(cdp, connector_name)
            if body_now is not None and _body_matches_expected(body_now, norm):
                result.input_method = "paste_event"
                return
            await asyncio.sleep(0.05)
        # Paste failed or only partially wrote -> clean editor before chunked fallback to avoid duplication.
        if not await _clear_editor(cdp):
            raise CdpError("Cannot reset editor after incomplete paste")
    chunks = _chunk_text(norm)
    for idx, chunk in enumerate(chunks):
        if idx > 0:
            await _focus_after_pill(cdp)
        await cdp.send("Input.insertText", {"text": chunk})
        if idx + 1 < len(chunks):
            await _human_sleep(0.20, 0.45)
    for _ in range(4):
        body_after = await _read_editor_body(cdp, connector_name)
        if body_after is not None and _body_matches_expected(body_after, norm):
            result.input_method = "chunked_insert_text"
            return
        await asyncio.sleep(0.05)
    raise CdpError("Chunked prompt insertion verification failed (incomplete editor text or missing connector pill)")


async def _prepare_submission(
    cdp,
    prompt,
    result,
    *,
    submit_state: dict[str, bool] | None = None,
    bring_to_front: bool = False,
) -> str | None:
    cdp_cmds: list[tuple[str, dict[str, Any]]] = []
    if bring_to_front:
        cdp_cmds.append(("Page.bringToFront", {}))
    cdp_cmds.append(("Emulation.setFocusEmulationEnabled", {"enabled": True}))
    for method, params in cdp_cmds:
        try:
            await cdp.send(method, params, timeout=1.5)
        except Exception:
            pass
    await _warmup_mouse_if_fresh(cdp)
    connector_name, body = _split_connector_prefix(prompt)
    if connector_name:
        await _activate_connector(cdp, connector_name, result)
        if submit_state is not None:
            submit_state["in_progress"] = True
        # Wait for Angular/Quill pill reflow to settle before placing caret after the pill.
        await _human_sleep(0.50, 0.90)
        # Collapse caret to the end after the mention pill; NEVER selectAll over the pill.
        if not await _focus_after_pill(cdp):
            raise CdpError("Cannot focus Gemini editor after connector activation")
        # Keep the @mention pill on its own plain paragraph when body starts with a Markdown list
        # marker ("- ", "1. "), otherwise Quill converts the pill's <p> into a <li> ("- @Gemini Bridge ...").
        if body and _MARKDOWN_LIST_PREFIX_RE.match(body.split("\n", 1)[0]):
            text_to_write = "\n" + body
        else:
            text_to_write = (" " + body) if body and not body[0].isspace() else body
        await _insert_prompt_text(cdp, text_to_write, result, connector_name=connector_name)
    else:
        if submit_state is not None:
            submit_state["in_progress"] = True
        focused = await cdp.eval(_js("""
            if (!box || location.hostname !== 'gemini.google.com') return false;
            box.focus();
            if (box.select) box.select();
            else {
                const range = document.createRange();
                range.selectNodeContents(box);
                getSelection().removeAllRanges();
                getSelection().addRange(range);
            }
            return document.activeElement === box;
        """))
        if not focused:
            raise CdpError("Cannot focus Gemini editor")
        await _insert_prompt_text(cdp, prompt, result)
    await _human_sleep(0.50, 1.00)
    return connector_name


async def _dispatch_submission(cdp, task_id, connector_name, pool, result) -> None:
    turn = await begin_net_tap_turn(cdp, task_id)
    _check(turn)
    if not turn.get("ok"):
        raise CdpError("Cannot start network tap turn")
    for _ in range(40):
        point = await cdp.eval(_js("""
            return point(first('button.send-button, button[data-test-id="send-button"], button[aria-label="Send message"], button[aria-label="Send"], button[aria-label="发送消息"], button[aria-label="发送"], button[aria-label="傳送"], button[aria-label="送信"]'));
        """))
        if point:
            if connector_name:
                has_pill, _ = _pill_state(await cdp.eval(_inspect_connector_pill_js(connector_name)))
                if not has_pill:
                    result.connector_activated = False
                    result.connector_warning = f"提交前检测到 {connector_name} 扩展胶囊丢失，已中止发送"
                    raise CdpError(result.connector_warning)
            pool.check_cooldown()
            await _click(cdp, point, profile="button")
            return
        await _state(cdp, result)
        await asyncio.sleep(0.25)
    raise CdpError("Send button unavailable")


async def _submit(
    cdp,
    task_id,
    prompt,
    pool,
    result,
    *,
    submit_state: dict[str, bool] | None = None,
    bring_to_front: bool = False,
):
    connector_name = await _prepare_submission(
        cdp, prompt, result, submit_state=submit_state, bring_to_front=bring_to_front
    )
    await _dispatch_submission(cdp, task_id, connector_name, pool, result)


async def _enter(cdp, *, jitter: bool = False) -> bool:
    if await cdp.eval(_js("if (!box) return false; box.focus(); return document.activeElement === box;")):
        if jitter:
            await _human_sleep(0.06, 0.16)
        await _press_key(cdp, "Enter", 13, jitter=jitter)
        return True
    return False


def _supports_summary_only(fn: Any) -> bool:
    target = getattr(fn, "side_effect", None)
    if callable(target):
        fn = target
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return "summary_only" in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


async def _read_turn(cdp: CdpSession, task_id: str, *, summary_only: bool) -> dict[str, Any]:
    if _supports_summary_only(read_net_tap_turn):
        return await read_net_tap_turn(cdp, task_id, summary_only=summary_only)
    return await read_net_tap_turn(cdp, task_id)


async def _download(cdp, result, count):
    root = Path(tempfile.mkdtemp(prefix="gemini-web-"))
    try:
        for index in range(count):
            sub = root / f"item_{index}"
            sub.mkdir(parents=True, exist_ok=True)
            await cdp.send("Browser.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(sub)})
            point = await cdp.eval(_js(f"return point(downloads()[{index}]);"))
            if not point:
                continue
            await _click(cdp, point, profile="button")
            dl_deadline = monotonic() + _DOWNLOAD_FILE_TIMEOUT_S
            while monotonic() < dl_deadline:
                await asyncio.sleep(0.25)
                fresh = [p for p in sub.iterdir()
                         if p.is_file() and p.suffix not in (".crdownload", ".tmp")]
                if fresh:
                    result.media_paths.extend(map(str, fresh))
                    break
                await _state(cdp, result)
    finally:
        try:
            await cdp.send("Browser.setDownloadBehavior", {"behavior": "default"}, timeout=3.0)
        except Exception:
            pass


_MCP_APPROVAL_DELAY_MIN_S = 1.0
_MCP_APPROVAL_DELAY_MAX_S = 2.0
_MCP_APPROVAL_COOLDOWN_S = 2.0
_MCP_APPROVAL_MAX_ATTEMPTS = 3


def _mcp_approval_card_js(
    *,
    include_last: bool,
    action: Literal["detect", "prepare", "dom_click"] = "detect",
    expected_fingerprint: str = "",
) -> str:
    return _js(
        f"""
const includeLast = {json.dumps(bool(include_last))};
const action = {json.dumps(action)};
const expectedFp = {json.dumps(str(expected_fingerprint or ""))};
const PROVIDER_RE = /\\b(Gemini\\s*Bridge|ArcPilot)\\b/i;
const DENY_RE = /^(?:拒绝|不允许|deny|decline|reject)$/i;
const ALWAYS_ALLOW_RE = /^(?:(?:在此对话中)?始终允许|总是允许|一律允许|always\\s*allow(?:\\s*(?:in|for)\\s+this\\s+chat)?)$/i;
const ALLOW_ONCE_RE = /^(?:允许|仅允许一次|允许一次|allow(?:\\s*once)?)$/i;

const isBtnUsable = b => {{
    if (!b || b.disabled || b.getAttribute('aria-disabled') === 'true') return false;
    const cs = getComputedStyle(b);
    if (cs.visibility === 'hidden' || cs.display === 'none' || cs.pointerEvents === 'none') return false;
    const r = b.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
}};
const btnText = b => {{
    if (!b) return '';
    const parts = [];
    const walk = node => {{
        if (!node) return;
        if (node.nodeType === 3) {{
            const t = (node.nodeValue || '').trim();
            if (t) parts.push(t);
            return;
        }}
        if (node.nodeType !== 1 && node.nodeType !== 11) return;
        if (node.nodeType === 1) {{
            if (node.matches && node.matches('mat-icon, svg, [aria-hidden="true"]')) return;
            const cs = getComputedStyle(node);
            if (cs.display === 'none' || cs.visibility === 'hidden') return;
            if (node.shadowRoot) walk(node.shadowRoot);
        }}
        const kids = node.childNodes || [];
        for (let i = 0; i < kids.length; i++) walk(kids[i]);
    }};
    walk(b);
    const cleaned = parts.join(' ').replace(/\\s+/g, ' ').trim();
    return cleaned || String(b.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim();
}};
const isMarkdown = el => !!(el && el.nodeType === 1 && el.matches && el.matches('.markdown, message-content'));

const collectButtons = (root, skipMd) => {{
    const out = [];
    const seen = new Set();
    const walk = node => {{
        if (!node || seen.has(node)) return;
        seen.add(node);
        if (node.nodeType === 1) {{
            if (skipMd && isMarkdown(node)) return;
            if (node.matches && node.matches('button, [role="button"]') && isBtnUsable(node)) {{
                out.push(node);
            }}
            if (node.shadowRoot) walk(node.shadowRoot);
        }}
        const kids = node.children || [];
        for (let i = 0; i < kids.length; i++) walk(kids[i]);
    }};
    walk(root);
    return out;
}};

const deepText = (root, skipMd) => {{
    const parts = [];
    const walk = node => {{
        if (!node) return;
        if (node.nodeType === 3) {{
            const t = (node.nodeValue || '').trim();
            if (t) parts.push(t);
            return;
        }}
        if (node.nodeType !== 1 && node.nodeType !== 11) return;
        if (node.nodeType === 1) {{
            if (skipMd && isMarkdown(node)) return;
            const tag = node.tagName;
            if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'NOSCRIPT') return;
            const cs = getComputedStyle(node);
            if (cs.display === 'none' || cs.visibility === 'hidden') return;
            if (node.shadowRoot) walk(node.shadowRoot);
        }}
        const kids = node.childNodes || [];
        for (let i = 0; i < kids.length; i++) walk(kids[i]);
    }};
    walk(root);
    return parts.join(' ').replace(/\\s+/g, ' ').trim();
}};

const parentAcrossShadow = node => {{
    if (!node) return null;
    if (node.parentElement) return node.parentElement;
    const rn = node.getRootNode && node.getRootNode();
    return rn && rn.host ? rn.host : null;
}};

const deepElementFromPoint = (x, y) => {{
    let el = document.elementFromPoint(x, y);
    while (el && el.shadowRoot) {{
        const inner = el.shadowRoot.elementFromPoint(x, y);
        if (!inner || inner === el) break;
        el = inner;
    }}
    return el;
}};

const roots = [];
if (includeLast && last) roots.push({{el: last, skipMd: true}});
for (const ov of document.querySelectorAll('[role="dialog"], [role="alertdialog"], .cdk-overlay-container')) {{
    if (visible(ov)) roots.push({{el: ov, skipMd: false}});
}}

let matched = null;
for (const {{el: root, skipMd}} of roots) {{
    const btns = collectButtons(root, skipMd);
    const denyBtns = btns.filter(b => DENY_RE.test(btnText(b)));
    for (const denyBtn of denyBtns) {{
        let cur = parentAcrossShadow(denyBtn);
        while (cur) {{
            if (skipMd && isMarkdown(cur)) break;
            const cBtns = collectButtons(cur, skipMd);
            const hasDeny = cBtns.some(b => DENY_RE.test(btnText(b)));
            const alwaysBtn = cBtns.find(b => ALWAYS_ALLOW_RE.test(btnText(b)));
            const onceBtn = cBtns.find(b => ALLOW_ONCE_RE.test(btnText(b)));
            const targetBtn = alwaysBtn || onceBtn;
            if (hasDeny && targetBtn) {{
                const text = deepText(cur, skipMd);
                if (PROVIDER_RE.test(text)) {{
                    const fp = text.slice(0, 80);
                    const cand = {{
                        fingerprint: fp,
                        choice: alwaysBtn ? 'always_allow' : 'allow_once',
                        buttonText: btnText(targetBtn),
                        cardText: text.slice(0, 160),
                        btn: targetBtn,
                    }};
                    if (!expectedFp || fp === expectedFp) {{
                        matched = cand;
                        break;
                    }}
                    if (!matched) matched = cand;
                    break;
                }}
                const btnWords = cBtns.map(btnText).filter(Boolean).join(' ');
                if (text.length > btnWords.length + 12) break;
            }}
            if (cur === root) break;
            cur = parentAcrossShadow(cur);
        }}
        if (matched && (!expectedFp || matched.fingerprint === expectedFp)) break;
    }}
    if (matched && (!expectedFp || matched.fingerprint === expectedFp)) break;
}}

if (!matched) return null;
if (action === 'detect') {{
    return {{
        found: true,
        fingerprint: matched.fingerprint,
        choice: matched.choice,
        buttonText: matched.buttonText,
        cardText: matched.cardText,
    }};
}}
const btn = matched.btn;
try {{ btn.scrollIntoView({{block: 'center', behavior: 'instant'}}); }} catch (_) {{}}
const r = btn.getBoundingClientRect();
let pt = null;
if (r.width > 0 && r.height > 0) {{
    const x = r.x + r.width / 2, y = r.y + r.height / 2;
    const hit = deepElementFromPoint(x, y);
    if (!hit || btn.contains(hit)) {{
        pt = {{x, y, width: r.width, height: r.height}};
    }}
}}
let domClicked = false;
if (action === 'dom_click') {{
    try {{ btn.click(); domClicked = true; }} catch (_) {{}}
}}
return {{
    found: true,
    fingerprint: matched.fingerprint,
    choice: matched.choice,
    buttonText: matched.buttonText,
    point: pt,
    domClicked,
}};
"""
    )


async def _detect_mcp_approval_card(
    cdp: CdpSession,
    *,
    include_last: bool = True,
) -> dict[str, Any] | None:
    info = await cdp.eval(_mcp_approval_card_js(include_last=include_last, action="detect"))
    if isinstance(info, dict) and info.get("found"):
        return info
    return None


async def _click_mcp_approval_card(
    cdp: CdpSession,
    *,
    include_last: bool = True,
    expected_fingerprint: str = "",
    use_dom_click: bool = False,
) -> dict[str, Any] | None:
    action: Literal["prepare", "dom_click"] = "dom_click" if use_dom_click else "prepare"
    info = await cdp.eval(
        _mcp_approval_card_js(
            include_last=include_last,
            action=action,
            expected_fingerprint=expected_fingerprint,
        )
    )
    if not isinstance(info, dict) or not info.get("found"):
        return None
    pt = info.get("point")
    cdp_clicked = False
    if isinstance(pt, dict):
        try:
            await _click(cdp, pt, profile="menu")
            cdp_clicked = True
        except Exception:
            pass
    return {**info, "cdpClicked": cdp_clicked}


async def _poll_stream_snapshot(
    cdp: CdpSession,
    task_id: str,
    baseline: int,
) -> dict[str, Any] | None:
    """Batch turn summary + page state + MCP approval card check into 1 CDP eval."""
    if not is_net_tap_enabled():
        return None
    turn_expr = build_read_net_tap_turn_expr(task_id, summary_only=True)
    detect_true = _mcp_approval_card_js(include_last=True, action="detect")
    detect_false = _mcp_approval_card_js(include_last=False, action="detect")
    expr = (
        "(() => {\n"
        f"  let turn; try {{ turn = ({turn_expr}); }} catch (e) {{ turn = {{ installed: false, found: false, error: String(e) }}; }}\n"
        f"  let state = null; try {{ state = ({_STATE}); }} catch (_) {{ state = null; }}\n"
        "  let mcpCard = null;\n"
        "  try {\n"
        f"    const fresh = !!(state && typeof state.count === 'number' && state.count > {int(baseline)});\n"
        f"    const card = fresh ? ({detect_true}) : ({detect_false});\n"
        "    if (card && card.found) mcpCard = card;\n"
        "  } catch (_) { mcpCard = null; }\n"
        "  return { turn, state, mcpCard };\n"
        "})()"
    )
    res = await cdp.eval(expr, timeout=5.0)
    return res if isinstance(res, dict) else None


_DEFAULT_STATE = _state
_DEFAULT_SUBMIT = _submit
_DEFAULT_READ_TURN = _read_turn
_DEFAULT_DETECT_MCP_CARD = _detect_mcp_approval_card
_DEFAULT_READ_NET_TAP_TURN = read_net_tap_turn


class GeminiWebDriver:
    def __init__(self, pool: ChromeTabPool | None = None, config: ChromePoolConfig | None = None):
        self.pool = pool or ChromeTabPool(config)
        self.config = config or self.pool.config
        self._tab_modes: dict[str, tuple[str, str, str]] = {}

    async def _should_bring_to_front(self) -> bool:
        """Allow Page.bringToFront only in explicit foreground mode on the current desktop."""
        if str(getattr(self.config, "window_mode", "") or "").strip().lower() != "foreground":
            return False
        if os.name != "nt":
            return True
        try:
            return bool(await asyncio.to_thread(is_chrome_on_current_desktop, self.config))
        except Exception:
            return False

    async def ask(self, prompt, *, thinking_level="auto", model="auto", new_chat=False, tab_id=None,
                  complexity=None, skip_if_followup=None, strict_model: bool = False,
                  files=None, download_media=False, timeout_s=0.0, reuse_chat_limit: str | None = None,
                  cancel_event: asyncio.Event | None = None,
                  on_progress: Any = None, on_event: Any = None, on_text: Any = None,
                  on_model_applied: Any = None) -> GeminiWebResult:
        def _emit(cb: Any, *args: Any) -> None:
            if callable(cb):
                try:
                    cb(*args)
                except Exception:
                    pass

        start = monotonic()
        result = GeminiWebResult(False, "")
        task_id = uuid.uuid4().hex
        if skip_if_followup is None:
            skip_if_followup = (str(model or "").strip().lower() in ("", "auto")
                                and str(thinking_level or "").strip().lower() in ("", "auto"))
        if complexity is None:
            route = resolve_gemini_web_route(prompt, explicit_model=model, explicit_effort=thinking_level)
            model, thinking_level, complexity = route["model"], route["effort"], route["complexity"]

        async def run():
            cur_task_id = task_id
            async with self.pool.lease_tab(
                tab_id, new_chat, strict_affinity=bool(tab_id and not new_chat)
            ) as lease:
                cdp = lease.cdp
                result.tab_id = lease.tab_id
                submit_state = {"in_progress": False, "submitted": False}
                aborted_err = False
                tmp_prompt_file: Path | None = None
                try:
                    was_dirty = self.pool.is_dirty(lease.tab_id)
                    reset = new_chat
                    if was_dirty:
                        reset = True
                        result.tab_reset_reason = "dirty_tab"
                    elif tab_id and lease.tab_id != tab_id:
                        reset = True
                        result.tab_reset_reason = "tab_changed"
                    elif reuse_chat_limit is not None and not tab_id:
                        reset = self.pool.decide_new_chat(lease.tab_id, reuse_chat_limit, False)
                        if reset:
                            result.tab_reset_reason = f"reuse_limit:{reuse_chat_limit}"
                    elif new_chat:
                        result.tab_reset_reason = "new_chat"
                    await _ready(lease, self.config, result, reset, force_reload=was_dirty)
                    if was_dirty:
                        self.pool.consume_dirty(lease.tab_id)
                    previous = self._tab_modes.get(lease.tab_id)
                    # An attached tab may predate this driver. Only force heavy requests in that case.
                    rank = tuple(_ROUTES)
                    escalated = rank.index(complexity) > rank.index(previous[0] if previous else "standard")
                    skip = bool(
                        not strict_model
                        and skip_if_followup
                        and tab_id == lease.tab_id
                        and not reset
                        and not escalated
                    )
                    if skip and previous:
                        _, result.model_applied, result.thinking_level_applied = previous
                    await _select_mode_and_level(
                        cdp, target_model=model, target_effort=thinking_level,
                        result=result, skip_if_followup=skip, strict_model=strict_model,
                    )
                    if not skip or not previous:
                        self._tab_modes[lease.tab_id] = (
                            complexity, result.model_applied, result.thinking_level_applied,
                        )
                    _emit(on_model_applied, result.model_applied, result.thinking_level_applied)
                    vis_tag = f" · {result.page_visibility}" if result.page_visibility else ""
                    _emit(
                        on_progress,
                        f"Gemini Web 已就绪（{result.model_applied or model} / {result.thinking_level_applied or thinking_level}{vis_tag}），正在发送...",
                    )
                    send_prompt, tmp_prompt_file = _prepare_oversized_prompt_attachment(prompt, cur_task_id)
                    effective_files = [str(Path(f).resolve()) for f in (files or [])]
                    if tmp_prompt_file is not None:
                        effective_files.append(str(tmp_prompt_file.resolve()))
                        _emit(
                            on_progress,
                            f"提示词较长（{len(prompt)} 字符），自动转为文本附件 {tmp_prompt_file.name} 上传...",
                        )
                    if effective_files:
                        submit_state["in_progress"] = True
                        try:
                            upload = await cdp.set_file_input_files('input[type="file"]', effective_files)
                            _check(upload)
                            if not upload.get("ok"):
                                raise CdpError(upload.get("reason") or "Upload failed")
                        except Exception:
                            # 仅当无用户显式附件时，超长提示词上传失败可安全回退为直传正文
                            if tmp_prompt_file is not None and not files:
                                send_prompt = prompt
                                submit_state["in_progress"] = False
                            else:
                                raise
                    allow_bring_to_front = await self._should_bring_to_front()
                    if _submit is _DEFAULT_SUBMIT:
                        prepared_connector = await _prepare_submission(
                            cdp,
                            send_prompt,
                            result,
                            submit_state=submit_state,
                            bring_to_front=allow_bring_to_front,
                        )
                        async with self.pool.send_lock:
                            await self.pool.wait_pacing()
                            baseline = (await _state(cdp, result)).get("count", 0)
                            submit_state["submitted"] = True
                            await _dispatch_submission(
                                cdp, cur_task_id, prepared_connector, self.pool, result,
                            )
                            submit_state["in_progress"] = False
                            self.pool.mark_sent()
                    else:
                        async with self.pool.send_lock:
                            await self.pool.wait_pacing()
                            baseline = (await _state(cdp, result)).get("count", 0)
                            submit_state["submitted"] = True
                            await _submit(cdp, cur_task_id, send_prompt, self.pool, result, submit_state=submit_state)
                            submit_state["in_progress"] = False
                            self.pool.mark_sent()
                    _emit(on_progress, "已发送至 Gemini Web，等待响应...")
                    _emit(on_event, monotonic())
                    connector_name, _ = _split_connector_prefix(prompt)

                    async def _stream_guarded(tid: str, *, active_connector: str | None = None) -> None:
                        try:
                            await self._stream(
                                cdp, tid, result, baseline, download_media, cancel_event,
                                connector_name=active_connector,
                                on_progress=on_progress, on_event=on_event, on_text=on_text,
                            )
                        except asyncio.CancelledError:
                            self.pool.mark_dirty(lease.tab_id)
                            raise
                        except Exception:
                            # R3-02: Mark dirty on connector loss or unless page is confirmed ready & idle.
                            if result.connector_activated is False:
                                self.pool.mark_dirty(lease.tab_id)
                            else:
                                try:
                                    st = await asyncio.wait_for(cdp.eval(_STATE), timeout=2.0)
                                    if (
                                        not isinstance(st, dict)
                                        or st.get("ready") is not True
                                        or bool(st.get("generating"))
                                    ):
                                        self.pool.mark_dirty(lease.tab_id)
                                except Exception:
                                    self.pool.mark_dirty(lease.tab_id)
                            raise

                    await _stream_guarded(cur_task_id, active_connector=connector_name)
                    retry_reason = ""
                    if (
                        result.status == "ok"
                        and _is_canned_refusal(result.text)
                        and not result.refusal_retried
                        and result.connector_activated is not False
                    ):
                        retry_reason = "refusal"
                    elif (
                        result.status == "empty_response"
                        and not result.empty_retried
                        and result.connector_activated is not False
                    ):
                        retry_reason = "empty_response"
                    elif (
                        result.status == "zero_signal_stall"
                        and not result.zero_signal_retried
                        and result.connector_activated is not False
                    ):
                        retry_reason = "zero_signal_stall"
                    if retry_reason == "zero_signal_stall":
                        _emit(on_progress, "检测到 Gemini Web 零输出停滞，正在停止生成并原地重发 1 次...")
                        try:
                            await _try_stop_generation(cdp)
                        except Exception:
                            pass
                        st_after_stop: dict | None = None
                        stop_deadline = monotonic() + 5.0
                        while monotonic() < stop_deadline:
                            if cancel_event is not None and cancel_event.is_set():
                                result.status = "cancelled"
                                break
                            try:
                                st_cand = await _state(cdp, result)
                            except Exception:
                                st_cand = None
                            if (
                                isinstance(st_cand, dict)
                                and st_cand.get("ready") is True
                                and not st_cand.get("generating")
                            ):
                                st_after_stop = st_cand
                                break
                            if cancel_event is None:
                                await asyncio.sleep(0.25)
                            else:
                                try:
                                    await asyncio.wait_for(cancel_event.wait(), timeout=0.25)
                                    result.status = "cancelled"
                                    break
                                except TimeoutError:
                                    pass
                        if (
                            result.status != "cancelled"
                            and st_after_stop is not None
                            and not files
                            and tmp_prompt_file is None
                        ):
                            did_retry = False
                            first_attempt_diag = list(result.net_tap_diag or [])[-12:]
                            async with self.pool.send_lock:
                                await self.pool.wait_pacing()
                                baseline = int(st_after_stop.get("count", baseline) or 0)
                                await clear_net_tap_turn(cdp, cur_task_id)
                                cur_task_id = uuid.uuid4().hex
                                retry_turn = await begin_net_tap_turn(cdp, cur_task_id)
                                _check(retry_turn)
                                if not retry_turn.get("ok"):
                                    raise CdpError("Cannot start network tap turn for zero_signal_stall resubmit")
                                result.status = "ok"
                                result.error = ""
                                result.text = ""
                                result.thoughts = ""
                                result.rid = ""
                                result.rcid = ""
                                result.protocol = ""
                                result.zero_signal_fresh = True
                                self.pool.check_cooldown()
                                submit_state["in_progress"] = True
                                if _submit is _DEFAULT_SUBMIT:
                                    retry_btf = await self._should_bring_to_front()
                                    prepared_connector = await _prepare_submission(
                                        cdp,
                                        send_prompt,
                                        result,
                                        submit_state=submit_state,
                                        bring_to_front=retry_btf,
                                    )
                                    submit_state["submitted"] = True
                                    await _dispatch_submission(
                                        cdp, cur_task_id, prepared_connector, self.pool, result,
                                    )
                                else:
                                    submit_state["submitted"] = True
                                    await _submit(
                                        cdp, cur_task_id, send_prompt, self.pool, result,
                                        submit_state=submit_state,
                                    )
                                submit_state["in_progress"] = False
                                result.zero_signal_retried = True
                                self.pool.mark_sent()
                                did_retry = True
                            if did_retry:
                                await _stream_guarded(cur_task_id, active_connector=connector_name)
                                if first_attempt_diag:
                                    prefixed = [
                                        d if d.startswith("attempt1:") else f"attempt1:{d}"
                                        for d in first_attempt_diag
                                    ]
                                    merged_diag = prefixed + [
                                        d for d in (result.net_tap_diag or []) if d not in prefixed
                                    ]
                                    result.net_tap_diag = merged_diag[-32:]
                        elif result.status != "cancelled":
                            result.status = "stalled"
                            result.error = "Gemini Web 零输出停滞且未能停止生成"
                    elif retry_reason:
                        prior_thoughts_len = len(result.thoughts or "")
                        if retry_reason == "empty_response":
                            try:
                                _pre_turn = await _read_turn(cdp, cur_task_id, summary_only=True)
                                if isinstance(_pre_turn, dict):
                                    prior_thoughts_len = max(
                                        prior_thoughts_len,
                                        int(_pre_turn.get("thoughtsLength") or 0),
                                    )
                            except Exception:
                                pass
                            _emit(on_progress, "检测到 Gemini Web 空响应（仅刷新图标），自动点击刷新重试 1 次...")
                            delay = random.uniform(1.0, 1.8)
                        else:
                            _emit(on_progress, "检测到 Gemini Web 套话拒答，安全重试 1 次...")
                            delay = random.uniform(2.0, 3.0)
                        if cancel_event is None:
                            await asyncio.sleep(delay)
                        else:
                            try:
                                await asyncio.wait_for(cancel_event.wait(), timeout=delay)
                                result.status = "cancelled"
                            except TimeoutError:
                                pass
                        if result.status != "cancelled":
                            did_retry = False
                            resumed_orig = False
                            first_attempt_diag = list(result.net_tap_diag or [])[-12:]
                            async with self.pool.send_lock:
                                await self.pool.wait_pacing()
                                if retry_reason == "empty_response":
                                    # Re-verify DOM & original turn before clearing/resubmitting:
                                    # if the original request recovered during the grace/pacing window,
                                    # resume consuming it instead of discarding or double-submitting.
                                    st_recheck = None
                                    turn_recheck = None
                                    try:
                                        st_recheck = await _state(cdp, result)
                                    except Exception:
                                        st_recheck = None
                                    try:
                                        turn_recheck = await _read_turn(cdp, cur_task_id, summary_only=True)
                                    except Exception:
                                        turn_recheck = None
                                    recheck_fresh = bool(
                                        isinstance(st_recheck, dict)
                                        and int(st_recheck.get("count") or 0) > baseline
                                    )
                                    recheck_dom_text_ok = False
                                    if (
                                        isinstance(st_recheck, dict)
                                        and not st_recheck.get("dom_error_ui")
                                        and recheck_fresh
                                        and int(st_recheck.get("last_text_len") or 0) > 0
                                    ):
                                        try:
                                            recheck_dom_raw = await cdp.eval(_READ_LAST_DOM_TEXT)
                                        except Exception:
                                            recheck_dom_raw = ""
                                        recheck_dom_clean = (
                                            recheck_dom_raw.strip()
                                            if isinstance(recheck_dom_raw, str)
                                            else ""
                                        )
                                        if recheck_dom_clean and not _DOM_INLINE_ERROR_RE.match(recheck_dom_clean):
                                            recheck_dom_text_ok = True
                                    recheck_hint_raw = (
                                        str(st_recheck.get("status_hint") or "").strip()
                                        if isinstance(st_recheck, dict)
                                        else ""
                                    )
                                    recheck_hint = (
                                        ""
                                        if (recheck_hint_raw and _GENERIC_STATUS_HINT_RE.match(recheck_hint_raw))
                                        else recheck_hint_raw
                                    )
                                    recheck_media = (
                                        int(st_recheck.get("media") or 0)
                                        if (isinstance(st_recheck, dict) and recheck_fresh)
                                        else 0
                                    )
                                    recheck_mcp_card = None
                                    if isinstance(st_recheck, dict) and not st_recheck.get("dom_error_ui"):
                                        try:
                                            recheck_mcp_card = await _detect_mcp_approval_card(
                                                cdp, include_last=recheck_fresh
                                            )
                                        except Exception:
                                            recheck_mcp_card = None
                                    recheck_dom_ok = bool(
                                        isinstance(st_recheck, dict)
                                        and not st_recheck.get("dom_error_ui")
                                        and (
                                            st_recheck.get("generating")
                                            or st_recheck.get("loading_ui")
                                            or recheck_dom_text_ok
                                            or recheck_media > 0
                                            or bool(recheck_hint)
                                            or bool(recheck_mcp_card)
                                        )
                                    )
                                    recheck_turn_ok = bool(
                                        isinstance(turn_recheck, dict)
                                        and not turn_recheck.get("error")
                                        and (
                                            int(turn_recheck.get("textLength") or 0) > 0
                                            or int(turn_recheck.get("thoughtsLength") or 0) > prior_thoughts_len
                                        )
                                    )
                                    if recheck_dom_ok or recheck_turn_ok:
                                        result.status = "ok"
                                        result.error = ""
                                        resumed_orig = True
                                retry_pt = None if resumed_orig else await cdp.eval(_js(f"""
                                    if (responses.length <= {int(baseline)}) return null;
                                    const scope = last || document;
                                    let btn = [...scope.querySelectorAll(
                                        'button[aria-label*="Redo" i], button[aria-label*="Regenerate" i], '
                                        + 'button[aria-label*="重做"], button[aria-label*="重試"], '
                                        + 'button[aria-label*="重试"], button[aria-label*="重新生成"], '
                                        + 'button[data-test-id*="regenerate"], button[data-test-id*="redo"]'
                                    )].find(visible);
                                    if (!btn && last) {{
                                        btn = [...last.querySelectorAll('button:has(mat-icon[fonticon="refresh"])')].find(visible);
                                    }}
                                    return point(btn);
                                """))
                                if retry_pt:
                                    prev_rid = result.rid or None
                                    prev_rcid = result.rcid or None
                                    submit_state["in_progress"] = True
                                    await clear_net_tap_turn(cdp, cur_task_id)
                                    cur_task_id = uuid.uuid4().hex
                                    retry_turn = await begin_net_tap_turn(
                                        cdp, cur_task_id, allow_rid=prev_rid, ignore_rcid=prev_rcid,
                                    )
                                    _check(retry_turn)
                                    if not retry_turn.get("ok"):
                                        raise CdpError(f"Cannot start network tap turn for {retry_reason} retry")
                                    result.status = "ok"
                                    result.error = ""
                                    result.text = ""
                                    result.thoughts = ""
                                    result.rid = ""
                                    result.rcid = ""
                                    result.protocol = ""
                                    self.pool.check_cooldown()
                                    await _click(cdp, retry_pt, profile="button")
                                    # Gemini Web's Redo icon opens a popup menu (详尽一点/简短一点/个性化/重试);
                                    # click the secondary "重试" / "Try again" item when that menu appears.
                                    await _human_sleep(0.25, 0.45)
                                    confirm_pt = None
                                    for _ in range(6):
                                        confirm_pt = await cdp.eval(_js("""
                                            const isRetryItem = e => {
                                                const txt = (e.innerText || e.getAttribute('aria-label') || '').trim();
                                                const hasRefresh = !!e.querySelector('mat-icon[fonticon="refresh"]');
                                                return hasRefresh || /^(?:重试|重試|try again|retry|regenerate|redo)$/i.test(txt);
                                            };
                                            const primary = [...document.querySelectorAll(
                                                'gem-menu-item[role="menuitem"][data-test-id="regenerate-option"]'
                                            )].filter(visible);
                                            let match = primary.find(isRetryItem);
                                            if (!match) {
                                                const fallback = [...document.querySelectorAll(
                                                    '[role="menuitem"], .mat-mdc-menu-content button'
                                                )].filter(visible);
                                                match = fallback.find(isRetryItem);
                                            }
                                            return point(match);
                                        """))
                                        if confirm_pt:
                                            break
                                        await asyncio.sleep(0.12)
                                    if confirm_pt:
                                        await _click(cdp, confirm_pt, profile="menu")
                                    submit_state["in_progress"] = False
                                    if retry_reason == "empty_response":
                                        result.empty_retried = True
                                    else:
                                        result.refusal_retried = True
                                    self.pool.mark_sent()
                                    did_retry = True
                                elif (
                                    not resumed_orig
                                    and retry_reason == "empty_response"
                                    and not files
                                    and tmp_prompt_file is None
                                ):
                                    st_cur = None
                                    try:
                                        st_cur = await _state(cdp, result)
                                    except Exception:
                                        st_cur = None
                                    if isinstance(st_cur, dict) and st_cur.get("count") is not None:
                                        baseline = int(st_cur.get("count", baseline) or baseline)
                                    await clear_net_tap_turn(cdp, cur_task_id)
                                    cur_task_id = uuid.uuid4().hex
                                    retry_turn = await begin_net_tap_turn(cdp, cur_task_id)
                                    _check(retry_turn)
                                    if not retry_turn.get("ok"):
                                        raise CdpError("Cannot start network tap turn for empty_response resubmit")
                                    result.status = "ok"
                                    result.error = ""
                                    result.text = ""
                                    result.thoughts = ""
                                    result.rid = ""
                                    result.rcid = ""
                                    result.protocol = ""
                                    self.pool.check_cooldown()
                                    submit_state["in_progress"] = True
                                    if _submit is _DEFAULT_SUBMIT:
                                        retry_btf = await self._should_bring_to_front()
                                        prepared_connector = await _prepare_submission(
                                            cdp,
                                            send_prompt,
                                            result,
                                            submit_state=submit_state,
                                            bring_to_front=retry_btf,
                                        )
                                        submit_state["submitted"] = True
                                        await _dispatch_submission(
                                            cdp, cur_task_id, prepared_connector, self.pool, result,
                                        )
                                    else:
                                        submit_state["submitted"] = True
                                        await _submit(
                                            cdp, cur_task_id, send_prompt, self.pool, result,
                                            submit_state=submit_state,
                                        )
                                    submit_state["in_progress"] = False
                                    result.empty_retried = True
                                    self.pool.mark_sent()
                                    did_retry = True
                            if resumed_orig:
                                _emit(on_progress, "原请求已恢复输出，继续等待完成...")
                                await _stream_guarded(cur_task_id, active_connector=connector_name)
                            elif did_retry:
                                await _stream_guarded(cur_task_id, active_connector=connector_name)
                                if first_attempt_diag:
                                    prefixed = [
                                        d if d.startswith("attempt1:") else f"attempt1:{d}"
                                        for d in first_attempt_diag
                                    ]
                                    merged_diag = prefixed + [
                                        d for d in (result.net_tap_diag or []) if d not in prefixed
                                    ]
                                    result.net_tap_diag = merged_diag[-32:]
                    if result.status == "zero_signal_stall":
                        result.status = "stalled"
                        result.error = result.error or "Gemini response stopped progressing"
                    if result.status == "ok" and _is_canned_refusal(result.text):
                        result.status = "refused"
                        result.error = (
                            "Gemini Web 返回模型套话拒答（已安全重试 1 次仍被拒答）"
                            if result.refusal_retried
                            else "Gemini Web 返回模型套话拒答"
                        )
                    elif result.status == "empty_response" and result.empty_retried:
                        result.error = "Gemini Web 返回空响应或异常中止（已自动重试 1 次仍无内容）"
                    if result.status in ("cancelled", "stalled", "refused", "empty_response"):
                        self.pool.mark_dirty(lease.tab_id)
                    if result.status == "ok":
                        self.pool.record_turn(lease.tab_id, reset)
                except asyncio.CancelledError:
                    aborted_err = True
                    self.pool.mark_dirty(lease.tab_id)
                    raise
                except Exception:
                    aborted_err = True
                    raise
                finally:
                    if submit_state["in_progress"]:
                        self.pool.mark_dirty(lease.tab_id)
                    try:
                        if submit_state["submitted"] and (
                            aborted_err or result.status in ("cancelled", "stalled", "timeout")
                        ):
                            await _try_stop_generation(cdp, check_state=True)
                    finally:
                        await clear_net_tap_turn(cdp, cur_task_id)
                        if tmp_prompt_file is not None:
                            try:
                                tmp_prompt_file.unlink(missing_ok=True)
                            except OSError:
                                pass

        try:
            deadline = asyncio.timeout(timeout_s) if timeout_s is not None and timeout_s > 0 else nullcontext()
            async with deadline:
                if cancel_event is None:
                    await run()
                elif cancel_event.is_set():
                    result.status = "cancelled"
                else:
                    worker = asyncio.create_task(run())
                    stop = asyncio.create_task(cancel_event.wait())
                    try:
                        done, _ = await asyncio.wait((worker, stop), return_when=asyncio.FIRST_COMPLETED)
                        if worker in done:
                            await worker
                        else:
                            result.status = "cancelled"
                    finally:
                        worker.cancel()
                        stop.cancel()
                        await asyncio.gather(worker, stop, return_exceptions=True)
        except RateLimitedError as exc:
            if exc.remaining_s == 0:
                self.pool.trigger_cooldown(str(exc))
            rem = exc.remaining_s if exc.remaining_s > 0 else self.pool.cooldown_remaining_s()
            result.retry_after_sec = round(float(rem), 1) if rem and rem > 0 else None
            result.status, result.error = "rate_limited", str(exc)
        except _LoginRequired as exc:
            result.status, result.error = "login_required", str(exc)
        except TimeoutError as exc:
            result.status, result.error = "timeout", str(exc) or "Gemini request timed out"
        except Exception as exc:
            result.error = str(exc)
            if _LIMIT.search(result.error):
                self.pool.trigger_cooldown(result.error)
                rem = self.pool.cooldown_remaining_s()
                result.retry_after_sec = round(float(rem), 1) if rem and rem > 0 else None
                result.status = "rate_limited"
            else:
                result.status = "error"
        result.ok = result.status == "ok"
        result.elapsed_s = monotonic() - start
        return result

    async def _stream(
        self, cdp: CdpSession, task_id, result, baseline, download_media, cancel_event,
        *, connector_name: str | None = None,
        on_progress: Any = None, on_event: Any = None, on_text: Any = None,
    ):
        def _emit(cb: Any, *args: Any) -> None:
            if callable(cb):
                try:
                    cb(*args)
                except Exception:
                    pass
        def _apply_turn_fields(payload: dict[str, Any]) -> None:
            for key in ("text", "thoughts", "protocol", "cid", "rid", "rcid"):
                val = payload.get(key)
                if val:
                    setattr(result, key, val)
            diag = payload.get("diag")
            if isinstance(diag, list) and diag:
                result.net_tap_diag = [str(x) for x in diag[-24:]]

        async def _hydrate_full_if_needed(turn_snap: dict[str, Any], text_len: int, thoughts_len: int) -> None:
            needs_full = bool(
                turn_snap.get("summaryOnly")
                or (text_len > 0 and not result.text)
                or (thoughts_len > 0 and not result.thoughts)
            )
            if not needs_full:
                return
            last_err = ""
            for attempt in range(2):
                full = await _read_turn(cdp, task_id, summary_only=False)
                _check(full)
                if full.get("found") is False or full.get("incomplete"):
                    last_err = str(full.get("error") or "Full network tap read failed")
                elif full.get("error"):
                    last_err = str(full["error"])
                else:
                    _apply_turn_fields(full)
                    if (text_len <= 0 or result.text) and (thoughts_len <= 0 or result.thoughts):
                        return
                    last_err = "Full network tap read returned empty payload"
                if attempt == 0:
                    await asyncio.sleep(0.15)
            raise CdpError(last_err or "Full network tap read failed")

        prev = (0, 0, 0, 0, "")
        changed = monotonic()
        fallback_at = changed + 1.5
        pending = True
        empty_dead_since: float | None = None
        dom_settled_since: float | None = None
        zero_signal_since: float | None = None
        last_progress_phase = ""
        last_progress_msg = ""
        last_progress_at = 0.0
        last_event_at = 0.0
        last_emitted_text_len = 0
        mcp_card_first_seen: dict[str, float] = {}
        mcp_card_delay: dict[str, float] = {}
        mcp_card_last_click: dict[str, float] = {}
        mcp_card_clicks: dict[str, int] = {}
        use_batched_poll = (
            _read_turn is _DEFAULT_READ_TURN
            and _state is _DEFAULT_STATE
            and _detect_mcp_approval_card is _DEFAULT_DETECT_MCP_CARD
            and read_net_tap_turn is _DEFAULT_READ_NET_TAP_TURN
        )
        while True:
            if cancel_event is not None and cancel_event.is_set():
                result.status = "cancelled"
                return
            batched: dict[str, Any] | None = None
            if use_batched_poll:
                batched = await _poll_stream_snapshot(cdp, task_id, baseline)
            if batched is not None:
                raw_turn = batched.get("turn")
                turn = raw_turn if isinstance(raw_turn, dict) else {"installed": False, "found": False}
            else:
                turn = await _read_turn(cdp, task_id, summary_only=True)
            _check(turn)
            if turn.get("incomplete") or turn.get("found") is False:
                raise CdpError(turn.get("error") or "Network tap lost or incomplete")
            if turn.get("error"):
                # Allow brief WebChannel reconnect grace for non-403/429 transient errors.
                err_age = turn.get("errorAgeMs")
                if not isinstance(err_age, (int, float)) or err_age == 0 or err_age >= 3000:
                    raise CdpError(turn["error"])
            if batched is not None:
                state = _apply_state_to_result(batched.get("state"), result)
            else:
                state = await _state(cdp, result)
            _apply_turn_fields(turn)
            result.source = "net_tap"
            text_len = (
                int(turn["textLength"])
                if isinstance(turn.get("textLength"), int)
                else len(result.text)
            )
            thoughts_len = (
                int(turn["thoughtsLength"])
                if isinstance(turn.get("thoughtsLength"), int)
                else len(result.thoughts)
            )
            chunk_count = int(turn.get("chunkCount") or 0)
            fresh = state.get("count", 0) > baseline
            media = state.get("media", 0) if fresh else 0
            status_hint = str(state.get("status_hint") or "").strip()
            meaningful_hint = "" if (status_hint and _GENERIC_STATUS_HINT_RE.match(status_hint)) else status_hint
            generating = bool(state.get("generating"))
            loading_ui = bool(state.get("loading_ui"))
            has_real_output = bool(text_len > 0 or thoughts_len > 0 or media > 0)
            # Only actual content/thought/media/hint growth resets the stall timer;
            # empty protobuf/WebChannel heartbeat chunks must NEVER extend stall waits.
            cur = (text_len, thoughts_len, media, meaningful_hint)
            now = monotonic()
            progressed = cur != prev
            if progressed:
                prev, changed = cur, now
            if result.text and len(result.text) > last_emitted_text_len:
                last_emitted_text_len = len(result.text)
                _emit(on_text, result.text)
            # Avoid infinitely renewing outer watchdog on a stuck ■/loading/hint state with zero real progress
            keepalive_ui = (generating or loading_ui or bool(status_hint)) and (
                has_real_output or now - changed < 30.0
            )
            if (progressed or keepalive_ui) and now - last_event_at >= 2.0:
                last_event_at = now
                _emit(on_event, now)
            progress_phase = ""
            progress_msg = ""
            if text_len > 0:
                progress_phase = "text"
                progress_msg = f"Gemini Web 正在生成回复（已输出 {text_len} 字）..."
            elif status_hint:
                progress_phase = f"hint:{status_hint}"
                progress_msg = f"Gemini Web：{status_hint}"
            elif thoughts_len > 0:
                progress_phase = "thoughts"
                progress_msg = f"Gemini Web 正在深度思考（思考内容 {thoughts_len} 字）..."
            elif generating or loading_ui:
                progress_phase = "loading"
                progress_msg = "Gemini Web 正在推理/连接插件..."
            if progress_msg and (
                progress_phase != last_progress_phase
                or (
                    progress_msg != last_progress_msg
                    and now - last_progress_at >= _PROGRESS_HEARTBEAT_S
                )
            ):
                last_progress_phase = progress_phase
                last_progress_msg = progress_msg
                last_progress_at = now
                _emit(on_progress, progress_msg)
            has_text = bool(result.text) or text_len > 0
            text_done = bool(turn.get("done") and (has_text or media))
            media_only_done = bool(fresh and media > 0 and not has_text and (turn.get("end") or turn.get("done")))
            if (text_done or media_only_done) and not generating:
                await _hydrate_full_if_needed(turn, text_len, thoughts_len)
                if download_media and fresh and state.get("downloads"):
                    # The download policy applies to the entire browser context.
                    async with self.pool.download_lock:
                        await _download(cdp, result, state["downloads"])
                return
            mcp_card: dict[str, Any] | None = None
            if batched is not None:
                raw_card = batched.get("mcpCard")
                mcp_card = raw_card if isinstance(raw_card, dict) and raw_card.get("found") else None
            else:
                try:
                    mcp_card = await _detect_mcp_approval_card(cdp, include_last=fresh)
                except Exception:
                    mcp_card = None
            if mcp_card:
                empty_dead_since = None
                fp = str(mcp_card.get("fingerprint") or "").strip() or "mcp-card"
                auto_approve = bool(getattr(self.config, "auto_approve_mcp", True))
                if fp not in mcp_card_first_seen:
                    mcp_card_first_seen[fp] = now
                    mcp_card_delay[fp] = random.uniform(_MCP_APPROVAL_DELAY_MIN_S, _MCP_APPROVAL_DELAY_MAX_S)
                    changed = now
                    last_event_at = now
                    _emit(on_event, now)
                    wait_msg = (
                        "Gemini Web 检测到工具授权卡片，等待确认..."
                        if auto_approve
                        else "Gemini Web 检测到工具授权卡片，请在浏览器中手动确认..."
                    )
                    last_progress_phase = f"mcp_wait:{fp}"
                    last_progress_msg = wait_msg
                    last_progress_at = now
                    _emit(on_progress, wait_msg)
                elif not auto_approve:
                    manual_phase = f"mcp_manual:{fp}"
                    if last_progress_phase != manual_phase:
                        manual_msg = "Gemini Web 检测到工具授权卡片，请在浏览器中手动确认..."
                        last_progress_phase = manual_phase
                        last_progress_msg = manual_msg
                        last_progress_at = now
                        _emit(on_progress, manual_msg)
                else:
                    attempts = mcp_card_clicks.get(fp, 0)
                    first_seen = mcp_card_first_seen[fp]
                    required_delay = mcp_card_delay.get(fp, _MCP_APPROVAL_DELAY_MAX_S)
                    last_click = mcp_card_last_click.get(fp, 0.0)
                    if attempts >= _MCP_APPROVAL_MAX_ATTEMPTS:
                        cap_phase = f"mcp_cap:{fp}"
                        if last_progress_phase != cap_phase:
                            cap_msg = "Gemini Web 工具授权卡片自动点击已达上限，请在浏览器中手动确认..."
                            last_progress_phase = cap_phase
                            last_progress_msg = cap_msg
                            last_progress_at = now
                            _emit(on_progress, cap_msg)
                    elif now - first_seen >= required_delay and (
                        attempts == 0 or now - last_click >= _MCP_APPROVAL_COOLDOWN_S
                    ):
                        next_attempt = attempts + 1
                        click_res: dict[str, Any] | None = None
                        try:
                            click_res = await _click_mcp_approval_card(
                                cdp,
                                include_last=fresh,
                                expected_fingerprint=fp,
                                use_dom_click=next_attempt >= 2,
                            )
                        except Exception:
                            click_res = None
                        clicked_ok = bool(
                            isinstance(click_res, dict)
                            and (click_res.get("cdpClicked") or click_res.get("domClicked"))
                        )
                        mcp_card_clicks[fp] = next_attempt
                        mcp_card_last_click[fp] = now
                        if clicked_ok:
                            changed = now
                            empty_dead_since = None
                            last_event_at = now
                            _emit(on_event, now)
                            approved_msg = "Gemini Web 已自动允许 MCP 工具调用..."
                            last_progress_phase = f"mcp_approved:{fp}:{next_attempt}"
                            last_progress_msg = approved_msg
                            last_progress_at = now
                            _emit(on_progress, approved_msg)
            last_dom_text_len = int(state.get("last_text_len") or 0) if fresh else 0
            retry_visible = bool(state.get("retry_visible"))
            dom_error_ui = bool(state.get("dom_error_ui"))
            dom_settled = bool(
                fresh
                and last_dom_text_len > 0
                and not has_text
                and not generating
                and not loading_ui
                and not mcp_card
                and not turn.get("error")
                and not state.get("rate_limited")
            )
            if dom_settled:
                if dom_settled_since is None:
                    dom_settled_since = now
                elif now - dom_settled_since >= _DOM_FALLBACK_GRACE_S:
                    try:
                        full = await _read_turn(cdp, task_id, summary_only=False)
                        if isinstance(full, dict) and not full.get("error"):
                            _apply_turn_fields(full)
                    except Exception:
                        pass
                    if not result.text:
                        try:
                            dom_text = await cdp.eval(_READ_LAST_DOM_TEXT)
                        except Exception:
                            dom_text = ""
                        cleaned_dom = dom_text.strip() if isinstance(dom_text, str) else ""
                        is_inline_err = dom_error_ui or bool(cleaned_dom and _DOM_INLINE_ERROR_RE.match(cleaned_dom))
                        if cleaned_dom and not is_inline_err:
                            result.text = cleaned_dom
                            result.source = "dom_fallback"
                        elif is_inline_err:
                            snippet = cleaned_dom[:60] if cleaned_dom else "页面报错"
                            result.status = "empty_response"
                            result.error = f"Gemini Web 异常中止（{snippet}）"
                            return
                    if result.text:
                        if len(result.text) > last_emitted_text_len:
                            last_emitted_text_len = len(result.text)
                            _emit(on_text, result.text)
                        if download_media and fresh and state.get("downloads"):
                            async with self.pool.download_lock:
                                await _download(cdp, result, state["downloads"])
                        return
                    dom_settled_since = now
            else:
                dom_settled_since = None
            empty_dead = bool(
                fresh
                and not progressed
                and not generating
                and not loading_ui
                and not has_text
                and (last_dom_text_len == 0 or dom_error_ui)
                and media == 0
                and (retry_visible or dom_error_ui or turn.get("done") or turn.get("end"))
            )
            empty_shell_dead = bool(
                fresh
                and not progressed
                and not generating
                and not loading_ui
                and not has_text
                and thoughts_len == 0
                and last_dom_text_len == 0
                and media == 0
                and not meaningful_hint
                and not mcp_card_clicks
                and turn.get("sawRequest")
            )
            if (empty_dead or empty_shell_dead) and not mcp_card:
                if empty_dead_since is None:
                    empty_dead_since = now
                else:
                    grace_s = _EMPTY_RESPONSE_GRACE_S if empty_dead else _EMPTY_SHELL_GRACE_S
                    if now - empty_dead_since >= grace_s:
                        result.status = "empty_response"
                        result.error = (
                            "Gemini Web 返回空响应（生成已停止且无正文输出）"
                            if empty_dead
                            else "Gemini Web 返回空壳响应（生成已停止且无正文输出）"
                        )
                        return
            else:
                empty_dead_since = None
            stall_s = self.config.stall_timeout_s
            if not (has_text or media):
                stall_s = max(self.config.no_output_stall_s, stall_s + 60.0)
            is_hydrogen = "hydrogen" in (result.model_applied or "").lower()
            zero_signal_s = 22.0 if is_hydrogen else 32.0
            is_zero_signal = bool(
                not result.zero_signal_retried
                and result.connector_activated is not False
                and turn.get("sawRequest")
                and not has_real_output
                and not meaningful_hint
                and not mcp_card
                and not mcp_card_clicks
                and last_dom_text_len == 0
                and (generating or loading_ui or chunk_count > 0)
            )
            if is_zero_signal:
                if zero_signal_since is None:
                    zero_signal_since = now
                elif zero_signal_s < stall_s and now - zero_signal_since >= zero_signal_s:
                    stall_snap = (
                        f"stall_snap:proto={turn.get('protocol') or 'none'}"
                        f",req={int(bool(turn.get('sawRequest')))}"
                        f",act={int(bool(turn.get('sawActivity')))}"
                        f",chunks={chunk_count},text={text_len},thoughts={thoughts_len}"
                        f",dom={last_dom_text_len},fresh={int(fresh)},gen={int(generating)},load={int(loading_ui)}"
                        f",card={int(bool(mcp_card))},vis={result.page_visibility or '-'}"
                        f",hint={status_hint[:40]!r}"
                    )
                    result.net_tap_diag = (list(result.net_tap_diag or []) + [stall_snap])[-24:]
                    result.zero_signal_fresh = bool(fresh)
                    result.status = "zero_signal_stall"
                    result.error = f"Gemini Web 零输出停滞超过 {int(zero_signal_s)}s"
                    return
            else:
                zero_signal_since = None
            thinking_stall_s = 75.0 if is_hydrogen else 95.0
            is_thinking_stall = bool(
                turn.get("sawRequest")
                and not has_text
                and media == 0
                and (thoughts_len > 0 or bool(meaningful_hint))
                and not mcp_card
                and not mcp_card_clicks
                and not _TOOL_ACTIVE_HINT_RE.search(meaningful_hint)
                and last_dom_text_len == 0
                and (generating or loading_ui or bool(meaningful_hint))
            )
            if is_thinking_stall and thinking_stall_s < stall_s and now - changed >= thinking_stall_s:
                stall_snap = (
                    f"stall_snap:proto={turn.get('protocol') or 'none'}"
                    f",req={int(bool(turn.get('sawRequest')))}"
                    f",act={int(bool(turn.get('sawActivity')))}"
                    f",chunks={chunk_count},text={text_len},thoughts={thoughts_len}"
                    f",dom={last_dom_text_len},fresh={int(fresh)},gen={int(generating)},load={int(loading_ui)}"
                    f",card={int(bool(mcp_card))},vis={result.page_visibility or '-'}"
                    f",hint={status_hint[:40]!r}"
                )
                result.net_tap_diag = (list(result.net_tap_diag or []) + [stall_snap])[-24:]
                if not result.zero_signal_retried and result.connector_activated is not False:
                    result.zero_signal_fresh = bool(fresh)
                    result.status = "zero_signal_stall"
                    result.error = f"Gemini Web 思考阶段停滞超过 {int(thinking_stall_s)}s"
                else:
                    result.status = "stalled"
                    result.error = f"Gemini Web 思考阶段停滞超过 {int(thinking_stall_s)}s"
                return
            if now - changed >= stall_s:
                if text_len > 0 or thoughts_len > 0:
                    try:
                        await _hydrate_full_if_needed(turn, text_len, thoughts_len)
                    except Exception:
                        pass
                elif turn.get("summaryOnly") or turn.get("sawRequest") or turn.get("sawActivity"):
                    try:
                        full = await _read_turn(cdp, task_id, summary_only=False)
                        if isinstance(full, dict):
                            _apply_turn_fields(full)
                    except Exception:
                        pass
                stall_snap = (
                    f"stall_snap:proto={turn.get('protocol') or 'none'}"
                    f",req={int(bool(turn.get('sawRequest')))}"
                    f",act={int(bool(turn.get('sawActivity')))}"
                    f",chunks={chunk_count},text={text_len},thoughts={thoughts_len}"
                    f",dom={last_dom_text_len},gen={int(generating)},load={int(loading_ui)}"
                    f",card={int(bool(mcp_card))},vis={result.page_visibility or '-'}"
                    f",hint={status_hint[:40]!r}"
                )
                result.net_tap_diag = (list(result.net_tap_diag or []) + [stall_snap])[-24:]
                result.status, result.error = "stalled", "Gemini response stopped progressing"
                return
            bg_handshake = turn.get("protocol") == "process_session" and not turn.get("chunkCount")
            if (((turn.get("sawRequest") or turn.get("sawActivity")) and not bg_handshake)
                    or turn.get("done") or any(cur) or state.get("generating") or not state.get("nonempty")):
                pending = False
            if pending and now >= fallback_at:
                pending = False
                if state.get("nonempty") and not fresh and not state.get("generating") and (
                    turn.get("sawRequest") is False or bg_handshake
                ):
                    async with self.pool.send_lock:
                        await self.pool.wait_pacing()
                        recheck = await _state(cdp, result)
                        recheck_fresh = recheck.get("count", 0) > baseline
                        recheck_turn = await _read_turn(cdp, task_id, summary_only=True)
                        _check(recheck_turn)
                        recheck_unknown = (
                            recheck_turn.get("found") is False
                            or bool(recheck_turn.get("incomplete"))
                            or bool(recheck_turn.get("error"))
                        )
                        if recheck_unknown:
                            recheck_turn = await _read_turn(cdp, task_id, summary_only=True)
                            _check(recheck_turn)
                            recheck_unknown = (
                                recheck_turn.get("found") is False
                                or bool(recheck_turn.get("incomplete"))
                                or bool(recheck_turn.get("error"))
                            )
                        recheck_bg = (
                            recheck_turn.get("protocol") == "process_session"
                            and not recheck_turn.get("chunkCount")
                        )
                        recheck_submitted = bool(
                            recheck_unknown
                            or ((recheck_turn.get("sawRequest") or recheck_turn.get("sawActivity")) and not recheck_bg)
                            or recheck_turn.get("chunkCount")
                            or recheck_turn.get("done")
                            or (isinstance(recheck_turn.get("textLength"), int) and recheck_turn["textLength"] > 0)
                            or bool(recheck_turn.get("text"))
                        )
                        if (
                            not recheck_submitted
                            and recheck.get("nonempty")
                            and not recheck_fresh
                            and not recheck.get("generating")
                        ):
                            if connector_name:
                                has_pill, _ = _pill_state(await cdp.eval(_inspect_connector_pill_js(connector_name)))
                                if not has_pill:
                                    result.connector_activated = False
                                    result.connector_warning = f"兜底回车发送前检测到 {connector_name} 扩展胶囊丢失，已中止发送"
                                    raise CdpError(result.connector_warning)
                            self.pool.check_cooldown()
                            await _enter(cdp, jitter=True)
                            self.pool.mark_sent()
            await asyncio.sleep(min(0.25, fallback_at - now) if pending else 0.25)
