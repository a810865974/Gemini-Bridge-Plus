"""Wake a directory worker for durable card jobs and share CDP work per chat."""
from __future__ import annotations

import asyncio
from contextlib import closing
import logging
from pathlib import Path
import sqlite3
import threading
import time

from . import chat_sync_store as store, gemini_client_state

logger = logging.getLogger(__name__)
_LOCK = threading.Lock()
_WORKERS: dict[Path, threading.Event] = {}


def _target(base, cid, card, turn):
    """Use the same first activity sequence as the HUD, including repeated prompts."""
    ctrl = base / "control.sqlite3"
    if cid and ctrl.is_file() and (not card or card.startswith("ops_")):
        with closing(sqlite3.connect(f"{ctrl.as_uri()}?mode=ro", uri=True, timeout=1.0)) as conn:
            row = conn.execute("""
                SELECT 'ops_' || MIN(seq) AS card, turn_id FROM activity
                WHERE chat_id=? AND turn_id!='' AND (?='' OR turn_id=?)
                GROUP BY turn_id HAVING (?='' OR 'ops_' || MIN(seq)=?)
                ORDER BY MIN(seq) DESC LIMIT 1
            """, (cid, turn, turn, card, card)).fetchone()
            if row:
                return row
    if not card and turn:
        # Preserve ordinary settled chat turns even without a tool activity.
        card = f"turn:{turn}"
    return card, turn


def _wait_reason(row):
    snap = gemini_client_state.get_chat_snapshot(row["chat_id"])
    if not snap or not row["target_turn_id"] or snap.get("turnId") != row["target_turn_id"]:
        return ""
    if snap.get("awaitingConsent"):
        return "awaiting_consent"
    return "generating" if snap.get("isGenerating") else ""


def _collect(base, batch):
    from . import host_chat_sync

    first = batch[0]
    hook = host_chat_sync._HOST_CHAT_SYNC_HOOK
    if hook is not None:
        return hook(base, first["card_id"])
    cid = first["chat_id"]
    snap = gemini_client_state.get_chat_snapshot(cid) or {}
    # Never use a requested card as the fallback group of an unrelated DOM turn.
    return asyncio.run(host_chat_sync.sync_host_chat_once(
        base, chat_id=cid, chat_title=first["chat_title"] or snap.get("chatTitle", ""),
        targeted=any(job["manual"] or job.get("targeted") for job in batch), jobs=batch,
    ))


def run_due_once(state_dir: Path, *, now=None) -> int:
    """Claim one batch. No SQLite transaction spans browser or hook calls."""
    base = Path(state_dir).resolve()
    batch = store.claim_batch(base, time.time() if now is None else now, _wait_reason)
    if not batch:
        return 0
    reason = ""
    attachments = {}
    try:
        result = _collect(base, batch)
        if isinstance(result, dict):
            attachments = result.get("attachments", {})
        if isinstance(result, dict) and result.get("ok") is False:
            reason = str(result.get("reason") or "collection_failed")
    except Exception as exc:
        reason = type(exc).__name__
    for job in batch:
        store.finish_attempt(base, job, reason=reason, now=now, missing=attachments.get(job["card_id"]))
    return len(batch)


def _worker(base: Path, wake: threading.Event) -> None:
    from .host_chat_sync import _is_host_chat_sync_enabled

    try:
        # Give a burst of card requests one shared initial collection.
        wake.wait(0.05)
        while True:
            wake.clear()
            try:
                due = store.next_due(base)
                if due is None or not _is_host_chat_sync_enabled(base)[0]:
                    with _LOCK:
                        if wake.is_set():
                            continue
                        _WORKERS.pop(base, None)
                    return
                delay = due - time.time()
                if delay > 0:
                    wake.wait(delay)
                else:
                    run_due_once(base)
            except sqlite3.Error as exc:
                logger.debug("chat queue unavailable: %s", type(exc).__name__)
                wake.wait(2.0)
    finally:
        with _LOCK:
            if _WORKERS.get(base) is wake:
                del _WORKERS[base]


def _wake(base: Path) -> bool:
    with _LOCK:
        if base in _WORKERS:
            _WORKERS[base].set()
            return False
        wake = _WORKERS[base] = threading.Event()
        try:
            threading.Thread(target=_worker, args=(base, wake), name="host-chat-sync", daemon=True).start()
        except Exception:
            del _WORKERS[base]
            raise
        return True


def resume_pending(state_dir: Path) -> None:
    """Recover a previous process's queue, including leases that expire later."""
    base = Path(state_dir).resolve()
    with _LOCK:
        if base in _WORKERS:
            return
    if store.next_due(base) is not None:
        from .host_chat_sync import _is_host_chat_sync_enabled

        if _is_host_chat_sync_enabled(base)[0]:
            _wake(base)


def enqueue_card_sync(
    state_dir: Path, *, chat_id: str, card_id: str = "", target_turn_id: str = "",
    manual: bool = False, delay_sec: float = 0.0, settled: bool = False, chat_title: str = "",
) -> bool:
    """Persist before signaling. The return value reports a newly started worker."""
    from .host_chat_sync import _is_host_chat_sync_enabled

    base = Path(state_dir).resolve()
    if not _is_host_chat_sync_enabled(base)[0]:
        return False
    cid = chat_id.strip()
    if not card_id and not target_turn_id:
        snap = gemini_client_state.get_chat_snapshot(cid) or {}
        target_turn_id = snap.get("turnId", "")
    card, turn = _target(base, cid, card_id.strip(), target_turn_id.strip())
    if not card:
        return False
    store.queue_card(base, cid, card, turn, manual=manual, settled=settled, chat_title=chat_title,
                     delay=max(0.0, min(30.0, float(delay_sec))))
    return _wake(base)
