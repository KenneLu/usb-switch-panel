# USB 开关面板 MCP 接入指南

USB 开关面板（`usb-switch-panel`）作为 Windows 宿主机上唯一访问开关硬件的单主控制中枢，内置标准 **Streamable HTTP MCP** 服务，并支持通过 SSH 反向隧道将控制能力安全透传给 Linux 虚拟机内的 Agent 与自动化脚本。

## 1. 服务默认端点

- **Windows 宿主机 MCP 端点**：`http://127.0.0.1:23380/mcp`
- **Windows 健康检查端点**：`http://127.0.0.1:23380/healthz`
- **Linux 虚拟机反向隧道默认端点**：`http://127.0.0.1:22380/mcp`
- **运行态发现文件**：`%LOCALAPPDATA%\usb-switch-panel\runtime.json`（含当前 PID 与监听端口，不含 Token）

## 2. Windows 本机 MCP 客户端配置示例

```json
{
  "mcpServers": {
    "usb-switch": {
      "url": "http://127.0.0.1:23380/mcp"
    }
  }
}
```

如在「设置 → MCP 服务与接入」中开启了 Bearer Token 认证，请在请求头中附加 Token（Token 独立存储于 `%LOCALAPPDATA%\usb-switch-panel\mcp.token`）：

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

## 3. Linux 虚拟机接入（经 SSH 反向隧道）

1. 在「设置 → VM 隧道」新增虚拟机目标（用户名、主机地址、SSH 端口、私钥路径、远端转发端口默认 `22380`）并点击「立即连接」。
   - **私钥带口令提示**：`ssh` 以非交互 `BatchMode=yes` 运行，若私钥设置了口令，请先在 Windows 终端执行 `ssh-add <私钥路径>` 将私钥载入 Windows OpenSSH Agent。
2. 虚拟机内验证隧道健康：

```bash
curl -sf http://127.0.0.1:22380/healthz
```

3. 虚拟机内 MCP 客户端配置：

```json
{
  "mcpServers": {
    "usb-switch": {
      "url": "http://127.0.0.1:22380/mcp"
    }
  }
}
```

## 4. 暴露的 MCP 工具列表

| 工具名 | 作用 | 关键参数 |
|---|---|---|
| `switch_list_devices` | 列出所有已配置开关、当前状态、冷却剩余秒数与人工锁定状态 | 无 |
| `switch_status` | 查询通断状态（只读，不受限频限制） | `device_id?`, `port?`, `refresh?=true`, `caller?` |
| `switch_on` | 打开电源（受冷却与限频护栏保护） | `device_id?`, `port?`, `auto_wait?=true`, `force?=false`, `caller?` |
| `switch_off` | 关闭电源 | `device_id?`, `port?`, `auto_wait?=true`, `force?=false`, `caller?` |
| `switch_toggle` | 翻转通断状态 | `device_id?`, `port?`, `auto_wait?=true`, `force?=false`, `caller?` |
| `switch_cycle` | 安全断电重启（先预检双配额，断电 → 放电等待 → 上电） | `device_id?`, `port?`, `wait_s?=12`, `auto_wait?=true`, `force?=false`, `caller?` |

## 5. 安全护栏说明

- **本机环回隔离**：服务仅监听 `127.0.0.1`，且强制校验 `Host` 与 `Origin` 请求头，拦截跨站与 DNS 重绑定访问。
- **人工锁定**：在控制面板开启「人工锁定」后，所有外部 MCP 写指令将返回 `error_code="MANUAL_LOCKED"`，只读查询仍放行。
- **硬件防挂死**：串口驱动禁用 `FlushFileBuffers` 并以独立子进程 5 秒硬超时隔离；若遇驱动阻塞，请检查虚拟机 USB 弹窗或拔插适配器 3 秒恢复。
