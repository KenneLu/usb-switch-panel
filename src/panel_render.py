# -*- coding: utf-8 -*-
"""工业风快捷控制面板离屏渲染器（DPI 缩放同步热区、底图缓存、宽度截断、双语适配）。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from template.appconfig import VERSION as APP_VERSION
from template.i18n import t

# 逻辑像素尺寸基准（按系统 DPI scale 等比缩放）
BASE_W = 540
BASE_H = 590
PORT_MENU_ITEM_H = 34  # 唯一单源：渲染与点击命中共同使用

BG = (10, 14, 20)
PANEL = (12, 17, 25)
BORDER = (32, 42, 56)
GRID = (17, 23, 33)
CYAN = (0, 212, 255)
GREEN = (0, 200, 120)
RED = (239, 68, 68)
ORANGE = (245, 158, 11)
BLUE = (56, 189, 248)
GRAY = (148, 163, 184)
WHITE = (230, 237, 243)
DIM = (112, 128, 152)
DARK_TEXT = (203, 213, 225)
DISABLED = (71, 85, 105)

STATE_COLOR = {
    "on": GREEN,
    "off": GRAY,
    "unknown": ORANGE,
    "error": RED,
    "busy": BLUE,
}

# 4 字节协议指令中文/英文含义表（修正无反馈开帧为 A0 01 01 A2）
CMD_MEANING_KEY = {
    "A0 01 00 A1": "cmd_off_nofb",
    "A0 01 01 A2": "cmd_on_nofb",
    "A0 01 03 A4": "cmd_on_fb",
    "A0 01 02 A3": "cmd_off_fb",
    "A0 01 05 A6": "cmd_query",
    "A0 01 04 A5": "cmd_toggle",
}

# 逻辑热区坐标 (x1, y1, x2, y2)
LOGICAL_BUTTONS: dict[str, tuple[int, int, int, int]] = {
    "on": (28, 362, 186, 418),
    "off": (202, 362, 360, 418),
    "refresh": (376, 362, 512, 418),
    "port": (28, 430, 256, 472),
    "probe": (272, 430, 512, 472),
    "help": (28, 484, 256, 524),
    "settings": (272, 484, 512, 524),
}

_FONT_CACHE: dict[tuple[str, int], Any] = {}
_BG_CACHE: dict[tuple[int, int, int], Image.Image] = {}


def _fonts_dir() -> Path:
    windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot") or r"C:\Windows"
    return Path(windir) / "Fonts"


def has_non_ascii(text: str) -> bool:
    return any(ord(ch) > 127 for ch in (text or ""))


def select_font_kind(text: str, *, prefer_mono: bool = True, bold: bool = True) -> str:
    """为文本挑选安全字体：含中文或非 ASCII 字符时自动切换微软雅黑，绝不送入纯英文字体 consola。"""
    if prefer_mono and not has_non_ascii(text):
        return "mono_b" if bold else "mono"
    return "ui_b" if bold else "ui"


def _font(kind: str, px_size: int):
    size = max(8, int(round(px_size)))
    key = (kind, size)
    cached = _FONT_CACHE.get(key)
    if cached is not None:
        return cached
    fdir = _fonts_dir()
    candidates = {
        "mono": ("consola.ttf", "lucon.ttf", "cour.ttf"),
        "mono_b": ("consolab.ttf", "consola.ttf", "courbd.ttf"),
        "ui": ("msyh.ttc", "segoeui.ttf", "simhei.ttf", "arial.ttf"),
        "ui_b": ("msyhbd.ttc", "segoeuib.ttf", "msyh.ttc", "arialbd.ttf"),
    }.get(kind, ("msyh.ttc", "arial.ttf"))
    font = None
    for name in candidates:
        fp = fdir / name
        if fp.is_file():
            try:
                font = ImageFont.truetype(str(fp), size)
                break
            except OSError:
                continue
    if font is None:
        try:
            font = ImageFont.load_default(size=size)
        except TypeError:
            font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def clamp_scale(scale: float) -> float:
    try:
        val = float(scale)
    except (TypeError, ValueError):
        return 1.0
    return max(1.0, min(2.5, val))


def panel_size(scale: float = 1.0) -> tuple[int, int]:
    s = clamp_scale(scale)
    return int(round(BASE_W * s)), int(round(BASE_H * s))


def button_rect(name: str, scale: float = 1.0) -> tuple[int, int, int, int]:
    s = clamp_scale(scale)
    x1, y1, x2, y2 = LOGICAL_BUTTONS[name]
    return (
        int(round(x1 * s)),
        int(round(y1 * s)),
        int(round(x2 * s)),
        int(round(y2 * s)),
    )


def hit_test(x: int, y: int, scale: float = 1.0) -> str | None:
    """按当前 DPI 缩放同步命中按钮热区。"""
    for name in LOGICAL_BUTTONS:
        x1, y1, x2, y2 = button_rect(name, scale)
        if x1 <= x <= x2 and y1 <= y <= y2:
            return name
    return None


def port_menu_item_height(scale: float = 1.0) -> int:
    return max(24, int(round(PORT_MENU_ITEM_H * clamp_scale(scale))))


def port_menu_pad(scale: float = 1.0) -> int:
    return max(3, int(round(4 * clamp_scale(scale))))


def port_menu_hit_index(y: int, count: int, scale: float = 1.0) -> int:
    """使用与 render_port_menu 相同的唯一常量计算下拉菜单点击索引。"""
    if count <= 0:
        return -1
    pad = port_menu_pad(scale)
    ih = port_menu_item_height(scale)
    idx = (y - pad) // ih
    return idx if 0 <= idx < count else -1


def cmd_meaning(text: str) -> str:
    key = CMD_MEANING_KEY.get((text or "").strip().upper())
    return t(key) if key else ""


def rx_meaning(text: str) -> tuple[str, tuple[int, int, int]]:
    parts = (text or "").strip().upper().split()
    if len(parts) >= 4 and parts[0] == "A0" and parts[1] == "01":
        if parts[2] == "01":
            return t("rx_on"), GREEN
        if parts[2] == "00":
            return t("rx_off"), GRAY
    return "", DIM


def _tw(d: ImageDraw.ImageDraw, text: str, font: Any) -> int:
    if not text:
        return 0
    box = d.textbbox((0, 0), text, font=font)
    return int(box[2] - box[0])


def fit_text(d: ImageDraw.ImageDraw, text: str, font: Any, max_width: int) -> str:
    """按实际墨迹像素宽度截断文本并追加省略号，确保绝不越出目标区域。"""
    raw = str(text or "")
    if not raw or max_width <= 0:
        return ""
    if _tw(d, raw, font) <= max_width:
        return raw
    ellipsis = "…"
    ell_w = _tw(d, ellipsis, font)
    if ell_w >= max_width:
        return ellipsis
    lo, hi = 0, len(raw)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _tw(d, raw[:mid], font) + ell_w <= max_width:
            lo = mid
        else:
            hi = mid - 1
    return raw[:lo].rstrip() + ellipsis


def _center_text(d: ImageDraw.ImageDraw, cx: float, cy: float, text: str, font: Any, fill: tuple[int, int, int]) -> None:
    box = d.textbbox((0, 0), text, font=font)
    w = box[2] - box[0]
    h = box[3] - box[1]
    d.text((cx - w / 2 - box[0], cy - h / 2 - box[1]), text, font=font, fill=fill)


def _cached_bg(w: int, h: int, step: int) -> Image.Image:
    key = (w, h, step)
    cached = _BG_CACHE.get(key)
    if cached is not None:
        return cached.copy()
    img = Image.new("RGB", (w, h), BG)
    d = ImageDraw.Draw(img)
    for yy in range(0, h, step):
        for xx in range(0, w, step):
            d.point((xx, yy), fill=GRID)
    d.rectangle((0, 0, w - 1, h - 1), outline=BORDER)
    _BG_CACHE[key] = img
    return img.copy()


def _format_source(source: str) -> str:
    src = (source or "").strip()
    if not src:
        return "—"
    low = src.lower()
    if low == "gui":
        return t("source_gui")
    if low == "tray":
        return t("source_tray")
    if low == "startup":
        return t("source_startup")
    if low.startswith("mcp:"):
        caller = src[4:].strip()
        return f"MCP · {caller}" if caller else t("source_mcp")
    if low == "mcp":
        return t("source_mcp")
    return src


def _draw_button(
    d: ImageDraw.ImageDraw,
    rect: tuple[int, int, int, int],
    label: str,
    sub: str,
    fill: tuple[int, int, int],
    border: tuple[int, int, int],
    fg: tuple[int, int, int],
    sub_fg: tuple[int, int, int],
    font: Any,
    sub_font: Any,
    hovered: bool,
    scale: float,
) -> None:
    x1, y1, x2, y2 = rect
    if hovered:
        fill = tuple(min(c + 22, 255) for c in fill)
        border = tuple(min(c + 38, 255) for c in border)
    d.rectangle((x1, y1, x2, y2), fill=fill, outline=border, width=max(1, int(round(scale))))
    cx = (x1 + x2) / 2
    cy = (y1 + y2) / 2
    max_w = max(12, (x2 - x1) - int(round(14 * scale)))
    clipped = fit_text(d, label, font, max_w)
    if sub:
        clipped_sub = fit_text(d, sub, sub_font, max_w)
        _center_text(d, cx, cy - 9 * scale, clipped, font, fg)
        _center_text(d, cx, cy + 11 * scale, clipped_sub, sub_font, sub_fg)
    else:
        _center_text(d, cx, cy, clipped, font, fg)


def render_panel(
    *,
    status: str = "unknown",
    port: str = "",
    driver_name: str = "",
    device_name: str = "",
    last_rx: str = "—",
    last_cmd: str = "—",
    last_source: str = "",
    cooldown_s: float = 0.0,
    ops_used: int = 0,
    max_ops: int = 0,
    mcp_info: dict[str, Any] | None = None,
    tunnel_info: dict[str, Any] | None = None,
    message: str = "",
    notice: str = "",
    notice_level: str = "info",
    busy: bool = False,
    hover: str | None = None,
    scale: float = 1.0,
) -> Image.Image:
    """渲染主控制面板 PIL 图像（无副作用，绝不触碰托盘对象）。"""
    s = clamp_scale(scale)
    w, h = panel_size(s)
    px = lambda v: int(round(v * s))  # noqa: E731

    img = _cached_bg(w, h, max(8, px(14)))
    d = ImageDraw.Draw(img)

    # 1. 顶栏
    title = (device_name or "").strip() or t("default_switch_name")
    subtitle = t("panel_subtitle_serial") if "ch340" in (driver_name or "ch340").lower() else t("panel_subtitle_generic")

    chip_state = t(f"chip_{status}" if status in STATE_COLOR else "chip_unknown")
    chip_port = port or "--"
    f_chip_state = _font(select_font_kind(chip_state, prefer_mono=False, bold=True), 12 * s)
    f_chip_port = _font(select_font_kind(chip_port, prefer_mono=True, bold=True), 12 * s)
    pad_chip = px(10)
    w_state = _tw(d, chip_state, f_chip_state) + pad_chip * 2
    w_port = _tw(d, chip_port, f_chip_port) + pad_chip * 2
    x_state = w - px(28) - w_state
    x_port = x_state - px(8) - w_port
    chip_h = px(24)

    max_title_w = max(px(120), x_port - px(36))
    d.text((px(28), px(15)), fit_text(d, title, _font("ui_b", 18 * s), max_title_w), font=_font("ui_b", 18 * s), fill=WHITE)
    d.text((px(28), px(44)), fit_text(d, subtitle, _font("ui", 10 * s), w - px(56)), font=_font("ui", 10 * s), fill=DIM)

    # 状态徽章与端口徽章
    st_color = STATE_COLOR.get(status, ORANGE)
    d.rectangle((x_state, px(16), x_state + w_state, px(16) + chip_h), fill=PANEL, outline=st_color, width=max(1, px(1)))
    _center_text(d, x_state + w_state / 2, px(16) + chip_h / 2, chip_state, f_chip_state, st_color)
    d.rectangle((x_port, px(16), x_port + w_port, px(16) + chip_h), fill=PANEL, outline=CYAN, width=max(1, px(1)))
    _center_text(d, x_port + w_port / 2, px(16) + chip_h / 2, chip_port, f_chip_port, CYAN)

    d.line((px(28), px(68), w - px(28), px(68)), fill=BORDER, width=max(1, px(1)))

    # 2. 状态指示区（大 LED + 标题 + 副标题 + 宽度裁剪详情）
    led_box = (px(28), px(84), px(104), px(160))
    d.rectangle(led_box, fill=PANEL, outline=BORDER, width=max(1, px(1)))
    cx, cy = (led_box[0] + led_box[2]) // 2, (led_box[1] + led_box[3]) // 2
    r_out, r_in = px(22), px(13)
    d.ellipse((cx - r_out, cy - r_out, cx + r_out, cy + r_out), fill=(6, 10, 14), outline=st_color, width=max(1, px(2)))
    d.ellipse((cx - r_in, cy - r_in, cx + r_in, cy + r_in), fill=tuple(min(255, c + 12) for c in st_color))

    right_x = px(124)
    right_max_w = w - right_x - px(28)
    st_title = t(f"status_{status}" if status in STATE_COLOR else "status_unknown")
    st_sub = t(f"sub_{status}" if status in STATE_COLOR else "sub_unknown")
    d.text((right_x, px(80)), fit_text(d, st_title, _font("ui_b", 32 * s), right_max_w), font=_font("ui_b", 32 * s), fill=WHITE)
    d.text((right_x, px(124)), fit_text(d, st_sub, _font("ui_b", 13 * s), right_max_w), font=_font("ui_b", 13 * s), fill=st_color)

    desc_color = DIM
    if busy and message:
        desc_raw = message
        desc_color = BLUE
    elif notice:
        desc_raw = notice
        desc_color = RED if notice_level == "error" else (ORANGE if notice_level == "warn" else CYAN)
    elif status in ("error", "unknown") and message:
        desc_raw = message
        desc_color = RED if status == "error" else ORANGE
    elif status == "on":
        desc_raw = t("desc_on")
    elif status == "off":
        desc_raw = t("desc_off")
    else:
        desc_raw = message or t("desc_no_port")
    d.text((right_x, px(148)), fit_text(d, desc_raw, _font("ui", 11 * s), right_max_w), font=_font("ui", 11 * s), fill=desc_color)

    d.line((px(28), px(176), w - px(28), px(176)), fill=BORDER, width=max(1, px(1)))
    d.line((px(28), px(176), px(74), px(176)), fill=CYAN, width=max(1, px(2)))

    # 3. 信息区（6 行：驱动/端口、MCP 服务、VM 隧道、最近指令、最近反馈、来源/冷却）
    mcp = mcp_info or {}
    if mcp.get("running"):
        mcp_val = f"127.0.0.1:{mcp.get('port', 23380)}"
        mcp_note, mcp_note_c = t("mcp_running"), GREEN
    elif mcp.get("last_error"):
        mcp_val = f"127.0.0.1:{mcp.get('port', 23380)}"
        mcp_note, mcp_note_c = t("mcp_conflict"), RED
    else:
        mcp_val = f"127.0.0.1:{mcp.get('port', 23380)}"
        mcp_note, mcp_note_c = t("mcp_stopped"), DIM

    tun = tunnel_info or {}
    t_total = int(tun.get("total", 0))
    t_online = int(tun.get("online", 0))
    tun_val = f"{t_online}/{t_total}"
    if t_total <= 0:
        tun_c, tun_note, tun_note_c = DIM, t("tunnel_none"), DIM
    elif t_online > 0:
        tun_c, tun_note, tun_note_c = DARK_TEXT, t("menu_tunnel_online"), GREEN
    else:
        tun_c, tun_note, tun_note_c = DARK_TEXT, t("menu_tunnel_offline"), ORANGE

    src_text = _format_source(last_source)
    if cooldown_s > 0.05:
        cd_text, cd_c = t("cooldown_wait", sec=cooldown_s), ORANGE
    elif max_ops > 0 and ops_used >= max_ops:
        cd_text, cd_c = t("mcp_quota_full", used=ops_used, limit=max_ops), ORANGE
    else:
        cd_text, cd_c = t("cooldown_ready"), GREEN

    rx_note, rx_color = rx_meaning(last_rx)
    drv_label = driver_name or t("driver_serial_ch340_4b")
    rows = [
        (t("row_driver_port"), f"{port or '--'}", CYAN, drv_label, DIM),
        (t("row_mcp"), mcp_val, DARK_TEXT, mcp_note, mcp_note_c),
        (t("row_tunnels"), tun_val, tun_c, tun_note, tun_note_c),
        (t("row_last_cmd"), last_cmd or "—", DARK_TEXT, cmd_meaning(last_cmd), CYAN),
        (t("row_last_rx"), last_rx or "—", DARK_TEXT, rx_note, rx_color),
        (t("row_source"), src_text, DARK_TEXT, cd_text, cd_c),
    ]

    f_lbl = _font("ui", 11 * s)
    f_note = _font("ui", 11 * s)
    ry = px(190)
    row_step = px(26)
    val_x = px(150)
    right_edge = w - px(28)

    for label, value, val_c, note, note_c in rows:
        d.text((px(30), ry), fit_text(d, label, f_lbl, px(114)), font=f_lbl, fill=(150, 165, 185))
        note_w = 0
        if note:
            clipped_note = fit_text(d, note, f_note, px(185))
            note_w = _tw(d, clipped_note, f_note) + px(12)
            d.text((right_edge, ry), clipped_note, font=f_note, fill=note_c, anchor="ra")
        avail_val_w = max(px(60), right_edge - val_x - note_w)
        val_kind = select_font_kind(value, prefer_mono=True, bold=True)
        val_font = _font(val_kind, (13 if val_kind.startswith("mono") else 12) * s)
        d.text((val_x, ry - px(1)), fit_text(d, value, val_font, avail_val_w), font=val_font, fill=val_c)
        ry += row_step

    # 4. 主动作三键
    disabled = bool(busy)
    _draw_button(
        d, button_rect("on", s), t("btn_on"), t("btn_on_sub"),
        (0, 128, 78) if not disabled else (22, 40, 34),
        (0, 200, 120) if not disabled else DISABLED,
        WHITE if not disabled else DIM, (222, 255, 238),
        _font("ui_b", 19 * s), _font("ui", 9 * s),
        hover == "on" and not disabled, s,
    )
    _draw_button(
        d, button_rect("off", s), t("btn_off"), t("btn_off_sub"),
        (32, 40, 52) if not disabled else (24, 28, 36),
        (71, 85, 105) if not disabled else DISABLED,
        DARK_TEXT if not disabled else DIM, (170, 185, 205),
        _font("ui_b", 19 * s), _font("ui", 9 * s),
        hover == "off" and not disabled, s,
    )
    _draw_button(
        d, button_rect("refresh", s), t("btn_refresh"), t("btn_refresh_sub"),
        (2, 98, 150) if not disabled else (20, 31, 44),
        (56, 189, 248) if not disabled else DISABLED,
        WHITE if not disabled else DIM, (210, 235, 255),
        _font("ui_b", 15 * s), _font("ui", 9 * s),
        hover == "refresh" and not disabled, s,
    )

    # 5. 辅助行 1：端口下拉 + 主动指令探测
    p_rect = button_rect("port", s)
    p_hover = hover == "port" and not disabled
    d.rectangle(
        p_rect,
        fill=(18, 32, 48) if p_hover else PANEL,
        outline=DISABLED if disabled else BLUE,
        width=max(1, px(1)),
    )
    p_raw = port or t("btn_select_port")
    p_font_kind = select_font_kind(p_raw, prefer_mono=True, bold=True)
    p_font = _font(p_font_kind, (13 if p_font_kind.startswith("mono") else 12) * s)
    p_text = fit_text(d, p_raw, p_font, (p_rect[2] - p_rect[0]) - px(42))
    d.text((p_rect[0] + px(14), (p_rect[1] + p_rect[3]) // 2), p_text, font=p_font,
           fill=DIM if disabled else CYAN, anchor="lm")
    d.text((p_rect[2] - px(14), (p_rect[1] + p_rect[3]) // 2), "▾", font=_font("mono", 14 * s),
           fill=DIM if disabled else CYAN, anchor="rm")

    _draw_button(
        d, button_rect("probe", s), t("btn_probe"), "",
        PANEL, DISABLED if disabled else BLUE,
        DIM if disabled else CYAN, DIM,
        _font("ui", 13 * s), _font("ui", 9 * s),
        hover == "probe" and not disabled, s,
    )

    # 6. 辅助行 2：帮助 + 设置（左右对称）
    _draw_button(
        d, button_rect("help", s), t("btn_help"), "",
        PANEL, BORDER, WHITE, DIM,
        _font("ui", 12 * s), _font("ui", 9 * s),
        hover == "help", s,
    )
    _draw_button(
        d, button_rect("settings", s), t("btn_settings"), "",
        PANEL, BORDER, WHITE, DIM,
        _font("ui", 12 * s), _font("ui", 9 * s),
        hover == "settings", s,
    )

    # 7. 底栏
    d.line((px(28), px(546), w - px(28), px(546)), fill=BORDER, width=max(1, px(1)))
    d.text((px(28), px(558)), f"v{APP_VERSION}", font=_font("mono", 10 * s), fill=DIM)
    d.text((w - px(28), px(558)), fit_text(d, t("footer_hint"), _font("ui", 10 * s), w - px(130)),
           font=_font("ui", 10 * s), fill=DIM, anchor="ra")
    return img


def render_port_menu(
    ports: list[str],
    current: str,
    *,
    scale: float = 1.0,
    hover_idx: int = -1,
) -> Image.Image:
    """渲染端口下拉菜单图像（行高严格引用唯一常量 PORT_MENU_ITEM_H）。"""
    s = clamp_scale(scale)
    ih = port_menu_item_height(s)
    pad = port_menu_pad(s)
    w = int(round(228 * s))
    h = max(1, len(ports)) * ih + pad * 2

    img = Image.new("RGB", (w, h), PANEL)
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, w - 1, h - 1), outline=BLUE, width=max(1, int(round(s))))
    for idx, p in enumerate(ports):
        y = pad + idx * ih
        is_cur = p == current
        is_hov = idx == hover_idx
        if is_hov:
            d.rectangle((1, y, w - 2, y + ih - 1), fill=(26, 52, 78))
        elif is_cur:
            d.rectangle((1, y, w - 2, y + ih - 1), fill=(14, 32, 50))
        prefix = "● " if is_cur else "   "
        item_font = _font(select_font_kind(p, prefer_mono=True, bold=True), 13 * s)
        txt = fit_text(d, prefix + p, item_font, w - int(round(24 * s)))
        d.text((int(round(12 * s)), y + ih // 2), txt, font=item_font,
               fill=CYAN if (is_cur or is_hov) else DARK_TEXT, anchor="lm")

    if not ports:
        _center_text(d, w / 2, h / 2, fit_text(d, t("port_menu_empty"), _font("ui", 11 * s), w - 16), _font("ui", 11 * s), DIM)
    return img
