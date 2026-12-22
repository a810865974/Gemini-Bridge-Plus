"""Zero-dependency Windows UI Automation probe for active Gemini Desktop conversation (MIT, clean-room).

Reads the active conversation URL (``/app/<chatId>``) and title directly from
``Gemini.exe`` (Electron/Chromium) via native ``UIAutomationCore.dll`` COM calls
through ``ctypes``. Zero external packages, zero subprocesses, zero console flash.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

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

_REPLY_SETTLED_LABELS = frozenset({"答得好", "答得不好", "good response", "bad response", "thumbs up", "thumbs down"})
_EDIT_PROMPT_LABELS = frozenset({"修改", "edit", "edit prompt"})
_USER_QUERY_AID_RE = re.compile(r"^user-query-content-(\d+)$")
_UIA_TAB_INSTANCE_ID = "uia-desktop"
_AWAITING_CONSENT_RE = re.compile(r"正在等待你输入|waiting for your input", re.IGNORECASE)
TURN_IDLE_SETTLE_SECONDS = 4.0
_EXT_CHAT_STATE_FILE = "ext_chat_state.json"
EXT_CHAT_STATE_TTL_SECONDS = 15.0

_EMPTY_CHAT: dict[str, Any] = {
    "chatId": "", "chatTitle": "", "turnId": "", "turnPrompt": "",
    "turnTitle": "", "url": "", "isGenerating": False,
}
_CACHE_LOCK = threading.Lock()
_PROBE_LOCK = threading.Lock()
_CACHE_VERSION = 0
_CACHE_TS: float = 0.0
_CACHE_VALUE: dict[str, Any] = dict(_EMPTY_CHAT)
_CHAT_TURN_STATE: dict[str, dict[str, Any]] = {}
_TURN_ACTIVITY_GUARDS: list[Callable[[str], bool]] = []
_LAST_EPOCH_INT = 0
_EXT_STATE_SIG: tuple[str, int, int, int] | None = None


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


def _encode_base36(value: int) -> str:
    alphabet = "0123456789abcdefghijklmnopqrstuvwxyz"
    n = max(1, int(value))
    chars: list[str] = []
    while n:
        n, rem = divmod(n, 36)
        chars.append(alphabet[rem])
    return "".join(reversed(chars))


def _next_epoch_turn_id_locked(base_tid: str, prev_tid: str) -> str:
    global _LAST_EPOCH_INT
    candidate_int = max(int(time.time()), _LAST_EPOCH_INT + 1)
    while True:
        _LAST_EPOCH_INT = candidate_int
        nxt = f"{base_tid}@{_encode_base36(candidate_int)}"
        if nxt != prev_tid:
            return nxt
        candidate_int += 1


def register_turn_activity_guard(fn: Callable[[str], bool]) -> None:
    """Register a read-only callback returning True while a chat has active tools/approvals/jobs."""
    if not callable(fn):
        return
    with _CACHE_LOCK:
        if fn not in _TURN_ACTIVITY_GUARDS:
            _TURN_ACTIVITY_GUARDS.append(fn)


def unregister_turn_activity_guard(fn: Callable[[str], bool]) -> None:
    with _CACHE_LOCK:
        if fn in _TURN_ACTIVITY_GUARDS:
            _TURN_ACTIVITY_GUARDS.remove(fn)


def reset_turn_epoch_state(*, clear_guards: bool = False) -> None:
    """Clear in-memory turn epoch state (primarily for deterministic unit tests)."""
    global _LAST_EPOCH_INT, _EXT_STATE_SIG
    with _CACHE_LOCK:
        _CHAT_TURN_STATE.clear()
        _LAST_EPOCH_INT = 0
        _EXT_STATE_SIG = None
        if clear_guards:
            _TURN_ACTIVITY_GUARDS.clear()


def _is_turn_activity_busy(chat_id: str) -> bool:
    with _CACHE_LOCK:
        guards = list(_TURN_ACTIVITY_GUARDS)
    for guard in guards:
        try:
            if guard(chat_id):
                return True
        except Exception:
            return True
    return False


def _ext_chat_state_path(directory: Path | None = None) -> Path | None:
    if directory is not None:
        return Path(directory) / _EXT_CHAT_STATE_FILE
    if _is_test_or_disabled() and not os.environ.get("GEMINI_BRIDGE_STATE_DIR"):
        return None
    try:
        from ..settings import state_dir

        return state_dir() / _EXT_CHAT_STATE_FILE
    except Exception:
        return None


def persist_extension_chat_state(
    directory: Path | None, chat_state: dict[str, Any], *, chat_path: str | None = None, now: float | None = None
) -> str:
    """Atomically persist extension-reported chatState for cross-process readers (MCP/HUD)."""
    cid = str(chat_state.get("chatId") or "").strip() or parse_gemini_chat_url(chat_path or chat_state.get("url") or "")
    path = _ext_chat_state_path(directory) if cid else None
    if not cid or path is None:
        return cid
    ts = time.time() if now is None else float(now)
    raw_seq = chat_state.get("domTurnSeq")
    entry: dict[str, Any] = {
        "chatId": cid,
        "chatTitle": str(chat_state.get("chatTitle") or "")[:120],
        "url": str(chat_state.get("url") or "")[:512],
        "turnPrompt": str(chat_state.get("turnPrompt") or "")[:240],
        "isGenerating": bool(chat_state.get("isGenerating", False)),
        "replySettled": bool(chat_state.get("replySettled", False)),
        "awaitingConsent": bool(chat_state.get("awaitingConsent", False)),
        "domTurnSeq": raw_seq if type(raw_seq) is int and raw_seq >= 0 else None,
        "tabInstanceId": str(chat_state.get("tabInstanceId") or "").strip()[:64],
        "updatedAt": ts,
    }
    try:
        from ..settings import read_json, write_json

        path.parent.mkdir(parents=True, exist_ok=True)
        existing = read_json(path, {})
        chats = dict(existing.get("chats")) if isinstance(existing, dict) and isinstance(existing.get("chats"), dict) else {}
        chats[cid] = entry
        if len(chats) > 16:
            chats = dict(sorted(chats.items(), key=lambda kv: float(kv[1].get("updatedAt") or 0.0) if isinstance(kv[1], dict) else 0.0, reverse=True)[:16])
        write_json(path, {"latestChatId": cid, "updatedAt": ts, "chats": chats})
    except Exception:
        pass
    return cid


def _sync_extension_chat_state_from_disk(directory: Path | None = None) -> bool:
    global _EXT_STATE_SIG
    path = _ext_chat_state_path(directory)
    if path is None:
        return False
    try:
        st = path.stat()
    except OSError:
        return False
    wall_now = time.time()
    if (wall_now - st.st_mtime) > EXT_CHAT_STATE_TTL_SECONDS:
        return False
    sig = (str(path), int(st.st_mtime_ns), int(st.st_size), int(getattr(st, "st_ino", 0)))
    with _CACHE_LOCK:
        if _EXT_STATE_SIG == sig:
            return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    chats = data.get("chats") if isinstance(data, dict) else None
    latest_cid = str(data.get("latestChatId") or "").strip() if isinstance(data, dict) else ""
    entry = chats.get(latest_cid) if isinstance(chats, dict) and latest_cid else None
    if not isinstance(entry, dict):
        return False
    updated_at = float(entry.get("updatedAt") or 0.0)
    if updated_at <= 0.0 or (wall_now - updated_at) > EXT_CHAT_STATE_TTL_SECONDS:
        return False
    with _CACHE_LOCK:
        _EXT_STATE_SIG = sig
    raw_seq = entry.get("domTurnSeq")
    set_cached_gemini_chat(
        str(entry.get("chatId") or latest_cid),
        str(entry.get("chatTitle") or ""),
        str(entry.get("url") or ""),
        turn_prompt=str(entry.get("turnPrompt") or ""),
        is_generating=bool(entry.get("isGenerating", False)),
        reply_settled=bool(entry.get("replySettled", False)),
        awaiting_consent=bool(entry.get("awaitingConsent", False)),
        dom_turn_seq=raw_seq if type(raw_seq) is int and raw_seq >= 0 else None,
        tab_instance_id=str(entry.get("tabInstanceId") or ""),
    )
    return True


def _resolve_turn_id_locked(
    chat_id: str,
    turn_prompt: str,
    *,
    explicit_turn_id: str = "",
    is_generating: bool = False,
    reply_settled: bool = False,
    awaiting_consent: bool = False,
    dom_turn_seq: int | None = None,
    tab_instance_id: str = "",
    busy: bool = False,
    now: float,
) -> str:
    cid = str(chat_id or "").strip()
    tp = clean_turn_prompt(turn_prompt)
    base_tid = compute_turn_id(cid, tp)
    tab_id = str(tab_instance_id or "").strip()
    if explicit_turn_id:
        if cid and base_tid:
            _CHAT_TURN_STATE[cid] = {
                "base_tid": base_tid,
                "active_tid": explicit_turn_id,
                "settled": False,
                "last_gen_true_ts": now if is_generating else 0.0,
                "idle_since_ts": 0.0,
                "dom_turn_seq": dom_turn_seq,
                "tab_instance_id": tab_id,
            }
        return explicit_turn_id
    if not base_tid:
        return ""
    if not cid:
        return base_tid

    state = _CHAT_TURN_STATE.get(cid)
    if state is None or state["base_tid"] != base_tid:
        settled = bool((not is_generating) and reply_settled and (not busy) and (not awaiting_consent))
        idle_since = (
            now
            if (not is_generating) and (not settled) and (not busy) and (not awaiting_consent)
            else 0.0
        )
        _CHAT_TURN_STATE[cid] = {
            "base_tid": base_tid,
            "active_tid": base_tid,
            "settled": settled,
            "last_gen_true_ts": now if is_generating else 0.0,
            "idle_since_ts": idle_since,
            "dom_turn_seq": dom_turn_seq,
            "tab_instance_id": tab_id,
        }
        return base_tid

    same_tab_same_seq = False
    if dom_turn_seq is not None:
        prev_seq = state.get("dom_turn_seq")
        prev_tab = str(state.get("tab_instance_id") or "")
        same_tab = bool(tab_id and prev_tab and tab_id == prev_tab)
        state["dom_turn_seq"] = dom_turn_seq
        if tab_id:
            state["tab_instance_id"] = tab_id
        if same_tab and prev_seq is not None and dom_turn_seq > prev_seq and not busy:
            state["active_tid"] = _next_epoch_turn_id_locked(base_tid, state["active_tid"])
            state["settled"] = False
            state["idle_since_ts"] = 0.0
            if is_generating:
                state["last_gen_true_ts"] = now
            return state["active_tid"]
        same_tab_same_seq = bool(same_tab and prev_seq is not None and dom_turn_seq == prev_seq)

    if is_generating:
        state["last_gen_true_ts"] = now
        state["idle_since_ts"] = 0.0
        if state["settled"]:
            state["active_tid"] = _next_epoch_turn_id_locked(base_tid, state["active_tid"])
            state["settled"] = False
        return state["active_tid"]

    if busy or awaiting_consent:
        state["idle_since_ts"] = 0.0
    elif reply_settled:
        state["settled"] = True
    elif same_tab_same_seq:
        state["idle_since_ts"] = 0.0
    else:
        if state["idle_since_ts"] <= 0.0:
            state["idle_since_ts"] = now
        elif (now - state["idle_since_ts"]) >= TURN_IDLE_SETTLE_SECONDS:
            state["settled"] = True
    return state["active_tid"]


def notify_turn_tool_start(
    chat_id: str | None,
    turn_prompt: str | None = "",
    *,
    turn_id: str = "",
) -> str:
    """Advance turn epoch if a new tool call arrives after the previous turn already settled."""
    cid = str(chat_id or "").strip()
    tp = clean_turn_prompt(turn_prompt)
    base_tid = compute_turn_id(cid, tp) if tp else ""
    with _CACHE_LOCK:
        state = _CHAT_TURN_STATE.get(cid) if cid else None
        if state is not None and (not base_tid or state["base_tid"] == base_tid):
            if state["settled"]:
                state["active_tid"] = _next_epoch_turn_id_locked(state["base_tid"], state["active_tid"])
                state["settled"] = False
            state["idle_since_ts"] = 0.0
            if _CACHE_VALUE.get("chatId") == cid:
                _CACHE_VALUE["turnId"] = state["active_tid"]
            return state["active_tid"]
    return str(turn_id or "").strip() or base_tid


def _is_test_or_disabled() -> bool:
    if os.environ.get("GEMINI_BRIDGE_DISABLE_UIA") == "1":
        return True
    if "unittest" in sys.modules or "pytest" in sys.modules:
        return True
    return False


def _uia_extract_latest_turn_info(
    ctypes_mod: Any, uia: Any, doc_el: Any, vt_fn: Callable[..., Any],
    release_fn: Callable[[Any], None], bstr_prop_fn: Callable[[Any, int], str],
) -> tuple[str, bool, bool, bool, int | None]:
    """Fast reverse tail walk from Document end to read latest prompt, native turn seq & reply state."""
    walker = ctypes_mod.c_void_p()
    try:
        if vt_fn(uia, 14, ctypes_mod.c_long, ctypes_mod.POINTER(ctypes_mod.c_void_p))(uia, ctypes_mod.byref(walker)) != 0 or not walker.value:
            return "", False, False, False, None
        get_last = vt_fn(walker, 5, ctypes_mod.c_long, ctypes_mod.c_void_p, ctypes_mod.POINTER(ctypes_mod.c_void_p))
        get_prev = vt_fn(walker, 7, ctypes_mod.c_long, ctypes_mod.c_void_p, ctypes_mod.POINTER(ctypes_mod.c_void_p))
        owned: list[Any] = []
        stack: list[Any] = [doc_el]
        visited, found_raw, is_generating, reply_settled, awaiting_consent = 0, "", False, False, False
        dom_turn_seq: int | None = None
        try:
            while stack and visited < 400 and not found_raw:
                cur = stack.pop()
                visited += 1
                nm = bstr_prop_fn(cur, 30005).strip()
                nm_low = nm.lower()
                if not reply_settled and dom_turn_seq is None and visited <= 120 and nm_low in _REPLY_SETTLED_LABELS:
                    reply_settled = True
                if not is_generating and not reply_settled:
                    cls_tokens = set(bstr_prop_fn(cur, 30012).lower().split())
                    if ("thinking-header" in cls_tokens and "done" not in cls_tokens) or (
                        nm_low in _EDIT_PROMPT_LABELS and "mat-mdc-button-disabled" in cls_tokens
                    ):
                        is_generating = True
                if not awaiting_consent and visited <= 80 and _AWAITING_CONSENT_RE.search(nm):
                    awaiting_consent = True
                if dom_turn_seq is None:
                    m_aid = _USER_QUERY_AID_RE.match(bstr_prop_fn(cur, 30011).strip())
                    if m_aid:
                        dom_turn_seq = int(m_aid.group(1))
                if nm.startswith(("你说 ", "You said ", "你说:", "你说：")) and not permission_choice(nm):
                    found_raw = nm
                    break
                ch = ctypes_mod.c_void_p()
                get_last(walker, cur, ctypes_mod.byref(ch))
                kids: list[Any] = []
                while ch and ch.value and len(kids) < 32:
                    kids.append(ch)
                    owned.append(ch)
                    nxt = ctypes_mod.c_void_p()
                    get_prev(walker, ch, ctypes_mod.byref(nxt))
                    ch = nxt
                stack.extend(reversed(kids))
        finally:
            for p in owned:
                release_fn(p)
        return clean_turn_prompt(found_raw), is_generating, bool(reply_settled and not is_generating), awaiting_consent, dom_turn_seq
    except Exception:
        return "", False, False, False, None
    finally:
        release_fn(walker)


def _uia_make_helpers(ctypes_mod: Any, wintypes_mod: Any, oleaut32: Any) -> tuple[Any, ...]:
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


def probe_gemini_chat_uia(hwnd: int = 0) -> dict[str, Any]:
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
        VARIANT, _guid, _vt, _release, _bstr_prop = _uia_make_helpers(ctypes, wintypes, ctypes.windll.oleaut32)

        # COINIT_MULTITHREADED = 0x0; S_OK = 0, S_FALSE = 1, RPC_E_CHANGED_MODE = 0x80010106
        hr_init = ole32.CoInitializeEx(None, 0x0)
        need_uninit = hr_init in (0, 1)
        uia, root, cond, arr = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        try:
            clsid = _guid("{FF48DBA4-60EF-4201-AA87-54103EEF594E}")  # CUIAutomation
            iid = _guid("{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}")    # IUIAutomation
            if ole32.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(uia)) != 0 or not uia.value:
                return empty
            if _vt(uia, 6, ctypes.c_long, wintypes.HWND, ctypes.POINTER(ctypes.c_void_p))(uia, wintypes.HWND(target_hwnd), ctypes.byref(root)) != 0 or not root.value:
                return empty

            v_doc = VARIANT()
            v_doc.vt, v_doc.val = 3, 50030  # VT_I4, UIA_DocumentControlTypeId
            if _vt(uia, 23, ctypes.c_long, ctypes.c_int, VARIANT, ctypes.POINTER(ctypes.c_void_p))(uia, 30003, v_doc, ctypes.byref(cond)) != 0 or not cond.value:
                return empty
            if _vt(root, 6, ctypes.c_long, ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(root, 4, cond, ctypes.byref(arr)) != 0 or not arr.value:
                return empty

            count = ctypes.c_int(0)
            _vt(arr, 3, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(arr, ctypes.byref(count))

            fallback = empty
            for idx in range(min(int(count.value), 8)):
                el = ctypes.c_void_p()
                try:
                    if _vt(arr, 4, ctypes.c_long, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(arr, idx, ctypes.byref(el)) != 0 or not el.value:
                        continue
                    url = _bstr_prop(el, 30045)   # UIA_ValueValuePropertyId
                    name = _bstr_prop(el, 30005)  # UIA_NamePropertyId
                    if "gemini.google.com" in url.lower():
                        cid = parse_gemini_chat_url(url)
                        title = clean_gemini_chat_title(name, max_len=80)
                        turn_prompt, is_generating, reply_settled, awaiting_consent, dom_turn_seq = _uia_extract_latest_turn_info(
                            ctypes, uia, el, _vt, _release, _bstr_prop
                        )
                        busy = _is_turn_activity_busy(cid) if cid else False
                        with _CACHE_LOCK:
                            turn_id = _resolve_turn_id_locked(
                                cid,
                                turn_prompt,
                                is_generating=is_generating,
                                reply_settled=reply_settled,
                                awaiting_consent=awaiting_consent,
                                dom_turn_seq=dom_turn_seq,
                                tab_instance_id=_UIA_TAB_INSTANCE_ID if dom_turn_seq is not None else "",
                                busy=busy,
                                now=time.monotonic(),
                            )
                        res = {
                            "chatId": cid,
                            "chatTitle": title,
                            "turnId": turn_id,
                            "turnPrompt": turn_prompt,
                            "turnTitle": summarize_turn_prompt(turn_prompt),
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
    reply_settled: bool = False,
    awaiting_consent: bool = False,
    dom_turn_seq: int | None = None,
    tab_instance_id: str = "",
    now: float | None = None,
) -> None:
    global _CACHE_TS, _CACHE_VALUE, _CACHE_VERSION
    cid = str(chat_id or "").strip()
    tp = clean_turn_prompt(turn_prompt)
    explicit_tid = str(turn_id or "").strip()
    clean_title = clean_gemini_chat_title(chat_title, max_len=80)
    clean_url = str(url or "").strip()
    busy = _is_turn_activity_busy(cid) if cid else False
    sample_now = time.monotonic() if now is None else float(now)
    with _CACHE_LOCK:
        if cid and _CACHE_VALUE.get("chatId") == cid:
            if not tp:
                tp = str(_CACHE_VALUE.get("turnPrompt") or "")
            if not clean_title:
                clean_title = str(_CACHE_VALUE.get("chatTitle") or "")
            if not clean_url:
                clean_url = str(_CACHE_VALUE.get("url") or "")
        tid = _resolve_turn_id_locked(
            cid,
            tp,
            explicit_turn_id=explicit_tid,
            is_generating=bool(is_generating),
            reply_settled=bool(reply_settled),
            awaiting_consent=bool(awaiting_consent),
            dom_turn_seq=dom_turn_seq,
            tab_instance_id=tab_instance_id,
            busy=busy,
            now=sample_now,
        )
        _CACHE_VERSION += 1
        _CACHE_TS = time.monotonic()
        _CACHE_VALUE = {
            "chatId": cid,
            "chatTitle": clean_title,
            "turnId": tid,
            "turnPrompt": tp,
            "turnTitle": summarize_turn_prompt(tp),
            "url": clean_url,
            "isGenerating": bool(is_generating),
        }


def clear_cached_gemini_chat() -> None:
    global _CACHE_TS, _CACHE_VALUE, _CACHE_VERSION, _LAST_EPOCH_INT, _EXT_STATE_SIG
    with _CACHE_LOCK:
        _CACHE_VERSION += 1
        _CACHE_TS = 0.0
        _CACHE_VALUE = dict(_EMPTY_CHAT)
        _CHAT_TURN_STATE.clear()
        _LAST_EPOCH_INT = 0
        _EXT_STATE_SIG = None


def peek_cached_gemini_chat(*, max_age: float = 5.0) -> dict[str, Any] | None:
    """Return cached active Gemini chat without triggering a UIA probe."""
    _sync_extension_chat_state_from_disk()
    now = time.monotonic()
    with _CACHE_LOCK:
        if _CACHE_TS > 0 and (now - _CACHE_TS) <= max_age:
            return dict(_CACHE_VALUE)
    return None


def get_active_gemini_chat(*, max_age: float = 2.0, force: bool = False) -> dict[str, Any]:
    """Return cached active Gemini chat context, probing via UIA at most once per ``max_age``."""
    global _CACHE_TS, _CACHE_VALUE, _CACHE_VERSION
    if not force:
        _sync_extension_chat_state_from_disk()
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
