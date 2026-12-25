// Standalone AI small-model configuration card for desktop_ui_v2

export function createAiModelPanel({
  state,
  dispatch,
  t,
  toast,
  esc,
  chevronSvg,
  getTokenPolicy,
  switchView,
  loadBuiltinPlugins,
  onCardUpdated,
}) {
  const formatAiModelLabel = (modelName) => {
    const raw = String(modelName || "").trim();
    return raw ? window.formatModelLabel({ model: raw }) : "";
  };
  const normalizeAiTimeoutSeconds = (seconds) => window.gbLabels.normalizeAiTimeoutSeconds(seconds);

  function isAiModelReady() {
    if (state.aiConfigDirty) return false;
    return Boolean(state.aiConfig?.verified ?? state.hub?.ai_model_verified);
  }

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
    const timeoutVal = normalizeAiTimeoutSeconds(cfg.timeoutSeconds);
    const connExp = Boolean(state.aiConnExpanded);
    const modelLabel = formatAiModelLabel(modelName);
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
      <div class="tp-sub-row${paused ? " is-paused" : ""}${gated ? " is-gated" : ""}" data-ai-feature-row="${esc(it.key)}" data-ai-independent="${it.independent ? "1" : "0"}">
        <div class="tp-sub-main" data-gb-tip="${esc(it.desc)}">
          <div class="tp-sub-title">
            <span>${esc(it.title)}</span>
            <span class="pill pill-muted">${esc(it.tag)}</span>
            <span class="pill warn tp-gate-badge${gated ? "" : " hidden"}">${esc(t("plugins.needAiModelBadge"))}</span>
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
      <div class="tp-sub-row${aiMasterOn ? "" : " is-paused"}" data-ai-precheck-row="1">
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
          <span data-ai-conn-title="1">${esc(t("ai.connTitle"))}${modelLabel ? ` · ${esc(modelLabel)}` : ""}</span>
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
    const modelLabel = formatAiModelLabel(cfg.model);
    const pillClass = aiReady ? "ok" : (cfg.configured ? "warn" : "");
    const pillText = aiReady
      ? t("ai.verifiedPill", { model: modelLabel || "LLM" })
      : (cfg.configured ? t("ai.unverifiedPill", { model: modelLabel || "LLM" }) : t("ai.localOnlyPill"));
    return `
    <div class="me-builtin-card${exp ? " is-expanded" : ""}" id="ai-review-card">
      <div class="row-item plugin-row${aiMasterOn ? "" : " is-disabled"}" data-ai-toggle-expand="1" data-gb-tip="${esc(t("ai.titleTip"))}" style="cursor:pointer;">
        <div class="row-main">
          <div class="row-title">
            <button type="button" class="me-expand-btn${exp ? " is-expanded" : ""}" title="${esc(exp ? t("ai.collapse") : t("ai.expand"))}">${chevronSvg}</button>
            <span>${esc(t("ai.title"))}</span>
            <span class="pill ${aiMasterOn ? "ok" : ""}" data-ai-status-pill="1">${esc(aiMasterOn ? t("plugins.loaded") : t("plugins.closed"))}</span>
            <span class="pill ${pillClass}${aiMasterOn ? "" : " hidden"}" data-ai-ready-pill="1">${esc(pillText)}</span>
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

  function renderAiConfigStatus() {
    const el = document.getElementById("ai-cfg-status");
    if (!el) return;
    if (state.aiConfigDirty) {
      el.style.color = "var(--warn-text, #b45309)";
      el.textContent = t("ai.dirtyHint");
      return;
    }
    if (!state.aiConfig) return;
    if (state.aiConfig.verified) {
      el.style.color = "var(--ok-text, #1b7f4b)";
      el.textContent = t("ai.verifiedStatus", { model: window.formatModelLabel({ model: state.aiConfig.model }) });
    } else if (state.aiConfig.configured) {
      el.style.color = "var(--warn-text, #b45309)";
      el.textContent = t("ai.unverifiedStatus", { model: window.formatModelLabel({ model: state.aiConfig.model }) });
    } else {
      el.style.color = "var(--muted)";
      el.textContent = t("ai.notConfigured");
    }
  }

  function updateAiModelCardChrome() {
    const card = document.getElementById("ai-review-card");
    if (!card) {
      renderAiConfigStatus();
      return;
    }
    const cfg = state.aiConfig || {};
    const aiMasterOn = cfg.enabled !== false;
    const aiReady = isAiModelReady();
    const modelLabel = formatAiModelLabel(cfg.model);
    const policy = getTokenPolicy();
    const masterOn = Boolean(policy.enabled);

    const headerRow = card.querySelector("[data-ai-toggle-expand='1']");
    headerRow?.classList.toggle("is-disabled", !aiMasterOn);

    const statusPill = card.querySelector("[data-ai-status-pill='1']");
    if (statusPill) {
      statusPill.className = `pill ${aiMasterOn ? "ok" : ""}`.trim();
      statusPill.textContent = aiMasterOn ? t("plugins.loaded") : t("plugins.closed");
    }

    const readyPill = card.querySelector("[data-ai-ready-pill='1']");
    if (readyPill) {
      const pillClass = aiReady ? "ok" : (cfg.configured ? "warn" : "");
      readyPill.className = `pill ${pillClass}${aiMasterOn ? "" : " hidden"}`.trim();
      readyPill.textContent = aiReady
        ? t("ai.verifiedPill", { model: modelLabel || "LLM" })
        : (cfg.configured ? t("ai.unverifiedPill", { model: modelLabel || "LLM" }) : t("ai.localOnlyPill"));
    }

    const masterInput = card.querySelector("[data-ai-model-master='1']");
    if (masterInput) {
      masterInput.checked = aiMasterOn;
      const masterLabel = masterInput.closest("label");
      if (masterLabel) masterLabel.title = aiMasterOn ? t("ai.disableTip") : t("ai.enableTip");
    }

    const precheckRow = card.querySelector("[data-ai-precheck-row='1']");
    precheckRow?.classList.toggle("is-paused", !aiMasterOn);

    const connTitle = card.querySelector("[data-ai-conn-title='1']");
    if (connTitle) {
      connTitle.textContent = modelLabel ? `${t("ai.connTitle")} · ${modelLabel}` : t("ai.connTitle");
    }

    card.querySelectorAll("[data-ai-feature-row]").forEach((row) => {
      const key = row.dataset.aiFeatureRow;
      const independent = row.dataset.aiIndependent === "1";
      const gated = !aiReady;
      const checked = gated ? false : Boolean(policy[key]);
      const paused = !aiMasterOn || (!independent && !masterOn);
      row.classList.toggle("is-paused", paused);
      row.classList.toggle("is-gated", gated);
      const badge = row.querySelector(".tp-gate-badge");
      badge?.classList.toggle("hidden", !gated);
      const input = row.querySelector("input[data-token-policy-key]");
      if (input) {
        input.disabled = gated;
        input.checked = checked;
        const lbl = input.closest("label");
        if (lbl) {
          lbl.title = gated
            ? t("plugins.needAiModelBadge")
            : (checked ? t("plugins.tokenItemOff") : t("plugins.tokenItemOn"));
        }
      }
    });

    card.querySelector("#btn-ai-clear-key")?.classList.toggle("hidden", !cfg.hasApiKey);
    if (!state.aiConfigDirty) {
      const keyEl = card.querySelector("#ai-api-key");
      if (keyEl) {
        keyEl.value = "";
        keyEl.placeholder = cfg.hasApiKey ? (cfg.apiKeyMasked || "••••") : "sk-...";
      }
    }
    renderAiConfigStatus();
  }

  function updateAiModelCardInPlace() {
    const card = document.getElementById("ai-review-card");
    const oldSlot = card?.querySelector(":scope > [data-collapse-body]");
    if (!card || !oldSlot) return false;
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
    updateAiModelCardChrome();
    return true;
  }

  function syncAiModelState(cfg) {
    if (!cfg || typeof cfg !== "object") return;
    state.aiConfig = cfg;
    updateAiModelCardChrome();
    onCardUpdated?.();
  }

  async function loadAiConfig() {
    const res = await dispatch("review.config.get");
    if (!res.ok || !res.data) return;
    const cfg = res.data.config || res.data;
    state.aiConfigLoaded = true;
    state.aiConfigDirty = false;
    const prov = document.getElementById("ai-provider");
    const url = document.getElementById("ai-base-url");
    const model = document.getElementById("ai-model");
    const key = document.getElementById("ai-api-key");
    const precheck = document.getElementById("ai-delegate-precheck");
    const timeout = document.getElementById("ai-timeout-seconds");
    if (precheck) precheck.checked = cfg.delegatePrecheck !== false;
    if (timeout) timeout.value = String(normalizeAiTimeoutSeconds(cfg.timeoutSeconds));
    if (prov) prov.value = cfg.provider || "openai";
    if (url) url.value = cfg.baseUrl || "";
    if (model) model.value = cfg.model || "";
    if (key) {
      key.value = "";
      key.placeholder = cfg.hasApiKey ? cfg.apiKeyMasked : "sk-...";
    }
    syncAiModelState(cfg);
  }

  async function openAiConfigCard() {
    state.aiModelExpanded = true;
    state.aiConnExpanded = true;
    switchView("plugins");
    await Promise.all([
      loadAiConfig(),
      typeof loadBuiltinPlugins === "function" ? loadBuiltinPlugins() : Promise.resolve(),
    ]);
    updateAiModelCardInPlace();
    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        const aiCard = document.getElementById("ai-review-card");
        if (aiCard) {
          aiCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
      });
    });
  }

  function readAiForm() {
    const saved = state.aiConfig || {};
    const timeoutEl = document.getElementById("ai-timeout-seconds");
    const timeoutSec = normalizeAiTimeoutSeconds(
      timeoutEl ? timeoutEl.value : saved.timeoutSeconds
    );
    const precheckEl = document.getElementById("ai-delegate-precheck");
    return {
      provider: document.getElementById("ai-provider")?.value || saved.provider || "openai",
      baseUrl: document.getElementById("ai-base-url")?.value.trim() ?? (saved.baseUrl || ""),
      model: document.getElementById("ai-model")?.value.trim() ?? (saved.model || ""),
      apiKey: document.getElementById("ai-api-key")?.value.trim() || "",
      delegatePrecheck: precheckEl ? precheckEl.checked : (saved.delegatePrecheck !== false),
      timeoutSeconds: timeoutSec,
    };
  }

  function checkAiFormDirty() {
    const form = readAiForm();
    const saved = state.aiConfig || {};
    const dirty = Boolean(
      form.apiKey
      || form.provider !== (saved.provider || "openai")
      || form.baseUrl !== (saved.baseUrl || "")
      || form.model !== (saved.model || "")
    );
    if (state.aiConfigDirty !== dirty) {
      state.aiConfigDirty = dirty;
      updateAiModelCardChrome();
    }
  }

  function bindEvents() {
    document.getElementById("btn-ai-cfg-toggle")?.addEventListener("click", openAiConfigCard);

    document.addEventListener("input", (e) => {
      const id = e.target?.id;
      if (id === "ai-base-url" || id === "ai-model" || id === "ai-api-key") {
        checkAiFormDirty();
      }
    });

    document.addEventListener("change", async (e) => {
      const target = e.target;
      if (!target) return;
      if (target.id === "ai-provider") {
        const v = target.value;
        const urlEl = document.getElementById("ai-base-url");
        const modelEl = document.getElementById("ai-model");
        if (v === "ollama") {
          if (urlEl) urlEl.value = "http://127.0.0.1:11434/v1";
          if (modelEl && !modelEl.value.trim()) modelEl.value = "qwen2.5:7b";
        } else if (v === "gemini") {
          if (urlEl) urlEl.value = "https://generativelanguage.googleapis.com/v1beta";
          if (modelEl && (!modelEl.value.trim() || modelEl.value.startsWith("gpt-"))) modelEl.value = "gemini-2.5-flash";
        } else {
          if (urlEl && (urlEl.value.includes("11434") || urlEl.value.includes("generativelanguage"))) {
            urlEl.value = "https://api.openai.com/v1";
          }
          if (modelEl && !modelEl.value.trim()) modelEl.value = "gpt-4o-mini";
        }
        checkAiFormDirty();
        return;
      }
      if (target.dataset?.aiModelMaster === "1") {
        const enabled = Boolean(target.checked);
        target.disabled = true;
        try {
          const res = await dispatch("review.config.save", { config: { enabled } });
          if (!res.ok) {
            target.checked = !enabled;
            return toast(res.error?.message || t("ai.saveFailed"), true);
          }
          syncAiModelState(res.data?.config || res.data);
          toast(enabled ? t("ai.enabledToast") : t("ai.disabledToast"));
        } finally {
          const liveMaster = document.querySelector("[data-ai-model-master='1']");
          if (liveMaster) liveMaster.disabled = false;
        }
        return;
      }
      if (target.id === "ai-delegate-precheck") {
        const checked = Boolean(target.checked);
        target.disabled = true;
        try {
          const res = await dispatch("review.config.save", { config: { delegatePrecheck: checked } });
          if (!res.ok) {
            target.checked = !checked;
            return toast(res.error?.message || t("ai.saveFailed"), true);
          }
          syncAiModelState(res.data?.config || res.data);
          toast(t("ai.precheckSaved"));
        } finally {
          target.disabled = false;
        }
        return;
      }
      if (target.id === "ai-timeout-seconds") {
        const timeoutSec = normalizeAiTimeoutSeconds(target.value);
        target.disabled = true;
        try {
          const res = await dispatch("review.config.save", {
            config: { timeoutSeconds: timeoutSec },
          });
          if (!res.ok) {
            target.value = String(normalizeAiTimeoutSeconds(state.aiConfig?.timeoutSeconds));
            return toast(res.error?.message || t("ai.saveFailed"), true);
          }
          syncAiModelState(res.data?.config || res.data);
          toast(t("ai.timeoutSaved"));
        } finally {
          const liveSelect = document.getElementById("ai-timeout-seconds");
          if (liveSelect) liveSelect.disabled = false;
        }
      }
    });

    document.addEventListener("click", async (e) => {
      const saveBtn = e.target?.closest?.("#btn-ai-save");
      if (saveBtn) {
        if (saveBtn.disabled) return;
        saveBtn.disabled = true;
        try {
          const res = await dispatch("review.config.save", { config: readAiForm() });
          if (!res.ok) return toast(res.error?.message || t("ai.saveFailed"), true);
          const cfg = res.data?.config || res.data;
          state.aiConfigDirty = false;
          syncAiModelState(cfg);
          toast(t("ai.saved"));
        } finally {
          const liveBtn = document.getElementById("btn-ai-save");
          if (liveBtn) liveBtn.disabled = false;
        }
        return;
      }
      const clearBtn = e.target?.closest?.("#btn-ai-clear-key");
      if (clearBtn) {
        if (clearBtn.disabled) return;
        clearBtn.disabled = true;
        try {
          const res = await dispatch("review.config.save", {
            config: { ...readAiForm(), apiKey: "", clearApiKey: true },
          });
          if (!res.ok) return toast(res.error?.message || t("ai.saveFailed"), true);
          const cfg = res.data?.config || res.data;
          state.aiConfigDirty = false;
          syncAiModelState(cfg);
          toast(t("ai.keyCleared"));
        } finally {
          const liveBtn = document.getElementById("btn-ai-clear-key");
          if (liveBtn) liveBtn.disabled = false;
        }
        return;
      }
      const testBtn = e.target?.closest?.("#btn-ai-test");
      if (testBtn) {
        testBtn.disabled = true;
        testBtn.textContent = t("ai.testing");
        try {
          const res = await dispatch("review.config.test", { config: readAiForm() });
          const data = res.ok ? res.data : null;
          if (data?.config) {
            const cfg = {
              ...data.config,
              verified: typeof data.config.verified === "boolean" ? data.config.verified : Boolean(data.verified ?? data.ok),
              verifiedAt: data.config.verifiedAt || data.verifiedAt || "",
            };
            if (data.ok) state.aiConfigDirty = false;
            syncAiModelState(cfg);
          } else if (data && data.ok) {
            state.aiConfigDirty = false;
            syncAiModelState({
              ...(state.aiConfig || {}),
              ...readAiForm(),
              verified: Boolean(data.verified ?? true),
              verifiedAt: data.verifiedAt || "",
            });
          }
          if (data && data.ok) {
            toast(data.message || t("ai.connected"));
          } else {
            toast((data && data.message) || res.error?.message || t("common.connectionFailed"), true);
          }
        } finally {
          const liveBtn = document.getElementById("btn-ai-test");
          if (liveBtn) {
            liveBtn.disabled = false;
            liveBtn.textContent = t("ai.test");
          }
        }
      }
    });
  }

  async function handleClick(e, next) {
    const goAiBtn = e.target.closest("[data-go-ai-config]");
    if (goAiBtn) {
      e.preventDefault();
      e.stopPropagation();
      openAiConfigCard();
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
      }
      return;
    }

    return next ? next(e) : false;
  }

  const DRAFT_FIELD_IDS = ["ai-provider", "ai-base-url", "ai-model", "ai-api-key", "ai-timeout-seconds"];

  function captureDraft() {
    if (!document.getElementById("ai-review-card")) return null;
    const values = {};
    let hasField = false;
    for (const id of DRAFT_FIELD_IDS) {
      const node = document.getElementById(id);
      if (node && "value" in node) {
        values[id] = node.value;
        hasField = true;
      }
    }
    if (!hasField) return null;
    const active = document.activeElement;
    const activeId = active && DRAFT_FIELD_IDS.includes(active.id) ? active.id : "";
    let selStart = null;
    let selEnd = null;
    if (activeId && typeof active.selectionStart === "number") {
      selStart = active.selectionStart;
      selEnd = active.selectionEnd;
    }
    return { values, activeId, selStart, selEnd };
  }

  function restoreDraft(draft) {
    if (!draft?.values) return;
    for (const id of DRAFT_FIELD_IDS) {
      if (!(id in draft.values)) continue;
      const node = document.getElementById(id);
      if (node && "value" in node) node.value = draft.values[id];
    }
    if (draft.activeId) {
      const active = document.getElementById(draft.activeId);
      if (active && typeof active.focus === "function") {
        active.focus();
        if (draft.selStart !== null && typeof active.setSelectionRange === "function") {
          try { active.setSelectionRange(draft.selStart, draft.selEnd ?? draft.selStart); } catch (_) {}
        }
      }
    }
    checkAiFormDirty();
  }

  return {
    isAiModelReady,
    renderAiModelCard,
    updateAiModelCardInPlace,
    updateAiModelCardChrome,
    captureDraft,
    restoreDraft,
    openAiConfigCard,
    loadAiConfig,
    renderAiConfigStatus,
    bindEvents,
    handleClick,
  };
}
