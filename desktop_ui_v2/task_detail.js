(() => {
  "use strict";

  const { countDiffLines, statusLabel, renderDiffStatBar, renderDiffTable } = window.taskDetailDiff;
  const { runningJobIds } = window.taskDetailLive;

  const TD_I18N = {
    "zh-CN": {
      "td.loading": "加载任务详情...",
      "td.defaultTitle": "任务详情",
      "td.reportUpdate": "进度更新",
      "td.notFound": "未找到该任务记录，可能已被清理。",
      "td.refresh": "刷新",
      "td.rollbackTask": "回滚",
      "td.navOverview": "任务概览",
      "td.stepsAndReports": "步骤与进度播报",
      "td.changedFiles": "变更文件",
      "td.noFiles": "暂无文件改动",
      "td.noSteps": "该任务未通过 ctl_todo 上报步骤清单（由连续文件改动自动聚合）。",
      "td.noReports": "暂无进度播报记录。",
      "td.statusRunning": "执行中",
      "td.statusDone": "已完成",
      "td.statusFailed": "含异常",
      "td.undoBadge": "撤销快照",
      "td.stepsTitle": "任务执行步骤",
      "td.reportsTitle": "进度播报时间线",
      "td.opsStepsNav": "执行步骤与日志",
      "td.opsStepCount": "{count} 步",
      "td.opsNoSteps": "暂无执行步骤记录。",
      "td.diffOld": "旧",
      "td.diffBefore": "任务开始前",
      "td.diffNew": "新",
      "td.diffCurrent": "当前磁盘",
      "td.diffEmpty": "当前磁盘文件与任务开始前完全一致，无差异。",
      "td.diffNoText": "无文本差异",
      "td.diffTruncated": "差异内容过长，已截断显示。",
      "td.diffUnified": "单栏",
      "td.diffSplit": "双栏",
      "td.copyPath": "复制文件路径",
      "td.pathCopied": "已复制路径",
      "td.statusModified": "已修改",
      "td.statusNew": "新增",
      "td.statusDeleted": "已删除",
      "td.fileEditing": "编辑中",
      "td.fileEdited": "已修改",
      "td.confirmTitle": "确认回滚任务",
      "td.confirmRestore": "确认将「{title}」涉及的 {count} 个文件回滚到任务开始前的状态？\n\n回滚前会自动生成一份防悔撤销快照。",
      "td.conflictTitle": "检测到外部修改冲突",
      "td.confirmConflict": "以下文件在该任务完成后被外部修改：\n{names}\n\n是否强制覆盖回滚？（仍会自动生成防悔快照）",
      "td.cancel": "取消",
      "td.confirm": "确认回滚",
      "td.confirmForce": "强制覆盖",
      "td.restoreOk": "已回滚 {count} 个文件{undo}",
      "td.restoreUndo": "（已生成防悔快照）",
      "td.restoreFail": "回滚失败",
      "td.refreshed": "任务详情已刷新",
      "td.bridgeNotReady": "桌面桥接未就绪",
      "td.stop": "停止",
      "td.stopping": "停止中…",
      "td.stopRequested": "已请求停止任务",
      "td.stopFail": "停止任务失败",
    },
    en: {
      "td.loading": "Loading task details...",
      "td.defaultTitle": "Task Details",
      "td.reportUpdate": "Update",
      "td.notFound": "Task record not found or already cleared.",
      "td.refresh": "Refresh",
      "td.rollbackTask": "Rollback",
      "td.navOverview": "Task Overview",
      "td.stepsAndReports": "Steps & Reports",
      "td.changedFiles": "Changed Files",
      "td.noFiles": "No file changes",
      "td.noSteps": "No explicit step checklist reported (auto-grouped from consecutive file edits).",
      "td.noReports": "No progress reports recorded.",
      "td.statusRunning": "Running",
      "td.statusDone": "Done",
      "td.statusFailed": "Has errors",
      "td.undoBadge": "Undo",
      "td.stepsTitle": "Execution Steps",
      "td.reportsTitle": "Progress Timeline",
      "td.opsStepsNav": "Steps & Logs",
      "td.opsStepCount": "{count} steps",
      "td.opsNoSteps": "No execution steps recorded.",
      "td.diffOld": "Old",
      "td.diffBefore": "Before Task",
      "td.diffNew": "New",
      "td.diffCurrent": "Current Disk",
      "td.diffEmpty": "Current disk content matches pre-task state with no differences.",
      "td.diffNoText": "No text diff",
      "td.diffTruncated": "Diff output truncated due to size.",
      "td.diffUnified": "Unified",
      "td.diffSplit": "Split",
      "td.copyPath": "Copy file path",
      "td.pathCopied": "Path copied",
      "td.statusModified": "Modified",
      "td.statusNew": "Created",
      "td.statusDeleted": "Deleted",
      "td.fileEditing": "Editing",
      "td.fileEdited": "Edited",
      "td.confirmTitle": "Confirm Task Rollback",
      "td.confirmRestore": "Roll back {count} file(s) from \"{title}\" to their pre-task state?\n\nAn undo snapshot will be saved automatically.",
      "td.conflictTitle": "External Modification Detected",
      "td.confirmConflict": "These files were modified after this task:\n{names}\n\nForce overwrite? (An undo snapshot will still be saved.)",
      "td.cancel": "Cancel",
      "td.confirm": "Rollback",
      "td.confirmForce": "Force Overwrite",
      "td.restoreOk": "Rolled back {count} file(s){undo}",
      "td.restoreUndo": " (undo snapshot saved)",
      "td.restoreFail": "Rollback failed",
      "td.refreshed": "Task details refreshed",
      "td.bridgeNotReady": "Desktop bridge unavailable",
      "td.stop": "Stop",
      "td.stopping": "Stopping…",
      "td.stopRequested": "Stop requested",
      "td.stopFail": "Failed to stop job",
    },
  };

  const state = {
    lang: localStorage.getItem("gb_plus_lang") === "en" ? "en" : "zh-CN",
    diffMode: localStorage.getItem("gb_plus_diff_mode") === "split" ? "split" : "unified",
    taskId: new URLSearchParams(window.location.search).get("taskId") || "",
    card: null,
    diffs: [],
    liveDiffs: new Map(),
    liveDiffLoadingKey: "",
    selectedLivePath: "",
    selectedView: "overview", // "overview", "file:<idx>", or "livefile:<idx>"
  };

  function t(key, vars = {}) {
    const dict = TD_I18N[state.lang] || TD_I18N["zh-CN"];
    let str = dict[key] || TD_I18N["zh-CN"][key] || key;
    for (const [k, v] of Object.entries(vars)) {
      str = str.replaceAll(`{${k}}`, String(v ?? ""));
    }
    return str;
  }

  const { esc, api, toast, fmtFullTime: formatLocalTime, applyTheme, syncSavedTheme } = window.GBUiCommon;
  const dispatch = (op, payload = {}) => window.GBUiCommon.dispatch(op, payload, t("td.bridgeNotReady"));

  function applyLanguage(lang, { render = true } = {}) {
    state.lang = lang === "en" ? "en" : "zh-CN";
    document.documentElement.lang = state.lang;
    document.querySelectorAll("[data-i18n]").forEach((el) => {
      const k = el.getAttribute("data-i18n");
      if (k) el.textContent = t(k);
    });
    if (render) renderAll();
  }

  function shortFileName(p) {
    const s = String(p || "");
    const parts = s.split(/[\\/]/);
    return parts[parts.length - 1] || s;
  }

  function showConfirmModal({ title, body, okLabel, cancelLabel }) {
    return new Promise((resolve) => {
      const backdrop = document.getElementById("td-modal");
      const titleEl = document.getElementById("td-modal-title");
      const bodyEl = document.getElementById("td-modal-body");
      const okBtn = document.getElementById("td-modal-ok");
      const cancelBtn = document.getElementById("td-modal-cancel");
      titleEl.textContent = title || "";
      bodyEl.textContent = body || "";
      okBtn.textContent = okLabel || t("td.confirm");
      cancelBtn.textContent = cancelLabel || t("td.cancel");
      backdrop.classList.remove("hidden");

      const cleanup = (val) => {
        backdrop.classList.add("hidden");
        okBtn.removeEventListener("click", onOk);
        cancelBtn.removeEventListener("click", onCancel);
        backdrop.removeEventListener("click", onBackdrop);
        resolve(val);
      };
      const onOk = () => cleanup(true);
      const onCancel = () => cleanup(false);
      const onBackdrop = (ev) => {
        if (ev.target === backdrop) cleanup(false);
      };
      okBtn.addEventListener("click", onOk);
      cancelBtn.addEventListener("click", onCancel);
      backdrop.addEventListener("click", onBackdrop);
    });
  }

  function renderHeader() {
    const titleEl = document.getElementById("td-title");
    const statusEl = document.getElementById("td-status-pill");
    const metaEl = document.getElementById("td-meta");
    const restoreBtn = document.getElementById("btn-td-restore");

    if (!state.card) {
      titleEl.textContent = t("td.notFound");
      statusEl.style.display = "none";
      metaEl.textContent = "";
      restoreBtn.classList.add("hidden");
      return;
    }

    const c = state.card;
    titleEl.textContent = c.title || c.id;
    titleEl.title = c.title || c.id;
    document.title = `${c.title || t("td.defaultTitle")} · ${window.gbLabels.APP_NAME}`;

    const isActive = Boolean(c.isActive) || c.status === "in_progress" || runningJobIds(c).length > 0;
    const isFailed = c.status === "failed" || Boolean(c.hasError);
    const isUndo = c.kind === "undo";
    statusEl.style.display = "inline-flex";
    statusEl.className = "pill " + (isActive ? "warn td-status-running" : isFailed ? "danger" : "ok");
    if (isActive) {
      const spinSvg = '<svg class="td-status-spin" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="M13.5 8a5.5 5.5 0 1 1-1.3-3.55"/><path d="M13.5 2.5v2.7h-2.7"/></svg>';
      statusEl.innerHTML = `${spinSvg}<span>${esc(t("td.statusRunning"))}</span>`;
    } else {
      statusEl.textContent = isUndo
        ? t("td.undoBadge")
        : isFailed
          ? t("td.statusFailed")
          : t("td.statusDone");
    }

    const metaParts = [];
    if (c.chatTitle) metaParts.push(`<span title="${esc(c.chatId ? `Chat ${c.chatId}` : c.chatTitle)}">💬 ${esc(c.chatTitle)}</span>`);
    const totalDurationText = (() => {
      const steps = Array.isArray(c.steps) ? c.steps : [];
      let minMs = Infinity;
      let maxMs = -Infinity;
      let count = 0;
      const track = (raw) => {
        const ms = Date.parse(raw || "");
        if (!Number.isFinite(ms)) return;
        if (ms < minMs) minMs = ms;
        if (ms > maxMs) maxMs = ms;
        count += 1;
      };
      for (const s of steps) {
        track(s.createdAt || s.startedAt);
        track(s.finishedAt);
      }
      if (count < 2) {
        track(c.createdAt);
        track(c.updatedAt);
      }
      if (isActive && Number.isFinite(minMs)) {
        const nowMs = Date.now();
        if (nowMs > maxMs) {
          maxMs = nowMs;
          count = Math.max(count, 2);
        }
      }
      if (count < 2 || maxMs <= minMs) return "";
      const sec = Math.max(0, Math.round((maxMs - minMs) / 1000));
      if (sec <= 0) return "";
      const en = state.lang === "en";
      if (sec < 60) return en ? `Total ${sec}s` : `总耗时 ${sec}秒`;
      const m = Math.floor(sec / 60);
      const r = sec % 60;
      if (m < 60) return en ? `Total ${m}m${r ? ` ${r}s` : ""}` : `总耗时 ${m}分${r ? `${r}秒` : ""}`;
      const h = Math.floor(m / 60);
      const rm = m % 60;
      return en ? `Total ${h}h${rm ? ` ${rm}m` : ""}` : `总耗时 ${h}小时${rm ? `${rm}分` : ""}`;
    })();
    if (totalDurationText) metaParts.push(`<span>⏱ ${esc(totalDurationText)}</span>`);
    const meta = metaParts.join("<span>·</span>");
    if (metaEl.innerHTML !== meta) metaEl.innerHTML = meta;

    const usageEl = document.getElementById("td-header-usage");
    if (usageEl) {
      const byEngine = c.usageSummary?.byEngine || {};
      const entries = Object.entries(byEngine).filter(([, entry]) => entry);
      if (!entries.length) {
        usageEl.innerHTML = "";
        usageEl.classList.add("hidden");
      } else {
        usageEl.classList.remove("hidden");
        const en = state.lang === "en";
        const { fmtTokDetail, fmtQuota } = window.opsChat;
        const iconFor = (key) => {
          if (key === "agy") return `<span class="td-hu-icon-wrap"><img class="td-hu-icon" src="icons/avatar-agy.png" alt="AGY" /></span>`;
          if (key === "codex") return `<span class="td-hu-icon-wrap"><img class="td-hu-icon" src="icons/avatar-gpt.png" alt="Codex" /></span>`;
          if (key === "gemini_web") return `<span class="td-hu-icon-wrap"><img class="td-hu-icon" src="icons/avatar-gemini.png" alt="Gemini Web 1" /><span class="td-hu-badge">1</span></span>`;
          if (key === "gemini_web_2") return `<span class="td-hu-icon-wrap"><img class="td-hu-icon" src="icons/avatar-gemini.png" alt="Gemini Web 2" /><span class="td-hu-badge">2</span></span>`;
          if (key === "copilot_web") return `<span class="td-hu-icon-wrap"><img class="td-hu-icon" src="icons/avatar-copilot.png" alt="Copilot Web" /></span>`;
          return `<span class="td-hu-val">${esc(key.toUpperCase())}</span>`;
        };
        const fmtTokShort = (n) => {
          const num = Number(n || 0);
          if (!num) return "";
          if (num >= 1000000) return `${(num / 1000000).toFixed(1)}M`;
          if (num >= 1000) return `${(num / 1000).toFixed(1)}k`;
          return String(num);
        };
        const webPills = [];
        const mainPills = [];
        for (const [key, entry] of entries) {
          const isWeb = key === "gemini_web" || key === "gemini_web_2" || key === "copilot_web";
          const engTitle = window.gbLabels?.ENGINE_META?.[key]?.shortName || key.toUpperCase();
          const models = (entry.models || []).map((m) => window.formatModelLabel({ model: m, lang: state.lang })).filter(Boolean).join("/");
          const tokDetail = fmtTokDetail(entry);
          const quotaStr = fmtQuota(entry.quotaAfter);
          const tip = [models ? `${engTitle} (${models})` : engTitle, tokDetail, quotaStr].filter(Boolean).join(" · ");
          const parts = [];
          if (isWeb) {
            const runs = Number(entry.runs || 0);
            if (runs > 0) parts.push(`<span class="td-hu-val">${esc(en ? `${runs} ${runs === 1 ? "run" : "runs"}` : `${runs} 轮`)}</span>`);
          } else {
            if (entry.totalTokens) parts.push(`<span class="td-hu-val">${esc(fmtTokShort(entry.totalTokens))} tok</span>`);
            if (typeof entry.cacheHitPct === "number") parts.push(`<span class="td-hu-muted">${esc(en ? `Hit ${entry.cacheHitPct}%` : `命中 ${entry.cacheHitPct}%`)}</span>`);
          }
          if (quotaStr) parts.push(`<span class="td-hu-quota">${esc(quotaStr)}</span>`);
          if (!parts.length) continue;
          const pillHtml = `<div class="td-hu-row" title="${esc(tip)}">${iconFor(key)}${parts.join(`<span class="td-hu-sep">·</span>`)}</div>`;
          if (isWeb) webPills.push(pillHtml);
          else mainPills.push(pillHtml);
        }
        let rowsHtml = "";
        if (mainPills.length && webPills.length) {
          rowsHtml = mainPills.slice(0, -1).join("")
            + `<div class="td-hu-line">${webPills.join("")}${mainPills[mainPills.length - 1]}</div>`;
        } else if (webPills.length) {
          rowsHtml = `<div class="td-hu-line">${webPills.join("")}</div>`;
        } else {
          rowsHtml = mainPills.join("");
        }
        if (!rowsHtml) {
          usageEl.innerHTML = "";
          usageEl.classList.add("hidden");
        } else if (usageEl.innerHTML !== rowsHtml) {
          usageEl.innerHTML = rowsHtml;
        }
      }
    }

    if (c.canRollback && c.checkpointIds && c.checkpointIds.length) {
      restoreBtn.classList.remove("hidden");
    } else {
      restoreBtn.classList.add("hidden");
    }
  }

  let sidebarFilesSig = null;
  let diffViewSig = null;

  function resetRenderSignatures() {
    sidebarFilesSig = null;
    diffViewSig = null;
  }

  function fileSignature(entry) {
    const diff = entry.diff || "";
    let hash = 2166136261;
    for (let i = 0; i < diff.length; i++) {
      hash = Math.imul(hash ^ diff.charCodeAt(i), 16777619);
    }
    return [entry.path, entry.name, entry.status, diff.length, hash];
  }

  const normFilePath = (p) => String(p || "").replace(/\\/g, "/").replace(/^\.\//, "").toLowerCase();
  const sameFilePath = (a, b) => {
    const na = normFilePath(a);
    const nb = normFilePath(b);
    return Boolean(na && nb) && (na === nb || na.endsWith("/" + nb) || nb.endsWith("/" + na));
  };

  function collectLiveChangedFiles(card) {
    const byPath = new Map();
    for (const step of card?.steps || []) {
      const status = step.jobStatus || step.jobRef?.status || "";
      const active = status === "running" || state.diffsLoading;
      if (!active) continue;
      const jid = step.jobId || step.jobRef?.jobId || "";
      const lists = [step.jobRef?.liveChangedFiles, step.liveChangedFiles];
      for (const list of lists) {
        if (!Array.isArray(list)) continue;
        for (const item of list) {
          const path = typeof item === "string" ? item.trim() : String(item?.path || "").trim();
          if (!path) continue;
          const st = typeof item === "object" && item?.state === "editing" ? "editing" : "edited";
          const added = typeof item === "object" && Number.isFinite(item?.added) ? item.added : undefined;
          const removed = typeof item === "object" && Number.isFinite(item?.removed) ? item.removed : undefined;
          const rev = typeof item === "object" && Number.isFinite(item?.rev) ? item.rev : undefined;
          const prev = byPath.get(path);
          const next = {
            path, state: st, jobId: jid || prev?.jobId || "",
            running: Boolean(prev?.running || status === "running"),
            added: added !== undefined ? added : prev?.added,
            removed: removed !== undefined ? removed : prev?.removed,
            rev: rev !== undefined ? rev : prev?.rev,
          };
          byPath.set(path, !prev || st === "editing" || prev.state !== "editing"
            ? next
            : { ...prev, jobId: next.jobId, running: next.running, added: next.added, removed: next.removed, rev: next.rev });
        }
      }
    }
    return [...byPath.values()];
  }

  function buildSidebarFiles({ computeCounts = false, liveFiles = null } = {}) {
    const liveList = Array.isArray(liveFiles) ? liveFiles : collectLiveChangedFiles(state.card);
    const entries = [];
    const matchedDiffIdx = new Set();
    liveList.forEach((liveItem, liveIdx) => {
      const diffIdx = state.diffs.findIndex((d, i) => !matchedDiffIdx.has(i) && sameFilePath(d.path || d.name, liveItem.path));
      const fallbackDiff = diffIdx >= 0 ? state.diffs[diffIdx] : null;
      if (!liveItem.running && fallbackDiff) return;
      if (diffIdx >= 0) matchedDiffIdx.add(diffIdx);
      const hasLiveStats = Number.isFinite(liveItem.added) || Number.isFinite(liveItem.removed);
      const fallbackCounts = computeCounts && !hasLiveStats && fallbackDiff
        ? countDiffLines(fallbackDiff.diff)
        : { added: 0, removed: 0 };
      entries.push({
        kind: "live",
        key: `livefile:${liveIdx}`,
        liveItem,
        path: liveItem.path,
        name: shortFileName(liveItem.path),
        added: hasLiveStats ? (Number(liveItem.added) || 0) : fallbackCounts.added,
        removed: hasLiveStats ? (Number(liveItem.removed) || 0) : fallbackCounts.removed,
      });
    });
    state.diffs.forEach((diffEntry, diffIdx) => {
      if (matchedDiffIdx.has(diffIdx)) return;
      const { added, removed } = computeCounts ? countDiffLines(diffEntry.diff) : { added: 0, removed: 0 };
      entries.push({
        kind: "diff",
        key: `file:${diffIdx}`,
        diffEntry,
        path: diffEntry.path || diffEntry.name || "",
        name: diffEntry.name || shortFileName(diffEntry.path),
        added,
        removed,
      });
    });
    return entries;
  }

  function updateTotalDiffEl(el, added, removed) {
    if (!el) return;
    el.innerHTML = added || removed
      ? `${added ? `<span class="td-stat-add">+${added}</span>` : ""}${removed ? `<span class="td-stat-del">-${removed}</span>` : ""}`
      : "";
    el.classList.toggle("hidden", !(added || removed));
  }

  function renderSidebar() {
    const ovBtn = document.getElementById("nav-overview");
    const ovSub = document.getElementById("nav-overview-sub");
    const ovTime = document.getElementById("nav-overview-time");
    const countEl = document.getElementById("td-files-count");
    const totalDiffEl = document.getElementById("td-files-diff-total");
    const listEl = document.getElementById("td-file-list");

    ovBtn.classList.toggle("active", state.selectedView === "overview");
    const ovName = ovBtn.querySelector(".td-nav-name");
    if (state.card && state.card.kind === "ops") {
      if (ovName) ovName.textContent = t("td.opsStepsNav");
      ovSub.textContent = t("td.opsStepCount", { count: window.opsChat.displayStepCount(state.card.steps || []) });
    } else if (state.card) {
      if (ovName) ovName.textContent = t("td.stepsAndReports");
      const st = state.card.stats || { completed: 0, total: 0 };
      const rCount = (state.card.reports || []).length;
      ovSub.textContent = `${st.completed}/${st.total} · ${rCount}`;
    } else {
      ovSub.textContent = "";
    }
    if (ovTime) {
      const ts = state.card ? formatLocalTime(state.card.updatedAt || state.card.createdAt || "") : "";
      ovTime.textContent = ts;
      ovTime.classList.toggle("hidden", !ts);
    }

    const liveFiles = collectLiveChangedFiles(state.card);
    const sig = JSON.stringify([
      state.lang, state.diffsLoading, state.selectedView, state.card?.fileCount,
      state.diffs.map(fileSignature),
      liveFiles.map((item) => [item.path, item.state, item.running ? 1 : 0, item.added ?? "", item.removed ?? "", item.rev || 0]),
    ]);
    if (sidebarFilesSig === sig) return;
    sidebarFilesSig = sig;
    const entries = buildSidebarFiles({ computeCounts: true, liveFiles });
    countEl.textContent = String(entries.length || (state.diffsLoading ? (state.card?.fileCount || 0) : 0));
    if (!entries.length) {
      updateTotalDiffEl(totalDiffEl, 0, 0);
      listEl.innerHTML = `<div class="td-side-empty">${esc(state.diffsLoading ? t("td.loading") : t("td.noFiles"))}</div>`;
      return;
    }

    const spinSvg = '<svg class="td-spin-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M13.5 8a5.5 5.5 0 1 1-1.4-3.65"/><path d="M13.5 2.5v2.7h-2.7"/></svg>';
    const pencilSvg = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M11.6 2.4a1.6 1.6 0 0 1 2.2 2.2L5.5 12.9l-3 .8.8-3 8.3-8.3Z"/></svg>';
    let totalAdded = 0;
    let totalRemoved = 0;
    for (const entry of entries) {
      totalAdded += entry.added;
      totalRemoved += entry.removed;
    }
    updateTotalDiffEl(totalDiffEl, totalAdded, totalRemoved);

    listEl.innerHTML = entries
      .map((entry) => {
        const active = state.selectedView === entry.key;
        const statsHtml = entry.added || entry.removed
          ? `<span class="td-diff-stats">${entry.added ? `<span class="td-stat-add">+${entry.added}</span>` : ""}${entry.removed ? `<span class="td-stat-del">-${entry.removed}</span>` : ""}</span>`
          : "";
        if (entry.kind === "live") {
          const isEditing = entry.liveItem.state === "editing";
          return `
            <button type="button" class="td-nav-item td-file-live${active ? " active" : ""}" data-view="${entry.key}" title="${esc(entry.path)}">
              <div class="td-nav-main">
                <span class="td-nav-name td-nav-name-with-icon">
                  <span class="td-file-prefix-icon ${isEditing ? "is-editing" : "is-edited"}" title="${esc(t(isEditing ? "td.fileEditing" : "td.fileEdited"))}">${isEditing ? spinSvg : pencilSvg}</span>
                  <span class="td-nav-name-text">${esc(entry.name)}</span>
                </span>
              </div>
              ${statsHtml}
            </button>
          `;
        }
        const stNorm = String(entry.diffEntry.status || "").toLowerCase();
        const isAdded = stNorm === "created" || stNorm === "new" || stNorm === "added";
        const isDeleted = stNorm === "deleted" || stNorm === "removed";
        const statusCls = isAdded ? " td-file-added" : isDeleted ? " td-file-deleted" : "";
        const prefix = isAdded ? "+ " : isDeleted ? "- " : "";
        return `
          <button type="button" class="td-nav-item${active ? " active" : ""}${statusCls}" data-view="${entry.key}" title="${esc(entry.path || entry.name)}">
            <div class="td-nav-main">
              <span class="td-nav-name">${esc(prefix + entry.name)}</span>
            </div>
            <span class="td-diff-stats">
              ${entry.added ? `<span class="td-stat-add">+${entry.added}</span>` : ""}
              ${entry.removed ? `<span class="td-stat-del">-${entry.removed}</span>` : ""}
            </span>
          </button>
        `;
      })
      .join("");
  }

  let liveDiffReqSeq = 0;

  const liveItemSig = (item) => `${item?.state || ""}:${Number(item?.added) || 0}:${Number(item?.removed) || 0}:${Number(item?.rev) || 0}`;

  async function fetchLiveFileDiff(liveItem, { force = false } = {}) {
    if (!liveItem?.jobId || !liveItem?.path) return;
    const key = `${liveItem.jobId}:${liveItem.path}`, sig = liveItemSig(liveItem);
    const prev = state.liveDiffs.get(key);
    if (!force && ((prev && prev._liveSig === sig) || state.liveDiffLoadingKey === key)) return;
    state.liveDiffLoadingKey = key;
    const seq = ++liveDiffReqSeq;
    const matchedDiff = state.diffs.find((d) => sameFilePath(d.path || d.name, liveItem.path));
    const fallback = matchedDiff
      ? { ...matchedDiff, _liveSig: sig }
      : { path: liveItem.path, status: "modified", diff: "", truncated: false, _liveSig: sig };
    try {
      const res = await dispatch("ops.live.file_diff", { jobId: liveItem.jobId, path: liveItem.path });
      if (seq !== liveDiffReqSeq) return;
      const hasLiveDiff = Boolean(res.ok && res.data && (res.data.diff || !matchedDiff));
      state.liveDiffs.set(key, hasLiveDiff ? { ...res.data, _liveSig: sig } : fallback);
    } catch {
      if (seq !== liveDiffReqSeq) return;
      state.liveDiffs.set(key, fallback);
    }
    state.liveDiffLoadingKey = "";
    if (state.selectedView.startsWith("livefile:")) renderMain();
  }

  function renderDiffView(mainEl, entry) {
    const sig = [
      state.lang, state.diffMode, state.selectedView, entry.path, entry.name, entry.status, entry.diff,
      Boolean(entry.truncated),
    ];
    if (diffViewSig && sig.every((value, i) => value === diffViewSig[i])) return;
    const { added, removed } = countDiffLines(entry.diff);
    const filePath = entry.path || entry.name || "";
    const isSplit = state.diffMode === "split";
    const copySvg = '<svg width="14" height="14" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M0 6.75C0 5.784.784 5 1.75 5h1.5a.75.75 0 0 1 0 1.5h-1.5a.25.25 0 0 0-.25.25v7.5c0 .138.112.25.25.25h7.5a.25.25 0 0 0 .25-.25v-1.5a.75.75 0 0 1 1.5 0v1.5A1.75 1.75 0 0 1 9.25 16h-7.5A1.75 1.75 0 0 1 0 14.25Z"></path><path d="M5 1.75C5 .784 5.784 0 6.75 0h7.5C15.216 0 16 .784 16 1.75v7.5A1.75 1.75 0 0 1 14.25 11h-7.5A1.75 1.75 0 0 1 5 9.25Zm1.75-.25a.25.25 0 0 0-.25.25v7.5c0 .138.112.25.25.25h7.5a.25.25 0 0 0 .25-.25v-7.5a.25.25 0 0 0-.25-.25Z"></path></svg>';
    mainEl.innerHTML = `<div class="td-diff-head">
      <div class="td-diff-head-left">
        <div class="td-diff-path">${esc(filePath)}</div>
        ${filePath ? `<button class="td-diff-copy" type="button" data-copy-path="${esc(filePath)}" title="${esc(t("td.copyPath"))}" aria-label="${esc(t("td.copyPath"))}">${copySvg}</button>` : ""}
      </div>
      <div class="td-diff-head-right">
        <span class="pill">${esc(statusLabel(entry.status, t))}</span>
        <span class="td-diff-stats"><span class="td-stat-add">+${added}</span><span class="td-stat-del">-${removed}</span>${renderDiffStatBar(added, removed)}</span>
        <div class="td-diff-mode-group" role="group">
          <button class="td-diff-mode-btn${!isSplit ? " is-active" : ""}" type="button" data-diff-mode="unified">${esc(t("td.diffUnified"))}</button>
          <button class="td-diff-mode-btn${isSplit ? " is-active" : ""}" type="button" data-diff-mode="split">${esc(t("td.diffSplit"))}</button>
        </div>
      </div>
    </div><div class="td-diff-wrap">${renderDiffTable(entry, { t, esc, mode: state.diffMode })}</div>`;
    diffViewSig = sig;
  }

  function mapLiveSelectionToDiffs() {
    if (!state.selectedView.startsWith("livefile:")) return;
    const liveFiles = collectLiveChangedFiles(state.card);
    const keepLive = (item) => Boolean(item && (item.running || !state.diffs.some((d) => sameFilePath(d.path || d.name, item.path))));
    let target = state.selectedLivePath;
    if (target) {
      const nextLiveIdx = liveFiles.findIndex((item) => sameFilePath(item.path, target));
      if (nextLiveIdx >= 0 && keepLive(liveFiles[nextLiveIdx])) {
        state.selectedView = `livefile:${nextLiveIdx}`;
        return;
      }
    } else {
      const curIdx = parseInt(state.selectedView.slice(9), 10);
      const curItem = liveFiles[curIdx];
      if (keepLive(curItem)) return;
      target = curItem?.path || "";
    }
    if (!state.diffs.length) {
      state.selectedView = "overview";
      state.selectedLivePath = "";
      return;
    }
    const idx = target ? state.diffs.findIndex((d) => sameFilePath(d.path || d.name, target)) : -1;
    state.selectedView = idx >= 0 ? `file:${idx}` : "overview";
    state.selectedLivePath = "";
  }

  function renderMain() {
    const mainEl = document.getElementById("td-main");
    const fileIndex = state.selectedView.startsWith("file:") ? parseInt(state.selectedView.slice(5), 10) : -1;
    const isDiffView = Boolean(state.diffs[fileIndex]) || state.selectedView.startsWith("livefile:");
    const chatTaskId = state.card?.kind === "ops" && !isDiffView ? state.taskId : null;
    if (window.opsChat.deferRefresh(mainEl, chatTaskId, renderMain)) return;
    if (!state.card) {
      diffViewSig = null;
      mainEl.innerHTML = `<div class="td-empty">${esc(t("td.notFound"))}</div>`;
      return;
    }
    if (state.selectedView.startsWith("livefile:")) {
      const liveItem = collectLiveChangedFiles(state.card)[parseInt(state.selectedView.slice(9), 10)];
      if (!liveItem) {
        state.selectedView = "overview";
      } else {
        const key = `${liveItem.jobId}:${liveItem.path}`, cached = state.liveDiffs.get(key);
        if (cached) {
          renderDiffView(mainEl, cached);
          if (cached._liveSig !== liveItemSig(liveItem) && state.liveDiffLoadingKey !== key) fetchLiveFileDiff(liveItem, { force: true });
          return;
        }
        diffViewSig = null;
        mainEl.innerHTML = `<div class="td-empty">${esc(t("td.loading"))}</div>`;
        fetchLiveFileDiff(liveItem);
        return;
      }
    }
    if (state.selectedView.startsWith("file:")) {
      const entry = state.diffs[parseInt(state.selectedView.slice(5), 10)];
      if (!entry) state.selectedView = "overview";
      else { renderDiffView(mainEl, entry); return; }
    }

    // Overview: ops execution steps OR timeline steps + reports
    diffViewSig = null;
    const c = state.card;
    if (c.kind === "ops") {
      const { fmtTokDetail, fmtQuota, formatStepMeta, stepContent, render, replaceCard } = window.opsChat;
      const steps = c.steps || [];
      const { entriesHtml, isUnifiedStream } = render(steps, {
        usage: c.usageSummary,
        diffs: state.diffs,
        unifiedStream: true,
        compactFilePills: true,
        omitProject: true,
        lang: state.lang, esc, formatTime: formatLocalTime,
        formatAction: (action) => window.gbLabels.formatActionLabel(action, state.lang),
        formatStatus: (status) => window.gbLabels.formatStepStatus(status, state.lang),
        renderStep(st, idx) {
          const isErr = /err|fail|deny|denied|cancel|expired|interrupted|timed_out|timeout/i.test(st.status || "");
          const icon = st.running ? "🔄" : isErr ? "⚠️" : "✅";
          const pillCls = st.running ? "info" : isErr ? "warn" : "ok";
          const tokStr = st.tokenUsage ? fmtTokDetail(st.tokenUsage) : "";
          const qStr = st.quotaAfter ? fmtQuota(st.quotaAfter) : "";
          return `
            <div class="td-ops-step"${window.opsChat?.stepRawAttrs ? window.opsChat.stepRawAttrs(st, esc) : ""}>
              <div class="td-ops-head">
                <div class="td-ops-head-left">
                  <span class="td-ops-idx">#${idx + 1}</span>
                  <span>${icon}</span>
                  <strong title="${esc(st.action || "")}">${esc(window.gbLabels.formatActionLabel(st.action, state.lang))}</strong>
                  <span class="td-ops-meta td-ops-inline-time">${formatStepMeta(st, { esc, formatTime: formatLocalTime, omitProject: true }, [tokStr, qStr])}</span>
                </div>
                <span class="pill ${pillCls}">${esc(window.gbLabels.formatStepStatus(st.status, state.lang))}</span>
              </div>
              ${stepContent(st, esc, state.lang)}
            </div>
          `;
        },
      });
      mainEl.classList.toggle("td-main-stream", Boolean(isUnifiedStream));
      const bodyHtml = entriesHtml
        ? (isUnifiedStream
          ? `<div class="td-unified-stream">${entriesHtml}</div>`
          : `<div class="td-ops-list">${entriesHtml}</div>`)
        : `<div class="muted" style="font-size:12.5px;">${esc(t("td.opsNoSteps"))}</div>`;

      replaceCard(mainEl, state.taskId, bodyHtml, { skipUnchanged: true });
      return;
    }
    mainEl.classList.remove("td-main-stream");

    const todos = c.todos || [];
    const reports = c.reports || [];
    const stats = c.stats || { total: 0, completed: 0, percent: 0 };
    const iconMap = { completed: "✅", in_progress: "🔄", pending: "⬜" };

    const stepsHtml = todos.length
      ? `
        <div class="progress-track"><div class="progress-fill" style="width:${stats.percent || 0}%"></div></div>
        <div class="td-step-list">
          ${todos
            .map(
              (item) => `
            <div class="td-step-item status-${esc(item.status || "pending")}">
              <span>${iconMap[item.status] || "⬜"}</span>
              <span>${esc(item.content || "")}</span>
            </div>`
            )
            .join("")}
        </div>
      `
      : `<div class="muted" style="font-size:12.5px;">${esc(t("td.noSteps"))}</div>`;

    const reportsHtml = reports.length
      ? `<div class="td-report-list">
          ${reports
            .map(
              (r) => `
            <div class="td-report-item">
              <div class="td-report-head">
                <strong>${esc(r.phase || t("td.reportUpdate"))}</strong>
                <span class="muted" style="font-size:11px;">${esc(formatLocalTime(r.createdAt || ""))}</span>
              </div>
              <div>${esc(r.message || "")}</div>
            </div>`
            )
            .join("")}
        </div>`
      : `<div class="muted" style="font-size:12.5px;">${esc(t("td.noReports"))}</div>`;

    mainEl.innerHTML = `
      <div class="td-overview-grid">
        <div class="td-section-card">
          <div class="td-section-title">
            <span>${esc(t("td.stepsTitle"))}</span>
            ${stats.total ? `<span class="pill">${stats.completed}/${stats.total} (${stats.percent}%)</span>` : ""}
          </div>
          ${stepsHtml}
        </div>
        <div class="td-section-card">
          <div class="td-section-title">
            <span>${esc(t("td.reportsTitle"))}</span>
            <span class="pill">${reports.length}</span>
          </div>
          ${reportsHtml}
        </div>
      </div>
    `;
  }

  function renderAll() {
    renderHeader();
    renderSidebar();
    renderMain();
  }

  function mergeSummaryFields(target, source) {
    const groups = [
      ["promptUiSummary", "promptUiSummaryModel", "promptUiSummaryStatus"],
      ["takeUiSummary", "takeUiSummaryModel", "takeUiSummaryStatus"],
      ["uiSummary", "uiSummaryModel", "uiSummaryStatus"],
    ];
    for (const [textKey, modelKey, statusKey] of groups) {
      const nextText = String(source[textKey] || "").trim();
      const nextStatus = String(source[statusKey] || "").trim();
      const curText = String(target[textKey] || "").trim();
      const curStatus = String(target[statusKey] || "").trim();
      const terminal = nextStatus === "ready" || nextStatus === "skipped_short" || nextStatus === "failed";
      if (nextText) {
        target[textKey] = source[textKey];
        if (source[modelKey]) target[modelKey] = source[modelKey];
        if (nextStatus) target[statusKey] = nextStatus;
      } else if (terminal && !curText && (!curStatus || curStatus === "pending")) {
        target[statusKey] = nextStatus;
        if (source[modelKey]) target[modelKey] = source[modelKey];
      }
    }
  }

  function mergeLiveFields(target, fields, job) {
    const next = { ...target, ...fields };
    mergeSummaryFields(next, job);
    let changed = false;
    for (const key of Object.keys(next)) {
      const value = next[key];
      if (target[key] === value) continue;
      if (value && typeof value === "object" && JSON.stringify(target[key]) === JSON.stringify(value)) continue;
      target[key] = value;
      changed = true;
    }
    return changed;
  }

  function applyLive(jobs) {
    if (!jobs.length) return;
    let changed = false;
    const byId = new Map(jobs.map((job) => [job.jobId, job]));
    for (const step of state.card?.steps || []) {
      const job = byId.get(step.jobId || step.jobRef?.jobId);
      if (!job) continue;
      const {
        status,
        summaryPreview,
        promptUiSummary,
        promptUiSummaryModel,
        promptUiSummaryStatus,
        takeUiSummary,
        takeUiSummaryModel,
        takeUiSummaryStatus,
        uiSummary,
        uiSummaryModel,
        uiSummaryStatus,
        ...fields
      } = job;
      if (step.jobRef) {
        if (mergeLiveFields(step.jobRef, { ...fields, status, summaryPreview }, job)) changed = true;
      }
      if (step.jobId) {
        if (mergeLiveFields(step, {
          ...fields,
          jobStatus: status,
          responsePreview: (status === "running" && job.liveText) || summaryPreview,
        }, job)) changed = true;
      }
    }
    if (!changed) return;
    renderHeader();
    renderSidebar();
    if (state.selectedView === "overview" || state.selectedView.startsWith("livefile:")) renderMain();
  }

  function renderLoadingSkeleton() {
    resetRenderSignatures();
    const titleEl = document.getElementById("td-title");
    const statusEl = document.getElementById("td-status-pill");
    const metaEl = document.getElementById("td-meta");
    const usageEl = document.getElementById("td-header-usage");
    const restoreBtn = document.getElementById("btn-td-restore");
    const ovSub = document.getElementById("nav-overview-sub");
    const ovTime = document.getElementById("nav-overview-time");
    const countEl = document.getElementById("td-files-count");
    const totalDiffEl = document.getElementById("td-files-diff-total");
    const listEl = document.getElementById("td-file-list");
    const mainEl = document.getElementById("td-main");
    if (titleEl) titleEl.textContent = t("td.loading");
    if (statusEl) statusEl.style.display = "none";
    if (metaEl) metaEl.innerHTML = "";
    if (usageEl) { usageEl.innerHTML = ""; usageEl.classList.add("hidden"); }
    if (restoreBtn) restoreBtn.classList.add("hidden");
    if (ovSub) ovSub.textContent = "";
    if (ovTime) { ovTime.textContent = ""; ovTime.classList.add("hidden"); }
    if (countEl) countEl.textContent = "0";
    if (totalDiffEl) { totalDiffEl.innerHTML = ""; totalDiffEl.classList.add("hidden"); }
    if (listEl) listEl.innerHTML = "";
    if (mainEl) {
      mainEl.classList.remove("td-main-stream");
      delete mainEl.dataset.opsChatId;
      mainEl.innerHTML = `<div class="td-empty">${esc(t("td.loading"))}</div>`;
      mainEl.scrollTop = 0;
    }
  }

  let diffReqSeq = 0;
  let windowActionSeq = 0;

  function prepareTaskSwitch(taskId) {
    resetRenderSignatures();
    diffReqSeq++;
    liveDiffReqSeq++;
    state.taskId = taskId || "";
    state.card = null;
    state.diffs = [];
    state.liveDiffs.clear();
    state.liveDiffLoadingKey = "";
    state.selectedLivePath = "";
    state.diffsLoading = false;
    state.selectedView = "overview";
    renderLoadingSkeleton();
  }

  async function loadFull(taskId, { keepSelection, isCurrent }) {
    if (!isCurrent()) return;
    if (taskId && taskId !== state.taskId) {
      prepareTaskSwitch(taskId);
    }
    const mainEl = document.getElementById("td-main");
    if (String(taskId || "").startsWith("ops_")) {
      const previous = keepSelection ? state.card : null;
      const jobIds = [...new Set((previous?.steps || [])
        .map((step) => step.jobId || step.jobRef?.jobId).filter(Boolean))];
      const deferDiffs = !keepSelection;
      const opsRes = await dispatch("ops.detail", {
        groupId: taskId, lang: state.lang, chatId: previous?.chatId, turnId: previous?.turnId, jobIds,
        includeDiffs: !deferDiffs,
      });
      if (!isCurrent()) return;

      const selectedDiff = keepSelection && state.selectedView.startsWith("file:")
        ? state.diffs[parseInt(state.selectedView.slice(5), 10)]
        : null;
      state.card = (opsRes.ok && opsRes.data && opsRes.data.card) || null;
      const cpIds = state.card?.checkpointIds || [];
      const needAsyncDiffs = deferDiffs && cpIds.length > 0;
      diffReqSeq++;
      const myDiffSeq = diffReqSeq;
      state.diffs = needAsyncDiffs ? [] : ((opsRes.ok && opsRes.data && opsRes.data.diffs) || []);
      state.diffsLoading = needAsyncDiffs;
      state.taskId = state.card?.id || taskId;
      if (state.taskId !== taskId && mainEl.dataset.opsChatId === taskId) {
        mainEl.dataset.opsChatId = state.taskId;
      }
      if (!keepSelection) {
        state.selectedView = "overview";
      } else if (state.selectedView.startsWith("livefile:")) {
        mapLiveSelectionToDiffs();
      } else if (state.selectedView.startsWith("file:")) {
        const liveFiles = collectLiveChangedFiles(state.card);
        const liveIdx = selectedDiff
          ? liveFiles.findIndex((item) => sameFilePath(item.path, selectedDiff.path || selectedDiff.name))
          : -1;
        if (liveIdx >= 0 && liveFiles[liveIdx].running) {
          state.selectedView = `livefile:${liveIdx}`;
          state.selectedLivePath = liveFiles[liveIdx].path;
        } else {
          const idx = selectedDiff ? state.diffs.findIndex((entry) =>
            (entry.path || entry.name) === (selectedDiff.path || selectedDiff.name)) : -1;
          state.selectedView = idx < 0 ? "overview" : `file:${idx}`;
        }
      }
      const fileScroll = keepSelection && state.selectedView.startsWith("file:") ? mainEl.scrollTop : undefined;
      renderAll();
      if (fileScroll !== undefined) mainEl.scrollTop = fileScroll;
      if (needAsyncDiffs) {
        const targetCardId = state.taskId;
        dispatch("timeline.diff", { checkpointIds: cpIds }).then((diffRes) => {
          if (myDiffSeq !== diffReqSeq || !isCurrent() || state.taskId !== targetCardId) return;
          state.diffsLoading = false;
          state.diffs = (diffRes.ok && diffRes.data && diffRes.data.diffs) || [];
          mapLiveSelectionToDiffs();
          renderSidebar();
          if (state.selectedView.startsWith("file:") || state.selectedView === "overview") {
            const prevTop = mainEl.scrollTop;
            renderMain();
            if (state.selectedView === "overview") mainEl.scrollTop = prevTop;
          }
        }).catch(() => {
          if (myDiffSeq !== diffReqSeq || !isCurrent() || state.taskId !== targetCardId) return;
          state.diffsLoading = false;
          renderSidebar();
        });
      }
      return;
    }

    const tlRes = await dispatch("timeline.get", taskId ? { taskId } : { limit: 60 });
    if (!isCurrent()) return;
    const items = (tlRes.ok && tlRes.data && tlRes.data.items) || [];
    const found = (taskId ? items.find((c) => c.id === taskId) : items[0]) || null;
    let diffs = [];
    if (found?.checkpointIds?.length) {
      const diffRes = await dispatch("timeline.diff", { checkpointIds: found.checkpointIds });
      if (!isCurrent()) return;
      if (diffRes.ok && diffRes.data) diffs = diffRes.data.diffs || [];
    }
    state.taskId = found?.id || taskId;
    state.card = found;
    state.diffs = diffs;
    if (!keepSelection) {
      state.selectedView = diffs.length ? "file:0" : "overview";
    } else if (state.selectedView.startsWith("file:")) {
      const idx = parseInt(state.selectedView.slice(5), 10);
      if (!diffs[idx]) state.selectedView = diffs.length ? "file:0" : "overview";
    }
    const prevScroll = keepSelection ? mainEl.scrollTop : undefined;
    const prevScrollHeight = keepSelection ? mainEl.scrollHeight : 0;
    const wasNearBottom = keepSelection && state.selectedView === "overview" && (
      mainEl.scrollHeight <= mainEl.clientHeight
      || (mainEl.scrollHeight - mainEl.clientHeight - mainEl.scrollTop <= 48)
    );
    renderAll();
    if (prevScroll !== undefined) {
      mainEl.scrollTop = prevScroll;
      if (wasNearBottom && mainEl.scrollHeight > mainEl.clientHeight && mainEl.scrollHeight > prevScrollHeight) {
        mainEl.scrollTo({ top: mainEl.scrollHeight, behavior: "smooth" });
      }
    }
  }

  const { loadTask, onStateChanged, start, reset: resetLive } = window.taskDetailLive.create({
    getTaskId: () => state.taskId,
    getRunningJobIds: () => runningJobIds(state.card),
    loadFull,
    dispatch,
    applyLive,
  });

  async function handleRollback() {
    const card = state.card;
    if (!card || card.id !== state.taskId || !card.checkpointIds?.length) return;
    const ok1 = await showConfirmModal({
      title: t("td.confirmTitle"),
      body: t("td.confirmRestore", { title: card.title || card.id, count: card.fileCount || card.checkpointIds.length }),
      okLabel: t("td.confirm"),
    });
    if (!ok1 || state.card !== card || card.id !== state.taskId) return;

    let res = await dispatch("timeline.restore", { checkpointIds: card.checkpointIds, force: false });
    if (res.ok && res.data && res.data.conflict) {
      const names = (res.data.conflicts || []).map((c) => shortFileName(c.path)).join(", ");
      const okForce = await showConfirmModal({
        title: t("td.conflictTitle"),
        body: t("td.confirmConflict", { names }),
        okLabel: t("td.confirmForce"),
      });
      if (!okForce || state.card !== card || card.id !== state.taskId) return;
      res = await dispatch("timeline.restore", { checkpointIds: card.checkpointIds, force: true });
    }
    if (res.ok && res.data && res.data.ok) {
      const undo = res.data.undo_checkpoint_id ? t("td.restoreUndo") : "";
      toast(t("td.restoreOk", { count: res.data.restored_count || 0, undo }));
      await loadTask(state.taskId, { keepSelection: true });
    } else {
      toast((res.data && res.data.error) || res.error?.message || t("td.restoreFail"), true);
    }
  }

  function bindEvents() {
    document.getElementById("btn-td-refresh").addEventListener("click", async () => {
      await loadTask(state.taskId, { keepSelection: true });
      if (state.selectedView.startsWith("livefile:")) {
        const liveItem = collectLiveChangedFiles(state.card)[parseInt(state.selectedView.slice(9), 10)];
        if (liveItem) await fetchLiveFileDiff(liveItem, { force: true });
      }
      toast(t("td.refreshed"));
    });

    document.getElementById("btn-td-restore").addEventListener("click", handleRollback);

    document.body.addEventListener("click", (e) => {
      const cancelBtn = e.target.closest("[data-cancel-job-id]");
      if (cancelBtn) {
        e.stopPropagation();
        const jid = String(cancelBtn.dataset.cancelJobId || "").trim();
        const cancellingSet = (window.__gbCancellingJobs = window.__gbCancellingJobs || new Set());
        if (!jid || cancelBtn.disabled || cancellingSet.has(jid)) return;
        cancellingSet.add(jid);
        cancelBtn.disabled = true;
        cancelBtn.textContent = t("td.stopping");
        const resetStopBtn = () => {
          cancellingSet.delete(jid);
          if (cancelBtn.isConnected) {
            cancelBtn.disabled = false;
            cancelBtn.textContent = t("td.stop");
          }
        };
        dispatch("multi_engine.jobs.cancel", { jobId: jid }).then((res) => {
          if (res.ok && res.data?.ok !== false) {
            toast(t("td.stopRequested"));
            return Promise.resolve(loadTask(state.taskId, { keepSelection: true })).catch(() => {
              resetStopBtn();
            });
          } else {
            resetStopBtn();
            toast(res.data?.error || res.error?.message || t("td.stopFail"), true);
          }
        }).catch(() => {
          resetStopBtn();
          toast(t("td.stopFail"), true);
        });
        return;
      }
      const modeBtn = e.target.closest("[data-diff-mode]");
      if (modeBtn) {
        const nextMode = modeBtn.dataset.diffMode === "split" ? "split" : "unified";
        if (state.diffMode !== nextMode) {
          state.diffMode = nextMode;
          localStorage.setItem("gb_plus_diff_mode", nextMode);
          renderMain();
        }
        return;
      }
      const copyBtn = e.target.closest(".td-diff-copy[data-copy-path]");
      if (copyBtn) {
        const text = copyBtn.dataset.copyPath || "";
        if (!text) return;
        const bridge = api();
        if (bridge && typeof bridge.copy_text === "function") {
          Promise.resolve(bridge.copy_text(text)).then(() => toast(t("td.pathCopied"))).catch(() => {});
        } else if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text).then(() => toast(t("td.pathCopied"))).catch(() => {});
        }
        return;
      }
      const jumpFile = e.target.closest("[data-jump-file]");
      if (jumpFile) {
        const target = jumpFile.dataset.jumpFile;
        if (target) {
          const entries = buildSidebarFiles();
          const matched = entries.find((entry) => normFilePath(entry.path || entry.name) === normFilePath(target))
            || entries.find((entry) => sameFilePath(entry.path || entry.name, target));
          if (matched) {
            state.selectedView = matched.key;
            if (matched.kind === "live") {
              state.selectedLivePath = matched.path;
              fetchLiveFileDiff(matched.liveItem, { force: true });
            } else {
              state.selectedLivePath = "";
            }
            renderSidebar();
            renderMain();
          }
        }
        return;
      }
      const nav = e.target.closest("[data-view]");
      if (nav) {
        state.selectedView = nav.dataset.view;
        if (state.selectedView.startsWith("livefile:")) {
          const liveItem = collectLiveChangedFiles(state.card)[parseInt(state.selectedView.slice(9), 10)];
          state.selectedLivePath = liveItem?.path || "";
          if (liveItem) fetchLiveFileDiff(liveItem, { force: true });
        } else {
          state.selectedLivePath = "";
        }
        renderSidebar();
        renderMain();
      }
    });

    window.tdContextMenu?.bind({ api, state, esc, toast, loadTask });

    window.addEventListener("storage", (e) => {
      if (e.key === "gb_plus_theme") applyTheme();
      if (e.key === "gb_plus_lang") applyLanguage(e.newValue || "zh-CN");
      if (e.key === "gb_plus_diff_mode") {
        state.diffMode = e.newValue === "split" ? "split" : "unified";
        if (state.selectedView.startsWith("file:") || state.selectedView.startsWith("livefile:")) renderMain();
      }
    });
  }

  window.__gbOnStateChanged = onStateChanged;

  window.__gbClearTaskDetail = (seq) => {
    if (typeof seq === "number") {
      if (seq < windowActionSeq) return false;
      windowActionSeq = seq;
    }
    window.tdContextMenu?.closeOverlays?.();
    resetLive();
    prepareTaskSwitch("");
    return true;
  };

  window.__gbLoadTaskDetail = (taskId, seq) => {
    if (typeof seq === "number") {
      if (seq < windowActionSeq) return false;
      windowActionSeq = seq;
    }
    window.tdContextMenu?.closeOverlays?.();
    if (document.activeElement && typeof document.activeElement.blur === "function") {
      document.activeElement.blur();
    }
    start();
    prepareTaskSwitch(taskId);
    loadTask(taskId, { keepSelection: false });
    return true;
  };

  async function boot() {
    applyTheme();
    syncSavedTheme();
    bindEvents();
    applyLanguage(state.lang, { render: false });
    const isPrewarm = new URLSearchParams(window.location.search).get("prewarm") === "1";
    if (isPrewarm || !state.taskId) {
      renderLoadingSkeleton();
      return;
    }
    renderLoadingSkeleton();
    await loadTask(state.taskId, { keepSelection: false });
    start();
  }

  if (api()) {
    boot();
  } else {
    window.addEventListener("pywebviewready", boot, { once: true });
  }
})();
