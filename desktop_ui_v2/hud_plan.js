(() => {
  "use strict";

  const {
    DIFF_LABELS,
    COMMIT_LABELS,
    REVIEWER_LABELS,
    normReviewers,
    resolveStepReviewers,
    statusMeta,
  } = window.GBPlanCommon;

  const AUTHOR_PILL_LABELS = {
    agy: "AGY编写",
    codex: "Codex编写",
    gemini_web: "分身编写",
    host: "主控编写",
  };
  const PLAN_MODE_TIPS = {
    off: "规划门禁：已关闭",
    major: "规划门禁：重要改动",
    strict: "规划门禁：严格门禁",
  };
  const FALLBACK_CHEVRON_SVG = '<svg class="gb-chevron-svg" data-collapse-caret viewBox="0 0 12 12" aria-hidden="true"><path d="M3 1.8 L10 6 L3 10.2 Z" fill="currentColor"/></svg>';

  function normPlanMode(raw) {
    const val = String(raw || "off").trim().toLowerCase();
    return val === "major" || val === "strict" ? val : "off";
  }

  function formatAuthorPill(raw) {
    const key = String(raw || "").trim().toLowerCase();
    return AUTHOR_PILL_LABELS[key] || "自动编写";
  }

  function formatDiffPill(raw) {
    const key = String(raw || "").trim().toLowerCase();
    return DIFF_LABELS[key] || "中";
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
      loadedOnce: false,
      configLoaded: false,
      loadGen: 0,
    };

    function syncAnimOffAttr() {
      try {
        const prefs = window.GBUiCommon?.readAnimPrefs?.();
        const off = Boolean(prefs && Number(prefs.enterMs) === 0 && Number(prefs.viewMs) === 0);
        if (off) document.documentElement?.setAttribute("data-anim-off", "1");
        else document.documentElement?.removeAttribute("data-anim-off");
      } catch (_) {}
    }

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
      syncWaitingBanner();
    }

    function resolveWaitingPlanTitle(waitingId) {
      const sum = pState.planSummary;
      const fromSummary = Array.isArray(sum?.pendingPlans)
        ? sum.pendingPlans.find((p) => p && p.id === waitingId)
        : null;
      if (fromSummary?.title) return String(fromSummary.title).trim();
      const fromList = (pState.plans || []).find((p) => p && p.id === waitingId);
      return fromList?.title ? String(fromList.title).trim() : "";
    }

    function syncWaitingBanner() {
      const waitingId = String(pState.planSummary?.waitingPlanId || "").trim();
      const banner = document.getElementById("hud-plan-wait-banner");
      if (!banner) return;
      const show = Boolean(waitingId && pState.activeTab !== "plans");
      banner.classList.toggle("hidden", !show);
      banner.dataset.planId = show ? waitingId : "";
      if (!show) return;
      const textEl = document.getElementById("hud-plan-wait-text");
      if (textEl) {
        const title = resolveWaitingPlanTitle(waitingId);
        const label = title ? `等待审批：${title}` : "AI 正在等待规划审批";
        textEl.textContent = label;
        textEl.setAttribute("title", label);
      }
    }

    function syncPendingBadge() {
      const sum = pState.planSummary;
      const waitingId = String(sum?.waitingPlanId || "").trim();
      const pendingCount = Number.isFinite(Number(sum?.pendingCount))
        ? Math.max(0, Number(sum.pendingCount))
        : (Array.isArray(sum?.pendingPlans) ? sum.pendingPlans.length : 0);
      const badge = document.getElementById("hud-plan-pending-badge");
      if (badge) {
        if (pendingCount > 0) {
          badge.textContent = pendingCount > 99 ? "99+" : String(pendingCount);
          badge.classList.remove("hidden");
          badge.classList.toggle("is-waiting", Boolean(waitingId));
          badge.setAttribute("title", waitingId ? "AI 正在等待规划审批" : `${pendingCount} 项待审批规划`);
        } else {
          badge.textContent = "";
          badge.classList.add("hidden");
          badge.classList.remove("is-waiting");
          badge.removeAttribute("title");
        }
      }
      syncWaitingBanner();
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
        const effRevs = resolveStepReviewers(plan, s);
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
      const waitingId = String(pState.planSummary?.waitingPlanId || "").trim();
      const isWaiting = Boolean(waitingId && plan.id === waitingId && plan.status !== "active");
      const commitTxt = COMMIT_LABELS[plan.commit_mode] || "手动提交";
      const reuseTitle = plan.reuse_checked
        ? `已查证记忆/框架${plan.reuse_note ? `：${plan.reuse_note}` : ""}`
        : `未查证${plan.reuse_note ? `：${plan.reuse_note}` : ""}`;
      const reusePill = plan.reuse_checked
        ? `<span class="plan-pill ok" title="${esc(reuseTitle)}">✓已查证</span>`
        : `<span class="plan-pill warn" title="${esc(reuseTitle)}">!未查证</span>`;

      const titleText = String(plan.title || plan.id || "未命名规划");
      const projId = String(plan.project_id || "").trim();
      const projRoot = String(plan.projectRoot || "").trim();
      const tipLines = [titleText];
      if (projId) tipLines.push(`项目：${projId}`);
      if (projRoot) tipLines.push(`路径：${projRoot}`);
      const titleTip = tipLines.join("\n");

      const stopBtn = isWaiting
        ? `<button type="button" class="btn btn-danger-soft btn-xs plan-act-btn" data-plan-stop-wait="${esc(plan.id)}" title="打断主控等待审批">停止</button>`
        : "";
      const quickBtn = interrupted
        ? `<button type="button" class="btn btn-secondary btn-xs plan-act-btn plan-icon-btn" data-plan-resume="${esc(plan.id)}" title="复制续做提示词">续做</button>`
        : plan.status === "draft"
          ? `<button type="button" class="btn btn-secondary btn-xs plan-act-btn plan-icon-btn" data-plan-refine="${esc(plan.id)}" title="复制给主控细化">细化</button>`
          : "";

      return `
        <article class="plan-card is-${esc(plan.status)}${isWaiting ? " is-waiting" : ""}${interrupted ? " is-interrupted" : ""}" data-plan-id="${esc(plan.id)}">
          <div class="plan-card-row1">
            <span class="plan-st-ico ${meta.cls}" title="${esc(meta.label)}" aria-label="${esc(meta.label)}">${meta.svg}</span>
            <span class="tl-card-title" title="${esc(titleTip)}">${esc(plan.title || "未命名规划")}</span>
          </div>
          <div class="plan-meta-row">
            <div class="plan-pills plan-meta-pills">
              ${isWaiting ? '<span class="plan-pill is-waiting">待确认</span>' : ""}
              ${reusePill}
              <span class="plan-pill">${esc(commitTxt)}</span>
              ${steps.length ? `<span class="plan-pill">${doneCnt}/${steps.length}</span>` : ""}
            </div>
            <div class="plan-card-btns">
              ${stopBtn}
              ${quickBtn}
              <button type="button" class="btn btn-secondary btn-xs plan-act-btn" data-plan-detail="${esc(plan.id)}">详情</button>
            </div>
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
        box.innerHTML = '<div class="empty-state">暂无规划。在上方输入想法回车即可存草稿，或让主控提交规划审批。</div>';
        return;
      }
      const waitingId = String(pState.planSummary?.waitingPlanId || "").trim();
      const waiting = waitingId ? items.filter((p) => p.id === waitingId && p.status !== "active") : [];
      const active = items.filter((p) => p.status === "active");
      const pinnedIds = new Set([...waiting.map((p) => p.id), ...active.map((p) => p.id)]);
      const pending = items.filter((p) => !pinnedIds.has(p.id) && p.status === "pending_approval");
      const drafts = items.filter((p) => !pinnedIds.has(p.id) && p.status === "draft");
      const paused = items.filter((p) => !pinnedIds.has(p.id) && p.status === "paused");
      const done = items.filter((p) => !pinnedIds.has(p.id) && p.status === "done");

      const parts = [];
      if (waiting.length) {
        parts.push(`<div class="plan-group"><div class="plan-group-hd is-pending">即将执行</div>${waiting.map(renderPlanCard).join("")}</div>`);
      }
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
        const chevronSvg = (typeof window !== "undefined" && window.GBUiCommon?.CHEVRON_SVG) || FALLBACK_CHEVRON_SVG;
        parts.push(`
          <div class="plan-group">
            <button type="button" class="plan-group-toggle" data-plan-toggle-done="1" aria-expanded="${pState.doneExpanded ? "true" : "false"}">
              <span class="gb-chevron-wrap${pState.doneExpanded ? " is-expanded" : ""}" aria-hidden="true">${chevronSvg}</span>
              <span>已完成 (${done.length})</span>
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
      if (!force && pState.loadedOnce && pState.plans.length && !pState.planSummary) return;
      const gen = ++pState.loadGen;
      const res = await dispatch("plans.list", { allProjects: true });
      if (gen !== pState.loadGen) return;
      if (res?.ok && Array.isArray(res.data?.items)) {
        pState.plans = res.data.items;
        pState.loadedOnce = true;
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
      const prevWaitingId = String(pState.planSummary?.waitingPlanId || "");
      pState.planSummary = summary || null;
      if (typeof summary?.planMode === "string") {
        pState.configLoaded = true;
        syncPlanModeUi(summary.planMode);
      }
      syncPendingBadge();
      const nextWaitingId = String(summary?.waitingPlanId || "");
      if (pState.activeTab === "plans" && nextWaitingId !== prevWaitingId) {
        renderPlanList();
      }
      const rev = String(summary?.rev || "");
      if (pState.activeTab === "plans" && rev && rev !== pState.lastSummaryRev) {
        pState.lastSummaryRev = rev;
        loadPlans(true).catch(() => {});
      }
    }

    function onProjectChanged() {
      // All projects are displayed together; no project-based filtering needed.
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

    async function cancelWaitingPlan(planId, btn) {
      const id = String(planId || "").trim();
      if (!id || (btn && btn.disabled)) return;
      if (btn) btn.disabled = true;
      try {
        const res = await dispatch("plans.cancel_wait", { id });
        if (res?.ok) {
          if (pState.planSummary?.waitingPlanId === id) {
            pState.planSummary = { ...pState.planSummary, waitingPlanId: "" };
            syncPendingBadge();
            if (pState.activeTab === "plans") renderPlanList();
          }
          toast("已停止等待审批");
          await afterMutation();
        } else {
          toast(res?.error?.message || "停止等待失败", true);
        }
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    function bindEvents() {
      syncAnimOffAttr();
      window.addEventListener("storage", (ev) => {
        if (ev?.key === "gb_plus_anim_prefs") syncAnimOffAttr();
      });
      bindOpsTabMenu();
      document.querySelectorAll('[data-hud-tab="plans"]').forEach((btn) => {
        btn.addEventListener("click", () => {
          switchTab("plans").catch(() => {});
        });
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
        const stopBtn = e.target.closest("[data-plan-stop-wait]");
        if (stopBtn) {
          await cancelWaitingPlan(stopBtn.dataset.planStopWait, stopBtn);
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

      const waitOpenBtn = document.getElementById("hud-plan-wait-open");
      waitOpenBtn?.addEventListener("click", () => {
        const pid = String(pState.planSummary?.waitingPlanId || "").trim();
        if (pid) openPlanDetailWindow(pid).catch(() => {});
      });
      const waitStopBtn = document.getElementById("hud-plan-wait-stop");
      waitStopBtn?.addEventListener("click", () => {
        const pid = String(pState.planSummary?.waitingPlanId || "").trim();
        if (pid) cancelWaitingPlan(pid, waitStopBtn).catch(() => {});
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
