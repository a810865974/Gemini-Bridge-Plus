(() => {
  "use strict";

  const effortLabels = { low: "低", medium: "中", high: "高", xhigh: "极高" };

  function formatModelLabel({ model, effort, engine, lang }) {
    let name = String(model || "").trim();
    let level = String(effort || "").trim().toLowerCase();
    const suffix = name.match(/[-·\s](xhigh|high|medium|low)$/i);
    if (suffix && (!level || level === suffix[1].toLowerCase())) {
      level ||= suffix[1].toLowerCase();
      name = name.slice(0, -suffix[0].length);
    }
    name = name.replace(/[-·\s]+/g, " ").trim();
    const provider = window.gbLabels?.ENGINE_META?.[engine]?.shortName
      || (engine === "codex" ? "Codex" : engine === "agy" ? "AGY" : engine === "gemini_web" ? "Gemini" : engine);
    return [name || provider, lang === "zh-CN" ? effortLabels[level] || level : level].filter(Boolean).join(" ");
  }

  window.formatModelLabel = formatModelLabel;
})();
