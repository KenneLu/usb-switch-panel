# -*- coding: utf-8 -*-
"""内存态仿真开关驱动（用于离线单元测试、CI 与多驱动扩展性验证）。"""
from __future__ import annotations

import threading
import time
from typing import Any

from .base import DriverResult, SwitchDriver


class MockSwitchDriver(SwitchDriver):
    """纯内存仿真驱动，支持状态翻转、延迟与故障注入，不触碰任何物理硬件。"""

    driver_type = "mock"
    display_name_key = "driver_mock"
    is_test_driver = True

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._states: dict[str, str] = {}
        self._faults: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, str]] = []

    def reset(self) -> None:
        with self._lock:
            self._states.clear()
            self._faults.clear()
            self.calls.clear()

    def set_simulated_state(self, endpoint: str, state: str) -> None:
        with self._lock:
            self._states[endpoint] = state

    def inject_fault(self, endpoint: str, *, error_code: str, error: str, stuck_pid: int | None = None,
                     stuck_created_at: int | None = None, once: bool = True) -> None:
        with self._lock:
            self._faults[endpoint] = {
                "error_code": error_code,
                "error": error,
                "stuck_pid": stuck_pid,
                "stuck_created_at": stuck_created_at,
                "once": once,
            }

    def clear_fault(self, endpoint: str) -> None:
        with self._lock:
            self._faults.pop(endpoint, None)

    def endpoint_label(self, options: dict[str, Any]) -> str:
        return str((options or {}).get("endpoint") or (options or {}).get("port") or "MOCK-1")

    def resource_key(self, options: dict[str, Any]) -> str:
        return f"mock:{self.endpoint_label(options).upper()}"

    def _consume_fault(self, ep: str, raw_tx: str) -> DriverResult | None:
        fault = self._faults.get(ep)
        if not fault:
            return None
        if fault.get("once"):
            self._faults.pop(ep, None)
        return DriverResult(
            ok=False,
            state="error",
            raw_tx=raw_tx,
            raw_rx="",
            latency_ms=1,
            error=str(fault.get("error") or "simulated fault"),
            error_code=str(fault.get("error_code") or "MOCK_FAULT"),
            stuck_pid=fault.get("stuck_pid"),
            stuck_created_at=fault.get("stuck_created_at"),
        )

    def _delay(self, options: dict[str, Any]) -> None:
        delay_s = float((options or {}).get("delay_s", 0.0) or 0.0)
        if delay_s > 0:
            time.sleep(delay_s)

    def query(self, options: dict[str, Any]) -> DriverResult:
        ep = self.endpoint_label(options)
        self._delay(options)
        with self._lock:
            self.calls.append(("query", ep))
            fault = self._consume_fault(ep, "MOCK:QUERY")
            if fault is not None:
                return fault
            state = self._states.setdefault(ep, str((options or {}).get("initial_state") or "off"))
            return DriverResult(
                ok=True,
                state=state,
                raw_tx="MOCK:QUERY",
                raw_rx=f"MOCK:{state.upper()}",
                latency_ms=1,
            )

    def set_power(self, options: dict[str, Any], on: bool) -> DriverResult:
        ep = self.endpoint_label(options)
        self._delay(options)
        target = "on" if on else "off"
        with self._lock:
            self.calls.append((target, ep))
            fault = self._consume_fault(ep, f"MOCK:{target.upper()}")
            if fault is not None:
                return fault
            self._states[ep] = target
            return DriverResult(
                ok=True,
                state=target,
                raw_tx=f"MOCK:{target.upper()}",
                raw_rx=f"MOCK:{target.upper()}",
                latency_ms=1,
            )

    def toggle(self, options: dict[str, Any]) -> DriverResult:
        ep = self.endpoint_label(options)
        self._delay(options)
        with self._lock:
            self.calls.append(("toggle", ep))
            fault = self._consume_fault(ep, "MOCK:TOGGLE")
            if fault is not None:
                return fault
            cur = self._states.setdefault(ep, str((options or {}).get("initial_state") or "off"))
            nxt = "off" if cur == "on" else "on"
            self._states[ep] = nxt
            return DriverResult(
                ok=True,
                state=nxt,
                raw_tx="MOCK:TOGGLE",
                raw_rx=f"MOCK:{nxt.upper()}",
                latency_ms=1,
            )

    def list_candidates(self) -> list[str]:
        return ["MOCK-1", "MOCK-2"]
