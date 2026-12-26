# USB Switch Panel MCP Integration Guide

`usb-switch-panel` runs as the single-owner tray proxy on Windows for hardware power switches. It exposes a standard **Streamable HTTP MCP** server on loopback and manages SSH reverse tunnels so Linux VM clients and automation scripts can control the same switch without serial port contention.

## 1. Default Endpoints

- **Windows Local MCP Endpoint**: `http://127.0.0.1:23380/mcp`
- **Windows Health Endpoint**: `http://127.0.0.1:23380/healthz`
- **Linux VM Reverse-Tunnel Endpoint**: `http://127.0.0.1:22380/mcp`
- **Runtime Discovery File**: `%LOCALAPPDATA%\usb-switch-panel\runtime.json` (contains active PID and listen port; never stores tokens)

## 2. Windows Local MCP Client Configuration

```json
{
  "mcpServers": {
    "usb-switch": {
      "url": "http://127.0.0.1:23380/mcp"
    }
  }
}
```

If Bearer Token authentication is enabled in **Settings -> MCP & Integration**, include the token stored in `%LOCALAPPDATA%\usb-switch-panel\mcp.token`:

```json
{
  "mcpServers": {
    "usb-switch": {
      "url": "http://127.0.0.1:23380/mcp",
      "headers": {
        "Authorization": "Bearer <YOUR_MCP_TOKEN>"
      }
    }
  }
}
```

## 3. Linux VM Integration (via SSH Reverse Tunnel)

1. Open **Settings -> VM Tunnels**, add your VM target (username, host, SSH port, optional private key, remote port `22380` by default), and click **Connect Now**.
   - **Passphrase-protected keys**: SSH runs non-interactively with `BatchMode=yes`. Load passphrase-protected keys into Windows OpenSSH Agent via `ssh-add <key-path>` before connecting.
2. Verify tunnel health inside the VM:

```bash
curl -sf http://127.0.0.1:22380/healthz
```

3. Configure your VM MCP client:

```json
{
  "mcpServers": {
    "usb-switch": {
      "url": "http://127.0.0.1:22380/mcp"
    }
  }
}
```

## 4. Exposed MCP Tools

| Tool | Description | Key Arguments |
|---|---|---|
| `switch_list_devices` | List configured devices, live states, remaining cooldowns, and manual lock flag | none |
| `switch_status` | Query power state (read-only, exempt from rate guard) | `device_id?`, `port?`, `refresh?=true`, `caller?` |
| `switch_on` | Turn power ON with cooldown and safety guards | `device_id?`, `port?`, `auto_wait?=true`, `force?=false`, `caller?` |
| `switch_off` | Turn power OFF | `device_id?`, `port?`, `auto_wait?=true`, `force?=false`, `caller?` |
| `switch_toggle` | Toggle power state | `device_id?`, `port?`, `auto_wait?=true`, `force?=false`, `caller?` |
| `switch_cycle` | Power cycle (pre-checks 2-op quota, OFF -> discharge wait -> ON) | `device_id?`, `port?`, `wait_s?=12`, `auto_wait?=true`, `force?=false`, `caller?` |

## 5. Safety Guards

- **Loopback Isolation**: Binds strictly to `127.0.0.1` and enforces `Host` and `Origin` header validation against DNS rebinding and cross-site requests.
- **Manual Lock**: Enabling Manual Lock in the control panel rejects external MCP write operations with `error_code="MANUAL_LOCKED"` while keeping read-only queries available.
- **Serial Kernel Hang Isolation**: The CH340 driver disables `FlushFileBuffers` and executes each transaction inside an isolated short-lived worker process with a 5-second hard timeout.
