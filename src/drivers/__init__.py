# -*- coding: utf-8 -*-
"""可扩展开关驱动层。"""
from .base import DriverResult, SwitchDriver
from .registry import get_driver, list_drivers, register_driver

__all__ = [
    "DriverResult",
    "SwitchDriver",
    "get_driver",
    "list_drivers",
    "register_driver",
]
