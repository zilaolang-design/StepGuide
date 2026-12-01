# -*- coding: utf-8 -*-
"""标注新工具：序号（自动递增）/ 填充图形 / 手绘笔。

1. 序号：选中工具后每点一次 +1，落点是圆标，删掉中间一个再点不会重号
2. 填充图形：矩形/椭圆带 fill + fill_alpha，渲染出来是半透明填充
3. 手绘笔：按住拖一笔存成 points，太短的一笔不落对象
4. 导出烘焙：三类标注都能出现在成品图里
5. 对象编辑：序号能拖动、能缩放；手绘能整体平移
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_annot_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import annotate  # noqa: E402
from app.ui.annotate_window import AnnotationCanvas  # noqa: E402
from app.ui.theme import QSS  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-46s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def main():
    app = QApplication([])
    app.setStyleSheet(QSS)

    img_path = os.path.join(TMP, "shot.png")
    img = Image.new("RGB", (800, 500), (250, 251, 252))
    d = ImageDraw.Draw(img)
    d.rectangle([40, 40, 760, 460], fill=(255, 255, 255), outline=(210, 216, 212))
    img.save(img_path)

    cv = AnnotationCanvas(img_path, [], os.path.join(TMP, "assets"))
    cv.resize(800, 500)
    cv.show()
    app.processEvents()
    cv.grab()                       # 触发 paintEvent，算好 _scale/_off
    app.processEvents()
    s, off = cv._scale, cv._off

    def scr(x, y):
        return QPoint(int(off.x() + x * s), int(off.y() + y * s))

    # ---------- 1. 序号 ----------
    print("\n== 1. 序号：每点一次 +1 ==")
    cv.set_tool("number")
    for i, (x, y) in enumerate([(120, 100), (240, 100), (360, 100)]):
        QTest.mouseClick(cv, Qt.LeftButton, Qt.NoModifier, scr(x, y))
        app.processEvents()
    nums = [a for a in cv.anns if a.get("type") == "number"]
    check("落了 3 颗序号", len(nums) == 3, str(len(nums)))
    check("编号是 1,2,3", [a["n"] for a in nums] == [1, 2, 3],
          str([a["n"] for a in nums]))
    check("落点位置对得上", abs(nums[0]["x"] - 120) < 3 and abs(nums[0]["y"] - 100) < 3,
          "%.0f,%.0f" % (nums[0]["x"], nums[0]["y"]))
    cv.set_tool("pointer")
    cv._set_selection([1])
    cv.delete_selected()
    app.processEvents()
    check("删掉第 2 颗后剩 2 颗", len([a for a in cv.anns if a.get("type") == "number"]) == 2)
    cv.set_tool("number")
    QTest.mouseClick(cv, Qt.LeftButton, Qt.NoModifier, scr(480, 100))
    app.processEvents()
    last = [a for a in cv.anns if a.get("type") == "number"][-1]
    check("再点不重号（应为 4）", last["n"] == 4, str(last["n"]))
    check("序号圆标大小可设", last["size"] == 46, str(last["size"]))

    # ---------- 2. 填充图形 ----------
    print("\n== 2. 填充图形 ==")
    cv.set_tool("rect_fill")
    cv.fill_color.setNamedColor("#ffd54f")
    cv.fill_alpha = 110
    QTest.mousePress(cv, Qt.LeftButton, Qt.NoModifier, scr(80, 200))
    QTest.mouseMove(cv, scr(300, 340))
    app.processEvents()
    QTest.mouseRelease(cv, Qt.LeftButton, Qt.NoModifier, scr(300, 340))
    app.processEvents()
    rects = [a for a in cv.anns if a.get("type") == "rect"]
    check("填充矩形已落对象", len(rects) == 1, str(len(rects)))
    if rects:
        r = rects[0]
        check("带 fill 颜色", r.get("fill") == "#ffd54f", str(r.get("fill")))
        check("带 fill_alpha", int(r.get("fill_alpha", 0)) == 110, str(r.get("fill_alpha")))
        check("有 box 几何", len(r.get("box") or []) == 4, str(r.get("box")))

    cv.set_tool("ellipse_fill")
    QTest.mousePress(cv, Qt.LeftButton, Qt.NoModifier, scr(340, 200))
    QTest.mouseMove(cv, scr(520, 320))
    app.processEvents()
    QTest.mouseRelease(cv, Qt.LeftButton, Qt.NoModifier, scr(520, 320))
    app.processEvents()
    ells = [a for a in cv.anns if a.get("type") == "ellipse"]
    check("填充椭圆已落对象", len(ells) == 1, str(len(ells)))
    check("椭圆也有 fill", bool(ells and ells[0].get("fill")))

    # ---------- 3. 手绘笔 ----------
    print("\n== 3. 手绘笔 ==")
    cv.set_tool("path")
    QTest.mousePress(cv, Qt.LeftButton, Qt.NoModifier, scr(120, 380))
    for k in range(1, 9):
        QTest.mouseMove(cv, scr(120 + k * 30, 380 - int(30 * (k % 3))))
        app.processEvents()
    QTest.mouseRelease(cv, Qt.LeftButton, Qt.NoModifier, scr(120 + 8 * 30, 380))
    app.processEvents()
    paths = [a for a in cv.anns if a.get("type") == "path"]
    check("手绘已落对象", len(paths) == 1, str(len(paths)))
    if paths:
        pts = paths[0].get("points") or []
        check("收集到多个点", len(pts) >= 4, "%d 个点" % len(pts))
        check("点是 [x,y] 坐标", len(pts[0]) == 2, str(pts[0]))
    # 只点一下不落对象
    n_before = len(cv.anns)
    QTest.mouseClick(cv, Qt.LeftButton, Qt.NoModifier, scr(600, 400))
    app.processEvents()
    check("只点一下不产生手绘对象", len(cv.anns) == n_before, str(len(cv.anns)))

    # ---------- 4. 对象编辑 ----------
    print("\n== 4. 对象编辑（移动 / 缩放） ==")
    cv.set_tool("pointer")
    cv._sel = None
    num = [a for a in cv.anns if a.get("type") == "number"][0]
    ox, oy = num["x"], num["y"]
    cv._set_selection([cv.anns.index(num)])
    cv._push_undo()
    cv._orig = dict(cv.anns[cv._sels[0]])
    cv._orig_list = {cv._sels[0]: dict(cv.anns[cv._sels[0]])}
    cv._drag_start = (ox, oy)
    cv._mode = "move"
    cv._drag_object(ox + 40, oy + 25)
    num = cv.anns[cv._sels[0]]      # 移动后画布里的对象是替换过的新字典
    check("序号能拖动", abs(num["x"] - (ox + 40)) < 1 and abs(num["y"] - (oy + 25)) < 1,
          "%.0f,%.0f" % (num["x"], num["y"]))
    cv._mode = "resize"
    cv._handle = "br"
    cv._orig = dict(num)
    cv._drag_object(num["x"] + 60, num["y"] + 60)
    num = cv.anns[cv._sels[0]]
    check("序号能缩放", num["size"] > 46, str(num["size"]))
    p0 = [a for a in cv.anns if a.get("type") == "path"][0]
    first = list(p0["points"][0])
    cv._set_selection([cv.anns.index(p0)])
    cv._orig = dict(p0)
    cv._orig_list = {cv._sels[0]: dict(p0)}
    cv._drag_start = (0, 0)
    cv._mode = "move"
    cv._drag_object(15, 10)
    p0 = cv.anns[cv._sels[0]]
    check("手绘能整体平移",
          abs(p0["points"][0][0] - (first[0] + 15)) < 1
          and abs(p0["points"][0][1] - (first[1] + 10)) < 1,
          str(p0["points"][0]))
    cv._mode = None

    # ---------- 5. 导出烘焙 ----------
    print("\n== 5. 导出烘焙 ==")
    base = Image.open(img_path).convert("RGB")
    baked = annotate.apply_annotations(base, cv.anns)
    baked.save(os.path.join(TMP, "baked.png"))
    px = baked.load()
    # 序号：圆心正中有白色数字，取偏一点的位置看主题色填充
    num0 = [a for a in cv.anns if a.get("type") == "number"][0]
    cx, cy = int(num0["x"]), int(num0["y"])
    r = num0["size"] / 2.0
    sx, sy = int(cx - r * 0.6), int(cy)
    c = px[min(baked.width - 1, sx), min(baked.height - 1, sy)]
    check("序号有主题色实心圆", c != (255, 255, 255) and c[0] > 150, str(c))
    # 白圈：圆外侧一点应是白的
    oc = px[min(baked.width - 1, int(cx + r + 1)), min(baked.height - 1, int(cy))]
    check("序号有白色描边（贴合任意底色）", oc == (255, 255, 255), str(oc))
    # 填充矩形：区域里应当是偏黄的浅色（原图是纯白）
    rb = rects[0]["box"]
    rc = px[int(rb[0] + rb[2] / 2), int(rb[1] + rb[3] / 2)]
    check("填充区域被染色", rc != (255, 255, 255) and rc[0] > rc[2], str(rc))
    # 手绘：路径上某点附近应有描边颜色
    hp = [(int(x), int(y)) for x, y in p0["points"]]
    hit = False
    for (hx, hy) in hp:
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                q = px[min(baked.width - 1, hx + dx), min(baked.height - 1, hy + dy)]
                if q[0] > 120 and q[1] < 140 and q[2] < 140:
                    hit = True
    check("手绘画出了线条", hit)

    print("\n%s" % ("ANNOT TOOLS TEST OK" if not FAILS else "FAILED: %s" % FAILS))
    cv.close()
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
