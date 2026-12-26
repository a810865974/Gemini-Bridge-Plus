"""Zero-dependency Windows UI Automation probe for active Gemini Desktop conversation (MIT, clean-room).

Reads the active conversation URL (``/app/<chatId>``) and title directly from
``Gemini.exe`` (Electron/Chromium) via native ``UIAutomationCore.dll`` COM calls
through ``ctypes``. Zero external packages, zero subprocesses, zero console flash.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import gemini_client_state as client_state
from .gemini_uia import (
    CLSID_CUIAUTOMATION,
    IID_IUIAUTOMATION,
    REPLY_SETTLED_LABELS,
    UIA_NAME_PROP,
    UIA_VALUE_PROP,
    uia_extract_latest_turn_info,
    uia_find_document_array,
    uia_make_helpers,
)

_CHAT_URL_RE = re.compile(r"gemini\.google\.com/(?:u/\d+/)?app/([A-Za-z0-9_-]{4,160})", re.IGNORECASE)
_CHAT_PATH_RE = re.compile(r"/(?:u/\d+/)?app/([A-Za-z0-9_-]{4,160})", re.IGNORECASE)
_SUFFIX_RE = re.compile(r"\s*[-–—]\s*Google\s+Gemini\s*$", re.IGNORECASE)
_LEADING_MENTION_RE = re.compile(
    r"^(?:\s*(?:@?(?:ArcPilot|LocalPilot|Gemini\s+Bridge(?:\s+Plus)?)|@[A-Za-z][A-Za-z0-9_-]{1,39})(?=$|[\s,，:：、\u4e00-\u9fff])[\s,，:：、]*)+",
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

_REPLY_SETTLED_LABELS = REPLY_SETTLED_LABELS
_UIA_TAB_INSTANCE_ID = "uia-desktop"
TURN_IDLE_SETTLE_SECONDS = client_state.TURN_IDLE_SETTLE_SECONDS
_EXT_CHAT_STATE_FILE = "ext_chat_state.json"
EXT_CHAT_STATE_TTL_SECONDS = 15.0

_EMPTY_CHAT: dict[str, Any] = {
    "chatId": "", "chatTitle": "", "turnId": "", "turnPrompt": "",
    "turnTitle": "", "url": "", "isGenerating": False,
    "replySettled": False, "awaitingConsent": False, "domTurnSeq": None, "tabInstanceId": "",
}
_PROBE_LOCK = threading.RLock()
_CACHE_TS = 0.0  # Monotonic retry throttle for empty UIA results only.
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


def reset_turn_epoch_state() -> None:
    global _EXT_STATE_SIG
    client_state.reset_turn_epoch_state()
    _EXT_STATE_SIG = None


def peek_cached_chat_id() -> str:
    """Return the currently cached chatId without disk sync or UIA probing."""
    return (client_state.peek_active_snapshot(None) or {}).get("chatId", "")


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


def _resolve_busy(busy: bool | Callable[[str], bool], chat_id: str) -> bool:
    if callable(busy):
        try:
            return bool(busy(chat_id))
        except Exception:
            return True
    return bool(busy)


def _sync_extension_chat_state_from_disk(
    directory: Path | None = None, *, busy: bool | Callable[[str], bool] = False,
) -> bool:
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
    if _EXT_STATE_SIG == sig:
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    chats = data.get("chats") if isinstance(data, dict) else None
    latest_cid = str(data.get("latestChatId") or "").strip() if isinstance(data, dict) else ""
    if not isinstance(chats, dict):
        return False
    changed = False
    for cid, entry in chats.items():
        if not cid or not isinstance(entry, dict):
            continue
        try:
            stamp = float(entry.get("updatedAt") or 0)
        except (ValueError, TypeError, OverflowError):
            continue
        if not 0 <= wall_now - stamp <= EXT_CHAT_STATE_TTL_SECONDS:
            continue
        old = client_state.get_chat_snapshot(cid)
        if old and old["observedAt"] >= stamp:
            continue
        result = _publish_sample(
            {**entry, "chatId": cid}, busy=busy, source="extension",
            observed_at=stamp, activate=cid == latest_cid,
        )
        changed |= result is not None
    _EXT_STATE_SIG = sig
    return changed


def _publish_sample(sample: dict[str, Any], *, busy: bool | Callable[[str], bool], **options):
    cid = str(sample.get("chatId") or "").strip()
    return client_state.publish_observation(
        cid, sample.get("chatTitle", ""), sample.get("url", ""),
        turn_prompt=sample.get("turnPrompt", ""), is_generating=sample.get("isGenerating", False),
        reply_settled=sample.get("replySettled", False), awaiting_consent=sample.get("awaitingConsent", False),
        dom_turn_seq=sample.get("domTurnSeq"), tab_instance_id=sample.get("tabInstanceId", ""),
        busy=_resolve_busy(busy, cid), **options,
    )


def notify_turn_tool_start(
    chat_id: str | None,
    turn_prompt: str | None = "",
    *,
    turn_id: str = "",
    busy: bool = False,
) -> str:
    return client_state.notify_turn_tool_start(chat_id, turn_prompt, turn_id=turn_id, busy=busy)


def _is_test_or_disabled() -> bool:
    if os.environ.get("GEMINI_BRIDGE_DISABLE_UIA") == "1":
        return True
    if "unittest" in sys.modules or "pytest" in sys.modules:
        return True
    return False


def _on_state_event(event: dict[str, Any]) -> None:
    if event["type"] != "turn_settled" or _is_test_or_disabled():
        return
    from ..settings import state_dir
    from .host_chat_sync import notify_turn_settled

    notify_turn_settled(state_dir(), chat_id=event["chatId"], chat_title=event["chatTitle"])


client_state.subscribe_state_events(_on_state_event)


def probe_gemini_chat_uia(hwnd: int = 0, *, busy: bool | Callable[[str], bool] = False) -> dict[str, Any]:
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
        VARIANT, _guid, _vt, _release, _bstr_prop = uia_make_helpers(ctypes, wintypes, ctypes.windll.oleaut32)

        # COINIT_MULTITHREADED = 0x0; S_OK = 0, S_FALSE = 1, RPC_E_CHANGED_MODE = 0x80010106
        hr_init = ole32.CoInitializeEx(None, 0x0)
        need_uninit = hr_init in (0, 1)
        uia, root, cond, arr = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        try:
            clsid = _guid(CLSID_CUIAUTOMATION)
            iid = _guid(IID_IUIAUTOMATION)
            if ole32.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(uia)) != 0 or not uia.value:
                return empty
            root, cond, arr, count_val = uia_find_document_array(ctypes, wintypes, uia, target_hwnd, VARIANT, _vt)
            if not arr.value:
                return empty

            fallback = empty
            for idx in range(min(count_val, 8)):
                el = ctypes.c_void_p()
                try:
                    if _vt(arr, 4, ctypes.c_long, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(arr, idx, ctypes.byref(el)) != 0 or not el.value:
                        continue
                    url = _bstr_prop(el, UIA_VALUE_PROP)
                    name = _bstr_prop(el, UIA_NAME_PROP)
                    if "gemini.google.com" in url.lower():
                        cid = parse_gemini_chat_url(url)
                        title = clean_gemini_chat_title(name, max_len=80)
                        raw_prompt, is_generating, reply_settled, awaiting_consent, dom_turn_seq = uia_extract_latest_turn_info(
                            ctypes, uia, el, _vt, _release, _bstr_prop, is_permission_choice=permission_choice
                        )
                        turn_prompt = clean_turn_prompt(raw_prompt)
                        res = {
                            "chatId": cid,
                            "chatTitle": title,
                            "turnId": compute_turn_id(cid, turn_prompt),
                            "turnPrompt": turn_prompt,
                            "turnTitle": summarize_turn_prompt(turn_prompt),
                            "url": url,
                            "isGenerating": bool(is_generating),
                            "replySettled": bool(reply_settled),
                            "awaitingConsent": bool(awaiting_consent),
                            "domTurnSeq": dom_turn_seq,
                            "tabInstanceId": _UIA_TAB_INSTANCE_ID if dom_turn_seq is not None else "",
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
    busy: bool | Callable[[str], bool] = False,
    now: float | None = None,
) -> None:
    global _CACHE_TS
    cid = str(chat_id or "").strip()
    client_state.publish_observation(
        cid, chat_title, url, turn_id=turn_id, turn_prompt=turn_prompt,
        is_generating=is_generating, reply_settled=reply_settled, awaiting_consent=awaiting_consent,
        dom_turn_seq=dom_turn_seq, tab_instance_id=tab_instance_id, busy=_resolve_busy(busy, cid), now=now,
    )
    if not cid:
        _CACHE_TS = time.monotonic()


def clear_cached_gemini_chat() -> None:
    global _CACHE_TS, _EXT_STATE_SIG
    client_state.reset_turn_epoch_state(clear_snapshots=True)
    _CACHE_TS = 0.0
    _EXT_STATE_SIG = None


def peek_cached_gemini_chat(
    *, max_age: float = 5.0, busy: bool | Callable[[str], bool] = False,
) -> dict[str, Any] | None:
    """Read only the in-memory observation, without disk access or UIA."""
    return client_state.peek_active_snapshot(max_age)


def get_active_gemini_chat(
    *, max_age: float = 2.0, force: bool = False, busy: bool | Callable[[str], bool] = False,
) -> dict[str, Any]:
    """Return cached active Gemini chat context, probing via UIA at most once per ``max_age``."""
    global _CACHE_TS
    if not force:
        _sync_extension_chat_state_from_disk(busy=busy)
    version = client_state.get_snapshot_revision()
    if not force:
        if _is_test_or_disabled():
            return client_state.get_active_snapshot(None) or dict(_EMPTY_CHAT)
        cached = client_state.get_active_snapshot(max_age)
        if cached and (cached["chatId"] or time.monotonic() - _CACHE_TS <= .15):
            return cached

    with _PROBE_LOCK:
        if version == client_state.get_snapshot_revision():
            probed = probe_gemini_chat_uia(busy=busy) if (callable(busy) or busy) else probe_gemini_chat_uia()
            result = _publish_sample(probed, busy=busy, source="uia", expected_revision=version)
            if result and not result["chatId"]:
                _CACHE_TS = time.monotonic()
        return client_state.get_active_snapshot(None) or dict(_EMPTY_CHAT)
