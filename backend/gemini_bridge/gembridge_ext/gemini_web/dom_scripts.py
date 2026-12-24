"""Gemini DOM expressions evaluated in the leased tab."""
from __future__ import annotations

import json
from typing import Literal


# Expressions run in an IIFE. Never keep DOM nodes on the page's global object.
_DOM = """
const visible = e => e && e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
const first = s => [...document.querySelectorAll(s)].find(visible);
const box = first('rich-textarea [contenteditable=true], [role=textbox][contenteditable=true], textarea');
const responses = [...document.querySelectorAll('model-response')];
const last = responses.at(-1);
const downloads = () => [...(last?.querySelectorAll(
    'button[aria-label*="Download" i],button[aria-label*="下载"],button[data-test-id*="download"]'
) || [])].filter(visible);
const ACTION_CARD_SEL = 'remy-confirmation-card-v2, action-card, response-element.no-md';
const _BODY_BLOCKS = new Set(['P', 'DIV', 'LI', 'PRE', 'BLOCKQUOTE', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'TR', 'SECTION', 'ARTICLE']);
const readBodyText = el => {
    if (!el) return '';
    if (!el.querySelector(ACTION_CARD_SEL)) return (el.innerText || '').trim();
    const walk = n => {
        if (!n) return '';
        if (n.nodeType === 3) return n.nodeValue || '';
        if (n.nodeType !== 1) return '';
        if ((n.matches && n.matches(ACTION_CARD_SEL)) || n.tagName === 'SCRIPT' || n.tagName === 'STYLE' || n.tagName === 'NOSCRIPT') return '';
        if (n.tagName === 'BR') return '\\n';
        const cs = getComputedStyle(n);
        if (cs.display === 'none' || cs.visibility === 'hidden') return '';
        let out = '';
        for (const c of n.childNodes) {
            const sub = walk(c);
            if (!sub) continue;
            const isBlk = c.nodeType === 1 && _BODY_BLOCKS.has(c.tagName);
            if (isBlk && out && !out.endsWith('\\n')) out += '\\n';
            out += sub;
            if (isBlk && !out.endsWith('\\n')) out += '\\n';
        }
        return out;
    };
    return walk(el).replace(/\\n{3,}/g, '\\n\\n').trim();
};
const point = e => {
    if (!e || e.disabled || e.getAttribute('aria-disabled') === 'true') return null;
    e.scrollIntoView({block:'center',behavior:'instant'});
    const r = e.getBoundingClientRect(), x = r.x+r.width/2, y = r.y+r.height/2;
    return e.contains(document.elementFromPoint(x,y)) ? {x, y, width: r.width, height: r.height} : null;
};
"""


def _js(body: str) -> str:
    return "(() => {" + _DOM + body + "})()"


_STATE = _js(r"""
const alert = first('[role=alert], .error-message, .response-error')?.innerText || '';
const signIn = !box && (first('a[href*="accounts.google.com/ServiceLogin"], a[href*="accounts.google.com/signin"], button[aria-label="Sign in"], button[aria-label="登录"]')
    || [...document.querySelectorAll('button,a')].some(e => visible(e) && /^(sign in|登录)$/i.test(e.innerText.trim())));
const modeReady = !!first('button[data-test-id="bard-mode-menu-button"], button.input-area-switch');
const sidebarReady = !!first('bard-sidenav, side-navigation-content, [data-test-id="new-chat-button"], [data-test-id="conversation"], nav, [role="navigation"]');
const loadingUi = !!first('mat-spinner, mat-progress-bar, [role="progressbar"]');
const domErrorUi = !!(last && [...last.querySelectorAll('[role="alert"], .error-message, .response-error')].some(visible));
const retryVisible = !!(last && (
    [...last.querySelectorAll(
        'button[aria-label*="Redo" i], button[aria-label*="Regenerate" i], '
        + 'button[aria-label*="重做"], button[aria-label*="重試"], '
        + 'button[aria-label*="重试"], button[aria-label*="重新生成"], '
        + 'button[data-test-id*="regenerate"], button[data-test-id*="redo"]'
    )].some(visible)
    || [...last.querySelectorAll('button:has(mat-icon[fonticon="refresh"])')].some(visible)
));
const isThoughtNode = e => !!e.closest('model-thoughts, .thoughts-container, [data-test-id*="thought"]');
const lastBody = last && [...last.querySelectorAll('message-content .markdown, message-content, .model-response-text, .markdown')]
    .find(e => !isThoughtNode(e) && visible(e));
const lastTextLen = readBodyText(lastBody).length;
const statusEl = last && [...last.querySelectorAll(
    'tool-use-chip, extension-chip, model-thoughts button, .thinking-header, '
    + '[data-test-id*="thinking"], [data-test-id*="extension"], [aria-live="polite"], [role="status"]'
)].find(e => visible(e) && (e.innerText || '').trim());
const statusHint = (statusEl?.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 80);
return {
    url: location.href,
    ready: document.readyState === 'complete' && !!box && location.hostname === 'gemini.google.com',
    stale_page: !!window.__gbPreReload,
    mode_ready: modeReady,
    ui_settled: modeReady && sidebarReady && !loadingUi,
    loading_ui: loadingUi,
    login: location.hostname === 'accounts.google.com',
    sign_in_prompt: !!signIn,
    rate_limited: /rate_limited|too many requests|rate limit|HTTP\s*(403|429)|请求过于频繁|达到.*上限/i.test(alert),
    nonempty: !!(box?.value ?? box?.innerText ?? '').trim(),
    count: responses.length,
    media: last?.querySelectorAll('generated-image, generated-video, .markdown img[src], video, audio').length || 0,
    downloads: downloads().length,
    generating: !!first('button.stop-button, button[aria-label*="Stop response" i], button[aria-label*="停止回答"]'),
    dom_error_ui: domErrorUi,
    retry_visible: retryVisible,
    last_text_len: lastTextLen,
    status_hint: statusHint,
    visibility: document.visibilityState || '',
    viewport: (window.innerWidth || 0) + 'x' + (window.innerHeight || 0)
};
""")


_READ_LAST_DOM_TEXT = _js("""
const isThoughtNode = e => !!e.closest('model-thoughts, .thoughts-container, [data-test-id*="thought"]');
const lastBody = last && [...last.querySelectorAll('message-content .markdown, message-content, .model-response-text, .markdown')]
    .find(e => !isThoughtNode(e) && visible(e));
return readBodyText(lastBody);
""")
_MENU = r"""
const trigger = first('button[data-test-id="bard-mode-menu-button"], button.input-area-switch');
const items = role => [...document.querySelectorAll('gem-menu-item[role="'+role+'"]')].filter(visible);
const lines = e => (e.innerText || e.getAttribute('aria-label') || '').split(/\n+/)
    .map(s => s.trim()).filter(s => s && !/^(check|lock|arrow_right)$/.test(s));
const thinking = items('menuitem').find(e => /^(思考等级|thinking level)$/i.test(lines(e)[0]));
const radios = items('menuitemradio').map(e => {
    const [title = '', ...rest] = lines(e);
    const subtitle = rest.join(' '), label = [title, subtitle].filter(Boolean).join(' ');
    const testId = e.getAttribute('data-test-id') || e.getAttribute('testId') || '';
    const selected = e.getAttribute('aria-checked') === 'true' || !!e.querySelector('mat-icon[fonticon="check"]');
    const locked = !!e.querySelector('mat-icon[fonticon="lock"]') || testId.includes('upsell_')
        || e.matches('[aria-disabled="true"], [disabled]') || !!e.disabled;
    const level = ({'低':'low','中':'medium','高':'high',low:'low',medium:'medium',high:'high'})[title.toLowerCase()];
    return {e, level, data:{testId, title, subtitle, label, selected, locked, isWebAuto:/^(自动|auto)$/i.test(title)}};
});
"""
_OPEN_MENU = _js(_MENU + """
if (!trigger) return null;
const text = trigger.innerText.trim(), aria = trigger.getAttribute('aria-label') || '';
if (!radios.length) trigger.click();
return {text, aria};
""")
_READ_MODELS = _js(_MENU + """
return {models: radios.filter(r => !r.level).map(r => r.data), hasThinkingSubmenu: !!thinking};
""")
_OPEN_THINKING = _js(_MENU + """
if (!thinking) return false;
if (!radios.some(r => r.level)) thinking.click();
return true;
""")
_READ_LEVELS = _js(_MENU + """
return radios.filter(r => r.level).map(({level, data}) => ({
    level, label:data.title, subtitle:data.subtitle, selected:data.selected, locked:data.locked
}));
""")
_HAS_OPEN_MODELS = _js(_MENU + "return radios.some(r => !r.level);")


def _pick_script(item):
    return _js(_MENU + "const target = " + json.dumps(item) + ";" + """
const row = radios.find(({level, data}) => target.level ? level === target.level :
    !level && (target.testId ? data.testId === target.testId : data.label === target.label));
if (!row || row.data.locked) return false;
if (!row.data.selected) row.e.click();
return true;
""")


_STOP_BTN_SEL = 'button.stop-button, button[aria-label*="Stop response" i], button[aria-label*="停止回答"]'


def _inspect_connector_pill_js(name: str) -> str:
    return _js(
        "const target = " + json.dumps(name.strip().lower()) + ";"
        """
        if (!box) return {hasPill: false, bodyText: ''};
        if ('value' in box && box.tagName === 'TEXTAREA') {
            const v = String(box.value || '');
            const hasPill = v.toLowerCase().includes('\\ufeff' + target + '\\ufeff');
            const body = hasPill ? v.replace(new RegExp('\\ufeff' + target.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&') + '\\ufeff', 'ig'), '') : v;
            return {hasPill, bodyText: body.replace(/[\\ufeff\\u00a0]/g, ' ').trim()};
        }
        const norm = s => (s || '').replace(/[\\ufeff@]/g, '').replace(/\\s+/g, ' ').trim().toLowerCase();
        const raw = (box.textContent || '');
        const rawLower = raw.toLowerCase();
        const chips = [...box.querySelectorAll('[contenteditable="false"], .ql-mention, [data-mention], span.mention')];
        const matchedChips = new Set(chips.filter(el => norm(el.textContent) === target));
        const hasPill = rawLower.includes('\\ufeff' + target + '\\ufeff') || matchedChips.size > 0;
        const blocks = new Set(['P', 'DIV', 'LI', 'PRE', 'BLOCKQUOTE']);
        const pillRe = new RegExp('\\ufeff' + target.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&') + '\\ufeff', 'ig');
        const walk = node => {
            if (!node) return '';
            if (node.nodeType === 3) return (node.nodeValue || '').replace(pillRe, '').replace(/\\ufeff/g, '');
            if (node.nodeType !== 1) return '';
            if (matchedChips.has(node)) return '';
            if (node.tagName === 'BR') return '\\n';
            const parts = [];
            for (const ch of node.childNodes) {
                if (ch.nodeType === 1 && blocks.has(ch.tagName)) {
                    const sub = walk(ch).replace(/\\n$/, '');
                    parts.push({block: true, text: sub});
                } else {
                    parts.push({block: false, text: walk(ch)});
                }
            }
            let out = '';
            for (let i = 0; i < parts.length; i++) {
                if (i > 0 && (parts[i].block || parts[i - 1].block)) out += '\\n';
                out += parts[i].text;
            }
            return out;
        };
        const body = walk(box).replace(/\\u00a0/g, ' ').trim();
        return {hasPill, bodyText: body};
        """
    )


def _find_connector_option_js(name: str, skip_keys: list[str]) -> str:
    return _js(
        "const target = " + json.dumps(name.strip().lower()) + ";"
        "const skip = new Set(" + json.dumps(skip_keys) + ");"
        """
        const nonConnectorRe = /^(upload|google drive|photos|image|file|上传|图片|文件|云端硬盘|相册)/i;
        const norm = s => (s || '').replace(/^@+/, '').replace(/\\s+/g, ' ').trim().toLowerCase();
        const els = [...document.querySelectorAll('[role="menuitem"], [role="option"]')].filter(e => {
            if (!visible(e)) return false;
            if (e.closest('footer, nav, [role="navigation"]')) return false;
            return true;
        });
        for (const e of els) {
            const txt = (e.innerText || e.getAttribute('aria-label') || '').trim();
            if (!txt) continue;
            const firstLine = txt.split(/\\n+/)[0].trim();
            const key = norm(firstLine);
            if (!key || skip.has(key) || nonConnectorRe.test(firstLine)) continue;
            if (key === target) {
                const pt = point(e);
                if (pt) return pt;
            }
        }
        return null;
        """
    )


_MCP_APPROVAL_CARD_BODY = r"""
const PROVIDER_RE = /\b(Gemini\s*Bridge|ArcPilot)\b/i;
const DENY_RE = /^(?:拒绝|不允许|deny|decline|reject)$/i;
const ALWAYS_ALLOW_RE = /^(?:(?:在此对话中)?始终允许|总是允许|一律允许|always\s*allow(?:\s*(?:in|for)\s+this\s+chat)?)$/i;
const ALLOW_ONCE_RE = /^(?:允许|仅允许一次|允许一次|allow(?:\s*once)?)$/i;

const isBtnUsable = b => {
    if (!b || b.disabled || b.getAttribute('aria-disabled') === 'true') return false;
    const cs = getComputedStyle(b);
    if (cs.visibility === 'hidden' || cs.display === 'none' || cs.pointerEvents === 'none') return false;
    const r = b.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
};
const btnText = b => {
    if (!b) return '';
    const parts = [];
    const walk = node => {
        if (!node) return;
        if (node.nodeType === 3) {
            const t = (node.nodeValue || '').trim();
            if (t) parts.push(t);
            return;
        }
        if (node.nodeType !== 1 && node.nodeType !== 11) return;
        if (node.nodeType === 1) {
            if (node.matches && node.matches('mat-icon, svg, [aria-hidden="true"]')) return;
            const cs = getComputedStyle(node);
            if (cs.display === 'none' || cs.visibility === 'hidden') return;
            if (node.shadowRoot) walk(node.shadowRoot);
        }
        const kids = node.childNodes || [];
        for (let i = 0; i < kids.length; i++) walk(kids[i]);
    };
    walk(b);
    const cleaned = parts.join(' ').replace(/\s+/g, ' ').trim();
    return cleaned || String(b.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
};
const isMarkdown = el => !!(el && el.nodeType === 1 && el.matches && el.matches('.markdown, message-content'));

const collectButtons = (root, skipMd) => {
    const out = [];
    const seen = new Set();
    const walk = node => {
        if (!node || seen.has(node)) return;
        seen.add(node);
        if (node.nodeType === 1) {
            if (skipMd && isMarkdown(node)) return;
            if (node.matches && node.matches('button, [role="button"]') && isBtnUsable(node)) {
                out.push(node);
            }
            if (node.shadowRoot) walk(node.shadowRoot);
        }
        const kids = node.children || [];
        for (let i = 0; i < kids.length; i++) walk(kids[i]);
    };
    walk(root);
    return out;
};

const deepText = (root, skipMd) => {
    const parts = [];
    const walk = node => {
        if (!node) return;
        if (node.nodeType === 3) {
            const t = (node.nodeValue || '').trim();
            if (t) parts.push(t);
            return;
        }
        if (node.nodeType !== 1 && node.nodeType !== 11) return;
        if (node.nodeType === 1) {
            if (skipMd && isMarkdown(node)) return;
            const tag = node.tagName;
            if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'NOSCRIPT') return;
            const cs = getComputedStyle(node);
            if (cs.display === 'none' || cs.visibility === 'hidden') return;
            if (node.shadowRoot) walk(node.shadowRoot);
        }
        const kids = node.childNodes || [];
        for (let i = 0; i < kids.length; i++) walk(kids[i]);
    };
    walk(root);
    return parts.join(' ').replace(/\s+/g, ' ').trim();
};

const parentAcrossShadow = node => {
    if (!node) return null;
    if (node.parentElement) return node.parentElement;
    const rn = node.getRootNode && node.getRootNode();
    return rn && rn.host ? rn.host : null;
};

const deepElementFromPoint = (x, y) => {
    let el = document.elementFromPoint(x, y);
    while (el && el.shadowRoot) {
        const inner = el.shadowRoot.elementFromPoint(x, y);
        if (!inner || inner === el) break;
        el = inner;
    }
    return el;
};

const roots = [];
if (includeLast && last) {
    for (const card of last.querySelectorAll(ACTION_CARD_SEL)) {
        if (card.parentElement && card.parentElement.closest && card.parentElement.closest(ACTION_CARD_SEL)) continue;
        if (visible(card)) roots.push({el: card, skipMd: false});
    }
    roots.push({el: last, skipMd: true});
}
for (const ov of document.querySelectorAll('[role="dialog"], [role="alertdialog"], .cdk-overlay-container')) {
    if (visible(ov)) roots.push({el: ov, skipMd: false});
}

let matched = null;
for (const {el: root, skipMd} of roots) {
    const btns = collectButtons(root, skipMd);
    const denyBtns = btns.filter(b => DENY_RE.test(btnText(b)));
    for (const denyBtn of denyBtns) {
        let cur = parentAcrossShadow(denyBtn);
        while (cur) {
            if (skipMd && isMarkdown(cur)) break;
            const cBtns = collectButtons(cur, skipMd);
            const hasDeny = cBtns.some(b => DENY_RE.test(btnText(b)));
            const alwaysBtn = cBtns.find(b => ALWAYS_ALLOW_RE.test(btnText(b)));
            const onceBtn = cBtns.find(b => ALLOW_ONCE_RE.test(btnText(b)));
            const targetBtn = alwaysBtn || onceBtn;
            if (hasDeny && targetBtn) {
                const text = deepText(cur, skipMd);
                if (PROVIDER_RE.test(text)) {
                    const fp = text.slice(0, 80);
                    const cand = {
                        fingerprint: fp,
                        choice: alwaysBtn ? 'always_allow' : 'allow_once',
                        buttonText: btnText(targetBtn),
                        cardText: text.slice(0, 160),
                        btn: targetBtn,
                    };
                    if (!expectedFp || fp === expectedFp) {
                        matched = cand;
                        break;
                    }
                    if (!matched) matched = cand;
                    break;
                }
                const btnWords = cBtns.map(btnText).filter(Boolean).join(' ');
                if (text.length > btnWords.length + 12) break;
            }
            if (cur === root) break;
            cur = parentAcrossShadow(cur);
        }
        if (matched && (!expectedFp || matched.fingerprint === expectedFp)) break;
    }
    if (matched && (!expectedFp || matched.fingerprint === expectedFp)) break;
}

if (!matched) return null;
if (action === 'detect') {
    return {
        found: true,
        fingerprint: matched.fingerprint,
        choice: matched.choice,
        buttonText: matched.buttonText,
        cardText: matched.cardText,
    };
}
const btn = matched.btn;
try { btn.scrollIntoView({block: 'center', behavior: 'instant'}); } catch (_) {}
const r = btn.getBoundingClientRect();
let pt = null;
if (r.width > 0 && r.height > 0) {
    const x = r.x + r.width / 2, y = r.y + r.height / 2;
    const hit = deepElementFromPoint(x, y);
    if (!hit || btn.contains(hit)) {
        pt = {x, y, width: r.width, height: r.height};
    }
}
let domClicked = false;
if (action === 'dom_click') {
    try { btn.click(); domClicked = true; } catch (_) {}
}
return {
    found: true,
    fingerprint: matched.fingerprint,
    choice: matched.choice,
    buttonText: matched.buttonText,
    point: pt,
    domClicked,
};
"""

_MCP_APPROVAL_DETECT_FN_JS = (
    "(includeLast) => {"
    + _DOM
    + "const action = 'detect'; const expectedFp = '';\n"
    + _MCP_APPROVAL_CARD_BODY
    + "}"
)


def _mcp_approval_card_js(
    *,
    include_last: bool,
    action: Literal["detect", "prepare", "dom_click"] = "detect",
    expected_fingerprint: str = "",
) -> str:
    if action == "detect" and not expected_fingerprint:
        return f"({_MCP_APPROVAL_DETECT_FN_JS})({json.dumps(bool(include_last))})"
    return _js(
        f"const includeLast = {json.dumps(bool(include_last))};\n"
        f"const action = {json.dumps(action)};\n"
        f"const expectedFp = {json.dumps(str(expected_fingerprint or ''))};\n"
        + _MCP_APPROVAL_CARD_BODY
    )


MARK_PRE_RELOAD = "window.__gbPreReload = 1"


STOP_POINT = _js(f"return point(first({_STOP_BTN_SEL!r}));")


NEW_CHAT = _js(r"""
                const btn = first(
                    '[data-test-id="new-chat-button"] button, [data-test-id="new-chat-button"] a, '
                    + '[data-test-id="new-chat-button"]'
                ) || [...document.querySelectorAll('button, a')].find(
                    e => visible(e) && /^(?:发起新对话|新对话|新建对话|新增對話|新對話|new chat)$/i.test(
                        (e.getAttribute('aria-label') || e.innerText || '').trim()
                    )
                ) || first(
                    'bard-sidenav a[href="/app"], bard-sidenav a[href="/app/"], '
                    + 'side-navigation-content a[href="/app"], side-navigation-content a[href="/app/"], '
                    + 'nav a[href="/app"], nav a[href="/app/"]'
                );
                return point(btn);
            """)


BOX_POINT = _js("return box ? point(box) : null;")


CLEAR_EDITOR = _js("""
        if (!box || location.hostname !== 'gemini.google.com') return false;
        box.focus();
        if (box.select) {
            box.value = '';
        } else {
            const range = document.createRange();
            range.selectNodeContents(box);
            const sel = getSelection();
            sel.removeAllRanges();
            sel.addRange(range);
            try { document.execCommand('delete', false); } catch {}
            const caret = document.createRange();
            caret.setStart(box, 0);
            caret.collapse(true);
            sel.removeAllRanges();
            sel.addRange(caret);
        }
        return document.activeElement === box;
    """)


FOCUS_AFTER_PILL = _js("""
        if (!box || location.hostname !== 'gemini.google.com') return false;
        box.focus();
        if (!box.select) {
            const range = document.createRange();
            const lastNode = box.lastElementChild || box;
            range.selectNodeContents(lastNode);
            range.collapse(false);
            const sel = getSelection();
            sel.removeAllRanges();
            sel.addRange(range);
        }
        return document.activeElement === box;
    """)


DELETE_BACKWARD_IN_EDITOR = _js("""
        if (!box || location.hostname !== 'gemini.google.com') return false;
        box.focus();
        if (typeof box.value === 'string' && 'selectionStart' in box) {
            const v = box.value;
            if (!v) return false;
            box.value = v.slice(0, -1);
            box.selectionStart = box.selectionEnd = box.value.length;
            box.dispatchEvent(new Event('input', {bubbles: true}));
            return true;
        }
        const range = document.createRange();
        const lastNode = box.lastElementChild || box;
        range.selectNodeContents(lastNode);
        range.collapse(false);
        const sel = getSelection();
        sel.removeAllRanges();
        sel.addRange(range);
        return Boolean(document.execCommand && document.execCommand('delete', false));
    """)


HAS_MENU = _js("return !!first('[role=\"menu\"]');")


CONNECTOR_KEYS = _js("""
            const norm = s => (s || '').replace(/^@+/, '').replace(/\\s+/g, ' ').trim().toLowerCase();
            return [...document.querySelectorAll('[role="menuitem"], [role="option"]')]
                .filter(e => visible(e) && !e.closest('footer, nav, [role="navigation"]'))
                .map(e => norm((e.innerText || e.getAttribute('aria-label') || '').split(/\\n+/)[0]))
                .filter(Boolean);
        """)


CLICK_CONNECTOR = _js("""
                    if (!box) return;
                    box.focus();
                    try { box.dispatchEvent(new InputEvent('input', {inputType: 'insertText', data: '@', bubbles: true})); } catch {}
                    try { document.dispatchEvent(new Event('selectionchange')); } catch {}
                    try { box.dispatchEvent(new KeyboardEvent('keyup', {key: '@', bubbles: true})); } catch {}
                """)


READ_EDITOR_BODY = _js("if (!box) return null; return String(box.value ?? box.innerText ?? box.textContent ?? '');")


def paste_js(norm: str) -> str:
    return _js(
            "const payload = " + json.dumps(norm) + ";"
            """
            if (!box) return {dispatched: false};
            box.focus();
            try {
                const dt = new DataTransfer();
                dt.setData('text/plain', payload);
                const ev = new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true});
                box.dispatchEvent(ev);
            } catch (e) {
                return {dispatched: false};
            }
            return {dispatched: true};
            """
        )


SELECT_EDITOR = _js("""
            if (!box || location.hostname !== 'gemini.google.com') return false;
            box.focus();
            if (box.select) box.select();
            else {
                const range = document.createRange();
                range.selectNodeContents(box);
                getSelection().removeAllRanges();
                getSelection().addRange(range);
            }
            return document.activeElement === box;
        """)


SEND_POINT = _js("""
            return point(first('button.send-button, button[data-test-id="send-button"], button[aria-label="Send message"], button[aria-label="Send"], button[aria-label="发送消息"], button[aria-label="发送"], button[aria-label="傳送"], button[aria-label="送信"]'));
        """)


FOCUS_EDITOR = _js("if (!box) return false; box.focus(); return document.activeElement === box;")


def download_point_js(index: int) -> str:
    return _js(f"return point(downloads()[{index}]);")


def retry_point_js(baseline: int) -> str:
    return _js(f"""
                                    if (responses.length <= {int(baseline)}) return null;
                                    const scope = last || document;
                                    let btn = [...scope.querySelectorAll(
                                        'button[aria-label*="Redo" i], button[aria-label*="Regenerate" i], '
                                        + 'button[aria-label*="重做"], button[aria-label*="重試"], '
                                        + 'button[aria-label*="重试"], button[aria-label*="重新生成"], '
                                        + 'button[data-test-id*="regenerate"], button[data-test-id*="redo"]'
                                    )].find(visible);
                                    if (!btn && last) {{
                                        btn = [...last.querySelectorAll('button:has(mat-icon[fonticon="refresh"])')].find(visible);
                                    }}
                                    return point(btn);
                                """)


CONFIRM_RETRY_POINT = _js("""
                                            const isRetryItem = e => {
                                                const txt = (e.innerText || e.getAttribute('aria-label') || '').trim();
                                                const hasRefresh = !!e.querySelector('mat-icon[fonticon="refresh"]');
                                                return hasRefresh || /^(?:重试|重試|try again|retry|regenerate|redo)$/i.test(txt);
                                            };
                                            const primary = [...document.querySelectorAll(
                                                'gem-menu-item[role="menuitem"][data-test-id="regenerate-option"]'
                                            )].filter(visible);
                                            let match = primary.find(isRetryItem);
                                            if (!match) {
                                                const fallback = [...document.querySelectorAll(
                                                    '[role="menuitem"], .mat-mdc-menu-content button'
                                                )].filter(visible);
                                                match = fallback.find(isRetryItem);
                                            }
                                            return point(match);
                                        """)


EDIT_PROMPT_POINT = _js("""
const uq = [...document.querySelectorAll('user-query')].at(-1);
if (!uq) return null;
const btn = [...uq.querySelectorAll('button')].find(e => {
    if (!visible(e)) return false;
    const aria = (e.getAttribute('aria-label') || '').trim();
    if (/^(?:修改|编辑|編輯|編集|修改提示|编辑提示|edit|edit prompt)$/i.test(aria)) return true;
    return !!e.querySelector('mat-icon[fonticon="edit"]');
});
return point(btn);
""")


FOCUS_EDIT_PROMPT_END = _js("""
const uq = [...document.querySelectorAll('user-query')].at(-1);
if (!uq) return false;
const ed = [...uq.querySelectorAll('.ql-editor[contenteditable="true"], [contenteditable="true"], textarea')]
    .find(e => visible(e) && !e.classList.contains('ql-clipboard'));
if (!ed) return false;
ed.focus();
if (ed.setSelectionRange && typeof ed.value === 'string') {
    const n = ed.value.length;
    ed.setSelectionRange(n, n);
} else {
    const range = document.createRange();
    range.selectNodeContents(ed);
    range.collapse(false);
    const sel = getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
}
return document.activeElement === ed;
""")


UPDATE_PROMPT_POINT = _js("""
const uq = [...document.querySelectorAll('user-query')].at(-1);
if (!uq) return null;
const btn = [...uq.querySelectorAll('button')].find(e =>
    visible(e) && /^(?:更新|update|save|保存)$/i.test((e.innerText || e.getAttribute('aria-label') || '').trim())
);
return point(btn);
""")


CANCEL_EDIT_PROMPT_POINT = _js("""
const uq = [...document.querySelectorAll('user-query')].at(-1);
if (!uq) return null;
const btn = [...uq.querySelectorAll('button')].find(e =>
    visible(e) && /^(?:取消|cancel)$/i.test((e.innerText || e.getAttribute('aria-label') || '').trim())
);
return point(btn);
""")


def stream_snapshot_js(turn_expr: str, baseline: int) -> str:
    return (
        "(() => {\n"
        f"  let turn; try {{ turn = ({turn_expr}); }} catch (e) {{ turn = {{ installed: false, found: false, error: String(e) }}; }}\n"
        f"  let state = null; try {{ state = ({_STATE}); }} catch (_) {{ state = null; }}\n"
        "  let mcpCard = null;\n"
        "  try {\n"
        f"    const fresh = !!(state && typeof state.count === 'number' && state.count > {int(baseline)});\n"
        f"    const detectCard = {_MCP_APPROVAL_DETECT_FN_JS};\n"
        "    const card = detectCard(fresh);\n"
        "    if (card && card.found) mcpCard = card;\n"
        "  } catch (_) { mcpCard = null; }\n"
        "  return { turn, state, mcpCard };\n"
        "})()"
    )


def empty_recheck_snapshot_js(turn_expr: str, baseline: int) -> str:
    return f"""(() => {{
            let turn = null, state = null, domText = "", mcpCard = null;
            try {{ turn = ({turn_expr}); }} catch (_) {{}}
            try {{ state = ({_STATE}); }} catch (_) {{}}
            const fresh = state && state.count > {int(baseline)};
            if (state && !(fresh && state.dom_error_ui)) {{
                if (fresh && state.last_text_len > 0) {{
                    try {{ domText = ({_READ_LAST_DOM_TEXT}); }} catch (_) {{}}
                }}
                try {{
                    const detectCard = {_MCP_APPROVAL_DETECT_FN_JS};
                    const card = detectCard(!!fresh);
                    if (card && card.found) mcpCard = card;
                }} catch (_) {{}}
            }}
            return {{ turn, state, domText, mcpCard }};
        }})()"""
