/* Shared disclosure transitions. Rendering and polling never start animations. */
(() => {
  "use strict";

  const timing = { duration: 200, easing: "cubic-bezier(0.22, 1, 0.36, 1)", fill: "forwards" };
  const running = new WeakMap();
  const detailTargets = new WeakMap();
  const canAnimate = (element) => element?.animate && !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  function measure(element, heightOverride = null) {
    const style = element && getComputedStyle(element);
    const height = heightOverride !== null ? heightOverride : (element?.getBoundingClientRect().height || 0);
    return {
      height: `${height}px`,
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
    const animation = element.animate([from, to], timing);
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
      const animation = caret.animate([{ transform: from }, { transform: to }], {
        duration: timing.duration,
        easing: timing.easing,
      });
      running.set(caret, animation);
      animation.onfinish = () => running.delete(caret);
    }
  }

  // Keep exiting children in the replacement slot only until this click's animation ends.
  // A polling render may replace the slot sooner. It never replays the effect.
  function redraw(findOwner, update, expanded) {
    const find = () => findOwner()?.querySelector(":scope > [data-collapse-body]");
    const findCaret = () => findOwner()?.querySelector("[data-collapse-caret]");
    const oldOwner = findOwner();
    const old = find();
    if (!canAnimate(old)) {
      update();
      return;
    }
    const oldOwnerH = oldOwner?.getBoundingClientRect().height || 0;
    const oldSlotH = old.getBoundingClientRect().height || 0;
    const oldCaret = findCaret();
    const angle = oldCaret && getComputedStyle(oldCaret).transform;
    update();
    const nextOwner = findOwner();
    const next = find();
    if (!next || next === old) return;
    rotate(findCaret(), angle);
    const newOwnerH = nextOwner?.getBoundingClientRect().height || 0;
    if (expanded) {
      const targetH = next.getBoundingClientRect().height || 0;
      const startH = Math.max(0, Math.min(targetH, targetH - (newOwnerH - oldOwnerH)));
      animate(next, measure(next, startH), measure(next, targetH));
    } else if (oldSlotH > 0) {
      const finalChildren = [...next.childNodes];
      next.replaceChildren(...old.childNodes);
      next.inert = true;
      const withOldOwnerH = nextOwner?.getBoundingClientRect().height || 0;
      const startH = Math.max(0, Math.min(oldSlotH, oldSlotH - (withOldOwnerH - oldOwnerH)));
      animate(next, measure(next, startH), measure(null, 0), () => {
        next.replaceChildren(...finalChildren);
        next.inert = false;
      });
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
