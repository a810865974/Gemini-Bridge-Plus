(() => {
  "use strict";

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

  const { api, dispatch, esc, toast: rawToast, fmtTime, fmtFullTime, applyTheme, syncSavedTheme } = window.GBUiCommon;
  const { countDiffLines, renderSideBySideTable } = window.taskDetailDiff;

  const toast = (msg, isErr = false) => rawToast(msg, isErr, 3000);

  const AV_DIFF_I18N = {
    "zh-CN": {
      "td.diffEmpty": "当前磁盘与任务开始前一致，无文本差异。",
      "td.diffOld": "旧",
      "td.diffBefore": "任务开始前",
      "td.diffNew": "新",
      "td.diffCurrent": "当前磁盘",
      "td.diffNoText": "无文本差异",
      "td.diffTruncated": "文件较大，Diff 已截断显示。",
    },
    en: {
      "td.diffEmpty": "No text diff",
      "td.diffOld": "Old",
      "td.diffBefore": "Before Task",
      "td.diffNew": "New",
      "td.diffCurrent": "Current Disk",
      "td.diffNoText": "No text diff",
      "td.diffTruncated": "Diff truncated for large file.",
    },
  };

  function tDiff(key) {
    const dict = AV_DIFF_I18N[state.lang] || AV_DIFF_I18N["zh-CN"];
    return dict[key] || AV_DIFF_I18N["zh-CN"][key] || key;
  }

  function statusFileLabel(st) {
    const s = String(st || "modified").toLowerCase();
    if (state.lang === "en") {
      if (s === "created" || s === "new" || s === "added") return "Created";
      if (s === "deleted" || s === "removed") return "Deleted";
      return "Modified";
    }
    if (s === "created" || s === "new" || s === "added") return "新增";
    if (s === "deleted" || s === "removed") return "已删除";
    return "已修改";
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
      const key = g.orgKey;
      map.set(key, {
        key,
        id: g.id,
        chatKey: g.chatKey,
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
        uiSummary: g.uiSummary || "",
        steps: g.steps || [],
        usageSummary: g.usageSummary,
        files: g.files || [],
        checkpointIds: g.checkpointIds || [],
      });
    }
    for (const c of tlList || []) {
      const key = c.orgKey;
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
          chatKey: c.chatKey,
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
        const summaries = (it.steps || []).map((st) => st?.uiSummary || st?.jobRef?.uiSummary || "").filter(Boolean).join(" ");
        const hay = `${it.chatTitleFull} ${it.title} ${it.turnPrompt} ${it.uiSummary || ""} ${summaries} ${it.project}`.toLowerCase();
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
              const latestSummary = it.uiSummary || [...(it.steps || [])].reverse().map((st) => st?.uiSummary || st?.jobRef?.uiSummary || "").find(Boolean);
              if (latestSummary) tipParts.push(latestSummary);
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
    if (window.opsChat.deferRefresh(main, item?.key, () => renderMain(item))) return;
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

    const { ordinarySteps, chatHtml } = window.opsChat.render(item.steps, {
      usage: item.usageSummary,
      lang: state.lang, esc, formatTime: fmtFullTime,
      formatAction: (action) => window.gbLabels.formatActionLabel(action, state.lang),
      formatStatus: (status) => window.gbLabels.formatStepStatus(status, state.lang),
    });
    const stepsHtml = ordinarySteps.length
      ? `<div class="td-ops-list">
            ${ordinarySteps.map(({ st, idx }) => {
              const isErr = /err|fail|deny|denied|cancel|expired|interrupted|timed_out|timeout/i.test(st.status || "");
              const icon = st.running ? "🔄" : isErr ? "⚠️" : "✅";
              const pillCls = st.running ? "info" : isErr ? "warn" : "ok";
              return `
                <div class="td-ops-step">
                  <div class="td-ops-head">
                    <div class="td-ops-head-left">
                      <span class="td-ops-idx">#${idx + 1}</span>
                      <span>${icon}</span>
                      <strong title="${esc(st.action || "")}">${esc(window.gbLabels.formatActionLabel(st.action, state.lang))}</strong>
                    </div>
                    <span class="pill ${pillCls}">${esc(window.gbLabels.formatStepStatus(st.status, state.lang))}</span>
                  </div>
                  <div class="td-ops-meta">
                    <span>${esc(fmtFullTime(st.createdAt || ""))}</span>
                    ${st.projectId ? `<span>· ${esc(st.projectId)}</span>` : ""}
                    ${st.source ? `<span>· ${esc(st.source)}</span>` : ""}
                  </div>
                  ${st.summary ? `<div class="td-ops-summary">${esc(st.summary)}</div>` : ""}
                  ${st.log ? `<pre class="td-ops-log">${esc(st.log)}</pre>` : ""}
                </div>
              `;
            }).join("")}
          </div>`
      : "";

    window.opsChat.replaceCard(main, item.key, `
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
      ${chatHtml}
      ${stepsHtml}
      <div id="av-diff-section">
        ${item.checkpointIds.length ? `<div class="td-section-card"><div class="td-section-title"><span>变更文件 Diff</span><span class="pill">加载中...</span></div></div>` : ""}
      </div>
    `);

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
      const sec = document.getElementById("av-diff-section");
      const diffs = await loadDiffsFor(item);
      if (!sec?.isConnected || state.selectedKey !== item.key) return;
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
                ${renderSideBySideTable(entry, { t: tDiff, esc })}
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
    applyTheme();
    bindEvents();
    window.addEventListener("storage", (event) => {
      if (event.key === "gb_plus_theme") applyTheme();
    });
    const start = () => {
      syncSavedTheme();
      loadArchive();
    };
    if (api()) {
      start();
    } else {
      window.addEventListener("pywebviewready", start, { once: true });
    }
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
