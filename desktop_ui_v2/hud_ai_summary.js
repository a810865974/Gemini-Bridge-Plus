(() => {
  "use strict";

  window.createHudAiSummaryController = function createHudAiSummaryController({
    state,
    t,
    esc,
    fmtTok,
    api,
    dispatch,
    toast,
    renderOpsGroups,
    bumpEpoch,
  }) {
    function setSummaryTip(el, tip) {
      el.removeAttribute("title");
      if (tip) el.setAttribute("data-gb-tip", tip);
      else el.removeAttribute("data-gb-tip");
    }

    function ownerHtml({ assignedModules = [], suggestedModules = [] }) {
      const names = assignedModules.map(m => (m.label || m.name) + (m.locked ? " 🔒" : ""));
      const suggestion = suggestedModules.find(s => s.trim())?.trim();
      const tone = names.length ? "assigned" : suggestion ? "pending" : "empty";
      const label = names[0] || (suggestion ? t("hud.pendingFeature") + " · " + suggestion : t("hud.unassigned"));
      const tip = (names.join(" · ") || label) + " · " + t("hud.reassign");
      return `<button type="button" id="hud-ai-summary-owner-btn" class="hud-ai-owner-pill" data-tone="${tone}"
      aria-controls="hud-ai-assignment" aria-expanded="false" data-gb-tip="${esc(tip)}"><span>${esc(label)}</span>${names.length > 1 ? " +" + (names.length - 1) : ""}</button>
      <form id="hud-ai-assignment" class="hud-ai-assignment" hidden></form>`;
    }

    function fillSuggestion(form, value) {
      const input = form.querySelector("input");
      input.value = value;
      input.focus();
    }

    function digestHtml({ digest: d }) {
      const label = key => esc(t("hud." + key));
      const list = items => items?.length ? `<ul>${items.map(item => `<li>${esc(item)}</li>`).join("")}</ul>` : "";
      const discussion = d.discussion;
      return `<article class="hud-ai-digest">
      <header><strong>${esc(d.title)}</strong>${(d.tags || []).map(tag => `<span class="hud-ai-tag" data-tag="${esc(tag)}">${esc(tag)}</span>`).join("")}</header>
      <div><b>${label("conclusion")}</b><p>${esc(d.conclusion)}</p></div>
      ${d.decisions?.length ? `<div><b>${label("decisions")}</b>${list(d.decisions)}</div>` : ""}
      ${discussion ? `<details><summary>${label("discussion")}</summary><p>${esc(discussion.summary)}</p>${list(discussion.points)}</details>` : ""}
    </article>`;
    }

    function assignmentHtml(data, options) {
      const selected = new Set(data.assignedModules?.map(m => m.moduleId));
      const direct = (data.suggestedModules || []).map(s => s.trim()).filter(Boolean);
      const names = new Set(direct.length ? direct : (data.digest?.modules || []).map(m =>
        [m.domain?.trim(), m.feature?.trim()].filter(Boolean).join(" / ")).filter(Boolean));
      const prefix = state.lang === "en" ? "Suggested: " : "推荐：";
      return `<nav>${options.map(m => `<button type="button" value="${esc(m.id)}" aria-pressed="${selected.has(m.id)}">${esc(m.name)}</button>`).join("")}</nav>
      <nav>${[...names].map(name => `<button type="button" name="suggest" value="${esc(name)}">${prefix}${esc(name)}</button>`).join("")}</nav>
      <input required placeholder="${esc(t("hud.createFeature"))}" aria-label="${esc(t("hud.createFeature"))}">
      <button type="submit">${esc(t("hud.confirm"))}</button><button type="button" name="doc">${esc(t("hud.toDocs"))}</button>`;
    }

    async function featureOptions(projectId) {
      const res = await dispatch("memory.overview", { projectId, summarizedOnly: false });
      if (!res.ok || res.data?.ok === false) throw new Error(res.error?.message || res.data?.error?.message || t("hud.assignFail"));
      return (res.data.tree || []).flatMap(root => [
        { id: root.module_id, name: root.name },
        ...(root.children || []).map(c => ({ id: c.module_id, name: `${root.name} / ${c.name}` })),
      ]);
    }

    const aiSummaryState = { reqSeq: 0, markdown: "", estimatedTokens: 0, refresh: null };
    let copyTimer;
    let closeTimer;

    const els = () => ({
      modal: document.getElementById("hud-ai-summary-modal"),
      titleEl: document.getElementById("hud-ai-summary-title"),
      ownerWrap: document.getElementById("hud-ai-summary-owner-wrap"),
      bodyEl: document.getElementById("hud-ai-summary-body"),
      copyBtn: document.getElementById("hud-ai-summary-copy"),
      closeBtn: document.getElementById("hud-ai-summary-close"),
      regenerateBtn: document.getElementById("hud-ai-summary-regenerate"),
    });

    const duration = (modal, key, fallback) => {
      const ms = parseFloat(getComputedStyle(modal).getPropertyValue("--anim-" + key));
      return Number.isFinite(ms) ? ms : fallback;
    };

    const closeOwner = () => {
      const { ownerWrap } = els();
      const form = ownerWrap?.querySelector("form");
      if (!form || form.hidden) return false;
      form.hidden = true;
      ownerWrap.querySelector("button").setAttribute("aria-expanded", "false");
      return true;
    };

    const focusOwnerButton = () => {
      els().ownerWrap?.querySelector("button")?.focus();
    };

    const isOpen = () => {
      const { modal } = els();
      return Boolean(modal && !modal.classList.contains("hidden"));
    };

    const syncLanguage = () => {
      const copy = document.getElementById("hud-ai-summary-copy");
      if (copy) {
        setSummaryTip(copy, t("hud.aiSummaryCopy"));
        copy.setAttribute("aria-label", t("hud.aiSummaryCopy"));
      }
    };

    const showSummary = () => {
      const { modal } = els();
      if (!modal || modal.classList.contains("is-open")) return;
      modal.classList.remove("hidden");
      void modal.offsetWidth;
      modal.classList.add("is-open");
    };

    const close = () => {
      const { modal } = els();
      closeOwner();
      aiSummaryState.reqSeq += 1;
      if (!modal?.classList.contains("is-open")) return;
      modal.classList.remove("is-open");
      const delay = matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 :
        Math.max(duration(modal, "fast", 140), duration(modal, "drawer", 320));
      closeTimer = setTimeout(() => modal.classList.add("hidden"), delay);
    };

    const open = async (target) => {
      const { modal, titleEl, ownerWrap, bodyEl, copyBtn, regenerateBtn } = els();
      if (!modal || !bodyEl) return;
      const seq = ++aiSummaryState.reqSeq;
      clearTimeout(closeTimer);
      closeOwner();
      ownerWrap.hidden = true;
      ownerWrap.replaceChildren();
      clearTimeout(copyTimer);
      copyBtn?.classList.remove("is-copied");
      const card = target.scope === "card";
      const proj = target.projectId || (card ? "" : state.selectedProjectId) || "";
      if (regenerateBtn) {
        regenerateBtn.classList.toggle("hidden", !card);
        regenerateBtn.disabled = true;
        regenerateBtn.onclick = card ? () => open({ ...target, mode: "regenerate" }) : null;
      }
      aiSummaryState.markdown = "";
      aiSummaryState.refresh = null;
      aiSummaryState.estimatedTokens = 0;

      if (titleEl) {
        titleEl.textContent = !card && target.title
          ? `${t("hud.aiSummaryTitle")} · ${target.title}`
          : t("hud.aiSummaryTitle");
        setSummaryTip(titleEl, "");
      }
      const loading = target.mode === "view" ? "hud.aiReading" : "hud.aiSummaryLoading";
      if (copyBtn) copyBtn.disabled = true;
      const showLoading = () => {
        if (seq !== aiSummaryState.reqSeq) return;
        bodyEl.innerHTML = `<div class="hud-ai-summary-status">${esc(t(loading))}</div>`;
        showSummary();
      };

      const request = {
        ...(card ? { mode: target.mode, turnId: target.turnId } : {}),
        scope: target.scope, key: target.key, cardId: target.cardId || "", chatId: target.chatId || "",
        title: target.title || "", projectId: proj, lang: state.lang,
      };
      const pending = dispatch("hud.ai_summary", request);
      let loadTimer;
      if (card && target.mode === "view") loadTimer = setTimeout(showLoading, duration(modal, "load-delay", 150));
      else showLoading();
      const res = await Promise.resolve(pending).catch(error => ({ ok: false, error }));
      clearTimeout(loadTimer);
      if (seq !== aiSummaryState.reqSeq) return;
      if (regenerateBtn) regenerateBtn.disabled = false;

      const data = res.ok ? res.data : null;
      if (data?.ok && (data.markdown || (card && data.digest))) {
        const findGroup = () => state.opsGroups.find(g => g.id === target.cardId && (g.chatId || "") === request.chatId
          && (g.projectId || g.project || "") === proj);
        if (card) {
          const group = findGroup();
          if (group) {
            bumpEpoch?.();
            group.hasAiSummary = true;
            group.needsModuleConfirm = Boolean(data.needsModuleConfirm);
            group.suggestedModules = Array.isArray(data.suggestedModules) ? data.suggestedModules : [];
            group.hasDiscussionSummary = Boolean(data.hasDiscussionSummary);
            group.aiSummaryTitle = data.digest?.title || "";
            renderOpsGroups();
          }
        }
        aiSummaryState.markdown = String(data.markdown || "");
        aiSummaryState.estimatedTokens = Number(data.estimatedTokens || 0);
        const renderDigest = () => {
          bodyEl.innerHTML = digestHtml(data);
          if (!card || !proj) return;
          ownerWrap.innerHTML = ownerHtml(data);
          ownerWrap.hidden = false;
          const toggle = ownerWrap.querySelector("button"), form = ownerWrap.querySelector("form");
          toggle.onclick = async () => {
            form.hidden = !form.hidden;
            toggle.setAttribute("aria-expanded", String(!form.hidden));
            if (form.hidden) return;
            toggle.disabled = true;
            form.textContent = t("hud.aiReading");
            try {
              const options = await featureOptions(proj);
              if (seq !== aiSummaryState.reqSeq || !form.isConnected) return;
              form.innerHTML = assignmentHtml(data, options);
            } catch (err) { form.textContent = err.message; }
            finally { toggle.disabled = false; }
          };
          const assign = async choice => {
            if (form.inert) return;
            form.inert = toggle.disabled = true;
            try {
              const result = await dispatch("memory.card.confirm_module", { projectId: proj, cardId: target.cardId,
                cardKey: target.key || target.cardId, turnId: target.turnId || "", chatId: request.chatId, ...choice });
              if (!result.ok || result.data?.ok === false) throw new Error(result.error?.message || result.data?.error?.message || t("hud.assignFail"));
              const { moduleId, moduleName: name = t("hud.docs") } = result.data;
              const confirmed = { needsModuleConfirm: false, suggestedModules: [] };
              Object.assign(findGroup() || {}, confirmed);
              bumpEpoch?.();
              renderOpsGroups();
              toast(t("hud.assigned", { name }));
              if (seq !== aiSummaryState.reqSeq) return;
              Object.assign(data, confirmed, { assignedModules: [{ moduleId, name, locked: true }] });
              renderDigest();
              aiSummaryState.refresh = () => dispatch("hud.ai_summary", { ...request, mode: "view" });
            } catch (err) { toast(err.message, true); form.inert = toggle.disabled = false; }
          };
          form.onclick = e => {
            const btn = e.target.closest('button[type="button"]');
            if (btn?.name === "suggest") return fillSuggestion(form, btn.value);
            if (btn) assign(btn.name === "doc" ? { action: "doc" } : { action: "match", moduleId: btn.value });
          };
          form.onsubmit = e => {
            e.preventDefault();
            const name = form.querySelector("input").value.trim();
            if (name) assign({ action: "create", name });
          };
        };
        if (card && data.digest) renderDigest();
        else bodyEl.innerHTML = `<pre class="hud-ai-summary-pre">${esc(aiSummaryState.markdown)}</pre>`;
        if (titleEl) {
          const modelLabel = data.model
            ? (window.formatModelLabel ? window.formatModelLabel({ model: data.model, lang: state.lang }) : String(data.model))
            : "AI";
          setSummaryTip(titleEl, t("hud.aiSummaryMeta", {
            model: modelLabel,
            turns: Number(data.turnCount || 1),
            tokens: fmtTok(aiSummaryState.estimatedTokens),
          }));
        }
        if (copyBtn) copyBtn.disabled = false;
      } else {
        const errCode = data?.error?.code || res.error?.code || "";
        const errMsg = data?.error?.message
          || res.error?.message
          || (errCode === "ai_model_not_ready" ? t("hud.aiSummaryNotReady") : t("hud.aiSummaryFail"));
        bodyEl.innerHTML = `<div class="hud-ai-summary-status is-error">${esc(errMsg)}</div>`;
      }
      showSummary();
    };

    function bindEvents() {
      const { modal, ownerWrap, copyBtn, closeBtn } = els();
      closeBtn?.addEventListener("click", close);
      modal?.addEventListener("click", (e) => {
        if (!ownerWrap.contains(e.target) && closeOwner() && e.target === modal) return;
        if (e.target === modal) close();
      });
      copyBtn?.addEventListener("click", async () => {
        const refresh = aiSummaryState.refresh;
        if (refresh) {
          const seq = aiSummaryState.reqSeq;
          const res = await refresh().catch(() => null);
          if (seq !== aiSummaryState.reqSeq || refresh !== aiSummaryState.refresh) return;
          if (!res?.ok || !res.data?.markdown) return toast(t("hud.aiSummaryFail"), true);
          Object.assign(aiSummaryState, { refresh: null, markdown: res.data.markdown, estimatedTokens: res.data.estimatedTokens });
        }
        if (!aiSummaryState.markdown) return;
        const copySeq = aiSummaryState.reqSeq;
        const bridge = api();
        const copyRes = bridge?.copy_text ? await bridge.copy_text(aiSummaryState.markdown) : null;
        if (copySeq !== aiSummaryState.reqSeq) return;
        if (copyRes && copyRes.ok) {
          clearTimeout(copyTimer);
          copyBtn.classList.add("is-copied");
          copyTimer = setTimeout(() => copyBtn.classList.remove("is-copied"), 1200);
          toast(t("hud.aiSummaryCopyOk", { tokens: fmtTok(aiSummaryState.estimatedTokens) }));
        } else {
          toast(t("hud.copyFail"), true);
        }
      });
    }

    return {
      bindEvents,
      open,
      close,
      closeOwner,
      focusOwnerButton,
      isOpen,
      syncLanguage,
      featureOptions,
      setSummaryTip,
      ownerHtml,
      fillSuggestion,
      digestHtml,
      assignmentHtml,
    };
  };
})();
