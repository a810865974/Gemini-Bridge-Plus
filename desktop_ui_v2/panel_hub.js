export function createHubPanel({ state, dispatch, dispatchBackground, t, toast, esc, chevronSvg, renderMultiEngineCard, populateMultiEngineModelSelects, openAiConfig }) {
  let _lastBuiltinSig = "";
  let _lastPresetsSig = "";
  let _lastServersSig = "";
  let _armTimer = null;
  let _hubRefresh;
  let _hubVersion;
  let _builtinRequest;
  let _builtin = {};
  let _presets;
  const _toolPages = new Map();
  let _hubLoadMessage = "plugins.hubLoading";

  const DEFAULT_TOKEN_POLICY = {
    enabled: false,
    engineL0Distill: true,
    commandAutoCompact: true,
    inspectCompactLimits: true,
    flashLogDistill: true,
    diffSemanticDigest: true,
    hudChatSummary: true,
    hudCardTitle: true,
  };

  function getTokenPolicy() {
    const raw = _builtin.token_policy || state.hub?.token_policy || {};
    return { ...DEFAULT_TOKEN_POLICY, ...raw };
  }

  function isAiModelReady() {
    if (state.aiConfigDirty) return false;
    return Boolean(state.aiConfig?.verified ?? state.hub?.ai_model_verified);
  }

  function tokenPolicyKeyLabel(key) {
    const map = {
      flashLogDistill: t("plugins.flashLogDistill"),
      diffSemanticDigest: t("plugins.diffSemanticDigest"),
      hudChatSummary: t("plugins.hudChatSummary"),
      hudCardTitle: t("plugins.hudCardTitle"),
    };
    return map[key] || key;
  }

  function notifyBlockedByModelGate(data) {
    const blocked = Array.isArray(data?.blockedByModelGate) ? data.blockedByModelGate : [];
    if (!blocked.length) return false;
    const labels = blocked.map(tokenPolicyKeyLabel).join(" / ");
    toast(t("plugins.blockedByModelGate", { items: labels }), true);
    return true;
  }

  function renderTokenPolicyDrawerHtml(policy) {
    const masterOn = Boolean(policy.enabled);
    const items = [
      {
        key: "engineL0Distill",
        title: t("plugins.tokenDistill"),
        tag: t("plugins.saveGemini"),
        desc: t("plugins.tokenDistillTip"),
      },
      {
        key: "commandAutoCompact",
        title: t("plugins.commandCompact"),
        tag: t("plugins.saveGemini"),
        desc: t("plugins.commandCompactTip"),
      },
      {
        key: "inspectCompactLimits",
        title: t("plugins.inspectCompact"),
        tag: t("plugins.saveGemini"),
        desc: t("plugins.inspectCompactTip"),
      },
    ];
    const subRowsHtml = items
      .map((it) => {
        const checked = Boolean(policy[it.key]);
        const paused = !masterOn;
        return `
      <div class="tp-sub-row${paused ? " is-paused" : ""}">
        <div class="tp-sub-main" data-gb-tip="${esc(it.desc)}">
          <div class="tp-sub-title">
            <span>${esc(it.title)}</span>
            <span class="pill pill-muted">${esc(it.tag)}</span>
          </div>
        </div>
        <div class="tp-sub-actions">
          <label class="toggle-switch toggle-switch-sm" title="${esc(checked ? t("plugins.tokenItemOff") : t("plugins.tokenItemOn"))}">
            <input type="checkbox" data-token-policy-key="${esc(it.key)}" ${checked ? "checked" : ""} />
            <span class="toggle-slider"></span>
          </label>
        </div>
      </div>`;
      })
      .join("");
    return `<div class="me-drawer tp-drawer-list">
                <div class="muted small">${esc(t("plugins.tokenHint"))}</div>
                ${subRowsHtml}
              </div>`;
  }

  function _formatAiModelLabel(modelName) {
    const raw = String(modelName || "").trim();
    if (!raw) return "";
    if (typeof window !== "undefined" && typeof window.formatModelLabel === "function") {
      return window.formatModelLabel({ model: raw });
    }
    return raw;
  }

  const _normalizeAiTimeout = (seconds) => {
    if (typeof window !== "undefined" && window.gbLabels?.normalizeAiTimeoutSeconds) {
      return window.gbLabels.normalizeAiTimeoutSeconds(seconds);
    }
    const n = Number(seconds);
    return (!Number.isFinite(n) || n <= 0) ? 0 : Math.round(Math.max(3, Math.min(300, n)));
  };

  function renderAiModelDrawerHtml(policy) {
    const masterOn = Boolean(policy.enabled);
    const aiReady = isAiModelReady();
    const cfg = state.aiConfig || {};
    const aiMasterOn = cfg.enabled !== false;
    const provider = cfg.provider || "openai";
    const modelName = cfg.model || "";
    const baseUrl = cfg.baseUrl || "";
    const hasKey = Boolean(cfg.hasApiKey);
    const keyPlaceholder = hasKey ? (cfg.apiKeyMasked || "••••") : "sk-...";
    const precheckOn = cfg.delegatePrecheck !== false;
    const timeoutVal = _normalizeAiTimeout(cfg.timeoutSeconds);
    const connExp = Boolean(state.aiConnExpanded);
    const modelLabel = _formatAiModelLabel(modelName);
    const statusText = state.aiConfigDirty
      ? t("ai.dirtyHint")
      : (cfg.verified
        ? t("ai.verifiedStatus", { model: modelLabel })
        : (cfg.configured
          ? t("ai.unverifiedStatus", { model: modelLabel })
          : t("ai.notConfigured")));
    const statusColor = state.aiConfigDirty
      ? "var(--warn-text, #b45309)"
      : (cfg.verified
        ? "var(--ok-text, #1b7f4b)"
        : (cfg.configured ? "var(--warn-text, #b45309)" : "var(--muted)"));

    const aiFeatureItems = [
      {
        key: "hudCardTitle",
        title: t("plugins.hudCardTitle"),
        tag: t("plugins.independentTag"),
        desc: t("plugins.hudCardTitleTip"),
        independent: true,
      },
      {
        key: "hudChatSummary",
        title: t("plugins.hudChatSummary"),
        tag: t("plugins.independentTag"),
        desc: t("plugins.hudChatSummaryTip"),
        independent: true,
      },
      {
        key: "diffSemanticDigest",
        title: t("plugins.diffSemanticDigest"),
        tag: t("plugins.saveGemini"),
        desc: t("plugins.diffSemanticDigestTip"),
        independent: false,
      },
      {
        key: "flashLogDistill",
        title: t("plugins.flashLogDistill"),
        tag: t("plugins.saveGemini"),
        desc: t("plugins.flashLogDistillTip"),
        independent: false,
      },
    ];

    const featureRowsHtml = aiFeatureItems
      .map((it) => {
        const gated = !aiReady;
        const checked = gated ? false : Boolean(policy[it.key]);
        const paused = !aiMasterOn || (!it.independent && !masterOn);
        return `
      <div class="tp-sub-row${paused ? " is-paused" : ""}${gated ? " is-gated" : ""}">
        <div class="tp-sub-main" data-gb-tip="${esc(it.desc)}">
          <div class="tp-sub-title">
            <span>${esc(it.title)}</span>
            <span class="pill pill-muted">${esc(it.tag)}</span>
            ${gated ? `<span class="pill warn tp-gate-badge">${esc(t("plugins.needAiModelBadge"))}</span>` : ""}
          </div>
        </div>
        <div class="tp-sub-actions">
          <label class="toggle-switch toggle-switch-sm" title="${esc(gated ? t("plugins.needAiModelBadge") : (checked ? t("plugins.tokenItemOff") : t("plugins.tokenItemOn")))}">
            <input type="checkbox" data-token-policy-key="${esc(it.key)}" ${checked ? "checked" : ""} ${gated ? "disabled" : ""} />
            <span class="toggle-slider"></span>
          </label>
        </div>
      </div>`;
      })
      .join("");

    return `<div class="me-drawer tp-drawer-list">
      <div class="muted small">${esc(t("ai.sub"))}</div>
      <div class="tp-sub-row${aiMasterOn ? "" : " is-paused"}">
        <div class="tp-sub-main" data-gb-tip="${esc(t("ai.delegatePrecheckHint"))}">
          <div class="tp-sub-title">
            <span>${esc(t("ai.delegatePrecheck"))}</span>
            <span class="pill pill-muted">${esc(t("ai.precheckTag"))}</span>
          </div>
        </div>
        <div class="tp-sub-actions">
          <label class="toggle-switch toggle-switch-sm" title="${esc(t("ai.delegatePrecheckHint"))}">
            <input type="checkbox" id="ai-delegate-precheck" ${precheckOn ? "checked" : ""} />
            <span class="toggle-slider"></span>
          </label>
        </div>
      </div>
      ${featureRowsHtml}
      <div class="tp-sub-row">
        <div class="tp-sub-main" data-gb-tip="${esc(t("ai.timeoutTip"))}">
          <div class="tp-sub-title">
            <span>${esc(t("ai.timeout"))}</span>
          </div>
        </div>
        <div class="tp-sub-actions">
          <select class="input input-sm" id="ai-timeout-seconds" data-gb-tip="${esc(t("ai.timeoutTip"))}" style="width:auto;min-width:96px;">
            <option value="10" ${timeoutVal === 10 ? "selected" : ""}>10s</option>
            <option value="20" ${timeoutVal === 20 ? "selected" : ""}>20s</option>
            <option value="30" ${timeoutVal === 30 ? "selected" : ""}>30s</option>
            ${timeoutVal > 0 && ![10, 20, 30].includes(timeoutVal) ? `<option value="${timeoutVal}" selected>${timeoutVal}s</option>` : ""}
            <option value="0" ${timeoutVal === 0 ? "selected" : ""}>${esc(t("settings.unlimited"))}</option>
          </select>
        </div>
      </div>
      <details class="manual-add ai-conn-details" style="margin-top:6px;" ${connExp ? "open" : ""}>
        <summary class="manual-add-summary" data-ai-conn-summary="1" data-gb-tip="${esc(t("ai.connTip"))}">
          <span class="gb-chevron-wrap" aria-hidden="true">${chevronSvg}</span>
          <span>${esc(t("ai.connTitle"))}${modelLabel ? ` · ${esc(modelLabel)}` : ""}</span>
        </summary>
        <div class="ai-cfg-grid" style="margin-top:10px;">
          <label class="field">
            <span data-gb-tip="${esc(t("ai.providerTip"))}">${esc(t("ai.provider"))}</span>
            <select class="input" id="ai-provider" data-gb-tip="${esc(t("ai.providerTip"))}">
              <option value="openai" ${provider === "openai" ? "selected" : ""}>${esc(t("ai.providerOpenai"))}</option>
              <option value="gemini" ${provider === "gemini" ? "selected" : ""}>${esc(t("ai.providerGemini"))}</option>
              <option value="ollama" ${provider === "ollama" ? "selected" : ""}>${esc(t("ai.providerOllama"))}</option>
            </select>
          </label>
          <label class="field">
            <span data-gb-tip="${esc(t("ai.modelTip"))}">${esc(t("ai.model"))}</span>
            <input type="text" class="input" id="ai-model" value="${esc(modelName)}" data-gb-tip="${esc(t("ai.modelTip"))}" placeholder="Qwen3.8-Flash / gpt-4o-mini / gemini-2.5-flash" />
          </label>
          <label class="field">
            <span data-gb-tip="${esc(t("ai.baseUrlTip"))}">${esc(t("ai.baseUrl"))}</span>
            <input type="text" class="input" id="ai-base-url" value="${esc(baseUrl)}" data-gb-tip="${esc(t("ai.baseUrlTip"))}" placeholder="https://api.openai.com/v1" />
          </label>
          <label class="field">
            <span data-gb-tip="${esc(t("ai.apiKeyTip"))}">${esc(t("ai.apiKey"))}</span>
            <input type="password" class="input" id="ai-api-key" value="" data-gb-tip="${esc(t("ai.apiKeyTip"))}" placeholder="${esc(keyPlaceholder)}" />
          </label>
        </div>
        <div class="card-foot" style="margin-top:10px;">
          <button type="button" class="btn btn-primary btn-sm" id="btn-ai-save">${esc(t("ai.save"))}</button>
          <button type="button" class="btn btn-secondary btn-sm" id="btn-ai-test">${esc(t("ai.test"))}</button>
          <button type="button" class="btn btn-danger-soft btn-sm${hasKey ? "" : " hidden"}" id="btn-ai-clear-key">${esc(t("ai.clearKey"))}</button>
          <span class="small muted" id="ai-cfg-status" style="color:${statusColor};">${esc(statusText)}</span>
        </div>
      </details>
    </div>`;
  }

  function renderAiModelCard(policy) {
    const exp = Boolean(state.aiModelExpanded);
    const cfg = state.aiConfig || {};
    const aiMasterOn = cfg.enabled !== false;
    const aiReady = isAiModelReady();
    const modelLabel = _formatAiModelLabel(cfg.model);
    const pillClass = !aiMasterOn ? "" : (aiReady ? "ok" : (cfg.configured ? "warn" : ""));
    const pillText = !aiMasterOn
      ? t("ai.disabledPill")
      : (aiReady
        ? t("ai.verifiedPill", { model: modelLabel || "LLM" })
        : (cfg.configured ? t("ai.unverifiedPill", { model: modelLabel || "LLM" }) : t("ai.localOnlyPill")));
    return `
    <div class="me-builtin-card${exp ? " is-expanded" : ""}" id="ai-review-card">
      <div class="row-item plugin-row${aiMasterOn ? "" : " is-disabled"}" data-ai-toggle-expand="1" data-gb-tip="${esc(t("ai.titleTip"))}" style="cursor:pointer;">
        <div class="row-main">
          <div class="row-title">
            <button type="button" class="me-expand-btn${exp ? " is-expanded" : ""}" title="${esc(exp ? t("ai.collapse") : t("ai.expand"))}">${chevronSvg}</button>
            <span>${esc(t("ai.title"))}</span>
            <span class="pill ${pillClass}">${esc(pillText)}</span>
          </div>
        </div>
        <div class="row-actions">
          <label class="toggle-switch" title="${esc(aiMasterOn ? t("ai.disableTip") : t("ai.enableTip"))}">
            <input type="checkbox" data-ai-model-master="1" ${aiMasterOn ? "checked" : ""} />
            <span class="toggle-slider"></span>
          </label>
        </div>
      </div>
      <div class="collapse-slot" data-collapse-body>${exp ? renderAiModelDrawerHtml(policy) : ""}</div>
    </div>`;
  }

  function updateAiModelCardInPlace() {
    const card = document.getElementById("ai-review-card");
    const oldSlot = card?.querySelector(":scope > [data-collapse-body]");
    if (!card || !oldSlot) {
      renderBuiltinPlugins();
      return;
    }
    const exp = Boolean(state.aiModelExpanded);
    if (!exp && state.aiConfigDirty) {
      state.aiConfigDirty = false;
    }
    card.classList.toggle("is-expanded", exp);
    const btn = card.querySelector(".me-expand-btn");
    if (btn) {
      btn.classList.toggle("is-expanded", exp);
      btn.setAttribute("data-gb-tip", exp ? t("ai.collapse") : t("ai.expand"));
      btn.removeAttribute("title");
    }
    const nextSlot = document.createElement("div");
    nextSlot.className = "collapse-slot";
    nextSlot.setAttribute("data-collapse-body", "");
    if (exp) {
      nextSlot.innerHTML = renderAiModelDrawerHtml(getTokenPolicy());
    }
    oldSlot.replaceWith(nextSlot);
    syncBuiltinSig();
  }

  function renderTokenPolicyCard(policy) {
    const exp = Boolean(state.tokenPolicyExpanded);
    const masterOn = Boolean(policy.enabled);
    const tpCardTip = t("plugins.tokenTip");
    return `
    <div class="me-builtin-card${exp ? " is-expanded" : ""}" id="token-policy-card">
      <div class="row-item plugin-row ${masterOn ? "" : "is-disabled"}" data-tp-toggle-expand="1" data-gb-tip="${esc(tpCardTip)}" style="cursor:pointer;">
        <div class="row-main">
          <div class="row-title">
            <button type="button" class="me-expand-btn${exp ? " is-expanded" : ""}" title="${esc(exp ? t("plugins.tokenCollapse") : t("plugins.tokenExpand"))}">${chevronSvg}</button>
            <span>${esc(t("plugins.tokenTitle"))}</span>
            <span class="pill ${masterOn ? "ok" : ""}">${esc(masterOn ? t("plugins.tokenOn") : t("plugins.accuracyFirst"))}</span>
          </div>
        </div>
        <div class="row-actions">
          <label class="toggle-switch" title="${esc(masterOn ? t("plugins.tokenDisable") : t("plugins.tokenEnable"))}">
            <input type="checkbox" data-token-policy-master="1" ${masterOn ? "checked" : ""} />
            <span class="toggle-slider"></span>
          </label>
        </div>
      </div>
      <div class="collapse-slot" data-collapse-body>${exp ? renderTokenPolicyDrawerHtml(policy) : ""}</div>
    </div>`;
  }

  function updateTokenPolicyCardInPlace() {
    const card = document.getElementById("token-policy-card");
    const oldSlot = card?.querySelector(":scope > [data-collapse-body]");
    if (!card || !oldSlot) {
      renderBuiltinPlugins();
      return;
    }
    const exp = Boolean(state.tokenPolicyExpanded);
    card.classList.toggle("is-expanded", exp);
    const btn = card.querySelector(".me-expand-btn");
    if (btn) {
      btn.classList.toggle("is-expanded", exp);
      btn.setAttribute("data-gb-tip", exp ? t("plugins.tokenCollapse") : t("plugins.tokenExpand"));
      btn.removeAttribute("title");
    }
    const nextSlot = document.createElement("div");
    nextSlot.className = "collapse-slot";
    nextSlot.setAttribute("data-collapse-body", "");
    if (exp) {
      nextSlot.innerHTML = renderTokenPolicyDrawerHtml(getTokenPolicy());
    }
    oldSlot.replaceWith(nextSlot);
    syncBuiltinSig();
  }

  function cancelHubRefresh() {
    _hubRefresh?.abort();
    for (const id of ["hub-presets-modal", "hub-discover-modal"]) {
      const modal = document.getElementById(id);
      modal?.classList.remove("is-open");
      modal?.setAttribute("aria-hidden", "true");
    }
  }

  async function refreshHub({ force = false } = {}) {
    _hubRefresh?.abort();
    const controller = new AbortController();
    _hubRefresh = controller;
    try {
      if (state.view !== "plugins") return;
      _hubLoadMessage = "plugins.hubLoading";
      if (!state.hub) renderHub();
      const res = await dispatchBackground("hub.status", { force }, {
        signal: controller.signal,
        timeoutMs: 12000,
        onSnapshot(snapshot, version) {
          if (state.view !== "plugins" || (state.hub && version != null && version === _hubVersion)) return;
          _hubVersion = version;
          applyHubStatus(snapshot);
        },
      });
      if (controller.signal.aborted || (res.ok && !res.timedOut)) return;
      _hubLoadMessage = "plugins.hubLoadFailed";
      if (state.hub) toast(t(_hubLoadMessage), true);
      else renderHub();
    } finally {
      if (_hubRefresh === controller) _hubRefresh = null;
    }
  }

  function loadBuiltinPlugins() {
    if (_builtinRequest) return _builtinRequest;
    const previous = _builtin;
    _builtinRequest = dispatch("plugins.toggles.get", { includeCatalog: true }).then((res) => {
      if (!res.ok) return;
      _builtin = {
        ...res.data,
        disabled_builtin_plugins: previous.disabled_builtin_plugins === _builtin.disabled_builtin_plugins
          ? res.data.disabled_builtin_plugins : _builtin.disabled_builtin_plugins,
        token_policy: previous.token_policy === _builtin.token_policy ? res.data.token_policy : _builtin.token_policy,
      };
      if (state.view === "plugins") renderBuiltinPlugins();
    }).catch((error) => console.error("Plugin directory unavailable", error)).finally(() => {
      _builtinRequest = null;
    });
    return _builtinRequest;
  }

  function getBuiltinPlugins() {
    const plugins = new Map((_builtin.plugins || []).map((plugin) => [plugin.id, plugin]));
    for (const plugin of state.dashboard?.plugins || []) plugins.set(plugin.id, plugin);
    return [...plugins.values()];
  }

  function applyHubStatus(snapshot, changedName) {
    const serverByName = new Map((snapshot.servers || []).map((server) => [server.name, server]));
    for (const [name, page] of _toolPages) {
      const server = serverByName.get(name);
      if (!server || name === changedName || toolRevision(server) !== page.revision) _toolPages.delete(name);
    }
    state.hub = snapshot;
    if (state.view !== "plugins") return;
    renderHub();
    for (const name of state.expandedHubServers) {
      if (serverByName.has(name) && !_toolPages.has(name)) loadServerTools(name);
    }
  }

  function toolRevision(server) {
    return JSON.stringify([server.cached_tools_updated_at, server.tool_count, server.mode, server.read_only]);
  }

  async function loadServerTools(name) {
    const server = state.hub?.servers?.find((item) => item.name === name);
    if (!server || !server.tool_count || state.view !== "plugins") return;
    const page = _toolPages.get(name) || { tools: [], nextOffset: 0, revision: toolRevision(server) };
    if (page.pending || page.nextOffset == null) return;
    page.pending = true;
    page.failed = false;
    _toolPages.set(name, page);
    renderHub();
    try {
      const res = await dispatch("hub.server_tools", { name, offset: page.nextOffset });
      if (!res.ok) throw new Error(res.error?.message);
      page.tools.push(...res.data.tools);
      page.nextOffset = res.data.nextOffset;
    } catch (_error) {
      page.failed = true;
    } finally {
      page.pending = false;
      if (state.view === "plugins" && _toolPages.get(name) === page) renderHub();
    }
  }

  async function mutateHub(op, extra) {
    const res = await dispatch(op, { ...extra, summaryOnly: true });
    if (res.ok) {
      _hubRefresh?.abort();
      _hubVersion = undefined;
      applyHubStatus(res.data.status, extra.name);
    }
    return res;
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
      return `<span class="pill pill-perm-read">${esc(t("plugins.permRead"))}</span>`;
    }
    if (key === "write" || key === "command" || lbl.includes("写入") || lbl.includes("命令")) {
      return `<span class="pill pill-perm-write">${esc(t("plugins.permWrite"))}</span>`;
    }
    if (key === "delete" || key === "push" || lbl.includes("删除")) {
      return `<span class="pill pill-perm-danger">${esc(pl.permissionLabel || pl.permissionKey)}</span>`;
    }
    return `<span class="pill pill-muted">${esc(pl.permissionLabel || pl.permissionKey)}</span>`;
  }

  function getDisabledBuiltinSet() {
    const arr = _builtin.disabled_builtin_plugins || state.hub?.disabled_builtin_plugins || [];
    return new Set(arr);
  }

  function computeBuiltinSig() {
    const allPlugins = getBuiltinPlugins();
    const disabledSet = getDisabledBuiltinSet();
    const corePlugins = allPlugins.filter((pl) => pl.id !== "mcp_hub");
    if (!corePlugins.length) return "";
    const policy = getTokenPolicy();
    const cfg = state.aiConfig || {};
    return JSON.stringify({
      lang: state.lang,
      tpExpanded: Boolean(state.tokenPolicyExpanded),
      aiExpanded: Boolean(state.aiModelExpanded),
      aiConnExpanded: Boolean(state.aiConnExpanded),
      policy,
      aiModelReady: isAiModelReady(),
      aiModelDirty: Boolean(state.aiConfigDirty),
      aiSummary: [
        cfg.enabled !== false,
        cfg.provider || "",
        cfg.model || "",
        cfg.baseUrl || "",
        Boolean(cfg.hasApiKey),
        cfg.apiKeyMasked || "",
        cfg.delegatePrecheck !== false,
        _normalizeAiTimeout(cfg.timeoutSeconds),
        Boolean(cfg.configured),
        Boolean(cfg.verified),
      ],
      items: corePlugins.map((pl) => [pl.id, !disabledSet.has(pl.id)]),
    });
  }

  function syncBuiltinSig() {
    _lastBuiltinSig = computeBuiltinSig();
  }

  function renderBuiltinPlugins() {
    const allPlugins = getBuiltinPlugins();
    if (!_builtin.plugins && !allPlugins.length) return;
    const disabledSet = getDisabledBuiltinSet();

    const corePlugins = allPlugins.filter((pl) => pl.id !== "mcp_hub");
    const policy = getTokenPolicy();
    const aiMasterOn = (state.aiConfig || {}).enabled !== false;
    const enabledCount = corePlugins.filter((pl) => !disabledSet.has(pl.id)).length + (policy.enabled ? 1 : 0) + (aiMasterOn ? 1 : 0);
    document.getElementById("builtin-plugin-count").textContent = t("plugins.loadedCount", {
      on: enabledCount,
      total: corePlugins.length + 2,
    });

    const el = document.getElementById("builtin-plugins-list");
    if (!corePlugins.length) {
      _lastBuiltinSig = "";
      el.innerHTML = `<div class="empty-state">${esc(t("plugins.builtinEmpty"))}</div>`;
      return;
    }
    const sig = computeBuiltinSig();
    if (sig === _lastBuiltinSig) {
      return;
    }
    _lastBuiltinSig = sig;
    let aiDraft = null;
    if (state.aiConfigDirty && typeof document !== "undefined") {
      const provEl = document.getElementById("ai-provider");
      const modelEl = document.getElementById("ai-model");
      const urlEl = document.getElementById("ai-base-url");
      const keyEl = document.getElementById("ai-api-key");
      if (provEl || modelEl || urlEl || keyEl) {
        const active = document.activeElement;
        const activeId = active && typeof active.id === "string" ? active.id : "";
        aiDraft = {
          provider: provEl ? provEl.value : undefined,
          model: modelEl ? modelEl.value : undefined,
          baseUrl: urlEl ? urlEl.value : undefined,
          apiKey: keyEl ? keyEl.value : undefined,
          activeId: ["ai-provider", "ai-model", "ai-base-url", "ai-api-key"].includes(activeId) ? activeId : "",
          selStart: typeof active?.selectionStart === "number" ? active.selectionStart : null,
          selEnd: typeof active?.selectionEnd === "number" ? active.selectionEnd : null,
        };
      }
    }
    const multiEnginePlugin = corePlugins.find((pl) => pl.id === "builtin_multi_engine");
    const otherPlugins = corePlugins.filter((pl) => pl.id !== "builtin_multi_engine");
    const rowsHtml = [];
    if (multiEnginePlugin) {
      rowsHtml.push(renderMultiEngineCard(multiEnginePlugin, !disabledSet.has(multiEnginePlugin.id), renderPermCapsule));
    }
    rowsHtml.push(renderTokenPolicyCard(policy));
    rowsHtml.push(renderAiModelCard(policy));
    for (const pl of otherPlugins) {
      const isOn = !disabledSet.has(pl.id);
      const descTip = pl.description || pl.permissionKey || "";
      rowsHtml.push(`
    <div class="row-item plugin-row ${isOn ? "" : "is-disabled"}">
      <div class="row-main" ${descTip ? `data-gb-tip="${esc(descTip)}"` : ""}>
        <div class="row-title">
          <span>${esc(pl.name)}</span>
          <span class="pill ${isOn ? "ok" : ""}">${esc(isOn ? t("plugins.loaded") : t("plugins.closed"))}</span>
          ${renderPermCapsule(pl)}
        </div>
      </div>
      <div class="row-actions">
        <label class="toggle-switch" title="${esc(isOn ? t("plugins.turnOffCapability") : t("plugins.turnOnCapability"))}">
          <input type="checkbox" data-builtin-toggle="${esc(pl.id)}" ${isOn ? "checked" : ""} />
          <span class="toggle-slider"></span>
        </label>
      </div>
    </div>`);
    }
    el.innerHTML = rowsHtml.join("");
    if (aiDraft && typeof document !== "undefined") {
      const provEl = document.getElementById("ai-provider");
      const modelEl = document.getElementById("ai-model");
      const urlEl = document.getElementById("ai-base-url");
      const keyEl = document.getElementById("ai-api-key");
      if (provEl && aiDraft.provider !== undefined) provEl.value = aiDraft.provider;
      if (modelEl && aiDraft.model !== undefined) modelEl.value = aiDraft.model;
      if (urlEl && aiDraft.baseUrl !== undefined) urlEl.value = aiDraft.baseUrl;
      if (keyEl && aiDraft.apiKey !== undefined) keyEl.value = aiDraft.apiKey;
      if (aiDraft.activeId) {
        const focusEl = document.getElementById(aiDraft.activeId);
        if (focusEl && typeof focusEl.focus === "function") {
          focusEl.focus();
          if (aiDraft.selStart !== null && typeof focusEl.setSelectionRange === "function") {
            try {
              focusEl.setSelectionRange(aiDraft.selStart, aiDraft.selEnd ?? aiDraft.selStart);
            } catch (_) {}
          }
        }
      }
    }
    populateMultiEngineModelSelects();
  }

  function renderHubPresets() {
    const presets = _presets || state.hub?.presets;
    if (!presets) return;
    const servers = state.hub?.servers || [];
    const serverByName = new Map(servers.map((s) => [s.name, s]));
    const presetsEl = document.getElementById("hub-presets-list");
    if (!presetsEl) return;
    const presetsSig = JSON.stringify({
      lang: state.lang,
      presets: presets.map((p) => [p.id, Boolean(p.already_configured)]),
      servers: servers.map((s) => [s.name, Boolean(s.enabled)]),
    });
    if (presetsSig === _lastPresetsSig) return;
    _lastPresetsSig = presetsSig;
    presetsEl.innerHTML = presets
      .map((p) => {
        const zh = PRESET_ZH_I18N[p.id];
        const title = state.lang === "en" ? (p.title || p.id) : (zh ? zh.title : (p.title || p.id));
        const desc = state.lang === "en"
          ? (p.description || (zh && zh.desc) || "")
          : (p.description_zh || (zh && zh.desc) || p.description || "");
        const matched = serverByName.get(p.id) || serverByName.get(p.id.replace(/-/g, "_"));
          const isAdded = Boolean(matched || (!state.hub && (p.already_added || p.already_configured)));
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
        <label class="toggle-switch" title="${esc(isEnabled ? t("plugins.presetOff") : (isAdded ? t("plugins.presetOn") : t("plugins.presetAddEnable")))}">
          <input type="checkbox" data-preset-toggle="${esc(p.id)}" data-preset-server="${esc(srvName)}" data-preset-added="${isAdded ? "1" : "0"}" ${isEnabled ? "checked" : ""} />
          <span class="toggle-slider"></span>
        </label>
      </div>
    </div>`;
      })
      .join("");
  }

  function renderHub() {
    renderBuiltinPlugins();
    const hub = state.hub;
    if (!hub) {
      document.getElementById("hub-servers-list").innerHTML =
        `<div class="empty-state" role="status">${esc(t(_hubLoadMessage))}</div>`;
      return;
    }
    const servers = hub.servers || [];

    document.getElementById("hub-summary-pill").textContent = t("plugins.hubSummary", {
      enabled: hub.enabled_servers || 0,
      tools: hub.total_bridged_tools || 0,
    });

    if (document.getElementById("hub-presets-modal")?.classList.contains("is-open")) {
      renderHubPresets();
    }

    const srvEl = document.getElementById("hub-servers-list");
    const serversSig = JSON.stringify({
      lang: state.lang,
      armed: state.armedHubRemove || "",
      expanded: Array.from(state.expandedHubServers).sort(),
      details: Array.from(state.expandedToolDetails).sort(),
      servers: servers.map((s) => {
        const page = _toolPages.get(s.name);
        return [s.name, Boolean(s.enabled), s.mode, s.tool_count, s.cached_tools_updated_at,
          page?.tools.length, page?.pending, page?.failed, page?.nextOffset, s.last_error, s.command, s.args_preview ?? s.args];
      }),
    });
    if (serversSig === _lastServersSig) {
      return;
    }
    _lastServersSig = serversSig;
    if (!servers.length) {
      srvEl.innerHTML = `<div class="empty-state">${esc(t("plugins.serversEmpty"))}</div>`;
    } else {
      srvEl.innerHTML = servers
        .map((s) => {
          const zh = PRESET_ZH_I18N[s.name] || PRESET_ZH_I18N[String(s.name || "").replace(/_/g, "-")];
          const title = state.lang === "en" ? s.name : (zh ? zh.title : s.name);
          const desc = state.lang === "en" ? "" : (zh ? zh.desc : "");
          const page = _toolPages.get(s.name);
          const tools = page?.tools || s.tools || [];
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
                          const shortDesc = zhDesc || tool.description || t("plugins.noDescription");
                          const hasFull = Boolean(tool.description && tool.description.trim());
                          return `
                  <div class="hub-tool-row">
                    <div class="hub-tool-head">
                      <span class="hub-tool-name">${esc(tool.name)}</span>
                      <span class="pill hub-tool-badge ${tool.read_only ? "pill-perm-read" : "pill-perm-write"}">${esc(t(tool.read_only ? "plugins.toolReadOnly" : "plugins.toolReadWrite"))}</span>
                      <span class="hub-tool-desc" title="${esc(shortDesc)}">${esc(shortDesc)}</span>
                      ${
                          hasFull
                            ? `<button type="button" class="hub-tool-detail-btn" data-hub-tool-detail="${esc(detailKey)}">${esc(t(detailOpen ? "common.collapse" : "common.details"))}</button>`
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
                    : !toolCount ? `<div class="small muted">${esc(t("plugins.noTools"))}</div>` : ""
                }
                ${page?.pending ? `<div class="small muted" role="status">${esc(t("plugins.toolsLoading"))}</div>` : ""}
                ${page && !page.pending && page.nextOffset != null ? `<button type="button" class="btn btn-secondary btn-xs" data-hub-tools-more="${esc(s.name)}">${esc(t(page.failed ? "plugins.toolsRetry" : "plugins.toolsMore"))}</button>` : ""}
            </div>`
            : "";
          const isArmed = state.armedHubRemove === s.name;
          const cmdLine = [s.command, s.args_preview ?? (s.args || []).join(" ")].filter(Boolean).join(" ").trim();
          const rowTip = [desc, cmdLine ? t("plugins.launchCommand", { command: cmdLine }) : ""]
            .filter(Boolean)
            .join("\n");
          const removeLabel = isArmed
            ? t("common.confirmDelete")
            : t("common.delete");
          return `
      <div class="hub-server-card${s.enabled ? "" : " is-disabled"}">
        <div class="row-item plugin-row">
          <div class="row-main" ${rowTip ? `data-gb-tip="${esc(rowTip)}"` : ""}>
            <div class="row-title">
              <span>${esc(title)}</span>
              <span class="pill ${s.enabled ? "ok" : ""}">${esc(s.enabled ? t("plugins.enabled") : t("plugins.disabled"))}</span>
              <button type="button" class="tool-count-btn${isExpanded ? " is-expanded" : ""}" data-hub-tools-toggle="${esc(s.name)}" title="${esc(t("plugins.toolsToggleTip"))}">${chevronSvg}<span>${esc(t("plugins.toolsCount", { n: toolCount }))}</span></button>
              <button type="button" class="tool-probe-btn" data-hub-probe="${esc(s.name)}" title="${esc(t("plugins.probeTip"))}">${esc(t("plugins.probeBtn"))}</button>
              <button type="button" class="tool-remove-btn${isArmed ? " is-armed" : ""}" data-hub-remove="${esc(s.name)}" title="${esc(isArmed ? t("plugins.confirmRemoveTip") : t("plugins.removeTip"))}">${esc(removeLabel)}</button>
            </div>
            ${s.last_error ? `<div class="row-sub" style="color:var(--danger, #c62828)">${esc(t("plugins.errorPrefix"))}${esc(s.last_error)}</div>` : ""}
          </div>
          <div class="row-actions">
            <label class="toggle-switch" title="${esc(s.enabled ? t("plugins.serverOff") : t("plugins.serverOn"))}">
              <input type="checkbox" data-hub-toggle-switch="${esc(s.name)}" ${s.enabled ? "checked" : ""} />
              <span class="toggle-slider"></span>
            </label>
          </div>
        </div>
        <div class="collapse-slot" data-collapse-body>${toolsHtml}</div>
      </div>`;
        })
        .join("");
    }
  }

  function bindEvents() {
    document.getElementById("btn-hub-refresh").addEventListener("click", () => refreshHub({ force: true }));
    const presetsModal = document.getElementById("hub-presets-modal");
    const openPresetsModal = async () => {
      if (!presetsModal) return;
      renderHubPresets();
      presetsModal.classList.add("is-open");
      presetsModal.setAttribute("aria-hidden", "false");
      const list = document.getElementById("hub-presets-list");
      if (!_presets) list.innerHTML = `<div class="empty-state" role="status">${esc(t("plugins.hubLoading"))}</div>`;
      const res = await dispatch("hub.presets").catch(() => ({ ok: false }));
      if (res.ok) _presets = res.data.presets;
      if (!presetsModal.classList.contains("is-open")) return;
      if (res.ok) renderHubPresets();
      else if (!_presets) list.textContent = t("plugins.hubLoadFailed");
    };
    const closePresetsModal = () => {
      if (!presetsModal) return;
      presetsModal.classList.remove("is-open");
      presetsModal.setAttribute("aria-hidden", "true");
    };
    document.getElementById("btn-hub-presets-toggle")?.addEventListener("click", openPresetsModal);
    document.getElementById("btn-close-presets")?.addEventListener("click", closePresetsModal);
    presetsModal?.addEventListener("click", (ev) => {
      if (ev.target === presetsModal) closePresetsModal();
    });
    const discoverModal = document.getElementById("hub-discover-modal");
    const openDiscoverModal = () => {
      if (!discoverModal) return;
      discoverModal.classList.add("is-open");
      discoverModal.setAttribute("aria-hidden", "false");
    };
    const closeDiscoverModal = () => {
      if (!discoverModal) return;
      discoverModal.classList.remove("is-open");
      discoverModal.setAttribute("aria-hidden", "true");
    };
    document.getElementById("btn-close-discover")?.addEventListener("click", closeDiscoverModal);
    discoverModal?.addEventListener("click", (ev) => {
      if (ev.target === discoverModal) closeDiscoverModal();
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        if (presetsModal?.classList.contains("is-open")) closePresetsModal();
        if (discoverModal?.classList.contains("is-open")) closeDiscoverModal();
      }
    });

    document.getElementById("btn-hub-discover").addEventListener("click", async () => {
      const list = document.getElementById("hub-discover-list");
      if (list) {
        list.innerHTML = `<div class="empty-state">${esc(t("plugins.scanning"))}</div>`;
      }
      openDiscoverModal();
      const res = await dispatch("hub.discover");
      if (!res.ok) {
        const msg = res.error?.message || t("plugins.scanFailed");
        if (list) list.innerHTML = `<div class="empty-state">${esc(msg)}</div>`;
        return toast(msg, true);
      }
      const items = res.data.discovered || [];
      if (!items.length) {
        list.innerHTML = `<div class="empty-state">${esc(t("plugins.scanEmpty"))}</div>`;
        return;
      }
      list.innerHTML = items
        .map((src) => {
          const srvs = src.servers || [];
          const srvNames = srvs
            .map((s) => `${s.name || s.suggested_name || ""}${s.already_added ? t("plugins.importedTag") : ""}`)
            .filter(Boolean)
            .join(" · ");
          return `
      <div class="row-item">
        <div class="row-main">
          <div class="row-title">${esc(src.source || src.client || src.source_label || t("plugins.localConfig"))} <span class="pill">${esc(t("plugins.serverCount", { n: srvs.length }))}</span></div>
          ${srvNames ? `<div class="row-sub">${esc(t("plugins.containsServers", { servers: srvNames }))}</div>` : ""}
          <div class="row-sub">${esc(src.path || "")}</div>
        </div>
        <button type="button" class="btn btn-primary btn-xs" data-hub-import="${esc(src.path || "")}">${esc(t("plugins.importConfig"))}</button>
      </div>`;
        })
        .join("");
    });

    document.getElementById("btn-hub-add-submit").addEventListener("click", async () => {
      const name = document.getElementById("hub-add-name").value.trim();
      const command = document.getElementById("hub-add-cmd").value.trim();
      const argsRaw = document.getElementById("hub-add-args").value.trim();
      if (!name || !command) return toast(t("plugins.missingConfig"), true);
      const res = await mutateHub("hub.upsert", {
        server: { name, command, args: argsRaw ? argsRaw.split(/\s+/) : [], mode: "catalog", enabled: true },
      });
      if (!res.ok) return toast(res.error?.message || t("plugins.addFailed"), true);
      document.getElementById("hub-add-name").value = "";
      document.getElementById("hub-add-cmd").value = "";
      document.getElementById("hub-add-args").value = "";
      toast(t("plugins.serverAdded", { name }));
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
          return toast(res.error?.message || t("plugins.toggleFailed"), true);
        }
        _builtin = { ..._builtin, disabled_builtin_plugins: res.data.disabled_builtin_plugins || [] };
        renderBuiltinPlugins();
        toast(enabled ? t("plugins.builtinEnabled", { name: pluginId }) : t("plugins.builtinDisabled", { name: pluginId }));
      } finally {
        builtinToggle.disabled = false;
      }
      return;
    }

    const tpMaster = e.target.closest("[data-token-policy-master]");
    if (tpMaster) {
      const enabled = Boolean(tpMaster.checked);
      tpMaster.disabled = true;
      try {
        const res = await dispatch("token_policy.save", { config: { enabled } });
        if (!res.ok) {
          tpMaster.checked = !enabled;
          return toast(res.error?.message || t("plugins.tokenSaveFailed"), true);
        }
        _builtin = { ..._builtin, token_policy: res.data };
        renderBuiltinPlugins();
        if (!notifyBlockedByModelGate(res.data)) {
          toast(enabled ? t("plugins.tokenEnabled") : t("plugins.tokenDisabled"));
        }
      } finally {
        tpMaster.disabled = false;
      }
      return;
    }

    const tpItem = e.target.closest("[data-token-policy-key]");
    if (tpItem) {
      const key = tpItem.dataset.tokenPolicyKey;
      const checked = Boolean(tpItem.checked);
      tpItem.disabled = true;
      try {
        const res = await dispatch("token_policy.save", { config: { [key]: checked } });
        if (!res.ok) {
          tpItem.checked = !checked;
          return toast(res.error?.message || t("plugins.tokenOptionsFailed"), true);
        }
        _builtin = { ..._builtin, token_policy: res.data };
        renderBuiltinPlugins();
        notifyBlockedByModelGate(res.data);
      } finally {
        const gated = (key === "flashLogDistill" || key === "diffSemanticDigest" || key === "hudChatSummary" || key === "hudCardTitle") && !isAiModelReady();
        tpItem.disabled = gated;
      }
      return;
    }

    const hubSrvSwitch = e.target.closest("[data-hub-toggle-switch]");
    if (hubSrvSwitch) {
      const srvName = hubSrvSwitch.dataset.hubToggleSwitch;
      const enabled = Boolean(hubSrvSwitch.checked);
      hubSrvSwitch.disabled = true;
      try {
        const res = await mutateHub("hub.toggle", { name: srvName, enabled });
        if (!res.ok) {
          hubSrvSwitch.checked = !enabled;
          return toast(res.error?.message || t("common.toggleFailed"), true);
        }
      } finally {
        hubSrvSwitch.disabled = false;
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
          res = await mutateHub("hub.upsert", { server: { preset: pid, enabled: true, mode: "catalog" } });
        } else {
          res = await mutateHub("hub.toggle", { name: srvName, enabled });
        }
        if (!res.ok) {
          presetToggle.checked = !enabled;
          return toast(res.error?.message || t("common.operationFailed"), true);
        }
        if (!isAdded && enabled) {
          toast(t("plugins.presetAddedEnabled", { name: srvName }));
        } else {
          toast(enabled ? t("plugins.presetEnabled", { name: srvName }) : t("plugins.presetDisabled", { name: srvName }));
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
      const res = await mutateHub("hub.upsert", { server: { preset: pid, enabled: true, mode: "catalog" } });
      if (!res.ok) return toast(res.error?.message || t("plugins.presetAddFailed"), true);
      toast(t("plugins.presetAdded", { name: pid }));
      return;
    }

    const impBtn = e.target.closest("[data-hub-import]");
    if (impBtn) {
      const res = await mutateHub("hub.import", { sourcePath: impBtn.dataset.hubImport, mode: "catalog" });
      if (!res.ok) return toast(res.error?.message || t("plugins.importFailed"), true);
      toast(t("plugins.imported"));
      return;
    }

    const togBtn = e.target.closest("[data-hub-toggle]");
    if (togBtn) {
      const res = await mutateHub("hub.toggle", { name: togBtn.dataset.hubToggle, enabled: togBtn.dataset.nextEnabled === "1" });
      if (!res.ok) return toast(res.error?.message || t("common.toggleFailed"), true);
      return;
    }

    const modeBtn = e.target.closest("[data-hub-mode]");
    if (modeBtn) {
      const res = await mutateHub("hub.toggle", { name: modeBtn.dataset.hubMode, mode: modeBtn.dataset.nextMode });
      if (!res.ok) return toast(res.error?.message || t("plugins.modeFailed"), true);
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
      if (state.expandedHubServers.has(targetName) && !_toolPages.has(targetName)) loadServerTools(targetName);
      return;
    }

    const nextTools = e.target.closest("[data-hub-tools-more]");
    if (nextTools) {
      loadServerTools(nextTools.dataset.hubToolsMore);
      return;
    }

    const probeBtn = e.target.closest("[data-hub-probe]");
    if (probeBtn) {
      const targetName = probeBtn.dataset.hubProbe;
      toast(t("plugins.probing", { name: targetName }));
      const res = await mutateHub("hub.probe", { name: targetName });
      if (!res.ok) return toast(res.error?.message || t("plugins.probeFailed"), true);
      const probe = res.data.probe || {};
      const cnt = probe.tool_count ?? (probe.tools || []).length ?? 0;
      if (state.view === "plugins" && probe.ok !== false && cnt > 0 && !state.expandedHubServers.has(targetName)) {
        state.expandedHubServers.add(targetName);
        window.collapseAnim.redraw(
          () => document.querySelector(`[data-hub-tools-toggle="${CSS.escape(targetName)}"]`)?.closest(".hub-server-card"),
          renderHub,
          true,
        );
        loadServerTools(targetName);
      }
      if (probe.ok === false) {
        toast(t("plugins.probeError", { name: targetName, error: probe.error || t("plugins.probeHint") }), true);
      } else {
        toast(t("plugins.probeDone", { name: targetName, n: cnt }));
      }
      return;
    }

    const goAiBtn = e.target.closest("[data-go-ai-config]");
    if (goAiBtn) {
      e.preventDefault();
      e.stopPropagation();
      openAiConfig?.();
      return;
    }

    const tpExpand = e.target.closest("[data-tp-toggle-expand]");
    if (tpExpand) {
      if (e.target.closest(".row-actions, .toggle-switch, input, label")) return;
      e.preventDefault();
      state.tokenPolicyExpanded = !state.tokenPolicyExpanded;
      window.collapseAnim.redraw(() => document.getElementById("token-policy-card"), updateTokenPolicyCardInPlace, state.tokenPolicyExpanded);
      return;
    }

    const aiExpand = e.target.closest("[data-ai-toggle-expand]");
    if (aiExpand) {
      if (e.target.closest(".row-actions, .toggle-switch, input, label")) return;
      e.preventDefault();
      state.aiModelExpanded = !state.aiModelExpanded;
      window.collapseAnim.redraw(() => document.getElementById("ai-review-card"), updateAiModelCardInPlace, state.aiModelExpanded);
      return;
    }

    const aiConnSummary = e.target.closest("[data-ai-conn-summary]");
    if (aiConnSummary) {
      const details = aiConnSummary.closest("details");
      if (details) {
        const wasOpen = window.collapseAnim?.isOpen ? window.collapseAnim.isOpen(details) : details.open;
        state.aiConnExpanded = !wasOpen;
        syncBuiltinSig();
      }
      return;
    }

    const remHub = e.target.closest("[data-hub-remove]");
    if (remHub) {
      const targetName = remHub.dataset.hubRemove;
      if (state.armedHubRemove !== targetName) {
        state.armedHubRemove = targetName;
        if (_armTimer) clearTimeout(_armTimer);
        _armTimer = setTimeout(() => {
          if (state.armedHubRemove === targetName) {
            state.armedHubRemove = null;
            renderHub();
          }
        }, 3500);
        renderHub();
        return;
      }
      if (_armTimer) {
        clearTimeout(_armTimer);
        _armTimer = null;
      }
      state.armedHubRemove = null;
      const res = await mutateHub("hub.remove", { name: targetName });
      if (!res.ok) return toast(res.error?.message || t("common.deleteFailed"), true);
      toast(t("plugins.serverRemoved", { name: targetName }));
      return;
    }

    return next(e);
  }

  return { bindEvents, cancelHubRefresh, handleChange, handleClick, loadBuiltinPlugins, refreshHub, renderBuiltinPlugins, renderHub };
}
