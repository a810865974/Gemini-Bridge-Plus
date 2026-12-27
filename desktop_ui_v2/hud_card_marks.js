"use strict";

window.GeminiBridgeHud = window.GeminiBridgeHud || {};

window.GeminiBridgeHud.createCardMarks = function createCardMarks({
  state,
  dispatch,
  toast,
  renderOpsGroups,
  pollLoop,
  onLocalMutation,
} = {}) {
  const NOTE_HOVER_DELAY_MS = 240;
  const EXCLUDED_HOVER_SELECTOR = [
    "button",
    "a",
    "input",
    "textarea",
    "select",
    "[title]",
    "[data-gb-tip]",
    ".tl-card-title",
    ".ops-step-row",
    ".tl-card-inline-actions",
  ].join(", ");

  const I18N = {
    "zh-CN": {
      ctxAddNote: "添加备注",
      ctxEditNote: "编辑备注",
      modalAddTitle: "添加备注",
      modalEditTitle: "编辑备注",
      placeholder: "输入任务备注（保存非空备注会自动收藏；留空保存或点击清空可清除备注）",
      save: "保存",
      cancel: "取消",
      clear: "清空",
      noteSaved: "已保存备注",
      noteCleared: "已清空备注",
      starFail: "更新收藏状态失败",
      noteFail: "保存备注失败",
    },
    en: {
      ctxAddNote: "Add Note",
      ctxEditNote: "Edit Note",
      modalAddTitle: "Add Note",
      modalEditTitle: "Edit Note",
      placeholder: "Write a note (non-empty notes auto-star the card; clear or leave blank to remove)",
      save: "Save",
      cancel: "Cancel",
      clear: "Clear",
      noteSaved: "Note saved",
      noteCleared: "Note cleared",
      starFail: "Failed to update star",
      noteFail: "Failed to save note",
    },
  };

  function msg(key) {
    const lang = state && state.lang === "en" ? "en" : "zh-CN";
    return (I18N[lang] && I18N[lang][key]) || I18N["zh-CN"][key] || key;
  }

  function getNoteMenuLabel(hasNote) {
    return msg(hasNote ? "ctxEditNote" : "ctxAddNote");
  }

  function canonicalCardKey(card) {
    if (!card || typeof card !== "object") return "";
    return String(card.orgKey || card.turnId || card.id || "").trim();
  }

  function cardMatchesKey(card, key) {
    const ck = String(key || "").trim();
    return Boolean(ck) && canonicalCardKey(card) === ck;
  }

  function findCard(key) {
    const groups = (state && Array.isArray(state.opsGroups)) ? state.opsGroups : [];
    return groups.find((g) => cardMatchesKey(g, key)) || null;
  }

  function applyMarkLocally(key, data) {
    const groups = (state && Array.isArray(state.opsGroups)) ? state.opsGroups : [];
    const nextStarred = Boolean(data && data.starred);
    const nextNote = String((data && data.note) || "");
    for (const g of groups) {
      if (cardMatchesKey(g, key)) {
        g.starred = nextStarred;
        g.note = nextNote;
      }
    }
    if (state) state.lastHudBatchVersion = "";
    if (typeof onLocalMutation === "function") onLocalMutation();
    if (typeof renderOpsGroups === "function") renderOpsGroups();
  }

  // -------------------------------------------------------------------------
  // Per-card write serialization & star toggle
  // -------------------------------------------------------------------------
  const inFlightStars = new Set();
  const keyWriteChains = new Map();

  function enqueueKeyWrite(key, taskFn) {
    const prev = keyWriteChains.get(key) || Promise.resolve();
    const next = prev.catch(() => {}).then(taskFn);
    const tracked = next.finally(() => {
      if (keyWriteChains.get(key) === tracked) keyWriteChains.delete(key);
    });
    keyWriteChains.set(key, tracked);
    return next;
  }

  async function toggleStar(cardKey) {
    const key = String(cardKey || "").trim();
    if (!key || inFlightStars.has(key) || typeof dispatch !== "function") return null;
    inFlightStars.add(key);
    try {
      return await enqueueKeyWrite(key, async () => {
        const existing = findCard(key);
        const nextStarred = !Boolean(existing && existing.starred);
        try {
          const res = await dispatch("hud.card.star", { key, starred: nextStarred });
          if (res && res.ok && res.data) {
            applyMarkLocally(key, res.data);
            return res.data;
          }
          if (typeof toast === "function") {
            toast((res && res.error && res.error.message) || msg("starFail"), true);
          }
          return null;
        } catch (err) {
          if (typeof toast === "function") {
            toast((err && err.message) || msg("starFail"), true);
          }
          return null;
        }
      });
    } finally {
      inFlightStars.delete(key);
    }
  }

  // -------------------------------------------------------------------------
  // Note edit modal (shared by corner badge click and right-click menu)
  // -------------------------------------------------------------------------
  let modalTarget = null;
  let modalSaving = false;
  let modalBound = false;
  let modalSessionSeq = 0;

  function modalEls() {
    return {
      backdrop: document.getElementById("hud-note-modal"),
      titleEl: document.getElementById("hud-note-title"),
      subEl: document.getElementById("hud-note-sub"),
      textarea: document.getElementById("hud-note-textarea"),
      clearBtn: document.getElementById("hud-note-clear"),
      cancelBtn: document.getElementById("hud-note-cancel"),
      saveBtn: document.getElementById("hud-note-save"),
    };
  }

  function isNoteModalOpen() {
    const { backdrop } = modalEls();
    return Boolean(backdrop && !backdrop.classList.contains("hidden"));
  }

  function closeNoteModal() {
    modalSessionSeq += 1;
    const { backdrop } = modalEls();
    if (backdrop) backdrop.classList.add("hidden");
    modalTarget = null;
    modalSaving = false;
  }

  function syncModalButtons() {
    const { textarea, clearBtn, saveBtn } = modalEls();
    if (!modalTarget) return;
    const hasDraft = Boolean(textarea && textarea.value.trim());
    const hasExisting = Boolean(modalTarget.initialNote);
    if (clearBtn) {
      clearBtn.disabled = modalSaving || (!hasDraft && !hasExisting);
      clearBtn.classList.toggle("hidden", !hasDraft && !hasExisting);
    }
    if (saveBtn) saveBtn.disabled = modalSaving;
  }

  async function saveNote(cardKey, rawNote) {
    const key = String(cardKey || "").trim();
    if (!key || typeof dispatch !== "function") return null;
    const clean = String(rawNote || "").replace(/\r\n/g, "\n").replace(/\r/g, "\n").trim();
    return enqueueKeyWrite(key, async () => {
      try {
        const res = await dispatch("hud.card.note", { key, note: clean });
        if (res && res.ok && res.data) {
          hideNotePreview();
          applyMarkLocally(key, res.data);
          if (typeof toast === "function") {
            toast(res.data.note ? msg("noteSaved") : msg("noteCleared"));
          }
          if (typeof pollLoop === "function") {
            Promise.resolve(pollLoop()).catch(() => {});
          }
          return res.data;
        }
        if (typeof toast === "function") {
          toast((res && res.error && res.error.message) || msg("noteFail"), true);
        }
        return null;
      } catch (err) {
        if (typeof toast === "function") {
          toast((err && err.message) || msg("noteFail"), true);
        }
        return null;
      }
    });
  }

  function bindModalEvents() {
    if (modalBound) return;
    const { backdrop, textarea, clearBtn, cancelBtn, saveBtn } = modalEls();
    if (!backdrop || !textarea || !cancelBtn || !saveBtn) return;
    modalBound = true;

    const commit = async (noteText) => {
      if (!modalTarget || modalSaving) return;
      const target = { ...modalTarget };
      const seq = modalSessionSeq;
      modalSaving = true;
      syncModalButtons();
      let saved = null;
      try {
        saved = await saveNote(target.key, noteText);
      } finally {
        if (seq === modalSessionSeq) {
          modalSaving = false;
          if (saved) {
            closeNoteModal();
          } else {
            syncModalButtons();
          }
        }
      }
    };

    cancelBtn.addEventListener("click", closeNoteModal);
    backdrop.addEventListener("click", (ev) => {
      if (ev.target === backdrop) closeNoteModal();
    });
    saveBtn.addEventListener("click", () => {
      commit(textarea.value).catch(() => {});
    });
    if (clearBtn) {
      clearBtn.addEventListener("click", () => {
        if (!modalTarget || modalSaving) return;
        textarea.value = "";
        if (modalTarget.initialNote) {
          commit("").catch(() => {});
        } else {
          syncModalButtons();
          textarea.focus();
        }
      });
    }
    textarea.addEventListener("input", syncModalButtons);
    textarea.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        ev.preventDefault();
        closeNoteModal();
      } else if ((ev.ctrlKey || ev.metaKey) && ev.key === "Enter") {
        ev.preventDefault();
        commit(textarea.value).catch(() => {});
      }
    });
  }

  function openNoteModal(target) {
    if (!target) return false;
    const key = String(target.key || "").trim();
    if (!key) return false;
    hideNotePreview();
    bindModalEvents();
    const { backdrop, titleEl, subEl, textarea, clearBtn, cancelBtn, saveBtn } = modalEls();
    if (!backdrop || !textarea) return false;
    const card = findCard(key);
    const existingNote = String(
      card && typeof card.note === "string"
        ? card.note
        : (target.note !== undefined ? target.note : "")
    ).trim();
    const cardTitle = String(target.title || (card && card.title) || "").trim();

    modalSessionSeq += 1;
    modalTarget = { key, cardId: String(target.cardId || ""), initialNote: existingNote };
    modalSaving = false;

    if (titleEl) titleEl.textContent = msg(existingNote ? "modalEditTitle" : "modalAddTitle");
    if (subEl) {
      subEl.textContent = cardTitle;
      subEl.classList.toggle("hidden", !cardTitle);
    }
    textarea.value = existingNote;
    textarea.placeholder = msg("placeholder");
    if (clearBtn) clearBtn.textContent = msg("clear");
    if (cancelBtn) cancelBtn.textContent = msg("cancel");
    if (saveBtn) saveBtn.textContent = msg("save");
    syncModalButtons();
    backdrop.classList.remove("hidden");
    setTimeout(() => {
      if (isNoteModalOpen()) {
        textarea.focus();
        const len = textarea.value.length;
        if (typeof textarea.setSelectionRange === "function") {
          textarea.setSelectionRange(len, len);
        }
      }
    }, 20);
    return true;
  }

  // -------------------------------------------------------------------------
  // 240ms hover note preview popover + corner badge darkening sync
  // -------------------------------------------------------------------------
  let noteTipEl = null;
  let activeCard = null;
  let hoverTimer = null;

  function ensureNoteTip() {
    if (noteTipEl && noteTipEl.isConnected) return noteTipEl;
    noteTipEl = document.createElement("div");
    noteTipEl.className = "gb-tooltip hud-note-tooltip";
    noteTipEl.setAttribute("role", "tooltip");
    document.body.appendChild(noteTipEl);
    return noteTipEl;
  }

  function resolveHoverCard(node) {
    const el = node && node.nodeType === 1 ? node : node && node.parentElement;
    if (!el || typeof el.closest !== "function") return null;
    const card = el.closest(".tl-card[data-card-note]");
    if (!card) return null;
    const note = String(card.getAttribute("data-card-note") || "").trim();
    if (!note) return null;
    if (el.closest(".tl-card-note-corner")) return card;
    if (el.closest(EXCLUDED_HOVER_SELECTOR)) return null;
    return card;
  }

  function clamp(val, lo, hi) {
    if (hi < lo) return lo;
    return Math.max(lo, Math.min(hi, val));
  }

  function rectsOverlap(left, top, width, height, target, margin = 4) {
    return !(
      left + width <= target.left - margin
      || left >= target.right + margin
      || top + height <= target.top - margin
      || top >= target.bottom + margin
    );
  }

  function positionNotePopover(tipEl, card) {
    const pad = 8;
    const gap = 8;
    const vw = window.innerWidth || document.documentElement.clientWidth || 360;
    const vh = window.innerHeight || document.documentElement.clientHeight || 600;
    const cardRect = card.getBoundingClientRect();
    const cornerEl = typeof card.querySelector === "function" ? card.querySelector(".tl-card-note-corner") : null;
    const cornerRect = cornerEl && typeof cornerEl.getBoundingClientRect === "function"
      ? cornerEl.getBoundingClientRect()
      : {
          left: cardRect.right - 18,
          top: cardRect.bottom - 18,
          right: cardRect.right,
          bottom: cardRect.bottom,
          width: 18,
          height: 18,
        };

    tipEl.style.maxHeight = "";
    const tipRect = tipEl.getBoundingClientRect();
    const tw = tipRect.width || 180;
    const th = tipRect.height || 36;

    const candidates = [
      // 1. Directly above the bottom-right corner badge
      {
        left: clamp(cornerRect.right - tw, pad, vw - tw - pad),
        top: cornerRect.top - th - gap,
        fits: (l, t) => t >= pad && !rectsOverlap(l, t, tw, th, cornerRect),
      },
      // 2. Above the card, aligned left
      {
        left: clamp(cardRect.left, pad, vw - tw - pad),
        top: cardRect.top - th - gap,
        fits: (l, t) => t >= pad && !rectsOverlap(l, t, tw, th, cornerRect),
      },
      // 3. To the left of the corner badge
      {
        left: cornerRect.left - tw - gap,
        top: clamp(cornerRect.bottom - th, pad, vh - th - pad),
        fits: (l, t) => l >= pad && !rectsOverlap(l, t, tw, th, cornerRect),
      },
      // 4. Below the card
      {
        left: clamp(cardRect.left, pad, vw - tw - pad),
        top: cardRect.bottom + gap,
        fits: (l, t) => t + th <= vh - pad && !rectsOverlap(l, t, tw, th, cornerRect),
      },
    ];

    for (const c of candidates) {
      if (c.fits(c.left, c.top)) {
        tipEl.style.left = `${Math.round(c.left)}px`;
        tipEl.style.top = `${Math.round(c.top)}px`;
        return { left: Math.round(c.left), top: Math.round(c.top), width: tw, height: th };
      }
    }

    // Fallback: pick whichever vertical side of cornerRect has more room and cap height
    const spaceAbove = cornerRect.top - pad - gap;
    const spaceBelow = vh - cornerRect.bottom - pad - gap;
    const left = clamp(cardRect.left, pad, vw - tw - pad);
    let top;
    let finalH = th;
    if (spaceAbove >= spaceBelow) {
      const maxH = Math.max(36, Math.floor(spaceAbove));
      tipEl.style.maxHeight = `${maxH}px`;
      finalH = Math.min(th, maxH);
      top = Math.max(pad, cornerRect.top - finalH - gap);
    } else {
      const maxH = Math.max(36, Math.floor(spaceBelow));
      tipEl.style.maxHeight = `${maxH}px`;
      finalH = Math.min(th, maxH);
      top = cornerRect.bottom + gap;
    }
    tipEl.style.left = `${Math.round(left)}px`;
    tipEl.style.top = `${Math.round(top)}px`;
    return { left: Math.round(left), top: Math.round(top), width: tw, height: finalH };
  }

  function hideNotePreview() {
    if (hoverTimer) {
      clearTimeout(hoverTimer);
      hoverTimer = null;
    }
    if (activeCard) {
      activeCard.classList.remove("is-note-preview");
      activeCard = null;
    }
    if (noteTipEl) {
      noteTipEl.classList.remove("visible");
    }
  }

  function scheduleNotePreview(card) {
    if (activeCard === card && (hoverTimer || (noteTipEl && noteTipEl.classList.contains("visible")))) {
      return;
    }
    hideNotePreview();
    activeCard = card;
    const note = String(card.getAttribute("data-card-note") || "").trim();
    if (!note) {
      activeCard = null;
      return;
    }
    hoverTimer = setTimeout(() => {
      hoverTimer = null;
      if (activeCard !== card || !card.isConnected) {
        hideNotePreview();
        return;
      }
      const latestNote = String(card.getAttribute("data-card-note") || "").trim();
      if (!latestNote) {
        hideNotePreview();
        return;
      }
      const el = ensureNoteTip();
      el.textContent = latestNote;
      el.style.left = "-9999px";
      el.style.top = "-9999px";
      el.classList.add("visible");
      card.classList.add("is-note-preview");
      positionNotePopover(el, card);
    }, NOTE_HOVER_DELAY_MS);
  }

  // -------------------------------------------------------------------------
  // Event delegation
  // -------------------------------------------------------------------------
  let eventsBound = false;

  function bindEvents() {
    if (eventsBound) return;
    eventsBound = true;
    bindModalEvents();

    const clickHost = document.getElementById("hud-ops-list") || document;
    clickHost.addEventListener("click", (ev) => {
      const target = ev.target;
      if (!target || typeof target.closest !== "function") return;

      const starBtn = target.closest("[data-card-star]");
      if (starBtn) {
        ev.stopPropagation();
        document.getElementById("hud-ctx-menu")?.classList.add("hidden");
        toggleStar(starBtn.getAttribute("data-card-star")).catch(() => {});
        return;
      }

      const cornerBtn = target.closest("[data-card-note-corner]");
      if (cornerBtn) {
        ev.stopPropagation();
        document.getElementById("hud-ctx-menu")?.classList.add("hidden");
        const cardEl = cornerBtn.closest("[data-ctx-card-key]");
        openNoteModal({
          key: cornerBtn.getAttribute("data-card-note-corner") || cardEl?.dataset?.ctxCardKey || "",
          cardId: cardEl?.dataset?.ctxCardId || "",
          title: cardEl?.dataset?.ctxCardTitle || "",
          note: cardEl?.getAttribute?.("data-card-note") || "",
        });
      }
    });

    document.addEventListener("mouseover", (ev) => {
      if (activeCard && !activeCard.isConnected) hideNotePreview();
      const card = resolveHoverCard(ev.target);
      if (!card) {
        hideNotePreview();
        return;
      }
      scheduleNotePreview(card);
    });

    document.addEventListener("mouseout", (ev) => {
      if (!activeCard) return;
      const rel = ev.relatedTarget;
      if (rel && activeCard.contains(rel)) {
        const nextCard = resolveHoverCard(rel);
        if (nextCard === activeCard) return;
      }
      hideNotePreview();
    });

    document.addEventListener("mousedown", hideNotePreview, true);
    document.addEventListener("scroll", hideNotePreview, true);
    document.addEventListener("keydown", hideNotePreview, true);
    document.addEventListener("contextmenu", hideNotePreview, true);
    window.addEventListener("blur", hideNotePreview);
  }

  return {
    NOTE_HOVER_DELAY_MS,
    bindEvents,
    toggleStar,
    openNoteModal,
    closeNoteModal,
    isNoteModalOpen,
    hideNotePreview,
    getNoteMenuLabel,
    positionNotePopover,
  };
};
