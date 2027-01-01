"""Unified single-tab, single-lock Chrome CDP channel for port 9223 (host chat sync + /usage quota)."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging
import threading
from typing import Any, Awaitable, Callable, TypeVar

from .. import gemini_chat_probe
from .cdp_client import (
    CdpError,
    CdpSession,
    close_tab,
    create_tab,
    get_cdp_version,
    is_gemini_chat_url,
    list_targets,
)
from .chrome_pool import ensure_chrome_running

logger = logging.getLogger(__name__)
T = TypeVar("T")

IDLE_REAP_SEC = 240.0
_CHANNELS_LOCK = threading.Lock()
_CHANNELS: dict[int, "HostChromeChannel"] = {}


async def _is_cdp_ready(port: int, *, timeout: float = 1.5) -> bool:
    try:
        await get_cdp_version(port, timeout=timeout)
        return True
    except Exception:
        return False


async def _close_targets_via_browser_ws(port: int, target_ids: list[str], *, timeout: float = 3.0) -> list[str]:
    ids = [str(tid).strip() for tid in target_ids if str(tid or "").strip()]
    if not ids:
        return []
    closed: list[str] = []
    try:
        browser_ws = str((await get_cdp_version(port, timeout=timeout)).get("webSocketDebuggerUrl") or "")
    except Exception:
        browser_ws = ""
    if browser_ws:
        sess = CdpSession(browser_ws)
        try:
            await sess.connect(timeout=timeout)
            for tid in ids:
                try:
                    await sess.send("Target.closeTarget", {"targetId": tid}, timeout=timeout)
                    closed.append(tid)
                except Exception as exc:
                    logger.debug("Target.closeTarget(%s) failed: %s", tid, type(exc).__name__)
            return closed
        except Exception as exc:
            logger.debug("Browser WS close targets failed: %s", type(exc).__name__)
        finally:
            try:
                await sess.close()
            except Exception:
                pass
    for tid in ids:
        try:
            if await close_tab(tid, port=port, timeout=timeout):
                closed.append(tid)
        except Exception as exc:
            logger.debug("HTTP close_tab(%s) failed: %s", tid, type(exc).__name__)
    return closed


_UNHEALTHY_TAB_MARKERS = (
    "timed out", "closed", "crashed", "detached", "unresponsive", "connect failed", "read error",
)


def _is_unhealthy_tab_error(exc: BaseException) -> bool:
    if not isinstance(exc, CdpError):
        return False
    msg = str(exc).lower()
    return any(marker in msg for marker in _UNHEALTHY_TAB_MARKERS)


class HostChromeChannel:
    """Single-lock, single-chat-tab CDP coordinator for port 9223 on the persistent Gemini Web loop."""

    def __init__(self, port: int = 9223, *, idle_reap_sec: float = IDLE_REAP_SEC) -> None:
        self.port = int(port)
        self.idle_reap_sec = float(idle_reap_sec)
        self._channel_lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None
        self._chat_tab_id: str = ""
        self._chat_tab_url: str = ""
        self._idle_handle: asyncio.TimerHandle | None = None
        self._reap_task: asyncio.Task[bool] | None = None

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._channel_lock is None or self._lock_loop is not loop:
            self._channel_lock = asyncio.Lock()
            self._lock_loop = loop
        return self._channel_lock

    def _cancel_idle_timer(self) -> None:
        handle, self._idle_handle = self._idle_handle, None
        if handle is not None:
            handle.cancel()

    def _arm_idle_timer(self) -> None:
        self._cancel_idle_timer()
        if self.idle_reap_sec > 0 and self._chat_tab_id:
            self._idle_handle = asyncio.get_running_loop().call_later(self.idle_reap_sec, self._schedule_idle_reap)

    def _schedule_idle_reap(self) -> None:
        self._idle_handle = None
        if self._reap_task is None or self._reap_task.done():
            self._reap_task = asyncio.get_running_loop().create_task(self.reap_idle_chat_tab())

    async def _ensure_chrome(self, *, cfg: dict[str, Any] | None = None, auto_launch: bool = True) -> bool:
        if await _is_cdp_ready(self.port, timeout=1.5):
            return True
        if not auto_launch:
            return False
        effective_cfg = cfg
        if effective_cfg is None:
            from ..multi_engine.config import get_multi_engine_config

            effective_cfg = get_multi_engine_config(include_env=False)
        if not bool(effective_cfg.get("geminiWeb2Enabled")):
            return False
        from ..multi_engine.gemini_web_runner import build_chrome_pool_config

        pool_cfg = build_chrome_pool_config(effective_cfg, engine="gemini_web_2")
        pool_cfg.port = self.port
        await ensure_chrome_running(pool_cfg)
        return True

    def _pick_chat_tab(self, app_tabs: list[dict[str, Any]], target_url: str) -> dict[str, Any] | None:
        if not app_tabs:
            return None
        if self._chat_tab_id:
            for tab in app_tabs:
                if str(tab.get("id") or "") == self._chat_tab_id:
                    return tab
        want_cid = gemini_chat_probe.parse_gemini_chat_url(target_url)
        if want_cid:
            for tab in app_tabs:
                if gemini_chat_probe.parse_gemini_chat_url(str(tab.get("url") or "")) == want_cid:
                    return tab
        return app_tabs[0]

    async def reap_idle_chat_tab(self) -> bool:
        """Ensure an about:blank placeholder tab exists, then close the idle Gemini chat tab."""
        async with self._get_lock():
            self._cancel_idle_timer()
            tab_id = self._chat_tab_id
            if not tab_id:
                return False
            try:
                targets = await list_targets(self.port, timeout=3.0)
            except Exception:
                self._chat_tab_id = self._chat_tab_url = ""
                return False
            if not any(isinstance(t, dict) and str(t.get("id") or "") == tab_id for t in targets):
                self._chat_tab_id = self._chat_tab_url = ""
                return False
            has_blank = any(
                isinstance(t, dict) and t.get("type") == "page" and str(t.get("id") or "") != tab_id
                and str(t.get("url") or "").startswith("about:blank")
                for t in targets
            )
            if not has_blank:
                await create_tab("about:blank", port=self.port, background=True, timeout=5.0)
            await _close_targets_via_browser_ws(self.port, [tab_id], timeout=3.0)
            self._chat_tab_id = self._chat_tab_url = ""
            return True

    async def _evict_chat_tab_locked(self, tab_id: str, targets: list[dict[str, Any]] | None = None) -> None:
        """Close an unresponsive/hung chat tab while keeping about:blank alive, and clear cached tab state."""
        try:
            cur_targets = targets if targets is not None else await list_targets(self.port, timeout=3.0)
            has_blank = any(
                isinstance(t, dict) and t.get("type") == "page" and str(t.get("id") or "") != tab_id
                and str(t.get("url") or "").startswith("about:blank")
                for t in cur_targets
            )
            if not has_blank:
                await create_tab("about:blank", port=self.port, background=True, timeout=5.0)
            await _close_targets_via_browser_ws(self.port, [tab_id], timeout=3.0)
        except Exception as exc:
            logger.debug("evict hung chat tab %s failed: %s", tab_id, exc)
        finally:
            if self._chat_tab_id == tab_id:
                self._chat_tab_id = self._chat_tab_url = ""

    @asynccontextmanager
    async def lease_chat_tab(
        self, target_url: str, *, cfg: dict[str, Any] | None = None,
        auto_launch: bool = True, timeout_s: float = 8.0,
    ):
        """Lease the sole 9223 Gemini chat tab under _channel_lock, deduping extras and navigating in-place."""
        async with self._get_lock():
            self._cancel_idle_timer()
            if not await self._ensure_chrome(cfg=cfg, auto_launch=auto_launch):
                raise CdpError("Gemini Web 2 Chrome 未运行")
            targets = await list_targets(self.port, timeout=min(3.0, timeout_s))
            app_tabs = [
                t for t in targets
                if isinstance(t, dict) and t.get("type") == "page" and is_gemini_chat_url(str(t.get("url") or ""))
            ]
            keep = self._pick_chat_tab(app_tabs, target_url)
            dup_ids = [str(t.get("id") or "") for t in app_tabs if t is not keep and str(t.get("id") or "")]
            if dup_ids:
                await _close_targets_via_browser_ws(self.port, dup_ids, timeout=min(3.0, timeout_s))
            reused = bool(keep is not None and keep.get("webSocketDebuggerUrl") and keep.get("id"))
            if reused and keep is not None:
                tab_id, ws_url, cur_url = str(keep["id"]), str(keep["webSocketDebuggerUrl"]), str(keep.get("url") or "")
            else:
                created = await create_tab(target_url, port=self.port, background=True, timeout=min(5.0, timeout_s))
                tab_id = str(created.get("id") or "")
                ws_url = str(created.get("webSocketDebuggerUrl") or "")
                cur_url = str(created.get("url") or target_url)
                if not tab_id or not ws_url:
                    raise CdpError("missing_tab_identity")
            self._chat_tab_id, self._chat_tab_url = tab_id, cur_url
            sess = CdpSession(ws_url)
            evict_tab = False
            try:
                await sess.connect(timeout=min(3.0, timeout_s))
                want_cid = gemini_chat_probe.parse_gemini_chat_url(target_url)
                cur_cid = gemini_chat_probe.parse_gemini_chat_url(cur_url)
                if reused and target_url and (want_cid != cur_cid or (not want_cid and cur_url != target_url)):
                    await sess.send("Page.navigate", {"url": target_url}, timeout=min(5.0, timeout_s))
                    self._chat_tab_url = target_url
                yield sess
            except CdpError as exc:
                if _is_unhealthy_tab_error(exc):
                    evict_tab = True
                raise
            finally:
                try:
                    await asyncio.wait_for(sess.close(), 1.0)
                except Exception:
                    pass
                if evict_tab and tab_id:
                    await self._evict_chat_tab_locked(tab_id, targets=targets)
                else:
                    self._arm_idle_timer()

    @asynccontextmanager
    async def lease_usage_tab(
        self, usage_url: str, *, cfg: dict[str, Any] | None = None,
        auto_launch: bool = False, timeout_s: float = 8.0,
    ):
        """Lease a short-lived background /usage tab under _channel_lock without disturbing the chat tab."""
        async with self._get_lock():
            if not await self._ensure_chrome(cfg=cfg, auto_launch=auto_launch):
                raise CdpError("Gemini Web Chrome 未运行")
            created = await create_tab(usage_url, port=self.port, background=True, timeout=min(5.0, timeout_s))
            tab_id = str(created.get("id") or "")
            ws_url = str(created.get("webSocketDebuggerUrl") or "")
            if not tab_id or not ws_url:
                if tab_id:
                    await _close_targets_via_browser_ws(self.port, [tab_id], timeout=2.0)
                raise CdpError("未获取到用量页 CDP 连接地址")
            sess = CdpSession(ws_url)
            try:
                await sess.connect(timeout=min(5.0, timeout_s))
                yield sess
            finally:
                try:
                    await asyncio.wait_for(sess.close(), 1.0)
                except Exception:
                    pass
                await _close_targets_via_browser_ws(self.port, [tab_id], timeout=3.0)

    async def run_with_chat_tab(
        self, target_url: str, fn: Callable[[CdpSession], Awaitable[T]], *,
        cfg: dict[str, Any] | None = None, auto_launch: bool = True, timeout_s: float = 8.0,
    ) -> T:
        from ..multi_engine.gemini_web_runner import _run_on_web_loop

        async def _inner() -> T:
            async with self.lease_chat_tab(target_url, cfg=cfg, auto_launch=auto_launch, timeout_s=timeout_s) as sess:
                return await fn(sess)

        return await _run_on_web_loop(_inner())

    async def run_with_usage_tab(
        self, usage_url: str, fn: Callable[[CdpSession], Awaitable[T]], *,
        cfg: dict[str, Any] | None = None, auto_launch: bool = False, timeout_s: float = 8.0,
    ) -> T:
        from ..multi_engine.gemini_web_runner import _run_on_web_loop

        async def _inner() -> T:
            async with self.lease_usage_tab(usage_url, cfg=cfg, auto_launch=auto_launch, timeout_s=timeout_s) as sess:
                return await fn(sess)

        return await _run_on_web_loop(_inner())


def get_host_channel(port: int | None = None) -> HostChromeChannel:
    if port is None:
        from ..multi_engine.common import DEFAULT_GEMINI_WEB2_PORT

        port = DEFAULT_GEMINI_WEB2_PORT
    key = int(port)
    with _CHANNELS_LOCK:
        ch = _CHANNELS.get(key)
        if ch is None:
            ch = HostChromeChannel(port=key)
            _CHANNELS[key] = ch
        return ch


def reset_host_channels() -> None:
    """Test helper: cancel timers and clear cached channel singletons."""
    with _CHANNELS_LOCK:
        channels = list(_CHANNELS.values())
        _CHANNELS.clear()
    for ch in channels:
        ch._cancel_idle_timer()
