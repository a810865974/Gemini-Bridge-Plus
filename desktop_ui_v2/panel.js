// Gemini-Bridge-Plus Widescreen Desktop Console (zero-dependency ES Module)

import { createEnginesPanel } from "./panel_engines.js";
import { createHubPanel } from "./panel_hub.js";
import { createProjectsPanel } from "./panel_projects.js";

const { ENGINE_META, PLUGIN_LABELS } = window.gbLabels;
const { codex, agy } = ENGINE_META;

const I18N = {
  "zh-CN": {
    "eng.guideIntro": "请记住以下使用 {shortName}（{appName}）本地协作插件的工作习惯，并在后续对话中自动遵循：",
    "eng.guideEfficiency": "1. 高效调用与省额度：涉及本地代码任务时，先用只读工具摸清目录、定位精确文件与行号再派发；派发时务必同时传精确文件路径与行号锚点（大文件切忌只传文件名，减少子模型反复读文件往返）。热缓存复用会话 ID 控制在 2～3 轮内（上下文滚到 35 万～40 万或完成一轮大改码后，下一批大活新开会话并携带契约摘要与锚点，避免触发压缩重读）。单点小改动直接主模型完成，大范围重构、复杂排错或评审再派给 {engines}；多文件读写优先批量工具。",
    "eng.guideVerification": "2. 沙箱验证与人工交接：子模型沙箱内不拉起 GUI 浏览器，改完后由主模型在本机实测验证。如果子模型要求的测试点你无法自动测到，先自己想替代办法；实在测不到就直接结束本轮，明确说明现状、需要我手动测什么以及需要我提供哪些结果。",
    "eng.guideRoundLimit": "3. 公用轮次上限：当前多轮协作与讨论上限设为「{limit}」，自动回传修复和多模型讨论共用该上限，达上限或需人工拍板时果断收口。",
    "eng.guideRoundtable": "4. 三人讨论（Gemini + {codex} + {agy}）：仅在我明确要求时开启（遇到疑难排错或重大分歧时你可主动建议、等我确认再开），讨论阶段全程只读，拍板后再由单模型改代码。第 1 轮你先形成自己的独立建议（记录在 moderator_take 中，不剧透给子模型）并并行盲审 {codex} 和 {agy}；第 2 轮起把三方观点打包放进 relay_context 并行发给两人互评（prompt 只写简短本轮焦点，界面会隐藏传话内容呈现干净群聊）。达成共识或出现明显优胜解时直接拍板并说明淘汰理由，剩余为主观取舍或达上限时收敛 2 个核心方案交给我拍板。",
    "eng.guideSplitting": "5. 大任务拆分与文件联动：≤8 个文件单轮完成（单批改码尽量控制在 5～8 个文件以内以防输出 Token 暴涨）；10～25 个文件或跨前后端重构优先按依赖层级拆 2 轮（超过 25 个文件按每批 10～15 个文件拆 2～3 批，每批可独立过测）；有方向性联动时第 1 轮先改上游并产出契约摘要，第 2 轮带契约改下游；双向紧耦合文件同轮一起改，不硬拆。",
    "eng.guideEngineDivision": "6. 引擎分工（{agy} vs {codex}）：{agy} 适合全仓体检、盲审与吃大上下文的跨前后端大面积联动改码，但大改完务必由主模型跑本地单测兜底核对签名与测试夹具，且避免往肥会话硬塞 10+ 文件超大单耗尽 5h 额度；{codex} 适合核心风控/权限逻辑、疑难并发/状态机排错、精细单测补齐与严格边界重构，一次过率高、守规矩。",
    "eng.detectingCli": "检测本机 CLI 中...",
    "eng.summaryOff": "关闭 · 仅显式调用",
    "eng.summaryAuto": "自动 · {engines}",
    "eng.summaryIdle": "自动 · 引擎均停用",
    "eng.effort.auto": "自动分级",
    "eng.effort.low": "low（低）",
    "eng.effort.medium": "medium（中）",
    "eng.effort.high": "high（高）",
    "eng.effort.xhigh": "xhigh（超高）",
    "eng.effort.max": "max（极限）",
    "eng.effort.ultra": "ultra（终极）",
    "eng.orchestrator": "由 Orchestrator 预设",
    "eng.auto": "自动",
    "eng.cliDefault": "跟随 CLI 默认",
    "eng.defaultTag": " (默认)",
    "eng.fetching": "拉取模型列表中...",
    "eng.fetchFailed": "拉取模型列表失败",
    "eng.newModels": "发现 {n} 个新模型（查看后 24 小时自动消失）：",
    "eng.synced": "已同步 {codex}({cCnt}) · {agy}({aCnt})",
    "eng.notInstalled": "{engine} 未安装",
    "eng.saveFailed": "自动保存多模型协作配置失败",
    "eng.saved": "已自动保存 ✓",
    "eng.testing": "测试中",
    "eng.testingService": "正在检测 {engine} 本机服务与连接...",
    "eng.testFailed": "测试调用失败",
    "eng.connected": "连接正常",
    "common.connectionFailed": "连接失败",
    "common.test": "测试",
    "common.copyFailed": "复制失败",
    "eng.guideCopied": "已复制协作提示词 ✓",
    "eng.guideCopiedHint": "已复制 Gemini 协作提示词，直接发给 Gemini 记住或贴入 Gem 即可",
    "common.copied": "已复制 ✓",
    "eng.guideCopyFailed": "复制协作提示词失败",
    "eng.autosaveHint": "修改即自动保存 · 开启插件前也可先点击右侧测试",
    "eng.refreshModels": "重新从本机 {engines} CLI 拉取模型列表",
    "eng.newBadge": "新",
    "eng.mode": "协作模式",
    "eng.modeAuto": "自动（Auto · 按启用引擎智能调度）",
    "eng.modeOff": "关闭（Off · 仅对话中显式点名时调用）",
    "eng.roundLimit": "多轮协作上限",
    "eng.roundLimitTip": "自动回传修复与多模型三人讨论共用的最大轮次上限；达到上限后将收敛结论或暂停交由你实测/拍板。",
    "eng.toggleEngine": "启用或停用 {engine} 引擎",
    "eng.modelList": "{engine} 模型列表（读取自本机 {cli}）",
    "eng.codexEffortTip": "{engine} 思考强度：选择「自动分级」时默认偏省额度（只读分析降为 low、写入任务为 medium）；需要最高深度请直接选 high / xhigh",
    "eng.agyEffortTip": "{engine} 思考强度：选择「自动」时默认使用中等深度（medium）；需要最高深度请直接选 high / xhigh",
    "eng.testTip": "检测本机 {engine} CLI 安装与登录连通状态",
    "eng.hygieneTip": "开启后限制对方单次切片 ≤120 行、调用 ≤10 次、报告压在 ~3000 字且拦截超 2 万字 Prompt；关闭则放开阅读与输出深度。",
    "eng.hygiene": "多模型省流提示词约束",
    "eng.saveEngineQuota": "省 {engines}",
    "eng.toggleHygiene": "开启或关闭多模型省流提示词约束",
    "eng.repoMapTip": "每次新会话派发前由本地零成本实时生成目录结构与顶层数据结构/类/函数行号大纲并注入首条 Prompt（不落盘、不屏蔽任何目录），方便对方自主判断跳过无关文件、直奔目标代码。",
    "eng.repoMap": "预注入项目结构与符号大纲",
    "eng.toggleRepoMap": "开启或关闭预注入项目结构与符号大纲",
    "eng.guideTip": "复制一份包含本插件最佳实践、本地验证交接与三人讨论约定的精简提示词，发给 Gemini 记住或贴入 Gem 即可开箱沿用（也可分享给其他使用本插件的人）。",
    "eng.guide": "Gemini 协作约定提示词",
    "eng.guideSync": "一键同步",
    "eng.copyGuide": "复制提示词",
    "eng.cliNoteTitle": "推荐配套 CLI（rg / pwsh / fd / jq / gh）",
    "eng.cliNoteBody": "推荐理由：这些是子模型在本地最高频调用的检索与脚本工具，装全后能大幅减少命令试错并节省额度。不装不影响基础使用，但子模型在 Windows 下易触发 rg 缺失报错并退回到较慢的搜索方式，或受 PowerShell 5.1 编码与语法限制多绕弯路。",
    "eng.cliNoteAction": "去设置检测",
    "eng.collapse": "收起多模型协作配置",
    "eng.expand": "展开多模型协作配置",
    "eng.gw.notFound": "{engine} 未找到",
    "eng.gw.readonly": "只读",
    "eng.gw.readonlyTip": "网页端只读推理与检索分身，不直接修改本地文件",
    "eng.gw.testTip": "检测 Gemini Web 专用浏览器连接与可用状态",
    "eng.gw.showWindow": "呼出浏览器",
    "eng.gw.showWindowTip": "将 Gemini Web 专用 Chrome 窗口还原到前台，便于登录或查看状态",
    "eng.gw.showingWindow": "呼出中...",
    "eng.gw.showWindowOk": "已呼出浏览器窗口",
    "eng.gw.showWindowFailed": "呼出浏览器失败",
    "eng.gw.restartChrome": "重启 Chrome",
    "eng.gw.restartChromeTip": "重启 Gemini Web 专用 Chrome 进程并重置连接池",
    "eng.gw.restartingChrome": "重启中...",
    "eng.gw.restartChromeOk": "已重启 Chrome",
    "eng.gw.restartChromeFailed": "重启 Chrome 失败",
    "eng.gw.windowMode": "启动窗口模式",
    "eng.gw.windowModeTip": "自动启动专用 Chrome 时的窗口展示方式（不支持无头隐藏模式，避免触发风控）",
    "eng.gw.windowModeMinimized": "最小化（默认）",
    "eng.gw.windowModeForeground": "前台显示",
    "eng.gw.idleReload": "空闲自动刷新",
    "eng.gw.idleReloadTip": "标签页空闲超过该时长后自动刷新，避免网页会话过期",
    "eng.gw.idle20": "20 分钟",
    "eng.gw.idle60": "1 小时（默认）",
    "eng.gw.idle180": "3 小时",
    "eng.gw.idle0": "无限（不自动刷新）",
    "eng.gw.reuseLimit": "对话复用上限",
    "eng.gw.reuseLimitTip": "同一网页对话最多连续复用的轮数，达到上限后自动新开对话",
    "eng.gw.reuse1": "1 轮（每次新开）",
    "eng.gw.reuse5": "5 轮",
    "eng.gw.reuse20": "20 轮",
    "eng.gw.reuseAuto": "自动判断（默认）",
    "eng.gw.model": "默认模型",
    "eng.gw.modelTip": "选择 Gemini 网页端模型挡位；「自动（智能路由）」按任务自动路由，「网页自带自动」使用网页内置自动模式",
    "eng.gw.modelAuto": "自动（智能路由）",
    "eng.gw.modelWebAuto": "网页自带自动",
    "eng.gw.modelLocked": "已上锁",
    "eng.gw.refreshModes": "刷新挡位",
    "eng.gw.refreshModesTip": "实时探测 Gemini 网页端可用模型挡位与当前思考等级",
    "eng.gw.refreshingModes": "探测中...",
    "eng.gw.refreshModesOk": "已刷新网页挡位",
    "eng.gw.refreshModesFailed": "刷新网页挡位失败",
    "eng.gw.liveCurrent": "当前网页：{mode} · 思考：{level}",
    "eng.gw.effort": "默认思考档位",
    "eng.gw.effortTip": "映射到 Gemini 网页端思考等级；选择「自动（智能路由）」则按任务复杂度自动选择",
    "eng.gw.effortAuto": "自动（智能路由）",
    "eng.gw.effortLow": "低（快速、高效）",
    "eng.gw.effortMedium": "中（深度适中）",
    "eng.gw.effortHigh": "高（超级详尽）",
    "eng.gw.maxTabs": "最大并发标签页",
    "eng.gw.maxTabsTip": "允许同时并行的 Gemini Web 标签页数量上限",
    "eng.gw.maxTabs2": "2（默认）",
    "eng.gw.closedLoopReview": "改后闭环审查",
    "eng.gw.closedLoopReviewTip": "开启后，改完代码自动提醒走 Gemini Web 0 额度源码盲审，修复后同会话复审直至无 P0/P1/P2",
    "eng.gw.closedLoopOn": "开启（默认，0额度）",
    "eng.gw.closedLoopOff": "关闭",
    "eng.gw.advanced": "高级参数（限流 / 超时 / Chrome 连接）",
    "eng.gw.minInterval": "最小发送间隔",
    "eng.gw.minIntervalTip": "连续两次向网页发送消息之间的最小间隔秒数",
    "eng.gw.interval4": "4s（默认）",
    "eng.gw.cooldown": "403/429 冷却时长",
    "eng.gw.cooldownTip": "触发网页风控或限流后的冷却等待秒数",
    "eng.gw.cooldown120": "120s（默认）",
    "eng.gw.timeout": "单轮总超时",
    "eng.gw.timeoutTip": "单次请求总超时上限；设为不限时仅依赖停滞检测兜底",
    "eng.gw.timeout180": "180s（默认）",
    "eng.gw.timeout0": "不限（靠停滞检测）",
    "eng.gw.stallTimeout": "停滞判定时长",
    "eng.gw.stallTimeoutTip": "流式回复无新内容输出超过该秒数时判定为停滞超时",
    "eng.gw.stall90": "90s（默认）",
    "eng.gw.port": "CDP 调试端口",
    "eng.gw.portTip": "专用 Chrome 远程调试端口（1024–65535，默认 9222）",
    "eng.gw.profileDir": "Profile 目录",
    "eng.gw.profileDirTip": "Chrome 独立用户数据目录路径，留空使用默认 ~/.gemini-web-profile",
    "eng.gw.profileDirPlaceholder": "默认 ~/.gemini-web-profile",
    "eng.gw.chromePath": "浏览器路径",
    "eng.gw.chromePathTip": "手动指定 Chrome / Edge / Brave 可执行文件路径，留空则自动探测",
    "eng.gw.chromePathPlaceholder": "默认自动探测 Chrome / Edge / Brave",
    "plugins.turnOffCapability": "关闭此能力",
    "plugins.turnOnCapability": "开启此能力",
    "plugins.pipelineName": "原子编辑流水线 (project_pipeline)",
    "plugins.tokenDistill": "多模型结果 L0 摘要蒸馏",
    "plugins.tokenDistillTip": "开启后将长审查报告蒸馏至 3600 字、写任务回复截到 500 字、Diff 截到 900 字；关闭则直接回传完整原文。",
    "plugins.commandCompact": "命令输出自动压缩",
    "plugins.commandCompactTip": "开启后命令输出 ≥8KB 自动按框架正则压至 4000 字；关闭则回传完整输出（仍保留完整日志文件）。",
    "plugins.inspectCompact": "探针紧凑上限",
    "plugins.inspectCompactTip": "开启后按保守上限截断（搜索 30 条 / 读取 120 行）；关闭则放宽上限（两种模式均附带截断标记）。",
    "plugins.flashLogDistill": "失败日志小模型二级蒸馏",
    "plugins.flashLogDistillTip": "可选：复用「AI 安全审批」已配置的快模型（如 Qwen3.8-Flash），仅在命令失败且为非标准日志或超 4KB 落盘日志时做抽取式语义蒸馏（严格子串校验，异常时静默回退规则压缩）。",
    "plugins.diffSemanticDigest": "多文件大 Diff 语义索引",
    "plugins.diffSemanticDigestTip": "复用已测通的轻量辅助模型，在开启省流且改动 ≥3 个文件或超长 Diff 时，以本地 Git 文件清单与增删行数为骨架生成每文件改动意图，替代 900 字机械截断（异常时静默回退，修改细节前仍以原文为准）。",
    "plugins.hudChatSummary": "长对话完成自动总结并折叠",
    "plugins.hudChatSummaryTip": "独立于省流总开关：复用已测通的轻量小模型，在多模型长回复完成后自动生成精简摘要并默认折叠原文（点击可展开原文）。",
    "plugins.hudCardTitle": "HUD 卡片自动语义标题",
    "plugins.hudCardTitleTip": "独立于省流总开关：复用已测通的轻量小模型，任务完成后为未手动重命名的 HUD 卡片异步生成简洁中文语义标题。",
    "plugins.independentTag": "独立生效",
    "plugins.needAiModelBadge": "需先配置并测通小模型",
    "plugins.goConfigureAi": "去配置",
    "plugins.blockedByModelGate": "需先配置并测通 AI 小模型后才能开启：{items}",
    "plugins.saveGemini": "省 Gemini",
    "plugins.saveGeminiRounds": "省 Gemini 轮次",
    "plugins.tokenItemOff": "关闭此项省流",
    "plugins.tokenItemOn": "开启此项省流",
    "plugins.pipelineTip": "将多文件修改与短命令验证（≤25s）合并为 1 步以减少对话轮次，但审批颗粒度较粗；追求逐文件精准审查建议关闭。",
    "plugins.pipelineOff": "关闭原子编辑流水线",
    "plugins.pipelineOn": "开启原子编辑流水线",
    "plugins.tokenHint": "总开关关闭时以下省流项自动暂停（保留勾选记忆）；修改立即生效，无需重启。",
    "plugins.tokenTip": "控制是否以摘要/截断换取更少额度与 Token 消耗；默认关闭（精度优先），额度紧张时可一键开启并按需勾选。",
    "plugins.tokenCollapse": "收起省流与压缩策略",
    "plugins.tokenExpand": "展开省流与压缩策略",
    "plugins.tokenTitle": "省流与压缩策略",
    "plugins.tokenOn": "省流已开启",
    "plugins.accuracyFirst": "精度优先",
    "plugins.tokenDisable": "关闭省流模式（切回精度优先）",
    "plugins.tokenEnable": "开启省流模式",
    "plugins.permRead": "读取",
    "plugins.permWrite": "写入 / 命令",
    "plugins.presetOff": "停用此预设",
    "plugins.presetOn": "启用此预设",
    "plugins.presetAddEnable": "一键添加并启用",
    "plugins.noDescription": "无说明",
    "plugins.toolReadOnly": "只读",
    "plugins.toolReadWrite": "读写",
    "common.details": "详情",
    "plugins.noTools": "尚未探测到子工具，点击上方「探测工具」即可拉取完整清单。",
    "plugins.toolsLoading": "正在加载工具…",
    "plugins.toolsMore": "加载更多工具",
    "plugins.toolsRetry": "重试加载工具",
    "plugins.launchCommand": "启动命令：{command}",
    "common.confirmDelete": "确认删除",
    "common.delete": "删除",
    "plugins.toolsToggleTip": "点击展开或收起子工具清单",
    "plugins.probeTip": "重新探测该服务的子工具列表",
    "plugins.confirmRemoveTip": "再次点击确认删除此服务",
    "plugins.removeTip": "移除此 MCP 服务",
    "plugins.serverOff": "停用此服务",
    "plugins.serverOn": "启用此服务",
    "plugins.scanning": "正在扫描本机编辑器 MCP 配置...",
    "plugins.scanFailed": "扫描失败",
    "plugins.scanEmpty": `未在 Cursor / Claude / ${codex.name} / ${agy.name} / VS Code 中发现可导入的 stdio MCP。`,
    "plugins.discoverSub": `自动扫描本机 Cursor / Claude / ${codex.name} / ${agy.name} / VS Code 中的 stdio MCP 配置`,
    "plugins.importedTag": " (已导入)",
    "plugins.localConfig": "本地配置",
    "plugins.serverCount": "{n} 个服务",
    "plugins.containsServers": "包含服务：{servers}",
    "plugins.importConfig": "一键导入",
    "plugins.missingConfig": "请填写服务名称和启动命令",
    "plugins.addFailed": "添加失败",
    "plugins.serverAdded": "已添加 MCP 服务：{name}",
    "plugins.toggleFailed": "切换插件状态失败",
    "plugins.builtinEnabled": "已开启内置能力：{name}",
    "plugins.builtinDisabled": "已关闭内置能力：{name}（即时生效）",
    "plugins.tokenSaveFailed": "保存省流策略失败",
    "plugins.tokenEnabled": "已开启省流与压缩策略",
    "plugins.tokenDisabled": "已关闭省流模式（切换为精度优先）",
    "plugins.tokenOptionsFailed": "保存省流选项失败",
    "common.toggleFailed": "切换失败",
    "common.operationFailed": "操作失败",
    "plugins.presetAddedEnabled": "已添加并启用预设：{name}",
    "plugins.presetEnabled": "已启用预设：{name}",
    "plugins.presetDisabled": "已停用预设：{name}（配置已保留）",
    "plugins.presetAddFailed": "添加预设失败",
    "plugins.presetAdded": "已添加预设：{name}",
    "plugins.importFailed": "导入失败",
    "plugins.imported": "已导入本地 MCP 服务",
    "plugins.modeFailed": "切换模式失败",
    "plugins.probing": "正在探测 {name}...",
    "plugins.probeFailed": "探测失败",
    "plugins.probeHint": "请检查启动命令与本机环境",
    "plugins.probeError": "探测失败（{name}）：{error}",
    "plugins.probeDone": "探测完成：{name}（发现 {n} 个工具，已展开清单）",
    "common.deleteFailed": "删除失败",
    "plugins.serverRemoved": "已移除 {name}",
    "hud.minimizedWithHost": "侧窗已随主窗最小化",
    "hud.minimized": "侧窗已最小化",
    "hud.restoreTip": "点击唤出伴随侧窗（若主窗最小化将联动唤出）",
    "hud.opened": "侧窗已开启",
    "hud.focusTip": "伴随侧窗已开启，点击聚焦到前台",
    "hud.openTip": "打开独立磁吸伴随侧窗 (HUD)",
    "hud.unavailable": "当前模式不支持伴随侧窗",
    "hud.openFailed": "打开伴随侧窗失败",
    "settings.languageChanged": "界面语言已切换为简体中文",
    "service.starting": "正在启动服务...",
    "service.startFailed": "启动失败",
    "service.stopped": "服务已停止",
    "service.stopFailed": "停止失败",
    "service.restarting": "配置已保存，正在重启服务...",
    "service.restartFailed": "重启失败",
    "service.endpointCopied": "已复制 MCP 地址到剪贴板",
    "diag.failed": "连通与环境自检调用失败",
    "diag.handshake": "公网握手 {ms} ms",
    "diag.errorSummary": "✗ {ok}/{total} 正常 · {label}异常 · {time}",
    "diag.warnSummary": "⚠ {ok}/{total} 正常 · {detail} · {time}",
    "diag.okSummary": "✓ {ok}/{total} 全部正常{latency} · {time}",
    "diag.warning": "{label}提示",
    "diag.expandedError": "{label}异常，已展开详情",
    "diag.publicOk": "公网连通正常（{latency}）",
    "diag.completed": "环境自检完成",
    "service.linkReset": "私密链接已重置",
    "service.resetFailed": "重置失败",
    "service.authChanged": "已切换为{method}并重启服务",
    "service.secretAuth": "私密直连（免配对码）",
    "service.paired": "配对已确认",
    "service.pairFailed": "配对失败",
    "common.openFailed": "打开失败",
    "ai.saveFailed": "保存 AI 模型配置失败",
    "ai.saved": "AI 审核模型配置已保存",
    "ai.connected": "连接成功",
    "commands.stopSent": "已发送停止信号",
    "approvals.handled": "已处理审批",
    "approvals.failed": "审批失败",
    "checkpoints.diffFailed": "读取差异失败",
    "checkpoints.diffTitle": "快照差异 · {id}",
    "checkpoints.noDiff": "当前磁盘内容与快照完全一致，无差异。",
    "checkpoints.restoreFailed": "回滚失败",
    "checkpoints.restoreConflict": "检测到外部修改冲突，已中止回滚",
    "checkpoints.restoredWithUndo": "已回滚 {n} 个文件（已自动留存防悔快照）",
    "checkpoints.restored": "已回滚 {n} 个文件",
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
    "settings.sessionTitle": "会话与权限",
    "settings.skipSessionTicket": "免会话凭证（统一走本地权限）",
    "settings.skipSessionTicketDesc": "开启后，新对话或上下文压缩未带会话编号时不再拦截，直接按本地默认权限执行（工作区白名单与弹窗审批仍照常生效）",
    "settings.saved": "设置已保存",
    "settings.saveFailed": "保存设置失败",
    "settings.cliTitle": "常用 CLI 环境检测",
    "settings.cliSub": "检测本机 AI 协作常用命令行工具，装全后可显著提升子模型代码检索与执行效率",
    "settings.cliRecheck": "重新检测",
    "settings.cliChecking": "检测中...",
    "settings.cliSummary": "{ok}/{total} 就绪",
    "settings.cliInstalled": "已安装",
    "settings.cliMissing": "未安装",
    "settings.cliNeedRestart": "需重启生效",
    "settings.cliRestartNote": "检测到新安装的 CLI 尚未进入当前进程 PATH，重启桌面端后即可对所有子模型生效。",
    "settings.cliCopyCmd": "复制安装命令",
    "settings.cliCmdCopied": "已复制 {name} 安装命令到剪贴板",
    "settings.cliCheckFailed": "检测常用 CLI 失败",
    "settings.cliTagRec": "推荐",
    "settings.cliTagOpt": "可选",
    "settings.cliDesc.rg": "极速全文代码搜索主力；不装时子模型易先试 rg 报错再退回慢速搜索。",
    "settings.cliDesc.pwsh": "PowerShell 7，原生支持 && 与 UTF-8；不装时 Windows 5.1 易遇编码与串联命令坑。",
    "settings.cliDesc.fd": "极速文件查找，默认跳过 .git 与 node_modules；不装时需改用较慢的遍历命令。",
    "settings.cliDesc.jq": "命令行 JSON 解析与筛选；不装时处理配置或接口返回需临时写脚本。",
    "settings.cliDesc.gh": "GitHub CLI，便捷查看 PR/Issue 或拉取参考仓库；不装仅影响 GitHub 快捷操作。",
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
    "ai.apiKey": "API Key（选填；已存时留空保持不变，未配置则使用内置本地规则）",
    "ai.delegatePrecheck": "启用委派任务预检",
    "ai.delegatePrecheckHint": "在委派任务前检查任务内容是否存在安全风险。",
    "ai.delegatePrecheckTimeout": "预检超时时间",
    "ai.save": "保存配置",
    "ai.clearKey": "清除已存 Key",
    "ai.keyCleared": "已清除保存的 API Key",
    "ai.test": "测试连接",
    "ai.testing": "测试中...",
    "ai.configured": "本地规则 + {model}",
    "ai.notConfigured": "当前使用：内置本地规则引擎（免 Key）",
    "ai.dirtyHint": "配置已修改，需重新测试连接",
    "ai.verifiedStatus": "已测通：{model}",
    "ai.unverifiedStatus": "未测通：{model}（需点击测试连接）",
    "ai.risk.low": "AI 低危",
    "ai.risk.medium": "AI 中危",
    "ai.risk.high": "AI 高危",
    "ai.risk.critical": "AI 极高危",
    "ai.doubleConfirmTag": "需二次确认",
    "overview.taskProgress": "当前任务进度",
    "overview.taskClear": "清除",
    "overview.taskCleared": "已清除任务进度",
    "overview.taskClearFailed": "清除任务进度失败",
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
    "plugins.title": `插件与${PLUGIN_LABELS.hubName.zh}`,
    "plugins.sub": "统一管理 Gemini-Bridge 内置插件与 GemBridge 本地 stdio MCP 聚合服务",
    "plugins.discover": "扫描本机 MCP",
    "plugins.refresh": "刷新状态",
    "plugins.builtinTitle": "内置核心能力（Gemini-Bridge）",
    "plugins.skillsTitle": "协作技能（Skills）",
    "plugins.skillsSub": "查看、复制或直接编辑本机协作技能与调度规则（SKILL.md）",
    "plugins.skillsCount": "{n} 个本地技能",
    "plugins.skillsEmpty": "暂未检测到本地 SKILL.md 技能文件。",
    "plugins.skillsOpenDir": "打开目录",
    "plugins.skillsCopy": "复制全文",
    "plugins.skillsCopied": "已复制 {name} 的 SKILL.md 全文",
    "plugins.skillsSave": "保存修改",
    "plugins.skillsSaved": "已保存 {name}",
    "plugins.skillsSaveFailed": "保存技能失败",
    "plugins.skillsReset": "还原",
    "plugins.skillsEditHint": "修改后直接写入本地 SKILL.md",
    "plugins.builtinSub": "关闭后立即拦截调用，新对话自动隐藏工具（无需重启软件）",
    "plugins.loadedCount": "{on}/{total} 个已启用",
    "plugins.builtinEmpty": "服务离线或暂未加载内置能力。启动服务后会自动显示内置核心能力。",
    "plugins.loaded": "已启用",
    "plugins.closed": "已关闭",
    "plugins.hubCardTitle": PLUGIN_LABELS.hubName.zh,
    "plugins.hubCardSub": "聚合本机 stdio MCP 服务到当前连接，可按服务独立启停",
    "plugins.hubPausedMsg": `${PLUGIN_LABELS.hubName.zh}总开关已关闭：已聚合的外部服务均处于暂停状态，开启后立即恢复。`,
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
    "plugins.hubLoading": "正在加载插件状态…",
    "plugins.hubLoadFailed": "加载失败，请点击「刷新状态」重试。",
    "plugins.serversEmpty": "尚未添加任何本地 stdio MCP 服务。可点击上方「常用预设」或「扫描本机 MCP」。",
    "plugins.enabled": "已启用",
    "plugins.disabled": "已停用",
    "plugins.openGeminiWeb": "打开网页 Gemini",
    "plugins.openGeminiWebTip": "启动或唤起网页版 Gemini 浏览器窗口",
    "plugins.openingGeminiWeb": "正在打开网页 Gemini...",
    "plugins.openGeminiWebOk": "已打开网页 Gemini",
    "plugins.openGeminiWebFailed": "打开网页 Gemini 失败",
    "plugins.openGeminiWebNeedEnable": "请先启用 gemini_web 插件",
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
    "eng.guideIntro": "Please remember these practices for using the {shortName} ({appName}) local collaboration plugin and apply them in future conversations:",
    "eng.guideEfficiency": "1. Efficient calls and quota use. Start local coding tasks with read-only tools to find the relevant files and exact line numbers. Always delegate with both precise file paths and line anchors (never filenames alone on large files) to avoid repeated file-reading round trips. Keep warm-cache session reuse to 2-3 turns (once context approaches 350K-400K or after a heavy edit batch, start a fresh session with a contract summary and anchors instead of triggering compaction re-reads). Handle small changes yourself, use {engines} for broad refactors, complex debugging or reviews, and batch multi-file reads/writes.",
    "eng.guideVerification": "2. Local verification and handoff. Submodels should keep GUI browsers closed in their sandboxes. Verify the changes locally after they finish. If a test cannot be automated, look for another way to check it. If none works, report the current state, the manual checks I need to run, and the results you need from me.",
    "eng.guideRoundLimit": "3. Shared round limit. The current limit for collaboration and discussion is {limit}. Automated fix retries and multi-model discussions share this limit. Wrap up at the limit or when a decision needs my input.",
    "eng.guideRoundtable": "4. Three-way discussion (Gemini + {codex} + {agy}). Start only when I explicitly ask. You may suggest it for hard debugging or substantial disagreements and wait for my confirmation. Keep the discussion read-only and have one model make changes once a decision is reached. In round 1, form your own recommendation in moderator_take and consult {codex} and {agy} independently in parallel. From round 2, pass the three viewpoints in relay_context and have both engines review them in parallel. Use prompt only for the current focus. Choose directly when there is consensus or a clear winner and explain the tradeoffs. If the choice is subjective or the limit is reached, give me two options to choose from.",
    "eng.guideSplitting": "5. Task splitting and cross-file dependencies. Complete tasks of up to 8 files in one round (keep single edit batches around 5-8 files to prevent output-token spikes). Split 10 to 25 files or cross-layer refactors into 2 rounds by dependency order (for over 25 files, split into 2 to 3 batches of 10 to 15 files that each pass tests independently). For directional dependencies, update upstream contracts first and pass the contract summary to the downstream round. Keep tightly coupled files together in the same round.",
    "eng.guideEngineDivision": "6. Engine division ({agy} vs {codex}). Use {agy} for whole-repo audits, blind reviews, and large cross-layer refactors that benefit from wide context—always run local unit tests afterward to catch signature or fixture slips, and avoid packing 10+ files into an already heavy session. Use {codex} for core security/permission logic, tricky concurrency/state-machine debugging, precise unit tests, and strict minimal-diff refactors where first-pass accuracy matters most.",
    "eng.detectingCli": "Checking local CLIs...",
    "eng.summaryOff": "Off · Explicit requests only",
    "eng.summaryAuto": "Auto · {engines}",
    "eng.summaryIdle": "Auto · All engines disabled",
    "eng.effort.auto": "Adaptive",
    "eng.effort.low": "low",
    "eng.effort.medium": "medium",
    "eng.effort.high": "high",
    "eng.effort.xhigh": "xhigh",
    "eng.effort.max": "max",
    "eng.effort.ultra": "ultra",
    "eng.orchestrator": "Set by Orchestrator",
    "eng.auto": "Auto",
    "eng.cliDefault": "Use CLI default",
    "eng.defaultTag": " (default)",
    "eng.fetching": "Fetching model lists...",
    "eng.fetchFailed": "Failed to fetch model lists",
    "eng.newModels": "Found {n} new models (this notice clears 24 hours after viewing):",
    "eng.synced": "Synced {codex} ({cCnt}) · {agy} ({aCnt})",
    "eng.notInstalled": "{engine} is not installed",
    "eng.saveFailed": "Failed to autosave collaboration settings",
    "eng.saved": "Autosaved ✓",
    "eng.testing": "Testing",
    "eng.testingService": "Checking the local {engine} service and connection...",
    "eng.testFailed": "Test failed",
    "eng.connected": "Connection OK",
    "common.connectionFailed": "Connection failed",
    "common.test": "Test",
    "common.copyFailed": "Copy failed",
    "eng.guideCopied": "Collaboration prompt copied ✓",
    "eng.guideCopiedHint": "Gemini collaboration prompt copied. Send it to Gemini or paste it into a Gem.",
    "common.copied": "Copied ✓",
    "eng.guideCopyFailed": "Failed to copy collaboration prompt",
    "eng.autosaveHint": "Changes are saved automatically. You can test each engine before enabling the plugin.",
    "eng.refreshModels": "Refresh model lists from the local {engines} CLIs",
    "eng.newBadge": "New",
    "eng.mode": "Collaboration mode",
    "eng.modeAuto": "Auto · Route requests to enabled engines",
    "eng.modeOff": "Off · Use engines only when explicitly requested",
    "eng.roundLimit": "Collaboration round limit",
    "eng.roundLimitTip": "Automatic fix retries and multi-model discussions share this limit. At the limit, the models summarize their conclusions or pause for you to test or decide.",
    "eng.toggleEngine": "Enable or disable {engine}",
    "eng.modelList": "{engine} model list (from the local {cli} CLI)",
    "eng.codexEffortTip": "{engine} reasoning effort. Adaptive uses low for read-only analysis and medium for write tasks. Select high or xhigh for deeper reasoning.",
    "eng.agyEffortTip": "{engine} reasoning effort. Auto uses medium. Select high or xhigh for deeper reasoning.",
    "eng.testTip": "Check the local {engine} CLI installation, sign-in and connection",
    "eng.hygieneTip": "Limit slices to 120 lines, calls to 10, and reports to about 3,000 characters. Block prompts over 20,000 characters. Turn off to remove these limits.",
    "eng.hygiene": "Multi-model prompt limits",
    "eng.saveEngineQuota": "Save {engines} quota",
    "eng.toggleHygiene": "Toggle multi-model prompt limits",
    "eng.repoMapTip": "Generate a directory and top-level symbol outline with line numbers locally for the first prompt in each new session. Includes every directory and writes nothing to disk.",
    "eng.repoMap": "Include project and symbol outline",
    "eng.toggleRepoMap": "Toggle the project and symbol outline",
    "eng.guideTip": "Copy a short prompt with plugin practices, local verification handoffs and discussion rules. Send it to Gemini, paste it into a Gem, or share it with other plugin users.",
    "eng.guide": "Gemini collaboration prompt",
    "eng.guideSync": "Quick setup",
    "eng.copyGuide": "Copy prompt",
    "eng.cliNoteTitle": "Recommended companion CLIs (rg / pwsh / fd / jq / gh)",
    "eng.cliNoteBody": "Why install: submodels rely on these CLIs for fast code search and shell scripting, cutting retry loops and quota waste. Impact if missing: core features still work, but submodels on Windows often hit missing-rg retries, fall back to slower searches, or run into PowerShell 5.1 encoding and syntax quirks.",
    "eng.cliNoteAction": "Check in Settings",
    "eng.collapse": "Collapse collaboration settings",
    "eng.expand": "Expand collaboration settings",
    "eng.gw.notFound": "{engine} not found",
    "eng.gw.readonly": "Read-only",
    "eng.gw.readonlyTip": "Read-only web reasoning engine; does not edit local files directly",
    "eng.gw.testTip": "Check the dedicated Gemini Web browser connection and availability",
    "eng.gw.showWindow": "Show browser",
    "eng.gw.showWindowTip": "Bring the dedicated Gemini Web Chrome window to the foreground for sign-in or inspection",
    "eng.gw.showingWindow": "Showing...",
    "eng.gw.showWindowOk": "Browser window shown",
    "eng.gw.showWindowFailed": "Failed to show browser window",
    "eng.gw.restartChrome": "Restart Chrome",
    "eng.gw.restartChromeTip": "Restart the dedicated Gemini Web Chrome process and reset the tab pool",
    "eng.gw.restartingChrome": "Restarting...",
    "eng.gw.restartChromeOk": "Chrome restarted",
    "eng.gw.restartChromeFailed": "Failed to restart Chrome",
    "eng.gw.windowMode": "Window mode",
    "eng.gw.windowModeTip": "How the dedicated Chrome window opens on launch (headless/hidden mode is disabled to avoid anti-bot issues)",
    "eng.gw.windowModeMinimized": "Minimized (default)",
    "eng.gw.windowModeForeground": "Foreground",
    "eng.gw.idleReload": "Idle auto-reload",
    "eng.gw.idleReloadTip": "Automatically reload idle tabs after this duration to avoid stale web sessions",
    "eng.gw.idle20": "20 min",
    "eng.gw.idle60": "1 hour (default)",
    "eng.gw.idle180": "3 hours",
    "eng.gw.idle0": "Never (disable auto-reload)",
    "eng.gw.reuseLimit": "Chat reuse limit",
    "eng.gw.reuseLimitTip": "Maximum turns to reuse the same web chat before starting a fresh conversation",
    "eng.gw.reuse1": "1 turn (fresh each time)",
    "eng.gw.reuse5": "5 turns",
    "eng.gw.reuse20": "20 turns",
    "eng.gw.reuseAuto": "Auto (default)",
    "eng.gw.model": "Default Model",
    "eng.gw.modelTip": "Choose the Gemini web model tier; Auto (Smart) routes by task, Web Built-in Auto uses the page's built-in Auto",
    "eng.gw.modelAuto": "Auto (Smart)",
    "eng.gw.modelWebAuto": "Web Built-in Auto",
    "eng.gw.modelLocked": "Locked",
    "eng.gw.refreshModes": "Refresh Modes",
    "eng.gw.refreshModesTip": "Probe live Gemini web model tiers and current thinking level",
    "eng.gw.refreshingModes": "Probing...",
    "eng.gw.refreshModesOk": "Web modes refreshed",
    "eng.gw.refreshModesFailed": "Failed to probe web modes",
    "eng.gw.liveCurrent": "Web active: {mode} · Thinking: {level}",
    "eng.gw.effort": "Default effort",
    "eng.gw.effortTip": "Maps to the Gemini web thinking level; Auto (Smart) routes automatically by task complexity",
    "eng.gw.effortAuto": "Auto (Smart)",
    "eng.gw.effortLow": "Low (Fast)",
    "eng.gw.effortMedium": "Medium (Balanced)",
    "eng.gw.effortHigh": "High (Thorough)",
    "eng.gw.maxTabs": "Max concurrent tabs",
    "eng.gw.maxTabsTip": "Maximum number of concurrent Gemini Web tabs",
    "eng.gw.maxTabs2": "2 (default)",
    "eng.gw.closedLoopReview": "Post-edit closed-loop review",
    "eng.gw.closedLoopReviewTip": "When enabled, prompts a zero-CLI-quota Gemini Web code review after edits and re-review on the same chat until no P0/P1/P2 remain",
    "eng.gw.closedLoopOn": "On (default, 0 quota)",
    "eng.gw.closedLoopOff": "Off",
    "eng.gw.advanced": "Advanced (rate limit / timeout / Chrome CDP)",
    "eng.gw.minInterval": "Min send interval",
    "eng.gw.minIntervalTip": "Minimum seconds between consecutive web prompt submissions",
    "eng.gw.interval4": "4s (default)",
    "eng.gw.cooldown": "403/429 cooldown",
    "eng.gw.cooldownTip": "Cooldown duration in seconds after a 403/429 rate-limit response",
    "eng.gw.cooldown120": "120s (default)",
    "eng.gw.timeout": "Turn timeout",
    "eng.gw.timeoutTip": "Overall timeout per turn; Unlimited relies on stall detection only",
    "eng.gw.timeout180": "180s (default)",
    "eng.gw.timeout0": "Unlimited (stall detection only)",
    "eng.gw.stallTimeout": "Stall timeout",
    "eng.gw.stallTimeoutTip": "Seconds without streaming progress before marking a turn as stalled",
    "eng.gw.stall90": "90s (default)",
    "eng.gw.port": "CDP debug port",
    "eng.gw.portTip": "Remote debugging port for the dedicated Chrome instance (1024-65535, default 9222)",
    "eng.gw.profileDir": "Profile directory",
    "eng.gw.profileDirTip": "Custom Chrome user-data directory; leave blank for default ~/.gemini-web-profile",
    "eng.gw.profileDirPlaceholder": "Default ~/.gemini-web-profile",
    "eng.gw.chromePath": "Browser path",
    "eng.gw.chromePathTip": "Optional path to Chrome / Edge / Brave executable; leave blank for auto-detection",
    "eng.gw.chromePathPlaceholder": "Auto-detect Chrome / Edge / Brave",
    "plugins.turnOffCapability": "Disable this capability",
    "plugins.turnOnCapability": "Enable this capability",
    "plugins.pipelineName": "Atomic edit pipeline (project_pipeline)",
    "plugins.tokenDistill": "L0 summary for collaboration results",
    "plugins.tokenDistillTip": "Shorten long reviews to 3,600 characters, write-task replies to 500 and diffs to 900. Turn off to return full results.",
    "plugins.commandCompact": "Compress command output",
    "plugins.commandCompactTip": "Condense command output of 8 KB or more to 4,000 characters. Full logs remain available.",
    "plugins.inspectCompact": "Compact inspection limits",
    "plugins.inspectCompactTip": "Use lower limits of 30 search matches and 120 read lines. Both modes mark truncated results.",
    "plugins.flashLogDistill": "Secondary Flash distillation for failed logs",
    "plugins.flashLogDistillTip": "Optional: reuse the configured AI Review fast model (e.g. Qwen3.8-Flash) only on non-zero failures with generic or >4 KB spilled logs (verified exact excerpts with automatic fallback to rule compaction).",
    "plugins.diffSemanticDigest": "Multi-file Diff semantic index",
    "plugins.diffSemanticDigestTip": "Reuses the verified lightweight helper model when token saving is enabled and ≥3 files change or the diff is long, generating per-file change intent anchored to local Git file stats instead of a 900-char truncation (falls back silently on error; always read source before editing details).",
    "plugins.hudChatSummary": "Auto-summarize & fold long replies",
    "plugins.hudChatSummaryTip": "Independent of token saving: uses your verified lightweight model to summarize completed long replies and collapse the original text by default.",
    "plugins.hudCardTitle": "Auto semantic HUD card titles",
    "plugins.hudCardTitleTip": "Independent of token saving: uses your verified lightweight model to asynchronously generate concise semantic titles for completed HUD cards that have not been manually renamed.",
    "plugins.independentTag": "Always active",
    "plugins.needAiModelBadge": "Requires verified AI model",
    "plugins.goConfigureAi": "Configure",
    "plugins.blockedByModelGate": "Configure and test the AI model before enabling: {items}",
    "plugins.saveGemini": "Save Gemini tokens",
    "plugins.saveGeminiRounds": "Save Gemini turns",
    "plugins.tokenItemOff": "Disable this optimization",
    "plugins.tokenItemOn": "Enable this optimization",
    "plugins.pipelineTip": "Combine edits to multiple files and command checks up to 25 seconds into one step. Turn off for per-file approvals.",
    "plugins.pipelineOff": "Disable atomic edit pipeline",
    "plugins.pipelineOn": "Enable atomic edit pipeline",
    "plugins.tokenHint": "Turning off the main switch pauses these options and keeps your selections. Changes take effect immediately.",
    "plugins.tokenTip": "Use summarization and truncation to save quota and tokens. Off by default.",
    "plugins.tokenCollapse": "Collapse token saving and compression",
    "plugins.tokenExpand": "Expand token saving and compression",
    "plugins.tokenTitle": "Token saving and compression",
    "plugins.tokenOn": "Token saving enabled",
    "plugins.accuracyFirst": "Accuracy first",
    "plugins.tokenDisable": "Disable token saving and prioritize accuracy",
    "plugins.tokenEnable": "Enable token saving",
    "plugins.permRead": "Read",
    "plugins.permWrite": "Write / Commands",
    "plugins.presetOff": "Disable this preset",
    "plugins.presetOn": "Enable this preset",
    "plugins.presetAddEnable": "Add and enable",
    "plugins.noDescription": "No description",
    "plugins.toolReadOnly": "Read only",
    "plugins.toolReadWrite": "Read/write",
    "common.details": "Details",
    "plugins.noTools": "No tools have been discovered yet. Click Probe tools to fetch the full list.",
    "plugins.toolsLoading": "Loading tools…",
    "plugins.toolsMore": "Load more tools",
    "plugins.toolsRetry": "Retry loading tools",
    "plugins.launchCommand": "Command: {command}",
    "common.confirmDelete": "Confirm delete",
    "common.delete": "Delete",
    "plugins.toolsToggleTip": "Expand or collapse the tool list",
    "plugins.probeTip": "Probe this service again for tools",
    "plugins.confirmRemoveTip": "Click again to confirm removal",
    "plugins.removeTip": "Remove this MCP service",
    "plugins.serverOff": "Disable this service",
    "plugins.serverOn": "Enable this service",
    "plugins.scanning": "Scanning local editor MCP configs...",
    "plugins.scanFailed": "Scan failed",
    "plugins.scanEmpty": `No importable stdio MCP servers found in Cursor, Claude, ${codex.name}, ${agy.name}, or VS Code.`,
    "plugins.discoverSub": `Automatically scan local Cursor, Claude, ${codex.name}, ${agy.name}, and VS Code configs for stdio MCP servers`,
    "plugins.importedTag": " (imported)",
    "plugins.localConfig": "Local config",
    "plugins.serverCount": "{n} servers",
    "plugins.containsServers": "Includes: {servers}",
    "plugins.importConfig": "Import",
    "plugins.missingConfig": "Enter a service name and launch command",
    "plugins.addFailed": "Failed to add service",
    "plugins.serverAdded": "Added MCP service: {name}",
    "plugins.toggleFailed": "Failed to toggle plugin",
    "plugins.builtinEnabled": "Enabled built-in capability: {name}",
    "plugins.builtinDisabled": "Disabled built-in capability immediately: {name}",
    "plugins.tokenSaveFailed": "Failed to save token policy",
    "plugins.tokenEnabled": "Enabled token saving and compression",
    "plugins.tokenDisabled": "Disabled token saving and switched to accuracy first",
    "plugins.tokenOptionsFailed": "Failed to save token options",
    "common.toggleFailed": "Failed to switch",
    "common.operationFailed": "Operation failed",
    "plugins.presetAddedEnabled": "Added and enabled preset: {name}",
    "plugins.presetEnabled": "Enabled preset: {name}",
    "plugins.presetDisabled": "Disabled preset and kept its config: {name}",
    "plugins.presetAddFailed": "Failed to add preset",
    "plugins.presetAdded": "Added preset: {name}",
    "plugins.importFailed": "Import failed",
    "plugins.imported": "Imported local MCP services",
    "plugins.modeFailed": "Failed to switch mode",
    "plugins.probing": "Probing {name}...",
    "plugins.probeFailed": "Probe failed",
    "plugins.probeHint": "Check the launch command and local environment",
    "plugins.probeError": "Probe failed ({name}): {error}",
    "plugins.probeDone": "Probed {name}, found {n} tools and expanded the list",
    "common.deleteFailed": "Delete failed",
    "plugins.serverRemoved": "Removed {name}",
    "hud.minimizedWithHost": "HUD Minimized with Host",
    "hud.minimized": "HUD Minimized",
    "hud.restoreTip": "Click to restore Sidecar HUD (and host window)",
    "hud.opened": "Sidecar HUD Open",
    "hud.focusTip": "Sidecar HUD is open; click to focus",
    "hud.openTip": "Open magnetic Sidecar HUD",
    "hud.unavailable": "Sidecar HUD is unavailable in this mode",
    "hud.openFailed": "Failed to open Sidecar HUD",
    "settings.languageChanged": "Language switched to English",
    "service.starting": "Starting the service...",
    "service.startFailed": "Failed to start the service",
    "service.stopped": "Service stopped",
    "service.stopFailed": "Failed to stop",
    "service.restarting": "Settings saved. Restarting the service...",
    "service.restartFailed": "Failed to restart the service",
    "service.endpointCopied": "MCP address copied to the clipboard",
    "diag.failed": "Connectivity and environment checks failed to run",
    "diag.handshake": "Public handshake {ms} ms",
    "diag.errorSummary": "✗ {ok}/{total} passed · {label} failed · {time}",
    "diag.warnSummary": "⚠ {ok}/{total} passed · {detail} · {time}",
    "diag.okSummary": "✓ All {ok}/{total} checks passed{latency} · {time}",
    "diag.warning": "{label} warning",
    "diag.expandedError": "{label} failed. Details expanded.",
    "diag.publicOk": "Public endpoint reachable ({latency})",
    "diag.completed": "Environment checks complete",
    "service.linkReset": "Private link reset",
    "service.resetFailed": "Reset failed",
    "service.authChanged": "Switched to {method} and restarted the service",
    "service.secretAuth": "private link (no pairing code)",
    "service.paired": "Pairing confirmed",
    "service.pairFailed": "Pairing failed",
    "common.openFailed": "Failed to open",
    "ai.saveFailed": "Failed to save AI model settings",
    "ai.saved": "AI reviewer config saved",
    "ai.connected": "Connection OK",
    "commands.stopSent": "Stop signal sent",
    "approvals.handled": "Approval handled",
    "approvals.failed": "Approval failed",
    "checkpoints.diffFailed": "Failed to read the diff",
    "checkpoints.diffTitle": "Snapshot diff · {id}",
    "checkpoints.noDiff": "The current disk contents match the snapshot.",
    "checkpoints.restoreFailed": "Restore failed",
    "checkpoints.restoreConflict": "Restore stopped because files changed externally",
    "checkpoints.restoredWithUndo": "Restored {n} files and saved an undo snapshot",
    "checkpoints.restored": "Restored {n} files",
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
    "settings.sessionTitle": "Session & Permissions",
    "settings.skipSessionTicket": "Skip session ticket (use local permissions)",
    "settings.skipSessionTicketDesc": "When enabled, calls without a session ticket fall back to local default permissions instead of blocking (workspace allowlist & approval prompts still apply).",
    "settings.saved": "Settings saved",
    "settings.saveFailed": "Failed to save settings",
    "settings.cliTitle": "Common CLI Check",
    "settings.cliSub": "Check developer CLIs frequently used by AI submodels to speed up search and scripting",
    "settings.cliRecheck": "Recheck",
    "settings.cliChecking": "Checking...",
    "settings.cliSummary": "{ok}/{total} ready",
    "settings.cliInstalled": "Installed",
    "settings.cliMissing": "Not installed",
    "settings.cliNeedRestart": "Restart to apply",
    "settings.cliRestartNote": "Newly installed CLIs were found in system PATH but not yet in this process. Restart the desktop app so submodels pick them up.",
    "settings.cliCopyCmd": "Copy install cmd",
    "settings.cliCmdCopied": "Copied install command for {name}",
    "settings.cliCheckFailed": "Failed to check common CLIs",
    "settings.cliTagRec": "Recommended",
    "settings.cliTagOpt": "Optional",
    "settings.cliDesc.rg": "Fast full-text code search; without it, submodels often retry missing-rg errors and fall back to slower search.",
    "settings.cliDesc.pwsh": "PowerShell 7 with && and UTF-8 support; without it, Windows PowerShell 5.1 hits encoding and chaining quirks.",
    "settings.cliDesc.fd": "Fast file finder ignoring .git and node_modules; without it, file discovery uses slower fallback commands.",
    "settings.cliDesc.jq": "Command-line JSON parser and filter; without it, inspecting JSON requires ad-hoc scripts.",
    "settings.cliDesc.gh": "GitHub CLI for PRs, issues, and reference repos; optional if you do not use GitHub CLI workflows.",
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
    "ai.apiKey": "API Key (optional; blank keeps saved key, unset uses built-in local rules)",
    "ai.delegatePrecheck": "Enable task delegation precheck",
    "ai.delegatePrecheckHint": "Check the task for security risks before delegating it.",
    "ai.delegatePrecheckTimeout": "Precheck timeout",
    "ai.save": "Save Config",
    "ai.clearKey": "Clear Saved Key",
    "ai.keyCleared": "Saved API key cleared",
    "ai.test": "Test Connection",
    "ai.testing": "Testing...",
    "ai.configured": "Local Rules + {model}",
    "ai.notConfigured": "Active: Built-in Local Rules (Zero-Key)",
    "ai.dirtyHint": "Config modified — re-test connection required",
    "ai.verifiedStatus": "Verified: {model}",
    "ai.unverifiedStatus": "Unverified: {model} (click Test Connection)",
    "ai.risk.low": "AI Low Risk",
    "ai.risk.medium": "AI Medium Risk",
    "ai.risk.high": "AI High Risk",
    "ai.risk.critical": "AI Critical Risk",
    "ai.doubleConfirmTag": "Double Confirm",
    "overview.taskProgress": "Current Task Progress",
    "overview.taskClear": "Clear",
    "overview.taskCleared": "Task progress cleared",
    "overview.taskClearFailed": "Could not clear task progress",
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
    "plugins.skillsTitle": "Collaboration Skills",
    "plugins.skillsSub": "Inspect, copy, or edit local SKILL.md collaboration & dispatch rules",
    "plugins.skillsCount": "{n} local skills",
    "plugins.skillsEmpty": "No local SKILL.md files found.",
    "plugins.skillsOpenDir": "Open Folder",
    "plugins.skillsCopy": "Copy Full Text",
    "plugins.skillsCopied": "Copied {name} SKILL.md to clipboard",
    "plugins.skillsSave": "Save Changes",
    "plugins.skillsSaved": "Saved {name}",
    "plugins.skillsSaveFailed": "Failed to save skill",
    "plugins.skillsReset": "Reset",
    "plugins.skillsEditHint": "Saves directly to local SKILL.md",
    "plugins.loadedCount": "{n} loaded",
    "plugins.builtinEmpty": "Service offline or no built-in plugins loaded. Start the service to view capabilities.",
    "plugins.loaded": "Loaded",
    "plugins.permKey": "Permission key: ",
    "plugins.permHint": " (configure in Projects & Perms)",
    "plugins.hubCardTitle": PLUGIN_LABELS.hubName.en,
    "plugins.hubPausedMsg": `${PLUGIN_LABELS.hubName.en} is off. External services will resume when you turn it on.`,
    "plugins.hubCardSub": "Aggregate local stdio MCP servers and toggle each server independently",
    "plugins.presetsBtn": "Presets",
    "plugins.presetsTitle": "Quick-Add Popular MCP Presets",
    "plugins.presetsSub": `Click to add to ${PLUGIN_LABELS.hubName.en} (auto-bridged to active Gemini connections)`,
    "plugins.added": "Added",
    "plugins.inList": "Configured",
    "plugins.quickAdd": "+ Quick Add",
    "plugins.discoverTitle": "Discovered Local MCP Configs",
    "plugins.serversTitle": "Aggregated Local MCP Servers",
    "plugins.hubSummary": "{enabled} enabled · {tools} tools",
    "plugins.hubLoading": "Loading plugin status…",
    "plugins.hubLoadFailed": "Could not load plugin status. Select Refresh Status to try again.",
    "plugins.serversEmpty": "No local stdio MCP servers configured yet. Click 'Scan Local MCP' or add a preset above.",
    "plugins.enabled": "Enabled",
    "plugins.disabled": "Disabled",
    "plugins.openGeminiWeb": "Open Gemini Web",
    "plugins.openGeminiWebTip": "Launch or focus the Gemini Web browser window",
    "plugins.openingGeminiWeb": "Opening Gemini Web...",
    "plugins.openGeminiWebOk": "Gemini Web opened",
    "plugins.openGeminiWebFailed": "Failed to open Gemini Web",
    "plugins.openGeminiWebNeedEnable": "Enable the gemini_web plugin first",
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

function t(key, vars = {}, fallback = key) {
  const dict = I18N[state.lang] || I18N["zh-CN"];
  const str = dict[key] || I18N["zh-CN"][key] || fallback;
  return str.replace(/\{(\w+)\}/g, (placeholder, name) =>
    Object.hasOwn(vars, name) ? String(vars[name] ?? "") : placeholder
  );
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
  document.querySelectorAll("[data-i18n-title]").forEach((el) => {
    el.title = t(el.dataset.i18nTitle);
  });
  document.querySelectorAll("[data-i18n-aria-label]").forEach((el) => {
    el.setAttribute("aria-label", t(el.dataset.i18nAriaLabel));
  });
  document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
    const key = el.getAttribute("data-i18n-placeholder");
    if (key) el.setAttribute("placeholder", t(key));
  });
  document.querySelectorAll("[data-lang-chip]").forEach((chip) => {
    chip.classList.toggle("active", chip.dataset.langChip === state.lang);
  });
  renderRail();
  renderHudButton();
  renderOverview();
  renderApprovals();
  renderNotifyButton();
  renderAiConfigStatus();
  renderProjects();
  renderHub();
  renderCheckpoints();
  renderActivity();
  renderCliCheck();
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
  cliCheck: null,
  cliChecking: false,
  cliExpanded: false,
  aiConfig: null,
  aiConfigLoaded: false,
  aiConfigDirty: false,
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
  state, dispatch, dispatchBackground, t, toast, esc, chevronSvg: GB_CHEVRON_SVG,
  getViewSignal: () => _viewController.signal,
});
const hub = createHubPanel({
  state, dispatch, dispatchBackground, t, toast, esc, chevronSvg: GB_CHEVRON_SVG,
  renderMultiEngineCard: engines.renderMultiEngineCard,
  populateMultiEngineModelSelects: engines.populateMultiEngineModelSelects,
  openAiConfig: openAiConfigCard,
});
const { refreshHub, renderBuiltinPlugins, renderHub } = hub;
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

function afterViewPaint() {
  return new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
}

async function dispatchBackground(op, extra = {}, { signal, onSnapshot, timeoutMs = 30000 } = {}) {
  const cancelled = { ok: false, cancelled: true };
  if (signal?.aborted) return cancelled;
  let stopped = false;
  let timeout;
  let abort;
  let snapshot;
  const stop = new Promise((resolve) => {
    abort = () => resolve(cancelled);
    signal?.addEventListener("abort", abort, { once: true });
    timeout = setTimeout(() => resolve(
      snapshot == null ? { ok: false, timedOut: true } : { ok: true, data: snapshot, timedOut: true }
    ), timeoutMs);
  });
  const poll = async () => {
    let background = "refresh";
    while (!stopped && !signal?.aborted) {
      const res = await dispatch(op, { ...extra, background });
      if (stopped || signal?.aborted) return cancelled;
      if (!res.ok || !res.data || !Object.hasOwn(res.data, "snapshot")) return res;
      if (res.data.snapshot != null) {
        snapshot = res.data.snapshot;
        onSnapshot?.(snapshot, res.data.version);
      }
      if (!res.data.pending) return { ok: true, data: snapshot };
      background = "poll";
      await new Promise((resolve) => setTimeout(resolve, 250));
    }
    return cancelled;
  };
  try {
    return await Promise.race([stop, poll()]);
  } catch (error) {
    return { ok: false, error: { message: error?.message } };
  } finally {
    stopped = true;
    clearTimeout(timeout);
    signal?.removeEventListener("abort", abort);
  }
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

let _viewSwitchSeq = 0;
let _viewController = new AbortController();

function loadPluginView() {
  hub.loadBuiltinPlugins();
  refreshHub();
  loadLocalSkills();
  if (!state.aiConfigLoaded) loadAiConfig();
  if (!state.meConfig) engines.loadMultiEngineConfig();
  if (state.meExpanded && !state.meModels) engines.loadMultiEngineModels();
}

async function loadLocalSkills() {
  const bridge = api();
  if (!bridge || !bridge.list_local_skills) return;
  try {
    const res = await bridge.list_local_skills();
    if (res && res.ok) {
      state.localSkills = Array.isArray(res.skills) ? res.skills : [];
      renderLocalSkills();
    }
  } catch (err) {
    console.warn("loadLocalSkills failed", err);
  }
}

function renderLocalSkills() {
  const listEl = document.getElementById("skills-list");
  const countEl = document.getElementById("skills-count");
  if (!listEl) return;
  const skills = Array.isArray(state.localSkills) ? state.localSkills : [];
  if (countEl) countEl.textContent = t("plugins.skillsCount", { n: skills.length });
  if (!skills.length) {
    listEl.innerHTML = `<div class="muted small" style="padding:8px 2px;">${esc(t("plugins.skillsEmpty"))}</div>`;
    return;
  }
  const openIds = new Set(
    Array.from(listEl.querySelectorAll("details.skill-item[open]")).map((el) => el.dataset.skillId)
  );
  listEl.innerHTML = skills
    .map((sk) => {
      const mtimeStr = sk.mtime ? new Date(sk.mtime * 1000).toLocaleString() : "";
      const isOpen = openIds.has(sk.id) ? " open" : "";
      return `
        <details class="skill-item" data-skill-id="${esc(sk.id)}"${isOpen}>
          <summary class="skill-item-summary">
            <div class="skill-item-main">
              <span class="gb-chevron-wrap" style="margin-top:3px;" aria-hidden="true">${GB_CHEVRON_SVG}</span>
              <div class="skill-item-meta">
                <div class="skill-item-title">
                  <span>${esc(sk.name || sk.id)}</span>
                  ${mtimeStr ? `<span class="muted small" style="font-weight:400;">${esc(mtimeStr)}</span>` : ""}
                </div>
                ${sk.description ? `<div class="skill-item-desc">${esc(sk.description)}</div>` : ""}
                <div class="skill-item-path">${esc(sk.path || "")}</div>
              </div>
            </div>
            <div class="row-actions" style="flex-shrink:0;">
              <button type="button" class="btn btn-secondary btn-xs" data-skill-copy="${esc(sk.id)}">${esc(t("plugins.skillsCopy"))}</button>
            </div>
          </summary>
          <div class="skill-item-body">
            <textarea class="skill-editor" data-skill-editor="${esc(sk.id)}" spellcheck="false">${esc(sk.content || "")}</textarea>
            <div class="skill-editor-foot">
              <span class="muted small">${esc(t("plugins.skillsEditHint"))}</span>
              <div class="row-actions">
                <button type="button" class="btn btn-ghost btn-xs" data-skill-reset="${esc(sk.id)}">${esc(t("plugins.skillsReset"))}</button>
                <button type="button" class="btn btn-primary btn-xs" data-skill-save="${esc(sk.id)}">${esc(t("plugins.skillsSave"))}</button>
              </div>
            </div>
          </div>
        </details>`;
    })
    .join("");
}

function renderActiveView(view) {
  if (view === "overview") renderOverview();
  else if (view === "approvals") renderApprovals();
  else if (view === "projects") renderProjects();
  else if (view === "plugins") {
    if (state.hub) renderHub();
    else renderBuiltinPlugins();
    renderLocalSkills();
  }
}

function switchView(view) {
  const seq = ++_viewSwitchSeq;
  if (state.view !== view) {
    _viewController.abort();
    _viewController = new AbortController();
  }
  state.view = view;
  if (view !== "plugins") hub.cancelHubRefresh?.();
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === view);
  });
  document.querySelectorAll(".view").forEach((sec) => {
    sec.classList.toggle("active", sec.id === `view-${view}`);
  });
  afterViewPaint().then(() => {
    if (seq !== _viewSwitchSeq || state.view !== view) return;
    renderActiveView(view);
    if (view === "plugins") {
      loadPluginView();
    } else if (view === "approvals" && !state.aiConfigLoaded) {
      loadAiConfig();
    } else if (view === "checkpoints") {
      refreshCheckpointsAndActivity();
    } else if (view === "settings") {
      loadConsoleSettings();
      if (!state.cliCheck && !state.cliChecking) loadCliCheck(false);
    }
  });
}

function setCliExpanded(expanded) {
  const next = Boolean(expanded);
  state.cliExpanded = next;
  const card = document.getElementById("settings-cli-card");
  const head = document.getElementById("settings-cli-head");
  const btn = document.getElementById("btn-cli-expand");
  const drawer = document.getElementById("settings-cli-drawer");
  if (card) card.classList.toggle("is-expanded", next);
  if (head) head.setAttribute("aria-expanded", String(next));
  if (btn) btn.setAttribute("aria-expanded", String(next));
  if (drawer) drawer.inert = !next;
}

function renderCliCheck() {
  const listEl = document.getElementById("set-cli-list");
  const pillEl = document.getElementById("set-cli-summary");
  const hintEl = document.getElementById("set-cli-restart-hint");
  const btnEl = document.getElementById("btn-cli-recheck");
  if (!listEl) return;

  if (btnEl) {
    btnEl.disabled = state.cliChecking;
    btnEl.textContent = state.cliChecking ? t("settings.cliChecking") : t("settings.cliRecheck");
  }
  const data = state.cliCheck;
  if (!data || !Array.isArray(data.items)) {
    if (pillEl) {
      pillEl.textContent = state.cliChecking ? t("settings.cliChecking") : "-";
      pillEl.className = "pill";
    }
    if (hintEl) hintEl.classList.add("hidden");
    listEl.innerHTML = `<div class="setting-row"><div class="setting-desc">${esc(state.cliChecking ? t("settings.cliChecking") : "")}</div></div>`;
    return;
  }

  const okCount = Number(data.installedCount || 0);
  const totalCount = Number(data.totalCount || data.items.length || 0);
  if (pillEl) {
    pillEl.textContent = t("settings.cliSummary", { ok: okCount, total: totalCount });
    pillEl.className = okCount === totalCount && totalCount > 0 ? "pill ok" : "pill";
  }
  if (hintEl) {
    hintEl.classList.toggle("hidden", !data.restartRecommended);
  }

  listEl.innerHTML = data.items.map((item) => {
    const installed = Boolean(item.installed);
    const needRestart = installed && item.inProcessPath === false;
    const tagText = item.level === "recommended" ? t("settings.cliTagRec") : t("settings.cliTagOpt");
    const desc = t(`settings.cliDesc.${item.id}`, {}, "");
    const statusPill = installed
      ? `<span class="pill ok">${esc(t("settings.cliInstalled"))}</span>`
      : `<span class="pill pill-muted">${esc(t("settings.cliMissing"))}</span>`;
    const restartPill = needRestart
      ? `<span class="pill model-warn">${esc(t("settings.cliNeedRestart"))}</span>`
      : "";
    const metaText = installed
      ? [item.version, item.path].filter(Boolean).join(" · ")
      : (item.installCmd || "");
    const actionHtml = !installed && item.installCmd
      ? `<button type="button" class="btn btn-secondary btn-xs" data-copy-cli-cmd="${esc(item.installCmd)}" data-cli-name="${esc(item.name)}">${esc(t("settings.cliCopyCmd"))}</button>`
      : "";
    return `
      <div class="setting-row">
        <div class="setting-info">
          <div class="cli-row-title">
            <span class="setting-label">${esc(item.name)}</span>
            <span class="pill pill-muted">${esc(tagText)}</span>
            ${statusPill}
            ${restartPill}
          </div>
          ${desc ? `<div class="setting-desc">${esc(desc)}</div>` : ""}
          ${metaText ? `<div class="cli-meta" title="${esc(metaText)}">${esc(metaText)}</div>` : ""}
        </div>
        ${actionHtml ? `<div class="cli-actions">${actionHtml}</div>` : ""}
      </div>`;
  }).join("");
}

async function loadCliCheck(showToast = false) {
  if (state.cliChecking) return;
  state.cliChecking = true;
  renderCliCheck();
  try {
    const res = await dispatchBackground("env.cli_check", {}, { signal: _viewController.signal });
    if (!res.ok || !res.data) {
      if (showToast && !res.cancelled) toast(res.error?.message || t("settings.cliCheckFailed"), true);
      return;
    }
    state.cliCheck = res.data;
    const hasIssue = (Number(res.data.installedCount || 0) < Number(res.data.totalCount || 0)) || Boolean(res.data.restartRecommended);
    if (hasIssue && !state.cliExpanded) setCliExpanded(true);
    if (showToast) {
      toast(t("settings.cliSummary", { ok: res.data.installedCount || 0, total: res.data.totalCount || 0 }));
    }
  } finally {
    state.cliChecking = false;
    renderCliCheck();
  }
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
    const skipTicketEl = document.getElementById("set-skip-session-ticket");
    if (maxEl && document.activeElement !== maxEl) {
      selectMaxItems(maxEl, res.hudMaxItems);
    }
    if (ratioEl && document.activeElement !== ratioEl) {
      ratioEl.value = String(res.hudMaxSplitRatio || "3:1");
    }
    if (skipTicketEl && document.activeElement !== skipTicketEl) {
      skipTicketEl.checked = Boolean(res.skipSessionTicket);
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
    const skipTicketEl = document.getElementById("set-skip-session-ticket");
    if (maxEl && "hudMaxItems" in patch && res.hudMaxItems !== undefined) {
      selectMaxItems(maxEl, res.hudMaxItems);
    }
    if (ratioEl && "hudMaxSplitRatio" in patch && res.hudMaxSplitRatio) ratioEl.value = String(res.hudMaxSplitRatio);
    if (skipTicketEl && "skipSessionTicket" in patch) skipTicketEl.checked = Boolean(res.skipSessionTicket);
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
let _taskRevision = 0;
let _clearingTasks = false;

async function refreshAll() {
  const bridge = api();
  if (!bridge || _refreshInFlight) return;
  _refreshInFlight = true;
  const taskRevision = _taskRevision;
  try {
    const [desk, dashRes, appRes, taskRes, hudSt] = await Promise.all([
      bridge.get_desktop_info(),
      dispatch("dashboard.get"),
      dispatch("approvals.list"),
      _clearingTasks ? Promise.resolve(null) : dispatch("tasks.get", { summaryOnly: true }),
      bridge.hud_state ? bridge.hud_state() : Promise.resolve(null),
    ]);
    state.desktop = desk;
    state.hudState = hudSt;
    if (desk && desk.prefs && typeof desk.prefs.desktopNotify === "boolean") {
      state.desktopNotify = desk.prefs.desktopNotify;
    }
    if (dashRes.ok) state.dashboard = dashRes.data;
    if (appRes.ok) state.approvals = appRes.data.items || [];
    if (taskRes?.ok && taskRevision === _taskRevision) state.tasks = taskRes.data;
    renderRail();
    renderHudButton();
    renderNotifyButton();
    if (state.view === "overview") renderOverview();
    else if (state.view === "approvals") renderApprovals();
    else if (state.view === "projects") renderProjects();
    else if (state.view === "plugins") renderBuiltinPlugins();
    else if (state.view === "checkpoints") await refreshCheckpointsAndActivity();
  } catch (err) {
    console.error("refreshAll failed", err);
  } finally {
    _refreshInFlight = false;
  }
}

async function clearTaskProgress() {
  if (_clearingTasks) return;
  _clearingTasks = true;
  _taskRevision++;
  const previous = state.tasks;
  state.tasks = null;
  renderTaskProgress();
  try {
    const res = await dispatch("tasks.clear", { completedOnly: false });
    if (!res.ok) throw new Error(res.error?.message);
    toast(t("overview.taskCleared"));
  } catch (error) {
    state.tasks = previous;
    if (state.view === "overview") renderTaskProgress();
    toast(error?.message || t("overview.taskClearFailed"), true);
  } finally {
    _clearingTasks = false;
  }
}

function renderHudButton() {
  const dot = document.getElementById("hud-btn-dot");
  const label = document.getElementById("hud-btn-label");
  const btn = document.getElementById("btn-open-hud");
  if (!dot || !label || !btn) return;
  const st = state.hudState || {};
  if (st.open && st.minimized) {
    dot.style.background = "#d97706";
    label.textContent = st.minimizedByTarget
      ? (t("hud.minimizedWithHost"))
      : (t("hud.minimized"));
    btn.title = t("hud.restoreTip");
  } else if (st.open) {
    dot.style.background = "#16a34a";
    label.textContent = t("hud.opened");
    btn.title = t("hud.focusTip");
  } else {
    dot.style.background = "var(--muted)";
    label.textContent = t("overview.openHud");
    btn.title = t("hud.openTip");
  }
}

function openAiConfigCard() {
  switchView("approvals");
  const aiCard = document.getElementById("ai-review-card");
  if (aiCard) {
    aiCard.classList.remove("hidden");
    loadAiConfig();
    aiCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
}

function syncAiModelToHub(cfg) {
  if (!cfg || typeof cfg !== "object") return;
  state.aiConfig = cfg;
  document.getElementById("btn-ai-clear-key")?.classList.toggle("hidden", !cfg.hasApiKey);
  renderAiConfigStatus();
  if (state.view === "plugins") renderBuiltinPlugins();
}

function normalizeDelegatePrecheckTimeout(seconds) {
  return [5, 10, 30].includes(seconds) ? seconds : 10;
}

async function loadAiConfig() {
  const res = await dispatch("review.config.get");
  if (!res.ok || !res.data) return;
  const cfg = res.data.config || res.data;
  state.aiConfigLoaded = true;
  state.aiConfigDirty = false;
  const prov = document.getElementById("ai-provider");
  const url = document.getElementById("ai-base-url");
  const model = document.getElementById("ai-model");
  const key = document.getElementById("ai-api-key");
  const precheck = document.getElementById("ai-delegate-precheck");
  const timeout = document.getElementById("ai-delegate-precheck-timeout");
  if (precheck) precheck.checked = cfg.delegatePrecheck !== false;
  if (timeout) timeout.value = String(normalizeDelegatePrecheckTimeout(cfg.delegatePrecheckTimeoutSec));
  if (prov) prov.value = cfg.provider || "openai";
  if (url) url.value = cfg.baseUrl || "";
  if (model) model.value = cfg.model || "";
  if (key) {
    key.value = "";
    key.placeholder = cfg.hasApiKey ? cfg.apiKeyMasked : "sk-...";
  }
  syncAiModelToHub(cfg);
}

function renderAiConfigStatus() {
  const el = document.getElementById("ai-cfg-status");
  if (!el) return;
  if (state.aiConfigDirty) {
    el.style.color = "var(--warn-text, #b45309)";
    el.textContent = t("ai.dirtyHint");
    return;
  }
  if (!state.aiConfig) return;
  if (state.aiConfig.verified) {
    el.style.color = "var(--ok-text, #1b7f4b)";
    el.textContent = t("ai.verifiedStatus", { model: window.formatModelLabel({ model: state.aiConfig.model }) });
  } else if (state.aiConfig.configured) {
    el.style.color = "var(--warn-text, #b45309)";
    el.textContent = t("ai.unverifiedStatus", { model: window.formatModelLabel({ model: state.aiConfig.model }) });
  } else {
    el.style.color = "var(--muted)";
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

  renderTaskProgress();

  const projects = (dash.projects || []).length;
  const conns = (dash.connections || []).length;
  const plugins = (dash.plugins || []).length;
  document.getElementById("ov-stats").innerHTML = `
    <div class="stat-box"><div class="stat-val">${projects}</div><div class="stat-lbl">${esc(t("overview.statProjects"))}</div></div>
    <div class="stat-box"><div class="stat-val">${conns}</div><div class="stat-lbl">${esc(t("overview.statConns"))}</div></div>
    <div class="stat-box"><div class="stat-val">${plugins}</div><div class="stat-lbl">${esc(t("overview.statPlugins"))}</div></div>
  `;
}

function renderTaskProgress() {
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
        <div class="ov-progress-head">
          <span class="small ov-progress-title" title="${esc(title)}">${esc(title)}</span>
          <div class="ov-progress-actions">
            ${total ? `<span class="pill ok">${completed}/${total} · ${pct}%</span>` : ""}
            <button type="button" class="btn btn-secondary btn-xs" data-task-progress-clear>${esc(t("overview.taskClear"))}</button>
          </div>
        </div>
        ${total ? `<div class="progress-track"><div class="progress-fill" style="width:${pct}%"></div></div>` : ""}
        ${latest ? `<div class="small muted">${latest.phase ? `<strong>[${esc(latest.phase)}]</strong> ` : ""}${esc(latest.message || "")}</div>` : ""}
      `;
    }
  }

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
  document.getElementById("ov-task-progress").addEventListener("click", (event) => {
    if (event.target.closest("[data-task-progress-clear]")) clearTaskProgress();
  });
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
      if (!bridge || !bridge.open_hud) return toast(t("hud.unavailable"), true);
      const res = await bridge.open_hud();
      if (!res.ok) toast(res.error || t("hud.openFailed"), true);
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
      toast(t("settings.languageChanged"));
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

  const skipTicketChk = document.getElementById("set-skip-session-ticket");
  if (skipTicketChk) {
    skipTicketChk.addEventListener("change", () => {
      saveConsoleSettings({ skipSessionTicket: Boolean(skipTicketChk.checked) });
    });
  }

  document.getElementById("btn-cli-recheck")?.addEventListener("click", (e) => {
    e.stopPropagation();
    loadCliCheck(true);
  });

  const cliHead = document.getElementById("settings-cli-head");
  if (cliHead) {
    cliHead.addEventListener("click", (e) => {
      if (e.target.closest("#btn-cli-recheck")) return;
      setCliExpanded(!state.cliExpanded);
    });
    cliHead.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        setCliExpanded(!state.cliExpanded);
      }
    });
  }

  document.body.addEventListener("click", async (e) => {
    const gotoCli = e.target.closest("[data-goto-cli-settings]");
    if (gotoCli) {
      e.preventDefault();
      e.stopPropagation();
      switchView("settings");
      return;
    }
    const copyCliBtn = e.target.closest("[data-copy-cli-cmd]");
    if (copyCliBtn) {
      e.preventDefault();
      const cmd = copyCliBtn.getAttribute("data-copy-cli-cmd") || "";
      const name = copyCliBtn.getAttribute("data-cli-name") || "CLI";
      if (!cmd) return;
      let ok = false;
      try {
        const bridge = api();
        if (bridge && bridge.copy_text) {
          const res = await bridge.copy_text(cmd);
          ok = Boolean(res && res.ok);
        } else if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(cmd);
          ok = true;
        }
      } catch (_err) {
        ok = false;
      }
      toast(ok ? t("settings.cliCmdCopied", { name }) : t("common.copyFailed"), !ok);
    }
  });

  document.getElementById("btn-svc-start").addEventListener("click", async () => {
    const res = await api().start_service(readServiceForm());
    toast(res.ok ? t("service.starting") : res.error || t("service.startFailed"), !res.ok);
    await refreshAll();
  });

  document.getElementById("btn-svc-stop").addEventListener("click", async () => {
    const res = await api().stop_service();
    toast(res.ok ? t("service.stopped") : res.error || t("service.stopFailed"), !res.ok);
    await refreshAll();
  });

  const restartFn = async () => {
    const res = await api().restart_service(readServiceForm());
    toast(res.ok ? t("service.restarting") : res.error || t("service.restartFailed"), !res.ok);
    await refreshAll();
  };
  document.getElementById("btn-svc-restart").addEventListener("click", restartFn);
  document.getElementById("btn-save-restart").addEventListener("click", restartFn);

  document.getElementById("btn-copy-mcp").addEventListener("click", async () => {
    const url = document.getElementById("ov-mcp-url").textContent.trim();
    if (!url || !url.startsWith("http")) return;
    const res = await api().copy_text(url);
    toast(res.ok ? t("service.endpointCopied") : t("common.copyFailed"), !res.ok);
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
        const msg = res.error?.message || t("diag.failed");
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
      const latencyText = epCheck && typeof epCheck.latencyMs === "number" ? t("diag.handshake", { ms: epCheck.latencyMs }) : "";

      if (errItem) {
        card.classList.add("err");
        summary.style.color = "var(--danger, #c62828)";
        summary.textContent = t("diag.errorSummary", { ok: okCount, total: checks.length, label: errItem.label, time: ts });
      } else if (warnItem) {
        card.classList.add("warn");
        summary.style.color = "#b26a00";
        summary.textContent = t("diag.warnSummary", { ok: okCount, total: checks.length, detail: latencyText || t("diag.warning", { label: warnItem.label }), time: ts });
      } else {
        card.classList.add("ok");
        summary.style.color = "var(--ok, #1b7f4b)";
        summary.textContent = t("diag.okSummary", { ok: okCount, total: checks.length, latency: latencyText ? ` · ${latencyText}` : "", time: ts });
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
        errItem ? t("diag.expandedError", { label: errItem.label }) : (latencyText ? t("diag.publicOk", { latency: latencyText }) : t("diag.completed")),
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
    toast(res.message || (res.ok ? t("service.linkReset") : t("service.resetFailed")), !res.ok);
    await refreshAll();
  });

  document.getElementById("chk-secret-url").addEventListener("change", async (e) => {
    const nextAuth = e.target.checked ? "secret-url" : "oauth";
    document.getElementById("cfg-auth").value = nextAuth;
    const desk = state.desktop || {};
    const running = desk.lifecycle === "running" || desk.lifecycle === "starting";
    if (running && desk.canControlService) {
      const res = await api().restart_service(readServiceForm());
      toast(res.ok ? t("service.authChanged", { method: nextAuth === "secret-url" ? t("service.secretAuth") : "OAuth 2.1" }) : res.error || t("common.toggleFailed"), !res.ok);
      await refreshAll();
    }
  });

  document.getElementById("btn-approve-link").addEventListener("click", async () => {
    const input = document.getElementById("input-pairing-code");
    const res = await api().approve_link(input.value);
    toast(res.message || res.error || (res.ok ? t("service.paired") : t("service.pairFailed")), !res.ok);
    if (res.ok) input.value = "";
    await refreshAll();
  });

  document.getElementById("btn-open-skill").addEventListener("click", async () => {
    const res = await api().open_skill_folder();
    if (!res.ok) toast(res.error || t("common.openFailed"), true);
  });

  const btnSkillsOpenDir = document.getElementById("btn-skills-open-dir");
  if (btnSkillsOpenDir) {
    btnSkillsOpenDir.addEventListener("click", async () => {
      const res = await api().open_skill_folder();
      if (!res.ok) toast(res.error || t("common.openFailed"), true);
    });
  }
  const btnSkillsRefresh = document.getElementById("btn-skills-refresh");
  if (btnSkillsRefresh) {
    btnSkillsRefresh.addEventListener("click", () => loadLocalSkills());
  }
  const skillsListEl = document.getElementById("skills-list");
  if (skillsListEl) {
    skillsListEl.addEventListener("click", async (e) => {
      const copyBtn = e.target.closest("[data-skill-copy]");
      if (copyBtn) {
        e.preventDefault();
        e.stopPropagation();
        const sid = copyBtn.dataset.skillCopy;
        const sk = (state.localSkills || []).find((x) => x.id === sid);
        const editor = skillsListEl.querySelector(`[data-skill-editor="${CSS.escape(sid)}"]`);
        const text = editor ? editor.value : (sk?.content || "");
        if (!text) return;
        try {
          if (navigator.clipboard && navigator.clipboard.writeText) {
            await navigator.clipboard.writeText(text);
          } else if (api()?.copy_text) {
            await api().copy_text(text);
          }
          toast(t("plugins.skillsCopied", { name: sk?.name || sid }));
        } catch {
          toast(t("common.copyFailed"), true);
        }
        return;
      }
      const resetBtn = e.target.closest("[data-skill-reset]");
      if (resetBtn) {
        const sid = resetBtn.dataset.skillReset;
        const sk = (state.localSkills || []).find((x) => x.id === sid);
        const editor = skillsListEl.querySelector(`[data-skill-editor="${CSS.escape(sid)}"]`);
        if (editor && sk) editor.value = sk.content || "";
        return;
      }
      const saveBtn = e.target.closest("[data-skill-save]");
      if (saveBtn) {
        const sid = saveBtn.dataset.skillSave;
        const editor = skillsListEl.querySelector(`[data-skill-editor="${CSS.escape(sid)}"]`);
        if (!editor) return;
        saveBtn.disabled = true;
        try {
          const res = await api().save_local_skill(sid, editor.value);
          if (!res || !res.ok) {
            toast(res?.error || t("plugins.skillsSaveFailed"), true);
            return;
          }
          const sk = (state.localSkills || []).find((x) => x.id === sid);
          if (sk) {
            sk.content = editor.value;
            sk.name = res.name || sk.name;
            sk.description = res.description ?? sk.description;
            sk.mtime = res.mtime || sk.mtime;
          }
          renderLocalSkills();
          toast(t("plugins.skillsSaved", { name: res.name || sid }));
        } finally {
          saveBtn.disabled = false;
        }
      }
    });
  }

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
      toast(state.desktopNotify ? (t("approvals.notifyOn")) : (t("approvals.notifyOff")));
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
    delegatePrecheck: document.getElementById("ai-delegate-precheck")?.checked ?? true,
    delegatePrecheckTimeoutSec: normalizeDelegatePrecheckTimeout(
      Number(document.getElementById("ai-delegate-precheck-timeout")?.value)
    ),
  });

  const checkAiFormDirty = () => {
    const form = readAiForm();
    const saved = state.aiConfig || {};
    const dirty = Boolean(
      form.apiKey
      || form.provider !== (saved.provider || "openai")
      || form.baseUrl !== (saved.baseUrl || "")
      || form.model !== (saved.model || "")
    );
    if (state.aiConfigDirty !== dirty) {
      state.aiConfigDirty = dirty;
      renderAiConfigStatus();
      renderBuiltinPlugins();
    }
  };

  for (const fieldId of ["ai-provider", "ai-base-url", "ai-model", "ai-api-key"]) {
    const fieldEl = document.getElementById(fieldId);
    fieldEl?.addEventListener("input", checkAiFormDirty);
    fieldEl?.addEventListener("change", checkAiFormDirty);
  }

  engines.bindEvents();

  document.getElementById("btn-ai-save")?.addEventListener("click", async () => {
    const res = await dispatch("review.config.save", { config: readAiForm() });
    if (!res.ok) return toast(res.error?.message || t("ai.saveFailed"), true);
    const cfg = res.data?.config || res.data;
    state.aiConfigDirty = false;
    const keyEl = document.getElementById("ai-api-key");
    if (keyEl) {
      keyEl.value = "";
      keyEl.placeholder = cfg.hasApiKey ? cfg.apiKeyMasked : "sk-...";
    }
    syncAiModelToHub(cfg);
    toast(t("ai.saved"));
  });

  document.getElementById("btn-ai-clear-key")?.addEventListener("click", async () => {
    const res = await dispatch("review.config.save", {
      config: { ...readAiForm(), apiKey: "", clearApiKey: true },
    });
    if (!res.ok) return toast(res.error?.message || t("ai.saveFailed"), true);
    const cfg = res.data?.config || res.data;
    state.aiConfigDirty = false;
    const keyEl = document.getElementById("ai-api-key");
    if (keyEl) {
      keyEl.value = "";
      keyEl.placeholder = cfg.hasApiKey ? cfg.apiKeyMasked : "sk-...";
    }
    syncAiModelToHub(cfg);
    toast(t("ai.keyCleared"));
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
      if (data?.config) {
        const cfg = {
          ...data.config,
          verified: typeof data.config.verified === "boolean" ? data.config.verified : Boolean(data.verified ?? data.ok),
          verifiedAt: data.config.verifiedAt || data.verifiedAt || "",
        };
        if (data.ok || cfg.verified) {
          state.aiConfigDirty = false;
          const keyEl = document.getElementById("ai-api-key");
          if (keyEl) {
            keyEl.value = "";
            keyEl.placeholder = cfg.hasApiKey ? cfg.apiKeyMasked : "sk-...";
          }
        }
        syncAiModelToHub(cfg);
      } else if (data && data.ok) {
        state.aiConfigDirty = false;
        syncAiModelToHub({
          ...(state.aiConfig || {}),
          ...readAiForm(),
          verified: Boolean(data.verified ?? true),
          verifiedAt: data.verifiedAt || "",
        });
      }
      if (data && data.ok) {
        toast(data.message || (t("ai.connected")));
      } else {
        toast((data && data.message) || res.error?.message || (t("common.connectionFailed")), true);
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
      toast(res.ok ? t("commands.stopSent") : res.error?.message || t("service.stopFailed"), !res.ok);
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
      toast(res.ok ? t("approvals.handled") : res.error?.message || t("approvals.failed"), !res.ok);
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
      if (!res.ok) return toast(res.error?.message || t("checkpoints.diffFailed"), true);
      document.getElementById("cp-diff-title").textContent = t("checkpoints.diffTitle", { id: res.data.id });
      document.getElementById("cp-diff-body").textContent = res.data.diff || t("checkpoints.noDiff");
      document.getElementById("cp-diff-card").classList.remove("hidden");
      return;
    }

    const cpRes = e.target.closest("[data-cp-restore]");
    if (cpRes) {
      const res = await dispatch("checkpoints.restore", { id: cpRes.dataset.cpRestore });
      if (!res.ok) return toast(res.error?.message || t("checkpoints.restoreFailed"), true);
      if (res.data && res.data.conflict) {
        return toast(res.data.message || t("checkpoints.restoreConflict"), true);
      }
      const cnt = (res.data.restored || []).length;
      toast(t(res.data.undo_checkpoint_id ? "checkpoints.restoredWithUndo" : "checkpoints.restored", { n: cnt }));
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
    if (state.view === "plugins") loadPluginView();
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
