export function createProjectsPanel({ state, api, dispatch, t, toast, esc, refreshAll }) {
  function renderProjects() {
    const dash = state.dashboard || {};
    const projects = dash.projects || [];
    const conns = dash.connections || [];
    document.getElementById("proj-count").textContent = t("projects.count", { n: projects.length });

    if (!state.selectedProjectId && projects.length) {
      state.selectedProjectId = (projects.find((p) => p.isDefault) || projects[0]).id;
    }
    if (!state.selectedConnId && conns.length) {
      state.selectedConnId = conns[0].id;
    }

    const listEl = document.getElementById("projects-list");
    if (!projects.length) {
      listEl.innerHTML = `<div class="empty-state">${esc(t("projects.empty"))}</div>`;
    } else {
      listEl.innerHTML = projects
        .map(
          (p) => `
      <div class="row-item ${p.id === state.selectedProjectId ? "selected" : ""}" data-select-proj="${esc(p.id)}" style="cursor:pointer;">
        <div class="row-main">
          <div class="row-title">${esc(p.id)} ${p.isDefault ? `<span class="pill ok">${esc(t("projects.default"))}</span>` : ""}</div>
          <div class="row-sub">${esc(p.path)}</div>
        </div>
        <button type="button" class="btn btn-ghost btn-xs" data-remove-proj="${esc(p.id)}">${esc(t("projects.remove"))}</button>
      </div>`
        )
        .join("");
    }

    const connSel = document.getElementById("perm-conn-select");
    connSel.innerHTML = conns.length
      ? conns.map((c) => `<option value="${esc(c.id)}" ${c.id === state.selectedConnId ? "selected" : ""}>${esc(c.label)}</option>`).join("")
      : `<option value="">${esc(t("projects.noConns"))}</option>`;

    const permEl = document.getElementById("perm-panel");
    if (!state.selectedProjectId || !state.selectedConnId) {
      permEl.innerHTML = `<div class="empty-state">${esc(t("projects.needSetup"))}</div>`;
      return;
    }

    const row = (dash.policies || []).find(
      (r) => r.projectId === state.selectedProjectId && r.policy && r.policy.connectionId === state.selectedConnId
    );
    const policy = row
      ? row.policy
      : { connectionId: state.selectedConnId, read: "allow", write: "ask", delete: "ask", push: "deny", power: "deny", command: "ask", commandAllowPrefixes: [], tasks: {}, plugins: {} };
    const revision = row ? row.revision : 0;

    const coreKeys = [
      ["read", t("perm.read")],
      ["write", t("perm.write")],
      ["delete", t("perm.delete")],
      ["command", t("perm.command")],
      ["push", t("perm.push")],
    ];

    const modeList = ["allow", "ai_auto", "ai_assist", "ask", "deny"];
    const selectHtml = (scope, key, val) => {
      const cur = modeList.includes(val) ? val : "ask";
      return `<select class="perm-select mode-${cur}" data-perm-scope="${scope}" data-perm-key="${esc(key)}" data-rev="${revision}">
      ${modeList.map((m) => `<option value="${m}" ${cur === m ? "selected" : ""}>${esc(t(`perm.${m}`))}</option>`).join("")}
    </select>`;
    };

    const plugins = (dash.plugins || []).filter((pl) => !pl.builtinCore);
    const pluginRows = plugins
      .map((pl) => {
        const val = (policy.plugins && policy.plugins[pl.permissionKey]) || "ask";
        return `<div class="perm-row"><div class="perm-row-label"><div class="perm-row-title" title="${esc(pl.name)}">${esc(pl.name)}</div><div class="small muted">${esc(pl.permissionKey)}</div></div>${selectHtml("plugin", pl.permissionKey, val)}</div>`;
      })
      .join("");

    permEl.innerHTML = `
    <div class="row-actions" style="margin-bottom:6px;">
      <button type="button" class="btn btn-secondary btn-xs" id="btn-preset-ask">${esc(t("perm.presetAsk"))}</button>
      <button type="button" class="btn btn-secondary btn-xs" id="btn-preset-ai">${esc(t("perm.presetAi"))}</button>
      <button type="button" class="btn btn-secondary btn-xs" id="btn-preset-allow">${esc(t("perm.presetAllow"))}</button>
    </div>
    <div>
      ${coreKeys.map(([k, lbl]) => `<div class="perm-row"><div class="perm-row-label"><div class="perm-row-title">${esc(lbl)}</div></div>${selectHtml("core", k, policy[k] || "ask")}</div>`).join("")}
      ${pluginRows}
    </div>
  `;
  }

  async function savePolicyMutation(mutator) {
    const dash = state.dashboard;
    if (!dash || !state.selectedProjectId || !state.selectedConnId) return;
    const row = (dash.policies || []).find(
      (r) => r.projectId === state.selectedProjectId && r.policy && r.policy.connectionId === state.selectedConnId
    );
    const base = row
      ? JSON.parse(JSON.stringify(row.policy))
      : { connectionId: state.selectedConnId, read: "allow", write: "ask", delete: "ask", push: "deny", power: "deny", command: "ask", commandAllowPrefixes: [], tasks: {}, plugins: {} };
    mutator(base);
    const res = await dispatch("policy.save", {
      projectId: state.selectedProjectId,
      revision: row ? row.revision : 0,
      policy: base,
    });
    if (!res.ok) {
      toast(res.error?.message || "保存权限失败", true);
      return;
    }
    toast("权限已更新");
    await refreshAll();
  }

  function bindEvents() {
    document.getElementById("btn-pick-folder").addEventListener("click", async () => {
      const res = await api().pick_folder_and_add();
      if (res.cancelled) return;
      toast(res.ok ? `已添加工作区：${res.projectId}` : res.error || "添加失败", !res.ok);
      await refreshAll();
    });

    document.getElementById("perm-conn-select").addEventListener("change", (e) => {
      state.selectedConnId = e.target.value;
      renderProjects();
    });
  }

  function handleChange(e) {
    const permSel = e.target.closest(".perm-select");
    if (!permSel) return;
    const scope = permSel.dataset.permScope;
    const key = permSel.dataset.permKey;
    const val = permSel.value;
    savePolicyMutation((p) => {
      if (scope === "plugin") {
        p.plugins = p.plugins || {};
        p.plugins[key] = val;
      } else {
        p[key] = val;
      }
    });
  }

  async function handleClick(e, next) {
    const remProj = e.target.closest("[data-remove-proj]");
    if (remProj) {
      e.stopPropagation();
      const pid = remProj.dataset.removeProj;
      const res = await api().remove_project(pid);
      toast(res.ok ? `已移除工作区：${pid}` : res.error || "移除失败", !res.ok);
      if (state.selectedProjectId === pid) state.selectedProjectId = null;
      return refreshAll();
    }

    const selProj = e.target.closest("[data-select-proj]");
    if (selProj) {
      state.selectedProjectId = selProj.dataset.selectProj;
      return renderProjects();
    }

    if (e.target.id === "btn-preset-ask") {
      return savePolicyMutation((p) => {
        p.read = "allow"; p.write = "ask"; p.delete = "ask"; p.command = "ask"; p.push = "deny";
      });
    }
    if (e.target.id === "btn-preset-ai") {
      return savePolicyMutation((p) => {
        p.read = "allow"; p.write = "ai_auto"; p.delete = "ai_assist"; p.command = "ai_auto"; p.push = "ai_assist";
      });
    }
    if (e.target.id === "btn-preset-allow") {
      return savePolicyMutation((p) => {
        p.read = "allow"; p.write = "allow"; p.delete = "ask"; p.command = "allow"; p.push = "ask";
      });
    }

    return next(e);
  }

  return { bindEvents, handleChange, handleClick, renderProjects };
}
