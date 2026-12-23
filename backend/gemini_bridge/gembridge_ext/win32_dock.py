"""Pure Win32 magnetic docking, 3:1 split layout, and follow-minimize support (stdlib ctypes only, MIT)."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

if sys.platform == "win32":
    from ctypes import wintypes
else:  # pragma: no cover - non-Windows import safety
    wintypes = None  # type: ignore[assignment]

_BROWSER_EXES = frozenset({"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "arc.exe"})

HUD_SPLIT_RATIO_MAP: dict[str, float] = {
    "3:1": 3.0,
    "3.5:1": 3.5,
    "4:1": 4.0,
}

MIN_TARGET_WIDTH = 420
MIN_TARGET_HEIGHT = 360

# Win32 constants
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_DWMWA_CLOAKED = 14
_MONITOR_DEFAULTTONEAREST = 2
_GWL_STYLE = -16
_GWL_EXSTYLE = -20
_WS_MINIMIZEBOX = 0x00020000
_WS_THICKFRAME = 0x00040000
_WS_POPUP = 0x80000000
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_NOACTIVATE = 0x08000000
_GW_HWNDPREV = 3
_GW_OWNER = 4
_HWND_TOP = 0
_EXCLUDED_WINDOW_CLASSES = frozenset({"#32770", "#32768", "tooltips_class32", "notifyiconoverflowwindow"})

_SW_SHOWNOACTIVATE = 4
_SW_MINIMIZE = 6
_SW_SHOWMINNOACTIVE = 7
_SW_RESTORE = 9

_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_SWP_ASYNCWINDOWPOS = 0x4000
_SWP_LAYOUT_FLAGS = _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_ASYNCWINDOWPOS

_RDW_INVALIDATE = 0x0001
_RDW_ALLCHILDREN = 0x0080
_RDW_UPDATENOW = 0x0100

_WM_ACTIVATE = 0x0006
_WM_QUIT = 0x0012
_WM_NCDESTROY = 0x0082
_WM_SYSCOMMAND = 0x0112
_WM_TIMER = 0x0113
_WM_SIZING = 0x0214
_WM_ENTERSIZEMOVE = 0x0231
_WM_EXITSIZEMOVE = 0x0232
_SC_MAXIMIZE = 0xF030
_SC_RESTORE = 0xF120

_SM_SWAPBUTTON = 23
_VK_LBUTTON = 0x01
_VK_RBUTTON = 0x02

_EVENT_SYSTEM_FOREGROUND = 0x0003
_EVENT_SYSTEM_MOVESIZESTART = 0x000A
_EVENT_SYSTEM_MOVESIZEEND = 0x000B
_EVENT_SYSTEM_MINIMIZESTART = 0x0016
_EVENT_SYSTEM_MINIMIZEEND = 0x0017
_EVENT_OBJECT_LOCATIONCHANGE = 0x800B
_OBJID_WINDOW = 0
_WINEVENT_OUTOFCONTEXT = 0x0000
_WINEVENT_SKIPOWNPROCESS = 0x0002
_WINEVENT_FLAGS = _WINEVENT_OUTOFCONTEXT | _WINEVENT_SKIPOWNPROCESS


def _win32_ready() -> bool:
    return sys.platform == "win32"


def _is_valid_visible_window(user32: Any, hwnd: int) -> bool:
    if not hwnd:
        return False
    w = wintypes.HWND(hwnd)
    return bool(user32.IsWindow(w) and user32.IsWindowVisible(w))


def get_pywebview_hwnd(window: Any) -> int:
    """Extract Win32 HWND from a pywebview Window instance (0 if unavailable)."""
    if not _win32_ready() or window is None:
        return 0
    try:
        native = getattr(window, "native", None)
        if native is not None:
            handle = getattr(native, "Handle", None)
            if handle is not None:
                val = handle.ToInt64() if hasattr(handle, "ToInt64") else int(handle)
                if val:
                    return int(val)
    except Exception:
        pass
    try:
        title = getattr(window, "title", None)
        if title:
            hwnd = ctypes.windll.user32.FindWindowW(None, str(title))
            if hwnd:
                return int(hwnd)
    except Exception:
        pass
    return 0


def _get_process_basename(pid: int) -> str:
    if not _win32_ready() or pid <= 0:
        return ""
    kernel32 = ctypes.windll.kernel32
    hproc = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not hproc:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
            return Path(buf.value).name
        return ""
    finally:
        kernel32.CloseHandle(hproc)


def get_window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    if not _win32_ready() or not hwnd:
        return None
    rect = wintypes.RECT()
    try:
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            wintypes.DWORD(_DWMWA_EXTENDED_FRAME_BOUNDS),
            ctypes.byref(rect),
            ctypes.sizeof(rect),
        )
        if hr == 0 and (rect.right - rect.left) > 0 and (rect.bottom - rect.top) > 0:
            return (rect.left, rect.top, rect.right, rect.bottom)
    except Exception:
        pass
    if ctypes.windll.user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        return (rect.left, rect.top, rect.right, rect.bottom)
    return None


def get_monitor_work_area(hwnd: int) -> tuple[int, int, int, int]:
    """Return (left, top, right, bottom) of the monitor work area containing hwnd."""
    if not _win32_ready():
        return (0, 0, 1920, 1040)

    class MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    user32 = ctypes.windll.user32
    hmon = user32.MonitorFromWindow(wintypes.HWND(hwnd), _MONITOR_DEFAULTTONEAREST)
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    if hmon and user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
        r = info.rcWork
        return (r.left, r.top, r.right, r.bottom)
    w = user32.GetSystemMetrics(0)
    h = user32.GetSystemMetrics(1)
    return (0, 0, w or 1920, (h or 1080) - 40)


def _is_gemini_browser_title(title_low: str) -> bool:
    """Match actual Gemini web app tab titles; ignore unrelated pages mentioning Gemini."""
    if not title_low:
        return False
    return (
        title_low == "gemini"
        or title_low == "google gemini"
        or title_low.startswith("gemini - ")
        or title_low.startswith("gemini · ")
        or title_low.startswith("google gemini - ")
        or title_low.endswith(" - gemini")
        or title_low.endswith(" · gemini")
        or title_low.endswith(" - google gemini")
    )


def _is_dockable_main_window(
    user32: Any,
    hwnd: int,
    *,
    is_gemini_app: bool,
    title_low: str,
    is_minimized: bool,
    rect: tuple[int, int, int, int] | None,
) -> bool:
    hw = ctypes.c_void_p(hwnd)
    cls_buf = ctypes.create_unicode_buffer(128)
    if user32.GetClassNameW(hw, cls_buf, 128) > 0:
        if cls_buf.value.strip().lower() in _EXCLUDED_WINDOW_CLASSES:
            return False
    if int(user32.GetWindow(hw, _GW_OWNER) or 0) != 0:
        return False
    style = int(user32.GetWindowLongW(hw, _GWL_STYLE) or 0)
    ex_style = int(user32.GetWindowLongW(hw, _GWL_EXSTYLE) or 0)
    if ex_style & (_WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE):
        return False
    if (style & _WS_POPUP) and not (style & _WS_THICKFRAME):
        return False
    try:
        cloaked = wintypes.DWORD(0)
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            hw, wintypes.DWORD(_DWMWA_CLOAKED), ctypes.byref(cloaked), ctypes.sizeof(cloaked),
        )
        if hr == 0 and int(cloaked.value) != 0:
            return False
    except Exception:
        pass
    if is_gemini_app and title_low.startswith("devtools"):
        return False
    if not is_minimized:
        if not rect or (rect[2] - rect[0]) < MIN_TARGET_WIDTH or (rect[3] - rect[1]) < MIN_TARGET_HEIGHT:
            return False
    return True


def find_gemini_target_hwnd(exclude_hwnds: set[int] | None = None) -> dict[str, Any] | None:
    """Locate the official Gemini desktop client or a browser window running Gemini."""
    if not _win32_ready():
        return None
    excluded = {int(h) for h in (exclude_hwnds or set()) if h}
    user32 = ctypes.windll.user32
    fg_hwnd = int(user32.GetForegroundWindow() or 0)
    matches: list[tuple[tuple[int, int, int, int], dict[str, Any]]] = []
    z_seq = 0
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, wintypes.LPARAM)

    def _cb(hwnd, _lparam):
        nonlocal z_seq
        ih = int(hwnd or 0)
        if not ih or ih in excluded or not user32.IsWindowVisible(ctypes.c_void_p(ih)):
            return True
        hw = ctypes.c_void_p(ih)
        length = user32.GetWindowTextLengthW(hw)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hw, buf, length + 1)
        title = buf.value.strip()
        if not title or "gemini bridge" in title.lower():
            return True

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hw, ctypes.byref(pid))
        proc = _get_process_basename(int(pid.value))
        proc_low = proc.lower()
        title_low = title.lower()

        is_gemini_app = proc_low == "gemini.exe" or ("gemini" in proc_low and "bridge" not in proc_low)
        if is_gemini_app:
            priority = 0
        elif proc_low in _BROWSER_EXES and _is_gemini_browser_title(title_low):
            priority = 1
        else:
            return True

        is_minimized = bool(user32.IsIconic(hwnd))
        rect = get_window_rect(ih)
        if not _is_dockable_main_window(
            user32, ih, is_gemini_app=is_gemini_app, title_low=title_low, is_minimized=is_minimized, rect=rect,
        ):
            return True
        z_idx = z_seq
        z_seq += 1
        matches.append((
            (priority, 1 if is_minimized else 0, 0 if ih == fg_hwnd else 1, z_idx),
            {
                "hwnd": ih,
                "pid": int(pid.value),
                "title": title,
                "process": proc or "unknown",
                "rect": rect,
                "minimized": is_minimized,
                "priority": priority,
            },
        ))
        return True

    user32.EnumWindows(EnumWindowsProc(_cb), 0)
    if not matches:
        return None
    matches.sort(key=lambda item: item[0])
    return matches[0][1]


def _get_shadow_insets(hwnd: int) -> tuple[int, int, int, int]:
    """Return invisible DWM shadow border insets (left, top, right, bottom)."""
    if not _win32_ready() or not hwnd:
        return (0, 0, 0, 0)
    outer = wintypes.RECT()
    if not ctypes.windll.user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(outer)):
        return (0, 0, 0, 0)
    vis = get_window_rect(hwnd)
    if not vis:
        return (0, 0, 0, 0)
    return (
        max(0, vis[0] - outer.left),
        max(0, vis[1] - outer.top),
        max(0, outer.right - vis[2]),
        max(0, outer.bottom - vis[3]),
    )


def compute_target_rect_for_hud_sizing(
    edge: int,
    hud_outer: tuple[int, int, int, int],
    hud_insets: tuple[int, int, int, int],
    target_vis: tuple[int, int, int, int],
    target_insets: tuple[int, int, int, int],
    work_area: tuple[int, int, int, int],
    *,
    min_target_w: int = MIN_TARGET_WIDTH,
    min_target_h: int = MIN_TARGET_HEIGHT,
) -> tuple[tuple[int, int, int, int] | None, tuple[int, int, int, int] | None]:
    """Compute synchronized target window outer rect (x, y, w, h) when user drags HUD borders.

    Returns (target_outer_xywh, clamped_hud_outer_ltrb).
    - Left/TopLeft/BottomLeft (edges 1, 4, 7): moves shared divider edge of target window.
    - Top/Bottom/corners (edges 3, 4, 5, 6, 7, 8): aligns target vertical edges with HUD.
    - Right edge only (edge 2): resizes HUD outer edge without moving target.
    """
    touches_left = edge in (1, 4, 7)
    touches_top = edge in (3, 4, 5)
    touches_bottom = edge in (6, 7, 8)
    if not (touches_left or touches_top or touches_bottom):
        return None, None

    hl, ht, hr, hb = hud_outer
    hl_in, ht_in, hr_in, hb_in = hud_insets
    tl, tt, tr, tb = target_vis
    tl_in, tt_in, tr_in, tb_in = target_insets
    _wl, wt, _wr, wb = work_area

    hvl, hvt, hvr, hvb = hl + hl_in, ht + ht_in, hr - hr_in, hb - hb_in
    ntl, ntt, ntr, ntb = tl, tt, tr, tb
    new_hl, new_ht, new_hr, new_hb = hl, ht, hr, hb
    clamped = False

    if touches_left and tl < hvr:
        # Sync shared divider only when target sits to the left of HUD
        ntr = hvl
        if ntr - ntl < min_target_w:
            ntr = ntl + min_target_w
            new_hl = ntr - hl_in
            clamped = True

    if touches_top:
        ntt = max(wt, hvt)
        if ntb - ntt < min_target_h:
            ntt = ntb - min_target_h
            new_ht = ntt - ht_in
            clamped = True

    if touches_bottom:
        ntb = min(wb, hvb)
        if ntb - ntt < min_target_h:
            ntb = ntt + min_target_h
            new_hb = ntb + hb_in
            clamped = True

    ox = int(ntl - tl_in)
    oy = int(ntt - tt_in)
    ow = int((ntr - ntl) + tl_in + tr_in)
    oh = int((ntb - ntt) + tt_in + tb_in)
    clamped_hud = (int(new_hl), int(new_ht), int(new_hr), int(new_hb)) if clamped else None
    return (ox, oy, ow, oh), clamped_hud


def parse_hud_split_ratio(ratio: str | None) -> tuple[str, float]:
    key = str(ratio or "").strip()
    if key in HUD_SPLIT_RATIO_MAP:
        return key, HUD_SPLIT_RATIO_MAP[key]
    return "3:1", HUD_SPLIT_RATIO_MAP["3:1"]


def apply_3_to_1_layout(target_hwnd: int, hud_hwnd: int, *, ratio: str = "3:1") -> dict[str, Any]:
    """Arrange target Gemini window (left) and HUD window (right) by split ratio with DWM border compensation."""
    if not _win32_ready():
        return {"ok": False, "error": "Win32 排版仅支持 Windows。"}
    if not target_hwnd or not hud_hwnd:
        return {"ok": False, "error": "未找到可排版的 Gemini 目标窗口。"}

    user32 = ctypes.windll.user32
    for hwnd in (target_hwnd, hud_hwnd):
        hw = wintypes.HWND(hwnd)
        if user32.IsZoomed(hw) or user32.IsIconic(hw):
            user32.ShowWindow(hw, _SW_RESTORE)

    ratio_label, ratio_val = parse_hud_split_ratio(ratio)
    wl, wt, wr, wb = get_monitor_work_area(target_hwnd)
    work_w = max(800, wr - wl)
    work_h = max(480, wb - wt)
    hud_w = max(300, min(640, int(round(work_w / (ratio_val + 1.0)))))
    target_w = max(450, work_w - hud_w)

    tl_in, tt_in, tr_in, tb_in = _get_shadow_insets(target_hwnd)
    hl_in, ht_in, hr_in, hb_in = _get_shadow_insets(hud_hwnd)

    user32.SetWindowPos(
        wintypes.HWND(target_hwnd), 0,
        wl - tl_in, wt - tt_in, target_w + tl_in + tr_in, work_h + tt_in + tb_in,
        _SWP_LAYOUT_FLAGS,
    )
    user32.SetWindowPos(
        wintypes.HWND(hud_hwnd), 0,
        wl + target_w - hl_in, wt - ht_in, hud_w + hl_in + hr_in, work_h + ht_in + hb_in,
        _SWP_LAYOUT_FLAGS,
    )
    return {
        "ok": True,
        "ratio": ratio_label,
        "targetWidth": target_w,
        "hudWidth": hud_w,
        "workHeight": work_h,
    }


class Win32DockFollower:
    """Event-driven Win32 magnetic dock using SetWinEventHook + DwmFlush VSync pacing."""

    def __init__(
        self,
        get_hud_hwnd: Callable[[], int],
        get_exclude_hwnds: Callable[[], set[int]],
        *,
        get_hud_window: Callable[[], Any] | None = None,
        on_target_bounds: Callable[[int, tuple[int, int, int, int] | None, bool], None] | None = None,
        poll_interval: float = 0.25,
    ) -> None:
        self._get_hud_hwnd = get_hud_hwnd
        self._get_exclude_hwnds = get_exclude_hwnds
        self._get_hud_window = get_hud_window
        self._on_target_bounds = on_target_bounds
        self._enabled = threading.Event()
        self._follow_minimize = threading.Event()
        self._follow_minimize.set()  # Default ON
        self._minimized_by_target: bool = False
        self._minimized_by_target_ts: float = 0.0
        self._target_in_movesize: bool = False
        self._target_movesize_end_ts: float = 0.0
        self._hud_in_movesize: bool = False
        self._hud_movesize_end_ts: float = 0.0
        self._hud_resize_target_hwnd: int = 0
        self._hud_resize_target_insets: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._hud_resize_hud_insets: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._hud_resize_last_target_outer: tuple[int, int, int, int] | None = None
        self._stop = threading.Event()
        self._gen: int = 0
        self._thread: threading.Thread | None = None
        self._vsync_thread: threading.Thread | None = None
        self._dirty_event = threading.Event()
        self._pending_hwnd: int = 0
        self._pending_force: bool = False
        self._win_tid: int = 0
        self._lock = threading.Lock()
        self._last_target: dict[str, Any] | None = None
        self._last_hud_outer: tuple[int, int, int, int] | None = None
        self._last_sync_ts: float = 0.0
        self._shadow_insets: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._subclass_hwnd: int = 0
        self._subclass_cb: Any = None
        self._subclass_id: int = 0x47425001  # 'GBP\x01'
        self._max_split_ratio: str = "3:1"

    @property
    def enabled(self) -> bool:
        return self._enabled.is_set()

    def is_enabled(self) -> bool:
        return self._enabled.is_set()

    @property
    def minimized_by_target(self) -> bool:
        return bool(self._minimized_by_target)

    def get_last_target_hwnd(self) -> int:
        with self._lock:
            tgt = self._last_target
        return int(tgt.get("hwnd") or 0) if isinstance(tgt, dict) else 0

    def get_exclude_hwnds(self) -> set[int]:
        out: set[int] = set()
        try:
            if callable(self._get_exclude_hwnds):
                out.update(int(h) for h in self._get_exclude_hwnds() if h)
        except Exception:
            pass
        try:
            hud_hwnd = int(self._get_hud_hwnd() or 0) if callable(self._get_hud_hwnd) else 0
            if hud_hwnd:
                out.add(hud_hwnd)
        except Exception:
            pass
        return out

    def status(self) -> dict[str, Any]:
        with self._lock:
            tgt = dict(self._last_target) if self._last_target else None
        return {
            "supported": _win32_ready(),
            "enabled": self._enabled.is_set(),
            "followMinimize": self._follow_minimize.is_set(),
            "maxSplitRatio": self._max_split_ratio,
            "target": {"title": tgt["title"], "process": tgt["process"]} if tgt else None,
        }

    def set_max_split_ratio(self, ratio: str) -> dict[str, Any]:
        label, _ = parse_hud_split_ratio(ratio)
        self._max_split_ratio = label
        return {"ok": True, **self.status()}

    def set_follow_minimize(self, enabled: bool) -> dict[str, Any]:
        if enabled:
            self._follow_minimize.set()
        else:
            self._follow_minimize.clear()
            self._minimized_by_target = False
        return {"ok": True, **self.status()}

    def set_on_target_bounds(
        self,
        callback: Callable[[int, tuple[int, int, int, int] | None, bool], None] | None,
    ) -> None:
        self._on_target_bounds = callback

    def _emit_target_bounds(
        self,
        target_hwnd: int,
        target_rect: tuple[int, int, int, int] | None,
        visible: bool,
    ) -> None:
        cb = self._on_target_bounds
        if cb is not None:
            try:
                cb(int(target_hwnd or 0), target_rect, bool(visible))
            except Exception:
                pass

    def _post_quit_to_hook_thread(self) -> None:
        if not _win32_ready():
            return
        with self._lock:
            tid = self._win_tid
        if tid:
            try:
                ctypes.windll.user32.PostThreadMessageW(tid, _WM_QUIT, 0, 0)
            except Exception:
                pass

    def _minimize_hud_by_target(self, user32: Any, hud_hwnd: int) -> None:
        self._minimized_by_target = True
        self._minimized_by_target_ts = time.perf_counter()
        user32.ShowWindow(wintypes.HWND(hud_hwnd), _SW_SHOWMINNOACTIVE)

    def _resolve_target_hwnd(self, user32: Any, hud_hwnd: int) -> int:
        with self._lock:
            tgt = self._last_target
        th = int(tgt.get("hwnd") or 0) if tgt else 0
        if _is_valid_visible_window(user32, th):
            return th
        excludes = set(self._get_exclude_hwnds()) | ({hud_hwnd} if hud_hwnd else set())
        found = find_gemini_target_hwnd(excludes)
        if found:
            with self._lock:
                self._last_target = found
            return int(found.get("hwnd") or 0)
        return 0

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        if not _win32_ready():
            return {"ok": False, "supported": False, "enabled": False, "error": "仅支持 Windows"}
        if enabled:
            self._enabled.set()
            self._stop.clear()
            self._last_hud_outer = None
            with self._lock:
                self._gen += 1
                my_gen = self._gen
                prev_tid = self._win_tid
                self._win_tid = 0
            if prev_tid:
                try:
                    ctypes.windll.user32.PostThreadMessageW(prev_tid, _WM_QUIT, 0, 0)
                except Exception:
                    pass
            with self._lock:
                self._thread = threading.Thread(target=self._hook_pump_loop, args=(my_gen,), daemon=True)
                self._thread.start()
                self._vsync_thread = threading.Thread(target=self._vsync_loop, args=(my_gen,), daemon=True)
                self._vsync_thread.start()
            self.sync_once()
        else:
            with self._lock:
                self._gen += 1
            self._enabled.clear()
            self._minimized_by_target = False
            self._last_hud_outer = None
            self._dirty_event.set()
            self._post_quit_to_hook_thread()
            self._emit_target_bounds(0, None, False)
        return {"ok": True, **self.status()}

    def stop(self) -> None:
        with self._lock:
            self._gen += 1
        self._enabled.clear()
        self._stop.set()
        self._dirty_event.set()
        self._post_quit_to_hook_thread()
        self._emit_target_bounds(0, None, False)
        self.uninstall_hud_subclass()

    def _set_hud_minimize_box(self, enabled: bool) -> None:
        """Temporarily clear WS_MINIMIZEBOX during target drag so Aero Shake skips HUD without corrupting WebView2."""
        if not _win32_ready():
            return
        hud_hwnd = self._get_hud_hwnd()
        if not hud_hwnd:
            return
        try:
            user32 = ctypes.windll.user32
            get_wl = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
            set_wl = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
            get_wl.argtypes = [wintypes.HWND, ctypes.c_int]
            get_wl.restype = ctypes.c_ssize_t
            set_wl.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            set_wl.restype = ctypes.c_ssize_t

            style = int(get_wl(wintypes.HWND(hud_hwnd), _GWL_STYLE))
            new_style = (style | _WS_MINIMIZEBOX) if enabled else (style & ~_WS_MINIMIZEBOX)
            if new_style != style:
                set_wl(wintypes.HWND(hud_hwnd), _GWL_STYLE, new_style)
        except Exception:
            pass

    def _start_drag_tracker(self, target_hwnd: int) -> None:
        """High-frequency (~300Hz, <4ms latency) drag-only tracker using live GetWindowRect + sync SetWindowPos."""
        if not _win32_ready() or not target_hwnd:
            return
        hud_hwnd = self._get_hud_hwnd()
        if not hud_hwnd:
            return

        def _drag_loop() -> None:
            user32 = ctypes.windll.user32
            winmm = None
            try:
                winmm = ctypes.windll.winmm
                winmm.timeBeginPeriod(1)
            except Exception:
                winmm = None

            flags = _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE
            th_w = wintypes.HWND(target_hwnd)
            hh_w = wintypes.HWND(hud_hwnd)
            t_rect = wintypes.RECT()
            h_rect = wintypes.RECT()

            # Snapshot static metrics ONCE at drag start (zero DWM latency inside hot loop)
            _tl_in, tt_in, tr_in, _tb_in = _get_shadow_insets(target_hwnd)
            hl_in, ht_in, hr_in, _hb_in = _get_shadow_insets(hud_hwnd)
            self._shadow_insets = (hl_in, ht_in, hr_in, _hb_in)
            wl, wt, wr, wb = get_monitor_work_area(target_hwnd)

            hud_w = 340
            if user32.GetWindowRect(hh_w, ctypes.byref(h_rect)):
                hud_w = max(300, min(560, (h_rect.right - h_rect.left) - hl_in - hr_in))

            gap = 0
            last_pos: tuple[int, int] | None = None
            drag_start = time.monotonic()
            max_drag_sec = float(getattr(self, "_DRAG_MAX_DURATION_SEC", 30.0))
            primary_vk = _VK_RBUTTON if bool(user32.GetSystemMetrics(_SM_SWAPBUTTON)) else _VK_LBUTTON
            button_up_ticks = 0
            aborted_movesize = False
            try:
                while self._target_in_movesize and self._enabled.is_set() and not self._stop.is_set():
                    elapsed = time.monotonic() - drag_start
                    if elapsed >= max_drag_sec:
                        aborted_movesize = True
                        break
                    if (user32.GetAsyncKeyState(primary_vk) & 0x8000) == 0:
                        button_up_ticks += 1
                        if elapsed >= 0.05 and button_up_ticks >= 8:
                            aborted_movesize = True
                            break
                    else:
                        button_up_ticks = 0
                    if not user32.GetWindowRect(th_w, ctypes.byref(t_rect)):
                        aborted_movesize = True
                        break
                    # Live visual edges (0-frame lag vs DwmGetWindowAttribute)
                    tr = t_rect.right - tr_in
                    tt = t_rect.top + tt_in
                    vis_x = (tr + gap) if (tr + gap + hud_w <= wr + 8) else max(wl, wr - hud_w)
                    vis_y = max(wt, min(tt, wb - 200))
                    pos = (int(vis_x - hl_in), int(vis_y - ht_in))
                    if pos != last_pos:
                        user32.SetWindowPos(hh_w, 0, pos[0], pos[1], 0, 0, flags)
                        last_pos = pos
                        self._emit_target_bounds(
                            target_hwnd,
                            (t_rect.left + _tl_in, tt, tr, t_rect.bottom - _tb_in),
                            True,
                        )
                    time.sleep(0.003)
            except Exception:
                aborted_movesize = True
            finally:
                if winmm is not None:
                    try:
                        winmm.timeEndPeriod(1)
                    except Exception:
                        pass
                if aborted_movesize and self._target_in_movesize:
                    self._target_in_movesize = False
                    self._target_movesize_end_ts = time.perf_counter()
                    self._set_hud_minimize_box(True)
                    self._last_hud_outer = None
                    if self._enabled.is_set() and not self._stop.is_set():
                        self._schedule_vsync_align(target_hwnd, force=True)

        threading.Thread(target=_drag_loop, daemon=True).start()

    def _is_hud_in_movesize_guard(self) -> bool:
        return self._hud_in_movesize or (time.perf_counter() - self._hud_movesize_end_ts) < 0.25

    def _on_hud_entersizemove(self, hud_hwnd: int) -> None:
        if not _win32_ready() or not self._enabled.is_set() or not hud_hwnd:
            return
        user32 = ctypes.windll.user32
        target_hwnd = self._resolve_target_hwnd(user32, hud_hwnd)

        self._hud_in_movesize = True
        self._hud_resize_last_target_outer = None
        if (
            target_hwnd
            and not user32.IsIconic(wintypes.HWND(target_hwnd))
            and not user32.IsZoomed(wintypes.HWND(target_hwnd))
        ):
            self._hud_resize_target_hwnd = target_hwnd
            self._hud_resize_target_insets = _get_shadow_insets(target_hwnd)
            self._hud_resize_hud_insets = _get_shadow_insets(hud_hwnd)
        else:
            self._hud_resize_target_hwnd = 0

    def _on_hud_sizing(self, edge: int, rect_obj: Any) -> bool:
        target_hwnd = self._hud_resize_target_hwnd
        if not target_hwnd or not self._enabled.is_set():
            return False
        user32 = ctypes.windll.user32
        if not user32.IsWindow(wintypes.HWND(target_hwnd)) or user32.IsIconic(wintypes.HWND(target_hwnd)):
            return False
        t_vis = get_window_rect(target_hwnd)
        if not t_vis:
            return False
        work_area = get_monitor_work_area(target_hwnd)
        hud_outer = (int(rect_obj.left), int(rect_obj.top), int(rect_obj.right), int(rect_obj.bottom))
        target_outer, clamped_hud = compute_target_rect_for_hud_sizing(
            int(edge),
            hud_outer,
            self._hud_resize_hud_insets,
            t_vis,
            self._hud_resize_target_insets,
            work_area,
        )
        if clamped_hud is not None:
            rect_obj.left, rect_obj.top, rect_obj.right, rect_obj.bottom = clamped_hud
        if target_outer is not None and target_outer != self._hud_resize_last_target_outer:
            ox, oy, ow, oh = target_outer
            user32.SetWindowPos(wintypes.HWND(target_hwnd), 0, ox, oy, ow, oh, _SWP_LAYOUT_FLAGS)
            self._hud_resize_last_target_outer = target_outer
        return clamped_hud is not None

    def _on_hud_exitsizemove(self, hud_hwnd: int) -> None:
        if not self._hud_in_movesize:
            return
        self._hud_in_movesize = False
        self._hud_movesize_end_ts = time.perf_counter()
        self._hud_resize_target_hwnd = 0
        self._hud_resize_last_target_outer = None
        if _win32_ready() and hud_hwnd:
            try:
                r = wintypes.RECT()
                if ctypes.windll.user32.GetWindowRect(wintypes.HWND(hud_hwnd), ctypes.byref(r)):
                    self._last_hud_outer = (int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))
            except Exception:
                self._last_hud_outer = None

    def install_hud_subclass(self, window: Any = None) -> bool:
        """Install Win32 subclass on HUD window: Maximize->split, two-way restore, and bidirectional border resize."""
        if not _win32_ready():
            return False
        hud_hwnd = self._get_hud_hwnd()
        if not hud_hwnd:
            return False
        if self._subclass_hwnd == hud_hwnd and self._subclass_cb is not None:
            return True

        comctl32 = ctypes.windll.comctl32
        LRESULT = ctypes.c_ssize_t
        UINT_PTR = ctypes.c_size_t
        DWORD_PTR = ctypes.c_size_t
        SUBCLASSPROC = ctypes.WINFUNCTYPE(
            LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, UINT_PTR, DWORD_PTR
        )

        comctl32.SetWindowSubclass.argtypes = [wintypes.HWND, SUBCLASSPROC, UINT_PTR, DWORD_PTR]
        comctl32.SetWindowSubclass.restype = wintypes.BOOL
        comctl32.RemoveWindowSubclass.argtypes = [wintypes.HWND, SUBCLASSPROC, UINT_PTR]
        comctl32.RemoveWindowSubclass.restype = wintypes.BOOL
        comctl32.DefSubclassProc.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        comctl32.DefSubclassProc.restype = LRESULT

        follower = self
        sid = self._subclass_id

        def _proc(hwnd, msg, wparam, lparam, uid, _ref):
            try:
                if msg == _WM_SYSCOMMAND:
                    cmd = int(wparam) & 0xFFF0
                    if cmd == _SC_MAXIMIZE:
                        threading.Thread(target=follower.arrange_3_to_1, daemon=True).start()
                        return 0
                    if cmd == _SC_RESTORE:
                        if follower._minimized_by_target and (time.perf_counter() - follower._minimized_by_target_ts) > 0.5:
                            threading.Thread(target=follower.restore_target_if_minimized, daemon=True).start()
                elif msg == _WM_ENTERSIZEMOVE:
                    follower._on_hud_entersizemove(int(hwnd))
                elif msg == _WM_SIZING:
                    if follower._hud_in_movesize and lparam:
                        rect_ptr = ctypes.cast(lparam, ctypes.POINTER(wintypes.RECT))
                        if follower._on_hud_sizing(int(wparam), rect_ptr.contents):
                            return 1
                elif msg == _WM_EXITSIZEMOVE:
                    follower._on_hud_exitsizemove(int(hwnd))
                elif msg == _WM_ACTIVATE:
                    # Guard against OS focus handoff to HUD right as Gemini minimizes.
                    if (
                        (int(wparam) & 0xFFFF) != 0
                        and follower._minimized_by_target
                        and (time.perf_counter() - follower._minimized_by_target_ts) > 0.5
                    ):
                        threading.Thread(target=follower.restore_target_if_minimized, daemon=True).start()
                elif msg == _WM_NCDESTROY:
                    comctl32.RemoveWindowSubclass(hwnd, cb_ref, uid)
                    follower._subclass_hwnd = 0
                    follower._subclass_cb = None
            except Exception:
                pass
            return comctl32.DefSubclassProc(hwnd, msg, wparam, lparam)

        cb_ref = SUBCLASSPROC(_proc)

        def _do_install() -> bool:
            ok = bool(comctl32.SetWindowSubclass(wintypes.HWND(hud_hwnd), cb_ref, sid, 0))
            if ok:
                self._subclass_hwnd = hud_hwnd
                self._subclass_cb = cb_ref
            return ok

        # Win32 SetWindowSubclass must run on the window's owning UI thread.
        try:
            native = getattr(window, "native", None) if window is not None else None
            if native is not None and hasattr(native, "InvokeRequired") and native.InvokeRequired:
                import System  # type: ignore

                res_box = [False]

                def _inv():
                    res_box[0] = _do_install()

                native.Invoke(System.Action(_inv))
                return res_box[0]
        except Exception:
            pass
        try:
            return _do_install()
        except Exception:
            return False

    def uninstall_hud_subclass(self) -> None:
        if not _win32_ready() or not self._subclass_hwnd or self._subclass_cb is None:
            return
        try:
            ctypes.windll.comctl32.RemoveWindowSubclass(
                wintypes.HWND(self._subclass_hwnd), self._subclass_cb, self._subclass_id
            )
        except Exception:
            pass
        self._subclass_hwnd = 0
        self._subclass_cb = None

    def restore_target_if_minimized(self) -> bool:
        """Two-way restore: when user clicks/restores minimized HUD, also restore minimized Gemini window."""
        if not _win32_ready() or not self._enabled.is_set() or not self._follow_minimize.is_set():
            return False
        self._minimized_by_target = False
        user32 = ctypes.windll.user32
        hud_hwnd = self._get_hud_hwnd()
        th = self._resolve_target_hwnd(user32, hud_hwnd)
        if not th:
            with self._lock:
                self._last_target = None
            return False
        if user32.IsIconic(wintypes.HWND(th)):
            user32.ShowWindow(wintypes.HWND(th), _SW_RESTORE)
            try:
                user32.SetForegroundWindow(wintypes.HWND(th))
            except Exception:
                pass
            time.sleep(0.06)
        self._align_to_target_hwnd(th, force=True)
        hud_hwnd = self._get_hud_hwnd()
        if hud_hwnd:
            self._place_hud_above_target(hud_hwnd, th)
        return True

    @staticmethod
    def _place_hud_above_target(hud_hwnd: int, target_hwnd: int) -> None:
        """Place HUD directly ABOVE target_hwnd in Z-order (never behind it, never globally topmost)."""
        if not _win32_ready() or not hud_hwnd or not target_hwnd:
            return
        user32 = ctypes.windll.user32
        prev = user32.GetWindow(wintypes.HWND(target_hwnd), _GW_HWNDPREV)
        if int(prev or 0) == int(hud_hwnd):
            return
        insert_after = prev if prev else _HWND_TOP
        user32.SetWindowPos(
            wintypes.HWND(hud_hwnd),
            wintypes.HWND(insert_after),
            0, 0, 0, 0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE | _SWP_ASYNCWINDOWPOS,
        )

    def _schedule_vsync_align(self, target_hwnd: int, *, force: bool = False) -> None:
        """Coalesce burst LOCATIONCHANGE events into 1 DWM-VSync-aligned update per frame."""
        if not target_hwnd:
            return
        with self._lock:
            self._pending_hwnd = target_hwnd
            if force:
                self._pending_force = True
        self._dirty_event.set()

    def _vsync_loop(self, gen: int) -> None:
        """Sleep at 0% CPU when idle; immediately align on non-drag location/resize events (zero DwmFlush lag)."""
        while self._gen == gen and self._enabled.is_set() and not self._stop.is_set():
            if not self._dirty_event.wait(timeout=0.5):
                continue
            if self._gen != gen or not self._enabled.is_set() or self._stop.is_set():
                break
            self._dirty_event.clear()
            if self._target_in_movesize or self._is_hud_in_movesize_guard():
                # High-frequency drag tracker or HUD border resize handles positioning
                continue
            with self._lock:
                hwnd = self._pending_hwnd
                force = self._pending_force
                self._pending_force = False
            if hwnd:
                try:
                    self._align_to_target_hwnd(hwnd, force=force)
                except Exception:
                    pass

    def arrange_3_to_1(self) -> dict[str, Any]:
        if not _win32_ready():
            return {"ok": False, "error": "仅支持 Windows"}
        hud_hwnd = self._get_hud_hwnd()
        excludes = set(self._get_exclude_hwnds()) | ({hud_hwnd} if hud_hwnd else set())
        target = find_gemini_target_hwnd(excludes)
        if not target:
            return {"ok": False, "error": "未检测到正在运行的 Gemini.exe 或 Gemini 浏览器窗口。"}
        with self._lock:
            self._last_target = target
        res = apply_3_to_1_layout(target["hwnd"], hud_hwnd, ratio=self._max_split_ratio)
        if res.get("ok"):
            self._last_hud_outer = None
            res["target"] = {"title": target["title"], "process": target["process"]}
        return res

    def _apply_hud_bounds_safe(
        self,
        hud_hwnd: int,
        ox: int,
        oy: int,
        ow: int,
        oh: int,
        flags: int,
        *,
        size_changed: bool,
    ) -> None:
        """Move/resize HUD safely; run size changes on WinForms UI thread to prevent WebView2 corruption."""
        user32 = ctypes.windll.user32

        def _do_pos(native_form: Any = None) -> None:
            eff_flags = (flags | _SWP_FRAMECHANGED) if size_changed else flags
            user32.SetWindowPos(wintypes.HWND(hud_hwnd), 0, ox, oy, ow, oh, eff_flags)
            if size_changed:
                if native_form is not None:
                    try:
                        native_form.PerformLayout()
                        native_form.Invalidate(True)
                        native_form.Update()
                    except Exception:
                        pass
                try:
                    user32.RedrawWindow(
                        wintypes.HWND(hud_hwnd), None, None,
                        _RDW_INVALIDATE | _RDW_UPDATENOW | _RDW_ALLCHILDREN,
                    )
                except Exception:
                    pass

        if size_changed and self._get_hud_window is not None:
            try:
                hw = self._get_hud_window()
                native = getattr(hw, "native", None) if hw is not None else None
                if native is not None and hasattr(native, "InvokeRequired") and native.InvokeRequired:
                    import System  # type: ignore

                    native.BeginInvoke(System.Action(lambda: _do_pos(native)))
                    return
                _do_pos(native)
                return
            except Exception:
                pass
        _do_pos(None)

    def _align_to_target_hwnd(self, target_hwnd: int, *, force: bool = False) -> bool:
        """O(1) fast path: align HUD to target_hwnd without EnumWindows."""
        if not _win32_ready() or not self._enabled.is_set() or self._is_hud_in_movesize_guard():
            return False
        now = time.perf_counter()
        if not target_hwnd:
            return False

        user32 = ctypes.windll.user32
        if not _is_valid_visible_window(user32, target_hwnd):
            return False
        if user32.IsIconic(wintypes.HWND(target_hwnd)):
            self._emit_target_bounds(target_hwnd, None, False)
            return False

        t_rect = get_window_rect(target_hwnd)
        if not t_rect:
            return False
        self._emit_target_bounds(target_hwnd, t_rect, True)

        hud_hwnd = self._get_hud_hwnd()
        if not hud_hwnd or user32.IsIconic(wintypes.HWND(hud_hwnd)):
            return True

        tl, tt, tr, tb = t_rect
        wl, wt, wr, wb = get_monitor_work_area(target_hwnd)
        work_w = max(800, wr - wl)
        hud_vis = get_window_rect(hud_hwnd)
        hud_w = (hud_vis[2] - hud_vis[0]) if hud_vis else 340
        hud_w = max(300, min(max(640, int(work_w * 0.6)), hud_w))
        hud_h = max(480, tb - tt)

        gap = 0
        # Always dock on the RIGHT; if no room on the right, pin to right work-area edge (overlap allowed).
        vis_x = (tr + gap) if (tr + gap + hud_w <= wr + 8) else max(wl, wr - hud_w)
        vis_y = max(wt, min(tt, wb - 200))
        vis_h = min(hud_h, wb - vis_y)

        if force or self._shadow_insets == (0, 0, 0, 0):
            self._shadow_insets = _get_shadow_insets(hud_hwnd)
        hl_in, ht_in, hr_in, hb_in = self._shadow_insets

        ox = int(vis_x - hl_in)
        oy = int(vis_y - ht_in)
        ow = int(hud_w + hl_in + hr_in)
        oh = int(vis_h + ht_in + hb_in)
        desired = (ox, oy, ow, oh)
        if not force and desired == self._last_hud_outer:
            return True

        flags = _SWP_NOZORDER | _SWP_NOACTIVATE
        # Pure translation fast path: skip WebView2 DOM re-layout when size is unchanged.
        size_changed = True
        if self._last_hud_outer is not None and self._last_hud_outer[2] == ow and self._last_hud_outer[3] == oh:
            flags |= _SWP_NOSIZE
            size_changed = False

        self._apply_hud_bounds_safe(hud_hwnd, ox, oy, ow, oh, flags, size_changed=size_changed)
        self._last_hud_outer = desired
        self._last_sync_ts = now
        return True

    def sync_once(self) -> bool:
        if not _win32_ready() or not self._enabled.is_set():
            return False
        hud_hwnd = self._get_hud_hwnd()
        if not hud_hwnd:
            return False
        excludes = set(self._get_exclude_hwnds()) | {hud_hwnd}
        target = find_gemini_target_hwnd(excludes)
        with self._lock:
            self._last_target = target
        if not target:
            self._emit_target_bounds(0, None, False)
            return False
        user32 = ctypes.windll.user32
        th = int(target["hwnd"])
        if target.get("minimized") or user32.IsIconic(wintypes.HWND(th)):
            self._emit_target_bounds(th, None, False)
            if self._follow_minimize.is_set() and not user32.IsIconic(wintypes.HWND(hud_hwnd)):
                self._minimize_hud_by_target(user32, hud_hwnd)
            return True
        if user32.IsIconic(wintypes.HWND(hud_hwnd)):
            self._minimized_by_target = False
            user32.ShowWindow(wintypes.HWND(hud_hwnd), _SW_SHOWNOACTIVATE)
            user32.ShowWindow(wintypes.HWND(hud_hwnd), _SW_RESTORE)
            self._last_hud_outer = None
        ok = self._align_to_target_hwnd(th, force=True)
        if ok:
            self._place_hud_above_target(hud_hwnd, th)
        return ok

    def _restore_hud_for_dock(self, user32: Any, hud_hwnd: int) -> None:
        if not hud_hwnd or not user32.IsWindow(wintypes.HWND(hud_hwnd)):
            return
        self._minimized_by_target = False
        if user32.IsIconic(wintypes.HWND(hud_hwnd)):
            user32.ShowWindow(wintypes.HWND(hud_hwnd), _SW_SHOWNOACTIVATE)
            user32.ShowWindow(wintypes.HWND(hud_hwnd), _SW_RESTORE)
        elif not user32.IsWindowVisible(wintypes.HWND(hud_hwnd)):
            user32.ShowWindow(wintypes.HWND(hud_hwnd), _SW_SHOWNOACTIVATE)

    def _restore_if_minimized_by_target(self, user32: Any) -> None:
        if not self._minimized_by_target:
            return
        self._minimized_by_target = False
        hud_hwnd = self._get_hud_hwnd()
        if hud_hwnd and user32.IsWindow(wintypes.HWND(hud_hwnd)):
            user32.ShowWindow(wintypes.HWND(hud_hwnd), _SW_SHOWNOACTIVATE)
            if user32.IsIconic(wintypes.HWND(hud_hwnd)):
                user32.ShowWindow(wintypes.HWND(hud_hwnd), _SW_RESTORE)

    def _hook_pump_loop(self, gen: int) -> None:
        """Win32 SetWinEventHook message pump: ~0% idle CPU, instant drag tracking."""
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        with self._lock:
            if self._gen != gen:
                return
            self._win_tid = int(kernel32.GetCurrentThreadId())

        WinEventProcType = ctypes.WINFUNCTYPE(
            None,
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.HWND,
            wintypes.LONG,
            wintypes.LONG,
            wintypes.DWORD,
            wintypes.DWORD,
        )

        hooks: list[int] = []
        fg_hook: int = 0
        hooked_pid = 0
        target_hwnd = 0
        target_priority = 99
        last_fg_hwnd = 0

        def _unhook_pid() -> None:
            nonlocal hooks, hooked_pid
            for h in hooks:
                if h:
                    try:
                        user32.UnhookWinEvent(wintypes.HANDLE(h))
                    except Exception:
                        pass
            hooks = []
            hooked_pid = 0

        def _unhook_all() -> None:
            nonlocal fg_hook
            _unhook_pid()
            if fg_hook:
                try:
                    user32.UnhookWinEvent(wintypes.HANDLE(fg_hook))
                except Exception:
                    pass
                fg_hook = 0

        def _on_event(_hook, event, hwnd, id_object, id_child, _ev_tid, _ev_time):
            if not self._enabled.is_set() or self._stop.is_set():
                return
            ih = int(hwnd or 0)

            if event == _EVENT_OBJECT_LOCATIONCHANGE:
                if ih != target_hwnd or id_object != _OBJID_WINDOW or id_child != 0:
                    return
                if self._is_hud_in_movesize_guard():
                    return
                self._schedule_vsync_align(target_hwnd, force=False)
            elif event == _EVENT_SYSTEM_MINIMIZESTART:
                if ih == target_hwnd:
                    self._emit_target_bounds(target_hwnd, None, False)
                    if self._follow_minimize.is_set():
                        hud_hwnd = self._get_hud_hwnd()
                        if _is_valid_visible_window(user32, hud_hwnd) and not user32.IsIconic(wintypes.HWND(hud_hwnd)):
                            self._minimize_hud_by_target(user32, hud_hwnd)
            elif event == _EVENT_SYSTEM_MINIMIZEEND:
                if ih == target_hwnd:
                    self._restore_if_minimized_by_target(user32)
                    self._schedule_vsync_align(target_hwnd, force=True)
            elif event == _EVENT_SYSTEM_MOVESIZESTART:
                if ih == target_hwnd:
                    self._target_in_movesize = True
                    self._set_hud_minimize_box(False)
                    self._start_drag_tracker(target_hwnd)
            elif event == _EVENT_SYSTEM_MOVESIZEEND:
                if ih == target_hwnd:
                    self._target_in_movesize = False
                    self._target_movesize_end_ts = time.perf_counter()
                    self._set_hud_minimize_box(True)
                    hud_hwnd = self._get_hud_hwnd()
                    if (
                        hud_hwnd
                        and not user32.IsIconic(wintypes.HWND(target_hwnd))
                        and user32.IsIconic(wintypes.HWND(hud_hwnd))
                    ):
                        user32.ShowWindow(wintypes.HWND(hud_hwnd), _SW_RESTORE)
                    self._last_hud_outer = None
                    self._schedule_vsync_align(target_hwnd, force=True)
                    if hud_hwnd:
                        self._place_hud_above_target(hud_hwnd, target_hwnd)
            elif event == _EVENT_SYSTEM_FOREGROUND:
                if ih == target_hwnd:
                    if not user32.IsIconic(wintypes.HWND(target_hwnd)):
                        self._restore_if_minimized_by_target(user32)
                    hud_hwnd = self._get_hud_hwnd()
                    if hud_hwnd:
                        self._place_hud_above_target(hud_hwnd, target_hwnd)
                    self._align_to_target_hwnd(target_hwnd, force=True)
                else:
                    if target_hwnd and _is_valid_visible_window(user32, target_hwnd) and not user32.IsIconic(wintypes.HWND(target_hwnd)):
                        t_rect = get_window_rect(target_hwnd)
                        if t_rect:
                            self._emit_target_bounds(target_hwnd, t_rect, True)
                    _ensure_hooks()

        cb_ref = WinEventProcType(_on_event)

        def _ensure_fg_hook() -> None:
            nonlocal fg_hook
            if fg_hook:
                return
            fg_hook = int(
                user32.SetWinEventHook(
                    _EVENT_SYSTEM_FOREGROUND, _EVENT_SYSTEM_FOREGROUND, 0, cb_ref, 0, 0, _WINEVENT_FLAGS
                )
                or 0
            )

        def _ensure_hooks() -> None:
            nonlocal target_hwnd, target_priority, hooked_pid, hooks, last_fg_hwnd
            if self._gen != gen or not self._enabled.is_set():
                return
            _ensure_fg_hook()

            prev_hwnd = target_hwnd
            hud_hwnd = self._get_hud_hwnd()
            excludes = set(self._get_exclude_hwnds()) | ({hud_hwnd} if hud_hwnd else set())
            found = find_gemini_target_hwnd(excludes)
            with self._lock:
                self._last_target = found

            if not found:
                # Host window closed: leave Sidecar HUD untouched (user can drag/minimize freely).
                if target_hwnd:
                    target_hwnd = 0
                    target_priority = 99
                    self._minimized_by_target = False
                    _unhook_pid()
                    self._emit_target_bounds(0, None, False)
                return

            new_hwnd = int(found["hwnd"])
            new_prio = int(found.get("priority", 99))
            pid = int(found.get("pid") or 0)

            # Fast path: same valid visible target already hooked (unless a higher-priority Gemini.exe appeared).
            if (
                prev_hwnd
                and new_hwnd == prev_hwnd
                and pid == hooked_pid
                and hooks
                and _is_valid_visible_window(user32, prev_hwnd)
            ):
                cur_fg = int(user32.GetForegroundWindow() or 0)
                if cur_fg != last_fg_hwnd:
                    last_fg_hwnd = cur_fg
                    if not user32.IsIconic(wintypes.HWND(prev_hwnd)):
                        t_rect = get_window_rect(prev_hwnd)
                        if t_rect:
                            self._emit_target_bounds(prev_hwnd, t_rect, True)
                return

            hwnd_changed = new_hwnd != prev_hwnd
            target_hwnd = new_hwnd
            target_priority = new_prio
            if pid != hooked_pid or not hooks:
                _unhook_pid()
                h1 = user32.SetWinEventHook(
                    _EVENT_OBJECT_LOCATIONCHANGE, _EVENT_OBJECT_LOCATIONCHANGE, 0, cb_ref, pid, 0, _WINEVENT_FLAGS
                )
                h2 = user32.SetWinEventHook(
                    _EVENT_SYSTEM_MOVESIZESTART, _EVENT_SYSTEM_MINIMIZEEND, 0, cb_ref, pid, 0, _WINEVENT_FLAGS
                )
                hooks = [int(h) for h in (h1, h2) if h]
                hooked_pid = pid

            if hwnd_changed:
                self._last_hud_outer = None

            if not (found.get("minimized") or user32.IsIconic(wintypes.HWND(target_hwnd))):
                if hwnd_changed and hud_hwnd:
                    self._restore_hud_for_dock(user32, hud_hwnd)
                self._align_to_target_hwnd(target_hwnd, force=True)
                if hud_hwnd:
                    self._place_hud_above_target(hud_hwnd, target_hwnd)
            else:
                self._emit_target_bounds(target_hwnd, None, False)
                if prev_hwnd == target_hwnd and self._follow_minimize.is_set():
                    if hud_hwnd and not user32.IsIconic(wintypes.HWND(hud_hwnd)):
                        self._minimize_hud_by_target(user32, hud_hwnd)

        timer_id = user32.SetTimer(None, 0, 1500, None)
        _ensure_hooks()

        msg = wintypes.MSG()
        try:
            while self._gen == gen and self._enabled.is_set() and not self._stop.is_set():
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                if msg.message == _WM_TIMER:
                    _ensure_hooks()
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if timer_id:
                try:
                    user32.KillTimer(None, timer_id)
                except Exception:
                    pass
            _unhook_all()
            with self._lock:
                if self._gen == gen:
                    self._win_tid = 0
