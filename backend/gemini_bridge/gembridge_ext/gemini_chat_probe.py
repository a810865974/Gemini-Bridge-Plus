"""Zero-dependency Windows UI Automation probe for active Gemini Desktop conversation (MIT, clean-room).

Reads the active conversation URL (``/app/<chatId>``) and title directly from
``Gemini.exe`` (Electron/Chromium) via native ``UIAutomationCore.dll`` COM calls
through ``ctypes``. Zero external packages, zero subprocesses, zero console flash.
"""
from __future__ import annotations

import hashlib
import os
import re
import sys
import threading
import time
from typing import Any

_CHAT_URL_RE = re.compile(r"gemini\.google\.com/(?:u/\d+/)?app/([A-Za-z0-9_-]{4,160})", re.IGNORECASE)
_CHAT_PATH_RE = re.compile(r"/(?:u/\d+/)?app/([A-Za-z0-9_-]{4,160})", re.IGNORECASE)
_SUFFIX_RE = re.compile(r"\s*[-–—]\s*Google\s+Gemini\s*$", re.IGNORECASE)
_LEADING_MENTION_RE = re.compile(
    r"^(?:\s*@(?:Gemini\s+Bridge(?:\s+Plus)?|[A-Za-z][A-Za-z0-9_-]{1,39})(?=$|[\s,，:：、\u4e00-\u9fff])[\s,，:：、]*)+",
    re.IGNORECASE,
)
_TRAILING_MENTION_RE = re.compile(
    r"(?:(?<![A-Za-z0-9._%+-])[\s,，。；;、]*@(?:Gemini\s+Bridge(?:\s+Plus)?|[A-Za-z][A-Za-z0-9_-]{1,39}))+\s*$",
    re.IGNORECASE,
)


def _strip_mentions(text: str) -> str:
    """Strip leading/trailing @MCP mention handles (e.g. @Gemini Bridge, @LocalPilot)."""
    cleaned = _LEADING_MENTION_RE.sub("", text).strip()
    cleaned = _TRAILING_MENTION_RE.sub("", cleaned).strip()
    return cleaned or text.strip()
_YOU_SAID_RE = re.compile(r"^\s*(?:你说|You\s+said)\s*[:：]?\s*", re.IGNORECASE)
_FILLER_BOUNDARY = r"[\s，,：:、。！？!?；;]"
_FILLER_PREFIX_RE = re.compile(
    r"^(?:(?:"
    r"(?:刚刚在这里|刚刚|等下|等一下|嗯|好的|好吧|还有|另外|顺便|现在|这个|就是|就是说|再)"
    rf"(?={_FILLER_BOUNDARY}|$)"
    r"|我就是说(?![的了个])|不好意思发错了|不好意思|回答我几个问题|麻烦帮我|麻烦|先别改|先帮我"
    r"|帮我看看|帮我查一下|帮我|请帮我|请问|请|能不能把|能不能|能否把|能否|我希望的是|我想要的是|我想"
    rf"){_FILLER_BOUNDARY}*)+"
)
_CLAUSE_SPLIT_RE = re.compile(r"[，。？！；,\.\?!;\n]+")
_WS_RE = re.compile(r"\s+")


def _char_display_width(ch: str) -> int:
    code = ord(ch)
    if (
        0x1100 <= code <= 0x115F
        or 0x2E80 <= code <= 0x9FFF
        or 0xAC00 <= code <= 0xD7A3
        or 0xF900 <= code <= 0xFAFF
        or 0xFE10 <= code <= 0xFE6F
        or 0xFF00 <= code <= 0xFF60
        or 0xFFE0 <= code <= 0xFFE6
    ):
        return 2
    return 1


def _display_width(text: str) -> int:
    return sum(_char_display_width(ch) for ch in text)


def _truncate_display_width(text: str, max_width: int) -> str:
    if max_width <= 0 or _display_width(text) <= max_width:
        return text
    out: list[str] = []
    used = 0
    budget = max(2, max_width - 1)
    for ch in text:
        w = _char_display_width(ch)
        if used + w > budget:
            break
        out.append(ch)
        used += w
    return "".join(out).rstrip("，。、 ·-:") + "…"

_STOP_GENERATING_LABELS = frozenset({"停止回答", "停止生成", "stop response", "stop generating"})

_EMPTY_CHAT: dict[str, Any] = {
    "chatId": "",
    "chatTitle": "",
    "turnId": "",
    "turnPrompt": "",
    "turnTitle": "",
    "url": "",
    "isGenerating": False,
}
_CACHE_LOCK = threading.Lock()
_PROBE_LOCK = threading.Lock()
_CACHE_VERSION = 0
_CACHE_TS: float = 0.0
_CACHE_VALUE: dict[str, Any] = dict(_EMPTY_CHAT)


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


def clean_gemini_chat_title(raw_title: str | None, *, max_len: int = 16) -> str:
    """Normalize a Gemini Document/window name into a clean short level-1 heading."""
    s = str(raw_title or "").strip()
    if not s:
        return ""
    s = _SUFFIX_RE.sub("", s).strip()
    s = _WS_RE.sub(" ", s).strip()
    s = _strip_mentions(s)
    s = s.replace("`", "").replace("**", "").strip()
    low = s.lower()
    if not s or low in ("gemini", "google gemini", "new chat", "新对话"):
        return ""
    if max_len > 0 and len(s) > max_len:
        return s[: max_len - 1].rstrip("，。、 ·-:") + "…"
    return s


def clean_turn_prompt(raw_prompt: str | None, *, max_len: int = 240) -> str:
    """Strip '你说 '/'You said ' and '@Gemini Bridge' prefix, keeping full prompt text for tooltips."""
    s = str(raw_prompt or "").strip()
    if not s:
        return ""
    s = _YOU_SAID_RE.sub("", s).strip()
    s = _strip_mentions(s)
    s = _WS_RE.sub(" ", s).strip()
    if len(s) > max_len:
        return s[: max_len - 1].rstrip() + "…"
    return s


_PERMISSION_CHOICES = frozenset({
    "拒绝", "不允许", "允许一次", "始终允许", "允许",
    "allow once", "always allow", "allow", "deny", "decline", "don't allow",
})


def permission_choice(raw_prompt: str | None) -> str:
    choice = clean_turn_prompt(raw_prompt)
    return choice if choice.casefold() in _PERMISSION_CHOICES else ""


def summarize_turn_prompt(raw_prompt: str | None, *, max_len: int = 20, max_width: int = 20) -> str:
    """Compress a user turn prompt into a concise level-2 card title (~10 CJK / 20 ASCII width) without LLM."""
    s = clean_turn_prompt(raw_prompt, max_len=240)
    if not s:
        return ""
    s = s.replace("`", "").replace("**", "").strip()
    trimmed = _FILLER_PREFIX_RE.sub("", s).strip()
    if len(trimmed) >= 2:
        s = trimmed
    clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(s) if c.strip()]
    if clauses:
        pick = clauses[0]
        # Accumulate subsequent clauses when the opening clause is too short (< 6 CJK chars / 12 display width)
        # so short openers like "修好了，..." naturally show ~10 Chinese characters of real context.
        for nxt in clauses[1:]:
            if _display_width(pick) >= 12:
                break
            pick = f"{pick}，{nxt}"
        s = pick
    if max_width > 0 and _display_width(s) > max_width:
        s = _truncate_display_width(s, max_width)
    if max_len > 0 and len(s) > max_len:
        s = s[: max_len - 1].rstrip("，。、 ·-:") + "…"
    return s


def compute_turn_id(chat_id: str | None, raw_prompt: str | None) -> str:
    """Deterministic per-turn fingerprint from chatId + cleaned prompt text."""
    p = clean_turn_prompt(raw_prompt, max_len=240)
    if not p:
        return ""
    c = str(chat_id or "").strip()
    return hashlib.sha1(f"{c}\n{p}".encode("utf-8")).hexdigest()[:12]


def _is_test_or_disabled() -> bool:
    if os.environ.get("GEMINI_BRIDGE_DISABLE_UIA") == "1":
        return True
    if "unittest" in sys.modules or "pytest" in sys.modules:
        return True
    return False


def probe_gemini_chat_uia(hwnd: int = 0) -> dict[str, str]:
    """Read active Gemini conversation URL, title & latest turn prompt via Windows UIA COM (pure ctypes)."""
    empty = dict(_EMPTY_CHAT)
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

            def _extract_latest_turn_info(doc_el: ctypes.c_void_p) -> tuple[str, bool]:
                """Fast reverse tail walk from the end of Document to read latest user prompt & generating state."""
                walker = ctypes.c_void_p()
                try:
                    # IUIAutomation::get_RawViewWalker (vtable 14)
                    hr_w = _vt(uia, 14, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
                        uia, ctypes.byref(walker)
                    )
                    if hr_w != 0 or not walker.value:
                        return "", False
                    get_last = _vt(walker, 5, ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
                    get_prev = _vt(walker, 7, ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))

                    owned: list[ctypes.c_void_p] = []
                    stack: list[ctypes.c_void_p] = [doc_el]
                    visited = 0
                    found_raw = ""
                    is_generating = False
                    try:
                        while stack and visited < 400 and not found_raw:
                            cur = stack.pop()
                            visited += 1
                            nm = _bstr_prop(cur, 30005).strip()
                            if not is_generating and visited <= 40 and nm.lower() in _STOP_GENERATING_LABELS:
                                is_generating = True
                            if nm.startswith("你说 ") or nm.startswith("You said ") or nm.startswith("你说:") or nm.startswith("你说："):
                                if not permission_choice(nm):
                                    found_raw = nm
                                    break
                            ch = ctypes.c_void_p()
                            get_last(walker, cur, ctypes.byref(ch))
                            kids: list[ctypes.c_void_p] = []
                            while ch and ch.value and len(kids) < 32:
                                kids.append(ch)
                                owned.append(ch)
                                nxt = ctypes.c_void_p()
                                get_prev(walker, ch, ctypes.byref(nxt))
                                ch = nxt
                            for k in reversed(kids):
                                stack.append(k)
                    finally:
                        for p in owned:
                            _release(p)
                    return clean_turn_prompt(found_raw), is_generating
                except Exception:
                    return "", False
                finally:
                    _release(walker)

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
                        title = clean_gemini_chat_title(name, max_len=80)
                        turn_prompt, is_generating = _extract_latest_turn_info(el)
                        turn_id = compute_turn_id(cid, turn_prompt)
                        turn_title = summarize_turn_prompt(turn_prompt)
                        res = {
                            "chatId": cid,
                            "chatTitle": title,
                            "turnId": turn_id,
                            "turnPrompt": turn_prompt,
                            "turnTitle": turn_title,
                            "url": url,
                            "isGenerating": bool(is_generating),
                        }
                        if cid:
                            return res
                        fallback = res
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


def set_cached_gemini_chat(
    chat_id: str = "",
    chat_title: str = "",
    url: str = "",
    *,
    turn_id: str = "",
    turn_prompt: str = "",
    is_generating: bool = False,
) -> None:
    global _CACHE_TS, _CACHE_VALUE, _CACHE_VERSION
    cid = str(chat_id or "").strip()
    tp = clean_turn_prompt(turn_prompt)
    tid = str(turn_id or "").strip() or compute_turn_id(cid, tp)
    with _CACHE_LOCK:
        _CACHE_VERSION += 1
        _CACHE_TS = time.monotonic()
        _CACHE_VALUE = {
            "chatId": cid,
            "chatTitle": clean_gemini_chat_title(chat_title, max_len=80),
            "turnId": tid,
            "turnPrompt": tp,
            "turnTitle": summarize_turn_prompt(tp),
            "url": str(url or "").strip(),
            "isGenerating": bool(is_generating),
        }


def clear_cached_gemini_chat() -> None:
    global _CACHE_TS, _CACHE_VALUE, _CACHE_VERSION
    with _CACHE_LOCK:
        _CACHE_VERSION += 1
        _CACHE_TS = 0.0
        _CACHE_VALUE = dict(_EMPTY_CHAT)


def peek_cached_gemini_chat(*, max_age: float = 5.0) -> dict[str, Any] | None:
    """Return cached active Gemini chat without triggering a UIA probe."""
    now = time.monotonic()
    with _CACHE_LOCK:
        if _CACHE_TS > 0 and (now - _CACHE_TS) <= max_age:
            return dict(_CACHE_VALUE)
    return None


def get_active_gemini_chat(*, max_age: float = 2.0, force: bool = False) -> dict[str, Any]:
    """Return cached active Gemini chat context, probing via UIA at most once per ``max_age``."""
    global _CACHE_TS, _CACHE_VALUE, _CACHE_VERSION
    if not force and _is_test_or_disabled():
        with _CACHE_LOCK:
            if _CACHE_TS > 0:
                return dict(_CACHE_VALUE)
        return dict(_EMPTY_CHAT)

    now = time.monotonic()
    with _CACHE_LOCK:
        version = _CACHE_VERSION
        ttl = max_age if _CACHE_VALUE.get("chatId") else min(max_age, .15)
        if not force and _CACHE_TS > 0 and (now - _CACHE_TS) <= ttl:
            return dict(_CACHE_VALUE)

    with _PROBE_LOCK:
        with _CACHE_LOCK:
            if version != _CACHE_VERSION:
                return dict(_CACHE_VALUE)
        probed = probe_gemini_chat_uia()
        with _CACHE_LOCK:
            if version == _CACHE_VERSION:
                _CACHE_TS = time.monotonic()
                _CACHE_VALUE = dict(probed)
                _CACHE_VERSION += 1
            return dict(_CACHE_VALUE)
