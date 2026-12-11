export function createHubPanel({ state, dispatch, t, toast, esc, chevronSvg, renderMultiEngineCard, populateMultiEngineModelSelects }) {
  let _lastBuiltinSig = "";

  async function refreshHub() {
    const res = await dispatch("hub.status");
    if (res.ok) {
      state.hub = res.data;
      renderHub();
    }
  }

  const PRESET_ZH_I18N = {
    "chrome-devtools": {
      title: "Chrome 开发者工具 (chrome-devtools)",
      desc: "通过 Chrome DevTools 协议实时检查、调试、截图与自动化操作本机 Chrome（支持自动附着 127.0.0.1:9222 调试端口）。",
    },
    playwright: {
      title: "Playwright 浏览器自动化 (playwright)",
      desc: "基于无障碍树快照的无头/有头浏览器自动化与端到端页面交互测试。",
    },
    context7: {
      title: "Context7 最新官方文档 (context7)",
      desc: "实时检索主流开源库与框架的最新版本官方文档与代码示例，避免写代码时 API 过时。",
    },
    memory: {
      title: "本地知识图谱记忆 (memory)",
      desc: "跨会话持久化本地知识图谱，记录项目实体、依赖关系与历史观察。",
    },
    "sequential-thinking": {
      title: "结构化分步推理 (sequential-thinking)",
      desc: "支持复杂问题的多步骤拆解、假设修正与反思推理。",
    },
  };

  const TOOL_ZH_I18N = {
    // memory
    create_entities: "新建知识图谱实体（如项目、模块、服务或人物）",
    create_relations: "建立实体之间的有向关联关系（如依赖、归属）",
    add_observations: "为已有实体追加新的观察记录、结论或配置细节",
    delete_entities: "删除指定实体及其关联的全部关系与记录",
    delete_observations: "删除指定实体下的特定几条观察记录",
    delete_relations: "删除实体之间指定的关系连线",
    read_graph: "读取整张本地知识图谱的全部实体与关系",
    search_nodes: "按关键词检索知识图谱中的节点、类型与记录",
    open_nodes: "按精确名称打开并查看指定节点的详细信息",
    // sequential-thinking
    sequentialthinking: "执行动态多步拆解、假设验证与自我修正的深度推理",
    // context7
    "resolve-library-id": "将开源库或框架名称解析为 Context7 官方文档 ID",
    "get-library-docs": "按库 ID 拉取指定主题的最新官方文档与代码示例",
    "query-docs": "在 Context7 文档库中检索最新 API 说明与用法示例",
    // playwright
    browser_navigate: "打开并导航到指定网页 URL",
    browser_snapshot: "获取当前页面的无障碍树结构快照（供精准定位元素）",
    browser_click: "点击页面上的指定元素",
    browser_type: "在输入框中键入文本内容",
    browser_take_screenshot: "截取当前页面或指定元素的屏幕截图",
    browser_console_messages: "读取页面控制台的日志与报错信息",
    browser_network_requests: "查看页面发出的网络请求与响应状态",
    browser_close: "关闭当前浏览器页面",
    // chrome-devtools
    list_pages: "列出当前 Chrome 中已打开的全部标签页",
    select_page: "切换到指定编号的 Chrome 标签页",
    navigate_page: "在当前 Chrome 标签页中打开指定网址",
    take_snapshot: "抓取当前页面的 DOM / 无障碍快照",
    take_screenshot: "对当前 Chrome 页面进行截图",
    list_console_messages: "读取当前标签页的 Console 日志与报错",
    list_network_requests: "查看当前标签页的网络请求列表",
    evaluate_script: "在当前页面上下文中执行一段 JavaScript",
  };

  function renderPermCapsule(pl) {
    const key = String(pl.permissionKey || "").toLowerCase();
    const lbl = String(pl.permissionLabel || "");
    if (key === "read" || (lbl.includes("读取") && !lbl.includes("写入"))) {
      return `<span class="pill pill-perm-read">读取</span>`;
    }
    if (key === "write" || key === "command" || lbl.includes("写入") || lbl.includes("命令")) {
      return `<span class="pill pill-perm-write">写入 / 命令</span>`;
    }
    if (key === "delete" || key === "push" || lbl.includes("删除")) {
      return `<span class="pill pill-perm-danger">${esc(pl.permissionLabel || pl.permissionKey)}</span>`;
    }
    return `<span class="pill pill-muted">${esc(pl.permissionLabel || pl.permissionKey)}</span>`;
  }

  function getDisabledBuiltinSet() {
    const arr = (state.hub && state.hub.disabled_builtin_plugins) || [];
    return new Set(arr);
  }

  function renderBuiltinPlugins() {
    const dash = state.dashboard || {};
    const allPlugins = dash.plugins || [];
    const disabledSet = getDisabledBuiltinSet();

    // Sync MCP Hub master switch in Block 2
    const hubEnabled = !disabledSet.has("mcp_hub");
    const masterSwitch = document.getElementById("hub-master-switch");
    if (masterSwitch) masterSwitch.checked = hubEnabled;
    const pausedBanner = document.getElementById("hub-paused-banner");
    if (pausedBanner) pausedBanner.classList.toggle("hidden", hubEnabled);
    const srvWrap = document.getElementById("hub-servers-wrap");
    if (srvWrap) srvWrap.classList.toggle("is-disabled", !hubEnabled);

    // Block 1 lists all built-in plugins EXCEPT mcp_hub (which has its own dedicated Block 2 card)
    const corePlugins = allPlugins.filter((pl) => pl.id !== "mcp_hub");
    const enabledCount = corePlugins.filter((pl) => !disabledSet.has(pl.id)).length;
    document.getElementById("builtin-plugin-count").textContent = t("plugins.loadedCount", {
      on: enabledCount,
      total: corePlugins.length,
    });

    const el = document.getElementById("builtin-plugins-list");
    if (!corePlugins.length) {
      _lastBuiltinSig = "";
      el.innerHTML = `<div class="empty-state">${esc(t("plugins.builtinEmpty"))}</div>`;
      return;
    }
    const sig = JSON.stringify({
      lang: state.lang,
      expanded: Boolean(state.meExpanded),
      items: corePlugins.map((pl) => [pl.id, !disabledSet.has(pl.id)]),
    });
    if (sig === _lastBuiltinSig) {
      return;
    }
    _lastBuiltinSig = sig;
    el.innerHTML = corePlugins
      .map((pl) => {
        const isOn = !disabledSet.has(pl.id);
        if (pl.id === "builtin_multi_engine") {
          return renderMultiEngineCard(pl, isOn, renderPermCapsule);
        }
        return `
    <div class="row-item plugin-row ${isOn ? "" : "is-disabled"}">
      <div class="row-main">
        <div class="row-title">
          <span>${esc(pl.name)}</span>
          <span class="pill ${isOn ? "ok" : ""}">${esc(isOn ? t("plugins.loaded") : t("plugins.closed"))}</span>
          ${renderPermCapsule(pl)}
        </div>
        <div class="row-desc">${esc(pl.description || pl.permissionKey)}</div>
      </div>
      <div class="row-actions">
        <label class="toggle-switch" title="${esc(isOn ? "关闭此能力" : "开启此能力")}">
          <input type="checkbox" data-builtin-toggle="${esc(pl.id)}" ${isOn ? "checked" : ""} />
          <span class="toggle-slider"></span>
        </label>
      </div>
    </div>`;
      })
      .join("");
    populateMultiEngineModelSelects();
  }

  function renderHub() {
    const hub = state.hub || { servers: [], presets: [] };
    const presets = hub.presets || [];
    const servers = hub.servers || [];
    const serverByName = new Map(servers.map((s) => [s.name, s]));
    renderBuiltinPlugins();

    document.getElementById("hub-summary-pill").textContent = t("plugins.hubSummary", {
      enabled: hub.enabled_servers || 0,
      tools: hub.total_bridged_tools || 0,
    });

    const presetsEl = document.getElementById("hub-presets-list");
    presetsEl.innerHTML = presets
      .map((p) => {
        const zh = PRESET_ZH_I18N[p.id];
        const title = state.lang === "en" ? (p.title || p.id) : (zh ? zh.title : (p.title || p.id));
        const desc = state.lang === "en"
          ? (p.description || (zh && zh.desc) || "")
          : (p.description_zh || (zh && zh.desc) || p.description || "");
        const matched = serverByName.get(p.id) || serverByName.get(p.id.replace(/-/g, "_"));
        const isAdded = Boolean(p.already_configured || matched);
        const isEnabled = matched ? Boolean(matched.enabled) : false;
        const srvName = matched ? matched.name : p.id;
        const pillText = isAdded ? (isEnabled ? t("plugins.enabled") : t("plugins.disabled")) : t("plugins.quickAdd");
        return `
    <div class="row-item plugin-row ${isAdded && !isEnabled ? "is-disabled" : ""}">
      <div class="row-main">
        <div class="row-title">
          <span>${esc(title)}</span>
          ${isAdded ? `<span class="pill ${isEnabled ? "ok" : ""}">${esc(pillText)}</span>` : ""}
        </div>
        <div class="row-desc">${esc(desc)}</div>
      </div>
      <div class="row-actions">
        <label class="toggle-switch" title="${esc(isEnabled ? "停用此预设" : (isAdded ? "启用此预设" : "一键添加并启用"))}">
          <input type="checkbox" data-preset-toggle="${esc(p.id)}" data-preset-server="${esc(srvName)}" data-preset-added="${isAdded ? "1" : "0"}" ${isEnabled ? "checked" : ""} />
          <span class="toggle-slider"></span>
        </label>
      </div>
    </div>`;
      })
      .join("");

    const srvEl = document.getElementById("hub-servers-list");
    if (!servers.length) {
      srvEl.innerHTML = `<div class="empty-state">${esc(t("plugins.serversEmpty"))}</div>`;
    } else {
      srvEl.innerHTML = servers
        .map((s) => {
          const zh = PRESET_ZH_I18N[s.name] || PRESET_ZH_I18N[String(s.name || "").replace(/_/g, "-")];
          const title = state.lang === "en" ? s.name : (zh ? zh.title : s.name);
          const desc = state.lang === "en" ? "" : (zh ? zh.desc : "");
          const tools = Array.isArray(s.tools) ? s.tools : [];
          const toolCount = Number.isFinite(s.tool_count) ? s.tool_count : tools.length;
          const isExpanded = state.expandedHubServers.has(s.name);
          const toolsHtml = isExpanded
            ? `<div class="hub-tools-drawer">
              ${
                  tools.length
                    ? tools
                        .map((tool) => {
                          const detailKey = `${s.name}::${tool.name}`;
                          const detailOpen = state.expandedToolDetails.has(detailKey);
                          const zhDesc = state.lang === "en" ? "" : (TOOL_ZH_I18N[tool.name] || "");
                          const shortDesc = zhDesc || tool.description || "无说明";
                          const hasFull = Boolean(tool.description && tool.description.trim());
                          return `
                  <div class="hub-tool-row">
                    <div class="hub-tool-head">
                      <span class="hub-tool-name">${esc(tool.name)}</span>
                      <span class="pill hub-tool-badge ${tool.read_only ? "pill-perm-read" : "pill-perm-write"}">${tool.read_only ? "只读" : "读写"}</span>
                      <span class="hub-tool-desc" title="${esc(shortDesc)}">${esc(shortDesc)}</span>
                      ${
                          hasFull
                            ? `<button type="button" class="hub-tool-detail-btn" data-hub-tool-detail="${esc(detailKey)}">${detailOpen ? "收起" : "详情"}</button>`
                            : ""
                        }
                    </div>
                    <div class="collapse-slot" data-collapse-body>${
                        detailOpen && hasFull
                          ? `<div class="hub-tool-detail-box">${esc(tool.description)}</div>`
                          : ""
                      }</div>
                  </div>`;
                        })
                        .join("")
                    : `<div class="small muted">尚未探测到子工具，点击右侧「探测工具」即可拉取完整清单。</div>`
                }
            </div>`
            : "";
          return `
      <div class="hub-server-card">
        <div class="row-item plugin-row">
          <div class="row-main">
            <div class="row-title">
              <span>${esc(title)}</span>
              <span class="pill ${s.enabled ? "ok" : ""}">${esc(s.enabled ? t("plugins.enabled") : t("plugins.disabled"))}</span>
              <button type="button" class="tool-count-btn${isExpanded ? " is-expanded" : ""}" data-hub-tools-toggle="${esc(s.name)}" title="点击展开或收起子工具清单">${chevronSvg}<span>${esc(t("plugins.toolsCount", { n: toolCount }))}</span></button>
            </div>
            ${desc ? `<div class="row-desc">${esc(desc)}</div>` : ""}
            <div class="row-sub">${esc(s.command)} ${(s.args || []).map(esc).join(" ")}</div>
            ${s.last_error ? `<div class="row-sub" style="color:var(--danger, #c62828)">${esc(t("plugins.errorPrefix"))}${esc(s.last_error)}</div>` : ""}
          </div>
          <div class="row-actions">
            <button type="button" class="btn btn-secondary btn-xs" data-hub-toggle="${esc(s.name)}" data-next-enabled="${s.enabled ? "0" : "1"}">${esc(s.enabled ? t("plugins.disableBtn") : t("plugins.enableBtn"))}</button>
            <button type="button" class="btn btn-secondary btn-xs" data-hub-probe="${esc(s.name)}">${esc(t("plugins.probeBtn"))}</button>
            <button type="button" class="btn btn-danger-soft btn-xs" data-hub-remove="${esc(s.name)}">${esc(t("plugins.deleteBtn"))}</button>
          </div>
        </div>
        <div class="collapse-slot" data-collapse-body>${toolsHtml}</div>
      </div>`;
        })
        .join("");
    }
  }

  function bindEvents() {
    document.getElementById("btn-hub-refresh").addEventListener("click", refreshHub);
    document.getElementById("btn-close-discover").addEventListener("click", () => {
      document.getElementById("hub-discover-card").classList.add("hidden");
    });

    document.getElementById("btn-hub-discover").addEventListener("click", async () => {
      toast("正在扫描本机编辑器 MCP 配置...");
      const res = await dispatch("hub.discover");
      if (!res.ok) return toast(res.error?.message || "扫描失败", true);
      const items = res.data.discovered || [];
      const card = document.getElementById("hub-discover-card");
      const list = document.getElementById("hub-discover-list");
      card.classList.remove("hidden");
      if (!items.length) {
        list.innerHTML = `<div class="empty-state">未在 Cursor / Claude / Codex / Antigravity / VS Code 中发现可导入的 stdio MCP。</div>`;
        return;
      }
      list.innerHTML = items
        .map((src) => {
          const srvs = src.servers || [];
          const srvNames = srvs
            .map((s) => `${esc(s.name || s.suggested_name || "")}${s.already_added ? " (已导入)" : ""}`)
            .filter(Boolean)
            .join(" · ");
          return `
      <div class="row-item">
        <div class="row-main">
          <div class="row-title">${esc(src.source || src.client || src.source_label || "本地配置")} <span class="pill">${srvs.length} 个服务</span></div>
          ${srvNames ? `<div class="row-sub">包含服务：${srvNames}</div>` : ""}
          <div class="row-sub">${esc(src.path || "")}</div>
        </div>
        <button type="button" class="btn btn-primary btn-xs" data-hub-import="${esc(src.path || "")}">一键导入</button>
      </div>`;
        })
        .join("");
    });

    document.getElementById("btn-hub-add-submit").addEventListener("click", async () => {
      const name = document.getElementById("hub-add-name").value.trim();
      const command = document.getElementById("hub-add-cmd").value.trim();
      const argsRaw = document.getElementById("hub-add-args").value.trim();
      if (!name || !command) return toast("请填写服务名称和启动命令", true);
      const res = await dispatch("hub.upsert", {
        server: { name, command, args: argsRaw ? argsRaw.split(/\s+/) : [], mode: "catalog", enabled: true },
      });
      if (!res.ok) return toast(res.error?.message || "添加失败", true);
      state.hub = res.data.status;
      renderHub();
      document.getElementById("hub-add-name").value = "";
      document.getElementById("hub-add-cmd").value = "";
      document.getElementById("hub-add-args").value = "";
      toast(`已添加 MCP 服务：${name}`);
    });
  }

  async function handleChange(e, next) {
    const builtinToggle = e.target.closest("[data-builtin-toggle]");
    if (builtinToggle) {
      const pluginId = builtinToggle.dataset.builtinToggle;
      const enabled = Boolean(builtinToggle.checked);
      builtinToggle.disabled = true;
      try {
        const res = await dispatch("plugins.toggle", { pluginId, enabled });
        if (!res.ok) {
          builtinToggle.checked = !enabled;
          return toast(res.error?.message || "切换插件状态失败", true);
        }
        state.hub = state.hub || { servers: [], presets: [] };
        state.hub.disabled_builtin_plugins = res.data.disabled_builtin_plugins || [];
        renderBuiltinPlugins();
        toast(enabled ? `已开启内置能力：${pluginId}` : `已关闭内置能力：${pluginId}（即时生效）`);
      } finally {
        builtinToggle.disabled = false;
      }
      return;
    }

    const masterSwitch = e.target.closest("#hub-master-switch");
    if (masterSwitch) {
      const enabled = Boolean(masterSwitch.checked);
      masterSwitch.disabled = true;
      try {
        const res = await dispatch("plugins.toggle", { pluginId: "mcp_hub", enabled });
        if (!res.ok) {
          masterSwitch.checked = !enabled;
          return toast(res.error?.message || "切换本地 MCP 聚合总开关失败", true);
        }
        state.hub = state.hub || { servers: [], presets: [] };
        state.hub.disabled_builtin_plugins = res.data.disabled_builtin_plugins || [];
        renderBuiltinPlugins();
        toast(enabled ? "已开启本地 MCP 聚合（MCP Hub）" : "已关闭本地 MCP 聚合（MCP Hub），已暂停对外暴露");
      } finally {
        masterSwitch.disabled = false;
      }
      return;
    }

    const presetToggle = e.target.closest("[data-preset-toggle]");
    if (presetToggle) {
      const pid = presetToggle.dataset.presetToggle;
      const srvName = presetToggle.dataset.presetServer || pid;
      const isAdded = presetToggle.dataset.presetAdded === "1";
      const enabled = Boolean(presetToggle.checked);
      presetToggle.disabled = true;
      try {
        let res;
        if (!isAdded && enabled) {
          res = await dispatch("hub.upsert", { server: { preset: pid, enabled: true, mode: "catalog" } });
        } else {
          res = await dispatch("hub.toggle", { name: srvName, enabled });
        }
        if (!res.ok) {
          presetToggle.checked = !enabled;
          return toast(res.error?.message || "操作失败", true);
        }
        state.hub = res.data.status;
        renderHub();
        if (!isAdded && enabled) {
          toast(`已添加并启用预设：${srvName}`);
        } else {
          toast(enabled ? `已启用预设：${srvName}` : `已停用预设：${srvName}（配置已保留）`);
        }
      } finally {
        presetToggle.disabled = false;
      }
      return;
    }

    return next(e);
  }

  async function handleClick(e, next) {
    const presetBtn = e.target.closest("[data-hub-add-preset]");
    if (presetBtn) {
      const pid = presetBtn.dataset.hubAddPreset;
      const res = await dispatch("hub.upsert", { server: { preset: pid, enabled: true, mode: "catalog" } });
      if (!res.ok) return toast(res.error?.message || "添加预设失败", true);
      state.hub = res.data.status;
      renderHub();
      toast(`已添加预设：${pid}`);
      return;
    }

    const impBtn = e.target.closest("[data-hub-import]");
    if (impBtn) {
      const res = await dispatch("hub.import", { sourcePath: impBtn.dataset.hubImport, mode: "catalog" });
      if (!res.ok) return toast(res.error?.message || "导入失败", true);
      state.hub = res.data.status;
      renderHub();
      toast("已导入本地 MCP 服务");
      return;
    }

    const togBtn = e.target.closest("[data-hub-toggle]");
    if (togBtn) {
      const res = await dispatch("hub.toggle", { name: togBtn.dataset.hubToggle, enabled: togBtn.dataset.nextEnabled === "1" });
      if (!res.ok) return toast(res.error?.message || "切换失败", true);
      state.hub = res.data.status;
      renderHub();
      return;
    }

    const modeBtn = e.target.closest("[data-hub-mode]");
    if (modeBtn) {
      const res = await dispatch("hub.toggle", { name: modeBtn.dataset.hubMode, mode: modeBtn.dataset.nextMode });
      if (!res.ok) return toast(res.error?.message || "切换模式失败", true);
      state.hub = res.data.status;
      renderHub();
      return;
    }

    const toolDetailBtn = e.target.closest("[data-hub-tool-detail]");
    if (toolDetailBtn) {
      const key = toolDetailBtn.dataset.hubToolDetail;
      if (state.expandedToolDetails.has(key)) {
        state.expandedToolDetails.delete(key);
      } else {
        state.expandedToolDetails.add(key);
      }
      window.collapseAnim.redraw(() => document.querySelector(`[data-hub-tool-detail="${CSS.escape(key)}"]`)?.closest(".hub-tool-row"), renderHub, state.expandedToolDetails.has(key));
      return;
    }

    const toolsToggleBtn = e.target.closest("[data-hub-tools-toggle]");
    if (toolsToggleBtn) {
      const targetName = toolsToggleBtn.dataset.hubToolsToggle;
      if (state.expandedHubServers.has(targetName)) {
        state.expandedHubServers.delete(targetName);
      } else {
        state.expandedHubServers.add(targetName);
      }
      window.collapseAnim.redraw(() => document.querySelector(`[data-hub-tools-toggle="${CSS.escape(targetName)}"]`)?.closest(".hub-server-card"), renderHub, state.expandedHubServers.has(targetName));
      return;
    }

    const probeBtn = e.target.closest("[data-hub-probe]");
    if (probeBtn) {
      const targetName = probeBtn.dataset.hubProbe;
      toast(`正在探测 ${targetName}...`);
      const res = await dispatch("hub.probe", { name: targetName });
      if (!res.ok) return toast(res.error?.message || "探测失败", true);
      state.hub = res.data.status;
      const probe = res.data.probe || {};
      const cnt = probe.tool_count ?? (probe.tools || []).length ?? 0;
      if (probe.ok !== false && cnt > 0 && !state.expandedHubServers.has(targetName)) {
        state.expandedHubServers.add(targetName);
        window.collapseAnim.redraw(
          () => document.querySelector(`[data-hub-tools-toggle="${CSS.escape(targetName)}"]`)?.closest(".hub-server-card"),
          renderHub,
          true,
        );
      } else {
        renderHub();
      }
      if (probe.ok === false) {
        toast(`探测失败（${targetName}）：${probe.error || "请检查启动命令与本机环境"}`, true);
      } else {
        toast(`探测完成：${targetName}（发现 ${cnt} 个工具，已展开清单）`);
      }
      return;
    }

    const remHub = e.target.closest("[data-hub-remove]");
    if (remHub) {
      const res = await dispatch("hub.remove", { name: remHub.dataset.hubRemove });
      if (!res.ok) return toast(res.error?.message || "删除失败", true);
      state.hub = res.data.status;
      renderHub();
      toast(`已移除 ${remHub.dataset.hubRemove}`);
      return;
    }

    return next(e);
  }

  return { bindEvents, handleChange, handleClick, refreshHub, renderBuiltinPlugins, renderHub };
}
