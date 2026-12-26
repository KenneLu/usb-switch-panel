# Changelog

All notable changes to `usb-switch-panel` are documented in this file.

## [1.0.1] - 2026-12-26

### Added
- Built-in dual-tab Help window (`Help` button on the control panel, `Help...` in the tray menu, and shared by Settings) with bundled bilingual User Guide (`docs/{zh,en}/help.md`) and MCP & VM Tunnel Setup (`docs/{zh,en}/setup.md`).
- Explicit **Enable MCP server** toggle in Settings (`MCP & Setup` tab) to start or stop the local Streamable HTTP MCP endpoint cleanly.
- Isolated single-instance mutex derivation when `USB_SWITCH_PANEL_DATA_DIR` is overridden so isolated verification runs never interfere with a live tray instance.
- Real `SwitchPanelApp.build_menu()` coverage in both unit tests and the `--release` packaging gate.

### Changed
- Removed the redundant manual-lock feature to keep the panel focused and unambiguous.
- Unified all UI, menu, MCP tool descriptions, and bilingual docs strictly around pure USB switch semantics (removing power-supply / downstream-device phrasing and internal jargon) and localized the default switch title (`USB 开关` / `USB Switch`, with automatic normalization of the legacy `"USB Switch"` placeholder).

### Fixed
- Fixed startup crash (`ValueError`) caused by 3-argument default-value lambdas in `pystray.MenuItem` callbacks by replacing them with strict 2-argument closure factories.
- Fixed `SwitchPanelApp.__init__` attribute initialization order that logged a `tray_icon` `AttributeError` during startup, and ensured graceful shutdown flushes all log handlers cleanly.
- Hardened Win32 `pystray` startup against host HIPS (`WinError 5`) by gracefully degrading `ChangeWindowMessageFilterEx` access-denied errors, falling back temporary tray icon serialization to `USER_DATA_DIR/_icon_tmp` with immediate cleanup, and deferring MCP startup until tray visibility succeeds.
- Fixed COM port dropdown menu flickering and reopening on a second click by adding `<FocusOut>` 250ms debounce in `_toggle_port_menu()` and auto-closing on main window move (`<Configure>`).
- Cleared stale port-conflict error text when stopping the MCP server.

## [1.0.0] - 2026-12-26

### Added
- Rebuilt architecture on top of `diy-tool-kit` (`src/template` submodule): single-instance silent handoff, autostart migration, atomic `config_kit`, rotating `log_kit`, `temp_kit` four-layer cleanup + `logs/crash/`, bilingual `i18n`, `tray_icons` pre-rendered state frames, `tunnel_kit` VM SSH reverse tunnels, and `update_helper` / `update_ui` three-stage self-updater.
- Protocol-agnostic switch driver layer (`src/drivers/`) with hardened `serial_ch340_4b` driver (no `FlushFileBuffers`, isolated short-lived worker process with 5-second hard timeout, process create-time `stuck_pid` anti-reuse guard) and offline `mock` driver.
- `SwitchManager` with dual-granularity locking, legacy `{"port": ...}` config auto-migration, interval & sliding-window rate protection, `switch_cycle` dual-quota pre-check, and persistent `switch_state.json`.
- Built-in Streamable HTTP MCP server (`src/mcp_http_server.py`) bound to `127.0.0.1:23380` with `Host`/`Origin`/`Content-Type`/1 MiB guards, isolated `mcp.token` optional Bearer authentication, `/healthz`, `runtime.json` discovery, 6 tools, 3 resources, and 1 prompt.
- Redesigned geometrically centered tray icons (10 state variants + default) with non-overlapping VM tunnel badge, DPI-scaled dark industrial control panel with text truncation and single-source dropdown row height, and a four-tab Settings window.
- Full local build/release pipeline (`build.bat`, `scripts/build.bat`, `release.bat`, `scripts/make_release_config.py`) and GitHub Actions CI workflows (`tests.yml`, `release.yml`).
