(() => {
  "use strict";

  const { api, dispatch, esc, toast: rawToast, applyTheme, syncSavedTheme, showConfirm } = window.GBUiCommon;
  const toast = (msg, isErr = false) => rawToast(msg, isErr, 3000);

  const REVIEW_TIMING_OPTIONS = [
    ["end", "完成后统一审"],
    ["per_step", "每阶段立即审"],
  ];
  const COMMIT_OPTIONS = [
    ["manual", "手动提交"],
    ["auto_end", "全部完成后自动提交"],
    ["auto_step", "每阶段完成后自动提交"],
  ];
  const AUTHOR_OPTIONS = [
    ["", "自动路由"],
    ["agy", "AGY"],
    ["codex", "Codex"],
    ["gemini_web", "分身"],
    ["host", "主控"],
  ];
  const STEP_AUTHOR_OPTIONS = [
    ["", "沿用默认"],
    ["agy", "AGY"],
    ["codex", "Codex"],
    ["gemini_web", "分身"],
    ["host", "主控"],
  ];
  const REVIEWER_CHIPS = [
    ["self", "自审自检"],
    ["scout", "小模型复核"],
    ["gemini", "Gemini 外审"],
    ["copilot", "Copilot 外审"],
  ];
  const DIFF_LABELS = { low: "低", medium: "中", high: "高" };
  const AUTHOR_LABELS = { agy: "AGY", codex: "Codex", gemini_web: "分身", host: "主控" };
  const REVIEWER_LABELS = {
    self: "自审自检",
    scout: "小模型复核",
    gemini: "Gemini 外审",
    copilot: "Copilot 外审",
  };
  const STEP_STATUS_LABELS = { done: "已完成", in_progress: "进行中", skipped: "已跳过", pending: "待执行" };
  const REVIEW_HELPER_NOTE = "自审自检与小模型复核每阶段当下执行；外审按顶层时机统一或逐段执行";

  const state = {
    planId: "",
    plan: null,
    draft: null,
    activeNav: "overview",
    dirty: false,
    busy: false,
    loadGen: 0,
  };

  function normCommitMode(raw) {
    const val = String(raw || "manual").trim().toLowerCase();
    if (val === "auto") return "auto_end";
    return val === "auto_end" || val === "auto_step" ? val : "manual";
  }

  function normReviewTiming(raw) {
    const val = String(raw || "end").trim().toLowerCase();
    return val === "per_step" ? "per_step" : "end";
  }

  function normDifficulty(raw, fallback = "medium") {
    const val = String(raw || "").trim().toLowerCase();
    return val === "low" || val === "medium" || val === "high" ? val : fallback;
  }

  function normReviewers(raw) {
    const arr = Array.isArray(raw)
      ? raw
      : String(raw || "").split(/[+,，、;/|\s]+/);
    const found = new Set();
    for (const item of arr) {
      const tok = String(item || "").trim().toLowerCase();
      if (!tok || tok === "none" || tok === "off" || tok === "无" || tok === "无审核") continue;
      if (tok === "self" || tok.includes("self") || tok.includes("自审") || tok.includes("自检")) found.add("self");
      if (tok.includes("scout") || tok.includes("小模型")) found.add("scout");
      if (tok.includes("gemini")) found.add("gemini");
      if (tok.includes("copilot")) found.add("copilot");
    }
    return REVIEWER_CHIPS.map(([k]) => k).filter((k) => found.has(k));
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
      reviewer_engines: normReviewers(s?.reviewer_engines ?? s?.reviewer_engine),
    }));
    return {
      review_timing: normReviewTiming(plan.review_timing),
      commit_mode: normCommitMode(plan.commit_mode),
      author_engine: String(plan.author_engine || ""),
      reviewer_engines: normReviewers(plan.reviewer_engines ?? plan.reviewer_engine),
      steps,
    };
  }

  function parsePlainBullets(raw) {
    const text = String(raw || "")
      .replace(/\\r\\n/g, "\n")
      .replace(/\\n/g, "\n")
      .replace(/\r\n/g, "\n");
    return text
      .split("\n")
      .map((line) => line.trim().replace(/^[-•*·]\s*/, "").trim())
      .filter(Boolean);
  }

  function renderBulletsHtml(raw) {
    const items = parsePlainBullets(raw);
    if (!items.length) return '<span class="pd-muted-hint">未填写</span>';
    return `<ul class="pd-bullet-list">${items.map((item) => `<li>${esc(item)}</li>`).join("")}</ul>`;
  }

  function statusMeta(plan) {
    const steps = Array.isArray(plan?.steps) ? plan.steps : [];
    const inProg = steps.find((s) => s && s.status === "in_progress");
    const interrupted = plan?.status === "active" && Boolean(inProg && String(inProg.note || "").startsWith("[中断"));
    if (interrupted) {
      return {
        cls: "st-interrupted",
        label: "中断可续",
        svg: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M8 2.5A5.5 5.5 0 1 1 3.2 5.2"/><path d="M3 2.5v3h3"/></svg>',
      };
    }
    const map = {
      active: {
        cls: "st-active",
        label: "执行中",
        svg: '<svg viewBox="0 0 16 16" fill="currentColor"><path d="M4.5 3.2 12.8 8l-8.3 4.8V3.2Z"/></svg>',
      },
      pending_approval: {
        cls: "st-pending",
        label: "待审批",
        svg: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7"><circle cx="8" cy="8" r="5.5"/><path d="M8 5v3.2l2.1 1.3" stroke-linecap="round"/></svg>',
      },
      paused: {
        cls: "st-paused",
        label: "已暂停",
        svg: '<svg viewBox="0 0 16 16" fill="currentColor"><rect x="4" y="3.2" width="2.8" height="9.6" rx="0.8"/><rect x="9.2" y="3.2" width="2.8" height="9.6" rx="0.8"/></svg>',
      },
      done: {
        cls: "st-done",
        label: "已完成",
        svg: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m3.5 8.3 3 3 6-6.3"/></svg>',
      },
      draft: {
        cls: "st-draft",
        label: "草稿",
        svg: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M11.3 2.7a1.5 1.5 0 0 1 2.1 2.1L6 12.2l-3 .8.8-3 7.5-7.3Z"/></svg>',
      },
    };
    return map[plan?.status] || map.draft;
  }

  function isEditable(plan) {
    return Boolean(plan && (plan.status === "draft" || plan.status === "pending_approval"));
  }

  function buildOptions(options, current) {
    const val = String(current ?? "");
    const list = options.some(([k]) => k === val) ? options : [...options, [val, val]];
    return list
      .map(([k, label]) => `<option value="${esc(k)}"${k === val ? " selected" : ""}>${esc(label)}</option>`)
      .join("");
  }

  function setFooterStatus(text, tone = "") {
    const el = document.getElementById("pd-foot-status");
    if (!el) return;
    el.textContent = text || "";
    el.className = "pd-foot-status" + (tone === "err" ? " is-err" : tone === "ok" ? " is-ok" : "");
  }

  function confirmModal(title, body, okLabel = "确认", danger = false) {
    const okBtn = document.getElementById("pd-modal-ok");
    if (okBtn) {
      okBtn.className = danger ? "btn btn-danger-soft btn-sm" : "btn btn-primary btn-sm";
    }
    return showConfirm({
      backdrop: document.getElementById("pd-modal"),
      titleEl: document.getElementById("pd-modal-title"),
      bodyEl: document.getElementById("pd-modal-body"),
      okBtn,
      cancelBtn: document.getElementById("pd-modal-cancel"),
      title,
      body,
      okLabel,
    });
  }

  function renderReviewerChips(selected, { scope, stepIndex = -1, disabled = false }) {
    const activeSet = new Set(normReviewers(selected));
    const chips = REVIEWER_CHIPS.map(([key, label]) => {
      const pressed = activeSet.has(key) ? "true" : "false";
      const attrs = scope === "global"
        ? `data-rev-scope="global" data-rev-key="${esc(key)}"`
        : `data-rev-scope="step" data-step-idx="${stepIndex}" data-rev-key="${esc(key)}"`;
      return `<button type="button" class="pd-rev-chip" aria-pressed="${pressed}" ${attrs}${disabled ? " disabled" : ""}>${esc(label)}</button>`;
    }).join("");
    const hint = activeSet.size === 0 ? '<span class="pd-muted-hint" data-rev-empty-hint>无审核</span>' : "";
    return `<div class="pd-chip-group" data-rev-group="${scope === "global" ? "global" : `step-${stepIndex}`}">${chips}${hint}</div>`;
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
    if (ico) {
      ico.className = `pd-st-ico ${meta.cls}`;
      ico.innerHTML = meta.svg;
    }
    if (titleEl) {
      titleEl.textContent = plan.title || plan.id || "未命名规划";
      titleEl.title = plan.title || plan.id || "";
    }
    if (badgeEl) {
      badgeEl.className = `pd-badge ${meta.cls}`;
      badgeEl.textContent = meta.label;
    }
    if (revEl) {
      revEl.textContent = `v${Number(plan.revision || 1)}`;
    }
    document.title = `${plan.title || "规划详情"} - 规划详情`;
  }

  function renderFooter(plan) {
    const actionsEl = document.getElementById("pd-foot-actions");
    if (!actionsEl) return;
    if (!plan) {
      actionsEl.innerHTML = "";
      return;
    }
    const btns = [];
    if (isEditable(plan)) {
      btns.push('<button type="button" class="btn btn-secondary btn-sm" data-pd-action="save">保存微调</button>');
      btns.push('<button type="button" class="btn btn-primary btn-sm" data-pd-action="activate">同意并激活</button>');
    } else if (plan.status === "active") {
      btns.push('<button type="button" class="btn btn-secondary btn-sm" data-pd-action="pause">暂停</button>');
    } else if (plan.status === "paused") {
      btns.push('<button type="button" class="btn btn-primary btn-sm" data-pd-action="resume">恢复执行</button>');
    }
    btns.push('<button type="button" class="btn btn-secondary btn-sm" data-pd-action="archive">归档</button>');
    btns.push('<button type="button" class="btn btn-danger-soft btn-sm" data-pd-action="delete">删除</button>');
    actionsEl.innerHTML = btns.join("");
  }

  function ensureValidActiveNav(plan) {
    if (!plan || state.activeNav === "overview") {
      state.activeNav = "overview";
      return;
    }
    const steps = Array.isArray(plan.steps) ? plan.steps : [];
    const exists = steps.some((s, idx) => stepNavKey(s, idx) === state.activeNav);
    if (!exists) state.activeNav = "overview";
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
      reviewer_engines: normReviewers(step.reviewer_engines ?? step.reviewer_engine),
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
            ${renderReviewerChips(stepDraft.reviewer_engines, { scope: "step", stepIndex: idx, disabled: false })}
          </div>
        </div>`;
    } else {
      const pills = [];
      const authorLabel = stepDraft.author_engine ? (AUTHOR_LABELS[stepDraft.author_engine] || stepDraft.author_engine) : "沿用默认";
      pills.push(`<span class="pill">编写: ${esc(authorLabel)}</span>`);
      if (stepDraft.reviewer_engines.length) {
        pills.push(`<span class="pill">复审: ${esc(stepDraft.reviewer_engines.map((k) => REVIEWER_LABELS[k] || k).join(" + "))}</span>`);
      } else {
        pills.push('<span class="pill">复审: 无审核</span>');
      }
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

  function renderDetailPane(plan) {
    const detail = document.getElementById("pd-detail");
    if (!detail) return;
    if (!plan) {
      detail.innerHTML = '<div class="pd-empty">未找到对应规划，请从侧栏规划列表重新打开。</div>';
      return;
    }
    if (state.activeNav === "overview") {
      detail.innerHTML = renderOverviewPane(plan);
      return;
    }
    const steps = Array.isArray(plan.steps) ? plan.steps : [];
    const idx = steps.findIndex((s, i) => stepNavKey(s, i) === state.activeNav);
    detail.innerHTML = idx >= 0 ? renderStagePane(plan, idx) : renderOverviewPane(plan);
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

  function collectUpdates() {
    const plan = state.plan;
    if (!plan) return null;
    const draft = state.draft || buildDraftFromPlan(plan);
    const steps = (Array.isArray(plan.steps) ? plan.steps : []).map((step, idx) => {
      const sd = draft.steps[idx];
      return {
        ...step,
        author_engine: sd ? sd.author_engine : String(step.author_engine || ""),
        reviewer_engines: sd ? [...sd.reviewer_engines] : normReviewers(step.reviewer_engines ?? step.reviewer_engine),
      };
    });
    return {
      review_timing: draft.review_timing,
      commit_mode: draft.commit_mode,
      author_engine: draft.author_engine,
      reviewer_engines: [...draft.reviewer_engines],
      steps,
    };
  }

  function applyLoadedPlan(plan, resetNav = false) {
    state.plan = plan;
    state.draft = buildDraftFromPlan(plan);
    state.dirty = false;
    if (resetNav) state.activeNav = "overview";
    renderPlan();
  }

  const planFingerprint = (p) => (p ? JSON.stringify([p.id, p.updated_at, p.revision, p.approved_revision, p.status, p.change_version, p.steps]) : "");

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

  async function checkDirtyBeforeActivate(plan) {
    const chk = await dispatch("plans.check_dirty", { projectId: plan.project_id || "" });
    if (!chk?.ok || !chk.data) return true;
    const running = Array.isArray(chk.data.runningJobs) ? chk.data.runningJobs : [];
    if (running.length > 0) {
      const msg = `当前有运行中委派任务（${running.join(", ")}），禁止激活或切换活跃计划`;
      setFooterStatus(msg, "err");
      toast(msg, true);
      return false;
    }
    if (chk.data.dirty) {
      const files = Array.isArray(chk.data.dirtyFiles) ? chk.data.dirtyFiles : [];
      const preview = files.slice(0, 6).join("\n");
      const more = files.length > 6 ? `\n... 共 ${files.length} 处改动` : "";
      return confirmModal(
        "工作区有未提交改动",
        `当前项目存在 ${files.length || 1} 处未提交改动，激活计划可能与现有改动混入同一 diff。确定继续？${preview ? `\n\n${preview}${more}` : ""}`,
        "仍要激活",
        false,
      );
    }
    return true;
  }

  async function handleAction(action) {
    if (state.busy || !state.plan) return;
    const plan = state.plan;
    const id = plan.id;
    state.busy = true;
    try {
      if (action === "save") {
        const updates = collectUpdates();
        setFooterStatus("正在保存微调...");
        const res = await dispatch("plans.update", { id, updates });
        if (!res?.ok || !res.data?.plan) {
          const msg = res?.error?.message || "保存失败";
          setFooterStatus(msg, "err");
          toast(msg, true);
          return;
        }
        applyLoadedPlan(res.data.plan, false);
        setFooterStatus(`已保存微调 · v${state.plan.revision || 1}`, "ok");
        toast("已保存微调");
        return;
      }

      if (action === "activate") {
        const ok = await checkDirtyBeforeActivate(plan);
        if (!ok) return;
        const updates = collectUpdates();
        setFooterStatus("正在激活规划...");
        const res = await dispatch("plans.activate", { id, updates });
        if (!res?.ok || !res.data?.plan) {
          const msg = res?.error?.message || "激活失败";
          setFooterStatus(msg, "err");
          toast(msg, true);
          return;
        }
        applyLoadedPlan(res.data.plan, false);
        setFooterStatus("已激活规划", "ok");
        toast("已激活规划");
        return;
      }

      if (action === "pause") {
        setFooterStatus("正在暂停规划...");
        const res = await dispatch("plans.pause", { id });
        if (!res?.ok || !res.data?.plan) {
          const msg = res?.error?.message || "暂停失败";
          setFooterStatus(msg, "err");
          toast(msg, true);
          return;
        }
        applyLoadedPlan(res.data.plan, false);
        setFooterStatus("已暂停规划", "ok");
        toast("已暂停规划");
        return;
      }

      if (action === "resume") {
        const ok = await checkDirtyBeforeActivate(plan);
        if (!ok) return;
        setFooterStatus("正在恢复执行...");
        const res = await dispatch("plans.activate", { id });
        if (!res?.ok || !res.data?.plan) {
          const msg = res?.error?.message || "恢复执行失败";
          setFooterStatus(msg, "err");
          toast(msg, true);
          return;
        }
        applyLoadedPlan(res.data.plan, false);
        setFooterStatus("已恢复执行", "ok");
        toast("已恢复执行");
        return;
      }

      if (action === "archive") {
        setFooterStatus("正在归档...");
        const res = await dispatch("plans.archive", { id, archived: true });
        if (!res?.ok) {
          const msg = res?.error?.message || "归档失败";
          setFooterStatus(msg, "err");
          toast(msg, true);
          return;
        }
        if (res.data?.plan) applyLoadedPlan(res.data.plan, false);
        else { state.dirty = false; renderPlan(); }
        setFooterStatus("已归档规划", "ok");
        toast("已归档规划");
        return;
      }

      if (action === "delete") {
        const ok = await confirmModal("删除规划", `确认永久删除「${plan.title || id}」？`, "确认删除", true);
        if (!ok) return;
        setFooterStatus("正在删除...");
        const res = await dispatch("plans.delete", { id });
        if (!res?.ok) {
          const msg = res?.error?.message || "删除失败";
          setFooterStatus(msg, "err");
          toast(msg, true);
          return;
        }
        state.planId = "";
        applyLoadedPlan(null, true);
        setFooterStatus("已删除规划", "ok");
        toast("已删除规划");
      }
    } finally {
      state.busy = false;
    }
  }

  function toggleDraftReviewer(list, key) {
    const set = new Set(normReviewers(list));
    if (set.has(key)) set.delete(key);
    else set.add(key);
    return REVIEWER_CHIPS.map(([k]) => k).filter((k) => set.has(k));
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
      if (chip.dataset.revScope === "global") {
        state.draft.reviewer_engines = toggleDraftReviewer(state.draft.reviewer_engines, key);
        const pressed = state.draft.reviewer_engines.includes(key) ? "true" : "false";
        chip.setAttribute("aria-pressed", pressed);
      } else if (chip.dataset.revScope === "step") {
        const idx = Number(chip.dataset.stepIdx);
        if (Number.isInteger(idx) && state.draft.steps[idx]) {
          state.draft.steps[idx].reviewer_engines = toggleDraftReviewer(state.draft.steps[idx].reviewer_engines, key);
          const pressed = state.draft.steps[idx].reviewer_engines.includes(key) ? "true" : "false";
          chip.setAttribute("aria-pressed", pressed);
        }
      }
      syncEmptyHint(chip.closest("[data-rev-group]"));
      state.dirty = true;
      setFooterStatus("有未保存的微调");
    });

    detail?.addEventListener("change", (e) => {
      const el = e.target;
      if (!el.matches("select.input") || !state.draft) return;
      const globalField = el.dataset.draftGlobal;
      if (globalField === "review_timing") {
        state.draft.review_timing = normReviewTiming(el.value);
      } else if (globalField === "commit_mode") {
        state.draft.commit_mode = normCommitMode(el.value);
      } else if (globalField === "author_engine") {
        state.draft.author_engine = String(el.value || "");
      } else if (el.dataset.stepField === "author_engine") {
        const idx = Number(el.dataset.stepIdx);
        if (Number.isInteger(idx) && state.draft.steps[idx]) {
          state.draft.steps[idx].author_engine = String(el.value || "");
        }
      }
      state.dirty = true;
      setFooterStatus("有未保存的微调");
    });

    document.getElementById("pd-foot-actions")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-pd-action]");
      if (btn) handleAction(btn.dataset.pdAction).catch(() => {});
    });
  }

  let _broadcastTimer = null;
  window.__gbOpenPlanDetail = (planId) => loadPlan(planId);
  window.__gbOnStateChanged = () => {
    if (!state.planId || state.dirty || state.busy) return;
    if (_broadcastTimer) clearTimeout(_broadcastTimer);
    _broadcastTimer = setTimeout(() => {
      _broadcastTimer = null;
      if (state.planId && !state.dirty && !state.busy) loadPlan(state.planId, { silent: true }).catch(() => {});
    }, 250);
  };

  function boot() {
    applyTheme();
    bindEvents();
    window.addEventListener("storage", (ev) => {
      if (ev.key === "gb_plus_theme") applyTheme();
    });
    const params = new URLSearchParams(window.location.search);
    const initialId = params.get("planId") || "";
    const start = () => {
      syncSavedTheme();
      loadPlan(initialId);
    };
    if (api()) start();
    else window.addEventListener("pywebviewready", start, { once: true });
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
