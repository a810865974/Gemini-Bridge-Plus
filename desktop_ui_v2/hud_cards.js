"use strict";

window.GeminiBridgeHud.createCards = function createCards({ state, t, esc, dispatch, api, toast, onBeforeDomUpdate }) {
  const { ENGINE_META, CHAT_SYNC_BUSY_STATUSES } = window.gbLabels;
  const uiCommon = (typeof window !== "undefined" && window.GBUiCommon) || {};
  const fmtTokDetail = uiCommon.fmtTokDetail || (() => "");
  const fmtQuota = uiCommon.fmtQuota || (() => "");
  const formatLocalTime = uiCommon.fmtTime || ((iso) => String(iso || ""));

  const hudListSignatures = new WeakMap();
  const lastMarkup = new WeakMap();
  const bucketNodeMaps = new WeakMap();
  const footerNodeCache = new WeakMap();
  const seenOpsStepsByCard = new Map();
  const engines = ["codex", "agy", "gemini_web", "gemini_web_2", "copilot_web"];
  const WEB_ENGINES = new Set(engines.slice(2));

  function engineTag(engine, label) {
    const { avatar, color, background } = ENGINE_META[engine]
      || { avatar: "icons/avatar-gemini.png", color: "#7c3aed", background: "rgba(124, 58, 237, 0.14)" };
    const key = engine.startsWith("gemini_web") ? "gemini" : engine;
    const text = esc(label);
    return `<span class="ops-engine-tag eng-${esc(key)}" style="color:${esc(color)};background:${esc(background)}" title="${text}" aria-label="${text}"><img src="${esc(avatar)}" alt="" /><span>${text}</span></span>`;
  }

  function engineRole(steps, engine, en) {
    const edit = steps.some(s => s.action === "agent_delegate");
    const consult = steps.filter(s => s.action === "agent_consult");
    if (edit && !consult.length) return en ? "Edit" : "编写";
    if (!edit && (WEB_ENGINES.has(engine) || consult.some(s => /审|review/i.test(s.summary)))) return en ? "Review" : "审核";
    if (!edit && consult.length) return en ? "Read" : "只读";
    return en ? "Collab" : "协作";
  }

  function titleParts(g) {
    const title = String(g.title || "").trim();
    const prompt = String(g.turnPrompt || "").trim();
    return [title === prompt ? "" : title, prompt];
  }

  function renderCardTip(target) {
    const ctx = target.closest("[data-ctx-card-id]")?.dataset;
    const g = ctx && state.opsGroups?.find(item => String(item.id) === ctx.ctxCardId
      && String(item.chatId || "") === ctx.ctxChatId && String(item.projectId || item.project || "") === ctx.ctxProjectId);
    if (!g) return "";
    const [title, prompt] = titleParts(g);
    let html = title ? `<div class="gb-tip-title">${esc(title)}</div>` : "";
    if (prompt) html += `<div class="gb-tip-prompt">${esc(prompt)}</div>`;
    const en = state.lang === "en";
    const byEngine = g.usageSummary?.byEngine || {};
    for (const engine of engines.filter(key => byEngine[key]).slice(0, 4)) {
      const eb = byEngine[engine];
      const steps = (g.steps || []).filter(s => String(s.engine || s.jobRef?.engine || "").toLowerCase() === engine);
      const role = engineRole(steps, engine, en);
      const step = steps[0];
      const label = window.formatModelLabel({
        engine, lang: state.lang, models: eb.models, efforts: eb.efforts,
        model: step?.model || step?.jobRef?.model, effort: step?.effort || step?.jobRef?.effort,
      }) || ENGINE_META[engine]?.shortName || engine;
      let metrics = eb.runs > 1 ? `×${eb.runs}` : "";
      if (eb.totalTokens > 0) {
        metrics = `${uiCommon.fmtTok(eb.totalTokens)} tok`;
        if (eb.cacheHitPct != null) metrics += en ? ` · ${eb.cacheHitPct}% cache` : ` · 命中 ${eb.cacheHitPct}%`;
      }
      html += `<div class="gb-tip-row"><span class="gb-tip-role" lang="${en ? "en" : "zh"}">${esc(role)}</span>${engineTag(engine, label)}<span class="gb-tip-metrics">${esc(metrics)}</span></div>`;
    }
    return html;
  }

  (window.__gbTooltipRenderers ??= new Map()).set("hud-card", renderCardTip);

  function captureFocusAction(list) {
    const focused = document.activeElement;
    return focused && typeof list.contains === "function" && list.contains(focused) && focused !== list
      ? Array.from(focused.attributes || []).find((attr) => attr.name.startsWith("data-"))
      : null;
  }

  function restoreFocusAction(list, action) {
    if (!action || typeof list.querySelectorAll !== "function") return;
    const replacement = Array.from(list.querySelectorAll(`[${action.name}]`))
      .find((el) => el.getAttribute(action.name) === action.value);
    if (!replacement) list.tabIndex = -1;
    (replacement || list).focus?.({ preventScroll: true });
  }

  function captureScrollPositions(list) {
    const snapshots = [];
    const seen = new Set();
    let el = list;
    while (el) {
      if (!seen.has(el) && (el === list || (el.scrollTop || 0) > 0 || (el.scrollLeft || 0) > 0 || (el.scrollHeight || 0) > (el.clientHeight || 0))) {
        seen.add(el);
        snapshots.push({ el, top: el.scrollTop || 0, left: el.scrollLeft || 0 });
      }
      el = el.parentElement;
    }
    const root = typeof document !== "undefined" ? document.scrollingElement : null;
    if (root && !seen.has(root) && ((root.scrollTop || 0) > 0 || (root.scrollLeft || 0) > 0)) {
      snapshots.push({ el: root, top: root.scrollTop || 0, left: root.scrollLeft || 0 });
    }
    return snapshots;
  }

  function restoreScrollPositions(snapshots) {
    for (const snap of snapshots) {
      try {
        if (snap.el.scrollTop !== snap.top) snap.el.scrollTop = snap.top;
        if (snap.el.scrollLeft !== snap.left) snap.el.scrollLeft = snap.left;
      } catch (_e) {}
    }
  }

  function replaceHudList(list, html, signature) {
    bucketNodeMaps.delete(list);
    footerNodeCache.delete(list);
    if (lastMarkup.get(list) === html) {
      hudListSignatures.set(list, signature);
      return;
    }
    const action = captureFocusAction(list);
    const scrollSnapshots = captureScrollPositions(list);
    list.innerHTML = html;
    lastMarkup.set(list, html);
    hudListSignatures.set(list, signature);
    restoreFocusAction(list, action);
    restoreScrollPositions(scrollSnapshots);
  }

  function canReconcileDom(list) {
    return (
      typeof document.createElement === "function"
      && typeof list.insertBefore === "function"
      && typeof list.removeChild === "function"
      && Boolean(list.children)
    );
  }

  function buildWaterfallFooterHtml() {
    if (state.opsLoadingMoreChats) {
      return `<div class="ops-waterfall-footer is-loading" data-ops-waterfall-footer="1">${esc(t("hud.loadingMoreChats"))}</div>`;
    }
    if (state.opsHasMoreChats) {
      return `<div class="ops-waterfall-footer" data-ops-waterfall-footer="1"><button type="button" class="ops-waterfall-btn" data-ops-load-more-chats="1">${esc(t("hud.loadMoreChats"))}</button></div>`;
    }
    return "";
  }

  function buildChatFooterHtml(chatKey) {
    const pageSize = Math.max(20, Number(state.hudPageSize) || 20);
    if (state.opsChatLoadingMore && state.opsChatLoadingMore.has(chatKey)) {
      return `<div class="ops-chat-footer is-loading">${esc(t("hud.loadingMoreChatCards", { count: pageSize }))}</div>`;
    }
    if (state.opsChatHasMore && state.opsChatHasMore[chatKey]) {
      return `<div class="ops-chat-footer"><button type="button" class="ops-waterfall-btn ops-chat-load-btn" data-chat-load-more="${esc(chatKey)}">${esc(t("hud.loadMoreChatCards", { count: pageSize }))}</button></div>`;
    }
    const chatLimit = Number(state.opsChatLimits?.get?.(chatKey) || pageSize);
    if (chatLimit > pageSize) {
      return `<div class="ops-chat-footer is-end"><button type="button" class="ops-waterfall-btn ops-chat-load-btn" data-chat-collapse-more="${esc(chatKey)}">${esc(t("hud.collapseChatCards", { count: pageSize }))}</button></div>`;
    }
    return "";
  }

  function reconcileHudBuckets(list, items, listSignature, footerHtml = "") {
    const action = captureFocusAction(list);
    const scrollSnapshots = captureScrollPositions(list);
    let nodeMap = bucketNodeMaps.get(list);
    if (!nodeMap) {
      nodeMap = new Map();
      bucketNodeMaps.set(list, nodeMap);
    }
    const nextKeys = new Set(items.map((item) => item.key));
    for (const [key, entry] of nodeMap.entries()) {
      if (!nextKeys.has(key)) {
        if (entry.node && entry.node.parentNode === list) {
          list.removeChild(entry.node);
        }
        nodeMap.delete(key);
      }
    }
    const cachedFooter = footerNodeCache.get(list);
    const validNodes = new Set(Array.from(nodeMap.values(), (entry) => entry.node));
    if (cachedFooter?.node && footerHtml && cachedFooter.html === footerHtml) {
      validNodes.add(cachedFooter.node);
    }
    for (const child of Array.from(list.children)) {
      if (!validNodes.has(child)) {
        list.removeChild(child);
      }
    }

    let replacedFocused = false;
    const activeEl = document.activeElement;
    for (let i = 0; i < items.length; i++) {
      const item = items[i];
      const existing = nodeMap.get(item.key);
      let node;
      if (existing && existing.sig === item.sig && existing.node && existing.node.parentNode === list) {
        node = existing.node;
      } else {
        const holder = document.createElement("div");
        holder.innerHTML = item.renderHtml().trim();
        node = holder.firstElementChild;
        if (!node) continue;
        if (node.dataset) node.dataset.opsBucketKey = item.key;
        if (existing && existing.node && existing.node.parentNode === list) {
          const reduced = Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches);
          const prevTops = new Map();
          const rowOffset = (row) => {
            const box = row.closest?.(".tl-active-steps");
            if (!box || typeof box.getBoundingClientRect !== "function") return null;
            return row.getBoundingClientRect().top - box.getBoundingClientRect().top;
          };
          if (!reduced && typeof existing.node.querySelectorAll === "function") {
            for (const row of existing.node.querySelectorAll(".ops-step-row[data-step-key]")) {
              const k = row.dataset?.stepKey;
              if (k && typeof row.getBoundingClientRect === "function") {
                const top = rowOffset(row);
                if (top !== null) prevTops.set(k, top);
              }
            }
          }
          if (activeEl && typeof existing.node.contains === "function" && existing.node.contains(activeEl)) {
            replacedFocused = true;
          }
          if (typeof list.replaceChild === "function") {
            list.replaceChild(node, existing.node);
          } else {
            list.insertBefore(node, existing.node);
            list.removeChild(existing.node);
          }
          if (prevTops.size && typeof node.querySelectorAll === "function") {
            const cs = typeof getComputedStyle === "function" ? getComputedStyle(document.documentElement) : null;
            const rawDur = cs?.getPropertyValue?.("--anim-drawer")?.trim() || "";
            const animDur = rawDur.endsWith("ms") ? parseFloat(rawDur) : rawDur.endsWith("s") ? parseFloat(rawDur) * 1000 : 320;
            const animEase = cs?.getPropertyValue?.("--anim-ease")?.trim() || "cubic-bezier(0.22, 1, 0.36, 1)";
            const dur = Number.isFinite(animDur) && animDur > 0 ? animDur : 320;
            for (const row of node.querySelectorAll(".ops-step-row[data-step-key]")) {
              const k = row.dataset?.stepKey;
              if (!k || !prevTops.has(k) || typeof row.animate !== "function" || typeof row.getBoundingClientRect !== "function") continue;
              const nextTop = rowOffset(row);
              if (nextTop === null) continue;
              const delta = prevTops.get(k) - nextTop;
              if (Math.abs(delta) >= 1 && Math.abs(delta) <= 400) {
                row.animate(
                  [{ transform: `translateY(${delta}px)` }, { transform: "translateY(0)" }],
                  { duration: dur, easing: animEase },
                );
              }
            }
          }
        }
        nodeMap.set(item.key, { node, sig: item.sig });
      }
      const refNode = list.children[i] || null;
      if (refNode !== node) {
        list.insertBefore(node, refNode);
      }
    }

    if (footerHtml) {
      let footerNode = null;
      if (cachedFooter && cachedFooter.html === footerHtml && cachedFooter.node && cachedFooter.node.parentNode === list) {
        footerNode = cachedFooter.node;
      } else {
        const holder = document.createElement("div");
        holder.innerHTML = footerHtml.trim();
        footerNode = holder.firstElementChild;
        if (footerNode) {
          footerNodeCache.set(list, { node: footerNode, html: footerHtml });
        }
      }
      if (footerNode) {
        const lastChild = list.children[list.children.length - 1] || null;
        if (lastChild !== footerNode || footerNode.parentNode !== list) {
          list.insertBefore(footerNode, null);
        }
      }
    } else {
      footerNodeCache.delete(list);
    }

    lastMarkup.delete(list);
    hudListSignatures.set(list, listSignature);
    if (action && (replacedFocused || !document.activeElement || (typeof list.contains === "function" && !list.contains(document.activeElement)))) {
      restoreFocusAction(list, action);
    }
    restoreScrollPositions(scrollSnapshots);
  }

  const isOpsError = (status) => (window.opsChat?.isError
    ? window.opsChat.isError(status)
    : /err|fail|deny|denied|cancel|expired|interrupted|timed_out|timeout/i.test(status || ""));
  const isHiddenControl = (step) => (window.opsChat?.isHiddenControl
    ? window.opsChat.isHiddenControl(step)
    : (step.action === "ctl_report" || step.action === "ctl_todo") && !isOpsError(step.status));
  const showOpsStep = (step) => step.action === "agent_job_status"
    ? isOpsError(step.status)
    : (!step.hiddenInSteps && !isHiddenControl(step));

  const CHANGE_ACTIONS = new Set([
    "apply_patch",
    "patch_project_files",
    "write_file",
    "write_project_files",
    "delete_file",
    "move_file",
    "agent_delegate",
  ]);

  function isBlockedStep(st) {
    return (window.opsChat?.classifyStepOutcome?.(st) ?? st.outcome ?? String(st.status || "").toLowerCase()) === "blocked";
  }

  function hasGroupChanges(group) {
    if (!group || typeof group !== "object") return false;
    if (Number(group.fileCount || 0) > 0) return true;
    if (Array.isArray(group.files) && group.files.length > 0) return true;
    if (Array.isArray(group.checkpointIds) && group.checkpointIds.length > 0) return true;
    if (group.checkpointId) return true;
    if (group.hasDiff || group.hasChanges) return true;
    return (group.steps || []).some((st) => st && !isBlockedStep(st) && (
      CHANGE_ACTIONS.has(st.action)
      || Boolean(st.checkpointId)
      || (Array.isArray(st.checkpointIds) && st.checkpointIds.length > 0)
    ));
  }

  function renderOpsGroups() {
    const filterMode = state.opsFilter === "changes" ? "changes" : "all";
    const allGroups = (state.opsGroups || []).filter((g) => (g.steps || []).some(showOpsStep));
    const changedGroups = allGroups.filter(hasGroupChanges);
    const groups = filterMode === "changes" ? changedGroups : allGroups;

    const list = document.getElementById("hud-ops-list");
    if (!list) return;

    const badge = document.getElementById("hud-ops-count");
    if (badge) {
      badge.textContent = String(allGroups.length);
      badge.classList.toggle("hidden", allGroups.length === 0);
    }
    const changesBadge = document.getElementById("hud-ops-changes-count");
    if (changesBadge) {
      changesBadge.textContent = String(changedGroups.length);
      changesBadge.classList.toggle("hidden", changedGroups.length === 0);
    }
    document.querySelectorAll("[data-ops-filter]").forEach((btn) => {
      const isActive = (btn.dataset?.opsFilter || btn.getAttribute?.("data-ops-filter")) === filterMode;
      btn.classList?.toggle("active", isActive);
      btn.setAttribute?.("aria-pressed", isActive ? "true" : "false");
    });

    if (!groups.length) {
      const footerHtml = buildWaterfallFooterHtml();
      const emptySig = `empty|${state.lang}|${filterMode}|${state.opsArchivedCount}|${allGroups.length}|${changedGroups.length}|${state.opsHasMoreChats ? 1 : 0}|${state.opsLoadingMoreChats ? 1 : 0}|${state.hudPageSize || 20}`;
      if (hudListSignatures.get(list) === emptySig) return;
      if (typeof onBeforeDomUpdate === "function") onBeforeDomUpdate();
      const archBtn = state.opsArchivedCount > 0
        ? `<div style="margin-top:8px;"><button type="button" class="btn btn-secondary btn-xs" data-open-archive="1">${esc(t("hud.viewArchivedBtn", { count: state.opsArchivedCount }))}</button></div>`
        : "";
      const emptyKey = filterMode === "changes" ? "hud.noOpsChanges" : "hud.noOps";
      replaceHudList(list, `<div class="empty-state">${esc(t(emptyKey))}${archBtn}</div>${footerHtml}`, emptySig);
      return;
    }

    const buckets = [];
    const bucketMap = new Map();
    for (const g of groups) {
      const key = g.chatKey || g.chatId || "legacy";
      let b = bucketMap.get(key);
      if (!b) {
        b = {
          key,
          chatId: g.chatId || "",
          chatTitle: g.chatTitle || "",
          chatTitleFull: g.chatTitleFull || g.chatTitle || "",
          updatedAt: g.updatedAt || "",
          hasActive: Boolean(g.isActive),
          turns: [],
        };
        bucketMap.set(key, b);
        buckets.push(b);
      }
      if (g.isActive) b.hasActive = true;
      if (!b.chatTitle && g.chatTitle) b.chatTitle = g.chatTitle;
      const candFull = g.chatTitleFull || g.chatTitle || "";
      if (candFull && (!b.chatTitleFull || candFull.length > b.chatTitleFull.length)) {
        b.chatTitleFull = candFull;
      }
      b.turns.push(g);
    }


    const buildStepTooltip = (st) => {
      const lines = [];
      const base = String(st.summary || st.action || "").replace(/^\[(?:Codex|AGY|Gemini Web(?: 2)?)\s*·[^\]]*\]\s*/i, "").trim();
      if (base) lines.push(base);
      if (st.model || st.effort) {
        const engine = ENGINE_META[st.engine]?.shortName || st.engine;
        lines.push(window.formatModelLabel({ ...st, engine, lang: state.lang }));
      }
      if (st.tokenUsage && st.tokenUsage.totalTokens) {
        lines.push(`Token：${fmtTokDetail(st.tokenUsage)}`);
      }
      if (st.quotaAfter) {
        const qLine = fmtQuota(st.quotaAfter);
        if (qLine) lines.push(qLine);
      }
      if (st.action === "agent_job_status" && st.jobRef) {
        const ref = st.jobRef;
        const engLabel = ENGINE_META[ref.engine]?.shortName || (ref.engine || "");
        const head = [window.formatModelLabel({ ...ref, engine: engLabel, lang: state.lang }), ref.status].filter(Boolean).join(" · ");
        if (head) lines.push(`关联任务：${head}`);
        if (ref.tokenUsage && ref.tokenUsage.totalTokens) {
          lines.push(`任务累计：${fmtTokDetail(ref.tokenUsage)}`);
        }
        if (ref.quotaAfter) {
          const qLine = fmtQuota(ref.quotaAfter);
          if (qLine) lines.push(qLine);
        }
        lines.push("本步为本机状态查询（0 额外模型 Token）");
      }
      return lines.join("\n");
    };

    function moduleBubbleHtml(g) {
      const proj = g.projectId || g.project || "";
      if (!proj || proj === "__unassigned__") return "";
      const modules = g.assignedModules || [];
      if (!modules.length && !g.needsModuleConfirm && !g.hasAiSummary) return "";
      const en = state.lang === "en";
      let style = "", label, title;
      if (modules.length && !g.needsModuleConfirm) {
        const first = modules[0];
        const chars = Array.from(String(first.name || String(first.label || "").split(" / ").at(-1)));
        label = chars.slice(0, 5).join("") + (chars.length > 5 ? "…" : "");
        style = " is-assigned" + (modules.length > 1 ? " is-multi" : "");
        title = modules.map(m => (m.label || m.name) + (m.locked ? " 🔒" : "")).join(" · ") + " · " + t("hud.reassign");
      } else {
        label = g.needsModuleConfirm ? (en ? "Assign" : "待归属") : t("hud.unassigned");
        const suggestions = (g.suggestedModules || []).join(en ? ", " : "、");
        title = label + (suggestions ? (en ? " · Suggested: " : " · 推荐：") + suggestions : "");
      }
      const dot = style ? "" : '<span class="hud-module-dot" aria-hidden="true"></span>';
      return `<button class="pill hud-module-bubble${style}" type="button" data-confirm-module-key="${esc(g.id)}" data-confirm-module-chat="${esc(g.chatId || "")}" data-confirm-module-project="${esc(proj)}" title="${esc(title)}">${dot}<span>${esc(label)}</span></button>`;
    }

    const renderTurnCard = (g, isLatestTurn = false) => {
      const active = Boolean(g.isActive);
      const defaultOpen = active || Boolean(isLatestTurn);
      const expanded = state.opsCardExpansion.get(g.id) ?? defaultOpen;
      const entries = window.opsChat.displayEntries(g.steps || []);
      const hasEngine = engines.some((engine) => g.usageSummary?.byEngine?.[engine])
        || (g.steps || []).some((step) => WEB_ENGINES.has(step.engine) || WEB_ENGINES.has(step.jobRef?.engine)
          || (["agent_consult", "agent_delegate"].includes(step.action)
            && ["codex", "agy"].includes(step.engine || step.jobRef?.engine)));
      const countText = esc(t("hud.stepsBadge", { count: entries.length }));
      const baseStatusTitle = t(active ? "hud.statusRunning" : g.hasError ? "hud.opsFailed" : "hud.statusDone");
      const hasDiscussion = g.hasAiSummary && g.hasDiscussionSummary;
      const discussionLabel = state.lang === "en" ? "With discussion" : "含讨论";
      const statusTitle = esc(hasDiscussion || (!active && g.hasAiSummary)
        ? `${baseStatusTitle} · ${hasDiscussion ? discussionLabel + " · " : ""}${g.aiSummaryTitle || t("hud.aiView")}`
        : baseStatusTitle);
      const iconDone = '<svg class="hud-st-svg" viewBox="0 0 16 16" aria-hidden="true"><path d="M3.2 8.4l3.1 3.2L13 4.8" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>';
      const iconAiDone = '<svg class="hud-st-svg hud-st-ai" viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M13.5 8.5A5.5 5.5 0 1 1 7.5 2.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/><path d="M5.2 8.2l1.95 1.95L10.7 6.5" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/><path d="M12.3 1.2l.75 2.05L15.1 4l-2.05.75L12.3 6.8l-.75-2.05L9.5 4l2.05-.75L12.3 1.2z" fill="currentColor"/></svg>';
      const iconRun = '<svg class="hud-st-svg" viewBox="0 0 16 16" aria-hidden="true"><circle class="hud-dot hud-dot-1" cx="3.5" cy="8" r="1.8" fill="currentColor"/><circle class="hud-dot hud-dot-2" cx="8" cy="8" r="1.8" fill="currentColor"/><circle class="hud-dot hud-dot-3" cx="12.5" cy="8" r="1.8" fill="currentColor"/></svg>';
      const iconWarn = '<svg class="hud-st-svg" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 3v6" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"/><circle cx="8" cy="12.4" r="1.5" fill="currentColor"/></svg>';
      const iconAiWarn = '<svg class="hud-st-svg hud-st-ai" viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M8.25 3.6Q7.4 2.3 6.55 3.6L1.95 11.8A1.2 1.2 0 0 0 3.0 13.6H11.8A1.2 1.2 0 0 0 12.85 11.8L11.55 9.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/><path d="M7.4 6.4v3.0" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/><circle cx="7.4" cy="11.45" r="0.88" fill="currentColor"/><path d="M12.3 1.2l.75 2.05L15.1 4l-2.05.75L12.3 6.8l-.75-2.05L9.5 4l2.05-.75L12.3 1.2z" fill="currentColor"/></svg>';
      const statusPill = active
        ? `<span class="pill warn hud-steps-pill" title="${statusTitle}">${iconRun}<span>${entries.length ? countText : statusTitle}</span></span>`
        : g.hasError
          ? `<span class="pill ${hasEngine ? "model-warn" : "warn"} hud-steps-pill" title="${statusTitle}">${g.hasAiSummary ? iconAiWarn : iconWarn}<span>${countText}</span></span>`
          : `<span class="pill ${hasEngine ? "model-done" : "ok"} hud-steps-pill" title="${statusTitle}">${g.hasAiSummary ? iconAiDone : iconDone}<span>${countText}</span></span>`;
      const filesPill = g.fileCount
        ? `<span class="pill hud-files-pill">${esc(t("hud.filesBadge", { count: g.fileCount }))}</span>`
        : "";
      const chatSyncing = CHAT_SYNC_BUSY_STATUSES.includes(g.chatSyncState?.status);
      const chatNeedsCatchUp = Boolean(g.chatCanCatchUp || (!g.isActive && !chatSyncing && g.chatSyncState?.hasMoreHistory));
      const missing = chatNeedsCatchUp ? esc(t("hud.chatMissingBadge")) : "";
      const chatPill = missing ? `<span class="pill warn hud-chat-missing-pill" title="${missing}">${missing}</span>` : "";

      const cardStepKey = g.id || g.orgKey || "";
      const hadSeenCard = Boolean(expanded && cardStepKey && seenOpsStepsByCard.has(cardStepKey));
      let seenStepSet = (expanded && cardStepKey) ? seenOpsStepsByCard.get(cardStepKey) : null;
      if (expanded && cardStepKey && !seenStepSet) {
        if (seenOpsStepsByCard.size >= 200) {
          const firstKey = seenOpsStepsByCard.keys().next().value;
          if (firstKey !== undefined) seenOpsStepsByCard.delete(firstKey);
        }
        seenStepSet = new Set();
        seenOpsStepsByCard.set(cardStepKey, seenStepSet);
      }
      const reversedEntries = [...entries].reverse();
      const expandedBody = expanded
        ? `<div class="tl-active-steps">${reversedEntries
            .map(({ st: step, items }, idx) => {
              const st = step || items[items.length - 1].st;
              const firstItemSt = items?.[0]?.st;
              const entryKey = items
                ? String(firstItemSt?.id || firstItemSt?.jobId || firstItemSt?.callId || `${st.action}|${firstItemSt?.createdAt || ""}|${reversedEntries.length - idx}`)
                : String(st.id || st.jobId || st.callId || `${st.action}|${st.createdAt || ""}|${reversedEntries.length - idx}`);
              const flipKey = `${cardStepKey}:${entryKey}`;
              const isNewStep = Boolean(hadSeenCard && seenStepSet && !seenStepSet.has(entryKey));
              if (seenStepSet) seenStepSet.add(entryKey);
              const groupCount = items?.length || 1;
              const classify = window.opsChat?.classifyStepOutcome;
              const groupHasRunning = groupCount > 1
                ? items.some(({ st: item }) => (classify ? classify(item) === "running" : Boolean(item.running)))
                : Boolean(st.running);
              const groupRealErrors = groupCount > 1
                ? items.filter(({ st: item }) => (classify ? classify(item) === "real_error" : isOpsError(item.status))).length
                : (classify ? (classify(st) === "real_error" ? 1 : 0) : (isOpsError(st.status) ? 1 : 0));
              const icon = groupHasRunning ? "🔄" : groupRealErrors > 0 ? "⚠️" : isBlockedStep(st) ? "ℹ️" : "✅";
              const rawSummary = String(st.summary || "");
              const actionLabel = window.gbLabels.formatActionLabel(st.action, state.lang);
              let labelHtml = "";
              const ref = st.jobRef || {};
              const engine = String(st.engine || ref.engine || "").toLowerCase();
              const isGeminiWebStep = engine === "gemini_web" || engine === "gemini_web_2";
              const isCopilotWebStep = engine === "copilot_web";
              const hasBadge = (["codex", "agy"].includes(engine)
                && ["agent_consult", "agent_delegate"].includes(st.action)) || isGeminiWebStep || isCopilotWebStep;
              let modelTip = "";
              if (groupCount > 1) {
                const count = state.lang === "en" ? `${groupCount} times` : `${groupCount} 次`;
                const errBadge = groupRealErrors > 0
                  ? ` <span class="td-group-err-badge">${state.lang === "en" ? `${groupRealErrors} ${groupRealErrors === 1 ? "error" : "errors"}` : `含 ${groupRealErrors} 项异常`}</span>`
                  : "";
                labelHtml = `${esc(`${actionLabel} · ${count}`)}${errBadge}`;
              } else if (hasBadge) {
                const badgeEngine = isGeminiWebStep ? (engine === "gemini_web_2" ? "gemini_web_2" : "gemini_web") : engine;
                const nonAuto = (v) => (v && String(v).trim().toLowerCase() !== "auto" ? v : "");
                modelTip = window.formatModelLabel({
                  model: nonAuto(st.model) || nonAuto(ref.model) || st.model || ref.model || "",
                  effort: nonAuto(st.effort) || nonAuto(ref.effort) || st.effort || ref.effort,
                  engine: badgeEngine, lang: state.lang,
                });
                labelHtml = `${engineTag(badgeEngine, modelTip)}<span class="ops-step-brief">${esc(isGeminiWebStep ? (state.lang === "en" ? (ENGINE_META[badgeEngine]?.shortName || "Gemini Web") : "分身协同") : actionLabel)}</span>`;
              } else {
                let cleanSummary = rawSummary.trim();
                if (actionLabel && cleanSummary.startsWith(actionLabel)) {
                  cleanSummary = cleanSummary.slice(actionLabel.length).replace(/^[\s·:\-—]+/, "");
                }
                const brief = cleanSummary ? ` · ${cleanSummary.slice(0, 60)}` : "";
                labelHtml = `${esc(actionLabel)}${esc(brief)}`;
              }
              const stepTip = groupCount > 1
                ? items.map(({ st }) => buildStepTooltip(st)).filter(Boolean).join("\n")
                : [modelTip, buildStepTooltip(st)].filter(Boolean).join("\n");
              return `
              <div class="ops-step-row${isNewStep ? " is-entering" : ""}" data-step-key="${esc(flipKey)}" title="${esc(stepTip)}">
                <span class="ops-step-idx">${reversedEntries.length - idx}.</span>
                <span>${icon}</span>
                <span class="ops-step-name${hasBadge ? " has-engine" : ""}">${labelHtml}</span>
                <span class="ops-step-time">${esc(formatLocalTime(st.createdAt).slice(11, 16))}</span>
              </div>`;
            })
            .join("")}</div>`
        : "";

      const latestUiSummary = (() => {
        if (g.uiSummary && String(g.uiSummary).trim()) return String(g.uiSummary).trim();
        const steps = g.steps || [];
        for (let i = steps.length - 1; i >= 0; i--) {
          const st = steps[i];
          const s = String(st?.uiSummary || st?.jobRef?.uiSummary || "").trim();
          if (s) return s;
        }
        return "";
      })();

      const collapsedPreview = !expanded && entries.length
        ? (latestUiSummary
          ? `<div class="tl-card-files tl-card-ui-summary" title="${esc(latestUiSummary)}">${esc(latestUiSummary)}</div>`
          : `<div class="tl-card-files">${esc(
              entries
                .slice(-3)
                .map(({ st: step, items }) => {
                  const st = step || items[items.length - 1].st;
                  return st.action === "project_inspect" && items?.length === 1 && st.summary
                    ? st.summary : window.gbLabels.formatActionLabel(st.action, state.lang);
                })
                .join(" → ")
            )}</div>`)
        : "";

      const titleTooltip = titleParts(g).filter(Boolean).join("\n");
      const orgKey = g.orgKey || g.id || "";
      const starred = Boolean(g.starred);
      const note = String(g.note || "").trim();
      const starTitle = state.lang === "en"
        ? (starred ? "Remove star" : "Star card")
        : (starred ? "取消收藏" : "收藏任务");
      const noteCornerLabel = state.lang === "en" ? "Edit note" : "查看或编辑备注";
      const starSvg = '<svg class="tl-star-svg" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 1.5l1.98 4.02 4.44.64-3.21 3.13.76 4.42L8 11.62l-3.97 2.09.76-4.42L1.58 6.16l4.44-.64L8 1.5z" stroke-linejoin="round" stroke-linecap="round"/></svg>';
      const noteCornerHtml = note
        ? `<button type="button" class="tl-card-note-corner" data-card-note-corner="${esc(orgKey)}" aria-label="${esc(noteCornerLabel)}"><svg viewBox="0 0 17 17" aria-hidden="true"><path d="M17 0 L17 10 A7 7 0 0 1 10 17 L0 17 Z" fill="currentColor"/></svg></button>`
        : "";
      const actIds = (g.steps || []).map((s) => s.id).filter(Boolean).join(",");
      const cpIds = (g.checkpointIds || []).join(",");

      return `
      <div class="tl-card${active ? " is-active" : ""}${expanded ? " is-expanded" : ""}" data-ctx-project-id="${esc(g.projectId || g.project || "")}"${g.hasAiSummary ? ' data-has-ai-summary="1"' : ""}${hasDiscussion ? ' data-has-discussion-summary="1"' : ""} data-ops-toggle="${esc(g.id)}" data-ops-default-open="${defaultOpen ? "1" : "0"}" data-ctx-card-key="${esc(orgKey)}" data-ctx-card-id="${esc(g.id)}" data-ctx-card-title="${esc(g.title)}" data-ctx-turn-id="${esc(g.turnId || "")}" data-ctx-chat-id="${esc(g.chatId || "")}" data-ctx-act-ids="${esc(actIds)}" data-ctx-cp-ids="${esc(cpIds)}"${note ? ` data-card-note="${esc(note)}"` : ""}>
        <div class="tl-card-head">
          <span class="tl-card-chevron" aria-hidden="true" data-collapse-caret><svg viewBox="0 0 12 12"><path d="M3 1.8 L10 6 L3 10.2 Z" fill="currentColor"/></svg></span>
          <div class="tl-card-title" title="${esc(titleTooltip)}" data-gb-tip-kind="hud-card">${esc(g.title)}</div>
          <button type="button" class="tl-card-star-btn${starred ? " is-starred" : ""}" data-card-star="${esc(orgKey)}" aria-pressed="${starred ? "true" : "false"}" aria-label="${esc(starTitle)}" title="${esc(starTitle)}">${starSvg}</button>
          <span class="tl-card-time">${esc(formatLocalTime(g.updatedAt))}</span>
        </div>
        <div class="tl-card-badges">
          ${statusPill}
          ${filesPill}
          ${active ? "" : moduleBubbleHtml(g)}
          ${chatPill}
          <span class="tl-card-inline-actions">
            <button type="button" class="btn btn-secondary btn-xs" data-ops-detail="${esc(g.id)}">${esc(t("hud.detailShort"))}</button>
          </span>
        </div>
        <div class="collapse-slot" data-collapse-body>${expandedBody}</div>
        ${collapsedPreview}
        ${noteCornerHtml}
      </div>`;
    };

    const _quotaSig = (q) => (q && typeof q === "object" ? `${q.codex5h ?? ""}/${q.codex7d ?? ""}/${q.agy5h ?? ""}/${q.agy7d ?? ""}` : "");
    const _turnsRenderFingerprint = (turns) => {
      if (!Array.isArray(turns) || !turns.length) return "";
      let out = String(turns.length);
      for (let i = 0; i < turns.length; i++) {
        const tr = turns[i];
        if (!tr) { out += "\n"; continue; }
        const steps = Array.isArray(tr.steps) ? tr.steps : [];
        const cpLen = Array.isArray(tr.checkpointIds) ? tr.checkpointIds.length : 0;
        out += `\x1f${tr.needsModuleConfirm ? 1 : 0}\x1f${(tr.suggestedModules || []).join(",")}`;
        out += "\x1f" + JSON.stringify(tr.assignedModules || []);
        out += `\x1f${tr.chatSyncState?.status || ""}\x1f${tr.chatSyncState?.revision ?? 0}\x1f${tr.chatSyncState?.hasMoreHistory ? 1 : 0}`;
        const u = tr.usageSummary;
        const uSig = u && typeof u === "object"
          ? `${u.totalTokens ?? ""}/${u.inputTokens ?? ""}/${u.outputTokens ?? ""}/${u.cachedTokens ?? ""}/${u.engine ?? ""}/${_quotaSig(u.quotaAfter)}`
          : "";
        out += `\n${tr.id || ""}\x1f${tr.orgKey || ""}\x1f${tr.turnId || ""}\x1f${tr.chatId || ""}\x1f${tr.status || ""}\x1f${tr.active || tr.isActive ? 1 : 0}\x1f${tr.hasError ? 1 : 0}\x1f${tr.chatCanCatchUp ? 1 : 0}\x1f${tr.fileCount || 0}\x1f${tr.updatedAt || ""}\x1f${tr.title || ""}\x1f${tr.turnPrompt || ""}\x1f${tr.summary || ""}\x1f${tr.uiSummary || ""}\x1f${tr.projectId || tr.project || ""}\x1f${tr.hasAiSummary ? tr.aiSummaryTitle || "1" : ""}\x1f${tr.hasDiscussionSummary ? 1 : 0}\x1f${tr.starred ? 1 : 0}\x1f${tr.note || ""}\x1f${uSig}\x1f${steps.length}\x1f${cpLen}`;
        for (let j = 0; j < steps.length; j++) {
          const s = steps[j];
          if (!s) continue;
          const jr = s.jobRef && typeof s.jobRef === "object" ? s.jobRef : null;
          const jrSig = jr
            ? `${jr.status || ""}/${jr.engine || ""}/${jr.model || ""}/${jr.effort || ""}/${jr.uiSummary || ""}/${jr.tokenUsage?.totalTokens ?? ""}/${_quotaSig(jr.quotaAfter)}`
            : "";
          out += `\x1e${s.id || ""}\x1f${s.action || ""}\x1f${s.status || ""}\x1f${s.outcome || ""}\x1f${s.running ? 1 : 0}\x1f${s.summary || ""}\x1f${s.uiSummary || ""}\x1f${s.engine || ""}\x1f${s.model || ""}\x1f${s.effort || ""}\x1f${s.createdAt || ""}\x1f${s.tokenUsage?.totalTokens ?? ""}\x1f${_quotaSig(s.quotaAfter)}\x1f${jrSig}`;
        }
      }
      return out;
    };

    const bucketItems = buckets.map((b, idx) => {
      const defaultOpen = idx === 0 || b.hasActive;
      const chatExpanded = state.opsChatExpansion.get(b.key) ?? defaultOpen;
      const displayTitle = b.chatTitle || t("hud.otherChatGroup");
      const fullTitle = b.chatTitleFull || displayTitle;
      const chatHasMore = Boolean(state.opsChatHasMore && state.opsChatHasMore[b.key]);
      const chatLoadingMore = Boolean(state.opsChatLoadingMore && state.opsChatLoadingMore.has(b.key));
      const chatLimit = Number(state.opsChatLimits?.get?.(b.key) || state.hudPageSize || 20);
      const turnCountLabel = chatHasMore ? `${b.turns.length}+` : String(b.turns.length);
      const metaText = `${t("hud.turnsBadge", { count: turnCountLabel })} · ${formatLocalTime(b.updatedAt)}`;
      const allActIds = b.turns.flatMap((x) => (x.steps || []).map((s) => s.id).filter(Boolean)).join(",");
      const allCpIds = b.turns.flatMap((x) => x.checkpointIds || []).join(",");
      const expandedTurnStates = chatExpanded
        ? b.turns.map((turn, tIdx) => {
            const turnDefaultOpen = idx === 0 && tIdx === 0;
            const turnActive = Boolean(turn.active || turn.isActive || turn.status === "running");
            const turnExpanded = state.opsCardExpansion.get(turn.id) ?? (turnDefaultOpen || turnActive);
            return [turn.id, turnDefaultOpen ? 1 : 0, turnExpanded ? 1 : 0];
          })
        : null;
      const sig = JSON.stringify([
        state.lang,
        b.key,
        b.chatId,
        displayTitle,
        fullTitle,
        metaText,
        b.hasActive ? 1 : 0,
        defaultOpen ? 1 : 0,
        chatExpanded ? 1 : 0,
        chatHasMore ? 1 : 0,
        chatLoadingMore ? 1 : 0,
        chatLimit,
        allActIds,
        allCpIds,
        chatExpanded ? expandedTurnStates : b.turns.length,
        chatExpanded ? _turnsRenderFingerprint(b.turns) : null,
      ]);
      return {
        key: b.key,
        sig,
        renderHtml: () => {
          const chatFooterHtml = chatExpanded ? buildChatFooterHtml(b.key) : "";
          return `\n      <div class="ops-chat-group${chatExpanded ? " is-expanded" : ""}${b.hasActive ? " is-active" : ""}">\n        <div class="ops-chat-head" data-chat-toggle="${esc(b.key)}" data-chat-default-open="${defaultOpen ? "1" : "0"}" data-ctx-chat-key="${esc(b.key)}" data-ctx-chat-id="${esc(b.chatId)}" data-ctx-chat-title="${esc(fullTitle)}" data-ctx-act-ids="${esc(allActIds)}" data-ctx-cp-ids="${esc(allCpIds)}">\n          <span class="ops-chat-chevron" aria-hidden="true" data-collapse-caret><svg viewBox="0 0 12 12"><path d="M3 1.8 L10 6 L3 10.2 Z" fill="currentColor"/></svg></span>\n          <div class="ops-chat-title" title="${esc(fullTitle)}">${esc(displayTitle)}</div>\n          <span class="ops-chat-meta">${esc(metaText)}</span>\n        </div>\n        <div class="collapse-slot" data-collapse-body>${chatExpanded ? `<div class="ops-chat-body">${b.turns.map((turn, tIdx) => renderTurnCard(turn, idx === 0 && tIdx === 0)).join("")}${chatFooterHtml}</div>` : ""}</div>\n      </div>`;
        },
      };
    });

    const footerHtml = buildWaterfallFooterHtml();
    const listSignature = `${state.lang}|${filterMode}|${state.opsArchivedCount}|${allGroups.length}|${changedGroups.length}|${state.opsHasMoreChats ? 1 : 0}|${state.opsLoadingMoreChats ? 1 : 0}|${state.hudPageSize || 20}\n${bucketItems.map((item) => item.sig).join("\n")}`;
    if (hudListSignatures.get(list) === listSignature) return;
    if (typeof onBeforeDomUpdate === "function") onBeforeDomUpdate();

    if (canReconcileDom(list)) {
      reconcileHudBuckets(list, bucketItems, listSignature, footerHtml);
    } else {
      replaceHudList(list, bucketItems.map((item) => item.renderHtml()).join("") + footerHtml, listSignature);
    }
  }

  async function openOpsDetail(groupId) {
    const bridge = api();
    if (bridge && bridge.open_task_detail) {
      try {
        const res = await bridge.open_task_detail(groupId);
        if (res && res.ok) return;
        if (res && res.error) toast(res.error, true);
      } catch (err) {
        toast(String(err), true);
      }
    }
  }

  return { renderOpsGroups, openOpsDetail, showOpsStep, hasGroupChanges };
};
