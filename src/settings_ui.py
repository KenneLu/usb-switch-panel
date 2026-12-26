# -*- coding: utf-8 -*-
"""四分页设置与接入窗口：设备与驱动 / MCP 服务与接入 / VM 隧道 / 常规与更新。"""
from __future__ import annotations

import copy
import json
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable

from template.appconfig import VERSION
from template.i18n import current_lang, t

from drivers import list_drivers
from switch_manager import DEFAULT_DEVICE_GUARD, DEFAULT_MCP_PORT, DEFAULT_REMOTE_PORT, DEFAULT_SERIAL_OPTIONS


def build_mcp_client_snippet(url: str, *, auth_enabled: bool = False, token: str = "") -> str:
    """生成可直接粘贴进 MCP 客户端配置（Windows 或 VM）的 JSON 片段。"""
    entry: dict[str, Any] = {"url": url}
    if auth_enabled:
        tok_text = token.strip() if token and token.strip() else "<YOUR_MCP_TOKEN>"
        entry["headers"] = {"Authorization": f"Bearer {tok_text}"}
    return json.dumps({"mcpServers": {"usb-switch": entry}}, ensure_ascii=False, indent=2)


class SettingsWindow:
    """运行在唯一 Tk UI 线程中的设置与接入窗口，支持 --ui-check 无阻塞完整自检。"""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        manager: Any,
        mcp_server: Any,
        tunnel_manager: Any,
        token_store: Any,
        autostart_api: Any,
        docs_dir: Path,
        on_config_saved: Callable[[dict[str, Any]], None],
        on_language_changed: Callable[[str], None],
        on_check_update: Callable[[], None],
        on_download_update: Callable[[], None],
        on_open_logs: Callable[[], None],
        on_ui_post: Callable[[Callable[[], None]], None] | None = None,
        on_apply_icon: Callable[[tk.Misc], None] | None = None,
        on_closed: Callable[[], None] | None = None,
    ) -> None:
        self.parent = parent
        self.manager = manager
        self.mcp_server = mcp_server
        self.tunnel_manager = tunnel_manager
        self.token_store = token_store
        self.autostart_api = autostart_api
        self.docs_dir = Path(docs_dir)
        self.on_config_saved = on_config_saved
        self.on_language_changed = on_language_changed
        self.on_check_update = on_check_update
        self.on_download_update = on_download_update
        self.on_open_logs = on_open_logs
        self.on_ui_post = on_ui_post
        self.on_apply_icon = on_apply_icon
        self.on_closed = on_closed

        self.win = tk.Toplevel(parent)
        self.win.title(t("settings_title"))
        self.win.geometry("760x560")
        self.win.minsize(700, 500)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        if self.on_apply_icon is not None:
            try:
                self.on_apply_icon(self.win)
            except Exception:
                pass

        self.cfg: dict[str, Any] = self.manager.get_config()
        self.selected_dev_idx = 0
        self.selected_target_idx = 0

        self.status_var = tk.StringVar(value="")
        self.notebook = ttk.Notebook(self.win)
        self.notebook.pack(fill="both", expand=True, padx=10, pady=(10, 4))

        self.tab_devices = ttk.Frame(self.notebook, padding=10)
        self.tab_mcp = ttk.Frame(self.notebook, padding=10)
        self.tab_tunnels = ttk.Frame(self.notebook, padding=10)
        self.tab_general = ttk.Frame(self.notebook, padding=10)

        self.notebook.add(self.tab_devices, text=t("tab_devices"))
        self.notebook.add(self.tab_mcp, text=t("tab_mcp"))
        self.notebook.add(self.tab_tunnels, text=t("tab_tunnels"))
        self.notebook.add(self.tab_general, text=t("tab_general"))

        self._build_devices_tab()
        self._build_mcp_tab()
        self._build_tunnels_tab()
        self._build_general_tab()

        footer = ttk.Frame(self.win, padding=(10, 2, 10, 8))
        footer.pack(fill="x")
        ttk.Label(footer, textvariable=self.status_var, foreground="#2563eb").pack(side="left")

        self._refresh_devices_list()
        self._refresh_mcp_view()
        self._refresh_targets_list()
        self._refresh_general_view()

    def focus(self) -> None:
        try:
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()
        except tk.TclError:
            pass

    def close(self) -> None:
        try:
            if self.win.winfo_exists():
                self.win.destroy()
        except tk.TclError:
            pass
        if self.on_closed is not None:
            self.on_closed()

    def _set_status(self, msg: str) -> None:
        try:
            if self.win.winfo_exists():
                self.status_var.set(msg)
        except tk.TclError:
            pass

    def _post_ui(self, fn: Callable[[], None]) -> None:
        """从后台线程安全封送回调至唯一 Tk UI 线程，执行前核验窗口仍存活。"""
        def _safe() -> None:
            try:
                if not self.win.winfo_exists():
                    return
            except tk.TclError:
                return
            fn()

        if self.on_ui_post is not None:
            self.on_ui_post(_safe)
        else:
            try:
                self.parent.after(0, _safe)
            except tk.TclError:
                pass

    def _copy_text(self, text: str) -> None:
        try:
            self.win.clipboard_clear()
            self.win.clipboard_append(text)
            self.win.update_idletasks()
            self._set_status(t("msg_copied"))
        except tk.TclError as exc:
            self._set_status(str(exc))

    # ---------------- Tab 1: 设备与驱动 ----------------

    def _build_devices_tab(self) -> None:
        root = self.tab_devices
        root.columnconfigure(1, weight=1)
        root.rowconfigure(0, weight=1)

        left = ttk.Frame(root)
        left.grid(row=0, column=0, sticky="nsw", padx=(0, 12))
        ttk.Label(left, text=t("lbl_device_list")).pack(anchor="w")
        self.dev_listbox = tk.Listbox(left, width=24, height=16, exportselection=False)
        self.dev_listbox.pack(fill="y", expand=True, pady=(4, 6))
        self.dev_listbox.bind("<<ListboxSelect>>", self._on_dev_select)

        lbtns = ttk.Frame(left)
        lbtns.pack(fill="x")
        ttk.Button(lbtns, text=t("btn_add_device"), command=self._add_device).pack(side="left", padx=(0, 4))
        ttk.Button(lbtns, text=t("btn_delete_device"), command=self._delete_device).pack(side="left")

        form = ttk.Frame(root)
        form.grid(row=0, column=1, sticky="nsew")
        form.columnconfigure(1, weight=1)

        self.dev_id_var = tk.StringVar()
        self.dev_name_var = tk.StringVar()
        self.dev_driver_var = tk.StringVar()
        self.dev_port_var = tk.StringVar()
        self.dev_baud_var = tk.StringVar()
        self.dev_io_timeout_var = tk.StringVar()
        self.dev_min_interval_var = tk.StringVar()
        self.dev_off_to_on_var = tk.StringVar()
        self.dev_max_ops_var = tk.StringVar()

        driver_choices = [d.driver_type for d in list_drivers(include_test=False)] or ["serial_ch340_4b"]
        fields = [
            (t("lbl_device_id"), ttk.Entry(form, textvariable=self.dev_id_var)),
            (t("lbl_device_name"), ttk.Entry(form, textvariable=self.dev_name_var)),
            (t("lbl_driver_type"), ttk.Combobox(form, textvariable=self.dev_driver_var, values=driver_choices, state="readonly")),
            (t("lbl_port"), ttk.Combobox(form, textvariable=self.dev_port_var, values=[])),
            (t("lbl_baud"), ttk.Entry(form, textvariable=self.dev_baud_var)),
            (t("lbl_io_timeout"), ttk.Entry(form, textvariable=self.dev_io_timeout_var)),
            (t("lbl_min_interval"), ttk.Entry(form, textvariable=self.dev_min_interval_var)),
            (t("lbl_off_to_on"), ttk.Entry(form, textvariable=self.dev_off_to_on_var)),
            (t("lbl_max_ops"), ttk.Entry(form, textvariable=self.dev_max_ops_var)),
        ]
        self.dev_port_combo = fields[3][1]
        for row_idx, (label, widget) in enumerate(fields):
            ttk.Label(form, text=label).grid(row=row_idx, column=0, sticky="w", pady=4, padx=(0, 8))
            widget.grid(row=row_idx, column=1, sticky="ew", pady=4)

        actions = ttk.Frame(form)
        actions.grid(row=len(fields), column=0, columnspan=2, sticky="w", pady=(12, 0))
        ttk.Button(actions, text=t("btn_save_device"), command=self._save_device).pack(side="left", padx=(0, 6))
        ttk.Button(actions, text=t("btn_set_active"), command=self._set_active_device).pack(side="left", padx=(0, 6))
        ttk.Button(actions, text=t("btn_test_device"), command=self._test_device).pack(side="left")

    def _refresh_devices_list(self) -> None:
        self.cfg = self.manager.get_config()
        devices = self.cfg.get("devices") or []
        active_id = self.cfg.get("active_device_id")
        self.dev_listbox.delete(0, tk.END)
        for dev in devices:
            mark = "* " if dev["id"] == active_id else "  "
            ep = (dev.get("options") or {}).get("port") or "--"
            self.dev_listbox.insert(tk.END, f"{mark}{dev['name']} ({ep})")
        try:
            candidates = self.manager.list_serial_candidates()
            self.dev_port_combo["values"] = candidates
        except Exception:
            pass
        if devices:
            self.selected_dev_idx = max(0, min(self.selected_dev_idx, len(devices) - 1))
            self.dev_listbox.selection_set(self.selected_dev_idx)
            self._load_device_into_form(devices[self.selected_dev_idx])

    def _load_device_into_form(self, dev: dict[str, Any]) -> None:
        opts = dev.get("options") or {}
        guard = dev.get("guard") or DEFAULT_DEVICE_GUARD
        self.dev_id_var.set(str(dev.get("id") or ""))
        self.dev_name_var.set(str(dev.get("name") or ""))
        self.dev_driver_var.set(str(dev.get("driver") or "serial_ch340_4b"))
        self.dev_port_var.set(str(opts.get("port") or ""))
        self.dev_baud_var.set(str(opts.get("baud", 9600)))
        self.dev_io_timeout_var.set(str(opts.get("io_timeout_s", 5.0)))
        self.dev_min_interval_var.set(str(guard.get("min_interval_s", 5.0)))
        self.dev_off_to_on_var.set(str(guard.get("off_to_on_min_s", 10.0)))
        self.dev_max_ops_var.set(str(guard.get("max_ops_in_window", 5)))

    def _on_dev_select(self, _evt: Any = None) -> None:
        sel = self.dev_listbox.curselection()
        if not sel:
            return
        idx = int(sel[0])
        devices = self.cfg.get("devices") or []
        if 0 <= idx < len(devices):
            self.selected_dev_idx = idx
            self._load_device_into_form(devices[idx])

    def _add_device(self) -> None:
        devices = self.cfg.setdefault("devices", [])
        n = len(devices) + 1
        new_dev = {
            "id": f"switch-{n}",
            "name": f"USB Switch {n}",
            "driver": "serial_ch340_4b",
            "options": dict(DEFAULT_SERIAL_OPTIONS),
            "guard": dict(DEFAULT_DEVICE_GUARD),
        }
        devices.append(new_dev)
        self.selected_dev_idx = len(devices) - 1
        self.on_config_saved(self.cfg)
        self._refresh_devices_list()
        self._set_status(t("msg_saved"))

    def _save_device(self) -> None:
        devices = self.cfg.get("devices") or []
        if not (0 <= self.selected_dev_idx < len(devices)):
            return
        try:
            baud = int(self.dev_baud_var.get().strip() or 9600)
            io_timeout = max(0.5, float(self.dev_io_timeout_var.get().strip() or 5.0))
            min_interval = max(0.0, float(self.dev_min_interval_var.get().strip() or 5.0))
            off_to_on = max(0.0, float(self.dev_off_to_on_var.get().strip() or 10.0))
            max_ops = max(0, int(self.dev_max_ops_var.get().strip() or 5))
        except ValueError as exc:
            messagebox.showerror(t("settings_title"), str(exc), parent=self.win)
            return
        old_id = devices[self.selected_dev_idx]["id"]
        new_id = self.dev_id_var.get().strip() or old_id
        devices[self.selected_dev_idx] = {
            "id": new_id,
            "name": self.dev_name_var.get().strip() or new_id,
            "driver": self.dev_driver_var.get().strip() or "serial_ch340_4b",
            "options": {
                "port": self.dev_port_var.get().strip(),
                "baud": baud,
                "read_wait_s": 0.25,
                "io_timeout_s": io_timeout,
            },
            "guard": {
                "min_interval_s": min_interval,
                "off_to_on_min_s": off_to_on,
                "window_s": 600.0,
                "max_ops_in_window": max_ops,
            },
        }
        if self.cfg.get("active_device_id") == old_id:
            self.cfg["active_device_id"] = new_id
        self.on_config_saved(self.cfg)
        self._refresh_devices_list()
        self._set_status(t("msg_saved"))

    def _delete_device(self) -> None:
        devices = self.cfg.get("devices") or []
        if len(devices) <= 1:
            self._set_status(t("msg_device_min_one"))
            return
        if 0 <= self.selected_dev_idx < len(devices):
            removed = devices.pop(self.selected_dev_idx)
            if self.cfg.get("active_device_id") == removed["id"]:
                self.cfg["active_device_id"] = devices[0]["id"]
            self.selected_dev_idx = max(0, self.selected_dev_idx - 1)
            self.on_config_saved(self.cfg)
            self._refresh_devices_list()
            self._set_status(t("msg_saved"))

    def _set_active_device(self) -> None:
        devices = self.cfg.get("devices") or []
        if 0 <= self.selected_dev_idx < len(devices):
            self.cfg["active_device_id"] = devices[self.selected_dev_idx]["id"]
            self.on_config_saved(self.cfg)
            self._refresh_devices_list()
            self._set_status(t("msg_saved"))

    def _test_device(self) -> None:
        devices = self.cfg.get("devices") or []
        if not (0 <= self.selected_dev_idx < len(devices)):
            return
        dev_id = devices[self.selected_dev_idx]["id"]
        self._set_status(f"Testing {dev_id}…")

        def _work() -> None:
            res = self.manager.execute("status", device_id=dev_id, refresh=True, source="gui")
            msg = f"{dev_id}: {res.get('state')}" if res.get("ok") else f"{dev_id}: {res.get('error')}"
            self._post_ui(lambda: self._set_status(msg))

        threading.Thread(target=_work, name="settings-test-device", daemon=True).start()

    # ---------------- Tab 2: MCP 服务与接入 ----------------

    def _build_mcp_tab(self) -> None:
        root = self.tab_mcp
        root.columnconfigure(1, weight=1)

        self.mcp_port_var = tk.StringVar()
        self.mcp_status_var = tk.StringVar()
        self.mcp_auth_var = tk.BooleanVar(value=False)
        self.mcp_token_mask_var = tk.StringVar()

        ttk.Label(root, text=t("lbl_mcp_listen")).grid(row=0, column=0, sticky="w", pady=5, padx=(0, 8))
        ttk.Label(root, text="127.0.0.1 (Loopback Only)").grid(row=0, column=1, sticky="w", pady=5)

        ttk.Label(root, text=t("lbl_mcp_port")).grid(row=1, column=0, sticky="w", pady=5, padx=(0, 8))
        ttk.Entry(root, textvariable=self.mcp_port_var, width=16).grid(row=1, column=1, sticky="w", pady=5)

        ttk.Label(root, text=t("lbl_mcp_status")).grid(row=2, column=0, sticky="w", pady=5, padx=(0, 8))
        ttk.Label(root, textvariable=self.mcp_status_var).grid(row=2, column=1, sticky="w", pady=5)

        ttk.Checkbutton(root, text=t("lbl_mcp_auth"), variable=self.mcp_auth_var).grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(8, 4)
        )

        ttk.Label(root, text=t("lbl_mcp_token")).grid(row=4, column=0, sticky="w", pady=4, padx=(0, 8))
        ttk.Label(root, textvariable=self.mcp_token_mask_var).grid(row=4, column=1, sticky="w", pady=4)

        tok_btns = ttk.Frame(root)
        tok_btns.grid(row=5, column=0, columnspan=2, sticky="w", pady=(6, 10))
        ttk.Button(tok_btns, text=t("btn_apply_mcp"), command=self._apply_mcp).pack(side="left", padx=(0, 6))
        ttk.Button(tok_btns, text=t("btn_gen_token"), command=self._gen_token).pack(side="left", padx=(0, 6))
        ttk.Button(tok_btns, text=t("btn_copy_token"), command=self._copy_token).pack(side="left", padx=(0, 6))
        ttk.Button(tok_btns, text=t("btn_clear_token"), command=self._clear_token).pack(side="left")

        ttk.Separator(root, orient="horizontal").grid(row=6, column=0, columnspan=2, sticky="ew", pady=10)

        copy_btns = ttk.Frame(root)
        copy_btns.grid(row=7, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Button(copy_btns, text=t("btn_copy_win_mcp"), command=self._copy_win_mcp_cfg).pack(side="left", padx=(0, 8))
        ttk.Button(copy_btns, text=t("btn_copy_vm_mcp"), command=self._copy_vm_mcp_cfg).pack(side="left", padx=(0, 8))
        ttk.Button(copy_btns, text=t("btn_open_docs"), command=self._open_docs_window).pack(side="left")

    def _refresh_mcp_view(self) -> None:
        mcp_cfg = self.cfg.get("mcp") or {}
        snap = self.mcp_server.status_snapshot()
        self.mcp_port_var.set(str(mcp_cfg.get("port", DEFAULT_MCP_PORT)))
        self.mcp_auth_var.set(bool(mcp_cfg.get("auth_enabled", False)))
        if snap.get("running"):
            self.mcp_status_var.set(f"{t('mcp_running')} — {snap['mcp_url']}")
        elif snap.get("last_error"):
            self.mcp_status_var.set(f"{t('mcp_conflict')}: {snap['last_error']}")
        else:
            self.mcp_status_var.set(t("mcp_stopped"))
        tok = self.token_store.load()
        self.mcp_token_mask_var.set("•••••••••••• (" + str(len(tok)) + " chars)" if tok else "(empty)")

    def _apply_mcp(self) -> None:
        try:
            port = int(self.mcp_port_var.get().strip())
            if not (1 <= port <= 65535):
                raise ValueError("port must be in 1..65535")
        except ValueError as exc:
            messagebox.showerror(t("settings_title"), str(exc), parent=self.win)
            return
        auth_enabled = bool(self.mcp_auth_var.get())
        old_port = int(self.mcp_server.status_snapshot().get("port") or DEFAULT_MCP_PORT)
        prev_online_keys = {
            item["key"] for item in (self.tunnel_manager.summary().get("items") or []) if item.get("connected")
        }

        # 先热重启 MCP 服务，确保绑定端口已切换后再保存配置并同步 tunnel_manager
        ok, msg = self.mcp_server.restart(port=port, auth_enabled=auth_enabled)
        if not ok:
            self._refresh_mcp_view()
            self._set_status(f"MCP error: {msg}")
            return

        self.cfg.setdefault("mcp", {})["port"] = port
        self.cfg["mcp"]["auth_enabled"] = auth_enabled
        self.on_config_saved(self.cfg)
        self._refresh_mcp_view()
        self._set_status(msg)

        # 若端口发生变化且存在已连接隧道，后台异步以新端口重建原在线隧道
        if port != old_port and prev_online_keys:
            targets_copy = copy.deepcopy(self.cfg.get("targets") or [])

            def _reconnect_tunnels() -> None:
                from tunnel_manager import target_key

                failed: list[str] = []
                for target in targets_copy:
                    if target_key(target) not in prev_online_keys:
                        continue
                    self.tunnel_manager.disconnect_target(target, stop_adopted=True)
                    rok, rdetail = self.tunnel_manager.connect_target(target)
                    if not rok:
                        failed.append(f"{target.get('name') or target.get('host')}: {rdetail}")
                note = msg if not failed else f"{msg} | tunnel reconnect: {'; '.join(failed)}"
                self._post_ui(lambda: (self._refresh_targets_list(), self._set_status(note)))

            threading.Thread(target=_reconnect_tunnels, name="settings-mcp-reconnect-tunnels", daemon=True).start()

    def _gen_token(self) -> None:
        self.token_store.generate()
        self._refresh_mcp_view()
        self._set_status(t("msg_saved"))

    def _copy_token(self) -> None:
        tok = self.token_store.load()
        if not tok:
            tok = self.token_store.generate()
            self._refresh_mcp_view()
        self._copy_text(tok)

    def _clear_token(self) -> None:
        self.token_store.clear()
        self._refresh_mcp_view()
        self._set_status(t("msg_saved"))

    def _copy_win_mcp_cfg(self) -> None:
        snap = self.mcp_server.status_snapshot()
        auth = bool((self.cfg.get("mcp") or {}).get("auth_enabled", False))
        snippet = build_mcp_client_snippet(snap["mcp_url"], auth_enabled=auth, token=self.token_store.load())
        self._copy_text(snippet)

    def _copy_vm_mcp_cfg(self) -> None:
        targets = self.cfg.get("targets") or []
        rport = int(targets[0].get("remote_port", DEFAULT_REMOTE_PORT)) if targets else DEFAULT_REMOTE_PORT
        auth = bool((self.cfg.get("mcp") or {}).get("auth_enabled", False))
        snippet = build_mcp_client_snippet(f"http://127.0.0.1:{rport}/mcp", auth_enabled=auth, token=self.token_store.load())
        self._copy_text(snippet)

    def _open_docs_window(self) -> None:
        lang = "en" if current_lang() == "en" else "zh"
        doc_path = self.docs_dir / lang / "setup.md"
        if not doc_path.is_file():
            doc_path = self.docs_dir / "zh" / "setup.md"
        content = doc_path.read_text(encoding="utf-8", errors="replace") if doc_path.is_file() else ""
        dlg = tk.Toplevel(self.win)
        dlg.title(t("docs_window_title"))
        dlg.geometry("720x520")
        txt = tk.Text(dlg, wrap="word", padx=12, pady=12)
        sb = ttk.Scrollbar(dlg, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        txt.pack(side="left", fill="both", expand=True)
        txt.insert("1.0", content)
        txt.configure(state="disabled")

    # ---------------- Tab 3: VM 隧道 ----------------

    def _build_tunnels_tab(self) -> None:
        root = self.tab_tunnels
        root.columnconfigure(1, weight=1)
        root.rowconfigure(0, weight=1)

        left = ttk.Frame(root)
        left.grid(row=0, column=0, sticky="nsw", padx=(0, 12))
        ttk.Label(left, text=t("lbl_target_list")).pack(anchor="w")
        self.target_listbox = tk.Listbox(left, width=24, height=15, exportselection=False)
        self.target_listbox.pack(fill="y", expand=True, pady=(4, 6))
        self.target_listbox.bind("<<ListboxSelect>>", self._on_target_select)

        lbtns = ttk.Frame(left)
        lbtns.pack(fill="x")
        ttk.Button(lbtns, text=t("btn_add_target"), command=self._add_target).pack(side="left", padx=(0, 4))
        ttk.Button(lbtns, text=t("btn_delete_target"), command=self._delete_target).pack(side="left")

        form = ttk.Frame(root)
        form.grid(row=0, column=1, sticky="nsew")
        form.columnconfigure(1, weight=1)

        self.t_name_var = tk.StringVar()
        self.t_user_var = tk.StringVar()
        self.t_host_var = tk.StringVar()
        self.t_ssh_port_var = tk.StringVar(value="22")
        self.t_remote_port_var = tk.StringVar(value=str(DEFAULT_REMOTE_PORT))
        self.t_key_var = tk.StringVar()
        self.t_enabled_var = tk.BooleanVar(value=True)

        rows = [
            (t("lbl_target_name"), ttk.Entry(form, textvariable=self.t_name_var)),
            (t("lbl_target_user"), ttk.Entry(form, textvariable=self.t_user_var)),
            (t("lbl_target_host"), ttk.Entry(form, textvariable=self.t_host_var)),
            (t("lbl_target_ssh_port"), ttk.Entry(form, textvariable=self.t_ssh_port_var)),
            (t("lbl_target_remote_port"), ttk.Entry(form, textvariable=self.t_remote_port_var)),
        ]
        for idx, (lbl, widget) in enumerate(rows):
            ttk.Label(form, text=lbl).grid(row=idx, column=0, sticky="w", pady=4, padx=(0, 8))
            widget.grid(row=idx, column=1, sticky="ew", pady=4)

        key_row = ttk.Frame(form)
        key_row.grid(row=len(rows), column=1, sticky="ew", pady=4)
        key_row.columnconfigure(0, weight=1)
        ttk.Label(form, text=t("lbl_target_key")).grid(row=len(rows), column=0, sticky="w", pady=4, padx=(0, 8))
        ttk.Entry(key_row, textvariable=self.t_key_var).grid(row=0, column=0, sticky="ew", padx=(0, 6))
        ttk.Button(key_row, text=t("btn_browse_key"), command=self._browse_key).grid(row=0, column=1)

        ttk.Checkbutton(form, text=t("lbl_target_enabled"), variable=self.t_enabled_var).grid(
            row=len(rows) + 1, column=0, columnspan=2, sticky="w", pady=(6, 4)
        )
        ttk.Label(form, text=t("lbl_key_passphrase_hint"), wraplength=430, foreground="#64748b").grid(
            row=len(rows) + 2, column=0, columnspan=2, sticky="w", pady=(2, 8)
        )

        actions = ttk.Frame(form)
        actions.grid(row=len(rows) + 3, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Button(actions, text=t("btn_save_target"), command=self._save_target).pack(side="left", padx=(0, 6))
        ttk.Button(actions, text=t("btn_connect_target"), command=self._connect_selected_target).pack(side="left", padx=(0, 6))
        ttk.Button(actions, text=t("btn_disconnect_target"), command=self._disconnect_selected_target).pack(side="left")

    def _refresh_targets_list(self) -> None:
        self.cfg = self.manager.get_config()
        targets = self.cfg.get("targets") or []
        summary = self.tunnel_manager.summary()
        state_by_idx = summary.get("items") or []
        self.target_listbox.delete(0, tk.END)
        for idx, item in enumerate(targets):
            online = state_by_idx[idx]["connected"] if idx < len(state_by_idx) else False
            badge = "[ON] " if online else "[--] "
            self.target_listbox.insert(tk.END, f"{badge}{item.get('name') or item.get('host')}")
        if targets:
            self.selected_target_idx = max(0, min(self.selected_target_idx, len(targets) - 1))
            self.target_listbox.selection_set(self.selected_target_idx)
            self._load_target_into_form(targets[self.selected_target_idx])
        else:
            for var in (self.t_name_var, self.t_user_var, self.t_host_var, self.t_key_var):
                var.set("")
            self.t_ssh_port_var.set("22")
            self.t_remote_port_var.set(str(DEFAULT_REMOTE_PORT))
            self.t_enabled_var.set(True)

    def _load_target_into_form(self, target: dict[str, Any]) -> None:
        self.t_name_var.set(str(target.get("name") or ""))
        self.t_user_var.set(str(target.get("user") or ""))
        self.t_host_var.set(str(target.get("host") or ""))
        self.t_ssh_port_var.set(str(target.get("port", 22)))
        self.t_remote_port_var.set(str(target.get("remote_port", DEFAULT_REMOTE_PORT)))
        self.t_key_var.set(str(target.get("key") or ""))
        self.t_enabled_var.set(bool(target.get("enabled", True)))

    def _on_target_select(self, _evt: Any = None) -> None:
        sel = self.target_listbox.curselection()
        if not sel:
            return
        idx = int(sel[0])
        targets = self.cfg.get("targets") or []
        if 0 <= idx < len(targets):
            self.selected_target_idx = idx
            self._load_target_into_form(targets[idx])

    def _browse_key(self) -> None:
        chosen = filedialog.askopenfilename(parent=self.win)
        if chosen:
            self.t_key_var.set(chosen)

    def _add_target(self) -> None:
        targets = self.cfg.setdefault("targets", [])
        n = len(targets) + 1
        targets.append(
            {
                "name": f"VM-{n}",
                "user": "",
                "host": "",
                "port": 22,
                "key": "",
                "remote_port": DEFAULT_REMOTE_PORT,
                "enabled": True,
            }
        )
        self.selected_target_idx = len(targets) - 1
        self.on_config_saved(self.cfg)
        self._refresh_targets_list()

    def _save_target(self) -> None:
        targets = self.cfg.get("targets") or []
        if not (0 <= self.selected_target_idx < len(targets)):
            return
        try:
            ssh_port = max(1, min(65535, int(self.t_ssh_port_var.get().strip() or 22)))
            remote_port = max(1, min(65535, int(self.t_remote_port_var.get().strip() or DEFAULT_REMOTE_PORT)))
        except ValueError as exc:
            messagebox.showerror(t("settings_title"), str(exc), parent=self.win)
            return
        targets[self.selected_target_idx] = {
            "name": self.t_name_var.get().strip() or f"VM-{self.selected_target_idx + 1}",
            "user": self.t_user_var.get().strip(),
            "host": self.t_host_var.get().strip(),
            "port": ssh_port,
            "key": self.t_key_var.get().strip(),
            "remote_port": remote_port,
            "enabled": bool(self.t_enabled_var.get()),
        }
        self.on_config_saved(self.cfg)
        self._refresh_targets_list()
        self._set_status(t("msg_saved"))

    def _delete_target(self) -> None:
        targets = self.cfg.get("targets") or []
        if 0 <= self.selected_target_idx < len(targets):
            removed = targets.pop(self.selected_target_idx)
            self.tunnel_manager.disconnect_target(removed, stop_adopted=False)
            self.selected_target_idx = max(0, self.selected_target_idx - 1)
            self.on_config_saved(self.cfg)
            self._refresh_targets_list()
            self._set_status(t("msg_saved"))

    def _connect_selected_target(self) -> None:
        targets = self.cfg.get("targets") or []
        if not (0 <= self.selected_target_idx < len(targets)):
            return
        target = copy.deepcopy(targets[self.selected_target_idx])
        self._set_status(f"Connecting {target.get('name')}…")

        def _work() -> None:
            ok, detail = self.tunnel_manager.connect_target(target)
            msg = t("msg_tunnel_connected", name=target.get("name")) if ok else t(
                "msg_tunnel_failed", name=target.get("name"), detail=detail
            )
            self._post_ui(lambda: (self._refresh_targets_list(), self._set_status(msg)))

        threading.Thread(target=_work, name="settings-connect-tunnel", daemon=True).start()

    def _disconnect_selected_target(self) -> None:
        targets = self.cfg.get("targets") or []
        if not (0 <= self.selected_target_idx < len(targets)):
            return
        target = copy.deepcopy(targets[self.selected_target_idx])

        def _work() -> None:
            self.tunnel_manager.disconnect_target(target, stop_adopted=True)
            msg = t("msg_tunnel_disconnected", name=target.get("name"))
            self._post_ui(lambda: (self._refresh_targets_list(), self._set_status(msg)))

        threading.Thread(target=_work, name="settings-disconnect-tunnel", daemon=True).start()

    # ---------------- Tab 4: 常规与更新 ----------------

    def _build_general_tab(self) -> None:
        root = self.tab_general
        root.columnconfigure(1, weight=1)

        self.lang_var = tk.StringVar(value=current_lang())
        self.autostart_var = tk.BooleanVar(value=False)
        self.auto_tunnels_var = tk.BooleanVar(value=False)
        self.quit_stop_tunnels_var = tk.BooleanVar(value=False)

        ttk.Label(root, text=t("lbl_language")).grid(row=0, column=0, sticky="w", pady=6, padx=(0, 12))
        lang_box = ttk.Combobox(root, textvariable=self.lang_var, values=["zh", "en"], state="readonly", width=12)
        lang_box.grid(row=0, column=1, sticky="w", pady=6)
        lang_box.bind("<<ComboboxSelected>>", self._on_lang_selected)

        ttk.Checkbutton(
            root, text=t("lbl_autostart"), variable=self.autostart_var, command=self._on_autostart_toggle
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=6)

        ttk.Checkbutton(
            root, text=t("lbl_start_tunnels_launch"), variable=self.auto_tunnels_var, command=self._save_general_flags
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=6)

        ttk.Checkbutton(
            root, text=t("lbl_quit_stop_tunnels"), variable=self.quit_stop_tunnels_var, command=self._save_general_flags
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=6)

        ttk.Separator(root, orient="horizontal").grid(row=4, column=0, columnspan=2, sticky="ew", pady=12)

        ttk.Label(root, text=t("lbl_version")).grid(row=5, column=0, sticky="w", pady=6, padx=(0, 12))
        ttk.Label(root, text=f"v{VERSION}").grid(row=5, column=1, sticky="w", pady=6)

        btns = ttk.Frame(root)
        btns.grid(row=6, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Button(btns, text=t("btn_check_update"), command=self.on_check_update).pack(side="left", padx=(0, 8))
        ttk.Button(btns, text=t("btn_download_update"), command=self.on_download_update).pack(side="left", padx=(0, 8))
        ttk.Button(btns, text=t("btn_open_logs"), command=self.on_open_logs).pack(side="left")

    def _refresh_general_view(self) -> None:
        self.lang_var.set(current_lang())
        try:
            self.autostart_var.set(bool(self.autostart_api.is_autostart_enabled()))
        except Exception:
            self.autostart_var.set(False)
        self.auto_tunnels_var.set(bool(self.cfg.get("start_tunnels_on_launch", False)))
        self.quit_stop_tunnels_var.set(bool(self.cfg.get("quit_stop_tunnels", False)))

    def _on_lang_selected(self, _evt: Any = None) -> None:
        chosen = self.lang_var.get()
        if chosen in ("zh", "en"):
            self.on_language_changed(chosen)

    def _on_autostart_toggle(self) -> None:
        try:
            self.autostart_api.set_autostart(bool(self.autostart_var.get()))
            self._set_status(t("msg_saved"))
        except Exception as exc:
            self._set_status(str(exc))

    def _save_general_flags(self) -> None:
        self.cfg["start_tunnels_on_launch"] = bool(self.auto_tunnels_var.get())
        self.cfg["quit_stop_tunnels"] = bool(self.quit_stop_tunnels_var.get())
        self.on_config_saved(self.cfg)
        self._set_status(t("msg_saved"))

    # ---------------- 自检钩子 ----------------

    def verify_widgets(self) -> list[str]:
        """逐页切换并校验四分页核心控件（供 --ui-check 断言）。"""
        errors: list[str] = []
        if len(self.notebook.tabs()) != 4:
            errors.append(f"expected 4 tabs, got {len(self.notebook.tabs())}")
        for idx in range(len(self.notebook.tabs())):
            try:
                self.notebook.select(idx)
                self.win.update_idletasks()
            except Exception as exc:
                errors.append(f"tab {idx} failed: {exc}")
        if self.dev_listbox.size() < 1:
            errors.append("devices listbox empty")
        if not self.mcp_port_var.get().strip():
            errors.append("mcp port empty")
        return errors
