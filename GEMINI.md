# Gemini-Bridge-Plus 项目约定

## 协作与交付

- 本项目面向单用户，不为假想的老用户保留兼容分支或迁移逻辑。保留现有公开接口和上游挂载点。
- 难度优先于额度：凡动码、派子引擎（含只读分析）或提改码规划/阶段路线（含选项确认），核实实时 `PILOT_GUARD` 并在回复**末尾**附紧凑引用块（每项一行，6 全角空格分隔，不用 `·`/冒号，不写理由和额度）：``> `任务名`　　　　　　低/中/高难度　　　　　　<实际或拟派编写方>编写　　　　　　<实际或拟派审核模型与档位>审核（或无审核）``（规划期须写明具体拟派模型与档位，严禁写`待定`；执行后对齐实测名，多审用 `+` 连接；仅纯问答省略）。低难度定点修改由主控直做，中高难度再按专长与额度派发已启用子引擎。
- 派发、拆批与续接：派发必带精准 `anchors`，按耦合度与冷启动成本智能决定单批或拆批（已取消 20 文件硬上限，拆批须建子批清单按序做完、严禁静默砍范围）；已移除 `observedReadFiles` 外部改盘强拆拦截，按任务关联度、间隔与外部改动幅度智能决定续接或新开会话（刚改盘且续接时说明变更）。除非用户要求，不主动运行 `install.ps1 -Desktop`。
- 浏览器自动化默认在后台运行，不抢焦点，不打断用户操作。
- 写入任务默认在修复、验证和必要审核通过后直接执行 `git_ship(push=True)`。只读任务不写入、不发布。遵守当轮用户显式指令和执行权限。
- 闭环代码审核：严格遵循 `user:gemini-web-code-review`（SSOT）与当轮 `PILOT_GUARD`/`reviewPolicy`（不猜历史）；按真实难度与牵扯面显式选 `fast`/`deep`，Round 1 开新窗、Round 2+ 复用首轮 `conversation_id`；`cw=on` 且 `cwReview` 未关闭/免审时并发带上 `copilot_web` 并等双方完成；未运行验证不能视为通过。
- 4+1 规则联动与进度刷新：新增或修改跨会话通用协作/分派/审核规则时，同轮自动原子同步云端记忆、对应 Skill、本文件 `GEMINI.md`、`workspace_memory` 及客户端提示词 `desktop_ui_v2/panel_i18n.js`；日常仅在大阶段收尾或切换任务时刷新 `workspace_memory`。

## 架构红线

- 源码文件最多 800 行，测试文件最多 1000 行。历史超线文件仅允许修复或拆分，净增不得超过 80 行。Python 函数超过 120 行预警，超过 150 行禁止新增或修改。
- 独立功能、工具、存储、适配器和 UI 面板（`panel_<domain>.js`）建独立文件。老入口只保留薄注册或挂载代码。
- 新测试放在独立的 `backend/tests/test_<功能名>.py`，禁止向 `backend/tests/test_gembridge_ext.py` 追加用例。上游同步边界见 `UPSTREAM_SYNC.md`。

## 验证

在仓库根目录使用 UTF-8 和后端虚拟环境。PowerShell 5.1 分步执行并检查 `$LASTEXITCODE`。按改动范围选择定向或全量测试（若派发已配置宿主机 `verify_cmds`，由宿主机零 Token 自动执行，子引擎无需重复自跑单测套件）。

```powershell
$env:PYTHONPATH = 'backend'
$python = 'backend\.venv\Scripts\python.exe'
& $python -m unittest backend.tests.test_ssot_governance
& $python -m unittest discover -s backend/tests -p "test_*.py"
& $python scripts/check_arch_guard.py
backend\.venv\Scripts\ruff.exe check backend/tests/test_ssot_governance.py --select F,B,S
```

架构检查默认覆盖相对 HEAD 的改动及未跟踪源码。可用 `--files <路径...>` 指定文件。Ruff 检查时将示例路径替换为本次改动的 Python 文件。
