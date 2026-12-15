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
from typing import Any, Literal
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
    model_applied: str = ""
    model_warning: str = ""
    retry_after_sec: float | None = None


_HEAVY = re.compile(
    r"评审|盲审|审计|架构|排错|根因|严格检查|深度分析|推导|证明|重构方案|对比权衡|"
    r"code\s*review|blind\s*review|audit|architecture|root\s*cause|deep\s*analysis|proof", re.I,
)
_ROUTES = {"light": ("hydrogen", "medium"), "standard": ("neon", "medium"), "heavy": ("carbon", "high")}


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
        await asyncio.sleep(0.35)
        menu = await self.cdp.eval(_READ_MODELS)
        if not menu["models"]:
            raise CdpError("未读取到 Gemini 模型选项")
        return menu

    async def levels(self):
        if not await self.cdp.eval(_OPEN_THINKING):
            return []
        self.depth = 2
        await asyncio.sleep(0.35)
        return await self.cdp.eval(_READ_LEVELS)

    async def pick(self, item):
        if not await self.cdp.eval(_pick_script(item)):
            raise CdpError("选项已失效或上锁")
        await asyncio.sleep(0.35)

    async def close(self):
        try:
            for _ in range(self.depth):
                for kind in ("keyDown", "keyUp"):
                    await self.cdp.send("Input.dispatchKeyEvent", {
                        "type": kind, "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27,
                    }, timeout=1.0)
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


def _model_label(item):
    return item["title"] if item["isWebAuto"] else item["subtitle"] or item["label"]


def _choose_model(models, target, result, *, strict: bool = False):
    key = target.casefold()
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
                match = exact[0] if len(exact) == 1 else None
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
    available = [m for m in reversed(models) if not m["locked"]]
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
            info = await menu.models()
        selected = next((m for m in info["models"] if m["selected"]), None)
        if selected:
            result.model_applied = _model_label(selected)
        expected_id = model.get("testId") or ""
        if strict_model:
            confirmed = bool(expected_id and selected and selected.get("testId") == expected_id)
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
        if choice and not choice["selected"]:
            await menu.pick(choice)
            # A selection can close either just the submenu or both menus.
            levels = await cdp.eval(_READ_LEVELS)
            if not levels:
                await menu.models()
                levels = await menu.levels()
        if choice and any(x["selected"] and x["level"] == target_effort for x in levels):
            result.thinking_level_applied = target_effort
        else:
            result.thinking_level_warning = f"无法确认思考等级 {target_effort}"
    except CdpError as exc:
        if _LIMIT.search(str(exc)) or (strict_model and not model_confirmed):
            raise
        if not result.model_applied:
            result.model_warning = "，".join(filter(None, (result.model_warning, str(exc))))
        result.thinking_level_warning = f"无法确认思考等级 {target_effort}（{exc}）"
    finally:
        await menu.close()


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
        self._tab_modes: dict[str, tuple[str, str, str]] = {}

    async def ask(self, prompt, *, thinking_level="auto", model="auto", new_chat=False, tab_id=None,
                  complexity=None, skip_if_followup=None, strict_model: bool = False,
                  files=None, download_media=False, timeout_s=180.0, reuse_chat_limit: str | None = None,
                  cancel_event: asyncio.Event | None = None) -> GeminiWebResult:
        start = monotonic()
        result = GeminiWebResult(False, "")
        task_id = uuid.uuid4().hex
        if skip_if_followup is None:
            skip_if_followup = (str(model or "").strip().lower() in ("", "auto")
                                and str(thinking_level or "").strip().lower() in ("", "auto", "follow_web"))
        if complexity is None:
            route = resolve_gemini_web_route(prompt, explicit_model=model, explicit_effort=thinking_level)
            model, thinking_level, complexity = route["model"], route["effort"], route["complexity"]

        async def run():
            async with self.pool.lease_tab(tab_id, new_chat) as lease:
                cdp = lease.cdp
                result.tab_id = lease.tab_id
                try:
                    reset = new_chat
                    if reuse_chat_limit is not None and not tab_id:
                        reset = self.pool.decide_new_chat(lease.tab_id, reuse_chat_limit, False)
                    await _ready(lease, self.config, result, reset)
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
                        rem = (
                            exc.remaining_s
                            if (isinstance(exc, RateLimitedError) and exc.remaining_s > 0)
                            else self.pool.cooldown_remaining_s()
                        )
                        result.retry_after_sec = round(float(rem), 1) if rem and rem > 0 else None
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
