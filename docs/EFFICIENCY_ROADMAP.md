# ArcPilot（Gemini-Bridge-Plus）下一阶段运行效率与分身协同优化规划

> 规划基线：`ddf2597`（2026-12-19，三模型圆桌 Gemini + AGY `neon-high` + GPT `codex-high` 联合源码审查收敛）  
> 状态：**已规划待启动（按批次推进，每批独立验证与闭环审查）**

---

## Batch 1：分身极速、蓝点早停自愈与免最小化方案（体感最直接，优先落地）

**目标**：把分身单轮审查再提速 **35%–55%**，解决 Google 服务端偶发静默蓝点挂死，并消除最小化导致的 `document.visibilityState === "hidden"` 隐患。

1. **发送改用 Enter 优先 + 按键随机延迟抖动 + 点击兜底**（`driver.py`）
   - 主路径改用 `Enter` 键发送，按键前与 `keyDown → keyUp` 之间加入拟人随机延迟抖动（省去 24–38 步鼠标贝塞尔轨迹，每次省 ~0.8–1.5s）。
   - 保留 1.5s `sawRequest` 校验：若富文本/胶囊状态吞掉回车，自动兜底点击发送按钮。
2. **蓝点零信号早停窗口压缩 + 自动重试 1 次 + 修复 `drop_rid` 丢包**（`driver.py`、`net_tap_runtime.js`）
   - 基于实测日志（`req=1, chunks=2, text=0, thoughts=0, hint='', card=0`）：拿到 `rid` 后若连续 **`4 Hydrogen` 20–25 秒 / `4 Neon` 30–35 秒** 四项全空，自动点「停止（■）」→ 点「重试」（仅自动试 1 次；第 2 次仍挂则按新规中断交回用户）。
   - **顺带修掉 `drop_rid` 坑**：自动重试或用户手动在网页点重试产生新 `rid` 时，放开 `net_tap` 对旧 `rid` 的死锁（避免网页已输出正文但后台抓包全被 `drop_rid` 丢弃）。
3. **本地自动打包 Diff + 锚点源码直投分身**（`job_runner.py`、`prompt_hygiene.py`、`gemini_web_runner.py`）
   - 本机 <50ms 自动拼装 `git diff` + `anchors` 带行号代码：
     - **≤ 8000 字**：直接内联塞进正文直发，常规审查**免挂 `@Gemini Bridge` 胶囊**（0 次云端隧道往返、0 次网页授权卡等待，单轮省 10–25 秒）。
     - **> 8000 字**：复用 P1 附件链路自动转 1 份临时 UTF-8 `.txt` 附件上传（失败自动降级）。
     - 复杂跨模块审查保留 `@Gemini Bridge` 仅在缺少锚点外调用方时兜底补探。
4. **CDP 减负、锁粒度缩窄与 Tab 后台预热**（`driver.py`、`chrome_pool.py`）
   - 流式期 3 次独立 `Runtime.evaluate`（`_read_turn` + `_state` + `_detect_mcp_approval_card`）合并为 **1 次 eval**，授权卡检测改用 `MutationObserver` 脏标志驱动。
   - `send_lock` 缩窄为仅锁“按回车/点击发送 + pacing”，输入准备在多 Tab 间并行。
   - `release_tab` 归还脏/非续聊 Tab 时后台异步预热回空白 `/app` + 预装 `net_tap`。
5. **肉眼不可见但非最小化的窗口模式（可选开关）**（`chrome_pool.py`）
   - 虽然当前已传 `--disable-background-timer-throttling` / `--disable-backgrounding-occluded-windows` / `--disable-renderer-backgrounding`，但 `--start-minimized` 仍会让页面处于 `document.visibilityState === "hidden"` 且暂停 `requestAnimationFrame`。
   - 提供可选的“非最小化隐藏模式”（如置底 `SW_SHOWNOACTIVATE` + `HWND_BOTTOM` 或移至屏幕外坐标，点击「显示窗口」时一键拉回主屏），与 Windows 虚拟桌面 / 虚拟副屏方案兼容。

---

## Batch 2：底层子进程、搜索与数据库快修（低风险打地基）

**目标**：消除 Windows 下的进程冷启动风暴、重复扫盘与并发尾延迟。

1. **Git 批量读对象与 Preflight 合并**（`git_baseline.py`、`git_tools.py`）
   - `git_baseline.py:132` 逐文件双次 `git cat-file` 改为单个 `git cat-file --batch` 持久管道（20 文件 40 次进程 → 1–2 次，1.5–3s → <150ms）。
   - `git_ship` 合并 preflight 子进程（省 250–450ms）。
2. **Windows 简单命令绕过 PowerShell + 去除 50ms 退出轮询**（`command_runtime.py`）
   - 无管道/重定向/PowerShell 语法的 `python`、`node`、`pytest` 等命令直接 `create_subprocess_exec`（每次立省 300–750ms）。
   - `watch()` 改用 `await job.proc.wait()` 替代 50ms 睡眠轮询。
3. **SQLite 线程本地长连接与去重鉴权**（`control_store.py`、`permission_engine.py`、`files.py`）
   - `Store` 复用线程本地 SQLite 长连接（仅首连设 PRAGMA）；消除单次工具调用中的双重 `resolver.resolve()`；剩余同步文件工具统一补齐 `async to_thread`。
4. **多关键词单次扫描**（`power_pack.py`）
   - 兼容的固定词 `grep_queries` 合并为单次 `rg --json -F -e ...` 扫描（6 次扫盘压成 1 次，扫盘量降 83%）。

---

## Batch 3：跨请求共享缓存 + 减少 LLM 工具往返轮次（综合提效天花板）

**目标**：把典型开发任务的工具调用次数压降 **30%–60%**（每省 1 轮云端往返立省 3–8 秒）。

1. **跨请求 `(path, mtime_ns, size)` 共享缓存**（新建独立模块 `workspace_index.py`）
   - 统一缓存文件内容、`sha256`、行偏移与 AST/符号表，供 `power_pack`、`prompt_hygiene`、`delegate_guard` 共享，彻底消除同文件重复 `ast.parse` 与 400ms 冷扫 `repo_map`。
2. **`project_inspect` 依赖查询计划**（`power_pack.py`、`hub_mcp_tools.py`）
   - 新增 `grep_expand="enclosing_symbol"`（命中直接提取所属完整函数/类 + 整文件 `sha256`，1 轮即具备 `apply_patch` 条件）。
   - 新增白名单声明式查询计划 `plan`（1 次完成 `grep → enclosing_symbols → read_symbols → references`），探索轮次降 35%–60%。
3. **改码自带验证 + 并发批检 + 审批长轮询**（`project_edit.py`、`permission_engine.py`）
   - `apply_patch` / `patch_project_files` 支持可选 `verify_cmds`；新增并发批检 `run_checks(commands=[...], compact=True)`（改码→跑测从 2–3 轮压到 1 轮）。
   - 本机人工审批默认开启 25–35s 服务端等待，用户秒点后在同一次调用直接返回结果（省 1–2 轮往返）。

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
