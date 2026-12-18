# Gemini-Bridge-Plus 协作约定

- **分批修改**：跨模块改动分批提交（单次 1–3 个关联文件为宜），避免单步耗时过长或单处校验失败导致整批重来。
- **定向测试与静态检查**：运行后端单测优先直接调用虚拟环境 Python（`backend\.venv\Scripts\python.exe` 或 `%LOCALAPPDATA%\GeminiBridge\install\venv\Scripts\python.exe`），不要反复试探解释器路径；设置 `PYTHONPATH=backend`：
  - 全量发现：`python -m unittest discover -s backend/tests -p "test_*.py"`
  - 定向用例：`python -m unittest backend.tests.<test_module>.<TestClass>.<test_name>`
  - 静态检查：`backend\.venv\Scripts\ruff.exe check <changed_files> --select F,B,S`
- **PowerShell 5.1 语法**：Windows 下执行命令不要使用 `&&` 或 `||`，改用 `;` 配合 `$LASTEXITCODE` 检查或拆分为独立命令。
- **代码审核契约（全员共享底线；主机调度细则见技能 `gemini-web-code-review`）**：
  - **当轮优先级**：**本轮用户显式指令 > 当轮写盘回执 / `PILOT_GUARD` 实时 `review=...` > 默认保守送审**；严禁沿用历史会话的 `review=off`。
  - **先测全绿再冻结**：首次送审前先跑通定向单测/前端校验，修复复核前跑通相关全量单测；审查期间冻结工作区，严禁边审边改。
  - **两步复合全仓反查**：审查除检查改动 `anchors` 外，必须再做 1 次复合全仓反查，覆盖新增/修改的关键函数、动作名与字段在全仓的调用方、权限校验、SQL 读写与状态机分支；以纯文本输出 P0/P1/P2 结论。
  - **谁提问题谁闭环**：先定责任引擎，同引擎报出的 P0/P1/P2 必须由**同一引擎**复核并明确回复「无 P0/P1/P2，通过」方可收尾，严禁自证通过或跨引擎降级代签。
- **架构与文件归属硬规则（防巨石文件）**：
  1. **体积红线**：除 `UPSTREAM_SYNC.md` 约束的上游同步文件（`mcp_hub.py`、`mcp_discovery.py`）外，**单源码文件上限 800 行**（测试文件上限 1000 行），**单函数上限 120–150 行**。超线禁止继续往里追加新功能，必须先按子域拆分再加。
  2. **放老文件条件**：仅限同一职责的 bugfix、小字段扩展，或与现有模块共用同一状态机且**净增量 ≤ 80 行**。
  3. **建新文件条件**：凡是独立新功能/新工具族、新 UI 子面板（统一命名 `panel_<domain>.js`）、独立存储或底层适配，或**净增量 > 80–150 行 / 会把老文件顶破 800 行**，一律新建独立文件（复杂功能按子包归类，如 `multi_engine/`、`gemini_web/`），老入口只加 1–5 行薄注册/挂载胶水，并保持公开符号重导出与 `UPSTREAM_SYNC.md` 上游挂载点零破坏。
  4. **测试隔离红线**：严禁继续向 `backend/tests/test_gembridge_ext.py` 追加新用例，新功能一律建独立 `backend/tests/test_<功能名>.py`。
