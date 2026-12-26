# -*- coding: utf-8 -*-
"""控制面板渲染（DPI 缩放/热区/下拉行高/文本截断）与设置窗口 --ui-check 单元测试。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(TESTS_DIR), str(SRC)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _cleanup  # noqa: E402, F401
from PIL import Image, ImageDraw  # noqa: E402
import panel_render  # noqa: E402
from settings_ui import build_mcp_client_snippet  # noqa: E402
import main as app_main  # noqa: E402


class TestPanelAndUi(unittest.TestCase):
    def test_dpi_scaled_rendering_and_hit_test_alignment(self) -> None:
        for sc in (1.0, 1.25, 1.5, 2.0):
            img = panel_render.render_panel(
                status="on",
                port="MOCK-1",
                last_cmd="A0 01 03 A4",
                last_rx="A0 01 01 A2",
                last_source="mcp:harness",
                cooldown_s=3.5,
                mcp_info={"running": True, "port": 23380},
                tunnel_info={"online": 1, "total": 2},
                scale=sc,
            )
            self.assertEqual(img.size, panel_render.panel_size(sc))
            self.assertIn("help", panel_render.LOGICAL_BUTTONS)
            self.assertNotIn("lock", panel_render.LOGICAL_BUTTONS)
            for name in panel_render.LOGICAL_BUTTONS:
                x1, y1, x2, y2 = panel_render.button_rect(name, sc)
                self.assertEqual(panel_render.hit_test((x1 + x2) // 2, (y1 + y2) // 2, sc), name)

    def test_port_menu_single_source_item_height_and_hit_index(self) -> None:
        self.assertEqual(panel_render.PORT_MENU_ITEM_H, 34)
        ports = ["MOCK-1", "MOCK-2", "MOCK-3", "MOCK-4"]
        for sc in (1.0, 1.5):
            img = panel_render.render_port_menu(ports, "MOCK-2", scale=sc, hover_idx=2)
            ih = panel_render.port_menu_item_height(sc)
            pad = panel_render.port_menu_pad(sc)
            self.assertEqual(img.height, len(ports) * ih + pad * 2)
            for idx in range(len(ports)):
                cy = pad + idx * ih + ih // 2
                self.assertEqual(panel_render.port_menu_hit_index(cy, len(ports), sc), idx)

    def test_fit_text_never_overflows_max_width(self) -> None:
        img = Image.new("RGB", (400, 100))
        d = ImageDraw.Draw(img)
        font = panel_render._font("ui", 12)
        long_msg = "无法打开串口端口，请检查设备占用情况以及系统驱动状态并尝试重新插拔适配器和重启服务" * 3
        clipped = panel_render.fit_text(d, long_msg, font, 160)
        self.assertTrue(clipped.endswith("…"))
        self.assertLessEqual(panel_render._tw(d, clipped, font), 160)

    def test_cmd_meaning_has_corrected_nofb_on_frame(self) -> None:
        self.assertIn("A0 01 01 A2", panel_render.CMD_MEANING_KEY)
        self.assertNotIn("A0 01 00 A2", panel_render.CMD_MEANING_KEY)

    def test_mcp_client_snippet_generation(self) -> None:
        import json

        no_auth = json.loads(build_mcp_client_snippet("http://127.0.0.1:23380/mcp", auth_enabled=False))
        self.assertEqual(no_auth["mcpServers"]["usb-switch"]["url"], "http://127.0.0.1:23380/mcp")
        self.assertNotIn("headers", no_auth["mcpServers"]["usb-switch"])

        with_auth = json.loads(
            build_mcp_client_snippet("http://127.0.0.1:22380/mcp", auth_enabled=True, token="tok_abc")
        )
        self.assertEqual(
            with_auth["mcpServers"]["usb-switch"]["headers"]["Authorization"],
            "Bearer tok_abc",
        )

    def test_non_ascii_text_never_uses_mono_font_in_chinese_mode(self) -> None:
        from template.i18n import i18n

        # 1. 纯 ASCII 用等宽，中文/非 ASCII 必须自动切 UI 字体（杜绝 consola 豆腐块）
        self.assertEqual(panel_render.select_font_kind("1/1", prefer_mono=True, bold=True), "mono_b")
        self.assertEqual(panel_render.select_font_kind("A0 01 03 A4", prefer_mono=True, bold=True), "mono_b")
        self.assertEqual(panel_render.select_font_kind("面板点击", prefer_mono=True, bold=True), "ui_b")
        self.assertEqual(panel_render.select_font_kind("选择端口", prefer_mono=True, bold=True), "ui_b")
        self.assertEqual(panel_render.select_font_kind("0/1 已连接", prefer_mono=True, bold=True), "ui_b")

        # 2. 拦截 ImageDraw.ImageDraw.text 审计整张中文面板渲染：绝无任何中文字符送入 consola 字体
        i18n.init("zh")
        offending: list[tuple[str, str]] = []
        orig_text = ImageDraw.ImageDraw.text

        def _audited_text(draw_self, xy, text, *args, **kwargs):
            font = kwargs.get("font")
            if font is not None and any("\u4e00" <= ch <= "\u9fff" for ch in str(text)):
                fpath = str(getattr(font, "path", "") or "").lower()
                if "consola" in fpath or "cour" in fpath or "lucon" in fpath:
                    offending.append((str(text), fpath))
            return orig_text(draw_self, xy, text, *args, **kwargs)

        ImageDraw.ImageDraw.text = _audited_text
        try:
            panel_render.render_panel(
                status="on",
                port="",
                device_name="实验室 USB 开关",
                last_cmd="A0 01 03 A4",
                last_rx="A0 01 01 A2",
                last_source="gui",
                cooldown_s=2.5,
                mcp_info={"running": True, "port": 23380},
                tunnel_info={"online": 0, "total": 1},
                scale=1.0,
            )
            panel_render.render_panel(
                status="error",
                port="MOCK-1",
                last_source="tray",
                mcp_info={"running": False, "last_error": "端口被占用"},
                tunnel_info={"online": 1, "total": 1},
                message="串口被占用，请释放后重试",
                scale=1.25,
            )
        finally:
            ImageDraw.ImageDraw.text = orig_text
        self.assertEqual(offending, [], f"Chinese text routed to monospace font: {offending}")

    def test_settings_ui_no_direct_win_after_and_apply_mcp_restarts_before_saving(self) -> None:
        import tkinter as tk
        from settings_ui import SettingsWindow
        from switch_manager import DEFAULT_CONFIG, SwitchManager
        from mcp_http_server import TokenStore

        # 1. 静态确认 settings_ui.py 中不再存在 self.win.after 跨线程直调
        src_text = (SRC / "settings_ui.py").read_text(encoding="utf-8")
        self.assertNotIn("self.win.after(", src_text)

        # 2. 行为验证：_apply_mcp 必须先 mcp_server.restart 再 on_config_saved，且端口变更时重连在线隧道
        order: list[str] = []
        posted: list[object] = []

        class _FakeMcp:
            def __init__(self) -> None:
                self.port = 23380
                self.auth = False

            def status_snapshot(self):
                return {"running": True, "port": self.port, "mcp_url": f"http://127.0.0.1:{self.port}/mcp", "last_error": ""}

            def restart(self, *, port=None, auth_enabled=None):
                order.append(f"restart:{port}")
                self.port = int(port)
                self.auth = bool(auth_enabled)
                return True, f"listening on 127.0.0.1:{self.port}"

            def stop(self):
                order.append("stop")

        class _FakeTunnels:
            def __init__(self) -> None:
                self.events: list[str] = []

            def summary(self):
                return {
                    "online": 1,
                    "total": 1,
                    "any_online": True,
                    "items": [{"key": "u@h:22:22380", "name": "VM1", "connected": True}],
                }

            def disconnect_target(self, target, stop_adopted=True):
                self.events.append(f"disconnect:{target['name']}")

            def connect_target(self, target):
                self.events.append(f"connect:{target['name']}")
                return True, "ok"

        with _cleanup.scratch("settings-mcp-order") as td:
            cfg = dict(DEFAULT_CONFIG)
            cfg["targets"] = [{"name": "VM1", "user": "u", "host": "h", "port": 22, "key": "", "remote_port": 22380, "enabled": True}]
            mgr = SwitchManager(cfg, state_path=Path(td) / "state.json")
            tstore = TokenStore(Path(td) / "mcp.token")
            fmcp = _FakeMcp()
            ftun = _FakeTunnels()
            done = __import__("threading").Event()

            def _on_save(new_cfg):
                order.append(f"save:{fmcp.status_snapshot()['port']}")
                mgr.update_config(new_cfg, persist=False)

            def _on_ui_post(fn):
                posted.append(fn)
                done.set()

            root = tk.Tk()
            root.withdraw()
            try:
                sw = SettingsWindow(
                    root,
                    manager=mgr,
                    mcp_server=fmcp,
                    tunnel_manager=ftun,
                    token_store=tstore,
                    autostart_api=app_main.autostart,
                    docs_dir=ROOT / "docs",
                    on_config_saved=_on_save,
                    on_language_changed=lambda _l: None,
                    on_check_update=lambda: None,
                    on_download_update=lambda: None,
                    on_open_logs=lambda: None,
                    on_ui_post=_on_ui_post,
                )
                sw.mcp_port_var.set("23381")
                sw._apply_mcp()
                self.assertEqual(order, ["restart:23381", "save:23381"])
                self.assertTrue(done.wait(timeout=3.0))
                self.assertEqual(ftun.events, ["disconnect:VM1", "connect:VM1"])

                # 取消勾选「启用 MCP 服务」-> 调用 mcp_server.stop() 并持久化 enabled=False
                order.clear()
                sw.mcp_enabled_var.set(False)
                sw._apply_mcp()
                self.assertEqual(order[0], "stop")
                self.assertFalse(mgr.get_config()["mcp"]["enabled"])

                # 重新勾选「启用 MCP 服务」-> 重新启动 MCP 并持久化 enabled=True
                order.clear()
                sw.mcp_enabled_var.set(True)
                sw._apply_mcp()
                self.assertEqual(order, ["restart:23381", "save:23381"])
                self.assertTrue(mgr.get_config()["mcp"]["enabled"])
                sw.close()
            finally:
                root.destroy()

    def test_port_menu_toggle_debounce_prevents_flicker_reopen(self) -> None:
        import time

        class _FakeWin:
            def __init__(self) -> None:
                self.alive = True

            def winfo_exists(self) -> bool:
                return self.alive

            def destroy(self) -> None:
                self.alive = False

        with _cleanup.scratch("port-menu-debounce") as td:
            root_dir = Path(td)
            app = app_main.SwitchPanelApp(
                log=lambda *_a: None,
                open_log_dir=lambda: None,
                start_minimized=True,
                config_path=root_dir / "config.json",
                state_path=root_dir / "state.json",
                token_path=root_dir / "mcp.token",
                runtime_path=root_dir / "runtime.json",
            )
            opened = {"count": 0}

            def _fake_open() -> None:
                opened["count"] += 1
                app._port_menu_win = _FakeWin()

            app._open_port_menu = _fake_open  # type: ignore[method-assign]

            # 1. 首次点击 -> 打开
            app._toggle_port_menu()
            self.assertEqual(opened["count"], 1)
            self.assertIsNotNone(app._port_menu_win)

            # 2. 模拟第二次点击触发的 <FocusOut> 先关闭弹窗，20ms 内 Canvas <Button-1> 到达 -> 不得重弹
            app._close_port_menu(from_focusout=True)
            self.assertIsNone(app._port_menu_win)
            time.sleep(0.02)
            app._toggle_port_menu()
            self.assertEqual(opened["count"], 1)
            self.assertIsNone(app._port_menu_win)

            # 3. 超过 250ms 后再次点击 -> 正常弹出
            app._port_menu_focusout_at = time.monotonic() - 0.30
            app._toggle_port_menu()
            self.assertEqual(opened["count"], 2)
            self.assertIsNotNone(app._port_menu_win)

            # 4. 选中端口关闭（from_focusout=False）后立即再次点击 -> 正常弹出，不被误吞
            app._close_port_menu(from_focusout=False)
            app._toggle_port_menu()
            self.assertEqual(opened["count"], 3)
            self.assertIsNotNone(app._port_menu_win)

            # 5. 窗口仍存活（未先 FocusOut）时再次点击 -> 直接关闭不重开
            app._toggle_port_menu()
            self.assertEqual(opened["count"], 3)
            self.assertIsNone(app._port_menu_win)

    def test_help_window_two_tabs_and_port_substitution(self) -> None:
        import tkinter as tk
        from settings_ui import HelpWindow
        from template.i18n import i18n

        i18n.init("zh")
        root = tk.Tk()
        root.withdraw()
        try:
            hw = HelpWindow(root, docs_dir=ROOT / "docs", mcp_port=24444, initial_tab=0)
            root.update_idletasks()
            self.assertEqual(hw.verify_widgets(), [])
            guide_txt = hw.guide_text.get("1.0", "end-1c")
            setup_txt = hw.integration_text.get("1.0", "end-1c")
            self.assertIn("快速上手", guide_txt)
            self.assertNotIn("## ", guide_txt)
            self.assertIn("127.0.0.1:24444", setup_txt)
            hw.close()
        finally:
            root.destroy()

    def test_ui_check_builds_panel_and_four_tab_settings_cleanly(self) -> None:
        rc = app_main.cmd_ui_check()
        self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
