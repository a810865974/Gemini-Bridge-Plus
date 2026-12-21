// Approval queue, AI safety reviewer config, and checkpoints/activity view for desktop_ui_v2

export function createApprovalsPanel({
  state,
  api,
  dispatch,
  t,
  toast,
  esc,
  formatLocalTime,
  refreshAll,
  switchView,
  renderBuiltinPlugins,
  loadBuiltinPlugins,
}) {
  async function openAiConfigCard() {
    state.aiModelExpanded = true;
    state.aiConnExpanded = true;
    switchView("plugins");
    await Promise.all([
      loadAiConfig(),
      typeof loadBuiltinPlugins === "function" ? loadBuiltinPlugins() : Promise.resolve(),
    ]);
    renderBuiltinPlugins();
    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        const aiCard = document.getElementById("ai-review-card");
        if (aiCard) {
          aiCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
      });
    });
  }

  function syncAiModelToHub(cfg) {
    if (!cfg || typeof cfg !== "object") return;
    state.aiConfig = cfg;
    document.getElementById("btn-ai-clear-key")?.classList.toggle("hidden", !cfg.hasApiKey);
    if (!state.aiConfigDirty) {
      const keyEl = document.getElementById("ai-api-key");
      if (keyEl) {
        keyEl.value = "";
        keyEl.placeholder = cfg.hasApiKey ? (cfg.apiKeyMasked || "••••") : "sk-...";
      }
    }
    renderAiConfigStatus();
    if (state.view === "plugins") renderBuiltinPlugins();
  }

  const normalizeAiTimeoutSeconds = (seconds) => {
    if (typeof window !== "undefined" && window.gbLabels?.normalizeAiTimeoutSeconds) {
      return window.gbLabels.normalizeAiTimeoutSeconds(seconds);
    }
    const n = Number(seconds);
    return (!Number.isFinite(n) || n <= 0) ? 0 : Math.round(Math.max(3, Math.min(300, n)));
  };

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
    syncAiModelToHub(cfg);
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

  function renderNotifyButton() {
    const btn = document.getElementById("btn-desktop-notify");
    if (!btn) return;
    btn.classList.toggle("notify-on", !!state.desktopNotify);
    btn.textContent = state.desktopNotify ? t("approvals.notifyOn") : t("approvals.notifyOff");
  }

  function renderApprovals() {
    const el = document.getElementById("approvals-list");
    const pending = state.approvals.filter((x) => x.status === "pending");
    if (!pending.length) {
      el.innerHTML = `<div class="empty-state">${esc(t("approvals.empty"))}</div>`;
      return;
    }
    el.innerHTML = pending
      .map((item) => {
        const rev = item.aiReview || null;
        const revRisk = rev && rev.risk ? rev.risk : "";
        const high = item.risk === "high" || revRisk === "high" || revRisk === "critical";
        const needDouble = Boolean(rev && rev.requireDoubleConfirm);
        const armed = state.armedApprovalIds.has(item.id);
        const opts = (item.allowOptions || [])
          .map(
            (o) =>
              `<button type="button" class="btn btn-secondary btn-sm" data-decide-id="${esc(item.id)}" data-decision="${esc(o.decision)}">${esc(o.label)}</button>`
          )
          .join("");
        const aiHtml = rev
          ? `<div class="ai-review-box risk-${esc(revRisk || "medium")}">
              <div class="ai-review-head">
                <span class="pill ${revRisk === "low" ? "ok" : revRisk === "medium" ? "warn" : "danger"}">${esc(t(`ai.risk.${revRisk}`) || revRisk)}</span>
                ${rev.model ? `<span class="small muted">${esc(window.formatModelLabel({ model: rev.model }))}</span>` : ""}
                ${needDouble ? `<span class="pill danger">${esc(t("ai.doubleConfirmTag"))}</span>` : ""}
                <span>${esc(rev.summary || "")}</span>
              </div>
              ${rev.reason ? `<div class="ai-review-reason">${esc(rev.reason)}</div>` : ""}
            </div>`
          : "";
        return `
        <div class="approval-card ${high ? "high-risk" : ""}">
          <div class="row-title">
            <span>${esc(item.actionLabel || item.action)}</span>
            <span class="pill ${high ? "danger" : ""}">${high ? esc(t("approvals.highRisk")) : esc(item.projectId || "")}</span>
            <span class="muted small">${esc(item.source || "")}</span>
          </div>
          ${aiHtml}
          ${item.impact ? `<div class="small muted">${esc(item.impact)}</div>` : ""}
          ${item.command ? `<pre class="code-block">$ ${esc(item.command)}${item.cwd ? `\n# cwd: ${esc(item.cwd)}` : ""}</pre>` : ""}
          ${item.targets && item.targets.length && !item.command ? `<div class="row-sub">${item.targets.map(esc).join(" · ")}</div>` : ""}
          ${item.diff ? `<details><summary class="small muted" style="cursor:pointer;">${esc(t("approvals.expandDiff"))}</summary><pre class="code-block" style="margin-top:8px;">${esc(item.diff)}</pre></details>` : ""}
          <div class="row-actions">
            <button type="button" class="btn ${armed ? "btn-danger-soft" : "btn-primary"} btn-sm" data-decide-id="${esc(item.id)}" data-decision="allow_once" ${needDouble ? 'data-double-confirm="1"' : ""}>${esc(armed ? t("approvals.confirmHighRisk") : t("approvals.allowOnce"))}</button>
            ${opts}
            <button type="button" class="btn btn-danger-soft btn-sm" data-decide-id="${esc(item.id)}" data-decision="deny">${esc(t("approvals.deny"))}</button>
          </div>
        </div>`;
      })
      .join("");
  }

  async function refreshCheckpointsAndActivity() {
    const [cpRes, actRes] = await Promise.all([
      dispatch("checkpoints.list", { limit: 30 }),
      dispatch("activity.list", { cursor: null }),
    ]);
    if (cpRes.ok) state.checkpoints = cpRes.data.items || [];
    if (actRes.ok) state.activity = actRes.data.items || [];
    renderCheckpoints();
    renderActivity();
  }

  function renderCheckpoints() {
    const el = document.getElementById("cp-list");
    document.getElementById("cp-count").textContent = t("cp.count", { n: state.checkpoints.length });
    if (!state.checkpoints.length) {
      el.innerHTML = `<div class="empty-state">${esc(t("cp.empty"))}</div>`;
      return;
    }
    el.innerHTML = state.checkpoints
      .map(
        (cp) => `
      <div class="row-item">
        <div class="row-main">
          <div class="row-title">${esc(cp.action)} <span class="pill">${esc(t("cp.filesCount", { n: cp.fileCount }))}</span> <span class="small muted">${esc(formatLocalTime(cp.createdAt))}</span></div>
          <div class="row-sub">${(cp.files || []).map((f) => esc(f.path)).join(" · ")}</div>
        </div>
        <div class="row-actions">
          <button type="button" class="btn btn-secondary btn-xs" data-cp-diff="${esc(cp.id)}">${esc(t("cp.viewDiff"))}</button>
          <button type="button" class="btn btn-danger-soft btn-xs" data-cp-restore="${esc(cp.id)}">${esc(t("cp.restore"))}</button>
        </div>
      </div>`
      )
      .join("");
  }

  function renderActivity() {
    const el = document.getElementById("activity-list");
    if (!state.activity.length) {
      el.innerHTML = `<div class="empty-state">${esc(t("cp.activityEmpty"))}</div>`;
      return;
    }
    el.innerHTML = state.activity
      .slice(0, 25)
      .map(
        (a) => `
      <div class="row-item">
        <div class="row-main">
          <div class="row-title">${esc(a.action || a.type || "event")} <span class="pill">${esc(a.status || a.decision || "")}</span></div>
          <div class="row-sub">${esc(formatLocalTime(a.createdAt))} · ${esc(a.projectId || "")}</div>
        </div>
      </div>`
      )
      .join("");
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
      renderAiConfigStatus();
    }
  }

  function bindEvents() {
    document.getElementById("btn-refresh-approvals").addEventListener("click", refreshAll);

    const notifyBtn = document.getElementById("btn-desktop-notify");
    if (notifyBtn) {
      notifyBtn.addEventListener("click", async () => {
        const bridge = api();
        const next = !state.desktopNotify;
        if (bridge && bridge.set_desktop_notify) {
          const res = await bridge.set_desktop_notify(next);
          if (res && res.ok) {
            state.desktopNotify = !!res.enabled;
          }
        } else {
          state.desktopNotify = next;
        }
        renderNotifyButton();
        toast(state.desktopNotify ? t("approvals.notifyOn") : t("approvals.notifyOff"));
      });
    }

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
          syncAiModelToHub(res.data?.config || res.data);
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
          syncAiModelToHub(res.data?.config || res.data);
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
          syncAiModelToHub(res.data?.config || res.data);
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
          syncAiModelToHub(cfg);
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
          syncAiModelToHub(cfg);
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
            syncAiModelToHub(cfg);
          } else if (data && data.ok) {
            state.aiConfigDirty = false;
            syncAiModelToHub({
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

    document.getElementById("btn-refresh-cp").addEventListener("click", refreshCheckpointsAndActivity);
    document.getElementById("btn-close-diff").addEventListener("click", () => {
      document.getElementById("cp-diff-card").classList.add("hidden");
    });
  }

  async function handleApprovalClick(e, next) {
    const decBtn = e.target.closest("[data-decide-id]");
    if (decBtn) {
      const aid = decBtn.dataset.decideId;
      const decision = decBtn.dataset.decision;
      if (decBtn.dataset.doubleConfirm === "1" && decision === "allow_once" && !state.armedApprovalIds.has(aid)) {
        state.armedApprovalIds.add(aid);
        renderApprovals();
        return;
      }
      if (decBtn.disabled) return;
      state.armedApprovalIds.delete(aid);
      const rowBtns = [...document.querySelectorAll(`[data-decide-id="${CSS.escape(aid)}"]`)];
      rowBtns.forEach((b) => { b.disabled = true; });
      try {
        const res = await dispatch("approvals.decide", { id: aid, decision });
        toast(res.ok ? t("approvals.handled") : res.error?.message || t("approvals.failed"), !res.ok);
        return await refreshAll();
      } finally {
        rowBtns.forEach((b) => { b.disabled = false; });
      }
    }
    return next ? next(e) : undefined;
  }

  async function handleCheckpointClick(e, next) {
    const cpDiff = e.target.closest("[data-cp-diff]");
    if (cpDiff) {
      const res = await dispatch("checkpoints.diff", { id: cpDiff.dataset.cpDiff });
      if (!res.ok) return toast(res.error?.message || t("checkpoints.diffFailed"), true);
      document.getElementById("cp-diff-title").textContent = t("checkpoints.diffTitle", { id: res.data.id });
      document.getElementById("cp-diff-body").textContent = res.data.diff || t("checkpoints.noDiff");
      document.getElementById("cp-diff-card").classList.remove("hidden");
      return;
    }

    const cpRes = e.target.closest("[data-cp-restore]");
    if (cpRes) {
      const res = await dispatch("checkpoints.restore", { id: cpRes.dataset.cpRestore });
      if (!res.ok) return toast(res.error?.message || t("checkpoints.restoreFailed"), true);
      if (res.data && res.data.conflict) {
        return toast(res.data.message || t("checkpoints.restoreConflict"), true);
      }
      const cnt = (res.data.restored || []).length;
      toast(t(res.data.undo_checkpoint_id ? "checkpoints.restoredWithUndo" : "checkpoints.restored", { n: cnt }));
      return refreshCheckpointsAndActivity();
    }
    return next ? next(e) : undefined;
  }

  return {
    openAiConfigCard,
    loadAiConfig,
    renderAiConfigStatus,
    renderNotifyButton,
    renderApprovals,
    refreshCheckpointsAndActivity,
    renderCheckpoints,
    renderActivity,
    bindEvents,
    handleApprovalClick,
    handleCheckpointClick,
  };
}
