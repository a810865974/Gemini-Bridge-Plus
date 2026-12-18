# ArcPilot（Gemini-Bridge-Plus）下一阶段运行效率与分身协同优化规划

> 规划基线：`ddf2597`（2026-12-19，三模型圆桌 Gemini + AGY `neon-high` + GPT `codex-high` 联合源码审查收敛）  
> 状态：**Batch 1、Batch 2 & Batch 3 已完成收官，下一阶段待启动 Batch 4**

---

## Batch 1：分身极速、蓝点早停自愈与免最小化方案（已完成收官）

**目标**：把分身单轮审查提速并彻底稳定，解决 Google 服务端偶发静默蓝点挂死，并消除最小化导致的 `document.visibilityState === "hidden"` 隐患。

1. ✅ **发送机制与按键随机抖动**（`driver.py`，`0ad5054` → `b52c965`）
   - 实测发现 Enter 主发送会触发网页“语言模型”统一拒答，已定案为 **鼠标点击主发送 + 1.5s 带随机抖动 Enter 兜底**。
2. ✅ **蓝点零信号早停窗口压缩 + 自动重试 1 次 + 修复 `drop_rid` 丢包**（`driver.py`、`net_tap_runtime.js`，`0ad5054`）
   - 拿到 `rid` 后连续 `4 Hydrogen` 22 秒 / `4 Neon` 32 秒四项全空，自动点「停止」→「重试」（仅自动试 1 次）；`net_tap_runtime.js` 新增 `adopt_rid` 解决重试丢包。
3. ⏭️ **本地自动打包 Diff + 锚点源码直投分身（已评估跳过）**
   - 当前「精准锚点 + 快路径 MCP 并行读」已稳在 17–32s 且支持自主追查调用方，无需维护双分支。
4. ✅ **CDP 减负与锁粒度缩窄**（`driver.py`、`net_tap.py`；砍掉 Tab 后台预热以保护续聊上下文）
   - 流式期 3 次独立 `Runtime.evaluate`（`_read_turn` + `_state` + `_detect_mcp_approval_card`）合并为 **1 次 eval**（`_poll_stream_snapshot`）。
   - `send_lock` 缩窄为仅锁“等待 pacing + `begin_net_tap_turn` + 点击发送”，输入准备在多 Tab 间并行。
5. ✅ **Windows 独立桌面模式与状态可视化**（`virtual_desktop.py`、`chrome_pool.py`、`panel_engines.js`，`90f637b`）
   - 落地为 **独立桌面（桌面 2）自动启动/迁移 + 4 态徽章 + `browserState` 悬停 + 动态按钮**，保持 `document.visibilityState === "visible"` 且不遮挡当前工作区。

---

## Batch 2：底层子进程、搜索与数据库快修（已完成收官）

**目标**：消除 Windows 下的进程冷启动风暴、重复扫盘与并发尾延迟。

1. ✅ **Git 批量读对象与 Preflight 合并**（`git_baseline.py`、`git_tools.py`）
   - `git_baseline.py` 新增 `_read_blobs_batch` 单管道 `git cat-file --batch` 批量读 preimage；`git_ship_sync` 合并 `rev-parse --show-toplevel --abbrev-ref HEAD HEAD` 单次 preflight。
2. ✅ **Windows 简单命令绕过 PowerShell + 去除 50ms 退出轮询**（`windows_jobs.py`、`command_runtime.py`）
   - 新增 `direct_exec_job` 对纯 `.exe`/`.com` 命令绕过 PowerShell 同时保留 Job Object 树隔离；`watch()` 改用 `await job.proc.wait()`。
3. ✅ **SQLite 线程本地长连接**（`control_store.py`）
   - `Store` 新增线程本地读写长连接池（`persistent_pool`，自动跳过系统临时目录避免 Windows 单测文件锁，`close()` + `weakref.finalize` 兜底释放）。
4. ✅ **多关键词单次扫描**（`power_pack.py`）
   - 新增 `_grep_multi_with_rg` 将多固定词 `grep_queries` 合并为单次 `rg --json -F -e ...` 扫描。

---

## Batch 3：跨请求共享缓存 + 减少 LLM 工具往返轮次（已完成收官）

**目标**：把典型开发任务的工具调用次数压降 **30%–60%**（每省 1 轮云端往返立省 3–8 秒）。

1. ✅ **跨请求 `(path, mtime_ns, size)` 共享缓存**（新建 `workspace_index.py`，接入 `power_pack.py`）
   - 线程安全有界 LRU（256 项 / 24 MiB）统一缓存文件内容、`sha256`、行切片与符号大纲，unchanged 文件跨请求免重读与免重算 `ast.parse`。
2. ✅ **`project_inspect` 轻量 `grep_expand="enclosing_symbol"`**（`power_pack.py`、`hub_mcp_tools.py`；按评审意见跳过重型声明式 `plan`）
   - 稀疏命中（1–3 处）且所属函数 `≤ 120` 行时自动附带完整函数体与整文件 `sha256`，1 轮即具备改码条件。
3. ✅ **改码自带验证 + 并发批检 + 审批长轮询**（`project_edit.py`、`command_runtime.py`、`desktop_ui.py`）
   - `patch_project_files` 支持可选 `verify_cmds`（仅白名单安全本地测试/语法检查，防权限绕过）；新增并发批检 `run_checks(commands=[...], compact=True)`；桌面端默认开启 25s 审批长轮询（不破坏显式 CLI/环境变量配置）。

---

## Batch 4：多引擎宿主机编排与 Codex 协议升级（高阶协同）

**目标**：减少主控“派活 → 等完 → 搬运 → 再派审/互评”的胶水轮次，释放双分身与 Codex 热缓存潜力。

1. **双分身原子容量调度**（`manager.py`、`job_runner.py`）
   - 将 `if busy1 and not busy2` 布尔判断升级为原子容量预留 + 基于排队数/节流/历史耗时的预计完成时间调度，消除并发选槽竞态（双分身拥塞 P95 降 20%–50%）。
2. **宿主机自动闭环与圆桌状态机**（`job_runner.py`、`hub_mcp_tools.py`）
   - `agent_delegate(..., auto_review="smart")`：改盘且本地 `verify_cmds` 全绿后，宿主机自动打包 diff 拉起 `gemini_web` 盲审，主控 1 次拿回改动 + 测试 + 审查结果。
   - 新增 `agent_workflow` 承接多模型盲评与互评（三模型两轮圆桌主控工具调用从 8 次压成 1–2 次）。
3. **Codex App Server 进阶原语 + 动态 RepoMap**（`codex_rpc.py`、`prompt_hygiene.py`）
   - 接入 `optOutNotificationMethods` 降 IPC 噪音与 `thread/fork(ephemeral=True)`（热缓存分叉一次性审查，复用 80%–95% Prompt Cache）。
   - `prompt_hygiene` 升级为参考 Aider 的任务相关性动态 RepoMap（按目标文件、引用图与 Git 修改打分）。

---

## Batch 5（可选 · 长期按需）：全仓增量符号图谱与并行写工作区

- `watchfiles` 实时文件监听 + **Tree-sitter + SQLite 持久符号/引用图谱**（参考 `codegraph-rust` / `CodeGraphX` / `codeTree`，大仓库 `<20ms` 查影响面与调用链）。
- 隔离 **`git worktree` 多引擎并行写入**（Codex 改后端 + AGY 改前端真正并行，结束后自动检查重叠与集成验证）。
- *仅在高频开发超大型仓库或重度跨模块并行改码时按需启动。*

---

## 明确排除的低 ROI 方向（不做）

- 纯逆向 HTTP 去掉 Chrome（失去 `@Gemini Bridge` 兜底且极易风控断流）
- 全量 Rust 重写后端 / 内置重型多语言 LSP 集群 / 默认全仓向量库 RAG
- 强行伪终端常驻 AGY CLI / 取消项目写锁或检查点 / 继续微抠 Schema 压缩
