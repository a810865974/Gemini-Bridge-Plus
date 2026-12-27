"""Port-9223 tab reuse, hydration checks, RID-based turn collection, load_older, and isolated Canvas relocation."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from . import gemini_chat_probe
from .chat_dom_extract import load_older_batches, wait_for_turns
from .chat_dom_identity import normalize_rid, resolve_turn_identity_key
from .chat_transcripts import compute_turn_hash, recorded_card_turns
from .gemini_web.cdp_client import CdpSession, close_tab, create_tab, is_gemini_page_url, list_targets
from .host_chat_grouping import (
    assign_turn_ownership_and_batches,
    compute_targeted_has_more,
    load_chat_turn_ownership,
    make_load_older_probes,
    turn_display_card,
)
from .host_chat_media import materialize_canvas_files

logger = logging.getLogger(__name__)

_FIRST_RENDER_TIMEOUT_SEC = 8.0
_GEMINI_ORIGIN = "https://gemini.google.com"

_ACTIVE_CHAT_JS = r"""
(() => {
    if (document.visibilityState !== 'visible') return null;
    return { fullUrl: location.href, title: document.title || '' };
})()
"""


def resolve_chat_url(raw_href: str, full_url: str) -> str:
    candidate = str(full_url or "").strip() or str(raw_href or "").strip()
    if not candidate:
        return ""
    if candidate.startswith("/"):
        candidate = urljoin(_GEMINI_ORIGIN, candidate)
    return candidate if is_gemini_page_url(candidate) else ""


async def read_visible_chat(
    port: int, *, timeout_s: float, list_targets_fn=list_targets, cdp_session_cls=CdpSession,
) -> tuple[str, str, str] | None:
    targets = await list_targets_fn(port, timeout=min(2.5, timeout_s))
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
    sess = cdp_session_cls(str(page["webSocketDebuggerUrl"]))
    try:
        await sess.connect(timeout=min(2.5, timeout_s))
        info = await sess.eval(_ACTIVE_CHAT_JS, timeout=min(2.5, timeout_s))
    finally:
        await sess.close()

    if not isinstance(info, dict):
        return None
    chat_url = resolve_chat_url("", str(info.get("fullUrl") or ""))
    chat_id = gemini_chat_probe.parse_gemini_chat_url(chat_url)
    if not chat_url or not chat_id:
        return None
    title = str(info.get("title") or "").strip()
    return chat_id, chat_url, title


async def resolve_target_chat(
    port: int, *, chat_id: str = "", chat_title: str = "", timeout_s: float = 3.0, read_visible_fn=None,
) -> tuple[str, str, str] | None:
    cid = str(chat_id or "").strip()
    title = str(chat_title or "").strip()
    cached = gemini_chat_probe.peek_cached_gemini_chat(max_age=30.0)
    if cid:
        if not all(c.isascii() and (c.isalnum() or c in "_-") for c in cid):
            raise ValueError("invalid_chat_id")
        url = f"{_GEMINI_ORIGIN}/u/0/app/{cid}"
        if isinstance(cached, dict) and str(cached.get("chatId") or "").strip() == cid:
            cached_url = resolve_chat_url("", str(cached.get("url") or ""))
            if gemini_chat_probe.parse_gemini_chat_url(cached_url) == cid:
                url = cached_url
        return cid, url, title
    if isinstance(cached, dict):
        cached_cid = str(cached.get("chatId") or "").strip()
        if cached_cid:
            url = resolve_chat_url("", cached.get("url", ""))
            if gemini_chat_probe.parse_gemini_chat_url(url) != cached_cid:
                url = f"{_GEMINI_ORIGIN}/u/0/app/{cached_cid}"
            return cached_cid, url, title or str(cached.get("chatTitle") or "").strip()
    reader = read_visible_fn or read_visible_chat
    return await reader(port, timeout_s=timeout_s)


def turn_hash_key(base: Path, turn: dict[str, Any]) -> str:
    return str(turn.get("image_key") or compute_turn_hash(
        turn.get("user_text", ""), turn.get("assistant_text", ""), state_dir=base,
    ))


def slice_new_turns(
    state_dir: Path,
    turns: list[dict[str, Any]],
    anchors: set[str],
    *,
    anchor_rids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Slice turns strictly after the newest persisted anchor (preferring native RID over hash)."""
    rid_set = set(anchor_rids) if anchor_rids is not None else set()
    if not anchors and not rid_set:
        return list(turns), False
    for idx in range(len(turns) - 1, -1, -1):
        turn = turns[idx]
        rid = normalize_rid(turn.get("rid") or turn.get("turn_id"))
        if rid:
            if rid in rid_set or (anchor_rids is None and rid in anchors):
                return turns[idx + 1:], True
            continue
        if turn_hash_key(state_dir, turn) in anchors:
            return turns[idx + 1:], True
    return turns, False


async def find_live_chat_ws(
    port: int, chat_id: str, timeout_s: float, *, list_targets_fn=list_targets,
) -> str:
    try:
        targets = await list_targets_fn(port, timeout=max(0.2, min(2.0, timeout_s)))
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


async def close_session(sess) -> None:
    try:
        await asyncio.wait_for(sess.close(), 1)
    except Exception as exc:
        logger.debug("chat session close failed: %s", type(exc).__name__)


@asynccontextmanager
async def background_tab(
    port: int, url: str, deadline: float, *,
    background: bool = True,
    create_tab_fn=create_tab,
    close_tab_fn=close_tab,
    cdp_session_cls=CdpSession,
):
    loop = asyncio.get_running_loop()
    created = await create_tab_fn(
        url, port=port, background=background, timeout=min(3.5, max(0.1, deadline - loop.time())),
    )
    tab_id = str(created.get("id") or "")
    try:
        ws = str(created.get("webSocketDebuggerUrl") or "")
        if not ws or not tab_id:
            raise ValueError("missing_tab_identity")
        sess = cdp_session_cls(ws)
        try:
            await sess.connect(timeout=min(2.5, max(0.1, deadline - loop.time())))
            yield sess
        finally:
            await close_session(sess)
    finally:
        if tab_id:
            try:
                await close_tab_fn(tab_id, port=port, timeout=2.0)
            except Exception as exc:
                logger.debug("chat tab close failed: %s", type(exc).__name__)


def _filter_requested_turns(
    chat_id: str, turns: list[dict[str, Any]], cards: tuple[str, ...], target_ids: list[str] | tuple[str, ...],
) -> list[dict[str, Any]]:
    card_set = {c for c in cards if c}
    rid_set = {
        normalize_rid(t, chat_id=chat_id) or str(t).strip()
        for t in target_ids
        if str(t or "").strip()
    }
    if not card_set and not rid_set:
        return turns
    out: list[dict[str, Any]] = []
    for turn in turns:
        if card_set and turn_display_card(chat_id, turn) in card_set:
            out.append(turn)
            continue
        tid = resolve_turn_identity_key(turn, chat_id=chat_id)
        if rid_set and tid and tid in rid_set:
            out.append(turn)
    return out


async def collect_turns_from_tab(
    sess: CdpSession, state_dir: Path, anchors: set[str], chat_id: str, deadline: float,
    *, anchor_rids: set[str] | None = None, targeted: bool = False, cards=(),
    target_ids=(), load_older: bool = False, locate_budget_s=None, meta=None,
    wait_for_turns_fn=wait_for_turns,
) -> tuple[list[dict[str, Any]], str, bool]:
    loop = asyncio.get_running_loop()
    until = min(deadline - 0.1, loop.time() + _FIRST_RENDER_TIMEOUT_SEC)
    dom_meta: dict[str, Any] = {}
    # During load_older, the target RID is above the initial screen; wait for hydration & visible turns first.
    wait_targets = () if load_older else tuple(target_ids or ())
    turns, title = await wait_for_turns_fn(sess, chat_id, until, target_ids=wait_targets, meta=dom_meta)

    ownership = None
    preloaded_records = None
    if targeted or load_older:
        ownership = await asyncio.to_thread(load_chat_turn_ownership, state_dir, chat_id)
        preloaded_records = await asyncio.to_thread(recorded_card_turns, state_dir, chat_id)

    target_recorded_rids: set[str] = set()
    target_recorded_hashes: set[str] = set()
    if load_older:
        target_set = {c for c in cards if c and not c.startswith("turn:")}
        recorded_rids = {rec["rid"] for rec in preloaded_records if rec.get("rid")}
        recorded_hashes = {k for rec in preloaded_records for k in (rec["turn_hash"], rec["content_hash"]) if k}
        if target_set:
            def _in_target(rec: dict[str, Any]) -> bool:
                return rec["task_group_id"] in target_set or bool(
                    target_set.intersection(rec.get("member_cards") or ())
                )

            target_recorded_rids = {
                rec["rid"] for rec in preloaded_records
                if rec.get("rid") and _in_target(rec)
            }
            target_recorded_hashes = {
                k for rec in preloaded_records if _in_target(rec)
                for k in (rec["turn_hash"], rec["content_hash"]) if k
            }
        else:
            target_recorded_rids, target_recorded_hashes = recorded_rids, recorded_hashes
        scroll_cap = max(24, len(preloaded_records) + 12)
        loc_dl = (
            min(loop.time() + float(locate_budget_s), max(loop.time() + 1.0, deadline - 20.0))
            if locate_budget_s is not None else None
        )
        stop_check, has_unrecorded = make_load_older_probes(
            state_dir, chat_id, target_set,
            recorded_rids, recorded_hashes, target_recorded_rids, target_recorded_hashes, ownership,
        )
        turns = await load_older_batches(
            sess, chat_id, turns, deadline, max_batches=3, max_total_scrolls=scroll_cap,
            locate_deadline=loc_dl, stop_check=stop_check, has_unrecorded=has_unrecorded, meta=dom_meta,
        )

    dom_rid_order = list(dict.fromkeys(
        tid for t in turns if (tid := resolve_turn_identity_key(t, chat_id=chat_id))
    ))
    if targeted or load_older:
        memberships = await asyncio.to_thread(
            assign_turn_ownership_and_batches, state_dir, chat_id, turns, ownership=ownership,
        )
        at_top = bool(dom_meta.get("at_top", True))
        hit_boundary = bool(dom_meta.get("hit_boundary", False))
        deferred_cards: set[str] = set()
        has_more_map = compute_targeted_has_more(
            chat_id, turns, tuple(cards), at_top, ownership, deferred_out=deferred_cards,
        )
        if cards or target_ids:
            turns = _filter_requested_turns(chat_id, turns, tuple(cards), target_ids)
        if cards:
            card_set = set(cards)
            memberships = {k: v for k, v in memberships.items() if k in card_set}
        no_progress = bool(dom_meta.get("no_progress")) or (
            load_older and not at_top and not hit_boundary and not any(
                (
                    (rid := normalize_rid(t.get("rid") or t.get("turn_id"), chat_id=chat_id))
                    and rid not in target_recorded_rids
                ) or (
                    not normalize_rid(t.get("rid") or t.get("turn_id"), chat_id=chat_id)
                    and turn_hash_key(state_dir, t) not in target_recorded_hashes
                )
                for t in turns
            )
        )
        if isinstance(meta, dict):
            meta.update(
                at_top=at_top, hit_boundary=hit_boundary, timed_out=bool(dom_meta.get("timed_out")),
                timeout_phase=str(dom_meta.get("timeout_phase") or ""), no_progress=no_progress,
                has_more_history=has_more_map, memberships=memberships, ownership=ownership,
                per_rid_errors=dict(dom_meta.get("per_rid_errors") or {}),
                dom_rid_order=dom_rid_order, deferred_membership=bool(deferred_cards),
            )
        return turns, title, False

    new_turns, found_anchor = slice_new_turns(state_dir, turns, anchors, anchor_rids=anchor_rids)
    if isinstance(meta, dict):
        meta["at_top"] = bool(dom_meta.get("at_top", True))
        meta["found_anchor"] = found_anchor
        meta["per_rid_errors"] = dict(dom_meta.get("per_rid_errors") or {})
        meta["dom_rid_order"] = dom_rid_order
    return new_turns, title, found_anchor


async def try_collect_live_tab(
    port: int, state_dir: Path, anchors: set[str], chat_id: str, deadline: float,
    *, find_live_ws_fn=find_live_chat_ws, cdp_session_cls=CdpSession, collect_fn=collect_turns_from_tab,
    **scope,
) -> tuple[CdpSession, list[dict[str, Any]], str] | None:
    loop = asyncio.get_running_loop()
    ws_url = await find_live_ws_fn(port, chat_id, max(0.2, deadline - loop.time()))
    if not ws_url:
        return None
    sess = cdp_session_cls(ws_url)
    try:
        await sess.connect(timeout=max(0.1, min(2.0, deadline - loop.time())))
        turns, title, found = await collect_fn(
            sess, state_dir, anchors, chat_id, min(deadline, loop.time() + 3.5), **scope,
        )
        req_cards = {c for c in (scope.get("cards") or ()) if c}
        req_rids = {
            normalize_rid(t, chat_id=chat_id) or str(t).strip()
            for t in (scope.get("target_ids") or ())
            if str(t or "").strip()
        }
        if scope.get("targeted") or req_rids:
            got_cards = {turn_display_card(chat_id, t) for t in turns}
            got_rids = {resolve_turn_identity_key(t, chat_id=chat_id) for t in turns}
            cards_ok = (not scope.get("targeted")) or (not req_cards) or (req_cards <= got_cards)
            rids_ok = not req_rids or (req_rids <= got_rids)
            hit_any = bool(
                (req_cards and (req_cards & got_cards))
                or (req_rids and (req_rids & got_rids))
                or (not req_cards and not req_rids)
            )
            if turns and (hit_any or (not scope.get("targeted") and (found or (not anchors and not scope.get("anchor_rids"))))):
                meta = scope.get("meta")
                if isinstance(meta, dict):
                    meta["live_complete"] = bool(cards_ok and rids_ok)
                return sess, turns, title
        elif found or (not anchors and not scope.get("anchor_rids")):
            return sess, turns, title
    except TimeoutError as exc:
        if str(exc) == "target_rid_streaming":
            await close_session(sess)
            raise
        logger.debug("live chat unavailable: %s", exc)
    except Exception as exc:
        logger.debug("live chat unavailable: %s", type(exc).__name__)
    await close_session(sess)
    return None


async def export_canvas_isolated(
    port: int, url: str, cid: str, base: Path, turns: list[dict[str, Any]], deadline: float,
    *, background_tab_fn=background_tab, wait_for_turns_fn=wait_for_turns,
    materialize_canvas_fn=materialize_canvas_files,
) -> None:
    """Open an isolated background tab and relocate Canvas turns strictly by native RID."""
    async with background_tab_fn(port, url, deadline) as sess:
        targets = [
            rid for t in turns
            if (rid := resolve_turn_identity_key(t, chat_id=cid))
        ]
        rendered, _ = await wait_for_turns_fn(
            sess, cid, deadline - 0.6, target_ids=targets, canvas_only=True,
        )
        by_rid: dict[str, int] = {}
        fallback_canvas: list[int] = []
        for rt in rendered:
            if not rt.get("has_canvas"):
                continue
            ridx = rt.get("responseIndex")
            if not isinstance(ridx, int):
                continue
            rt_id = resolve_turn_identity_key(rt, chat_id=cid)
            if rt_id:
                by_rid[rt_id] = ridx
            fallback_canvas.append(ridx)
        ready = []
        for turn in turns:
            tid = resolve_turn_identity_key(turn, chat_id=cid)
            index = by_rid.get(tid) if tid else (fallback_canvas[0] if len(fallback_canvas) == 1 else None)
            if index is not None:
                turn["responseIndex"] = index
                ready.append(turn)
        if ready:
            await materialize_canvas_fn(sess, base, ready, deadline)
