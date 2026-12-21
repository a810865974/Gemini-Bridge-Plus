(() => {
  "use strict";

  const ICONS = {
    sparkle: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3z"/></svg>',
    copy: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 5H6a1 1 0 0 0-1 1v14a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V6a1 1 0 0 0-1-1h-3"/><rect x="9" y="3" width="6" height="4" rx="1"/></svg>',
    path: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>',
    folder: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 17V6a2 2 0 0 1 2-2h4l2 3h7a2 2 0 0 1 2 2v2M3 17l3-6h16l-3 8H5a2 2 0 0 1-2-2Z"/></svg>',
    collapse: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="18 15 12 9 6 15"/></svg>',
  };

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
      } catch {
        toast(state.lang === "en" ? "Copy failed" : "复制失败");
      }
    };

    mainEl.addEventListener("contextmenu", (e) => {
      const sel = window.getSelection ? window.getSelection().toString().trim() : "";
      if (sel) {
        hideMenu();
        return;
      }
      const bubble = e.target.closest("[data-ctx-bubble]");
      if (!bubble) {
        hideMenu();
        return;
      }
      const en = state.lang === "en";
      const target = bubble.dataset.ctxTarget || "";
      const jid = bubble.dataset.ctxJobId || "";
      const sumStatus = bubble.dataset.ctxSummaryStatus || "";
      const running = bubble.dataset.ctxRunning === "1";
      const logPath = bubble.dataset.ctxLogPath || "";
      const bodyText = extractBubbleBody(bubble);
      const collapseTrigger = findExpandedFoldTrigger(e.target);
      const collapseFoldKey = collapseTrigger ? (collapseTrigger.dataset?.replyRawKey || collapseTrigger.dataset?.verifyKey || "") : "";
      const canSummarizeTarget = (target === "reply" || target === "prompt" || target === "take") && Boolean(jid);
      const items = [];
      if (collapseFoldKey) {
        items.push({ id: "collapse-fold", icon: ICONS.collapse, label: en ? "Collapse" : "收起", disabled: false, foldPanelKey: collapseFoldKey });
      }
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
      if (bodyText) {
        items.push({ id: "copy-body", icon: ICONS.copy, label: en ? "Copy text" : "复制正文", disabled: false, bodyText });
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
      if (item.id === "collapse-fold") {
        const key = item.foldPanelKey;
        const toggleBtn = key && Array.from(mainEl.querySelectorAll("button.td-chat-raw-toggle[data-reply-raw-key], button.td-chat-raw-toggle[data-verify-key]"))
          .find((el) => (el.dataset?.replyRawKey === key || el.dataset?.verifyKey === key) && el.getAttribute?.("aria-expanded") === "true");
        if (toggleBtn) {
          const bubble = toggleBtn.closest?.(".td-chat-bubble, .td-chat-row, .td-chat-item") || toggleBtn;
          const scroller = bubble.closest?.(".td-chat-scroll") || mainEl;
          const bRect = bubble.getBoundingClientRect?.();
          const sRect = scroller?.getBoundingClientRect?.();
          const scrolledPastTop = Boolean(bRect && sRect && bRect.top < sRect.top);
          const targetTop = scrolledPastTop ? Math.max(0, scroller.scrollTop + (bRect.top - sRect.top) - 12) : null;
          toggleBtn.click?.();
          if (targetTop !== null && typeof scroller.scrollTo === "function") {
            scroller.scrollTo({ top: targetTop, behavior: "smooth" });
          } else if (targetTop !== null) {
            scroller.scrollTop = targetTop;
          }
        }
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

    document.addEventListener("click", (e) => {
      if (!e.target.closest("#td-ctx-menu")) hideMenu();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") hideMenu();
    });
    window.addEventListener("blur", hideMenu);
    mainEl.addEventListener("scroll", hideMenu, { passive: true });
  }

  window.tdContextMenu = { bind, extractBubbleBody, findExpandedFoldTrigger };
})();
