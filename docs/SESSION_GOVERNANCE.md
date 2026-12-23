# 多引擎会话治理四阶段说明（Phase 1 – Phase 4）

> 适用仓库：`Gemini-Bridge-Plus`（LocalPilot）
> 更新日期：2026-12-23
> 当前状态：已完成治理去重与减负重构——**移除发车前 Flash 预审、会话路由零自动强拆（仅留 `resume_cache_miss` 软提示）、看门狗精简为纯物理熔断**，并放宽上下文/锚点/摘要截断上限与清理微操提示。

---

## 总览与提交索引

| 阶段 | 状态 | Commit | 核心目标 |
| :--- | :--- | :--- | :--- |
| **Phase 1：止血** | 已完成并推送 | `3fb318d` | 移除任务中按 token 硬杀以及 `160k`/`should_fresh` 硬拦截，停止误杀长任务与健康续聊 |
| **插曲修复：`gemini_web` 稳定性** | 已完成并推送 | `d1ac763` | 三引擎统一 `defaultTimeoutSec = 0`；退出/复用/刷新前先停止生成；保留只读 `net_tap` 诊断缓冲 |
| **Phase 2：状态拆分与干净遥测** | 已完成并推送 | `47011d0` | 拆分单步上下文与累计消耗、首轮缓存命中、真实读文件快照与谱系计数（零路由变更） |
| **Phase 3：遥测驱动路由与自动 Handoff** | 已完成并推送 | `4d2791f` | 落地 `session_policy` 四策略与结构化交接摘要，保持谱系连贯 |
| **Phase 3.5：影子成本与受控采样（历史过渡）** | 已演进 | `3503c6b` | 曾引入影子估算与 `180k`/空闲/失败自动轮换；现已简化为零自动强拆，交由主控与显式 `session_policy` 决定 |
| **Phase 3.6：减负重构（零自动强拆 + 去预审 + 放宽截断）** | 当前实现 | 工作区 | 移除发车前 Flash 预审；`auto` 路由永不自动强拆（仅保留 `resume_cache_miss` 软提示）；看门狗精简为 3 条物理熔断 + 显式编辑 `A->B->A` 震荡检测；放宽锚点内联/`project_inspect`/`GEMINI.md`/L0 摘要截断并清理微操硬约束 |
| **Phase 4：桌面 UI 透出与可观测性** | 按需启动 | — | 按需将遥测字段与谱系状态透出至桌面端 Sidecar UI |

---

## Phase 1：止血（`3fb318d`）

### 背景问题
此前多引擎会话管理存在两类“误伤”：
1. `ProgressLeaseWatchdog` 在任务执行中途按累计 token 强行熔断正在正常工作的引擎。
2. `delegate_guard` 对复用会话使用 `160k` / `should_fresh` 硬拦截，在 AGY 汇总 token 被误当成单步上下文时频繁阻断正常续聊。

### 关键改动
- `backend/gemini_bridge/gembridge_ext/multi_engine/progress_watchdog.py`：移除任务执行中的 token 硬杀逻辑，保留真实卡死/错误循环检测。
- `backend/gemini_bridge/gembridge_ext/multi_engine/delegate_guard.py`、`manager.py`、`delegate_review.py`：移除 `160k` / `should_fresh` 硬拦截，改为非阻塞提示（note），不再强行阻断派发。
- 更新 `test_delegate_guard.py`、`test_delegate_review.py`、`test_progress_watchdog.py`。

---

## 同期稳定性修复：`gemini_web` 超时统一与防冲突（`d1ac763`）

### 解决的问题
- 多标签页并发或异常/取消退出时，原标签页仍在后台继续生成并调用 `@Gemini Bridge` 读本地文件，导致下一轮请求冲突。
- 移除了旧的 `geminiWebTimeoutSec` 180s 硬上限，避免长审核任务中途被强杀。

### 关键改动
- **统一超时**：移除 `geminiWebTimeoutSec` 与前端 `me-gw-timeout`（`common.py`、`config.py`、`gemini_web_runner.py`、`panel_engines.js`、`panel.js`），三引擎统一共用 `defaultTimeoutSec = 0`（不设硬上限，靠卡死检测与手动取消控制）。
- **退出/复用前先停止生成**：`driver.py` 新增 `_try_stop_generation(cdp, check_state=...)`（`profile="menu"` 短轨迹、4.0s 点击超时、最长 1.5s 轮询确认 `generating == False`），接入 `_ready()`（`Page.navigate` / `Page.reload` / `new_chat=False` 复用前）以及 `ask()` 的 `finally`（`CancelledError`、普通异常、`cancelled`/`stalled`/`timeout` 退出路径），并在 `_stream()` 将 `chunk_count` 纳入活跃度判定。
- **只读诊断缓冲（长期保留）**：`net_tap.py`（`NET_TAP_VERSION = 6`）、`net_tap_runtime.js`、`driver.py`、`gemini_web_runner.py` 增加最多 24 条的零副作用只读环形诊断缓冲，仅在失败/卡死时记录，用于排查偶发无返回问题。

---

## Phase 2：状态拆分与干净遥测（`47011d0`）

### 设计原则
**零路由变更**——先把会话底层字段拆清楚、把数据采准，为 Phase 3 提供高置信度输入。

### 关键改动与字段说明
- **单步上下文 vs 累计消耗分离（`usage.py`、`runtime.py`、`agy_runner.py`）**：
  - `lastCallInputTokens`：单次模型调用的真实上下文输入（仅当收到可信单步样本 `raw is not cumulative` 时记录；AGY 计入 `inputTokens + cachedInputTokens`）。
  - `turnConsumedInputTokens`：整轮累计消耗输入。
  - `contextSource` / `contextConfidence`：有可信单步样本为 `"observed"` / `"high"`，仅汇总样本为 `"unknown"` / `"low"`。
  - `TurnRuntime.tokens()` 保证单步 `tokenUsage` 与汇总 `cumulativeTokenUsage` 独立，空/全零汇总不覆写单步样本；AGY 流式单步样本不再回填 `self.total`。
- **首轮缓存命中观测（`usage.py`）**：
  - 在续聊（`not self.new`）的首个可信单步调用捕获 `firstCallInputTokens`、`firstCallCachedInputTokens`、`firstCallCacheHitPct`、`firstCallUsageReliable`。
- **真实读文件快照与谱系字段（`manager.py`、`agy_runner.py`、`hub_bridge.py`）**：
  - `observedReadFiles`：通过 `_on_file_read` 仅记录工作区内普通文件（`stat.S_ISREG`）的 `{mtimeNs, size}`，与声明列表 `declaredFiles` 分离；空会话回退重试时执行 `observed_read_meta.clear()`。
  - 谱系与状态字段：`lineageId`、`lineageRetryRound`、`lineageDiscussRound`（续聊切换 `readonly` 时保留另一维度计数）、`rotatedFrom`、`resumeIdleSeconds`、`lastStatus`、`lastDigest`。
  - MCP 与 `start_job` 接入 `session_policy` 参数（`auto` / `resume` / `fresh_with_handoff` / `fresh_clean`），Phase 2 阶段仅校验与落盘。
- 新增 `backend/tests/test_session_telemetry.py`。

---

## Phase 3：遥测驱动会话路由与自动 Handoff 轮换（`4d2791f`）

### 核心模块与路由规则
新增 `backend/gemini_bridge/gembridge_ext/multi_engine/session_router.py`，在 `manager.py` 创建 `TurnUsage` 与执行 `evaluate_delegate_guard` 之前调用 `decide_session_route(...)`。

#### 1. 四种 `session_policy` 行为
- **`resume`**：强制续聊（保留原 `conversation_id`，不触发自动轮换）。
- **`fresh_clean`**：强制开启全新空会话（清空 `effective_conv_id`，不注入交接摘要，开启新 `lineageId`）。
- **`fresh_with_handoff`**：强制开启新会话，注入结构化 `[Session Handoff ...]` 交接摘要，继承原 `lineageId` 与轮次计数，写入 `rotatedFrom`。
- **`auto`（默认，现已简化为零自动强拆）**：
  - 传入已有 `conversation_id` 时，默认始终 `resume` 续聊，不再因 `context_high`、`idle_expired`、`prev_failed` 或外部改盘自动强拆会话（是否开启新会话完全交由主控通过 `session_policy=fresh_with_handoff` / `fresh_clean` 显式决定，或底座模型变化时由 `job_runner` 断开）。
  - 唯一保留的缓存信号为 **`resume_cache_miss` 软提示**：当上一轮续聊首步缓存命中率 `< 50%`（`lastResumeCacheMiss is True`）时，仅附加非阻塞 `note` 提醒主控下轮可按需手动轮换，不再强制切换会话。

#### 2. 关键工程守卫
- **轮次单一数据源**：`retry_round` 仅在上一轮 `lastStatus in ("failed", "error")` 时递增（成功续接不递增）；`discuss_round` 在只读讨论续聊时单调递增。
- **`gemini_web` 前缀安全**：`_build_prompt()` 先生成 `prefix` 并对 `visible_prompt` 去重 `@Gemini Bridge`，再前置 `handoff_block` 和拼接 `relay_clean`。
- **执行前拦截不污染健康会话**：`_worker()` 通过 `engine_invoked` 守卫，仅在真正进入 `_run(...)` 后才持久化会话状态，`write_lock` 冲突或路径越界等执行前拦截不会把原健康会话覆写为 `failed`。
- **可观测输出**：每个任务对象记录 `job["sessionRoute"] = {action, rotatedFrom, reasons}`；`delegate_guard.collect_session_facts` 按 `contextSource == "observed"` 读取 AGY 的 `lastCallInputTokens`。
- 新增 `backend/tests/test_session_router.py`。

---

## Phase 3.6：减负重构（去预审、零自动强拆、看门狗放宽与截断对齐）

### 核心变更
1. **移除发车前 Flash 预审（`job_runner.py`）**：
   - 删除 `_run_preflight_review` 及其发车前 LLM 审核调用，减少冷启动延迟与误报拦截；`verify_cmds` 改为完整跑完所有验证命令再汇总首个非零退出码（单命令默认超时放宽至 `180s`），提示词上限统一放宽至 `120,000` 字符（警告阈值 `80,000`）。
2. **会话路由零自动强拆（`session_router.py`、`job_runner.py`）**：
   - 移除 `estimate_session_cost` 影子成本估算及 `context_high` / `idle_expired` / `prev_failed` 自动轮换，`auto` 策略下始终保留续聊，仅在 `lastResumeCacheMiss is True` 时附加 `resume_cache_miss` 软提示。
   - 切换同底座模型的不同 effort 档位（如 `-low` / `-medium` / `-high` / `-xhigh`）不再断开会话，仅双端底座模型不同时断开。
3. **看门狗去误杀清僵尸（`progress_watchdog.py`）**：
   - 精简为 3 条纯物理熔断 + 显式编辑 `A->B->A` 震荡检测：`error_loop`（同命令同错误指纹连续 3 次失败且 0 改动）、`repeat_loop`（零改动下的重复操作/短周期循环）、`hard_fuse`（仅写盘任务的宽松兜底步数保险丝 `max(120, 20 + 6 * max(1, len(declared_targets)))`，非推理步骤计数）。
4. **修复静默截断与清理微操紧箍咒（`power_pack.py`、`prompt_hygiene.py`、`digest.py`、`project_instructions.py`、`common.py`）**：
   - `project_inspect` 批量上限（`read_items` / `outline_files` / `read_symbols` / `list_dirs`）统一放宽至 `24`（`grep_queries` 放宽至 `12`），超限时返回显式 `truncated` / `omitted_items` / `omitted_<field>` 标记。
   - `prompt_hygiene` 的 Gemini Web `read_items` 与 `24` 对齐，`target_files` / `anchors` 放宽至 `24`/`32` 并附 `(+N more)` 标记；移除 `within 8-10`、`at most ONE combined shell command` 等微操硬约束。
   - `INLINE_ANCHOR_MAX_LINES` 放宽至 `300`，`_inline_anchor_slices` 改为按预算逐个内联（单个超限跳过不牵连其他锚点），并对写盘任务开放自动内联。
   - `GEMINI.md` 注入上限对齐至 `16384` 字节（附截断标记）；L0 摘要 `Changed files` 不再静默截断于 `20`，`engineL0Distill` 写盘正文上限放宽至 `2400` 字符；移除僵尸常量 `IDLE_REAP_SEC`。

---

## Phase 4：桌面 UI 透出与可观测性（按需启动）

### 建议范围（轻量、只读展示为主）
在 Phase 1–3 实测稳定、确认阈值（`180k` / `3600s`）无需大改后，可将后端已落盘的遥测字段透出到桌面端 Sidecar UI（`desktop_ui_v2/`）：
1. **路由状态徽章**：在任务卡片 / 历史记录展示 `sessionRoute.action`（续聊 / 自动 Handoff 轮换 / 全新会话）及简洁原因标签（上下文偏高、空闲过期、上轮失败、缓存失效止损）。
2. **上下文与缓存指标**：展示 `lastCallInputTokens`（高置信度时高亮，低置信度标注估算/未知）与续聊首轮 `firstCallCacheHitPct`。
3. **谱系链追踪**：当 `rotatedFrom` 非空时，提示该会话承接自哪条原会话及当前 `lineageRetryRound` / `lineageDiscussRound`。
4. **实测调参入口（可选）**：若实测中发现不同模型或项目需要调整 `AUTO_ROTATE_CONTEXT_TOKENS` / `AUTO_ROTATE_IDLE_SECONDS`，再决定是否将这两个阈值提升为可配置项。

---

## 回归测试命令

```powershell
$py = if (Test-Path 'backend\.venv\Scripts\python.exe') { 'backend\.venv\Scripts\python.exe' } elseif (Test-Path '.venv\Scripts\python.exe') { '.venv\Scripts\python.exe' } else { 'python' }
$env:PYTHONPATH = 'backend'
& $py -m unittest `
  backend/tests/test_gemini_web_phase1.py `
  backend/tests/test_gemini_web_phase2.py `
  backend/tests/test_gemini_web_phase3.py `
  backend/tests/test_gemini_web_hardening.py `
  backend/tests/test_session_telemetry.py `
  backend/tests/test_session_router.py `
  backend/tests/test_progress_watchdog.py `
  backend/tests/test_delegate_guard.py `
  backend/tests/test_delegate_review.py -v
```
