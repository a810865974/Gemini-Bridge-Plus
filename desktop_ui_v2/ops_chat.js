(() => {
  "use strict";

  const avatarSrc = {
    gemini: "icons/avatar-gemini.png",
    codex: "icons/avatar-gpt.png",
    agy: "icons/avatar-agy.png",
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

  const fmtTok = (n) => {
    const v = Number(n || 0);
    if (!Number.isFinite(v) || v <= 0) return "0";
    if (v >= 1000000) return `${(v / 1000000).toFixed(2)}M`;
    if (v >= 1000) return `${(v / 1000).toFixed(1)}k`;
    return String(Math.round(v));
  };
  const fmtTokDetail = (tu) => {
    if (!tu || !tu.totalTokens) return "";
    const parts = [];
    if (tu.inputTokens) parts.push(`输入 ${fmtTok(tu.inputTokens)}`);
    if (typeof tu.cacheHitPct === "number") parts.push(`缓存命中 ${tu.cacheHitPct}%`);
    else if (tu.cachedInputTokens) parts.push(`缓存 ${fmtTok(tu.cachedInputTokens)}`);
    if (tu.outputTokens) parts.push(`输出 ${fmtTok(tu.outputTokens)}`);
    if (tu.reasoningTokens) parts.push(`思考 ${fmtTok(tu.reasoningTokens)}`);
    return `${fmtTok(tu.totalTokens)} tok${parts.length ? `（${parts.join(" · ")}）` : ""}`;
  };
  const fmtQuota = (qa) => {
    if (!qa || typeof qa !== "object") return "";
    const segs = [];
    const cp = [];
    if (typeof qa.codex5h === "number") cp.push(`5h ${qa.codex5h}%`);
    if (typeof qa.codex7d === "number") cp.push(`7d ${qa.codex7d}%`);
    if (cp.length) segs.push(`Codex 剩余 ${cp.join(" / ")}`);
    const ap = [];
    if (typeof qa.agy5h === "number") ap.push(`5h ${qa.agy5h}%`);
    if (typeof qa.agy7d === "number") ap.push(`7d ${qa.agy7d}%`);
    if (ap.length) segs.push(`AGY 剩余 ${ap.join(" / ")}`);
    return segs.join(" | ");
  };

  function render(steps, options) {
    const { ordinarySteps, turns } = groupSteps(steps);
    const { lang, esc, formatTime, formatAction, formatStatus, usage } = options;
    const en = lang === "en";
    const avatar = (kind, label) => `<span class="td-chat-avatar td-chat-avatar-${kind}" title="${esc(label)}"><img class="td-chat-avatar-img" src="${avatarSrc[kind] || avatarSrc.codex}" alt="${esc(label)}" /></span>`;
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
      const poll = [
        pollCount ? (en ? `Polled ${pollCount}×` : `轮询 ${pollCount} 次`) : "",
        span ? fmtSpan(span) : "",
      ].filter(Boolean).join(" · ");
      const badges = [
        tokens?.totalTokens ? `${Number(tokens.totalTokens).toLocaleString(lang)} tok` : "",
        typeof tokens?.cacheHitPct === "number" ? (en ? `Cache hit ${tokens.cacheHitPct}%` : `缓存命中 ${tokens.cacheHitPct}%`) : "",
        poll,
      ].filter(Boolean).map((label) => `<span class="pill">${esc(label)}</span>`).join("");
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
            <div class="td-chat-head td-chat-meta"><strong>${esc(engineName)}</strong><span class="pill ${pillClass}">${esc(statusText)}</span>${badges}</div>
            <div class="td-chat-text">${esc(reply)}</div>
            ${notes.map((note) => `<div class="td-chat-text td-chat-meta">${esc(note)}</div>`).join("")}
            ${fullLogPath ? `<div class="td-chat-log td-chat-meta">
              <span>${en ? "Full log" : "完整日志"}: ${esc(fullLogPath)}</span>
              <button type="button" class="btn btn-secondary btn-sm" data-copy-path="${esc(fullLogPath)}" data-copy-lang="${en ? "en" : "zh"}" aria-live="polite">${en ? "Copy" : "复制"}</button>
            </div>` : ""}
          </div>
        </div>
      </div>`;
    };
    const engines = Object.entries(usage?.byEngine || {}).filter(([, entry]) => entry);
    const rows = engines.map(([key, entry]) => {
      const engine = key === "codex" ? "Codex" : key === "agy" ? "AGY" : key.toUpperCase();
      const config = [entry.models?.join("/"), entry.efforts?.join("/")].filter(Boolean).join(" · ");
      const tokens = fmtTokDetail(entry);
      const quota = fmtQuota(entry.quotaAfter);
      return `<span class="td-ops-meta"><strong>${esc(config ? `${engine} (${config})` : engine)}</strong>
        ${tokens ? `<span>· ${esc(tokens)}</span>` : ""}${quota ? `<span>· ${esc(quota)}</span>` : ""}
      </span>`;
    }).join("");
    const quota = fmtQuota(usage?.quotaAfter);
    const hasEngineQuota = engines.some(([, entry]) => fmtQuota(entry.quotaAfter));
    const hasUsage = usage?.totalTokens || quota || hasEngineQuota || engines.some(([, entry]) => entry.totalTokens);
    const title = hasUsage || !turns.length
      ? (en ? "Engine Token & Remaining Quota" : "双引擎 Token 消耗与剩余余量")
      : (en ? "Dual-engine collaboration" : "双引擎协同对话");
    const caret = turns.length ? `<span class="td-usage-chat-caret" aria-hidden="true"><svg viewBox="0 0 12 12" data-collapse-caret><path d="M3 1.8 L10 6 L3 10.2 Z" fill="currentColor"/></svg></span>` : "";
    const heading = `<span class="td-usage-chat-heading">
      <span class="td-usage-chat-title">${caret}${title}
        ${usage?.totalTokens ? `<span class="pill ok">${esc(fmtTok(usage.totalTokens))} tok</span>` : ""}
      </span>
      ${rows}
      ${quota && !hasEngineQuota ? `<span class="td-ops-meta">${esc(quota)}</span>` : ""}
      ${!hasUsage ? `<span class="td-ops-meta">${en ? "No usage data yet" : "暂无用量数据"}</span>` : ""}
    </span>`;
    const chatHtml = turns.length ? `<details class="td-section-card td-usage-chat-card" open>
      <summary>${heading}<span class="pill td-usage-chat-toggle">${en ? `${turns.length} ${turns.length === 1 ? "turn" : "turns"}` : `${turns.length} 轮`}</span></summary>
      <div class="td-chat-scroll" tabindex="0">${turns.map(renderTurn).join("")}</div>
    </details>` : usage ? `<div class="td-section-card td-usage-chat-card">${heading}</div>` : "";
    return { ordinarySteps, chatHtml };
  }

  function replaceCard(mainEl, taskId, html) {
    const selector = "details.td-usage-chat-card";
    const previous = mainEl.dataset.opsChatId === taskId ? mainEl.querySelector(selector) : null;
    const previousScroll = previous?.querySelector(".td-chat-scroll");
    const scrollTop = previous?.open ? previousScroll.scrollTop : Number(previousScroll?.dataset.savedScrollTop) || 0;
    mainEl.innerHTML = html;
    mainEl.dataset.opsChatId = taskId;
    const card = mainEl.querySelector(selector);
    if (!card) return;
    const scroll = card.querySelector(".td-chat-scroll");
    scroll.dataset.savedScrollTop = scrollTop;
    if (previous) {
      card.open = window.collapseAnim.isOpen(previous);
      if (card.open) scroll.scrollTop = scrollTop;
    }
    let lastInnerScrollAt = 0;
    scroll.addEventListener("scroll", () => {
      lastInnerScrollAt = performance.now();
      if (card.open) scroll.dataset.savedScrollTop = scroll.scrollTop;
    });
    scroll.addEventListener("wheel", (event) => {
      if (event.ctrlKey || !event.deltaY) return;
      const canScrollDown = scroll.scrollTop + scroll.clientHeight < scroll.scrollHeight - 1.5;
      const canScrollUp = scroll.scrollTop > 1;
      if ((event.deltaY > 0 && canScrollDown) || (event.deltaY < 0 && canScrollUp)) return;
      const outer = scroll.closest(".td-main") || document.scrollingElement;
      if (!outer || outer === scroll || outer.scrollHeight <= outer.clientHeight + 1) return;
      event.preventDefault();
      // Absorb residual momentum ticks right after inner scroll hits the edge.
      if (performance.now() - lastInnerScrollAt < 140) return;
      const rawDy = event.deltaMode === 1
        ? event.deltaY * 32
        : event.deltaMode === 2
          ? Math.sign(event.deltaY) * 120
          : event.deltaY;
      const dy = Math.max(-120, Math.min(120, rawDy));
      smoothScrollBy(outer, dy);
    }, { passive: false });
    card.addEventListener("toggle", () => {
      if (card.open) scroll.scrollTop = Number(scroll.dataset.savedScrollTop);
    });
    for (const button of card.querySelectorAll("[data-copy-path]")) {
      const label = button.textContent;
      const en = button.dataset.copyLang === "en";
      button.addEventListener("click", async () => {
        button.disabled = true;
        try {
          const path = button.dataset.copyPath;
          const api = window.pywebview?.api;
          if (api?.copy_text) {
            const result = await api.copy_text(path);
            if (!result?.ok) throw new Error("Clipboard write failed");
          } else {
            await navigator.clipboard.writeText(path);
          }
          button.textContent = en ? "Copied" : "已复制";
        } catch {
          button.textContent = en ? "Copy failed" : "复制失败";
        }
        window.setTimeout(() => {
          button.textContent = label;
          button.disabled = false;
        }, 1500);
      });
    }
  }

  const _outerScrollAnim = new WeakMap();

  function smoothScrollBy(outer, deltaY) {
    const maxTop = Math.max(0, outer.scrollHeight - outer.clientHeight);
    let anim = _outerScrollAnim.get(outer);
    if (!anim) {
      anim = { target: outer.scrollTop, lastWritten: outer.scrollTop, raf: 0 };
      _outerScrollAnim.set(outer, anim);
    } else if (!anim.raf || Math.abs(outer.scrollTop - anim.lastWritten) > 2) {
      anim.target = outer.scrollTop;
    }
    anim.target = Math.max(0, Math.min(maxTop, anim.target + deltaY));
    if (anim.raf) return;
    const step = () => {
      anim.raf = 0;
      if (Math.abs(outer.scrollTop - anim.lastWritten) > 2) {
        anim.target = outer.scrollTop;
        return;
      }
      const diff = anim.target - outer.scrollTop;
      if (Math.abs(diff) < 0.75) {
        outer.scrollTop = anim.target;
        anim.lastWritten = outer.scrollTop;
        return;
      }
      outer.scrollTop += diff * 0.3;
      anim.lastWritten = outer.scrollTop;
      anim.raf = window.requestAnimationFrame(step);
    };
    anim.lastWritten = outer.scrollTop;
    anim.raf = window.requestAnimationFrame(step);
  }

  window.opsChat = { render, replaceCard, fmtTokDetail, fmtQuota };
})();
