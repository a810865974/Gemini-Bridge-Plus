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

  function applyTheme() {
    document.documentElement.dataset.theme = localStorage.getItem("gb_plus_theme") || "light";
  }

  async function syncSavedTheme() {
    try {
      const current = localStorage.getItem("gb_plus_theme");
      const settings = await api()?.get_console_settings?.();
      if (settings?.ok && settings.theme && current === localStorage.getItem("gb_plus_theme")) {
        localStorage.setItem("gb_plus_theme", settings.theme);
        applyTheme();
      }
    } catch (_) {}
  }

  const GBUiCommon = {
    api,
    dispatch,
    esc,
    toast,
    fmtTime,
    fmtFullTime,
    applyTheme,
    syncSavedTheme,
  };

  if (typeof window !== "undefined") {
    window.GBUiCommon = GBUiCommon;
  }
  if (typeof module !== "undefined" && module.exports) {
    module.exports = GBUiCommon;
  }
})();
