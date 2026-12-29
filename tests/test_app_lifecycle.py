# -*- coding: utf-8 -*-
"""应用生命周期、参数卡、双语词表、启动顺序与公开仓卫生静态门禁测试。"""
from __future__ import annotations

import json
import os
import re
import subprocess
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
import app_params  # noqa: E402
from template import appconfig  # noqa: E402
from template.i18n import i18n  # noqa: E402

_CJK_LATIN_RE = re.compile(r"[\u4e00-\u9fff][A-Za-z]|[A-Za-z][\u4e00-\u9fff]")
_STRIP_TOKENS_RE = re.compile(r"https?://\S+|\{[^}]+\}|%[sd]|`[^`]+`|\\n")


class TestAppLifecycleAndHygiene(unittest.TestCase):
    def test_app_params_overrides_all_11_keys_and_single_version_source(self) -> None:
        required = (
            "APP_ID",
            "APP_NAME",
            "VERSION",
            "REPO_OWNER",
            "REPO_NAME",
            "EXE_NAME",
            "AUTOSTART_KEY",
            "AUTOSTART_TARGET",
            "ICON_DRAW",
            "ICON_ASSET",
            "ICON_STATE_ARTISTS",
        )
        for key in required:
            self.assertTrue(hasattr(app_params, key), f"app_params missing {key}")
        self.assertEqual(appconfig.VERSION, app_params.VERSION)
        self.assertEqual(appconfig.AUTOSTART_TARGET, "runtime")
        main_text = (SRC / "main.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r'^VERSION\s*=\s*"', main_text, re.M), "main.py must not redefine VERSION")

    def test_locales_parity_nonempty_and_cjk_latin_spacing(self) -> None:
        zh = json.loads((ROOT / "locales" / "zh.json").read_text(encoding="utf-8"))
        en = json.loads((ROOT / "locales" / "en.json").read_text(encoding="utf-8"))
        self.assertEqual(set(zh.keys()), set(en.keys()))
        for key in i18n.KEY_MIN_SET:
            self.assertIn(key, zh)
            self.assertIn(key, en)
        empty_en = [k for k, v in en.items() if not str(v).strip()]
        self.assertEqual(empty_en, [])
        bad_spacing = []
        for k, v in zh.items():
            cleaned = _STRIP_TOKENS_RE.sub(" ", str(v))
            if _CJK_LATIN_RE.search(cleaned):
                bad_spacing.append((k, v))
        self.assertEqual(bad_spacing, [], f"zh.json CJK-Latin spacing violations: {bad_spacing[:5]}")

    def test_startup_sequence_and_public_repo_hygiene(self) -> None:
        main_text = (SRC / "main.py").read_text(encoding="utf-8")
        # 1. --_serial-io-worker 必须在任何 template/PIL/tkinter 导入之前
        pos_worker = main_text.index('if "--_serial-io-worker" in sys.argv:')
        pos_template = main_text.index("from template import")
        self.assertLess(pos_worker, pos_template)

        # 2. acquire_single_instance 必须在 clear_stale_show_request / hold_exe_delete_guard / temp_kit.sweep 之前
        pos_acquire = main_text.index("acquire_single_instance(")
        pos_clear_show = main_text.index("clear_stale_show_request(")
        pos_guard = main_text.index("hold_exe_delete_guard(")
        pos_sweep = main_text.index("temp_kit.sweep(")
        self.assertLess(pos_acquire, pos_clear_show)
        self.assertLess(pos_clear_show, pos_guard)
        self.assertLess(pos_guard, pos_sweep)

        # 3. AST 检查 serial_ch340.py 零 .flush() 调用，并扫描公开仓零私有工具名/本机个人绝对路径
        import ast

        ch340_tree = ast.parse((SRC / "drivers" / "serial_ch340.py").read_text(encoding="utf-8"))
        flush_calls = [
            node.lineno
            for node in ast.walk(ch340_tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "flush"
            and not (isinstance(node.func.value, ast.Name) and node.func.value.id == "stream")
        ]
        self.assertEqual(flush_calls, [], f"serial_ch340.py contains forbidden .flush() calls at lines {flush_calls}")

        forbidden_tokens = ("SuperConnectX", "H:\\Tools", "H:/Tools", "LXY_Work")
        for py_file in sorted(SRC.rglob("*.py")):
            if "template" in py_file.parts:
                continue
            body = py_file.read_text(encoding="utf-8")
            for tok in forbidden_tokens:
                self.assertNotIn(tok, body, f"{py_file.name} contains forbidden token {tok!r}")

    def test_real_switch_panel_app_init_and_build_menu_all_states_zero_errors(self) -> None:
        import pystray
        import main as app_main
        from template.tray_icons import tray_icons
        from template.update_helper import update_helper
        from tunnel_manager import target_key

        def _walk_menu(menu_obj) -> int:
            count = 0
            for item in menu_obj.items:
                count += 1
                # 访问 pystray 动态属性，真实触发 enabled / checked 回调验证不抛异常
                _ = item.enabled
                _ = item.checked
                if item.submenu is not None:
                    count += _walk_menu(item.submenu)
            return count

        with _cleanup.scratch("app-real-menu") as td:
            td_path = Path(td)
            cfg_path = td_path / "config.json"
            app_main.save_app_config(cfg_path, app_main.DEFAULT_CONFIG)
            log_lines: list[str] = []

            tray_icons.init()
            app = app_main.SwitchPanelApp(
                log=lambda *parts: log_lines.append(" ".join(str(p) for p in parts)),
                open_log_dir=lambda: None,
                start_minimized=True,
                config_path=cfg_path,
                state_path=td_path / "switch_state.json",
                token_path=td_path / "mcp.token",
                runtime_path=td_path / "runtime.json",
            )

            # 状态 1：无隧道
            m1 = app.build_menu()
            ic1 = pystray.Icon(app_params.APP_ID, tray_icons.get("unknown"), "USB Switch", m1)
            self.assertIsNotNone(ic1)
            self.assertGreater(_walk_menu(m1), 15)

            # 状态 2：1 条在线 + 1 条离线隧道
            targets = [
                {"name": "VM-Online", "user": "dev", "host": "vm1.local", "port": 22, "key": "", "remote_port": 22380, "enabled": True},
                {"name": "VM-Offline", "user": "dev", "host": "vm2.local", "port": 22, "key": "", "remote_port": 22381, "enabled": True},
            ]
            app.cfg["targets"] = targets
            app.tunnel_manager.sync_targets(targets)
            app.tunnel_manager._set_state(target_key(targets[0]), True, "owned", "")
            app.tunnel_manager._set_state(target_key(targets[1]), False, "none", "")
            m2 = app.build_menu()
            ic2 = pystray.Icon(app_params.APP_ID, tray_icons.get("on_tunnel"), "USB Switch", m2)
            self.assertIsNotNone(ic2)
            self.assertGreater(_walk_menu(m2), 16)

            # 状态 3：模拟发现新版本（update_helper._PUBLISHED["ready"]）
            prev_ready = update_helper._PUBLISHED.get("ready")
            try:
                update_helper._PUBLISHED["ready"] = "9.9.9"
                m3 = app.build_menu()
                ic3 = pystray.Icon(app_params.APP_ID, tray_icons.get("on"), "USB Switch", m3)
                self.assertIsNotNone(ic3)
                self.assertGreater(_walk_menu(m3), 17)
            finally:
                update_helper._PUBLISHED["ready"] = prev_ready

            # 全程日志不得出现任何 error / AttributeError / ValueError
            bad = [ln for ln in log_lines if any(k in ln.lower() for k in ("error", "attributeerror", "valueerror", "traceback"))]
            self.assertEqual(bad, [], f"unexpected errors during SwitchPanelApp init/build_menu: {bad}")

    def test_cli_version_and_smoke_isolated(self) -> None:
        with _cleanup.scratch("cli-smoke") as td:
            env = dict(os.environ)
            env["USB_SWITCH_PANEL_DATA_DIR"] = td
            env["PYTHONUTF8"] = "1"

            p_ver = subprocess.run(
                [sys.executable, str(SRC / "main.py"), "--version"],
                capture_output=True, text=True, encoding="utf-8", env=env, timeout=15,
            )
            self.assertEqual(p_ver.returncode, 0)
            self.assertIn(app_params.VERSION, p_ver.stdout)

            p_smoke = subprocess.run(
                [sys.executable, str(SRC / "main.py"), "--smoke"],
                capture_output=True, text=True, encoding="utf-8", env=env, timeout=30,
            )
            self.assertEqual(p_smoke.returncode, 0, p_smoke.stdout + "\n" + p_smoke.stderr)
            self.assertIn("PASS", p_smoke.stdout)

    def test_isolated_single_instance_mutex_derivation(self) -> None:
        import main as app_main
        from template.tray_kit import mutex_name_ok

        prod = app_main.derive_single_instance_name(data_dir_override="")
        self.assertEqual(prod, f"Local\\{app_params.APP_ID}-single-instance")
        self.assertTrue(mutex_name_ok(prod))

        with _cleanup.scratch("mutex-iso-a") as td_a, _cleanup.scratch("mutex-iso-b") as td_b:
            iso_a1 = app_main.derive_single_instance_name(data_dir_override=td_a, user_data_dir=Path(td_a) / app_params.APP_ID)
            iso_a2 = app_main.derive_single_instance_name(data_dir_override=td_a, user_data_dir=Path(td_a) / app_params.APP_ID)
            iso_b = app_main.derive_single_instance_name(data_dir_override=td_b, user_data_dir=Path(td_b) / app_params.APP_ID)
            self.assertTrue(mutex_name_ok(iso_a1))
            self.assertTrue(mutex_name_ok(iso_b))
            self.assertEqual(iso_a1, iso_a2)
            self.assertNotEqual(iso_a1, prod)
            self.assertNotEqual(iso_a1, iso_b)
            self.assertTrue(iso_a1.startswith(f"Local\\{app_params.APP_ID}-iso-"))

    def test_pystray_win32_guards_and_startup_failure_handling(self) -> None:
        import tempfile
        from PIL import Image
        import main as app_main

        # 1. ChangeWindowMessageFilterEx 拒绝访问 (WinError 5) 时降级放行；serialized_image %TEMP% 不可写时回退数据区并清理
        if os.name == "nt":
            from pystray import _util as pystray_util
            from pystray import _win32 as pystray_win32
            from pystray._util import win32 as pystray_win32_api

            orig_filter = pystray_win32_api.ChangeWindowMessageFilterEx
            orig_ser_w32 = pystray_win32.serialized_image
            orig_ser_util = pystray_util.serialized_image
            orig_user_dir = app_main.USER_DATA_DIR
            orig_mkstemp = tempfile.mkstemp
            logs: list[str] = []
            try:
                def _deny_filter(_hwnd, _msg, _action, _cf=None):
                    raise PermissionError(5, "拒绝访问")

                pystray_win32_api.ChangeWindowMessageFilterEx = _deny_filter
                pystray_win32.serialized_image = lambda *a, **kw: None
                app_main._install_pystray_win32_guards(log=lambda *parts: logs.append(" ".join(str(p) for p in parts)))

                res = pystray_win32_api.ChangeWindowMessageFilterEx(123, 456, 1, None)
                self.assertTrue(res)
                self.assertTrue(any("ChangeWindowMessageFilterEx skipped" in ln for ln in logs), logs)

                with _cleanup.scratch("icon-tmp-fallback") as td:
                    app_main.USER_DATA_DIR = Path(td)

                    def _mkstemp_deny_default(suffix="", prefix="tmp", dir=None, text=False):
                        if dir is None:
                            raise PermissionError(5, "temp denied")
                        return orig_mkstemp(suffix=suffix, prefix=prefix, dir=dir, text=text)

                    tempfile.mkstemp = _mkstemp_deny_default
                    img = Image.new("RGBA", (16, 16), (0, 200, 120, 255))
                    with pystray_win32.serialized_image(img, "ICO") as icon_path:
                        p = Path(icon_path)
                        self.assertTrue(p.is_file())
                        self.assertEqual(p.parent, Path(td) / "_icon_tmp")
                    self.assertFalse(p.exists())
            finally:
                pystray_win32_api.ChangeWindowMessageFilterEx = orig_filter
                pystray_win32.serialized_image = orig_ser_w32
                pystray_util.serialized_image = orig_ser_util
                app_main.USER_DATA_DIR = orig_user_dir
                tempfile.mkstemp = orig_mkstemp

        # 2. _run_tray_with_retry：失败 3 次按 (1.0, 2.0) 退避并抛 TrayStartupError
        class _FailIcon:
            def run(self, setup=None):
                raise PermissionError(5, "CreateWindowEx denied")

        attempts = {"n": 0, "sleeps": []}
        orig_sleep = app_main.time.sleep
        try:
            app_main.time.sleep = lambda s: attempts["sleeps"].append(s)

            def _mk():
                attempts["n"] += 1
                return _FailIcon()

            with self.assertRaises(app_main.TrayStartupError):
                app_main._run_tray_with_retry(_mk, lambda _i: None, log=lambda *_a: None)
            self.assertEqual(attempts["n"], 3)
            self.assertEqual(attempts["sleeps"], [1.0, 2.0])
        finally:
            app_main.time.sleep = orig_sleep

        # 3. _show_startup_failure：USB_SWITCH_PANEL_NO_ERROR_DIALOG=1 与无头模式均禁止弹窗
        boxes: list[tuple[str, str | None]] = []
        orig_mbox = app_main._message_box
        orig_argv = list(sys.argv)
        orig_env = os.environ.get("USB_SWITCH_PANEL_NO_ERROR_DIALOG")
        orig_log_dir = app_main.LOG_DIR
        try:
            with _cleanup.scratch("startup-fail-dialog") as td:
                app_main.LOG_DIR = Path(td) / "logs"
                app_main._message_box = lambda txt, title=None: boxes.append((txt, title)) or True

                sys.argv = ["usb-switch-panel.exe"]
                os.environ["USB_SWITCH_PANEL_NO_ERROR_DIALOG"] = "1"
                app_main._show_startup_failure(app_main.TrayStartupError("denied"), "Traceback ...")
                self.assertEqual(boxes, [])

                os.environ.pop("USB_SWITCH_PANEL_NO_ERROR_DIALOG", None)
                sys.argv = ["usb-switch-panel.exe", "--smoke"]
                app_main._show_startup_failure(RuntimeError("boom"), "Traceback ...")
                self.assertEqual(boxes, [])

                sys.argv = ["usb-switch-panel.exe"]
                app_main._show_startup_failure(app_main.TrayStartupError("denied"), "Traceback ...")
                self.assertEqual(len(boxes), 1)
        finally:
            app_main._message_box = orig_mbox
            sys.argv = orig_argv
            app_main.LOG_DIR = orig_log_dir
            if orig_env is None:
                os.environ.pop("USB_SWITCH_PANEL_NO_ERROR_DIALOG", None)
            else:
                os.environ["USB_SWITCH_PANEL_NO_ERROR_DIALOG"] = orig_env

    def test_notify_logs_balloon_error_echoes_settings_and_quns_fallback(self) -> None:
        import threading
        from tkinter import messagebox
        import main as app_main

        with _cleanup.scratch("notify-quns") as td:
            root_dir = Path(td)
            logs: list[str] = []
            app = app_main.SwitchPanelApp(
                log=lambda *parts: logs.append(" ".join(str(p) for p in parts)),
                open_log_dir=lambda: None,
                start_minimized=True,
                config_path=root_dir / "config.json",
                state_path=root_dir / "state.json",
                token_path=root_dir / "mcp.token",
                runtime_path=root_dir / "runtime.json",
            )
            echoed: list[str] = []
            ui_queue: list[object] = []
            is_open_tids: list[int] = []
            shown_dialogs: list[tuple[str, str]] = []
            main_tid = threading.get_ident()

            class _FakeSettings:
                win = type("W", (), {"winfo_exists": staticmethod(lambda: True)})()

                def set_status(self, m: str) -> None:
                    echoed.append(m)

            class _BrokenTray:
                def notify(self, _m: str, _t: str) -> None:
                    raise RuntimeError("balloon api unavailable")

            orig_is_open = app._is_settings_open

            def _spied_is_open() -> bool:
                is_open_tids.append(threading.get_ident())
                return orig_is_open()

            app._is_settings_open = _spied_is_open  # type: ignore[method-assign]
            app.ui_post = lambda fn: ui_queue.append(fn)  # type: ignore[method-assign]
            app._settings_win = _FakeSettings()
            app.tray_icon = _BrokenTray()

            orig_quns = app_main._query_windows_notification_state
            orig_flow = app_main.update_ui.run_check_flow
            orig_showinfo = messagebox.showinfo
            orig_showwarning = messagebox.showwarning
            orig_env = os.environ.get("USB_SWITCH_PANEL_NO_ERROR_DIALOG")
            try:
                messagebox.showinfo = lambda title, msg, **_kw: shown_dialogs.append(("info", str(title), str(msg))) or "ok"
                messagebox.showwarning = lambda title, msg, **_kw: shown_dialogs.append(("warn", str(title), str(msg))) or "ok"

                # 1. 气泡异常写日志不吞错 + 回显设置窗状态栏（经 ui_post 投递）
                app_main._query_windows_notification_state = lambda: 5
                ok = app.notify("test msg 1")
                self.assertFalse(ok)
                while ui_queue:
                    ui_queue.pop(0)()
                self.assertEqual(echoed, ["test msg 1"])
                self.assertTrue(any("tray balloon failed" in ln for ln in logs), logs)

                # 2. 后台线程触发 on_dialog：绝不在后台线程直接调 _is_settings_open()，改由 ui_post 在主 UI 线程拦截
                app.tray_icon = type("OkTray", (), {"notify": lambda self, _m, _t: None})()
                app_main._query_windows_notification_state = lambda: 2
                os.environ.pop("USB_SWITCH_PANEL_NO_ERROR_DIALOG", None)
                bg_tids: list[int] = []
                dialog_kind = {"kind": "info", "msg": "已是最新版本（1.0.2）"}

                def _threaded_flow(_check, notify_fn, _ver, **kw):
                    on_dialog = kw.get("on_dialog")

                    def _bg() -> None:
                        bg_tids.append(threading.get_ident())
                        delivered = notify_fn(dialog_kind["msg"])
                        if (dialog_kind["kind"] == "error" or not delivered) and callable(on_dialog):
                            on_dialog("USB 开关面板", dialog_kind["msg"], dialog_kind["kind"])

                    th = threading.Thread(target=_bg)
                    th.start()
                    th.join(timeout=3.0)

                app_main.update_ui.run_check_flow = _threaded_flow

                # 2a. 设置窗已打开且为非错误态：后台线程不得调用 _is_settings_open；主线程执行 ui_post 回调时检测到设置窗已开 -> 不弹窗
                is_open_tids.clear()
                shown_dialogs.clear()
                ui_queue.clear()
                app._settings_win = _FakeSettings()
                app.check_update_async(from_tray=True)
                self.assertEqual(len(bg_tids), 1)
                self.assertNotEqual(bg_tids[0], main_tid)
                self.assertEqual(is_open_tids, [], "background update-check thread must never call _is_settings_open()")
                while ui_queue:
                    ui_queue.pop(0)()
                self.assertEqual(is_open_tids, [main_tid])
                self.assertEqual(shown_dialogs, [])
                self.assertTrue(any("Windows notification state=2" in ln for ln in logs), logs)

                # 2b. 设置窗未打开 + QUNS_BUSY(2)：主线程执行兜底弹窗，且仅弹最终结果 1 次
                is_open_tids.clear()
                shown_dialogs.clear()
                ui_queue.clear()
                app._settings_win = None
                app.check_update_async(from_tray=True)
                self.assertEqual(is_open_tids, [])
                while ui_queue:
                    ui_queue.pop(0)()
                self.assertEqual(is_open_tids, [main_tid])
                self.assertEqual([m for _, _, m in shown_dialogs], ["已是最新版本（1.0.2）"])

                # 2c. 错误/限频态即使从设置窗触发且设置窗打开，也必须可见弹窗（防止状态栏裁切或关窗丢失）
                dialog_kind.update(kind="error", msg="检查更新失败：请求频率受限")
                is_open_tids.clear()
                shown_dialogs.clear()
                ui_queue.clear()
                app._settings_win = _FakeSettings()
                app.check_update_async(from_tray=False)
                self.assertEqual(is_open_tids, [])
                while ui_queue:
                    ui_queue.pop(0)()
                self.assertEqual(is_open_tids, [main_tid])
                self.assertEqual(shown_dialogs, [("warn", "USB 开关面板", "检查更新失败：请求频率受限")])

                # 3. 设 USB_SWITCH_PANEL_NO_ERROR_DIALOG=1 拦截所有弹窗；非错误态从设置窗触发也不弹窗
                shown_dialogs.clear()
                ui_queue.clear()
                os.environ["USB_SWITCH_PANEL_NO_ERROR_DIALOG"] = "1"
                app.check_update_async(from_tray=True)
                while ui_queue:
                    ui_queue.pop(0)()
                self.assertEqual(shown_dialogs, [])

                dialog_kind.update(kind="info", msg="已是最新版本（1.0.2）")
                os.environ.pop("USB_SWITCH_PANEL_NO_ERROR_DIALOG", None)
                app.check_update_async(from_tray=False)
                while ui_queue:
                    ui_queue.pop(0)()
                self.assertEqual(shown_dialogs, [])
            finally:
                messagebox.showinfo = orig_showinfo
                messagebox.showwarning = orig_showwarning
                app_main._query_windows_notification_state = orig_quns
                app_main.update_ui.run_check_flow = orig_flow
                if orig_env is None:
                    os.environ.pop("USB_SWITCH_PANEL_NO_ERROR_DIALOG", None)
                else:
                    os.environ["USB_SWITCH_PANEL_NO_ERROR_DIALOG"] = orig_env

    def test_ui_action_and_probe_log_results_and_set_panel_notice(self) -> None:
        import main as app_main

        with _cleanup.scratch("ui-action-probe-log") as td:
            root_dir = Path(td)
            logs: list[str] = []
            posted: list[object] = []
            app = app_main.SwitchPanelApp(
                log=lambda *parts: logs.append(" ".join(str(p) for p in parts)),
                open_log_dir=lambda: None,
                start_minimized=True,
                config_path=root_dir / "config.json",
                state_path=root_dir / "state.json",
                token_path=root_dir / "mcp.token",
                runtime_path=root_dir / "runtime.json",
            )
            app._panel_win = object()  # 标记面板已存在以验证 ui_post 调度重绘
            app.ui_post = lambda fn: posted.append(fn)  # type: ignore[method-assign]

            # 1. 手动执行成功 -> 记结构化成功日志，不残留错误提示
            app.manager.execute = lambda act, **_kw: {  # type: ignore[method-assign]
                "ok": True,
                "state": "off",
                "endpoint": "MOCK-7",
                "raw_tx": "A0 01 02 A3",
                "raw_rx": "A0 01 00 A1",
            }
            r_ok = app._execute_ui_action("off", source="gui")
            self.assertTrue(r_ok["ok"])
            self.assertEqual(app._panel_notice, "")
            self.assertTrue(any("action off (gui): ok state=off endpoint=MOCK-7" in ln for ln in logs), logs)

            # 2. 手动执行失败（如 IO_STUCK）-> 记失败日志 + 面板 notice 立即显示错误原因并投递重绘
            posted.clear()
            app.manager.execute = lambda act, **_kw: {  # type: ignore[method-assign]
                "ok": False,
                "error_code": "IO_STUCK",
                "endpoint": "MOCK-7",
                "error": "前一次串口子进程仍在内核态未退出",
            }
            r_fail = app._execute_ui_action("on", source="gui")
            self.assertFalse(r_fail["ok"])
            self.assertIn("内核态未退出", app._panel_notice)
            self.assertEqual(app._panel_notice_level, "error")
            self.assertGreaterEqual(len(posted), 2)
            self.assertTrue(any("action on (gui): failed code=IO_STUCK" in ln for ln in logs), logs)

            # 3. 主动探测成功 -> 记探测成功日志 + 面板 notice 显示已绑定端口与状态并投递重绘
            i18n.init("zh")
            posted.clear()
            app.manager.probe_serial_ports = lambda source="gui": {  # type: ignore[method-assign]
                "ok": True,
                "port": "MOCK-7",
                "state": "on",
                "raw_rx": "A0 01 01 A2",
            }
            p_ok = app._execute_ui_probe(source="gui")
            self.assertTrue(p_ok["ok"])
            self.assertIn("MOCK-7", app._panel_notice)
            self.assertIn("已开启", app._panel_notice)
            self.assertEqual(app._panel_notice_level, "info")
            self.assertGreaterEqual(len(posted), 2)
            self.assertTrue(any("probe (gui): ok port=MOCK-7 state=on" in ln for ln in logs), logs)

            # 4. 主动探测失败 -> 记失败日志 + 面板 notice 显示失败原因
            posted.clear()
            app.manager.probe_serial_ports = lambda source="tray": {  # type: ignore[method-assign]
                "ok": False,
                "error_code": "NO_RESPONSE",
                "error": "探测完成（MOCK-7），未检测到开关应答",
            }
            p_fail = app._execute_ui_probe(source="tray")
            self.assertFalse(p_fail["ok"])
            self.assertIn("未检测到开关应答", app._panel_notice)
            self.assertEqual(app._panel_notice_level, "error")
            self.assertTrue(any("probe (tray): failed code=NO_RESPONSE" in ln for ln in logs), logs)


if __name__ == "__main__":
    unittest.main()
