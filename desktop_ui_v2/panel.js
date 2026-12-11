// Gemini-Bridge-Plus Widescreen Desktop Console (zero-dependency ES Module)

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
    "settings.hudMaxItemsDesc": "默认加载 300 条活动记录，填 0 显示全部历史",
    "settings.unlimited": "不限",
    "settings.hudMaxRatio": "侧栏最大化时的比例",
    "settings.hudMaxRatioDesc": "点击侧窗最大化按钮时，Gemini 主窗口与伴随侧窗的宽度比例",
    "settings.saved": "设置已保存",
    "settings.saveFailed": "保存设置失败",
    "settings.invalidMaxItems": "请输入大于等于 0 的整数（0 代表不限制）",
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
    "plugins.hubCardTitle": "本地 MCP 聚合（MCP Hub）",
    "plugins.hubCardSub": "聚合本机 stdio MCP 服务到当前连接，总开关可一键启停全部外部服务",
    "plugins.hubPausedMsg": "MCP Hub 总开关已关闭：已聚合的外部服务均处于暂停状态，开启后立即恢复。",
    "plugins.permKey": "权限键：",
    "plugins.permHint": "（可在「项目与权限」设置三态）",
    "plugins.presetsTitle": "一键添加常用 MCP 预设",
    "plugins.presetsSub": "拨动开关即可自动添加并启用，关闭将暂停服务并保留配置",
    "plugins.added": "已添加",
    "plugins.inList": "已在列表",
    "plugins.quickAdd": "+ 一键添加",
    "plugins.discoverTitle": "本机发现的 MCP 配置",
    "plugins.serversTitle": "已聚合的本地 MCP 服务",
    "plugins.hubSummary": "{enabled} 启用 · {tools} 工具",
    "plugins.serversEmpty": "尚未添加任何本地 stdio MCP 服务。可点击上方「扫描本机 MCP」或一键添加常用预设。",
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
    "settings.hudMaxItemsDesc": "Loads 300 activity rows by default. Enter 0 to show all history.",
    "settings.unlimited": "Unlimited",
    "settings.hudMaxRatio": "HUD Maximize Split Ratio",
    "settings.hudMaxRatioDesc": "Width ratio between Gemini main window and Sidecar HUD when maximized",
    "settings.saved": "Settings saved",
    "settings.saveFailed": "Failed to save settings",
    "settings.invalidMaxItems": "Please enter an integer >= 0 (0 = unlimited)",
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
    "plugins.title": "Plugins & Local MCP Hub",
    "plugins.sub": "Manage built-in Gemini-Bridge plugins and local stdio MCP servers",
    "plugins.discover": "Scan Local MCP",
    "plugins.refresh": "Refresh",
    "plugins.builtinTitle": "Built-in Plugins (Gemini-Bridge)",
    "plugins.loadedCount": "{n} loaded",
    "plugins.builtinEmpty": "Service offline or no built-in plugins loaded. Start the service to see MCP Hub & plugins.",
    "plugins.loaded": "Loaded",
    "plugins.permKey": "Permission key: ",
    "plugins.permHint": " (configure in Projects & Perms)",
    "plugins.presetsTitle": "Quick-Add Popular MCP Presets",
    "plugins.presetsSub": "Click to add to local MCP Hub (auto-bridged to active Gemini connections)",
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
  expandedHubServers: new Set(),
  expandedToolDetails: new Set(),
  selectedProjectId: null,
  selectedConnId: null,
  prefsLoaded: false,
  polling: null,
};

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

function updateMaxItemsStatus() {
  const input = document.getElementById("set-hud-max-items");
  const status = document.getElementById("set-hud-max-items-status");
  if (!input || !status) return;
  status.hidden = input.valueAsNumber !== 0;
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
      maxEl.value = String(res.hudMaxItems ?? 300);
      updateMaxItemsStatus();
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
      maxEl.value = String(res.hudMaxItems);
      updateMaxItemsStatus();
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

const ME_EFFORT_LABELS = {
  auto: "自动分级",
  low: "low（低）",
  medium: "medium（中）",
  high: "high（高）",
  xhigh: "xhigh（超高）",
  max: "max（极限）",
  ultra: "ultra（终极）",
};

const GB_CHEVRON_SVG = `<svg class="gb-chevron-svg" data-collapse-caret viewBox="0 0 12 12" aria-hidden="true"><path d="M3 1.8 L10 6 L3 10.2 Z" fill="currentColor"/></svg>`;

let _meEnvText = "检测本机 CLI 中...";
let _meFlashTimer = null;
let _lastBuiltinSig = "";

function _setRoundedTip(el, text) {
  if (!el) return;
  if (text) {
    el.setAttribute("data-gb-tip", text);
    el.removeAttribute("title");
  } else {
    el.removeAttribute("data-gb-tip");
    el.removeAttribute("title");
  }
}

function _meFlashStatus(msg) {
  const el = document.getElementById("me-env-status");
  if (!el) return;
  if (_meFlashTimer) clearTimeout(_meFlashTimer);
  el.textContent = msg;
  el.classList.add("me-saved-flash");
  _meFlashTimer = setTimeout(() => {
    el.classList.remove("me-saved-flash");
    el.textContent = _meEnvText;
  }, 1600);
}

function _formatNewModelsTip(newModels) {
  if (!Array.isArray(newModels) || !newModels.length) return "";
  const lines = newModels.map((m) => `• [${m.engine || ""}] ${m.displayName || m.id}`);
  return `发现 ${newModels.length} 个新模型（查看后 24 小时自动消失）：\n${lines.join("\n")}`;
}

function updateMeNewBadge() {
  const badge = document.getElementById("me-new-model-badge");
  if (!badge) return;
  const list = (state.meModels && state.meModels.newModels) || [];
  if (!list.length) {
    badge.classList.add("hidden");
    _setRoundedTip(badge, "");
    return;
  }
  badge.classList.remove("hidden");
  _setRoundedTip(badge, _formatNewModelsTip(list));
}

function updateMultiEngineSummaryPill() {
  const pill = document.getElementById("me-summary-pill");
  const cfg = state.meConfig || {};
  const mode = document.getElementById("me-mode")?.value || cfg.mode || "auto";
  const cEl = document.getElementById("me-codex-enabled");
  const aEl = document.getElementById("me-agy-enabled");
  const cOn = cEl ? Boolean(cEl.checked) : cfg.codexEnabled !== false;
  const aOn = aEl ? Boolean(aEl.checked) : (cfg.agyEnabled !== undefined ? cfg.agyEnabled : cfg.allowAgyInAuto) !== false;
  document.getElementById("me-row-codex")?.classList.toggle("me-row-disabled", !cOn);
  document.getElementById("me-row-agy")?.classList.toggle("me-row-disabled", !aOn);
  if (!pill) return;
  if (mode === "off") {
    pill.textContent = "关闭 · 仅显式调用";
    pill.className = "pill";
    return;
  }
  const active = [];
  if (cOn) active.push("Codex");
  if (aOn) active.push("AGY");
  pill.textContent = active.length ? `自动 · ${active.join(" + ")}` : "自动 · 引擎均停用";
  pill.className = active.length ? "pill ok" : "pill";
}

function syncCodexEffortOptions(preferred) {
  const modelSel = document.getElementById("me-codex-model");
  const effSel = document.getElementById("me-codex-effort");
  if (!effSel) return;
  const curModel = modelSel ? modelSel.value : "";
  const curVal = preferred !== undefined ? preferred : effSel.value || "auto";
  const models = (state.meModels && state.meModels.codexModels) || [];
  const matched = models.find((m) => m.id === curModel);
  const efforts = (matched && Array.isArray(matched.efforts) && matched.efforts.length)
    ? matched.efforts
    : ["low", "medium", "high", "xhigh"];
  const opts = [`<option value="auto">${esc(ME_EFFORT_LABELS.auto)}</option>`];
  for (const e of efforts) {
    opts.push(`<option value="${esc(e)}">${esc(ME_EFFORT_LABELS[e] || e)}</option>`);
  }
  effSel.innerHTML = opts.join("");
  effSel.value = efforts.includes(curVal) || curVal === "auto" ? curVal : "auto";
}

function syncAgyEffortOptions(preferred) {
  const modelSel = document.getElementById("me-agy-model");
  const effSel = document.getElementById("me-agy-effort");
  if (!effSel) return;
  const curModel = modelSel ? modelSel.value : "";
  const curVal = preferred !== undefined ? preferred : effSel.value || "auto";
  const models = (state.meModels && state.meModels.agyModels) || [];
  const matched = models.find((m) => m.id === curModel);
  const isOrch = Boolean(
    (matched && matched.isOrchestrator) ||
    curModel.toLowerCase().includes("orchestrator")
  );
  if (isOrch) {
    effSel.innerHTML = `<option value="auto">由 Orchestrator 预设</option>`;
    effSel.value = "auto";
    effSel.disabled = true;
    return;
  }
  effSel.disabled = false;
  const efforts = (matched && Array.isArray(matched.efforts) && matched.efforts.length)
    ? matched.efforts
    : ["low", "medium", "high", "xhigh"];
  const opts = [`<option value="auto">自动</option>`];
  for (const e of efforts) {
    opts.push(`<option value="${esc(e)}">${esc(ME_EFFORT_LABELS[e] || e)}</option>`);
  }
  effSel.innerHTML = opts.join("");
  effSel.value = efforts.includes(curVal) || curVal === "auto" ? curVal : "auto";
}

function populateMultiEngineModelSelects() {
  const cfg = state.meConfig || {};
  const data = state.meModels || {};
  const modeEl = document.getElementById("me-mode");
  if (modeEl) modeEl.value = cfg.mode || "auto";
  const cEn = document.getElementById("me-codex-enabled");
  if (cEn) cEn.checked = cfg.codexEnabled !== false;
  const aEn = document.getElementById("me-agy-enabled");
  if (aEn) aEn.checked = (cfg.agyEnabled !== undefined ? cfg.agyEnabled : cfg.allowAgyInAuto) !== false;

  const codexSel = document.getElementById("me-codex-model");
  const agySel = document.getElementById("me-agy-model");

  if (codexSel) {
    const saved = cfg.codexModel || "";
    const list = Array.isArray(data.codexModels) ? data.codexModels : [];
    const opts = [`<option value="">跟随 CLI 默认</option>`];
    const seen = new Set([""]);
    for (const m of list) {
      if (!m || !m.id || seen.has(m.id)) continue;
      seen.add(m.id);
      const tag = m.isDefault ? " (默认)" : "";
      opts.push(`<option value="${esc(m.id)}">${esc(m.displayName || m.id)}${tag}</option>`);
    }
    if (saved && !seen.has(saved)) {
      opts.push(`<option value="${esc(saved)}">${esc(saved)}</option>`);
    }
    codexSel.innerHTML = opts.join("");
    codexSel.value = saved;
  }

  if (agySel) {
    const saved = cfg.agyModel || "";
    const list = Array.isArray(data.agyModels) ? data.agyModels : [];
    const opts = [`<option value="">跟随 CLI 默认</option>`];
    const seen = new Set([""]);
    for (const m of list) {
      if (!m || !m.id || seen.has(m.id)) continue;
      seen.add(m.id);
      opts.push(`<option value="${esc(m.id)}">${esc(m.displayName || m.id)}</option>`);
    }
    if (saved && !seen.has(saved)) {
      opts.push(`<option value="${esc(saved)}">${esc(saved)}</option>`);
    }
    agySel.innerHTML = opts.join("");
    agySel.value = saved;
  }

  syncCodexEffortOptions(cfg.codexEffortPolicy || "auto");
  syncAgyEffortOptions(cfg.agyEffortPolicy || "auto");
  updateMultiEngineSummaryPill();
  updateMeNewBadge();
  const envEl = document.getElementById("me-env-status");
  if (envEl && !envEl.classList.contains("me-saved-flash")) {
    envEl.textContent = _meEnvText;
  }
}

async function loadMultiEngineModels(force = false) {
  const btn = document.getElementById("btn-me-refresh-models");
  if (btn) btn.disabled = true;
  const envEl = document.getElementById("me-env-status");
  if (envEl && force) envEl.textContent = "拉取模型列表中...";
  try {
    const res = await dispatch("multi_engine.models.list", { force });
    if (!res.ok || !res.data) {
      if (force) toast(res.error?.message || "拉取模型列表失败", true);
      return;
    }
    state.meModels = res.data;
    state.meModelsLoaded = true;
    populateMultiEngineModelSelects();
    if (state.meExpanded && Array.isArray(res.data.newModels) && res.data.newModels.length) {
      dispatch("multi_engine.models.seen");
    }
    if (force) {
      const cCnt = (res.data.codexModels || []).length;
      const aCnt = (res.data.agyModels || []).length;
      _meFlashStatus(`已同步 Codex(${cCnt}) · AGY(${aCnt})`);
    }
  } finally {
    if (btn) btn.disabled = false;
    if (envEl && !envEl.classList.contains("me-saved-flash")) {
      envEl.textContent = _meEnvText;
    }
  }
}

async function loadMultiEngineConfig() {
  const res = await dispatch("multi_engine.config.get");
  if (!res.ok || !res.data) return;
  const d = res.data;
  state.meConfig = d;
  if (d.env) {
    const cOk = d.env.codexAvailable ? "Codex ✓" : "Codex 未安装";
    const aOk = d.env.agyAvailable ? "AGY ✓" : "AGY 未安装";
    _meEnvText = `${cOk} · ${aOk}`;
  }
  populateMultiEngineModelSelects();
}

async function autoSaveMultiEngineConfig() {
  const payload = {
    mode: document.getElementById("me-mode")?.value || "auto",
    codexEnabled: Boolean(document.getElementById("me-codex-enabled")?.checked),
    codexModel: document.getElementById("me-codex-model")?.value || "",
    codexEffortPolicy: document.getElementById("me-codex-effort")?.value || "auto",
    agyEnabled: Boolean(document.getElementById("me-agy-enabled")?.checked),
    agyModel: document.getElementById("me-agy-model")?.value || "",
    agyEffortPolicy: document.getElementById("me-agy-effort")?.value || "auto",
  };
  state.meConfig = { ...(state.meConfig || {}), ...payload };
  updateMultiEngineSummaryPill();
  const res = await dispatch("multi_engine.config.save", { config: payload });
  if (!res.ok) {
    toast(res.error?.message || "自动保存双引擎配置失败", true);
    return;
  }
  if (res.data) state.meConfig = res.data;
  _meFlashStatus("已自动保存 ✓");
}

async function runMultiEngineTest(engine, btnEl) {
  const box = document.getElementById("me-test-result");
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = "测试中";
  }
  if (box) {
    box.className = "me-test-result";
    box.textContent = `正在检测 ${engine === "codex" ? "Codex" : "AGY"} 本机服务与连接...`;
  }
  try {
    const res = await dispatch("multi_engine.engine.test", { engine });
    const data = (res.ok && res.data) ? res.data : { ok: false, message: res.error?.message || "测试调用失败" };
    if (box) {
      box.className = `me-test-result ${data.ok ? "ok" : "err"}`;
      const pathHint = data.binary ? ` · ${data.binary}` : "";
      box.textContent = `${data.ok ? "✓" : "✗"} ${data.message || ""}${pathHint}`;
    }
    toast(data.message || (data.ok ? "连接正常" : "连接失败"), !data.ok);
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = "测试";
    }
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
    el.textContent = t("ai.configured", { model: state.aiConfig.model || "" });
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

async function refreshHub() {
  const res = await dispatch("hub.status");
  if (res.ok) {
    state.hub = res.data;
    renderHub();
  }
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
              ${rev.model ? `<span class="small muted">${esc(rev.model)}</span>` : ""}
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

function renderProjects() {
  const dash = state.dashboard || {};
  const projects = dash.projects || [];
  const conns = dash.connections || [];
  document.getElementById("proj-count").textContent = t("projects.count", { n: projects.length });

  if (!state.selectedProjectId && projects.length) {
    state.selectedProjectId = (projects.find((p) => p.isDefault) || projects[0]).id;
  }
  if (!state.selectedConnId && conns.length) {
    state.selectedConnId = conns[0].id;
  }

  const listEl = document.getElementById("projects-list");
  if (!projects.length) {
    listEl.innerHTML = `<div class="empty-state">${esc(t("projects.empty"))}</div>`;
  } else {
    listEl.innerHTML = projects
      .map(
        (p) => `
      <div class="row-item ${p.id === state.selectedProjectId ? "selected" : ""}" data-select-proj="${esc(p.id)}" style="cursor:pointer;">
        <div class="row-main">
          <div class="row-title">${esc(p.id)} ${p.isDefault ? `<span class="pill ok">${esc(t("projects.default"))}</span>` : ""}</div>
          <div class="row-sub">${esc(p.path)}</div>
        </div>
        <button type="button" class="btn btn-ghost btn-xs" data-remove-proj="${esc(p.id)}">${esc(t("projects.remove"))}</button>
      </div>`
      )
      .join("");
  }

  const connSel = document.getElementById("perm-conn-select");
  connSel.innerHTML = conns.length
    ? conns.map((c) => `<option value="${esc(c.id)}" ${c.id === state.selectedConnId ? "selected" : ""}>${esc(c.label)}</option>`).join("")
    : `<option value="">${esc(t("projects.noConns"))}</option>`;

  const permEl = document.getElementById("perm-panel");
  if (!state.selectedProjectId || !state.selectedConnId) {
    permEl.innerHTML = `<div class="empty-state">${esc(t("projects.needSetup"))}</div>`;
    return;
  }

  const row = (dash.policies || []).find(
    (r) => r.projectId === state.selectedProjectId && r.policy && r.policy.connectionId === state.selectedConnId
  );
  const policy = row
    ? row.policy
    : { connectionId: state.selectedConnId, read: "allow", write: "ask", delete: "ask", push: "deny", power: "deny", command: "ask", commandAllowPrefixes: [], tasks: {}, plugins: {} };
  const revision = row ? row.revision : 0;

  const coreKeys = [
    ["read", t("perm.read")],
    ["write", t("perm.write")],
    ["delete", t("perm.delete")],
    ["command", t("perm.command")],
    ["push", t("perm.push")],
  ];

  const modeList = ["allow", "ai_auto", "ai_assist", "ask", "deny"];
  const selectHtml = (scope, key, val) => {
    const cur = modeList.includes(val) ? val : "ask";
    return `<select class="perm-select mode-${cur}" data-perm-scope="${scope}" data-perm-key="${esc(key)}" data-rev="${revision}">
      ${modeList.map((m) => `<option value="${m}" ${cur === m ? "selected" : ""}>${esc(t(`perm.${m}`))}</option>`).join("")}
    </select>`;
  };

  const plugins = (dash.plugins || []).filter((pl) => !pl.builtinCore);
  const pluginRows = plugins
    .map((pl) => {
      const val = (policy.plugins && policy.plugins[pl.permissionKey]) || "ask";
      return `<div class="perm-row"><div class="perm-row-label"><div class="perm-row-title" title="${esc(pl.name)}">${esc(pl.name)}</div><div class="small muted">${esc(pl.permissionKey)}</div></div>${selectHtml("plugin", pl.permissionKey, val)}</div>`;
    })
    .join("");

  permEl.innerHTML = `
    <div class="row-actions" style="margin-bottom:6px;">
      <button type="button" class="btn btn-secondary btn-xs" id="btn-preset-ask">${esc(t("perm.presetAsk"))}</button>
      <button type="button" class="btn btn-secondary btn-xs" id="btn-preset-ai">${esc(t("perm.presetAi"))}</button>
      <button type="button" class="btn btn-secondary btn-xs" id="btn-preset-allow">${esc(t("perm.presetAllow"))}</button>
    </div>
    <div>
      ${coreKeys.map(([k, lbl]) => `<div class="perm-row"><div class="perm-row-label"><div class="perm-row-title">${esc(lbl)}</div></div>${selectHtml("core", k, policy[k] || "ask")}</div>`).join("")}
      ${pluginRows}
    </div>
  `;
}

const PRESET_ZH_I18N = {
  "chrome-devtools": {
    title: "Chrome 开发者工具 (chrome-devtools)",
    desc: "通过 Chrome DevTools 协议实时检查、调试、截图与自动化操作本机 Chrome（支持自动附着 127.0.0.1:9222 调试端口）。",
  },
  playwright: {
    title: "Playwright 浏览器自动化 (playwright)",
    desc: "基于无障碍树快照的无头/有头浏览器自动化与端到端页面交互测试。",
  },
  context7: {
    title: "Context7 最新官方文档 (context7)",
    desc: "实时检索主流开源库与框架的最新版本官方文档与代码示例，避免写代码时 API 过时。",
  },
  memory: {
    title: "本地知识图谱记忆 (memory)",
    desc: "跨会话持久化本地知识图谱，记录项目实体、依赖关系与历史观察。",
  },
  "sequential-thinking": {
    title: "结构化分步推理 (sequential-thinking)",
    desc: "支持复杂问题的多步骤拆解、假设修正与反思推理。",
  },
};

const TOOL_ZH_I18N = {
  // memory
  create_entities: "新建知识图谱实体（如项目、模块、服务或人物）",
  create_relations: "建立实体之间的有向关联关系（如依赖、归属）",
  add_observations: "为已有实体追加新的观察记录、结论或配置细节",
  delete_entities: "删除指定实体及其关联的全部关系与记录",
  delete_observations: "删除指定实体下的特定几条观察记录",
  delete_relations: "删除实体之间指定的关系连线",
  read_graph: "读取整张本地知识图谱的全部实体与关系",
  search_nodes: "按关键词检索知识图谱中的节点、类型与记录",
  open_nodes: "按精确名称打开并查看指定节点的详细信息",
  // sequential-thinking
  sequentialthinking: "执行动态多步拆解、假设验证与自我修正的深度推理",
  // context7
  "resolve-library-id": "将开源库或框架名称解析为 Context7 官方文档 ID",
  "get-library-docs": "按库 ID 拉取指定主题的最新官方文档与代码示例",
  "query-docs": "在 Context7 文档库中检索最新 API 说明与用法示例",
  // playwright
  browser_navigate: "打开并导航到指定网页 URL",
  browser_snapshot: "获取当前页面的无障碍树结构快照（供精准定位元素）",
  browser_click: "点击页面上的指定元素",
  browser_type: "在输入框中键入文本内容",
  browser_take_screenshot: "截取当前页面或指定元素的屏幕截图",
  browser_console_messages: "读取页面控制台的日志与报错信息",
  browser_network_requests: "查看页面发出的网络请求与响应状态",
  browser_close: "关闭当前浏览器页面",
  // chrome-devtools
  list_pages: "列出当前 Chrome 中已打开的全部标签页",
  select_page: "切换到指定编号的 Chrome 标签页",
  navigate_page: "在当前 Chrome 标签页中打开指定网址",
  take_snapshot: "抓取当前页面的 DOM / 无障碍快照",
  take_screenshot: "对当前 Chrome 页面进行截图",
  list_console_messages: "读取当前标签页的 Console 日志与报错",
  list_network_requests: "查看当前标签页的网络请求列表",
  evaluate_script: "在当前页面上下文中执行一段 JavaScript",
};

function renderPermCapsule(pl) {
  const key = String(pl.permissionKey || "").toLowerCase();
  const lbl = String(pl.permissionLabel || "");
  if (key === "read" || (lbl.includes("读取") && !lbl.includes("写入"))) {
    return `<span class="pill pill-perm-read">读取</span>`;
  }
  if (key === "write" || key === "command" || lbl.includes("写入") || lbl.includes("命令")) {
    return `<span class="pill pill-perm-write">写入 / 命令</span>`;
  }
  if (key === "delete" || key === "push" || lbl.includes("删除")) {
    return `<span class="pill pill-perm-danger">${esc(pl.permissionLabel || pl.permissionKey)}</span>`;
  }
  return `<span class="pill pill-muted">${esc(pl.permissionLabel || pl.permissionKey)}</span>`;
}

function getDisabledBuiltinSet() {
  const arr = (state.hub && state.hub.disabled_builtin_plugins) || [];
  return new Set(arr);
}

function renderBuiltinPlugins() {
  const dash = state.dashboard || {};
  const allPlugins = dash.plugins || [];
  const disabledSet = getDisabledBuiltinSet();

  // Sync MCP Hub master switch in Block 2
  const hubEnabled = !disabledSet.has("mcp_hub");
  const masterSwitch = document.getElementById("hub-master-switch");
  if (masterSwitch) masterSwitch.checked = hubEnabled;
  const pausedBanner = document.getElementById("hub-paused-banner");
  if (pausedBanner) pausedBanner.classList.toggle("hidden", hubEnabled);
  const srvWrap = document.getElementById("hub-servers-wrap");
  if (srvWrap) srvWrap.classList.toggle("is-disabled", !hubEnabled);

  // Block 1 lists all built-in plugins EXCEPT mcp_hub (which has its own dedicated Block 2 card)
  const corePlugins = allPlugins.filter((pl) => pl.id !== "mcp_hub");
  const enabledCount = corePlugins.filter((pl) => !disabledSet.has(pl.id)).length;
  document.getElementById("builtin-plugin-count").textContent = t("plugins.loadedCount", {
    on: enabledCount,
    total: corePlugins.length,
  });

  const el = document.getElementById("builtin-plugins-list");
  if (!corePlugins.length) {
    _lastBuiltinSig = "";
    el.innerHTML = `<div class="empty-state">${esc(t("plugins.builtinEmpty"))}</div>`;
    return;
  }
  const sig = JSON.stringify({
    lang: state.lang,
    expanded: Boolean(state.meExpanded),
    items: corePlugins.map((pl) => [pl.id, !disabledSet.has(pl.id)]),
  });
  if (sig === _lastBuiltinSig) {
    return;
  }
  _lastBuiltinSig = sig;
  el.innerHTML = corePlugins
    .map((pl) => {
      const isOn = !disabledSet.has(pl.id);
      if (pl.id === "builtin_multi_engine") {
        const exp = Boolean(state.meExpanded);
        return `
    <div class="me-builtin-card${exp ? " is-expanded" : ""}" id="multi-engine-card">
      <div class="row-item plugin-row ${isOn ? "" : "is-disabled"}">
        <div class="row-main" data-me-toggle-expand="1" style="cursor:pointer;">
          <div class="row-title">
            <button type="button" class="me-expand-btn${exp ? " is-expanded" : ""}" data-me-toggle-expand="1" title="${esc(exp ? "收起双引擎配置" : "展开双引擎配置")}">${GB_CHEVRON_SVG}</button>
            <span>${esc(pl.name)}</span>
            <span class="pill ${isOn ? "ok" : ""}">${esc(isOn ? t("plugins.loaded") : t("plugins.closed"))}</span>
            ${renderPermCapsule(pl)}
            <span class="pill" id="me-summary-pill">自动 · Codex + AGY</span>
          </div>
          <div class="row-desc">${esc(pl.description || pl.permissionKey)}</div>
        </div>
        <div class="row-actions">
          <label class="toggle-switch" title="${esc(isOn ? "关闭此能力" : "开启此能力")}">
            <input type="checkbox" data-builtin-toggle="${esc(pl.id)}" ${isOn ? "checked" : ""} />
            <span class="toggle-slider"></span>
          </label>
        </div>
      </div>
      <div class="collapse-slot" data-collapse-body>${
        exp
          ? `<div class="me-drawer" id="me-drawer">
              <div class="me-drawer-head">
                <span class="muted small">修改即自动保存 · 开启插件前也可先点击右侧测试</span>
                <div class="me-drawer-head-right">
                  <span class="muted small" id="me-env-status">${esc(_meEnvText)}</span>
                  <button type="button" class="btn btn-ghost btn-xs me-refresh-btn" id="btn-me-refresh-models" title="重新从本机 Codex / AGY CLI 拉取模型列表">↻</button>
                  <span class="me-new-badge hidden" id="me-new-model-badge">新</span>
                </div>
              </div>
              <div class="me-mode-row">
                <span class="me-row-label">协同模式</span>
                <select class="input input-sm" id="me-mode">
                  <option value="auto">自动（Auto · 按启用引擎智能调度）</option>
                  <option value="off">关闭（Off · 仅对话中显式点名时调用）</option>
                </select>
              </div>
              <div class="me-engine-grid" id="me-row-codex">
                <label class="me-engine-toggle" title="启用或停用 Codex 引擎">
                  <span class="toggle-switch toggle-switch-sm">
                    <input type="checkbox" id="me-codex-enabled" checked />
                    <span class="toggle-slider"></span>
                  </span>
                  <span class="me-engine-name">Codex</span>
                </label>
                <select class="input input-sm" id="me-codex-model" title="Codex 模型列表（读取自本机 codex）">
                  <option value="">跟随 CLI 默认</option>
                </select>
                <select class="input input-sm" id="me-codex-effort" title="Codex 思考强度">
                  <option value="auto">自动分级</option>
                </select>
                <button type="button" class="btn btn-secondary btn-xs me-test-btn" data-me-test="codex" title="检测本机 Codex CLI 安装与登录连通状态">测试</button>
              </div>
              <div class="me-engine-grid" id="me-row-agy">
                <label class="me-engine-toggle" title="启用或停用 AGY 引擎">
                  <span class="toggle-switch toggle-switch-sm">
                    <input type="checkbox" id="me-agy-enabled" checked />
                    <span class="toggle-slider"></span>
                  </span>
                  <span class="me-engine-name">AGY</span>
                </label>
                <select class="input input-sm" id="me-agy-model" title="AGY 模型列表（读取自本机 agy models）">
                  <option value="">跟随 CLI 默认</option>
                </select>
                <select class="input input-sm" id="me-agy-effort" title="AGY 思考强度">
                  <option value="auto">自动</option>
                </select>
                <button type="button" class="btn btn-secondary btn-xs me-test-btn" data-me-test="agy" title="检测本机 AGY CLI 安装与登录连通状态">测试</button>
              </div>
              <div class="me-test-result hidden" id="me-test-result"></div>
            </div>`
          : ""
      }</div>
    </div>`;
      }
      return `
    <div class="row-item plugin-row ${isOn ? "" : "is-disabled"}">
      <div class="row-main">
        <div class="row-title">
          <span>${esc(pl.name)}</span>
          <span class="pill ${isOn ? "ok" : ""}">${esc(isOn ? t("plugins.loaded") : t("plugins.closed"))}</span>
          ${renderPermCapsule(pl)}
        </div>
        <div class="row-desc">${esc(pl.description || pl.permissionKey)}</div>
      </div>
      <div class="row-actions">
        <label class="toggle-switch" title="${esc(isOn ? "关闭此能力" : "开启此能力")}">
          <input type="checkbox" data-builtin-toggle="${esc(pl.id)}" ${isOn ? "checked" : ""} />
          <span class="toggle-slider"></span>
        </label>
      </div>
    </div>`;
    })
    .join("");
  populateMultiEngineModelSelects();
}

function renderHub() {
  const hub = state.hub || { servers: [], presets: [] };
  const presets = hub.presets || [];
  const servers = hub.servers || [];
  const serverByName = new Map(servers.map((s) => [s.name, s]));
  renderBuiltinPlugins();

  document.getElementById("hub-summary-pill").textContent = t("plugins.hubSummary", {
    enabled: hub.enabled_servers || 0,
    tools: hub.total_bridged_tools || 0,
  });

  const presetsEl = document.getElementById("hub-presets-list");
  presetsEl.innerHTML = presets
    .map((p) => {
      const zh = PRESET_ZH_I18N[p.id];
      const title = state.lang === "en" ? (p.title || p.id) : (zh ? zh.title : (p.title || p.id));
      const desc = state.lang === "en"
        ? (p.description || (zh && zh.desc) || "")
        : (p.description_zh || (zh && zh.desc) || p.description || "");
      const matched = serverByName.get(p.id) || serverByName.get(p.id.replace(/-/g, "_"));
      const isAdded = Boolean(p.already_configured || matched);
      const isEnabled = matched ? Boolean(matched.enabled) : false;
      const srvName = matched ? matched.name : p.id;
      const pillText = isAdded ? (isEnabled ? t("plugins.enabled") : t("plugins.disabled")) : t("plugins.quickAdd");
      return `
    <div class="row-item plugin-row ${isAdded && !isEnabled ? "is-disabled" : ""}">
      <div class="row-main">
        <div class="row-title">
          <span>${esc(title)}</span>
          ${isAdded ? `<span class="pill ${isEnabled ? "ok" : ""}">${esc(pillText)}</span>` : ""}
        </div>
        <div class="row-desc">${esc(desc)}</div>
      </div>
      <div class="row-actions">
        <label class="toggle-switch" title="${esc(isEnabled ? "停用此预设" : (isAdded ? "启用此预设" : "一键添加并启用"))}">
          <input type="checkbox" data-preset-toggle="${esc(p.id)}" data-preset-server="${esc(srvName)}" data-preset-added="${isAdded ? "1" : "0"}" ${isEnabled ? "checked" : ""} />
          <span class="toggle-slider"></span>
        </label>
      </div>
    </div>`;
    })
    .join("");

  const srvEl = document.getElementById("hub-servers-list");
  if (!servers.length) {
    srvEl.innerHTML = `<div class="empty-state">${esc(t("plugins.serversEmpty"))}</div>`;
  } else {
    srvEl.innerHTML = servers
      .map((s) => {
        const zh = PRESET_ZH_I18N[s.name] || PRESET_ZH_I18N[String(s.name || "").replace(/_/g, "-")];
        const title = state.lang === "en" ? s.name : (zh ? zh.title : s.name);
        const desc = state.lang === "en" ? "" : (zh ? zh.desc : "");
        const tools = Array.isArray(s.tools) ? s.tools : [];
        const toolCount = Number.isFinite(s.tool_count) ? s.tool_count : tools.length;
        const isExpanded = state.expandedHubServers.has(s.name);
        const toolsHtml = isExpanded
          ? `<div class="hub-tools-drawer">
              ${
                tools.length
                  ? tools
                      .map((tool) => {
                        const detailKey = `${s.name}::${tool.name}`;
                        const detailOpen = state.expandedToolDetails.has(detailKey);
                        const zhDesc = state.lang === "en" ? "" : (TOOL_ZH_I18N[tool.name] || "");
                        const shortDesc = zhDesc || tool.description || "无说明";
                        const hasFull = Boolean(tool.description && tool.description.trim());
                        return `
                  <div class="hub-tool-row">
                    <div class="hub-tool-head">
                      <span class="hub-tool-name">${esc(tool.name)}</span>
                      <span class="pill hub-tool-badge ${tool.read_only ? "pill-perm-read" : "pill-perm-write"}">${tool.read_only ? "只读" : "读写"}</span>
                      <span class="hub-tool-desc" title="${esc(shortDesc)}">${esc(shortDesc)}</span>
                      ${
                        hasFull
                          ? `<button type="button" class="hub-tool-detail-btn" data-hub-tool-detail="${esc(detailKey)}">${detailOpen ? "收起" : "详情"}</button>`
                          : ""
                      }
                    </div>
                    <div class="collapse-slot" data-collapse-body>${
                      detailOpen && hasFull
                        ? `<div class="hub-tool-detail-box">${esc(tool.description)}</div>`
                        : ""
                    }</div>
                  </div>`;
                      })
                      .join("")
                  : `<div class="small muted">尚未探测到子工具，点击右侧「探测工具」即可拉取完整清单。</div>`
              }
            </div>`
          : "";
        return `
      <div class="hub-server-card">
        <div class="row-item plugin-row">
          <div class="row-main">
            <div class="row-title">
              <span>${esc(title)}</span>
              <span class="pill ${s.enabled ? "ok" : ""}">${esc(s.enabled ? t("plugins.enabled") : t("plugins.disabled"))}</span>
              <button type="button" class="tool-count-btn${isExpanded ? " is-expanded" : ""}" data-hub-tools-toggle="${esc(s.name)}" title="点击展开或收起子工具清单">${GB_CHEVRON_SVG}<span>${esc(t("plugins.toolsCount", { n: toolCount }))}</span></button>
            </div>
            ${desc ? `<div class="row-desc">${esc(desc)}</div>` : ""}
            <div class="row-sub">${esc(s.command)} ${(s.args || []).map(esc).join(" ")}</div>
            ${s.last_error ? `<div class="row-sub" style="color:var(--danger, #c62828)">${esc(t("plugins.errorPrefix"))}${esc(s.last_error)}</div>` : ""}
          </div>
          <div class="row-actions">
            <button type="button" class="btn btn-secondary btn-xs" data-hub-toggle="${esc(s.name)}" data-next-enabled="${s.enabled ? "0" : "1"}">${esc(s.enabled ? t("plugins.disableBtn") : t("plugins.enableBtn"))}</button>
            <button type="button" class="btn btn-secondary btn-xs" data-hub-probe="${esc(s.name)}">${esc(t("plugins.probeBtn"))}</button>
            <button type="button" class="btn btn-danger-soft btn-xs" data-hub-remove="${esc(s.name)}">${esc(t("plugins.deleteBtn"))}</button>
          </div>
        </div>
        <div class="collapse-slot" data-collapse-body>${toolsHtml}</div>
      </div>`;
      })
      .join("");
  }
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

async function savePolicyMutation(mutator) {
  const dash = state.dashboard;
  if (!dash || !state.selectedProjectId || !state.selectedConnId) return;
  const row = (dash.policies || []).find(
    (r) => r.projectId === state.selectedProjectId && r.policy && r.policy.connectionId === state.selectedConnId
  );
  const base = row
    ? JSON.parse(JSON.stringify(row.policy))
    : { connectionId: state.selectedConnId, read: "allow", write: "ask", delete: "ask", push: "deny", power: "deny", command: "ask", commandAllowPrefixes: [], tasks: {}, plugins: {} };
  mutator(base);
  const res = await dispatch("policy.save", {
    projectId: state.selectedProjectId,
    revision: row ? row.revision : 0,
    policy: base,
  });
  if (!res.ok) {
    toast(res.error?.message || "保存权限失败", true);
    return;
  }
  toast("权限已更新");
  await refreshAll();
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

  const maxItemsInput = document.getElementById("set-hud-max-items");
  if (maxItemsInput) {
    maxItemsInput.addEventListener("input", updateMaxItemsStatus);
    maxItemsInput.addEventListener("change", () => {
      const raw = maxItemsInput.value.trim();
      const num = Number(raw);
      if (raw === "" || !Number.isInteger(num) || num < 0) {
        toast(t("settings.invalidMaxItems"), true);
        loadConsoleSettings();
        return;
      }
      saveConsoleSettings({ hudMaxItems: Math.min(num, 100000) });
    });
  }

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

  document.getElementById("btn-pick-folder").addEventListener("click", async () => {
    const res = await api().pick_folder_and_add();
    if (res.cancelled) return;
    toast(res.ok ? `已添加工作区：${res.projectId}` : res.error || "添加失败", !res.ok);
    await refreshAll();
  });

  document.getElementById("perm-conn-select").addEventListener("change", (e) => {
    state.selectedConnId = e.target.value;
    renderProjects();
  });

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

  document.body.addEventListener("mouseover", (e) => {
    const newBadge = e.target.closest("#me-new-model-badge");
    if (newBadge && !newBadge.classList.contains("hidden")) {
      if (state.meModels && Array.isArray(state.meModels.newModels) && state.meModels.newModels.length && !state.meModels.newModelsSeenAt) {
        state.meModels.newModelsSeenAt = Date.now() / 1000;
        dispatch("multi_engine.models.seen");
      }
    }
  });

  document.body.addEventListener("change", (e) => {
    const id = e.target && e.target.id;
    if (id === "me-codex-model") {
      syncCodexEffortOptions();
      autoSaveMultiEngineConfig();
      return;
    }
    if (id === "me-agy-model") {
      syncAgyEffortOptions();
      autoSaveMultiEngineConfig();
      return;
    }
    if (id === "me-mode" || id === "me-codex-enabled" || id === "me-codex-effort" || id === "me-agy-enabled" || id === "me-agy-effort") {
      autoSaveMultiEngineConfig();
    }
  });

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

  document.body.addEventListener("change", async (e) => {
    const builtinToggle = e.target.closest("[data-builtin-toggle]");
    if (builtinToggle) {
      const pluginId = builtinToggle.dataset.builtinToggle;
      const enabled = Boolean(builtinToggle.checked);
      builtinToggle.disabled = true;
      try {
        const res = await dispatch("plugins.toggle", { pluginId, enabled });
        if (!res.ok) {
          builtinToggle.checked = !enabled;
          return toast(res.error?.message || "切换插件状态失败", true);
        }
        state.hub = state.hub || { servers: [], presets: [] };
        state.hub.disabled_builtin_plugins = res.data.disabled_builtin_plugins || [];
        renderBuiltinPlugins();
        toast(enabled ? `已开启内置能力：${pluginId}` : `已关闭内置能力：${pluginId}（即时生效）`);
      } finally {
        builtinToggle.disabled = false;
      }
      return;
    }

    const masterSwitch = e.target.closest("#hub-master-switch");
    if (masterSwitch) {
      const enabled = Boolean(masterSwitch.checked);
      masterSwitch.disabled = true;
      try {
        const res = await dispatch("plugins.toggle", { pluginId: "mcp_hub", enabled });
        if (!res.ok) {
          masterSwitch.checked = !enabled;
          return toast(res.error?.message || "切换本地 MCP 聚合总开关失败", true);
        }
        state.hub = state.hub || { servers: [], presets: [] };
        state.hub.disabled_builtin_plugins = res.data.disabled_builtin_plugins || [];
        renderBuiltinPlugins();
        toast(enabled ? "已开启本地 MCP 聚合（MCP Hub）" : "已关闭本地 MCP 聚合（MCP Hub），已暂停对外暴露");
      } finally {
        masterSwitch.disabled = false;
      }
      return;
    }

    const presetToggle = e.target.closest("[data-preset-toggle]");
    if (presetToggle) {
      const pid = presetToggle.dataset.presetToggle;
      const srvName = presetToggle.dataset.presetServer || pid;
      const isAdded = presetToggle.dataset.presetAdded === "1";
      const enabled = Boolean(presetToggle.checked);
      presetToggle.disabled = true;
      try {
        let res;
        if (!isAdded && enabled) {
          res = await dispatch("hub.upsert", { server: { preset: pid, enabled: true, mode: "catalog" } });
        } else {
          res = await dispatch("hub.toggle", { name: srvName, enabled });
        }
        if (!res.ok) {
          presetToggle.checked = !enabled;
          return toast(res.error?.message || "操作失败", true);
        }
        state.hub = res.data.status;
        renderHub();
        if (!isAdded && enabled) {
          toast(`已添加并启用预设：${srvName}`);
        } else {
          toast(enabled ? `已启用预设：${srvName}` : `已停用预设：${srvName}（配置已保留）`);
        }
      } finally {
        presetToggle.disabled = false;
      }
      return;
    }

    const permSel = e.target.closest(".perm-select");
    if (!permSel) return;
    const scope = permSel.dataset.permScope;
    const key = permSel.dataset.permKey;
    const val = permSel.value;
    savePolicyMutation((p) => {
      if (scope === "plugin") {
        p.plugins = p.plugins || {};
        p.plugins[key] = val;
      } else {
        p[key] = val;
      }
    });
  });
  document.getElementById("btn-hub-refresh").addEventListener("click", refreshHub);
  document.getElementById("btn-refresh-cp").addEventListener("click", refreshCheckpointsAndActivity);
  document.getElementById("btn-close-diff").addEventListener("click", () => {
    document.getElementById("cp-diff-card").classList.add("hidden");
  });
  document.getElementById("btn-close-discover").addEventListener("click", () => {
    document.getElementById("hub-discover-card").classList.add("hidden");
  });

  document.getElementById("btn-hub-discover").addEventListener("click", async () => {
    toast("正在扫描本机编辑器 MCP 配置...");
    const res = await dispatch("hub.discover");
    if (!res.ok) return toast(res.error?.message || "扫描失败", true);
    const items = res.data.discovered || [];
    const card = document.getElementById("hub-discover-card");
    const list = document.getElementById("hub-discover-list");
    card.classList.remove("hidden");
    if (!items.length) {
      list.innerHTML = `<div class="empty-state">未在 Cursor / Claude / Codex / Antigravity / VS Code 中发现可导入的 stdio MCP。</div>`;
      return;
    }
    list.innerHTML = items
      .map((src) => {
        const srvs = src.servers || [];
        const srvNames = srvs
          .map((s) => `${esc(s.name || s.suggested_name || "")}${s.already_added ? " (已导入)" : ""}`)
          .filter(Boolean)
          .join(" · ");
        return `
      <div class="row-item">
        <div class="row-main">
          <div class="row-title">${esc(src.source || src.client || src.source_label || "本地配置")} <span class="pill">${srvs.length} 个服务</span></div>
          ${srvNames ? `<div class="row-sub">包含服务：${srvNames}</div>` : ""}
          <div class="row-sub">${esc(src.path || "")}</div>
        </div>
        <button type="button" class="btn btn-primary btn-xs" data-hub-import="${esc(src.path || "")}">一键导入</button>
      </div>`;
      })
      .join("");
  });

  document.getElementById("btn-hub-add-submit").addEventListener("click", async () => {
    const name = document.getElementById("hub-add-name").value.trim();
    const command = document.getElementById("hub-add-cmd").value.trim();
    const argsRaw = document.getElementById("hub-add-args").value.trim();
    if (!name || !command) return toast("请填写服务名称和启动命令", true);
    const res = await dispatch("hub.upsert", {
      server: { name, command, args: argsRaw ? argsRaw.split(/\s+/) : [], mode: "catalog", enabled: true },
    });
    if (!res.ok) return toast(res.error?.message || "添加失败", true);
    state.hub = res.data.status;
    renderHub();
    document.getElementById("hub-add-name").value = "";
    document.getElementById("hub-add-cmd").value = "";
    document.getElementById("hub-add-args").value = "";
    toast(`已添加 MCP 服务：${name}`);
  });

  // Delegated clicks
  document.body.addEventListener("click", async (e) => {
    const meRefreshBtn = e.target.closest("#btn-me-refresh-models");
    if (meRefreshBtn) {
      e.preventDefault();
      e.stopPropagation();
      loadMultiEngineModels(true);
      return;
    }

    const meTestBtn = e.target.closest("[data-me-test]");
    if (meTestBtn) {
      e.preventDefault();
      e.stopPropagation();
      runMultiEngineTest(meTestBtn.dataset.meTest, meTestBtn);
      return;
    }

    const meExpandTarget = e.target.closest("[data-me-toggle-expand]");
    if (meExpandTarget) {
      e.preventDefault();
      state.meExpanded = !state.meExpanded;
      window.collapseAnim.redraw(() => document.getElementById("multi-engine-card"), renderBuiltinPlugins, state.meExpanded);
      if (state.meExpanded) {
        if (!state.meModelsLoaded) {
          loadMultiEngineModels(false);
        } else if (state.meModels && Array.isArray(state.meModels.newModels) && state.meModels.newModels.length) {
          dispatch("multi_engine.models.seen");
        }
      }
      return;
    }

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

    const remProj = e.target.closest("[data-remove-proj]");
    if (remProj) {
      e.stopPropagation();
      const pid = remProj.dataset.removeProj;
      const res = await api().remove_project(pid);
      toast(res.ok ? `已移除工作区：${pid}` : res.error || "移除失败", !res.ok);
      if (state.selectedProjectId === pid) state.selectedProjectId = null;
      return refreshAll();
    }

    const selProj = e.target.closest("[data-select-proj]");
    if (selProj) {
      state.selectedProjectId = selProj.dataset.selectProj;
      return renderProjects();
    }

    if (e.target.id === "btn-preset-ask") {
      return savePolicyMutation((p) => {
        p.read = "allow"; p.write = "ask"; p.delete = "ask"; p.command = "ask"; p.push = "deny";
      });
    }
    if (e.target.id === "btn-preset-ai") {
      return savePolicyMutation((p) => {
        p.read = "allow"; p.write = "ai_auto"; p.delete = "ai_assist"; p.command = "ai_auto"; p.push = "ai_assist";
      });
    }
    if (e.target.id === "btn-preset-allow") {
      return savePolicyMutation((p) => {
        p.read = "allow"; p.write = "allow"; p.delete = "ask"; p.command = "allow"; p.push = "ask";
      });
    }

    const presetBtn = e.target.closest("[data-hub-add-preset]");
    if (presetBtn) {
      const pid = presetBtn.dataset.hubAddPreset;
      const res = await dispatch("hub.upsert", { server: { preset: pid, enabled: true, mode: "catalog" } });
      if (!res.ok) return toast(res.error?.message || "添加预设失败", true);
      state.hub = res.data.status;
      renderHub();
      toast(`已添加预设：${pid}`);
      return;
    }

    const impBtn = e.target.closest("[data-hub-import]");
    if (impBtn) {
      const res = await dispatch("hub.import", { sourcePath: impBtn.dataset.hubImport, mode: "catalog" });
      if (!res.ok) return toast(res.error?.message || "导入失败", true);
      state.hub = res.data.status;
      renderHub();
      toast("已导入本地 MCP 服务");
      return;
    }

    const togBtn = e.target.closest("[data-hub-toggle]");
    if (togBtn) {
      const res = await dispatch("hub.toggle", { name: togBtn.dataset.hubToggle, enabled: togBtn.dataset.nextEnabled === "1" });
      if (!res.ok) return toast(res.error?.message || "切换失败", true);
      state.hub = res.data.status;
      renderHub();
      return;
    }

    const modeBtn = e.target.closest("[data-hub-mode]");
    if (modeBtn) {
      const res = await dispatch("hub.toggle", { name: modeBtn.dataset.hubMode, mode: modeBtn.dataset.nextMode });
      if (!res.ok) return toast(res.error?.message || "切换模式失败", true);
      state.hub = res.data.status;
      renderHub();
      return;
    }

    const toolDetailBtn = e.target.closest("[data-hub-tool-detail]");
    if (toolDetailBtn) {
      const key = toolDetailBtn.dataset.hubToolDetail;
      if (state.expandedToolDetails.has(key)) {
        state.expandedToolDetails.delete(key);
      } else {
        state.expandedToolDetails.add(key);
      }
      window.collapseAnim.redraw(() => document.querySelector(`[data-hub-tool-detail="${CSS.escape(key)}"]`)?.closest(".hub-tool-row"), renderHub, state.expandedToolDetails.has(key));
      return;
    }

    const toolsToggleBtn = e.target.closest("[data-hub-tools-toggle]");
    if (toolsToggleBtn) {
      const targetName = toolsToggleBtn.dataset.hubToolsToggle;
      if (state.expandedHubServers.has(targetName)) {
        state.expandedHubServers.delete(targetName);
      } else {
        state.expandedHubServers.add(targetName);
      }
      window.collapseAnim.redraw(() => document.querySelector(`[data-hub-tools-toggle="${CSS.escape(targetName)}"]`)?.closest(".hub-server-card"), renderHub, state.expandedHubServers.has(targetName));
      return;
    }

    const probeBtn = e.target.closest("[data-hub-probe]");
    if (probeBtn) {
      const targetName = probeBtn.dataset.hubProbe;
      toast(`正在探测 ${targetName}...`);
      const res = await dispatch("hub.probe", { name: targetName });
      if (!res.ok) return toast(res.error?.message || "探测失败", true);
      state.hub = res.data.status;
      const probe = res.data.probe || {};
      const cnt = probe.tool_count ?? (probe.tools || []).length ?? 0;
      if (probe.ok !== false && cnt > 0 && !state.expandedHubServers.has(targetName)) {
        state.expandedHubServers.add(targetName);
        window.collapseAnim.redraw(
          () => document.querySelector(`[data-hub-tools-toggle="${CSS.escape(targetName)}"]`)?.closest(".hub-server-card"),
          renderHub,
          true,
        );
      } else {
        renderHub();
      }
      if (probe.ok === false) {
        toast(`探测失败（${targetName}）：${probe.error || "请检查启动命令与本机环境"}`, true);
      } else {
        toast(`探测完成：${targetName}（发现 ${cnt} 个工具，已展开清单）`);
      }
      return;
    }

    const remHub = e.target.closest("[data-hub-remove]");
    if (remHub) {
      const res = await dispatch("hub.remove", { name: remHub.dataset.hubRemove });
      if (!res.ok) return toast(res.error?.message || "删除失败", true);
      state.hub = res.data.status;
      renderHub();
      toast(`已移除 ${remHub.dataset.hubRemove}`);
      return;
    }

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
  });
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
    loadMultiEngineConfig();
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
