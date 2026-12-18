# Upstream Sync Manifest (`Gemini-Bridge-Plus`)

本仓库基于以下两个上游版本构建，采用**“核心零侵入 + 外挂独立层”**结构以便后续快速同步任意一方的上游更新：

- **底座（Core）**：`Sword-New-New/Gemini-Bridge` `v0.2.3` (`89716d2`，已于 `f66cf1f` 完成核心与扩展选择性同步)
- **扩展模块与视觉语言（Extensions & UI）**：`mingzi206-gh/GemBridge` `v0.8.0` 基底 + `v0.11.3` 精选补丁（`fc17631` 多文本块合并、`0e54410` SWR 工具缓存刷新、`15f3f29` NTFS 硬链接校验、`72de466` git 参数加固，已于 `7c577a3` 合入；另借鉴 `somebodil-local-mcp` `275495f` 补齐 `project_edit.py` 首个分叉行诊断提示）

## 1. 外挂独立层（上游更新时可整体替换或独立维护）

| 路径 | 来源 / 说明 |
| :--- | :--- |
| `backend/gemini_bridge/gembridge_ext/mcp_discovery.py` | **100% 原样拷贝**自 `GemBridge/gateway/mcp_discovery.py`，更新时直接覆盖 |
| `backend/gemini_bridge/gembridge_ext/mcp_hub.py` | 源自 `GemBridge/gateway/mcp_hub.py`，包含本地运行时补丁。同步时通过 diff/patch 合并上游改动，保留本地补丁 |
| `backend/gemini_bridge/gembridge_ext/config.py` | 极薄兼容层（`resolve_home`、`is_hardlinked_file`、`is_link_or_junction`、`tighten_file_acl`、`redact_secrets`） |
| `backend/gemini_bridge/gembridge_ext/compact.py` | 框架感知测试/构建日志压缩器（移植自 `GemBridge/gateway/verify_and_compact.py`） |
| `backend/gemini_bridge/gembridge_ext/checkpoints.py` | 改前自动文件快照与原子回滚存储（`<state_dir>/checkpoints/`） |
| `backend/gemini_bridge/gembridge_ext/hub_bridge.py` | 将 `McpHub` 与 `CheckpointStore` 接到 `Gemini-Bridge` 的 `PluginContext` 与 `native_host` |
| `desktop_ui_v2/` | 独立宽屏桌面控制台皮肤（`GemBridge` 三主题风格 + `Gemini-Bridge` `pywebview` API）；不修改原版 `extension/src/` |

## 2. `Gemini-Bridge` 核心挂载点与本地修复

同步 `Gemini-Bridge` 新版时需保留以下改动。

1. `backend/gemini_bridge/service.py`：在 `build_app` 中调用 `gembridge_ext.builtin_plugins.get_disabled_builtin_plugins(state)` 决定是否注入多模型协作约定，并在 `register_commands(extensions)` 后调用 `gembridge_ext.hub_bridge.register_extensions(extensions, state)`。
2. `backend/gemini_bridge/native_host.py`：在 `dispatch()` 分发前拦截 `gembridge_ext.hub_bridge.NATIVE_OPS`（`hub.*`、`checkpoints.*`）交由 `handle_native_op` 处理。
3. `backend/gemini_bridge/command_runtime.py`：`CommandResult` 增加可选字段 `compacted`，`run_command` 与 `command_status` 增加可选参数 `compact: bool = False`，调用 `gembridge_ext.compact.compact_command_output`。
4. `backend/gemini_bridge/project_edit.py`：在 `patch_at`、`_patch_batch`、`_write_batch` 实际写盘前调用 `gembridge_ext.checkpoints.record_before_edit(...)`。
5. `backend/gemini_bridge/desktop_ui.py`：`resolve_ui_dir()` 优先加载 `desktop_ui_v2`（设 `GEMINI_BRIDGE_UI_LEGACY=1` 可秒切回原版），宽屏默认窗口尺寸 `1080x740`。
6. `scripts/install.ps1`：`-Desktop` 安装时同步复制 `desktop_ui_v2` 到包目录。
7. `backend/gemini_bridge/permission_engine.py` 中的 `_strip_schema_titles` 保留 `properties` 下的参数名，包括 `ctl_todo` 和 `ctl_report` 的 `title`，同时移除各参数 schema 中用于展示的 `title` 元数据；`outputSchema` 顶层提升 `_owner_messages`（对显式 `additionalProperties != True` 或 `unevaluatedProperties: false` 分支保留内嵌 `_owner_messages`，对无约束宽对象 `dict[str, Any]` 折叠冗余 `anyOf`；`pending` 回执顶层统一约束 `_owner_messages` 类型）；`model_result.py` 扩展 `list_directory` 纳入 `COMPACT_TOOLS`，并在 `apply_patch`/`patch_project_files` 动态注入 `include_diff` 显式 opt-out（执行前剥离，写入守卫/原始审批存储/文件卡片均先消费原始结果，异步审批通过 `approvals.omit_diff` 独立列持久化供 `approval_status` 回放）；`ProtectedMCP.list_tools()` 动态调用 `gembridge_ext.hub_bridge.get_hidden_legacy_tools()` 在 `builtin_project_inspect` 开启时隐藏冗余旧读工具（`read_lines` / `read_project_files` / `search_files`），同时保留 `call_tool` 全量向后兼容。
8. `backend/gemini_bridge/file_cards.py`：`FileCards.publish()` 扩展 `project_inspect` 分支，将 `reads`/`symbols`/`outlines`/`search_hits`/`grep` 中的相对路径拼接 `root` 为绝对路径以生成网页端文件卡片。

## 3. 切换与启动方式

```powershell
# 安装（含桌面伴侣与可选 Web 插件）
pwsh -ExecutionPolicy Bypass -File E:\work\Gemini-Bridge-Plus\scripts\install.ps1 -Desktop -Shortcut

# 启动新版宽屏桌面伴侣
gemini-bridge app

# 如需临时切回原版窄侧边栏界面
$env:GEMINI_BRIDGE_UI_LEGACY = "1"; gemini-bridge app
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
