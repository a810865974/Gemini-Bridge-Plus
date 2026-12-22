const { APP_NAME, APP_SHORT_NAME, ENGINE_META, COLLAB_ROUND_OPTIONS, DEFAULT_COLLAB_ROUNDS, PLUGIN_LABELS } = window.gbLabels;
const { codex, agy, gemini_web: geminiWeb, gemini_web_2: geminiWeb2, copilot_web: copilotWeb } = ENGINE_META;
const engineNames = [codex.shortName, agy.shortName].join(" / ");
const AUTO_SAVE_IDS = new Set([
  "me-codex-enabled", "me-codex-effort", "me-codex-auto-call",
  "me-agy-enabled", "me-agy-effort", "me-agy-auto-call",
  "me-prompt-hygiene", "me-inject-repo-map",
  "me-gw-enabled", "me-gw2-enabled", "me-cw-enabled", "me-cw-mode", "me-cw-closed-loop",
  "me-gw-window-mode", "me-gw-model", "me-gw-effort", "me-gw-closed-loop",
  "me-gw-port", "me-gw2-port", "me-gw-chrome-path",
]);

export function createEnginesPanel({ state, dispatch, dispatchBackground, getViewSignal = () => undefined, t, toast, esc, chevronSvg }) {
  const bgDispatch = dispatchBackground || dispatch;
  let _meEnv = null;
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

  const _testPillTimers = new Map();
  const _testPillSeq = new Map();
  const _refreshPillTimers = new Map();
  const _refreshPillSeq = new Map();
  const _clearMapTimer = (map, key) => { const tId = map.get(key); if (tId) { clearTimeout(tId); map.delete(key); } };

  function resetTestPill(engine) {
    _testPillSeq.set(engine, (_testPillSeq.get(engine) || 0) + 1);
    _clearMapTimer(_testPillTimers, engine);
    const pill = document.querySelector(`[data-me-test="${engine}"]`);
    if (!pill) return;
    pill.disabled = false;
    pill.className = "pill me-action-pill";
    pill.textContent = t("common.test");
    _setRoundedTip(pill, engine === "gemini_web" ? t("eng.gw.testTip") : t("eng.testTip", { engine: ENGINE_META[engine]?.shortName || engine }));
  }

  function _refreshPillMeta(btnEl) {
    if (btnEl?.dataset?.meRefreshModels) return { key: `models:${btnEl.dataset.meRefreshModels}`, selector: `[data-me-refresh-models="${btnEl.dataset.meRefreshModels}"]` };
    return btnEl?.id ? { key: `id:${btnEl.id}`, selector: `#${btnEl.id}` } : null;
  }

  function startRefreshPill(btnEl) {
    const meta = _refreshPillMeta(btnEl);
    let seq = 0;
    if (meta) {
      _clearMapTimer(_refreshPillTimers, meta.key);
      seq = (_refreshPillSeq.get(meta.key) || 0) + 1;
      _refreshPillSeq.set(meta.key, seq);
    }
    if (btnEl) { btnEl.disabled = true; btnEl.className = "pill me-action-pill is-testing"; btnEl.textContent = t("eng.pillRefreshing"); }
    return { meta, seq };
  }

  function flashRefreshPill(token, ok, fallbackBtn = null) {
    const meta = token?.meta, seq = token?.seq || 0;
    if (meta && _refreshPillSeq.get(meta.key) !== seq) return;
    const el = (meta ? document.querySelector(meta.selector) : null) || (fallbackBtn?.isConnected ? fallbackBtn : null);
    if (!el) return;
    if (meta) _clearMapTimer(_refreshPillTimers, meta.key);
    el.disabled = false;
    el.className = ok ? "pill me-action-pill is-ok" : "pill me-action-pill";
    el.textContent = ok ? t("eng.pillRefreshed") : t("eng.pillRefresh");
    if (!ok) return;
    const timerId = setTimeout(() => {
      if (meta) { _refreshPillTimers.delete(meta.key); if (_refreshPillSeq.get(meta.key) !== seq) return; }
      const live = (meta ? document.querySelector(meta.selector) : null) || (el.isConnected ? el : null);
      if (live && !live.disabled) { live.className = "pill me-action-pill"; live.textContent = t("eng.pillRefresh"); }
    }, 3000);
    if (meta) _refreshPillTimers.set(meta.key, timerId);
  }

  function _meFlashStatus(msg) {
    const el = document.getElementById("me-env-status");
    if (!el) return;
    if (_meFlashTimer) clearTimeout(_meFlashTimer);
    el.textContent = msg;
    el.classList.add("me-saved-flash");
    _meFlashTimer = setTimeout(() => {
      el.classList.remove("me-saved-flash");
      el.textContent = "";
    }, 1800);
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
    const mode = cfg.mode || "auto";
    const cEl = document.getElementById("me-codex-enabled");
    const aEl = document.getElementById("me-agy-enabled");
    const gwEl = document.getElementById("me-gw-enabled");
    const gw2El = document.getElementById("me-gw2-enabled");
    const cwEl = document.getElementById("me-cw-enabled");
    const webEl = document.getElementById("me-web-collab-enabled");
    const cOn = cEl ? Boolean(cEl.checked) : cfg.codexEnabled !== false;
    const aOn = aEl ? Boolean(aEl.checked) : cfg.agyEnabled !== false;
    const gwOn = gwEl ? Boolean(gwEl.checked) : cfg.geminiWebEnabled !== false;
    const gw2On = gw2El ? Boolean(gw2El.checked) : cfg.geminiWeb2Enabled === true;
    const cwOn = cwEl ? Boolean(cwEl.checked) : cfg.copilotWebEnabled !== false;
    if (webEl) webEl.checked = gwOn || cwOn;
    document.querySelectorAll(".me-engine-summary .toggle-switch, .me-engine-summary .me-action-pill").forEach((el) => {
      if (el.dataset.stopBound) return;
      el.dataset.stopBound = "1";
      el.addEventListener("click", (ev) => {
        if (el.classList.contains("me-action-pill")) ev.preventDefault();
        else ev.stopPropagation();
      });
      el.addEventListener("keydown", (ev) => {
        if (ev.key === " " || ev.key === "Enter") ev.stopPropagation();
      });
    });
    const syncStatusPill = (id, on) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.className = `pill ${on ? "ok" : ""}`;
      el.textContent = on ? t("plugins.loaded") : t("plugins.closed");
    };
    const hygEl = document.getElementById("me-prompt-hygiene");
    const mapEl = document.getElementById("me-inject-repo-map");
    const hygOn = hygEl ? Boolean(hygEl.checked) : Boolean(cfg.promptHygiene);
    const mapOn = mapEl ? Boolean(mapEl.checked) : cfg.injectRepoMap !== false;
    document.getElementById("me-row-codex")?.classList.toggle("me-row-disabled", !cOn);
    document.getElementById("me-row-agy")?.classList.toggle("me-row-disabled", !aOn);
    document.getElementById("me-row-web-collab")?.classList.toggle("me-row-disabled", !gwOn && !cwOn);
    document.getElementById("me-sub-gemini-web")?.classList.toggle("me-row-disabled", !gwOn);
    document.getElementById("me-sub-copilot-web")?.classList.toggle("me-row-disabled", !cwOn);
    document.getElementById("me-sub-host-quota")?.classList.toggle("me-row-disabled", !gw2On);
    syncStatusPill("me-status-agy", aOn);
    syncStatusPill("me-status-codex", cOn);
    syncStatusPill("me-status-web-collab", gwOn || cwOn);
    syncStatusPill("me-status-gw", gwOn);
    syncStatusPill("me-status-cw", cwOn);
    syncStatusPill("me-status-gw2", gw2On);
    syncStatusPill("me-status-hygiene", hygOn);
    syncStatusPill("me-status-repo-map", mapOn);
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
    const cEn = document.getElementById("me-codex-enabled");
    if (cEn) cEn.checked = cfg.codexEnabled !== false;
    const aEn = document.getElementById("me-agy-enabled");
    if (aEn) aEn.checked = cfg.agyEnabled !== false;
    const pHyg = document.getElementById("me-prompt-hygiene");
    if (pHyg) pHyg.checked = Boolean(cfg.promptHygiene);
    const repoMap = document.getElementById("me-inject-repo-map");
    if (repoMap) repoMap.checked = cfg.injectRepoMap !== false;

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
        opts.push(`<option value="${esc(m.id)}">${esc(m.displayName || m.id)}</option>`);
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
    const webEn = document.getElementById("me-web-collab-enabled");
    if (webEn) webEn.checked = (cfg.geminiWebEnabled !== false) || (cfg.copilotWebEnabled !== false);
    setControlVal("me-agy-auto-call", cfg.agyAutoCall !== false ? "on" : "off", "on");
    setControlVal("me-codex-auto-call", cfg.codexAutoCall !== false ? "on" : "off", "on");
    setControlVal("me-cw-mode", cfg.copilotWebModelPolicy, "auto");
    setControlVal("me-cw-closed-loop", cfg.copilotWebClosedLoopReview, "smart");
    setControlVal("me-gw-window-mode", cfg.geminiWebWindowMode, "minimized");
    const gwProbe = getInitialGeminiWebProbe();
    if (gwProbe && !state.meGwProbe) state.meGwProbe = gwProbe;
    renderGeminiWebModelOptions(gwProbe?.models, cfg.geminiWebModelPolicy || "auto");
    updateGeminiWebLiveHint(gwProbe);
    setControlVal("me-gw-effort", cfg.geminiWebEffortPolicy, "auto");
    setControlVal("me-gw-closed-loop", cfg.geminiWebClosedLoopReview, "smart");
    setControlVal("me-gw-port", cfg.geminiWebPort, 9222);
    setControlVal("me-gw2-port", cfg.geminiWeb2Port, 9223);
    setControlVal("me-gw-chrome-path", cfg.geminiWebChromePath, "");

    updateMultiEngineSummaryPill();
    updateMeNewBadge();
    refreshGeminiWebWindowStates();
    const envEl = document.getElementById("me-env-status");
    if (envEl && !envEl.classList.contains("me-saved-flash")) {
      envEl.textContent = "";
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

  function loadMultiEngineModels(force = false, triggerBtn = null) {
    if (_meModelsRequest) return _meModelsRequest;
    const refreshBtns = triggerBtn
      ? [triggerBtn]
      : [...document.querySelectorAll("[data-me-refresh-models]")];
    const refreshTokens = force ? refreshBtns.map((b) => ({ btn: b, token: startRefreshPill(b) })) : [];
    const envEl = document.getElementById("me-env-status");
    if (envEl && force) envEl.textContent = t("eng.fetching");
    let ok = false;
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
          ok = true;
          const cCnt = (res.data.codexModels || []).length;
          const aCnt = (res.data.agyModels || []).length;
          _meFlashStatus(t("eng.synced", { codex: codex.shortName, agy: agy.shortName, cCnt, aCnt }));
        }
      } finally {
        _meModelsRequest = null;
        if (force) refreshTokens.forEach(({ btn, token }) => flashRefreshPill(token, ok, btn));
        const currentEnv = document.getElementById("me-env-status");
        if (currentEnv && !currentEnv.classList.contains("me-saved-flash")) {
          currentEnv.textContent = "";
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
    const readAutoCall = (id, fallback) => {
      const el = document.getElementById(id);
      if (!el) return fallback;
      return el.type === "checkbox" ? Boolean(el.checked) : el.value !== "off";
    };
    const payload = {
      mode: "auto",
      codexEnabled: Boolean(document.getElementById("me-codex-enabled")?.checked),
      codexAutoCall: readAutoCall("me-codex-auto-call", prev.codexAutoCall !== false),
      codexModel: document.getElementById("me-codex-model")?.value || "",
      codexEffortPolicy: document.getElementById("me-codex-effort")?.value || "auto",
      agyEnabled: Boolean(document.getElementById("me-agy-enabled")?.checked),
      agyAutoCall: readAutoCall("me-agy-auto-call", prev.agyAutoCall !== false),
      agyModel: document.getElementById("me-agy-model")?.value || "",
      agyEffortPolicy: document.getElementById("me-agy-effort")?.value || "auto",
      promptHygiene: Boolean(document.getElementById("me-prompt-hygiene")?.checked),
      injectRepoMap: document.getElementById("me-inject-repo-map") ? Boolean(document.getElementById("me-inject-repo-map").checked) : (prev.injectRepoMap !== false),
      maxAutoRetryRounds: prev.maxAutoRetryRounds || DEFAULT_COLLAB_ROUNDS,
      geminiWebEnabled: document.getElementById("me-gw-enabled") ? Boolean(document.getElementById("me-gw-enabled").checked) : (prev.geminiWebEnabled !== false),
      geminiWeb2Enabled: document.getElementById("me-gw2-enabled") ? Boolean(document.getElementById("me-gw2-enabled").checked) : (prev.geminiWeb2Enabled === true),
      copilotWebEnabled: document.getElementById("me-cw-enabled") ? Boolean(document.getElementById("me-cw-enabled").checked) : (prev.copilotWebEnabled !== false),
      copilotWebModelPolicy: document.getElementById("me-cw-mode")?.value || prev.copilotWebModelPolicy || "auto",
      copilotWebClosedLoopReview: document.getElementById("me-cw-closed-loop")
        ? document.getElementById("me-cw-closed-loop").value
        : (prev.copilotWebClosedLoopReview ?? "smart"),
      geminiWebSwitchThresholdPct: prev.geminiWebSwitchThresholdPct ?? 15,
      geminiWebModelPolicy: document.getElementById("me-gw-model")?.value || prev.geminiWebModelPolicy || "auto",
      geminiWebEffortPolicy: document.getElementById("me-gw-effort")?.value || prev.geminiWebEffortPolicy || "auto",
      geminiWebWindowMode: document.getElementById("me-gw-window-mode")?.value || prev.geminiWebWindowMode || "minimized",
      geminiWebIdleReloadMin: prev.geminiWebIdleReloadMin ?? 60,
      geminiWebMaxTabs: prev.geminiWebMaxTabs ?? 2,
      geminiWebClosedLoopReview: document.getElementById("me-gw-closed-loop")
        ? document.getElementById("me-gw-closed-loop").value
        : (prev.geminiWebClosedLoopReview ?? "smart"),
      geminiWebAutoApproveMcp: prev.geminiWebAutoApproveMcp !== false,
      geminiWebMinSendIntervalSec: prev.geminiWebMinSendIntervalSec ?? 4,
      geminiWebCooldownSec: prev.geminiWebCooldownSec ?? 120,
      geminiWebStallTimeoutSec: prev.geminiWebStallTimeoutSec ?? 90,
      geminiWebPort: gwPort,
      geminiWebProfileDir: prev.geminiWebProfileDir ?? "",
      geminiWeb2Port: gw2Port,
      geminiWeb2ProfileDir: prev.geminiWeb2ProfileDir ?? "",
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
    const toggleBtn = is2 ? null : document.getElementById("btn-me-gw-window-toggle");
    const show2Btn = is2 ? document.getElementById("btn-me-gw2-show") : null;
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
    if (toggleBtn && !toggleBtn.dataset.busy) {
      const onCurrent = rawState === "current_desktop";
      toggleBtn.dataset.gwAction = onCurrent ? "secondary" : "show";
      toggleBtn.textContent = t(onCurrent ? "eng.gw.moveBackSecondary" : "eng.gw.showWindow");
      const tip = t(onCurrent ? "eng.gw.moveBackSecondaryTip" : "eng.gw.showWindowTip");
      toggleBtn.title = tip;
      toggleBtn.setAttribute("data-gb-tip", tip);
    }
    if (show2Btn && !show2Btn.dataset.busy) {
      show2Btn.textContent = t("eng.gw.showLogin");
      const tip = t("eng.gw.showLoginTip");
      show2Btn.title = tip;
      show2Btn.setAttribute("data-gb-tip", tip);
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
    const refreshToken = startRefreshPill(btnEl);
    let ok = false;
    try {
      const gw1On = document.getElementById("me-gw-enabled")?.checked !== false;
      const gw2On = document.getElementById("me-gw2-enabled")?.checked === true;
      const probeParams = (!gw1On && gw2On) ? { engine: "gemini_web_2" } : {};
      const res = await dispatch("multi_engine.gemini_web.probe_modes", probeParams);
      const data = (res.ok && res.data) ? res.data : { ok: false, message: res.error?.message || t("eng.gw.refreshModesFailed") };
      if (data.ok !== false) {
        ok = true;
        applyGeminiWebProbe(data);
        toast(data.message || t("eng.gw.refreshModesOk"), false);
      } else {
        toast(data.message || t("eng.gw.refreshModesFailed"), true);
      }
    } finally {
      flashRefreshPill(refreshToken, ok, btnEl);
    }
  }

  async function runMultiEngineTest(engine, btnEl) {
    const seq = (_testPillSeq.get(engine) || 0) + 1;
    _testPillSeq.set(engine, seq);
    _clearMapTimer(_testPillTimers, engine);
    const box = document.getElementById("me-test-result");
    if (btnEl) { btnEl.disabled = true; btnEl.className = "pill me-action-pill is-testing"; btnEl.textContent = `${t("eng.testing")}…`; }
    if (box) { box.className = "me-test-result"; box.textContent = t("eng.testingService", { engine: ENGINE_META[engine]?.shortName || engine }); }
    const applyTestOutcome = (ok, detail) => {
      const liveBox = document.getElementById("me-test-result");
      if (liveBox) { liveBox.className = `me-test-result ${ok ? "ok" : "err"}`; liveBox.textContent = `${ok ? "✓" : "✗"} ${detail}`; }
      const liveBtn = document.querySelector(`[data-me-test="${engine}"]`) || (btnEl?.isConnected ? btnEl : null);
      if (!liveBtn) return;
      liveBtn.disabled = false;
      liveBtn.className = `pill me-action-pill ${ok ? "is-ok" : "is-err"}`;
      liveBtn.textContent = ok ? t("eng.pillTestOk") : t("eng.pillTestFail");
      if (detail) _setRoundedTip(liveBtn, detail);
      if (ok) _testPillTimers.set(engine, setTimeout(() => { if (_testPillSeq.get(engine) === seq) resetTestPill(engine); }, 60000));
    };
    try {
      const res = await dispatch("multi_engine.engine.test", { engine });
      if (_testPillSeq.get(engine) !== seq) return;
      const data = (res.ok && res.data) ? res.data : { ok: false, message: res.error?.message || t("eng.testFailed") };
      if (engine === "gemini_web" || engine === "gemini_web_2") {
        applyGeminiWebProbe(data);
        if (data.windowState) renderGeminiWebWindowState(engine, data);
      }
      const detail = `${data.message || ""}${data.binary ? ` · ${data.binary}` : ""}`.trim();
      applyTestOutcome(Boolean(data.ok), detail);
      toast(data.message || (data.ok ? t("eng.connected") : t("common.connectionFailed")), !data.ok);
    } catch (err) {
      if (_testPillSeq.get(engine) === seq) applyTestOutcome(false, err?.message || t("eng.testFailed"));
    }
  }

  function buildGeminiCollabGuidePrompt() {
    const rawLimit = state.meConfig?.maxAutoRetryRounds || DEFAULT_COLLAB_ROUNDS;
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
    const cfg = state.meConfig || {};
    const webCollabOn = (cfg.geminiWebEnabled !== false) || (cfg.copilotWebEnabled !== false);
    const statusPill = (id, on) => `<span class="pill ${on ? "ok" : ""}" id="${id}">${esc(on ? t("plugins.loaded") : t("plugins.closed"))}</span>`;
    return `<div class="me-drawer" id="me-drawer">
              <div class="me-drawer-head">
                <span class="muted small">${esc(t("eng.autosaveHint"))}</span>
                <div class="me-drawer-head-right">
                  <span class="muted small" id="me-env-status"></span>
                  <span class="me-new-badge hidden" id="me-new-model-badge">${esc(t("eng.newBadge"))}</span>
                </div>
              </div>
              <details class="me-engine-card" id="me-row-agy">
                <summary class="me-engine-summary">
                  <span class="me-engine-summary-left">
                    <span class="gb-chevron-wrap" aria-hidden="true">${chevronSvg}</span>
                    <span class="me-engine-name">Antigravity CLI</span>
                    ${statusPill("me-status-agy", cfg.agyEnabled !== false)}
                    <button type="button" class="pill me-action-pill" data-me-test="agy" data-gb-tip="${esc(t("eng.testTip", { engine: agy.shortName }))}">${esc(t("common.test"))}</button>
                    <button type="button" class="pill me-action-pill" data-me-refresh-models="agy" data-gb-tip="${esc(t("eng.refreshModels", { engines: agy.shortName }))}">${esc(t("eng.pillRefresh"))}</button>
                  </span>
                  <label class="toggle-switch toggle-switch-sm" title="${esc(t("eng.toggleEngine", { engine: "Antigravity CLI" }))}">
                    <input type="checkbox" id="me-agy-enabled" ${cfg.agyEnabled !== false ? "checked" : ""} />
                    <span class="toggle-slider"></span>
                  </label>
                </summary>
                <div class="me-engine-body">
                  <div class="me-web-sub">
                    <div class="me-gw-grid me-cli-grid">
                      <label class="me-gw-field" data-gb-tip="${esc(t("eng.modelList", { engine: agy.shortName, cli: agy.cli + " models" }))}">
                        <span>${esc(t("eng.modelName"))}</span>
                        <select class="input input-sm" id="me-agy-model">
                          <option value="">${esc(t("eng.cliDefault"))}</option>
                        </select>
                      </label>
                      <label class="me-gw-field" data-gb-tip="${esc(t("eng.agyEffortTip", { engine: agy.shortName }))}">
                        <span>${esc(t("eng.effortLevel"))}</span>
                        <select class="input input-sm" id="me-agy-effort">
                          <option value="auto">${esc(t("eng.auto"))}</option>
                        </select>
                      </label>
                      <label class="me-gw-field" data-gb-tip="${esc(t("eng.autoCallTip"))}">
                        <span>${esc(t("eng.autoCall"))}</span>
                        <select class="input input-sm" id="me-agy-auto-call">
                          <option value="on"${cfg.agyAutoCall !== false ? " selected" : ""}>${esc(t("eng.autoCallOn"))}</option>
                          <option value="off"${cfg.agyAutoCall === false ? " selected" : ""}>${esc(t("eng.autoCallOff"))}</option>
                        </select>
                      </label>
                    </div>
                  </div>
                </div>
              </details>
              <details class="me-engine-card" id="me-row-codex">
                <summary class="me-engine-summary">
                  <span class="me-engine-summary-left">
                    <span class="gb-chevron-wrap" aria-hidden="true">${chevronSvg}</span>
                    <span class="me-engine-name">OpenAI Codex CLI</span>
                    ${statusPill("me-status-codex", cfg.codexEnabled !== false)}
                    <button type="button" class="pill me-action-pill" data-me-test="codex" data-gb-tip="${esc(t("eng.testTip", { engine: codex.shortName }))}">${esc(t("common.test"))}</button>
                    <button type="button" class="pill me-action-pill" data-me-refresh-models="codex" data-gb-tip="${esc(t("eng.refreshModels", { engines: codex.shortName }))}">${esc(t("eng.pillRefresh"))}</button>
                  </span>
                  <label class="toggle-switch toggle-switch-sm" title="${esc(t("eng.toggleEngine", { engine: "OpenAI Codex CLI" }))}">
                    <input type="checkbox" id="me-codex-enabled" ${cfg.codexEnabled !== false ? "checked" : ""} />
                    <span class="toggle-slider"></span>
                  </label>
                </summary>
                <div class="me-engine-body">
                  <div class="me-web-sub">
                    <div class="me-gw-grid me-cli-grid">
                      <label class="me-gw-field" data-gb-tip="${esc(t("eng.modelList", { engine: codex.shortName, cli: codex.cli }))}">
                        <span>${esc(t("eng.modelName"))}</span>
                        <select class="input input-sm" id="me-codex-model">
                          <option value="">${esc(t("eng.cliDefault"))}</option>
                        </select>
                      </label>
                      <label class="me-gw-field" data-gb-tip="${esc(t("eng.codexEffortTip", { engine: codex.shortName }))}">
                        <span>${esc(t("eng.effortLevel"))}</span>
                        <select class="input input-sm" id="me-codex-effort">
                          <option value="auto">${esc(t("eng.effort.auto"))}</option>
                        </select>
                      </label>
                      <label class="me-gw-field" data-gb-tip="${esc(t("eng.autoCallTip"))}">
                        <span>${esc(t("eng.autoCall"))}</span>
                        <select class="input input-sm" id="me-codex-auto-call">
                          <option value="on"${cfg.codexAutoCall !== false ? " selected" : ""}>${esc(t("eng.autoCallOn"))}</option>
                          <option value="off"${cfg.codexAutoCall === false ? " selected" : ""}>${esc(t("eng.autoCallOff"))}</option>
                        </select>
                      </label>
                    </div>
                  </div>
                </div>
              </details>
              <details class="me-engine-card" id="me-row-web-collab">
                <summary class="me-engine-summary">
                  <span class="me-engine-summary-left">
                    <span class="gb-chevron-wrap" aria-hidden="true">${chevronSvg}</span>
                    <span class="me-engine-name">${esc(t("eng.webCollab"))}</span>
                    ${statusPill("me-status-web-collab", webCollabOn)}
                  </span>
                  <label class="toggle-switch toggle-switch-sm" title="${esc(t("eng.toggleWebCollab"))}">
                    <input type="checkbox" id="me-web-collab-enabled" ${webCollabOn ? "checked" : ""} />
                    <span class="toggle-slider"></span>
                  </label>
                </summary>
                <div class="me-engine-body me-web-body">
                  <div class="me-web-toolbar">
                    <span class="pill me-gw-state-pill state-closed" id="me-gw-state-pill" data-gb-tip="${esc(t("eng.gw.stateClosedTip", { port: 9222 }))}"><span class="me-gw-state-dot"></span><span class="me-gw-state-text">${esc(t("eng.gw.stateClosed"))}</span></span>
                    <div class="me-gw-actions">
                      <button type="button" class="btn btn-secondary btn-xs" id="btn-me-gw-window-toggle" data-gw-action="show" data-gb-tip="${esc(t("eng.gw.showWindowTip"))}" title="${esc(t("eng.gw.showWindowTip"))}">${esc(t("eng.gw.showWindow"))}</button>
                      <button type="button" class="btn btn-secondary btn-xs" id="btn-me-gw-restart" title="${esc(t("eng.gw.restartChromeTip"))}">${esc(t("eng.gw.restartChrome"))}</button>
                    </div>
                  </div>
                  <div class="me-web-sub" id="me-sub-gemini-web">
                    <div class="me-web-sub-head">
                      <div class="me-gw-title-group">
                        <span class="me-sub-title">${esc(geminiWeb.shortName)}</span>
                        ${statusPill("me-status-gw", cfg.geminiWebEnabled !== false)}
                        <span class="pill pill-perm-read" data-gb-tip="${esc(t("eng.gw.readonlyTip"))}">${esc(t("eng.gw.readonly"))}</span>
                        <button type="button" class="pill me-action-pill" data-me-test="gemini_web" data-gb-tip="${esc(t("eng.gw.testTip"))}">${esc(t("common.test"))}</button>
                        <button type="button" class="pill me-action-pill" id="btn-me-gw-probe" data-gb-tip="${esc(t("eng.gw.refreshModesTip"))}">${esc(t("eng.pillRefresh"))}</button>
                      </div>
                      <label class="toggle-switch toggle-switch-sm" title="${esc(t("eng.toggleEngine", { engine: geminiWeb.shortName }))}">
                        <input type="checkbox" id="me-gw-enabled" ${cfg.geminiWebEnabled !== false ? "checked" : ""} />
                        <span class="toggle-slider"></span>
                      </label>
                    </div>
                    <div class="me-gw-live-hint hidden" id="me-gw-live-hint"></div>
                    <div class="me-gw-grid me-cli-grid">
                      <label class="me-gw-field" data-gb-tip="${esc(t("eng.gw.modelTip"))}">
                        <span>${esc(t("eng.gw.model"))}</span>
                        <select class="input input-sm" id="me-gw-model">
                          <option value="auto" selected>${esc(t("eng.gw.modelAuto"))}</option>
                          <option value="web_auto">${esc(t("eng.gw.modelWebAuto"))}</option>
                        </select>
                      </label>
                      <label class="me-gw-field" data-gb-tip="${esc(t("eng.gw.effortTip"))}">
                        <span>${esc(t("eng.effortLevel"))}</span>
                        <select class="input input-sm" id="me-gw-effort">
                          <option value="auto" selected>${esc(t("eng.gw.effortAuto"))}</option>
                          <option value="low">${esc(t("eng.gw.effortLow"))}</option>
                          <option value="medium">${esc(t("eng.gw.effortMedium"))}</option>
                          <option value="high">${esc(t("eng.gw.effortHigh"))}</option>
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
                    </div>
                  </div>
                  <div class="me-web-sub" id="me-sub-copilot-web">
                    <div class="me-web-sub-head">
                      <div class="me-gw-title-group" data-gb-tip="${esc(t("eng.cw.tip"))}">
                        <span class="me-sub-title">${esc(copilotWeb.shortName)}</span>
                        ${statusPill("me-status-cw", cfg.copilotWebEnabled !== false)}
                        <span class="pill pill-perm-read" data-gb-tip="${esc(t("eng.cw.tip"))}">${esc(t("eng.gw.readonly"))}</span>
                        <button type="button" class="pill me-action-pill" data-me-test="copilot_web" data-gb-tip="${esc(t("eng.testTip", { engine: copilotWeb.shortName }))}">${esc(t("common.test"))}</button>
                      </div>
                      <label class="toggle-switch toggle-switch-sm" title="${esc(t("eng.toggleEngine", { engine: copilotWeb.shortName }))}">
                        <input type="checkbox" id="me-cw-enabled" ${cfg.copilotWebEnabled !== false ? "checked" : ""} />
                        <span class="toggle-slider"></span>
                      </label>
                    </div>
                    <div class="me-gw-grid me-cli-grid">
                      <label class="me-gw-field" data-gb-tip="${esc(t("eng.cw.modeTip"))}">
                        <span>${esc(t("eng.cw.mode"))}</span>
                        <select class="input input-sm" id="me-cw-mode">
                          <option value="auto" selected>${esc(t("eng.cw.modeAuto"))}</option>
                          <option value="fast">${esc(t("eng.cw.modeFast"))}</option>
                          <option value="deep">${esc(t("eng.cw.modeDeep"))}</option>
                        </select>
                      </label>
                      <label class="me-gw-field" data-gb-tip="${esc(t("eng.cw.closedLoopReviewTip"))}">
                        <span>${esc(t("eng.gw.closedLoopReview"))}</span>
                        <select class="input input-sm" id="me-cw-closed-loop">
                          <option value="smart" selected>${esc(t("eng.gw.closedLoopSmart"))}</option>
                          <option value="all">${esc(t("eng.gw.closedLoopAll"))}</option>
                          <option value="off">${esc(t("eng.gw.closedLoopOff"))}</option>
                        </select>
                      </label>
                    </div>
                  </div>
                  <div class="me-web-sub" id="me-sub-host-quota">
                    <div class="me-web-sub-head">
                      <div class="me-gw-title-group" data-gb-tip="${esc(t("eng.gw.hostQuotaTip"))}">
                        <span class="me-sub-title">${esc(t("eng.gw.hostQuotaTitle"))}</span>
                        ${statusPill("me-status-gw2", cfg.geminiWeb2Enabled === true)}
                        <span class="pill me-gw-state-pill state-closed" id="me-gw2-state-pill" data-gb-tip="${esc(t("eng.gw.stateClosedTip", { port: 9223 }))}"><span class="me-gw-state-dot"></span><span class="me-gw-state-text">${esc(t("eng.gw.stateClosed"))}</span></span>
                      </div>
                      <div class="me-gw-actions">
                        <button type="button" class="btn btn-secondary btn-xs" id="btn-me-gw2-show" data-gb-tip="${esc(t("eng.gw.showLoginTip"))}" title="${esc(t("eng.gw.showLoginTip"))}">${esc(t("eng.gw.showLogin"))}</button>
                        <label class="toggle-switch toggle-switch-sm" title="${esc(t("eng.toggleEngine", { engine: t("eng.gw.hostQuotaTitle") }))}">
                          <input type="checkbox" id="me-gw2-enabled" ${cfg.geminiWeb2Enabled === true ? "checked" : ""} />
                          <span class="toggle-slider"></span>
                        </label>
                      </div>
                    </div>
                  </div>
                  <details class="me-gw-advanced">
                    <summary><span class="gb-chevron-wrap" aria-hidden="true">${chevronSvg}</span><span>${esc(t("eng.gw.advancedShort"))}</span></summary>
                    <div class="me-gw-grid me-gw-advanced-grid">
                      <label class="me-gw-field" data-gb-tip="${esc(t("eng.gw.windowModeTip"))}">
                        <span>${esc(t("eng.gw.windowMode"))}</span>
                        <select class="input input-sm" id="me-gw-window-mode">
                          <option value="minimized" selected>${esc(t("eng.gw.windowModeMinimized"))}</option>
                          <option value="foreground">${esc(t("eng.gw.windowModeForeground"))}</option>
                          <option value="secondary_desktop">${esc(t("eng.gw.windowModeSecondary"))}</option>
                        </select>
                      </label>
                      <label class="me-gw-field" data-gb-tip="${esc(t("eng.gw.portTip"))}">
                        <span>${esc(t("eng.gw.cdpPortMain"))}</span>
                        <input type="number" class="input input-sm" id="me-gw-port" min="1024" max="65535" value="9222" />
                      </label>
                      <label class="me-gw-field" data-gb-tip="${esc(t("eng.gw.port2Tip"))}">
                        <span>${esc(t("eng.gw.cdpPortHost"))}</span>
                        <input type="number" class="input input-sm" id="me-gw2-port" min="1024" max="65535" value="9223" />
                      </label>
                      <label class="me-gw-field me-gw-field-wide" data-gb-tip="${esc(t("eng.gw.chromePathTip"))}">
                        <span>${esc(t("eng.gw.chromePath"))}</span>
                        <input type="text" class="input input-sm" id="me-gw-chrome-path" placeholder="${esc(t("eng.gw.chromePathPlaceholder"))}" />
                      </label>
                    </div>
                  </details>
                </div>
              </details>
              <div class="tp-sub-row">
                <div class="tp-sub-main" data-gb-tip="${esc(t("eng.hygieneTip"))}">
                  <div class="tp-sub-title">
                    <span>${esc(t("eng.hygiene"))}</span>
                    ${statusPill("me-status-hygiene", Boolean(state.meConfig?.promptHygiene))}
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
                    ${statusPill("me-status-repo-map", state.meConfig?.injectRepoMap !== false)}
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
      if (id === "me-web-collab-enabled") {
        const checked = Boolean(e.target.checked);
        const gwEn = document.getElementById("me-gw-enabled");
        const cwEn = document.getElementById("me-cw-enabled");
        if (!checked) {
          if (gwEn) gwEn.checked = false;
          if (cwEn) cwEn.checked = false;
        } else if (!(gwEn?.checked || cwEn?.checked)) {
          if (gwEn) gwEn.checked = true;
          if (cwEn) cwEn.checked = true;
        }
        autoSaveMultiEngineConfig();
        return;
      }
      if (id === "me-gw-enabled" || id === "me-cw-enabled") {
        const webEn = document.getElementById("me-web-collab-enabled");
        if (webEn) {
          webEn.checked = Boolean(document.getElementById("me-gw-enabled")?.checked || document.getElementById("me-cw-enabled")?.checked);
        }
      }
      if (id === "me-gw-port" || id === "me-gw-chrome-path") {
        resetTestPill("gemini_web");
        resetTestPill("copilot_web");
      }
      if (AUTO_SAVE_IDS.has(id)) {
        autoSaveMultiEngineConfig();
      }
    });
  }

  async function handleClick(e, next) {
    const meRefreshBtn = e.target.closest("[data-me-refresh-models]");
    if (meRefreshBtn) {
      e.preventDefault();
      e.stopPropagation();
      loadMultiEngineModels(true, meRefreshBtn);
      return;
    }

    const meGwProbeBtn = e.target.closest("#btn-me-gw-probe");
    if (meGwProbeBtn) {
      e.preventDefault();
      e.stopPropagation();
      probeGeminiWebModes(meGwProbeBtn);
      return;
    }

    const meGwToggleBtn = e.target.closest("#btn-me-gw-window-toggle");
    if (meGwToggleBtn) {
      e.preventDefault();
      e.stopPropagation();
      const winState = state.meGwWindowStates?.gemini_web?.windowState || "closed";
      if (winState === "current_desktop" || meGwToggleBtn.dataset.gwAction === "secondary") {
        runGeminiWebAction("multi_engine.gemini_web.move_secondary_desktop", meGwToggleBtn, {
          busyKey: "eng.gw.secondaryBusy",
          okKey: "eng.gw.secondaryOk",
          failKey: "eng.gw.secondaryFailed",
        });
      } else {
        runGeminiWebAction("multi_engine.gemini_web.show_window", meGwToggleBtn, {
          busyKey: winState === "closed" ? "eng.gw.openingWindow" : "eng.gw.showingWindow",
          okKey: "eng.gw.showWindowOk",
          failKey: "eng.gw.showWindowFailed",
        });
      }
      return;
    }

    const meGwRestartBtn = e.target.closest("#btn-me-gw-restart");
    if (meGwRestartBtn) {
      e.preventDefault();
      e.stopPropagation();
      resetTestPill("gemini_web");
      resetTestPill("copilot_web");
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
        labelKey: "eng.gw.showLogin",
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
