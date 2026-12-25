import { t as tr } from "./i18n.js";
import {
  extractConnectorMenuCandidates, isElementVisibleForMention, isNonConnectorMenuText, normalizeConnectorName,
} from "./mention_menu.js";
import {
  TICKET_MARKER, TICKET_VALUE_RE, appendParagraphBreak, appendPlainLine,
  clearEditorContent, extractEditorDraftText, extractTicketTokens, fireAtMentionPoke,
  formatTicketMarker, getEditorPlainText, insertAtTrigger, makeInputEvent,
  makeKeyEvent, moveCaretToEnd, moveCaretToStart, removeTicketMarkersFromEditor,
  restoreEditorDraftText, revertAtTrigger, stripTicketMarkersFromText,
} from "./mention_draft.js";

export { BUILTIN_GEMINI_APPS, parseMentionMenuItem } from "./mention_menu.js";
export {
  extractConnectorMenuCandidates, isNonConnectorMenuText, normalizeConnectorName,
  TICKET_MARKER, extractTicketTokens, formatTicketMarker, getEditorPlainText, moveCaretToStart, revertAtTrigger,
};

export function isVisibleRect(rect, minW = 24, minH = 16) {
  return Boolean(
    rect &&
      rect.width >= minW &&
      rect.height >= minH &&
      rect.bottom > 0 &&
      rect.top < window.innerHeight &&
      rect.right > 0 &&
      rect.left < window.innerWidth
  );
}

export function findComposerEditor(doc, pillEl = null) {
  const selectors = [
    '[contenteditable="true"][role="textbox"]',
    'rich-textarea [contenteditable="true"]',
    '[contenteditable="true"]',
    "textarea",
  ];
  const scopes = pillEl && pillEl.isConnected ? [pillEl, doc] : [doc];
  for (const scope of scopes) {
    for (const sel of selectors) {
      for (const candidate of scope.querySelectorAll(sel)) {
        if (candidate.closest?.("[data-gemini-bridge-host]")) continue;
        const aria = (candidate.getAttribute?.("aria-label") || "").toLowerCase();
        if (aria.includes("搜索") || aria.includes("search")) continue;
        const rect = candidate.getBoundingClientRect?.();
        if (rect && rect.width === 0 && rect.height === 0 && !candidate.hasAttribute?.("data-gb-test-visible")) {
          continue;
        }
        return candidate;
      }
    }
  }
  return null;
}

export const MENTION_CHIP_SELECTOR =
  '[contenteditable="false"], [class*="mention"], [class*="chip"], [data-mention], [data-extension-name], [data-at-mention-chip="true"], [data-mention-tool-name]';

export function matchesMentionChip(node, norm, sent = false) {
  const text = node.textContent || node.getAttribute?.("data-extension-name") ||
    (sent ? node.getAttribute?.("data-mention") : "");
  return normalizeConnectorName(text).toLowerCase() === norm ||
    normalizeConnectorName(node.getAttribute?.("data-mention-tool-name")).toLowerCase() === norm;
}

export function hasConnectorMentionInEditor(editor, name) {
  const norm = normalizeConnectorName(name).toLowerCase();
  if (!editor || !norm) return false;
  const raw =
    editor.tagName === "TEXTAREA" || editor.tagName === "INPUT"
      ? String(editor.value ?? "")
      : String(editor.textContent ?? "");
  // Gemini 官方提及芯片文本以 \ufeff<Name>\ufeff 形式存在于富文本编辑器中
  const lower = raw.toLowerCase();
  if (lower.includes(`\ufeff${norm}\ufeff`)) return true;
  const chipNodes = editor.querySelectorAll?.(MENTION_CHIP_SELECTOR);
  if (chipNodes) {
    for (const chip of chipNodes) {
      if (matchesMentionChip(chip, norm)) return true;
    }
  }
  return false;
}

export function fillChatTicketDraft(editor, token, doc = document, { headerMode = false } = {}) {
  const cleanToken = String(token ?? "").trim();
  if (!TICKET_VALUE_RE.test(cleanToken)) throw new Error(tr("overlay.errInvalidToken"));
  const marker = formatTicketMarker(cleanToken);
  const before = getEditorPlainText(editor);
  const existingTokens = extractTicketTokens(before);
  if (existingTokens.some((value) => value.toLowerCase() !== cleanToken.toLowerCase())) {
    throw new Error(tr("overlay.errOtherToken"));
  }
  if (existingTokens.length) return;
  moveCaretToEnd(editor, doc);
  if (editor.tagName === "TEXTAREA" || editor.tagName === "INPUT") {
    const addition = headerMode
      ? (before.trim() ? "\n" : "") + marker + "\n\n"
      : (before.trim() ? "\n" : "") + marker;
    editor.setRangeText(addition, before.length, before.length, "end");
    editor.dispatchEvent(makeInputEvent("input", "insertText", addition));
    return;
  }
  // 方案 3 自然多行抬头：
  // - headerMode（紧随 @工具芯片 后）：芯片换行 -> 「会话编号：...」 -> 空一行 -> 正文起始行
  // - 普通模式（单独点「填入凭证」）：若有草稿则另起一行写入「会话编号：...」
  if (headerMode) {
    const break1Fallback = before.trim().length > 0 && appendParagraphBreak(editor, doc);
    const lineFallback = appendPlainLine(editor, doc, marker);
    const break2Fallback = appendParagraphBreak(editor, doc, { blank: true });
    const break3Fallback = appendParagraphBreak(editor, doc);
    if (lineFallback || break1Fallback || break2Fallback || break3Fallback) {
      const inp = lineFallback
        ? makeInputEvent("input", "insertText", `\n${marker}\n\n`)
        : makeInputEvent("input", "insertParagraph", null);
      if (inp) editor.dispatchEvent(inp);
    }
    moveCaretToEnd(editor, doc);
    return;
  }
  const breakFallback = before.trim().length > 0 ? appendParagraphBreak(editor, doc) : false;
  const beforeInsertLen = getEditorPlainText(editor).length;
  const lineFallback = appendPlainLine(editor, doc, marker);
  if (getEditorPlainText(editor).length <= beforeInsertLen) {
    throw new Error(tr("overlay.errCannotInsert"));
  }
  if (lineFallback) {
    const inp = makeInputEvent("input", "insertText", marker);
    if (inp) editor.dispatchEvent(inp);
  } else if (breakFallback) {
    const inp = makeInputEvent("input", "insertParagraph", null);
    if (inp) editor.dispatchEvent(inp);
  }
  moveCaretToEnd(editor, doc);
}

function dispatchSafeClick(elNode) {
  if (!elNode) return;
  const opts = { bubbles: true, cancelable: true, composed: true };
  try {
    if (typeof globalThis.PointerEvent === "function") {
      elNode.dispatchEvent(new globalThis.PointerEvent("pointerdown", opts));
    }
  } catch {}
  try {
    if (typeof globalThis.MouseEvent === "function") {
      elNode.dispatchEvent(new globalThis.MouseEvent("mousedown", opts));
      elNode.dispatchEvent(new globalThis.MouseEvent("mouseup", opts));
    }
  } catch {}
  elNode.click();
}

export function isGeminiGeneratingInDoc(doc) {
  if (!doc || (typeof doc.querySelectorAll !== "function" && typeof doc.querySelector !== "function")) return false;
  for (const sel of [
    'button[aria-label*="Stop" i]',
    'button[aria-label*="停止"]',
    'model-response[aria-busy="true"]',
    '[data-test-id="model-response"][aria-busy="true"]',
    '[data-test-id="model-response"][data-turn-status="streaming"]',
  ]) {
    const nodes =
      typeof doc.querySelectorAll === "function"
        ? doc.querySelectorAll(sel)
        : doc.querySelector(sel)
          ? [doc.querySelector(sel)]
          : [];
    for (const node of nodes || []) {
      if (node?.getAttribute?.("data-turn-status") === "settled") continue;
      if (node && isVisibleRect(node.getBoundingClientRect?.(), 8, 8)) return true;
    }
  }
  return false;
}

const OUTER_USER_QUERY_SELECTOR = 'user-query, [data-test-id="user-query"]';
const FALLBACK_USER_QUERY_SELECTOR = ".query-text";
const CHAT_PATH_ID_RE = /\/(?:u\/\d+\/)?app\/([A-Za-z0-9_-]{4,160})/i;
let _userTurnSeqMap = new WeakMap();
let _userTurnSeqCounter = 0;
let _tabInstanceId = "";

function getTabInstanceId() {
  if (!_tabInstanceId) {
    const rand =
      typeof globalThis.crypto?.randomUUID === "function"
        ? globalThis.crypto.randomUUID().replace(/-/g, "").slice(0, 12)
        : `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
    _tabInstanceId = `tab_${rand}`;
  }
  return _tabInstanceId;
}

export function resetDomTurnSeqTracker() {
  _userTurnSeqMap = new WeakMap();
  _userTurnSeqCounter = 0;
  _tabInstanceId = "";
}

export function extractGeminiChatState(doc, { pathname = "", title = "", awaitingConsent = false } = {}) {
  const pathStr = String(pathname || globalThis.location?.pathname || "");
  const m = CHAT_PATH_ID_RE.exec(pathStr);
  const chatId = m ? m[1] : "";
  if (!chatId) return null;

  let domTurnSeq = null;
  let turnPrompt = "";
  if (doc && typeof doc.querySelectorAll === "function") {
    let nodes = [...doc.querySelectorAll(OUTER_USER_QUERY_SELECTOR)];
    if (nodes.length === 0) {
      nodes = [...doc.querySelectorAll(FALLBACK_USER_QUERY_SELECTOR)];
    }
    for (let i = nodes.length - 1; i >= 0; i -= 1) {
      const node = nodes[i];
      if (!node || node.closest?.("[data-gemini-bridge-host]")) continue;
      const rect = node.getBoundingClientRect?.();
      const hidden = Boolean(doc.hidden);
      const visible =
        !rect ||
        (rect.width > 0 && rect.height > 0) ||
        node.hasAttribute?.("data-gb-test-visible") ||
        hidden;
      if (!visible) continue;
      const text = String(node.textContent || "").replace(/\s+/g, " ").trim();
      if (!text) continue;
      let seq = _userTurnSeqMap.get(node);
      if (seq === undefined) {
        _userTurnSeqCounter += 1;
        seq = _userTurnSeqCounter;
        _userTurnSeqMap.set(node, seq);
      }
      domTurnSeq = seq;
      turnPrompt = text.slice(0, 240);
      break;
    }
  }

  const isGenerating = isGeminiGeneratingInDoc(doc);
  return {
    chatId,
    chatTitle: String(title || doc?.title || "").trim().slice(0, 120),
    turnPrompt,
    isGenerating,
    awaitingConsent: Boolean(awaitingConsent),
    tabInstanceId: getTabInstanceId(),
    ...(domTurnSeq !== null ? { domTurnSeq } : {}),
  };
}

export function dismissFloatingMenus(doc) {
  if (isGeminiGeneratingInDoc(doc)) return;
  const esc = makeKeyEvent("keydown", "Escape", "Escape", false);
  if (esc) {
    const target = doc?.activeElement || doc?.body;
    target?.dispatchEvent?.(esc);
  }
}

function findMentionChipNode(editor, name) {
  const norm = normalizeConnectorName(name).toLowerCase();
  if (!editor || !norm) return null;
  const candidates = editor.querySelectorAll?.(MENTION_CHIP_SELECTOR + ", span");
  if (!candidates) return null;
  let best = null;
  for (const node of candidates) {
    const tag = node.tagName?.toLowerCase();
    const isNonEditable = node.getAttribute?.("contenteditable") === "false";
    const isChip = node.getAttribute?.("data-at-mention-chip") === "true" || node.hasAttribute?.("data-mention-tool-name");
    if ((tag === "p" || tag === "div") && !isNonEditable && !isChip) continue;
    if (!matchesMentionChip(node, norm)) continue;
    best = node;
    // 向上取完整的 inline blot 包装（如 Quill 外层 span），避免留下空的不可编辑外壳
    let cur = node;
    while (cur.parentElement && cur.parentElement !== editor) {
      const p = cur.parentElement;
      const pTag = p.tagName?.toLowerCase();
      if ((pTag === "p" || pTag === "div") && p.getAttribute?.("contenteditable") !== "false") break;
      const pText = normalizeConnectorName(p.textContent || "").toLowerCase();
      if (pText !== norm) break;
      cur = p;
    }
    return cur;
  }
  return best;
}

export function deactivateGeminiConnector({ doc = document, pillEl = null, targetName = "" } = {}) {
  const editor = findComposerEditor(doc, pillEl);
  const wanted = normalizeConnectorName(targetName);
  if (!editor || !wanted) {
    return { status: "deactivated", removedFromEditor: false, name: wanted };
  }
  const hasMention = hasConnectorMentionInEditor(editor, wanted);
  TICKET_MARKER.lastIndex = 0;
  const hasTicket = TICKET_MARKER.test(getEditorPlainText(editor));
  TICKET_MARKER.lastIndex = 0;
  if (!hasMention && !hasTicket) {
    return { status: "deactivated", removedFromEditor: false, name: wanted };
  }

  if (editor.tagName === "TEXTAREA" || editor.tagName === "INPUT") {
    const escaped = wanted.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const nextVal = stripTicketMarkersFromText(
      String(editor.value ?? "").replace(new RegExp(`\\s*\\ufeff${escaped}\\ufeff\\s*`, "gi"), " ")
    ).replace(/^[ \t]+|[ \t]+$/g, "");
    editor.value = nextVal;
    const inp = makeInputEvent("input", "deleteContentBackward", null);
    if (inp) editor.dispatchEvent(inp);
    return { status: "deactivated", removedFromEditor: true, name: wanted };
  }

  editor.focus?.();
  let removed = false;
  for (let guard = 0; guard < 6; guard++) {
    const chip = findMentionChipNode(editor, wanted);
    if (!chip) break;
    removed = true;
    const sel = globalThis.getSelection?.() || doc.defaultView?.getSelection?.();
    let deletedByExec = false;
    if (sel && typeof doc.createRange === "function" && typeof doc.execCommand === "function") {
      try {
        const range = doc.createRange();
        range.selectNode(chip);
        // 若芯片前后紧邻多余分隔空格（如「文字 <芯片> 」），一并收掉避免留下孤立空格
        const nextSib = chip.nextSibling;
        const prevSib = chip.previousSibling;
        if (nextSib && nextSib.nodeType === 3 && /^\s/.test(String(nextSib.nodeValue || ""))) {
          range.setEnd(nextSib, 1);
        }
        if (prevSib && prevSib.nodeType === 3 && /\s$/.test(String(prevSib.nodeValue || ""))) {
          const prevVal = String(prevSib.nodeValue || "");
          if (prevVal.length > 0 && (!nextSib || !String(nextSib.nodeValue || "").trim())) {
            range.setStart(prevSib, prevVal.length - 1);
          }
        }
        sel.removeAllRanges();
        sel.addRange(range);
        deletedByExec = Boolean(doc.execCommand("delete", false));
      } catch {
        deletedByExec = false;
      }
    }
    if (!deletedByExec || chip.isConnected) {
      const nextSib = chip.nextSibling;
      chip.remove();
      if (nextSib && nextSib.nodeType === 3) {
        const cleaned = String(nextSib.nodeValue || "").replace(/^[\u200b-\u200d\ufeff]*\s?/, "");
        if (cleaned) nextSib.nodeValue = cleaned;
        else nextSib.remove();
      }
      const inp = makeInputEvent("input", "deleteContentBackward", null);
      if (inp) editor.dispatchEvent(inp);
    }
  }

  // 清理残留的纯零宽字符或芯片删除后遗留的孤立空白，方便恢复占位提示
  const escaped = wanted.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const rawAfter = getEditorPlainText(editor);
  if (rawAfter.toLowerCase().includes(`\ufeff${wanted.toLowerCase()}\ufeff`)) {
    const mentionRe = new RegExp(`\\s*\\ufeff${escaped}\\ufeff\\s*`, "gi");
    const blocks = editor.children && editor.children.length > 0 ? [...editor.children] : [editor];
    for (const block of blocks) {
      let cleanedChild = false;
      for (const ch of [...(block.childNodes || [])]) {
        if (ch.nodeType === 3 && String(ch.nodeValue || "").toLowerCase().includes(`\ufeff${wanted.toLowerCase()}\ufeff`)) {
          const cleaned = String(ch.nodeValue).replace(mentionRe, " ").trim();
          if (cleaned) ch.nodeValue = cleaned;
          else ch.remove();
          cleanedChild = true;
          removed = true;
        }
      }
      if (!cleanedChild && String(block.textContent || "").toLowerCase().includes(`\ufeff${wanted.toLowerCase()}\ufeff`)) {
        block.textContent = String(block.textContent).replace(mentionRe, " ").trim();
        removed = true;
      }
    }
    const inp = makeInputEvent("input", "deleteContentBackward", null);
    if (inp) editor.dispatchEvent(inp);
  }

  // 一并移除草稿中注入的会话编号 / 旧格式凭证标记
  if (removeTicketMarkersFromEditor(editor, doc)) {
    removed = true;
  }

  // 清除因移除头部芯片与「会话编号：...」抬头而留下的顶部空白段落（保留用户正文内部的空行）
  if (removed && editor.children && editor.children.length > 1) {
    let trimmedLeading = false;
    while (editor.children.length > 1) {
      const first = editor.children[0];
      const tag = first?.tagName?.toLowerCase();
      if (tag !== "p" && tag !== "div") break;
      const firstClean = String(first.textContent ?? "").replace(/[\u200b-\u200d\ufeff]/g, "").trim();
      if (firstClean.length > 0) break;
      first.remove?.();
      trimmedLeading = true;
    }
    if (trimmedLeading) {
      const inp = makeInputEvent("input", "deleteContentBackward", null);
      if (inp) editor.dispatchEvent(inp);
    }
  }

  // 若清空后仅剩空白空格且无其他芯片，顺手删空让 Quill 恢复空态 placeholder
  const plainNow = getEditorPlainText(editor).replace(/[\u200b-\u200d\ufeff]/g, "");
  if (plainNow.length > 0 && plainNow.trim().length === 0 && typeof doc.execCommand === "function") {
    try {
      doc.execCommand("selectAll", false);
      doc.execCommand("delete", false);
    } catch {}
  }

  moveCaretToEnd(editor, doc);
  return { status: "deactivated", removedFromEditor: removed, name: wanted };
}

export async function activateGeminiConnector({
  doc = document,
  pillEl = null,
  targetName = "",
  timeoutMs = 1500,
  pollMs = 16,
  beforeRestore = null,
  silent = false,
  shouldAbort = null,
} = {}) {
  const editor = findComposerEditor(doc, pillEl);
  if (!editor) {
    return { status: "no_editor" };
  }
  const wanted = normalizeConnectorName(targetName);
  if (wanted && hasConnectorMentionInEditor(editor, wanted)) {
    moveCaretToEnd(editor, doc);
    return { status: "already_active", name: wanted };
  }

  // 只有输入框头部本来就有 '@' 且菜单已打开时，才复用当前已打开的 @ 菜单；否则页面上已有的 menuitem/option 必为无关菜单，绝不复用
  const initialText = getEditorPlainText(editor);
  const hasLeadingAt = /^@(?:\s|$)/.test(initialText);
  let menu = hasLeadingAt
    ? extractConnectorMenuCandidates(doc)
    : { all: [], apps: [], customApps: [], skills: [] };
  let inserted = { method: "reused", insertedText: "" };
  let stashedDraft = "";
  const rootEl = doc.documentElement;
  let suppressedOverlay = false;
  let userTypedDuringOp = false;
  let internalEditDepth = 0;
  const onSilentUserInput = (ev) => {
    if (internalEditDepth > 0) return;
    if (ev?.isTrusted !== false) {
      userTypedDuringOp = true;
    }
  };
  if (silent && typeof editor.addEventListener === "function") {
    editor.addEventListener("beforeinput", onSilentUserInput);
    editor.addEventListener("input", onSilentUserInput);
  }
  const isOpAborted = () => {
    if (userTypedDuringOp) return true;
    if (!editor || editor.isConnected === false) return true;
    if (typeof shouldAbort === "function" && shouldAbort()) return true;
    return false;
  };

  const rollbackStashedOrAt = () => {
    if (silent) {
      // 静默自动续挂绝不无条件清空编辑器；仅在内容仍完全等于本次自动插入的 '@' 且无用户输入时才撤销
      if (inserted.insertedText && !userTypedDuringOp) {
        const curPlain = getEditorPlainText(editor).replace(/[\u200b-\u200d\ufeff]/g, "");
        if (curPlain === inserted.insertedText) {
          internalEditDepth += 1;
          try {
            revertAtTrigger(editor, doc, inserted.insertedText);
          } finally {
            internalEditDepth -= 1;
          }
        }
      }
      return;
    }
    if (stashedDraft) {
      clearEditorContent(editor, doc);
      restoreEditorDraftText(editor, doc, stashedDraft, { afterChip: false });
      stashedDraft = "";
      return;
    }
    if (inserted.insertedText) revertAtTrigger(editor, doc, inserted.insertedText);
  };

  const finishAutoChipped = () => {
    if (stashedDraft) {
      restoreEditorDraftText(editor, doc, stashedDraft, { afterChip: true });
      stashedDraft = "";
    }
    dismissFloatingMenus(doc);
    return { status: "activated", connector: wanted, autoChipped: true };
  };

  try {
    if (isOpAborted()) {
      return { status: "aborted" };
    }
    if (menu.all.length === 0) {
      // 若页面上有残留的无关菜单（如「上传和工具」子菜单），先发 Escape 关闭避免遮挡 @ 列表
      const openMenus = [...doc.querySelectorAll('[role="menu"]')].filter(isElementVisibleForMention);
      if (openMenus.length > 0) {
        dismissFloatingMenus(doc);
        await new Promise((r) => setTimeout(r, 36));
        if (isOpAborted()) {
          return { status: "aborted" };
        }
      }

      // 记录插入 '@' 前页面上已存在的常驻 menuitem/option（如上传文件/云端硬盘项），轮询时严格排除
      const preExistingNodes = new Set(
        [...doc.querySelectorAll('[role="menuitem"], [role="option"]')].filter(isElementVisibleForMention)
      );

      // 静默隐身即将弹出的原生 @ 菜单（保持真实几何与可点击性，仅肉眼 opacity:0 零闪烁）
      if (rootEl?.setAttribute) {
        rootEl.setAttribute("data-gb-activating-mention", "1");
        suppressedOverlay = true;
      }

      // 先点击并聚焦输入框，等一帧让焦点完全脱离 Shadow DOM 按钮、Quill/Angular 激活编辑态
      editor.click?.();
      editor.focus?.();
      await new Promise((r) => setTimeout(r, 50));
      if (isOpAborted()) {
        return { status: "aborted" };
      }

      // Gemini 网页端在已有正文的首部原地插 '@' 易受 Quill 选区异步影响而无法唤起菜单；
      // 若输入框已有正文，先暂存多段正文并清空，在空框里稳定挂载头部工具芯片后再回填正文。
      const rawDraft = extractEditorDraftText(editor);
      const trimmedDraft = rawDraft.trim();
      if (silent) {
        // 静默模式下发现用户已输入任何正文，立即中止，绝不暂存或清空编辑器
        if (trimmedDraft.length > 0) {
          return { status: "aborted" };
        }
      } else if (trimmedDraft.length > 0 && !/^@+$/.test(trimmedDraft)) {
        stashedDraft = rawDraft;
        clearEditorContent(editor, doc);
        await new Promise((r) => setTimeout(r, 25));
      } else if (/^@+$/.test(trimmedDraft)) {
        clearEditorContent(editor, doc);
        await new Promise((r) => setTimeout(r, 25));
      }

      if (isOpAborted()) {
        return { status: "aborted" };
      }
      internalEditDepth += 1;
      try {
        inserted = insertAtTrigger(editor, doc);
      } finally {
        internalEditDepth -= 1;
      }

      const startedAt = Date.now();
      const deadline = startedAt + timeoutMs;
      let poked = false;
      while (Date.now() <= deadline) {
        if (isOpAborted()) {
          rollbackStashedOrAt();
          dismissFloatingMenus(doc);
          return { status: "aborted" };
        }
        if (wanted && hasConnectorMentionInEditor(editor, wanted)) {
          return finishAutoChipped();
        }
        if (silent && inserted.insertedText) {
          const curPlain = getEditorPlainText(editor).replace(/[\u200b-\u200d\ufeff]/g, "");
          if (curPlain !== inserted.insertedText) {
            userTypedDuringOp = true;
            dismissFloatingMenus(doc);
            return { status: "aborted" };
          }
        }
        menu = extractConnectorMenuCandidates(doc, { excludeNodes: preExistingNodes });
        if (menu.all.length > 0) break;
        if (!poked && Date.now() - startedAt >= 240) {
          poked = true;
          if (getEditorPlainText(editor).startsWith("@")) {
            moveCaretToStart(editor, doc, 1);
            fireAtMentionPoke(editor, doc);
          }
        }
        await new Promise((r) => setTimeout(r, pollMs));
      }
    }

    if (isOpAborted()) {
      rollbackStashedOrAt();
      dismissFloatingMenus(doc);
      return { status: "aborted" };
    }

    if (menu.all.length === 0) {
      if (wanted && hasConnectorMentionInEditor(editor, wanted)) {
        return finishAutoChipped();
      }
      rollbackStashedOrAt();
      dismissFloatingMenus(doc);
      return { status: "menu_timeout" };
    }

    const wantedLower = wanted.toLowerCase();
    let matched = null;
    let autoDetected = false;

    if (wantedLower) {
      matched =
        menu.apps.find((it) => it.name.toLowerCase() === wantedLower) ||
        menu.all.find((it) => it.name.toLowerCase() === wantedLower) ||
        menu.customApps.find((it) => it.name.toLowerCase().includes(wantedLower)) ||
        null;
    }

    if (!matched) {
      if (menu.customApps.length === 1) {
        matched = menu.customApps[0];
        autoDetected = true;
      } else if (menu.customApps.length > 1) {
        rollbackStashedOrAt();
        dismissFloatingMenus(doc);
        return {
          status: "needs_choice",
          candidates: menu.customApps.map((it) => it.name),
        };
      } else {
        rollbackStashedOrAt();
        dismissFloatingMenus(doc);
        return {
          status: "not_found",
          wanted,
          availableApps: menu.apps.map((it) => it.name),
        };
      }
    }

    if (isOpAborted()) {
      rollbackStashedOrAt();
      dismissFloatingMenus(doc);
      return { status: "aborted" };
    }

    dispatchSafeClick(matched.el);
    // 等待官方菜单彻底卸载再摘除透明遮罩，避免收尾闪出一帧残影
    const closeDeadline = Date.now() + 180;
    while (Date.now() < closeDeadline) {
      if (!matched.el.isConnected || extractConnectorMenuCandidates(doc).all.length === 0) break;
      await new Promise((r) => setTimeout(r, 16));
    }
    await new Promise((r) => setTimeout(r, 25));
    if (suppressedOverlay && rootEl?.removeAttribute) {
      rootEl.removeAttribute("data-gb-activating-mention");
      suppressedOverlay = false;
    }
    let beforeRestoreError = null;
    if (typeof beforeRestore === "function") {
      try {
        await beforeRestore({ editor, stashedDraft, name: matched.name, autoDetected });
      } catch (err) {
        beforeRestoreError = err;
      }
    }
    if (stashedDraft) {
      let textToRestore = stashedDraft;
      const editorNow = getEditorPlainText(editor);
      if (extractTicketTokens(editorNow).length > 0) {
        textToRestore = stripTicketMarkersFromText(textToRestore).replace(/^(?:[ \t]*\n)+/, "").replace(/^[ \t]+/, "");
      }
      if (textToRestore.trim().length > 0) {
        restoreEditorDraftText(editor, doc, textToRestore, { afterChip: true });
      } else {
        moveCaretToEnd(editor, doc);
      }
      stashedDraft = "";
    } else {
      moveCaretToEnd(editor, doc);
    }
    if (beforeRestoreError) throw beforeRestoreError;

    return {
      status: "activated",
      name: matched.name,
      autoDetected,
    };
  } finally {
    if (silent && typeof editor.removeEventListener === "function") {
      editor.removeEventListener("beforeinput", onSilentUserInput);
      editor.removeEventListener("input", onSilentUserInput);
    }
    if (suppressedOverlay && rootEl?.removeAttribute) {
      rootEl.removeAttribute("data-gb-activating-mention");
    }
  }
}
