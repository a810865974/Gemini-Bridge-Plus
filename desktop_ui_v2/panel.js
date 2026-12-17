// Gemini-Bridge-Plus Widescreen Desktop Console (zero-dependency ES Module)

import { createApprovalsPanel } from "./panel_approvals.js";
import { createEnginesPanel } from "./panel_engines.js";
import { createHubPanel } from "./panel_hub.js";
import { createTranslator } from "./panel_i18n.js";
import { createOverviewPanel } from "./panel_overview.js";
import { createProjectsPanel } from "./panel_projects.js";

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

function formatLocalTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

const GB_CHEVRON_SVG = `<svg class="gb-chevron-svg" data-collapse-caret viewBox="0 0 12 12" aria-hidden="true"><path d="M3 1.8 L10 6 L3 10.2 Z" fill="currentColor"/></svg>`;

let _viewSwitchSeq = 0;
let _viewController = new AbortController();

const engines = createEnginesPanel({
  state, dispatch, dispatchBackground, t, toast, esc, chevronSvg: GB_CHEVRON_SVG,
  getViewSignal: () => _viewController.signal,
});
const approvals = createApprovalsPanel({
  state, api, dispatch, t, toast, esc, formatLocalTime, refreshAll, switchView,
  renderBuiltinPlugins: () => hub.renderBuiltinPlugins(),
  loadBuiltinPlugins: () => hub.loadBuiltinPlugins(),
});
const {
  openAiConfigCard,
  loadAiConfig,
  renderAiConfigStatus,
  renderNotifyButton,
  renderApprovals,
  refreshCheckpointsAndActivity,
  renderCheckpoints,
  renderActivity,
} = approvals;
const hub = createHubPanel({
  state, dispatch, dispatchBackground, t, toast, esc, chevronSvg: GB_CHEVRON_SVG,
  renderMultiEngineCard: engines.renderMultiEngineCard,
  populateMultiEngineModelSelects: engines.populateMultiEngineModelSelects,
  openAiConfig: openAiConfigCard,
});
const { refreshHub, renderBuiltinPlugins, renderHub } = hub;
const projects = createProjectsPanel({ state, api, dispatch, t, toast, esc, refreshAll });
const { renderProjects } = projects;
const overview = createOverviewPanel({
  state, api, dispatch, dispatchBackground, t, toast, esc, formatLocalTime, refreshAll, switchView,
  getViewSignal: () => _viewController.signal,
});
const { renderOverview, renderCliCheck, loadCliCheck } = overview;

function api() {
  return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
}

async function dispatch(op, extra = {}) {
  const bridge = api();
  if (!bridge) return { ok: false, error: { message: "Desktop bridge API unavailable" } };
  return await bridge.dispatch({ v: 1, op, ...extra });
}

function afterViewPaint() {
  return new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
}

async function dispatchBackground(op, extra = {}, { signal, onSnapshot, timeoutMs = 30000 } = {}) {
  const cancelled = { ok: false, cancelled: true };
  if (signal?.aborted) return cancelled;
  let stopped = false;
  let timeout;
  let abort;
  let snapshot;
  const stop = new Promise((resolve) => {
    abort = () => resolve(cancelled);
    signal?.addEventListener("abort", abort, { once: true });
    timeout = setTimeout(() => resolve(
      snapshot == null ? { ok: false, timedOut: true } : { ok: true, data: snapshot, timedOut: true }
    ), timeoutMs);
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

function toast(msg, isError = false) {
  const wrap = document.getElementById("toast-wrap");
  if (!wrap) return;
  const el = document.createElement("div");
  el.className = "toast" + (isError ? " err" : "");
  el.textContent = msg;
  wrap.appendChild(el);
  setTimeout(() => el.remove(), 3200);
}

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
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
  renderHub();
  renderCheckpoints();
  renderActivity();
  renderCliCheck();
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
  loadLocalSkills();
  if (!state.aiConfigLoaded) loadAiConfig();
  if (!state.meConfig) engines.loadMultiEngineConfig();
  if (state.meExpanded && !state.meModels) engines.loadMultiEngineModels();
}

async function loadLocalSkills() {
  const bridge = api();
  if (!bridge || !bridge.list_local_skills) return;
  try {
    const res = await bridge.list_local_skills();
    if (res && res.ok) {
      state.localSkills = Array.isArray(res.skills) ? res.skills : [];
      renderLocalSkills();
    }
  } catch (err) {
    console.warn("loadLocalSkills failed", err);
  }
}

function renderLocalSkills() {
  const listEl = document.getElementById("skills-list");
  const countEl = document.getElementById("skills-count");
  if (!listEl) return;
  const skills = Array.isArray(state.localSkills) ? state.localSkills : [];
  if (countEl) countEl.textContent = t("plugins.skillsCount", { n: skills.length });
  if (!skills.length) {
    listEl.innerHTML = `<div class="muted small" style="padding:8px 2px;">${esc(t("plugins.skillsEmpty"))}</div>`;
    return;
  }
  const openIds = new Set(
    Array.from(listEl.querySelectorAll("details.skill-item[open]")).map((el) => el.dataset.skillId)
  );
  listEl.innerHTML = skills
    .map((sk) => {
      const mtimeStr = sk.mtime ? new Date(sk.mtime * 1000).toLocaleString() : "";
      const isOpen = openIds.has(sk.id) ? " open" : "";
      return `
        <details class="skill-item" data-skill-id="${esc(sk.id)}"${isOpen}>
          <summary class="skill-item-summary">
            <div class="skill-item-main">
              <span class="gb-chevron-wrap" style="margin-top:3px;" aria-hidden="true">${GB_CHEVRON_SVG}</span>
              <div class="skill-item-meta">
                <div class="skill-item-title">
                  <span>${esc(sk.name || sk.id)}</span>
                  ${mtimeStr ? `<span class="muted small" style="font-weight:400;">${esc(mtimeStr)}</span>` : ""}
                </div>
                ${sk.description ? `<div class="skill-item-desc">${esc(sk.description)}</div>` : ""}
                <div class="skill-item-path">${esc(sk.path || "")}</div>
              </div>
            </div>
            <div class="row-actions" style="flex-shrink:0;">
              <button type="button" class="btn btn-secondary btn-xs" data-skill-copy="${esc(sk.id)}">${esc(t("plugins.skillsCopy"))}</button>
            </div>
          </summary>
          <div class="skill-item-body">
            <textarea class="skill-editor" data-skill-editor="${esc(sk.id)}" spellcheck="false">${esc(sk.content || "")}</textarea>
            <div class="skill-editor-foot">
              <span class="muted small">${esc(t("plugins.skillsEditHint"))}</span>
              <div class="row-actions">
                <button type="button" class="btn btn-ghost btn-xs" data-skill-reset="${esc(sk.id)}">${esc(t("plugins.skillsReset"))}</button>
                <button type="button" class="btn btn-primary btn-xs" data-skill-save="${esc(sk.id)}">${esc(t("plugins.skillsSave"))}</button>
              </div>
            </div>
          </div>
        </details>`;
    })
    .join("");
}

function renderActiveView(view) {
  if (view === "overview") renderOverview();
  else if (view === "approvals") renderApprovals();
  else if (view === "projects") renderProjects();
  else if (view === "plugins") {
    if (state.hub) renderHub();
    else renderBuiltinPlugins();
    renderLocalSkills();
  }
}

function switchView(view) {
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
      loadConsoleSettings();
      if (!state.cliCheck && !state.cliChecking) loadCliCheck(false);
    }
  });
}

function selectMaxItems(select, value) {
  const num = Number(value);
  const normalized = num === 50 ? "50" : (num === 100 ? "100" : (num > 75 ? "100" : (num > 35 ? "50" : "20")));
  select.querySelector("[data-legacy-limit]")?.remove();
  select.value = normalized;
}

let consoleSettingsWrite = Promise.resolve();
let themeRevision = 0;

async function loadConsoleSettings({ applySavedTheme = false } = {}) {
  const bridge = api();
  if (!bridge || !bridge.get_console_settings) return;
  const revision = themeRevision;
  try {
    await consoleSettingsWrite;
    const res = await bridge.get_console_settings();
    if (!res || !res.ok) return;
    if (applySavedTheme && revision === themeRevision && res.theme) applyTheme(res.theme);
    const maxEl = document.getElementById("set-hud-max-items");
    const ratioEl = document.getElementById("set-hud-max-ratio");
    const skipTicketEl = document.getElementById("set-skip-session-ticket");
    if (maxEl && document.activeElement !== maxEl) {
      selectMaxItems(maxEl, res.hudMaxItems);
    }
    if (ratioEl && document.activeElement !== ratioEl) {
      ratioEl.value = String(res.hudMaxSplitRatio || "3:1");
    }
    if (skipTicketEl && document.activeElement !== skipTicketEl) {
      skipTicketEl.checked = Boolean(res.skipSessionTicket);
    }
  } catch (_e) {
    // ignore
  }
}

async function saveConsoleSettings(patch) {
  const bridge = api();
  if (!bridge || !bridge.save_console_settings) return;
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
    if (maxEl && "hudMaxItems" in patch && res.hudMaxItems !== undefined) {
      selectMaxItems(maxEl, res.hudMaxItems);
    }
    if (ratioEl && "hudMaxSplitRatio" in patch && res.hudMaxSplitRatio) ratioEl.value = String(res.hudMaxSplitRatio);
    if (skipTicketEl && "skipSessionTicket" in patch) skipTicketEl.checked = Boolean(res.skipSessionTicket);
    toast(t("settings.saved"));
  } catch (err) {
    toast(err?.message || t("settings.saveFailed"), true);
  }
}

// Desktop callbacks invoked by Python desktop_ui.py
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

  overview.bindEvents();

  const btnSkillsOpenDir = document.getElementById("btn-skills-open-dir");
  if (btnSkillsOpenDir) {
    btnSkillsOpenDir.addEventListener("click", async () => {
      const res = await api().open_skill_folder();
      if (!res.ok) toast(res.error || t("common.openFailed"), true);
    });
  }
  const btnSkillsRefresh = document.getElementById("btn-skills-refresh");
  if (btnSkillsRefresh) {
    btnSkillsRefresh.addEventListener("click", () => loadLocalSkills());
  }
  const skillsListEl = document.getElementById("skills-list");
  if (skillsListEl) {
    skillsListEl.addEventListener("click", async (e) => {
      const copyBtn = e.target.closest("[data-skill-copy]");
      if (copyBtn) {
        e.preventDefault();
        e.stopPropagation();
        const sid = copyBtn.dataset.skillCopy;
        const sk = (state.localSkills || []).find((x) => x.id === sid);
        const editor = skillsListEl.querySelector(`[data-skill-editor="${CSS.escape(sid)}"]`);
        const text = editor ? editor.value : (sk?.content || "");
        if (!text) return;
        try {
          if (navigator.clipboard && navigator.clipboard.writeText) {
            await navigator.clipboard.writeText(text);
          } else if (api()?.copy_text) {
            await api().copy_text(text);
          }
          toast(t("plugins.skillsCopied", { name: sk?.name || sid }));
        } catch {
          toast(t("common.copyFailed"), true);
        }
        return;
      }
      const resetBtn = e.target.closest("[data-skill-reset]");
      if (resetBtn) {
        const sid = resetBtn.dataset.skillReset;
        const sk = (state.localSkills || []).find((x) => x.id === sid);
        const editor = skillsListEl.querySelector(`[data-skill-editor="${CSS.escape(sid)}"]`);
        if (editor && sk) editor.value = sk.content || "";
        return;
      }
      const saveBtn = e.target.closest("[data-skill-save]");
      if (saveBtn) {
        const sid = saveBtn.dataset.skillSave;
        const editor = skillsListEl.querySelector(`[data-skill-editor="${CSS.escape(sid)}"]`);
        if (!editor) return;
        saveBtn.disabled = true;
        try {
          const res = await api().save_local_skill(sid, editor.value);
          if (!res || !res.ok) {
            toast(res?.error || t("plugins.skillsSaveFailed"), true);
            return;
          }
          const sk = (state.localSkills || []).find((x) => x.id === sid);
          if (sk) {
            sk.content = editor.value;
            sk.name = res.name || sk.name;
            sk.description = res.description ?? sk.description;
            sk.mtime = res.mtime || sk.mtime;
          }
          renderLocalSkills();
          toast(t("plugins.skillsSaved", { name: res.name || sid }));
        } finally {
          saveBtn.disabled = false;
        }
      }
    });
  }

  projects.bindEvents();
  approvals.bindEvents();
  engines.bindEvents();

  document.body.addEventListener("change", (e) => hub.handleChange(e, projects.handleChange));
  hub.bindEvents();

  // Keep the delegated click handlers in their original priority order.
  document.body.addEventListener("click", (e) =>
    engines.handleClick(e, (ev) =>
      overview.handleClick(ev, (ev2) =>
        approvals.handleApprovalClick(ev2, (ev3) =>
          projects.handleClick(ev3, (ev4) =>
            hub.handleClick(ev4, approvals.handleCheckpointClick)
          )
        )
      )
    )
  );
}

let _panelPushTimer = null;
window.__gbOnStateChanged = () => {
  if (_panelPushTimer) return;
  _panelPushTimer = setTimeout(() => {
    _panelPushTimer = null;
    if (!document.hidden) refreshAll();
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
