"""Native Gemini Web engine runner for MultiEngineManager (read-only consultation)."""
from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

from ..gemini_web import (
    DEFAULT_CDP_PORT,
    CdpSession,
    ChromePoolConfig,
    ChromeTabPool,
    GeminiWebDriver,
    bring_chrome_to_front,
    find_chrome_executable,
    get_cdp_version,
    list_gemini_tabs,
    probe_mode_menu,
    resolve_gemini_web_route,
    restart_chrome,
)
from .config import _sanitize_config

_DRIVER_LOOP: asyncio.AbstractEventLoop | None = None
_DRIVER_LOCK: asyncio.Lock | None = None
_DRIVER: GeminiWebDriver | None = None
_STATE_LOCK = threading.Lock()
_FALLBACK_PROBES: dict[int, int] = {}
_FALLBACK_PROBE_COND = threading.Condition(_STATE_LOCK)


async def _wait_for_owner_drain(
    old_drv: GeminiWebDriver,
    old_loop: asyncio.AbstractEventLoop,
    *,
    poll_s: float = 0.2,
) -> None:
    try:
        cfut = asyncio.run_coroutine_threadsafe(old_drv.pool.drain_and_close(), old_loop)
    except RuntimeError:
        return
    afut = asyncio.wrap_future(cfut)
    try:
        while not afut.done():
            if old_loop.is_closed() or not old_loop.is_running():
                cfut.cancel()
                return
            try:
                await asyncio.wait_for(asyncio.shield(afut), timeout=poll_s)
            except TimeoutError:
                continue
    except asyncio.CancelledError:
        cfut.cancel()
        raise


def _wait_fallback_probes_sync(port: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    with _FALLBACK_PROBE_COND:
        while _FALLBACK_PROBES.get(port, 0) > 0:
            rem = deadline - time.monotonic()
            if rem <= 0:
                return False
            _FALLBACK_PROBE_COND.wait(timeout=rem)
        return True


def build_chrome_pool_config(cfg: dict[str, Any] | None) -> ChromePoolConfig:
    return _pool_config_from_settings(_sanitize_config(cfg))


def _pool_config_from_settings(settings: dict[str, Any]) -> ChromePoolConfig:
    config = ChromePoolConfig(
        foreground=settings["geminiWebWindowMode"] == "foreground",
        idle_reload_s=settings["geminiWebIdleReloadMin"] * 60,
        max_tabs=settings["geminiWebMaxTabs"],
        min_send_interval_s=settings["geminiWebMinSendIntervalSec"],
        cooldown_s=settings["geminiWebCooldownSec"],
        stall_timeout_s=settings["geminiWebStallTimeoutSec"],
        port=settings["geminiWebPort"],
        chrome_path=settings["geminiWebChromePath"] or None,
    )
    if settings["geminiWebProfileDir"]:
        config.profile_dir = Path(settings["geminiWebProfileDir"])
    return config


def _schedule_pool_close(drv: GeminiWebDriver | None, loop: asyncio.AbstractEventLoop | None, *, wait_sec: float = 0.0) -> None:
    if drv is None or loop is None or loop.is_closed() or not loop.is_running():
        return
    try:
        fut = asyncio.run_coroutine_threadsafe(drv.pool.close_all(), loop)
        if wait_sec > 0:
            fut.result(timeout=wait_sec)
    except Exception:
        pass


def sync_gemini_web_config(cfg: dict[str, Any]) -> None:
    global _DRIVER
    new = build_chrome_pool_config(cfg)
    with _STATE_LOCK:
        drv = _DRIVER
        old_loop = _DRIVER_LOOP
        if drv is None:
            return
        old = drv.config
        if (old.port, old.profile_dir, old.chrome_path) != (new.port, new.profile_dir, new.chrome_path):
            if _DRIVER is drv:
                _DRIVER = None
            need_close = True
        else:
            vars(old).update(vars(new))
            drv.pool.config = old
            need_close = False
    if need_close:
        _schedule_pool_close(drv, old_loop)


async def show_gemini_web_window(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    return await bring_chrome_to_front(build_chrome_pool_config(cfg))


async def restart_gemini_web_chrome(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    global _DRIVER
    new_cfg = build_chrome_pool_config(cfg)
    cur_loop = asyncio.get_running_loop()
    with _STATE_LOCK:
        is_same_loop = _DRIVER_LOOP is cur_loop and _DRIVER_LOCK is not None
        drv = _DRIVER
        old_loop = _DRIVER_LOOP
        lock = _DRIVER_LOCK if is_same_loop else None
        if not is_same_loop and _DRIVER is drv:
            _DRIVER = None
    if is_same_loop and lock is not None:
        async with lock:
            with _STATE_LOCK:
                if _DRIVER_LOOP is cur_loop and _DRIVER is drv:
                    _DRIVER = None
                else:
                    drv = None
        pool = drv.pool if drv is not None else ChromeTabPool(new_cfg)
        return await restart_chrome(pool, new_cfg)
    if drv is not None:
        await asyncio.to_thread(_schedule_pool_close, drv, old_loop, wait_sec=3.0)
    return await restart_chrome(ChromeTabPool(new_cfg), new_cfg)


def _ensure_loop_lock() -> asyncio.Lock:
    global _DRIVER_LOOP, _DRIVER_LOCK, _DRIVER
    loop = asyncio.get_running_loop()
    with _STATE_LOCK:
        if _DRIVER_LOOP is not loop or _DRIVER_LOCK is None:
            old_drv, old_loop = _DRIVER, _DRIVER_LOOP
            if (
                old_drv is not None
                and old_loop is not None
                and old_loop is not loop
                and not old_loop.is_closed()
                and old_loop.is_running()
                and old_drv.pool.get_status()["busy"] > 0
            ):
                raise RuntimeError("Gemini Web driver 正在另一事件循环执行任务")
            _DRIVER_LOOP = loop
            _DRIVER_LOCK = asyncio.Lock()
            _DRIVER = None
        else:
            return _DRIVER_LOCK
        lock = _DRIVER_LOCK
    if old_drv is not None and old_loop is not loop:
        _schedule_pool_close(old_drv, old_loop)
    return lock


async def get_gemini_web_driver(config: ChromePoolConfig | None = None) -> GeminiWebDriver:
    global _DRIVER_LOOP, _DRIVER_LOCK, _DRIVER
    target_port = config.port if config is not None else DEFAULT_CDP_PORT
    cur_loop = asyncio.get_running_loop()
    while True:
        need_wait_probe = False
        need_drain = False
        need_same_loop_drain = False
        old_drv: GeminiWebDriver | None = None
        old_loop: asyncio.AbstractEventLoop | None = None
        with _STATE_LOCK:
            if _FALLBACK_PROBES.get(target_port, 0) > 0:
                need_wait_probe = True
            elif _DRIVER_LOOP is cur_loop and _DRIVER is not None:
                if not (_DRIVER.pool._draining or _DRIVER.pool._closed):
                    return _DRIVER
                if _DRIVER.pool._draining and not _DRIVER.pool._closed:
                    need_same_loop_drain = True
                    old_drv = _DRIVER
                else:
                    _DRIVER_LOOP = cur_loop
                    _DRIVER_LOCK = asyncio.Lock()
                    _DRIVER = GeminiWebDriver(pool=ChromeTabPool(config or ChromePoolConfig()))
                    return _DRIVER
            else:
                old_drv, old_loop = _DRIVER, _DRIVER_LOOP
                if (
                    old_drv is not None
                    and old_loop is not None
                    and old_loop is not cur_loop
                    and not old_loop.is_closed()
                    and old_loop.is_running()
                ):
                    need_drain = True
                else:
                    _DRIVER_LOOP = cur_loop
                    _DRIVER_LOCK = asyncio.Lock()
                    _DRIVER = GeminiWebDriver(pool=ChromeTabPool(config or ChromePoolConfig()))
                    return _DRIVER
        if need_wait_probe:
            drained = await asyncio.to_thread(_wait_fallback_probes_sync, target_port)
            if not drained:
                raise TimeoutError(f"等待端口 {target_port} 的页面探测释放超时")
            continue
        if need_same_loop_drain and old_drv is not None:
            await old_drv.pool.drain_and_close()
            with _STATE_LOCK:
                if _DRIVER is old_drv:
                    _DRIVER = None
                    _DRIVER_LOOP = None
                    _DRIVER_LOCK = None
            continue
        if need_drain and old_drv is not None and old_loop is not None:
            await _wait_for_owner_drain(old_drv, old_loop)
            with _STATE_LOCK:
                if _DRIVER is old_drv:
                    _DRIVER = None
                    _DRIVER_LOOP = None
                    _DRIVER_LOCK = None
            continue


async def close_gemini_web_driver() -> None:
    global _DRIVER, _DRIVER_LOOP, _DRIVER_LOCK
    loop = asyncio.get_running_loop()
    with _STATE_LOCK:
        if _DRIVER_LOOP is not loop:
            old_drv, old_loop = _DRIVER, _DRIVER_LOOP
            same_loop = False
            if not (
                old_drv is not None
                and old_loop is not None
                and not old_loop.is_closed()
                and old_loop.is_running()
            ):
                _DRIVER = None
                _DRIVER_LOCK = None
                _DRIVER_LOOP = None
                return
        else:
            same_loop = True
            old_drv = None
            old_loop = None
    if not same_loop:
        if old_drv is not None and old_loop is not None:
            await _wait_for_owner_drain(old_drv, old_loop)
            with _STATE_LOCK:
                if _DRIVER is old_drv:
                    _DRIVER = None
                    _DRIVER_LOCK = None
                    _DRIVER_LOOP = None
        return
    with _STATE_LOCK:
        drv = _DRIVER if _DRIVER_LOOP is loop else None
    if drv is not None:
        await drv.pool.drain_and_close()
        with _STATE_LOCK:
            if _DRIVER is drv:
                _DRIVER = None
                _DRIVER_LOCK = None
                _DRIVER_LOOP = None


async def _probe_via_pool(pool: ChromeTabPool, tabs: list[dict]) -> dict[str, Any]:
    async with pool.try_lease_existing_tab(tabs) as lease:
        if lease is None:
            raise RuntimeError("没有空闲的 Gemini 标签页")
        return await probe_mode_menu(lease.cdp)


async def _probe_existing_tab(port, tabs):
    cur_loop = asyncio.get_running_loop()
    with _STATE_LOCK:
        drv = _DRIVER
        owner_loop = _DRIVER_LOOP
        use_fallback = False
        if drv is not None and not (
            drv.config.port == port
            and (
                owner_loop is cur_loop
                or (owner_loop is not None and not owner_loop.is_closed() and owner_loop.is_running())
            )
        ):
            _FALLBACK_PROBES[port] = _FALLBACK_PROBES.get(port, 0) + 1
            use_fallback = True
    if drv is None:
        drv = await get_gemini_web_driver(ChromePoolConfig(port=port))
        return await _probe_via_pool(drv.pool, tabs)
    if not use_fallback:
        if owner_loop is cur_loop:
            return await _probe_via_pool(drv.pool, tabs)
        cfut = asyncio.run_coroutine_threadsafe(_probe_via_pool(drv.pool, tabs), owner_loop)
        try:
            return await asyncio.wrap_future(cfut)
        except asyncio.CancelledError:
            cfut.cancel()
            raise
    try:
        busy = set()
        if drv and drv.config.port == port:
            busy.update(drv.pool.get_status()["tab_ids"])
        for tab in tabs:
            ws = tab.get("wsUrl") or tab.get("webSocketDebuggerUrl")
            if not ws or tab.get("id") in busy:
                continue
            cdp = CdpSession(ws)
            try:
                await cdp.connect(timeout=1.0)
                if drv and tab.get("id") in drv.pool.get_status()["tab_ids"]:
                    continue
                return await probe_mode_menu(cdp)
            finally:
                await cdp.close()
        raise RuntimeError("没有空闲的 Gemini 标签页")
    finally:
        with _FALLBACK_PROBE_COND:
            rem = _FALLBACK_PROBES.get(port, 1) - 1
            if rem <= 0:
                _FALLBACK_PROBES.pop(port, None)
            else:
                _FALLBACK_PROBES[port] = rem
            _FALLBACK_PROBE_COND.notify_all()


async def probe_gemini_web_modes(
    cfg: dict[str, Any] | None = None, *, launch_if_needed: bool = False,
) -> dict[str, Any]:
    config = build_chrome_pool_config(cfg)
    running = False
    try:
        try:
            await get_cdp_version(config.port, timeout=1.0)
            running = True
        except Exception:
            if not launch_if_needed:
                return {"ok": False, "cdpRunning": False, "models": [], "thinkingLevels": [],
                        "message": f"Gemini Web CDP 未启动（端口 {config.port}）"}
        tabs = await list_gemini_tabs(config.port, timeout=1.5) if running else []
        if tabs or not launch_if_needed:
            async with asyncio.timeout(4):
                info = await _probe_existing_tab(config.port, tabs)
        else:
            # Native operations may run on a temporary loop. Leave the consult pool intact.
            pool = ChromeTabPool(config)
            try:
                async with asyncio.timeout(25), pool.lease_tab() as lease:
                    running = True
                    for _ in range(40):
                        if await lease.cdp.eval(
                            """!!document.querySelector('button[data-test-id="bard-mode-menu-button"], button.input-area-switch')"""
                        ):
                            break
                        await asyncio.sleep(0.25)
                    info = await probe_mode_menu(lease.cdp)
            finally:
                await pool.close_all()
        return {**info, "cdpRunning": True}
    except Exception as exc:
        return {"ok": False, "cdpRunning": running, "models": [], "thinkingLevels": [],
                "message": str(exc) or "Gemini Web 模式探测超时"}


async def get_gemini_web_status(
    port: int = DEFAULT_CDP_PORT,
    chrome_path: str = "",
) -> dict[str, Any]:
    t0 = time.monotonic()
    custom_exe = str(chrome_path or "").strip()
    exe = custom_exe if (custom_exe and Path(custom_exe).is_file()) else (find_chrome_executable() or "")
    pool_status = _DRIVER.pool.get_status() if _DRIVER is not None else {
        "max_tabs": ChromePoolConfig.max_tabs,
        "busy": 0,
        "tab_ids": [],
        "cooldown_remaining_s": 0.0,
    }
    try:
        version = await get_cdp_version(port, timeout=2.5)
        tabs = await list_gemini_tabs(port, timeout=2.5)
        modes = {}
        if tabs:
            try:
                async with asyncio.timeout(2.5):
                    info = await _probe_existing_tab(port, tabs)
                    modes = {key: info[key] for key in (
                        "currentMode", "currentThinkingLevel", "models", "thinkingLevels", "hasThinkingSubmenu"
                    ) if key in info}
            except Exception:
                pass  # Menu readiness is independent of CDP health.
        ms = int((time.monotonic() - t0) * 1000)
        cd = float(pool_status.get("cooldown_remaining_s") or 0.0)
        cd_note = f"，冷却剩余 {cd:.0f}s" if cd > 0 else ""
        return {
            "ok": True,
            "engine": "gemini_web",
            "binary": exe,
            "port": port,
            "browser": str(version.get("Browser") or ""),
            "geminiTabs": len(tabs),
            **modes,
            "pool": pool_status,
            "latencyMs": ms,
            "message": f"Gemini Web CDP 已就绪（{ms}ms，{len(tabs)} 个 Gemini 标签页{cd_note}）",
        }
    except Exception:
        ms = int((time.monotonic() - t0) * 1000)
        if exe:
            return {
                "ok": True,
                "engine": "gemini_web",
                "binary": exe,
                "port": port,
                "geminiTabs": 0,
                "pool": pool_status,
                "latencyMs": ms,
                "message": f"已检测到本机浏览器（端口 {port} 未启动，首次调用将自动冷启动）",
            }
        return {
            "ok": False,
            "engine": "gemini_web",
            "binary": "",
            "port": port,
            "geminiTabs": 0,
            "pool": pool_status,
            "latencyMs": ms,
            "message": "未找到本机 Chrome/Edge/Brave，请设置 GEMINI_CHROME_PATH",
        }


async def run_gemini_web_consult(
    *,
    prompt: str,
    effort: str = "auto",
    explicit_model: str = "",
    explicit_effort: str = "",
    routing_prompt: str | None = None,
    conversation_id: str = "",
    timeout_sec: int | None = None,
    cancel_event: asyncio.Event | None = None,
    on_progress: Any = None,
    on_text: Any = None,
    on_event: Any = None,
    driver: GeminiWebDriver | None = None,
    config: dict[str, Any] | None = None,
    **_unused: Any,
) -> dict[str, Any]:
    """Execute a read-only Gemini Web turn and return a MultiEngineManager-compatible dict."""
    settings = _sanitize_config(config)
    explicit_effort = str(explicit_effort or effort or "").strip().lower()
    explicit_model = str(explicit_model or "").strip()
    route = resolve_gemini_web_route(
        prompt if routing_prompt is None else routing_prompt,
        model_policy=settings["geminiWebModelPolicy"], effort_policy=settings["geminiWebEffortPolicy"],
        explicit_model=explicit_model, explicit_effort=explicit_effort,
    )
    level = route["effort"]
    if timeout_sec is None:
        timeout_sec = settings["geminiWebTimeoutSec"]
    drv = driver or await get_gemini_web_driver(_pool_config_from_settings(settings))

    if callable(on_progress):
        on_progress(f"连接 Gemini Web（{level}）...")
    if callable(on_event):
        on_event(time.monotonic())

    tab_id = str(conversation_id or "").strip() or None
    reuse = {}
    if tab_id is None and driver is None:
        # Only the driver knows which free tab was actually leased.
        reuse["reuse_chat_limit"] = settings["geminiWebReuseChatLimit"]
    strict_model = explicit_model.lower() not in ("", "auto", "web_auto")
    res = await drv.ask(
        prompt,
        model=route["model"],
        thinking_level=level,
        complexity=route["complexity"],
        skip_if_followup=(tab_id is not None and explicit_model.lower() in ("", "auto")
                          and explicit_effort in ("", "auto", "follow_web")),
        strict_model=strict_model,
        new_chat=tab_id is None,
        tab_id=tab_id,
        timeout_s=float(timeout_sec),
        cancel_event=cancel_event,
        **reuse,
    )

    if callable(on_event):
        on_event(time.monotonic())
    if res.text and callable(on_text):
        on_text(res.text)

    if res.ok:
        status = "completed"
        error_kind = ""
    elif res.status == "cancelled":
        status = "interrupted"
        error_kind = "cancelled"
    else:
        status = "failed"
        error_kind = res.status or "execution"

    raw_parts = [
        f"[gemini_web] status={res.status} level={res.thinking_level_applied or '-'} "
        f"targetModel={route['model']} targetLevel={level} "
        f"complexity={route['complexity']} modelApplied={res.model_applied or '-'} "
        f"protocol={res.protocol or '-'} elapsed={res.elapsed_s:.1f}s tab={res.tab_id or '-'} "
        f"connector={res.connector_activated} input={res.input_method or '-'} "
        f"reset={res.tab_reset_reason or '-'} refusalRetried={res.refusal_retried} promptChars={len(prompt)}",
    ]
    if res.model_warning:
        raw_parts.append(f"[warning] modelWarning={res.model_warning}")
    if res.thinking_level_warning:
        raw_parts.append(f"[warning] {res.thinking_level_warning}")
    if res.connector_warning:
        raw_parts.append(f"[warning] connectorWarning={res.connector_warning}")
    if res.thoughts:
        raw_parts.append(f"\n[thoughts]\n{res.thoughts}")
    if res.text:
        raw_parts.append(f"\n[assistant]\n{res.text}")
    if res.error:
        raw_parts.append(f"\n[error] {res.error}")

    out: dict[str, Any] = {
        "status": status,
        "threadId": res.tab_id or "",
        "assistantText": res.text or "",
        "error": res.error or ("" if res.ok else f"Gemini Web {res.status}"),
        "errorKind": error_kind,
        "rawLog": "\n".join(raw_parts) + "\n",
        "geminiWebMeta": {
            "url": res.url,
            "cid": res.cid,
            "rid": res.rid,
            "rcid": res.rcid,
            "protocol": res.protocol,
            "source": res.source,
            "complexity": route["complexity"],
            "modelApplied": res.model_applied,
            "modelWarning": res.model_warning,
            "thinkingLevelApplied": res.thinking_level_applied,
            "thinkingLevelWarning": res.thinking_level_warning,
            "connectorActivated": res.connector_activated,
            "connectorWarning": res.connector_warning,
            "inputMethod": res.input_method,
            "tabResetReason": res.tab_reset_reason,
            "refusalRetried": res.refusal_retried,
            "promptChars": len(prompt),
            "elapsedS": round(res.elapsed_s, 2),
            "retryAfterSec": res.retry_after_sec,
        },
    }
    if res.retry_after_sec is not None:
        out["retryAfterSec"] = res.retry_after_sec
    return out
