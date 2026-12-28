/* Shared rounded floating tooltip for Sidecar HUD, Archive Viewer, and Task Detail.
 * Replaces sharp-cornered native OS `title` tooltips with a theme-aware rounded popover. */
(() => {
  if (window.__gbRoundedTooltipInstalled) return;
  window.__gbRoundedTooltipInstalled = true;

  let tipEl = null;
  let activeTarget = null;
  let showTimer = null;
  let lastX = 0;
  let lastY = 0;

  function ensureEl() {
    if (tipEl && tipEl.isConnected) return tipEl;
    tipEl = document.createElement("div");
    tipEl.className = "gb-tooltip";
    tipEl.setAttribute("role", "tooltip");
    if (typeof tipEl.showPopover === "function") {
      tipEl.setAttribute("popover", "manual");
    }
    document.body.appendChild(tipEl);
    return tipEl;
  }

  function findTipTarget(node) {
    let cur = node && node.nodeType === 1 ? node : node && node.parentElement;
    while (cur && cur !== document.body && cur !== document.documentElement) {
      const rawTitle = cur.getAttribute("title");
      if (rawTitle && rawTitle.trim()) {
        cur.setAttribute("data-gb-tip", rawTitle);
        cur.removeAttribute("title");
        return cur;
      }
      const saved = cur.getAttribute("data-gb-tip");
      if (saved && saved.trim()) {
        return cur;
      }
      cur = cur.parentElement;
    }
    return null;
  }

  function positionTip(el, target, x, y) {
    const pad = 8;
    const gap = 10;
    const vw = window.innerWidth || document.documentElement.clientWidth || 360;
    const vh = window.innerHeight || document.documentElement.clientHeight || 600;
    const rect = el.getBoundingClientRect();
    const tw = rect.width || 180;
    const th = rect.height || 32;

    let left = x + 10;
    let top = y + gap + 6;

    // Prefer anchoring near target vertically if pointer is inside it
    if (target && target.getBoundingClientRect) {
      const tr = target.getBoundingClientRect();
      if (top + th > vh - pad) {
        top = tr.top - th - gap;
      }
      if (top < pad) {
        top = Math.min(vh - th - pad, tr.bottom + gap);
      }
    } else if (top + th > vh - pad) {
      top = y - th - gap;
    }

    if (left + tw > vw - pad) {
      left = vw - tw - pad;
    }
    if (left < pad) left = pad;
    if (top < pad) top = pad;

    el.style.left = `${Math.round(left)}px`;
    el.style.top = `${Math.round(top)}px`;
  }

  function hideTip() {
    if (showTimer) {
      clearTimeout(showTimer);
      showTimer = null;
    }
    activeTarget = null;
    if (tipEl) {
      const wasOpen = tipEl.classList.contains("visible");
      tipEl.classList.remove("visible");
      if (typeof tipEl.hidePopover === "function") {
        try {
          let open = wasOpen;
          if (!open) {
            try { open = Boolean(tipEl.matches?.(":popover-open")); } catch {}
          }
          if (open) tipEl.hidePopover();
        } catch {}
      }
    }
  }

  function scheduleShow(target, x, y) {
    if (showTimer) clearTimeout(showTimer);
    activeTarget = target;
    lastX = x;
    lastY = y;
    const text = (target.getAttribute("data-gb-tip") || "").trim();
    const kind = target.getAttribute("data-gb-tip-kind");
    if (!text) {
      hideTip();
      return;
    }
    showTimer = setTimeout(() => {
      if (activeTarget !== target || !target.isConnected) return;
      const el = ensureEl();
      const render = kind && window.__gbTooltipRenderers?.get(kind);
      const html = render && render(target);
      const rich = typeof html === "string" && !!html.trim();
      el.classList.toggle("is-rich", rich);
      if (rich) el.innerHTML = html;
      else el.textContent = text;
      el.style.left = "-9999px";
      el.style.top = "-9999px";
      if (typeof el.showPopover === "function") {
        try {
          if (typeof el.hidePopover === "function") {
            let open = false;
            try { open = Boolean(el.matches?.(":popover-open")); } catch {}
            if (open) el.hidePopover();
          }
          el.showPopover();
        } catch {}
      }
      el.classList.add("visible");
      positionTip(el, target, lastX, lastY);
    }, 240);
  }

  document.addEventListener("mouseover", (ev) => {
    const target = findTipTarget(ev.target);
    if (!target) {
      hideTip();
      return;
    }
    if (target === activeTarget) return;
    scheduleShow(target, ev.clientX, ev.clientY);
  });

  document.addEventListener("mousemove", (ev) => {
    lastX = ev.clientX;
    lastY = ev.clientY;
    if (activeTarget && tipEl && tipEl.classList.contains("visible")) {
      positionTip(tipEl, activeTarget, lastX, lastY);
    }
  });

  document.addEventListener("mouseout", (ev) => {
    if (!activeTarget) return;
    const rel = ev.relatedTarget;
    if (rel && activeTarget.contains(rel)) return;
    hideTip();
  });

  document.addEventListener("click", (ev) => {
    const cell = ev.target && ev.target.closest ? ev.target.closest(".sbs-line-text.sbs-long") : null;
    if (!cell) return;
    if (window.getSelection && String(window.getSelection()).trim()) return;
    cell.classList.toggle("is-expanded");
    hideTip();
  });

  document.addEventListener("mousedown", hideTip, true);
  document.addEventListener("scroll", hideTip, true);
  document.addEventListener("keydown", hideTip, true);
  window.addEventListener("blur", hideTip);
})();
