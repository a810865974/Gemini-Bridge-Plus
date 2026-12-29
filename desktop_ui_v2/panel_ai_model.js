const endpoints = {
  openai: "https://api.openai.com/v1",
  gemini: "https://generativelanguage.googleapis.com/v1beta",
  ollama: "http://127.0.0.1:11434/v1",
};
const settings = {
  "ai-scout-read-mode": "scoutReadMode",
  "ai-scout-audit-mode": "scoutAuditMode",
  "ai-timeout-seconds": "timeoutSeconds",
  "ai-model-master": "enabled",
};

export function createAiModelPanel({
  state, dispatch, t, toast, esc, chevronSvg, getTokenPolicy, onCardUpdated,
}) {
  const byId = id => document.getElementById(id);
  const active = () => state.aiConfig?.profiles?.find(p => p.id === state.aiConfig.activeProfileId);
  const isAiModelReady = () => Boolean(state.aiConfig?.verified ?? state.hub?.ai_model_verified);
  const label = p => p.name || p.model || p.id;
  let revision = 0;
  let pending = false;
  let menuOpen = false;

  function setMenuOpen(open) {
    menuOpen = Boolean(open);
    const wrap = byId("ai-profile-dropdown");
    const trigger = byId("ai-profile-select");
    if (wrap) wrap.classList.toggle("is-open", menuOpen);
    if (trigger) trigger.setAttribute("aria-expanded", menuOpen ? "true" : "false");
  }

  function options(items, selected) {
    return items.map(([value, text]) =>
      `<option value="${esc(String(value))}" ${value === selected ? "selected" : ""}>${esc(text)}</option>`
    ).join("");
  }

  function renderControls(policy) {
    const cfg = state.aiConfig || {};
    const ready = isAiModelReady();
    const enabled = cfg.enabled !== false;
    const timeout = window.gbLabels.normalizeAiTimeoutSeconds(cfg.timeoutSeconds);
    const profileList = cfg.profiles || [];
    const activeProfile = active();
    const profileText = p => label(p) + (p.verified ? "" : " · " + t("ai.unverifiedPill"));
    const activeText = activeProfile ? profileText(activeProfile) : "—";
    const select = (id, title, items, value, tip) => `
      <label class="me-gw-field" data-gb-tip="${esc(tip)}">
        <span>${esc(t(title))}</span>
        <select class="input input-sm" id="${id}" data-gb-tip="${esc(tip)}" ${pending ? "disabled" : ""}>
          ${options(items, value)}
        </select>
      </label>`;
    const editSvg = '<svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M11.6 2.4a1.6 1.6 0 0 1 2.2 2.2L5.5 12.9l-3 .8.8-3 8.3-8.3Z"/></svg>';
    const caretSvg = '<svg class="ai-profile-caret" viewBox="0 0 10 6" width="8" height="5" fill="currentColor" aria-hidden="true"><path d="M0 0h10L5 6z"/></svg>';
    const profileMenuItems = profileList.map(p => {
      const isActive = p.id === cfg.activeProfileId;
      return `<div class="ai-profile-item${isActive ? " is-active" : ""}" role="option" aria-selected="${isActive ? "true" : "false"}">
        <button type="button" class="ai-edit-icon ai-profile-item-edit" data-ai-edit-profile="${esc(p.id)}" aria-label="${esc(t("ai.editTitle"))}" data-gb-tip="${esc(t("ai.editTitle"))}" ${pending ? "disabled" : ""}>${editSvg}</button>
        <button type="button" class="ai-profile-item-btn" data-ai-select-profile="${esc(p.id)}" ${pending ? "disabled" : ""}>
          <span class="ai-profile-item-name">${esc(profileText(p))}</span>
          ${isActive ? '<span class="ai-profile-check" aria-hidden="true">✓</span>' : ""}
        </button>
      </div>`;
    }).join("");
    const profileField = `
      <div class="me-gw-field" data-gb-tip="${esc(t("ai.profileTip"))}">
        <span>${esc(t("ai.profile"))}</span>
        <div class="ai-profile-dropdown" id="ai-profile-dropdown">
          <div class="input input-sm ai-profile-combo">
            <button type="button" class="ai-edit-icon" id="ai-edit" aria-label="${esc(t("ai.editTitle"))}" data-gb-tip="${esc(t("ai.editTitle"))}" ${activeProfile && !pending ? "" : "disabled"}>${editSvg}</button>
            <button type="button" class="ai-profile-trigger" id="ai-profile-select" aria-haspopup="listbox" aria-expanded="false" data-gb-tip="${esc(t("ai.profileTip"))}" ${pending ? "disabled" : ""}>
              <span class="ai-profile-label">${esc(activeText)}</span>
              ${caretSvg}
            </button>
          </div>
          <div class="ai-profile-menu" role="listbox" aria-label="${esc(t("ai.profile"))}">
            ${profileMenuItems}
            <button type="button" class="ai-profile-item ai-profile-add" data-ai-add-profile="1" role="option" ${pending ? "disabled" : ""}>${esc(t("ai.addOption"))}</button>
          </div>
        </div>
      </div>`;
    function scout(kind, mode = "smart") {
      const prompt = mode === "off" ? t("ai." + kind + "Off") : cfg.scoutPrompts?.[kind]?.[mode] || "";
      const tip = ready && enabled ? prompt : [prompt, t("ai.inactive")].filter(Boolean).join("\n\n");
      return select("ai-scout-" + kind + "-mode", "ai." + kind, [
        ["smart", t("ai.smart")], ["all", t("ai." + kind + "All")], ["off", t("ai.off")],
      ], mode, tip);
    }
    const features = ["hudCardTitle", "hudChatSummary", "diffSemanticDigest", "flashLogDistill"];
    const featureSelects = features.map(key => {
      const independent = key === "hudCardTitle" || key === "hudChatSummary";
      const paused = !enabled || (!independent && !policy.enabled);
      const tip = (ready ? "" : t("plugins.needAiModelBadge") + "\n") + t("plugins." + key + "Tip");
      const val = ready && policy[key] ? "on" : "off";
      return `<label class="me-gw-field${paused || !ready ? " is-paused" : ""}" data-gb-tip="${esc(tip)}">
        <span>${esc(t("ai." + key))}</span>
        <select class="input input-sm" data-token-policy-key="${key}" data-gb-tip="${esc(tip)}" ${ready ? "" : "disabled"}>
          ${options([["on", t("ai.on")], ["off", t("ai.off")]], val)}
        </select>
      </label>`;
    }).join("");
    return `<div class="me-web-sub"><div class="me-gw-grid me-cli-grid ai-cli-grid">
      ${profileField}
      ${scout("read", cfg.scoutReadMode)}
      ${scout("audit", cfg.scoutAuditMode)}
      ${select("ai-timeout-seconds", "ai.timeout", [[0, t("settings.unlimited")], [10, "10s"], [20, "20s"], [30, "30s"]], timeout, t("ai.timeoutTip"))}
    </div><div class="me-gw-grid me-cli-grid ai-cli-grid ai-cli-grid-sub">${featureSelects}</div></div>`;
  }

  function renderAiModelCard(policy) {
    const enabled = state.aiConfig?.enabled !== false;
    const ready = isAiModelReady();
    const profile = active();
    const model = profile ? label(profile) : state.aiConfig?.model || "LLM";
    return `<details class="me-engine-card" id="ai-review-card" ${state.aiModelExpanded ? "open" : ""}>
      <summary class="me-engine-summary">
        <span class="me-engine-summary-left">
          <span class="gb-chevron-wrap" aria-hidden="true">${chevronSvg}</span>
          <span class="me-engine-name" data-gb-tip="${esc(t("ai.titleTip"))}">${esc(t("ai.title"))}</span>
          <span class="pill ${enabled ? "ok" : ""}">${esc(t(enabled ? "ai.enabled" : "ai.disabled"))}</span>
          <span class="pill ${ready ? "ok" : "warn"}" data-gb-tip="${esc(model)}">${esc(ready ? t("ai.verifiedPill", { model }) : t("ai.unverifiedPill"))}</span>
        </span>
        <label class="toggle-switch toggle-switch-sm" data-gb-tip="${esc(t(enabled ? "ai.disableTip" : "ai.enableTip"))}">
          <input type="checkbox" id="ai-model-master" data-ai-model-master="1" aria-label="${esc(t("ai.title"))}" ${enabled ? "checked" : ""} ${pending ? "disabled" : ""}>
          <span class="toggle-slider"></span>
        </label>
      </summary>
      <div class="me-engine-body">${renderControls(policy)}</div>
    </details>`;
  }

  // The editor lives outside the hub. Only card focus and expansion need restoring.
  function captureDraft() {
    const card = byId("ai-review-card");
    if (!card) return null;
    state.aiModelExpanded = window.collapseAnim?.isOpen?.(card) ?? card.open;
    return card.contains(document.activeElement) ? document.activeElement.id : "";
  }

  function restoreDraft(focus) {
    if (focus) byId(focus)?.focus({ preventScroll: true });
  }

  function bindSummaryToggle() {
    const toggle = byId("ai-review-card")?.querySelector(".me-engine-summary .toggle-switch");
    if (!toggle || toggle.dataset.stopBound) return;
    toggle.dataset.stopBound = "1";
    toggle.addEventListener("click", ev => ev.stopPropagation());
    toggle.addEventListener("keydown", ev => {
      if (ev.key === " " || ev.key === "Enter") ev.stopPropagation();
    });
  }

  function renderAiConfigStatus() {
    const card = byId("ai-review-card");
    if (!card) return;
    menuOpen = false;
    const focus = captureDraft();
    card.outerHTML = renderAiModelCard(getTokenPolicy());
    bindSummaryToggle();
    restoreDraft(focus);
  }

  function sync(cfg) {
    revision++;
    state.aiConfig = cfg;
    state.aiConfigLoaded = true;
    state.aiConfigDirty = false;
    if (!pending) renderAiConfigStatus();
    onCardUpdated?.();
  }

  async function loadAiConfig() {
    const before = revision;
    const res = await dispatch("review.config.get");
    if (before === revision && res.ok && res.data) sync(res.data.config || res.data);
  }

  async function request(action, config, fallback) {
    const res = await dispatch(action, { config });
    if (!res.ok || !res.data) throw new Error(res.error?.message || res.error || t(fallback));
    return res.data;
  }

  async function save(config) {
    const data = await request("review.config.save", config, "ai.saveFailed");
    if (data.ok === false) throw new Error(data.error || t("ai.saveFailed"));
    sync(data.config || data);
  }

  async function applySetting(key, value, focusId) {
    pending = true;
    for (const id of [...Object.keys(settings), "ai-profile-select", "ai-edit"]) {
      if (byId(id)) byId(id).disabled = true;
    }
    try {
      await save({ [key]: value });
      if (key === "enabled") toast(t(value ? "ai.enabledToast" : "ai.disabledToast"));
    } catch (err) {
      toast(err.message, true);
    } finally {
      pending = false;
      renderAiConfigStatus();
      if (document.activeElement === document.body) restoreDraft(focusId);
    }
  }

  function bindEvents() {
    document.addEventListener("toggle", e => {
      if (e.target === byId("ai-review-card")) {
        state.aiModelExpanded = e.target.open;
        if (!e.target.open && menuOpen) setMenuOpen(false);
      }
    }, true);
    document.addEventListener("click", e => {
      if (menuOpen && !e.target.closest("#ai-profile-dropdown")) setMenuOpen(false);
    });
    document.addEventListener("keydown", e => {
      if (e.key === "Escape" && menuOpen) {
        setMenuOpen(false);
        byId("ai-profile-select")?.focus({ preventScroll: true });
      }
    });
    document.addEventListener("change", async ({ target }) => {
      if (!Object.hasOwn(settings, target.id) || pending) return;
      const key = settings[target.id];
      const value = key === "enabled" ? target.checked : key === "timeoutSeconds" ? Number(target.value) : target.value;
      await applySetting(key, value, target.id);
    });
  }

  function handleClick(e, next) {
    if (e.target.closest("#ai-edit")) {
      e.preventDefault();
      setMenuOpen(false);
      if (active() && !pending) openEditor(active());
      return;
    }
    const editItem = e.target.closest("[data-ai-edit-profile]");
    if (editItem) {
      e.preventDefault();
      setMenuOpen(false);
      const prof = state.aiConfig?.profiles?.find(p => p.id === editItem.dataset.aiEditProfile);
      if (prof && !pending) openEditor(prof);
      return;
    }
    if (e.target.closest("[data-ai-add-profile]")) {
      e.preventDefault();
      setMenuOpen(false);
      if (!pending) openEditor();
      return;
    }
    const selectItem = e.target.closest("[data-ai-select-profile]");
    if (selectItem) {
      e.preventDefault();
      setMenuOpen(false);
      const pid = selectItem.dataset.aiSelectProfile;
      if (!pending && pid && pid !== state.aiConfig?.activeProfileId) {
        applySetting("activeProfileId", pid, "ai-profile-select");
      }
      return;
    }
    if (e.target.closest("#ai-profile-select")) {
      e.preventDefault();
      if (!pending) setMenuOpen(!byId("ai-profile-dropdown")?.classList.contains("is-open"));
      return;
    }
    return next?.(e) ?? false;
  }

  function editorHtml(profile) {
    const provider = profile?.provider || "openai";
    const field = (key, control) => `<div class="field">
      <label for="ai-modal-${key}" data-gb-tip="${esc(t("ai." + key + "Tip"))}">${esc(t("ai." + key))}</label>
      ${control}</div>`;
    const button = (id, key, style = "secondary") =>
      `<button type="button" class="btn btn-sm btn-${style}" id="ai-modal-${id}">${esc(t("ai." + key))}</button>`;
    return `<section class="gb-modal-card" role="dialog" aria-modal="true" aria-labelledby="ai-modal-title">
      <div class="gb-modal-head"><h3 id="ai-modal-title">${esc(t(profile ? "ai.editTitle" : "ai.addTitle"))}</h3></div>
      <div class="gb-modal-body ai-editor">
        <div class="ai-cfg-grid">
          ${field("name", `<input class="input" id="ai-modal-name" placeholder="${esc(t("ai.nameTip"))}" value="${esc(profile?.name || "")}">`)}
          ${field("provider", `<select class="input" id="ai-modal-provider">${options([
            ["openai", t("ai.providerOpenai")], ["gemini", t("ai.providerGemini")], ["ollama", t("ai.providerOllama")],
          ], provider)}</select>`)}
        </div>
        ${field("baseUrl", `<input class="input" id="ai-modal-baseUrl" value="${esc(profile?.baseUrl || endpoints[provider])}">`)}
        ${field("apiKey", `<div class="ai-inline">
          <input class="input" type="password" autocomplete="new-password" id="ai-modal-apiKey">
          ${button("clear", "clearKey", "danger-soft")}</div>`)}
        ${field("model", `<div class="ai-inline">
          <input class="input" id="ai-modal-model" list="ai-modal-models-list" value="${esc(profile?.model || "")}">
          <datalist id="ai-modal-models-list"></datalist>
          ${button("fetch", "fetch")}</div>
          <select class="input input-sm hidden" id="ai-modal-options" aria-label="${esc(t("ai.choose"))}"></select>`)}
        <div class="small muted">${esc(t("ai.testHint"))}</div>
        <div class="small muted" role="status" id="ai-modal-status"></div>
        <div class="card-foot">
          ${button("save", "save", "primary")}
          ${button("test", "test")}
          ${profile && state.aiConfig.profiles.length > 1 ? button("delete", "delete", "danger-soft") : ""}
          ${button("cancel", "cancel")}
        </div>
      </div>
    </section>`;
  }

  function openEditor(profile) {
    const id = profile?.id || Array.from(crypto.getRandomValues(new Uint8Array(16)),
      byte => byte.toString(16).padStart(2, "0")).join("");
    const modal = document.createElement("div");
    modal.className = "gb-modal-backdrop";
    modal.innerHTML = editorHtml(profile);
    document.body.append(modal);
    const el = key => modal.querySelector("#ai-modal-" + key);
    const key = el("apiKey");
    const model = el("model");
    const choices = el("options");
    const status = el("status");
    let provider = el("provider").value;
    let clearKey = false;
    let fetching = false;
    let busy = false;
    let closed = false;
    let sourceVersion = 0;

    function showKey(saved) {
      clearKey = false;
      key.value = "";
      key.placeholder = saved?.hasApiKey ? saved.apiKeyMasked || "••••" : "";
      el("clear").classList.toggle("hidden", !saved?.hasApiKey);
    }
    showKey(profile);

    function close() {
      if (closed) return;
      closed = true;
      document.removeEventListener("keydown", keyboard, true);
      modal.classList.remove("is-open");
      modal.inert = true;
      key.value = "";
      (byId(profile ? "ai-edit" : "ai-profile-select"))?.focus({ preventScroll: true });
      Promise.allSettled(modal.getAnimations({ subtree: true }).map(a => a.finished)).then(() => modal.remove());
    }
    function keyboard(event) {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        close();
      } else if (event.key === "Tab") {
        const nodes = [...modal.querySelectorAll("button, input, select")].filter(n => !n.disabled && n.offsetWidth);
        const first = nodes[0], last = nodes.at(-1);
        if (!nodes.includes(document.activeElement) || document.activeElement === (event.shiftKey ? first : last)) {
          event.preventDefault();
          (event.shiftKey ? last : first)?.focus();
        }
      }
    }
    document.addEventListener("keydown", keyboard, true);
    modal.onclick = e => { if (e.target === modal) close(); };
    el("cancel").onclick = close;
    modal.getBoundingClientRect();
    modal.classList.add("is-open");
    el("name").focus();

    function connection() {
      return {
        provider, baseUrl: el("baseUrl").value.trim(), model: model.value.trim(),
        apiKey: key.value.trim(), clearApiKey: clearKey && !key.value.trim(),
      };
    }

    function resetSource() {
      sourceVersion++;
      choices.classList.add("hidden");
      choices.replaceChildren();
      el("models-list").replaceChildren();
      status.textContent = "";
    }
    el("clear").onclick = () => {
      resetSource();
      clearKey = true;
      key.value = "";
      key.placeholder = t("ai.clearPending");
    };
    el("provider").onchange = event => {
      const url = el("baseUrl");
      if (!url.value.trim() || url.value.trim().replace(/\/+$/, "") === endpoints[provider]) {
        url.value = endpoints[event.target.value];
      }
      provider = event.target.value;
      resetSource();
    };
    key.oninput = el("baseUrl").oninput = resetSource;
    model.oninput = () => {
      choices.value = model.value;
      if (choices.selectedIndex < 0) choices.selectedIndex = 0;
      status.textContent = "";
    };
    choices.onchange = () => {
      if (choices.value) model.value = choices.value;
      model.oninput();
    };

    el("fetch").onclick = async () => {
      resetSource();
      const version = sourceVersion;
      fetching = true;
      el("fetch").disabled = true;
      status.textContent = t("ai.fetching");
      try {
        const data = await request("review.models.list", { profileId: id, ...connection() }, "ai.fetchFailed");
        if (version !== sourceVersion || closed || busy) return;
        if (!data.ok || !data.models?.length) throw new Error(data.error || t("ai.fetchFailed"));
        const items = data.models.map(name => [name, name]);
        el("models-list").innerHTML = options(items);
        choices.innerHTML = options([["", t("ai.choose")], ...items], model.value);
        choices.classList.remove("hidden");
        status.textContent = t("ai.fetched", { count: items.length });
      } catch (err) {
        if (version === sourceVersion && !busy) status.textContent = err.message;
      } finally {
        fetching = false;
        el("fetch").disabled = busy;
      }
    };

    let deleteArmed = false;
    async function submit(action) {
      if (busy) return;
      const fields = connection();
      const item = { id, name: el("name").value.trim() || fields.model, ...fields };
      if (action === "delete" && !deleteArmed) {
        deleteArmed = true;
        status.textContent = t("ai.confirmDelete", { name: label(profile) });
        return;
      }
      deleteArmed = false;
      busy = true;
      sourceVersion++;
      const controls = modal.querySelectorAll("input, select, button:not(#ai-modal-cancel)");
      controls.forEach(node => { node.disabled = true; });
      status.textContent = action === "test" ? t("ai.testing") : "";
      try {
        if (action === "test") {
          const data = await request("review.config.test", { profileId: id, profile: item, ...fields }, "common.connectionFailed");
          if (data.config) sync(data.config);
          if (closed) return;
          const result = data.ok ? t("ai.connected") : data.message || data.error || t("common.connectionFailed");
          status.textContent = result + (data.latencyMs != null ? " · " + data.latencyMs + " ms" : "");
          if (data.ok && data.config) {
            showKey(active());
            el("title").textContent = t("ai.editTitle");
          }
          return;
        }
        await save(action === "delete" ? { deleteProfileId: id } : { profile: item, activeProfileId: id });
        close();
        toast(t("ai.saved"));
      } catch (err) {
        if (closed) toast(err.message, true);
        else status.textContent = err.message;
      } finally {
        busy = false;
        controls.forEach(node => { node.disabled = false; });
        el("fetch").disabled = fetching;
      }
    }
    for (const action of ["save", "test", "delete"]) {
      if (el(action)) el(action).onclick = () => submit(action);
    }
  }

  return { isAiModelReady, renderAiModelCard, captureDraft, restoreDraft, loadAiConfig, renderAiConfigStatus, bindEvents, handleClick };
}
