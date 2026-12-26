# -*- coding: utf-8 -*-
"""生成干净出厂 config.json 模板（严禁携带开发机端口、个人 VM 目标或敏感凭据）。

用法：python scripts/make_release_config.py <output path>
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from typing import Any

SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from switch_manager import DEFAULT_CONFIG, DEFAULT_MCP_PORT, FORBIDDEN_CONFIG_KEYS  # noqa: E402


def build_template() -> dict[str, Any]:
    tpl = copy.deepcopy(DEFAULT_CONFIG)
    tpl["language"] = "auto"
    tpl["manual_lock"] = False
    tpl["start_tunnels_on_launch"] = False
    tpl["quit_stop_tunnels"] = False
    tpl["tunnel_probe_interval_sec"] = 60
    tpl["mcp"] = {
        "enabled": True,
        "host": "127.0.0.1",
        "port": DEFAULT_MCP_PORT,
        "auth_enabled": False,
    }
    tpl["targets"] = []
    for dev in tpl.get("devices") or []:
        opts = dev.get("options")
        if isinstance(opts, dict) and "port" in opts:
            opts["port"] = ""
    return tpl


def find_offending_values(tpl: dict[str, Any]) -> list[str]:
    issues: list[str] = []

    def _walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                cur = f"{path}.{k}" if path else str(k)
                if str(k).lower() in FORBIDDEN_CONFIG_KEYS:
                    issues.append(f"forbidden key present: {cur}")
                    continue
                _walk(v, cur)
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _walk(item, f"{path}[{idx}]")

    _walk(tpl, "")
    if tpl.get("targets"):
        issues.append("targets must be empty in release template")
    if (tpl.get("mcp") or {}).get("auth_enabled"):
        issues.append("mcp.auth_enabled must be False in release template")
    for idx, dev in enumerate(tpl.get("devices") or []):
        port = str((dev.get("options") or {}).get("port") or "").strip()
        if port:
            issues.append(f"devices[{idx}].options.port must be empty (got {port!r})")
    return issues


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: python scripts/make_release_config.py <output path>")
        return 2
    out = Path(argv[1])
    tpl = build_template()
    issues = find_offending_values(tpl)
    if issues:
        print("ERROR: release template validation failed:")
        for item in issues:
            print("  -", item)
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(tpl, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"release template written: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
