# -*- coding: utf-8 -*-
"""数值校验：PDF 里文字的位置，与画布上烘焙的文字位置，误差有多大。

思路：截图顶部有一条满宽的绿色标题条（0,0)-(1600,52)。在两边画面里都找出
这条绿条的包围盒 → 得到「图片原点 + 缩放比」→ 把红色文字像素的包围盒换算到
截图坐标系，直接比较 (x, y, w, h)。这样就绕开了 PDF 页面有留白/说明条的问题。
"""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_num_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image  # noqa: E402

from app.core import exporters, render, storage  # noqa: E402
from tests.text_export_visual import GS, make_guide  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-50s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def bbox_of(im, color, tol=26, region=None):
    px = im.load()
    x0, y0, x1, y1 = region or (0, 0, im.width, im.height)
    lo = [max(0, c - tol) for c in color]
    hi = [min(255, c + tol) for c in color]
    bx0 = by0 = 10 ** 9
    bx1 = by1 = -1
    for y in range(y0, y1):
        for x in range(x0, x1):
            p = px[x, y]
            if lo[0] <= p[0] <= hi[0] and lo[1] <= p[1] <= hi[1] \
                    and lo[2] <= p[2] <= hi[2]:
                if x < bx0:
                    bx0 = x
                if x > bx1:
                    bx1 = x
                if y < by0:
                    by0 = y
                if y > by1:
                    by1 = y
    if bx1 < 0:
        return None
    return (bx0, by0, bx1, by1)


def find_top_bar(im, color=(46, 174, 106), tol=26):
    """截图顶部那条满宽绿条：从最上面往下找「整行大量同色」的一段。

    不能直接取全图同色像素的包围盒——页脚的「第 1 步」小标签也是同色，
    会把 y 范围拉到页面底部。
    """
    px = im.load()
    lo = [max(0, c - tol) for c in color]
    hi = [min(255, c + tol) for c in color]

    def green(x, y):
        p = px[x, y]
        return lo[0] <= p[0] <= hi[0] and lo[1] <= p[1] <= hi[1] \
            and lo[2] <= p[2] <= hi[2]

    step = max(1, im.width // 220)
    band = []
    for y in range(im.height):
        n = sum(1 for x in range(0, im.width, step) if green(x, y))
        if n > (im.width // step) * 0.6:
            band.append(y)
            if len(band) > 4:
                break
        elif band:
            break
    if not band:
        return None
    y0, y1 = band[0], band[-1]
    ym = (y0 + y1) // 2
    xs = [x for x in range(im.width) if green(x, ym)]
    if not xs:
        return None
    return (min(xs), y0, max(xs), y1)


def to_shot(bb, bar, shot_w=1600, shot_h=900):
    """把屏幕坐标按绿条（= 截图整幅宽度的那一条）换算到截图坐标系。"""
    bx0, by0, bx1, by1 = bar
    k = (bx1 - bx0 + 1) / float(shot_w)
    return tuple(round(v, 1) for v in (
        (bb[0] - bx0) / k, (bb[1] - by0) / k,
        (bb[2] - bx0) / k, (bb[3] - by0) / k))


def main():
    print("StepGuide PDF 文字位置数值校验")
    g = make_guide()
    st = g.steps[0]

    # 只留一个红色单行文字，方便单独取包围盒
    st.annotations = [a for a in st.annotations if a["type"] == "text"]
    canvas = render.render_page_image(g, st)
    pdf = os.path.join(TMP, "num.pdf")
    exporters.export_pdf(g, pdf)
    png = os.path.join(TMP, "num.png")
    r = subprocess.run([GS, "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER",
                        "-sDEVICE=png16m", "-r150", "-dFirstPage=2",
                        "-dLastPage=2", "-dTextAlphaBits=4",
                        "-dGraphicsAlphaBits=4",
                        "-sOutputFile=" + png, pdf],
                       capture_output=True, text=True)
    check("Ghostscript 渲染成功", r.returncode == 0 and os.path.isfile(png))
    if r.returncode != 0:
        print(r.stderr[:300])
        sys.exit(1)
    right = Image.open(png).convert("RGB")
    GREEN = (46, 174, 106)
    RED = (231, 76, 60)
    bar_c = find_top_bar(canvas, GREEN)
    bar_r = find_top_bar(right, GREEN)
    check("画布里找到截图绿条", bar_c is not None, str(bar_c))
    check("PDF 里找到截图绿条", bar_r is not None, str(bar_r))

    # 红字只在截图区域内（排除页脚/说明文字）
    red_c = bbox_of(canvas, RED)
    red_r = bbox_of(right, RED)
    check("画布里找到红色文字", red_c is not None, str(red_c))
    check("PDF 里找到红色文字", red_r is not None, str(red_r))

    a = to_shot(red_c, bar_c)
    b = to_shot(red_r, bar_r)
    print("  截图坐标系  canvas x0=%.1f y0=%.1f x1=%.1f y1=%.1f" % a)
    print("              pdf    x0=%.1f y0=%.1f x1=%.1f y1=%.1f" % b)

    dx = abs(a[0] - b[0])
    dy = abs(a[1] - b[1])
    dw = abs((a[2] - a[0]) - (b[2] - b[0]))
    dh = abs((a[3] - a[1]) - (b[3] - b[1]))
    check("左上角 x 偏差 < 6px（截图坐标）", dx < 6, "%.1f" % dx)
    check("左上角 y 偏差 < 8px（截图坐标）", dy < 8, "%.1f" % dy)
    check("文字宽度接近", dw < 14, "%.1f" % dw)
    check("文字高度接近", dh < 10, "%.1f" % dh)

    # 标注坐标是「截图坐标」：a["x"]=240 就是截图里的 240
    check("红字位置在预期区域（截图 x≈240,y≈760）",
          abs(a[0] - 240) < 12 and abs(a[1] - 760) < 12,
          "(%.0f,%.0f)" % (a[0], a[1]))

    test_tbox_bg()

    print()
    if FAILS:
        print("FAIL (%d): %s" % (len(FAILS), FAILS))
        sys.exit(1)
    print("ALL OK")


def test_tbox_bg():
    """文本框的底色块位置：画布 vs PDF（#fff6e5 的黄底最好认）。"""
    print("== 文本框底色位置 ==")
    g = make_guide()
    # 只留左上一个文本框，避免多个黄块并成一个大包围盒
    keep = [a for a in g.steps[0].annotations
            if a["type"] == "tbox" and a["box"][0] == 200]
    check("示例里留着用于校验的文本框", len(keep) == 1, "n=%d" % len(keep))
    if not keep:
        return
    keep[0]["bg"] = "#fff6e5"
    g.steps[0].annotations = keep
    canvas = render.render_page_image(g, g.steps[0])
    pdf = os.path.join(TMP, "tbox.pdf")
    exporters.export_pdf(g, pdf)
    png = os.path.join(TMP, "tbox.png")
    r = subprocess.run([GS, "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER",
                        "-sDEVICE=png16m", "-r150", "-dFirstPage=2",
                        "-dLastPage=2", "-dTextAlphaBits=4",
                        "-dGraphicsAlphaBits=4", "-sOutputFile=" + png, pdf],
                       capture_output=True, text=True)
    check("渲染成功", r.returncode == 0)
    if r.returncode != 0:
        return
    right = Image.open(png).convert("RGB")

    YEL = (255, 246, 229)
    b1 = bbox_of(canvas, YEL, tol=10)
    b2 = bbox_of(right, YEL, tol=10)
    check("画布里找到黄色文本框", b1 is not None, str(b1))
    check("PDF 里找到黄色文本框", b2 is not None, str(b2))
    if not (b1 and b2):
        return
    bar_c = find_top_bar(canvas)
    bar_r = find_top_bar(right)
    a = to_shot(b1, bar_c)
    b = to_shot(b2, bar_r)
    print("  截图坐标系  canvas x0=%.1f y0=%.1f x1=%.1f y1=%.1f" % a)
    print("              pdf    x0=%.1f y0=%.1f x1=%.1f y1=%.1f" % b)
    dx, dy = abs(a[0] - b[0]), abs(a[1] - b[1])
    dw = abs((a[2] - a[0]) - (b[2] - b[0]))
    dh = abs((a[3] - a[1]) - (b[3] - b[1]))
    check("底色块左上角 x 偏差 < 6px", dx < 6, "%.1f" % dx)
    check("底色块左上角 y 偏差 < 6px", dy < 6, "%.1f" % dy)
    check("底色块宽高接近", dw < 8 and dh < 8, "%.1f×%.1f" % (dw, dh))


if __name__ == "__main__":
    main()
