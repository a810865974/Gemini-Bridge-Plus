"use strict";

window.GeminiBridgeHud = window.GeminiBridgeHud || {};
window.GeminiBridgeHud.createQuota = function createQuota({ dispatch }) {
  let _pluginEnabled = true;
  let _hudNewModelsCache = [];
  let _hudNewModelsSeenSent = false;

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

  function formatResetUtc8(raw) {
    if (raw === null || raw === undefined || raw === "") return "";
    let ms = NaN;
    if (typeof raw === "number" && Number.isFinite(raw)) {
      ms = raw > 1e12 ? raw : raw * 1000;
    } else if (typeof raw === "string") {
      const num = Number(raw);
      if (Number.isFinite(num) && /^\d+(\.\d+)?$/.test(raw.trim())) {
        ms = num > 1e12 ? num : num * 1000;
      } else {
        ms = Date.parse(raw);
      }
    }
    if (!Number.isFinite(ms)) return String(raw);
    const dt = new Date(ms + 8 * 3600 * 1000);
    const mm = String(dt.getUTCMonth() + 1).padStart(2, "0");
    const dd = String(dt.getUTCDate()).padStart(2, "0");
    const hh = String(dt.getUTCHours()).padStart(2, "0");
    const mi = String(dt.getUTCMinutes()).padStart(2, "0");
    return `${mm}-${dd} ${hh}:${mi} (UTC+8)`;
  }

  function renderHudNewModelBadge(newModels, seenAt) {
    const badge = document.getElementById("hud-new-model-badge");
    if (!badge) return;
    const list = Array.isArray(newModels) ? newModels : [];
    _hudNewModelsCache = list;
    if (!list.length) {
      badge.classList.add("hidden");
      setRoundedTip(badge, "");
      _hudNewModelsSeenSent = false;
      return;
    }
    if (seenAt) _hudNewModelsSeenSent = true;
    const lines = list.map((m) => `• [${m.engine || ""}] ${window.formatModelLabel({ model: m.displayName || m.id })}`);
    setRoundedTip(badge, `发现 ${list.length} 个新模型（查看后 24 小时自动消失）：\n${lines.join("\n")}`);
    badge.classList.remove("hidden");
  }

  function renderQuotaRingSvg(pct) {
    const r = 8.5;
    const cx = 12;
    const cy = 12;
    const circ = 2 * Math.PI * r;
    const valid = typeof pct === "number" && Number.isFinite(pct);
    const clamped = valid ? Math.max(0, Math.min(100, Math.round(pct))) : 0;
    const color = !valid
      ? "#c4c9d1"
      : clamped >= 50
        ? "#10b981"
        : clamped >= 20
          ? "#e67e22"
          : "#e5484d";
    const dash = valid ? (clamped / 100) * circ : 0;
    const angleRad = ((clamped / 100) * 360 - 90) * (Math.PI / 180);
    const dotX = cx + r * Math.cos(angleRad);
    const dotY = cy + r * Math.sin(angleRad);
    const dotSvg = valid
      ? `<circle cx="${dotX.toFixed(2)}" cy="${dotY.toFixed(2)}" r="1.9" fill="#182230" stroke="#ffffff" stroke-width="0.6" />`
      : "";
    return `
      <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="rgba(148,163,184,0.32)" stroke-width="3" />
      <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${color}" stroke-width="3"
        stroke-linecap="round"
        stroke-dasharray="${dash.toFixed(2)} ${circ.toFixed(2)}"
        transform="rotate(-90 ${cx} ${cy})" />
      ${dotSvg}
    `;
  }

  function renderDualQuota(data, fetchErr = "") {
    const strip = document.getElementById("hud-quota-strip");
    if (!strip) return;
    if (data && data.pluginEnabled === false) {
      _pluginEnabled = false;
      strip.classList.add("hidden");
      renderHudNewModelBadge([], null);
      return;
    }
    if (data && data.pluginEnabled === true) {
      _pluginEnabled = true;
    }
    if (!_pluginEnabled) {
      strip.classList.add("hidden");
      renderHudNewModelBadge([], null);
      return;
    }
    strip.classList.remove("hidden");
    const safeData = data || {};
    renderHudNewModelBadge(safeData.newModels || [], safeData.newModelsSeenAt);
    const slots = [
      { key: "agy5h", info: safeData.agy5h, err: safeData.agyError || fetchErr, name: "AGY (Gemini) 5小时额度" },
      { key: "agy7d", info: safeData.agy7d, err: safeData.agyError || fetchErr, name: "AGY (Gemini) 周额度" },
      { key: "gpt7d", info: safeData.gpt7d, err: safeData.codexError || fetchErr, name: "GPT (Codex) 周额度" },
    ];
    for (const s of slots) {
      const item = strip.querySelector(`[data-q-slot="${s.key}"]`);
      if (!item) continue;
      const svg = item.querySelector(".hud-q-ring");
      const pctEl = item.querySelector(".hud-q-pct");
      const rem = s.info && typeof s.info.remaining === "number" ? s.info.remaining : null;
      if (svg) svg.innerHTML = renderQuotaRingSvg(rem);
      if (pctEl) pctEl.textContent = rem !== null ? `${rem}%` : "-";
      const resetStr = s.info ? formatResetUtc8(s.info.resetsAt) : "";
      const resetNote = resetStr ? ` · 重置: ${resetStr}` : "";
      const tip = rem !== null
        ? `${s.name}: 剩余 ${rem}%${resetNote}（点击刷新）`
        : `${s.name}: 查询失败${s.err ? ` (${s.err})` : ""}（点击重试）`;
      setRoundedTip(item, tip);
    }
  }

  async function loadDualQuota(opts = false) {
    const strip = document.getElementById("hud-quota-strip");
    if (!strip) return;
    const isObj = opts && typeof opts === "object";
    const force = isObj ? Boolean(opts.force) : Boolean(opts);
    const engine = isObj ? String(opts.engine || "").trim().toLowerCase() : "";
    if (force) strip.classList.add("is-loading");
    try {
      const params = engine ? { force, engine } : { force };
      const res = await dispatch("multi_engine.quota.get", params);
      if (res.ok && res.data) {
        renderDualQuota(res.data);
      } else {
        renderDualQuota(null, res?.error?.message || "查询失败");
      }
    } catch (err) {
      renderDualQuota(null, String(err?.message || err || "查询失败"));
    } finally {
      strip.classList.remove("is-loading");
    }
  }

  function bindQuotaEvents() {
    const quotaStrip = document.getElementById("hud-quota-strip");
    if (quotaStrip) {
      quotaStrip.addEventListener("click", () => {
        loadDualQuota(true);
      });
    }
    const newBadge = document.getElementById("hud-new-model-badge");
    if (newBadge) {
      newBadge.addEventListener("mouseenter", () => {
        if (_hudNewModelsCache.length && !_hudNewModelsSeenSent) {
          _hudNewModelsSeenSent = true;
          dispatch("multi_engine.models.seen");
        }
      });
    }
  }

  return { bindQuotaEvents, loadDualQuota };
};
