"""Process-local Gemini client observations. All public reads return detached snapshots."""
from __future__ import annotations

from dataclasses import dataclass
import threading
import time
from typing import Any, Callable, Literal

_SYNC_DEBOUNCE_SECONDS = 1.5
_LOCK = threading.Lock()
_STATES_BY_CHAT: dict[str, dict[str, Any]] = {}
_ACTIVE_CHAT_KEY = ""
_REVISION = 0
_LAST_EPOCH_INT = 0
_SUBSCRIBERS: list[Callable[[dict[str, Any]], None]] = []


@dataclass
class _Turn:
    base: str = ""
    tid: str = ""
    seq: int | None = None
    tab: str = ""
    seq_pending_confirm: bool = False
    pending_since: float | None = None
    has_live_activity: bool = False


@dataclass
class _SyncEdge:
    armed: bool = False
    due: float | None = None

    def observe(self, generating: bool, consent: bool, now: float) -> bool:
        if generating or consent:
            self.armed |= generating
            self.due = None
        elif self.armed:
            if self.due is None:
                self.due = now + _SYNC_DEBOUNCE_SECONDS
            elif now >= self.due:
                self.armed = False
                self.due = None
                return True
        return False


_SYNC_EDGES: dict[str, _SyncEdge] = {}
_TURNS: dict[str, _Turn] = {}


def get_snapshot_revision() -> int:
    with _LOCK:
        return _REVISION


def get_active_snapshot(max_age: float | None = 2.0) -> dict[str, Any] | None:
    with _LOCK:
        snap = _STATES_BY_CHAT.get(_ACTIVE_CHAT_KEY)
        if snap is None or (max_age is not None and time.time() - snap["observedAt"] > max_age):
            return None
        return dict(snap)


def peek_active_snapshot(max_age: float | None = 5.0) -> dict[str, Any] | None:
    return get_active_snapshot(max_age)


def get_chat_snapshot(
    chat_id: str, max_age: float | None = None, *, now: float | None = None,
) -> dict[str, Any] | None:
    with _LOCK:
        snap = _STATES_BY_CHAT.get(str(chat_id or "").strip())
        if snap is None:
            return None
        if max_age is not None:
            ref_now = time.time() if now is None else float(now)
            if ref_now - float(snap["observedAt"]) > max_age:
                return None
        return dict(snap)


def list_chat_snapshots() -> list[dict[str, Any]]:
    with _LOCK:
        return [dict(snap) for cid, snap in _STATES_BY_CHAT.items() if cid]


def subscribe_state_events(callback: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
    """Return a cancellation function. Subscribers run outside the commit lock."""
    with _LOCK:
        _SUBSCRIBERS.append(callback)

    def unsubscribe() -> None:
        with _LOCK:
            if callback in _SUBSCRIBERS:
                _SUBSCRIBERS.remove(callback)

    return unsubscribe


def reset_turn_epoch_state(*, clear_snapshots: bool = False) -> None:
    global _ACTIVE_CHAT_KEY, _REVISION, _LAST_EPOCH_INT
    with _LOCK:
        _TURNS.clear()
        _SYNC_EDGES.clear()
        _LAST_EPOCH_INT = 0
        if clear_snapshots:
            _STATES_BY_CHAT.clear()
            _ACTIVE_CHAT_KEY = ""
        _REVISION += 1


def _next_id(base: str, previous: str) -> str:
    global _LAST_EPOCH_INT
    alphabet = "0123456789abcdefghijklmnopqrstuvwxyz"
    while True:
        _LAST_EPOCH_INT = max(time.time_ns(), _LAST_EPOCH_INT + 1)
        n, suffix = _LAST_EPOCH_INT, ""
        while n:
            n, rem = divmod(n, 36)
            suffix = alphabet[rem] + suffix
        tid = f"{base}@{suffix}"
        if tid != previous:
            return tid


def _clear_pending_confirm(turn: _Turn | None) -> None:
    if turn is not None:
        turn.seq_pending_confirm = False
        turn.pending_since = None


def _start_turn(turn: _Turn, base: str, explicit: str) -> None:
    turn.base = base
    turn.tid = explicit or _next_id(base, turn.tid)
    _clear_pending_confirm(turn)


def _observe_turn(
    turn: _Turn, base: str, explicit: str, seq: int | None, tab: str, *, tick: float | None = None,
) -> bool:
    """Return whether this tab advanced, including turns without tool calls."""
    if tab and turn.tab and tab != turn.tab:
        _clear_pending_confirm(turn)
    elif tab and tab == turn.tab and seq is not None and turn.seq is not None and seq < turn.seq:
        _clear_pending_confirm(turn)
    seq_advanced = bool(tab and tab == turn.tab and seq is not None and turn.seq is not None and seq > turn.seq)
    if seq_advanced and not explicit and base and base == turn.base and turn.seq_pending_confirm:
        turn.seq, turn.tab = seq, tab
        _clear_pending_confirm(turn)
        return False
    advanced = seq_advanced
    if explicit:
        _start_turn(turn, base, explicit)
    elif base and (base != turn.base or not turn.tid or advanced):
        prompt_changed = bool(turn.base and base != turn.base)
        same_stale_seq = bool(
            prompt_changed and not advanced and seq is not None and turn.seq is not None
            and tab and tab == turn.tab and seq == turn.seq
        )
        _start_turn(turn, base, "")
        if prompt_changed and seq is None:
            turn.seq = None
        elif same_stale_seq:
            turn.seq_pending_confirm = True
            turn.pending_since = tick
    # A reload may rewind the sequence. Keep the new baseline across incomplete probes.
    if seq is not None and tab:
        turn.seq, turn.tab = seq, tab
    return advanced


def _phase(cid: str, generating: bool, consent: bool) -> str:
    if consent:
        return "waiting_consent"
    if generating:
        return "generating"
    return "idle" if cid else "unknown"


def publish_observation(
    chat_id: str = "", chat_title: str = "", url: str = "", *,
    turn_id: str = "", turn_prompt: str = "", is_generating: bool = False,
    awaiting_consent: bool = False,
    dom_turn_seq: int | None = None, tab_instance_id: str = "",
    source: Literal["uia", "manual"] = "manual",
    observed_at: float | None = None, expected_revision: int | None = None,
    activate: bool = True, now: float | None = None,
) -> dict[str, Any] | None:
    """Commit one observation, returning None if stale. observed_at is Unix time.

    now overrides the monotonic sync timer for deterministic replay.
    """
    from .gemini_chat_probe import clean_gemini_chat_title, clean_turn_prompt, compute_turn_id, summarize_turn_prompt

    global _ACTIVE_CHAT_KEY, _REVISION
    cid = str(chat_id or "").strip()
    title = clean_gemini_chat_title(chat_title, max_len=80)
    prompt = clean_turn_prompt(turn_prompt)
    explicit = str(turn_id or "").strip()
    seq = dom_turn_seq if type(dom_turn_seq) is int and dom_turn_seq >= 0 else None
    tab = str(tab_instance_id or "").strip()
    generating, consent = bool(is_generating), bool(awaiting_consent)
    with _LOCK:
        if expected_revision is not None and _REVISION != expected_revision:
            return None
        old = _STATES_BY_CHAT.get(cid, {}) if cid else {}
        stamp = time.time() if observed_at is None else float(observed_at)
        if observed_at is not None and old and stamp <= old["observedAt"]:
            return None
        active = _STATES_BY_CHAT.get(_ACTIVE_CHAT_KEY)
        events = []
        if activate and active and _ACTIVE_CHAT_KEY and _ACTIVE_CHAT_KEY != cid:
            prev_turn = _TURNS.get(_ACTIVE_CHAT_KEY)
            prev_edge = _SYNC_EDGES.pop(_ACTIVE_CHAT_KEY, None)
            if (prev_turn and prev_turn.has_live_activity) or (prev_edge and prev_edge.armed):
                events.append(active)
            if prev_turn is not None:
                prev_turn.has_live_activity = False
            _clear_pending_confirm(prev_turn)

        raw_prompt = prompt
        tid = explicit
        ready = False
        if cid:
            turn = _TURNS.setdefault(cid, _Turn())
            tick = time.monotonic() if now is None else float(now)
            if observed_at is not None and now is None:
                tick -= time.time() - stamp
            if (
                turn.seq_pending_confirm
                and turn.pending_since is not None
                and tick - turn.pending_since >= _SYNC_DEBOUNCE_SECONDS
            ):
                _clear_pending_confirm(turn)
            seq_advanced = bool(tab and tab == turn.tab and seq is not None and turn.seq is not None and seq > turn.seq)
            if seq_advanced and not raw_prompt and not explicit:
                prompt = ""
                turn.base = ""
                turn.tid = ""
                _clear_pending_confirm(turn)
                turn.seq, turn.tab = seq, tab
                advanced = True
                tid = ""
            else:
                prompt = raw_prompt or old.get("turnPrompt", "")
                fingerprint = compute_turn_id(cid, prompt)
                base = fingerprint or explicit.partition("@")[0] or turn.base
                advanced = _observe_turn(turn, base, explicit, seq, tab, tick=None if (generating or consent) else tick)
                tid = turn.tid
            prev_seq, old_tid = old.get("domTurnSeq"), str(old.get("turnId") or "")
            turn_changed = bool(old_tid and tid != old_tid)
            turn_progressed = bool(old and (
                advanced or turn_changed or (not tab and prev_seq is not None and seq is not None and seq > prev_seq)
            ))
            if old and old_tid and turn_progressed:
                events.append(old)
            if advanced or turn_changed:
                _SYNC_EDGES.pop(cid, None)
            if generating or consent or turn_progressed:
                turn.has_live_activity = True
            ready = _SYNC_EDGES.setdefault(cid, _SyncEdge()).observe(generating, consent, tick)
            if ready:
                turn.has_live_activity = False
                _clear_pending_confirm(turn)
            elif turn.seq_pending_confirm:
                if generating or consent:
                    turn.pending_since = None
                elif turn.pending_since is None:
                    turn.pending_since = tick
                elif tick - turn.pending_since >= _SYNC_DEBOUNCE_SECONDS:
                    _clear_pending_confirm(turn)
        else:
            prompt = raw_prompt or old.get("turnPrompt", "")
            tid = explicit or compute_turn_id(cid, prompt)

        _REVISION += 1
        snapshot = {
            "chatId": cid, "chatTitle": title or old.get("chatTitle", ""),
            "url": str(url or "").strip() or old.get("url", ""),
            "turnId": tid, "turnPrompt": prompt, "turnTitle": summarize_turn_prompt(prompt),
            "domTurnSeq": seq, "tabInstanceId": tab, "isGenerating": generating,
            "awaitingConsent": consent,
            "phase": _phase(cid, generating, consent),
            "source": source, "observedAt": stamp, "revision": _REVISION,
        }
        _STATES_BY_CHAT[cid] = snapshot
        if activate:
            _ACTIVE_CHAT_KEY = cid
        if ready:
            events.append(snapshot)
        subscribers = tuple(_SUBSCRIBERS) if events else ()

    for event in events:
        for callback in subscribers:
            try:
                callback({"type": "turn_settled", **event})
            except Exception:
                continue
    return dict(snapshot)


def notify_turn_tool_start(
    chat_id: str | None, turn_prompt: str | None = "", *, turn_id: str = "",
) -> str:
    """Bind a tool to the observed turn without changing focus or UIA freshness."""
    from .gemini_chat_probe import clean_turn_prompt, compute_turn_id, summarize_turn_prompt

    global _REVISION
    cid = str(chat_id or "").strip()
    explicit = str(turn_id or "").strip()
    prompt = clean_turn_prompt(turn_prompt)
    base = compute_turn_id(cid, prompt)
    if not cid:
        return explicit or base
    with _LOCK:
        turn = _TURNS.setdefault(cid, _Turn())
        turn.has_live_activity = True
        if explicit:
            if explicit == turn.tid:
                return turn.tid
            _start_turn(turn, base or explicit.partition("@")[0], explicit)
        elif base and (base != turn.base or not turn.tid):
            _start_turn(turn, base, "")
        else:
            return turn.tid
        _SYNC_EDGES.pop(cid, None)
        _REVISION += 1
        snap = _STATES_BY_CHAT.get(cid)
        if snap is not None:
            _STATES_BY_CHAT[cid] = {
                **snap, "turnId": turn.tid, "turnPrompt": prompt,
                "turnTitle": summarize_turn_prompt(prompt), "revision": _REVISION,
            }
        return turn.tid
