# MCP 与 VM 隧道接入指南

USB 开关面板内置标准 **Streamable HTTP MCP** 服务，并支持管理 SSH 反向隧道。开启后，Windows 本机或 Linux 虚拟机内的 AI Agent 与自动化脚本都可以通过同一接口查询和控制开关，无需直接争抢串口。

## 1. 服务开关与默认端点

在「设置 → MCP 服务与接入」中可随时勾选或取消「启用 MCP 服务」，也可按需修改监听端口。

- **Windows 本机 MCP 端点**：`http://127.0.0.1:23380/mcp`
- **Windows 健康检查端点**：`http://127.0.0.1:23380/healthz`
- **Linux 虚拟机反向隧道默认端点**：`http://127.0.0.1:22380/mcp`
- **本机运行发现文件**：`%LOCALAPPDATA%\usb-switch-panel\runtime.json`（记录当前 PID 与监听端口，不含 Token）

## 2. Windows 本机 MCP 接入

将以下片段加入你的 MCP 客户端配置（也可在「设置 → MCP 服务与接入」中点击「复制 Windows MCP 配置」一键复制）：

```json
{
  "mcpServers": {
    "usb-switch": {
      "url": "http://127.0.0.1:23380/mcp"
    }
  }
}
```

若启用了 Bearer Token 认证，请在请求头中附加 Token。Token 独立保存在 `%LOCALAPPDATA%\usb-switch-panel\mcp.token`，不会写入 `config.json` 或 `runtime.json`：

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

## 3. Linux 虚拟机接入（基于 OpenSSH 的反向隧道）

本工具的 VM 反向隧道统一采用 **Windows OpenSSH 方案**（调用系统自带 `ssh.exe` / `ssh-add.exe`，读取 OpenSSH 标准目录 `~/.ssh/` 下的私钥与 `~/.ssh/config` 主机配置，无需 PuTTY）。

1. **自动发现（推荐）**：打开「设置 → VM 隧道」（或右键托盘「VM 隧道 → 发现本机 SSH 主机…」），点击「发现 SSH 主机…」。程序会读取本机 OpenSSH 配置 `~/.ssh/config`（自动过滤常见 Git 托管域名与通配项），可点击「测试免密连通性」校验哪些主机可直接免密登录，勾选后一键导入并立即建立隧道（默认远端映射端口 `22380`）。
2. **手动添加**：也可在「设置 → VM 隧道」中点「＋ 新增」，手动填写用户名、主机地址、SSH 端口、可选私钥路径（留空则自动使用 `~/.ssh` 默认私钥或 OpenSSH Agent）与远端转发端口后保存连接。
3. **带口令私钥**：由于后台 `ssh` 以非交互 `BatchMode=yes` 运行，若私钥设置了口令，请先在 Windows 终端执行 `ssh-add <私钥路径>` 将私钥载入 Windows OpenSSH Agent。
4. 在虚拟机终端中验证隧道连通性：

```bash
curl -sf http://127.0.0.1:22380/healthz
```

5. 在虚拟机内的 MCP 客户端中填入反向转发地址（也可在设置页点击「复制 VM MCP 配置」）：

```json
{
  "mcpServers": {
    "usb-switch": {
      "url": "http://127.0.0.1:22380/mcp"
    }
  }
}
```

## 4. 可用的 MCP 工具与资源

建议自动化脚本与 AI Agent 首次接入或执行写入前，先调用只读工具 `switch_get_policy`（或读取资源 `usb-switch://config/policy`）了解当前限频、冷却、并发规范与实时剩余配额。

| 工具名 | 说明 | 常用参数 |
|---|---|---|
| `switch_get_policy` | 只读查询本工具配置项、限频/冷却/并发/缓存规范与各开关实时剩余配额（不含敏感凭据） | `device_id?` |
| `switch_list_devices` | 列出所有已配置开关、当前活动项、缓存状态与剩余冷却秒数 | 无 |
| `switch_status` | 查询开关当前状态（只读，不受写入限频限制；默认 2 秒短时缓存合并，写忙时返回缓存快照） | `device_id?`, `port?`, `refresh?=true`, `force?=false`, `caller?` |
| `switch_on` | 打开指定开关（受操作间隔、10 分钟 20 次上限与并发忙保护） | `device_id?`, `port?`, `auto_wait?=true`, `force?=false`, `caller?` |
| `switch_off` | 关闭指定开关 | `device_id?`, `port?`, `auto_wait?=true`, `force?=false`, `caller?` |
| `switch_toggle` | 翻转开关当前状态 | `device_id?`, `port?`, `auto_wait?=true`, `force?=false`, `caller?` |
| `switch_cycle` | 执行先关后开循环（先预检 2 次配额，关闭后等待再开启） | `device_id?`, `port?`, `wait_s?=12`, `auto_wait?=true`, `force?=false`, `caller?` |

## 5. 访问安全与调用规范

- **仅限本机回环**：服务固定监听 `127.0.0.1`，不向局域网暴露，并强制校验 `Host` 与 `Origin` 请求头。
- **可选身份校验**：若需要区分本机调用方权限，可在设置页启用 Bearer Token 认证并随时轮换 Token。
- **仅限 MCP 护栏与并发规范**：间隔、10 分钟 20 次上限与 2 秒状态缓存仅约束 MCP 调用（面板与托盘手动操作不受限且不消耗 MCP 配额）。同一开关同时只允许一个写操作，遇忙会立即返回 `error_code="BUSY"` 与预计剩余秒数；写忙期间普通 `switch_status` 自动返回安全缓存快照。`force=true` 仅限人工明确授权应急覆盖，**严禁 AI 在遇到 `RATE_LIMITED`、`COOLDOWN_ACTIVE` 或 `BUSY` 时自动加 `force=true` 重试**，且 `force=true` 永不绕过活跃硬件锁 `BUSY`。
- **独立超时隔离**：串口通信在独立子进程中受 5 秒超时保护；若适配器阻塞，MCP 请求会明确返回 `IO_TIMEOUT` 或 `IO_STUCK` 错误码，不会导致服务无响应。
