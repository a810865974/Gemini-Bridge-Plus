(() => {
  "use strict";

  const HUD_I18N = {
    "zh-CN": {
      "hud.selectProjTitle": "选择工作区项目",
      "hud.loadingProj": "加载项目中...",
      "hud.noProjOpt": "未登记项目（请先在主控制台添加）",
      "hud.noProjBody": "尚未登记工作区目录。",
      "hud.widthToggleTitle": "切换侧窗宽度（窄窗 / 宽屏双栏 Diff）",
      "hud.narrow": "窄",
      "hud.wide": "宽",
      "hud.dockTitle": "开启后自动吸附到 Gemini.exe 或 Gemini 浏览器右侧",
      "hud.dockOn": "磁吸伴随：开",
      "hud.dockOff": "磁吸伴随：关",
      "hud.dockIdle": "未开启磁吸",
      "hud.dockWaiting": "等待 Gemini 窗口...",
      "hud.dockAttached": "已吸附 {proc}",
      "hud.layout31Title": "将 Gemini 排到左 75%、侧窗排到右 25%",
      "hud.layout31": "3:1 排版",
      "hud.layout31Ok": "已完成 3:1 排版（{proc} 左 75% · 侧窗右 25%）",
      "hud.layout31Fail": "3:1 排版失败",
      "hud.followMin": "随主窗最小化",
      "hud.followMinTitle": "开启磁吸后，主窗口最小化时自动最小化侧窗，恢复时自动跟随恢复",
      "hud.followMinOn": "已开启随主窗最小化",
      "hud.followMinOff": "已关闭随主窗最小化",
      "hud.tabTree": "文件树",
      "hud.tabTasks": "任务进度",
      "hud.tabTm": "时光机",
      "hud.tasksSubtitle": "任务清单与进度上报",
      "hud.tasksClearDone": "清已完成",
      "hud.noTasks": "暂无任务进度记录。当模型调用 ctl_todo 或 ctl_report 时会自动实时同步。",
      "hud.tasksCleared": "已清理已完成任务",
      "hud.tasksRefreshed": "任务进度已刷新",
      "hud.tasksReports": "最近进度上报",
      "hud.tasksProgress": "完成进度",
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
      "hud.tmSubtitle": "改前快照时间轴（支持冲突检测与撤销快照）",
      "hud.noSnapshots": "暂无改前快照。每次修改代码前都会自动留存一份防悔快照。",
      "hud.tmRefreshed": "时光机已刷新（共 {count} 条快照）",
      "hud.undoBadge": "撤销快照",
      "hud.moreFiles": " 等 {count} 个",
      "hud.sbsDiff": "双栏 Diff",
      "hud.widenDiff": "宽屏双栏",
      "hud.restore": "回滚",
      "hud.diffEmpty": "当前磁盘文件与该快照完全一致，无差异。",
      "hud.diffOld": "旧",
      "hud.diffBefore": "快照前",
      "hud.diffNew": "新",
      "hud.diffCurrent": "当前磁盘",
      "hud.diffNoText": "无文本差异",
      "hud.diffFail": "读取 Diff 失败",
      "hud.confirmRestore": "确认将文件回滚到快照 {id}？（回滚前会自动生成撤销快照）",
      "hud.confirmConflict": "检测到文件在快照后被外部修改：{names}\n\n是否强制覆盖回滚？（仍会自动生成撤销快照）",
      "hud.restoreOk": "已回滚 {count} 个文件{undo}",
      "hud.restoreUndo": "（撤销快照 {id}）",
      "hud.restoreFail": "回滚失败",
      "hud.pendingApproval": "待审批操作",
      "hud.allowOnce": "允许一次",
      "hud.deny": "拒绝",
      "hud.approvalDone": "已处理审批",
      "hud.approvalFail": "审批失败",
      "hud.bridgeNotReady": "桌面桥接未就绪",
    },
    en: {
      "hud.selectProjTitle": "Select workspace project",
      "hud.loadingProj": "Loading projects...",
      "hud.noProjOpt": "No workspace registered (add in main console)",
      "hud.noProjBody": "No workspace folder registered yet.",
      "hud.widthToggleTitle": "Toggle HUD width (Narrow / Wide side-by-side Diff)",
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
      "hud.followMinTitle": "Minimize HUD automatically when Gemini minimizes, and restore together",
      "hud.followMinOn": "Minimize sync enabled",
      "hud.followMinOff": "Minimize sync disabled",
      "hud.tabTree": "Files",
      "hud.tabTasks": "Tasks",
      "hud.tabTm": "Snapshots",
      "hud.tasksSubtitle": "Checklist & progress reports",
      "hud.tasksClearDone": "Clear done",
      "hud.noTasks": "No tasks yet. Updates appear automatically when the model calls ctl_todo or ctl_report.",
      "hud.tasksCleared": "Cleared completed tasks",
      "hud.tasksRefreshed": "Tasks refreshed",
      "hud.tasksReports": "Recent Reports",
      "hud.tasksProgress": "Progress",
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
      "hud.tmSubtitle": "Pre-edit snapshot timeline (conflict check & undo snapshot)",
      "hud.noSnapshots": "No snapshots yet. Pre-edit snapshots are saved automatically before edits.",
      "hud.tmRefreshed": "Time Machine refreshed ({count} snapshots)",
      "hud.undoBadge": "Undo",
      "hud.moreFiles": " +{count} more",
      "hud.sbsDiff": "Side-by-Side Diff",
      "hud.widenDiff": "Wide Diff",
      "hud.restore": "Restore",
      "hud.diffEmpty": "Current files on disk match this snapshot with no differences.",
      "hud.diffOld": "Old",
      "hud.diffBefore": "Before",
      "hud.diffNew": "New",
      "hud.diffCurrent": "Current",
      "hud.diffNoText": "No text diff",
      "hud.diffFail": "Failed to load diff",
      "hud.confirmRestore": "Restore files to snapshot {id}? (An undo snapshot will be saved first.)",
      "hud.confirmConflict": "Files were modified externally since snapshot: {names}\n\nForce overwrite? (An undo snapshot will still be saved.)",
      "hud.restoreOk": "Restored {count} files{undo}",
      "hud.restoreUndo": " (undo snapshot {id})",
      "hud.restoreFail": "Restore failed",
      "hud.pendingApproval": "Pending approval",
      "hud.allowOnce": "Allow once",
      "hud.deny": "Deny",
      "hud.approvalDone": "Approval processed",
      "hud.approvalFail": "Approval failed",
      "hud.bridgeNotReady": "Desktop bridge unavailable",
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
    checkpoints: [],
    tasks: null,
    dockEnabled: false,
    followMinimize: localStorage.getItem("gb_plus_hud_follow_min") === "1",
    wideMode: false,
    lastApprovals: [],
  };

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
    renderTree();
    renderTasks();
    renderTimeMachineList();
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

  function fmtTok(n) {
    if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
    return String(n);
  }

  function formatLocalTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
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

  async function loadTree() {
    if (!state.selectedProjectId) return;
    const wrap = document.getElementById("hud-tree");
    wrap.innerHTML = `<div class="empty-state">${esc(t("hud.scanningTree"))}</div>`;
    const res = await dispatch("hud.tree", { projectId: state.selectedProjectId });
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

  function renderTasks() {
    const data = state.tasks || { todos: [], reports: [], stats: { total: 0, completed: 0, percent: 0 } };
    const todos = data.todos || [];
    const reports = data.reports || [];
    const stats = data.stats || { total: 0, completed: 0, percent: 0 };

    const badge = document.getElementById("hud-task-badge");
    if (badge) {
      badge.textContent = `${stats.completed}/${stats.total}`;
      badge.classList.toggle("hidden", !stats.total);
    }

    const body = document.getElementById("hud-tasks-body");
    if (!body) return;
    if (!todos.length && !reports.length) {
      body.innerHTML = `<div class="empty-state">${esc(t("hud.noTasks"))}</div>`;
      return;
    }

    const iconMap = { completed: "✅", in_progress: "🔄", pending: "⬜" };
    const parts = [];
    if (todos.length) {
      parts.push(`
        <div class="hud-progress-card">
          <div class="hud-progress-head">
            <span>${esc(t("hud.tasksProgress"))}</span>
            <span class="pill ok">${stats.completed}/${stats.total} · ${stats.percent}%</span>
          </div>
          <div class="progress-track"><div class="progress-fill" style="width:${stats.percent}%"></div></div>
        </div>
      `);
      parts.push(
        `<div class="hud-todo-list">${todos
          .map(
            (item) => `
          <div class="hud-todo-item status-${esc(item.status || "pending")}">
            <span class="hud-todo-icon">${iconMap[item.status] || "⬜"}</span>
            <span class="hud-todo-text">${esc(item.content || "")}</span>
          </div>`
          )
          .join("")}</div>`
      );
    }
    if (reports.length) {
      parts.push(`<div class="small muted" style="font-weight:600;margin-top:2px;">${esc(t("hud.tasksReports"))}</div>`);
      parts.push(
        reports
          .slice(0, 10)
          .map(
            (r) => `
          <div class="hud-report-item">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;">
              <strong>${esc(r.phase || r.project || "Update")}</strong>
              <span class="muted" style="font-size:10.5px;">${esc(formatLocalTime(r.createdAt || ""))}</span>
            </div>
            <div>${esc(r.message || "")}</div>
          </div>`
          )
          .join("")
      );
    }
    body.innerHTML = parts.join("");
  }

  async function loadTasks() {
    const res = await dispatch("tasks.get");
    if (res.ok && res.data) {
      state.tasks = res.data;
      renderTasks();
    }
  }

  function renderTimeMachineList() {
    const items = state.checkpoints || [];
    const badge = document.getElementById("hud-cp-count");
    badge.textContent = String(items.length);
    badge.classList.toggle("hidden", items.length === 0);

    const list = document.getElementById("hud-tm-list");
    if (!items.length) {
      list.innerHTML = `<div class="empty-state">${esc(t("hud.noSnapshots"))}</div>`;
      return;
    }
    list.innerHTML = items
      .map((cp) => {
        const files = (cp.files || []).map((f) => f.path || f).slice(0, 3).join(", ");
        const extra = (cp.files || []).length > 3 ? t("hud.moreFiles", { count: (cp.files || []).length }) : "";
        const isUndo = (cp.action || cp.tool) === "pre-restore";
        return `
      <div class="tm-card">
        <div class="tm-card-top">
          <span>${esc(cp.id)} ${isUndo ? `<span class="pill ok">${esc(t("hud.undoBadge"))}</span>` : `<span class="pill">${esc(cp.action || cp.tool || "edit")}</span>`}</span>
          <span class="muted" style="font-size:10.5px;">${esc(formatLocalTime(cp.createdAt || cp.created_at || ""))}</span>
        </div>
        <div class="tm-card-meta">${esc(files + extra || cp.reason || "")}</div>
        <div class="tm-card-actions">
          <button type="button" class="btn btn-secondary btn-xs" data-tm-diff="${esc(cp.id)}">${esc(t("hud.sbsDiff"))}</button>
          <button type="button" class="btn btn-danger-soft btn-xs" data-tm-restore="${esc(cp.id)}">${esc(t("hud.restore"))}</button>
        </div>
      </div>`;
      })
      .join("");
  }

  async function loadTimeMachine() {
    const res = await dispatch("checkpoints.list", { limit: 30 });
    const items = (res.ok && res.data && res.data.items) || [];
    state.checkpoints = items;
    renderTimeMachineList();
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
      <div class="sbs-file-title">${esc(entry.path || "")} <span class="muted">(${esc(entry.status || "changed")})</span></div>
      <table class="sbs-table">
        <thead><tr><th class="sbs-ln">${esc(t("hud.diffOld"))}</th><th>${esc(t("hud.diffBefore"))}</th><th class="sbs-ln">${esc(t("hud.diffNew"))}</th><th>${esc(t("hud.diffCurrent"))}</th></tr></thead>
        <tbody>${rows.join("") || `<tr><td colspan="4" class="muted">${esc(t("hud.diffNoText"))}</td></tr>`}</tbody>
      </table>`;
      })
      .join("");
  }

  async function syncDockStatus() {
    const bridge = api();
    if (!bridge || !bridge.hud_dock_status) return;
    const st = await bridge.hud_dock_status();
    state.dockEnabled = Boolean(st && st.enabled);
    const btn = document.getElementById("btn-hud-dock");
    const hint = document.getElementById("hud-target-hint");
    btn.classList.toggle("dock-on", state.dockEnabled);
    btn.textContent = state.dockEnabled ? t("hud.dockOn") : t("hud.dockOff");
    if (!state.dockEnabled) {
      hint.textContent = t("hud.dockIdle");
    } else if (st.target) {
      hint.textContent = t("hud.dockAttached", { proc: st.target.process });
      hint.title = st.target.title || "";
    } else {
      hint.textContent = t("hud.dockWaiting");
    }
    const minChk = document.getElementById("chk-follow-min");
    if (minChk && typeof st?.followMinimize === "boolean") {
      state.followMinimize = st.followMinimize;
      minChk.checked = state.followMinimize;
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
        if (tab === "tasks") loadTasks();
        if (tab === "timemachine") loadTimeMachine();
      });
    });

    document.getElementById("btn-tasks-refresh")?.addEventListener("click", async () => {
      await loadTasks();
      toast(t("hud.tasksRefreshed"));
    });
    document.getElementById("btn-tasks-clear")?.addEventListener("click", async () => {
      const res = await dispatch("tasks.clear", { completedOnly: true });
      if (res.ok && res.data) {
        state.tasks = res.data;
        renderTasks();
        toast(t("hud.tasksCleared"));
      }
    });

    document.getElementById("hud-proj").addEventListener("change", (e) => {
      state.selectedProjectId = e.target.value;
      state.selectedPaths.clear();
      state.expandedDirs.clear();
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
    document.getElementById("btn-tm-refresh").addEventListener("click", async () => {
      await loadTimeMachine();
      toast(t("hud.tmRefreshed", { count: state.checkpoints.length }));
    });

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

    document.getElementById("chk-follow-min").addEventListener("change", async (e) => {
      const next = Boolean(e.target.checked);
      state.followMinimize = next;
      localStorage.setItem("gb_plus_hud_follow_min", next ? "1" : "0");
      const bridge = api();
      if (bridge && bridge.hud_set_follow_minimize) {
        await bridge.hud_set_follow_minimize(next);
      }
      toast(next ? t("hud.followMinOn") : t("hud.followMinOff"));
    });

    document.getElementById("btn-hud-31").addEventListener("click", async () => {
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

    const setWideMode = async (wide) => {
      const bridge = api();
      if (!bridge || !bridge.hud_resize) return;
      state.wideMode = Boolean(wide);
      await bridge.hud_resize(state.wideMode ? 760 : 340);
      renderWidthToggle();
    };
    document.getElementById("btn-hud-wide").addEventListener("click", (e) => {
      const chip = e.target.closest("[data-width-mode]");
      if (chip) {
        const targetWide = chip.dataset.widthMode === "wide";
        if (targetWide !== state.wideMode) setWideMode(targetWide);
      } else {
        setWideMode(!state.wideMode);
      }
    });
    document.getElementById("btn-diff-widen").addEventListener("click", () => setWideMode(!state.wideMode));

    document.getElementById("btn-diff-close").addEventListener("click", () => {
      document.getElementById("hud-diff-panel").classList.add("hidden");
    });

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
      if (e.target.matches("[data-dir-chk]")) return;
      const dirHead = e.target.closest("[data-toggle-dir]");
      if (dirHead) {
        const p = dirHead.dataset.toggleDir;
        if (state.expandedDirs.has(p)) state.expandedDirs.delete(p);
        else state.expandedDirs.add(p);
        renderTree();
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

      const diffBtn = e.target.closest("[data-tm-diff]");
      if (diffBtn) {
        const id = diffBtn.dataset.tmDiff;
        const res = await dispatch("checkpoints.diff", { id });
        if (!res.ok) return toast(res.error?.message || t("hud.diffFail"), true);
        const panel = document.getElementById("hud-diff-panel");
        document.getElementById("hud-diff-title").textContent = `${t("hud.sbsDiff")} · ${id}`;
        document.getElementById("hud-diff-body").innerHTML = renderSideBySideDiff(res.data.diffs || []);
        panel.classList.remove("hidden");
        return;
      }

      const resBtn = e.target.closest("[data-tm-restore]");
      if (resBtn) {
        const id = resBtn.dataset.tmRestore;
        if (!confirm(t("hud.confirmRestore", { id }))) return;
        let res = await dispatch("checkpoints.restore", { id, force: false });
        if (res.ok && res.data && res.data.conflict) {
          const names = (res.data.conflicts || []).map((c) => c.path).join(", ");
          if (confirm(t("hud.confirmConflict", { names }))) {
            res = await dispatch("checkpoints.restore", { id, force: true });
          } else {
            return;
          }
        }
        if (res.ok && res.data && res.data.ok) {
          const undo = res.data.undo_checkpoint_id ? t("hud.restoreUndo", { id: res.data.undo_checkpoint_id }) : "";
          toast(t("hud.restoreOk", { count: res.data.restored_count || 0, undo }));
          await loadTimeMachine();
        } else {
          toast((res.data && res.data.error) || res.error?.message || t("hud.restoreFail"), true);
        }
      }
    });
  }

  async function pollLoop() {
    const [res, appRes, taskRes] = await Promise.all([
      dispatch("dashboard.get"),
      dispatch("approvals.list"),
      dispatch("tasks.get"),
    ]);
    if (appRes.ok && appRes.data) {
      renderApprovals(appRes.data.items || []);
    } else if (res.ok && res.data) {
      renderApprovals(res.data.approvals || []);
    }
    if (taskRes.ok && taskRes.data) {
      state.tasks = taskRes.data;
      renderTasks();
    }
    await syncDockStatus();
  }

  async function boot() {
    applyThemeFromStorage();
    bindEvents();
    const minChk = document.getElementById("chk-follow-min");
    if (minChk) minChk.checked = state.followMinimize;
    const bridge = api();
    if (bridge && bridge.hud_set_follow_minimize) {
      await bridge.hud_set_follow_minimize(state.followMinimize);
    }
    applyHudLanguage(state.lang);
    window.addEventListener("storage", (e) => {
      if (e.key === "gb_plus_lang") applyHudLanguage(e.newValue || "zh-CN");
      if (e.key === "gb_plus_theme") applyThemeFromStorage();
    });
    await loadProjects();
    await loadTree();
    await loadTasks();
    await loadTimeMachine();
    await syncDockStatus();
    setInterval(pollLoop, 3000);
  }

  if (window.pywebview) {
    boot();
  } else {
    window.addEventListener("pywebviewready", boot, { once: true });
  }
})();
