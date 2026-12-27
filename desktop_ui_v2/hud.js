(() => {
  "use strict";

  const HUD_I18N = {
    "zh-CN": {
      "hud.selectProjTitle": "选择工作区项目",
      "hud.loadingProj": "加载项目中...",
      "hud.noProjOpt": "未登记项目（请先在主控制台添加）",
      "hud.noProjBody": "尚未登记工作区目录。",
      "hud.dockTitle": "开启后自动吸附到 Gemini.exe 或 Gemini 浏览器右侧",
      "hud.dockOn": "磁吸：开",
      "hud.dockOff": "磁吸：关",
      "hud.dockIdle": "未开启磁吸",
      "hud.dockWaiting": "等待 Gemini 窗口...",
      "hud.dockAttached": "已吸附 {proc}",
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
      "hud.memory": "记忆树",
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
      "hud.aiGenerate": "生成 AI 摘要",
      "hud.aiView": "查看 AI 摘要",
      "hud.aiReading": "正在读取已保存的摘要…",
      "hud.aiRegenerate": "重新生成",
      "hud.aiSummaryTitle": "AI 总结摘要",
      "hud.feature": "所属功能", "hud.unassigned": "未归属", "hud.pendingFeature": "推荐",
      "hud.reassign": "点击修改归属", "hud.createFeature": "新建并归属", "hud.toDocs": "归入文档",
      "hud.conclusion": "卡片总结", "hud.decisions": "关键决策", "hud.discussion": "讨论思路",
      "hud.assigned": "已归属至「{name}」", "hud.assignFail": "功能归属失败", "hud.docs": "文档",
      "hud.aiSummaryLoading": "正在调用轻量小模型生成总结摘要...",
      "hud.aiSummaryCopy": "复制摘要",
      "hud.close": "关闭",
      "hud.aiSummaryCopyOk": "已复制 AI 总结摘要（约 {tokens} tokens）",
      "hud.aiSummaryFail": "生成 AI 总结摘要失败",
      "hud.aiSummaryNotReady": "需先在控制台配置并测通 AI 小模型后才能使用此功能",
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
      "hud.opsFailed": "含异常",
      "hud.turnsBadge": "{count} 轮",
      "hud.otherChatGroup": "历史 / 未归属对话",
      "hud.statusRunning": "运行",
      "hud.statusDone": "已完成",
      "hud.filesBadge": "{count}文件",
      "hud.stepsBadge": "{count}步",
      "hud.chatMissingBadge": "待补录",
      "hud.detailShort": "详情",
      "hud.cancel": "取消",
      "hud.confirm": "确认",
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
      "hud.dockTitle": "Auto-dock beside Gemini.exe or Gemini browser window",
      "hud.dockOn": "Dock: ON",
      "hud.dockOff": "Dock: OFF",
      "hud.dockIdle": "Docking off",
      "hud.dockWaiting": "Waiting for Gemini...",
      "hud.dockAttached": "Docked to {proc}",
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
      "hud.memory": "Tree",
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
      "hud.aiGenerate": "Generate AI Summary",
      "hud.aiView": "View AI Summary",
      "hud.aiReading": "Loading saved summary…",
      "hud.aiRegenerate": "Regenerate",
      "hud.aiSummaryTitle": "AI Summary Digest",
      "hud.feature": "Feature", "hud.unassigned": "Unassigned", "hud.pendingFeature": "Suggested",
      "hud.reassign": "Click to reassign", "hud.createFeature": "Create and assign", "hud.toDocs": "To Docs",
      "hud.conclusion": "Card summary", "hud.decisions": "Key decisions", "hud.discussion": "Discussion",
      "hud.assigned": "Assigned to “{name}”", "hud.assignFail": "Assignment failed", "hud.docs": "Docs",
      "hud.aiSummaryLoading": "Generating AI summary digest...",
      "hud.aiSummaryCopy": "Copy summary",
      "hud.close": "Close",
      "hud.aiSummaryCopyOk": "Copied AI summary digest (~{tokens} tokens)",
      "hud.aiSummaryFail": "Failed to generate AI summary digest",
      "hud.aiSummaryNotReady": "Please configure and test the AI model in the Console first",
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
      "hud.opsFailed": "Has errors",
      "hud.turnsBadge": "{count} turns",
      "hud.otherChatGroup": "Other Activity",
      "hud.statusRunning": "Running",
      "hud.statusDone": "Done",
      "hud.filesBadge": "{count} files",
      "hud.stepsBadge": "{count} steps",
      "hud.chatMissingBadge": "Catch up",
      "hud.detailShort": "Details",
      "hud.cancel": "Cancel",
      "hud.confirm": "Confirm",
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

  const { api, esc, fmtTok, applyTheme, syncSavedTheme, showConfirm } = window.GBUiCommon;
  const dispatch = (op, payload = {}) => window.GBUiCommon.dispatch(op, payload, t("hud.bridgeNotReady"));
  const toast = (msg, isErr = false) => window.GBUiCommon.toast(msg, isErr, 3200);

  const { createQuota, createCards, createCardMarks } = window.GeminiBridgeHud;
  const { bindQuotaEvents, loadDualQuota, refreshQuotaIfStale } = createQuota({ dispatch });
  let cardMarks = null;
  const {
    renderOpsGroups, openOpsDetail, showOpsStep,
  } = createCards({
    state, t, esc, dispatch, api, toast,
    onBeforeDomUpdate: () => cardMarks?.hideNotePreview?.(),
  });
  cardMarks = createCardMarks
    ? createCardMarks({
      state, dispatch, toast, renderOpsGroups, pollLoop,
      onLocalMutation: () => { _hudStateEpoch += 1; },
    })
    : null;
  const aiSummary = window.createHudAiSummaryController
    ? window.createHudAiSummaryController({
      state, t, esc, fmtTok, api, dispatch, toast, renderOpsGroups,
      bumpEpoch: () => { _hudStateEpoch += 1; },
    })
    : null;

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
    aiSummary?.syncLanguage();
    state.lastHudBatchVersion = "";
    const wasLoadingMore = state.opsLoadingMoreChats || Boolean(state.opsChatLoadingMore?.size);
    state.opsLoadingMoreChats = false;
    state.opsChatLoadingMore?.clear();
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
    const backdrop = document.getElementById("hud-modal");
    const titleEl = document.getElementById("hud-modal-title");
    const bodyEl = document.getElementById("hud-modal-body");
    const inputEl = document.getElementById("hud-modal-input");
    const okBtn = document.getElementById("hud-modal-ok");
    const cancelBtn = document.getElementById("hud-modal-cancel");
    if (inputEl) inputEl.classList.add("hidden");
    if (okBtn) {
      okBtn.classList.remove("btn-primary");
      okBtn.classList.add("btn-danger-soft");
    }
    return showConfirm({
      backdrop,
      titleEl,
      bodyEl,
      okBtn,
      cancelBtn,
      title,
      body,
      okLabel: okLabel || t("hud.confirm"),
      cancelLabel: cancelLabel || t("hud.cancel"),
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

  async function openModuleDialog({ confirmModuleKey: id, confirmModuleChat: chatId, confirmModuleProject: proj }) {
    const findGroup = () => state.opsGroups.find(g => g.id === id && (g.chatId || "") === chatId
      && (g.projectId || g.project || "") === proj);
    const group = findGroup();
    if (!group?.needsModuleConfirm || document.querySelector(".hud-module-dialog")) return;
    const en = state.lang === "en";
    const dialog = document.createElement("dialog");
    dialog.className = "hud-module-dialog";
    dialog.setAttribute("aria-label", en ? "Assign feature" : "功能归属");
    dialog.textContent = en ? "Loading…" : "加载中…";
    document.body.appendChild(dialog);
    dialog.onclose = () => dialog.remove();
    dialog.showModal();
    const failure = en ? "Assignment failed" : "功能归属失败";
    try {
      const options = (await aiSummary?.featureOptions(proj)) || [];
      if (!dialog.open) return;
      const aliases = group.suggestedModules || [];
      const startFresh = !options.length;
      dialog.innerHTML = `<form>
        <nav><button type="button" aria-pressed="${!startFresh}">${en ? "Match existing" : "匹配现有功能"}</button>
          <button type="button" aria-pressed="${startFresh}">${en ? "Use new" : "使用新功能"}</button></nav>
        <section${startFresh ? " hidden" : ""}>${options.length ? `<select size="5" aria-label="${en ? "Features" : "现有功能"}">${options.map(m => `<option value="${esc(m.id)}">${esc(m.name)}</option>`).join("")}</select>`
          : en ? "No features yet. Use new or file under Docs." : "暂无现有功能，可切换到「使用新功能」或点左下角「归入文档」。"}</section>
        <section${startFresh ? "" : " hidden"}>${aliases.map(name => `<button type="button" class="hud-module-rec-btn" value="${esc(name)}">${en ? "Suggested: " : "推荐："}${esc(name)}</button>`).join("")}
          <input class="hud-modal-input" placeholder="${en ? "Feature name" : "功能名称"}"></section>
        <footer><button type="submit" class="btn btn-primary">${t("hud.confirm")}</button>
          <button type="button">${t("hud.cancel")}</button><button type="submit" value="doc">${en ? "To Docs" : "归入文档"}</button></footer>
        <output role="alert"></output></form>`;
      const form = dialog.querySelector("form");
      const [match, create] = form.querySelectorAll("nav button");
      const [existing, fresh] = form.querySelectorAll("section");
      const [confirm, cancel, doc] = form.querySelectorAll("footer button");
      const input = form.querySelector("input"), list = form.querySelector("select");
      const validate = () => { confirm.disabled = fresh.hidden ? !list?.value : !input.value.trim(); };
      form.oninput = form.onchange = validate;
      match.onclick = create.onclick = e => {
        existing.hidden = e.currentTarget === create;
        fresh.hidden = !existing.hidden;
        match.setAttribute("aria-pressed", fresh.hidden);
        create.setAttribute("aria-pressed", existing.hidden);
        validate();
      };
      fresh.querySelectorAll("button").forEach(btn => {
        btn.onclick = () => { input.value = btn.value; input.focus(); validate(); };
      });
      cancel.onclick = () => dialog.close();
      validate();
      form.onsubmit = async e => {
        e.preventDefault();
        const choice = e.submitter === doc ? { action: "doc" } : fresh.hidden
          ? { action: "match", moduleId: list.value, aliases } : { action: "create", name: input.value.trim() };
        form.inert = true;
        try {
          const result = await dispatch("memory.card.confirm_module", { projectId: proj, cardId: group.id,
            cardKey: group.orgKey || group.id, turnId: group.turnId || "", chatId, ...choice });
          if (!result.ok || result.data?.ok === false) throw new Error(result.error?.message || result.data?.error?.message || failure);
          Object.assign(findGroup() || group, { needsModuleConfirm: false, suggestedModules: [] });
          _hudStateEpoch += 1;
          renderOpsGroups();
          dialog.close();
          toast(en ? "Feature assigned" : "已确认功能归属");
        } catch (err) { form.querySelector("output").textContent = err.message; form.inert = false; }
      };
    } catch (err) { dialog.close(); toast(err.message, true); }
  }
  function bindEvents() {
    document.getElementById("btn-hud-memory").addEventListener("click", async () => {
      try {
        const result = await api().open_console_memory(state.selectedProjectId || "");
        if (!result.ok) toast(result.error, true);
      } catch (err) {
        toast(String(err), true);
      }
    });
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
    aiSummary?.bindEvents();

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
          mode: cardEl.dataset.hasAiSummary === "1" ? "view" : "generate",
          key: cardEl.dataset.ctxCardKey || "",
          cardId: cardEl.dataset.ctxCardId || "",
          title: cardEl.dataset.ctxCardTitle || "",
          turnId: cardEl.dataset.ctxTurnId || "",
          chatId: cardEl.dataset.ctxChatId || "",
          projectId: cardEl.dataset.ctxProjectId || "",
          actIds: (cardEl.dataset.ctxActIds || "").split(",").filter(Boolean),
          cpIds: (cardEl.dataset.ctxCpIds || "").split(",").filter(Boolean),
          note: cardEl.dataset.cardNote || "",
        };
        const noteLabel = cardMarks
          ? cardMarks.getNoteMenuLabel(Boolean(ctxTarget.note))
          : (ctxTarget.note ? "编辑备注" : "添加备注");
        showCtxMenu(
          e.clientX,
          e.clientY,
          `
          <button type="button" class="hud-ctx-item" data-ctx-action="ai-summary">${esc(t(ctxTarget.mode === "view" ? "hud.aiView" : "hud.aiGenerate"))}</button>
          <div class="hud-ctx-sep"></div>
          <button type="button" class="hud-ctx-item" data-ctx-action="note">${esc(noteLabel)}</button>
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
        if (aiSummary?.closeOwner()) {
          e.preventDefault();
          aiSummary.focusOwnerButton();
          return;
        }
        hideCtxMenu();
        if (cardMarks && cardMarks.isNoteModalOpen && cardMarks.isNoteModalOpen()) {
          cardMarks.closeNoteModal();
        }
        if (aiSummary?.isOpen()) {
          aiSummary.close();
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

        if (action === "note") {
          cardMarks?.openNoteModal(target);
          return;
        }
        if (action === "ai-summary") {
          aiSummary?.open(target);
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
      _suppressWaterfallScrollUntil = Date.now() + 450;
      const findOwner = () => document.querySelector(`[${attribute}="${CSS.escape(key)}"]`)?.closest(ownerSelector);
      window.collapseAnim.redraw(findOwner, render, expanded);
    };

    document.body.addEventListener("click", async (e) => {
      if (!e.target.closest("#hud-ctx-menu")) hideCtxMenu();
      const bubble = e.target.closest(".hud-module-bubble");
      if (bubble) { e.stopPropagation(); return openModuleDialog(bubble.dataset); }
      const openArchBtn = e.target.closest("[data-open-archive]");
      if (openArchBtn) {
        await openArchiveViewer();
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

  let _suppressWaterfallScrollUntil = 0;

  function handleOpsWaterfallScroll(listEl) {
    if (!listEl || Date.now() < _suppressWaterfallScrollUntil) return;
    const scrollTop = Number(listEl.scrollTop || 0);
    const clientHeight = Number(listEl.clientHeight || 0);
    const scrollHeight = Number(listEl.scrollHeight || 0);
    if (
      scrollHeight > clientHeight + 8
      && scrollHeight - scrollTop - clientHeight <= 48
      && state.opsHasMoreChats
      && !state.opsLoadingMoreChats
    ) {
      loadMoreChats();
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
      const baseOptions = { lang: state.lang, perChat: true };
      if (state.opsChatLimits && state.opsChatLimits.size > 0) {
        baseOptions.chatLimits = Object.fromEntries(state.opsChatLimits);
      }
      if ((Number(state.opsMaxChats) || 30) > 30) {
        baseOptions.maxChats = Number(state.opsMaxChats);
      }
      const batchOptions = state.lastHudBatchVersion
        ? { ...baseOptions, ifNoneMatch: state.lastHudBatchVersion }
        : baseOptions;
      const batch = await dispatch("hud.batch", batchOptions);
      if (reqEpoch !== _hudStateEpoch) return;
      let sections = batch?.ok ? batch.data : null;
      if (sections && sections.unchanged === true) {
        if (typeof sections.stateVersion === "string" && sections.stateVersion) {
          state.lastHudBatchVersion = sections.stateVersion;
        }
        const wasLoadingMore = state.opsLoadingMoreChats || Boolean(state.opsChatLoadingMore?.size);
        state.opsLoadingMoreChats = false;
        state.opsChatLoadingMore?.clear();
        if (wasLoadingMore) renderOpsGroups();
        syncActivePollTimer();
        syncDockStatus().catch(() => {});
        return;
      }
      if (!sections) {
        state.lastHudBatchVersion = "";
        const replies = await Promise.all([
          dispatch("dashboard.get"),
          dispatch("approvals.list"),
          dispatch("ops.groups", baseOptions),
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
        }
        state.opsGroups = ops.items || [];
        state.opsArchivedCount = Number(ops.archivedCount || 0);
        state.opsHasMoreChats = Boolean(ops.hasMoreChats);
        state.opsChatHasMore = (ops.chatHasMore && typeof ops.chatHasMore === "object") ? ops.chatHasMore : {};
        if (state.opsChatLimits && state.opsChatLimits.size > 0) {
          const activeKeys = new Set();
          for (const g of state.opsGroups) {
            const k = g.chatKey;
            activeKeys.add(k);
          }
          for (const key of Array.from(state.opsChatLimits.keys())) {
            if (!activeKeys.has(key) && !state.opsChatLoadingMore?.has(key)) {
              state.opsChatLimits.delete(key);
            }
          }
        }
      }
      state.opsLoadingMoreChats = false;
      state.opsChatLoadingMore?.clear();

      maybeAutoSwitchProject(state.activeCalls, state.opsGroups);
      renderOpsGroups();
      syncActivePollTimer();
      if (approvals) renderApprovals(approvals.items || []);
    syncDockStatus().catch(() => {});
  }

  const ACTIVE_POLL_MS = 2000;
  let _activePollTimer = null;
  function syncActivePollTimer() {
    const isHidden = typeof document !== "undefined" && Boolean(document.hidden);
    const hasActive = !isHidden && (state.opsGroups || []).some((g) => Boolean(g?.isActive));
    if (hasActive) {
      if (!_activePollTimer && typeof setInterval === "function") {
        _activePollTimer = setInterval(() => {
          if (typeof document !== "undefined" && document.hidden) {
            syncActivePollTimer();
            return;
          }
          pollLoop();
        }, ACTIVE_POLL_MS);
      }
    } else if (_activePollTimer) {
      clearInterval(_activePollTimer);
      _activePollTimer = null;
    }
  }

  let _pushTimer = null;
  let _pushNeedQuota = false;
  let _pushQuotaAll = false;
  const _pushQuotaEngines = new Set();
  const _QUOTA_PUSH_ENGINES = new Set(["codex", "agy", "gemini_web", "gemini_web_2"]);
  function flushPendingQuotaRefresh() {
    if (!_pushNeedQuota) return;
    _pushNeedQuota = false;
    const refreshAll = _pushQuotaAll;
    _pushQuotaAll = false;
    const engines = Array.from(_pushQuotaEngines);
    _pushQuotaEngines.clear();
    if (refreshAll || engines.length === 0) {
      loadDualQuota({ force: false }).catch(() => {});
    } else {
      for (const eng of engines) {
        loadDualQuota({ force: false, engine: eng }).catch(() => {});
      }
    }
  }
  window.__gbOnStateChanged = (payload) => {
    if (payload && payload.reason === "quota") {
      _pushNeedQuota = true;
      const eng = String(payload.engine || "").trim().toLowerCase();
      if (_QUOTA_PUSH_ENGINES.has(eng)) _pushQuotaEngines.add(eng);
      else _pushQuotaAll = true;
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
    applyTheme();
    syncSavedTheme();
    bindEvents();
    bindQuotaEvents();
    cardMarks?.bindEvents();
    applyHudLanguage(state.lang);
    window.addEventListener("storage", (e) => {
      if (e.key === "gb_plus_lang") applyHudLanguage(e.newValue || "zh-CN");
      if (e.key === "gb_plus_theme") applyTheme();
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
        syncActivePollTimer();
        refreshVisible();
        flushPendingQuotaRefresh();
      } else {
        syncActivePollTimer();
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
