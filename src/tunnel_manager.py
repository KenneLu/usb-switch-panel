# -*- coding: utf-8 -*-
"""VM 虚拟机 SSH 反向隧道管理：薄适配 template.tunnel_kit.TunnelManager（默认远端 22380 /healthz）。"""
from __future__ import annotations

from typing import Any

from template.tunnel_kit import (
    CREATE_NO_WINDOW,
    PROBE_INTERVAL_CHOICES,
    TunnelManager as _BaseTunnelManager,
    build_ssh_command as _kit_build_ssh_command,
    matches_tunnel_cmdline_args as _kit_matches_tunnel_cmdline_args,
    probe_ssh_host_reachable,
    resolve_ssh_add_exe,
    resolve_ssh_exe,
    scan_local_keys,
    scan_ssh_agent_keys,
    scan_ssh_config_hosts as _kit_scan_ssh_config_hosts,
    stop_adopted_processes as _kit_stop_adopted_processes,
    target_connection,
    target_has_key,
    target_key as _kit_target_key,
    validate_target as _kit_validate_target,
    validate_targets as _kit_validate_targets,
)

from switch_manager import DEFAULT_MCP_PORT, DEFAULT_REMOTE_PORT


def target_key(target: dict[str, Any]) -> str:
    return _kit_target_key(target, default_remote_port=DEFAULT_REMOTE_PORT)


def validate_target(target: dict[str, Any], *, lang: str = "zh") -> dict[str, Any]:
    return _kit_validate_target(target, default_remote_port=DEFAULT_REMOTE_PORT, lang=lang)


def validate_targets(targets: list[dict[str, Any]], *, lang: str = "zh") -> list[dict[str, Any]]:
    return _kit_validate_targets(targets, default_remote_port=DEFAULT_REMOTE_PORT, lang=lang)


def scan_ssh_config_hosts(
    config_path: Any = None,
    *,
    include_git_hosts: bool = False,
    existing_targets: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    return _kit_scan_ssh_config_hosts(
        config_path,
        default_remote_port=DEFAULT_REMOTE_PORT,
        include_git_hosts=include_git_hosts,
        existing_targets=existing_targets,
    )


def build_ssh_command(
    target: dict[str, Any],
    local_port: int = DEFAULT_MCP_PORT,
    remote_command: str | None = None,
    *,
    ssh_exe: str | None = None,
) -> list[str]:
    return _kit_build_ssh_command(
        target,
        local_port,
        remote_command,
        ssh_exe=ssh_exe,
        default_remote_port=DEFAULT_REMOTE_PORT,
        remote_bind="127.0.0.1",
    )


def matches_tunnel_cmdline_args(
    cmdline: list[str] | tuple[str, ...] | str,
    target: dict[str, Any],
    local_port: int,
) -> bool:
    return _kit_matches_tunnel_cmdline_args(
        cmdline,
        target,
        local_port,
        default_remote_port=DEFAULT_REMOTE_PORT,
        remote_bind="127.0.0.1",
    )


def _stop_adopted_processes(
    target: dict[str, Any],
    local_port: int,
    *,
    process_iter_fn: Any = None,
    log: Any = lambda *a: None,
) -> int:
    return _kit_stop_adopted_processes(
        target,
        local_port,
        default_remote_port=DEFAULT_REMOTE_PORT,
        remote_bind="127.0.0.1",
        process_iter_fn=process_iter_fn,
        log=log,
    )


class TunnelManager(_BaseTunnelManager):
    """usb-switch-panel 专用隧道管理器薄封装：绑定默认本地/远端端口与 `/healthz` 探针。"""

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("default_local_port", DEFAULT_MCP_PORT)
        kwargs.setdefault("default_remote_port", DEFAULT_REMOTE_PORT)
        kwargs.setdefault("health_path", "/healthz")
        kwargs.setdefault("health_expected", '"ok":true')
        kwargs.setdefault("health_method", "GET")
        kwargs.setdefault("remote_bind", "127.0.0.1")
        super().__init__(**kwargs)


__all__ = [
    "CREATE_NO_WINDOW",
    "PROBE_INTERVAL_CHOICES",
    "TunnelManager",
    "build_ssh_command",
    "matches_tunnel_cmdline_args",
    "probe_ssh_host_reachable",
    "resolve_ssh_add_exe",
    "resolve_ssh_exe",
    "scan_local_keys",
    "scan_ssh_agent_keys",
    "scan_ssh_config_hosts",
    "target_connection",
    "target_has_key",
    "target_key",
    "validate_target",
    "validate_targets",
]
