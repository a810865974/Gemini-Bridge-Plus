// Gemini-Bridge-Plus Widescreen Desktop Console (zero-dependency ES Module)

import { createAiModelPanel } from "./panel_ai_model.js";
import { createApprovalsPanel } from "./panel_approvals.js";
import { createEnginesPanel } from "./panel_engines.js";
import { createHubPanel } from "./panel_hub.js";
import { createTranslator } from "./panel_i18n.js";
import { createOverviewPanel } from "./panel_overview.js";
import { createProjectsPanel } from "./panel_projects.js";
import { createMemoryPanel } from "./panel_memory.js";

const state = {
  view: "overview",
  theme: localStorage.getItem("gb_plus_theme") || "light",
  lang: localStorage.getItem("gb_plus_lang") || "zh-CN",
  desktop: null,
  dashboard: null,
  approvals: [],
  activity: [],
  hub: null,
  discovered: [],
  checkpoints: [],
  cliCheck: null,
  cliChecking: false,
  cliExpanded: false,
  aiConfig: null,
  aiConfigLoaded: false,
  aiConfigDirty: false,
  desktopNotify: true,
  armedApprovalIds: new Set(),
  armedHubRemove: null,
  tokenPolicyExpanded: false,
  aiModelExpanded: false,
  aiConnExpanded: false,
  expandedHubServers: new Set(),
  expandedToolDetails: new Set(),
  selectedProjectId: null,
  selectedConnId: null,
  prefsLoaded: false,
  polling: null,
};

const t = createTranslator(() => state.lang);

const { api, esc, fmtFullTime: formatLocalTime } = window.GBUiCommon;
const dispatch = (op, extra = {}) => window.GBUiCommon.dispatch(op, extra, "Desktop bridge API unavailable");
const toast = (msg, isError = false) => window.GBUiCommon.toast(msg, isError, 3200);

const GB_CHEVRON_SVG = window.GBUiCommon?.CHEVRON_SVG || '<svg class="gb-chevron-svg" data-collapse-caret viewBox="0 0 12 12" aria-hidden="true"><path d="M3 1.8 L10 6 L3 10.2 Z" fill="currentColor"/></svg>';

let _viewSwitchSeq = 0;
let _viewController = new AbortController();

const engines = createEnginesPanel({
  state, dispatch, dispatchBackground, t, toast, esc, chevronSvg: GB_CHEVRON_SVG,
  getViewSignal: () => _viewController.signal,
});
const approvals = createApprovalsPanel({
  state, api, dispatch, t, toast, esc, formatLocalTime, refreshAll,
});
const {
  renderNotifyButton,
  renderApprovals,
  refreshCheckpointsAndActivity,
  renderCheckpoints,
  renderActivity,
} = approvals;
const aiModel = createAiModelPanel({
  state, dispatch, t, toast, esc, chevronSvg: GB_CHEVRON_SVG,
  getTokenPolicy: () => hub.getTokenPolicy(),
  onCardUpdated: () => hub.updateBuiltinPluginCount(),
});
const {
  loadAiConfig,
  renderAiConfigStatus,
} = aiModel;
const hub = createHubPanel({
  state, dispatch, dispatchBackground, t, toast, esc, chevronSvg: GB_CHEVRON_SVG,
  renderMultiEngineCard: engines.renderMultiEngineCard,
  populateMultiEngineModelSelects: engines.populateMultiEngineModelSelects,
  aiModel,
});
const { refreshHub, renderBuiltinPlugins, renderHub } = hub;
const projects = createProjectsPanel({ state, api, dispatch, t, toast, esc, refreshAll });
const { renderProjects } = projects;
const memory = createMemoryPanel({ state, api, dispatch, t, toast, esc });
const overview = createOverviewPanel({
  state, api, dispatch, dispatchBackground, t, toast, esc, formatLocalTime, refreshAll, switchView,
  getViewSignal: () => _viewController.signal,
});
const { renderOverview, renderCliCheck, loadCliCheck } = overview;

function afterViewPaint() {
  return new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
}

async function dispatchBackground(op, extra = {}, { signal, onSnapshot, timeoutMs = 0 } = {}) {
  const cancelled = { ok: false, cancelled: true };
  if (signal?.aborted) return cancelled;
  let stopped = false;
  let timeout;
  let abort;
  let snapshot;
  const stop = new Promise((resolve) => {
    abort = () => resolve(cancelled);
    signal?.addEventListener("abort", abort, { once: true });
    if (timeoutMs > 0) {
      timeout = setTimeout(() => resolve(
        snapshot == null ? { ok: false, timedOut: true } : { ok: true, data: snapshot, timedOut: true }
      ), timeoutMs);
    }
  });
  const poll = async () => {
    let background = "refresh";
    while (!stopped && !signal?.aborted) {
      const res = await dispatch(op, { ...extra, background });
      if (stopped || signal?.aborted) return cancelled;
      if (!res.ok || !res.data || !Object.hasOwn(res.data, "snapshot")) return res;
      if (res.data.snapshot != null) {
        snapshot = res.data.snapshot;
        onSnapshot?.(snapshot, res.data.version);
      }
      if (!res.data.pending) return { ok: true, data: snapshot };
      background = "poll";
      await new Promise((resolve) => setTimeout(resolve, 250));
    }
    return cancelled;
  };
  try {
    return await Promise.race([stop, poll()]);
  } catch (error) {
    return { ok: false, error: { message: error?.message } };
  } finally {
    stopped = true;
    clearTimeout(timeout);
    signal?.removeEventListener("abort", abort);
  }
}

function applyLanguage(lang) {
  state.lang = lang === "en" ? "en" : "zh-CN";
  localStorage.setItem("gb_plus_lang", state.lang);
  document.documentElement.lang = state.lang;
  document.querySelectorAll("[data-i18n]").forEach((el) => {
    const key = el.getAttribute("data-i18n");
    if (key) el.textContent = t(key);
  });
  document.querySelectorAll("[data-i18n-title]").forEach((el) => {
    el.title = t(el.dataset.i18nTitle);
  });
  document.querySelectorAll("[data-i18n-aria-label]").forEach((el) => {
    el.setAttribute("aria-label", t(el.dataset.i18nAriaLabel));
  });
  document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
    const key = el.getAttribute("data-i18n-placeholder");
    if (key) el.setAttribute("placeholder", t(key));
  });
  document.querySelectorAll("[data-lang-chip]").forEach((chip) => {
    chip.classList.toggle("active", chip.dataset.langChip === state.lang);
  });
  renderRail();
  renderHudButton();
  renderOverview();
  renderApprovals();
  renderNotifyButton();
  renderAiConfigStatus();
  renderProjects();
  if (state.view === "memory") memory.refreshLive();
  renderHub();
  renderCheckpoints();
  renderActivity();
  renderCliCheck();
  if (lastConsoleSettings) syncSettingsPills(lastConsoleSettings);
}

function applyTheme(theme) {
  state.theme = ["light", "sage", "dark"].includes(theme) ? theme : "light";
  localStorage.setItem("gb_plus_theme", state.theme);
  if (state.theme === "light") {
    document.documentElement.removeAttribute("data-theme");
  } else {
    document.documentElement.setAttribute("data-theme", state.theme);
  }
  document.querySelectorAll(".theme-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.theme === state.theme);
  });
}

function loadPluginView() {
  hub.loadBuiltinPlugins();
  refreshHub();
  if (!state.aiConfigLoaded) loadAiConfig();
  if (!state.meConfig) engines.loadMultiEngineConfig();
  if (state.meExpanded && !state.meModels) engines.loadMultiEngineModels();
}

function renderActiveView(view) {
  if (view === "overview") renderOverview();
  else if (view === "approvals") renderApprovals();
  else if (view === "projects") renderProjects();
  else if (view === "plugins") {
    if (state.hub) renderHub();
    else renderBuiltinPlugins();
  }
}

function switchView(view, locate) {
  const seq = ++_viewSwitchSeq;
  if (state.view !== view) {
    _viewController.abort();
    _viewController = new AbortController();
  }
  state.view = view;
  if (view !== "plugins") hub.cancelHubRefresh?.();
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === view);
  });
  document.querySelectorAll(".view").forEach((sec) => {
    sec.classList.toggle("active", sec.id === `view-${view}`);
  });
  if (view === "memory") return locate && typeof locate === "object" ? memory.locate(locate) : memory.refresh();
  afterViewPaint().then(() => {
    if (seq !== _viewSwitchSeq || state.view !== view) return;
    renderActiveView(view);
    if (view === "plugins") {
      loadPluginView();
    } else if (view === "approvals" && !state.aiConfigLoaded) {
      loadAiConfig();
    } else if (view === "checkpoints") {
      refreshCheckpointsAndActivity();
    } else if (view === "settings") {
      loadConsoleSettings({ silent: false });
      if (!state.cliCheck && !state.cliChecking) loadCliCheck(false);
    }
  });
}

let consoleSettingsWrite = Promise.resolve();
let themeRevision = 0;
let animRevision = 0;
let consoleSettingsWriteVersion = 0;
let consoleSettingsReadSeq = 0;
let lastConsoleSettings = null;

const ANIM_FIELD_MAP = [
  ["set-anim-enter", "enterMs"],
  ["set-anim-drawer", "drawerMs"],
  ["set-anim-view", "viewMs"],
  ["set-anim-morph", "morphMs"],
  ["set-anim-stagger", "staggerMs"],
  ["set-anim-load-delay", "loadDelayMs"],
];

function syncAnimSettingsUi(prefs, { skipFocused = false } = {}) {
  const p = prefs || window.GBUiCommon?.readAnimPrefs?.();
  if (!p) return;
  for (const [id, key] of ANIM_FIELD_MAP) {
    const el = document.getElementById(id);
    if (el && (!skipFocused || document.activeElement !== el)) el.value = String(p[key]);
  }
}

function syncSettingsPills(res) {
  if (!res) return;
  lastConsoleSettings = { ...(lastConsoleSettings || {}), ...res };
  const setTogglePill = (id, on) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.textContent = on ? t("plugins.loaded") : t("plugins.closed");
    el.className = `pill ${on ? "ok" : ""}`.trim();
  };
  const hudItemsPill = document.getElementById("set-hud-summary-items");
  if (hudItemsPill && res.hudMaxItems !== undefined) {
    hudItemsPill.textContent = t("settings.hudTurnsBadge", { count: res.hudMaxItems });
  }
  const hudRatioPill = document.getElementById("set-hud-summary-ratio");
  if (hudRatioPill && res.hudMaxSplitRatio) {
    hudRatioPill.textContent = String(res.hudMaxSplitRatio).replace(":", " : ");
  }
  if ("autoMentionPillVisible" in res) {
    const pillOn = Boolean(res.autoMentionPillVisible);
    setTogglePill("set-am-status-pill", pillOn);
    document.getElementById("settings-am-sub")?.classList.toggle("me-row-disabled", !pillOn);
  }
  if ("autoMentionAllChats" in res) {
    document.getElementById("set-am-all-pill")?.classList.toggle("hidden", !res.autoMentionAllChats);
  }
  const amPrefixPill = document.getElementById("set-am-prefix-pill");
  if (amPrefixPill && res.autoMentionPrefix) {
    amPrefixPill.textContent = `@${res.autoMentionPrefix}`;
  }
  if ("skipSessionTicket" in res) setTogglePill("set-skip-ticket-pill", Boolean(res.skipSessionTicket));
}

async function loadConsoleSettings({ applySavedTheme = false, silent = true } = {}) {
  const bridge = api();
  if (!bridge || !bridge.get_console_settings) return;
  const revision = themeRevision;
  const animRev = animRevision;
  const readSeq = ++consoleSettingsReadSeq;
  const writeVer = consoleSettingsWriteVersion;
  const fallbackErrMsg = () => (String(state.lang || "").startsWith("en") ? "Failed to load settings" : "加载设置失败");
  try {
    await consoleSettingsWrite;
    const res = await bridge.get_console_settings();
    if (!res || !res.ok) {
      console.error("loadConsoleSettings failed", res?.error || res);
      if (!silent && readSeq === consoleSettingsReadSeq) {
        toast(res?.error || fallbackErrMsg(), true);
      }
      return;
    }
    if (readSeq !== consoleSettingsReadSeq || writeVer !== consoleSettingsWriteVersion) return;
    if (applySavedTheme && revision === themeRevision && res.theme) applyTheme(res.theme);
    if (animRev === animRevision && res.animationPrefs && typeof res.animationPrefs === "object") {
      const savedAnim = window.GBUiCommon?.saveAnimPrefs?.(res.animationPrefs, { persist: false });
      syncAnimSettingsUi(savedAnim, { skipFocused: true });
    }
    const maxEl = document.getElementById("set-hud-max-items");
    const ratioEl = document.getElementById("set-hud-max-ratio");
    const skipTicketEl = document.getElementById("set-skip-session-ticket");
    const amPillEl = document.getElementById("set-auto-mention-pill");
    const amAllEl = document.getElementById("set-auto-mention-all");
    const amPrefixEl = document.getElementById("set-auto-mention-prefix");
    const checkpointEl = document.getElementById("set-checkpoint-max-count");
    if (checkpointEl && document.activeElement !== checkpointEl && res.checkpointMaxCount !== undefined) {
      checkpointEl.value = String(res.checkpointMaxCount);
    }
    if (maxEl && document.activeElement !== maxEl) {
      maxEl.value = String(res.hudMaxItems);
    }
    if (ratioEl && document.activeElement !== ratioEl) {
      ratioEl.value = String(res.hudMaxSplitRatio || "3:1");
    }
    if (skipTicketEl && document.activeElement !== skipTicketEl) {
      skipTicketEl.checked = Boolean(res.skipSessionTicket);
    }
    if (amPillEl && document.activeElement !== amPillEl && "autoMentionPillVisible" in res) {
      amPillEl.checked = Boolean(res.autoMentionPillVisible);
    }
    if (amAllEl && document.activeElement !== amAllEl && "autoMentionAllChats" in res) {
      amAllEl.value = res.autoMentionAllChats ? "all" : "current";
    }
    if (amPrefixEl && document.activeElement !== amPrefixEl && "autoMentionPrefix" in res) {
      amPrefixEl.value = String(res.autoMentionPrefix || "ArcPilot");
    }
    syncSettingsPills(res);
  } catch (err) {
    console.error("loadConsoleSettings failed", err);
    if (!silent && readSeq === consoleSettingsReadSeq) {
      toast(err?.message || fallbackErrMsg(), true);
    }
  }
}

async function saveConsoleSettings(patch) {
  const bridge = api();
  if (!bridge || !bridge.save_console_settings) return;
  consoleSettingsWriteVersion++;
  try {
    const write = consoleSettingsWrite.then(() => bridge.save_console_settings(patch));
    consoleSettingsWrite = write.catch(() => {});
    const res = await write;
    if (!res || !res.ok) {
      toast(res?.error || t("settings.saveFailed"), true);
      return;
    }
    if ("theme" in patch) return;
    const maxEl = document.getElementById("set-hud-max-items");
    const ratioEl = document.getElementById("set-hud-max-ratio");
    const skipTicketEl = document.getElementById("set-skip-session-ticket");
    const amPillEl = document.getElementById("set-auto-mention-pill");
    const amAllEl = document.getElementById("set-auto-mention-all");
    const amPrefixEl = document.getElementById("set-auto-mention-prefix");
    const checkpointEl = document.getElementById("set-checkpoint-max-count");
    if (checkpointEl && "checkpointMaxCount" in patch && res.checkpointMaxCount !== undefined) {
      checkpointEl.value = String(res.checkpointMaxCount);
    }
    if (maxEl && "hudMaxItems" in patch && res.hudMaxItems !== undefined) {
      maxEl.value = String(res.hudMaxItems);
    }
    if (ratioEl && "hudMaxSplitRatio" in patch && res.hudMaxSplitRatio) ratioEl.value = String(res.hudMaxSplitRatio);
    if (skipTicketEl && "skipSessionTicket" in patch) skipTicketEl.checked = Boolean(res.skipSessionTicket);
    if (amPillEl && "autoMentionPillVisible" in patch) amPillEl.checked = Boolean(res.autoMentionPillVisible);
    if (amAllEl && "autoMentionAllChats" in patch) amAllEl.value = res.autoMentionAllChats ? "all" : "current";
    if (amPrefixEl && "autoMentionPrefix" in patch && res.autoMentionPrefix) amPrefixEl.value = String(res.autoMentionPrefix);
    syncSettingsPills(res);
    toast(t("settings.saved"));
  } catch (err) {
    toast(err?.message || t("settings.saveFailed"), true);
  }
}

// Desktop callbacks invoked by Python desktop_ui.py
window.__geminiBridgeDesktopFocusMemory = (projectId, locate) => {
  memory.selectProject(projectId);
  return switchView("memory", locate);
};
window.__geminiBridgeDesktopFocusApprovals = () => {
  switchView("approvals");
  refreshAll();
};
window.__geminiBridgeDesktopSyncPin = (pinned) => {
  const btn = document.getElementById("btn-pin");
  if (btn) {
    btn.classList.toggle("active-pin", !!pinned);
    btn.textContent = pinned ? t("rail.pinned") : t("rail.pin");
  }
};

let _refreshInFlight = false;

async function refreshAll() {
  const bridge = api();
  if (!bridge || _refreshInFlight) return;
  _refreshInFlight = true;
  try {
    const [desk, dashRes, appRes, hudSt] = await Promise.all([
      bridge.get_desktop_info(),
      dispatch("dashboard.get"),
      dispatch("approvals.list"),
      bridge.hud_state ? bridge.hud_state() : Promise.resolve(null),
    ]);
    state.desktop = desk;
    state.hudState = hudSt;
    if (desk && desk.prefs && typeof desk.prefs.desktopNotify === "boolean") {
      state.desktopNotify = desk.prefs.desktopNotify;
    }
    if (dashRes.ok) state.dashboard = dashRes.data;
    if (appRes.ok) state.approvals = appRes.data.items || [];
    renderRail();
    renderHudButton();
    renderNotifyButton();
    if (state.view === "overview") renderOverview();
    else if (state.view === "approvals") renderApprovals();
    else if (state.view === "projects") renderProjects();
    else if (state.view === "plugins") renderBuiltinPlugins();
    else if (state.view === "checkpoints") await refreshCheckpointsAndActivity();
  } catch (err) {
    console.error("refreshAll failed", err);
  } finally {
    _refreshInFlight = false;
  }
}

function renderHudButton() {
  const dot = document.getElementById("hud-btn-dot");
  const label = document.getElementById("hud-btn-label");
  const btn = document.getElementById("btn-open-hud");
  if (!dot || !label || !btn) return;
  const st = state.hudState || {};
  if (st.open && st.minimized) {
    dot.style.background = "#d97706";
    label.textContent = st.minimizedByTarget
      ? t("hud.minimizedWithHost")
      : t("hud.minimized");
    btn.title = t("hud.restoreTip");
  } else if (st.open) {
    dot.style.background = "#16a34a";
    label.textContent = t("hud.opened");
    btn.title = t("hud.focusTip");
  } else {
    dot.style.background = "var(--muted)";
    label.textContent = t("overview.openHud");
    btn.title = t("hud.openTip");
  }
}

function renderRail() {
  const desk = state.desktop || {};
  const lc = desk.lifecycle || "stopped";
  const dot = document.getElementById("rail-dot");
  const txt = document.getElementById("rail-status-text");
  dot.className = "dot " + (lc === "running" ? "ok" : lc === "starting" ? "warn" : lc === "error" ? "err" : "");
  const labels = {
    running: t("status.running"),
    starting: t("status.starting"),
    stopping: t("status.stopping"),
    stopped: t("status.stopped"),
    error: t("status.error"),
  };
  txt.textContent = labels[lc] || lc;

  const badge = document.getElementById("nav-badge-approvals");
  const pending = state.approvals.filter((x) => x.status === "pending").length;
  badge.textContent = String(pending);
  badge.classList.toggle("hidden", pending === 0);

  window.__geminiBridgeDesktopSyncPin(!!desk.alwaysOnTop);
}

function bindEvents() {
  document.getElementById("main-nav").addEventListener("click", (e) => {
    const btn = e.target.closest(".nav-item");
    if (btn && btn.dataset.view) switchView(btn.dataset.view);
  });

  document.querySelectorAll(".theme-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      themeRevision++;
      applyTheme(btn.dataset.theme);
      saveConsoleSettings({ theme: state.theme });
    });
  });
  window.addEventListener("storage", (event) => {
    if (event.key === "gb_plus_theme") {
      themeRevision++;
      applyTheme(localStorage.getItem("gb_plus_theme"));
    } else if (event.key === "gb_plus_anim_prefs") {
      animRevision++;
      syncAnimSettingsUi(null, { skipFocused: true });
    }
  });

  const openHudBtn = document.getElementById("btn-open-hud");
  if (openHudBtn) {
    openHudBtn.addEventListener("click", async () => {
      const bridge = api();
      if (!bridge || !bridge.open_hud) return toast(t("hud.unavailable"), true);
      const res = await bridge.open_hud();
      if (!res.ok) toast(res.error || t("hud.openFailed"), true);
      if (bridge.hud_state) {
        state.hudState = await bridge.hud_state();
        renderHudButton();
      }
    });
  }

  document.getElementById("btn-pin").addEventListener("click", async () => {
    const bridge = api();
    if (!bridge) return;
    const next = !(state.desktop && state.desktop.alwaysOnTop);
    const res = await bridge.set_always_on_top(next);
    if (res.ok) {
      if (state.desktop) state.desktop.alwaysOnTop = res.alwaysOnTop;
      window.__geminiBridgeDesktopSyncPin(res.alwaysOnTop);
    }
  });

  document.getElementById("btn-lang").addEventListener("click", async (e) => {
    const chip = e.target.closest("[data-lang-chip]");
    const next = chip ? (chip.dataset.langChip === "en" ? "en" : "zh-CN") : (state.lang === "zh-CN" ? "en" : "zh-CN");
    if (next === state.lang && chip) return;
    applyLanguage(next);
    const res = await dispatch("prefs.setLanguage", { lang: next });
    if (res.ok) {
      toast(t("settings.languageChanged"));
    }
  });

  for (const [cardId, headId, drawerId] of [
    ["settings-hud-card", "settings-hud-head", "settings-hud-drawer"],
    ["settings-anim-card", "settings-anim-head", "settings-anim-drawer"],
    ["settings-am-card", "settings-am-head", "settings-am-drawer"],
  ]) {
    const cardEl = document.getElementById(cardId);
    const headEl = document.getElementById(headId);
    const drawerEl = document.getElementById(drawerId);
    const toggleFold = () => {
      if (!cardEl || !headEl || !drawerEl) return;
      const next = !cardEl.classList.contains("is-expanded");
      window.collapseAnim?.cancelCollapseScroll?.(cardEl);
      if (!next) {
        window.collapseAnim?.syncCollapseScroll?.(cardEl, drawerEl.getBoundingClientRect().height || 0);
      }
      cardEl.classList.toggle("is-expanded", next);
      headEl.setAttribute("aria-expanded", String(next));
      headEl.querySelector(".me-expand-btn")?.setAttribute("aria-expanded", String(next));
      drawerEl.inert = !next;
    };
    headEl?.addEventListener("click", (e) => {
      if (e.target.closest("label.toggle-switch, input, button:not(.me-expand-btn)")) return;
      toggleFold();
    });
    headEl?.addEventListener("keydown", (e) => {
      if (e.target.closest("label.toggle-switch, input, button:not(.me-expand-btn)")) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        toggleFold();
      }
    });
  }

  const checkpointSelect = document.getElementById("set-checkpoint-max-count");
  checkpointSelect?.addEventListener("change", () => {
    saveConsoleSettings({ checkpointMaxCount: Number(checkpointSelect.value) });
  });

  const maxItemsSelect = document.getElementById("set-hud-max-items");
  maxItemsSelect?.addEventListener("change", () => {
    saveConsoleSettings({ hudMaxItems: Number(maxItemsSelect.value) });
  });

  const maxRatioSelect = document.getElementById("set-hud-max-ratio");
  if (maxRatioSelect) {
    maxRatioSelect.addEventListener("change", () => {
      saveConsoleSettings({ hudMaxSplitRatio: maxRatioSelect.value });
    });
  }

  const skipTicketChk = document.getElementById("set-skip-session-ticket");
  if (skipTicketChk) {
    skipTicketChk.addEventListener("change", () => {
      saveConsoleSettings({ skipSessionTicket: Boolean(skipTicketChk.checked) });
    });
  }

  syncAnimSettingsUi();
  for (const [id, key] of ANIM_FIELD_MAP) {
    const el = document.getElementById(id);
    el?.addEventListener("change", () => {
      animRevision++;
      const raw = String(el.value ?? "").trim();
      const nextVal = raw === "" ? window.GBUiCommon?.ANIM_DEFAULTS?.[key] : Number(raw);
      const saved = window.GBUiCommon?.saveAnimPrefs?.({ [key]: nextVal });
      syncAnimSettingsUi(saved);
    });
  }
  document.getElementById("btn-anim-reset")?.addEventListener("click", () => {
    animRevision++;
    const saved = window.GBUiCommon?.resetAnimPrefs?.();
    syncAnimSettingsUi(saved);
    toast(t("settings.animResetDone"));
  });

  const amPillChk = document.getElementById("set-auto-mention-pill");
  amPillChk?.addEventListener("change", () => {
    saveConsoleSettings({ autoMentionPillVisible: Boolean(amPillChk.checked) });
  });
  const amAllSelect = document.getElementById("set-auto-mention-all");
  amAllSelect?.addEventListener("change", () => {
    saveConsoleSettings({ autoMentionAllChats: amAllSelect.value === "all" });
  });
  const amPrefixInput = document.getElementById("set-auto-mention-prefix");
  if (amPrefixInput) {
    const commitPrefix = () => {
      const val = String(amPrefixInput.value || "").trim().replace(/^@+/, "").trim() || "ArcPilot";
      amPrefixInput.value = val;
      saveConsoleSettings({ autoMentionPrefix: val });
    };
    amPrefixInput.addEventListener("change", commitPrefix);
    amPrefixInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        if (e.isComposing || e.keyCode === 229) return;
        e.preventDefault();
        amPrefixInput.blur();
      }
    });
  }

  overview.bindEvents();

  const btnSettingsCopyGuide = document.getElementById("btn-settings-copy-guide");
  if (btnSettingsCopyGuide) {
    btnSettingsCopyGuide.addEventListener("click", () => {
      engines.copyGeminiCollabGuide(btnSettingsCopyGuide);
    });
  }

  projects.bindEvents();
  approvals.bindEvents();
  aiModel.bindEvents();
  engines.bindEvents();

  document.body.addEventListener("change", (e) => hub.handleChange(e, projects.handleChange));
  hub.bindEvents();

  // Keep the delegated click handlers in their original priority order.
  const clickHandlers = [
    engines.handleClick,
    overview.handleClick,
    approvals.handleApprovalClick,
    projects.handleClick,
    aiModel.handleClick,
    hub.handleClick,
    approvals.handleCheckpointClick,
  ];
  document.body.addEventListener("click", (e) => {
    const dispatchClick = (idx) => {
      if (idx >= clickHandlers.length) return;
      let advanced = false;
      const ret = clickHandlers[idx](e, () => {
        advanced = true;
        dispatchClick(idx + 1);
      });
      if (!advanced && ret === false) dispatchClick(idx + 1);
    };
    dispatchClick(0);
  });
}

let _panelPushTimer = null;
let memoryPushTimer;
window.__gbOnStateChanged = (payload) => {
  const reasons = Array.isArray(payload?.reasons) && payload.reasons.length
    ? payload.reasons
    : (payload?.reason ? [payload.reason] : []);
  const hasMemory = reasons.includes("memory");
  const hasOther = !reasons.length || reasons.some((r) => r !== "memory");
  if (hasMemory) {
    clearTimeout(memoryPushTimer);
    if (!document.hidden && state.view === "memory") {
      memoryPushTimer = setTimeout(() => {
        if (!document.hidden && state.view === "memory") memory.refreshLive();
      }, 80);
    }
  }
  if (!hasOther || _panelPushTimer) return;
  _panelPushTimer = setTimeout(() => {
    _panelPushTimer = null;
    if (!document.hidden) {
      refreshAll();
      if (state.view === "settings") loadConsoleSettings();
    }
  }, 180);
};

function boot() {
  applyTheme(state.theme);
  applyLanguage(state.lang);
  bindEvents();
  const startPolling = () => {
    refreshAll();
    if (state.view === "plugins") loadPluginView();
    loadConsoleSettings({ applySavedTheme: true });
    if (!state.polling) {
      state.polling = setInterval(() => {
        if (!document.hidden) refreshAll();
      }, 10000);
    }
  };
  if (api()) {
    startPolling();
  } else {
    window.addEventListener("pywebviewready", startPolling, { once: true });
  }
}

document.addEventListener("DOMContentLoaded", boot);
