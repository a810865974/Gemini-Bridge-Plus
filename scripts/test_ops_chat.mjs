import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";

const uiCommonSource = readFileSync(new URL("../desktop_ui_v2/ui_common.js", import.meta.url), "utf8");
const source = uiCommonSource + "\n" + readFileSync(new URL("../desktop_ui_v2/ops_chat.js", import.meta.url), "utf8");

const labelsSource = readFileSync(new URL("../desktop_ui_v2/shared_labels.js", import.meta.url), "utf8");
const modelSource = readFileSync(new URL("../desktop_ui_v2/model_label.js", import.meta.url), "utf8");
const diffSource = readFileSync(new URL("../desktop_ui_v2/task_detail_diff.js", import.meta.url), "utf8");
const panelSource = readFileSync(new URL("../desktop_ui_v2/panel.js", import.meta.url), "utf8");
const hubPanelSource = readFileSync(new URL("../desktop_ui_v2/panel_hub.js", import.meta.url), "utf8");

function makeBackgroundDispatch(dispatch) {
  const start = panelSource.indexOf("async function dispatchBackground(");
  const end = panelSource.indexOf("function applyLanguage(", start);
  const body = panelSource.slice(start, end);
  return runInNewContext(body + "\ndispatchBackground", { dispatch, setTimeout, clearTimeout });
}

test("plugin view paints the warm snapshot while the refresh is pending and stops polling on exit", async () => {
  const snapshot = { servers: [], enabled_servers: 0 };
  const phases = [];
  let painted;
  const paint = new Promise((resolve) => { painted = resolve; });
  const dispatchBackground = makeBackgroundDispatch(async (_op, { background }) => {
    phases.push(background);
    return { ok: true, data: { snapshot, pending: true, version: 1 } };
  });
  const state = { view: "plugins", hub: null, expandedHubServers: new Set(), expandedToolDetails: new Set() };
  const servers = { set innerHTML(value) { if (value.includes("plugins.serversEmpty")) painted(); } };
  const createHubPanel = runInNewContext(hubPanelSource.replace("export function", "function") + "\ncreateHubPanel", {
    AbortController,
    document: { getElementById: (id) => id === "hub-servers-list" ? servers : id === "hub-summary-pill" ? {} : null },
  });
  const panel = createHubPanel({ state, dispatchBackground, t: (key) => key, esc: (text) => text });
  const refresh = panel.refreshHub();
  await Promise.race([paint, refresh]);
  assert.equal(state.hub, snapshot);
  state.view = "overview";
  panel.cancelHubRefresh();
  await refresh;
  await new Promise((resolve) => setTimeout(resolve, 275));
  assert.deepEqual(phases, ["refresh"]);
});

test("built-in plugin directory renders without dashboard or Hub status", async () => {
  const state = { view: "plugins", dashboard: null, hub: null };
  const elements = { "builtin-plugins-list": {}, "builtin-plugin-count": {} };
  const win = {};
  runInNewContext([labelsSource, modelSource].join("\n"), { window: win });
  const createHubPanel = runInNewContext(hubPanelSource.replace("export function", "function") + "\ncreateHubPanel", {
    document: { getElementById: (id) => elements[id] },
    window: win,
    console,
  });
  const panel = createHubPanel({
    state, t: (key) => key, esc: (value) => value, populateMultiEngineModelSelects() {},
    dispatch(op, extra) {
      assert.equal(op, "plugins.toggles.get");
      assert.equal(extra.includeCatalog, true);
      return Promise.resolve({ ok: true, data: { plugins: [{ id: "example", name: "Example plugin", permissionKey: "read" }] } });
    },
  });
  await panel.loadBuiltinPlugins();
  assert.match(elements["builtin-plugins-list"].innerHTML, /Example plugin/);
});

test("desktop polling times out even if a bridge call never settles", async () => {
  const dispatchBackground = makeBackgroundDispatch(() => new Promise(() => {}));
  const result = await dispatchBackground("multi_engine.models.list", {}, { timeoutMs: 5 });
  assert.equal(result.ok, false);
  assert.equal(result.timedOut, true);
});

test("missing explicit timeline ID cannot select another checkpoint", async () => {
  const detail = readFileSync(new URL("../desktop_ui_v2/task_detail.js", import.meta.url), "utf8");
  const body = detail.slice(detail.indexOf("  async function loadFull("), detail.indexOf("  const { loadTask,"));
  const state = { taskId: "missing", card: null, diffs: [], selectedView: "overview" };
  const calls = [];
  const load = runInNewContext(body + "\nloadFull", {
    state, document: { getElementById: () => ({}) }, renderAll() {},
    async dispatch(op, args) {
      calls.push([op, args.taskId]);
      return { ok: true, data: { items: [{ id: "other", checkpointIds: ["bad"] }] } };
    },
  });
  await load("missing", { keepSelection: false, isCurrent: () => true });
  assert.equal(state.card, null);
  assert.deepEqual(calls, [["timeline.get", "missing"]]);
});

test("HUD queues a single trailing batch during a burst", async () => {
  const hud = readFileSync(new URL("../desktop_ui_v2/hud.js", import.meta.url), "utf8");
  const body = hud.slice(hud.indexOf("  let _pollInFlight"), hud.indexOf("  async function refreshSections"));
  let release, calls = 0;
  const poll = runInNewContext(body + "\npollLoop", {
    refreshSections() {
      if (++calls === 1) return new Promise(resolve => { release = resolve; });
    },
  });
  const p = poll();
  assert.equal(poll(), p);
  assert.equal(poll(), p);
  release();
  await p;
  assert.equal(calls, 2);
});

test("live-only updates preserve existing card nodes and follow the bottom", () => {
  const window = {};
  runInNewContext(source, { window, document: {} });
  const scroll = { scrollHeight: 300, scrollTop: 200, clientHeight: 100 };
  const node = { innerHTML: "old", closest: s => s === "details" ? { open: true } : scroll };
  let writes = 0;
  const main = {
    dataset: {}, scrollTop: 0, addEventListener() {},
    set innerHTML(value) { writes++; },
    querySelectorAll: s => s === "[data-live-reply]" ? [node] : [],
  };
  const render = value => window.opsChat.replaceCard(main, "same",
    '<div class="td-chat-text" data-live-reply>' + value + '</div>', { skipUnchanged: true });
  render("old");
  render("new &lt;code&gt;");
  assert.equal(writes, 1);
  assert.equal(scroll.scrollTop, 300);
  assert.equal(node.innerHTML, "new &lt;code&gt;");
  scroll.scrollTop = 3;
  render("another");
  assert.equal(scroll.scrollTop, 3);
});

function createScroller(clientHeight, scrollHeight, top, maxTop, minTop = 0) {
  return {
    clientHeight,
    scrollHeight,
    dataset: {},
    get scrollTop() { return top; },
    set scrollTop(value) { top = Math.max(minTop, Math.min(maxTop, value)); },
    addEventListener() {},
  };
}

function fixture({ innerTop = 99.2, innerMin = 0, outerTop = 50, cardOffset = 20 } = {}) {
  const frames = new Map();
  let frameId = 0;
  let wheel;
  const target = {};
  const inner = createScroller(100, 200, innerTop, 99.2, innerMin);
  const outer = createScroller(400, 800, outerTop, 400);
  inner.contains = (element) => element === target;
  inner.closest = () => card;
  const card = {
    open: true,
    dataset: { turnKey: "turn" },
    querySelector: () => inner,
    querySelectorAll: () => [],
    addEventListener() {},
    getBoundingClientRect() {
      const top = cardOffset + outerTop - outer.scrollTop;
      return { top, bottom: top + 150, height: 150 };
    },
  };
  Object.assign(outer, {
    clientTop: 0,
    contains: (element) => element === target,
    querySelectorAll: (selector) => selector.startsWith("details") ? [card] : [],
    getBoundingClientRect: () => ({ top: 0 }),
    addEventListener(type, handler) { if (type === "wheel") wheel = handler; },
  });
  const window = {
    requestAnimationFrame(callback) {
      frames.set(++frameId, callback);
      return frameId;
    },
    cancelAnimationFrame(id) { frames.delete(id); },
  };
  runInNewContext(source, {
    window,
    document: { elementFromPoint: () => target },
    getComputedStyle: () => ({ paddingTop: "0", paddingBottom: "0" }),
    performance: { now: () => 0 },
  });
  window.opsChat.replaceCard(outer, "task", "");
  return {
    inner,
    outer,
    scroll(deltaY) {
      let prevented = false;
      wheel({ target, deltaMode: 0, deltaX: 0, deltaY, cancelable: true,
        preventDefault() { prevented = true; },
      });
      assert.equal(prevented, true);
      for (let i = 0; i < 32 && frames.size; i++) {
        const callbacks = [...frames.values()];
        frames.clear();
        callbacks.forEach((callback) => callback());
      }
      assert.equal(frames.size, 0, "wheel animation settles");
    },
  };
}

test("downward wheel hands off at Chromium's fractional maximum", () => {
  const { inner, outer, scroll } = fixture({ innerTop: 98.2 });
  scroll(12);
  assert.equal(inner.scrollTop, 99.2);
  assert.equal(outer.scrollTop, 61);
});

test("upward wheel hands off when the inner scroller cannot move", () => {
  const { inner, outer, scroll } = fixture({ innerTop: 0.8, innerMin: 0.8 });
  scroll(-12);
  assert.equal(inner.scrollTop, 0.8);
  assert.equal(outer.scrollTop, 38);
});

test("an upward reveal blocked by the outer edge still scrolls the chat", () => {
  const { inner, outer, scroll } = fixture({ innerTop: 40, outerTop: 0, cardOffset: -10 });
  scroll(-12);
  assert.equal(outer.scrollTop, 0);
  assert.equal(inner.scrollTop, 28);
});

test("a fractional reveal does not steal travel from the chat", () => {
  const { inner, outer, scroll } = fixture({ innerTop: 40, cardOffset: -0.3 });
  scroll(-12);
  assert.equal(outer.scrollTop, 50);
  assert.equal(inner.scrollTop, 28);
});

test("rounding does not cap the inner range below Chromium's actual maximum", () => {
  const { inner, outer, scroll } = fixture();
  inner.scrollHeight = 199;
  scroll(12);
  assert.equal(inner.scrollTop, 99.2);
  assert.equal(outer.scrollTop, 62);
});

const logPath = String.raw`C:\Users\long-profile-name\long-log-directory\cmd_1797000356583_bca4ab.log`;
const escapeHtml = (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");

function renderReply({ lang = "zh-CN", responsePreview, durationMs, jobRef = {} }) {
  const window = {};
  runInNewContext(modelSource + "\n" + source, { window });
  return window.opsChat.render([
    {
      action: "agent_delegate", jobId: "job", engine: "codex", createdAt: "2026-12-11T23:44:01Z",
      model: "gpt-6.2-sol", effort: "medium", jobStatus: "completed",
      responsePreview, durationMs, fullLogPath: logPath, tokenUsage: { totalTokens: 233607 },
    },
    {
      action: "agent_job_status", jobId: "job", ts: 1797032660,
      pollCount: 3, pollSpanSec: 17, jobRef,
    },
  ], {
    lang, esc: escapeHtml,
    formatTime: (value) => value.slice(11, 19),
    formatAction: () => "Execute",
    formatStatus: (value) => value,
    renderStep: () => "",
  }).entriesHtml;
}

test("reply strips digest wrappers and renders compact localized pills and log actions", () => {
  const html = renderReply({
    responsePreview: `[Codex · gpt-6.2-sol] status=completed | session=abc\r\n\r\nReply <body>\r\n\r\nFull log: ${logPath}`,
    durationMs: 116600,
    jobRef: { durationMs: 31000 },
  });
  assert.match(html, /data-collapse-caret[\s\S]*#1[\s\S]*💬[\s\S]*多模型协作对话[\s\S]*class="td-ops-meta td-ops-inline-time"><span>23:44:01<\/span>[\s\S]*1 轮对话[\s\S]*<\/summary>/);
  assert.match(html, /<strong>gpt 6\.2 sol 中<\/strong><span class="pill ok">completed/);
  assert.doesNotMatch(html, /<strong>Codex<\/strong>/);
  assert.match(html, /<span class="pill">233\.6k tok<\/span>/);
  assert.ok(html.includes('<span class="pill">1分57秒</span>'));
  assert.match(html, /class="td-chat-text">Reply &lt;body><\/div>/);
  assert.doesNotMatch(html, /status=completed|Full log:|轮询|Polled|31秒|17秒/);
  assert.doesNotMatch(html, /td-chat-log-path|td-chat-log-button/);
  assert.ok(html.includes(`data-ctx-log-path="${logPath}"`));
  assert.match(html, /data-ctx-bubble="1" data-ctx-target="reply" data-ctx-job-id="job"/);
});

test("reply keeps real paragraphs and falls back to job ref duration or poll span", () => {
  const preview = "[AGY · model] status=completed\n\nFull log: mentioned in the reply\n\nFinal paragraph\n\nFull log (distilled above): /tmp/log\ncontinued footer";
  let html = renderReply({ lang: "en", responsePreview: preview, jobRef: { durationMs: 42400 } });
  assert.match(html, /<strong>gpt 6\.2 sol medium<\/strong><span class="pill ok">completed/);
  assert.match(html, /<span class="pill">42s<\/span>/);
  assert.match(html, /Full log: mentioned in the reply\n\nFinal paragraph<\/div>/);
  assert.doesNotMatch(html, /status=completed|distilled above|continued footer|Polled/);
  const agyHtml = renderPollingSteps([
    { action: "agent_consult", jobId: "agy1", ts: 10, engine: "agy", model: "gemini-4-hydrogen-medium", effort: "medium", status: "completed", responsePreview: "ok" },
  ], "zh").entriesHtml;
  assert.match(agyHtml, /<strong>gemini 4 hydrogen 中<\/strong><span class="pill ok">completed/);
  assert.doesNotMatch(agyHtml, /hydrogen-medium/);
  html = renderReply({ lang: "en", responsePreview: preview });
  assert.match(html, /<span class="pill">17s<\/span>/);
  assert.ok(html.includes(`data-ctx-log-path="${logPath}"`));
});

test("stepRawAttrs attaches data-raw-summary and data-raw-action for right-click raw modal", () => {
  const window = {};
  runInNewContext(modelSource + "\n" + source, { window });
  const attrs = window.opsChat.stepRawAttrs({ action: "git_ship", summary: logPath }, escapeHtml);
  assert.ok(attrs.includes(`data-raw-summary="${escapeHtml(logPath)}"`));
  assert.ok(attrs.includes('data-raw-action="git_ship"'));
  assert.equal(window.opsChat.stepRawAttrs({ action: "git_ship", summary: "" }, escapeHtml), "");
});

function renderPollingSteps(steps, lang = "en", usage = null) {
  const window = {};
  runInNewContext(modelSource + "\n" + source, { window });
  return window.opsChat.render(steps, {
    lang, usage, esc: escapeHtml, formatTime: () => "", formatAction: (value) => value,
    formatStatus: (value) => value,
    renderStep: (step) => `<div class="tool">${escapeHtml(step.summary || step.log)}</div>`,
  });
}

test("polls timestamped before their root enrich a single engine turn", () => {
  const result = renderPollingSteps([
    { action: "agent_consult", jobId: "job", ts: 20, summary: "Root request" },
    {
      action: "agent_job_status", ts: 10, status: "succeeded",
      jobRef: { jobId: "job", engine: "codex", summaryPreview: "Merged result" },
    },
  ]);
  assert.doesNotMatch(result.entriesHtml, /class="tool"/);
  assert.equal((result.entriesHtml.match(/class="td-chat-turn"/g) || []).length, 1);
  assert.match(result.entriesHtml, /Root request/);
  assert.match(result.entriesHtml, /Merged result/);
});

test("orphan and unidentified normal polls are invisible, while errors remain visible", () => {
  const result = renderPollingSteps([
    { action: "agent_job_status", jobId: "orphan", status: "running", summary: "Orphan query" },
    { action: "agent_job_status", status: "succeeded", log: "Unidentified query" },
    { action: "agent_job_status", status: "timed_out", log: "Query error" },
  ]);
  assert.equal(result.summaryHtml, "");
  assert.equal(result.entriesHtml, '<div class="tool">Query error</div>');
});

test("normal poll logs stay out of chat notes even when there is no reply preview", () => {
  const result = renderPollingSteps([
    { action: "agent_consult", jobId: "job", ts: 1, jobStatus: "running" },
    { action: "agent_job_status", jobId: "job", ts: 2, status: "succeeded", log: "Poll noise" },
    { action: "agent_job_status", jobId: "job", ts: 3, status: "failed", log: "Poll failed" },
    { action: "agent_job_cancel", jobId: "job", ts: 4, status: "ok", log: "Cancelled by user" },
  ]);
  assert.doesNotMatch(result.entriesHtml, /Poll noise/);
  assert.match(result.entriesHtml, /Poll failed/);
  assert.match(result.entriesHtml, /Cancelled by user/);
});

test("tool steps and grouped engine turns render in timestamp order with usage in the chat summary", () => {
  const { summaryHtml, entriesHtml } = renderPollingSteps([
    { action: "agent_delegate", jobId: "second", ts: 40, summary: "Second request" },
    { action: "run_command", ts: 30, summary: "Between requests" },
    { action: "agent_job_cancel", jobId: "first", ts: 60, log: "Cancelled first" },
    { action: "agent_consult", callId: "consult-call", jobId: "first", ts: 20, summary: "First request" },
    { action: "read_file", ts: 10, summary: "Before requests" },
    { action: "agent_job_status", jobId: "second", ts: 50, jobRef: { summaryPreview: "Second response" } },
  ], "zh", { totalTokens: 150, quotaAfter: { codex5h: 80 } });
  assert.equal(summaryHtml, "");
  assert.match(entriesHtml, /<summary[\s\S]*150 tok[\s\S]*5h 80%[\s\S]*<\/summary>/);
  assert.doesNotMatch(entriesHtml, /<details[^>]*\bopen\b/);
  assert.equal((entriesHtml.match(/<details/g) || []).length, 1);
  assert.match(entriesHtml, /Before requests[\s\S]*data-turn-key="chat:unified"[\s\S]*First request[\s\S]*Cancelled first[\s\S]*td-verify-fold[\s\S]*Between requests[\s\S]*Second request[\s\S]*Second response/);
});

test("the archive can still request grouped conversation HTML and ordinary steps", () => {
  const window = {};
  runInNewContext(modelSource + "\n" + source, { window });
  const { ordinarySteps, chatHtml } = window.opsChat.render([
    { action: "read_file", summary: "Read file" },
    { action: "agent_consult", summary: "Consult" },
    { action: "agent_delegate", summary: "Delegate" },
  ], {
    lang: "en", esc: escapeHtml, formatTime: () => "", formatAction: (value) => value,
    formatStatus: (value) => value,
  });
  assert.equal(ordinarySteps[0].st.summary, "Read file");
  assert.equal((chatHtml.match(/<details/g) || []).length, 1);
  assert.equal((chatHtml.match(/class="td-chat-turn"/g) || []).length, 2);
});

test("refresh matches each engine turn by key and preserves collapse and live scroll", () => {
  const makeTurn = (key, { open = true, top = 0, max = 100, live = false } = {}) => {
    const scroll = createScroller(100, 100 + max, top, max);
    return {
      scroll, open, dataset: { turnKey: key },
      querySelector: (selector) => selector === ".td-chat-scroll" ? scroll : live ? {} : null,
      addEventListener() {},
    };
  };
  const live = makeTurn("call-1", { top: 95, live: true });
  const closed = makeTurn("call-2", { open: false });
  closed.scroll.dataset.savedScrollTop = "40";
  const finished = makeTurn("call-1", { max: 150 });
  const refreshed = makeTurn("call-2");
  const main = {
    dataset: { opsChatId: "ops_42" },
    scrollTop: 65,
    turns: [live, closed],
    set innerHTML(_html) { this.turns = [refreshed, finished]; this.scrollTop = 0; },
    querySelectorAll(selector) { return selector.startsWith("details") ? this.turns : []; },
    addEventListener() {},
  };
  const window = { collapseAnim: { isOpen: (turn) => turn.open } };
  runInNewContext(modelSource + "\n" + source, { window });
  window.opsChat.replaceCard(main, "ops_42", "refreshed");
  assert.equal(main.scrollTop, 65);
  assert.equal(finished.scroll.scrollTop, 150);
  assert.equal(refreshed.open, false);
  assert.equal(Number(refreshed.scroll.dataset.savedScrollTop), 40);
});

test("adjacent mergeable steps stay grouped across mid-group errors and badge only real errors", () => {
  const steps = ["ok", "completed", "denied", "ok"].map((status, i) => ({
    id: String(i), action: "project_inspect", status, ts: i + 1,
    summary: ["读 hud.js", '读 ops_chat.js；搜 "loadProjects" +1', "Denied", "Read alone"][i],
  }));
  const { entriesHtml, summaryHtml } = renderPollingSteps(steps, "zh", { totalTokens: 4 });
  assert.match(summaryHtml, /4 tok/);
  assert.equal((entriesHtml.match(/<details/g) || []).length, 1);
  assert.doesNotMatch(entriesHtml, /<details[^>]*\bopen\b/);
  assert.match(entriesHtml, /td-group-err-badge">含 1 项异常<\/span>/);
  assert.match(entriesHtml, /project_inspect 4 次[\s\S]*读 hud\.js[\s\S]*Denied[\s\S]*Read alone[\s\S]*<\/details>/);
});

test("card expansion persists by task and key and restores closed state", () => {
  const values = new Map();
  const window = { localStorage: { getItem: (key) => values.get(key), setItem: (key, value) => values.set(key, value) } };
  const makeCard = (task, key) => {
    const card = { dataset: { turnKey: key }, addEventListener(_type, callback) { this.toggle = callback; } };
    window.opsChat.restoreExpansion(card, task);
    return card;
  };
  runInNewContext(source, { window });
  const initial = makeCard("task", "group:1");
  assert.equal(initial.open, false);
  initial.open = true;
  initial.toggle();
  runInNewContext(source, { window });
  const reopened = makeCard("task", "group:1");
  assert.equal(reopened.open, true);
  assert.equal(makeCard("other-task", "group:1").open, false);
  reopened.open = false;
  reopened.toggle();
  assert.equal(makeCard("task", "group:1").open, false);
});

test("model labels strip display separators while preserving versions and effort", () => {
  const window = {};
  runInNewContext(modelSource, { window });
  const format = window.formatModelLabel;
  assert.equal(format({ model: "gpt-6.2·sol", effort: "medium", lang: "zh-CN" }), "gpt 6.2 sol 中");
  assert.equal(format({ model: "claude-opus-5.5-medium", engine: "agy" }), "claude opus 5.5 medium");
  assert.equal(format({ engine: "codex", effort: "high", lang: "zh-CN" }), "Codex 高");
  assert.equal(format({ model: "auto", effort: "auto", engine: "gemini_web", lang: "zh-CN" }), "Gemini Web");
  assert.equal(format({ model: "auto", effort: "auto", engine: "gemini_web_2", lang: "zh-CN" }), "Gemini Web 2");
  assert.equal(format({ model: "claude-opus-5.5-max", engine: "agy", lang: "zh-CN" }), "claude opus 5.5 极高");
  assert.equal(format({ model: "Neon", effort: "auto", engine: "gemini_web", lang: "zh-CN" }), "Neon");
  assert.equal(format({ model: "auto", effort: "auto", lang: "zh-CN" }), "自动");
  assert.equal(format({ model: "auto", effort: "auto", lang: "en" }), "auto");
});

test("intraline diff marks only meaningful one-to-one edits", () => {
  const window = {};
  runInNewContext(diffSource, { window });
  const marks = (diff) => window.taskDetailDiff.parseDiffOps(diff, escapeHtml)
    .flatMap((op) => [...(op.dels || []), ...(op.adds || [])]).map((line) => line.html).join("\n");
  assert.match(marks("@@ -1 +1 @@\n-  const threshold = 1;\n+  const threshold = 2;"), /diff-hl-add/);
  assert.doesNotMatch(marks("@@ -1 +1 @@\n-     old();\n+     new();"), /diff-hl-/);
  for (const [removed, added] of [[2, 3], [6, 10]]) {
    const lines = ["@@ -1 +1 @@", ...Array(removed).fill("-const threshold = 1;"), ...Array(added).fill("+const threshold = 2;")];
    assert.doesNotMatch(marks(lines.join("\n")), /diff-hl-/);
  }
});

const mergedFixture = [
  { action: "read_file", status: "ok", ts: 1, summary: "Read before commands" },
  ...["first command", "second command"].map((summary, index) => ({
    action: "run_command", status: "ok", ts: index + 2, summary,
  })),
  ...['["add", "--", "file.txt"]', '["commit", "-m", "update"]', '["push"]'].map((summary, index) => ({
    action: "git_exec", status: "succeeded", ts: index + 4, createdAt: `2026-12-12 03:24:2${index}`,
    projectId: "job", source: "Gemini 客户端", callId: `call-${index}`, summary,
  })),
];

test("merged cards number visible entries and use compact summaries and children", () => {
  const window = {};
  runInNewContext(modelSource + "\n" + source, { window });
  const { entriesHtml } = window.opsChat.render(mergedFixture, {
    lang: "zh-CN", esc: escapeHtml, formatTime: (value) => value,
    formatAction: (action) => ({ git_exec: "执行 Git 操作", run_command: "运行本地命令" })[action],
    formatStatus: () => "成功",
    renderStep: (_step, index) => `<span class="td-ops-idx">#${index + 1}</span>`,
  });
  assert.deepEqual([...entriesHtml.matchAll(/td-ops-idx">#(\d+)/g)].map((match) => match[1]), ["1", "2", "3"]);
  assert.equal(window.opsChat.displayStepCount(mergedFixture), 3);
  assert.match(entriesHtml, /运行本地命令 2 次/);
  const gitCard = entriesHtml.split("</details>")[1];
  const [summary, children] = gitCard.split("</summary>");
  assert.match(summary, /data-collapse-caret[\s\S]*#3[\s\S]*执行 Git 操作[\s\S]*03:24:22[\s\S]*成功[\s\S]*执行 Git 操作 3 次/);
  assert.doesNotMatch(summary, /file\.txt|commit|push|Gemini 客户端/);
  assert.doesNotMatch(children, /td-ops-idx|执行 Git 操作|td-chat-scroll|Gemini 客户端|call-0/);
  assert.equal((children.match(/class="td-ops-step td-merged-step"/g) || []).length, 3);
  assert.match(children, /✅<\/span><span>2026-12-12 03:24:20<\/span>[\s\S]*成功[\s\S]*file\.txt/);
});

test("HUD shows newest first with the same chronological numbers as task detail", () => {
  const hudSource = readFileSync(new URL("../desktop_ui_v2/hud_cards.js", import.meta.url), "utf8");
  const window = { GeminiBridgeHud: {} };
  const list = { innerHTML: "" };
  const document = {
    querySelector: () => null,
    querySelectorAll: () => [],
    getElementById: (id) => id === "hud-ops-list" ? list : null,
  };
  runInNewContext([labelsSource, modelSource, source, hudSource].join("\n"), { window, document });
  window.GeminiBridgeHud.createCards({
    state: {
      lang: "zh-CN", opsChatExpansion: new Map(), opsCardExpansion: new Map(),
      opsGroups: [{ id: "task", title: "Task", steps: mergedFixture }],
    },
    esc: escapeHtml,
    t: (key, vars) => key === "hud.stepsBadge" ? `${vars.count}步` : key,
  }).renderOpsGroups();
  assert.match(list.innerHTML, /3步/);
  assert.deepEqual([...list.innerHTML.matchAll(/ops-step-idx">(\d+)\./g)].map((match) => match[1]), ["3", "2", "1"]);
  assert.ok(list.innerHTML.indexOf("执行 Git 操作 · 3 次") < list.innerHTML.indexOf("运行本地命令 · 2 次"));
  assert.match(list.innerHTML, /执行 Git 操作 · 3 次/);
  assert.match(list.innerHTML, /运行本地命令 · 2 次/);
});

test("step summaries render structured Git commands and preserve the original", () => {
  const window = {};
  runInNewContext(source, { window });
  const render = (action, summary, log) => window.opsChat.stepContent({ action, summary, log }, escapeHtml, "zh-CN");
  const repo = "E:\\job\\repo";
  const path = repo + "\\docs\\a.md";
  const sourceSummary = `执行 Git 操作: ${JSON.stringify(["add", "--", "docs/a.md", "docs/a.md"])} · ${repo}, ${path}, ${path}`;
  const html = render("git_exec", sourceSummary, "original log");
  assert.match(html, /git add · 1 个文件/);
  assert.equal((html.match(/<li /g) || []).length, 1);
  assert.ok(html.includes(`<li title="${path}"><strong>a.md</strong>`));
  assert.ok(html.includes(`data-raw-summary="${escapeHtml(sourceSummary)}"`));
  assert.ok(!html.includes("td-chat-log-button"));
  assert.match(html, /td-ops-log">original log/);

  const message = 'Keep "] · marker" and <text>';
  const commit = render("git_exec", `执行 Git 操作：${JSON.stringify(["commit", "-m", message])} · ${repo}`);
  assert.match(commit, /<strong>git commit<\/strong>/);
  assert.ok(commit.includes(`class="td-ops-summary">${escapeHtml(message)}</div>`));
  assert.match(render("git_exec", `Run a Git operation: ["push","origin","main"] · ${repo}`), /<strong>git push origin main<\/strong>/);
  const malformed = '执行 Git 操作: ["add", broken] · E:\\job\\repo';
  assert.equal(render("git_exec", malformed), `<div class="td-ops-summary" data-raw-summary="${escapeHtml(malformed)}" data-raw-action="git_exec">${escapeHtml(malformed)}</div>`);
});

test("file paths are deduplicated by full path and probe and command sections stay readable", () => {
  const window = {};
  runInNewContext(source, { window });
  const render = (action, summary) => window.opsChat.stepContent({ action, summary }, escapeHtml);
  const files = render("read_project_files", "读取项目文件。 · E:\\repo\\src\\a.js, E:/repo/src/a.js, E:\\repo\\test\\a.js");
  assert.match(files, /读取 2 个文件/);
  assert.match(files, /title="E:\/repo\/src\/a\.js"><strong>a\.js<\/strong>[\s\S]*title="E:\\repo\\test\\a\.js"><strong>a\.js<\/strong>/);
  const probe = render("project_inspect", '读 file.js；搜 "term"；列 src、tests');
  assert.ok(probe.includes("读：file.js"));
  assert.ok(probe.includes("搜：&quot;term&quot;"));
  assert.ok(probe.includes("列目录：src、tests"));
  assert.ok(!probe.includes("td-summary-items"));
  const probeWithPaths = render(
    "project_inspect",
    '读 desktop_ui.py、project_edit.py +1；搜 "list_local_skills" +3 · E:\\repo\\src\\a.py, E:\\repo\\tests\\b.py',
  );
  assert.ok(probeWithPaths.includes("搜：&quot;list_local_skills&quot; +3</li>"));
  assert.ok(!probeWithPaths.includes("读：desktop_ui.py"));
  assert.match(probeWithPaths, /title="E:\\repo\\src\\a\.py"><strong>a\.py<\/strong>[\s\S]*title="E:\\repo\\tests\\b\.py"><strong>b\.py<\/strong>/);
  assert.ok(probeWithPaths.includes('title="E:\\repo\\src\\a.py"'));
  assert.ok(probeWithPaths.includes("data-raw-summary="));
  const probeReadOnly = render(
    "project_inspect",
    "读 a.py、b.py · E:\\repo\\src\\a.py, E:\\repo\\src\\b.py",
  );
  assert.match(probeReadOnly, /<strong>读取 2 个文件<\/strong>/);
  assert.match(probeReadOnly, /<strong>a\.py<\/strong>[\s\S]*<strong>b\.py<\/strong>/);
  const probeSearchOnly = render("project_inspect", '搜 "needle" · E:\\repo');
  assert.ok(probeSearchOnly.includes("搜：&quot;needle&quot;</li>"));
  assert.ok(!probeSearchOnly.includes("<strong>repo</strong>"));
  const probeSymbol = render("project_inspect", "符 a.py:Foo.bar · E:\\repo\\src\\a.py");
  assert.ok(probeSymbol.includes("符号：a.py:Foo.bar</li>"));
  assert.match(probeSymbol, /<strong>a\.py<\/strong>/);
  const probeOutline = render("project_inspect", "纲 a.py · E:\\repo\\src\\a.py");
  assert.match(probeOutline, /<strong>读取 1 个文件<\/strong>/);
  assert.ok(!probeOutline.includes("大纲："));
  assert.match(probeOutline, /<strong>a\.py<\/strong>/);
  const command = 'echo "x · y"\r\n  echo "quoted"';
  const html = render("run_command", command + " · E:\\repo");
  assert.ok(html.includes(`<pre class="td-summary-command"><code>${escapeHtml(command)}</code></pre>`));
  assert.ok(html.includes('class="td-summary-cwd" title="E:\\repo"'));
  assert.ok(html.indexOf("td-summary-cwd") < html.indexOf("td-summary-command"));
  assert.ok(html.includes(`data-raw-summary="${escapeHtml(command + " · E:\\repo")}"`));
  const ambiguous = "读取项目文件。 · E:\\repo\\file, unknown.txt";
  assert.equal(render("read_project_files", ambiguous), `<div class="td-ops-summary" data-raw-summary="${escapeHtml(ambiguous)}" data-raw-action="read_project_files">${ambiguous}</div>`);
});

test("long summary lists render flat without secondary folding and expose data-raw-summary", () => {
  const window = {};
  runInNewContext(source, { window });
  const raw = "读取项目文件。 · " + Array.from({ length: 6 }, (_, i) => `E:\\repo\\${i}.js`).join(", ");
  const list = window.opsChat.stepContent({ action: "read_project_files", summary: raw }, escapeHtml);
  assert.equal((list.match(/<li /g) || []).length, 6);
  assert.ok(!list.includes("td-summary-more"));
  assert.ok(list.includes(`data-raw-summary="${escapeHtml(raw)}"`));
  assert.ok(!list.includes("data-copy-summary"));
});

test("HUD status pill distinguishes normal and model-assisted completed/error tasks", () => {
  const hudSource = readFileSync(new URL("../desktop_ui_v2/hud_cards.js", import.meta.url), "utf8");
  const renderPill = (group) => {
    const window = { GeminiBridgeHud: {} };
    const list = { innerHTML: "" };
    const document = {
      querySelector: () => null,
      querySelectorAll: () => [],
      getElementById: (id) => id === "hud-ops-list" ? list : null,
    };
    runInNewContext([labelsSource, modelSource, source, hudSource].join("\n"), { window, document });
    window.GeminiBridgeHud.createCards({
      state: {
        lang: "zh-CN", opsChatExpansion: new Map(), opsCardExpansion: new Map(),
        opsGroups: [{ id: "g1", title: "Task", steps: [{ action: "read_file", status: "ok", summary: "Read" }], ...group }],
      },
      esc: escapeHtml,
      t: (key, vars) => ({
        "hud.statusDone": "已完成", "hud.opsFailed": "含异常", "hud.statusRunning": "执行中",
        "hud.stepsBadge": `${vars?.count}步`, "hud.filesBadge": `${vars?.count}文件`, "hud.chatMissingBadge": "待补录",
      }[key] || key),
    }).renderOpsGroups();
    return list.innerHTML;
  };
  assert.match(renderPill({ hasError: false }), /class="pill ok hud-steps-pill" title="已完成"><svg class="hud-st-svg"[^>]*>.*<\/svg><span>1步<\/span><\/span>/);
  assert.match(renderPill({ hasError: true }), /class="pill warn hud-steps-pill" title="含异常"><svg class="hud-st-svg"[^>]*>.*<\/svg><span>1步<\/span><\/span>/);
  assert.match(renderPill({ hasError: false, usageSummary: { byEngine: { codex: { totalTokens: 10 } } } }), /class="pill model-done hud-steps-pill" title="已完成"><svg class="hud-st-svg"[^>]*>.*<\/svg><span>1步<\/span><\/span>/);
  assert.match(renderPill({ hasError: true, usageSummary: { byEngine: { codex: { totalTokens: 10 } } } }), /class="pill model-warn hud-steps-pill" title="含异常"><svg class="hud-st-svg"[^>]*>.*<\/svg><span>1步<\/span><\/span>/);
  assert.match(renderPill({ hasError: true, steps: [{ action: "agent_consult", engine: "agy", status: "error" }] }), /class="pill model-warn hud-steps-pill" title="含异常"><svg class="hud-st-svg"[^>]*>.*<\/svg><span>1步<\/span><\/span>/);
  assert.match(renderPill({ isActive: true }), /class="pill warn hud-steps-pill" title="执行中"><svg class="hud-st-svg"[^>]*>.*hud-dot-1.*<\/svg><span>1步<\/span><\/span>/);
  assert.doesNotMatch(renderPill({ chatCanCatchUp: false }), /hud-chat-missing-pill/);
  assert.match(renderPill({ fileCount: 2, chatCanCatchUp: true }),
    /class="pill hud-files-pill">2文件<\/span>\s*<span class="pill warn hud-chat-missing-pill" title="待补录">待补录<\/span>/);
  assert.match(renderPill({ chatSyncState: { status: "done", hasMoreHistory: true } }), /hud-chat-missing-pill/);
  assert.doesNotMatch(renderPill({ chatSyncState: { status: "syncing", hasMoreHistory: true } }), /hud-chat-missing-pill/);
});

test("HUD refreshes the same card when only its chat sync revision or eligibility changes", () => {
  const hudSource = readFileSync(new URL("../desktop_ui_v2/hud_cards.js", import.meta.url), "utf8");
  const window = { GeminiBridgeHud: {} }, list = { innerHTML: "" };
  let renders = 0;
  const document = { querySelector: () => null, querySelectorAll: () => [], getElementById: id => id === "hud-ops-list" ? list : null };
  runInNewContext([labelsSource, modelSource, source, hudSource].join("\n"), { window, document });
  const card = { id: "ops_2", title: "Task", chatId: "chat", steps: [{ action: "read_file", status: "ok", summary: "Read" }],
    chatSyncState: { status: "partial", revision: 7 }, chatCanCatchUp: true };
  const hud = window.GeminiBridgeHud.createCards({
    state: { lang: "zh-CN", opsChatExpansion: new Map(), opsCardExpansion: new Map(), opsGroups: [card] },
    esc: escapeHtml, t: key => (key === "hud.chatMissingBadge" ? (renders++, "待补录") : key),
  });
  hud.renderOpsGroups();
  assert.match(list.innerHTML, /待补录/);
  const initial = renders;
  card.chatSyncState.revision++;
  hud.renderOpsGroups();
  assert.ok(renders > initial);
  card.chatSyncState = { status: "queued", revision: 9, hasMoreHistory: true };
  card.chatCanCatchUp = false;
  hud.renderOpsGroups();
  assert.doesNotMatch(list.innerHTML, /待补录/);
  card.chatSyncState = { status: "done", revision: 10, hasMoreHistory: true };
  hud.renderOpsGroups(); assert.match(list.innerHTML, /待补录/);
  card.chatSyncState = { status: "done", revision: 11, hasMoreHistory: false };
  hud.renderOpsGroups(); assert.doesNotMatch(list.innerHTML, /待补录/);
});

test("Gemini request bubble folds original prompt when promptUiSummary is present and respects localStorage", () => {
  const renderPromptTurn = ({ step = {}, jobRef = {}, stored = null, lang = "zh-CN" } = {}) => {
    const store = new Map();
    if (stored) store.set("gb_plus_reply_raw_expansion", JSON.stringify(stored));
    const window = {
      localStorage: {
        getItem: (k) => (store.has(k) ? store.get(k) : null),
        setItem: (k, v) => store.set(k, String(v)),
      },
    };
    runInNewContext(modelSource + "\n" + source, { window });
    return window.opsChat.render([
      {
        action: "agent_delegate",
        jobId: "job1",
        engine: "codex",
        createdAt: "2026-12-13T06:30:00Z",
        status: "completed",
        promptPreview: "Original long prompt <details>",
        responsePreview: "Short reply",
        ...step,
      },
      {
        action: "agent_job_status",
        jobId: "job1",
        ts: 1797143420,
        jobRef,
      },
    ], {
      lang,
      esc: escapeHtml,
      formatTime: (v) => v.slice(11, 19),
      formatAction: () => "Delegate",
      formatStatus: (v) => v,
      renderStep: () => "",
    }).entriesHtml;
  };

  // 1. Default collapsed when promptUiSummary is present
  const collapsedHtml = renderPromptTurn({
    jobRef: {
      promptUiSummary: "总结：完成前端折叠改造 <ok>",
      promptUiSummaryModel: "qwen3.8-flash",
      promptUiSummaryStatus: "ready",
    },
  });
  assert.match(collapsedHtml, /AI 总结[\s\S]*class="td-chat-summary-block"[\s\S]*总结：完成前端折叠改造 &lt;ok>/);
  assert.doesNotMatch(collapsedHtml, /td-chat-summary-model|qwen3\.8 flash/i);
  assert.match(collapsedHtml, /<button[^>]*class="td-chat-raw-toggle" aria-expanded="false" data-reply-raw-key="prompt:job1">/);
  assert.match(collapsedHtml, /data-fold-panel-key="prompt:job1" hidden>/);
  assert.match(collapsedHtml, /class="td-chat-text td-chat-raw-body">Original long prompt &lt;details><\/div>/);

  // 2. Respects persisted open state in localStorage
  const expandedHtml = renderPromptTurn({
    step: {
      promptUiSummary: "Summary for expanded check",
      promptUiSummaryStatus: "ready",
    },
    stored: [["prompt:job1", true]],
    lang: "en",
  });
  assert.match(expandedHtml, /AI Summary/);
  assert.match(expandedHtml, /<button[^>]*class="td-chat-raw-toggle" aria-expanded="true" data-reply-raw-key="prompt:job1">/);
  assert.doesNotMatch(expandedHtml, /data-fold-panel-key="prompt:job1" hidden/);

  // 3. Flat rendering when promptUiSummary is absent or skipped_short
  const plainHtml = renderPromptTurn({
    step: {
      promptUiSummary: "",
      promptUiSummaryStatus: "skipped_short",
    },
  });
  assert.doesNotMatch(plainHtml, /td-chat-summary-block/);
  assert.doesNotMatch(plainHtml, /td-chat-fold-pair/);
  assert.match(plainHtml, /class="td-chat-text">Original long prompt &lt;details><\/div>/);
});

test("gemini_web chat bubble renders model badge, AI summaries, folded subSteps, and changedFiles", () => {
  const window = {};
  runInNewContext([labelsSource, modelSource, source].join("\n"), { window });
  const { entriesHtml } = window.opsChat.render([
    {
      action: "agent_consult",
      jobId: "me_1797170400000_0001",
      engine: "gemini_web",
      model: "4 Neon",
      effort: "high",
      jobStatus: "completed",
      status: "succeeded",
      createdAt: "2026-12-13T14:00:00Z",
      durationMs: 48000,
      summary: "[Gemini Web] 修复气泡",
      promptPreview: "完整的分身提问正文 <prompt>",
      responsePreview: "[Gemini Web | taskId=me_1797170400000_0001 | status=done]\n详细的分身回复正文 <reply>",
      promptUiSummary: "提问 AI 摘要：修复气泡展示。",
      promptUiSummaryModel: "qwen3.8-flash",
      promptUiSummaryStatus: "ready",
      uiSummary: "回复 AI 摘要：已完成全部修改。",
      uiSummaryModel: "qwen3.8-flash",
      uiSummaryStatus: "ready",
      subSteps: [
        { action: "read_lines", summary: "按行读取代码 · E:\\proj\\ops_groups.py", status: "succeeded" },
        { action: "apply_patch", summary: "精准修改项目文件。 · E:\\proj\\ops_groups.py", status: "succeeded" },
      ],
      changedFiles: [
        "E:\\proj\\backend\\ops_groups.py",
        "E:\\proj\\desktop_ui_v2\\ops_chat.js",
      ],
    },
    {
      action: "agent_job_status",
      jobId: "me_1797170400000_0001",
      ts: 1797170450,
      status: "succeeded",
      summary: "查询任务进度 (me_1797170400000_0001)",
      jobRef: {
        jobId: "me_1797170400000_0001",
        engine: "gemini_web",
        model: "4 Neon",
        effort: "high",
        status: "completed",
        durationMs: 48000,
      },
    },
  ], {
    lang: "zh-CN",
    esc: escapeHtml,
    formatTime: (v) => v.slice(11, 19),
    formatAction: (a) => window.gbLabels.formatActionLabel(a, "zh-CN"),
    formatStatus: (s) => window.gbLabels.formatStepStatus(s, "zh-CN"),
    renderStep: () => "",
  });

  assert.match(entriesHtml, /td-chat-reply-gemini/);
  assert.match(entriesHtml, /<strong>4 Neon 高<\/strong><span class="pill ok td-chat-ai-status"[\s\S]*td-chat-pill-icon[\s\S]*已完成<\/span><\/span>/);
  assert.match(entriesHtml, /<span class="pill">48秒<\/span>/);
  assert.match(entriesHtml, /提问 AI 摘要：修复气泡展示。/);
  assert.match(entriesHtml, /完整的分身提问正文 &lt;prompt>/);
  assert.match(entriesHtml, /回复 AI 摘要：已完成全部修改。/);
  assert.match(entriesHtml, /详细的分身回复正文 &lt;reply>/);
  assert.doesNotMatch(entriesHtml, /\[Gemini Web \|/);
  assert.match(entriesHtml, /data-reply-raw-key="substeps:me_1797170400000_0001">/);
  assert.doesNotMatch(entriesHtml, /data-substeps-running="1"/);
  assert.match(entriesHtml, /展开调查过程（2 步）/);
  assert.match(entriesHtml, /td-chat-fold-pair[\s\S]*td-chat-fold-bar[\s\S]*展开原文[\s\S]*展开调查过程（2 步）[\s\S]*td-chat-fold-panel[\s\S]*td-chat-fold-panel td-chat-substeps/);

  const { entriesHtml: runningHtml } = window.opsChat.render([
    {
      id: "step_gw_run",
      action: "agent_consult",
      engine: "gemini_web",
      jobId: "me_1797170400000_0002",
      status: "running",
      createdAt: "2026-12-13T10:00:00Z",
      jobRef: {
        jobId: "me_1797170400000_0002",
        engine: "gemini_web",
        model: "4 Neon",
        status: "running",
        promptPreview: "Review",
        subSteps: [
          { action: "project_inspect", summary: "读 a.py", status: "ok", createdAt: "2026-12-13T10:00:05Z" },
        ],
      },
    },
  ], {
    lang: "zh-CN",
    esc: escapeHtml,
    formatTime: (v) => v.slice(11, 19),
    formatAction: (a) => window.gbLabels.formatActionLabel(a, "zh-CN"),
    formatStatus: (s) => window.gbLabels.formatStepStatus(s, "zh-CN"),
    renderStep: () => "",
  });
  assert.match(runningHtml, /data-reply-raw-key="substeps:me_1797170400000_0002" data-substeps-running="1">/);
  const closedPass = window.opsChat.formatReviewBadge({
    first: {
      engine: "gemini_web",
      status: "completed",
      uiReview: { verdict: "pass", p0: 0, p1: 0, p2: 0 },
    },
  });
  assert.equal(closedPass?.kind, "pass");
  assert.equal(closedPass?.label, "审核通过");
  const issuesFromAgy = window.opsChat.formatReviewBadge({
    first: {
      engine: "agy",
      status: "completed",
      uiReview: { verdict: "issues", p0: 0, p1: 3, p2: 3 },
    },
  });
  assert.equal(issuesFromAgy?.kind, "issues");
  assert.equal(issuesFromAgy?.label, "发现 3 个 P1 · 3 个 P2");
  assert.deepEqual({ ...issuesFromAgy?.counts }, { P0: 0, P1: 3, P2: 3 });
  const issuesFromCodex = window.opsChat.formatReviewBadge({
    first: {
      engine: "codex",
      status: "completed",
      uiReview: { verdict: "issues", p0: 1, p1: 0, p2: 2 },
    },
  }, { en: true });
  assert.equal(issuesFromCodex?.kind, "issues");
  assert.equal(issuesFromCodex?.label, "Found 1 P0 · 2 P2");
  assert.equal(
    window.opsChat.formatReviewBadge({ first: { engine: "gemini_web", status: "completed", uiReview: { verdict: "none", p0: 0, p1: 0, p2: 0 } } }),
    null,
  );
  assert.equal(
    window.opsChat.formatReviewBadge({ first: { engine: "gemini_web", status: "completed" } }),
    null,
  );
  assert.match(entriesHtml, /按行读取代码 · E:\\proj\\ops_groups\.py/);
  assert.match(entriesHtml, /class="td-chat-changed-files"/);
  assert.match(entriesHtml, /改动文件（2）/);
  assert.match(entriesHtml, /title="E:\\proj\\backend\\ops_groups\.py"><strong>ops_groups\.py<\/strong>/);
  assert.match(entriesHtml, /title="E:\\proj\\desktop_ui_v2\\ops_chat\.js"><strong>ops_chat\.js<\/strong>/);
});

test("Codex/AGY bubbles also render relative changedFiles and HUD highlights gemini_web cards", () => {
  const hudSource = readFileSync(new URL("../desktop_ui_v2/hud_cards.js", import.meta.url), "utf8");
  const window = { GeminiBridgeHud: {} };
  const list = { innerHTML: "" };
  const document = {
    querySelector: () => null,
    querySelectorAll: () => [],
    getElementById: (id) => (id === "hud-ops-list" ? list : null),
  };
  runInNewContext([labelsSource, modelSource, source, hudSource].join("\n"), { window, document });

  const codexHtml = window.opsChat.render([
    {
      action: "agent_delegate",
      jobId: "me_1_abcd",
      engine: "codex",
      model: "gpt-6.2-sol",
      effort: "high",
      jobStatus: "completed",
      responsePreview: "Updated backend logic.",
      changedFiles: ["backend/ops_groups.py"],
    },
  ], {
    lang: "en",
    esc: escapeHtml,
    formatTime: () => "",
    formatAction: (a) => a,
    formatStatus: (s) => s,
    renderStep: () => "",
  }).entriesHtml;
  assert.match(codexHtml, /Changed files \(1\)/);
  assert.match(codexHtml, /title="backend\/ops_groups\.py"><strong>ops_groups\.py<\/strong>/);

  window.GeminiBridgeHud.createCards({
    state: {
      lang: "zh-CN",
      opsChatExpansion: new Map(),
      opsCardExpansion: new Map(),
      opsGroups: [
        {
          id: "g_gwb",
          title: "分身任务",
          hasError: false,
          usageSummary: { byEngine: { gemini_web: { runs: 1, models: ["4 Neon"], efforts: ["high"] } } },
          steps: [
            {
              action: "agent_consult",
              engine: "gemini_web",
              model: "4 Neon",
              effort: "high",
              status: "succeeded",
              summary: "[Gemini Web] 排查问题",
            },
          ],
        },
      ],
    },
    esc: escapeHtml,
    t: (key) => ({ "hud.statusDone": "已完成", "hud.stepsBadge": "1步" }[key] || key),
  }).renderOpsGroups();
  assert.match(list.innerHTML, /class="pill model-done hud-steps-pill" title="已完成"><svg class="hud-st-svg"[^>]*>.*<\/svg><span>1步<\/span><\/span>/);
  assert.match(list.innerHTML, /4 Neon 高/);
  assert.match(list.innerHTML, /class="ops-engine-tag eng-gemini"[^>]*><img src="icons\/avatar-gemini\.png"[^>]*><span>4 Neon 高<\/span><\/span>/);
});

test("applyLive merges promptUiSummary non-destructively during running jobs", () => {
  const detail = readFileSync(new URL("../desktop_ui_v2/task_detail.js", import.meta.url), "utf8");
  const body = detail.slice(detail.indexOf("  function mergeSummaryFields("), detail.indexOf("  async function loadFull("));
  const state = {
    selectedView: "overview",
    card: {
      steps: [
        {
          action: "agent_delegate",
          jobId: "me_live_1",
          jobStatus: "running",
          promptPreview: "Long prompt",
          promptUiSummary: "",
          promptUiSummaryModel: "",
          promptUiSummaryStatus: "pending",
          jobRef: {
            jobId: "me_live_1",
            status: "running",
            promptUiSummary: "",
            promptUiSummaryModel: "",
            promptUiSummaryStatus: "pending",
          },
        },
      ],
    },
  };
  let rendered = 0;
  const applyLive = runInNewContext(body + "\napplyLive", {
    state,
    renderHeader() {},
    renderSidebar() {},
    renderMain() { rendered++; },
  });

  // 1. Live tick brings ready promptUiSummary
  applyLive([{
    jobId: "me_live_1",
    status: "running",
    progress: "writing file",
    liveText: "",
    summaryPreview: "writing file",
    promptUiSummary: "总结：修复实时折叠",
    promptUiSummaryModel: "qwen3.8-flash",
    promptUiSummaryStatus: "ready",
  }]);
  assert.equal(state.card.steps[0].promptUiSummary, "总结：修复实时折叠");
  assert.equal(state.card.steps[0].promptUiSummaryModel, "qwen3.8-flash");
  assert.equal(state.card.steps[0].promptUiSummaryStatus, "ready");
  assert.equal(state.card.steps[0].jobRef.promptUiSummary, "总结：修复实时折叠");
  assert.equal(rendered, 1);

  // 2. Subsequent tick with empty promptUiSummary must NOT clobber existing summary
  applyLive([{
    jobId: "me_live_1",
    status: "running",
    progress: "still running",
    liveText: "partial output",
    summaryPreview: "partial output",
    promptUiSummary: "",
    promptUiSummaryModel: "",
    promptUiSummaryStatus: "",
  }]);
  assert.equal(state.card.steps[0].promptUiSummary, "总结：修复实时折叠");
  assert.equal(state.card.steps[0].promptUiSummaryModel, "qwen3.8-flash");
  assert.equal(state.card.steps[0].promptUiSummaryStatus, "ready");
  assert.equal(state.card.steps[0].jobRef.promptUiSummary, "总结：修复实时折叠");
  assert.equal(state.card.steps[0].responsePreview, "partial output");
  assert.equal(rendered, 2);

  // 3. takeUiSummary merges non-destructively too
  applyLive([{
    jobId: "me_live_1",
    status: "running",
    progress: "summarizing take",
    liveText: "partial output",
    summaryPreview: "partial output",
    takeUiSummary: "独立建议摘要：先收窄范围",
    takeUiSummaryModel: "qwen3.8-flash",
    takeUiSummaryStatus: "ready",
  }]);
  assert.equal(state.card.steps[0].takeUiSummary, "独立建议摘要：先收窄范围");
  assert.equal(state.card.steps[0].jobRef.takeUiSummary, "独立建议摘要：先收窄范围");
  applyLive([{
    jobId: "me_live_1",
    status: "running",
    progress: "still running",
    liveText: "partial output 2",
    summaryPreview: "partial output 2",
    takeUiSummary: "",
    takeUiSummaryModel: "",
    takeUiSummaryStatus: "",
  }]);
  assert.equal(state.card.steps[0].takeUiSummary, "独立建议摘要：先收窄范围");
  assert.equal(state.card.steps[0].takeUiSummaryStatus, "ready");
});

test("reply bubble renders AI review verdict badge inside summary head for all engines and omits on non-review", () => {
  const window = {};
  runInNewContext([labelsSource, modelSource, source].join("\n"), { window });
  const renderOne = (step) => window.opsChat.render([
    {
      action: "agent_consult",
      jobId: "me_1797170400000_0003",
      engine: "gemini_web",
      model: "4 Neon",
      createdAt: "2026-12-15T07:00:00Z",
      ...step,
    },
  ], {
    lang: "zh-CN",
    esc: escapeHtml,
    formatTime: () => "07:00:00",
    formatAction: (a) => a,
    formatStatus: (s) => s,
    renderStep: () => "",
  }).entriesHtml;

  const passHtml = renderOne({
    jobStatus: "completed",
    status: "succeeded",
    uiSummary: "复审通过，未发现 P0/P1/P2 问题。",
    uiSummaryModel: "Qwen3.8 Flash",
    uiSummaryStatus: "ready",
    uiReview: { verdict: "pass", p0: 0, p1: 0, p2: 0 },
    responsePreview: "复审通过（无 P0/P1/P2），可直接提交。",
  });
  assert.match(
    passHtml,
    /td-chat-head[\s\S]*td-chat-review-status td-chat-review-pass[\s\S]*td-chat-pill-icon[\s\S]*审核通过/,
  );
  assert.doesNotMatch(passHtml, /td-chat-summary-model|Qwen3\.8 Flash|td-chat-summary-head/);
  const issuesHtml = renderOne({
    action: "agent_consult",
    engine: "codex",
    jobStatus: "completed",
    status: "succeeded",
    uiSummary: "发现 3 项 P1 与 3 项 P2 问题。",
    uiSummaryModel: "Qwen3.8 Flash",
    uiSummaryStatus: "ready",
    uiReview: { verdict: "issues", p0: 0, p1: 3, p2: 3 },
    responsePreview: "完整审核报告...",
  });
  assert.match(
    issuesHtml,
    /td-chat-head[\s\S]*td-chat-review-status td-chat-review-issues[\s\S]*td-chat-pill-icon[\s\S]*发现 3 个 P1 · 3 个 P2/,
  );
  assert.doesNotMatch(issuesHtml, /td-chat-summary-model|Qwen3\.8 Flash/);
  const nonReviewHtml = renderOne({
    action: "agent_consult",
    engine: "agy",
    jobStatus: "completed",
    status: "succeeded",
    uiSummary: "该文件负责前端任务详情渲染与状态同步。",
    uiSummaryModel: "Qwen3.8 Flash",
    uiSummaryStatus: "ready",
    uiReview: { verdict: "none", p0: 0, p1: 0, p2: 0 },
    responsePreview: "该文件负责前端任务详情渲染与状态同步。",
  });
  assert.doesNotMatch(nonReviewHtml, /td-chat-review-status|td-chat-summary-model|Qwen3\.8 Flash/);
  assert.match(nonReviewHtml, /td-chat-head[\s\S]*pill ok td-chat-ai-status[\s\S]*td-chat-pill-icon/);

  const shortNoteHtml = renderOne({
    action: "agent_consult",
    engine: "gemini_web",
    jobStatus: "completed",
    status: "succeeded",
    uiSummaryStatus: "skipped_short",
    responsePreview: "[note] 提示一\n\n[note] 提示二\n\n无 P0/P1/P2，通过",
  });
  assert.doesNotMatch(shortNoteHtml, /td-chat-review-status/);
  assert.match(shortNoteHtml, /\[note\] 提示一\n\[note\] 提示二\n无 P0\/P1\/P2，通过/);
});

test("GEMINI_TAKE bubble folds with takeUiSummary and respects persisted expansion", () => {
  const store = new Map();
  const window = {
    localStorage: {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
    },
  };
  runInNewContext([labelsSource, modelSource, source].join("\n"), { window });
  const steps = [{
    action: "agent_consult",
    jobId: "me_take_1",
    engine: "codex",
    status: "completed",
    promptPreview: "[[GEMINI_TAKE]]\n这是很长的独立判断原文，包含多个设计权衡。\n[[/GEMINI_TAKE]]\n请帮我盲审方案",
    takeUiSummary: "精简判断：优先保持无破坏合并。",
    takeUiSummaryModel: "qwen3.8-flash",
    takeUiSummaryStatus: "ready",
    responsePreview: "Codex 回复",
  }];
  const opts = {
    lang: "zh-CN", esc: escapeHtml, formatTime: () => "", formatAction: (a) => a, formatStatus: (s) => s, renderStep: () => "",
  };
  const collapsed = window.opsChat.render(steps, opts).entriesHtml;
  assert.match(collapsed, /td-chat-take-bubble[\s\S]*精简判断：优先保持无破坏合并。/);
  assert.match(collapsed, /aria-expanded="false" data-reply-raw-key="take:me_take_1"/);

  store.set("gb_plus_reply_raw_expansion", JSON.stringify([["take:me_take_1", true]]));
  const expanded = window.opsChat.render(steps, opts).entriesHtml;
  assert.match(expanded, /aria-expanded="true" data-reply-raw-key="take:me_take_1"/);
});

test("multi-engine prompt deduplication survives verify nodes and matches substring or promptUiSummary within 180s", () => {
  const window = {};
  runInNewContext([labelsSource, modelSource, source].join("\n"), { window });
  const sharedLong = "请检查 desktop_ui_v2/ops_chat.js 中多方讨论去重与连续步骤合并的边界条件，并确认不会破坏现有卡片展开态。";
  const { entriesHtml } = window.opsChat.render([
    {
      action: "agent_consult",
      jobId: "me_c1",
      engine: "codex",
      ts: 100,
      status: "completed",
      promptPreview: sharedLong,
      promptUiSummary: "审查 ops_chat 去重与合并边界",
      responsePreview: "Codex 观点",
    },
    {
      action: "run_command",
      ts: 110,
      status: "ok",
      summary: "node --check desktop_ui_v2/ops_chat.js",
    },
    {
      action: "agent_consult",
      jobId: "me_a1",
      engine: "agy",
      ts: 140,
      status: "completed",
      promptPreview: sharedLong + " 额外附注：请一并核对 hud_cards.js。",
      responsePreview: "AGY 观点",
    },
    {
      action: "agent_consult",
      jobId: "me_1797170400000_0004",
      engine: "gemini_web",
      ts: 220,
      status: "completed",
      promptPreview: "完全不同的改写提示词",
      promptUiSummary: "审查 ops_chat 去重与合并边界",
      responsePreview: "分身观点",
    },
  ], {
    lang: "zh-CN", esc: escapeHtml, formatTime: () => "", formatAction: (a) => a, formatStatus: (s) => s, renderStep: () => "",
  });
  const nonVerifyRequests = entriesHtml.match(/data-ctx-target="prompt"/g) || [];
  assert.equal(nonVerifyRequests.length, 1);
  assert.match(entriesHtml, /Codex 观点[\s\S]*td-verify-fold[\s\S]*AGY 观点[\s\S]*分身观点/);
});

test("extended mergeActions, empty projectId, running steps, and soft_miss vs real_error classification", () => {
  const hudSource = readFileSync(new URL("../desktop_ui_v2/hud_cards.js", import.meta.url), "utf8");
  const window = { GeminiBridgeHud: {} };
  const list = { innerHTML: "" };
  const document = {
    querySelector: () => null,
    querySelectorAll: () => [],
    getElementById: (id) => (id === "hud-ops-list" ? list : null),
  };
  runInNewContext([labelsSource, modelSource, source, hudSource].join("\n"), { window, document });

  assert.equal(window.opsChat.classifyStepOutcome({ action: "read_file", status: "error", summary: "File not found: foo.js" }), "soft_miss");
  assert.equal(window.opsChat.classifyStepOutcome({ action: "search_files", status: "failed", log: "无匹配结果" }), "soft_miss");
  assert.equal(window.opsChat.classifyStepOutcome({ action: "search_files", status: "timeout", summary: "not found" }), "real_error");
  assert.equal(window.opsChat.classifyStepOutcome({ action: "read_file", status: "denied", summary: "File not found" }), "real_error");
  assert.equal(window.opsChat.classifyStepOutcome({ action: "search_files", status: "error", summary: "not found", log: "Permission denied" }), "real_error");
  assert.equal(window.opsChat.classifyStepOutcome({ action: "delete_file", status: "error", summary: "File not found" }), "real_error");
  assert.equal(window.opsChat.classifyStepOutcome({ action: "read_file", status: "running", running: true }), "running");

  const steps = [
    { id: "1", action: "read_file", status: "ok", ts: 1, projectId: "p1", summary: "读取 a.js" },
    { id: "2", action: "read_file", status: "error", ts: 2, projectId: "", summary: "未找到 b.js" },
    { id: "3", action: "read_file", status: "ok", ts: 3, projectId: "p1", summary: "读取 c.js" },
    { id: "4", action: "delete_file", status: "ok", ts: 4, projectId: "p1", summary: "删除 x.tmp" },
    { id: "5", action: "delete_file", status: "error", ts: 5, projectId: "p1", summary: "permission denied" },
    { id: "6", action: "delete_file", status: "running", running: true, ts: 6, projectId: "", summary: "删除 z.tmp" },
  ];
  const entries = window.opsChat.displayEntries(steps);
  assert.equal(entries.length, 2);
  assert.equal(entries[0].items.length, 3);
  assert.equal(entries[1].items.length, 3);

  const { entriesHtml } = window.opsChat.render(steps, {
    lang: "zh-CN", esc: escapeHtml, formatTime: () => "", formatAction: (a) => a, formatStatus: (s) => s, renderStep: () => "",
  });
  const [readCard, delCard] = entriesHtml.split("</details>");
  assert.doesNotMatch(readCard, /td-group-err-badge/);
  assert.doesNotMatch(readCard, /⚠️/);
  assert.match(readCard, /ℹ️/);
  assert.match(delCard, /🔄[\s\S]*td-group-err-badge">含 1 项异常<\/span>/);

  window.GeminiBridgeHud.createCards({
    state: {
      lang: "zh-CN", opsChatExpansion: new Map(), opsCardExpansion: new Map(),
      opsGroups: [{ id: "g_mix", title: "Mix", steps }],
    },
    esc: escapeHtml,
    t: (key, vars) => key === "hud.stepsBadge" ? `${vars.count}步` : key,
  }).renderOpsGroups();
  assert.match(list.innerHTML, /td-group-err-badge">含 1 项异常<\/span>/);
  assert.equal((list.innerHTML.match(/td-group-err-badge/g) || []).length, 1);
});

test("verify fold persists open state across replaceCard and data-live-reply covers codex, agy, and gemini", () => {
  const store = new Map();
  const window = {
    collapseAnim: { isOpen: (el) => el._animOpen ?? el.open },
    localStorage: {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
    },
  };
  runInNewContext([labelsSource, modelSource, source].join("\n"), { window });

  const html = window.opsChat.render([
    { action: "agent_consult", jobId: "me_a", engine: "agy", ts: 1, jobStatus: "running", responsePreview: "AGY stream" },
    { action: "run_command", callId: "ver_1", ts: 2, status: "running", running: true, summary: "npm test" },
    { action: "agent_consult", jobId: "me_1797170400000_0005", engine: "gemini_web", ts: 3, jobStatus: "running", responsePreview: "Gemini stream" },
  ], {
    lang: "zh-CN", esc: escapeHtml, formatTime: () => "", formatAction: (a) => a, formatStatus: (s) => s, renderStep: () => "",
  }).entriesHtml;
  assert.equal((html.match(/data-live-reply/g) || []).length, 2);
  assert.match(html, /class="td-chat-fold-pair td-verify-fold"[\s\S]*data-verify-key="ver_1"/);

  const oldBtn = { dataset: { verifyKey: "ver_1" }, getAttribute: () => "true" };
  let newExpanded = "false";
  const newBtn = {
    dataset: { verifyKey: "ver_1" },
    getAttribute: () => newExpanded,
    setAttribute: (_k, v) => { newExpanded = v; },
    addEventListener() {},
  };
  const newPanel = { dataset: { foldPanelKey: "ver_1" }, hidden: true };
  const newPair = {
    querySelectorAll(sel) {
      if (sel.includes("td-chat-fold-panel")) return [newPanel];
      if (sel.includes("td-chat-raw-toggle")) return [newBtn];
      return [];
    },
  };
  let phase = 0;
  const main = {
    dataset: { opsChatId: "ops_v1" },
    scrollTop: 0,
    set innerHTML(_v) { phase = 1; },
    querySelectorAll(sel) {
      if (phase === 0 && sel.includes("data-verify-key")) return [oldBtn];
      if (phase === 1 && sel === ".td-chat-fold-pair") return [newPair];
      return [];
    },
    addEventListener() {},
  };
  window.opsChat.replaceCard(main, "ops_v1", html);
  assert.equal(newExpanded, "true");
  assert.equal(newPanel.hidden, false);
  assert.match(store.get("gb_plus_verify_fold_expansion") || "", /ver_1/);
});

test("HUD operations filter separates all groups from file-change groups", () => {
  const hudSource = readFileSync(new URL("../desktop_ui_v2/hud_cards.js", import.meta.url), "utf8");
  const window = { GeminiBridgeHud: {} };
  const makeClassList = () => {
    const set = new Set();
    return {
      toggle: (cls, force) => (force ? set.add(cls) : set.delete(cls)),
      has: (cls) => set.has(cls),
    };
  };
  const list = { innerHTML: "" };
  const allBadge = { textContent: "", classList: makeClassList() };
  const changesBadge = { textContent: "", classList: makeClassList() };
  const filterBtns = [
    { dataset: { opsFilter: "all" }, classList: makeClassList(), attrs: {}, setAttribute(k, v) { this.attrs[k] = v; } },
    { dataset: { opsFilter: "changes" }, classList: makeClassList(), attrs: {}, setAttribute(k, v) { this.attrs[k] = v; } },
  ];
  const document = {
    querySelector: () => null,
    querySelectorAll: (sel) => (sel === "[data-ops-filter]" ? filterBtns : []),
    getElementById: (id) => ({
      "hud-ops-list": list,
      "hud-ops-count": allBadge,
      "hud-ops-changes-count": changesBadge,
    })[id] || null,
  };
  runInNewContext([labelsSource, modelSource, source, hudSource].join("\n"), { window, document });

  const readOnlyGroup = {
    id: "g_read", title: "Inspect Only",
    steps: [{ id: "s1", action: "read_file", status: "ok", summary: "Read a.js" }],
  };
  const patchGroup = {
    id: "g_patch", title: "Patch Code",
    steps: [{ id: "s2", action: "apply_patch", status: "ok", summary: "Edit a.js" }],
  };
  const checkpointGroup = {
    id: "g_cp", title: "Checkpoint Task", fileCount: 2, checkpointIds: ["cp_1"],
    steps: [{ id: "s3", action: "run_command", status: "ok", summary: "format" }],
  };

  const state = {
    lang: "zh-CN", opsFilter: "all", opsArchivedCount: 0,
    opsChatExpansion: new Map(), opsCardExpansion: new Map(),
    opsGroups: [readOnlyGroup, patchGroup, checkpointGroup],
  };
  const cards = window.GeminiBridgeHud.createCards({
    state, esc: escapeHtml, t: (key) => key,
  });

  assert.equal(cards.hasGroupChanges(readOnlyGroup), false);
  assert.equal(cards.hasGroupChanges(patchGroup), true);
  assert.equal(cards.hasGroupChanges(checkpointGroup), true);

  cards.renderOpsGroups();
  assert.equal(allBadge.textContent, "3");
  assert.equal(changesBadge.textContent, "2");
  assert.match(list.innerHTML, /Inspect Only/);
  assert.match(list.innerHTML, /Patch Code/);
  assert.match(list.innerHTML, /Checkpoint Task/);
  assert.equal(filterBtns[0].attrs["aria-pressed"], "true");

  state.opsFilter = "changes";
  cards.renderOpsGroups();
  assert.doesNotMatch(list.innerHTML, /Inspect Only/);
  assert.match(list.innerHTML, /Patch Code/);
  assert.match(list.innerHTML, /Checkpoint Task/);
  assert.equal(filterBtns[1].attrs["aria-pressed"], "true");

  state.opsGroups = [readOnlyGroup];
  cards.renderOpsGroups();
  assert.equal(allBadge.textContent, "1");
  assert.equal(changesBadge.textContent, "0");
  assert.equal(changesBadge.classList.has("hidden"), true);
  assert.match(list.innerHTML, /hud\.noOpsChanges/);
});

test("HUD keyed bucket reconciliation reuses untouched chat group nodes and preserves scroll", () => {
  const hudSource = readFileSync(new URL("../desktop_ui_v2/hud_cards.js", import.meta.url), "utf8");
  const window = { GeminiBridgeHud: {} };

  function makeNode(html) {
    return { html, dataset: {}, parentNode: null, contains: () => false };
  }
  const list = {
    children: [],
    scrollTop: 120,
    scrollLeft: 0,
    contains: () => false,
    insertBefore(node, ref) {
      const prevIdx = this.children.indexOf(node);
      if (prevIdx >= 0) this.children.splice(prevIdx, 1);
      node.parentNode = this;
      if (!ref) {
        this.children.push(node);
      } else {
        const idx = this.children.indexOf(ref);
        if (idx >= 0) this.children.splice(idx, 0, node);
        else this.children.push(node);
      }
      return node;
    },
    replaceChild(next, prev) {
      const idx = this.children.indexOf(prev);
      if (idx >= 0) {
        prev.parentNode = null;
        next.parentNode = this;
        this.children[idx] = next;
      }
      return prev;
    },
    removeChild(node) {
      const idx = this.children.indexOf(node);
      if (idx >= 0) this.children.splice(idx, 1);
      node.parentNode = null;
      return node;
    },
  };
  const document = {
    activeElement: null,
    createElement() {
      let child = null;
      return {
        set innerHTML(html) { child = makeNode(html); },
        get firstElementChild() { return child; },
      };
    },
    querySelector: () => null,
    querySelectorAll: () => [],
    getElementById: (id) => id === "hud-ops-list" ? list : null,
  };
  runInNewContext([labelsSource, modelSource, source, hudSource].join("\n"), { window, document });

  const chatB = {
    id: "turn_b1", chatId: "chat_b", chatTitle: "Stable Chat", title: "Turn B1",
    updatedAt: "2026-12-16T10:00:00Z",
    steps: [{ id: "sb1", action: "read_lines", status: "ok", summary: "read b" }],
  };
  const state = {
    lang: "zh-CN", opsFilter: "all", opsArchivedCount: 0,
    opsChatExpansion: new Map(), opsCardExpansion: new Map(),
    opsGroups: [
      {
        id: "turn_a1", chatId: "chat_a", chatTitle: "Active Chat", title: "Turn A1",
        updatedAt: "2026-12-16T11:00:00Z",
        steps: [{ id: "sa1", action: "read_lines", status: "ok", summary: "step 1" }],
      },
      chatB,
    ],
  };
  const cards = window.GeminiBridgeHud.createCards({ state, esc: escapeHtml, t: (k) => k });
  cards.renderOpsGroups();
  assert.equal(list.children.length, 2);
  const firstNodeA = list.children[0];
  const firstNodeB = list.children[1];
  assert.equal(firstNodeB.dataset.opsBucketKey, "chat_b");

  // Mutate only chat_a; chat_b must keep the exact same DOM node instance
  state.opsGroups = [
    {
      id: "turn_a1", chatId: "chat_a", chatTitle: "Active Chat", title: "Turn A1 Updated",
      updatedAt: "2026-12-16T11:01:00Z",
      steps: [{ id: "sa1", action: "read_lines", status: "ok", summary: "step 2" }],
    },
    chatB,
  ];
  list.scrollTop = 180;
  cards.renderOpsGroups();
  assert.equal(list.children.length, 2);
  assert.notEqual(list.children[0], firstNodeA);
  assert.equal(list.children[1], firstNodeB);
  assert.equal(list.scrollTop, 180);

  // Removing a focused bucket must restore focus cleanly via restoreFocusAction
  let listFocused = false;
  const focusedEl = {
    attributes: [{ name: "data-chat-toggle", value: "chat_b" }],
    getAttribute: (n) => (n === "data-chat-toggle" ? "chat_b" : null),
  };
  document.activeElement = focusedEl;
  list.contains = (el) => el === focusedEl && list.children.includes(firstNodeB);
  list.querySelectorAll = () => [];
  list.focus = () => { listFocused = true; };
  state.opsGroups = [state.opsGroups[0]];
  cards.renderOpsGroups();
  assert.equal(list.children.length, 1);
  assert.equal(listFocused, true);
});

test("HUD refreshSections sends ifNoneMatch and short-circuits unchanged 304 batches", async () => {
  const hud = readFileSync(new URL("../desktop_ui_v2/hud.js", import.meta.url), "utf8");
  const start = hud.indexOf("  async function refreshSections()");
  const end = hud.indexOf("  let _pushTimer = null;");
  const body = hud.slice(start, end);
  const state = {
    lang: "zh-CN",
    lastHudBatchVersion: "",
    activeCalls: [],
    opsGroups: [],
    opsArchivedCount: 0,
  };
  const calls = [];
  let renderCount = 0;
  let approvalCount = 0;
  const refresh = runInNewContext(body + "\nrefreshSections", {
    state,
    _hudStateEpoch: 0,
    async dispatch(op, opts) {
      calls.push([op, { ...opts }]);
      if (calls.length === 1) {
        return {
          ok: true,
          data: {
            stateVersion: "v1:abc123",
            dashboard: { activeCalls: [], projects: [] },
            approvals: { items: [] },
            ops: { items: [{ id: "g1" }], archivedCount: 0 },
          },
        };
      }
      return { ok: true, data: { unchanged: true, stateVersion: "v1:abc123" } };
    },
    syncProjects() {},
    maybeAutoSwitchProject() {},
    renderOpsGroups() { renderCount++; },
    renderApprovals() { approvalCount++; },
    async syncDockStatus() {},
  });

  await refresh();
  assert.equal(calls.length, 1);
  assert.equal(calls[0][1].ifNoneMatch, undefined);
  assert.equal(state.lastHudBatchVersion, "v1:abc123");
  assert.equal(renderCount, 1);
  assert.equal(approvalCount, 1);

  await refresh();
  assert.equal(calls.length, 2);
  assert.equal(calls[1][1].ifNoneMatch, "v1:abc123");
  assert.equal(renderCount, 1);
  assert.equal(approvalCount, 1);
});

test("HUD state push uses unified 180ms debounced pollLoop with ifNoneMatch 304 and 60s fallback", async () => {
  const hud = readFileSync(new URL("../desktop_ui_v2/hud.js", import.meta.url), "utf8");
  assert.match(hud, /setInterval\(\(\) => \{\s*refreshVisible\(\);\s*\}, 60000\);/);
  assert.doesNotMatch(hud, /function applyHudDelta\(/);

  const start = hud.indexOf("  let _pollInFlight = null;");
  const end = hud.indexOf("  function boot()");
  const body = hud.slice(start, end);

  const state = {
    lang: "zh-CN",
    lastHudBatchVersion: "v1:base",
    hudPageSize: 20,
    opsMaxChats: 30,
    opsHasMoreChats: false,
    opsLoadingMoreChats: false,
    opsChatLimits: new Map(),
    opsChatLoadingMore: new Set(),
    activeCalls: [],
    opsGroups: [{ id: "c1", title: "Old", steps: [] }],
    opsArchivedCount: 0,
  };
  const calls = [];
  const quotaCalls = [];
  let renderCount = 0;
  const window = {};
  const document = { hidden: false };
  const ctx = {
    window,
    document,
    state,
    setTimeout,
    clearTimeout,
    async dispatch(op, opts) {
      calls.push([op, opts]);
      return { ok: true, data: { unchanged: true, stateVersion: "v1:base" } };
    },
    loadDualQuota: async (opts) => { quotaCalls.push(opts); },
    syncProjects() {},
    maybeAutoSwitchProject() {},
    renderOpsGroups() { renderCount++; },
    renderApprovals() {},
    syncDockStatus: async () => {},
  };
  runInNewContext(body, ctx);

  // Coalesced pushes trigger a single debounced pollLoop with ifNoneMatch + quota refresh
  window.__gbOnStateChanged({ reason: "state" });
  window.__gbOnStateChanged({ reason: "quota", engine: "codex" });
  assert.equal(calls.length, 0);
  await new Promise((r) => setTimeout(r, 230));
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], "hud.batch");
  assert.equal(calls[0][1].ifNoneMatch, "v1:base");
  assert.equal(renderCount, 0);
  assert.deepEqual(JSON.parse(JSON.stringify(quotaCalls)), [{ force: false, engine: "codex" }]);
});

test("HUD per-chat pagination loads more chats on button/bottom-scroll without dead global waterfall branches", async () => {
  const hud = readFileSync(new URL("../desktop_ui_v2/hud.js", import.meta.url), "utf8");
  assert.doesNotMatch(hud, /\b(opsVisibleLimit|opsHasMore|opsLoadingMore|_collapseArmed|collapseExtraOpsCards|loadMoreOpsCards)\b/);
  const start = hud.indexOf("  let _suppressWaterfallScrollUntil = 0;");
  const end = hud.indexOf("  function maybeAutoSwitchProject(");
  const body = hud.slice(start, end);

  const state = {
    hudPageSize: 20,
    opsMaxChats: 30,
    opsHasMoreChats: true,
    opsLoadingMoreChats: false,
    lastHudBatchVersion: "v1:p1",
    opsGroups: [],
  };
  let pollCalls = 0;
  let renderCalls = 0;
  const uiCtx = { window: {} };
  runInNewContext(uiCommonSource, uiCtx);
  const ctx = {
    state,
    GBUiCommon: uiCtx.window.GBUiCommon,
    _hudStateEpoch: 0,
    renderOpsGroups() { renderCalls++; },
    pollLoop: async () => {
      pollCalls++;
      state.opsLoadingMoreChats = false;
      state.opsHasMoreChats = state.opsMaxChats < 90;
    },
  };
  runInNewContext(
    body + "\nthis.__scroll = handleOpsWaterfallScroll;\nthis.__loadMoreChats = loadMoreChats;\nthis.__suppress = (ms) => { _suppressWaterfallScrollUntil = Date.now() + ms; };",
    ctx,
  );

  // Suppressed scroll during disclosure animation must not trigger loadMoreChats
  ctx.__suppress(500);
  ctx.__scroll({ scrollTop: 770, clientHeight: 200, scrollHeight: 1000 });
  assert.equal(state.opsMaxChats, 30);
  assert.equal(pollCalls, 0);

  // Unsuppressed scroll to bottom loads next page of chats (30 -> 60)
  ctx.__suppress(-10);
  ctx.__scroll({ scrollTop: 770, clientHeight: 200, scrollHeight: 1000 });
  assert.equal(state.opsMaxChats, 60);
  assert.equal(state.lastHudBatchVersion, "");
  assert.equal(pollCalls, 1);

  // Explicit loadMoreChats button loads next batch (60 -> 90), then stops once opsHasMoreChats is false
  ctx.__loadMoreChats();
  assert.equal(state.opsMaxChats, 90);
  assert.equal(pollCalls, 2);
  ctx.__loadMoreChats();
  assert.equal(state.opsMaxChats, 90);
  assert.equal(pollCalls, 2);
  assert.ok(renderCalls >= 2);
});

test("HUD per-chat pagination loads more and collapses one chat independently", async () => {
  const hud = readFileSync(new URL("../desktop_ui_v2/hud.js", import.meta.url), "utf8");
  const start = hud.indexOf("  let _suppressWaterfallScrollUntil = 0;");
  const end = hud.indexOf("  function maybeAutoSwitchProject(");
  const body = hud.slice(start, end);

  const state = {
    hudPageSize: 50,
    opsMaxChats: 30,
    opsHasMoreChats: false,
    opsLoadingMoreChats: false,
    opsChatLimits: new Map(),
    opsChatHasMore: { "chat-big": true },
    opsChatLoadingMore: new Set(),
    lastHudBatchVersion: "v1:p1",
    opsGroups: [],
  };
  let pollCalls = 0;
  let renderCalls = 0;
  const ctx = {
    state,
    _hudStateEpoch: 0,
    renderOpsGroups() { renderCalls++; },
    pollLoop: async () => {
      pollCalls++;
      state.opsChatLoadingMore.clear();
    },
  };
  runInNewContext(
    body + "\nthis.__loadChat = loadMoreChatCards;\nthis.__collapseChat = collapseChatCards;",
    ctx,
  );

  ctx.__loadChat("chat-big");
  assert.equal(state.opsChatLimits.get("chat-big"), 100);
  assert.equal(state.opsChatLimits.has("chat-small"), false);
  assert.equal(pollCalls, 1);

  ctx.__loadChat("chat-big");
  assert.equal(state.opsChatLimits.get("chat-big"), 150);
  assert.equal(pollCalls, 2);

  ctx.__collapseChat("chat-big");
  assert.equal(state.opsChatLimits.has("chat-big"), false);
  assert.equal(pollCalls, 3);
  assert.ok(renderCalls >= 3);
});

test("taskDetailLive refreshes full detail for running me_* gemini_web jobs but not codex/agy", async () => {
  const liveSource = readFileSync(new URL("../desktop_ui_v2/task_detail_live.js", import.meta.url), "utf8");
  let now = 5000;
  let scheduledPush = null;
  const window = {};
  const ctx = {
    window,
    document: { hidden: false, addEventListener() {} },
    performance: { now: () => now },
    setTimeout: (fn) => { scheduledPush = fn; return 1; },
    clearTimeout: () => { scheduledPush = null; },
    setInterval: () => 1,
  };
  runInNewContext(liveSource, ctx);

  let loadFullCalls = 0;
  let currentEngine = "gemini_web";
  const live = window.taskDetailLive.create({
    getTaskId: () => "ops_9001",
    getRunningJobIds: () => ["me_1797637490979_59b141"],
    loadFull: async () => { loadFullCalls++; },
    dispatch: async () => ({
      ok: true,
      data: {
        jobs: [{ jobId: "me_1797637490979_59b141", engine: currentEngine, status: "running", finishedTs: 0 }],
        needsFullRefresh: false,
      },
    }),
    applyLive: () => {},
  });

  const flush = async () => {
    assert.ok(scheduledPush);
    scheduledPush();
    for (let i = 0; i < 6; i++) await Promise.resolve();
  };

  live.onStateChanged();
  await flush();
  assert.equal(loadFullCalls, 1);

  // Within 800ms throttle window, no extra loadFull
  now += 400;
  live.onStateChanged();
  await flush();
  assert.equal(loadFullCalls, 1);

  // After 800ms, next state push refreshes subSteps
  now += 500;
  live.onStateChanged();
  await flush();
  assert.equal(loadFullCalls, 2);

  // Non-gemini_web engine (codex) does not trigger detail reload while running
  currentEngine = "codex";
  now += 3000;
  live.onStateChanged();
  await flush();
  assert.equal(loadFullCalls, 2);
});

test("Delegate Guard pre-dispatch error renders friendly Chinese notice and hides empty engine failure bubble", () => {
  const window = {};
  runInNewContext([labelsSource, modelSource, source].join("\n"), { window });
  const { entriesHtml } = window.opsChat.render([
    { id: "step_guard_1", action: "agent_delegate", status: "error", createdAt: "2026-12-21T14:28:00Z", summary: "Error executing tool agent_delegate: [Delegate Guard] 文件数 21 超过上限 20" },
    { id: "step_real_fail", action: "agent_delegate", engine: "codex", jobId: "me_real_fail", status: "error", createdAt: "2026-12-21T14:29:00Z", summary: "修改配置", log: "Error executing tool agent_delegate: timeout", jobRef: { jobId: "me_real_fail", engine: "codex", status: "failed", summaryPreview: "CLI 进程异常退出" } },
  ], {
    lang: "zh-CN", esc: escapeHtml, formatTime: (v) => v.slice(11, 19),
    formatAction: (a) => window.gbLabels.formatActionLabel(a, "zh-CN"), formatStatus: (s) => window.gbLabels.formatStepStatus(s, "zh-CN"), renderStep: () => "",
  });
  assert.match(entriesHtml, /td-chat-guard-bubble/);
  assert.match(entriesHtml, /派发保护/);
  assert.match(entriesHtml, /本次涉及 21 个文件，已超过单次派发上限（20 个），触发派发保护，建议拆分为小批次执行。/);
  assert.doesNotMatch(entriesHtml, /Error executing tool agent_delegate/);
  assert.doesNotMatch(entriesHtml, /td-chat-reply-neutral/);
  assert.match(entriesHtml, /td-chat-reply-codex/);
  assert.match(entriesHtml, /CLI 进程异常退出/);
});

test("Fold toggle uses delegated smooth drawer animation (height + opacity, no translateY/auto-scroll) and suppresses replaceCard jump", () => {
  const window = { localStorage: { getItem: () => null, setItem: () => {} }, setTimeout: () => 1, clearTimeout: () => {} };
  let now = 1000;
  runInNewContext([labelsSource, modelSource, source].join("\n"), { window, performance: { now: () => now } });
  let scrollTop = 100, scrollToCalls = 0;
  const listeners = {};
  const scroller = {
    dataset: { opsChatId: "task_1" }, scrollHeight: 500, clientHeight: 400,
    get scrollTop() { return scrollTop; }, set scrollTop(v) { scrollTop = v; },
    scrollTo: (opts) => { scrollToCalls++; scrollTop = opts.top; },
    contains: () => true, querySelectorAll: () => [],
    addEventListener: (ev, fn) => { listeners[ev] = fn; },
  };
  const anims = [];
  const panel = {
    dataset: { foldPanelKey: "host-ops:last" }, hidden: true, style: { overflow: "" }, scrollHeight: 240,
    animate: (kf, opt) => { const a = { kf, opt, cancel() { this.oncancel?.(); } }; anims.push(a); return a; },
  };
  let expanded = "false";
  const btn = {
    dataset: { verifyKey: "host-ops:last" },
    getAttribute: () => expanded, setAttribute: (_k, v) => { expanded = v; },
    closest: (sel) => (sel.includes("td-chat-raw-toggle") ? btn : sel === ".td-chat-fold-pair" ? pair : null),
  };
  const pair = {
    querySelectorAll: (sel) => (sel.includes("td-chat-fold-panel") ? [panel] : sel.includes("td-chat-raw-toggle") ? [btn] : []),
  };
  scroller.querySelectorAll = (sel) => (sel === ".td-chat-fold-pair" ? [pair] : []);
  window.opsChat.replaceCard(scroller, "task_1", "<div></div>");
  listeners.click({ target: btn });
  assert.equal(expanded, "true");
  assert.equal(panel.hidden, false);
  assert.equal(anims.length, 1);
  assert.equal(anims[0].kf[0].height, "0px");
  assert.equal(anims[0].kf[0].opacity, 0);
  assert.equal(anims[0].kf[1].height, "240px");
  assert.equal(anims[0].kf[1].opacity, 1);
  assert.equal(anims[0].kf[0].transform, undefined);
  assert.equal(anims[0].kf[0].marginTop, undefined);
  assert.equal(panel.style.overflow, "hidden");
  anims[0].onfinish();
  assert.equal(panel.style.overflow, "");
  assert.equal(scrollTop, 100);
  // replaceCard right after fold toggle must NOT auto-scroll to bottom even if scrollHeight grew
  scroller.scrollHeight = 800;
  now += 200;
  window.opsChat.replaceCard(scroller, "task_1", "<div>updated</div>");
  assert.equal(scrollToCalls, 0);
  // Collapse uses smooth drawer + fade and hides on finish
  listeners.click({ target: btn });
  assert.equal(expanded, "false");
  assert.equal(panel.hidden, false);
  assert.equal(anims[1].kf[0].height, "240px");
  assert.equal(anims[1].kf[1].height, "0px");
  assert.equal(anims[1].kf[1].opacity, 0);
  assert.equal(anims[1].kf[1].transform, undefined);
  assert.equal(anims[1].kf[1].marginTop, undefined);
  anims[1].onfinish();
  assert.equal(panel.hidden, true);
  assert.equal(panel.style.overflow, "");
  // Rapid toggle cancels in-flight expand animation cleanly without leaving overflow hidden
  listeners.click({ target: btn });
  let cancelled = false;
  anims[2].cancel = () => { cancelled = true; anims[2].oncancel?.(); };
  listeners.click({ target: btn });
  assert.equal(cancelled, true);
  assert.equal(panel.style.overflow, "hidden");
  anims[3].onfinish();
  assert.equal(panel.hidden, true);
  assert.equal(panel.style.overflow, "");
});

test("patchLiveText updates reply, duration, progress, copilot_web and ignores fold toggles without innerHTML rebuild", () => {
  const window = { setTimeout: (fn) => { timers.push(fn); return timers.length; }, clearTimeout: () => {} };
  const timers = [];
  let now = 1000;
  runInNewContext([labelsSource, modelSource, source].join("\n"), { window, performance: { now: () => now } });
  const copilotHtml = window.opsChat.render([
    { action: "agent_consult", jobId: "me_cp1", engine: "copilot_web", createdAt: "2026-12-21T09:00:00Z", jobStatus: "running", responsePreview: "Checking", progress: "Step 1" },
  ], { lang: "zh-CN", esc: escapeHtml, formatTime: () => "", formatAction: (a) => a, formatStatus: (s) => s, renderStep: () => "" }).entriesHtml;
  assert.match(copilotHtml, /data-live-reply/);
  assert.match(copilotHtml, /data-live-duration/);
  assert.match(copilotHtml, /data-live-progress/);

  const replyNode = { innerHTML: "r1", closest: () => null };
  const durNode = { innerHTML: "1秒" };
  const progNode = { innerHTML: "p1" };
  let writes = 0;
  const listeners = {};
  const main = {
    dataset: {}, scrollTop: 0,
    addEventListener: (ev, fn) => { listeners[ev] = fn; },
    set innerHTML(_v) { writes++; },
    querySelectorAll: (s) => s === "[data-live-reply]" ? [replyNode] : s === "[data-live-duration]" ? [durNode] : s === "[data-live-progress]" ? [progNode] : [],
  };
  const makeHtml = (open, dur, reply, prog) =>
    `<button class="td-chat-raw-toggle" aria-expanded="${open}" data-reply-raw-key="k"></button><div class="td-chat-fold-panel" data-fold-panel-key="k"${open ? "" : " hidden"}>raw</div>` +
    `<span class="pill" data-live-duration>${dur}</span><div class="td-chat-text" data-live-reply>${reply}</div><div class="td-chat-text td-chat-progress" data-live-progress>${prog}</div>`;
  window.opsChat.replaceCard(main, "t1", makeHtml(false, "1秒", "r1", "p1"), { skipUnchanged: true });
  window.opsChat.replaceCard(main, "t1", makeHtml(true, "2秒", "r2", "p2"), { skipUnchanged: true });
  assert.equal(writes, 1);
  assert.equal(durNode.innerHTML, "2秒");
  assert.equal(replyNode.innerHTML, "r2");
  assert.equal(progNode.innerHTML, "p2");
  // deferRefresh defers during pointerdown and flushes on pointerup
  let flushed = 0;
  listeners.pointerdown();
  assert.equal(window.opsChat.deferRefresh(main, "t1", () => { flushed++; }), true);
  listeners.pointerup();
  timers[timers.length - 1]();
  assert.equal(flushed, 1);
});

test("tdContextMenu.findExpandedFoldTrigger matches expanded verify folds and ignores closing panels", () => {
  const ctxSource = readFileSync(new URL("../desktop_ui_v2/task_detail_ctx.js", import.meta.url), "utf8");
  const window = {};
  runInNewContext(ctxSource, { window });
  let expanded = "true";
  const btn = { dataset: { verifyKey: "ver_ctx_1" }, getAttribute: () => expanded };
  const pair = { querySelectorAll: () => [btn] };
  const panel = {
    dataset: { foldPanelKey: "ver_ctx_1" }, hidden: false,
    closest: (sel) => (sel === ".td-chat-fold-pair" ? pair : sel.includes("td-chat-fold-panel") ? panel : null),
  };
  assert.equal(window.tdContextMenu.findExpandedFoldTrigger(panel), btn);
  expanded = "false"; // during close animation, hidden is still false
  assert.equal(window.tdContextMenu.findExpandedFoldTrigger(panel), null);
});

test("git_ship renders compact Chinese title + file pills (excluding repo root) and compacts long errors/commands", () => {
  const window = {};
  runInNewContext(source, { window });
  const render = (step) => window.opsChat.stepContent(step, escapeHtml, "zh-CN");
  const repo = "E:\\job\\repo";
  const shipSummary = `git_ship (commit+push) · 2 文件 → origin/main · perf/fix: SQLite indexing & live detail · ${repo}, ${repo}\\src\\a.js, ${repo}\\src\\b.js`;
  const shipHtml = render({ action: "git_ship", summary: shipSummary, projectRoot: repo });
  assert.match(shipHtml, /<strong>提交并推送 2 个文件 → origin\/main（性能与修复）<\/strong>/);
  assert.equal((shipHtml.match(/<li /g) || []).length, 2);
  assert.ok(shipHtml.includes("<strong>a.js</strong>"));
  assert.ok(!shipHtml.includes("<strong>repo</strong>"));
  assert.ok(shipHtml.includes(`data-raw-summary="${escapeHtml(shipSummary)}"`));
  assert.ok(!shipHtml.includes("td-chat-log-button"));

  const zhShipSummary = `git_ship (commit) · 1 文件 · 修复胶囊垂直居中并统一去掉路径前缀样式 · ${repo}, ${repo}\\src\\a.js`;
  const zhShipHtml = render({ action: "git_ship", summary: zhShipSummary, projectRoot: repo });
  assert.match(zhShipHtml, /<strong>提交 1 个文件（修复胶囊垂直居中并统一去掉路径前缀样式）<\/strong>/);

  const patchErr = "Batch patch validation failed; nothing was written:\ngemini_chat_probe.py:463: context mismatch in hunk";
  const errHtml = render({ action: "patch_project_files", status: "failed", summary: patchErr });
  assert.match(errHtml, /补丁校验未通过（gemini_chat_probe\.py:463 上下文不匹配，未写入）/);
  assert.ok(!errHtml.includes("td-chat-fold-panel"));
  assert.ok(errHtml.includes(`data-raw-summary="${escapeHtml(patchErr)}"`));

  const longCmd = "$env:PYTHONPATH='backend'; backend\\.venv\\Scripts\\python.exe -m unittest backend/tests/test_hud_perf_live_dock.py · E:\\job\\repo";
  const cmdHtml = render({ action: "run_command", summary: longCmd });
  assert.match(cmdHtml, /<strong>执行验证命令<\/strong>/);
  assert.ok(!cmdHtml.includes("<pre class=\"td-summary-command\">"));
  assert.ok(cmdHtml.includes(`data-raw-summary="${escapeHtml(longCmd)}"`));
});

test("tdContextMenu.findRawCard resolves raw summary and title from standalone or merged step cards", () => {
  const ctxSource = readFileSync(new URL("../desktop_ui_v2/task_detail_ctx.js", import.meta.url), "utf8");
  const window = {};
  runInNewContext(ctxSource, { window });
  const group = { querySelector: (sel) => (sel.includes("summary") ? { textContent: "复合项目探针" } : null) };
  const step = { querySelector: () => null };
  const el = {
    dataset: { rawSummary: "读 a.py · E:\\repo\\a.py", rawAction: "project_inspect" },
    closest: (sel) => (sel === "[data-raw-summary]" ? el : sel === ".td-ops-step" ? step : sel === "details.td-step-group" ? group : null),
  };
  const got = window.tdContextMenu.findRawCard(el);
  assert.equal(got?.title, "复合项目探针");
  assert.equal(got?.action, "project_inspect");
  assert.equal(got?.rawText, "读 a.py · E:\\repo\\a.py");
});

test("replaceCard reconciles keyed turns incrementally: preserves untouched nodes, patches running reply in-place, and appends new turns", () => {
  const mkTurnEl = (key, rawHtml) => {
    const replyM = rawHtml.match(/<div class="td-chat-text" data-live-reply(?:="")?>([^<]*)<\/div>/);
    const liveReply = replyM ? { innerHTML: replyM[1], closest: () => null } : null;
    const btnM = rawHtml.match(/aria-expanded="(true|false)"[^>]*data-reply-raw-key="([^"]+)"/);
    let exp = btnM ? btnM[1] : "false";
    const foldBtn = btnM ? { dataset: { replyRawKey: btnM[2] }, getAttribute: () => exp, setAttribute: (_k, v) => { exp = v; } } : null;
    const foldPanel = btnM ? { dataset: { foldPanelKey: btnM[2] }, hidden: exp !== "true" } : null;
    const pair = foldBtn ? { querySelectorAll: (s) => s.includes("fold-panel") ? [foldPanel] : s.includes("raw-toggle") ? [foldBtn] : [] } : null;
    return {
      tagName: "DIV", className: "td-chat-turn", dataset: { nodeKey: key }, outerHTML: rawHtml, children: [],
      foldBtn, foldPanel, liveReply, classList: { contains: () => false }, matches: () => false,
      querySelectorAll: (s) => s === "[data-live-reply]" ? (liveReply ? [liveReply] : [])
        : s === ".td-chat-fold-pair" ? (pair ? [pair] : [])
        : s.includes("td-chat-raw-toggle") ? (foldBtn ? [foldBtn] : []) : [],
    };
  };
  const parseTurns = (html) => {
    const hits = [...html.matchAll(/<div class="td-chat-turn[^"]*" data-node-key="([^"]+)">/g)];
    return hits.map((h, i) => mkTurnEl(h[1], html.slice(h.index, i + 1 < hits.length ? hits[i + 1].index : html.lastIndexOf("</div>")).trim()));
  };
  const mkBox = (className = "") => ({
    tagName: "DIV", className, dataset: {}, children: [], scrollTop: 0, scrollHeight: 400, clientHeight: 400, writes: 0,
    classList: { contains: (c) => className.split(" ").includes(c) }, matches: () => false, addEventListener() {},
    set innerHTML(html) {
      this.writes++;
      const s = mkBox("td-unified-stream");
      s.children = parseTurns(html);
      this.children = html.includes("td-unified-stream") ? [s] : s.children;
    },
    insertBefore(n, ref) {
      const i = this.children.indexOf(n); if (i >= 0) this.children.splice(i, 1);
      const r = ref ? this.children.indexOf(ref) : -1;
      if (r >= 0) this.children.splice(r, 0, n); else this.children.push(n);
      return n;
    },
    replaceChild(next, prev) { const i = this.children.indexOf(prev); if (i >= 0) this.children[i] = next; return prev; },
    removeChild(n) { const i = this.children.indexOf(n); if (i >= 0) this.children.splice(i, 1); return n; },
    querySelectorAll(sel) { return this.children.flatMap((c) => c.children?.length ? c.children : [c]).flatMap((n) => n.querySelectorAll?.(sel) || []); },
  });
  const window = { localStorage: { getItem: () => null, setItem() {} }, matchMedia: () => ({ matches: true }) };
  runInNewContext([labelsSource, modelSource, source].join("\n"), { window, document: { createElement: () => mkBox(), querySelector: () => null, querySelectorAll: () => [] }, performance: { now: () => 0 } });
  const renderStream = (steps) => `<div class="td-unified-stream">${window.opsChat.render(steps, {
    unifiedStream: true, lang: "zh-CN", esc: escapeHtml, formatTime: () => "", formatAction: (a) => a, formatStatus: (s) => s, renderStep: (s) => `<div>${s.action}</div>`,
  }).entriesHtml}</div>`;
  const s1 = { action: "agent_consult", jobId: "me_t1", engine: "codex", ts: 1, jobStatus: "completed", responsePreview: "Raw 1", uiSummary: "Sum 1", uiSummaryStatus: "ready" };
  const s2a = { action: "agent_consult", jobId: "me_t2", engine: "agy", ts: 2, jobStatus: "running", responsePreview: "stream 1" };
  const main = mkBox();
  window.opsChat.replaceCard(main, "ops_inc", renderStream([s1, s2a]), { skipUnchanged: true });
  const stream = main.children[0], [node1, node2] = stream.children;
  assert.deepEqual([node1.dataset.nodeKey, node2.dataset.nodeKey], ["turn:me_t1", "turn:me_t2"]);
  node1.foldBtn.setAttribute("aria-expanded", "true"); node1.foldPanel.hidden = false;
  // Unchanged Turn 1 kept with fold state; running Turn 2 patched in-place; Turn 3 appended
  const s2b = { ...s2a, responsePreview: "stream 2" };
  const s3 = { action: "agent_consult", jobId: "me_t3", engine: "codex", ts: 3, jobStatus: "completed", responsePreview: "Done 3" };
  window.opsChat.replaceCard(main, "ops_inc", renderStream([s1, s2b, s3]), { skipUnchanged: true });
  assert.equal(main.writes, 1);
  assert.equal(stream.children.length, 3);
  assert.strictEqual(stream.children[0], node1);
  assert.equal(node1.foldBtn.getAttribute("aria-expanded"), "true");
  assert.equal(node1.foldPanel.hidden, false);
  assert.strictEqual(stream.children[1], node2);
  assert.equal(node2.liveReply.innerHTML, "stream 2");
  assert.equal(stream.children[2].dataset.nodeKey, "turn:me_t3");
  // Structural update on Turn 2 + removal of Turn 3 keeps Turn 1 untouched
  window.opsChat.replaceCard(main, "ops_inc", renderStream([s1, { ...s2b, jobStatus: "completed", responsePreview: "final 2" }]), { skipUnchanged: true });
  assert.equal(main.writes, 1);
  assert.equal(stream.children.length, 2);
  assert.strictEqual(stream.children[0], node1);
  assert.notStrictEqual(stream.children[1], node2);
});

test("git_read multi-file diff renders filename pills with full-path titles", () => {
  const window = {};
  runInNewContext(source, { window });
  const repo = "E:\\job\\repo";
  const summary = `检查 Git 仓库: ${JSON.stringify(["diff", "--", "desktop_ui_v2/ops_chat.js", "desktop_ui_v2/task_detail.js"])} · ${repo}, ${repo}\\desktop_ui_v2\\ops_chat.js, ${repo}\\desktop_ui_v2\\task_detail.js`;
  const html = window.opsChat.stepContent({ action: "git_read", summary }, escapeHtml, "zh-CN");
  assert.match(html, /<strong>查看差异 · 2 个文件<\/strong>/);
  assert.match(html, /class="td-summary-rows"/);
  assert.ok(html.includes(`title="${repo}\\desktop_ui_v2\\ops_chat.js"><strong>ops_chat.js</strong>`));
  assert.ok(html.includes(`title="${repo}\\desktop_ui_v2\\task_detail.js"><strong>task_detail.js</strong>`));
});

test("AGY/Codex structured subSteps stay folded by default while running and on completion with pills and exitCode", () => {
  const window = { localStorage: { getItem: () => null, setItem() {} } };
  runInNewContext([labelsSource, modelSource, source].join("\n"), { window });
  const subSteps = [
    { id: "c1", callId: "c1", action: "edit_file", summary: "ops_chat.js", status: "ok", running: false, createdAt: "2026-12-25T10:00:01Z", paths: ["desktop_ui_v2/ops_chat.js"], exitCode: null },
    { id: "c2", callId: "c2", action: "run_command", summary: "node --test", status: "error", running: false, createdAt: "2026-12-25T10:00:02Z", paths: [], exitCode: 1 },
  ];
  const opts = {
    unifiedStream: true, lang: "zh-CN", esc: escapeHtml, formatTime: () => "",
    formatAction: (a) => window.gbLabels.formatActionLabel(a, "zh-CN"),
    formatStatus: (s) => window.gbLabels.formatStepStatus(s, "zh-CN"),
    renderStep: (st) => `<div class="step">${window.opsChat.stepContent(st, escapeHtml, "zh-CN")}</div>`,
  };
  const runningHtml = window.opsChat.render([{
    id: "st_agy_run", action: "agent_delegate", engine: "agy", jobId: "me_agy_1", status: "running",
    jobRef: { jobId: "me_agy_1", engine: "agy", status: "running", subSteps },
  }], opts).entriesHtml;
  assert.match(runningHtml, /aria-expanded="false" data-reply-raw-key="substeps:me_agy_1" data-substeps-running="1"/);
  assert.match(runningHtml, /data-fold-panel-key="substeps:me_agy_1" hidden/);
  assert.match(runningHtml, /class="td-file-pill-row"[\s\S]*ops_chat\.js/);
  assert.match(runningHtml, /退出码 1/);

  const doneHtml = window.opsChat.render([{
    id: "st_codex_done", action: "agent_delegate", engine: "codex", jobId: "me_codex_2", status: "completed",
    jobRef: { jobId: "me_codex_2", engine: "codex", status: "completed", subSteps },
  }], opts).entriesHtml;
  assert.match(doneHtml, /展开执行过程（2 步）/);
  assert.match(doneHtml, /aria-expanded="false" data-reply-raw-key="substeps:me_codex_2"/);
  assert.match(doneHtml, /data-fold-panel-key="substeps:me_codex_2" hidden/);
});

test("opsChat folds historical embedded raw git diff while preserving Verify and prose Diff headings", () => {
  const window = { localStorage: { getItem: () => null, setItem() {} } };
  runInNewContext([labelsSource, modelSource, source].join("\n"), { window });
  const opts = {
    unifiedStream: true, lang: "zh-CN", esc: escapeHtml, formatTime: () => "",
    formatAction: (a) => window.gbLabels.formatActionLabel(a, "zh-CN"),
    formatStatus: (s) => window.gbLabels.formatStepStatus(s, "zh-CN"),
    renderStep: (st) => `<div class="step">${window.opsChat.stepContent(st, escapeHtml, "zh-CN")}</div>`,
  };
  const legacySummary = "已完成修改。\n\nChanged files: a.py\n\nDiff:\ndiff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-old\n+new\n\nVerify (exit=0):\nRan 1 test OK";
  const html = window.opsChat.render([{
    id: "st_legacy_diff", action: "agent_delegate", engine: "agy", jobId: "me_legacy_1", status: "completed",
    jobRef: { jobId: "me_legacy_1", engine: "agy", status: "completed", summaryPreview: legacySummary },
  }], opts).entriesHtml;
  assert.match(html, /已完成修改。[\s\S]*Changed files: a\.py[\s\S]*Verify \(exit=0\):/);
  assert.match(html, /aria-expanded="false" data-reply-raw-key="rawdiff:me_legacy_1"/);
  assert.match(html, /展开历史 Diff/);
  assert.match(html, /data-fold-panel-key="rawdiff:me_legacy_1" hidden/);
  assert.match(html, /diff --git a\/a\.py b\/a\.py/);

  const proseSummary = "审查结论：\n\nDiff:\n这里讨论的是普通正文，不是 git patch。";
  const proseHtml = window.opsChat.render([{
    id: "st_prose_diff", action: "agent_consult", engine: "agy", jobId: "me_prose_1", status: "completed",
    jobRef: { jobId: "me_prose_1", engine: "agy", status: "completed", summaryPreview: proseSummary },
  }], opts).entriesHtml;
  assert.doesNotMatch(proseHtml, /rawdiff:me_prose_1/);
  assert.match(proseHtml, /这里讨论的是普通正文/);

  const cappedSummary = "已完成。\n\nDiff:\ndiff --git a/a.py b/a.py\n+new\n... [L0 digest capped]";
  const cappedHtml = window.opsChat.render([{
    id: "st_capped_diff", action: "agent_delegate", engine: "agy", jobId: "me_cap_1", status: "completed",
    jobRef: { jobId: "me_cap_1", engine: "agy", status: "completed", summaryPreview: cappedSummary },
  }], opts).entriesHtml;
  assert.match(cappedHtml, /已完成。[\s\S]*\.\.\. \[L0 digest capped\][\s\S]*rawdiff:me_cap_1/);
});

test("running bubble liveChangedFiles uses pencil icon for editing, normal/added/deleted styles for edited, and jump buttons", () => {
  const window = { localStorage: { getItem: () => null, setItem() {} } };
  runInNewContext([labelsSource, modelSource, source].join("\n"), { window });
  const html = window.opsChat.render([{
    id: "st_live_pills", action: "agent_delegate", engine: "agy", jobId: "me_live_1", status: "running",
    jobRef: {
      jobId: "me_live_1", engine: "agy", status: "running",
      liveChangedFiles: [
        { path: "src/editing_new.py", state: "editing", fileStatus: "created" },
        { path: "src/created.py", state: "edited", fileStatus: "created" },
        { path: "src/deleted.py", state: "edited", fileStatus: "deleted" },
        { path: "src/mod.py", state: "edited", fileStatus: "modified" },
      ],
    },
  }], {
    unifiedStream: true, compactFilePills: true, lang: "zh-CN", esc: escapeHtml,
    formatTime: () => "", formatAction: (a) => a, formatStatus: (s) => s, renderStep: () => "",
  }).entriesHtml;
  assert.doesNotMatch(html, /td-spin-icon/);
  assert.match(html, /<button type="button" class="td-file-pill td-file-pill-editing" data-jump-file="src\/editing_new\.py"[\s\S]*td-file-pill-icon[\s\S]*<span>editing_new\.py<\/span><\/button>/);
  assert.match(html, /<button type="button" class="td-file-pill td-file-pill-added" data-jump-file="src\/created\.py"[^>]*><span>\+ created\.py<\/span><\/button>/);
  assert.match(html, /<button type="button" class="td-file-pill td-file-pill-deleted" data-jump-file="src\/deleted\.py"[^>]*><span>- deleted\.py<\/span><\/button>/);
  assert.match(html, /<button type="button" class="td-file-pill" data-jump-file="src\/mod\.py"[^>]*><span>mod\.py<\/span><\/button>/);
});

test("changedFiles and liveChangedFiles deduplicate mixed relative and absolute paths", () => {
  const window = { localStorage: { getItem: () => null, setItem() {} } };
  runInNewContext([labelsSource, modelSource, source].join("\n"), { window });
  const opts = {
    unifiedStream: true, compactFilePills: true, lang: "zh-CN", esc: escapeHtml,
    formatTime: () => "", formatAction: (a) => a, formatStatus: (s) => s, renderStep: () => "",
  };
  const doneHtml = window.opsChat.render([{
    id: "st_dedup_done", action: "agent_delegate", engine: "gemini_web", jobId: "me_dedup_1", status: "completed",
    projectRoot: "E:\\job\\Gemini-Bridge-Plus",
    changedFiles: ["backend/A.py", "desktop_ui_v2/ops_chat.js", "index.js", "D:\\other\\backend\\a.py"],
    jobRef: {
      jobId: "me_dedup_1", engine: "gemini_web", status: "completed",
      changedFiles: ["E:\\job\\Gemini-Bridge-Plus\\backend\\a.py", "e:/job/Gemini-Bridge-Plus/desktop_ui_v2/ops_chat.js"],
    },
  }], {
    ...opts,
    diffs: [
      { path: "E:/job/Gemini-Bridge-Plus/backend/a.py", status: "created" },
      { path: "e:\\job\\Gemini-Bridge-Plus\\desktop_ui_v2\\ops_chat.js", status: "deleted" },
      { path: "packages/a/index.js", status: "created" },
    ],
  }).entriesHtml;
  assert.match(doneHtml, /改动文件（4）/);
  assert.match(doneHtml, /class="td-file-pill td-file-pill-added" data-jump-file="backend\/A\.py"[^>]*>\+ A\.py<\/button>/);
  assert.match(doneHtml, /class="td-file-pill td-file-pill-deleted" data-jump-file="desktop_ui_v2\/ops_chat\.js"[^>]*>- ops_chat\.js<\/button>/);
  assert.match(doneHtml, /class="td-file-pill" data-jump-file="index\.js"[^>]*>index\.js<\/button>/);
  assert.match(doneHtml, /class="td-file-pill" data-jump-file="D:\\other\\backend\\a\.py"[^>]*>a\.py<\/button>/);

  for (const list of [["a.py", "E:/one/a.py", "E:/two/a.py"], ["E:/one/a.py", "E:/two/a.py", "a.py"]]) {
    const ambHtml = window.opsChat.render([{
      id: "st_dedup_amb", action: "agent_delegate", engine: "gemini_web", jobId: "me_dedup_amb", status: "completed",
      changedFiles: list,
    }], opts).entriesHtml;
    assert.match(ambHtml, /改动文件（3）/);
  }

  const liveHtml = window.opsChat.render([{
    id: "st_dedup_live", action: "agent_delegate", engine: "gemini_web", jobId: "me_dedup_2", status: "running",
    liveChangedFiles: [{ path: "backend/a.py", state: "edited" }, { path: "backend/b.py", state: "edited" }],
    jobRef: {
      jobId: "me_dedup_2", engine: "gemini_web", status: "running",
      liveChangedFiles: [
        { path: "E:\\job\\Gemini-Bridge-Plus\\backend\\a.py", state: "editing", fileStatus: "created" },
        { path: "E:\\job\\Gemini-Bridge-Plus\\backend\\b.py", state: "edited", fileStatus: "deleted" },
      ],
    },
  }], opts).entriesHtml;
  assert.match(liveHtml, /正在修改（2）/);
  assert.match(liveHtml, /td-file-pill-editing/);
  assert.match(liveHtml, /td-file-pill-deleted" data-jump-file="backend\/b\.py"/);

  const uncHtml = window.opsChat.render([{
    id: "st_dedup_unc", action: "agent_delegate", engine: "gemini_web", jobId: "me_dedup_unc", status: "completed",
    projectRoot: "\\\\Server\\Share\\Repo",
    changedFiles: ["src/A.py", "\\\\server\\share\\repo\\src\\a.py"],
  }], opts).entriesHtml;
  assert.match(uncHtml, /改动文件（1）/);

  const noRootRevHtml = window.opsChat.render([{
    id: "st_dedup_rev", action: "agent_delegate", engine: "gemini_web", jobId: "me_dedup_rev", status: "completed",
    changedFiles: ["E:/one/a.py", "E:/two/a.py", "E:/repo/src/b.py", "E:/repo/src/c.py"],
  }], {
    ...opts,
    diffs: [
      { path: "a.py", status: "created" },
      { path: "src/B.py", status: "created" },
      { path: "src/C.py", status: "created" },
      { path: "src/c.py", status: "deleted" },
    ],
  }).entriesHtml;
  assert.match(noRootRevHtml, /class="td-file-pill" data-jump-file="E:\/one\/a\.py"/);
  assert.match(noRootRevHtml, /class="td-file-pill" data-jump-file="E:\/two\/a\.py"/);
  assert.match(noRootRevHtml, /class="td-file-pill td-file-pill-added" data-jump-file="E:\/repo\/src\/b\.py"/);
  assert.match(noRootRevHtml, /class="td-file-pill" data-jump-file="E:\/repo\/src\/c\.py"/);
});
