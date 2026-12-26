# -*- coding: utf-8 -*-
"""USB 开关控制中枢单元测试：旧配置迁移、双粒度锁、护栏、cycle 预检与持久化。"""
from __future__ import annotations

import json
import sys
import threading
import time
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
from switch_manager import (  # noqa: E402
    SwitchManager,
    load_app_config,
    normalize_config,
    save_app_config,
)


class TestSwitchManager(unittest.TestCase):
    def _make_mock_config(self, **guard_overrides):
        guard = {
            "min_interval_s": 5.0,
            "off_to_on_min_s": 10.0,
            "window_s": 600.0,
            "max_ops_in_window": 5,
        }
        guard.update(guard_overrides)
        return {
            "active_device_id": "main",
            "devices": [
                {
                    "id": "main",
                    "name": "Test Switch",
                    "driver": "mock",
                    "options": {"endpoint": "MOCK-1", "port": "MOCK-1", "initial_state": "on"},
                    "guard": guard,
                }
            ],
        }

    def test_legacy_port_config_migration(self) -> None:
        with _cleanup.scratch("mgr-migrate") as td:
            cfg_path = Path(td) / "config.json"
            cfg_path.write_text(json.dumps({"port": "MOCK_LEGACY"}), encoding="utf-8")
            cfg = load_app_config(cfg_path)
            self.assertEqual(cfg["active_device_id"], "default")
            self.assertEqual(cfg["devices"][0]["driver"], "serial_ch340_4b")
            self.assertEqual(cfg["devices"][0]["options"]["port"], "MOCK_LEGACY")
            # 已原子回写新结构
            disk = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertIn("devices", disk)

    def test_forbidden_secret_keys_blocked_from_config_json(self) -> None:
        with _cleanup.scratch("mgr-secret") as td:
            cfg_path = Path(td) / "config.json"
            cfg, _ = normalize_config({})
            cfg["mcp"]["token"] = "plain-secret-must-fail"
            with self.assertRaises(ValueError):
                save_app_config(cfg_path, cfg)

    def test_default_config_neutral_name_and_no_manual_lock(self) -> None:
        from switch_manager import DEFAULT_CONFIG

        self.assertNotIn("manual_lock", DEFAULT_CONFIG)
        self.assertEqual(DEFAULT_CONFIG["devices"][0]["id"], "default")
        self.assertEqual(DEFAULT_CONFIG["devices"][0]["name"], "")
        with _cleanup.scratch("mgr-default") as td:
            mgr = SwitchManager(DEFAULT_CONFIG, state_path=Path(td) / "state.json")
            snap = mgr.get_snapshot()
            listed = mgr.list_devices()
            self.assertNotIn("manual_lock", snap)
            self.assertNotIn("manual_lock", listed)
            self.assertEqual(snap["name"], "")

    def test_legacy_default_placeholder_name_migrates_to_empty_and_preserves_custom(self) -> None:
        for old_name in ("USB Switch", "USB 开关"):
            with _cleanup.scratch("mgr-name-mig") as td:
                cfg_path = Path(td) / "config.json"
                cfg_path.write_text(
                    json.dumps(
                        {
                            "schema_version": 2,
                            "active_device_id": "default",
                            "devices": [{"id": "default", "name": old_name, "driver": "serial_ch340_4b", "options": {"port": "MOCK_PORT"}}],
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                norm, migrated = normalize_config(json.loads(cfg_path.read_text(encoding="utf-8")))
                self.assertTrue(migrated)
                self.assertEqual(norm["devices"][0]["name"], "")
                loaded = load_app_config(cfg_path)
                self.assertEqual(loaded["devices"][0]["name"], "")
                disk = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(disk["devices"][0]["name"], "")

        custom_raw = {
            "schema_version": 2,
            "active_device_id": "default",
            "devices": [{"id": "default", "name": "实验室开关", "driver": "serial_ch340_4b", "options": {"port": "MOCK_PORT"}}],
        }
        custom_norm, custom_migrated = normalize_config(custom_raw)
        self.assertFalse(custom_migrated)
        self.assertEqual(custom_norm["devices"][0]["name"], "实验室开关")

    def test_cycle_prechecks_two_quota_and_clamps_wait_s(self) -> None:
        drv = MockSwitchDriver()
        clock = [2000.0]
        slept: list[float] = []

        def fake_sleep(sec: float) -> None:
            slept.append(sec)
            clock[0] += sec

        with _cleanup.scratch("mgr-cycle") as td:
            mgr = SwitchManager(
                self._make_mock_config(min_interval_s=5.0, off_to_on_min_s=10.0, max_ops_in_window=5),
                state_path=Path(td) / "state.json",
                driver_resolver=lambda _k: drv,
                now_fn=lambda: clock[0],
                sleep_fn=fake_sleep,
            )
            # 先执行 4 次写操作（剩余仅 1 次配额）
            for i in range(4):
                clock[0] += 15.0
                act = "off" if i % 2 == 0 else "on"
                self.assertTrue(mgr.execute(act, source="gui")["ok"])

            # 第 5 次发起 cycle（需要 2 次配额）：必须在发 off 前直接拒绝！
            clock[0] += 15.0
            calls_before = len(drv.calls)
            res = mgr.execute("cycle", wait_s=3.0, source="mcp")
            self.assertFalse(res["ok"])
            self.assertEqual(res["error_code"], "RATE_LIMITED")
            self.assertEqual(len(drv.calls), calls_before)  # 零下发，避免关闭后配额不足无法重开

            # 窗口过期后发起 cycle 且传较小 wait_s=2.0 -> 必须钳制至 >= off_to_on_min_s(10.0)
            clock[0] += 700.0
            slept.clear()
            res_ok = mgr.execute("cycle", wait_s=2.0, source="mcp")
            self.assertTrue(res_ok["ok"])
            self.assertEqual(res_ok["wait_s"], 10.0)
            self.assertAlmostEqual(sum(slept), 10.0, places=2)
            self.assertEqual(res_ok["state"], "on")

    def test_cooldown_and_state_persistence_across_restart(self) -> None:
        drv = MockSwitchDriver()
        clock = [3000.0]
        with _cleanup.scratch("mgr-persist") as td:
            sp = Path(td) / "switch_state.json"
            mgr1 = SwitchManager(
                self._make_mock_config(min_interval_s=5.0, off_to_on_min_s=10.0),
                state_path=sp,
                driver_resolver=lambda _k: drv,
                now_fn=lambda: clock[0],
                sleep_fn=lambda s: clock.__setitem__(0, clock[0] + s),
            )
            self.assertTrue(mgr1.execute("off", source="gui")["ok"])

            # 模拟重启：新建 SwitchManager 实例加载同一 switch_state.json
            clock[0] += 3.0
            mgr2 = SwitchManager(
                self._make_mock_config(min_interval_s=5.0, off_to_on_min_s=10.0),
                state_path=sp,
                driver_resolver=lambda _k: drv,
                now_fn=lambda: clock[0],
                sleep_fn=lambda s: clock.__setitem__(0, clock[0] + s),
            )
            r_deny = mgr2.execute("on", auto_wait=False, source="mcp")
            self.assertFalse(r_deny["ok"])
            self.assertEqual(r_deny["error_code"], "COOLDOWN_ACTIVE")
            self.assertAlmostEqual(r_deny["wait_s"], 7.0, places=1)

    def test_dual_lock_snapshot_stays_nonblocking_during_long_cycle(self) -> None:
        drv = MockSwitchDriver()
        with _cleanup.scratch("mgr-duallock") as td:
            mgr = SwitchManager(
                self._make_mock_config(min_interval_s=0.0, off_to_on_min_s=0.4),
                state_path=Path(td) / "state.json",
                driver_resolver=lambda _k: drv,
            )
            done = threading.Event()

            def _run_cycle():
                mgr.execute("cycle", wait_s=0.4, source="mcp")
                done.set()

            t = threading.Thread(target=_run_cycle, daemon=True)
            t.start()
            time.sleep(0.05)
            # 在长 cycle 进行期间，get_snapshot 必须毫秒级返回而不被 op_lock 阻塞
            t0 = time.monotonic()
            snap = mgr.get_snapshot()
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 0.1)
            self.assertEqual(snap["device_id"], "main")
            done.wait(timeout=3.0)
            self.assertTrue(done.is_set())

    def test_stuck_pid_blocks_pileup_and_clears_when_gone(self) -> None:
        drv = MockSwitchDriver()
        alive_flag = [True]
        with _cleanup.scratch("mgr-stuck") as td:
            mgr = SwitchManager(
                self._make_mock_config(min_interval_s=0.0, off_to_on_min_s=0.0),
                state_path=Path(td) / "state.json",
                driver_resolver=lambda _k: drv,
                pid_alive_fn=lambda pid, ct: alive_flag[0] and pid == 55555 and ct == 99999,
            )
            drv.inject_fault("MOCK-1", error_code="IO_TIMEOUT", error="timeout", stuck_pid=55555, stuck_created_at=99999)
            r1 = mgr.execute("off", source="gui")
            self.assertFalse(r1["ok"])
            self.assertEqual(r1["error_code"], "IO_TIMEOUT")
            self.assertTrue(mgr.has_active_stuck_pid()[0])

            # 滞留期间拒绝叠加
            r2 = mgr.execute("status", source="mcp")
            self.assertFalse(r2["ok"])
            self.assertEqual(r2["error_code"], "IO_STUCK")

            # 旧进程退出后自动清除并恢复
            alive_flag[0] = False
            self.assertFalse(mgr.has_active_stuck_pid()[0])
            r3 = mgr.execute("status", source="mcp")
            self.assertTrue(r3["ok"])

    def test_port_mismatch_rejected(self) -> None:
        drv = MockSwitchDriver()
        with _cleanup.scratch("mgr-port") as td:
            mgr = SwitchManager(
                self._make_mock_config(),
                state_path=Path(td) / "state.json",
                driver_resolver=lambda _k: drv,
            )
            res = mgr.execute("status", port="MOCK-OTHER", source="mcp")
            self.assertFalse(res["ok"])
            self.assertEqual(res["error_code"], "PORT_MISMATCH")


if __name__ == "__main__":
    unittest.main()
