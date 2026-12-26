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


if __name__ == "__main__":
    unittest.main()
