# -*- coding: utf-8 -*-
"""目视校验：导出的 PDF 里文字位置/折行是否和画布上看到的一样。

做法：造一页带文本框的教程 → 导出 PDF → 用 Ghostscript 把 PDF 渲染成 PNG
→ 和「把文字烤进图里」的画布渲染并排拼成一张对比图（左：画布所见，右：PDF 实际）。

用了 Ghostscript 才可以真正看到 PDF 渲染结果（项目里没有 pypdf/fitz）。
"""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_vis_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from app.core import exporters, render, storage  # noqa: E402

GS = r"C:\Program Files\gs\gs10.01.2\bin\gswin64c.exe"
OUT = os.path.join(ROOT, "tests")


def make_guide():
    g = storage.Guide(name="文字导出目视", category="__test__")
    g.save()
    p = os.path.join(g.steps_dir, "step_001.png")
    img = Image.new("RGB", (1600, 900), (243, 246, 248))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 1600, 52], fill=(46, 174, 106))
    d.rectangle([60, 90, 1540, 840], fill=(255, 255, 255),
                outline=(208, 216, 222), width=3)
    d.rectangle([120, 150, 900, 420], fill=(232, 240, 246),
                outline=(170, 196, 214), width=2)
    d.text((140, 176), "StepGuide sample screenshot area", fill=(120, 138, 152))
    img.save(p)

    st = storage.Step(idx=1, image="step_001.png", title="第 1 步", raw="")
    st.clicks = []
    st.canvas = {"w": 1920, "h": 1080, "bg": "#ffffff"}
    st.shot_box = [160, 0, 1600, 900]
    long_cn = ("这一段是自动折行的长文本，用来检查 PDF 里的断行位置"
               "是不是和画布上完全一致，包括中英文混排 mixed English words "
               "and numbers 12345 的情况。")
    st.annotations = [
        {"type": "tbox", "box": [1280, 100, 320, 200],
         "text": "标题文字 656523"},
        {"type": "tbox", "box": [1250, 340, 360, 260],
         "text": long_cn, "bg": "#ffffff", "color": "#1f2430", "size": 26},
        {"type": "tbox", "box": [1240, 640, 340, 150],
         "text": "左对齐左对齐左对齐左对齐左对齐左对齐",
         "bg": "#fff6e5", "color": "#b06000", "size": 24, "align": "left"},
        {"type": "tbox", "box": [200, 500, 420, 150],
         "text": "居中文本 Center", "bg": "", "color": "#2f7fd0",
         "size": 30, "align": "center", "valign": "middle"},
        {"type": "text", "x": 240, "y": 760, "text": "单行文字标注",
         "size": 34, "color": "#e74c3c"},
    ]
    g.steps = [st]
    g.save()
    return g


def pdf_to_png(pdf, png, dpi=110, page=1):
    cmd = [GS, "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER",
           "-sDEVICE=png16m", "-r%d" % dpi,
           "-dFirstPage=%d" % page, "-dLastPage=%d" % page,
           "-dTextAlphaBits=4", "-dGraphicsAlphaBits=4",
           "-sOutputFile=" + png, pdf]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print("  gs 失败:", r.stderr[:400])
    return os.path.isfile(png)


def label(im, text):
    bar = Image.new("RGB", (im.width, 34), (24, 28, 34))
    d = ImageDraw.Draw(bar)
    f = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 18)
    d.text((12, 7), text, font=f, fill=(240, 244, 248))
    out = Image.new("RGB", (im.width, im.height + 34), (255, 255, 255))
    out.paste(bar, (0, 0))
    out.paste(im, (0, 34))
    return out


def main():
    print("StepGuide PDF 文本层目视校验")
    g = make_guide()
    st = g.steps[0]

    # 左：编辑器/画布所见（文字是烘焙的）
    canvas = render.render_page_image(g, st)

    # 右：导出 PDF 再渲染回位图（文字是文本对象，由 PDF 渲染器画）
    pdf = os.path.join(TMP, "vis.pdf")
    exporters.export_pdf(g, pdf)
    png = os.path.join(TMP, "vis.png")
    ok = pdf_to_png(pdf, png, page=2)   # 第 1 页是封面，第 2 页才是内容页
    print("  导出 pdf=%d bytes  渲染 png=%s" %
          (os.path.getsize(pdf), "OK" if ok else "FAIL"))
    if not ok:
        sys.exit(1)

    right = Image.open(png).convert("RGB")
    # 统一高度方便并排
    h = canvas.height
    right = right.resize((int(right.width * h / right.height), h), Image.LANCZOS)
    gap = 16
    W = canvas.width + gap + right.width
    merged = Image.new("RGB", (W, h), (200, 206, 212))
    merged.paste(canvas, (0, 0))
    merged.paste(right, (canvas.width + gap, 0))
    merged = label(merged, "canvas (baked)                              |"
                          "                    PDF (real text)")
    out1 = os.path.join(OUT, "_text_export_pdf_vs_canvas.png")
    merged.save(out1)
    print("  对比图:", out1, merged.size)

    # PDF 单独存一份，方便放大看断行
    right.save(os.path.join(OUT, "_text_export_pdf_only.png"))

    # 局部放大右图（文本框区域），确认没有豆腐块 / 溢出
    k = 1.6
    crop = right.crop((int(right.width * 0.60), 0,
                       right.width, int(h * 0.75)))
    crop = crop.resize((int(crop.width * k), int(crop.height * k)), Image.LANCZOS)
    out2 = os.path.join(OUT, "_text_export_pdf_zoom.png")
    crop.save(out2)
    print("  放大图:", out2, crop.size)
    print("DONE")


if __name__ == "__main__":
    main()
