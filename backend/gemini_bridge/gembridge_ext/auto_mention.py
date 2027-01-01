"""Zero-injection Win32 UIA auto-mention watcher & SendInput typer for Gemini Desktop (stdlib ctypes only, MIT)."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys
import threading
import time
from typing import Callable

from ..settings import write_json
from . import gemini_client_state
from .gemini_uia import (
    CLSID_CUIAUTOMATION,
    IID_IUIAUTOMATION,
    UIA_CONTROL_TYPE_PROP,
    UIA_EDIT_CONTROL_TYPE,
    UIA_NAME_PROP,
    UIA_PROCESS_ID_PROP,
    UIA_VALUE_PROP,
    uia_find_document_array,
    uia_int_prop,
    uia_is_generating,
    uia_make_helpers,
    uia_read_text_pattern,
)

if sys.platform == "win32":
    from ctypes import wintypes
else:  # pragma: no cover - non-Windows import safety
    wintypes = None  # type: ignore[assignment]

DEFAULT_MENTION_PREFIX = "ArcPilot"
AUTO_MENTION_STATE_FILE = "auto_mention_chats.json"
MAX_ACTIVATED_CHATS = 80
DEFAULT_COOLDOWN_SECONDS = 1.8

_APP_CHAT_URL_RE = re.compile(r"gemini\.google\.com/(?:u/\d+/)?app(?:/([A-Za-z0-9_-]{4,160}))?", re.IGNORECASE)
_APP_CHAT_PATH_RE = re.compile(r"^/(?:u/\d+/)?app(?:/([A-Za-z0-9_-]{4,160}))?(?:[/?#].*)?$", re.IGNORECASE)
_INVISIBLE_CHARS_RE = re.compile(r"[\s\u200b\u200c\u200d\ufeff\u00a0]+")

# Win32 SendInput constants
_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004
_VK_SHIFT = 0x10
_VK_CONTROL = 0x11
_VK_MENU = 0x12
_VK_ESCAPE = 0x1B
_VK_LWIN = 0x5B
_VK_RWIN = 0x5C
_GA_ROOT = 2
_SW_RESTORE = 9


def sanitize_mention_prefix(raw: str | None, default: str = DEFAULT_MENTION_PREFIX) -> str:
    """Normalize a connector mention prefix: strip leading '@', trim, max 48 chars."""
    text = str(raw or "").strip().lstrip("@").strip()
    if not text:
        return default
    return text[:48]


def normalize_chat_key(url_or_path: str | None) -> str:
    """Normalize a Gemini URL or path into '/app' or '/app/<chat_id>' ('' if unrelated)."""
    raw = str(url_or_path or "").strip()
    if not raw:
        return ""
    m = _APP_CHAT_URL_RE.search(raw)
    if m:
        cid = m.group(1)
        return f"/app/{cid}" if cid else "/app"
    m2 = _APP_CHAT_PATH_RE.match(raw)
    if m2:
        cid = m2.group(1)
        return f"/app/{cid}" if cid else "/app"
    return ""


def is_persistent_chat_key(chat_key: str | None) -> bool:
    """Return True if chat_key represents a saved conversation '/app/<id>' (not landing '/app')."""
    norm = normalize_chat_key(chat_key)
    return norm.startswith("/app/") and len(norm) >= 9


def _clean_editor_text(text: str | None) -> str:
    return _INVISIBLE_CHARS_RE.sub(" ", str(text or "")).strip()


def text_has_mention(text: str | None, prefix: str = DEFAULT_MENTION_PREFIX) -> bool:
    """Return True if editor text already contains '@<prefix>' (case-insensitive)."""
    cleaned = _clean_editor_text(text)
    if not cleaned:
        return False
    pref = sanitize_mention_prefix(prefix)
    pattern = re.compile(rf"(?:^|\s)@{re.escape(pref)}(?:$|\s|[,，:：、])", re.IGNORECASE)
    return bool(pattern.search(cleaned))


def is_mention_only_text(text: str | None, prefix: str = DEFAULT_MENTION_PREFIX) -> bool:
    """Return True if editor text consists solely of '@<prefix>' (plus whitespace)."""
    cleaned = _clean_editor_text(text)
    if not cleaned:
        return False
    pref = sanitize_mention_prefix(prefix)
    return cleaned.casefold() == f"@{pref}".casefold()


def _is_mention_prefix_fragment(text: str | None, prefix: str = DEFAULT_MENTION_PREFIX) -> bool:
    """Return True if editor text is a partial or full '@<prefix>' (e.g. while backspacing)."""
    cleaned = _clean_editor_text(text)
    if not cleaned:
        return False
    target = f"@{sanitize_mention_prefix(prefix)}".casefold()
    return target.startswith(cleaned.casefold())


@dataclass(frozen=True)
class EditorProbeSnapshot:
    chat_key: str = ""
    editor_found: bool = False
    editor_focused: bool = False
    editor_blank: bool = True
    editor_text: str = ""
    has_mention: bool = False
    is_generating: bool = False
    window_foreground: bool = False
    turn_id: str = ""
    dom_turn_seq: int | None = None
    tab_instance_id: str = ""
    submission_seq: int = 0


@dataclass
class _ChatTurnState:
    consumed: bool = False
    last_turn_id: str = ""
    last_dom_seq: int | None = None
    last_tab_id: str = ""
    last_submission_seq: int | None = None
    draft_while_idle: bool = False


def _seed_turn_baseline(st: _ChatTurnState, snapshot: EditorProbeSnapshot) -> None:
    sub_seq = max(0, int(snapshot.submission_seq or 0))
    if st.last_submission_seq is None or sub_seq > 0:
        st.last_submission_seq = sub_seq
    if snapshot.dom_turn_seq is not None:
        st.last_dom_seq = snapshot.dom_turn_seq
    tab = str(snapshot.tab_instance_id or "").strip()
    if tab:
        st.last_tab_id = tab
    tid = str(snapshot.turn_id or "").strip()
    if tid:
        st.last_turn_id = tid


class AutoMentionStateMachine:
    """Anti-annoyance per-chat state machine for automatic '@Prefix ' injection."""

    def __init__(
        self,
        *,
        state_path: Path | None = None,
        enabled: bool = True,
        all_chats: bool = False,
        prefix: str = DEFAULT_MENTION_PREFIX,
        cooldown_sec: float = DEFAULT_COOLDOWN_SECONDS,
        max_chats: int = MAX_ACTIVATED_CHATS,
    ) -> None:
        self._state_path = Path(state_path) if state_path is not None else None
        self.enabled = bool(enabled)
        self.all_chats = bool(all_chats)
        self.prefix = sanitize_mention_prefix(prefix)
        self.cooldown_sec = max(0.0, float(cooldown_sec))
        self.max_chats = max(1, int(max_chats))
        self._activated_chats: list[str] = []
        self._ephemeral_app_active: bool = False
        self._opted_out_chats: set[str] = set()
        self._turn_states: dict[str, _ChatTurnState] = {}
        self._last_chat_key, self._last_inject_ts = "", -1e9
        self._lock = threading.RLock()
        if self._state_path is not None:
            self.load()

    def load(self) -> None:
        if self._state_path is None or not self._state_path.is_file():
            return
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
        except Exception:
            return
        items = raw.get("activatedChats") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        if not isinstance(items, list):
            return
        cleaned, seen = [], set()
        for item in items:
            key = normalize_chat_key(str(item or ""))
            if is_persistent_chat_key(key) and key not in seen:
                seen.add(key)
                cleaned.append(key)
        with self._lock:
            self._activated_chats = cleaned[-self.max_chats :]

    def save(self) -> None:
        if self._state_path is None:
            return
        with self._lock:
            payload = {"version": 1, "activatedChats": list(self._activated_chats[-self.max_chats :])}
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            write_json(self._state_path, payload)
        except OSError:
            pass

    @property
    def activated_chats(self) -> list[str]:
        with self._lock:
            return list(self._activated_chats)

    @property
    def current_chat_key(self) -> str:
        with self._lock:
            return self._last_chat_key

    def is_chat_active(self, chat_key: str | None) -> bool:
        key = normalize_chat_key(chat_key)
        with self._lock:
            if not self.enabled:
                return False
            if self.all_chats:
                return True
            if key == "/app":
                return self._ephemeral_app_active
            return bool(key) and key in self._activated_chats

    def activate_chat(self, chat_key: str | None, *, clear_suppression: bool = True) -> bool:
        key = normalize_chat_key(chat_key)
        if not key:
            return False
        changed = False
        with self._lock:
            self._opted_out_chats.discard(key)
            if clear_suppression:
                st = self._turn_states.get(key)
                if st is not None:
                    st.consumed = False
                    st.draft_while_idle = False
            if key == "/app":
                self._ephemeral_app_active = True
                return True
            if is_persistent_chat_key(key):
                if key in self._activated_chats:
                    self._activated_chats.remove(key)
                self._activated_chats.append(key)
                self._activated_chats = self._activated_chats[-self.max_chats :]
                changed = True
        if changed:
            self.save()
        return True

    def deactivate_chat(self, chat_key: str | None) -> None:
        key = normalize_chat_key(chat_key)
        changed = False
        with self._lock:
            if key == "/app":
                self._ephemeral_app_active = False
            else:
                if is_persistent_chat_key(key):
                    self._opted_out_chats.add(key)
                if key in self._activated_chats:
                    self._activated_chats.remove(key)
                    changed = True
            if key:
                self._turn_states.pop(key, None)
        if changed:
            self.save()

    def toggle_chat(self, chat_key: str | None) -> bool:
        key = normalize_chat_key(chat_key) or self.current_chat_key or "/app"
        with self._lock:
            self._last_chat_key = key
            if self.is_chat_active(key):
                self.all_chats = False
                self.deactivate_chat(key)
                return False
            self.enabled = True
            self.activate_chat(key, clear_suppression=True)
            return True

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            self.enabled = bool(enabled)

    def set_all_chats(self, all_chats: bool) -> None:
        with self._lock:
            self.all_chats = bool(all_chats)
            if self.all_chats:
                self._opted_out_chats.clear()

    def set_prefix(self, prefix: str) -> None:
        with self._lock:
            self.prefix = sanitize_mention_prefix(prefix)

    def rollback_failed_inject(self, chat_key: str | None) -> None:
        key = normalize_chat_key(chat_key)
        with self._lock:
            st = self._turn_states.get(key) if key else None
            if st is not None:
                st.consumed = False

    def mark_manual_mention(
        self,
        chat_key: str | None,
        *,
        snapshot: EditorProbeSnapshot | None = None,
        now: float | None = None,
    ) -> None:
        key = normalize_chat_key(chat_key) or self.current_chat_key
        ts = time.monotonic() if now is None else float(now)
        with self._lock:
            if key:
                st = self._turn_states.setdefault(key, _ChatTurnState())
                st.consumed = True
                st.draft_while_idle = False
                if snapshot is not None:
                    _seed_turn_baseline(st, snapshot)
            self._last_inject_ts = ts

    def evaluate(
        self, snapshot: EditorProbeSnapshot, *, has_active_calls: bool = False,
        has_pending_approvals: bool = False, now: float | None = None,
    ) -> bool:
        """Update state from a read-only probe snapshot and return True iff auto-injection should fire."""
        ts = time.monotonic() if now is None else float(now)
        chat_key = normalize_chat_key(snapshot.chat_key)
        need_save = False

        with self._lock:
            prev_key = self._last_chat_key
            if chat_key and chat_key != prev_key:
                if prev_key == "/app" and is_persistent_chat_key(chat_key) and self._ephemeral_app_active:
                    self._ephemeral_app_active = False
                    if chat_key in self._activated_chats:
                        self._activated_chats.remove(chat_key)
                    self._activated_chats.append(chat_key)
                    self._activated_chats = self._activated_chats[-self.max_chats :]
                    need_save = True
                self._last_chat_key = chat_key

            if has_active_calls and is_persistent_chat_key(chat_key) and chat_key not in self._opted_out_chats:
                if chat_key not in self._activated_chats:
                    self._activated_chats.append(chat_key)
                    self._activated_chats = self._activated_chats[-self.max_chats :]
                    need_save = True

            st = self._turn_states.setdefault(chat_key, _ChatTurnState()) if chat_key else None
            if st is not None:
                sub_seq = max(0, int(snapshot.submission_seq or 0))
                seq = snapshot.dom_turn_seq
                tab = str(snapshot.tab_instance_id or "").strip()
                tid = str(snapshot.turn_id or "").strip()
                same_tab = not (tab and st.last_tab_id and tab != st.last_tab_id)
                if not same_tab:
                    # Page reload / tab switch resets client-side submission_seq & dom_turn_seq baselines.
                    st.last_submission_seq = None
                    st.last_dom_seq = None

                has_sub_tracking = bool(sub_seq > 0 or (st.last_submission_seq or 0) > 0)
                has_dom_or_tid = bool(
                    seq is not None or st.last_dom_seq is not None or tid or st.last_turn_id
                )

                turn_advanced = False
                if has_sub_tracking:
                    # Tier 1: submission_seq authoritative tracking (require established baseline).
                    turn_advanced = bool(
                        st.last_submission_seq is not None
                        and sub_seq > 0
                        and sub_seq > st.last_submission_seq
                    )
                    st.draft_while_idle = False
                elif has_dom_or_tid:
                    # Tier 2: dom_turn_seq / turn_id authoritative tracking without editor heuristics.
                    seq_advanced = bool(
                        same_tab and seq is not None and st.last_dom_seq is not None and seq > st.last_dom_seq
                    )
                    tid_advanced = bool(tid and st.last_turn_id and tid != st.last_turn_id)
                    turn_advanced = bool(seq_advanced or tid_advanced)
                    st.draft_while_idle = False
                else:
                    # Tier 3: pure UIA fallback when no client_state turn identity exists.
                    if snapshot.editor_found and not snapshot.editor_blank:
                        if snapshot.is_generating:
                            st.draft_while_idle = False
                        elif not _is_mention_prefix_fragment(snapshot.editor_text, self.prefix):
                            st.draft_while_idle = True
                    elif snapshot.editor_found and snapshot.editor_blank:
                        if st.draft_while_idle and snapshot.is_generating:
                            turn_advanced = True
                        st.draft_while_idle = False

                if turn_advanced:
                    st.consumed = False
                    st.draft_while_idle = False
                    if not tid:
                        st.last_turn_id = ""

                if st.last_submission_seq is None:
                    st.last_submission_seq = sub_seq
                elif sub_seq > 0:
                    st.last_submission_seq = sub_seq
                if seq is not None:
                    st.last_dom_seq = seq
                if tab:
                    st.last_tab_id = tab
                if tid:
                    st.last_turn_id = tid

            should_inject = (
                self.enabled and bool(chat_key) and st is not None and not st.consumed
                and self.is_chat_active(chat_key) and snapshot.window_foreground
                and snapshot.editor_found and snapshot.editor_focused and snapshot.editor_blank
                and not snapshot.has_mention and not has_pending_approvals
                and (ts - self._last_inject_ts) >= self.cooldown_sec
            )
            if should_inject and st is not None:
                self._last_inject_ts = ts
                st.consumed = True
                st.draft_while_idle = False
        if need_save:
            self.save()
        return should_inject


# --- Win32 SendInput (zero-clipboard Unicode typing, never sends Enter) ---

def _make_sendinput_types():
    ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32
    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]
    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]
    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]
    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]
    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]
    return INPUT, KEYBDINPUT


def _wait_for_modifiers_release(timeout: float = 0.35) -> None:
    if sys.platform != "win32":
        return
    user32 = ctypes.windll.user32
    mods = (_VK_SHIFT, _VK_CONTROL, _VK_MENU, _VK_LWIN, _VK_RWIN)
    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() < deadline:
        if not any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in mods):
            return
        time.sleep(0.015)


def send_unicode_text(text: str) -> bool:
    """Type Unicode text via Win32 SendInput(KEYEVENTF_UNICODE) without touching clipboard or sending Enter."""
    if sys.platform != "win32" or not text:
        return False
    safe_text = text.replace("\r", "").replace("\n", "")
    if not safe_text:
        return False
    _wait_for_modifiers_release()
    try:
        INPUT, KEYBDINPUT = _make_sendinput_types()
        utf16 = safe_text.encode("utf-16-le")
        units = [int.from_bytes(utf16[i : i + 2], "little") for i in range(0, len(utf16), 2)]
        events = (INPUT * (len(units) * 2))()
        for idx, code in enumerate(units):
            events[idx * 2].type = _INPUT_KEYBOARD
            events[idx * 2].u.ki = KEYBDINPUT(0, code, _KEYEVENTF_UNICODE, 0, 0)
            events[idx * 2 + 1].type = _INPUT_KEYBOARD
            events[idx * 2 + 1].u.ki = KEYBDINPUT(0, code, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP, 0, 0)
        sent = ctypes.windll.user32.SendInput(len(events), ctypes.byref(events), ctypes.sizeof(INPUT))
        return int(sent) == len(events)
    except Exception:
        return False


def send_shift_escape() -> bool:
    """Send Shift+Esc via SendInput to focus Gemini's chat input without touching clipboard."""
    if sys.platform != "win32":
        return False
    _wait_for_modifiers_release()
    try:
        INPUT, KEYBDINPUT = _make_sendinput_types()
        events = (INPUT * 4)()
        seq = (
            (_VK_SHIFT, 0),
            (_VK_ESCAPE, 0),
            (_VK_ESCAPE, _KEYEVENTF_KEYUP),
            (_VK_SHIFT, _KEYEVENTF_KEYUP),
        )
        for i, (vk, flags) in enumerate(seq):
            events[i].type = _INPUT_KEYBOARD
            events[i].u.ki = KEYBDINPUT(vk, 0, flags, 0, 0)
        sent = ctypes.windll.user32.SendInput(4, ctypes.byref(events), ctypes.sizeof(INPUT))
        return int(sent) == 4
    except Exception:
        return False


# --- Read-only Windows UI Automation probe (pure ctypes COM) ---

_EDITOR_PLACEHOLDER_TEXTS = frozenset({
    "接着提问", "继续提问", "问问 gemini", "向 gemini 提问", "在此处输入提示", "输入提示",
    "ask gemini", "enter a prompt here", "enter a prompt for gemini",
})


def _is_placeholder_text(cleaned: str, editor_name: str = "") -> bool:
    if not cleaned:
        return True
    low = cleaned.casefold()
    return low in _EDITOR_PLACEHOLDER_TEXTS or (bool(editor_name) and low == editor_name.casefold())


def _editor_is_generating(chat_key: str, *uia_args) -> bool:
    if chat_key.startswith("/app/"):
        snapshot = gemini_client_state.get_chat_snapshot(chat_key[5:])
        if snapshot and 0 <= time.time() - snapshot["observedAt"] <= 2.5:
            return snapshot["isGenerating"]
    return uia_is_generating(*uia_args)


def probe_gemini_editor_uia(
    target_hwnd: int,
    *,
    connector_name: str = DEFAULT_MENTION_PREFIX,
) -> EditorProbeSnapshot:
    """Read-only Windows UIA probe for the focused Gemini editor & active chat key."""
    if sys.platform != "win32" or not target_hwnd:
        return EditorProbeSnapshot()
    try:
        user32 = ctypes.windll.user32
        ole32 = ctypes.windll.ole32
        oleaut32 = ctypes.windll.oleaut32
        th_w = wintypes.HWND(int(target_hwnd))
        if not user32.IsWindow(th_w) or not user32.IsWindowVisible(th_w) or user32.IsIconic(th_w):
            return EditorProbeSnapshot()

        fg = int(user32.GetForegroundWindow() or 0)
        fg_root = int(user32.GetAncestor(wintypes.HWND(fg), _GA_ROOT) or 0) if fg else 0
        win_fg = fg == int(target_hwnd) or fg_root == int(target_hwnd)

        target_pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(th_w, ctypes.byref(target_pid))

        VARIANT, _guid, _vt, _release, _bstr_prop = uia_make_helpers(ctypes, wintypes, oleaut32)
        hr_init = ole32.CoInitializeEx(None, 0x0)
        need_uninit = hr_init in (0, 1)
        uia, root, cond, arr, doc_el, focused = (ctypes.c_void_p() for _ in range(6))
        try:
            clsid, iid = _guid(CLSID_CUIAUTOMATION), _guid(IID_IUIAUTOMATION)
            if ole32.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(uia)) != 0 or not uia.value:
                return EditorProbeSnapshot(window_foreground=win_fg)
            root, cond, arr, count_val = uia_find_document_array(ctypes, wintypes, uia, target_hwnd, VARIANT, _vt)
            if not arr.value:
                return EditorProbeSnapshot(window_foreground=win_fg)

            chat_key = ""
            for idx in range(min(count_val, 32)):
                el = ctypes.c_void_p()
                if _vt(arr, 4, ctypes.c_long, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(arr, idx, ctypes.byref(el)) != 0 or not el.value:
                    continue
                url = _bstr_prop(el, UIA_VALUE_PROP)
                if "gemini.google.com" in url.lower():
                    chat_key = normalize_chat_key(url)
                    doc_el = el
                    break
                _release(el)

            editor_found = False
            editor_focused = False
            editor_text = ""
            editor_name = ""
            if win_fg and _vt(uia, 8, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(uia, ctypes.byref(focused)) == 0 and focused.value:
                f_pid = uia_int_prop(ctypes, focused, UIA_PROCESS_ID_PROP, _vt, VARIANT, oleaut32)
                f_ctype = uia_int_prop(ctypes, focused, UIA_CONTROL_TYPE_PROP, _vt, VARIANT, oleaut32)
                if (not target_pid.value or f_pid == int(target_pid.value)) and f_ctype == UIA_EDIT_CONTROL_TYPE:
                    editor_found = True
                    editor_focused = True
                    editor_name = _clean_editor_text(_bstr_prop(focused, UIA_NAME_PROP))
                    editor_text = _bstr_prop(focused, UIA_VALUE_PROP)
                    if not editor_text:
                        editor_text = uia_read_text_pattern(ctypes, focused, _vt, _release, oleaut32)

            cleaned = _clean_editor_text(editor_text)
            editor_blank = _is_placeholder_text(cleaned, editor_name)
            if editor_blank:
                editor_text = ""
            has_mention = text_has_mention(editor_text, connector_name)
            client_snap = gemini_client_state.get_chat_snapshot(chat_key[5:]) if chat_key.startswith("/app/") else None
            is_generating = False
            if win_fg and doc_el.value:
                is_generating = _editor_is_generating(chat_key, ctypes, uia, doc_el, _vt, _release, _bstr_prop)

            return EditorProbeSnapshot(
                chat_key=chat_key,
                editor_found=editor_found,
                editor_focused=editor_focused,
                editor_blank=editor_blank,
                editor_text=editor_text,
                has_mention=has_mention,
                is_generating=is_generating,
                window_foreground=win_fg,
                turn_id=str(client_snap.get("turnId") or "") if client_snap else "",
                dom_turn_seq=client_snap.get("domTurnSeq") if client_snap else None,
                tab_instance_id=str(client_snap.get("tabInstanceId") or "") if client_snap else "",
                submission_seq=int(client_snap.get("submissionSeq") or 0) if client_snap else 0,
            )
        finally:
            for ptr in (focused, doc_el, arr, cond, root, uia):
                _release(ptr)
            if need_uninit:
                try:
                    ole32.CoUninitialize()
                except Exception:
                    pass
    except Exception:
        return EditorProbeSnapshot()


def _is_target_foreground(target_hwnd: int) -> bool:
    if sys.platform != "win32" or not target_hwnd:
        return False
    user32, th_w = ctypes.windll.user32, wintypes.HWND(int(target_hwnd))
    if not user32.IsWindow(th_w) or user32.IsIconic(th_w):
        return False
    fg = int(user32.GetForegroundWindow() or 0)
    return bool(fg and (fg == int(target_hwnd) or int(user32.GetAncestor(wintypes.HWND(fg), _GA_ROOT) or 0) == int(target_hwnd)))


def trigger_manual_mention(
    target_hwnd: int, connector_name: str = DEFAULT_MENTION_PREFIX, *, require_blank: bool = False,
) -> bool:
    """Focus the target Gemini input box (via Shift+Esc if needed), verify focus, and type '@<connector_name> '."""
    if sys.platform != "win32" or not target_hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        th_w = wintypes.HWND(int(target_hwnd))
        if not user32.IsWindow(th_w):
            return False
        if user32.IsIconic(th_w):
            user32.ShowWindow(th_w, _SW_RESTORE)
            time.sleep(0.05)
        if not _is_target_foreground(int(target_hwnd)):
            user32.SetForegroundWindow(th_w)
            time.sleep(0.05)
        if not _is_target_foreground(int(target_hwnd)):
            return False
        pref = sanitize_mention_prefix(connector_name)
        snap = probe_gemini_editor_uia(int(target_hwnd), connector_name=pref)
        if not snap.editor_focused:
            send_shift_escape()
            time.sleep(0.06)
            if not _is_target_foreground(int(target_hwnd)):
                return False
            snap = probe_gemini_editor_uia(int(target_hwnd), connector_name=pref)
        if not (snap.editor_found and snap.editor_focused):
            return False
        if require_blank and (not snap.editor_blank or snap.has_mention):
            return False
        return send_unicode_text(f"@{pref} ")
    except Exception:
        return False


class AutoMentionWatcher:
    """Background daemon polling active Gemini editor and coordinating auto-mention + pill state."""

    def __init__(
        self, *, state_dir: Path | None = None, get_target_hwnd: Callable[[], int] | None = None,
        has_active_calls: Callable[[], bool] | None = None, has_pending_approvals: Callable[[], bool] | None = None,
        on_state_change: Callable[[bool, bool, bool], None] | None = None,
        enabled: bool = True, all_chats: bool = False, prefix: str = DEFAULT_MENTION_PREFIX,
    ) -> None:
        state_path = (Path(state_dir) / AUTO_MENTION_STATE_FILE) if state_dir is not None else None
        self.state = AutoMentionStateMachine(state_path=state_path, enabled=enabled, all_chats=all_chats, prefix=prefix)
        self._get_target_hwnd, self._has_active_calls = get_target_hwnd, has_active_calls
        self._has_pending_approvals, self._on_state_change = has_pending_approvals, on_state_change
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_ui_sig: tuple[bool, bool, bool] | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        if sys.platform != "win32" or "unittest" in sys.modules:
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            stop_ev = threading.Event()
            self._stop = stop_ev
            self._thread = threading.Thread(target=self._loop, args=(stop_ev,), name="AutoMentionWatcher", daemon=True)
            self._thread.start()
        self._notify_ui_state(force=True)

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            th = self._thread
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=1.5)
        with self._lock:
            if self._thread is th and (th is None or not th.is_alive()):
                self._thread = None

    def set_enabled(self, enabled: bool) -> None:
        self.state.set_enabled(enabled)
        self._notify_ui_state(force=True)

    def set_all_chats(self, all_chats: bool) -> None:
        self.state.set_all_chats(all_chats)
        self._notify_ui_state(force=True)

    def set_prefix(self, prefix: str) -> None:
        self.state.set_prefix(prefix)

    def get_ui_state(self) -> tuple[bool, bool, bool]:
        with self.state._lock:
            chat_key = self.state.current_chat_key or "/app"
            return (self.state.is_chat_active(chat_key), self.state.all_chats, self.state.enabled)

    def _notify_ui_state(self, *, force: bool = False) -> None:
        sig = self.get_ui_state()
        if not force and sig == self._last_ui_sig:
            return
        self._last_ui_sig = sig
        try:
            if self._on_state_change is not None:
                self._on_state_change(*sig)
        except Exception:
            pass

    def _resolve_target_hwnd(self) -> int:
        try:
            return int(self._get_target_hwnd() or 0) if self._get_target_hwnd is not None else 0
        except Exception:
            return 0

    def toggle_current_chat(self) -> bool:
        target_hwnd = self._resolve_target_hwnd()
        snap = probe_gemini_editor_uia(target_hwnd, connector_name=self.state.prefix) if target_hwnd else EditorProbeSnapshot()
        chat_key = snap.chat_key or self.state.current_chat_key or "/app"
        now_active = self.state.toggle_chat(chat_key)
        self._notify_ui_state(force=True)
        if now_active and target_hwnd and (not snap.editor_found or (snap.editor_blank and not snap.has_mention)):
            if trigger_manual_mention(target_hwnd, self.state.prefix, require_blank=True):
                self.state.mark_manual_mention(chat_key, snapshot=snap)
        return now_active

    def manual_mention(self) -> bool:
        target_hwnd = self._resolve_target_hwnd()
        if not target_hwnd:
            return False
        snap = probe_gemini_editor_uia(target_hwnd, connector_name=self.state.prefix)
        chat_key = snap.chat_key or self.state.current_chat_key
        ok = trigger_manual_mention(target_hwnd, self.state.prefix)
        if ok:
            self.state.mark_manual_mention(chat_key, snapshot=snap)
        return ok

    def _loop(self, stop_ev: threading.Event) -> None:
        while not stop_ev.is_set():
            interval = 1.0
            try:
                target_hwnd = self._resolve_target_hwnd()
                if target_hwnd:
                    prefix = self.state.prefix
                    snap = probe_gemini_editor_uia(target_hwnd, connector_name=prefix)
                    if snap.window_foreground:
                        interval = 0.35
                    active_calls = bool(self._has_active_calls()) if self._has_active_calls else False
                    pending_approvals = bool(self._has_pending_approvals()) if self._has_pending_approvals else False
                    should_inject = self.state.evaluate(snap, has_active_calls=active_calls, has_pending_approvals=pending_approvals)
                    self._notify_ui_state()
                    if should_inject and (not _is_target_foreground(target_hwnd) or not send_unicode_text(f"@{self.state.prefix} ")):
                        self.state.rollback_failed_inject(snap.chat_key)
            except Exception:
                pass
            stop_ev.wait(interval)
