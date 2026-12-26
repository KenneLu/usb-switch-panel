# -*- coding: utf-8 -*-
"""CH340 四字节裸帧串口开关驱动（含 Windows 内核 IRP 防挂死加固）。

协议规范（9600 8N1，无换行、无 CRC）：
  * 带反馈开：A0 01 03 A4
  * 带反馈关：A0 01 02 A3
  * 状态查询：A0 01 05 A6
  * 翻转状态：A0 01 04 A5
  * 合法回包：A0 01 01 A2（开）/ A0 01 00 A1（关）

Windows CH340 防挂死要点：
  1. 显式关闭软件与硬件流控（xonxoff/rtscts/dsrdtr=False），且严禁调用 ser.flush()；
  2. 真实串口收发在独立短生命周期子进程中受硬墙钟超时保护，超时立即终止并返回 stuck_pid；
  3. 验活 stuck_pid 时同时校验进程创建时间（GetProcessTimes）与 WaitForSingleObject，
     兼顾内核 IRP 滞留检测与防 OS PID 复用误判。
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable

from .base import DriverResult, SwitchDriver

VID = 0x1A86
PID = 0x7523
DEFAULT_BAUD = 9600
DEFAULT_READ_WAIT_S = 0.25
DEFAULT_IO_TIMEOUT_S = 5.0

CMD_ON = bytes((0xA0, 0x01, 0x03, 0xA4))
CMD_OFF = bytes((0xA0, 0x01, 0x02, 0xA3))
CMD_QUERY = bytes((0xA0, 0x01, 0x05, 0xA6))
CMD_TOGGLE = bytes((0xA0, 0x01, 0x04, 0xA5))

REPLY_ON = bytes((0xA0, 0x01, 0x01, 0xA2))
REPLY_OFF = bytes((0xA0, 0x01, 0x00, 0xA1))

IO_WORKER_FLAG = "--_serial-io-worker"
IO_WORKER_PREFIX = "__USB_SWITCH_IO__:"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def format_hex(data: bytes) -> str:
    return " ".join(f"{b:02X}" for b in data) if data else ""


def parse_reply_state(raw: bytes) -> str | None:
    """从开关板回包中解析状态（'on' / 'off' / None），允许前导噪声字节。"""
    if not raw:
        return None
    if REPLY_ON in raw:
        return "on"
    if REPLY_OFF in raw:
        return "off"
    return None


def _is_access_denied(text: str) -> bool:
    low = (text or "").lower()
    return (
        "access is denied" in low
        or "permissionerror" in low
        or "拒绝访问" in low
        or "permission denied" in low
    )


def _format_open_error(port: str, exc_msg: str) -> tuple[str, str]:
    if _is_access_denied(exc_msg):
        return (
            "PORT_BUSY",
            f"串口 {port} 被其他程序占用，请关闭占用该端口的串口工具或检查虚拟机 USB 弹窗；"
            "若确认无进程占用仍拒绝访问，请拔插 CH340 USB 适配器 3 秒后重试",
        )
    return ("OPEN_ERROR", f"无法打开串口 {port}: {exc_msg}")


def _win32_kernel32():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.WaitForSingleObject.restype = wintypes.DWORD
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    ]
    k32.GetProcessTimes.restype = wintypes.BOOL
    return k32


def _read_handle_create_time(k32: Any, handle: int) -> int | None:
    ct = wintypes.FILETIME()
    et = wintypes.FILETIME()
    kt = wintypes.FILETIME()
    ut = wintypes.FILETIME()
    if not k32.GetProcessTimes(handle, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)):
        return None
    return (int(ct.dwHighDateTime) << 32) | int(ct.dwLowDateTime)


def get_process_create_time(pid: int) -> int | None:
    """读取目标进程创建时间（Windows FILETIME 64-bit 整数），用于防止 PID 复用误判。"""
    if pid <= 0 or os.name != "nt":
        return None
    try:
        k32 = _win32_kernel32()
        process_query_limited = 0x1000
        handle = k32.OpenProcess(process_query_limited, False, int(pid))
        if not handle:
            return None
        try:
            return _read_handle_create_time(k32, handle)
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return None


def is_pid_alive(pid: int, expected_created_at: int | None = None) -> bool:
    """判断进程是否存活（含 TerminateProcess 后仍滞留内核 IRP 未退出的进程，并防 PID 复用）。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            k32 = _win32_kernel32()
            synchronize = 0x00100000
            process_query_limited = 0x1000
            wait_timeout = 0x00000102
            still_active = 259
            handle = k32.OpenProcess(synchronize | process_query_limited, False, int(pid))
            if not handle:
                return False
            try:
                if expected_created_at is not None:
                    actual_ct = _read_handle_create_time(k32, handle)
                    if actual_ct is not None and actual_ct != int(expected_created_at):
                        return False
                wait_rc = int(k32.WaitForSingleObject(handle, 0))
                if wait_rc == wait_timeout:
                    return True
                if wait_rc == 0:
                    return False
                exit_code = wintypes.DWORD(0)
                if not k32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return False
                return int(exit_code.value) == still_active
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _default_serial_factory(port: str, baud: int, timeout: float) -> Any:
    import serial  # type: ignore

    return serial.Serial(
        port=port,
        baudrate=baud,
        bytesize=8,
        parity="N",
        stopbits=1,
        timeout=timeout,
        write_timeout=1.0,
        xonxoff=False,
        rtscts=False,
        dsrdtr=False,
    )


def _exchange_frame_inprocess(
    port: str,
    baud: int,
    frame: bytes,
    read_wait_s: float,
    serial_factory: Callable[[str, int, float], Any],
    sleep_fn: Callable[[float], None],
) -> tuple[bytes | None, str, str]:
    """同进程单次短连接串口收发（绝不调用 ser.flush()）。返回 (reply_bytes, error_code, error_msg)。"""
    ser = None
    try:
        try:
            ser = serial_factory(port, baud, 0.3)
        except Exception as exc:
            code, msg = _format_open_error(port, str(exc))
            return None, code, msg

        try:
            ser.reset_input_buffer()
        except Exception:
            pass
        # 4 字节 @ 9600 bps 传输耗时仅 ~4.2ms，随后的 read_wait_s 远超发射耗时；
        # 刻意不调 ser.flush()，规避 Windows CH340 FlushFileBuffers 内核挂死。
        ser.write(frame)
        if read_wait_s > 0:
            sleep_fn(read_wait_s)
        reply = bytes(ser.read(16) or b"")
        return reply, "", ""
    except Exception as exc:
        return None, "IO_ERROR", f"串口 {port} I/O 失败: {exc}"
    finally:
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass


def build_worker_command(
    port: str,
    baud: int,
    frame: bytes,
    read_wait_s: float,
    *,
    frozen: bool | None = None,
    executable: str | None = None,
    entry_script: Path | None = None,
) -> list[str]:
    """构造独立串口 I/O 子进程命令（自动兼容 PyInstaller 冻结态与开发态 pythonw.exe）。"""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    exe = executable or sys.executable
    if is_frozen:
        base = [exe]
    else:
        exe_path = Path(exe)
        if exe_path.name.lower() == "pythonw.exe":
            sibling = exe_path.with_name("python.exe")
            if sibling.is_file():
                exe = str(sibling)
        script = entry_script if entry_script is not None else (Path(__file__).resolve().parents[1] / "main.py")
        base = [exe, str(script)]
    return [
        *base,
        IO_WORKER_FLAG,
        "--port",
        port,
        "--baud",
        str(int(baud)),
        "--frame-hex",
        frame.hex(),
        "--read-wait",
        str(float(read_wait_s)),
    ]


def run_io_worker_argv(
    argv: list[str],
    serial_factory: Callable[[str, int, float], Any] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    """子进程串口 I/O 唯一入口（仅依赖标准库与 pyserial，绝不加载 GUI 或模板套件）。"""
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument(IO_WORKER_FLAG, action="store_true")
    ap.add_argument("--port", default="")
    ap.add_argument("--baud", type=int, default=DEFAULT_BAUD)
    ap.add_argument("--frame-hex", default="")
    ap.add_argument("--read-wait", type=float, default=DEFAULT_READ_WAIT_S)
    args, _ = ap.parse_known_args(argv)

    def _emit(payload: dict[str, Any]) -> None:
        stream = sys.stdout
        if stream is None:
            return
        line = IO_WORKER_PREFIX + json.dumps(payload, ensure_ascii=True) + "\n"
        try:
            stream.write(line)
            stream.flush()
        except Exception:
            pass

    factory = serial_factory or _default_serial_factory
    try:
        frame = bytes.fromhex(args.frame_hex)
    except ValueError as exc:
        _emit({"ok": False, "error_code": "INVALID_FRAME", "error": str(exc)})
        return 2

    reply, err_code, err_msg = _exchange_frame_inprocess(
        args.port,
        args.baud,
        frame,
        args.read_wait,
        factory,
        sleep_fn,
    )
    if reply is None:
        _emit({"ok": False, "error_code": err_code or "IO_ERROR", "error": err_msg})
        return 3
    _emit({"ok": True, "reply_hex": reply.hex()})
    return 0


def parse_worker_stdout(stdout: str) -> dict[str, Any] | None:
    """从子进程标准输出提取最后一条合法协议 JSON（忽略任何意外杂音行）。"""
    if not stdout:
        return None
    for raw_line in reversed(stdout.splitlines()):
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(IO_WORKER_PREFIX):
            line = line[len(IO_WORKER_PREFIX) :]
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict) and "ok" in data:
            return data
    return None


def _exchange_frame_isolated(
    port: str,
    baud: int,
    frame: bytes,
    read_wait_s: float,
    io_timeout_s: float,
) -> tuple[bytes | None, str, str, int | None, int | None]:
    """在独立短生命周期子进程执行串口 I/O，受硬超时围栏保护。"""
    cmd = build_worker_command(port, baud, frame, read_wait_s)
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            close_fds=True,
            creationflags=CREATE_NO_WINDOW,
        )
    except OSError as exc:
        return None, "WORKER_SPAWN_ERROR", f"启动串口工作子进程失败: {exc}", None, None

    try:
        stdout, stderr = proc.communicate(timeout=io_timeout_s)
    except subprocess.TimeoutExpired:
        created_at = get_process_create_time(proc.pid)
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=0.5)
        except Exception:
            pass
        return (
            None,
            "IO_TIMEOUT",
            f"串口 {port} I/O 超时（>{io_timeout_s:.1f}s，子进程 PID={proc.pid} 疑似陷入 "
            "CH340 内核阻塞或被虚拟机 USB 弹窗拦截）；已快速中止，请检查虚拟机弹窗或拔插适配器 3 秒恢复",
            proc.pid,
            created_at,
        )

    data = parse_worker_stdout(stdout or "")
    if data is not None:
        if data.get("ok"):
            return bytes.fromhex(str(data.get("reply_hex") or "")), "", "", None, None
        return (
            None,
            str(data.get("error_code") or "IO_ERROR"),
            str(data.get("error") or f"串口 {port} I/O 失败"),
            None,
            None,
        )

    detail = (stderr or stdout or f"exit={proc.returncode}").strip()[:240]
    return None, "WORKER_CRASH", f"串口 {port} 工作子进程异常退出: {detail}", None, None


class SerialCh340Driver(SwitchDriver):
    """CH340 四字节裸帧 USB 串口开关驱动实现。"""

    driver_type = "serial_ch340_4b"
    display_name_key = "driver_serial_ch340_4b"
    is_test_driver = False

    def __init__(
        self,
        *,
        serial_factory: Callable[[str, int, float], Any] | None = None,
        isolated_runner: Callable[[str, int, bytes, float, float], tuple[bytes | None, str, str, int | None, int | None]] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._serial_factory = serial_factory
        self._isolated_runner = isolated_runner
        self._sleep_fn = sleep_fn

    def endpoint_label(self, options: dict[str, Any]) -> str:
        port = str((options or {}).get("port") or "").strip()
        return port or "--"

    def resource_key(self, options: dict[str, Any]) -> str:
        port = str((options or {}).get("port") or "").strip().upper()
        return f"serial:{port}" if port else "serial:unbound"

    def _run_frame(self, options: dict[str, Any], frame: bytes, expect_state: str | None = None) -> DriverResult:
        opts = options or {}
        port = str(opts.get("port") or "").strip()
        if not port:
            return DriverResult(
                ok=False,
                state="error",
                raw_tx=format_hex(frame),
                error="未配置串口端口，请在面板中选择端口或点击主动指令探测",
                error_code="PORT_NOT_CONFIGURED",
            )
        baud = int(opts.get("baud", DEFAULT_BAUD))
        read_wait_s = float(opts.get("read_wait_s", DEFAULT_READ_WAIT_S))
        io_timeout_s = float(opts.get("io_timeout_s", DEFAULT_IO_TIMEOUT_S))
        t0 = time.monotonic()

        stuck_pid: int | None = None
        stuck_created_at: int | None = None
        if self._serial_factory is not None:
            reply, err_code, err_msg = _exchange_frame_inprocess(
                port, baud, frame, read_wait_s, self._serial_factory, self._sleep_fn
            )
        elif self._isolated_runner is not None:
            reply, err_code, err_msg, stuck_pid, stuck_created_at = self._isolated_runner(
                port, baud, frame, read_wait_s, io_timeout_s
            )
        elif io_timeout_s > 0:
            reply, err_code, err_msg, stuck_pid, stuck_created_at = _exchange_frame_isolated(
                port, baud, frame, read_wait_s, io_timeout_s
            )
        else:
            reply, err_code, err_msg = _exchange_frame_inprocess(
                port, baud, frame, read_wait_s, _default_serial_factory, self._sleep_fn
            )

        latency_ms = max(0, int((time.monotonic() - t0) * 1000))
        if reply is None:
            return DriverResult(
                ok=False,
                state="error",
                raw_tx=format_hex(frame),
                raw_rx="",
                latency_ms=latency_ms,
                error=err_msg,
                error_code=err_code,
                stuck_pid=stuck_pid,
                stuck_created_at=stuck_created_at,
            )

        parsed = parse_reply_state(reply)
        raw_rx = format_hex(reply)
        if parsed is None:
            return DriverResult(
                ok=False,
                state="unknown",
                raw_tx=format_hex(frame),
                raw_rx=raw_rx,
                latency_ms=latency_ms,
                error=f"串口 {port} 未返回合法状态帧（收到: {raw_rx or '<空>'}）",
                error_code="NO_RESPONSE",
            )
        if expect_state is not None and parsed != expect_state:
            return DriverResult(
                ok=False,
                state=parsed,
                raw_tx=format_hex(frame),
                raw_rx=raw_rx,
                latency_ms=latency_ms,
                error=f"指令回执与期望不符：期望 {expect_state}，实际 {parsed}",
                error_code="REPLY_MISMATCH",
            )
        return DriverResult(
            ok=True,
            state=parsed,
            raw_tx=format_hex(frame),
            raw_rx=raw_rx,
            latency_ms=latency_ms,
        )

    def query(self, options: dict[str, Any]) -> DriverResult:
        return self._run_frame(options, CMD_QUERY, expect_state=None)

    def set_power(self, options: dict[str, Any], on: bool) -> DriverResult:
        return self._run_frame(options, CMD_ON if on else CMD_OFF, expect_state="on" if on else "off")

    def toggle(self, options: dict[str, Any]) -> DriverResult:
        return self._run_frame(options, CMD_TOGGLE, expect_state=None)

    def list_candidates(self) -> list[str]:
        try:
            from serial.tools import list_ports  # type: ignore

            return [
                info.device
                for info in list_ports.comports()
                if info.vid == VID and info.pid == PID
            ]
        except Exception:
            return []
