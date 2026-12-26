"""Background, focus-free host chat transcript collector over port 9223 CDP."""
from __future__ import annotations

import asyncio
from collections import deque
from contextlib import closing
import logging
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Callable
from urllib.parse import urljoin

from .chat_transcripts import (
    bind_late_groups, compute_turn_hash, pending_turns, recent_turn_hashes,
    record_sync_status, upsert_turns,
)
from . import gemini_chat_probe
from .gemini_web.cdp_client import CdpSession, close_tab, create_tab, is_gemini_page_url, list_targets
from .host_chat_media import materialize_canvas_files, materialize_turn_media

logger = logging.getLogger(__name__)

_DEFAULT_HOST_PORT = 9223
_HARD_TIMEOUT_SEC = 15.0
_FIRST_RENDER_TIMEOUT_SEC = 8.0
_SUMMARY_LOCK = threading.Lock()
_SUMMARY_QUEUE: deque[tuple[Path, list[int]]] = deque(maxlen=32)
_SUMMARY_MIN_CHARS = 360
_SUMMARY_MAX_TURNS = 3
_GEMINI_ORIGIN = "https://gemini.google.com"

_HOST_CHAT_SYNC_LOCK = threading.Lock()
_PENDING: dict[str, dict[str, tuple[str, str, str, float, bool]]] = {}
_HOST_CHAT_SYNC_HOOK: Callable[[Path, str], Any] | None = None

_ACTIVE_CHAT_JS = r"""
(() => {
    if (document.visibilityState !== 'visible') return null;
    return { fullUrl: location.href, title: document.title || '' };
})()
"""

_EXTRACT_TURNS_JS = r"""
(() => {
    const visible = el => !!(el && el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden');
    const isThought = el => !!(el && el.closest && el.closest('model-thoughts, .thoughts-container, [data-test-id*="thought"]'));
    const STOP_SEL = 'button.stop-button, button[aria-label*="Stop response" i], button[aria-label*="停止回答"]';
    const SPIN_SEL = 'mat-spinner, mat-progress-bar, [role="progressbar"]';
    const PENDING_RE = /正在深入思考[…\.]{1,3}|Deep thinking[…\.]{1,3}/i;
    const pageGenerating = [...document.querySelectorAll(STOP_SEL)].some(visible);

    const SKIP_SEL = 'button, mat-icon, [aria-hidden="true"], model-thoughts, .thoughts-container, [data-test-id*="thought"], style, script, svg';
    const extractFormattedText = (root, preserveNewlines = false) => {
        if (!root) return '';
        let buf = '';
        const ensureNl = n => {
            if (!buf || /(?:^|\n)[ \t]*(?:- |\d+\. )$/.test(buf)) return;
            const m = buf.match(/\n+$/);
            const cur = m ? m[0].length : 0;
            if (cur < n) buf += '\n'.repeat(n - cur);
        };
        const walk = (node, depth, preWs) => {
            if (!node) return;
            if (node.nodeType === 3) {
                const raw = (node.nodeValue || '').replace(/\r\n?/g, '\n');
                if (!raw) return;
                if (preWs) {
                    if (!raw.trim() && (!buf || buf.endsWith('\n'))) return;
                    buf += raw;
                    return;
                }
                let txt = raw.replace(/[ \t\n]+/g, ' ');
                if (!buf || buf.endsWith('\n') || /[ \t]$/.test(buf)) txt = txt.replace(/^ /, '');
                if (txt) buf += txt;
                return;
            }
            if (node.nodeType !== 1) return;
            if (node.matches && node.matches(SKIP_SEL)) return;
            const tag = node.tagName.toLowerCase();
            if (tag === 'br') { buf += '\n'; return; }
            if (tag === 'pre') {
                const code = (node.textContent || '').replace(/\r\n?/g, '\n').replace(/^\n+|\n+$/g, '');
                if (code) { ensureNl(2); buf += code; ensureNl(2); }
                return;
            }
            if (tag === 'blockquote') {
                const bqParts = [];
                for (const ch of node.childNodes) {
                    const s = extractFormattedText(ch, preWs);
                    if (s) bqParts.push(s);
                }
                const inner = bqParts.join('\n');
                if (inner) {
                    ensureNl(2);
                    buf += inner.split('\n').map(l => (l ? '> ' + l : '>')).join('\n');
                    ensureNl(2);
                }
                return;
            }
            if (tag === 'ul' || tag === 'ol') {
                const indent = '  '.repeat(depth);
                let idx = tag === 'ol' ? (parseInt(node.getAttribute('start'), 10) || 1) : 0;
                for (const ch of node.childNodes) {
                    if (ch.nodeType !== 1 || ch.tagName.toLowerCase() !== 'li') { walk(ch, depth, preWs); continue; }
                    ensureNl(1);
                    buf += tag === 'ol' ? `${indent}${idx++}. ` : `${indent}- `;
                    let lead = true;
                    for (const sub of ch.childNodes) {
                        const st = (sub.textContent || '').trim();
                        if (lead && st) { lead = false; if (/^(?:\d+\.|[•·\-*])$/.test(st)) continue; }
                        walk(sub, depth + 1, preWs);
                    }
                }
                ensureNl(1);
                return;
            }
            if (/^h[1-6]$/.test(tag)) {
                ensureNl(2);
                for (const ch of node.childNodes) walk(ch, depth, preWs);
                ensureNl(2);
                return;
            }
            if (tag === 'p' || tag === 'div' || tag === 'section' || tag === 'article' || tag === 'tr') {
                const gap = (tag === 'p' && depth === 0) ? 2 : 1;
                ensureNl(gap);
                for (const ch of node.childNodes) walk(ch, depth, preWs);
                ensureNl(gap);
                return;
            }
            if (tag === 'td' || tag === 'th') {
                if (buf && !buf.endsWith('\n') && !buf.endsWith('\t')) buf += '\t';
                for (const ch of node.childNodes) walk(ch, depth, preWs);
                return;
            }
            for (const ch of node.childNodes) walk(ch, depth, preWs);
        };
        walk(root, 0, preserveNewlines);
        return buf.replace(/[ \t]+\n/g, '\n').replace(/\n{3,}/g, '\n\n').replace(/^\n+/, '').replace(/\s+$/, '');
    };
    const readUser = el => {
        if (!el) return '';
        const body = el.querySelector('.query-text, [data-test-id="user-query-content"], .user-query-bubble-with-background') || el;
        return extractFormattedText(body, true).replace(/^(?:你说|You said)\s*\n+/i, '').trim();
    };

    const readModel = el => {
        if (!el) return '';
        const candidates = [...el.querySelectorAll(
            'message-content .markdown, message-content, .model-response-text, .markdown'
        )].filter(n => !isThought(n));
        const target = candidates.find(visible) || candidates[0];
        if (target) {
            const txt = extractFormattedText(target);
            if (txt) return txt;
        }
        return extractFormattedText(el);
    };

    const isPendingModel = (el, body, images) => {
        if (!el) return true;
        if ([...el.querySelectorAll(STOP_SEL)].some(visible)) return true;
        if ([...el.querySelectorAll(SPIN_SEL)].some(visible)) return true;
        if (!body) return !images.length;
        if (PENDING_RE.test(body) && body.length < 40) return true;
        return false;
    };

    const AVATAR_RE = /\b(avatar|profile|user-icon|bard-avatar)\b/i;
    const ICON_SRC_RE = /^(?:data:image\/svg\+xml)|\/icons?\//i;
    const VALID_LAZY_SRC_RE = /^(?:https:\/\/[^/]*googleusercontent\.com\/|blob:|data:image\/(?:png|jpeg|jpg|webp);)/i;
    const readImages = (el, role) => {
        if (!el) return [];
        const seen = new Set();
        const out = [];
        for (const img of el.querySelectorAll('img')) {
            if (out.length >= 4) break;
            if (isThought(img)) continue;
            if (img.getAttribute('aria-hidden') === 'true' || img.closest('[aria-hidden="true"]')) continue;
            const cls = `${img.className || ''} ${img.getAttribute('alt') || ''} ${img.parentElement?.className || ''}`;
            if (AVATAR_RE.test(cls)) continue;
            const src = (img.currentSrc || img.getAttribute('src') || '').trim();
            if (!src || seen.has(src) || ICON_SRC_RE.test(src)) continue;
            const rect = img.getBoundingClientRect ? img.getBoundingClientRect() : { width: 0, height: 0 };
            const natW = img.naturalWidth || 0;
            const natH = img.naturalHeight || 0;
            const renW = rect.width || 0;
            const renH = rect.height || 0;
            const hasNat = natW > 0 || natH > 0;
            const hasRen = renW > 0 || renH > 0;
            if (hasNat && (natW < 48 || natH < 48)) continue;
            if (hasRen && (renW < 48 || renH < 48)) continue;
            if (!hasNat && !hasRen && !VALID_LAZY_SRC_RE.test(src)) continue;
            const w = Math.round(natW || renW);
            const h = Math.round(natH || renH);
            seen.add(src);
            out.push({
                role,
                src,
                alt: String(img.getAttribute('alt') || '').trim().slice(0, 200),
                width: w || null,
                height: h || null,
            });
        }
        return out;
    };

    const pairs = [];
    const legacyNodes = [...document.querySelectorAll('user-query, model-response')];
    const reactSel = '[data-message-author-role="user"], [data-message-author-role="model"], '
        + '[data-test-id*="user-query"], [data-test-id*="model-response"]';
    const nodes = legacyNodes.length ? legacyNodes : [...document.querySelectorAll(reactSel)]
        .filter(n => !n.parentElement?.closest(reactSel));
    let user = '', media = [];
    for (const node of nodes) {
        const role = (node.getAttribute('data-message-author-role') || '').toLowerCase();
        const tid = (node.getAttribute('data-test-id') || '').toLowerCase();
        if (node.matches('user-query') || role === 'user' || tid.includes('user-query')) {
            user = readUser(node);
            media = readImages(node, 'user');
        } else {
            const body = readModel(node);
            const images = readImages(node, 'assistant');
            pairs.push({ responseIndex: pairs.length, user_text: user, assistant_text: body, raw_media: [...media, ...images],
                pending: isPendingModel(node, body, images) });
            user = '';
            media = [];
        }
    }

    if (pageGenerating && pairs.length > 0) {
        pairs[pairs.length - 1].pending = true;
    }
    const settled = pairs.filter(p => !p.pending).map(({pending, ...turn}) => turn);

    const title = (document.title || '').replace(/\s*-\s*Google Gemini\s*$/i, '').trim();
    return {
        url: location.href,
        generating: pageGenerating || !!pairs.at(-1)?.pending,
        title,
        turns: settled,
    };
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
        key = turn.get("image_key") or compute_turn_hash(
            turn.get("user_text", ""), turn.get("assistant_text", ""), state_dir=state_dir,
        )
        if key in anchors:
            return turns[idx + 1:], True
    return turns, False


def _snapshot_turns(snap: dict[str, Any], chat_id: str) -> list[dict[str, Any]]:
    url = str(snap.get("url") or "")
    if not is_gemini_page_url(url) or gemini_chat_probe.parse_gemini_chat_url(url) != chat_id:
        raise ValueError("chat_identity_mismatch")
    turns = [t for t in snap.get("turns", []) if isinstance(t, dict)]
    for turn in turns:
        if not turn.get("assistant_text") and turn.get("raw_media"):
            sources = [str(m.get("src") or "").partition("?")[0] for m in turn["raw_media"]]
            turn["image_key"] = compute_turn_hash(turn.get("user_text", ""), " ".join(sources), already_redacted=True)
    return turns


async def _collect_turns_from_tab(
    sess: CdpSession,
    state_dir: Path,
    anchors: set[str],
    chat_id: str,
    deadline: float,
) -> tuple[list[dict[str, Any]], str, bool]:
    loop = asyncio.get_running_loop()
    turns: list[dict[str, Any]] = []
    page_title = ""

    # Wait briefly for initial DOM render (tight cap so dead pages fail fast).
    render_deadline = min(deadline - 0.1, loop.time() + _FIRST_RENDER_TIMEOUT_SEC)
    while loop.time() < render_deadline:
        snap = await sess.eval(_EXTRACT_TURNS_JS, timeout=max(0.5, min(2.0, deadline - loop.time())))
        if isinstance(snap, dict):
            page_title = str(snap.get("title") or "").strip() or page_title
            if snap.get("turns"):
                turns = _snapshot_turns(snap, chat_id)
                if not snap.get("generating"):
                    break
        await asyncio.sleep(0.25)

    if not turns:
        raise TimeoutError("no_settled_reply")

    new_turns, found_anchor = _slice_new_turns(state_dir, turns, anchors)
    return new_turns, page_title, found_anchor


def _assign_turn_groups(state_dir: Path, chat_id: str, turns: list[dict[str, Any]]) -> None:
    """Match newest occurrences first. Pending chat is folded transactionally on insert."""
    ctrl = state_dir / "control.sqlite3"
    if not ctrl.is_file():
        return
    floor, pending = pending_turns(state_dir, chat_id)
    batch = pending + turns
    bases = [gemini_chat_probe.compute_turn_id(chat_id, t.get("user_text")) for t in batch]
    wanted = set(bases) - {""}
    if not wanted:
        return
    candidates: dict[str, list[int]] = {}
    prefixes = []
    with closing(sqlite3.connect(f"{ctrl.as_uri()}?mode=ro", uri=True, timeout=1.0)) as conn:
        rows = conn.execute("""
            SELECT turn_id, MIN(seq) AS first_seq, MAX(NULLIF(turn_prompt, '')) FROM activity
            WHERE chat_id=? AND turn_id!='' AND turn_id NOT IN
                (SELECT turn_id FROM active_tool_calls WHERE turn_id IS NOT NULL)
            GROUP BY turn_id HAVING MIN(seq)>? ORDER BY first_seq
        """, (chat_id, floor))
        for tid, seq, prompt in rows:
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
            turn.update(task_group_id=f"ops_{boundary}", bind_pending=True)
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
) -> tuple[CdpSession, list[dict[str, Any]], str] | None:
    loop = asyncio.get_running_loop()
    ws_url = await _find_live_chat_ws(port, chat_id, max(0.2, deadline - loop.time()))
    if not ws_url:
        return None
    sess = CdpSession(ws_url)
    try:
        await sess.connect(timeout=max(0.1, min(2.0, deadline - loop.time())))
        turns: list[dict[str, Any]] = []
        page_title = ""
        wait_until = min(deadline - 0.5, loop.time() + 3.5)
        while True:
            snap = await sess.eval(_EXTRACT_TURNS_JS, timeout=max(0.5, min(2.0, deadline - loop.time())))
            if isinstance(snap, dict):
                page_title = str(snap.get("title") or "").strip() or page_title
                if snap.get("turns"):
                    turns = _snapshot_turns(snap, chat_id)
                if not snap.get("generating"):
                    break
            if loop.time() >= wait_until:
                break
            await asyncio.sleep(0.35)
        if not turns:
            await sess.close()
            return None
        new_turns, found_anchor = _slice_new_turns(state_dir, turns, anchors)
        if found_anchor or not anchors:
            return sess, new_turns, page_title
        # Anchor not in live viewport; close session and fall back to background tab.
        await sess.close()
        return None
    except Exception:
        try:
            await asyncio.wait_for(sess.close(), 1)
        except Exception:
            pass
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


async def _sync_host_chat_impl(
    state_dir: Path,
    *,
    port: int,
    task_group_id: str,
    timeout_s: float,
    chat_id: str = "",
    chat_title: str = "",
    skip_if_recorded: bool = False,
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s

    target = await asyncio.wait_for(
        _resolve_target_chat(port, chat_id=chat_id, chat_title=chat_title, timeout_s=min(3.0, timeout_s)),
        timeout=min(3.5, timeout_s),
    )
    if target is None:
        record_sync_status(state_dir, status="error", task_group_id=task_group_id, chat_id=chat_id, reason="no_active_chat")
        return {"ok": False, "reason": "no_active_chat"}
    chat_id, chat_url, target_title = target
    if skip_if_recorded and not await asyncio.to_thread(_has_unrecorded_task_groups, state_dir, chat_id):
        return {"ok": True, "skipped": "already_recorded", "chat_id": chat_id, "chat_title": target_title,
                "task_group_id": task_group_id, "inserted": 0, "updated": 0}
    record_sync_status(state_dir, status="syncing", task_group_id=task_group_id, chat_id=chat_id)
    created_tab_id = ""
    tab_sess = None
    try:
        anchors = await asyncio.to_thread(recent_turn_hashes, state_dir, chat_id)
        live = await _try_collect_live_tab(port, state_dir, anchors, chat_id, deadline)
        if live is not None:
            tab_sess, turns, title = live
        else:
            created = await create_tab(
                chat_url, port=port, background=True, timeout=min(3.5, max(0.1, deadline - loop.time())),
            )
            created_tab_id = str(created.get("id") or "")
            ws_url = str(created.get("webSocketDebuggerUrl") or "")
            if not ws_url or not created_tab_id:
                raise ValueError("missing_tab_identity")
            tab_sess = CdpSession(ws_url)
            await tab_sess.connect(timeout=max(0.1, min(2.5, deadline - loop.time())))
            turns, title, _found_anchor = await asyncio.wait_for(
                _collect_turns_from_tab(tab_sess, state_dir, anchors, chat_id, deadline),
                timeout=max(0.1, deadline - loop.time()),
            )
        final_title = target_title or title
        await asyncio.to_thread(_assign_turn_groups, state_dir, chat_id, turns)
        if task_group_id and len(turns) == 1 and not turns[0].get("task_group_id"):
            turns[0].update(task_group_id=task_group_id, bind_pending=True)
        effective_group_id = turns[-1].get("task_group_id", "") if turns else task_group_id
        stats = await asyncio.to_thread(upsert_turns, state_dir, chat_id=chat_id, chat_title=final_title, turns=turns)
        if turns:
            captures = [(materialize_turn_media, 6.0)]
            if live is None:
                captures.append((materialize_canvas_files, 5.0))
            for capture, budget in captures:
                now = loop.time()
                remaining = min(budget, deadline - now)
                if remaining <= 0.5:
                    break
                try:
                    await asyncio.wait_for(capture(tab_sess, state_dir, turns, now + remaining), remaining)
                except Exception as exc:
                    logger.debug("chat media skipped: %s", type(exc).__name__)
            try:
                media = [t for t in turns if t.get("media")]
                if media:
                    await asyncio.to_thread(upsert_turns, state_dir, chat_id=chat_id, chat_title=final_title, turns=media)
            except Exception as exc:
                logger.debug("chat media persistence skipped: %s", type(exc).__name__)
    except Exception as exc:
        record_sync_status(state_dir, status="error", task_group_id=task_group_id, chat_id=chat_id,
                           reason=type(exc).__name__)
        return {"ok": False, "reason": type(exc).__name__, "chat_id": chat_id}
    finally:
        if tab_sess is not None:
            try:
                await asyncio.wait_for(tab_sess.close(), 1)
            except Exception as exc:
                logger.debug("chat session close failed: %s", type(exc).__name__)
        if created_tab_id:
            try:
                await close_tab(created_tab_id, port=port, timeout=2.0)
            except Exception as exc:
                logger.debug("chat tab close failed: %s", type(exc).__name__)

    record_sync_status(state_dir, status="done", task_group_id=effective_group_id, chat_id=chat_id)
    if stats["inserted_ids"]:
        _trigger_chat_summary_async(state_dir, stats["inserted_ids"])
    return {
        "ok": True,
        "chat_id": chat_id,
        "chat_title": final_title,
        "task_group_id": effective_group_id,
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
) -> dict[str, Any]:
    """Run a single background, focus-free sync of the active host chat."""
    base = Path(state_dir).resolve()
    enabled, port = _is_host_chat_sync_enabled(base)
    if not enabled:
        return {"ok": False, "reason": "disabled"}
    hard_timeout = max(1.0, min(_HARD_TIMEOUT_SEC, float(timeout_s)))
    try:
        return await _sync_host_chat_impl(
            base, port=port, task_group_id=task_group_id, timeout_s=hard_timeout,
            chat_id=chat_id, chat_title=chat_title, skip_if_recorded=skip_if_recorded,
        )
    except Exception as exc:
        record_sync_status(base, status="error", task_group_id=task_group_id, chat_id=chat_id, reason=type(exc).__name__)
        raise


def _run_host_chat_sync(
    base: Path,
    *,
    task_group_id: str,
    chat_id: str = "",
    chat_title: str = "",
    skip_if_recorded: bool = False,
) -> None:
    hook = _HOST_CHAT_SYNC_HOOK
    if hook is not None:
        hook(base, task_group_id)
        return
    asyncio.run(
        sync_host_chat_once(
            base,
            task_group_id=task_group_id,
            chat_id=chat_id,
            chat_title=chat_title,
            skip_if_recorded=skip_if_recorded,
        )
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
    """Non-blocking single-flight trigger for background host chat transcript sync."""
    if state_dir is None:
        return False
    base = Path(state_dir).resolve()
    try:
        enabled, _ = _is_host_chat_sync_enabled(base)
    except Exception:
        return False
    if not enabled:
        return False

    dir_key = str(base)
    cached = gemini_chat_probe.peek_cached_chat_id() if not chat_id else ""
    cid = chat_id.strip()
    due = time.monotonic() + max(0.0, min(30.0, float(delay_sec or 0.0)))
    first = (task_group_id, cid, chat_title, due, bool(skip_if_recorded))

    def _worker() -> None:
        job = first
        while True:
            group, target, title, when, skip_rec = job
            try:
                time.sleep(max(0.0, when - time.monotonic()))
                _run_host_chat_sync(
                    base,
                    task_group_id=group,
                    chat_id=target,
                    chat_title=title,
                    skip_if_recorded=skip_rec,
                )
            except Exception as exc:
                logger.debug("host chat sync failed: %s", type(exc).__name__)
            with _HOST_CHAT_SYNC_LOCK:
                pending = _PENDING[dir_key]
                if not pending:
                    del _PENDING[dir_key]
                    return
                job = pending.pop(min(pending, key=lambda k: pending[k][3]))

    with _HOST_CHAT_SYNC_LOCK:
        if dir_key in _PENDING:
            queue = _PENDING[dir_key]
            key = cid or cached or task_group_id
            previous = queue.get(key)
            if not previous:
                queue[key] = first
            else:
                merged_skip = bool(previous[4] and skip_if_recorded)
                if (cid and not previous[1]) or (bool(cid) == bool(previous[1]) and previous[3] <= due):
                    queue[key] = (task_group_id, cid, chat_title, due, merged_skip)
                elif previous[4] != merged_skip:
                    queue[key] = (previous[0], previous[1], previous[2], previous[3], merged_skip)
            return False
        _PENDING[dir_key] = {}
        try:
            threading.Thread(target=_worker, name="host-chat-sync", daemon=True).start()
        except Exception:
            del _PENDING[dir_key]
            return False
    return True
