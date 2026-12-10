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
      "hud.refreshAllTitle": "刷新执行动态、文件改动与文件树",
      "hud.tabOps": "执行动态",
      "hud.tabTimeline": "文件改动",
      "hud.tabTree": "文件树",
      "hud.noOps": "暂无本地操作记录。Gemini 调用本地工具后会自动按任务归组显示。",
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
      "hud.tlSubtitle": "按任务聚合进度与改动，支持一键回滚",
      "hud.noTimeline": "暂无任务或改动记录。执行任务或修改文件后会自动生成聚合卡片。",
      "hud.tlRefreshed": "任务与时光机已刷新（共 {count} 条）",
      "hud.statusRunning": "执行中",
      "hud.statusDone": "已完成",
      "hud.undoBadge": "撤销快照",
      "hud.filesBadge": "{count} 个文件",
      "hud.stepsBadge": "{done}/{total} 步",
      "hud.moreFiles": " 等 {count} 个文件",
      "hud.taskDetail": "任务详情",
      "hud.detailShort": "详情",
      "hud.restore": "回滚",
      "hud.widenDiff": "宽屏对比",
      "hud.detailSteps": "任务执行步骤",
      "hud.detailReports": "进度上报记录",
      "hud.detailFiles": "涉及文件与改动 Diff",
      "hud.detailNoFiles": "该任务暂无文件改动记录。",
      "hud.diffEmpty": "当前磁盘文件与该任务开始前完全一致，无差异。",
      "hud.diffOld": "旧",
      "hud.diffBefore": "任务前",
      "hud.diffNew": "新",
      "hud.diffCurrent": "当前磁盘",
      "hud.diffNoText": "无文本差异",
      "hud.diffFail": "读取改动详情失败",
      "hud.confirmTitle": "确认回滚任务",
      "hud.confirmRestore": "确认将「{title}」涉及的 {count} 个文件回滚到任务开始前的状态？\n\n回滚前会自动生成一份防悔撤销快照。",
      "hud.conflictTitle": "检测到外部修改冲突",
      "hud.confirmConflict": "以下文件在该任务完成后被外部修改：\n{names}\n\n是否强制覆盖回滚？（仍会自动生成防悔快照）",
      "hud.cancel": "取消",
      "hud.confirm": "确认回滚",
      "hud.confirmForce": "强制覆盖",
      "hud.restoreOk": "已回滚 {count} 个文件{undo}",
      "hud.restoreUndo": "（已生成防悔快照）",
      "hud.restoreFail": "回滚失败",
      "hud.filterPlaceholder": "筛选文件名或路径...",
      "hud.clear": "清空",
      "hud.refresh": "刷新",
      "hud.scanningTree": "正在扫描项目文件树...",
      "hud.treeLoadFail": "加载文件树失败",
      "hud.treeNoMatch": "没有匹配的文件",
      "hud.treeEmpty": "目录为空或无文本文件",
      "hud.treeRefreshed": "文件树已刷新（共 {count} 个文件）",
      "hud.selStats": "已选 {count} 个文件 · 约 {tokens} tokens",
      "hud.lineNums": "行号",
      "hud.copyCtx": "一键复制上下文",
      "hud.assembleFail": "组装上下文失败",
      "hud.copiedCtx": "已复制 {count} 个文件（约 {tokens} tokens）到剪贴板",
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
      "hud.refreshAllTitle": "Refresh operations, file changes, and tree",
      "hud.tabOps": "Activity",
      "hud.tabTimeline": "Changes",
      "hud.tabTree": "Files",
      "hud.noOps": "No local tool operations yet. Calls are grouped by task automatically.",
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
      "hud.tlSubtitle": "Task-grouped progress & atomic rollback",
      "hud.noTimeline": "No tasks or edits yet. Tasks and grouped file edits appear here automatically.",
      "hud.tlRefreshed": "Timeline refreshed ({count} items)",
      "hud.statusRunning": "Running",
      "hud.statusDone": "Done",
      "hud.undoBadge": "Undo",
      "hud.filesBadge": "{count} files",
      "hud.stepsBadge": "{done}/{total} steps",
      "hud.moreFiles": " +{count} more",
      "hud.taskDetail": "Task Details",
      "hud.detailShort": "Details",
      "hud.restore": "Rollback",
      "hud.widenDiff": "Wide Diff",
      "hud.detailSteps": "Execution Steps",
      "hud.detailReports": "Progress Reports",
      "hud.detailFiles": "Touched Files & Diff",
      "hud.detailNoFiles": "No file edits recorded for this task.",
      "hud.diffEmpty": "Current files on disk match the pre-task state with no differences.",
      "hud.diffOld": "Old",
      "hud.diffBefore": "Before",
      "hud.diffNew": "New",
      "hud.diffCurrent": "Current",
      "hud.diffNoText": "No text diff",
      "hud.diffFail": "Failed to load task diff",
      "hud.confirmTitle": "Confirm Task Rollback",
      "hud.confirmRestore": "Roll back {count} file(s) from \"{title}\" to their pre-task state?\n\nAn undo snapshot will be saved automatically.",
      "hud.conflictTitle": "External Modification Detected",
      "hud.confirmConflict": "These files were modified after this task:\n{names}\n\nForce overwrite? (An undo snapshot will still be saved.)",
      "hud.cancel": "Cancel",
      "hud.confirm": "Rollback",
      "hud.confirmForce": "Force Overwrite",
      "hud.restoreOk": "Rolled back {count} file(s){undo}",
      "hud.restoreUndo": " (undo snapshot saved)",
      "hud.restoreFail": "Rollback failed",
      "hud.filterPlaceholder": "Filter file name or path...",
      "hud.clear": "Clear",
      "hud.refresh": "Refresh",
      "hud.scanningTree": "Scanning project file tree...",
      "hud.treeLoadFail": "Failed to load file tree",
      "hud.treeNoMatch": "No matching files",
      "hud.treeEmpty": "Folder is empty or has no text files",
      "hud.treeRefreshed": "File tree refreshed ({count} files)",
      "hud.selStats": "{count} selected · ~{tokens} tokens",
      "hud.lineNums": "Lines",
      "hud.copyCtx": "Copy Context",
      "hud.assembleFail": "Failed to assemble context",
      "hud.copiedCtx": "Copied {count} files (~{tokens} tokens) to clipboard",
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
    tree: [],
    fileIndex: new Map(),
    selectedPaths: new Set(),
    expandedDirs: new Set(),
    filter: "",
    timeline: [],
    expandedCardIds: new Set(),
    collapsedActiveIds: new Set(),
    dockEnabled: true,
    followMinimize: true,
    wideMode: false,
    lastApprovals: [],
    activeCalls: [],
    recentActivity: [],
    opsGroups: [],
    opsArchivedCount: 0,
    tlArchivedCount: 0,
    expandedOpsIds: new Set(),
    collapsedActiveOpsIds: new Set(),
    expandedChatKeys: new Set(),
    collapsedChatKeys: new Set(),
    expandedTlChatKeys: new Set(),
    collapsedTlChatKeys: new Set(),
    lastLatestActivityKey: "",
  };

  const OPS_IDLE_GAP_MS = 10 * 60 * 1000; // 10 min chain-idle gap between adjacent steps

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

  function formatActionLabel(act) {
    const key = String(act || "").trim();
    if (state.lang === "en") return key || "tool";
    return ACTION_ZH[key] ? `${ACTION_ZH[key]}` : (key || "本地操作");
  }

  function parseTsMs(iso) {
    const t = Date.parse(iso || "");
    return Number.isFinite(t) ? t : 0;
  }

  function deriveOpsTitle(steps) {
    const actions = steps.map((s) => String(s.action || ""));
    const uniqLabels = [];
    for (const a of actions) {
      const lbl = formatActionLabel(a);
      if (lbl && !uniqLabels.includes(lbl)) uniqLabels.push(lbl);
    }
    if (!uniqLabels.length) return state.lang === "en" ? "Local Task" : "本地操作任务";
    if (uniqLabels.length === 1) return uniqLabels[0];
    return `${uniqLabels[0]} · ${uniqLabels[1]}${uniqLabels.length > 2 ? (state.lang === "en" ? ` +${uniqLabels.length - 2}` : ` 等 ${uniqLabels.length} 项`) : ""}`;
  }

  function buildOpsGroups(activeCalls, recentActivity) {
    // Normalize active calls + completed activity into unified chronological groups
    // Chain-idle rule: adjacent steps within 10 min on same project+connection stay in the same card regardless of total duration.
    const completed = (recentActivity || []).map((a) => ({
      id: String(a.id || ""),
      action: String(a.action || a.type || ""),
      projectId: String(a.projectId || ""),
      connectionId: String(a.connectionId || ""),
      source: String(a.source || ""),
      status: String(a.status || a.decision || "ok"),
      createdAt: String(a.createdAt || ""),
      ts: parseTsMs(a.createdAt),
      summary: String(a.summary || ""),
      log: String(a.log || ""),
      running: false,
      stoppable: false,
    }));
    const running = (activeCalls || []).map((c) => ({
      id: `live_${c.id}`,
      callId: String(c.id || ""),
      action: String(c.action || ""),
      projectId: String(c.projectId || ""),
      connectionId: String(c.connectionId || ""),
      source: String(c.source || ""),
      status: "running",
      createdAt: String(c.startedAt || new Date().toISOString()),
      ts: parseTsMs(c.startedAt) || Date.now(),
      summary: String(c.summary || ""),
      log: "",
      running: true,
      stoppable: Boolean(c.stoppable),
    }));

    // Merge newest-first
    const all = [...running, ...completed].sort((a, b) => b.ts - a.ts);
    const groups = [];
    for (const item of all) {
      const prev = groups.length ? groups[groups.length - 1] : null;
      const sameScope =
        prev &&
        (!prev.projectId || !item.projectId || prev.projectId === item.projectId) &&
        (!prev.connectionId || !item.connectionId || prev.connectionId === item.connectionId);
      const withinChainGap =
        prev &&
        (prev.isActive || Math.abs(prev.oldestTs - item.ts) <= OPS_IDLE_GAP_MS);
      if (sameScope && withinChainGap) {
        prev.steps.push(item);
        if (item.projectId && !prev.projectId) prev.projectId = item.projectId;
        prev.oldestTs = Math.min(prev.oldestTs, item.ts);
        prev.newestTs = Math.max(prev.newestTs, item.ts);
        if (item.running) prev.isActive = true;
      } else {
        groups.push({
          id: `ops_${item.id || item.ts}`,
          projectId: item.projectId,
          connectionId: item.connectionId,
          isActive: item.running,
          oldestTs: item.ts,
          newestTs: item.ts,
          updatedAt: item.createdAt,
          steps: [item],
        });
      }
    }

    for (const g of groups) {
      // Order steps chronologically (oldest -> newest) inside each card
      g.steps.sort((a, b) => a.ts - b.ts);
      g.updatedAt = g.steps[g.steps.length - 1]?.createdAt || g.updatedAt;
      g.title = deriveOpsTitle(g.steps);
      g.hasError = g.steps.some((s) => /err|fail|deny|denied|cancel/i.test(s.status));
      g.stoppableCall = g.steps.find((s) => s.running && s.stoppable) || null;
    }
    return groups;
  }

  function renderOpsGroups() {
    const allGroups = state.opsGroups || [];
    const groups = state.selectedProjectId
      ? allGroups.filter((g) => !g.projectId || g.projectId === state.selectedProjectId)
      : allGroups;

    const badge = document.getElementById("hud-ops-count");
    if (badge) {
      badge.textContent = String(groups.length);
      badge.classList.toggle("hidden", groups.length === 0);
    }

    const list = document.getElementById("hud-ops-list");
    if (!list) return;
    if (!groups.length) {
      const archBtn = state.opsArchivedCount > 0
        ? `<div style="margin-top:8px;"><button type="button" class="btn btn-secondary btn-xs" data-open-archive="1">${esc(t("hud.viewArchivedBtn", { count: state.opsArchivedCount }))}</button></div>`
        : "";
      list.innerHTML = `<div class="empty-state">${esc(t("hud.noOps"))}${archBtn}</div>`;
      return;
    }

    const buckets = [];
    const bucketMap = new Map();
    for (const g of groups) {
      const key = g.chatKey || g.chatId || (g.chatTitle ? `title:${g.chatTitle}` : "legacy");
      let b = bucketMap.get(key);
      if (!b) {
        b = {
          key,
          chatId: g.chatId || "",
          chatTitle: g.chatTitle || "",
          chatTitleFull: g.chatTitleFull || g.chatTitle || "",
          updatedAt: g.updatedAt || "",
          hasActive: Boolean(g.isActive),
          turns: [],
        };
        bucketMap.set(key, b);
        buckets.push(b);
      }
      if (g.isActive) b.hasActive = true;
      if (!b.chatTitle && g.chatTitle) b.chatTitle = g.chatTitle;
      if (!b.chatTitleFull && (g.chatTitleFull || g.chatTitle)) {
        b.chatTitleFull = g.chatTitleFull || g.chatTitle;
      }
      b.turns.push(g);
    }

    const formatTok = (n) => {
      const v = Number(n || 0);
      if (!Number.isFinite(v) || v <= 0) return "0";
      if (v >= 1000000) return `${(v / 1000000).toFixed(2)}M`;
      if (v >= 1000) return `${(v / 1000).toFixed(1)}k`;
      return String(Math.round(v));
    };

    const formatTokenLine = (tu) => {
      if (!tu || !tu.totalTokens) return "";
      const parts = [];
      if (tu.inputTokens) parts.push(`输入 ${formatTok(tu.inputTokens)}`);
      if (typeof tu.cacheHitPct === "number") parts.push(`缓存命中 ${tu.cacheHitPct}%`);
      else if (tu.cachedInputTokens) parts.push(`缓存 ${formatTok(tu.cachedInputTokens)}`);
      if (tu.outputTokens) parts.push(`输出 ${formatTok(tu.outputTokens)}`);
      if (tu.reasoningTokens) parts.push(`思考 ${formatTok(tu.reasoningTokens)}`);
      return `${formatTok(tu.totalTokens)} tok${parts.length ? `（${parts.join(" · ")}）` : ""}`;
    };

    const formatQuotaLine = (qa) => {
      if (!qa || typeof qa !== "object") return "";
      const segs = [];
      const codexParts = [];
      if (typeof qa.codex5h === "number") codexParts.push(`5h ${qa.codex5h}%`);
      if (typeof qa.codex7d === "number") codexParts.push(`7d ${qa.codex7d}%`);
      if (codexParts.length) segs.push(`Codex ${codexParts.join(" / ")}`);
      const agyParts = [];
      if (typeof qa.agy5h === "number") agyParts.push(`5h ${qa.agy5h}%`);
      if (typeof qa.agy7d === "number") agyParts.push(`7d ${qa.agy7d}%`);
      if (agyParts.length) segs.push(`AGY ${agyParts.join(" / ")}`);
      return segs.length ? `剩余余量：${segs.join(" | ")}` : "";
    };

    const buildTurnUsageTooltip = (u) => {
      if (!u || typeof u !== "object") return "";
      const lines = [];
      const byEng = u.byEngine || {};
      const engKeys = Object.keys(byEng);
      for (const ek of engKeys) {
        const eb = byEng[ek];
        if (!eb) continue;
        const label = ek === "codex" ? "Codex" : ek === "agy" ? "AGY" : ek.toUpperCase();
        const tLine = formatTokenLine(eb);
        if (tLine) lines.push(`${label}：${tLine}`);
      }
      if (!lines.length) {
        const tLine = formatTokenLine(u);
        if (tLine) lines.push(`Token：${tLine}`);
      }
      const qLine = formatQuotaLine(u.quotaAfter);
      if (qLine) lines.push(qLine);
      return lines.join("\n");
    };

    const buildStepTooltip = (st) => {
      const lines = [];
      const base = String(st.summary || st.action || "").trim();
      if (base) lines.push(base);
      if (st.tokenUsage && st.tokenUsage.totalTokens) {
        lines.push(`Token：${formatTokenLine(st.tokenUsage)}`);
      }
      if (st.quotaAfter) {
        const qLine = formatQuotaLine(st.quotaAfter);
        if (qLine) lines.push(qLine);
      }
      if (st.action === "agent_job_status" && st.jobRef) {
        const ref = st.jobRef;
        const engLabel = ref.engine === "codex" ? "Codex" : ref.engine === "agy" ? "AGY" : (ref.engine || "");
        const head = [engLabel, ref.model || ref.effort, ref.status].filter(Boolean).join(" · ");
        if (head) lines.push(`关联任务：${head}`);
        if (ref.tokenUsage && ref.tokenUsage.totalTokens) {
          lines.push(`任务累计：${formatTokenLine(ref.tokenUsage)}`);
        }
        if (ref.quotaAfter) {
          const qLine = formatQuotaLine(ref.quotaAfter);
          if (qLine) lines.push(qLine);
        }
        lines.push("本步为本机状态查询（0 额外模型 Token）");
      }
      return lines.join("\n");
    };

    const renderTurnCard = (g, isLatestTurn = false) => {
      const active = Boolean(g.isActive);
      const defaultOpen = active || Boolean(isLatestTurn);
      const expanded = defaultOpen
        ? !state.collapsedActiveOpsIds.has(g.id)
        : state.expandedOpsIds.has(g.id);
      const statusPill = active
        ? `<span class="pill warn">🔄 ${esc(t("hud.statusRunning"))}</span>`
        : g.hasError
          ? `<span class="pill warn">${esc(t("hud.opsFailed"))}</span>`
          : `<span class="pill ok">${esc(t("hud.statusDone"))}</span>`;
      const steps = g.steps || [];
      const countPill = `<span class="pill">${esc(t("hud.opsCountBadge", { count: steps.length }))}</span>`;
      const filesPill = g.fileCount
        ? `<span class="pill">${esc(t("hud.filesBadge", { count: g.fileCount }))}</span>`
        : "";

      const reversedSteps = steps.map((st, idx) => ({ st, idx })).reverse();
      const expandedBody = expanded
        ? `<div class="tl-active-steps">${reversedSteps
            .map(({ st, idx }) => {
              const icon = st.running ? "🔄" : /err|fail|deny|denied|cancel|expired|interrupted/i.test(st.status) ? "⚠️" : "✅";
              const rawSummary = String(st.summary || "");
              const engMatch = rawSummary.match(/^\[(Codex|AGY)\s*·\s*([^\]]+)\]\s*(.*)$/);
              const actionLabel = formatActionLabel(st.action);
              let labelHtml = "";
              if (engMatch) {
                const engClass = engMatch[1] === "Codex" ? "eng-codex" : "eng-agy";
                const rest = engMatch[3] ? ` · ${engMatch[3].slice(0, 48)}` : "";
                labelHtml = `<span class="ops-engine-tag ${engClass}">${esc(engMatch[1])} · ${esc(engMatch[2])}</span>${esc(actionLabel)}${esc(rest)}`;
              } else {
                let cleanSummary = rawSummary.trim();
                if (actionLabel && cleanSummary.startsWith(actionLabel)) {
                  cleanSummary = cleanSummary.slice(actionLabel.length).replace(/^[\s·:\-—]+/, "");
                }
                const brief = cleanSummary ? ` · ${cleanSummary.slice(0, 60)}` : "";
                labelHtml = `${esc(actionLabel)}${esc(brief)}`;
              }
              const stepTip = buildStepTooltip(st);
              return `
              <div class="ops-step-row" title="${esc(stepTip)}">
                <span class="ops-step-idx">${idx + 1}.</span>
                <span>${icon}</span>
                <span class="ops-step-name">${labelHtml}</span>
                <span class="ops-step-time">${esc(formatLocalTime(st.createdAt).slice(11, 16))}</span>
              </div>`;
            })
            .join("")}</div>`
        : "";

      const collapsedPreview = !expanded && steps.length
        ? `<div class="tl-card-files">${esc(
            steps
              .slice(-3)
              .map((s) => formatActionLabel(s.action))
              .join(" → ")
          )}</div>`
        : "";

      const usageTip = buildTurnUsageTooltip(g.usageSummary);
      const baseTitleTip = g.turnPrompt || g.title;
      const titleTooltip = usageTip ? `${baseTitleTip}\n${usageTip}` : baseTitleTip;
      const orgKey = g.orgKey || g.turnId || g.id;
      const actIds = steps.map((s) => s.id).filter(Boolean).join(",");
      const cpIds = (g.checkpointIds || []).join(",");

      return `
      <div class="tl-card${active ? " is-active" : ""}${expanded ? " is-expanded" : ""}" data-ops-toggle="${esc(g.id)}" data-ops-default-open="${defaultOpen ? "1" : "0"}" data-ctx-card-key="${esc(orgKey)}" data-ctx-card-id="${esc(g.id)}" data-ctx-card-title="${esc(g.title)}" data-ctx-turn-id="${esc(g.turnId || "")}" data-ctx-chat-id="${esc(g.chatId || "")}" data-ctx-act-ids="${esc(actIds)}" data-ctx-cp-ids="${esc(cpIds)}">
        <div class="tl-card-head">
          <span class="tl-card-chevron" aria-hidden="true"><svg viewBox="0 0 12 12"><path d="M3 1.8 L10 6 L3 10.2 Z" fill="currentColor"/></svg></span>
          <div class="tl-card-title" title="${esc(titleTooltip)}">${esc(g.title)}</div>
          <span class="tl-card-time">${esc(formatLocalTime(g.updatedAt))}</span>
        </div>
        <div class="tl-card-badges">
          ${statusPill}
          ${countPill}
          ${filesPill}
          <span class="tl-card-inline-actions">
            ${g.stoppableCall ? `<button type="button" class="btn btn-danger-soft btn-xs" data-hud-stop-call="${esc(g.stoppableCall.callId)}">${state.lang === "en" ? "Stop" : "停止"}</button>` : ""}
            <button type="button" class="btn btn-secondary btn-xs" data-ops-detail="${esc(g.id)}">${esc(t("hud.detailShort"))}</button>
          </span>
        </div>
        ${expandedBody}
        ${collapsedPreview}
      </div>`;
    };

    list.innerHTML = buckets
      .map((b, idx) => {
        const defaultOpen = idx === 0 || b.hasActive;
        const chatExpanded = defaultOpen
          ? !state.collapsedChatKeys.has(b.key)
          : state.expandedChatKeys.has(b.key);
        const displayTitle = b.chatTitle || t("hud.otherChatGroup");
        const fullTitle = b.chatTitleFull || displayTitle;
        const metaText = `${t("hud.turnsBadge", { count: b.turns.length })} · ${formatLocalTime(b.updatedAt)}`;
        const allActIds = b.turns.flatMap((x) => (x.steps || []).map((s) => s.id).filter(Boolean)).join(",");
        const allCpIds = b.turns.flatMap((x) => x.checkpointIds || []).join(",");
        return `
      <div class="ops-chat-group${chatExpanded ? " is-expanded" : ""}${b.hasActive ? " is-active" : ""}">
        <div class="ops-chat-head" data-chat-toggle="${esc(b.key)}" data-chat-default-open="${defaultOpen ? "1" : "0"}" data-ctx-chat-key="${esc(b.key)}" data-ctx-chat-id="${esc(b.chatId)}" data-ctx-chat-title="${esc(fullTitle)}" data-ctx-act-ids="${esc(allActIds)}" data-ctx-cp-ids="${esc(allCpIds)}">
          <span class="ops-chat-chevron" aria-hidden="true"><svg viewBox="0 0 12 12"><path d="M3 1.8 L10 6 L3 10.2 Z" fill="currentColor"/></svg></span>
          <div class="ops-chat-title" title="${esc(fullTitle)}">${esc(displayTitle)}</div>
          <span class="ops-chat-meta">${esc(metaText)}</span>
        </div>
        ${chatExpanded ? `<div class="ops-chat-body">${b.turns.map((turn, tIdx) => renderTurnCard(turn, idx === 0 && tIdx === 0)).join("")}</div>` : ""}
      </div>`;
      })
      .join("");
  }

  async function openOpsDetail(groupId) {
    const bridge = api();
    if (bridge && bridge.open_task_detail) {
      try {
        const res = await bridge.open_task_detail(groupId);
        if (res && res.ok) return;
        if (res && res.error) toast(res.error, true);
      } catch (err) {
        toast(String(err), true);
      }
    }
  }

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
    document.documentElement.lang = state.lang;
    document.querySelectorAll("[data-i18n]").forEach((el) => {
      const k = el.getAttribute("data-i18n");
      if (k) el.textContent = t(k);
    });
    document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
      const k = el.getAttribute("data-i18n-placeholder");
      if (k) el.setAttribute("placeholder", t(k));
    });
    document.querySelectorAll("[data-i18n-title]").forEach((el) => {
      const k = el.getAttribute("data-i18n-title");
      if (k) el.setAttribute("title", t(k));
    });
    renderWidthToggle();
    updateSelectionStats();
    renderApprovals(state.lastApprovals);
    renderTimeline();
    renderTree();
    syncDockStatus();
  }

  function renderWidthToggle() {
    document.querySelectorAll("[data-width-mode]").forEach((chip) => {
      const isWideChip = chip.dataset.widthMode === "wide";
      chip.classList.toggle("active", isWideChip === state.wideMode);
    });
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

  function formatLocalTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function shortFileName(pathStr) {
    const parts = String(pathStr || "").split(/[\\/]/);
    return parts[parts.length - 1] || pathStr;
  }

  function summarizeFiles(files) {
    if (!files || !files.length) return "";
    const names = files.map(shortFileName);
    if (names.length <= 2) return names.join(", ");
    return `${names.slice(0, 2).join(", ")}${t("hud.moreFiles", { count: names.length })}`;
  }

  function applyThemeFromStorage() {
    try {
      const saved = localStorage.getItem("gb_plus_theme") || "light";
      if (saved === "light") document.documentElement.removeAttribute("data-theme");
      else document.documentElement.dataset.theme = saved;
    } catch (_) {}
  }

  async function loadProjects() {
    const res = await dispatch("dashboard.get");
    const projs = (res.ok && res.data && res.data.projects) || [];
    state.projects = projs;
    const sel = document.getElementById("hud-proj");
    if (!projs.length) {
      sel.innerHTML = `<option value="">${esc(t("hud.noProjOpt"))}</option>`;
      state.selectedProjectId = "";
      document.getElementById("hud-tree").innerHTML = `<div class="empty-state">${esc(t("hud.noProjBody"))}</div>`;
      return;
    }
    if (!state.selectedProjectId || !projs.some((p) => p.id === state.selectedProjectId)) {
      const def = projs.find((p) => p.isDefault) || projs[0];
      state.selectedProjectId = def.id;
    }
    sel.innerHTML = projs
      .map((p) => `<option value="${esc(p.id)}"${p.id === state.selectedProjectId ? " selected" : ""}>${esc(p.id)}</option>`)
      .join("");
    renderApprovals((res.ok && res.data && res.data.approvals) || []);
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

  function indexTree(nodes) {
    for (const n of nodes || []) {
      if (n.type === "file") {
        state.fileIndex.set(n.relPath, n);
      } else if (n.children) {
        indexTree(n.children);
      }
    }
  }

  function collectDirFiles(node, out = []) {
    for (const ch of node.children || []) {
      if (ch.type === "file") out.push(ch.relPath);
      else collectDirFiles(ch, out);
    }
    return out;
  }

  function filterNodes(nodes, kw) {
    if (!kw) return nodes;
    const low = kw.toLowerCase();
    const res = [];
    for (const n of nodes || []) {
      if (n.type === "file") {
        if (n.relPath.toLowerCase().includes(low)) res.push(n);
      } else {
        const kids = filterNodes(n.children || [], kw);
        if (kids.length) res.push({ ...n, children: kids });
      }
    }
    return res;
  }

  function renderTreeNodes(nodes) {
    return (nodes || [])
      .map((n) => {
        if (n.type === "dir") {
          const collapsed = !state.filter && !state.expandedDirs.has(n.relPath);
          const dirFiles = collectDirFiles(n);
          const allSel = dirFiles.length > 0 && dirFiles.every((p) => state.selectedPaths.has(p));
          return `
        <div class="tree-dir">
          <div class="tree-dir-head" data-toggle-dir="${esc(n.relPath)}">
            <span class="tree-caret">${collapsed ? "▸" : "▾"}</span>
            <input type="checkbox" data-dir-chk="${esc(n.relPath)}" ${allSel ? "checked" : ""} />
            <span>${esc(n.name)}</span>
          </div>
          <div class="tree-children${collapsed ? " collapsed" : ""}">
            ${renderTreeNodes(n.children)}
          </div>
        </div>`;
        }
        const checked = state.selectedPaths.has(n.relPath);
        return `
      <label class="tree-file" title="${esc(n.relPath)}">
        <input type="checkbox" data-file-chk="${esc(n.relPath)}" ${checked ? "checked" : ""} />
        <span class="tree-file-name">${esc(n.name)}</span>
        <span class="tree-file-tok">~${fmtTok(n.approxTokens || 0)}</span>
      </label>`;
      })
      .join("");
  }

  function updateSelectionStats() {
    let totalTok = 0;
    for (const p of state.selectedPaths) {
      const f = state.fileIndex.get(p);
      if (f) totalTok += f.approxTokens || 0;
    }
    const count = state.selectedPaths.size;
    document.getElementById("hud-sel-stats").textContent = t("hud.selStats", { count, tokens: fmtTok(totalTok) });
    document.getElementById("btn-copy-ctx").disabled = count === 0;
  }

  function renderTree() {
    const wrap = document.getElementById("hud-tree");
    const filtered = filterNodes(state.tree, state.filter);
    if (!filtered.length) {
      wrap.innerHTML = `<div class="empty-state">${esc(state.filter ? t("hud.treeNoMatch") : t("hud.treeEmpty"))}</div>`;
    } else {
      wrap.innerHTML = renderTreeNodes(filtered);
    }
    updateSelectionStats();
  }

  let _treeReqSeq = 0;

  async function loadTree() {
    if (!state.selectedProjectId) return;
    const reqSeq = ++_treeReqSeq;
    const projId = state.selectedProjectId;
    const wrap = document.getElementById("hud-tree");
    wrap.innerHTML = `<div class="empty-state">${esc(t("hud.scanningTree"))}</div>`;
    const res = await dispatch("hud.tree", { projectId: projId });
    if (reqSeq !== _treeReqSeq) return;
    if (!res.ok) {
      wrap.innerHTML = `<div class="empty-state">${esc(res.error?.message || t("hud.treeLoadFail"))}</div>`;
      return;
    }
    state.tree = (res.data && res.data.tree) || [];
    state.fileIndex.clear();
    indexTree(state.tree);
    for (const p of Array.from(state.selectedPaths)) {
      if (!state.fileIndex.has(p)) state.selectedPaths.delete(p);
    }
    renderTree();
  }

  function renderTimeline() {
    const allItems = state.timeline || [];
    const items = state.selectedProjectId
      ? allItems.filter((c) => !c.project || c.project === state.selectedProjectId)
      : allItems;
    const badge = document.getElementById("hud-tl-count");
    if (badge) {
      badge.textContent = String(items.length);
      badge.classList.toggle("hidden", items.length === 0);
    }

    const list = document.getElementById("hud-tl-list");
    if (!list) return;
    if (!items.length) {
      const archBtn = state.tlArchivedCount > 0
        ? `<div style="margin-top:8px;"><button type="button" class="btn btn-secondary btn-xs" data-open-archive="1">${esc(t("hud.viewArchivedBtn", { count: state.tlArchivedCount }))}</button></div>`
        : "";
      list.innerHTML = `<div class="empty-state">${esc(t("hud.noTimeline"))}${archBtn}</div>`;
      return;
    }

    const buckets = [];
    const bucketMap = new Map();
    for (const card of items) {
      const key = card.chatKey || card.chatId || (card.chatTitle ? `title:${card.chatTitle}` : "legacy");
      let b = bucketMap.get(key);
      if (!b) {
        b = {
          key,
          chatId: card.chatId || "",
          chatTitle: card.chatTitle || "",
          chatTitleFull: card.chatTitleFull || card.chatTitle || "",
          updatedAt: card.updatedAt || card.createdAt || "",
          hasActive: Boolean(card.isActive),
          turns: [],
          fileSet: new Set(),
        };
        bucketMap.set(key, b);
        buckets.push(b);
      }
      if (card.isActive) b.hasActive = true;
      if (!b.chatTitle && card.chatTitle) b.chatTitle = card.chatTitle;
      if (!b.chatTitleFull && (card.chatTitleFull || card.chatTitle)) {
        b.chatTitleFull = card.chatTitleFull || card.chatTitle;
      }
      for (const f of card.files || []) b.fileSet.add(f);
      b.turns.push(card);
    }

    const iconMap = { completed: "✅", in_progress: "🔄", pending: "⬜" };
    const renderTlCard = (card, isLatestCard = false) => {
      const active = Boolean(card.isActive);
      const isUndo = card.status === "undo";
      const stats = card.stats || { total: 0, completed: 0, percent: 0 };
      const todos = card.todos || [];
      const reports = card.reports || [];
      const files = card.files || [];
      const fileSummary = summarizeFiles(files);

      const statusPill = active
        ? `<span class="pill warn">🔄 ${esc(t("hud.statusRunning"))}</span>`
        : isUndo
          ? `<span class="pill ok">${esc(t("hud.undoBadge"))}</span>`
          : `<span class="pill ok">${esc(t("hud.statusDone"))}</span>`;

      const stepsPill = stats.total
        ? `<span class="pill">${esc(t("hud.stepsBadge", { done: stats.completed, total: stats.total }))}</span>`
        : "";
      const filesPill = files.length
        ? `<span class="pill">${esc(t("hud.filesBadge", { count: files.length }))}</span>`
        : "";

      const defaultOpen = active || Boolean(isLatestCard);
      const expanded = defaultOpen
        ? !state.collapsedActiveIds.has(card.id)
        : state.expandedCardIds.has(card.id);

      let expandedBody = "";
      if (expanded) {
        const progHtml = stats.total
          ? `<div class="progress-track"><div class="progress-fill" style="width:${stats.percent}%"></div></div>`
          : "";
        const stepsHtml = todos.length
          ? `<div class="tl-active-steps">${todos
              .map(
                (item) => `
                <div class="hud-todo-item status-${esc(item.status || "pending")}">
                  <span class="hud-todo-icon">${iconMap[item.status] || "⬜"}</span>
                  <span class="hud-todo-text">${esc(item.content || "")}</span>
                </div>`
              )
              .join("")}</div>`
          : "";
        const repHtml = reports.length
          ? `<div class="tl-latest-report">${reports[0].phase ? `<strong>[${esc(reports[0].phase)}]</strong> ` : ""}${esc(reports[0].message || "")}</div>`
          : "";
        const filesDetailHtml = files.length
          ? `<div class="tl-expanded-files">${files
              .map((fp) => `<div class="tl-expanded-file-row" title="${esc(fp)}">${esc(shortFileName(fp))}</div>`)
              .join("")}</div>`
          : "";
        expandedBody = `${progHtml}${stepsHtml}${repHtml}${filesDetailHtml}`;
      }

      const orgKey = card.orgKey || card.turnId || card.id;
      const cpIds = (card.checkpointIds || []).join(",");
      const titleTooltip = card.turnPrompt || card.title || "";

      return `
      <div class="tl-card${active ? " is-active" : ""}${expanded ? " is-expanded" : ""}" data-tl-toggle="${esc(card.id)}" data-tl-default-open="${defaultOpen ? "1" : "0"}" data-ctx-card-key="${esc(orgKey)}" data-ctx-card-id="${esc(card.id)}" data-ctx-card-title="${esc(card.title || "")}" data-ctx-turn-id="${esc(card.turnId || "")}" data-ctx-chat-id="${esc(card.chatId || "")}" data-ctx-cp-ids="${esc(cpIds)}">
        <div class="tl-card-head">
          <span class="tl-card-chevron" aria-hidden="true"><svg viewBox="0 0 12 12"><path d="M3 1.8 L10 6 L3 10.2 Z" fill="currentColor"/></svg></span>
          <div class="tl-card-title" title="${esc(titleTooltip)}">${esc(card.title || "")}</div>
          <span class="tl-card-time">${esc(formatLocalTime(card.updatedAt || card.createdAt || ""))}</span>
        </div>
        <div class="tl-card-badges">
          ${statusPill}
          ${stepsPill}
          ${filesPill}
          <span class="tl-card-inline-actions">
            ${card.canRollback ? `<button type="button" class="btn btn-danger-soft btn-xs" data-tl-restore="${esc(card.id)}">${esc(t("hud.restore"))}</button>` : ""}
            <button type="button" class="btn btn-secondary btn-xs" data-tl-detail="${esc(card.id)}">${esc(t("hud.detailShort"))}</button>
          </span>
        </div>
        ${expandedBody}
        ${!expanded && fileSummary ? `<div class="tl-card-files" title="${esc(files.join("\n"))}">${esc(fileSummary)}</div>` : ""}
      </div>`;
    };

    list.innerHTML = buckets
      .map((b, idx) => {
        const defaultOpen = idx === 0 || b.hasActive;
        const chatExpanded = defaultOpen
          ? !state.collapsedTlChatKeys.has(b.key)
          : state.expandedTlChatKeys.has(b.key);
        const displayTitle = b.chatTitle || t("hud.otherChatGroup");
        const fullTitle = b.chatTitleFull || displayTitle;
        const filesCount = b.fileSet.size;
        const metaParts = [t("hud.turnsBadge", { count: b.turns.length })];
        if (filesCount > 0) metaParts.push(t("hud.filesBadge", { count: filesCount }));
        metaParts.push(formatLocalTime(b.updatedAt));
        const allCpIds = b.turns.flatMap((x) => x.checkpointIds || []).join(",");
        return `
      <div class="ops-chat-group${chatExpanded ? " is-expanded" : ""}${b.hasActive ? " is-active" : ""}">
        <div class="ops-chat-head" data-tl-chat-toggle="${esc(b.key)}" data-chat-default-open="${defaultOpen ? "1" : "0"}" data-ctx-chat-key="${esc(b.key)}" data-ctx-chat-id="${esc(b.chatId)}" data-ctx-chat-title="${esc(fullTitle)}" data-ctx-cp-ids="${esc(allCpIds)}">
          <span class="ops-chat-chevron" aria-hidden="true"><svg viewBox="0 0 12 12"><path d="M3 1.8 L10 6 L3 10.2 Z" fill="currentColor"/></svg></span>
          <div class="ops-chat-title" title="${esc(fullTitle)}">${esc(displayTitle)}</div>
          <span class="ops-chat-meta">${esc(metaParts.join(" · "))}</span>
        </div>
        ${chatExpanded ? `<div class="ops-chat-body">${b.turns.map((card, cIdx) => renderTlCard(card, idx === 0 && cIdx === 0)).join("")}</div>` : ""}
      </div>`;
      })
      .join("");
  }

  async function loadTimeline() {
    const res = await dispatch("timeline.get", { limit: 40 });
    if (res.ok && res.data) {
      state.timeline = res.data.items || [];
      state.tlArchivedCount = Number(res.data.archivedCount || 0);
      renderTimeline();
    }
  }

  function renderSideBySideDiff(diffItems) {
    if (!diffItems || !diffItems.length) {
      return `<div class="empty-state">${esc(t("hud.diffEmpty"))}</div>`;
    }
    return diffItems
      .map((entry) => {
        const raw = entry.diff || "";
        const lines = raw.split(/\r?\n/);
        let leftNo = 0;
        let rightNo = 0;
        const rows = [];
        let delBuf = [];
        let addBuf = [];

        const flushBuf = () => {
          const maxLen = Math.max(delBuf.length, addBuf.length);
          for (let i = 0; i < maxLen; i++) {
            const l = delBuf[i];
            const r = addBuf[i];
            rows.push(
              `<tr>` +
                `<td class="sbs-ln">${l ? l.ln : ""}</td>` +
                `<td class="${l ? "sbs-del" : ""}">${l ? esc(l.text) : ""}</td>` +
                `<td class="sbs-ln">${r ? r.ln : ""}</td>` +
                `<td class="${r ? "sbs-add" : ""}">${r ? esc(r.text) : ""}</td>` +
              `</tr>`,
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
            rows.push(
              `<tr>` +
                `<td class="sbs-ln">${leftNo++}</td><td>${esc(line.slice(1))}</td>` +
                `<td class="sbs-ln">${rightNo++}</td><td>${esc(line.slice(1))}</td>` +
              `</tr>`,
            );
          }
        }
        flushBuf();

        return `
      <div class="sbs-file-title">${esc(entry.name || entry.path || "")} <span class="muted">(${esc(entry.status || "modified")})</span></div>
      <table class="sbs-table">
        <thead><tr><th class="sbs-ln">${esc(t("hud.diffOld"))}</th><th>${esc(t("hud.diffBefore"))}</th><th class="sbs-ln">${esc(t("hud.diffNew"))}</th><th>${esc(t("hud.diffCurrent"))}</th></tr></thead>
        <tbody>${rows.join("") || `<tr><td colspan="4" class="muted">${esc(t("hud.diffNoText"))}</td></tr>`}</tbody>
      </table>`;
      })
      .join("");
  }

  async function openTaskDetail(cardId) {
    const bridge = api();
    if (bridge && bridge.open_task_detail) {
      try {
        const res = await bridge.open_task_detail(cardId);
        if (res && res.ok) return;
      } catch (_err) {
        // Fallback to in-HUD drawer below
      }
    }
    const card = state.timeline.find((c) => c.id === cardId);
    if (!card) return;
    const panel = document.getElementById("hud-detail-panel");
    const titleEl = document.getElementById("hud-detail-title");
    const bodyEl = document.getElementById("hud-detail-body");
    titleEl.textContent = card.title || t("hud.taskDetail");
    titleEl.title = card.title || "";

    const iconMap = { completed: "✅", in_progress: "🔄", pending: "⬜" };
    const sections = [];

    if (card.todos && card.todos.length) {
      sections.push(`
        <div class="detail-section">
          <div class="detail-section-title">${esc(t("hud.detailSteps"))} (${card.stats?.completed || 0}/${card.stats?.total || card.todos.length})</div>
          <div class="hud-todo-list">
            ${card.todos
              .map(
                (item) => `
              <div class="hud-todo-item status-${esc(item.status || "pending")}">
                <span class="hud-todo-icon">${iconMap[item.status] || "⬜"}</span>
                <span class="hud-todo-text">${esc(item.content || "")}</span>
              </div>`
              )
              .join("")}
          </div>
        </div>
      `);
    }

    if (card.reports && card.reports.length) {
      sections.push(`
        <div class="detail-section">
          <div class="detail-section-title">${esc(t("hud.detailReports"))}</div>
          <div class="hud-todo-list">
            ${card.reports
              .slice(0, 8)
              .map(
                (r) => `
              <div class="hud-report-item">
                <div style="display:flex;justify-content:space-between;gap:6px;">
                  <strong>${esc(r.phase || "Update")}</strong>
                  <span class="muted" style="font-size:10px;">${esc(formatLocalTime(r.createdAt || ""))}</span>
                </div>
                <div>${esc(r.message || "")}</div>
              </div>`
              )
              .join("")}
          </div>
        </div>
      `);
    }

    let diffHtml = `<div class="empty-state">${esc(t("hud.detailNoFiles"))}</div>`;
    if (card.checkpointIds && card.checkpointIds.length) {
      const res = await dispatch("timeline.diff", { checkpointIds: card.checkpointIds });
      if (!res.ok) {
        diffHtml = `<div class="empty-state">${esc(res.error?.message || t("hud.diffFail"))}</div>`;
      } else {
        diffHtml = renderSideBySideDiff((res.data && res.data.diffs) || []);
      }
    }

    sections.push(`
      <div class="detail-section">
        <div class="detail-section-title">${esc(t("hud.detailFiles"))} (${card.fileCount || 0})</div>
        ${diffHtml}
      </div>
    `);

    bodyEl.innerHTML = sections.join("");
    panel.classList.remove("hidden");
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

  function findDirNode(nodes, relPath) {
    for (const n of nodes || []) {
      if (n.type === "dir") {
        if (n.relPath === relPath) return n;
        const found = findDirNode(n.children, relPath);
        if (found) return found;
      }
    }
    return null;
  }

  function bindEvents() {
    document.querySelectorAll(".hud-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        const tab = btn.dataset.hudTab;
        document.querySelectorAll(".hud-tab").forEach((b) => b.classList.toggle("active", b === btn));
        document.querySelectorAll(".hud-pane").forEach((p) => p.classList.toggle("active", p.id === `hud-pane-${tab}`));
        if (tab === "timeline") loadTimeline();
      });
    });

    document.getElementById("hud-proj").addEventListener("change", (e) => {
      state.selectedProjectId = e.target.value;
      state.selectedPaths.clear();
      state.expandedDirs.clear();
      renderOpsGroups();
      renderTimeline();
      loadTree();
    });

    document.getElementById("hud-filter").addEventListener("input", (e) => {
      state.filter = e.target.value.trim();
      renderTree();
    });

    document.getElementById("btn-tree-clear").addEventListener("click", () => {
      state.selectedPaths.clear();
      renderTree();
    });

    document.getElementById("btn-tree-refresh").addEventListener("click", async () => {
      await loadProjects();
      await loadTree();
      toast(t("hud.treeRefreshed", { count: state.fileIndex.size }));
    });

    const opsDetailClose = document.getElementById("btn-ops-detail-close");
    if (opsDetailClose) {
      opsDetailClose.addEventListener("click", () => {
        document.getElementById("hud-ops-detail-panel")?.classList.add("hidden");
      });
    }

    const refreshAllBtn = document.getElementById("btn-hud-refresh");
    if (refreshAllBtn) {
      refreshAllBtn.addEventListener("click", async () => {
        await Promise.all([loadTimeline(), loadTree(), pollLoop(), loadDualQuota(true)]);
        toast(t("hud.tlRefreshed", { count: state.timeline.length }));
      });
    }

    document.getElementById("btn-copy-ctx").addEventListener("click", async () => {
      const paths = Array.from(state.selectedPaths);
      if (!paths.length) return;
      const includeLineNumbers = document.getElementById("chk-line-nums").checked;
      const res = await dispatch("hud.assemble", {
        projectId: state.selectedProjectId,
        paths,
        includeLineNumbers,
      });
      if (!res.ok) return toast(res.error?.message || t("hud.assembleFail"), true);
      const copyRes = await api().copy_text(res.data.markdown || "");
      if (copyRes && copyRes.ok) {
        toast(t("hud.copiedCtx", { count: res.data.fileCount, tokens: fmtTok(res.data.approxTokens) }));
      } else {
        toast(t("hud.copyFail"), true);
      }
    });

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
    const setWideMode = async (wide) => {
      const bridge = api();
      if (!bridge || !bridge.hud_resize) return;
      state.wideMode = Boolean(wide);
      await bridge.hud_resize(state.wideMode ? 760 : 340);
      renderWidthToggle();
    };
    const widenBtn = document.getElementById("btn-detail-widen");
    if (widenBtn) widenBtn.addEventListener("click", () => setWideMode(!state.wideMode));
    const closeDetBtn = document.getElementById("btn-detail-close");
    if (closeDetBtn) {
      closeDetBtn.addEventListener("click", () => {
        document.getElementById("hud-detail-panel").classList.add("hidden");
      });
    }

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
      const listEl = !cardEl && !chatEl ? e.target.closest("#hud-ops-list, #hud-tl-list") : null;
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
          actIds: (cardEl.dataset.ctxActIds || "").split(",").filter(Boolean),
          cpIds: (cardEl.dataset.ctxCpIds || "").split(",").filter(Boolean),
        };
        showCtxMenu(
          e.clientX,
          e.clientY,
          `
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
      if (e.key === "Escape") hideCtxMenu();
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

    document.body.addEventListener("change", (e) => {
      const fChk = e.target.closest("[data-file-chk]");
      if (fChk) {
        const p = fChk.dataset.fileChk;
        if (fChk.checked) state.selectedPaths.add(p);
        else state.selectedPaths.delete(p);
        updateSelectionStats();
        return;
      }
      const dChk = e.target.closest("[data-dir-chk]");
      if (dChk) {
        e.stopPropagation();
        const node = findDirNode(state.tree, dChk.dataset.dirChk);
        if (node) {
          const files = collectDirFiles(node);
          for (const f of files) {
            if (dChk.checked) state.selectedPaths.add(f);
            else state.selectedPaths.delete(f);
          }
          renderTree();
        }
      }
    });

    document.body.addEventListener("click", async (e) => {
      if (!e.target.closest("#hud-ctx-menu")) hideCtxMenu();
      const openArchBtn = e.target.closest("[data-open-archive]");
      if (openArchBtn) {
        await openArchiveViewer();
        return;
      }
      if (e.target.matches("[data-dir-chk]")) return;
      const dirHead = e.target.closest("[data-toggle-dir]");
      if (dirHead) {
        const p = dirHead.dataset.toggleDir;
        if (state.expandedDirs.has(p)) state.expandedDirs.delete(p);
        else state.expandedDirs.add(p);
        renderTree();
        return;
      }

      const tlChatToggle = e.target.closest("[data-tl-chat-toggle]");
      if (tlChatToggle) {
        const key = tlChatToggle.dataset.tlChatToggle;
        const defaultOpen = tlChatToggle.dataset.chatDefaultOpen === "1";
        if (defaultOpen) {
          if (state.collapsedTlChatKeys.has(key)) state.collapsedTlChatKeys.delete(key);
          else state.collapsedTlChatKeys.add(key);
        } else {
          if (state.expandedTlChatKeys.has(key)) state.expandedTlChatKeys.delete(key);
          else state.expandedTlChatKeys.add(key);
        }
        renderTimeline();
        return;
      }

      const chatToggle = e.target.closest("[data-chat-toggle]");
      if (chatToggle) {
        const key = chatToggle.dataset.chatToggle;
        const defaultOpen = chatToggle.dataset.chatDefaultOpen === "1";
        if (defaultOpen) {
          if (state.collapsedChatKeys.has(key)) state.collapsedChatKeys.delete(key);
          else state.collapsedChatKeys.add(key);
        } else {
          if (state.expandedChatKeys.has(key)) state.expandedChatKeys.delete(key);
          else state.expandedChatKeys.add(key);
        }
        renderOpsGroups();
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
        const defaultOpen = opsCardEl.dataset.opsDefaultOpen === "1";
        if (defaultOpen) {
          if (state.collapsedActiveOpsIds.has(gid)) state.collapsedActiveOpsIds.delete(gid);
          else state.collapsedActiveOpsIds.add(gid);
        } else {
          if (state.expandedOpsIds.has(gid)) state.expandedOpsIds.delete(gid);
          else state.expandedOpsIds.add(gid);
        }
        renderOpsGroups();
        return;
      }

      const stopCallBtn = e.target.closest("[data-hud-stop-call]");
      if (stopCallBtn) {
        e.stopPropagation();
        const res = await dispatch("calls.stop", { id: stopCallBtn.dataset.hudStopCall });
        toast(res.ok ? (state.lang === "en" ? "Stop signal sent" : "已发送停止信号") : (res.error?.message || "停止失败"), !res.ok);
        await pollLoop();
        return;
      }

      const decBtn = e.target.closest("[data-hud-decide]");
      if (decBtn) {
        const res = await dispatch("approvals.decide", {
          id: decBtn.dataset.hudDecide,
          decision: decBtn.dataset.decision,
        });
        toast(res.ok ? t("hud.approvalDone") : res.error?.message || t("hud.approvalFail"), !res.ok);
        await loadProjects();
        return;
      }

      const detailBtn = e.target.closest("[data-tl-detail]");
      if (detailBtn) {
        e.stopPropagation();
        await openTaskDetail(detailBtn.dataset.tlDetail);
        return;
      }

      const resBtn = e.target.closest("[data-tl-restore]");
      if (resBtn) {
        e.stopPropagation();
        const card = state.timeline.find((c) => c.id === resBtn.dataset.tlRestore);
        if (!card || !card.checkpointIds || !card.checkpointIds.length) return;
        const ok1 = await showConfirmModal({
          title: t("hud.confirmTitle"),
          body: t("hud.confirmRestore", { title: card.title || card.id, count: card.fileCount || card.checkpointIds.length }),
          okLabel: t("hud.confirm"),
        });
        if (!ok1) return;

        let res = await dispatch("timeline.restore", { checkpointIds: card.checkpointIds, force: false });
        if (res.ok && res.data && res.data.conflict) {
          const names = (res.data.conflicts || []).map((c) => shortFileName(c.path)).join(", ");
          const okForce = await showConfirmModal({
            title: t("hud.conflictTitle"),
            body: t("hud.confirmConflict", { names }),
            okLabel: t("hud.confirmForce"),
          });
          if (!okForce) return;
          res = await dispatch("timeline.restore", { checkpointIds: card.checkpointIds, force: true });
        }
        if (res.ok && res.data && res.data.ok) {
          const undo = res.data.undo_checkpoint_id ? t("hud.restoreUndo") : "";
          toast(t("hud.restoreOk", { count: res.data.restored_count || 0, undo }));
          await loadTimeline();
        } else {
          toast((res.data && res.data.error) || res.error?.message || t("hud.restoreFail"), true);
        }
        return;
      }

      const cardEl = e.target.closest("[data-tl-toggle]");
      if (cardEl && !e.target.closest("button")) {
        const cid = cardEl.dataset.tlToggle;
        const defaultOpen = cardEl.dataset.tlDefaultOpen === "1";
        if (defaultOpen) {
          if (state.collapsedActiveIds.has(cid)) state.collapsedActiveIds.delete(cid);
          else state.collapsedActiveIds.add(cid);
        } else {
          if (state.expandedCardIds.has(cid)) state.expandedCardIds.delete(cid);
          else state.expandedCardIds.add(cid);
        }
        renderTimeline();
      }
    });
  }

  let _lastQuotaFetchAt = 0;
  let _hudNewModelsCache = [];
  let _hudNewModelsSeenSent = false;

  function setRoundedTip(el, text) {
    if (!el) return;
    if (text) {
      el.setAttribute("data-gb-tip", text);
      el.removeAttribute("title");
    } else {
      el.removeAttribute("data-gb-tip");
      el.removeAttribute("title");
    }
  }

  function formatResetUtc8(raw) {
    if (raw === null || raw === undefined || raw === "") return "";
    let ms = NaN;
    if (typeof raw === "number" && Number.isFinite(raw)) {
      ms = raw > 1e12 ? raw : raw * 1000;
    } else if (typeof raw === "string") {
      const num = Number(raw);
      if (Number.isFinite(num) && /^\d+(\.\d+)?$/.test(raw.trim())) {
        ms = num > 1e12 ? num : num * 1000;
      } else {
        ms = Date.parse(raw);
      }
    }
    if (!Number.isFinite(ms)) return String(raw);
    const dt = new Date(ms + 8 * 3600 * 1000);
    const mm = String(dt.getUTCMonth() + 1).padStart(2, "0");
    const dd = String(dt.getUTCDate()).padStart(2, "0");
    const hh = String(dt.getUTCHours()).padStart(2, "0");
    const mi = String(dt.getUTCMinutes()).padStart(2, "0");
    return `${mm}-${dd} ${hh}:${mi} (UTC+8)`;
  }

  function renderHudNewModelBadge(newModels, seenAt) {
    const badge = document.getElementById("hud-new-model-badge");
    if (!badge) return;
    const list = Array.isArray(newModels) ? newModels : [];
    _hudNewModelsCache = list;
    if (!list.length) {
      badge.classList.add("hidden");
      setRoundedTip(badge, "");
      _hudNewModelsSeenSent = false;
      return;
    }
    if (seenAt) _hudNewModelsSeenSent = true;
    const lines = list.map((m) => `• [${m.engine || ""}] ${m.displayName || m.id}`);
    setRoundedTip(badge, `发现 ${list.length} 个新模型（查看后 24 小时自动消失）：\n${lines.join("\n")}`);
    badge.classList.remove("hidden");
  }

  function renderQuotaRingSvg(pct) {
    const r = 8.5;
    const cx = 12;
    const cy = 12;
    const circ = 2 * Math.PI * r;
    const valid = typeof pct === "number" && Number.isFinite(pct);
    const clamped = valid ? Math.max(0, Math.min(100, Math.round(pct))) : 0;
    const color = !valid
      ? "#c4c9d1"
      : clamped >= 50
        ? "#10b981"
        : clamped >= 20
          ? "#e67e22"
          : "#e5484d";
    const dash = valid ? (clamped / 100) * circ : 0;
    const angleRad = ((clamped / 100) * 360 - 90) * (Math.PI / 180);
    const dotX = cx + r * Math.cos(angleRad);
    const dotY = cy + r * Math.sin(angleRad);
    const dotSvg = valid
      ? `<circle cx="${dotX.toFixed(2)}" cy="${dotY.toFixed(2)}" r="1.9" fill="#182230" stroke="#ffffff" stroke-width="0.6" />`
      : "";
    return `
      <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="rgba(148,163,184,0.32)" stroke-width="3" />
      <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${color}" stroke-width="3"
        stroke-linecap="round"
        stroke-dasharray="${dash.toFixed(2)} ${circ.toFixed(2)}"
        transform="rotate(-90 ${cx} ${cy})" />
      ${dotSvg}
    `;
  }

  function renderDualQuota(data) {
    const strip = document.getElementById("hud-quota-strip");
    if (!strip) return;
    if (!data || data.pluginEnabled === false) {
      strip.classList.add("hidden");
      renderHudNewModelBadge([], null);
      return;
    }
    strip.classList.remove("hidden");
    renderHudNewModelBadge(data.newModels || [], data.newModelsSeenAt);
    const slots = [
      { key: "agy5h", info: data.agy5h, err: data.agyError, name: "AGY (Gemini) 5小时额度" },
      { key: "agy7d", info: data.agy7d, err: data.agyError, name: "AGY (Gemini) 周额度" },
      { key: "gpt7d", info: data.gpt7d, err: data.codexError, name: "GPT (Codex) 周额度" },
    ];
    for (const s of slots) {
      const item = strip.querySelector(`[data-q-slot="${s.key}"]`);
      if (!item) continue;
      const svg = item.querySelector(".hud-q-ring");
      const pctEl = item.querySelector(".hud-q-pct");
      const rem = s.info && typeof s.info.remaining === "number" ? s.info.remaining : null;
      if (svg) svg.innerHTML = renderQuotaRingSvg(rem);
      if (pctEl) pctEl.textContent = rem !== null ? `${rem}%` : "--%";
      const resetStr = s.info ? formatResetUtc8(s.info.resetsAt) : "";
      const resetNote = resetStr ? ` · 重置: ${resetStr}` : "";
      const tip = rem !== null
        ? `${s.name}: 剩余 ${rem}%${resetNote}（点击刷新）`
        : `${s.name}: 暂不可用${s.err ? ` (${s.err})` : ""}（点击重试）`;
      setRoundedTip(item, tip);
    }
  }

  async function loadDualQuota(force = false) {
    const strip = document.getElementById("hud-quota-strip");
    if (!strip) return;
    const now = Date.now();
    if (!force && now - _lastQuotaFetchAt < 60000) return;
    _lastQuotaFetchAt = now;
    if (force) strip.classList.add("is-loading");
    try {
      const res = await dispatch("multi_engine.quota.get", { force });
      if (res.ok && res.data) {
        renderDualQuota(res.data);
      } else {
        renderDualQuota(null);
      }
    } catch (_) {
      renderDualQuota(null);
    } finally {
      strip.classList.remove("is-loading");
    }
  }

  function maybeAutoSwitchProject(activeCalls, opsGroups) {
    let targetProj = "";
    let key = "";
    const live = (activeCalls || []).find((c) => c && c.projectId);
    if (live) {
      targetProj = String(live.projectId || "");
      key = `live:${live.id || ""}:${targetProj}`;
    } else if (opsGroups && opsGroups.length) {
      const latest = opsGroups[0];
      if (latest && latest.projectId) {
        targetProj = String(latest.projectId || "");
        key = `ops:${latest.id || ""}:${latest.updatedAt || ""}:${(latest.steps || []).length}`;
      }
    }
    if (!key || key === state.lastLatestActivityKey) return false;
    state.lastLatestActivityKey = key;
    if (!targetProj || targetProj === state.selectedProjectId) return false;
    if (!state.projects.some((p) => p.id === targetProj)) return false;
    state.selectedProjectId = targetProj;
    const sel = document.getElementById("hud-proj");
    if (sel) sel.value = targetProj;
    state.selectedPaths.clear();
    state.expandedDirs.clear();
    loadTree();
    return true;
  }

  let _pollInFlight = false;

  async function pollLoop() {
    if (_pollInFlight) return;
    _pollInFlight = true;
    try {
      const [res, appRes, tlRes, opsRes] = await Promise.all([
        dispatch("dashboard.get"),
        dispatch("approvals.list"),
        dispatch("timeline.get", { limit: 40 }),
        dispatch("ops.groups", { limit: 40, lang: state.lang }),
      ]);
      if (res.ok && res.data) {
        state.activeCalls = res.data.activeCalls || [];
      }
      if (opsRes.ok && opsRes.data) {
        state.opsGroups = opsRes.data.items || [];
        state.opsArchivedCount = Number(opsRes.data.archivedCount || 0);
      }
      maybeAutoSwitchProject(state.activeCalls, state.opsGroups);
      renderOpsGroups();
      if (appRes.ok && appRes.data) {
        renderApprovals(appRes.data.items || []);
      } else if (res.ok && res.data) {
        renderApprovals(res.data.approvals || []);
      }
      if (tlRes.ok && tlRes.data) {
        state.timeline = tlRes.data.items || [];
        state.tlArchivedCount = Number(tlRes.data.archivedCount || 0);
        renderTimeline();
      }
    } finally {
      _pollInFlight = false;
    }
    loadDualQuota(false).catch(() => {});
    syncDockStatus().catch(() => {});
  }

  let _pushTimer = null;
  let _pushNeedQuota = false;
  window.__gbOnStateChanged = (payload) => {
    if (payload && payload.reason === "quota") {
      _pushNeedQuota = true;
    }
    if (_pushTimer) return;
    _pushTimer = setTimeout(() => {
      _pushTimer = null;
      const forceQuota = _pushNeedQuota;
      _pushNeedQuota = false;
      if (!document.hidden) {
        pollLoop();
        if (forceQuota) loadDualQuota(true).catch(() => {});
      }
    }, 180);
  };

  async function boot() {
    applyThemeFromStorage();
    bindEvents();
    const quotaStrip = document.getElementById("hud-quota-strip");
    if (quotaStrip) {
      quotaStrip.addEventListener("click", () => {
        loadDualQuota(true);
      });
    }
    const newBadge = document.getElementById("hud-new-model-badge");
    if (newBadge) {
      newBadge.addEventListener("mouseenter", () => {
        if (_hudNewModelsCache.length && !_hudNewModelsSeenSent) {
          _hudNewModelsSeenSent = true;
          dispatch("multi_engine.models.seen");
        }
      });
    }
    applyHudLanguage(state.lang);
    window.addEventListener("storage", (e) => {
      if (e.key === "gb_plus_lang") applyHudLanguage(e.newValue || "zh-CN");
      if (e.key === "gb_plus_theme") applyThemeFromStorage();
    });
    await loadProjects();
    await loadTimeline();
    await loadTree();
    await pollLoop();
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) pollLoop();
    });
    setInterval(() => {
      if (!document.hidden) pollLoop();
    }, 10000);
  }

  if (window.pywebview) {
    boot();
  } else {
    window.addEventListener("pywebviewready", boot, { once: true });
  }
})();
