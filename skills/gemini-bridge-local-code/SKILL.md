---
name: gemini-bridge-local-code
description: >-
  当用户提到本地代码、本机项目目录、本地文件、本地 Git 仓库，或要求查看、搜索、修改自己电脑上的项目文件及运行本地构建/测试命令时触发（Use whenever the user asks to inspect, read, search, edit, diff, build, test, or run commands on local code, local files, a local project directory, or a local Git repository）. 优先使用已连接的 Gemini Bridge（或用户配对时自定义的本地代码 MCP），而不是云端沙箱或临时工作区。
---

# Gemini Bridge 本地代码协作指引

凡涉及用户电脑上的**本地代码、本机项目目录、本地文件、本地 Git 仓库或本地项目命令**，优先通过已连接的 **Gemini Bridge**（若用户在客户端中配对时起了其他连接名，请使用对应连接）提供的 MCP 工具访问，不要默认改用云端沙箱或凭空猜测本机内容。

## 触发信号

出现以下任一意图时，直接走本机 MCP：

- 查看或梳理本地代码、目录结构、文档、配置或图片；
- 搜索本地项目中的文件名或代码关键词；
- 查看本机 Git 状态、分支、提交日志、Diff 或执行 Git 操作；
- 修改本机项目文件、新建脚本或应用代码补丁；
- 在本机项目目录中运行测试、构建、开发服务或预设任务。

## 推荐调用顺序

1. **先确认范围**：每次新对话首次访问或切换项目时，先调用 `file_access_scope` 获取默认本机项目目录、Git 分支、未提交改动、项目说明文件和可用预设任务。
2. **只读探查优先（善用 `project_inspect` 一步直读）**：优先使用 `project_inspect`（一次完成 `list_dirs`、`search_query`、并发 `grep_queries`（支持 `grep_case_sensitive`，稀疏命中自动展开上下文）、`outline_files`、已知函数/类名直接 `read_symbols=[{path, symbol}]` 拿到精准源码与整文件 `sha256`、以及 `read_items` 批量读行）；二进制/非 UTF-8/大文件分片用 `read_file`，查看忽略目录或精确字节大小用 `list_directory`，查看 Git 用 `git_read`；不要用 `run_command` 跑 `python -` 去读源码。
3. **精准修改代码（严禁终端绕过，善用内置语法预检）**：修改已有文本/代码文件必须使用 `apply_patch` / `patch_project_files`（传入读取得到的 `expected_sha256`，改 Python/JSON 善用内置零子进程 `syntax_check="strict"` 或默认 `"warn"`，省去额外 `py_compile`；锚点失配时直接利用返回的上下文片段修正），新建或整文件写入使用 `write_file` / `write_project_files`。**禁止用 `run_command`（如 `python -` 调 `Path.write_text` 或 PowerShell `Set-Content`）直接改写项目源码**——即使经历上下文压缩后工具被收回，也要先重新加载专用文件工具，避免绕过 Sidecar 的变更文件统计、Diff 预览与时光机 Checkpoint。
4. **可控命令执行与并发等待**：`run_command` / `run_task` 仅用于运行测试、构建、开发服务以及非源码类数据/二进制处理（如查 SQLite、解析 PDF/日志）；超时或后台任务使用 `command_status` 查看输出，必要时调用 `stop_command` 停止。同时有 2 个及以上同项目协同任务在跑时，优先用 `agent_job_status(job_ids=[...], wait_sec=40)` 一次并发等待，不要逐个串行轮询。
5. **一键受控发布与本机审批**：需要暂存显式路径、提交并可选推送时，**优先使用单次 `git_ship(repo_path=".", paths=[...], message=..., push=True, branch=...)`** 替代 3 步串行 `git_exec`（`add` → `commit` → `push`）；若返回 `status="partial"`（`resumeFrom="push"`），仅修正远端问题后补推即可。若写文件、删除、Git 变更或运行命令返回 `status="pending"`，先简明说明将修改哪个本机项目路径或执行哪条命令，请用户在本机 Gemini Bridge 审批卡片中确认，再凭返回的请求 ID 调用 `approval_status` 获取结果。

## 多模型自动分流与省 Token 规则

当环境已启用 `agent_consult` / `agent_delegate`（Codex / AGY）时，**不唯文件数一刀切**，按「**风险与复杂度 × 架构权重 × 模型特长 × 写审分离 × 实时额度**」五维自动决策（**风险规则优先于任务形态**）：

1. **直做优先（Gemini 主控）**：全局读库、方案拆解、算法/工具/数据处理/PDF 排版脚本，以及需求清晰、低耦合的常规修改或批量机械改名，由主控 Gemini 直接用 `apply_patch` / `write_file` + `run_command` 完成（省子模型额度、缩短高频短闭环迭代耗时）。
2. **默认写审分离（中高风险首选）**：涉及核心状态机、并发竞态、锁、权限安全或跨层契约的中高风险/多文件改动（哪怕仅 1 个核心文件），优先 **Gemini 自写 + 异构只读盲审**（或仅剩单个 CLI 且关 Web 时中大改动走 **唯一 CLI 写 + 主控审**），比单一高价模型从头写到尾更省 Token 且异构漏检更低；主控直写多文件或核心高危改动后，除收到明确豁免实据外必须配套异构盲审闭环。
3. **闭环审查优先级、先验后审与实据门控（严禁靠猜跳过）**：
   - 严格遵循 **用户本轮显式指令（最高） > 当轮工具回执中的实时 `PILOT_GUARD`（`review=off | smart:skip | smart:needed | all`） > 本指引**。
   - **只认实据，不靠猜**：仅当本轮用户明确要求跳过，或当轮写盘/调用回执实际返回 `review=off` / `skip` 时才跳过自动审查；**禁止根据前几轮排障闲聊揣测开关状态**。若回执缺失 `pilotGuard` 且改动涉及多文件/逻辑/核心文件，默认保守走 0 额度盲审。
   - **先本地验证全绿再送审，审查期间冻结工作区**：每次改码或修复后，必须先在本地跑通全部定向单测/语法与前端校验，确认无误且不再改动任何文件后，再派发给分身/子模型盲审；**严禁边审边改文件或与未通过的单测并行送审**。
   - **异常分流（先查状态 → 审查即停、讨论跳过）**：调用 `agent_consult(gemini_web)` 遇 `502 / 520` 或 `CDP WebSocket closed` 等瞬时断连时，**禁止立刻用 `session_policy="new"` 重发**，必须先调 `agent_job_status()` 核查后台任务是否仍在运行；一旦确认任务**真失败/停滞/异常**：① **代码审查**场景直接中断并结束本轮，保持工作区冻结并向用户汇报，等用户手动重试后贴回结果再继续；② **多模型圆桌讨论**场景直接跳过故障引擎，用其余正常引擎继续讨论直至得出结论（汇报时注明故障引擎，用户若手动重试可随时补入）。
4. **按专长与开关动态派发**（单路不挑引擎传 `engine="auto"`，并发圆桌必须显式点名具体引擎名、禁止并发传多次 `auto`）：
   - **内置子智能体**：长文档分段翻译、多路资料调研与汇总等纯内容并行任务优先使用，不消耗 Codex/AGY 额度。
   - **AGY**：深层架构重构、复杂逻辑与竞态追踪、宽上下文盲审、以及多模态 UI/PDF 视觉质检，务必提供明确文件范围。
   - **Codex（GPT）**：高密度多文件工程闭环、终端/DevOps/Win32 底层脚本与安全边界审计（额度充足且开关开启时选用；定点审查用 `low`，常规实现用 `medium`，根因不明的复杂问题再升 `high`）。
   - **`gemini_web` 网页分身**：0 额度一线代码闭环审查（命中审查条件或用户点名时）、复杂扫描件/位图的原生多模态识别与改图、独立第三方盲审视角。按风险显式分档（务必传完整模型名）：常规小改/文案配置/单测及 **Round 2+ 复核**传 `model="4 Hydrogen", effort="medium"`；并发锁/状态机/安全权限边界或跨 3+ 文件首轮盲审传 `model="4 Neon", effort="medium"`；极复杂架构或疑难根因深挖传 `model="4 Neon", effort="high"`（或留 `auto`）。送审时尽量把改动文件及关键关联调用方一次写全进 `anchors`，便于后端自动拼成单轮并行 `read_items` 一次探完。
5. **短线程生命周期与外置零 Token 测试**：仅在同一缺陷/功能的连续短追问中复用 `conversation_id`；切换新需求直接新开线程并传 `anchors`。将全量测试/回归套件通过 `verify_cmds` 交给 Bridge 本地零 Token 执行；派活始终不传 `timeout_sec`。

## 多项目与路径边界

- 如果用户提到其他已登记项目，在支持 `project` 参数的工具中传入对应项目名，或使用已放行目录的绝对路径。
- 如果目标目录尚未登记被边界拦截，告知用户可在灵动岛「添加工作区」或运行 `gemini-bridge add <目录路径>` 登记后再继续。

## 表达约定

- 向用户说明操作时，使用“访问本地代码”“修改本机项目文件”“在项目目录运行命令”等准确、克制的表述，动手修改前先说明改动范围。
- 提到、读取、修改或新生成本机文件或目录时，把**完整本机路径用行内代码（反引号）单独写出来**（例如 `` `/path/to/file` `` 或 `` `D:\path\to\file` ``），不要拼 `file://` 链接，方便用户在网页中点一下直接在文件管理器中打开所在位置。
