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


if __name__ == "__main__":
    unittest.main()
