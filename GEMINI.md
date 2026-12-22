# Gemini-Bridge-Plus 项目约定

## 协作与交付

- 本项目面向单用户，不为假想的老用户保留兼容分支或迁移逻辑。保留现有公开接口和上游挂载点。
- 难度优先于额度：凡涉及**动手改码、派发子引擎（含只读分析）、或提出改码方案/分阶段落地规划（含分析/选项确认后附带的路线）**，先核实实时可用引擎与开关状态（`PILOT_GUARD`），并在回复**末尾**固定附紧凑引用块分工摘要（每个任务/规划阶段/批次各占一行，字段间用 **6 个全角空格**分隔，不用 `·` 或冒号，不写理由和额度）：``> `任务名`　　　　　　低/中/高难度　　　　　　<实际或拟派编写方>编写　　　　　　<实际或拟派审核模型与档位>审核（或无审核）``（**规划阶段也必须依据实时 `PILOT_GUARD` 写出明确的拟派编写方与审核模型/档位，严禁写`待定编写`/`待定审核`**；执行完毕后与实时检测/回执中的实际模型名和思考档位对齐，不写死固定型号，如 `宿主编写`、`Gemini Neon 中审核`、`Gemini 4 Hydrogen 中审核`；多引擎联审用 `+` 连接；有分批写 `Batch 1`/`Batch 2` 或 `Phase 1`/`第一批`；仅完全不动码、不派子引擎且不提改码规划的纯问答可省略）。低难度、清晰的定点修改由主控直接完成；中高难度（异步竞态、状态机、跨层重构、高密度多文件工程）再按专长与实时额度动态派发已启用子引擎。
- 按耦合边界分批修改，**严禁静默裁切范围**：遇 20 文件上限或拆批时必须建子批清单（如 E-1/E-2）按序做完，不得只做一半就报结；紧耦合契约与核心调用方放同一批不硬拆，依赖上下文的续批复用同引擎 `conversation_id` 吃缓存，低难度机械接入由主控直做省子引擎额度，派发 prompt 避免写整目录路径触发误膨胀。除非用户明确要求，不主动运行 `install.ps1 -Desktop`。
- 浏览器自动化默认在后台运行，不抢焦点，不打断用户操作。
- 写入任务默认在修复、验证和必要审核通过后直接执行 `git_ship(push=True)`。只读任务不写入、不发布。遵守当轮用户显式指令和执行权限。
- 审核依据当轮回执中的 `reviewPolicy` 与 `PILOT_GUARD`，不沿用历史设置；`cw=on` 且 `cwReview` 未为 `off`/`skip` 时每轮初审与复审并发带上 `copilot_web` 并**等双方完成**再决定修复或发布。**选模与传参边界**：`gemini_web` 初审严格按真实难度与牵扯面显式指定 `model="fast"`/`"deep"`（不按 prompt 字符数）；初审用 `deep` 后，Round 2+ 复审按问题严重度与修复牵扯面动态决定继续 `deep` 或切 `fast`；新任务 Round 1 严禁向 `gemini_web` 或 `copilot_web` 传旧任务 `conversation_id`，同任务 Round 2+ 复审传各自首轮的 `conversation_id`。未运行验证不能视为通过；完整盲审、影响面追溯与交叉互审细则见 `user:gemini-web-code-review`。
- 4+1 规则联动与进度刷新：新增或修改跨会话通用协作/分派/审核规则时，同轮自动原子同步云端记忆、对应 Skill、本文件 `GEMINI.md`、`workspace_memory` 及客户端提示词 `desktop_ui_v2/panel_i18n.js`；日常仅在大阶段收尾或切换任务时刷新 `workspace_memory`。

## 架构红线

- 源码文件最多 800 行，测试文件最多 1000 行。历史超线文件仅允许修复或拆分，净增不得超过 80 行。Python 函数超过 120 行预警，超过 150 行禁止新增或修改。
- 独立功能、工具、存储、适配器和 UI 面板（`panel_<domain>.js`）建独立文件。老入口只保留薄注册或挂载代码。
- 新测试放在独立的 `backend/tests/test_<功能名>.py`，禁止向 `backend/tests/test_gembridge_ext.py` 追加用例。上游同步边界见 `UPSTREAM_SYNC.md`。

## 验证

在仓库根目录使用 UTF-8 和后端虚拟环境。PowerShell 5.1 分步执行并检查 `$LASTEXITCODE`。按改动范围选择定向或全量测试。

```powershell
$env:PYTHONPATH = 'backend'
$python = 'backend\.venv\Scripts\python.exe'
& $python -m unittest backend.tests.test_ssot_governance
& $python -m unittest discover -s backend/tests -p "test_*.py"
& $python scripts/check_arch_guard.py
backend\.venv\Scripts\ruff.exe check backend/tests/test_ssot_governance.py --select F,B,S
```

架构检查默认覆盖相对 HEAD 的改动及未跟踪源码。可用 `--files <路径...>` 指定文件。Ruff 检查时将示例路径替换为本次改动的 Python 文件。
