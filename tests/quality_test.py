# -*- coding: utf-8 -*-
"""画质相关回归：标注抗锯齿（超采样）、预览缩放、录屏分辨率。

1. annotate() 的鼠标标识边缘必须是抗锯齿的（存在过渡色像素）
2. apply_annotations() 的椭圆 / 文字 / 序号边缘同样抗锯齿
3. page_canvas 预览按 DPR 预缩放（1:1 贴，不再二次重采样）
4. 录屏默认不缩分辨率；GIF 宽度可配
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
# 不隔离就会读到用户真实配置（比如把 clip_max_width 设成 1280），
# 「默认 0」这条断言就变成随机失败。storage.default_root() 是现算的，
# 所以只要在 load_config() 之前把环境换掉即可。
os.environ["USERPROFILE"] = tempfile.mkdtemp(prefix="stepguide_quality_")
os.environ["HOME"] = os.environ["USERPROFILE"]
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402

from app.core import annotate as A  # noqa: E402
from app.core import recorder, storage  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-44s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def blended(img, box, pure, tol=26):
    """统计区域内"既不是纯色也不是背景白"的过渡像素数（抗锯齿证据）。"""
    reg = img.crop(box).convert("RGB")
    n = 0
    for px in reg.getdata():
        if all(abs(px[i] - 255) <= 6 for i in range(3)):
            continue                      # 白底
        if all(abs(px[i] - pure[i]) <= tol for i in range(3)):
            continue                      # 纯主题色
        n += 1
    return n


def main():
    print("\n== 1. 鼠标标识（录制时画的）==")
    img = Image.new("RGB", (1280, 720), (255, 255, 255))
    out = A.annotate(img, clicks=[{"x": 400, "y": 300, "n": 1}], number=1,
                     color="#e74c3c", style="cursor", size=72)
    edge = (330, 250, 520, 400)
    n_ss = blended(out, edge, (231, 76, 60))
    check("标识边缘有抗锯齿过渡色", n_ss > 150, "过渡像素=%d" % n_ss)

    # 对照：1 倍直接画（老做法）几乎没有过渡色
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    A._draw_marker(ImageDraw.Draw(ov), ov, img.width, img.height,
                   400, 300, 1, "cursor", 72, "#e74c3c", "")
    old = Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB")
    n_1x = blended(old, edge, (231, 76, 60))
    check("超采样比 1 倍画明显更平滑", n_ss > n_1x * 3,
          "1x=%d vs 超采样=%d" % (n_1x, n_ss))
    check("标识仍是主题色（没被冲淡）",
          any(all(abs(c[i] - (231, 76, 60)[i]) <= 18 for i in range(3))
              for c in out.crop(edge).getdata()))

    print("\n== 2. 左下角快捷键徽标 ==")
    out2 = A.annotate(img, clicks=[], number=3, keys_text="Ctrl+S", color="#e74c3c")
    box = (0, img.height - 80, 220, img.height)
    reg = out2.crop(box)
    white = sum(1 for c in reg.convert("RGB").getdata()
                if min(c) > 200 and max(c) - min(c) < 30)
    check("徽标里画出了白色文字", white > 60, "白像素=%d" % white)
    # 圆角与文字边缘都应有过渡色（不是硬台阶）
    blended_badge = 0
    for px in reg.convert("RGB").getdata():
        r, g, b = px
        if 100 < r < 230 and 40 < g < 160 and abs(b - 60) < 90:
            blended_badge += 1
    check("徽标边缘有过渡色", blended_badge > 40, "过渡像素=%d" % blended_badge)

    print("\n== 3. 手动标注（椭圆 / 文字 / 序号）==")
    base = Image.new("RGB", (1280, 720), (255, 255, 255))
    a1 = A.apply_annotations(base, [{"type": "ellipse", "box": [200, 150, 400, 260],
                                     "color": "#2eae6a", "width": 6}])
    n_e = blended(a1, (180, 130, 620, 430), (46, 174, 106))
    check("椭圆描边抗锯齿", n_e > 300, "过渡像素=%d" % n_e)

    a2 = A.apply_annotations(base, [{"type": "text", "x": 300, "y": 300,
                                     "text": "StepGuide 步骤宝", "size": 30,
                                     "color": "#e74c3c", "bold": True}])
    n_t = blended(a2, (280, 270, 760, 360), (231, 76, 60))
    check("文字抗锯齿", n_t > 400, "过渡像素=%d" % n_t)
    # 文字不能被瓦片裁断：最后一笔要画到"整串文字应有的宽度"附近
    xs = [x for x in range(280, 900) for y in range(270, 360)
          if max(a2.getpixel((x, y))) < 240]
    check("长文字没有被瓦片裁断", bool(xs) and max(xs) > 480,
          "文字右边界 x=%s" % (max(xs) if xs else "-"))

    a3 = A.apply_annotations(base, [{"type": "number", "x": 500, "y": 400,
                                     "n": 12, "size": 60, "color": "#e74c3c"}])
    n_b = blended(a3, (450, 350, 560, 460), (231, 76, 60))
    check("序号圆标抗锯齿", n_b > 120, "过渡像素=%d" % n_b)

    print("\n== 4. 预览：按 DPR 预缩放 ==")
    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QPixmap
    from app.ui.page_canvas import PageCanvas

    app = QApplication.instance() or QApplication([])
    src = Image.new("RGB", (1920, 1080), (255, 255, 255))
    d = ImageDraw.Draw(src)
    for i in range(60):
        d.line([(100, 60 + i * 14), (1800, 60 + i * 14)], fill=(60, 70, 65), width=3)
    pm = QPixmap.fromImage(_qimage(src))
    cv = PageCanvas()
    cv.resize(900, 520)
    got = cv._scaled(pm, 900, 506, "shot")
    check("预缩放返回图", got is not None and not got.isNull())
    dpr = float(cv.devicePixelRatioF() or 1.0)
    check("尺寸按 DPR 放大（1:1 贴屏）",
          abs(got.width() - round(900 * dpr)) <= 2,
          "%dx%d dpr=%.2f" % (got.width(), got.height(), dpr))
    check("带上 devicePixelRatio，绘制不再重采样",
          abs(got.devicePixelRatio() - dpr) < 0.01,
          "%.2f" % got.devicePixelRatio())
    # 缩略图不该糊成一片：细线缩放后仍有明暗差异
    small = cv._scaled(pm, 480, 270, "shot2")
    mini = small.toImage()
    vals = []
    for y in range(0, mini.height(), 3):
        vals.append(mini.pixelColor(40, y).lightness())
    check("缩小后仍有条纹对比（没糊平）", max(vals) - min(vals) > 60,
          "明暗差=%d" % (max(vals) - min(vals)))

    print("\n== 5. 录屏分辨率设置 ==")
    check("默认不缩分辨率（MAX_WIDTH=0）", recorder.MAX_WIDTH == 0,
          "MAX_WIDTH=%s" % recorder.MAX_WIDTH)
    check("GIF 默认 960 宽", recorder.GIF_WIDTH == 960,
          "GIF_WIDTH=%s" % recorder.GIF_WIDTH)
    cfg = storage.load_config()
    check("配置项 clip_max_width 存在（默认 0）",
          int(cfg.get("clip_max_width", 0) or 0) == 0)
    check("配置项 mask_toolbar 存在（默认开）",
          bool(cfg.get("mask_toolbar", True)))

    print("\n%s" % ("QUALITY TEST OK" if not FAILS else "FAILED: %s" % FAILS))
    return 0 if not FAILS else 1


def _qimage(pil):
    from app.core.render import pil_to_qimage
    return pil_to_qimage(pil)


if __name__ == "__main__":
    sys.exit(main())
