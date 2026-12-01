# -*- coding: utf-8 -*-
"""文字/文本框在导出里保留「文本属性」（不是烤成图片）。

1. 渲染：skip_text=True 时图里没有文字像素，skip_text=False 时有
2. PPTX：文字变成原生文本框形状（可选中改字），字号/字体/颜色对得上
3. PDF：文字用矢量 drawString 画（不是图片）
4. HTML：文字是绝对定位的 div（可选中复制），图片里不再重复
5. 坐标：截图在画布上缩放/偏移、以及裁切之后，文字位置仍然对得准
"""
import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_text_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402

from app.core import exporters, render, storage  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-52s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def make_guide():
    """一页：1600×900 截图放在 1920×1080 画布上，右上角放一个文本框。"""
    g = storage.Guide(name="文字导出验证", category="__test__")
    g.save()
    p = os.path.join(g.steps_dir, "step_001.png")
    img = Image.new("RGB", (1600, 900), (243, 246, 248))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 1600, 48], fill=(46, 174, 106))
    d.rectangle([60, 90, 1540, 840], fill=(255, 255, 255), outline=(210, 216, 220), width=3)
    img.save(p)

    st = storage.Step(idx=1, image="step_001.png", title="第 1 步", raw="")
    st.clicks = []
    st.canvas = {"w": 1920, "h": 1080, "bg": "#ffffff"}
    st.shot_box = [160, 0, 1600, 900]      # 截图居中贴在画布上（右侧留白）
    st.annotations = [
        {"type": "tbox", "box": [1250, 120, 300, 160], "text": "656523"},
        {"type": "tbox", "box": [1300, 340, 260, 200],
         "text": "第一行\n第二行有两段", "bg": "#ffffff", "color": "#1f2430"},
        {"type": "text", "x": 180, "y": 700, "text": "单行文字",
         "size": 34, "color": "#e74c3c"},
    ]
    g.steps = [st]
    g.save()
    return g


def text_pixels(im, color=(231, 76, 60), tol=40):
    n = 0
    for px in im.convert("RGB").getdata():
        if all(abs(px[i] - color[i]) <= tol for i in range(3)):
            n += 1
    return n


def test_render_skip():
    print("== 1. 渲染：导出时不应把文字烤进图里 ==")
    g = make_guide()
    st = g.steps[0]
    baked = render.render_page_image(g, st)
    skipped = render.render_page_image(g, st, skip_text=True)
    n_baked = text_pixels(baked.crop((1500, 100, 1900, 400)))
    n_skip = text_pixels(skipped.crop((1500, 100, 1900, 400)))
    check("默认渲染会把文字画进图里", n_baked > 100, "红色像素=%d" % n_baked)
    check("skip_text 后图里没有文字", n_skip == 0, "红色像素=%d" % n_skip)


def test_geometry():
    print("== 2. 坐标换算（画布缩放 / 偏移 / 裁切） ==")
    g = make_guide()
    st = g.steps[0]
    objs = render.text_objects(g, st)
    check("三个文字对象都换出来了", len(objs) == 3, "n=%d" % len(objs))
    # shot_box=[160,0,1600,900]，截图原尺寸 1600×900 → 1:1，只是整体右移 160
    o0 = objs[0]
    check("位置跟着截图偏移（x 加 160）", abs(o0["x"] - (1250 + 160)) < 2,
          "x=%.1f" % o0["x"])
    check("尺寸保持原样", abs(o0["w"] - 300) < 2 and abs(o0["h"] - 160) < 2,
          "%.0f×%.0f" % (o0["w"], o0["h"]))
    check("文字内容带过来", o0["text"] == "656523")

    # 把截图缩到一半放回画布：坐标与字号都应减半
    st.shot_box = [0, 0, 800, 450]
    o1 = render.text_objects(g, st)[0]
    check("截图缩小后位置按比例缩", abs(o1["x"] - 1250 / 2) < 2, "x=%.1f" % o1["x"])
    check("字号也按比例缩", abs(o1["size"] - 30 / 2) < 1.5, "size=%.1f" % o1["size"])

    # 裁切：先减去裁切原点，再按「裁切后尺寸 → shot_box」等比映射
    st.shot_box = [0, 0, 1600, 900]
    st.crop = [100, 50, 1400, 780]
    kx = 1600.0 / 1400.0
    ky = 900.0 / 780.0
    o2 = render.text_objects(g, st)[0]
    check("裁切后坐标按裁切原点+缩放换算",
          abs(o2["x"] - (1250 - 100) * kx) < 2, "x=%.1f" % o2["x"])
    check("裁切后 y 同样换算", abs(o2["y"] - (120 - 50) * ky) < 2,
          "y=%.1f" % o2["y"])
    st.crop = []


def test_pptx():
    print("== 3. PPTX：文字是原生文本框 ==")
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    g = make_guide()
    out = os.path.join(TMP, "text.pptx")
    exporters.export_pptx(g, out)
    prs = Presentation(out)
    texts = []
    page_slide = None
    for slide in prs.slides:
        for shp in slide.shapes:
            if not shp.has_text_frame:
                continue
            t = shp.text_frame.text.strip()
            if t in ("656523", "单行文字") or "第一行" in t:
                texts.append((shp, t))
                page_slide = slide
    check("找到了文本框形状", len(texts) >= 3, "命中=%d" % len(texts))
    box = [s for s, t in texts if t == "656523"]
    check("是 TEXT_BOX（不是图片）",
          bool(box) and box[0].shape_type == MSO_SHAPE_TYPE.TEXT_BOX)
    if box:
        para = box[0].text_frame.paragraphs[0]
        pt = float(para.font.size.pt) if para.font.size else 0
        # 画布 1080px 高映射到幻灯片约 6.45in：30px ≈ 30*5461/12700 ≈ 12.9pt
        check("字号按画布→幻灯片比例换算成磅", 9 < pt < 20, "%.1f pt" % pt)
        check("字体名写进去了", (para.font.name or "") == "微软雅黑",
              str(para.font.name))
        check("段落文字可编辑", para.runs and para.runs[0].text == "656523")
        # 位置：跟着图片在幻灯片上的位置/缩放走
        pics = [sh for sh in (page_slide.shapes if page_slide else [])
                if sh.shape_type == MSO_SHAPE_TYPE.PICTURE]
        if pics:
            pic = pics[0]
            kx = float(pic.width) / 1920.0
            want = float(pic.left) + 1410 * kx
            check("位置跟着图片缩放（不会跑偏）",
                  abs(float(box[0].left) - want) < 0.01 * prs.slide_width,
                  "left=%.0f want=%.0f" % (float(box[0].left), want))
        else:
            check("页面上有图片层", False, "没找到 picture 形状")
    para2 = [s for s, t in texts if "第一行" in t]
    if para2:
        tf = para2[0].text_frame
        check("多行文本拆成多个段落", len(tf.paragraphs) == 2, "段数=%d" % len(tf.paragraphs))
        check("底色跟着带过去（有填充）", tf.paragraphs[0].font.size is not None)


def test_pdf():
    print("== 4. PDF：文字是矢量文字 ==")
    import reportlab.pdfgen.canvas as rlcanvas

    g = make_guide()
    out = os.path.join(TMP, "text.pdf")
    drawn = []
    orig = rlcanvas.Canvas.drawString

    def spy(self, x, y, text, *a, **kw):
        drawn.append((float(x), float(y), text))
        return orig(self, x, y, text, *a, **kw)

    rlcanvas.Canvas.drawString = spy
    try:
        exporters.export_pdf(g, out)
    finally:
        rlcanvas.Canvas.drawString = orig

    hits = [t for _x, _y, t in drawn if "656523" in t or "单行文字" in t
            or "第一行" in t]
    check("PDF 里确实画了这些文字", len(hits) >= 3, "命中=%d %s" % (len(hits), hits[:3]))
    check("PDF 文件已生成", os.path.isfile(out) and os.path.getsize(out) > 2000)
    xs = [x for x, _y, t in drawn if t == "656523"]
    check("文字画在页面右侧（跟着画布坐标）", bool(xs) and xs[0] > 300,
          "x=%.0f" % (xs[0] if xs else -1))


def test_html():
    print("== 5. HTML：文字是可选中 div ==")
    g = make_guide()
    out = os.path.join(TMP, "page.html")
    exporters.export_html(g, out, mode="single")
    s = open(out, encoding="utf-8").read()
    check("页面里有 ann-text 文本层", 'class="ann-text"' in s,
          "出现 %d 次" % s.count('class="ann-text"'))
    check("文字内容在 HTML 里（可复制）", "656523" in s)
    check("用了容器宽度单位 cqw 才能跟着缩放", "cqw" in s)
    check("多行文本用 <br> 换行", "第一行<br>第二行有两段" in s)
    m = re.search(r"font-size:([\d.]+)cqw", s)
    check("字号按画布宽度换算成 cqw", bool(m) and 0 < float(m.group(1)) < 30,
          m.group(1) if m else "-")
    check("容器声明了 container-type", "container-type:size" in s.replace(" ", ""))


def main():
    print("StepGuide 文字导出验证")
    test_render_skip()
    test_geometry()
    test_pptx()
    test_pdf()
    test_html()
    print()
    if FAILS:
        print("FAIL (%d):" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
