"""One-shot Gemini Web submissions over a leased CDP session."""
from __future__ import annotations

import asyncio
import json
import re
import tempfile
import uuid
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic
from typing import Literal
from urllib.parse import urlparse

from .cdp_client import CdpError, CdpSession
from .chrome_pool import APP_URL, ChromePoolConfig, ChromeTabPool, RateLimitedError, TabLease
from .net_tap import begin_net_tap_turn, clear_net_tap_turn, install_net_tap, read_net_tap_turn


@dataclass
class GeminiWebResult:
    ok: bool
    text: str
    thoughts: str = ""
    status: Literal["ok", "rate_limited", "login_required", "stalled", "timeout", "cancelled", "error"] = "ok"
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
    return e.contains(document.elementFromPoint(x,y)) ? {x,y} : null;
};
"""


def _js(body: str) -> str:
    return "(() => {" + _DOM + body + "})()"


_STATE = _js(r"""
const alert = first('[role=alert], .error-message, .response-error')?.innerText || '';
const signIn = !box && (first('a[href*="accounts.google.com/ServiceLogin"], a[href*="accounts.google.com/signin"], button[aria-label="Sign in"], button[aria-label="登录"]')
    || [...document.querySelectorAll('button,a')].some(e => visible(e) && /^(sign in|登录)$/i.test(e.innerText.trim())));
return {
    url: location.href,
    ready: document.readyState === 'complete' && !!box && location.hostname === 'gemini.google.com',
    login: location.hostname === 'accounts.google.com',
    sign_in_prompt: !!signIn,
    rate_limited: /rate_limited|too many requests|rate limit|HTTP\s*(403|429)|请求过于频繁|达到.*上限/i.test(alert),
    nonempty: !!(box?.value ?? box?.innerText ?? '').trim(),
    count: responses.length,
    media: last?.querySelectorAll('generated-image, generated-video, .markdown img[src], video, audio').length || 0,
    downloads: downloads().length,
    generating: !!first('button.stop-button, button[aria-label*="Stop response" i], button[aria-label*="停止回答"]')
};
""")
_MODE = """
const trigger = first('button.input-area-switch, button[data-test-id="bard-mode-menu-button"], button[data-test-id="model-switcher"], model-switcher button, button[aria-label*="model" i], button[aria-label*="模型"], button[aria-label*="模式"]');
const matches = e => e && pattern.test(e.innerText || e.getAttribute('aria-label') || '');
"""
_LEVELS = {"low": r"\bFast\b|快速", "medium": r"\bThinking\b|思考", "high": r"\bPro\b|专业"}
_LIMIT = re.compile(r"HTTP\s*(?:403|429)|status[^0-9]{0,8}(?:403|429)|rate[_ -]limited|too many requests", re.I)
_NEW_CHAT_PATH_RE = re.compile(r"(?:/u/\d+)?/app/?$")
_DOWNLOAD_FILE_TIMEOUT_S = 30.0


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


async def _state(cdp, result):
    state = await cdp.eval(_STATE)
    if not isinstance(state, dict):
        raise CdpError("Execution context unavailable")
    result.url = state.get("url") or result.url
    _check(state)
    return state


async def _ready(lease: TabLease, cfg, result, new_chat):
    cdp = lease.cdp
    try:
        state = await _state(cdp, result)
    except CdpError as exc:
        if "context" not in str(exc).lower() or _LIMIT.search(str(exc)):
            raise
        state = {}
    navigated = False
    if new_chat and lease.reused:
        nav = await cdp.send("Page.navigate", {"url": APP_URL})
        _check(nav)
        if nav.get("errorText"):
            raise CdpError(nav["errorText"])
        navigated = True
        state = {}
    for attempt in range(2):
        if attempt or navigated or cfg.idle_reload_s <= 0 or lease.idle_seconds <= cfg.idle_reload_s:
            deadline = monotonic() + 10
            while True:
                if state.get("ready") and (not new_chat or _is_new_chat_url(result.url)):
                    installed = await install_net_tap(cdp)
                    _check(installed)
                    if not installed.get("installed"):
                        raise CdpError(installed.get("error") or "Network tap unavailable")
                    return
                if monotonic() >= deadline:
                    break
                await asyncio.sleep(0.2)
                try:
                    state = await _state(cdp, result)
                except CdpError as exc:
                    if "context" not in str(exc).lower() or _LIMIT.search(str(exc)):
                        raise
        if not attempt:
            if state.get("sign_in_prompt"):
                raise _LoginRequired("Gemini sign-in required")
            _check(await cdp.send("Page.reload", {"ignoreCache": False}))
            state = {}
    if state.get("sign_in_prompt"):
        raise _LoginRequired("Gemini sign-in required")
    raise TimeoutError("Gemini editor did not become ready")


async def _select_level(cdp, level, result):
    if level in ("", "auto", "follow_web"):
        return
    if level in _LEVELS:
        script = "const pattern = new RegExp(" + json.dumps(_LEVELS[level]) + ",'i');" + _MODE
        try:
            change = await cdp.eval(_js(script + """
                if (matches(trigger)) return 'selected';
                if (!trigger) return 'missing';
                trigger.click();
                return 'opened';
            """))
            if change == "opened":
                await asyncio.sleep(0.25)
                picked = await cdp.eval(_js(script + """
                    const item = [...document.querySelectorAll(
                        '[role=menuitem], [role=menuitemradio], [role=option], button[data-test-id*="mode-option"]'
                    )].find(e => visible(e) && matches(e));
                    if (item) { item.click(); return true; }
                    if (trigger?.getAttribute('aria-expanded') === 'true') trigger.click();
                    return false;
                """))
                if not picked:
                    for kind in ("keyDown", "keyUp"):
                        await cdp.send("Input.dispatchKeyEvent", {
                            "type": kind, "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27,
                        })
                await asyncio.sleep(0.25)
            if await cdp.eval(_js(script + "return !!matches(trigger);")) is True:
                result.thinking_level_applied = level
                return
        except CdpError as exc:
            if _LIMIT.search(str(exc)):
                raise
    result.thinking_level_warning = f"Could not confirm Gemini mode for {level}"


async def _click(cdp, point):
    if not point:
        raise CdpError("Button unavailable or obscured")
    await cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", **point})
    for kind in ("mousePressed", "mouseReleased"):
        await cdp.send("Input.dispatchMouseEvent", {
            "type": kind, **point, "button": "left", "clickCount": 1,
        })


async def _submit(cdp, task_id, prompt, pool, result):
    turn = await begin_net_tap_turn(cdp, task_id)
    _check(turn)
    if not turn.get("ok"):
        raise CdpError("Cannot start network tap turn")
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
    await cdp.send("Input.insertText", {"text": prompt})
    await asyncio.sleep(0.15)
    for _ in range(40):
        point = await cdp.eval(_js("""
            return point(first('button.send-button, button[data-test-id="send-button"], button[aria-label="Send message"], button[aria-label="Send"], button[aria-label="发送消息"], button[aria-label="发送"], button[aria-label="傳送"], button[aria-label="送信"]'));
        """))
        if point:
            pool.check_cooldown()
            await _click(cdp, point)
            return
        await _state(cdp, result)
        await asyncio.sleep(0.25)
    raise CdpError("Send button unavailable")


async def _enter(cdp):
    if await cdp.eval(_js("if (!box) return false; box.focus(); return document.activeElement === box;")):
        for kind in ("keyDown", "keyUp"):
            await cdp.send("Input.dispatchKeyEvent", {
                "type": kind, "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13,
            })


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
            await _click(cdp, point)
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


class GeminiWebDriver:
    def __init__(self, pool: ChromeTabPool | None = None, config: ChromePoolConfig | None = None):
        self.pool = pool or ChromeTabPool(config)
        self.config = config or self.pool.config

    async def ask(self, prompt, *, thinking_level="low", new_chat=False, tab_id=None,
                  files=None, download_media=False, timeout_s=180.0, reuse_chat_limit: str | None = None,
                  cancel_event: asyncio.Event | None = None) -> GeminiWebResult:
        start = monotonic()
        result = GeminiWebResult(False, "")
        task_id = uuid.uuid4().hex

        async def run():
            async with self.pool.lease_tab(tab_id, new_chat) as lease:
                cdp = lease.cdp
                result.tab_id = lease.tab_id
                try:
                    reset = new_chat
                    if reuse_chat_limit is not None and not tab_id:
                        reset = self.pool.decide_new_chat(lease.tab_id, reuse_chat_limit, False)
                    await _ready(lease, self.config, result, reset)
                    await _select_level(cdp, thinking_level, result)
                    if files:
                        upload = await cdp.set_file_input_files(
                            'input[type="file"]', [str(Path(f).resolve()) for f in files]
                        )
                        _check(upload)
                        if not upload.get("ok"):
                            raise CdpError(upload.get("reason") or "Upload failed")
                    async with self.pool.send_lock:
                        await self.pool.wait_pacing()
                        baseline = (await _state(cdp, result)).get("count", 0)
                        await _submit(cdp, task_id, prompt, self.pool, result)
                        self.pool.mark_sent()
                    await self._stream(cdp, task_id, result, baseline, download_media, cancel_event)
                    if result.status == "ok":
                        self.pool.record_turn(lease.tab_id, reset)
                except Exception as exc:
                    if isinstance(exc, RateLimitedError) or _LIMIT.search(str(exc)):
                        if not isinstance(exc, RateLimitedError) or exc.remaining_s == 0:
                            self.pool.trigger_cooldown(str(exc))
                        result.status, result.error = "rate_limited", str(exc)
                    else:
                        raise
                finally:
                    await clear_net_tap_turn(cdp, task_id)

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
            result.status, result.error = "rate_limited", str(exc)
        except _LoginRequired as exc:
            result.status, result.error = "login_required", str(exc)
        except TimeoutError as exc:
            result.status, result.error = "timeout", str(exc) or "Gemini request timed out"
        except Exception as exc:
            result.error = str(exc)
            if _LIMIT.search(result.error):
                self.pool.trigger_cooldown(result.error)
                result.status = "rate_limited"
            else:
                result.status = "error"
        result.ok = result.status == "ok"
        result.elapsed_s = monotonic() - start
        return result

    async def _stream(self, cdp: CdpSession, task_id, result, baseline, download_media, cancel_event):
        prev = (0, 0, 0)
        changed = monotonic()
        fallback_at = changed + 0.95
        pending = True
        while True:
            if cancel_event is not None and cancel_event.is_set():
                result.status = "cancelled"
                return
            turn = await read_net_tap_turn(cdp, task_id)
            _check(turn)
            if turn.get("incomplete") or turn.get("found") is False:
                raise CdpError(turn.get("error") or "Network tap lost or incomplete")
            if turn.get("error"):
                # Allow brief WebChannel reconnect grace for non-403/429 transient errors.
                err_age = turn.get("errorAgeMs")
                if not isinstance(err_age, (int, float)) or err_age == 0 or err_age >= 3000:
                    raise CdpError(turn["error"])
            state = await _state(cdp, result)
            for key in ("text", "thoughts", "protocol", "cid", "rid", "rcid"):
                val = turn.get(key)
                if val:
                    setattr(result, key, val)
            result.source = "net_tap"
            fresh = state.get("count", 0) > baseline
            media = state.get("media", 0) if fresh else 0
            cur = (len(result.text), len(result.thoughts), media)
            now = monotonic()
            if cur != prev:
                prev, changed = cur, now
            text_done = bool(turn.get("done") and (result.text or media))
            media_only_done = bool(fresh and media > 0 and not result.text and (turn.get("end") or turn.get("done")))
            if (text_done or media_only_done) and not state.get("generating"):
                if download_media and fresh and state.get("downloads"):
                    # The download policy applies to the entire browser context.
                    async with self.pool.download_lock:
                        await _download(cdp, result, state["downloads"])
                return
            stall_s = self.config.stall_timeout_s
            if not (result.text or media):
                stall_s = max(self.config.no_output_stall_s, stall_s + 60.0)
            if now - changed >= stall_s:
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
                    self.pool.check_cooldown()
                    await _enter(cdp)
                    self.pool.mark_sent()
            await asyncio.sleep(min(0.25, fallback_at - now) if pending else 0.25)
