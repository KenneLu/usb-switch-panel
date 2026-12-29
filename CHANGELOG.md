# Changelog

All notable changes to `usb-switch-panel` are documented in this file.

## [1.1.1] - 2026-12-29

### Changed
- Adopted `diy-tool-kit` `v1.1.2` (`update_helper` 1.8.0, `update_ui` 1.3.0, single-source `package_release.py`, Tier-1 local loopback OTA rehearsal, and `preflight.py`).
- Replaced the legacy `count >= 2` tray toast counter in `check_update_async` with native `update_ui 1.3.0` single-flight + `on_dialog` escalation (strictly marshalling `_is_settings_open()` on the Tk UI thread and honoring `USB_SWITCH_PANEL_NO_ERROR_DIALOG`) and forwarded `log=self.log` into `update_helper.check_update`.
- Switched `.github/workflows/release.yml` and `release.bat` to single-source `package_release.py` (`--layout nested`), Tier-1 OTA rehearsal, PowerShell exit-code guards, and `DIY_TOOL_NO_DIALOG=1` during tests/builds.

## [1.1.0] - 2026-12-28

### Changed
- Adopted `diy-tool-kit` `v1.0.1` (`tunnel_kit` 0.4.0, `tunnel_ui` 1.1.0, `icons` 2.2.0) standardized on the **Windows OpenSSH** toolchain (`ssh.exe` / `ssh-add.exe` / `~/.ssh/config` / `~/.ssh`) for unified VM SSH tunnel orchestration, Settings tab, tray submenu, and crisp native-resolution bottom-right yellow tunnel badge.
- Added **Discover SSH Hosts…** (in Settings -> VM Tunnels and the tray submenu) to parse `~/.ssh/config` (skipping wildcards and Git hosting domains), optionally verify passwordless SSH reachability in parallel, and import connectable targets in one click.
- Switched the VM tunnel background monitor to probe-first with instant `wake()` re-probing on startup, target save, and auto-connect toggle (auto-adopting existing tunnels immediately without waiting a full probe interval), and added edge-triggered connect/disconnect notifications.
- Added local `~/.ssh` + OpenSSH Agent key discovery, immediate "Check Now" / "Scan Keys" actions, and direct tray toggling for startup auto-connect.

## [1.0.3] - 2026-12-26

### Changed
- Scoped all interval, sliding-window rate, and status-cache guards (`min_interval_s`, `off_to_on_min_s`, `max_ops_in_window`, `status_cache_ttl_s`) strictly to external MCP calls (`mcp` / `mcp:*`): manual desktop panel and tray menu clicks execute immediately with zero cooldown wait, zero rate-limit blocking, and zero MCP quota consumption (while preserving active hardware concurrency lock `BUSY` and `IO_STUCK` safety).
- Declared `"scope": "mcp_only"` and `"manual_ui_exempt": true` in `switch_get_policy` / `usb-switch://config/policy`, prefixed all Settings guard labels with `MCP`, added an inline scope note in **Settings -> Switches & Drivers**, and updated bilingual Help/Setup documentation.
- Updated the control panel's guard status row (`Source / MCP Guard`) to display `MCP full X/Y` in orange when the MCP sliding window is exhausted instead of misleadingly showing green `Ready`.

### Fixed
- Eliminated silent UI action failures and feedback-free active probing: panel and tray actions now log structured execution results to `usb-switch-panel.log` and show immediate timed status notices on the control panel (red error feedback on failures, cyan binding confirmation after Active Probe).

## [1.0.2] - 2026-12-26

### Added
- Read-only MCP tool `switch_get_policy` and matching resource `usb-switch://config/policy` returning sanitized configuration, concurrency/cache/rate rules, and live switch quota (`ops_remaining_in_window`, `next_slot_in_s`, `can_cycle_now`, cooldowns) with zero secret or SSH credential exposure.
- Short-term hardware read coalescing (`status_cache_ttl_s`, default `2.0s`) for external `switch_status(refresh=True)` calls, with direct hardware bypass for GUI/tray/startup refreshes and explicit `force=True`, while never caching `unknown` or `error` states.
- Non-blocking per-resource write locking: concurrent writes immediately fail fast with `error_code="BUSY"` (with `busy_action`, `busy_detail`, `estimated_remaining_s`, and `retry_after_s`; never bypassed by `force=True`), while concurrent read-only `switch_status` calls return a safe cached snapshot (`cache_reason="busy"`, `busy=True`).
- One-click restore defaults in Settings: **Restore Defaults** per switch (resets serial & guard parameters while preserving ID/name/driver/port) and **Reset to Defaults…** globally (with confirmation dialog and optional tunnel cleanup, strictly preserving `switch_state.json`, language, `mcp.token`, and autostart registry).

### Changed
- Raised default 10-minute sliding-window limit `max_ops_in_window` from `5` to `20` to accommodate intensive repetitive testing while retaining rate protection.
- Enriched `RATE_LIMITED` and `COOLDOWN_ACTIVE` responses with `next_slot_in_s` / `retry_after_s`, and hardened `force` tool descriptions and `control_switch` prompt guidance against automated AI retries with `force=true`.

### Fixed
- Eliminated COM port dropdown window focus stealing and second-click flicker/reopen by applying Win32 `WS_EX_NOACTIVATE` (64-bit `GetWindowLongPtrW`/`SetWindowLongPtrW` + `GetAncestor(GA_ROOT)`), coordinate-checked `<Configure>`, and external-focus dismissal.
- Logged tray notification exceptions instead of silently swallowing them, echoed update-check progress and results into the open Settings status bar, and added a Windows `SHQueryUserNotificationState` check with non-intrusive fallback dialog for user-triggered tray update checks when balloons are suppressed.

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
