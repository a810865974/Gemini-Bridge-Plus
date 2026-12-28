# Gemini-Bridge-Plus 项目约定

## 项目约定

- 本项目面向单用户，不为假想的老用户保留兼容分支或迁移逻辑。保留现有公开接口和上游挂载点。
- 浏览器自动化默认在后台运行，不抢焦点，不打断用户操作。除非用户要求，不主动运行 `install.ps1 -Desktop`。
- 写入任务须通过本地验证后才可视为完成。
- 桌面端 UI 改动默认落到 `desktop_ui_v2/`（未明确要求时不改旧界面）；改动前先核对项目记忆与现有组件，优先复用而非重造。

## 架构红线

- 源码文件最多 800 行，测试文件最多 1000 行。历史超线文件仅允许修复或拆分，净增不得超过 80 行。Python 函数超过 120 行预警，超过 150 行禁止新增或修改。
- 独立功能、工具、存储、适配器和 UI 面板（`panel_<domain>.js`）建独立文件。老入口只保留薄注册或挂载代码。
- 新测试放在独立的 `backend/tests/test_<功能名>.py`，禁止向 `backend/tests/test_gembridge_ext.py` 追加用例。上游同步边界见 `UPSTREAM_SYNC.md`。

## 验证

在仓库根目录使用 UTF-8 和后端虚拟环境。PowerShell 5.1 分步执行并检查 `$LASTEXITCODE`。按改动范围选择定向或全量测试（若派发已配置宿主机 `verify_cmds`，由宿主机零 Token 自动执行，子引擎无需重复自跑验证命令，含单测、架构、语法/Ruff 检查）。

```powershell
$env:PYTHONPATH = 'backend'
$python = 'backend\.venv\Scripts\python.exe'
& $python -m unittest backend.tests.test_ssot_governance
& $python -m unittest discover -s backend/tests -p "test_*.py"
& $python scripts/check_arch_guard.py
backend\.venv\Scripts\ruff.exe check backend/tests/test_ssot_governance.py --select F,B,S
```

架构检查默认覆盖相对 HEAD 的改动及未跟踪源码。可用 `--files <路径...>` 指定文件。Ruff 检查时将示例路径替换为本次改动的 Python 文件。
