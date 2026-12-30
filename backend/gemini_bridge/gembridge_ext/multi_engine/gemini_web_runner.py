"""Native Gemini Web engine runner for MultiEngineManager (read-only consultation)."""
from __future__ import annotations

import asyncio
import contextvars
import functools
import logging
import threading
import time
from pathlib import Path
from typing import Any

from ...settings import state_dir as default_state_dir
from ..gemini_web import (
    DEFAULT_CDP_PORT,
    CdpSession,
    ChromePoolConfig,
    ChromeTabPool,
    GeminiWebDriver,
    bring_chrome_to_front,
    find_chrome_executable,
    get_cdp_version,
    inspect_chrome_window_state,
    list_gemini_tabs,
    move_chrome_to_secondary_desktop,
    probe_mode_menu,
    resolve_gemini_web_route,
    restart_chrome,
)
from ..gemini_web.cdp_client import is_gemini_chat_url
from ..gemini_web.chat_pruner import (
    DEFAULT_MAX_OWNED_CHATS,
    extract_gemini_chat_id,
    get_prune_candidates,
    prune_old_owned_chats,
    record_owned_chat,
)
from .common import (
    DEFAULT_GEMINI_WEB2_PORT,
    DEFAULT_GEMINI_WEB2_PROFILE_DIR,
    DEFAULT_TURN_TIMEOUT_SEC,
    GEMINI_WEB_ENGINES,
)
from .config import _sanitize_config

logger = logging.getLogger(__name__)

_DRIVERS: dict[str, GeminiWebDriver | None] = {k: None for k in GEMINI_WEB_ENGINES}
_LAST_BROWSER_STATES: dict[str, dict[str, Any]] = {}
_STATE_LOCK = threading.Lock()
_FALLBACK_PROBES: dict[int, int] = {}
_RESTARTING_ENGINES: set[str] = set()
_FALLBACK_PROBE_COND = threading.Condition(_STATE_LOCK)
_WEB_LOOP: asyncio.AbstractEventLoop | None = None
_WEB_LOOP_THREAD: threading.Thread | None = None
_WEB_LOOP_LOCK = threading.Lock()


def _norm_web_engine(engine: str | None) -> str:
    norm = str(engine or "").strip().lower()
    if not norm:
        return "gemini_web"
    if norm in GEMINI_WEB_ENGINES:
        return norm
    raise ValueError(f"不支持的 Gemini Web 引擎: {engine}")


def _web_label(engine: str | None) -> str:
    return "Gemini Web 2" if _norm_web_engine(engine) == "gemini_web_2" else "Gemini Web"


def _get_web_loop() -> asyncio.AbstractEventLoop:
    """Return the single persistent background event loop for Gemini Web, starting it lazily."""
    global _WEB_LOOP, _WEB_LOOP_THREAD
    loop = _WEB_LOOP
    if loop is not None and not loop.is_closed() and loop.is_running():
        return loop
    with _WEB_LOOP_LOCK:
        loop = _WEB_LOOP
        if loop is not None and not loop.is_closed() and loop.is_running():
            return loop
        ready = threading.Event()
        created: list[asyncio.AbstractEventLoop] = []

        def _thread_main() -> None:
            new_loop = asyncio.new_event_loop()
            asyncio.set_event_loop(new_loop)
            created.append(new_loop)
            new_loop.call_soon(ready.set)
            try:
                new_loop.run_forever()
            finally:
                try:
                    new_loop.close()
                except Exception:
                    pass

        thread = threading.Thread(
            target=_thread_main,
            name="gb-gemini-web-loop",
            daemon=True,
        )
        thread.start()
        if not ready.wait(timeout=5.0) or not created:
            raise RuntimeError("Failed to start persistent Gemini Web event loop")
        _WEB_LOOP = created[0]
        _WEB_LOOP_THREAD = thread
        return _WEB_LOOP


async def _run_on_web_loop(coro: Any) -> Any:
    """Schedule a coroutine on the persistent Gemini Web loop with cancellation propagation."""
    web_loop = _get_web_loop()
    try:
        cur_loop = asyncio.get_running_loop()
    except RuntimeError:
        cur_loop = None
    if cur_loop is web_loop:
        return await coro
    try:
        cfut = asyncio.run_coroutine_threadsafe(coro, web_loop)
    except Exception:
        coro.close()
        raise
    afut = asyncio.wrap_future(cfut)
    try:
        return await afut
    except asyncio.CancelledError:
        cfut.cancel()
        raise


def _on_web_loop(fn: Any) -> Any:
    @functools.wraps(fn)
    async def _wrapped(*args: Any, **kwargs: Any) -> Any:
        return await _run_on_web_loop(fn(*args, **kwargs))
    return _wrapped


def _wait_cond_sync(predicate: Any, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    with _FALLBACK_PROBE_COND:
        while predicate():
            rem = deadline - time.monotonic()
            if rem <= 0:
                return False
            _FALLBACK_PROBE_COND.wait(timeout=rem)
        return True


def _wait_fallback_probes_sync(port: int, timeout: float = 5.0) -> bool:
    return _wait_cond_sync(lambda: _FALLBACK_PROBES.get(port, 0) > 0, timeout)


def _wait_engine_restart_sync(eng: str, timeout: float = 15.0) -> bool:
    return _wait_cond_sync(lambda: eng in _RESTARTING_ENGINES, timeout)


def build_chrome_pool_config(
    cfg: dict[str, Any] | None, *, engine: str = "gemini_web",
) -> ChromePoolConfig:
    return _pool_config_from_settings(_sanitize_config(cfg), engine=engine)


def _pool_config_from_settings(
    settings: dict[str, Any], *, engine: str = "gemini_web",
) -> ChromePoolConfig:
    eng = _norm_web_engine(engine)
    port = settings["geminiWeb2Port"] if eng == "gemini_web_2" else settings["geminiWebPort"]
    win_mode = str(settings.get("geminiWeb2WindowMode") or "secondary_desktop") if eng == "gemini_web_2" else str(settings.get("geminiWebWindowMode") or "minimized")
    config = ChromePoolConfig(
        foreground=win_mode == "foreground",
        window_mode=win_mode,
        idle_reload_s=settings["geminiWebIdleReloadMin"] * 60,
        max_tabs=settings["geminiWebMaxTabs"],
        min_send_interval_s=settings["geminiWebMinSendIntervalSec"],
        cooldown_s=settings["geminiWebCooldownSec"],
        stall_timeout_s=settings["geminiWebStallTimeoutSec"],
        port=port,
        chrome_path=settings["geminiWebChromePath"] or None,
        auto_approve_mcp=settings["geminiWebAutoApproveMcp"],
    )
    if eng == "gemini_web_2":
        custom_dir = str(settings.get("geminiWeb2ProfileDir") or "").strip()
        config.profile_dir = Path(custom_dir) if custom_dir else (Path.home() / DEFAULT_GEMINI_WEB2_PROFILE_DIR)
    elif settings["geminiWebProfileDir"]:
        config.profile_dir = Path(settings["geminiWebProfileDir"])
    return config


def _schedule_pool_close(eng: str, drv: GeminiWebDriver | None, *, wait_sec: float = 0.0) -> None:
    if drv is None:
        return
    loop = _WEB_LOOP
    if loop is None or loop.is_closed() or not loop.is_running():
        with _STATE_LOCK:
            if _DRIVERS.get(eng) is drv:
                _DRIVERS[eng] = None
        return

    async def _drain_and_clear() -> None:
        try:
            await drv.pool.drain_and_close()
        finally:
            with _STATE_LOCK:
                if _DRIVERS.get(eng) is drv:
                    _DRIVERS[eng] = None

    coro = _drain_and_clear()
    try:
        fut = asyncio.run_coroutine_threadsafe(coro, loop)
    except Exception:
        coro.close()
        with _STATE_LOCK:
            if _DRIVERS.get(eng) is drv:
                _DRIVERS[eng] = None
        return
    if wait_sec > 0:
        try:
            fut.result(timeout=wait_sec)
        except Exception:
            pass


def sync_gemini_web_config(cfg: dict[str, Any]) -> None:
    to_close: list[tuple[str, GeminiWebDriver]] = []
    for eng in GEMINI_WEB_ENGINES:
        new = build_chrome_pool_config(cfg, engine=eng)
        with _STATE_LOCK:
            drv = _DRIVERS.get(eng)
            if drv is None:
                continue
            old = drv.config
            if (old.port, old.profile_dir, old.chrome_path) != (new.port, new.profile_dir, new.chrome_path):
                drv.pool._draining = True
                to_close.append((eng, drv))
            else:
                vars(old).update(vars(new))
                drv.pool.config = old
    for eng, drv in to_close:
        _schedule_pool_close(eng, drv, wait_sec=0.2)


async def show_gemini_web_window(
    cfg: dict[str, Any] | None = None, *, engine: str = "gemini_web",
) -> dict[str, Any]:
    return await bring_chrome_to_front(build_chrome_pool_config(cfg, engine=engine))


async def move_gemini_web_to_secondary_desktop(
    cfg: dict[str, Any] | None = None, *, engine: str = "gemini_web",
) -> dict[str, Any]:
    return await move_chrome_to_secondary_desktop(build_chrome_pool_config(cfg, engine=engine))


async def get_gemini_web_window_states(
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    settings = _sanitize_config(cfg)

    async def _one(eng: str) -> tuple[str, dict[str, Any]]:
        pool_cfg = _pool_config_from_settings(settings, engine=eng)
        win = await inspect_chrome_window_state(pool_cfg)
        with _STATE_LOCK:
            last_bs = dict(_LAST_BROWSER_STATES.get(eng) or {})
        return eng, {
            "engine": eng,
            "port": pool_cfg.port,
            **win,
            "browserState": last_bs,
        }

    pairs = await asyncio.gather(*(_one(eng) for eng in GEMINI_WEB_ENGINES))
    return {"ok": True, "states": dict(pairs)}


@_on_web_loop
async def restart_gemini_web_chrome(
    cfg: dict[str, Any] | None = None, *, engine: str = "gemini_web",
) -> dict[str, Any]:
    eng = _norm_web_engine(engine)
    new_cfg = build_chrome_pool_config(cfg, engine=eng)
    while True:
        with _FALLBACK_PROBE_COND:
            if eng not in _RESTARTING_ENGINES:
                _RESTARTING_ENGINES.add(eng)
                drv = _DRIVERS.get(eng)
                break
        if not await asyncio.to_thread(_wait_engine_restart_sync, eng):
            raise TimeoutError(f"等待 {eng} 重启完成超时")
    try:
        if drv is not None:
            await drv.pool.drain_and_close()
            with _STATE_LOCK:
                if _DRIVERS.get(eng) is drv:
                    _DRIVERS[eng] = None
            return await restart_chrome(drv.pool, new_cfg)
        return await restart_chrome(ChromeTabPool(new_cfg), new_cfg)
    finally:
        with _FALLBACK_PROBE_COND:
            _RESTARTING_ENGINES.discard(eng)
            _FALLBACK_PROBE_COND.notify_all()


@_on_web_loop
async def get_gemini_web_driver(
    config: ChromePoolConfig | None = None, *, engine: str = "gemini_web",
) -> GeminiWebDriver:
    eng = _norm_web_engine(engine)
    default_cfg = ChromePoolConfig(
        port=DEFAULT_GEMINI_WEB2_PORT if eng == "gemini_web_2" else DEFAULT_CDP_PORT,
        profile_dir=(Path.home() / DEFAULT_GEMINI_WEB2_PROFILE_DIR) if eng == "gemini_web_2" else ChromePoolConfig().profile_dir,
    )
    target_port = config.port if config is not None else default_cfg.port
    while True:
        need_wait_restart = need_wait_probe = False
        draining_drv: GeminiWebDriver | None = None
        with _STATE_LOCK:
            cur_drv = _DRIVERS.get(eng)
            if eng in _RESTARTING_ENGINES:
                need_wait_restart = True
            elif _FALLBACK_PROBES.get(target_port, 0) > 0:
                need_wait_probe = True
            elif cur_drv is not None and not (cur_drv.pool._draining or cur_drv.pool._closed):
                return cur_drv
            elif cur_drv is not None and cur_drv.pool._draining and not cur_drv.pool._closed:
                draining_drv = cur_drv
            else:
                new_drv = GeminiWebDriver(pool=ChromeTabPool(config or default_cfg))
                _DRIVERS[eng] = new_drv
                return new_drv
        if need_wait_restart:
            if not await asyncio.to_thread(_wait_engine_restart_sync, eng):
                raise TimeoutError(f"等待 {eng} 浏览器重启完成超时")
        elif need_wait_probe:
            if not await asyncio.to_thread(_wait_fallback_probes_sync, target_port):
                raise TimeoutError(f"等待端口 {target_port} 的页面探测释放超时")
        elif draining_drv is not None:
            await draining_drv.pool.drain_and_close()
            with _STATE_LOCK:
                if _DRIVERS.get(eng) is draining_drv:
                    _DRIVERS[eng] = None


async def close_gemini_web_driver(engine: str | None = None) -> None:
    targets = (_norm_web_engine(engine),) if engine else GEMINI_WEB_ENGINES
    with _STATE_LOCK:
        if not any(_DRIVERS.get(eng) is not None for eng in targets):
            return

    async def _close_all() -> None:
        first_err: Exception | None = None
        for eng in targets:
            with _STATE_LOCK:
                drv = _DRIVERS.get(eng)
            if drv is None:
                continue
            try:
                await drv.pool.drain_and_close()
            except Exception as exc:
                if first_err is None:
                    first_err = exc
            finally:
                with _STATE_LOCK:
                    if _DRIVERS.get(eng) is drv:
                        _DRIVERS[eng] = None
        if first_err is not None:
            raise first_err

    await _run_on_web_loop(_close_all())


async def _probe_via_pool(pool: ChromeTabPool, tabs: list[dict]) -> dict[str, Any]:
    async with pool.try_lease_existing_tab(tabs) as lease:
        if lease is None:
            raise RuntimeError("没有空闲的 Gemini 标签页")
        return await probe_mode_menu(lease.cdp)


@_on_web_loop
async def _probe_existing_tab(port, tabs, *, engine: str = "gemini_web"):
    eng = _norm_web_engine(engine)
    while True:
        need_wait_probe = False
        with _STATE_LOCK:
            if eng in _RESTARTING_ENGINES:
                raise RuntimeError("浏览器正在重启中，跳过探测")
            drv = _DRIVERS.get(eng)
            if drv is None or drv.config.port != port:
                for slot_eng in GEMINI_WEB_ENGINES:
                    cand_drv = _DRIVERS.get(slot_eng)
                    if cand_drv is not None and cand_drv.config.port == port:
                        drv = cand_drv
                        break
            use_fallback = False
            has_live_pool = (
                drv is not None
                and drv.config.port == port
                and isinstance(getattr(drv, "pool", None), ChromeTabPool)
                and not (drv.pool._draining or drv.pool._closed)
            )
            if not has_live_pool:
                if _FALLBACK_PROBES.get(port, 0) > 0:
                    need_wait_probe = True
                else:
                    _FALLBACK_PROBES[port] = 1
                    use_fallback = True
        if need_wait_probe:
            if not await asyncio.to_thread(_wait_fallback_probes_sync, port, 2.0):
                raise RuntimeError("没有空闲的 Gemini 标签页")
            continue
        break
    if not use_fallback:
        return await _probe_via_pool(drv.pool, tabs)
    try:
        busy = set(drv.pool.get_status()["tab_ids"]) if (drv and drv.config.port == port) else set()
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
            _FALLBACK_PROBES.pop(port, None)
            _FALLBACK_PROBE_COND.notify_all()


@_on_web_loop
async def probe_gemini_web_modes(
    cfg: dict[str, Any] | None = None, *, launch_if_needed: bool = False, engine: str = "gemini_web",
) -> dict[str, Any]:
    eng = _norm_web_engine(engine)
    label = _web_label(eng)
    config = build_chrome_pool_config(cfg, engine=eng)
    running = False
    try:
        try:
            await get_cdp_version(config.port, timeout=1.0)
            running = True
        except Exception:
            if not launch_if_needed:
                return {"ok": False, "cdpRunning": False, "models": [], "thinkingLevels": [],
                        "message": f"{label} CDP 未启动（端口 {config.port}）"}
        tabs = await list_gemini_tabs(config.port, timeout=1.5) if running else []
        if tabs or not launch_if_needed:
            async with asyncio.timeout(4):
                info = await _probe_existing_tab(config.port, tabs, engine=eng)
        else:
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
                "message": str(exc) or f"{label} 模式探测超时"}


async def get_gemini_web_status(
    port: int | None = None,
    chrome_path: str = "",
    *,
    engine: str = "gemini_web",
) -> dict[str, Any]:
    eng = _norm_web_engine(engine)
    if port is None:
        port = DEFAULT_GEMINI_WEB2_PORT if eng == "gemini_web_2" else DEFAULT_CDP_PORT
    label = _web_label(eng)
    t0 = time.monotonic()
    custom_exe = str(chrome_path or "").strip()
    exe = custom_exe if (custom_exe and Path(custom_exe).is_file()) else (find_chrome_executable() or "")
    with _STATE_LOCK:
        drv = _DRIVERS.get(eng)
    pool_status = drv.pool.get_status() if drv is not None else {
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
                    info = await _probe_existing_tab(port, tabs, engine=eng)
                    modes = {key: info[key] for key in (
                        "currentMode", "currentThinkingLevel", "models", "thinkingLevels", "hasThinkingSubmenu"
                    ) if key in info}
            except Exception:
                pass  # Menu readiness is independent of CDP health.
        ms = int((time.monotonic() - t0) * 1000)
        cd = float(pool_status.get("cooldown_remaining_s") or 0.0)
        cd_note = f"，冷却剩余 {cd:.0f}s" if cd > 0 else ""
        try:
            win_info = await inspect_chrome_window_state(ChromePoolConfig(port=port), cdp_running=True)
        except Exception:
            win_info = {"windowState": "current_desktop", "cdpRunning": True}
        with _STATE_LOCK:
            last_bs = dict(_LAST_BROWSER_STATES.get(eng) or {})
        return {
            "ok": True, "engine": eng, "binary": exe, "port": port,
            "browser": str(version.get("Browser") or ""), "geminiTabs": len(tabs),
            "windowState": win_info.get("windowState", "current_desktop"),
            "browserState": last_bs, **modes, "pool": pool_status, "latencyMs": ms,
            "message": f"{label} CDP 已就绪（{ms}ms，{len(tabs)} 个 Gemini 标签页{cd_note}）",
        }
    except Exception:
        ms = int((time.monotonic() - t0) * 1000)
        msg = (
            f"已检测到本机浏览器（端口 {port} 未启动，首次调用将自动冷启动）"
            if exe else "未找到本机 Chrome/Edge/Brave，请设置 GEMINI_CHROME_PATH"
        )
        return {
            "ok": bool(exe), "engine": eng, "binary": exe, "port": port,
            "geminiTabs": 0, "windowState": "closed", "pool": pool_status,
            "latencyMs": ms, "message": msg,
        }


async def _maybe_prune_owned_chats(
    drv: Any, res: Any, state_dir: Path | None, port: int, *, allow_register_new: bool = True,
) -> dict[str, Any] | None:
    """Best-effort record and prune older clone-owned chats without failing the turn."""
    if not getattr(res, "ok", False) or not state_dir:
        return None
    url = str(getattr(res, "url", "") or "")
    chat_id = extract_gemini_chat_id(url)
    if not chat_id:
        return None
    try:
        record_owned_chat(Path(state_dir), int(port), url, create_if_missing=allow_register_new)
        if not get_prune_candidates(Path(state_dir), int(port), keep=DEFAULT_MAX_OWNED_CHATS, exclude_chat_id=chat_id):
            return None
        pool = getattr(drv, "pool", None)
        if pool is None or not hasattr(pool, "lease_tab"):
            return None
        async with pool.lease_tab(getattr(res, "tab_id", None) or None, False) as lease:
            return await prune_old_owned_chats(
                lease.cdp, Path(state_dir), int(port), keep=DEFAULT_MAX_OWNED_CHATS, exclude_chat_id=chat_id,
            )
    except Exception as exc:
        logger.debug("gemini_web chat pruning skipped: %s", exc)
        return None


def _build_consult_output(
    eng: str, label: str, route: dict[str, Any], prompt: str, res: Any, *, status: str, error_kind: str,
) -> dict[str, Any]:
    raw_first_sig = getattr(res, "first_signal_s", None)
    raw_first_txt = getattr(res, "first_text_s", None)
    first_sig = f"{raw_first_sig:.1f}s" if isinstance(raw_first_sig, (int, float)) else "-"
    first_txt = f"{raw_first_txt:.1f}s" if isinstance(raw_first_txt, (int, float)) else "-"
    raw_parts = [
        f"[{eng}] status={res.status} level={res.thinking_level_applied or '-'} "
        f"targetModel={route['model']} targetLevel={route['effort']} "
        f"complexity={route['complexity']} modelApplied={res.model_applied or '-'} "
        f"protocol={res.protocol or '-'} firstSig={first_sig} firstText={first_txt} elapsed={res.elapsed_s:.1f}s tab={res.tab_id or '-'} "
        f"connector={res.connector_activated} input={res.input_method or '-'} "
        f"reset={res.tab_reset_reason or '-'} refusalRetried={res.refusal_retried} "
        f"emptyRetried={res.empty_retried} zeroSigRetried={res.zero_signal_retried} "
        f"vis={res.page_visibility or '-'} vp={res.viewport or '-'} promptChars={len(prompt)}",
    ]
    if res.model_warning:
        raw_parts.append(f"[warning] modelWarning={res.model_warning}")
    if res.thinking_level_warning:
        raw_parts.append(f"[warning] {res.thinking_level_warning}")
    if res.connector_warning:
        raw_parts.append(f"[warning] connectorWarning={res.connector_warning}")
    if res.net_tap_diag and (not res.ok or res.zero_signal_retried or res.empty_retried or res.refusal_retried):
        raw_parts.append("[net_tap_diag] " + " | ".join(res.net_tap_diag))
    if res.thoughts:
        raw_parts.append(f"\n[thoughts]\n{res.thoughts}")
    if res.text:
        raw_parts.append(f"\n[assistant]\n{res.text}")
    if res.error:
        raw_parts.append(f"\n[error] {res.error}")

    valid_chat_url = _resolve_target_chat_url(str(getattr(res, "url", "") or ""), "", False) if res.ok else ""
    out: dict[str, Any] = {
        "status": status, "threadId": res.tab_id or "", "chatUrl": valid_chat_url,
        "assistantText": res.text or "", "error": res.error or ("" if res.ok else f"{label} {res.status}"),
        "errorKind": error_kind, "rawLog": "\n".join(raw_parts) + "\n",
        "geminiWebMeta": {
            "url": res.url, "cid": res.cid, "rid": res.rid, "rcid": res.rcid,
            "protocol": res.protocol, "source": res.source, "complexity": route["complexity"],
            "modelApplied": res.model_applied, "modelWarning": res.model_warning,
            "thinkingLevelApplied": res.thinking_level_applied, "thinkingLevelWarning": res.thinking_level_warning,
            "connectorActivated": res.connector_activated, "connectorWarning": res.connector_warning,
            "inputMethod": res.input_method, "tabResetReason": res.tab_reset_reason,
            "refusalRetried": res.refusal_retried, "emptyRetried": res.empty_retried,
            "zeroSignalRetried": res.zero_signal_retried, "pageVisibility": res.page_visibility,
            "viewport": res.viewport, "promptChars": len(prompt),
            "elapsedS": round(res.elapsed_s, 2), "retryAfterSec": res.retry_after_sec,
            "firstSignalS": round(raw_first_sig, 2) if isinstance(raw_first_sig, (int, float)) else None,
            "firstTextS": round(raw_first_txt, 2) if isinstance(raw_first_txt, (int, float)) else None,
        },
    }
    if res.retry_after_sec is not None:
        out["retryAfterSec"] = res.retry_after_sec
    return out


def _resolve_target_chat_url(target_url: str, conversation_id: str, force_new_chat: bool) -> str:
    if force_new_chat:
        return ""
    for candidate in (str(target_url or "").strip(), str(conversation_id or "").strip()):
        if candidate and is_gemini_chat_url(candidate) and extract_gemini_chat_id(candidate):
            return candidate
    return ""


def _wrap_callback_for_caller_loop(
    cb: Any, caller_loop: asyncio.AbstractEventLoop | None, web_loop: asyncio.AbstractEventLoop,
) -> Any:
    if not callable(cb) or caller_loop is None or caller_loop is web_loop:
        return cb
    ctx = contextvars.copy_context()

    def _safe_invoke(*args: Any) -> None:
        try:
            cb(*args)
        except Exception:
            pass

    def _wrapped(*args: Any) -> None:
        if not caller_loop.is_closed():
            try:
                caller_loop.call_soon_threadsafe(ctx.run, _safe_invoke, *args)
            except RuntimeError:
                pass

    return _wrapped


async def _execute_driver_turn(
    drv: Any, prompt: str, *, ask_kwargs: dict[str, Any], cancel_event: asyncio.Event | None,
    driver_supplied: bool, resolved_target_url: str, force_new_chat: bool,
) -> Any:
    with _STATE_LOCK:
        is_managed = any(slot_drv is drv for slot_drv in _DRIVERS.values())
    use_web = (not driver_supplied and isinstance(drv, GeminiWebDriver)) or is_managed

    async def _run_turn(active_cancel: asyncio.Event | None, kwargs: dict[str, Any]) -> Any:
        res = await drv.ask(prompt, cancel_event=active_cancel, **kwargs)
        if res.ok and not driver_supplied and not (active_cancel is not None and active_cancel.is_set()):
            port = int(getattr(getattr(drv, "config", None), "port", DEFAULT_CDP_PORT) or DEFAULT_CDP_PORT)
            allow_reg = bool(not resolved_target_url and (force_new_chat or getattr(res, "tab_reset_reason", "")))
            await _maybe_prune_owned_chats(drv, res, default_state_dir(), port, allow_register_new=allow_reg)
        return res

    if not use_web:
        return await _run_turn(cancel_event, ask_kwargs)
    web_loop = _get_web_loop()
    caller_loop = asyncio.get_running_loop()
    if caller_loop is web_loop:
        return await _run_turn(cancel_event, ask_kwargs)

    bridged = {
        k: (_wrap_callback_for_caller_loop(v, caller_loop, web_loop)
            if k in ("on_progress", "on_event", "on_text", "on_model_applied") else v)
        for k, v in ask_kwargs.items()
    }
    web_cancel: asyncio.Event | None = None
    cancel_bridge: asyncio.Task[None] | None = None
    if cancel_event is not None:
        web_cancel = asyncio.Event()
        if cancel_event.is_set():
            web_loop.call_soon_threadsafe(web_cancel.set)
        else:
            async def _bridge_cancel(src: asyncio.Event, dst: asyncio.Event) -> None:
                await src.wait()
                if not web_loop.is_closed():
                    try:
                        web_loop.call_soon_threadsafe(dst.set)
                    except RuntimeError:
                        pass
            cancel_bridge = asyncio.create_task(_bridge_cancel(cancel_event, web_cancel))
    try:
        return await _run_on_web_loop(_run_turn(web_cancel, bridged))
    finally:
        if cancel_bridge is not None:
            cancel_bridge.cancel()
            try:
                await cancel_bridge
            except asyncio.CancelledError:
                pass


async def run_gemini_web_consult(
    *,
    prompt: str,
    engine: str = "gemini_web",
    effort: str = "auto",
    explicit_model: str = "",
    explicit_effort: str = "",
    routing_prompt: str | None = None,
    conversation_id: str = "",
    target_url: str = "",
    force_new_chat: bool = False,
    timeout_sec: int | None = None,
    cancel_event: asyncio.Event | None = None,
    on_progress: Any = None,
    on_text: Any = None,
    on_event: Any = None,
    on_model_applied: Any = None,
    driver: GeminiWebDriver | None = None,
    config: dict[str, Any] | None = None,
    **_unused: Any,
) -> dict[str, Any]:
    """Execute a Gemini Web turn and return a MultiEngineManager-compatible dict."""
    eng = _norm_web_engine(engine)
    label = _web_label(eng)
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
        timeout_sec = DEFAULT_TURN_TIMEOUT_SEC
    drv = driver or await get_gemini_web_driver(_pool_config_from_settings(settings, engine=eng), engine=eng)

    def _emit(cb: Any, *args: Any) -> None:
        if callable(cb):
            try:
                cb(*args)
            except Exception:
                pass

    _emit(on_progress, f"连接 {label}（{level}）...")
    _emit(on_event, time.monotonic())

    tab_id = None if force_new_chat else (str(conversation_id or "").strip() or None)
    resolved_target_url = _resolve_target_chat_url(target_url, conversation_id, force_new_chat)
    new_chat = force_new_chat or (tab_id is None and not resolved_target_url)
    strict_model = explicit_model.lower() not in ("", "auto", "web_auto")
    ask_kwargs: dict[str, Any] = {
        "model": route["model"], "thinking_level": level, "complexity": route["complexity"],
        "skip_if_followup": (
            (tab_id is not None or bool(resolved_target_url))
            and explicit_model.lower() in ("", "auto") and explicit_effort in ("", "auto")
        ),
        "strict_model": strict_model, "new_chat": new_chat, "tab_id": tab_id,
        "target_url": resolved_target_url, "timeout_s": float(timeout_sec),
        "on_progress": on_progress, "on_event": on_event, "on_text": on_text,
    }
    if on_model_applied is not None:
        ask_kwargs["on_model_applied"] = on_model_applied

    res = await _execute_driver_turn(
        drv, prompt, ask_kwargs=ask_kwargs, cancel_event=cancel_event,
        driver_supplied=driver is not None, resolved_target_url=resolved_target_url, force_new_chat=force_new_chat,
    )

    _emit(on_event, time.monotonic())
    if res.text:
        _emit(on_text, res.text)
    if res.ok:
        status, error_kind = "completed", ""
    elif res.status == "cancelled":
        status, error_kind = "interrupted", "cancelled"
    else:
        status, error_kind = "failed", res.status or "execution"

    out = _build_consult_output(eng, label, route, prompt, res, status=status, error_kind=error_kind)
    with _STATE_LOCK:
        _LAST_BROWSER_STATES[eng] = {
            k: v for k, v in (
                ("visibility", res.page_visibility),
                ("viewport", res.viewport),
                ("modelApplied", res.model_applied),
                ("tabResetReason", res.tab_reset_reason),
                ("zeroSignalRetried", res.zero_signal_retried),
            ) if v is not None and v != ""
        }
    return out
