/* Shared disclosure transitions. Rendering and polling never start animations. */
(() => {
  "use strict";

  const DEFAULT_DURATION = 320;
  const DEFAULT_EASE = "cubic-bezier(0.22, 1, 0.36, 1)";
  function getTiming() {
    try {
      const cs = getComputedStyle(document.documentElement);
      const rawDur = cs.getPropertyValue("--anim-drawer").trim();
      const rawEase = cs.getPropertyValue("--anim-ease").trim();
      let duration = DEFAULT_DURATION;
      if (rawDur.endsWith("ms")) {
        const parsed = parseFloat(rawDur);
        if (Number.isFinite(parsed) && parsed >= 0) duration = parsed;
      } else if (rawDur.endsWith("s")) {
        const parsed = parseFloat(rawDur) * 1000;
        if (Number.isFinite(parsed) && parsed >= 0) duration = parsed;
      }
      return { duration, easing: rawEase || DEFAULT_EASE, fill: "forwards" };
    } catch (_e) {
      return { duration: DEFAULT_DURATION, easing: DEFAULT_EASE, fill: "forwards" };
    }
  }
  const running = new WeakMap();
  const detailTargets = new WeakMap();
  const activeScrollSync = new WeakMap();
  const canAnimate = (element) => element?.animate && !window.matchMedia("(prefers-reduced-motion: reduce)").matches && getTiming().duration > 0;

  function easeOutCubicBezier(x) {
    // Matches cubic-bezier(0.22, 1, 0.36, 1)
    if (x <= 0) return 0;
    if (x >= 1) return 1;
    let t = x;
    for (let i = 0; i < 6; i += 1) {
      const inv = 1 - t;
      const cx = 3 * inv * inv * t * 0.22 + 3 * inv * t * t * 0.36 + t * t * t;
      const dx = 3 * inv * inv * 0.22 + 6 * inv * t * (0.36 - 0.22) + 3 * t * t * (1 - 0.36);
      if (Math.abs(dx) < 1e-6) break;
      t = Math.max(0, Math.min(1, t - (cx - x) / dx));
    }
    const inv = 1 - t;
    return 3 * inv * inv * t * 1 + 3 * inv * t * t * 1 + t * t * t;
  }

  function findScrolledContainer(node) {
    let el = node?.parentElement || null;
    while (el) {
      if (isScrollableContainer(el) && (el.scrollTop || 0) > 0.5) return el;
      el = el.parentElement;
    }
    const root = typeof document !== "undefined" ? document.scrollingElement : null;
    return root && (root.scrollTop || 0) > 0.5 ? root : null;
  }

  function cancelCollapseScroll(ownerEl) {
    let el = ownerEl?.parentElement || null;
    while (el) {
      activeScrollSync.get(el)?.stop?.(true);
      el = el.parentElement;
    }
    const root = typeof document !== "undefined" ? document.scrollingElement : null;
    if (root) activeScrollSync.get(root)?.stop?.(true);
  }

  function syncCollapseScroll(ownerEl, shrinkPx) {
    if (!ownerEl || !(shrinkPx > 0.5) || !canAnimate(ownerEl)) return null;
    const scroller = findScrolledContainer(ownerEl);
    if (!scroller || typeof requestAnimationFrame !== "function") return null;
    activeScrollSync.get(scroller)?.stop?.(true);
    const startTop = Number(scroller.scrollTop) || 0;
    const maxScroll = Math.max(0, (scroller.scrollHeight || 0) - (scroller.clientHeight || 0));
    const targetTop = Math.max(0, maxScroll - shrinkPx);
    if (startTop <= targetTop + 0.5) return null;

    const extraPad = Math.max(0, shrinkPx - maxScroll);
    const origPadBottom = scroller.style.paddingBottom;
    if (extraPad > 0.5) {
      const basePad = parseFloat(getComputedStyle(scroller).paddingBottom || "0") || 0;
      scroller.style.paddingBottom = `${basePad + extraPad}px`;
    }
    const { duration } = getTiming();
    let startMs = null;
    let lastWrittenTop = startTop;
    let rafId = 0;
    let stopped = false;
    const events = ["wheel", "touchstart", "pointerdown"];
    const onUserInput = () => stop(true);
    for (const ev of events) {
      try { scroller.addEventListener(ev, onUserInput, { passive: true, once: true }); } catch (_e) {}
    }
    const stop = (aborted = false) => {
      if (stopped) return;
      stopped = true;
      if (rafId) { cancelAnimationFrame(rafId); rafId = 0; }
      for (const ev of events) {
        try { scroller.removeEventListener(ev, onUserInput); } catch (_e) {}
      }
      if (!aborted) scroller.scrollTop = targetTop;
      if (extraPad > 0.5) scroller.style.paddingBottom = origPadBottom;
      if (activeScrollSync.get(scroller) === handle) activeScrollSync.delete(scroller);
    };
    const tick = (now) => {
      if (stopped) return;
      const curTop = Number(scroller.scrollTop) || 0;
      if (Math.abs(curTop - lastWrittenTop) > 2) { stop(true); return; }
      const ts = typeof now === "number" && Number.isFinite(now) ? now : Date.now();
      if (startMs === null) startMs = ts;
      const elapsed = Math.max(0, ts - startMs);
      const raw = duration > 0 ? Math.min(1, elapsed / duration) : 1;
      const eased = easeOutCubicBezier(raw);
      const nextTop = startTop + (targetTop - startTop) * eased;
      scroller.scrollTop = nextTop;
      lastWrittenTop = Number(scroller.scrollTop) || 0;
      if (raw >= 1) { stop(false); return; }
      rafId = requestAnimationFrame(tick);
    };
    const handle = { stop };
    activeScrollSync.set(scroller, handle);
    rafId = requestAnimationFrame(tick);
    return handle;
  }
  function measure(element, heightOverride = null, opacityOverride = null) {
    const style = element && getComputedStyle(element);
    const height = heightOverride !== null ? heightOverride : (element?.getBoundingClientRect().height || 0);
    const opacity = opacityOverride !== null ? opacityOverride : (height > 0 ? 1 : 0);
    return {
      height: `${height}px`,
      opacity,
      paddingTop: style?.paddingTop || "0px",
      paddingBottom: style?.paddingBottom || "0px",
      borderTopWidth: style?.borderTopWidth || "0px",
      borderBottomWidth: style?.borderBottomWidth || "0px",
      boxSizing: "border-box",
      overflow: "hidden",
    };
  }

  function animate(element, from, to, done) {
    running.get(element)?.cancel();
    const animation = element.animate([from, to], getTiming());
    running.set(element, animation);
    animation.onfinish = () => {
      running.delete(element);
      done?.();
      animation.cancel();
    };
  }

  function rotate(caret, from) {
    if (!caret || !from) return;
    running.get(caret)?.cancel();
    const to = getComputedStyle(caret).transform;
    if (from !== to) {
      const t = getTiming();
      const animation = caret.animate([{ transform: from }, { transform: to }], {
        duration: t.duration,
        easing: t.easing,
      });
      running.set(caret, animation);
      animation.onfinish = () => running.delete(caret);
    }
  }

  function isScrollableContainer(el) {
    if (!el) return false;
    const root = typeof document !== "undefined" ? document.scrollingElement : null;
    if (el === root) return true;
    try {
      const style = typeof getComputedStyle === "function" ? getComputedStyle(el) : null;
      if (style) {
        return /(auto|scroll|overlay)/.test(style.overflowY || "") || /(auto|scroll|overlay)/.test(style.overflowX || "");
      }
    } catch (_e) {}
    return (el.scrollTop || 0) > 0 || (el.scrollLeft || 0) > 0;
  }

  function captureScrollAncestors(node) {
    const snapshots = [];
    const seen = new Set();
    let el = node?.parentElement || null;
    while (el) {
      if (
        !seen.has(el)
        && isScrollableContainer(el)
        && ((el.scrollTop || 0) > 0 || (el.scrollLeft || 0) > 0 || (el.scrollHeight || 0) > (el.clientHeight || 0))
      ) {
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

  function restoreScrollAncestors(snapshots) {
    for (const snap of snapshots) {
      try {
        if (snap.el.scrollTop !== snap.top) snap.el.scrollTop = snap.top;
        if (snap.el.scrollLeft !== snap.left) snap.el.scrollLeft = snap.left;
      } catch (_e) {}
    }
  }

  function anchorOwnerPosition(snapshots, nextOwner, beforeTop, { restoreSnapshots = true } = {}) {
    if (restoreSnapshots) restoreScrollAncestors(snapshots);
    if (!nextOwner || typeof beforeTop !== "number" || !Number.isFinite(beforeTop) || !snapshots.length) return;
    try {
      const afterTop = nextOwner.getBoundingClientRect().top;
      const delta = afterTop - beforeTop;
      if (Math.abs(delta) > 0.5) {
        const primary = snapshots[0].el;
        primary.scrollTop = Math.max(0, (primary.scrollTop || 0) + delta);
      }
    } catch (_e) {}
  }

  // Keep exiting children in the replacement slot only until this click's animation ends.
  // A polling render may replace the slot sooner. It never replays the effect.
  function redraw(findOwner, update, expanded) {
    const find = () => findOwner()?.querySelector(":scope > [data-collapse-body]");
    const findCaret = () => findOwner()?.querySelector("[data-collapse-caret]");
    const oldOwner = findOwner();
    const old = find();
    const scrollSnapshots = captureScrollAncestors(oldOwner);
    const beforeTop = oldOwner ? oldOwner.getBoundingClientRect().top : null;
    const scheduleAnchor = () => {
      if (typeof requestAnimationFrame !== "function" || !scrollSnapshots.length) return;
      const primary = scrollSnapshots[0].el;
      let userInteracted = false;
      const onUserInput = () => { userInteracted = true; };
      const events = ["wheel", "touchstart", "pointerdown"];
      for (const ev of events) {
        try { primary.addEventListener(ev, onUserInput, { passive: true, once: true }); } catch (_e) {}
      }
      requestAnimationFrame(() => {
        for (const ev of events) {
          try { primary.removeEventListener(ev, onUserInput); } catch (_e) {}
        }
        if (!userInteracted) {
          anchorOwnerPosition(scrollSnapshots, findOwner(), beforeTop, { restoreSnapshots: false });
        }
      });
    };
    if (!canAnimate(old)) {
      update();
      anchorOwnerPosition(scrollSnapshots, findOwner(), beforeTop);
      scheduleAnchor();
      return;
    }
    const oldOwnerH = oldOwner?.getBoundingClientRect().height || 0;
    const oldSlotH = old.getBoundingClientRect().height || 0;
    const oldCaret = findCaret();
    const angle = oldCaret && getComputedStyle(oldCaret).transform;
    update();
    const nextOwner = findOwner();
    const next = find();
    if (!next || next === old) {
      anchorOwnerPosition(scrollSnapshots, nextOwner, beforeTop);
      scheduleAnchor();
      return;
    }
    rotate(findCaret(), angle);
    const newOwnerH = nextOwner?.getBoundingClientRect().height || 0;
    if (expanded) {
      cancelCollapseScroll(nextOwner);
      const targetH = next.getBoundingClientRect().height || 0;
      const startH = Math.max(0, Math.min(targetH, targetH - (newOwnerH - oldOwnerH)));
      animate(next, measure(next, startH), measure(next, targetH));
      anchorOwnerPosition(scrollSnapshots, nextOwner, beforeTop);
      scheduleAnchor();
    } else if (oldSlotH > 0) {
      const finalChildren = [...next.childNodes];
      next.replaceChildren(...old.childNodes);
      next.inert = true;
      anchorOwnerPosition(scrollSnapshots, nextOwner, beforeTop);
      const withOldOwnerH = nextOwner?.getBoundingClientRect().height || 0;
      const startH = Math.max(0, Math.min(oldSlotH, oldSlotH - (withOldOwnerH - oldOwnerH)));
      const scrollSync = syncCollapseScroll(nextOwner, startH);
      animate(next, measure(next, startH), measure(null, 0), () => {
        scrollSync?.stop(false);
        next.replaceChildren(...finalChildren);
        next.inert = false;
      });
      if (!scrollSync) {
        anchorOwnerPosition(scrollSnapshots, nextOwner, beforeTop);
        scheduleAnchor();
      }
    } else {
      anchorOwnerPosition(scrollSnapshots, nextOwner, beforeTop);
      scheduleAnchor();
    }
  }

  function show(element, expanded, hiddenClass, interactive) {
    const hidden = element.classList.contains(hiddenClass);
    if (!interactive || !canAnimate(element)) {
      running.get(element)?.cancel();
      running.delete(element);
      element.inert = false;
      element.classList.toggle(hiddenClass, !expanded);
      return;
    }
    const from = hidden ? measure(null) : measure(element);
    running.get(element)?.cancel();
    element.inert = !expanded;
    if (expanded) element.classList.remove(hiddenClass);
    animate(element, from, expanded ? measure(element) : measure(null), () => {
      element.classList.toggle(hiddenClass, !expanded);
      element.inert = false;
    });
  }

  const isOpen = (details) => detailTargets.get(details) ?? details.open;

  document.addEventListener("click", (event) => {
    const summary = event.target.closest?.("summary");
    const details = summary?.parentElement;
    if (event.defaultPrevented || !details?.matches("details") || details.querySelector("summary") !== summary) return;
    const control = event.target.closest("a,button,input,select,textarea,label");
    if (control && summary.contains(control)) return;

    const expanded = !isOpen(details);
    let body = summary.nextElementSibling;
    if (!canAnimate(details)) {
      if (detailTargets.has(details)) {
        event.preventDefault();
        running.get(body)?.cancel();
        detailTargets.delete(details);
        delete details.dataset.collapseClosing;
        body.inert = false;
        details.open = expanded;
      }
      return;
    }

    event.preventDefault();
    if (!body?.hasAttribute("data-disclosure-body")) {
      body = document.createElement("div");
      body.dataset.disclosureBody = "";
      body.style.display = "flow-root";
      while (summary.nextSibling) body.append(summary.nextSibling);
      details.append(body);
    }

    const from = details.open ? measure(body) : measure(null);
    const shrinkPx = !expanded && details.open ? (body.getBoundingClientRect().height || 0) : 0;
    const caret = summary.querySelector("[data-collapse-caret]");
    const angle = caret && getComputedStyle(caret).transform;
    running.get(body)?.cancel();
    detailTargets.set(details, expanded);
    details.toggleAttribute("data-collapse-closing", !expanded);
    details.open = true;
    body.inert = !expanded;
    rotate(caret, angle);
    const scrollSync = shrinkPx > 0 ? syncCollapseScroll(details, shrinkPx) : (cancelCollapseScroll(details), null);
    animate(body, from, expanded ? measure(body) : measure(null), () => {
      scrollSync?.stop(false);
      details.open = expanded;
      delete details.dataset.collapseClosing;
      detailTargets.delete(details);
      body.inert = false;
    });
  });

  window.collapseAnim = { redraw, show, isOpen, syncCollapseScroll, cancelCollapseScroll };
})();
