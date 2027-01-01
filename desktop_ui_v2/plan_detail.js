(() => {
  "use strict";

  const { api, dispatch, esc, toast: rawToast, applyTheme, syncSavedTheme, showConfirm, applyAnimPrefs, readAnimPrefs } = window.GBUiCommon;
  const {
    REVIEW_TIMING_OPTIONS, COMMIT_OPTIONS, AUTHOR_OPTIONS, STEP_AUTHOR_OPTIONS, REVIEWER_CHIPS,
    DIFF_LABELS, AUTHOR_LABELS, REVIEWER_LABELS, STEP_STATUS_LABELS,
    normCommitMode, normReviewTiming, normDifficulty, normReviewers, normReviewersOrNull,
    resolveStepReviewers, toggleDraftReviewer, buildOptions: rawBuildOptions, statusMeta,
    renderBulletsHtml: rawRenderBulletsHtml, buildReviewCoverageText,
  } = window.GBPlanCommon;
  const renderBulletsHtml = (raw) => rawRenderBulletsHtml(raw, esc);
  const buildOptions = (options, current) => rawBuildOptions(options, current, esc);
  const toast = (msg, isErr = false) => rawToast(msg, isErr, 3000);
  const REVIEW_HELPER_NOTE = "自审自检与小模型复核每阶段当下执行；外审按顶层时机统一或逐段执行";

  const state = {
    planId: "", plan: null, draft: null, activeNav: "overview",
    dirty: false, busy: false, saving: false, autoSaveQueued: false, autoSavePromise: null, loadGen: 0,
  };

  function syncAnimOffAttr() {
    try {
      const p = readAnimPrefs?.();
      if (p && Number(p.enterMs) === 0 && Number(p.viewMs) === 0) document.documentElement?.setAttribute("data-anim-off", "1");
      else document.documentElement?.removeAttribute("data-anim-off");
    } catch (_) {}
  }

  const hasDefaultsSnapshot = (plan) => Boolean(plan?.defaults && typeof plan.defaults === "object" && Object.keys(plan.defaults).length > 0);

  function buildDraftFromDefaults(plan) {
    if (!hasDefaultsSnapshot(plan)) return null;
    const def = plan.defaults;
    const defSteps = def.steps && typeof def.steps === "object" ? def.steps : {};
    const steps = (Array.isArray(plan.steps) ? plan.steps : []).map((s) => {
      const sid = String(s?.id || "");
      const ds = sid && defSteps[sid] && typeof defSteps[sid] === "object" ? defSteps[sid] : null;
      return {
        id: sid,
        author_engine: String(ds?.author_engine || ""),
        reviewer_engines: ds && ds.reviewer_engines !== undefined ? normReviewersOrNull(ds.reviewer_engines) : null,
      };
    });
    return {
      review_timing: normReviewTiming(def.review_timing),
      commit_mode: normCommitMode(def.commit_mode),
      author_engine: String(def.author_engine || ""),
      reviewer_engines: normReviewers(def.reviewer_engines),
      steps,
    };
  }

  function sameRevs(a, b) {
    if (a == null || b == null) return (a == null) === (b == null);
    const la = normReviewers(a), lb = normReviewers(b);
    return la.length === lb.length && la.every((v, i) => v === lb[i]);
  }

  function canResetDefaults(plan, draft) {
    if (!isEditable(plan) || !hasDefaultsSnapshot(plan)) return false;
    const def = buildDraftFromDefaults(plan), cur = draft || buildDraftFromPlan(plan);
    if (!def || !cur) return false;
    if (cur.review_timing !== def.review_timing || cur.commit_mode !== def.commit_mode
      || cur.author_engine !== def.author_engine || !sameRevs(cur.reviewer_engines, def.reviewer_engines)) return true;
    return def.steps.some((ds, i) => !cur.steps[i] || cur.steps[i].author_engine !== ds.author_engine || !sameRevs(cur.steps[i].reviewer_engines, ds.reviewer_engines));
  }

  function syncResetDefaultBtn() {
    const btn = document.querySelector('[data-pd-action="reset_defaults"]');
    if (btn) btn.disabled = !canResetDefaults(state.plan, state.draft);
  }

  function stepNavKey(step, idx) {
    const sid = String(step?.id || "").trim();
    return `step:${sid || idx + 1}`;
  }

  function buildDraftFromPlan(plan) {
    if (!plan) return null;
    const steps = (Array.isArray(plan.steps) ? plan.steps : []).map((s) => ({
      id: String(s?.id || ""),
      author_engine: String(s?.author_engine || ""),
      reviewer_engines: normReviewersOrNull(
        s?.reviewer_engines !== undefined ? s.reviewer_engines : s?.reviewer_engine,
      ),
    }));
    return {
      review_timing: normReviewTiming(plan.review_timing),
      commit_mode: normCommitMode(plan.commit_mode),
      author_engine: String(plan.author_engine || ""),
      reviewer_engines: normReviewers(plan.reviewer_engines ?? plan.reviewer_engine),
      steps,
    };
  }

  function isEditable(plan) {
    return Boolean(plan && (plan.status === "draft" || plan.status === "pending_approval"));
  }

  function setFooterStatus(text, tone = "") {
    const el = document.getElementById("pd-foot-status");
    if (!el) return;
    el.textContent = text || "";
    el.className = "pd-foot-status" + (tone === "err" ? " is-err" : tone === "ok" ? " is-ok" : "");
  }

  function confirmModal(title, body, okLabel = "确认", danger = false) {
    document.getElementById("pd-modal-input")?.classList.add("hidden");
    const okBtn = document.getElementById("pd-modal-ok");
    if (okBtn) okBtn.className = danger ? "btn btn-danger-soft btn-sm" : "btn btn-primary btn-sm";
    return showConfirm({
      backdrop: document.getElementById("pd-modal"), titleEl: document.getElementById("pd-modal-title"),
      bodyEl: document.getElementById("pd-modal-body"), okBtn, cancelBtn: document.getElementById("pd-modal-cancel"),
      title, body, okLabel,
    });
  }

  function promptWaiveReasonModal(planTitle) {
    return new Promise((resolve) => {
      const $ = (id) => document.getElementById(id);
      const [backdrop, titleEl, bodyEl, inputEl, okBtn, cancelBtn] = [
        $("pd-modal"), $("pd-modal-title"), $("pd-modal-body"),
        $("pd-modal-input"), $("pd-modal-ok"), $("pd-modal-cancel"),
      ];
      if (!backdrop || !titleEl || !bodyEl || !inputEl || !okBtn || !cancelBtn) { resolve(null); return; }
      titleEl.textContent = "强制结单（豁免审核门禁）";
      bodyEl.textContent = `确认强制结单「${planTitle}」？仅豁免可豁免审核阻塞项，请填写豁免原因（必填）：`;
      inputEl.value = "";
      inputEl.classList.remove("hidden");
      okBtn.textContent = "确认强制结单";
      okBtn.className = "btn btn-danger-soft btn-sm";
      cancelBtn.textContent = "取消";
      backdrop.classList.remove("hidden");
      setTimeout(() => inputEl.focus(), 0);
      const cleanup = (val) => {
        backdrop.classList.add("hidden");
        inputEl.classList.add("hidden");
        okBtn.removeEventListener("click", onOk);
        cancelBtn.removeEventListener("click", onCancel);
        backdrop.removeEventListener("click", onBackdrop);
        document.removeEventListener("keydown", onKeyDown, true);
        resolve(val);
      };
      const onOk = () => {
        const reason = inputEl.value.trim();
        if (!reason) { toast("请填写豁免原因", true); inputEl.focus(); return; }
        cleanup(reason);
      };
      const onCancel = () => cleanup(null);
      const onBackdrop = (ev) => { if (ev.target === backdrop) cleanup(null); };
      const onKeyDown = (ev) => { if (ev.key === "Escape") { ev.preventDefault(); cleanup(null); } };
      okBtn.addEventListener("click", onOk);
      cancelBtn.addEventListener("click", onCancel);
      backdrop.addEventListener("click", onBackdrop);
      document.addEventListener("keydown", onKeyDown, true);
    });
  }

  function renderReviewerChips(selected, { scope, stepIndex = -1, disabled = false, inheritedReviewers = [] }) {
    if (scope === "step") {
      const isInherit = selected === null || selected === undefined;
      const inheritedSet = new Set(normReviewers(inheritedReviewers));
      const activeSet = isInherit ? new Set() : new Set(normReviewers(selected));
      const inheritBtn = `<button type="button" class="pd-rev-chip pd-rev-chip-inherit" aria-pressed="${isInherit ? "true" : "false"}" data-rev-scope="step" data-step-idx="${stepIndex}" data-rev-key="__inherit__"${disabled ? " disabled" : ""}>沿用默认</button>`;
      const chips = REVIEWER_CHIPS.map(([key, label]) => {
        const pressed = !isInherit && activeSet.has(key) ? "true" : "false";
        const inhCls = isInherit && inheritedSet.has(key) ? " is-inherited" : "";
        const inhTitle = isInherit && inheritedSet.has(key) ? ' title="沿用顶层默认复审方"' : "";
        return `<button type="button" class="pd-rev-chip${inhCls}" aria-pressed="${pressed}" data-rev-scope="step" data-step-idx="${stepIndex}" data-rev-key="${esc(key)}"${inhTitle}${disabled ? " disabled" : ""}>${esc(label)}</button>`;
      }).join("");
      const hint = isInherit
        ? (inheritedSet.size === 0 ? '<span class="pd-muted-hint" data-rev-empty-hint>沿用默认（无审核）</span>' : "")
        : (activeSet.size === 0 ? '<span class="pd-muted-hint" data-rev-empty-hint>无审核</span>' : "");
      return `<div class="pd-chip-group" data-rev-group="step-${stepIndex}">${inheritBtn}${chips}${hint}</div>`;
    }
    const activeSet = new Set(normReviewers(selected));
    const chips = REVIEWER_CHIPS.map(([key, label]) => {
      const pressed = activeSet.has(key) ? "true" : "false";
      return `<button type="button" class="pd-rev-chip" aria-pressed="${pressed}" data-rev-scope="global" data-rev-key="${esc(key)}"${disabled ? " disabled" : ""}>${esc(label)}</button>`;
    }).join("");
    const hint = activeSet.size === 0 ? '<span class="pd-muted-hint" data-rev-empty-hint>无审核</span>' : "";
    return `<div class="pd-chip-group" data-rev-group="global">${chips}${hint}</div>`;
  }

  function renderHeader(plan) {
    const ico = document.getElementById("pd-status-ico");
    const titleEl = document.getElementById("pd-title");
    const badgeEl = document.getElementById("pd-status-badge");
    const revEl = document.getElementById("pd-rev");
    if (!plan) {
      if (ico) { ico.className = "pd-st-ico st-draft"; ico.innerHTML = ""; }
      if (titleEl) titleEl.textContent = "规划详情";
      if (badgeEl) { badgeEl.className = "pd-badge"; badgeEl.textContent = "未选择"; }
      if (revEl) revEl.textContent = "";
      return;
    }
    const meta = statusMeta(plan);
    if (ico) { ico.className = `pd-st-ico ${meta.cls}`; ico.innerHTML = meta.svg; }
    if (titleEl) { titleEl.textContent = plan.title || plan.id || "未命名规划"; titleEl.title = plan.title || plan.id || ""; }
    if (badgeEl) { badgeEl.className = `pd-badge ${meta.cls}`; badgeEl.textContent = meta.label; }
    if (revEl) revEl.textContent = `v${Number(plan.revision || 1)}`;
    document.title = `${plan.title || "规划详情"} - 规划详情`;
  }

  function renderFooter(plan) {
    const actionsEl = document.getElementById("pd-foot-actions");
    if (!actionsEl) return;
    if (!plan) { actionsEl.innerHTML = ""; return; }
    const btns = [];
    if (isEditable(plan)) {
      const resetDisabled = canResetDefaults(plan, state.draft) ? "" : " disabled";
      btns.push(`<button type="button" class="btn btn-secondary btn-sm" data-pd-action="reset_defaults"${resetDisabled}>恢复默认</button>`);
      btns.push('<button type="button" class="btn btn-primary btn-sm" data-pd-action="activate">同意并激活</button>');
    } else if (plan.status === "active") {
      btns.push('<button type="button" class="btn btn-secondary btn-sm" data-pd-action="pause">暂停</button>');
      btns.push('<button type="button" class="btn btn-danger-soft btn-sm" data-pd-action="force_complete">强制结单（豁免）</button>');
    } else if (plan.status === "paused") {
      btns.push('<button type="button" class="btn btn-primary btn-sm" data-pd-action="resume">恢复执行</button>');
    }
    btns.push(plan.archived_at
      ? '<button type="button" class="btn btn-secondary btn-sm" data-pd-action="unarchive">取消归档</button>'
      : '<button type="button" class="btn btn-secondary btn-sm" data-pd-action="archive">归档</button>');
    btns.push('<button type="button" class="btn btn-danger-soft btn-sm" data-pd-action="delete">删除</button>');
    actionsEl.innerHTML = btns.join("");
  }

  function ensureValidActiveNav(plan) {
    if (!plan || state.activeNav === "overview") { state.activeNav = "overview"; return; }
    const steps = Array.isArray(plan.steps) ? plan.steps : [];
    if (!steps.some((s, idx) => stepNavKey(s, idx) === state.activeNav)) state.activeNav = "overview";
  }

  function renderSidebar(plan) {
    const sidebar = document.getElementById("pd-sidebar");
    if (!sidebar) return;
    if (!plan) {
      sidebar.classList.add("hidden");
      sidebar.innerHTML = "";
      return;
    }
    sidebar.classList.remove("hidden");
    const steps = Array.isArray(plan.steps) ? plan.steps : [];
    const overviewActive = state.activeNav === "overview";
    const stepBtns = steps.map((step, idx) => {
      const navKey = stepNavKey(step, idx);
      const active = state.activeNav === navKey;
      const st = String(step?.status || "pending");
      const interrupted = st === "in_progress" && String(step?.note || "").startsWith("[中断");
      const stCls = st === "done"
        ? "is-done"
        : interrupted
          ? "is-interrupted"
          : st === "in_progress"
            ? "is-progress"
            : st === "skipped"
              ? "is-skipped"
              : "";
      const mark = st === "done" ? "✓" : st === "in_progress" ? "▶" : st === "skipped" ? "–" : "○";
      const label = String(step?.title || step?.id || `阶段 ${idx + 1}`);
      return `
        <button type="button" class="pd-nav-item ${stCls}${active ? " is-active" : ""}" data-nav="${esc(navKey)}" title="${esc(label)}"${active ? ' aria-current="page"' : ""}>
          <span class="pd-nav-mark" aria-hidden="true">${mark}</span>
          <span class="pd-nav-label">${esc(label)}</span>
        </button>`;
    }).join("");

    sidebar.innerHTML = `
      <button type="button" class="pd-nav-item${overviewActive ? " is-active" : ""}" data-nav="overview"${overviewActive ? ' aria-current="page"' : ""}>
        <span class="pd-nav-mark" aria-hidden="true">◉</span>
        <span class="pd-nav-label">总览</span>
      </button>
      <div class="pd-nav-divider"><span>执行阶段</span><span>${steps.length}</span></div>
      ${steps.length ? stepBtns : '<div class="pd-muted-hint" style="padding:4px 9px;">暂无执行阶段</div>'}
    `;
  }

  function renderOverviewPane(plan) {
    const draft = state.draft || buildDraftFromPlan(plan);
    const editable = isEditable(plan);
    const dis = editable ? "" : " disabled";
    const files = Array.isArray(plan.target_files) ? plan.target_files : [];
    const planDiff = normDifficulty(plan.difficulty, "medium");

    const reuseHtml = plan.reuse_checked
      ? `<div class="pd-reuse is-ok"><strong>✓ 已查证记忆与现有框架</strong>${plan.reuse_note ? `<div class="pd-reuse-note">${esc(plan.reuse_note)}</div>` : ""}</div>`
      : `<div class="pd-reuse is-warn"><strong>! 未查证（${esc(plan.reuse_note || "未填写原因")}）</strong></div>`;

    const filesHtml = files.length
      ? files.map((f) => `<code class="pd-file-chip">${esc(f)}</code>`).join("")
      : '<span class="pd-muted-hint">未限定具体文件</span>';

    return `
      <section class="pd-card">
        <div class="pd-sec-title"><span>目标</span><span>${esc(plan.project_id || "")}</span></div>
        <p class="pd-goal">${esc(plan.goal || "未填写目标说明")}</p>
        ${reuseHtml}
        <details class="pd-files-details">
          <summary class="pd-files-summary">涉及文件 (${files.length})</summary>
          <div class="pd-files-body"><div class="pd-files">${filesHtml}</div></div>
        </details>
      </section>

      <section class="pd-card">
        <div class="pd-sec-title"><span>收口策略与默认配置</span><span>${editable ? "审批前可微调" : "当前状态只读"}</span></div>
        <div class="pd-diff-row">
          <span class="pd-field-label">评估难度</span>
          <span class="pd-diff-badge diff-${esc(planDiff)}">${esc(DIFF_LABELS[planDiff] || planDiff)}</span>
        </div>
        <div class="pd-defaults-grid">
          <label class="pd-field">
            <span class="pd-field-label">外审时机</span>
            <select class="input" id="pd-review-timing" data-draft-global="review_timing"${dis}>${buildOptions(REVIEW_TIMING_OPTIONS, draft.review_timing)}</select>
          </label>
          <label class="pd-field">
            <span class="pd-field-label">提交方式</span>
            <select class="input" id="pd-commit-mode" data-draft-global="commit_mode"${dis}>${buildOptions(COMMIT_OPTIONS, draft.commit_mode)}</select>
          </label>
          <label class="pd-field">
            <span class="pd-field-label">默认编写方</span>
            <select class="input" id="pd-author-engine" data-draft-global="author_engine"${dis}>${buildOptions(AUTHOR_OPTIONS, draft.author_engine)}</select>
          </label>
        </div>
        <div class="pd-field">
          <span class="pd-field-label">默认复审方</span>
          <div class="pd-reviewers-row">
            ${renderReviewerChips(draft.reviewer_engines, { scope: "global", disabled: !editable })}
          </div>
          <div class="pd-rev-summary" id="pd-rev-coverage">各阶段实际审核覆盖：${esc(buildReviewCoverageText(plan, draft))}</div>
          <div class="pd-helper-note">${esc(REVIEW_HELPER_NOTE)}</div>
        </div>
      </section>

      ${plan.summary ? `<section class="pd-card"><div class="pd-sec-title"><span>结单总结</span></div><p class="pd-goal">${esc(plan.summary)}</p></section>` : ""}
    `;
  }

  function renderStagePane(plan, idx) {
    const steps = Array.isArray(plan.steps) ? plan.steps : [];
    const step = steps[idx];
    if (!step) return renderOverviewPane(plan);

    const draft = state.draft || buildDraftFromPlan(plan);
    const stepDraft = draft.steps[idx] || {
      author_engine: String(step.author_engine || ""),
      reviewer_engines: normReviewersOrNull(
        step.reviewer_engines !== undefined ? step.reviewer_engines : step.reviewer_engine,
      ),
    };
    const editable = isEditable(plan);
    const st = String(step.status || "pending");
    const interrupted = st === "in_progress" && String(step.note || "").startsWith("[中断");
    const headCls = st === "done"
      ? "is-done"
      : interrupted
        ? "is-interrupted"
        : st === "in_progress"
          ? "is-progress"
          : "";
    const mark = st === "done" ? "✓" : st === "in_progress" ? "▶" : st === "skipped" ? "–" : "○";
    const stLabel = interrupted ? "中断可续" : (STEP_STATUS_LABELS[st] || "待执行");
    const planDiff = normDifficulty(plan.difficulty, "medium");
    const effDiff = normDifficulty(step.difficulty, planDiff);
    const title = String(step.title || step.id || `阶段 ${idx + 1}`);

    let cfgHtml = "";
    if (editable) {
      cfgHtml = `
        <div class="pd-stage-cfg-row">
          <label class="pd-inline-ctl"><span>编写方</span>
            <select class="input" data-step-field="author_engine" data-step-idx="${idx}">${buildOptions(STEP_AUTHOR_OPTIONS, stepDraft.author_engine)}</select>
          </label>
          <div class="pd-inline-ctl"><span>复审方</span>
            ${renderReviewerChips(stepDraft.reviewer_engines, {
              scope: "step",
              stepIndex: idx,
              disabled: false,
              inheritedReviewers: draft.reviewer_engines,
            })}
          </div>
        </div>`;
    } else {
      const pills = [];
      const authorLabel = stepDraft.author_engine ? (AUTHOR_LABELS[stepDraft.author_engine] || stepDraft.author_engine) : "沿用默认";
      pills.push(`<span class="pill">编写: ${esc(authorLabel)}</span>`);
      const isInherit = stepDraft.reviewer_engines === null || stepDraft.reviewer_engines === undefined;
      const effRevs = resolveStepReviewers(draft, stepDraft);
      const revText = effRevs.length
        ? effRevs.map((k) => REVIEWER_LABELS[k] || k).join(" + ")
        : "无审核";
      pills.push(`<span class="pill">复审: ${esc(revText)}${isInherit ? "（沿用默认）" : ""}</span>`);
      if (step.job_id) pills.push(`<span class="pill">${esc(step.job_id)}</span>`);
      cfgHtml = `<div class="pd-step-pills">${pills.join("")}</div>`;
    }

    const note = String(step.note || "").trim();
    const noteHtml = note
      ? `<div class="pd-step-note${note.startsWith("[中断") ? " is-interrupted" : ""}">${esc(note)}</div>`
      : "";

    return `
      <section class="pd-card">
        <div class="pd-stage-head ${headCls}">
          <span class="pd-step-mark" aria-hidden="true">${mark}</span>
          <h2 class="pd-stage-title">${esc(title)}</h2>
          <span class="pd-diff-badge diff-${esc(effDiff)}">难度：${esc(DIFF_LABELS[effDiff] || effDiff)}</span>
          <span class="pd-step-st-label">${esc(stLabel)}</span>
        </div>

        <div class="pd-stage-section">
          <div class="pd-sec-title"><span>改动内容</span></div>
          ${renderBulletsHtml(step.what)}
        </div>

        <div class="pd-stage-section">
          <div class="pd-sec-title"><span>预期效果</span></div>
          ${renderBulletsHtml(step.why)}
        </div>

        ${noteHtml}
      </section>

      <section class="pd-card">
        <div class="pd-sec-title"><span>本阶段执行配置</span><span>${editable ? "审批前可微调" : "当前状态只读"}</span></div>
        ${cfgHtml}
      </section>
    `;
  }

  function applyCardEnterAnim(container) {
    if (!container) return;
    const stagger = Number(readAnimPrefs?.()?.staggerMs ?? 70);
    container.querySelectorAll(".pd-card").forEach((card, idx) => {
      card.style.setProperty("--pd-enter-delay", `${Math.min(idx, 5) * stagger}ms`);
      card.classList.add("pd-card-enter");
    });
  }

  function renderDetailPane(plan, { animate = true } = {}) {
    const detail = document.getElementById("pd-detail");
    if (!detail) return;
    if (!plan) {
      detail.innerHTML = '<div class="pd-empty">未找到对应规划，请从侧栏规划列表重新打开。</div>';
      return;
    }
    if (state.activeNav === "overview") {
      detail.innerHTML = renderOverviewPane(plan);
      if (animate) applyCardEnterAnim(detail);
      return;
    }
    const steps = Array.isArray(plan.steps) ? plan.steps : [];
    const idx = steps.findIndex((s, i) => stepNavKey(s, i) === state.activeNav);
    detail.innerHTML = idx >= 0 ? renderStagePane(plan, idx) : renderOverviewPane(plan);
    if (animate) applyCardEnterAnim(detail);
  }

  function renderPlan() {
    const plan = state.plan;
    ensureValidActiveNav(plan);
    renderHeader(plan);
    renderFooter(plan);
    renderSidebar(plan);
    renderDetailPane(plan);
  }

  function syncEmptyHint(groupEl) {
    if (!groupEl) return;
    const anyPressed = Boolean(groupEl.querySelector('.pd-rev-chip[aria-pressed="true"]'));
    let hint = groupEl.querySelector("[data-rev-empty-hint]");
    if (!anyPressed && !hint) {
      hint = document.createElement("span");
      hint.className = "pd-muted-hint";
      hint.dataset.revEmptyHint = "1";
      hint.textContent = "无审核";
      groupEl.appendChild(hint);
    } else if (anyPressed && hint) {
      hint.remove();
    }
  }

  function syncOverviewCoverage() {
    const covEl = document.getElementById("pd-rev-coverage");
    if (covEl && state.plan) {
      covEl.textContent = `各阶段实际审核覆盖：${buildReviewCoverageText(state.plan, state.draft)}`;
    }
  }

  function collectUpdates() {
    const plan = state.plan;
    if (!plan) return null;
    const draft = state.draft || buildDraftFromPlan(plan);
    const stepOverrides = {};
    (Array.isArray(plan.steps) ? plan.steps : []).forEach((step, idx) => {
      const sid = String(step?.id || "").trim(), sd = draft.steps[idx];
      if (!sid || !sd) return;
      stepOverrides[sid] = { author_engine: sd.author_engine, reviewer_engines: sd.reviewer_engines === null ? null : [...sd.reviewer_engines] };
    });
    return {
      review_timing: draft.review_timing, commit_mode: draft.commit_mode,
      author_engine: draft.author_engine, reviewer_engines: [...draft.reviewer_engines], stepOverrides,
    };
  }

  function applyLoadedPlan(plan, resetNav = false) {
    state.plan = plan;
    state.draft = buildDraftFromPlan(plan);
    state.dirty = false;
    if (resetNav) state.activeNav = "overview";
    renderPlan();
  }

  const planFingerprint = (p) => (p ? JSON.stringify([p.id, p.updated_at, p.revision, p.approved_revision, p.status, p.archived_at, p.change_version, p.steps]) : "");

  async function loadPlan(planId, opts = {}) {
    const silent = Boolean(opts?.silent);
    const pid = String(planId ?? state.planId ?? "").trim();
    const switchedPlan = pid !== state.planId;
    state.planId = pid;
    const gen = ++state.loadGen;
    if (!pid) { applyLoadedPlan(null, true); setFooterStatus("未指定规划 ID"); return; }
    if (!silent) setFooterStatus("正在加载...");
    const res = await dispatch("plans.get", { id: pid });
    if (gen !== state.loadGen) return;
    if (silent && (state.dirty || state.busy || state.saving)) {
      if (state.dirty && !state.saving && res?.ok && res.data?.plan && planFingerprint(res.data.plan) !== planFingerprint(state.plan)) {
        setFooterStatus("规划已更新，请刷新");
      }
      return;
    }
    if (!res?.ok || !res.data?.plan) {
      if (silent) return;
      applyLoadedPlan(null, true);
      const msg = res?.error?.message || "加载规划失败";
      setFooterStatus(msg, "err"); toast(msg, true); return;
    }
    if (silent && !switchedPlan && planFingerprint(res.data.plan) === planFingerprint(state.plan)) return;
    applyLoadedPlan(res.data.plan, switchedPlan);
    setFooterStatus(`已加载 · v${state.plan.revision || 1}`);
  }

  function enqueueAutoSave() {
    if (!state.plan || !isEditable(state.plan)) return Promise.resolve(true);
    state.dirty = true;
    state.autoSaveQueued = true;
    syncResetDefaultBtn();
    if (state.autoSavePromise) return state.autoSavePromise;
    state.autoSavePromise = (async () => {
      state.saving = true;
      let ok = true;
      try {
        while (state.autoSaveQueued && state.plan && isEditable(state.plan)) {
          state.autoSaveQueued = false;
          const planId = state.plan.id;
          const saveGen = state.loadGen;
          const updates = collectUpdates();
          if (!updates) break;
          setFooterStatus("保存中…");
          const res = await dispatch("plans.upsert", {
            id: planId,
            projectId: state.plan.project_id || "",
            expectedRevision: state.plan.revision,
            ...updates,
          });
          if (state.planId !== planId || saveGen !== state.loadGen) return false;
          if (!res?.ok || !res.data?.plan) {
            ok = false;
            await handleActionFailure(res, "自动保存失败", planId);
            break;
          }
          state.plan = res.data.plan;
          renderHeader(state.plan);
          syncResetDefaultBtn();
          if (!state.autoSaveQueued) {
            state.dirty = false;
            setFooterStatus(`已自动保存 · v${state.plan.revision || 1}`, "ok");
          }
        }
      } finally {
        state.saving = false;
        state.autoSavePromise = null;
      }
      return ok;
    })();
    return state.autoSavePromise;
  }

  async function flushAutoSave() {
    if (state.autoSavePromise) {
      const ok = await state.autoSavePromise;
      if (!ok) return false;
    }
    if (state.dirty && state.plan && isEditable(state.plan)) {
      return enqueueAutoSave();
    }
    return true;
  }

  async function handleActionFailure(res, fallbackMsg, planId) {
    const msg = res?.error?.message || fallbackMsg;
    const code = String(res?.error?.code || "");
    setFooterStatus(msg, "err");
    toast(msg, true);
    if (/revision|conflict|stale|版本|冲突/i.test(`${code} ${msg}`)) {
      const reload = await confirmModal(
        "规划版本已更新",
        `${msg}\n\n是否立即刷新加载最新版本？（当前未保存微调将被覆盖）`,
        "立即刷新",
        false,
      );
      if (reload) await loadPlan(planId);
    }
  }

  async function handleAction(action) {
    if (state.busy || !state.plan) return;
    const plan = state.plan;
    const id = plan.id;
    const expectedRevision = plan.revision;
    const finishPlan = async (res, failMsg, okMsg, toastMsg = okMsg) => {
      if (!res?.ok || !res.data?.plan) { await handleActionFailure(res, failMsg, id); return; }
      applyLoadedPlan(res.data.plan, false);
      setFooterStatus(typeof okMsg === "function" ? okMsg(state.plan) : okMsg, "ok");
      toast(toastMsg);
    };
    state.busy = true;
    try {
      if (action === "reset_defaults") {
        const defDraft = buildDraftFromDefaults(plan);
        if (!defDraft || !canResetDefaults(plan, state.draft)) return;
        state.draft = defDraft;
        renderDetailPane(state.plan, { animate: false });
        syncResetDefaultBtn();
        const savedOk = await enqueueAutoSave();
        if (savedOk) toast("已恢复默认配置");
      } else if (action === "activate") {
        if (!(await flushAutoSave())) return;
        const latestPlan = state.plan;
        if (!latestPlan) return;
        setFooterStatus("正在激活规划...");
        const res = await dispatch("plans.activate", { id: latestPlan.id, expectedRevision: latestPlan.revision, updates: collectUpdates() });
        await finishPlan(res, "激活失败", "已激活规划");
      } else if (action === "pause") {
        if (state.autoSavePromise) await state.autoSavePromise;
        state.autoSaveQueued = false;
        state.loadGen++;
        setFooterStatus("正在暂停规划...");
        await finishPlan(await dispatch("plans.pause", { id }), "暂停失败", "已暂停规划");
      } else if (action === "resume") {
        if (state.autoSavePromise) await state.autoSavePromise;
        state.autoSaveQueued = false;
        state.loadGen++;
        const rev = state.plan?.revision ?? expectedRevision;
        setFooterStatus("正在恢复执行...");
        await finishPlan(await dispatch("plans.activate", { id, expectedRevision: rev }), "恢复执行失败", "已恢复执行");
      } else if (action === "force_complete") {
        const waiveReason = await promptWaiveReasonModal(plan.title || id);
        if (!waiveReason) return;
        if (state.autoSavePromise) await state.autoSavePromise;
        state.autoSaveQueued = false;
        state.loadGen++;
        const rev = state.plan?.revision ?? expectedRevision;
        setFooterStatus("正在强制结单...");
        const res = await dispatch("plans.complete", { id, expectedRevision: rev, force: true, waiveReason });
        await finishPlan(res, "强制结单失败", "已强制结单（豁免）");
      } else if (action === "archive" || action === "unarchive") {
        if (!(await flushAutoSave())) return;
        state.autoSaveQueued = false;
        state.loadGen++;
        const archived = action === "archive";
        setFooterStatus(archived ? "正在归档..." : "正在取消归档...");
        const res = await dispatch("plans.archive", { id, archived });
        if (!res?.ok) { await handleActionFailure(res, archived ? "归档失败" : "取消归档失败", id); return; }
        if (res.data?.plan) applyLoadedPlan(res.data.plan, false);
        else { state.dirty = false; renderPlan(); }
        const okText = archived ? "已归档规划" : "已取消归档";
        setFooterStatus(okText, "ok");
        toast(okText);
      } else if (action === "delete") {
        if (!(await confirmModal("删除规划", `确认永久删除「${plan.title || id}」？`, "确认删除", true))) return;
        state.autoSaveQueued = false;
        state.loadGen++;
        setFooterStatus("正在删除...");
        const res = await dispatch("plans.delete", { id });
        if (!res?.ok) { await handleActionFailure(res, "删除失败", id); return; }
        state.planId = "";
        applyLoadedPlan(null, true);
        setFooterStatus("已删除规划", "ok");
        toast("已删除规划");
      }
    } finally {
      state.busy = false;
    }
  }

  function bindEvents() {
    document.getElementById("btn-pd-refresh")?.addEventListener("click", () => {
      loadPlan(state.planId);
    });

    document.getElementById("pd-sidebar")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-nav]");
      if (!btn || !state.plan) return;
      const target = String(btn.dataset.nav || "overview");
      if (target === state.activeNav) return;
      state.activeNav = target;
      renderSidebar(state.plan);
      renderDetailPane(state.plan);
      const detail = document.getElementById("pd-detail");
      if (detail) detail.scrollTop = 0;
    });

    const detail = document.getElementById("pd-detail");
    detail?.addEventListener("click", (e) => {
      const chip = e.target.closest(".pd-rev-chip");
      if (!chip || chip.disabled || !state.draft) return;
      const key = String(chip.dataset.revKey || "");
      if (!key) return;
      const groupEl = chip.closest("[data-rev-group]");
      if (chip.dataset.revScope === "global") {
        state.draft.reviewer_engines = toggleDraftReviewer(state.draft.reviewer_engines, key);
        const pressed = state.draft.reviewer_engines.includes(key) ? "true" : "false";
        chip.setAttribute("aria-pressed", pressed);
        syncEmptyHint(groupEl);
        syncOverviewCoverage();
      } else if (chip.dataset.revScope === "step") {
        const idx = Number(chip.dataset.stepIdx);
        const sd = Number.isInteger(idx) ? state.draft.steps[idx] : null;
        if (sd) {
          if (key === "__inherit__") {
            sd.reviewer_engines = null;
          } else {
            const base = sd.reviewer_engines === null
              ? normReviewers(state.draft.reviewer_engines)
              : sd.reviewer_engines;
            sd.reviewer_engines = toggleDraftReviewer(base, key);
          }
          if (groupEl) {
            groupEl.outerHTML = renderReviewerChips(sd.reviewer_engines, {
              scope: "step",
              stepIndex: idx,
              disabled: false,
              inheritedReviewers: state.draft.reviewer_engines,
            });
          }
        }
      }
      enqueueAutoSave().catch(() => {});
    });

    detail?.addEventListener("change", (e) => {
      const el = e.target;
      if (!el.matches("select.input") || !state.draft) return;
      const g = el.dataset.draftGlobal;
      if (g === "review_timing") state.draft.review_timing = normReviewTiming(el.value);
      else if (g === "commit_mode") state.draft.commit_mode = normCommitMode(el.value);
      else if (g === "author_engine") state.draft.author_engine = String(el.value || "");
      else if (el.dataset.stepField === "author_engine") {
        const idx = Number(el.dataset.stepIdx);
        if (Number.isInteger(idx) && state.draft.steps[idx]) state.draft.steps[idx].author_engine = String(el.value || "");
      }
      enqueueAutoSave().catch(() => {});
    });

    document.getElementById("pd-foot-actions")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-pd-action]");
      if (btn) handleAction(btn.dataset.pdAction).catch(() => {});
    });
  }

  let _broadcastTimer = null;
  window.__gbOpenPlanDetail = (planId) => loadPlan(planId);
  window.__gbOnStateChanged = () => {
    if (!state.planId || state.busy || state.saving) return;
    if (state.dirty) { setFooterStatus("规划已更新，请刷新"); return; }
    if (_broadcastTimer) clearTimeout(_broadcastTimer);
    _broadcastTimer = setTimeout(() => {
      _broadcastTimer = null;
      if (!state.planId || state.busy || state.saving) return;
      if (state.dirty) { setFooterStatus("规划已更新，请刷新"); return; }
      loadPlan(state.planId, { silent: true }).catch(() => {});
    }, 250);
  };

  function boot() {
    applyTheme(); applyAnimPrefs?.(); syncAnimOffAttr(); bindEvents();
    window.addEventListener("storage", (ev) => {
      if (ev.key === "gb_plus_theme") applyTheme();
      else if (ev.key === "gb_plus_anim_prefs") { applyAnimPrefs?.(); syncAnimOffAttr(); }
    });
    const initialId = new URLSearchParams(window.location.search).get("planId") || "";
    const start = () => { Promise.resolve(syncSavedTheme()).finally(syncAnimOffAttr); loadPlan(initialId); };
    if (api()) start();
    else window.addEventListener("pywebviewready", start, { once: true });
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
