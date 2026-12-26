# Changelog

All notable changes to `usb-switch-panel` are documented in this file.

## [1.0.0] - 2026-12-26

### Added
- Rebuilt architecture on top of `diy-tool-kit` (`src/template` submodule): single-instance silent handoff, autostart migration, atomic `config_kit`, rotating `log_kit`, `temp_kit` four-layer cleanup + `logs/crash/`, bilingual `i18n`, `tray_icons` pre-rendered state frames, `tunnel_kit` VM SSH reverse tunnels, and `update_helper` / `update_ui` three-stage self-updater.
- Protocol-agnostic switch driver layer (`src/drivers/`) with hardened `serial_ch340_4b` driver (no `FlushFileBuffers`, isolated short-lived worker process with 5-second hard timeout, process create-time `stuck_pid` anti-reuse guard) and offline `mock` driver.
- Single-owner `SwitchManager` with dual-granularity locking, legacy `{"port": ...}` config auto-migration, cooldown & sliding-window rate protection, `switch_cycle` dual-quota pre-check, Manual Lock, and persistent `switch_state.json`.
- Built-in Streamable HTTP MCP server (`src/mcp_http_server.py`) bound to `127.0.0.1:23380` with `Host`/`Origin`/`Content-Type`/1 MiB guards, isolated `mcp.token` optional Bearer authentication, `/healthz`, `runtime.json` discovery, 6 tools, 3 resources, and 1 prompt.
- Redesigned geometrically centered tray icons (10 state variants + default) with non-overlapping VM tunnel badge, DPI-scaled dark industrial control panel with text truncation and single-source dropdown row height, and a four-tab Settings & Integration window.
- Full local build/release pipeline (`build.bat`, `scripts/build.bat`, `release.bat`, `scripts/make_release_config.py`) and GitHub Actions CI workflows (`tests.yml`, `release.yml`).
