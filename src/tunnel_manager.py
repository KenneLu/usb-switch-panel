# -*- coding: utf-8 -*-
"""VM 虚拟机 SSH 反向隧道管理：复用 template.tunnel_kit，实现三层探活、自愈与精确有界停止。"""
from __future__ import annotations

import copy
import os
import shlex
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from template.tunnel_kit import tunnel_kit

from switch_manager import DEFAULT_MCP_PORT, DEFAULT_REMOTE_PORT

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PROBE_INTERVAL_CHOICES = (20, 60, 300, 900, 3600)


def resolve_ssh_exe() -> str:
    """优先使用系统目录 OpenSSH 客户端全路径，找不到时回退 PATH 中的 ssh。"""
    system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    candidate = Path(system_root) / "System32" / "OpenSSH" / "ssh.exe"
    if candidate.is_file():
        return str(candidate)
    return "ssh"


def target_key(target: dict[str, Any]) -> str:
    user = str(target.get("user") or "").strip()
    host = str(target.get("host") or "").strip()
    port = int(target.get("port", 22) or 22)
    remote_port = int(target.get("remote_port", DEFAULT_REMOTE_PORT) or DEFAULT_REMOTE_PORT)
    return f"{user}@{host}:{port}:{remote_port}"


def target_connection(target: dict[str, Any]) -> str:
    user = str(target.get("user") or "").strip()
    host = str(target.get("host") or "").strip()
    return f"{user}@{host}" if user else host


def build_ssh_command(
    target: dict[str, Any],
    local_port: int = DEFAULT_MCP_PORT,
    remote_command: str | None = None,
    *,
    ssh_exe: str | None = None,
) -> list[str]:
    """构造安全的 SSH 命令行（强制 BatchMode、在目标主机前插入 `--` 防选项注入）。"""
    exe = ssh_exe or resolve_ssh_exe()
    cmd = [
        exe,
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=8",
        "-o",
        "StrictHostKeyChecking=accept-new",
    ]
    key = str(target.get("key") or "").strip()
    if key:
        cmd += ["-i", str(Path(key).expanduser())]

    conn = target_connection(target)
    ssh_port = int(target.get("port", 22) or 22)
    if remote_command is None:
        reverse_args = tunnel_kit.build_reverse_args(
            {
                "host": conn,
                "port": ssh_port,
                "remote_port": int(target.get("remote_port", DEFAULT_REMOTE_PORT) or DEFAULT_REMOTE_PORT),
                "local_host": "127.0.0.1",
                "local_port": int(local_port),
            },
            remote_bind="127.0.0.1",
        )
        # 在目标主机前插入 "--" 阻断以 "-" 开头的主机名参数注入
        cmd += [*reverse_args[:-1], "--", reverse_args[-1]]
    else:
        cmd += ["-p", str(ssh_port), "--", conn, remote_command]
    return cmd


def _split_cmdline(cmdline: list[str] | str) -> list[str]:
    if isinstance(cmdline, (list, tuple)):
        return [str(part) for part in cmdline if part is not None]
    text = str(cmdline or "").strip()
    if not text:
        return []
    try:
        return shlex.split(text, posix=(os.name != "nt"))
    except ValueError:
        return text.split()


def matches_tunnel_cmdline_args(
    cmdline: list[str] | str,
    target: dict[str, Any],
    local_port: int,
) -> bool:
    """逐参数精确匹配目标反向隧道进程，绝不做模糊子串匹配，防止误伤同机其他 SSH 隧道。"""
    args = _split_cmdline(cmdline)
    if not args:
        return False
    exe_name = Path(args[0].strip('"')).name.lower()
    if not exe_name.startswith("ssh"):
        return False

    remote_port = int(target.get("remote_port", DEFAULT_REMOTE_PORT) or DEFAULT_REMOTE_PORT)
    expected_fwd = f"127.0.0.1:{remote_port}:127.0.0.1:{int(local_port)}"
    expected_conn = target_connection(target)
    expected_port = str(int(target.get("port", 22) or 22))
    if not expected_conn:
        return False

    has_exact_fwd = False
    has_exact_conn = False
    seen_port: str | None = None

    i = 1
    while i < len(args):
        tok = args[i]
        if tok == "-R" and i + 1 < len(args):
            if args[i + 1] == expected_fwd:
                has_exact_fwd = True
            i += 2
            continue
        if tok.startswith("-R") and tok[2:] == expected_fwd:
            has_exact_fwd = True
            i += 1
            continue
        if tok == "-p" and i + 1 < len(args):
            seen_port = args[i + 1]
            i += 2
            continue
        if tok.startswith("-p") and len(tok) > 2:
            seen_port = tok[2:]
            i += 1
            continue
        if tok == expected_conn:
            has_exact_conn = True
        i += 1

    if not (has_exact_fwd and has_exact_conn):
        return False
    if seen_port is not None and seen_port != expected_port:
        return False
    return True


def _probe_local_health(local_port: int, timeout_s: float = 2.0) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(f"http://127.0.0.1:{int(local_port)}/healthz", method="GET")
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            if resp.status != 200:
                return False
            body = resp.read().decode("utf-8", errors="replace").replace(" ", "").lower()
            return '"ok":true' in body
    except (OSError, urllib.error.URLError, ValueError):
        return False


def _probe_remote_health(target: dict[str, Any], local_port: int, ssh_exe: str | None = None) -> bool:
    remote_port = int(target.get("remote_port", DEFAULT_REMOTE_PORT) or DEFAULT_REMOTE_PORT)
    remote_cmd = f"curl -sf --max-time 5 http://127.0.0.1:{remote_port}/healthz"
    try:
        res = subprocess.run(
            build_ssh_command(target, local_port, remote_cmd, ssh_exe=ssh_exe),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            close_fds=True,
            creationflags=CREATE_NO_WINDOW,
            timeout=12,
        )
        return res.returncode == 0 and '"ok":true' in (res.stdout or "").replace(" ", "").lower()
    except (OSError, subprocess.TimeoutExpired):
        return False


def _drain_first_stderr_line(stream: Any, box: dict[str, str]) -> None:
    """后台排空 SSH stderr，仅缓存首条非空错误行，避免管道缓冲区阻塞常驻隧道。"""
    if stream is None:
        return
    try:
        for line in stream:
            cleaned = (line or "").strip()
            if cleaned and not box.get("first_line"):
                box["first_line"] = cleaned[:240]
    except Exception:
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass


def _stop_adopted_processes(
    target: dict[str, Any],
    local_port: int,
    *,
    process_iter_fn: Callable[[], list[Any]] | None = None,
    log: Callable[..., None] = lambda *a: None,
) -> int:
    """按逐参数精确签名补停收养态隧道进程，返回停止个数。"""
    stopped = 0
    if process_iter_fn is not None:
        procs = process_iter_fn()
    else:
        try:
            import psutil

            procs = list(psutil.process_iter(["pid", "cmdline"]))
        except Exception:
            return 0

    for proc in procs:
        try:
            info = getattr(proc, "info", None) or {}
            cmdline = info.get("cmdline")
            if not cmdline:
                continue
            if not matches_tunnel_cmdline_args(cmdline, target, local_port):
                continue
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
            stopped += 1
        except Exception as exc:
            log("adopted tunnel terminate skipped:", exc)
    return stopped


class TunnelManager:
    """多目标 VM SSH 反向隧道管理器。"""

    def __init__(
        self,
        *,
        local_port_getter: Callable[[], int],
        local_health_fn: Callable[[int], bool] | None = None,
        remote_probe_fn: Callable[[dict[str, Any], int], bool] | None = None,
        spawn_fn: Callable[[list[str]], Any] | None = None,
        process_iter_fn: Callable[[], list[Any]] | None = None,
        on_change: Callable[[dict[str, Any]], None] | None = None,
        log: Callable[..., None] = lambda *a: None,
    ) -> None:
        self._local_port_getter = local_port_getter
        self._local_health_fn = local_health_fn or _probe_local_health
        self._remote_probe_fn = remote_probe_fn or (lambda t, lp: _probe_remote_health(t, lp))
        self._spawn_fn = spawn_fn
        self._process_iter_fn = process_iter_fn
        self._on_change = on_change
        self._log = log

        self._lock = threading.RLock()
        self._targets: list[dict[str, Any]] = []
        self._runners: dict[str, tunnel_kit.TunnelTarget] = {}
        self._states: dict[str, dict[str, Any]] = {}
        self._wanted: dict[str, bool] = {}
        self._stderr_boxes: dict[str, dict[str, str]] = {}

    def _local_port(self) -> int:
        try:
            port = int(self._local_port_getter())
            return port if port > 0 else DEFAULT_MCP_PORT
        except Exception:
            return DEFAULT_MCP_PORT

    def _emit_change(self) -> None:
        if self._on_change is not None:
            try:
                self._on_change(self.summary())
            except Exception as exc:
                self._log("tunnel listener error:", exc)

    def _make_runner(self, target: dict[str, Any]) -> tunnel_kit.TunnelTarget:
        key = target_key(target)
        err_box = self._stderr_boxes.setdefault(key, {"first_line": ""})

        def _probe() -> bool:
            lp = self._local_port()
            if not self._local_health_fn(lp):
                return False
            return bool(self._remote_probe_fn(target, lp))

        def _spawn(reverse_args: list[str]) -> Any:
            err_box["first_line"] = ""
            cmd = [
                resolve_ssh_exe(),
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=8",
                "-o",
                "StrictHostKeyChecking=accept-new",
            ]
            key_path = str(target.get("key") or "").strip()
            if key_path:
                cmd += ["-i", str(Path(key_path).expanduser())]
            cmd += [*reverse_args[:-1], "--", reverse_args[-1]]
            if self._spawn_fn is not None:
                return self._spawn_fn(cmd)
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                close_fds=True,
                creationflags=CREATE_NO_WINDOW,
            )
            threading.Thread(
                target=_drain_first_stderr_line,
                args=(proc.stderr, err_box),
                name="tunnel-stderr-drain",
                daemon=True,
            ).start()
            return proc

        def _matches(cmdline: str) -> bool:
            return matches_tunnel_cmdline_args(cmdline, target, self._local_port())

        spec = {
            "host": target_connection(target),
            "port": int(target.get("port", 22) or 22),
            "remote_port": int(target.get("remote_port", DEFAULT_REMOTE_PORT) or DEFAULT_REMOTE_PORT),
            "local_host": "127.0.0.1",
            "local_port": self._local_port(),
        }
        return tunnel_kit.TunnelTarget(
            spec,
            probe=_probe,
            spawn=_spawn,
            matches=_matches,
            remote_bind="127.0.0.1",
            log=self._log,
        )

    def sync_targets(self, targets: list[dict[str, Any]]) -> None:
        """同步配置中的目标列表，为新目标建立 runner，清理已移除目标的元数据。"""
        with self._lock:
            self._targets = [copy.deepcopy(t) for t in targets if isinstance(t, dict)]
            active_keys = set()
            for t in self._targets:
                key = target_key(t)
                active_keys.add(key)
                if key not in self._runners:
                    self._runners[key] = self._make_runner(t)
                else:
                    # 同步可能变化的本地 MCP 端口
                    self._runners[key].target["local_port"] = self._local_port()
                self._states.setdefault(
                    key,
                    {
                        "name": t.get("name") or t.get("host") or key,
                        "connected": False,
                        "state": tunnel_kit.STATE_NONE,
                        "last_error": "",
                        "enabled": bool(t.get("enabled", True)),
                    },
                )
                self._states[key]["name"] = t.get("name") or t.get("host") or key
                self._states[key]["enabled"] = bool(t.get("enabled", True))
            stale_runners: list[tunnel_kit.TunnelTarget] = []
            for stale in list(self._runners):
                if stale not in active_keys:
                    runner = self._runners.pop(stale, None)
                    if runner is not None:
                        stale_runners.append(runner)
                    self._states.pop(stale, None)
                    self._wanted.pop(stale, None)
        for runner in stale_runners:
            try:
                runner.stop_owned_only()
            except Exception as exc:
                self._log("stale tunnel runner stop failed:", exc)
        self._emit_change()

    def connect_target(self, target: dict[str, Any], *, wait_verify_s: float = 5.0) -> tuple[bool, str]:
        """用户手动或启动自动连接：先核对本机 MCP 健康，再直接调用 start() 并采集失败首行。"""
        key = target_key(target)
        host = str(target.get("host") or "").strip()
        if not host:
            return False, "未填写虚拟机主机地址"
        lp = self._local_port()
        if not self._local_health_fn(lp):
            msg = f"本机 MCP 服务（127.0.0.1:{lp}）尚未就绪"
            self._set_state(key, False, tunnel_kit.STATE_NONE, msg)
            return False, msg

        with self._lock:
            self._wanted[key] = True
            runner = self._runners.get(key)
            if runner is None:
                runner = self._make_runner(target)
                self._runners[key] = runner
            else:
                runner.target["local_port"] = lp

        # 若远端链路已通（例如收养既有进程），直接标为在线
        if runner.alive():
            if runner.state == tunnel_kit.STATE_NONE:
                runner.state = tunnel_kit.STATE_ADOPTED
            self._set_state(key, True, runner.state, "")
            return True, "隧道已连接"

        ok, msg = runner.start()
        if not ok:
            self._set_state(key, False, runner.state, msg)
            return False, msg

        deadline = time.monotonic() + max(0.2, float(wait_verify_s))
        while time.monotonic() < deadline:
            proc = runner.proc
            if proc is not None and proc.poll() is not None:
                time.sleep(0.05)
                err_first = (self._stderr_boxes.get(key) or {}).get("first_line", "")
                detail = err_first or f"ssh exited with code {proc.returncode}"
                runner.stop_owned_only()
                self._set_state(key, False, tunnel_kit.STATE_NONE, detail)
                return False, detail
            if runner.alive():
                self._set_state(key, True, runner.state, "")
                return True, "隧道已连接"
            time.sleep(0.25)

        err_first = (self._stderr_boxes.get(key) or {}).get("first_line", "")
        detail = err_first or "远端健康探测超时，请检查 SSH 密钥与虚拟机状态"
        runner.stop_owned_only()
        self._set_state(key, False, tunnel_kit.STATE_NONE, detail)
        return False, detail

    def disconnect_target(
        self,
        target: dict[str, Any],
        *,
        stop_adopted: bool = True,
        local_port: int | None = None,
    ) -> None:
        """用户主动断开、跨端口重建或清空目标：先停 OWNED，再按精确逐参数签名补停收养态。"""
        key = target_key(target)
        lp = int(local_port) if local_port is not None and int(local_port) > 0 else self._local_port()
        with self._lock:
            self._wanted[key] = False
            runner = self._runners.get(key)
            tracked = (key in self._runners) or (key in self._states)
        if runner is not None:
            runner.stop_owned_only()
        if stop_adopted:
            _stop_adopted_processes(target, lp, process_iter_fn=self._process_iter_fn, log=self._log)
            if runner is not None:
                runner.state = tunnel_kit.STATE_NONE
        if tracked:
            self._set_state(key, False, tunnel_kit.STATE_NONE, "")

    def disconnect_targets(
        self,
        targets: list[dict[str, Any]],
        *,
        stop_adopted: bool = True,
        local_port: int | None = None,
    ) -> None:
        """按显式目标快照与可选旧本地端口批量断开隧道（不受后续 sync_targets 清空影响）。"""
        for t in targets:
            if isinstance(t, dict) and str(t.get("host") or "").strip():
                self.disconnect_target(t, stop_adopted=stop_adopted, local_port=local_port)

    def connect_all_enabled(self) -> tuple[bool, str]:
        with self._lock:
            targets = [copy.deepcopy(t) for t in self._targets if t.get("enabled", True) and str(t.get("host") or "").strip()]
        if not targets:
            return False, "没有启用的 VM 目标"
        errors = []
        for t in targets:
            ok, detail = self.connect_target(t)
            if not ok:
                errors.append(f"{t.get('name') or t.get('host')}: {detail}")
        if errors:
            return False, "；".join(errors)
        return True, f"已连接 {len(targets)} 条隧道"

    def disconnect_all(self, *, stop_adopted: bool = True, local_port: int | None = None) -> None:
        with self._lock:
            targets = [copy.deepcopy(t) for t in self._targets]
        self.disconnect_targets(targets, stop_adopted=stop_adopted, local_port=local_port)

    def probe_and_heal_once(self) -> dict[str, Any]:
        """后台巡检单轮：仅对 wanted 目标执行 tunnel_kit.monitor_once() 自愈，其余仅只读探活。"""
        with self._lock:
            pairs = [
                (copy.deepcopy(t), target_key(t), self._runners.get(target_key(t)), bool(self._wanted.get(target_key(t))))
                for t in self._targets
                if str(t.get("host") or "").strip()
            ]
        lp = self._local_port()
        for t, key, runner, wanted in pairs:
            if runner is None:
                continue
            runner.target["local_port"] = lp
            if wanted:
                ok, msg = runner.monitor_once()
                self._set_state(key, bool(ok), runner.state, "" if ok else msg)
            else:
                alive = runner.alive()
                if alive and runner.state == tunnel_kit.STATE_NONE:
                    runner.state = tunnel_kit.STATE_ADOPTED
                self._set_state(key, bool(alive), runner.state, "")
        return self.summary()

    def _set_state(self, key: str, connected: bool, state: str, last_error: str) -> None:
        changed = False
        with self._lock:
            entry = self._states.setdefault(
                key, {"name": key, "connected": False, "state": tunnel_kit.STATE_NONE, "last_error": "", "enabled": True}
            )
            if (
                entry.get("connected") != bool(connected)
                or entry.get("state") != state
                or entry.get("last_error") != last_error
            ):
                entry["connected"] = bool(connected)
                entry["state"] = state
                entry["last_error"] = last_error
                changed = True
        if changed:
            self._emit_change()

    def any_online(self) -> bool:
        with self._lock:
            return any(bool(v.get("connected")) for v in self._states.values())

    def summary(self) -> dict[str, Any]:
        with self._lock:
            items = []
            for t in self._targets:
                key = target_key(t)
                st = self._states.get(key) or {}
                items.append(
                    {
                        "key": key,
                        "name": t.get("name") or t.get("host") or key,
                        "host": t.get("host") or "",
                        "user": t.get("user") or "",
                        "port": int(t.get("port", 22) or 22),
                        "remote_port": int(t.get("remote_port", DEFAULT_REMOTE_PORT) or DEFAULT_REMOTE_PORT),
                        "enabled": bool(t.get("enabled", True)),
                        "connected": bool(st.get("connected", False)),
                        "state": st.get("state", tunnel_kit.STATE_NONE),
                        "last_error": st.get("last_error", ""),
                    }
                )
            online = sum(1 for item in items if item["connected"])
            return {
                "online": online,
                "total": len(items),
                "any_online": online > 0,
                "items": items,
            }
