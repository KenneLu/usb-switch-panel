# -*- coding: utf-8 -*-
"""驱动抽象层与 CH340 防挂死加固单元测试。"""
from __future__ import annotations

import os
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

import _cleanup  # noqa: E402, F401
from drivers import DriverResult, SwitchDriver, get_driver, list_drivers, register_driver  # noqa: E402
from drivers.serial_ch340 import (  # noqa: E402
    CMD_OFF,
    CMD_ON,
    CMD_QUERY,
    REPLY_OFF,
    REPLY_ON,
    SerialCh340Driver,
    build_worker_command,
    get_process_create_time,
    is_pid_alive,
    parse_reply_state,
    parse_worker_stdout,
    run_io_worker_argv,
)


class _FakeSerial:
    def __init__(self, reply: bytes, *, fail_write: bool = False, fail_open: bool = False) -> None:
        self.reply = reply
        self.fail_write = fail_write
        self.fail_open = fail_open
        self.written = bytearray()
        self.closed = False
        self.flush_called = False
        self.reset_called = False

    def reset_input_buffer(self) -> None:
        self.reset_called = True

    def write(self, data: bytes) -> int:
        if self.fail_write:
            raise OSError("simulated write failure")
        self.written.extend(data)
        return len(data)

    def flush(self) -> None:
        self.flush_called = True

    def read(self, n: int) -> bytes:
        return self.reply[:n]

    def close(self) -> None:
        self.closed = True


class _DummyWifiDriver(SwitchDriver):
    driver_type = "test_wifi_http"
    display_name_key = "driver_mock"
    is_test_driver = True

    def __init__(self) -> None:
        self.state = "off"

    def endpoint_label(self, options):
        return str(options.get("url") or "http://switch.local")

    def resource_key(self, options):
        return f"wifi:{self.endpoint_label(options)}"

    def query(self, options):
        return DriverResult(ok=True, state=self.state, raw_tx="GET /state", raw_rx=self.state)

    def set_power(self, options, on: bool):
        self.state = "on" if on else "off"
        return DriverResult(ok=True, state=self.state, raw_tx=f"POST /{self.state}", raw_rx=self.state)

    def toggle(self, options):
        return self.set_power(options, self.state != "on")


class TestDrivers(unittest.TestCase):
    def test_parse_reply_state_handles_leading_noise(self) -> None:
        self.assertEqual(parse_reply_state(b"\x00\xff" + REPLY_ON), "on")
        self.assertEqual(parse_reply_state(b"\x55" + REPLY_OFF + b"\x99"), "off")
        self.assertIsNone(parse_reply_state(b"\xA0\x01\x01\x00"))
        self.assertIsNone(parse_reply_state(b""))

    def test_serial_driver_never_calls_flush_and_always_closes(self) -> None:
        fake = _FakeSerial(REPLY_ON)
        drv = SerialCh340Driver(serial_factory=lambda p, b, t: fake, sleep_fn=lambda _s: None)
        res = drv.set_power({"port": "MOCK_PORT", "baud": 9600, "read_wait_s": 0.0}, True)
        self.assertTrue(res.ok)
        self.assertEqual(res.state, "on")
        self.assertEqual(bytes(fake.written), CMD_ON)
        self.assertFalse(fake.flush_called)
        self.assertTrue(fake.closed)

        bad = _FakeSerial(b"", fail_write=True)
        drv2 = SerialCh340Driver(serial_factory=lambda p, b, t: bad, sleep_fn=lambda _s: None)
        res2 = drv2.query({"port": "MOCK_PORT", "read_wait_s": 0.0})
        self.assertFalse(res2.ok)
        self.assertEqual(res2.error_code, "IO_ERROR")
        self.assertTrue(bad.closed)

    def test_serial_driver_access_denied_maps_to_port_busy(self) -> None:
        def _deny(_p, _b, _t):
            raise PermissionError("Access is denied")

        drv = SerialCh340Driver(serial_factory=_deny, sleep_fn=lambda _s: None)
        res = drv.set_power({"port": "MOCK_PORT"}, False)
        self.assertFalse(res.ok)
        self.assertEqual(res.error_code, "PORT_BUSY")
        self.assertNotIn("SuperConnectX", res.error)

    def test_build_worker_command_frozen_vs_dev(self) -> None:
        frozen_cmd = build_worker_command(
            "MOCK_PORT", 9600, CMD_QUERY, 0.25,
            frozen=True, executable=r"C:\Apps\usb-switch-panel.exe",
        )
        self.assertEqual(frozen_cmd[0], r"C:\Apps\usb-switch-panel.exe")
        self.assertEqual(frozen_cmd[1], "--_serial-io-worker")

        dev_cmd = build_worker_command(
            "MOCK_PORT", 9600, CMD_OFF, 0.25,
            frozen=False, executable=sys.executable, entry_script=SRC / "main.py",
        )
        self.assertEqual(dev_cmd[1], str(SRC / "main.py"))
        self.assertEqual(dev_cmd[2], "--_serial-io-worker")

    def test_worker_top_level_intercept_pure_stdout_and_no_gui_import(self) -> None:
        # 真实拉起 main.py --_serial-io-worker，传入非法 hex 帧测试顶层快速拦截且不触碰串口
        proc = subprocess.run(
            [sys.executable, str(SRC / "main.py"), "--_serial-io-worker", "--port", "MOCK_PORT", "--frame-hex", "ZZ"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.assertEqual(proc.returncode, 2)
        parsed = parse_worker_stdout(proc.stdout)
        self.assertIsNotNone(parsed)
        self.assertFalse(parsed["ok"])
        self.assertEqual(parsed["error_code"], "INVALID_FRAME")

    def test_worker_inprocess_entry_with_fake_serial(self) -> None:
        fake = _FakeSerial(REPLY_OFF)
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = run_io_worker_argv(
                ["--_serial-io-worker", "--port", "MOCK_PORT", "--baud", "9600",
                 "--frame-hex", CMD_OFF.hex(), "--read-wait", "0"],
                serial_factory=lambda p, b, t: fake,
                sleep_fn=lambda _s: None,
            )
        self.assertEqual(rc, 0)
        parsed = parse_worker_stdout(buf.getvalue())
        self.assertEqual(parsed, {"ok": True, "reply_hex": REPLY_OFF.hex()})
        self.assertFalse(fake.flush_called)
        self.assertTrue(fake.closed)

    def test_pid_alive_checks_process_create_time_against_pid_reuse(self) -> None:
        pid = os.getpid()
        self.assertTrue(is_pid_alive(pid))
        if os.name == "nt":
            ct = get_process_create_time(pid)
            self.assertIsNotNone(ct)
            self.assertTrue(is_pid_alive(pid, expected_created_at=ct))
            # 创建时间不符视为操作系统已复用 PID -> 必须判 False
            self.assertFalse(is_pid_alive(pid, expected_created_at=ct - 123456))

    def test_registry_allows_adding_new_driver_protocol(self) -> None:
        register_driver(_DummyWifiDriver())
        drv = get_driver("test_wifi_http")
        self.assertEqual(drv.set_power({"url": "http://127.0.0.1:9999"}, True).state, "on")
        prod_types = {d.driver_type for d in list_drivers(include_test=False)}
        self.assertIn("serial_ch340_4b", prod_types)
        self.assertNotIn("mock", prod_types)


if __name__ == "__main__":
    unittest.main()
