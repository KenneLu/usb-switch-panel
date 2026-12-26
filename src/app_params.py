# -*- coding: utf-8 -*-
"""usb-switch-panel 工具参数卡（覆盖 template.appconfig 全部 11 项差异参数）。

VERSION 是全仓唯一版本号事实源，由构建脚本、发布脚本、CI 与运行期统一读取。
"""
from __future__ import annotations

import icon_pipeline as _ip

APP_ID = "usb-switch-panel"
APP_NAME = "USB 开关面板"
VERSION = "1.0.1"

REPO_OWNER = "KenneLu"
REPO_NAME = "usb-switch-panel"
EXE_NAME = "usb-switch-panel.exe"

AUTOSTART_KEY = APP_ID
AUTOSTART_TARGET = "runtime"

ICON_DRAW = _ip.make_taskbar_icon
ICON_ASSET = None
ICON_STATE_ARTISTS = _ip.build_state_artists()
