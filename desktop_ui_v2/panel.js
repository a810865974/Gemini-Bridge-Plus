// Gemini-Bridge-Plus Widescreen Desktop Console (zero-dependency ES Module)

import { createEnginesPanel } from "./panel_engines.js";
import { createHubPanel } from "./panel_hub.js";
import { createProjectsPanel } from "./panel_projects.js";

const I18N = {
  "zh-CN": {
    "nav.overview": "总览",
    "nav.approvals": "审批队列",
    "nav.projects": "项目与权限",
    "nav.plugins": "插件与 MCP",
    "nav.checkpoints": "快照与活动",
    "nav.settings": "设置",
    "settings.title": "设置",
    "settings.sub": "配置伴随侧窗显示条数与分屏排版比例",
    "settings.hudTitle": "伴随侧窗 (Sidecar HUD)",
    "settings.hudMaxItems": "侧窗最大显示条数",
    "settings.hudMaxItemsDesc": "默认显示 300 条活动记录，选择「无限」可查看全部历史",
    "settings.unlimited": "无限",
    "settings.hudMaxRatio": "侧栏最大化时的比例",
    "settings.hudMaxRatioDesc": "点击侧窗最大化按钮时，Gemini 主窗口与伴随侧窗的宽度比例",
    "settings.saved": "设置已保存",
    "settings.saveFailed": "保存设置失败",
    "theme.light": "浅色",
    "theme.sage": "暖纸",
    "theme.dark": "深色",
    "rail.pin": "置顶",
    "rail.pinned": "已置顶",
    "overview.title": "连接与服务总览",
    "overview.sub": "管理本地 MCP 服务、Cloudflare 隧道、私密直连与实时任务",
    "overview.openHud": "伴随侧窗",
    "overview.endpoint": "MCP 接入地址",
    "overview.copyUrl": "复制地址",
    "overview.testConn": "测试连通性",
    "overview.rotateSecret": "重置密钥",
    "overview.secretUrlLabel": "兼容客户端授权（256 位私密网址，无需配对码，免浏览器跳转）",
    "overview.approveLink": "确认配对",
    "overview.pairingPlaceholder": "粘贴浏览器配对码或 /owner/... 链接以确认配对",
    "overview.tunnelCfg": "隧道与认证配置",
    "overview.activeCalls": "运行中的工具调用",
    "overview.noEndpoint": "服务未运行，点击右上角「启动服务」",
    "overview.secretBadge": "私密直连（免配对码）",
    "overview.activeCount": "{n} 项运行中",
    "overview.noActiveCalls": "当前没有运行中的本机工具调用",
    "overview.forceStop": "强制停止",
    "overview.statProjects": "已登记项目",
    "overview.statConns": "已配对连接",
    "overview.statPlugins": "已加载插件",
    "diag.details": "详情 ▾",
    "diag.collapse": "收起 ▴",
    "diag.rerun": "重测",
    "diag.probing": "检测中...",
    "diag.probingSummary": "正在检测公网隧道握手与本机运行环境...",
    "svc.start": "启动服务",
    "svc.running": "● 服务已启动",
    "svc.starting": "◌ 启动中...",
    "svc.restart": "重启",
    "svc.stop": "停止",
    "cfg.mode": "运行模式",
    "cfg.modeTunnel": "Cloudflare Tunnel（公网 HTTPS）",
    "cfg.modeServe": "本地监听 / 自建反代（serve）",
    "cfg.auth": "认证方式",
    "cfg.authOauth": "标准 OAuth 2.1（浏览器配对）",
    "cfg.authSecret": "私密网址直连（适配官方桌面端）",
    "cfg.origin": "固定公网域名（Named Tunnel / 反代选填）",
    "cfg.token": "Cloudflare Tunnel Token（选填，留空则用临时隧道）",
    "cfg.port": "监听端口（选填，默认 47645）",
    "cfg.saveRestart": "保存并重启服务",
    "cfg.openSkill": "打开 Skill 模板目录",
    "approvals.title": "审批队列",
    "approvals.sub": "高危写入、删除与本地命令执行前在此逐条确认",
    "approvals.notifyOn": "🔔 桌面通知：开",
    "approvals.notifyOff": "🔕 桌面通知：关",
    "approvals.aiCfgBtn": "⚙ AI 模型配置",
    "approvals.empty": "暂无待审批请求。当 Gemini 尝试写入、删除或执行命令时，会在此弹出确认卡片。",
    "approvals.highRisk": "高危操作",
    "approvals.expandDiff": "展开改动 Diff",
    "approvals.allowOnce": "允许一次",
    "approvals.confirmHighRisk": "再次点击确认放行",
    "approvals.deny": "拒绝",
    "ai.title": "AI 安全审核引擎（免 Key 默认可用 · 可选增强）",
    "ai.sub": "未填 API Key 时自动使用内置本地安全规则引擎；填写外部模型或本地 Ollama 后叠加语义审核",
    "ai.provider": "接口类型",
    "ai.providerOpenai": "OpenAI 兼容接口（OpenAI / DeepSeek / OpenRouter 等）",
    "ai.providerGemini": "Google Gemini API",
    "ai.providerOllama": "本地 Ollama（免 Key）",
    "ai.model": "审核模型（选填，推荐轻量快模型）",
    "ai.baseUrl": "API Base URL",
    "ai.apiKey": "API Key（选填，留空则使用内置本地规则引擎）",
    "ai.save": "保存配置",
    "ai.test": "测试连接",
    "ai.testing": "测试中...",
    "ai.configured": "本地规则 + {model}",
    "ai.notConfigured": "当前使用：内置本地规则引擎（免 Key）",
    "ai.risk.low": "AI 低危",
    "ai.risk.medium": "AI 中危",
    "ai.risk.high": "AI 高危",
    "ai.risk.critical": "AI 极高危",
    "ai.doubleConfirmTag": "需二次确认",
    "overview.taskProgress": "当前任务进度",
    "projects.title": "项目与权限",
    "projects.sub": "登记允许 Gemini 访问的本机目录，并按项目配置五态权限",
    "projects.add": "+ 添加工作区目录",
    "projects.list": "已登记工作区",
    "projects.count": "{n} 个项目",
    "projects.empty": "尚未登记项目目录，点击右上角「添加工作区目录」选择本机代码文件夹。",
    "projects.default": "默认",
    "projects.remove": "移除",
    "projects.noConns": "暂无已配对连接",
    "projects.needSetup": "请先启动服务、登记项目并完成 Gemini 配对，即可在此配置权限。",
    "projects.policy": "权限策略",
    "perm.read": "读取文件与搜索",
    "perm.write": "写入与补丁编辑",
    "perm.delete": "删除文件（进回收站）",
    "perm.command": "运行本机命令",
    "perm.push": "Git 推送（高危）",
    "perm.allow": "🟢 允许",
    "perm.ai_auto": "🔵 AI 自动放行",
    "perm.ai_assist": "🟣 AI 辅助审批",
    "perm.ask": "🟠 手动审批",
    "perm.deny": "🔴 拒绝",
    "perm.presetAsk": "预设：安全审批",
    "perm.presetAi": "预设：AI 智能托管",
    "perm.presetAllow": "预设：常用放开",
    "plugins.title": "插件与本地 MCP 聚合",
    "plugins.sub": "统一管理 Gemini-Bridge 内置插件与 GemBridge 本地 stdio MCP 聚合服务",
    "plugins.discover": "扫描本机 MCP",
    "plugins.refresh": "刷新状态",
    "plugins.builtinTitle": "内置核心能力（Gemini-Bridge）",
    "plugins.builtinSub": "关闭后立即拦截调用，新对话自动隐藏工具（无需重启软件）",
    "plugins.loadedCount": "{on}/{total} 个已启用",
    "plugins.builtinEmpty": "服务离线或暂未加载内置能力。启动服务后会自动显示内置核心能力。",
    "plugins.loaded": "已启用",
    "plugins.closed": "已关闭",
    "plugins.hubCardTitle": "本地 MCP 聚合",
    "plugins.hubCardSub": "聚合本机 stdio MCP 服务到当前连接，可按服务独立启停",
    "plugins.hubPausedMsg": "本地 MCP 聚合总开关已关闭：已聚合的外部服务均处于暂停状态，开启后立即恢复。",
    "plugins.presetsBtn": "常用预设",
    "plugins.permKey": "权限键：",
    "plugins.permHint": "（可在「项目与权限」设置三态）",
    "plugins.presetsTitle": "常用 MCP 预设",
    "plugins.presetsSub": "拨动开关即可自动添加并启用，关闭将暂停服务并保留配置",
    "plugins.added": "已添加",
    "plugins.inList": "已在列表",
    "plugins.quickAdd": "+ 一键添加",
    "plugins.discoverTitle": "本机发现的 MCP 配置",
    "plugins.serversTitle": "已聚合的本地 MCP 服务",
    "plugins.hubSummary": "{enabled} 启用 · {tools} 工具",
    "plugins.serversEmpty": "尚未添加任何本地 stdio MCP 服务。可点击上方「常用预设」或「扫描本机 MCP」。",
    "plugins.enabled": "已启用",
    "plugins.disabled": "已停用",
    "plugins.modeDirectShort": "直出",
    "plugins.modeCatalogShort": "目录",
    "plugins.toolsCount": "{n} 工具",
    "plugins.errorPrefix": "错误：",
    "plugins.disableBtn": "停用",
    "plugins.enableBtn": "启用",
    "plugins.toCatalog": "切目录",
    "plugins.toDirect": "切直出",
    "plugins.probeBtn": "探测工具",
    "plugins.deleteBtn": "删除",
    "plugins.manualAdd": "+ 手动添加自定义 stdio MCP 服务",
    "plugins.addName": "服务名称（字母/数字/下划线）",
    "plugins.addCmd": "启动命令（command）",
    "plugins.addArgs": "参数（空格分隔）",
    "plugins.addMode": "暴露模式",
    "plugins.modeCatalog": "目录模式（推荐，按需检索省上下文）",
    "plugins.modeDirect": "直出模式（直接注入工具列表）",
    "plugins.addSubmit": "添加服务",
    "cp.title": "快照回滚与活动日志",
    "cp.sub": "每次代码修改前自动留存快照，支持查看 Diff 与一键恢复",
    "cp.list": "改前自动快照（Checkpoints）",
    "cp.count": "{n} 条记录",
    "cp.empty": "暂无改前快照。后续每次通过 apply_patch / write_project_files 修改代码前都会自动留存。",
    "cp.filesCount": "{n} 文件",
    "cp.viewDiff": "查看 Diff",
    "cp.restore": "一键回滚",
    "cp.diff": "快照差异",
    "cp.activity": "最近工具调用活动",
    "cp.activityEmpty": "暂无活动记录",
    "common.refresh": "刷新",
    "common.close": "关闭",
    "common.collapse": "收起",
    "status.running": "服务运行中",
    "status.starting": "正在启动...",
    "status.stopping": "正在停止...",
    "status.stopped": "服务未运行",
    "status.error": "启动失败",
  },
  en: {
    "nav.overview": "Overview",
    "nav.approvals": "Approvals",
    "nav.projects": "Projects & Perms",
    "nav.plugins": "Plugins & MCP",
    "nav.checkpoints": "Checkpoints",
    "nav.settings": "Settings",
    "settings.title": "Settings",
    "settings.sub": "Configure Sidecar HUD display limits and maximize split ratio",
    "settings.hudTitle": "Sidecar HUD",
    "settings.hudMaxItems": "HUD Max Activity Items",
    "settings.hudMaxItemsDesc": "Shows 300 activity rows by default. Choose Unlimited to see all history.",
    "settings.unlimited": "Unlimited",
    "settings.hudMaxRatio": "HUD Maximize Split Ratio",
    "settings.hudMaxRatioDesc": "Width ratio between Gemini main window and Sidecar HUD when maximized",
    "settings.saved": "Settings saved",
    "settings.saveFailed": "Failed to save settings",
    "theme.light": "Light",
    "theme.sage": "Paper",
    "theme.dark": "Dark",
    "rail.pin": "Pin",
    "rail.pinned": "Pinned",
    "overview.title": "Connection & Service Overview",
    "overview.sub": "Manage local MCP service, Cloudflare Tunnel, secret-URL pairing & live tasks",
    "overview.openHud": "Sidecar HUD",
    "overview.endpoint": "MCP Endpoint",
    "overview.copyUrl": "Copy URL",
    "overview.testConn": "Test Connection",
    "overview.rotateSecret": "Rotate Secret",
    "overview.secretUrlLabel": "Client-compatible auth (256-bit secret URL, no pairing code or browser redirect)",
    "overview.approveLink": "Approve Pairing",
    "overview.pairingPlaceholder": "Paste browser pairing code or /owner/... link",
    "overview.tunnelCfg": "Tunnel & Auth Config",
    "overview.activeCalls": "Running Tool Calls",
    "overview.noEndpoint": "Service stopped — click Start Service above",
    "overview.secretBadge": "Secret URL (No Pairing)",
    "overview.activeCount": "{n} running",
    "overview.noActiveCalls": "No active local tool calls",
    "overview.forceStop": "Force Stop",
    "overview.statProjects": "Workspaces",
    "overview.statConns": "Connections",
    "overview.statPlugins": "Plugins",
    "diag.details": "Details ▾",
    "diag.collapse": "Hide ▴",
    "diag.rerun": "Rerun",
    "diag.probing": "Testing...",
    "diag.probingSummary": "Checking public tunnel handshake and local environment...",
    "svc.start": "Start Service",
    "svc.running": "● Running",
    "svc.starting": "◌ Starting...",
    "svc.restart": "Restart",
    "svc.stop": "Stop",
    "cfg.mode": "Run Mode",
    "cfg.modeTunnel": "Cloudflare Tunnel (Public HTTPS)",
    "cfg.modeServe": "Local Listen / Reverse Proxy (serve)",
    "cfg.auth": "Auth Mode",
    "cfg.authOauth": "Standard OAuth 2.1 (Browser Pairing)",
    "cfg.authSecret": "Secret URL Direct (Desktop App)",
    "cfg.origin": "Fixed Public Domain (Named Tunnel / Proxy, optional)",
    "cfg.token": "Cloudflare Tunnel Token (optional; blank = quick tunnel)",
    "cfg.port": "Listen Port (optional, default 47645)",
    "cfg.saveRestart": "Save & Restart",
    "cfg.openSkill": "Open Skill Folder",
    "approvals.title": "Approval Queue",
    "approvals.sub": "Review and approve high-risk writes, deletes, and local commands",
    "approvals.notifyOn": "🔔 Desktop Notify: ON",
    "approvals.notifyOff": "🔕 Desktop Notify: OFF",
    "approvals.aiCfgBtn": "⚙ AI Model Config",
    "approvals.empty": "No pending approvals. High-risk file writes, deletes, or shell commands will appear here.",
    "approvals.highRisk": "High Risk",
    "approvals.expandDiff": "Show Diff",
    "approvals.allowOnce": "Allow Once",
    "approvals.confirmHighRisk": "Click Again to Confirm",
    "approvals.deny": "Deny",
    "ai.title": "AI Safety Reviewer (Zero-Key Ready · Optional LLM)",
    "ai.sub": "Uses built-in local safety rules by default with no API key; optionally add an LLM or local Ollama",
    "ai.provider": "Provider Type",
    "ai.providerOpenai": "OpenAI-Compatible (OpenAI / DeepSeek / OpenRouter, etc.)",
    "ai.providerGemini": "Google Gemini API",
    "ai.providerOllama": "Local Ollama (No Key)",
    "ai.model": "Review Model (optional, fast lightweight model)",
    "ai.baseUrl": "API Base URL",
    "ai.apiKey": "API Key (optional; blank uses built-in local rules)",
    "ai.save": "Save Config",
    "ai.test": "Test Connection",
    "ai.testing": "Testing...",
    "ai.configured": "Local Rules + {model}",
    "ai.notConfigured": "Active: Built-in Local Rules (Zero-Key)",
    "ai.risk.low": "AI Low Risk",
    "ai.risk.medium": "AI Medium Risk",
    "ai.risk.high": "AI High Risk",
    "ai.risk.critical": "AI Critical Risk",
    "ai.doubleConfirmTag": "Double Confirm",
    "overview.taskProgress": "Current Task Progress",
    "projects.title": "Projects & Permissions",
    "projects.sub": "Register local folders and configure 5-state per-project permissions",
    "projects.add": "+ Add Workspace",
    "projects.list": "Registered Workspaces",
    "projects.count": "{n} projects",
    "projects.empty": "No workspace registered yet. Click '+ Add Workspace' to add a local folder.",
    "projects.default": "Default",
    "projects.remove": "Remove",
    "projects.noConns": "No paired connections",
    "projects.needSetup": "Start the service, register a workspace, and pair Gemini to configure permissions.",
    "projects.policy": "Permission Policy",
    "perm.read": "Read files & search",
    "perm.write": "Write & patch files",
    "perm.delete": "Delete files (to Trash)",
    "perm.command": "Run local commands",
    "perm.push": "Git push (high risk)",
    "perm.allow": "🟢 Allow",
    "perm.ai_auto": "🔵 AI Auto-Allow",
    "perm.ai_assist": "🟣 AI Assist",
    "perm.ask": "🟠 Manual Ask",
    "perm.deny": "🔴 Deny",
    "perm.presetAsk": "Preset: Safe Ask",
    "perm.presetAi": "Preset: AI Managed",
    "perm.presetAllow": "Preset: Dev Friendly",
    "plugins.title": "Plugins & Local MCP",
    "plugins.sub": "Manage built-in Gemini-Bridge capabilities and local stdio MCP servers",
    "plugins.discover": "Scan Local MCP",
    "plugins.refresh": "Refresh",
    "plugins.builtinTitle": "Built-in Core Capabilities",
    "plugins.loadedCount": "{n} loaded",
    "plugins.builtinEmpty": "Service offline or no built-in plugins loaded. Start the service to view capabilities.",
    "plugins.loaded": "Loaded",
    "plugins.permKey": "Permission key: ",
    "plugins.permHint": " (configure in Projects & Perms)",
    "plugins.hubCardTitle": "Local MCP Aggregation",
    "plugins.hubCardSub": "Aggregate local stdio MCP servers and toggle each server independently",
    "plugins.presetsBtn": "Presets",
    "plugins.presetsTitle": "Quick-Add Popular MCP Presets",
    "plugins.presetsSub": "Click to add to Local MCP Aggregation (auto-bridged to active Gemini connections)",
    "plugins.added": "Added",
    "plugins.inList": "Configured",
    "plugins.quickAdd": "+ Quick Add",
    "plugins.discoverTitle": "Discovered Local MCP Configs",
    "plugins.serversTitle": "Aggregated Local MCP Servers",
    "plugins.hubSummary": "{enabled} enabled · {tools} tools",
    "plugins.serversEmpty": "No local stdio MCP servers configured yet. Click 'Scan Local MCP' or add a preset above.",
    "plugins.enabled": "Enabled",
    "plugins.disabled": "Disabled",
    "plugins.modeDirectShort": "Direct",
    "plugins.modeCatalogShort": "Catalog",
    "plugins.toolsCount": "{n} tools",
    "plugins.errorPrefix": "Error: ",
    "plugins.disableBtn": "Disable",
    "plugins.enableBtn": "Enable",
    "plugins.toCatalog": "To Catalog",
    "plugins.toDirect": "To Direct",
    "plugins.probeBtn": "Probe Tools",
    "plugins.deleteBtn": "Delete",
    "plugins.manualAdd": "+ Manually Add Custom stdio MCP Server",
    "plugins.addName": "Server Name (letters/digits/underscore)",
    "plugins.addCmd": "Command",
    "plugins.addArgs": "Arguments (space-separated)",
    "plugins.addMode": "Exposure Mode",
    "plugins.modeCatalog": "Catalog Mode (recommended, saves context)",
    "plugins.modeDirect": "Direct Mode (expose tools directly)",
    "plugins.addSubmit": "Add Server",
    "cp.title": "Checkpoints & Activity",
    "cp.sub": "Automatic pre-edit snapshots with diff inspection and safe rollback",
    "cp.list": "Pre-Edit Checkpoints",
    "cp.count": "{n} records",
    "cp.empty": "No pre-edit snapshots yet. Snapshots are saved automatically before code edits.",
    "cp.filesCount": "{n} files",
    "cp.viewDiff": "View Diff",
    "cp.restore": "Rollback",
    "cp.diff": "Snapshot Diff",
    "cp.activity": "Recent Activity",
    "cp.activityEmpty": "No recent activity",
    "common.refresh": "Refresh",
    "common.close": "Close",
    "common.collapse": "Hide",
    "status.running": "Service Running",
    "status.starting": "Starting...",
    "status.stopping": "Stopping...",
    "status.stopped": "Service Stopped",
    "status.error": "Startup Failed",
  },
};

function t(key, vars = {}) {
  const dict = I18N[state.lang] || I18N["zh-CN"];
  let str = dict[key] || I18N["zh-CN"][key] || key;
  for (const [k, v] of Object.entries(vars)) {
    str = str.replaceAll(`{${k}}`, String(v ?? ""));
  }
  return str;
}

function formatLocalTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function applyLanguage(lang) {
  state.lang = lang === "en" ? "en" : "zh-CN";
  localStorage.setItem("gb_plus_lang", state.lang);
  document.documentElement.lang = state.lang;
  document.querySelectorAll("[data-i18n]").forEach((el) => {
    const key = el.getAttribute("data-i18n");
    if (key) el.textContent = t(key);
  });
  document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
    const key = el.getAttribute("data-i18n-placeholder");
    if (key) el.setAttribute("placeholder", t(key));
  });
  document.querySelectorAll("[data-lang-chip]").forEach((chip) => {
    chip.classList.toggle("active", chip.dataset.langChip === state.lang);
  });
  renderRail();
  renderOverview();
  renderApprovals();
  renderNotifyButton();
  renderAiConfigStatus();
  renderProjects();
  renderBuiltinPlugins();
  if (state.hub) renderHub();
  renderCheckpoints();
  renderActivity();
}

const state = {
  view: "overview",
  theme: localStorage.getItem("gb_plus_theme") || "light",
  lang: localStorage.getItem("gb_plus_lang") || "zh-CN",
  desktop: null,
  dashboard: null,
  approvals: [],
  activity: [],
  hub: null,
  discovered: [],
  checkpoints: [],
  tasks: null,
  aiConfig: null,
  aiConfigLoaded: false,
  desktopNotify: true,
  armedApprovalIds: new Set(),
  armedHubRemove: null,
  tokenPolicyExpanded: false,
  expandedHubServers: new Set(),
  expandedToolDetails: new Set(),
  selectedProjectId: null,
  selectedConnId: null,
  prefsLoaded: false,
  polling: null,
};

const GB_CHEVRON_SVG = `<svg class="gb-chevron-svg" data-collapse-caret viewBox="0 0 12 12" aria-hidden="true"><path d="M3 1.8 L10 6 L3 10.2 Z" fill="currentColor"/></svg>`;

const engines = createEnginesPanel({
  state, dispatch, t, toast, esc, chevronSvg: GB_CHEVRON_SVG,
  renderBuiltinPlugins: () => renderBuiltinPlugins(),
  syncBuiltinSig: () => syncBuiltinSig(),
});
const hub = createHubPanel({
  state, dispatch, t, toast, esc, chevronSvg: GB_CHEVRON_SVG,
  renderMultiEngineCard: engines.renderMultiEngineCard,
  populateMultiEngineModelSelects: engines.populateMultiEngineModelSelects,
});
const { refreshHub, renderBuiltinPlugins, renderHub, syncBuiltinSig } = hub;
const projects = createProjectsPanel({ state, api, dispatch, t, toast, esc, refreshAll });
const { renderProjects } = projects;

function api() {
  return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
}

async function dispatch(op, extra = {}) {
  const bridge = api();
  if (!bridge) return { ok: false, error: { message: "Desktop bridge API unavailable" } };
  return await bridge.dispatch({ v: 1, op, ...extra });
}

function toast(msg, isError = false) {
  const wrap = document.getElementById("toast-wrap");
  if (!wrap) return;
  const el = document.createElement("div");
  el.className = "toast" + (isError ? " err" : "");
  el.textContent = msg;
  wrap.appendChild(el);
  setTimeout(() => el.remove(), 3200);
}

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function applyTheme(theme) {
  state.theme = ["light", "sage", "dark"].includes(theme) ? theme : "light";
  localStorage.setItem("gb_plus_theme", state.theme);
  if (state.theme === "light") {
    document.documentElement.removeAttribute("data-theme");
  } else {
    document.documentElement.setAttribute("data-theme", state.theme);
  }
  document.querySelectorAll(".theme-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.theme === state.theme);
  });
}

function switchView(view) {
  state.view = view;
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === view);
  });
  document.querySelectorAll(".view").forEach((sec) => {
    sec.classList.toggle("active", sec.id === `view-${view}`);
  });
  if (view === "plugins") refreshHub();
  if (view === "checkpoints") refreshCheckpointsAndActivity();
  if (view === "settings") loadConsoleSettings();
}

function selectMaxItems(select, value) {
  const selected = String(value ?? 300);
  select.querySelector("[data-legacy-limit]")?.remove();
  if (!Array.from(select.options).some((option) => option.value === selected)) {
    const legacy = new Option(selected, selected);
    legacy.dataset.legacyLimit = "";
    select.add(legacy);
  }
  select.value = selected;
}

let consoleSettingsWrite = Promise.resolve();
let themeRevision = 0;

async function loadConsoleSettings({ applySavedTheme = false } = {}) {
  const bridge = api();
  if (!bridge || !bridge.get_console_settings) return;
  const revision = themeRevision;
  try {
    await consoleSettingsWrite;
    const res = await bridge.get_console_settings();
    if (!res || !res.ok) return;
    if (applySavedTheme && revision === themeRevision && res.theme) applyTheme(res.theme);
    const maxEl = document.getElementById("set-hud-max-items");
    const ratioEl = document.getElementById("set-hud-max-ratio");
    if (maxEl && document.activeElement !== maxEl) {
      selectMaxItems(maxEl, res.hudMaxItems);
    }
    if (ratioEl && document.activeElement !== ratioEl) {
      ratioEl.value = String(res.hudMaxSplitRatio || "3:1");
    }
  } catch (_e) {
    // ignore
  }
}

async function saveConsoleSettings(patch) {
  const bridge = api();
  if (!bridge || !bridge.save_console_settings) return;
  try {
    const write = consoleSettingsWrite.then(() => bridge.save_console_settings(patch));
    consoleSettingsWrite = write.catch(() => {});
    const res = await write;
    if (!res || !res.ok) {
      toast(res?.error || t("settings.saveFailed"), true);
      return;
    }
    if ("theme" in patch) return;
    const maxEl = document.getElementById("set-hud-max-items");
    const ratioEl = document.getElementById("set-hud-max-ratio");
    if (maxEl && "hudMaxItems" in patch && res.hudMaxItems !== undefined) {
      selectMaxItems(maxEl, res.hudMaxItems);
    }
    if (ratioEl && "hudMaxSplitRatio" in patch && res.hudMaxSplitRatio) ratioEl.value = String(res.hudMaxSplitRatio);
    toast(t("settings.saved"));
  } catch (err) {
    toast(err?.message || t("settings.saveFailed"), true);
  }
}

// Desktop callbacks invoked by Python desktop_ui.py
window.__geminiBridgeDesktopFocusApprovals = () => {
  switchView("approvals");
  refreshAll();
};
window.__geminiBridgeDesktopSyncPin = (pinned) => {
  const btn = document.getElementById("btn-pin");
  if (btn) {
    btn.classList.toggle("active-pin", !!pinned);
    btn.textContent = pinned ? t("rail.pinned") : t("rail.pin");
  }
};

let _refreshInFlight = false;

async function refreshAll() {
  const bridge = api();
  if (!bridge || _refreshInFlight) return;
  _refreshInFlight = true;
  try {
    const [desk, dashRes, appRes, taskRes, hudSt] = await Promise.all([
      bridge.get_desktop_info(),
      dispatch("dashboard.get"),
      dispatch("approvals.list"),
      dispatch("tasks.get"),
      bridge.hud_state ? bridge.hud_state() : Promise.resolve(null),
    ]);
    state.desktop = desk;
    state.hudState = hudSt;
    if (desk && desk.prefs && typeof desk.prefs.desktopNotify === "boolean") {
      state.desktopNotify = desk.prefs.desktopNotify;
    }
    if (dashRes.ok) state.dashboard = dashRes.data;
    if (appRes.ok) state.approvals = appRes.data.items || [];
    if (taskRes.ok) state.tasks = taskRes.data;
    if (!state.aiConfigLoaded) {
      await loadAiConfig();
    }
    renderRail();
    renderHudButton();
    renderOverview();
    renderApprovals();
    renderNotifyButton();
    renderProjects();
    renderBuiltinPlugins();
    if (state.view === "plugins" && !state.hub) await refreshHub();
    if (state.view === "checkpoints") await refreshCheckpointsAndActivity();
  } catch (err) {
    console.error("refreshAll failed", err);
  } finally {
    _refreshInFlight = false;
  }
}

function renderHudButton() {
  const dot = document.getElementById("hud-btn-dot");
  const label = document.getElementById("hud-btn-label");
  const btn = document.getElementById("btn-open-hud");
  if (!dot || !label || !btn) return;
  const st = state.hudState || {};
  const isEn = state.lang === "en";
  if (st.open && st.minimized) {
    dot.style.background = "#d97706";
    label.textContent = st.minimizedByTarget
      ? (isEn ? "HUD Minimized with Host" : "侧窗已随主窗最小化")
      : (isEn ? "HUD Minimized" : "侧窗已最小化");
    btn.title = isEn ? "Click to restore Sidecar HUD (and host window)" : "点击唤出伴随侧窗（若主窗最小化将联动唤出）";
  } else if (st.open) {
    dot.style.background = "#16a34a";
    label.textContent = isEn ? "Sidecar HUD Open" : "侧窗已开启";
    btn.title = isEn ? "Sidecar HUD is open; click to focus" : "伴随侧窗已开启，点击聚焦到前台";
  } else {
    dot.style.background = "var(--muted)";
    label.textContent = isEn ? "Open Sidecar HUD" : "打开伴随侧窗";
    btn.title = isEn ? "Open magnetic Sidecar HUD" : "打开独立磁吸伴随侧窗 (HUD)";
  }
}

async function loadAiConfig() {
  const res = await dispatch("review.config.get");
  if (!res.ok || !res.data) return;
  state.aiConfig = res.data;
  state.aiConfigLoaded = true;
  const prov = document.getElementById("ai-provider");
  const url = document.getElementById("ai-base-url");
  const model = document.getElementById("ai-model");
  const key = document.getElementById("ai-api-key");
  if (prov) prov.value = res.data.provider || "openai";
  if (url) url.value = res.data.baseUrl || "";
  if (model) model.value = res.data.model || "";
  if (key) {
    key.value = "";
    key.placeholder = res.data.hasApiKey ? res.data.apiKeyMasked : "sk-...";
  }
  renderAiConfigStatus();
}

function renderAiConfigStatus() {
  const el = document.getElementById("ai-cfg-status");
  if (!el || !state.aiConfig) return;
  el.style.color = "var(--ok-text, #1b7f4b)";
  if (state.aiConfig.configured) {
    el.textContent = t("ai.configured", { model: window.formatModelLabel({ model: state.aiConfig.model }) });
  } else {
    el.textContent = t("ai.notConfigured");
  }
}

function renderNotifyButton() {
  const btn = document.getElementById("btn-desktop-notify");
  if (!btn) return;
  btn.classList.toggle("notify-on", !!state.desktopNotify);
  btn.textContent = state.desktopNotify ? t("approvals.notifyOn") : t("approvals.notifyOff");
}

async function refreshCheckpointsAndActivity() {
  const [cpRes, actRes] = await Promise.all([
    dispatch("checkpoints.list", { limit: 30 }),
    dispatch("activity.list", { cursor: null }),
  ]);
  if (cpRes.ok) state.checkpoints = cpRes.data.items || [];
  if (actRes.ok) state.activity = actRes.data.items || [];
  renderCheckpoints();
  renderActivity();
}

function renderRail() {
  const desk = state.desktop || {};
  const lc = desk.lifecycle || "stopped";
  const dot = document.getElementById("rail-dot");
  const txt = document.getElementById("rail-status-text");
  dot.className = "dot " + (lc === "running" ? "ok" : lc === "starting" ? "warn" : lc === "error" ? "err" : "");
  const labels = {
    running: t("status.running"),
    starting: t("status.starting"),
    stopping: t("status.stopping"),
    stopped: t("status.stopped"),
    error: t("status.error"),
  };
  txt.textContent = labels[lc] || lc;

  const badge = document.getElementById("nav-badge-approvals");
  const pending = state.approvals.filter((x) => x.status === "pending").length;
  badge.textContent = String(pending);
  badge.classList.toggle("hidden", pending === 0);

  if (state.hub) {
    const hb = document.getElementById("nav-badge-hub");
    hb.textContent = String(state.hub.enabled_servers || 0);
    hb.classList.toggle("hidden", !state.hub.enabled_servers);
  }
  window.__geminiBridgeDesktopSyncPin(!!desk.alwaysOnTop);
}

function renderOverview() {
  const desk = state.desktop || {};
  const dash = state.dashboard || {};
  const lc = desk.lifecycle || "stopped";
  const running = lc === "running" || lc === "starting";

  const startBtn = document.getElementById("btn-svc-start");
  startBtn.disabled = running || !desk.canControlService;
  startBtn.classList.remove("btn-primary", "btn-running", "btn-starting");
  if (lc === "running") {
    startBtn.classList.add("btn-running");
    startBtn.textContent = t("svc.running");
  } else if (lc === "starting") {
    startBtn.classList.add("btn-starting");
    startBtn.textContent = t("svc.starting");
  } else {
    startBtn.classList.add("btn-primary");
    startBtn.textContent = t("svc.start");
  }
  document.getElementById("btn-svc-stop").disabled = !running || !desk.canControlService;
  document.getElementById("btn-svc-restart").disabled = !desk.canControlService;

  const errBox = document.getElementById("ov-error");
  if (desk.startupError) {
    errBox.textContent = desk.startupError;
    errBox.classList.remove("hidden");
  } else {
    errBox.classList.add("hidden");
  }

  const endpoint = desk.mcpEndpoint || (dash.service && dash.service.origin ? `${dash.service.origin}/mcp` : "");
  document.getElementById("ov-mcp-url").textContent = endpoint || t("overview.noEndpoint");
  document.getElementById("btn-copy-mcp").disabled = !endpoint;
  const testBtn = document.getElementById("btn-test-conn");
  if (testBtn && !testBtn.dataset.probing) testBtn.disabled = false;

  const isSecret = desk.authMode === "secret-url";
  const authBadge = document.getElementById("ov-auth-badge");
  authBadge.textContent = isSecret ? t("overview.secretBadge") : "OAuth 2.1";
  authBadge.className = "pill " + (isSecret ? "ok" : "");
  document.getElementById("btn-rotate-secret").classList.toggle("hidden", !isSecret);
  document.getElementById("ov-pairing-row").classList.toggle("hidden", isSecret);
  document.getElementById("chk-secret-url").checked = isSecret;

  if (!state.prefsLoaded && desk.prefs) {
    state.prefsLoaded = true;
    document.getElementById("cfg-mode").value = desk.prefs.mode || "tunnel";
    document.getElementById("cfg-auth").value = desk.prefs.authMode || "secret-url";
    document.getElementById("cfg-origin").value = desk.prefs.origin || "";
    document.getElementById("cfg-token").value = desk.prefs.tunnelToken || "";
    document.getElementById("cfg-port").value = desk.prefs.port || "";
  }

  const meta = dash.service && dash.service.port ? `127.0.0.1:${dash.service.port} · v${dash.service.version || ""}` : "";
  document.getElementById("ov-service-meta").textContent = meta;

  const active = dash.activeCalls || [];
  document.getElementById("ov-active-count").textContent = t("overview.activeCount", { n: active.length });
  const activeEl = document.getElementById("ov-active-list");
  if (!active.length) {
    activeEl.innerHTML = `<div class="empty-state">${esc(t("overview.noActiveCalls"))}</div>`;
  } else {
    activeEl.innerHTML = active
      .map(
        (c) => `
      <div class="row-item">
        <div class="row-main">
          <div class="row-title">${esc(c.action)} <span class="pill">${esc(c.projectId || "")}</span></div>
          <div class="row-sub">${esc(formatLocalTime(c.startedAt))}</div>
        </div>
        ${c.stoppable ? `<button type="button" class="btn btn-danger-soft btn-xs" data-stop-call="${esc(c.id)}">${esc(t("overview.forceStop"))}</button>` : ""}
      </div>`
      )
      .join("");
  }

  const progBox = document.getElementById("ov-task-progress");
  const tk = state.tasks;
  if (progBox) {
    const total = (tk && tk.stats && tk.stats.total) || 0;
    const completed = (tk && tk.stats && tk.stats.completed) || 0;
    const pct = (tk && tk.stats && tk.stats.percent) || 0;
    const title = (tk && tk.title) || t("overview.taskProgress");
    const latest = tk && tk.latestReport;
    if (!total && !latest) {
      progBox.classList.add("hidden");
      progBox.innerHTML = "";
    } else {
      progBox.classList.remove("hidden");
      progBox.innerHTML = `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
          <span class="small" style="font-weight:600;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${esc(title)}">${esc(title)}</span>
          ${total ? `<span class="pill ok" style="flex-shrink:0;">${completed}/${total} · ${pct}%</span>` : ""}
        </div>
        ${total ? `<div class="progress-track"><div class="progress-fill" style="width:${pct}%"></div></div>` : ""}
        ${latest ? `<div class="small muted">${latest.phase ? `<strong>[${esc(latest.phase)}]</strong> ` : ""}${esc(latest.message || "")}</div>` : ""}
      `;
    }
  }

  const projects = (dash.projects || []).length;
  const conns = (dash.connections || []).length;
  const plugins = (dash.plugins || []).length;
  document.getElementById("ov-stats").innerHTML = `
    <div class="stat-box"><div class="stat-val">${projects}</div><div class="stat-lbl">${esc(t("overview.statProjects"))}</div></div>
    <div class="stat-box"><div class="stat-val">${conns}</div><div class="stat-lbl">${esc(t("overview.statConns"))}</div></div>
    <div class="stat-box"><div class="stat-val">${plugins}</div><div class="stat-lbl">${esc(t("overview.statPlugins"))}</div></div>
  `;
}

function renderApprovals() {
  const el = document.getElementById("approvals-list");
  const pending = state.approvals.filter((x) => x.status === "pending");
  if (!pending.length) {
    el.innerHTML = `<div class="empty-state">${esc(t("approvals.empty"))}</div>`;
    return;
  }
  el.innerHTML = pending
    .map((item) => {
      const rev = item.aiReview || null;
      const revRisk = rev && rev.risk ? rev.risk : "";
      const high = item.risk === "high" || revRisk === "high" || revRisk === "critical";
      const needDouble = Boolean(rev && rev.requireDoubleConfirm);
      const armed = state.armedApprovalIds.has(item.id);
      const opts = (item.allowOptions || [])
        .map(
          (o) =>
            `<button type="button" class="btn btn-secondary btn-sm" data-decide-id="${esc(item.id)}" data-decision="${esc(o.decision)}">${esc(o.label)}</button>`
        )
        .join("");
      const aiHtml = rev
        ? `<div class="ai-review-box risk-${esc(revRisk || "medium")}">
            <div class="ai-review-head">
              <span class="pill ${revRisk === "low" ? "ok" : revRisk === "medium" ? "warn" : "danger"}">${esc(t(`ai.risk.${revRisk}`) || revRisk)}</span>
              ${rev.model ? `<span class="small muted">${esc(window.formatModelLabel({ model: rev.model }))}</span>` : ""}
              ${needDouble ? `<span class="pill danger">${esc(t("ai.doubleConfirmTag"))}</span>` : ""}
              <span>${esc(rev.summary || "")}</span>
            </div>
            ${rev.reason ? `<div class="ai-review-reason">${esc(rev.reason)}</div>` : ""}
          </div>`
        : "";
      return `
      <div class="approval-card ${high ? "high-risk" : ""}">
        <div class="row-title">
          <span>${esc(item.actionLabel || item.action)}</span>
          <span class="pill ${high ? "danger" : ""}">${high ? esc(t("approvals.highRisk")) : esc(item.projectId || "")}</span>
          <span class="muted small">${esc(item.source || "")}</span>
        </div>
        ${aiHtml}
        ${item.impact ? `<div class="small muted">${esc(item.impact)}</div>` : ""}
        ${item.command ? `<pre class="code-block">$ ${esc(item.command)}${item.cwd ? `\n# cwd: ${esc(item.cwd)}` : ""}</pre>` : ""}
        ${item.targets && item.targets.length && !item.command ? `<div class="row-sub">${item.targets.map(esc).join(" · ")}</div>` : ""}
        ${item.diff ? `<details><summary class="small muted" style="cursor:pointer;">${esc(t("approvals.expandDiff"))}</summary><pre class="code-block" style="margin-top:8px;">${esc(item.diff)}</pre></details>` : ""}
        <div class="row-actions">
          <button type="button" class="btn ${armed ? "btn-danger-soft" : "btn-primary"} btn-sm" data-decide-id="${esc(item.id)}" data-decision="allow_once" ${needDouble ? 'data-double-confirm="1"' : ""}>${esc(armed ? t("approvals.confirmHighRisk") : t("approvals.allowOnce"))}</button>
          ${opts}
          <button type="button" class="btn btn-danger-soft btn-sm" data-decide-id="${esc(item.id)}" data-decision="deny">${esc(t("approvals.deny"))}</button>
        </div>
      </div>`;
    })
    .join("");
}

function renderCheckpoints() {
  const el = document.getElementById("cp-list");
  document.getElementById("cp-count").textContent = t("cp.count", { n: state.checkpoints.length });
  if (!state.checkpoints.length) {
    el.innerHTML = `<div class="empty-state">${esc(t("cp.empty"))}</div>`;
    return;
  }
  el.innerHTML = state.checkpoints
    .map(
      (cp) => `
    <div class="row-item">
      <div class="row-main">
        <div class="row-title">${esc(cp.action)} <span class="pill">${esc(t("cp.filesCount", { n: cp.fileCount }))}</span> <span class="small muted">${esc(formatLocalTime(cp.createdAt))}</span></div>
        <div class="row-sub">${(cp.files || []).map((f) => esc(f.path)).join(" · ")}</div>
      </div>
      <div class="row-actions">
        <button type="button" class="btn btn-secondary btn-xs" data-cp-diff="${esc(cp.id)}">${esc(t("cp.viewDiff"))}</button>
        <button type="button" class="btn btn-danger-soft btn-xs" data-cp-restore="${esc(cp.id)}">${esc(t("cp.restore"))}</button>
      </div>
    </div>`
    )
    .join("");
}

function renderActivity() {
  const el = document.getElementById("activity-list");
  if (!state.activity.length) {
    el.innerHTML = `<div class="empty-state">${esc(t("cp.activityEmpty"))}</div>`;
    return;
  }
  el.innerHTML = state.activity
    .slice(0, 25)
    .map(
      (a) => `
    <div class="row-item">
      <div class="row-main">
        <div class="row-title">${esc(a.action || a.type || "event")} <span class="pill">${esc(a.status || a.decision || "")}</span></div>
        <div class="row-sub">${esc(formatLocalTime(a.createdAt))} · ${esc(a.projectId || "")}</div>
      </div>
    </div>`
    )
    .join("");
}

function readServiceForm() {
  const portRaw = document.getElementById("cfg-port").value.trim();
  return {
    mode: document.getElementById("cfg-mode").value,
    authMode: document.getElementById("cfg-auth").value,
    origin: document.getElementById("cfg-origin").value.trim(),
    tunnelToken: document.getElementById("cfg-token").value.trim(),
    port: portRaw ? Number(portRaw) : null,
  };
}

function bindEvents() {
  document.getElementById("main-nav").addEventListener("click", (e) => {
    const btn = e.target.closest(".nav-item");
    if (btn && btn.dataset.view) switchView(btn.dataset.view);
  });

  document.querySelectorAll(".theme-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      themeRevision++;
      applyTheme(btn.dataset.theme);
      saveConsoleSettings({ theme: state.theme });
    });
  });
  window.addEventListener("storage", (event) => {
    if (event.key === "gb_plus_theme") {
      themeRevision++;
      applyTheme(localStorage.getItem("gb_plus_theme"));
    }
  });

  const openHudBtn = document.getElementById("btn-open-hud");
  if (openHudBtn) {
    openHudBtn.addEventListener("click", async () => {
      const bridge = api();
      if (!bridge || !bridge.open_hud) return toast("当前模式不支持伴随侧窗", true);
      const res = await bridge.open_hud();
      if (!res.ok) toast(res.error || "打开伴随侧窗失败", true);
      if (bridge.hud_state) {
        state.hudState = await bridge.hud_state();
        renderHudButton();
      }
    });
  }

  document.getElementById("btn-pin").addEventListener("click", async () => {
    const bridge = api();
    if (!bridge) return;
    const next = !(state.desktop && state.desktop.alwaysOnTop);
    const res = await bridge.set_always_on_top(next);
    if (res.ok) {
      if (state.desktop) state.desktop.alwaysOnTop = res.alwaysOnTop;
      window.__geminiBridgeDesktopSyncPin(res.alwaysOnTop);
    }
  });

  document.getElementById("btn-lang").addEventListener("click", async (e) => {
    const chip = e.target.closest("[data-lang-chip]");
    const next = chip ? (chip.dataset.langChip === "en" ? "en" : "zh-CN") : (state.lang === "zh-CN" ? "en" : "zh-CN");
    if (next === state.lang && chip) return;
    applyLanguage(next);
    const res = await dispatch("prefs.setLanguage", { lang: next });
    if (res.ok) {
      toast(next === "en" ? "Language switched to English" : "界面语言已切换为简体中文");
    }
  });

  const maxItemsSelect = document.getElementById("set-hud-max-items");
  maxItemsSelect?.addEventListener("change", () => {
    saveConsoleSettings({ hudMaxItems: Number(maxItemsSelect.value) });
  });

  const maxRatioSelect = document.getElementById("set-hud-max-ratio");
  if (maxRatioSelect) {
    maxRatioSelect.addEventListener("change", () => {
      saveConsoleSettings({ hudMaxSplitRatio: maxRatioSelect.value });
    });
  }

  document.getElementById("btn-svc-start").addEventListener("click", async () => {
    const res = await api().start_service(readServiceForm());
    toast(res.ok ? "正在启动服务..." : res.error || "启动失败", !res.ok);
    await refreshAll();
  });

  document.getElementById("btn-svc-stop").addEventListener("click", async () => {
    const res = await api().stop_service();
    toast(res.ok ? "服务已停止" : res.error || "停止失败", !res.ok);
    await refreshAll();
  });

  const restartFn = async () => {
    const res = await api().restart_service(readServiceForm());
    toast(res.ok ? "配置已保存，正在重启服务..." : res.error || "重启失败", !res.ok);
    await refreshAll();
  };
  document.getElementById("btn-svc-restart").addEventListener("click", restartFn);
  document.getElementById("btn-save-restart").addEventListener("click", restartFn);

  document.getElementById("btn-copy-mcp").addEventListener("click", async () => {
    const url = document.getElementById("ov-mcp-url").textContent.trim();
    if (!url || !url.startsWith("http")) return;
    const res = await api().copy_text(url);
    toast(res.ok ? "已复制 MCP 地址到剪贴板" : "复制失败", !res.ok);
  });

  const setDiagExpanded = (expanded, animate = false) => {
    const grid = document.getElementById("diag-grid");
    const toggle = document.getElementById("btn-diag-toggle");
    if (!grid || !toggle) return;
    window.collapseAnim.show(grid, expanded, "hidden", animate);
    toggle.setAttribute("aria-expanded", expanded ? "true" : "false");
    toggle.textContent = expanded ? t("diag.collapse") : t("diag.details");
  };

  const runDiagnostics = async () => {
    const btn = document.getElementById("btn-test-conn");
    const rerunBtn = document.getElementById("btn-diag-rerun");
    const card = document.getElementById("diag-card");
    const summary = document.getElementById("diag-summary");
    const grid = document.getElementById("diag-grid");
    const url = document.getElementById("ov-mcp-url").textContent.trim();
    const desk = state.desktop || {};
    const port = (state.dashboard && state.dashboard.service && state.dashboard.service.port)
      || document.getElementById("cfg-port").value.trim()
      || null;
    const wasExpanded = grid && !grid.classList.contains("hidden");

    btn.dataset.probing = "1";
    btn.disabled = true;
    btn.textContent = t("diag.probing");
    if (rerunBtn) rerunBtn.disabled = true;
    card.classList.remove("hidden", "ok", "warn", "err");
    summary.style.color = "var(--muted, #666)";
    summary.textContent = t("diag.probingSummary");

    try {
      const res = await dispatch("net.doctor", {
        endpoint: url.startsWith("http") ? url : "",
        authMode: desk.authMode || document.getElementById("cfg-auth").value || "secret-url",
        port,
      });
      const ts = new Date().toLocaleTimeString([], { hour12: false });
      if (!res.ok) {
        const msg = res.error?.message || "连通与环境自检调用失败";
        card.classList.add("err");
        summary.style.color = "var(--danger, #c62828)";
        summary.textContent = `✗ ${msg} · ${ts}`;
        grid.innerHTML = "";
        setDiagExpanded(false);
        toast(msg, true);
        return;
      }

      const checks = (res.data && res.data.checks) || [];
      const okCount = checks.filter((c) => c.status === "ok").length;
      const errItem = checks.find((c) => c.status === "error");
      const warnItem = checks.find((c) => c.status === "warn");
      const epCheck = checks.find((c) => c.id === "endpoint");
      const latencyText = epCheck && typeof epCheck.latencyMs === "number" ? `公网握手 ${epCheck.latencyMs} ms` : "";

      if (errItem) {
        card.classList.add("err");
        summary.style.color = "var(--danger, #c62828)";
        summary.textContent = `✗ ${okCount}/${checks.length} 正常 · ${errItem.label}异常 · ${ts}`;
      } else if (warnItem) {
        card.classList.add("warn");
        summary.style.color = "#b26a00";
        summary.textContent = `⚠ ${okCount}/${checks.length} 正常 · ${latencyText || warnItem.label + "提示"} · ${ts}`;
      } else {
        card.classList.add("ok");
        summary.style.color = "var(--ok, #1b7f4b)";
        summary.textContent = `✓ ${okCount}/${checks.length} 全部正常${latencyText ? ` · ${latencyText}` : ""} · ${ts}`;
      }

      grid.innerHTML = checks
        .map((c) => {
          const icon = c.status === "ok" ? "✓" : c.status === "warn" ? "⚠" : "✗";
          const color = c.status === "ok" ? "var(--ok, #1b7f4b)" : c.status === "warn" ? "#b26a00" : "var(--danger, #c62828)";
          return `
        <div class="diag-item">
          <div class="diag-item-title"><span style="color:${color};font-weight:700;">${icon}</span> ${esc(c.label)}</div>
          <div class="diag-item-detail">${esc(c.detail || "")}</div>
        </div>`;
        })
        .join("");

      setDiagExpanded(Boolean(errItem) || wasExpanded);
      toast(
        errItem ? `${errItem.label}异常，已展开详情` : (latencyText ? `公网连通正常（${latencyText}）` : "环境自检完成"),
        Boolean(errItem),
      );
    } finally {
      delete btn.dataset.probing;
      btn.disabled = false;
      btn.textContent = t("overview.testConn");
      if (rerunBtn) rerunBtn.disabled = false;
    }
  };

  document.getElementById("btn-test-conn").addEventListener("click", runDiagnostics);
  document.getElementById("btn-diag-rerun").addEventListener("click", runDiagnostics);
  const toggleDiagnostics = () => {
    setDiagExpanded(document.getElementById("btn-diag-toggle").getAttribute("aria-expanded") !== "true", true);
  };
  document.getElementById("btn-diag-toggle").addEventListener("click", toggleDiagnostics);
  document.getElementById("diag-summary").addEventListener("click", toggleDiagnostics);
  document.getElementById("btn-diag-close").addEventListener("click", () => {
    document.getElementById("diag-card").classList.add("hidden");
    setDiagExpanded(false);
  });

  document.getElementById("btn-rotate-secret").addEventListener("click", async () => {
    const res = await api().rotate_secret_url();
    toast(res.message || (res.ok ? "私密链接已重置" : "重置失败"), !res.ok);
    await refreshAll();
  });

  document.getElementById("chk-secret-url").addEventListener("change", async (e) => {
    const nextAuth = e.target.checked ? "secret-url" : "oauth";
    document.getElementById("cfg-auth").value = nextAuth;
    const desk = state.desktop || {};
    const running = desk.lifecycle === "running" || desk.lifecycle === "starting";
    if (running && desk.canControlService) {
      const res = await api().restart_service(readServiceForm());
      toast(res.ok ? `已切换为${nextAuth === "secret-url" ? "私密直连（免配对码）" : "OAuth 2.1"}并重启服务` : res.error || "切换失败", !res.ok);
      await refreshAll();
    }
  });

  document.getElementById("btn-approve-link").addEventListener("click", async () => {
    const input = document.getElementById("input-pairing-code");
    const res = await api().approve_link(input.value);
    toast(res.message || res.error || (res.ok ? "配对已确认" : "配对失败"), !res.ok);
    if (res.ok) input.value = "";
    await refreshAll();
  });

  document.getElementById("btn-open-skill").addEventListener("click", async () => {
    const res = await api().open_skill_folder();
    if (!res.ok) toast(res.error || "打开失败", true);
  });

  projects.bindEvents();

  document.getElementById("btn-refresh-approvals").addEventListener("click", refreshAll);

  const notifyBtn = document.getElementById("btn-desktop-notify");
  if (notifyBtn) {
    notifyBtn.addEventListener("click", async () => {
      const bridge = api();
      const next = !state.desktopNotify;
      if (bridge && bridge.set_desktop_notify) {
        const res = await bridge.set_desktop_notify(next);
        if (res && res.ok) {
          state.desktopNotify = !!res.enabled;
        }
      } else {
        state.desktopNotify = next;
      }
      renderNotifyButton();
      toast(state.desktopNotify ? (state.lang === "en" ? "Desktop notifications enabled" : "已开启待审批桌面通知") : (state.lang === "en" ? "Desktop notifications disabled" : "已关闭待审批桌面通知"));
    });
  }

  const aiCard = document.getElementById("ai-review-card");
  const toggleAiCard = () => {
    if (!aiCard) return;
    aiCard.classList.toggle("hidden");
    if (!aiCard.classList.contains("hidden")) loadAiConfig();
  };
  document.getElementById("btn-ai-cfg-toggle")?.addEventListener("click", toggleAiCard);
  document.getElementById("btn-ai-cfg-close")?.addEventListener("click", () => aiCard?.classList.add("hidden"));

  document.getElementById("ai-provider")?.addEventListener("change", (e) => {
    const v = e.target.value;
    const urlEl = document.getElementById("ai-base-url");
    const modelEl = document.getElementById("ai-model");
    if (v === "ollama") {
      if (urlEl) urlEl.value = "http://127.0.0.1:11434/v1";
      if (modelEl && !modelEl.value.trim()) modelEl.value = "qwen2.5:7b";
    } else if (v === "gemini") {
      if (urlEl) urlEl.value = "https://generativelanguage.googleapis.com/v1beta";
      if (modelEl && (!modelEl.value.trim() || modelEl.value.startsWith("gpt-"))) modelEl.value = "gemini-2.5-flash";
    } else {
      if (urlEl && (urlEl.value.includes("11434") || urlEl.value.includes("generativelanguage"))) {
        urlEl.value = "https://api.openai.com/v1";
      }
      if (modelEl && !modelEl.value.trim()) modelEl.value = "gpt-4o-mini";
    }
  });

  const readAiForm = () => ({
    provider: document.getElementById("ai-provider")?.value || "openai",
    baseUrl: document.getElementById("ai-base-url")?.value.trim() || "",
    model: document.getElementById("ai-model")?.value.trim() || "",
    apiKey: document.getElementById("ai-api-key")?.value.trim() || "",
  });

  engines.bindEvents();

  document.getElementById("btn-ai-save")?.addEventListener("click", async () => {
    const res = await dispatch("review.config.save", { config: readAiForm() });
    if (!res.ok) return toast(res.error?.message || "保存 AI 模型配置失败", true);
    state.aiConfig = res.data;
    const keyEl = document.getElementById("ai-api-key");
    if (keyEl) {
      keyEl.value = "";
      keyEl.placeholder = res.data.hasApiKey ? res.data.apiKeyMasked : "sk-...";
    }
    renderAiConfigStatus();
    toast(state.lang === "en" ? "AI reviewer config saved" : "AI 审核模型配置已保存");
  });

  document.getElementById("btn-ai-test")?.addEventListener("click", async () => {
    const btn = document.getElementById("btn-ai-test");
    if (btn) {
      btn.disabled = true;
      btn.textContent = t("ai.testing");
    }
    try {
      const res = await dispatch("review.config.test", { config: readAiForm() });
      const data = res.ok ? res.data : null;
      if (data && data.ok) {
        toast(data.message || (state.lang === "en" ? "Connection OK" : "连接成功"));
      } else {
        toast((data && data.message) || res.error?.message || (state.lang === "en" ? "Connection failed" : "连接失败"), true);
      }
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = t("ai.test");
      }
    }
  });

  document.body.addEventListener("change", (e) => hub.handleChange(e, projects.handleChange));
  document.getElementById("btn-refresh-cp").addEventListener("click", refreshCheckpointsAndActivity);
  document.getElementById("btn-close-diff").addEventListener("click", () => {
    document.getElementById("cp-diff-card").classList.add("hidden");
  });
  hub.bindEvents();

  // Keep the delegated click handlers in their original priority order.
  async function handleApprovalClick(e) {
    const stopBtn = e.target.closest("[data-stop-call]");
    if (stopBtn) {
      const res = await dispatch("calls.stop", { id: stopBtn.dataset.stopCall });
      toast(res.ok ? "已发送停止信号" : res.error?.message || "停止失败", !res.ok);
      return refreshAll();
    }

    const decBtn = e.target.closest("[data-decide-id]");
    if (decBtn) {
      const aid = decBtn.dataset.decideId;
      const decision = decBtn.dataset.decision;
      if (decBtn.dataset.doubleConfirm === "1" && decision === "allow_once" && !state.armedApprovalIds.has(aid)) {
        state.armedApprovalIds.add(aid);
        renderApprovals();
        return;
      }
      state.armedApprovalIds.delete(aid);
      const res = await dispatch("approvals.decide", { id: aid, decision });
      toast(res.ok ? "已处理审批" : res.error?.message || "审批失败", !res.ok);
      return refreshAll();
    }

    return projects.handleClick(e, handleHubClick);
  }

  function handleHubClick(e) {
    return hub.handleClick(e, handleCheckpointClick);
  }

  async function handleCheckpointClick(e) {
    const cpDiff = e.target.closest("[data-cp-diff]");
    if (cpDiff) {
      const res = await dispatch("checkpoints.diff", { id: cpDiff.dataset.cpDiff });
      if (!res.ok) return toast(res.error?.message || "读取差异失败", true);
      document.getElementById("cp-diff-title").textContent = `快照差异 · ${res.data.id}`;
      document.getElementById("cp-diff-body").textContent = res.data.diff || "当前磁盘内容与快照完全一致，无差异。";
      document.getElementById("cp-diff-card").classList.remove("hidden");
      return;
    }

    const cpRes = e.target.closest("[data-cp-restore]");
    if (cpRes) {
      const res = await dispatch("checkpoints.restore", { id: cpRes.dataset.cpRestore });
      if (!res.ok) return toast(res.error?.message || "回滚失败", true);
      if (res.data && res.data.conflict) {
        return toast(res.data.message || "检测到外部修改冲突，已中止回滚", true);
      }
      const cnt = (res.data.restored || []).length;
      const undoNote = res.data.undo_checkpoint_id ? "（已自动留存防悔快照）" : "";
      toast(`已回滚 ${cnt} 个文件${undoNote}`);
      return refreshCheckpointsAndActivity();
    }
  }

  document.body.addEventListener("click", (e) => engines.handleClick(e, handleApprovalClick));
}

let _panelPushTimer = null;
window.__gbOnStateChanged = () => {
  if (_panelPushTimer) return;
  _panelPushTimer = setTimeout(() => {
    _panelPushTimer = null;
    if (!document.hidden) refreshAll();
  }, 180);
};

function boot() {
  applyTheme(state.theme);
  applyLanguage(state.lang);
  bindEvents();
  const startPolling = () => {
    refreshAll();
    refreshHub();
    engines.loadMultiEngineConfig();
    engines.loadMultiEngineModels(false);
    loadConsoleSettings({ applySavedTheme: true });
    if (!state.polling) {
      state.polling = setInterval(() => {
        if (!document.hidden) refreshAll();
      }, 10000);
    }
  };
  if (api()) {
    startPolling();
  } else {
    window.addEventListener("pywebviewready", startPolling, { once: true });
  }
}

document.addEventListener("DOMContentLoaded", boot);
