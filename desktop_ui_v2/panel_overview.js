// Overview view: service controls, MCP endpoint/pairing, tunnel/auth config, net.doctor diagnostics, active calls & stats

export function createOverviewPanel({
  state,
  api,
  dispatch,
  dispatchBackground,
  t,
  toast,
  esc,
  formatLocalTime,
  refreshAll,
  switchView,
  getViewSignal,
}) {
  function readServiceForm() {
    const portRaw = document.getElementById("cfg-port").value.trim();
    return {
      mode: document.getElementById("cfg-mode").value,
      authMode: document.getElementById("cfg-auth").value,
      origin: document.getElementById("cfg-origin").value.trim(),
      tunnelToken: document.getElementById("cfg-token").value.trim(),
      port: portRaw ? Number(portRaw) : null,
    };
  }

  function renderOverview() {
    const desk = state.desktop || {};
    const dash = state.dashboard || {};
    const lc = desk.lifecycle || "stopped";
    const running = lc === "running" || lc === "starting";

    const startBtn = document.getElementById("btn-svc-start");
    startBtn.disabled = running || !desk.canControlService;
    startBtn.classList.remove("btn-primary", "btn-running", "btn-starting");
    if (lc === "running") {
      startBtn.classList.add("btn-running");
      startBtn.textContent = t("svc.running");
    } else if (lc === "starting") {
      startBtn.classList.add("btn-starting");
      startBtn.textContent = t("svc.starting");
    } else {
      startBtn.classList.add("btn-primary");
      startBtn.textContent = t("svc.start");
    }
    document.getElementById("btn-svc-stop").disabled = !running || !desk.canControlService;
    document.getElementById("btn-svc-restart").disabled = !desk.canControlService;

    const errBox = document.getElementById("ov-error");
    if (desk.startupError) {
      errBox.textContent = desk.startupError;
      errBox.classList.remove("hidden");
    } else {
      errBox.classList.add("hidden");
    }

    const endpoint = desk.mcpEndpoint || (dash.service && dash.service.origin ? `${dash.service.origin}/mcp` : "");
    document.getElementById("ov-mcp-url").textContent = endpoint || t("overview.noEndpoint");
    document.getElementById("btn-copy-mcp").disabled = !endpoint;
    const testBtn = document.getElementById("btn-test-conn");
    if (testBtn && !testBtn.dataset.probing) testBtn.disabled = false;

    const isSecret = desk.authMode === "secret-url";
    const authBadge = document.getElementById("ov-auth-badge");
    authBadge.textContent = isSecret ? t("overview.secretBadge") : "OAuth 2.1";
    authBadge.className = "pill " + (isSecret ? "ok" : "");
    document.getElementById("btn-rotate-secret").classList.toggle("hidden", !isSecret);
    document.getElementById("ov-pairing-row").classList.toggle("hidden", isSecret);
    document.getElementById("chk-secret-url").checked = isSecret;

    if (!state.prefsLoaded && desk.prefs) {
      state.prefsLoaded = true;
      document.getElementById("cfg-mode").value = desk.prefs.mode || "tunnel";
      document.getElementById("cfg-auth").value = desk.prefs.authMode || "secret-url";
      document.getElementById("cfg-origin").value = desk.prefs.origin || "";
      document.getElementById("cfg-token").value = desk.prefs.tunnelToken || "";
      document.getElementById("cfg-port").value = desk.prefs.port || "";
    }

    const meta = dash.service && dash.service.port ? `127.0.0.1:${dash.service.port} · v${dash.service.version || ""}` : "";
    document.getElementById("ov-service-meta").textContent = meta;

    const active = dash.activeCalls || [];
    document.getElementById("ov-active-count").textContent = t("overview.activeCount", { n: active.length });
    const activeEl = document.getElementById("ov-active-list");
    if (!active.length) {
      activeEl.innerHTML = `<div class="empty-state">${esc(t("overview.noActiveCalls"))}</div>`;
    } else {
      activeEl.innerHTML = active
        .map(
          (c) => `
        <div class="row-item">
          <div class="row-main">
            <div class="row-title">${esc(c.action)} <span class="pill">${esc(c.projectId || "")}</span></div>
            <div class="row-sub">${esc(formatLocalTime(c.startedAt))}</div>
          </div>
          ${c.stoppable ? `<button type="button" class="btn btn-danger-soft btn-xs" data-stop-call="${esc(c.id)}">${esc(t("overview.forceStop"))}</button>` : ""}
        </div>`
        )
        .join("");
    }

    const projects = (dash.projects || []).length;
    const conns = (dash.connections || []).length;
    const plugins = (dash.plugins || []).length;
    document.getElementById("ov-stats").innerHTML = `
      <div class="stat-box"><div class="stat-val">${projects}</div><div class="stat-lbl">${esc(t("overview.statProjects"))}</div></div>
      <div class="stat-box"><div class="stat-val">${conns}</div><div class="stat-lbl">${esc(t("overview.statConns"))}</div></div>
      <div class="stat-box"><div class="stat-val">${plugins}</div><div class="stat-lbl">${esc(t("overview.statPlugins"))}</div></div>
    `;
  }

  function setDiagExpanded(expanded, animate = false) {
    const grid = document.getElementById("diag-grid");
    const toggle = document.getElementById("btn-diag-toggle");
    if (!grid || !toggle) return;
    window.collapseAnim.show(grid, expanded, "hidden", animate);
    toggle.setAttribute("aria-expanded", expanded ? "true" : "false");
    toggle.textContent = expanded ? t("diag.collapse") : t("diag.details");
  }

  async function runDiagnostics() {
    const btn = document.getElementById("btn-test-conn");
    const rerunBtn = document.getElementById("btn-diag-rerun");
    const card = document.getElementById("diag-card");
    const summary = document.getElementById("diag-summary");
    const grid = document.getElementById("diag-grid");
    const url = document.getElementById("ov-mcp-url").textContent.trim();
    const desk = state.desktop || {};
    const port = (state.dashboard && state.dashboard.service && state.dashboard.service.port)
      || document.getElementById("cfg-port").value.trim()
      || null;
    const wasExpanded = grid && !grid.classList.contains("hidden");

    btn.dataset.probing = "1";
    btn.disabled = true;
    btn.textContent = t("diag.probing");
    if (rerunBtn) rerunBtn.disabled = true;
    card.classList.remove("hidden", "ok", "warn", "err");
    summary.style.color = "var(--muted, #666)";
    summary.textContent = t("diag.probingSummary");

    try {
      const res = await dispatch("net.doctor", {
        endpoint: url.startsWith("http") ? url : "",
        authMode: desk.authMode || document.getElementById("cfg-auth").value || "secret-url",
        port,
      });
      const ts = new Date().toLocaleTimeString([], { hour12: false });
      if (!res.ok) {
        const msg = res.error?.message || t("diag.failed");
        card.classList.add("err");
        summary.style.color = "var(--danger, #c62828)";
        summary.textContent = `✗ ${msg} · ${ts}`;
        grid.innerHTML = "";
        setDiagExpanded(false);
        toast(msg, true);
        return;
      }

      const checks = (res.data && res.data.checks) || [];
      const okCount = checks.filter((c) => c.status === "ok").length;
      const errItem = checks.find((c) => c.status === "error");
      const warnItem = checks.find((c) => c.status === "warn");
      const epCheck = checks.find((c) => c.id === "endpoint");
      const latencyText = epCheck && typeof epCheck.latencyMs === "number" ? t("diag.handshake", { ms: epCheck.latencyMs }) : "";

      if (errItem) {
        card.classList.add("err");
        summary.style.color = "var(--danger, #c62828)";
        summary.textContent = t("diag.errorSummary", { ok: okCount, total: checks.length, label: errItem.label, time: ts });
      } else if (warnItem) {
        card.classList.add("warn");
        summary.style.color = "#b26a00";
        summary.textContent = t("diag.warnSummary", { ok: okCount, total: checks.length, detail: latencyText || t("diag.warning", { label: warnItem.label }), time: ts });
      } else {
        card.classList.add("ok");
        summary.style.color = "var(--ok, #1b7f4b)";
        summary.textContent = t("diag.okSummary", { ok: okCount, total: checks.length, latency: latencyText ? ` · ${latencyText}` : "", time: ts });
      }

      grid.innerHTML = checks
        .map((c) => {
          const icon = c.status === "ok" ? "✓" : c.status === "warn" ? "⚠" : "✗";
          const color = c.status === "ok" ? "var(--ok, #1b7f4b)" : c.status === "warn" ? "#b26a00" : "var(--danger, #c62828)";
          return `
        <div class="diag-item">
          <div class="diag-item-title"><span style="color:${color};font-weight:700;">${icon}</span> ${esc(c.label)}</div>
          <div class="diag-item-detail">${esc(c.detail || "")}</div>
        </div>`;
        })
        .join("");

      setDiagExpanded(Boolean(errItem) || wasExpanded);
      toast(
        errItem ? t("diag.expandedError", { label: errItem.label }) : (latencyText ? t("diag.publicOk", { latency: latencyText }) : t("diag.completed")),
        Boolean(errItem),
      );
    } finally {
      delete btn.dataset.probing;
      btn.disabled = false;
      btn.textContent = t("overview.testConn");
      if (rerunBtn) rerunBtn.disabled = false;
    }
  }

  function setCliExpanded(expanded) {
    const next = Boolean(expanded);
    state.cliExpanded = next;
    const card = document.getElementById("settings-cli-card");
    const head = document.getElementById("settings-cli-head");
    const btn = document.getElementById("btn-cli-expand");
    const drawer = document.getElementById("settings-cli-drawer");
    if (card && drawer) {
      window.collapseAnim?.cancelCollapseScroll?.(card);
      if (!next && card.classList.contains("is-expanded")) {
        window.collapseAnim?.syncCollapseScroll?.(card, drawer.getBoundingClientRect().height || 0);
      }
    }
    if (card) card.classList.toggle("is-expanded", next);
    if (head) head.setAttribute("aria-expanded", String(next));
    if (btn) btn.setAttribute("aria-expanded", String(next));
    if (drawer) drawer.inert = !next;
  }

  function renderCliCheck() {
    const listEl = document.getElementById("set-cli-list");
    const pillEl = document.getElementById("set-cli-summary");
    const hintEl = document.getElementById("set-cli-restart-hint");
    const btnEl = document.getElementById("btn-cli-recheck");
    if (!listEl) return;

    if (btnEl) {
      btnEl.disabled = state.cliChecking;
      btnEl.textContent = state.cliChecking ? t("settings.cliChecking") : t("settings.cliRecheck");
    }
    const data = state.cliCheck;
    if (!data || !Array.isArray(data.items)) {
      if (pillEl) {
        pillEl.textContent = state.cliChecking ? t("settings.cliChecking") : "-";
        pillEl.className = "pill";
      }
      if (hintEl) hintEl.classList.add("hidden");
      listEl.innerHTML = `<div class="setting-row"><div class="setting-desc">${esc(state.cliChecking ? t("settings.cliChecking") : "")}</div></div>`;
      return;
    }

    const okCount = Number(data.installedCount || 0);
    const totalCount = Number(data.totalCount || data.items.length || 0);
    if (pillEl) {
      pillEl.textContent = t("settings.cliSummary", { ok: okCount, total: totalCount });
      pillEl.className = okCount === totalCount && totalCount > 0 ? "pill ok" : "pill";
    }
    if (hintEl) {
      hintEl.classList.toggle("hidden", !data.restartRecommended);
    }

    listEl.innerHTML = data.items.map((item) => {
      const installed = Boolean(item.installed);
      const needRestart = installed && item.inProcessPath === false;
      const tagText = item.level === "recommended" ? t("settings.cliTagRec") : t("settings.cliTagOpt");
      const desc = t(`settings.cliDesc.${item.id}`, {}, "");
      const statusPill = installed
        ? `<span class="pill ok">${esc(t("settings.cliInstalled"))}</span>`
        : `<span class="pill">${esc(t("settings.cliMissing"))}</span>`;
      const restartPill = needRestart
        ? `<span class="pill model-warn">${esc(t("settings.cliNeedRestart"))}</span>`
        : "";
      const metaText = installed
        ? [item.version, item.path].filter(Boolean).join(" · ")
        : (item.installCmd || "");
      const tipText = [desc, metaText].filter(Boolean).join("\n");
      const actionHtml = !installed && item.installCmd
        ? `<button type="button" class="me-action-pill" data-copy-cli-cmd="${esc(item.installCmd)}" data-cli-name="${esc(item.name)}">${esc(t("settings.cliCopyCmd"))}</button>`
        : "";
      return `
        <div class="tp-sub-row cli-compact-row" title="${esc(tipText)}">
          <div class="cli-row-title">
            <span class="setting-label">${esc(item.name)}</span>
            <span class="pill">${esc(tagText)}</span>
            ${statusPill}
            ${restartPill}
          </div>
          ${actionHtml ? `<div class="cli-actions">${actionHtml}</div>` : ""}
        </div>`;
    }).join("");
  }

  async function loadCliCheck(showToast = false) {
    if (state.cliChecking) return;
    state.cliChecking = true;
    renderCliCheck();
    try {
      const res = await dispatchBackground("env.cli_check", {}, { signal: getViewSignal() });
      if (!res.ok || !res.data) {
        if (showToast && !res.cancelled) toast(res.error?.message || t("settings.cliCheckFailed"), true);
        return;
      }
      state.cliCheck = res.data;
      const hasIssue = (Number(res.data.installedCount || 0) < Number(res.data.totalCount || 0)) || Boolean(res.data.restartRecommended);
      if (hasIssue && !state.cliExpanded) setCliExpanded(true);
      if (showToast) {
        toast(t("settings.cliSummary", { ok: res.data.installedCount || 0, total: res.data.totalCount || 0 }));
      }
    } finally {
      state.cliChecking = false;
      renderCliCheck();
    }
  }

  function bindEvents() {
    document.getElementById("btn-cli-recheck")?.addEventListener("click", (e) => {
      e.stopPropagation();
      loadCliCheck(true);
    });

    const cliHead = document.getElementById("settings-cli-head");
    if (cliHead) {
      cliHead.addEventListener("click", (e) => {
        if (e.target.closest("#btn-cli-recheck")) return;
        setCliExpanded(!state.cliExpanded);
      });
      cliHead.addEventListener("keydown", (e) => {
        if (e.target.closest("#btn-cli-recheck")) return;
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          setCliExpanded(!state.cliExpanded);
        }
      });
    }

    document.body.addEventListener("click", async (e) => {
      const gotoCli = e.target.closest("[data-goto-cli-settings]");
      if (gotoCli) {
        e.preventDefault();
        e.stopPropagation();
        switchView("settings");
        return;
      }
      const copyCliBtn = e.target.closest("[data-copy-cli-cmd]");
      if (copyCliBtn) {
        e.preventDefault();
        const cmd = copyCliBtn.getAttribute("data-copy-cli-cmd") || "";
        const name = copyCliBtn.getAttribute("data-cli-name") || "CLI";
        if (!cmd) return;
        let ok = false;
        try {
          const bridge = api();
          if (bridge && bridge.copy_text) {
            const res = await bridge.copy_text(cmd);
            ok = Boolean(res && res.ok);
          } else if (navigator.clipboard && navigator.clipboard.writeText) {
            await navigator.clipboard.writeText(cmd);
            ok = true;
          }
        } catch (_err) {
          ok = false;
        }
        toast(ok ? t("settings.cliCmdCopied", { name }) : t("common.copyFailed"), !ok);
      }
    });
    document.getElementById("btn-svc-start").addEventListener("click", async () => {
      const res = await api().start_service(readServiceForm());
      toast(res.ok ? t("service.starting") : res.error || t("service.startFailed"), !res.ok);
      await refreshAll();
    });

    document.getElementById("btn-svc-stop").addEventListener("click", async () => {
      const res = await api().stop_service();
      toast(res.ok ? t("service.stopped") : res.error || t("service.stopFailed"), !res.ok);
      await refreshAll();
    });

    const restartFn = async () => {
      const res = await api().restart_service(readServiceForm());
      toast(res.ok ? t("service.restarting") : res.error || t("service.restartFailed"), !res.ok);
      await refreshAll();
    };
    document.getElementById("btn-svc-restart").addEventListener("click", restartFn);
    document.getElementById("btn-save-restart").addEventListener("click", restartFn);

    document.getElementById("btn-copy-mcp").addEventListener("click", async () => {
      const url = document.getElementById("ov-mcp-url").textContent.trim();
      if (!url || !url.startsWith("http")) return;
      const res = await api().copy_text(url);
      toast(res.ok ? t("service.endpointCopied") : t("common.copyFailed"), !res.ok);
    });

    document.getElementById("btn-test-conn").addEventListener("click", runDiagnostics);
    document.getElementById("btn-diag-rerun").addEventListener("click", runDiagnostics);
    const toggleDiagnostics = () => {
      setDiagExpanded(document.getElementById("btn-diag-toggle").getAttribute("aria-expanded") !== "true", true);
    };
    document.getElementById("btn-diag-toggle").addEventListener("click", toggleDiagnostics);
    document.getElementById("diag-summary").addEventListener("click", toggleDiagnostics);
    document.getElementById("btn-diag-close").addEventListener("click", () => {
      document.getElementById("diag-card").classList.add("hidden");
      setDiagExpanded(false);
    });

    document.getElementById("btn-rotate-secret").addEventListener("click", async () => {
      const res = await api().rotate_secret_url();
      toast(res.message || (res.ok ? t("service.linkReset") : t("service.resetFailed")), !res.ok);
      await refreshAll();
    });

    document.getElementById("chk-secret-url").addEventListener("change", async (e) => {
      const nextAuth = e.target.checked ? "secret-url" : "oauth";
      document.getElementById("cfg-auth").value = nextAuth;
      const desk = state.desktop || {};
      const running = desk.lifecycle === "running" || desk.lifecycle === "starting";
      if (running && desk.canControlService) {
        const res = await api().restart_service(readServiceForm());
        toast(res.ok ? t("service.authChanged", { method: nextAuth === "secret-url" ? t("service.secretAuth") : "OAuth 2.1" }) : res.error || t("common.toggleFailed"), !res.ok);
        await refreshAll();
      }
    });

    document.getElementById("btn-approve-link").addEventListener("click", async () => {
      const input = document.getElementById("input-pairing-code");
      const res = await api().approve_link(input.value);
      toast(res.message || res.error || (res.ok ? t("service.paired") : t("service.pairFailed")), !res.ok);
      if (res.ok) input.value = "";
      await refreshAll();
    });

    document.getElementById("btn-open-skill").addEventListener("click", async () => {
      const res = await api().open_skill_folder();
      if (!res.ok) toast(res.error || t("common.openFailed"), true);
    });
  }

  async function handleClick(e, next) {
    const stopBtn = e.target.closest("[data-stop-call]");
    if (stopBtn) {
      const res = await dispatch("calls.stop", { id: stopBtn.dataset.stopCall });
      toast(res.ok ? t("commands.stopSent") : res.error?.message || t("service.stopFailed"), !res.ok);
      return refreshAll();
    }
    return next ? next(e) : undefined;
  }

  return {
    renderOverview,
    readServiceForm,
    renderCliCheck,
    loadCliCheck,
    bindEvents,
    handleClick,
  };
}
