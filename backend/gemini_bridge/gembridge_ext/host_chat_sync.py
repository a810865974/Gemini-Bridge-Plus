"""Background, focus-free host chat transcript collector over port 9223 CDP."""
from __future__ import annotations

import asyncio
from collections import deque
from contextlib import AsyncExitStack, asynccontextmanager, closing
import logging
from pathlib import Path
import sqlite3
import threading
from typing import Any, Callable
from urllib.parse import urljoin

from .chat_dom_extract import compute_load_older_budgets, load_older_batches, wait_for_turns
from .chat_transcripts import (
    bind_late_groups, compute_turn_hash, earliest_card_turn_ts, neighbor_card_ts_bounds,
    pending_turns, prev_card_latest_ts, recent_turn_hashes, recorded_card_turns, storage_turn_hash, upsert_turns,
)
from . import chat_sync_scheduler, chat_sync_store, gemini_chat_probe
from .gemini_web.cdp_client import CdpSession, close_tab, create_tab, is_gemini_page_url, list_targets
from .host_chat_media import materialize_canvas_files, materialize_turn_media

logger = logging.getLogger(__name__)

_DEFAULT_HOST_PORT = 9223
_HARD_TIMEOUT_SEC = 65.0
_FIRST_RENDER_TIMEOUT_SEC = 8.0
_SUMMARY_LOCK = threading.Lock()
_SUMMARY_QUEUE: deque[tuple[Path, list[int]]] = deque(maxlen=32)
_SUMMARY_MIN_CHARS = 360
_SUMMARY_MAX_TURNS = 3
_GEMINI_ORIGIN = "https://gemini.google.com"

_HOST_CHAT_SYNC_HOOK: Callable[[Path, str], Any] | None = None

_ACTIVE_CHAT_JS = r"""
(() => {
    if (document.visibilityState !== 'visible') return null;
    return { fullUrl: location.href, title: document.title || '' };
})()
"""


def _set_host_chat_sync_hook(hook: Callable[[Path, str], Any] | None) -> None:
    """Test-only hook to intercept background host chat sync execution."""
    global _HOST_CHAT_SYNC_HOOK
    _HOST_CHAT_SYNC_HOOK = hook


def _is_host_chat_sync_enabled(state_dir: Path) -> tuple[bool, int]:
    from .multi_engine.config import get_multi_engine_config

    cfg = get_multi_engine_config(state_dir, include_env=False)
    enabled = (cfg.get("geminiWeb2Enabled") is True) and (cfg.get("hostChatSyncEnabled") is True)
    port = int(cfg.get("geminiWeb2Port") or _DEFAULT_HOST_PORT)
    return enabled, port


def _resolve_chat_url(raw_href: str, full_url: str) -> str:
    candidate = str(full_url or "").strip() or str(raw_href or "").strip()
    if not candidate:
        return ""
    if candidate.startswith("/"):
        candidate = urljoin(_GEMINI_ORIGIN, candidate)
    return candidate if is_gemini_page_url(candidate) else ""


async def _read_visible_chat(port: int, *, timeout_s: float) -> tuple[str, str, str] | None:
    targets = await list_targets(port, timeout=min(2.5, timeout_s))
    page = next(
        (
            t for t in targets
            if t.get("type") == "page"
            and is_gemini_page_url(str(t.get("url") or ""))
            and t.get("webSocketDebuggerUrl")
        ),
        None,
    )
    if page is None:
        return None
    sess = CdpSession(str(page["webSocketDebuggerUrl"]))
    try:
        await sess.connect(timeout=min(2.5, timeout_s))
        info = await sess.eval(_ACTIVE_CHAT_JS, timeout=min(2.5, timeout_s))
    finally:
        await sess.close()

    if not isinstance(info, dict):
        return None
    chat_url = _resolve_chat_url("", str(info.get("fullUrl") or ""))
    chat_id = gemini_chat_probe.parse_gemini_chat_url(chat_url)
    if not chat_url or not chat_id:
        return None
    title = str(info.get("title") or "").strip()
    return chat_id, chat_url, title


async def _resolve_target_chat(
    port: int, *, chat_id: str = "", chat_title: str = "", timeout_s: float = 3.0
) -> tuple[str, str, str] | None:
    cid = str(chat_id or "").strip()
    title = str(chat_title or "").strip()
    cached = gemini_chat_probe.peek_cached_gemini_chat(max_age=30.0)
    if cid:
        if not all(c.isascii() and (c.isalnum() or c in "_-") for c in cid):
            raise ValueError("invalid_chat_id")
        url = f"{_GEMINI_ORIGIN}/u/0/app/{cid}"
        if isinstance(cached, dict) and str(cached.get("chatId") or "").strip() == cid:
            cached_url = _resolve_chat_url("", str(cached.get("url") or ""))
            if gemini_chat_probe.parse_gemini_chat_url(cached_url) == cid:
                url = cached_url
        return cid, url, title
    if isinstance(cached, dict):
        cached_cid = str(cached.get("chatId") or "").strip()
        if cached_cid:
            url = _resolve_chat_url("", cached.get("url", ""))
            if gemini_chat_probe.parse_gemini_chat_url(url) != cached_cid:
                url = f"{_GEMINI_ORIGIN}/u/0/app/{cached_cid}"
            return cached_cid, url, title or str(cached.get("chatTitle") or "").strip()
    return await _read_visible_chat(port, timeout_s=timeout_s)


def _slice_new_turns(state_dir: Path, turns: list[dict[str, Any]], anchors: set[str]):
    if not anchors:
        return list(turns), False
    for idx in range(len(turns) - 1, -1, -1):
        turn = turns[idx]
        if _turn_key(state_dir, turn) in anchors:
            return turns[idx + 1:], True
    return turns, False


def _turn_card(chat_id, turn):
    tid = turn.get("turn_id") or gemini_chat_probe.compute_turn_id(chat_id, turn.get("user_text"))
    return turn.get("task_group_id") or (f"turn:{tid}" if tid else "")


def _apply_epoch_targets(chat_id: str, turns: list[dict[str, Any]], target_ids) -> None:
    buckets: dict[str, list[str]] = {}
    for tid in target_ids:
        if not tid or "@" not in tid:
            continue
        base = tid.partition("@")[0]
        bucket = buckets.setdefault(base, [])
        if tid not in bucket:
            bucket.append(tid)
    if not buckets:
        return
    for bucket in buckets.values():
        bucket.sort(key=chat_sync_scheduler._epoch_num)
    for turn in reversed(turns):
        if turn.get("turn_id") or turn.get("task_group_id"):
            continue
        base_tid = gemini_chat_probe.compute_turn_id(chat_id, turn.get("user_text"))
        bucket = buckets.get(base_tid)
        if bucket:
            turn["turn_id"] = bucket.pop()


def _make_load_older_probes(
    state_dir: Path, chat_id: str, target_set: set[str], recorded_keys: set[str],
    target_recorded_keys: set[str], preloaded_activity, preloaded_records,
):
    cache: dict[int, list[dict[str, Any]]] = {}

    def classify(merged: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if (hit := cache.get(len(merged))) is not None:
            return hit
        probe = [dict(t) for t in merged]
        _assign_turn_groups(
            state_dir, chat_id, probe, targeted=True,
            preloaded_activity=preloaded_activity, preloaded_records=preloaded_records,
        )
        cache.clear()
        cache[len(merged)] = probe
        return probe

    def stop_check(merged: list[dict[str, Any]]) -> bool:
        if not merged or not target_set:
            return False
        assigned = classify(merged)
        for card in target_set:
            indices = [i for i, t in enumerate(assigned) if _turn_card(chat_id, t) == card]
            if not indices or not any(
                t.get("task_group_id") and t.get("task_group_id") != card for t in assigned[:indices[0]]
            ):
                return False
        return True

    def has_unrecorded(added: list[dict[str, Any]], merged: list[dict[str, Any]]) -> bool:
        if not target_set:
            return any(_turn_key(state_dir, t) not in recorded_keys for t in added)
        return any(
            _turn_card(chat_id, t) in target_set and not t.get("_recorded_hash")
            and _turn_key(state_dir, t) not in target_recorded_keys
            for t in classify(merged)[: len(added)]
        )

    return stop_check, has_unrecorded


def _compute_targeted_has_more(
    chat_id: str, turns: list[dict[str, Any]], cards: tuple[str, ...], at_top: bool,
) -> dict[str, bool]:
    targets = list(cards) if cards else list(dict.fromkeys(
        str(t.get("task_group_id") or "") for t in turns if t.get("task_group_id")
    ))
    result: dict[str, bool] = {}
    for card in targets:
        if not card or card.startswith("turn:"):
            continue
        indices = [i for i, t in enumerate(turns) if _turn_card(chat_id, t) == card]
        if not indices:
            continue
        hit_prior = any(t.get("task_group_id") and t.get("task_group_id") != card for t in turns[:indices[0]])
        result[card] = not hit_prior and not at_top
    return result


async def _collect_turns_from_tab(
    sess: CdpSession, state_dir: Path, anchors: set[str], chat_id: str, deadline: float,
    *, targeted=False, cards=(), target_ids=(), load_older=False, locate_budget_s=None, meta=None,
) -> tuple[list[dict[str, Any]], str, bool]:
    loop = asyncio.get_running_loop()
    until = min(deadline - 0.1, loop.time() + _FIRST_RENDER_TIMEOUT_SEC)
    dom_meta: dict[str, Any] = {}
    turns, title = await wait_for_turns(sess, chat_id, until, target_ids=target_ids, meta=dom_meta)
    preloaded_activity = None
    preloaded_records = None
    if targeted or load_older:
        preloaded_activity = await asyncio.to_thread(_load_control_activities, state_dir, chat_id, 0)
        preloaded_records = await asyncio.to_thread(recorded_card_turns, state_dir, chat_id)
    target_recorded_keys: set[str] = set()
    if load_older:
        target_set = {c for c in cards if c and not c.startswith("turn:")}
        recorded_keys = {k for rec in preloaded_records for k in (rec["turn_hash"], rec["content_hash"]) if k}
        target_recorded_keys = (
            {k for rec in preloaded_records if rec["task_group_id"] in target_set
             for k in (rec["turn_hash"], rec["content_hash"]) if k}
            if target_set else recorded_keys
        )
        scroll_cap = max(24, len(preloaded_records) + 12)
        loc_dl = (
            min(loop.time() + float(locate_budget_s), max(loop.time() + 1.0, deadline - 20.0))
            if locate_budget_s is not None else None
        )
        stop_check, has_unrecorded = _make_load_older_probes(
            state_dir, chat_id, target_set, recorded_keys, target_recorded_keys,
            preloaded_activity, preloaded_records,
        )
        turns = await load_older_batches(
            sess, chat_id, turns, deadline, max_batches=3, max_total_scrolls=scroll_cap, locate_deadline=loc_dl,
            stop_check=stop_check, has_unrecorded=has_unrecorded, meta=dom_meta,
        )
    if targeted or load_older:
        # Match against the whole window before filtering repeated prompts by occurrence.
        await asyncio.to_thread(
            _assign_turn_groups, state_dir, chat_id, turns, targeted=True,
            preloaded_activity=preloaded_activity, preloaded_records=preloaded_records,
        )
        epoch_ids = [c[5:] for c in cards if c.startswith("turn:")] if cards else target_ids
        _apply_epoch_targets(chat_id, turns, epoch_ids)
        at_top = bool(dom_meta.get("at_top", True))
        hit_boundary = bool(dom_meta.get("hit_boundary", False))
        has_more_map = _compute_targeted_has_more(chat_id, turns, tuple(cards), at_top)
        if cards:
            turns = [t for t in turns if _turn_card(chat_id, t) in cards]
        no_progress = bool(dom_meta.get("no_progress")) or (
            load_older and not at_top and not hit_boundary and not any(
                not t.get("_recorded_hash") and _turn_key(state_dir, t) not in target_recorded_keys
                for t in turns
            )
        )
        if isinstance(meta, dict):
            meta.update(
                at_top=at_top, hit_boundary=hit_boundary, timed_out=bool(dom_meta.get("timed_out")),
                timeout_phase=str(dom_meta.get("timeout_phase") or ""), no_progress=no_progress,
                has_more_history=has_more_map,
            )
        return turns, title, False
    new_turns, found_anchor = _slice_new_turns(state_dir, turns, anchors)
    if isinstance(meta, dict):
        meta["at_top"] = bool(dom_meta.get("at_top", True))
        meta["found_anchor"] = found_anchor
    return new_turns, title, found_anchor


def _card_seq_num(gid: str) -> int | None:
    if gid.startswith("ops_") and gid[4:].isdecimal():
        return int(gid[4:])
    return None


def _load_control_activities(state_dir: Path, chat_id: str, floor: int):
    ctrl = state_dir / "control.sqlite3"
    if not ctrl.is_file():
        return None
    turn_ids: dict[int, str] = {}
    candidates: dict[str, list[int]] = {}
    prefixes: list[tuple[int, str]] = []
    with closing(sqlite3.connect(f"{ctrl.as_uri()}?mode=ro", uri=True, timeout=1.0)) as conn:
        hide_sql, hide_params = chat_sync_store.hidden_ops_actions_sql(conn)
        rows = conn.execute(f"""
            SELECT turn_id, MIN(seq) AS first_seq, MAX(NULLIF(turn_prompt, '')) FROM activity
            WHERE chat_id=? AND turn_id!='' AND turn_id NOT IN
                (SELECT turn_id FROM active_tool_calls WHERE turn_id IS NOT NULL){hide_sql}
            GROUP BY turn_id HAVING MIN(seq)>? ORDER BY first_seq
        """, (chat_id, *hide_params, floor))  # noqa: S608
        for tid, seq, prompt in rows:
            turn_ids[seq] = tid
            candidates.setdefault(tid.partition("@")[0], []).append(seq)
            cleaned = gemini_chat_probe.clean_turn_prompt(prompt) or ""
            if cleaned.endswith("…") and len(prefix := cleaned[:-1].strip()) >= 20:
                prefixes.append((seq, prefix))
    return turn_ids, candidates, prefixes


def _restore_recorded_turns(
    state_dir: Path, chat_id: str, turns: list[dict[str, Any]], *, records: list[dict[str, str]] | None = None,
) -> None:
    recs = recorded_card_turns(state_dir, chat_id) if records is None else records
    if not recs:
        return
    by_key: dict[str, list[tuple[int, dict[str, str]]]] = {}
    last_idx_by_card: dict[str, int] = {}
    for ridx, rec in enumerate(recs):
        if rec["task_group_id"]:
            last_idx_by_card[rec["task_group_id"]] = ridx
        for key in dict.fromkeys(k for k in (rec["turn_hash"], rec["content_hash"]) if k):
            by_key.setdefault(key, []).append((ridx, rec))
    lower_seqs: list[int | None] = []
    cur_lower: int | None = None
    for turn in turns:
        lower_seqs.append(cur_lower)
        seq = _card_seq_num(str(turn.get("task_group_id") or "").strip())
        if seq is not None:
            cur_lower = seq if cur_lower is None else max(cur_lower, seq)
    used: set[int] = set()
    upper_seq: int | None = None
    for idx in range(len(turns) - 1, -1, -1):
        turn = turns[idx]
        cur_gid = str(turn.get("task_group_id") or "").strip()
        if cur_gid:
            if (cur_seq := _card_seq_num(cur_gid)) is not None:
                upper_seq = cur_seq if upper_seq is None else min(upper_seq, cur_seq)
            continue
        pool = by_key.get(_turn_key(state_dir, turn))
        if not pool:
            continue
        low = lower_seqs[idx]
        picked: tuple[int, dict[str, str]] | None = None
        for ridx, rec in reversed(pool):
            if ridx in used:
                continue
            rgid = rec["task_group_id"]
            rseq = _card_seq_num(rgid)
            if not rgid and upper_seq is not None:
                continue
            if rseq is not None and (
                (upper_seq is not None and rseq > upper_seq)
                or (low is not None and rseq <= low)
                or (upper_seq is not None and rseq < upper_seq and ridx != last_idx_by_card.get(rgid))
            ):
                continue
            picked = (ridx, rec)
            break
        if picked is None:
            continue
        ridx, rec = picked
        used.add(ridx)
        if rec["task_group_id"]:
            turn["task_group_id"] = rec["task_group_id"]
            if (rseq := _card_seq_num(rec["task_group_id"])) is not None:
                upper_seq = rseq if upper_seq is None else min(upper_seq, rseq)
        if rec["turn_id"] and not turn.get("turn_id"):
            turn["turn_id"] = rec["turn_id"]
        if rec["turn_hash"]:
            turn["_recorded_hash"] = rec["turn_hash"]


def _assign_turn_groups(
    state_dir: Path, chat_id: str, turns: list[dict[str, Any]], *,
    targeted=False, preloaded_activity=None, preloaded_records=None,
) -> None:
    """Match newest occurrences first. Pending chat is folded transactionally on insert."""
    floor, pending = (0, []) if targeted else pending_turns(state_dir, chat_id)
    batch = pending + turns
    bases = [gemini_chat_probe.compute_turn_id(chat_id, t.get("user_text")) for t in batch]
    if set(bases) - {""}:
        act = preloaded_activity if preloaded_activity is not None else _load_control_activities(state_dir, chat_id, floor)
        if act is not None:
            turn_ids, raw_candidates, prefixes = act
            candidates = {base: list(seqs) for base, seqs in raw_candidates.items()}
            boundary = None
            for turn, base in reversed(list(zip(batch, bases))):
                matches = candidates.get(base, [])
                while matches and boundary is not None and matches[-1] >= boundary:
                    matches.pop()
                if matches:
                    seq = matches.pop()
                else:
                    text = gemini_chat_probe.clean_turn_prompt(turn.get("user_text")) or ""
                    seq = next((n for n, prefix in reversed(prefixes)
                                if (boundary is None or n < boundary) and text.startswith(prefix)), None)
                if seq is not None:
                    boundary = seq
                    turn.update(task_group_id=f"ops_{boundary}", turn_id=turn_ids[seq], bind_pending=not targeted)
    if targeted and turns:
        _restore_recorded_turns(state_dir, chat_id, turns, records=preloaded_records)
        buf: list[dict[str, Any]] = []
        for turn in turns:
            gid = str(turn.get("task_group_id") or "").strip()
            if gid:
                for prev in buf:
                    prev["task_group_id"] = gid
                buf.clear()
            else:
                buf.append(turn)
    if pending:
        bind_late_groups(state_dir, chat_id, pending)


async def _summarize_inserted_turns(state_dir: Path, inserted_ids: list[int]) -> None:
    from . import config
    from .multi_engine.hud_summarizer import HudSummarizer

    if not inserted_ids or not config.is_flash_feature_enabled("hudChatSummary", state_dir):
        return
    summarizer = HudSummarizer(state_dir)
    count = 0
    for tid in reversed(inserted_ids):
        result = await summarizer.summarize_chat_turn(tid, automatic=True, min_chars=_SUMMARY_MIN_CHARS)
        if result.get("ok") or result.get("attempted"):
            count += 1
            if count >= _SUMMARY_MAX_TURNS:
                break


async def _find_live_chat_ws(port: int, chat_id: str, timeout_s: float) -> str:
    try:
        targets = await list_targets(port, timeout=max(0.2, min(2.0, timeout_s)))
    except Exception:
        return ""
    for target in targets:
        if not isinstance(target, dict) or target.get("type") != "page":
            continue
        url = str(target.get("url") or "")
        ws = str(target.get("webSocketDebuggerUrl") or "")
        if ws and is_gemini_page_url(url) and gemini_chat_probe.parse_gemini_chat_url(url) == chat_id:
            return ws
    return ""


async def _try_collect_live_tab(
    port: int, state_dir: Path, anchors: set[str], chat_id: str, deadline: float, **scope,
) -> tuple[CdpSession, list[dict[str, Any]], str] | None:
    loop = asyncio.get_running_loop()
    ws_url = await _find_live_chat_ws(port, chat_id, max(0.2, deadline - loop.time()))
    if not ws_url:
        return None
    sess = CdpSession(ws_url)
    try:
        await sess.connect(timeout=max(0.1, min(2.0, deadline - loop.time())))
        turns, title, found = await _collect_turns_from_tab(
            sess, state_dir, anchors, chat_id, min(deadline, loop.time() + 3.5), **scope,
        )
        if scope.get("targeted"):
            if set(scope["cards"]) <= {_turn_card(chat_id, t) for t in turns}:
                return sess, turns, title
        elif found or not anchors:
            return sess, turns, title
    except Exception as exc:
        logger.debug("live chat unavailable: %s", type(exc).__name__)
    await _close_session(sess)
    return None


def _summary_worker() -> None:
    while True:
        with _SUMMARY_LOCK:
            base, ids = _SUMMARY_QUEUE[0]
        try:
            asyncio.run(asyncio.wait_for(_summarize_inserted_turns(base, ids), 20.0))
        except Exception as exc:
            logger.debug("chat summary skipped: %s", type(exc).__name__)
        with _SUMMARY_LOCK:
            _SUMMARY_QUEUE.popleft()
            if not _SUMMARY_QUEUE:
                return


def _trigger_chat_summary_async(state_dir: Path, inserted_ids: list[int]) -> None:
    with _SUMMARY_LOCK:
        pending = {tid for base, batch in _SUMMARY_QUEUE if base == state_dir for tid in batch}
        ids = [tid for tid in dict.fromkeys(inserted_ids) if tid not in pending]
        if not ids:
            return
        if len(_SUMMARY_QUEUE) > 1 and _SUMMARY_QUEUE[-1][0] == state_dir and len(_SUMMARY_QUEUE[-1][1]) + len(ids) <= _SUMMARY_MAX_TURNS:
            _SUMMARY_QUEUE[-1][1].extend(ids)
        elif len(_SUMMARY_QUEUE) < (_SUMMARY_QUEUE.maxlen or 32):
            _SUMMARY_QUEUE.append((state_dir, ids))
            if len(_SUMMARY_QUEUE) == 1:
                try:
                    threading.Thread(target=_summary_worker, name="host-chat-summary", daemon=True).start()
                except Exception as exc:
                    _SUMMARY_QUEUE.clear()
                    logger.debug("chat summary thread start failed: %s", type(exc).__name__)


@asynccontextmanager
async def _background_tab(port, url, deadline, *, background: bool = True):
    loop = asyncio.get_running_loop()
    created = await create_tab(
        url, port=port, background=background, timeout=min(3.5, max(0.1, deadline - loop.time())),
    )
    tab_id = str(created.get("id") or "")
    try:
        ws = str(created.get("webSocketDebuggerUrl") or "")
        if not ws or not tab_id:
            raise ValueError("missing_tab_identity")
        sess = CdpSession(ws)
        try:
            await sess.connect(timeout=min(2.5, max(0.1, deadline - loop.time())))
            yield sess
        finally:
            await _close_session(sess)
    finally:
        if tab_id:
            try:
                await close_tab(tab_id, port=port, timeout=2.0)
            except Exception as exc:
                logger.debug("chat tab close failed: %s", type(exc).__name__)


async def _close_session(sess):
    try:
        await asyncio.wait_for(sess.close(), 1)
    except Exception as exc:
        logger.debug("chat session close failed: %s", type(exc).__name__)


def _turn_key(base, turn):
    return turn.get("image_key") or compute_turn_hash(
        turn.get("user_text", ""), turn.get("assistant_text", ""), state_dir=base,
    )


async def _export_isolated(port, url, cid, base, turns, deadline):
    async with _background_tab(port, url, deadline) as sess:
        # The temporary page may have loaded a different number of older replies.
        targets = [gemini_chat_probe.compute_turn_id(cid, t.get("user_text")) for t in turns]
        rendered, _ = await wait_for_turns(sess, cid, deadline - 0.6, target_ids=targets, canvas_only=True)
        indices = {_turn_key(base, t): t["responseIndex"] for t in rendered if t.get("has_canvas")}
        ready = []
        for turn in turns:
            index = indices.get(_turn_key(base, turn))
            if index is not None:
                turn["responseIndex"] = index
                ready.append(turn)
        if ready:
            await materialize_canvas_files(sess, base, ready, deadline)


async def _save_attachments(base, cid, title, turns, sess, live, port, url, deadline, needs):
    loop = asyncio.get_running_loop()
    expected = []
    incomplete: dict[str, set[str]] = {}
    card_keys: dict[str, list[str]] = {}
    for t in turns:
        card = _turn_card(cid, t)
        incomplete.setdefault(card, set())
        images = len(t.get("raw_media") or [])
        canvas = bool(t.get("has_canvas"))
        store_key = str(
            t.get("_storage_hash") or t.get("_recorded_hash")
            or storage_turn_hash(_turn_key(base, t), str(t.get("turn_id") or ""))
        )
        card_keys.setdefault(card, []).append(store_key)
        if images or canvas or t.get("media"):
            expected.append((t, card, store_key, images, canvas))
    keys = list(dict.fromkeys(k for ks in card_keys.values() for k in ks))
    try:
        saved = await asyncio.to_thread(chat_sync_store.saved_media, base, cid, keys) if keys else {}
    except sqlite3.Error:
        saved = {}
    image_turns = []
    canvas_turns = []
    for t, _, key, images, canvas in expected:
        items = saved.get(key, []) + t.get("media", [])
        if images > sum(m.get("kind") != "file" for m in items):
            image_turns.append(t)
        if canvas and not any(m.get("kind") == "file" for m in items):
            canvas_turns.append(t)
    for capture, budget in (("images", 30.0), ("canvas", 30.0)):
        now = loop.time()
        avail = deadline - now
        reserve = min(15.0, avail * 0.4) if capture == "images" and canvas_turns else 0.0
        remaining = min(budget, avail - reserve)
        if remaining <= 0.5:
            continue
        try:
            if capture == "images":
                if not image_turns:
                    continue
                work = materialize_turn_media(sess, base, image_turns, now + remaining)
            elif not canvas_turns:
                continue
            elif live:
                work = _export_isolated(port, url, cid, base, canvas_turns, now + remaining)
            else:
                work = materialize_canvas_files(sess, base, canvas_turns, now + remaining)
            await asyncio.wait_for(work, remaining)
        except Exception as exc:
            logger.debug("chat media skipped: %s", type(exc).__name__)
    media = [t for t in turns if t.get("media")]
    if media:
        try:
            await asyncio.to_thread(upsert_turns, base, chat_id=cid, chat_title=title, turns=media)
            saved = await asyncio.to_thread(chat_sync_store.saved_media, base, cid, keys)
        except Exception as exc:
            logger.debug("chat media persistence skipped: %s", type(exc).__name__)
    for _, card, key, images, canvas in expected:
        items = saved.get(key, [])
        missing = incomplete[card]
        tag = key[:12]
        if images > sum(m.get("kind") != "file" for m in items):
            missing.add(f"images={images}:{tag}")
        if canvas and not any(m.get("kind") == "file" for m in items):
            missing.add(f"canvas:{tag}")
    for card, missing in incomplete.items():
        previous = [p for p in needs.get(card, "").split(",") if p]
        if previous:
            card_saved = {k: saved.get(k, []) for k in card_keys.get(card, ())}
            await asyncio.to_thread(
                chat_sync_store.merge_previous_media_needs, base, cid, card, previous, card_saved, missing,
            )
    return {card: ",".join(sorted(kinds)) for card, kinds in incomplete.items() if card}


def _stamp_older_timestamps(state_dir: Path, chat_id: str, turns: list[dict[str, Any]]) -> None:
    """Place newly fetched earlier or missing historical card turns into their logical window."""
    by_card: dict[str, list[dict[str, Any]]] = {}
    for turn in turns:
        if gid := str(turn.get("task_group_id") or "").strip():
            by_card.setdefault(gid, []).append(turn)
    if not by_card:
        return
    recorded_by_card: dict[str, set[str]] = {}
    for rec in recorded_card_turns(state_dir, chat_id):
        if rgid := rec["task_group_id"]:
            recorded_by_card.setdefault(rgid, set()).update(k for k in (rec["turn_hash"], rec["content_hash"]) if k)
    for gid, group_turns in by_card.items():
        min_ts = earliest_card_turn_ts(state_dir, chat_id, gid)
        if min_ts is not None:
            prev_ts = prev_card_latest_ts(state_dir, chat_id, gid, min_ts)
            upper_ts = min_ts
        else:
            prev_ts, upper_ts = neighbor_card_ts_bounds(state_dir, chat_id, gid)
            if upper_ts is None:
                continue
        card_recorded = recorded_by_card.get(gid, set())
        earlier = [t for t in group_turns if not t.get("_recorded_hash") and _turn_key(state_dir, t) not in card_recorded]
        if not earlier:
            continue
        total = len(earlier)
        step = max(1e-6, min(0.001, (upper_ts - prev_ts) / (total + 1))) if (prev_ts is not None and upper_ts > prev_ts) else 0.001
        for idx, turn in enumerate(earlier):
            ts = upper_ts - (total - idx) * step
            turn["created_ts"] = max(prev_ts + 1e-6, ts) if prev_ts is not None else max(1.0, ts)


def _compute_auto_has_more(turns: list[dict[str, Any]], collect_meta: dict[str, Any]) -> dict[str, bool]:
    ordered = list(dict.fromkeys(str(t.get("task_group_id") or "") for t in turns if t.get("task_group_id")))
    found_anchor = bool(collect_meta.get("found_anchor"))
    at_top = bool(collect_meta.get("at_top", True))
    return {gid: (idx == 0 and not found_anchor and not at_top) for idx, gid in enumerate(ordered)}


async def _sync_host_chat_impl(
    state_dir: Path, *, port: int, task_group_id: str, timeout_s: float,
    chat_id: str = "", chat_title: str = "", targeted: bool = False,
    manual: bool = False, load_older: bool = False, jobs=(),
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s

    target = await asyncio.wait_for(
        _resolve_target_chat(port, chat_id=chat_id, chat_title=chat_title, timeout_s=min(3.0, timeout_s)),
        timeout=min(3.5, timeout_s),
    )
    if target is None:
        return {"ok": False, "reason": "no_active_chat"}
    chat_id, chat_url, target_title = target
    locate_budget_s = None
    if load_older:
        rec_count = len(await asyncio.to_thread(recorded_card_turns, state_dir, chat_id))
        dyn_total, locate_budget_s = compute_load_older_budgets(rec_count, base_timeout_s=_HARD_TIMEOUT_SEC)
        if timeout_s == _HARD_TIMEOUT_SEC and dyn_total > timeout_s:
            deadline = loop.time() + dyn_total
    targeted = targeted or manual or load_older
    cards = tuple(j["card_id"] for j in jobs) or ((task_group_id,) if task_group_id else ())
    collect_meta: dict[str, Any] = {}
    scope = dict(
        targeted=targeted, cards=cards, target_ids=[j["target_turn_id"] for j in jobs],
        load_older=load_older, locate_budget_s=locate_budget_s, meta=collect_meta,
    )
    needs = {j["card_id"]: (j.get("pending_attachments") or j.get("reason") or "") for j in jobs}
    try:
        anchors = set() if targeted else await asyncio.to_thread(recent_turn_hashes, state_dir, chat_id)
        async with AsyncExitStack() as stack:
            live = None if load_older else await _try_collect_live_tab(port, state_dir, anchors, chat_id, deadline, **scope)
            if live is not None:
                sess, turns, title = live
                stack.push_async_callback(_close_session, sess)
            else:
                sess = await stack.enter_async_context(
                    _background_tab(port, chat_url, deadline, background=not load_older),
                )
                turns, title, _ = await _collect_turns_from_tab(
                    sess, state_dir, anchors, chat_id, deadline, **scope,
                )
            final_title = target_title or title
            if not targeted:
                await asyncio.to_thread(_assign_turn_groups, state_dir, chat_id, turns)
                _apply_epoch_targets(
                    chat_id, turns,
                    [j["target_turn_id"] for j in jobs if j["card_id"].startswith("turn:")],
                )
                has_more_map = _compute_auto_has_more(turns, collect_meta)
            else:
                has_more_map = dict(collect_meta.get("has_more_history") or {})
            if load_older and collect_meta.get("no_progress"):
                phase = collect_meta.get("timeout_phase")
                err = "load_older_locate_timeout" if phase == "locate" else (
                    "load_older_timeout" if collect_meta.get("timed_out") else "load_older_no_progress"
                )
                return {"ok": False, "reason": err, "chat_id": chat_id, "has_more_history": has_more_map}
            if (targeted or load_older) and turns:
                await asyncio.to_thread(_stamp_older_timestamps, state_dir, chat_id, turns)
            effective_group_id = turns[-1].get("task_group_id", "") if turns else ""
            stats = await asyncio.to_thread(upsert_turns, state_dir, chat_id=chat_id, chat_title=final_title, turns=turns)
            attachments = await _save_attachments(
                state_dir, chat_id, final_title, turns, sess, live is not None, port, chat_url, deadline, needs,
            )
            for card, missing in attachments.items():
                if card not in needs and missing:
                    await asyncio.to_thread(chat_sync_store.mark_card_partial, state_dir, chat_id, card, missing)
            for card, has_more in has_more_map.items():
                if card not in needs:
                    await asyncio.to_thread(chat_sync_store.set_card_has_more_history, state_dir, chat_id, card, has_more)
    except Exception as exc:
        return {"ok": False, "reason": type(exc).__name__, "chat_id": chat_id}

    if stats["inserted_ids"]:
        _trigger_chat_summary_async(state_dir, stats["inserted_ids"])
    return {
        "ok": True,
        "chat_id": chat_id,
        "chat_title": final_title,
        "task_group_id": effective_group_id,
        "attachments": attachments,
        "has_more_history": has_more_map,
        **stats,
    }


async def sync_host_chat_once(
    state_dir: Path, *, task_group_id: str = "", chat_id: str = "", chat_title: str = "",
    timeout_s: float = _HARD_TIMEOUT_SEC, targeted: bool = False,
    manual: bool = False, load_older: bool = False, jobs=(),
) -> dict[str, Any]:
    """Run a single background, focus-free sync of the active host chat."""
    base = Path(state_dir).resolve()
    enabled, port = _is_host_chat_sync_enabled(base)
    if not enabled:
        return {"ok": False, "reason": "disabled"}
    cap = 240.0 if load_older else _HARD_TIMEOUT_SEC
    hard_timeout = max(1.0, min(cap, float(timeout_s)))
    return await _sync_host_chat_impl(
        base, port=port, task_group_id=task_group_id, timeout_s=hard_timeout,
        chat_id=chat_id, chat_title=chat_title, targeted=targeted,
        manual=manual, load_older=load_older, jobs=jobs,
    )


def notify_tool_finished(state_dir: Path, *, chat_id: str, turn_id: str) -> bool:
    return bool(chat_id) and chat_sync_scheduler.enqueue_card_sync(
        state_dir, chat_id=chat_id, target_turn_id=turn_id,
    )
