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
      if (rawDur.endsWith("ms")) duration = parseFloat(rawDur) || DEFAULT_DURATION;
      else if (rawDur.endsWith("s")) duration = (parseFloat(rawDur) * 1000) || DEFAULT_DURATION;
      return { duration, easing: rawEase || DEFAULT_EASE, fill: "forwards" };
    } catch (_e) {
      return { duration: DEFAULT_DURATION, easing: DEFAULT_EASE, fill: "forwards" };
    }
  }
  const running = new WeakMap();
  const detailTargets = new WeakMap();
  const canAnimate = (element) => element?.animate && !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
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
      animate(next, measure(next, startH), measure(null, 0), () => {
        next.replaceChildren(...finalChildren);
        next.inert = false;
      });
      anchorOwnerPosition(scrollSnapshots, nextOwner, beforeTop);
      scheduleAnchor();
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
    const caret = summary.querySelector("[data-collapse-caret]");
    const angle = caret && getComputedStyle(caret).transform;
    running.get(body)?.cancel();
    detailTargets.set(details, expanded);
    details.toggleAttribute("data-collapse-closing", !expanded);
    details.open = true;
    body.inert = !expanded;
    rotate(caret, angle);
    animate(body, from, expanded ? measure(body) : measure(null), () => {
      details.open = expanded;
      delete details.dataset.collapseClosing;
      detailTargets.delete(details);
      body.inert = false;
    });
  });

  window.collapseAnim = { redraw, show, isOpen };
})();
