"use strict";

window.GeminiBridgeHud.createTree = function createTree({ state, t, esc, dispatch, fmtTok }) {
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
            <span class="tree-caret${collapsed ? "" : " is-expanded"}" data-collapse-caret aria-hidden="true">&#9656;</span>
            <input type="checkbox" data-dir-chk="${esc(n.relPath)}" ${allSel ? "checked" : ""} />
            <span>${esc(n.name)}</span>
          </div>
          <div class="collapse-slot" data-collapse-body><div class="tree-children${collapsed ? " collapsed" : ""}">
            ${renderTreeNodes(n.children)}
          </div></div>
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

  function setTreeFilter(value) {
    state.filter = value.trim();
    renderTree();
  }

  function clearTreeSelection() {
    state.selectedPaths.clear();
    renderTree();
  }

  function handleSelectionChange(e) {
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
  }

  function handleTreeClick(e, redrawDisclosure) {
    if (e.target.matches("[data-dir-chk]")) return true;
    const dirHead = e.target.closest("[data-toggle-dir]");
    if (dirHead) {
      const p = dirHead.dataset.toggleDir;
      if (state.expandedDirs.has(p)) state.expandedDirs.delete(p);
      else state.expandedDirs.add(p);
      if (state.filter) renderTree();
      else redrawDisclosure("data-toggle-dir", p, ".tree-dir", renderTree, state.expandedDirs.has(p));
      return true;
    }
    return false;
  }

  return { renderTree, loadTree, updateSelectionStats, setTreeFilter, clearTreeSelection, handleSelectionChange, handleTreeClick };
};
