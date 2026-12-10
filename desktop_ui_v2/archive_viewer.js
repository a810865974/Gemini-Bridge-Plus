(() => {
  "use strict";

  const state = {
    lang: localStorage.getItem("gb_plus_lang") === "en" ? "en" : "zh-CN",
    items: [],
    archivedChats: new Set(),
    archivedCards: new Set(),
    selectedKey: "",
    projectFilter: "",
    search: "",
    diffCache: new Map(),
  };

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
      .map((b) => `
        <div class="av-chat-group">
          <div class="av-chat-head">
            <div class="av-chat-title" title="${esc(b.chatTitleFull || b.chatTitle)}">${esc(b.chatTitle)}</div>
            ${b.isChatArchived ? `
              <span class="av-chat-actions">
                <button type="button" class="btn btn-secondary btn-xs" data-unarchive-chat="${esc(b.key)}">${state.lang === "en" ? "Restore" : "恢复"}</button>
              </span>` : ""}
          </div>
          <div class="av-chat-turns">
            ${b.turns.map((it) => `
              <button type="button" class="av-turn-btn${it.key === state.selectedKey ? " active" : ""}" data-select-key="${esc(it.key)}">
                <div class="av-turn-top">
                  <span class="av-turn-title" title="${esc(it.turnPrompt || it.title)}">${esc(it.title)}</span>
                  <span class="av-turn-time">${esc(fmtTime(it.updatedAt))}</span>
                </div>
                <div class="av-turn-sub">${esc(it.project || "—")} · ${it.steps.length} 步 · ${it.files.length} 个文件</div>
              </button>
            `).join("")}
          </div>
        </div>
      `)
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

    const stepsHtml = item.steps.length
      ? `<div>
          <div class="av-section-title">执行步骤 (${item.steps.length})</div>
          <div class="av-step-list">
            ${item.steps.map((st, idx) => `
              <div class="av-step-row">
                <span>${idx + 1}.</span>
                <strong>${esc(st.action || "")}</strong>
                <span class="av-step-summary" title="${esc(st.summary || "")}">${esc(st.summary || "")}</span>
                <span class="av-turn-time">${esc(fmtTime(st.createdAt))}</span>
              </div>
            `).join("")}
          </div>
        </div>`
      : "";

    main.innerHTML = `
      <div class="av-detail-head">
        <div style="min-width:0;">
          <h2 class="av-detail-title">${esc(item.title)}</h2>
          <div class="td-meta">${esc(item.chatTitleFull || item.chatTitle || "历史 / 未归属对话")} · ${esc(item.project || "—")} · ${esc(fmtTime(item.updatedAt))}</div>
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
        ${item.checkpointIds.length ? `<div class="av-section-title">文件改动 Diff (加载中...)</div>` : ""}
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
        sec.innerHTML = `<div class="av-section-title">文件改动 Diff</div><div class="td-side-empty">当前磁盘与快照一致，无文本差异。</div>`;
      } else {
        sec.innerHTML = `<div class="av-section-title">文件改动 Diff (${diffs.length} 个文件)</div>` +
          diffs.map((d) => `
            <div class="av-diff-block">
              <div class="av-diff-path">${esc(d.path || "")}</div>
              <pre class="av-diff-pre">${esc(d.diff || "无文本差异")}</pre>
            </div>
          `).join("");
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
