# -*- coding: utf-8 -*-
"""USB 开关控制中枢：多开关管理、双粒度并发锁、操作保护护栏、状态持久化与事件广播。"""
from __future__ import annotations

import copy
import threading
import time
from pathlib import Path
from typing import Any, Callable

from template import config_kit
from template.i18n import t

from drivers import DriverResult, SwitchDriver, get_driver
from drivers.serial_ch340 import DEFAULT_BAUD, DEFAULT_IO_TIMEOUT_S, DEFAULT_READ_WAIT_S, is_pid_alive

DEFAULT_MCP_PORT = 23380
DEFAULT_REMOTE_PORT = 22380
DEFAULT_STATUS_CACHE_TTL_S = 2.0


def _is_mcp_source(source: str) -> bool:
    """判断操作来源是否为 MCP 外部调用（仅 MCP 受间隔、次数上限与短时缓存约束，面板/托盘手动操作不受限）。"""
    src = (source or "").strip().lower()
    return src == "mcp" or src.startswith("mcp:")

DEFAULT_DEVICE_GUARD: dict[str, Any] = {
    "min_interval_s": 5.0,
    "off_to_on_min_s": 10.0,
    "window_s": 600.0,
    "max_ops_in_window": 20,
    "status_cache_ttl_s": DEFAULT_STATUS_CACHE_TTL_S,
}

DEFAULT_SERIAL_OPTIONS: dict[str, Any] = {
    "port": "",
    "baud": DEFAULT_BAUD,
    "read_wait_s": DEFAULT_READ_WAIT_S,
    "io_timeout_s": DEFAULT_IO_TIMEOUT_S,
}

DEFAULT_CONFIG: dict[str, Any] = {
    "schema_version": 2,
    "language": "auto",
    "active_device_id": "default",
    "start_tunnels_on_launch": False,
    "quit_stop_tunnels": False,
    "tunnel_probe_interval_sec": 60,
    "mcp": {
        "enabled": True,
        "host": "127.0.0.1",
        "port": DEFAULT_MCP_PORT,
        "auth_enabled": False,
    },
    "devices": [
        {
            "id": "default",
            "name": "",
            "driver": "serial_ch340_4b",
            "options": dict(DEFAULT_SERIAL_OPTIONS),
            "guard": dict(DEFAULT_DEVICE_GUARD),
        }
    ],
    "targets": [],
}

# 严禁落盘至 config.json 的敏感明文键名
FORBIDDEN_CONFIG_KEYS = (
    "token",
    "mcp_token",
    "auth_token",
    "api_key",
    "secret",
    "password",
)


_DEFAULT_PLACEHOLDER_NAMES = ("", "USB Switch", "USB 开关")


def _normalize_device(raw: dict[str, Any], index: int) -> dict[str, Any]:
    dev_id = str(raw.get("id") or f"dev-{index + 1}").strip() or f"dev-{index + 1}"
    raw_name = str(raw.get("name") or "").strip()
    if dev_id == "default" and raw_name in _DEFAULT_PLACEHOLDER_NAMES:
        name = ""
    else:
        name = raw_name or dev_id
    driver = str(raw.get("driver") or "serial_ch340_4b").strip() or "serial_ch340_4b"
    raw_opts = raw.get("options") if isinstance(raw.get("options"), dict) else {}
    opts = copy.deepcopy(raw_opts)
    if driver == "serial_ch340_4b":
        merged = dict(DEFAULT_SERIAL_OPTIONS)
        merged.update(opts)
        merged["port"] = str(merged.get("port") or "").strip()
        merged["baud"] = int(merged.get("baud", DEFAULT_BAUD))
        merged["read_wait_s"] = float(merged.get("read_wait_s", DEFAULT_READ_WAIT_S))
        merged["io_timeout_s"] = float(merged.get("io_timeout_s", DEFAULT_IO_TIMEOUT_S))
        opts = merged

    raw_guard = raw.get("guard") if isinstance(raw.get("guard"), dict) else {}
    guard = dict(DEFAULT_DEVICE_GUARD)
    guard.update(raw_guard)
    guard["min_interval_s"] = max(0.0, float(guard.get("min_interval_s", 5.0)))
    guard["off_to_on_min_s"] = max(0.0, float(guard.get("off_to_on_min_s", 10.0)))
    guard["window_s"] = max(1.0, float(guard.get("window_s", 600.0)))
    guard["max_ops_in_window"] = max(0, int(guard.get("max_ops_in_window", 20)))
    try:
        ttl_raw = float(guard.get("status_cache_ttl_s", DEFAULT_STATUS_CACHE_TTL_S))
    except (TypeError, ValueError):
        ttl_raw = DEFAULT_STATUS_CACHE_TTL_S
    guard["status_cache_ttl_s"] = max(0.0, min(60.0, ttl_raw))
    return {
        "id": dev_id,
        "name": name,
        "driver": driver,
        "options": opts,
        "guard": guard,
    }


def build_reset_device_params(dev: dict[str, Any]) -> dict[str, Any]:
    """重置单个开关的串口与安全保护参数为推荐默认值，保留 id/name/driver/port。"""
    src = copy.deepcopy(dev) if isinstance(dev, dict) else {}
    dev_id = str(src.get("id") or "default").strip() or "default"
    raw_name = str(src.get("name") or "").strip()
    if dev_id == "default" and raw_name in _DEFAULT_PLACEHOLDER_NAMES:
        name = ""
    else:
        name = raw_name or dev_id
    driver = str(src.get("driver") or "serial_ch340_4b").strip() or "serial_ch340_4b"
    old_opts = src.get("options") if isinstance(src.get("options"), dict) else {}
    if driver == "serial_ch340_4b":
        opts = dict(DEFAULT_SERIAL_OPTIONS)
        opts["port"] = str(old_opts.get("port") or "").strip()
    else:
        opts = copy.deepcopy(old_opts)
    return {
        "id": dev_id,
        "name": name,
        "driver": driver,
        "options": opts,
        "guard": dict(DEFAULT_DEVICE_GUARD),
    }


def build_reset_defaults_config(current_cfg: dict[str, Any], *, clear_tunnels: bool = False) -> dict[str, Any]:
    """生成全局一键恢复默认配置：重置所有开关参数/MCP/常规项，保留开关列表与串口、语言及可选隧道。"""
    cur, _ = normalize_config(current_cfg)
    reset_devices = [build_reset_device_params(d) for d in (cur.get("devices") or [])]
    if not reset_devices:
        reset_devices = copy.deepcopy(DEFAULT_CONFIG["devices"])
    active_id = str(cur.get("active_device_id") or reset_devices[0]["id"]).strip()
    if not any(d["id"] == active_id for d in reset_devices):
        active_id = reset_devices[0]["id"]
    return {
        "schema_version": 2,
        "language": cur.get("language", "auto"),
        "active_device_id": active_id,
        "start_tunnels_on_launch": False,
        "quit_stop_tunnels": False,
        "tunnel_probe_interval_sec": 60,
        "mcp": {
            "enabled": True,
            "host": "127.0.0.1",
            "port": DEFAULT_MCP_PORT,
            "auth_enabled": False,
        },
        "devices": reset_devices,
        "targets": [] if clear_tunnels else copy.deepcopy(cur.get("targets") or []),
    }


def _normalize_target(raw: dict[str, Any], index: int) -> dict[str, Any]:
    return {
        "name": str(raw.get("name") or f"VM-{index + 1}").strip() or f"VM-{index + 1}",
        "user": str(raw.get("user") or "").strip(),
        "host": str(raw.get("host") or "").strip(),
        "port": max(1, min(65535, int(raw.get("port", 22) or 22))),
        "key": str(raw.get("key") or "").strip(),
        "remote_port": max(1, min(65535, int(raw.get("remote_port", DEFAULT_REMOTE_PORT) or DEFAULT_REMOTE_PORT))),
        "enabled": bool(raw.get("enabled", True)),
    }


def normalize_config(raw: dict[str, Any] | None) -> tuple[dict[str, Any], bool]:
    """将磁盘配置规范化为最新版本结构；自动迁移旧版顶层 `port` 配置。

    返回 `(normalized_cfg, migrated)`。
    """
    src = copy.deepcopy(raw) if isinstance(raw, dict) else {}
    migrated = False

    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if "language" in src and str(src["language"]).strip():
        cfg["language"] = str(src["language"]).strip()
    if "start_tunnels_on_launch" in src:
        cfg["start_tunnels_on_launch"] = bool(src["start_tunnels_on_launch"])
    if "quit_stop_tunnels" in src:
        cfg["quit_stop_tunnels"] = bool(src["quit_stop_tunnels"])
    if "tunnel_probe_interval_sec" in src:
        try:
            cfg["tunnel_probe_interval_sec"] = max(10, int(src["tunnel_probe_interval_sec"]))
        except (TypeError, ValueError):
            pass

    raw_mcp = src.get("mcp") if isinstance(src.get("mcp"), dict) else {}
    mcp = dict(cfg["mcp"])
    if "enabled" in raw_mcp:
        mcp["enabled"] = bool(raw_mcp["enabled"])
    mcp["host"] = "127.0.0.1"
    if "port" in raw_mcp:
        try:
            port = int(raw_mcp["port"])
            if 1 <= port <= 65535:
                mcp["port"] = port
        except (TypeError, ValueError):
            pass
    if "auth_enabled" in raw_mcp:
        mcp["auth_enabled"] = bool(raw_mcp["auth_enabled"])
    cfg["mcp"] = mcp

    raw_devices = src.get("devices")
    if isinstance(raw_devices, list) and raw_devices:
        devices: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for idx, item in enumerate(raw_devices):
            if not isinstance(item, dict):
                continue
            raw_item_name = str(item.get("name") or "").strip()
            dev = _normalize_device(item, idx)
            if dev["id"] == "default" and raw_item_name != dev["name"]:
                migrated = True
            if dev["id"] in seen_ids:
                dev["id"] = f"{dev['id']}-{idx + 1}"
            seen_ids.add(dev["id"])
            devices.append(dev)
        if devices:
            cfg["devices"] = devices
    elif "port" in src:
        # 旧版 v0.1.0 仅含 {"port": "COMx"}，平滑迁移为默认多设备结构
        old_port = str(src.get("port") or "").strip()
        cfg["devices"][0]["options"]["port"] = old_port
        migrated = True

    active_id = str(src.get("active_device_id") or cfg["devices"][0]["id"]).strip()
    if not any(d["id"] == active_id for d in cfg["devices"]):
        active_id = cfg["devices"][0]["id"]
    cfg["active_device_id"] = active_id

    raw_targets = src.get("targets")
    if isinstance(raw_targets, list):
        cfg["targets"] = [
            _normalize_target(item, idx)
            for idx, item in enumerate(raw_targets)
            if isinstance(item, dict)
        ]

    # 剥离可能残留在旧文件里的敏感字段名
    for key in FORBIDDEN_CONFIG_KEYS:
        cfg.pop(key, None)
        cfg["mcp"].pop(key, None)

    return cfg, migrated


def load_app_config(config_path: Path | str, *, on_error: Callable[[Exception], Any] | None = None) -> dict[str, Any]:
    """读取并规范化应用配置；如触发旧版迁移则原子回写磁盘。"""
    raw = config_kit.load_json_config(
        config_path,
        defaults={},
        strip_keys=FORBIDDEN_CONFIG_KEYS,
        on_error=on_error,
    )
    cfg, migrated = normalize_config(raw)
    if migrated:
        try:
            save_app_config(config_path, cfg)
        except Exception:
            pass
    return cfg


def save_app_config(config_path: Path | str, cfg: dict[str, Any]) -> Path:
    """线程安全原子写盘应用配置，同时阻断敏感明文键落盘。"""
    return config_kit.save_json_config(
        config_path,
        cfg,
        merge_existing=False,
        preserve_keys=("language",),
        forbidden_keys=FORBIDDEN_CONFIG_KEYS,
    )


class SwitchManager:
    """USB 开关控制中枢：串行硬件访问、操作保护护栏、状态广播与持久化。"""

    def __init__(
        self,
        config: dict[str, Any],
        *,
        state_path: Path | str | None = None,
        config_path: Path | str | None = None,
        driver_resolver: Callable[[str], SwitchDriver] = get_driver,
        pid_alive_fn: Callable[[int, int | None], bool] = is_pid_alive,
        now_fn: Callable[[], float] = time.time,
        sleep_fn: Callable[[float], None] = time.sleep,
        log: Callable[..., None] = lambda *a: None,
    ) -> None:
        normalized, _ = normalize_config(config)
        self._config: dict[str, Any] = normalized
        self._config_path = Path(config_path) if config_path is not None else None
        self._state_path = Path(state_path) if state_path is not None else None
        self._driver_resolver = driver_resolver
        self._pid_alive_fn = pid_alive_fn
        self._now_fn = now_fn
        self._sleep_fn = sleep_fn
        self._log = log

        self._state_lock = threading.RLock()
        self._op_locks: dict[str, threading.Lock] = {}
        self._lock_owners: dict[str, str] = {}
        self._listeners: list[Callable[[dict[str, Any]], None]] = []
        self._stop_event = threading.Event()
        self._device_states: dict[str, dict[str, Any]] = {}

        self._load_persisted_state()
        self._ensure_device_states_locked()

    # ---------------- 生命周期与监听器 ----------------

    def request_stop(self) -> None:
        self._stop_event.set()

    def add_listener(self, cb: Callable[[dict[str, Any]], None]) -> None:
        with self._state_lock:
            if cb not in self._listeners:
                self._listeners.append(cb)

    def remove_listener(self, cb: Callable[[dict[str, Any]], None]) -> None:
        with self._state_lock:
            if cb in self._listeners:
                self._listeners.remove(cb)

    def _emit_change(self, device_id: str | None = None) -> None:
        snap = self.get_snapshot(device_id)
        with self._state_lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(snap)
            except Exception as exc:
                self._log("switch listener error:", exc)

    # ---------------- 持久化与内部状态 ----------------

    def _default_runtime_entry(self) -> dict[str, Any]:
        return {
            "status": "unknown",
            "busy": False,
            "busy_action": "",
            "busy_source": "",
            "busy_detail": "",
            "busy_eta_ts": 0.0,
            "last_cmd": "",
            "last_rx": "",
            "last_source": "",
            "last_ts": 0.0,
            "last_ok_ts": 0.0,
            "last_op_ts": 0.0,
            "last_off_ts": 0.0,
            "history_ts": [],
            "stuck_pid": None,
            "stuck_created_at": None,
            "stuck_port": "",
            "error_code": "",
            "error_message": "",
        }

    def _load_persisted_state(self) -> None:
        if self._state_path is None:
            return
        data = config_kit.load_json_config(self._state_path, defaults={})
        raw_devices = data.get("devices") if isinstance(data.get("devices"), dict) else {}
        with self._state_lock:
            for dev_id, entry in raw_devices.items():
                if not isinstance(entry, dict):
                    continue
                st = self._default_runtime_entry()
                st["last_op_ts"] = float(entry.get("last_op_ts") or 0.0)
                st["last_off_ts"] = float(entry.get("last_off_ts") or 0.0)
                st["history_ts"] = [float(x) for x in (entry.get("history_ts") or []) if isinstance(x, (int, float))]
                last_state = str(entry.get("last_state") or "unknown")
                st["status"] = last_state if last_state in ("on", "off", "unknown", "error") else "unknown"
                st["stuck_pid"] = int(entry["stuck_pid"]) if entry.get("stuck_pid") else None
                st["stuck_created_at"] = (
                    int(entry["stuck_created_at"]) if entry.get("stuck_created_at") is not None else None
                )
                st["stuck_port"] = str(entry.get("stuck_port") or "")
                self._device_states[str(dev_id)] = st

    def _persist_state(self) -> None:
        if self._state_path is None:
            return
        with self._state_lock:
            payload: dict[str, Any] = {"devices": {}}
            for dev_id, st in self._device_states.items():
                payload["devices"][dev_id] = {
                    "last_op_ts": st.get("last_op_ts", 0.0),
                    "last_off_ts": st.get("last_off_ts", 0.0),
                    "history_ts": list(st.get("history_ts") or []),
                    "last_state": st.get("status", "unknown"),
                    "stuck_pid": st.get("stuck_pid"),
                    "stuck_created_at": st.get("stuck_created_at"),
                    "stuck_port": st.get("stuck_port", ""),
                }
        try:
            config_kit.save_json_config(self._state_path, payload, merge_existing=False)
        except Exception as exc:
            self._log("switch_state persist failed:", exc)

    def _ensure_device_states_locked(self) -> None:
        for dev in self._config["devices"]:
            self._device_states.setdefault(dev["id"], self._default_runtime_entry())

    def _get_op_lock(self, resource_key: str) -> threading.Lock:
        with self._state_lock:
            lock = self._op_locks.get(resource_key)
            if lock is None:
                lock = threading.Lock()
                self._op_locks[resource_key] = lock
            return lock

    # ---------------- 配置读写与设备切换 ----------------

    def get_config(self) -> dict[str, Any]:
        with self._state_lock:
            return copy.deepcopy(self._config)

    def update_config(self, new_config: dict[str, Any], *, persist: bool = True) -> dict[str, Any]:
        normalized, _ = normalize_config(new_config)
        with self._state_lock:
            self._config = normalized
            self._ensure_device_states_locked()
        if persist and self._config_path is not None:
            save_app_config(self._config_path, normalized)
        self._emit_change()
        return copy.deepcopy(normalized)

    def set_active_device(self, device_id: str, *, persist: bool = True) -> bool:
        with self._state_lock:
            if not any(d["id"] == device_id for d in self._config["devices"]):
                return False
            self._config["active_device_id"] = device_id
            cfg_copy = copy.deepcopy(self._config)
        if persist and self._config_path is not None:
            save_app_config(self._config_path, cfg_copy)
        self._emit_change(device_id)
        return True

    def set_active_serial_port(self, port: str, *, persist: bool = True) -> dict[str, Any]:
        """面板快捷切换当前活动串口设备的端口。"""
        port_clean = str(port or "").strip()
        with self._state_lock:
            dev = self._find_device_locked(self._config["active_device_id"])
            if dev is not None and dev["driver"] == "serial_ch340_4b":
                dev["options"]["port"] = port_clean
            cfg_copy = copy.deepcopy(self._config)
        if persist and self._config_path is not None:
            save_app_config(self._config_path, cfg_copy)
        self._emit_change()
        return cfg_copy

    def has_active_stuck_pid(self) -> tuple[bool, dict[str, Any] | None]:
        """供在线更新前检查：是否存在仍在内核态滞留的串口工作子进程。"""
        with self._state_lock:
            items = [(dev_id, dict(st)) for dev_id, st in self._device_states.items()]
        for dev_id, st in items:
            pid = st.get("stuck_pid")
            if not pid:
                continue
            created_at = st.get("stuck_created_at")
            if self._pid_alive_fn(int(pid), created_at):
                return True, {"device_id": dev_id, "pid": int(pid), "port": st.get("stuck_port", "")}
            with self._state_lock:
                cur = self._device_states.get(dev_id)
                if cur and cur.get("stuck_pid") == pid:
                    cur["stuck_pid"] = None
                    cur["stuck_created_at"] = None
                    cur["stuck_port"] = ""
            self._persist_state()
        return False, None

    # ---------------- 轻锁只读快照 ----------------

    def _find_device_locked(self, device_id: str | None = None) -> dict[str, Any] | None:
        target_id = device_id or self._config.get("active_device_id")
        for dev in self._config["devices"]:
            if dev["id"] == target_id:
                return dev
        return self._config["devices"][0] if self._config["devices"] else None

    def any_busy(self) -> bool:
        """当前是否存在任意开关正在执行阻塞操作。"""
        with self._state_lock:
            return any(bool(st.get("busy")) for st in self._device_states.values())

    def _min_interval_remaining_locked(self, dev: dict[str, Any], st: dict[str, Any], now: float) -> float:
        guard = dev.get("guard") or DEFAULT_DEVICE_GUARD
        last_op = float(st.get("last_op_ts") or 0.0)
        if last_op > 0.0 and guard["min_interval_s"] > 0.0:
            return round(max(0.0, guard["min_interval_s"] - (now - last_op)), 2)
        return 0.0

    def _off_to_on_remaining_locked(self, dev: dict[str, Any], st: dict[str, Any], now: float) -> float:
        guard = dev.get("guard") or DEFAULT_DEVICE_GUARD
        last_off = float(st.get("last_off_ts") or 0.0)
        if last_off > 0.0 and guard["off_to_on_min_s"] > 0.0:
            return round(max(0.0, guard["off_to_on_min_s"] - (now - last_off)), 2)
        return 0.0

    def _cooldown_remaining_locked(self, dev: dict[str, Any], st: dict[str, Any], now: float) -> float:
        return round(
            max(
                self._min_interval_remaining_locked(dev, st, now),
                self._off_to_on_remaining_locked(dev, st, now),
            ),
            2,
        )

    @staticmethod
    def _next_slot_in_s(guard: dict[str, Any], history: list[float], needed_ops: int, now: float) -> float:
        max_ops = int(guard.get("max_ops_in_window", 0))
        window_s = float(guard.get("window_s", 600.0))
        if max_ops <= 0 or needed_ops <= 0 or len(history) + needed_ops <= max_ops:
            return 0.0
        excess = (len(history) + needed_ops) - max_ops
        ordered = sorted(history)
        if excess <= len(ordered):
            return round(max(0.0, (ordered[excess - 1] + window_s) - now), 2)
        return round(max(0.0, window_s), 2)

    def _busy_info_locked(self, resource_key: str, fallback_dev_id: str, now: float) -> dict[str, Any]:
        owner_id = self._lock_owners.get(resource_key) or fallback_dev_id
        st = self._device_states.get(owner_id) or self._device_states.get(fallback_dev_id) or {}
        eta_ts = float(st.get("busy_eta_ts") or 0.0)
        rem = round(max(0.0, eta_ts - now), 2) if eta_ts > 0.0 else 0.0
        return {
            "owner_device_id": owner_id,
            "busy_action": str(st.get("busy_action") or ""),
            "busy_source": str(st.get("busy_source") or ""),
            "busy_detail": str(st.get("busy_detail") or ""),
            "estimated_remaining_s": rem,
        }

    def _device_snapshot_locked(self, dev: dict[str, Any], now: float) -> dict[str, Any]:
        st = self._device_states.setdefault(dev["id"], self._default_runtime_entry())
        try:
            drv = self._driver_resolver(dev["driver"])
            endpoint = drv.endpoint_label(dev.get("options") or {})
        except Exception:
            endpoint = str((dev.get("options") or {}).get("port") or "--")
        guard = dev.get("guard") or DEFAULT_DEVICE_GUARD
        history = [ts for ts in (st.get("history_ts") or []) if (now - ts) < guard["window_s"]]
        eta_ts = float(st.get("busy_eta_ts") or 0.0)
        est_rem = round(max(0.0, eta_ts - now), 2) if st.get("busy") and eta_ts > 0.0 else 0.0
        return {
            "device_id": dev["id"],
            "name": dev["name"],
            "driver": dev["driver"],
            "endpoint": endpoint,
            "options": copy.deepcopy(dev.get("options") or {}),
            "guard": copy.deepcopy(guard),
            "status": "busy" if st.get("busy") else st.get("status", "unknown"),
            "raw_status": st.get("status", "unknown"),
            "busy": bool(st.get("busy")),
            "busy_action": str(st.get("busy_action") or ""),
            "busy_source": str(st.get("busy_source") or ""),
            "busy_detail": st.get("busy_detail", ""),
            "estimated_remaining_s": est_rem,
            "last_cmd": st.get("last_cmd", ""),
            "last_rx": st.get("last_rx", ""),
            "last_source": st.get("last_source", ""),
            "last_ts": st.get("last_ts", 0.0),
            "last_ok_ts": st.get("last_ok_ts", 0.0),
            "cooldown_remaining_s": self._cooldown_remaining_locked(dev, st, now),
            "ops_in_window": len(history),
            "max_ops_in_window": guard["max_ops_in_window"],
            "stuck_pid": st.get("stuck_pid"),
            "error_code": st.get("error_code", ""),
            "error_message": st.get("error_message", ""),
            "is_active": dev["id"] == self._config.get("active_device_id"),
        }

    def get_snapshot(self, device_id: str | None = None) -> dict[str, Any]:
        """毫秒级只读快照（只取轻锁 `_state_lock`，绝不被长操作阻塞）。"""
        now = self._now_fn()
        with self._state_lock:
            dev = self._find_device_locked(device_id)
            if dev is None:
                return {"device_id": "", "status": "unknown"}
            return self._device_snapshot_locked(dev, now)

    def list_devices(self) -> dict[str, Any]:
        """返回全部开关列表与当前状态快照。"""
        now = self._now_fn()
        with self._state_lock:
            devices = [self._device_snapshot_locked(dev, now) for dev in self._config["devices"]]
            return {
                "ok": True,
                "active_device_id": self._config.get("active_device_id", ""),
                "devices": devices,
            }

    def get_policy_info(self, device_id: str | None = None) -> dict[str, Any]:
        """只读返回各开关的静态配置、护栏规则与实时配额/冷却状态（不含任何敏感字段）。"""
        now = self._now_fn()
        req_id = (device_id or "").strip()
        with self._state_lock:
            target_devs = list(self._config["devices"])
            if req_id:
                matched = [d for d in target_devs if d["id"] == req_id]
                if not matched:
                    return {
                        "ok": False,
                        "error_code": "DEVICE_NOT_FOUND",
                        "error": f"未找到开关 ID: {req_id}",
                        "devices": [d["id"] for d in target_devs],
                    }
                target_devs = matched

            active_id = str(self._config.get("active_device_id") or "")
            items: list[dict[str, Any]] = []
            for dev in target_devs:
                st = self._device_states.setdefault(dev["id"], self._default_runtime_entry())
                guard = dev.get("guard") or DEFAULT_DEVICE_GUARD
                history = [ts for ts in (st.get("history_ts") or []) if (now - ts) < guard["window_s"]]
                max_ops = int(guard.get("max_ops_in_window", 0))
                used = len(history)
                remaining = max(0, max_ops - used) if max_ops > 0 else -1
                next_slot_1 = self._next_slot_in_s(guard, history, 1, now)
                eta_ts = float(st.get("busy_eta_ts") or 0.0)
                est_rem = round(max(0.0, eta_ts - now), 2) if st.get("busy") and eta_ts > 0.0 else 0.0
                last_ok = float(st.get("last_ok_ts") or 0.0)
                cache_age = round(max(0.0, now - last_ok), 2) if last_ok > 0.0 else None
                stuck_pid = st.get("stuck_pid")
                is_stuck = bool(stuck_pid) and bool(self._pid_alive_fn(int(stuck_pid), st.get("stuck_created_at")))
                min_rem = self._min_interval_remaining_locked(dev, st, now)
                off_rem = self._off_to_on_remaining_locked(dev, st, now)
                cd_rem = round(max(min_rem, off_rem), 2)
                can_cycle = (not bool(st.get("busy"))) and (not is_stuck) and (max_ops == 0 or remaining >= 2)
                try:
                    drv = self._driver_resolver(dev["driver"])
                    endpoint = drv.endpoint_label(dev.get("options") or {})
                except Exception:
                    endpoint = str((dev.get("options") or {}).get("port") or "--")

                items.append(
                    {
                        "device_id": dev["id"],
                        "name": dev["name"],
                        "driver": dev["driver"],
                        "endpoint": endpoint,
                        "is_active": dev["id"] == active_id,
                        "options": copy.deepcopy(dev.get("options") or {}),
                        "guard": copy.deepcopy(guard),
                        "live": {
                            "status": "busy" if st.get("busy") else st.get("status", "unknown"),
                            "raw_status": st.get("status", "unknown"),
                            "busy": bool(st.get("busy")),
                            "busy_action": str(st.get("busy_action") or ""),
                            "busy_detail": str(st.get("busy_detail") or ""),
                            "estimated_remaining_s": est_rem,
                            "stuck": is_stuck,
                            "stuck_pid": int(stuck_pid) if is_stuck and stuck_pid else None,
                            "cache_age_s": cache_age,
                            "ops_used_in_window": used,
                            "ops_remaining_in_window": remaining,
                            "next_slot_in_s": next_slot_1,
                            "can_cycle_now": can_cycle,
                            "cooldown_remaining_s": cd_rem,
                            "min_interval_remaining_s": min_rem,
                            "off_to_on_remaining_s": off_rem,
                        },
                    }
                )
            return {
                "ok": True,
                "active_device_id": active_id,
                "devices": items,
            }

    # ---------------- 设备路由与主动探测 ----------------

    def resolve_device(
        self,
        *,
        device_id: str | None = None,
        port: str | None = None,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """解析目标设备；失败时返回 `(None, error_payload)`。"""
        req_id = (device_id or "").strip()
        req_port = (port or "").strip()
        with self._state_lock:
            if req_id:
                for dev in self._config["devices"]:
                    if dev["id"] == req_id:
                        if req_port:
                            dev_port = str((dev.get("options") or {}).get("port") or "").strip()
                            if dev_port and dev_port.upper() != req_port.upper():
                                return None, {
                                    "ok": False,
                                    "error_code": "PORT_MISMATCH",
                                    "error": f"设备 {req_id} 绑定端口为 {dev_port}，与请求端口 {req_port} 不一致",
                                    "configured_ports": self._configured_ports_locked(),
                                }
                        return copy.deepcopy(dev), None
                return None, {
                    "ok": False,
                    "error_code": "DEVICE_NOT_FOUND",
                    "error": f"未找到设备 ID: {req_id}",
                    "devices": [d["id"] for d in self._config["devices"]],
                }

            if req_port:
                for dev in self._config["devices"]:
                    dev_port = str((dev.get("options") or {}).get("port") or "").strip()
                    if dev_port and dev_port.upper() == req_port.upper():
                        return copy.deepcopy(dev), None
                active = self._find_device_locked()
                active_port = str(((active or {}).get("options") or {}).get("port") or "").strip()
                return None, {
                    "ok": False,
                    "error_code": "PORT_MISMATCH",
                    "error": (
                        f"请求的端口 {req_port} 不在已配置设备中"
                        f"（当前活动设备端口: {active_port or '<未配置>'}；已配置端口: {self._configured_ports_locked()}）"
                    ),
                    "requested_port": req_port,
                    "configured_ports": self._configured_ports_locked(),
                }

            active = self._find_device_locked()
            if active is None:
                return None, {
                    "ok": False,
                    "error_code": "DEVICE_NOT_FOUND",
                    "error": "尚未配置任何开关设备",
                }
            return copy.deepcopy(active), None

    def _configured_ports_locked(self) -> list[str]:
        ports = []
        for dev in self._config["devices"]:
            p = str((dev.get("options") or {}).get("port") or "").strip()
            if p:
                ports.append(p)
        return ports

    def list_serial_candidates(self, driver_type: str = "serial_ch340_4b") -> list[str]:
        try:
            return self._driver_resolver(driver_type).list_candidates()
        except Exception:
            return []

    def probe_serial_ports(self, *, source: str = "gui") -> dict[str, Any]:
        """用户手动触发主动探测：依次非阻塞抢锁向候选 CH340 端口发查询帧，找到首个有效开关并绑定。"""
        drv = self._driver_resolver("serial_ch340_4b")
        ports = drv.list_candidates()
        if not ports:
            with self._state_lock:
                dev = self._find_device_locked()
                if dev is not None:
                    st = self._device_states[dev["id"]]
                    st["status"] = "error"
                    st["error_code"] = "NO_CANDIDATE_PORT"
                    st["error_message"] = "未发现 CH340 串口设备，请检查 USB 连接"
            self._emit_change()
            return {"ok": False, "error_code": "NO_CANDIDATE_PORT", "error": "未发现 CH340 串口设备", "ports": []}

        with self._state_lock:
            active_dev = self._find_device_locked()
            active_id = active_dev["id"] if active_dev is not None else ""
            if active_id:
                st = self._device_states.setdefault(active_id, self._default_runtime_entry())
                st["busy"] = True
                st["busy_action"] = "probe"
                st["busy_source"] = source
                st["busy_detail"] = "probe…"
                st["busy_eta_ts"] = self._now_fn() + min(3.0 * len(ports), 10.0)
        self._emit_change(active_id or None)

        busy_ports: list[str] = []
        found: list[tuple[str, DriverResult]] = []
        try:
            for port in ports:
                opts = dict(DEFAULT_SERIAL_OPTIONS)
                opts["port"] = port
                opts["io_timeout_s"] = 3.0
                rkey = drv.resource_key(opts)
                lock = self._get_op_lock(rkey)
                if not lock.acquire(blocking=False):
                    busy_ports.append(port)
                    continue
                try:
                    with self._state_lock:
                        if active_id:
                            self._lock_owners[rkey] = active_id
                    res = drv.probe(opts)
                finally:
                    with self._state_lock:
                        if self._lock_owners.get(rkey) == active_id:
                            self._lock_owners.pop(rkey, None)
                    lock.release()
                if res.ok and res.state in ("on", "off"):
                    found.append((port, res))
                    break
                if res.error_code == "PORT_BUSY":
                    busy_ports.append(port)
        finally:
            with self._state_lock:
                if active_id and active_id in self._device_states:
                    st = self._device_states[active_id]
                    st["busy"] = False
                    st["busy_action"] = ""
                    st["busy_source"] = ""
                    st["busy_detail"] = ""
                    st["busy_eta_ts"] = 0.0

        if found:
            port, res = found[0]
            now = self._now_fn()
            self.set_active_serial_port(port, persist=True)
            with self._state_lock:
                dev = self._find_device_locked()
                if dev is not None:
                    st = self._device_states[dev["id"]]
                    st["status"] = res.state
                    st["last_cmd"] = res.raw_tx
                    st["last_rx"] = res.raw_rx
                    st["last_source"] = source
                    st["last_ts"] = now
                    st["last_ok_ts"] = now
                    st["error_code"] = ""
                    st["error_message"] = ""
            self._persist_state()
            self._emit_change()
            return {"ok": True, "port": port, "state": res.state, "raw_tx": res.raw_tx, "raw_rx": res.raw_rx}

        if busy_ports:
            msg = f"端口 {', '.join(busy_ports)} 正在被占用，请稍后重试"
            code = "PORT_BUSY"
        else:
            msg = f"探测完成（{', '.join(ports)}），未检测到开关应答"
            code = "NO_RESPONSE"
        with self._state_lock:
            dev = self._find_device_locked()
            if dev is not None:
                st = self._device_states[dev["id"]]
                st["status"] = "error"
                st["error_code"] = code
                st["error_message"] = msg
        self._emit_change()
        return {"ok": False, "error_code": code, "error": msg, "ports": ports, "busy_ports": busy_ports}

    # ---------------- 核心执行链路 ----------------

    def _sleep_interruptible(
        self,
        seconds: float,
        dev_id: str,
        reason: str,
        *,
        action: str = "",
        source: str = "",
        eta_override: float = 0.0,
    ) -> bool:
        """分段等待并实时刷新界面倒计时与预计结束时间；若收到进程停止信号则返回 False。"""
        remaining = max(0.0, float(seconds))
        if remaining <= 0.0:
            return True
        deadline = self._now_fn() + remaining
        eta_val = eta_override if eta_override > deadline else deadline
        while True:
            if self._stop_event.is_set():
                return False
            now = self._now_fn()
            left = deadline - now
            if left <= 0.0:
                return True
            with self._state_lock:
                st = self._device_states.get(dev_id)
                if st is not None:
                    st["busy"] = True
                    if action:
                        st["busy_action"] = action
                    if source:
                        st["busy_source"] = source
                    st["busy_eta_ts"] = eta_val
                    st["busy_detail"] = f"{reason} ({left:.1f}s)"
            self._emit_change(dev_id)
            step = min(0.5, left)
            self._sleep_fn(step)
            # 若测试注入了无真实时间推进的假 sleep，避免死循环
            if self._now_fn() <= now and step > 0:
                break
        return not self._stop_event.is_set()

    def _check_stuck_pid_locked(self, dev_id: str, port_label: str, force: bool) -> dict[str, Any] | None:
        st = self._device_states[dev_id]
        stuck_pid = st.get("stuck_pid")
        if not stuck_pid:
            return None
        created_at = st.get("stuck_created_at")
        stuck_port = str(st.get("stuck_port") or "")
        if stuck_port and port_label and stuck_port.upper() != port_label.upper():
            return None
        if self._pid_alive_fn(int(stuck_pid), created_at):
            if not force:
                return {
                    "ok": False,
                    "device_id": dev_id,
                    "error_code": "IO_STUCK",
                    "stuck_pid": int(stuck_pid),
                    "error": (
                        f"前一次串口子进程 PID={stuck_pid} 仍在 {stuck_port or port_label} 内核态未退出，"
                        "已拒绝叠加操作；请检查虚拟机 USB 弹窗或拔插适配器 3 秒恢复"
                    ),
                }
            return None
        # 旧进程已退出或 PID 已被系统复用：自动清理
        st["stuck_pid"] = None
        st["stuck_created_at"] = None
        st["stuck_port"] = ""
        return None

    def _compute_need_wait(self, dev: dict[str, Any], st: dict[str, Any], action: str, now: float) -> float:
        guard = dev.get("guard") or DEFAULT_DEVICE_GUARD
        need = 0.0
        last_op = float(st.get("last_op_ts") or 0.0)
        if last_op > 0.0 and guard["min_interval_s"] > 0.0:
            need = max(need, guard["min_interval_s"] - (now - last_op))
        if action == "on":
            last_off = float(st.get("last_off_ts") or 0.0)
            if last_off > 0.0 and guard["off_to_on_min_s"] > 0.0:
                need = max(need, guard["off_to_on_min_s"] - (now - last_off))
        return max(0.0, need)

    def _record_driver_result(
        self,
        dev: dict[str, Any],
        action: str,
        res: DriverResult,
        *,
        source: str,
        is_mutating: bool,
        keep_busy: bool = False,
    ) -> None:
        now = self._now_fn()
        guard = dev.get("guard") or DEFAULT_DEVICE_GUARD
        endpoint = str((dev.get("options") or {}).get("port") or "")
        with self._state_lock:
            st = self._device_states[dev["id"]]
            if not keep_busy:
                st["busy"] = False
                st["busy_action"] = ""
                st["busy_source"] = ""
                st["busy_detail"] = ""
                st["busy_eta_ts"] = 0.0
            st["last_cmd"] = res.raw_tx
            st["last_rx"] = res.raw_rx
            st["last_source"] = source
            st["last_ts"] = now
            if res.ok:
                st["status"] = res.state
                st["error_code"] = ""
                st["error_message"] = ""
                st["stuck_pid"] = None
                st["stuck_created_at"] = None
                st["stuck_port"] = ""
                if res.state in ("on", "off"):
                    st["last_ok_ts"] = now
                if is_mutating and _is_mcp_source(source):
                    hist = [ts for ts in (st.get("history_ts") or []) if (now - ts) < guard["window_s"]]
                    hist.append(now)
                    st["history_ts"] = hist
                    st["last_op_ts"] = now
                    if res.state == "off":
                        st["last_off_ts"] = now
            else:
                st["status"] = res.state if res.state in ("unknown", "error") else "error"
                st["error_code"] = res.error_code or "DRIVER_ERROR"
                st["error_message"] = res.error
                if res.stuck_pid:
                    st["stuck_pid"] = int(res.stuck_pid)
                    st["stuck_created_at"] = res.stuck_created_at
                    st["stuck_port"] = endpoint
        self._persist_state()
        self._emit_change(dev["id"])

    def execute(
        self,
        action: str,
        *,
        device_id: str | None = None,
        port: str | None = None,
        refresh: bool = True,
        auto_wait: bool = True,
        force: bool = False,
        bypass_cache: bool = False,
        wait_s: float = 12.0,
        source: str = "gui",
    ) -> dict[str, Any]:
        """统一执行开关动作：status / on / off / toggle / cycle。"""
        act = (action or "").strip().lower()
        if act not in ("status", "on", "off", "toggle", "cycle"):
            return {"ok": False, "error_code": "INVALID_ACTION", "error": f"不支持的动作: {action!r}"}

        dev, err = self.resolve_device(device_id=device_id, port=port)
        if err is not None or dev is None:
            return err or {"ok": False, "error_code": "DEVICE_NOT_FOUND", "error": "开关未找到"}

        dev_id = dev["id"]
        is_mutating = act in ("on", "off", "toggle", "cycle")
        is_mcp = _is_mcp_source(source)
        guard = dev.get("guard") or DEFAULT_DEVICE_GUARD
        ttl_s = max(0.0, float(guard.get("status_cache_ttl_s", DEFAULT_STATUS_CACHE_TTL_S)))

        # 0a. 快速只读缓存返回（status & refresh=False）
        if act == "status" and not refresh:
            snap = self.get_snapshot(dev_id)
            now = self._now_fn()
            last_ok = float(snap.get("last_ok_ts") or 0.0)
            age_s = round(max(0.0, now - last_ok), 2) if last_ok > 0.0 else None
            return {
                "ok": True,
                "action": "status",
                "cached": True,
                "cache_reason": "refresh_false",
                "cache_age_s": age_s,
                "cache_ttl_s": round(ttl_s, 2),
                "busy": bool(snap.get("busy")),
                "device_id": dev_id,
                "endpoint": snap["endpoint"],
                "state": snap["raw_status"],
                "raw_tx": snap["last_cmd"],
                "raw_rx": snap["last_rx"],
                "cooldown_remaining_s": snap["cooldown_remaining_s"],
                "source": source,
                "handle_released": True,
            }

        try:
            drv = self._driver_resolver(dev["driver"])
        except KeyError as exc:
            return {"ok": False, "device_id": dev_id, "error_code": "UNSUPPORTED_DRIVER", "error": str(exc)}

        opts = dev.get("options") or {}
        resource_key = drv.resource_key(opts)
        op_lock = self._get_op_lock(resource_key)
        endpoint = drv.endpoint_label(opts)

        # 0b. MCP 只读刷新短时 TTL 缓存合并（面板/托盘/启动及 force=True 穿透直刷；绝不缓存 unknown/error）
        if act == "status" and not bypass_cache and not force and is_mcp and ttl_s > 0.0:
            now_check = self._now_fn()
            with self._state_lock:
                st = self._device_states.setdefault(dev_id, self._default_runtime_entry())
                last_ok = float(st.get("last_ok_ts") or 0.0)
                age = now_check - last_ok
                if (
                    not st.get("busy")
                    and st.get("status") in ("on", "off")
                    and not st.get("error_code")
                    and last_ok > 0.0
                    and 0.0 <= age < ttl_s
                ):
                    return {
                        "ok": True,
                        "action": "status",
                        "cached": True,
                        "cache_reason": "ttl",
                        "cache_age_s": round(age, 2),
                        "cache_ttl_s": round(ttl_s, 2),
                        "busy": bool(st.get("busy")),
                        "device_id": dev_id,
                        "endpoint": endpoint,
                        "state": st["status"],
                        "raw_tx": st.get("last_cmd", ""),
                        "raw_rx": st.get("last_rx", ""),
                        "cooldown_remaining_s": self._cooldown_remaining_locked(dev, st, now_check),
                        "source": source,
                        "handle_released": True,
                    }

        # 1. 非阻塞抢占单物理资源操作锁（写操作遇忙直拒 BUSY 且 force=True 永不绕过；读操作默认返回安全缓存快照）
        if not op_lock.acquire(blocking=False):
            now_busy = self._now_fn()
            with self._state_lock:
                binfo = self._busy_info_locked(resource_key, dev_id, now_busy)
                snap = self._device_snapshot_locked(dev, now_busy)
            if act == "status" and not force:
                last_ok = float(snap.get("last_ok_ts") or 0.0)
                age_s = round(max(0.0, now_busy - last_ok), 2) if last_ok > 0.0 else None
                return {
                    "ok": True,
                    "action": "status",
                    "cached": True,
                    "cache_reason": "busy",
                    "cache_age_s": age_s,
                    "cache_ttl_s": round(ttl_s, 2),
                    "busy": True,
                    "busy_action": binfo["busy_action"],
                    "busy_source": binfo["busy_source"],
                    "busy_detail": binfo["busy_detail"],
                    "estimated_remaining_s": binfo["estimated_remaining_s"],
                    "device_id": dev_id,
                    "endpoint": endpoint,
                    "state": snap["raw_status"],
                    "raw_tx": snap["last_cmd"],
                    "raw_rx": snap["last_rx"],
                    "cooldown_remaining_s": snap["cooldown_remaining_s"],
                    "source": source,
                    "handle_released": True,
                }
            rem = binfo["estimated_remaining_s"]
            retry_after = rem if rem > 0.0 else 1.0
            detail_part = f"：{binfo['busy_detail']}" if binfo["busy_detail"] else ""
            return {
                "ok": False,
                "action": act,
                "device_id": dev_id,
                "endpoint": endpoint,
                "error_code": "BUSY",
                "busy": True,
                "busy_action": binfo["busy_action"],
                "busy_source": binfo["busy_source"],
                "busy_detail": binfo["busy_detail"],
                "estimated_remaining_s": rem,
                "retry_after_s": retry_after,
                "error": (
                    f"开关当前正忙（{binfo['busy_action'] or 'busy'}{detail_part}），"
                    f"预计还需 {rem:.1f}s，请等待完成后重试"
                ),
            }

        with self._state_lock:
            self._lock_owners[resource_key] = dev_id

        try:
            now = self._now_fn()
            with self._state_lock:
                st = self._device_states.setdefault(dev_id, self._default_runtime_entry())
                stuck_err = self._check_stuck_pid_locked(dev_id, str(opts.get("port") or ""), force)
            if stuck_err is not None:
                return stuck_err

            # 2. MCP 限频检查（仅约束 MCP 调用；cycle 提前预检 2 次配额，避免关闭后配额不足无法重开）
            needed_ops = 2 if act == "cycle" else (1 if is_mutating else 0)
            if needed_ops > 0 and is_mcp and not force:
                with self._state_lock:
                    st = self._device_states[dev_id]
                    history = [ts for ts in (st.get("history_ts") or []) if (now - ts) < guard["window_s"]]
                    st["history_ts"] = history
                if guard["max_ops_in_window"] > 0 and len(history) + needed_ops > guard["max_ops_in_window"]:
                    next_slot = self._next_slot_in_s(guard, history, needed_ops, now)
                    return {
                        "ok": False,
                        "action": act,
                        "device_id": dev_id,
                        "error_code": "RATE_LIMITED",
                        "ops_in_window": len(history),
                        "required_ops": needed_ops,
                        "max_ops_in_window": guard["max_ops_in_window"],
                        "window_s": guard["window_s"],
                        "next_slot_in_s": next_slot,
                        "retry_after_s": next_slot,
                        "error": (
                            f"触发 MCP 防高频保护：最近 {int(guard['window_s'])}s 内已执行 {len(history)} 次 MCP 开关操作，"
                            f"本次动作需 {needed_ops} 次配额（上限 {guard['max_ops_in_window']} 次），"
                            f"预计 {next_slot:.1f}s 后释放配额"
                        ),
                    }

            # 3. MCP 冷却检查与等待（面板与托盘手动操作不受限，立即执行）
            waited_s = 0.0
            if is_mutating and is_mcp and not force:
                check_action = "off" if act == "cycle" else act
                with self._state_lock:
                    need_wait = self._compute_need_wait(dev, self._device_states[dev_id], check_action, now)
                if need_wait > 0.0:
                    if not auto_wait:
                        wait_round = round(need_wait, 2)
                        return {
                            "ok": False,
                            "action": act,
                            "device_id": dev_id,
                            "error_code": "COOLDOWN_ACTIVE",
                            "wait_s": wait_round,
                            "retry_after_s": wait_round,
                            "error": f"MCP 操作冷却不足，还需等待 {need_wait:.1f}s",
                        }
                    extra_cycle = max(float(wait_s), float(guard["off_to_on_min_s"])) if act == "cycle" else 0.0
                    eta_val = now + need_wait + extra_cycle
                    if not self._sleep_interruptible(
                        need_wait, dev_id, t("busy_cooldown"), action=act, source=source, eta_override=eta_val
                    ):
                        return {"ok": False, "action": act, "device_id": dev_id, "error_code": "INTERRUPTED", "error": "应用正在退出"}
                    waited_s = round(need_wait, 2)

            # 4. 执行驱动动作
            if act == "cycle":
                return self._execute_cycle_locked(
                    dev, drv, opts, guard, wait_s=wait_s, force=force, waited_before=waited_s, source=source
                )

            with self._state_lock:
                st = self._device_states[dev_id]
                st["busy"] = True
                st["busy_action"] = act
                st["busy_source"] = source
                st["busy_detail"] = f"{act}…"
                st["busy_eta_ts"] = self._now_fn() + min(float(opts.get("io_timeout_s", DEFAULT_IO_TIMEOUT_S)), 5.0)
            self._emit_change(dev_id)

            if act == "status":
                res = drv.query(opts)
            elif act == "on":
                res = drv.set_power(opts, True)
            elif act == "off":
                res = drv.set_power(opts, False)
            else:
                res = drv.toggle(opts)

            self._record_driver_result(dev, act, res, source=source, is_mutating=is_mutating)
            if not res.ok:
                payload = {
                    "ok": False,
                    "action": act,
                    "device_id": dev_id,
                    "endpoint": endpoint,
                    "state": res.state,
                    "raw_tx": res.raw_tx,
                    "raw_rx": res.raw_rx,
                    "latency_ms": res.latency_ms,
                    "error_code": res.error_code or "DRIVER_ERROR",
                    "error": res.error,
                }
                if res.stuck_pid:
                    payload["stuck_pid"] = res.stuck_pid
                return payload

            out = {
                "ok": True,
                "action": act,
                "device_id": dev_id,
                "endpoint": endpoint,
                "state": res.state,
                "raw_tx": res.raw_tx,
                "raw_rx": res.raw_rx,
                "latency_ms": res.latency_ms,
                "waited_s": waited_s,
                "source": source,
                "handle_released": True,
            }
            if act == "status":
                out["cached"] = False
                out["cache_reason"] = ""
                out["cache_age_s"] = 0.0
                out["cache_ttl_s"] = round(ttl_s, 2)
                out["busy"] = False
            return out
        finally:
            cleared = False
            with self._state_lock:
                if self._lock_owners.get(resource_key) == dev_id:
                    self._lock_owners.pop(resource_key, None)
                st = self._device_states.get(dev_id)
                if st is not None and (st.get("busy") or st.get("busy_action") or st.get("busy_eta_ts")):
                    st["busy"] = False
                    st["busy_action"] = ""
                    st["busy_source"] = ""
                    st["busy_detail"] = ""
                    st["busy_eta_ts"] = 0.0
                    cleared = True
            op_lock.release()
            if cleared:
                self._emit_change(dev_id)

    def _execute_cycle_locked(
        self,
        dev: dict[str, Any],
        drv: SwitchDriver,
        opts: dict[str, Any],
        guard: dict[str, Any],
        *,
        wait_s: float,
        force: bool,
        waited_before: float,
        source: str,
    ) -> dict[str, Any]:
        dev_id = dev["id"]
        endpoint = drv.endpoint_label(opts)
        is_mcp = _is_mcp_source(source)
        effective_wait = float(wait_s) if (force or not is_mcp) else max(float(wait_s), float(guard["off_to_on_min_s"]))
        cycle_eta = self._now_fn() + effective_wait + 0.5

        with self._state_lock:
            st = self._device_states[dev_id]
            st["busy"] = True
            st["busy_action"] = "cycle"
            st["busy_source"] = source
            st["busy_detail"] = t("busy_closing")
            st["busy_eta_ts"] = cycle_eta
        self._emit_change(dev_id)

        res_off = drv.set_power(opts, False)
        self._record_driver_result(dev, "off", res_off, source=source, is_mutating=True, keep_busy=res_off.ok)
        if not res_off.ok:
            payload = {
                "ok": False,
                "action": "cycle",
                "phase": "off",
                "device_id": dev_id,
                "endpoint": endpoint,
                "error_code": res_off.error_code or "DRIVER_ERROR",
                "error": res_off.error,
            }
            if res_off.stuck_pid:
                payload["stuck_pid"] = res_off.stuck_pid
            return payload

        if effective_wait > 0.0:
            if not self._sleep_interruptible(
                effective_wait, dev_id, t("busy_waiting"), action="cycle", source=source
            ):
                return {"ok": False, "action": "cycle", "phase": "wait", "device_id": dev_id, "error_code": "INTERRUPTED", "error": "应用正在退出"}

        with self._state_lock:
            st = self._device_states[dev_id]
            st["busy"] = True
            st["busy_action"] = "cycle"
            st["busy_source"] = source
            st["busy_detail"] = t("busy_opening")
            st["busy_eta_ts"] = self._now_fn() + 1.0
        self._emit_change(dev_id)

        res_on = drv.set_power(opts, True)
        self._record_driver_result(dev, "on", res_on, source=source, is_mutating=True, keep_busy=False)
        if not res_on.ok:
            payload = {
                "ok": False,
                "action": "cycle",
                "phase": "on",
                "device_id": dev_id,
                "endpoint": endpoint,
                "off": {"ok": True, "state": res_off.state, "raw_tx": res_off.raw_tx, "raw_rx": res_off.raw_rx},
                "error_code": res_on.error_code or "DRIVER_ERROR",
                "error": res_on.error,
            }
            if res_on.stuck_pid:
                payload["stuck_pid"] = res_on.stuck_pid
            return payload

        return {
            "ok": True,
            "action": "cycle",
            "device_id": dev_id,
            "endpoint": endpoint,
            "state": res_on.state,
            "wait_s": effective_wait,
            "waited_s": waited_before,
            "source": source,
            "off": {
                "ok": True,
                "state": res_off.state,
                "raw_tx": res_off.raw_tx,
                "raw_rx": res_off.raw_rx,
                "latency_ms": res_off.latency_ms,
            },
            "on": {
                "ok": True,
                "state": res_on.state,
                "raw_tx": res_on.raw_tx,
                "raw_rx": res_on.raw_rx,
                "latency_ms": res_on.latency_ms,
            },
            "handle_released": True,
        }
