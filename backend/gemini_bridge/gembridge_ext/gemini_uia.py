"""Shared stateless Windows UI Automation (UIA) primitives for Gemini Desktop probes (pure ctypes, MIT)."""

from __future__ import annotations

import re
from typing import Any, Callable

# COM CLSID / IID and UIA property / control-type constants
CLSID_CUIAUTOMATION = "{FF48DBA4-60EF-4201-AA87-54103EEF594E}"
IID_IUIAUTOMATION = "{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}"

UIA_PROCESS_ID_PROP = 30002
UIA_CONTROL_TYPE_PROP = 30003
UIA_NAME_PROP = 30005
UIA_AUTOMATION_ID_PROP = 30011
UIA_CLASS_NAME_PROP = 30012
UIA_VALUE_PROP = 30045
UIA_EDIT_CONTROL_TYPE = 50004
UIA_DOCUMENT_CONTROL_TYPE = 50030
UIA_TEXT_PATTERN_ID = 10014

# Shared Gemini DOM/UIA semantic labels and regexes
REPLY_SETTLED_LABELS = frozenset(
    {"答得好", "答得不好", "good response", "bad response", "thumbs up", "thumbs down"}
)
EDIT_PROMPT_LABELS = frozenset({"修改", "edit", "edit prompt"})
USER_QUERY_AID_RE = re.compile(r"^user-query-content-(\d+)$")
USER_PROMPT_PREFIXES = ("你说 ", "You said ", "你说:", "你说：")
AWAITING_CONSENT_RE = re.compile(r"正在等待你输入|waiting for your input", re.IGNORECASE)


def is_reply_settled_label(name: str) -> bool:
    """Return True if a UIA node name matches a settled Gemini reply feedback button."""
    return name.strip().lower() in REPLY_SETTLED_LABELS


def is_generating_node(name: str, class_name: str) -> bool:
    """Return True if a UIA node indicates an active Gemini generation/thinking state."""
    cls_tokens = set(class_name.lower().split())
    if "thinking-header" in cls_tokens and "done" not in cls_tokens:
        return True
    return name.strip().lower() in EDIT_PROMPT_LABELS and "mat-mdc-button-disabled" in cls_tokens


def parse_user_query_turn_seq(automation_id: str) -> int | None:
    """Extract numeric turn sequence from a Gemini user-query-content-<N> AutomationId."""
    match = USER_QUERY_AID_RE.match(automation_id.strip())
    return int(match.group(1)) if match else None


def is_user_prompt_name(name: str) -> bool:
    """Return True if a UIA node name starts with a Gemini user-prompt prefix."""
    return name.startswith(USER_PROMPT_PREFIXES)


def is_awaiting_consent_name(name: str) -> bool:
    """Return True if a UIA node name indicates Gemini is waiting for user tool consent."""
    return bool(AWAITING_CONSENT_RE.search(name))


def uia_make_helpers(ctypes_mod: Any, wintypes_mod: Any, oleaut32: Any) -> tuple[Any, ...]:
    """Create pure-ctypes COM GUID/VARIANT structures and vtable/BSTR property accessors."""

    class GUID(ctypes_mod.Structure):
        _fields_ = [
            ("Data1", wintypes_mod.DWORD),
            ("Data2", wintypes_mod.WORD),
            ("Data3", wintypes_mod.WORD),
            ("Data4", ctypes_mod.c_ubyte * 8),
        ]

    class VARIANT(ctypes_mod.Structure):
        _fields_ = [
            ("vt", wintypes_mod.USHORT),
            ("r1", wintypes_mod.WORD),
            ("r2", wintypes_mod.WORD),
            ("r3", wintypes_mod.WORD),
            ("val", ctypes_mod.c_void_p),
            ("pad", ctypes_mod.c_void_p),
        ]

    def _guid(text: str) -> GUID:
        clean = text.strip("{}").replace("-", "")
        return GUID(
            int(clean[0:8], 16),
            int(clean[8:12], 16),
            int(clean[12:16], 16),
            (ctypes_mod.c_ubyte * 8)(*[int(clean[16 + i * 2 : 18 + i * 2], 16) for i in range(8)]),
        )

    def _vt(ptr: Any, index: int, restype: Any, *argtypes: Any) -> Any:
        vtable = ctypes_mod.cast(ptr, ctypes_mod.POINTER(ctypes_mod.c_void_p))[0]
        fn = ctypes_mod.cast(vtable, ctypes_mod.POINTER(ctypes_mod.c_void_p))[index]
        return ctypes_mod.WINFUNCTYPE(restype, ctypes_mod.c_void_p, *argtypes)(fn)

    def _release(ptr: Any) -> None:
        if ptr and ptr.value:
            try:
                _vt(ptr, 2, wintypes_mod.ULONG)(ptr)
            except Exception:
                pass

    def _bstr_prop(elem: Any, prop_id: int) -> str:
        var = VARIANT()
        hr_p = _vt(elem, 10, ctypes_mod.c_long, ctypes_mod.c_int, ctypes_mod.POINTER(VARIANT))(
            elem, prop_id, ctypes_mod.byref(var)
        )
        text = ""
        if hr_p == 0 and var.vt == 8 and var.val:
            text = ctypes_mod.wstring_at(var.val)
        oleaut32.VariantClear(ctypes_mod.byref(var))
        return text

    return VARIANT, _guid, _vt, _release, _bstr_prop


def uia_int_prop(
    ctypes_mod: Any, elem: Any, prop_id: int, vt_fn: Any, variant_cls: Any, oleaut32: Any
) -> int:
    """Read an integer (VT_I4) UIA property value."""
    var = variant_cls()
    hr = vt_fn(elem, 10, ctypes_mod.c_long, ctypes_mod.c_int, ctypes_mod.POINTER(variant_cls))(
        elem, prop_id, ctypes_mod.byref(var)
    )
    val = int(var.val or 0) if (hr == 0 and var.vt == 3) else 0
    oleaut32.VariantClear(ctypes_mod.byref(var))
    return val


def uia_read_text_pattern(
    ctypes_mod: Any, elem: Any, vt_fn: Any, release_fn: Callable[[Any], None], oleaut32: Any
) -> str:
    """Read up to 512 chars from an element's UIA TextPattern DocumentRange."""
    pat = ctypes_mod.c_void_p()
    doc_range = ctypes_mod.c_void_p()
    bstr = ctypes_mod.c_void_p()
    try:
        hr = vt_fn(elem, 16, ctypes_mod.c_long, ctypes_mod.c_int, ctypes_mod.POINTER(ctypes_mod.c_void_p))(
            elem, UIA_TEXT_PATTERN_ID, ctypes_mod.byref(pat)
        )
        if hr != 0 or not pat.value:
            return ""
        # IUIAutomationTextPattern::get_DocumentRange is vtable index 6
        hr_r = vt_fn(pat, 6, ctypes_mod.c_long, ctypes_mod.POINTER(ctypes_mod.c_void_p))(
            pat, ctypes_mod.byref(doc_range)
        )
        if hr_r != 0 or not doc_range.value:
            return ""
        # IUIAutomationTextRange::GetText(maxLength, &retVal) is vtable index 13
        hr_t = vt_fn(doc_range, 13, ctypes_mod.c_long, ctypes_mod.c_int, ctypes_mod.POINTER(ctypes_mod.c_void_p))(
            doc_range, 512, ctypes_mod.byref(bstr)
        )
        if hr_t == 0 and bstr.value:
            return ctypes_mod.wstring_at(bstr.value)
        return ""
    except Exception:
        return ""
    finally:
        if bstr.value:
            try:
                oleaut32.SysFreeString(bstr)
            except Exception:
                pass
        release_fn(doc_range)
        release_fn(pat)


def uia_reverse_walk(
    ctypes_mod: Any,
    uia: Any,
    root_el: Any,
    vt_fn: Callable[..., Any],
    release_fn: Callable[[Any], None],
    visitor: Callable[[Any, int], bool],
    *,
    max_visited: int = 400,
    max_children: int = 32,
) -> None:
    """Reverse DFS tail-walk using ControlViewWalker; stops early when visitor(elem, visited) returns True."""
    walker = ctypes_mod.c_void_p()
    try:
        if (
            vt_fn(uia, 14, ctypes_mod.c_long, ctypes_mod.POINTER(ctypes_mod.c_void_p))(
                uia, ctypes_mod.byref(walker)
            )
            != 0
            or not walker.value
        ):
            return
        get_last = vt_fn(walker, 5, ctypes_mod.c_long, ctypes_mod.c_void_p, ctypes_mod.POINTER(ctypes_mod.c_void_p))
        get_prev = vt_fn(walker, 7, ctypes_mod.c_long, ctypes_mod.c_void_p, ctypes_mod.POINTER(ctypes_mod.c_void_p))
        owned: list[Any] = []
        stack: list[Any] = [root_el]
        visited = 0
        try:
            while stack and visited < max_visited:
                cur = stack.pop()
                visited += 1
                if visitor(cur, visited):
                    break
                ch = ctypes_mod.c_void_p()
                get_last(walker, cur, ctypes_mod.byref(ch))
                kids: list[Any] = []
                while ch and ch.value:
                    kids.append(ch)
                    owned.append(ch)
                    if len(kids) >= max_children:
                        break
                    nxt = ctypes_mod.c_void_p()
                    get_prev(walker, ch, ctypes_mod.byref(nxt))
                    ch = nxt
                stack.extend(reversed(kids))
        finally:
            for ptr in owned:
                release_fn(ptr)
    except Exception:
        return
    finally:
        release_fn(walker)


def uia_is_generating(
    ctypes_mod: Any,
    uia: Any,
    doc_el: Any,
    vt_fn: Callable[..., Any],
    release_fn: Callable[[Any], None],
    bstr_prop_fn: Callable[[Any, int], str],
) -> bool:
    """Fast reverse tail scan returning True if Gemini document is actively generating/thinking."""
    generating = False

    def _visit(cur: Any, _visited: int) -> bool:
        nonlocal generating
        nm = bstr_prop_fn(cur, UIA_NAME_PROP).strip()
        if is_reply_settled_label(nm):
            return True
        if is_generating_node(nm, bstr_prop_fn(cur, UIA_CLASS_NAME_PROP)):
            generating = True
            return True
        return is_user_prompt_name(nm)

    uia_reverse_walk(ctypes_mod, uia, doc_el, vt_fn, release_fn, _visit, max_visited=120, max_children=24)
    return generating


def uia_extract_latest_turn_info(
    ctypes_mod: Any,
    uia: Any,
    doc_el: Any,
    vt_fn: Callable[..., Any],
    release_fn: Callable[[Any], None],
    bstr_prop_fn: Callable[[Any, int], str],
    *,
    is_permission_choice: Callable[[str], Any] | None = None,
) -> tuple[str, bool, bool, bool, int | None]:
    """Reverse tail walk from Document end to read raw prompt, generation/settled/consent flags & turn seq."""
    found_raw = ""
    is_generating = False
    reply_settled = False
    awaiting_consent = False
    dom_turn_seq: int | None = None

    def _visit(cur: Any, visited: int) -> bool:
        nonlocal found_raw, is_generating, reply_settled, awaiting_consent, dom_turn_seq
        nm = bstr_prop_fn(cur, UIA_NAME_PROP).strip()
        if not reply_settled and dom_turn_seq is None and visited <= 120 and is_reply_settled_label(nm):
            reply_settled = True
        if not is_generating and not reply_settled:
            if is_generating_node(nm, bstr_prop_fn(cur, UIA_CLASS_NAME_PROP)):
                is_generating = True
        if not awaiting_consent and visited <= 80 and is_awaiting_consent_name(nm):
            awaiting_consent = True
        if dom_turn_seq is None:
            parsed_seq = parse_user_query_turn_seq(bstr_prop_fn(cur, UIA_AUTOMATION_ID_PROP))
            if parsed_seq is not None:
                dom_turn_seq = parsed_seq
        if is_user_prompt_name(nm) and not (is_permission_choice and is_permission_choice(nm)):
            found_raw = nm
            return True
        return False

    uia_reverse_walk(ctypes_mod, uia, doc_el, vt_fn, release_fn, _visit, max_visited=400, max_children=32)
    return found_raw, is_generating, bool(reply_settled and not is_generating), awaiting_consent, dom_turn_seq


def uia_find_document_array(
    ctypes_mod: Any,
    wintypes_mod: Any,
    uia: Any,
    target_hwnd: int,
    variant_cls: Any,
    vt_fn: Callable[..., Any],
) -> tuple[Any, Any, Any, int]:
    """Find UIA Document descendants under target_hwnd; returns (root, cond, arr, count)."""
    root = ctypes_mod.c_void_p()
    cond = ctypes_mod.c_void_p()
    arr = ctypes_mod.c_void_p()
    try:
        th_w = wintypes_mod.HWND(int(target_hwnd))
        if (
            vt_fn(uia, 6, ctypes_mod.c_long, wintypes_mod.HWND, ctypes_mod.POINTER(ctypes_mod.c_void_p))(
                uia, th_w, ctypes_mod.byref(root)
            )
            != 0
            or not root.value
        ):
            return root, cond, arr, 0
        v_doc = variant_cls()
        v_doc.vt, v_doc.val = 3, UIA_DOCUMENT_CONTROL_TYPE  # VT_I4
        if (
            vt_fn(uia, 23, ctypes_mod.c_long, ctypes_mod.c_int, variant_cls, ctypes_mod.POINTER(ctypes_mod.c_void_p))(
                uia, UIA_CONTROL_TYPE_PROP, v_doc, ctypes_mod.byref(cond)
            )
            != 0
            or not cond.value
        ):
            return root, cond, arr, 0
        if (
            vt_fn(root, 6, ctypes_mod.c_long, ctypes_mod.c_int, ctypes_mod.c_void_p, ctypes_mod.POINTER(ctypes_mod.c_void_p))(
                root, 4, cond, ctypes_mod.byref(arr)
            )
            != 0
            or not arr.value
        ):
            return root, cond, arr, 0
        count = ctypes_mod.c_int(0)
        vt_fn(arr, 3, ctypes_mod.c_long, ctypes_mod.POINTER(ctypes_mod.c_int))(arr, ctypes_mod.byref(count))
        return root, cond, arr, int(count.value)
    except Exception:
        for ptr in (arr, cond, root):
            if ptr and ptr.value:
                try:
                    vt_fn(ptr, 2, ctypes_mod.c_ulong)(ptr)
                except Exception:
                    pass
        raise
