"""Background, focus-free host chat transcript collector coordinator over port 9223 HostChromeChannel."""
from __future__ import annotations

import asyncio
from collections import deque
import logging
from pathlib import Path
import sqlite3
import threading
from typing import Any, Awaitable, Callable

from . import chat_sync_scheduler, chat_sync_store, host_chat_collect as collect, host_chat_grouping as grouping
from .chat_dom_extract import compute_load_older_budgets, wait_for_turns
from .chat_dom_identity import normalize_rid
from .chat_transcripts import (
    earliest_card_turn_ts,
    neighbor_card_ts_bounds,
    prev_card_latest_ts,
    recent_turn_hashes,
    recent_turn_rids,
    recorded_card_turns,
    sync_card_turn_members,
    upsert_turns,
)
from .gemini_web.cdp_client import CdpSession, list_targets
from .gemini_web.host_channel import get_host_channel
from .host_chat_media import materialize_canvas_files, materialize_turn_media
from .multi_engine.common import DEFAULT_GEMINI_WEB2_PORT

logger = logging.getLogger(__name__)

_DEFAULT_HOST_PORT = DEFAULT_GEMINI_WEB2_PORT
_HARD_TIMEOUT_SEC = 65.0
_SUMMARY_LOCK = threading.Lock()
_SUMMARY_QUEUE: deque[tuple[Path, list[int]]] = deque(maxlen=32)
_SUMMARY_MIN_CHARS = 360
_SUMMARY_MAX_TURNS = 3

_HOST_CHAT_SYNC_HOOK: Callable[[Path, str], Any] | None = None
_WAIT_ERR_CODES = frozenset({
    "page_not_hydrated", "target_rid_not_visible", "target_rid_streaming", "turn_still_streaming",
})
_RELOAD_RETRY_ERRS = frozenset({"page_not_hydrated", "target_rid_not_visible"})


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


async def _read_visible_chat(port: int, *, timeout_s: float) -> tuple[str, str, str] | None:
    return await collect.read_visible_chat(
        port, timeout_s=timeout_s, list_targets_fn=list_targets, cdp_session_cls=CdpSession,
    )


async def _resolve_target_chat(
    port: int, *, chat_id: str = "", chat_title: str = "", timeout_s: float = 3.0,
) -> tuple[str, str, str] | None:
    return await collect.resolve_target_chat(
        port, chat_id=chat_id, chat_title=chat_title, timeout_s=timeout_s, read_visible_fn=_read_visible_chat,
    )


def _slice_new_turns(
    state_dir: Path, turns: list[dict[str, Any]], anchors: set[str], *, anchor_rids: set[str] | None = None,
):
    return collect.slice_new_turns(state_dir, turns, anchors, anchor_rids=anchor_rids)


async def _collect_turns_from_tab(
    sess: CdpSession, state_dir: Path, anchors: set[str], chat_id: str, deadline: float, **kwargs,
) -> tuple[list[dict[str, Any]], str, bool]:
    return await collect.collect_turns_from_tab(
        sess, state_dir, anchors, chat_id, deadline, wait_for_turns_fn=wait_for_turns, **kwargs,
    )


async def _run_in_host_chat_tab(
    port: int,
    url: str,
    fn: Callable[[CdpSession], Awaitable[Any]],
    *,
    cfg: dict[str, Any] | None = None,
    timeout_s: float = 8.0,
) -> Any:
    return await get_host_channel(port).run_with_chat_tab(
        url, fn, cfg=cfg, auto_launch=True, timeout_s=timeout_s,
    )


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


def _summary_worker() -> None:
    while True:
        with _SUMMARY_LOCK:
            base, ids = _SUMMARY_QUEUE[0]
        try:
            asyncio.run(asyncio.wait_for(_summarize_inserted_turns(base, ids), 20.0))
        except Exception as exc:
            logger.debug("chat summary skipped: %s", type(exc).__name__)
        try:
            from .project_memory_distiller import trigger_auto_distill_for_turns

            trigger_auto_distill_for_turns(base, ids)
        except Exception as exc:
            logger.debug("auto distillation skipped: %s", type(exc).__name__)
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
        if (
            len(_SUMMARY_QUEUE) > 1
            and _SUMMARY_QUEUE[-1][0] == state_dir
            and len(_SUMMARY_QUEUE[-1][1]) + len(ids) <= _SUMMARY_MAX_TURNS
        ):
            _SUMMARY_QUEUE[-1][1].extend(ids)
        elif len(_SUMMARY_QUEUE) < (_SUMMARY_QUEUE.maxlen or 32):
            _SUMMARY_QUEUE.append((state_dir, ids))
            if len(_SUMMARY_QUEUE) == 1:
                try:
                    threading.Thread(target=_summary_worker, name="host-chat-summary", daemon=True).start()
                except Exception as exc:
                    _SUMMARY_QUEUE.clear()
                    logger.debug("chat summary thread start failed: %s", type(exc).__name__)


def _turn_attachment_key(base: Path, cid: str, turn: dict[str, Any]) -> str:
    rid = normalize_rid(turn.get("rid") or turn.get("turn_id"), chat_id=cid)
    if rid:
        return rid
    return str(turn.get("_storage_hash") or collect.turn_hash_key(base, turn))


async def _save_attachments(base, cid, title, turns, sess, deadline, needs):
    loop = asyncio.get_running_loop()
    expected = []
    incomplete: dict[str, set[str]] = {}
    card_keys: dict[str, list[str]] = {}
    card_rids: dict[str, set[str]] = {}
    for t in turns:
        card = grouping.turn_display_card(cid, t)
        incomplete.setdefault(card, set())
        images = len(t.get("raw_media") or [])
        canvas = bool(t.get("has_canvas"))
        store_key = _turn_attachment_key(base, cid, t)
        card_keys.setdefault(card, []).append(store_key)
        t_rid = normalize_rid(t.get("rid") or t.get("turn_id"), chat_id=cid)
        if t_rid:
            card_rids.setdefault(card, set()).add(t_rid)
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
    rid_missing: dict[str, set[str]] = {}
    for t, card, key, images, canvas in expected:
        items = saved.get(key, [])
        missing = incomplete[card]
        tag = key[:12]
        turn_missing: set[str] = set()
        if images > sum(m.get("kind") != "file" for m in items):
            turn_missing.add(f"images={images}:{tag}")
        if canvas and not any(m.get("kind") == "file" for m in items):
            turn_missing.add(f"canvas:{tag}")
        missing.update(turn_missing)
        t_rid = normalize_rid(t.get("rid") or t.get("turn_id"), chat_id=cid)
        if t_rid and turn_missing:
            rid_missing.setdefault(t_rid, set()).update(turn_missing)
    for card, missing in incomplete.items():
        prev_sources = [needs.get(card, "")]
        for r in card_rids.get(card, ()):
            prev_sources.extend((needs.get(r, ""), needs.get(f"turn:{r}", "")))
        previous = [p for src in prev_sources for p in src.split(",") if p]
        if previous:
            card_saved = {k: saved.get(k, []) for k in card_keys.get(card, ())}
            await asyncio.to_thread(
                chat_sync_store.merge_previous_media_needs, base, cid, card, previous, card_saved, missing,
            )
    out = {card: ",".join(sorted(kinds)) for card, kinds in incomplete.items() if card}
    for t in turns:
        t_rid = normalize_rid(t.get("rid") or t.get("turn_id"), chat_id=cid)
        if not t_rid:
            continue
        card = grouping.turn_display_card(cid, t)
        if t.get("task_group_id") == card and card in out:
            out[t_rid] = out[card]
        elif t_rid in rid_missing:
            out[t_rid] = ",".join(sorted(rid_missing[t_rid]))
        elif card == f"turn:{t_rid}" and card in out:
            out[t_rid] = out[card]
        else:
            out.setdefault(t_rid, "")
    return out


def _stamp_older_timestamps(state_dir: Path, chat_id: str, turns: list[dict[str, Any]]) -> None:
    """Place newly fetched earlier or missing historical card turns into their logical window."""
    by_card: dict[str, list[dict[str, Any]]] = {}
    for turn in turns:
        gid = grouping.turn_display_card(chat_id, turn)
        if gid and not gid.startswith("turn:"):
            by_card.setdefault(gid, []).append(turn)
    if not by_card:
        return
    recorded_rids: set[str] = set()
    recorded_by_card: dict[str, set[str]] = {}
    for rec in recorded_card_turns(state_dir, chat_id):
        if rec.get("rid"):
            recorded_rids.add(rec["rid"])
        cards_for_rec = set(rec.get("member_cards") or ())
        if rec["task_group_id"]:
            cards_for_rec.add(rec["task_group_id"])
        for rgid in cards_for_rec:
            recorded_by_card.setdefault(rgid, set()).update(k for k in (rec["turn_hash"], rec["content_hash"]) if k)
    for gid, group_turns in by_card.items():
        card_recorded = recorded_by_card.get(gid, set())
        earlier = []
        for turn in group_turns:
            rid = normalize_rid(turn.get("rid") or turn.get("turn_id"), chat_id=chat_id)
            if rid:
                if rid not in recorded_rids:
                    earlier.append(turn)
            elif collect.turn_hash_key(state_dir, turn) not in card_recorded:
                earlier.append(turn)
        if not earlier:
            continue
        min_ts = earliest_card_turn_ts(state_dir, chat_id, gid)
        if min_ts is not None:
            prev_ts = prev_card_latest_ts(state_dir, chat_id, gid, min_ts)
            upper_ts = min_ts
        else:
            prev_ts, upper_ts = neighbor_card_ts_bounds(state_dir, chat_id, gid)
            if upper_ts is None:
                continue
        total = len(earlier)
        step = (
            max(1e-6, min(0.001, (upper_ts - prev_ts) / (total + 1)))
            if (prev_ts is not None and upper_ts > prev_ts) else 0.001
        )
        for idx, turn in enumerate(earlier):
            ts = upper_ts - (total - idx) * step
            turn["created_ts"] = max(prev_ts + 1e-6, ts) if prev_ts is not None else max(1.0, ts)


def _compute_auto_has_more(turns: list[dict[str, Any]], collect_meta: dict[str, Any]) -> dict[str, bool]:
    ordered = list(dict.fromkeys(str(t.get("task_group_id") or "") for t in turns if t.get("task_group_id")))
    found_anchor = bool(collect_meta.get("found_anchor"))
    at_top = bool(collect_meta.get("at_top", True))
    return {gid: (idx == 0 and not found_anchor and not at_top) for idx, gid in enumerate(ordered)}


async def _collect_with_reload_retry(
    sess: CdpSession,
    state_dir: Path,
    anchors: set[str],
    chat_id: str,
    deadline: float,
    scope: dict[str, Any],
) -> tuple[list[dict[str, Any]], str]:
    """Collect from the sole tab; if unhydrated or target turns missing, Page.reload in-place once."""
    loop = asyncio.get_running_loop()
    collect_meta: dict[str, Any] = scope["meta"]
    load_older = bool(scope.get("load_older"))
    first_turns: list[dict[str, Any]] | None = None
    first_title = ""
    first_meta: dict[str, Any] = {}
    need_reload = False

    try:
        turns, title, _ = await _collect_turns_from_tab(
            sess, state_dir, anchors, chat_id, deadline, **scope,
        )
        if not load_older and (scope.get("targeted") or scope.get("target_ids")):
            complete = collect.is_collection_complete(
                chat_id,
                turns,
                targeted=bool(scope.get("targeted")),
                cards=tuple(scope.get("cards") or ()),
                target_ids=scope.get("target_ids") or (),
            )
            if not complete:
                first_turns, first_title, first_meta = turns, title, dict(collect_meta)
                need_reload = True
        if not need_reload:
            return turns, title
    except TimeoutError as exc:
        if load_older or str(exc) not in _RELOAD_RETRY_ERRS or (deadline - loop.time()) <= 2.5:
            raise
        need_reload = True

    if (deadline - loop.time()) <= 2.5:
        if first_turns is not None:
            collect_meta.clear()
            collect_meta.update(first_meta)
            return first_turns, first_title
        raise TimeoutError("page_not_hydrated")

    await sess.send("Page.reload", {"ignoreCache": False}, timeout=min(5.0, max(1.0, deadline - loop.time())))
    collect_meta.clear()
    try:
        turns, title, _ = await _collect_turns_from_tab(
            sess, state_dir, anchors, chat_id, deadline, **scope,
        )
        return turns, title
    except Exception:
        if first_turns is not None:
            collect_meta.clear()
            collect_meta.update(first_meta)
            return first_turns, first_title
        raise


async def _sync_post_attachment_states(
    state_dir: Path, chat_id: str, turns: list[dict[str, Any]],
    attachments: dict[str, str], has_more_map: dict[str, bool],
    needs: dict[str, str], job_rids: set[str],
) -> None:
    card_rids = {
        grouping.turn_display_card(chat_id, t): tr
        for t in turns
        if (tr := normalize_rid(t.get("rid") or t.get("turn_id"), chat_id=chat_id))
        and (t.get("task_group_id") == grouping.turn_display_card(chat_id, t)
             or grouping.turn_display_card(chat_id, t) == f"turn:{tr}")
    }
    for card, missing in attachments.items():
        if not missing or card in needs or normalize_rid(card, chat_id=chat_id) == card:
            continue
        owner_rid = card_rids.get(card, "")
        if owner_rid and owner_rid in job_rids:
            continue
        await asyncio.to_thread(
            chat_sync_store.mark_card_partial, state_dir, chat_id, card, missing, rid=owner_rid,
        )
    has_more_updates = {card: has_more for card, has_more in has_more_map.items() if card not in needs}
    if has_more_updates:
        await asyncio.to_thread(chat_sync_store.set_cards_has_more_history, state_dir, chat_id, has_more_updates)


async def _sync_host_chat_impl(
    state_dir: Path, *, port: int, task_group_id: str, timeout_s: float,
    chat_id: str = "", chat_title: str = "", targeted: bool = False,
    manual: bool = False, load_older: bool = False, jobs=(),
) -> dict[str, Any]:
    from .multi_engine.config import get_multi_engine_config

    target = await asyncio.wait_for(
        _resolve_target_chat(port, chat_id=chat_id, chat_title=chat_title, timeout_s=min(3.0, timeout_s)),
        timeout=min(3.5, timeout_s),
    )
    if target is None:
        return {"ok": False, "reason": "no_active_chat"}
    chat_id, chat_url, target_title = target
    effective_timeout = float(timeout_s)
    locate_budget_s = None
    if load_older:
        rec_count = len(await asyncio.to_thread(recorded_card_turns, state_dir, chat_id))
        dyn_total, locate_budget_s = compute_load_older_budgets(rec_count, base_timeout_s=_HARD_TIMEOUT_SEC)
        if timeout_s == _HARD_TIMEOUT_SEC and dyn_total > effective_timeout:
            effective_timeout = dyn_total
    targeted = targeted or manual or load_older
    cards = tuple(j["card_id"] for j in jobs) or ((task_group_id,) if task_group_id else ())
    collect_meta: dict[str, Any] = {}
    anchors = set() if targeted else await asyncio.to_thread(recent_turn_hashes, state_dir, chat_id)
    anchor_rids = set() if targeted else await asyncio.to_thread(recent_turn_rids, state_dir, chat_id)
    scope = dict(
        anchor_rids=anchor_rids, targeted=targeted, cards=cards,
        target_ids=[j["target_turn_id"] for j in jobs if j.get("target_turn_id")],
        load_older=load_older, locate_budget_s=locate_budget_s, meta=collect_meta,
    )
    needs = {j["card_id"]: (j.get("pending_attachments") or j.get("reason") or "") for j in jobs}
    job_rids: set[str] = set()
    for j in jobs:
        j_rid = normalize_rid(j.get("rid") or j.get("target_turn_id"), chat_id=chat_id)
        if j_rid:
            job_rids.add(j_rid)
            needs.setdefault(j_rid, needs[j["card_id"]])
    cfg = get_multi_engine_config(state_dir, include_env=False)

    async def _run_in_tab(sess: CdpSession) -> dict[str, Any]:
        deadline = asyncio.get_running_loop().time() + effective_timeout
        turns, title = await _collect_with_reload_retry(sess, state_dir, anchors, chat_id, deadline, scope)
        final_title = target_title or title
        if not targeted:
            ownership = await asyncio.to_thread(grouping.load_chat_turn_ownership, state_dir, chat_id)
            memberships = await asyncio.to_thread(
                grouping.assign_turn_ownership_and_batches, state_dir, chat_id, turns, ownership=ownership,
            )
            has_more_map = _compute_auto_has_more(turns, collect_meta)
        else:
            ownership = collect_meta.get("ownership") or {}
            memberships = collect_meta.get("memberships") or {}
            has_more_map = dict(collect_meta.get("has_more_history") or {})
        if load_older and collect_meta.get("no_progress"):
            phase = collect_meta.get("timeout_phase")
            err = "load_older_locate_timeout" if phase == "locate" else (
                "load_older_timeout" if collect_meta.get("timed_out") else "load_older_no_progress"
            )
            return {"ok": False, "reason": err, "chat_id": chat_id, "has_more_history": has_more_map}
        if (targeted or load_older) and turns:
            await asyncio.to_thread(_stamp_older_timestamps, state_dir, chat_id, turns)
        verified_dom_order = collect_meta.get("dom_rid_order") or None
        effective_group_id = turns[-1].get("task_group_id", "") if turns else ""
        stats = await asyncio.to_thread(
            upsert_turns, state_dir, chat_id=chat_id, chat_title=final_title,
            turns=turns, verified_dom_order=verified_dom_order,
        )
        if memberships:
            await asyncio.to_thread(
                sync_card_turn_members, state_dir, chat_id=chat_id, memberships=memberships,
                barrier_rids=ownership.get("barrier_rids") or frozenset(),
                include_prior_pure_chat=(not targeted and not ownership.get("has_pending_bindings")),
            )
        attachments = await _save_attachments(state_dir, chat_id, final_title, turns, sess, deadline, needs)
        await _sync_post_attachment_states(state_dir, chat_id, turns, attachments, has_more_map, needs, job_rids)
        return {
            "ok": True,
            "chat_id": chat_id,
            "chat_title": final_title,
            "task_group_id": effective_group_id,
            "attachments": attachments,
            "has_more_history": has_more_map,
            "per_rid_errors": dict(collect_meta.get("per_rid_errors") or {}),
            "order_verified": True,
            **stats,
        }

    try:
        out = await _run_in_host_chat_tab(
            port, chat_url, _run_in_tab, cfg=cfg, timeout_s=min(10.0, effective_timeout),
        )
    except Exception as exc:
        logger.warning("host chat sync failed for %s: %s: %s", chat_id, type(exc).__name__, exc)
        err_msg = str(exc) if isinstance(exc, TimeoutError) and str(exc) in _WAIT_ERR_CODES else type(exc).__name__
        return {"ok": False, "reason": err_msg, "chat_id": chat_id}

    if out.get("ok") and out.get("inserted_ids"):
        _trigger_chat_summary_async(state_dir, out["inserted_ids"])
        try:
            from .multi_engine.pilot_policy import trigger_host_quota_refresh_async

            trigger_host_quota_refresh_async(state_dir, trigger="chat_sync", chat_id=chat_id)
        except Exception:
            pass
    return out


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
