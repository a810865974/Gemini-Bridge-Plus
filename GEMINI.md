# Gemini-Bridge-Plus 协作约定

- **分批修改**：Chat 模式下使用 `patch_project_files` 时，单次建议修改 1–3 个关联文件，跨模块改动分批提交，避免单步耗时过长或单处校验失败导致整批重来。
- **定向测试**：运行后端单测时优先直接调用虚拟环境 Python（`%LOCALAPPDATA%\GeminiBridge\install\venv\Scripts\python.exe` 或仓库内 `.venv\Scripts\python.exe`），不要反复试探 Python 路径触发多次命令确认；示例：
  - `python -m unittest discover -s backend/tests -p "test_*.py"`
  - 定向用例：`python -m unittest backend.tests.test_gembridge_ext.TestGemBridgeExt.<test_name>`（设置 `PYTHONPATH=backend`）
- **PowerShell 5.1 语法**：Windows 下执行命令不要使用 `&&` 或 `||`，改用 `;` 配合 `$LASTEXITCODE` 检查或拆分为独立命令。
- **网页端 0 额度闭环代码审核**：代码修改完成后，默认通过 `agent_consult(engine="gemini_web", effort="medium")` 进行 0 CLI 额度第一轮源码盲审（附改动文件与关键调用点 `anchors` 提速；若网页端已连接 Gemini Bridge 还可自主核对跨文件定义）。凡报出 P0/P1/P2 问题，修复后**禁止自证通过**，必须复用同一 `conversation_id` 将精简 `git diff` 发回 `gemini_web` 二轮复审，直至其明确回复「复审通过（无 P0/P1/P2）」且本地定向单测全绿后方可提交收尾。
