(() => {
  "use strict";

  const ICONS = {
    sparkle: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3z"/></svg>',
    copy: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 5H6a1 1 0 0 0-1 1v14a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V6a1 1 0 0 0-1-1h-3"/><rect x="9" y="3" width="6" height="4" rx="1"/></svg>',
    path: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>',
    folder: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 17V6a2 2 0 0 1 2-2h4l2 3h7a2 2 0 0 1 2 2v2M3 17l3-6h16l-3 8H5a2 2 0 0 1-2-2Z"/></svg>',
    collapse: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="18 15 12 9 6 15"/></svg>',
    view: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="13" y2="17"/></svg>',
    check: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>',
    close: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>',
  };

  function findRawCard(target) {
    const el = target?.closest?.("[data-raw-summary]");
    const rawText = String(el?.dataset?.rawSummary || "").trim();
    if (!rawText) return null;
    const step = el.closest?.(".td-ops-step");
    const group = el.closest?.("details.td-step-group");
    const titleEl = step?.querySelector?.(".td-ops-head-left strong")
      || group?.querySelector?.("summary .td-ops-head-left strong");
    const title = String(el.dataset?.rawTitle || titleEl?.textContent || "").trim();
    const action = String(el.dataset?.rawAction || titleEl?.getAttribute?.("title") || "").trim();
    return { title, action, rawText };
  }

  function findExpandedFoldTrigger(target) {
    const openPanel = target?.closest?.(".td-chat-fold-panel:not([hidden])");
    if (!openPanel) return null;
    const key = openPanel.dataset?.foldPanelKey;
    const pair = openPanel.closest(".td-chat-fold-pair");
    if (!key || !pair) return null;
    const btn = Array.from(pair.querySelectorAll("button.td-chat-raw-toggle[data-reply-raw-key], button.td-chat-raw-toggle[data-verify-key]"))
      .find((el) => el.dataset?.replyRawKey === key || el.dataset?.verifyKey === key);
    return btn && btn.getAttribute?.("aria-expanded") === "true" ? btn : null;
  }

  function extractBubbleBody(bubble) {
    const rawBodies = Array.from(bubble.querySelectorAll(".td-chat-raw-body"))
      .filter((el) => !el.closest(".td-chat-substeps"));
    if (rawBodies.length && rawBodies[0].textContent.trim()) return rawBodies[0].textContent.trim();
    const digest = bubble.querySelector(".td-host-ops-digest");
    if (digest && digest.textContent.trim()) return digest.textContent.trim();
    const texts = Array.from(bubble.querySelectorAll(".td-chat-text"))
      .filter((el) => !el.closest(".td-chat-substeps") && !el.classList.contains("td-chat-progress") && !el.classList.contains("td-chat-meta"))
      .map((el) => el.textContent.trim())
      .filter(Boolean);
    return texts.join("\n").trim();
  }

  function bind({ api, state, esc, toast, loadTask }) {
    const menu = document.getElementById("td-ctx-menu");
    const mainEl = document.getElementById("td-main");
    if (!menu || !mainEl) return;
    const inflightSummaries = new Set();
    const rawModal = document.getElementById("td-raw-modal");
    const rawModalTitle = document.getElementById("td-raw-modal-title");
    const rawModalSub = document.getElementById("td-raw-modal-sub");
    const rawModalBody = document.getElementById("td-raw-modal-body");
    const rawModalCopy = document.getElementById("td-raw-modal-copy");
    const rawModalClose = document.getElementById("td-raw-modal-close");
    let activeRawText = "";
    let rawCopyTimer = 0;

    const closeRawModal = () => {
      if (!rawModal) return;
      window.clearTimeout(rawCopyTimer);
      rawCopyTimer = 0;
      rawModal.classList.remove("is-open");
      activeRawText = "";
    };

    const openRawModal = (title, action, text) => {
      if (!rawModal || !rawModalTitle || !rawModalBody) return;
      const en = state.lang === "en";
      rawModalTitle.textContent = title || action || (en ? "Original" : "原文");
      if (rawModalSub) {
        const showSub = Boolean(action && action !== rawModalTitle.textContent);
        rawModalSub.textContent = showSub ? action : "";
        rawModalSub.classList.toggle("hidden", !showSub);
      }
      rawModalBody.textContent = text;
      activeRawText = text;
      if (rawModalCopy) {
        const copyLabel = en ? "Copy original" : "复制原文";
        rawModalCopy.innerHTML = ICONS.copy;
        rawModalCopy.title = copyLabel;
        rawModalCopy.setAttribute("aria-label", copyLabel);
        delete rawModalCopy.dataset.feedback;
      }
      if (rawModalClose) {
        const closeLabel = en ? "Close" : "关闭";
        rawModalClose.innerHTML = ICONS.close;
        rawModalClose.title = closeLabel;
        rawModalClose.setAttribute("aria-label", closeLabel);
      }
      rawModal.classList.add("is-open");
    };

    rawModalCopy?.addEventListener("click", async () => {
      if (!activeRawText) return;
      const en = state.lang === "en";
      const ok = await copyPlainText(activeRawText, en ? "Original copied" : "已复制原文");
      if (ok && rawModalCopy) {
        window.clearTimeout(rawCopyTimer);
        rawModalCopy.innerHTML = ICONS.check;
        rawModalCopy.dataset.feedback = "copied";
        rawCopyTimer = window.setTimeout(() => {
          rawModalCopy.innerHTML = ICONS.copy;
          delete rawModalCopy.dataset.feedback;
        }, 1400);
      }
    });
    rawModalClose?.addEventListener("click", closeRawModal);
    rawModal?.addEventListener("click", (e) => {
      if (e.target === rawModal) closeRawModal();
    });

    const hideMenu = () => {
      menu.classList.add("hidden");
      menu.innerHTML = "";
    };

    const copyPlainText = async (text, okMsg) => {
      const bridge = api();
      try {
        if (bridge && typeof bridge.copy_text === "function") {
          const res = await bridge.copy_text(text);
          if (res && res.ok === false) throw new Error();
        } else if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(text);
        } else {
          throw new Error();
        }
        toast(okMsg);
        return true;
      } catch {
        toast(state.lang === "en" ? "Copy failed" : "复制失败");
        return false;
      }
    };

    mainEl.addEventListener("contextmenu", (e) => {
      const sel = window.getSelection ? window.getSelection().toString().trim() : "";
      if (sel) {
        hideMenu();
        return;
      }
      const rawCard = findRawCard(e.target);
      const bubble = e.target.closest("[data-ctx-bubble]");
      if (!rawCard && !bubble) {
        hideMenu();
        return;
      }
      const en = state.lang === "en";
      const items = [];
      let logPath = "";
      const inStepCard = Boolean(rawCard || e.target.closest?.(".td-ops-step, .td-step-group, .td-bubble-step-list"));
      if (bubble) {
        const collapseTrigger = findExpandedFoldTrigger(e.target);
        const collapseFoldKey = collapseTrigger ? (collapseTrigger.dataset?.replyRawKey || collapseTrigger.dataset?.verifyKey || "") : "";
        if (collapseFoldKey) {
          items.push({ id: "collapse-fold", icon: ICONS.collapse, label: en ? "Collapse" : "收起", disabled: false, foldPanelKey: collapseFoldKey });
        }
        if (!inStepCard) {
          const target = bubble.dataset.ctxTarget || "";
          const jid = bubble.dataset.ctxJobId || "";
          const sumStatus = bubble.dataset.ctxSummaryStatus || "";
          const running = bubble.dataset.ctxRunning === "1";
          logPath = bubble.dataset.ctxLogPath || "";
          const bodyText = extractBubbleBody(bubble);
          const isAiBubble = target === "prompt" || target === "reply" || target === "take";
          const canSummarizeTarget = isAiBubble && Boolean(jid);
          if (canSummarizeTarget) {
            const key = `${jid}:${target}`;
            let label = en ? "AI Summary" : "AI 总结";
            let disabled = false;
            if (sumStatus === "ready") {
              label = en ? "Summary done" : "已完成总结";
              disabled = true;
            } else if (running && target === "reply") {
              label = en ? "Waiting for reply" : "等待回复完成";
              disabled = true;
            } else if (sumStatus === "pending" || inflightSummaries.has(key)) {
              label = en ? "Summarizing..." : "总结中…";
              disabled = true;
            } else if (sumStatus === "failed") {
              label = en ? "Retry AI Summary" : "重新总结";
            } else if (!bodyText) {
              disabled = true;
            }
            items.push({ id: "summarize", icon: ICONS.sparkle, label, disabled, key, jid, target, bodyText });
          }
          if (isAiBubble && bodyText) {
            items.push({ id: "copy-body", icon: ICONS.copy, label: en ? "Copy text" : "复制正文", disabled: false, bodyText });
          }
        }
      }
      if (rawCard) {
        items.push({ id: "view-raw", icon: ICONS.view, label: en ? "View original" : "查看原文", disabled: false, rawTitle: rawCard.title, rawAction: rawCard.action, rawText: rawCard.rawText });
      }
      if (logPath) {
        if (items.length) items.push({ sep: true });
        items.push({ id: "copy-log", icon: ICONS.path, label: en ? "Copy log path" : "复制日志路径", disabled: false, logPath });
        items.push({ id: "reveal-log", icon: ICONS.folder, label: en ? "Locate log file" : "定位日志文件", disabled: false, logPath });
      }
      if (!items.length) {
        hideMenu();
        return;
      }
      e.preventDefault();
      menu.innerHTML = items.map((item, idx) => item.sep
        ? '<div class="td-ctx-sep"></div>'
        : `<button type="button" class="td-ctx-item" role="menuitem" data-ctx-idx="${idx}"${item.disabled ? " disabled" : ""}>${item.icon}<span>${esc(item.label)}</span></button>`
      ).join("");
      menu._ctxItems = items;
      menu.classList.remove("hidden");
      const rect = menu.getBoundingClientRect();
      const left = Math.max(6, Math.min(e.clientX, window.innerWidth - rect.width - 6));
      const top = Math.max(6, Math.min(e.clientY, window.innerHeight - rect.height - 6));
      menu.style.left = `${left}px`;
      menu.style.top = `${top}px`;
    });

    menu.addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-ctx-idx]");
      if (!btn || btn.disabled) return;
      const item = (menu._ctxItems || [])[Number(btn.dataset.ctxIdx)];
      hideMenu();
      if (!item) return;
      const en = state.lang === "en";
      if (item.id === "view-raw") {
        openRawModal(item.rawTitle, item.rawAction, item.rawText);
      } else if (item.id === "collapse-fold") {
        const key = item.foldPanelKey;
        const toggleBtn = key && Array.from(mainEl.querySelectorAll("button.td-chat-raw-toggle[data-reply-raw-key], button.td-chat-raw-toggle[data-verify-key]"))
          .find((el) => (el.dataset?.replyRawKey === key || el.dataset?.verifyKey === key) && el.getAttribute?.("aria-expanded") === "true");
        toggleBtn?.click?.();
      } else if (item.id === "copy-body") {
        await copyPlainText(item.bodyText, en ? "Text copied" : "已复制正文");
      } else if (item.id === "copy-log") {
        await copyPlainText(item.logPath, en ? "Log path copied" : "已复制日志路径");
      } else if (item.id === "reveal-log") {
        const bridge = api();
        try {
          const res = await bridge?.reveal_path?.(item.logPath);
          if (!res?.ok) toast(res?.error || (en ? "Could not locate log file" : "无法打开日志位置"));
        } catch {
          toast(en ? "Could not locate log file" : "无法打开日志位置");
        }
      } else if (item.id === "summarize") {
        const bridge = api();
        if (!bridge || typeof bridge.retry_bubble_summary !== "function") {
          toast(en ? "Summary API unavailable" : "当前环境不支持手动总结");
          return;
        }
        inflightSummaries.add(item.key);
        toast(en ? "Generating AI summary..." : "正在生成 AI 总结…");
        try {
          const res = await bridge.retry_bubble_summary(item.jid, item.target, item.bodyText);
          if (res?.ok) {
            await loadTask(state.taskId, { keepSelection: true });
            toast(en ? "AI summary ready" : "已完成 AI 总结");
          } else {
            toast(res?.error || (en ? "AI summary failed" : "AI 总结失败"));
          }
        } catch {
          toast(en ? "AI summary failed" : "AI 总结失败");
        } finally {
          inflightSummaries.delete(item.key);
        }
      }
    });

    const closeOverlays = () => {
      hideMenu();
      closeRawModal();
    };
    window.tdContextMenu.closeOverlays = closeOverlays;

    document.addEventListener("click", (e) => {
      if (!e.target.closest("#td-ctx-menu")) hideMenu();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeOverlays();
    });
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) closeOverlays();
    });
    window.addEventListener("blur", hideMenu);
    mainEl.addEventListener("scroll", hideMenu, { passive: true });
  }

  window.tdContextMenu = { bind, extractBubbleBody, findExpandedFoldTrigger, findRawCard, closeOverlays: () => {} };
})();
