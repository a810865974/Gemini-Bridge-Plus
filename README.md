# Gemini Bridge Plus

**简体中文** | [English](README.en.md)

> **上游项目与致谢（Upstream Credits）**
>
> 本项目整合了以下两个 MIT 开源项目的核心能力，所有扩展变更均做目录隔离以便持续同步（详见 [`UPSTREAM_SYNC.md`](UPSTREAM_SYNC.md)）：
> - **[Sword-New-New/Gemini-Bridge](https://github.com/Sword-New-New/Gemini-Bridge)**（`v0.1.9`）：提供本机 MCP 核心、零 HTTP 控制面安全边界、逐次 Diff 审批引擎、Cloudflare Named Tunnel / 256 位私密网址免配对码直连，以及桌面审批伴侣底座。
> - **[mingzi206-gh/GemBridge](https://github.com/mingzi206-gh/GemBridge)**（`v0.9.5`）：独立隔离于 `backend/gemini_bridge/gembridge_ext/`，提供本机 `stdio` MCP 聚合中心（自动扫描、一键预设、目录/直出切换、异步长任务）、测试/构建日志压缩，以及改前自动快照与原子回滚。
>
> Plus 整合版在此基础上新增了宽屏 5 标签桌面控制台（`desktop_ui_v2/`，支持浅色 / 暖纸 / 深色三主题）、一键端到端连通性与环境自检折叠诊断条、跨会话工作区进度记忆、长命令输出自动落盘、快照回滚冲突检测与撤销快照、Git 持久化路径写入防护、Windows 无后缀 `npx` 兼容修复与独立启动脚本。

---

让 Gemini 网页与官方 Gemini 桌面客户端在你的 **Linux 或 Windows** 电脑上读项目、改文件和运行命令。你可以在对话中查看改动、批准一次，或停止正在运行的本机命令。

## 复制给本机 Agent 安装

> 请帮我克隆并安装 https://github.com/a810865974/Gemini-Bridge-Plus 。确认我的操作系统（Windows 推荐使用带宽屏控制台的独立桌面审批伴侣 `-Desktop -Shortcut`，或按需构建浏览器扩展），帮我完成安装。让我选择一个测试目录，带我完成 Gemini 配对与连通性测试。把测试项目的读取设为允许、写入设为每次询问。最后用一个新文件验证：批准前文件不存在，点「允许一次」后才能读回预期内容。登录和授权确认由我自己完成。

支持 **Linux 和 Windows**。网页预览可选安装，Godot 试玩与录制在 Linux 上验证。网页截图可保存并返回诊断信息；实测中 Gemini 网页有时无法识别 MCP 返回的图片内容，此时可以把保存的图片直接附到对话。

## 核心特性

- **原生融入 Gemini 网页界面**：通过隔离的 Shadow DOM 提供轻盈灵动岛控制台与紧凑审批卡片，风格贴合 Gemini 深/浅色界面，不破坏网页原布局；首页/新对话自动停泊于页面顶部居中，进入对话后通过实时弹簧物理平滑落至输入框下方，不遮挡会话流与系统菜单。
- **逐次可控的本机安全边界**：
  - 所有权限策略变更与审批决定均**仅经由浏览器本机原生通信（Native Messaging）**执行，绝不暴露公网控制端口；
  - 审批卡片支持 **允许一次 / 允许全部 / 拒绝** 三直点决策，改动 Diff 默认收起、按需展开；支持可选 `--approval-wait` 短时等待（`0–45` 秒），手动点允许后当次即可直出结果；
  - **内置可控命令行执行（`run_command` / `command_status` / `stop_command`）**：默认逐条弹窗审批，高亮显示命令与目录，中间分裂放行按钮可一键切换 **「允许同类（如 `npm`）」↔「允许所有命令」**（复合或高危命令自动禁用同类放行），支持超时转后台、日志追踪与中断清理整棵子进程树；
  - **Git 持久化路径写入防护**：底层写入校验自动拦截对 `.git/hooks`、`.git/config`、`.git/modules/*/hooks` 的写入操作（只读不受影响），防止误改或注入持久化脚本；
  - 高危操作（删除文件、Git 推送、电源控制）独立管控，待确认审批卡与 MCP 工具执行期间均带钴蓝（高危珊瑚红）旋转流光光晕实时反馈。
- **防误触的简洁权限模式**：
  - 每次打开权限设置默认仅显示摘要（**审批** / **自动放行（完全放开）** + 独立的「自动跳过网页权限确认」开关，跨标签页自动同步），细粒度三态控制收纳在默认折叠的「更多设置」中（已放行的同类命令前缀支持一键撤销）；
  - 若高危操作、命令行、预设任务或插件存在自定义例外，摘要区会显式标出（如 `自定义 · 删除自动放行`、`自定义 · npm 命令自动放行`），避免误判当前风险状态；
  - 「自动跳过网页权限确认」**默认关闭**（仅作用于当前本机连接，不影响其他云端应用；开启「完全放开」时会联动开启）。手动开启该开关或「完全放开」均需阅读风险提示并勾选确认。
- **一码双端浏览器扩展**：同一份前端源码零依赖构建出 **Firefox** 与 **Chrome / Edge / Brave** 双端 MV3 扩展包（附备用侧栏），权限最小化（仅限 `https://gemini.google.com/*`、`nativeMessaging` 与扩展私有 `storage`），**零遥测、零数据收集**。
- **插件化架构（通用核心 + 可选扩展）**：未安装领域插件时核心保持极简通用；安装如 `plugins/web`（本机无头 Chromium 网页截图与报错诊断）或 `plugins/godot` 等可选插件后，后端自动上报插件权限分组，前端「更多设置」动态呈现对应开关。
- **独立桌面审批伴侣（Plus 宽屏控制台 `desktop_ui_v2/`）**：运行 `gemini-bridge app`（或 Windows 下的 `scripts/launch_plus.ps1`）启动原生窗口与系统托盘（同进程复用本机控制面、不额外暴露 HTTP 控制端口），提供浅色 / 暖纸 / 深色三主题与 5 标签侧栏，支持界面内静默启停 `tunnel` / `serve`、Cloudflare Named Tunnel 固定域名、默认 256 位私密网址直连（免配对码与浏览器跳转），以及**一体化连通性与环境自检折叠诊断条**（一键检测公网隧道端到端握手、Python、`cloudflared`、Node/`npx`、Git 与 MCP Hub 状态，折叠态单行展示耗时与检测时间，展开态 2 列紧凑查看明细并支持一键重测与关闭）。
- **Plus 扩展能力（`gembridge_ext/`）**：
  - **本地 `stdio` MCP 聚合中心（MCP Hub）**：自动扫描本机 Cursor / Claude / Codex / Antigravity / VS Code 的 MCP 配置，提供常用预设一键添加、目录/直出模式切换、异步长任务管理，并内置 Windows 无后缀 `npx` 兼容修复（防 `WinError 193`）。
  - **跨会话工作区进度记忆**：新增 `workspace_memory_read` / `workspace_memory_update` 工具，按项目隔离存放在本机状态目录 `<state_dir>/workspace_memory/`（不进入项目 Git 仓库），分栏保存目标、已定决策、已改文件、下一步与未决问题，并内置密钥/令牌写入拦截。
  - **改前自动快照、冲突检测与安全回滚（Checkpoints）**：每次通过补丁或写入修改代码前自动留存快照；回滚前自动比对磁盘哈希，若检测到外部改动默认拒绝覆盖并提示确认；每次回滚前自动生成 `pre-restore` 撤销快照，防误回滚。
  - **测试/构建日志压缩与长日志自动落盘**：智能压缩 `pytest`、`unittest`、`go test`、`cargo`、`tsc/npm` 输出；命令输出达到 4,000 字符时自动完整落盘至 `<state_dir>/cmd_logs/`（24 小时自动清理），并在结果中返回 `full_log_path` 与 `full_log_lines` 供按行查阅。

---

## 仓库结构

```text
.
├── extension/          # 一码双端浏览器扩展源码与零依赖构建器
│   ├── src/            # 扩展源码与本地交互预览页（preview.html）
│   ├── manifest.firefox.json
│   ├── manifest.chromium.json
│   └── build.mjs       # 构建 dist/firefox/、dist/chromium/ 及 zip 发布包
├── backend/            # 通用本机 MCP 服务、权限审批引擎、命令行运行器、CLI 与跨浏览器 Native Host
│   └── gemini_bridge/
│       └── gembridge_ext/ # 独立隔离的 Plus 扩展层（MCP Hub、工作区记忆、改前快照、日志压缩/落盘、连通与环境自检）
├── desktop_ui_v2/      # Plus 宽屏 5 标签桌面控制台（浅色 / 暖纸 / 深色三主题）
├── plugins/
│   ├── web/            # 可选插件包：本机回环 Web 预览、交互、截图与报错诊断（按需安装）
│   └── godot/          # 可选插件包：Godot 试玩、录屏与运行时诊断（按需安装）
├── scripts/            # Linux / Windows 安装脚本、独立启动脚本（launch_plus.ps1）与验证脚本
├── skills/
│   └── gemini-bridge-local-code/
│       └── SKILL.md    # 可选轻量 Skill 模板：帮助助手在新会话里更稳定触发本机代码 MCP
├── docs/
│   └── PROTOCOL.md     # 前后端 Native Messaging v1 与插件扩展契约
└── UPSTREAM_SYNC.md    # 上游同步清单与核心 Hook 说明
```

---

## 手动安装

### 0. 获取本机助手

需要 Python 3.11 或更新版本，直接克隆本仓库：

```bash
git clone https://github.com/a810865974/Gemini-Bridge-Plus.git
cd Gemini-Bridge-Plus
```

### 1. 安装浏览器扩展

Chromium 用户把发布页的 `gemini-bridge-chromium.zip` 解压到固定目录，按下面的步骤加载它。用源码自行构建时才需要 Node.js：

```bash
node extension/build.mjs
```

构建产物会生成在 `dist/` 目录：

- **Chrome / Edge / Brave**：
  1. 打开 `chrome://extensions`（或 `edge://extensions`），开启右上角「开发者模式」；
  2. 点击「加载已解压的扩展程序」，选择刚解压的目录（自行构建时选 `dist/chromium/`）；
  3. 记下扩展卡片上的 **扩展 ID**，下一步注册本机通信时会用到。
- **Firefox**：
  - 日常安装：直接下载发布页的 Mozilla 签名开源版 `.xpi`，拖入 Firefox 并确认添加；普通扩展 ZIP 供构建和验证使用。
  - 开发体验：运行 `web-ext run --source-dir dist/firefox --start-url https://gemini.google.com/app`。

### 2. 安装本机服务并注册浏览器

Windows 请在日常登录的普通用户 PowerShell 中执行，确保 Edge 或 Firefox 能读取同一用户的配置。Firefox 可省略 `-ChromeId`，需要网页截图时追加 `-Web`。

```powershell
pwsh -ExecutionPolicy Bypass -File .\scripts\install.ps1 -ChromeId <扩展ID>

# 若配合官方 Windows Gemini 桌面客户端使用（无需浏览器扩展），推荐安装独立桌面审批伴侣并创建桌面快捷方式：
pwsh -ExecutionPolicy Bypass -File .\scripts\install.ps1 -Desktop -Shortcut
```

安装结束后新开一个终端。Linux 使用以下命令：

```bash
# Firefox（或通用安装）
bash scripts/install.sh

# 若使用 Chrome / Edge / Brave，传入扩展详情页显示的扩展 ID（可重复传入多个）：
bash scripts/install.sh --chrome-id <你的扩展ID>

# 如需顺带安装可选的本机 Web 预览与截图插件，追加 --web：
bash scripts/install.sh --web

# 如需顺带安装可选的 Godot 游戏引擎插件，追加 --godot（可与 --web 组合使用）：
bash scripts/install.sh --godot
```

### 3. 添加项目并接入 Gemini 网页

```bash
# 登记允许 Gemini 访问的项目目录（可选 --tasks-file 配置预设任务）
gemini-bridge add /path/to/your-project

# 一键同时启动本机服务与免费 Cloudflare HTTPS 隧道（需本机安装 cloudflared）
gemini-bridge tunnel
```

Windows 登记项目时可用 `gemini-bridge add "D:\我的项目"`。临时隧道重启后地址可能变化，需要在 Gemini 重新连接。

将终端打印的 `/mcp` HTTPS 地址填入 Gemini 网页端的 MCP 连接配置，首次配对时按提示在终端执行一次 `gemini-bridge approve <配对码>` 完成本机确认；刷新 Gemini 页面后浮岛控制条自动亮绿灯即可使用。

> 如你有自己的 HTTPS 反向代理或仅需纯回环监听，可改用 `gemini-bridge serve --origin https://your-domain.example`；如需固定公网域名，可在 `tunnel` / `app` 传入 `--tunnel-token <TOKEN> --origin https://your-domain.example`。
> 使用官方桌面客户端时，可直接运行 `gemini-bridge app`（或双击桌面快捷方式 / 运行 `scripts/launch_plus.ps1`）打开独立审批伴侣（目前主要面向 Windows，Linux 仍推荐浏览器扩展），在界面内静默启停 `tunnel` / `serve`、按需勾选「兼容客户端授权（私密网址，免浏览器跳转）」、一键复制 MCP 网址并点击「测试连通性」验证隧道与环境。请注意不要将本机状态目录同步到网盘，Named Tunnel 令牌建议优先通过 `GEMINI_BRIDGE_TUNNEL_TOKEN` 环境变量传入；更多命令行与回归测试说明详见 [backend/README.md](backend/README.md)。

### 4. 在新对话中一键激活与验证

Gemini 网页端为了节省上下文，新开对话时默认不会自动挂载第三方自定义 MCP。装好并连上后，直接按下面两步即可开始用：

1. **点击灵动岛的「激活工具」按钮**（或在输入框输入 `@` 选中你配对的本机连接）：扩展会自动在当前输入框开头挂载官方 MCP 绑定芯片（若已输入文字会自动保留，不重复插入）。如果配对时起了自定义名字，扩展会在 `@` 菜单中自动识别或弹出一次选择并记住，也可随时在「设置 → 更多设置」中修改。
2. **发一句验证指令**：例如「查一下当前默认本机项目目录的状态」，确认能正常读取文件，再试一次写文件确认审批卡片正常弹出。

> **工具说明与可选规范**：MCP 服务端已内置中英文工具说明，会话挂载工具后会引导模型优先操作本机项目目录并按顺序使用只读探查、补丁编辑与审批查询；如果你还希望固定模型的代码协作习惯，可按需参考可选规范模板 [skills/gemini-bridge-local-code/SKILL.md](skills/gemini-bridge-local-code/SKILL.md)（用于规范调用顺序，不替代新会话的激活挂载）。

---

## 本地无后端预览（开发与设计验收）

无需安装本机服务即可在普通浏览器中体验全部界面状态（含无插件通用核心、已装 Godot 插件、首次未安装引导、高危审批、保存冲突等场景）：

```bash
python3 -m http.server 18765 --bind 127.0.0.1 --directory extension/src
# 浏览器打开 http://127.0.0.1:18765/preview.html
```

---

## Windows 窗口截图

在 Windows 交互式桌面上，`list_windows` 会按所选项目的读取权限列出当前可见且未最小化的顶层窗口（含精确标题、进程名、尺寸及 `unique_title` 标记），便于随后调用 `window_screenshot` 按完整标题截取单个窗口。同名窗口需先消除歧义。截图同样遵循所选项目的读取权限。需要审批时，通过 `approval_status` 获取结果。工具返回截图路径和 15 分钟内可用的一次性下载链接。将返回的 `screenshot_path` 直接传给 `read_image` 即可读取截图缓存，读取仍受原项目权限限制。某些应用或受保护内容可能无法正常渲染。

## 可选插件（Web 预览 / Godot 扩展）

核心不包含任何浏览器引擎或游戏引擎依赖，可按需通过安装脚本组合启用：

- **Web 预览与截图（`plugins/web`）**：运行 `bash scripts/install.sh --web`，提供 `web_screenshot` / `web_open` / `web_interact` / `web_close`。底层使用独立沙盒无头 Chromium，严格限定同源本机回环地址（拦截跨端口、外网与 `file://` 跳转），一次返回高清 WebP 截图与 Console/页面/网络报错；详见 [plugins/web/README.md](plugins/web/README.md)。
- **Godot 试玩与诊断（`plugins/godot`）**：运行 `bash scripts/install.sh --godot`，支持在隔离窗口中试玩、截屏、录动图与只读场景诊断；详见 [plugins/godot/README.md](plugins/godot/README.md)。

安装并重启 `gemini-bridge serve` / `tunnel` 后，权限设置的「更多设置」中会自动出现对应插件的三态开关。

---

## 合规边界与免责声明

- **独立开源项目**：Gemini Bridge Plus 是独立的社区开源整合项目，与 Google LLC 无隶属、赞助或官方背书关系。文中提及的产品名称与商标均归各自权利人所有。
- **基于官方标准协议**：本项目的工具调用链路基于 Google 官方支持的 Custom Connected Apps（标准远程 MCP 协议），**不逆向网页私有接口、不绕过付费墙或账号鉴权、不提供无人值守批量请求能力**。页内灵动岛仅作为本地辅助控制台与审批界面，激活挂载由用户主动点击且不会代发消息。
- **平台政策收口**：
  - 本项目不内置第三方自主 Agent 跨代理派单适配器，遵循 Google [Connected Apps 政策](https://developers.google.com/connected-apps/connected-apps-policy) 关于 Agent-to-agent integrations 的边界要求。
  - 扩展内置的「自动跳过网页权限确认」**默认关闭**（开启「完全放开」时会联动开启），仅针对当前本机连接的确认卡（含运行命令/脚本确认卡），其他云端应用仍保留网页确认，且本机写入、删除与命令执行仍受 Bridge 权限系统约束。
  - 建议优先在 Gemini「更多 → 自定义」中将自己注册的工具设为「始终允许（Always allow）」，可显著降低确认卡片的弹出概率。自动跳过平台确认可能违反 Google 的 [Connected Apps 政策](https://developers.google.com/connected-apps/connected-apps-policy) 或 [Gemini 使用准则](https://support.google.com/gemini/answer/18481641) 并导致服务使用受限，是否开启由用户知情自选并自行承担相关风险。
- **本机安全与使用责任**：
  - 本机命令执行（`run_command`）运行在当前操作系统账号权限下，一旦放开可能访问已登记项目外的本机资源；建议始终在 Git 版本控制下使用，并按需开启「仅只读」或「每次询问」会话收紧模式。
  - 请妥善保管本机状态目录、配对凭据、私密直连网址与 Named Tunnel 令牌，切勿同步至公开网盘或提交到代码仓库。
  - 本软件基于 [MIT License](LICENSE) 按“现状（AS IS）”开源提供，作者不对因使用或误配置本项目导致的数据损失、系统变更或第三方平台账号限制承担责任。

## 协议与安全

- 前后端 Native Messaging v1 协议与插件扩展点详见 [docs/PROTOCOL.md](docs/PROTOCOL.md)。
- 开源协议：[MIT License](LICENSE)。

## 测试与验证

在仓库根目录、已安装后端依赖的 Python 环境中运行 `python scripts/check.py`（需要 Node.js），或单独运行 Plus 桌面与扩展回归测试：

```bash
python -m unittest discover -s backend/tests -p "test_desktop.py"
python -m unittest discover -s backend/tests -p "test_gembridge_ext.py"
```
