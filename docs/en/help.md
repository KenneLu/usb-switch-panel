# USB Switch Panel User Guide

USB Switch Panel controls programmable USB switches attached to your Windows host from the system tray or a compact desktop panel. Use it when you want quick manual switching or a single reliable entry point for local and VM automation scripts.

## 1. Quick Start

1. Plug the USB switch into a Windows USB port and verify that Windows recognizes its CH340 serial port.
2. Double-click `usb-switch-panel.exe` to open the control panel and keep the icon active in the system tray.
3. Choose the COM port from the dropdown button at the bottom of the panel, or click **Active Probe** to query detected CH340 ports and bind the responding switch automatically.
4. Click **ON** or **OFF** to toggle the switch, or click **Refresh** to query the hardware for its current state.
5. To manage multiple switches, click **Settings** and add or switch profiles under **Switches & Drivers**.

The application opens the serial port only during an explicit action or incoming request and releases it immediately after reading the reply, leaving the port free at idle.

## 2. Panel and Tray Icons

### Control Panel

- **Header**: Displays the active switch name on the left, with port and state badges on the right; the indicator lamp mirrors the live state color.
- **Status Rows**: Shows the active driver and port, built-in MCP server address, connected VM tunnels, latest sent command and hardware reply, plus the last action source and cooldown state.
- **Controls**: **ON**, **OFF**, and **Refresh** perform immediate switch actions; the lower buttons provide port selection, active probing, **Help**, and **Settings**.

### Tray Icon Colors and Window Behavior

- **Green**: Switch is ON.
- **Gray**: Switch is OFF.
- **Orange**: State unknown (for example, before a port is selected).
- **Red**: Communication failure or serial error.
- **Blue**: Operation or safety wait in progress.
- **Yellow corner dot**: At least one VM SSH reverse tunnel is online.

Closing the control panel hides it to the system tray rather than exiting the app. To exit completely, choose **Quit** from the tray menu or run `usb-switch-panel.exe --quit`.

## 3. Safety Intervals and Rate Limits

To prevent accidental rapid toggling or runaway automation loops, each switch enforces four configurable guards under **Settings -> Switches & Drivers**:

- **Min Interval (default 5 s)**: Minimum time between any two consecutive switch changes.
- **Min Off-to-On Interval (default 10 s)**: Minimum wait after turning the switch OFF before turning it ON again; off-then-on cycles also honor this lower bound.
- **Max Ops / 10 min (default 20)**: Maximum switch changes allowed in a rolling 10-minute window. Off-then-on cycles pre-check for 2 available slots before sending OFF so the switch is never left turned off due to quota exhaustion.
- **Status Cache TTL (default 2 s)**: External high-frequency status queries reuse a recent healthy hardware read within 2 seconds instead of repeatedly opening the serial port; clicking **Refresh** in the panel or tray always queries hardware directly.
- **Concurrent Write Protection**: Only one write action can run on a switch at a time. A second concurrent write is rejected immediately with a busy status and estimated remaining time rather than queueing indefinitely.

Read-only status queries are exempt from write rate limits. Guard timestamps persist in `switch_state.json` across restarts.

If you ever lose track of safe values, click **Restore Defaults** under **Settings -> Switches & Drivers** (keeps the switch name and COM port) or **Reset to Defaults…** under **Settings -> General & Update** to restore recommended factory settings.

## 4. Troubleshooting

### No serial ports appear in the dropdown

- **Cause**: The USB switch is loosely connected, the CH340 driver is missing, or Windows has not assigned a COM port.
- **Steps**:
  1. Unplug and reconnect the USB switch, then open Windows **Device Manager -> Ports (COM & LPT)** to verify the CH340 entry.
  2. Install or repair the CH340 driver if a warning icon appears, then reopen the port dropdown in the panel.

### Port is reported as busy

- **Cause**: Another serial monitor, terminal tool, or script is holding the same COM port open.
- **Steps**:
  1. Close the program holding the COM port.
  2. Return to the control panel and click **Refresh** to confirm communication succeeds.

### Operation times out or a serial worker stays stuck

- **Cause**: The USB adapter stalled at the driver level, or a VM hypervisor prompt attempted to capture the USB device. Each serial transaction runs inside an isolated worker process with a 5-second hard timeout so the UI remains responsive.
- **Steps**:
  1. Dismiss any VM dialog attempting to claim the USB adapter so it remains attached to Windows.
  2. Unplug the USB switch for 3 seconds, plug it back in, and click **Refresh**.

### Locating configuration and log files

- **Cause**: All user settings, state files, and logs live outside the application folder so updates never overwrite local configuration.
- **Steps**:
  1. Right-click the tray icon and choose **Open log folder** to open `%LOCALAPPDATA%\usb-switch-panel\logs\`.
  2. Configuration is stored in `%LOCALAPPDATA%\usb-switch-panel\config.json`, and startup crash traces are saved under `logs\crash\`.
