"""Dual-generation Gemini DOM native RID extraction and unified turn settlement checks."""
from __future__ import annotations

import hashlib
import re
from typing import Any

_HEX16_RE = re.compile(r"^[0-9a-f]{16}$", re.IGNORECASE)
_PREFIXED_RID_RE = re.compile(
    r"^(?:model-response-message-contentr_|message-content-id-r_|r_)([0-9a-f]{16})$",
    re.IGNORECASE,
)

# Shared JS fragment embedded into chat_dom_extract._EXTRACT_TURNS_JS.
# Extracts native 16-hex RID across both React and Angular Gemini DOM generations,
# excluding the conversation chat_id root and never crossing turn boundaries.
_DOM_IDENTITY_JS = r"""
    const HEX16_RE = /^[0-9a-f]{16}$/i;
    const PREF_RID_RE = /^(?:model-response-message-contentr_|message-content-id-r_|r_)([0-9a-f]{16})$/i;
    const CHAT_PATH_ID_RE = /(?:^|\/)app\/([A-Za-z0-9_-]{4,160})/i;
    const pageChatId = (() => {
        const m = (location.pathname || '').match(CHAT_PATH_ID_RE);
        return m ? m[1].toLowerCase() : '';
    })();
    const normalizeRid = raw => {
        const s = String(raw || '').trim();
        if (!s) return '';
        const pm = s.match(PREF_RID_RE);
        const hex = pm ? pm[1].toLowerCase() : (HEX16_RE.test(s) ? s.toLowerCase() : '');
        if (!hex || (pageChatId && hex === pageChatId)) return '';
        return hex;
    };
    const ID_USER_SEL = 'user-query, section[data-test-id="user-query"], [data-message-author-role="user"], [data-test-id*="user-query"]';
    const ID_MODEL_SEL = 'model-response, section[data-test-id="model-response"], [data-message-author-role="model"], [data-test-id*="model-response"]';
    const topTurnMatches = (root, sel) => {
        if (!root || !root.querySelectorAll) return [];
        return [...root.querySelectorAll(sel)].filter(n => !n.parentElement?.closest(sel));
    };
    const isSameOrNested = (a, b) => !!(a && b && (a === b || a.contains(b) || b.contains(a)));
    const isSingleTurnContainer = (anc, queryEl, modelEl) => {
        if (!anc || anc === document.body || anc === document.documentElement) return false;
        const users = topTurnMatches(anc, ID_USER_SEL);
        if (users.length > 1) return false;
        if (users.length === 1 && queryEl && !isSameOrNested(users[0], queryEl)) return false;
        const models = topTurnMatches(anc, ID_MODEL_SEL);
        if (models.length > 1) return false;
        if (models.length === 1 && modelEl && !isSameOrNested(models[0], modelEl)) return false;
        return true;
    };
    const nearestHexAncestor = (el, queryEl, modelEl) => {
        let cur = el;
        while (cur && cur !== document.body && cur !== document.documentElement) {
            const rid = normalizeRid(cur.id);
            if (rid) {
                if (!isSingleTurnContainer(cur, queryEl, modelEl)) return null;
                return { el: cur, rid };
            }
            cur = cur.parentElement;
        }
        return null;
    };
    const extractNativeRid = (queryEl, modelEl) => {
        const sources = new Set();
        // 1. React DOM: nearest 16-hex common ancestor <div id="<16hex>"> (both sides must agree).
        const mAnc = modelEl ? nearestHexAncestor(modelEl, queryEl, modelEl) : null;
        const qAnc = queryEl ? nearestHexAncestor(queryEl, queryEl, modelEl) : null;
        if (queryEl && modelEl) {
            if (mAnc && qAnc) {
                if (mAnc.el !== qAnc.el || mAnc.rid !== qAnc.rid) return '';
                sources.add(mAnc.rid);
            }
        } else if (mAnc) {
            sources.add(mAnc.rid);
        }
        // 2. Angular DOM: .conversation-container[id], model-response-message-contentr_<rid>, message-content-id-r_<rid>.
        const convEl = (modelEl || queryEl)?.closest?.('.conversation-container[id]');
        if (convEl && isSingleTurnContainer(convEl, queryEl, modelEl)) {
            const convRid = normalizeRid(convEl.id);
            if (convRid) sources.add(convRid);
        }
        if (modelEl) {
            const nodes = [
                modelEl,
                ...modelEl.querySelectorAll('[id^="model-response-message-contentr_"], [id^="message-content-id-r_"]'),
            ];
            for (const n of nodes) {
                const r = normalizeRid(n.id);
                if (r) sources.add(r);
            }
        }
        return sources.size === 1 ? [...sources][0] : '';
    };
    const readTurnStatus = modelEl => {
        if (!modelEl) return '';
        const own = (modelEl.getAttribute('data-turn-status') || '').trim().toLowerCase();
        if (own === 'settled' || own === 'streaming') return own;
        const child = modelEl.querySelector('[data-turn-status]');
        if (child) {
            const val = (child.getAttribute('data-turn-status') || '').trim().toLowerCase();
            if (val === 'settled' || val === 'streaming') return val;
        }
        return '';
    };
"""


def normalize_rid(raw: Any, *, chat_id: str = "") -> str:
    """Normalize a 16-hex native Gemini RID (stripping known prefixes), excluding chat_id."""
    text = str(raw or "").strip()
    if not text:
        return ""
    match = _PREFIXED_RID_RE.match(text)
    if match:
        rid = match.group(1).lower()
    elif _HEX16_RE.match(text):
        rid = text.lower()
    else:
        return ""
    clean_chat = str(chat_id or "").strip().lower()
    if clean_chat and rid == clean_chat:
        return ""
    return rid


def normalize_turn_status(raw: Any) -> str:
    """Return 'settled', 'streaming', or '' for a DOM data-turn-status attribute."""
    val = str(raw or "").strip().lower()
    return val if val in ("settled", "streaming") else ""


def has_turn_payload(turn: dict[str, Any]) -> bool:
    """Return True if the turn contains non-empty assistant text, media, or a Canvas."""
    return bool(
        str(turn.get("assistant_text") or "").strip()
        or (turn.get("raw_media") or [])
        or turn.get("has_canvas")
    )


def turn_fingerprint(turn: dict[str, Any], index: int = 0) -> tuple[Any, ...]:
    """Stable per-turn fingerprint built from rid, content hash, media signature, canvas, and status."""
    rid = normalize_rid(turn.get("rid"))
    text_hash = hashlib.sha1(
        str(turn.get("assistant_text") or "").encode("utf-8"),
        usedforsecurity=False,
    ).hexdigest()[:16]
    raw_media = turn.get("raw_media") or []
    media_sig = tuple(
        (str(m.get("role") or ""), str(m.get("src") or "").partition("?")[0])
        for m in raw_media
        if isinstance(m, dict)
    )
    return (
        rid or f"idx:{turn.get('responseIndex', index)}",
        text_hash,
        media_sig,
        bool(turn.get("has_canvas")),
        normalize_turn_status(turn.get("turn_status")),
        bool(turn.get("followed")),
    )


def is_turn_settled(
    turn: dict[str, Any],
    *,
    prev_fp: tuple[Any, ...] | None = None,
    curr_fp: tuple[Any, ...] | None = None,
    canvas_only: bool = False,
) -> bool:
    """Unified turn settlement check shared across first-screen, load_older, targeted, and Canvas paths.

    Rules:
    1. turn_status == 'streaming' ALWAYS blocks settlement (even if fingerprint stabilized).
    2. turn_status == 'settled' with valid payload (text, media, or canvas) confirms immediately.
    3. Without turn_status: requires non-pending, valid payload, and consecutive identical fingerprints.
    """
    if not isinstance(turn, dict):
        return False
    if canvas_only and not turn.get("has_canvas"):
        return False
    status = normalize_turn_status(turn.get("turn_status"))
    if status == "streaming":
        return False
    if status == "settled":
        return has_turn_payload(turn)
    if turn.get("pending"):
        return False
    if not has_turn_payload(turn):
        return False
    return prev_fp is not None and curr_fp is not None and prev_fp == curr_fp


def resolve_turn_identity_key(turn: dict[str, Any], *, chat_id: str = "") -> str:
    """Return normalized native RID if present, else explicit non-empty turn_id (for legacy compatibility)."""
    rid = normalize_rid(turn.get("rid"), chat_id=chat_id)
    if rid:
        return rid
    tid = str(turn.get("turn_id") or "").strip()
    norm_tid = normalize_rid(tid, chat_id=chat_id)
    return norm_tid or tid
