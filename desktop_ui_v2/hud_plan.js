(() => {
  "use strict";

  const DIFF_LABELS = { low: "低", medium: "中", high: "高" };
  const COMMIT_LABELS = {
    manual: "手动提交",
    auto_end: "完工提交",
    auto_step: "逐段提交",
    auto: "完工提交",
  };
  const AUTHOR_PILL_LABELS = {
    agy: "AGY编写",
    codex: "Codex编写",
    gemini_web: "分身编写",
    host: "主控编写",
  };
  const REVIEWER_ORDER = ["self", "scout", "gemini", "copilot"];
  const REVIEWER_LABELS = {
    self: "自审自检",
    scout: "小模型复核",
    gemini: "Gemini外审",
    copilot: "Copilot外审",
  };
  const PLAN_MODE_TIPS = {
    off: "规划门禁：已关闭",
    major: "规划门禁：重要改动",
    strict: "规划门禁：严格门禁",
  };

  function normPlanMode(raw) {
    const val = String(raw || "off").trim().toLowerCase();
    return val === "major" || val === "strict" ? val : "off";
  }

  function normReviewers(raw) {
    const arr = Array.isArray(raw)
      ? raw
      : String(raw || "").split(/[+,，、\s]+/);
    const found = new Set();
    for (const item of arr) {
      const tok = String(item || "").trim().toLowerCase();
      if (!tok || tok === "none" || tok === "off" || tok === "无" || tok === "无审核") continue;
      if (tok === "self" || tok.includes("self") || tok.includes("自审") || tok.includes("自检")) found.add("self");
      if (tok.includes("scout") || tok.includes("小模型")) found.add("scout");
      if (tok.includes("gemini")) found.add("gemini");
      if (tok.includes("copilot")) found.add("copilot");
    }
    return REVIEWER_ORDER.filter((k) => found.has(k));
  }

  function formatAuthorPill(raw) {
    const key = String(raw || "").trim().toLowerCase();
    return AUTHOR_PILL_LABELS[key] || "自动编写";
  }

  function formatDiffPill(raw) {
    const key = String(raw || "").trim().toLowerCase();
    return DIFF_LABELS[key] || "中";
  }

  function statusMeta(plan) {
    const steps = Array.isArray(plan.steps) ? plan.steps : [];
    const inProg = steps.find((s) => s && s.status === "in_progress");
    const interrupted = plan.status === "active" && Boolean(inProg && String(inProg.note || "").startsWith("[中断"));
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
    return map[plan.status] || map.draft;
  }

  window.createHudPlanController = function createHudPlanController({
    state, t, esc, api, dispatch, toast, renderOpsGroups, bumpEpoch, pollLoop,
  }) {
    const pState = {
      activeTab: "ops",
      plans: [],
      planMode: "off",
      planSummary: null,
      lastSummaryRev: "",
      doneExpanded: false,
      quickFocused: false,
      loadedProject: "",
      configLoaded: false,
    };

    function getActiveTab() {
      return pState.activeTab;
    }

    function isPlanEditingOrActive() {
      return pState.activeTab === "plans" || pState.quickFocused;
    }

    function hasActivePlan() {
      return Boolean(pState.planSummary?.activePlan?.id);
    }

    function syncPlanModeUi(mode) {
      const next = normPlanMode(mode);
      pState.planMode = next;
      const dot = document.getElementById("hud-plan-tab-dot");
      if (dot) {
        const on = next !== "off";
        dot.classList.toggle("is-on", on);
        dot.classList.toggle("is-off", !on);
      }
      const tabBtn = document.getElementById("hud-tab-plans");
      if (tabBtn) {
        tabBtn.setAttribute("title", PLAN_MODE_TIPS[next] || PLAN_MODE_TIPS.off);
      }
      const modeSel = document.getElementById("hud-plan-mode-select");
      if (modeSel && modeSel.value !== next) {
        modeSel.value = next;
      }
    }

    function syncTabUi() {
      document.querySelectorAll("[data-hud-tab]").forEach((btn) => {
        const on = btn.dataset.hudTab === pState.activeTab;
        btn.classList.toggle("is-active", on);
        btn.setAttribute("aria-selected", on ? "true" : "false");
      });
      const opsWrap = document.getElementById("hud-ops-tab-wrap");
      const opsBtn = document.getElementById("hud-tab-ops");
      if (opsWrap) opsWrap.classList.remove("is-open");
      if (opsBtn) opsBtn.setAttribute("aria-expanded", "false");
      const opsPane = document.getElementById("hud-pane-ops");
      const plansPane = document.getElementById("hud-pane-plans");
      if (opsPane) opsPane.classList.toggle("active", pState.activeTab === "ops");
      if (plansPane) plansPane.classList.toggle("active", pState.activeTab === "plans");
    }

    function renderPendingStrip() {
      const sum = pState.planSummary;
      const pending = Array.isArray(sum?.pendingPlans) ? sum.pendingPlans : [];
      const strip = document.getElementById("hud-plan-pending-strip");
      if (!strip) return;
      if (!pending.length) {
        strip.classList.add("hidden");
        strip.innerHTML = "";
        return;
      }
      strip.classList.remove("hidden");
      strip.innerHTML = pending
        .map((item) => `
          <div class="hud-plan-pending-row" data-plan-jump="${esc(item.id)}" data-plan-proj="${esc(item.projectId || "")}">
            <span class="hud-plan-pending-tag">待审</span>
            <span class="hud-plan-pending-title">${esc(item.title || item.id)}</span>
            <button type="button" class="btn btn-primary btn-xs">审批</button>
          </div>`)
        .join("");
    }

    async function openPlanDetailWindow(planId) {
      const id = String(planId || "").trim();
      if (!id) return;
      const bridge = typeof api === "function" ? api() : window.pywebview?.api;
      if (bridge && typeof bridge.open_plan_detail === "function") {
        try {
          const res = await bridge.open_plan_detail(id);
          if (res && res.ok === false && res.error) toast(res.error, true);
          return;
        } catch (err) {
          toast(String(err), true);
          return;
        }
      }
      window.open(`plan_detail.html?planId=${encodeURIComponent(id)}`, "_blank");
    }

    function renderConfigPills(diffRaw, authorRaw, reviewersRaw) {
      const diffTxt = formatDiffPill(diffRaw);
      const authorTxt = formatAuthorPill(authorRaw);
      const revs = normReviewers(reviewersRaw);
      const revHtml = revs.length
        ? `<span class="plan-pill">${esc(revs.map((k) => REVIEWER_LABELS[k] || k).join("+"))}</span>`
        : '<span class="plan-pill is-muted">无审核</span>';
      return `<span class="plan-pill">${esc(diffTxt)}</span><span class="plan-pill">${esc(authorTxt)}</span>${revHtml}`;
    }

    function renderStageBlocks(plan) {
      const steps = Array.isArray(plan.steps) ? plan.steps : [];
      if (!steps.length) {
        return `<div class="plan-pills plan-draft-cfg">${renderConfigPills(
          plan.difficulty,
          plan.author_engine,
          plan.reviewer_engines ?? plan.reviewer_engine,
        )}</div>`;
      }
      const planRevs = plan.reviewer_engines ?? plan.reviewer_engine;
      const blocks = steps.map((s, idx) => {
        const st = String(s?.status || "pending");
        const isInterrupted = st === "in_progress" && String(s?.note || "").startsWith("[中断");
        const cls = st === "done"
          ? "is-done"
          : isInterrupted
            ? "is-interrupted"
            : st === "in_progress"
              ? "is-progress"
              : st === "skipped"
                ? "is-skipped"
                : "";
        const mark = st === "done" ? "✓" : st === "in_progress" ? "▶" : st === "skipped" ? "–" : "○";
        const effDiff = String(s?.difficulty || "").trim() || plan.difficulty || "medium";
        const effAuthor = String(s?.author_engine || "").trim() || plan.author_engine || "";
        const hasStepRev = Array.isArray(s?.reviewer_engines)
          || Boolean(String(s?.reviewer_engine || "").trim());
        const effRevs = hasStepRev ? (s.reviewer_engines ?? s.reviewer_engine) : planRevs;
        const title = String(s?.title || s?.id || `阶段 ${idx + 1}`);
        const tip = String(s?.note || title);
        return `
          <div class="plan-stage ${cls}" title="${esc(tip)}">
            <div class="plan-stage-row1">
              <span class="plan-stage-mark" aria-hidden="true">${mark}</span>
              <span class="plan-stage-title">${esc(title)}</span>
            </div>
            <div class="plan-stage-pills">${renderConfigPills(effDiff, effAuthor, effRevs)}</div>
          </div>`;
      }).join("");
      return `<div class="plan-stages">${blocks}</div>`;
    }

    function renderPlanCard(plan) {
      const meta = statusMeta(plan);
      const steps = Array.isArray(plan.steps) ? plan.steps : [];
      const doneCnt = steps.filter((s) => s && s.status === "done").length;
      const inProg = steps.find((s) => s && s.status === "in_progress");
      const interrupted = plan.status === "active" && Boolean(inProg && String(inProg.note || "").startsWith("[中断"));
      const commitTxt = COMMIT_LABELS[plan.commit_mode] || "手动提交";
      const reuseTitle = plan.reuse_checked
        ? `已查证记忆/框架${plan.reuse_note ? `：${plan.reuse_note}` : ""}`
        : `未查证${plan.reuse_note ? `：${plan.reuse_note}` : ""}`;
      const reusePill = plan.reuse_checked
        ? `<span class="plan-pill ok" title="${esc(reuseTitle)}">✓已查证</span>`
        : `<span class="plan-pill warn" title="${esc(reuseTitle)}">!未查证</span>`;

      const quickBtn = interrupted
        ? `<button type="button" class="btn btn-secondary btn-xs plan-icon-btn" data-plan-resume="${esc(plan.id)}" title="复制续做提示词">续做</button>`
        : plan.status === "draft"
          ? `<button type="button" class="btn btn-secondary btn-xs plan-icon-btn" data-plan-refine="${esc(plan.id)}" title="复制给主控细化">细化</button>`
          : "";

      return `
        <article class="plan-card is-${esc(plan.status)}${interrupted ? " is-interrupted" : ""}" data-plan-id="${esc(plan.id)}">
          <div class="plan-card-row1">
            <span class="plan-st-ico ${meta.cls}" title="${esc(meta.label)}" aria-label="${esc(meta.label)}">${meta.svg}</span>
            <span class="tl-card-title" title="${esc(plan.title || plan.id)}">${esc(plan.title || "未命名规划")}</span>
            <div class="plan-card-btns">
              ${quickBtn}
              <button type="button" class="btn btn-secondary btn-xs" data-plan-detail="${esc(plan.id)}">详情</button>
            </div>
          </div>
          <div class="plan-pills plan-meta-pills">
            ${reusePill}
            <span class="plan-pill">${esc(commitTxt)}</span>
            ${steps.length ? `<span class="plan-pill">${doneCnt}/${steps.length}</span>` : ""}
          </div>
          ${renderStageBlocks(plan)}
        </article>`;
    }

    function renderPlanList() {
      const box = document.getElementById("hud-plan-list");
      if (!box) return;
      const modeSel = document.getElementById("hud-plan-mode-select");
      if (modeSel && modeSel.value !== pState.planMode) modeSel.value = pState.planMode;

      const items = pState.plans || [];
      if (!items.length) {
        box.innerHTML = '<div class="empty-state">当前项目暂无规划。在上方输入想法回车即可存草稿，或让主控提交规划审批。</div>';
        return;
      }
      const active = items.filter((p) => p.status === "active");
      const pending = items.filter((p) => p.status === "pending_approval");
      const drafts = items.filter((p) => p.status === "draft");
      const paused = items.filter((p) => p.status === "paused");
      const done = items.filter((p) => p.status === "done");

      const parts = [];
      if (active.length) {
        parts.push(`<div class="plan-group"><div class="plan-group-hd">当前活跃</div>${active.map(renderPlanCard).join("")}</div>`);
      }
      if (pending.length) {
        parts.push(`<div class="plan-group"><div class="plan-group-hd is-pending">待审批 (${pending.length})</div>${pending.map(renderPlanCard).join("")}</div>`);
      }
      if (drafts.length) {
        parts.push(`<div class="plan-group"><div class="plan-group-hd">草稿 (${drafts.length})</div>${drafts.map(renderPlanCard).join("")}</div>`);
      }
      if (paused.length) {
        parts.push(`<div class="plan-group"><div class="plan-group-hd">已暂停 (${paused.length})</div>${paused.map(renderPlanCard).join("")}</div>`);
      }
      if (done.length) {
        parts.push(`
          <div class="plan-group">
            <button type="button" class="plan-group-toggle" data-plan-toggle-done="1">
              <span>${pState.doneExpanded ? "▾" : "▸"} 已完成 (${done.length})</span>
            </button>
            ${pState.doneExpanded ? done.map(renderPlanCard).join("") : ""}
          </div>`);
      }
      box.innerHTML = parts.join("");
    }

    async function loadPlanMode() {
      const res = await dispatch("multi_engine.config.get");
      if (res?.ok && res.data && typeof res.data.planMode === "string") {
        pState.configLoaded = true;
        syncPlanModeUi(res.data.planMode);
      }
    }

    async function loadPlans(force = false) {
      const pid = state.selectedProjectId || "";
      if (!force && pState.loadedProject === pid && pState.plans.length && !pState.planSummary) return;
      const res = await dispatch("plans.list", { projectId: pid });
      if (res?.ok && Array.isArray(res.data?.items)) {
        pState.plans = res.data.items;
        pState.loadedProject = pid;
        renderPlanList();
      }
    }

    async function afterMutation() {
      bumpEpoch();
      state.lastHudBatchVersion = "";
      await Promise.all([loadPlans(true), pollLoop()]);
    }

    async function switchTab(tab) {
      pState.activeTab = tab === "plans" ? "plans" : "ops";
      syncTabUi();
      if (pState.activeTab === "plans") {
        if (!pState.configLoaded) await loadPlanMode();
        await loadPlans(true);
      }
    }

    function onPlanSummary(summary) {
      pState.planSummary = summary || null;
      if (typeof summary?.planMode === "string") {
        pState.configLoaded = true;
        syncPlanModeUi(summary.planMode);
      }
      renderPendingStrip();
      const rev = String(summary?.rev || "");
      if (pState.activeTab === "plans" && rev && rev !== pState.lastSummaryRev) {
        pState.lastSummaryRev = rev;
        loadPlans(true).catch(() => {});
      }
    }

    function onProjectChanged() {
      if (pState.activeTab === "plans") {
        loadPlans(true).catch(() => {});
      }
    }

    function setOpsMenuOpen(open) {
      const wrap = document.getElementById("hud-ops-tab-wrap");
      const btn = document.getElementById("hud-tab-ops");
      if (wrap) wrap.classList.toggle("is-open", Boolean(open));
      if (btn) btn.setAttribute("aria-expanded", open ? "true" : "false");
    }

    function syncOpsFilterUi() {
      const isChanges = state.opsFilter === "changes";
      const labelEl = document.getElementById("hud-ops-tab-label");
      if (labelEl) {
        const tr = typeof t === "function" ? t : (k) => (k === "hud.filterFileChanges" ? "文件改动" : "执行动态");
        labelEl.textContent = tr(isChanges ? "hud.filterFileChanges" : "hud.filterOps");
      }
      document.querySelectorAll("[data-ops-filter-opt]").forEach((opt) => {
        const on = (opt.dataset.opsFilterOpt === "changes") === isChanges;
        opt.classList.toggle("is-active", on);
        opt.setAttribute("aria-selected", on ? "true" : "false");
      });
    }

    function bindOpsTabMenu() {
      const opsTabWrap = document.getElementById("hud-ops-tab-wrap");
      const opsTabBtn = document.getElementById("hud-tab-ops");
      const opsTabMenu = document.getElementById("hud-ops-tab-menu");
      if (opsTabBtn && opsTabWrap) {
        opsTabBtn.addEventListener("click", (e) => {
          const clickedCaret = Boolean(e.target.closest("#hud-ops-tab-caret"));
          if (pState.activeTab === "plans" && !clickedCaret) {
            setOpsMenuOpen(false);
            switchTab("ops").catch(() => {});
            return;
          }
          setOpsMenuOpen(!opsTabWrap.classList.contains("is-open"));
        });
      }
      opsTabMenu?.addEventListener("click", (e) => {
        const opt = e.target.closest("[data-ops-filter-opt]");
        if (!opt) return;
        state.opsFilter = opt.dataset.opsFilterOpt === "changes" ? "changes" : "all";
        syncOpsFilterUi();
        setOpsMenuOpen(false);
        if (pState.activeTab === "plans") switchTab("ops").catch(() => {});
        renderOpsGroups?.();
      });
      document.addEventListener("click", (e) => {
        if (opsTabWrap?.classList.contains("is-open") && !opsTabWrap.contains(e.target)) setOpsMenuOpen(false);
      });
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && opsTabWrap?.classList.contains("is-open")) setOpsMenuOpen(false);
      });
      syncOpsFilterUi();
    }

    function bindEvents() {
      bindOpsTabMenu();
      document.querySelectorAll('[data-hud-tab="plans"]').forEach((btn) => {
        btn.addEventListener("click", () => {
          switchTab("plans").catch(() => {});
        });
      });

      const pendingStrip = document.getElementById("hud-plan-pending-strip");
      pendingStrip?.addEventListener("click", (e) => {
        const row = e.target.closest("[data-plan-jump]");
        if (!row) return;
        openPlanDetailWindow(row.dataset.planJump).catch(() => {});
      });

      const modeSel = document.getElementById("hud-plan-mode-select");
      modeSel?.addEventListener("change", async () => {
        const val = normPlanMode(modeSel.value);
        const prev = pState.planMode;
        syncPlanModeUi(val);
        const res = await dispatch("multi_engine.config.save", { config: { planMode: val } });
        if (res?.ok) {
          toast(`规划门禁已切换为：${modeSel.options[modeSel.selectedIndex]?.text || val}`);
        } else {
          syncPlanModeUi(prev);
          toast(res?.error?.message || "保存门禁配置失败", true);
        }
      });

      const quickInput = document.getElementById("hud-plan-quick-input");
      quickInput?.addEventListener("focus", () => { pState.quickFocused = true; });
      quickInput?.addEventListener("blur", () => { pState.quickFocused = false; });
      quickInput?.addEventListener("keydown", async (e) => {
        if (e.key !== "Enter" || e.shiftKey || e.isComposing || e.keyCode === 229) return;
        e.preventDefault();
        const text = quickInput.value.trim();
        if (!text) return;
        const pid = state.selectedProjectId || "";
        if (!pid) { toast("请先选择项目", true); return; }
        const lines = text.split(/\r?\n/);
        const title = lines[0].trim().slice(0, 140);
        const goal = lines.slice(1).join("\n").trim();
        quickInput.disabled = true;
        try {
          const res = await dispatch("plans.upsert", { projectId: pid, title, goal, submit: false });
          if (res?.ok) {
            quickInput.value = "";
            toast("已存入规划草稿");
            await afterMutation();
          } else {
            toast(res?.error?.message || "保存草稿失败", true);
          }
        } finally {
          quickInput.disabled = false;
          quickInput.focus();
        }
      });

      const listEl = document.getElementById("hud-plan-list");
      listEl?.addEventListener("click", async (e) => {
        if (e.target.closest("[data-plan-toggle-done]")) {
          pState.doneExpanded = !pState.doneExpanded;
          renderPlanList();
          return;
        }
        const detailBtn = e.target.closest("[data-plan-detail]");
        if (detailBtn) {
          openPlanDetailWindow(detailBtn.dataset.planDetail).catch(() => {});
          return;
        }
        const refineBtn = e.target.closest("[data-plan-refine]");
        if (refineBtn) {
          const plan = pState.plans.find((p) => p.id === refineBtn.dataset.planRefine);
          if (!plan) return;
          const prompt = `请帮我细化规划草稿 #${plan.id}（项目 ${plan.project_id}）：\n标题：${plan.title}${plan.goal ? `\n补充：${plan.goal}` : ""}\n请先查证项目记忆与现有实现，再调用 plan_upsert(plan_id="${plan.id}", ..., submit=true) 提交审批。`;
          const ok = await window.GBUiCommon.copyText(prompt);
          toast(ok ? "已复制细化提示词，粘贴到主控即可" : "复制失败", !ok);
          return;
        }
        const resumeBtn = e.target.closest("[data-plan-resume]");
        if (resumeBtn) {
          const plan = pState.plans.find((p) => p.id === resumeBtn.dataset.planResume);
          if (!plan) return;
          const step = (plan.steps || []).find((s) => s && s.status === "in_progress");
          const prompt = `继续执行已激活规划 #${plan.id}「${plan.title}」${step ? `，从中断步骤 ${step.id}（${step.title}）续做${step.note ? `，上次状态：${step.note}` : ""}` : ""}。`;
          const ok = await window.GBUiCommon.copyText(prompt);
          toast(ok ? "已复制续做提示词" : "复制失败", !ok);
        }
      });

      syncPlanModeUi(pState.planMode);
      syncTabUi();
    }

    return {
      bindEvents,
      onPlanSummary,
      onProjectChanged,
      isPlanEditingOrActive,
      hasActivePlan,
      switchTab,
      getActiveTab,
      syncOpsFilterUi,
    };
  };
})();
