# -*- coding: utf-8 -*-
"""Streamable HTTP MCP 服务端单元测试：协议契约、安全头、Token 隔离、业务错误与热重启。"""
from __future__ import annotations

import http.client
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(TESTS_DIR), str(SRC)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _cleanup  # noqa: E402
from drivers.mock_driver import MockSwitchDriver  # noqa: E402
from mcp_http_server import MAX_BODY_BYTES, McpHttpServer, TokenStore  # noqa: E402
from switch_manager import SwitchManager  # noqa: E402


def _raw_http(port: int, method: str, path: str, *, headers: dict[str, str] | None = None, body: bytes | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, dict(resp.getheaders()), data
    finally:
        conn.close()


class TestMcpHttpServer(unittest.TestCase):
    def _make_stack(self, td: Path, *, auth_enabled: bool = False):
        drv = MockSwitchDriver()
        cfg = {
            "active_device_id": "dev1",
            "devices": [
                {
                    "id": "dev1",
                    "name": "Lab Switch",
                    "driver": "mock",
                    "options": {"endpoint": "MOCK-A", "port": "MOCK-A", "initial_state": "off"},
                    "guard": {"min_interval_s": 0.0, "off_to_on_min_s": 0.0, "window_s": 600.0, "max_ops_in_window": 10},
                }
            ],
        }
        mgr = SwitchManager(cfg, state_path=td / "state.json", driver_resolver=lambda _k: drv)
        tstore = TokenStore(td / "mcp.token")
        srv = McpHttpServer(
            mgr,
            port=0,
            auth_enabled=auth_enabled,
            token_store=tstore,
            runtime_path=td / "runtime.json",
            docs_dir=ROOT / "docs",
        )
        ok, _ = srv.start()
        self.assertTrue(ok)
        return mgr, tstore, srv, srv.status_snapshot()["port"]

    def test_security_headers_methods_and_body_limit(self) -> None:
        with _cleanup.scratch("mcp-sec") as td:
            _mgr, _ts, srv, port = self._make_stack(Path(td))
            try:
                # GET /healthz
                code, hdrs, body = _raw_http(port, "GET", "/healthz")
                self.assertEqual(code, 200)
                self.assertTrue(json.loads(body)["ok"])
                self.assertNotIn("Access-Control-Allow-Origin", hdrs)

                # GET /mcp -> 405 + Allow: POST, DELETE
                code, hdrs, _ = _raw_http(port, "GET", "/mcp")
                self.assertEqual(code, 405)
                self.assertIn("POST", hdrs.get("Allow", ""))
                self.assertIn("DELETE", hdrs.get("Allow", ""))

                # 恶意 Host -> 403
                code, _, _ = _raw_http(port, "GET", "/healthz", headers={"Host": "evil.example.com"})
                self.assertEqual(code, 403)

                # 恶意 Origin -> 403
                code, _, _ = _raw_http(
                    port, "POST", "/mcp",
                    headers={"Content-Type": "application/json", "Origin": "https://evil.example.com"},
                    body=b"{}",
                )
                self.assertEqual(code, 403)

                # 错误 Content-Type -> 415
                code, _, _ = _raw_http(port, "POST", "/mcp", headers={"Content-Type": "text/plain"}, body=b"{}")
                self.assertEqual(code, 415)

                # 超大请求体 -> 413
                code, _, _ = _raw_http(
                    port, "POST", "/mcp",
                    headers={"Content-Type": "application/json", "Content-Length": str(MAX_BODY_BYTES + 10)},
                    body=b"",
                )
                self.assertEqual(code, 413)
            finally:
                srv.stop()
            self.assertFalse((Path(td) / "runtime.json").exists())

    def test_protocol_negotiation_notifications_tools_resources_prompts(self) -> None:
        with _cleanup.scratch("mcp-proto") as td:
            mgr, _ts, srv, port = self._make_stack(Path(td))
            try:
                # 1. initialize 未知高版本 -> 降级为 2025-03-26
                code, hdrs, body = _raw_http(
                    port, "POST", "/mcp",
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({
                        "jsonrpc": "2.0", "id": 1, "method": "initialize",
                        "params": {"protocolVersion": "2099-01-01", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
                    }).encode("utf-8"),
                )
                self.assertEqual(code, 200)
                sid = hdrs.get("mcp-session-id")
                self.assertTrue(sid)
                self.assertEqual(json.loads(body)["result"]["protocolVersion"], "2025-03-26")

                # 2. notifications/initialized 无 id -> 202；带 id -> 200
                code, _, body = _raw_http(
                    port, "POST", "/mcp",
                    headers={"Content-Type": "application/json", "mcp-session-id": sid},
                    body=json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}).encode("utf-8"),
                )
                self.assertEqual(code, 202)
                self.assertEqual(body, b"")

                code, _, body = _raw_http(
                    port, "POST", "/mcp",
                    headers={"Content-Type": "application/json", "mcp-session-id": sid},
                    body=json.dumps({"jsonrpc": "2.0", "id": 2, "method": "notifications/initialized", "params": {}}).encode("utf-8"),
                )
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(body)["result"], {})

                # 3. tools/list 必须暴露全部 7 个工具，描述不含电源/锁定耦合词，且强化 force 防 AI 滥用
                code, _, body = _raw_http(
                    port, "POST", "/mcp",
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}}).encode("utf-8"),
                )
                tools_list = json.loads(body)["result"]["tools"]
                tool_names = {item["name"] for item in tools_list}
                self.assertEqual(
                    tool_names,
                    {
                        "switch_get_policy",
                        "switch_list_devices",
                        "switch_status",
                        "switch_on",
                        "switch_off",
                        "switch_toggle",
                        "switch_cycle",
                    },
                )
                joined_desc = " ".join(json.dumps(item, ensure_ascii=False) for item in tools_list).lower()
                for forbidden in ("power", "vbus", "discharge", "manual lock", "manual_lock"):
                    self.assertNotIn(forbidden, joined_desc)
                by_name = {item["name"]: item for item in tools_list}
                pol_desc = by_name["switch_get_policy"]["description"].lower()
                for kw in ("config", "policy", "rate limit", "cooldown", "quota"):
                    self.assertIn(kw, pol_desc)
                force_desc = by_name["switch_on"]["inputSchema"]["properties"]["force"]["description"].lower()
                self.assertIn("busy", force_desc)
                self.assertIn("must not", force_desc)
                self.assertIn("force", by_name["switch_status"]["inputSchema"]["properties"])

                # 3b. /healthz 正常返回且不含 manual_lock 字段
                code_h, _, body_h = _raw_http(port, "GET", "/healthz")
                self.assertEqual(code_h, 200)
                health_obj = json.loads(body_h)
                self.assertTrue(health_obj["ok"])
                self.assertNotIn("manual_lock", health_obj)

                # 3c. switch_get_policy 返回完整配置、规范与实时配额；未知 device_id 返回 DEVICE_NOT_FOUND
                code, _, body = _raw_http(
                    port, "POST", "/mcp",
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({
                        "jsonrpc": "2.0", "id": 31, "method": "tools/call",
                        "params": {"name": "switch_get_policy", "arguments": {}},
                    }).encode("utf-8"),
                )
                self.assertEqual(code, 200)
                pol_res = json.loads(body)["result"]
                self.assertFalse(pol_res["isError"])
                pol_data = pol_res["structuredContent"]
                self.assertTrue(pol_data["ok"])
                self.assertIn("policy", pol_data)
                self.assertEqual(pol_data["policy"]["scope"], "mcp_only")
                self.assertTrue(pol_data["policy"]["manual_ui_exempt"])
                self.assertEqual(pol_data["policy"]["cycle_quota_cost"], 2)
                self.assertIn("BUSY", pol_data["policy"]["error_codes"])
                self.assertEqual(pol_data["devices"][0]["device_id"], "dev1")
                self.assertIn("ops_remaining_in_window", pol_data["devices"][0]["live"])

                code, _, body = _raw_http(
                    port, "POST", "/mcp",
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({
                        "jsonrpc": "2.0", "id": 32, "method": "tools/call",
                        "params": {"name": "switch_get_policy", "arguments": {"device_id": "unknown-id"}},
                    }).encode("utf-8"),
                )
                pol_miss = json.loads(body)["result"]
                self.assertTrue(pol_miss["isError"])
                self.assertEqual(pol_miss["structuredContent"]["error_code"], "DEVICE_NOT_FOUND")

                # 4. tools/call switch_on 成功
                code, _, body = _raw_http(
                    port, "POST", "/mcp",
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({
                        "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                        "params": {"name": "switch_on", "arguments": {"caller": "unit-test"}},
                    }).encode("utf-8"),
                )
                res4 = json.loads(body)["result"]
                self.assertFalse(res4["isError"])
                self.assertEqual(res4["structuredContent"]["state"], "on")

                # 5. 业务拒绝（PORT_MISMATCH）-> HTTP 200 + isError=True + structuredContent.error_code
                code, _, body = _raw_http(
                    port, "POST", "/mcp",
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({
                        "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                        "params": {"name": "switch_off", "arguments": {"port": "UNBOUND-99"}},
                    }).encode("utf-8"),
                )
                self.assertEqual(code, 200)
                res5 = json.loads(body)["result"]
                self.assertTrue(res5["isError"])
                self.assertEqual(res5["structuredContent"]["error_code"], "PORT_MISMATCH")

                # 5b. switch_cycle 非法 wait_s 防呆校验 -> HTTP 200 + isError=True + INVALID_ARGS
                for bad_wait in ("not-a-number", -1.0, 999.0, True, "Infinity", "NaN"):
                    code, _, body = _raw_http(
                        port, "POST", "/mcp",
                        headers={"Content-Type": "application/json"},
                        body=json.dumps({
                            "jsonrpc": "2.0", "id": 6, "method": "tools/call",
                            "params": {"name": "switch_cycle", "arguments": {"wait_s": bad_wait}},
                        }).encode("utf-8"),
                    )
                    self.assertEqual(code, 200)
                    res_bad = json.loads(body)["result"]
                    self.assertTrue(res_bad["isError"])
                    self.assertEqual(res_bad["structuredContent"]["error_code"], "INVALID_ARGS")

                # 6. resources/list & resources/read & prompts/list & prompts/get
                for method, params in (
                    ("resources/list", {}),
                    ("resources/read", {"uri": "usb-switch://config/policy"}),
                    ("resources/read", {"uri": "usb-switch://status/current"}),
                    ("resources/read", {"uri": "usb-switch://docs/setup-zh"}),
                    ("prompts/list", {}),
                    ("prompts/get", {"name": "control_switch", "arguments": {"action": "status"}}),
                ):
                    code, _, body = _raw_http(
                        port, "POST", "/mcp",
                        headers={"Content-Type": "application/json"},
                        body=json.dumps({"jsonrpc": "2.0", "id": 9, "method": method, "params": params}).encode("utf-8"),
                    )
                    self.assertEqual(code, 200)
                    parsed_res = json.loads(body)
                    self.assertIn("result", parsed_res)
                    if method == "prompts/get":
                        prompt_txt = parsed_res["result"]["messages"][0]["content"]["text"]
                        self.assertIn("switch_get_policy", prompt_txt)
                        self.assertIn("force=true", prompt_txt)

                # 7. DELETE /mcp
                code, _, body = _raw_http(port, "DELETE", "/mcp", headers={"mcp-session-id": sid})
                self.assertEqual(code, 200)
                self.assertTrue(json.loads(body)["closed"])
            finally:
                srv.stop()

    def test_token_auth_isolation_and_hot_restart(self) -> None:
        with _cleanup.scratch("mcp-auth") as td:
            _mgr, tstore, srv, port = self._make_stack(Path(td), auth_enabled=True)
            try:
                token = tstore.load()
                self.assertTrue(len(token) >= 20)
                # runtime.json 绝对不含明文 token
                rt_text = (Path(td) / "runtime.json").read_text(encoding="utf-8")
                self.assertNotIn(token, rt_text)
                self.assertTrue(json.loads(rt_text)["auth_required"])

                # /healthz 免鉴权
                code, _, _ = _raw_http(port, "GET", "/healthz")
                self.assertEqual(code, 200)

                # 无 token -> 401
                code, _, _ = _raw_http(
                    port, "POST", "/mcp",
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8"),
                )
                self.assertEqual(code, 401)

                # 正确 Bearer token -> 200，且 switch_get_policy / config/policy 零敏感泄露（不含 token 或 SSH 凭据）
                srv.tunnel_summary_getter = lambda: {
                    "total": 1,
                    "online": 1,
                    "any_online": True,
                    "items": [{"name": "VM-Secret", "user": "secret_ssh_user", "host": "10.99.88.77", "key": r"C:\keys\id_secret"}],
                }
                code, _, body = _raw_http(
                    port, "POST", "/mcp",
                    headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
                    body=json.dumps({
                        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": "switch_get_policy", "arguments": {}},
                    }).encode("utf-8"),
                )
                self.assertEqual(code, 200)
                raw_pol = body.decode("utf-8")
                for secret in (token, "secret_ssh_user", "10.99.88.77", "id_secret"):
                    self.assertNotIn(secret, raw_pol)
                pol_sc = json.loads(raw_pol)["result"]["structuredContent"]
                self.assertTrue(pol_sc["mcp"]["auth_required"])
                self.assertEqual(pol_sc["tunnels"], {"total": 1, "online": 1, "any_online": True})

                # 端口冲突不崩溃，stop() 后清空 last_error
                conflict_srv = McpHttpServer(_mgr, port=port)
                ok_c, err_c = conflict_srv.start()
                self.assertFalse(ok_c)
                self.assertIn(str(port), err_c)
                conflict_srv.stop()
                self.assertEqual(conflict_srv.status_snapshot()["last_error"], "")

                # 热重启切换新端口
                ok_r, _ = srv.restart(port=0, auth_enabled=False)
                self.assertTrue(ok_r)
                new_port = srv.status_snapshot()["port"]
                code, _, _ = _raw_http(new_port, "GET", "/healthz")
                self.assertEqual(code, 200)
            finally:
                srv.stop()


if __name__ == "__main__":
    unittest.main()
