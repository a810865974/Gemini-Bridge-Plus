"""Zero-dependency Windows UI Automation probe for active Gemini Desktop conversation (MIT, clean-room).

Reads the active conversation URL (``/app/<chatId>``) and title directly from
``Gemini.exe`` (Electron/Chromium) via native ``UIAutomationCore.dll`` COM calls
through ``ctypes``. Zero external packages, zero subprocesses, zero console flash.
"""
from __future__ import annotations

import os
import re
import sys
import threading
import time
from typing import Any

_CHAT_URL_RE = re.compile(r"gemini\.google\.com/(?:u/\d+/)?app/([A-Za-z0-9_-]{4,160})", re.IGNORECASE)
_CHAT_PATH_RE = re.compile(r"/(?:u/\d+/)?app/([A-Za-z0-9_-]{4,160})", re.IGNORECASE)
_SUFFIX_RE = re.compile(r"\s*[-–—]\s*Google\s+Gemini\s*$", re.IGNORECASE)
_MENTION_RE = re.compile(r"^\s*@Gemini\s+Bridge(?:\s+Plus)?\s*", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")

_CACHE_LOCK = threading.Lock()
_CACHE_TS: float = 0.0
_CACHE_VALUE: dict[str, str] = {"chatId": "", "chatTitle": "", "url": ""}


def parse_gemini_chat_url(url_or_path: str | None) -> str:
    """Extract canonical chat ID from a Gemini URL or sessionPath."""
    raw = str(url_or_path or "").strip()
    if not raw:
        return ""
    m = _CHAT_URL_RE.search(raw)
    if m:
        return m.group(1)
    m2 = _CHAT_PATH_RE.search(raw)
    if m2:
        return m2.group(1)
    return ""


def clean_gemini_chat_title(raw_title: str | None, *, max_len: int = 44) -> str:
    """Normalize a Gemini Document/window name into a clean short card badge."""
    s = str(raw_title or "").strip()
    if not s:
        return ""
    s = _SUFFIX_RE.sub("", s).strip()
    s = _WS_RE.sub(" ", s).strip()
    s = _MENTION_RE.sub("", s).strip()
    s = s.replace("`", "").replace("**", "").strip()
    low = s.lower()
    if not s or low in ("gemini", "google gemini", "new chat", "新对话"):
        return ""
    if len(s) > max_len:
        return s[: max_len - 1].rstrip() + "…"
    return s


def _is_test_or_disabled() -> bool:
    if os.environ.get("GEMINI_BRIDGE_DISABLE_UIA") == "1":
        return True
    if "unittest" in sys.modules or "pytest" in sys.modules:
        return True
    return False


def probe_gemini_chat_uia(hwnd: int = 0) -> dict[str, str]:
    """Read active Gemini conversation URL & title via Windows UIA COM (pure ctypes)."""
    empty = {"chatId": "", "chatTitle": "", "url": ""}
    if sys.platform != "win32":
        return empty
    try:
        import ctypes
        from ctypes import wintypes

        target_hwnd = int(hwnd or 0)
        if not target_hwnd:
            from .hud_support import find_gemini_target_hwnd

            tgt = find_gemini_target_hwnd()
            if not tgt or not tgt.get("hwnd"):
                return empty
            target_hwnd = int(tgt["hwnd"])

        ole32 = ctypes.windll.ole32
        oleaut32 = ctypes.windll.oleaut32

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        def _guid(text: str) -> GUID:
            clean = text.strip("{}").replace("-", "")
            return GUID(
                int(clean[0:8], 16),
                int(clean[8:12], 16),
                int(clean[12:16], 16),
                (ctypes.c_ubyte * 8)(*[int(clean[16 + i * 2 : 18 + i * 2], 16) for i in range(8)]),
            )

        class VARIANT(ctypes.Structure):
            _fields_ = [
                ("vt", wintypes.USHORT),
                ("r1", wintypes.WORD),
                ("r2", wintypes.WORD),
                ("r3", wintypes.WORD),
                ("val", ctypes.c_void_p),
                ("pad", ctypes.c_void_p),
            ]

        def _vt(ptr: ctypes.c_void_p, index: int, restype: Any, *argtypes: Any) -> Any:
            vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0]
            fn = ctypes.cast(vtable, ctypes.POINTER(ctypes.c_void_p))[index]
            return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(fn)

        def _release(ptr: ctypes.c_void_p) -> None:
            if ptr and ptr.value:
                try:
                    _vt(ptr, 2, wintypes.ULONG)(ptr)
                except Exception:
                    pass

        def _bstr_prop(elem: ctypes.c_void_p, prop_id: int) -> str:
            var = VARIANT()
            hr_p = _vt(elem, 10, ctypes.c_long, ctypes.c_int, ctypes.POINTER(VARIANT))(
                elem, prop_id, ctypes.byref(var)
            )
            text = ""
            if hr_p == 0 and var.vt == 8 and var.val:
                text = ctypes.wstring_at(var.val)
            oleaut32.VariantClear(ctypes.byref(var))
            return text

        # COINIT_MULTITHREADED = 0x0; S_OK = 0, S_FALSE = 1, RPC_E_CHANGED_MODE = 0x80010106
        hr_init = ole32.CoInitializeEx(None, 0x0)
        need_uninit = hr_init in (0, 1)
        uia = ctypes.c_void_p()
        root = ctypes.c_void_p()
        cond = ctypes.c_void_p()
        arr = ctypes.c_void_p()
        try:
            clsid = _guid("{FF48DBA4-60EF-4201-AA87-54103EEF594E}")  # CUIAutomation
            iid = _guid("{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}")    # IUIAutomation
            hr_cc = ole32.CoCreateInstance(
                ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(uia)
            )
            if hr_cc != 0 or not uia.value:
                return empty

            # IUIAutomation::ElementFromHandle (vtable 6)
            hr_el = _vt(uia, 6, ctypes.c_long, wintypes.HWND, ctypes.POINTER(ctypes.c_void_p))(
                uia, wintypes.HWND(target_hwnd), ctypes.byref(root)
            )
            if hr_el != 0 or not root.value:
                return empty

            # IUIAutomation::CreatePropertyCondition (vtable 23) for ControlType == Document (50030)
            v_doc = VARIANT()
            v_doc.vt = 3  # VT_I4
            v_doc.val = 50030  # UIA_DocumentControlTypeId
            hr_cond = _vt(uia, 23, ctypes.c_long, ctypes.c_int, VARIANT, ctypes.POINTER(ctypes.c_void_p))(
                uia, 30003, v_doc, ctypes.byref(cond)
            )
            if hr_cond != 0 or not cond.value:
                return empty

            # IUIAutomationElement::FindAll (vtable 6), TreeScope_Descendants = 4
            hr_find = _vt(root, 6, ctypes.c_long, ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
                root, 4, cond, ctypes.byref(arr)
            )
            if hr_find != 0 or not arr.value:
                return empty

            count = ctypes.c_int(0)
            _vt(arr, 3, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(arr, ctypes.byref(count))

            fallback = empty
            for idx in range(min(int(count.value), 8)):
                el = ctypes.c_void_p()
                try:
                    hr_get = _vt(arr, 4, ctypes.c_long, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
                        arr, idx, ctypes.byref(el)
                    )
                    if hr_get != 0 or not el.value:
                        continue
                    url = _bstr_prop(el, 30045)   # UIA_ValueValuePropertyId
                    name = _bstr_prop(el, 30005)  # UIA_NamePropertyId
                    if "gemini.google.com" in url.lower():
                        cid = parse_gemini_chat_url(url)
                        title = clean_gemini_chat_title(name)
                        if cid:
                            return {"chatId": cid, "chatTitle": title, "url": url}
                        fallback = {"chatId": "", "chatTitle": title, "url": url}
                finally:
                    _release(el)
            return fallback
        finally:
            for ptr in (arr, cond, root, uia):
                _release(ptr)
            if need_uninit:
                try:
                    ole32.CoUninitialize()
                except Exception:
                    pass
    except Exception:
        return empty


def set_cached_gemini_chat(chat_id: str = "", chat_title: str = "", url: str = "") -> None:
    global _CACHE_TS, _CACHE_VALUE
    with _CACHE_LOCK:
        _CACHE_TS = time.monotonic()
        _CACHE_VALUE = {
            "chatId": str(chat_id or "").strip(),
            "chatTitle": clean_gemini_chat_title(chat_title),
            "url": str(url or "").strip(),
        }


def clear_cached_gemini_chat() -> None:
    global _CACHE_TS, _CACHE_VALUE
    with _CACHE_LOCK:
        _CACHE_TS = 0.0
        _CACHE_VALUE = {"chatId": "", "chatTitle": "", "url": ""}


def get_active_gemini_chat(*, max_age: float = 2.0, force: bool = False) -> dict[str, str]:
    """Return cached active Gemini chat context, probing via UIA at most once per ``max_age``."""
    global _CACHE_TS, _CACHE_VALUE
    if not force and _is_test_or_disabled():
        with _CACHE_LOCK:
            if _CACHE_TS > 0:
                return dict(_CACHE_VALUE)
        return {"chatId": "", "chatTitle": "", "url": ""}

    now = time.monotonic()
    with _CACHE_LOCK:
        if not force and _CACHE_TS > 0 and (now - _CACHE_TS) <= max_age:
            return dict(_CACHE_VALUE)

    probed = probe_gemini_chat_uia()
    with _CACHE_LOCK:
        _CACHE_TS = time.monotonic()
        _CACHE_VALUE = dict(probed)
        return dict(_CACHE_VALUE)
