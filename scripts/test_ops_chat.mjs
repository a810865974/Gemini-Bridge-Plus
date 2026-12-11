import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../desktop_ui_v2/ops_chat.js", import.meta.url), "utf8");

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
    querySelector: () => card,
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
  runInNewContext(source, { window });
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
  }).chatHtml;
}

test("reply strips digest wrappers and renders compact localized pills and log actions", () => {
  const html = renderReply({
    responsePreview: `[Codex · gpt-6.2-sol] status=completed | session=abc\r\n\r\nReply <body>\r\n\r\nFull log: ${logPath}`,
    durationMs: 116600,
    jobRef: { durationMs: 31000 },
  });
  assert.match(html, /td-chat-meta">Execute · 23:44:01<\/div>/);
  assert.match(html, /<strong>gpt-6\.2-sol · 中<\/strong><span class="pill ok">completed/);
  assert.doesNotMatch(html, /<strong>Codex<\/strong>/);
  assert.match(html, /<span class="pill">233\.6k tok<\/span>/);
  assert.ok(html.includes('<span class="pill">1分57秒</span>'));
  assert.match(html, /class="td-chat-text">Reply &lt;body><\/div>/);
  assert.doesNotMatch(html, /status=completed|Full log:|轮询|Polled|31秒|17秒/);
  assert.ok(html.includes(`title="${logPath}"`));
  assert.ok(html.includes(String.raw`<span class="td-chat-log-prefix">C:\Users\...\</span>`));
  assert.match(html, /td-chat-log-filename">cmd_1797000356583_bca4ab\.log<\/span>/);
  assert.match(html, /data-copy-path="[^"]+" title="复制路径" aria-label="复制路径"[^>]*><svg/);
  assert.match(html, /data-reveal-path="[^"]+" title="打开文件所在位置" aria-label="打开文件所在位置"[^>]*><svg/);
});

test("reply keeps real paragraphs and falls back to job ref duration or poll span", () => {
  const preview = "[AGY · model] status=completed\n\nFull log: mentioned in the reply\n\nFinal paragraph\n\nFull log (distilled above): /tmp/log\ncontinued footer";
  let html = renderReply({ lang: "en", responsePreview: preview, jobRef: { durationMs: 42400 } });
  assert.match(html, /<strong>gpt-6\.2-sol · medium<\/strong><span class="pill ok">completed/);
  assert.match(html, /<span class="pill">42s<\/span>/);
  assert.match(html, /Full log: mentioned in the reply\n\nFinal paragraph<\/div>/);
  assert.doesNotMatch(html, /status=completed|distilled above|continued footer|Polled/);
  const agyHtml = renderPollingSteps([
    { action: "agent_consult", jobId: "agy1", ts: 10, engine: "agy", model: "gemini-4-hydrogen-medium", effort: "medium", status: "completed", responsePreview: "ok" },
  ], "zh").chatHtml;
  assert.match(agyHtml, /<strong>gemini-4-hydrogen · 中<\/strong><span class="pill ok">completed/);
  assert.doesNotMatch(agyHtml, /hydrogen-medium/);
  html = renderReply({ lang: "en", responsePreview: preview });
  assert.match(html, /<span class="pill">17s<\/span>/);
  assert.match(html, /aria-label="Copy path"/);
  assert.match(html, /aria-label="Open file location"/);
});

test("log actions send the full path and copy feedback restores the icon", async () => {
  const calls = [], timers = [];
  const makeButton = (action, title) => ({
    title,
    dataset: action === "copy" ? { copyPath: logPath } : { revealPath: logPath },
    hasAttribute: (attribute) => attribute === "data-copy-path" && action === "copy",
    closest: () => ({ dataset: { logLang: "en" } }),
    addEventListener(_event, handler) { this.click = handler; },
    setAttribute(_attribute, value) { this.label = value; },
  });
  const copy = makeButton("copy", "Copy path");
  const reveal = makeButton("reveal", "Open file location");
  const window = {
    setTimeout(fn, delay) { timers.push({ fn, delay }); },
    pywebview: { api: {
      copy_text(path) { calls.push(["copy", path]); return { ok: true }; },
      reveal_path(path) { calls.push(["reveal", path]); return { ok: true }; },
    } },
  };
  runInNewContext(source, { window });
  const scroll = { dataset: {}, addEventListener() {} };
  const card = { querySelector: () => scroll, querySelectorAll: () => [copy, reveal], addEventListener() {} };
  window.opsChat.replaceCard({ dataset: {}, querySelector: () => card, addEventListener() {} }, "task", "");
  await copy.click();
  assert.equal(copy.dataset.feedback, "copied");
  assert.match(copy.innerHTML, /m5 12 4 4L19 6/);
  assert.equal(copy.label, "Copied");
  assert.equal(timers[0].delay, 1500);
  timers[0].fn();
  assert.equal(copy.label, "Copy path");
  assert.equal(copy.disabled, false);
  await reveal.click();
  assert.equal(reveal.disabled, false);
  assert.deepEqual(calls, [["copy", logPath], ["reveal", logPath]]);
});

function renderPollingSteps(steps, lang = "en") {
  const window = {};
  runInNewContext(source, { window });
  return window.opsChat.render(steps, {
    lang, esc: escapeHtml, formatTime: () => "", formatAction: (value) => value,
    formatStatus: (value) => value,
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
  assert.equal(result.ordinarySteps.length, 0);
  assert.equal((result.chatHtml.match(/class="td-chat-turn"/g) || []).length, 1);
  assert.match(result.chatHtml, /Root request/);
  assert.match(result.chatHtml, /Merged result/);
});

test("orphan and unidentified normal polls are invisible, while errors remain visible", () => {
  const result = renderPollingSteps([
    { action: "agent_job_status", jobId: "orphan", status: "running", summary: "Orphan query" },
    { action: "agent_job_status", status: "succeeded", log: "Unidentified query" },
    { action: "agent_job_status", status: "timed_out", log: "Query error" },
  ]);
  assert.equal(result.chatHtml, "");
  assert.equal(result.ordinarySteps.length, 1);
  assert.equal(result.ordinarySteps[0].st.log, "Query error");
});

test("normal poll logs stay out of chat notes even when there is no reply preview", () => {
  const result = renderPollingSteps([
    { action: "agent_consult", jobId: "job", ts: 1, jobStatus: "running" },
    { action: "agent_job_status", jobId: "job", ts: 2, status: "succeeded", log: "Poll noise" },
    { action: "agent_job_status", jobId: "job", ts: 3, status: "failed", log: "Poll failed" },
    { action: "agent_job_cancel", jobId: "job", ts: 4, status: "ok", log: "Cancelled by user" },
  ]);
  assert.doesNotMatch(result.chatHtml, /Poll noise/);
  assert.match(result.chatHtml, /Poll failed/);
  assert.match(result.chatHtml, /Cancelled by user/);
});
