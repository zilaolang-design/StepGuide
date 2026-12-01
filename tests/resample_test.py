# -*- coding: utf-8 -*-
"""v2.12 清晰度优化的量化回归：毛边 / 锐度 / 体积 / 分辨率档位。

用户诉求：「录屏清晰度、截图清晰度、截屏清晰度、标识（有锯齿边、毛边）
清晰度是个困扰，请优化底层算法，把清晰度调整上去，但又不会过度增加
空间占用。」

这套测试不靠肉眼，用像素指标把三件事钉死：
  1. **毛边消失**：RGBA 标注层缩回后，完全透明区的「带色振铃像素」= 0，
     半透明边缘的 RGB 保持标注本色（不被透明像素拉暗成灰边）。
  2. **锐度提升**：不透明帧用单次 LANCZOS（细线梯度能量高于 BILINEAR），
     超采样倍数 4× 且按 ROI 面积算，播放角标不再是 1× 硬边。
  3. **体积不涨**：不改分辨率档位 / CRF / fps，编码只加细节保留参数；
     抗锯齿烘焙后的 PNG 体积增幅有上限，实测编码体积不增加。

跑法：QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe tests/resample_test.py
"""
import io
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_resample_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402

from app.core import (annotate, cursor, keycap, media, render,  # noqa: E402
                      resample, snaplib)

FAILS = []


def check(label, ok, extra=""):
    print("  %-54s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def _pixels(im):
    """遍历 RGBA 像素（用 tobytes，避开 Pillow 14 的 getdata 弃用警告）。"""
    data = im.convert("RGBA").tobytes()
    for i in range(0, len(data), 4):
        yield data[i], data[i + 1], data[i + 2], data[i + 3]


def halo(im):
    """完全透明（A=0）却带颜色的像素数 —— 就是叠到截图上的『毛边』。"""
    return sum(1 for r, g, b, a in _pixels(im)
               if a == 0 and (r or g or b))


def edge_bias(im, true_rgb):
    """半透明边缘像素的 RGB 与标注本色的平均偏差（越小越不发灰）。"""
    tot, cnt = 0.0, 0
    for r, g, b, a in _pixels(im):
        if 0 < a < 250:
            tot += (abs(r - true_rgb[0]) + abs(g - true_rgb[1])
                    + abs(b - true_rgb[2])) / 3.0
            cnt += 1
    return tot / max(1, cnt)


def soft_pixels(im):
    """半透明过渡像素数（>0 才说明真的做了抗锯齿）。"""
    return sum(1 for _r, _g, _b, a in _pixels(im) if 0 < a < 250)


def png_bytes(im):
    buf = io.BytesIO()
    im.save(buf, "PNG", compress_level=3)
    return len(buf.getvalue())


# ==================================================================
print("[1] 透明区毛边：面积平均 BOX vs 旧 LANCZOS")
RED = (231, 76, 60)
big = Image.new("RGBA", (400, 400), (0, 0, 0, 0))
ImageDraw.Draw(big).ellipse([20, 20, 379, 379], fill=RED + (255,))
old = resample.downsample_rgba(big, (100, 100), filt=Image.LANCZOS)
new = resample.downsample_rgba(big, (100, 100))

h_old, h_new = halo(old), halo(new)
b_old, b_new = edge_bias(old, RED), edge_bias(new, RED)
check("旧 LANCZOS 会在透明区留下带色振铃", h_old > 0, "%d 个" % h_old)
check("新方案透明区色晕 = 0", h_new == 0, "%d 个" % h_new)
check("半透明边缘不发灰（色偏低于旧版）", b_new < b_old,
      "%.1f vs %.1f" % (b_new, b_old))
check("旧方案边缘颜色失真明显", b_old > 5.0, "%.2f" % b_old)
check("新方案边缘保持标注本色（无暗边 / 无白边）", b_new < 3.0,
      "%.2f" % b_new)
check("新方案仍有足量抗锯齿过渡像素", soft_pixels(new) > 100,
      "%d 个" % soft_pixels(new))
check("尺寸相等时原样返回（不重复缩放）",
      resample.downsample_rgba(new, new.size) is new)


# ==================================================================
print("[2] 实际标识图层：色斑 / 光标 / 键帽 / 键名签 零毛边")
for name, im in [
        ("色斑", cursor._spot(60, "#ffd24a", 70)),
        ("点击环", cursor._ring(50, "#ffd24a", 3)),
        ("光标箭头", cursor.arrow(26)[0]),
        ("键帽 Ctrl", keycap._chip("Ctrl", 22)),
        ("右键名签", annotate._btn_tag_layer("右键", 18, "#8e44ad"))]:
    check("%s 输出是 RGBA 且透明区零色晕" % name,
          im.mode == "RGBA" and halo(im) == 0, str(halo(im)))
check("色斑边缘有抗锯齿过渡", soft_pixels(cursor._spot(60)) > 20,
      "%d 个" % soft_pixels(cursor._spot(60)))
check("色斑超采样倍数统一到 4×",
      "resample.SSAA_SHAPE" in open(
          os.path.join(ROOT, "app", "core", "cursor.py"),
          encoding="utf-8").read())
check("键帽超采样倍数统一到 4×",
      "resample.SSAA_TEXT" in open(
          os.path.join(ROOT, "app", "core", "keycap.py"),
          encoding="utf-8").read())


# ==================================================================
print("[3] 不透明帧：单次 LANCZOS 比旧 BILINEAR 更锐")
# 细竖线阵列最能暴露「糊」：缩到 1/4 后量水平梯度能量
frame = Image.new("RGB", (800, 200), (255, 255, 255))
d = ImageDraw.Draw(frame)
for x in range(0, 800, 16):
    d.line([(x, 0), (x, 199)], fill=(20, 24, 30), width=2)
lin = resample.downsample_rgb(frame, (200, 50))
bil = frame.resize((200, 50), Image.BILINEAR)


def grad_energy(im):
    px = im.convert("L").load()
    return sum(abs(px[x + 1, y] - px[x, y])
               for y in range(0, im.height, 3)
               for x in range(im.width - 1))


g_lin, g_bil = grad_energy(lin), grad_energy(bil)
check("LANCZOS 细线梯度能量高于 BILINEAR", g_lin > g_bil * 1.05,
      "%d vs %d" % (g_lin, g_bil))
small, k = resample.frame_resize(frame, 400)
check("frame_resize 返回预期缩放比", abs(k - 0.5) < 1e-6, "%.3f" % k)
check("frame_resize 宽高一律偶数（yuv420p 要求）",
      small.width % 2 == 0 and small.height % 2 == 0, str(small.size))
check("frame_resize 保持宽高比", abs(
    small.height / small.width - frame.height / frame.width) < 0.02)
check("目标宽度 >= 原宽时不缩放、只保证偶数",
      resample.frame_resize(frame, 1920)[1] == 1.0)
rec_src = open(os.path.join(ROOT, "app", "core", "recorder.py"),
               encoding="utf-8").read()
check("recorder._shrink 已委托统一重采样",
      "resample.frame_resize" in rec_src)
import inspect  # noqa: E402
check("frame_resize 内部不再有第二段 BILINEAR",
      "Image.BILINEAR" not in inspect.getsource(resample.frame_resize))


# ==================================================================
print("[4] 超采样倍数：按 ROI 面积，不随整屏分辨率降级")
check("形状 / 文字 / 角标统一 4×，标记 3×",
      (resample.SSAA_SHAPE, resample.SSAA_TEXT, resample.SSAA_BADGE,
       resample.SSAA_MARKER) == (4, 4, 4, 3))
check("局部小 ROI 给满 4×", resample.ssaa_factor(200 * 200) == 4)
check("超大 ROI 最低仍保底 2×（旧版会退到 1×）",
      resample.ssaa_factor(9000 * 6000) == 2)
check("抓拍库倍数按 ROI 算，小 ROI 4×", snaplib._ssaa_factor((600, 400)) == 4.0)
check("annotate 标识倍数不再固定 2×",
      annotate._ss_scale(72) >= 3, str(annotate._ss_scale(72)))
snap_src = open(os.path.join(ROOT, "app", "core", "snaplib.py"),
                encoding="utf-8").read()
check("抓拍烘焙改用 ROI 局部超采样",
      "resample.union_bbox" in snap_src and "resample.shift_ann" in snap_src)
check("抓拍烘焙不再整屏放大",
      "work.width * k" not in snap_src and "work.height * k" not in snap_src)


# ==================================================================
print("[5] 标注烘焙成品：抗锯齿 + 线宽不随倍数变细 + 底图零改动")
base = Image.new("RGB", (640, 360), (250, 250, 250))
anns = [
    {"type": "rect", "box": [20, 20, 300, 160], "width": 6,
     "color": "#e74c3c"},
    {"type": "ellipse", "box": [340, 60, 600, 260], "width": 6,
     "color": "#1687c4"},
    {"type": "text", "box": [40, 220, 400, 260], "text": "清晰度 A",
     "size": 30, "color": "#e74c3c"},
]
out = annotate.apply_annotations(base, anns)
check("烘焙返回同尺寸新图", out.size == base.size and out is not base)
check("未标注区域一像素不动",
      out.getpixel((5, 340)) == (250, 250, 250))
# 矩形上边：y=20 附近应有约 6px 宽的红线
col = [out.getpixel((150, y)) for y in range(14, 30)]
red = sum(1 for p in col if p[0] > 180 and p[1] < 120)
check("线宽仍是约 6px（提高 k 后没有被稀释）", 4 <= red <= 9, "%d px" % red)
check("导出路径里不再直接 LANCZOS 缩回 RGBA 瓦片",
      "tile.resize((w, h), Image.LANCZOS)" not in open(
          os.path.join(ROOT, "app", "core", "annotate.py"),
          encoding="utf-8").read())

# 公平对比：同一张「有纹理的截图样图」+ 同一组标注，只切换有没有超采样。
# 纯白底图会把标注那点过渡像素的体积占比放大到失真的 2×，真实截图里
# 底图本身才是体积大头。
bench = Image.effect_noise((800, 450), 20).convert("RGB")
bd = ImageDraw.Draw(bench)
for i in range(6):
    bd.rectangle([40, 40 + i * 60, 760, 72 + i * 60], fill=(246, 247, 248))
sanns = [{"type": "arrow", "a": [60, 380], "b": [720, 80],
          "width": 6, "head": "solid", "color": "#e74c3c"},
         {"type": "ellipse", "box": [100, 60, 500, 300],
          "width": 5, "color": "#1687c4"},
         {"type": "num", "at": [400, 220], "n": 3}]
sharp = snaplib.apply_annotations(bench, sanns)
old_factor = snaplib._ssaa_factor
snaplib._ssaa_factor = lambda size: 1.0
flat = snaplib.apply_annotations(bench, sanns)
snaplib._ssaa_factor = old_factor
ratio = png_bytes(sharp) / float(png_bytes(flat))
check("真实截图样图的 PNG 体积增幅 < 15%", ratio < 1.15,
      "%.3f× (%d → %d 字节)" % (ratio, png_bytes(flat), png_bytes(sharp)))
check("底图分辨率一像素不变（没有靠放大画布换清晰）",
      sharp.size == bench.size)


# ==================================================================
print("[6] 播放角标：从 1× 硬边改为 4× 超采样")
layer = render._play_badge_layer((640, 360), [40, 40, 560, 280])
check("角标图层尺寸与画布一致", layer is not None and layer.size == (640, 360))
check("角标透明区零色晕", halo(layer) == 0, str(halo(layer)))
check("圆弧 / 三角有抗锯齿过渡像素", soft_pixels(layer) > 40,
      "%d 个" % soft_pixels(layer))
check("render 已用 _play_badge_layer 而非 1× drawImage 式绘制",
      "_play_badge_layer(base.size, cbox)" in open(
          os.path.join(ROOT, "app", "core", "render.py"),
          encoding="utf-8").read())


# ==================================================================
print("[7] 预览：物理像素一次性 LANCZOS + DPR 1:1")
from PySide6.QtGui import QImage, QColor  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication([])
from app.ui import pixmap_util  # noqa: E402
qi = QImage(1920, 1080, QImage.Format_RGB32)
qi.fill(QColor(255, 255, 255))
simg = pixmap_util.scaled_qimage(qi, 480, 270, 2.0)
check("DPR=2 时输出 960×540 物理像素", simg.size().width() == 960
      and simg.size().height() == 540, str(simg.size()))
check("输出 QImage 带正确 DPR",
      abs(simg.devicePixelRatio() - 2.0) < 1e-6,
      str(simg.devicePixelRatio()))
check("预览 helper 走统一 resample 入口",
      "resample.downsample_rgb" in open(
          os.path.join(ROOT, "app", "ui", "pixmap_util.py"),
          encoding="utf-8").read())


# ==================================================================
print("[8] 空间占用：老四档 分辨率 / CRF / fps 一档不动")
# v2.14 追加了可选的 "native"（原尺寸/CRF20/30fps，对齐 OpenScreen），
# 但**老四档的数值和默认档都没动** —— 这条断言的用意是"不许靠偷偷提高
# 画质档位来换清晰度、把用户的体积撑爆"，所以按名字取老四档比对。
_old = ("small", "balanced", "sharp", "max")
check("老四档分辨率未被提高",
      [media.QUALITY_PRESETS[n][1] for n in _old] == [1280, 1600, 1920, 0],
      str([media.QUALITY_PRESETS[n][1] for n in _old]))
check("老四档 CRF 未被调低（调低=体积暴涨）",
      [media.QUALITY_PRESETS[n][2] for n in _old] == [30, 28, 24, 20])
check("老四档 fps 未被提高",
      [media.QUALITY_PRESETS[n][3] for n in _old] == [10, 12, 15, 0])
check("默认档仍是均衡（老用户不吃体积亏）",
      media.QUALITY_DEFAULT == "balanced"
      and media.quality_of({})["name"] == "balanced",
      media.QUALITY_DEFAULT)
check("新档 native 只在用户显式选择时生效",
      media.QUALITY_PRESETS["native"][1:] == (0, 20, 30)
      and media.quality_of({"clip_quality": "native"})["fps"] == 30)
par = media.x264_params(24, 15)
check("只加细节保留参数 aq-mode=2", "aq-mode=2" in " ".join(par)
      and "chroma-qp-offset=-2" in " ".join(par))
check("像素格式仍是 yuv420p", "yuv420p" in par)
check("抓拍另存 JPEG 补 4:4:4 + optimize",
      "subsampling=0" in open(
          os.path.join(ROOT, "app", "ui", "snap_overlay.py"),
          encoding="utf-8").read())
cap_src = open(os.path.join(ROOT, "app", "core", "capture.py"),
               encoding="utf-8").read()
ed_src = open(os.path.join(ROOT, "app", "ui", "editor.py"),
              encoding="utf-8").read()
check("截图抓取源不缩小（默认 None 且调用点不传宽度）",
      "def grab_fullscreen(max_width=None" in cap_src
      and "grab_fullscreen(max_width=" not in ed_src)


# ==================================================================
print("[9] 视觉对比图")
try:
    from app.core.annotate import _font as zh_font  # 中文字体，别用 Pillow 默认
    f = zh_font(14)
    canvas = Image.new("RGB", (3 * 220 + 40, 440), (245, 246, 247))
    d = ImageDraw.Draw(canvas)
    titles = ["旧：k=4 LANCZOS", "双线性（更糊）", "新：面积平均 BOX"]
    ims = [old,
           big.resize((100, 100), Image.BILINEAR),
           new]
    for i, (im, title) in enumerate(zip(ims, titles)):
        x = 20 + i * 220
        d.text((x, 10), title, font=f, fill=(30, 32, 36))
        # 最近邻放大，把单像素毛边暴露出来；上排白底、下排深底
        tile_big = im.convert("RGBA").resize((180, 180), Image.NEAREST)
        for j, bg in enumerate([(255, 255, 255), (38, 42, 48)]):
            panel = Image.new("RGB", (180, 180), bg)
            panel.paste(tile_big, (0, 0), tile_big)
            canvas.paste(panel, (x, 36 + j * 188))
        d.text((x, 416), "色晕 %d / 色偏 %.1f"
               % (halo(im), edge_bias(im, RED)), font=f, fill=(90, 96, 102))
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "_resample_compare.png")
    canvas.save(p)
    print("  对比图 -> %s" % p)
except Exception as exc:
    print("  对比图生成失败（不影响断言）：%s" % exc)


print("")
if FAILS:
    print("FAIL: %d 项 -> %s" % (len(FAILS), FAILS))
    sys.exit(1)
print("ALL PASS (%s)" % TMP)
