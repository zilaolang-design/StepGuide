# -*- coding: utf-8 -*-
"""导出体积基准：6 页"内容密集"的教程，导出四种格式并报告大小。

用法：python tests/export_size_bench.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_bench_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from app.core import exporters, storage  # noqa: E402


def fake_shot(i):
    """内容密集的"软件窗口"截图（文字多、色块多），模拟真实截图的压缩特性。"""
    W, H = 1920, 1080
    img = Image.new("RGB", (W, H), (243, 245, 244))
    d = ImageDraw.Draw(img)
    for x in range(0, W, 3):                       # 渐变背景：压缩器最讨厌的东西
        d.line([(x, 0), (x, H)], fill=(238 + (x % 12), 244, 240 + (x % 9)))
    d.rectangle([0, 0, W, 44], fill=(46, 174, 106))
    try:
        f = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 15)
        fb = ImageFont.truetype("C:/Windows/Fonts/msyhbd.ttc", 20)
    except Exception:
        f = fb = ImageFont.load_default()
    d.text((20, 10), "PROJECT %d  □  Model_All(765)  View(33)  Window(3)  时间轴(23)"
           % i, fill=(255, 255, 255), font=f)
    d.rectangle([0, 44, 320, H - 60], fill=(224, 230, 228))
    for r in range(18):                            # 左侧树
        d.text((24, 60 + r * 42), "  " * (r % 4) + "节点 %03d — 铸件/浇道/排气管 %d"
               % (r + i * 20, r), fill=(50, 60, 56), font=f)
    d.rectangle([350, 70, W - 30, H - 90], fill=(255, 255, 255),
                outline=(214, 220, 216), width=2)
    for r in range(22):                            # 数据表格
        y = 84 + r * 42
        for c in range(8):
            d.rectangle([360 + c * 190, y, 360 + c * 190 + 180, y + 36],
                        fill=(238 + (r * 7 + c * 3) % 14, 240, 242),
                        outline=(226, 232, 230))
            d.text((368 + c * 190, y + 9), "参数 %d.%02d = %.3f MPa"
                   % (i, r, (r * c % 97) / 3.1), fill=(60, 70, 66), font=f)
    d.text((360, H - 70), "第 %d 步：调整压铸参数并保存方案（示例文字 Test-123）" % i,
           fill=(40, 50, 46), font=fb)
    return img


def human(n):
    return "%.1f KB" % (n / 1024.0) if n < 1024 * 1024 else "%.2f MB" % (n / 1048576.0)


def main():
    g = storage.Guide(name="体积基准", category="__bench__")
    g.save()
    for i in range(1, 7):
        name = "step_%03d.png" % i
        raw = "raw_%03d.png" % i
        img = fake_shot(i)
        img.save(os.path.join(g.steps_dir, raw), "PNG", compress_level=1)
        img.save(os.path.join(g.steps_dir, name), "PNG", compress_level=3)
        g.add_step(storage.Step(
            idx=i, image=name, raw=raw, title="步骤 %d" % i,
            caption="这一步要特别注意浇口位置的选取，避免卷气。",
            keys="Ctrl+%d" % i,
            clicks=[{"x": 400 + i * 60, "y": 300 + i * 40, "n": 1}],
            canvas={"w": 1920, "h": 1080, "bg": "#ffffff"},
            shot_box=[0, 0, 1920, 1080]))
    g.save()

    out = {}
    for label, fn, ext in (("PPTX", exporters.export_pptx, ".pptx"),
                           ("PDF", exporters.export_pdf, ".pdf"),
                           ("HTML zip", lambda g_, p: exporters.export_html(
                               g_, p, "package"), ".zip"),
                           ("HTML 单文件", lambda g_, p: exporters.export_html(
                               g_, p, "single"), ".html")):
        p = os.path.join(TMP, "bench" + ext)
        try:
            fn(g, p)
            out[label] = os.path.getsize(p)
        except Exception as exc:
            out[label] = "FAIL %s" % exc
    print("=" * 52)
    for k, v in out.items():
        print("  %-14s %s" % (k, human(v) if isinstance(v, int) else v))
    print("=" * 52)
    print("  临时目录：%s" % TMP)
    g.delete()
    return 0


if __name__ == "__main__":
    sys.exit(main())
