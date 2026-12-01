# -*- coding: utf-8 -*-
"""清晰度基准（P6）的自检：**先证明尺子是准的，再相信量出来的数**。

这类"量化对比"最容易出的问题不是数字难看，而是指标本身不敏感 —— 缩放前后
拉普拉斯方差不变，就会得出"缩分辨率不掉清晰度"这种反向结论。所以这里用
可以人工核对的输入来验：

1. 锐度指标对模糊必须**单调下降**（清晰 > 轻模糊 > 重模糊）；
2. 缩到 1280 再放回 1920，锐度必须明显低于原图（这正是 OpenScreen 那条结论）；
3. PSNR：同图 → 99dB（不返回 inf 把表格搞乱）；加噪 → 明显下降；
4. 真编码一档：体积/码率算得对，输出分辨率符合档位；
5. 报告与图表能生成（不跑全部五档，用假数据，省时间）。
"""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_clarity_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP

import numpy as np  # noqa: E402
from PIL import Image, ImageDraw, ImageFilter  # noqa: E402

from app.core import media  # noqa: E402
from tools import clarity_bench as CB  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-56s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def text_image(w=1920, h=1080):
    """小字 + 细线：屏幕录制里最先糊掉的东西。"""
    img = Image.new("RGB", (w, h), (255, 255, 255))
    d = ImageDraw.Draw(img)
    f = CB._font(13)
    for i in range(28):
        d.text((60, 40 + i * 34), "第 %02d 行：料管低速段 0.35 m/s，"
                                  "Fr = v / sqrt(g·D) = %.3f" % (i, i * 0.137),
               font=f, fill=(30, 40, 50))
        d.line([60, 70 + i * 34, 1860, 70 + i * 34], fill=(210, 218, 226))
    return img


def test_sharpness_monotonic():
    print("== 1. 锐度指标对模糊单调 ==")
    img = text_image()
    g0 = CB.to_gray(img)
    g1 = CB.to_gray(img.filter(ImageFilter.GaussianBlur(1.0)))
    g2 = CB.to_gray(img.filter(ImageFilter.GaussianBlur(2.5)))
    s0, s1, s2 = (CB.laplacian_var(g0), CB.laplacian_var(g1),
                  CB.laplacian_var(g2))
    check("清晰 > 轻模糊", s0 > s1, "%.0f vs %.0f" % (s0, s1))
    check("轻模糊 > 重模糊", s1 > s2, "%.0f vs %.0f" % (s1, s2))
    check("重模糊掉得足够多（不到清晰的 40%）", s2 < s0 * 0.4,
          "%.0f / %.0f" % (s2, s0))
    check("纯色图锐度接近 0",
          CB.laplacian_var(CB.to_gray(Image.new("RGB", (200, 200),
                                                (255, 255, 255)))) < 1.0)


def test_downscale_hurts():
    print("== 2. 缩分辨率再放回 = 锐度不可逆的损失 ==")
    img = text_image()
    g0 = CB.to_gray(img)
    small = img.resize((1280, 720), Image.LANCZOS).resize(
        (1920, 1080), Image.LANCZOS)
    mid = img.resize((1600, 900), Image.LANCZOS).resize(
        (1920, 1080), Image.LANCZOS)
    s0, s1280, s1600 = (CB.laplacian_var(g0),
                        CB.laplacian_var(CB.to_gray(small)),
                        CB.laplacian_var(CB.to_gray(mid)))
    check("1280 往返明显更糊", s1280 < s0 * 0.6,
          "%.0f vs %.0f（%.0f%%）" % (s1280, s0, s1280 / s0 * 100))
    check("1600 居中（比 1280 好、比原图差）", s1280 < s1600 < s0,
          "%.0f < %.0f < %.0f" % (s1280, s1600, s0))


def test_psnr():
    print("== 3. PSNR：同图给 99，加噪明显下降 ==")
    a = np.asarray(text_image(640, 360), dtype=np.uint8)
    check("同一张图 → 99dB（不用 inf 污染表格）", CB.psnr(a, a) == 99.0,
          str(CB.psnr(a, a)))
    rng = np.random.default_rng(7)
    noisy = np.clip(a.astype(np.int16) +
                    rng.integers(-12, 13, a.shape), 0, 255).astype(np.uint8)
    v = CB.psnr(a, noisy)
    check("加 ±12 噪声 → 20~36dB", 20 < v < 36, "%.1f dB" % v)
    check("尺寸不一致时返回 0（不当成完美匹配）",
          CB.psnr(a, a[:100, :100]) == 0.0)


def test_encode_and_measure():
    print("== 4. 真编码一档：分辨率/体积/码率对得上 ==")
    src = CB.make_sample(os.path.join(TMP, "s.mp4"), sec=2)
    info = media.probe_video(src)
    check("源是 1920×1080", (info["w"], info["h"]) == (1920, 1080),
          "%sx%s" % (info["w"], info["h"]))
    dst = CB.encode(src, os.path.join(TMP, "o.mp4"), width=1280, crf=28, fps=12)
    oi = media.probe_video(dst)
    check("缩到 1280 宽", oi["w"] == 1280, str(oi["w"]))
    check("帧率限制到 12", abs(oi["fps"] - 12) < 0.6, "%.1f" % oi["fps"])
    mb = os.path.getsize(dst) / (1024.0 * 1024.0)
    kbps = mb * 8 * 1024 / (oi["seconds"] or 1)
    check("体积/码率能算出来且合理",
          mb > 0 and 10 < kbps < 20000, "%.2f MB / %.0f kbps" % (mb, kbps))

    # 尺子在大图上也要给出"缩过更糊"的结论（这是本工具存在的理由）
    ref = CB.read_frame(src, 1.0, (1920, 1080))
    got = CB.read_frame(dst, 1.0, (1920, 1080))
    r = CB.laplacian_var(CB.to_gray(got)) / max(
        1.0, CB.laplacian_var(CB.to_gray(ref)))
    check("1280 档的锐度保持率明显低于 100%", r < 0.75, "%.0f%%" % (r * 100))


def test_report_and_chart():
    print("== 5. 报告与图表（用假数据，不重编码）==")
    rows = [
        {"key": "small", "label": "体积优先", "ok": True, "w": 1280, "h": 720,
         "fps": 10, "crf": 30, "mb": 0.4, "kbps": 200, "keep": 40.0,
         "psnr": 31.0, "vsz": 25.0},
        {"key": "native", "label": "原生 30fps", "ok": True, "w": 1920,
         "h": 1080, "fps": 30, "crf": 20, "mb": 1.6, "kbps": 800, "keep": 98.0,
         "psnr": 55.0, "vsz": 100.0},
    ]
    res = {"rows": rows, "ref_sharp": 900.0, "src": "x.mp4", "size": (1920, 1080)}
    md = os.path.join(TMP, "CLARITY.md")
    png = os.path.join(TMP, "chart.png")
    CB.render_chart(res, png)
    check("图表能生成且非空",
          os.path.isfile(png) and os.path.getsize(png) > 5000,
          "%d 字节" % (os.path.getsize(png) if os.path.isfile(png) else 0))
    CB.write_report(res, md, png)
    txt = open(md, encoding="utf-8").read()
    check("报告有表头", "| 档位 | 输出分辨率" in txt)
    check("报告含两档数据", "体积优先" in txt and "原生 30fps" in txt)
    check("报告引用了图表", "chart.png" in txt)
    check("报告没把结论写成死数字（可复跑）",
          "tools/clarity_bench.py" in txt)


def test_nice_ticks():
    print("== 6. 刻度取整 ==")
    for span, want in ((0.15, 0.05), (1.2, 0.5), (37, 10), (0.004, 0.001)):
        st = CB._nice_step(span, 4)
        check("量程 %g → 步长 %g" % (span, want), abs(st - want) < 1e-9,
              "得到 %g" % st)
    check("0.05 显示 2 位小数", CB._decimals(0.05) == 2)
    check("2 不带小数", CB._decimals(2) == 0)


def main():
    if not media.ffmpeg_exe():
        print("没有 ffmpeg，跳过真编码部分")
    for fn in (test_sharpness_monotonic, test_downscale_hurts, test_psnr,
               test_encode_and_measure, test_report_and_chart,
               test_nice_ticks):
        fn()
    print()
    if FAILS:
        print("CLARITY TEST FAILED:", len(FAILS), FAILS)
        return 1
    print("CLARITY TEST OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
