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
2. **只读探查优先**：优先使用 `project_inspect`、`search_files`、`list_directory`、`read_lines`、`read_project_files`、`read_file` 或 `git_read` 读取真实内容并定位行号锚点，不要用 `run_command` 跑 `python -` 去读源码。
3. **精准修改代码（严禁终端绕过）**：修改已有文本/代码文件必须使用 `apply_patch` / `patch_project_files`（传入读取得到的 `expected_sha256`），新建或整文件写入使用 `write_file` / `write_project_files`。**禁止用 `run_command`（如 `python -` 调 `Path.write_text` 或 PowerShell `Set-Content`）直接改写项目源码**——即使经历上下文压缩后工具被收回，也要先重新加载专用文件工具，避免绕过 Sidecar 的变更文件统计、Diff 预览与时光机 Checkpoint。
4. **可控命令执行**：`run_command` / `run_task` 仅用于运行测试、构建、开发服务以及非源码类数据/二进制处理（如查 SQLite、解析 PDF/日志）；超时或后台任务使用 `command_status` 查看输出，必要时调用 `stop_command` 停止。
5. **清晰配合本机审批**：若写文件、删除、Git 变更或运行命令返回 `status="pending"`，先简明说明将修改哪个本机项目路径或执行哪条命令，请用户在本机 Gemini Bridge 审批卡片中确认，再凭返回的请求 ID 调用 `approval_status` 获取结果。

## 多模型自动分流与省 Token 规则

当环境已启用 `agent_consult` / `agent_delegate`（Codex / AGY）时，按以下原则自动决策，避免“杀鸡用牛刀”和长线程 Token 浪费：

1. **简单改动与一次性脚本优先直做**：已知 `≤2` 个文件的局部修改、`≤30` 行定点补丁，以及**单文件一次性工具/数据处理/PDF 排版重建脚本**（如 `PyMuPDF + fontTools` 坐标微调这类依赖高频短闭环迭代的脚本），直接由主对话 Gemini 用 `apply_patch` / `write_file` + `run_command` 完成，不启动 Codex，节省 5h 额度并缩短迭代耗时。
2. **并行拆分与多模态视觉优先按专长分流**：
   - **内置子智能体**：长文档分段翻译（如多页 PDF 文本并行翻译）、多路资料调研与汇总等纯内容并行任务优先使用，免浏览器、速度快、不消耗 Codex/AGY 额度。
   - **AGY**：擅长多模态视觉质检（如 PDF 逐页并排对比验收）、全仓盲审、宽上下文分析与跨层多文件重构，务必提供明确文件范围。
   - **Codex（GPT）**：留给真正的多文件工程开发、核心安全/权限/状态机/异步竞态/Win32 底层边界修复、以及严格最小 diff 审查与闭环回归测试。强度按需选用：定点审查用 `low`，常规实现用 `medium`，根因不明的复杂问题再升 `high`。
   - **`gemini_web` 网页分身**：用于复杂扫描件/位图的原生多模态识别与改图、独立第三方盲审视角、或需显式指定网页端 `Neon 中/高` 思考档位的场景。
3. **短线程生命周期（避免跨需求续旧线程）**：仅在**同一缺陷或同一功能的连续短追问**中复用 `conversation_id`；切换新需求时直接**新开线程**，只传入 `target_files` / `anchors` 与已确认结论，不把无关历史滚进 200k+ 上下文。
4. **测试验证外置零 Token**：将全量测试、构建或回归套件通过 `verify_cmds` 交给 Bridge 本地零 Token 执行；提示 Codex 内部仅在必要时运行单文件/单用例快测，避免把大段测试日志灌入模型上下文。

## 多项目与路径边界

- 如果用户提到其他已登记项目，在支持 `project` 参数的工具中传入对应项目名，或使用已放行目录的绝对路径。
- 如果目标目录尚未登记被边界拦截，告知用户可在灵动岛「添加工作区」或运行 `gemini-bridge add <目录路径>` 登记后再继续。

## 表达约定

- 向用户说明操作时，使用“访问本地代码”“修改本机项目文件”“在项目目录运行命令”等准确、克制的表述，动手修改前先说明改动范围。
- 提到、读取、修改或新生成本机文件或目录时，把**完整本机路径用行内代码（反引号）单独写出来**（例如 `` `/path/to/file` `` 或 `` `D:\path\to\file` ``），不要拼 `file://` 链接，方便用户在网页中点一下直接在文件管理器中打开所在位置。
