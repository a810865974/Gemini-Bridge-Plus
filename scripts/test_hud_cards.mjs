import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";

const labelsSource = readFileSync(new URL("../desktop_ui_v2/shared_labels.js", import.meta.url), "utf8");
const modelSource = readFileSync(new URL("../desktop_ui_v2/model_label.js", import.meta.url), "utf8");
const uiCommonSource = readFileSync(new URL("../desktop_ui_v2/ui_common.js", import.meta.url), "utf8");
const opsChatSource = readFileSync(new URL("../desktop_ui_v2/ops_chat.js", import.meta.url), "utf8");
const hudCardsSource = readFileSync(new URL("../desktop_ui_v2/hud_cards.js", import.meta.url), "utf8");
const hudCardMarksSource = readFileSync(new URL("../desktop_ui_v2/hud_card_marks.js", import.meta.url), "utf8");

const esc = (v) => String(v ?? "")
  .replaceAll("&", "&amp;")
  .replaceAll("<", "&lt;")
  .replaceAll(">", "&gt;")
  .replaceAll('"', "&quot;");

function createCardHarness(initialGroups, lang = "zh-CN") {
  const window = { GeminiBridgeHud: {} };
  const list = { innerHTML: "" };
  const document = {
    querySelector: () => null,
    querySelectorAll: () => [],
    getElementById: (id) => (id === "hud-ops-list" ? list : null),
  };
  runInNewContext(
    [labelsSource, modelSource, uiCommonSource, opsChatSource, hudCardsSource].join("\n"),
    { window, document },
  );
  const state = {
    lang,
    opsChatExpansion: new Map(),
    opsCardExpansion: new Map(),
    opsGroups: initialGroups,
  };
  const cards = window.GeminiBridgeHud.createCards({
    state,
    esc,
    t: (key, vars) => ({
      "hud.stepsBadge": `${vars?.count}步`,
      "hud.detailShort": "详情",
      "hud.statusDone": "已完成",
      "hud.turnsBadge": `${vars?.count} 轮`,
      "hud.otherChatGroup": "其他",
    }[key] || key),
  });
  return { state, list, cards };
}

test("star button sits directly before Details and corner badge renders only with non-empty note", () => {
  const { list, cards } = createCardHarness([
    {
      id: "ops_1",
      orgKey: "turn_1",
      title: "Card One",
      starred: false,
      note: "",
      steps: [{ action: "read_file", status: "ok", summary: "Read" }],
    },
    {
      id: "ops_2",
      orgKey: "turn_2",
      title: "Card Two",
      starred: true,
      note: "Line 1\nLine 2",
      steps: [{ action: "read_file", status: "ok", summary: "Read" }],
    },
  ]);
  cards.renderOpsGroups();

  assert.match(
    list.innerHTML,
    /<span class="tl-card-inline-actions">\s*<button type="button" class="tl-card-star-btn" data-card-star="turn_1" aria-pressed="false"[^>]*><svg class="tl-star-svg"[\s\S]*?<\/svg><\/button>\s*<button type="button" class="btn btn-secondary btn-xs" data-ops-detail="ops_1">详情<\/button>/,
  );
  assert.match(
    list.innerHTML,
    /<button type="button" class="tl-card-star-btn is-starred" data-card-star="turn_2" aria-pressed="true"/,
  );
  assert.doesNotMatch(list.innerHTML, /data-card-note-corner="turn_1"/);
  assert.match(list.innerHTML, /data-card-note="Line 1\nLine 2"/);
  assert.match(list.innerHTML, /<button type="button" class="tl-card-note-corner" data-card-note-corner="turn_2" aria-label="查看或编辑备注">/);
  // Corner button must not have title/data-gb-tip (handled by dedicated note hover popover)
  const cornerMatch = list.innerHTML.match(/<button type="button" class="tl-card-note-corner"[^>]*>/);
  assert.ok(cornerMatch);
  assert.doesNotMatch(cornerMatch[0], /\btitle=|data-gb-tip=/);
  // No inline note text in card body
  assert.equal((list.innerHTML.match(/Line 1\nLine 2/g) || []).length, 1);
});

test("card fingerprint invalidates and re-renders when starred or note changes", () => {
  const card = {
    id: "ops_10",
    orgKey: "turn_10",
    title: "Task",
    starred: false,
    note: "",
    steps: [{ action: "read_file", status: "ok", summary: "Read" }],
  };
  const { list, cards } = createCardHarness([card]);
  cards.renderOpsGroups();
  assert.doesNotMatch(list.innerHTML, /tl-card-star-btn is-starred/);
  assert.doesNotMatch(list.innerHTML, /tl-card-note-corner/);

  card.starred = true;
  cards.renderOpsGroups();
  assert.match(list.innerHTML, /tl-card-star-btn is-starred/);

  card.note = "Follow up on retry";
  cards.renderOpsGroups();
  assert.match(list.innerHTML, /data-card-note="Follow up on retry"/);
  assert.match(list.innerHTML, /data-card-note-corner="turn_10"/);

  card.note = "";
  cards.renderOpsGroups();
  assert.doesNotMatch(list.innerHTML, /tl-card-note-corner/);
  assert.match(list.innerHTML, /tl-card-star-btn is-starred/);
});

function makeEl(tag, { id = "", classes = [], attrs = {}, parent = null, rect = null } = {}) {
  const classSet = new Set(classes);
  const attrMap = new Map(Object.entries(attrs));
  const listeners = new Map();
  const children = [];
  const el = {
    tagName: tag.toUpperCase(),
    nodeType: 1,
    id,
    isConnected: true,
    parentElement: parent,
    children,
    style: {},
    dataset: {},
    textContent: "",
    value: "",
    placeholder: "",
    disabled: false,
    classList: {
      add: (...cs) => cs.forEach((c) => classSet.add(c)),
      remove: (...cs) => cs.forEach((c) => classSet.delete(c)),
      toggle: (c, force) => (force === undefined ? (classSet.has(c) ? classSet.delete(c) : classSet.add(c)) : (force ? classSet.add(c) : classSet.delete(c))),
      contains: (c) => classSet.has(c),
    },
    get className() { return [...classSet].join(" "); },
    set className(v) { classSet.clear(); String(v).split(/\s+/).filter(Boolean).forEach((c) => classSet.add(c)); },
    getAttribute: (k) => (attrMap.has(k) ? attrMap.get(k) : null),
    setAttribute: (k, v) => attrMap.set(k, String(v)),
    appendChild(child) { child.parentElement = el; child.isConnected = true; children.push(child); return child; },
    contains(other) {
      let cur = other;
      while (cur) { if (cur === el) return true; cur = cur.parentElement; }
      return false;
    },
    matches(sel) {
      return sel.split(",").map((s) => s.trim()).some((part) => {
        if (part === ".tl-card[data-card-note]") return classSet.has("tl-card") && attrMap.has("data-card-note");
        if (part.startsWith(".")) return classSet.has(part.slice(1));
        if (part.startsWith("[") && part.endsWith("]")) return attrMap.has(part.slice(1, -1));
        return el.tagName.toLowerCase() === part.toLowerCase();
      });
    },
    closest(sel) {
      let cur = el;
      while (cur) { if (cur.matches?.(sel)) return cur; cur = cur.parentElement; }
      return null;
    },
    querySelector(sel) {
      for (const ch of children) {
        if (ch.matches?.(sel)) return ch;
        const deep = ch.querySelector?.(sel);
        if (deep) return deep;
      }
      return null;
    },
    getBoundingClientRect: () => rect || { left: 0, top: 0, right: 160, bottom: 40, width: 160, height: 40 },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    emit(type, ev = {}) {
      for (const fn of listeners.get(type) || []) fn(ev);
    },
    focus() {},
    setSelectionRange() {},
  };
  if (parent) parent.appendChild(el);
  return el;
}

test("hud_card_marks handles star toggle, note modal save/clear, and 240ms hover preview without overlapping corner", async () => {
  const timers = new Map();
  let nextTimerId = 1;
  const body = makeEl("body");
  const docListeners = new Map();
  const winListeners = new Map();
  const byId = {};

  const registerModal = (id, tag, classes = []) => {
    const el = makeEl(tag, { id, classes });
    byId[id] = el;
    return el;
  };
  const backdrop = registerModal("hud-note-modal", "div", ["hud-modal-backdrop", "hidden"]);
  registerModal("hud-note-title", "div");
  registerModal("hud-note-sub", "div", ["hidden"]);
  const textarea = registerModal("hud-note-textarea", "textarea");
  const clearBtn = registerModal("hud-note-clear", "button", ["hidden"]);
  registerModal("hud-note-cancel", "button");
  const saveBtn = registerModal("hud-note-save", "button");
  const opsList = registerModal("hud-ops-list", "div");

  const card = makeEl("div", {
    classes: ["tl-card"],
    attrs: { "data-ctx-card-key": "turn_7", "data-card-note": "Check edge case\nSecond line" },
    rect: { left: 10, top: 120, right: 310, bottom: 200, width: 300, height: 80 },
    parent: opsList,
  });
  card.dataset = { ctxCardKey: "turn_7", ctxCardId: "ops_7", ctxCardTitle: "Edge Case Task" };
  const titleEl = makeEl("div", { classes: ["tl-card-title"], attrs: { title: "Edge Case Task" }, parent: card });
  const starBtn = makeEl("button", { classes: ["tl-card-star-btn"], attrs: { "data-card-star": "turn_7", title: "收藏任务" }, parent: card });
  const cornerBtn = makeEl("button", {
    classes: ["tl-card-note-corner"],
    attrs: { "data-card-note-corner": "turn_7" },
    rect: { left: 293, top: 183, right: 310, bottom: 200, width: 17, height: 17 },
    parent: card,
  });

  const createdTips = [];
  const document = {
    body,
    documentElement: { clientWidth: 340, clientHeight: 600 },
    getElementById: (id) => byId[id] || null,
    createElement(tag) {
      const el = makeEl(tag, { rect: { left: 0, top: 0, right: 180, bottom: 48, width: 180, height: 48 } });
      createdTips.push(el);
      return el;
    },
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
  };
  const window = {
    innerWidth: 340,
    innerHeight: 600,
    GeminiBridgeHud: {},
    addEventListener(type, fn) {
      if (!winListeners.has(type)) winListeners.set(type, []);
      winListeners.get(type).push(fn);
    },
  };

  runInNewContext(hudCardMarksSource, {
    window,
    document,
    setTimeout(fn, delay) {
      const id = nextTimerId++;
      timers.set(id, { fn, delay });
      return id;
    },
    clearTimeout(id) { timers.delete(id); },
  });

  const dispatched = [];
  const toasts = [];
  let renderCount = 0;
  let localMutationCount = 0;
  let dispatchOverride = null;
  const state = {
    lang: "zh-CN",
    lastHudBatchVersion: "v1:abc",
    opsGroups: [
      { id: "ops_7", orgKey: "turn_7", title: "Edge Case Task", starred: false, note: "Check edge case\nSecond line" },
      { id: "ops_8", orgKey: "turn_8", title: "Second Task", starred: false, note: "" },
    ],
  };
  const marks = window.GeminiBridgeHud.createCardMarks({
    state,
    toast(m, isErr) { toasts.push([m, Boolean(isErr)]); },
    renderOpsGroups: () => { renderCount += 1; },
    onLocalMutation: () => { localMutationCount += 1; },
    async dispatch(op, payload) {
      dispatched.push([op, { ...payload }]);
      if (typeof dispatchOverride === "function") {
        return dispatchOverride(op, payload);
      }
      const targetCard = state.opsGroups.find((g) => g.orgKey === payload.key) || state.opsGroups[0];
      if (op === "hud.card.star") {
        return { ok: true, data: { ok: true, key: payload.key, starred: payload.starred, note: targetCard.note } };
      }
      if (op === "hud.card.note") {
        const clean = payload.note.trim();
        const starred = clean ? true : targetCard.starred;
        return { ok: true, data: { ok: true, key: payload.key, starred, note: clean } };
      }
      return { ok: false };
    },
  });
  marks.bindEvents();

  const flush = () => new Promise((resolve) => setImmediate(resolve));

  // 1. Star click stops propagation and dispatches hud.card.star
  let stopped = false;
  opsList.emit("click", { target: starBtn, stopPropagation() { stopped = true; } });
  await flush();
  assert.equal(stopped, true);
  assert.deepEqual(dispatched[0], ["hud.card.star", { key: "turn_7", starred: true }]);
  assert.equal(state.opsGroups[0].starred, true);
  assert.equal(state.lastHudBatchVersion, "");
  assert.equal(renderCount, 1);

  // 2. Corner click stops propagation and opens note modal; clear preserves star
  let cornerStopped = false;
  opsList.emit("click", { target: cornerBtn, stopPropagation() { cornerStopped = true; } });
  assert.equal(cornerStopped, true);
  assert.equal(marks.isNoteModalOpen(), true);
  assert.equal(textarea.value, "Check edge case\nSecond line");
  clearBtn.emit("click");
  await flush();
  assert.deepEqual(dispatched[1], ["hud.card.note", { key: "turn_7", note: "" }]);
  assert.equal(state.opsGroups[0].note, "");
  assert.equal(state.opsGroups[0].starred, true);
  assert.equal(backdrop.classList.contains("hidden"), true);

  // 3. Reopen modal and save a non-empty note
  marks.openNoteModal({ key: "turn_7", cardId: "ops_7", title: "Edge Case Task" });
  textarea.value = "Saved via modal";
  saveBtn.emit("click");
  await flush();
  assert.deepEqual(dispatched[2], ["hud.card.note", { key: "turn_7", note: "Saved via modal" }]);
  assert.equal(state.opsGroups[0].note, "Saved via modal");
  assert.equal(state.opsGroups[0].starred, true);
  assert.equal(backdrop.classList.contains("hidden"), true);

  // 4. Hovering excluded title does NOT schedule note preview
  const fireDoc = (type, ev) => (docListeners.get(type) || []).forEach((fn) => fn(ev));
  timers.clear();
  fireDoc("mouseover", { target: titleEl });
  assert.equal(timers.size, 0);

  // 5. Hovering corner badge schedules 240ms delay, adds .is-note-preview, and avoids overlapping cornerRect
  fireDoc("mouseover", { target: cornerBtn });
  assert.equal(timers.size, 1);
  const [entry] = [...timers.values()];
  assert.equal(entry.delay, 240);
  entry.fn();
  assert.equal(card.classList.contains("is-note-preview"), true);
  const tip = createdTips[0];
  assert.ok(tip && tip.classList.contains("visible"));
  assert.equal(tip.textContent, "Check edge case\nSecond line");
  const tipTop = parseInt(tip.style.top, 10);
  const tipBottom = tipTop + 48;
  assert.ok(tipBottom <= 183, `Tooltip bottom (${tipBottom}) must stay above corner top (183)`);

  // 6. Leaving card removes .is-note-preview and hides tooltip
  fireDoc("mouseout", { target: cornerBtn, relatedTarget: opsList });
  assert.equal(card.classList.contains("is-note-preview"), false);
  assert.equal(tip.classList.contains("visible"), false);

  // 7. Hovering card blank space also triggers 240ms preview and adds .is-note-preview
  timers.clear();
  fireDoc("mouseover", { target: card });
  assert.equal(timers.size, 1);
  const [blankEntry] = [...timers.values()];
  assert.equal(blankEntry.delay, 240);
  blankEntry.fn();
  assert.equal(card.classList.contains("is-note-preview"), true);
  assert.equal(tip.classList.contains("visible"), true);

  // 8. Moving from blank space onto excluded star button hides preview immediately
  fireDoc("mouseover", { target: starBtn });
  assert.equal(card.classList.contains("is-note-preview"), false);
  assert.equal(tip.classList.contains("visible"), false);
  assert.ok(localMutationCount >= 3, "onLocalMutation must run on local star/note mutations");

  // 9. Closing modal during in-flight save and opening another card's modal must NOT close the new modal
  let resolveNoteA = null;
  dispatchOverride = (op, payload) => {
    if (op === "hud.card.note" && payload.key === "turn_7") {
      return new Promise((resolve) => {
        resolveNoteA = () => resolve({ ok: true, data: { ok: true, key: "turn_7", starred: true, note: "A saved" } });
      });
    }
    return { ok: true, data: { ok: true, key: payload.key, starred: Boolean(payload.starred), note: state.opsGroups[0].note } };
  };
  marks.openNoteModal({ key: "turn_7", cardId: "ops_7", title: "Edge Case Task" });
  textarea.value = "A saved";
  saveBtn.emit("click");
  // Close A's modal and immediately open B's modal while A is still in flight
  marks.closeNoteModal();
  marks.openNoteModal({ key: "turn_8", cardId: "ops_8", title: "Second Task" });
  assert.equal(marks.isNoteModalOpen(), true);
  // Also trigger a concurrent star toggle on turn_7: it must wait for turn_7 note save to finish first
  const starDuringNote = marks.toggleStar("turn_7", "ops_7");
  // Duplicate click while inFlightStars holds turn_7 is deduped
  const dupStar = await marks.toggleStar("turn_7", "ops_7");
  assert.equal(dupStar, null);
  resolveNoteA();
  await starDuringNote;
  await flush();
  assert.equal(marks.isNoteModalOpen(), true, "Completing A's save must not close B's newly opened modal");
  assert.equal(state.opsGroups[0].note, "A saved");
  assert.equal(state.opsGroups[0].starred, false, "Queued star toggle must observe A's saved starred=true and toggle to false");

  // 10. Rejected dispatch shows error toast and unlocks modal save button cleanly
  toasts.length = 0;
  dispatchOverride = async () => { throw new Error("bridge offline"); };
  textarea.value = "Will fail";
  saveBtn.emit("click");
  await flush();
  assert.equal(saveBtn.disabled, false, "Save button must unlock after rejected dispatch");
  assert.equal(marks.isNoteModalOpen(), true, "Modal stays open on save error");
  assert.ok(toasts.some(([m, isErr]) => isErr && m.includes("bridge offline")));

  toasts.length = 0;
  const failedStar = await marks.toggleStar("turn_8");
  assert.equal(failedStar, null);
  assert.ok(toasts.some(([m, isErr]) => isErr && m.includes("bridge offline")));
  dispatchOverride = null;

  // 11. Two cards sharing the same underlying id but distinct orgKeys must NOT cross-mutate
  state.opsGroups.push(
    { id: "ops_shared", orgKey: "turn_shared_a", title: "Shared A", starred: false, note: "" },
    { id: "ops_shared", orgKey: "turn_shared_b", title: "Shared B", starred: false, note: "" },
  );
  await marks.toggleStar("turn_shared_a");
  const sharedA = state.opsGroups.find((g) => g.orgKey === "turn_shared_a");
  const sharedB = state.opsGroups.find((g) => g.orgKey === "turn_shared_b");
  assert.equal(sharedA.starred, true);
  assert.equal(sharedB.starred, false, "Canonical orgKey matching must not mutate sibling card with shared id");
});
