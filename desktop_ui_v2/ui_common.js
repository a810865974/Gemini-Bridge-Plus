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
      okBtn.textContent = okLabel || "";
      cancelBtn.textContent = cancelLabel || "";
      backdrop.classList.remove("hidden");

      const cleanup = (result) => {
        backdrop.classList.add("hidden");
        okBtn.removeEventListener("click", onOk);
        cancelBtn.removeEventListener("click", onCancel);
        backdrop.removeEventListener("click", onBackdrop);
        resolve(result);
      };
      const onOk = () => cleanup(true);
      const onCancel = () => cleanup(false);
      const onBackdrop = (ev) => {
        if (ev.target === backdrop) cleanup(false);
      };
      okBtn.addEventListener("click", onOk);
      cancelBtn.addEventListener("click", onCancel);
      backdrop.addEventListener("click", onBackdrop);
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
    fmtTok,
    fmtTokDetail,
    fmtQuota,
    showConfirm,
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
