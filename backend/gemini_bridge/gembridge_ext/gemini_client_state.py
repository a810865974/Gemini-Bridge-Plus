"""Process-local Gemini client observations with native 16-hex RID tri-state identity."""
from __future__ import annotations

from dataclasses import dataclass, field
import logging
import threading
import time
import uuid
from typing import Any, Callable, Literal

logger = logging.getLogger(__name__)

_SYNC_DEBOUNCE_SECONDS = 1.5
_LOCK = threading.Lock()
_STATES_BY_CHAT: dict[str, dict[str, Any]] = {}
_ACTIVE_CHAT_KEY = ""
_REVISION = 0
_SUBSCRIBERS: list[Callable[[dict[str, Any]], None]] = []

IdentityStatus = Literal["confirmed", "pending", "unknown"]
_UNKNOWN_CARD_IDLE_SECONDS = 600.0


@dataclass
class _Turn:
    card_id: str = ""
    card_prompt: str = ""
    card_rids: set[str] = field(default_factory=set)
    past_rids: dict[str, str] = field(default_factory=dict)
    card_claimed: bool = False
    card_last_active_at: float = 0.0
    card_seq: int | None = None
    card_tab: str = ""
    tid: str = ""
    identity_status: str = "unknown"
    seq: int | None = None
    tab: str = ""
    submission_seq: int = 0
    submission_confirmed: bool = False
    has_live_activity: bool = False
    pending_saw_generating: bool = False
    settled_rids: set[str] = field(default_factory=set)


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
    global _ACTIVE_CHAT_KEY, _REVISION
    with _LOCK:
        _TURNS.clear()
        _SYNC_EDGES.clear()
        if clear_snapshots:
            _STATES_BY_CHAT.clear()
            _ACTIVE_CHAT_KEY = ""
        else:
            for cid, snap in list(_STATES_BY_CHAT.items()):
                _STATES_BY_CHAT[cid] = {**snap, "sceneHints": ()}
        _REVISION += 1


def _phase(cid: str, generating: bool, consent: bool) -> str:
    if consent:
        return "waiting_consent"
    if generating:
        return "generating"
    return "idle" if cid else "unknown"


def _rotate_card(turn: _Turn, *, now_ts: float = 0.0) -> str:
    turn.past_rids.update(dict.fromkeys(turn.card_rids, turn.card_id))
    turn.card_rids.clear()
    turn.card_claimed = False
    turn.card_prompt = ""
    turn.card_id = "ops_" + uuid.uuid4().hex
    turn.card_last_active_at = now_ts
    return turn.card_id


def _observe_card(
    turn: _Turn, status: str, rid: str, prompt: str, seq: int | None, tab: str, *, now_ts: float = 0.0,
) -> str:
    """Called under _LOCK. A pending submission owns its first RID, even after a DOM redraw."""
    from .gemini_chat_probe import permission_choice

    if not turn.card_id:
        turn.card_id = "ops_" + uuid.uuid4().hex
    changed = bool(prompt and turn.card_prompt and prompt != turn.card_prompt)
    if status == "unknown":
        if changed and (turn.card_rids or turn.card_claimed) and not permission_choice(prompt):
            _rotate_card(turn, now_ts=now_ts)
            turn.card_prompt = prompt
        return turn.card_id
    if rid in turn.past_rids:
        return turn.card_id
    if prompt and permission_choice(prompt):
        if rid:
            turn.card_rids.add(rid)
        if seq is not None:
            turn.card_seq, turn.card_tab = seq, tab
        return turn.card_id
    comparable = tab == turn.card_tab and seq is not None and turn.card_seq is not None
    advanced = comparable and seq > turn.card_seq
    fresh = bool(rid and rid not in turn.card_rids)
    if comparable and seq < turn.card_seq:
        return turn.card_id
    # Re-observing an existing RID never rolls the execution back or forks it.
    # A replacement RID at an unchanged DOM position is another response to this submission.
    boundary = (status == "pending" and (advanced or changed)) or (
        fresh and (advanced or changed or not comparable)
    )
    if boundary and (turn.card_rids or (status == "pending" and turn.card_claimed and turn.card_prompt)):
        _rotate_card(turn, now_ts=now_ts)
    if rid:
        turn.card_rids.add(rid)
    if prompt:
        turn.card_prompt = prompt
    if seq is not None:
        turn.card_seq, turn.card_tab = seq, tab
    return turn.card_id


def execution_card(
    chat_id: str, rid: str = "", *, preferred: str = "", captured: str = "",
    now: float | None = None, unknown_fallback: bool = False,
) -> str:
    """Claim one owner under the observation lock, restoring persisted RID mappings on cold start."""
    if not chat_id:
        return ""
    with _LOCK:
        turn = _TURNS.setdefault(chat_id, _Turn())
        ref_now = time.time() if now is None else float(now)
        if captured and turn.card_id and captured != turn.card_id:
            return preferred or captured
        if rid in turn.past_rids:
            return turn.past_rids[rid]
        if unknown_fallback and not rid and not preferred and turn.card_id:
            settled = bool(turn.card_rids) and turn.card_rids.issubset(turn.settled_rids) and not turn.has_live_activity
            idle = (
                turn.card_claimed and turn.card_last_active_at > 0
                and ref_now - turn.card_last_active_at > _UNKNOWN_CARD_IDLE_SECONDS
            )
            if settled or idle:
                _rotate_card(turn, now_ts=ref_now)
                turn.card_claimed = True
                snap = _STATES_BY_CHAT.get(chat_id)
                if snap is not None:
                    snap = {**snap, "cardId": turn.card_id, "sceneHints": ()}
                    if snap.get("identityStatus") == "unknown":
                        snap.update(turnPrompt="", turnTitle="")
                    _STATES_BY_CHAT[chat_id] = snap
                return turn.card_id
        if rid and rid not in turn.card_rids and (turn.card_rids or turn.identity_status == "pending"):
            # Explicit out-of-band calls must not replace an observed submission.
            if chat_id in _STATES_BY_CHAT:
                return preferred or "ops_" + uuid.uuid5(uuid.NAMESPACE_URL, f"{chat_id}/{rid}").hex
            _observe_card(turn, "confirmed", rid, "", None, "", now_ts=ref_now)
        if not turn.card_claimed and (preferred or captured):
            turn.card_id = preferred or captured
            snap = _STATES_BY_CHAT.get(chat_id)
            if snap and snap.get("cardId") != turn.card_id:
                _STATES_BY_CHAT[chat_id] = {**snap, "cardId": turn.card_id}
        turn.card_last_active_at = ref_now
        turn.card_claimed = True
        return _observe_card(turn, "confirmed" if rid else "unknown", rid, "", None, "", now_ts=ref_now)


def _resolve_obs_status(
    status_in: str,
    explicit: str,
    seq_advanced: bool,
    turn: _Turn,
    old_status: str,
    raw_prompt: str,
    seq: int | None,
    *,
    generating: bool = False,
    consent: bool = False,
) -> tuple[str, str]:
    if status_in == "confirmed":
        return ("confirmed", explicit) if explicit else ("unknown", "")
    if status_in == "pending":
        return ("pending", "")
    if status_in == "unknown":
        return ("unknown", "")
    if explicit:
        return ("confirmed", explicit)
    if seq_advanced:
        return ("pending", "")
    if old_status == "unknown":
        return ("unknown", "")
    if turn.identity_status in ("confirmed", "pending"):
        return ("inherit", turn.tid)
    if (generating or consent) and (raw_prompt or seq is not None):
        return ("pending", "")
    return ("unknown", "")


def _apply_confirmed_observation(
    cid: str,
    turn: _Turn,
    old: dict[str, Any],
    explicit: str,
    raw_prompt: str,
    seq: int | None,
    tab: str,
    generating: bool,
    consent: bool,
    tick: float,
    seq_advanced: bool,
    unqualified_seq_advanced: bool,
) -> tuple[str, str, str, int | None, str, list[tuple[str, dict[str, Any]]], bool, bool, bool]:
    pre_events: list[tuple[str, dict[str, Any]]] = []
    if turn.identity_status == "confirmed" and explicit == turn.tid:
        # Same confirmed RID: update display prompt/seq only, never split or re-emit.
        prompt = raw_prompt or str(old.get("turnPrompt") or "")
        if seq is not None:
            turn.seq = seq
        if tab:
            turn.tab = tab
        if generating:
            turn.settled_rids.discard(turn.tid)
        if generating or consent:
            turn.has_live_activity = True
        ready = _SYNC_EDGES.setdefault(cid, _SyncEdge()).observe(generating, consent, tick)
        if ready:
            turn.has_live_activity = False
            if turn.tid in turn.settled_rids:
                ready = False
            else:
                turn.settled_rids.add(turn.tid)
        return turn.tid, "confirmed", prompt, turn.seq, turn.tab, pre_events, False, False, ready

    emit_sub = False
    carry_armed = False
    if turn.identity_status == "pending" and not turn.tid:
        if seq_advanced or unqualified_seq_advanced:
            turn.submission_seq += 1
            emit_sub = True
        else:
            carry_armed = turn.pending_saw_generating
        prompt = raw_prompt or str(old.get("turnPrompt") or "")
        turn.has_live_activity = bool(generating or consent or turn.submission_seq > 0)
    elif turn.tid and explicit != turn.tid:
        if old and turn.tid not in turn.settled_rids:
            turn.settled_rids.add(turn.tid)
            pre_events.append(("turn_settled", old))
        if seq_advanced or unqualified_seq_advanced or (turn.seq is None or seq is None):
            turn.submission_seq += 1
            emit_sub = True
        prompt = raw_prompt
        turn.has_live_activity = True
    else:
        # Cold-start confirmed turn.
        prompt = raw_prompt
        turn.has_live_activity = bool(generating or consent)

    turn.tid = explicit
    turn.identity_status = "confirmed"
    turn.submission_confirmed = True
    turn.pending_saw_generating = False
    if generating:
        turn.settled_rids.discard(explicit)
    if seq is not None:
        turn.seq = seq
    if tab:
        turn.tab = tab
    edge = _SyncEdge(armed=carry_armed)
    _SYNC_EDGES[cid] = edge
    ready = edge.observe(generating, consent, tick)
    if ready:
        turn.has_live_activity = False
        if turn.tid in turn.settled_rids:
            ready = False
        else:
            turn.settled_rids.add(turn.tid)
    return turn.tid, "confirmed", prompt, turn.seq, turn.tab, pre_events, emit_sub, True, ready


def _apply_chat_observation(
    cid: str,
    turn: _Turn,
    old: dict[str, Any],
    obs_status: str,
    explicit: str,
    raw_prompt: str,
    seq: int | None,
    tab: str,
    generating: bool,
    consent: bool,
    tick: float,
) -> tuple[str, str, str, int | None, str, list[tuple[str, dict[str, Any]]], bool, bool, bool]:
    pre_events: list[tuple[str, dict[str, Any]]] = []
    same_tab = bool(tab and turn.tab and tab == turn.tab)
    seq_advanced = bool(same_tab and seq is not None and turn.seq is not None and seq > turn.seq)
    unqualified_seq_advanced = bool(
        not tab and not turn.tab and seq is not None and turn.seq is not None and seq > turn.seq
    )

    if obs_status == "pending" and turn.identity_status == "confirmed" and turn.tid:
        # Native RID confidence only. Execution ownership was already resolved independently.
        has_new_sub_evidence = bool(
            seq_advanced or unqualified_seq_advanced or (turn.seq is None and seq is not None)
        )
        if not has_new_sub_evidence:
            old_prompt = str(old.get("turnPrompt") or "")
            if (same_tab and seq is not None and seq == turn.seq and turn.has_live_activity
                    and old.get("identityStatus") == "confirmed"
                    and not (raw_prompt and old_prompt and raw_prompt != old_prompt)):
                return turn.tid, "confirmed", (old_prompt or raw_prompt), turn.seq, turn.tab, pre_events, False, False, False
            if old.get("cardId") == turn.card_id:
                obs_status = "unknown"

    if obs_status == "unknown":
        # Preserve historical metadata, mark identityStatus="unknown", never split or settle.
        tid = str(old.get("turnId") or "")
        prompt = str(old.get("turnPrompt") or "") or raw_prompt
        resolved_seq = old.get("domTurnSeq") if old else seq
        resolved_tab = str(old.get("tabInstanceId") or "") or tab
        return tid, "unknown", prompt, resolved_seq, resolved_tab, pre_events, False, False, False

    if obs_status == "inherit":
        tid = turn.tid
        resolved_status = turn.identity_status
        prompt = raw_prompt or str(old.get("turnPrompt") or "")
        if seq is not None:
            turn.seq = seq
        if tab:
            turn.tab = tab
        emit_sub = False
        if resolved_status == "pending" and turn.submission_seq == 0 and (generating or consent):
            turn.submission_seq += 1
            turn.submission_confirmed = False
            emit_sub = True
        if resolved_status == "pending" and generating:
            turn.pending_saw_generating = True
        if resolved_status == "confirmed" and tid and generating:
            turn.settled_rids.discard(tid)
        if generating or consent:
            turn.has_live_activity = True
        ready = False
        if resolved_status == "confirmed" and tid:
            ready = _SYNC_EDGES.setdefault(cid, _SyncEdge()).observe(generating, consent, tick)
            if ready:
                turn.has_live_activity = False
                if tid in turn.settled_rids:
                    ready = False
                else:
                    turn.settled_rids.add(tid)
        return tid, resolved_status, prompt, turn.seq, turn.tab, pre_events, emit_sub, False, ready

    if obs_status == "pending":
        was_confirmed = bool(turn.identity_status == "confirmed" and turn.tid)
        cold_active = bool(turn.submission_seq == 0 and (generating or consent))
        is_new_sub = bool(seq_advanced or unqualified_seq_advanced or was_confirmed or cold_active)
        if is_new_sub:
            if old and turn.tid and turn.tid not in turn.settled_rids:
                turn.settled_rids.add(turn.tid)
                pre_events.append(("turn_settled", old))
            _SYNC_EDGES.pop(cid, None)
            turn.tid = ""
            turn.identity_status = "pending"
            turn.submission_seq += 1
            turn.submission_confirmed = False
            turn.has_live_activity = True
            turn.pending_saw_generating = bool(generating)
            prompt = raw_prompt
            emit_sub = True
        else:
            turn.tid = ""
            turn.identity_status = "pending"
            if generating:
                turn.pending_saw_generating = True
            if generating or consent:
                turn.has_live_activity = True
            prompt = raw_prompt or str(old.get("turnPrompt") or "")
            emit_sub = False
        if seq is not None:
            turn.seq = seq
        if tab:
            turn.tab = tab
        return "", "pending", prompt, turn.seq, turn.tab, pre_events, emit_sub, False, False

    return _apply_confirmed_observation(
        cid, turn, old, explicit, raw_prompt, seq, tab, generating, consent, tick,
        seq_advanced, unqualified_seq_advanced,
    )


def _settle_switched_active_chat(
    cid: str, activate: bool, events: list[tuple[str, dict[str, Any]]],
) -> None:
    """Settle prior active chat and clear its sceneHints when switching chats."""
    active = _STATES_BY_CHAT.get(_ACTIVE_CHAT_KEY)
    if not (activate and active and _ACTIVE_CHAT_KEY and _ACTIVE_CHAT_KEY != cid):
        return
    prev_turn = _TURNS.get(_ACTIVE_CHAT_KEY)
    prev_edge = _SYNC_EDGES.pop(_ACTIVE_CHAT_KEY, None)
    active_tid = str(active.get("turnId") or "")
    if (
        active_tid
        and (prev_turn is None or active_tid not in prev_turn.settled_rids)
        and ((prev_turn and prev_turn.has_live_activity) or (prev_edge and prev_edge.armed))
    ):
        if prev_turn is not None:
            prev_turn.settled_rids.add(active_tid)
        events.append(("turn_settled", active))
    if prev_turn is not None:
        prev_turn.has_live_activity = False
    _STATES_BY_CHAT[_ACTIVE_CHAT_KEY] = {**active, "sceneHints": ()}


def _resolve_scene_hints(
    *,
    resolved_status: str,
    ready: bool,
    scene_hints: tuple[str, ...] | list[str] | None,
    turn_prompt: str,
    raw_prompt: str,
    source: str,
    same_turn: bool,
    old: dict[str, Any],
) -> tuple[str, ...]:
    """Resolve turn sceneHints with strict None-vs-() semantics and zero stale leakage."""
    from .gemini_chat_probe import permission_choice
    from .multi_engine.scene_prompts import match_turn_scenes

    if resolved_status != "confirmed" or ready:
        return ()
    if scene_hints is not None:
        return tuple(sorted({str(h).strip() for h in scene_hints if str(h).strip()}))
    raw_text = str(turn_prompt or "").strip()
    is_perm = bool(raw_prompt and permission_choice(raw_prompt))
    if source != "uia" and raw_text and not is_perm:
        return match_turn_scenes(raw_text)
    if same_turn and (not raw_prompt or is_perm):
        prev = old.get("sceneHints")
        return tuple(prev) if isinstance(prev, (tuple, list)) else ()
    return ()


def publish_observation(
    chat_id: str = "", chat_title: str = "", url: str = "", *,
    turn_id: str = "", turn_prompt: str = "", is_generating: bool = False,
    awaiting_consent: bool = False,
    dom_turn_seq: int | None = None, tab_instance_id: str = "",
    identity_status: str = "",
    scene_hints: tuple[str, ...] | list[str] | None = None,
    source: Literal["uia", "manual"] = "manual",
    observed_at: float | None = None, expected_revision: int | None = None,
    activate: bool = True, now: float | None = None,
) -> dict[str, Any] | None:
    """Commit one observation, returning None if stale. observed_at is Unix time.

    now overrides the monotonic sync timer for deterministic replay.
    """
    from .gemini_chat_probe import clean_gemini_chat_title, clean_turn_prompt, summarize_turn_prompt

    global _ACTIVE_CHAT_KEY, _REVISION
    cid = str(chat_id or "").strip()
    title = clean_gemini_chat_title(chat_title, max_len=80)
    raw_prompt = clean_turn_prompt(turn_prompt)
    explicit = str(turn_id or "").strip()
    status_in = str(identity_status or "").strip().lower()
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

        events: list[tuple[str, dict[str, Any]]] = []
        _settle_switched_active_chat(cid, activate, events)

        emit_sub = emit_confirmed = ready = same_turn = False
        sub_seq = 0
        if cid:
            turn = _TURNS.setdefault(cid, _Turn())
            prev_tid, prev_status = turn.tid, turn.identity_status
            tick = time.monotonic() if now is None else float(now)
            if observed_at is not None and now is None:
                tick -= time.time() - stamp
            same_tab = bool(tab and turn.tab and tab == turn.tab)
            seq_advanced = bool(same_tab and seq is not None and turn.seq is not None and seq > turn.seq)
            obs_status, resolved_explicit = _resolve_obs_status(
                status_in, explicit, seq_advanced, turn, str(old.get("identityStatus") or ""), raw_prompt, seq,
                generating=generating, consent=consent,
            )
            if resolved_explicit in turn.past_rids or (
                tab == turn.card_tab and seq is not None and turn.card_seq is not None and seq < turn.card_seq
            ):
                obs_status, resolved_explicit = "unknown", ""
            card_id = _observe_card(turn, obs_status, resolved_explicit, raw_prompt, seq, tab, now_ts=stamp)
            if generating or consent:
                turn.card_last_active_at = stamp
            (
                tid, resolved_status, prompt, resolved_seq, resolved_tab,
                pre_events, emit_sub, emit_confirmed, ready,
            ) = _apply_chat_observation(
                cid, turn, old, obs_status, resolved_explicit, raw_prompt,
                seq, tab, generating, consent, tick,
            )
            events.extend(pre_events)
            sub_seq = turn.submission_seq
            same_turn = bool(
                resolved_status == "confirmed"
                and prev_status == "confirmed"
                and prev_tid
                and tid == prev_tid
                and not emit_sub
                and not emit_confirmed
            )
        else:
            tid = explicit
            resolved_status = "confirmed" if explicit else "unknown"
            prompt = raw_prompt or str(old.get("turnPrompt") or "")
            resolved_seq = seq
            resolved_tab = tab

        resolved_hints = _resolve_scene_hints(
            resolved_status=resolved_status,
            ready=ready,
            scene_hints=scene_hints,
            turn_prompt=turn_prompt,
            raw_prompt=raw_prompt,
            source=source,
            same_turn=same_turn,
            old=old,
        )
        _REVISION += 1
        snapshot = {
            "chatId": cid,
            "cardId": card_id if cid else "",
            "chatTitle": title or old.get("chatTitle", ""),
            "url": str(url or "").strip() or old.get("url", ""),
            "turnId": tid,
            "identityStatus": resolved_status,
            "submissionSeq": sub_seq,
            "turnPrompt": prompt,
            "turnTitle": summarize_turn_prompt(prompt),
            "sceneHints": resolved_hints,
            "domTurnSeq": resolved_seq,
            "tabInstanceId": resolved_tab,
            "isGenerating": generating,
            "awaitingConsent": consent,
            "phase": _phase(cid, generating, consent),
            "source": source,
            "observedAt": stamp,
            "revision": _REVISION,
        }
        _STATES_BY_CHAT[cid] = snapshot
        if activate:
            _ACTIVE_CHAT_KEY = cid
        if emit_sub:
            events.append(("submission_started", snapshot))
        if emit_confirmed and tid:
            events.append(("turn_confirmed", snapshot))
        if ready and tid:
            events.append(("turn_settled", snapshot))
        subscribers = tuple(_SUBSCRIBERS) if events else ()

    for event_type, payload in events:
        for callback in subscribers:
            try:
                callback({"type": event_type, **payload})
            except Exception as exc:
                logger.debug("state event subscriber failed (%s): %s", event_type, exc)
    return dict(snapshot)


def notify_turn_tool_start(
    chat_id: str | None, turn_prompt: str | None = "", *, turn_id: str = "",
) -> str:
    """Return confirmed native RID for a tool call, or '' while pending (never hashes prompt)."""
    from .gemini_chat_probe import clean_turn_prompt, summarize_turn_prompt

    global _REVISION
    cid = str(chat_id or "").strip()
    explicit = str(turn_id or "").strip()
    prompt = clean_turn_prompt(turn_prompt)
    if not cid:
        return explicit
    with _LOCK:
        turn = _TURNS.setdefault(cid, _Turn())
        turn.has_live_activity = True
        snap = _STATES_BY_CHAT.get(cid)
        if explicit:
            if explicit in turn.past_rids:
                return explicit
            if not turn.card_id:
                _observe_card(turn, "confirmed", explicit, prompt, None, "")
            if explicit == turn.tid and turn.identity_status == "confirmed":
                if snap is None or snap.get("identityStatus") == "confirmed":
                    return turn.tid
            changed_tid = explicit != turn.tid
            turn.tid = explicit
            turn.identity_status = "confirmed"
            turn.submission_confirmed = True
            turn.pending_saw_generating = False
            _SYNC_EDGES.pop(cid, None)
            _REVISION += 1
            if snap is not None:
                next_prompt = prompt or str(snap.get("turnPrompt") or "")
                _STATES_BY_CHAT[cid] = {
                    **snap,
                    "turnId": turn.tid,
                    "identityStatus": "confirmed",
                    "turnPrompt": next_prompt,
                    "turnTitle": summarize_turn_prompt(next_prompt),
                    "sceneHints": () if changed_tid else tuple(snap.get("sceneHints") or ()),
                    "revision": _REVISION,
                }
            return turn.tid
        if (
            turn.identity_status == "confirmed"
            and turn.tid
            and (snap is None or snap.get("identityStatus") == "confirmed")
        ):
            return turn.tid
        return ""
