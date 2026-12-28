(() => {
  "use strict";

  const effortLabels = { low: "低", medium: "中", high: "高", xhigh: "极高", max: "极高", ultra: "极高" };

  const effortSuffix = /[-·\s](xhigh|high|medium|low|max|ultra)$/i;

  function formatModelLabel({ model, effort, engine, lang, models, efforts }) {
    if (models?.length || efforts?.length) {
      const bases = new Set(), levels = new Set();
      for (const raw of models?.length ? models : [model]) {
        const name = String(raw || "").trim();
        const suffix = name.match(effortSuffix);
        if (suffix) levels.add(suffix[1].toLowerCase());
        const base = name.replace(effortSuffix, "").replace(/[-·\s]+/g, " ").trim();
        if (base && base.toLowerCase() !== "auto") bases.add(base);
      }
      for (const value of efforts?.length ? efforts : levels.size ? [] : [effort]) {
        const level = String(value || "").trim().toLowerCase();
        if (level && level !== "auto") levels.add(level);
      }
      const labels = new Set([...levels].map(level => lang === "zh-CN" ? effortLabels[level] || level : level));
      const base = [...bases].join("/") || formatModelLabel({ engine, lang });
      return [base, [...labels].join("/")].filter(Boolean).join(" ");
    }
    const rawModel = String(model || "").trim();
    let name = rawModel.toLowerCase() === "auto" ? "" : rawModel;
    let level = String(effort || "").trim().toLowerCase();
    if (level === "auto") level = "";
    const suffix = name.match(effortSuffix);
    if (suffix && (!level || level === suffix[1].toLowerCase())) {
      level ||= suffix[1].toLowerCase();
      name = name.slice(0, -suffix[0].length);
    }
    name = name.replace(/[-·\s]+/g, " ").trim();
    const provider = window.gbLabels?.ENGINE_META?.[engine]?.shortName
      || (engine === "codex" ? "Codex" : engine === "agy" ? "AGY" : engine === "gemini_web" ? "Gemini Web" : engine === "gemini_web_2" ? "Gemini Web 2" : engine);
    const base = name || provider || (rawModel.toLowerCase() === "auto" ? (lang === "zh-CN" ? "自动" : "auto") : "");
    return [base, lang === "zh-CN" ? effortLabels[level] || level : level].filter(Boolean).join(" ");
  }

  window.formatModelLabel = formatModelLabel;
})();
