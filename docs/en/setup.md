# MCP & VM Tunnel Integration Guide

USB Switch Panel includes a built-in **Streamable HTTP MCP** server and an SSH reverse-tunnel manager. Once enabled, AI agents and automation scripts on Windows or inside Linux VMs can query and control the same USB switch through one endpoint without serial port conflicts.

## 1. Server Toggle and Default Endpoints

Open **Settings -> MCP & Integration** to enable or disable the MCP server at any time or change its listen port.

- **Windows Local MCP Endpoint**: `http://127.0.0.1:23380/mcp`
- **Windows Health Endpoint**: `http://127.0.0.1:23380/healthz`
- **Linux VM Reverse-Tunnel Endpoint**: `http://127.0.0.1:22380/mcp`
- **Runtime Discovery File**: `%LOCALAPPDATA%\usb-switch-panel\runtime.json` (contains active PID and listen port; never stores tokens)

## 2. Windows Local MCP Setup

Add the snippet below to your MCP client configuration (or click **Copy Windows MCP Config** in **Settings -> MCP & Integration**):

```json
{
  "mcpServers": {
    "usb-switch": {
      "url": "http://127.0.0.1:23380/mcp"
    }
  }
}
```

If Bearer Token authentication is enabled, include the token header. The token is stored separately in `%LOCALAPPDATA%\usb-switch-panel\mcp.token` and is never written into `config.json` or `runtime.json`:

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

## 3. Linux VM Setup (SSH Reverse Tunnel)

1. Open **Settings -> VM Tunnels**, add a target with username, host, SSH port, optional private key path, and remote port (`22380` by default), save it, and click **Connect Now**.
2. If your private key uses a passphrase, load it into Windows OpenSSH Agent first with `ssh-add <key-path>`, because background `ssh` runs non-interactively with `BatchMode=yes`.
3. Verify tunnel reachability inside the VM:

```bash
curl -sf http://127.0.0.1:22380/healthz
```

4. Configure your VM MCP client to use the forwarded port (or click **Copy VM MCP Config** in Settings):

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
| `switch_list_devices` | List configured USB switches, active switch, cached states, and remaining cooldowns | none |
| `switch_status` | Query current on/off state (read-only, exempt from rate guard) | `device_id?`, `port?`, `refresh?=true`, `caller?` |
| `switch_on` | Turn the switch ON with interval and rate guards | `device_id?`, `port?`, `auto_wait?=true`, `force?=false`, `caller?` |
| `switch_off` | Turn the switch OFF | `device_id?`, `port?`, `auto_wait?=true`, `force?=false`, `caller?` |
| `switch_toggle` | Toggle the switch on/off state | `device_id?`, `port?`, `auto_wait?=true`, `force?=false`, `caller?` |
| `switch_cycle` | Run an OFF -> wait -> ON cycle (pre-checks 2-op quota before sending OFF) | `device_id?`, `port?`, `wait_s?=12`, `auto_wait?=true`, `force?=false`, `caller?` |

## 5. Access Security

- **Loopback Only**: Binds strictly to `127.0.0.1` and validates `Host` and `Origin` headers against cross-site and DNS-rebinding requests.
- **Optional Bearer Token**: Enable token authentication in Settings whenever local callers require explicit credentials, and rotate the token at any time.
- **Isolated Serial Timeout**: Serial transactions run inside a short-lived worker process with a 5-second hard timeout; if an adapter stalls, MCP callers receive explicit `IO_TIMEOUT` or `IO_STUCK` errors instead of hanging indefinitely.
