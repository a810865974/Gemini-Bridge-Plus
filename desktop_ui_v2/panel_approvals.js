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
}) {
  function openAiConfigCard() {
    switchView("approvals");
    const aiCard = document.getElementById("ai-review-card");
    if (aiCard) {
      aiCard.classList.remove("hidden");
      loadAiConfig();
      aiCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }

  function syncAiModelToHub(cfg) {
    if (!cfg || typeof cfg !== "object") return;
    state.aiConfig = cfg;
    document.getElementById("btn-ai-clear-key")?.classList.toggle("hidden", !cfg.hasApiKey);
    renderAiConfigStatus();
    if (state.view === "plugins") renderBuiltinPlugins();
  }

  function normalizeDelegatePrecheckTimeout(seconds) {
    return [5, 10, 30].includes(seconds) ? seconds : 10;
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
    const timeout = document.getElementById("ai-delegate-precheck-timeout");
    if (precheck) precheck.checked = cfg.delegatePrecheck !== false;
    if (timeout) timeout.value = String(normalizeDelegatePrecheckTimeout(cfg.delegatePrecheckTimeoutSec));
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
    return {
      provider: document.getElementById("ai-provider")?.value || "openai",
      baseUrl: document.getElementById("ai-base-url")?.value.trim() || "",
      model: document.getElementById("ai-model")?.value.trim() || "",
      apiKey: document.getElementById("ai-api-key")?.value.trim() || "",
      delegatePrecheck: document.getElementById("ai-delegate-precheck")?.checked ?? true,
      delegatePrecheckTimeoutSec: normalizeDelegatePrecheckTimeout(
        Number(document.getElementById("ai-delegate-precheck-timeout")?.value)
      ),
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
      renderBuiltinPlugins();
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

    const aiCard = document.getElementById("ai-review-card");
    const toggleAiCard = () => {
      if (!aiCard) return;
      aiCard.classList.toggle("hidden");
      if (!aiCard.classList.contains("hidden")) loadAiConfig();
    };
    document.getElementById("btn-ai-cfg-toggle")?.addEventListener("click", toggleAiCard);
    document.getElementById("btn-ai-cfg-close")?.addEventListener("click", () => aiCard?.classList.add("hidden"));

    document.getElementById("ai-provider")?.addEventListener("change", (e) => {
      const v = e.target.value;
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
    });

    for (const fieldId of ["ai-provider", "ai-base-url", "ai-model", "ai-api-key"]) {
      const fieldEl = document.getElementById(fieldId);
      fieldEl?.addEventListener("input", checkAiFormDirty);
      fieldEl?.addEventListener("change", checkAiFormDirty);
    }

    document.getElementById("btn-ai-save")?.addEventListener("click", async () => {
      const res = await dispatch("review.config.save", { config: readAiForm() });
      if (!res.ok) return toast(res.error?.message || t("ai.saveFailed"), true);
      const cfg = res.data?.config || res.data;
      state.aiConfigDirty = false;
      const keyEl = document.getElementById("ai-api-key");
      if (keyEl) {
        keyEl.value = "";
        keyEl.placeholder = cfg.hasApiKey ? cfg.apiKeyMasked : "sk-...";
      }
      syncAiModelToHub(cfg);
      toast(t("ai.saved"));
    });

    document.getElementById("btn-ai-clear-key")?.addEventListener("click", async () => {
      const res = await dispatch("review.config.save", {
        config: { ...readAiForm(), apiKey: "", clearApiKey: true },
      });
      if (!res.ok) return toast(res.error?.message || t("ai.saveFailed"), true);
      const cfg = res.data?.config || res.data;
      state.aiConfigDirty = false;
      const keyEl = document.getElementById("ai-api-key");
      if (keyEl) {
        keyEl.value = "";
        keyEl.placeholder = cfg.hasApiKey ? cfg.apiKeyMasked : "sk-...";
      }
      syncAiModelToHub(cfg);
      toast(t("ai.keyCleared"));
    });

    document.getElementById("btn-ai-test")?.addEventListener("click", async () => {
      const btn = document.getElementById("btn-ai-test");
      if (btn) {
        btn.disabled = true;
        btn.textContent = t("ai.testing");
      }
      try {
        const res = await dispatch("review.config.test", { config: readAiForm() });
        const data = res.ok ? res.data : null;
        if (data?.config) {
          const cfg = {
            ...data.config,
            verified: typeof data.config.verified === "boolean" ? data.config.verified : Boolean(data.verified ?? data.ok),
            verifiedAt: data.config.verifiedAt || data.verifiedAt || "",
          };
          if (data.ok || cfg.verified) {
            state.aiConfigDirty = false;
            const keyEl = document.getElementById("ai-api-key");
            if (keyEl) {
              keyEl.value = "";
              keyEl.placeholder = cfg.hasApiKey ? cfg.apiKeyMasked : "sk-...";
            }
          }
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
        if (btn) {
          btn.disabled = false;
          btn.textContent = t("ai.test");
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
      state.armedApprovalIds.delete(aid);
      const res = await dispatch("approvals.decide", { id: aid, decision });
      toast(res.ok ? t("approvals.handled") : res.error?.message || t("approvals.failed"), !res.ok);
      return refreshAll();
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
