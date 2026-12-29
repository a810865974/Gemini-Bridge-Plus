import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";

const labelsSource = readFileSync(new URL("../desktop_ui_v2/shared_labels.js", import.meta.url), "utf8");
const uiCommonSource = readFileSync(new URL("../desktop_ui_v2/ui_common.js", import.meta.url), "utf8");
const detailSource = readFileSync(new URL("../desktop_ui_v2/task_detail.js", import.meta.url), "utf8");
const chatSource = readFileSync(new URL("../desktop_ui_v2/task_detail_chat.js", import.meta.url), "utf8");
const liveSource = readFileSync(new URL("../desktop_ui_v2/task_detail_live.js", import.meta.url), "utf8");
const diffSource = readFileSync(new URL("../desktop_ui_v2/task_detail_diff.js", import.meta.url), "utf8");

// Expose the closure only in the VM, leaving the WebView boot handler idle.
const exposedDetail = detailSource.replace(/\}\)\(\);\s*$/, `
  return { catchUpChat, loadOlderChat, state, renderSidebar, renderMain, renderLoadingSkeleton, prepareTaskSwitch, applyLive, fetchLiveFileDiff,
    selectView, selectedHistoryPath, restoreHistorySelection, loadFull, isTestFilePath, buildSidebarFiles };
})();`);

test("memory detail IDs route to ops.detail and ordinary IDs use timeline.get", async () => {
  for (const taskId of ["ops_turn:abc123", "activity:42", "job:me_1", "missing", "task_1"]) {
    const { window, loadFull, state } = fixture();
    state.taskId = taskId;
    const calls = [];
    window.GBUiCommon = { ...window.GBUiCommon, dispatch: async (op, payload) => {
      calls.push([op, payload.groupId ?? payload.taskId]);
      return { ok: false };
    } };
    await loadFull(taskId, { keepSelection: false, isCurrent: () => calls.length === 0 });
    const expected = ["missing", "task_1"].includes(taskId) ? "timeline.get" : "ops.detail";
    assert.deepEqual(calls, [[expected, taskId]]);
  }
});

function makeNode() {
  let html = "";
  return {
    dataset: {}, style: {},
    classList: { add() {}, remove() {}, toggle() {} },
    querySelector: () => null,
    writes: 0,
    get innerHTML() { return html; },
    set innerHTML(value) { html = value; this.writes++; },
  };
}

function fixture(clock = null) {
  const nodes = new Map();
  function getElementById(id) {
    if (!nodes.has(id)) nodes.set(id, makeNode());
    return nodes.get(id);
  }
  let mainCalls = 0;
  const context = {
    URLSearchParams,
    performance: clock || { now: () => 0 },
    setTimeout: clock?.schedule || setTimeout,
    clearTimeout,
    setInterval: () => 1,
    clearInterval() {},
    localStorage: { getItem: () => null, setItem() {} },
    document: {
      getElementById,
      documentElement: { dataset: {} },
      addEventListener() {},
      removeEventListener() {},
    },
    window: {
      location: { search: "?taskId=ops_a" },
      addEventListener() {},
      opsChat: {
        displayStepCount: (steps) => steps.length,
        deferRefresh() { mainCalls++; return false; },
        render: (steps) => ({ entriesHtml: JSON.stringify(steps) }),
        replaceCard(el, id, html) { el.innerHTML = html; },
      },
    },
  };
  runInNewContext(labelsSource, { window: context.window });
  runInNewContext(uiCommonSource, context);
  runInNewContext(diffSource, context);
  runInNewContext(liveSource, context);
  runInNewContext(chatSource, context);
  const detail = runInNewContext(exposedDetail, context);
  const entry = { path: "src/a.js", name: "a.js", status: "modified", diff: "@@ -1 +1 @@\n-old\n+new", truncated: false };
  Object.assign(detail.state, {
    card: { id: "ops_a", kind: "ops", steps: [], fileCount: 1 },
    diffs: [entry], diffsLoading: false, selectedView: "file:0",
  });
  const main = getElementById("td-main");
  const header = getElementById("td-header-usage");
  return {
    ...detail, window: context.window, entry, main, list: getElementById("td-file-list"),
    fileCount: getElementById("td-files-count"),
    ovSub: getElementById("nav-overview-sub"),
    chatBtn: getElementById("nav-chat"), chatSub: getElementById("nav-chat-sub"),
    counts: () => [header.writes, main.writes, mainCalls],
  };
}

function checkCache(render, node, changes) {
  render();
  render();
  assert.equal(node.writes, 1);
  for (const [target, key, value] of changes) {
    const before = node.writes;
    target[key] = value;
    render();
    assert.equal(node.writes, before + 1, key + " changed");
    render();
    assert.equal(node.writes, before + 1, key + " unchanged");
  }
}

test("sidebarFilesSig invalidates each input independently, including same-length edits", () => {
  const { state, entry, list, renderSidebar } = fixture();
  checkCache(renderSidebar, list, [
    [state, "lang", "en"],
    [state, "diffsLoading", true],
    [state, "selectedView", "overview"],
    [state.card, "fileCount", 2],
    [entry, "status", "added"],
    [entry, "diff", entry.diff.replace("new", "alt")],
  ]);
});

test("pruned snapshots leave clickable history records after loading", () => {
  const { state, list, fileCount, main, renderSidebar, selectView } = fixture();
  state.diffs = [];
  state.diffsLoading = true;
  state.selectedView = "overview";
  state.card.checkpointIds = ["cp"];
  state.card.steps = [{
    changedFiles: ["src/a.js", "", null],
    jobRef: { changedFiles: ["SRC\\a.js", "src/b.js"] },
  }];
  renderSidebar();
  assert.doesNotMatch(list.innerHTML, /histfile:/);
  state.diffsLoading = false;
  renderSidebar();
  assert.equal(fileCount.textContent, "2");
  assert.match(list.innerHTML, /b\.js[\s\S]*a\.js/);
  assert.doesNotMatch(list.innerHTML, /td-diff-stats|\+0|-0/);
  const views = [...list.innerHTML.matchAll(/data-view="([^"]+)"/g)].map(m => m[1]);
  assert.deepEqual(views, ["histfile:1", "histfile:0"]);
  selectView(views[0]);
  assert.match(main.innerHTML, /src\/b\.js/);
  assert.match(main.innerHTML, /该任务的改前快照已过期或已被清理，仅保留历史变更文件记录。/);
  state.card.steps[0].changedFiles[0] = "src/c.js";
  renderSidebar();
  assert.match(list.innerHTML, /c\.js/);
});

test("live files and snapshots take precedence and history selection follows the path", () => {
  const { state, list, fileCount, renderSidebar, selectView, selectedHistoryPath, restoreHistorySelection } = fixture();
  state.card.changedFiles = ["C:/repo/src/a.js", "src/b.js", "src/c.js"];
  state.card.liveChangedFiles = [{ path: "src/c.js" }];
  renderSidebar();
  assert.equal(fileCount.textContent, "3");
  assert.match(list.innerHTML, /data-view="file:0"/);
  assert.match(list.innerHTML, /data-view="livefile:0"/);
  assert.deepEqual(list.innerHTML.match(/histfile:\d+/g), ["histfile:1"]);
  selectView("histfile:1");
  const path = selectedHistoryPath();
  state.card.changedFiles = ["src/b.js"];
  restoreHistorySelection(path);
  assert.equal(state.selectedView, "histfile:0");
  state.diffs.push({ path: "C:/repo/src/b.js", name: "b.js" });
  restoreHistorySelection(path);
  assert.equal(state.selectedView, "file:1");
  renderSidebar();
  assert.doesNotMatch(list.innerHTML, /histfile:/);
});

test("diffViewSig tracks mode, language, content and truncation", () => {
  const { state, entry, main, renderMain } = fixture();
  checkCache(renderMain, main, [
    [state, "diffMode", "split"],
    [state, "diffMode", "unified"],
    [state, "lang", "en"],
    [entry, "diff", entry.diff.replace("new", "alt")],
    [entry, "truncated", true],
    [entry, "truncated", false],
  ]);
});

test("returning from overview restores the same file diff", () => {
  const { state, main, renderMain } = fixture();
  renderMain();
  const diff = main.innerHTML;
  assert.match(diff, /td-diff-head/);
  state.selectedView = "overview";
  renderMain();
  assert.match(main.innerHTML, /td-ops-list/);
  state.selectedView = "file:0";
  renderMain();
  assert.equal(main.writes, 3);
  assert.equal(main.innerHTML, diff);
});

for (const action of ["renderLoadingSkeleton", "prepareTaskSwitch"]) {
  test(action + " clears both signatures even when file contents match", () => {
    const view = fixture();
    const { state, entry, list, main, renderSidebar, renderMain } = view;
    renderSidebar();
    renderMain();
    const original = [list.innerHTML, main.innerHTML];
    const card = state.card;
    view[action]("ops_b");
    assert.equal(list.innerHTML, "");
    assert.match(main.innerHTML, /td-empty/);
    if (action === "prepareTaskSwitch") {
      assert.equal(state.taskId, "ops_b");
      state.card = { ...card, id: state.taskId };
      state.diffs = [{ ...entry }];
      state.selectedView = "file:0";
    }
    renderSidebar();
    renderMain();
    assert.deepEqual([list.writes, main.writes], [3, 3]);
    assert.deepEqual([list.innerHTML, main.innerHTML], original);
  });
}

function liveFixture(selectedView = "overview") {
  const view = fixture();
  const job = {
    jobId: "j", status: "running", liveText: "same", summaryPreview: "same",
    tokenUsage: { totalTokens: 42 }, uiSummaryStatus: "pending",
  };
  const { status, summaryPreview, ...fields } = job;
  const step = { ...fields, jobStatus: status, responsePreview: summaryPreview, jobRef: { ...job } };
  view.state.card.steps = [step];
  view.state.selectedView = selectedView;
  view.renderMain();
  function push(changes) {
    view.applyLive([{ ...job, tokenUsage: { ...job.tokenUsage }, ...changes }]);
  }
  return { ...view, step, push };
}

test("equivalent live jobs with fresh tokenUsage objects skip header and overview", () => {
  const { push, counts } = liveFixture();
  const before = counts();
  push({});
  push({});
  assert.deepEqual(counts(), before);
});

for (const [changes, field, expected] of [
  [{ status: "done" }, "jobStatus", "done"],
  [{ liveText: "updated" }, "responsePreview", "updated"],
  [{ uiSummaryStatus: "ready" }, "uiSummaryStatus", "ready"],
  [{ uiSummaryStatus: "ready", uiSummary: "summary" }, "uiSummary", "summary"],
]) {
  test("live change renders header and overview once for " + JSON.stringify(changes), () => {
    const { push, counts, step } = liveFixture();
    push(changes);
    assert.equal(step[field], expected);
    for (const [key, value] of Object.entries(changes)) assert.equal(step.jobRef[key], value);
    assert.deepEqual(counts(), [1, 2, 2]);
    push(changes);
    assert.deepEqual(counts(), [1, 2, 2]);
  });
}

test("live updates on a file refresh only the header, skipping even a cached renderMain", () => {
  const { main, push, counts } = liveFixture("file:0");
  const diff = main.innerHTML;
  push({ liveText: "updated" });
  assert.deepEqual(counts(), [1, 1, 1]);
  assert.equal(main.innerHTML, diff);
});

function pollingFixture() {
  const intervals = new Map();
  const timeouts = new Map();
  const listeners = [];
  let id = 0;
  const schedule = (timers) => (fn) => {
    timers.set(++id, fn);
    return id;
  };
  const window = {};
  runInNewContext(liveSource, {
    window, performance: { now: () => 100 },
    setInterval: schedule(intervals), clearInterval: (key) => intervals.delete(key),
    setTimeout: schedule(timeouts), clearTimeout: (key) => timeouts.delete(key),
    document: {
      hidden: false,
      addEventListener(type, fn) { listeners.push(fn); },
      removeEventListener(type, fn) {
        const index = listeners.indexOf(fn);
        if (index >= 0) listeners.splice(index, 1);
      },
    },
  });
  const requests = [];
  const applied = [];
  const live = window.taskDetailLive.create({
    getTaskId: () => "ops_a",
    getRunningJobIds: () => ["j"],
    dispatch: () => new Promise((resolve) => requests.push((liveText) => {
      resolve({ ok: true, data: { jobs: [{ jobId: "j", status: "running", liveText }] } });
    })),
    applyLive: ([job]) => applied.push(job.liveText),
    loadFull: () => assert.fail("stale queued refresh ran"),
  });
  return {
    live, requests, applied,
    tick: () => intervals.values().next().value(),
    firePush: () => {
      const [key, callback] = timeouts.entries().next().value;
      timeouts.delete(key);
      callback();
    },
    sizes: () => [intervals.size, timeouts.size, listeners.length],
  };
}

for (const action of ["stop", "dispose"]) {
  test(action + " clears timers and pending work, allowing an immediate restart", async () => {
    const { live, requests, applied, tick, sizes } = pollingFixture();
    live.start();
    live.start();
    assert.deepEqual(sizes(), [1, 0, 1]);
    const stale = tick();
    await Promise.resolve();
    assert.equal(requests.length, 1);
    const queued = live.loadTask("ops_a", { keepSelection: true });
    live.onStateChanged();
    live.onStateChanged();
    assert.deepEqual(sizes(), [1, 1, 1]);
    live[action]();
    live[action]();
    assert.deepEqual(sizes(), [0, 0, 0]);

    live.start();
    const fresh = tick();
    await Promise.resolve();
    assert.equal(requests.length, 2);
    requests[0]("stale");
    await Promise.all([stale, queued]);
    assert.deepEqual(applied, []);
    assert.equal(tick(), undefined, "old completion must not release the new request");
    requests[1]("fresh");
    await fresh;
    assert.deepEqual(applied, ["fresh"]);
    live.dispose();
    assert.deepEqual(sizes(), [0, 0, 0]);
  });
}

test("live changed files render clickable prefix icons, per-file +/- stats, and sidebar total", () => {
  const { state, list, renderSidebar } = fixture();
  state.diffs = [];
  state.card.steps = [{
    jobId: "me_1",
    jobStatus: "running",
    liveChangedFiles: [
      { path: "src/a.js", state: "editing", added: 3, removed: 1 },
      { path: "src/b.js", state: "edited", added: 5, removed: 2 },
    ],
  }];
  renderSidebar();
  assert.match(list.innerHTML, /<button[^>]+data-view="livefile:0"/);
  assert.match(list.innerHTML, /td-file-prefix-icon is-editing/);
  assert.doesNotMatch(list.innerHTML, /td-file-prefix-icon is-edited/);
  assert.ok(!list.innerHTML.includes("td-live-badge"));
  assert.match(list.innerHTML, /\+3/);
  assert.match(list.innerHTML, /-2/);
});

test("live changed files merge with existing checkpoint diffs without dropping new files", () => {
  const { state, list, renderSidebar } = fixture();
  // state.diffs already contains src/a.js (+1 -1) from pre-mutation checkpoint
  state.card.steps = [{
    jobId: "me_2",
    jobStatus: "running",
    liveChangedFiles: [
      { path: "src/a.js", state: "edited", added: 10, removed: 2, rev: 2 },
      { path: "src/new_file.py", state: "editing", rev: 1 },
    ],
  }];
  renderSidebar();
  assert.match(list.innerHTML, /data-view="livefile:0"/);
  assert.match(list.innerHTML, /data-view="livefile:1"/);
  assert.match(list.innerHTML, /new_file\.py/);
  assert.match(list.innerHTML, /\+10/);
  assert.ok(!list.innerHTML.includes('data-view="file:0"'), "matched diff should yield to live entry");
});

test("applyLive refreshes main diff view when viewing a livefile whose rev changes", () => {
  const { state, main, applyLive } = fixture();
  state.selectedView = "livefile:0";
  state.card.steps = [{
    jobId: "me_rev",
    jobStatus: "running",
    liveChangedFiles: [{ path: "src/a.js", state: "edited", added: 2, removed: 1, rev: 1 }],
  }];
  state.liveDiffs.set("me_rev:src/a.js", {
    path: "src/a.js", status: "modified", diff: "@@ -1 +1 @@\n-old\n+new", truncated: false,
    _liveSig: "edited:2:1:1",
  });
  const writesBefore = main.writes;
  applyLive([{
    jobId: "me_rev",
    status: "running",
    liveChangedFiles: [{ path: "src/a.js", state: "edited", added: 2, removed: 1, rev: 2 }],
  }]);
  assert.ok(main.writes > writesBefore, "applyLive should invoke renderMain for active livefile view");
});

test("__gbLoadTaskDetail returns 'loaded' for fresh seq and 'stale' without overwriting on outdated seq", () => {
  const { state, window } = fixture();
  assert.equal(window.__gbLoadTaskDetail("ops_new", 5), "loaded");
  assert.equal(state.taskId, "ops_new");
  assert.equal(window.__gbLoadTaskDetail("ops_old", 4), "stale");
  assert.equal(state.taskId, "ops_new");
  assert.equal(window.__gbLoadTaskDetail("ops_next", 6), "loaded");
  assert.equal(state.taskId, "ops_next");
});

test("task_detail_chat renders empty state, multi-turn bubbles, and AI summary fold", () => {
  const { window, state, main, chatSub, renderSidebar, renderMain } = fixture();
  const { renderChatView } = window.taskDetailChat;

  const emptyZh = renderChatView([], { lang: "zh-CN" });
  assert.match(emptyZh, /td-host-chat-empty/);
  assert.match(emptyZh, /对话原文自动收集/);
  const emptyEn = renderChatView([], { lang: "en" });
  assert.match(emptyEn, /Host Browser Channel/);

  const turns = [
    {
      id: 1,
      chat_title: "架构讨论",
      user_text: "请帮我检查任务详情页布局",
      assistant_text: "这是一段很长的 Gemini 原始回复内容，包含完整细节。",
      ai_summary: "核心结论：已调整布局并新增对话气泡流。",
      created_ts: 1735000000,
    },
    {
      id: 2,
      chat_title: "架构讨论",
      user_text: "下一步做什么？",
      assistant_text: "运行测试验证。",
      ai_summary: "",
      created_ts: 1735000060,
    },
  ];
  const html = renderChatView(turns, { lang: "zh-CN", formatTime: () => "2024-12-24 10:00" });
  assert.match(html, /td-chat-turn is-right td-host-chat-user/);
  assert.match(html, /td-chat-turn is-left td-host-chat-assistant/);
  assert.match(html, /icons\/avatar-gemini\.png/);
  assert.match(html, /#1/);
  assert.match(html, /#2/);
  assert.ok(!html.includes("<details"));
  assert.match(html, /class="td-chat-bubble" data-ctx-bubble="1" data-ctx-target="prompt"/);
  assert.match(html, /data-ctx-bubble="1" data-ctx-target="reply" data-ctx-job-id="chat_turn:1" data-ctx-summary-status="ready"/);
  assert.match(html, /data-ctx-bubble="1" data-ctx-target="reply" data-ctx-job-id="chat_turn:2" data-ctx-summary-status=""/);
  assert.match(html, /td-chat-summary-badge"><span class="td-chat-pill-icon" aria-hidden="true"><svg[\s\S]*?<\/svg><\/span><span>AI 总结<\/span>/);
  assert.match(html, /class="td-chat-fold-pair"/);
  assert.match(html, /<button type="button" class="td-chat-raw-toggle" aria-expanded="false" data-reply-raw-key="chat_turn:1">/);
  assert.match(html, /class="td-usage-chat-caret" aria-hidden="true"><svg/);
  assert.match(html, /class="td-chat-raw-label-closed">展开原文<\/span>/);
  assert.match(html, /class="td-chat-raw-label-open">收起原文<\/span>/);
  assert.match(html, /class="td-chat-fold-panel" data-fold-panel-key="chat_turn:1" hidden>/);
  assert.match(html, /class="td-chat-text td-chat-raw-body">这是一段很长的 Gemini 原始回复内容，包含完整细节。<\/div>/);
  assert.match(html, /核心结论：已调整布局并新增对话气泡流。/);
  assert.match(html, /运行测试验证。/);

  const calls = [];
  window.opsChat.deferRefresh = (_, id) => { calls.push(id); return false; };
  window.opsChat.replaceCard = (el, id, rendered, opts) => {
    calls.push(id);
    assert.equal(opts.skipUnchanged, true);
    el.innerHTML = rendered;
  };
  assert.match(html, /data-node-key="chat_turn:1:u"/);
  assert.match(html, /data-node-key="chat_turn:1:a"/);
  state.chatTurns = turns;
  state.selectedView = "chat";
  renderSidebar();
  renderMain();
  assert.equal(chatSub.textContent, "已收录2轮");
  assert.ok(!chatSub.textContent.includes("·"));
  assert.match(main.innerHTML, /td-host-chat-stream/);
  state.chatTurns[1].ai_summary = "new summary";
  renderMain();
  assert.match(main.innerHTML, /new summary/);
  assert.deepEqual(calls, Array(4).fill("chat:ops_a"));
});

test("renderSidebar projects per-card status and keeps recorded turns green", () => {
  const { window, state, ovSub, chatSub, renderSidebar } = fixture();
  const pulses = [];
  window.opsChatAnim = { playClass(el, cls) { if (el === chatSub) pulses.push(cls); } };
  const sampleTurns = [
    { id: 1, user_text: "u1", assistant_text: "a1" },
    { id: 2, user_text: "u2", assistant_text: "a2" },
  ];

  // 1. Saved turns
  state.chatTurns = sampleTurns;
  state.chatSyncState = { enabled: true, status: "done", reason: "" };
  renderSidebar();
  assert.equal(ovSub.className, "pill td-nav-pill");
  assert.equal(chatSub.className, "pill ok td-nav-pill");
  assert.equal(chatSub.textContent, "已收录2轮");
  assert.ok(!chatSub.textContent.includes("·"));

  // Background work must not displace a recorded count.
  state.chatSyncState = { enabled: true, status: "syncing", reason: "" };
  renderSidebar();
  assert.equal(chatSub.className, "pill ok td-nav-pill");
  assert.equal(chatSub.textContent, "已收录2轮");
  state.chatSyncState.status = "partial";
  renderSidebar();
  assert.match(chatSub.title, /补抓附件/);
  assert.deepEqual(pulses, []);
  state.chatTurns = [];
  state.chatSyncState.status = "queued";
  renderSidebar();
  assert.equal(chatSub.className, "pill warn td-nav-pill td-status-running");
  assert.match(chatSub.innerHTML, /td-status-spin/);
  state.chatSyncState.status = "syncing";
  renderSidebar();
  assert.deepEqual(pulses, ["td-pill-morph"]);
  assert.match(chatSub.innerHTML, /收录中/);
  state.chatSyncState.status = "waiting";
  renderSidebar();
  assert.equal(chatSub.textContent, "等待回复");
  state.chatSyncState.status = "retrying";
  renderSidebar();
  assert.match(chatSub.innerHTML, /重试中/);

  // 3. Error (0 turns)
  state.chatTurns = [];
  state.chatSyncState = { enabled: true, status: "error", reason: "no_sidebar_chat" };
  renderSidebar();
  assert.equal(chatSub.className, "pill danger td-nav-pill");
  assert.equal(chatSub.textContent, "收录异常");
  assert.equal(chatSub.title, "no_sidebar_chat");

  // 4. Off (0 turns, disabled)
  state.chatSyncState = { enabled: false, status: "missing", reason: "" };
  renderSidebar();
  assert.equal(chatSub.className, "pill td-nav-pill is-muted");
  assert.equal(chatSub.textContent, "未开启");

  // 5. Pending (0 turns, enabled missing)
  state.chatSyncState = { enabled: true, status: "missing", reason: "" };
  renderSidebar();
  assert.equal(chatSub.className, "pill td-nav-pill");
  assert.equal(chatSub.textContent, "待收录");
});

test("task_detail_chat renders valid user/assistant media thumbs and filters invalid paths", () => {
  const { window } = fixture();
  const { renderChatView } = window.taskDetailChat;
  const userImg = "chat_media/0123456789abcdef0123456789abcdef.webp";
  const modelImg = "chat_media/fedcba9876543210fedcba9876543210.png";
  const filePath = modelImg.replace(".png", ".html");
  const html = renderChatView([
    {
      id: 1,
      user_text: "请看这张截图",
      assistant_text: "这是生成的结果图",
      media: [
        { role: "user", path: userImg, alt: "用户截图" },
        { role: "assistant", path: modelImg, alt: "模型配图" },
        { role: "assistant", kind: "file", path: filePath, alt: 'demo<1>".html' },
        { role: "assistant", kind: "file", path: "../" + filePath, alt: "bad-path" },
        { role: "assistant", kind: "file", path: filePath.replace(".html", ".exe"), alt: "bad-ext" },
        { role: "user", path: "../secret.png", alt: "非法穿越" },
        { role: "assistant", path: "https://evil.example/a.png", alt: "外链" },
        { role: "assistant", path: "chat_media/short.webp", alt: "非法长度" },
      ],
    },
  ], { lang: "zh-CN" });
  assert.match(html, new RegExp(`data-chat-media-src="/${userImg}"`));
  assert.match(html, new RegExp(`<img src="/${userImg}" alt="用户截图" loading="lazy" />`));
  assert.match(html, new RegExp(`data-chat-media-src="/${modelImg}"`));
  assert.ok(html.includes(`class="td-chat-file-chip" data-chat-file-path="${filePath}"`));
  assert.match(html, /td-chat-file-ext">HTML<\/span>/);
  assert.ok(html.includes('td-chat-file-name">demo&lt;1&gt;&quot;.html</span>'));
  assert.doesNotMatch(html, /bad-path|bad-ext/);
  assert.match(html, new RegExp(`<img src="/${modelImg}" alt="模型配图" loading="lazy" />`));
  assert.match(
    html,
    new RegExp(`<div class="td-host-chat-col"><div class="td-host-chat-media">[^]*?data-chat-media-src="/${userImg}"[^]*?</div><div class="td-chat-bubble" data-ctx-bubble="1" data-ctx-target="prompt">`)
  );
  assert.match(
    html,
    new RegExp(`<div class="td-host-chat-col"><div class="td-host-chat-media">[^]*?data-chat-media-src="/${modelImg}"[^]*?</div><div class="td-chat-bubble" data-ctx-bubble="1" data-ctx-target="reply"`)
  );
  assert.ok(!html.includes("../secret.png"));
  assert.ok(!html.includes("evil.example"));
  assert.ok(!html.includes("short.webp"));

  // Image-only message renders media strip inside .td-host-chat-col without an empty bubble.
  const imgOnlyHtml = renderChatView([
    { id: 2, user_text: "", assistant_text: "收到", media: [{ role: "user", path: userImg, alt: "仅图" }] },
  ], { lang: "zh-CN" });
  assert.match(imgOnlyHtml, new RegExp(`<div class="td-host-chat-col"><div class="td-host-chat-media">[^]*?data-chat-media-src="/${userImg}"[^]*?</div></div>`));
  assert.ok(!imgOnlyHtml.includes('data-ctx-target="prompt"'));
});

test("chat poll serializes refreshes and ignores a late response after switching tasks", async () => {
  const window = {}, timers = new Map();
  let id = 0, resolve, renders = 0;
  runInNewContext(labelsSource, { window });
  runInNewContext(chatSource, {
    window, setTimeout: fn => { timers.set(++id, fn); return id; }, clearTimeout: key => timers.delete(key),
  });
  const state = { taskId: "ops_5", card: { chatId: "a" }, chatSyncState: { status: "syncing" } };
  const poller = window.taskDetailChat.createChatPoller(state, (op, args) => {
    assert.equal(op, "ops.detail");
    assert.equal(args.chatOnly, true);
    assert.equal(args.chatId, "a");
    return new Promise(done => { resolve = done; });
  }, () => renders++);
  poller.start();
  poller.start();
  assert.equal(timers.size, 1);
  const tick = () => { const fn = timers.get(id); timers.delete(id); return fn(); };
  const first = tick();
  assert.equal(timers.size, 0);
  resolve({ ok: true, data: { chatTurns: [{ id: 5 }], chatSyncState: { status: "syncing", revision: 7 } } });
  await first;
  assert.equal(renders, 1);
  const stale = tick();
  resolve({ ok: true, data: { chatTurns: [], chatSyncState: { status: "queued", revision: 6 } } });
  await stale;
  assert.equal(state.chatSyncState.revision, 7);
  assert.equal(renders, 1);
  const second = tick();
  poller.stop();
  state.taskId = "ops_6";
  resolve({ ok: true, data: { chatTurns: [], chatSyncState: { status: "done" } } });
  await second;
  assert.equal(state.chatTurns[0].id, 5);
  assert.equal(timers.size, 0);
});

test("state changes during a live request coalesce into one trailing request", async () => {
  const { live, requests, tick, firePush } = pollingFixture();
  live.start();
  const first = tick();
  await Promise.resolve();
  live.onStateChanged();
  live.onStateChanged();
  firePush();
  requests[0]("first");
  await first;
  await Promise.resolve();
  assert.equal(requests.length, 2);
  requests[1]("second");
  live.dispose();
});

test("group-scoped host files survive the terminal handoff", () => {
  const { state, list, applyLive } = fixture();
  state.diffs = [];
  applyLive([], { liveChangedFiles: [{ path: "host.py", state: "edited", rev: 1 }] });
  assert.match(list.innerHTML, /host\.py/);
  applyLive([], { liveChangedFiles: [] }, true);
  assert.equal(state.card.pendingFiles[0].path, "host.py");
  assert.match(list.innerHTML, /host\.py/);
});

test("a failed group diff retries without another revision", async () => {
  let now = 0;
  let retry;
  const { state, window, fetchLiveFileDiff } = fixture({
    now: () => now, schedule(fn) { retry = fn; },
  });
  const item = { groupId: "ops_a", path: "src/a.js", state: "edited", rev: 3 };
  state.card.liveChangedFiles = [item];
  state.selectedView = "livefile:0";
  let calls = 0;
  window.GBUiCommon = { ...window.GBUiCommon, dispatch: async () => {
    calls++;
    return calls === 1 ? { ok: false } : { ok: true, data: { ...item, diff: "+retried" } };
  } };
  await fetchLiveFileDiff(item);
  assert.equal(calls, 1);
  now = 1500;
  retry();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls, 2);
  assert.equal(state.liveDiffs.get("ops_a:src/a.js").diff, "+retried");
});

test("catch-up dispatch hides the button until the poll returns", async () => {
  const timers = [];
  const { state, window, main, renderMain, catchUpChat } = fixture({ now: () => 0, schedule(fn, delay) {
    if (delay === 350) timers.push(fn);
    return 1;
  } });
  state.taskId = "ops_a";
  state.card.chatId = "a";
  state.selectedView = "chat";
  state.chatSyncState = { enabled: true, canCatchUp: true, status: "missing" };
  window.GBUiCommon = { ...window.GBUiCommon, dispatch: async (op, payload) => {
    assert.equal(op, "ops.detail");
    assert.deepEqual({ ...payload }, { groupId: "ops_a", chatId: "a", chatOnly: true, includeDiffs: false,
      ...(payload.catchUp ? { catchUp: true } : {}) });
    return { ok: true, data: {
      chatTurns: payload.catchUp ? [] : [{ user_text: "recorded" }],
      chatSyncState: { enabled: true, status: payload.catchUp ? "queued" : "done", canCatchUp: false,
        revision: payload.catchUp ? 8 : 10 },
    } };
  } };
  renderMain();
  assert.match(main.innerHTML, /td-host-chat-empty.*data-chat-catch-up/);
  const enqueuing = catchUpChat();
  assert.equal(state.chatSyncState.status, "missing");
  await enqueuing;
  assert.equal(state.chatSyncState.status, "queued");
  assert.doesNotMatch(main.innerHTML, /data-chat-catch-up/);
  assert.equal(timers.length, 1);
  await timers[0]();
  assert.match(main.innerHTML, /recorded/);
  assert.doesNotMatch(main.innerHTML, /data-chat-catch-up/);
});

test("chat catch-up requires eligibility and saved turns show a normal count", () => {
  const { window, state, chatSub, renderSidebar } = fixture();
  const { renderChatView } = window.taskDetailChat;
  const turns = [{ id: 1, user_text: "q1", assistant_text: "a1" }];
  const html = renderChatView(turns, { lang: "zh-CN", canCatchUp: true });
  assert.match(html, /class="td-chat-load-more"/);
  assert.equal(html.match(/data-chat-catch-up="1"/g).length, 1);
  assert.match(html, /补录对话/);
  assert.match(renderChatView(turns, { canCatchUp: true, partial: true }), /补抓附件/);
  assert.match(renderChatView([], { lang: "en", canCatchUp: true }), /Catch up chat/);
  for (const list of [[], turns]) {
    assert.doesNotMatch(renderChatView(list, { canCatchUp: false }), /data-chat-catch-up/);
  }

  state.chatTurns = turns;
  state.chatSyncState = { enabled: true, status: "done", reason: "" };
  renderSidebar();
  assert.match(chatSub.className, /ok/);
  assert.doesNotMatch(chatSub.textContent, /\+$/);
});

test("hasMoreHistory renders top continue-recording bar, hides while syncing, and triggers loadOlder", async () => {
  const timers = [];
  const { state, window, main, renderMain, loadOlderChat } = fixture({ now: () => 0, schedule(fn, delay) {
    if (delay === 350) timers.push(fn);
    return 1;
  } });
  const { renderChatView } = window.taskDetailChat;
  const turns = [{ id: 2, user_text: "later_q", assistant_text: "later_a" }];

  // Top bar renders before turns when hasMoreHistory=true and not syncing, hidden while syncing.
  const zhHtml = renderChatView(turns, { lang: "zh-CN", hasMoreHistory: true, syncing: false });
  assert.match(zhHtml, /^<div class="td-unified-stream td-host-chat-stream"><div class="td-chat-load-more td-chat-load-older" data-chat-load-older-bar="1">[\s\S]*data-chat-load-older="1">继续收录<\/button><\/div>[\s\S]*later_q/);
  const enHtml = renderChatView(turns, { lang: "en", hasMoreHistory: true, syncing: false });
  assert.match(enHtml, /Continue recording/);
  assert.doesNotMatch(renderChatView(turns, { lang: "zh-CN", hasMoreHistory: true, syncing: true }), /data-chat-load-older/);
  assert.doesNotMatch(renderChatView(turns, { lang: "zh-CN", hasMoreHistory: false, syncing: false }), /data-chat-load-older/);

  // Clicking loadOlder dispatches loadOlder: true, hides bar while queued, and refreshes on poll completion.
  state.taskId = "ops_a";
  state.card.chatId = "a";
  state.selectedView = "chat";
  state.chatTurns = turns;
  state.chatSyncState = { enabled: true, status: "done", hasMoreHistory: true, revision: 5 };
  const payloads = [];
  window.GBUiCommon = { ...window.GBUiCommon, dispatch: async (op, payload) => {
    assert.equal(op, "ops.detail");
    payloads.push({ ...payload });
    if (payload.loadOlder) {
      return { ok: true, data: {
        chatTurns: turns,
        chatSyncState: { enabled: true, status: "queued", hasMoreHistory: true, revision: 6 },
      } };
    }
    return { ok: true, data: {
      chatTurns: [{ id: 1, user_text: "earlier_q", assistant_text: "earlier_a" }, ...turns],
      chatSyncState: { enabled: true, status: "done", hasMoreHistory: false, revision: 8 },
    } };
  } };
  renderMain();
  assert.match(main.innerHTML, /data-chat-load-older="1"/);
  await loadOlderChat();
  assert.deepEqual(payloads[0], { groupId: "ops_a", chatId: "a", chatOnly: true, loadOlder: true, includeDiffs: false });
  assert.equal(state.chatSyncState.status, "queued");
  assert.doesNotMatch(main.innerHTML, /data-chat-load-older/);
  assert.equal(timers.length, 1);
  await timers[0]();
  assert.equal(state.chatSyncState.hasMoreHistory, false);
  assert.match(main.innerHTML, /earlier_q[\s\S]*later_q/);
  assert.doesNotMatch(main.innerHTML, /data-chat-load-older/);
});

test("disabled sync hides chat actions and blocks concurrent loadOlder + catchUp clicks", async () => {
  const { state, window, main, renderMain, loadOlderChat, catchUpChat } = fixture();
  state.taskId = "ops_a";
  state.card.chatId = "a";
  state.selectedView = "chat";
  state.chatTurns = [{ id: 1, user_text: "q1", assistant_text: "a1" }];

  // P2-06: enabled=false hides both buttons and suppresses dispatches.
  const calls = [];
  let releaseFirst;
  window.GBUiCommon = { ...window.GBUiCommon, dispatch: (op, payload) => {
    calls.push({ op, ...payload });
    return new Promise((resolve) => { releaseFirst = resolve; });
  } };
  state.chatSyncState = { enabled: false, status: "partial", hasMoreHistory: true, canCatchUp: true, revision: 1 };
  renderMain();
  assert.doesNotMatch(main.innerHTML, /data-chat-load-older/);
  assert.doesNotMatch(main.innerHTML, /data-chat-catch-up/);
  await loadOlderChat();
  await catchUpChat();
  assert.equal(calls.length, 0);

  // Busy state also blocks catchUp.
  state.chatSyncState = { enabled: true, status: "syncing", hasMoreHistory: true, canCatchUp: true, revision: 2 };
  await catchUpChat();
  assert.equal(calls.length, 0);

  // P2-07: clicking loadOlder and immediately clicking catchUp on the same card only dispatches once.
  state.chatSyncState = { enabled: true, status: "partial", hasMoreHistory: true, canCatchUp: true, revision: 3 };
  const p1 = loadOlderChat();
  const p2 = catchUpChat();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].loadOlder, true);
  releaseFirst({ ok: true, data: {
    chatTurns: state.chatTurns,
    chatSyncState: { enabled: true, status: "queued", hasMoreHistory: true, canCatchUp: false, revision: 4 },
  } });
  await Promise.all([p1, p2]);
  assert.equal(calls.length, 1);
});

test("chat poll backs off after 30s, keeps polling past 90s up to 285s, refreshes on completion, and stops past 285s", async () => {
  let clock = 0;
  let id = 0;
  const window = {};
  const timers = new Map();
  const delays = [];
  runInNewContext(labelsSource, { window });
  runInNewContext(chatSource, {
    window,
    performance: { now: () => clock },
    setTimeout: (fn, delay) => {
      delays.push({ at: clock, delay });
      timers.set(++id, { fn, delay });
      return id;
    },
    clearTimeout: (key) => timers.delete(key),
  });

  // 1. Deep load_older completing at 240s (>90s) continues polling with 500ms -> 1500ms backoff and refreshes.
  let renders = 0;
  let doneRenders = 0;
  const state = {
    taskId: "ops_20",
    card: { chatId: "deep_c" },
    chatTurns: [{ id: 10, user_text: "latest" }],
    chatSyncState: { enabled: true, status: "syncing", hasMoreHistory: true, revision: 1 },
  };
  const poller = window.taskDetailChat.createChatPoller(state, async () => {
    if (clock >= 240000) {
      return {
        ok: true,
        data: {
          chatTurns: [{ id: 9, user_text: "older" }, { id: 10, user_text: "latest" }],
          chatSyncState: { enabled: true, status: "done", hasMoreHistory: false, revision: 2 },
        },
      };
    }
    return {
      ok: true,
      data: {
        chatTurns: state.chatTurns,
        chatSyncState: { enabled: true, status: "syncing", hasMoreHistory: true, revision: 1 },
      },
    };
  }, () => {
    renders++;
    if (state.chatSyncState?.status === "done") doneRenders++;
  });

  poller.start();
  assert.equal(delays[0].delay, 350);
  let steps = 0;
  while (timers.size > 0 && steps < 400) {
    const [key, entry] = timers.entries().next().value;
    timers.delete(key);
    clock += entry.delay;
    await entry.fn();
    steps++;
  }
  assert.ok(clock >= 240000 && clock < 250000, `expected completion around 240s, got ${clock}ms`);
  assert.equal(state.chatSyncState.status, "done");
  assert.equal(state.chatSyncState.hasMoreHistory, false);
  assert.equal(state.chatTurns.length, 2);
  assert.ok(renders >= 1);
  assert.equal(doneRenders, 1);
  assert.equal(timers.size, 0);
  assert.ok(delays.some((d) => d.at > 0 && d.at < 30000 && d.delay === 500));
  assert.ok(delays.some((d) => d.at >= 30000 && d.delay === 1500));
  assert.ok(delays.some((d) => d.at >= 120000 && d.delay === 1500));

  // 2. Perpetual syncing keeps polling through 280s and stops once wall clock exceeds 285s.
  clock = 0;
  delays.length = 0;
  const stuckState = {
    taskId: "ops_21",
    card: { chatId: "stuck_c" },
    chatTurns: [],
    chatSyncState: { enabled: true, status: "syncing", hasMoreHistory: true, revision: 1 },
  };
  const stuckPoller = window.taskDetailChat.createChatPoller(stuckState, async () => ({
    ok: true,
    data: { chatTurns: [], chatSyncState: { enabled: true, status: "syncing", hasMoreHistory: true, revision: 1 } },
  }), () => {});
  stuckPoller.start();
  let stuckSteps = 0;
  while (timers.size > 0 && stuckSteps < 400) {
    const [key, entry] = timers.entries().next().value;
    timers.delete(key);
    clock += entry.delay;
    await entry.fn();
    stuckSteps++;
  }
  assert.equal(timers.size, 0);
  assert.ok(delays.some((d) => d.at >= 280000), `expected active polling at >=280s, max was ${delays.at(-1)?.at}`);
  assert.ok(clock > 285000 && clock <= 288000, `expected stop right after 285s, stopped at ${clock}ms`);
});

test("distinct relative paths with shared suffixes are not falsely deduplicated", () => {
  const { state, list, fileCount, renderSidebar } = fixture();
  state.diffs = [];
  state.card.changedFiles = ["a.py", "src/a.py", "README.md", "docs/README.md"];
  renderSidebar();
  assert.equal(fileCount.textContent, "4");
  const views = [...list.innerHTML.matchAll(/data-view="(histfile:\d+)"/g)].map((m) => m[1]);
  assert.deepEqual(views, ["histfile:3", "histfile:2", "histfile:1", "histfile:0"]);
  state.diffs = [{ path: "C:/repo/src/a.py", name: "a.py", status: "modified", diff: "" }];
  state.card.changedFiles = ["src/a.py", "README.md", "docs/README.md"];
  renderSidebar();
  assert.equal(fileCount.textContent, "3");
  assert.match(list.innerHTML, /data-view="file:0"/);
  assert.deepEqual(list.innerHTML.match(/histfile:\d+/g), ["histfile:2", "histfile:1"]);
});

test("no card.files leak, reverse live order, live fileStatus, and prod/test filter linkage", () => {
  const { state, list, fileCount, renderSidebar, isTestFilePath } = fixture();
  assert.equal(isTestFilePath("backend/tests/test_a.py"), true);
  assert.equal(isTestFilePath("extension/test_frontend.mjs"), true);
  assert.equal(isTestFilePath("src/foo.spec.ts"), true);
  assert.equal(isTestFilePath("pytest.ini"), false);
  assert.equal(isTestFilePath("vitest.config.ts"), false);
  assert.equal(isTestFilePath("src/app.py"), false);
  // Running task suppresses history fallback & card.files never leaks.
  state.diffs = [];
  state.card = { id: "ops_r", kind: "ops", isActive: true, fileCount: 9, files: ["a.py"], changedFiles: ["b.py"], steps: [] };
  renderSidebar();
  assert.equal(fileCount.textContent, "0");
  assert.doesNotMatch(list.innerHTML, /a\.py|b\.py/);
  // Completed with complete snapshots suppresses history fallback even if diffs is empty.
  state.card = { id: "ops_c", kind: "ops", isActive: false, checkpointIds: ["cp1"], files: ["a.py"], changedFiles: ["b.py"], steps: [] };
  state.loadedCheckpointIds = ["cp1"];
  renderSidebar();
  assert.equal(fileCount.textContent, "0");
  // Live sorting (editing first, rev desc) + live fileStatus + filter counts.
  state.card = {
    id: "ops_l", kind: "ops", isActive: true, steps: [],
    liveChangedFiles: [
      { path: "src/old.py", state: "edited", fileStatus: "deleted", rev: 2, added: 0, removed: 5 },
      { path: "backend/tests/test_x.py", state: "editing", fileStatus: "created", rev: 1, added: 4, removed: 0 },
      { path: "src/new.py", state: "edited", fileStatus: "created", rev: 5, added: 10, removed: 0 },
    ],
  };
  renderSidebar();
  assert.deepEqual([...list.innerHTML.matchAll(/data-view="(livefile:\d+)"/g)].map(m => m[1]), ["livefile:1", "livefile:2", "livefile:0"]);
  assert.match(list.innerHTML, /td-file-editing[\s\S]*test_x\.py/);
  assert.match(list.innerHTML, /td-file-added[\s\S]*\+ new\.py/);
  assert.match(list.innerHTML, /td-file-deleted[\s\S]*- old\.py/);
  state.fileFilter = { prod: true, test: false };
  renderSidebar();
  assert.equal(fileCount.textContent, "2/3");
  assert.doesNotMatch(list.innerHTML, /test_x\.py/);
});
