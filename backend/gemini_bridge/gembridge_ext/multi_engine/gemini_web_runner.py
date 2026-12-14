"""Native Gemini Web engine runner for MultiEngineManager (read-only consultation)."""
from __future__ import annotations

import asyncio
import time
from typing import Any

from ..gemini_web import (
    DEFAULT_CDP_PORT,
    ChromePoolConfig,
    ChromeTabPool,
    GeminiWebDriver,
    find_chrome_executable,
    get_cdp_version,
    list_gemini_tabs,
)

_EFFORT_TO_LEVEL = {
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "high",
    "max": "high",
    "ultra": "high",
}

_DRIVER_LOOP: asyncio.AbstractEventLoop | None = None
_DRIVER_LOCK: asyncio.Lock | None = None
_DRIVER: GeminiWebDriver | None = None


def _ensure_loop_lock() -> asyncio.Lock:
    global _DRIVER_LOOP, _DRIVER_LOCK, _DRIVER
    loop = asyncio.get_running_loop()
    if _DRIVER_LOOP is not loop or _DRIVER_LOCK is None:
        _DRIVER_LOOP = loop
        _DRIVER_LOCK = asyncio.Lock()
        _DRIVER = None
    return _DRIVER_LOCK


async def get_gemini_web_driver(config: ChromePoolConfig | None = None) -> GeminiWebDriver:
    global _DRIVER
    lock = _ensure_loop_lock()
    async with lock:
        if _DRIVER is None:
            pool = ChromeTabPool(config or ChromePoolConfig())
            _DRIVER = GeminiWebDriver(pool=pool)
        return _DRIVER


async def close_gemini_web_driver() -> None:
    global _DRIVER, _DRIVER_LOOP, _DRIVER_LOCK
    loop = asyncio.get_running_loop()
    if _DRIVER_LOOP is not loop:
        _DRIVER = None
        _DRIVER_LOCK = None
        _DRIVER_LOOP = None
        return
    lock = _ensure_loop_lock()
    async with lock:
        drv = _DRIVER
        _DRIVER = None
    if drv is not None:
        await drv.pool.close_all()


async def get_gemini_web_status(port: int = DEFAULT_CDP_PORT) -> dict[str, Any]:
    t0 = time.monotonic()
    exe = find_chrome_executable() or ""
    pool_status = _DRIVER.pool.get_status() if _DRIVER is not None else {
        "max_tabs": 4,
        "busy": 0,
        "tab_ids": [],
        "cooldown_remaining_s": 0.0,
    }
    try:
        version = await get_cdp_version(port, timeout=2.5)
        tabs = await list_gemini_tabs(port, timeout=2.5)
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
    effort: str = "low",
    conversation_id: str = "",
    timeout_sec: int | None = 180,
    cancel_event: asyncio.Event | None = None,
    on_progress: Any = None,
    on_text: Any = None,
    on_event: Any = None,
    driver: GeminiWebDriver | None = None,
    **_unused: Any,
) -> dict[str, Any]:
    """Execute a read-only Gemini Web turn and return a MultiEngineManager-compatible dict."""
    level = _EFFORT_TO_LEVEL.get(str(effort or "low").strip().lower(), "low")
    eff_timeout = float(timeout_sec) if (timeout_sec is not None and int(timeout_sec) > 0) else 180.0
    drv = driver or await get_gemini_web_driver()

    if callable(on_progress):
        on_progress(f"连接 Gemini Web（{level}）...")
    if callable(on_event):
        on_event(time.monotonic())

    tab_id = str(conversation_id or "").strip() or None
    res = await drv.ask(
        prompt,
        thinking_level=level,
        new_chat=tab_id is None,
        tab_id=tab_id,
        timeout_s=eff_timeout,
        cancel_event=cancel_event,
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
        f"[gemini_web] status={res.status} level={res.thinking_level_applied or level} "
        f"protocol={res.protocol or '-'} elapsed={res.elapsed_s:.1f}s tab={res.tab_id or '-'}",
    ]
    if res.thinking_level_warning:
        raw_parts.append(f"[warning] {res.thinking_level_warning}")
    if res.thoughts:
        raw_parts.append(f"\n[thoughts]\n{res.thoughts}")
    if res.text:
        raw_parts.append(f"\n[assistant]\n{res.text}")
    if res.error:
        raw_parts.append(f"\n[error] {res.error}")

    return {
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
            "thinkingLevelApplied": res.thinking_level_applied,
            "thinkingLevelWarning": res.thinking_level_warning,
            "elapsedS": round(res.elapsed_s, 2),
        },
    }
