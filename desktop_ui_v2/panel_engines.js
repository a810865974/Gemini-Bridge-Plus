const { APP_NAME, APP_SHORT_NAME, ENGINE_META, COLLAB_ROUND_OPTIONS, DEFAULT_COLLAB_ROUNDS, PLUGIN_LABELS } = window.gbLabels;
const { codex, agy, gemini_web: geminiWeb, gemini_web_2: geminiWeb2, copilot_web: copilotWeb } = ENGINE_META;
const engineNames = [codex.shortName, agy.shortName].join(" / ");
const AUTO_SAVE_IDS = new Set([
  "me-mode", "me-max-retry-rounds", "me-codex-enabled", "me-codex-effort",
  "me-agy-enabled", "me-agy-effort", "me-prompt-hygiene", "me-inject-repo-map",
  "me-gw-enabled", "me-gw2-enabled", "me-cw-enabled", "me-gw-switch-threshold",
  "me-gw-window-mode", "me-gw-idle-reload", "me-gw-reuse-limit",
  "me-gw-model", "me-gw-effort", "me-gw-max-tabs", "me-gw-closed-loop", "me-gw-auto-approve-mcp", "me-gw-min-interval", "me-gw-cooldown",
  "me-gw-stall-timeout", "me-gw-port", "me-gw-profile-dir",
  "me-gw2-port", "me-gw2-profile-dir",
  "me-gw-chrome-path",
]);

export function createEnginesPanel({ state, dispatch, dispatchBackground, getViewSignal = () => undefined, t, toast, esc, chevronSvg }) {
  const bgDispatch = dispatchBackground || dispatch;
  let _meEnv = null;
  let _meFlashTimer = null;
  let _meModelsRequest = null;
  let _meModelsSeenRequest = null;

  function environmentText() {
    if (!_meEnv) return t("eng.detectingCli");
    const label = (engine, available) => available ? `${engine} ✓` : t("eng.notInstalled", { engine });
    const gwLabel = _meEnv.geminiWebAvailable
      ? `${geminiWeb.shortName} ✓`
      : t("eng.gw.notFound", { engine: geminiWeb.shortName });
    return `${label(codex.shortName, _meEnv.codexAvailable)} · ${label(agy.shortName, _meEnv.agyAvailable)} · ${gwLabel}`;
  }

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
      el.textContent = environmentText();
    }, 1600);
  }

  function _formatNewModelsTip(newModels) {
    if (!Array.isArray(newModels) || !newModels.length) return "";
    const lines = newModels.map((m) => `• [${m.engine || ""}] ${window.formatModelLabel({ model: m.displayName || m.id })}`);
    return `${t("eng.newModels", { n: newModels.length })}\n${lines.join("\n")}`;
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
    const gwEl = document.getElementById("me-gw-enabled");
    const gw2El = document.getElementById("me-gw2-enabled");
    const cwEl = document.getElementById("me-cw-enabled");
    const cOn = cEl ? Boolean(cEl.checked) : cfg.codexEnabled !== false;
    const aOn = aEl ? Boolean(aEl.checked) : cfg.agyEnabled !== false;
    const gwOn = gwEl ? Boolean(gwEl.checked) : cfg.geminiWebEnabled !== false;
    const gw2On = gw2El ? Boolean(gw2El.checked) : cfg.geminiWeb2Enabled === true;
    const cwOn = cwEl ? Boolean(cwEl.checked) : cfg.copilotWebEnabled !== false;
    document.getElementById("me-row-codex")?.classList.toggle("me-row-disabled", !cOn);
    document.getElementById("me-row-agy")?.classList.toggle("me-row-disabled", !aOn);
    document.getElementById("me-row-gemini-web")?.classList.toggle("me-row-disabled", !gwOn && !gw2On);
    document.getElementById("me-row-copilot-web")?.classList.toggle("me-row-disabled", !cwOn);
    if (!pill) return;
    if (mode === "off") {
      pill.textContent = t("eng.summaryOff");
      pill.className = "pill";
      return;
    }
    const active = [];
    if (cOn) active.push(codex.shortName);
    if (aOn) active.push(agy.shortName);
    if (gwOn) active.push(geminiWeb.shortName);
    if (gw2On) active.push(geminiWeb2.shortName);
    if (cwOn) active.push(copilotWeb.shortName);
    pill.textContent = active.length ? t("eng.summaryAuto", { engines: active.join(" + ") }) : t("eng.summaryIdle");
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
    const opts = [`<option value="auto">${esc(t("eng.effort.auto"))}</option>`];
    for (const e of efforts) {
      opts.push(`<option value="${esc(e)}">${esc(t(`eng.effort.${e}`, {}, e))}</option>`);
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
      effSel.innerHTML = `<option value="auto">${esc(t("eng.orchestrator"))}</option>`;
      effSel.value = "auto";
      effSel.disabled = true;
      return;
    }
    effSel.disabled = false;
    const efforts = (matched && Array.isArray(matched.efforts) && matched.efforts.length)
      ? matched.efforts
      : ["low", "medium", "high", "xhigh"];
    const opts = [`<option value="auto">${esc(t("eng.auto"))}</option>`];
    for (const e of efforts) {
      opts.push(`<option value="${esc(e)}">${esc(t(`eng.effort.${e}`, {}, e))}</option>`);
    }
    effSel.innerHTML = opts.join("");
    effSel.value = efforts.includes(curVal) || curVal === "auto" ? curVal : "auto";
  }

  function getInitialGeminiWebProbe() {
    const candidates = [
      state.meGwProbe,
      state.status?.engines?.gemini_web,
      state.dashboard?.engines?.gemini_web,
      state.meConfig?.env?.geminiWebModes,
    ];
    for (const item of candidates) {
      if (item && (Array.isArray(item.models) || item.currentMode || item.currentThinkingLevel)) {
        return item;
      }
    }
    return null;
  }

  function renderGeminiWebModelOptions(models, selectedValue) {
    const sel = document.getElementById("me-gw-model");
    if (!sel) return;
    const targetVal = (selectedValue !== undefined && selectedValue !== null && String(selectedValue).trim() !== "")
      ? String(selectedValue).trim()
      : (sel.value || "auto");
    sel.innerHTML = "";

    const appendOpt = (value, text, disabled = false) => {
      const opt = document.createElement("option");
      opt.value = value;
      opt.textContent = text;
      opt.disabled = Boolean(disabled);
      sel.appendChild(opt);
    };

    appendOpt("auto", t("eng.gw.modelAuto"), false);
    appendOpt("web_auto", t("eng.gw.modelWebAuto"), false);

    const seen = new Set(["auto", "web_auto"]);
    let resolvedVal = targetVal;
    const targetLower = targetVal.toLowerCase();
    for (const item of (Array.isArray(models) ? models : [])) {
      if (!item || item.isWebAuto) continue;
      let val = String(item.subtitle || item.title || item.testId || "").trim();
      if (!val) continue;
      if (seen.has(val) && item.testId && !seen.has(String(item.testId).trim())) {
        val = String(item.testId).trim();
      }
      if (seen.has(val)) continue;
      seen.add(val);
      const baseText = String(item.subtitle || item.title || val).trim();
      const label = item.locked ? `${baseText} (${t("eng.gw.modelLocked")})` : baseText;
      const aliases = [val, item.subtitle, item.title, item.label, item.testId]
        .map((s) => String(s || "").trim().toLowerCase())
        .filter(Boolean);
      const isTargetMatch = Boolean(targetLower && aliases.includes(targetLower));
      if (isTargetMatch) resolvedVal = val;
      appendOpt(val, label, Boolean(item.locked));
    }

    if (resolvedVal && !seen.has(resolvedVal)) {
      appendOpt(resolvedVal, resolvedVal, false);
    }
    sel.value = resolvedVal;
    if (sel.value !== resolvedVal) {
      sel.value = "auto";
    }
  }

  function updateGeminiWebLiveHint(probeData) {
    const hintEl = document.getElementById("me-gw-live-hint");
    if (!hintEl) return;
    if (!probeData || (!probeData.currentMode && !probeData.currentThinkingLevel)) {
      hintEl.classList.add("hidden");
      hintEl.textContent = "";
      return;
    }
    const mode = String(probeData.currentMode || "-");
    const level = String(probeData.currentThinkingLevel || "-");
    hintEl.textContent = t("eng.gw.liveCurrent", { mode, level });
    hintEl.classList.remove("hidden");
  }

  function applyGeminiWebProbe(data) {
    if (!data || typeof data !== "object") return;
    const hasModels = Array.isArray(data.models);
    const hasCurrent = Boolean(data.currentMode || data.currentThinkingLevel);
    if (!hasModels && !hasCurrent) return;
    const prev = state.meGwProbe || {};
    state.meGwProbe = {
      ...prev,
      ...(hasModels ? { models: data.models } : {}),
      ...(data.currentMode !== undefined ? { currentMode: data.currentMode } : {}),
      ...(data.currentThinkingLevel !== undefined ? { currentThinkingLevel: data.currentThinkingLevel } : {}),
      ...(Array.isArray(data.thinkingLevels) ? { thinkingLevels: data.thinkingLevels } : {}),
      ...(data.hasThinkingSubmenu !== undefined ? { hasThinkingSubmenu: data.hasThinkingSubmenu } : {}),
    };
    const sel = document.getElementById("me-gw-model");
    const selectedValue = sel ? sel.value : (state.meConfig?.geminiWebModelPolicy || "auto");
    renderGeminiWebModelOptions(state.meGwProbe.models, selectedValue);
    updateGeminiWebLiveHint(state.meGwProbe);
  }

  function populateMultiEngineModelSelects() {
    const cfg = state.meConfig || {};
    const data = state.meModels || {};
    const modeEl = document.getElementById("me-mode");
    if (modeEl) modeEl.value = cfg.mode || "auto";
    const cEn = document.getElementById("me-codex-enabled");
    if (cEn) cEn.checked = cfg.codexEnabled !== false;
    const aEn = document.getElementById("me-agy-enabled");
    if (aEn) aEn.checked = cfg.agyEnabled !== false;
    const pHyg = document.getElementById("me-prompt-hygiene");
    if (pHyg) pHyg.checked = Boolean(cfg.promptHygiene);
    const repoMap = document.getElementById("me-inject-repo-map");
    if (repoMap) repoMap.checked = cfg.injectRepoMap !== false;
    const retrySel = document.getElementById("me-max-retry-rounds");
    if (retrySel) retrySel.value = String(cfg.maxAutoRetryRounds || DEFAULT_COLLAB_ROUNDS);

    const codexSel = document.getElementById("me-codex-model");
    const agySel = document.getElementById("me-agy-model");

    if (codexSel) {
      const saved = cfg.codexModel || "";
      const list = Array.isArray(data.codexModels) ? data.codexModels : [];
      const opts = [`<option value="">${esc(t("eng.cliDefault"))}</option>`];
      const seen = new Set([""]);
      for (const m of list) {
        if (!m || !m.id || seen.has(m.id)) continue;
        seen.add(m.id);
        const tag = m.isDefault ? t("eng.defaultTag") : "";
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
      const opts = [`<option value="">${esc(t("eng.cliDefault"))}</option>`];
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

    const setControlVal = (id, val, fallback) => {
      const el = document.getElementById(id);
      if (!el) return;
      const str = String(val ?? fallback);
      el.value = str;
      if (el.tagName === "SELECT" && el.value !== str) {
        if (val !== undefined && val !== null && str !== "") {
          const opt = document.createElement("option");
          opt.value = str;
          opt.textContent = str;
          el.appendChild(opt);
          el.value = str;
        } else {
          el.value = String(fallback);
        }
      }
    };
    const gwEn = document.getElementById("me-gw-enabled");
    if (gwEn) gwEn.checked = cfg.geminiWebEnabled !== false;
    const gw2En = document.getElementById("me-gw2-enabled");
    if (gw2En) gw2En.checked = cfg.geminiWeb2Enabled === true;
    const cwEn = document.getElementById("me-cw-enabled");
    if (cwEn) cwEn.checked = cfg.copilotWebEnabled !== false;
    setControlVal("me-gw-switch-threshold", cfg.geminiWebSwitchThresholdPct, 15);
    setControlVal("me-gw-window-mode", cfg.geminiWebWindowMode, "minimized");
    setControlVal("me-gw-idle-reload", cfg.geminiWebIdleReloadMin, 60);
    setControlVal("me-gw-reuse-limit", cfg.geminiWebReuseChatLimit, "1");
    const gwProbe = getInitialGeminiWebProbe();
    if (gwProbe && !state.meGwProbe) state.meGwProbe = gwProbe;
    renderGeminiWebModelOptions(gwProbe?.models, cfg.geminiWebModelPolicy || "auto");
    updateGeminiWebLiveHint(gwProbe);
    setControlVal("me-gw-effort", cfg.geminiWebEffortPolicy, "auto");
    setControlVal("me-gw-max-tabs", cfg.geminiWebMaxTabs, 2);
    setControlVal("me-gw-closed-loop", cfg.geminiWebClosedLoopReview, "smart");
    setControlVal("me-gw-auto-approve-mcp", cfg.geminiWebAutoApproveMcp !== false ? "on" : "off", "on");
    setControlVal("me-gw-min-interval", cfg.geminiWebMinSendIntervalSec, 4);
    setControlVal("me-gw-cooldown", cfg.geminiWebCooldownSec, 120);
    setControlVal("me-gw-stall-timeout", cfg.geminiWebStallTimeoutSec, 90);
    setControlVal("me-gw-port", cfg.geminiWebPort, 9222);
    setControlVal("me-gw-profile-dir", cfg.geminiWebProfileDir, "");
    setControlVal("me-gw2-port", cfg.geminiWeb2Port, 9223);
    setControlVal("me-gw2-profile-dir", cfg.geminiWeb2ProfileDir, "");
    setControlVal("me-gw-chrome-path", cfg.geminiWebChromePath, "");

    updateMultiEngineSummaryPill();
    updateMeNewBadge();
    refreshGeminiWebWindowStates();
    const envEl = document.getElementById("me-env-status");
    if (envEl && !envEl.classList.contains("me-saved-flash")) {
      envEl.textContent = environmentText();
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
    if (envEl && force) envEl.textContent = t("eng.fetching");
    _meModelsRequest = (async () => {
      try {
        const res = await bgDispatch("multi_engine.models.list", { force }, { signal: getViewSignal() });
        if (!res.ok || !res.data) {
          if (force && !res.cancelled) toast(res.error?.message || t("eng.fetchFailed"), true);
          return;
        }
        state.meModels = res.data;
        if (state.view === "plugins") populateMultiEngineModelSelects();
        if (state.meExpanded && state.view === "plugins") markNewModelsSeen();
        if (force && res.data.stale) {
          toast(res.data.codexError || res.data.agyError || t("eng.fetchFailed"), true);
        } else if (force) {
          const cCnt = (res.data.codexModels || []).length;
          const aCnt = (res.data.agyModels || []).length;
          _meFlashStatus(t("eng.synced", { codex: codex.shortName, agy: agy.shortName, cCnt, aCnt }));
        }
      } finally {
        _meModelsRequest = null;
        const currentBtn = document.getElementById("btn-me-refresh-models");
        if (currentBtn) currentBtn.disabled = false;
        const currentEnv = document.getElementById("me-env-status");
        if (currentEnv && !currentEnv.classList.contains("me-saved-flash")) {
          currentEnv.textContent = environmentText();
        }
      }
    })();
    return _meModelsRequest;
  }

  async function loadMultiEngineConfig() {
    const res = await bgDispatch("multi_engine.config.get", {}, { signal: getViewSignal() });
    if (!res.ok || !res.data) return;
    const d = res.data;
    state.meConfig = d;
    if (d.env) _meEnv = d.env;
    if (state.view === "plugins") populateMultiEngineModelSelects();
  }

  async function autoSaveMultiEngineConfig() {
    if (!state.meConfig) return;
    const prev = state.meConfig;
    const parseIntSafe = (id, fallback, { min = 0, max = 100000 } = {}) => {
      const raw = document.getElementById(id)?.value;
      if (raw === undefined || raw === null || String(raw).trim() === "") return fallback;
      const n = Number.parseInt(String(raw).trim(), 10);
      if (!Number.isFinite(n) || n < min || n > max) return fallback;
      return n;
    };
    const gwPort = parseIntSafe("me-gw-port", prev.geminiWebPort ?? 9222, { min: 1024, max: 65535 });
    const gwPortEl = document.getElementById("me-gw-port");
    if (gwPortEl && String(gwPortEl.value).trim() !== String(gwPort)) {
      gwPortEl.value = String(gwPort);
    }
    const gw2Port = parseIntSafe("me-gw2-port", prev.geminiWeb2Port ?? 9223, { min: 1024, max: 65535 });
    const gw2PortEl = document.getElementById("me-gw2-port");
    if (gw2PortEl && String(gw2PortEl.value).trim() !== String(gw2Port)) {
      gw2PortEl.value = String(gw2Port);
    }
    const rawSwitchThreshold = parseIntSafe("me-gw-switch-threshold", prev.geminiWebSwitchThresholdPct ?? 15, { min: 10, max: 20 });
    const gwSwitchThreshold = [10, 15, 20].includes(rawSwitchThreshold) ? rawSwitchThreshold : (prev.geminiWebSwitchThresholdPct ?? 15);
    const payload = {
      mode: document.getElementById("me-mode")?.value || "auto",
      codexEnabled: Boolean(document.getElementById("me-codex-enabled")?.checked),
      codexModel: document.getElementById("me-codex-model")?.value || "",
      codexEffortPolicy: document.getElementById("me-codex-effort")?.value || "auto",
      agyEnabled: Boolean(document.getElementById("me-agy-enabled")?.checked),
      agyModel: document.getElementById("me-agy-model")?.value || "",
      agyEffortPolicy: document.getElementById("me-agy-effort")?.value || "auto",
      promptHygiene: Boolean(document.getElementById("me-prompt-hygiene")?.checked),
      injectRepoMap: document.getElementById("me-inject-repo-map") ? Boolean(document.getElementById("me-inject-repo-map").checked) : (prev.injectRepoMap !== false),
      maxAutoRetryRounds: document.getElementById("me-max-retry-rounds")?.value || prev.maxAutoRetryRounds || DEFAULT_COLLAB_ROUNDS,
      geminiWebEnabled: document.getElementById("me-gw-enabled") ? Boolean(document.getElementById("me-gw-enabled").checked) : (prev.geminiWebEnabled !== false),
      geminiWeb2Enabled: document.getElementById("me-gw2-enabled") ? Boolean(document.getElementById("me-gw2-enabled").checked) : (prev.geminiWeb2Enabled === true),
      copilotWebEnabled: document.getElementById("me-cw-enabled") ? Boolean(document.getElementById("me-cw-enabled").checked) : (prev.copilotWebEnabled !== false),
      geminiWebSwitchThresholdPct: gwSwitchThreshold,
      geminiWebModelPolicy: document.getElementById("me-gw-model")?.value || prev.geminiWebModelPolicy || "auto",
      geminiWebEffortPolicy: document.getElementById("me-gw-effort")?.value || prev.geminiWebEffortPolicy || "auto",
      geminiWebWindowMode: document.getElementById("me-gw-window-mode")?.value || prev.geminiWebWindowMode || "minimized",
      geminiWebIdleReloadMin: parseIntSafe("me-gw-idle-reload", prev.geminiWebIdleReloadMin ?? 60, { min: 0, max: 10080 }),
      geminiWebReuseChatLimit: document.getElementById("me-gw-reuse-limit")?.value || prev.geminiWebReuseChatLimit || "1",
      geminiWebMaxTabs: parseIntSafe("me-gw-max-tabs", prev.geminiWebMaxTabs ?? 2, { min: 1, max: 4 }),
      geminiWebClosedLoopReview: document.getElementById("me-gw-closed-loop")
        ? document.getElementById("me-gw-closed-loop").value
        : (prev.geminiWebClosedLoopReview ?? "smart"),
      geminiWebAutoApproveMcp: document.getElementById("me-gw-auto-approve-mcp") ? document.getElementById("me-gw-auto-approve-mcp").value !== "off" : (prev.geminiWebAutoApproveMcp !== false),
      geminiWebMinSendIntervalSec: parseIntSafe("me-gw-min-interval", prev.geminiWebMinSendIntervalSec ?? 4, { min: 3, max: 60 }),
      geminiWebCooldownSec: parseIntSafe("me-gw-cooldown", prev.geminiWebCooldownSec ?? 120, { min: 30, max: 600 }),
      geminiWebStallTimeoutSec: parseIntSafe("me-gw-stall-timeout", prev.geminiWebStallTimeoutSec ?? 90, { min: 30, max: 600 }),
      geminiWebPort: gwPort,
      geminiWebProfileDir: document.getElementById("me-gw-profile-dir") ? document.getElementById("me-gw-profile-dir").value.trim() : (prev.geminiWebProfileDir ?? ""),
      geminiWeb2Port: gw2Port,
      geminiWeb2ProfileDir: document.getElementById("me-gw2-profile-dir") ? document.getElementById("me-gw2-profile-dir").value.trim() : (prev.geminiWeb2ProfileDir ?? ""),
      geminiWebChromePath: document.getElementById("me-gw-chrome-path") ? document.getElementById("me-gw-chrome-path").value.trim() : (prev.geminiWebChromePath ?? ""),
    };
    state.meConfig = { ...prev, ...payload };
    updateMultiEngineSummaryPill();
    const res = await dispatch("multi_engine.config.save", { config: payload });
    if (!res.ok) {
      toast(res.error?.message || t("eng.saveFailed"), true);
      return;
    }
    if (res.data) state.meConfig = res.data;
    _meFlashStatus(t("eng.saved"));
  }

  function renderGeminiWebWindowState(engine, info) {
    const is2 = engine === "gemini_web_2";
    const pill = document.getElementById(is2 ? "me-gw2-state-pill" : "me-gw-state-pill");
    const showBtn = document.getElementById(is2 ? "btn-me-gw2-show" : "btn-me-gw-show");
    const secBtn = document.getElementById(is2 ? "btn-me-gw2-secondary" : "btn-me-gw-secondary");
    const rawState = String(info?.windowState || "closed");
    const port = info?.port || (is2 ? (state.meConfig?.geminiWeb2Port || 9223) : (state.meConfig?.geminiWebPort || 9222));
    const bs = (info && typeof info.browserState === "object" && info.browserState) ? info.browserState : {};
    if (!state.meGwWindowStates) state.meGwWindowStates = {};
    state.meGwWindowStates[engine] = { ...(state.meGwWindowStates[engine] || {}), ...(info || {}), windowState: rawState, port };

    const metaMap = {
      closed: { cls: "state-closed", labelKey: "eng.gw.stateClosed", tipKey: "eng.gw.stateClosedTip" },
      minimized: { cls: "state-minimized", labelKey: "eng.gw.stateMinimized", tipKey: "eng.gw.stateMinimizedTip" },
      current_desktop: { cls: "state-current", labelKey: "eng.gw.stateCurrent", tipKey: "eng.gw.stateCurrentTip" },
      other_desktop: { cls: "state-secondary", labelKey: "eng.gw.stateSecondary", tipKey: "eng.gw.stateSecondaryTip" },
    };
    const meta = metaMap[rawState] || metaMap.closed;
    const extraParts = [];
    if (bs.visibility) extraParts.push(`visibility: ${bs.visibility}`);
    if (bs.viewport) extraParts.push(bs.viewport);
    if (bs.modelApplied) extraParts.push(bs.modelApplied);
    if (bs.tabResetReason) extraParts.push(bs.tabResetReason);
    const tipBase = t(meta.tipKey, { port });
    const fullTip = extraParts.length ? `${tipBase}\n${extraParts.join(" · ")}` : tipBase;

    if (pill) {
      pill.className = `pill me-gw-state-pill ${meta.cls}`;
      pill.setAttribute("data-gb-tip", fullTip);
      const txt = pill.querySelector(".me-gw-state-text");
      if (txt) txt.textContent = t(meta.labelKey);
    }
    if (showBtn && !showBtn.dataset.busy) {
      const isClosed = rawState === "closed";
      showBtn.textContent = t(isClosed ? "eng.gw.openWindow" : "eng.gw.showWindow");
      showBtn.title = t(isClosed ? "eng.gw.openWindowTip" : (is2 ? "eng.gw.showWindow2Tip" : "eng.gw.showWindowTip"));
      showBtn.setAttribute("data-gb-tip", showBtn.title);
    }
    if (secBtn && !secBtn.dataset.busy) {
      if (rawState === "other_desktop") {
        secBtn.textContent = t("eng.gw.secondaryDone");
        secBtn.disabled = true;
        secBtn.title = t("eng.gw.secondaryDoneTip");
      } else if (rawState === "closed") {
        secBtn.textContent = t("eng.gw.secondaryStart");
        secBtn.disabled = false;
        secBtn.title = t("eng.gw.secondaryStartTip");
      } else {
        secBtn.textContent = t("eng.gw.secondaryMove");
        secBtn.disabled = false;
        secBtn.title = t("eng.gw.secondaryMoveTip");
      }
      secBtn.setAttribute("data-gb-tip", secBtn.title);
    }
  }

  async function refreshGeminiWebWindowStates() {
    try {
      const res = await dispatch("multi_engine.gemini_web.window_states");
      const states = res?.ok && res?.data?.states ? res.data.states : null;
      if (!states) return;
      if (states.gemini_web) renderGeminiWebWindowState("gemini_web", states.gemini_web);
      if (states.gemini_web_2) renderGeminiWebWindowState("gemini_web_2", states.gemini_web_2);
    } catch {
      // Ignore transient status probe errors.
    }
  }

  async function runGeminiWebAction(op, btnEl, { busyKey, okKey, failKey, labelKey }, params = {}) {
    const targetEngine = params.engine || "gemini_web";
    let nextWindowState = "";
    if (btnEl) {
      btnEl.dataset.busy = "1";
      btnEl.disabled = true;
      btnEl.textContent = t(busyKey);
    }
    try {
      const res = await dispatch(op, params);
      const data = (res.ok && res.data) ? res.data : { ok: false, message: res.error?.message || t(failKey) };
      toast(data.message || (data.ok ? t(okKey) : t(failKey)), !data.ok);
      if (data.windowState) nextWindowState = data.windowState;
      if (data.windowMode) {
        if (state.meConfig) state.meConfig.geminiWebWindowMode = data.windowMode;
        const wmEl = document.getElementById("me-gw-window-mode");
        if (wmEl) wmEl.value = data.windowMode;
      }
    } finally {
      if (btnEl) {
        delete btnEl.dataset.busy;
        btnEl.disabled = false;
        if (labelKey) btnEl.textContent = t(labelKey);
      }
      renderGeminiWebWindowState(targetEngine, {
        ...(state.meGwWindowStates?.[targetEngine] || {}),
        ...(nextWindowState ? { windowState: nextWindowState } : {}),
      });
      refreshGeminiWebWindowStates();
    }
  }

  async function probeGeminiWebModes(btnEl) {
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = t("eng.gw.refreshingModes");
    }
    try {
      const gw1On = document.getElementById("me-gw-enabled")?.checked !== false;
      const gw2On = document.getElementById("me-gw2-enabled")?.checked === true;
      const probeParams = (!gw1On && gw2On) ? { engine: "gemini_web_2" } : {};
      const res = await dispatch("multi_engine.gemini_web.probe_modes", probeParams);
      const data = (res.ok && res.data) ? res.data : { ok: false, message: res.error?.message || t("eng.gw.refreshModesFailed") };
      if (data.ok !== false) {
        applyGeminiWebProbe(data);
        toast(data.message || t("eng.gw.refreshModesOk"), false);
      } else {
        toast(data.message || t("eng.gw.refreshModesFailed"), true);
      }
    } finally {
      if (btnEl) {
        btnEl.disabled = false;
        btnEl.textContent = t("eng.gw.refreshModes");
      }
    }
  }

  async function runMultiEngineTest(engine, btnEl) {
    const box = document.getElementById("me-test-result");
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = t("eng.testing");
    }
    if (box) {
      box.className = "me-test-result";
      box.textContent = t("eng.testingService", { engine: ENGINE_META[engine]?.shortName || engine });
    }
    try {
      const res = await dispatch("multi_engine.engine.test", { engine });
      const data = (res.ok && res.data) ? res.data : { ok: false, message: res.error?.message || t("eng.testFailed") };
      if (engine === "gemini_web" || engine === "gemini_web_2") {
        applyGeminiWebProbe(data);
        if (data.windowState) renderGeminiWebWindowState(engine, data);
      }
      if (box) {
        box.className = `me-test-result ${data.ok ? "ok" : "err"}`;
        const pathHint = data.binary ? ` · ${data.binary}` : "";
        box.textContent = `${data.ok ? "✓" : "✗"} ${data.message || ""}${pathHint}`;
      }
      toast(data.message || (data.ok ? t("eng.connected") : t("common.connectionFailed")), !data.ok);
    } finally {
      if (btnEl) {
        btnEl.disabled = false;
        btnEl.textContent = t("common.test");
      }
    }
  }

  function buildGeminiCollabGuidePrompt() {
    const rawLimit = document.getElementById("me-max-retry-rounds")?.value || state.meConfig?.maxAutoRetryRounds || DEFAULT_COLLAB_ROUNDS;
    const round = COLLAB_ROUND_OPTIONS.find(({ value }) => value === rawLimit)
      || COLLAB_ROUND_OPTIONS.find(({ value }) => value === DEFAULT_COLLAB_ROUNDS);
    const limitLabel = state.lang === "en" ? round.promptEn : round.promptZh;
    return [
      t("eng.guideIntro", { shortName: APP_SHORT_NAME, appName: APP_NAME }),
      t("eng.guideCore"),
      t("eng.guideEfficiency", { engines: engineNames }),
      t("eng.guideReview"),
      t("eng.guideVerification"),
      t("eng.guideRoundLimit", { limit: limitLabel }),
      t("eng.guideRoundtable", { codex: codex.shortName, agy: agy.shortName }),
      t("eng.guideSplitting"),
      t("eng.guideEngineDivision", { codex: codex.shortName, agy: agy.shortName }),
    ].join("\n");
  }

  async function copyGeminiCollabGuide(btnEl) {
    if (!state.meConfig) {
      try {
        await loadMultiEngineConfig();
      } catch {
        // Fallback to default round limit if config probe fails.
      }
    }
    const text = buildGeminiCollabGuidePrompt();
    try {
      const api = window.pywebview?.api;
      if (api?.copy_text) {
        const res = await api.copy_text(text);
        if (!res?.ok) throw new Error(res?.error || t("common.copyFailed"));
      } else {
        await navigator.clipboard.writeText(text);
      }
      _meFlashStatus(t("eng.guideCopied"));
      toast(t("eng.guideCopiedHint"));
      if (btnEl) {
        const old = btnEl.textContent;
        btnEl.textContent = t("common.copied");
        setTimeout(() => { btnEl.textContent = old; }, 1600);
      }
    } catch (err) {
      toast(err?.message || t("eng.guideCopyFailed"), true);
    }
  }

  function renderMultiEngineDrawerHtml() {
    return `<div class="me-drawer" id="me-drawer">
              <div class="me-drawer-head">
                <span class="muted small">${esc(t("eng.autosaveHint"))}</span>
                <div class="me-drawer-head-right">
                  <span class="muted small" id="me-env-status">${esc(environmentText())}</span>
                  <button type="button" class="btn btn-ghost btn-xs me-refresh-btn" id="btn-me-refresh-models" title="${esc(t("eng.refreshModels", { engines: engineNames }))}" ${_meModelsRequest ? "disabled" : ""}>↻</button>
                  <span class="me-new-badge hidden" id="me-new-model-badge">${esc(t("eng.newBadge"))}</span>
                </div>
              </div>
              <div class="me-mode-row">
                <span class="me-row-label">${esc(t("eng.mode"))}</span>
                <select class="input input-sm" id="me-mode">
                  <option value="auto">${esc(t("eng.modeAuto"))}</option>
                  <option value="off">${esc(t("eng.modeOff"))}</option>
                </select>
              </div>
              <div class="me-mode-row">
                <span class="me-row-label" data-gb-tip="${esc(t("eng.roundLimitTip"))}">${esc(t("eng.roundLimit"))}</span>
                <select class="input input-sm" id="me-max-retry-rounds">
                  ${COLLAB_ROUND_OPTIONS.map(({ value, zh, en }) =>
                    `<option value="${value}"${value === DEFAULT_COLLAB_ROUNDS ? " selected" : ""}>${esc(state.lang === "en" ? en : zh)}</option>`
                  ).join("")}
                </select>
              </div>
              <div class="me-engine-grid" id="me-row-codex">
                <label class="me-engine-toggle" title="${esc(t("eng.toggleEngine", { engine: codex.shortName }))}">
                  <span class="toggle-switch toggle-switch-sm">
                    <input type="checkbox" id="me-codex-enabled" checked />
                    <span class="toggle-slider"></span>
                  </span>
                  <span class="me-engine-name">${esc(codex.shortName)}</span>
                </label>
                <select class="input input-sm" id="me-codex-model" title="${esc(t("eng.modelList", { engine: codex.shortName, cli: codex.cli }))}">
                  <option value="">${esc(t("eng.cliDefault"))}</option>
                </select>
                <select class="input input-sm" id="me-codex-effort" data-gb-tip="${esc(t("eng.codexEffortTip", { engine: codex.shortName }))}">
                  <option value="auto">${esc(t("eng.effort.auto"))}</option>
                </select>
                <button type="button" class="btn btn-secondary btn-xs me-test-btn" data-me-test="codex" title="${esc(t("eng.testTip", { engine: codex.shortName }))}">${esc(t("common.test"))}</button>
              </div>
              <div class="me-engine-grid" id="me-row-agy">
                <label class="me-engine-toggle" title="${esc(t("eng.toggleEngine", { engine: agy.shortName }))}">
                  <span class="toggle-switch toggle-switch-sm">
                    <input type="checkbox" id="me-agy-enabled" checked />
                    <span class="toggle-slider"></span>
                  </span>
                  <span class="me-engine-name">${esc(agy.shortName)}</span>
                </label>
                <select class="input input-sm" id="me-agy-model" title="${esc(t("eng.modelList", { engine: agy.shortName, cli: agy.cli + " models" }))}">
                  <option value="">${esc(t("eng.cliDefault"))}</option>
                </select>
                <select class="input input-sm" id="me-agy-effort" data-gb-tip="${esc(t("eng.agyEffortTip", { engine: agy.shortName }))}">
                  <option value="auto">${esc(t("eng.auto"))}</option>
                </select>
                <button type="button" class="btn btn-secondary btn-xs me-test-btn" data-me-test="agy" title="${esc(t("eng.testTip", { engine: agy.shortName }))}">${esc(t("common.test"))}</button>
              </div>
              <div class="me-gw-card" id="me-row-gemini-web">
                <div class="me-gw-head">
                  <div class="me-gw-title-group">
                    <label class="me-engine-toggle" title="${esc(t("eng.toggleEngine", { engine: geminiWeb.shortName }))}">
                      <span class="toggle-switch toggle-switch-sm">
                        <input type="checkbox" id="me-gw-enabled" checked />
                        <span class="toggle-slider"></span>
                      </span>
                      <span class="me-engine-name">${esc(geminiWeb.shortName)}</span>
                    </label>
                    <span class="pill me-gw-readonly-pill" data-gb-tip="${esc(t("eng.gw.readonlyTip"))}" style="color:${geminiWeb.color};background:${geminiWeb.background}">${esc(t("eng.gw.readonly"))}</span>
                    <span class="pill me-gw-state-pill state-closed" id="me-gw-state-pill" data-gb-tip="${esc(t("eng.gw.stateClosedTip", { port: 9222 }))}"><span class="me-gw-state-dot"></span><span class="me-gw-state-text">${esc(t("eng.gw.stateClosed"))}</span></span>
                  </div>
                  <div class="me-gw-actions">
                    <button type="button" class="btn btn-secondary btn-xs me-test-btn" data-me-test="gemini_web" title="${esc(t("eng.gw.testTip"))}">${esc(t("common.test"))}</button>
                    <button type="button" class="btn btn-secondary btn-xs" id="btn-me-gw-probe" title="${esc(t("eng.gw.refreshModesTip"))}">${esc(t("eng.gw.refreshModes"))}</button>
                    <button type="button" class="btn btn-secondary btn-xs" id="btn-me-gw-show" data-gb-tip="${esc(t("eng.gw.openWindowTip"))}" title="${esc(t("eng.gw.openWindowTip"))}">${esc(t("eng.gw.openWindow"))}</button>
                    <button type="button" class="btn btn-secondary btn-xs" id="btn-me-gw-secondary" data-gb-tip="${esc(t("eng.gw.secondaryStartTip"))}" title="${esc(t("eng.gw.secondaryStartTip"))}">${esc(t("eng.gw.secondaryStart"))}</button>
                    <button type="button" class="btn btn-secondary btn-xs" id="btn-me-gw-restart" title="${esc(t("eng.gw.restartChromeTip"))}">${esc(t("eng.gw.restartChrome"))}</button>
                  </div>
                </div>
                <div class="me-gw-head" style="margin-top:6px;padding-top:6px;border-top:1px dashed var(--border);">
                  <div class="me-gw-title-group">
                    <label class="me-engine-toggle" title="${esc(t("eng.toggleEngine", { engine: geminiWeb2.shortName }))}">
                      <span class="toggle-switch toggle-switch-sm">
                        <input type="checkbox" id="me-gw2-enabled" />
                        <span class="toggle-slider"></span>
                      </span>
                      <span class="me-engine-name">${esc(geminiWeb2.shortName)}</span>
                    </label>
                    <span class="pill pill-muted" data-gb-tip="${esc(t("eng.gw.clone2Tip"))}">${esc(t("eng.gw.clone2Badge"))}</span>
                    <span class="pill me-gw-state-pill state-closed" id="me-gw2-state-pill" data-gb-tip="${esc(t("eng.gw.stateClosedTip", { port: 9223 }))}"><span class="me-gw-state-dot"></span><span class="me-gw-state-text">${esc(t("eng.gw.stateClosed"))}</span></span>
                  </div>
                  <div class="me-gw-actions">
                    <button type="button" class="btn btn-secondary btn-xs me-test-btn" data-me-test="gemini_web_2" title="${esc(t("eng.gw.test2Tip"))}">${esc(t("common.test"))}</button>
                    <button type="button" class="btn btn-secondary btn-xs" id="btn-me-gw2-show" data-gb-tip="${esc(t("eng.gw.openWindowTip"))}" title="${esc(t("eng.gw.openWindowTip"))}">${esc(t("eng.gw.openWindow"))}</button>
                    <button type="button" class="btn btn-secondary btn-xs" id="btn-me-gw2-secondary" data-gb-tip="${esc(t("eng.gw.secondaryStartTip"))}" title="${esc(t("eng.gw.secondaryStartTip"))}">${esc(t("eng.gw.secondaryStart"))}</button>
                    <button type="button" class="btn btn-secondary btn-xs" id="btn-me-gw2-restart" title="${esc(t("eng.gw.restartChrome2Tip"))}">${esc(t("eng.gw.restartChrome"))}</button>
                  </div>
                </div>
                <div class="me-gw-live-hint hidden" id="me-gw-live-hint"></div>
                <div class="me-gw-grid">
                  <label class="me-gw-field" data-gb-tip="${esc(t("eng.gw.windowModeTip"))}">
                    <span>${esc(t("eng.gw.windowMode"))}</span>
                    <select class="input input-sm" id="me-gw-window-mode">
                      <option value="minimized" selected>${esc(t("eng.gw.windowModeMinimized"))}</option>
                      <option value="foreground">${esc(t("eng.gw.windowModeForeground"))}</option>
                      <option value="secondary_desktop">${esc(t("eng.gw.windowModeSecondary"))}</option>
                    </select>
                  </label>
                  <label class="me-gw-field" data-gb-tip="${esc(t("eng.gw.idleReloadTip"))}">
                    <span>${esc(t("eng.gw.idleReload"))}</span>
                    <select class="input input-sm" id="me-gw-idle-reload">
                      <option value="20">${esc(t("eng.gw.idle20"))}</option>
                      <option value="60" selected>${esc(t("eng.gw.idle60"))}</option>
                      <option value="180">${esc(t("eng.gw.idle180"))}</option>
                      <option value="0">${esc(t("eng.gw.idle0"))}</option>
                    </select>
                  </label>
                  <label class="me-gw-field" data-gb-tip="${esc(t("eng.gw.reuseLimitTip"))}">
                    <span>${esc(t("eng.gw.reuseLimit"))}</span>
                    <select class="input input-sm" id="me-gw-reuse-limit">
                      <option value="1" selected>${esc(t("eng.gw.reuse1"))}</option>
                      <option value="5">${esc(t("eng.gw.reuse5"))}</option>
                      <option value="20">${esc(t("eng.gw.reuse20"))}</option>
                      <option value="auto">${esc(t("eng.gw.reuseAuto"))}</option>
                    </select>
                  </label>
                  <label class="me-gw-field" data-gb-tip="${esc(t("eng.gw.modelTip"))}">
                    <span>${esc(t("eng.gw.model"))}</span>
                    <select class="input input-sm" id="me-gw-model">
                      <option value="auto" selected>${esc(t("eng.gw.modelAuto"))}</option>
                      <option value="web_auto">${esc(t("eng.gw.modelWebAuto"))}</option>
                    </select>
                  </label>
                  <label class="me-gw-field" data-gb-tip="${esc(t("eng.gw.effortTip"))}">
                    <span>${esc(t("eng.gw.effort"))}</span>
                    <select class="input input-sm" id="me-gw-effort">
                      <option value="auto" selected>${esc(t("eng.gw.effortAuto"))}</option>
                      <option value="low">${esc(t("eng.gw.effortLow"))}</option>
                      <option value="medium">${esc(t("eng.gw.effortMedium"))}</option>
                      <option value="high">${esc(t("eng.gw.effortHigh"))}</option>
                    </select>
                  </label>
                  <label class="me-gw-field" data-gb-tip="${esc(t("eng.gw.maxTabsTip"))}">
                    <span>${esc(t("eng.gw.maxTabs"))}</span>
                    <select class="input input-sm" id="me-gw-max-tabs">
                      <option value="1">1</option>
                      <option value="2" selected>${esc(t("eng.gw.maxTabs2"))}</option>
                      <option value="3">3</option>
                      <option value="4">4</option>
                    </select>
                  </label>
                  <label class="me-gw-field" data-gb-tip="${esc(t("eng.gw.closedLoopReviewTip"))}">
                    <span>${esc(t("eng.gw.closedLoopReview"))}</span>
                    <select class="input input-sm" id="me-gw-closed-loop">
                      <option value="smart" selected>${esc(t("eng.gw.closedLoopSmart"))}</option>
                      <option value="all">${esc(t("eng.gw.closedLoopAll"))}</option>
                      <option value="off">${esc(t("eng.gw.closedLoopOff"))}</option>
                    </select>
                  </label>
                  <label class="me-gw-field" data-gb-tip="${esc(t("eng.gw.autoApproveMcpTip"))}">
                    <span>${esc(t("eng.gw.autoApproveMcp"))}</span>
                    <select class="input input-sm" id="me-gw-auto-approve-mcp">
                      <option value="on" selected>${esc(t("eng.gw.autoApproveOn"))}</option>
                      <option value="off">${esc(t("eng.gw.autoApproveOff"))}</option>
                    </select>
                  </label>
                  <label class="me-gw-field" data-gb-tip="${esc(t("eng.gw.switchThresholdTip"))}">
                    <span>${esc(t("eng.gw.switchThreshold"))}</span>
                    <select class="input input-sm" id="me-gw-switch-threshold">
                      <option value="10">10%</option>
                      <option value="15" selected>${esc(t("eng.gw.switchThreshold15"))}</option>
                      <option value="20">20%</option>
                    </select>
                  </label>
                </div>
                <details class="me-gw-advanced">
                  <summary><span class="gb-chevron-wrap" aria-hidden="true">${chevronSvg}</span><span>${esc(t("eng.gw.advanced"))}</span></summary>
                  <div class="me-gw-grid me-gw-advanced-grid">
                    <label class="me-gw-field" data-gb-tip="${esc(t("eng.gw.minIntervalTip"))}">
                      <span>${esc(t("eng.gw.minInterval"))}</span>
                      <select class="input input-sm" id="me-gw-min-interval">
                        <option value="3">3s</option>
                        <option value="4" selected>${esc(t("eng.gw.interval4"))}</option>
                        <option value="6">6s</option>
                        <option value="10">10s</option>
                      </select>
                    </label>
                    <label class="me-gw-field" data-gb-tip="${esc(t("eng.gw.cooldownTip"))}">
                      <span>${esc(t("eng.gw.cooldown"))}</span>
                      <select class="input input-sm" id="me-gw-cooldown">
                        <option value="60">60s</option>
                        <option value="120" selected>${esc(t("eng.gw.cooldown120"))}</option>
                        <option value="300">300s</option>
                      </select>
                    </label>
                    <label class="me-gw-field" data-gb-tip="${esc(t("eng.gw.stallTimeoutTip"))}">
                      <span>${esc(t("eng.gw.stallTimeout"))}</span>
                      <select class="input input-sm" id="me-gw-stall-timeout">
                        <option value="60">60s</option>
                        <option value="90" selected>${esc(t("eng.gw.stall90"))}</option>
                        <option value="150">150s</option>
                        <option value="300">300s</option>
                      </select>
                    </label>
                    <label class="me-gw-field" data-gb-tip="${esc(t("eng.gw.portTip"))}">
                      <span>${esc(t("eng.gw.port"))}</span>
                      <input type="number" class="input input-sm" id="me-gw-port" min="1024" max="65535" value="9222" />
                    </label>
                    <label class="me-gw-field" data-gb-tip="${esc(t("eng.gw.port2Tip"))}">
                      <span>${esc(t("eng.gw.port2"))}</span>
                      <input type="number" class="input input-sm" id="me-gw2-port" min="1024" max="65535" value="9223" />
                    </label>
                    <label class="me-gw-field me-gw-field-wide" data-gb-tip="${esc(t("eng.gw.profileDirTip"))}">
                      <span>${esc(t("eng.gw.profileDir"))}</span>
                      <input type="text" class="input input-sm" id="me-gw-profile-dir" placeholder="${esc(t("eng.gw.profileDirPlaceholder"))}" />
                    </label>
                    <label class="me-gw-field me-gw-field-wide" data-gb-tip="${esc(t("eng.gw.profileDir2Tip"))}">
                      <span>${esc(t("eng.gw.profileDir2"))}</span>
                      <input type="text" class="input input-sm" id="me-gw2-profile-dir" placeholder="${esc(t("eng.gw.profileDir2Placeholder"))}" />
                    </label>
                    <label class="me-gw-field me-gw-field-wide" data-gb-tip="${esc(t("eng.gw.chromePathTip"))}">
                      <span>${esc(t("eng.gw.chromePath"))}</span>
                      <input type="text" class="input input-sm" id="me-gw-chrome-path" placeholder="${esc(t("eng.gw.chromePathPlaceholder"))}" />
                    </label>
                  </div>
                </details>
              </div>
              <div class="me-engine-row" id="me-row-copilot-web">
                <div class="me-engine-head" data-gb-tip="${esc(t("eng.cw.tip"))}">
                  <div class="me-engine-title-group">
                    <label class="me-engine-toggle" title="${esc(t("eng.toggleEngine", { engine: copilotWeb.shortName }))}">
                      <input type="checkbox" id="me-cw-enabled" ${state.meConfig?.copilotWebEnabled !== false ? "checked" : ""} />
                      <span class="me-engine-name">${esc(copilotWeb.shortName)}</span>
                    </label>
                    <span class="pill me-gw-readonly-pill" data-gb-tip="${esc(t("eng.cw.tip"))}" style="color:${copilotWeb.color};background:${copilotWeb.background}">${esc(t("eng.gw.readonly"))}</span>
                  </div>
                  <div class="me-gw-actions">
                    <button type="button" class="btn btn-secondary btn-xs me-test-btn" data-me-test="copilot_web" title="${esc(t("eng.testTip", { engine: copilotWeb.shortName }))}">${esc(t("common.test"))}</button>
                  </div>
                </div>
              </div>
              <div class="tp-sub-row">
                <div class="tp-sub-main" data-gb-tip="${esc(t("eng.hygieneTip"))}">
                  <div class="tp-sub-title">
                    <span>${esc(t("eng.hygiene"))}</span>
                    <span class="pill pill-muted">${esc(t("eng.saveEngineQuota", { engines: engineNames }))}</span>
                  </div>
                </div>
                <label class="toggle-switch toggle-switch-sm" title="${esc(t("eng.toggleHygiene"))}">
                  <input type="checkbox" id="me-prompt-hygiene" ${state.meConfig?.promptHygiene ? "checked" : ""} />
                  <span class="toggle-slider"></span>
                </label>
              </div>
              <div class="tp-sub-row">
                <div class="tp-sub-main" data-gb-tip="${esc(t("eng.repoMapTip"))}">
                  <div class="tp-sub-title">
                    <span>${esc(t("eng.repoMap"))}</span>
                    <span class="pill pill-muted">${esc(t("eng.saveEngineQuota", { engines: engineNames }))}</span>
                  </div>
                </div>
                <label class="toggle-switch toggle-switch-sm" title="${esc(t("eng.toggleRepoMap"))}">
                  <input type="checkbox" id="me-inject-repo-map" ${state.meConfig?.injectRepoMap !== false ? "checked" : ""} />
                  <span class="toggle-slider"></span>
                </label>
              </div>
              <div class="me-cli-note">
                <div class="me-cli-note-body">
                  <div class="me-cli-note-title">${esc(t("eng.cliNoteTitle"))}</div>
                  <div>${esc(t("eng.cliNoteBody"))}</div>
                </div>
                <button type="button" class="btn btn-ghost btn-xs" data-goto-cli-settings="1">${esc(t("eng.cliNoteAction"))}</button>
              </div>
              <div class="me-test-result hidden" id="me-test-result"></div>
            </div>`;
  }

  function renderMultiEngineCard(pl, isOn, renderPermCapsule) {
    const exp = Boolean(state.meExpanded);
    const label = exp ? t("eng.collapse") : t("eng.expand");
    const descTip = pl.description || pl.permissionKey || "";
    return `
    <div class="me-builtin-card${exp ? " is-expanded" : ""}" id="multi-engine-card">
      <div class="row-item plugin-row ${isOn ? "" : "is-disabled"}" data-me-toggle-expand="1" ${descTip ? `data-gb-tip="${esc(descTip)}"` : ""} style="cursor:pointer;">
        <div class="row-main">
          <div class="row-title">
            <button type="button" class="me-expand-btn" aria-controls="me-drawer-slot" aria-expanded="${exp}" aria-label="${esc(label)}" data-gb-tip="${esc(label)}">${chevronSvg}</button>
            <span>${esc(pl.name || PLUGIN_LABELS.multiEngineName[state.lang === "en" ? "en" : "zh"])}</span>
            <span class="pill ${isOn ? "ok" : ""}">${esc(isOn ? t("plugins.loaded") : t("plugins.closed"))}</span>
            ${renderPermCapsule(pl)}
            <span class="pill" id="me-summary-pill">${esc(t("eng.summaryAuto", { engines: [codex.shortName, agy.shortName, geminiWeb.shortName].join(" + ") }))}</span>
          </div>
        </div>
        <div class="row-actions">
          <label class="toggle-switch" title="${esc(isOn ? t("plugins.turnOffCapability") : t("plugins.turnOnCapability"))}">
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
      if (AUTO_SAVE_IDS.has(id)) {
        autoSaveMultiEngineConfig();
      }
    });
  }

  async function handleClick(e, next) {
    const meRefreshBtn = e.target.closest("#btn-me-refresh-models");
    if (meRefreshBtn) {
      e.preventDefault();
      e.stopPropagation();
      loadMultiEngineModels(true);
      return;
    }

    const meGwProbeBtn = e.target.closest("#btn-me-gw-probe");
    if (meGwProbeBtn) {
      e.preventDefault();
      e.stopPropagation();
      probeGeminiWebModes(meGwProbeBtn);
      return;
    }

    const meGwShowBtn = e.target.closest("#btn-me-gw-show");
    if (meGwShowBtn) {
      e.preventDefault();
      e.stopPropagation();
      const closed = (state.meGwWindowStates?.gemini_web?.windowState || "closed") === "closed";
      runGeminiWebAction("multi_engine.gemini_web.show_window", meGwShowBtn, {
        busyKey: closed ? "eng.gw.openingWindow" : "eng.gw.showingWindow",
        okKey: "eng.gw.showWindowOk",
        failKey: "eng.gw.showWindowFailed",
        labelKey: closed ? "eng.gw.openWindow" : "eng.gw.showWindow",
      });
      return;
    }

    const meGwSecBtn = e.target.closest("#btn-me-gw-secondary");
    if (meGwSecBtn) {
      e.preventDefault();
      e.stopPropagation();
      runGeminiWebAction("multi_engine.gemini_web.move_secondary_desktop", meGwSecBtn, {
        busyKey: "eng.gw.secondaryBusy",
        okKey: "eng.gw.secondaryOk",
        failKey: "eng.gw.secondaryFailed",
      });
      return;
    }

    const meGwRestartBtn = e.target.closest("#btn-me-gw-restart");
    if (meGwRestartBtn) {
      e.preventDefault();
      e.stopPropagation();
      runGeminiWebAction("multi_engine.gemini_web.restart_chrome", meGwRestartBtn, {
        busyKey: "eng.gw.restartingChrome",
        okKey: "eng.gw.restartChromeOk",
        failKey: "eng.gw.restartChromeFailed",
        labelKey: "eng.gw.restartChrome",
      });
      return;
    }

    const meGw2ShowBtn = e.target.closest("#btn-me-gw2-show");
    if (meGw2ShowBtn) {
      e.preventDefault();
      e.stopPropagation();
      const closed = (state.meGwWindowStates?.gemini_web_2?.windowState || "closed") === "closed";
      runGeminiWebAction("multi_engine.gemini_web.show_window", meGw2ShowBtn, {
        busyKey: closed ? "eng.gw.openingWindow" : "eng.gw.showingWindow",
        okKey: "eng.gw.showWindowOk",
        failKey: "eng.gw.showWindowFailed",
        labelKey: closed ? "eng.gw.openWindow" : "eng.gw.showWindow",
      }, { engine: "gemini_web_2" });
      return;
    }

    const meGw2SecBtn = e.target.closest("#btn-me-gw2-secondary");
    if (meGw2SecBtn) {
      e.preventDefault();
      e.stopPropagation();
      runGeminiWebAction("multi_engine.gemini_web.move_secondary_desktop", meGw2SecBtn, {
        busyKey: "eng.gw.secondaryBusy",
        okKey: "eng.gw.secondaryOk",
        failKey: "eng.gw.secondaryFailed",
      }, { engine: "gemini_web_2" });
      return;
    }

    const meGw2RestartBtn = e.target.closest("#btn-me-gw2-restart");
    if (meGw2RestartBtn) {
      e.preventDefault();
      e.stopPropagation();
      runGeminiWebAction("multi_engine.gemini_web.restart_chrome", meGw2RestartBtn, {
        busyKey: "eng.gw.restartingChrome",
        okKey: "eng.gw.restartChromeOk",
        failKey: "eng.gw.restartChromeFailed",
        labelKey: "eng.gw.restartChrome",
      }, { engine: "gemini_web_2" });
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
      const label = expanded ? t("eng.collapse") : t("eng.expand");
      state.meExpanded = expanded;
      card.classList.toggle("is-expanded", expanded);
      slot.inert = !expanded;
      btn.setAttribute("aria-expanded", String(expanded));
      btn.setAttribute("aria-label", label);
      btn.setAttribute("data-gb-tip", label);
      if (expanded) {
        // Give the disclosure a frame before asking the desktop bridge for models.
        requestAnimationFrame(() => requestAnimationFrame(() => {
          if (state.view !== "plugins" || !state.meExpanded) return;
          refreshGeminiWebWindowStates();
          if (state.meModels) markNewModelsSeen();
          else loadMultiEngineModels();
        }));
      }
      return;
    }

    return next(e);
  }

  return { bindEvents, handleClick, copyGeminiCollabGuide, loadMultiEngineConfig, loadMultiEngineModels, populateMultiEngineModelSelects, renderMultiEngineCard };
}
