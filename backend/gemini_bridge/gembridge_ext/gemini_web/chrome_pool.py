"""Local Chrome startup and exclusive, in-memory Gemini tab leases."""
from __future__ import annotations

import asyncio
import os
import subprocess
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from time import monotonic
from typing import Any

import httpx

from .cdp_client import (
    DEFAULT_CDP_PORT, CdpError, CdpSession, CdpSessionPool, create_tab, get_cdp_version,
    list_gemini_tabs,
)
from .virtual_desktop import (
    is_window_on_current_desktop,
    move_window_to_current_desktop,
    move_window_to_secondary_desktop,
)

APP_URL = "https://gemini.google.com/app"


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
    stall_timeout_s: float = 90.0
    no_output_stall_s: float = 150.0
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


async def _cdp_available(port: int, *, timeout: float = 0.35) -> bool:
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
    if not skip_initial_probe and await _cdp_available(cfg.port):
        return False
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
    args.append(APP_URL)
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


def _matches_browser(args: list[str], cfg: ChromePoolConfig, *, require_profile: bool = False) -> bool:
    # Match whole switches only, never a substring of a URL, path or longer port.
    switches = {}
    for arg in args[1:]:
        if arg == "--":
            break
        key, _, value = arg.partition("=")
        switches[key] = value
    if "--type" in switches:
        return False  # Only the browser process owns the profile and its windows.
    profile = switches.get("--user-data-dir")
    profile_matches = bool(
        profile and cfg.profile_dir and os.path.isabs(profile)
        and os.path.normcase(os.path.normpath(profile)) ==
        os.path.normcase(os.path.abspath(os.path.expanduser(cfg.profile_dir)))
    )
    if require_profile:
        return profile_matches
    if switches.get("--remote-debugging-port") == str(cfg.port):
        return True
    return profile_matches


def _windows_browser_action(cfg: ChromePoolConfig, *, terminate: bool) -> int:
    import ctypes as ct
    from ctypes import wintypes as wt

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    user = ct.WinDLL("user32", use_last_error=True)
    kernel.OpenProcess.restype = wt.HANDLE
    split_args = ct.WinDLL("shell32").CommandLineToArgvW
    split_args.argtypes = [wt.LPCWSTR, ct.POINTER(ct.c_int)]
    split_args.restype = ct.POINTER(wt.LPWSTR)
    query = ct.WinDLL("ntdll").NtQueryInformationProcess
    names = {"chrome.exe", "msedge.exe", "brave.exe", "chromium.exe"}
    pids = (wt.DWORD * 1024)()
    size = wt.DWORD()
    while True:
        if not kernel.K32EnumProcesses(pids, ct.sizeof(pids), ct.byref(size)):
            raise ct.WinError(ct.get_last_error())
        if size.value < ct.sizeof(pids):
            break
        pids = (wt.DWORD * (2 * len(pids)))()

    def matches(handle):
        image = ct.create_unicode_buffer(32768)
        length = wt.DWORD(len(image))
        if not kernel.QueryFullProcessImageNameW(handle, 0, image, ct.byref(length)):
            return False
        if Path(image.value).name.lower() not in names:
            return False
        # ProcessCommandLineInformation (60) returns a UNICODE_STRING followed by its data.
        buf = ct.create_string_buffer(65536 + 2 * ct.sizeof(ct.c_void_p))
        if query(handle, 60, buf, ct.sizeof(buf), None) != 0:
            return False
        cmd = wt.LPWSTR.from_buffer(buf, ct.sizeof(ct.c_void_p)).value
        if not cmd:
            return False
        count = ct.c_int()
        argv = split_args(cmd, ct.byref(count))
        if not argv:
            return False
        try:
            return _matches_browser(argv[:count.value], cfg, require_profile=terminate)
        finally:
            kernel.LocalFree(argv)

    affected = 0
    current_pid = wt.DWORD()
    restore_hwnds: list[int] = []

    @ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def restore(hwnd, pid):
        window = wt.HWND(hwnd)
        user.GetWindowThreadProcessId(window, ct.byref(current_pid))
        if current_pid.value == pid and user.IsWindowVisible(window):
            name = ct.create_unicode_buffer(256)
            user.GetClassNameW(window, name, len(name))
            if name.value.startswith("Chrome_WidgetWin_"):
                restore_hwnds.append(int(hwnd))
        return True

    # Keep the verified handle open through the action to prevent PID reuse.
    for pid in pids[:size.value // ct.sizeof(wt.DWORD)]:
        handle = wt.HANDLE(kernel.OpenProcess(0x1000, False, pid))  # QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        try:
            if not matches(handle):
                continue
            if terminate:
                target = wt.HANDLE(kernel.OpenProcess(0x100001, False, pid))  # SYNCHRONIZE | TERMINATE
                if not target:
                    raise ct.WinError(ct.get_last_error())
                try:
                    if not kernel.TerminateProcess(target, 0):
                        raise ct.WinError(ct.get_last_error())
                    if kernel.WaitForSingleObject(target, 3000) != 0:
                        raise TimeoutError("Chrome process did not exit")
                    affected += 1
                finally:
                    kernel.CloseHandle(target)
            elif not user.EnumWindows(restore, pid):
                raise ct.WinError(ct.get_last_error())
        finally:
            kernel.CloseHandle(handle)
    for hwnd_int in restore_hwnds:
        if is_window_on_current_desktop(hwnd_int) is not True:
            if not move_window_to_current_desktop(hwnd_int):
                continue
        window = wt.HWND(hwnd_int)
        user.ShowWindow(window, 9)  # SW_RESTORE
        user.SetForegroundWindow(window)
        affected += 1
    return affected


def _windows_find_chrome_windows(cfg: ChromePoolConfig) -> list[dict[str, Any]]:
    if os.name != "nt":
        return []
    import ctypes as ct
    from ctypes import wintypes as wt

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    user = ct.WinDLL("user32", use_last_error=True)
    kernel.OpenProcess.restype = wt.HANDLE
    split_args = ct.WinDLL("shell32").CommandLineToArgvW
    split_args.argtypes = [wt.LPCWSTR, ct.POINTER(ct.c_int)]
    split_args.restype = ct.POINTER(wt.LPWSTR)
    query = ct.WinDLL("ntdll").NtQueryInformationProcess
    names = {"chrome.exe", "msedge.exe", "brave.exe", "chromium.exe"}
    pids = (wt.DWORD * 1024)()
    size = wt.DWORD()
    while True:
        if not kernel.K32EnumProcesses(pids, ct.sizeof(pids), ct.byref(size)):
            return []
        if size.value < ct.sizeof(pids):
            break
        pids = (wt.DWORD * (2 * len(pids)))()

    matched_pids: set[int] = set()
    for pid in pids[:size.value // ct.sizeof(wt.DWORD)]:
        handle = wt.HANDLE(kernel.OpenProcess(0x1000, False, pid))
        if not handle:
            continue
        try:
            image = ct.create_unicode_buffer(32768)
            length = wt.DWORD(len(image))
            if not kernel.QueryFullProcessImageNameW(handle, 0, image, ct.byref(length)):
                continue
            if Path(image.value).name.lower() not in names:
                continue
            buf = ct.create_string_buffer(65536 + 2 * ct.sizeof(ct.c_void_p))
            if query(handle, 60, buf, ct.sizeof(buf), None) != 0:
                continue
            cmd = wt.LPWSTR.from_buffer(buf, ct.sizeof(ct.c_void_p)).value
            if not cmd:
                continue
            count = ct.c_int()
            argv = split_args(cmd, ct.byref(count))
            if not argv:
                continue
            try:
                if _matches_browser(argv[:count.value], cfg, require_profile=False):
                    matched_pids.add(int(pid))
            finally:
                kernel.LocalFree(argv)
        finally:
            kernel.CloseHandle(handle)

    if not matched_pids:
        return []
    raw_windows: list[tuple[int, bool]] = []
    current_pid = wt.DWORD()

    @ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def collect(hwnd, _lparam):
        window = wt.HWND(hwnd)
        user.GetWindowThreadProcessId(window, ct.byref(current_pid))
        if int(current_pid.value) in matched_pids and user.IsWindowVisible(window):
            name = ct.create_unicode_buffer(256)
            user.GetClassNameW(window, name, len(name))
            if name.value.startswith("Chrome_WidgetWin_") and user.GetWindowTextLengthW(window) > 0:
                raw_windows.append((int(hwnd), bool(user.IsIconic(window))))
        return True

    user.EnumWindows(collect, 0)
    return [
        {
            "hwnd": hwnd_int,
            "minimized": minimized,
            "onCurrentDesktop": is_window_on_current_desktop(hwnd_int),
        }
        for hwnd_int, minimized in raw_windows
    ]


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
        if win.get("onCurrentDesktop") is False and not win.get("minimized"):
            moved_any = True
            last_res = {"ok": True, "moved": True, "alreadyOnSecondary": True}
            continue
        res = move_window_to_secondary_desktop(hwnd, create_if_missing=True)
        last_res = res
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
        await ensure_chrome_running(replace(cfg, foreground=True, window_mode="foreground"), skip_initial_probe=True)
        return {"ok": True, "launched": True, "restored": 0, "windowState": "current_desktop"}
    restored = 0
    if os.name == "nt":
        restored = await asyncio.to_thread(_windows_browser_action, cfg, terminate=False)
    state = await inspect_chrome_window_state(cfg, cdp_running=True)
    return {"ok": bool(restored), "launched": False, "restored": restored, "windowState": state["windowState"]}


async def move_chrome_to_secondary_desktop(cfg: ChromePoolConfig) -> dict[str, Any]:
    if not await _cdp_available(cfg.port):
        await ensure_chrome_running(
            replace(cfg, foreground=False, window_mode="secondary_desktop"),
            skip_initial_probe=True,
        )
        state = await inspect_chrome_window_state(cfg, cdp_running=True)
        moved = state["windowState"] == "other_desktop"
        msg = (
            "已在独立桌面启动 Chrome"
            if moved
            else "已启动 Chrome，但自动移至独立桌面未生效，请按 Win+Tab 手动拖至第二桌面"
        )
        return {"ok": True, "launched": True, "moved": moved, "windowState": state["windowState"], "message": msg}
    res = await asyncio.to_thread(_windows_move_to_secondary_desktop, cfg) if os.name == "nt" else {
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
        self._released: dict[str, float] = {}
        self._tab_turns: dict[str, int] = {}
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

    def record_turn(self, tab_id: str, new_chat: bool) -> None:
        if new_chat:
            self._dirty_tabs.discard(tab_id)
        self._tab_turns[tab_id] = 1 if new_chat else self._tab_turns.get(tab_id, 0) + 1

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

    def decide_new_chat(self, tab_id: str, reuse_chat_limit: str,
                        has_explicit_conversation_id: bool) -> bool:
        if tab_id in self._dirty_tabs:
            return True
        if has_explicit_conversation_id:
            return False
        turns = self._tab_turns.get(tab_id, 0)
        if reuse_chat_limit == "1":
            return True
        if reuse_chat_limit in ("5", "20"):
            return turns >= int(reuse_chat_limit)
        lease = self._busy.get(tab_id)
        now = monotonic()
        idle = lease.idle_seconds if lease else now - self._released.get(tab_id, now)
        return turns >= 6 or idle >= 3600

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
        self._next_send = monotonic() + self.config.min_send_interval_s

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
                        for stale in (self._tab_turns.keys() | self._dirty_tabs | self._released.keys()) - self._busy.keys() - live_ids:
                            self._tab_turns.pop(stale, None)
                            self._released.pop(stale, None)
                            self._dirty_tabs.discard(stale)
                        reserved = {
                            tid for tid, cnt in self._strict_waiters.items()
                            if cnt > 0 and not (track_strict and tid == preferred_tab_id)
                        }
                        free = [t for t in tabs if t["id"] not in self._busy and t["id"] not in reserved]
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
                        if cdp is None:
                            bg = _effective_window_mode(cfg) != "foreground"
                            tab = await create_tab(APP_URL, cfg.port, background=bg)
                            key = str(tab.get("id") or "")
                            ws = str(tab.get("wsUrl") or tab.get("webSocketDebuggerUrl") or "")
                            cdp = await self._sessions.acquire(key, ws)
                        self.check_cooldown()
                        now = monotonic()
                        lease = TabLease(key, ws, cdp, reused, now - self._released.pop(key, now), now)
                        self._busy[key] = lease
                        return lease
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

    async def release_tab(
        self,
        lease: TabLease,
        *,
        preserve_released: float | None = None,
        restore_released: bool = False,
    ) -> None:
        if not self._lock.locked() and lease.cdp.is_connected:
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
                    self._changed.set()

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
                    if not key or not ws or key in self._busy:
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
                    if not self._busy:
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
        self._released.clear()
        self._tab_turns.clear()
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
