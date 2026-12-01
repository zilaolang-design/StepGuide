# -*- coding: utf-8 -*-
"""录屏时把鼠标光标画进画面。

为什么要自己画：mss 抓屏拿到的是「不含光标」的桌面位图（系统合成光标不在
屏幕 DC 里），所以录出来的视频没有鼠标，讲解动画看不出在点哪儿。

做法：每帧取一次系统光标坐标（Win32 `GetCursorPos`，没有依赖），在帧上按
该坐标贴一个矢量箭头；刚点过的位置再补一圈扩散的高亮环，点击动作更清楚。
箭头是 4 倍超采样画完再缩小的，边缘不毛糙；也支持直接给一张自定义 PNG。
"""
import os

from PIL import Image, ImageDraw, ImageFilter

# 顶层导入（录制线程只在启动时加载模块，绝不在帧循环里 import）
from . import resample
from .annotate import BTN_COLORS, _BTN_LABELS, _btn_tag_layer

# 经典指针轮廓，单位是「光标高度的比例」，原点是箭尖
_ARROW = [(0.00, 0.00), (0.00, 0.78), (0.19, 0.60), (0.31, 0.90),
          (0.44, 0.85), (0.31, 0.545), (0.51, 0.545)]

_CACHE = {}

# 色斑直径的**唯一范围来源**：设置页、录制线程、帧渲染都从这里取值。
# 旧版三处各写一个下限（UI 60 / recorder 40 / compose 16），用户把直径
# 调到 60 以下时 SpinBox 直接把值弹回 60，看起来就是「调小了没反应」。
MIN_SPOT_SIZE = 12       # 再小就画不出「内芯＋白环＋外描边」三层了
MAX_SPOT_SIZE = 420
DEFAULT_SPOT_SIZE = 150


def clamp_spot_size(value) -> int:
    """配置里的直径 → 合法值（UI 写回 / 录屏线程读配置都走这里）。"""
    try:
        v = int(value)
    except (TypeError, ValueError):
        return DEFAULT_SPOT_SIZE
    return max(MIN_SPOT_SIZE, min(MAX_SPOT_SIZE, v))


def spot_diameter(size, scale: float = 1.0) -> int:
    """配置直径 → 这一帧上真正的像素直径。

    以前是 `max(16, size * max(0.55, scale))`：帧被压过分辨率时强行按
    0.55 倍下限放大，结果 12~29px 的设置全被钳成 16px —— 又一层「调小
    没反应」。现在按真实缩放比等比缩放，只保留一个真正的最小可见值。
    """
    v = clamp_spot_size(size)
    try:
        k = float(scale)
    except (TypeError, ValueError):
        k = 1.0
    if not (0 < k < 10):
        k = 1.0
    return max(MIN_SPOT_SIZE, int(round(v * k)))


def _win():
    """返回 win32 的光标坐标函数（不是 Windows 就返回 None）。"""
    try:
        import ctypes
        from ctypes import wintypes

        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        user32 = ctypes.windll.user32
        user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
        user32.GetCursorPos.restype = wintypes.BOOL

        def _pos():
            p = POINT()
            if not user32.GetCursorPos(ctypes.byref(p)):
                return None
            return int(p.x), int(p.y)
        return _pos
    except Exception:
        return None


_POS = _win()


def available() -> bool:
    return _POS is not None


def position():
    """当前光标在虚拟桌面上的坐标 (x, y)；取不到返回 None。"""
    if _POS is None:
        return None
    try:
        return _POS()
    except Exception:
        return None


def arrow(size: int = 26, color: str = "#1f2430", scale: float = 1.0):
    """生成一个带白色描边和投影的箭头（RGBA），按 size 缓存。

    返回 (图像, 箭尖在图像里的偏移 dx, dy)。
    """
    size = max(10, int(round(size * scale)))
    color = color or "#1f2430"
    key = (size, color)
    if key in _CACHE:
        return _CACHE[key]

    k = resample.SSAA_SHAPE               # 超采样倍数（统一来源）
    s = size * k
    w = int(s * 0.62) + 8
    h = int(s * 1.02) + 8
    pts = [(2 + x * s, 2 + y * s) for x, y in _ARROW]

    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    # 投影：整体平移一点、模糊一下，深色画面上也能看清
    sh = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(sh).polygon(
        [(x + s * 0.05, y + s * 0.05) for x, y in pts], fill=(0, 0, 0, 110))
    layer.alpha_composite(sh.filter(ImageFilter.GaussianBlur(s * 0.02)))
    # 白色描边：沿轮廓画一圈粗线，再把内部填实
    d.line(pts + [pts[0]], fill=(255, 255, 255, 245),
           width=max(6, int(s * 0.14)), joint="curve")
    d.polygon(pts, fill=color)

    out = resample.downsample_rgba(
        layer, (max(1, w // k), max(1, h // k)))
    res = (out, 2.0 / k, 2.0 / k)             # 箭尖落在 (2,2) 缩放后的位置
    _CACHE[key] = res
    return res


def _ring(size: int, color: str = "#ffd24a", width: int = 3):
    key = ("ring", size, color, width)
    if key in _CACHE:
        return _CACHE[key]
    k = resample.SSAA_SHAPE
    s = size * k
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    pad = width * k
    d.ellipse([pad, pad, s - pad - 1, s - pad - 1],
              outline=_hex_rgba(color, 255), width=width * k)
    out = resample.downsample_rgba(im, (size, size))
    _CACHE[key] = out
    return out


def _hex_rgba(color: str, alpha: int):
    c = (color or "#ffd24a").lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    try:
        r, g, b = (int(c[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        r, g, b = 255, 210, 74
    return (r, g, b, max(0, min(255, int(alpha))))


def _spot(diameter: int, color: str = "#ffd24a", alpha: int = 70):
    """鼠标高亮色斑：**白环 + 主题色细线 + 极淡内芯**，和步骤编号圆标同一个观感。

    旧版是高斯柔化的糊团，投在深色窗口/文字上像一块脏污（用户原话"太丑"）。
    现在照序号徽标那套画：最外一圈主题色细线（白底上也看得见）→ 白色描边 →
    内芯。内芯只给 alpha 的三分之一左右 —— 实测内芯一浓（alpha 的一半以上），
    橙色叠在深色窗口上就变成一坨脏棕色，比糊团还难看；淡到这个程度刚好能看出
    "这儿有个圆盘"，底下的字还看得清。想更明显就调设置里的色斑透明度。
    4 倍超采样后按面积平均（BOX）缩回：圆边没有锯齿，也不会像 LANCZOS
    那样在透明区留下彩色振铃毛边。
    """
    diameter = max(MIN_SPOT_SIZE, int(diameter))
    # 浓淡同理：设置页最低 6%（≈15/255），旧版 max(30, ...) 把 6~11%
    # 全抬成 30，低浓度也是「调了没反应」。
    alpha = max(0, min(255, int(alpha)))
    key = ("spot", diameter, color, alpha)
    if key in _CACHE:
        return _CACHE[key]
    k = resample.SSAA_SHAPE
    s = diameter * k
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    c = s / 2.0
    R = c - max(1.0, s * 0.015)                 # 留一点边，别被裁掉
    # 线宽给一个「缩小后至少 1px」的保底：直径调到 12~30px 时色斑比光标
    # 箭头还小，若外描边只有 0.67px，整个圈会被箭头盖住，看着仍像没生效。
    # 大圆仍按 s 的比例走，观感不变。
    w_out = max(k, int(round(s * 0.012)))       # 最外圈主题色细线
    w_white = max(k, int(round(s * 0.030)))     # 白描边（和序号徽标同款）
    d.ellipse([c - R, c - R, c + R, c + R],
              fill=_hex_rgba(color, int(round(alpha * 0.35))))
    d.ellipse([c - R, c - R, c + R, c + R],
              outline=_hex_rgba(color, 215), width=w_out)
    r2 = R - w_out
    d.ellipse([c - r2, c - r2, c + r2, c + r2],
              outline=(255, 255, 255, 240), width=w_white)
    out = resample.downsample_rgba(im, (diameter, diameter))
    _CACHE[key] = out
    return out


def _flash(size: int, color: str, alpha: int):
    """按下瞬间的白闪涟漪：淡色内芯 + 一圈亮白描边。

    alpha 逐帧变化，缓存键按 16 级量化，避免长录屏把 _CACHE 撑爆。
    """
    alpha = max(0, min(255, int(alpha)))
    key = ("flash", size, color, alpha // 16)
    if key in _CACHE:
        return _CACHE[key]
    k = resample.SSAA_SHAPE
    s = max(8, int(size)) * k
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    c = s / 2.0
    R = c - max(1.0, s * 0.02)
    d.ellipse([c - R, c - R, c + R, c + R],
              fill=_hex_rgba(color, int(alpha * 0.20)))
    d.ellipse([c - R, c - R, c + R, c + R],
              outline=(255, 255, 255, min(255, int(alpha * 0.95))),
              width=max(k, int(round(s * 0.035))))
    out = resample.downsample_rgba(im, (max(8, int(size)),) * 2)
    _CACHE[key] = out
    return out


def compose(img: Image.Image, rel, size: float = 26, scale: float = 1.0,
            clicks=None, now=None, color: str = "#1f2430",
            click_color: str = "#ffd24a", ring_sec: float = 0.45,
            spot_color: str = "", spot_size: int = 140,
            spot_alpha: int = 70, presses=None, fx_sec: float = 0.22):
    """把光标贴到帧上（返回新图）。

    rel   —— 光标在「本帧左上角」为原点的坐标；None 表示光标不在画面里
    scale —— 帧被缩小过多少（光标跟着缩，但有下限）
    clicks —— [(ts, x, y)] 的点击记录，用 rel 同一坐标系；用于画点击高亮环
    spot_color / spot_size / spot_alpha —— 光标高亮色斑（留空 = 不画）
    presses / fx_sec —— v2.13 按下瞬间特效：同一批点击里取最近一次，在
      fx_sec 秒内画一圈白闪涟漪并把箭头放大一点；None 时旧行为一字不改。
    """
    # 允许「只开点击特效、不画光标」：此时仍要画闪环，但箭头坐标挪到画外。
    # 旧调用 presses=None 且 rel=None 仍然原图直出，行为不变。
    if rel is None and not (presses and fx_sec > 0):
        return img
    frame = img.convert("RGBA")
    fw, fh = frame.size
    x, y = ((int(round(rel[0] * scale)), int(round(rel[1] * scale)))
            if rel is not None else (-9999, -9999))

    # ---- 光标高亮色斑（最底层，压在所有东西下面）----
    if spot_color:
        d = spot_diameter(spot_size, scale)
        sp = _spot(d, spot_color, spot_alpha)
        if -d <= x <= fw + d and -d <= y <= fh + d:
            frame.alpha_composite(sp, (x - d // 2, y - d // 2))

    # ---- 点击高亮环（先画，压在箭头下面）----
    if clicks:
        for c in clicks:
            try:
                ts, cx, cy = float(c[0]), float(c[1]), float(c[2])
                btn = str(c[3]) if len(c) > 3 else "left"
            except Exception:
                continue
            age = (now - ts) if now is not None else ring_sec
            if age < 0 or age > ring_sec:
                continue
            p = age / ring_sec
            r = int(round((10 + 26 * p) * max(0.6, scale)))
            ring_color = BTN_COLORS.get(btn, click_color)
            # _ring() 返回的是缓存对象！旧代码直接在它上面 putalpha，
            # 每调用一次就在上一次已衰减的 alpha 上再淡一次 —— 同一批点击
            # 被反复画几帧后环几乎看不见，且"同一帧画两次"结果不一致。
            # 必须取副本再做逐帧淡出。
            ring = _ring(max(8, r * 2), ring_color, 3).copy()
            ring.putalpha(ring.getchannel("A").point(
                lambda v, _p=p: int(v * (1.0 - _p) * 0.9)))
            rx, ry = int(cx * scale), int(cy * scale)
            frame.alpha_composite(ring, (rx - r, ry - r))
            # 右键/中键：环旁贴同色键名签，随环一起消失
            tag = _click_tag(btn, max(14, int(round(size * max(0.6, scale)))))
            if tag is not None:
                tx = min(fw - tag.width - 2, rx + r + 6)
                ty = max(2, ry - r - tag.height - 2)
                if tx < 2:
                    tx = max(2, rx - r - tag.width - 6)
                frame.alpha_composite(tag, (tx, ty))

    # ---- 按下瞬间特效（v2.13：不传 presses 时这段整块跳过）----
    arrow_k = 1.0
    if presses and fx_sec > 0 and now is not None:
        best = None
        for c in presses:
            try:
                ts, cx, cy = float(c[0]), float(c[1]), float(c[2])
                btn = str(c[3]) if len(c) > 3 else "left"
            except Exception:
                continue
            age = now - ts
            if 0 <= age < fx_sec and (best is None or age < best[0]):
                best = (age, cx, cy, btn)
        if best is not None:
            age, cx, cy, btn = best
            u = 1.0 - age / float(fx_sec)
            # 放大倍数只取 4 档：arrow() 按尺寸缓存，逐帧连续尺寸会撑爆缓存
            arrow_k = 1.0 + 0.28 * (int(u * 3) / 3.0)
            r = int(round((12 + 30 * (1.0 - u)) * max(0.6, scale)))
            col = click_color if btn == "left" else \
                BTN_COLORS.get(btn, click_color)
            fl = _flash(max(8, r * 2), col, int(220 * u))
            fx, fy = int(cx * scale), int(cy * scale)
            frame.alpha_composite(fl, (fx - r, fy - r))

    # ---- 箭头 ----
    if -2 <= x <= fw + 2 and -2 <= y <= fh + 2:
        cur = None
        custom = _custom_path()
        if custom:
            try:
                cur = Image.open(custom).convert("RGBA")
                ratio = (size * arrow_k * max(0.6, scale)) / max(1, cur.height)
                cur = resample.resize_rgba(
                    cur, (max(4, int(cur.width * ratio)),
                          max(4, int(cur.height * ratio))))
            except Exception:
                cur = None
        if cur is None:
            cur, dx, dy = arrow(size * arrow_k, color, max(0.6, scale))
        else:
            dx, dy = 0, 0
        frame.alpha_composite(cur, (int(x - dx), int(y - dy)))
    return frame.convert("RGB")


def _custom_path() -> str:
    """设置里可以指定自己的光标 PNG（不做就返回空串）。"""
    p = os.environ.get("STEPGUIDE_CURSOR_PNG", "")
    return p if p and os.path.isfile(p) else ""


def _click_tag(btn: str, px: int):
    """右键/中键的键名签：用该键的专属颜色；左键返回 None（画面干净）。"""
    text = _BTN_LABELS.get(str(btn))
    if not text:
        return None
    try:
        return _btn_tag_layer(text, px, color=BTN_COLORS[btn])
    except Exception:
        return None
