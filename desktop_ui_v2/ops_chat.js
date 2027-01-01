(() => {
  "use strict";

  const ENGINE_META = window.gbLabels?.ENGINE_META;
  const PLUGIN_LABELS = window.gbLabels?.PLUGIN_LABELS;
  const engineLabel = (engine, fallback = engine) => ENGINE_META?.[engine]?.shortName
    || (engine === "codex" ? "Codex" : engine === "agy" ? "AGY" : engine === "gemini_web" ? "Gemini Web" : engine === "gemini_web_2" ? "Gemini Web 2" : engine === "copilot_web" ? "Copilot Web" : fallback);

  const avatarSrc = {
    gemini: "icons/avatar-gemini.png",
    codex: ENGINE_META?.codex?.avatar || "icons/avatar-gpt.png",
    agy: ENGINE_META?.agy?.avatar || "icons/avatar-agy.png",
    copilot_web: ENGINE_META?.copilot_web?.avatar || "icons/avatar-copilot.png",
  };
  const verifyActions = new Set([
    "run_command", "run_checks", "window_screenshot", "git_read", "run_task", "command_status", "task_status",
  ]);
  const readOnlyProbeActions = new Set([
    "read_file", "read_lines", "read_project_files", "search_files",
    "list_directory", "project_inspect", "git_read", "file_access_scope",
  ]);
  const softMissRe = /not found|no such file|not exist|不存在|未找到|no matches|无匹配/i;
  const canMerge = (st) => Boolean(st?.action);
  const statusIcons = {
    ai: '<svg viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M7.6 1.8l1.45 4.05L13.1 7.3l-4.05 1.45L7.6 12.8l-1.45-4.05L2.1 7.3l4.05-1.45L7.6 1.8z"/><path d="M12.6 1.4l.55 1.45L14.6 3.4l-1.45.55-.55 1.45-.55-1.45L10.6 3.4l1.45-.55.55-1.45z" opacity="0.72"/></svg>',
    pass: '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><circle cx="8" cy="8" r="5.5" stroke="currentColor" stroke-width="1.5"/><path d="M5.4 8.2l1.85 1.85L10.8 6.4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    aiPass: '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M13.5 8.5A5.5 5.5 0 1 1 7.5 2.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/><path d="M5.2 8.2l1.95 1.95L10.7 6.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/><path d="M12.3 1.2l.75 2.05L15.1 4l-2.05.75L12.3 6.8l-.75-2.05L9.5 4l2.05-.75L12.3 1.2z" fill="currentColor"/></svg>',
    issues: '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M8.85 3.35Q8 2.05 7.15 3.35L2.25 12A1.2 1.2 0 0 0 3.3 13.8H12.7A1.2 1.2 0 0 0 13.75 12L8.85 3.35Z" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/><path d="M8 6.4v3.0" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/><circle cx="8" cy="11.5" r="0.88" fill="currentColor"/></svg>',
    aiIssues: '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M8.25 3.6Q7.4 2.3 6.55 3.6L1.95 11.8A1.2 1.2 0 0 0 3.0 13.6H11.8A1.2 1.2 0 0 0 12.85 11.8L11.55 9.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/><path d="M7.4 6.4v3.0" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/><circle cx="7.4" cy="11.45" r="0.88" fill="currentColor"/><path d="M12.3 1.2l.75 2.05L15.1 4l-2.05.75L12.3 6.8l-.75-2.05L9.5 4l2.05-.75L12.3 1.2z" fill="currentColor"/></svg>',
  };

  function stripEngineBadgePrefix(text) {
    return String(text || "").replace(/\r\n/g, "\n").trim()
      .replace(/^\[(?:Codex|AGY|Gemini Web(?: 2)?|Copilot Web)\b[^\]\n]*\][ \t]+status=[^\n]*(?:\n|$)/i, "").trim()
      .replace(/^\[(?:Codex|AGY|Gemini Web(?: 2)?|Copilot Web)\b[^\]\n]*\][ \t]*/i, "").trim()
      .replace(/^(?:Codex|AGY|Gemini Web(?: 2)?|Copilot Web)\s*[:：]\s*/i, "").trim();
  }

  function cleanReply(text) {
    return stripEngineBadgePrefix(text)
      .replace(/(?:^|\n)[ \t]*Full log(?: \(distilled above\))?:[^\n]*(?:\n(?![ \t]*\n)[^\n]+)*$/i, "").trimEnd()
      .replace(/^([ \t]*\[note\][^\n]*)\n[ \t]*\n+/gm, "$1\n");
  }

  function splitEmbeddedRawDiff(text) {
    const src = String(text || "");
    const m = /(?:^|\n\n)(Diff:\ndiff --git [^\n]+[\s\S]*?)(?=\n\nVerify \(exit=[^)\n]*\):|\n+\.\.\. \[L0 digest capped\]|$)/.exec(src);
    if (!m) return { body: src, rawDiff: "" };
    const before = src.slice(0, m.index).trimEnd();
    const after = src.slice(m.index + m[0].length).replace(/^\n+/, "");
    return { body: [before, after].filter(Boolean).join("\n\n"), rawDiff: m[1].trim() };
  }

  const isGeminiWebEngine = (eng) => eng === "gemini_web" || eng === "gemini_web_2";
  const isRoot = (st) => st.action === "agent_consult" || st.action === "agent_delegate";
  const isPoll = (st) => st.action === "agent_job_status";
  const isCancel = (st) => st.action === "agent_job_cancel";
  const isHiddenControl = (st) => (st.action === "ctl_report" || st.action === "ctl_todo") && !isError(st.status);
  const caret = '<span class="td-usage-chat-caret" aria-hidden="true"><svg viewBox="0 0 12 12" data-collapse-caret><path d="M3 1.8 L10 6 L3 10.2 Z" fill="currentColor"/></svg></span>';
  const isRunning = (status) => /^(running|queued|pending)$/i.test(status || "");
  const isError = (status) => /err|fail|deny|denied|cancel|expired|interrupted|timed_out|timeout/i.test(status || "");
  const hardErrStatusRe = /deny|denied|cancel|expired|interrupted|timed_out|timeout/i;
  const hardErrTextRe = /timed?\s*out|timeout|permission\s+denied|access\s+denied|forbidden|unauthorized|cancelled|canceled|interrupted|已取消|超时|拒绝|无权限/i;
  const VALID_OUTCOMES = new Set(["ok", "soft_miss", "real_error", "running", "blocked"]);
  function classifyStepOutcome(st) {
    if (!st) return "ok";
    if (VALID_OUTCOMES.has(st.outcome)) return st.outcome;
    if (st.running || isRunning(st.status)) return "running";
    if (String(st.status || "").toLowerCase() === "blocked") return "blocked";
    if (!isError(st.status)) return "ok";
    if (readOnlyProbeActions.has(st.action) && !hardErrStatusRe.test(st.status || "")) {
      const allText = [st.error, st.errorMessage, st.message, st.summary, st.log].filter(Boolean).join("\n");
      if (allText && !hardErrTextRe.test(allText)) {
        const explicitErr = [st.error, st.errorMessage, st.message].filter(Boolean).join("\n");
        const text = explicitErr || String(st.summary || "").trim() || String(st.log || "").trim();
        if (text && softMissRe.test(text)) return "soft_miss";
      }
    }
    return "real_error";
  }
  const parseTsSec = (iso) => {
    const ms = Date.parse(iso || "");
    return Number.isFinite(ms) ? ms / 1000 : 0;
  };
  const timestamp = (st) => Number(st.ts) || parseTsSec(st.createdAt);
  const jobId = (st) => st.jobId || st.jobRef?.jobId
    || /\b(me_\d+_[0-9a-f]{4,12})\b/i.exec([st.summary, st.log].join(" "))?.[1].toLowerCase();

  function groupSteps(steps) {
    const ordered = [...steps].sort((a, b) => timestamp(a) - timestamp(b));
    const turns = [];
    const byJob = new Map();
    for (const st of ordered) {
      if (!isRoot(st)) continue;
      const turn = { first: st, steps: [], jobRef: { ...st.jobRef }, firstPoll: Infinity, lastPoll: 0 };
      turns.push(turn);
      const id = jobId(st);
      if (id) byJob.set(id, turn);
    }
    const attached = new Set();
    for (const st of ordered) {
      if (!isPoll(st) && !isCancel(st)) continue;
      const turn = byJob.get(jobId(st));
      if (!turn) continue;
      attached.add(st);
      turn.steps.push(st);
      for (const [key, value] of Object.entries(st.jobRef || {})) {
        if (value) turn.jobRef[key] = value;
      }
      if (isPoll(st)) {
        const last = timestamp(st);
        const spanSec = Number(st.pollSpanSec) || 0;
        const firstTs = parseTsSec(st.firstCreatedAt) || (last ? last - spanSec : 0);
        if (firstTs > 0) turn.firstPoll = Math.min(turn.firstPoll, firstTs);
        if (last > 0) turn.lastPoll = Math.max(turn.lastPoll, last);
      }
    }
    const ordinarySteps = steps.map((st, idx) => ({ st, idx }))
      .filter(({ st }) => !isRoot(st) && !attached.has(st) && (!isPoll(st) ? (!st.hiddenInSteps && !isHiddenControl(st)) : isError(st.status)));
    return { ordinarySteps, turns };
  }

  function displayEntries(steps, grouped = groupSteps(steps)) {
    const { ordinarySteps, turns } = grouped;
    const indexes = new Map(steps.map((step, index) => [step, index]));
    const ordered = [
      ...ordinarySteps,
      ...turns.map((turn) => ({ st: turn.first, turn, idx: indexes.get(turn.first) })),
    ].sort((a, b) => timestamp(a.st) - timestamp(b.st) || a.idx - b.idx);
    const entries = [];
    for (const entry of ordered) {
      const previous = entries[entries.length - 1];
      if (!entry.turn && canMerge(entry.st) && previous?.items
          && previous.items[0].st.action === entry.st.action
          && (classifyStepOutcome(previous.items[0].st) === "blocked") === (classifyStepOutcome(entry.st) === "blocked")) {
        const groupPid = previous.projectId || "";
        const entryPid = entry.st.projectId || "";
        if (!groupPid || !entryPid || groupPid === entryPid) {
          previous.items.push(entry);
          if (!groupPid && entryPid) previous.projectId = entryPid;
          continue;
        }
      }
      entries.push(!entry.turn && canMerge(entry.st)
        ? { items: [entry], projectId: entry.st.projectId || "" }
        : entry);
    }
    return entries;
  }

  function formatStepMeta(step, { esc, formatTime, omitProject = false, includeSource = false }, extra = []) {
    const [time, ...rest] = [
      formatTime(step.createdAt || ""),
      omitProject ? "" : step.projectId,
      includeSource ? step.source : "",
      ...extra,
    ];
    return [time && `<span>${esc(time)}</span>`, ...rest.filter(Boolean).map((text) => `<span>· ${esc(text)}</span>`)]
      .filter(Boolean).join("");
  }

  function formatShortTime(iso) {
    return window.GBUiCommon?.fmtShortTime ? window.GBUiCommon.fmtShortTime(iso) : "";
  }

  function isNearBottom(el, threshold = 48) {
    if (window.GBUiCommon?.isNearBottom) return window.GBUiCommon.isNearBottom(el, threshold);
    return Boolean(el) && (Number(el.scrollHeight || 0) - Number(el.clientHeight || 0) - Number(el.scrollTop || 0)) <= threshold;
  }

  const pathActions = new Map([
    ["read_project_files", "读取"], ["read_file", "读取"], ["read_lines", "读取"],
    ["apply_patch", "修改"], ["patch_project_files", "修改"],
    ["write_file", "写入"], ["write_project_files", "写入"],
  ]);
  const scopeSeparator = " · ";
  const absolutePath = (path) => /^(?:[A-Z]:[\\/]|\/|\\\\[^\\]+\\[^\\]+)/i.test(path)
    && !/[\r\n"'<>|…]/.test(path);
  const normalizedPath = (path) => path.replace(/\\/g, "/").replace(/\/\.\//g, "/").replace(/\/$/, "");
  const isWindowsPath = (path) => /^(?:[A-Z]:[\\/]|(?:\\\\|\/\/)[^\\/]+[\\/][^\\/]+)/i.test(path);
  const pathCompareKey = (path, base = "") => {
    let norm = normalizedPath(String(path || "").trim()).replace(/^(?:\.\/)+/, "");
    const root = base ? normalizedPath(String(base || "").trim()) : "";
    const win = isWindowsPath(norm) || Boolean(root && isWindowsPath(root));
    if (root) {
      const rootCmp = win ? root.toLowerCase() : root;
      const normCmp = win ? norm.toLowerCase() : norm;
      if (normCmp.startsWith(rootCmp + "/")) norm = norm.slice(root.length + 1);
    }
    return win ? norm.toLowerCase() : norm;
  };
  const buildUniqueSuffixMap = (absKeys) => {
    const suffixMap = new Map(), seenAbs = new Set();
    for (const rawKey of absKeys) {
      if (!rawKey || seenAbs.has(rawKey)) continue;
      seenAbs.add(rawKey);
      const win = isWindowsPath(rawKey), segs = rawKey.split("/");
      for (let i = 1; i < segs.length; i++) {
        const suffix = segs.slice(i).join("/");
        if (!suffix) continue;
        const mapKey = win ? suffix.toLowerCase() : suffix, prev = suffixMap.get(mapKey);
        if (prev === undefined) suffixMap.set(mapKey, rawKey);
        else if (prev !== rawKey) suffixMap.set(mapKey, null);
      }
    }
    return suffixMap;
  };
  const resolveDedupKey = (key, hasBase, suffixMap) => {
    if (!key || hasBase || absolutePath(key) || !suffixMap.size) return key;
    const exact = suffixMap.get(key);
    if (exact !== undefined) return typeof exact === "string" ? exact : key;
    const lower = suffixMap.get(key.toLowerCase());
    return typeof lower === "string" && isWindowsPath(lower) ? lower : key;
  };
  const dedupPathItems = (items, base, merge) => {
    const hasBase = Boolean(base), prepared = [], absKeys = [];
    for (const item of items) {
      const key = pathCompareKey(item.path, base);
      if (!key) continue;
      prepared.push({ item, key });
      if (!hasBase && absolutePath(key)) absKeys.push(key);
    }
    const suffixMap = hasBase ? new Map() : buildUniqueSuffixMap(absKeys), byKey = new Map();
    for (const { item, key } of prepared) {
      const dedupKey = resolveDedupKey(key, hasBase, suffixMap), prev = byKey.get(dedupKey);
      if (!prev) byKey.set(dedupKey, item);
      else if (merge) merge(prev, item);
    }
    return { items: [...byKey.values()], suffixMap };
  };
  function scopePaths(text) {
    const paths = text.split(/,\s+/).map((path) => path.trim());
    return paths.every((path) => absolutePath(path) && !path.includes(scopeSeparator)) ? paths : null;
  }

  function fileRows(paths, base) {
    const files = new Map(paths.map((path) => [normalizedPath(path), path]));
    const parts = [...files.keys()].map((path) => path.split("/"));
    const root = base ? normalizedPath(base) : "";
    let prefix = parts[0].length - 1;
    for (const path of parts) {
      prefix = Math.min(prefix, path.length - 1);
      while (prefix && path.slice(0, prefix).join("/") !== parts[0].slice(0, prefix).join("/")) prefix--;
    }
    return [...files].map(([path, full], index) => {
      const relative = root
        ? (path.startsWith(root + "/") ? path.slice(root.length + 1) : path)
        : parts[index].slice(prefix).join("/");
      const lastSlash = relative.lastIndexOf("/");
      return { full, directory: relative.slice(0, lastSlash + 1), name: relative.slice(lastSlash + 1) };
    });
  }

  const GIT_SUBCMD_ZH = { diff: "查看差异", status: "查看状态", log: "查看日志", show: "查看提交", blame: "查看追溯" };
  const GIT_SUBCMD_EN = { diff: "View diff", status: "View status", log: "View log", show: "View commit", blame: "View blame" };

  function gitSummary(summary, en, projectRoot) {
    const start = /^(?:(?:执行 Git 操作|检查 Git 仓库)|(?:Execute|Run) (?:a )?Git (?:operation|command)|Inspect Git repository)\s*[:：]\s*/i.exec(summary);
    if (!start) return null;
    // JSON strings may contain brackets, quotes and even the scope separator.
    const array = /^\[(?:[^"[\]]|"(?:[^"\\]|\\[\s\S])*")*\]/.exec(summary.slice(start[0].length));
    if (!array) return null;
    let args;
    try { args = JSON.parse(array[0]); } catch { return null; }
    if (!args.length || !args.every((arg) => typeof arg === "string") || !/^[a-z][a-z-]*$/.test(args[0])) return null;
    const suffix = summary.slice(start[0].length + array[0].length);
    const scopes = suffix.startsWith(scopeSeparator) ? scopePaths(suffix.slice(scopeSeparator.length)) : [];
    if (!scopes || (suffix && !scopes.length)) return null;
    const [command, ...operands] = args;
    const cwd = scopes[0] || "";
    const baseRoot = cwd || projectRoot || "";
    const joinRoot = (p) => (absolutePath(p) || !baseRoot ? p
      : baseRoot.replace(/[\\/]$/, "") + (baseRoot.includes("\\") ? "\\" : "/") + p.replace(/^\.[\\/]/, ""));
    if (command === "add") {
      const paths = operands[0] === "--" ? operands.slice(1) : operands;
      if (!cwd || !paths.length || paths.some((path) => !path || path.startsWith("-")
          || /[\r\n*?[\]…]/.test(path) || /(^|[\\/])\.\.?([\\/]|$)/.test(path.replace(/^\.[\\/]/, "")))) return null;
      const fullPaths = paths.map(joinRoot);
      const scopedFiles = new Map(scopes.slice(1).map((path) => [normalizedPath(path), path]));
      const represented = new Set(fullPaths.map(normalizedPath));
      if ([...scopedFiles.keys()].some((path) => !represented.has(path))) return null;
      const rows = fileRows(fullPaths.map((path) => scopedFiles.get(normalizedPath(path)) || path), cwd);
      return { title: `git add · ${en ? rows.length + (rows.length === 1 ? " file" : " files") : rows.length + " 个文件"}`, cwd, rows };
    }
    if (command === "commit" && operands.length === 2 && operands[0] === "-m" && scopes.length <= 1) {
      return { title: "git commit", cwd, message: operands[1] };
    }
    const dashIdx = operands.indexOf("--");
    const argPaths = dashIdx >= 0
      ? operands.slice(dashIdx + 1).filter((p) => p && !p.startsWith("-"))
      : (command === "blame" ? operands.filter((p) => p && !p.startsWith("-") && /[\\/.]/.test(p)) : []);
    const seenFiles = new Set();
    const rawFiles = [];
    for (const p of [...scopes.slice(1), ...argPaths.map(joinRoot)]) {
      const key = normalizedPath(p);
      if (!key || seenFiles.has(key)) continue;
      seenFiles.add(key);
      rawFiles.push(p);
    }
    const rows = rawFiles.length ? fileRows(rawFiles, baseRoot) : [];
    const subLabel = en ? GIT_SUBCMD_EN[command] : GIT_SUBCMD_ZH[command];
    const title = subLabel
      ? `${subLabel}${rows.length ? ` · ${en ? rows.length + (rows.length === 1 ? " file" : " files") : rows.length + " 个文件"}` : ""}`
      : ["git", ...args.map((arg) => /^[\w./:@+-]+$/.test(arg) ? arg : JSON.stringify(arg))].join(" ");
    return rows.length ? { title, cwd, rows } : { title, cwd };
  }

  const GIT_COMMIT_TYPE_ZH = { feat: "新功能", fix: "修复", perf: "性能", refactor: "重构", docs: "文档", style: "样式", test: "测试", chore: "杂项", build: "构建", ci: "集成", revert: "回退" };
  function gitShipCommitTag(msg, en) {
    const clean = String(msg || "").trim();
    if (!clean) return "";
    if (en) return ` (${clean.length > 28 ? `${clean.slice(0, 28)}…` : clean})`;
    const zh = (s) => (s.length > 20 ? `${s.slice(0, 20)}…` : s);
    const conv = /^([a-z]+(?:\/[a-z]+)*)(?:\([^)]*\))?!?\s*[:：]\s*(.*)$/i.exec(clean);
    if (!conv) return /[\u4e00-\u9fff]/.test(clean) ? `（${zh(clean)}）` : "";
    const sub = (conv[2] || "").trim();
    if (/[\u4e00-\u9fff]/.test(sub)) return `（${zh(sub)}）`;
    const ts = conv[1].toLowerCase().split("/").map((t) => GIT_COMMIT_TYPE_ZH[t]).filter((v, i, a) => v && a.indexOf(v) === i);
    return ts.length ? `（${ts.length === 2 ? ts.join("与") : ts.join("/")}）` : "";
  }

  function gitShipSummary(summary, projectRoot, en) {
    const split = summary.lastIndexOf(scopeSeparator);
    const maybePaths = split > 0 ? scopePaths(summary.slice(split + scopeSeparator.length)) : null;
    const body = maybePaths ? summary.slice(0, split).trim() : summary.trim();
    const rawPaths = maybePaths || [];
    const rootNorm = projectRoot ? normalizedPath(projectRoot) : "";
    let cwd = "";
    let files = rawPaths;
    if (rawPaths.length >= 2) {
      const firstNorm = normalizedPath(rawPaths[0]);
      if (rawPaths.slice(1).every((p) => normalizedPath(p).startsWith(firstNorm + "/"))) {
        cwd = rawPaths[0];
        files = rawPaths.slice(1);
      }
    } else if (rawPaths.length === 1 && rootNorm && normalizedPath(rawPaths[0]) === rootNorm) {
      cwd = rawPaths[0];
      files = [];
    }
    const excludeNorm = normalizedPath(cwd || projectRoot || "");
    if (excludeNorm) files = files.filter((p) => normalizedPath(p) !== excludeNorm);
    const rows = files.length ? fileRows(files, cwd || projectRoot) : [];
    const m = /^git_ship\s*\((commit\+push|commit)\)\s*·\s*(\d+)\s*(?:个)?文件(?:\s*(?:→|->)\s*([^·]+?))?(?:\s*·\s*(.+))?$/i.exec(body);
    if (m) {
      const isPush = m[1].toLowerCase().includes("push");
      const count = rows.length || Number(m[2]) || 0;
      const dest = (m[3] || "").trim();
      const msgTag = gitShipCommitTag(m[4], en);
      const title = en
        ? `${isPush ? "Commit & push" : "Commit"} ${count} ${count === 1 ? "file" : "files"}${dest ? ` → ${dest}` : ""}${msgTag}`
        : `${isPush ? "提交并推送" : "提交"} ${count} 个文件${dest ? ` → ${dest}` : ""}${msgTag}`;
      return { title, rows };
    }
    return rows.length ? { title: body, rows } : null;
  }

  function compactErrorSummary(step, en) {
    const summary = step.summary;
    if (/batch patch validation failed|patch validation failed/i.test(summary)) {
      const nl = summary.indexOf("\n");
      const detail = nl >= 0 ? summary.slice(nl + 1) : summary;
      const locMatch = /(?:^|[\s"'/\\(\[])([A-Za-z0-9_.-]+\.[A-Za-z0-9]{1,8}(?::\d+)?)/m.exec(detail);
      const loc = locMatch ? locMatch[1] : "";
      const reason = /not found|no match|mismatch|context|hunk|does not match/i.test(summary)
        ? (en ? "context mismatch" : "上下文不匹配")
        : /ambiguous|multiple/i.test(summary)
          ? (en ? "ambiguous match" : "匹配不唯一")
          : (en ? "validation failed" : "校验失败");
      const unwritten = /nothing was written/i.test(summary) ? (en ? ", nothing written" : "，未写入") : "";
      const inner = `${loc ? `${loc} ` : ""}${reason}${unwritten}`;
      return { title: en ? `Patch validation failed (${inner})` : `补丁校验未通过（${inner}）` };
    }
    if (isError(step.status) && summary.length > 100 && /\b(?:Error|Exception|Failed|Traceback|PermissionError|ValueError)\b/i.test(summary)) {
      const firstLine = summary.split(/\r?\n/).map((line) => line.trim()).find(Boolean) || "";
      const clipped = firstLine.length > 72 ? `${firstLine.slice(0, 72)}…` : firstLine;
      return { title: en ? `Failed: ${clipped}` : `执行失败：${clipped}` };
    }
    return null;
  }

  function compactCommandSummary(command, cwd, en) {
    const isLong = command.length > 100 || (/\$env:/i.test(command) && command.length > 60) || command.split(/\r?\n/).length > 3;
    if (!isLong) return cwd ? { command, cwd } : { command };
    const title = /\b(?:unittest|pytest|node\s+--test|ruff|check_arch_guard|npm\s+test|vitest|jest)\b/i.test(command)
      ? (en ? "Run verification command" : "执行验证命令")
      : /\bgit\b/i.test(command)
        ? (en ? "Run Git command" : "执行 Git 命令")
        : /\$env:|pwsh|powershell/i.test(command)
          ? (en ? "Run PowerShell command" : "执行 PowerShell 命令")
          : (en ? "Run command" : "执行命令");
    return cwd ? { title, cwd } : { title };
  }

  function structuredSummary(step, en) {
    const summary = step.summary;
    if (typeof summary !== "string" || !summary.trim()) return null;
    if (step.action === "git_exec" || step.action === "git_read") return gitSummary(summary, en, step.projectRoot);
    if (step.action === "git_ship") return gitShipSummary(summary, step.projectRoot, en);
    const errCompact = compactErrorSummary(step, en);
    if (errCompact) return errCompact;
    if (step.action === "project_inspect") {
      const split = summary.lastIndexOf(scopeSeparator);
      const paths = split > 0 ? scopePaths(summary.slice(split + scopeSeparator.length)) : null;
      const body = paths ? summary.slice(0, split) : summary;
      const groups = body.split("；").map((section) => /^(读|符|搜|列|纲) (.+)$/.exec(section));
      if (!groups.every(Boolean)) return null;
      const labels = en
        ? { 读: "Read", 符: "Symbol", 搜: "Search", 列: "Directories", 纲: "Outline" }
        : { 读: "读", 符: "符号", 搜: "搜", 列: "列目录", 纲: "大纲" };
      const hasFileReads = groups.some(([, kind]) => kind === "读" || kind === "纲" || kind === "符");
      const fileChipRows = hasFileReads && paths?.length ? fileRows(paths, step.projectRoot) : [];
      const probeRows = groups
        .filter(([, kind]) => !(fileChipRows.length && (kind === "读" || kind === "纲")))
        .map(([, kind, text]) => ({ label: labels[kind], items: text.split("、") }));
      if (fileChipRows.length) {
        const title = en
          ? `Read ${fileChipRows.length} ${fileChipRows.length === 1 ? "file" : "files"}`
          : `读取 ${fileChipRows.length} 个文件`;
        return { title: probeRows.length ? "" : title, probeRows, rows: fileChipRows };
      }
      return { rows: probeRows };
    }
    if (step.action === "run_command" || step.action === "run_checks") {
      const split = summary.lastIndexOf(scopeSeparator);
      if (split === -1) return compactCommandSummary(summary, "", en);
      const cwd = summary.slice(split + scopeSeparator.length);
      return split > 0 && absolutePath(cwd) ? compactCommandSummary(summary.slice(0, split), cwd, en) : null;
    }
    if (!pathActions.has(step.action)) return null;
    const split = summary.indexOf(scopeSeparator);
    const paths = scopePaths(split < 0 ? summary : summary.slice(split + scopeSeparator.length));
    if (!paths) return null;
    const rows = fileRows(paths, step.projectRoot);
    const verb = pathActions.get(step.action);
    const english = { 读取: "Read", 修改: "Edit", 写入: "Write" };
    return { title: en ? `${english[verb]} ${rows.length} ${rows.length === 1 ? "file" : "files"}`
      : `${verb} ${rows.length} 个文件`, rows };
  }

  function stepRawAttrs(step, esc) {
    if (!step?.summary) return "";
    return ` data-raw-summary="${esc(step.summary)}"${step.action ? ` data-raw-action="${esc(step.action)}"` : ""}`;
  }

  function renderSummary(step, esc, en) {
    const view = structuredSummary(step, en);
    if (!view) return step.summary ? `<div class="td-ops-summary"${stepRawAttrs(step, esc)}>${esc(step.summary)}</div>` : "";
    const rows = view.rows || [];
    const sep = en ? ", " : "、";
    const colon = en ? ": " : "：";
    const renderRows = (entries) => entries.map((row) => row.full
      ? `<li title="${esc(row.full)}"><strong>${esc(row.name)}</strong></li>`
      : `<li class="td-summary-probe-row">${esc(row.label + colon + row.items.join(sep))}</li>`).join("");
    const probeRows = view.probeRows || [];
    const hasHeading = Boolean(view.title || view.command || view.cwd);
    const rawAttr = stepRawAttrs(step, esc);
    if (!hasHeading && !probeRows.length) {
      return `<div class="td-structured-summary" data-log-lang="${en ? "en" : "zh"}"${rawAttr}>${rows.length ? `<ul class="td-summary-rows td-summary-heading">${renderRows(rows)}</ul>` : ""}</div>`;
    }
    if (!hasHeading && probeRows.length) {
      return `<div class="td-structured-summary" data-log-lang="${en ? "en" : "zh"}"${rawAttr}>
        <ul class="td-summary-rows td-summary-heading">${renderRows(probeRows)}</ul>
        ${rows.length ? `<ul class="td-summary-rows">${renderRows(rows)}</ul>` : ""}
      </div>`;
    }
    const headingInner = view.command
      ? `${view.cwd ? `<span class="td-summary-cwd" title="${esc(view.cwd)}">${esc(view.cwd)}</span>` : ""}
        <pre class="td-summary-command"><code>${esc(view.command)}</code></pre>`
      : `${view.title ? `<strong>${esc(view.title)}</strong>` : ""}
        ${view.cwd ? `<span class="td-summary-cwd" title="${esc(view.cwd)}">${esc(view.cwd)}</span>` : ""}`;
    const rowsHtml = rows.length ? `<ul class="td-summary-rows">${renderRows(rows)}</ul>` : "";
    return `<div class="td-structured-summary" data-log-lang="${en ? "en" : "zh"}"${rawAttr}>
      <div class="td-summary-heading">${headingInner}</div>
      ${view.message !== undefined ? `<div class="td-ops-summary">${esc(view.message)}</div>` : ""}
      ${rowsHtml}
    </div>`;
  }

  function stepContent(step, esc, lang) {
    const en = lang === "en";
    const summary = renderSummary(step, esc, en);
    const pills = Array.isArray(step?.paths) && step.paths.length
      ? `<div class="td-file-pill-row">${fileRows(step.paths, step.projectRoot).map((row) =>
        `<span class="td-file-pill" title="${esc(row.full)}"><span>${esc(row.name)}</span></span>`
      ).join("")}</div>`
      : "";
    const exitBadge = Number.isInteger(step?.exitCode)
      ? `<div class="td-ops-meta"><span class="pill${step.exitCode === 0 ? " ok" : " warn"}">${esc(en ? `exit ${step.exitCode}` : `退出码 ${step.exitCode}`)}</span></div>`
      : "";
    return summary + pills + exitBadge + (step?.log ? `<pre class="td-ops-log">${esc(step.log)}</pre>` : "");
  }

  function turnStatus(first, ref) {
    return first.jobStatus && !isRunning(first.jobStatus)
      ? first.jobStatus
      : ref.status || first.jobStatus || first.status;
  }

  function turnModel(first, ref, lang) {
    const nonAuto = (v) => (v && String(v).trim().toLowerCase() !== "auto" ? v : "");
    return window.formatModelLabel({
      model: nonAuto(first.model) || nonAuto(ref.model) || first.model || ref.model,
      effort: nonAuto(first.effort) || nonAuto(ref.effort) || first.effort || ref.effort,
      engine: first.engine || ref.engine, lang: lang === "zh" ? "zh-CN" : lang,
    });
  }

  const uiCommon = (typeof window !== "undefined" && window.GBUiCommon) || {};
  const fmtTok = uiCommon.fmtTok || ((n) => String(Math.round(Number(n) || 0)));
  const fmtTokDetail = uiCommon.fmtTokDetail || (() => "");
  const fmtQuota = uiCommon.fmtQuota || (() => "");

  function splitModeratorTake(raw) {
    const text = String(raw || "");
    const m = /^\[\[GEMINI_TAKE\]\]\r?\n([\s\S]*?)\r?\n\[\[\/GEMINI_TAKE\]\]\r?\n?([\s\S]*)$/.exec(text);
    if (!m) return { take: "", prompt: text };
    return { take: m[1].trim(), prompt: m[2].trim() };
  }

  function formatReviewBadge(turn, { en = false } = {}) {
    const first = turn?.first || turn || {};
    const ref = turn?.jobRef || first.jobRef || {};
    const review = (first.uiReview && typeof first.uiReview === "object" && !Array.isArray(first.uiReview))
      ? first.uiReview
      : (ref.uiReview && typeof ref.uiReview === "object" && !Array.isArray(ref.uiReview) ? ref.uiReview : null);
    if (!review) return null;
    const verdict = String(review.verdict || "").trim().toLowerCase();
    if (verdict !== "pass" && verdict !== "issues") return null;
    const p0 = Math.max(0, Number.parseInt(review.p0, 10) || 0);
    const p1 = Math.max(0, Number.parseInt(review.p1, 10) || 0);
    const p2 = Math.max(0, Number.parseInt(review.p2, 10) || 0);
    const totalIssues = p0 + p1 + p2;
    if (verdict === "issues" || totalIssues > 0) {
      const counts = { P0: p0, P1: p1, P2: p2 };
      const parts = ["P0", "P1", "P2"]
        .filter((k) => counts[k] > 0)
        .map((k) => (en ? `${counts[k]} ${k}` : `${counts[k]} 个 ${k}`));
      return {
        kind: "issues",
        label: parts.length
          ? (en ? `Found ${parts.join(" · ")}` : `发现 ${parts.join(" · ")}`)
          : (en ? "Issues found" : "发现问题"),
        counts,
      };
    }
    if (verdict === "pass") {
      return {
        kind: "pass",
        label: en ? "Review passed" : "审核通过",
        counts: { P0: 0, P1: 0, P2: 0 },
      };
    }
    return null;
  }

  const SUBSTEP_ACTION_LABELS = {
    read_file: { zh: "读取文件", en: "Read file" },
    search_files: { zh: "搜索文件", en: "Search files" },
    edit_file: { zh: "修改文件", en: "Edit file" },
    run_command: { zh: "运行命令", en: "Run command" },
    list_directory: { zh: "列出目录", en: "List directory" },
    search_web: { zh: "检索网页", en: "Web search" },
    tool: { zh: "调用工具", en: "Tool" },
  };

  function render(steps, options) {
    const { ordinarySteps, turns } = groupSteps(steps);
    const { lang, esc, formatTime, formatAction: rawFormatAction, formatStatus, usage, renderStep } = options;
    const en = lang === "en";
    const formatAction = (act) => {
      const k = String(act || "").trim();
      const mapped = SUBSTEP_ACTION_LABELS[k];
      const base = rawFormatAction ? rawFormatAction(act) : "";
      if (mapped && (!base || base === k || base === "本地操作")) return en ? mapped.en : mapped.zh;
      return base || (mapped ? (en ? mapped.en : mapped.zh) : k || (en ? "tool" : "本地操作"));
    };
    const labelLang = en ? "en" : "zh";
    const avatar = (kind, label) => {
      const src = avatarSrc[kind];
      if (!src) {
        return `<span class="td-chat-avatar td-chat-avatar-neutral" title="${esc(label)}"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 8v4l2.5 2.5"/></svg></span>`;
      }
      return `<span class="td-chat-avatar td-chat-avatar-${kind}" title="${esc(label)}"><img class="td-chat-avatar-img" src="${src}" alt="${esc(label)}" /></span>`;
    };
    const avatarWithTime = (kind, label, timeIso) => {
      const av = avatar(kind, label);
      if (!options.unifiedStream) return av;
      const shortT = formatShortTime(timeIso);
      if (!shortT) return av;
      return `<div class="td-chat-avatar-col">${av}<span class="td-avatar-time" title="${esc(formatTime(timeIso))}">${esc(shortT)}</span></div>`;
    };
    const turnTitle = (step) => [formatAction(step.action), formatTime(step.createdAt || "")]
      .filter(Boolean).join(" · ");
    const groupExpansion = readExpansion();
    const rawExpansion = readReplyRawExpansion();
    const verifyExpansion = readVerifyFoldExpansion();
    const diffLookupCache = new Map();
    const getDiffStatusLookup = (base = "") => {
      const normBase = base ? normalizedPath(base) : "";
      const cacheKey = normBase ? (isWindowsPath(normBase) ? normBase.toLowerCase() : normBase) : "";
      if (diffLookupCache.has(cacheKey)) return diffLookupCache.get(cacheKey);
      const hasBase = Boolean(base), exactMap = new Map(), relLowerMap = new Map(), absKeys = [];
      for (const d of (options.diffs || [])) {
        const raw = String(d.path || d.name || "").trim();
        const key = raw ? pathCompareKey(raw, base) : "";
        if (!key) continue;
        const st = String(d.status || "").toLowerCase();
        exactMap.set(key, st);
        if (!hasBase) {
          if (absolutePath(key)) absKeys.push(key);
          else {
            const lk = key.toLowerCase(), prev = relLowerMap.get(lk);
            if (prev === undefined) relLowerMap.set(lk, st);
            else if (prev !== st) relLowerMap.set(lk, null);
          }
        }
      }
      const suffixMap = hasBase ? new Map() : buildUniqueSuffixMap(absKeys);
      const lookup = (full, bubbleSuffixMap = null) => {
        const key = pathCompareKey(full, base);
        if (!key) return "";
        if (exactMap.has(key)) return exactMap.get(key);
        if (!hasBase) {
          if (!absolutePath(key)) {
            const absKey = resolveDedupKey(key, false, suffixMap);
            if (absKey !== key && exactMap.has(absKey)) return exactMap.get(absKey);
          } else {
            const win = isWindowsPath(key), segs = key.split("/");
            let matched = "";
            for (let i = 1; i < segs.length; i++) {
              const suf = segs.slice(i).join("/"), lk = win ? suf.toLowerCase() : suf;
              if (bubbleSuffixMap && bubbleSuffixMap.get(lk) !== key) continue;
              const hit = win ? relLowerMap.get(lk) : exactMap.get(suf);
              if (typeof hit === "string") {
                if (matched) return "";
                matched = hit;
              }
            }
            if (matched) return matched;
          }
        }
        return "";
      };
      diffLookupCache.set(cacheKey, lookup);
      return lookup;
    };
    const normalizeText = (text) => String(text || "").replace(/\r\n/g, "\n").replace(/\s+/g, " ").trim();
    const isDuplicatePrompt = (curPrompt, curSummary, curTs, curEngine, prev) => {
      const hasTs = curTs > 0 && prev.ts > 0;
      if (hasTs && Math.abs(curTs - prev.ts) > 180) return false;
      if (curPrompt && prev.normPrompt && curPrompt === prev.normPrompt) return true;
      if (!hasTs) return false;
      const diffEngine = Boolean(curEngine && prev.engine && curEngine !== prev.engine);
      if (diffEngine && curSummary && prev.normSummary && curSummary === prev.normSummary) return true;
      if (!curPrompt || !prev.normPrompt) return false;
      const minLen = Math.min(curPrompt.length, prev.normPrompt.length);
      return minLen >= 40 && (curPrompt.includes(prev.normPrompt) || prev.normPrompt.includes(curPrompt));
    };
    const renderStepCardsBlock = (stepList, keyPrefix) => {
      if (!renderStep || !options.unifiedStream) {
        return `<div class="td-chat-text td-chat-raw-body">${stepList.map((s) => `<div>• ${esc([formatAction(s.action), s.summary].filter(Boolean).join(" · "))}</div>`).join("")}</div>`;
      }
      const entriesForSub = displayEntries(stepList);
      return `<div class="td-ops-list td-bubble-step-list">${entriesForSub.map(({ st, items }, idx) => {
        if (!items || items.length === 1) return renderStep(st || items[0].st, idx);
        const firstSt = items[0].st;
        const title = formatAction(firstSt.action);
        const count = en ? `${items.length} times` : `${items.length} 次`;
        const gKey = firstSt.callId || firstSt.id || `${keyPrefix}:${firstSt.createdAt}:${idx}`;
        const turnKey = `group:${gKey}`;
        const isGroupOpen = groupExpansion.get(turnKey) === true;
        const hasRun = items.some(({ st: x }) => classifyStepOutcome(x) === "running");
        const realErrs = items.filter(({ st: x }) => classifyStepOutcome(x) === "real_error").length;
        const blocked = classifyStepOutcome(firstSt) === "blocked";
        const gIcon = hasRun ? "🔄" : realErrs > 0 ? "⚠️" : blocked ? "ℹ️" : "✅";
        const gPill = hasRun || blocked
          ? `<span class="pill info">${esc(formatStatus(blocked ? "blocked" : "running"))}</span>`
          : realErrs > 0
            ? `<span class="pill warn">${esc(formatStatus("error"))}</span>`
            : `<span class="pill ok">${esc(formatStatus("ok"))}</span>`;
        const eBadge = realErrs > 0
          ? `<span class="td-group-err-badge">${en ? `${realErrs} ${realErrs === 1 ? "error" : "errors"}` : `含 ${realErrs} 项异常`}</span>`
          : "";
        return `<details class="td-section-card td-step-group" data-turn-key="${esc(turnKey)}"${isGroupOpen ? " open" : ""}>
          <summary class="td-fold-summary">
            <span class="td-ops-head">
              <span class="td-ops-head-left">${caret}<span class="td-ops-idx">#${idx + 1}</span><span>${gIcon}</span><strong>${esc(title)}</strong><span class="td-ops-meta td-ops-inline-time">${formatStepMeta(items[items.length - 1].st, options)}</span>${eBadge}</span>
              ${gPill}
            </span>
            <span class="td-ops-summary td-fold-description">${esc(`${title} ${count}`)}</span>
          </summary>
          <div class="td-ops-list">${items.map(({ st: x }) => {
            const oc = classifyStepOutcome(x);
            const ci = oc === "running" ? "🔄" : oc === "real_error" ? "⚠️" : blocked || oc === "soft_miss" ? "ℹ️" : "✅";
            const cp = blocked || oc === "running" ? "info" : oc === "real_error" ? "warn" : oc === "soft_miss" ? "" : "ok";
            const cs = blocked ? "blocked" : x.status || (x.running ? "running" : "ok");
            return `<div class="td-ops-step td-merged-step"${stepRawAttrs(x, esc)}>
              <div class="td-ops-head">
                <div class="td-ops-meta"><span>${ci}</span>${formatStepMeta(x, options)}</div>
                <span class="pill${cp ? ` ${cp}` : ""}">${esc(formatStatus(cs))}</span>
              </div>
              <div>${stepContent(x, esc, lang)}</div>
            </div>`;
          }).join("")}</div>
        </details>`;
      }).join("")}</div>`;
    };
    const formatGuardNotice = (rawText, { en: isEn }) => {
      const text = String(rawText || "").trim();
      if (!text) return null;
      const cleaned = text.replace(/^Error executing tool\s+(?:agent_delegate|agent_consult)\s*:\s*/i, "").trim();
      const isGuard = /^\[Delegate Guard\]/i.test(cleaned);
      if (!cleaned || (!isGuard && cleaned === text)) return null;
      const body = cleaned.replace(/^\[Delegate Guard\]\s*/i, "").trim();
      let m = body.match(/文件数\s*(\d+)\s*超过上限\s*(\d+)/);
      if (m) return { badge: isEn ? "Dispatch Guard" : "派发保护", body: isEn ? `${m[1]} files exceed the single-dispatch limit (${m[2]}). Guard triggered to prevent overload — please split into smaller batches.` : `本次涉及 ${m[1]} 个文件，已超过单次派发上限（${m[2]} 个），触发派发保护，建议拆分为小批次执行。` };
      m = body.match(/prompt\s*字符数\s*(\d+)\s*超过上限\s*(\d+)/i);
      if (m) return { badge: isEn ? "Dispatch Guard" : "派发保护", body: isEn ? `Prompt length (${m[1]} chars) exceeds the limit (${m[2]}). Guard triggered — please shorten or split into batches.` : `本次指令共 ${m[1]} 字，已超过单次上限（${m[2]} 字），触发派发保护，建议精简描述或分批派发。` };
      m = body.match(/路径越界[:：]\s*(.+)/);
      if (m) return { badge: isEn ? "Path Guard" : "安全边界保护", body: isEn ? `Detected path outside project root (${m[1]}). Guard triggered and dispatch was blocked.` : `检测到项目目录外的路径（${m[1]}），已触发安全边界保护，本次派发未执行。` };
      return { badge: isGuard ? (isEn ? "Dispatch Guard" : "派发保护") : (isEn ? "Not Dispatched" : "派发未执行"), body: body || cleaned };
    };
    const renderTurn = ({ first, steps: entries, jobRef: ref, firstPoll, lastPoll }, { suppressRequest = false, suppressTake = false, recipients = null } = {}) => {
      const inferEngineFromSummary = (s) => {
        const text = String(s || "").trim();
        if (/^\[AGY\b/i.test(text)) return "agy";
        if (/^\[Codex\b/i.test(text)) return "codex";
        if (/^\[Gemini Web\b/i.test(text)) return "gemini_web";
        if (/^\[Copilot Web\b/i.test(text)) return "copilot_web";
        return "";
      };
      const engine = first.engine || ref.engine || inferEngineFromSummary(first.summary) || "";
      const engineKey = engine === "agy" ? "agy" : isGeminiWebEngine(engine) ? "gemini" : engine === "codex" ? "codex" : engine === "copilot_web" ? "copilot_web" : "neutral";
      const engineName = engineLabel(engine) || (en ? "Engine" : "引擎");
      const status = turnStatus(first, ref);
      const running = isRunning(status);
      const error = isError(status);
      const pillClass = running ? "info" : error ? "warn" : "ok";
      const statusText = formatStatus(status);
      const headerName = turnModel(first, ref, lang) || engineName;
      const rawPrompt = first.promptPreview || ref.promptPreview || stripEngineBadgePrefix(first.summary);
      const { take, prompt } = splitModeratorTake(rawPrompt);
      const reply = cleanReply(first.responsePreview || ref.summaryPreview || first.log) || statusText;
      const uiSummary = String(first.uiSummary || ref.uiSummary || "").trim();
      const uiSummaryStatus = String(first.uiSummaryStatus || ref.uiSummaryStatus || "").trim();
      const hasUiSummary = !running && Boolean(uiSummary) && (uiSummaryStatus === "ready" || Boolean(uiSummary));
      const promptUiSummary = String(first.promptUiSummary || ref.promptUiSummary || "").trim();
      const promptUiSummaryStatus = String(first.promptUiSummaryStatus || ref.promptUiSummaryStatus || "").trim();
      const hasPromptUiSummary = Boolean(prompt && promptUiSummary) && (promptUiSummaryStatus === "ready" || Boolean(promptUiSummary));
      const takeUiSummary = String(first.takeUiSummary || ref.takeUiSummary || "").trim();
      const takeUiSummaryStatus = String(first.takeUiSummaryStatus || ref.takeUiSummaryStatus || "").trim();
      const hasTakeUiSummary = Boolean(take && takeUiSummary) && (takeUiSummaryStatus === "ready" || Boolean(takeUiSummary));
      const rawKey = jobId(first) || first.callId || first.id || `${first.createdAt || ""}:${engineKey}:h_${fnv1a32Hex(prompt)}`;
      const promptRawKey = `prompt:${rawKey}`;
      const takeRawKey = `take:${rawKey}`;
      const subStepsRawKey = `substeps:${rawKey}`;
      const subSteps = Array.isArray(first.subSteps) && first.subSteps.length
        ? first.subSteps
        : (Array.isArray(ref.subSteps) ? ref.subSteps : []);
      const renderSummaryFold = (summaryText, rawText, foldKey, isOpen, { showBadge = true, pairedSubSteps = null, rawExtraHtml = "" } = {}) => {
        const subBtnHtml = pairedSubSteps
          ? `<button type="button" class="td-chat-raw-toggle" aria-expanded="${pairedSubSteps.isOpen ? "true" : "false"}" data-reply-raw-key="${esc(pairedSubSteps.key)}"${pairedSubSteps.running ? ' data-substeps-running="1"' : ""}>
                ${caret}
                <span class="td-chat-raw-label-closed">${esc(pairedSubSteps.closedLabel)}</span>
                <span class="td-chat-raw-label-open">${esc(pairedSubSteps.openLabel)}</span>
              </button>`
          : "";
        const subPanelHtml = pairedSubSteps
          ? `<div class="td-chat-fold-panel td-chat-substeps" data-fold-panel-key="${esc(pairedSubSteps.key)}"${pairedSubSteps.isOpen ? "" : " hidden"}>
              ${pairedSubSteps.bodyHtml}
            </div>`
          : "";
        const foldsHtml = `<div class="td-chat-fold-pair">
            <div class="td-chat-fold-bar">
              <button type="button" class="td-chat-raw-toggle" aria-expanded="${isOpen ? "true" : "false"}" data-reply-raw-key="${esc(foldKey)}">
                ${caret}
                <span class="td-chat-raw-label-closed">${en ? "Expand original" : "展开原文"}</span>
                <span class="td-chat-raw-label-open">${en ? "Collapse original" : "收起原文"}</span>
              </button>
              ${subBtnHtml}
            </div>
            <div class="td-chat-fold-panel" data-fold-panel-key="${esc(foldKey)}"${isOpen ? "" : " hidden"}>
              <div class="td-chat-text td-chat-raw-body">${esc(rawText)}</div>${rawExtraHtml}
            </div>
            ${subPanelHtml}
          </div>`;
        const headHtml = showBadge
          ? `<div class="td-chat-summary-head">
              <span class="td-chat-summary-badge"><span class="td-chat-pill-icon" aria-hidden="true">${statusIcons.ai}</span><span>${en ? "AI Summary" : "AI 总结"}</span></span>
            </div>`
          : "";
        return `<div class="td-chat-summary-block">
            ${headHtml}
            <div class="td-chat-text td-chat-summary-text">${esc(summaryText)}</div>
          </div>
          ${foldsHtml}`;
      };
      const hasStoredSubSteps = Boolean(rawExpansion && rawExpansion.has(subStepsRawKey));
      const subStepsOpen = hasStoredSubSteps ? rawExpansion.get(subStepsRawKey) === true : false;
      const isExecEngine = engineKey === "agy" || engineKey === "codex";
      const subStepsClosedLabel = en
        ? `Expand steps (${subSteps.length})`
        : `${isExecEngine ? "展开执行过程" : "展开调查过程"}（${subSteps.length} 步）`;
      const subStepsOpenLabel = en
        ? `Collapse steps (${subSteps.length})`
        : `${isExecEngine ? "收起执行过程" : "收起调查过程"}（${subSteps.length} 步）`;
      const subStepsBodyHtml = subSteps.length ? renderStepCardsBlock(subSteps, "sub") : "";
      const pairedSubSteps = subSteps.length
        ? { key: subStepsRawKey, isOpen: subStepsOpen, running, closedLabel: subStepsClosedLabel, openLabel: subStepsOpenLabel, bodyHtml: subStepsBodyHtml }
        : null;
      const subStepsHtml = subSteps.length
        ? `<div class="td-chat-fold-pair">
            <div class="td-chat-fold-bar">
              <button type="button" class="td-chat-raw-toggle" aria-expanded="${subStepsOpen ? "true" : "false"}" data-reply-raw-key="${esc(subStepsRawKey)}"${running ? ' data-substeps-running="1"' : ""}>
                ${caret}
                <span class="td-chat-raw-label-closed">${esc(subStepsClosedLabel)}</span>
                <span class="td-chat-raw-label-open">${esc(subStepsOpenLabel)}</span>
              </button>
            </div>
            <div class="td-chat-fold-panel td-chat-substeps" data-fold-panel-key="${esc(subStepsRawKey)}"${subStepsOpen ? "" : " hidden"}>
              ${subStepsBodyHtml}
            </div>
          </div>`
        : "";
      const guardNotice = (error && !jobId(first)) ? (formatGuardNotice(prompt || rawPrompt, { en }) || formatGuardNotice(first.log, { en })) : null;
      const reqBodyHtml = guardNotice
        ? `<div class="td-chat-head td-chat-meta"><strong>${en ? "Gemini · Dispatch Notice" : "Gemini · 派发提示"}</strong><span class="pill warn">${esc(guardNotice.badge)}</span></div><div class="td-chat-text">${esc(guardNotice.body)}</div>`
        : !prompt
          ? ""
          : hasPromptUiSummary
            ? renderSummaryFold(promptUiSummary, prompt, promptRawKey, rawExpansion.get(promptRawKey) === true, { showBadge: false })
            : `<div class="td-chat-text">${esc(prompt)}</div>`;
      const reviewBadge = formatReviewBadge({ first, steps: entries, jobRef: ref }, { en });
      const primaryStatusHtml = (!running && !error && reviewBadge)
        ? (() => {
            const iconSvg = hasUiSummary
              ? (reviewBadge.kind === "pass" ? statusIcons.aiPass : statusIcons.aiIssues)
              : (reviewBadge.kind === "pass" ? statusIcons.pass : statusIcons.issues);
            const tip = hasUiSummary
              ? (en ? `AI Summary · ${reviewBadge.label}` : `AI 总结 · ${reviewBadge.label}`)
              : reviewBadge.label;
            return `<span class="td-chat-review-status td-chat-review-${esc(reviewBadge.kind)}" title="${esc(tip)}"><span class="td-chat-pill-icon" aria-hidden="true">${iconSvg}</span><span>${esc(reviewBadge.label)}</span></span>`;
          })()
        : (!running && !error && hasUiSummary)
          ? `<span class="pill ${pillClass} td-chat-ai-status" title="${esc(en ? "AI Summary" : "AI 总结")}"><span class="td-chat-pill-icon" aria-hidden="true">${statusIcons.ai}</span><span>${esc(statusText)}</span></span>`
          : `<span class="pill ${pillClass}">${esc(statusText)}</span>`;
      const { body: replyDisplay, rawDiff: embeddedRawDiff } = running ? { body: reply, rawDiff: "" } : splitEmbeddedRawDiff(reply);
      const rawDiffKey = `rawdiff:${rawKey}`;
      const rawDiffOpen = Boolean(rawExpansion && rawExpansion.get(rawDiffKey) === true);
      const rawDiffHtml = embeddedRawDiff
        ? `<div class="td-chat-fold-pair"><div class="td-chat-fold-bar"><button type="button" class="td-chat-raw-toggle" aria-expanded="${rawDiffOpen ? "true" : "false"}" data-reply-raw-key="${esc(rawDiffKey)}">${caret}<span class="td-chat-raw-label-closed">${en ? "Expand raw diff" : "展开历史 Diff"}</span><span class="td-chat-raw-label-open">${en ? "Collapse raw diff" : "收起历史 Diff"}</span></button></div><div class="td-chat-fold-panel" data-fold-panel-key="${esc(rawDiffKey)}"${rawDiffOpen ? "" : " hidden"}><div class="td-chat-text td-chat-raw-body">${esc(embeddedRawDiff)}</div></div></div>`
        : "";
      const replyBodyHtml = hasUiSummary
        ? renderSummaryFold(uiSummary, replyDisplay, rawKey, rawExpansion.get(rawKey) === true, { showBadge: false, pairedSubSteps, rawExtraHtml: rawDiffHtml })
        : `<div class="td-chat-text"${running && (engineKey === "codex" || engineKey === "agy" || engineKey === "gemini" || engineKey === "copilot_web") ? " data-live-reply" : ""}>${esc(replyDisplay)}</div>${rawDiffHtml}`;
      const progressText = stripEngineBadgePrefix(first.progress || ref.progress);
      const fullLogPath = first.fullLogPath || ref.fullLogPath;
      const tokens = first.tokenUsage || ref.tokenUsage;
      const span = Number.isFinite(firstPoll) && lastPoll >= firstPoll ? Math.round(lastPoll - firstPoll) : 0;
      const durationMs = Number(first.durationMs || ref.durationMs);
      const liveStartMs = running ? Date.parse(ref.createdAt || first.createdAt || first.startedAt || "") : NaN;
      const liveSec = Number.isFinite(liveStartMs) ? Math.max(1, Math.round((Date.now() - liveStartMs) / 1000)) : null;
      const duration = liveSec !== null ? liveSec : (durationMs > 0 ? Math.round(durationMs / 1000) : (span || null));
      const fmtSpan = (sec) => {
        if (sec < 60) return en ? `${sec}s` : `${sec}秒`;
        const m = Math.floor(sec / 60);
        const r = sec % 60;
        return en ? `${m}m${r ? ` ${r}s` : ""}` : `${m}分${r ? `${r}秒` : ""}`;
      };
      const badges = [
        tokens?.totalTokens ? `<span class="pill">${esc(`${fmtTok(tokens.totalTokens)} tok`)}</span>` : "",
        typeof tokens?.cacheHitPct === "number" ? `<span class="pill">${esc(en ? `Cache hit ${tokens.cacheHitPct}%` : `缓存命中 ${tokens.cacheHitPct}%`)}</span>` : "",
        duration !== null ? `<span class="pill"${running ? " data-live-duration" : ""}>${esc(fmtSpan(duration))}</span>` : "",
      ].filter(Boolean).join("");
      const notes = entries.filter((st) => isCancel(st) || isError(st.status))
        .map((st) => [formatAction(st.action), formatStatus(st.status), st.log].filter(Boolean).join(" · "));
      const reqTimeIso = first.createdAt || first.startedAt || "";
      const replyTimeIso = ref.finishedAt || first.finishedAt || (lastPoll ? new Date(lastPoll * 1000).toISOString() : reqTimeIso);
      const ctxJobId = jobId(first) || "";
      const promptCtxStatus = hasPromptUiSummary ? "ready" : (promptUiSummaryStatus || "");
      const takeCtxStatus = hasTakeUiSummary ? "ready" : (takeUiSummaryStatus || "");
      const replyCtxStatus = hasUiSummary ? "ready" : (uiSummaryStatus || "");
      const suppressPreDispatchReply = error && (Boolean(guardNotice) || (!engine && !ctxJobId && reply === statusText));
      const hideRequest = suppressRequest && !guardNotice;
      const recList = Array.isArray(recipients) && recipients.length ? recipients : [{ first, steps: entries, jobRef: ref }];
      const recipientPillsHtml = recList.map((rt) => {
        const rf = rt?.first || first;
        const rr = rt?.jobRef || {};
        const rEng = rf.engine || rr.engine || inferEngineFromSummary(rf.summary) || "";
        const rBadgeEng = rEng === "gemini_web_2" ? "gemini_web_2" : isGeminiWebEngine(rEng) ? "gemini_web" : rEng;
        const rMeta = ENGINE_META?.[rBadgeEng]
          || { avatar: avatarSrc[rBadgeEng] || "icons/avatar-gemini.png", color: "#64748b", background: "rgba(100, 116, 139, 0.14)" };
        const rLabel = turnModel(rf, rr, lang) || engineLabel(rEng) || (en ? "Engine" : "引擎");
        const rErr = isError(turnStatus(rf, rr));
        const errIcon = rErr ? `<span class="td-dispatch-err-icon" aria-hidden="true">${statusIcons.issues}</span>` : "";
        return `<span class="td-dispatch-pill${rErr ? " is-error" : ""}" style="color:${rMeta.color};background:${rMeta.background}" title="${esc(rLabel)}">${errIcon}<img src="${rMeta.avatar}" alt="" /><span>${esc(rLabel)}</span></span>`;
      }).join("");
      const reqHeadHtml = guardNotice
        ? ""
        : `<div class="td-chat-head td-chat-meta td-dispatch-head"><strong>${en ? "Gemini · Dispatch" : "Gemini · 派发"}</strong>${recipientPillsHtml}${hasPromptUiSummary ? `<span class="td-chat-summary-badge"><span class="td-chat-pill-icon" aria-hidden="true">${statusIcons.ai}</span><span>${en ? "AI Summary" : "AI 总结"}</span></span>` : ""}</div>`;
      const isSubEngine = engineKey === "codex" || engineKey === "agy" || engineKey === "gemini" || engineKey === "copilot_web";
      const cancellingSet = window.__gbCancellingJobs;
      if (!running && ctxJobId && cancellingSet?.has(ctxJobId)) cancellingSet.delete(ctxJobId);
      const isStopping = Boolean(running && ctxJobId && cancellingSet?.has(ctxJobId));
      const stopBtnHtml = (running && ctxJobId && isSubEngine)
        ? `<button type="button" class="td-chat-stop-btn" data-cancel-job-id="${esc(ctxJobId)}"${isStopping ? " disabled" : ""} title="${esc(en ? "Stop running job" : "停止正在运行的任务")}">${esc(isStopping ? (en ? "Stopping…" : "停止中…") : (en ? "Stop" : "停止"))}</button>`
        : "";
      const reqHtml = (hideRequest || (!reqBodyHtml && renderStep)) ? "" : `<div class="td-chat-message td-chat-request">
          <div class="td-chat-bubble${guardNotice ? " td-chat-guard-bubble" : ""}" data-ctx-bubble="1" data-ctx-target="prompt" data-ctx-job-id="${esc(ctxJobId)}" data-ctx-summary-status="${esc(promptCtxStatus)}">
            ${reqHeadHtml}
            ${reqBodyHtml}
          </div>
          ${avatarWithTime("gemini", "Gemini", reqTimeIso)}
        </div>`;
      const takeBodyHtml = !take
        ? ""
        : hasTakeUiSummary
          ? renderSummaryFold(takeUiSummary, take, takeRawKey, rawExpansion.get(takeRawKey) === true)
          : `<div class="td-chat-text">${esc(take)}</div>`;
      const takeHtml = (!suppressTake && take) ? `<div class="td-chat-message td-chat-request">
          <div class="td-chat-bubble td-chat-take-bubble" data-ctx-bubble="1" data-ctx-target="take" data-ctx-job-id="${esc(ctxJobId)}" data-ctx-summary-status="${esc(takeCtxStatus)}">
            <div class="td-chat-head td-chat-meta">
              <strong>${en ? "Gemini · Independent Take" : "Gemini · 独立建议"}</strong>
              <span class="td-verify-local-tag">${en ? "Blind round · not leaked" : "盲审前判断 · 未透给子模型"}</span>
            </div>
            ${takeBodyHtml}
          </div>
          ${avatarWithTime("gemini", "Gemini", reqTimeIso)}
        </div>` : "";
      const fileRoot = first.projectRoot || ref.projectRoot || "";
      const lookupFileStatus = getDiffStatusLookup(fileRoot);
      const changedDedup = dedupPathItems(
        [...(Array.isArray(first.changedFiles) ? first.changedFiles : []), ...(Array.isArray(ref.changedFiles) ? ref.changedFiles : [])]
          .map((item) => ({ path: String(item || "").trim() })).filter((x) => x.path),
        fileRoot,
      );
      const changedFiles = changedDedup.items.map((x) => x.path);
      const liveDedup = (!running || changedFiles.length) ? { items: [], suffixMap: new Map() } : dedupPathItems(
        [...(Array.isArray(first.liveChangedFiles) ? first.liveChangedFiles : []), ...(Array.isArray(ref.liveChangedFiles) ? ref.liveChangedFiles : [])]
          .map((item) => ({
            path: typeof item === "string" ? item.trim() : String(item?.path || "").trim(),
            state: typeof item === "object" && item?.state === "editing" ? "editing" : "edited",
            fileStatus: typeof item === "object" && typeof item?.fileStatus === "string" ? item.fileStatus.trim().toLowerCase() : "",
          })).filter((x) => x.path),
        fileRoot,
        (prev, cur) => {
          if (cur.state === "editing") prev.state = "editing";
          if (cur.fileStatus) prev.fileStatus = cur.fileStatus;
        },
      );
      const liveChangedFiles = liveDedup.items;
      const pencilIconHtml = '<svg class="td-file-pill-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M11.6 2.4a1.6 1.6 0 0 1 2.2 2.2L5.5 12.9l-3 .8.8-3 8.3-8.3Z"/></svg>';
      const changedFilesHtml = changedFiles.length
        ? (() => {
          const rows = changedFiles.every(absolutePath)
            ? fileRows(changedFiles, fileRoot)
            : changedFiles.map((full) => {
              const norm = normalizedPath(full);
              const lastSlash = norm.lastIndexOf("/");
              return { full, directory: norm.slice(0, lastSlash + 1), name: norm.slice(lastSlash + 1) };
            });
          const title = en ? `Changed files (${rows.length})` : `改动文件（${rows.length}）`;
          if (options.compactFilePills) {
            const pills = rows.map((row) => {
              const st = lookupFileStatus(row.full, changedDedup.suffixMap);
              const isAdd = st === "created" || st === "new" || st === "added";
              const isDel = st === "deleted" || st === "removed";
              const cls = isAdd ? " td-file-pill-added" : isDel ? " td-file-pill-deleted" : "";
              const prefix = isAdd ? "+ " : isDel ? "- " : "";
              return `<button type="button" class="td-file-pill${cls}" data-jump-file="${esc(row.full)}" title="${esc(row.full)}">${esc(prefix + row.name)}</button>`;
            }).join("");
            return `<div class="td-chat-changed-files">
              <div class="td-chat-changed-files-head td-chat-meta">${esc(title)}</div>
              <div class="td-file-pill-row">${pills}</div>
            </div>`;
          }
          return `<div class="td-chat-changed-files">
            <div class="td-chat-changed-files-head td-chat-meta">${esc(title)}</div>
            <ul class="td-summary-rows td-chat-changed-files-list">${rows.map((row) =>
              `<li title="${esc(row.full)}"><strong>${esc(row.name)}</strong></li>`
            ).join("")}</ul>
          </div>`;
        })()
        : liveChangedFiles.length
          ? (() => {
            const rows = liveChangedFiles.map((entry) => {
              const norm = normalizedPath(entry.path);
              const lastSlash = norm.lastIndexOf("/");
              return { full: entry.path, directory: norm.slice(0, lastSlash + 1), name: norm.slice(lastSlash + 1), state: entry.state, fileStatus: entry.fileStatus || "" };
            });
            const title = en ? `Editing files (${rows.length})` : `正在修改（${rows.length}）`;
            const pills = rows.map((row) => {
              const isEditing = row.state === "editing";
              const st = isEditing ? "" : (row.fileStatus || lookupFileStatus(row.full, liveDedup.suffixMap));
              const isAdd = st === "created" || st === "new" || st === "added";
              const isDel = st === "deleted" || st === "removed";
              const cls = isEditing ? " td-file-pill-editing" : isAdd ? " td-file-pill-added" : isDel ? " td-file-pill-deleted" : "";
              const prefix = isEditing ? "" : isAdd ? "+ " : isDel ? "- " : "";
              return `<button type="button" class="td-file-pill${cls}" data-jump-file="${esc(row.full)}" title="${esc(row.full)}">${isEditing ? pencilIconHtml : ""}<span>${esc(prefix + row.name)}</span></button>`;
            }).join("");
            return `<div class="td-chat-changed-files">
              <div class="td-chat-changed-files-head td-chat-meta">${esc(title)}</div>
              <div class="td-file-pill-row">${pills}</div>
            </div>`;
          })()
          : "";
      return `<div class="td-chat-turn" data-node-key="${esc(`turn:${rawKey}`)}">
        ${reqHtml}
        ${takeHtml}
        ${suppressPreDispatchReply ? "" : `<div class="td-chat-message">
          ${avatarWithTime(engineKey, engineName, replyTimeIso)}
          <div class="td-chat-bubble td-chat-reply-${engineKey}" data-ctx-bubble="1" data-ctx-target="reply" data-ctx-job-id="${esc(ctxJobId)}" data-ctx-summary-status="${esc(replyCtxStatus)}"${running ? ' data-ctx-running="1"' : ""}${fullLogPath ? ` data-ctx-log-path="${esc(fullLogPath)}"` : ""}>
            <div class="td-chat-head td-chat-meta"><strong>${esc(headerName)}</strong>${primaryStatusHtml}${badges}${stopBtnHtml}</div>
            ${replyBodyHtml}
            ${hasUiSummary ? "" : subStepsHtml}
            ${changedFilesHtml}
            ${running && progressText && progressText !== reply
              ? `<div class="td-chat-text td-chat-progress" data-live-progress>${esc(progressText)}</div>` : ""}
            ${notes.map((note) => `<div class="td-chat-text td-chat-meta">${esc(note)}</div>`).join("")}
          </div>
        </div>`}
      </div>`;
    };
    const engines = Object.entries(usage?.byEngine || {}).filter(([, entry]) => entry);
    const rows = engines.map(([key, entry]) => {
      const engine = engineLabel(key, key.toUpperCase());
      const models = entry.models?.map((model) => window.formatModelLabel({ model, lang })).filter(Boolean);
      const efforts = entry.efforts?.map((effort) => window.formatModelLabel({ effort, lang })).filter(Boolean);
      const config = [models?.join("/"), efforts?.join("/")].filter(Boolean).join(" ");
      const tokens = fmtTokDetail(entry);
      const quota = fmtQuota(entry.quotaAfter);
      return `<span class="td-ops-meta"><strong>${esc(config ? `${engine} (${config})` : engine)}</strong>
        ${tokens ? `<span>· ${esc(tokens)}</span>` : ""}${quota ? `<span>· ${esc(quota)}</span>` : ""}
      </span>`;
    }).join("");
    const quota = fmtQuota(usage?.quotaAfter);
    const hasEngineQuota = engines.some(([, entry]) => fmtQuota(entry.quotaAfter));
    const hasUsage = usage?.totalTokens || quota || hasEngineQuota || engines.some(([, entry]) => entry.totalTokens);
    const usageTitle = en ? "Engine Token & Remaining Quota" : "多模型 Token 消耗与剩余余量";
    const heading = (title, icon = "") => `<span class="td-usage-chat-heading">
      <span class="td-usage-chat-title">${icon}${title}
        ${usage?.totalTokens ? `<span class="pill ok">${esc(fmtTok(usage.totalTokens))} tok</span>` : ""}
      </span>
      ${rows}
      ${quota && !hasEngineQuota ? `<span class="td-ops-meta">${esc(quota)}</span>` : ""}
      ${!hasUsage ? `<span class="td-ops-meta">${en ? "No usage data yet" : "暂无用量数据"}</span>` : ""}
    </span>`;
    const summaryHtml = usage ? `<div class="td-section-card td-usage-summary">${heading(usageTitle)}</div>` : "";
    const firstTurnTs = turns.length ? timestamp(turns[0].first) : Infinity;
    const verifyInChat = [];
    const remainingOrdinarySteps = [];
    for (const item of ordinarySteps) {
      if (turns.length && verifyActions.has(item.st.action) && timestamp(item.st) >= firstTurnTs) {
        verifyInChat.push(item);
      } else {
        remainingOrdinarySteps.push(item);
      }
    }
    const buildChatTimeline = () => {
      const raw = [
        ...turns.map((turn, idx) => ({ kind: "turn", ts: timestamp(turn.first), order: idx, turn })),
        ...verifyInChat.map((item, idx) => ({ kind: "verify", ts: timestamp(item.st), order: turns.length + idx, item })),
      ].sort((a, b) => a.ts - b.ts || a.order - b.order);
      const timeline = [];
      for (const node of raw) {
        const prev = timeline[timeline.length - 1];
        if (node.kind === "verify" && prev?.kind === "verify") {
          prev.items.push(node.item);
        } else if (node.kind === "verify") {
          timeline.push({ kind: "verify", ts: node.ts, items: [node.item] });
        } else {
          timeline.push(node);
        }
      }
      return timeline;
    };
    const renderVerifyBubble = (group, verifyIndex) => {
      const items = group.items || [];
      if (!items.length) return "";
      const hasRunning = items.some(({ st }) => st.running || isRunning(st.status));
      const hasFail = items.some(({ st }) => isError(st.status));
      const pillClass = hasRunning ? "info" : hasFail ? "warn" : "ok";
      const statusText = hasRunning
        ? (en ? "Verifying" : "验证中")
        : hasFail
          ? (en ? "Issues found" : "含失败")
          : (en ? "Passed" : "通过");
      const countText = en ? `${items.length} ${items.length === 1 ? "step" : "steps"}` : `${items.length} 步`;
      const localTag = en ? "Local only · not sent" : "本地记录 · 未发给子模型";
      const firstItem = items[0]?.st || {};
      const verifyKey = firstItem.callId || firstItem.id || `verify:${firstItem.createdAt || group.ts || verifyIndex}`;
      const verifyOpen = verifyExpansion.get(verifyKey) === true;
      const rowsHtml = items.map(({ st }) => {
        const icon = classifyStepOutcome(st) === "blocked" ? "ℹ️" : (st.running || isRunning(st.status)) ? "🔄" : isError(st.status) ? "⚠️" : "✅";
        const label = formatAction(st.action);
        const brief = String(st.summary || st.title || "").trim();
        return `<div class="td-verify-item">
          <div class="td-verify-item-head"><span>${icon}</span><strong>${esc(label)}</strong><span class="td-ops-meta">${formatStepMeta(st, options)}</span></div>
          ${brief ? `<div class="td-verify-item-summary">${esc(brief)}</div>` : ""}
        </div>`;
      }).join("");
      return `<div class="td-chat-turn td-chat-verify-turn" data-node-key="${esc(`verify:${verifyKey}`)}">
        <div class="td-chat-message td-chat-request">
          <div class="td-chat-bubble td-chat-verify-bubble" data-ctx-bubble="1" data-ctx-target="info">
            <div class="td-chat-head td-chat-meta">
              <strong>${en ? "Gemini · Local Verification" : "Gemini · 本地验证"}</strong>
              <span class="pill ${pillClass}">${esc(statusText)}</span>
              <span class="pill">${esc(countText)}</span>
              <span class="td-verify-local-tag">${esc(localTag)}</span>
            </div>
            <div class="td-chat-fold-pair td-verify-fold">
              <div class="td-chat-fold-bar">
                <button type="button" class="td-chat-raw-toggle" aria-expanded="${verifyOpen ? "true" : "false"}" data-verify-key="${esc(verifyKey)}">
                  ${caret}
                  <span class="td-chat-raw-label-closed">${en ? "Expand verification" : "展开验证步骤"}</span>
                  <span class="td-chat-raw-label-open">${en ? "Collapse verification" : "收起验证步骤"}</span>
                </button>
              </div>
              <div class="td-chat-fold-panel" data-fold-panel-key="${esc(verifyKey)}"${verifyOpen ? "" : " hidden"}>
                <div class="td-verify-list">${rowsHtml}</div>
              </div>
            </div>
          </div>
          ${avatar("gemini", "Gemini")}
        </div>
      </div>`;
    };
    const chatTimeline = turns.length ? buildChatTimeline() : [];
    const distinctEngines = new Set(turns.map((t) => String(t.first.engine || t.jobRef?.engine || "").toLowerCase()).filter(Boolean));
    const isGroupChat = distinctEngines.size >= 2;
    const planTurnNodes = (nodes) => {
      const recentPrompts = [];
      let lastTake = "";
      let lastTakeTs = -Infinity;
      return nodes.map((node) => {
        if (node.kind !== "turn") return { node };
        const rawPrompt = node.turn.first.promptPreview || node.turn.jobRef?.promptPreview || node.turn.first.summary;
        const { take, prompt } = splitModeratorTake(rawPrompt);
        const normPrompt = normalizeText(prompt);
        const normSummary = normalizeText(node.turn.first.promptUiSummary || node.turn.jobRef?.promptUiSummary || "");
        const normTake = normalizeText(take);
        const curEngine = String(node.turn.first.engine || node.turn.jobRef?.engine || "").toLowerCase();
        const matched = recentPrompts.find((prev) => isDuplicatePrompt(normPrompt, normSummary, node.ts, curEngine, prev));
        const suppressRequest = Boolean(matched);
        const suppressTake = Boolean(normTake && normTake === lastTake && Math.abs(node.ts - lastTakeTs) <= 180);
        const recipients = [node.turn];
        if (matched) {
          if (normPrompt.length > matched.normPrompt.length) matched.normPrompt = normPrompt;
          if (!matched.normSummary && normSummary) matched.normSummary = normSummary;
          matched.recipients.push(node.turn);
        } else if (normPrompt || normSummary) {
          recentPrompts.push({ normPrompt, normSummary, ts: node.ts, engine: curEngine, recipients });
          if (recentPrompts.length > 6) recentPrompts.shift();
        }
        if (normTake) {
          lastTake = normTake;
          lastTakeTs = node.ts;
        }
        return { node, suppressRequest, suppressTake, recipients };
      });
    };
    const renderChatTimelineHtml = () => {
      let verifyIndex = 0;
      return planTurnNodes(chatTimeline).map(({ node, suppressRequest, suppressTake, recipients }) => {
        if (node.kind === "verify") return renderVerifyBubble(node, verifyIndex++);
        return renderTurn(node.turn, { suppressRequest, suppressTake, recipients });
      }).join("");
    };
    if (!renderStep) {
      const title = hasUsage ? usageTitle : PLUGIN_LABELS?.collabChatTitle?.[labelLang]
        || (en ? "Multi-model collaboration" : "多模型协作对话");
      const count = en ? `${turns.length} ${turns.length === 1 ? "turn" : "turns"}` : `${turns.length} 轮`;
      const chatHtml = turns.length ? `<details class="td-section-card td-usage-chat-card td-usage-chat-group" data-turn-key="chat:unified" open>
        <summary>${heading(title, caret)}<span class="pill td-usage-chat-toggle">${count}</span></summary>
        <div class="td-chat-scroll" tabindex="0">${renderChatTimelineHtml()}</div>
      </details>` : summaryHtml;
      return { ordinarySteps: remainingOrdinarySteps, chatHtml };
    }
    const sectionSummary = (step, index, { icon, title, model, badge, pill, description }) => `
      <summary class="td-fold-summary">
        <span class="td-ops-head">
          <span class="td-ops-head-left">${caret}<span class="td-ops-idx">#${index + 1}</span>
            <span>${icon}</span><strong>${esc(title)}</strong>
            ${model ? `<strong class="td-fold-model">${esc(model)}</strong>` : ""}
            <span class="td-ops-meta td-ops-inline-time">${formatStepMeta(step, options)}</span>
            ${badge || ""}
          </span>
          ${pill}
        </span>
        ${description ? `<span class="td-ops-summary td-fold-description">${esc(description)}</span>` : ""}
      </summary>`;
    const successPill = `<span class="pill ok">${esc(formatStatus("ok"))}</span>`;
    const renderUnifiedChatCard = (index) => {
      const first = turns[0].first;
      const anyRunning = turns.some((t) => t.first.running || isRunning(turnStatus(t.first, t.jobRef)));
      const anyFailed = turns.some((t) => isError(turnStatus(t.first, t.jobRef)));
      const pillClass = anyRunning ? "info" : anyFailed ? "warn" : "ok";
      const turnLabel = en ? `${turns.length} ${turns.length === 1 ? "turn" : "turns"}` : `${turns.length} 轮对话`;
      const tokText = usage?.totalTokens ? `${fmtTok(usage.totalTokens)} tok` : turnLabel;
      const models = [...new Set(turns.map((t) => turnModel(t.first, t.jobRef, lang)).filter(Boolean))].join(" · ");
      const descParts = [
        turns.length > 1 || verifyInChat.length ? (en ? `${turns.length} turns${verifyInChat.length ? ` · ${verifyInChat.length} local checks` : ""}` : `${turns.length} 轮协作${verifyInChat.length ? ` · 含 ${verifyInChat.length} 步本地验证` : ""}`) : "",
        quota || "",
      ].filter(Boolean);
      return `<details class="td-section-card td-usage-chat-card td-usage-chat-group" data-turn-key="chat:unified">
        ${sectionSummary(first, index, {
          icon: anyRunning ? "🔄" : anyFailed ? "⚠️" : "💬",
          title: isGroupChat
            ? (en ? "3-Model Roundtable Dialog" : "三方多模型群聊对话")
            : (PLUGIN_LABELS?.collabChatDialog?.[labelLang] || (en ? "Multi-model collaboration dialog" : "多模型协作对话")),
          model: models,
          pill: `<span class="pill ${pillClass}">${esc(tokText)}</span>`,
          description: descParts.join(" · "),
        })}
        <div class="td-chat-scroll" tabindex="0">${renderChatTimelineHtml()}</div>
      </details>`;
    };
    if (options.unifiedStream && turns.length && renderStep) {
      const rawNodes = [
        ...turns.map((turn, idx) => ({ kind: "turn", ts: timestamp(turn.first), order: idx, turn })),
        ...ordinarySteps.map((item, idx) => ({ kind: "host_ops", ts: timestamp(item.st), order: turns.length + idx, item })),
      ].sort((a, b) => a.ts - b.ts || a.order - b.order);
      const streamNodes = [];
      for (const node of rawNodes) {
        const prev = streamNodes[streamNodes.length - 1];
        if (node.kind === "host_ops" && prev?.kind === "host_ops") {
          prev.items.push(node.item);
        } else if (node.kind === "host_ops") {
          streamNodes.push({ kind: "host_ops", ts: node.ts, items: [node.item] });
        } else {
          streamNodes.push(node);
        }
      }
      const renderHostOpsBubble = (group, batchIdx) => {
        const stepList = (group.items || []).map(({ st }) => st);
        if (!stepList.length) return "";
        const hasRunning = stepList.some((s) => s.running || isRunning(s.status));
        const hasFail = stepList.some((s) => classifyStepOutcome(s) === "real_error");
        const pillClass = hasRunning ? "info" : hasFail ? "warn" : "ok";
        const statusText = hasRunning
          ? (en ? "Running" : "执行中")
          : hasFail
            ? (en ? "Has errors" : "含异常")
            : (en ? "Done" : "完成");
        const readCnt = stepList.filter((s) => /^(read_|list_|search_|project_inspect|git_read|file_access_scope|parse_doc|inspect_visual|browser_list_tabs|browser_read_tab)/.test(s.action || "")).length;
        const editCnt = stepList.filter((s) => /^(apply_patch|patch_project_files|write_file|write_project_files|delete_file|move_file)/.test(s.action || "")).length;
        const cmdCnt = stepList.filter((s) => /^(run_command|run_task|git_exec|git_ship)/.test(s.action || "")).length;
        const summaryTags = [];
        if (readCnt) summaryTags.push(en ? `Read ${readCnt}` : `读 ${readCnt}`);
        if (editCnt) summaryTags.push(en ? `Edit ${editCnt}` : `改 ${editCnt}`);
        if (cmdCnt) summaryTags.push(en ? `Cmd ${cmdCnt}` : `命令 ${cmdCnt}`);
        const countText = en ? `${stepList.length} ${stepList.length === 1 ? "step" : "steps"}` : `${stepList.length} 步`;
        const firstSt = stepList[0];
        const lastSt = stepList[stepList.length - 1];
        const buildHostOpsDigest = (list) => {
          const items = [];
          const seen = new Set();
          const addItem = (text) => {
            const s = String(text || "").trim();
            if (!s || seen.has(s)) return;
            seen.add(s);
            items.push(s);
          };
          for (const st of list) {
            const act = String(st.action || "");
            const rawSum = String(st.summary || "").trim();
            const struct = structuredSummary(st, en);
            if (act === "project_inspect" && rawSum) {
              const split = rawSum.lastIndexOf(scopeSeparator);
              const body = split > 0 && scopePaths(rawSum.slice(split + scopeSeparator.length))
                ? rawSum.slice(0, split)
                : rawSum;
              const shortP = body.length > 36 ? `${body.slice(0, 36)}…` : body;
              addItem(`${en ? "Inspect" : "探针"} ${shortP}`);
            } else if (struct?.rows?.length && struct.rows[0]?.name) {
              const names = struct.rows.map((r) => r.name).filter(Boolean);
              const shortNames = names.slice(0, 2).join(en ? ", " : "、") + (names.length > 2 ? (en ? ` +${names.length - 2}` : ` 等${names.length}个`) : "");
              const verb = pathActions.get(act);
              const verbLabel = en
                ? ({ 读取: "Read", 修改: "Edit", 写入: "Write" }[verb] || formatAction(act))
                : (verb || formatAction(act));
              addItem(`${verbLabel} ${shortNames}`);
            } else if ((act === "run_command" || act === "run_checks") && struct?.command) {
              const cmd = struct.command.replace(/\s+/g, " ").trim();
              const shortCmd = cmd.length > 36 ? `${cmd.slice(0, 36)}…` : cmd;
              addItem(`${en ? "Run" : "运行"} ${shortCmd}`);
            } else if (act === "git_ship" && struct?.title) {
              addItem(struct.title);
            } else if (act === "git_ship" || act === "git_exec") {
              const shortG = rawSum.length > 40 ? `${rawSum.slice(0, 40)}…` : rawSum;
              addItem(shortG || formatAction(act));
            } else {
              addItem(formatAction(act));
            }
          }
          if (!items.length) return "";
          const shown = items.slice(0, 4);
          const extra = items.length - shown.length;
          return shown.join(" · ") + (extra > 0 ? (en ? ` (+${extra} more)` : ` 等 ${items.length} 项`) : "");
        };
        const digestText = buildHostOpsDigest(stepList);
        const foldKey = `host-ops:${firstSt.callId || firstSt.id || firstSt.createdAt || batchIdx}`;
        const foldOpen = verifyExpansion.get(foldKey) === true;
        const timeIso = lastSt.createdAt || firstSt.createdAt || "";
        return `<div class="td-chat-turn td-chat-host-ops-turn" data-node-key="${esc(`host:${foldKey}`)}">
          <div class="td-chat-message td-chat-request">
            <div class="td-chat-bubble td-chat-host-ops-bubble" data-ctx-bubble="1" data-ctx-target="info">
              <div class="td-chat-head td-chat-meta">
                <strong>${en ? "Gemini · Local Operations" : "Gemini · 主控操作"}</strong>
                <span class="pill ${pillClass}">${esc(statusText)}</span>
                <span class="pill">${esc(countText)}</span>
                ${summaryTags.length ? `<span class="td-host-ops-tags">${esc(summaryTags.join(" · "))}</span>` : ""}
              </div>
              ${digestText ? `<div class="td-host-ops-digest">${esc(digestText)}</div>` : ""}
              <div class="td-chat-fold-pair td-verify-fold">
                <div class="td-chat-fold-bar">
                  <button type="button" class="td-chat-raw-toggle" aria-expanded="${foldOpen ? "true" : "false"}" data-verify-key="${esc(foldKey)}">
                    ${caret}
                    <span class="td-chat-raw-label-closed">${en ? "Expand steps" : "展开操作步骤"}</span>
                    <span class="td-chat-raw-label-open">${en ? "Collapse steps" : "收起操作步骤"}</span>
                  </button>
                </div>
                <div class="td-chat-fold-panel" data-fold-panel-key="${esc(foldKey)}"${foldOpen ? "" : " hidden"}>
                  ${renderStepCardsBlock(stepList, "host")}
                </div>
              </div>
            </div>
            ${avatarWithTime("gemini", "Gemini", timeIso)}
          </div>
        </div>`;
      };
      let hostIdx = 0;
      const streamHtml = planTurnNodes(streamNodes).map(({ node, suppressRequest, suppressTake, recipients }) => {
        if (node.kind === "host_ops") return renderHostOpsBubble(node, hostIdx++);
        return renderTurn(node.turn, { suppressRequest, suppressTake, recipients });
      }).join("");
      return { summaryHtml: "", entriesHtml: streamHtml, isUnifiedStream: true };
    }
    const groupedForList = turns.length
      ? { ordinarySteps: remainingOrdinarySteps, turns: [turns[0]] }
      : { ordinarySteps: remainingOrdinarySteps, turns: [] };
    const entriesHtml = displayEntries(steps, groupedForList).map(({ st, turn, items }, index) => {
      if (turn) return renderUnifiedChatCard(index);
      if (!items) return renderStep(st, index);
      const first = items[0];
      if (items.length === 1) return renderStep(first.st, index);
      const title = formatAction(first.st.action);
      const count = en ? `${items.length} times` : `${items.length} 次`;
      const key = first.st.callId || first.st.id || `${first.st.createdAt}:${first.idx}`;
      const hasRunning = items.some(({ st }) => classifyStepOutcome(st) === "running");
      const realErrorCount = items.filter(({ st }) => classifyStepOutcome(st) === "real_error").length;
      const blocked = classifyStepOutcome(first.st) === "blocked";
      const groupIcon = hasRunning ? "🔄" : realErrorCount > 0 ? "⚠️" : blocked ? "ℹ️" : "✅";
      const groupPill = hasRunning || blocked
        ? `<span class="pill info">${esc(formatStatus(blocked ? "blocked" : "running"))}</span>`
        : realErrorCount > 0
          ? `<span class="pill warn">${esc(formatStatus("error"))}</span>`
          : successPill;
      const errBadge = realErrorCount > 0
        ? `<span class="td-group-err-badge">${en ? `${realErrorCount} ${realErrorCount === 1 ? "error" : "errors"}` : `含 ${realErrorCount} 项异常`}</span>`
        : "";
      return `<details class="td-section-card td-step-group" data-turn-key="${esc("group:" + key)}">
        ${sectionSummary(items[items.length - 1].st, index, {
          icon: groupIcon, title, badge: errBadge, pill: groupPill, description: `${title} ${count}`,
        })}
        <div class="td-ops-list">${items.map(({ st }) => {
          const outcome = classifyStepOutcome(st);
          const childIcon = outcome === "running" ? "🔄" : outcome === "real_error" ? "⚠️" : blocked || outcome === "soft_miss" ? "ℹ️" : "✅";
          const childPillCls = blocked || outcome === "running" ? "info" : outcome === "real_error" ? "warn" : outcome === "soft_miss" ? "" : "ok";
          const childStatus = blocked ? "blocked" : st.status || (st.running ? "running" : "ok");
          return `
          <div class="td-ops-step td-merged-step"${stepRawAttrs(st, esc)}>
            <div class="td-ops-head">
              <div class="td-ops-meta"><span>${childIcon}</span>${formatStepMeta(st, options)}</div>
              <span class="pill${childPillCls ? ` ${childPillCls}` : ""}">${esc(formatStatus(childStatus))}</span>
            </div>
            <div>${stepContent(st, esc, lang)}</div>
          </div>`;
        }).join("")}</div>
      </details>`;
    }).join("");
    return { summaryHtml: turns.length ? "" : summaryHtml, entriesHtml };
  }

  const expansionStorageKey = "gb_plus_task_card_expansion";
  const replyRawExpansionStorageKey = "gb_plus_reply_raw_expansion";
  const verifyFoldExpansionStorageKey = "gb_plus_verify_fold_expansion";
  const isDetailsOpen = (el) => Boolean(window.collapseAnim?.isOpen ? window.collapseAnim.isOpen(el) : el?.open);

  function fnv1a32Hex(text) {
    let h = 0x811c9dc5;
    const s = String(text || "");
    for (let i = 0; i < s.length; i += 1) {
      h ^= s.charCodeAt(i);
      h = Math.imul(h, 0x01000193);
    }
    return (h >>> 0).toString(16).padStart(8, "0");
  }

  const boundedMapCache = new Map();

  function loadBoundedMap(storageKey) {
    try {
      const rawStr = window.localStorage.getItem(storageKey) || "[]";
      const cached = boundedMapCache.get(storageKey);
      if (cached && cached.rawStr === rawStr) return new Map(cached.entries);
      const parsed = JSON.parse(rawStr);
      const entries = Array.isArray(parsed) ? parsed : [];
      boundedMapCache.set(storageKey, { rawStr, entries });
      return new Map(entries);
    } catch {
      return new Map();
    }
  }

  function saveBoundedMap(storageKey, map, max = 200) {
    try {
      const entries = [...map].slice(-max);
      const rawStr = JSON.stringify(entries);
      window.localStorage.setItem(storageKey, rawStr);
      boundedMapCache.set(storageKey, { rawStr, entries });
    } catch {
      // Storage may be unavailable in the webview.
    }
  }

  function updateBoundedMap(storageKey, entryKey, value, max = 200) {
    if (!entryKey) return;
    const entries = loadBoundedMap(storageKey);
    entries.delete(entryKey);
    entries.set(entryKey, Boolean(value));
    saveBoundedMap(storageKey, entries, max);
  }

  const readExpansion = () => loadBoundedMap(expansionStorageKey);
  const readReplyRawExpansion = () => loadBoundedMap(replyRawExpansionStorageKey);
  const writeReplyRawExpansion = (rawKey, isOpen) => updateBoundedMap(replyRawExpansionStorageKey, rawKey, isOpen);
  const readVerifyFoldExpansion = () => loadBoundedMap(verifyFoldExpansionStorageKey);
  const writeVerifyFoldExpansion = (verifyKey, isOpen) => updateBoundedMap(verifyFoldExpansionStorageKey, verifyKey, isOpen);

  const foldAnimMap = new WeakMap();
  const activeScrollAnimMap = new WeakMap();
  const activeSummaryMorphs = new Map();
  const prefersReducedMotion = () => Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches);
  const nowMs = () => (typeof performance !== "undefined" && typeof performance.now === "function" ? performance.now() : Date.now());
  const readFoldAnimParams = (el) => {
    const cs = el && window.getComputedStyle?.(el);
    const durRaw = cs?.getPropertyValue?.("--anim-drawer")?.trim() || "";
    const duration = durRaw.endsWith("ms") ? parseFloat(durRaw) : durRaw.endsWith("s") ? parseFloat(durRaw) * 1000 : 320;
    const easing = cs?.getPropertyValue?.("--anim-ease")?.trim() || "cubic-bezier(0.22, 1, 0.36, 1)";
    return { duration: Number.isFinite(duration) && duration >= 0 ? duration : 320, easing };
  };
  function animateFoldPanel(panel, opening, { onDone, onCancel } = {}) {
    if (!panel) { onDone?.(); return; }
    const prev = foldAnimMap.get(panel);
    if (prev) {
      foldAnimMap.delete(panel);
      prev.abortScroll?.();
      try { prev.anim.cancel(); } catch {}
      panel.style.overflow = prev.origOverflow;
    }
    let scroller = null;
    let mainEl = null;
    let startScrollTop = 0;
    let targetScrollTop = null;
    if (!opening) {
      const bubble = panel.closest?.(".td-chat-bubble, .td-chat-row, .td-chat-item") || panel;
      mainEl = panel.closest?.("#td-main, main") || null;
      scroller = bubble.closest?.(".td-chat-scroll") || mainEl || null;
      const bRect = bubble.getBoundingClientRect?.();
      const sRect = scroller?.getBoundingClientRect?.();
      if (scroller && bRect && sRect && bRect.top < sRect.top) {
        startScrollTop = Number(scroller.scrollTop) || 0;
        targetScrollTop = Math.max(0, startScrollTop + (bRect.top - sRect.top) - 12);
        const wheelState = mainEl ? scrollStates.get(mainEl) : null;
        if (wheelState) stopWheelMotion(wheelState);
        activeScrollAnimMap.get(scroller)?.abortScroll?.();
      }
    }
    if (prefersReducedMotion() || typeof panel.animate !== "function") {
      onDone?.();
      if (scroller && targetScrollTop !== null) scroller.scrollTop = targetScrollTop;
      return;
    }
    const cs = window.getComputedStyle?.(panel);
    const fullH = panel.getBoundingClientRect?.().height || panel.offsetHeight || panel.scrollHeight || 0;
    const origOverflow = panel.style.overflow;
    const { duration, easing } = readFoldAnimParams(panel);
    if (duration <= 0) {
      onDone?.();
      if (scroller && targetScrollTop !== null) scroller.scrollTop = targetScrollTop;
      return;
    }
    const collapsed = { height: "0px", opacity: 0, paddingTop: "0px", paddingBottom: "0px", borderTopWidth: "0px", borderBottomWidth: "0px", boxSizing: "border-box" };
    const expanded = { height: `${fullH}px`, opacity: 1, paddingTop: cs?.paddingTop || "0px", paddingBottom: cs?.paddingBottom || "0px", borderTopWidth: cs?.borderTopWidth || "0px", borderBottomWidth: cs?.borderBottomWidth || "0px", boxSizing: "border-box" };
    panel.style.overflow = "hidden";
    const shrinkPx = !opening ? fullH : 0;
    let sharedScrollSync = null;
    if (shrinkPx > 0.5 && targetScrollTop === null && window.collapseAnim?.syncCollapseScroll) {
      sharedScrollSync = window.collapseAnim.syncCollapseScroll(panel, shrinkPx);
    } else {
      window.collapseAnim?.cancelCollapseScroll?.(panel);
    }
    const anim = panel.animate(opening ? [collapsed, expanded] : [expanded, collapsed], { duration, easing });
    let scrollAborted = false, detachScrollInterrupt = null, restorePadBottom = null;
    const stopScrollSync = (aborted = false) => {
      if (aborted) scrollAborted = true;
      sharedScrollSync?.stop?.(aborted); sharedScrollSync = null;
      restorePadBottom?.(); restorePadBottom = null;
      if (entry.scrollRaf) { window.cancelAnimationFrame?.(entry.scrollRaf); entry.scrollRaf = 0; }
      detachScrollInterrupt?.(); detachScrollInterrupt = null;
      if (scroller && activeScrollAnimMap.get(scroller) === entry) activeScrollAnimMap.delete(scroller);
    };
    const entry = { anim, origOverflow, scrollRaf: 0, abortScroll: () => stopScrollSync(true) };
    foldAnimMap.set(panel, entry);
    if (scroller && targetScrollTop !== null && typeof window.requestAnimationFrame === "function") {
      const maxScroll = Math.max(0, (scroller.scrollHeight || 0) - (scroller.clientHeight || 0));
      targetScrollTop = Math.min(targetScrollTop, Math.max(0, maxScroll - shrinkPx));
      const extraPad = Math.max(0, shrinkPx - maxScroll);
      if (extraPad > 0.5 && scroller.style) {
        const origPad = scroller.style.paddingBottom;
        const basePad = parseFloat(window.getComputedStyle?.(scroller)?.paddingBottom || "0") || 0;
        scroller.style.paddingBottom = `${basePad + extraPad}px`;
        restorePadBottom = () => { scroller.style.paddingBottom = origPad; };
      }
      activeScrollAnimMap.set(scroller, entry);
      const interruptTarget = mainEl || scroller;
      if (typeof interruptTarget.addEventListener === "function") {
        const onUserScroll = () => stopScrollSync(true);
        interruptTarget.addEventListener("wheel", onUserScroll, { capture: true, passive: true });
        interruptTarget.addEventListener("pointerdown", onUserScroll, { capture: true, passive: true });
        detachScrollInterrupt = () => {
          interruptTarget.removeEventListener("wheel", onUserScroll, { capture: true });
          interruptTarget.removeEventListener("pointerdown", onUserScroll, { capture: true });
        };
      }
      const stepScroll = () => {
        if (foldAnimMap.get(panel) !== entry || scrollAborted) return;
        if (panel.isConnected === false || scroller.isConnected === false || anim.playState === "finished" || anim.playState === "idle") {
          stopScrollSync(false);
          if (foldAnimMap.get(panel) === entry) {
            foldAnimMap.delete(panel);
            panel.style.overflow = origOverflow;
          }
          return;
        }
        const p = anim.effect?.getComputedTiming?.()?.progress;
        if (typeof p === "number" && Number.isFinite(p)) {
          scroller.scrollTop = startScrollTop + (targetScrollTop - startScrollTop) * p;
        }
        entry.scrollRaf = window.requestAnimationFrame(stepScroll);
      };
      entry.scrollRaf = window.requestAnimationFrame(stepScroll);
    }
    const finish = (done) => {
      stopScrollSync(false);
      if (foldAnimMap.get(panel) === entry) {
        foldAnimMap.delete(panel);
        panel.style.overflow = origOverflow;
      }
      if (done) {
        onDone?.();
        if (!scrollAborted && scroller && targetScrollTop !== null && scroller.isConnected !== false) {
          scroller.scrollTop = targetScrollTop;
        }
      } else {
        onCancel?.();
      }
    };
    anim.onfinish = () => finish(true);
    anim.oncancel = () => finish(false);
  }

  function bindFoldPair(pair, previousRawOpen, previousVerifyOpen, storedRaw, storedVerify) {
    if (!pair?.querySelectorAll) return 0;
    const panels = Array.from(pair.querySelectorAll(".td-chat-fold-panel[data-fold-panel-key]"))
      .filter((el) => !el.closest || el.closest(".td-chat-fold-pair") === pair);
    const rawMap = storedRaw || readReplyRawExpansion();
    const verifyMap = storedVerify || readVerifyFoldExpansion();
    let openCount = 0;
    for (const btn of pair.querySelectorAll("button.td-chat-raw-toggle[data-reply-raw-key], button.td-chat-raw-toggle[data-verify-key]")) {
      if (btn.closest && btn.closest(".td-chat-fold-pair") !== pair) continue;
      const isVerify = Boolean(btn.dataset?.verifyKey);
      const key = isVerify ? btn.dataset.verifyKey : btn.dataset?.replyRawKey;
      if (!key) continue;
      const panel = panels.find((el) => el.dataset?.foldPanelKey === key);
      if (!panel) continue;
      const prevMap = isVerify ? previousVerifyOpen : previousRawOpen;
      const stored = isVerify ? verifyMap : rawMap;
      const write = isVerify ? writeVerifyFoldExpansion : writeReplyRawExpansion;
      const lastOpen = prevMap?.has(key)
        ? prevMap.get(key) === true
        : stored.has(key)
          ? stored.get(key) === true
          : btn.getAttribute("aria-expanded") === "true";
      if (lastOpen) openCount++;
      btn.setAttribute("aria-expanded", lastOpen ? "true" : "false");
      panel.hidden = !lastOpen;
      if (prevMap?.has(key) && stored.get(key) !== lastOpen) write(key, lastOpen);
    }
    return openCount;
  }

  function restoreExpansion(card, taskId) {
    const key = JSON.stringify([taskId, card.dataset.turnKey]);
    let lastOpen = readExpansion().get(key) === true;
    card.open = lastOpen;
    card.addEventListener("toggle", () => {
      const nextOpen = isDetailsOpen(card);
      if (nextOpen === lastOpen) return;
      lastOpen = nextOpen;
      updateBoundedMap(expansionStorageKey, key, lastOpen);
    });
  }

  // Streaming updates often change only escaped text or live pills. Compare the
  // template around them before touching the DOM, so controls and selection survive.
  const liveReplyRe = /(<div class="td-chat-text" data-live-reply(?:="")?>)([^<]*)(<\/div>)/g;
  const liveDurRe = /(<span class="pill" data-live-duration(?:="")?>)([^<]*)(<\/span>)/g;
  const liveProgRe = /(<div class="td-chat-text td-chat-progress" data-live-progress(?:="")?>)([^<]*)(<\/div>)/g;
  const foldBtnStateRe = /(<button\b[^>]*class="td-chat-raw-toggle"[^>]*\baria-expanded=")(?:true|false)(")/g;
  const foldPanelHiddenRe = /(<div\b[^>]*class="td-chat-fold-panel[^"]*"[^>]*?) hidden(?:="")?(?=>)/g;
  const normalizeFoldState = (s) => String(s || "").replace(foldBtnStateRe, "$1_$2").replace(foldPanelHiddenRe, "$1");
  const normalizeLiveTemplate = (s) => normalizeFoldState(s)
    .replace(liveReplyRe, "$1$3")
    .replace(liveDurRe, "$1$3")
    .replace(liveProgRe, "$1$3");

  const nodeHtmlCache = new WeakMap();
  const boundCards = new WeakSet();
  const getNodeKey = (el) => el?.dataset?.nodeKey || el?.dataset?.turnKey
    || el?.getAttribute?.("data-node-key") || el?.getAttribute?.("data-turn-key") || "";
  const canPatchDom = (el) => Boolean(
    typeof document !== "undefined" && typeof document.createElement === "function"
    && el?.children && typeof el.insertBefore === "function" && typeof el.removeChild === "function",
  );

  function seedNodeCache(root) {
    if (!root?.children) return;
    for (const child of Array.from(root.children)) {
      if (getNodeKey(child) && typeof child.outerHTML === "string") nodeHtmlCache.set(child, child.outerHTML);
      if (child.classList?.contains?.("td-unified-stream") || child.classList?.contains?.("td-ops-list") || child.classList?.contains?.("td-chat-scroll")) seedNodeCache(child);
      else if (child.matches?.("details.td-usage-chat-card")) seedNodeCache(child.querySelector?.(".td-chat-scroll"));
    }
  }

  function reconcileContainer(liveParent, nextParent, touched, animCtx = null) {
    const liveKids = Array.from(liveParent.children || []), nextKids = Array.from(nextParent.children || []);
    if (!liveKids.length || !nextKids.length) return false;
    const baseCls = (el) => String(el?.className || "").replace(/\btd-view-enter\b/g, "").trim();
    if (liveKids.length === 1 && nextKids.length === 1 && !getNodeKey(liveKids[0]) && !getNodeKey(nextKids[0])
        && liveKids[0].tagName === nextKids[0].tagName && baseCls(liveKids[0]) === baseCls(nextKids[0])) {
      return reconcileContainer(liveKids[0], nextKids[0], touched, animCtx);
    }
    const nextKeys = nextKids.map(getNodeKey), nextKeySet = new Set(nextKeys);
    if (nextKeys.some((k) => !k) || nextKeySet.size !== nextKids.length) return false;
    const liveByKey = new Map();
    for (const child of liveKids) {
      const k = getNodeKey(child);
      if (k && !liveByKey.has(k)) liveByKey.set(k, child);
      else liveParent.removeChild(child);
    }
    const removedStepH = animCtx ? new Map() : null;
    for (const [k, node] of liveByKey.entries()) {
      if (!nextKeySet.has(k)) {
        if (removedStepH && k.startsWith("step:") && nextKeySet.has(`group:${k.slice(5)}`)) {
          const h = node.getBoundingClientRect?.()?.height || 0;
          if (h > 0) removedStepH.set(k.slice(5), h);
        }
        liveParent.removeChild(node);
        liveByKey.delete(k);
      }
    }
    const markTouched = (node, html) => { if (html) nodeHtmlCache.set(node, html); seedNodeCache(node); touched.push(node); };
    for (let i = 0; i < nextKids.length; i++) {
      const nextNode = nextKids[i], prevNode = liveByKey.get(nextKeys[i]);
      const nextHtml = typeof nextNode.outerHTML === "string" ? nextNode.outerHTML : "";
      let targetNode = nextNode;
      if (prevNode) {
        const prevHtml = nodeHtmlCache.get(prevNode) ?? (typeof prevNode.outerHTML === "string" ? prevNode.outerHTML : "");
        const prevScroll = prevNode.matches?.("details.td-usage-chat-card") ? prevNode.querySelector?.(".td-chat-scroll") : null;
        const nextScroll = prevScroll ? nextNode.querySelector?.(".td-chat-scroll") : null;
        if (prevScroll && nextScroll && reconcileContainer(prevScroll, nextScroll, touched, animCtx)) {
          const prevSum = prevNode.querySelector?.("summary"), nextSum = nextNode.querySelector?.("summary");
          if (prevSum && nextSum && prevSum.innerHTML !== nextSum.innerHTML) prevSum.innerHTML = nextSum.innerHTML;
          nodeHtmlCache.set(prevNode, nextHtml);
          targetNode = prevNode;
        } else if (prevHtml && nextHtml && normalizeFoldState(prevHtml) === normalizeFoldState(nextHtml)) {
          targetNode = prevNode;
        } else if (prevHtml && nextHtml && patchLiveText(prevNode, prevHtml, nextHtml)) {
          nodeHtmlCache.set(prevNode, nextHtml);
          targetNode = prevNode;
        } else {
          if (animCtx) window.opsChatAnim?.collectReplacedUpdates?.(prevNode, nextNode, animCtx);
          if (typeof liveParent.replaceChild === "function") liveParent.replaceChild(nextNode, prevNode);
          else { liveParent.insertBefore(nextNode, prevNode); liveParent.removeChild(prevNode); }
          markTouched(nextNode, nextHtml);
        }
      } else {
        const gk = nextKeys[i].startsWith("group:") ? nextKeys[i].slice(6) : "";
        if (gk && removedStepH?.has(gk)) animCtx.merged.set(nextNode, removedStepH.get(gk));
        else if (animCtx) animCtx.inserted.push(nextNode);
        markTouched(nextNode, nextHtml);
      }
      const refNode = liveParent.children[i] || null;
      if (refNode !== targetNode) liveParent.insertBefore(targetNode, refNode);
    }
    return true;
  }

  function patchLiveText(mainEl, previous, html) {
    if (!previous || normalizeLiveTemplate(previous) !== normalizeLiveTemplate(html)) return false;
    const plan = [];
    for (const [re, sel, followScroll] of [
      [liveReplyRe, "[data-live-reply]", true],
      [liveDurRe, "[data-live-duration]", false],
      [liveProgRe, "[data-live-progress]", false],
    ]) {
      const matches = [...html.matchAll(re)];
      if (!matches.length) continue;
      const nodes = mainEl.querySelectorAll(sel);
      if (matches.length !== nodes.length) return false;
      plan.push({ matches, nodes, followScroll });
    }
    if (!plan.length && previous !== html) return true;
    for (const { matches, nodes, followScroll } of plan) {
      nodes.forEach((node, i) => {
        const scroll = followScroll ? node.closest?.(".td-chat-scroll") : null;
        const follow = scroll && node.closest?.("details")?.open &&
          isNearBottom(scroll, 32);
        if (node.innerHTML !== matches[i][2]) node.innerHTML = matches[i][2];
        if (follow) scroll.scrollTop = scroll.scrollHeight;
      });
    }
    return true;
  }

  function replaceCard(mainEl, taskId, html, { skipUnchanged = false } = {}) {
    const selector = "details.td-usage-chat-card";
    const sameCard = mainEl.dataset.opsChatId === taskId;
    const state = scrollState(mainEl);
    if (skipUnchanged && sameCard && (state.lastHtml === html || patchLiveText(mainEl, state.lastHtml, html))) {
      state.lastHtml = html;
      return;
    }
    state.lastHtml = skipUnchanged ? html : null;
    const previous = new Map(), previousGroupOpen = new Map(), previousRawOpen = new Map(), previousVerifyOpen = new Map(), previousBubbles = new Map();
    let prevOpenFolds = 0;
    if (sameCard) {
      for (const b of mainEl.querySelectorAll?.("[data-ctx-bubble][data-ctx-job-id]") || []) {
        const jid = b.dataset?.ctxJobId;
        if (!jid) continue;
        const h = typeof b.getBoundingClientRect === "function" ? b.getBoundingClientRect().height : 0;
        previousBubbles.set(`${jid}:${b.dataset?.ctxTarget || ""}`, { status: b.dataset?.ctxSummaryStatus || "", height: h });
      }
      for (const card of mainEl.querySelectorAll(selector)) {
        const scroll = card.querySelector(".td-chat-scroll");
        const scrollTop = card.open ? scroll.scrollTop : Number(scroll.dataset.savedScrollTop) || 0;
        previous.set(card.dataset.turnKey, {
          open: isDetailsOpen(card), scrollTop,
          nearBottom: card.open && isNearBottom(scroll, 32),
          live: !!card.querySelector("[data-live-reply]"),
        });
      }
      for (const group of mainEl.querySelectorAll(".td-step-group[data-turn-key]")) {
        if (group.dataset?.turnKey) previousGroupOpen.set(group.dataset.turnKey, isDetailsOpen(group));
      }
      for (const btn of mainEl.querySelectorAll("button.td-chat-raw-toggle[data-reply-raw-key]")) {
        if (btn.dataset?.replyRawKey && !btn.dataset?.substepsRunning) {
          const isOpen = btn.getAttribute("aria-expanded") === "true";
          previousRawOpen.set(btn.dataset.replyRawKey, isOpen);
          if (isOpen) prevOpenFolds++;
        }
      }
      for (const btn of mainEl.querySelectorAll("button.td-chat-raw-toggle[data-verify-key]")) {
        if (btn.dataset?.verifyKey) {
          const isOpen = btn.getAttribute("aria-expanded") === "true";
          previousVerifyOpen.set(btn.dataset.verifyKey, isOpen);
          if (isOpen) prevOpenFolds++;
        }
      }
    }
    const outerTop = sameCard ? mainEl.scrollTop : 0, prevOuterHeight = sameCard ? mainEl.scrollHeight : 0;
    const outerNearBottom = sameCard && (mainEl.scrollHeight <= mainEl.clientHeight || isNearBottom(mainEl, 48));
    const prevFirst = sameCard && !prefersReducedMotion() ? mainEl.firstElementChild : null;
    const prevWasEmpty = Boolean(prevFirst && (prevFirst.classList?.contains?.("muted") || prevFirst.classList?.contains?.("td-empty")));
    const prevOpsList = prevFirst?.classList?.contains?.("td-ops-list") ? prevFirst : null;
    const prevOpsRect = prevOpsList?.getBoundingClientRect?.() || null;
    stopWheelMotion(state);
    let patched = false;
    const touched = [];
    const animCtx = { inserted: [], merged: new Map(), resumed: [], grownGroups: [] };
    if (sameCard && canPatchDom(mainEl)) {
      const tmp = document.createElement("div");
      tmp.innerHTML = html;
      patched = reconcileContainer(mainEl, tmp, touched, animCtx);
    }
    if (!patched) {
      mainEl.innerHTML = html;
      if (canPatchDom(mainEl)) seedNodeCache(mainEl);
      if (sameCard) mainEl.scrollTop = outerTop;
    }
    window.opsChatAnim?.applyPostRender?.(mainEl, { sameCard, patched, prevOpsRect, prevWasEmpty, ctx: animCtx });
    mainEl.dataset.opsChatId = taskId;
    state.chats = Array.from(mainEl.querySelectorAll(selector), (card) => {
      const scroll = card.querySelector(".td-chat-scroll");
      const saved = previous.get(card.dataset.turnKey);
      if (patched && boundCards.has(card)) {
        if (saved && card.open && saved.nearBottom && (saved.live || card.querySelector("[data-live-reply]"))) {
          scroll.scrollTop = scroll.scrollHeight;
          scroll.dataset.savedScrollTop = scroll.scrollTop;
        }
        return scroll;
      }
      scroll.dataset.savedScrollTop = saved?.scrollTop || 0;
      restoreExpansion(card, taskId);
      if (saved) card.open = saved.open;
      if (saved && card.open) {
        const followLive = saved.nearBottom && (saved.live || card.querySelector("[data-live-reply]"));
        scroll.scrollTop = followLive ? scroll.scrollHeight : Number(scroll.dataset.savedScrollTop);
        scroll.dataset.savedScrollTop = scroll.scrollTop;
      }
      scroll.addEventListener("scroll", () => { if (card.open) scroll.dataset.savedScrollTop = scroll.scrollTop; });
      card.addEventListener("toggle", () => { if (card.open) scroll.scrollTop = Number(scroll.dataset.savedScrollTop); });
      boundCards.add(card);
      return scroll;
    });
    for (const card of mainEl.querySelectorAll(".td-step-group[data-turn-key]")) {
      if (patched && boundCards.has(card)) continue;
      restoreExpansion(card, taskId);
      if (previousGroupOpen.has(card.dataset.turnKey)) card.open = previousGroupOpen.get(card.dataset.turnKey);
      boundCards.add(card);
    }
    const storedRaw = readReplyRawExpansion();
    const storedVerify = readVerifyFoldExpansion();
    let nextOpenFolds = 0;
    if (patched) {
      for (const node of touched) {
        for (const pair of node.querySelectorAll?.(".td-chat-fold-pair") || []) {
          bindFoldPair(pair, previousRawOpen, previousVerifyOpen, storedRaw, storedVerify);
        }
      }
      for (const btn of mainEl.querySelectorAll("button.td-chat-raw-toggle[data-reply-raw-key], button.td-chat-raw-toggle[data-verify-key]")) {
        if (btn.getAttribute("aria-expanded") === "true" && !btn.dataset?.substepsRunning) nextOpenFolds++;
      }
    } else {
      for (const pair of mainEl.querySelectorAll(".td-chat-fold-pair")) {
        nextOpenFolds += bindFoldPair(pair, previousRawOpen, previousVerifyOpen, storedRaw, storedVerify);
      }
    }
    if (!sameCard) activeSummaryMorphs.clear();
    if (sameCard && !prefersReducedMotion() && (previousBubbles.size || activeSummaryMorphs.size)) {
      const now = nowMs();
      for (const [k, rec] of activeSummaryMorphs.entries()) {
        if ((now - rec.startMs) >= rec.duration + 120) activeSummaryMorphs.delete(k);
      }
      const morphBubbles = patched
        ? touched.flatMap((n) => Array.from(n.querySelectorAll?.("[data-ctx-bubble][data-ctx-job-id]") || []))
        : Array.from(mainEl.querySelectorAll?.("[data-ctx-bubble][data-ctx-job-id]") || []);
      for (const b of morphBubbles) {
        const key = `${b.dataset?.ctxJobId || ""}:${b.dataset?.ctxTarget || ""}`;
        const prev = previousBubbles.get(key), inflight = activeSummaryMorphs.get(key);
        const justReady = Boolean(prev && prev.status !== "ready" && b.dataset?.ctxSummaryStatus === "ready");
        const resumeInflight = Boolean(inflight && b.dataset?.ctxSummaryStatus === "ready" && (now - inflight.startMs) < (inflight.duration - 16));
        if (!justReady && !resumeInflight) continue;
        const nextH = typeof b.getBoundingClientRect === "function" ? b.getBoundingClientRect().height : 0;
        const resuming = resumeInflight && !justReady;
        const startH = resuming ? inflight.startH : (prev?.height || 0), startMs = resuming ? inflight.startMs : now;
        const duration = resuming ? inflight.duration : readFoldAnimParams(b).duration, elapsed = resuming ? Math.max(0, now - startMs) : 0;
        if (duration > 0 && startH > 0 && nextH > 0 && Math.abs(startH - nextH) > 2 && typeof b.animate === "function") {
          const morphRec = { startH, targetH: nextH, startMs, duration };
          activeSummaryMorphs.set(key, morphRec);
          b.style.overflow = "hidden";
          const anim = b.animate([{ height: `${startH}px` }, { height: `${nextH}px` }], { duration, delay: -elapsed, easing: "cubic-bezier(0.22, 1, 0.36, 1)" });
          let done = false, timer = 0;
          const finish = () => {
            if (done) return;
            done = true;
            if (timer) window.clearTimeout?.(timer);
            if (activeSummaryMorphs.get(key) === morphRec) activeSummaryMorphs.delete(key);
            if (b.isConnected !== false) b.style.overflow = "";
          };
          if (anim) anim.onfinish = anim.oncancel = finish;
          timer = window.setTimeout(finish, Math.max(40, duration - elapsed) + 80);
        }
        if (justReady) {
          b.querySelector?.(".td-chat-text")?.classList?.add("td-summary-enter");
          b.querySelector?.(".td-chat-fold-pair")?.classList?.add("td-summary-enter");
          for (const p of b.querySelectorAll?.(".td-chat-head .pill, .td-chat-head .td-chat-summary-badge") || []) p.classList?.add("td-pill-morph");
        }
      }
    }
    if (sameCard) {
      if (!patched) mainEl.scrollTop = outerTop;
      const suppressAutoScroll = (nowMs() - state.lastFoldToggleAt < 800) || nextOpenFolds > prevOpenFolds || activeSummaryMorphs.size > 0;
      if (!suppressAutoScroll && outerNearBottom && mainEl.scrollHeight > mainEl.clientHeight && mainEl.scrollHeight > prevOuterHeight) {
        mainEl.scrollTo({ top: mainEl.scrollHeight, behavior: "smooth" });
      }
    }
  }

  const scrollStates = new WeakMap();
  const maxWheelTravel = 120;
  const refreshIdleMs = 120;
  const wheelEdgeTolerance = 2;

  function stopWheelMotion(state) {
    if (state.frame) window.cancelAnimationFrame(state.frame);
    state.frame = 0;
    state.pending = 0;
    state.inner = null;
  }

  function moveScroll(element, delta) {
    const top = element.scrollTop;
    // Chromium clamps to the actual scroll range, which can differ from the rounded metrics.
    element.scrollTop = top + delta;
    return element.scrollTop - top;
  }

  function revealDistance(main, inner, travel) {
    const card = inner.closest("details.td-usage-chat-card") || inner;
    const rect = card.getBoundingClientRect();
    const style = getComputedStyle(main);
    const viewportTop = main.getBoundingClientRect().top + main.clientTop;
    const top = viewportTop + (parseFloat(style.paddingTop) || 0);
    const viewportBottom = viewportTop + main.clientHeight;
    if (travel < 0) return Math.max(travel, Math.min(0, rect.top - top));
    if (rect.height > main.clientHeight) return 0;
    const paddedBottom = viewportBottom - (parseFloat(style.paddingBottom) || 0);
    const bottom = rect.height <= paddedBottom - top ? paddedBottom : viewportBottom;
    return Math.min(travel, Math.max(0, rect.bottom - bottom));
  }

  function routeWheel(main, state, event) {
    const mode = event.deltaMode;
    const delta = event.deltaY;
    if (event.defaultPrevented || event.ctrlKey || event.shiftKey || !delta || Math.abs(event.deltaX) > Math.abs(delta)) return;
    state.lastActivity = performance.now();

    // Own both surfaces from the first tick while chat is open. Chromium may keep
    // targeting the original scroller while the content moves under the pointer.
    const hit = document.elementFromPoint(event.clientX, event.clientY) || event.target;
    const target = state.chats.find((chat) => chat.contains(hit));
    if (!event.cancelable || !state.chats.some((chat) => chat.clientHeight) || !main.contains(hit)
        || hit.closest?.(".td-ops-log, .td-diff-wrap")) {
      stopWheelMotion(state);
      return;
    }

    const pixels = delta * (mode === 1 ? 32 : mode === 2 ? (target || main).clientHeight : 1);
    if (!pixels) return;
    event.preventDefault();
    if (state.inner !== target || Math.sign(state.pending) !== Math.sign(pixels)) state.pending = 0;
    state.inner = target;
    state.pending = Math.max(-maxWheelTravel, Math.min(maxWheelTravel, state.pending + pixels));
    if (state.frame) return;

    const step = () => {
      state.frame = 0;
      const remaining = state.pending;
      // Give the tail a full pixel so scrollTop quantization cannot stall the animation.
      const travel = Math.sign(remaining) * Math.max(1, Math.round(Math.abs(remaining) * 0.3));
      const inner = state.inner;
      if (inner?.clientHeight && inner.scrollHeight > inner.clientHeight) {
        const reveal = revealDistance(main, inner, travel);
        const remainingTravel = travel - (Math.abs(reveal) >= 0.5 ? moveScroll(main, reveal) : 0);
        if (Math.abs(remainingTravel) >= 0.5 && Math.sign(remainingTravel) === Math.sign(travel)) {
          const used = moveScroll(inner, remainingTravel);
          const distanceToEdge = travel < 0 ? inner.scrollTop
            : inner.scrollHeight - inner.clientHeight - inner.scrollTop;
          const rest = remainingTravel - used;
          if ((used === 0 || distanceToEdge <= wheelEdgeTolerance)
              && Math.abs(rest) >= 0.5 && Math.sign(rest) === Math.sign(travel)) moveScroll(main, rest);
        }
      } else {
        moveScroll(main, travel);
      }
      state.pending = Math.sign(remaining) * Math.max(0, Math.abs(remaining) - Math.abs(travel));
      if (state.pending) state.frame = window.requestAnimationFrame(step);
    };
    state.frame = window.requestAnimationFrame(step);
  }

  function scrollState(main) {
    let state = scrollStates.get(main);
    if (state) return state;
    state = { lastActivity: -Infinity, lastFoldToggleAt: -Infinity, pointerDownAt: 0, pendingRender: null, frame: 0, pending: 0, inner: null, chats: [], refreshTimer: 0 };
    scrollStates.set(main, state);
    main.addEventListener("wheel", (event) => routeWheel(main, state, event), { capture: true, passive: false });
    main.addEventListener("scroll", (event) => {
      if (event.target === main || event.target.matches?.(".td-chat-scroll")) state.lastActivity = nowMs();
    }, { capture: true, passive: true });
    main.addEventListener("click", (event) => {
      const btn = event.target?.closest?.("button.td-chat-raw-toggle[data-reply-raw-key], button.td-chat-raw-toggle[data-verify-key]");
      if (!btn || (typeof main.contains === "function" && !main.contains(btn))) return;
      const pair = btn.closest?.(".td-chat-fold-pair");
      if (!pair) return;
      const isVerify = Boolean(btn.dataset?.verifyKey);
      const key = isVerify ? btn.dataset.verifyKey : btn.dataset?.replyRawKey;
      if (!key) return;
      const panel = Array.from(pair.querySelectorAll(".td-chat-fold-panel[data-fold-panel-key]"))
        .find((el) => el.dataset?.foldPanelKey === key);
      if (!panel) return;
      const nextOpen = btn.getAttribute("aria-expanded") !== "true";
      state.lastFoldToggleAt = nowMs();
      btn.setAttribute("aria-expanded", nextOpen ? "true" : "false");
      (isVerify ? writeVerifyFoldExpansion : writeReplyRawExpansion)(key, nextOpen);
      if (nextOpen) { panel.hidden = false; animateFoldPanel(panel, true); }
      else animateFoldPanel(panel, false, { onDone: () => { panel.hidden = true; } });
    });
    const clearPointer = () => {
      if (!state.pointerDownAt) return;
      state.pointerDownAt = 0;
      if (state.refreshTimer && state.pendingRender) {
        const fn = state.pendingRender;
        state.pendingRender = null;
        window.clearTimeout(state.refreshTimer);
        state.refreshTimer = window.setTimeout(fn, 16);
      }
    };
    main.addEventListener("pointerdown", () => { state.pointerDownAt = nowMs(); }, { capture: true, passive: true });
    main.addEventListener("pointerup", clearPointer, { capture: true, passive: true });
    main.addEventListener("pointercancel", clearPointer, { capture: true, passive: true });
    if (typeof window.addEventListener === "function") {
      window.addEventListener("pointerup", clearPointer, { capture: true, passive: true });
      window.addEventListener("blur", clearPointer, { passive: true });
    }
    return state;
  }

  function deferRefresh(main, taskId, render) {
    const state = scrollState(main);
    window.clearTimeout(state.refreshTimer);
    state.refreshTimer = 0;
    state.pendingRender = null;
    if (taskId == null || main.dataset.opsChatId !== taskId) {
      stopWheelMotion(state);
      state.chats = [];
      state.pointerDownAt = 0;
      if (taskId == null) delete main.dataset.opsChatId;
      return false;
    }
    const now = nowMs();
    const pointerWait = state.pointerDownAt ? Math.max(0, 400 - (now - state.pointerDownAt)) : 0;
    if (state.pointerDownAt && pointerWait <= 0) state.pointerDownAt = 0;
    const wait = Math.max(refreshIdleMs - (now - state.lastActivity), pointerWait);
    if (wait <= 0 && !state.frame) return false;
    state.pendingRender = render;
    state.refreshTimer = window.setTimeout(() => { state.refreshTimer = 0; state.pendingRender = null; render(); }, Math.max(16, Math.ceil(wait)));
    return true;
  }

  window.opsChat = { displayEntries, classifyStepOutcome, isError, isHiddenControl, formatReviewBadge, formatStepMeta, stepContent, stepRawAttrs, displayStepCount: (steps) => displayEntries(steps).length, restoreExpansion, render, replaceCard, deferRefresh, fmtTokDetail, fmtQuota };
})();
