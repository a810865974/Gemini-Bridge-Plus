# Upstream Sync Manifest (`Gemini-Bridge-Plus`)

本仓库基于以下两个上游版本构建，采用**“核心零侵入 + 外挂独立层”**结构以便后续快速同步任意一方的上游更新：

- **底座（Core）**：`Sword-New-New/Gemini-Bridge` `v0.2.3` (`89716d2`)
- **扩展模块与视觉语言（Extensions & UI）**：`mingzi206-gh/GemBridge` `v0.8.0`

## 1. 外挂独立层（上游更新时可整体替换或独立维护）

| 路径 | 来源 / 说明 |
| :--- | :--- |
| `backend/gemini_bridge/gembridge_ext/mcp_discovery.py` | **100% 原样拷贝**自 `GemBridge/gateway/mcp_discovery.py`，更新时直接覆盖 |
| `backend/gemini_bridge/gembridge_ext/mcp_hub.py` | 源自 `GemBridge/gateway/mcp_hub.py`，包含本地运行时补丁。同步时通过 diff/patch 合并上游改动，保留本地补丁 |
| `backend/gemini_bridge/gembridge_ext/config.py` | 4 函数极薄兼容层（`resolve_home`、`is_link_or_junction`、`tighten_file_acl`、`redact_secrets`） |
| `backend/gemini_bridge/gembridge_ext/compact.py` | 框架感知测试/构建日志压缩器（移植自 `GemBridge/gateway/verify_and_compact.py`） |
| `backend/gemini_bridge/gembridge_ext/checkpoints.py` | 改前自动文件快照与原子回滚存储（`<state_dir>/checkpoints/`） |
| `backend/gemini_bridge/gembridge_ext/hub_bridge.py` | 将 `McpHub` 与 `CheckpointStore` 接到 `Gemini-Bridge` 的 `PluginContext` 与 `native_host` |
| `desktop_ui_v2/` | 独立宽屏桌面控制台皮肤（`GemBridge` 三主题风格 + `Gemini-Bridge` `pywebview` API）；不修改原版 `extension/src/` |

## 2. `Gemini-Bridge` 核心挂载点与本地修复

同步 `Gemini-Bridge` 新版时需保留以下改动。

1. `backend/gemini_bridge/service.py`：在 `register_commands(extensions)` 后调用 `gembridge_ext.hub_bridge.register_extensions(extensions, state)`。
2. `backend/gemini_bridge/native_host.py`：在 `dispatch()` 分发前拦截 `gembridge_ext.hub_bridge.NATIVE_OPS`（`hub.*`、`checkpoints.*`）交由 `handle_native_op` 处理。
3. `backend/gemini_bridge/command_runtime.py`：`CommandResult` 增加可选字段 `compacted`，`run_command` 与 `command_status` 增加可选参数 `compact: bool = False`，调用 `gembridge_ext.compact.compact_command_output`。
4. `backend/gemini_bridge/project_edit.py`：在 `patch_at`、`_patch_batch`、`_write_batch` 实际写盘前调用 `gembridge_ext.checkpoints.record_before_edit(...)`。
5. `backend/gemini_bridge/desktop_ui.py`：`resolve_ui_dir()` 优先加载 `desktop_ui_v2`（设 `GEMINI_BRIDGE_UI_LEGACY=1` 可秒切回原版），宽屏默认窗口尺寸 `1080x740`。
6. `scripts/install.ps1`：`-Desktop` 安装时同步复制 `desktop_ui_v2` 到包目录。
7. `backend/gemini_bridge/permission_engine.py` 中的 `_strip_schema_titles` 保留 `properties` 下的参数名，包括 `ctl_todo` 和 `ctl_report` 的 `title`，同时移除各参数 schema 中用于展示的 `title` 元数据。

## 3. 切换与启动方式

```powershell
# 安装（含桌面伴侣与可选 Web 插件）
pwsh -ExecutionPolicy Bypass -File E:\work\Gemini-Bridge-Plus\scripts\install.ps1 -Desktop -Shortcut

# 启动新版宽屏桌面伴侣
gemini-bridge app

# 如需临时切回原版窄侧边栏界面
$env:GEMINI_BRIDGE_UI_LEGACY = "1"; gemini-bridge app
```
