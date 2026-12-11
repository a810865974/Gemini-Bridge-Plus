"use strict";

window.GeminiBridgeHud.createCards = function createCards({ state, t, esc, dispatch, api, toast }) {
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
    permission_confirm: "权限确认",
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
    if (act === "permission_confirm" && state.lang === "en") return "Permission confirmation";
    const key = String(act || "").trim();
    if (state.lang === "en") return key || "tool";
    return ACTION_ZH[key] ? `${ACTION_ZH[key]}` : (key || "本地操作");
  }

  const hudListSignatures = new WeakMap();
  const lastMarkup = new WeakMap();

  function replaceHudList(list, html, signature) {
    if (lastMarkup.get(list) === html) {
      hudListSignatures.set(list, signature);
      return;
    }
    const focused = document.activeElement;
    const action = focused && list.contains(focused) && focused !== list
      ? Array.from(focused.attributes).find((attr) => attr.name.startsWith("data-"))
      : null;
    const scrollTop = list.scrollTop;
    const scrollLeft = list.scrollLeft;
    list.innerHTML = html;
    lastMarkup.set(list, html);
    hudListSignatures.set(list, signature);
    if (action) {
      const replacement = Array.from(list.querySelectorAll(`[${action.name}]`))
        .find((el) => el.getAttribute(action.name) === action.value);
      if (!replacement) list.tabIndex = -1;
      (replacement || list).focus({ preventScroll: true });
    }
    list.scrollTop = scrollTop;
    list.scrollLeft = scrollLeft;
  }

  const isOpsError = (status) => /err|fail|deny|denied|cancel|expired|interrupted|timed_out|timeout/i.test(status || "");
  const showOpsStep = (step) => step.action === "agent_job_status"
    ? isOpsError(step.status)
    : !step.hiddenInSteps;

  function renderOpsGroups() {
    const allGroups = (state.opsGroups || []).filter((g) => (g.steps || []).some(showOpsStep));
    const groups = state.selectedProjectId
      ? allGroups.filter((g) => !g.projectId || g.projectId === state.selectedProjectId)
      : allGroups;

    const list = document.getElementById("hud-ops-list");
    if (!list) return;
    const signature = JSON.stringify([
      state.lang, state.opsArchivedCount, groups, [...state.opsChatExpansion], [...state.opsCardExpansion],
    ]);
    if (hudListSignatures.get(list) === signature) return;

    const badge = document.getElementById("hud-ops-count");
    if (badge) {
      badge.textContent = String(groups.length);
      badge.classList.toggle("hidden", groups.length === 0);
    }

    if (!groups.length) {
      const archBtn = state.opsArchivedCount > 0
        ? `<div style="margin-top:8px;"><button type="button" class="btn btn-secondary btn-xs" data-open-archive="1">${esc(t("hud.viewArchivedBtn", { count: state.opsArchivedCount }))}</button></div>`
        : "";
      replaceHudList(list, `<div class="empty-state">${esc(t("hud.noOps"))}${archBtn}</div>`, signature);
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
      const candFull = g.chatTitleFull || g.chatTitle || "";
      if (candFull && (!b.chatTitleFull || candFull.length > b.chatTitleFull.length)) {
        b.chatTitleFull = candFull;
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
        const engine = ek === "codex" ? "Codex" : ek === "agy" ? "AGY" : ek.toUpperCase();
        const models = eb.models?.map((model) => window.formatModelLabel({ model, lang: state.lang }));
        const efforts = eb.efforts?.map((effort) => window.formatModelLabel({ effort, lang: state.lang }));
        const config = [models?.join("/"), efforts?.join("/")].filter(Boolean).join(" ");
        const label = config ? `${engine} (${config})` : engine;
        const tLine = formatTokenLine(eb);
        lines.push(tLine ? `${label}：${tLine}` : label);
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
      const base = String(st.summary || st.action || "").replace(/^\[(?:Codex|AGY)\s*·[^\]]*\]\s*/i, "").trim();
      if (base) lines.push(base);
      if (st.model || st.effort) {
        const engine = st.engine === "codex" ? "Codex" : st.engine === "agy" ? "AGY" : st.engine;
        lines.push(window.formatModelLabel({ ...st, engine, lang: state.lang }));
      }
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
        const head = [window.formatModelLabel({ ...ref, engine: engLabel, lang: state.lang }), ref.status].filter(Boolean).join(" · ");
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
      const expanded = state.opsCardExpansion.get(g.id) ?? defaultOpen;
      const entries = window.opsChat.displayEntries(g.steps || []);
      const hasEngine = ["codex", "agy"].some((engine) => g.usageSummary?.byEngine?.[engine])
        || (g.steps || []).some((step) => ["agent_consult", "agent_delegate"].includes(step.action)
          && ["codex", "agy"].includes(step.engine || step.jobRef?.engine));
      const statusPill = active
        ? `<span class="pill warn">🔄 ${esc(t("hud.statusRunning"))}</span>`
        : g.hasError
          ? `<span class="pill ${hasEngine ? "model-warn" : "warn"}">${esc(t("hud.opsFailed"))}</span>`
          : `<span class="pill ${hasEngine ? "model-done" : "ok"}">${esc(t("hud.statusDone"))}</span>`;
      const countPill = `<span class="pill">${esc(t("hud.opsCountBadge", { count: entries.length }))}</span>`;
      const filesPill = g.fileCount
        ? `<span class="pill">${esc(t("hud.filesBadge", { count: g.fileCount }))}</span>`
        : "";

      const refsByJob = new Map();
      for (const step of g.steps || []) {
        const ref = step.jobRef;
        const id = ref?.jobId || step.jobId;
        if (id && ref) refsByJob.set(id, { ...refsByJob.get(id), ...ref });
      }
      const reversedEntries = [...entries].reverse();
      const expandedBody = expanded
        ? `<div class="tl-active-steps">${reversedEntries
            .map(({ st: step, items }, idx) => {
              const st = step || items[items.length - 1].st;
              const groupCount = items?.length || 1;
              const icon = st.running ? "🔄" : isOpsError(st.status) ? "⚠️" : "✅";
              const rawSummary = String(st.summary || "");
              const engMatch = rawSummary.match(/^\[(Codex|AGY)\s*·\s*([^\]]+)\]\s*(.*)$/);
              const actionLabel = formatActionLabel(st.action);
              let labelHtml = "";
              const id = st.jobId || st.jobRef?.jobId;
              const ref = { ...refsByJob.get(id), ...st.jobRef };
              const engine = String(st.engine || ref.engine || engMatch?.[1] || "").toLowerCase();
              const legacy = engMatch?.[2]?.trim() || "";
              const legacyEffort = legacy.match(/^(low|medium|high|xhigh)$/i)?.[1];
              const hasBadge = ["codex", "agy"].includes(engine)
                && (engMatch || ["agent_consult", "agent_delegate"].includes(st.action));
              let modelTip = "";
              if (groupCount > 1) {
                const count = state.lang === "en" ? `${groupCount} times` : `${groupCount} 次`;
                labelHtml = esc(`${actionLabel} · ${count}`);
              } else if (hasBadge) {
                modelTip = window.formatModelLabel({
                  model: st.model || ref.model || (!legacyEffort && legacy),
                  effort: st.effort || ref.effort || legacyEffort,
                  engine, lang: state.lang,
                });
                const iconPath = engine === "codex" ? "icons/avatar-gpt.png" : "icons/avatar-agy.png";
                const rest = engMatch?.[3] ? ` · ${engMatch[3].slice(0, 48)}` : "";
                labelHtml = `<span class="ops-engine-tag eng-${engine}" title="${esc(modelTip)}" aria-label="${esc(modelTip)}"><img src="${iconPath}" alt="" /><span>${esc(modelTip)}</span></span><span class="ops-step-brief">${esc(actionLabel + rest)}</span>`;
              } else {
                let cleanSummary = rawSummary.trim();
                if (actionLabel && cleanSummary.startsWith(actionLabel)) {
                  cleanSummary = cleanSummary.slice(actionLabel.length).replace(/^[\s·:\-—]+/, "");
                }
                const brief = cleanSummary ? ` · ${cleanSummary.slice(0, 60)}` : "";
                labelHtml = `${esc(actionLabel)}${esc(brief)}`;
              }
              const stepTip = groupCount > 1
                ? items.map(({ st }) => buildStepTooltip(st)).filter(Boolean).join("\n")
                : [modelTip, buildStepTooltip(st)].filter(Boolean).join("\n");
              return `
              <div class="ops-step-row" title="${esc(stepTip)}">
                <span class="ops-step-idx">${reversedEntries.length - idx}.</span>
                <span>${icon}</span>
                <span class="ops-step-name${hasBadge ? " has-engine" : ""}">${labelHtml}</span>
                <span class="ops-step-time">${esc(formatLocalTime(st.createdAt).slice(11, 16))}</span>
              </div>`;
            })
            .join("")}</div>`
        : "";

      const collapsedPreview = !expanded && entries.length
        ? `<div class="tl-card-files">${esc(
            entries
              .slice(-3)
              .map(({ st: step, items }) => {
                const st = step || items[items.length - 1].st;
                return st.action === "project_inspect" && items?.length === 1 && st.summary
                  ? st.summary : formatActionLabel(st.action);
              })
              .join(" → ")
          )}</div>`
        : "";

      const usageTip = buildTurnUsageTooltip(g.usageSummary);
      const baseTitleTip = g.turnPrompt || g.title;
      const titleTooltip = usageTip ? `${baseTitleTip}\n${usageTip}` : baseTitleTip;
      const orgKey = g.orgKey || g.turnId || g.id;
      const actIds = (g.steps || []).map((s) => s.id).filter(Boolean).join(",");
      const cpIds = (g.checkpointIds || []).join(",");

      return `
      <div class="tl-card${active ? " is-active" : ""}${expanded ? " is-expanded" : ""}" data-ops-toggle="${esc(g.id)}" data-ops-default-open="${defaultOpen ? "1" : "0"}" data-ctx-card-key="${esc(orgKey)}" data-ctx-card-id="${esc(g.id)}" data-ctx-card-title="${esc(g.title)}" data-ctx-turn-id="${esc(g.turnId || "")}" data-ctx-chat-id="${esc(g.chatId || "")}" data-ctx-act-ids="${esc(actIds)}" data-ctx-cp-ids="${esc(cpIds)}">
        <div class="tl-card-head">
          <span class="tl-card-chevron" aria-hidden="true" data-collapse-caret><svg viewBox="0 0 12 12"><path d="M3 1.8 L10 6 L3 10.2 Z" fill="currentColor"/></svg></span>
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
        <div class="collapse-slot" data-collapse-body>${expandedBody}</div>
        ${collapsedPreview}
      </div>`;
    };

    const html = buckets
      .map((b, idx) => {
        const defaultOpen = idx === 0 || b.hasActive;
        const chatExpanded = state.opsChatExpansion.get(b.key) ?? defaultOpen;
        const displayTitle = b.chatTitle || t("hud.otherChatGroup");
        const fullTitle = b.chatTitleFull || displayTitle;
        const metaText = `${t("hud.turnsBadge", { count: b.turns.length })} · ${formatLocalTime(b.updatedAt)}`;
        const allActIds = b.turns.flatMap((x) => (x.steps || []).map((s) => s.id).filter(Boolean)).join(",");
        const allCpIds = b.turns.flatMap((x) => x.checkpointIds || []).join(",");
        return `
      <div class="ops-chat-group${chatExpanded ? " is-expanded" : ""}${b.hasActive ? " is-active" : ""}">
        <div class="ops-chat-head" data-chat-toggle="${esc(b.key)}" data-chat-default-open="${defaultOpen ? "1" : "0"}" data-ctx-chat-key="${esc(b.key)}" data-ctx-chat-id="${esc(b.chatId)}" data-ctx-chat-title="${esc(fullTitle)}" data-ctx-act-ids="${esc(allActIds)}" data-ctx-cp-ids="${esc(allCpIds)}">
          <span class="ops-chat-chevron" aria-hidden="true" data-collapse-caret><svg viewBox="0 0 12 12"><path d="M3 1.8 L10 6 L3 10.2 Z" fill="currentColor"/></svg></span>
          <div class="ops-chat-title" title="${esc(fullTitle)}">${esc(displayTitle)}</div>
          <span class="ops-chat-meta">${esc(metaText)}</span>
        </div>
        <div class="collapse-slot" data-collapse-body>${chatExpanded ? `<div class="ops-chat-body">${b.turns.map((turn, tIdx) => renderTurnCard(turn, idx === 0 && tIdx === 0)).join("")}</div>` : ""}</div>
      </div>`;
      })
      .join("");
    replaceHudList(list, html, signature);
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

  function renderTimeline() {
    const allItems = state.timeline || [];
    const items = state.selectedProjectId
      ? allItems.filter((c) => !c.project || c.project === state.selectedProjectId)
      : allItems;
    const list = document.getElementById("hud-tl-list");
    if (!list) return;
    const signature = JSON.stringify([
      state.lang, state.tlArchivedCount, items, [...state.timelineChatExpansion], [...state.timelineCardExpansion],
    ]);
    if (hudListSignatures.get(list) === signature) return;

    const badge = document.getElementById("hud-tl-count");
    if (badge) {
      badge.textContent = String(items.length);
      badge.classList.toggle("hidden", items.length === 0);
    }

    if (!items.length) {
      const archBtn = state.tlArchivedCount > 0
        ? `<div style="margin-top:8px;"><button type="button" class="btn btn-secondary btn-xs" data-open-archive="1">${esc(t("hud.viewArchivedBtn", { count: state.tlArchivedCount }))}</button></div>`
        : "";
      replaceHudList(list, `<div class="empty-state">${esc(t("hud.noTimeline"))}${archBtn}</div>`, signature);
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
      const expanded = state.timelineCardExpansion.get(card.id) ?? defaultOpen;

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
          <span class="tl-card-chevron" aria-hidden="true" data-collapse-caret><svg viewBox="0 0 12 12"><path d="M3 1.8 L10 6 L3 10.2 Z" fill="currentColor"/></svg></span>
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
        <div class="collapse-slot" data-collapse-body>${expandedBody}</div>
        ${!expanded && fileSummary ? `<div class="tl-card-files" title="${esc(files.join("\n"))}">${esc(fileSummary)}</div>` : ""}
      </div>`;
    };

    const html = buckets
      .map((b, idx) => {
        const defaultOpen = idx === 0 || b.hasActive;
        const chatExpanded = state.timelineChatExpansion.get(b.key) ?? defaultOpen;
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
          <span class="ops-chat-chevron" aria-hidden="true" data-collapse-caret><svg viewBox="0 0 12 12"><path d="M3 1.8 L10 6 L3 10.2 Z" fill="currentColor"/></svg></span>
          <div class="ops-chat-title" title="${esc(fullTitle)}">${esc(displayTitle)}</div>
          <span class="ops-chat-meta">${esc(metaParts.join(" · "))}</span>
        </div>
        <div class="collapse-slot" data-collapse-body>${chatExpanded ? `<div class="ops-chat-body">${b.turns.map((card, cIdx) => renderTlCard(card, idx === 0 && cIdx === 0)).join("")}</div>` : ""}</div>
      </div>`;
      })
      .join("");
    replaceHudList(list, html, signature);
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

  return { renderOpsGroups, renderTimeline, loadTimeline, openOpsDetail, openTaskDetail, showOpsStep, shortFileName };
};
