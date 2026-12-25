(() => {
  "use strict";

  const activeEnters = new Map();
  const activeHeightAnims = new WeakMap();
  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    window.addEventListener("pagehide", () => activeEnters.clear());
  }
  const pruneExpiredEnters = (now) => {
    for (const [k, rec] of activeEnters.entries()) {
      if ((now - rec.startMs) >= rec.duration + 120) activeEnters.delete(k);
    }
  };
  const registerEnter = (node, key, now, duration, cls) => {
    if (!key || !(duration > 0)) return;
    pruneExpiredEnters(now);
    const rec = { startMs: now, duration, cls };
    activeEnters.set(key, rec);
    node?.addEventListener?.("animationend", () => { if (activeEnters.get(key) === rec) activeEnters.delete(key); }, { once: true });
    window.setTimeout?.(() => { if (activeEnters.get(key) === rec) activeEnters.delete(key); }, duration + 120);
  };
  const nowMs = () => (typeof performance !== "undefined" && typeof performance.now === "function" ? performance.now() : Date.now());
  const reducedMotion = () => Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches);
  const getKey = (el) => el?.dataset?.nodeKey || el?.dataset?.turnKey || el?.getAttribute?.("data-node-key") || el?.getAttribute?.("data-turn-key") || "";

  function readParams(el, varName = "--anim-drawer", fallbackMs = 320) {
    const cs = el && window.getComputedStyle?.(el);
    const raw = cs?.getPropertyValue?.(varName)?.trim() || "";
    const dur = raw.endsWith("ms") ? parseFloat(raw) : raw.endsWith("s") ? parseFloat(raw) * 1000 : fallbackMs;
    const easing = cs?.getPropertyValue?.("--anim-ease")?.trim() || "cubic-bezier(0.22, 1, 0.36, 1)";
    return { duration: Number.isFinite(dur) && dur >= 0 ? dur : fallbackMs, easing };
  }

  function playClass(el, cls, delayMs = 0) {
    if (!el?.classList || reducedMotion()) return;
    if (delayMs !== 0 && el.style) el.style.animationDelay = `${delayMs}ms`;
    el.classList.add(cls);
    el.addEventListener?.("animationend", () => {
      el.classList.remove(cls);
      if (el.style) el.style.animationDelay = "";
    }, { once: true });
  }

  function animateHeight(el, fromH, toH, { duration, easing }) {
    if (!el || !(duration > 0) || !(fromH > 0) || !(toH > 0) || Math.abs(fromH - toH) <= 2 || typeof el.animate !== "function") return;
    const prevAnim = activeHeightAnims.get(el);
    if (prevAnim) {
      activeHeightAnims.delete(el);
      try { prevAnim.cancel?.(); } catch {}
    }
    el.style.overflow = "hidden";
    const anim = el.animate([{ height: `${fromH}px` }, { height: `${toH}px` }], { duration, easing });
    if (!anim) { el.style.overflow = ""; return; }
    activeHeightAnims.set(el, anim);
    const cleanup = () => {
      if (activeHeightAnims.get(el) !== anim) return;
      activeHeightAnims.delete(el);
      if (el.isConnected !== false) el.style.overflow = "";
    };
    anim.onfinish = anim.oncancel = cleanup;
  }

  function collectReplacedUpdates(prevNode, nextNode, ctx) {
    if (!prevNode || !nextNode || !ctx || reducedMotion()) return;
    const key = getKey(nextNode);
    const now = nowMs();
    if (key && activeEnters.has(key)) {
      const rec = activeEnters.get(key);
      const elapsed = now - rec.startMs;
      if (elapsed >= 0 && elapsed < rec.duration - 16) {
        ctx.resumed.push({ node: nextNode, cls: rec.cls, elapsed });
      } else {
        activeEnters.delete(key);
      }
    }
    if (nextNode.classList?.contains?.("td-step-group")) {
      const pList = prevNode.querySelector?.(":scope > .td-ops-list") || prevNode.querySelector?.(".td-ops-list");
      const nList = nextNode.querySelector?.(":scope > .td-ops-list") || nextNode.querySelector?.(".td-ops-list");
      if (pList && nList) {
        const prevCount = pList.children?.length || 0;
        const nextCount = nList.children?.length || 0;
        if (nextCount > prevCount) {
          const newChildren = Array.from(nList.children || []).slice(prevCount);
          const wasOpen = Boolean(prevNode.open);
          const prevH = wasOpen ? (prevNode.getBoundingClientRect?.()?.height || 0) : 0;
          ctx.grownGroups.push({ node: nextNode, prevH, wasOpen, newChildren });
        }
      }
      return;
    }
    if (!nextNode.classList?.contains?.("td-chat-turn")) return;
    for (const target of ["take", "reply"]) {
      if (!prevNode.querySelector?.(`[data-ctx-target="${target}"]`)) {
        const msg = nextNode.querySelector?.(`[data-ctx-target="${target}"]`)?.closest?.(".td-chat-message");
        if (msg) ctx.inserted.push(msg);
      }
    }
    const prevPanels = Array.from(prevNode.querySelectorAll?.(".td-chat-fold-panel[data-fold-panel-key]") || []);
    for (const np of nextNode.querySelectorAll?.(".td-chat-fold-panel[data-fold-panel-key]") || []) {
      const fk = np.dataset?.foldPanelKey;
      const pp = fk ? prevPanels.find((el) => el.dataset?.foldPanelKey === fk) : null;
      const pList = pp && !pp.hidden ? pp.querySelector?.(".td-bubble-step-list") : null;
      const nList = pList ? np.querySelector?.(".td-bubble-step-list") : null;
      if (!pList || !nList) continue;
      const pByKey = new Map();
      const pStepH = new Map();
      for (const c of Array.from(pList.children || [])) {
        const ck = getKey(c);
        if (!ck) continue;
        pByKey.set(ck, c);
        if (ck.startsWith("step:")) {
          const h = c.getBoundingClientRect?.()?.height || 0;
          if (h > 0) pStepH.set(ck.slice(5), h);
        }
      }
      for (const c of Array.from(nList.children || [])) {
        const ck = getKey(c);
        if (!ck) continue;
        const prevChild = pByKey.get(ck);
        if (prevChild) {
          collectReplacedUpdates(prevChild, c, ctx);
        } else if (ck.startsWith("group:") && pStepH.has(ck.slice(6))) {
          ctx.merged.set(c, pStepH.get(ck.slice(6)));
        } else {
          ctx.inserted.push(c);
        }
      }
    }
  }

  function applyPostRender(mainEl, { sameCard, patched, prevOpsRect, prevWasEmpty = false, ctx }) {
    if (!sameCard) {
      activeEnters.clear();
      if (!reducedMotion() && mainEl.firstElementChild) playClass(mainEl.firstElementChild, "td-view-enter", 0);
      return;
    }
    if (reducedMotion()) return;
    const now = nowMs();
    pruneExpiredEnters(now);
    const nextRoot = mainEl.firstElementChild;
    const enterParams = readParams(mainEl, "--anim-enter", 320);
    const staggerMs = readParams(mainEl, "--anim-stagger", 70).duration;
    if (!patched && prevWasEmpty && nextRoot) {
      if (nextRoot.classList?.contains?.("td-ops-list")) {
        for (const card of Array.from(nextRoot.children || [])) {
          registerEnter(card, getKey(card), now, enterParams.duration, "td-card-enter");
          playClass(card, "td-card-enter", 0);
        }
        return;
      }
      if (nextRoot.classList?.contains?.("td-unified-stream")) {
        let mIdx = 0;
        for (const msg of nextRoot.querySelectorAll?.(".td-chat-message") || []) {
          playClass(msg, "td-bubble-enter", staggerMs > 0 ? Math.min(staggerMs * 3, (mIdx++) * staggerMs) : 0);
        }
        return;
      }
    }
    const nextStream = !patched && prevOpsRect?.width > 0 && prevOpsRect?.height > 0
      && nextRoot?.classList?.contains?.("td-unified-stream")
      ? nextRoot
      : null;
    if (nextStream) {
      const { duration: morphDur, easing: morphEase } = readParams(mainEl, "--anim-morph", 420);
      const hb = nextStream.querySelector?.(".td-chat-host-ops-bubble");
      const ht = hb?.closest?.(".td-chat-turn");
      if (morphDur > 0 && hb && typeof hb.getBoundingClientRect === "function" && typeof hb.animate === "function") {
        const nr = hb.getBoundingClientRect();
        const pw = Math.max(nr.width, Math.min(prevOpsRect.width, 960));
        const sh = Math.max(nr.height, Math.min(prevOpsRect.height, 360));
        if (nr.width > 0 && nr.height > 0 && (Math.abs(pw - nr.width) > 4 || Math.abs(sh - nr.height) > 4)) {
          const dx = prevOpsRect.right - nr.right;
          const dy = prevOpsRect.top - nr.top;
          const r = typeof getComputedStyle === "function" ? (getComputedStyle(hb).borderRadius || "14px") : "14px";
          hb.style.overflow = "hidden";
          hb.style.boxSizing = "border-box";
          const a = hb.animate([
            { transform: `translate(${dx}px, ${dy}px)`, width: `${pw}px`, maxWidth: `${pw}px`, height: `${sh}px`, borderRadius: "10px", opacity: 0.88 },
            { transform: "translate(0px, 0px)", width: `${nr.width}px`, maxWidth: `${nr.width}px`, height: `${nr.height}px`, borderRadius: r, opacity: 1 },
          ], { duration: morphDur, easing: morphEase });
          if (a) a.onfinish = a.oncancel = () => { if (hb.isConnected !== false) { hb.style.overflow = ""; hb.style.boxSizing = ""; } };
        }
        ht?.querySelector?.(".td-chat-avatar")?.animate?.(
          [{ opacity: 0 }, { opacity: 1 }],
          { duration: Math.round(morphDur * 0.57), delay: Math.round(morphDur * 0.33), fill: "both", easing: morphEase },
        );
      }
      let mIdx = 0;
      for (const turn of nextStream.querySelectorAll?.(".td-chat-turn") || []) {
        if (turn === ht) continue;
        for (const msg of turn.querySelectorAll?.(".td-chat-message") || []) {
          const delay = staggerMs > 0 ? Math.min(staggerMs * 4, Math.round(morphDur * 0.19) + (mIdx++) * staggerMs) : 0;
          playClass(msg, "td-bubble-enter", delay);
        }
      }
      return;
    }
    if (!patched || !ctx) return;
    const drawerParams = readParams(mainEl, "--anim-drawer", 320);
    for (const { node, cls, elapsed } of ctx.resumed) {
      playClass(node, cls, -Math.round(elapsed));
    }
    for (const [node, prevH] of ctx.merged.entries()) {
      if (drawerParams.duration > 0) animateHeight(node, prevH, node.getBoundingClientRect?.()?.height || 0, drawerParams);
      playClass(node.querySelector?.(".td-fold-description"), "td-summary-enter", 0);
    }
    for (const { node, prevH, wasOpen, newChildren } of ctx.grownGroups) {
      if (wasOpen) {
        if (!node.open) node.open = true;
        if (drawerParams.duration > 0) animateHeight(node, prevH, node.getBoundingClientRect?.()?.height || 0, drawerParams);
        for (const child of newChildren) playClass(child, "td-card-enter", 0);
      }
      playClass(node.querySelector?.(".td-fold-description"), "td-summary-enter", 0);
    }
    let bIdx = 0;
    for (const node of ctx.inserted) {
      if (node.classList?.contains?.("td-chat-turn")) {
        for (const msg of node.querySelectorAll?.(".td-chat-message") || []) {
          playClass(msg, "td-bubble-enter", staggerMs > 0 ? Math.min(staggerMs * 3, (bIdx++) * staggerMs) : 0);
        }
      } else if (node.classList?.contains?.("td-chat-message")) {
        playClass(node, "td-bubble-enter", staggerMs > 0 ? Math.min(staggerMs * 3, (bIdx++) * staggerMs) : 0);
      } else if (node.classList?.contains?.("td-ops-step") || node.classList?.contains?.("td-step-group") || node.classList?.contains?.("td-section-card")) {
        registerEnter(node, getKey(node), now, enterParams.duration, "td-card-enter");
        playClass(node, "td-card-enter", 0);
      }
    }
  }

  window.opsChatAnim = { collectReplacedUpdates, applyPostRender, playClass };
})();
