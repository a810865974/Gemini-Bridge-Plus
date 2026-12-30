"use strict";

window.GeminiBridgeHud = window.GeminiBridgeHud || {};
window.GeminiBridgeHud.createQuota = function createQuota({ dispatch } = {}) {
  let _pluginEnabled = true;
  let _hudNewModelsCache = [];
  let _hudNewModelsSeenSent = false;
  let _lastQuotaData = null;
  let _globalLoading = false;
  const _lastEngineRefreshAt = new Map();
  const _engineRetryAfterAt = new Map();
  const _engineLoadingCounts = new Map();
  const ENGINE_FAIL_BACKOFF_MS = 60000;
  const ENGINE_STATUS_KEYS = {
    codex: { okKey: "codexOk", errKey: "codexError" },
    agy: { okKey: "agyOk", errKey: "agyError" },
    gemini_web: { okKey: "webOk", errKey: "webError" },
    gemini_web_2: { okKey: "web2Ok", errKey: "web2Error" },
  };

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

  const setRoundedTip = (el, text) => window.GBUiCommon?.setRoundedTip?.(el, text);

  function formatLocalMdHm(raw) {
    if (raw === null || raw === undefined || raw === "") return "";
    let ms = NaN;
    if (typeof raw === "number" && Number.isFinite(raw)) {
      if (raw <= 0) return "";
      ms = raw > 1e12 ? raw : raw * 1000;
    } else if (typeof raw === "string") {
      const trimmed = raw.trim();
      const num = Number(trimmed);
      if (Number.isFinite(num) && /^\d+(\.\d+)?$/.test(trimmed)) {
        if (num <= 0) return "";
        ms = num > 1e12 ? num : num * 1000;
      } else {
        ms = Date.parse(trimmed);
      }
    }
    if (!Number.isFinite(ms)) return "";
    const dt = new Date(ms);
    if (Number.isNaN(dt.getTime())) return "";
    const mm = String(dt.getMonth() + 1).padStart(2, "0");
    const dd = String(dt.getDate()).padStart(2, "0");
    const hh = String(dt.getHours()).padStart(2, "0");
    const mi = String(dt.getMinutes()).padStart(2, "0");
    return `${mm}-${dd} ${hh}:${mi}`;
  }

  function formatResetTime(raw, refTs) {
    if (typeof raw === "number") return formatLocalMdHm(raw);
    if (typeof raw !== "string") return "";
    const trimmed = raw.trim();
    if (!trimmed) return "";
    if (/^\d+(\.\d+)?$/.test(trimmed) || /\b\d{4}\b/.test(trimmed)) {
      const std = formatLocalMdHm(trimmed);
      if (std) return std;
    }
    const pad = (n) => String(n).padStart(2, "0");
    const maxDays = [0, 31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
    const parseClockHm = (hhRaw, miRaw, ampmRaw) => {
      let hh = Number(hhRaw);
      const mi = Number(miRaw);
      const ampm = (ampmRaw || "").toUpperCase();
      if (!Number.isInteger(hh) || !Number.isInteger(mi) || mi < 0 || mi > 59) return null;
      if (ampm) {
        if (hh < 1 || hh > 12) return null;
        if (ampm === "PM" && hh < 12) hh += 12;
        else if (ampm === "AM" && hh === 12) hh = 0;
      } else if (hh < 0 || hh > 23) {
        return null;
      }
      return { hh, mi };
    };
    const cnMatch = trimmed.match(/^(\d{1,2})月(\d{1,2})日\s*(\d{1,2}):(\d{2})$/);
    if (cnMatch) {
      const mm = Number(cnMatch[1]);
      const dd = Number(cnMatch[2]);
      const hm = parseClockHm(cnMatch[3], cnMatch[4], "");
      if (mm >= 1 && mm <= 12 && dd >= 1 && dd <= maxDays[mm] && hm) {
        return `${pad(mm)}-${pad(dd)} ${pad(hm.hh)}:${pad(hm.mi)}`;
      }
    }
    const enMonths = {
      jan: 1, january: 1, feb: 2, february: 2, mar: 3, march: 3, apr: 4, april: 4,
      may: 5, jun: 6, june: 6, jul: 7, july: 7, aug: 8, august: 8,
      sep: 9, sept: 9, september: 9, oct: 10, october: 10, nov: 11, november: 11, dec: 12, december: 12,
    };
    const enMatch = trimmed.match(/^([A-Za-z]+)\s+(\d{1,2}),?\s+(\d{1,2}):(\d{2})(?:\s*(AM|PM))?$/i);
    const enMonth = enMatch ? enMonths[enMatch[1].toLowerCase()] : 0;
    if (enMatch && enMonth) {
      const dd = Number(enMatch[2]);
      const hm = parseClockHm(enMatch[3], enMatch[4], enMatch[5]);
      if (dd >= 1 && dd <= maxDays[enMonth] && hm) {
        return `${pad(enMonth)}-${pad(dd)} ${pad(hm.hh)}:${pad(hm.mi)}`;
      }
    }
    const hmMatch = trimmed.match(/^(\d{1,2}):(\d{2})(?:\s*(AM|PM))?$/i);
    if (hmMatch) {
      const hm = parseClockHm(hmMatch[1], hmMatch[2], hmMatch[3]);
      if (hm) {
        let baseMs = Date.now();
        if (typeof refTs === "number" && Number.isFinite(refTs) && refTs > 0) {
          baseMs = refTs > 1e12 ? refTs : refTs * 1000;
        }
        const dt = new Date(baseMs);
        dt.setHours(hm.hh, hm.mi, 0, 0);
        if (dt.getTime() < baseMs - 60000) dt.setDate(dt.getDate() + 1);
        return `${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
      }
    }
    return trimmed;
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
      { key: "gemini_web_2", enabled: web2Enabled },
      { key: "gemini_web", enabled: webEnabled },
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

    const slots = [
      { key: "agy5h", info: safeData.agy5h, err: safeData.agyError || fetchErr, ts: safeData.agyFetchedTs, name: "Antigravity", period: "5小时额度" },
      { key: "agy7d", info: safeData.agy7d, err: safeData.agyError || fetchErr, ts: safeData.agyFetchedTs, name: "Antigravity", period: "每周额度" },
      { key: "gpt5h", info: safeData.gpt5h, err: safeData.codexError || fetchErr, ts: safeData.codexFetchedTs, name: "ChatGPT", period: "5小时额度" },
      { key: "gpt7d", info: safeData.gpt7d, err: safeData.codexError || fetchErr, ts: safeData.codexFetchedTs, name: "ChatGPT", period: "每周额度" },
      { key: "web2_5h", info: safeData.web2_5h, err: safeData.web2Error || fetchErr, ts: safeData.web2FetchedTs, name: "主控", period: "5小时额度" },
      { key: "web2_7d", info: safeData.web2_7d, err: safeData.web2Error || fetchErr, ts: safeData.web2FetchedTs, name: "主控", period: "每周额度" },
      { key: "web5h", info: safeData.web5h, err: safeData.webError || fetchErr, ts: safeData.webFetchedTs, name: "分身", period: "5小时额度" },
      { key: "web7d", info: safeData.web7d, err: safeData.webError || fetchErr, ts: safeData.webFetchedTs, name: "分身", period: "每周额度" },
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
      const resetStr = s.info ? formatResetTime(s.info.resetsAt, s.ts) : "";
      const updatedStr = formatLocalMdHm(s.ts);
      const lines = [
        s.name,
        rem !== null
          ? `${s.period}：${rem}%`
          : `${s.period}：查询失败${s.err ? `（${s.err}）` : ""}`,
      ];
      if (resetStr) lines.push(`重置时间：${resetStr}`);
      if (updatedStr) lines.push(`更新时间：${updatedStr}`);
      setRoundedTip(item, lines.join("\n"));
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
              const meta = ENGINE_STATUS_KEYS[targetEngine];
              if (meta && res.data[meta.okKey] === false) {
                _engineRetryAfterAt.set(targetEngine, tsNow + ENGINE_FAIL_BACKOFF_MS);
                console.warn("[hud_quota] engine refresh failed:", targetEngine, res.data[meta.errKey] || "查询失败");
              } else {
                _lastEngineRefreshAt.set(targetEngine, tsNow);
                _engineRetryAfterAt.delete(targetEngine);
              }
            } else {
              for (const [k, meta] of Object.entries(ENGINE_STATUS_KEYS)) {
                if (res.data[meta.okKey] === false) {
                  _engineRetryAfterAt.set(k, tsNow + ENGINE_FAIL_BACKOFF_MS);
                } else {
                  _lastEngineRefreshAt.set(k, tsNow);
                  _engineRetryAfterAt.delete(k);
                }
              }
            }
          }
        } else {
          const errMsg = res?.error?.message || "查询失败";
          if (targetEngine) {
            _engineRetryAfterAt.set(targetEngine, Date.now() + ENGINE_FAIL_BACKOFF_MS);
            console.warn("[hud_quota] engine refresh failed:", targetEngine, errMsg);
          }
          if (!targetEngine || !_lastQuotaData) {
            renderDualQuota(null, errMsg);
          }
        }
      } catch (err) {
        const errMsg = String(err?.message || err || "查询失败");
        if (targetEngine) {
          _engineRetryAfterAt.set(targetEngine, Date.now() + ENGINE_FAIL_BACKOFF_MS);
          console.warn("[hud_quota] engine refresh error:", targetEngine, errMsg);
        }
        if (!targetEngine || !_lastQuotaData) {
          renderDualQuota(null, errMsg);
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
      if ((_engineRetryAfterAt.get(c.key) || 0) > now) continue;
      const fetchedMs = Number(_lastQuotaData[c.tsKey] || 0) * 1000;
      const lastRef = Math.max(_lastEngineRefreshAt.get(c.key) || 0, fetchedMs);
      if (lastRef <= 0 || now - lastRef >= maxAgeMs) {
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
      quotaStrip.addEventListener("click", (e) => {
        const grp = e.target?.closest?.("[data-q-engine]");
        const engine = grp?.getAttribute?.("data-q-engine") || "";
        if (engine) {
          loadDualQuota({ force: true, engine });
        }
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

  return { bindQuotaEvents, loadDualQuota, refreshQuotaIfStale };
};
