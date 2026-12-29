"""Background, focus-free host chat transcript collector coordinator over port 9223 CDP."""
from __future__ import annotations

import asyncio
from collections import deque
from contextlib import AsyncExitStack, asynccontextmanager
import logging
from pathlib import Path
import sqlite3
import threading
from typing import Any, Callable

from . import chat_sync_scheduler, chat_sync_store, host_chat_collect as collect, host_chat_grouping as grouping
from .chat_dom_extract import compute_load_older_budgets, wait_for_turns
from .chat_dom_identity import normalize_rid, resolve_turn_identity_key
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
from .gemini_web.cdp_client import CdpSession, close_tab, create_tab, list_targets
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


async def _find_live_chat_ws(port: int, chat_id: str, timeout_s: float) -> str:
    return await collect.find_live_chat_ws(port, chat_id, timeout_s, list_targets_fn=list_targets)


async def _collect_turns_from_tab(
    sess: CdpSession, state_dir: Path, anchors: set[str], chat_id: str, deadline: float, **kwargs,
) -> tuple[list[dict[str, Any]], str, bool]:
    return await collect.collect_turns_from_tab(
        sess, state_dir, anchors, chat_id, deadline, wait_for_turns_fn=wait_for_turns, **kwargs,
    )


async def _try_collect_live_tab(
    port: int, state_dir: Path, anchors: set[str], chat_id: str, deadline: float, **scope,
) -> tuple[CdpSession, list[dict[str, Any]], str] | None:
    return await collect.try_collect_live_tab(
        port, state_dir, anchors, chat_id, deadline,
        find_live_ws_fn=_find_live_chat_ws, cdp_session_cls=CdpSession,
        collect_fn=_collect_turns_from_tab, **scope,
    )


@asynccontextmanager
async def _background_tab(port: int, url: str, deadline: float, *, background: bool = True):
    async with collect.background_tab(
        port, url, deadline, background=background,
        create_tab_fn=create_tab, close_tab_fn=close_tab, cdp_session_cls=CdpSession,
    ) as sess:
        yield sess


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


async def _save_attachments(base, cid, title, turns, sess, live, port, url, deadline, needs):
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
            elif live:
                work = collect.export_canvas_isolated(
                    port, url, cid, base, canvas_turns, now + remaining,
                    background_tab_fn=_background_tab, wait_for_turns_fn=wait_for_turns,
                    materialize_canvas_fn=materialize_canvas_files,
                )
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


def _dedup_rids(raw: Any) -> list[str]:
    if not isinstance(raw, (list, tuple)):
        return []
    return list(dict.fromkeys(str(item).strip() for item in raw if str(item or "").strip()))


def _merge_verified_rid_order(
    live_order: list[str], bg_order: list[str],
    live_turn_keys: set[str], bg_turn_keys: set[str],
) -> tuple[list[str], bool]:
    """Merge live & bg DOM RID orders strictly via shared anchors; return (order, verified)."""
    bg_set, live_set = set(bg_order), set(live_order)
    shared_live = [r for r in live_order if r in bg_set]
    shared_bg = [r for r in bg_order if r in live_set]
    if not shared_live or shared_live != shared_bg:
        return [], False
    live_pos = {r: i for i, r in enumerate(live_order)}
    bg_pos = {r: i for i, r in enumerate(bg_order)}
    merged: list[str] = []
    seen: set[str] = set()
    prev_l, prev_b = -1, -1
    ambiguous_gap = False
    for anchor in shared_live:
        cur_l, cur_b = live_pos[anchor], bg_pos[anchor]
        l_seg = [r for r in live_order[prev_l + 1 : cur_l] if r not in seen]
        b_seg = [r for r in bg_order[prev_b + 1 : cur_b] if r not in seen]
        if l_seg and b_seg:
            ambiguous_gap = True
        for r in (*b_seg, *l_seg, anchor):
            if r not in seen:
                seen.add(r)
                merged.append(r)
        prev_l, prev_b = cur_l, cur_b
    l_tail = [r for r in live_order[prev_l + 1 :] if r not in seen]
    b_tail = [r for r in bg_order[prev_b + 1 :] if r not in seen]
    if l_tail and b_tail:
        ambiguous_gap = True
    for r in (*b_tail, *l_tail):
        if r not in seen:
            seen.add(r)
            merged.append(r)
    return merged, not ambiguous_gap


def _merge_memberships(
    state_dir: Path, chat_id: str,
    first: dict[str, list[dict[str, Any]]],
    second: dict[str, list[dict[str, Any]]],
) -> dict[str, list[dict[str, Any]]]:
    merged = {k: list(v) for k, v in (first or {}).items()}
    for card, mturns in (second or {}).items():
        if card not in merged:
            merged[card] = list(mturns)
            continue
        existing = {
            resolve_turn_identity_key(t, chat_id=chat_id) or collect.turn_hash_key(state_dir, t)
            for t in merged[card]
        }
        for turn in mturns:
            tk = resolve_turn_identity_key(turn, chat_id=chat_id) or collect.turn_hash_key(state_dir, turn)
            if not tk or tk not in existing:
                merged[card].append(turn)
                if tk:
                    existing.add(tk)
    return merged


def _assign_auto_memberships(
    state_dir: Path, chat_id: str, turns: list[dict[str, Any]],
    collect_meta: dict[str, Any], ownership: dict[str, Any],
) -> dict[str, list[dict[str, Any]]]:
    if collect_meta.get("order_verified") is False and collect_meta.get("split_snapshots"):
        snap_live, snap_bg = collect_meta["split_snapshots"]
        m_live = grouping.assign_turn_ownership_and_batches(state_dir, chat_id, snap_live, ownership=ownership)
        m_bg = grouping.assign_turn_ownership_and_batches(state_dir, chat_id, snap_bg, ownership=ownership)
        return _merge_memberships(state_dir, chat_id, m_live, m_bg)
    return grouping.assign_turn_ownership_and_batches(state_dir, chat_id, turns, ownership=ownership)


def _merge_live_and_bg_results(
    state_dir: Path, chat_id: str, live_turns: list[dict[str, Any]], live_meta: dict[str, Any],
    bg_turns: list[dict[str, Any]], bg_meta: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    def _tkey(turn: dict[str, Any]) -> str:
        return resolve_turn_identity_key(turn, chat_id=chat_id) or collect.turn_hash_key(state_dir, turn)

    turn_by_key: dict[str, dict[str, Any]] = {}
    keyless: list[dict[str, Any]] = []
    live_keys: list[str] = []
    bg_keys: list[str] = []
    for turn in live_turns:
        k = _tkey(turn)
        if not k:
            keyless.append(turn)
            continue
        turn_by_key.setdefault(k, turn)
        if k not in live_keys:
            live_keys.append(k)
    for turn in bg_turns:
        k = _tkey(turn)
        if not k:
            keyless.append(turn)
            continue
        turn_by_key.setdefault(k, turn)
        if k not in bg_keys:
            bg_keys.append(k)

    live_order = _dedup_rids(live_meta.get("dom_rid_order")) or list(dict.fromkeys(
        tid for t in live_turns if (tid := resolve_turn_identity_key(t, chat_id=chat_id))
    ))
    bg_order = _dedup_rids(bg_meta.get("dom_rid_order")) or list(dict.fromkeys(
        tid for t in bg_turns if (tid := resolve_turn_identity_key(t, chat_id=chat_id))
    ))
    live_key_set, bg_key_set = set(live_keys), set(bg_keys)
    unified_order, order_verified = _merge_verified_rid_order(live_order, bg_order, live_key_set, bg_key_set)
    if order_verified and (keyless or not (live_key_set | bg_key_set).issubset(set(unified_order))):
        order_verified = False

    merged_turns: list[dict[str, Any]] = []
    emitted: set[str] = set()
    if order_verified:
        for r in unified_order:
            if r in turn_by_key and r not in emitted:
                emitted.add(r)
                merged_turns.append(turn_by_key[r])
    else:
        for k in (*live_keys, *bg_keys):
            if k not in emitted:
                emitted.add(k)
                merged_turns.append(turn_by_key[k])
        merged_turns.extend(keyless)

    snap_live = [turn_by_key[k] for k in live_keys] + [t for t in live_turns if not _tkey(t)]
    snap_bg = [turn_by_key[k] for k in bg_keys] + [t for t in bg_turns if not _tkey(t)]
    memberships = _merge_memberships(
        state_dir, chat_id, live_meta.get("memberships") or {}, bg_meta.get("memberships") or {},
    )
    has_more = dict(live_meta.get("has_more_history") or {})
    for card, val in (bg_meta.get("has_more_history") or {}).items():
        has_more[card] = bool(has_more.get(card) or val)
    collected_rids = {tid for t in merged_turns if (tid := resolve_turn_identity_key(t, chat_id=chat_id))}
    per_rid_errors = dict(live_meta.get("per_rid_errors") or {})
    per_rid_errors.update(bg_meta.get("per_rid_errors") or {})
    for rid_ok in collected_rids:
        per_rid_errors.pop(rid_ok, None)
    merged_meta = dict(live_meta)
    merged_meta.update(
        memberships=memberships, has_more_history=has_more, per_rid_errors=per_rid_errors,
        ownership=live_meta.get("ownership") or bg_meta.get("ownership") or {},
        order_verified=order_verified,
        deferred_membership=bool(live_meta.get("deferred_membership") or bg_meta.get("deferred_membership")),
    )
    if order_verified:
        merged_meta["dom_rid_order"] = unified_order
        merged_meta.pop("split_snapshots", None)
    else:
        merged_meta["split_snapshots"] = (snap_live, snap_bg)
    return merged_turns, merged_meta


async def _collect_missing_from_bg(
    port: int, chat_url: str, state_dir: Path, anchors: set[str], chat_id: str, deadline: float,
    live_turns: list[dict[str, Any]], live_title: str, collect_meta: dict[str, Any], scope: dict[str, Any],
) -> tuple[list[dict[str, Any]], str]:
    live_meta = dict(collect_meta)
    got_cards = {grouping.turn_display_card(chat_id, t) for t in live_turns}
    got_rids = {tid for t in live_turns if (tid := resolve_turn_identity_key(t, chat_id=chat_id))}
    missing_cards = tuple(c for c in (scope.get("cards") or ()) if c and c not in got_cards)
    missing_target_ids = [
        t for t in (scope.get("target_ids") or ())
        if (normalize_rid(t, chat_id=chat_id) or str(t).strip()) not in got_rids
    ]
    if not missing_cards and not missing_target_ids:
        return live_turns, live_title
    bg_meta: dict[str, Any] = {}
    bg_scope = {
        **scope, "targeted": True, "cards": missing_cards, "target_ids": missing_target_ids, "meta": bg_meta,
    }
    try:
        async with _background_tab(port, chat_url, deadline, background=True) as bg_sess:
            bg_turns, bg_title, _ = await _collect_turns_from_tab(
                bg_sess, state_dir, anchors, chat_id, deadline, **bg_scope,
            )
    except Exception as bg_exc:
        err_msg = (
            str(bg_exc) if isinstance(bg_exc, TimeoutError) and str(bg_exc) in _WAIT_ERR_CODES
            else ("bg_fallback_timeout" if isinstance(bg_exc, TimeoutError) else type(bg_exc).__name__)
        )
        bg_errors = dict(bg_meta.get("per_rid_errors") or {})
        merged_errors = dict(live_meta.get("per_rid_errors") or {})
        for raw_tid in missing_target_ids:
            norm_rid = normalize_rid(raw_tid, chat_id=chat_id) or str(raw_tid).strip()
            if norm_rid and norm_rid not in got_rids:
                merged_errors[norm_rid] = bg_errors.get(norm_rid) or err_msg
        for rid_ok in got_rids:
            merged_errors.pop(rid_ok, None)
        collect_meta.clear()
        collect_meta.update(live_meta)
        collect_meta["per_rid_errors"] = merged_errors
        return live_turns, live_title
    merged_turns, merged_meta = _merge_live_and_bg_results(
        state_dir, chat_id, live_turns, live_meta, bg_turns, bg_meta,
    )
    collect_meta.clear()
    collect_meta.update(merged_meta)
    return merged_turns, live_title or bg_title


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
    try:
        async with AsyncExitStack() as stack:
            live = None if load_older else await _try_collect_live_tab(port, state_dir, anchors, chat_id, deadline, **scope)
            if live is not None:
                sess, turns, title = live
                stack.push_async_callback(collect.close_session, sess)
                if (targeted or scope.get("target_ids")) and not collect_meta.get("live_complete", True):
                    turns, title = await _collect_missing_from_bg(
                        port, chat_url, state_dir, anchors, chat_id, deadline, turns, title, collect_meta, scope,
                    )
            else:
                collect_meta.clear()
                sess = await stack.enter_async_context(
                    _background_tab(port, chat_url, deadline, background=not load_older),
                )
                turns, title, _ = await _collect_turns_from_tab(
                    sess, state_dir, anchors, chat_id, deadline, **scope,
                )
            final_title = target_title or title
            if not targeted:
                ownership = await asyncio.to_thread(grouping.load_chat_turn_ownership, state_dir, chat_id)
                memberships = await asyncio.to_thread(
                    _assign_auto_memberships, state_dir, chat_id, turns, collect_meta, ownership,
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
            order_ok = collect_meta.get("order_verified") is not False
            if not order_ok:
                for turn in turns:
                    turn["order_verified"] = 0
            verified_dom_order = (collect_meta.get("dom_rid_order") or None) if order_ok else None
            effective_group_id = turns[-1].get("task_group_id", "") if turns else ""
            stats = await asyncio.to_thread(
                upsert_turns, state_dir, chat_id=chat_id, chat_title=final_title,
                turns=turns, verified_dom_order=verified_dom_order,
            )
            if memberships:
                await asyncio.to_thread(
                    sync_card_turn_members, state_dir, chat_id=chat_id, memberships=memberships,
                    barrier_rids=ownership.get("barrier_rids") or frozenset(),
                    include_prior_pure_chat=(
                        not targeted
                        and not ownership.get("has_pending_bindings")
                        and collect_meta.get("order_verified") is not False
                    ),
                )
            attachments = await _save_attachments(
                state_dir, chat_id, final_title, turns, sess, live is not None, port, chat_url, deadline, needs,
            )
            await _sync_post_attachment_states(state_dir, chat_id, turns, attachments, has_more_map, needs, job_rids)
    except Exception as exc:
        err_msg = str(exc) if isinstance(exc, TimeoutError) and str(exc) in _WAIT_ERR_CODES else type(exc).__name__
        return {"ok": False, "reason": err_msg, "chat_id": chat_id}

    per_rid_errors = dict(collect_meta.get("per_rid_errors") or {})
    if stats["inserted_ids"]:
        _trigger_chat_summary_async(state_dir, stats["inserted_ids"])
    return {
        "ok": True,
        "chat_id": chat_id,
        "chat_title": final_title,
        "task_group_id": effective_group_id,
        "attachments": attachments,
        "has_more_history": has_more_map,
        "per_rid_errors": per_rid_errors,
        "order_verified": collect_meta.get("order_verified") is not False,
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
