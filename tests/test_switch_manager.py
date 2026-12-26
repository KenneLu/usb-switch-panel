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
    DEFAULT_DEVICE_GUARD,
    DEFAULT_MCP_PORT,
    DEFAULT_STATUS_CACHE_TTL_S,
    SwitchManager,
    build_reset_defaults_config,
    build_reset_device_params,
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
            # 先执行 4 次 MCP 写操作（剩余仅 1 次配额）
            for i in range(4):
                clock[0] += 15.0
                act = "off" if i % 2 == 0 else "on"
                self.assertTrue(mgr.execute(act, source="mcp")["ok"])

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
            self.assertTrue(mgr1.execute("off", source="mcp")["ok"])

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

    def test_status_cache_ttl_coalescing_and_bypass(self) -> None:
        drv = MockSwitchDriver()
        clock = [5000.0]
        with _cleanup.scratch("mgr-ttl") as td:
            mgr = SwitchManager(
                self._make_mock_config(min_interval_s=0.0, off_to_on_min_s=0.0, status_cache_ttl_s=2.0),
                state_path=Path(td) / "state.json",
                driver_resolver=lambda _k: drv,
                now_fn=lambda: clock[0],
            )
            # 1. 首次外部查询 -> 真查硬件
            r1 = mgr.execute("status", refresh=True, source="mcp:a")
            self.assertTrue(r1["ok"])
            self.assertFalse(r1["cached"])
            self.assertEqual(len(drv.calls), 1)

            # 2. 0.5s 后外部再次查询 -> 命中 TTL 缓存，不增硬件调用
            clock[0] += 0.5
            r2 = mgr.execute("status", refresh=True, source="mcp:b")
            self.assertTrue(r2["ok"])
            self.assertTrue(r2["cached"])
            self.assertEqual(r2["cache_reason"], "ttl")
            self.assertAlmostEqual(r2["cache_age_s"], 0.5, places=1)
            self.assertEqual(len(drv.calls), 1)

            # 3. GUI / tray / startup 与 force=True / bypass_cache=True 均穿透直刷硬件
            for src, extra in (
                ("gui", {}),
                ("tray", {}),
                ("startup", {}),
                ("mcp:c", {"force": True}),
                ("mcp:d", {"bypass_cache": True}),
            ):
                before = len(drv.calls)
                rx = mgr.execute("status", refresh=True, source=src, **extra)
                self.assertTrue(rx["ok"])
                self.assertFalse(rx["cached"], f"expected bypass for {src} {extra}")
                self.assertEqual(len(drv.calls), before + 1)

            # 4. 超过 2.0s TTL 后外部查询再次查硬件
            clock[0] += 2.5
            before = len(drv.calls)
            r_exp = mgr.execute("status", refresh=True, source="mcp:e")
            self.assertTrue(r_exp["ok"])
            self.assertFalse(r_exp["cached"])
            self.assertEqual(len(drv.calls), before + 1)

            # 5. 错误态永不缓存（先推进时钟越过 TTL 使本次查硬件命中故障，再立刻查询验证不缓存错误）
            clock[0] += 3.0
            drv.inject_fault("MOCK-1", error_code="NO_RESPONSE", error="no reply")
            r_err = mgr.execute("status", refresh=True, source="mcp:f")
            self.assertFalse(r_err["ok"])
            before = len(drv.calls)
            r_rec = mgr.execute("status", refresh=True, source="mcp:f")
            self.assertTrue(r_rec["ok"])
            self.assertFalse(r_rec["cached"])
            self.assertEqual(len(drv.calls), before + 1)

    def test_concurrent_write_rejects_busy_and_status_returns_cached_snapshot(self) -> None:
        drv = MockSwitchDriver()
        with _cleanup.scratch("mgr-busy") as td:
            mgr = SwitchManager(
                self._make_mock_config(min_interval_s=0.0, off_to_on_min_s=0.45, status_cache_ttl_s=0.0),
                state_path=Path(td) / "state.json",
                driver_resolver=lambda _k: drv,
            )
            done = threading.Event()

            def _run_cycle():
                mgr.execute("cycle", wait_s=0.45, source="mcp:owner")
                done.set()

            th = threading.Thread(target=_run_cycle, daemon=True)
            th.start()
            time.sleep(0.08)

            # 1. 并发写操作立即非阻塞拒绝 BUSY
            r_write = mgr.execute("off", source="mcp:rival")
            self.assertFalse(r_write["ok"])
            self.assertEqual(r_write["error_code"], "BUSY")
            self.assertTrue(r_write["busy"])
            self.assertEqual(r_write["busy_action"], "cycle")
            self.assertGreater(r_write["estimated_remaining_s"], 0.0)
            self.assertGreater(r_write["retry_after_s"], 0.0)

            # 2. force=True 绝不绕过 BUSY
            r_force = mgr.execute("off", force=True, source="mcp:rival")
            self.assertFalse(r_force["ok"])
            self.assertEqual(r_force["error_code"], "BUSY")

            # 3. 写忙期间普通 status 返回安全缓存快照
            r_st = mgr.execute("status", refresh=True, source="mcp:observer")
            self.assertTrue(r_st["ok"])
            self.assertTrue(r_st["cached"])
            self.assertEqual(r_st["cache_reason"], "busy")
            self.assertTrue(r_st["busy"])
            self.assertEqual(r_st["busy_action"], "cycle")

            # 4. 写忙期间 status(force=True) 返回 BUSY
            r_st_force = mgr.execute("status", refresh=True, force=True, source="mcp:observer")
            self.assertFalse(r_st_force["ok"])
            self.assertEqual(r_st_force["error_code"], "BUSY")

            self.assertTrue(done.wait(timeout=3.0))
            self.assertFalse(mgr.any_busy())

    def test_retry_after_and_get_policy_info_live_quota(self) -> None:
        drv = MockSwitchDriver()
        clock = [6000.0]
        with _cleanup.scratch("mgr-policy") as td:
            mgr = SwitchManager(
                self._make_mock_config(min_interval_s=5.0, off_to_on_min_s=10.0, window_s=600.0, max_ops_in_window=3),
                state_path=Path(td) / "state.json",
                driver_resolver=lambda _k: drv,
                now_fn=lambda: clock[0],
            )
            self.assertTrue(mgr.execute("off", source="mcp")["ok"])
            clock[0] += 2.0
            r_cd = mgr.execute("on", auto_wait=False, source="mcp")
            self.assertEqual(r_cd["error_code"], "COOLDOWN_ACTIVE")
            self.assertAlmostEqual(r_cd["retry_after_s"], 8.0, places=1)

            clock[0] += 15.0
            self.assertTrue(mgr.execute("on", source="mcp")["ok"])
            # 已用 2/3 配额 -> cycle 需要 2 个槽位，必须报 RATE_LIMITED 且给出 next_slot_in_s
            clock[0] += 15.0
            r_rl = mgr.execute("cycle", source="mcp")
            self.assertEqual(r_rl["error_code"], "RATE_LIMITED")
            self.assertAlmostEqual(r_rl["next_slot_in_s"], 568.0, places=1)
            self.assertEqual(r_rl["retry_after_s"], r_rl["next_slot_in_s"])

            info = mgr.get_policy_info()
            self.assertTrue(info["ok"])
            live = info["devices"][0]["live"]
            self.assertEqual(live["ops_used_in_window"], 2)
            self.assertEqual(live["ops_remaining_in_window"], 1)
            self.assertFalse(live["can_cycle_now"])

            missing = mgr.get_policy_info(device_id="no-such-dev")
            self.assertFalse(missing["ok"])
            self.assertEqual(missing["error_code"], "DEVICE_NOT_FOUND")

    def test_cycle_after_off_within_ttl_returns_busy_not_ttl(self) -> None:
        drv = MockSwitchDriver()
        clock = [8000.0]
        in_cycle_wait = threading.Event()
        release_cycle_wait = threading.Event()

        def _gate_sleep(_s: float) -> None:
            in_cycle_wait.set()
            release_cycle_wait.wait(timeout=3.0)
            clock[0] += 5.0

        with _cleanup.scratch("mgr-busy-ttl") as td:
            mgr = SwitchManager(
                self._make_mock_config(
                    min_interval_s=0.0,
                    off_to_on_min_s=0.0,
                    status_cache_ttl_s=2.0,
                ),
                state_path=Path(td) / "state.json",
                driver_resolver=lambda _k: drv,
                now_fn=lambda: clock[0],
                sleep_fn=_gate_sleep,
            )
            done = threading.Event()
            res_box: dict[str, object] = {}

            def _run_cycle() -> None:
                res_box["cycle"] = mgr.execute("cycle", wait_s=5.0, source="mcp:worker")
                done.set()

            threading.Thread(target=_run_cycle, daemon=True).start()
            self.assertTrue(in_cycle_wait.wait(timeout=2.0))

            # off 刚成功 0.5s（处于 2.0s TTL 窗口内），但 cycle 仍在忙态等待：必须走 busy 快照而非 ttl
            clock[0] += 0.5
            r_st = mgr.execute("status", refresh=True, source="mcp:observer")
            self.assertTrue(r_st["ok"])
            self.assertTrue(r_st["cached"])
            self.assertEqual(r_st["cache_reason"], "busy")
            self.assertTrue(r_st["busy"])
            self.assertEqual(r_st["busy_action"], "cycle")
            self.assertGreater(r_st["estimated_remaining_s"], 0.0)

            release_cycle_wait.set()
            self.assertTrue(done.wait(timeout=3.0))
            self.assertTrue(res_box["cycle"]["ok"])

    def test_off_to_on_remaining_aligned_with_compute_need_wait_regardless_of_status(self) -> None:
        drv = MockSwitchDriver()
        clock = [9000.0]
        with _cleanup.scratch("mgr-off-to-on-align") as td:
            mgr = SwitchManager(
                self._make_mock_config(min_interval_s=2.0, off_to_on_min_s=10.0, max_ops_in_window=20),
                state_path=Path(td) / "state.json",
                driver_resolver=lambda _k: drv,
                now_fn=lambda: clock[0],
            )
            self.assertTrue(mgr.execute("off", source="mcp")["ok"])
            clock[0] += 2.0
            # force=True 强制开启后，当前 status="on"，但距 last_off 仅过 2s（仍小于 off_to_on_min_s=10s）
            self.assertTrue(mgr.execute("on", force=True, source="mcp")["ok"])
            clock[0] += 1.0  # 距 last_off 过 3s -> 剩余 7.0s

            live = mgr.get_policy_info()["devices"][0]["live"]
            self.assertEqual(live["status"], "on")
            self.assertAlmostEqual(live["off_to_on_remaining_s"], 7.0, places=1)
            self.assertAlmostEqual(live["cooldown_remaining_s"], 7.0, places=1)

            # 与真实执行拦截的 retry_after_s 完全一致
            r_cd = mgr.execute("on", auto_wait=False, source="mcp")
            self.assertFalse(r_cd["ok"])
            self.assertEqual(r_cd["error_code"], "COOLDOWN_ACTIVE")
            self.assertAlmostEqual(r_cd["retry_after_s"], live["off_to_on_remaining_s"], places=1)

    def test_gui_and_tray_manual_actions_bypass_all_mcp_guards_and_never_consume_quota(self) -> None:
        drv = MockSwitchDriver()
        clock = [10000.0]
        slept: list[float] = []

        def _fake_sleep(sec: float) -> None:
            slept.append(sec)
            clock[0] += sec

        with _cleanup.scratch("mgr-manual-exempt") as td:
            mgr = SwitchManager(
                self._make_mock_config(
                    min_interval_s=5.0,
                    off_to_on_min_s=10.0,
                    window_s=600.0,
                    max_ops_in_window=3,
                    status_cache_ttl_s=2.0,
                ),
                state_path=Path(td) / "state.json",
                driver_resolver=lambda _k: drv,
                now_fn=lambda: clock[0],
                sleep_fn=_fake_sleep,
            )
            # 1. GUI / 托盘连续快速执行 6 次切换（远超 max_ops_in_window=3 且间隔 0s）-> 全部立即成功、0 等待、0 污染 MCP 配额
            for idx in range(6):
                act = "off" if idx % 2 == 0 else "on"
                src = "gui" if idx % 2 == 0 else "tray"
                res = mgr.execute(act, auto_wait=False, source=src)
                self.assertTrue(res["ok"], res)
                self.assertEqual(res["waited_s"], 0.0)
            self.assertEqual(slept, [])

            # 2. 托盘手动 cycle(wait_s=1.0) 不受 off_to_on_min_s=10.0 钳制，也不消耗 MCP 配额
            r_cyc = mgr.execute("cycle", wait_s=1.0, source="tray")
            self.assertTrue(r_cyc["ok"], r_cyc)
            self.assertEqual(r_cyc["wait_s"], 1.0)
            self.assertAlmostEqual(sum(slept), 1.0, places=2)

            st = mgr._device_states["main"]
            self.assertEqual(st["history_ts"], [])
            self.assertEqual(st["last_op_ts"], 0.0)
            self.assertEqual(st["last_off_ts"], 0.0)
            live0 = mgr.get_policy_info()["devices"][0]["live"]
            self.assertEqual(live0["ops_used_in_window"], 0)
            self.assertEqual(live0["ops_remaining_in_window"], 3)
            self.assertEqual(live0["cooldown_remaining_s"], 0.0)

            # 3. 紧接着发起 MCP 写操作立即通过且只占 1/3 配额；填满 3/3 后 MCP 被拒，但 GUI/托盘仍立即可执行
            r_m1 = mgr.execute("off", auto_wait=False, source="mcp:bot")
            self.assertTrue(r_m1["ok"])
            clock[0] += 15.0
            self.assertTrue(mgr.execute("on", auto_wait=False, source="mcp:bot")["ok"])
            clock[0] += 15.0
            self.assertTrue(mgr.execute("off", auto_wait=False, source="mcp:bot")["ok"])
            clock[0] += 15.0

            r_m_deny = mgr.execute("on", auto_wait=False, source="mcp:bot")
            self.assertFalse(r_m_deny["ok"])
            self.assertEqual(r_m_deny["error_code"], "RATE_LIMITED")
            self.assertIn("MCP", r_m_deny["error"])

            # 即使 MCP 配额已满，面板与托盘手动操作依然零拦截立即生效
            r_gui_ok = mgr.execute("on", auto_wait=False, source="gui")
            self.assertTrue(r_gui_ok["ok"], r_gui_ok)
            r_tray_ok = mgr.execute("off", auto_wait=False, source="tray")
            self.assertTrue(r_tray_ok["ok"], r_tray_ok)

    def test_reset_helpers_and_default_max_ops_20(self) -> None:
        self.assertEqual(DEFAULT_DEVICE_GUARD["max_ops_in_window"], 20)
        self.assertEqual(DEFAULT_DEVICE_GUARD["status_cache_ttl_s"], DEFAULT_STATUS_CACHE_TTL_S)

        dirty_dev = {
            "id": "lab-1",
            "name": "实验室开关",
            "driver": "serial_ch340_4b",
            "options": {"port": "MOCK_PORT", "baud": 115200, "read_wait_s": 0.9, "io_timeout_s": 12.0},
            "guard": {"min_interval_s": 1.0, "off_to_on_min_s": 2.0, "window_s": 60.0, "max_ops_in_window": 99, "status_cache_ttl_s": 15.0},
        }
        reset_dev = build_reset_device_params(dirty_dev)
        self.assertEqual(reset_dev["id"], "lab-1")
        self.assertEqual(reset_dev["name"], "实验室开关")
        self.assertEqual(reset_dev["options"]["port"], "MOCK_PORT")
        self.assertEqual(reset_dev["options"]["baud"], 9600)
        self.assertEqual(reset_dev["options"]["io_timeout_s"], 5.0)
        self.assertEqual(reset_dev["guard"]["max_ops_in_window"], 20)
        self.assertEqual(reset_dev["guard"]["status_cache_ttl_s"], 2.0)

        dirty_cfg = {
            "language": "en",
            "active_device_id": "lab-1",
            "start_tunnels_on_launch": True,
            "quit_stop_tunnels": True,
            "tunnel_probe_interval_sec": 300,
            "mcp": {"enabled": False, "host": "127.0.0.1", "port": 24000, "auth_enabled": True},
            "devices": [dirty_dev],
            "targets": [{"name": "VM1", "user": "u", "host": "h", "port": 22, "key": "", "remote_port": 22380, "enabled": True}],
        }
        keep_tun = build_reset_defaults_config(dirty_cfg, clear_tunnels=False)
        self.assertEqual(keep_tun["language"], "en")
        self.assertEqual(keep_tun["mcp"], {"enabled": True, "host": "127.0.0.1", "port": DEFAULT_MCP_PORT, "auth_enabled": False})
        self.assertFalse(keep_tun["start_tunnels_on_launch"])
        self.assertEqual(keep_tun["devices"][0]["options"]["port"], "MOCK_PORT")
        self.assertEqual(keep_tun["devices"][0]["guard"]["max_ops_in_window"], 20)
        self.assertEqual(len(keep_tun["targets"]), 1)

        drop_tun = build_reset_defaults_config(dirty_cfg, clear_tunnels=True)
        self.assertEqual(drop_tun["targets"], [])


if __name__ == "__main__":
    unittest.main()
