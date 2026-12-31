(() => {
  "use strict";

  function api() {
    return typeof window !== "undefined" && window.pywebview && window.pywebview.api
      ? window.pywebview.api
      : null;
  }

  async function dispatch(op, payload = {}, unavailableMessage = "Desktop bridge unavailable") {
    const bridge = api();
    if (!bridge) return { ok: false, error: { message: unavailableMessage } };
    try {
      return await bridge.dispatch({ v: 1, op, ...payload });
    } catch (err) {
      return { ok: false, error: { message: String(err) } };
    }
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function toast(msg, isErr = false, durationMs = 3200) {
    const wrap = document.getElementById("toast-wrap");
    if (!wrap) return;
    const el = document.createElement("div");
    el.className = "toast" + (isErr ? " err" : "");
    el.textContent = msg;
    wrap.appendChild(el);
    setTimeout(() => el.remove(), durationMs);
  }

  function fmtTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function fmtFullTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }

  function fmtShortTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function isNearBottom(el, threshold = 48) {
    if (!el) return false;
    return (Number(el.scrollHeight || 0) - Number(el.clientHeight || 0) - Number(el.scrollTop || 0)) <= threshold;
  }

  function fmtTok(n) {
    const v = Number(n || 0);
    if (!Number.isFinite(v) || v <= 0) return "0";
    if (v >= 1000000) return `${(v / 1000000).toFixed(2)}M`;
    if (v >= 1000) return `${(v / 1000).toFixed(1)}k`;
    return String(Math.round(v));
  }

  function fmtTokDetail(tu, { includeTotal = true } = {}) {
    if (!tu || !tu.totalTokens) return "";
    const parts = [];
    if (tu.inputTokens) parts.push(`输入 ${fmtTok(tu.inputTokens)}`);
    if (typeof tu.cacheHitPct === "number") parts.push(`缓存命中 ${tu.cacheHitPct}%`);
    else if (tu.cachedInputTokens) parts.push(`缓存 ${fmtTok(tu.cachedInputTokens)}`);
    if (tu.outputTokens) parts.push(`输出 ${fmtTok(tu.outputTokens)}`);
    if (tu.reasoningTokens) parts.push(`思考 ${fmtTok(tu.reasoningTokens)}`);
    if (!includeTotal) return parts.join(" · ");
    return `${fmtTok(tu.totalTokens)} tok${parts.length ? `（${parts.join(" · ")}）` : ""}`;
  }

  function fmtQuota(qa) {
    if (!qa || typeof qa !== "object") return "";
    const meta = typeof window !== "undefined" ? window.gbLabels?.ENGINE_META : null;
    const codexName = meta?.codex?.shortName || "Codex";
    const agyName = meta?.agy?.shortName || "AGY";
    const segs = [];
    const cp = [];
    if (typeof qa.codex5h === "number") cp.push(`5h ${qa.codex5h}%`);
    if (typeof qa.codex7d === "number") cp.push(`7d ${qa.codex7d}%`);
    if (cp.length) segs.push(`${codexName} 剩余 ${cp.join(" / ")}`);
    const ap = [];
    if (typeof qa.agy5h === "number") ap.push(`5h ${qa.agy5h}%`);
    if (typeof qa.agy7d === "number") ap.push(`7d ${qa.agy7d}%`);
    if (ap.length) segs.push(`${agyName} 剩余 ${ap.join(" / ")}`);
    return segs.join(" | ");
  }

  async function copyText(text) {
    const value = String(text ?? "");
    try {
      const bridge = api();
      if (bridge && typeof bridge.copy_text === "function") {
        const res = await bridge.copy_text(value);
        if (res && typeof res === "object" && res.ok === false) return false;
        return res !== false;
      }
      if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        await navigator.clipboard.writeText(value);
        return true;
      }
    } catch (_) {}
    return false;
  }

  function showConfirm({
    backdrop, titleEl, bodyEl, okBtn, cancelBtn,
    title = "", body = "", okLabel = "", cancelLabel = "",
  } = {}) {
    return new Promise((resolve) => {
      if (!backdrop || !titleEl || !bodyEl || !okBtn || !cancelBtn) {
        resolve(false);
        return;
      }
      titleEl.textContent = title || "";
      bodyEl.textContent = body || "";
      if (typeof okLabel === "string" && okLabel) okBtn.textContent = okLabel;
      if (typeof cancelLabel === "string" && cancelLabel) cancelBtn.textContent = cancelLabel;
      backdrop.classList.remove("hidden");

      const cleanup = (result) => {
        backdrop.classList.add("hidden");
        okBtn.removeEventListener("click", onOk);
        cancelBtn.removeEventListener("click", onCancel);
        backdrop.removeEventListener("click", onBackdrop);
        document.removeEventListener("keydown", onKeyDown, true);
        resolve(result);
      };
      const onOk = () => cleanup(true);
      const onCancel = () => cleanup(false);
      const onBackdrop = (ev) => {
        if (ev.target === backdrop) cleanup(false);
      };
      const onKeyDown = (ev) => {
        if (ev.key === "Escape") {
          ev.stopPropagation();
          cleanup(false);
        }
      };
      okBtn.addEventListener("click", onOk);
      cancelBtn.addEventListener("click", onCancel);
      backdrop.addEventListener("click", onBackdrop);
      document.addEventListener("keydown", onKeyDown, true);
    });
  }

  function applyTheme() {
    try {
      document.documentElement.dataset.theme = localStorage.getItem("gb_plus_theme") || "light";
    } catch (_) {}
  }

  async function syncSavedTheme() {
    try {
      const current = localStorage.getItem("gb_plus_theme");
      const currentAnim = localStorage.getItem(ANIM_STORAGE_KEY);
      const settings = await api()?.get_console_settings?.();
      if (!settings?.ok) return;
      if (settings.theme && current === localStorage.getItem("gb_plus_theme")) {
        localStorage.setItem("gb_plus_theme", settings.theme);
        applyTheme();
      }
      if (settings.animationPrefs && currentAnim === localStorage.getItem(ANIM_STORAGE_KEY)) {
        const next = clampAnimPrefs(settings.animationPrefs);
        localStorage.setItem(ANIM_STORAGE_KEY, JSON.stringify(next));
        applyAnimPrefs(next);
      }
    } catch (_) {}
  }

  const ANIM_STORAGE_KEY = "gb_plus_anim_prefs";
  const ANIM_DEFAULTS = { enterMs: 320, drawerMs: 320, viewMs: 260, morphMs: 420, staggerMs: 70, loadDelayMs: 150 };
  const ANIM_MAX_MS = 1000;

  function clampAnimPrefs(raw) {
    const out = { ...ANIM_DEFAULTS };
    if (!raw || typeof raw !== "object") return out;
    for (const [k, defVal] of Object.entries(ANIM_DEFAULTS)) {
      const v = raw[k];
      if (v === null || v === undefined || v === "" || typeof v === "boolean") {
        out[k] = defVal;
        continue;
      }
      const n = Number(v);
      if (Number.isFinite(n)) out[k] = Math.max(0, Math.min(ANIM_MAX_MS, Math.round(n)));
      else out[k] = defVal;
    }
    return out;
  }

  function readAnimPrefs() {
    try {
      return clampAnimPrefs(JSON.parse(localStorage.getItem(ANIM_STORAGE_KEY) || "{}"));
    } catch (_) {
      return { ...ANIM_DEFAULTS };
    }
  }

  function applyAnimPrefs(prefs) {
    const p = clampAnimPrefs(prefs || readAnimPrefs());
    try {
      const st = document.documentElement?.style;
      if (st) {
        st.setProperty("--anim-enter", `${p.enterMs}ms`);
        st.setProperty("--anim-drawer", `${p.drawerMs}ms`);
        st.setProperty("--anim-view", `${p.viewMs}ms`);
        st.setProperty("--anim-morph", `${p.morphMs}ms`);
        st.setProperty("--anim-stagger", `${p.staggerMs}ms`);
        st.setProperty("--anim-load-delay", `${p.loadDelayMs}ms`);
      }
    } catch (_) {}
    return p;
  }

  let _animPersistTimer = null;

  function _persistAnimPrefs(next, immediate = false) {
    if (_animPersistTimer !== null) {
      clearTimeout(_animPersistTimer);
      _animPersistTimer = null;
    }
    const write = () => {
      _animPersistTimer = null;
      try {
        Promise.resolve(api()?.save_console_settings?.({ animationPrefs: next })).catch(() => {});
      } catch (_) {}
    };
    if (immediate) write();
    else _animPersistTimer = setTimeout(write, 200);
  }

  function saveAnimPrefs(patch, { persist = true, immediate = false } = {}) {
    const next = clampAnimPrefs({ ...readAnimPrefs(), ...(patch || {}) });
    try {
      localStorage.setItem(ANIM_STORAGE_KEY, JSON.stringify(next));
    } catch (_) {}
    if (persist) _persistAnimPrefs(next, immediate);
    return applyAnimPrefs(next);
  }

  function resetAnimPrefs() {
    return saveAnimPrefs(ANIM_DEFAULTS, { persist: true, immediate: true });
  }

  function createTranslator(dictByLang, getLang) {
    const table = dictByLang && typeof dictByLang === "object" ? dictByLang : {};
    const readLang = typeof getLang === "function" ? getLang : () => "zh-CN";
    return function t(key, vars = {}) {
      const lang = readLang();
      const fallback = table["zh-CN"] || {};
      const dict = table[lang] || fallback;
      let str = dict[key] || fallback[key] || key;
      if (vars && typeof vars === "object") {
        for (const [k, v] of Object.entries(vars)) {
          str = str.replaceAll(`{${k}}`, String(v ?? ""));
        }
      }
      return str;
    };
  }

  function setRoundedTip(el, text) {
    if (!el) return;
    if (text) {
      el.setAttribute("data-gb-tip", text);
      el.removeAttribute("title");
    } else {
      el.removeAttribute("data-gb-tip");
      el.removeAttribute("title");
    }
  }

  const CHEVRON_SVG = '<svg class="gb-chevron-svg" data-collapse-caret viewBox="0 0 12 12" aria-hidden="true"><path d="M3 1.8 L10 6 L3 10.2 Z" fill="currentColor"/></svg>';

  const GBUiCommon = {
    CHEVRON_SVG,
    api,
    dispatch,
    esc,
    toast,
    copyText,
    fmtTime,
    fmtFullTime,
    fmtShortTime,
    isNearBottom,
    fmtTok,
    fmtTokDetail,
    fmtQuota,
    showConfirm,
    createTranslator,
    setRoundedTip,
    applyTheme,
    syncSavedTheme,
    ANIM_DEFAULTS,
    readAnimPrefs,
    applyAnimPrefs,
    saveAnimPrefs,
    resetAnimPrefs,
  };

  if (typeof window !== "undefined") {
    window.GBUiCommon = GBUiCommon;
    applyAnimPrefs();
    window.addEventListener?.("storage", (e) => {
      if (e?.key === ANIM_STORAGE_KEY) applyAnimPrefs();
    });
  }
  if (typeof module !== "undefined" && module.exports) {
    module.exports = GBUiCommon;
  }
})();
