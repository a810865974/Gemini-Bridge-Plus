"use strict";

window.GeminiBridgeHud = window.GeminiBridgeHud || {};
window.GeminiBridgeHud.createQuota = function createQuota({ dispatch, t } = {}) {
  let _pluginEnabled = true;
  let _hudNewModelsCache = [];
  let _hudNewModelsSeenSent = false;
  let _lastQuotaData = null;
  let _globalLoading = false;
  const _lastEngineRefreshAt = new Map();
  const _engineLoadingCounts = new Map();

  function mergeQuotaSnapshot(prev, incoming) {
    if (!incoming || typeof incoming !== "object") return prev;
    if (!prev || typeof prev !== "object") return { ...incoming };
    const merged = { ...prev, ...incoming };
    const engineFields = [
      { ts: "codexFetchedTs", keys: ["gpt5h", "gpt7d", "codexOk", "codexError", "codexFetchedTs"] },
      { ts: "agyFetchedTs", keys: ["agy5h", "agy7d", "agyOk", "agyError", "agyFetchedTs"] },
      { ts: "webFetchedTs", keys: ["web5h", "web7d", "webOk", "webError", "webFetchedTs"] },
      { ts: "web2FetchedTs", keys: ["web2_5h", "web2_7d", "web2Ok", "web2Error", "web2FetchedTs"] },
    ];
    for (const grp of engineFields) {
      const prevTs = Number(prev[grp.ts] || 0);
      const nextTs = Number(incoming[grp.ts] || 0);
      if (prevTs > nextTs) {
        for (const k of grp.keys) {
          if (k in prev) merged[k] = prev[k];
        }
      }
    }
    return merged;
  }

  function setEngineLoading(strip, engineKey, delta) {
    if (!strip || !engineKey) return;
    const next = Math.max(0, (_engineLoadingCounts.get(engineKey) || 0) + delta);
    if (next > 0) _engineLoadingCounts.set(engineKey, next);
    else _engineLoadingCounts.delete(engineKey);
    const el = strip.querySelector(`[data-q-engine="${engineKey}"]`);
    if (el) el.classList.toggle("is-loading", next > 0);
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

  function formatUpdatedAt(raw) {
    const num = Number(raw || 0);
    if (!Number.isFinite(num) || num <= 0) return "";
    const ms = num > 1e12 ? num : num * 1000;
    const dt = new Date(ms);
    if (Number.isNaN(dt.getTime())) return "";
    const now = new Date();
    const hh = String(dt.getHours()).padStart(2, "0");
    const mi = String(dt.getMinutes()).padStart(2, "0");
    if (dt.getFullYear() === now.getFullYear() && dt.getMonth() === now.getMonth() && dt.getDate() === now.getDate()) {
      return `${hh}:${mi}`;
    }
    const mm = String(dt.getMonth() + 1).padStart(2, "0");
    const dd = String(dt.getDate()).padStart(2, "0");
    return `${mm}-${dd} ${hh}:${mi}`;
  }

  function updateRefreshButtonTooltip(data) {
    const btn = document.getElementById("btn-hud-refresh");
    if (!btn) return;
    const isEn = String(document.documentElement?.lang || "").toLowerCase().startsWith("en");
    const base = (typeof t === "function" ? t("hud.refreshAllTitle") : "")
      || (isEn ? "Refresh activity and quota" : "刷新执行动态与额度状态");
    const safe = data && typeof data === "object" ? data : {};
    const tsCandidates = [];
    if (safe.codexEnabled !== false) tsCandidates.push(Number(safe.codexFetchedTs || 0));
    if (safe.agyEnabled !== false) tsCandidates.push(Number(safe.agyFetchedTs || 0));
    if (safe.geminiWebEnabled !== false) tsCandidates.push(Number(safe.webFetchedTs || 0));
    if (safe.geminiWeb2Enabled === true) tsCandidates.push(Number(safe.web2FetchedTs || 0));
    const latestTs = tsCandidates.reduce((acc, v) => (Number.isFinite(v) && v > acc ? v : acc), 0);
    const updatedStr = formatUpdatedAt(latestTs);
    const suffix = updatedStr ? (isEn ? ` · Updated: ${updatedStr}` : ` · 上次更新: ${updatedStr}`) : "";
    setRoundedTip(btn, `${base}${suffix}`);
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

  function quotaLevel(pct) {
    if (typeof pct !== "number" || !Number.isFinite(pct)) return "err";
    const clamped = Math.max(0, Math.min(100, Math.round(pct)));
    if (clamped >= 50) return "ok";
    if (clamped >= 20) return "warn";
    return "danger";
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
    const safeData = data ? mergeQuotaSnapshot(_lastQuotaData, data) : (_lastQuotaData || {});
    if (data && typeof data === "object") {
      _lastQuotaData = safeData;
    }
    renderHudNewModelBadge(safeData.newModels || [], safeData.newModelsSeenAt);

    const agyEnabled = safeData.agyEnabled !== false;
    const codexEnabled = safeData.codexEnabled !== false;
    const webEnabled = safeData.geminiWebEnabled !== false;
    const web2Enabled = safeData.geminiWeb2Enabled === true;
    const groups = [
      { key: "agy", enabled: agyEnabled },
      { key: "codex", enabled: codexEnabled },
      { key: "gemini_web", enabled: webEnabled },
      { key: "gemini_web_2", enabled: web2Enabled },
    ];
    const visibleGroups = groups.filter((g) => g.enabled);
    if (visibleGroups.length === 0) {
      strip.classList.add("hidden");
      return;
    }
    strip.classList.remove("hidden");
    strip.dataset.engines = String(visibleGroups.length);

    let visibleIdx = 0;
    for (const g of groups) {
      const el = strip.querySelector(`[data-q-engine="${g.key}"]`);
      if (!el) continue;
      el.classList.toggle("hidden", !g.enabled);
      if (g.enabled) {
        if (visibleGroups.length > 1 && visibleIdx % 2 === 1) {
          el.dataset.col = "right";
        } else {
          delete el.dataset.col;
        }
        if (visibleIdx >= 2) {
          el.dataset.row = "2";
        } else {
          delete el.dataset.row;
        }
        visibleIdx += 1;
      } else {
        delete el.dataset.col;
        delete el.dataset.row;
      }
    }

    updateRefreshButtonTooltip(safeData);

    const slots = [
      { key: "agy5h", info: safeData.agy5h, err: safeData.agyError || fetchErr, ts: safeData.agyFetchedTs, name: "AGY (Gemini) 5小时额度" },
      { key: "agy7d", info: safeData.agy7d, err: safeData.agyError || fetchErr, ts: safeData.agyFetchedTs, name: "AGY (Gemini) 周额度" },
      { key: "gpt5h", info: safeData.gpt5h, err: safeData.codexError || fetchErr, ts: safeData.codexFetchedTs, name: "GPT (Codex) 5小时额度" },
      { key: "gpt7d", info: safeData.gpt7d, err: safeData.codexError || fetchErr, ts: safeData.codexFetchedTs, name: "GPT (Codex) 周额度" },
      { key: "web5h", info: safeData.web5h, err: safeData.webError || fetchErr, ts: safeData.webFetchedTs, name: "Gemini Web 1 当前用量（短周期）" },
      { key: "web7d", info: safeData.web7d, err: safeData.webError || fetchErr, ts: safeData.webFetchedTs, name: "Gemini Web 1 每周限额" },
      { key: "web2_5h", info: safeData.web2_5h, err: safeData.web2Error || fetchErr, ts: safeData.web2FetchedTs, name: "Gemini Web 2 当前用量（短周期）" },
      { key: "web2_7d", info: safeData.web2_7d, err: safeData.web2Error || fetchErr, ts: safeData.web2FetchedTs, name: "Gemini Web 2 每周限额" },
    ];
    for (const s of slots) {
      const item = strip.querySelector(`[data-q-slot="${s.key}"]`);
      if (!item) continue;
      const fillEl = item.querySelector(".hud-q-fill");
      const pctEl = item.querySelector(".hud-q-pct");
      const rem = s.info && typeof s.info.remaining === "number" && Number.isFinite(s.info.remaining)
        ? Math.max(0, Math.min(100, Math.round(s.info.remaining)))
        : null;
      const level = quotaLevel(rem);
      item.dataset.level = level;
      if (fillEl) fillEl.style.width = rem !== null ? `${rem}%` : "0%";
      if (pctEl) pctEl.textContent = rem !== null ? `${rem}%` : "—";
      const resetStr = s.info ? formatResetUtc8(s.info.resetsAt) : "";
      const resetNote = resetStr ? ` · 重置: ${resetStr}` : "";
      const updatedStr = formatUpdatedAt(s.ts);
      const updatedNote = updatedStr ? ` · 上次更新: ${updatedStr}` : "";
      const tip = rem !== null
        ? `${s.name}: 剩余 ${rem}%${resetNote}${updatedNote}（点击刷新）`
        : `${s.name}: 查询失败${s.err ? ` (${s.err})` : ""}${updatedNote}（点击重试）`;
      setRoundedTip(item, tip);
    }
  }

  async function loadDualQuota(opts = false) {
    const strip = document.getElementById("hud-quota-strip");
    if (!strip) return;
    const isObj = opts && typeof opts === "object";
    const force = isObj ? Boolean(opts.force) : Boolean(opts);
    const engine = isObj ? String(opts.engine || "").trim().toLowerCase() : "";

    const runOne = async (targetEngine) => {
      if (force) {
        if (targetEngine) setEngineLoading(strip, targetEngine, 1);
        else {
          _globalLoading = true;
          strip.classList.add("is-loading");
        }
      }
      try {
        const params = targetEngine ? { force, engine: targetEngine } : { force };
        const res = await dispatch("multi_engine.quota.get", params);
        if (res.ok && res.data) {
          renderDualQuota(res.data);
          if (force) {
            const tsNow = Date.now();
            if (targetEngine) {
              _lastEngineRefreshAt.set(targetEngine, tsNow);
            } else {
              for (const k of ["codex", "agy", "gemini_web", "gemini_web_2"]) {
                _lastEngineRefreshAt.set(k, tsNow);
              }
            }
          }
        } else if (!targetEngine || !_lastQuotaData) {
          renderDualQuota(null, res?.error?.message || "查询失败");
        }
      } catch (err) {
        if (!targetEngine || !_lastQuotaData) {
          renderDualQuota(null, String(err?.message || err || "查询失败"));
        }
      } finally {
        if (force) {
          if (targetEngine) setEngineLoading(strip, targetEngine, -1);
          else {
            _globalLoading = false;
            strip.classList.remove("is-loading");
          }
        }
      }
    };

    // Progressive per-engine refresh: fast engines (Codex / Web) render immediately without waiting for AGY cold start.
    if (force && !engine && _lastQuotaData && _lastQuotaData.pluginEnabled !== false) {
      const enabledEngines = [];
      if (_lastQuotaData.codexEnabled !== false) enabledEngines.push("codex");
      if (_lastQuotaData.agyEnabled !== false) enabledEngines.push("agy");
      if (_lastQuotaData.geminiWebEnabled !== false) enabledEngines.push("gemini_web");
      if (_lastQuotaData.geminiWeb2Enabled === true) enabledEngines.push("gemini_web_2");
      if (enabledEngines.length > 1) {
        await Promise.allSettled(enabledEngines.map((eng) => runOne(eng)));
        return;
      }
    }

    await runOne(engine);
  }

  async function refreshQuotaIfStale(maxAgeMs = 3600000) {
    if (!_pluginEnabled || !_lastQuotaData || _globalLoading) return false;
    const candidates = [
      { key: "codex", enabled: _lastQuotaData.codexEnabled !== false, tsKey: "codexFetchedTs" },
      { key: "agy", enabled: _lastQuotaData.agyEnabled !== false, tsKey: "agyFetchedTs" },
      { key: "gemini_web", enabled: _lastQuotaData.geminiWebEnabled !== false, tsKey: "webFetchedTs" },
      { key: "gemini_web_2", enabled: _lastQuotaData.geminiWeb2Enabled === true, tsKey: "web2FetchedTs" },
    ];
    const now = Date.now();
    const staleEngines = [];
    for (const c of candidates) {
      if (!c.enabled || (_engineLoadingCounts.get(c.key) || 0) > 0) continue;
      const fetchedMs = Number(_lastQuotaData[c.tsKey] || 0) * 1000;
      const lastRef = Math.max(_lastEngineRefreshAt.get(c.key) || 0, fetchedMs);
      if (lastRef <= 0 || now - lastRef >= maxAgeMs) {
        _lastEngineRefreshAt.set(c.key, now);
        staleEngines.push(c.key);
      }
    }
    if (!staleEngines.length) return false;
    await Promise.allSettled(staleEngines.map((eng) => loadDualQuota({ force: true, engine: eng })));
    return true;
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

  return {
    bindQuotaEvents,
    loadDualQuota,
    refreshQuotaIfStale,
    refreshQuotaTooltips: () => updateRefreshButtonTooltip(_lastQuotaData),
  };
};
