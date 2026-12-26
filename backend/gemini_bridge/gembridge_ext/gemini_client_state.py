"""Process-local Gemini client observations. All public reads return detached snapshots."""
from __future__ import annotations

from dataclasses import dataclass, field
import threading
import time
from typing import Any, Callable, Literal

TURN_IDLE_SETTLE_SECONDS = 4.0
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
    settled: bool = False
    idle_since: float | None = None
    live: bool = False
    last_settled_turn_id: str = ""
    seen: dict[str, str] = field(default_factory=dict)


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


def get_chat_snapshot(chat_id: str) -> dict[str, Any] | None:
    with _LOCK:
        snap = _STATES_BY_CHAT.get(str(chat_id or "").strip())
        return dict(snap) if snap else None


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


def _start_turn(turn: _Turn, base: str, explicit: str, live: bool) -> None:
    previous = turn.seen.get(base) or ""
    turn.base = base
    turn.tid = explicit or _next_id(base, previous)
    turn.seen[base] = turn.tid
    if len(turn.seen) > 128:
        turn.seen.pop(next(iter(turn.seen)))
    turn.settled = False
    turn.idle_since = None
    turn.seq = None
    turn.tab = ""
    turn.live = live


def _advance_turn(
    turn: _Turn, base: str, explicit: str, *, generating: bool, settled: bool,
    consent: bool, busy: bool, seq: int | None, tab: str, now: float,
) -> bool:
    """Return whether this observation commits the first settlement of a live turn."""
    comparable = bool(tab and tab == turn.tab and seq is not None and turn.seq is not None)
    unchanged = comparable and seq == turn.seq
    if explicit:
        changed = explicit != turn.tid
    else:
        changed = (
            base != turn.base or not turn.tid
            or (comparable and seq > turn.seq and not busy)
            or (generating and turn.settled and not unchanged)
        )
    if changed:
        # A historical first page can acquire its settled label on a later poll.
        _start_turn(turn, base, explicit, live=bool(turn.tid))
        turn.seq, turn.tab = seq, tab
        unchanged = False
    elif seq is not None:
        turn.seq, turn.tab = seq, tab or turn.tab

    if generating or consent or busy:
        turn.live = True
        turn.idle_since = None
        turn.settled = False
    elif settled:
        turn.settled = True
    elif unchanged:
        turn.idle_since = None
    elif turn.idle_since is None:
        turn.idle_since = now
    elif now - turn.idle_since >= TURN_IDLE_SETTLE_SECONDS:
        turn.settled = True

    if not turn.settled or not turn.live or turn.last_settled_turn_id == turn.tid:
        return False
    turn.last_settled_turn_id = turn.tid
    return True


def _phase(cid: str, generating: bool, consent: bool, settled: bool) -> str:
    if consent:
        return "waiting_consent"
    if generating:
        return "generating"
    if settled:
        return "settled"
    return "idle" if cid else "unknown"


def publish_observation(
    chat_id: str = "", chat_title: str = "", url: str = "", *,
    turn_id: str = "", turn_prompt: str = "", is_generating: bool = False,
    reply_settled: bool = False, awaiting_consent: bool = False,
    dom_turn_seq: int | None = None, tab_instance_id: str = "",
    source: Literal["uia", "extension", "manual"] = "manual",
    observed_at: float | None = None, expected_revision: int | None = None,
    activate: bool = True, busy: bool = False, now: float | None = None,
) -> dict[str, Any] | None:
    """Commit one observation, returning None if stale. observed_at is Unix time.

    now overrides the monotonic idle timer for deterministic replay.
    """
    from .gemini_chat_probe import clean_gemini_chat_title, clean_turn_prompt, compute_turn_id, summarize_turn_prompt

    global _ACTIVE_CHAT_KEY, _REVISION
    cid = str(chat_id or "").strip()
    title = clean_gemini_chat_title(chat_title, max_len=80)
    prompt = clean_turn_prompt(turn_prompt)
    explicit = str(turn_id or "").strip()
    seq = dom_turn_seq if type(dom_turn_seq) is int and dom_turn_seq >= 0 else None
    tab = str(tab_instance_id or "").strip()
    generating, settled, consent = bool(is_generating), bool(reply_settled), bool(awaiting_consent)
    with _LOCK:
        if expected_revision is not None and _REVISION != expected_revision:
            return None
        old = _STATES_BY_CHAT.get(cid, {}) if cid else {}
        stamp = time.time() if observed_at is None else float(observed_at)
        if observed_at is not None and old and stamp <= old["observedAt"]:
            return None
        active = _STATES_BY_CHAT.get(_ACTIVE_CHAT_KEY)
        if source == "extension" and active and active["observedAt"] > stamp:
            activate = False
        prompt = prompt or old.get("turnPrompt", "")
        base = compute_turn_id(cid, prompt) or explicit
        if not base and cid in _TURNS:
            # An explicit turn can precede a status-only sample with no visible prompt.
            base = _TURNS[cid].base
        tid = explicit or base
        effective_settled = settled and not (busy or generating or consent)
        notify = False
        if cid and base:
            turn = _TURNS.get(cid)
            if turn is None:
                turn = _TURNS[cid] = _Turn()
            tick = time.monotonic() if now is None else float(now)
            if observed_at is not None and now is None:
                tick -= time.time() - stamp
            notify = _advance_turn(
                turn, base, explicit, generating=generating, settled=settled, consent=consent,
                busy=busy, seq=seq, tab=tab, now=tick,
            )
            tid, effective_settled = turn.tid, turn.settled

        _REVISION += 1
        snapshot = {
            "chatId": cid, "chatTitle": title or old.get("chatTitle", ""),
            "url": str(url or "").strip() or old.get("url", ""),
            "turnId": tid, "turnPrompt": prompt, "turnTitle": summarize_turn_prompt(prompt),
            "domTurnSeq": seq, "tabInstanceId": tab, "isGenerating": generating,
            "replySettled": effective_settled, "awaitingConsent": consent,
            "phase": _phase(cid, generating, consent, effective_settled),
            "source": source, "observedAt": stamp, "revision": _REVISION,
        }
        _STATES_BY_CHAT[cid] = snapshot
        if activate:
            _ACTIVE_CHAT_KEY = cid
        subscribers = tuple(_SUBSCRIBERS) if notify else ()

    for callback in subscribers:
        try:
            callback({"type": "turn_settled", **snapshot})
        except Exception:
            continue
    return dict(snapshot)


def notify_turn_tool_start(
    chat_id: str | None, turn_prompt: str | None = "", *, turn_id: str = "", busy: bool = False,
) -> str:
    """Advance a settled epoch without refreshing the UI observation or changing focus."""
    from .gemini_chat_probe import compute_turn_id

    global _REVISION
    cid = str(chat_id or "").strip()
    explicit = str(turn_id or "").strip()
    base = compute_turn_id(cid, turn_prompt) or (explicit.partition("@")[0] if explicit else "")
    if not cid:
        return explicit or base
    with _LOCK:
        turn = _TURNS.get(cid)
        if turn is None:
            if not (explicit or base):
                return ""
            turn = _TURNS.setdefault(cid, _Turn())
            _start_turn(turn, base, explicit, live=True)
        elif base and turn.base != base:
            _start_turn(turn, base, explicit, live=True)
        elif turn.settled and not busy and turn.base:
            _start_turn(turn, turn.base, "", live=True)
        turn.live = True
        turn.settled = False
        turn.idle_since = None
        snap = _STATES_BY_CHAT.get(cid)
        if snap is not None:
            _REVISION += 1
            _STATES_BY_CHAT[cid] = {
                **snap, "turnId": turn.tid, "replySettled": False, "revision": _REVISION,
                "phase": _phase(cid, snap["isGenerating"], snap["awaitingConsent"], False),
            }
        return turn.tid
