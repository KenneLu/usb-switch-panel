# USB Switch Panel (v1.1.0)

[中文文档](README.zh-CN.md) | [User Guide](docs/en/help.md) | [MCP Setup Guide](docs/en/setup.md) | [Changelog](CHANGELOG.md)

**USB Switch Panel** (`usb-switch-panel`) is a Windows system-tray USB switch control panel with a built-in **Streamable HTTP MCP** server, **VM SSH reverse tunnel** manager, extensible hardware driver layer, and built-in bilingual help.

## Core Capabilities

- **Unified Switch Control & On-Demand Serial I/O**: Opens the serial port only during active commands and releases it immediately after each transaction, synchronizing live state across the tray icon, quick control panel, local Windows MCP clients, and Linux VM clients.
- **Extensible Hardware Driver Layer (`src/drivers/`)**: Protocol-agnostic `SwitchDriver` abstraction. Ships with hardened `serial_ch340_4b` (9600 8N1 4-byte frame, zero `FlushFileBuffers`, isolated short-lived worker process with 5-second hard wall-clock timeout and PID create-time verification against OS PID reuse) plus an offline `mock` driver for CI and tests.
- **Built-in Streamable HTTP MCP Server**: Can be toggled on or off in Settings; listens strictly on `127.0.0.1:23380` (configurable) with `Host` / `Origin` / `Content-Type` / 1 MiB body security guards, optional Bearer Token authentication stored separately in `mcp.token`, `/healthz` endpoint, and 7 switch tools (`switch_get_policy`, `switch_list_devices`, `switch_status`, `switch_on`, `switch_off`, `switch_toggle`, `switch_cycle`).
- **VM SSH Reverse Tunneling**: Powered by `template.tunnel_kit` and `template.tunnel_ui` on the Windows OpenSSH toolchain, supports one-click host discovery and import from `~/.ssh/config` (with parallel passwordless reachability testing), `~/.ssh` / OpenSSH Agent key discovery, probe-first auto-adoption, three-tier health probing, exponential backoff recovery, and exact argument-level bounded process stop (default `127.0.0.1:22380`).
- **MCP-Only Safety Guards & Concurrency Lock**: Non-blocking per-resource locking (concurrent writes fail fast with `BUSY`, while reads return safe cached snapshots), plus MCP-only 2-second status cache coalescing, 5-second minimum interval, 10-second minimum off-to-on interval, 20 ops / 10-minute sliding-window rate limit (with dual-quota pre-check before `switch_cycle`), persistent `switch_state.json`, and one-click restore defaults in Settings. Manual desktop panel and tray actions are exempt from rate/interval limits and never consume MCP quota.
- **Complete Tray Tooling**: Single-instance silent handoff, Windows startup toggle, built-in dual-tab Help window (User Guide + MCP & VM Tunnel Setup), bilingual UI (Chinese / English), four-layer temp-directory hygiene, crash logs under `logs/crash/`, and three-stage GitHub Releases self-update with SHA-256 verification.

## Installation & Usage

### Packaged Executable (Recommended for End Users)

1. Download `usb-switch-panel-<version>-windows-x64.zip` from GitHub Releases and verify its `.sha256` checksum.
2. Extract the stable `usb-switch-panel/` folder to any permanent location and run `usb-switch-panel.exe` (no Python installation required).
3. Closing the quick panel hides it to the system tray; use the tray menu **Quit** or `usb-switch-panel.exe --quit` to exit cleanly.

Useful CLI flags:

- `usb-switch-panel.exe --minimized` — start silently in the system tray without opening the panel window
- `usb-switch-panel.exe --quit` — gracefully request the running instance to exit (preserves active VM tunnels)
- `usb-switch-panel.exe --version` — print version

### Running from Source (Developers)

```bash
git clone --recurse-submodules https://github.com/KenneLu/usb-switch-panel.git
cd usb-switch-panel
pip install -r requirements.txt
python src/main.py
```

## Directory Layout & Data Boundaries

- `src/` — application source code (`src/template/` is the pinned `diy-tool-kit` submodule)
- `locales/` — bilingual UI string tables (`zh.json`, `en.json`)
- `resources/` — static pre-rendered tray state icon frames (`resources/icons/<state>/<size>.png`)
- `docs/` — bilingual user integration guides (`docs/zh/`, `docs/en/`)
- `scripts/` — local build and factory release-config generation scripts
- `tests/` — offline unit tests and temp-directory leak gate wrappers

User data is always stored outside the installation directory:

- Configuration & state: `%LOCALAPPDATA%\usb-switch-panel\config.json`, `switch_state.json`, `runtime.json`
- Optional Bearer Token: `%LOCALAPPDATA%\usb-switch-panel\mcp.token` (never written into `config.json`)
- Logs & crash logs: `%LOCALAPPDATA%\usb-switch-panel\logs\` and `logs\crash\`
- Temporary scratch root: `%TEMP%\usb-switch-panel\` (isolated via `USB_SWITCH_PANEL_DATA_DIR` / `USB_SWITCH_PANEL_CONFIG` / `USB_SWITCH_PANEL_SCRATCH_DIR` during tests)

## Building & Testing

```bat
build.bat release norun nopause
```

The build runs template sync verification, temp-directory leak gate self-check, all `tests/test_*.py` suites, offline template OTA acceptance (`src/template/ota_test/run_local_ota_test.py`), icon generation, PE version metadata injection, PyInstaller `--onedir --noconsole` packaging, and isolated frozen checks (`--smoke`, `--ui-check`, `--make-icon`, `--release`).

## Tool Type & Module Adoption Register

| Item | Status | Rationale | Trigger Condition |
|---|---|---|---|
| Tray / GUI | adopt | Primary type is a resident Windows tray tool with quick panel and settings UI | Active |
| Autostart | adopt | Needs sign-in persistence to provide continuous MCP switch access (`AUTOSTART_TARGET="runtime"`) | Active |
| Online Updater | adopt | Distributed via GitHub Releases with SHA-256 verification and local `ota_test` | Active |
| SSH Tunnel (`tunnel_kit`) | adopt | Exposes local MCP switch control to Linux VMs via reverse forwarding | Active |
| External Service Link (`service_link`) | N/A | The MCP HTTP server runs in-process with the tray app; no separate external daemon is adopted | Revisit if split into an independent headless Windows service |
| Project Workspace | N/A | Controls host-attached USB switches globally rather than per-project workspaces | Revisit if per-workspace hardware profiles are introduced |
| Stdio MCP (`mcp_kit`) | N/A | Uses service-style Streamable HTTP MCP (`src/mcp_http_server.py`) to serve multiple Windows and VM clients concurrently | Revisit if a headless stdio CLI MCP mode is needed |
| `docs/` Directory | adopt | Ships bilingual integration guides readable in-app and packaged in releases | Active |
| `skills/` Directory | N/A | Capabilities are exposed directly via standard MCP tools without extra runtime skill scripts | Revisit if host-agent orchestration scripts are added |
| Packaged Executable | adopt | PyInstaller onedir `--noconsole` with version in PE metadata and stable paths | Active |
