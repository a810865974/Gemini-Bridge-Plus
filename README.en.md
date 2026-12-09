# Gemini Bridge Plus

[简体中文](README.md) | **English**

> **Upstream Projects & Credits**
>
> This project is a unified distribution combining two open-source MIT-licensed projects (see [`UPSTREAM_SYNC.md`](UPSTREAM_SYNC.md) for isolation boundaries and sync rules):
> - **[Sword-New-New/Gemini-Bridge](https://github.com/Sword-New-New/Gemini-Bridge)** (`v0.1.9`): Core local MCP bridge, zero-HTTP-control-plane security architecture, per-action approval engine, Cloudflare Named Tunnel / `secret-url` direct mode, and Windows Desktop Companion.
> - **[mingzi206-gh/GemBridge](https://github.com/mingzi206-gh/GemBridge)** (`v0.9.5`): Isolated under `backend/gemini_bridge/gembridge_ext/` for local `stdio` MCP Hub (auto-discovery, presets, catalog/direct routing, async long-running jobs), framework-aware test/build log compaction, and automatic pre-mutation file checkpoints & atomic rollback.
>
> Plus-specific additions include the widescreen Desktop Console v2 (`desktop_ui_v2/`, Light / Warm Paper / Dark themes, 5-tab sidebar), a unified collapsible connectivity & environment doctor bar, cross-session workspace progress memory, long command output spill-to-disk, checkpoint conflict detection & `pre-restore` undo snapshots, Git persistence path write protection, Windows extensionless `npx` shim resolution fix, and standalone launcher scripts.

---

Connect Gemini Web and the official Gemini Desktop client to your **Linux or Windows** machine so Gemini can read projects, edit files, inspect Git repos, and run local commands—while you review diffs, approve one action at a time, or stop running commands right from the conversation.

Zero port-forwarding and zero VPS required: works out of the box with a free **Cloudflare Quick Tunnel**, or bring your own reverse proxy / Tailscale Funnel / Cloudflare Named Tunnel via `serve`.

## Paste to Your Local Agent to Install

> Please clone and install https://github.com/a810865974/Gemini-Bridge-Plus. Confirm my OS (on Windows, prefer the standalone widescreen Desktop Companion via `-Desktop -Shortcut`, or build the browser extension if needed) and guide me through setup. Let me pick a test folder, pair with Gemini, and run the connectivity test. Set read permissions to allow and write permissions to ask for the test project. Finally, verify with a new file: confirm it does not exist before approval, and can be read back with the expected content only after I click "Allow once". I will handle login and authorization confirmations myself.

Supports **Linux and Windows**. Optional headless web preview is available on both platforms, and Godot playtesting/recording is verified on Linux. Web screenshots are saved locally alongside console/network diagnostics; if Gemini Web occasionally fails to read an MCP image block directly, attach the saved screenshot file to the chat.

## Key Features

- **Native-Feeling Gemini Web UI**: Injects an isolated Shadow DOM control island and compact approval cards that match Gemini's light and dark themes without breaking page layout. Docks centered at the top on new chats and smoothly settles beneath the prompt box once a conversation starts.
- **Local-First Security Boundary**:
  - All permission changes and approval decisions run **strictly over browser Native Messaging**—no public control port is ever exposed.
  - Approval cards support **Allow once / Allow all / Deny** with collapsible file diffs. Optional `--approval-wait` (`0–45` seconds) lets quick local approvals return the tool result in the same MCP round-trip.
  - **Controlled Command Execution (`run_command` / `command_status` / `stop_command`)**: Prompts by default with highlighted command and working directory. A split approval button switches between **Allow similar (e.g., `npm`)** and **Allow all commands** (auto-disabled for compound or high-risk commands), with background handoff, log tailing, and full child-process tree termination.
  - **Git Persistence Path Write Guard**: Automatically blocks writes to `.git/hooks`, `.git/config`, and `.git/modules/*/hooks` (read access remains unaffected) to prevent accidental or malicious persistence injection.
  - High-risk actions (file deletion, Git push, Linux power control) are gated separately with live visual status indicators.
- **Guardrailed Permission Controls**:
  - Opens to a clean summary (**Ask** / **Auto-allow** plus an independent *Auto-skip web consent* toggle synced across tabs), while granular per-action three-state toggles live inside a collapsed *More Settings* drawer (with one-click revocation of approved command prefixes).
  - Custom exceptions (e.g., auto-allow delete or a specific command prefix) are surfaced directly in the summary so you always know your current risk posture.
  - *Auto-skip web consent* is **off by default** (scoped strictly to your local Bridge connection) and requires explicit confirmation before enabling.
- **Single-Codebase MV3 Extension**: Zero-dependency build outputs packages for both **Firefox** (Mozilla AMO signed `.xpi` on Releases) and **Chrome / Edge / Brave** with minimal permissions (`https://gemini.google.com/*`, `nativeMessaging`, and local `storage`). **Zero telemetry, zero data collection.**
- **Modular Plugin Architecture**: The core stays lean with no browser-engine or game-engine dependencies. Install optional plugins like `plugins/web` (local headless Chromium screenshots & console/network diagnostics) or `plugins/godot` as needed—permission switches appear automatically in *More Settings*.
- **Widescreen Desktop Companion (`desktop_ui_v2/`)**: Run `gemini-bridge app` (or `scripts/launch_plus.ps1` on Windows) for a native window and system tray sharing the local control plane in-process (no extra HTTP control port), featuring Light / Warm Paper / Dark themes, a 5-tab sidebar, `tunnel` / `serve` & Cloudflare Named Tunnel management, default 256-bit `secret-url` direct pairing, and a **unified collapsible connectivity & environment doctor bar** (checks end-to-end tunnel handshake, Python, `cloudflared`, Node/`npx`, Git, and MCP Hub in one click; collapses to a 1-line timestamped summary and expands into a compact 2-column grid with rerun and dismiss controls).
- **Plus Extensions (`gembridge_ext/`)**:
  - **Local `stdio` MCP Hub**: Auto-discovers MCP configs from Cursor / Claude / Codex / Antigravity / VS Code, offers 1-click presets, catalog/direct exposure modes, async long-running jobs, and a Windows extensionless `npx` shim fix (preventing `WinError 193`).
  - **Cross-Session Workspace Memory**: Exposes `workspace_memory_read` and `workspace_memory_update` tools stored per workspace outside project Git under `<state_dir>/workspace_memory/`, organized into fixed sections with built-in secret/token leak rejection.
  - **Automatic Pre-Mutation Checkpoints, Conflict Detection & Undo Guard**: Captures snapshots before edits, checks file hashes before restoring to prevent silently overwriting external edits (`force=False` by default), and creates a `pre-restore` undo snapshot before every restore.
  - **Framework-Aware Log Compaction & Long Output Spill-to-Disk**: Summarizes verbose `pytest`, `unittest`, `go test`, `cargo`, and `tsc/npm` outputs; automatically spills outputs >= 4,000 characters to `<state_dir>/cmd_logs/` (24h auto-cleanup) and attaches `full_log_path` & `full_log_lines` for targeted line reads.

---

## Repository Layout

```text
.
├── extension/          # Cross-browser MV3 extension source & zero-dependency builder
│   ├── src/            # Extension source & standalone UI preview (preview.html)
│   ├── manifest.firefox.json
│   ├── manifest.chromium.json
│   └── build.mjs       # Builds dist/firefox/, dist/chromium/, and release ZIPs
├── backend/            # Local MCP server, approval engine, command runner, CLI & Native Host
│   └── gemini_bridge/
│       └── gembridge_ext/ # Isolated Plus extension layer (MCP Hub, Workspace Memory, Checkpoints, Compaction/Spill, Doctor & Net Probe)
├── desktop_ui_v2/      # Plus widescreen 5-tab Desktop Console (Light / Warm Paper / Dark themes)
├── plugins/
│   ├── web/            # Optional plugin: loopback web preview, interaction, screenshots & diagnostics
│   └── godot/          # Optional plugin: Godot playtesting, recording & runtime inspection
├── scripts/            # Linux / Windows install scripts, standalone launcher (launch_plus.ps1) & check.py
├── skills/
│   └── gemini-bridge-local-code/
│       └── SKILL.md    # Optional lightweight skill template for reliable local-code MCP routing
├── docs/
│   └── PROTOCOL.md     # Native Messaging v1 & plugin extension contract
└── UPSTREAM_SYNC.md    # Upstream sync manifest & core hook inventory
```

---

## Manual Installation

### 0. Get the Local Service

Requires **Python 3.11+**. Clone this repository:

```bash
git clone https://github.com/a810865974/Gemini-Bridge-Plus.git
cd Gemini-Bridge-Plus
```

### 1. Install the Browser Extension

For Chromium-based browsers, extract `gemini-bridge-chromium.zip` from Releases into a permanent folder and load it below. Node.js is only required when building from source:

```bash
node extension/build.mjs
```

Build outputs are written to `dist/`:

- **Chrome / Edge / Brave**:
  1. Open `chrome://extensions` (or `edge://extensions`) and enable **Developer mode**.
  2. Click **Load unpacked** and select the extracted folder (or `dist/chromium/` when building from source).
  3. Copy the **Extension ID** shown on the card for the next step.
- **Firefox**:
  - Daily use: Download the Mozilla-signed `.xpi` from Releases and drag it into Firefox to install.
  - Development: Run `web-ext run --source-dir dist/firefox --start-url https://gemini.google.com/app`.

### 2. Install the Local Service & Register Native Messaging

On **Windows**, run in a regular (non-elevated) user PowerShell so Edge or Firefox reads the same user profile. Omit `-ChromeId` for Firefox; append `-Web` for local web screenshot support:

```powershell
pwsh -ExecutionPolicy Bypass -File .\scripts\install.ps1 -ChromeId <EXTENSION_ID>

# For the official Windows Gemini desktop client (no browser extension required),
# install the standalone desktop companion and create a desktop shortcut:
pwsh -ExecutionPolicy Bypass -File .\scripts\install.ps1 -Desktop -Shortcut
```

Open a new terminal after installation. On **Linux**:

```bash
# Firefox (or base installation)
bash scripts/install.sh

# Chrome / Edge / Brave (pass one or more --chrome-id flags):
bash scripts/install.sh --chrome-id <EXTENSION_ID>

# Optional: install local headless web preview & screenshot plugin
bash scripts/install.sh --web

# Optional: install Godot engine plugin (combinable with --web)
bash scripts/install.sh --godot
```

### 3. Register a Project & Connect to Gemini

```bash
# Register a local project directory (optionally pass --tasks-file for preset tasks)
gemini-bridge add /path/to/your-project

# Start the local MCP service + free Cloudflare Quick Tunnel (requires cloudflared)
gemini-bridge tunnel
```

On Windows, register projects with e.g. `gemini-bridge add "D:\MyProject"`. Quick Tunnel URLs change on restart and require reconnecting in Gemini.

Paste the printed `/mcp` HTTPS URL into Gemini's Custom Connected App (MCP) settings. On first pairing, run `gemini-bridge approve <PAIRING_CODE>` in your terminal to authorize locally, then refresh Gemini—the control island turns green when connected.

> **Bring your own gateway**: Prefer your own HTTPS reverse proxy, Tailscale Funnel, or loopback-only setup? Use `gemini-bridge serve --origin https://your-domain.example`. For a fixed Cloudflare domain, pass `--tunnel-token <TOKEN> --origin https://your-domain.example` to `tunnel` or `app` (prefer setting `GEMINI_BRIDGE_TUNNEL_TOKEN` via environment variable).
> For the official Windows desktop client, launch `gemini-bridge app` (or the desktop shortcut / `scripts/launch_plus.ps1`) to manage `tunnel`/`serve`, optionally enable *Secret-URL mode* (no browser OAuth redirect), copy the MCP URL, and run the one-click connectivity & environment check. Never sync your local state directory to cloud drives. See [backend/README.md](backend/README.md) for full CLI and test documentation.

### 4. Activate & Verify in a New Chat

To save context, Gemini Web does not automatically attach custom MCP connectors to new chats:

1. **Click "Activate" on the control island** (or type `@` in the prompt box and select your local connection). The extension mounts the official MCP chip while preserving any text you already typed.
2. **Send a quick check**: Ask Gemini to inspect your default local project status, then test a write action to confirm the local approval card pops up as expected.

> **Tool Guidance & Optional Skill**: The MCP server includes built-in bilingual tool instructions that steer Gemini to inspect, patch, and verify local projects safely. For even more consistent workflows, see the optional skill template in [skills/gemini-bridge-local-code/SKILL.md](skills/gemini-bridge-local-code/SKILL.md).

---

## Standalone Frontend Preview (No Backend Required)

Preview all extension UI states (generic core, Godot plugin, first-run onboarding, high-risk approval cards, save conflicts) directly in any browser:

```bash
python3 -m http.server 18765 --bind 127.0.0.1 --directory extension/src
# Open http://127.0.0.1:18765/preview.html
```

---

## Windows Window Screenshots

On an interactive Windows desktop, `list_windows` enumerates visible, non-minimized top-level windows (title, process basename, dimensions, and `unique_title`) using the selected project's `read` permission, and `window_screenshot` captures a single unique window by exact title in an isolated subprocess (8s timeout with one retry). Captures also reuse the selected project's `read` permission, protect against window swaps via `window_identity`, and return a `screenshot_path` plus a 15-minute connection-scoped download ticket that can be passed directly to `read_image` without copying files into your project. Some protected or hardware-accelerated windows may not render.

## Optional Plugins (Web Preview / Godot)

The core ships without browser-engine or game-engine dependencies. Enable plugins on demand:

- **Web Preview & Screenshots (`plugins/web`)**: Install with `--web` to enable `web_screenshot`, `web_open`, `web_interact`, and `web_close`. Runs a sandboxed headless Chromium restricted strictly to same-origin local loopback URLs (blocking cross-port, external, and `file://` navigation), returning crisp WebP screenshots plus console, page, and network errors. See [plugins/web/README.md](plugins/web/README.md).
- **Godot Playtesting & Inspection (`plugins/godot`)**: Install with `--godot` to launch isolated Godot sessions, send bounded input sequences, capture screenshots/clips, and inspect runtime state. See [plugins/godot/README.md](plugins/godot/README.md).

After installing a plugin and restarting `gemini-bridge`, its three-state permission switch appears automatically under *More Settings*.

---

## Compliance & Disclaimer

- **Independent Open-Source Project**: Gemini Bridge Plus is an independent community project not affiliated with, sponsored by, or endorsed by Google LLC. All product names and trademarks belong to their respective owners.
- **Standard Official Protocol**: Tool calls use Google's official Custom Connected Apps (remote MCP) protocol. Gemini Bridge **does not reverse-engineer private web APIs, bypass paywalls or authentication, or automate unattended bulk requests**. The in-page island is strictly a local control and approval UI; activation is user-initiated and never sends messages on your behalf.
- **Platform Policy Boundaries**:
  - Gemini Bridge does not bundle autonomous agent-to-agent dispatch adapters, aligning with Google's [Connected Apps Policy](https://developers.google.com/connected-apps/connected-apps-policy).
  - *Auto-skip web consent* is **off by default** (linked when enabling *Auto-allow*), scoped only to your local Bridge connection, while all local writes, deletes, and commands remain governed by Bridge's local permission engine.
  - We recommend setting your connector to **Always allow** via Gemini's *More → Customize* menu first. Automatically skipping platform consent prompts may violate Google's [Connected Apps Policy](https://developers.google.com/connected-apps/connected-apps-policy) or [Gemini Guidelines](https://support.google.com/gemini/answer/18481641) and could result in service restrictions—enabling it is your informed choice and responsibility.
- **Local Security & Responsibility**:
  - `run_command` executes under your OS user account and, when permitted, can access local resources outside registered projects. Always work under Git version control and use per-session *Read-only* or *Ask* restrictions as needed.
  - Protect your local state directory, pairing credentials, secret URLs, and Named Tunnel tokens—never sync them to public cloud storage or commit them to Git.
  - Provided "AS IS" under the [MIT License](LICENSE). The authors are not liable for data loss, system changes, or third-party account restrictions resulting from use or misconfiguration.

## Protocol & License

- Native Messaging v1 and plugin contracts: [docs/PROTOCOL.md](docs/PROTOCOL.md).
- License: [MIT License](LICENSE).

## Verification

From the repository root (with backend Python dependencies and Node.js installed), run `python scripts/check.py`, or run the Plus desktop and extension test suites directly:

```bash
python -m unittest discover -s backend/tests -p "test_desktop.py"
python -m unittest discover -s backend/tests -p "test_gembridge_ext.py"
```
