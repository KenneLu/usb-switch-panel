# -*- coding: utf-8 -*-
"""图标几何居中、边距对称与隧道角标零重叠单元测试。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(TESTS_DIR), str(SRC)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _cleanup  # noqa: E402
from template.icons import icons as icon_builder  # noqa: E402
from icon_pipeline import (  # noqa: E402
    BASE,
    INNER_CROP_BOX,
    STATUS_KEYS,
    TUNNEL_DOT_FILL,
    make_state_icon,
)


def _inside_frame_interior(x: int, y: int) -> bool:
    """判断像素是否严格位于外圆角框 (8,8,248,248) 线宽 8 的内部安全区（排除四角圆弧白边）。"""
    # 内区裁剪 [22, 234] 先排除四条直边白框；再排除四角圆弧白边（圆角半径 54，内弧半径 46，留 2px 抗锯齿余量取 44）
    x0, y0, x1, y1 = INNER_CROP_BOX
    if not (x0 <= x < x1 and y0 <= y < y1):
        return False
    r_inner = 44
    for cx, cy in ((62, 62), (194, 62), (62, 194), (194, 194)):
        if ((x < 62 and cx == 62) or (x > 194 and cx == 194)) and ((y < 62 and cy == 62) or (y > 194 and cy == 194)):
            if (x - cx) ** 2 + (y - cy) ** 2 > r_inner ** 2:
                return False
    return True


def _white_pixels(img, crop_box):
    """在指定内区裁剪框内收集白色前景像素坐标（排除外框直边与四角圆弧白边防止误导居中）。"""
    x0, y0, x1, y1 = crop_box
    px = img.load()
    pts = []
    for y in range(y0, y1):
        for x in range(x0, x1):
            if not _inside_frame_interior(x, y):
                continue
            r, g, b, a = px[x, y]
            if a > 200 and r > 235 and g > 235 and b > 235:
                pts.append((x, y))
    return pts


def _yellow_pixels(img):
    px = img.load()
    pts = set()
    tr, tg, tb, _ = TUNNEL_DOT_FILL
    for y in range(img.height):
        for x in range(img.width):
            r, g, b, a = px[x, y]
            if a > 200 and abs(r - tr) <= 25 and abs(g - tg) <= 25 and abs(b - tb) <= 25:
                pts.add((x, y))
    return pts


class TestIcons(unittest.TestCase):
    def test_inner_foreground_centered_and_balanced_margins(self) -> None:
        inner_frame_left, inner_frame_top = 16, 16
        inner_frame_right, inner_frame_bottom = 240, 240
        for st in STATUS_KEYS:
            img = make_state_icon(st, tunnel=False, size=BASE)
            pts = _white_pixels(img, INNER_CROP_BOX)
            self.assertTrue(pts, f"no white foreground pixels in state={st}")
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            min_x, max_x = min(xs), max(xs)
            min_y, max_y = min(ys), max(ys)
            cx = (min_x + max_x) / 2.0
            cy = (min_y + max_y) / 2.0
            self.assertLessEqual(abs(cx - 128.0), 6.0, f"state={st} horizontal drift cx={cx}")
            self.assertLessEqual(abs(cy - 128.0), 6.0, f"state={st} vertical drift cy={cy}")
            # 四边距离外白框内缘（16..240）均 >= 14px，绝不碰撞或融合白边
            self.assertGreaterEqual(min_x - inner_frame_left, 14, f"state={st} left margin too small: {min_x}")
            self.assertGreaterEqual(inner_frame_right - max_x, 14, f"state={st} right margin too small: {max_x}")
            self.assertGreaterEqual(min_y - inner_frame_top, 14, f"state={st} top margin too small: {min_y}")
            self.assertGreaterEqual(inner_frame_bottom - max_y, 14, f"state={st} bottom margin too small: {max_y}")

    def test_tunnel_badge_present_and_zero_overlap_with_usb_foreground(self) -> None:
        for st in STATUS_KEYS:
            plain = make_state_icon(st, tunnel=False, size=BASE)
            tun = make_state_icon(st, tunnel=True, size=BASE)
            plain_fg = set(_white_pixels(plain, INNER_CROP_BOX))
            yellow = _yellow_pixels(tun)
            self.assertGreater(len(yellow), 1500, f"state={st}_tunnel missing yellow badge")
            # 隧道黄点及白描边增量区与无角标态的前景白色主体像素零重叠
            overlap = plain_fg & yellow
            self.assertEqual(len(overlap), 0, f"state={st}_tunnel badge overlaps foreground by {len(overlap)} px")

            # 进一步验证隧道角标整体（黄点 + 白色描边）也不覆盖无角标态的任何白色主体像素
            plain_px = plain.load()
            tun_px = tun.load()
            changed_on_fg = [
                (x, y) for (x, y) in plain_fg
                if plain_px[x, y] != tun_px[x, y]
            ]
            self.assertEqual(len(changed_on_fg), 0, f"state={st}_tunnel changed {len(changed_on_fg)} foreground pixels")

    def test_make_icons_and_state_frames_complete(self) -> None:
        with _cleanup.scratch("icons-build") as td:
            tray_ico, taskbar_ico = icon_builder.make_icons(td)
            self.assertTrue(Path(tray_ico).is_file())
            self.assertTrue(Path(taskbar_ico).is_file())
            states = icon_builder.make_state_icons(td)
            expected_keys = {"default"} | set(STATUS_KEYS) | {f"{s}_tunnel" for s in STATUS_KEYS}
            self.assertEqual(set(states.keys()), expected_keys)
            for key, files in states.items():
                self.assertEqual(len(files), 5, f"state={key} expected 5 sizes")
                for fp in files:
                    self.assertTrue(Path(fp).is_file())
            # 16px/64px 隧道在线帧：背景底色必须与无角标态一致（防止状态闭包误传退化为橙底），且 16px 亮黄像素 >= 10 px
            from PIL import Image
            from icon_pipeline import STATUS_COLORS
            for st in STATUS_KEYS:
                p16 = Path(td) / "resources" / "icons" / f"{st}_tunnel" / "16.png"
                p64 = Path(td) / "resources" / "icons" / f"{st}_tunnel" / "64.png"
                with Image.open(p16) as im16:
                    self.assertGreaterEqual(
                        len(_yellow_pixels(im16)),
                        10,
                        f"16px {st}_tunnel badge too weak ({len(_yellow_pixels(im16))} px)",
                    )
                with Image.open(p64) as im64:
                    # 左上角内部区域 (10, 10) 必须是对应状态的底色
                    r, g, b, a = im64.getpixel((10, 10))
                    er, eg, eb = STATUS_COLORS[st]
                    self.assertGreater(a, 240)
                    self.assertLessEqual(abs(r - er) + abs(g - eg) + abs(b - eb), 15, f"{st}_tunnel bg color mismatch: {(r, g, b)} vs {(er, eg, eb)}")


if __name__ == "__main__":
    unittest.main()
