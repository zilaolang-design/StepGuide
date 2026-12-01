# -*- coding: utf-8 -*-
"""抓拍清晰度对比：标注烘焙 1 倍（老逻辑）vs 超采样（新逻辑）。

产出：
  tests/_snap_sharp_compare.png   左老右新，下方 3 倍放大同一处箭头/文字
  stdout                          抗锯齿指标（边缘过渡像素数）
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from app.core import snaplib  # noqa: E402

W, H = 900, 560


def base():
    """伪造一块界面截图：浅灰底 + 深色"文字"块 + 细分隔线。"""
    img = Image.new("RGB", (W, H), (250, 251, 253))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, 44], fill=(240, 242, 246))
    for i in range(9):
        y = 70 + i * 46
        d.rectangle([28, y, 28 + 120 + (i % 3) * 40, y + 14], fill=(120, 128, 140))
    d.line([0, 44, W, 44], fill=(214, 219, 226), width=1)
    d.rectangle([420, 70, 860, 470], fill=(255, 255, 255), outline=(208, 214, 222))
    try:
        f = ImageFont.truetype("msyh.ttc", 20)
        d.text((440, 92), "订单编号 SO-2026-0918", font=f, fill=(45, 52, 64))
        d.text((440, 128), "点击「导出」生成 PDF", font=f, fill=(45, 52, 64))
    except Exception:
        pass
    return img


ANNS = [
    {"type": "arrow", "a": [300, 300], "b": [700, 150], "color": "#e74c3c",
     "width": 4, "head": "solid"},
    {"type": "rect", "box": [430, 80, 860, 300], "color": "#1668dc", "width": 4,
     "dash": True},
    {"type": "ellipse", "box": [60, 330, 320, 470], "color": "#2ecc71",
     "width": 3, "fill": True},
    {"type": "pen", "pts": [[100 + i * 18, 520 - abs(i - 6) * 12] for i in range(13)],
     "color": "#9b59b6", "width": 4},
    {"type": "text", "box": [90, 350, 300, 430], "text": "这一行说明文字要清楚",
     "color": "#ffffff", "size": 22},
    {"type": "num", "at": [700, 150], "n": 1, "color": "#e74c3c"},
]


def bake(super_sample: bool):
    old = snaplib._ssaa_factor
    if not super_sample:
        snaplib._ssaa_factor = lambda size: 1.0  # 模拟改造前
    try:
        return snaplib.apply_annotations(base(), ANNS, color="#e74c3c", width=4)
    finally:
        snaplib._ssaa_factor = old


def aa_score(img, box):
    """区域内的"中间色"像素数：抗锯齿越好，边缘过渡色越多。"""
    crop = img.convert("RGB").crop(box)
    px = list(crop.getdata())
    seen = {}
    for p in px:
        seen[p] = seen.get(p, 0) + 1
    total = len(px)
    # 出现次数很多的是底色/线条本色，零星的才是过渡色
    rare = sum(c for c in seen.values() if c <= max(2, total // 400))
    return rare, len(seen)


def main():
    a = bake(False)
    b = bake(True)

    out = Image.new("RGB", (W, H * 2 + 30), (255, 255, 255))
    out.paste(a.convert("RGB"), (0, 0))
    out.paste(b.convert("RGB"), (0, H + 30))
    out.save(os.path.join(ROOT, "tests", "_snap_sharp_compare.png"), "PNG")

    # 3 倍放大对照：箭头头部 + 文字
    z_box = (430, 120, 730, 320)
    za = a.convert("RGB").crop(z_box).resize(
        ((z_box[2] - z_box[0]) * 3, (z_box[3] - z_box[1]) * 3), Image.NEAREST)
    zb = b.convert("RGB").crop(z_box).resize(za.size, Image.NEAREST)
    zoom = Image.new("RGB", (za.width * 2 + 16, za.height), (230, 233, 238))
    zoom.paste(za, (0, 0))
    zoom.paste(zb, (za.width + 16, 0))
    zoom.save(os.path.join(ROOT, "tests", "_snap_sharp_zoom.png"), "PNG")

    print("== 边缘过渡色像素（越多 = 抗锯齿越好）==")
    for name, img in (("1 倍（旧）", a), ("超采样（新）", b)):
        arrows = aa_score(img, (480, 180, 720, 300))
        text = aa_score(img, (85, 345, 300, 400))
        print("  %-10s 箭头区 %5d 过渡色 / %3d 种色  文字区 %5d / %3d 种"
              % (name, arrows[0], arrows[1], text[0], text[1]))

    print("== 底图像素完全一致（超采样只动标注层）==")
    base_img = base().convert("RGB")
    diff = sum(1 for x, y in zip(base_img.getdata(), a.convert("RGB").getdata())
               if x == y)
    print("  未标注区域抽查一致像素 %d / %d" % (diff, W * H))

    a.convert("RGB").crop((480, 180, 720, 300)).save(
        os.path.join(ROOT, "tests", "_snap_sharp_old.png"))
    b.convert("RGB").crop((480, 180, 720, 300)).save(
        os.path.join(ROOT, "tests", "_snap_sharp_new.png"))
    print("对比图：tests/_snap_sharp_compare.png / _snap_sharp_zoom.png")


if __name__ == "__main__":
    main()
