"""Read-only Gemini turn extraction and per-response completion checks."""
from __future__ import annotations

import asyncio
import inspect
import time
from typing import Any

from . import gemini_chat_probe
from .chat_dom_identity import (
    _DOM_IDENTITY_JS,
    is_turn_settled,
    normalize_rid,
    normalize_turn_status,
    resolve_turn_identity_key,
    turn_fingerprint,
)
from .chat_transcripts import compute_turn_hash
from .gemini_web.cdp_client import is_gemini_page_url

_DOM_SHARED_JS = r"""
    const visible = el => !!(el && el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden');
    const SPIN_SEL = 'mat-spinner, mat-progress-bar, [role="progressbar"]';
    const findScroller = anchorNode => {
        const modern = [...document.querySelectorAll('div.base-ui-disable-scrollbar')]
            .filter(el => el.getBoundingClientRect().width > 400);
        if (modern.length) {
            return modern.find(el => el.scrollHeight > el.clientHeight + 4) || modern[0];
        }
        const legacy = document.querySelector(
            'infinite-scroller.chat-history, [data-test-id="chat-history-container"], .chat-history-scroll-container'
        );
        if (legacy) return legacy;
        const msg = anchorNode || document.querySelector(
            'user-query, model-response, [data-message-author-role="user"], [data-test-id*="user-query"]'
        );
        let cur = msg?.parentElement;
        while (cur && cur !== document.body && cur !== document.documentElement) {
            const st = getComputedStyle(cur);
            if (/(auto|scroll|overlay)/.test(st.overflowY) && cur.getBoundingClientRect().width > 400
                && cur.scrollHeight > cur.clientHeight + 4) return cur;
            cur = cur.parentElement;
        }
        return document.scrollingElement || document.documentElement;
    };
    const hasTopLoader = scroller => !!(scroller && (
        scroller.querySelector('[data-test-id*="load-more"], [data-test-id*="history-loading"], .loading-history-spinner')
        || [...scroller.querySelectorAll(SPIN_SEL)].some(
            el => visible(el) && !el.closest('model-response, [data-message-author-role="model"], [data-test-id*="model-response"]')
        )
    ));
"""

_EXTRACT_TURNS_JS = "(() => {\n" + _DOM_SHARED_JS + _DOM_IDENTITY_JS + r"""
    const isThought = el => !!(el && el.closest && el.closest('model-thoughts, .thoughts-container, [data-test-id*="thought"]'));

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

    const buttons = 'button,[role="button"]';
    const labels = el => [el.getAttribute('aria-label'), el.title, el.innerText]
        .map(s => (s || '').trim().toLowerCase());
    const hasButton = (el, pattern, test = () => true) => !!el && [...el.querySelectorAll(buttons)]
        .some(b => labels(b).some(s => pattern.test(s)) && test(b));
    const thinking = '.thinking-header:not(.done),thinking-header:not(.done)';
    const unfinished = el => el && (el.matches(thinking) || el.querySelector(thinking));
    const reactSel = '[data-message-author-role="user"], [data-message-author-role="model"], '
        + '[data-test-id*="user-query"], [data-test-id*="model-response"]';
    const blocked = (el, query) => Boolean(el.querySelector(thinking)
        || [el.previousElementSibling, el.nextElementSibling].some(n =>
            n && !n.matches('model-response,user-query,' + reactSel) && unfinished(n))
        || hasButton(query, /^(修改|edit|edit prompt)$/, b => b.disabled || b.hasAttribute('disabled')
            || b.classList.contains('mat-mdc-button-disabled'))
        || [...el.querySelectorAll(SPIN_SEL)].some(visible));
    const canvas = 'immersive-entry-chip,canvas-entry-chip,[data-test-id*="canvas-card"],.canvas-card';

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

    const readResponseId = el => {
        if (!el) return '';
        const attrs = ['data-response-id', 'data-candidate-id', 'data-draft-id'];
        for (const attr of attrs) {
            const own = (el.getAttribute(attr) || '').trim();
            if (own) return own;
        }
        const child = el.querySelector('[data-response-id], [data-candidate-id], [data-draft-id]');
        if (child) {
            for (const attr of attrs) {
                const val = (child.getAttribute(attr) || '').trim();
                if (val) return val;
            }
        }
        return '';
    };

    const pairs = [];
    const legacyNodes = [...document.querySelectorAll('user-query, model-response')];
    const nodes = legacyNodes.length ? legacyNodes : [...document.querySelectorAll(reactSel)]
        .filter(n => !n.parentElement?.closest(reactSel));
    let user = '', media = [], query = null;
    for (const node of nodes) {
        const role = (node.getAttribute('data-message-author-role') || '').toLowerCase();
        const tid = (node.getAttribute('data-test-id') || '').toLowerCase();
        if (node.matches('user-query') || role === 'user' || tid.includes('user-query')) {
            query = node;
            user = readUser(node);
            media = readImages(node, 'user');
            const prompt = user.replace(/^(?:@(?:Gemini Bridge(?: Plus)?|ArcPilot|LocalPilot)\s*)+/i, '').trim();
            const choice = /^(拒绝|不允许|允许一次|始终允许|允许|allow once|always allow|allow|deny|don't allow)$/i;
            if (pairs.length && (media.length || (prompt && !choice.test(prompt)))) pairs.at(-1).followed = true;
        } else {
            const body = readModel(node);
            const images = readImages(node, 'assistant');
            const has_canvas = !!node.querySelector(canvas) || hasButton(node, /\bcanvas\b|画布/i);
            const rid = extractNativeRid(query, node);
            const turn_status = readTurnStatus(node);
            const response_id = readResponseId(node);
            pairs.push({
                rid,
                response_id,
                responseIndex: pairs.length,
                user_text: user,
                assistant_text: body,
                raw_media: [...media, ...images],
                has_canvas,
                turn_status,
                pending: turn_status === 'streaming' || blocked(node, query) || (!body && !images.length && !has_canvas),
                followed: false,
            });
            user = '';
            media = [];
            query = null;
        }
    }
    const scroller = findScroller(nodes[0]);
    const canScrollUp = !!(scroller && scroller.scrollHeight > scroller.clientHeight + 4 && scroller.scrollTop > 2);
    const hydrated = Boolean(
        nodes.length
        || document.querySelector(
            'infinite-scroller.chat-history, [data-test-id="chat-history-container"], '
            + '.chat-history-scroll-container, rich-textarea, [contenteditable="true"]'
        )
    );
    const title = (document.title || '').replace(/\s*-\s*Google Gemini\s*$/i, '').trim();
    return {url: location.href, title, turns: pairs, at_top: !canScrollUp && !hasTopLoader(scroller), hydrated};
})()
"""

_SCROLL_OLDER_JS = "(() => {\n" + _DOM_SHARED_JS + r"""
    const scroller = findScroller();
    if (!scroller) return {scrolled: false, atTop: true};
    const topLoader = hasTopLoader(scroller);
    const beforeTop = scroller.scrollTop || 0;
    const beforeHeight = scroller.scrollHeight || 0;
    if (beforeHeight <= scroller.clientHeight + 4 && beforeTop <= 2) {
        if (topLoader) {
            scroller.scrollTop = 0;
            scroller.dispatchEvent(new Event('scroll', {bubbles: true}));
            return {scrolled: false, atTop: false, hasTopLoader: true, scrollTop: beforeTop, scrollHeight: beforeHeight};
        }
        return {scrolled: false, atTop: true, scrollTop: beforeTop, scrollHeight: beforeHeight};
    }
    scroller.scrollTop = 0;
    scroller.dispatchEvent(new Event('scroll', {bubbles: true}));
    return {scrolled: true, atTop: false, beforeTop, scrollTop: scroller.scrollTop, scrollHeight: scroller.scrollHeight};
})()
"""


def _snapshot_turns(snap: dict[str, Any], chat_id: str) -> list[dict[str, Any]]:
    url = str(snap.get("url") or "")
    if not is_gemini_page_url(url) or gemini_chat_probe.parse_gemini_chat_url(url) != chat_id:
        raise ValueError("chat_identity_mismatch")
    turns = [t for t in snap.get("turns", []) if isinstance(t, dict)]
    snap_ts = time.time()
    for turn in turns:
        if not turn.get("sampled_ts"):
            turn["sampled_ts"] = snap_ts
        norm_rid = normalize_rid(turn.get("rid"), chat_id=chat_id)
        if norm_rid:
            turn["rid"] = norm_rid
            if not turn.get("turn_id"):
                turn["turn_id"] = norm_rid
        elif "rid" in turn:
            turn["rid"] = ""
        if "turn_status" in turn:
            turn["turn_status"] = normalize_turn_status(turn.get("turn_status"))
        if not turn.get("assistant_text") and turn.get("raw_media"):
            sources = [str(m.get("src") or "").partition("?")[0] for m in turn["raw_media"]]
            turn["image_key"] = compute_turn_hash(turn.get("user_text", ""), " ".join(sources), already_redacted=True)
    return turns


def _turn_slot_key(turn: dict[str, Any], index: int, chat_id: str) -> Any:
    rid = normalize_rid(turn.get("rid"), chat_id=chat_id)
    if rid:
        return ("rid", rid)
    return ("idx", turn.get("responseIndex", index), turn.get("user_text", ""))


def _normalize_target_ids(target_ids: Any, chat_id: str) -> set[str]:
    out: set[str] = set()
    for raw in target_ids or ():
        text = str(raw or "").strip()
        if not text:
            continue
        out.add(normalize_rid(text, chat_id=chat_id) or text)
    return out


def _compute_per_rid_errors(
    wanted: set[str],
    settled_ids: set[str],
    visible_by_id: dict[str, list[dict[str, Any]]],
) -> dict[str, str]:
    errors: dict[str, str] = {}
    for tid in sorted(wanted):
        if tid in settled_ids:
            continue
        errors[tid] = "turn_still_streaming" if tid in visible_by_id else "target_rid_not_visible"
    return errors


async def wait_for_turns(sess, chat_id, deadline, *, target_ids=(), canvas_only=False, meta=None):
    """Confirm each response independently using native RID, data-turn-status, or fingerprint stability."""
    loop = asyncio.get_running_loop()
    previous: dict[Any, tuple[Any, ...]] = {}
    title = ""
    wanted = _normalize_target_ids(target_ids, chat_id)
    settled: list[dict[str, Any]] = []
    last_settled: list[dict[str, Any]] = []
    last_settled_ids: set[str] = set()
    last_visible_by_id: dict[str, list[dict[str, Any]]] = {}
    at_top = True
    saw_hydrated = False
    last_target_streaming = False
    last_target_visible = False
    ready = False

    while (remaining := deadline - loop.time()) > 0:
        snap = await sess.eval(_EXTRACT_TURNS_JS, timeout=min(2.0, remaining))
        current: dict[Any, tuple[Any, ...]] = {}
        settled = []
        if isinstance(snap, dict):
            turns_raw = snap.get("turns") or []
            if snap.get("hydrated") or turns_raw:
                saw_hydrated = True
            if turns_raw:
                at_top = bool(snap.get("at_top", True))
                turns = _snapshot_turns(snap, chat_id)
                title = str(snap.get("title") or "").strip() or title
                visible_by_id: dict[str, list[dict[str, Any]]] = {}
                settled_ids: set[str] = set()
                for index, turn in enumerate(turns):
                    tid = resolve_turn_identity_key(turn, chat_id=chat_id)
                    if tid:
                        visible_by_id.setdefault(tid, []).append(turn)
                    status = normalize_turn_status(turn.get("turn_status"))
                    if status == "streaming" or (status != "settled" and turn.get("pending")):
                        continue
                    if canvas_only and not turn.get("has_canvas"):
                        continue
                    key = _turn_slot_key(turn, index, chat_id)
                    fp = turn_fingerprint(turn, index)
                    current[key] = fp
                    if is_turn_settled(turn, prev_fp=previous.get(key), curr_fp=fp, canvas_only=canvas_only):
                        settled.append(turn)
                        if tid:
                            settled_ids.add(tid)
                last_settled = list(settled)
                last_settled_ids = set(settled_ids)
                last_visible_by_id = visible_by_id
                if wanted:
                    last_target_visible = all(tid in visible_by_id for tid in wanted)
                    last_target_streaming = any(
                        normalize_turn_status(t.get("turn_status")) == "streaming" or bool(t.get("pending"))
                        for tid in wanted
                        for t in visible_by_id.get(tid, ())
                    )
                    ready = all(tid in settled_ids for tid in wanted)
                else:
                    ready = bool(settled) and (
                        len(settled) == len(turns)
                        or (len(settled) == len(current) and all(t.get("followed") for t in settled))
                    )
                if settled and ready:
                    break
        previous = current
        await asyncio.sleep(max(0.0, min(0.25, deadline - loop.time())))

    per_rid_errors = _compute_per_rid_errors(wanted, last_settled_ids, last_visible_by_id) if wanted else {}
    if not ready and wanted and last_settled and (wanted & last_settled_ids):
        if isinstance(meta, dict):
            meta.update(at_top=at_top, hydrated=saw_hydrated, per_rid_errors=per_rid_errors)
        return last_settled, title

    if not ready or not settled:
        if not saw_hydrated:
            err = "page_not_hydrated"
        elif wanted and last_target_streaming:
            err = "target_rid_streaming"
        elif wanted and not last_target_visible:
            err = "target_rid_not_visible"
        else:
            err = "no_settled_reply"
        if isinstance(meta, dict):
            meta.update(at_top=at_top, hydrated=saw_hydrated, error=err, per_rid_errors=per_rid_errors)
        raise TimeoutError(err)

    if isinstance(meta, dict):
        meta["at_top"] = at_top
        meta["hydrated"] = saw_hydrated
        meta["per_rid_errors"] = {}
    return settled, title


def _turn_merge_key(turn: dict[str, Any]) -> str:
    rid = normalize_rid(turn.get("rid"))
    if rid:
        return f"rid:{rid}"
    return str(turn.get("image_key") or compute_turn_hash(
        turn.get("user_text", ""), turn.get("assistant_text", ""), already_redacted=True,
    ))


_OLDER_BATCH_WAIT_SEC = 4.0


def _valid_resp_index(turn: dict[str, Any]) -> int | None:
    idx = turn.get("responseIndex")
    return idx if isinstance(idx, int) and not isinstance(idx, bool) else None


def _overlap_delta(older_turn: dict[str, Any], exist_turn: dict[str, Any], fallback: int) -> int:
    o_idx = _valid_resp_index(older_turn)
    e_idx = _valid_resp_index(exist_turn)
    return (o_idx - e_idx) if (o_idx is not None and e_idx is not None) else fallback


def _shift_response_indices(turns: list[dict[str, Any]], delta: int) -> list[dict[str, Any]]:
    if delta == 0:
        return list(turns)
    out: list[dict[str, Any]] = []
    for turn in turns:
        idx = _valid_resp_index(turn)
        if idx is not None and idx + delta >= 0:
            out.append({**turn, "responseIndex": idx + delta})
        else:
            out.append(turn)
    return out


def merge_turn_batches(older_batch: list[dict[str, Any]], existing: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    """Merge an earlier DOM batch before existing turns, keeping fresher DOM indices."""
    if not older_batch:
        return list(existing), False
    if not existing:
        return list(older_batch), True
    older_keys = [_turn_merge_key(t) for t in older_batch]
    exist_keys = [_turn_merge_key(t) for t in existing]
    max_k = min(len(older_keys), len(exist_keys))
    for k in range(max_k, 0, -1):
        if older_keys[-k:] == exist_keys[:k]:
            added_len = len(older_batch) - k
            delta = _overlap_delta(older_batch[-1], existing[k - 1], added_len)
            tail = _shift_response_indices(existing[k:], delta)
            return list(older_batch) + tail, added_len > 0
    prefix = list(older_batch)
    prefix_indices = [idx for t in prefix if (idx := _valid_resp_index(t)) is not None]
    exist_indices = [idx for t in existing if (idx := _valid_resp_index(t)) is not None]
    delta = len(prefix)
    if prefix_indices and exist_indices:
        delta = max(delta, max(prefix_indices) + 1 - min(exist_indices))
    return prefix + _shift_response_indices(existing, delta), True


def _check_unrecorded(callback, added: list[dict[str, Any]], merged: list[dict[str, Any]]) -> bool:
    if callback is None:
        return True
    params = inspect.signature(callback).parameters.values()
    accepts_two = sum(
        p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        for p in params
    ) >= 2 or any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
    return bool(callback(added, merged) if accepts_two else callback(added))


def compute_load_older_budgets(recorded_count: int, *, base_timeout_s: float = 65.0) -> tuple[float, float]:
    """Return (total_timeout_s, locate_budget_s) scaled for deep history, capped at 240s."""
    base = max(1.0, float(base_timeout_s))
    count = max(0, int(recorded_count))
    locate_budget = min(175.0, max(20.0, count * 1.5)) if count >= 12 else 20.0
    total_timeout = min(240.0, base + max(0.0, locate_budget - 20.0))
    return total_timeout, locate_budget


def _filter_settled_older_turns(
    turns: list[dict[str, Any]],
    chat_id: str,
    previous: dict[Any, tuple[Any, ...]],
) -> tuple[list[dict[str, Any]], dict[Any, tuple[Any, ...]]]:
    current: dict[Any, tuple[Any, ...]] = {}
    settled: list[dict[str, Any]] = []
    for idx, turn in enumerate(turns):
        status = normalize_turn_status(turn.get("turn_status"))
        if status == "streaming" or (status != "settled" and turn.get("pending")):
            continue
        key = _turn_slot_key(turn, idx, chat_id)
        fp = turn_fingerprint(turn, idx)
        current[key] = fp
        if is_turn_settled(turn, prev_fp=previous.get(key), curr_fp=fp):
            settled.append(turn)
    return settled, current


async def load_older_batches(
    sess, chat_id: str, initial_turns: list[dict[str, Any]], deadline: float,
    *, max_batches: int = 3, max_total_scrolls: int = 24,
    locate_deadline: float | None = None,
    stop_check=None, has_unrecorded=None, meta=None,
) -> list[dict[str, Any]]:
    """Scroll up until max_batches new unrecorded batches load, boundary hits, or real top."""
    loop = asyncio.get_running_loop()
    merged = list(initial_turns)
    at_top = False
    hit_boundary = bool(stop_check is not None and stop_check(merged))
    timed_out = False
    timeout_phase = ""
    batches_scrolled = 0
    new_batches = 0
    made_scroll_progress = False
    min_collect_sec = 20.0
    target_new = max(1, int(max_batches))
    scroll_cap = max(target_new, int(max_total_scrolls))
    while not hit_boundary and new_batches < target_new and batches_scrolled < scroll_cap:
        if locate_deadline is not None and new_batches == 0:
            phase_deadline = (
                min(deadline, max(locate_deadline, deadline - min_collect_sec))
                if made_scroll_progress
                else min(deadline, locate_deadline)
            )
        else:
            phase_deadline = deadline
        remaining = phase_deadline - loop.time()
        if remaining <= 0.5:
            timed_out = True
            timeout_phase = "locate" if new_batches == 0 else "collect"
            break
        scroll_info = await sess.eval(_SCROLL_OLDER_JS, timeout=min(2.0, remaining))
        batches_scrolled += 1
        if isinstance(scroll_info, dict) and scroll_info.get("atTop"):
            at_top = True
            break
        wait_start = loop.time()
        ideal_until = wait_start + _OLDER_BATCH_WAIT_SEC
        poll_until = min(phase_deadline - 0.1, ideal_until)
        truncated_by_deadline = poll_until < ideal_until - 0.05
        batch_grew = False
        last_snap_at_top: bool | None = None
        prev_fps: dict[Any, tuple[Any, ...]] = {}
        while (rem := poll_until - loop.time()) > 0:
            snap = await sess.eval(_EXTRACT_TURNS_JS, timeout=min(2.0, rem))
            if isinstance(snap, dict) and snap.get("turns"):
                if "at_top" in snap:
                    last_snap_at_top = bool(snap["at_top"])
                turns, prev_fps = _filter_settled_older_turns(_snapshot_turns(snap, chat_id), chat_id, prev_fps)
                candidate, grew = merge_turn_batches(turns, merged)
                if grew:
                    added = candidate[: len(candidate) - len(merged)]
                    merged = candidate
                    batch_grew = True
                    made_scroll_progress = True
                    if _check_unrecorded(has_unrecorded, added, merged):
                        new_batches += 1
                    break
            await asyncio.sleep(max(0.0, min(0.25, poll_until - loop.time())))
        if not batch_grew:
            if not truncated_by_deadline and last_snap_at_top is True:
                at_top = True
            else:
                timed_out = True
                timeout_phase = "locate" if new_batches == 0 else "collect"
            break
        if stop_check is not None and stop_check(merged):
            hit_boundary = True
            break
    no_progress = new_batches == 0 and not at_top and not hit_boundary
    if isinstance(meta, dict):
        meta.update(
            at_top=at_top, hit_boundary=hit_boundary, timed_out=timed_out,
            timeout_phase=timeout_phase, no_progress=no_progress,
            batches_scrolled=batches_scrolled, new_batches=new_batches,
        )
    return merged
