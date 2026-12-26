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

## 4. Exposed MCP Tools and Resources

Automation scripts and AI agents should call the read-only `switch_get_policy` tool (or read `usb-switch://config/policy`) first to inspect active limits, cooldowns, concurrency rules, and live remaining quota before issuing write requests.

| Tool | Description | Key Arguments |
|---|---|---|
| `switch_get_policy` | Read-only snapshot of tool config, rate limits, cooldowns, concurrency policy, and live remaining quota (no secrets) | `device_id?` |
| `switch_list_devices` | List configured USB switches, active switch, cached states, and remaining cooldowns | none |
| `switch_status` | Query current on/off state (read-only, exempt from write rate guard; coalesces healthy reads within 2 s TTL and returns cached snapshot when busy) | `device_id?`, `port?`, `refresh?=true`, `force?=false`, `caller?` |
| `switch_on` | Turn the switch ON with interval, 20 ops / 10 min limit, and BUSY guards | `device_id?`, `port?`, `auto_wait?=true`, `force?=false`, `caller?` |
| `switch_off` | Turn the switch OFF | `device_id?`, `port?`, `auto_wait?=true`, `force?=false`, `caller?` |
| `switch_toggle` | Toggle the switch on/off state | `device_id?`, `port?`, `auto_wait?=true`, `force?=false`, `caller?` |
| `switch_cycle` | Run an OFF -> wait -> ON cycle (pre-checks 2-op quota before sending OFF) | `device_id?`, `port?`, `wait_s?=12`, `auto_wait?=true`, `force?=false`, `caller?` |

## 5. Access Security and Caller Rules

- **Loopback Only**: Binds strictly to `127.0.0.1` and validates `Host` and `Origin` headers against cross-site and DNS-rebinding requests.
- **Optional Bearer Token**: Enable token authentication in Settings whenever local callers require explicit credentials, and rotate the token at any time.
- **MCP-Only Guards, Concurrency, and `force` Guidance**: Interval, 20 ops / 10 min rate limits, and 2 s status cache apply strictly to MCP calls (manual panel and tray actions are exempt and never consume MCP quota). Only one write executes per switch at a time; concurrent writes fail fast with `error_code="BUSY"` and an estimated remaining time, while normal `switch_status` reads return a cached snapshot with `busy=true`. Reserve `force=true` strictly for explicit human-authorized emergency overrides — **AI agents must never auto-enable `force=true` after `RATE_LIMITED`, `COOLDOWN_ACTIVE`, or `BUSY`**, and `force=true` never bypasses an active `BUSY` hardware lock.
- **Isolated Serial Timeout**: Serial transactions run inside a short-lived worker process with a 5-second hard timeout; if an adapter stalls, MCP callers receive explicit `IO_TIMEOUT` or `IO_STUCK` errors instead of hanging indefinitely.
