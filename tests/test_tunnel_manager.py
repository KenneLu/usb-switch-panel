# -*- coding: utf-8 -*-
"""VM 反向隧道管理单元测试：参数防注入、逐参数精确匹配、有界停止与启动 stderr 采集。"""
from __future__ import annotations

import io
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
from tunnel_manager import TunnelManager, build_ssh_command, matches_tunnel_cmdline_args  # noqa: E402


class _FakeProc:
    def __init__(self, *, exit_code: int | None = None, stderr_text: str = "") -> None:
        self.returncode = exit_code
        self.terminated = False
        self.killed = False
        self.stderr = io.StringIO(stderr_text)

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 0

    def kill(self):
        self.killed = True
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


class TestTunnelManager(unittest.TestCase):
    def setUp(self) -> None:
        self.target = {
            "name": "LabVM",
            "user": "dev",
            "host": "vm.example.local",
            "port": 2222,
            "key": "",
            "remote_port": 22380,
            "enabled": True,
        }

    def test_build_ssh_command_inserts_double_dash_before_host(self) -> None:
        cmd = build_ssh_command(self.target, local_port=23380, ssh_exe="ssh.exe")
        self.assertIn("BatchMode=yes", cmd)
        self.assertIn("127.0.0.1:22380:127.0.0.1:23380", cmd)
        dd_idx = cmd.index("--")
        self.assertEqual(cmd[dd_idx + 1], "dev@vm.example.local")

    def test_exact_cmdline_arg_matching_never_touches_other_tunnels(self) -> None:
        own_cmd = [
            r"C:\Windows\System32\OpenSSH\ssh.exe",
            "-o", "BatchMode=yes",
            "-N", "-p", "2222",
            "-R", "127.0.0.1:22380:127.0.0.1:23380",
            "--", "dev@vm.example.local",
        ]
        other_service_cmd = [
            r"C:\Windows\System32\OpenSSH\ssh.exe",
            "-o", "BatchMode=yes",
            "-N", "-p", "2222",
            "-R", "127.0.0.1:22333:127.0.0.1:2333",
            "--", "dev@vm.example.local",
        ]
        wrong_host_cmd = [
            "ssh.exe", "-N", "-p", "2222",
            "-R", "127.0.0.1:22380:127.0.0.1:23380",
            "--", "dev@other.example.local",
        ]
        not_ssh_cmd = [
            "python.exe", "-c", "print('127.0.0.1:22380:127.0.0.1:23380 dev@vm.example.local')",
        ]

        self.assertTrue(matches_tunnel_cmdline_args(own_cmd, self.target, 23380))
        self.assertFalse(matches_tunnel_cmdline_args(other_service_cmd, self.target, 23380))
        self.assertFalse(matches_tunnel_cmdline_args(wrong_host_cmd, self.target, 23380))
        self.assertFalse(matches_tunnel_cmdline_args(not_ssh_cmd, self.target, 23380))

    def test_connect_requires_local_mcp_and_reports_start_success(self) -> None:
        local_up = [False]
        remote_up = [False]
        spawned: list[_FakeProc] = []

        def _spawn(_cmd):
            p = _FakeProc(exit_code=None)
            spawned.append(p)
            remote_up[0] = True
            return p

        tm = TunnelManager(
            local_port_getter=lambda: 23380,
            local_health_fn=lambda _p: local_up[0],
            remote_probe_fn=lambda _t, _lp: remote_up[0],
            spawn_fn=_spawn,
        )
        tm.sync_targets([self.target])

        ok1, msg1 = tm.connect_target(self.target, wait_verify_s=0.5)
        self.assertFalse(ok1)
        self.assertIn("23380", msg1)

        local_up[0] = True
        ok2, _ = tm.connect_target(self.target, wait_verify_s=1.0)
        self.assertTrue(ok2)
        self.assertTrue(tm.any_online())
        self.assertEqual(len(spawned), 1)

    def test_disconnect_stops_owned_and_matching_adopted_only(self) -> None:
        own_adopted = _FakePsProc(
            1001,
            ["ssh.exe", "-N", "-p", "2222", "-R", "127.0.0.1:22380:127.0.0.1:23380", "--", "dev@vm.example.local"],
        )
        unrelated_tunnel = _FakePsProc(
            1002,
            ["ssh.exe", "-N", "-p", "2222", "-R", "127.0.0.1:22333:127.0.0.1:2333", "--", "dev@vm.example.local"],
        )
        tm = TunnelManager(
            local_port_getter=lambda: 23380,
            local_health_fn=lambda _p: True,
            remote_probe_fn=lambda _t, _lp: False,
            process_iter_fn=lambda: [own_adopted, unrelated_tunnel],
        )
        tm.sync_targets([self.target])
        tm.disconnect_target(self.target, stop_adopted=True)
        self.assertTrue(own_adopted.terminated)
        self.assertFalse(unrelated_tunnel.terminated)

    def test_disconnect_targets_explicit_local_port_and_sync_targets_stops_stale_owned(self) -> None:
        port_box = [23381]
        owned_proc = _FakeProc(exit_code=None)
        old_port_adopted = _FakePsProc(
            2001,
            ["ssh.exe", "-N", "-p", "2222", "-R", "127.0.0.1:22380:127.0.0.1:23381", "--", "dev@vm.example.local"],
        )
        new_port_proc = _FakePsProc(
            2002,
            ["ssh.exe", "-N", "-p", "2222", "-R", "127.0.0.1:22380:127.0.0.1:23380", "--", "dev@vm.example.local"],
        )
        unrelated_tunnel = _FakePsProc(
            2003,
            ["ssh.exe", "-N", "-p", "2222", "-R", "127.0.0.1:22333:127.0.0.1:2333", "--", "dev@vm.example.local"],
        )
        remote_up = [False]

        def _spawn(_cmd):
            remote_up[0] = True
            return owned_proc

        tm = TunnelManager(
            local_port_getter=lambda: port_box[0],
            local_health_fn=lambda _p: True,
            remote_probe_fn=lambda _t, _lp: remote_up[0],
            spawn_fn=_spawn,
            process_iter_fn=lambda: [old_port_adopted, new_port_proc, unrelated_tunnel],
        )
        tm.sync_targets([self.target])
        ok, _ = tm.connect_target(self.target, wait_verify_s=0.5)
        self.assertTrue(ok)
        self.assertFalse(owned_proc.terminated)

        # 模拟 MCP 已切到新端口 23380 且配置目标被清空 -> sync_targets([]) 立即停掉已托管 owned 进程
        port_box[0] = 23380
        tm.sync_targets([])
        self.assertTrue(owned_proc.terminated)

        # 再按旧目标快照与 old_port=23381 清理收养态 -> 精准停旧端口，不动新端口与无关隧道
        tm.disconnect_targets([self.target], stop_adopted=True, local_port=23381)
        self.assertTrue(old_port_adopted.terminated)
        self.assertFalse(new_port_proc.terminated)
        self.assertFalse(unrelated_tunnel.terminated)
        self.assertEqual(tm.summary()["items"], [])

    def test_probe_first_monitor_loop_auto_adopts_and_notifies_once(self) -> None:
        import tempfile
        import threading
        import time

        transitions: list[tuple[str, bool]] = []
        probed = threading.Event()

        def _remote(_t, _lp):
            probed.set()
            return True

        with tempfile.TemporaryDirectory(prefix="usp-tunnel-key-") as td:
            sample_key = str(Path(td) / "id_ed25519")
            tm = TunnelManager(
                local_port_getter=lambda: 23380,
                local_health_fn=lambda _p: True,
                remote_probe_fn=_remote,
                scan_keys_fn=lambda: [sample_key],
                on_transition=lambda t, conn, _d: transitions.append((t["name"], conn)),
            )
            tm.sync_targets([self.target])
            stop = threading.Event()
            thr = threading.Thread(
                target=tm.run_monitor_loop,
                args=(stop,),
                kwargs={"interval_getter": lambda: 300, "auto_connect_getter": lambda: False, "initial_wait_local_s": 0.5},
                daemon=True,
            )
            thr.start()
            try:
                self.assertTrue(probed.wait(timeout=3.0))
                deadline = time.monotonic() + 2.0
                while not tm.any_online() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(tm.any_online())
                self.assertTrue(tm.summary()["items"][0]["has_key"])
                self.assertEqual(transitions, [("LabVM", True)])
            finally:
                stop.set()
                tm.wake()
                thr.join(timeout=3.0)


if __name__ == "__main__":
    unittest.main()
