export const BUILTIN_GEMINI_APPS = new Set([
  "google keep",
  "google tasks",
  "google drive",
  "google 云端硬盘",
  "google calendar",
  "google 日历",
  "google contacts",
  "contacts",
  "联系人",
  "google photos",
  "google 相册",
  "gemini notebook",
  "notebook",
  "gmail",
  "google docs",
  "google 文档",
  "google sheets",
  "google 表格",
  "google slides",
  "google 幻灯片",
  "google workspace",
  "workspace",
  "google maps",
  "google 地图",
  "google flights",
  "google 机票",
  "google hotels",
  "google 酒店",
  "youtube",
  "youtube music",
  "verify ai",
  "spotify",
  "whatsapp",
  "messages",
  "phone",
  "utilities",
  "openstax",
  "github",
]);

export function normalizeConnectorName(value) {
  return String(value ?? "")
    .replace(/[\u200b-\u200d\ufeff]/g, "")
    .replace(/^@+/, "")
    .replace(/\s+/g, " ")
    .trim();
}

function isSkillFooterText(text) {
  const s = String(text ?? "").trim().toLowerCase();
  return /^查看所有\s*skill/.test(s) || /^view all\s*skills?/.test(s) || /^see all\s*skills?/.test(s) || /^skills?$/.test(s);
}

function isAppFooterText(text) {
  const s = String(text ?? "").trim().toLowerCase();
  return (
    /^查看所有(?:关联应用|应用|连接器)/.test(s) ||
    /^view all\s*(connected\s*)?(apps|extensions|connectors)/.test(s) ||
    /^manage\s*(connected\s*)?(apps|extensions|connectors)/.test(s)
  );
}

function isStyleFooterText(text) {
  const s = String(text ?? "").trim().toLowerCase();
  return (
    /^查看所有风格/.test(s) ||
    /^管理风格/.test(s) ||
    /^view all\s*styles?/.test(s) ||
    /^see all\s*styles?/.test(s) ||
    /^manage\s*styles?/.test(s) ||
    /^(?:styles?|风格|样式)$/.test(s)
  );
}

// Gemini 输入框「+」附件/工具菜单常驻项（非 @ 连接器，绝不能当成自定义 MCP 候选）
const NON_CONNECTOR_MENU_RE =
  /^(?:上传文件|上传图片|上传照片|从云端硬盘添加|从\s*google\s*云端硬盘添加|添加文件|导入代码|拍照|截图|upload\s+files?|upload\s+(?:image|photo)s?|add\s+from\s+(?:google\s+)?drive|import\s+code|take\s+photo|attach\s+files?)(?:[\s.,，。:：]|$)/i;

export function isNonConnectorMenuText(text) {
  return NON_CONNECTOR_MENU_RE.test(String(text ?? "").trim());
}

export function parseMentionMenuItem(elNode) {
  if (!elNode) return null;
  const aria = (elNode.getAttribute?.("aria-label") || "").trim();
  const rawInner = (elNode.innerText ?? elNode.textContent ?? "").trim();
  const rawText = rawInner || aria;
  if (!rawText) return null;

  // 标题优先取显式标题元素，否则取首行（若首行含逗号描述，如 aria-label "Google Keep, This tool..." 则切首段）
  let titleText = "";
  const titleNode = elNode.querySelector?.(
    '[class*="title"], [class*="name"], [data-test-id*="title"], [data-test-id*="name"], strong, h3, h4'
  );
  if (titleNode) {
    titleText = normalizeConnectorName(titleNode.textContent || "");
  }
  if (!titleText) {
    const firstLine = (rawInner || aria)
      .split(/\r?\n/)
      .map((l) => l.trim())
      .find(Boolean) || "";
    const commaIdx = firstLine.search(/[,，]/);
    titleText = normalizeConnectorName(commaIdx > 0 ? firstLine.slice(0, commaIdx) : firstLine);
  }
  if (!titleText) return null;

  const isSkillFooter =
    isSkillFooterText(rawText) || isSkillFooterText(aria) || isSkillFooterText(titleText);
  const isAppFooter =
    isAppFooterText(rawText) || isAppFooterText(aria) || isAppFooterText(titleText);
  const isStyleFooter =
    isStyleFooterText(rawText) || isStyleFooterText(aria) || isStyleFooterText(titleText);

  return {
    el: elNode,
    name: titleText,
    rawText,
    isSkillFooter,
    isAppFooter,
    isStyleFooter,
    isFooterNav: isSkillFooter || isAppFooter || isStyleFooter,
  };
}

export function isElementVisibleForMention(elNode) {
  if (!elNode || !elNode.isConnected) return false;
  if (elNode.closest?.("[data-gemini-bridge-host]")) return false;
  if (elNode.getAttribute?.("aria-hidden") === "true" || elNode.hidden) return false;
  const rect = elNode.getBoundingClientRect?.();
  if (rect && (rect.width === 0 || rect.height === 0)) {
    // 兼容无布局测试 DOM（所有元素 rect 全 0 且无 innerWidth 约束时跳过纯 0 判定）
    const style = typeof getComputedStyle === "function" ? getComputedStyle(elNode) : null;
    if (style && (style.display === "none" || style.visibility === "hidden")) return false;
    if (typeof window !== "undefined" && window.innerWidth > 0 && rect.width === 0 && rect.height === 0 && !elNode.hasAttribute?.("data-gb-test-visible")) {
      return false;
    }
  }
  return true;
}

function querySelectorAllDeep(root, selector) {
  const out = [];
  const visit = (node) => {
    if (!node || typeof node.querySelectorAll !== "function") return;
    for (const found of node.querySelectorAll(selector)) {
      out.push(found);
    }
    for (const child of node.querySelectorAll("*")) {
      if (child.shadowRoot && !child.hasAttribute?.("data-gemini-bridge-host")) {
        visit(child.shadowRoot);
      }
    }
  };
  visit(root);
  return out;
}

export function extractConnectorMenuCandidates(doc, { excludeNodes = null } = {}) {
  // 优先极速直查 Light DOM（Gemini @ 菜单位于 cdk-overlay-container 中），仅在无结果时再深度兜底 Shadow DOM
  const filterNode = (node) => (!excludeNodes || !excludeNodes.has(node)) && isElementVisibleForMention(node);
  let rawNodes = [...doc.querySelectorAll('[role="menuitem"], [role="option"]')].filter(filterNode);
  if (rawNodes.length === 0) {
    rawNodes = querySelectorAllDeep(doc, '[role="menuitem"], [role="option"]').filter(filterNode);
  }
  const parsed = rawNodes
    .map(parseMentionMenuItem)
    .filter((p) => p && !isNonConnectorMenuText(p.name) && !isNonConnectorMenuText(p.rawText));
  if (parsed.length === 0) {
    return { all: [], apps: [], customApps: [], skills: [] };
  }

  // 根据 Gemini 官方 @ 菜单锚点（查看所有 skill / 查看所有风格 / 查看所有关联应用或连接器）按实际出现顺序切分区段
  const footers = [
    { idx: parsed.findIndex((p) => p.isSkillFooter), section: "skill" },
    { idx: parsed.findIndex((p) => p.isStyleFooter), section: "style" },
    { idx: parsed.findIndex((p) => p.isAppFooter), section: "app" },
  ]
    .filter((f) => f.idx >= 0)
    .sort((a, b) => a.idx - b.idx);
  const hasAppFooter = footers.some((f) => f.section === "app");

  const items = [];
  for (let i = 0; i < parsed.length; i++) {
    const p = parsed[i];
    if (p.isFooterNav) continue;
    const nextFooter = footers.find((f) => i < f.idx);
    const section = nextFooter ? nextFooter.section : hasAppFooter ? "other" : "app";
    items.push({ ...p, section });
  }

  const apps = items.filter((it) => it.section === "app");
  const skills = items.filter((it) => it.section === "skill");
  const customApps = apps.filter((it) => !BUILTIN_GEMINI_APPS.has(it.name.toLowerCase()));
  return { all: items, apps, customApps, skills };
}
