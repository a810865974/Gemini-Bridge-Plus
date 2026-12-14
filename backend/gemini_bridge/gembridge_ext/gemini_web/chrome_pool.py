"""Local Chrome startup and exclusive, in-memory Gemini tab leases."""
from __future__ import annotations

import asyncio
import os
import subprocess
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic

import httpx

from .cdp_client import (
    DEFAULT_CDP_PORT, CdpError, CdpSession, CdpSessionPool, create_tab, get_cdp_version,
    list_gemini_tabs,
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
    legacy = Path.home() / ".local" / "share" / "gemini-web-bot" / "chrome-profile"
    if legacy.is_dir():
        return legacy
    return Path.home() / ".gemini-web-profile"


@dataclass
class ChromePoolConfig:
    port: int = DEFAULT_CDP_PORT
    profile_dir: Path = field(default_factory=_default_profile_dir)
    chrome_path: str | None = None
    max_tabs: int = 4
    min_send_interval_s: float = 4.0
    cooldown_s: float = 120.0
    idle_reload_s: float = 20 * 60.0
    foreground: bool = False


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


async def ensure_chrome_running(cfg: ChromePoolConfig) -> None:
    try:
        await get_cdp_version(cfg.port)
        return
    except (httpx.HTTPError, OSError, CdpError, ValueError):
        pass
    exe = cfg.chrome_path or find_chrome_executable()
    if not exe:
        raise FileNotFoundError("Set GEMINI_CHROME_PATH to a Chromium executable")
    args = [
        exe, f"--remote-debugging-port={cfg.port}", "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={cfg.profile_dir}", "--window-size=1280,900",
        "--no-first-run", "--no-default-browser-check", "--disable-background-timer-throttling",
        "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding", APP_URL,
    ]
    streams = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            subprocess.Popen(args, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **streams)
        except PermissionError:
            subprocess.Popen(args, creationflags=flags, **streams)
    else:
        subprocess.Popen(args, start_new_session=True, **streams)
    async with asyncio.timeout(15):
        while True:
            try:
                await get_cdp_version(cfg.port)
                return
            except (httpx.HTTPError, OSError, CdpError, ValueError):
                await asyncio.sleep(0.25)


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
        self._lock = asyncio.Lock()
        self._changed = asyncio.Event()
        self._pacing = asyncio.Lock()
        self.send_lock = asyncio.Lock()
        self._next_send = 0.0
        self.cooldown_until = 0.0
        self._reason = ""
        self.download_lock = asyncio.Lock()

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

    async def acquire_tab(self, preferred_tab_id=None, new_chat=False) -> TabLease:
        # The driver resets a reused conversation after checking for sign-in.
        cfg = self.config
        while True:
            self.check_cooldown()
            async with self._lock:
                self.check_cooldown()
                if len(self._busy) < cfg.max_tabs:
                    await ensure_chrome_running(cfg)
                    tabs = await list_gemini_tabs(cfg.port)
                    free = [t for t in tabs if t["id"] not in self._busy]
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
                            key, ws, reused = cand_key, cand_ws, True
                            break
                        except Exception:
                            await self._sessions.close_tab(cand_key)
                            self._released.pop(cand_key, None)
                    if cdp is None:
                        tab = await create_tab(APP_URL, cfg.port, background=not cfg.foreground)
                        key = str(tab.get("id") or "")
                        ws = str(tab.get("wsUrl") or tab.get("webSocketDebuggerUrl") or "")
                        cdp = await self._sessions.acquire(key, ws)
                    self.check_cooldown()
                    now = monotonic()
                    lease = TabLease(key, ws, cdp, reused, now - self._released.pop(key, now), now)
                    self._busy[key] = lease
                    return lease
                self._changed.clear()
            await self._changed.wait()

    async def release_tab(self, lease: TabLease) -> None:
        if self._busy.get(lease.tab_id) is lease:
            del self._busy[lease.tab_id]
            if lease.cdp.is_connected:
                self._released[lease.tab_id] = monotonic()
            else:
                self._released.pop(lease.tab_id, None)
                await self._sessions.close_tab(lease.tab_id)
            self._changed.set()

    @asynccontextmanager
    async def lease_tab(self, preferred_tab_id=None, new_chat=False):
        lease = await self.acquire_tab(preferred_tab_id, new_chat)
        try:
            yield lease
        finally:
            await self.release_tab(lease)

    def get_status(self) -> dict:
        return {"max_tabs": self.config.max_tabs, "busy": len(self._busy),
                "tab_ids": list(self._busy), "cooldown_remaining_s": self.cooldown_remaining_s()}

    async def close_all(self) -> None:
        # Disconnect CDP without closing the user's browser tabs.
        async with self._lock:
            await self._sessions.close_all()
            self._busy.clear()
            self._released.clear()
            self._changed.set()
