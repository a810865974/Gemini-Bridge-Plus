(() => {
  "use strict";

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

  const state = {
    lang: localStorage.getItem("gb_plus_lang") === "en" ? "en" : "zh-CN",
    items: [],
    archivedChats: new Set(),
    archivedCards: new Set(),
    collapsedChatKeys: new Set(),
    expandedChatKeys: new Set(),
    selectedKey: "",
    projectFilter: "",
    search: "",
    diffCache: new Map(),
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

  function statusFileLabel(st) {
    const s = String(st || "modified").toLowerCase();
    if (state.lang === "en") {
      if (s === "created" || s === "new") return "Created";
      if (s === "deleted") return "Deleted";
      return "Modified";
    }
    if (s === "created" || s === "new") return "新增";
    if (s === "deleted") return "已删除";
    return "已修改";
  }

  function api() {
    return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
  }

  async function dispatch(op, payload = {}) {
    const bridge = api();
    if (!bridge) return { ok: false, error: { message: "Desktop bridge unavailable" } };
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
    setTimeout(() => el.remove(), 3000);
  }

  function fmtTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function fmtFullTime(iso) {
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

  function renderSideBySideTable(entry) {
    const raw = entry.diff || "";
    if (!raw.trim()) {
      return `<div class="td-empty">${state.lang === "en" ? "No text diff" : "当前磁盘与任务开始前一致，无文本差异。"}</div>`;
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
            <th class="sbs-ln">${state.lang === "en" ? "Old" : "旧"}</th>
            <th>${state.lang === "en" ? "Before Task" : "任务开始前"}</th>
            <th class="sbs-ln">${state.lang === "en" ? "New" : "新"}</th>
            <th>${state.lang === "en" ? "Current Disk" : "当前磁盘"}</th>
          </tr>
        </thead>
        <tbody>
          ${rows.join("") || `<tr><td colspan="4" class="muted">${state.lang === "en" ? "No text diff" : "无文本差异"}</td></tr>`}
        </tbody>
      </table>
      ${entry.truncated ? `<div class="muted" style="padding:8px 12px;font-size:11.5px;">${state.lang === "en" ? "Diff truncated for large file." : "文件较大，Diff 已截断显示。"}</div>` : ""}
    `;
  }

  function confirmDelete(title, body) {
    return new Promise((resolve) => {
      const backdrop = document.getElementById("av-modal");
      const tEl = document.getElementById("av-modal-title");
      const bEl = document.getElementById("av-modal-body");
      const okBtn = document.getElementById("av-modal-ok");
      const cancelBtn = document.getElementById("av-modal-cancel");
      tEl.textContent = title;
      bEl.textContent = body;
      backdrop.classList.remove("hidden");
      const done = (v) => {
        backdrop.classList.add("hidden");
        okBtn.removeEventListener("click", onOk);
        cancelBtn.removeEventListener("click", onCancel);
        backdrop.removeEventListener("click", onBg);
        resolve(v);
      };
      const onOk = () => done(true);
      const onCancel = () => done(false);
      const onBg = (e) => { if (e.target === backdrop) done(false); };
      okBtn.addEventListener("click", onOk);
      cancelBtn.addEventListener("click", onCancel);
      backdrop.addEventListener("click", onBg);
    });
  }

  function mergeArchivedItems(opsList, tlList) {
    const map = new Map();
    for (const g of opsList || []) {
      const key = g.orgKey || g.turnId || g.id;
      map.set(key, {
        key,
        id: g.id,
        chatKey: g.chatKey || g.chatId || (g.chatTitle ? `title:${g.chatTitle}` : "legacy"),
        chatId: g.chatId || "",
        chatTitle: g.chatTitle || "",
        chatTitleFull: g.chatTitleFull || g.chatTitle || "",
        turnId: g.turnId || "",
        turnPrompt: g.turnPrompt || "",
        title: g.title || g.id,
        status: g.status || (g.hasError ? "failed" : "completed"),
        hasError: Boolean(g.hasError),
        project: g.projectId || "",
        updatedAt: g.updatedAt || g.createdAt || "",
        steps: g.steps || [],
        files: g.files || [],
        checkpointIds: g.checkpointIds || [],
      });
    }
    for (const c of tlList || []) {
      const key = c.orgKey || c.turnId || c.id;
      const existing = map.get(key);
      if (existing) {
        for (const cpId of c.checkpointIds || []) {
          if (!existing.checkpointIds.includes(cpId)) existing.checkpointIds.push(cpId);
        }
        for (const f of c.files || []) {
          if (!existing.files.includes(f)) existing.files.push(f);
        }
      } else {
        map.set(key, {
          key,
          id: c.id,
          chatKey: c.chatKey || c.chatId || (c.chatTitle ? `title:${c.chatTitle}` : "legacy"),
          chatId: c.chatId || "",
          chatTitle: c.chatTitle || "",
          chatTitleFull: c.chatTitleFull || c.chatTitle || "",
          turnId: c.turnId || "",
          turnPrompt: c.turnPrompt || "",
          title: c.title || c.id,
          status: c.status || "completed",
          hasError: false,
          project: c.project || "",
          updatedAt: c.updatedAt || c.createdAt || "",
          steps: [],
          files: c.files || [],
          checkpointIds: c.checkpointIds || [],
        });
      }
    }
    return Array.from(map.values()).sort((a, b) => String(b.updatedAt).localeCompare(String(a.updatedAt)));
  }

  function filteredItems() {
    const kw = state.search.toLowerCase();
    return state.items.filter((it) => {
      if (state.projectFilter && it.project && it.project !== state.projectFilter) return false;
      if (kw) {
        const hay = `${it.chatTitleFull} ${it.title} ${it.turnPrompt} ${it.project}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });
  }

  function populateProjectFilter() {
    const sel = document.getElementById("av-proj-filter");
    if (!sel) return;
    const prev = state.projectFilter;
    const projs = Array.from(new Set(state.items.map((x) => x.project).filter(Boolean))).sort();
    sel.innerHTML = `<option value="">${state.lang === "en" ? "All Projects" : "全部项目"}</option>` +
      projs.map((p) => `<option value="${esc(p)}">${esc(p)}</option>`).join("");
    sel.value = projs.includes(prev) ? prev : "";
    state.projectFilter = sel.value;
  }

  function renderSidebar() {
    const list = filteredItems();
    const pill = document.getElementById("av-count-pill");
    if (pill) pill.textContent = String(list.length);

    const side = document.getElementById("av-sidebar");
    if (!side) return;
    if (!list.length) {
      side.innerHTML = `<div class="td-side-empty">${state.lang === "en" ? "No archived records" : "暂无已归档记录"}</div>`;
      renderMain(null);
      return;
    }

    const buckets = [];
    const bmap = new Map();
    for (const it of list) {
      let b = bmap.get(it.chatKey);
      if (!b) {
        b = {
          key: it.chatKey,
          chatId: it.chatId,
          chatTitle: it.chatTitle || (state.lang === "en" ? "Other Activity" : "历史 / 未归属对话"),
          chatTitleFull: it.chatTitleFull || it.chatTitle || "",
          isChatArchived: state.archivedChats.has(it.chatKey),
          turns: [],
        };
        bmap.set(it.chatKey, b);
        buckets.push(b);
      }
      b.turns.push(it);
    }

    if (!list.some((x) => x.key === state.selectedKey)) {
      state.selectedKey = list[0].key;
    }

    side.innerHTML = buckets
      .map((b, idx) => {
        const defaultOpen = idx === 0;
        const expanded = defaultOpen
          ? !state.collapsedChatKeys.has(b.key)
          : state.expandedChatKeys.has(b.key);
        const turnCountText = state.lang === "en" ? `${b.turns.length} turns` : `${b.turns.length} 轮`;
        return `
        <div class="av-chat-group${expanded ? " is-expanded" : ""}">
          <div class="av-chat-head" data-av-chat-toggle="${esc(b.key)}" data-av-default-open="${defaultOpen ? "1" : "0"}">
            <span class="av-chat-chevron" aria-hidden="true"><svg viewBox="0 0 12 12"><path d="M3 1.8 L10 6 L3 10.2 Z" fill="currentColor"/></svg></span>
            <div class="av-chat-title" title="${esc(b.chatTitleFull || b.chatTitle)}">${esc(b.chatTitle)}</div>
            <span class="av-chat-meta">${esc(turnCountText)}</span>
            ${b.isChatArchived ? `
              <span class="av-chat-actions">
                <button type="button" class="btn btn-secondary btn-xs" data-unarchive-chat="${esc(b.key)}">${state.lang === "en" ? "Restore" : "恢复"}</button>
              </span>` : ""}
          </div>
          ${expanded ? `
          <div class="av-chat-turns">
            ${b.turns.map((it) => {
              const tipParts = [it.title];
              if (it.turnPrompt && it.turnPrompt !== it.title) tipParts.push(it.turnPrompt);
              tipParts.push(`${it.project || "—"} · ${it.steps.length} 步 · ${it.files.length} 个文件 · ${fmtFullTime(it.updatedAt)}`);
              const tipText = tipParts.join("\n");
              return `
              <button type="button" class="av-turn-btn${it.key === state.selectedKey ? " active" : ""}" data-select-key="${esc(it.key)}" title="${esc(tipText)}">
                <div class="av-turn-top">
                  <span class="av-turn-title">${esc(it.title)}</span>
                  <span class="av-turn-time">${esc(fmtTime(it.updatedAt))}</span>
                </div>
                <div class="av-turn-sub">${esc(it.project || "—")} · ${it.steps.length} 步 · ${it.files.length} 个文件</div>
              </button>`;
            }).join("")}
          </div>` : ""}
        </div>`;
      })
      .join("");

    const selected = list.find((x) => x.key === state.selectedKey) || null;
    renderMain(selected);
  }

  async function loadDiffsFor(item) {
    if (!item || !item.checkpointIds || !item.checkpointIds.length) return [];
    const cacheKey = item.checkpointIds.join(",");
    if (state.diffCache.has(cacheKey)) return state.diffCache.get(cacheKey);
    const res = await dispatch("timeline.diff", { checkpointIds: item.checkpointIds });
    const diffs = (res.ok && res.data && res.data.diffs) ? res.data.diffs : [];
    state.diffCache.set(cacheKey, diffs);
    return diffs;
  }

  async function renderMain(item) {
    const main = document.getElementById("av-main");
    if (!main) return;
    if (!item) {
      main.innerHTML = `<div class="td-empty">${state.lang === "en" ? "Select an archived item on the left" : "在左侧选择一条已归档的对话或轮次查看详情"}</div>`;
      return;
    }

    const canUnarchiveCard = state.archivedCards.has(item.key) || state.archivedCards.has(item.id);
    const isChatArchived = state.archivedChats.has(item.chatKey);
    const statusPillCls = item.hasError || item.status === "failed" ? "warn" : "ok";
    const statusPillText = item.hasError || item.status === "failed"
      ? (state.lang === "en" ? "Has errors" : "含异常")
      : (state.lang === "en" ? "Done" : "已完成");

    const stepsHtml = item.steps.length
      ? `<div class="td-section-card td-ops-card">
          <div class="td-section-title">
            <span>${state.lang === "en" ? "Local Tool Execution Log" : "本地工具执行流水"}</span>
            <span class="pill">${item.steps.length} 步</span>
          </div>
          <div class="td-ops-list">
            ${item.steps.map((st, idx) => {
              const isEngineRoot = st.action === "agent_consult" || st.action === "agent_delegate";
              const effectiveStatus = isEngineRoot ? st.jobStatus || st.status : st.status;
              const isRunning = isEngineRoot ? /^(running|queued|pending)$/i.test(effectiveStatus || "") : st.running;
              const isErr = /err|fail|deny|denied|cancel|expired|interrupted|timed_out|timeout/i.test(effectiveStatus || "");
              const icon = isRunning ? "🔄" : isErr ? "⚠️" : "✅";
              const pillCls = isRunning ? "info" : isErr ? "warn" : "ok";
              const pollCount = Number(st.pollCount) || 0;
              const pollBadge = pollCount > 1 ? `<span class="pill td-poll-pill">×${pollCount}</span>` : "";
              const promptText = st.promptPreview || (st.jobRef && st.jobRef.promptPreview) || "";
              const replyText = st.responsePreview || (st.jobRef && st.jobRef.summaryPreview) || "";
              const fullLogPath = st.fullLogPath || (st.jobRef && st.jobRef.fullLogPath) || "";
              const detailsHtml = (promptText || replyText || fullLogPath)
                ? `<div class="td-ops-details-wrap">
                    ${promptText ? `<details class="td-ops-detail"><summary>${state.lang === "en" ? "Prompt sent to engine" : "发送给引擎的指令"}</summary><pre class="td-ops-log">${esc(promptText)}</pre></details>` : ""}
                    ${replyText ? `<details class="td-ops-detail"><summary>${state.lang === "en" ? "Engine response summary" : "引擎回复摘要"}</summary><pre class="td-ops-log">${esc(replyText)}</pre></details>` : ""}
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
                    <span>${esc(fmtFullTime(st.createdAt || ""))}</span>
                    ${pollCount > 1 ? `<span>· ${state.lang === "en" ? `Polled ${pollCount}×` : `轮询 ${pollCount} 次`}</span>` : ""}
                    ${st.projectId ? `<span>· ${esc(st.projectId)}</span>` : ""}
                    ${st.source ? `<span>· ${esc(st.source)}</span>` : ""}
                  </div>
                  ${st.summary ? `<div class="td-ops-summary">${esc(st.summary)}</div>` : ""}
                  ${st.log ? `<pre class="td-ops-log">${esc(st.log)}</pre>` : ""}
                  ${detailsHtml}
                </div>
              `;
            }).join("")}
          </div>
        </div>`
      : "";

    main.innerHTML = `
      <div class="av-detail-head">
        <div style="min-width:0;">
          <div class="av-detail-title-row">
            <h2 class="av-detail-title" title="${esc(item.turnPrompt || item.title)}">${esc(item.title)}</h2>
            <span class="pill ${statusPillCls}">${esc(statusPillText)}</span>
          </div>
          <div class="td-meta">${esc(item.chatTitleFull || item.chatTitle || "历史 / 未归属对话")} · ${esc(item.project || "—")} · ${esc(fmtFullTime(item.updatedAt))}</div>
        </div>
        <div class="av-detail-actions">
          ${canUnarchiveCard ? `<button type="button" class="btn btn-primary btn-sm" id="btn-av-unarchive-card">恢复此条</button>` : ""}
          ${isChatArchived ? `<button type="button" class="btn btn-secondary btn-sm" id="btn-av-unarchive-chat">恢复整组对话</button>` : ""}
          <button type="button" class="btn btn-danger-soft btn-sm" id="btn-av-delete-card">彻底删除</button>
        </div>
      </div>
      ${item.turnPrompt ? `<div class="av-detail-prompt">${esc(item.turnPrompt)}</div>` : ""}
      ${stepsHtml}
      <div id="av-diff-section">
        ${item.checkpointIds.length ? `<div class="td-section-card"><div class="td-section-title"><span>变更文件 Diff</span><span class="pill">加载中...</span></div></div>` : ""}
      </div>
    `;

    const unarchCardBtn = document.getElementById("btn-av-unarchive-card");
    if (unarchCardBtn) {
      unarchCardBtn.addEventListener("click", async () => {
        const res = await dispatch("hud.org.archive", { scope: "card", key: item.key, archived: false });
        if (res.ok) {
          toast("已恢复到主列表");
          await loadArchive();
        }
      });
    }
    const unarchChatBtn = document.getElementById("btn-av-unarchive-chat");
    if (unarchChatBtn) {
      unarchChatBtn.addEventListener("click", async () => {
        const res = await dispatch("hud.org.archive", { scope: "chat", key: item.chatKey, archived: false });
        if (res.ok) {
          toast("已恢复整组对话");
          await loadArchive();
        }
      });
    }
    const delBtn = document.getElementById("btn-av-delete-card");
    if (delBtn) {
      delBtn.addEventListener("click", async () => {
        const ok = await confirmDelete(
          "确认彻底删除",
          `确认彻底删除「${item.title}」的归档记录与关联快照？\n\n仅删除 Bridge 历史记录，不会删除本地项目源代码。`
        );
        if (!ok) return;
        const res = await dispatch("hud.org.delete", {
          scope: "card",
          key: item.key,
          chatId: item.chatId || "",
          turnId: item.turnId || "",
          activityIds: (item.steps || []).map((s) => s.id).filter(Boolean),
          checkpointIds: item.checkpointIds || [],
          extraCardKeys: item.id && item.id !== item.key ? [item.id] : [],
        });
        if (res.ok) {
          toast("已彻底删除");
          await loadArchive();
        }
      });
    }

    if (item.checkpointIds.length) {
      const diffs = await loadDiffsFor(item);
      const sec = document.getElementById("av-diff-section");
      if (!sec || state.selectedKey !== item.key) return;
      if (!diffs.length) {
        sec.innerHTML = `<div class="td-section-card"><div class="td-section-title"><span>变更文件 Diff</span></div><div class="td-side-empty">当前磁盘与快照一致，无文本差异。</div></div>`;
      } else {
        sec.innerHTML = diffs.map((entry) => {
          const { added, removed } = countDiffLines(entry.diff);
          const fullPath = entry.path || entry.name || "";
          return `
            <div style="margin-bottom:14px;">
              <div class="td-diff-head">
                <div class="td-diff-path" title="${esc(fullPath)}">${esc(fullPath)}</div>
                <div style="display:flex;align-items:center;gap:8px;flex-shrink:0;">
                  <span class="pill">${esc(statusFileLabel(entry.status))}</span>
                  <span class="td-diff-stats">
                    <span class="td-stat-add">+${added}</span>
                    <span class="td-stat-del">-${removed}</span>
                  </span>
                </div>
              </div>
              <div class="td-diff-wrap">
                ${renderSideBySideTable(entry)}
              </div>
            </div>
          `;
        }).join("");
      }
    }
  }

  async function loadArchive() {
    const res = await dispatch("hud.archive.list", { lang: state.lang });
    if (!res.ok || !res.data) {
      toast(res.error?.message || "加载归档失败", true);
      return;
    }
    state.archivedChats = new Set(res.data.archivedChats || []);
    state.archivedCards = new Set(res.data.archivedCards || []);
    state.items = mergeArchivedItems(res.data.ops || [], res.data.timeline || []);
    state.diffCache.clear();
    populateProjectFilter();
    renderSidebar();
  }

  function bindEvents() {
    document.getElementById("btn-av-refresh").addEventListener("click", () => loadArchive());
    document.getElementById("av-proj-filter").addEventListener("change", (e) => {
      state.projectFilter = e.target.value;
      renderSidebar();
    });
    document.getElementById("av-search").addEventListener("input", (e) => {
      state.search = e.target.value.trim();
      renderSidebar();
    });
    document.getElementById("av-sidebar").addEventListener("click", async (e) => {
      const unarchBtn = e.target.closest("[data-unarchive-chat]");
      if (unarchBtn) {
        e.stopPropagation();
        const key = unarchBtn.dataset.unarchiveChat;
        const res = await dispatch("hud.org.archive", { scope: "chat", key, archived: false });
        if (res.ok) {
          toast("已恢复整组对话");
          await loadArchive();
        }
        return;
      }
      const chatToggle = e.target.closest("[data-av-chat-toggle]");
      if (chatToggle) {
        const key = chatToggle.dataset.avChatToggle;
        const defaultOpen = chatToggle.dataset.avDefaultOpen === "1";
        if (defaultOpen) {
          if (state.collapsedChatKeys.has(key)) state.collapsedChatKeys.delete(key);
          else state.collapsedChatKeys.add(key);
        } else {
          if (state.expandedChatKeys.has(key)) state.expandedChatKeys.delete(key);
          else state.expandedChatKeys.add(key);
        }
        renderSidebar();
        return;
      }
      const btn = e.target.closest("[data-select-key]");
      if (btn) {
        state.selectedKey = btn.dataset.selectKey;
        renderSidebar();
      }
    });
  }

  window.__gbRefreshArchive = loadArchive;

  function boot() {
    const theme = localStorage.getItem("gb_plus_theme") || "light";
    document.documentElement.dataset.theme = theme;
    bindEvents();
    if (api()) {
      loadArchive();
    } else {
      window.addEventListener("pywebviewready", () => loadArchive(), { once: true });
    }
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
