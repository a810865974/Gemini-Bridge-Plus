# Upstream Sync Manifest (`Gemini-Bridge-Plus`)

本仓库基于以下两个上游版本构建，采用**“核心零侵入 + 外挂独立层”**结构以便后续快速同步任意一方的上游更新：

- **底座（Core）**：`Sword-New-New/Gemini-Bridge` `v0.3.0+`（当前水位 `a4f7e43`，详见 4.5–4.6 节与 `docs/upstream_manifest.json`）
- **扩展模块与视觉语言（Extensions & UI）**：`mingzi206-gh/GemBridge` `v0.8.0` 基底 + `v0.13.1+`（`795a5b1`）精选补丁（详见 4.5–4.6 节与 `docs/upstream_manifest.json`）
- **安全与传输参考项目（References）**：`Tookiiiii/win-mcp-guard` `v0.9.4`（`881368f`，MIT，本机参考目录 `E:\job\references\win-mcp-guard`，详见 4.4、4.6 节与 `docs/upstream_manifest.json`）

## 1. 外挂独立层（上游更新时可整体替换或独立维护）

| 路径 | 来源 / 说明 |
| :--- | :--- |
| `backend/gemini_bridge/gembridge_ext/mcp_discovery.py` | **100% 原样拷贝**自 `GemBridge/gateway/mcp_discovery.py`，更新时直接覆盖 |
| `backend/gemini_bridge/gembridge_ext/mcp_hub.py` | 源自 `GemBridge/gateway/mcp_hub.py`，包含本地运行时补丁。同步时通过 diff/patch 合并上游改动，保留本地补丁 |
| `backend/gemini_bridge/gembridge_ext/config.py` | 极薄兼容层（`resolve_home`、`is_hardlinked_file`、`is_link_or_junction`、`tighten_file_acl`、`redact_secrets`） |
| `backend/gemini_bridge/gembridge_ext/compact.py` | 框架感知测试/构建日志压缩器（移植自 `GemBridge/gateway/verify_and_compact.py`） |
| `backend/gemini_bridge/gembridge_ext/checkpoints.py` | 改前自动文件快照与原子回滚存储（`<state_dir>/checkpoints/`） |
| `backend/gemini_bridge/gembridge_ext/hub_bridge.py` | 将 `McpHub` 与 `CheckpointStore` 接到 `Gemini-Bridge` 的 `PluginContext` 与 `native_host` |
| `backend/gemini_bridge/gembridge_ext/tunnel_watchdog.py` | 隧道日志僵死监测与自动重连循环（借鉴 `win-mcp-guard` 思路，独立实现） |
| `backend/gemini_bridge/gembridge_ext/redactor.py` | 全出站脱敏盾 + 动态 per-`state_dir` 精确密钥池（借鉴 `win-mcp-guard` 思路，独立实现） |
| `backend/gemini_bridge/gembridge_ext/spill_store.py` | `spill:<6位短码>` 长日志安全句柄登记表（绑定 `cid`/`project`/`(st_dev, st_ino)`，借鉴 `win-mcp-guard` 思路，独立实现） |
| `backend/gemini_bridge/gembridge_ext/gzip_middleware.py` | 纯 ASGI 非 SSE GZip 压缩中间件（4 MiB 有界缓冲、SSE/附件/206 透传、`>100KB` 线程卸载） |
| `desktop_ui_v2/` | 独立宽屏桌面控制台皮肤（`GemBridge` 三主题风格 + `Gemini-Bridge` `pywebview` API）；不修改原版 `extension/src/` |

## 2. `Gemini-Bridge` 核心挂载点与本地修复

同步 `Gemini-Bridge` 新版时需保留以下改动。

1. `backend/gemini_bridge/service.py`：在 `build_app` 中调用 `gembridge_ext.builtin_plugins.get_disabled_builtin_plugins(state)` 决定是否注入多模型协作约定，并在 `register_commands(extensions)` 后调用 `gembridge_ext.hub_bridge.register_extensions(extensions, state)`。
2. `backend/gemini_bridge/native_host.py`：在 `dispatch()` 分发前拦截 `gembridge_ext.hub_bridge.NATIVE_OPS`（`hub.*`、`checkpoints.*`）交由 `handle_native_op` 处理。
3. `backend/gemini_bridge/command_runtime.py`：`CommandResult` 增加可选字段 `compacted`，`run_command` 与 `command_status` 增加可选参数 `compact: bool = False`，调用 `gembridge_ext.compact.compact_command_output`。
4. `backend/gemini_bridge/project_edit.py`：在 `patch_at`、`_patch_batch`、`_write_batch` 实际写盘前调用 `gembridge_ext.checkpoints.record_before_edit(...)`。
5. `backend/gemini_bridge/desktop_ui.py`：`resolve_ui_dir()` 加载 `desktop_ui_v2`，宽屏默认窗口尺寸 `1080x740`。
6. `scripts/install.ps1`：`-Desktop` 安装时同步复制 `desktop_ui_v2` 到包目录。
7. `backend/gemini_bridge/permission_engine.py` 中的 `_strip_schema_titles` 保留 `properties` 下的参数名，包括 `ctl_todo` 和 `ctl_report` 的 `title`，同时移除各参数 schema 中用于展示的 `title` 元数据；`outputSchema` 顶层提升 `_owner_messages`（对显式 `additionalProperties != True` 或 `unevaluatedProperties: false` 分支保留内嵌 `_owner_messages`，对无约束宽对象 `dict[str, Any]` 折叠冗余 `anyOf`；`pending` 回执顶层统一约束 `_owner_messages` 类型）；`model_result.py` 扩展 `list_directory` 纳入 `COMPACT_TOOLS`，并在 `apply_patch`/`patch_project_files` 动态注入 `include_diff` 显式 opt-out（执行前剥离，写入守卫/原始审批存储/文件卡片均先消费原始结果，异步审批通过 `approvals.omit_diff` 独立列持久化供 `approval_status` 回放）；`ProtectedMCP.list_tools()` 动态调用 `gembridge_ext.hub_bridge.get_hidden_legacy_tools()` 在 `builtin_project_inspect` 开启时隐藏冗余旧读工具（`read_lines` / `read_project_files` / `search_files`），同时保留 `call_tool` 全量向后兼容。
8. `backend/gemini_bridge/file_cards.py`：`FileCards.publish()` 扩展 `project_inspect` 分支，将 `reads`/`symbols`/`outlines`/`search_hits`/`grep` 中的相对路径拼接 `root` 为绝对路径以生成网页端文件卡片。

## 3. 切换与启动方式

```powershell
# 安装（含桌面伴侣与可选 Web 插件）
pwsh -ExecutionPolicy Bypass -File E:\work\Gemini-Bridge-Plus\scripts\install.ps1 -Desktop -Shortcut

# 启动新版宽屏桌面伴侣
gemini-bridge app
```

## 4. 审批提醒、侧栏设计与后续待选备忘

### 4.1 两种“授权/审批”的边界与侧栏设计原则
- **本机权限审批（LocalPilot 侧）**：仅在项目写入/命令权限设为「每次询问」时触发，进入本机审批队列。
- **Gemini 网页端工具确认卡（浏览器侧）**：由 Gemini 网页自身弹出，不进入本机审批队列，需在浏览器内确认或由扩展 `consent_detector` 扫描处理。
- **Sidecar HUD 侧栏原则**：`desktop_ui_v2/hud.html` 采用单视图 `#hud-pane-ops` 并在顶部预留顶置审批区 `<section class="hud-approvals hidden" id="hud-approvals">`（平时隐藏零占位，有本机审批时直接顶置显示）。后续若需增强提醒，优先给 `#hud-approvals` 加呼吸高亮边框、轻提示音或任务栏闪烁，无需引入独立重型置顶弹窗（如 `SDAS123F` 的 `desktop_alert.py`）与现有侧栏重叠。

### 4.2 第三批精简 4 项已合入清单（跳过独立置顶弹窗，不动侧栏 Tab）
以下 4 项已完成合入与回归验证（保留 4.1 节侧栏 `#hud-approvals` 提醒备忘，待后续真遇到高频审批场景再增强提示效果）：
1. **自动 `@LocalPilot`**（参考 `SDAS123F` `fde217a`）：已激活会话每轮自动续挂连接器提及（`bridge_overlay.js`），不重复插入、不影响未激活会话。
2. **后台标签页授权卡秒扫**（参考 `SDAS123F` `680eadd`）：切到后台标签页时绕开定时器节流与隐藏 `rect` 拦截，及时扫出网页确认卡（`consent_detector.js` / `bridge_overlay.js`）。
3. **`connectNative` 持久管道 + 合并轮询**（参考 `SDAS123F` `88f9aba`）：复用持久长连接（60s 空闲断开、断连自动重连并保留 `sendNativeMessage` 降级回退）+ 按 `chatPath` 合并并发 `dashboard.get` 轮询（`api.js` / `background.js` / `bridge_overlay.js`）。
4. **写后校验失败自动回滚 Checkpoint**（已下线）：`project_pipeline` 及其 `rollback_on_verify_fail` 选项已移除。

### 4.3 2026-12-18 同步升级与暂缓 P2 备忘（后续更新顺带提醒）
- **已合入（P0 / P1）**：
  - `32243d1`（P0）：`chrome_pool.py` / `driver.py` 多轮严格会话亲和与防抢占；`cli.py` / `desktop_ui.py` Named Tunnel 断连指数退避重连保活；`extension/src/bridge_overlay.js` 新版 Gemini `@` 菜单（`View all connectors` / `查看所有连接器` 与 `Styles` / `风格` 分区隔离）。
  - `3ece29a`（P1）：`power_pack.py` `project_inspect` 单请求读盘/SHA256 复用缓存；`project_tree.py` 单文件搜索范围与 `permission_scope.py` 安全 Git 参数白名单（同步上游 `7810b18`）；`driver.py` 超长提示词自动转临时 UTF-8 `.txt` 附件兜底。
- **暂缓 P2 待选清单（先不改，后续更新时顺带提及评估）**：
  1. **Codex 协议减噪与临时分支盲审（`codex_rpc.py`）**：`initialize` 传 `optOutNotificationMethods` 降 IPC 噪音、`thread/fork(ephemeral=True)` 复用热缓存开一次性审查分支。**前置条件**：先实测本机 Codex CLI 版本是否支持，并确保不破坏现有看门狗的活跃时间戳刷新逻辑（防安静干重活时误判超时）。
  2. **后台增量 Tree-sitter + SQLite 符号索引（参考 `codeTree`）**：跨语言 `<20ms` 符号/调用链查询与 `git diff` 影响面分析。**前置条件**：仅当后续面对数千文件/多语言超大型仓库且现有 `project_inspect` 明显变慢时再引入，需权衡 Windows 原生依赖打包与分支切换/外部编辑的索引失效维护成本。

### 4.4 2026-12-22 参考项目 `Tookiiiii/win-mcp-guard` (`v0.6.0`, MIT) 采纳与否决备忘
- **参考仓库**：`https://github.com/Tookiiiii/win-mcp-guard`（本机克隆 `E:\job\references\win-mcp-guard`，基准版本 `v0.6.0`），后续同步参考项目时纳入检查列表。
- **已采纳并落地**：
  1. **隧道防僵死与一键热重连（Phase 1-1，`f363651`）**：补齐 Named Tunnel `--protocol http2`、`tunnel_watchdog.py` 日志错误率/静默僵死监测，以及 `desktop_ui.py` 托盘「重连隧道」热重建。
  2. **全出站脱敏盾与动态精确密钥池（Phase 1-2，`f363651`；假密钥测试防误报 `bbb1203`）**：新增 `redactor.py`（按 `state_dir` 动态加载本机精确密钥 + 常见凭证模式），薄挂载到 `raw_log.py`（流式防跨块切断）、`command_runtime.py`、`workspace_memory.py` 及 `permission_engine.py` 出站口。
  3. **`spill:<6位短码>` 长日志安全可读闭环（Phase 2-1，`237e820`）**：新增 `spill_store.py` 绑定连接 `cid`、命令所属 `project` 与文件身份 `(st_dev, st_ino)`，`CommandResult`/`run_checks` 附带 `spill_handle`（保留 `full_log_path`/`full_log_lines` 向后兼容），复用既有 `read_file` 与 `permission_scope.py` 实现零新增 MCP 工具的跨 `state_dir` 安全分页读取。
  4. **ASGI 非 SSE GZip 响应压缩（Phase 2-2，`237e820`）**：新增 `gzip_middleware.py` 挂载于 `service.py`，`>=1KB` 文本/JSON 压缩、`>100KB` 走 `asyncio.to_thread`、`4 MiB` 有界缓冲超限零拷贝透传，严格跳过 SSE、`HEAD`、附件下载与 `206`/`Content-Range`，自动弱化强 `ETag` 并合并 `Vary: Accept-Encoding`。
- **明确未采纳 / 搁置的功能及原因（避免后续重复评估）**：
  1. **托盘/HUD「一键急停」+ 中文急停意图自动升 `steer`（原 Phase 2-2）**：日常使用直接停止当前任务即可覆盖需求，几乎不存在多任务同时失控需全局急停的场景；额外增加全局刹车入口与中文意图拦截属于冗余复杂度。
  2. **`command_policy.py` `$env:` 敏感路径展开拦截（原 Phase 3-1）**：当前 `windows_prefix` 允许字符集本就不含 `$` 与 `%`，携带环境变量的命令已无法走前缀自动放行、必然进入人工审批；叠加 Phase 1 全出站脱敏盾后，纯正则拦截易被 PowerShell 变形绕过且易误伤正常脚本，边际收益过低。
  3. **`windows_shell.py` 启动包装层内联进父进程（原 Phase 3-2）**：单次短命令仅省约 100–200ms，却需将低层 Win32 `CreateProcessW` / `DuplicateHandle` / `StartupInfoEx` 句柄隔离迁入常驻主服务进程，放大并发句柄泄漏与死锁风险，性价比不划算。
  4. **常驻 PowerShell 进程池（`win-mcp-guard` 原版方案）**：会引入跨命令工作目录与环境变量污染，且破坏当前每条命令独立 Windows Job Object 强隔离与整棵进程树清理保障。

### 4.5 2026-12-22 上游巡检机制与 Batch 1–3 同步收口
- **防漏更机制（`03ca469`）**：建立机读水位账本 `docs/upstream_manifest.json` 与巡检脚本 `scripts/check_upstream_sync.py`（强制比对 `synced_commit..origin/<default_branch>`，不再依赖本地旧 HEAD），同步修复分身连接器胶囊后残留 `@` 字符。
- **Batch 1（`54f812f`）**：`file_cards.py` 移除顶层冗余字段与每轮重复说明；新增 `gembridge_ext/scope_instructions.py`（`open_read` + `(st_dev, st_ino)` TOCTOU 校验 + 16KB UTF-8 字节截断 + 512 项 LRU SHA256 去重）；`control_store.py` `Store.tx()` `BEGIN IMMEDIATE` 瞬态锁冲突退避重试（跳过 `GemBridge` TUN 假 IP SSRF，因 `mcp_hub.py` 仅支持 stdio）。
- **Batch 2（`1138423`）**：`command_runtime.py` `command_status` `wait_seconds`（上限 35s）长轮询、单调增量游标、512B 脱敏回看窗口与首尾 UTF-8 多字节边界暂存；新增 `gembridge_ext/git_guard.py` 并全链路接入 `git_tools.py`、`permission_scope.py` 与 `hub_mcp_tools.py`（`git_ship`），拦截嵌套 `.git`、符号链接/Windows 重解析点、越界 `gitdir:`/`commondir` 及 `git init <子目录>`，放行合法外部 linked worktree。
- **Batch 3（`db738b8`）**：从 `extension/src/bridge_overlay.js` 抽离 `mention_injector.js`、`mention_menu.js`、`mention_draft.js`（保持 Quill 基线与 `View all connectors`/`Styles` 分区零回归，完整 re-export 原 13 个公共符号并同步清单与 `build.mjs`），渐进接入上游 `5f7302d` React/Lexical DOM 适配。
- **同日顺手体验修复**：`2f746c5`（AGY 无头写模式自动挂载 `--add-dir <agy-fast/spills>` 解决大文件搜索溢出读取被拒）、`a5ecea0`（取消 `gemini_web` / `gemini_web_2` 用量查询 120s 冷却上限，统一保留 15s 防抖并实时采样每次任务后置用量）。

### 4.6 2026-12-26 上游 8 仓巡检与 Batch 1–2 精选合入
- **Batch 1（轻量稳健性补丁）**：`desktop_ui.py` `_check_wakeup` 补齐 `FileNotFoundError` 静默与 `OSError` 60s 节流告警（采纳 `Gemini-Bridge` `001cca5` 唤醒容错，跳过 `taskbar.py`）；`files.py` `create_upload_url` 补 `example_curl_post` 流式示例（`f53ecdb`）；`mcp_discovery.py` 同步回退版本 `0.13.1`（`GemBridge` `e4b2ff9`）；`extension/src/mention_injector.js` 补齐冷启动无弹窗 `autoChipped` 胶囊识别兜底（借鉴 `gemlatch` `a7f1895`）。
- **Batch 2（文档解析与脱敏盾加固，借鉴 `win-mcp-guard` v0.7.1–v0.9.4）**：`doc_parser.py` 增加 OOXML ZIP 单成员 16 MiB / 累计 64 MiB 解压上限防 ZIP 炸弹、`.docx` 单行单元格上限（64）、`.xlsx` 跳过 `<rPh>` CJK 注音节点并修复无 `r` 属性稀疏列对齐、`.pptx` 按 `presentation.xml` `<p:sldIdLst>` 视觉顺序读取幻灯片；`redactor.py` 补齐 `AIza` Google API Key 脱敏。
- **本轮明确不采纳（已记入 `docs/upstream_manifest.json`）**：`Gemini-Bridge` `8d3cb63`（同会话并发写/执行升审批，双盲评确认需重改权限豁免与 `ai_auto` 回放，暂缓）、`a4f7e43`（CLI Relay）、`f20cfbf`（DWM Mica，无 `desktop_toolbar.py`）、`d99a3c6`（已有 `tunnel_watchdog.py`）；`GemBridge` v0.13.0/v0.13.1 Collab Cockpit/RTK；`SDAS123F` `664a931`；`win-mcp-guard` 其余项；`somebodil` `1c56af6`；`gemini-app2api` 51 提交。
