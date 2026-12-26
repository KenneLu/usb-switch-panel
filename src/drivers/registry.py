# -*- coding: utf-8 -*-
"""驱动注册表：支持按 driver_type 扩展串口、Wi-Fi、蓝牙等各类开关后端。"""
from __future__ import annotations

from .base import SwitchDriver
from .mock_driver import MockSwitchDriver
from .serial_ch340 import SerialCh340Driver

_DRIVERS: dict[str, SwitchDriver] = {}


def register_driver(driver: SwitchDriver) -> None:
    if not driver.driver_type:
        raise ValueError("driver_type must be non-empty")
    _DRIVERS[driver.driver_type] = driver


def get_driver(driver_type: str) -> SwitchDriver:
    drv = _DRIVERS.get(driver_type)
    if drv is None:
        raise KeyError(f"unsupported switch driver: {driver_type!r}")
    return drv


def list_drivers(*, include_test: bool = False) -> list[SwitchDriver]:
    return [
        drv for drv in _DRIVERS.values()
        if include_test or not drv.is_test_driver
    ]


# 默认内建驱动注册
register_driver(SerialCh340Driver())
register_driver(MockSwitchDriver())
