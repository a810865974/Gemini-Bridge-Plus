// Approval queue and checkpoints/activity view for desktop_ui_v2

export function createApprovalsPanel({
  state,
  api,
  dispatch,
  t,
  toast,
  esc,
  formatLocalTime,
  refreshAll,
}) {
  let _cpReqSeq = 0;
  let _diffReqSeq = 0;
  let _restoreInFlight = false;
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
    const seq = ++_cpReqSeq;
    const [cpRes, actRes] = await Promise.all([
      dispatch("checkpoints.list", { limit: 30 }),
      dispatch("activity.list", { cursor: null }),
    ]);
    if (seq !== _cpReqSeq) return;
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
          <button type="button" class="btn btn-danger-soft btn-xs" data-cp-restore="${esc(cp.id)}"${_restoreInFlight ? " disabled" : ""}>${esc(t("cp.restore"))}</button>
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

    document.getElementById("btn-refresh-cp").addEventListener("click", refreshCheckpointsAndActivity);
    document.getElementById("btn-close-diff").addEventListener("click", () => {
      _diffReqSeq += 1;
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
      const seq = ++_diffReqSeq;
      const res = await dispatch("checkpoints.diff", { id: cpDiff.dataset.cpDiff });
      if (seq !== _diffReqSeq) return;
      if (!res.ok) return toast(res.error?.message || t("checkpoints.diffFailed"), true);
      document.getElementById("cp-diff-title").textContent = t("checkpoints.diffTitle", { id: res.data.id });
      document.getElementById("cp-diff-body").textContent = res.data.diff || t("checkpoints.noDiff");
      document.getElementById("cp-diff-card").classList.remove("hidden");
      return;
    }

    const cpRes = e.target.closest("[data-cp-restore]");
    if (cpRes) {
      if (_restoreInFlight || cpRes.disabled) return;
      _restoreInFlight = true;
      document.querySelectorAll("#cp-list [data-cp-restore]").forEach((btn) => { btn.disabled = true; });
      try {
        const res = await dispatch("checkpoints.restore", { id: cpRes.dataset.cpRestore });
        if (!res.ok) return toast(res.error?.message || t("checkpoints.restoreFailed"), true);
        if (res.data && res.data.conflict) {
          return toast(res.data.message || t("checkpoints.restoreConflict"), true);
        }
        const cnt = (res.data.restored || []).length;
        toast(t(res.data.undo_checkpoint_id ? "checkpoints.restoredWithUndo" : "checkpoints.restored", { n: cnt }));
        return await refreshCheckpointsAndActivity();
      } finally {
        _restoreInFlight = false;
        document.querySelectorAll("#cp-list [data-cp-restore]").forEach((btn) => { btn.disabled = false; });
      }
    }
    return next ? next(e) : undefined;
  }

  return {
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
