# -*- coding: utf-8 -*-
"""图像标注：点击位置鼠标标识 + 点击顺序编号 + 左下角快捷键徽标。"""
import math
import os
import re

from PIL import Image, ImageDraw, ImageFont

from . import keycap, resample

RED = (231, 76, 60)
DARK = (30, 32, 36)
HOTKEY_BG = (222, 82, 34)     # 左下角快捷键徽标底色：橙色偏红

# 鼠标标识样式（设置里可切换；对应 main_window 的下拉框顺序）
MARKER_STYLES = [
    ("pointer", "点 + 引线 + 序号"),
    ("cursor", "鼠标箭头"),
    ("cursor_ring", "箭头 + 光圈"),
    ("ring", "圆圈编号"),
    ("crosshair", "十字准星"),
    ("dot", "实心圆点"),
    ("custom", "自定义图片"),
]
# 这些样式自己就在点击处画一个实心小点，编号锚点不必再叠一层
_SELF_DOT_STYLES = {"pointer", "dot"}

# 默认用「点 + 引线 + 序号」：点击点只画一个小圆点，编号顺着引线挪到旁边，
# 不再拿箭头和数字去盖被点的图标/菜单项。
DEFAULT_STYLE = "pointer"
DEFAULT_SIZE = 72          # 100% 缩放下的标识高度（像素）
SIZE_RANGE = (32, 160)

_FONT_CACHE = {}
_CUSTOM_CACHE = {}
_TAG_CACHE = {}
# 点击键名（v2.11.4）：右键/中键在点击点旁画小签；左键不画保持干净
_BTN_LABELS = {k: v for k, v in keycap.MOUSE_LABELS.items()
               if k != "left"}    # 左键不画签，画面保持干净
# v2.11.6：不同鼠标键用不同颜色标识（点 / 引线 / 编号 / 键名签 / 录屏点击环）
# 紫、青蓝与默认主题红区分明显，在浅色和深色界面上都看得清。
BTN_COLORS = {"right": "#8e44ad", "middle": "#1687c4"}


def btn_color(btn, default=RED):
    """按键名取标识颜色；左键/未知沿用主题色。"""
    return BTN_COLORS.get(str(btn or "left"), default)


def _font(size, bold=False):
    key = (size, bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    candidates = [
        ("C:/Windows/Fonts/msyhbd.ttc" if bold else "C:/Windows/Fonts/msyh.ttc", 0),
        ("C:/Windows/Fonts/simhei.ttf", 0),
        ("C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf", 0),
    ]
    f = ImageFont.load_default()
    for path, sub in candidates:
        if path and __import__("os").path.isfile(path):
            try:
                f = ImageFont.truetype(path, size, index=sub)
                break
            except Exception:
                continue
    _FONT_CACHE[key] = f
    return f


def _rgba(color, alpha):
    """color 支持 '#rrggbb' 字符串或 (r,g,b) 元组。"""
    if isinstance(color, str):
        color = tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
    return tuple(color) + (alpha,)


# ==================================================================
# 鼠标标识图形
# ==================================================================
# 经典箭头光标轮廓（归一化坐标，尖端在 0,0，整体高约 0.95）
_CURSOR = [(0.00, 0.00), (0.00, 0.78), (0.17, 0.62), (0.29, 0.95),
           (0.42, 0.89), (0.30, 0.57), (0.52, 0.57)]


def _cursor_points(x, y, h):
    return [(x + px * h, y + py * h) for px, py in _CURSOR]


def _load_custom(path):
    """读取自定义标识图片（带缓存）。"""
    if not path or not os.path.isfile(path):
        return None
    key = (path, os.path.getmtime(path))
    if key in _CUSTOM_CACHE:
        return _CUSTOM_CACHE[key]
    try:
        im = Image.open(path).convert("RGBA")
    except Exception:
        im = None
    _CUSTOM_CACHE[key] = im
    return im


def _paste_rgba(base, im, x, y):
    """把 RGBA 图贴到 base 上（自动裁剪越界部分）。"""
    x, y = int(x), int(y)
    sx0 = max(0, -x)
    sy0 = max(0, -y)
    if sx0 >= im.width or sy0 >= im.height:
        return
    crop = im.crop((sx0, sy0, im.width, im.height))
    dx, dy = max(0, x), max(0, y)
    if dx >= base.width or dy >= base.height:
        return
    crop = crop.crop((0, 0, min(crop.width, base.width - dx),
                      min(crop.height, base.height - dy)))
    base.alpha_composite(crop, (dx, dy))


def _badge(d, W, H, cx, cy, n, s, color, k=1.0):
    """编号小圆标：白底描边 + 主题色实心 + 白色数字。

    v2.12：白描边宽度也必须按超采样倍数放大，否则 k 提高后描边反而变细，
    圆和数字看起来「发虚」。
    """
    r = max(9.0, s * 0.26)
    pad = 2.5 * float(k or 1.0)
    cx = min(max(cx, r + 2), W - r - 2)
    cy = min(max(cy, r + 2), H - r - 2)
    d.ellipse([cx - r - pad, cy - r - pad, cx + r + pad, cy + r + pad],
              fill=(255, 255, 255, 235))
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=_rgba(color, 245))
    text = str(n)
    f = _font(max(11, int(r * (1.25 if n < 100 else 1.0))), bold=True)
    bbox = d.textbbox((0, 0), text, font=f)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    d.text((cx - tw / 2 - bbox[0], cy - th / 2 - bbox[1]),
           text, font=f, fill=(255, 255, 255, 255))


def _draw_marker(d, overlay, W, H, x, y, n, style, s, color, custom,
                 off=(0, 0), gsize=None, k=1.0,
                 badge_xy=None, leader=False, draw_mark=True, draw_badge=True,
                 dot_only=False):
    """在 (x, y) 画一个鼠标标识 + 该点击的顺序编号。

    - x, y / W, H 都是 overlay 自己的坐标系；
    - off：overlay 左上角在整张图里的位置；gsize：整图尺寸。
      编号圆标要夹在**整图**范围内，不能跑到画面外（超采样瓦片靠这两个参数换算）；
    - k：超采样倍数（坐标都已放大过，换算回整图时要除回去）；
    - badge_xy：编号圆标的落点（overlay 坐标）。默认 None = 按样式贴在本标识旁边；
      传进来就是防重叠算过的位置。**引线现在是无条件画的**（只要编号离点击点够远），
      不再依赖 leader —— 用户要求每一次点击的编号都带「点＋引线」；
      leader 参数保留只为兼容老调用；
    - draw_mark / draw_badge：拆成两层画（标识+引线一层、编号一层），
      这样编号永远压在引线之上，不会被后画的引线划花。
    """
    gw, gh = gsize or (W, H)
    lw = max(2, int(round(s * 0.075)))

    # ---- 每一次点击都要有「点 + 引线」（硬规则）----
    # 不管什么样式、是不是同一小片区域里的重复点击，编号都必须一眼看出"点在哪"。
    # 引线：编号被挪开（防重叠 / 靠边翻转）才画，否则长度接近 0 画出来就是个头；
    # 圆点：样式自己已经在点击处画了实心点的（指针 / 圆点 / 重复点击）就不再叠一层。
    if draw_mark and badge_xy is not None:
        gap = math.hypot(badge_xy[0] - x, badge_xy[1] - y)
        dot_r = max(3.4, s * 0.105)
        if gap > dot_r * 2.2:
            wline = max(2, int(round(s * 0.055)))
            d.line([(x, y), badge_xy], fill=_rgba(color, 165),
                   width=wline, joint="curve")
        if gap > dot_r * 0.9 and not dot_only and style not in _SELF_DOT_STYLES:
            d.ellipse([x - dot_r - s * 0.05, y - dot_r - s * 0.05,
                       x + dot_r + s * 0.05, y + dot_r + s * 0.05],
                      fill=(255, 255, 255, 228))
            d.ellipse([x - dot_r, y - dot_r, x + dot_r, y + dot_r],
                      fill=_rgba(color, 255))

    def badge_at(bx, by):
        if badge_xy is not None:
            bx, by = badge_xy
        gx, gy = off[0] + bx / k, off[1] + by / k
        r = (max(9.0, s * 0.26) + 3.0) / k
        gx = min(max(gx, r), max(r, gw - r))
        gy = min(max(gy, r), max(r, gh - r))
        _badge(d, W, H, (gx - off[0]) * k, (gy - off[1]) * k, n, s, color, k)

    if dot_only:                             # 同一片区域的重复点击：只标一个小点
        if draw_mark:
            r = max(4.0, s * 0.085)
            d.ellipse([x - r - s * 0.05, y - r - s * 0.05,
                       x + r + s * 0.05, y + r + s * 0.05],
                      fill=(255, 255, 255, 215))
            d.ellipse([x - r, y - r, x + r, y + r], fill=_rgba(color, 255))
        if draw_badge:
            if style == "pointer":
                badge_at(x + s * 0.78, y - s * 0.72)
            else:
                badge_at(x + s * 0.55, y - s * 0.42)
        return

    if style == "pointer":
        # 点击处只留一个精确的小圆点（不遮图标），编号挂在引线另一头
        if draw_mark:
            r = max(3.4, s * 0.105)
            d.ellipse([x - r - s * 0.05, y - r - s * 0.05,
                       x + r + s * 0.05, y + r + s * 0.05],
                      fill=(255, 255, 255, 228))
            d.ellipse([x - r, y - r, x + r, y + r], fill=_rgba(color, 255))
        if draw_badge:
            badge_at(x + s * 0.78, y - s * 0.72)
        return

    if style == "ring":                      # 老样式：圆环 + 圈内编号
        if not draw_badge:
            return
        cx, cy = badge_xy if badge_xy is not None else (x, y)
        r = s * 0.36
        d.ellipse([cx - r - s * 0.13, cy - r - s * 0.13,
                   cx + r + s * 0.13, cy + r + s * 0.13],
                  outline=_rgba(color, 110), width=max(3, lw))
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=_rgba(color, 235))
        text = str(n)
        f = _font(max(12, int(r * 1.35)), bold=True)
        bbox = d.textbbox((0, 0), text, font=f)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        d.text((cx - tw / 2 - bbox[0], cy - th / 2 - bbox[1]),
               text, font=f, fill=(255, 255, 255, 255))
        return

    if style == "crosshair":                 # 十字准星
        if draw_mark:
            r = s * 0.46
            gap = s * 0.16
            d.ellipse([x - r, y - r, x + r, y + r], outline=_rgba(color, 220), width=lw)
            d.line([(x - r - s * 0.16, y), (x - gap, y)], fill=_rgba(color, 230), width=lw)
            d.line([(x + gap, y), (x + r + s * 0.16, y)], fill=_rgba(color, 230), width=lw)
            d.line([(x, y - r - s * 0.16), (x, y - gap)], fill=_rgba(color, 230), width=lw)
            d.line([(x, y + gap), (x, y + r + s * 0.16)], fill=_rgba(color, 230), width=lw)
            d.ellipse([x - lw, y - lw, x + lw, y + lw], fill=_rgba(color, 255))
        if draw_badge:
            badge_at(x + s * 0.66, y - s * 0.36)
        return

    if style == "dot":                       # 实心圆点
        if draw_mark:
            r = s * 0.20
            d.ellipse([x - r - s * 0.10, y - r - s * 0.10,
                       x + r + s * 0.10, y + r + s * 0.10],
                      fill=(255, 255, 255, 200))
            d.ellipse([x - r, y - r, x + r, y + r], fill=_rgba(color, 255))
        if draw_badge:
            badge_at(x + s * 0.52, y - s * 0.44)
        return

    if style == "custom":                    # 用户自己的图片
        im = _load_custom(custom)
        if im is not None:
            h = s
            w = max(1, int(round(im.width * h / max(1, im.height))))
            im = resample.resize_rgba(im, (w, h))
            if draw_mark:
                # 热点放在左上角（大多数光标图标的尖端就在左上）
                _paste_rgba(overlay, im, x - int(w * 0.04), y - int(h * 0.04))
            if draw_badge:
                badge_at(x + w * 0.72, y - s * 0.24)
            return
        # 图片缺失时退回箭头

    # 鼠标箭头（默认）：白色箭头 + 主题色描边 + 投影
    if draw_mark:
        pts = _cursor_points(x, y, s)
        shadow = [(px + s * 0.035, py + s * 0.035) for px, py in pts]
        d.polygon(shadow, fill=(0, 0, 0, 70))
        d.polygon(pts, fill=(255, 255, 255, 250))
        d.line(pts + [pts[0]], fill=_rgba(color, 255), width=lw, joint="curve")

        if style == "cursor_ring":           # 箭头 + 呼吸光圈
            r = s * 0.60
            d.ellipse([x - r, y - r, x + r, y + r],
                      outline=_rgba(color, 120), width=max(3, lw))
            d.ellipse([x - r * 0.72, y - r * 0.72, x + r * 0.72, y + r * 0.72],
                      outline=_rgba(color, 60), width=max(2, lw - 1))

    if draw_badge:
        badge_at(x + s * 0.62, y - s * 0.30)


# ==================================================================
# 编号圆标防重叠：同页点击挨得近时，编号会糊成一坨
# ==================================================================
def _badge_radius(style, s):
    """编号圆标的占位半径（含白色描边）。"""
    if style == "ring":
        return s * 0.36 + s * 0.13 + 2.0
    return max(9.0, s * 0.26) + 4.0


def _marker_obstacle(x, y, style, s, custom, dot_only=False):
    """标识图形本体的近似包围圆 (cx, cy, r)：编号圆标不该压在别人身上。"""
    if dot_only:
        return float(x), float(y), max(5.0, s * 0.13)
    if style == "pointer":
        return float(x), float(y), max(5.0, s * 0.13)   # 只有一个小点
    if style == "ring":
        return float(x), float(y), s * 0.49
    if style == "crosshair":
        return float(x), float(y), s * 0.62
    if style == "dot":
        return float(x), float(y), s * 0.30
    if style == "custom":
        im = _load_custom(custom)
        if im is not None:
            w = im.width * s / max(1, im.height)
            return x + w * 0.5, y + s * 0.5, max(w, s) * 0.5
    if style == "cursor_ring":
        return x + s * 0.24, y + s * 0.46, s * 0.64
    # 箭头：本体大致在 (x..x+0.52s, y..y+0.95s)
    return x + s * 0.26, y + s * 0.46, s * 0.52


def _default_badge_center(x, y, style, s, custom, dot_only=False, size=None):
    """各样式默认把编号贴在哪儿（必须和 _draw_marker 里的偏移一致）。"""
    if dot_only:
        if style == "pointer":
            return x + s * 0.78, y - s * 0.72
        return x + s * 0.55, y - s * 0.42
    if style == "pointer":
        # 引线斜着指出去，默认右上；靠近画布边缘就翻到另一侧，别被裁掉
        dx, dy = s * 0.78, -s * 0.72
        W, H = (size or (0, 0))
        r = max(9.0, s * 0.26) + 6.0
        if W and x + dx + r > W - 4:
            dx = -s * 0.78
        if H and y + dy - r < 4:
            dy = s * 0.72
        return x + dx, y + dy
    if style == "ring":
        return float(x), float(y)
    if style == "crosshair":
        return x + s * 0.66, y - s * 0.36
    if style == "dot":
        return x + s * 0.52, y - s * 0.44
    if style == "custom":
        im = _load_custom(custom)
        if im is not None:
            w = max(1, int(round(im.width * s / max(1, im.height))))
            return x + w * 0.72, y - s * 0.24
    return x + s * 0.62, y - s * 0.30


def _clamp_pt(p, r, size):
    W, H = size
    x = min(max(p[0], r + 2.0), max(r + 2.0, W - r - 2.0))
    y = min(max(p[1], r + 2.0), max(r + 2.0, H - r - 2.0))
    return x, y


def _spread_badges(spots, radii, obstacles, size, iters=64):
    """把编号圆标互相推开：两两相交就沿连线各退一步，还要避开别的点击标识。

    - obstacles：每颗标识本体的近似圆 (cx, cy, r)，自己的不算（编号本来就贴着它）；
    - 完全重合（同一点连点两次）时固定往右上斜推，避免除以 0；
    - 最后限制离默认位置的最大距离，引线不会被拉得满屏都是。
    """
    pts = [tuple(p) for p in spots]
    n = len(pts)
    for _ in range(iters):
        moved = False
        for i in range(n):
            pts[i] = _clamp_pt(pts[i], radii[i], size)
            for j in range(i + 1, n):
                dx = pts[j][0] - pts[i][0]
                dy = pts[j][1] - pts[i][1]
                d = math.hypot(dx, dy)
                need = radii[i] + radii[j] + 3.0
                if d >= need:
                    continue
                if d < 0.01:
                    dx, dy, d = 1.0, 0.85, 1.312
                ux, uy = dx / d, dy / d
                push = (need - d) / 2.0 + 0.5
                pts[i] = (pts[i][0] - ux * push, pts[i][1] - uy * push)
                pts[j] = (pts[j][0] + ux * push, pts[j][1] + uy * push)
                moved = True
            for oi, (ox, oy, orad) in enumerate(obstacles):
                if oi == i:
                    continue
                dx = pts[i][0] - ox
                dy = pts[i][1] - oy
                d = math.hypot(dx, dy)
                need = radii[i] + orad
                if d >= need:
                    continue
                if d < 0.01:
                    dx, dy, d = 0.0, -1.0, 1.0
                ux, uy = dx / d, dy / d
                push = need - d + 0.5
                pts[i] = (pts[i][0] + ux * push, pts[i][1] + uy * push)
                moved = True
        if not moved:
            break

    out = []
    for p, r, d0 in zip(pts, radii, spots):
        p = _clamp_pt(p, r, size)
        dx, dy = p[0] - d0[0], p[1] - d0[1]
        dist = math.hypot(dx, dy)
        lim = max(110.0, 2.8 * r)
        if dist > lim:
            p = _clamp_pt((d0[0] + dx / dist * lim, d0[1] + dy / dist * lim), r, size)
        out.append(p)
    return out


def _pick_primary(marks, s):
    """同一小片区域里点了多次时，只留一个鼠标箭头（取最后一次点击）。

    否则箭头会糊成一束，比编号重叠还难看。其余点击退化成小圆点 + 引线。
    用并查集按"相邻即同组"串联：一串挨着的点击算一组，
    而不是只看离第一个有多远（否则一路点过去会冒出好几个箭头）。
    """
    n = len(marks)
    parent = list(range(n))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    rad = max(18.0, s * 0.85)
    for i in range(n):
        xi, yi = float(marks[i][0]), float(marks[i][1])
        for j in range(i + 1, n):
            if math.hypot(xi - float(marks[j][0]), yi - float(marks[j][1])) < rad:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[rj] = ri

    # 每组只保留最后一个（编号最大）当箭头
    last = {}
    for i in range(n):
        last[find(i)] = i
    return [last[find(i)] == i for i in range(n)]


def _layout_badges(marks, style, s, custom, size):
    """算出一页里每颗点击的编号落点：默认位置 → 防重叠 → 是否需要引线。"""
    prim = _pick_primary(marks, s)
    defaults = [_default_badge_center(x, y, style, s, custom,
                                      dot_only=not prim[i], size=size)
                for i, (x, y, n) in enumerate(marks)]
    radii = [_badge_radius(style, s) for _ in marks]
    obstacles = [_marker_obstacle(x, y, style, s, custom, dot_only=not prim[i])
                 for i, (x, y, n) in enumerate(marks)]
    if len(marks) > 1:
        spots = _spread_badges(defaults, radii, obstacles, size)
    else:
        spots = [_clamp_pt(p, r, size) for p, r in zip(defaults, radii)]

    out = []
    for i, ((x, y, n), (bx, by), (dx, dy), r) in enumerate(
            zip(marks, spots, defaults, radii)):
        far = math.hypot(bx - dx, by - dy) > max(5.0, r * 0.30)
        out.append({"x": x, "y": y, "n": n, "bx": bx, "by": by,
                    "r": r, "leader": far, "dot": not prim[i]})
    return out


def _ss_scale(s: int) -> int:
    """标识瓦片的超采样倍数（v2.12：唯一来源 resample，最低 3×）。

    瓦片边长约 2.5*s；按这块面积选倍数，而不是整屏面积，所以 4K 截图
    也不会把标注降级成 1×。
    """
    side = max(1, int(s) * 2.5)
    return resample.ssaa_factor(side * side, resample.SSAA_MARKER)


def _btn_tag_layer(text, fs, color=None):
    """点击键名签：该鼠标键的颜色实心 + 白描边白字（4× 超采样，带缓存）。"""
    rgb = _rgba(color, 255)[:3] if color else (38, 44, 50)
    key = ("btntag", text, fs, rgb)
    if key in _TAG_CACHE:
        return _TAG_CACHE[key]
    k = resample.SSAA_TEXT
    px = int(fs)
    big = px * k                  # 全部内部尺寸统一用超采样像素
    f = _font(big)
    try:
        tw = float(f.getlength(text))
    except Exception:
        tw = float(big) * len(text) * 1.1
    pad_x = int(big * 0.42)
    pad_y = int(big * 0.30)
    w = int(round(tw)) + pad_x * 2
    h = big + pad_y * 2
    im = Image.new("RGBA", (w + 2 * k, h + 2 * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    rad = int(big * 0.34)
    d.rounded_rectangle([k, k, w + k, h + k], radius=rad,
                        fill=rgb + (232,),
                        outline=(255, 255, 255, 225), width=max(1, k))
    d.text((k + w / 2.0, k + h / 2.0), text, font=f,
           fill=(255, 255, 255, 248), anchor="mm")
    out = resample.downsample_rgba(
        im, (max(1, (w + 2 * k) // k), max(1, (h + 2 * k) // k)))
    if len(_TAG_CACHE) > 32:
        _TAG_CACHE.clear()
    _TAG_CACHE[key] = out
    return out


def _paste_btn_tag(overlay, x, y, btn, s, badge_xy=None, color=None):
    """把键名签贴到点击点旁边（避开编号圆标的方向）。"""
    text = _BTN_LABELS.get(str(btn))
    if not text:
        return
    fs = max(13, int(round(s * 0.30)))
    tag = _btn_tag_layer(text, fs, color=btn_color(btn, color))
    # 编号在点击点上方 → 签放下方；否则放上方（左右都居中在点击点）
    below = badge_xy is not None and badge_xy[1] < y - s * 0.2
    ty = y + s * 0.42 if below else y - s * 0.42 - tag.height
    tx = x - tag.width / 2.0
    W, H = overlay.size
    tx = max(2, min(W - tag.width - 2, int(tx)))
    ty = max(2, min(H - tag.height - 2, int(ty)))
    overlay.alpha_composite(tag, (tx, ty))


def _marker_layer(img, marks, style, s, color, custom, layout=None,
                  btns=None, colors=None) -> Image.Image:
    """把每个标识画在放大 N 倍的小瓦片上，缩回原尺寸再合成。

    PIL 的 polygon/ellipse/文字都没有抗锯齿，1:1 直接画时箭头边缘和数字都是锯齿；
    先放大再按面积平均缩回，等于做了一次超采样，边缘就干净了。

    v2.12：缩回改用 resample.downsample_rgba() 的 BOX，而不是 LANCZOS。
    LANCZOS 的负 lobe 会在**完全透明**的瓦片区域留下带颜色的振铃像素，
    叠到截图上就是编号/点/引线周围一圈彩色毛边。

    分两层画：先画鼠标标识 + 引线，再统一画编号圆标。
    否则后一颗标识的引线会划过前一颗的编号，数字就花了。
    """
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    if not marks:
        return layer
    k = _ss_scale(int(s))
    size = img.size
    if layout is None:
        layout = _layout_badges(marks, style, s, custom, size)
    pad = int(s * 1.25) + 14

    colors = colors or []
    for ci, it in enumerate(layout):         # 第一层：标识本体 + 引线
        x, y, n = it["x"], it["y"], it["n"]
        bx, by, r = it["bx"], it["by"], it["r"]
        c = colors[ci] if ci < len(colors) else color
        x0 = max(0, min(x - pad, int(bx - r) - 6))
        y0 = max(0, min(y - pad, int(by - r) - 6))
        x1 = min(size[0], max(x + pad, int(bx + r) + 7))
        y1 = min(size[1], max(y + pad, int(by + r) + 7))
        w, h = x1 - x0, y1 - y0
        if w < 4 or h < 4:
            continue
        tile = Image.new("RGBA", (w * k, h * k), (0, 0, 0, 0))
        td = ImageDraw.Draw(tile)
        _draw_marker(td, tile, w * k, h * k,
                     (x - x0) * k, (y - y0) * k, n, style, s * k, c, custom,
                     off=(x0, y0), gsize=size, k=float(k),
                     badge_xy=((bx - x0) * k, (by - y0) * k),
                     leader=bool(it["leader"]), draw_badge=False,
                     dot_only=bool(it["dot"]))
        layer.alpha_composite(resample.downsample_rgba(tile, (w, h)), (x0, y0))

    # ---- 点击键名签（v2.11.4）：右键/中键在点击点旁标出来 ----
    btns = btns or []
    for i, it in enumerate(layout):
        btn = btns[i] if i < len(btns) else "left"
        if btn == "left":
            continue
        _paste_btn_tag(layer, it["x"], it["y"], btn, s,
                       badge_xy=(it["bx"], it["by"]))

    top = Image.new("RGBA", size, (0, 0, 0, 0))
    for ci, it in enumerate(layout):         # 第二层：编号圆标（压在最上面）
        x, y, n = it["x"], it["y"], it["n"]
        bx, by, r = it["bx"], it["by"], it["r"]
        c = colors[ci] if ci < len(colors) else color
        b = int(r) + 8
        x0, y0 = max(0, int(bx) - b), max(0, int(by) - b)
        x1, y1 = min(size[0], int(bx) + b + 1), min(size[1], int(by) + b + 1)
        w, h = x1 - x0, y1 - y0
        if w < 4 or h < 4:
            continue
        tile = Image.new("RGBA", (w * k, h * k), (0, 0, 0, 0))
        td = ImageDraw.Draw(tile)
        _draw_marker(td, tile, w * k, h * k,
                     (x - x0) * k, (y - y0) * k, n, style, s * k, c, custom,
                     off=(x0, y0), gsize=size, k=float(k),
                     badge_xy=((bx - x0) * k, (by - y0) * k),
                     draw_mark=False, draw_badge=True)
        top.alpha_composite(resample.downsample_rgba(tile, (w, h)), (x0, y0))

    layer.alpha_composite(top)
    return layer


def _rect_hit(a, b):
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def _hotkey_layer(img, text, k=None, avoid=None, keycaps=False) -> Image.Image:
    """左下角徽标：快捷键画成真键帽（Ctrl / + / S），其余画文字圆角牌。

    avoid：页面上已经占用的矩形，压到了就整体往上抬，别和编号糊在一起。
    """
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    if not text:
        return layer
    k = int(k or resample.SSAA_TEXT)
    W, H = img.size
    row = None
    if keycaps:
        row = keycap._row(text, 22)         # 深色键帽串，和录屏画面同款
        tw, th = row.width, row.height
    else:
        probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
        f = _font(22)
        bbox = probe.textbbox((0, 0), text, font=f)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pad_x, pad_y = 18, 10
    x0, y0 = 16, H - th - pad_y * 2 - 14
    x1, y1 = x0 + tw + pad_x * 2, H - 14

    if avoid:
        step = 24
        for _ in range(40):
            if not any(_rect_hit((x0, y0, x1, y1), b) for b in avoid):
                break
            if y0 - step < 8:
                break
            y0 -= step
            y1 -= step

    if keycaps:
        px = max(2, min(W - row.width - 2, x0 + pad_x))
        py = max(2, min(H - row.height - 2, y0 + pad_y))
        layer.alpha_composite(row, (px, py))
        return layer

    bx0, by0 = max(0, x0 - 3), max(0, y0 - 3)
    bx1, by1 = min(W, x1 + 6), min(H, y1 + 6)
    w, h = bx1 - bx0, by1 - by0
    if w < 4 or h < 4:
        return layer
    tile = Image.new("RGBA", (w * k, h * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(tile)
    ft = _font(22 * k)
    b = d.textbbox((0, 0), text, font=ft)
    # 先垫一层很淡的投影，浅色界面上也立得住
    d.rounded_rectangle([(x0 + 2 - bx0) * k, (y0 + 3 - by0) * k,
                         (x1 + 2 - bx0) * k, (y1 + 3 - by0) * k],
                        radius=10 * k, fill=(0, 0, 0, 60))
    d.rounded_rectangle([(x0 - bx0) * k, (y0 - by0) * k,
                         (x1 - bx0) * k, (y1 - by0) * k],
                        radius=10 * k, fill=HOTKEY_BG + (242,))
    d.text(((x0 + pad_x - bx0) * k - b[0], (y0 + pad_y - by0) * k - b[1]),
           text, font=ft, fill=(255, 255, 255, 255))
    layer.alpha_composite(resample.downsample_rgba(tile, (w, h)), (bx0, by0))
    return layer


def marker_scale(img_w, size) -> int:
    """标识的实际像素大小：大屏上按宽度等比放大，视觉大小才一致。

    导出烘焙和编辑画布必须走同一个公式，否则"看到的位置"和"导出的位置"会差一截。
    """
    k = max(0.75, min(2.2, float(img_w or 1920) / 1920.0))
    return max(16, int(round(float(size) * k)))


def badge_layout(marks, style, size, custom, size_wh):
    """给界面用的编号落点（marks 是 [(x, y, n)]，和导出同一套算法）。"""
    w, h = size_wh
    return _layout_badges(marks, style, marker_scale(w, size), custom, (w, h))


def annotate(screenshot: Image.Image, click_xy=None, number=1, keys_text="",
             color=RED, clicks=None, style=DEFAULT_STYLE,
             size=DEFAULT_SIZE, custom="") -> Image.Image:
    """在截图上标注：
    - clicks：点击列表 [{"x":.., "y":.., "n":..}]，每个点画一个鼠标标识 + 顺序编号
      （只给 click_xy 时按单个点处理，兼容旧调用）
    - keys_text 不为空：左下角圆角深色徽标显示快捷键 / 步骤号
    - style / size / custom：标识图形、大小、自定义图片（来自设置）
    """
    img = screenshot.convert("RGBA")
    W, H = img.size
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))

    marks = []
    btns = []
    if clicks:
        for c in clicks:
            try:
                marks.append((int(round(c.get("x", 0))), int(round(c.get("y", 0))),
                              int(c.get("n", number))))
                b = str(c.get("btn") or "left")
                btns.append(b if b in ("left", "right", "middle") else "left")
            except Exception:
                continue
    elif click_xy is not None:
        marks.append((int(click_xy[0]), int(click_xy[1]), int(number)))
        btns.append(str(click_xy[2]) if len(click_xy) > 2 else "left")

    # 大屏上按宽度等比放大，视觉大小才一致
    s = marker_scale(W, size)

    layout = _layout_badges(marks, style, s, custom, (W, H)) if marks else []

    # 标识：每颗都做超采样（3~4 倍画 → BOX 面积平均缩回），边缘和数字不再毛刺
    colors = [btn_color(b, color) for b in btns]
    overlay.alpha_composite(_marker_layer(img, marks, style, s, color, custom,
                                          layout=layout, btns=btns,
                                          colors=colors))

    # ---- 左下角徽标：有按键 → 真键帽（Ctrl / + / S），没有 → 文字「第 N 步」 ----
    avoid = []
    for it in layout:
        x, y, bx, by, r = it["x"], it["y"], it["bx"], it["by"], it["r"]
        avoid.append((x - s * 0.62, y - s * 0.34, x + s * 0.62, y + s * 0.98))
        avoid.append((bx - r, by - r, bx + r, by + r))
    keys_badge = (keys_text or "").strip()
    overlay.alpha_composite(_hotkey_layer(
        img, keys_badge, avoid=avoid, keycaps=True) if keys_badge else
        _hotkey_layer(img, "第 %d 步" % number, avoid=avoid))

    out = Image.alpha_composite(img, overlay)
    return out.convert("RGB")


# ==================================================================
# 手动标注图层：矩形 / 椭圆 / 直线 / 箭头 / 文字 / 马赛克 / 插入图片
# 标注以矢量字典存储于 guide.json，导出时再烘焙到截图上
# ==================================================================

def _norm_box(x0, y0, x1, y1):
    return [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]


def _box_of(a):
    if "box" in a:
        return a["box"]
    p0, p1 = a.get("p0", [0, 0]), a.get("p1", [0, 0])
    return _norm_box(p0[0], p0[1], p1[0], p1[1])


def _xyxy(box):
    """标注里存的是 [x, y, w, h]；PIL 画图要 [x0, y0, x1, y1]。"""
    x, y, w, h = [int(round(v)) for v in box]
    return [x, y, x + w, y + h]


def _arrow_points(p0, p1, width):
    import math
    x0, y0 = p0
    x1, y1 = p1
    dx, dy = x1 - x0, y1 - y0
    length = math.hypot(dx, dy) or 1.0
    ux, uy = dx / length, dy / length
    head = max(16.0, width * 4.5)
    half = max(9.0, width * 2.8)
    bx, by = x1 - ux * head, y1 - uy * head
    return [(x1, y1), (bx - uy * half, by + ux * half), (bx + uy * half, by - ux * half)]


def _mosaic(base, box, block=14):
    """把区域做成马赛克（像素化）。"""
    x0, y0, x1, y1 = [int(round(v)) for v in box]
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(base.width, x1), min(base.height, y1)
    w, h = x1 - x0, y1 - y0
    if w < 4 or h < 4:
        return
    block = max(4, int(block))
    region = base.crop((x0, y0, x1, y1))
    small = region.resize((max(1, w // block), max(1, h // block)), Image.BILINEAR)
    base.paste(small.resize((w, h), Image.NEAREST), (x0, y0))


def _hex_rgba(s, alpha=255):
    """'#rrggbb' → (r,g,b,alpha)；解析失败返回 None。"""
    s = (s or "").strip()
    if not (s.startswith("#") and len(s) in (4, 7)):
        return None
    try:
        if len(s) == 7:
            rgb = tuple(int(s[i:i + 2], 16) for i in (1, 3, 5))
        else:
            rgb = tuple(int(c * 2, 16) for c in s[1:])
    except Exception:
        return None
    return rgb + (max(0, min(255, int(alpha))),)


def _shape_tile(base, bbox, k, fn) -> Image.Image:
    """在 bbox 范围内以 k 倍画图形，再按面积平均缩回贴到 base。

    PIL 画圆/斜线没有抗锯齿，1:1 画出来的椭圆和箭头全是台阶；
    放大画再缩小等于做了一次超采样（SSAA），边缘就平滑了。
    fn(draw, k, ox, oy)：在瓦片里画，坐标按 (p - o) * k 变换。

    v2.12：k 会按瓦片面积自动降到内存预算内（最低 2×），且**实际 k
    会传回 fn**，让线宽也跟着放大，视觉粗细不随倍数变化。
    """
    x0 = max(0, int(bbox[0]) - 2)
    y0 = max(0, int(bbox[1]) - 2)
    x1 = min(base.width, int(bbox[2]) + 3)
    y1 = min(base.height, int(bbox[3]) + 3)
    w, h = x1 - x0, y1 - y0
    if w < 2 or h < 2:
        return base
    k = resample.ssaa_factor(w * h, int(k or resample.SSAA_SHAPE))
    tile = Image.new("RGBA", (w * k, h * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(tile)
    fn(d, k, x0, y0)
    tile = resample.downsample_rgba(tile, (w, h))
    out = base.convert("RGBA")
    out.alpha_composite(tile, (x0, y0))
    return out.convert("RGB")


def _number_badge(base, a, k=None) -> Image.Image:
    """序号码：白圈 + 主题色实心 + 白色数字（和录制时的编号同一套视觉）。

    同样先用 k 倍画再缩回，圆和数字才不会有锯齿。
    """
    cx, cy = float(a.get("x", 0)), float(a.get("y", 0))
    r = max(8.0, float(a.get("size", 46)) / 2.0)
    col = a.get("color") or "#e74c3c"
    pad = r + 8
    x0 = max(0, int(cx - pad))
    y0 = max(0, int(cy - pad))
    x1 = min(base.width, int(cx + pad) + 1)
    y1 = min(base.height, int(cy + pad) + 1)
    w, h = x1 - x0, y1 - y0
    if w < 4 or h < 4:
        return base
    k = resample.ssaa_factor(w * h, int(k or resample.SSAA_BADGE))
    tile = Image.new("RGBA", (w * k, h * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(tile)
    lx, ly, rr = (cx - x0) * k, (cy - y0) * k, r * k
    d.ellipse([lx - rr - 2.5 * k, ly - rr - 2.5 * k,
               lx + rr + 2.5 * k, ly + rr + 2.5 * k],
              fill=(255, 255, 255, 235))
    fill = _hex_rgba(col, 245) or (231, 76, 60, 245)
    d.ellipse([lx - rr, ly - rr, lx + rr, ly + rr], fill=fill)
    txt = str(a.get("n", 1))
    f = _font(max(10, int(rr * 1.28)), bold=True)
    bbox = d.textbbox((0, 0), txt, font=f)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    d.text((lx - tw / 2.0 - bbox[0], ly - th / 2.0 - bbox[1]),
           txt, font=f, fill=(255, 255, 255, 255))
    tile = resample.downsample_rgba(tile, (w, h))
    out = base.convert("RGBA")
    out.alpha_composite(tile, (x0, y0))
    return out.convert("RGB")


def _text_on_tile(base, a, k=None) -> Image.Image:
    """手打文字：先放大 k 倍画，再面积平均缩回，字号小的时候也不糊。

    v2.12：倍数按**文字块自身的面积**选，整屏 4K 截图也不会让文字降级到 1×。
    """
    text = a.get("text", "")
    if not text:
        return base
    size = max(6, int(a.get("size", 28)))
    lines = str(text).count("\n") + 1
    est_w = max(1.0, len(str(text)) * size * 0.85)
    est_h = max(1.0, lines * size * 1.6)
    k = resample.ssaa_factor(int(est_w * est_h),
                             int(k or resample.SSAA_TEXT))
    f = _font(size * k, bold=bool(a.get("bold", True)))
    tx, ty = float(a.get("x", 0)), float(a.get("y", 0))
    probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
    bbox = probe.multiline_textbbox((0, 0), text, font=f, spacing=6 * k)
    bw, bh = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pad = 4 * k
    tw_px, th_px = int(bw + pad * 2 + 4), int(bh + pad * 2 + 4)
    x0 = max(0, int(tx) - pad // k)
    y0 = max(0, int(ty) - pad // k)
    tile = Image.new("RGBA", (tw_px, th_px), (0, 0, 0, 0))
    d = ImageDraw.Draw(tile)
    d.multiline_text((pad - bbox[0], pad - bbox[1]), text,
                     fill=a.get("color", "#e74c3c"), font=f, spacing=6 * k)
    tile = resample.downsample_rgba(
        tile, (max(1, tw_px // k), max(1, th_px // k)))
    out = base.convert("RGBA")
    _paste_rgba(out, tile, x0, y0)
    return out.convert("RGB")


# ==================================================================
# 文本框：带背景、按宽度折行、可整体调字号/颜色/对齐
# ==================================================================
# 字体名 → Windows 字体文件（普通 / 粗体）；缺粗体的用描边假装加粗
TEXT_FONTS = [
    ("微软雅黑", "msyh.ttc", "msyhbd.ttc"),
    ("黑体", "simhei.ttf", ""),
    ("宋体", "simsun.ttc", ""),
    ("楷体", "simkai.ttf", ""),
    ("等线", "Deng.ttf", "Dengb.ttf"),
]
DEFAULT_TEXT_STYLE = {
    "font": "微软雅黑",
    "size": 30,
    "color": "#e74c3c",
    "bold": True,
    "align": "left",        # left / center / right
    "valign": "top",        # top / middle / bottom
    "line": 1.3,            # 行距倍数
    "bg": "",               # 空 = 无底色
    "bg_alpha": 235,
    "pad": 10,              # 文字到框边的留白
    "radius": 6,
}

_TFONT_CACHE = {}


def _font_files(family):
    for name, normal, bold in TEXT_FONTS:
        if name == family:
            return normal, bold
    return TEXT_FONTS[0][1], TEXT_FONTS[0][2]


def _tfont(family, size, bold):
    """返回 (PIL 字体, 描边宽度)：没有粗体字重的字体用描边 1px 假装加粗。"""
    key = (family, int(size), bool(bold))
    if key in _TFONT_CACHE:
        return _TFONT_CACHE[key]
    normal, bfile = _font_files(family)
    base = "C:/Windows/Fonts/"
    path, stroke = (base + normal, 0)
    if bold and bfile and os.path.isfile(base + bfile):
        path = base + bfile
    elif bold:
        stroke = max(1, int(round(size * 0.022)))
    if not os.path.isfile(path):
        f = _font(int(size), bold)
    else:
        try:
            f = ImageFont.truetype(path, int(size))
        except Exception:
            f = _font(int(size), bold)
    _TFONT_CACHE[key] = (f, stroke)
    return f, stroke


def wrap_text(text, max_w, measure):
    """按像素宽度折行（导出的 PIL 和界面上的 Qt 用同一套规则，所见即所得）。

    - 先按「词块 / 空格」切：英文整词换行，不会把 sentence 劈成 sentenc+e；
    - 中文整段没有空格，词块本身就超宽 → 退回按字符逐个塞；
    - 原始换行符保留；行首不会留空格。
    """
    max_w = max(8.0, float(max_w))
    out = []
    for para in (text or "").replace("\r\n", "\n").split("\n"):
        if not para:
            out.append("")
            continue
        line = ""
        for chunk in re.findall(r"\S+|\s", para):
            if line and measure(line + chunk) <= max_w:
                line += chunk
                continue
            if not line:
                # 空行 + 超宽词块（中文长句）：按字符硬切
                for ch in chunk:
                    if not line or measure(line + ch) <= max_w:
                        line += ch
                    else:
                        out.append(line)
                        line = ch
                continue
            out.append(line.rstrip())        # 换行前去掉行尾空格
            if not chunk.strip():
                line = ""                    # 空格不带到下一行行首
                continue
            line = chunk
            while measure(line) > max_w:     # 单个词比一整行还宽
                cut = len(line) - 1
                while cut > 1 and measure(line[:cut]) > max_w:
                    cut -= 1
                out.append(line[:cut])
                line = line[cut:]
        out.append(line.rstrip())
    return out or [""]


def _tbox_style(a, style=None):
    """全局样式 + 这条对象的覆盖项。"""
    st = dict(DEFAULT_TEXT_STYLE)
    if style:
        st.update({k: v for k, v in style.items() if v is not None})
    for k in ("font", "size", "color", "bold", "align", "valign",
              "line", "bg", "bg_alpha", "pad", "radius"):
        if k in a and a[k] not in (None, ""):
            st[k] = a[k]
    return st


def _tbox_on_tile(base, a, k=None, style=None):
    """文本框：圆角底 + 折行文字（放大画再缩回，字边缘不毛糙）。

    注意：折行只跟字号和内宽有关，所以先量好文字、算出实际行高，再按「框 ∪ 文字」
    切瓦片。否则文字行数多、撑出框时，会被瓦片下边界切掉——编辑器里看得见、
    导出图里少半截。
    """
    st = _tbox_style(a, style)
    x, y, w, h = [float(v) for v in _box_of(a)]
    if w < 8 or h < 8:
        return base
    # v2.12：倍数只看文本框这一块的面积（×2 预留文字撑出框的情况），
    # 不再按整屏面积降级；超预算才自动降，最低 2×。
    k = resample.ssaa_factor(int(w * h) * 2,
                             int(k or resample.SSAA_TEXT))
    text = a.get("text") or ""
    size = max(6, int(st.get("size", 30)))
    pad = max(0, int(st.get("pad", 10)))
    color = st.get("color") or "#e74c3c"

    # 量字（用 1×1 探针画布量，不受瓦片尺寸影响）
    probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
    font, stroke = _tfont(st.get("font"), size * k, bool(st.get("bold", True)))
    bw, bh = w * k, h * k
    inner = max(8.0, bw - 2 * pad * k)
    lines = wrap_text(text, inner, lambda s: probe.textlength(s, font=font))
    ascent, descent = font.getmetrics()
    lh = (ascent + descent) * float(st.get("line", 1.3))
    block_h = lh * len(lines)

    valign = str(st.get("valign", "top"))
    top = pad * k                      # 相对框顶部
    if valign == "middle":
        top = (bh - block_h) / 2.0
    elif valign == "bottom":
        top = bh - pad * k - block_h
    text_bottom = top + block_h + descent * 0.25   # 相对框顶部，含下伸部余量

    x0 = max(0, int(x) - 2)
    y0 = max(0, int(y) - 2)
    x1 = min(base.width, int(x + w) + 3)
    # 文字撑出框时把瓦片往下延伸（穿出画布的仍由 base.height 截住）
    y1 = min(base.height, max(int(y + h) + 3, int(y + text_bottom / k) + 3))
    tw, th = x1 - x0, y1 - y0
    if tw < 4 or th < 4:
        return base

    tile = Image.new("RGBA", (tw * k, th * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(tile)
    bx0, by0 = (x - x0) * k, (y - y0) * k

    bg = st.get("bg") or ""
    if bg:
        rr = max(0, int(st.get("radius", 6))) * k
        d.rounded_rectangle([bx0, by0, bx0 + bw, by0 + bh], radius=rr,
                            fill=_hex_rgba(bg, st.get("bg_alpha", 235)))

    top += by0
    align = str(st.get("align", "left"))
    for i, line in enumerate(lines):
        if not line:
            continue
        lw = d.textlength(line, font=font)
        if align == "center":
            lx = bx0 + (bw - lw) / 2.0
        elif align == "right":
            lx = bx0 + bw - pad * k - lw
        else:
            lx = bx0 + pad * k
        d.text((lx, top + i * lh), line, font=font, fill=color,
               stroke_width=stroke, stroke_fill=color)

    tile = resample.downsample_rgba(tile, (tw, th))
    out = base.convert("RGBA")
    out.alpha_composite(tile, (x0, y0))
    return out.convert("RGB")


def apply_annotations(img: Image.Image, anns, assets_dir=None,
                      text_style=None, skip_text=False) -> Image.Image:
    """把所有标注画到截图上，返回新图（原图不变）。

    skip_text=True 时不烘焙「文字 / 文本框」：PPT/PDF/HTML 会另外画成真文本对象，
    这样导出的文件里文字仍可选中、可编辑（而不是变成图片像素）。
    """
    if not anns:
        return img
    base = img.convert("RGB").copy()

    for a in anns:
        t = a.get("type")
        if skip_text and t in ("text", "tbox"):
            continue
        color = a.get("color", "#e74c3c")
        width = max(1, int(a.get("width", 4)))
        if t in ("rect", "ellipse"):
            box = _xyxy(_box_of(a))
            if box[2] - box[0] < 2 or box[3] - box[1] < 2:
                continue
            fc = _hex_rgba(a.get("fill"), a.get("fill_alpha", 110))

            def paint(d, k, ox, oy, t=t, box=box, fc=fc, color=color,
                      width=width):
                w2 = max(1, int(round(width * k)))
                b = [(box[0] - ox) * k, (box[1] - oy) * k,
                     (box[2] - ox) * k, (box[3] - oy) * k]
                if fc is not None:
                    if t == "rect":
                        d.rectangle(b, fill=fc)
                    else:
                        d.ellipse(b, fill=fc)
                if t == "rect":
                    d.rectangle(b, outline=color, width=w2)
                else:
                    d.ellipse(b, outline=color, width=w2)

            base = _shape_tile(base, box, resample.SSAA_SHAPE, paint)
        elif t == "line":
            p0, p1 = a.get("p0", [0, 0]), a.get("p1", [0, 0])
            bb = _norm_box(p0[0], p0[1], p1[0], p1[1])

            def paint(d, k, ox, oy, p0=p0, p1=p1, color=color, width=width):
                w2 = max(1, int(round(width * k)))
                d.line([((p0[0] - ox) * k, (p0[1] - oy) * k),
                        ((p1[0] - ox) * k, (p1[1] - oy) * k)],
                       fill=color, width=w2)

            base = _shape_tile(base, bb, resample.SSAA_SHAPE, paint)
        elif t == "arrow":
            p0, p1 = a.get("p0", [0, 0]), a.get("p1", [0, 0])
            head = _arrow_points(p0, p1, width)
            # 线画到箭头基部，避免超出
            bx = (head[1][0] + head[2][0]) / 2
            by = (head[1][1] + head[2][1]) / 2
            xs = [p0[0], p1[0]] + [h[0] for h in head]
            ys = [p0[1], p1[1]] + [h[1] for h in head]
            bb = _norm_box(min(xs), min(ys), max(xs), max(ys))

            def paint(d, k, ox, oy, p0=p0, bx=bx, by=by, head=head,
                      color=color, width=width):
                w2 = max(1, int(round(width * k)))
                d.line([((p0[0] - ox) * k, (p0[1] - oy) * k),
                        ((bx - ox) * k, (by - oy) * k)], fill=color, width=w2)
                d.polygon([((hx - ox) * k, (hy - oy) * k) for hx, hy in head],
                          fill=color)

            base = _shape_tile(base, bb, resample.SSAA_SHAPE, paint)
        elif t == "path":
            pts = [(float(x), float(y)) for x, y in (a.get("points") or [])]
            if len(pts) >= 2:
                bb = _norm_box(min(p[0] for p in pts), min(p[1] for p in pts),
                               max(p[0] for p in pts), max(p[1] for p in pts))

                def paint(d, k, ox, oy, pts=pts, color=color, width=width):
                    w2 = max(1, int(round(width * k)))
                    r2 = width * 1.0
                    lp = [((px - ox) * k, (py - oy) * k) for px, py in pts]
                    d.line(lp, fill=color, width=w2, joint="curve")
                    for px, py in (lp[0], lp[-1]):      # 圆头收口
                        d.ellipse([px - r2 * k / 2, py - r2 * k / 2,
                                   px + r2 * k / 2, py + r2 * k / 2], fill=color)

                base = _shape_tile(base, bb, resample.SSAA_SHAPE, paint)
        elif t == "number":
            base = _number_badge(base, a)
        elif t == "text":
            base = _text_on_tile(base, a)
        elif t == "tbox":
            base = _tbox_on_tile(base, a, style=text_style)
        elif t == "mosaic":
            _mosaic(base, _xyxy(_box_of(a)), a.get("block", 14))
        elif t == "image":
            src = a.get("src", "")
            if not src or not assets_dir:
                continue
            p = src if __import__("os").path.isabs(src) else __import__("os").path.join(assets_dir, src)
            if not __import__("os").path.isfile(p):
                continue
            try:
                ins = Image.open(p).convert("RGBA")
            except Exception:
                continue
            x, y, w, h = [int(round(v)) for v in _box_of(a)]
            if w <= 1 or h <= 1:
                continue
            ins = resample.resize_rgba(ins, (w, h))
            base.paste(ins, (x, y), ins)
    return base
