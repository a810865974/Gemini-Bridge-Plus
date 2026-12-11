(() => {
  "use strict";

  const TD_I18N = {
    "zh-CN": {
      "td.loading": "加载任务详情...",
      "td.defaultTitle": "任务详情",
      "td.reportUpdate": "进度更新",
      "td.notFound": "未找到该任务记录，可能已被清理。",
      "td.refresh": "刷新",
      "td.rollbackTask": "回滚整次任务",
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
      "td.opsStepsTitle": "本地工具执行流水",
      "td.opsStepCount": "{count} 步",
      "td.opsNoSteps": "暂无执行步骤记录。",
      "td.diffOld": "旧",
      "td.diffBefore": "任务开始前",
      "td.diffNew": "新",
      "td.diffCurrent": "当前磁盘",
      "td.diffEmpty": "当前磁盘文件与任务开始前完全一致，无差异。",
      "td.diffNoText": "无文本差异",
      "td.diffTruncated": "差异内容过长，已截断显示。",
      "td.statusModified": "已修改",
      "td.statusNew": "新增",
      "td.statusDeleted": "已删除",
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
    },
    en: {
      "td.loading": "Loading task details...",
      "td.defaultTitle": "Task Details",
      "td.reportUpdate": "Update",
      "td.notFound": "Task record not found or already cleared.",
      "td.refresh": "Refresh",
      "td.rollbackTask": "Rollback Task",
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
      "td.opsStepsTitle": "Local Tool Execution Log",
      "td.opsStepCount": "{count} steps",
      "td.opsNoSteps": "No execution steps recorded.",
      "td.diffOld": "Old",
      "td.diffBefore": "Before Task",
      "td.diffNew": "New",
      "td.diffCurrent": "Current Disk",
      "td.diffEmpty": "Current disk content matches pre-task state with no differences.",
      "td.diffNoText": "No text diff",
      "td.diffTruncated": "Diff output truncated due to size.",
      "td.statusModified": "Modified",
      "td.statusNew": "Created",
      "td.statusDeleted": "Deleted",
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
    },
  };

  const ACTION_ZH = {
    file_access_scope: "查看项目范围",
    list_directory: "列出项目目录",
    search_files: "搜索项目文件",
    read_file: "读取本地文件",
    read_lines: "按行读取代码",
    read_project_files: "批量读取代码",
    apply_patch: "精准修改文件",
    patch_project_files: "批量修改文件",
    write_file: "写入本地文件",
    write_project_files: "批量写入文件",
    delete_file: "删除文件到回收站",
    move_file: "移动/重命名文件",
    git_read: "查看 Git 状态",
    git_exec: "执行 Git 操作",
    run_command: "运行本地命令",
    run_task: "运行项目任务",
    project_inspect: "复合项目探针",
    project_pipeline: "原子编辑流水线",
    parse_doc: "解析本地文档",
    web_audit: "本地前端自检",
    mcp_hub_search: "检索本地 MCP",
    mcp_hub_call: "调用本地 MCP",
    workspace_memory_read: "读取工作区记忆",
    workspace_memory_update: "更新工作区记忆",
    ctl_todo: "更新任务清单",
    ctl_report: "上报任务进度",
    checkpoints_list: "查看时光机快照",
    checkpoints_restore: "回滚时光机快照",
    list_windows: "列出桌面窗口",
    window_screenshot: "截取窗口画面",
    read_image: "查看本地图片",
    create_directory: "创建本地目录",
    create_download_url: "生成下载链接",
    create_download_urls: "批量生成下载链接",
    create_upload_url: "生成上传链接",
    approval_status: "查询审批状态",
    cancel_approval: "取消审批请求",
    command_status: "查看命令状态",
    stop_command: "停止本地命令",
    task_status: "查看任务状态",
    cancel_task: "取消项目任务",
    agent_consult: "双引擎只读协同",
    agent_delegate: "双引擎代码执行",
    agent_job_status: "查询协同任务",
    agent_job_cancel: "中止协同任务",
  };

  const STEP_STATUS_ZH = {
    succeeded: "成功",
    success: "成功",
    ok: "成功",
    completed: "已完成",
    done: "已完成",
    failed: "失败",
    error: "出错",
    running: "执行中",
    in_progress: "执行中",
    pending: "等待审批",
    approved: "已批准",
    allow_once: "已允许",
    allowed: "已允许",
    denied: "已拒绝",
    rejected: "已拒绝",
    cancelled: "已取消",
    canceled: "已取消",
    timed_out: "已超时",
    timeout: "已超时",
    expired: "已过期",
    interrupted: "已中断",
  };

  function formatActionLabel(act) {
    const key = String(act || "").trim();
    if (state.lang === "en") return key || "tool";
    return ACTION_ZH[key] || key || "本地操作";
  }

  function formatStepStatus(st) {
    const raw = String(st || "ok").trim();
    if (state.lang === "en") return raw || "ok";
    return STEP_STATUS_ZH[raw.toLowerCase()] || raw || "成功";
  }

  const state = {
    lang: localStorage.getItem("gb_plus_lang") === "en" ? "en" : "zh-CN",
    taskId: new URLSearchParams(window.location.search).get("taskId") || "",
    card: null,
    diffs: [],
    selectedView: "overview", // "overview" or "file:<idx>"
  };

  function t(key, vars = {}) {
    const dict = TD_I18N[state.lang] || TD_I18N["zh-CN"];
    let str = dict[key] || TD_I18N["zh-CN"][key] || key;
    for (const [k, v] of Object.entries(vars)) {
      str = str.replaceAll(`{${k}}`, String(v ?? ""));
    }
    return str;
  }

  function applyTheme() {
    const saved = localStorage.getItem("gb_plus_theme") || "light";
    document.documentElement.setAttribute("data-theme", saved);
  }

  function applyLanguage(lang) {
    state.lang = lang === "en" ? "en" : "zh-CN";
    document.documentElement.lang = state.lang;
    document.querySelectorAll("[data-i18n]").forEach((el) => {
      const k = el.getAttribute("data-i18n");
      if (k) el.textContent = t(k);
    });
    renderAll();
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function api() {
    return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
  }

  async function dispatch(op, payload = {}) {
    const bridge = api();
    if (!bridge) return { ok: false, error: { message: t("td.bridgeNotReady") } };
    try {
      return await bridge.dispatch({ v: 1, op, ...payload });
    } catch (err) {
      return { ok: false, error: { message: String(err) } };
    }
  }

  function toast(msg, isErr = false) {
    const wrap = document.getElementById("toast-wrap");
    if (!wrap) return;
    const el = document.createElement("div");
    el.className = "toast" + (isErr ? " err" : "");
    el.textContent = msg;
    wrap.appendChild(el);
    setTimeout(() => el.remove(), 3200);
  }

  function shortFileName(p) {
    const s = String(p || "");
    const parts = s.split(/[\\/]/);
    return parts[parts.length - 1] || s;
  }

  function parentDir(p) {
    const s = String(p || "");
    const idx = Math.max(s.lastIndexOf("\\"), s.lastIndexOf("/"));
    return idx > 0 ? s.slice(0, idx) : "";
  }

  function formatLocalTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }

  function countDiffLines(diffText) {
    let added = 0;
    let removed = 0;
    for (const line of String(diffText || "").split(/\r?\n/)) {
      if (line.startsWith("+++") || line.startsWith("---")) continue;
      if (line.startsWith("+")) added++;
      else if (line.startsWith("-")) removed++;
    }
    return { added, removed };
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

  function statusLabel(st) {
    if (st === "created" || st === "new") return t("td.statusNew");
    if (st === "deleted") return t("td.statusDeleted");
    return t("td.statusModified");
  }

  function renderSideBySideTable(entry) {
    const raw = entry.diff || "";
    if (!raw.trim()) {
      return `<div class="td-empty">${esc(t("td.diffEmpty"))}</div>`;
    }
    const lines = raw.split(/\r?\n/);
    let leftNo = 0;
    let rightNo = 0;
    const rows = [];
    let delBuf = [];
    let addBuf = [];

    const renderCodeCell = (item, kind) => {
      if (!item) return `<td class="sbs-code"></td>`;
      const txt = String(item.text ?? "");
      const isLong = txt.length > 90;
      const cls = kind === "del" ? "sbs-del" : kind === "add" ? "sbs-add" : "";
      const sign = kind === "del" ? `<span class="sbs-sign sbs-sign-del">-</span>` : kind === "add" ? `<span class="sbs-sign sbs-sign-add">+</span>` : `<span class="sbs-sign"></span>`;
      const tipAttr = isLong ? ` title="${esc(txt)}"` : "";
      return `<td class="sbs-code ${cls}"${tipAttr}><div class="sbs-line-inner">${sign}<span class="sbs-line-text${isLong ? " sbs-long" : ""}">${esc(txt)}</span></div></td>`;
    };

    const flushBuf = () => {
      const maxLen = Math.max(delBuf.length, addBuf.length);
      for (let i = 0; i < maxLen; i++) {
        const l = delBuf[i];
        const r = addBuf[i];
        rows.push(
          `<tr>` +
            `<td class="sbs-ln${l ? " sbs-ln-del" : ""}">${l ? l.ln : ""}</td>` +
            renderCodeCell(l, "del") +
            `<td class="sbs-ln${r ? " sbs-ln-add" : ""}">${r ? r.ln : ""}</td>` +
            renderCodeCell(r, "add") +
          `</tr>`
        );
      }
      delBuf = [];
      addBuf = [];
    };

    for (const line of lines) {
      if (line.startsWith("---") || line.startsWith("+++")) continue;
      const hunk = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
      if (hunk) {
        flushBuf();
        leftNo = parseInt(hunk[1], 10);
        rightNo = parseInt(hunk[2], 10);
        rows.push(`<tr><td colspan="4" class="sbs-hunk">${esc(line)}</td></tr>`);
        continue;
      }
      if (line.startsWith("-")) {
        delBuf.push({ ln: leftNo++, text: line.slice(1) });
      } else if (line.startsWith("+")) {
        addBuf.push({ ln: rightNo++, text: line.slice(1) });
      } else if (line.startsWith(" ")) {
        flushBuf();
        const ctx = { text: line.slice(1) };
        rows.push(
          `<tr>` +
            `<td class="sbs-ln">${leftNo++}</td>${renderCodeCell(ctx, "ctx")}` +
            `<td class="sbs-ln">${rightNo++}</td>${renderCodeCell(ctx, "ctx")}` +
          `</tr>`
        );
      }
    }
    flushBuf();

    return `
      <table class="sbs-table">
        <thead>
          <tr>
            <th class="sbs-ln">${esc(t("td.diffOld"))}</th>
            <th>${esc(t("td.diffBefore"))}</th>
            <th class="sbs-ln">${esc(t("td.diffNew"))}</th>
            <th>${esc(t("td.diffCurrent"))}</th>
          </tr>
        </thead>
        <tbody>
          ${rows.join("") || `<tr><td colspan="4" class="muted">${esc(t("td.diffNoText"))}</td></tr>`}
        </tbody>
      </table>
      ${entry.truncated ? `<div class="muted" style="padding:8px 12px;font-size:11.5px;">${esc(t("td.diffTruncated"))}</div>` : ""}
    `;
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
    document.title = `${c.title || t("td.defaultTitle")} · Gemini Bridge Plus`;

    const isActive = c.status === "in_progress";
    const isFailed = c.status === "failed" || Boolean(c.hasError);
    const isUndo = c.kind === "undo";
    statusEl.style.display = "inline-flex";
    statusEl.className = "pill " + (isActive ? "info" : isFailed ? "warn" : "ok");
    statusEl.textContent = isActive
      ? t("td.statusRunning")
      : isUndo
        ? t("td.undoBadge")
        : isFailed
          ? t("td.statusFailed")
          : t("td.statusDone");

    const metaParts = [];
    if (c.project || c.projectId) metaParts.push(`<span>${esc(c.project || c.projectId)}</span>`);
    if (c.chatTitle) metaParts.push(`<span title="${esc(c.chatId ? `Chat ${c.chatId}` : c.chatTitle)}">💬 ${esc(c.chatTitle)}</span>`);
    const ts = formatLocalTime(c.updatedAt || c.createdAt || "");
    if (ts) metaParts.push(`<span>${esc(ts)}</span>`);
    if (c.kind === "ops") {
      metaParts.push(`<span>${esc(t("td.opsStepCount", { count: (c.steps || []).length }))}</span>`);
    } else if (c.stats && c.stats.total) {
      metaParts.push(`<span>${c.stats.completed}/${c.stats.total}</span>`);
    }
    metaEl.innerHTML = metaParts.join("<span>·</span>");

    if (c.canRollback && c.checkpointIds && c.checkpointIds.length) {
      restoreBtn.classList.remove("hidden");
    } else {
      restoreBtn.classList.add("hidden");
    }
  }

  function renderSidebar() {
    const ovBtn = document.getElementById("nav-overview");
    const ovSub = document.getElementById("nav-overview-sub");
    const countEl = document.getElementById("td-files-count");
    const listEl = document.getElementById("td-file-list");

    ovBtn.classList.toggle("active", state.selectedView === "overview");
    const ovName = ovBtn.querySelector(".td-nav-name");
    if (state.card && state.card.kind === "ops") {
      if (ovName) ovName.textContent = t("td.opsStepsNav");
      ovSub.textContent = t("td.opsStepCount", { count: (state.card.steps || []).length });
    } else if (state.card) {
      if (ovName) ovName.textContent = t("td.stepsAndReports");
      const st = state.card.stats || { completed: 0, total: 0 };
      const rCount = (state.card.reports || []).length;
      ovSub.textContent = `${st.completed}/${st.total} · ${rCount}`;
    } else {
      ovSub.textContent = "";
    }

    countEl.textContent = String(state.diffs.length);
    if (!state.diffs.length) {
      listEl.innerHTML = `<div class="td-side-empty">${esc(t("td.noFiles"))}</div>`;
      return;
    }

    listEl.innerHTML = state.diffs
      .map((entry, idx) => {
        const key = `file:${idx}`;
        const active = state.selectedView === key;
        const { added, removed } = countDiffLines(entry.diff);
        const name = entry.name || shortFileName(entry.path);
        const dir = parentDir(entry.path);
        return `
          <button type="button" class="td-nav-item${active ? " active" : ""}" data-view="${key}" title="${esc(entry.path || name)}">
            <div class="td-nav-main">
              <span class="td-nav-name">${esc(name)}</span>
              ${dir ? `<span class="td-nav-sub">${esc(dir)}</span>` : ""}
            </div>
            <span class="td-diff-stats">
              ${added ? `<span class="td-stat-add">+${added}</span>` : ""}
              ${removed ? `<span class="td-stat-del">-${removed}</span>` : ""}
            </span>
          </button>
        `;
      })
      .join("");
  }

  function renderMain() {
    const mainEl = document.getElementById("td-main");
    if (!state.card) {
      mainEl.innerHTML = `<div class="td-empty">${esc(t("td.notFound"))}</div>`;
      return;
    }

    if (state.selectedView.startsWith("file:")) {
      const idx = parseInt(state.selectedView.slice(5), 10);
      const entry = state.diffs[idx];
      if (!entry) {
        state.selectedView = "overview";
      } else {
        const { added, removed } = countDiffLines(entry.diff);
        mainEl.innerHTML = `
          <div class="td-diff-head">
            <div class="td-diff-path">${esc(entry.path || entry.name || "")}</div>
            <div style="display:flex;align-items:center;gap:8px;flex-shrink:0;">
              <span class="pill">${esc(statusLabel(entry.status))}</span>
              <span class="td-diff-stats">
                <span class="td-stat-add">+${added}</span>
                <span class="td-stat-del">-${removed}</span>
              </span>
            </div>
          </div>
          <div class="td-diff-wrap">
            ${renderSideBySideTable(entry)}
          </div>
        `;
        return;
      }
    }

    // Overview: ops execution steps OR timeline steps + reports
    const c = state.card;
    if (c.kind === "ops") {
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

      let usageCardHtml = "";
      if (c.usageSummary && (c.usageSummary.totalTokens || c.usageSummary.quotaAfter)) {
        const u = c.usageSummary;
        const rows = [];
        for (const [ek, eb] of Object.entries(u.byEngine || {})) {
          if (!eb) continue;
          const label = ek === "codex" ? "Codex" : ek === "agy" ? "AGY" : ek.toUpperCase();
          const tStr = fmtTokDetail(eb);
          const qStr = fmtQuota(eb.quotaAfter);
          if (tStr || qStr) {
            rows.push(`<div class="td-ops-meta"><strong>${esc(label)}</strong>${tStr ? `<span>· ${esc(tStr)}</span>` : ""}${qStr ? `<span>· ${esc(qStr)}</span>` : ""}</div>`);
          }
        }
        const totalQuota = fmtQuota(u.quotaAfter);
        usageCardHtml = `
          <div class="td-section-card" style="margin-bottom:12px;">
            <div class="td-section-title">
              <span>${state.lang === "en" ? "Engine Token & Remaining Quota" : "双引擎 Token 消耗与剩余余量"}</span>
              ${u.totalTokens ? `<span class="pill ok">${esc(fmtTok(u.totalTokens))} tok</span>` : ""}
            </div>
            ${rows.join("") || (totalQuota ? `<div class="td-ops-meta"><span>${esc(totalQuota)}</span></div>` : "")}
          </div>
        `;
      }

      const fmtSpan = (sec) => {
        const s = Math.max(0, Math.round(Number(sec) || 0));
        if (s < 60) return state.lang === "en" ? `${s}s` : `${s}秒`;
        const m = Math.floor(s / 60);
        const r = s % 60;
        return state.lang === "en" ? `${m}m${r ? ` ${r}s` : ""}` : `${m}分${r ? `${r}秒` : ""}`;
      };
      const steps = c.steps || [];
      const reversedSteps = steps.map((st, idx) => ({ st, idx })).reverse();
      const stepsHtml = steps.length
        ? `<div class="td-ops-list">${reversedSteps
            .map(({ st, idx }) => {
              const isEngineRoot = st.action === "agent_consult" || st.action === "agent_delegate";
              const effectiveStatus = isEngineRoot ? st.jobStatus || st.status : st.status;
              const isRunning = isEngineRoot ? /^(running|queued|pending)$/i.test(effectiveStatus || "") : st.running;
              const isErr = /err|fail|deny|denied|cancel|expired|interrupted|timed_out|timeout/i.test(effectiveStatus || "");
              const icon = isRunning ? "🔄" : isErr ? "⚠️" : "✅";
              const pillCls = isRunning ? "info" : isErr ? "warn" : "ok";
              const tokStr = st.tokenUsage ? fmtTokDetail(st.tokenUsage) : "";
              const qStr = st.quotaAfter ? fmtQuota(st.quotaAfter) : "";
              const refStr = st.action === "agent_job_status" && st.jobRef && st.jobRef.tokenUsage
                ? `${state.lang === "en" ? "Job total" : "关联任务累计"}：${fmtTokDetail(st.jobRef.tokenUsage)}`
                : "";
              const pollCount = Number(st.pollCount) || 0;
              const pollBadge = pollCount > 1
                ? `<span class="pill td-poll-pill">×${pollCount}</span>`
                : "";
              const pollMeta = pollCount > 1
                ? (state.lang === "en"
                    ? `Polled ${pollCount}×${st.pollSpanSec ? ` over ${fmtSpan(st.pollSpanSec)}` : ""}`
                    : `轮询 ${pollCount} 次${st.pollSpanSec ? ` · 跨度 ${fmtSpan(st.pollSpanSec)}` : ""}`)
                : "";
              const promptText = st.promptPreview || (st.jobRef && st.jobRef.promptPreview) || "";
              const replyText = st.responsePreview || (st.jobRef && st.jobRef.summaryPreview) || "";
              const fullLogPath = st.fullLogPath || (st.jobRef && st.jobRef.fullLogPath) || "";
              const engineDetailsHtml = (promptText || replyText || fullLogPath)
                ? `<div class="td-ops-details-wrap">
                    ${promptText ? `<details class="td-ops-detail">
                      <summary>${state.lang === "en" ? "Prompt sent to engine" : "发送给引擎的指令"}</summary>
                      <pre class="td-ops-log">${esc(promptText)}</pre>
                    </details>` : ""}
                    ${replyText ? `<details class="td-ops-detail"${isEngineRoot ? " open" : ""}>
                      <summary>${state.lang === "en" ? "Engine response summary" : "引擎回复摘要"}</summary>
                      <pre class="td-ops-log">${esc(replyText)}</pre>
                    </details>` : ""}
                    ${fullLogPath ? `<div class="td-ops-log-path">${state.lang === "en" ? "Full log" : "完整日志"}: ${esc(fullLogPath)}</div>` : ""}
                  </div>`
                : "";
              return `
                <div class="td-ops-step">
                  <div class="td-ops-head">
                    <div class="td-ops-head-left">
                      <span class="td-ops-idx">#${idx + 1}</span>
                      <span>${icon}</span>
                      <strong title="${esc(st.action || "")}">${esc(formatActionLabel(st.action))}</strong>
                      ${pollBadge}
                    </div>
                    <span class="pill ${pillCls}">${esc(formatStepStatus(effectiveStatus))}</span>
                  </div>
                  <div class="td-ops-meta">
                    <span>${esc(formatLocalTime(st.createdAt || ""))}</span>
                    ${pollMeta ? `<span>· ${esc(pollMeta)}</span>` : ""}
                    ${st.projectId ? `<span>· ${esc(st.projectId)}</span>` : ""}
                    ${st.source ? `<span>· ${esc(st.source)}</span>` : ""}
                    ${tokStr ? `<span>· ${esc(tokStr)}</span>` : ""}
                    ${qStr ? `<span>· ${esc(qStr)}</span>` : ""}
                    ${refStr ? `<span>· ${esc(refStr)}</span>` : ""}
                  </div>
                  ${st.summary ? `<div class="td-ops-summary">${esc(st.summary)}</div>` : ""}
                  ${st.log ? `<pre class="td-ops-log">${esc(st.log)}</pre>` : ""}
                  ${engineDetailsHtml}
                </div>
              `;
            })
            .join("")}</div>`
        : `<div class="muted" style="font-size:12.5px;">${esc(t("td.opsNoSteps"))}</div>`;

      mainEl.innerHTML = `
        ${usageCardHtml}
        <div class="td-section-card td-ops-card">
          <div class="td-section-title">
            <span>${esc(t("td.opsStepsTitle"))}</span>
            <span class="pill">${esc(t("td.opsStepCount", { count: steps.length }))}</span>
          </div>
          ${stepsHtml}
        </div>
      `;
      return;
    }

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

  let _tdLoadInFlight = false;
  let _tdReloadQueued = false;

  async function loadTask(taskId, { keepSelection = false } = {}) {
    if (taskId) state.taskId = taskId;
    if (_tdLoadInFlight) {
      _tdReloadQueued = true;
      return;
    }
    _tdLoadInFlight = true;
    const mainEl = document.getElementById("td-main");
    const prevScroll = keepSelection && mainEl ? mainEl.scrollTop : 0;
    try {
      const isOps = String(state.taskId || "").startsWith("ops_");
      if (isOps) {
        const opsRes = await dispatch("ops.detail", { groupId: state.taskId, lang: state.lang });
        state.card = (opsRes.ok && opsRes.data && opsRes.data.card) || null;
        state.diffs = (opsRes.ok && opsRes.data && opsRes.data.diffs) || [];
        if (!keepSelection) {
          state.selectedView = "overview";
        } else if (state.selectedView.startsWith("file:")) {
          const idx = parseInt(state.selectedView.slice(5), 10);
          if (!state.diffs[idx]) state.selectedView = "overview";
        }
        renderAll();
        if (keepSelection && mainEl) mainEl.scrollTop = prevScroll;
        return;
      }

      const tlRes = await dispatch("timeline.get", { limit: 60 });
      const items = (tlRes.ok && tlRes.data && tlRes.data.items) || [];
      const found = items.find((c) => c.id === state.taskId) || items[0] || null;
      state.card = found;
      state.diffs = [];

      if (found && found.checkpointIds && found.checkpointIds.length) {
        const diffRes = await dispatch("timeline.diff", { checkpointIds: found.checkpointIds });
        if (diffRes.ok && diffRes.data) {
          state.diffs = diffRes.data.diffs || [];
        }
      }

      if (!keepSelection) {
        state.selectedView = state.diffs.length ? "file:0" : "overview";
      } else if (state.selectedView.startsWith("file:")) {
        const idx = parseInt(state.selectedView.slice(5), 10);
        if (!state.diffs[idx]) state.selectedView = state.diffs.length ? "file:0" : "overview";
      }
      renderAll();
      if (keepSelection && mainEl) mainEl.scrollTop = prevScroll;
    } finally {
      _tdLoadInFlight = false;
      if (_tdReloadQueued) {
        _tdReloadQueued = false;
        loadTask(state.taskId, { keepSelection: true });
      }
    }
  }

  async function handleRollback() {
    const card = state.card;
    if (!card || !card.checkpointIds || !card.checkpointIds.length) return;
    const ok1 = await showConfirmModal({
      title: t("td.confirmTitle"),
      body: t("td.confirmRestore", { title: card.title || card.id, count: card.fileCount || card.checkpointIds.length }),
      okLabel: t("td.confirm"),
    });
    if (!ok1) return;

    let res = await dispatch("timeline.restore", { checkpointIds: card.checkpointIds, force: false });
    if (res.ok && res.data && res.data.conflict) {
      const names = (res.data.conflicts || []).map((c) => shortFileName(c.path)).join(", ");
      const okForce = await showConfirmModal({
        title: t("td.conflictTitle"),
        body: t("td.confirmConflict", { names }),
        okLabel: t("td.confirmForce"),
      });
      if (!okForce) return;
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
      toast(t("td.refreshed"));
    });

    document.getElementById("btn-td-restore").addEventListener("click", handleRollback);

    document.body.addEventListener("click", (e) => {
      const nav = e.target.closest("[data-view]");
      if (nav) {
        state.selectedView = nav.dataset.view;
        renderSidebar();
        renderMain();
      }
    });

    window.addEventListener("storage", (e) => {
      if (e.key === "gb_plus_theme") applyTheme();
      if (e.key === "gb_plus_lang") applyLanguage(e.newValue || "zh-CN");
    });
  }

  let _tdPushTimer = null;
  window.__gbOnStateChanged = () => {
    if (!state.taskId || document.hidden) return;
    if (_tdPushTimer) return;
    _tdPushTimer = setTimeout(() => {
      _tdPushTimer = null;
      if (!document.hidden && state.taskId) {
        loadTask(state.taskId, { keepSelection: true });
      }
    }, 220);
  };

  window.__gbLoadTaskDetail = (taskId) => {
    loadTask(taskId, { keepSelection: false });
  };

  async function boot() {
    applyTheme();
    bindEvents();
    applyLanguage(state.lang);
    await loadTask(state.taskId, { keepSelection: false });
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && state.taskId) {
        loadTask(state.taskId, { keepSelection: true });
      }
    });
    setInterval(() => {
      if (!document.hidden && state.taskId) {
        loadTask(state.taskId, { keepSelection: true });
      }
    }, 10000);
  }

  if (window.pywebview) {
    boot();
  } else {
    window.addEventListener("pywebviewready", boot, { once: true });
  }
})();
