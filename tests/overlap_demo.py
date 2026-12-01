# -*- coding: utf-8 -*-
"""生成标注重叠修复的真实感对比图（mock 界面 + 一页多次点击）。

输出：tests/_overlap_demo.png
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image, ImageDraw

from app.core import annotate as A

W, H = 1100, 640
ACCENT = (46, 110, 210)


def _font(size):
    return A._font(size)


def mock_ui():
    """画一个像样的桌面窗口：标题栏 + 工具条 + 列表 + 底部按钮。"""
    im = Image.new("RGB", (W, H), (238, 241, 245))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([40, 30, W - 40, H - 34], radius=10, fill=(255, 255, 255),
                        outline=(206, 213, 222), width=2)
    d.rounded_rectangle([40, 30, W - 40, 84], radius=10, fill=(247, 249, 252))
    d.line([40, 84, W - 40, 84], fill=(210, 217, 226), width=2)
    d.text((62, 46), "库存管理 - 出库单", font=_font(17), fill=(40, 46, 56))

    # 工具条按钮
    for i, label in enumerate(("新建", "保存", "打印", "导出", "设置")):
        x = 62 + i * 92
        d.rounded_rectangle([x, 104, x + 78, 142], radius=7,
                            fill=(246, 248, 251), outline=(208, 216, 226))
        d.text((x + 16, 113), label, font=_font(15), fill=(64, 74, 88))

    # 列表表头与行
    d.rectangle([62, 168, W - 62, 200], fill=(238, 243, 250))
    for i, t in enumerate(("物料编码", "名称", "数量", "库位")):
        d.text((78 + i * 232, 176), t, font=_font(14), fill=(70, 82, 98))
    for r in range(6):
        y = 200 + r * 44
        d.rectangle([62, y, W - 62, y + 44],
                    fill=(255, 255, 255) if r % 2 == 0 else (250, 251, 253))
        d.line([62, y + 44, W - 62, y + 44], fill=(232, 236, 242))
        d.text((78, y + 13), "M-%04d" % (1023 + r), font=_font(14), fill=(90, 100, 114))
        d.text((310, y + 13), "压铸件 %d" % (r + 1), font=_font(14), fill=(90, 100, 114))
        d.text((542, y + 13), str(12 + r * 3), font=_font(14), fill=(90, 100, 114))
        d.rectangle([770, y + 12, 890, y + 32], outline=(212, 219, 228))
        d.text((782, y + 13), "A-%02d" % (r + 1), font=_font(13), fill=(120, 130, 144))

    d.rounded_rectangle([W - 250, H - 100, W - 130, H - 62], radius=7,
                        fill=ACCENT)
    d.text((W - 232, H - 94), "提交出库", font=_font(15), fill=(255, 255, 255))
    d.rounded_rectangle([W - 118, H - 100, W - 62, H - 62], radius=7,
                        fill=(246, 248, 251), outline=(208, 216, 226))
    d.text((W - 106, H - 94), "取消", font=_font(15), fill=(80, 90, 104))
    return im


def old_render(shot, clicks, size):
    """v1.8 之前：固定偏移，直接叠。"""
    ov = Image.new("RGBA", shot.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    for c in clicks:
        A._draw_marker(d, ov, shot.width, shot.height,
                       c["x"], c["y"], c["n"], "cursor", size, "#e74c3c", "")
    return Image.alpha_composite(shot.convert("RGBA"), ov).convert("RGB")


def label(img, text, color=(30, 32, 36)):
    band = Image.new("RGB", (img.width, 34), color)
    d = ImageDraw.Draw(band)
    d.text((14, 9), text, font=A._font(16), fill=(255, 255, 255))
    out = Image.new("RGB", (img.width, img.height + 34), (255, 255, 255))
    out.paste(band, (0, 0))
    out.paste(img, (0, 34))
    return out


def main():
    shot = mock_ui()
    size = A.DEFAULT_SIZE
    # 工具条上连点 4 次（挨得很近）+ 列表里一次 + 提交按钮一次
    clicks = [
        {"x": 168, "y": 122, "n": 1},
        {"x": 178, "y": 126, "n": 2},
        {"x": 190, "y": 131, "n": 3},
        {"x": 201, "y": 136, "n": 4},
        {"x": 500, "y": 300, "n": 5},
        {"x": W - 196, "y": H - 84, "n": 6},
    ]
    old = label(old_render(shot, clicks, size),
                "之前：编号固定偏移，挨得近就叠成一坨，看不清点了哪里")
    new = A.annotate(shot, clicks=clicks, number=1, keys_text="第 6 步",
                     style="cursor", size=size)
    new = label(new, "现在：编号互相让开 + 引线指回点击点，同片区域只留一个箭头")

    gap = 18
    canvas = Image.new("RGB", (W, (old.height + new.height + gap)), (255, 255, 255))
    canvas.paste(old, (0, 0))
    canvas.paste(new, (0, old.height + gap))
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_overlap_demo.png")
    canvas.save(p)
    print("saved", p, canvas.size)


if __name__ == "__main__":
    main()
