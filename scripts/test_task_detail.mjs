import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";

const uiCommonSource = readFileSync(new URL("../desktop_ui_v2/ui_common.js", import.meta.url), "utf8");
const detailSource = readFileSync(new URL("../desktop_ui_v2/task_detail.js", import.meta.url), "utf8");
const liveSource = readFileSync(new URL("../desktop_ui_v2/task_detail_live.js", import.meta.url), "utf8");
const diffSource = readFileSync(new URL("../desktop_ui_v2/task_detail_diff.js", import.meta.url), "utf8");

// Expose the closure only in the VM, leaving the WebView boot handler idle.
const exposedDetail = detailSource.replace(/\}\)\(\);\s*$/, `
  return { state, renderSidebar, renderMain, renderLoadingSkeleton, prepareTaskSwitch, applyLive };
})();`);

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

function fixture() {
  const nodes = new Map();
  function getElementById(id) {
    if (!nodes.has(id)) nodes.set(id, makeNode());
    return nodes.get(id);
  }
  let mainCalls = 0;
  const context = {
    URLSearchParams,
    performance: { now: () => 0 },
    setTimeout,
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
      gbLabels: { APP_NAME: "Bridge" },
      opsChat: {
        displayStepCount: (steps) => steps.length,
        deferRefresh() { mainCalls++; return false; },
        render: (steps) => ({ entriesHtml: JSON.stringify(steps) }),
        replaceCard(el, id, html) { el.innerHTML = html; },
      },
    },
  };
  runInNewContext(uiCommonSource, context);
  runInNewContext(diffSource, context);
  runInNewContext(liveSource, context);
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
  assert.match(list.innerHTML, /td-file-prefix-icon is-edited/);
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
