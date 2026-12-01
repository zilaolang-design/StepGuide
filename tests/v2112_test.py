# -*- coding: utf-8 -*-
"""v2.11.2 回归：①每一次点击的编号都必须带「点＋引线」②鼠标色斑改成硬边。

用户报的两件事：
  1. 一页 5 个编号，只有 1、2 带点带线，3、4、5 是光秃秃一个圆 ——
     因为那几页是**旧版本烘焙**的（当年按旧样式画的）。除了把「点＋引线」变成
     所有样式的硬规则，还要有「重画全部编号」的入口把老页面统一过来。
  2. 录屏里的鼠标色斑是一团高斯糊，压在深色窗口上就成一坨脏棕色 ——
     改成和序号徽标一套观感：主题色细线 + 白描边 + 极淡内芯（内芯一浓，
     橙叠深色就发脏，实测 alpha 30 以上就开始难看）。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_v2112_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402

OK = []


def check(label, ok, extra=""):
    OK.append((label, bool(ok)))
    print("  %-50s %s %s" % (label, "OK" if ok else "FAIL", extra))


def _dist(a, b):
    return sum(abs(int(x) - int(y)) for x, y in zip(a[:3], b[:3]))


# ======================================================================
# 1. 导出：每一种样式、每一个点击都要有点＋引线
# ======================================================================
BG = (248, 250, 252)
MARK = (231, 76, 60)


def _sheet(w=420, h=300):
    img = Image.new("RGB", (w, h), BG)
    d = ImageDraw.Draw(img)
    for i in range(4):
        d.rectangle([20, 30 + i * 60, 190, 74 + i * 60],
                    fill=(255, 255, 255), outline=(214, 222, 228))
    return img


CLICKS = [{"x": 260, "y": 60, "n": 1},
          {"x": 300, "y": 150, "n": 2},
          {"x": 200, "y": 240, "n": 3}]


def test_leader_every_style():
    print("[1] 导出：每种样式、每个编号都有「点＋引线」")
    from app.core import annotate as A

    base = _sheet()
    for st, label in A.MARKER_STYLES:
        if st in ("custom", "ring"):
            continue                     # custom 要外部图；ring 的编号本来就压在点击处
        out = A.annotate(base.copy(), clicks=CLICKS, number=1, keys_text="",
                         style=st, size=60)
        layout = A.badge_layout([(c["x"], c["y"], c["n"]) for c in CLICKS],
                                st, 60, "", base.size)
        bad = []
        for it in layout:
            x, y = int(round(it["x"])), int(round(it["y"]))
            bx, by = int(round(it["bx"])), int(round(it["by"]))
            # 引线中点：不该还是背景色
            mx, my = (x + bx) // 2, (y + by) // 2
            if _dist(out.getpixel((mx, my)), BG) < 40:
                bad.append("无引线@%d" % it["n"])
            # 点击点：小圆点（箭头/准星样式点被自己的标识盖住，只要求"不是背景"）
            if _dist(out.getpixel((x, y)), BG) < 60:
                bad.append("无点@%d" % it["n"])
        check("%s 三个编号都有点＋线" % label, not bad, str(bad))


def test_dot_visible_pointer():
    print("[2] 默认样式：点击处那个点要看得见（白边 + 实心）")
    from app.core import annotate as A
    base = _sheet()
    out = A.annotate(base.copy(), clicks=CLICKS[:1], number=1, keys_text="")
    x, y = CLICKS[0]["x"], CLICKS[0]["y"]
    c = out.getpixel((x, y))
    check("点上就是标识颜色", _dist(c, MARK) < 60, str(c))
    # 点周围一圈白边（半径外 3~4px 处应该比底色白）
    ring = out.getpixel((x + 6, y + 1))
    check("点有白色描边", ring[0] > 240 and ring[1] > 240 and ring[2] > 240, str(ring))


# ======================================================================
# 2. 画布预览也要画引线（不能只在"被推开"时画）
# ======================================================================
def test_canvas_leader():
    print("[3] 画布预览：编号和导出一致，也画引线")
    from PySide6.QtWidgets import QApplication
    from app.ui.annotate_window import AnnotationCanvas

    app = QApplication.instance() or QApplication([])
    path = os.path.join(TMP, "canvas_src.png")
    _sheet(500, 340).save(path, "PNG")
    clicks = [{"x": 280, "y": 80, "n": 1}, {"x": 320, "y": 160, "n": 2}]
    cv = AnnotationCanvas(path, [], TMP, clicks=clicks,
                          marker={"style": "pointer", "size": 60,
                                  "color": "#e74c3c"},
                          show_badges=True)
    cv.resize(500, 340)
    cv.show()
    app.processEvents()
    pm = cv.grab()
    app.processEvents()
    img = pm.toImage()
    layout = cv._layout()
    it = layout[0]
    # 画布是「缩放 + 居中偏移」：widget 坐标 = _off + 图像坐标 × _scale
    # grab() 返回的是物理像素图（DPR≠1 的机器上 ≠ widget 逻辑尺寸），
    # 采样必须按 img/widget 的比例放大，否则落点偏出细引线（本机 1.052）。
    k = img.width() / float(cv.width() or 1)
    sc = cv._scale * k
    off = cv._off * k
    mx = int(round(off.x() + (it["x"] + it["bx"]) / 2.0 * sc))
    my = int(round(off.y() + (it["y"] + it["by"]) / 2.0 * sc))
    c = img.pixelColor(mx, my)
    got = (c.red(), c.green(), c.blue())
    check("画布上编号和点击点之间有引线", _dist(got, BG) > 25, str(got))
    cv.close()


# ======================================================================
# 3. 色斑：硬边 + 白环 + 深色背景不发脏
# ======================================================================
def test_spot_shape():
    print("[4] 色斑：硬边、有白环、尺寸对")
    from app.core import cursor

    D = 160
    sp = cursor._spot(D, "#f39c12", 70)
    check("尺寸就是要求的直径", sp.size == (D, D), str(sp.size))
    c = D // 2
    mid = sp.getpixel((c, c))
    check("内芯很淡（不糊住底下的字）", mid[3] < 60, "alpha=%d" % mid[3])
    # 白环：半径 ~0.90R 处应该接近纯白
    r_white = int(D * 0.45)
    w = sp.getpixel((c + r_white, c))
    check("有一圈白描边", w[3] > 200 and w[0] > 230 and w[1] > 230, str(w))
    # 硬边：紧贴外线内侧还是实的，圆外 2px 立刻全透明（旧版高斯糊会渗到 20px 外）
    edge_in = sp.getpixel((c + int(D * 0.47), c))
    edge_out = sp.getpixel((c + D // 2 - 1, c))
    check("紧贴外缘还有颜色", edge_in[3] > 150, "alpha=%d" % edge_in[3])
    check("边界是硬的（外面立刻透明）", edge_out[3] < 12, "alpha=%d" % edge_out[3])


def test_spot_on_dark():
    print("[5] 压深色窗口上不能发脏（旧版糊成一坨棕）")
    from app.core import cursor

    dark = Image.new("RGB", (300, 200), (30, 34, 40))
    out = cursor.compose(dark.copy(), (150, 100), size=24, scale=1.0,
                         spot_color="#f39c12", spot_size=140, spot_alpha=90)
    c = out.getpixel((150 + 40, 100))
    check("内核没有把深色染成土黄", abs(c[0] - 30) < 55, str(c))
    check("白环在深色上很清楚", out.getpixel((150 + 63, 100))[0] > 170,
          str(out.getpixel((150 + 63, 100))))
    far = out.getpixel((8, 8))
    check("远处不动", far == dark.getpixel((8, 8)), str(far))


def test_spot_cache():
    print("[6] 色斑缓存：同参数复用同一张，改参数会重画")
    from app.core import cursor
    a = cursor._spot(120, "#f39c12", 70)
    b = cursor._spot(120, "#f39c12", 70)
    c = cursor._spot(120, "#f39c12", 120)
    check("同参数复用", a is b)
    check("改 alpha 重画", a is not c and a.tobytes() != c.tobytes())


# ======================================================================
# 4. 「重画全部编号」把老页面统一过来
# ======================================================================
def _make_guide(pages=2):
    from app.core import storage
    g = storage.Guide(name="v2112", category="__test__")
    g.save()
    for i in range(pages):
        img = Image.new("RGB", (1400, 800), (247, 249, 251))
        d = ImageDraw.Draw(img)
        d.rectangle([60, 60, 600, 160], fill=(255, 255, 255), outline=(214, 222, 228))
        d.text((80, 100), "page %d" % (i + 1), fill=(90, 100, 112))
        fn = g.unique_step_file()
        raw = g.raw_name_of(fn)
        img.save(os.path.join(g.steps_dir, raw), "PNG")
        img.save(os.path.join(g.steps_dir, fn), "PNG")
        g.steps.append(storage.Step(
            idx=i + 1, image=fn, title="步骤 %d" % (i + 1), raw=raw,
            clicks=[{"x": 900, "y": 200 + i * 60, "n": 1}],
            canvas={"w": 1920, "h": 1080, "bg": "#ffffff"},
            shot_box=[0, 0, 1400, 800]))
    g.save()
    return g


def test_rebake_all_action():
    print("[7] 「重画全部编号」：老页面也能统一成点＋引线")
    from PySide6.QtWidgets import QApplication
    from app.ui.editor import StepEditor, TAB_DRAW

    app = QApplication.instance() or QApplication([])
    g = _make_guide(2)
    ed = StepEditor(g.guid)
    ed.resize(1280, 860)
    ed.show()
    app.processEvents()
    ed.ribbon.setCurrentIndex(TAB_DRAW)
    app.processEvents()

    check("功能区的按钮存在", hasattr(ed, "_rebake_all_badges"))
    # 先把成品图弄成"没有标识"的样子，模拟旧版本烘焙
    from app.core import storage
    blank = Image.new("RGB", (1400, 800), (247, 249, 251))
    for st in ed.guide.steps:
        blank.save(os.path.join(ed.guide.steps_dir, st.image), "PNG")
    ed._rebake_all_badges()
    app.processEvents()

    baked = Image.open(os.path.join(ed.guide.steps_dir, ed.guide.steps[0].image))
    c = baked.convert("RGB").getpixel((900, 200))
    check("重画后点击点上有标识", _dist(c, (247, 249, 251)) > 60, str(c))
    ed.close()


def test_layout_migration():
    print("[8] 老教程（layout_ver=2）读出来要自动标脏，打开编辑器就重画")
    import json
    from app.core import storage

    g = _make_guide(1)
    p = os.path.join(g.dir, "guide.json")
    with open(p, "r", encoding="utf-8") as f:
        d = json.load(f)
    d["layout_ver"] = 2                      # 假装是 v2.11 之前烘焙的
    with open(p, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)

    g2 = storage.Guide.load(g.guid)
    check("老版本被标脏（从第 0 页重画）", g2 is not None
          and g2.badge_dirty_from == 0, str(getattr(g2, "badge_dirty_from", "?")))
    check("内存里的版本号升到当前", g2.layout_ver == storage.Guide.LAYOUT_VER,
          "%d vs %d" % (g2.layout_ver, storage.Guide.LAYOUT_VER))

    # 重画一遍（会落盘版本号），再读就不该重复标脏了
    from app.core import render
    render.rebake_pending(g2)
    g3 = storage.Guide.load(g.guid)
    check("落盘后不再标脏", g3.badge_dirty_from is None, str(g3.badge_dirty_from))


def main():
    test_leader_every_style()
    test_dot_visible_pointer()
    test_canvas_leader()
    test_spot_shape()
    test_spot_on_dark()
    test_spot_cache()
    test_rebake_all_action()
    test_layout_migration()

    bad = [l for l, ok in OK if not ok]
    print("\n%d 项，通过 %d，失败 %d" % (len(OK), len(OK) - len(bad), len(bad)))
    if bad:
        for l in bad:
            print("  FAIL:", l)
        print("V2112 TEST FAILED")
        return 1
    print("V2112 TEST OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
