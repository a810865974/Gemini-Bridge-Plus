# 多引擎会话治理四阶段说明（Phase 1 – Phase 4）

> 适用仓库：`Gemini-Bridge-Plus`（LocalPilot）
> 更新日期：2026-12-20
> 当前状态：Phase 1–3 及 **Phase 3.5（影子成本估算 + AGY 受控续聊采样 + 缓存失效熔断，`3503c6b`）** 均已落地并推送至 `origin/main`；进入 AGY 续聊采样观察期（攒够 15–20 条 AGY 真实续聊首轮缓存样本后，再切换动态公式路由并按需启动 Phase 4 UI）。

---

## 总览与提交索引

| 阶段 | 状态 | Commit | 核心目标 |
| :--- | :--- | :--- | :--- |
| **Phase 1：止血** | 已完成并推送 | `3fb318d` | 移除任务中按 token 硬杀以及 `160k`/`should_fresh` 硬拦截，停止误杀长任务与健康续聊 |
| **插曲修复：`gemini_web` 稳定性** | 已完成并推送 | `d1ac763` | 三引擎统一 `defaultTimeoutSec = 0`；退出/复用/刷新前先停止生成；保留只读 `net_tap` 诊断缓冲 |
| **Phase 2：状态拆分与干净遥测** | 已完成并推送 | `47011d0` | 拆分单步上下文与累计消耗、首轮缓存命中、真实读文件快照与谱系计数（零路由变更） |
| **Phase 3：遥测驱动路由与自动 Handoff** | 已完成并推送 | `4d2791f` | 落地 `session_policy` 四策略与保守自动轮换规则，注入结构化交接摘要并保持谱系连贯 |
| **Phase 3.5：影子成本模型与 AGY 受控采样** | 已完成并推送 | `3503c6b` | 落地损益平衡影子估算、AGY <450k 短空闲受控续聊破冰采样与 `<50%` 缓存失效即时止损熔断 |
| **Phase 4：动态成本切换与按需 UI 透出** | 待样本就绪 | — | 攒够 15–20 条 AGY 真实续聊首轮缓存样本后，用校准后的动态公式替换固定 `180k`，并按需透出桌面 UI |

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
- **`auto`（默认）**：
  - `gemini_web` 保持默认续聊，不套用 CLI token/文件启发式规则。
  - `codex` / `agy` 仅在命中以下任一高置信度信号时自动轮换为 `fresh_with_handoff`：
    1. **`context_high`**：`contextSource == "observed"`（或旧版 Codex 记录）且 `lastCallInputTokens >= 180,000`。
    2. **`idle_expired`**：距离 `updatedTs` 空闲时长 `>= 3600s`（1 小时，prompt cache 大概率已失效）。
    3. **`prev_failed`**：上轮 `lastStatus` 为 `"failed"` 或 `"error"`。
    4. **`stale_observed_files`**：`observedReadFiles` 中记录的文件在磁盘上发生外部修改或消失，且命中本轮 `tracked_files` 或累计漂移 `>= 3` 个文件。

#### 2. 关键工程守卫
- **自编辑不误判为外部修改**：本轮结束后，`_persist_session_state` 对 `changed_files` 按大小写无关先清除旧键——若文件已被本轮删除则保持移除，若仍为普通文件则用规范路径刷新最新 `mtimeNs`/`size`。
- **轮次单一数据源**：`retry_round` / `discuss_round` 在派发前基于 `pre_lineage_src` 统一计算并直接持久化，保证跨 `resume` 与 `fresh_with_handoff` 严格单调递增（如只读讨论 `1 -> 2 -> 3 -> 4`）。
- **`gemini_web` 前缀安全**：`_build_prompt()` 先生成 `prefix` 并对 `visible_prompt` 去重 `@Gemini Bridge`，再前置 `handoff_block` 和拼接 `relay_clean`。
- **执行前拦截不污染健康会话**：`_worker()` 通过 `engine_invoked` 守卫，仅在真正进入 `_run(...)` 后才持久化会话状态，`write_lock` 冲突或路径越界等执行前拦截不会把原健康会话覆写为 `failed`。
- **可观测输出**：每个任务对象记录 `job["sessionRoute"] = {action, rotatedFrom, reasons, staleFiles}`；`delegate_guard.collect_session_facts` 改按 `contextSource == "observed"` 读取 AGY 的 `lastCallInputTokens`。
- 新增 `backend/tests/test_session_router.py`（9 个测试文件共 132/132 通过）。

---

## Phase 3.5：影子成本估算、AGY 受控续聊采样与即时止损（`3503c6b`）

### 2026-12-20 阶段实测结论（491 条任务 / 40 条会话）
- **已有效测稳的数据**：Codex 80 次完成（整轮平均缓存 91.8%，最大单步上下文 93.6k，5 条原地续聊首轮缓存 91.4%–99.5%）；AGY 91 次完成（整轮平均缓存 73.7%，新开重建基线 ~120k）。
- **暴露的冷启动死锁**：AGY 21 条会话全部 `turnCount=1`（6 条单步上下文在 315k–479k），因固定 `180k` 阈值一刀切轮换导致 AGY 原地续聊首轮缓存样本（`firstCallUsageReliable`）长期为 **0**，被动继续等无法产出校准样本。

### 关键改动（第 1 步已落地）
- **损益平衡影子估算（`session_router.py: estimate_session_cost`）**：按难度（`effort`/`readonly`/文件数）映射预计步数 `k`（低=2、中=6、高=11），按引擎区分缓存权重（`codex=0.20`、`agy=0.10`）与重建基线（`codex=40k`、`agy=120k`），计算 `resumeCostEst = C * ((1 - h) * (1 - α) + k * α)` 与 `freshCostEst = B * (1 + (k - 1) * α)`，通过 `job["sessionRoute"]["shadowCost"]` 留痕。
- **AGY 受控续聊采样（破 0 样本死锁）**：仅当 `engine == "agy"`、唯一触发原因为 `context_high`、`live_ctx < 450,000`、严格校验后的 `updatedTs` 空闲 `< 1200s`（20 分钟，缺失/NaN/未来时间一律禁放行）且 `shadowCost` 推荐 `resume` 时，放行原地续聊（`reasons=["agy_controlled_resume_sample"]`）；Codex 维持原 `180k` 行为不变。
- **续接缓存失效即时止损（自动纠错）**：`job_runner.py` 持久化 `lastResumeCacheMiss`（续聊首步命中率 `< 50%` 置 `True`，读取严格 `is True` 判定）；下一轮命中即触发 `resume_cache_miss` 强制 `fresh_with_handoff` 止损。

### 第 2 步切换条件（后续执行指引）
- 等本机攒出 **15–20 条** AGY 真实续聊 `firstCallUsageReliable` 样本后，复核 AGY 实际缓存命中率衰减曲线 `h(t)` 与先验 `(k, B)`，用校准后的动态损益公式正式替换硬编码 `180k`（仅保留窗口硬上限、脏文件与熔断护栏）。

---

## Phase 4：桌面 UI 透出与可观测性（按需启动）

### 建议范围（轻量、只读展示为主）
在 Phase 1–3 实测稳定、确认阈值（`180k` / `3600s` / `stale_observed_files`）无需大改后，可将后端已落盘的遥测字段透出到桌面端 Sidecar UI（`desktop_ui_v2/`）：
1. **路由状态徽章**：在任务卡片 / 历史记录展示 `sessionRoute.action`（续聊 / 自动 Handoff 轮换 / 全新会话）及简洁原因标签（上下文偏高、空闲过期、文件外部改动、上轮失败）。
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
