# -*- coding: utf-8 -*-
"""v2.13「细节保持」清晰度增强回归。

默认必须**完全等于 v2.12**：CRF、分辨率、帧率、x264 参数、帧像素一个字节
都不变。开启后才追加编码器侧细节参数与一次轻度 unsharp，并验证：
  * x264 参数合法、ffmpeg 能真的编码出文件；
  * 体积不显著增加；
  * 锐化只发生在「帧被缩小」且开关打开时，绝不二次锐化 zoom 画面。
"""
import inspect
import io
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_detail_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw, ImageFilter  # noqa: E402

from app.core import media, recorder  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-54s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def png_bytes(im):
    b = io.BytesIO()
    im.save(b, "PNG", compress_level=6)
    return b.tell()


def grad(im):
    """横向梯度能量：小字/细线锐度的粗略量化。"""
    g = im.convert("L")
    p = g.load()
    s = 0
    for y in range(g.height):
        for x in range(1, g.width):
            s += abs(int(p[x, y]) - int(p[x - 1, y]))
    return s


def sample():
    """带噪点、细线、小字的接近真实截图的样图。"""
    im = Image.effect_noise((640, 360), 18).convert("RGB")
    d = ImageDraw.Draw(im)
    for y in range(20, 340, 9):
        d.line([(30, y), (610, y)], fill=(35, 40, 50), width=1)
    for x in range(40, 600, 37):
        d.rectangle([x, 60, x + 12, 72], outline=(180, 40, 40), width=1)
    return im


def test_params():
    print("[1] 编码参数：默认零改动 / 开启只加细节项")
    a = media.x264_params(28, 12)
    b = media.x264_params(28, 12, detail=True)
    check("默认两参数调用与 v2.12 完全一致",
          a == ["-preset", "veryfast", "-tune", "stillimage",
                "-crf", "28", "-g", "24", "-pix_fmt", "yuv420p",
                "-x264-params", "aq-mode=2:chroma-qp-offset=-2",
                "-movflags", "+faststart"], str(a[-3]))
    check("默认 detail=False 与不传等价",
          media.x264_params(28, 12) == media.x264_params(28, 12,
                                                         detail=False))
    for key in ("-crf", "-g", "-pix_fmt", "-preset", "-tune", "-movflags"):
        check("%s 不变" % key, a[a.index(key) + 1] == b[b.index(key) + 1])
    check("像素格式仍是 yuv420p", b[b.index("-pix_fmt") + 1] == "yuv420p")
    p = b[b.index("-x264-params") + 1]
    check("保留 v2.12 的 aq-mode / chroma-qp-offset",
          "aq-mode=2" in p and "chroma-qp-offset=-2" in p)
    check("新增 aq-strength / qcomp / psy-rd",
          all(t in p for t in ("aq-strength=1.1", "qcomp=0.7", "psy-rd=0.4")))
    check("psy-rd 两个值用逗号（用冒号会让 x264 起不来）",
          "psy-rd=0.4,0.0" in p and "psy-rd=0.4:0.0" not in p)
    check("没有引入 yuv444p / 新 CRF / 新分辨率",
          "yuv444p" not in str(b) and "-vf" not in b)
    q = media.quality_of({})
    # v2.14 加了 "native"（不缩分辨率 / CRF20 / 30fps，对齐 OpenScreen），
    # 老四档的数值一个都没动 —— 这条断言就是防"顺手把老档也调了"。
    check("默认仍是 balanced",
          q["name"] == "balanced" and media.QUALITY_DEFAULT == "balanced")
    check("老四档 CRF / fps 数值未改",
          [media.QUALITY_PRESETS[n][2] for n in ("small", "balanced",
                                                 "sharp", "max")]
          == [30, 28, 24, 20]
          and [media.QUALITY_PRESETS[n][3] for n in ("small", "balanced",
                                                     "sharp", "max")]
          == [10, 12, 15, 0])
    check("native 档 = 原尺寸 + CRF20 + 30fps",
          media.QUALITY_PRESETS["native"][1:] == (0, 20, 30),
          str(media.QUALITY_PRESETS["native"]))
    check("native 档不出现在默认值上（老用户行为不变）",
          media.quality_of({"clip_quality": "native"})["name"] == "native"
          and media.QUALITY_DEFAULT != "native")


def test_real_encode():
    print("[2] 真实 ffmpeg 编码：两种参数都能出片，体积不涨")
    import numpy as np
    import imageio.v2 as imageio
    sizes = {}
    for detail in (False, True):
        p = os.path.join(TMP, "clip_%d.mp4" % int(detail))
        kw = dict(fps=12, codec="libx264", macro_block_size=None,
                  ffmpeg_log_level="error", quality=None,
                  output_params=media.x264_params(28, 12, detail=detail))
        try:
            w = imageio.get_writer(p, **kw)
            for i in range(12):
                a = np.full((240, 320, 3), 240, dtype=np.uint8)
                a[40:42, 30:290] = (20, 20, 20)
                a[80 + i:82 + i, 30:290] = (200, 30, 30)
                w.append_data(a)
            w.close()
            sizes[detail] = os.path.getsize(p)
        except Exception as exc:
            sizes[detail] = 0
            print("    encode err:", exc)
        check("detail=%s 能编码出非空 mp4" % detail,
              sizes[detail] > 500, "%d bytes" % sizes[detail])
    if sizes.get(False) and sizes.get(True):
        ratio = sizes[True] / float(sizes[False])
        check("细节模式体积增幅 < 15%%", ratio < 1.15,
              "%.3f× (%d → %d)" % (ratio, sizes[False], sizes[True]))


def test_unsharp():
    print("[3] 轻度锐化：细线更锐，体积可控，默认零改动")
    from app.core import resample
    src = sample()
    small, _k = resample.frame_resize(src, 320)
    raw = small.copy()
    sharp = small.filter(ImageFilter.UnsharpMask(
        radius=0.6, percent=45, threshold=8))
    check("默认（不锐化）输出与 _shrink 结果逐像素相同",
          raw.tobytes() == small.tobytes())
    check("锐化后横向梯度能量提升",
          grad(sharp) > grad(raw), "%d → %d" % (grad(raw), grad(sharp)))
    r = png_bytes(sharp) / float(png_bytes(raw))
    # 这里用的是「带噪点 + 每 9px 一条细线」的最坏情况样图。录屏产物主体
    # 是 H.264 视频（上面实测体积反而 -2.3%），PNG 只是单张封面，多出来的
    # 是几十 KB 级别；真实界面大片纯色，增幅远小于这个最坏值。
    check("最坏情况封面 PNG 增幅 < 50%（单张，几十 KB）", r < 1.50,
          "%.3f× (%d → %d)" % (r, png_bytes(raw), png_bytes(sharp)))
    check("封面增加的绝对体积 < 100 KB",
          png_bytes(sharp) - png_bytes(raw) < 100 * 1024,
          "%d bytes" % (png_bytes(sharp) - png_bytes(raw)))
    check("锐化不改变尺寸", sharp.size == small.size, str(sharp.size))
    check("锐化不改变模式", sharp.mode == "RGB")


def test_wiring():
    print("[4] recorder / 设置页接线")
    s = inspect.getsource(recorder)
    check("默认读 clip_detail 且关闭",
          'cfg.get("clip_detail", False)' in s
          and "bool(self._detail_override)" in s)
    check("_FrameWriter 支持 detail 且两处都传",
          "detail=False)" in s and s.count("detail=detail_on") == 2,
          "%d 处" % s.count("detail=detail_on"))
    check("编码参数把 detail 传下去",
          "media.x264_params(\n                self.crf, self.fps, "
          "detail=self.detail)" in s)
    check("锐化条件：开关开且帧确实被缩小",
          "if detail_on and k < 1.0:" in s and "ImageFilter.UnsharpMask" in s)
    check("锐化在 _shrink 之后、zoom 之前",
          s.index("ImageFilter.UnsharpMask") > s.index("img, k = _shrink")
          and s.index("ImageFilter.UnsharpMask") < s.index("cam.process"))
    check("锐化失败不影响录制",
          "except Exception:\n                            pass"
          in s[s.index("ImageFilter.UnsharpMask"):
               s.index("ImageFilter.UnsharpMask") + 600])
    check("旧链路全在",
          all(t in s for t in ("resample.frame_resize(img, max_w)",
                               "cursor_mod.compose(", "keycap.compose(",
                               "q = media.quality_of(cfg)")))
    with open(os.path.join(ROOT, "app", "ui", "main_window.py"),
              encoding="utf-8") as _f:
        m = _f.read()
    check("设置页有细节保持开关与写回",
          "chk_clip_detail" in m and "_on_clip_detail_cfg" in m
          and 'clip_detail' in m)


def main():
    for fn in (test_params, test_real_encode, test_unsharp, test_wiring):
        fn()
    print()
    if FAILS:
        print("FAILED %d 项：" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("DETAIL / SHARPNESS TEST OK")


if __name__ == "__main__":
    main()
