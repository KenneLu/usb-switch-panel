#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""USB 开关面板主入口：托盘控制面板 + Streamable HTTP MCP + VM 反向隧道。"""
from __future__ import annotations

import sys

# 独立串口 I/O 子进程必须在任何 GUI / PIL / pystray / template.* 导入之前拦截：
# 杜绝顶层导入开销、stdout 杂音污染与 temp_kit atexit 副作用，兼顾 PyInstaller 冻结态自调用。
if "--_serial-io-worker" in sys.argv:
    from drivers.serial_ch340 import run_io_worker_argv

    raise SystemExit(run_io_worker_argv(sys.argv[1:]))

import contextlib
import ctypes
import hashlib
import json
import os
import queue
import tempfile
import threading
import time
import traceback
import urllib.request
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable

from template import config_kit, log_kit, temp_kit, tunnel_ui, update_ui
from template.appconfig import APP_ID, APP_NAME, EXE_NAME, VERSION
from template.autostart import autostart
from template.i18n import i18n
from template.i18n import t
from template.icons import icons as icon_builder
from template.paths import (
    APP_DIR,
    CONFIG_PATH,
    LOG_DIR,
    RUN_DIR,
    UPDATE_DIR,
    USER_DATA_DIR,
    hold_exe_delete_guard,
    seed_config,
)
from template.tray_icons import tray_icons
from template.tray_kit import (
    MenuSignature,
    acquire_single_instance,
    clear_stale_show_request,
    confirm_quit_dialog,
    consume_show_request,
    make_quit_request_path,
    make_show_request_path,
    menu_is_open,
    mutex_name_is_valid,
    request_show_existing,
    single_instance_free,
)
from template.update_helper import update_helper

from drivers import get_driver, list_drivers
from mcp_http_server import McpHttpServer, TokenStore
from switch_manager import (
    DEFAULT_CONFIG,
    DEFAULT_MCP_PORT,
    FORBIDDEN_CONFIG_KEYS,
    SwitchManager,
    load_app_config,
    normalize_config,
    save_app_config,
)
from tunnel_manager import PROBE_INTERVAL_CHOICES, TunnelManager

DIAG_LOG_DIR = RUN_DIR / "log"
QUIT_REQUEST_PATH = make_quit_request_path(USER_DATA_DIR)
SHOW_REQUEST_PATH = make_show_request_path(USER_DATA_DIR)
STATE_PATH = USER_DATA_DIR / "switch_state.json"
TOKEN_PATH = USER_DATA_DIR / "mcp.token"
RUNTIME_PATH = USER_DATA_DIR / "runtime.json"
BACKUP_DIR = USER_DATA_DIR / "_backup"

def derive_single_instance_name(
    data_dir_override: str | None = None,
    user_data_dir: Path | None = None,
) -> str:
    """派生单实例互斥体名：正式态恒为 Local\\<APP_ID>-single-instance；设置 DATA_DIR 隔离态按路径摘要独立隔离。"""
    override = (
        os.environ.get("USB_SWITCH_PANEL_DATA_DIR", "")
        if data_dir_override is None
        else data_dir_override
    ).strip()
    if not override:
        return f"Local\\{APP_ID}-single-instance"
    target = Path(user_data_dir) if user_data_dir is not None else USER_DATA_DIR
    norm = str(target.resolve()).lower()
    digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:8]
    return f"Local\\{APP_ID}-iso-{digest}"


SINGLE_INSTANCE_NAME = derive_single_instance_name()
SHUTDOWN_FORCE_TIMEOUT = 8.0

_ICON_HANDLE_CACHE: dict[str, int] = {}
_LOG_FN: Callable[..., None] = print
_OPEN_LOG_DIR_FN: Callable[[], None] = lambda: None


def utf8_diag_streams() -> None:
    """在控制台或管道输出诊断信息时统一使用 UTF-8，无控制台冻结态自动跳过。"""
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def enable_dpi_awareness() -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def get_system_dpi_scale() -> float:
    if os.name != "nt":
        return 1.0
    try:
        dpi = ctypes.windll.user32.GetDpiForSystem()
        if dpi and dpi > 0:
            return max(1.0, min(2.5, float(dpi) / 96.0))
    except Exception:
        pass
    return 1.0


def set_app_user_model_id() -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:
        pass


def resolve_docs_dir() -> Path:
    candidates = [
        APP_DIR / "docs",
        RUN_DIR / "docs",
    ]
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        candidates.append(Path(meipass) / "docs")
    for cand in candidates:
        if cand.is_dir():
            return cand
    return APP_DIR / "docs"


def resolve_ico_path(taskbar: bool = True) -> Path | None:
    name = f"{APP_ID}-taskbar.ico" if taskbar else f"{APP_ID}.ico"
    bases = [APP_DIR, RUN_DIR]
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        bases.insert(0, Path(meipass))
    for base in bases:
        cand = base / name
        if cand.is_file():
            return cand
    return None


def resolve_dialog_icon() -> str | None:
    ico = resolve_ico_path(taskbar=True)
    if ico is not None:
        return str(ico)
    bases = [APP_DIR]
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        bases.insert(0, Path(meipass))
    for base in bases:
        cand = base / "resources" / "icons" / "default" / "48.png"
        if cand.is_file():
            return str(cand)
    return None


def apply_window_icon(win: Any) -> None:
    """设置窗口与任务栏图标：修正 WM_SETICON（ICON_SMALL=0 / ICON_BIG=1）与 64 位 ctypes 类型，句柄复用防泄漏。"""
    ico = resolve_ico_path(taskbar=True)
    if ico is None:
        return
    try:
        win.iconbitmap(default=str(ico))
    except Exception:
        pass
    if os.name != "nt":
        return
    try:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        u32.LoadImageW.restype = wintypes.HANDLE
        u32.GetParent.argtypes = [wintypes.HWND]
        u32.GetParent.restype = wintypes.HWND
        u32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u32.SendMessageW.restype = ctypes.c_ssize_t

        image_icon = 1
        lr_loadfromfile = 0x0010
        wm_seticon = 0x0080
        icon_small = 0  # 16x16 标题栏小图标
        icon_big = 1    # 32x32 / 48x48 任务栏大图标

        small_key = f"small:{ico}"
        big_key = f"big:{ico}"
        if small_key not in _ICON_HANDLE_CACHE:
            h_small = u32.LoadImageW(None, str(ico), image_icon, 16, 16, lr_loadfromfile)
            if h_small:
                _ICON_HANDLE_CACHE[small_key] = int(h_small)
        if big_key not in _ICON_HANDLE_CACHE:
            h_big = u32.LoadImageW(None, str(ico), image_icon, 48, 48, lr_loadfromfile)
            if h_big:
                _ICON_HANDLE_CACHE[big_key] = int(h_big)

        h_small = _ICON_HANDLE_CACHE.get(small_key)
        h_big = _ICON_HANDLE_CACHE.get(big_key)
        raw_hwnd = int(win.winfo_id())
        handles = [raw_hwnd]
        parent_hwnd = u32.GetParent(raw_hwnd)
        if parent_hwnd:
            handles.append(int(parent_hwnd))
        for hwnd in handles:
            if h_small:
                u32.SendMessageW(hwnd, wm_seticon, icon_small, h_small)
            if h_big:
                u32.SendMessageW(hwnd, wm_seticon, icon_big, h_big)
    except Exception:
        pass


def apply_dark_titlebar(win: Any) -> None:
    if os.name != "nt":
        return
    try:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.GetParent.argtypes = [wintypes.HWND]
        u32.GetParent.restype = wintypes.HWND
        hwnd = u32.GetParent(int(win.winfo_id())) or int(win.winfo_id())
        dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
        for attr in (20, 19):
            val = ctypes.c_int(1)
            dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val), ctypes.sizeof(val))
        corner = ctypes.c_int(2)
        dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner), ctypes.sizeof(corner))
    except Exception:
        pass


def apply_noactivate_exstyle(win: Any) -> bool:
    """为下拉弹窗施加 WS_EX_NOACTIVATE，避免点击弹出或选口时抢夺主面板焦点导致闪烁。"""
    if os.name != "nt":
        return False
    try:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        u32.GetAncestor.restype = wintypes.HWND
        raw_hwnd = int(win.winfo_id())
        # GA_ROOT=2 仅沿父窗口链查找，不会跨 owner 链误改主面板样式
        hwnd = u32.GetAncestor(raw_hwnd, 2) or raw_hwnd

        gwl_exstyle = -20
        ws_ex_noactivate = 0x08000000
        if hasattr(u32, "GetWindowLongPtrW") and hasattr(u32, "SetWindowLongPtrW"):
            u32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
            u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
            u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
            cur = int(u32.GetWindowLongPtrW(hwnd, gwl_exstyle))
            u32.SetWindowLongPtrW(hwnd, gwl_exstyle, cur | ws_ex_noactivate)
        else:
            u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
            u32.GetWindowLongW.restype = ctypes.c_long
            u32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
            u32.SetWindowLongW.restype = ctypes.c_long
            cur = int(u32.GetWindowLongW(hwnd, gwl_exstyle))
            u32.SetWindowLongW(hwnd, gwl_exstyle, cur | ws_ex_noactivate)

        u32.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        u32.SetWindowPos.restype = wintypes.BOOL
        swp_flags = 0x0002 | 0x0001 | 0x0004 | 0x0010 | 0x0020
        u32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, swp_flags)
        return True
    except Exception:
        return False


def _query_windows_notification_state() -> int:
    """只读查询 Windows 通知状态（5 = QUNS_ACCEPTS_NOTIFICATIONS）；非 Windows 或异常默认返回 5。"""
    if os.name != "nt":
        return 5
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.SHQueryUserNotificationState.argtypes = [ctypes.POINTER(ctypes.c_int)]
        shell32.SHQueryUserNotificationState.restype = ctypes.c_long
        state = ctypes.c_int(5)
        hr = int(shell32.SHQueryUserNotificationState(ctypes.byref(state)))
        return int(state.value) if hr == 0 else 5
    except Exception:
        return 5


def tray_state_key(status: str, has_tunnel: bool) -> str:
    base = status if status in ("on", "off", "unknown", "error", "busy") else "unknown"
    return f"{base}_tunnel" if has_tunnel else base


# ---------------- 无头诊断与控制入口 ----------------


def cmd_make_icon(argv: list[str]) -> int:
    out_dir = APP_DIR
    if "--out-dir" in argv:
        idx = argv.index("--out-dir")
        if idx + 1 < len(argv):
            out_dir = Path(argv[idx + 1]).resolve()
            out_dir.mkdir(parents=True, exist_ok=True)
    try:
        tray_ico, taskbar_ico = icon_builder.make_icons(str(out_dir))
        states = icon_builder.make_state_icons(str(out_dir))
        print(
            f"icons written: tray={tray_ico}; taskbar={taskbar_ico}; "
            f"states={{{', '.join(f'{k}:{len(v)}' for k, v in states.items())}}}"
        )
        return 0
    except Exception as exc:
        print(f"icon generation failed: {type(exc).__name__}: {exc}")
        return 1


def cmd_quit() -> int:
    running = not single_instance_free(SINGLE_INSTANCE_NAME)
    try:
        QUIT_REQUEST_PATH.parent.mkdir(parents=True, exist_ok=True)
        QUIT_REQUEST_PATH.write_text(time.strftime("%Y-%m-%dT%H:%M:%S\n"), encoding="utf-8")
    except OSError as exc:
        print(f"cannot write quit request: {exc}")
        return 1
    if running:
        print(f"{APP_ID} is running; asked it to quit")
    else:
        try:
            QUIT_REQUEST_PATH.unlink()
        except OSError:
            pass
        print(f"no running {APP_ID} instance found")
    return 0


def _write_diag_log(filename: str, text: str) -> None:
    try:
        DIAG_LOG_DIR.mkdir(parents=True, exist_ok=True)
        (DIAG_LOG_DIR / filename).write_text(text, encoding="utf-8")
    except OSError:
        pass


def cmd_smoke() -> int:
    """无硬件、零副作用构建冒烟自检（严禁打开任何真实物理串口）。"""
    checks: list[tuple[str, bool]] = []

    def check(name: str, ok: Any) -> None:
        checks.append((name, bool(ok)))

    try:
        check("version non-empty", bool(VERSION))
        check("mutex name valid", mutex_name_is_valid(APP_ID, mutex_name=SINGLE_INSTANCE_NAME))
        check("drivers registered", "serial_ch340_4b" in {d.driver_type for d in list_drivers(include_test=True)}
              and "mock" in {d.driver_type for d in list_drivers(include_test=True)})
        check("i18n min keys", all(k in i18n.TABLES.get("zh", {}) and k in i18n.TABLES.get("en", {})
                                   for k in i18n.KEY_MIN_SET))
        docs = resolve_docs_dir()
        check("docs zh help", (docs / "zh" / "help.md").is_file())
        check("docs en help", (docs / "en" / "help.md").is_file())
        check("docs zh setup", (docs / "zh" / "setup.md").is_file())
        check("docs en setup", (docs / "en" / "setup.md").is_file())

        # 配置迁移校验
        migrated_cfg, migrated = normalize_config({"port": "MOCK_MIGRATED"})
        check("legacy config migrate", migrated and migrated_cfg["devices"][0]["options"]["port"] == "MOCK_MIGRATED")

        # 离线仿真驱动 + 控制中枢 + MCP HTTP 回环测试（随机临时端口 port=0，绝不碰物理串口）
        scratch = temp_kit.scratch_dir("smoke")
        try:
            mock_cfg = {
                "active_device_id": "smoke-dev",
                "devices": [
                    {
                        "id": "smoke-dev",
                        "name": "Smoke Switch",
                        "driver": "mock",
                        "options": {"endpoint": "SMOKE-1", "initial_state": "off"},
                        "guard": {"min_interval_s": 0.0, "off_to_on_min_s": 0.0, "window_s": 600.0, "max_ops_in_window": 10},
                    }
                ],
            }
            mgr = SwitchManager(mock_cfg, state_path=scratch / "state.json")
            res_on = mgr.execute("on", source="gui")
            check("mock switch on", res_on.get("ok") and res_on.get("state") == "on")

            srv = McpHttpServer(mgr, port=0, runtime_path=scratch / "runtime.json", docs_dir=docs)
            ok_start, _ = srv.start()
            check("mcp http start", ok_start)
            try:
                snap = srv.status_snapshot()
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(snap["health_url"], timeout=3.0) as resp:
                    hdata = json.loads(resp.read().decode("utf-8"))
                check("mcp healthz ok", hdata.get("ok") is True and hdata.get("state") == "on")

                req = urllib.request.Request(
                    snap["mcp_url"],
                    data=json.dumps({
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "smoke", "version": "1.0"}},
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with opener.open(req, timeout=3.0) as resp:
                    init_data = json.loads(resp.read().decode("utf-8"))
                check("mcp initialize ok", init_data.get("result", {}).get("protocolVersion") == "2025-03-26")
            finally:
                srv.stop()
            check("runtime.json cleaned on stop", not (scratch / "runtime.json").exists())
        finally:
            temp_kit.rmtree_cleanup(scratch)

        tray_icons.init()
        frame = tray_icons.get("on")
        check("tray_icons frame loaded", frame is not None and frame.size[0] > 0)

        failed = [name for name, ok in checks if not ok]
        detail = "PASS" if not failed else "FAIL missing=" + ",".join(failed)
    except Exception as exc:
        detail = f"FAIL {type(exc).__name__}: {exc}"

    line = f"{APP_ID} smoke v{VERSION}: {detail}\n"
    _write_diag_log("smoke.log", line)
    print(line, end="")
    return 0 if detail == "PASS" else 1


def cmd_ui_check() -> int:
    """无阻塞构建快捷控制面板、四分页设置窗口与双标签帮助窗口并核验全部核心控件。"""
    import tkinter as tk
    from PIL import ImageTk
    import panel_render
    from settings_ui import HelpWindow, SettingsWindow

    errors: list[str] = []
    scratch = temp_kit.scratch_dir("uicheck")
    root = None
    try:
        i18n.init("zh")
        mgr = SwitchManager(DEFAULT_CONFIG, state_path=scratch / "state.json")
        token_store = TokenStore(scratch / "mcp.token")
        srv = McpHttpServer(mgr, port=0, token_store=token_store, docs_dir=resolve_docs_dir())
        tunnels = TunnelManager(local_port_getter=lambda: DEFAULT_MCP_PORT)

        root = tk.Tk()
        root.withdraw()

        # 1. 验证控制面板渲染与多 DPI 缩放
        for sc in (1.0, 1.5):
            img = panel_render.render_panel(
                status="on",
                port="MOCK",
                last_cmd="A0 01 03 A4",
                last_rx="A0 01 01 A2",
                last_source="mcp:ui-check",
                mcp_info={"running": True, "port": DEFAULT_MCP_PORT},
                tunnel_info={"online": 1, "total": 1},
                scale=sc,
            )
            ph = ImageTk.PhotoImage(img, master=root)
            if ph.width() <= 0 or ph.height() <= 0:
                errors.append(f"panel image empty at scale={sc}")

        # 2. 验证四分页设置窗口完整构建与逐页切换
        sw = SettingsWindow(
            root,
            manager=mgr,
            mcp_server=srv,
            tunnel_manager=tunnels,
            token_store=token_store,
            autostart_api=autostart,
            docs_dir=resolve_docs_dir(),
            on_config_saved=lambda _c: None,
            on_language_changed=lambda _l: None,
            on_check_update=lambda: None,
            on_download_update=lambda: None,
            on_open_logs=lambda: None,
        )
        root.update_idletasks()
        errors.extend(sw.verify_widgets())
        sw.close()

        # 3. 验证双标签帮助窗口构建与 Markdown 渲染
        hw = HelpWindow(root, docs_dir=resolve_docs_dir(), mcp_port=DEFAULT_MCP_PORT, initial_tab=0)
        root.update_idletasks()
        errors.extend(hw.verify_widgets())
        hw.close()

        root.destroy()
        root = None
    except Exception as exc:
        errors.append(f"{type(exc).__name__}: {exc}")
    finally:
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass
        temp_kit.rmtree_cleanup(scratch)

    detail = "PASS" if not errors else "FAIL " + "; ".join(errors[:5])
    line = f"{APP_ID} ui-check v{VERSION}: {detail}\n"
    _write_diag_log("ui-check.log", line)
    print(line, end="")
    return 0 if not errors else 1


def cmd_release_check() -> int:
    """打包产物发布前自检：冻结态、出厂干净配置、全套状态帧、真实 SwitchPanelApp 菜单构建、双语接入文档。"""
    import pystray

    checks: list[tuple[str, bool]] = []
    scratch = temp_kit.scratch_dir("release-check")

    def check(name: str, ok: Any) -> None:
        checks.append((name, bool(ok)))

    try:
        check("frozen", bool(getattr(sys, "frozen", False)))
        check("app_dir == exe dir", Path(sys.executable).resolve().parent == APP_DIR.resolve())
        check("config exists", CONFIG_PATH.is_file())
        cfg = load_app_config(CONFIG_PATH)
        ports = [str((d.get("options") or {}).get("port") or "").strip() for d in cfg.get("devices") or []]
        check("no local serial port", all(p == "" for p in ports))
        check("no personal targets", not (cfg.get("targets") or []))
        check("no auth_enabled in factory", not bool((cfg.get("mcp") or {}).get("auth_enabled", False)))
        check("icon asset", resolve_ico_path(taskbar=True) is not None)

        tray_icons.init()
        for key in ("default", "on", "off", "unknown", "error", "busy", "on_tunnel"):
            im = tray_icons.get(key)
            check(f"state frame {key}", im is not None and im.size[0] > 0)

        # 真实实例化 SwitchPanelApp 并调用真实 build_menu()（覆盖空隧道 + 含隧道两种构型）
        log_lines: list[str] = []
        test_cfg_path = scratch / "config.json"
        save_app_config(test_cfg_path, cfg)
        app = SwitchPanelApp(
            log=lambda *parts: log_lines.append(" ".join(str(p) for p in parts)),
            open_log_dir=lambda: None,
            start_minimized=True,
            config_path=test_cfg_path,
            state_path=scratch / "switch_state.json",
            token_path=scratch / "mcp.token",
            runtime_path=scratch / "runtime.json",
        )
        menu_empty = app.build_menu()
        icon_empty = pystray.Icon(APP_ID, tray_icons.get("on"), t("app_title"), menu_empty)
        check("real menu empty-tunnels", icon_empty is not None)

        sample_targets = [
            {"name": "VM-Check", "user": "dev", "host": "vm.local", "port": 22, "key": "", "remote_port": 22380, "enabled": True}
        ]
        app.cfg["targets"] = sample_targets
        app.tunnel_manager.sync_targets(sample_targets)
        menu_with_tun = app.build_menu()
        icon_with_tun = pystray.Icon(APP_ID, tray_icons.get("on_tunnel"), t("app_title"), menu_with_tun)
        check("real menu with-tunnels", icon_with_tun is not None)

        bad_logs = [ln for ln in log_lines if any(tok in ln.lower() for tok in ("error", "attributeerror", "valueerror", "traceback"))]
        check("zero startup/menu errors", not bad_logs)

        docs = resolve_docs_dir()
        check("docs zh help bundled", (docs / "zh" / "help.md").is_file() and (docs / "zh" / "help.md").stat().st_size > 200)
        check("docs en help bundled", (docs / "en" / "help.md").is_file() and (docs / "en" / "help.md").stat().st_size > 200)
        check("docs zh setup bundled", (docs / "zh" / "setup.md").is_file() and (docs / "zh" / "setup.md").stat().st_size > 400)
        check("docs en setup bundled", (docs / "en" / "setup.md").is_file() and (docs / "en" / "setup.md").stat().st_size > 400)
        check("mutex name valid", mutex_name_is_valid(APP_ID, mutex_name=SINGLE_INSTANCE_NAME))

        failed = [name for name, ok in checks if not ok]
        detail = "PASS" if not failed else "FAIL missing=" + ",".join(failed)
    except Exception as exc:
        detail = f"FAIL {type(exc).__name__}: {exc}"
    finally:
        temp_kit.rmtree_cleanup(scratch)

    line = f"{APP_ID} release v{VERSION}: {detail}\n"
    _write_diag_log("release.log", line)
    print(line, end="")
    return 0 if detail == "PASS" else 1


# ---------------- 托盘常驻应用 ----------------


class SwitchPanelApp:
    """主应用协调器：主线程跑 pystray，唯一专用 UI 线程持隐藏 Tk 根。"""

    def __init__(
        self,
        *,
        log: Callable[..., None],
        open_log_dir: Callable[[], None],
        start_minimized: bool = False,
        config_path: Path | None = None,
        state_path: Path | None = None,
        token_path: Path | None = None,
        runtime_path: Path | None = None,
    ) -> None:
        self.log = log
        self.open_log_dir = open_log_dir
        self.start_minimized = start_minimized
        self.docs_dir = resolve_docs_dir()
        self.config_path = Path(config_path) if config_path is not None else CONFIG_PATH
        self.state_path = Path(state_path) if state_path is not None else STATE_PATH
        self.token_path = Path(token_path) if token_path is not None else TOKEN_PATH
        self.runtime_path = Path(runtime_path) if runtime_path is not None else RUNTIME_PATH

        # 全部生命周期、托盘与 UI 状态字段必须在创建子管理器并注册回调之前就位
        self.stop_event = threading.Event()
        self.shutdown_lock = threading.Lock()
        self.shutdown_started = threading.Event()
        self.tray_loop_ended = threading.Event()
        self.update_lock = threading.Lock()
        self.update_launched = False

        self.tray_icon: Any = None
        self.menu_sig = MenuSignature(
            rebuild=self._rebuild_tray_menu,
            menu_is_open=menu_is_open,
            log=self.log,
        )

        # 唯一专用 Tk UI 线程状态
        self._ui_q: queue.Queue[Callable[[], None]] = queue.Queue()
        self._ui_ready = threading.Event()
        self._ui_destroyed = threading.Event()
        self._ui_thread: threading.Thread | None = None
        self._ui_root: Any = None
        self._panel_win: Any = None
        self._panel_canvas: Any = None
        self._panel_img_item: Any = None
        self._panel_photo: Any = None
        self._panel_hover: str | None = None
        self._panel_scale: float = get_system_dpi_scale()
        self._panel_notice: str = ""
        self._panel_notice_level: str = "info"
        self._panel_notice_until: float = 0.0
        self._panel_notice_seq: int = 0
        self._port_menu_win: Any = None
        self._port_menu_anchor: tuple[int, int] | None = None
        self._settings_win: Any = None
        self._help_win: Any = None

        self.cfg = load_app_config(self.config_path, on_error=lambda e: self.log("config load error:", e))
        i18n.init(str(self.cfg.get("language") or "auto"))

        self.token_store = TokenStore(self.token_path)
        self.manager = SwitchManager(
            self.cfg,
            state_path=self.state_path,
            config_path=self.config_path,
            log=self.log,
        )
        mcp_cfg = self.cfg.get("mcp") or {}
        self.mcp_server = McpHttpServer(
            self.manager,
            port=int(mcp_cfg.get("port", DEFAULT_MCP_PORT)),
            auth_enabled=bool(mcp_cfg.get("auth_enabled", False)),
            token_store=self.token_store,
            runtime_path=self.runtime_path,
            docs_dir=self.docs_dir,
            tunnel_summary_getter=lambda: self.tunnel_manager.summary() if getattr(self, "tunnel_manager", None) is not None else {},
            on_status_change=lambda _s: self._on_backend_changed(),
            log=self.log,
        )
        self.tunnel_manager = TunnelManager(
            local_port_getter=lambda: int(self.mcp_server.status_snapshot().get("port", DEFAULT_MCP_PORT)),
            on_change=lambda _s: self._on_backend_changed(),
            on_transition=self._on_tunnel_transition,
            lang=i18n.current_lang(),
            log=self.log,
        )
        self.tunnel_manager.sync_targets(self.cfg.get("targets") or [])
        self.manager.add_listener(lambda _snap: self._on_backend_changed())

    # ---------------- UI 线程封送 ----------------

    def _start_ui_thread(self) -> None:
        if self._ui_thread is not None and self._ui_thread.is_alive():
            return
        self._ui_ready.clear()
        self._ui_thread = threading.Thread(target=self._ui_thread_main, name="tk-ui-host", daemon=True)
        self._ui_thread.start()
        self._ui_ready.wait(timeout=10.0)

    def _ui_thread_main(self) -> None:
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        self._ui_root = root
        self._ui_ready.set()

        def _pump() -> None:
            while True:
                try:
                    fn = self._ui_q.get_nowait()
                except queue.Empty:
                    break
                try:
                    fn()
                except Exception as exc:
                    self.log("ui task error:", exc)
            try:
                if root.winfo_exists():
                    root.after(40, _pump)
            except Exception:
                pass

        root.after(40, _pump)
        try:
            root.mainloop()
        except Exception as exc:
            self.log("tk mainloop ended:", exc)
        finally:
            self._ui_root = None

    def ui_post(self, fn: Callable[[], None]) -> None:
        if self._ui_root is None:
            self._start_ui_thread()
        self._ui_q.put(fn)

    def ui_call(self, fn: Callable[[], Any]) -> Any:
        """在唯一 Tk 线程同步执行（不设固定业务超时，供模态更新与退出对话框使用）。"""
        if self._ui_root is None:
            self._start_ui_thread()
        if threading.current_thread() is self._ui_thread:
            return fn()
        done = threading.Event()
        box: dict[str, Any] = {}

        def _run() -> None:
            try:
                box["value"] = fn()
            except Exception as exc:
                box["error"] = exc
            finally:
                done.set()

        self._ui_q.put(_run)
        done.wait()
        if "error" in box:
            raise box["error"]
        return box.get("value")

    # ---------------- 托盘与状态同步 ----------------

    def _current_tray_state_key(self) -> str:
        snap = self.manager.get_snapshot()
        return tray_state_key(str(snap.get("status", "unknown")), self.tunnel_manager.any_online())

    def _sync_tray_icon(self) -> None:
        if self.tray_icon is None:
            return
        try:
            tray_icons.set_state(self._current_tray_state_key())
        except Exception as exc:
            self.log("tray icon sync failed:", exc)

    def _menu_signature(self) -> tuple[Any, ...]:
        snap = self.manager.get_snapshot()
        return (
            i18n.current_lang(),
            bool(snap.get("busy")),
            str(snap.get("status")),
            tunnel_ui.menu_signature_part(
                self.tunnel_manager,
                auto_connect=bool(self.cfg.get("start_tunnels_on_launch", False)),
                probe_interval=int(self.cfg.get("tunnel_probe_interval_sec", 60)),
            ),
            bool(autostart.is_autostart_enabled()),
            update_helper.update_ready(),
        )

    def _refresh_tray_menu(self, force: bool = False) -> None:
        if self.tray_icon is None:
            return
        if force:
            self.menu_sig._last = None
        self.menu_sig.update(self._menu_signature())

    def _rebuild_tray_menu(self) -> None:
        if self.tray_icon is None:
            return
        self.tray_icon.menu = self.build_menu()
        try:
            self.tray_icon.update_menu()
        except Exception:
            pass

    def _on_tunnel_transition(self, target: dict[str, Any], connected: bool, detail: str) -> None:
        name = str(target.get("name") or target.get("host") or "VM")
        host = str(target.get("host") or "")
        self.log(
            f"tunnel transition: name={name} host={host} state={'connected' if connected else 'disconnected'}"
            + (f" detail={detail}" if detail else "")
        )
        if not self.shutdown_started.is_set() and not self.stop_event.is_set():
            msg_key = "msg_tunnel_connected" if connected else "msg_tunnel_disconnected"
            self.notify(t(msg_key, name=name))

    def _refresh_settings_tunnel_status(self) -> None:
        sw = self._settings_win
        if sw is not None:
            try:
                if sw.win.winfo_exists():
                    sw.refresh_tunnel_status()
            except Exception:
                pass

    def _on_backend_changed(self) -> None:
        self._sync_tray_icon()
        self._refresh_tray_menu()
        if self._panel_win is not None:
            self.ui_post(self._render_panel_only)
        if self._settings_win is not None:
            self.ui_post(self._refresh_settings_tunnel_status)

    def _is_settings_open(self) -> bool:
        sw = self._settings_win
        if sw is None:
            return False
        try:
            return bool(sw.win.winfo_exists())
        except Exception:
            return False

    def _echo_settings_status(self, message: str) -> None:
        sw = self._settings_win
        if sw is not None:
            try:
                sw.set_status(message)
            except Exception:
                pass

    def _show_update_info_fallback(self, message: str, *, title: str | None = None, kind: str = "info") -> None:
        # 严格在唯一 Tk UI 线程内判断设置窗状态，绝不跨线程调用 winfo_exists()
        settings_open = self._is_settings_open()
        if settings_open and kind != "error":
            return
        try:
            from tkinter import messagebox

            dlg_title = title or t("update_check_title")
            parent = (
                self._settings_win.win
                if (settings_open and self._settings_win is not None)
                else self._ui_root
            )
            if kind in ("error", "warning"):
                messagebox.showwarning(dlg_title, message, parent=parent)
            else:
                messagebox.showinfo(dlg_title, message, parent=parent)
        except Exception as exc:
            self.log("update info fallback failed:", exc)

    def notify(self, message: str) -> bool:
        self.log("notify:", message)
        if self._settings_win is not None:
            self.ui_post(lambda m=message: self._echo_settings_status(m))
        quns = _query_windows_notification_state()
        if quns != 5:
            self.log(f"tray notify: Windows notification state={quns} (suppressed/busy)")
        if self.tray_icon is None:
            return False
        try:
            self.tray_icon.notify(message, t("app_title"))
            return quns == 5
        except Exception as exc:
            self.log(f"tray balloon failed: {type(exc).__name__}: {exc}")
            return False

    # ---------------- 快捷控制面板（仅在 UI 线程调用） ----------------

    def _ensure_panel_window(self) -> None:
        import tkinter as tk
        import panel_render

        if self._panel_win is not None:
            try:
                if self._panel_win.winfo_exists():
                    return
            except tk.TclError:
                pass

        scale = get_system_dpi_scale()
        self._panel_scale = scale
        w, h = panel_render.panel_size(scale)

        win = tk.Toplevel(self._ui_root)
        win.title(t("app_title"))
        win.configure(bg="#0a0e14")
        win.resizable(False, False)
        win.protocol("WM_DELETE_WINDOW", self._hide_panel)
        win.bind("<Configure>", self._on_panel_configure)
        win.bind("<Escape>", lambda _e: self._close_port_menu())
        win.bind("<FocusOut>", self._on_panel_focus_out)
        win.update_idletasks()
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        win.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 3)}")
        win.update_idletasks()
        apply_dark_titlebar(win)
        apply_window_icon(win)
        win.after(200, lambda: apply_window_icon(win))

        cv = tk.Canvas(win, width=w, height=h, highlightthickness=0, bg="#0a0e14")
        cv.pack(fill="both", expand=True)
        item = cv.create_image(0, 0, anchor="nw")
        cv.bind("<Button-1>", self._on_panel_click)
        cv.bind("<Motion>", self._on_panel_motion)
        cv.bind("<Leave>", self._on_panel_leave)

        self._panel_win = win
        self._panel_canvas = cv
        self._panel_img_item = item
        self._render_panel_only()

    def _render_panel_only(self) -> None:
        """只重绘面板 Canvas，绝不触碰托盘图标（杜绝 hover 闪烁与托盘句柄抖动）。"""
        from PIL import ImageTk
        import panel_render

        if self._panel_canvas is None or self._panel_win is None:
            return
        try:
            if not self._panel_win.winfo_exists():
                return
        except Exception:
            return

        snap = self.manager.get_snapshot()
        drv_key = f"driver_{snap.get('driver', 'serial_ch340_4b')}"
        drv_name = t(drv_key) if drv_key in i18n.TABLES.get(i18n.current_lang(), {}) else str(snap.get("driver", ""))
        msg = snap.get("busy_detail") if snap.get("busy") else (snap.get("error_message") or "")
        now_m = time.monotonic()
        notice = self._panel_notice if (self._panel_notice and now_m < self._panel_notice_until) else ""
        if not notice and self._panel_notice:
            self._panel_notice = ""
            self._panel_notice_until = 0.0
        img = panel_render.render_panel(
            status=str(snap.get("status", "unknown")),
            port=str(snap.get("endpoint") or ""),
            driver_name=drv_name,
            device_name=str(snap.get("name") or ""),
            last_rx=str(snap.get("last_rx") or "—"),
            last_cmd=str(snap.get("last_cmd") or "—"),
            last_source=str(snap.get("last_source") or ""),
            cooldown_s=float(snap.get("cooldown_remaining_s") or 0.0),
            ops_used=int(snap.get("ops_in_window") or 0),
            max_ops=int(snap.get("max_ops_in_window") or 0),
            mcp_info=self.mcp_server.status_snapshot(),
            tunnel_info=self.tunnel_manager.summary(),
            message=msg,
            notice=notice,
            notice_level=self._panel_notice_level,
            busy=bool(snap.get("busy", False)),
            hover=self._panel_hover,
            scale=self._panel_scale,
        )
        self._panel_photo = ImageTk.PhotoImage(img, master=self._panel_win)
        self._panel_canvas.itemconfig(self._panel_img_item, image=self._panel_photo)
        self._panel_win.title(t("app_title"))

    def _hide_panel(self) -> None:
        self._close_port_menu()
        if self._panel_win is not None:
            try:
                self._panel_win.withdraw()
            except Exception:
                pass

    def _show_panel(self) -> None:
        self._ensure_panel_window()
        self._render_panel_only()
        try:
            self._panel_win.deiconify()
            self._panel_win.lift()
            self._panel_win.attributes("-topmost", True)
            self._panel_win.after(250, lambda: self._panel_win.attributes("-topmost", False))
            self._panel_win.focus_force()
        except Exception:
            pass

    def _toggle_panel(self) -> None:
        if self._panel_win is not None:
            try:
                if self._panel_win.winfo_exists() and self._panel_win.state() != "withdrawn":
                    self._hide_panel()
                    return
            except Exception:
                pass
        self._show_panel()

    def _close_port_menu(self) -> None:
        win = self._port_menu_win
        self._port_menu_win = None
        self._port_menu_anchor = None
        if win is not None:
            try:
                if win.winfo_exists():
                    win.destroy()
            except Exception:
                pass

    def _on_panel_configure(self, _event: Any = None) -> None:
        """仅当主面板真实移动坐标变化时关闭下拉，避免窗口重激活 Configure 误杀。"""
        if self._port_menu_win is None or self._panel_win is None or self._port_menu_anchor is None:
            return
        try:
            cur = (int(self._panel_win.winfo_rootx()), int(self._panel_win.winfo_rooty()))
        except Exception:
            return
        if cur != self._port_menu_anchor:
            self._close_port_menu()

    def _on_panel_focus_out(self, _event: Any = None) -> None:
        """切换到其他外部应用或同进程设置/帮助窗口时自动收起下拉窗。"""
        if self._port_menu_win is None or self._panel_win is None:
            return

        def _check_external_focus() -> None:
            if self._port_menu_win is None or self._panel_win is None:
                return
            try:
                if self._panel_win.winfo_exists():
                    focused = self._panel_win.focus_displayof()
                    focused_top = focused.winfo_toplevel() if focused is not None else None
                    if focused_top not in (self._panel_win, self._port_menu_win):
                        self._close_port_menu()
            except Exception:
                pass

        try:
            self._panel_win.after(20, _check_external_focus)
        except Exception:
            pass

    def _toggle_port_menu(self) -> None:
        """端口下拉按钮点击切换（无焦点抢夺，已开即关、已关即开）。"""
        win = self._port_menu_win
        if win is not None:
            try:
                if win.winfo_exists():
                    self._close_port_menu()
                    return
            except Exception:
                self._port_menu_win = None
                self._port_menu_anchor = None
        self._open_port_menu()

    def _open_port_menu(self) -> None:
        """端口下拉弹窗：WS_EX_NOACTIVATE 不抢主面板焦点、单弹窗互斥、唯一行高单源、屏底边界钳制。"""
        import tkinter as tk
        from PIL import ImageTk
        import panel_render

        if self.manager.get_snapshot().get("busy"):
            return
        self._close_port_menu()
        ports = self.manager.list_serial_candidates()
        current_port = str(self.manager.get_snapshot().get("endpoint") or "")
        scale = self._panel_scale

        img = panel_render.render_port_menu(ports, current_port, scale=scale, hover_idx=-1)
        top = tk.Toplevel(self._panel_win)
        top.overrideredirect(True)
        top.transient(self._panel_win)
        top.attributes("-topmost", True)
        top.configure(bg="#0a0e14")
        self._port_menu_win = top
        self._port_menu_anchor = (int(self._panel_win.winfo_rootx()), int(self._panel_win.winfo_rooty()))

        btn_x1, btn_y1, _btn_x2, btn_y2 = panel_render.button_rect("port", scale)
        screen_w = top.winfo_screenwidth()
        screen_h = top.winfo_screenheight()
        x = self._panel_win.winfo_rootx() + btn_x1
        y_below = self._panel_win.winfo_rooty() + btn_y2 + 4
        if y_below + img.height <= screen_h - 12:
            y = y_below
        else:
            y = max(8, self._panel_win.winfo_rooty() + btn_y1 - img.height - 4)
        x = max(8, min(x, screen_w - img.width - 8))
        top.geometry(f"{img.width}x{img.height}+{x}+{y}")

        cv = tk.Canvas(top, width=img.width, height=img.height, highlightthickness=0, bg="#0a0e14")
        cv.pack()
        ph = ImageTk.PhotoImage(img, master=top)
        item = cv.create_image(0, 0, anchor="nw", image=ph)
        cv._photo = ph
        state = {"hover": -1}

        def _redraw(hidx: int) -> None:
            if hidx == state["hover"]:
                return
            state["hover"] = hidx
            nimg = panel_render.render_port_menu(ports, current_port, scale=scale, hover_idx=hidx)
            nph = ImageTk.PhotoImage(nimg, master=top)
            cv.itemconfig(item, image=nph)
            cv._photo = nph

        def _on_motion(evt: Any) -> None:
            _redraw(panel_render.port_menu_hit_index(evt.y, len(ports), scale))

        def _on_click(evt: Any) -> None:
            idx = panel_render.port_menu_hit_index(evt.y, len(ports), scale)
            self._close_port_menu()
            if 0 <= idx < len(ports):
                self.manager.set_active_serial_port(ports[idx], persist=True)
                self._dispatch_action("status", source="gui")

        cv.bind("<Motion>", _on_motion)
        cv.bind("<Leave>", lambda _e: _redraw(-1))
        cv.bind("<Button-1>", _on_click)
        top.bind("<Escape>", lambda _e: self._close_port_menu())
        top.update_idletasks()
        apply_noactivate_exstyle(top)

    def _on_panel_click(self, event: Any) -> None:
        import panel_render

        name = panel_render.hit_test(event.x, event.y, self._panel_scale)
        if name == "port":
            self._toggle_port_menu()
            return
        self._close_port_menu()
        if name == "on":
            self._dispatch_action("on", source="gui")
        elif name == "off":
            self._dispatch_action("off", source="gui")
        elif name == "refresh":
            self._dispatch_action("status", source="gui")
        elif name == "probe":
            self._dispatch_probe()
        elif name == "help":
            self._open_help(0)
        elif name == "settings":
            self._open_settings()

    def _on_panel_motion(self, event: Any) -> None:
        import panel_render

        name = panel_render.hit_test(event.x, event.y, self._panel_scale)
        if name != self._panel_hover:
            self._panel_hover = name
            self._render_panel_only()

    def _on_panel_leave(self, _event: Any) -> None:
        if self._panel_hover is not None:
            self._panel_hover = None
            self._render_panel_only()

    # ---------------- 设置窗口与业务动作 ----------------

    def _open_help(self, tab: int = 0) -> None:
        from settings_ui import HelpWindow

        port = int(self.mcp_server.status_snapshot().get("port") or DEFAULT_MCP_PORT)
        if self._help_win is not None:
            try:
                if self._help_win.win.winfo_exists():
                    self._help_win.reload(mcp_port=port)
                    self._help_win.select_tab(tab)
                    self._help_win.focus()
                    return
            except Exception:
                pass
        self._help_win = HelpWindow(
            self._ui_root,
            docs_dir=self.docs_dir,
            mcp_port=port,
            initial_tab=tab,
            on_apply_icon=apply_window_icon,
            on_closed=lambda: setattr(self, "_help_win", None),
        )
        self._help_win.focus()

    def _open_settings(self, tab: int = 0) -> None:
        from settings_ui import SettingsWindow

        if self._settings_win is not None:
            try:
                if self._settings_win.win.winfo_exists():
                    if tab:
                        self._settings_win.select_tab(tab)
                    self._settings_win.focus()
                    return
            except Exception:
                pass
        self._settings_win = SettingsWindow(
            self._ui_root,
            manager=self.manager,
            mcp_server=self.mcp_server,
            tunnel_manager=self.tunnel_manager,
            token_store=self.token_store,
            autostart_api=autostart,
            docs_dir=self.docs_dir,
            on_config_saved=self._on_config_saved,
            on_language_changed=self._change_language,
            on_check_update=lambda: self.check_update_async(from_tray=False),
            on_download_update=self.download_and_update_async,
            on_open_logs=self.open_log_dir,
            on_open_help=self._open_help,
            on_ui_post=self.ui_post,
            on_apply_icon=apply_window_icon,
            on_closed=lambda: setattr(self, "_settings_win", None),
            initial_tab=tab,
        )
        self._settings_win.focus()

    def _open_discover_ssh_hosts(self) -> None:
        self._open_settings(2)
        sw = self._settings_win
        if sw is not None:
            try:
                if sw.win.winfo_exists():
                    sw.open_tunnel_discover_dialog()
            except Exception as exc:
                self.log("open discover ssh hosts failed:", exc)

    def _sync_help_port(self) -> None:
        hw = self._help_win
        if hw is not None:
            try:
                if hw.win.winfo_exists():
                    port = int(self.mcp_server.status_snapshot().get("port") or DEFAULT_MCP_PORT)
                    hw.reload(mcp_port=port)
            except Exception:
                pass

    def _on_config_saved(self, new_cfg: dict[str, Any]) -> None:
        self.cfg = self.manager.update_config(new_cfg, persist=True)
        self.tunnel_manager.sync_targets(self.cfg.get("targets") or [])
        if hasattr(self.tunnel_manager, "seed_wanted"):
            self.tunnel_manager.seed_wanted(bool(self.cfg.get("start_tunnels_on_launch", False)))
        if hasattr(self.tunnel_manager, "wake"):
            self.tunnel_manager.wake()
        self._on_backend_changed()
        if self._help_win is not None:
            self.ui_post(self._sync_help_port)

    def _change_language(self, lang: str) -> None:
        i18n.init(lang)
        self.cfg["language"] = lang
        if hasattr(self.tunnel_manager, "set_language"):
            self.tunnel_manager.set_language(lang)
        save_app_config(self.config_path, self.cfg)
        self._refresh_tray_menu(force=True)
        self.ui_post(self._rebuild_open_windows_after_lang)

    def _rebuild_open_windows_after_lang(self) -> None:
        if self._panel_win is not None:
            self._render_panel_only()
        if self._settings_win is not None:
            self._settings_win.close()
            self._open_settings()
        if self._help_win is not None:
            cur_tab = 0
            try:
                cur_tab = int(self._help_win.notebook.index("current"))
            except Exception:
                pass
            self._help_win.close()
            self._open_help(cur_tab)

    def _apply_panel_notice_ui(self, text: str, duration_s: float, level: str) -> None:
        self._panel_notice_seq += 1
        seq = self._panel_notice_seq
        self._panel_notice = str(text or "").strip()
        self._panel_notice_level = level
        self._panel_notice_until = (time.monotonic() + max(0.0, float(duration_s))) if self._panel_notice else 0.0
        self._render_panel_only()
        if self._panel_notice and duration_s > 0.0 and self._panel_win is not None:
            try:
                if self._panel_win.winfo_exists():
                    delay_ms = max(100, int(round(duration_s * 1000)))
                    self._panel_win.after(delay_ms, lambda s=seq: self._expire_panel_notice_ui(s))
            except Exception:
                pass

    def _expire_panel_notice_ui(self, seq: int) -> None:
        if seq != self._panel_notice_seq:
            return
        self._panel_notice = ""
        self._panel_notice_until = 0.0
        self._render_panel_only()

    def _set_panel_notice(self, text: str, *, duration_s: float = 5.0, level: str = "info") -> None:
        cleaned = str(text or "").strip()
        self._panel_notice = cleaned
        self._panel_notice_level = level
        self._panel_notice_until = (time.monotonic() + max(0.0, float(duration_s))) if cleaned else 0.0
        if self._panel_win is not None:
            self.ui_post(lambda txt=cleaned, dur=duration_s, lvl=level: self._apply_panel_notice_ui(txt, dur, lvl))

    def _clear_panel_notice(self) -> None:
        self._panel_notice = ""
        self._panel_notice_until = 0.0
        if self._panel_win is not None:
            self.ui_post(lambda: self._apply_panel_notice_ui("", 0.0, "info"))

    def _execute_ui_action(self, action: str, *, source: str = "gui", wait_s: float = 12.0) -> dict[str, Any]:
        self._clear_panel_notice()
        res = self.manager.execute(action, auto_wait=True, wait_s=wait_s, source=source)
        if res.get("ok"):
            self.log(
                f"action {action} ({source}): ok state={res.get('state', '')} "
                f"endpoint={res.get('endpoint', '')} cmd={res.get('raw_tx', '')} rx={res.get('raw_rx', '')}"
            )
        else:
            code = str(res.get("error_code") or "ERROR")
            err = str(res.get("error") or code)
            self.log(
                f"action {action} ({source}): failed code={code} endpoint={res.get('endpoint', '')} error={err}"
            )
            self._set_panel_notice(err, duration_s=6.0, level="error")
        return res

    def _execute_ui_probe(self, *, source: str = "gui") -> dict[str, Any]:
        self._clear_panel_notice()
        res = self.manager.probe_serial_ports(source=source)
        if res.get("ok"):
            port = str(res.get("port") or "")
            state = str(res.get("state") or "unknown")
            self.log(f"probe ({source}): ok port={port} state={state} rx={res.get('raw_rx', '')}")
            state_label = t(f"status_{state}") if state in ("on", "off") else state
            self._set_panel_notice(t("msg_probe_found", port=port, state=state_label), duration_s=5.0, level="info")
        else:
            code = str(res.get("error_code") or "ERROR")
            err = str(res.get("error") or code)
            self.log(f"probe ({source}): failed code={code} error={err}")
            self._set_panel_notice(err, duration_s=6.0, level="error")
        return res

    def _dispatch_action(self, action: str, *, source: str = "gui", wait_s: float = 12.0) -> None:
        if self.manager.get_snapshot().get("busy"):
            return

        def _work() -> None:
            self._execute_ui_action(action, source=source, wait_s=wait_s)

        threading.Thread(target=_work, name=f"switch-{action}", daemon=True).start()

    def _dispatch_probe(self, *, source: str = "gui") -> None:
        if self.manager.get_snapshot().get("busy"):
            return

        def _work() -> None:
            self._execute_ui_probe(source=source)

        threading.Thread(target=_work, name="switch-probe", daemon=True).start()

    # ---------------- 在线更新 ----------------

    def check_update_async(self, *, from_tray: bool = False) -> None:
        """统一走 template.update_ui.run_check_flow 1.3.0（单飞、限频/勿扰分级可见兜底）。"""
        lang = i18n.current_lang()

        def _check() -> dict[str, Any]:
            return update_helper.check_update(VERSION, force=True, lang=lang, log=self.log)

        def _on_check_dialog(title: str, msg: str, kind: str = "info") -> None:
            suppress_dialog = os.environ.get("USB_SWITCH_PANEL_NO_ERROR_DIALOG", "").strip().lower() in (
                "1",
                "true",
                "yes",
            )
            if suppress_dialog:
                return
            # 非错误态（已是最新/有新版）若从设置窗触发则由底部状态条回显，不打扰用户；
            # 错误/限频态无论从托盘还是设置窗触发，均须给出完整可见提示（防底部单行裁切或关窗丢失）。
            if (not from_tray) and kind != "error":
                return
            self.ui_post(lambda t_=title, m_=msg, k_=kind: self._show_update_info_fallback(m_, title=t_, kind=k_))

        update_ui.run_check_flow(
            _check,
            self.notify,
            VERSION,
            lang=lang,
            app_name=t("app_title"),
            on_result=lambda _res: self._refresh_tray_menu(force=True),
            on_dialog=_on_check_dialog,
            log=self.log,
        )

    def _launch_pending_update_once(self) -> bool:
        if self.update_launched:
            return True
        if not update_helper.pending_cmd():
            return False
        ok = update_helper.launch_pending_cmd(log=self.log)
        if ok:
            self.update_launched = True
        return ok

    def download_and_update_async(self) -> None:
        if not update_helper.is_frozen_install():
            self.notify(t("msg_update_not_frozen"))
            return
        stuck, info = self.manager.has_active_stuck_pid()
        if stuck and info is not None:
            self.notify(t("msg_update_blocked_stuck", port=info.get("port") or "--", pid=info.get("pid")))
            return
        if not self.update_lock.acquire(blocking=False):
            self.notify(t("msg_update_busy"))
            return

        def _work() -> None:
            try:
                lang = i18n.current_lang()
                latest = update_helper.update_ready()
                if not latest:
                    res = update_helper.check_update(VERSION, force=True, lang=lang, log=self.log)
                    if res.get("error"):
                        self.notify(t("msg_update_failed", detail=res["error"]))
                        return
                    if not res.get("newer"):
                        self.notify(t("msg_update_no_new"))
                        return
                    latest = res.get("latest")

                def _download(progress: Any) -> str:
                    return update_helper.download_and_prepare(
                        latest,
                        str(APP_DIR),
                        str(UPDATE_DIR),
                        log=self.log,
                        backup_dir=str(BACKUP_DIR),
                        progress=progress,
                        require_frozen=True,
                        lang=lang,
                    )

                decision = self.ui_call(
                    lambda: update_ui.run_download_dialog(
                        _download,
                        lang=lang,
                        app_name=t("app_title"),
                        parent=self._ui_root,
                        log=self.log,
                        icon=resolve_dialog_icon(),
                    )
                )
                if decision == "apply":
                    self.shutdown(stop_tunnels=False)
            except Exception as exc:
                self.log("update flow failed:", exc)
                self.notify(t("msg_update_failed", detail=str(exc)))
            finally:
                self.update_lock.release()

        threading.Thread(target=_work, name="app-update", daemon=True).start()

    # ---------------- 托盘菜单与退出 ----------------

    def _set_probe_interval(self, seconds: int) -> None:
        self.cfg["tunnel_probe_interval_sec"] = int(seconds)
        self.cfg = self.manager.update_config(self.cfg, persist=True)
        if hasattr(self.tunnel_manager, "wake"):
            self.tunnel_manager.wake()
        self._refresh_tray_menu(force=True)
        if self._settings_win is not None:
            self.ui_post(self._refresh_settings_tunnel_status)

    def _toggle_start_tunnels_on_launch(self, enabled: bool) -> None:
        self.cfg["start_tunnels_on_launch"] = bool(enabled)
        self.cfg = self.manager.update_config(self.cfg, persist=True)
        if hasattr(self.tunnel_manager, "seed_wanted"):
            self.tunnel_manager.seed_wanted(bool(enabled))
        if hasattr(self.tunnel_manager, "wake"):
            self.tunnel_manager.wake()
        self._refresh_tray_menu(force=True)
        if self._settings_win is not None:
            self.ui_post(self._refresh_settings_tunnel_status)

    def _toggle_autostart(self) -> None:
        try:
            autostart.set_autostart(not autostart.is_autostart_enabled())
        except Exception as exc:
            self.log("autostart toggle failed:", exc)
        self._refresh_tray_menu(force=True)

    def _on_tray_quit(self) -> None:
        def _work() -> None:
            if self.shutdown_started.is_set():
                return
            init_stop = bool(self.cfg.get("quit_stop_tunnels", False))

            def _persist_cb(val: bool) -> None:
                self.cfg["quit_stop_tunnels"] = bool(val)
                try:
                    save_app_config(self.config_path, self.cfg)
                except Exception as exc:
                    self.log("persist quit_stop_tunnels failed:", exc)

            try:
                choice = self.ui_call(
                    lambda: confirm_quit_dialog(
                        t("app_title"),
                        checkbox_text=t("quit_checkbox_tunnels"),
                        checked_init=init_stop,
                        parent=self._ui_root,
                        on_change=_persist_cb,
                        title=t("quit_title"),
                        body_text=t("quit_body"),
                        confirm_text=t("quit_confirm"),
                        cancel_text=t("quit_cancel"),
                    )
                )
            except Exception as exc:
                self.log("confirm_quit_dialog failed (fail-open keep tunnels):", exc)
                self.shutdown(stop_tunnels=False)
                return

            if not choice.get("go"):
                return
            self.shutdown(stop_tunnels=bool(choice.get("stop_service", False)))

        threading.Thread(target=_work, name="tray-quit-confirm", daemon=True).start()

    def build_menu(self) -> Any:
        import pystray

        latest = update_helper.update_ready()

        def _not_busy(_item: Any) -> bool:
            return not bool(self.manager.get_snapshot().get("busy", False))

        tunnel_items = tunnel_ui.build_tunnel_menu_items(
            pystray_mod=pystray,
            tunnel_manager=self.tunnel_manager,
            get_targets=lambda: (self.cfg.get("targets") or []),
            get_auto_connect=lambda: bool(self.cfg.get("start_tunnels_on_launch", False)),
            on_toggle_auto_connect=self._toggle_start_tunnels_on_launch,
            get_probe_interval=lambda: int(self.cfg.get("tunnel_probe_interval_sec", 60)),
            on_set_probe_interval=self._set_probe_interval,
            on_discover_hosts=lambda: self.ui_post(self._open_discover_ssh_hosts),
            on_open_settings=lambda: self.ui_post(lambda: self._open_settings(2)),
            on_notify=self.notify,
            lang=i18n.current_lang(),
            interval_choices=PROBE_INTERVAL_CHOICES,
        )

        quick_menu = pystray.Menu(
            pystray.MenuItem(t("menu_on"), lambda _i, _m: self._dispatch_action("on", source="tray"), enabled=_not_busy),
            pystray.MenuItem(t("menu_off"), lambda _i, _m: self._dispatch_action("off", source="tray"), enabled=_not_busy),
            pystray.MenuItem(t("menu_cycle"), lambda _i, _m: self._dispatch_action("cycle", source="tray", wait_s=12.0), enabled=_not_busy),
            pystray.MenuItem(t("menu_refresh"), lambda _i, _m: self._dispatch_action("status", source="tray"), enabled=_not_busy),
            pystray.MenuItem(t("menu_probe"), lambda _i, _m: self._dispatch_probe(source="tray"), enabled=_not_busy),
        )

        lang_menu = pystray.Menu(
            pystray.MenuItem(t("menu_lang_zh"), lambda _i, _m: self._change_language("zh"), checked=lambda _m: i18n.current_lang() == "zh", radio=True),
            pystray.MenuItem(t("menu_lang_en"), lambda _i, _m: self._change_language("en"), checked=lambda _m: i18n.current_lang() == "en", radio=True),
        )

        items = [
            pystray.MenuItem(t("menu_show_panel"), lambda _i, _m: self.ui_post(self._toggle_panel), default=True),
            pystray.MenuItem(t("menu_settings"), lambda _i, _m: self.ui_post(self._open_settings)),
            pystray.MenuItem(t("menu_help"), lambda _i, _m: self.ui_post(lambda: self._open_help(0))),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(t("menu_quick_actions"), quick_menu),
            pystray.MenuItem(t("menu_tunnels"), pystray.Menu(*tunnel_items)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(t("menu_language"), lang_menu),
            pystray.MenuItem(t("menu_autostart"), lambda _i, _m: self._toggle_autostart(), checked=lambda _m: autostart.is_autostart_enabled()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(t("menu_check_update"), lambda _i, _m: self.check_update_async(from_tray=True)),
        ]
        if latest:
            items.append(
                pystray.MenuItem(
                    t("menu_download_update", version=latest),
                    lambda _i, _m: self.download_and_update_async(),
                )
            )
        items.extend(
            [
                pystray.MenuItem(t("menu_open_logs"), lambda _i, _m: self.open_log_dir()),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(t("menu_quit"), lambda _i, _m: self._on_tray_quit()),
            ]
        )
        return pystray.Menu(*items)

    def shutdown(self, *, stop_tunnels: bool = False) -> None:
        with self.shutdown_lock:
            if self.shutdown_started.is_set():
                return
            self.shutdown_started.set()
        self._ui_destroyed.clear()

        failsafe = threading.Timer(SHUTDOWN_FORCE_TIMEOUT, lambda: os._exit(0))
        failsafe.daemon = True
        failsafe.start()

        self.log(f"shutdown started (stop_tunnels={stop_tunnels})")
        self.stop_event.set()
        if hasattr(self.tunnel_manager, "wake"):
            self.tunnel_manager.wake()
        self.manager.request_stop()

        try:
            self.mcp_server.stop()
        except Exception as exc:
            self.log("mcp stop error:", exc)

        if stop_tunnels:
            try:
                self.tunnel_manager.disconnect_all(stop_adopted=True)
            except Exception as exc:
                self.log("tunnel disconnect error:", exc)

        self._launch_pending_update_once()

        if self.tray_icon is not None:
            try:
                self.tray_icon.stop()
            except Exception as exc:
                self.log("tray stop error:", exc)

        self.tray_loop_ended.wait(timeout=1.0)
        if self._ui_root is not None:

            def _destroy_tk() -> None:
                try:
                    if self._ui_root is not None:
                        self._ui_root.destroy()
                except Exception:
                    pass
                finally:
                    self._ui_destroyed.set()

            self.ui_post(_destroy_tk)
        else:
            self._ui_destroyed.set()

    # ---------------- 后台循环 ----------------

    def _request_watch_loop(self) -> None:
        """1s 节拍监视 quit.request（优先）与 show.request；--quit 强制 stop_tunnels=False。"""
        while not self.stop_event.wait(1.0):
            quit_hit = False
            try:
                if QUIT_REQUEST_PATH.exists():
                    QUIT_REQUEST_PATH.unlink()
                    quit_hit = True
            except OSError as exc:
                self.log("quit.request read error:", exc)
                continue
            if quit_hit:
                self.log("quit requested via --quit")
                self.shutdown(stop_tunnels=False)
                return
            consume_show_request(SHOW_REQUEST_PATH, lambda: self.ui_post(self._show_panel), log=self.log)
            self.menu_sig.flush_deferred()

    def _tunnel_monitor_loop(self) -> None:
        self.tunnel_manager.run_monitor_loop(
            self.stop_event,
            interval_getter=lambda: int(self.cfg.get("tunnel_probe_interval_sec", 60)),
            auto_connect_getter=lambda: bool(self.cfg.get("start_tunnels_on_launch", False)),
            initial_wait_local_s=3.0,
        )

    def _startup_update_check(self) -> None:
        if self.stop_event.wait(4.0):
            return
        res = update_helper.check_update(VERSION, force=False, lang=i18n.current_lang(), log=self.log)
        if res.get("newer"):
            self._refresh_tray_menu(force=True)

    # ---------------- 启动入口 ----------------

    def run(self, *, prev_update_note: str = "") -> int:
        import pystray

        tray_icons.init()
        _install_pystray_win32_guards(log=self.log)
        self._start_ui_thread()

        loops_started = {"done": False}

        def _make_tray_icon() -> Any:
            initial_key = self._current_tray_state_key()
            icon = pystray.Icon(
                APP_ID,
                tray_icons.get(initial_key),
                t("app_title"),
                self.build_menu(),
            )
            tray_icons.bind(icon, initial_key)
            self.tray_icon = icon
            return icon

        def _setup(icon: Any) -> None:
            try:
                initial_key = self._current_tray_state_key()
                icon.visible = True
                self.log(f"tray icon visible (initial_state={initial_key})")
                if not loops_started["done"]:
                    loops_started["done"] = True
                    if (self.cfg.get("mcp") or {}).get("enabled", True):
                        self.mcp_server.start()
                    threading.Thread(target=self._request_watch_loop, name="request-watch", daemon=True).start()
                    threading.Thread(target=self._tunnel_monitor_loop, name="tunnel-monitor", daemon=True).start()
                    threading.Thread(target=self._startup_update_check, name="startup-update", daemon=True).start()

                if prev_update_note:
                    self.notify(prev_update_note)

                # 仅对已记住端口的活动设备静默刷新一次，绝不自动探测其他 COM 口
                active_snap = self.manager.get_snapshot()
                active_port = str((active_snap.get("options") or {}).get("port") or "").strip()
                if active_port:
                    self._dispatch_action("status", source="startup")
                if not self.start_minimized:
                    self.ui_post(self._show_panel)
            except Exception as exc:
                self.log("tray setup error:", exc)

        self.tray_loop_ended.clear()
        try:
            _run_tray_with_retry(_make_tray_icon, _setup, log=self.log)
        finally:
            self.tray_loop_ended.set()
            if self.shutdown_started.is_set():
                self._ui_destroyed.wait(timeout=1.5)
                self.log("shutdown complete")
            else:
                self.stop_event.set()
                try:
                    self.mcp_server.stop()
                except Exception:
                    pass
        return 0


class TrayStartupError(RuntimeError):
    """托盘窗口创建在重试后仍失败（典型场景：受限终端/沙箱/非交互桌面）。"""


def _install_pystray_win32_guards(log: Callable[..., None] = print) -> None:
    """加固 pystray Win32 后端在安全软件/受限终端下的兼容性（幂等）。

    1. ChangeWindowMessageFilterEx 仅用于提权进程放行 Explorer 重启广播，被 HIPS/沙箱
       拒绝（WinError 5）时不应让已创建成功的托盘窗口直接崩溃。
    2. serialized_image 默认写 %TEMP%\\*.ico，%TEMP% 不可写时自动回退到数据区子目录并在
       LoadImage 完成后立即删除。
    """
    if os.name != "nt":
        return
    try:
        from pystray import _win32 as pystray_win32
        from pystray import _util as pystray_util
        from pystray._util import win32 as pystray_win32_api
    except Exception:
        return

    orig_filter = getattr(pystray_win32_api, "ChangeWindowMessageFilterEx", None)
    if callable(orig_filter) and not getattr(orig_filter, "_usb_switch_guarded", False):

        def _guarded_filter(hwnd: Any, msg: Any, action: Any, change_filter: Any = None) -> Any:
            try:
                return orig_filter(hwnd, msg, action, change_filter)
            except OSError as exc:
                if isinstance(exc, PermissionError) or getattr(exc, "winerror", None) == 5:
                    try:
                        log("tray: ChangeWindowMessageFilterEx skipped (access denied, code=5); continuing")
                    except Exception:
                        pass
                    return True
                raise

        _guarded_filter._usb_switch_guarded = True  # type: ignore[attr-defined]
        pystray_win32_api.ChangeWindowMessageFilterEx = _guarded_filter

    orig_ser = getattr(pystray_win32, "serialized_image", None)
    if callable(orig_ser) and not getattr(orig_ser, "_usb_switch_guarded", False):

        @contextlib.contextmanager
        def _safe_serialized_image(image: Any, fmt: str, extension: str | None = None):
            suffix = ".%s" % (extension or fmt.lower())
            fd: int | None = None
            path = ""
            try:
                fd, path = tempfile.mkstemp(suffix)
            except OSError:
                fallback_dir = USER_DATA_DIR / "_icon_tmp"
                fallback_dir.mkdir(parents=True, exist_ok=True)
                fd, path = tempfile.mkstemp(suffix, dir=str(fallback_dir))
            try:
                with os.fdopen(fd, "wb") as handle:
                    fd = None
                    image.save(handle, format=fmt)
                yield path
            finally:
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                if path:
                    try:
                        os.unlink(path)
                    except OSError:
                        pass

        _safe_serialized_image._usb_switch_guarded = True  # type: ignore[attr-defined]
        pystray_util.serialized_image = _safe_serialized_image
        pystray_win32.serialized_image = _safe_serialized_image


def _run_tray_with_retry(
    make_icon: Callable[[], Any],
    setup: Callable[[Any], None],
    *,
    attempts: int = 3,
    delays: tuple[float, ...] = (1.0, 2.0),
    log: Callable[..., None] = print,
) -> None:
    """创建托盘窗口并进入消息循环；失败时换新 Icon 重试，最终失败抛 TrayStartupError。"""
    last: Exception | None = None
    for attempt in range(1, max(1, attempts) + 1):
        icon = make_icon()
        try:
            icon.run(setup=setup)
            return
        except Exception as exc:
            last = exc
            try:
                log(f"tray run failed (attempt {attempt}/{attempts}): {exc!r}")
            except Exception:
                pass
            if attempt < attempts:
                time.sleep(delays[min(attempt - 1, len(delays) - 1)])
    raise TrayStartupError(last)


def _startup_failure_text(exc: Exception, detail: str) -> str:
    if isinstance(exc, TrayStartupError):
        lines = [t("err_tray_denied_head"), "", t("err_tray_denied_hint")]
    else:
        lines = [t("err_startup_generic", detail=str(exc))]
    if detail:
        lines.extend(["", str(detail)[-1200:]])
    return "\n".join(lines)


def _message_box(text: str, title: str | None = None) -> bool:
    if os.name != "nt":
        return False
    try:
        ctypes.windll.user32.MessageBoxW(0, text, title or t("err_startup_title"), 0x10)
        return True
    except Exception:
        return False


def _show_startup_failure(exc: Exception, detail: str) -> None:
    text = _startup_failure_text(exc, detail)
    try:
        temp_kit.write_crash_log("startup", detail, directory=LOG_DIR / "crash")
    except Exception:
        pass
    try:
        print(detail, file=sys.stderr, flush=True)
    except Exception:
        pass
    headless = {"--version", "--make-icon", "--quit", "--smoke", "--ui-check", "--release"}
    suppress_dialog = os.environ.get("USB_SWITCH_PANEL_NO_ERROR_DIALOG", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    if not suppress_dialog and not headless.intersection(sys.argv[1:]):
        _message_box(text, t("err_startup_title"))


def main(argv: list[str] | None = None) -> int:
    global _LOG_FN, _OPEN_LOG_DIR_FN
    args = list(sys.argv[1:] if argv is None else argv)

    enable_dpi_awareness()
    set_app_user_model_id()
    utf8_diag_streams()

    # 无头诊断与控制分支（全部在单实例锁与防删句柄之前执行）
    if "--version" in args:
        print(f"{APP_ID} {VERSION}")
        return 0
    if "--make-icon" in args:
        return cmd_make_icon(args)
    if "--quit" in args:
        return cmd_quit()
    if "--smoke" in args:
        return cmd_smoke()
    if "--ui-check" in args:
        return cmd_ui_check()
    if "--release" in args:
        return cmd_release_check()

    # 严格启动时序：播种配置与日志 → 单实例守卫 → 清理陈旧 show.request → 防删句柄 → 自启自愈 → 清扫暂存
    seed_config()
    _LOG_FN, _OPEN_LOG_DIR_FN = log_kit.make_logger(LOG_DIR)

    if not acquire_single_instance(APP_ID, mutex_name=SINGLE_INSTANCE_NAME, log=_LOG_FN):
        request_show_existing(USER_DATA_DIR, log=_LOG_FN)
        return 0

    _LOG_FN(f"startup {APP_NAME} v{VERSION} (pid {os.getpid()})")
    _LOG_FN(f"data root: {USER_DATA_DIR}")
    _LOG_FN(f"config   : {CONFIG_PATH}")

    clear_stale_show_request(USER_DATA_DIR, log=_LOG_FN)
    hold_exe_delete_guard(log=_LOG_FN)
    if not os.environ.get("USB_SWITCH_PANEL_DATA_DIR", "").strip():
        autostart.migrate_autostart(log=_LOG_FN)
    temp_kit.sweep(log=_LOG_FN)
    update_helper.sweep_stale_update_dirs(extra_dirs=[UPDATE_DIR])
    prev_update_note = update_helper.pop_failed_update_note(str(UPDATE_DIR), log=_LOG_FN)

    app = SwitchPanelApp(
        log=_LOG_FN,
        open_log_dir=_OPEN_LOG_DIR_FN,
        start_minimized="--minimized" in args,
    )
    return app.run(prev_update_note=prev_update_note)


if __name__ == "__main__":
    rc = 0
    try:
        rc = main()
    except Exception as exc:
        rc = 2
        detail = traceback.format_exc()
        try:
            _LOG_FN("fatal startup error:\n" + detail)
        except Exception:
            pass
        _show_startup_failure(exc, detail)
    try:
        import logging

        for lg in (logging.root, *logging.Logger.manager.loggerDict.values()):
            if isinstance(lg, logging.Logger):
                for h in lg.handlers:
                    try:
                        h.flush()
                    except Exception:
                        pass
        if sys.stdout is not None:
            sys.stdout.flush()
        if sys.stderr is not None:
            sys.stderr.flush()
    except Exception:
        pass
    os._exit(rc)
