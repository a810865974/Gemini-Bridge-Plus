(() => {
  "use strict";

  const state = {
    projects: [],
    selectedProjectId: "",
    tree: [],
    fileIndex: new Map(),
    selectedPaths: new Set(),
    expandedDirs: new Set(),
    filter: "",
    checkpoints: [],
    dockEnabled: false,
    wideMode: false,
  };

  function api() {
    return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
  }

  async function dispatch(op, payload = {}) {
    const bridge = api();
    if (!bridge) return { ok: false, error: { message: "桌面桥接未就绪" } };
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
      sel.innerHTML = `<option value="">未登记项目（请先在主控制台添加）</option>`;
      state.selectedProjectId = "";
      document.getElementById("hud-tree").innerHTML = `<div class="empty-state">尚未登记工作区目录。</div>`;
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
    const box = document.getElementById("hud-approvals");
    const pending = (approvals || []).filter((a) => !a.status || a.status === "pending");
    if (!pending.length) {
      box.classList.add("hidden");
      box.innerHTML = "";
      return;
    }
    box.classList.remove("hidden");
    box.innerHTML = pending
      .map((a) => {
        const title = a.summary || a.action || a.tool || "待审批操作";
        return `
      <div class="hud-appr-item">
        <div class="hud-appr-title">⚠ ${esc(title)}</div>
        <div class="hud-appr-actions">
          <button type="button" class="btn btn-primary btn-xs" data-hud-decide="${esc(a.id)}" data-decision="allow_once">允许一次</button>
          <button type="button" class="btn btn-danger-soft btn-xs" data-hud-decide="${esc(a.id)}" data-decision="deny">拒绝</button>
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
    document.getElementById("hud-sel-stats").textContent = `已选 ${count} 个文件 · 约 ${fmtTok(totalTok)} tokens`;
    document.getElementById("btn-copy-ctx").disabled = count === 0;
  }

  function renderTree() {
    const wrap = document.getElementById("hud-tree");
    const filtered = filterNodes(state.tree, state.filter);
    if (!filtered.length) {
      wrap.innerHTML = `<div class="empty-state">${state.filter ? "没有匹配的文件" : "目录为空或无文本文件"}</div>`;
    } else {
      wrap.innerHTML = renderTreeNodes(filtered);
    }
    updateSelectionStats();
  }

  async function loadTree() {
    if (!state.selectedProjectId) return;
    const wrap = document.getElementById("hud-tree");
    wrap.innerHTML = `<div class="empty-state">正在扫描项目文件树...</div>`;
    const res = await dispatch("hud.tree", { projectId: state.selectedProjectId });
    if (!res.ok) {
      wrap.innerHTML = `<div class="empty-state">${esc(res.error?.message || "加载文件树失败")}</div>`;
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

  async function loadTimeMachine() {
    const res = await dispatch("checkpoints.list", { limit: 30 });
    const items = (res.ok && res.data && res.data.items) || [];
    state.checkpoints = items;
    const badge = document.getElementById("hud-cp-count");
    badge.textContent = String(items.length);
    badge.classList.toggle("hidden", items.length === 0);

    const list = document.getElementById("hud-tm-list");
    if (!items.length) {
      list.innerHTML = `<div class="empty-state">暂无改前快照。每次修改代码前都会自动留存一份防悔快照。</div>`;
      return;
    }
    list.innerHTML = items
      .map((cp) => {
        const files = (cp.files || []).map((f) => f.path || f).slice(0, 3).join(", ");
        const extra = (cp.files || []).length > 3 ? ` 等 ${(cp.files || []).length} 个` : "";
        const isUndo = (cp.action || cp.tool) === "pre-restore";
        return `
      <div class="tm-card">
        <div class="tm-card-top">
          <span>${esc(cp.id)} ${isUndo ? '<span class="pill ok">撤销快照</span>' : `<span class="pill">${esc(cp.action || cp.tool || "edit")}</span>`}</span>
          <span class="muted" style="font-size:10.5px;">${esc(formatLocalTime(cp.createdAt || cp.created_at || ""))}</span>
        </div>
        <div class="tm-card-meta">${esc(files + extra || cp.reason || "")}</div>
        <div class="tm-card-actions">
          <button type="button" class="btn btn-secondary btn-xs" data-tm-diff="${esc(cp.id)}">双栏 Diff</button>
          <button type="button" class="btn btn-danger-soft btn-xs" data-tm-restore="${esc(cp.id)}">回滚</button>
        </div>
      </div>`;
      })
      .join("");
  }

  function renderSideBySideDiff(diffItems) {
    if (!diffItems || !diffItems.length) {
      return `<div class="empty-state">当前磁盘文件与该快照完全一致，无差异。</div>`;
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
        <thead><tr><th class="sbs-ln">旧</th><th>快照前</th><th class="sbs-ln">新</th><th>当前磁盘</th></tr></thead>
        <tbody>${rows.join("") || '<tr><td colspan="4" class="muted">无文本差异</td></tr>'}</tbody>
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
    btn.textContent = state.dockEnabled ? "磁吸伴随：开" : "磁吸伴随：关";
    if (!state.dockEnabled) {
      hint.textContent = "未开启磁吸";
    } else if (st.target) {
      hint.textContent = `已吸附 ${st.target.process}`;
      hint.title = st.target.title || "";
    } else {
      hint.textContent = "等待 Gemini 窗口...";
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
        if (tab === "timemachine") loadTimeMachine();
      });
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
      toast(`文件树已刷新（共 ${state.fileIndex.size} 个文件）`);
    });
    document.getElementById("btn-tm-refresh").addEventListener("click", async () => {
      await loadTimeMachine();
      toast(`时光机已刷新（共 ${state.checkpoints.length} 条快照）`);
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
      if (!res.ok) return toast(res.error?.message || "组装上下文失败", true);
      const copyRes = await api().copy_text(res.data.markdown || "");
      if (copyRes && copyRes.ok) {
        toast(`已复制 ${res.data.fileCount} 个文件（约 ${fmtTok(res.data.approxTokens)} tokens）到剪贴板`);
      } else {
        toast("写入剪贴板失败", true);
      }
    });

    document.getElementById("btn-hud-dock").addEventListener("click", async () => {
      const bridge = api();
      if (!bridge || !bridge.hud_set_dock) return;
      const res = await bridge.hud_set_dock(!state.dockEnabled);
      if (!res.ok && res.error) toast(res.error, true);
      await syncDockStatus();
    });

    document.getElementById("btn-hud-31").addEventListener("click", async () => {
      const bridge = api();
      if (!bridge || !bridge.hud_arrange_3_1) return;
      const res = await bridge.hud_arrange_3_1();
      if (res.ok) {
        toast(`已完成 3:1 排版（${res.target?.process || "Gemini"} 左 75% · 侧窗右 25%）`);
        await syncDockStatus();
      } else {
        toast(res.error || "3:1 排版失败", true);
      }
    });

    const toggleWide = async () => {
      const bridge = api();
      if (!bridge || !bridge.hud_resize) return;
      state.wideMode = !state.wideMode;
      await bridge.hud_resize(state.wideMode ? 780 : 420);
      document.getElementById("btn-hud-wide").textContent = state.wideMode ? "⬌ 窄" : "⬌ 宽";
    };
    document.getElementById("btn-hud-wide").addEventListener("click", toggleWide);
    document.getElementById("btn-diff-widen").addEventListener("click", toggleWide);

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
        toast(res.ok ? "已处理审批" : res.error?.message || "审批失败", !res.ok);
        await loadProjects();
        return;
      }

      const diffBtn = e.target.closest("[data-tm-diff]");
      if (diffBtn) {
        const id = diffBtn.dataset.tmDiff;
        const res = await dispatch("checkpoints.diff", { id });
        if (!res.ok) return toast(res.error?.message || "读取 Diff 失败", true);
        const panel = document.getElementById("hud-diff-panel");
        document.getElementById("hud-diff-title").textContent = `双栏 Diff · ${id}`;
        document.getElementById("hud-diff-body").innerHTML = renderSideBySideDiff(res.data.diffs || []);
        panel.classList.remove("hidden");
        return;
      }

      const resBtn = e.target.closest("[data-tm-restore]");
      if (resBtn) {
        const id = resBtn.dataset.tmRestore;
        if (!confirm(`确认将文件回滚到快照 ${id}？（回滚前会自动生成撤销快照）`)) return;
        let res = await dispatch("checkpoints.restore", { id, force: false });
        if (res.ok && res.data && res.data.conflict) {
          const names = (res.data.conflicts || []).map((c) => c.path).join("、");
          if (confirm(`检测到文件在快照后被外部修改：${names}\n\n是否强制覆盖回滚？（仍会自动生成撤销快照）`)) {
            res = await dispatch("checkpoints.restore", { id, force: true });
          } else {
            return;
          }
        }
        if (res.ok && res.data && res.data.ok) {
          const undo = res.data.undo_checkpoint_id ? `（撤销快照 ${res.data.undo_checkpoint_id}）` : "";
          toast(`已回滚 ${res.data.restored_count || 0} 个文件${undo}`);
          await loadTimeMachine();
        } else {
          toast((res.data && res.data.error) || res.error?.message || "回滚失败", true);
        }
      }
    });
  }

  async function pollLoop() {
    const res = await dispatch("dashboard.get");
    if (res.ok && res.data) {
      renderApprovals(res.data.approvals || []);
    }
    await syncDockStatus();
  }

  async function boot() {
    applyThemeFromStorage();
    bindEvents();
    await loadProjects();
    await loadTree();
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
