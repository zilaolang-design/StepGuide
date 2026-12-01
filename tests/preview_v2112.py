# -*- coding: utf-8 -*-
"""v2.11.2 预览：①每次点击都带「点＋引线」②鼠标色斑改成白环＋实心色盘。

出图到 tests/_out/：
  v2112_markers.png —— 六种标识样式各画 3 次点击，逐一看有没有点＋引线
  v2112_spot.png    —— 色斑单独放大（新旧对比）
  v2112_spot_ctx.png—— 色斑压在深色/文字背景上的实际效果
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp(prefix="stepguide_prev2112_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from app.core import annotate as A  # noqa: E402
from app.core import cursor as C  # noqa: E402

OUT = os.path.join(ROOT, "tests", "_out")
os.makedirs(OUT, exist_ok=True)


def bg(w=760, h=520):
    img = Image.new("RGB", (w, h), (247, 249, 251))
    d = ImageDraw.Draw(img)
    for i in range(6):
        y = 40 + i * 70
        d.rectangle([30, y, 360, y + 46], fill=(255, 255, 255), outline=(216, 224, 230))
        d.text((46, y + 16), "menu item %d" % (i + 1), fill=(90, 100, 112))
    for i in range(4):
        y = 60 + i * 110
        d.rectangle([420, y, 720, y + 90], fill=(252, 252, 250),
                    outline=(222, 228, 232))
    return img


CLICKS = [{"x": 250, "y": 58, "n": 1},
          {"x": 275, "y": 96, "n": 2},
          {"x": 150, "y": 150, "n": 3},
          {"x": 300, "y": 190, "n": 4},
          {"x": 60, "y": 210, "n": 5}]


def sheet():
    rows = [st for st, _ in A.MARKER_STYLES if st != "custom"]
    cell_w, cell_h = 380, 260
    cols = 3
    rows_n = (len(rows) + cols - 1) // cols
    sheet_img = Image.new("RGB", (cell_w * cols, cell_h * rows_n), (238, 241, 244))
    sd = ImageDraw.Draw(sheet_img)
    for i, st in enumerate(rows):
        cx, cy = (i % cols) * cell_w, (i // cols) * cell_h
        out = A.annotate(bg(360, 240), clicks=CLICKS[:4], number=1,
                         keys_text="", style=st, size=64)
        out = out.resize((cell_w - 8, cell_h - 30), Image.LANCZOS)
        sheet_img.paste(out, (cx + 4, cy + 26))
        sd.rectangle([cx + 4, cy + 26, cx + cell_w - 5, cy + cell_h - 5],
                     outline=(206, 214, 220))
        try:
            f = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 15)
        except Exception:
            f = None
        label = dict(A.MARKER_STYLES).get(st, st)
        sd.text((cx + 10, cy + 6), "%s  (%s)" % (label, st), fill=(60, 72, 84), font=f)
    p = os.path.join(OUT, "v2112_markers.png")
    sheet_img.save(p)
    print("  ->", p, sheet_img.size)


def spot_demo():
    # 新旧对比：左旧（柔边）右新
    D = 140
    canvas = Image.new("RGB", (D * 4, D * 2 + 40), (255, 255, 255))
    # 旧做法现场重算
    old = Image.new("RGBA", (D * 2, D * 2), (0, 0, 0, 0))
    od = ImageDraw.Draw(old)
    pad = int(D * 2 * 0.04)
    od.ellipse([pad, pad, D * 2 - pad - 1, D * 2 - pad - 1],
               fill=C._hex_rgba("#f39c12", 70))
    from PIL import ImageFilter
    old = old.filter(ImageFilter.GaussianBlur(D * 2 * 0.08)).resize((D, D), Image.LANCZOS)
    new = C._spot(D, "#f39c12", 70)
    for i, im in enumerate((old, new)):
        canvas.paste(im, (20 + i * (D + 30), 20), im)
    d = ImageDraw.Draw(canvas)
    try:
        f = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 16)
    except Exception:
        f = None
    d.text((20, D + 28), "旧：高斯柔化（糊成一团）", fill=(70, 80, 92), font=f)
    d.text((20 + D + 30, D + 28), "新：白环＋淡色盘（同序号观感）",
           fill=(70, 80, 92), font=f)
    p = os.path.join(OUT, "v2112_spot.png")
    canvas.save(p)
    print("  ->", p, canvas.size)


def spot_context():
    """压在深色窗口和文字上的实际效果。"""
    img = bg(620, 300)
    d = ImageDraw.Draw(img)
    d.rectangle([330, 30, 600, 270], fill=(32, 36, 42))
    try:
        f = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 17)
    except Exception:
        f = None
    for i in range(7):
        d.text((350, 50 + i * 28), "深色窗口里的正文第 %d 行" % (i + 1),
               fill=(226, 230, 236), font=f)
    for x, y in ((120, 120), (450, 90), (470, 210)):
        img = C.compose(img, (x, y), size=24, scale=1.0,
                        spot_color="#f39c12", spot_size=130, spot_alpha=70)
    d2 = ImageDraw.Draw(img)
    d2.text((20, 268), "色斑压在浅色列表与深色窗口上：边缘干净，能看清原文",
            fill=(70, 80, 92), font=f)
    p = os.path.join(OUT, "v2112_spot_ctx.png")
    img.save(p)
    print("  ->", p, img.size)


if __name__ == "__main__":
    print("生成预览图：")
    sheet()
    spot_demo()
    spot_context()
