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

## 多模型动态分派与 SSOT 协作规则

项目级规范、测试命令与架构红线以仓库根目录 `GEMINI.md`（及 `UPSTREAM_SYNC.md`）为准；闭环代码审核完整流程以技能 `gemini-web-code-review` 为准；工具参数以当前 MCP Schema 为准，不在此重复抄录。

1. **难度优先于额度（读写共用 3 级标准）**：先评估任务难度与独立性，再参考实时额度：
   - **低难度**（单点无跨文件契约改/查）：由主控 Gemini 直做/直查。
   - **证据前置红线**：主控做只读诊断或删改/优化评估须先实读实现 + Schema/调用方 + 关联测试再给结论，未读全须明说“未核查”、禁止凭直觉拍板。
   - **中难度**（跨文件隐性契约/无损评审/多调用链/删减既有约束）与 **高难度**（并发/锁/状态机/安全边界/跨层重构或高密度多文件工程）：改码按专长动态派发子引擎；只读先列假设并直派或建议派子引擎反方核查（中难度优先 AGY `low`/`medium` 或 0 额度 `gemini_web` `medium`，高难度优先 Codex `low`/`medium` 或 AGY `medium`，中高难度只读均慎用 `high`、不靠单视角硬扛；单路不挑引擎传 `engine="auto"`，圆桌并发显式指定具体引擎名）：
     - **AGY**：全仓体检、深层架构/竞态追踪、宽上下文盲审与多模态视觉质检。
     - **Codex（GPT）**：高密度多文件工程闭环、终端/Win32/DevOps 脚本、安全边界与精细单测。
     - **`gemini_web`**：0 额度一线代码闭环盲审、反方只读核查与多模态识别。
     - **`copilot_web`**：显式点名的只读全仓盲审/圆桌咨询（默认深度思考）。
2. **闭环代码审核**：执行前先加载 `gemini-web-code-review`，严格遵循 **本轮用户显式指令 > 当轮 `reviewPolicy`/`PILOT_GUARD` > 技能默认**、先测全绿再冻结、两步复合全仓反查、谁提问题谁同引擎签收（`无 P0/P1/P2，通过`）。
3. **短线程与外置零 Token 测试**：仅在同一缺陷/功能的短追问中复用 `conversation_id`；切换新需求直接新开线程并传精确 `anchors`，将单测/静态检查交给 `verify_cmds` 本地零 Token 执行。

## 多项目与路径边界

- 如果用户提到其他已登记项目，在支持 `project` 参数的工具中传入对应项目名，或使用已放行目录的绝对路径。
- 如果目标目录尚未登记被边界拦截，告知用户可在灵动岛「添加工作区」或运行 `gemini-bridge add <目录路径>` 登记后再继续。

## 表达约定

- 向用户说明操作时，使用“访问本地代码”“修改本机项目文件”“在项目目录运行命令”等准确、克制的表述，动手修改前先说明改动范围。
- 提到、读取、修改或新生成本机文件或目录时，把**完整本机路径用行内代码（反引号）单独写出来**（例如 `` `/path/to/file` `` 或 `` `D:\path\to\file` ``），不要拼 `file://` 链接，方便用户在网页中点一下直接在文件管理器中打开所在位置。
