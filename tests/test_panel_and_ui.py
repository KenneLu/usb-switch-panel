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

    def test_panel_shows_mcp_quota_full_and_notice_text(self) -> None:
        from template.i18n import i18n

        orig_text = ImageDraw.ImageDraw.text
        for lang, expect_row, expect_full, forbid_ready in (
            ("zh", "来源 / MCP 护栏", "MCP 配额满 20/20", "MCP 就绪"),
            ("en", "Source / MCP Guard", "MCP full 20/20", "MCP ready"),
        ):
            i18n.init(lang)
            drawn: list[str] = []

            def _capture(draw_self, xy, text, *args, **kwargs):
                drawn.append(str(text))
                return orig_text(draw_self, xy, text, *args, **kwargs)

            ImageDraw.ImageDraw.text = _capture
            try:
                panel_render.render_panel(
                    status="on",
                    port="MOCK-1",
                    last_source="mcp:bot",
                    cooldown_s=0.0,
                    ops_used=20,
                    max_ops=20,
                    notice="探测完成：已绑定 MOCK-1（已开启）",
                    notice_level="info",
                    scale=1.0,
                )
            finally:
                ImageDraw.ImageDraw.text = orig_text

            self.assertIn(expect_row, drawn)
            self.assertIn(expect_full, drawn)
            self.assertNotIn(forbid_ready, drawn)
            self.assertTrue(any("MOCK-1" in s and "探测完成" in s for s in drawn), drawn)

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

            def disconnect_all(self, stop_adopted=True):
                pass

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

            def disconnect_target(self, target, stop_adopted=True, local_port=None):
                self.events.append(f"disconnect:{target['name']}:{local_port}")

            def disconnect_targets(self, targets, stop_adopted=True, local_port=None):
                self.events.append(f"disconnect_targets:{len(targets)}:{stop_adopted}:{local_port}")

            def disconnect_all(self, stop_adopted=True):
                self.events.append(f"disconnect_all:{stop_adopted}")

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
                self.assertEqual(ftun.events, ["disconnect:VM1:23380", "connect:VM1"])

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
                # 局部「恢复默认参数」：重置当前开关波特率/超时/保护参数为推荐值（max_ops=20, ttl=2.0），保留 id/name/port
                sw.dev_name_var.set("自定义测试开关")
                sw.dev_port_var.set("MOCK_PORT")
                sw.dev_baud_var.set("115200")
                sw.dev_max_ops_var.set("3")
                sw.dev_cache_ttl_var.set("9.5")
                sw._save_device()
                sw._restore_device_defaults()
                restored_dev = mgr.get_config()["devices"][0]
                self.assertEqual(restored_dev["name"], "自定义测试开关")
                self.assertEqual(restored_dev["options"]["port"], "MOCK_PORT")
                self.assertEqual(restored_dev["options"]["baud"], 9600)
                self.assertEqual(restored_dev["guard"]["max_ops_in_window"], 20)
                self.assertEqual(restored_dev["guard"]["status_cache_ttl_s"], 2.0)

                # 全局「一键恢复默认设置」：严禁清空 switch_state.json 冷却/stuck_pid，且 MCP 重绑 23380 并重连在线隧道
                mgr._device_states[restored_dev["id"]]["history_ts"] = [12345.0]
                mgr._device_states[restored_dev["id"]]["stuck_pid"] = 42424
                mgr._persist_state()
                tstore.save("keep_my_token_secret")
                order.clear()
                ftun.events.clear()
                done.clear()
                ok_reset, _msg_reset = sw._apply_reset_all_defaults(clear_tunnels=False)
                self.assertTrue(ok_reset)
                self.assertEqual(order, ["restart:23380", "save:23380"])
                self.assertTrue(done.wait(timeout=3.0))
                self.assertEqual(ftun.events, ["disconnect:VM1:23381", "connect:VM1"])
                self.assertEqual(tstore.load(), "keep_my_token_secret")
                self.assertEqual(len(mgr.get_config()["targets"]), 1)
                # switch_state 保护计数与 stuck_pid 绝不可被恢复默认清空
                self.assertEqual(mgr._device_states[restored_dev["id"]]["history_ts"], [12345.0])
                self.assertEqual(mgr._device_states[restored_dev["id"]]["stuck_pid"], 42424)

                # 勾选清空隧道时 -> 清空 targets 并后台按旧目标快照与旧端口断开隧道
                ftun.events.clear()
                done.clear()
                ok_clear, _ = sw._apply_reset_all_defaults(clear_tunnels=True)
                self.assertTrue(ok_clear)
                self.assertEqual(mgr.get_config()["targets"], [])
                self.assertTrue(done.wait(timeout=3.0))
                self.assertIn("disconnect_targets:1:True:23380", ftun.events)

                sw.close()
            finally:
                root.destroy()

    def test_reset_all_defaults_with_real_tunnel_manager_stops_owned_and_old_port_adopted(self) -> None:
        import copy
        import io
        import threading
        import tkinter as tk
        from settings_ui import SettingsWindow
        from switch_manager import DEFAULT_CONFIG, SwitchManager
        from mcp_http_server import TokenStore
        from tunnel_manager import TunnelManager, target_key

        class _FakeProc:
            def __init__(self, cmd: list[str]) -> None:
                self.cmd = list(cmd)
                self.returncode: int | None = None
                self.terminated = False
                self.stderr = io.StringIO("")

            def poll(self):
                return self.returncode

            def terminate(self):
                self.terminated = True
                self.returncode = 0

            def kill(self):
                self.terminated = True
                self.returncode = -9

            def wait(self, timeout=None):
                return self.returncode

        class _FakePsProc:
            def __init__(self, pid: int, cmdline: list[str]) -> None:
                self.pid = pid
                self.info = {"pid": pid, "cmdline": cmdline}
                self.terminated = False

            def terminate(self):
                self.terminated = True

            def wait(self, timeout=None):
                return 0

        class _PortMcp:
            def __init__(self, port: int) -> None:
                self.port = port
                self.running = True
                self.auth_enabled = False

            def status_snapshot(self):
                return {
                    "running": self.running,
                    "port": self.port,
                    "auth_enabled": self.auth_enabled,
                    "mcp_url": f"http://127.0.0.1:{self.port}/mcp",
                    "last_error": "",
                }

            def restart(self, *, port=None, auth_enabled=None):
                if port is not None:
                    self.port = int(port)
                if auth_enabled is not None:
                    self.auth_enabled = bool(auth_enabled)
                self.running = True
                return True, f"listening on 127.0.0.1:{self.port}"

            def stop(self):
                self.running = False

        t_owned = {
            "name": "VM-Owned",
            "user": "dev",
            "host": "vm1.example.local",
            "port": 2222,
            "key": "",
            "remote_port": 22380,
            "enabled": True,
        }
        t_adopted = {
            "name": "VM-Adopted",
            "user": "dev",
            "host": "vm2.example.local",
            "port": 2222,
            "key": "",
            "remote_port": 22381,
            "enabled": True,
        }

        # 场景 1：clear_tunnels=True 必须真实终止 owned runner 与 old_port(23381) 收养态进程，绝不误杀无关隧道
        with _cleanup.scratch("reset-real-tm-clear") as td:
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            cfg["mcp"]["port"] = 23381
            cfg["targets"] = [copy.deepcopy(t_owned), copy.deepcopy(t_adopted)]
            mgr = SwitchManager(cfg, state_path=Path(td) / "state.json")
            tstore = TokenStore(Path(td) / "mcp.token")
            fmcp = _PortMcp(23381)
            spawned: list[_FakeProc] = []
            adopted_23381 = _FakePsProc(
                3101,
                ["ssh.exe", "-N", "-p", "2222", "-R", "127.0.0.1:22381:127.0.0.1:23381", "--", "dev@vm2.example.local"],
            )
            unrelated = _FakePsProc(
                3102,
                ["ssh.exe", "-N", "-p", "2222", "-R", "127.0.0.1:22333:127.0.0.1:2333", "--", "dev@vm2.example.local"],
            )
            remote_ok = {target_key(t_owned): False, target_key(t_adopted): True}

            def _spawn(cmd: list[str]) -> _FakeProc:
                p = _FakeProc(cmd)
                spawned.append(p)
                remote_ok[target_key(t_owned)] = True
                return p

            tm = TunnelManager(
                local_port_getter=lambda: fmcp.port,
                local_health_fn=lambda _p: True,
                remote_probe_fn=lambda t, _lp: remote_ok.get(target_key(t), False),
                spawn_fn=_spawn,
                process_iter_fn=lambda: [adopted_23381, unrelated],
            )
            tm.sync_targets(cfg["targets"])
            ok_conn, _ = tm.connect_target(t_owned, wait_verify_s=0.5)
            self.assertTrue(ok_conn)
            self.assertEqual(len(spawned), 1)
            tm._set_state(target_key(t_adopted), True, "adopted", "")

            done = threading.Event()
            root = tk.Tk()
            root.withdraw()
            try:
                def _on_save(new_cfg):
                    mgr.update_config(new_cfg, persist=False)
                    tm.sync_targets(new_cfg.get("targets") or [])

                sw = SettingsWindow(
                    root,
                    manager=mgr,
                    mcp_server=fmcp,
                    tunnel_manager=tm,
                    token_store=tstore,
                    autostart_api=app_main.autostart,
                    docs_dir=ROOT / "docs",
                    on_config_saved=_on_save,
                    on_language_changed=lambda _l: None,
                    on_check_update=lambda: None,
                    on_download_update=lambda: None,
                    on_open_logs=lambda: None,
                    on_ui_post=lambda _fn: done.set(),
                )
                ok_res, _ = sw._apply_reset_all_defaults(clear_tunnels=True)
                self.assertTrue(ok_res)
                self.assertTrue(done.wait(timeout=3.0))
                self.assertTrue(spawned[0].terminated)
                self.assertTrue(adopted_23381.terminated)
                self.assertFalse(unrelated.terminated)
                self.assertEqual(mgr.get_config()["targets"], [])
                sw.close()
            finally:
                root.destroy()

        # 场景 2：跨端口重置（23381 -> 23380，保留隧道）先按 old_port=23381 停旧收养态，再按新端口 23380 重建连接
        with _cleanup.scratch("reset-real-tm-rebind") as td:
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            cfg["mcp"]["port"] = 23381
            cfg["targets"] = [copy.deepcopy(t_adopted)]
            mgr = SwitchManager(cfg, state_path=Path(td) / "state.json")
            tstore = TokenStore(Path(td) / "mcp.token")
            fmcp = _PortMcp(23381)
            adopted_old = _FakePsProc(
                3201,
                ["ssh.exe", "-N", "-p", "2222", "-R", "127.0.0.1:22381:127.0.0.1:23381", "--", "dev@vm2.example.local"],
            )
            unrelated = _FakePsProc(
                3202,
                ["ssh.exe", "-N", "-p", "2222", "-R", "127.0.0.1:22333:127.0.0.1:2333", "--", "dev@vm2.example.local"],
            )
            rebuilt_procs: list[_FakeProc] = []
            probe_live = [False]

            def _spawn_new(cmd: list[str]) -> _FakeProc:
                p = _FakeProc(cmd)
                rebuilt_procs.append(p)
                probe_live[0] = True
                return p

            tm = TunnelManager(
                local_port_getter=lambda: fmcp.port,
                local_health_fn=lambda _p: True,
                remote_probe_fn=lambda _t, _lp: probe_live[0],
                spawn_fn=_spawn_new,
                process_iter_fn=lambda: [adopted_old, unrelated],
            )
            tm.sync_targets(cfg["targets"])
            tm._set_state(target_key(t_adopted), True, "adopted", "")

            done = threading.Event()
            root = tk.Tk()
            root.withdraw()
            try:
                def _on_save(new_cfg):
                    mgr.update_config(new_cfg, persist=False)
                    tm.sync_targets(new_cfg.get("targets") or [])

                sw = SettingsWindow(
                    root,
                    manager=mgr,
                    mcp_server=fmcp,
                    tunnel_manager=tm,
                    token_store=tstore,
                    autostart_api=app_main.autostart,
                    docs_dir=ROOT / "docs",
                    on_config_saved=_on_save,
                    on_language_changed=lambda _l: None,
                    on_check_update=lambda: None,
                    on_download_update=lambda: None,
                    on_open_logs=lambda: None,
                    on_ui_post=lambda _fn: done.set(),
                )
                ok_res, _ = sw._apply_reset_all_defaults(clear_tunnels=False)
                self.assertTrue(ok_res)
                self.assertTrue(done.wait(timeout=3.0))
                self.assertTrue(adopted_old.terminated)
                self.assertFalse(unrelated.terminated)
                self.assertEqual(len(rebuilt_procs), 1)
                self.assertIn("127.0.0.1:22381:127.0.0.1:23380", rebuilt_procs[0].cmd)
                self.assertTrue(tm.any_online())
                sw.close()
            finally:
                root.destroy()

    def test_port_menu_noactivate_toggle_and_configure_anchor(self) -> None:
        # 静态核验：_open_port_menu 已移除 top.focus_force() 并使用 WS_EX_NOACTIVATE
        main_src = (SRC / "main.py").read_text(encoding="utf-8")
        open_fn = main_src[main_src.index("def _open_port_menu") : main_src.index("def _on_panel_click")]
        self.assertIn("apply_noactivate_exstyle(top)", open_fn)
        self.assertNotIn("focus_force", open_fn)

        class _FakeWin:
            def __init__(self, x: int = 100, y: int = 100) -> None:
                self.alive = True
                self.x = x
                self.y = y

            def winfo_exists(self) -> bool:
                return self.alive

            def winfo_rootx(self) -> int:
                return self.x

            def winfo_rooty(self) -> int:
                return self.y

            def destroy(self) -> None:
                self.alive = False

        with _cleanup.scratch("port-menu-noactivate") as td:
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
            fake_panel = _FakeWin(200, 300)
            app._panel_win = fake_panel
            opened = {"count": 0}

            def _fake_open() -> None:
                opened["count"] += 1
                app._port_menu_win = _FakeWin()
                app._port_menu_anchor = (fake_panel.winfo_rootx(), fake_panel.winfo_rooty())

            app._open_port_menu = _fake_open  # type: ignore[method-assign]

            # 1. 首次点击 -> 打开
            app._toggle_port_menu()
            self.assertEqual(opened["count"], 1)
            self.assertIsNotNone(app._port_menu_win)

            # 2. 窗口重激活产生坐标未变的 <Configure> -> 不得误关下拉窗
            app._on_panel_configure()
            self.assertIsNotNone(app._port_menu_win)

            # 3. 二次点击端口按钮 -> 直接收起（不闪烁重弹）
            app._toggle_port_menu()
            self.assertEqual(opened["count"], 1)
            self.assertIsNone(app._port_menu_win)

            # 4. 再次打开后，主面板真正移动位置触发 <Configure> -> 自动关闭下拉窗
            app._toggle_port_menu()
            self.assertEqual(opened["count"], 2)
            fake_panel.x = 260
            app._on_panel_configure()
            self.assertIsNone(app._port_menu_win)

            # 5. 再次打开后点击面板非端口空白处 -> 自动关闭下拉窗
            app._toggle_port_menu()
            self.assertIsNotNone(app._port_menu_win)
            evt = type("E", (), {"x": 5, "y": 5})()
            app._on_panel_click(evt)
            self.assertIsNone(app._port_menu_win)

    def test_port_menu_real_tk_focus_out_and_option_click(self) -> None:
        import time
        import tkinter as tk

        with _cleanup.scratch("port-menu-real-tk") as td:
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
            app.manager.list_serial_candidates = lambda: ["MOCK-1", "MOCK-2", "MOCK-3"]  # type: ignore[method-assign]
            dispatched: list[tuple[str, str]] = []
            app._dispatch_action = lambda act, source="gui", wait_s=12.0: dispatched.append((act, source))  # type: ignore[method-assign]

            root = tk.Tk()
            root.withdraw()
            try:
                app._ui_root = root
                app._ensure_panel_window()
                assert app._panel_win is not None
                app._panel_win.attributes("-alpha", 0.0)
                app._panel_win.update()

                sibling = tk.Toplevel(root)
                sibling.attributes("-alpha", 0.0)
                sibling_entry = tk.Entry(sibling)
                sibling_entry.pack()
                sibling.update()

                def _pump_focus_check() -> None:
                    deadline = time.monotonic() + 0.12
                    while time.monotonic() < deadline:
                        root.update()
                        time.sleep(0.01)

                # 1. 打开真实下拉窗，焦点切到同进程另一个 Toplevel（模拟设置/帮助窗）-> 收起下拉
                app._open_port_menu()
                self.assertIsNotNone(app._port_menu_win)
                app._port_menu_win.attributes("-alpha", 0.0)
                app._panel_win.focus_displayof = lambda: sibling_entry  # type: ignore[method-assign]
                app._on_panel_focus_out()
                _pump_focus_check()
                self.assertIsNone(app._port_menu_win)

                # 2. 重新打开，焦点为 None（外部应用）-> 收起下拉
                app._open_port_menu()
                self.assertIsNotNone(app._port_menu_win)
                app._port_menu_win.attributes("-alpha", 0.0)
                app._panel_win.focus_displayof = lambda: None  # type: ignore[method-assign]
                app._on_panel_focus_out()
                _pump_focus_check()
                self.assertIsNone(app._port_menu_win)

                # 3. 重新打开，焦点落在弹窗内 Canvas 时触发 <FocusOut> -> 不误杀；随后真实点击第 2 项选中 MOCK-2 并关闭
                app._open_port_menu()
                self.assertIsNotNone(app._port_menu_win)
                popup = app._port_menu_win
                popup.attributes("-alpha", 0.0)
                popup.update()
                canvases = [w for w in popup.winfo_children() if isinstance(w, tk.Canvas)]
                self.assertEqual(len(canvases), 1)
                cv = canvases[0]

                app._panel_win.focus_displayof = lambda: cv  # type: ignore[method-assign]
                app._on_panel_focus_out()
                _pump_focus_check()
                self.assertIsNotNone(app._port_menu_win)

                ih = panel_render.port_menu_item_height(app._panel_scale)
                pad = panel_render.port_menu_pad(app._panel_scale)
                click_y = pad + 1 * ih + ih // 2
                cv.event_generate("<Button-1>", x=20, y=click_y)
                root.update()

                self.assertIsNone(app._port_menu_win)
                self.assertEqual(app.manager.get_snapshot()["endpoint"], "MOCK-2")
                self.assertEqual(dispatched, [("status", "gui")])

                sibling.destroy()
                app._panel_win.destroy()
            finally:
                root.destroy()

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
