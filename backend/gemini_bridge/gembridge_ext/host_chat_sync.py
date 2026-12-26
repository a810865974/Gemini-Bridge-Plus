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

from .chat_dom_extract import wait_for_turns
from .chat_transcripts import (
    bind_late_groups, compute_turn_hash, pending_turns, recent_turn_hashes,
    storage_turn_hash, upsert_turns,
)
from . import chat_sync_scheduler, chat_sync_store, gemini_chat_probe, gemini_client_state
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


def _epoch_num(tid: str) -> int:
    try:
        return int(tid.partition("@")[2], 36)
    except ValueError:
        return 0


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
        bucket.sort(key=_epoch_num)
    for turn in reversed(turns):
        if turn.get("turn_id") or turn.get("task_group_id"):
            continue
        base_tid = gemini_chat_probe.compute_turn_id(chat_id, turn.get("user_text"))
        bucket = buckets.get(base_tid)
        if bucket:
            turn["turn_id"] = bucket.pop()


async def _collect_turns_from_tab(
    sess: CdpSession, state_dir: Path, anchors: set[str], chat_id: str, deadline: float,
    *, targeted=False, cards=(), target_ids=(),
) -> tuple[list[dict[str, Any]], str, bool]:
    until = min(deadline - 0.1, asyncio.get_running_loop().time() + _FIRST_RENDER_TIMEOUT_SEC)
    turns, title = await wait_for_turns(sess, chat_id, until, target_ids=target_ids)
    if targeted:
        # Match against the whole window before filtering repeated prompts by occurrence.
        await asyncio.to_thread(_assign_turn_groups, state_dir, chat_id, turns, targeted=True)
        epoch_ids = [c[5:] for c in cards if c.startswith("turn:")] if cards else target_ids
        _apply_epoch_targets(chat_id, turns, epoch_ids)
        if cards:
            turns = [t for t in turns if _turn_card(chat_id, t) in cards]
        return turns, title, False
    new_turns, found_anchor = _slice_new_turns(state_dir, turns, anchors)
    return new_turns, title, found_anchor


def _assign_turn_groups(state_dir: Path, chat_id: str, turns: list[dict[str, Any]], *, targeted=False) -> None:
    """Match newest occurrences first. Pending chat is folded transactionally on insert."""
    ctrl = state_dir / "control.sqlite3"
    if not ctrl.is_file():
        return
    floor, pending = (0, []) if targeted else pending_turns(state_dir, chat_id)
    batch = pending + turns
    bases = [gemini_chat_probe.compute_turn_id(chat_id, t.get("user_text")) for t in batch]
    wanted = set(bases) - {""}
    if not wanted:
        return
    candidates: dict[str, list[int]] = {}
    turn_ids = {}
    prefixes = []
    with closing(sqlite3.connect(f"{ctrl.as_uri()}?mode=ro", uri=True, timeout=1.0)) as conn:
        rows = conn.execute("""
            SELECT turn_id, MIN(seq) AS first_seq, MAX(NULLIF(turn_prompt, '')) FROM activity
            WHERE chat_id=? AND turn_id!='' AND turn_id NOT IN
                (SELECT turn_id FROM active_tool_calls WHERE turn_id IS NOT NULL)
            GROUP BY turn_id HAVING MIN(seq)>? ORDER BY first_seq
        """, (chat_id, floor))
        for tid, seq, prompt in rows:
            turn_ids[seq] = tid
            base = tid.partition("@")[0]
            if base in wanted:
                candidates.setdefault(base, []).append(seq)
            cleaned = gemini_chat_probe.clean_turn_prompt(prompt) or ""
            if cleaned.endswith("…") and len(prefix := cleaned[:-1].strip()) >= 20:
                prefixes.append((seq, prefix))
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
    port: int,
    state_dir: Path,
    anchors: set[str],
    chat_id: str,
    deadline: float,
    **scope,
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


def _has_unrecorded_task_groups(state_dir: Path, chat_id: str, *, lookback: int = 20) -> bool:
    """Return True if any recent completed task card (ops_<first_seq>) for chat_id is missing from chat_turns."""
    cid = str(chat_id or "").strip()
    if not cid:
        return True
    ctrl = state_dir / "control.sqlite3"
    if not ctrl.is_file():
        return True
    try:
        with closing(sqlite3.connect(f"{ctrl.as_uri()}?mode=ro", uri=True, timeout=1.0)) as conn:
            has_active = conn.execute(
                """
                SELECT 1 FROM active_tool_calls WHERE turn_id IS NOT NULL
                AND turn_id IN (SELECT DISTINCT turn_id FROM activity WHERE chat_id = ? AND turn_id != '') LIMIT 1
                """,
                (cid,),
            ).fetchone()
            if has_active is not None:
                return False
            rows = conn.execute(
                """
                SELECT MIN(seq) AS first_seq FROM activity WHERE chat_id = ? AND turn_id != ''
                  AND turn_id NOT IN (SELECT turn_id FROM active_tool_calls WHERE turn_id IS NOT NULL)
                GROUP BY turn_id ORDER BY first_seq DESC LIMIT ?
                """,
                (cid, max(1, int(lookback))),
            ).fetchall()
    except Exception:
        return True
    expected = {f"ops_{int(r[0])}" for r in rows if r and r[0] is not None}
    if not expected:
        return False
    transcript_db = state_dir / "chat_transcripts.sqlite3"
    if not transcript_db.is_file():
        return True
    try:
        with closing(sqlite3.connect(f"{transcript_db.as_uri()}?mode=ro", uri=True, timeout=1.0)) as conn:
            have = {
                str(r[0])
                for r in conn.execute(
                    "SELECT DISTINCT task_group_id FROM chat_turns WHERE chat_id = ? AND task_group_id != ''",
                    (cid,),
                ).fetchall()
                if r and r[0]
            }
    except Exception:
        return True
    return not expected.issubset(have)


@asynccontextmanager
async def _background_tab(port, url, deadline):
    loop = asyncio.get_running_loop()
    created = await create_tab(url, port=port, background=True, timeout=min(3.5, max(0.1, deadline - loop.time())))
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
    incomplete = {}
    for t in turns:
        card = _turn_card(cid, t)
        incomplete.setdefault(card, set())
        previous = needs.get(card, "").split(",")
        images = len(t.get("raw_media") or [])
        for part in previous:
            if part.startswith("images=") and part[7:].isdecimal():
                images = max(images, int(part[7:]))
        canvas = t.get("has_canvas") or "canvas" in previous
        if images or canvas or t.get("media"):
            store_key = storage_turn_hash(_turn_key(base, t), str(t.get("turn_id") or ""))
            expected.append((t, card, store_key, images, canvas))
    keys = [key for _, _, key, _, _ in expected]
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
        if images > sum(m.get("kind") != "file" for m in items):
            missing.add(f"images={images}")
        if canvas and not any(m.get("kind") == "file" for m in items):
            missing.add("canvas")
    return {card: ",".join(sorted(kinds)) for card, kinds in incomplete.items() if card}


async def _sync_host_chat_impl(
    state_dir: Path,
    *,
    port: int,
    task_group_id: str,
    timeout_s: float,
    chat_id: str = "",
    chat_title: str = "",
    skip_if_recorded: bool = False,
    targeted: bool = False,
    manual: bool = False,
    jobs=(),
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
    targeted = targeted or manual
    if skip_if_recorded and not targeted and not await asyncio.to_thread(_has_unrecorded_task_groups, state_dir, chat_id):
        return {"ok": True, "skipped": "already_recorded", "chat_id": chat_id, "chat_title": target_title,
                "task_group_id": task_group_id, "inserted": 0, "updated": 0}
    cards = tuple(j["card_id"] for j in jobs) or ((task_group_id,) if task_group_id else ())
    scope = dict(targeted=targeted, cards=cards, target_ids=[j["target_turn_id"] for j in jobs])
    needs = {j["card_id"]: j["reason"] for j in jobs}
    try:
        anchors = set() if targeted else await asyncio.to_thread(recent_turn_hashes, state_dir, chat_id)
        async with AsyncExitStack() as stack:
            live = await _try_collect_live_tab(port, state_dir, anchors, chat_id, deadline, **scope)
            if live is not None:
                sess, turns, title = live
                stack.push_async_callback(_close_session, sess)
            else:
                sess = await stack.enter_async_context(_background_tab(port, chat_url, deadline))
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
            effective_group_id = turns[-1].get("task_group_id", "") if turns else ""
            stats = await asyncio.to_thread(upsert_turns, state_dir, chat_id=chat_id, chat_title=final_title, turns=turns)
            attachments = await _save_attachments(
                state_dir, chat_id, final_title, turns, sess, live is not None, port, chat_url, deadline, needs,
            )
            for card, missing in attachments.items():
                if card not in needs and missing:
                    await asyncio.to_thread(chat_sync_store.mark_card_partial, state_dir, chat_id, card, missing)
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
        **stats,
    }


async def sync_host_chat_once(
    state_dir: Path,
    *,
    task_group_id: str = "",
    chat_id: str = "",
    chat_title: str = "",
    timeout_s: float = _HARD_TIMEOUT_SEC,
    skip_if_recorded: bool = False,
    targeted: bool = False,
    manual: bool = False,
    jobs=(),
) -> dict[str, Any]:
    """Run a single background, focus-free sync of the active host chat."""
    base = Path(state_dir).resolve()
    enabled, port = _is_host_chat_sync_enabled(base)
    if not enabled:
        return {"ok": False, "reason": "disabled"}
    hard_timeout = max(1.0, min(_HARD_TIMEOUT_SEC, float(timeout_s)))
    return await _sync_host_chat_impl(
        base, port=port, task_group_id=task_group_id, timeout_s=hard_timeout,
        chat_id=chat_id, chat_title=chat_title, skip_if_recorded=skip_if_recorded,
        targeted=targeted, manual=manual, jobs=jobs,
    )


def notify_turn_settled(state_dir: Path, *, chat_id: str, chat_title: str = "") -> bool:
    snap = gemini_client_state.get_chat_snapshot(chat_id) or {}
    return chat_sync_scheduler.enqueue_card_sync(
        state_dir, chat_id=chat_id, chat_title=chat_title, target_turn_id=snap.get("turnId", ""), settled=True,
    )


def notify_tool_finished(state_dir: Path, *, chat_id: str, turn_id: str) -> bool:
    return bool(chat_id) and chat_sync_scheduler.enqueue_card_sync(
        state_dir, chat_id=chat_id, target_turn_id=turn_id,
    )


def trigger_host_chat_sync_async(
    state_dir: Path | None,
    *,
    task_group_id: str = "",
    chat_id: str = "",
    chat_title: str = "",
    delay_sec: float = 0.0,
    skip_if_recorded: bool = False,
) -> bool:
    """Preserve the legacy single-flight return value while persisting every card."""
    if state_dir is None:
        return False
    cid = chat_id.strip() or gemini_chat_probe.peek_cached_chat_id()
    try:
        return chat_sync_scheduler.enqueue_card_sync(
            state_dir, chat_id=cid, chat_title=chat_title, card_id=task_group_id, delay_sec=delay_sec,
            manual=bool(task_group_id and not skip_if_recorded),
        )
    except Exception as exc:
        logger.debug("host chat enqueue failed: %s", type(exc).__name__)
        return False
