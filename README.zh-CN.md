# USB 开关面板（v1.1.0）

[English](README.md) | [使用说明](docs/zh/help.md) | [MCP 接入指南](docs/zh/setup.md) | [更新日志](CHANGELOG.md)

**USB 开关面板**（`usb-switch-panel`）是一款常驻 Windows 系统托盘的 USB 程控开关工具，内置标准 **Streamable HTTP MCP** 服务、**VM 虚拟机 SSH 反向隧道**管理、可扩展硬件驱动层、快捷控制面板以及内置双语帮助文档。

## 核心能力

- **统一控制、按需通信**：仅在操作开关或收到外部请求时短暂打开串口并在完成后立即释放，实时同步托盘图标、桌面面板、Windows 本机 MCP 客户端与 Linux 虚拟机客户端的状态。
- **可扩展驱动抽象层（`src/drivers/`）**：传输协议无关的 `SwitchDriver` 抽象接口。内置加固版 `serial_ch340_4b` 驱动（9600 8N1 四字节指令、禁用 `FlushFileBuffers`、独立短生命周期工作子进程 5 秒硬超时围栏、带进程创建时间校验的 `stuck_pid` 防 OS PID 复用误判）与离线 `mock` 仿真测试驱动；后续新增 Wi-Fi / 蓝牙开关仅需注册新驱动模块。
- **内置 Streamable HTTP MCP 服务**：可在设置页随时启用或停用，固定监听 `127.0.0.1:23380`（可配置），强制校验 `Host` / `Origin` / `Content-Type` 与 1 MiB 请求体上限；支持可选 Bearer Token 认证（独立存储于 `mcp.token`，绝不进入 `config.json` 或日志）；提供 `/healthz` 探活与 7 个标准开关工具（`switch_get_policy`、`switch_list_devices`、`switch_status`、`switch_on`、`switch_off`、`switch_toggle`、`switch_cycle`）。
- **VM 虚拟机 SSH 反向隧道**：基于 Windows OpenSSH 方案复用 `template.tunnel_kit` 与 `template.tunnel_ui`，支持从 `~/.ssh/config` 一键发现并导入主机（含并发免密连通性探测）、`~/.ssh` 与 OpenSSH Agent 密钥扫描、启动先探后等自动收养、三层健康探活、指数退避自愈及逐参数精确匹配的有界停止（默认 `127.0.0.1:22380`，绝不误杀同机其他 SSH 隧道）。
- **MCP 专用安全护栏与并发防撞**：非阻塞每物理开关单飞锁（并发写直拒 `BUSY`，写忙期间读自动返回安全缓存快照），并对 MCP 外部调用启用 2 秒状态刷新缓存、5 秒最小间隔、10 秒关后再开间隔、10 分钟 20 次滑动窗口限频（`switch_cycle` 发 `off` 前预检 2 次配额）、跨重启持久化 `switch_state.json` 及设置页一键恢复默认参数；控制面板与托盘手动操作完全不受间隔/次数限制且不消耗 MCP 配额。
- **完整托盘工具治理**：单实例重复启动静默唤醒面板、开机自启自愈、内置双标签帮助窗口（使用说明 + MCP 与 VM 隧道接入）、中英双语即时切换、临时目录四层清理、`logs/crash/` 独立崩溃日志以及基于 GitHub Releases + SHA-256 校验的三段式在线更新。

## 安装与使用

### 打包可执行版（推荐最终用户）

1. 从 GitHub Releases 下载 `usb-switch-panel-<版本>-windows-x64.zip` 并核对 `.sha256` 校验值。
2. 解压稳定目录 `usb-switch-panel/` 到固定位置，直接运行 `usb-switch-panel.exe`（目标机无需安装 Python）。
3. 关闭快捷面板窗口仅隐藏至系统托盘；退出请通过托盘右键菜单「退出」或执行 `usb-switch-panel.exe --quit`。

常用命令行参数：

- `usb-switch-panel.exe --minimized` — 启动后静默驻留托盘，不自动弹出面板
- `usb-switch-panel.exe --quit` — 优雅请求运行中实例退出（保持在役 VM 隧道不断开）
- `usb-switch-panel.exe --version` — 打印版本号

### 源码运行（开发者）

```bash
git clone --recurse-submodules https://github.com/KenneLu/usb-switch-panel.git
cd usb-switch-panel
pip install -r requirements.txt
python src/main.py
```

## 目录职责与数据边界

- `src/` — 应用源码（`src/template/` 为钉定版本的 `diy-tool-kit` 子模块）
- `locales/` — 中英双语界面词表（`zh.json`、`en.json`）
- `resources/` — 构建期生成的静态托盘状态图标帧（`resources/icons/<state>/<size>.png`）
- `docs/` — 随包分发的中英双语接入文档（`docs/zh/`、`docs/en/`）
- `scripts/` — 本地构建与出厂默认配置生成脚本
- `tests/` — 离线单元测试与临时目录泄漏门禁封装

所有运行期用户数据均位于安装目录之外：

- 配置与状态：`%LOCALAPPDATA%\usb-switch-panel\config.json`、`switch_state.json`、`runtime.json`
- 可选 Bearer Token：`%LOCALAPPDATA%\usb-switch-panel\mcp.token`（独立文件，绝不写入 `config.json`）
- 普通日志与崩溃日志：`%LOCALAPPDATA%\usb-switch-panel\logs\` 与 `logs\crash\`
- 临时目录根：`%TEMP%\usb-switch-panel\`（测试与构建时通过 `USB_SWITCH_PANEL_DATA_DIR` / `USB_SWITCH_PANEL_CONFIG` / `USB_SWITCH_PANEL_SCRATCH_DIR` 完全隔离）

## 构建与门禁验证

```bat
build.bat release norun nopause
```

本地构建自动执行：模板借条同步校验 → 临时目录门禁自证 → 全量 `tests/test_*.py` 单元测试 → 模板本地 OTA 验收（`ota_test`）→ 零泄漏校验 → 图标生成 → PE 版本元数据写入 → PyInstaller `--onedir --noconsole` 打包 → 隔离冻结冒烟（`--smoke` / `--ui-check` / `--make-icon` / `--release`）。

## 工具类型差异与不采用登记

| 项 | 状态 | 原因 | 触发条件 |
|---|---|---|---|
| 托盘 / GUI | adopt | 主类型为常驻 Windows 托盘工具，含快捷控制面板与设置窗口 | 已启用 |
| 开机自启 | adopt | 随系统常驻向本机与 VM 提供持续开关 MCP 服务（`AUTOSTART_TARGET="runtime"`） | 已启用 |
| 更新器 | adopt | 托管于 GitHub Releases，启用 SHA-256 校验三段式更新与本地 `ota_test` | 已启用 |
| SSH 隧道（`tunnel_kit`） | adopt | 通过反向转发向 Linux 虚拟机安全透传开关 MCP 服务 | 已启用 |
| 外部服务托管（`service_link`） | N/A | MCP HTTP 服务为进程内线程随托盘启停，无独立外部守护进程需收养 | 未来拆出独立无界面后台服务时再接入 |
| 项目工作区 | N/A | 面向宿主机连接的物理开关设备，无按项目划分的工作区概念 | 未来引入项目级硬件配置文件时再评估 |
| 标准输入输出 MCP（`mcp_kit`） | N/A | 需同时服务 Windows 多客户端与 VM 反向隧道，采用服务型 Streamable HTTP MCP（`src/mcp_http_server.py`） | 未来需无界面纯 CLI stdio MCP 模式时再评估 |
| `docs/` 目录 | adopt | 随包分发中英双语使用说明与接入文档并内置于帮助窗口 | 已启用 |
| `skills/` 目录 | N/A | 开关能力直接以标准 MCP 工具暴露，无需额外运行期技能脚本包 | 未来需面向宿主 Agent 分发专用编排技能时再增设 |
| 打包 exe | adopt | PyInstaller onedir `--noconsole`，路径稳定无版本、版本写入 PE 文件属性 | 已启用 |
