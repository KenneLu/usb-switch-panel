# -*- coding: utf-8 -*-
"""图标几何渲染管线：构建期生成双 .ico 与分层状态贴图，运行期零绘制加载。

画布固定 256x256，圆角外框 (8, 8, 248, 248) 线宽 8（内缘 [16, 240]，中心 (128, 128)）：
  * 左侧拨杆槽 x=[44, 98], y=[56, 200]（中心 y=128），滑块与槽内壁保持清晰间隙；
  * 右侧 USB 三叉戟竖干 cx=166，顶箭头 y=52、底圆底 y=208、左实心圆外缘 x=118、右方块止于 x=212；
  * 合并内区包围盒 x=[44, 212]（水平中心 128.0）、y=[52, 208]（垂直中心 130.0），四边距内框 >= 28px；
  * 隧道在线角标复用 `template.icons.draw_tunnel_badge` / `tunnel_badge_artist`：
    在 16px–64px 目标分辨率原生叠加全家桶统一亮黄白边角标，确保小图清晰锐利且 256px 零重叠。
"""
from __future__ import annotations

from typing import Callable

from PIL import Image, ImageDraw
from template.icons import TUNNEL_BADGE_FILL, draw_tunnel_badge, tunnel_badge_artist

BASE = 256

STATUS_COLORS: dict[str, tuple[int, int, int]] = {
    "on": (34, 197, 94),        # 绿：已开启
    "off": (100, 116, 139),     # 灰蓝：已关闭
    "unknown": (245, 158, 11),  # 橙：状态未知
    "error": (239, 68, 68),     # 红：错误 / 离线
    "busy": (59, 130, 246),     # 蓝：通信中 / 冷却中
}

STATUS_KEYS = ("on", "off", "unknown", "error", "busy")

WHITE = (255, 255, 255, 255)
FRAME_WHITE = (255, 255, 255, 232)
TUNNEL_DOT_FILL = TUNNEL_BADGE_FILL  # #F5C211 全家桶统一高对比黄点

# 内区安全坐标（便于单测与维护查阅）
INNER_CROP_BOX = (22, 22, 234, 234)


def _darken(rgb: tuple[int, int, int], factor: float = 0.62) -> tuple[int, int, int, int]:
    return (
        max(0, int(rgb[0] * factor)),
        max(0, int(rgb[1] * factor)),
        max(0, int(rgb[2] * factor)),
        255,
    )


def make_state_icon(status: str = "on", tunnel: bool = False, size: int = BASE) -> Image.Image:
    """绘制单帧状态图标（主体 256 逻辑画布 LANCZOS 缩放至目标尺寸，再按目标分辨率原生叠统一隧道角标）。"""
    color = STATUS_COLORS.get(status, STATUS_COLORS["unknown"])
    img = Image.new("RGBA", (BASE, BASE), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # 1. 圆角方形底板与白描边（16px 小图显示面积更饱满）
    d.rounded_rectangle(
        (8, 8, BASE - 8, BASE - 8),
        radius=54,
        fill=(*color, 255),
        outline=FRAME_WHITE,
        width=8,
    )

    # 2. 左侧拨杆开关：槽体 x=[44, 98], y=[56, 200]（线宽 12，内腔 x=[56, 86], y=[68, 188]）
    slot_fill = _darken(color, 0.58)
    d.rounded_rectangle(
        (44, 56, 98, 200),
        radius=27,
        fill=slot_fill,
        outline=WHITE,
        width=12,
    )

    # 滑块：宽 20 (x=[61, 81])、高 44，与槽内壁四边留 >=5px 清晰间隙
    if status == "on":
        knob_top = 139
    elif status == "off":
        knob_top = 73
    else:
        knob_top = 106
    d.rounded_rectangle(
        (61, knob_top, 81, knob_top + 44),
        radius=10,
        fill=WHITE,
    )

    # 3. 右侧 USB 三叉戟：竖干 cx=166，整体 x=[118, 212], y=[52, 208]
    cx = 166
    # 竖干与顶部箭头
    d.line((cx, 80, cx, 194), fill=WHITE, width=14)
    d.polygon([(cx, 52), (cx - 22, 84), (cx + 22, 84)], fill=WHITE)

    # 左分支 + 实心白圆（外缘 x=118，距拨杆右缘 98 留 20px，16px 缩放无空心噪点）
    d.line((cx, 146, 132, 112), fill=WHITE, width=12)
    d.ellipse((118, 95, 144, 121), fill=WHITE)

    # 右分支 + 实心白方块（右缘 x=212，距外白框内缘 240 留 28px）
    d.line((cx, 162, 198, 130), fill=WHITE, width=12)
    d.rectangle((186, 114, 212, 140), fill=WHITE)

    # 底部圆点（底缘 y=208）
    d.ellipse((cx - 14, 180, cx + 14, 208), fill=WHITE)

    if size != BASE:
        img = img.resize((size, size), Image.LANCZOS)

    # 4. 隧道在线角标：复用 template.icons.draw_tunnel_badge 按当前分辨率原生叠绘
    if tunnel:
        img = draw_tunnel_badge(img)
    return img


def make_taskbar_icon(size: int = BASE) -> Image.Image:
    """应用默认与任务栏图标（开启态绿底、无角标，视觉最清晰）。"""
    return make_state_icon("on", tunnel=False, size=size)


def _make_plain_artist(status: str) -> Callable[[Image.Image], Image.Image]:
    def _artist(_base: Image.Image) -> Image.Image:
        return make_state_icon(status, tunnel=False, size=BASE)

    return _artist


def build_state_artists() -> dict[str, Callable[..., Image.Image]]:
    """构造供 template.icons 消费的全套 10 态绘制器字典（隧道态走 2 参尺寸感知 `tunnel_badge_artist`）。"""
    artists: dict[str, Callable[..., Image.Image]] = {}
    for st in STATUS_KEYS:
        plain = _make_plain_artist(st)
        artists[st] = plain
        artists[f"{st}_tunnel"] = tunnel_badge_artist(plain)
    return artists
