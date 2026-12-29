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

function createDigestRenderer(lang = "zh-CN", renderer = "digestHtml") {
  const aiSummarySource = readFileSync(new URL("../desktop_ui_v2/hud_ai_summary.js", import.meta.url), "utf8");
  const source = readFileSync(new URL("../desktop_ui_v2/hud.js", import.meta.url), "utf8");
  // Return the private renderer before the WebView boot sequence.
  const beforeBoot = source.slice(0, source.lastIndexOf("  if (api()) {"));
  const sandbox = {
    localStorage: { getItem: () => lang },
    window: {
      GeminiBridgeHud: { createCards: () => ({}), createQuota: () => ({}) },
    },
  };
  runInNewContext(uiCommonSource, sandbox);
  runInNewContext(aiSummarySource, sandbox);
  return runInNewContext(beforeBoot + "  return aiSummary." + renderer + ";\n})();", sandbox);
}

test("card digest keeps escaped summary content separate from assignment controls", () => {
  const html = createDigestRenderer()({
    markdown: "# 原始标题\n## 改动文件\n**old.js**",
    digest: {
      title: "更新 <索引>", conclusion: "完成 & 验证", decisions: ["保留索引"],
      tags: ["审核"], modules: [{ feature: "旧归属" }],
      discussion: { summary: "方案", points: ["先验证"] },
    },
    assignedModules: [{ moduleId: "db", label: "数据库系统", locked: true }],
    suggestedModules: ["推荐功能"],
  }, "p");
  assert.match(html, /更新 &lt;索引&gt;/);
  assert.match(html, /data-tag="审核"/);
  assert.doesNotMatch(html, /hud-ai-owner|<form|数据库系统|改归属/);
  assert.match(html, /<li>保留索引<\/li>/);
  assert.match(html, /<details><summary>讨论思路<\/summary>.*先验证/);
  assert.doesNotMatch(html, /<pre|#|\*\*|old\.js|旧归属|推荐功能/);
});

test("footer owner pill shows the primary feature, count and full escaped tooltip", () => {
  const render = createDigestRenderer("zh-CN", "ownerHtml");
  const html = render({ assignedModules: [{ label: "<索引>", locked: true }, { name: "日志" }],
    suggestedModules: ["旧推荐"] });
  assert.match(html, /data-tone="assigned"/);
  assert.match(html, /<span>&lt;索引&gt; 🔒<\/span> \+1/);
  assert.match(html, /data-gb-tip="&lt;索引&gt; 🔒 · 日志 · 点击修改归属"/);
  assert.match(html, /<form id="hud-ai-assignment" class="hud-ai-assignment" hidden>/);
  assert.doesNotMatch(html, /旧推荐|<索引>|▾| title=/);
});

test("footer owner pill distinguishes suggestions and unassigned cards in both languages", () => {
  const render = createDigestRenderer("zh-CN", "ownerHtml");
  const pending = render({ suggestedModules: ["<搜索>"] });
  assert.match(pending, /data-tone="pending"/);
  assert.match(pending, /data-gb-tip="推荐 · &lt;搜索&gt; · 点击修改归属"/);
  assert.match(pending, /<span>推荐 · &lt;搜索&gt;<\/span>/);
  assert.match(render({}), /data-tone="empty".*data-gb-tip="未归属 · 点击修改归属"><span>未归属/s);
  const english = createDigestRenderer("en", "ownerHtml");
  assert.match(english({}), /Unassigned · Click to reassign/);
  assert.match(english({ suggestedModules: ["Search"] }), /<span>Suggested · Search<\/span>/);
  assert.doesNotMatch(createDigestRenderer()({ digest: { title: "摘要", conclusion: "完成" } }),
    /未归属|改归属|关键决策|<details/);
});

test("suggestion fills and focuses the custom assignment input", () => {
  const input = { value: "", focus() { this.focused = true; } };
  const form = { querySelector: selector => selector === "input" ? input : null };
  createDigestRenderer("zh-CN", "fillSuggestion")(form, "搜索 / 索引");
  assert.equal(input.value, "搜索 / 索引");
  assert.equal(input.focused, true);
  const fill = createDigestRenderer("zh-CN", "fillSuggestion");
  fill(form, "日志");
  fill(form, "搜索 / 索引");
  assert.equal(input.value, "搜索 / 索引、日志");
});

test("confirmed assignment prefers all returned modules over the primary label", () => {
  const confirm = createDigestRenderer("zh-CN", "confirmedAssignment");
  const assignedModules = [{ moduleId: "a", label: "搜索" }, { moduleId: "b", label: "日志" }];
  const result = confirm({ moduleId: "a", moduleName: "搜索", assignedModules }, { action: "set" });
  assert.deepEqual(result.assignedModules, assignedModules);
  assert.equal(result.needsModuleConfirm, false);
  assert.equal(confirm({ moduleId: "a", moduleName: "搜索" }, { action: "match" }).assignedModules[0].label, "搜索");
});

test("assignment popover separates selected modules and escaped AI suggestions", () => {
  const render = createDigestRenderer("zh-CN", "assignmentHtml");
  const digest = { modules: [{ domain: " 搜索 ", feature: "索引" }, {}, { feature: "日志" }] };
  const html = render({ digest, assignedModules: [{ moduleId: "a" }],
    suggestedModules: [" <树> ", "<树>"] }, [{ id: "a", name: "当前" }]);
  assert.match(html, /value="a" aria-pressed="true">当前/);
  assert.match(html, /name="suggest" value="&lt;树&gt;">推荐：&lt;树&gt;/);
  assert.equal(html.match(/name="suggest"/g).length, 1);
  assert.doesNotMatch(html, /索引|<树>/);
  assert.doesNotMatch(html, /required|disabled/);
  assert.match(html, /<input .*新建并归属.*type="submit".*name="doc">归入文档/s);
  const fallback = createDigestRenderer("en", "assignmentHtml")({ digest, suggestedModules: [] }, []);
  assert.match(fallback, /Suggested: 搜索 \/ 索引/);
  assert.match(fallback, /Suggested: 日志/);
  assert.match(fallback, /type="submit"[^>]* disabled/);
  assert.equal(fallback.match(/name="suggest"/g).length, 2);
});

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
      "hud.unassigned": "未归属",
      "hud.reassign": "点击修改归属",
    }[key] || key),
  });
  return { state, list, cards, renderTip: window.__gbTooltipRenderers.get("hud-card") };
}

test("AGY tooltip groups embedded efforts under one translated model label", () => {
  const agy = { models: ["gemini-4-neon-medium"], runs: 1 };
  const group = { id: "turn", chatId: "chat", projectId: "p", usageSummary: { byEngine: { agy } } };
  const { renderTip } = createCardHarness([group]);
  const dataset = { ctxCardId: "turn", ctxChatId: "chat", ctxProjectId: "p" };
  const target = { closest: () => ({ dataset }) };
  assert.match(renderTip(target), /gemini 4 neon 中/);
  agy.models.push("gemini-4-neon-high");
  agy.efforts = ["high", "medium"];
  const html = renderTip(target);
  assert.match(html, /gemini 4 neon 中\/高/);
  assert.doesNotMatch(html, /medium|high|中\/高\//i);
});

test("card tooltip shows escaped title and prompt, then up to four ordered role badges without quota", () => {
  const group = {
    id: "turn", chatId: "chat", projectId: "project", title: "<完整标题>", turnPrompt: "原话 & 提问",
    steps: [
      { engine: "codex", action: "agent_delegate" },
      { engine: "agy", action: "agent_consult" },
      { engine: "gemini_web", action: "agent_consult" },
      { engine: "gemini_web_2", action: "agent_consult" },
      { engine: "gemini_web_2", action: "agent_delegate" },
    ],
    usageSummary: {
      quotaAfter: { remaining: 98765 },
      byEngine: {
        copilot_web: { runs: 99 }, gemini_web_2: { runs: 1 }, gemini_web: { runs: 2, totalTokens: 0 },
        agy: { runs: 1 }, codex: { models: ["gpt-5"], totalTokens: 123, cacheHitPct: 0 },
      },
    },
  };
  const { state, renderTip, cards, list } = createCardHarness([group]);
  cards.renderOpsGroups();
  assert.match(list.innerHTML, /class="tl-card-title" title="&lt;完整标题&gt;\n原话 &amp; 提问" data-gb-tip-kind="hud-card"/);
  const dataset = { ctxCardId: "turn", ctxChatId: "chat", ctxProjectId: "project" };
  const target = { closest: () => ({ dataset }) };
  const html = renderTip(target);
  assert.ok(html.startsWith('<div class="gb-tip-title">&lt;完整标题&gt;</div><div class="gb-tip-prompt">原话 &amp; 提问</div>'));
  assert.match(html, /编写.*eng-codex.*只读.*eng-agy.*审核.*×2.*协作/s);
  assert.equal(html.match(/class="ops-engine-tag [^>]+><img src="[^"]+"/g)?.length, 4);
  assert.match(html, /123 tok · 命中 0%/);
  assert.doesNotMatch(html, /剩余|额度|quota|98765|×99|\b0 tok|<完整标题>/i);

  state.lang = "en";
  group.title = "  原话 & 提问 ";
  const english = renderTip(target);
  assert.doesNotMatch(english, /gb-tip-title/);
  assert.match(english, /Edit.*0% cache.*Read.*Review.*Collab/s);
  group.steps = [];
  delete group.usageSummary.byEngine.gemini_web;
  assert.match(renderTip(target), /Collab.*Collab.*Review.*Review.*×99/s);
  dataset.ctxProjectId = "other";
  assert.equal(renderTip(target), "");
});

test("discussion changes refresh the AI status without changing the step count", () => {
  const group = {
    id: "ops_discussion", title: "Changes", hasAiSummary: true, aiSummaryTitle: "Tree",
    steps: [{ action: "read_file", status: "ok" }],
  };
  const { list, cards } = createCardHarness([group]);
  cards.renderOpsGroups();
  assert.match(list.innerHTML, /title="已完成 · Tree"/);
  assert.doesNotMatch(list.innerHTML, /data-has-discussion-summary/);
  group.hasDiscussionSummary = true;
  cards.renderOpsGroups();
  assert.match(list.innerHTML, /data-has-discussion-summary="1"/);
  assert.match(list.innerHTML, /title="已完成 · 含讨论 · Tree"><svg class="hud-st-svg hud-st-ai".*<span>1步<\/span>/);
  group.hasAiSummary = false;
  cards.renderOpsGroups();
  assert.doesNotMatch(list.innerHTML, /data-has-discussion-summary|含讨论/);
});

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
    /<div class="tl-card-title"[^>]*>[^<]*<\/div>\s*<button type="button" class="tl-card-star-btn" data-card-star="turn_1" aria-pressed="false"[^>]*><svg class="tl-star-svg"[\s\S]*?<\/svg><\/button>\s*<span class="tl-card-time">/,
  );
  assert.match(
    list.innerHTML,
    /<span class="tl-card-inline-actions">\s*<button type="button" class="btn btn-secondary btn-xs" data-ops-detail="ops_1">详情<\/button>/,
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

test("module confirmation and suggestion changes invalidate the card fingerprint", () => {
  const card = {
    id: "ops_module", projectId: "p", title: "Task", needsModuleConfirm: false, suggestedModules: ["记忆系统"],
    steps: [{ action: "read_file", status: "ok" }],
  };
  const { list, cards } = createCardHarness([card]);
  cards.renderOpsGroups();
  assert.doesNotMatch(list.innerHTML, /hud-module-bubble/);
  card.needsModuleConfirm = true;
  cards.renderOpsGroups();
  assert.match(list.innerHTML, /class="pill hud-module-bubble"[^>]*data-confirm-module-key="ops_module"[^>]*title="待归属 · 推荐：记忆系统"/);
  card.suggestedModules = ["搜索"];
  cards.renderOpsGroups();
  assert.match(list.innerHTML, /title="待归属 · 推荐：搜索"/);
  card.projectId = "__unassigned__";
  cards.renderOpsGroups();
  assert.doesNotMatch(list.innerHTML, /hud-module-bubble/);
  card.projectId = "";
  cards.renderOpsGroups();
  assert.doesNotMatch(list.innerHTML, /hud-module-bubble/);
  card.projectId = "p";
  card.needsModuleConfirm = false;
  cards.renderOpsGroups();
  assert.doesNotMatch(list.innerHTML, /hud-module-bubble/);
  card.needsModuleConfirm = true;
  card.isActive = true;
  cards.renderOpsGroups();
  assert.doesNotMatch(list.innerHTML, /hud-module-bubble/);
});

test("assignment changes redraw the pill with a short leaf and full paths", () => {
  const card = { id: "ops_owner", projectId: "p", title: "Task", hasAiSummary: true, steps: [{ action: "read_file", status: "ok" }] };
  const { list, cards } = createCardHarness([card]);
  cards.renderOpsGroups();
  assert.match(list.innerHTML, /hud-module-dot[^>]*><\/span><span>未归属<\/span>/);
  card.assignedModules = [{ moduleId: "a", label: "系统 / 🔍搜索与索引", locked: true }];
  cards.renderOpsGroups();
  assert.match(list.innerHTML, /class="pill hud-module-bubble is-assigned"[^>]*><span>🔍搜索与索…<\/span>/);
  assert.doesNotMatch(list.innerHTML, /hud-module-dot/);
  card.assignedModules.push({ moduleId: "b", label: "系统 / 日志" });
  cards.renderOpsGroups();
  assert.match(list.innerHTML, /hud-module-bubble is-assigned is-multi"/);
  assert.match(list.innerHTML, /title="系统 \/ 🔍搜索与索引 🔒 · 系统 \/ 日志 · 点击修改归属"/);
  assert.doesNotMatch(list.innerHTML, /hud-module-dot|\+1/);
  card.assignedModules[0].name = "索引";
  cards.renderOpsGroups();
  assert.match(list.innerHTML, /<span>索引<\/span>/);
  card.isActive = true;
  cards.renderOpsGroups();
  assert.doesNotMatch(list.innerHTML, /hud-module-bubble/);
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
    removeAttribute: (k) => attrMap.delete(k),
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

test("summary attribution skips fast loading, animates dismissal and ignores late options", async () => {
  const wrap = makeEl("div");
  wrap.replaceChildren = () => { wrap.children.length = 0; };
  const elements = {
    "hud-ai-summary-modal": makeEl("div", { classes: ["hidden"] }),
    "hud-ai-summary-body": makeEl("div"),
    "hud-ai-summary-owner-wrap": wrap,
  };
  const timers = new Map();
  const sandbox = {
    window: {},
    document: { getElementById: id => elements[id] },
    getComputedStyle: () => ({ getPropertyValue: () => "" }),
    matchMedia: () => ({ matches: false }),
    setTimeout(fn, delay) { timers.set(fn, delay); return fn; },
    clearTimeout(fn) { timers.delete(fn); },
  };
  const fire = delay => {
    assert.deepEqual([...timers.values()], [delay]);
    const [fn] = timers.keys();
    timers.delete(fn);
    fn();
  };
  runInNewContext(readFileSync(new URL("../desktop_ui_v2/hud_ai_summary.js", import.meta.url), "utf8"), sandbox);
  let resolveOptions;
  const summary = sandbox.window.createHudAiSummaryController({
    state: { lang: "en", opsGroups: [] }, esc, t: key => key,
    dispatch: action => action === "hud.ai_summary"
      ? { ok: true, data: { ok: true, digest: { title: "Example" } } }
      : new Promise(resolve => { resolveOptions = resolve; }),
  });
  const toggle = makeEl("button"), form = makeEl("form");
  Object.defineProperty(wrap, "innerHTML", { set(html) {
    wrap.appendChild(toggle);
    wrap.appendChild(form);
    form.hidden = /<form[^>]* hidden/.test(html);
  } });
  form.querySelectorAll = () => [];
  form.querySelector = sel => sel === "input" ? makeEl("input") : makeEl("button");
  await summary.open({ scope: "card", mode: "view", projectId: "p" });
  const fast = toggle.onclick();
  assert.equal(form.hidden, true);
  assert.equal(toggle.disabled, true);
  assert.deepEqual([...timers.values()], [150]);
  resolveOptions({ ok: true, data: { tree: [{ module_id: "db", name: "Storage" }] } });
  await fast;
  assert.equal(timers.size, 0);
  assert.equal(form.textContent, "");
  assert.match(form.innerHTML, /value="db"[^>]*>Storage/);
  assert.equal(typeof form.onsubmit, "function");
  assert.equal(form.hidden, false);
  assert.equal(form.classList.contains("is-open"), true);
  assert.equal(toggle.getAttribute("aria-expanded"), "true");
  assert.equal(summary.closeOwner(), true);
  assert.equal(toggle.getAttribute("aria-expanded"), "false");
  assert.equal(form.classList.contains("is-open"), false);
  assert.equal(form.hidden, false);
  fire(140);
  assert.equal(form.hidden, true);

  const slow = toggle.onclick();
  fire(150);
  assert.equal(form.textContent, "hud.aiReading");
  assert.equal(form.classList.contains("is-open"), true);
  summary.closeOwner();
  resolveOptions({ ok: true, data: { tree: [] } });
  await slow;
  assert.equal(toggle.disabled, false);
  assert.equal(form.classList.contains("is-open"), false);
  fire(140);
  assert.equal(form.hidden, true);
});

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

test("summary controller guards unassigned, aliases, sync throw recovery, close animation, turnId, and resetConfirm", async () => {
  const modal = makeEl("div", { classes: ["hidden"] });
  const bodyEl = makeEl("div", { parent: modal });
  const ownerWrap = makeEl("div", { parent: modal });
  ownerWrap.replaceChildren = () => { ownerWrap.children.length = 0; };
  const regenerateBtn = makeEl("button", { parent: modal });
  const jumpBtn = makeEl("button", { classes: ["hidden"], parent: modal });
  const elements = {
    "hud-ai-summary-modal": modal,
    "hud-ai-summary-body": bodyEl,
    "hud-ai-summary-owner-wrap": ownerWrap,
    "hud-ai-summary-regenerate": regenerateBtn,
    "hud-ai-summary-jump": jumpBtn,
  };
  const timers = new Map();
  const sandbox = {
    window: {},
    document: { getElementById: id => elements[id] || null },
    getComputedStyle: () => ({ getPropertyValue: () => "" }),
    matchMedia: () => ({ matches: false }),
    setTimeout(fn, delay) { timers.set(fn, delay); return fn; },
    clearTimeout(fn) { timers.delete(fn); },
  };
  runInNewContext(readFileSync(new URL("../desktop_ui_v2/hud_ai_summary.js", import.meta.url), "utf8"), sandbox);
  let summaryData = { ok: true, digest: { title: "T" }, needsModuleConfirm: false, suggestedModules: ["AliasA"] };
  let overviewThrow = false;
  const confirmCalls = [];
  const openedMemory = [];
  const summary = sandbox.window.createHudAiSummaryController({
    state: { lang: "en", opsGroups: [] },
    esc, t: k => k, fmtTok: String, toast() {}, renderOpsGroups() {},
    api: () => ({ open_console_memory: async (p, loc) => { openedMemory.push([p, loc]); return { ok: true }; } }),
    dispatch(op, payload) {
      if (op === "hud.ai_summary") return { ok: true, data: { ...summaryData } };
      if (op === "memory.overview") {
        if (overviewThrow) throw new Error("sync boom");
        return { ok: true, data: { ok: true, tree: [{ module_id: "db", name: "Storage" }] } };
      }
      if (op === "memory.card.confirm_module") {
        confirmCalls.push(payload);
        return { ok: true, data: { ok: true, moduleId: "db", moduleName: "Storage" } };
      }
      return { ok: true, data: { ok: true } };
    },
  });
  summary.bindEvents();
  const toggle = makeEl("button"), form = makeEl("form");
  const selectedBtn = makeEl("button", { attrs: { "aria-pressed": "true" } });
  selectedBtn.value = "db";
  const input = makeEl("input");
  const submitBtn = makeEl("button");
  Object.defineProperty(ownerWrap, "innerHTML", { set(html) {
    ownerWrap.children.length = 0;
    form.inert = false;
    toggle.disabled = false;
    form.classList.remove("is-open");
    ownerWrap.appendChild(toggle);
    ownerWrap.appendChild(form);
    form.hidden = /<form[^>]* hidden/.test(html);
  } });
  form.querySelectorAll = () => [selectedBtn];
  form.querySelector = sel => sel === "input" ? input : submitBtn;

  // P1-2: __unassigned__ suppresses owner pill
  await summary.open({ scope: "card", mode: "view", projectId: "__unassigned__", cardId: "c1", key: "k1", turnId: "t1", chatId: "ch1" });
  assert.equal(ownerWrap.hidden, true);
  assert.equal(ownerWrap.children.length, 0);

  // P2-2: jumpBtn forwards turnId; P1-1: aliases omitted when needsModuleConfirm=false
  await summary.open({ scope: "card", mode: "view", projectId: "p", cardId: "c1", key: "k1", turnId: "t1", chatId: "ch1" });
  await jumpBtn.onclick();
  assert.equal(openedMemory[0][1].turnId, "t1");
  await toggle.onclick();
  form.onsubmit({ preventDefault() {} });
  assert.equal("aliases" in confirmCalls[0], false);

  // P1-1: aliases sent when needsModuleConfirm=true
  summaryData = { ok: true, digest: { title: "T" }, needsModuleConfirm: true, suggestedModules: ["AliasA"] };
  await summary.open({ scope: "card", mode: "view", projectId: "p", cardId: "c1", key: "k1", turnId: "t1", chatId: "ch1" });
  await toggle.onclick();
  form.onsubmit({ preventDefault() {} });
  assert.deepEqual(confirmCalls[1].aliases, ["AliasA"]);

  // P2-6: clicking backdrop during owner close animation does not swallow modal close
  summaryData = { ok: true, digest: { title: "T" }, needsModuleConfirm: false, suggestedModules: [] };
  await summary.open({ scope: "card", mode: "view", projectId: "p", cardId: "c1", key: "k1", turnId: "t1", chatId: "ch1" });
  await toggle.onclick();
  assert.equal(summary.closeOwner(), true);
  assert.equal(form.hidden, false);
  assert.equal(form.classList.contains("is-open"), false);
  modal.emit("click", { target: modal });
  assert.equal(modal.classList.contains("is-open"), false);
  assert.equal(form.hidden, true);

  // Copilot P2-01: sync throw in featureOptions unlocks toggle and shows error
  await summary.open({ scope: "card", mode: "view", projectId: "p", cardId: "c1", key: "k1", turnId: "t1", chatId: "ch1" });
  overviewThrow = true;
  await toggle.onclick();
  assert.equal(toggle.disabled, false);
  assert.equal(form.textContent, "sync boom");
  assert.equal(form.classList.contains("is-open"), true);

  // Item 12: resetConfirm skips redundant DOM writes when not confirming
  let attrWrites = 0;
  const origSetAttr = regenerateBtn.setAttribute;
  regenerateBtn.setAttribute = (...a) => { attrWrites += 1; return origSetAttr(...a); };
  modal.emit("click", { target: bodyEl });
  assert.equal(attrWrites, 0);
});

test("tooltip uses manual popover top-layer when supported and degrades cleanly without it", () => {
  const tooltipSource = readFileSync(new URL("../desktop_ui_v2/tooltip.js", import.meta.url), "utf8");
  for (const withPopover of [true, false]) {
    const docListeners = new Map();
    const timers = [];
    const created = [];
    const body = makeEl("body");
    const target = makeEl("button", { attrs: { title: "Tip Text" }, parent: body });
    const document = {
      body,
      documentElement: { clientWidth: 400, clientHeight: 600 },
      createElement(tag) {
        const el = makeEl(tag);
        if (withPopover) {
          el._popOpen = false;
          el.showCalls = 0;
          el.hideCalls = 0;
          el.showPopover = () => { el.showCalls += 1; el._popOpen = true; };
          el.hidePopover = () => { el.hideCalls += 1; el._popOpen = false; };
          const origMatches = el.matches;
          el.matches = sel => sel === ":popover-open" ? el._popOpen : origMatches(sel);
        }
        created.push(el);
        return el;
      },
      addEventListener(type, fn) {
        if (!docListeners.has(type)) docListeners.set(type, []);
        docListeners.get(type).push(fn);
      },
    };
    const window = { innerWidth: 400, innerHeight: 600, addEventListener() {} };
    runInNewContext(tooltipSource, {
      window, document,
      setTimeout(fn) { timers.push(fn); return timers.length; },
      clearTimeout() { timers.length = 0; },
    });
    const fire = (type, ev) => (docListeners.get(type) || []).forEach(fn => fn(ev));
    fire("mouseover", { target, clientX: 20, clientY: 20 });
    timers.shift()();
    const tip = created[0];
    assert.equal(tip.classList.contains("visible"), true);
    if (withPopover) {
      assert.equal(tip.getAttribute("popover"), "manual");
      assert.equal(tip.showCalls, 1);
    } else {
      assert.equal(tip.getAttribute("popover"), null);
    }
    fire("mouseout", { target, relatedTarget: body });
    assert.equal(tip.classList.contains("visible"), false);
    if (withPopover) assert.equal(tip.hideCalls, 1);
  }
});

test("panel_memory shares controlled refresh promise for concurrent locate and matches turnId", async () => {
  const panelSource = readFileSync(new URL("../desktop_ui_v2/panel_memory.js", import.meta.url), "utf8");
  const root = makeEl("div", { id: "view-memory" });
  let mapEl = null, dialogEl = null, formEl = null, entryEl = null;
  let lastHtml = "";
  Object.defineProperty(root, "innerHTML", {
    get: () => lastHtml,
    set(html) {
      lastHtml = html;
      mapEl = html.includes("mem-map") ? makeEl("div", { classes: ["mem-map"] }) : null;
      if (html.includes("mem-timeline")) {
        dialogEl = makeEl("dialog", { classes: ["mem-timeline"] });
        dialogEl.open = false;
        dialogEl.showModal = () => { dialogEl.open = true; };
        dialogEl.close = () => { dialogEl.open = false; };
        dialogEl.getAnimations = () => [];
        const header = makeEl("header", { parent: dialogEl });
        const feed = makeEl("div", { classes: ["mem-feed"], parent: dialogEl });
        feed.scrollTop = 0;
        Object.defineProperty(feed, "innerHTML", {
          set(fh) {
            entryEl = fh.includes('data-index="0"') ? makeEl("article", { classes: ["mem-entry"], parent: feed }) : null;
            if (entryEl) entryEl.scrollIntoView = () => {};
          },
        });
        dialogEl.querySelector = sel => sel === "header" ? header : sel === ".mem-feed" ? feed
          : sel === '.mem-entry[data-index="0"]' ? entryEl : null;
      } else {
        dialogEl = null;
      }
      formEl = html.includes("<form") ? { remove() {} } : null;
    },
  });
  root.querySelector = sel => sel === ".mem-map" ? mapEl : sel === ".mem-timeline" ? dialogEl
    : sel === "form" ? formEl : null;
  root.querySelectorAll = () => dialogEl ? [dialogEl] : [];
  const sandbox = {
    document: { getElementById: id => id === "view-memory" ? root : null },
    getComputedStyle: () => ({ getPropertyValue: () => "" }),
    matchMedia: () => ({ matches: false }),
    requestAnimationFrame: fn => fn(),
    setTimeout: () => 1,
    clearTimeout() {},
    console,
  };
  const createMemoryPanel = runInNewContext(panelSource.replace(/^export\s+/m, "") + "\ncreateMemoryPanel;", sandbox);

  let overviewCalls = 0, resolveOverview, rejectOverview;
  const panel = createMemoryPanel({
    state: { lang: "en", selectedProjectId: "p1", dashboard: { projects: [{ id: "p1", name: "P1" }, { id: "p2", name: "P2" }] } },
    api: () => ({}), t: k => k, toast() {}, esc,
    dispatch(op) {
      if (op === "memory.overview") {
        overviewCalls += 1;
        return new Promise((res, rej) => { resolveOverview = res; rejectOverview = rej; });
      }
      if (op === "memory.timeline") {
        return Promise.resolve({ ok: true, data: { ok: true, hasMore: false, nextOffset: null, items: [{
          cycle_id: "cy1", card_key: "t_9", chat_id: "c1", occurred_at: 1700000000, changed_files: [],
          digest: { status: "ready", digest: { title: "Located", tags: [] } },
        }] } });
      }
      return Promise.resolve({ ok: true, data: { ok: true } });
    },
  });

  const r1 = panel.refresh();
  const r2 = panel.locate({ turnId: "t_9", chatId: "c1" });
  assert.equal(overviewCalls, 1);
  resolveOverview({ ok: true, data: { ok: true, projects: ["p1"], tree: [], stats: { totalCards: 1 } } });
  await Promise.all([r1, r2]);
  assert.equal(dialogEl.open, true);
  assert.equal(entryEl.classList.contains("is-located"), true);

  // Rejection during refresh must be handled cleanly by concurrent locate()
  panel.selectProject("p2");
  const e1 = panel.refresh();
  const e2 = panel.locate({ turnId: "t_x" });
  rejectOverview(new Error("net fail"));
  await Promise.all([e1, e2]);
  assert.match(root.innerHTML, /net fail/);
});
