(() => {
  "use strict";

  const avatars = {
    gemini: '<path d="M12 1c0 6-5 11-11 11 6 0 11 5 11 11 0-6 5-11 11-11-6 0-11-5-11-11Z" fill="currentColor"/>',
    codex: '<path d="m9 7-5 5 5 5m6-10 5 5-5 5m-2-11-2 12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>',
    agy: '<path d="m12 3 9 17h-4l-5-10-5 10H3L12 3Zm-3 14h6l-3-2-3 2Z" fill="currentColor"/>',
  };
  const isRoot = (st) => st.action === "agent_consult" || st.action === "agent_delegate";
  const isPoll = (st) => st.action === "agent_job_status";
  const isCancel = (st) => st.action === "agent_job_cancel";
  const isRunning = (status) => /^(running|queued|pending)$/i.test(status || "");
  const isError = (status) => /err|fail|deny|denied|cancel|expired|interrupted|timed_out|timeout/i.test(status || "");
  const parseTsSec = (iso) => {
    const ms = Date.parse(iso || "");
    return Number.isFinite(ms) ? ms / 1000 : 0;
  };
  const timestamp = (st) => Number(st.ts) || parseTsSec(st.createdAt);
  const jobId = (st) => st.jobId || st.jobRef?.jobId
    || /\b(me_\d+_[0-9a-f]{4,12})\b/i.exec([st.summary, st.log].join(" "))?.[1].toLowerCase();

  function groupSteps(steps) {
    const ordinarySteps = steps.map((st, idx) => ({ st, idx }))
      .filter(({ st }) => !isRoot(st) && !isPoll(st) && !isCancel(st));
    const turns = [];
    const byJob = new Map();
    for (const st of [...steps].sort((a, b) => timestamp(a) - timestamp(b))) {
      if (!isRoot(st) && !isPoll(st) && !isCancel(st)) continue;
      const id = jobId(st);
      let turn = id && byJob.get(id);
      if (!turn || isRoot(st)) {
        turn = { first: st, steps: [], jobRef: {}, pollCount: 0, firstPoll: Infinity, lastPoll: 0 };
        turns.push(turn);
        if (id) byJob.set(id, turn);
      }
      turn.steps.push(st);
      for (const [key, value] of Object.entries(st.jobRef || {})) {
        if (value) turn.jobRef[key] = value;
      }
      if (isPoll(st)) {
        const last = timestamp(st);
        const spanSec = Number(st.pollSpanSec) || 0;
        const firstTs = parseTsSec(st.firstCreatedAt) || (last ? last - spanSec : 0);
        turn.pollCount += Number(st.pollCount) || 1;
        if (firstTs > 0) turn.firstPoll = Math.min(turn.firstPoll, firstTs);
        if (last > 0) turn.lastPoll = Math.max(turn.lastPoll, last);
      }
    }
    return { ordinarySteps, turns };
  }

  function render(steps, options) {
    const { ordinarySteps, turns } = groupSteps(steps);
    const { lang, esc, formatTime, formatAction, formatStatus } = options;
    const en = lang === "en";
    const avatar = (kind, label) => `<span class="td-chat-avatar td-chat-avatar-${kind}" title="${esc(label)}"><svg viewBox="0 0 24 24" aria-hidden="true">${avatars[kind]}</svg></span>`;
    const renderTurn = ({ first, steps: entries, jobRef: ref, pollCount, firstPoll, lastPoll }) => {
      const engine = first.engine || ref.engine;
      const engineName = engine === "codex" ? "Codex" : engine === "agy" ? "AGY" : engine || (en ? "Engine" : "引擎");
      const status = first.jobStatus && !isRunning(first.jobStatus)
        ? first.jobStatus
        : ref.status || first.jobStatus || first.status;
      const running = isRunning(status);
      const error = isError(status);
      const pillClass = running ? "info" : error ? "warn" : "ok";
      const statusText = formatStatus(status);
      const title = [formatAction(first.action), first.model || ref.model, first.effort || ref.effort, formatTime(first.createdAt || "")]
        .filter(Boolean).join(" · ");
      const prompt = first.promptPreview || ref.promptPreview || first.summary;
      const reply = first.responsePreview || ref.summaryPreview || statusText;
      const fullLogPath = first.fullLogPath || ref.fullLogPath;
      const tokens = first.tokenUsage || ref.tokenUsage;
      const span = Number.isFinite(firstPoll) && lastPoll >= firstPoll ? Math.round(lastPoll - firstPoll) : 0;
      const fmtSpan = (sec) => {
        if (sec < 60) return en ? `${sec}s` : `${sec}秒`;
        const m = Math.floor(sec / 60);
        const r = sec % 60;
        return en ? `${m}m${r ? ` ${r}s` : ""}` : `${m}分${r ? `${r}秒` : ""}`;
      };
      const meta = [
        tokens?.totalTokens ? `${Number(tokens.totalTokens).toLocaleString(lang)} tok` : "",
        typeof tokens?.cacheHitPct === "number" ? (en ? `Cache hit ${tokens.cacheHitPct}%` : `缓存命中 ${tokens.cacheHitPct}%`) : "",
        pollCount ? (en ? `Polled ${pollCount}×` : `轮询 ${pollCount} 次`) : "",
        span ? (en ? `Over ${fmtSpan(span)}` : `跨度 ${fmtSpan(span)}`) : "",
        fullLogPath ? `${en ? "Full log" : "完整日志"}: ${fullLogPath}` : "",
      ].filter(Boolean).join(" · ");
      const notes = entries.map((st) => {
        if (isCancel(st) || (st !== first && isError(st.status))) {
          return [formatAction(st.action), formatStatus(st.status), st.log].filter(Boolean).join(" · ");
        }
        return !first.responsePreview && !ref.summaryPreview ? st.log : "";
      })
        .filter(Boolean);
      return `<div class="td-chat-turn">
        <div class="td-chat-message td-chat-request">
          <div class="td-chat-bubble"><div class="td-chat-meta">${esc(title)}</div>
            ${prompt ? `<div class="td-chat-text">${esc(prompt)}</div>` : ""}
          </div>
          ${avatar("gemini", "Gemini")}
        </div>
        <div class="td-chat-message">
          ${avatar(engine === "agy" ? "agy" : "codex", engineName)}
          <div class="td-chat-bubble">
            <div class="td-chat-meta"><strong>${esc(engineName)}</strong> <span class="pill ${pillClass}">${esc(statusText)}</span></div>
            <div class="td-chat-text">${esc(reply)}</div>
            ${notes.map((note) => `<div class="td-chat-text td-chat-meta">${esc(note)}</div>`).join("")}
            ${meta ? `<div class="td-chat-meta" title="${esc(meta)}">${esc(meta)}</div>` : ""}
          </div>
        </div>
      </div>`;
    };
    const chatHtml = turns.length ? `<details class="td-section-card td-chat-card" open>
      <summary class="td-section-title"><span>${en ? "Dual-engine collaboration" : "双引擎协同对话"}</span>
        <span class="pill">${en ? `${turns.length} ${turns.length === 1 ? "turn" : "turns"}` : `${turns.length} 轮`}</span>
      </summary>
      <div class="td-chat-scroll" tabindex="0">${turns.map(renderTurn).join("")}</div>
    </details>` : "";
    return { ordinarySteps, chatHtml };
  }

  window.renderOpsChat = render;
})();
