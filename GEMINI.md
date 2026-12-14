# Gemini-Bridge-Plus 协作约定

- **分批修改**：Chat 模式下使用 `patch_project_files` 时，单次建议修改 1–3 个关联文件，跨模块改动分批提交，避免单步耗时过长或单处校验失败导致整批重来。
- **定向测试**：运行后端单测时优先直接调用虚拟环境 Python（`%LOCALAPPDATA%\GeminiBridge\install\venv\Scripts\python.exe` 或仓库内 `.venv\Scripts\python.exe`），不要反复试探 Python 路径触发多次命令确认；示例：
  - `python -m unittest discover -s backend/tests -p "test_*.py"`
  - 定向用例：`python -m unittest backend.tests.test_gembridge_ext.TestGemBridgeExt.<test_name>`（设置 `PYTHONPATH=backend`）
- **PowerShell 5.1 语法**：Windows 下执行命令不要使用 `&&` 或 `||`，改用 `;` 配合 `$LASTEXITCODE` 检查或拆分为独立命令。
