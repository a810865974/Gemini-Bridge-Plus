"""One-shot Gemini Web submissions over a leased CDP session."""
from __future__ import annotations

import asyncio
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

from . import dom_scripts as dom
from . import edit_retry as _edit_retry
from .cdp_client import CdpError, CdpSession, is_gemini_chat_url
from .cdp_helpers import _safe_int, _sleep_or_cancel
from .chat_pruner import extract_gemini_chat_id
from .chrome_pool import (
    APP_URL,
    ChromePoolConfig,
    ChromeTabPool,
    RateLimitedError,
    TabLease,
    is_chrome_on_current_desktop,
)
from .dom_scripts import (
    _DOM as _DOM,
    _HAS_OPEN_MODELS as _HAS_OPEN_MODELS,
    _MCP_APPROVAL_CARD_BODY as _MCP_APPROVAL_CARD_BODY,
    _MCP_APPROVAL_DETECT_FN_JS as _MCP_APPROVAL_DETECT_FN_JS,
    _MENU as _MENU,
    _OPEN_MENU as _OPEN_MENU,
    _OPEN_THINKING as _OPEN_THINKING,
    _READ_LAST_DOM_TEXT as _READ_LAST_DOM_TEXT,
    _READ_LEVELS as _READ_LEVELS,
    _READ_MODELS as _READ_MODELS,
    _STATE as _STATE,
    _STOP_BTN_SEL as _STOP_BTN_SEL,
    _find_connector_option_js as _find_connector_option_js,
    _inspect_connector_pill_js as _inspect_connector_pill_js,
    _js as _js,
    _mcp_approval_card_js as _mcp_approval_card_js,
    _pick_script as _pick_script,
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
    first_signal_s: float | None = None
    first_text_s: float | None = None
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
_LIMIT = re.compile(r"HTTP\s*(?:403|429)|status[^0-9]{0,8}(?:403|429)|rate[_ -]limited|too many requests", re.I)
_NEW_CHAT_PATH_RE = re.compile(r"(?:/u/\d+)?/app/?$")
_DOWNLOAD_FILE_TIMEOUT_S = 30.0
_CONNECTOR_PREFIX_RE = re.compile(
    r"^\s*@Gemini[ \t]+Bridge(?=$|\s|[:：,-])(?:[ \t]*[:：,-])?[ \t]*(?:\r?\n)*",
    re.I,
)
_CANNED_REFUSAL_RE = re.compile(
    r"^(?:(?:抱歉|对不起|很抱歉)[，,：:\s]*)?(?:"
    r"请恕我爱莫能助|我只?是一个(?:大?语言模型|文本\s*AI)|我只会生成文本|这超出了我的能力范围|"
    r"我无法提供这方面的帮助[，,]?因为我只?是一个(?:大?语言模型|文本\s*AI)|"
    r"由于程序代码的局限[，,]?我没法办到|作为一个(?:大?语言模型)[，,]?我无法"
    r")|^(?:(?:sorry|apologies)[,:\s]+)?(?:"
    r"i(?:'m|\s+am)\s+(?:just\s+)?a\s+(?:language\s+model|text-based\s+ai)|"
    r"i\s+(?:can\s+)?only\s+generate\s+text|"
    r"as\s+a\s+language\s+model,\s*i\s+can'?t|i\s+can'?t\s+help\s+with\s+that"
    r")",
    re.I,
)
_REFUSAL_QUOTE_OR_ANALYSIS_RE = re.compile(r'["“”「」『』`]|日志|复审|模板|建议|引用')
_TOOL_UNAVAILABLE_REFUSAL_RE = re.compile(
    r"(?:可用)?工具调用(?:额度|次数).{0,10}(?:已耗尽|已用尽|已用完|已达上限|为\s*0)"
    r"|(?:当前会话|当前轮次|当前环境).{0,12}(?:未挂载|没有挂载).{0,18}(?:本地|仓库|读取|Git|工具)",
    re.I,
)
_TOOL_ZERO_QUOTA_RE = re.compile(r"(?<!\d)0\s*remaining\b|剩余\s*0\s*次", re.I)
_TOOL_ZERO_CTX_RE = re.compile(r"工具|额度|调用|git_read|project_inspect|无法|未能|不能|exhausted|unavailable", re.I)
_TOOL_REFUSAL_EXCLUDE_HEAD_RE = re.compile(
    r"^(?:\*\*|__|【|\[)?(?:无\s*P0/P1/P2|P[012]\b|#{1,6}\s|[-*]\s|\d+\.\s)",
    re.I,
)
_TOOL_REFUSAL_MAX_CHARS = 900
_TOOL_REFUSAL_HEAD_CHARS = 300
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


def _is_tool_unavailable_refusal(text: str) -> bool:
    s = str(text or "").strip()
    if not s or len(s) > _TOOL_REFUSAL_MAX_CHARS:
        return False
    head = s[:_TOOL_REFUSAL_HEAD_CHARS]
    if _TOOL_REFUSAL_EXCLUDE_HEAD_RE.match(head):
        return False
    if _TOOL_UNAVAILABLE_REFUSAL_RE.search(head):
        return True
    return bool(_TOOL_ZERO_QUOTA_RE.search(head) and _TOOL_ZERO_CTX_RE.search(head))


def _is_canned_refusal(text: str, *, connector_activated: bool | None = None) -> bool:
    s = str(text or "").strip()
    if not s:
        return False
    if len(s) <= 260 and not _REFUSAL_QUOTE_OR_ANALYSIS_RE.search(s) and _CANNED_REFUSAL_RE.match(s):
        return True
    return bool(connector_activated is True and _is_tool_unavailable_refusal(s))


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


def _extract_chat_id(url: str) -> str:
    return extract_gemini_chat_id(url) or ""


def _chat_url_identity(url: str) -> tuple[str, str]:
    chat_id = _extract_chat_id(url)
    if not chat_id:
        return "", ""
    m = re.search(r"/u/(\d+)/app/", str(url or ""), re.IGNORECASE)
    return (m.group(1) if m else "0"), chat_id


def _is_resumable_chat_url(url: str) -> bool:
    return bool(url and is_gemini_chat_url(url) and _extract_chat_id(url))


_TARGET_REDIRECT_GRACE_S = 2.0


async def _navigate_to_url(cdp: CdpSession, url: str) -> None:
    await _mark_pre_reload(cdp)
    nav = await cdp.send("Page.navigate", {"url": url})
    _check(nav)
    if nav.get("errorText"):
        raise CdpError(nav["errorText"])
    _clear_mouse_pos(cdp)


def _resolve_tab_reset_state(
    pool: ChromeTabPool, lease_tab_id: str, tab_id: str | None,
    new_chat: bool, resume_by_url: bool,
) -> tuple[bool, bool, str]:
    was_dirty = pool.is_dirty(lease_tab_id)
    if was_dirty:
        return True, not resume_by_url, ("dirty_tab_reload" if resume_by_url else "dirty_tab")
    if tab_id and lease_tab_id != tab_id and not resume_by_url:
        return False, True, "tab_changed"
    reset = new_chat or (not tab_id and not resume_by_url)
    return False, reset, ("new_chat" if reset else "")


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
        await cdp.eval(dom.MARK_PRE_RELOAD)
    except Exception:
        pass


def _is_transient_ready_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    if _LIMIT.search(msg):
        return False
    return "context" in msg or "timed out" in msg or "timeout" in msg


async def _try_stop_generation(cdp: CdpSession, *, check_state: bool = False) -> bool:
    try:
        if check_state:
            st0 = await asyncio.wait_for(cdp.eval(_STATE), timeout=1.0)
            if isinstance(st0, dict) and not st0.get("generating"):
                return False
        pt = await asyncio.wait_for(
            cdp.eval(dom.STOP_POINT),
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
            cdp.eval(dom.NEW_CHAT),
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


async def _ready(lease: TabLease, cfg, result, new_chat, *, force_reload: bool = False, target_url: str = ""):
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
    want_target = not new_chat and _is_resumable_chat_url(target_url)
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
            await _navigate_to_url(cdp, APP_URL)
            navigated = True
            did_load = True
            state = {}
    elif want_target:
        target_ident = _chat_url_identity(target_url)
        if _chat_url_identity(result.url) != target_ident or force_reload or idle_expired:
            if state.get("generating"):
                await _try_stop_generation(cdp)
            await _navigate_to_url(cdp, target_url)
            navigated = True
            did_load = True
            state = {}
        elif state.get("generating"):
            await _try_stop_generation(cdp)
            try:
                state = await _state(cdp, result)
            except CdpError as exc:
                if not _is_transient_ready_error(exc):
                    raise
                state = {}
    elif not new_chat and state.get("generating"):
        await _try_stop_generation(cdp)
        try:
            state = await _state(cdp, result)
        except CdpError as exc:
            if not _is_transient_ready_error(exc):
                raise
            state = {}
    target_ident = _chat_url_identity(target_url) if want_target else ("", "")
    for attempt in range(2):
        if attempt or navigated or cfg.idle_reload_s <= 0 or lease.idle_seconds <= cfg.idle_reload_s:
            loop_start = monotonic()
            deadline = loop_start + (_RELOAD_READY_TIMEOUT_S if did_load else _READY_TIMEOUT_S)
            first_ready_at: float | None = None
            redirect_seen_at: float | None = None
            stable_ready_hits = 0
            required_ready_hits = 2 if (did_load and not lease.reused) else 1
            while True:
                url_ready = (
                    _is_new_chat_url(result.url)
                    if new_chat
                    else (_chat_url_identity(result.url) == target_ident if want_target else True)
                )
                base_ready = (
                    bool(state.get("ready"))
                    and not state.get("stale_page")
                    and not state.get("generating")
                    and url_ready
                )
                if base_ready:
                    ui_ready = state.get("mode_ready") is not False and state.get("ui_settled") is not False
                    if not ui_ready:
                        now_t = monotonic()
                        if first_ready_at is None:
                            first_ready_at = now_t
                        ui_ready = now_t - first_ready_at >= _HYDRATION_GRACE_S
                    if ui_ready:
                        stable_ready_hits += 1
                        if stable_ready_hits >= required_ready_hits:
                            if did_load:
                                await asyncio.sleep(_POST_LOAD_SETTLE_S)
                            installed = await install_net_tap(cdp)
                            _check(installed)
                            if not installed.get("installed"):
                                raise CdpError(installed.get("error") or "Network tap unavailable")
                            return bool(did_load)
                    else:
                        stable_ready_hits = 0
                elif (want_target and did_load and state.get("ready") and not state.get("stale_page")
                      and not state.get("generating") and _is_new_chat_url(result.url)):
                    stable_ready_hits = 0
                    now_t = monotonic()
                    redirect_seen_at = now_t if redirect_seen_at is None else redirect_seen_at
                    if now_t - redirect_seen_at >= _TARGET_REDIRECT_GRACE_S:
                        raise CdpError("目标会话不存在或已重定向到新对话页")
                elif did_load and state.get("stale_page") and monotonic() - loop_start >= _STALE_NAV_GRACE_S:
                    # Same-URL Page.navigate did not trigger an actual document unload; fall through to Page.reload.
                    break
                else:
                    stable_ready_hits = 0
                if monotonic() >= deadline:
                    break
                await asyncio.sleep(0.2)
                try:
                    state = await _state(cdp, result)
                except CdpError as exc:
                    if not _is_transient_ready_error(exc):
                        raise
                    state = {}
                    stable_ready_hits = 0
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
    down_params: dict[str, Any] = {
        "type": "rawKeyDown" if key == "Backspace" else "keyDown",
        "key": key,
        "code": key,
        "windowsVirtualKeyCode": vk,
    }
    if key == "Backspace":
        down_params["nativeVirtualKeyCode"] = vk
        down_params["commands"] = ["deleteBackward"]
    await cdp.send("Input.dispatchKeyEvent", down_params, **kwargs)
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
        box_pt = await cdp.eval(dom.BOX_POINT)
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


def _pill_state(raw: object) -> tuple[bool, str]:
    if isinstance(raw, dict):
        return bool(raw.get("hasPill")), str(raw.get("bodyText") or "")
    return bool(raw), ""


async def _clear_editor(cdp) -> bool:
    return bool(await cdp.eval(dom.CLEAR_EDITOR))


async def _focus_after_pill(cdp) -> bool:
    return bool(await cdp.eval(dom.FOCUS_AFTER_PILL))


async def _strip_stray_at_after_pill(cdp, connector_name: str) -> tuple[bool, str]:
    """Remove a single stray '@' left immediately after a mounted connector pill."""
    if not await _focus_after_pill(cdp):
        return False, "@"
    await _press_key(cdp, "Backspace", 8, timeout=1.0)
    await asyncio.sleep(0.06)
    return _pill_state(await cdp.eval(_inspect_connector_pill_js(connector_name)))


async def _activate_connector(cdp, connector_name: str, result: GeminiWebResult) -> None:
    has_pill, body_text = _pill_state(await cdp.eval(_inspect_connector_pill_js(connector_name)))
    if has_pill and not body_text:
        result.connector_activated = True
        return
    # Dismiss any open menu and clear editor so '@' is typed at offset 0 (also clears stale draft body).
    has_menu = await cdp.eval(dom.HAS_MENU)
    if has_menu:
        await _press_key(cdp, "Escape", 27, timeout=1.5)
        await asyncio.sleep(0.08)
    for attempt in range(2):
        pre_keys = await cdp.eval(dom.CONNECTOR_KEYS) or []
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
                await cdp.eval(dom.CLICK_CONNECTOR)
            await asyncio.sleep(0.12)
        if matched_pt:
            await _click(cdp, matched_pt, profile="menu")
            mount_deadline = monotonic() + 0.45
            while monotonic() < mount_deadline:
                mounted, residual_body = _pill_state(await cdp.eval(_inspect_connector_pill_js(connector_name)))
                if mounted:
                    if residual_body.strip() == "@":
                        mounted, residual_body = await _strip_stray_at_after_pill(cdp, connector_name)
                    if mounted and not residual_body.strip():
                        result.connector_activated = True
                        return
                    break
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
    raw = await cdp.eval(dom.READ_EDITOR_BODY)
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
        paste_res = await cdp.eval(dom.paste_js(norm))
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
    last_body: str | None = None
    for _ in range(4):
        body_after = await _read_editor_body(cdp, connector_name)
        last_body = body_after
        if body_after is not None and _body_matches_expected(body_after, norm):
            result.input_method = "chunked_insert_text"
            return
        await asyncio.sleep(0.05)
    head_preview = repr((last_body or "")[:60])
    raise CdpError(
        f"Chunked prompt insertion verification failed "
        f"(hasPill={last_body is not None}, actualLen={len(last_body or '')}, "
        f"expectedLen={len(norm)}, head={head_preview})"
    )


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
    written_text = prompt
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
        written_text = text_to_write
        await _insert_prompt_text(cdp, text_to_write, result, connector_name=connector_name)
    else:
        if submit_state is not None:
            submit_state["in_progress"] = True
        focused = await cdp.eval(dom.SELECT_EDITOR)
        if not focused:
            raise CdpError("Cannot focus Gemini editor")
        await _insert_prompt_text(cdp, prompt, result)
    if await _edit_retry.trim_trailing_punctuation_before_send(
        cdp,
        written_text,
        press_key_fn=_press_key,
        focus_end_fn=_focus_after_pill,
        read_body_fn=lambda: _read_editor_body(cdp, connector_name),
    ):
        await _human_sleep(0.15, 0.30)
    await _human_sleep(0.45, 0.90)
    return connector_name


async def _try_edit_prompt_retry(
    cdp, pool, result: GeminiWebResult, *, cur_task_id: str, submit_state: dict[str, bool], retry_reason: str,
) -> tuple[bool, str]:
    return await _edit_retry.try_edit_prompt_retry(
        cdp, pool, result, cur_task_id=cur_task_id, submit_state=submit_state, retry_reason=retry_reason,
        prev_rid=result.rid or None, prev_rcid=result.rcid or None, click_fn=_click, press_key_fn=_press_key,
        human_sleep_fn=_human_sleep, check_fn=_check, reset_retry_result_fn=_reset_retry_result,
        clear_turn_fn=clear_net_tap_turn, begin_turn_fn=begin_net_tap_turn,
    )


async def _dispatch_submission(cdp, task_id, connector_name, pool, result) -> None:
    turn = await begin_net_tap_turn(cdp, task_id)
    _check(turn)
    if not turn.get("ok"):
        raise CdpError("Cannot start network tap turn")
    for _ in range(40):
        point = await cdp.eval(dom.SEND_POINT)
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


async def _enter(cdp, *, jitter: bool = False) -> bool:
    if await cdp.eval(dom.FOCUS_EDITOR):
        if jitter:
            await _human_sleep(0.06, 0.16)
        await _press_key(cdp, "Enter", 13, jitter=jitter)
        return True
    return False


async def _read_turn(cdp: CdpSession, task_id: str, *, summary_only: bool) -> dict[str, Any]:
    return await read_net_tap_turn(cdp, task_id, summary_only=summary_only)


async def _download(cdp, result, count):
    root = Path(tempfile.mkdtemp(prefix="gemini-web-"))
    try:
        for index in range(count):
            sub = root / f"item_{index}"
            sub.mkdir(parents=True, exist_ok=True)
            await cdp.send("Browser.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(sub)})
            point = await cdp.eval(dom.download_point_js(index))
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


async def _poll_mcp_approval_card(
    cdp: CdpSession,
    batched: dict[str, Any] | None,
    *,
    fresh: bool,
) -> dict[str, Any] | None:
    if batched is not None:
        raw_card = batched.get("mcpCard")
        return raw_card if isinstance(raw_card, dict) and raw_card.get("found") else None
    try:
        return await _detect_mcp_approval_card(cdp, include_last=fresh)
    except Exception:
        return None


async def _handle_mcp_approval_tick(
    cdp: CdpSession,
    *,
    task_id: str,
    mcp_card: dict[str, Any],
    fresh: bool,
    now: float,
    auto_approve: bool,
    turn_done: bool,
    state_maps: dict[str, dict[str, Any]],
    progress_state: dict[str, Any],
    emit: Any,
    on_progress: Any,
    on_event: Any,
) -> tuple[bool, bool]:
    """Advance MCP approval card state machine; returns (changed_activity, reset_turn_text)."""
    fp = str(mcp_card.get("fingerprint") or "").strip() or "mcp-card"
    first_seen_map: dict[str, float] = state_maps["first_seen"]
    delay_map: dict[str, float] = state_maps["delay"]
    last_click_map: dict[str, float] = state_maps["last_click"]
    clicks_map: dict[str, int] = state_maps["clicks"]
    reset_fps: set[str] = state_maps["tap_reset"]

    def _publish(phase: str, msg: str) -> None:
        progress_state["phase"] = phase
        progress_state["msg"] = msg
        progress_state["at"] = now
        emit(on_progress, msg)

    reset_turn_text = False
    if turn_done and fp not in reset_fps:
        try:
            reset_res = await begin_net_tap_turn(cdp, task_id)
        except Exception:
            reset_res = None
        if isinstance(reset_res, dict) and reset_res.get("ok"):
            reset_fps.add(fp)
            reset_turn_text = True

    if fp not in first_seen_map:
        first_seen_map[fp] = now
        delay_map[fp] = random.uniform(_MCP_APPROVAL_DELAY_MIN_S, _MCP_APPROVAL_DELAY_MAX_S)
        progress_state["last_event_at"] = now
        emit(on_event, now)
        wait_msg = (
            "Gemini Web 检测到工具授权卡片，等待确认..."
            if auto_approve
            else "Gemini Web 检测到工具授权卡片，请在浏览器中手动确认..."
        )
        _publish(f"mcp_wait:{fp}", wait_msg)
        return True, reset_turn_text
    if not auto_approve:
        manual_phase = f"mcp_manual:{fp}"
        if progress_state["phase"] != manual_phase:
            _publish(manual_phase, "Gemini Web 检测到工具授权卡片，请在浏览器中手动确认...")
        return reset_turn_text, reset_turn_text

    attempts = clicks_map.get(fp, 0)
    first_seen = first_seen_map[fp]
    required_delay = delay_map.get(fp, _MCP_APPROVAL_DELAY_MAX_S)
    last_click = last_click_map.get(fp, 0.0)
    if attempts >= _MCP_APPROVAL_MAX_ATTEMPTS:
        cap_phase = f"mcp_cap:{fp}"
        if progress_state["phase"] != cap_phase:
            _publish(cap_phase, "Gemini Web 工具授权卡片自动点击已达上限，请在浏览器中手动确认...")
        return reset_turn_text, reset_turn_text
    if now - first_seen < required_delay or (attempts > 0 and now - last_click < _MCP_APPROVAL_COOLDOWN_S):
        return reset_turn_text, reset_turn_text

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
    clicked_ok = bool(isinstance(click_res, dict) and (click_res.get("cdpClicked") or click_res.get("domClicked")))
    clicks_map[fp] = next_attempt
    last_click_map[fp] = now
    if not clicked_ok:
        return reset_turn_text, reset_turn_text

    progress_state["last_event_at"] = now
    emit(on_event, now)
    _publish(f"mcp_approved:{fp}:{next_attempt}", "Gemini Web 已自动允许 MCP 工具调用...")
    return True, reset_turn_text


async def _poll_stream_snapshot(
    cdp: CdpSession,
    task_id: str,
    baseline: int,
) -> dict[str, Any] | None:
    """Batch turn summary + page state + MCP approval card check into 1 CDP eval."""
    if not is_net_tap_enabled():
        return None
    turn_expr = build_read_net_tap_turn_expr(task_id, summary_only=True)
    expr = dom.stream_snapshot_js(turn_expr, baseline)
    res = await cdp.eval(expr, timeout=5.0)
    return res if isinstance(res, dict) else None


def _valid_response_count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


async def _poll_empty_recheck_snapshot(
    cdp: CdpSession, task_id: str, baseline: int, *, result: GeminiWebResult | None = None,
) -> dict[str, Any]:
    if is_net_tap_enabled():
        turn_expr = build_read_net_tap_turn_expr(task_id, summary_only=True)
        expr = dom.empty_recheck_snapshot_js(turn_expr, baseline)
        try:
            snapshot = await cdp.eval(expr, timeout=5.0)
        except Exception:
            return {}
        if not isinstance(snapshot, dict):
            return {}
        if result is not None and isinstance(snapshot.get("state"), dict):
            _apply_state_to_result(snapshot["state"], result)
        return snapshot

    try:
        state = await _state(cdp, result or GeminiWebResult(False, ""))
    except (_LoginRequired, RateLimitedError):
        raise
    except Exception:
        state = None
    try:
        turn = await _read_turn(cdp, task_id, summary_only=True)
    except Exception:
        turn = None
    dom_text = ""
    card = None
    count = _valid_response_count(state.get("count")) if isinstance(state, dict) else None
    fresh = count is not None and count > baseline
    if isinstance(state, dict) and not (fresh and state.get("dom_error_ui")):
        if fresh and _safe_int(state.get("last_text_len")) > 0:
            try:
                dom_text = await cdp.eval(_READ_LAST_DOM_TEXT)
            except Exception:
                pass
        try:
            card = await _detect_mcp_approval_card(cdp, include_last=fresh)
        except Exception:
            pass
    return {"state": state, "turn": turn, "domText": dom_text, "mcpCard": card}


def _classify_empty_recheck(
    snapshot: dict[str, Any], baseline: int, prior_thoughts_len: int,
) -> Literal["recovered", "safe_to_retry", "unknown"]:
    state = snapshot.get("state")
    turn = snapshot.get("turn")
    valid_turn = (
        isinstance(turn, dict)
        and not turn.get("error")
        and not turn.get("disabled")
        and turn.get("installed") is not False
        and turn.get("found") is not False
    )
    if valid_turn and (
        _safe_int(turn.get("textLength")) > 0
        or _safe_int(turn.get("thoughtsLength")) > prior_thoughts_len
    ):
        return "recovered"
    if not isinstance(state, dict):
        return "unknown"
    count = _valid_response_count(state.get("count"))
    fresh = count is not None and count > baseline
    if not (fresh and state.get("dom_error_ui")):
        raw = snapshot.get("domText")
        text = raw.strip() if isinstance(raw, str) else ""
        hint = str(state.get("status_hint") or "").strip()
        if (
            state.get("generating")
            or state.get("loading_ui")
            or (fresh and text and not _DOM_INLINE_ERROR_RE.match(text))
            or (fresh and _safe_int(state.get("media")) > 0)
            or (fresh and hint and not _GENERIC_STATUS_HINT_RE.match(hint))
            or snapshot.get("mcpCard")
        ):
            return "recovered"
    if count is None:
        return "unknown"
    return "safe_to_retry"


def _emit(cb: Any, *args: Any) -> None:
    if callable(cb):
        try:
            cb(*args)
        except Exception:
            return


def _should_stop_on_exit(submitted: bool, aborted_err: bool, result: GeminiWebResult) -> bool:
    if not submitted or (not aborted_err and result.status == "stalled" and result.zero_signal_retried):
        return False
    return aborted_err or result.status in ("cancelled", "stalled", "timeout")


def _reset_retry_result(result: GeminiWebResult) -> None:
    result.status = "ok"
    result.error = ""
    result.text = ""
    result.thoughts = ""
    result.rid = ""
    result.rcid = ""
    result.protocol = ""
    result.first_signal_s = None
    result.first_text_s = None


def _record_first_response_times(
    result: GeminiWebResult,
    stream_start: float,
    now: float,
    *,
    has_signal: bool,
    has_text: bool,
) -> None:
    if result.first_signal_s is None and has_signal:
        result.first_signal_s = max(0.0, now - stream_start)
    if result.first_text_s is None and has_text:
        result.first_text_s = max(0.0, now - stream_start)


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
                  files=None, download_media=False, timeout_s=0.0,
                  target_url: str = "",
                  cancel_event: asyncio.Event | None = None,
                  on_progress: Any = None, on_event: Any = None, on_text: Any = None,
                  on_model_applied: Any = None) -> GeminiWebResult:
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
            resume_by_url = not new_chat and _is_resumable_chat_url(target_url)
            async with self.pool.lease_tab(
                tab_id, new_chat, strict_affinity=bool(tab_id and not new_chat and not resume_by_url)
            ) as lease:
                cdp = lease.cdp
                result.tab_id = lease.tab_id
                submit_state = {"in_progress": False, "submitted": False}
                aborted_err = False
                tmp_prompt_file: Path | None = None
                try:
                    was_dirty, reset, reason = _resolve_tab_reset_state(
                        self.pool, lease.tab_id, tab_id, new_chat, resume_by_url,
                    )
                    if reason:
                        result.tab_reset_reason = reason
                    did_load = await _ready(lease, self.config, result, reset, force_reload=was_dirty,
                                            target_url=target_url if resume_by_url else "")
                    if did_load:
                        self._tab_modes.pop(lease.tab_id, None)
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
                        and not did_load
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
                    attempt_stream_start = monotonic()
                    _emit(on_progress, "已发送至 Gemini Web，等待响应...")
                    _emit(on_event, attempt_stream_start)
                    connector_name, _ = _split_connector_prefix(prompt)

                    async def _stream_guarded(tid: str, *, active_connector: str | None = None, stream_start_ts: float | None = None) -> None:
                        try:
                            await self._stream(
                                cdp, tid, result, baseline, download_media, cancel_event,
                                connector_name=active_connector, stream_start_ts=stream_start_ts,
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

                    async def _resubmit_turn(reason: Literal["zero_signal_stall", "empty_response"]) -> None:
                        nonlocal cur_task_id
                        await clear_net_tap_turn(cdp, cur_task_id)
                        cur_task_id = uuid.uuid4().hex
                        _reset_retry_result(result)
                        if reason == "zero_signal_stall":
                            result.zero_signal_fresh = True
                        self.pool.check_cooldown()
                        submit_state["in_progress"] = True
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
                        submit_state["in_progress"] = False
                        if reason == "zero_signal_stall":
                            result.zero_signal_retried = True
                        else:
                            result.empty_retried = True
                        self.pool.mark_sent()

                    await _stream_guarded(cur_task_id, active_connector=connector_name)
                    retry_reason = ""
                    if (
                        result.status == "ok"
                        and _is_canned_refusal(result.text, connector_activated=result.connector_activated)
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
                            if await _sleep_or_cancel(0.25, cancel_event, check_event=False):
                                result.status = "cancelled"
                                break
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
                                edited_ok, cur_task_id = await _try_edit_prompt_retry(
                                    cdp, self.pool, result, cur_task_id=cur_task_id,
                                    submit_state=submit_state, retry_reason="zero_signal_stall",
                                )
                                if not edited_ok:
                                    baseline = int(st_after_stop.get("count", baseline) or 0)
                                    await _resubmit_turn("zero_signal_stall")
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
                        if await _sleep_or_cancel(delay, cancel_event, check_event=False):
                            result.status = "cancelled"
                        if result.status != "cancelled":
                            did_retry = False
                            resumed_orig = False
                            skip_retry = False
                            first_attempt_diag = list(result.net_tap_diag or [])[-12:]
                            async with self.pool.send_lock:
                                await self.pool.wait_pacing()
                                if retry_reason == "empty_response":
                                    snapshot = await _poll_empty_recheck_snapshot(
                                        cdp, cur_task_id, baseline, result=result,
                                    )
                                    decision = _classify_empty_recheck(snapshot, baseline, prior_thoughts_len)
                                    if decision == "recovered":
                                        result.status, result.error, resumed_orig = "ok", "", True
                                    elif decision == "unknown":
                                        result.net_tap_diag.append("empty_recheck:unknown_skip_retry")
                                        skip_retry = True
                                edited_ok = False
                                if not resumed_orig and not skip_retry:
                                    try:
                                        await _try_stop_generation(cdp, check_state=True)
                                    except Exception:
                                        pass
                                    edited_ok, cur_task_id = await _try_edit_prompt_retry(
                                        cdp, self.pool, result, cur_task_id=cur_task_id,
                                        submit_state=submit_state, retry_reason=retry_reason,
                                    )
                                    if edited_ok:
                                        did_retry = True
                                retry_pt = None if resumed_orig or skip_retry or edited_ok else await cdp.eval(dom.retry_point_js(baseline))
                                if retry_pt:
                                    cur_task_id = await _edit_retry.click_redo_button_retry(
                                        cdp, self.pool, result, retry_pt=retry_pt, cur_task_id=cur_task_id,
                                        submit_state=submit_state, retry_reason=retry_reason, click_fn=_click,
                                        human_sleep_fn=_human_sleep, check_fn=_check,
                                        reset_retry_result_fn=_reset_retry_result,
                                        clear_turn_fn=clear_net_tap_turn, begin_turn_fn=begin_net_tap_turn,
                                    )
                                    did_retry = True
                                elif (
                                    not resumed_orig
                                    and not skip_retry
                                    and not edited_ok
                                    and retry_reason == "empty_response"
                                    and not files
                                    and tmp_prompt_file is None
                                ):
                                    st_cur = None
                                    try:
                                        st_cur = await _state(cdp, result)
                                    except (_LoginRequired, RateLimitedError):
                                        raise
                                    except Exception:
                                        st_cur = None
                                    if isinstance(st_cur, dict) and st_cur.get("count") is not None:
                                        baseline = int(st_cur.get("count", baseline) or baseline)
                                    await _resubmit_turn("empty_response")
                                    did_retry = True
                            if resumed_orig:
                                _emit(on_progress, "原请求已恢复输出，继续等待完成...")
                                await _stream_guarded(cur_task_id, active_connector=connector_name, stream_start_ts=attempt_stream_start)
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
                    if result.status == "ok" and _is_canned_refusal(result.text, connector_activated=result.connector_activated):
                        result.status = "refused"
                        any_retried = result.refusal_retried or result.zero_signal_retried or result.empty_retried
                        result.error = f"Gemini Web 返回模型套话或无工具拒答{'（已安全重试 1 次仍被拒答）' if any_retried else ''}"
                    elif result.status == "empty_response" and result.empty_retried:
                        result.error = "Gemini Web 返回空响应或异常中止（已自动重试 1 次仍无内容）"
                    if result.status in ("cancelled", "stalled", "refused", "empty_response"):
                        self.pool.mark_dirty(lease.tab_id)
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
                        if _should_stop_on_exit(submit_state["submitted"], aborted_err, result):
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
        *, connector_name: str | None = None, stream_start_ts: float | None = None,
        on_progress: Any = None, on_event: Any = None, on_text: Any = None,
    ):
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

        now_init = monotonic()
        prev, stream_start = (0, 0, 0, ""), (now_init if stream_start_ts is None else stream_start_ts)
        changed, fallback_at, pending = now_init, now_init + 1.5, True
        empty_dead_since = dom_settled_since = zero_signal_since = None
        last_progress_phase = last_progress_msg = ""
        last_progress_at = 0.0
        last_event_at = 0.0
        last_emitted_text_len = 0
        mcp_card_first_seen: dict[str, float] = {}
        mcp_card_delay: dict[str, float] = {}
        mcp_card_last_click: dict[str, float] = {}
        mcp_card_clicks: dict[str, int] = {}
        mcp_card_tap_reset: set[str] = set()
        while True:
            if cancel_event is not None and cancel_event.is_set():
                result.status = "cancelled"
                return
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
            mcp_card = await _poll_mcp_approval_card(cdp, batched, fresh=fresh)
            has_text = bool(result.text) or text_len > 0
            _record_first_response_times(result, stream_start, now, has_signal=bool(has_real_output or meaningful_hint or mcp_card), has_text=has_text)
            text_done = bool(turn.get("done") and (has_text or media))
            media_only_done = bool(fresh and media > 0 and not has_text and (turn.get("end") or turn.get("done")))
            if (text_done or media_only_done) and not generating and not mcp_card:
                await _hydrate_full_if_needed(turn, text_len, thoughts_len)
                if download_media and fresh and state.get("downloads"):
                    # The download policy applies to the entire browser context.
                    async with self.pool.download_lock:
                        await _download(cdp, result, state["downloads"])
                return
            if mcp_card:
                empty_dead_since = None
                progress_state = {
                    "phase": last_progress_phase,
                    "msg": last_progress_msg,
                    "at": last_progress_at,
                    "last_event_at": last_event_at,
                }
                touched, reset_text = await _handle_mcp_approval_tick(
                    cdp,
                    task_id=task_id,
                    mcp_card=mcp_card,
                    fresh=fresh,
                    now=now,
                    auto_approve=bool(getattr(self.config, "auto_approve_mcp", True)),
                    turn_done=bool(turn.get("done")),
                    state_maps={
                        "first_seen": mcp_card_first_seen,
                        "delay": mcp_card_delay,
                        "last_click": mcp_card_last_click,
                        "clicks": mcp_card_clicks,
                        "tap_reset": mcp_card_tap_reset,
                    },
                    progress_state=progress_state,
                    emit=_emit,
                    on_progress=on_progress,
                    on_event=on_event,
                )
                last_progress_phase = progress_state["phase"]
                last_progress_msg = progress_state["msg"]
                last_progress_at = progress_state["at"]
                last_event_at = progress_state["last_event_at"]
                if touched:
                    changed = now
                if reset_text:
                    result.text = ""
                    last_emitted_text_len = 0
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
                        _record_first_response_times(result, stream_start, dom_settled_since or now, has_signal=True, has_text=True)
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
                result.connector_activated is not False and turn.get("sawRequest")
                and not has_real_output and not meaningful_hint and not mcp_card and not mcp_card_clicks
                and last_dom_text_len == 0 and (generating or loading_ui or chunk_count > 0)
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
                    retried = bool(result.zero_signal_retried)
                    if not retried:
                        result.zero_signal_fresh = bool(fresh)
                    result.status = "stalled" if retried else "zero_signal_stall"
                    prefix = "Gemini Web 重试后仍零输出停滞超过" if retried else "Gemini Web 零输出停滞超过"
                    result.error = f"{prefix} {int(zero_signal_s)}s"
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
