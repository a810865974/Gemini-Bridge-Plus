"""Pure Win32 GDI layered magnetic bottom-center Auto-Mention pill (stdlib ctypes only, zero WebView2/Tkinter, MIT)."""

from __future__ import annotations

import ctypes
import math
import sys
import threading
from typing import Any, Callable

if sys.platform == "win32":
    from ctypes import wintypes
else:  # pragma: no cover - non-Windows import safety
    wintypes = None  # type: ignore[assignment]

PILL_BASE_WIDTH = 180
PILL_BASE_HEIGHT = 28
PILL_BOTTOM_MARGIN = 10

# Win32 window & message constants
_WS_POPUP = 0x80000000
_WS_EX_TOPMOST = 0x00000008
_WS_EX_LAYERED = 0x00080000
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_NOACTIVATE = 0x08000000
_HWND_TOPMOST = -1
_HWND_NOTOPMOST = -2
_SW_HIDE = 0
_SW_SHOWNOACTIVATE = 4
_SWP_NOSIZE = 0x0001
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_SHOWWINDOW = 0x0040
_ULW_ALPHA = 0x00000002
_AC_SRC_OVER = 0x00
_AC_SRC_ALPHA = 0x01
_BI_RGB = 0
_DIB_RGB_COLORS = 0
_TRANSPARENT = 1
_DT_CENTER = 0x00000001
_DT_VCENTER = 0x00000004
_DT_SINGLELINE = 0x00000020
_DT_NOPREFIX = 0x00000800
_PS_SOLID = 0
_IDC_HAND = 32649
_TME_LEAVE = 0x00000002
_MA_NOACTIVATE = 3
_MF_STRING = 0x0000
_MF_CHECKED = 0x0008
_TPM_LEFTALIGN = 0x0000
_TPM_BOTTOMALIGN = 0x0020
_TPM_RETURNCMD = 0x0100
_TPM_RIGHTBUTTON = 0x0002

_WM_DESTROY = 0x0002
_WM_SETCURSOR = 0x0020
_WM_MOUSEACTIVATE = 0x0021
_WM_MOUSEMOVE = 0x0200
_WM_LBUTTONUP = 0x0202
_WM_RBUTTONUP = 0x0205
_WM_MOUSELEAVE = 0x02A3
_WM_APP_SYNC_BOUNDS = 0x8001
_WM_APP_SYNC_STATE = 0x8002
_WM_APP_CLOSE = 0x8003

_CMD_TOGGLE_ALL_CHATS = 1001
_CMD_HIDE_PILL = 1002


def compute_bottom_center_pill_rect(
    target_rect: tuple[int, int, int, int],
    pill_w: int,
    pill_h: int,
    bottom_margin: int = PILL_BOTTOM_MARGIN,
) -> tuple[int, int, int, int]:
    """Compute bottom-center (x, y, width, height) for the pill inside target_rect (left, top, right, bottom)."""
    left, top, right, bottom = (int(v) for v in target_rect)
    pw = max(1, int(pill_w))
    ph = max(1, int(pill_h))
    margin = max(0, int(bottom_margin))
    width = max(0, right - left)
    if width <= pw:
        x = left
    else:
        x = left + (width - pw) // 2
    y = max(top, bottom - ph - margin)
    return (x, y, pw, ph)


_WIN32_APIS_CONFIGURED = False


def _configure_win32_apis() -> None:
    """Declare 64-bit-safe argtypes/restype on ctypes Win32/GDI/kernel32 handles."""
    global _WIN32_APIS_CONFIGURED
    if _WIN32_APIS_CONFIGURED or sys.platform != "win32":
        return
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    kernel32 = ctypes.windll.kernel32
    hobj = ctypes.c_void_p

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = hobj

    user32.RegisterClassExW.argtypes = [ctypes.c_void_p]
    user32.RegisterClassExW.restype = wintypes.ATOM
    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, hobj]
    user32.UnregisterClassW.restype = wintypes.BOOL
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        hobj, hobj, hobj, ctypes.c_void_p,
    ]
    user32.CreateWindowExW.restype = hobj
    user32.DestroyWindow.argtypes = [hobj]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.GetDC.argtypes = [hobj]
    user32.GetDC.restype = hobj
    user32.ReleaseDC.argtypes = [hobj, hobj]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = hobj
    user32.GetWindowThreadProcessId.argtypes = [hobj, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.IsWindow.argtypes = [hobj]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [hobj]
    user32.IsIconic.restype = wintypes.BOOL
    user32.SetWindowPos.argtypes = [hobj, hobj, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [hobj, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.PostMessageW.argtypes = [hobj, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.UpdateLayeredWindow.argtypes = [
        hobj, hobj, ctypes.c_void_p, ctypes.c_void_p,
        hobj, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
    ]
    user32.UpdateLayeredWindow.restype = wintypes.BOOL
    user32.FillRect.argtypes = [hobj, ctypes.c_void_p, hobj]
    user32.FillRect.restype = ctypes.c_int
    user32.DrawTextW.argtypes = [hobj, wintypes.LPCWSTR, ctypes.c_int, ctypes.c_void_p, wintypes.UINT]
    user32.DrawTextW.restype = ctypes.c_int
    user32.LoadCursorW.argtypes = [hobj, ctypes.c_void_p]
    user32.LoadCursorW.restype = hobj
    user32.SetCursor.argtypes = [hobj]
    user32.SetCursor.restype = hobj
    user32.CreatePopupMenu.argtypes, user32.CreatePopupMenu.restype = [], hobj
    user32.DestroyMenu.argtypes, user32.DestroyMenu.restype = [hobj], wintypes.BOOL
    user32.AppendMenuW.argtypes, user32.AppendMenuW.restype = [hobj, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR], wintypes.BOOL
    user32.TrackPopupMenu.argtypes = [hobj, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, hobj, ctypes.c_void_p]
    user32.TrackPopupMenu.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes, user32.SetForegroundWindow.restype = [hobj], wintypes.BOOL
    user32.GetCursorPos.argtypes, user32.GetCursorPos.restype = [ctypes.c_void_p], wintypes.BOOL
    user32.IsWindowVisible.argtypes, user32.IsWindowVisible.restype = [hobj], wintypes.BOOL
    user32.GetWindowLongW.argtypes, user32.GetWindowLongW.restype = [hobj, ctypes.c_int], wintypes.LONG
    user32.TrackMouseEvent.argtypes, user32.TrackMouseEvent.restype = [ctypes.c_void_p], wintypes.BOOL
    if hasattr(user32, "GetDpiForWindow"):
        user32.GetDpiForWindow.argtypes, user32.GetDpiForWindow.restype = [hobj], wintypes.UINT

    gdi32.CreateCompatibleDC.argtypes, gdi32.CreateCompatibleDC.restype = [hobj], hobj
    gdi32.DeleteDC.argtypes, gdi32.DeleteDC.restype = [hobj], wintypes.BOOL
    gdi32.CreateDIBSection.argtypes = [hobj, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p), hobj, wintypes.DWORD]
    gdi32.CreateDIBSection.restype = hobj
    gdi32.SelectObject.argtypes, gdi32.SelectObject.restype = [hobj, hobj], hobj
    gdi32.DeleteObject.argtypes, gdi32.DeleteObject.restype = [hobj], wintypes.BOOL
    gdi32.CreateSolidBrush.argtypes, gdi32.CreateSolidBrush.restype = [wintypes.DWORD], hobj
    gdi32.CreatePen.argtypes, gdi32.CreatePen.restype = [ctypes.c_int, ctypes.c_int, wintypes.DWORD], hobj
    gdi32.GetStockObject.argtypes, gdi32.GetStockObject.restype = [ctypes.c_int], hobj
    gdi32.CreateFontW.argtypes = [
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR,
    ]
    gdi32.CreateFontW.restype = hobj
    gdi32.MoveToEx.argtypes, gdi32.MoveToEx.restype = [hobj, ctypes.c_int, ctypes.c_int, ctypes.c_void_p], wintypes.BOOL
    gdi32.LineTo.argtypes, gdi32.LineTo.restype = [hobj, ctypes.c_int, ctypes.c_int], wintypes.BOOL
    gdi32.RoundRect.argtypes = [hobj, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    gdi32.RoundRect.restype = wintypes.BOOL
    gdi32.Ellipse.argtypes, gdi32.Ellipse.restype = [hobj, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int], wintypes.BOOL
    gdi32.SetBkMode.argtypes, gdi32.SetBkMode.restype = [hobj, ctypes.c_int], ctypes.c_int
    gdi32.SetTextColor.argtypes, gdi32.SetTextColor.restype = [hobj, wintypes.DWORD], wintypes.DWORD

    _WIN32_APIS_CONFIGURED = True


def _rgb(r: int, g: int, b: int) -> int:
    return (r & 0xFF) | ((g & 0xFF) << 8) | ((b & 0xFF) << 16)


def _apply_rounded_pill_alpha(buf_ptr: int, w: int, h: int) -> None:
    """Apply crisp anti-aliased rounded-pill alpha mask in-place on a 32bpp BGRA DIB buffer."""
    total = w * h * 4
    arr = (ctypes.c_ubyte * total).from_address(buf_ptr)
    data = bytearray(arr)
    radius = (h - 1) * 0.5
    cx_left = radius
    cx_right = (w - 1) - radius
    cy = radius
    for y in range(h):
        dy = y - cy
        row_off = y * w * 4
        for x in range(w):
            if cx_left <= x <= cx_right:
                dist = abs(dy) - radius
            else:
                dx = (x - cx_left) if x < cx_left else (x - cx_right)
                dist = math.hypot(dx, dy) - radius
            off = row_off + x * 4
            if dist <= -0.5:
                data[off + 3] = 255
            elif dist >= 0.5:
                data[off] = 0
                data[off + 1] = 0
                data[off + 2] = 0
                data[off + 3] = 0
            else:
                cov = max(0.0, min(1.0, 0.5 - dist))
                a = int(round(cov * 255))
                data[off] = (data[off] * a) // 255
                data[off + 1] = (data[off + 1] * a) // 255
                data[off + 2] = (data[off + 2] * a) // 255
                data[off + 3] = a
    ctypes.memmove(buf_ptr, bytes(data), total)


class MentionPillWindow:
    """Lightweight non-activating Win32 layered pill docked at bottom-center of Gemini window."""

    def __init__(
        self,
        *,
        visible_pref: bool = True,
        on_toggle_auto: Callable[[], None] | None = None,
        on_manual_mention: Callable[[], None] | None = None,
        on_toggle_all_chats: Callable[[], None] | None = None,
        on_hide_pill: Callable[[], None] | None = None,
    ) -> None:
        self._on_toggle_auto = on_toggle_auto
        self._on_manual_mention = on_manual_mention
        self._on_toggle_all_chats = on_toggle_all_chats
        self._on_hide_pill = on_hide_pill

        self._lock = threading.Lock()
        self._visible_pref: bool = bool(visible_pref)
        self._target_hwnd: int = 0
        self._target_rect: tuple[int, int, int, int] | None = None
        self._target_visible: bool = False
        self._active: bool = False
        self._all_chats: bool = False
        self._enabled: bool = True

        self._hwnd: int = 0
        self._hover_zone: int = 0  # 0=none, 1=left, 2=right
        self._tracking_mouse: bool = False
        self._pill_w: int = PILL_BASE_WIDTH
        self._pill_h: int = PILL_BASE_HEIGHT
        self._scale: float = 1.0
        self._shown: bool = False
        self._is_topmost: bool = False
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._stopped = threading.Event()
        self._wndproc_ref: Any = None
        self._class_atom: int = 0

    @property
    def hwnd(self) -> int:
        return self._hwnd

    def start(self) -> None:
        if sys.platform != "win32" or "unittest" in sys.modules:
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stopped.clear()
            self._ready.clear()
            self._thread = threading.Thread(target=self._pump_loop, name="MentionPillWindow", daemon=True)
            self._thread.start()
        self._ready.wait(timeout=2.0)

    def stop(self) -> None:
        self._stopped.set()
        hwnd = self._hwnd
        if sys.platform == "win32" and hwnd:
            try:
                ctypes.windll.user32.PostMessageW(wintypes.HWND(hwnd), _WM_APP_CLOSE, 0, 0)
            except Exception:
                pass
        with self._lock:
            th = self._thread
            self._thread = None
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=1.5)
        self._hwnd = 0

    def set_visible_pref(self, visible: bool) -> None:
        with self._lock:
            self._visible_pref = bool(visible)
        self._post(_WM_APP_SYNC_BOUNDS)

    def update_bounds(
        self,
        target_hwnd: int,
        target_rect: tuple[int, int, int, int] | None,
        visible: bool,
    ) -> None:
        with self._lock:
            self._target_hwnd = int(target_hwnd or 0)
            self._target_rect = tuple(target_rect) if target_rect is not None else None
            self._target_visible = bool(visible)
        self._post(_WM_APP_SYNC_BOUNDS)

    def update_state(self, active: bool, all_chats: bool, enabled: bool) -> None:
        with self._lock:
            self._active = bool(active)
            self._all_chats = bool(all_chats)
            self._enabled = bool(enabled)
        self._post(_WM_APP_SYNC_STATE)

    def _post(self, msg: int) -> None:
        hwnd = self._hwnd
        if sys.platform != "win32" or not hwnd or self._stopped.is_set():
            return
        try:
            ctypes.windll.user32.PostMessageW(wintypes.HWND(hwnd), msg, 0, 0)
        except Exception:
            pass

    def _split_x(self) -> int:
        return int(round(self._pill_w * 0.46))

    def _update_dpi(self, target_hwnd: int) -> bool:
        user32 = ctypes.windll.user32
        dpi = 96
        try:
            get_dpi = getattr(user32, "GetDpiForWindow", None)
            if get_dpi is not None:
                val = int(get_dpi(wintypes.HWND(target_hwnd or self._hwnd)) or 0)
                if val >= 72:
                    dpi = val
        except Exception:
            dpi = 96
        scale = max(1.0, min(3.0, dpi / 96.0))
        new_w = int(round(PILL_BASE_WIDTH * scale))
        new_h = int(round(PILL_BASE_HEIGHT * scale))
        changed = (new_w != self._pill_w) or (new_h != self._pill_h)
        self._scale = scale
        self._pill_w = new_w
        self._pill_h = new_h
        return changed

    def _sync_bounds_on_ui(self) -> None:
        user32 = ctypes.windll.user32
        hwnd = self._hwnd
        if not hwnd:
            return
        with self._lock:
            th = self._target_hwnd
            t_rect = self._target_rect
            show = self._visible_pref and self._target_visible and bool(th) and t_rect is not None

        if not show or t_rect is None:
            if self._shown:
                if self._is_topmost:
                    user32.SetWindowPos(wintypes.HWND(hwnd), ctypes.c_void_p(_HWND_NOTOPMOST), 0, 0, 0, 0, _SWP_NOACTIVATE | _SWP_NOSIZE | 0x0002)
                    self._is_topmost = False
                user32.ShowWindow(wintypes.HWND(hwnd), _SW_HIDE)
                self._shown = False
            return

        if not user32.IsWindow(wintypes.HWND(th)) or user32.IsIconic(wintypes.HWND(th)):
            if self._shown:
                if self._is_topmost:
                    user32.SetWindowPos(wintypes.HWND(hwnd), ctypes.c_void_p(_HWND_NOTOPMOST), 0, 0, 0, 0, _SWP_NOACTIVATE | _SWP_NOSIZE | 0x0002)
                    self._is_topmost = False
                user32.ShowWindow(wintypes.HWND(hwnd), _SW_HIDE)
                self._shown = False
            return

        if self._update_dpi(th):
            self._render_layered()

        margin = int(round(PILL_BOTTOM_MARGIN * self._scale))
        x, y, _pw, _ph = compute_bottom_center_pill_rect(t_rect, self._pill_w, self._pill_h, bottom_margin=margin)
        fg = int(user32.GetForegroundWindow() or 0)
        th_pid = wintypes.DWORD(0)
        fg_pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(wintypes.HWND(th), ctypes.byref(th_pid))
        if fg:
            user32.GetWindowThreadProcessId(wintypes.HWND(fg), ctypes.byref(fg_pid))
        target_active = bool(fg and (fg == th or fg == hwnd or (th_pid.value and fg_pid.value == th_pid.value)))

        actually_visible = bool(user32.IsWindowVisible(wintypes.HWND(hwnd)))
        flags = _SWP_NOACTIVATE | _SWP_NOSIZE
        if not self._shown or not actually_visible:
            flags |= _SWP_SHOWWINDOW
        if target_active:
            user32.SetWindowPos(wintypes.HWND(hwnd), ctypes.c_void_p(_HWND_TOPMOST), x, y, 0, 0, flags)
            self._is_topmost = True
        else:
            if self._is_topmost:
                user32.SetWindowPos(wintypes.HWND(hwnd), ctypes.c_void_p(_HWND_NOTOPMOST), x, y, 0, 0, flags)
                self._is_topmost = False
            if fg and fg != hwnd and fg != th and user32.IsWindow(wintypes.HWND(fg)) and not (int(user32.GetWindowLongW(wintypes.HWND(fg), -20) or 0) & _WS_EX_TOPMOST):
                user32.SetWindowPos(wintypes.HWND(hwnd), ctypes.c_void_p(fg), x, y, 0, 0, flags)
            else:
                user32.SetWindowPos(wintypes.HWND(hwnd), None, x, y, 0, 0, flags | _SWP_NOZORDER)
        if not self._shown or not actually_visible:
            user32.ShowWindow(wintypes.HWND(hwnd), _SW_SHOWNOACTIVATE)
            self._shown = True

    def _render_layered(self) -> None:
        if not self._hwnd:
            return
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        w, h = self._pill_w, self._pill_h
        split_x = self._split_x()
        with self._lock:
            active = self._active and self._enabled
        hover = self._hover_zone

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD),
            ]

        class BLENDFUNCTION(ctypes.Structure):
            _fields_ = [
                ("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte),
            ]

        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h  # top-down DIB
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = _BI_RGB

        screen_dc = user32.GetDC(None)
        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        bits = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(mem_dc, ctypes.byref(bmi), _DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
        if not hbmp or not bits.value:
            gdi32.DeleteDC(mem_dc)
            user32.ReleaseDC(None, screen_dc)
            return

        old_bmp = gdi32.SelectObject(mem_dc, hbmp)
        font_h = -max(11, int(round(13.5 * self._scale)))
        hfont = gdi32.CreateFontW(font_h, 0, 0, 0, 500, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")
        old_font = gdi32.SelectObject(mem_dc, hfont)
        try:
            # Base warm light pill (#F7F6F2)
            bg_brush = gdi32.CreateSolidBrush(_rgb(0xF7, 0xF6, 0xF2))
            full_rc = wintypes.RECT(0, 0, w, h)
            user32.FillRect(mem_dc, ctypes.byref(full_rc), bg_brush)
            gdi32.DeleteObject(bg_brush)

            # Left zone (⚡ 贴@): subtle hover highlight
            if hover == 1:
                b_left = gdi32.CreateSolidBrush(_rgb(0xEC, 0xEA, 0xE3))
                rc_l = wintypes.RECT(0, 0, split_x, h)
                user32.FillRect(mem_dc, ctypes.byref(rc_l), b_left)
                gdi32.DeleteObject(b_left)

            # Right zone (● 自动@): soft green (#ECFDF5) when active, subtle hover tint
            if active:
                right_col = _rgb(0xE0, 0xF7, 0xEC) if hover == 2 else _rgb(0xEC, 0xFD, 0xF5)
                b_right = gdi32.CreateSolidBrush(right_col)
                rc_r = wintypes.RECT(split_x + 1, 0, w, h)
                user32.FillRect(mem_dc, ctypes.byref(rc_r), b_right)
                gdi32.DeleteObject(b_right)
            elif hover == 2:
                b_right = gdi32.CreateSolidBrush(_rgb(0xEC, 0xEA, 0xE3))
                rc_r = wintypes.RECT(split_x + 1, 0, w, h)
                user32.FillRect(mem_dc, ctypes.byref(rc_r), b_right)
                gdi32.DeleteObject(b_right)

            # 1px vertical divider (#E2E0D8)
            div_pen = gdi32.CreatePen(_PS_SOLID, 1, _rgb(0xE2, 0xE0, 0xD8))
            old_pen = gdi32.SelectObject(mem_dc, div_pen)
            gdi32.MoveToEx(mem_dc, split_x, max(3, int(round(4 * self._scale))), None)
            gdi32.LineTo(mem_dc, split_x, h - max(3, int(round(4 * self._scale))))

            # Outer subtle 1px rounded border (#D8D5CB)
            border_pen = gdi32.CreatePen(_PS_SOLID, 1, _rgb(0xD8, 0xD5, 0xCB))
            gdi32.SelectObject(mem_dc, border_pen)
            null_brush = gdi32.GetStockObject(5)  # HOLLOW_BRUSH
            old_br = gdi32.SelectObject(mem_dc, null_brush)
            gdi32.RoundRect(mem_dc, 0, 0, w, h, h, h)
            gdi32.SelectObject(mem_dc, old_br)
            gdi32.SelectObject(mem_dc, old_pen)
            gdi32.DeleteObject(div_pen)
            gdi32.DeleteObject(border_pen)

            # Status dot on right zone (● 自动@): green (#16A34A) when active, muted gray (#9CA3AF) when inactive
            dot_col = _rgb(0x16, 0xA3, 0x4A) if active else _rgb(0x9C, 0xA3, 0xAF)
            dot_d = max(6, int(round(7 * self._scale)))
            dot_x = split_x + max(8, int(round(10 * self._scale)))
            dot_y = (h - dot_d) // 2
            dot_br = gdi32.CreateSolidBrush(dot_col)
            dot_pen = gdi32.CreatePen(_PS_SOLID, 1, dot_col)
            old_br2 = gdi32.SelectObject(mem_dc, dot_br)
            old_pen2 = gdi32.SelectObject(mem_dc, dot_pen)
            gdi32.Ellipse(mem_dc, dot_x, dot_y, dot_x + dot_d, dot_y + dot_d)
            gdi32.SelectObject(mem_dc, old_br2)
            gdi32.SelectObject(mem_dc, old_pen2)
            gdi32.DeleteObject(dot_br)
            gdi32.DeleteObject(dot_pen)

            # Labels: Left = ⚡ 贴@, Right = ● 自动@
            gdi32.SetBkMode(mem_dc, _TRANSPARENT)
            dt_flags = _DT_CENTER | _DT_VCENTER | _DT_SINGLELINE | _DT_NOPREFIX

            gdi32.SetTextColor(mem_dc, _rgb(0x37, 0x41, 0x51))
            left_rc = wintypes.RECT(max(4, int(round(4 * self._scale))), 0, split_x - 2, h)
            user32.DrawTextW(mem_dc, "⚡ 贴@", -1, ctypes.byref(left_rc), dt_flags)

            gdi32.SetTextColor(mem_dc, _rgb(0x14, 0x53, 0x2D) if active else _rgb(0x4B, 0x55, 0x63))
            right_rc = wintypes.RECT(dot_x + dot_d + max(2, int(round(3 * self._scale))), 0, w - max(4, int(round(6 * self._scale))), h)
            user32.DrawTextW(mem_dc, "自动@", -1, ctypes.byref(right_rc), dt_flags)

            _apply_rounded_pill_alpha(int(bits.value), w, h)

            pt_src = wintypes.POINT(0, 0)
            sz = wintypes.SIZE(w, h)
            blend = BLENDFUNCTION(_AC_SRC_OVER, 0, 255, _AC_SRC_ALPHA)
            user32.UpdateLayeredWindow(
                wintypes.HWND(self._hwnd), screen_dc, None, ctypes.byref(sz),
                mem_dc, ctypes.byref(pt_src), 0, ctypes.byref(blend), _ULW_ALPHA,
            )
        finally:
            gdi32.SelectObject(mem_dc, old_font)
            gdi32.SelectObject(mem_dc, old_bmp)
            gdi32.DeleteObject(hfont)
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(mem_dc)
            user32.ReleaseDC(None, screen_dc)

    def _show_context_menu(self) -> None:
        user32 = ctypes.windll.user32
        hmenu = user32.CreatePopupMenu()
        if not hmenu:
            return
        try:
            with self._lock:
                all_chats = self._all_chats
            flags = _MF_STRING | (_MF_CHECKED if all_chats else 0)
            user32.AppendMenuW(hmenu, flags, _CMD_TOGGLE_ALL_CHATS, "所有对话自动 @")
            user32.AppendMenuW(hmenu, _MF_STRING, _CMD_HIDE_PILL, "隐藏底栏胶囊")
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(wintypes.HWND(self._hwnd))
            cmd = int(
                user32.TrackPopupMenu(
                    hmenu, _TPM_LEFTALIGN | _TPM_BOTTOMALIGN | _TPM_RETURNCMD | _TPM_RIGHTBUTTON,
                    pt.x, pt.y, 0, wintypes.HWND(self._hwnd), None,
                )
                or 0
            )
            if cmd == _CMD_TOGGLE_ALL_CHATS and self._on_toggle_all_chats is not None:
                threading.Thread(target=self._on_toggle_all_chats, daemon=True).start()
            elif cmd == _CMD_HIDE_PILL and self._on_hide_pill is not None:
                threading.Thread(target=self._on_hide_pill, daemon=True).start()
        finally:
            user32.DestroyMenu(hmenu)

    def _handle_wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        user32 = ctypes.windll.user32
        if msg == _WM_MOUSEACTIVATE:
            return _MA_NOACTIVATE
        if msg == _WM_SETCURSOR:
            user32.SetCursor(user32.LoadCursorW(None, _IDC_HAND))
            return 1
        if msg == _WM_MOUSEMOVE:
            x = int(ctypes.c_short(lparam & 0xFFFF).value)
            zone = 1 if x < self._split_x() else 2
            if not self._tracking_mouse:
                class TRACKMOUSEEVENT(ctypes.Structure):
                    _fields_ = [
                        ("cbSize", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                        ("hwndTrack", wintypes.HWND), ("dwHoverTime", wintypes.DWORD),
                    ]
                tme = TRACKMOUSEEVENT(ctypes.sizeof(TRACKMOUSEEVENT), _TME_LEAVE, wintypes.HWND(hwnd), 0)
                user32.TrackMouseEvent(ctypes.byref(tme))
                self._tracking_mouse = True
            if zone != self._hover_zone:
                self._hover_zone = zone
                self._render_layered()
            return 0
        if msg == _WM_MOUSELEAVE:
            self._tracking_mouse = False
            if self._hover_zone != 0:
                self._hover_zone = 0
                self._render_layered()
            return 0
        if msg == _WM_LBUTTONUP:
            x = int(ctypes.c_short(lparam & 0xFFFF).value)
            cb = self._on_manual_mention if x < self._split_x() else self._on_toggle_auto
            if cb is not None:
                threading.Thread(target=cb, daemon=True).start()
            return 0
        if msg == _WM_RBUTTONUP:
            self._show_context_menu()
            return 0
        if msg == _WM_APP_SYNC_BOUNDS:
            self._sync_bounds_on_ui()
            return 0
        if msg == _WM_APP_SYNC_STATE:
            self._render_layered()
            return 0
        if msg == _WM_APP_CLOSE:
            user32.DestroyWindow(wintypes.HWND(hwnd))
            return 0
        if msg == _WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return int(user32.DefWindowProcW(wintypes.HWND(hwnd), msg, wparam, lparam))

    def _pump_loop(self) -> None:
        _configure_win32_apis()
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HANDLE), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HANDLE),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HANDLE),
            ]

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = LRESULT

        def _proc(hwnd, msg, wparam, lparam):
            try:
                return self._handle_wndproc(int(hwnd), int(msg), int(wparam), int(lparam))
            except Exception:
                return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        self._wndproc_ref = WNDPROC(_proc)
        hinst = kernel32.GetModuleHandleW(None)
        cls_name = f"GeminiBridgeAutoMentionPill_{id(self)}"
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        atom = user32.RegisterClassExW(ctypes.byref(wc))
        self._class_atom = int(atom or 0)
        ex_style = _WS_EX_LAYERED | _WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE
        hwnd = int(
            user32.CreateWindowExW(
                ex_style, cls_name, "", _WS_POPUP,
                0, 0, self._pill_w, self._pill_h, None, None, hinst, None,
            )
            or 0
        )
        self._hwnd = hwnd
        self._ready.set()
        if not hwnd:
            return
        self._render_layered()
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._hwnd = 0
            try:
                user32.UnregisterClassW(cls_name, hinst)
            except Exception:
                pass


class AutoMentionController:
    """Coordinates AutoMentionWatcher and MentionPillWindow with DesktopRuntime and Win32DockFollower."""

    def __init__(self, directory, dock_follower, runtime, *, load_prefs, update_pref) -> None:
        from .auto_mention import AutoMentionWatcher

        self._directory = directory
        self._dock_follower = dock_follower
        self._runtime = runtime
        self._update_pref = update_pref
        prefs = load_prefs(directory)
        master_on = bool(prefs.get("autoMentionPillVisible", True))
        self.pill = MentionPillWindow(
            visible_pref=master_on,
            on_toggle_auto=self._toggle_auto,
            on_manual_mention=self._manual_mention,
            on_toggle_all_chats=self._toggle_all,
            on_hide_pill=self._hide_pill,
        )
        self.watcher = AutoMentionWatcher(
            state_dir=directory,
            get_target_hwnd=self._get_target_hwnd,
            has_active_calls=runtime.has_active_calls,
            has_pending_approvals=runtime.has_pending_approvals,
            on_state_change=self.pill.update_state,
            enabled=master_on,
            all_chats=bool(prefs.get("autoMentionAllChats", False)),
            prefix=str(prefs.get("autoMentionPrefix") or "ArcPilot"),
        )

    def _get_target_hwnd(self) -> int:
        th = self._dock_follower.get_last_target_hwnd()
        if self._dock_follower.is_enabled() and th:
            return th
        from .win32_dock import find_gemini_target_hwnd, get_window_rect

        found = find_gemini_target_hwnd(self._dock_follower.get_exclude_hwnds())
        if not found:
            self.pill.update_bounds(0, None, False)
            return 0
        th = int(found["hwnd"])
        rect = None if found.get("minimized") else get_window_rect(th)
        self.pill.update_bounds(th, rect, bool(rect))
        return th

    def _toggle_all(self) -> None:
        nxt = not self.watcher.state.all_chats
        self._update_pref(self._directory, "autoMentionAllChats", nxt)
        self.watcher.set_all_chats(nxt)
        self._runtime.notify_state_change({"reason": "auto_mention_pref"})

    def _hide_pill(self) -> None:
        self._update_pref(self._directory, "autoMentionPillVisible", False)
        self.watcher.set_enabled(False)
        self.pill.set_visible_pref(False)
        self._runtime.notify_state_change({"reason": "auto_mention_pref"})

    def _toggle_auto(self) -> None:
        prev_all = self.watcher.state.all_chats
        self.watcher.toggle_current_chat()
        if self.watcher.state.all_chats != prev_all:
            self._update_pref(self._directory, "autoMentionAllChats", self.watcher.state.all_chats)
            self._runtime.notify_state_change({"reason": "auto_mention_pref"})

    def _manual_mention(self) -> None:
        self.watcher.manual_mention()

    def start(self) -> None:
        self._runtime.set_pill_window(self.pill)
        self._dock_follower.set_on_target_bounds(self.pill.update_bounds)
        self.pill.start()
        self.watcher.start()

    def apply_settings(self, prefs: dict) -> None:
        vis = bool(prefs.get("autoMentionPillVisible", True))
        self.pill.set_visible_pref(vis)
        self.watcher.set_enabled(vis)
        self.watcher.set_all_chats(bool(prefs.get("autoMentionAllChats", False)))
        self.watcher.set_prefix(str(prefs.get("autoMentionPrefix") or "ArcPilot"))

    def stop(self) -> None:
        self._dock_follower.set_on_target_bounds(None)
        self.watcher.stop()
        self.pill.stop()
        self._runtime.set_pill_window(None)


def setup_auto_mention_and_pill(
    directory,
    dock_follower,
    runtime,
    *,
    load_prefs=None,
    update_pref=None,
) -> dict:
    """Wire Win32 AutoMentionWatcher + magnetic MentionPillWindow alongside Win32DockFollower."""
    if sys.platform != "win32":
        return {"get_pill_hwnd": lambda: 0, "stop": lambda: None}
    if load_prefs is None or update_pref is None:
        from .desktop_prefs import load_desktop_prefs, update_desktop_pref

        load_prefs = load_prefs or load_desktop_prefs
        update_pref = update_pref or update_desktop_pref
    ctrl = AutoMentionController(directory, dock_follower, runtime, load_prefs=load_prefs, update_pref=update_pref)
    ctrl.start()
    return {
        "get_pill_hwnd": lambda: ctrl.pill.hwnd,
        "apply_settings": ctrl.apply_settings,
        "stop": ctrl.stop,
    }
