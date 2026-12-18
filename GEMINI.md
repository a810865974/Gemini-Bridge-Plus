# Gemini-Bridge-Plus 协作约定

- **提速工具二选一优先规则（零上下文压缩）**：
  - **Git 提交推送**：显式路径暂存/提交/推送一律优先单次 `git_ship(repo_path=".", paths=[...], message=..., push=True, branch="main")`，替代 3 步串行 `git_exec`（`add` → `commit` → `push`）；若返回 `status="partial"`（`resumeFrom="push"`）则仅补推。
  - **多任务等待**：2 个及以上同项目协同任务在跑时，用 `agent_job_status(job_ids=[...], wait_sec=40)` 一次并发等待，不逐个串行轮询。
  - **精准读改**：已知函数/类名优先 `project_inspect(read_symbols=[{path, symbol}])` 直取源码与整文件 `sha256`；改 Python/JSON 善用 `apply_patch` / `patch_project_files` 内置内存 `syntax_check`（省去 `py_compile`）及锚点失配返回的有界上下文。
- **分批修改**：Chat 模式下使用 `patch_project_files` 时，单次建议修改 1–3 个关联文件，跨模块改动分批提交，避免单步耗时过长或单处校验失败导致整批重来。
- **定向测试**：运行后端单测时优先直接调用虚拟环境 Python（`%LOCALAPPDATA%\GeminiBridge\install\venv\Scripts\python.exe` 或仓库内 `.venv\Scripts\python.exe`），不要反复试探 Python 路径触发多次命令确认；示例：
  - `python -m unittest discover -s backend/tests -p "test_*.py"`
  - 定向用例：`python -m unittest backend.tests.test_gembridge_ext.TestGemBridgeExt.<test_name>`（设置 `PYTHONPATH=backend`）
- **PowerShell 5.1 语法**：Windows 下执行命令不要使用 `&&` 或 `||`，改用 `;` 配合 `$LASTEXITCODE` 检查或拆分为独立命令。
- **网页端 0 额度闭环代码审核（优先级、同引擎收尾与操作手册）**：
  - **谁提问题谁闭环（硬规则）**：同一轮审计中由哪个引擎（AGY / Codex / `gemini_web`）提出的 P0/P1/P2，修复后必须由**同一引擎**复核并明确回复「无 P0/P1/P2，通过」才能收尾，**严禁中途降级换更轻量引擎签字**（如禁止用 `gemini_web` 4 Hydrogen 替 AGY/Codex 闭环）。
  - **两步复合全仓反查（打破只看锚点盲区）**：送审 `gemini_web`（及主机自审外包改动）时，除第 1 步查阅 `anchors` 改动行段外，要求第 2 步用 1 次复合 `project_inspect(grep_queries=[...])` 将本次新增/修改的关键函数、动作名、表字段在全仓反向追查调用方、权限校验、SQL 读写与状态机分支，用 2–3 次复合大查询替代碎片化单步读取。
  - **优先级契约**：**用户本轮显式指令（最高） > 当轮写盘回执或 `PILOT_GUARD` 中的实时 `review=...` > 本操作手册**。仅认本轮用户明确指令或当轮回执中实际返回的 `review=off` / `skip` 才跳过审查，**严禁凭前几轮对话猜测开关状态**；若回执缺失实时水印且涉及多文件/核心改动，默认保守走 0 额度盲审。若用户本轮点名要审或指定审查引擎，按用户指令执行。
  - **触发后执行规范**：**先本地验证全绿再送审，审查期间严禁改文件**——每次代码修改与修复都必须先完成写盘并跑通全部本地定向单测/前端校验，确认不再改动任何文件后再发起盲审，禁止边审边改或与未通过的单测并行送审。**异常分流（先查状态 → 审查即停、讨论跳过）**：调用 `agent_consult(gemini_web)` 遇 `502 / 520` 或 `CDP WebSocket closed` 等瞬时断连时，**禁止立刻用 `session_policy="new"` 重发**，必须先调用 `agent_job_status()` 核查原任务是否已在后台运行；一旦确认任务**真失败/停滞/异常**，若是**代码审查**则直接中断结束本轮（保持工作区冻结交由用户手动重试并贴回结果后继续），若是**多模型讨论**则跳过故障引擎、用其余正常引擎继续讨论直至出结论（汇报时注明，用户可随时补入重试意见）。当需要走 `gemini_web` 闭环审查时，通过 `agent_consult(engine="gemini_web", model=..., effort=..., anchors=[...])` 按风险显式分档（务必传完整模型名）进行 0 CLI 额度源码盲审：**常规小改/文案配置/单测及 Round 2+ 复核**传 `model="4 Hydrogen", effort="medium"`；**并发锁/状态机/安全权限边界或跨 3+ 文件首轮盲审**传 `model="4 Neon", effort="medium"`；**极复杂架构/疑难根因深挖**传 `model="4 Neon", effort="high"`（或留 `auto`）；送审时尽量把改动文件及关键关联调用方一次写全进 `anchors`，便于后端自动拼成单轮并行 `read_items` 一次探完。系统会自动在前缀加 `@Gemini Bridge` 并仅传项目名、文件路径与行号范围，**不要在 prompt 里手写 `@Gemini Bridge`、也不要粘贴大段源码或 diff**，并在 prompt 中明确要求分身调用本地只读工具查阅代码后**以纯文本输出 P0/P1/P2 结论**（避免仅返回卡片链接）。凡报出 P0/P1/P2 问题，修复后**禁止自证通过**，必须先在本地跑通全部单测，再复用同一 `conversation_id` 传回修改后的文件行号范围让 `gemini_web` 复审，直至其明确回复「无 P0/P1/P2，通过」后直接提交并推送至 `origin/main`。
- **架构与文件归属硬规则（防巨石文件）**：
  1. **体积红线**：除 `UPSTREAM_SYNC.md` 约束的上游同步文件（`mcp_hub.py`、`mcp_discovery.py`）外，**单源码文件上限 800 行**（测试文件上限 1000 行），**单函数上限 120–150 行**。超线禁止继续往里追加新功能，必须先按子域拆分再加。
  2. **放老文件条件**：仅限同一职责的 bugfix、小字段扩展，或与现有模块共用同一状态机且**净增量 ≤ 80 行**。
  3. **建新文件条件**：凡是独立新功能/新工具族、新 UI 子面板（统一命名 `panel_<domain>.js`）、独立存储或底层适配，或**净增量 > 80–150 行 / 会把老文件顶破 800 行**，一律新建独立文件（复杂功能按子包归类，如 `multi_engine/`、`gemini_web/`），老入口只加 1–5 行薄注册/挂载胶水，并保持公开符号重导出与 `UPSTREAM_SYNC.md` 上游挂载点零破坏。
  4. **测试隔离红线**：严禁继续向 `backend/tests/test_gembridge_ext.py` 追加新用例，新功能一律建独立 `backend/tests/test_<功能名>.py`。
