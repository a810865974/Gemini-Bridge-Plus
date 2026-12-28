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

    const splitNames = value => value.split(/[,，、]/).map(n => n.trim()).filter(Boolean);

    function fillSuggestion(form, value) {
      const input = form.querySelector("input");
      const names = splitNames(input.value);
      if (!names.includes(value)) input.value = [...names, value].join(state.lang === "en" ? ", " : "、");
      input.focus();
    }

    function bindAssignment(form, assign, aliases = []) {
      const submit = form.querySelector('[type="submit"]');
      const selected = () => [...form.querySelectorAll('[aria-pressed="true"]')].map(btn => btn.value);
      const names = () => splitNames(form.querySelector("input").value);
      const validate = () => { submit.disabled = !selected().length && !names().length; };
      form.oninput = validate;
      form.onclick = e => {
        const btn = e.target.closest('button[type="button"]');
        if (!btn) return;
        if (btn.name === "doc") return assign({ action: "doc" });
        if (btn.name === "suggest") fillSuggestion(form, btn.value);
        if (btn.name === "match") btn.setAttribute("aria-pressed", btn.getAttribute("aria-pressed") !== "true");
        validate();
      };
      form.onsubmit = e => {
        e.preventDefault();
        const choice = { action: "set", moduleIds: selected(), names: names() };
        if (!choice.moduleIds.length && !choice.names.length) return;
        if (choice.moduleIds.length === 1 && !choice.names.length && aliases.length) choice.aliases = aliases;
        assign(choice);
      };
      validate();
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

    function assignmentHtml(data, options, dialog = false) {
      const selected = new Set(data.assignedModules?.map(m => m.moduleId));
      const direct = (data.suggestedModules || []).map(s => s.trim()).filter(Boolean);
      const names = new Set(direct.length ? direct : (data.digest?.modules || []).map(m =>
        [m.domain?.trim(), m.feature?.trim()].filter(Boolean).join(" / ")).filter(Boolean));
      const prefix = state.lang === "en" ? "Suggested: " : "推荐：";
      return `<nav>${options.map(m => `<button type="button" name="match" value="${esc(m.id)}" aria-pressed="${selected.has(m.id)}">${esc(m.name)}</button>`).join("")}</nav>
      <nav>${[...names].map(name => `<button type="button" name="suggest" value="${esc(name)}">${prefix}${esc(name)}</button>`).join("")}</nav>
      <input class="hud-modal-input" placeholder="${esc(t("hud.createFeature"))}" aria-label="${esc(t("hud.createFeature"))}">
      ${dialog ? "<footer>" : ""}
      <button type="submit" class="btn btn-primary"${options.some(m => selected.has(m.id)) ? "" : " disabled"}>${esc(t("hud.confirm"))}</button>
      ${dialog ? `<button type="button" name="cancel">${esc(t("hud.cancel"))}</button>` : ""}
      <button type="button" name="doc">${esc(t("hud.toDocs"))}</button>${dialog ? "</footer>" : ""}`;
    }

    async function featureOptions(projectId) {
      const res = await dispatch("memory.overview", { projectId, summarizedOnly: false });
      if (!res.ok || res.data?.ok === false) throw new Error(res.error?.message || res.data?.error?.message || t("hud.assignFail"));
      return (res.data.tree || []).flatMap(root => [
        { id: root.module_id, name: root.name },
        ...(root.children || []).map(c => ({ id: c.module_id, name: `${root.name} / ${c.name}` })),
      ]);
    }

    function confirmedAssignment({ moduleId, moduleName: label, assignedModules: modules }, choice) {
      const full = String(label || "");
      const assignedModules = Array.isArray(modules) ? modules : choice.action === "doc" ? [] :
        [{ moduleId, label: full, name: full.split(" / ").at(-1), locked: true }];
      return { needsModuleConfirm: false, suggestedModules: [], assignedModules };
    }

    const aiSummaryState = { reqSeq: 0, markdown: "", estimatedTokens: 0, refresh: null };
    let confirmTimer;
    let copyTimer;
    let closeTimer;
    let ownerLoadTimer, ownerCloseTimer, ownerOpenSeq = 0;

    const els = () => ({
      modal: document.getElementById("hud-ai-summary-modal"),
      titleEl: document.getElementById("hud-ai-summary-title"),
      ownerWrap: document.getElementById("hud-ai-summary-owner-wrap"),
      bodyEl: document.getElementById("hud-ai-summary-body"),
      copyBtn: document.getElementById("hud-ai-summary-copy"),
      closeBtn: document.getElementById("hud-ai-summary-close"),
      regenerateBtn: document.getElementById("hud-ai-summary-regenerate"),
      jumpBtn: document.getElementById("hud-ai-summary-jump"),
    });

    const duration = (modal, key, fallback) => {
      const ms = parseFloat(getComputedStyle(modal).getPropertyValue("--anim-" + key));
      return Number.isFinite(ms) ? ms : fallback;
    };

    const closeOwner = ({ immediate = false } = {}) => {
      ++ownerOpenSeq;
      clearTimeout(ownerLoadTimer);
      const { modal, ownerWrap } = els();
      const form = ownerWrap?.querySelector("form");
      const toggle = ownerWrap?.querySelector("button");
      if (toggle && !form?.inert) toggle.disabled = false;
      if (!form || !form.classList.contains("is-open")) {
        if (immediate) {
          clearTimeout(ownerCloseTimer);
          if (form) form.hidden = true;
        }
        return false;
      }
      clearTimeout(ownerCloseTimer);
      toggle.setAttribute("aria-expanded", "false");
      form.classList.remove("is-open");
      if (immediate || matchMedia("(prefers-reduced-motion: reduce)").matches) form.hidden = true;
      else ownerCloseTimer = setTimeout(() => { form.hidden = true; }, duration(modal, "fast", 140));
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
      const { copyBtn, regenerateBtn, closeBtn } = els();
      const key = regenerateBtn?.classList.contains("is-confirming") ? "hud.aiRegenerateConfirm" : "hud.aiRegenerate";
      for (const [btn, label] of [[copyBtn, t("hud.aiSummaryCopy")], [regenerateBtn, t(key)], [closeBtn, t("hud.close")]]) {
        if (!btn) continue;
        setSummaryTip(btn, label);
        btn.setAttribute("aria-label", label);
      }
    };

    function resetConfirm() {
      if (!els().regenerateBtn?.classList.contains("is-confirming")) return;
      clearTimeout(confirmTimer);
      els().regenerateBtn?.classList.remove("is-confirming");
      syncLanguage();
    }

    const showSummary = () => {
      const { modal } = els();
      if (!modal || modal.classList.contains("is-open")) return;
      modal.classList.remove("hidden");
      void modal.offsetWidth;
      modal.classList.add("is-open");
    };

    const close = () => {
      resetConfirm();
      const { modal } = els();
      closeOwner({ immediate: true });
      aiSummaryState.reqSeq += 1;
      if (!modal?.classList.contains("is-open")) return;
      modal.classList.remove("is-open");
      const delay = matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 :
        Math.max(duration(modal, "fast", 140), duration(modal, "drawer", 320));
      closeTimer = setTimeout(() => modal.classList.add("hidden"), delay);
    };

    const open = async (target) => {
      const { modal, titleEl, ownerWrap, bodyEl, copyBtn, regenerateBtn, jumpBtn } = els();
      if (!modal || !bodyEl) return;
      resetConfirm();
      if (jumpBtn) {
        jumpBtn.classList.add("hidden");
        jumpBtn.disabled = true;
        jumpBtn.onclick = null;
      }
      const seq = ++aiSummaryState.reqSeq;
      clearTimeout(closeTimer);
      closeOwner({ immediate: true });
      ownerWrap.hidden = true;
      ownerWrap.replaceChildren();
      clearTimeout(copyTimer);
      copyBtn?.classList.remove("is-copied");
      const card = target.scope === "card";
      const proj = target.projectId || (card ? "" : state.selectedProjectId) || "";
      if (regenerateBtn) {
        regenerateBtn.classList.toggle("hidden", !card);
        regenerateBtn.disabled = true;
        regenerateBtn.onclick = card ? () => {
          if (regenerateBtn.classList.contains("is-confirming")) {
            resetConfirm();
            return open({ ...target, mode: "regenerate" });
          }
          regenerateBtn.classList.add("is-confirming");
          syncLanguage();
          confirmTimer = setTimeout(resetConfirm, 3000);
        } : null;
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
          if (jumpBtn) {
            jumpBtn.classList.remove("hidden");
            jumpBtn.disabled = false;
            jumpBtn.onclick = async () => {
              const locateTarget = {
                moduleId: data.assignedModules?.[0]?.moduleId || "",
                cardKey: group?.orgKey || target.key || "",
                cardId: target.cardId || "",
                turnId: group?.turnId || target.turnId || "",
                chatId: target.chatId || "",
              };
              try {
                const result = await api().open_console_memory(proj, locateTarget);
                if (!result.ok) toast(result.error, true);
              } catch (err) { toast(String(err), true); }
            };
          }
          if (group) {
            bumpEpoch?.();
            group.hasAiSummary = true;
            group.assignedModules = data.assignedModules || [];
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
          if (!card || !proj || proj === "__unassigned__") return;
          ownerWrap.innerHTML = ownerHtml(data);
          ownerWrap.hidden = false;
          const toggle = ownerWrap.querySelector("button"), form = ownerWrap.querySelector("form");
          const showOwnerForm = () => {
            form.hidden = false;
            void form.offsetWidth;
            form.classList.add("is-open");
            toggle.setAttribute("aria-expanded", "true");
          };
          toggle.onclick = async () => {
            if (!form.hidden && form.classList.contains("is-open")) return closeOwner();
            clearTimeout(ownerCloseTimer);
            form.hidden = true;
            const openSeq = ++ownerOpenSeq;
            const current = () => seq === aiSummaryState.reqSeq && openSeq === ownerOpenSeq && form.isConnected;
            toggle.disabled = true;
            let loadTimer;
            try {
              const pending = featureOptions(proj);
              loadTimer = ownerLoadTimer = setTimeout(() => {
                if (!current()) return;
                form.textContent = t("hud.aiReading");
                showOwnerForm();
              }, duration(modal, "load-delay", 150));
              const options = await pending;
              if (!current()) return;
              form.innerHTML = assignmentHtml(data, options);
              bindAssignment(form, assign, data.needsModuleConfirm ? data.suggestedModules || [] : []);
              showOwnerForm();
            } catch (err) {
              if (!current()) return;
              form.textContent = err.message;
              showOwnerForm();
            } finally {
              clearTimeout(loadTimer);
              if (openSeq === ownerOpenSeq && toggle.isConnected && !form.inert) toggle.disabled = false;
            }
          };
          const assign = async choice => {
            if (form.inert) return;
            form.inert = toggle.disabled = true;
            try {
              const result = await dispatch("memory.card.confirm_module", { projectId: proj, cardId: target.cardId,
                cardKey: target.key || target.cardId, turnId: target.turnId || "", chatId: request.chatId, ...choice });
              if (!result.ok || result.data?.ok === false) throw new Error(result.error?.message || result.data?.error?.message || t("hud.assignFail"));
              const confirmed = confirmedAssignment(result.data, choice);
              Object.assign(findGroup() || {}, confirmed);
              bumpEpoch?.();
              renderOpsGroups();
              const names = confirmed.assignedModules.map(m => m.label || m.name).join(state.lang === "en" ? ", " : "、");
              toast(t("hud.assigned", { name: names || result.data.moduleName || t("hud.docs") }));
              if (seq !== aiSummaryState.reqSeq) return;
              Object.assign(data, confirmed);
              renderDigest();
              aiSummaryState.refresh = () => dispatch("hud.ai_summary", { ...request, mode: "view" });
            } catch (err) { toast(err.message, true); form.inert = toggle.disabled = false; }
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
      const { modal, ownerWrap, copyBtn, closeBtn, regenerateBtn } = els();
      closeBtn?.addEventListener("click", close);
      modal?.addEventListener("click", (e) => {
        if (!regenerateBtn?.contains(e.target)) resetConfirm();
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
      confirmedAssignment,
      setSummaryTip,
      ownerHtml,
      fillSuggestion,
      digestHtml,
      assignmentHtml,
      bindAssignment,
    };
  };
})();
