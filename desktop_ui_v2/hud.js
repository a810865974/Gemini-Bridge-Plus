(() => {
  "use strict";

  const HUD_I18N = {
    "zh-CN": {
      "hud.selectProjTitle": "选择工作区项目",
      "hud.loadingProj": "加载项目中...",
      "hud.noProjOpt": "未登记项目（请先在主控制台添加）",
      "hud.noProjBody": "尚未登记工作区目录。",
      "hud.widthToggleTitle": "切换侧窗宽度（窄窗 / 宽屏对比）",
      "hud.narrow": "窄",
      "hud.wide": "宽",
      "hud.dockTitle": "开启后自动吸附到 Gemini.exe 或 Gemini 浏览器右侧",
      "hud.dockOn": "磁吸：开",
      "hud.dockOff": "磁吸：关",
      "hud.dockIdle": "未开启磁吸",
      "hud.dockWaiting": "等待 Gemini 窗口...",
      "hud.dockAttached": "已吸附 {proc}",
      "hud.layout31Title": "将 Gemini 排到左 75%、侧窗排到右 25%",
      "hud.layout31": "3:1 排版",
      "hud.layout31Ok": "已完成 3:1 排版（{proc} 左 75% · 侧窗右 25%）",
      "hud.layout31Fail": "3:1 排版失败",
      "hud.followMin": "随主窗最小化",
      "hud.followMinOnBtn": "随主窗最小化：开",
      "hud.followMinOffBtn": "随主窗最小化：关",
      "hud.followMinTitle": "开启磁吸后，主窗口最小化时自动最小化侧窗，恢复时自动跟随恢复",
      "hud.followMinOn": "已开启随主窗最小化",
      "hud.followMinOff": "已关闭随主窗最小化",
      "hud.refreshAllTitle": "刷新执行动态与额度状态",
      "hud.filterAll": "全部",
      "hud.filterChanges": "只看改动",
      "hud.noOps": "暂无本地操作记录。Gemini 调用本地工具后会自动按任务归组显示。",
      "hud.noOpsChanges": "暂无包含文件改动的记录。",
      "hud.opsRefreshed": "执行动态已刷新（共 {count} 条）",
      "hud.openFolder": "打开目录",
      "hud.openFolderTitle": "在资源管理器中打开当前项目文件夹",
      "hud.openFolderFail": "无法打开项目文件夹",
      "hud.ctxRenameCard": "重命名标题",
      "hud.ctxArchiveCard": "归档此条",
      "hud.ctxDeleteCard": "删除记录",
      "hud.ctxRenameChat": "重命名对话",
      "hud.ctxArchiveChat": "归档整个对话",
      "hud.ctxDeleteChat": "删除整个对话",
      "hud.ctxViewArchive": "查看归档…",
      "hud.ctxAiSummary": "AI 总结摘要",
      "hud.aiSummaryTitle": "AI 总结摘要",
      "hud.aiSummaryLoading": "正在调用轻量小模型生成总结摘要...",
      "hud.aiSummaryCopy": "一键复制",
      "hud.aiSummaryAppend": "追加到工作区记忆",
      "hud.aiSummaryAppended": "已追加到记忆",
      "hud.close": "关闭",
      "hud.aiSummaryCopyOk": "已复制 AI 总结摘要（约 {tokens} tokens）",
      "hud.aiSummaryAppendOk": "已追加到工作区记忆（{section}）",
      "hud.aiSummaryAppendFail": "追加到工作区记忆失败",
      "hud.aiSummaryFail": "生成 AI 总结摘要失败",
      "hud.aiSummaryNotReady": "需先在控制台配置并测通 AI 小模型后才能使用此功能",
      "hud.aiSummaryNoProject": "当前未选定工作区项目，无法追加到记忆",
      "hud.aiSummaryMeta": "{model} · {turns} 轮 · 约 {tokens} tok",
      "hud.viewArchivedBtn": "查看已归档 ({count})",
      "hud.renamePromptPlaceholder": "留空则恢复默认自动标题",
      "hud.renameOk": "已更新标题",
      "hud.save": "保存",
      "hud.archiveOk": "已归档",
      "hud.deleteCardTitle": "确认删除记录",
      "hud.deleteCardBody": "确认删除「{title}」的活动记录与关联快照？\n\n仅删除 Bridge 历史记录，不会删除本地项目源代码。",
      "hud.deleteChatTitle": "确认删除整个对话",
      "hud.deleteChatBody": "确认删除对话「{title}」下的全部记录与快照？\n\n仅删除 Bridge 历史记录，不会删除本地项目源代码。",
      "hud.deleteConfirm": "确认删除",
      "hud.deleteOk": "已删除记录",
      "hud.opsDetail": "执行详情",
      "hud.opsCountBadge": "{count} 次操作",
      "hud.opsFailed": "含异常",
      "hud.turnsBadge": "{count} 轮",
      "hud.otherChatGroup": "历史 / 未归属对话",
      "hud.statusRunning": "运行",
      "hud.statusDone": "已完成",
      "hud.filesBadge": "{count} 个文件",
      "hud.detailShort": "详情",
      "hud.cancel": "取消",
      "hud.confirm": "确认",
      "hud.loadMoreCards": "下滑或点击加载下 {count} 张卡片",
      "hud.loadingMoreCards": "正在加载下 {count} 张卡片...",
      "hud.waterfallAllLoaded": "已显示全部 · 回到顶部自动折叠",
      "hud.loadMoreChatCards": "加载此对话下 {count} 轮",
      "hud.loadingMoreChatCards": "正在加载此对话下 {count} 轮...",
      "hud.collapseChatCards": "已显示此对话全部 · 收起回前 {count} 轮",
      "hud.loadMoreChats": "加载更多历史对话",
      "hud.loadingMoreChats": "正在加载更多历史对话...",
      "hud.refresh": "刷新",
      "hud.copyFail": "写入剪贴板失败",
      "hud.pendingApproval": "待审批操作",
      "hud.allowOnce": "允许一次",
      "hud.deny": "拒绝",
      "hud.approvalDone": "已处理审批",
      "hud.approvalFail": "审批失败",
      "hud.bridgeNotReady": "桌面桥接未就绪",
      "hud.ctxStatsTitle": "本地工作区记忆体积与 24 小时内超长命令输出自动截断保护次数",
      "hud.ctxStats": "记忆 {mem} tok · 截断 {spill} 次",
      "hud.ctxStatsSaved": "记忆 {mem} tok · 截断 {spill} 次(省 {saved})",
      "hud.handoffBtn": "复制交接摘要",
      "hud.handoffTitle": "把当前工作区记忆、任务进度和最近改动文件打包成精简摘要，粘贴到新对话即可无缝继续",
      "hud.handoffOk": "已复制新对话交接摘要（约 {tokens} tokens），粘贴到新对话即可继续",
      "hud.handoffFail": "生成交接摘要失败",
    },
    en: {
      "hud.selectProjTitle": "Select workspace project",
      "hud.loadingProj": "Loading projects...",
      "hud.noProjOpt": "No workspace registered (add in main console)",
      "hud.noProjBody": "No workspace folder registered yet.",
      "hud.widthToggleTitle": "Toggle HUD width (Narrow / Wide Diff)",
      "hud.narrow": "Narrow",
      "hud.wide": "Wide",
      "hud.dockTitle": "Auto-dock beside Gemini.exe or Gemini browser window",
      "hud.dockOn": "Dock: ON",
      "hud.dockOff": "Dock: OFF",
      "hud.dockIdle": "Docking off",
      "hud.dockWaiting": "Waiting for Gemini...",
      "hud.dockAttached": "Docked to {proc}",
      "hud.layout31Title": "Arrange Gemini 75% left and Sidecar HUD 25% right",
      "hud.layout31": "3:1 Split",
      "hud.layout31Ok": "3:1 split applied ({proc} 75% left · HUD 25% right)",
      "hud.layout31Fail": "3:1 split failed",
      "hud.followMin": "Sync minimize with host",
      "hud.followMinOnBtn": "Sync Min: ON",
      "hud.followMinOffBtn": "Sync Min: OFF",
      "hud.followMinTitle": "Minimize HUD automatically when Gemini minimizes, and restore together",
      "hud.followMinOn": "Minimize sync enabled",
      "hud.followMinOff": "Minimize sync disabled",
      "hud.refreshAllTitle": "Refresh activity and quota",
      "hud.filterAll": "All",
      "hud.filterChanges": "Changes",
      "hud.noOps": "No local tool operations yet. Calls are grouped by task automatically.",
      "hud.noOpsChanges": "No operations with file changes yet.",
      "hud.opsRefreshed": "Activity refreshed ({count} items)",
      "hud.openFolder": "Folder",
      "hud.openFolderTitle": "Open current project folder in file explorer",
      "hud.openFolderFail": "Failed to open project folder",
      "hud.ctxRenameCard": "Rename Title",
      "hud.ctxArchiveCard": "Archive Item",
      "hud.ctxDeleteCard": "Delete Record",
      "hud.ctxRenameChat": "Rename Conversation",
      "hud.ctxArchiveChat": "Archive Conversation",
      "hud.ctxDeleteChat": "Delete Conversation",
      "hud.ctxViewArchive": "View Archive…",
      "hud.ctxAiSummary": "AI Summary Digest",
      "hud.aiSummaryTitle": "AI Summary Digest",
      "hud.aiSummaryLoading": "Generating AI summary digest...",
      "hud.aiSummaryCopy": "Copy",
      "hud.aiSummaryAppend": "Append to Memory",
      "hud.aiSummaryAppended": "Appended",
      "hud.close": "Close",
      "hud.aiSummaryCopyOk": "Copied AI summary digest (~{tokens} tokens)",
      "hud.aiSummaryAppendOk": "Appended to workspace memory ({section})",
      "hud.aiSummaryAppendFail": "Failed to append to workspace memory",
      "hud.aiSummaryFail": "Failed to generate AI summary digest",
      "hud.aiSummaryNotReady": "Please configure and test the AI model in the Console first",
      "hud.aiSummaryNoProject": "No workspace project selected",
      "hud.aiSummaryMeta": "{model} · {turns} turns · ~{tokens} tok",
      "hud.viewArchivedBtn": "View Archived ({count})",
      "hud.renamePromptPlaceholder": "Leave blank to restore auto title",
      "hud.renameOk": "Title updated",
      "hud.save": "Save",
      "hud.archiveOk": "Archived",
      "hud.deleteCardTitle": "Delete Record",
      "hud.deleteCardBody": "Delete activity record and snapshots for \"{title}\"?\n\nOnly Bridge history is removed; your local source files are untouched.",
      "hud.deleteChatTitle": "Delete Conversation",
      "hud.deleteChatBody": "Delete all records and snapshots under \"{title}\"?\n\nOnly Bridge history is removed; your local source files are untouched.",
      "hud.deleteConfirm": "Delete",
      "hud.deleteOk": "Record deleted",
      "hud.opsDetail": "Operation Details",
      "hud.opsCountBadge": "{count} ops",
      "hud.opsFailed": "Has errors",
      "hud.turnsBadge": "{count} turns",
      "hud.otherChatGroup": "Other Activity",
      "hud.statusRunning": "Running",
      "hud.statusDone": "Done",
      "hud.filesBadge": "{count} files",
      "hud.detailShort": "Details",
      "hud.cancel": "Cancel",
      "hud.confirm": "Confirm",
      "hud.loadMoreCards": "Scroll or click to load next {count} cards",
      "hud.loadingMoreCards": "Loading next {count} cards...",
      "hud.waterfallAllLoaded": "All cards shown · scroll to top to collapse",
      "hud.loadMoreChatCards": "Load next {count} turns in this chat",
      "hud.loadingMoreChatCards": "Loading next {count} turns...",
      "hud.collapseChatCards": "All turns shown · collapse to {count}",
      "hud.loadMoreChats": "Load more conversations",
      "hud.loadingMoreChats": "Loading more conversations...",
      "hud.refresh": "Refresh",
      "hud.copyFail": "Failed to copy to clipboard",
      "hud.pendingApproval": "Pending approval",
      "hud.allowOnce": "Allow once",
      "hud.deny": "Deny",
      "hud.approvalDone": "Approval processed",
      "hud.approvalFail": "Approval failed",
      "hud.bridgeNotReady": "Desktop bridge unavailable",
      "hud.ctxStatsTitle": "Workspace memory size & 24h long-output auto-spill count",
      "hud.ctxStats": "Mem {mem} tok · Spills {spill}",
      "hud.ctxStatsSaved": "Mem {mem} tok · Spills {spill} (-{saved})",
      "hud.handoffBtn": "Copy Handoff",
      "hud.handoffTitle": "Pack workspace memory, task progress, and recent edited files into a compact handoff summary for a new chat",
      "hud.handoffOk": "Copied new-chat handoff (~{tokens} tokens)",
      "hud.handoffFail": "Failed to build handoff summary",
    },
  };

  const state = {
    lang: localStorage.getItem("gb_plus_lang") === "en" ? "en" : "zh-CN",
    projects: [],
    selectedProjectId: "",
    dockEnabled: true,
    followMinimize: true,
    lastApprovals: [],
    activeCalls: [],
    recentActivity: [],
    opsGroups: [],
    opsArchivedCount: 0,
    hudPageSize: 20,
    opsVisibleLimit: 20,
    opsHasMore: false,
    opsLoadingMore: false,
    opsMaxChats: 30,
    opsHasMoreChats: false,
    opsLoadingMoreChats: false,
    opsChatLimits: new Map(),
    opsChatHasMore: {},
    opsChatLoadingMore: new Set(),
    opsFilter: "all",
    opsCardExpansion: new Map(),
    opsChatExpansion: new Map(),
    lastLatestActivityKey: "",
    lastHudBatchVersion: "",
  };

  const { createQuota, createCards } = window.GeminiBridgeHud;
  const { bindQuotaEvents, loadDualQuota, refreshQuotaIfStale } = createQuota({ dispatch });
  const {
    renderOpsGroups, openOpsDetail, showOpsStep,
  } = createCards({ state, t, esc, dispatch, api, toast });

  function t(key, vars = {}) {
    const dict = HUD_I18N[state.lang] || HUD_I18N["zh-CN"];
    let str = dict[key] || HUD_I18N["zh-CN"][key] || key;
    for (const [k, v] of Object.entries(vars)) {
      str = str.replaceAll(`{${k}}`, String(v ?? ""));
    }
    return str;
  }

  function applyHudLanguage(lang) {
    state.lang = lang === "en" ? "en" : "zh-CN";
    state.lastHudBatchVersion = "";
    const wasLoadingMore = state.opsLoadingMore;
    state.opsLoadingMore = false;
    _hudStateEpoch += 1;
    document.documentElement.lang = state.lang;
    document.querySelectorAll("[data-i18n]").forEach((el) => {
      const k = el.getAttribute("data-i18n");
      if (k) el.textContent = t(k);
    });
    if (wasLoadingMore) pollLoop().catch(() => {});
    document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
      const k = el.getAttribute("data-i18n-placeholder");
      if (k) el.setAttribute("placeholder", t(k));
    });
    document.querySelectorAll("[data-i18n-title]").forEach((el) => {
      const k = el.getAttribute("data-i18n-title");
      if (k) el.setAttribute("title", t(k));
    });
    renderApprovals(state.lastApprovals);
    renderOpsGroups();
    syncDockStatus();
  }

  function api() {
    return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
  }

  async function dispatch(op, payload = {}) {
    const bridge = api();
    if (!bridge) return { ok: false, error: { message: t("hud.bridgeNotReady") } };
    try {
      return await bridge.dispatch({ v: 1, op, ...payload });
    } catch (err) {
      return { ok: false, error: { message: String(err) } };
    }
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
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

  async function openArchiveViewer() {
    const bridge = api();
    if (bridge && bridge.open_archive_viewer) {
      try {
        const res = await bridge.open_archive_viewer();
        if (res && res.ok) return;
        if (res && res.error) toast(res.error, true);
      } catch (err) {
        toast(String(err), true);
      }
    }
  }

  function showConfirmModal({ title, body, okLabel, cancelLabel }) {
    return new Promise((resolve) => {
      const backdrop = document.getElementById("hud-modal");
      const titleEl = document.getElementById("hud-modal-title");
      const bodyEl = document.getElementById("hud-modal-body");
      const inputEl = document.getElementById("hud-modal-input");
      const okBtn = document.getElementById("hud-modal-ok");
      const cancelBtn = document.getElementById("hud-modal-cancel");
      if (!backdrop || !titleEl || !bodyEl || !okBtn || !cancelBtn) {
        resolve(false);
        return;
      }
      if (inputEl) inputEl.classList.add("hidden");
      okBtn.classList.remove("btn-primary");
      okBtn.classList.add("btn-danger-soft");
      titleEl.textContent = title || "";
      bodyEl.textContent = body || "";
      okBtn.textContent = okLabel || t("hud.confirm");
      cancelBtn.textContent = cancelLabel || t("hud.cancel");
      backdrop.classList.remove("hidden");

      const cleanup = (result) => {
        backdrop.classList.add("hidden");
        okBtn.removeEventListener("click", onOk);
        cancelBtn.removeEventListener("click", onCancel);
        backdrop.removeEventListener("click", onBackdrop);
        resolve(result);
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

  function showPromptModal({ title, value, placeholder, okLabel }) {
    return new Promise((resolve) => {
      const backdrop = document.getElementById("hud-modal");
      const titleEl = document.getElementById("hud-modal-title");
      const bodyEl = document.getElementById("hud-modal-body");
      const inputEl = document.getElementById("hud-modal-input");
      const okBtn = document.getElementById("hud-modal-ok");
      const cancelBtn = document.getElementById("hud-modal-cancel");
      if (!backdrop || !titleEl || !bodyEl || !inputEl || !okBtn || !cancelBtn) {
        resolve(null);
        return;
      }
      titleEl.textContent = title || "";
      bodyEl.textContent = "";
      inputEl.value = value || "";
      inputEl.placeholder = placeholder || "";
      inputEl.classList.remove("hidden");
      okBtn.classList.remove("btn-danger-soft");
      okBtn.classList.add("btn-primary");
      okBtn.textContent = okLabel || t("hud.save");
      cancelBtn.textContent = t("hud.cancel");
      backdrop.classList.remove("hidden");
      setTimeout(() => {
        inputEl.focus();
        inputEl.select();
      }, 20);

      const cleanup = (result) => {
        backdrop.classList.add("hidden");
        inputEl.classList.add("hidden");
        okBtn.removeEventListener("click", onOk);
        cancelBtn.removeEventListener("click", onCancel);
        backdrop.removeEventListener("click", onBackdrop);
        inputEl.removeEventListener("keydown", onKey);
        resolve(result);
      };
      const onOk = () => cleanup(inputEl.value.trim());
      const onCancel = () => cleanup(null);
      const onBackdrop = (ev) => {
        if (ev.target === backdrop) cleanup(null);
      };
      const onKey = (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          onOk();
        } else if (ev.key === "Escape") {
          ev.preventDefault();
          onCancel();
        }
      };
      okBtn.addEventListener("click", onOk);
      cancelBtn.addEventListener("click", onCancel);
      backdrop.addEventListener("click", onBackdrop);
      inputEl.addEventListener("keydown", onKey);
    });
  }

  function fmtTok(n) {
    if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
    return String(n);
  }

  function applyThemeFromStorage() {
    try {
      const saved = localStorage.getItem("gb_plus_theme") || "light";
      if (saved === "light") document.documentElement.removeAttribute("data-theme");
      else document.documentElement.dataset.theme = saved;
    } catch (_) {}
  }

  async function syncSavedTheme() {
    try {
      const current = localStorage.getItem("gb_plus_theme");
      const settings = await api()?.get_console_settings?.();
      if (settings?.ok && settings.theme && current === localStorage.getItem("gb_plus_theme")) {
        localStorage.setItem("gb_plus_theme", settings.theme);
        applyThemeFromStorage();
      }
    } catch (_) {}
  }

  let _lastProjectsSig = "";

  function syncProjects(projs) {
    const list = Array.isArray(projs) ? projs : [];
    const prevSelected = state.selectedProjectId;
    state.projects = list;
    const sel = document.getElementById("hud-proj");
    if (!list.length) {
      state.selectedProjectId = "";
      const emptySig = `empty:${state.lang}`;
      if (_lastProjectsSig !== emptySig) {
        _lastProjectsSig = emptySig;
        if (sel) sel.innerHTML = `<option value="">${esc(t("hud.noProjOpt"))}</option>`;
      }
      return prevSelected !== "";
    }
    if (!state.selectedProjectId || !list.some((p) => p.id === state.selectedProjectId)) {
      const def = list.find((p) => p.isDefault) || list[0];
      state.selectedProjectId = def.id;
    }
    const nextSig = list.map((p) => p.id).join("\u0001");
    if (_lastProjectsSig !== nextSig) {
      _lastProjectsSig = nextSig;
      if (sel) {
        sel.innerHTML = list
          .map((p) => `<option value="${esc(p.id)}"${p.id === state.selectedProjectId ? " selected" : ""}>${esc(p.id)}</option>`)
          .join("");
      }
    } else if (sel && sel.value !== state.selectedProjectId) {
      sel.value = state.selectedProjectId;
    }
    return prevSelected !== state.selectedProjectId;
  }

  async function loadProjects() {
    const res = await dispatch("dashboard.get");
    const projs = (res.ok && res.data && res.data.projects) || [];
    syncProjects(projs);
  }

  function renderApprovals(approvals) {
    state.lastApprovals = approvals || [];
    const box = document.getElementById("hud-approvals");
    const pending = state.lastApprovals.filter((a) => !a.status || a.status === "pending");
    if (!pending.length) {
      box.classList.add("hidden");
      box.innerHTML = "";
      return;
    }
    box.classList.remove("hidden");
    box.innerHTML = pending
      .map((a) => {
        const title = a.summary || a.action || a.tool || t("hud.pendingApproval");
        const rev = a.aiReview || null;
        const aiLine = rev
          ? `<div class="hud-appr-ai"><span class="pill ${rev.risk === "low" ? "ok" : rev.risk === "medium" ? "warn" : "danger"}">AI ${esc(rev.risk || "")}</span><span>${esc(rev.summary || "")}</span></div>`
          : "";
        return `
      <div class="hud-appr-item">
        <div class="hud-appr-title">⚠ ${esc(title)}</div>
        ${aiLine}
        <div class="hud-appr-actions">
          <button type="button" class="btn btn-primary btn-xs" data-hud-decide="${esc(a.id)}" data-decision="allow_once">${esc(t("hud.allowOnce"))}</button>
          <button type="button" class="btn btn-danger-soft btn-xs" data-hud-decide="${esc(a.id)}" data-decision="deny">${esc(t("hud.deny"))}</button>
        </div>
      </div>`;
      })
      .join("");
  }

  async function syncDockStatus() {
    const bridge = api();
    if (!bridge || !bridge.hud_dock_status) return;
    const st = await bridge.hud_dock_status();
    state.dockEnabled = Boolean(st && st.enabled);
    const btn = document.getElementById("btn-hud-dock");
    if (btn) {
      btn.classList.toggle("dock-on", state.dockEnabled);
      btn.textContent = state.dockEnabled ? t("hud.dockOn") : t("hud.dockOff");
      if (!state.dockEnabled) {
        btn.title = t("hud.dockIdle");
      } else if (st.target) {
        btn.title = `${t("hud.dockAttached", { proc: st.target.process })}${st.target.title ? ` · ${st.target.title}` : ""}`;
      } else {
        btn.title = t("hud.dockWaiting");
      }
    }
    const minBtn = document.getElementById("btn-hud-follow-min");
    if (typeof st?.followMinimize === "boolean") {
      state.followMinimize = st.followMinimize;
    }
    if (minBtn) {
      minBtn.classList.toggle("dock-on", state.followMinimize);
      minBtn.textContent = state.followMinimize ? t("hud.followMinOnBtn") : t("hud.followMinOffBtn");
    }
  }

  function bindEvents() {
    document.querySelectorAll("[data-ops-filter]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const next = btn.dataset.opsFilter === "changes" ? "changes" : "all";
        if (state.opsFilter === next) return;
        state.opsFilter = next;
        renderOpsGroups();
      });
    });

    document.getElementById("hud-proj").addEventListener("change", (e) => {
      state.selectedProjectId = e.target.value;
      renderOpsGroups();
    });

    const refreshAllBtn = document.getElementById("btn-hud-refresh");
    if (refreshAllBtn) {
      refreshAllBtn.addEventListener("click", async () => {
        state.lastHudBatchVersion = "";
        _hudStateEpoch += 1;
        await Promise.all([
          pollLoop(),
          loadDualQuota(true),
        ]);
        const visibleCount = (state.opsGroups || []).filter((g) => (g.steps || []).some(showOpsStep)).length;
        toast(t("hud.opsRefreshed", { count: visibleCount }));
      });
    }

    document.getElementById("btn-hud-dock").addEventListener("click", async () => {
      const bridge = api();
      if (!bridge || !bridge.hud_set_dock) return;
      const res = await bridge.hud_set_dock(!state.dockEnabled);
      if (!res.ok && res.error) toast(res.error, true);
      await syncDockStatus();
    });

    const minBtn = document.getElementById("btn-hud-follow-min");
    if (minBtn) {
      minBtn.addEventListener("click", async () => {
        const next = !state.followMinimize;
        state.followMinimize = next;
        const bridge = api();
        if (bridge && bridge.hud_set_follow_minimize) {
          await bridge.hud_set_follow_minimize(next);
        }
        await syncDockStatus();
        toast(next ? t("hud.followMinOn") : t("hud.followMinOff"));
      });
    }

    const btn31 = document.getElementById("btn-hud-31");
    if (btn31) {
      btn31.addEventListener("click", async () => {
        const bridge = api();
        if (!bridge || !bridge.hud_arrange_3_1) return;
        const res = await bridge.hud_arrange_3_1();
        if (res.ok) {
          toast(t("hud.layout31Ok", { proc: res.target?.process || "Gemini" }));
          await syncDockStatus();
        } else {
          toast(res.error || t("hud.layout31Fail"), true);
        }
      });
    }

    const openFolderBtn = document.getElementById("btn-hud-open-folder");
    if (openFolderBtn) {
      openFolderBtn.addEventListener("click", async () => {
        const bridge = api();
        if (bridge && bridge.open_project_folder) {
          const res = await bridge.open_project_folder(state.selectedProjectId || "");
          if (!res || !res.ok) toast((res && res.error) || t("hud.openFolderFail"), true);
        } else {
          const res = await dispatch("hud.open_project_folder", { projectId: state.selectedProjectId || "" });
          if (!res || !res.ok) toast(res?.error?.message || t("hud.openFolderFail"), true);
        }
      });
    }

    // AI Summary modal state & controls
    const aiSummaryModal = document.getElementById("hud-ai-summary-modal");
    const aiSummaryTitleEl = document.getElementById("hud-ai-summary-title");
    const aiSummaryMetaEl = document.getElementById("hud-ai-summary-meta");
    const aiSummaryBodyEl = document.getElementById("hud-ai-summary-body");
    const aiSummaryCopyBtn = document.getElementById("hud-ai-summary-copy");
    const aiSummaryAppendBtn = document.getElementById("hud-ai-summary-append");
    const aiSummaryCloseBtn = document.getElementById("hud-ai-summary-close");
    const aiSummaryState = {
      reqSeq: 0,
      markdown: "",
      projectId: "",
      title: "",
      estimatedTokens: 0,
      appended: false,
    };
    const closeAiSummaryModal = () => {
      aiSummaryState.reqSeq += 1;
      if (aiSummaryModal) aiSummaryModal.classList.add("hidden");
    };
    const openAiSummaryModal = async (target) => {
      if (!aiSummaryModal || !aiSummaryBodyEl) return;
      const seq = ++aiSummaryState.reqSeq;
      const proj = target.projectId || state.selectedProjectId || "";
      aiSummaryState.markdown = "";
      aiSummaryState.projectId = proj;
      aiSummaryState.title = target.title || "";
      aiSummaryState.estimatedTokens = 0;
      aiSummaryState.appended = false;

      if (aiSummaryTitleEl) {
        aiSummaryTitleEl.textContent = target.title
          ? `${t("hud.aiSummaryTitle")} · ${target.title}`
          : t("hud.aiSummaryTitle");
      }
      if (aiSummaryMetaEl) {
        aiSummaryMetaEl.textContent = "";
        aiSummaryMetaEl.classList.add("hidden");
      }
      aiSummaryBodyEl.innerHTML = `<div class="hud-ai-summary-status">${esc(t("hud.aiSummaryLoading"))}</div>`;
      if (aiSummaryCopyBtn) aiSummaryCopyBtn.disabled = true;
      if (aiSummaryAppendBtn) {
        aiSummaryAppendBtn.disabled = true;
        aiSummaryAppendBtn.textContent = t("hud.aiSummaryAppend");
        aiSummaryAppendBtn.removeAttribute("title");
      }
      aiSummaryModal.classList.remove("hidden");

      const res = await dispatch("hud.ai_summary", {
        scope: target.scope,
        key: target.key,
        cardId: target.cardId || "",
        chatId: target.chatId || "",
        title: target.title || "",
        projectId: proj,
        lang: state.lang,
      });
      if (seq !== aiSummaryState.reqSeq || aiSummaryModal.classList.contains("hidden")) return;

      const data = res.ok ? res.data : null;
      if (data && data.ok && data.markdown) {
        aiSummaryState.markdown = String(data.markdown);
        aiSummaryState.estimatedTokens = Number(data.estimatedTokens || 0);
        aiSummaryBodyEl.innerHTML = `<pre class="hud-ai-summary-pre">${esc(aiSummaryState.markdown)}</pre>`;
        if (aiSummaryMetaEl) {
          const modelLabel = data.model
            ? (window.formatModelLabel ? window.formatModelLabel({ model: data.model, lang: state.lang }) : String(data.model))
            : "AI";
          aiSummaryMetaEl.textContent = t("hud.aiSummaryMeta", {
            model: modelLabel,
            turns: Number(data.turnCount || 1),
            tokens: fmtTok(aiSummaryState.estimatedTokens),
          });
          aiSummaryMetaEl.classList.remove("hidden");
        }
        if (aiSummaryCopyBtn) aiSummaryCopyBtn.disabled = false;
        if (aiSummaryAppendBtn) {
          if (aiSummaryState.projectId) {
            aiSummaryAppendBtn.disabled = false;
          } else {
            aiSummaryAppendBtn.disabled = true;
            aiSummaryAppendBtn.title = t("hud.aiSummaryNoProject");
          }
        }
      } else {
        const errCode = data?.error?.code || res.error?.code || "";
        const errMsg = data?.error?.message
          || res.error?.message
          || (errCode === "ai_model_not_ready" ? t("hud.aiSummaryNotReady") : t("hud.aiSummaryFail"));
        aiSummaryBodyEl.innerHTML = `<div class="hud-ai-summary-status is-error">${esc(errMsg)}</div>`;
      }
    };

    aiSummaryCloseBtn?.addEventListener("click", closeAiSummaryModal);
    aiSummaryModal?.addEventListener("click", (e) => {
      if (e.target === aiSummaryModal) closeAiSummaryModal();
    });
    aiSummaryCopyBtn?.addEventListener("click", async () => {
      if (!aiSummaryState.markdown) return;
      const bridge = api();
      const copyRes = bridge?.copy_text ? await bridge.copy_text(aiSummaryState.markdown) : null;
      if (copyRes && copyRes.ok) {
        toast(t("hud.aiSummaryCopyOk", { tokens: fmtTok(aiSummaryState.estimatedTokens) }));
      } else {
        toast(t("hud.copyFail"), true);
      }
    });
    aiSummaryAppendBtn?.addEventListener("click", async () => {
      if (!aiSummaryState.markdown || !aiSummaryState.projectId || aiSummaryState.appended) return;
      aiSummaryAppendBtn.disabled = true;
      const res = await dispatch("hud.ai_summary.append_memory", {
        projectId: aiSummaryState.projectId,
        markdown: aiSummaryState.markdown,
        title: aiSummaryState.title || "",
      });
      if (res.ok && res.data && res.data.ok !== false) {
        aiSummaryState.appended = true;
        aiSummaryAppendBtn.textContent = t("hud.aiSummaryAppended");
        toast(t("hud.aiSummaryAppendOk", { section: res.data.section || "已定决策" }));
      } else {
        aiSummaryAppendBtn.disabled = false;
        toast(res.data?.error?.message || res.error?.message || t("hud.aiSummaryAppendFail"), true);
      }
    });

    // Custom right-click context menu for Level-1 chat headers, Level-2 cards, and empty list area
    const ctxMenu = document.getElementById("hud-ctx-menu");
    let ctxTarget = null;
    const hideCtxMenu = () => {
      if (ctxMenu) ctxMenu.classList.add("hidden");
      ctxTarget = null;
    };
    const showCtxMenu = (x, y, itemsHtml) => {
      if (!ctxMenu) return;
      ctxMenu.innerHTML = itemsHtml;
      ctxMenu.classList.remove("hidden");
      const rect = ctxMenu.getBoundingClientRect();
      const left = Math.max(6, Math.min(x, window.innerWidth - rect.width - 6));
      const top = Math.max(6, Math.min(y, window.innerHeight - rect.height - 6));
      ctxMenu.style.left = `${left}px`;
      ctxMenu.style.top = `${top}px`;
    };

    document.addEventListener("contextmenu", (e) => {
      const cardEl = e.target.closest("[data-ctx-card-key]");
      const chatEl = !cardEl ? e.target.closest("[data-ctx-chat-key]") : null;
      const listEl = !cardEl && !chatEl ? e.target.closest("#hud-ops-list") : null;
      if (!cardEl && !chatEl && !listEl) {
        hideCtxMenu();
        return;
      }
      e.preventDefault();
      if (cardEl) {
        ctxTarget = {
          scope: "card",
          key: cardEl.dataset.ctxCardKey || "",
          cardId: cardEl.dataset.ctxCardId || "",
          title: cardEl.dataset.ctxCardTitle || "",
          turnId: cardEl.dataset.ctxTurnId || "",
          chatId: cardEl.dataset.ctxChatId || "",
          projectId: cardEl.dataset.ctxProjectId || state.selectedProjectId || "",
          actIds: (cardEl.dataset.ctxActIds || "").split(",").filter(Boolean),
          cpIds: (cardEl.dataset.ctxCpIds || "").split(",").filter(Boolean),
        };
        showCtxMenu(
          e.clientX,
          e.clientY,
          `
          <button type="button" class="hud-ctx-item" data-ctx-action="ai-summary">${esc(t("hud.ctxAiSummary"))}</button>
          <div class="hud-ctx-sep"></div>
          <button type="button" class="hud-ctx-item" data-ctx-action="rename">${esc(t("hud.ctxRenameCard"))}</button>
          <button type="button" class="hud-ctx-item" data-ctx-action="archive">${esc(t("hud.ctxArchiveCard"))}</button>
          <button type="button" class="hud-ctx-item danger" data-ctx-action="delete">${esc(t("hud.ctxDeleteCard"))}</button>
          <div class="hud-ctx-sep"></div>
          <button type="button" class="hud-ctx-item" data-ctx-action="view-archive">${esc(t("hud.ctxViewArchive"))}</button>
          `
        );
      } else if (chatEl) {
        ctxTarget = {
          scope: "chat",
          key: chatEl.dataset.ctxChatKey || "",
          chatId: chatEl.dataset.ctxChatId || "",
          title: chatEl.dataset.ctxChatTitle || "",
          projectId: chatEl.dataset.ctxProjectId || state.selectedProjectId || "",
          actIds: (chatEl.dataset.ctxActIds || "").split(",").filter(Boolean),
          cpIds: (chatEl.dataset.ctxCpIds || "").split(",").filter(Boolean),
        };
        showCtxMenu(
          e.clientX,
          e.clientY,
          `
          <button type="button" class="hud-ctx-item" data-ctx-action="handoff">${esc(t("hud.handoffBtn"))}</button>
          <button type="button" class="hud-ctx-item" data-ctx-action="ai-summary">${esc(t("hud.ctxAiSummary"))}</button>
          <div class="hud-ctx-sep"></div>
          <button type="button" class="hud-ctx-item" data-ctx-action="rename">${esc(t("hud.ctxRenameChat"))}</button>
          <button type="button" class="hud-ctx-item" data-ctx-action="archive">${esc(t("hud.ctxArchiveChat"))}</button>
          <button type="button" class="hud-ctx-item danger" data-ctx-action="delete">${esc(t("hud.ctxDeleteChat"))}</button>
          <div class="hud-ctx-sep"></div>
          <button type="button" class="hud-ctx-item" data-ctx-action="view-archive">${esc(t("hud.ctxViewArchive"))}</button>
          `
        );
      } else {
        ctxTarget = { scope: "empty" };
        showCtxMenu(
          e.clientX,
          e.clientY,
          `<button type="button" class="hud-ctx-item" data-ctx-action="view-archive">${esc(t("hud.ctxViewArchive"))}</button>`
        );
      }
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        hideCtxMenu();
        if (aiSummaryModal && !aiSummaryModal.classList.contains("hidden")) {
          closeAiSummaryModal();
        }
      }
    });
    window.addEventListener("blur", hideCtxMenu);
    window.addEventListener("scroll", hideCtxMenu, true);

    if (ctxMenu) {
      ctxMenu.addEventListener("click", async (e) => {
        const btn = e.target.closest("[data-ctx-action]");
        if (!btn || !ctxTarget) return;
        const action = btn.dataset.ctxAction;
        const target = { ...ctxTarget };
        hideCtxMenu();

        if (action === "ai-summary") {
          openAiSummaryModal(target);
          return;
        }
        if (action === "handoff") {
          const proj = target.projectId || state.selectedProjectId || "";
          const res = await dispatch("hud.handoff", { projectId: proj });
          if (!res.ok || !res.data || !res.data.markdown) {
            toast(res.error?.message || t("hud.handoffFail"), true);
            return;
          }
          const copyRes = await api().copy_text(res.data.markdown);
          if (copyRes && copyRes.ok) {
            toast(t("hud.handoffOk", { tokens: fmtTok(res.data.estimatedTokens || 0) }));
          } else {
            toast(t("hud.copyFail"), true);
          }
          return;
        }
        if (action === "view-archive") {
          await openArchiveViewer();
          return;
        }
        if (action === "rename") {
          const nextTitle = await showPromptModal({
            title: target.scope === "chat" ? t("hud.ctxRenameChat") : t("hud.ctxRenameCard"),
            value: target.title,
            placeholder: t("hud.renamePromptPlaceholder"),
            okLabel: t("hud.save"),
          });
          if (nextTitle === null) return;
          const res = await dispatch("hud.org.rename", {
            scope: target.scope,
            key: target.key,
            title: nextTitle,
          });
          if (res.ok) {
            toast(t("hud.renameOk"));
            await pollLoop();
          } else {
            toast(res.error?.message || "Failed", true);
          }
          return;
        }
        if (action === "archive") {
          const res = await dispatch("hud.org.archive", {
            scope: target.scope,
            key: target.key,
            archived: true,
          });
          if (res.ok) {
            toast(t("hud.archiveOk"));
            await pollLoop();
          } else {
            toast(res.error?.message || "Failed", true);
          }
          return;
        }
        if (action === "delete") {
          const ok = await showConfirmModal({
            title: target.scope === "chat" ? t("hud.deleteChatTitle") : t("hud.deleteCardTitle"),
            body: t(target.scope === "chat" ? "hud.deleteChatBody" : "hud.deleteCardBody", { title: target.title || target.key }),
            okLabel: t("hud.deleteConfirm"),
          });
          if (!ok) return;
          const res = await dispatch("hud.org.delete", {
            scope: target.scope,
            key: target.key,
            chatId: target.chatId || "",
            turnId: target.turnId || "",
            activityIds: target.actIds || [],
            checkpointIds: target.cpIds || [],
            extraCardKeys: target.cardId && target.cardId !== target.key ? [target.cardId] : [],
          });
          if (res.ok) {
            toast(t("hud.deleteOk"));
            await pollLoop();
          } else {
            toast(res.error?.message || "Failed", true);
          }
        }
      });
    }

    const redrawDisclosure = (attribute, key, ownerSelector, render, expanded) => {
      const findOwner = () => document.querySelector(`[${attribute}="${CSS.escape(key)}"]`)?.closest(ownerSelector);
      window.collapseAnim.redraw(findOwner, render, expanded);
    };

    document.body.addEventListener("click", async (e) => {
      if (!e.target.closest("#hud-ctx-menu")) hideCtxMenu();
      const openArchBtn = e.target.closest("[data-open-archive]");
      if (openArchBtn) {
        await openArchiveViewer();
        return;
      }

      const loadMoreBtn = e.target.closest("[data-ops-load-more]");
      if (loadMoreBtn) {
        loadMoreOpsCards();
        return;
      }

      const loadMoreChatsBtn = e.target.closest("[data-ops-load-more-chats]");
      if (loadMoreChatsBtn) {
        loadMoreChats();
        return;
      }

      const chatLoadBtn = e.target.closest("[data-chat-load-more]");
      if (chatLoadBtn) {
        e.stopPropagation();
        loadMoreChatCards(chatLoadBtn.dataset.chatLoadMore);
        return;
      }

      const chatCollapseBtn = e.target.closest("[data-chat-collapse-more]");
      if (chatCollapseBtn) {
        e.stopPropagation();
        collapseChatCards(chatCollapseBtn.dataset.chatCollapseMore);
        return;
      }

      const chatToggle = e.target.closest("[data-chat-toggle]");
      if (chatToggle) {
        const key = chatToggle.dataset.chatToggle;
        state.opsChatExpansion.set(key, !chatToggle.parentElement.classList.contains("is-expanded"));
        redrawDisclosure("data-chat-toggle", key, ".ops-chat-group", renderOpsGroups, state.opsChatExpansion.get(key));
        return;
      }

      const opsDetailBtn = e.target.closest("[data-ops-detail]");
      if (opsDetailBtn) {
        e.stopPropagation();
        await openOpsDetail(opsDetailBtn.dataset.opsDetail);
        return;
      }

      const opsCardEl = e.target.closest("[data-ops-toggle]");
      if (opsCardEl && !e.target.closest("button")) {
        const gid = opsCardEl.dataset.opsToggle;
        state.opsCardExpansion.set(gid, !opsCardEl.classList.contains("is-expanded"));
        redrawDisclosure("data-ops-toggle", gid, ".tl-card", renderOpsGroups, state.opsCardExpansion.get(gid));
        return;
      }

      const decBtn = e.target.closest("[data-hud-decide]");
      if (decBtn) {
        const res = await dispatch("approvals.decide", {
          id: decBtn.dataset.hudDecide,
          decision: decBtn.dataset.decision,
        });
        toast(res.ok ? t("hud.approvalDone") : res.error?.message || t("hud.approvalFail"), !res.ok);
        await pollLoop();
        return;
      }
    });

    const opsListEl = document.getElementById("hud-ops-list");
    if (opsListEl) {
      let scrollRaf = 0;
      opsListEl.addEventListener("scroll", () => {
        if (scrollRaf) return;
        scrollRaf = requestAnimationFrame(() => {
          scrollRaf = 0;
          handleOpsWaterfallScroll(opsListEl);
        });
      }, { passive: true });
    }
  }

  let _lastOpsScrollTop = 0;
  let _collapseArmed = false;

  function loadMoreOpsCards() {
    if (!state.opsHasMore || state.opsLoadingMore) return;
    const step = Math.max(20, Number(state.hudPageSize) || 20);
    state.opsLoadingMore = true;
    state.opsVisibleLimit = Math.max(step, Number(state.opsVisibleLimit) || step) + step;
    state.lastHudBatchVersion = "";
    _hudStateEpoch += 1;
    renderOpsGroups();
    pollLoop().catch(() => {
      state.opsLoadingMore = false;
      renderOpsGroups();
    });
  }

  function collapseExtraOpsCards() {
    const pageSize = Math.max(20, Number(state.hudPageSize) || 20);
    if (state.opsLoadingMore || state.opsVisibleLimit <= pageSize) return;
    _collapseArmed = false;
    state.opsVisibleLimit = pageSize;
    if (Array.isArray(state.opsGroups) && state.opsGroups.length > pageSize) {
      state.opsGroups = state.opsGroups.slice(0, pageSize);
      state.opsHasMore = true;
    }
    state.lastHudBatchVersion = "";
    _hudStateEpoch += 1;
    renderOpsGroups();
  }

  function handleOpsWaterfallScroll(listEl) {
    if (!listEl) return;
    const scrollTop = Number(listEl.scrollTop || 0);
    const clientHeight = Number(listEl.clientHeight || 0);
    const scrollHeight = Number(listEl.scrollHeight || 0);
    const scrollingUp = scrollTop < _lastOpsScrollTop;
    _lastOpsScrollTop = scrollTop;
    if (scrollTop > 120) {
      _collapseArmed = true;
    }
    if (
      _collapseArmed
      && scrollingUp
      && scrollTop <= 24
      && state.opsVisibleLimit > state.hudPageSize
      && !state.opsLoadingMore
    ) {
      collapseExtraOpsCards();
      return;
    }
    if (
      scrollHeight > clientHeight + 8
      && scrollHeight - scrollTop - clientHeight <= 48
      && state.opsHasMore
      && !state.opsLoadingMore
    ) {
      loadMoreOpsCards();
    }
  }

  function loadMoreChatCards(chatKey) {
    const key = String(chatKey || "").trim();
    if (!key) return;
    if (!state.opsChatLimits) state.opsChatLimits = new Map();
    if (!state.opsChatLoadingMore) state.opsChatLoadingMore = new Set();
    if (state.opsChatLoadingMore.has(key)) return;
    const step = Math.max(20, Number(state.hudPageSize) || 20);
    const current = Math.max(step, Number(state.opsChatLimits.get(key)) || step);
    state.opsChatLimits.set(key, current + step);
    state.opsChatLoadingMore.add(key);
    state.lastHudBatchVersion = "";
    _hudStateEpoch += 1;
    renderOpsGroups();
    pollLoop().catch(() => {
      state.opsChatLoadingMore.delete(key);
      renderOpsGroups();
    });
  }

  function collapseChatCards(chatKey) {
    const key = String(chatKey || "").trim();
    if (!key || !state.opsChatLimits || !state.opsChatLimits.has(key)) return;
    state.opsChatLimits.delete(key);
    if (state.opsChatLoadingMore) state.opsChatLoadingMore.delete(key);
    state.lastHudBatchVersion = "";
    _hudStateEpoch += 1;
    renderOpsGroups();
    pollLoop().catch(() => {
      renderOpsGroups();
    });
  }

  function loadMoreChats() {
    if (!state.opsHasMoreChats || state.opsLoadingMoreChats) return;
    state.opsLoadingMoreChats = true;
    state.opsMaxChats = Math.min(200, (Number(state.opsMaxChats) || 30) + 30);
    state.lastHudBatchVersion = "";
    _hudStateEpoch += 1;
    renderOpsGroups();
    pollLoop().catch(() => {
      state.opsLoadingMoreChats = false;
      renderOpsGroups();
    });
  }

  function maybeAutoSwitchProject(activeCalls, opsGroups) {
    let targetProj = "";
    let key = "";
    const live = (activeCalls || []).find((c) => c && c.projectId && c.action !== "agent_job_status");
    if (live) {
      targetProj = String(live.projectId || "");
      key = `live:${live.id || ""}:${targetProj}`;
    } else if (opsGroups && opsGroups.length) {
      const latest = opsGroups.find((g) => (g.steps || []).some(showOpsStep));
      if (latest && latest.projectId) {
        targetProj = String(latest.projectId || "");
        key = `ops:${latest.id || ""}:${latest.updatedAt || ""}:${latest.steps.filter(showOpsStep).length}`;
      }
    }
    if (!key || key === state.lastLatestActivityKey) return false;
    state.lastLatestActivityKey = key;
    if (!targetProj || targetProj === state.selectedProjectId) return false;
    if (!state.projects.some((p) => p.id === targetProj)) return false;
    state.selectedProjectId = targetProj;
    const sel = document.getElementById("hud-proj");
    if (sel) sel.value = targetProj;
    return true;
  }

  let _pollInFlight = null;
  let _pollPending = false;
  let _hudStateEpoch = 0;

  function pollLoop() {
    _pollPending = true;
    if (!_pollInFlight) {
      _pollInFlight = drainPolls();
    }
    return _pollInFlight;
  }

  async function drainPolls() {
    try {
      while (_pollPending) {
        _pollPending = false;
        try {
          await refreshSections();
        } catch (error) {
          if (!_pollPending) throw error;
        }
      }
    } finally {
      _pollInFlight = null;
    }
  }

  async function refreshSections() {
      const reqEpoch = _hudStateEpoch;
      const options = { lang: state.lang, perChat: true };
      const isExpandedPage = state.opsVisibleLimit > state.hudPageSize;
      if (isExpandedPage) {
        options.limit = state.opsVisibleLimit;
      }
      const hasChatLimits = Boolean(state.opsChatLimits && state.opsChatLimits.size > 0);
      if (hasChatLimits) {
        options.chatLimits = Object.fromEntries(state.opsChatLimits);
      }
      const hasCustomMaxChats = (Number(state.opsMaxChats) || 30) > 30;
      if (hasCustomMaxChats) {
        options.maxChats = Number(state.opsMaxChats);
      }
      if (state.lastHudBatchVersion) {
        options.ifNoneMatch = state.lastHudBatchVersion;
      }
      const batch = await dispatch("hud.batch", options);
      if (reqEpoch !== _hudStateEpoch) return;
      let sections = batch?.ok ? batch.data : null;
      if (sections && sections.unchanged === true) {
        if (typeof sections.stateVersion === "string" && sections.stateVersion) {
          state.lastHudBatchVersion = sections.stateVersion;
        }
        const wasLoadingMore = state.opsLoadingMore || state.opsLoadingMoreChats || Boolean(state.opsChatLoadingMore?.size);
        state.opsLoadingMore = false;
        state.opsLoadingMoreChats = false;
        state.opsChatLoadingMore?.clear();
        if (wasLoadingMore) renderOpsGroups();
        syncDockStatus().catch(() => {});
        return;
      }
      if (!sections) {
        state.lastHudBatchVersion = "";
        const fallbackOptions = {
          lang: state.lang,
          perChat: true,
          ...(isExpandedPage ? { limit: state.opsVisibleLimit } : {}),
          ...(hasChatLimits ? { chatLimits: Object.fromEntries(state.opsChatLimits) } : {}),
          ...(hasCustomMaxChats ? { maxChats: Number(state.opsMaxChats) } : {}),
        };
        const replies = await Promise.all([
          dispatch("dashboard.get"),
          dispatch("approvals.list"),
          dispatch("ops.groups", fallbackOptions),
        ]);
        if (reqEpoch !== _hudStateEpoch) return;
        const [dashboard, approvals, ops] = replies.map((res) => res?.ok ? res.data : null);
        sections = { dashboard, approvals, ops };
      } else if (typeof sections.stateVersion === "string") {
        state.lastHudBatchVersion = sections.stateVersion;
      }
      const { dashboard, approvals, ops } = sections;
      if (dashboard) {
        state.activeCalls = dashboard.activeCalls || [];
        if (Array.isArray(dashboard.projects)) {
          syncProjects(dashboard.projects);
        }
      }
      if (ops) {
        const nextPageSize = Number(ops.pageSize || 0);
        if (nextPageSize > 0 && nextPageSize !== state.hudPageSize) {
          state.hudPageSize = nextPageSize;
          state.opsChatLimits?.clear();
          if (!isExpandedPage || state.opsVisibleLimit < nextPageSize) {
            state.opsVisibleLimit = nextPageSize;
          }
        }
        state.opsGroups = ops.items || [];
        state.opsArchivedCount = Number(ops.archivedCount || 0);
        state.opsHasMore = Boolean(ops.hasMore);
        state.opsHasMoreChats = Boolean(ops.hasMoreChats);
        state.opsChatHasMore = (ops.chatHasMore && typeof ops.chatHasMore === "object") ? ops.chatHasMore : {};
        if (state.opsChatLimits && state.opsChatLimits.size > 0) {
          const activeKeys = new Set();
          for (const g of state.opsGroups) {
            const k = g.chatKey || g.chatId || (g.chatTitle ? `title:${g.chatTitle}` : "legacy");
            activeKeys.add(k);
          }
          for (const key of Array.from(state.opsChatLimits.keys())) {
            if (!activeKeys.has(key) && !state.opsChatLoadingMore?.has(key)) {
              state.opsChatLimits.delete(key);
            }
          }
        }
      }
      state.opsLoadingMore = false;
      state.opsLoadingMoreChats = false;
      state.opsChatLoadingMore?.clear();

      maybeAutoSwitchProject(state.activeCalls, state.opsGroups);
      renderOpsGroups();
      if (approvals) renderApprovals(approvals.items || []);
    syncDockStatus().catch(() => {});
  }

  let _pushTimer = null;
  let _pushNeedQuota = false;
  const _pushQuotaEngines = new Set();
  function flushPendingQuotaRefresh() {
    if (!_pushNeedQuota) return;
    _pushNeedQuota = false;
    const engines = Array.from(_pushQuotaEngines);
    _pushQuotaEngines.clear();
    if (engines.length === 1) {
      loadDualQuota({ force: false, engine: engines[0] }).catch(() => {});
    } else {
      loadDualQuota({ force: false }).catch(() => {});
    }
  }
  function applyHudDelta(delta) {
    if (!delta || delta.mode !== "delta") return false;
    if (state.opsVisibleLimit > state.hudPageSize) return false;
    if (state.opsChatLimits && state.opsChatLimits.size > 0) return false;
    if ((Number(state.opsMaxChats) || 30) > 30) return false;
    const nextVer = typeof delta.stateVersion === "string" ? delta.stateVersion : "";
    const prevVer = typeof delta.prevStateVersion === "string" ? delta.prevStateVersion : "";
    if (!nextVer || !prevVer || prevVer !== state.lastHudBatchVersion) return false;
    if (delta.lang && delta.lang !== state.lang) return false;

    const byId = new Map();
    for (const card of (state.opsGroups || [])) {
      if (card && card.id) byId.set(card.id, card);
    }
    for (const removedId of (delta.removedIds || [])) {
      byId.delete(removedId);
    }
    for (const card of (delta.upserts || [])) {
      if (card && card.id) byId.set(card.id, card);
    }
    const ordered = [];
    if (Array.isArray(delta.orderIds)) {
      for (const cid of delta.orderIds) {
        const card = byId.get(cid);
        if (!card) return false;
        ordered.push(card);
      }
    } else {
      for (const card of byId.values()) ordered.push(card);
    }

    state.opsGroups = ordered;
    if (delta.archivedCount !== undefined) {
      state.opsArchivedCount = Number(delta.archivedCount || 0);
    }
    if (typeof delta.hasMore === "boolean") {
      state.opsHasMore = delta.hasMore;
    }
    if (typeof delta.hasMoreChats === "boolean") {
      state.opsHasMoreChats = delta.hasMoreChats;
    }
    if (delta.chatHasMore && typeof delta.chatHasMore === "object") {
      state.opsChatHasMore = delta.chatHasMore;
    }
    const deltaPageSize = Number(delta.pageSize || 0);
    if (deltaPageSize > 0 && deltaPageSize !== state.hudPageSize) {
      state.hudPageSize = deltaPageSize;
      state.opsVisibleLimit = deltaPageSize;
    }
    if (Array.isArray(delta.activeCalls)) {
      state.activeCalls = delta.activeCalls;
    }
    if (Array.isArray(delta.projects)) {
      syncProjects(delta.projects);
    }
    state.lastHudBatchVersion = nextVer;
    _hudStateEpoch += 1;

    maybeAutoSwitchProject(state.activeCalls, state.opsGroups);
    renderOpsGroups();
    if (delta.approvals !== undefined) {
      const items = Array.isArray(delta.approvals)
        ? delta.approvals
        : (Array.isArray(delta.approvals?.items) ? delta.approvals.items : []);
      renderApprovals(items);
    }
    syncDockStatus().catch(() => {});
    return true;
  }

  window.__gbOnStateChanged = (payload) => {
    if (payload && payload.reason === "quota") {
      _pushNeedQuota = true;
      const eng = String(payload.engine || "").trim().toLowerCase();
      if (eng === "codex" || eng === "agy") _pushQuotaEngines.add(eng);
    }
    if (!document.hidden && payload && payload.delta && applyHudDelta(payload.delta)) {
      if (_pushTimer) {
        clearTimeout(_pushTimer);
        _pushTimer = null;
      }
      if (_pushNeedQuota) flushPendingQuotaRefresh();
      return;
    }
    if (_pushTimer) return;
    _pushTimer = setTimeout(() => {
      _pushTimer = null;
      if (!document.hidden) {
        pollLoop();
        flushPendingQuotaRefresh();
      }
    }, 180);
  };

  function boot() {
    applyThemeFromStorage();
    syncSavedTheme();
    bindEvents();
    bindQuotaEvents();
    applyHudLanguage(state.lang);
    window.addEventListener("storage", (e) => {
      if (e.key === "gb_plus_lang") applyHudLanguage(e.newValue || "zh-CN");
      if (e.key === "gb_plus_theme") applyThemeFromStorage();
    });
    const QUOTA_AUTO_REFRESH_MS = 60 * 60 * 1000;
    let initialQuota = true;
    const refreshVisible = () => {
      if (document.hidden) return;
      pollLoop().then(() => {
        if (document.hidden) return;
        if (initialQuota) {
          initialQuota = false;
          return loadDualQuota({ force: false }).then(() => refreshQuotaIfStale(QUOTA_AUTO_REFRESH_MS));
        }
        return refreshQuotaIfStale(QUOTA_AUTO_REFRESH_MS);
      }).catch(() => {});
    };
    requestAnimationFrame(() => setTimeout(refreshVisible, 750));
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) {
        refreshVisible();
        flushPendingQuotaRefresh();
      }
    });
    setInterval(() => {
      refreshVisible();
    }, 60000);
  }

  if (api()) {
    boot();
  } else {
    window.addEventListener("pywebviewready", boot, { once: true });
  }
})();
