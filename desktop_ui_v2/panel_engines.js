const ME_EFFORT_LABELS = {
  auto: "自动分级",
  low: "low（低）",
  medium: "medium（中）",
  high: "high（高）",
  xhigh: "xhigh（超高）",
  max: "max（极限）",
  ultra: "ultra（终极）",
};

export function createEnginesPanel({ state, dispatch, t, toast, esc, chevronSvg }) {
  let _meEnvText = "检测本机 CLI 中...";
  let _meFlashTimer = null;
  let _meModelsRequest = null;
  let _meModelsSeenRequest = null;

  function _setRoundedTip(el, text) {
    if (!el) return;
    if (text) {
      el.setAttribute("data-gb-tip", text);
      el.removeAttribute("title");
    } else {
      el.removeAttribute("data-gb-tip");
      el.removeAttribute("title");
    }
  }

  function _meFlashStatus(msg) {
    const el = document.getElementById("me-env-status");
    if (!el) return;
    if (_meFlashTimer) clearTimeout(_meFlashTimer);
    el.textContent = msg;
    el.classList.add("me-saved-flash");
    _meFlashTimer = setTimeout(() => {
      el.classList.remove("me-saved-flash");
      el.textContent = _meEnvText;
    }, 1600);
  }

  function _formatNewModelsTip(newModels) {
    if (!Array.isArray(newModels) || !newModels.length) return "";
    const lines = newModels.map((m) => `• [${m.engine || ""}] ${window.formatModelLabel({ model: m.displayName || m.id })}`);
    return `发现 ${newModels.length} 个新模型（查看后 24 小时自动消失）：\n${lines.join("\n")}`;
  }

  function updateMeNewBadge() {
    const badge = document.getElementById("me-new-model-badge");
    if (!badge) return;
    const list = (state.meModels && state.meModels.newModels) || [];
    if (!list.length) {
      badge.classList.add("hidden");
      _setRoundedTip(badge, "");
      return;
    }
    badge.classList.remove("hidden");
    _setRoundedTip(badge, _formatNewModelsTip(list));
  }

  function updateMultiEngineSummaryPill() {
    const pill = document.getElementById("me-summary-pill");
    const cfg = state.meConfig || {};
    const mode = document.getElementById("me-mode")?.value || cfg.mode || "auto";
    const cEl = document.getElementById("me-codex-enabled");
    const aEl = document.getElementById("me-agy-enabled");
    const cOn = cEl ? Boolean(cEl.checked) : cfg.codexEnabled !== false;
    const aOn = aEl ? Boolean(aEl.checked) : (cfg.agyEnabled !== undefined ? cfg.agyEnabled : cfg.allowAgyInAuto) !== false;
    document.getElementById("me-row-codex")?.classList.toggle("me-row-disabled", !cOn);
    document.getElementById("me-row-agy")?.classList.toggle("me-row-disabled", !aOn);
    if (!pill) return;
    if (mode === "off") {
      pill.textContent = "关闭 · 仅显式调用";
      pill.className = "pill";
      return;
    }
    const active = [];
    if (cOn) active.push("Codex");
    if (aOn) active.push("AGY");
    pill.textContent = active.length ? `自动 · ${active.join(" + ")}` : "自动 · 引擎均停用";
    pill.className = active.length ? "pill ok" : "pill";
  }

  function syncCodexEffortOptions(preferred) {
    const modelSel = document.getElementById("me-codex-model");
    const effSel = document.getElementById("me-codex-effort");
    if (!effSel) return;
    const curModel = modelSel ? modelSel.value : "";
    const curVal = preferred !== undefined ? preferred : effSel.value || "auto";
    const models = (state.meModels && state.meModels.codexModels) || [];
    const matched = models.find((m) => m.id === curModel);
    const efforts = (matched && Array.isArray(matched.efforts) && matched.efforts.length)
      ? matched.efforts
      : ["low", "medium", "high", "xhigh"];
    const opts = [`<option value="auto">${esc(ME_EFFORT_LABELS.auto)}</option>`];
    for (const e of efforts) {
      opts.push(`<option value="${esc(e)}">${esc(ME_EFFORT_LABELS[e] || e)}</option>`);
    }
    effSel.innerHTML = opts.join("");
    effSel.value = efforts.includes(curVal) || curVal === "auto" ? curVal : "auto";
  }

  function syncAgyEffortOptions(preferred) {
    const modelSel = document.getElementById("me-agy-model");
    const effSel = document.getElementById("me-agy-effort");
    if (!effSel) return;
    const curModel = modelSel ? modelSel.value : "";
    const curVal = preferred !== undefined ? preferred : effSel.value || "auto";
    const models = (state.meModels && state.meModels.agyModels) || [];
    const matched = models.find((m) => m.id === curModel);
    const isOrch = Boolean(
      (matched && matched.isOrchestrator) ||
      curModel.toLowerCase().includes("orchestrator")
    );
    if (isOrch) {
      effSel.innerHTML = `<option value="auto">由 Orchestrator 预设</option>`;
      effSel.value = "auto";
      effSel.disabled = true;
      return;
    }
    effSel.disabled = false;
    const efforts = (matched && Array.isArray(matched.efforts) && matched.efforts.length)
      ? matched.efforts
      : ["low", "medium", "high", "xhigh"];
    const opts = [`<option value="auto">自动</option>`];
    for (const e of efforts) {
      opts.push(`<option value="${esc(e)}">${esc(ME_EFFORT_LABELS[e] || e)}</option>`);
    }
    effSel.innerHTML = opts.join("");
    effSel.value = efforts.includes(curVal) || curVal === "auto" ? curVal : "auto";
  }

  function populateMultiEngineModelSelects() {
    const cfg = state.meConfig || {};
    const data = state.meModels || {};
    const modeEl = document.getElementById("me-mode");
    if (modeEl) modeEl.value = cfg.mode || "auto";
    const cEn = document.getElementById("me-codex-enabled");
    if (cEn) cEn.checked = cfg.codexEnabled !== false;
    const aEn = document.getElementById("me-agy-enabled");
    if (aEn) aEn.checked = (cfg.agyEnabled !== undefined ? cfg.agyEnabled : cfg.allowAgyInAuto) !== false;
    const pHyg = document.getElementById("me-prompt-hygiene");
    if (pHyg) pHyg.checked = Boolean(cfg.promptHygiene);
    const repoMap = document.getElementById("me-inject-repo-map");
    if (repoMap) repoMap.checked = cfg.injectRepoMap !== false;
    const retrySel = document.getElementById("me-max-retry-rounds");
    if (retrySel) retrySel.value = String(cfg.maxAutoRetryRounds || "2");

    const codexSel = document.getElementById("me-codex-model");
    const agySel = document.getElementById("me-agy-model");

    if (codexSel) {
      const saved = cfg.codexModel || "";
      const list = Array.isArray(data.codexModels) ? data.codexModels : [];
      const opts = [`<option value="">跟随 CLI 默认</option>`];
      const seen = new Set([""]);
      for (const m of list) {
        if (!m || !m.id || seen.has(m.id)) continue;
        seen.add(m.id);
        const tag = m.isDefault ? " (默认)" : "";
        opts.push(`<option value="${esc(m.id)}">${esc(m.displayName || m.id)}${tag}</option>`);
      }
      if (saved && !seen.has(saved)) {
        opts.push(`<option value="${esc(saved)}">${esc(window.formatModelLabel({ model: saved }))}</option>`);
      }
      codexSel.innerHTML = opts.join("");
      codexSel.value = saved;
    }

    if (agySel) {
      const saved = cfg.agyModel || "";
      const list = Array.isArray(data.agyModels) ? data.agyModels : [];
      const opts = [`<option value="">跟随 CLI 默认</option>`];
      const seen = new Set([""]);
      for (const m of list) {
        if (!m || !m.id || seen.has(m.id)) continue;
        seen.add(m.id);
        opts.push(`<option value="${esc(m.id)}">${esc(m.displayName || m.id)}</option>`);
      }
      if (saved && !seen.has(saved)) {
        opts.push(`<option value="${esc(saved)}">${esc(window.formatModelLabel({ model: saved }))}</option>`);
      }
      agySel.innerHTML = opts.join("");
      agySel.value = saved;
    }

    syncCodexEffortOptions(cfg.codexEffortPolicy || "auto");
    syncAgyEffortOptions(cfg.agyEffortPolicy || "auto");
    updateMultiEngineSummaryPill();
    updateMeNewBadge();
    const envEl = document.getElementById("me-env-status");
    if (envEl && !envEl.classList.contains("me-saved-flash")) {
      envEl.textContent = _meEnvText;
    }
  }

  function markNewModelsSeen() {
    const models = state.meModels;
    if (_meModelsSeenRequest || !models?.newModels?.length || models.newModelsSeenAt) return;
    _meModelsSeenRequest = dispatch("multi_engine.models.seen").then((res) => {
      if (res.ok) models.newModelsSeenAt = res.data?.newModelsSeenAt;
    }).finally(() => {
      _meModelsSeenRequest = null;
    });
  }

  function loadMultiEngineModels(force = false) {
    if (_meModelsRequest) return _meModelsRequest;
    const btn = document.getElementById("btn-me-refresh-models");
    if (btn) btn.disabled = true;
    const envEl = document.getElementById("me-env-status");
    if (envEl && force) envEl.textContent = "拉取模型列表中...";
    _meModelsRequest = (async () => {
      try {
        const res = await dispatch("multi_engine.models.list", { force });
        if (!res.ok || !res.data) {
          if (force) toast(res.error?.message || "拉取模型列表失败", true);
          return;
        }
        state.meModels = res.data;
        populateMultiEngineModelSelects();
        if (state.meExpanded) markNewModelsSeen();
        if (force) {
          const cCnt = (res.data.codexModels || []).length;
          const aCnt = (res.data.agyModels || []).length;
          _meFlashStatus(`已同步 Codex(${cCnt}) · AGY(${aCnt})`);
        }
      } finally {
        _meModelsRequest = null;
        const currentBtn = document.getElementById("btn-me-refresh-models");
        if (currentBtn) currentBtn.disabled = false;
        const currentEnv = document.getElementById("me-env-status");
        if (currentEnv && !currentEnv.classList.contains("me-saved-flash")) {
          currentEnv.textContent = _meEnvText;
        }
      }
    })();
    return _meModelsRequest;
  }

  async function loadMultiEngineConfig() {
    const res = await dispatch("multi_engine.config.get");
    if (!res.ok || !res.data) return;
    const d = res.data;
    state.meConfig = d;
    if (d.env) {
      const cOk = d.env.codexAvailable ? "Codex ✓" : "Codex 未安装";
      const aOk = d.env.agyAvailable ? "AGY ✓" : "AGY 未安装";
      _meEnvText = `${cOk} · ${aOk}`;
    }
    populateMultiEngineModelSelects();
  }

  async function autoSaveMultiEngineConfig() {
    const payload = {
      mode: document.getElementById("me-mode")?.value || "auto",
      codexEnabled: Boolean(document.getElementById("me-codex-enabled")?.checked),
      codexModel: document.getElementById("me-codex-model")?.value || "",
      codexEffortPolicy: document.getElementById("me-codex-effort")?.value || "auto",
      agyEnabled: Boolean(document.getElementById("me-agy-enabled")?.checked),
      agyModel: document.getElementById("me-agy-model")?.value || "",
      agyEffortPolicy: document.getElementById("me-agy-effort")?.value || "auto",
      promptHygiene: Boolean(document.getElementById("me-prompt-hygiene")?.checked),
      injectRepoMap: document.getElementById("me-inject-repo-map") ? Boolean(document.getElementById("me-inject-repo-map").checked) : (state.meConfig?.injectRepoMap !== false),
      maxAutoRetryRounds: document.getElementById("me-max-retry-rounds")?.value || state.meConfig?.maxAutoRetryRounds || "2",
    };
    state.meConfig = { ...(state.meConfig || {}), ...payload };
    updateMultiEngineSummaryPill();
    const res = await dispatch("multi_engine.config.save", { config: payload });
    if (!res.ok) {
      toast(res.error?.message || "自动保存多模型协作配置失败", true);
      return;
    }
    if (res.data) state.meConfig = res.data;
    _meFlashStatus("已自动保存 ✓");
  }

  async function runMultiEngineTest(engine, btnEl) {
    const box = document.getElementById("me-test-result");
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = "测试中";
    }
    if (box) {
      box.className = "me-test-result";
      box.textContent = `正在检测 ${engine === "codex" ? "Codex" : "AGY"} 本机服务与连接...`;
    }
    try {
      const res = await dispatch("multi_engine.engine.test", { engine });
      const data = (res.ok && res.data) ? res.data : { ok: false, message: res.error?.message || "测试调用失败" };
      if (box) {
        box.className = `me-test-result ${data.ok ? "ok" : "err"}`;
        const pathHint = data.binary ? ` · ${data.binary}` : "";
        box.textContent = `${data.ok ? "✓" : "✗"} ${data.message || ""}${pathHint}`;
      }
      toast(data.message || (data.ok ? "连接正常" : "连接失败"), !data.ok);
    } finally {
      if (btnEl) {
        btnEl.disabled = false;
        btnEl.textContent = "测试";
      }
    }
  }

  function buildGeminiCollabGuidePrompt() {
    const rawLimit = document.getElementById("me-max-retry-rounds")?.value || state.meConfig?.maxAutoRetryRounds || "2";
    const limitLabel = rawLimit === "unlimited" ? "无限（直至收敛或验证通过）" : `${rawLimit} 轮`;
    return [
      "请记住以下使用 LocalPilot（Gemini Bridge Plus）本地协作插件的工作习惯，并在后续对话中自动遵循：",
      "1. 高效调用与省额度：涉及本地代码任务时，先用只读工具摸清目录、定位精确文件与行号，再决定是否派发子模型；派发时尽量传精确文件路径/行号锚点并复用会话 ID。单点小改动直接主模型完成，大范围重构、复杂排错或评审再派给 Codex / AGY；多文件读写优先批量工具。",
      "2. 沙箱验证与人工交接：子模型沙箱内不拉起 GUI 浏览器，改完后由主模型在本机实测验证。如果子模型要求的测试点你无法自动测到，先自己想替代办法；实在测不到就直接结束本轮，明确说明现状、需要我手动测什么以及需要我提供哪些结果。",
      `3. 公用轮次上限：当前多轮协作与讨论上限设为「${limitLabel}」，自动回传修复和多模型讨论共用该上限，达上限或需人工拍板时果断收口。`,
      "4. 三人讨论（Gemini + Codex + AGY）：仅在我明确要求时开启（遇到疑难排错或重大分歧时你可主动建议、等我确认再开），讨论阶段全程只读，拍板后再由单模型改代码。第 1 轮你先形成自己的独立建议（记录在 moderator_take 中，不剧透给子模型）并并行盲审 Codex 和 AGY；第 2 轮起把三方观点打包放进 relay_context 并行发给两人互评（prompt 只写简短本轮焦点，界面会隐藏传话内容呈现干净群聊）。达成共识或出现明显优胜解时直接拍板并说明淘汰理由，剩余为主观取舍或达上限时收敛 2 个核心方案交给我拍板。",
    ].join("\n");
  }

  async function copyGeminiCollabGuide(btnEl) {
    const text = buildGeminiCollabGuidePrompt();
    try {
      const api = window.pywebview?.api;
      if (api?.copy_text) {
        const res = await api.copy_text(text);
        if (!res?.ok) throw new Error(res?.error || "复制失败");
      } else {
        await navigator.clipboard.writeText(text);
      }
      _meFlashStatus("已复制协作提示词 ✓");
      toast("已复制 Gemini 协作提示词，直接发给 Gemini 记住或贴入 Gem 即可");
      if (btnEl) {
        const old = btnEl.textContent;
        btnEl.textContent = "已复制 ✓";
        setTimeout(() => { btnEl.textContent = old; }, 1600);
      }
    } catch (err) {
      toast(err?.message || "复制协作提示词失败", true);
    }
  }

  function renderMultiEngineDrawerHtml() {
    return `<div class="me-drawer" id="me-drawer">
              <div class="me-drawer-head">
                <span class="muted small">修改即自动保存 · 开启插件前也可先点击右侧测试</span>
                <div class="me-drawer-head-right">
                  <span class="muted small" id="me-env-status">${esc(_meEnvText)}</span>
                  <button type="button" class="btn btn-ghost btn-xs me-refresh-btn" id="btn-me-refresh-models" title="重新从本机 Codex / AGY CLI 拉取模型列表" ${_meModelsRequest ? "disabled" : ""}>↻</button>
                  <span class="me-new-badge hidden" id="me-new-model-badge">新</span>
                </div>
              </div>
              <div class="me-mode-row">
                <span class="me-row-label">协作模式</span>
                <select class="input input-sm" id="me-mode">
                  <option value="auto">自动（Auto · 按启用引擎智能调度）</option>
                  <option value="off">关闭（Off · 仅对话中显式点名时调用）</option>
                </select>
              </div>
              <div class="me-mode-row">
                <span class="me-row-label" data-gb-tip="自动回传修复与多模型三人讨论共用的最大轮次上限；达到上限后将收敛结论或暂停交由你实测/拍板。">多轮协作上限</span>
                <select class="input input-sm" id="me-max-retry-rounds">
                  <option value="1">1 轮（省额度）</option>
                  <option value="2">2 轮（默认）</option>
                  <option value="5">5 轮</option>
                  <option value="unlimited">无限（直至收敛/通过）</option>
                </select>
              </div>
              <div class="me-engine-grid" id="me-row-codex">
                <label class="me-engine-toggle" title="启用或停用 Codex 引擎">
                  <span class="toggle-switch toggle-switch-sm">
                    <input type="checkbox" id="me-codex-enabled" checked />
                    <span class="toggle-slider"></span>
                  </span>
                  <span class="me-engine-name">Codex</span>
                </label>
                <select class="input input-sm" id="me-codex-model" title="Codex 模型列表（读取自本机 codex）">
                  <option value="">跟随 CLI 默认</option>
                </select>
                <select class="input input-sm" id="me-codex-effort" data-gb-tip="Codex 思考强度：选择「自动分级」时默认偏省额度（只读分析降为 low、写入任务为 medium）；需要最高深度请直接选 high / xhigh">
                  <option value="auto">自动分级</option>
                </select>
                <button type="button" class="btn btn-secondary btn-xs me-test-btn" data-me-test="codex" title="检测本机 Codex CLI 安装与登录连通状态">测试</button>
              </div>
              <div class="me-engine-grid" id="me-row-agy">
                <label class="me-engine-toggle" title="启用或停用 AGY 引擎">
                  <span class="toggle-switch toggle-switch-sm">
                    <input type="checkbox" id="me-agy-enabled" checked />
                    <span class="toggle-slider"></span>
                  </span>
                  <span class="me-engine-name">AGY</span>
                </label>
                <select class="input input-sm" id="me-agy-model" title="AGY 模型列表（读取自本机 agy models）">
                  <option value="">跟随 CLI 默认</option>
                </select>
                <select class="input input-sm" id="me-agy-effort" data-gb-tip="AGY 思考强度：选择「自动」时默认使用中等深度（medium）；需要最高深度请直接选 high / xhigh">
                  <option value="auto">自动</option>
                </select>
                <button type="button" class="btn btn-secondary btn-xs me-test-btn" data-me-test="agy" title="检测本机 AGY CLI 安装与登录连通状态">测试</button>
              </div>
              <div class="tp-sub-row">
                <div class="tp-sub-main" data-gb-tip="开启后限制对方单次切片 ≤120 行、调用 ≤10 次、报告压在 ~3000 字且拦截超 2 万字 Prompt；关闭则放开阅读与输出深度。">
                  <div class="tp-sub-title">
                    <span>多模型省流提示词约束</span>
                    <span class="pill pill-muted">省 Codex / AGY</span>
                  </div>
                </div>
                <label class="toggle-switch toggle-switch-sm" title="开启或关闭多模型省流提示词约束">
                  <input type="checkbox" id="me-prompt-hygiene" ${state.meConfig?.promptHygiene ? "checked" : ""} />
                  <span class="toggle-slider"></span>
                </label>
              </div>
              <div class="tp-sub-row">
                <div class="tp-sub-main" data-gb-tip="每次新会话派发前由本地零成本实时生成目录结构与顶层数据结构/类/函数行号大纲并注入首条 Prompt（不落盘、不屏蔽任何目录），方便对方自主判断跳过无关文件、直奔目标代码。">
                  <div class="tp-sub-title">
                    <span>预注入项目结构与符号大纲</span>
                    <span class="pill pill-muted">省 Codex / AGY</span>
                  </div>
                </div>
                <label class="toggle-switch toggle-switch-sm" title="开启或关闭预注入项目结构与符号大纲">
                  <input type="checkbox" id="me-inject-repo-map" ${state.meConfig?.injectRepoMap !== false ? "checked" : ""} />
                  <span class="toggle-slider"></span>
                </label>
              </div>
              <div class="tp-sub-row">
                <div class="tp-sub-main" data-gb-tip="复制一份包含本插件最佳实践、本地验证交接与三人讨论约定的精简提示词，发给 Gemini 记住或贴入 Gem 即可开箱沿用（也可分享给其他使用本插件的人）。">
                  <div class="tp-sub-title">
                    <span>Gemini 协作约定提示词</span>
                    <span class="pill pill-muted">一键同步</span>
                  </div>
                </div>
                <button type="button" class="btn btn-secondary btn-xs" id="btn-me-copy-guide">复制提示词</button>
              </div>
              <div class="me-test-result hidden" id="me-test-result"></div>
            </div>`;
  }

  function renderMultiEngineCard(pl, isOn, renderPermCapsule) {
    const exp = Boolean(state.meExpanded);
    const label = exp ? "收起多模型协作配置" : "展开多模型协作配置";
    const descTip = pl.description || pl.permissionKey || "";
    return `
    <div class="me-builtin-card${exp ? " is-expanded" : ""}" id="multi-engine-card">
      <div class="row-item plugin-row ${isOn ? "" : "is-disabled"}" data-me-toggle-expand="1" ${descTip ? `data-gb-tip="${esc(descTip)}"` : ""} style="cursor:pointer;">
        <div class="row-main">
          <div class="row-title">
            <button type="button" class="me-expand-btn" aria-controls="me-drawer-slot" aria-expanded="${exp}" aria-label="${label}" data-gb-tip="${label}">${chevronSvg}</button>
            <span>${esc(pl.name)}</span>
            <span class="pill ${isOn ? "ok" : ""}">${esc(isOn ? t("plugins.loaded") : t("plugins.closed"))}</span>
            ${renderPermCapsule(pl)}
            <span class="pill" id="me-summary-pill">自动 · Codex + AGY</span>
          </div>
        </div>
        <div class="row-actions">
          <label class="toggle-switch" title="${esc(isOn ? "关闭此能力" : "开启此能力")}">
            <input type="checkbox" data-builtin-toggle="${esc(pl.id)}" ${isOn ? "checked" : ""} />
            <span class="toggle-slider"></span>
          </label>
        </div>
      </div>
      <div class="me-drawer-slot" id="me-drawer-slot" ${exp ? "" : "inert"}>
        <div class="me-drawer-clip">${renderMultiEngineDrawerHtml()}</div>
      </div>
    </div>`;
  }

  function bindEvents() {
    document.body.addEventListener("mouseover", (e) => {
      const newBadge = e.target.closest("#me-new-model-badge");
      if (newBadge && !newBadge.classList.contains("hidden")) {
        markNewModelsSeen();
      }
    });

    document.body.addEventListener("change", (e) => {
      const id = e.target && e.target.id;
      if (id === "me-codex-model") {
        syncCodexEffortOptions();
        autoSaveMultiEngineConfig();
        return;
      }
      if (id === "me-agy-model") {
        syncAgyEffortOptions();
        autoSaveMultiEngineConfig();
        return;
      }
      if (id === "me-mode" || id === "me-max-retry-rounds" || id === "me-codex-enabled" || id === "me-codex-effort" || id === "me-agy-enabled" || id === "me-agy-effort" || id === "me-prompt-hygiene" || id === "me-inject-repo-map") {
        autoSaveMultiEngineConfig();
      }
    });
  }

  async function handleClick(e, next) {
    const meCopyGuideBtn = e.target.closest("#btn-me-copy-guide");
    if (meCopyGuideBtn) {
      e.preventDefault();
      e.stopPropagation();
      copyGeminiCollabGuide(meCopyGuideBtn);
      return;
    }

    const meRefreshBtn = e.target.closest("#btn-me-refresh-models");
    if (meRefreshBtn) {
      e.preventDefault();
      e.stopPropagation();
      loadMultiEngineModels(true);
      return;
    }

    const meTestBtn = e.target.closest("[data-me-test]");
    if (meTestBtn) {
      e.preventDefault();
      e.stopPropagation();
      runMultiEngineTest(meTestBtn.dataset.meTest, meTestBtn);
      return;
    }

    const meExpandTarget = e.target.closest("[data-me-toggle-expand]");
    if (meExpandTarget) {
      if (e.target.closest(".row-actions, .toggle-switch, input, label")) return next(e);
      e.preventDefault();
      const card = meExpandTarget.closest("#multi-engine-card");
      const slot = document.getElementById("me-drawer-slot");
      const btn = meExpandTarget.querySelector(".me-expand-btn");
      const expanded = !state.meExpanded;
      const label = expanded ? "收起多模型协作配置" : "展开多模型协作配置";
      state.meExpanded = expanded;
      card.classList.toggle("is-expanded", expanded);
      slot.inert = !expanded;
      btn.setAttribute("aria-expanded", String(expanded));
      btn.setAttribute("aria-label", label);
      btn.setAttribute("data-gb-tip", label);
      if (expanded) {
        // Give the disclosure a frame before asking the desktop bridge for models.
        requestAnimationFrame(() => requestAnimationFrame(() => {
          if (!state.meExpanded) return;
          if (state.meModels) markNewModelsSeen();
          else loadMultiEngineModels();
        }));
      }
      return;
    }

    return next(e);
  }

  return { bindEvents, handleClick, loadMultiEngineConfig, loadMultiEngineModels, populateMultiEngineModelSelects, renderMultiEngineCard };
}
