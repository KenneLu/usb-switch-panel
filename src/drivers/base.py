# -*- coding: utf-8 -*-
"""开关驱动抽象基类与统一返回数据结构。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass
class DriverResult:
    """单次硬件驱动操作的结构化结果。"""

    ok: bool
    state: str = "unknown"          # "on" | "off" | "unknown" | "error"
    raw_tx: str = ""                # 十六进制或协议报文摘要
    raw_rx: str = ""
    latency_ms: int = 0
    error: str = ""
    error_code: str = ""            # 如 "PORT_BUSY" / "NO_RESPONSE" / "IO_TIMEOUT" / "INVALID_CONFIG"
    stuck_pid: int | None = None
    stuck_created_at: int | None = None


class SwitchDriver(ABC):
    """与传输协议解耦的开关驱动抽象接口。

    任何串口继电器、Wi-Fi HTTP/MQTT 开关或蓝牙开关均只需继承此类并注册至 registry，
    即可无缝复用串行调度、操作护栏、MCP 服务、VM 隧道与桌面控制面板。
    """

    driver_type: str = ""
    display_name_key: str = ""
    is_test_driver: bool = False

    @abstractmethod
    def endpoint_label(self, options: dict[str, Any]) -> str:
        """返回用于 UI 展示的端点短标签（例如 COM 端口号或网络地址）。"""

    @abstractmethod
    def resource_key(self, options: dict[str, Any]) -> str:
        """返回用于并发互斥的物理资源键（同键请求强制串行）。"""

    @abstractmethod
    def query(self, options: dict[str, Any]) -> DriverResult:
        """查询当前通断状态。"""

    @abstractmethod
    def set_power(self, options: dict[str, Any], on: bool) -> DriverResult:
        """控制开关开启（on=True）或关闭（on=False）。"""

    @abstractmethod
    def toggle(self, options: dict[str, Any]) -> DriverResult:
        """翻转当前通断状态。"""

    def list_candidates(self) -> list[str]:
        """枚举当前系统可见的候选端点（纯枚举，严禁向端口发送探测指令）。"""
        return []

    def probe(self, options: dict[str, Any]) -> DriverResult:
        """对指定端点执行一次主动探测（默认复用 query）。"""
        return self.query(options)
