const { APP_NAME, APP_SHORT_NAME, ENGINE_META, COLLAB_ROUND_OPTIONS, DEFAULT_COLLAB_ROUNDS, PLUGIN_LABELS } = window.gbLabels;
const { codex, agy } = ENGINE_META;
const engineNames = [codex.shortName, agy.shortName].join(" / ");

export function createEnginesPanel({ state, dispatch, dispatchBackground, getViewSignal = () => undefined, t, toast, esc, chevronSvg }) {
  const bgDispatch = dispatchBackground || dispatch;
  let _meEnv = null;
  let _meFlashTimer = null;
  let _meModelsRequest = null;
  let _meModelsSeenRequest = null;

  function environmentText() {
    if (!_meEnv) return t("eng.detectingCli");
    const label = (engine, available) => available ? `${engine} ✓` : t("eng.notInstalled", { engine });
    return `${label(codex.shortName, _meEnv.codexAvailable)} · ${label(agy.shortName, _meEnv.agyAvailable)}`;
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
    const cOn = cEl ? Boolean(cEl.checked) : cfg.codexEnabled !== false;
    const aOn = aEl ? Boolean(aEl.checked) : (cfg.agyEnabled !== undefined ? cfg.agyEnabled : cfg.allowAgyInAuto) !== false;
    document.getElementById("me-row-codex")?.classList.toggle("me-row-disabled", !cOn);
    document.getElementById("me-row-agy")?.classList.toggle("me-row-disabled", !aOn);
    if (!pill) return;
    if (mode === "off") {
      pill.textContent = t("eng.summaryOff");
      pill.className = "pill";
      return;
    }
    const active = [];
    if (cOn) active.push(codex.shortName);
    if (aOn) active.push(agy.shortName);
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
    updateMultiEngineSummaryPill();
    updateMeNewBadge();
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
      maxAutoRetryRounds: document.getElementById("me-max-retry-rounds")?.value || state.meConfig?.maxAutoRetryRounds || DEFAULT_COLLAB_ROUNDS,
    };
    state.meConfig = { ...(state.meConfig || {}), ...payload };
    updateMultiEngineSummaryPill();
    const res = await dispatch("multi_engine.config.save", { config: payload });
    if (!res.ok) {
      toast(res.error?.message || t("eng.saveFailed"), true);
      return;
    }
    if (res.data) state.meConfig = res.data;
    _meFlashStatus(t("eng.saved"));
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
      t("eng.guideEfficiency", { engines: engineNames }),
      t("eng.guideVerification"),
      t("eng.guideRoundLimit", { limit: limitLabel }),
      t("eng.guideRoundtable", { codex: codex.shortName, agy: agy.shortName }),
      t("eng.guideSplitting"),
      t("eng.guideEngineDivision", { codex: codex.shortName, agy: agy.shortName }),
    ].join("\n");
  }

  async function copyGeminiCollabGuide(btnEl) {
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
              <div class="tp-sub-row">
                <div class="tp-sub-main" data-gb-tip="${esc(t("eng.guideTip"))}">
                  <div class="tp-sub-title">
                    <span>${esc(t("eng.guide"))}</span>
                    <span class="pill pill-muted">${esc(t("eng.guideSync"))}</span>
                  </div>
                </div>
                <button type="button" class="btn btn-secondary btn-xs" id="btn-me-copy-guide">${esc(t("eng.copyGuide"))}</button>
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
            <span class="pill" id="me-summary-pill">${esc(t("eng.summaryAuto", { engines: [codex.shortName, agy.shortName].join(" + ") }))}</span>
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
