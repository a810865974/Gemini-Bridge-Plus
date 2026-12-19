(() => {
  "use strict";

  const effortLabels = { low: "低", medium: "中", high: "高", xhigh: "极高", max: "极高", ultra: "极高" };

  function formatModelLabel({ model, effort, engine, lang }) {
    const rawModel = String(model || "").trim();
    let name = rawModel.toLowerCase() === "auto" ? "" : rawModel;
    let level = String(effort || "").trim().toLowerCase();
    if (level === "auto") level = "";
    const suffix = name.match(/[-·\s](xhigh|high|medium|low|max|ultra)$/i);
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
