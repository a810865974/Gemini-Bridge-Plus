(() => {
  "use strict";

  const REVIEW_TIMING_OPTIONS = [
    ["end", "完成后统一审"],
    ["per_step", "每阶段立即审"],
  ];

  const COMMIT_OPTIONS = [
    ["manual", "手动提交"],
    ["auto_end", "全部完成后自动提交"],
    ["auto_step", "每阶段完成后自动提交"],
  ];

  const AUTHOR_OPTIONS = [
    ["", "自动路由"],
    ["agy", "AGY"],
    ["codex", "Codex"],
    ["gemini_web", "分身"],
    ["host", "主控"],
  ];

  const STEP_AUTHOR_OPTIONS = [
    ["", "沿用默认"],
    ["agy", "AGY"],
    ["codex", "Codex"],
    ["gemini_web", "分身"],
    ["host", "主控"],
  ];

  const REVIEWER_CHIPS = [
    ["self", "自审自检"],
    ["scout", "小模型复核"],
    ["gemini", "Gemini 外审"],
    ["copilot", "Copilot 外审"],
  ];

  const REVIEWER_ORDER = REVIEWER_CHIPS.map(([k]) => k);

  const DIFF_LABELS = { low: "低", medium: "中", high: "高" };

  const AUTHOR_LABELS = {
    agy: "AGY",
    codex: "Codex",
    gemini_web: "分身",
    host: "主控",
  };

  const REVIEWER_LABELS = {
    self: "自审自检",
    scout: "小模型复核",
    gemini: "Gemini 外审",
    copilot: "Copilot 外审",
  };

  const COMMIT_LABELS = {
    manual: "手动提交",
    auto_end: "完工提交",
    auto_step: "逐段提交",
    auto: "完工提交",
  };

  const STEP_STATUS_LABELS = {
    done: "已完成",
    in_progress: "进行中",
    skipped: "已跳过",
    pending: "待执行",
  };

  function normCommitMode(raw) {
    const val = String(raw || "manual").trim().toLowerCase();
    if (val === "auto") return "auto_end";
    return val === "auto_end" || val === "auto_step" ? val : "manual";
  }

  function normReviewTiming(raw) {
    const val = String(raw || "end").trim().toLowerCase();
    return val === "per_step" ? "per_step" : "end";
  }

  function normDifficulty(raw, fallback = "medium") {
    const val = String(raw || "").trim().toLowerCase();
    return val === "low" || val === "medium" || val === "high" ? val : fallback;
  }

  function normReviewers(raw) {
    if (raw === null || raw === undefined) return [];
    const arr = Array.isArray(raw)
      ? raw
      : String(raw || "").split(/[+,，、;/|\s]+/);
    const found = new Set();
    for (const item of arr) {
      const tok = String(item || "").trim().toLowerCase();
      if (!tok || tok === "none" || tok === "off" || tok === "无" || tok === "无审核") continue;
      if (tok === "self" || tok.includes("self") || tok.includes("自审") || tok.includes("自检")) found.add("self");
      if (tok.includes("scout") || tok.includes("小模型")) found.add("scout");
      if (tok.includes("gemini")) found.add("gemini");
      if (tok.includes("copilot")) found.add("copilot");
    }
    return REVIEWER_ORDER.filter((k) => found.has(k));
  }

  function normReviewersOrNull(raw) {
    if (raw === null || raw === undefined) return null;
    if (typeof raw === "string" && !raw.trim()) return null;
    return normReviewers(raw);
  }

  function resolveStepReviewers(plan, step) {
    if (step && step.reviewer_engines !== null && step.reviewer_engines !== undefined) {
      return normReviewers(step.reviewer_engines);
    }
    if (step && typeof step.reviewer_engine === "string" && step.reviewer_engine.trim()) {
      return normReviewers(step.reviewer_engine);
    }
    return normReviewers(plan?.reviewer_engines ?? plan?.reviewer_engine);
  }

  function statusMeta(plan) {
    const steps = Array.isArray(plan?.steps) ? plan.steps : [];
    const inProg = steps.find((s) => s && s.status === "in_progress");
    const interrupted = plan?.status === "active" && Boolean(inProg && String(inProg.note || "").startsWith("[中断"));
    if (interrupted) {
      return {
        cls: "st-interrupted",
        label: "中断可续",
        svg: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M8 2.5A5.5 5.5 0 1 1 3.2 5.2"/><path d="M3 2.5v3h3"/></svg>',
      };
    }
    const map = {
      active: {
        cls: "st-active",
        label: "执行中",
        svg: '<svg viewBox="0 0 16 16" fill="currentColor"><path d="M4.5 3.2 12.8 8l-8.3 4.8V3.2Z"/></svg>',
      },
      pending_approval: {
        cls: "st-pending",
        label: "待审批",
        svg: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7"><circle cx="8" cy="8" r="5.5"/><path d="M8 5v3.2l2.1 1.3" stroke-linecap="round"/></svg>',
      },
      paused: {
        cls: "st-paused",
        label: "已暂停",
        svg: '<svg viewBox="0 0 16 16" fill="currentColor"><rect x="4" y="3.2" width="2.8" height="9.6" rx="0.8"/><rect x="9.2" y="3.2" width="2.8" height="9.6" rx="0.8"/></svg>',
      },
      done: {
        cls: "st-done",
        label: "已完成",
        svg: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m3.5 8.3 3 3 6-6.3"/></svg>',
      },
      draft: {
        cls: "st-draft",
        label: "草稿",
        svg: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M11.3 2.7a1.5 1.5 0 0 1 2.1 2.1L6 12.2l-3 .8.8-3 7.5-7.3Z"/></svg>',
      },
    };
    return map[plan?.status] || map.draft;
  }

  const FILE_TOKEN_RE = /(?<![\w/.-])((?:[\w.-]+\/)+[\w.-]+\.(?:py|js|mjs|ts|tsx|jsx|css|html|json|md|yml|yaml|toml|sql|sh|ps1)|[a-zA-Z0-9_-]+\.(?:py|js|mjs|ts|tsx|jsx|css|html|json|md|yml|yaml|toml|sql|sh|ps1))(?![\w/.-])/g;

  function parsePlainBullets(raw) {
    let text = String(raw || "").replace(/\\r\\n|\\n|\r\n/g, "\n").trim();
    if (!text) return [];
    if (!text.includes("\n") && /[;；]\s*\d+[)）.、]/.test(text)) {
      text = text.replace(/[;；]\s*(?=\d+[)）.、])/g, "\n");
    }
    return text.split("\n")
      .map((line) => line.trim().replace(/^[-•*·]\s*/, "").replace(/^\d+[)）.、]\s*/, "").trim())
      .filter(Boolean);
  }

  function formatBulletTextHtml(item, esc) {
    const str = String(item || "");
    let out = "", lastIdx = 0, lastDir = "", m;
    FILE_TOKEN_RE.lastIndex = 0;
    while ((m = FILE_TOKEN_RE.exec(str)) !== null) {
      const gap = str.slice(lastIdx, m.index);
      out += esc(gap);
      const rawTok = m[1], slash = rawTok.lastIndexOf("/");
      const baseName = slash >= 0 ? rawTok.slice(slash + 1) : rawTok;
      if (slash >= 0) {
        lastDir = rawTok.slice(0, slash + 1);
      } else if (!/^\s*[&、,，]\s*$/.test(gap)) {
        lastDir = "";
      }
      const fullPath = slash >= 0 ? rawTok : (lastDir ? lastDir + rawTok : rawTok);
      out += `<span class="pd-file-pill" title="${esc(fullPath)}">${esc(baseName)}</span>`;
      lastIdx = m.index + m[0].length;
    }
    return out + esc(str.slice(lastIdx));
  }

  function renderBulletsHtml(raw, esc) {
    const items = parsePlainBullets(raw);
    if (!items.length) return '<span class="pd-muted-hint">未填写</span>';
    return `<ul class="pd-bullet-list">${items.map((item) => `<li>${formatBulletTextHtml(item, esc)}</li>`).join("")}</ul>`;
  }

  function buildReviewCoverageText(plan, draft) {
    const steps = Array.isArray(plan?.steps) ? plan.steps : [];
    if (!steps.length) return "暂无执行阶段";
    const total = steps.length;
    const counts = Object.fromEntries(REVIEWER_ORDER.map((k) => [k, 0]));
    steps.forEach((step, idx) => {
      const eff = resolveStepReviewers(draft || plan, draft?.steps?.[idx] || step);
      eff.forEach((k) => { if (counts[k] !== undefined) counts[k] += 1; });
    });
    const parts = REVIEWER_ORDER
      .filter((k) => counts[k] > 0)
      .map((k) => `${REVIEWER_LABELS[k] || k} ${counts[k]}/${total}`);
    return parts.length ? parts.join(" · ") : `无审核（0/${total} 阶段）`;
  }

  function toggleDraftReviewer(list, key) {
    const set = new Set(normReviewers(list));
    if (set.has(key)) set.delete(key);
    else set.add(key);
    return REVIEWER_ORDER.filter((k) => set.has(k));
  }

  function buildOptions(options, current, esc) {
    const val = String(current ?? "");
    const list = options.some(([k]) => k === val) ? options : [...options, [val, val]];
    return list
      .map(([k, label]) => `<option value="${esc(k)}"${k === val ? " selected" : ""}>${esc(label)}</option>`)
      .join("");
  }

  window.GBPlanCommon = {
    REVIEW_TIMING_OPTIONS,
    COMMIT_OPTIONS,
    AUTHOR_OPTIONS,
    STEP_AUTHOR_OPTIONS,
    REVIEWER_CHIPS,
    REVIEWER_ORDER,
    DIFF_LABELS,
    AUTHOR_LABELS,
    REVIEWER_LABELS,
    COMMIT_LABELS,
    STEP_STATUS_LABELS,
    normCommitMode,
    normReviewTiming,
    normDifficulty,
    normReviewers,
    normReviewersOrNull,
    resolveStepReviewers,
    toggleDraftReviewer,
    buildOptions,
    statusMeta,
    parsePlainBullets,
    renderBulletsHtml,
    buildReviewCoverageText,
  };
})();
