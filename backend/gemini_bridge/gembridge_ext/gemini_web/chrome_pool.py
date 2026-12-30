"""Local Chrome startup and exclusive, in-memory Gemini tab leases."""
from __future__ import annotations

import asyncio
import logging
import os
import random
import subprocess
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from time import monotonic
from typing import Any
from weakref import WeakKeyDictionary

import httpx

from .cdp_client import (
    DEFAULT_CDP_PORT, CdpError, CdpSession, CdpSessionPool, close_tab, create_tab,
    get_cdp_version, list_gemini_tabs,
)
from .chrome_window import (
    _windows_browser_action,
    _windows_find_chrome_pids,
    _windows_find_chrome_windows,
)
from .virtual_desktop import move_window_to_secondary_desktop

APP_URL = "https://gemini.google.com/app"
logger = logging.getLogger(__name__)
_CDP_RETRY_DELAY_S = 0.25
_ALIVE_RECOVERY_TIMEOUT_S = 8.0
_ALIVE_RECOVERY_POLL_S = 0.4
_STARTUP_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple[str, int | str], asyncio.Lock]] = (
    WeakKeyDictionary()
)


class RateLimitedError(RuntimeError):
    def __init__(self, remaining_s: float, reason: str):
        self.remaining_s = float(remaining_s)
        self.reason = reason
        super().__init__(f"{reason} (cooldown {remaining_s:.1f}s)")


def _default_profile_dir() -> Path:
    override = os.getenv("GEMINI_PROFILE_DIR")
    if override:
        return Path(override)
    return Path.home() / ".gemini-web-profile"


@dataclass
class ChromePoolConfig:
    port: int = DEFAULT_CDP_PORT
    profile_dir: Path = field(default_factory=_default_profile_dir)
    chrome_path: str | None = None
    max_tabs: int = 2
    min_send_interval_s: float = 4.0
    cooldown_s: float = 120.0
    idle_reload_s: float = 60 * 60.0
    foreground: bool = False
    window_mode: str = "minimized"
    startup_url: str = APP_URL
    stall_timeout_s: float = 0.0
    no_output_stall_s: float = 0.0
    auto_approve_mcp: bool = True


def find_chrome_executable() -> str | None:
    override = os.getenv("GEMINI_CHROME_PATH")
    if override and Path(override).is_file():
        return override
    for relative in ("Google/Chrome/Application/chrome.exe",
                     "Microsoft/Edge/Application/msedge.exe",
                     "BraveSoftware/Brave-Browser/Application/brave.exe"):
        for key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            root = os.getenv(key)
            if root and (Path(root) / relative).is_file():
                return str(Path(root) / relative)
    return None


def _is_windows() -> bool:
    return os.name == "nt"


def _startup_lock_keys(cfg: ChromePoolConfig) -> list[tuple[str, int | str]]:
    keys: list[tuple[str, int | str]] = [("port", int(cfg.port))]
    profile_raw = str(getattr(cfg, "profile_dir", "") or "")
    if profile_raw:
        norm_profile = os.path.normcase(os.path.abspath(os.path.expanduser(profile_raw)))
        keys.append(("profile", norm_profile))
    return keys


@asynccontextmanager
async def _acquire_startup_locks(cfg: ChromePoolConfig):
    loop = asyncio.get_running_loop()
    per_loop = _STARTUP_LOCKS.get(loop)
    if per_loop is None:
        per_loop = {}
        _STARTUP_LOCKS[loop] = per_loop
    async with AsyncExitStack() as stack:
        for key in _startup_lock_keys(cfg):
            lock = per_loop.get(key)
            if lock is None:
                lock = asyncio.Lock()
                per_loop[key] = lock
            await stack.enter_async_context(lock)
        yield


async def _cdp_available(port: int, *, timeout: float = 1.5) -> bool:
    try:
        await get_cdp_version(port, timeout=timeout)
        return True
    except (httpx.HTTPError, OSError, CdpError, ValueError):
        return False


def _effective_window_mode(cfg: ChromePoolConfig) -> str:
    mode = str(getattr(cfg, "window_mode", "") or "").strip().lower()
    if mode == "secondary_desktop":
        return "secondary_desktop"
    if mode == "foreground" or cfg.foreground:
        return "foreground"
    return "minimized"


async def ensure_chrome_running(cfg: ChromePoolConfig, *, skip_initial_probe: bool = False) -> bool:
    async with _acquire_startup_locks(cfg):
        if await _cdp_available(cfg.port):
            return False
        if not skip_initial_probe:
            await asyncio.sleep(_CDP_RETRY_DELAY_S)
            if await _cdp_available(cfg.port):
                return False
        if _is_windows():
            alive_pids = await asyncio.to_thread(_windows_find_chrome_pids, cfg)
            if alive_pids:
                logger.warning(
                    "chrome_process_alive_cdp_unresponsive port=%s pids=%s; waiting for CDP recovery",
                    cfg.port,
                    sorted(alive_pids),
                )
                deadline = monotonic() + _ALIVE_RECOVERY_TIMEOUT_S
                while monotonic() < deadline:
                    await asyncio.sleep(_ALIVE_RECOVERY_POLL_S)
                    if await _cdp_available(cfg.port):
                        return False
                    alive_pids = await asyncio.to_thread(_windows_find_chrome_pids, cfg)
                    if not alive_pids:
                        logger.info("chrome_process_exited_during_recovery port=%s; proceeding to cold launch", cfg.port)
                        break
                else:
                    raise CdpError(
                        f"Chrome process (pids={sorted(alive_pids)}) is already running on port {cfg.port}, "
                        f"but CDP did not respond within {_ALIVE_RECOVERY_TIMEOUT_S:.1f}s; "
                        "refusing to launch a duplicate Chrome instance"
                    )
        exe = cfg.chrome_path or find_chrome_executable()
        if not exe:
            raise FileNotFoundError("Set GEMINI_CHROME_PATH to a Chromium executable")
        mode = _effective_window_mode(cfg)
        args = [
            exe, f"--remote-debugging-port={cfg.port}", "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={Path(cfg.profile_dir).expanduser().absolute()}", "--window-size=1280,900",
            "--no-first-run", "--no-default-browser-check",
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
        ]
        if mode == "minimized":
            args.append("--start-minimized")
        start_url = str(cfg.startup_url or APP_URL).strip() or APP_URL
        args.append(start_url)
        streams = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if os.name == "nt":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            popen_kw: dict[str, Any] = dict(streams)
            if mode == "secondary_desktop":
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = 4  # SW_SHOWNOACTIVATE
                popen_kw["startupinfo"] = startupinfo
            try:
                subprocess.Popen(args, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **popen_kw)
            except PermissionError:
                subprocess.Popen(args, creationflags=flags, **popen_kw)
        else:
            subprocess.Popen(args, start_new_session=True, **streams)
        logger.info("chrome_launched port=%s mode=%s startup_url=%s", cfg.port, mode, start_url)
        async with asyncio.timeout(15):
            while not await _cdp_available(cfg.port):
                await asyncio.sleep(0.25)
        if mode == "secondary_desktop" and os.name == "nt":
            for _ in range(10):
                res = await asyncio.to_thread(_windows_move_to_secondary_desktop, cfg)
                if res.get("moved") or res.get("reason") in ("unsupported_platform", "unsupported_windows_build"):
                    break
                await asyncio.sleep(0.25)
        return True


def _windows_move_to_secondary_desktop(cfg: ChromePoolConfig) -> dict[str, Any]:
    if os.name != "nt":
        return {"ok": False, "moved": False, "hwndCount": 0, "reason": "unsupported_platform"}
    import ctypes as ct
    from ctypes import wintypes as wt

    user = ct.WinDLL("user32", use_last_error=True)
    windows = _windows_find_chrome_windows(cfg)
    if not windows:
        return {"ok": False, "moved": False, "hwndCount": 0, "reason": "window_not_found"}
    moved_any = False
    last_res: dict[str, Any] = {"ok": False, "moved": False}
    for win in windows:
        hwnd = int(win["hwnd"])
        if win.get("minimized"):
            user.ShowWindow(wt.HWND(hwnd), 4)  # SW_SHOWNOACTIVATE (avoid stealing focus / switching virtual desktop)
        res = move_window_to_secondary_desktop(hwnd, create_if_missing=True)
        last_res = res
        logger.info("chrome_secondary_move hwnd=%s target_index=1 result=%s", hwnd, res)
        if res.get("moved"):
            moved_any = True
    return {**last_res, "ok": moved_any, "moved": moved_any, "hwndCount": len(windows)}


def is_chrome_on_current_desktop(cfg: ChromePoolConfig) -> bool:
    """Fail-closed check: True only when Chrome has a window confirmed on the current desktop."""
    if os.name != "nt":
        return True
    windows = _windows_find_chrome_windows(cfg)
    if not windows:
        return False
    return all(w.get("onCurrentDesktop") is True for w in windows)


async def inspect_chrome_window_state(
    cfg: ChromePoolConfig, *, cdp_running: bool | None = None,
) -> dict[str, Any]:
    running = (await _cdp_available(cfg.port)) if cdp_running is None else bool(cdp_running)
    if not running:
        return {
            "windowState": "closed",
            "cdpRunning": False,
            "hwndCount": 0,
            "minimized": False,
            "onCurrentDesktop": None,
        }
    if os.name != "nt":
        return {
            "windowState": "current_desktop",
            "cdpRunning": True,
            "hwndCount": 0,
            "minimized": False,
            "onCurrentDesktop": True,
        }
    windows = await asyncio.to_thread(_windows_find_chrome_windows, cfg)
    if not windows:
        return {
            "windowState": "minimized",
            "cdpRunning": True,
            "hwndCount": 0,
            "minimized": True,
            "onCurrentDesktop": None,
        }
    active = [w for w in windows if not w.get("minimized")]
    if not active:
        return {
            "windowState": "minimized",
            "cdpRunning": True,
            "hwndCount": len(windows),
            "minimized": True,
            "onCurrentDesktop": windows[0].get("onCurrentDesktop"),
        }
    if any(w.get("onCurrentDesktop") is False for w in active):
        return {
            "windowState": "other_desktop",
            "cdpRunning": True,
            "hwndCount": len(windows),
            "minimized": False,
            "onCurrentDesktop": False,
        }
    return {
        "windowState": "current_desktop",
        "cdpRunning": True,
        "hwndCount": len(windows),
        "minimized": False,
        "onCurrentDesktop": True,
    }


async def bring_chrome_to_front(cfg: ChromePoolConfig) -> dict[str, Any]:
    if not await _cdp_available(cfg.port):
        launched = await ensure_chrome_running(
            replace(cfg, foreground=True, window_mode="foreground"),
            skip_initial_probe=True,
        )
        if launched:
            return {"ok": True, "launched": True, "restored": 0, "windowState": "current_desktop"}
    restored = 0
    if _is_windows():
        restored = await asyncio.to_thread(_windows_browser_action, cfg, terminate=False)
    state = await inspect_chrome_window_state(cfg, cdp_running=True)
    return {"ok": bool(restored), "launched": False, "restored": restored, "windowState": state["windowState"]}


async def move_chrome_to_secondary_desktop(cfg: ChromePoolConfig) -> dict[str, Any]:
    if not await _cdp_available(cfg.port):
        launched = await ensure_chrome_running(
            replace(cfg, foreground=False, window_mode="secondary_desktop"),
            skip_initial_probe=True,
        )
        if launched:
            state = await inspect_chrome_window_state(cfg, cdp_running=True)
            moved = state["windowState"] == "other_desktop"
            msg = (
                "已在独立桌面启动 Chrome"
                if moved
                else "已启动 Chrome，但自动移至独立桌面未生效，请按 Win+Tab 手动拖至第二桌面"
            )
            return {"ok": True, "launched": True, "moved": moved, "windowState": state["windowState"], "message": msg}
    res = await asyncio.to_thread(_windows_move_to_secondary_desktop, cfg) if _is_windows() else {
        "ok": False, "moved": False, "reason": "unsupported_platform",
    }
    state = await inspect_chrome_window_state(cfg, cdp_running=True)
    moved = bool(res.get("moved")) or state["windowState"] == "other_desktop"
    msg = (
        "已移至独立桌面"
        if moved
        else "自动移至独立桌面失败（已还原窗口），请按 Win+Tab 手动拖至第二桌面"
    )
    return {
        "ok": moved,
        "launched": False,
        "moved": moved,
        "windowState": state["windowState"],
        "reason": str(res.get("reason") or ""),
        "message": msg,
    }


@dataclass
class TabLease:
    tab_id: str
    ws_url: str
    cdp: CdpSession
    reused: bool
    idle_seconds: float
    created_at: float


class ChromeTabPool:
    def __init__(self, config: ChromePoolConfig | None = None):
        self.config = config or ChromePoolConfig()
        if self.config.max_tabs < 1:
            raise ValueError("max_tabs must be positive")
        self._sessions = CdpSessionPool()
        self._busy: dict[str, TabLease] = {}
        self._owned_tabs: set[str] = set()
        self._reaping_tabs: set[str] = set()
        self._released: dict[str, float] = {}
        self._dirty_tabs: set[str] = set()
        self._lock = asyncio.Lock()
        self._changed = asyncio.Event()
        self._pacing = asyncio.Lock()
        self.send_lock = asyncio.Lock()
        self._next_send = 0.0
        self.cooldown_until = 0.0
        self._reason = ""
        self.download_lock = asyncio.Lock()
        self._draining = False
        self._closed = False
        self._drain_waiters = 0
        self._strict_waiters: dict[str, int] = {}

    def mark_dirty(self, tab_id: str) -> None:
        if tab_id:
            self._dirty_tabs.add(tab_id)

    def is_dirty(self, tab_id: str) -> bool:
        return tab_id in self._dirty_tabs

    def consume_dirty(self, tab_id: str) -> bool:
        if tab_id in self._dirty_tabs:
            self._dirty_tabs.discard(tab_id)
            return True
        return False

    def cooldown_remaining_s(self) -> float:
        return max(0.0, self.cooldown_until - monotonic())

    def trigger_cooldown(self, reason: str, seconds: float | None = None) -> None:
        until = monotonic() + (self.config.cooldown_s if seconds is None else seconds)
        if until >= self.cooldown_until:
            self.cooldown_until, self._reason = until, reason
        self._changed.set()

    def check_cooldown(self) -> None:
        remaining = self.cooldown_remaining_s()
        if remaining:
            raise RateLimitedError(remaining, self._reason)

    async def wait_pacing(self) -> None:
        async with self._pacing:
            self.check_cooldown()
            while (delay := self._next_send - monotonic()) > 0:
                await asyncio.sleep(delay)
                self.check_cooldown()
            self.mark_sent()

    def mark_sent(self) -> None:
        interval = float(self.config.min_send_interval_s)
        jitter = interval * random.uniform(1.0, 1.45) if interval > 0 else 0.0
        self._next_send = monotonic() + jitter

    async def acquire_tab(self, preferred_tab_id=None, new_chat=False, *, strict_affinity: bool = False) -> TabLease:
        # The driver resets a reused conversation after checking for sign-in.
        cfg = self.config
        track_strict = bool(strict_affinity and preferred_tab_id)
        if track_strict:
            self._strict_waiters[preferred_tab_id] = self._strict_waiters.get(preferred_tab_id, 0) + 1
        try:
            while True:
                self.check_cooldown()
                async with self._lock:
                    if self._draining or self._closed:
                        raise RuntimeError("ChromeTabPool is draining or closed")
                    self.check_cooldown()
                    if track_strict and preferred_tab_id in self._busy:
                        self._changed.clear()
                    elif len(self._busy) < cfg.max_tabs:
                        just_launched = (await ensure_chrome_running(cfg)) is True
                        tabs = await list_gemini_tabs(cfg.port)
                        if just_launched and not tabs:
                            cold_deadline = monotonic() + 2.0
                            while monotonic() < cold_deadline:
                                await asyncio.sleep(0.2)
                                tabs = await list_gemini_tabs(cfg.port)
                                if tabs:
                                    break
                        live_ids = {t["id"] for t in tabs}
                        for stale in (
                            self._dirty_tabs | self._released.keys() | self._owned_tabs
                        ) - self._busy.keys() - self._reaping_tabs - live_ids:
                            self._released.pop(stale, None)
                            self._dirty_tabs.discard(stale)
                            self._owned_tabs.discard(stale)
                        reserved = {
                            tid for tid, cnt in self._strict_waiters.items()
                            if cnt > 0 and not (track_strict and tid == preferred_tab_id)
                        }
                        free = [
                            t for t in tabs
                            if t["id"] not in self._busy
                            and t["id"] not in reserved
                            and t["id"] not in self._reaping_tabs
                        ]
                        ordered = (
                            [t for t in free if t["id"] == preferred_tab_id]
                            + [t for t in free if t["id"] != preferred_tab_id]
                        )
                        reused = False
                        key, ws, cdp = "", "", None
                        for cand in ordered:
                            cand_key = str(cand.get("id") or "")
                            cand_ws = str(cand.get("wsUrl") or cand.get("webSocketDebuggerUrl") or "")
                            if not cand_key or not cand_ws:
                                continue
                            try:
                                cdp = await self._sessions.acquire(cand_key, cand_ws)
                                cand_url = str(cand.get("url") or "")
                                fresh_cold_tab = just_launched and (
                                    not cand_url
                                    or cand_url.rstrip("/") == APP_URL.rstrip("/")
                                    or "/app/" not in cand_url
                                )
                                key, ws, reused = cand_key, cand_ws, not fresh_cold_tab
                                break
                            except Exception:
                                await self._sessions.close_tab(cand_key)
                                self._released.pop(cand_key, None)
                        created_new = False
                        if cdp is None:
                            bg = _effective_window_mode(cfg) != "foreground"
                            tab = await create_tab(APP_URL, cfg.port, background=bg)
                            key = str(tab.get("id") or "")
                            ws = str(tab.get("wsUrl") or tab.get("webSocketDebuggerUrl") or "")
                            if key:
                                self._owned_tabs.add(key)
                                created_new = True
                                logger.info("chrome_tab_created tab_id=%s url=%s source=pool_acquire", key, APP_URL)
                        try:
                            if cdp is None:
                                cdp = await self._sessions.acquire(key, ws)
                            self.check_cooldown()
                            now = monotonic()
                            lease = TabLease(key, ws, cdp, reused, now - self._released.pop(key, now), now)
                            self._busy[key] = lease
                            return lease
                        except BaseException:
                            if created_new and key:
                                with suppress(Exception):
                                    await self._sessions.close_tab(key)
                                closed = False
                                with suppress(Exception):
                                    closed = bool(await close_tab(key, cfg.port))
                                if closed:
                                    self._owned_tabs.discard(key)
                            raise
                    else:
                        self._changed.clear()
                await self._changed.wait()
        finally:
            if track_strict:
                rem = self._strict_waiters.get(preferred_tab_id, 0) - 1
                if rem > 0:
                    self._strict_waiters[preferred_tab_id] = rem
                else:
                    self._strict_waiters.pop(preferred_tab_id, None)

    async def _reap_owned_blank_tabs(self, *, keep_tab_id: str = "") -> None:
        """Close surplus idle pool-owned /app tabs outside the pool lock, keeping 1 warm slot."""
        if len(self._owned_tabs) <= 1 or self._draining or self._closed:
            return
        snapshot_ts = monotonic()
        try:
            tabs = await list_gemini_tabs(self.config.port)
        except Exception:
            return
        live = {str(t.get("id") or ""): str(t.get("url") or "") for t in tabs}
        to_close: list[str] = []
        async with self._lock:
            if self._draining or self._closed:
                return
            recent_ids = {tid for tid, ts in self._released.items() if ts > snapshot_ts}
            self._owned_tabs.intersection_update(
                live.keys() | self._busy.keys() | self._reaping_tabs | recent_ids
            )
            reserved = {tid for tid, cnt in self._strict_waiters.items() if cnt > 0}
            blanks = [
                tid for tid in self._owned_tabs
                if tid not in self._busy
                and tid not in reserved
                and tid not in self._reaping_tabs
                and tid not in recent_ids
                and live.get(tid, "").rstrip("/") == APP_URL.rstrip("/")
            ]
            if len(blanks) <= 1:
                return
            keep = (
                keep_tab_id
                if keep_tab_id in blanks
                else max(blanks, key=lambda tid: self._released.get(tid, -1.0))
            )
            to_close = [tid for tid in blanks if tid != keep]
            self._reaping_tabs.update(to_close)

        closed_ids: list[str] = []
        try:
            for tid in to_close:
                try:
                    fresh_tabs = await list_gemini_tabs(self.config.port)
                    fresh_url = next(
                        (str(t.get("url") or "") for t in fresh_tabs if str(t.get("id") or "") == tid),
                        None,
                    )
                    if fresh_url is None or fresh_url.rstrip("/") != APP_URL.rstrip("/"):
                        continue
                    if await close_tab(tid, self.config.port):
                        await self._sessions.close_tab(tid)
                        closed_ids.append(tid)
                        logger.info("chrome_tab_reaped tab_id=%s url=%s source=pool_release", tid, APP_URL)
                except Exception:
                    logger.debug("chrome_tab_reap_failed tab_id=%s", tid, exc_info=True)
        finally:
            async with self._lock:
                self._reaping_tabs.difference_update(to_close)
                for tid in closed_ids:
                    self._owned_tabs.discard(tid)
                    self._released.pop(tid, None)
                    self._dirty_tabs.discard(tid)
                if to_close:
                    self._changed.set()

    async def release_tab(
        self,
        lease: TabLease,
        *,
        preserve_released: float | None = None,
        restore_released: bool = False,
    ) -> None:
        if (restore_released or len(self._owned_tabs) <= 1) and not self._lock.locked() and lease.cdp.is_connected:
            if self._busy.get(lease.tab_id) is not lease:
                return
            if restore_released:
                if preserve_released is not None:
                    self._released[lease.tab_id] = preserve_released
                else:
                    self._released.pop(lease.tab_id, None)
            else:
                self._released[lease.tab_id] = monotonic()
            del self._busy[lease.tab_id]
            self._changed.set()
            return

        async def _do_release() -> None:
            should_reap = False
            async with self._lock:
                if self._busy.get(lease.tab_id) is not lease:
                    return
                try:
                    if restore_released:
                        if preserve_released is not None:
                            self._released[lease.tab_id] = preserve_released
                        else:
                            self._released.pop(lease.tab_id, None)
                    elif lease.cdp.is_connected:
                        self._released[lease.tab_id] = monotonic()
                    else:
                        self._released.pop(lease.tab_id, None)
                    if not lease.cdp.is_connected:
                        await self._sessions.close_tab(lease.tab_id)
                finally:
                    if self._busy.get(lease.tab_id) is lease:
                        del self._busy[lease.tab_id]
                    should_reap = (not restore_released) and len(self._owned_tabs) > 1
                    self._changed.set()
            if should_reap:
                try:
                    await self._reap_owned_blank_tabs(keep_tab_id=lease.tab_id)
                except Exception:
                    logger.debug("chrome_tab_reap_error", exc_info=True)

        await asyncio.shield(asyncio.create_task(_do_release()))

    @asynccontextmanager
    async def try_lease_existing_tab(self, tabs: list[dict]):
        """Non-blocking exclusive lease of an idle existing tab for UI probing."""
        lease: TabLease | None = None
        prev_released: float | None = None
        async with self._lock:
            if not (self._draining or self._closed):
                for tab in tabs:
                    key = str(tab.get("id") or "")
                    ws = str(tab.get("wsUrl") or tab.get("webSocketDebuggerUrl") or "")
                    if not key or not ws or key in self._busy or key in self._reaping_tabs:
                        continue
                    try:
                        cdp = await self._sessions.acquire(key, ws)
                    except Exception:
                        await self._sessions.close_tab(key)
                        continue
                    now = monotonic()
                    prev_released = self._released.get(key)
                    idle = now - prev_released if prev_released is not None else 0.0
                    lease = TabLease(key, ws, cdp, True, idle, now)
                    self._busy[key] = lease
                    break
        if lease is None:
            yield None
            return
        try:
            yield lease
        finally:
            await self.release_tab(lease, preserve_released=prev_released, restore_released=True)

    @asynccontextmanager
    async def lease_tab(self, preferred_tab_id=None, new_chat=False, *, strict_affinity: bool = False):
        lease = await self.acquire_tab(preferred_tab_id, new_chat, strict_affinity=strict_affinity)
        try:
            yield lease
        finally:
            try:
                if getattr(lease.cdp, "is_connected", True):
                    await lease.cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": False}, timeout=1.0)
            except Exception:
                pass
            finally:
                await self.release_tab(lease)

    def get_status(self) -> dict:
        return {"max_tabs": self.config.max_tabs, "busy": len(self._busy),
                "tab_ids": list(self._busy), "cooldown_remaining_s": self.cooldown_remaining_s()}

    async def drain_and_close(self) -> None:
        async with self._lock:
            if self._closed:
                return
            self._drain_waiters += 1
            self._draining = True
            self._changed.set()
        try:
            while True:
                async with self._lock:
                    if self._closed:
                        return
                    if not self._busy and not self._reaping_tabs:
                        await self._close_all_locked()
                        self._closed = True
                        self._changed.set()
                        return
                    self._changed.clear()
                await self._changed.wait()
        finally:
            async with self._lock:
                self._drain_waiters = max(0, self._drain_waiters - 1)
                if self._drain_waiters == 0 and not self._closed:
                    self._draining = False
                    self._changed.set()

    async def _close_all_locked(self) -> None:
        # Disconnect CDP without closing the user's browser tabs.
        await self._sessions.close_all()
        self._busy.clear()
        self._owned_tabs.clear()
        self._reaping_tabs.clear()
        self._released.clear()
        self._dirty_tabs.clear()
        self._changed.set()

    async def close_all(self) -> None:
        async with self._lock:
            await self._close_all_locked()


async def restart_chrome(pool: ChromeTabPool, cfg: ChromePoolConfig) -> dict[str, Any]:
    await pool.close_all()
    terminated = 0
    if os.name == "nt":
        terminated = await asyncio.to_thread(_windows_browser_action, cfg, terminate=True)
    async with asyncio.timeout(5):
        while await _cdp_available(cfg.port):
            if not terminated:
                return {"ok": False, "error": "No matching Chrome process", "terminated": 0}
            await asyncio.sleep(0.15)
    await ensure_chrome_running(cfg)
    return {"ok": True, "terminated": terminated}
