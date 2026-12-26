# -*- coding: utf-8 -*-
"""内置 Streamable HTTP MCP 服务端、独立 Token 存储与本机发现文件管理。

安全与协议设计要点：
  * 仅绑定 127.0.0.1:<port>（默认 23380），纯标准库 ThreadingHTTPServer，零外部依赖；
  * 强校验 Host（仅允许 127.0.0.1 / localhost / [::1]）、Origin（存在时仅允许 loopback）、
    Content-Type（POST /mcp 必须 application/json）与请求体上限 1 MiB；
  * 可选 Bearer Token 独立持久化在 <USER_DATA_DIR>/mcp.token，严禁写入 config.json / runtime.json / 日志；
  * GET /healthz 免鉴权，专供本地探活与 SSH 反向隧道远端探活；
  * GET /mcp 按 Streamable HTTP 规范返回 405 + Allow: POST, DELETE；
  * POST /mcp 支持协议版本 2024-11-05 与 2025-03-26（未知高版本自动向下降级）、
    无 id 通知返回 202、带 id 通知返回 200；业务拒绝返回 HTTP 200 + isError=True + structuredContent。
"""
from __future__ import annotations

import hmac
import json
import math
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from template.appconfig import APP_ID, VERSION

from switch_manager import DEFAULT_MCP_PORT, DEFAULT_STATUS_CACHE_TTL_S, SwitchManager

SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26")
LATEST_PROTOCOL_VERSION = "2025-03-26"
MAX_BODY_BYTES = 1024 * 1024  # 1 MiB
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


class TokenStore:
    """独立管理 mcp.token（与 config.json 和 runtime.json 物理隔离）。"""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()

    def load(self) -> str:
        with self._lock:
            if not self.path.is_file():
                return ""
            try:
                return self.path.read_text(encoding="utf-8").strip()
            except OSError:
                return ""

    def save(self, token: str) -> str:
        value = (token or "").strip()
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.parent / f".{self.path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
            try:
                tmp.write_text(value + ("\n" if value else ""), encoding="utf-8")
                os.replace(str(tmp), str(self.path))
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
            return value

    def generate(self) -> str:
        return self.save(secrets.token_urlsafe(24))

    def ensure_token(self) -> str:
        cur = self.load()
        return cur if cur else self.generate()

    def clear(self) -> None:
        with self._lock:
            try:
                if self.path.exists():
                    self.path.unlink()
            except OSError:
                pass

    def verify(self, candidate: str) -> bool:
        expected = self.load()
        if not expected:
            return False
        return hmac.compare_digest(expected, (candidate or "").strip())


def _parse_host_only(raw_host: str) -> str:
    text = (raw_host or "").strip().lower()
    if not text:
        return ""
    if text.startswith("["):
        end = text.find("]")
        if end < 0:
            return ""
        return text[1:end]
    if ":" in text:
        return text.split(":", 1)[0]
    return text


def is_allowed_host_header(raw_host: str) -> bool:
    return _parse_host_only(raw_host) in LOOPBACK_HOSTS


def is_allowed_origin_header(raw_origin: str) -> bool:
    origin = (raw_origin or "").strip()
    if not origin:
        return True
    try:
        parsed = urlparse(origin)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    return (parsed.hostname or "").lower() in LOOPBACK_HOSTS


def negotiate_protocol_version(requested: str | None) -> str:
    req = (requested or "").strip()
    if req in SUPPORTED_PROTOCOL_VERSIONS:
        return req
    # 若客户端声明更高版本，返回服务端最高支持版本实现向下降级；旧版本则取最高兼容版
    return LATEST_PROTOCOL_VERSION


def _tool_definitions() -> list[dict[str, Any]]:
    common_target = {
        "device_id": {"type": "string", "description": "Optional configured switch ID; defaults to active switch."},
        "port": {"type": "string", "description": "Optional serial port name (e.g. COM port); fails with PORT_MISMATCH if unbound."},
        "caller": {"type": "string", "description": "Optional caller identifier shown on the control panel."},
    }
    common_write = {
        **common_target,
        "auto_wait": {"type": "boolean", "default": True, "description": "Wait automatically for interval cooldown when true."},
        "force": {
            "type": "boolean",
            "default": False,
            "description": (
                "EMERGENCY OVERRIDE ONLY (default false). Bypasses cooldown, sliding-window rate limits, "
                "and historical stuck-PID checks (NEVER bypasses active hardware lock BUSY). "
                "AI agents MUST NOT set force=true automatically to retry after RATE_LIMITED, COOLDOWN_ACTIVE, "
                "or BUSY — wait or ask the human user for explicit confirmation first."
            ),
        },
    }
    return [
        {
            "name": "switch_get_policy",
            "description": (
                "Read-only tool returning tool config, MCP-only concurrency policy, rate limits, cooldowns, "
                "status cache TTL (manual panel and tray actions are exempt), cycle rules, and live MCP quota "
                "for managed USB switches. Call this first before writing to understand limits and avoid unnecessary retries."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "device_id": {
                        "type": "string",
                        "description": "Optional configured switch ID; omit to inspect all switches.",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "switch_list_devices",
            "description": "List all configured USB switches, active switch, cached states, and remaining cooldowns.",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "switch_status",
            "description": (
                "Query the current on/off state of a USB switch. Read-only and exempt from write rate limits; "
                "external refresh=true calls coalesce recent healthy hardware reads within status_cache_ttl_s "
                "and return a cached snapshot with busy=true during an active write."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    **common_target,
                    "refresh": {
                        "type": "boolean",
                        "default": True,
                        "description": "Query hardware (subject to short-term cache TTL) when true; return cached snapshot when false.",
                    },
                    "force": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "EMERGENCY OVERRIDE ONLY (default false). Bypasses short-term status cache TTL to force "
                            "a direct hardware read, and returns BUSY if an active write holds the switch. "
                            "AI agents MUST NOT enable force=true in polling loops; use only when explicitly requested by the human user."
                        ),
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "switch_on",
            "description": "Turn the target USB switch ON with interval, rate-limit, and non-blocking BUSY guards.",
            "inputSchema": {"type": "object", "properties": common_write, "additionalProperties": False},
        },
        {
            "name": "switch_off",
            "description": "Turn the target USB switch OFF with interval, rate-limit, and non-blocking BUSY guards.",
            "inputSchema": {"type": "object", "properties": common_write, "additionalProperties": False},
        },
        {
            "name": "switch_toggle",
            "description": "Toggle the on/off state of the target USB switch with interval, rate-limit, and BUSY guards.",
            "inputSchema": {"type": "object", "properties": common_write, "additionalProperties": False},
        },
        {
            "name": "switch_cycle",
            "description": "Safely run an OFF -> wait -> ON switch cycle with dual-quota pre-check and non-blocking BUSY guard.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    **common_write,
                    "wait_s": {"type": "number", "default": 12.0, "minimum": 0.0, "description": "Wait duration in seconds between OFF and ON (clamped to off_to_on_min_s unless force=true)."},
                },
                "additionalProperties": False,
            },
        },
    ]


def _prompt_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "control_switch",
            "description": "Guided workflow to inspect switch policy/quota first, then safely query, toggle, or cycle a managed USB switch.",
            "arguments": [
                {"name": "action", "description": "status | on | off | toggle | cycle", "required": False},
                {"name": "device_id", "description": "Optional switch ID", "required": False},
            ],
        }
    ]


def _resource_definitions() -> list[dict[str, Any]]:
    return [
        {
            "uri": "usb-switch://config/policy",
            "name": "Switch Config & Policy",
            "description": "Read-only JSON snapshot of tool config, rate limits, cooldowns, concurrency policy, and live quota.",
            "mimeType": "application/json",
        },
        {
            "uri": "usb-switch://status/current",
            "name": "Current Switch Status",
            "description": "Live JSON snapshot of all managed USB switches.",
            "mimeType": "application/json",
        },
        {
            "uri": "usb-switch://docs/setup-zh",
            "name": "接入指南（中文）",
            "description": "Chinese setup guide for Windows local and VM SSH reverse tunnel MCP clients.",
            "mimeType": "text/markdown",
        },
        {
            "uri": "usb-switch://docs/setup-en",
            "name": "Setup Guide (English)",
            "description": "English setup guide for Windows local and VM SSH reverse tunnel MCP clients.",
            "mimeType": "text/markdown",
        },
    ]


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    # Windows 下 SO_REUSEADDR 允许多个进程抢绑同一端口；仅非 Windows 启用地址复用，
    # Windows 启用 SO_EXCLUSIVEADDRUSE 确保端口冲突明确报错。
    allow_reuse_address = os.name != "nt"
    daemon_threads = True

    def server_bind(self) -> None:
        if os.name == "nt":
            import socket

            opt = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
            if opt is not None:
                try:
                    self.socket.setsockopt(socket.SOL_SOCKET, opt, 1)
                except OSError:
                    pass
        super().server_bind()


class McpHttpServer:
    """进程内 Streamable HTTP MCP 服务端，随托盘生命周期启停并支持端口热重启。"""

    def __init__(
        self,
        manager: SwitchManager,
        *,
        port: int = DEFAULT_MCP_PORT,
        auth_enabled: bool = False,
        token_store: TokenStore | None = None,
        runtime_path: Path | str | None = None,
        docs_dir: Path | str | None = None,
        tunnel_summary_getter: Callable[[], dict[str, Any]] | None = None,
        on_status_change: Callable[[dict[str, Any]], None] | None = None,
        log: Callable[..., None] = lambda *a: None,
    ) -> None:
        self.manager = manager
        self.host = "127.0.0.1"
        self.port = int(port)
        self.auth_enabled = bool(auth_enabled)
        self.token_store = token_store
        self.runtime_path = Path(runtime_path) if runtime_path is not None else None
        self.docs_dir = Path(docs_dir) if docs_dir is not None else None
        self.tunnel_summary_getter = tunnel_summary_getter
        self.on_status_change = on_status_change
        self.log = log

        self._lock = threading.RLock()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._running = False
        self._bound_port = 0
        self._last_error = ""
        self._started_at = 0.0
        self._sessions: dict[str, float] = {}

    def status_snapshot(self) -> dict[str, Any]:
        with self._lock:
            port = self._bound_port if self._running else self.port
            return {
                "running": self._running,
                "host": self.host,
                "port": port,
                "mcp_url": f"http://{self.host}:{port}/mcp",
                "health_url": f"http://{self.host}:{port}/healthz",
                "auth_enabled": self.auth_enabled,
                "last_error": self._last_error,
                "started_at": self._started_at,
            }

    def _notify_status(self) -> None:
        if self.on_status_change is not None:
            try:
                self.on_status_change(self.status_snapshot())
            except Exception as exc:
                self.log("mcp status callback failed:", exc)

    def _write_runtime_file(self) -> None:
        if self.runtime_path is None:
            return
        snap = self.status_snapshot()
        payload = {
            "pid": os.getpid(),
            "host": snap["host"],
            "port": snap["port"],
            "mcp_url": snap["mcp_url"],
            "health_url": snap["health_url"],
            "auth_required": bool(self.auth_enabled and self.token_store is not None and bool(self.token_store.load())),
            "version": VERSION,
            "started_at": snap["started_at"],
        }
        try:
            self.runtime_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.runtime_path.parent / f".runtime.{os.getpid()}.{secrets.token_hex(4)}.tmp"
            try:
                tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                os.replace(str(tmp), str(self.runtime_path))
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
        except OSError as exc:
            self.log("runtime.json write failed:", exc)

    def _remove_runtime_file(self) -> None:
        if self.runtime_path is None or not self.runtime_path.is_file():
            return
        try:
            data = json.loads(self.runtime_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("pid") not in (None, os.getpid()):
                return
        except Exception:
            pass
        try:
            self.runtime_path.unlink()
        except OSError:
            pass

    def set_auth(self, enabled: bool) -> None:
        with self._lock:
            self.auth_enabled = bool(enabled)
            if self.auth_enabled and self.token_store is not None:
                self.token_store.ensure_token()
            if self._running:
                self._write_runtime_file()
        self._notify_status()

    def start(self) -> tuple[bool, str]:
        with self._lock:
            if self._running and self._httpd is not None:
                return True, f"already running on {self.host}:{self._bound_port}"
            if self.auth_enabled and self.token_store is not None:
                self.token_store.ensure_token()
            handler_cls = self._make_handler()
            try:
                httpd = _ReusableThreadingHTTPServer((self.host, self.port), handler_cls)
            except OSError as exc:
                self._running = False
                self._bound_port = 0
                self._last_error = f"端口 {self.port} 启动失败：{exc}"
                self.log("mcp server bind failed:", self._last_error)
                self._notify_status()
                return False, self._last_error

            self._httpd = httpd
            self._bound_port = int(httpd.server_address[1])
            self._running = True
            self._last_error = ""
            self._started_at = time.time()
            thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.2},
                                      name="mcp-http-server", daemon=True)
            self._thread = thread
            thread.start()
            self._write_runtime_file()
            self.log(f"mcp server listening on http://{self.host}:{self._bound_port}/mcp")
        self._notify_status()
        return True, f"listening on {self.host}:{self._bound_port}"

    def stop(self) -> None:
        with self._lock:
            httpd = self._httpd
            thread = self._thread
            self._httpd = None
            self._thread = None
            self._running = False
            self._bound_port = 0
            self._last_error = ""
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self._remove_runtime_file()
        self._notify_status()

    def restart(self, *, port: int | None = None, auth_enabled: bool | None = None) -> tuple[bool, str]:
        self.stop()
        with self._lock:
            if port is not None:
                self.port = int(port)
            if auth_enabled is not None:
                self.auth_enabled = bool(auth_enabled)
        return self.start()

    # ---------------- 请求处理逻辑 ----------------

    def _check_auth(self, auth_header: str) -> bool:
        if not self.auth_enabled:
            return True
        if self.token_store is None:
            return False
        stored = self.token_store.load()
        if not stored:
            return False
        text = (auth_header or "").strip()
        if not text.lower().startswith("bearer "):
            return False
        candidate = text[7:].strip()
        return self.token_store.verify(candidate)

    def _read_doc(self, lang: str) -> str:
        if self.docs_dir is not None:
            cand = self.docs_dir / lang / "setup.md"
            if cand.is_file():
                try:
                    return cand.read_text(encoding="utf-8")
                except OSError:
                    pass
        snap = self.status_snapshot()
        if lang == "en":
            return f"# USB Switch Panel MCP Setup\n\nEndpoint: `{snap['mcp_url']}`\nHealth: `{snap['health_url']}`\n"
        return f"# USB 开关面板 MCP 接入指南\n\nMCP 地址：`{snap['mcp_url']}`\n健康检查：`{snap['health_url']}`\n"

    def _register_session(self) -> str:
        sid = secrets.token_hex(16)
        with self._lock:
            # 轻度淘汰超过 24h 的旧条目，不做拒绝新会话的硬上限
            now = time.time()
            if len(self._sessions) > 512:
                cutoff = now - 86400
                self._sessions = {k: v for k, v in self._sessions.items() if v >= cutoff}
            self._sessions[sid] = now
        return sid

    def _delete_session(self, sid: str) -> None:
        if not sid:
            return
        with self._lock:
            self._sessions.pop(sid, None)

    @staticmethod
    def _error_tool_result(error_code: str, error: str) -> dict[str, Any]:
        payload = {"ok": False, "error_code": error_code, "error": error}
        return {
            "isError": True,
            "structuredContent": payload,
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        }

    def _policy_payload(self, device_id: str | None = None) -> dict[str, Any]:
        info = self.manager.get_policy_info(device_id=device_id)
        if not info.get("ok"):
            return info
        snap = self.status_snapshot()
        raw_tun: dict[str, Any] = {}
        if self.tunnel_summary_getter is not None:
            try:
                raw_tun = self.tunnel_summary_getter() or {}
            except Exception:
                raw_tun = {}
        auth_req = bool(self.auth_enabled and self.token_store is not None and bool(self.token_store.load()))
        return {
            "ok": True,
            "app": APP_ID,
            "version": VERSION,
            "active_device_id": info["active_device_id"],
            "mcp": {
                "host": snap["host"],
                "port": snap["port"],
                "running": bool(snap["running"]),
                "auth_required": auth_req,
                "protocol_versions": list(SUPPORTED_PROTOCOL_VERSIONS),
            },
            "tunnels": {
                "total": int(raw_tun.get("total", 0)),
                "online": int(raw_tun.get("online", 0)),
                "any_online": bool(raw_tun.get("any_online", False)),
            },
            "policy": {
                "scope": "mcp_only",
                "manual_ui_exempt": True,
                "status_cache_ttl_s_default": DEFAULT_STATUS_CACHE_TTL_S,
                "busy_reject_concurrent": True,
                "busy_status_returns_cached": True,
                "cycle_quota_cost": 2,
                "cycle_wait_s_range": [0.0, 300.0],
                "read_exempt_from_rate_limit": True,
                "force_policy": {
                    "supported": True,
                    "bypasses": ["min_interval_s", "off_to_on_min_s", "max_ops_in_window", "status_cache_ttl_s", "IO_STUCK"],
                    "never_bypasses": ["BUSY", "PORT_MISMATCH", "INVALID_ARGS"],
                    "ai_agent_rule": (
                        "Never automatically set force=true to retry after RATE_LIMITED, COOLDOWN_ACTIVE, "
                        "or BUSY without explicit human user confirmation."
                    ),
                },
                "error_codes": [
                    "BUSY",
                    "COOLDOWN_ACTIVE",
                    "RATE_LIMITED",
                    "IO_TIMEOUT",
                    "IO_STUCK",
                    "PORT_BUSY",
                    "PORT_MISMATCH",
                    "NO_RESPONSE",
                    "DEVICE_NOT_FOUND",
                    "INVALID_ARGS",
                    "INTERRUPTED",
                ],
            },
            "devices": info["devices"],
        }

    def _handle_tool_call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        args = arguments if isinstance(arguments, dict) else {}
        caller = str(args.get("caller") or "").strip()
        source = f"mcp:{caller}" if caller else "mcp"
        device_id = args.get("device_id")
        port = args.get("port")

        if name == "switch_get_policy":
            payload = self._policy_payload(device_id=device_id)
        elif name == "switch_list_devices":
            payload = self.manager.list_devices()
        elif name == "switch_status":
            payload = self.manager.execute(
                "status",
                device_id=device_id,
                port=port,
                refresh=bool(args.get("refresh", True)),
                force=bool(args.get("force", False)),
                source=source,
            )
        elif name == "switch_on":
            payload = self.manager.execute(
                "on",
                device_id=device_id,
                port=port,
                auto_wait=bool(args.get("auto_wait", True)),
                force=bool(args.get("force", False)),
                source=source,
            )
        elif name == "switch_off":
            payload = self.manager.execute(
                "off",
                device_id=device_id,
                port=port,
                auto_wait=bool(args.get("auto_wait", True)),
                force=bool(args.get("force", False)),
                source=source,
            )
        elif name == "switch_toggle":
            payload = self.manager.execute(
                "toggle",
                device_id=device_id,
                port=port,
                auto_wait=bool(args.get("auto_wait", True)),
                force=bool(args.get("force", False)),
                source=source,
            )
        elif name == "switch_cycle":
            raw_wait = args.get("wait_s", 12.0)
            if isinstance(raw_wait, bool):
                return self._error_tool_result("INVALID_ARGS", "wait_s must be a finite number in [0, 300]")
            try:
                wait_val = float(raw_wait)
            except (TypeError, ValueError):
                return self._error_tool_result("INVALID_ARGS", f"invalid wait_s value: {raw_wait!r}")
            if not math.isfinite(wait_val) or wait_val < 0.0 or wait_val > 300.0:
                return self._error_tool_result("INVALID_ARGS", f"wait_s out of allowed range [0, 300]: {raw_wait!r}")
            payload = self.manager.execute(
                "cycle",
                device_id=device_id,
                port=port,
                wait_s=wait_val,
                auto_wait=bool(args.get("auto_wait", True)),
                force=bool(args.get("force", False)),
                source=source,
            )
        else:
            return self._error_tool_result("UNKNOWN_TOOL", f"Unknown tool: {name}")

        is_err = not bool(payload.get("ok", False))
        return {
            "isError": is_err,
            "structuredContent": payload,
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        }

    def _handle_jsonrpc(self, body: dict[str, Any], incoming_sid: str) -> tuple[int, dict[str, Any] | None, dict[str, str]]:
        extra_headers: dict[str, str] = {}
        method = body.get("method")
        has_id = "id" in body and body.get("id") is not None
        req_id = body.get("id")
        params = body.get("params") if isinstance(body.get("params"), dict) else {}

        if not isinstance(method, str) or not method:
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32600, "message": "Invalid Request: missing method"},
            }, extra_headers

        # JSON-RPC 通知类方法（兼容无 id 返回 202、带 id 返回 200）
        if method.startswith("notifications/"):
            if not has_id:
                return 202, None, extra_headers
            return 200, {"jsonrpc": "2.0", "id": req_id, "result": {}}, extra_headers

        if method == "initialize":
            proto = negotiate_protocol_version(params.get("protocolVersion"))
            sid = incoming_sid or self._register_session()
            extra_headers["mcp-session-id"] = sid
            result = {
                "protocolVersion": proto,
                "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
                "serverInfo": {"name": APP_ID, "version": VERSION},
            }
            return 200, {"jsonrpc": "2.0", "id": req_id, "result": result}, extra_headers

        if method == "ping":
            return 200, {"jsonrpc": "2.0", "id": req_id, "result": {}}, extra_headers

        if method == "tools/list":
            return 200, {"jsonrpc": "2.0", "id": req_id, "result": {"tools": _tool_definitions()}}, extra_headers

        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            tool_args = params.get("arguments") or {}
            res = self._handle_tool_call(tool_name, tool_args)
            return 200, {"jsonrpc": "2.0", "id": req_id, "result": res}, extra_headers

        if method == "resources/list":
            return 200, {"jsonrpc": "2.0", "id": req_id, "result": {"resources": _resource_definitions()}}, extra_headers

        if method == "resources/read":
            uri = str(params.get("uri") or "")
            if uri == "usb-switch://config/policy":
                text = json.dumps(self._policy_payload(), ensure_ascii=False, indent=2)
                mime = "application/json"
            elif uri == "usb-switch://status/current":
                text = json.dumps(self.manager.list_devices(), ensure_ascii=False, indent=2)
                mime = "application/json"
            elif uri == "usb-switch://docs/setup-zh":
                text = self._read_doc("zh")
                mime = "text/markdown"
            elif uri == "usb-switch://docs/setup-en":
                text = self._read_doc("en")
                mime = "text/markdown"
            else:
                return 200, {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": f"Unknown resource URI: {uri}"},
                }, extra_headers
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"contents": [{"uri": uri, "mimeType": mime, "text": text}]},
            }, extra_headers

        if method == "prompts/list":
            return 200, {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": _prompt_definitions()}}, extra_headers

        if method == "prompts/get":
            pname = str(params.get("name") or "")
            if pname != "control_switch":
                return 200, {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": f"Unknown prompt: {pname}"},
                }, extra_headers
            pargs = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            action = str(pargs.get("action") or "status")
            dev_id = str(pargs.get("device_id") or "")
            text = (
                f"First call switch_get_policy to inspect config, rate limits, cooldowns, and live quota"
                f"{f' for switch ({dev_id})' if dev_id else ''}. Then use switch_status and perform action "
                f"'{action}' safely. Never automatically set force=true after RATE_LIMITED, COOLDOWN_ACTIVE, "
                f"or BUSY without explicit human user confirmation."
            )
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "description": "Guided safe USB switch control prompt",
                    "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
                },
            }, extra_headers

        return 200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }, extra_headers

    def _health_payload(self) -> dict[str, Any]:
        snap = self.manager.get_snapshot()
        return {
            "ok": True,
            "app": APP_ID,
            "version": VERSION,
            "active_device": snap.get("device_id", ""),
            "endpoint": snap.get("endpoint", ""),
            "state": snap.get("status", "unknown"),
        }

    def _make_handler(self):
        srv = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

            def _send_json(self, code: int, payload: dict[str, Any] | None, extra_headers: dict[str, str] | None = None) -> None:
                raw = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                if payload is not None:
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                if extra_headers:
                    for k, v in extra_headers.items():
                        self.send_header(k, v)
                self.end_headers()
                if raw:
                    self.wfile.write(raw)

            def _check_security_headers(self) -> bool:
                host_hdr = self.headers.get("Host") or ""
                if not is_allowed_host_header(host_hdr):
                    self._send_json(403, {"ok": False, "error": "Forbidden Host header"})
                    return False
                origin_hdr = self.headers.get("Origin") or ""
                if origin_hdr and not is_allowed_origin_header(origin_hdr):
                    self._send_json(403, {"ok": False, "error": "Forbidden Origin header"})
                    return False
                return True

            def _path_only(self) -> str:
                return urlparse(self.path).path.rstrip("/") or "/"

            def do_GET(self) -> None:  # noqa: N802
                if not self._check_security_headers():
                    return
                path = self._path_only()
                if path == "/healthz":
                    self._send_json(200, srv._health_payload())
                    return
                if path == "/mcp":
                    self._send_json(
                        405,
                        {"ok": False, "error": "Method Not Allowed: use POST /mcp"},
                        {"Allow": "POST, DELETE"},
                    )
                    return
                self._send_json(404, {"ok": False, "error": "Not Found"})

            def do_DELETE(self) -> None:  # noqa: N802
                if not self._check_security_headers():
                    return
                path = self._path_only()
                if path != "/mcp":
                    self._send_json(404, {"ok": False, "error": "Not Found"})
                    return
                if not srv._check_auth(self.headers.get("Authorization") or ""):
                    self._send_json(401, {"ok": False, "error": "Unauthorized"}, {"WWW-Authenticate": "Bearer"})
                    return
                sid = self.headers.get("mcp-session-id") or ""
                srv._delete_session(sid)
                self._send_json(200, {"ok": True, "closed": bool(sid)})

            def do_POST(self) -> None:  # noqa: N802
                if not self._check_security_headers():
                    return
                path = self._path_only()
                if path == "/healthz":
                    self._send_json(200, srv._health_payload())
                    return
                if path != "/mcp":
                    self._send_json(404, {"ok": False, "error": "Not Found"})
                    return
                if not srv._check_auth(self.headers.get("Authorization") or ""):
                    self._send_json(401, {"ok": False, "error": "Unauthorized"}, {"WWW-Authenticate": "Bearer"})
                    return
                ctype = (self.headers.get("Content-Type") or "").lower()
                if "application/json" not in ctype:
                    self._send_json(415, {"ok": False, "error": "Unsupported Media Type: expected application/json"})
                    return
                raw_len = self.headers.get("Content-Length")
                try:
                    length = int(raw_len) if raw_len is not None else 0
                except ValueError:
                    self._send_json(400, {"ok": False, "error": "Invalid Content-Length"})
                    return
                if length < 0 or length > MAX_BODY_BYTES:
                    self._send_json(413, {"ok": False, "error": f"Payload Too Large (max {MAX_BODY_BYTES} bytes)"})
                    return
                raw_body = self.rfile.read(length) if length > 0 else b""
                if len(raw_body) > MAX_BODY_BYTES:
                    self._send_json(413, {"ok": False, "error": f"Payload Too Large (max {MAX_BODY_BYTES} bytes)"})
                    return
                try:
                    parsed = json.loads(raw_body.decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as exc:
                    self._send_json(
                        200,
                        {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}},
                    )
                    return
                if not isinstance(parsed, dict):
                    self._send_json(
                        200,
                        {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request: object expected"}},
                    )
                    return

                incoming_sid = self.headers.get("mcp-session-id") or ""
                code, resp_obj, extra = srv._handle_jsonrpc(parsed, incoming_sid)
                self._send_json(code, resp_obj, extra)

        return Handler
