# -*- coding: utf-8 -*-
"""预览图：标注新工具（序号 / 填充图形 / 手绘笔）、列表多选、资料库多选。

离屏渲染，使用临时目录，不动真实数据。
"""
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_prev14_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import render, storage  # noqa: E402
from app.ui.editor import StepEditor  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402
from app.ui.theme import QSS  # noqa: E402

OUT = os.path.dirname(os.path.abspath(__file__))


def fake_app(w=1600, h=900, title="主界面", accent=(46, 174, 106)):
    img = Image.new("RGB", (w, h), (244, 246, 245))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w, 46], fill=accent)
    d.rectangle([0, 46, 300, h - 60], fill=(236, 240, 238))
    d.rectangle([330, 90, w - 40, h - 200], fill=(255, 255, 255),
                outline=(214, 220, 216), width=2)
    for i in range(5):
        d.rectangle([360, 130 + i * 72, 360 + 560, 172 + i * 72], fill=(232, 236, 234))
    d.rectangle([0, h - 48, w, h], fill=(38, 42, 40))
    d.text((340, 60), title, fill=(30, 40, 35))
    return img


def main():
    app = QApplication([])
    app.setStyleSheet(QSS)

    g = storage.Guide(name="标注新工具演示", category="产品手册")
    g.save()
    for i, (acc, t) in enumerate([((46, 174, 106), "步骤：打开设置面板"),
                                  ((34, 118, 190), "步骤：选择导出格式"),
                                  ((222, 82, 34), "步骤：确认导出位置")], 1):
        name = "step_%03d.png" % i
        raw = "raw_%03d.png" % i
        img = fake_app(1600, 900, t, acc)
        img.save(os.path.join(g.steps_dir, raw))
        img.save(os.path.join(g.steps_dir, name))
        g.add_step(storage.Step(idx=i, image=name, raw=raw, title="步骤 %d" % i,
                                caption="讲解：这里要特别注意选项的顺序。",
                                clicks=[{"x": 600 + i * 90, "y": 420, "n": i}],
                                canvas={"w": 1600, "h": 900, "bg": "#ffffff"},
                                shot_box=[0, 0, 1600, 900]))
    render.rebake_all(g)

    ed = StepEditor(g.guid)
    ed.resize(1400, 900)
    ed.show()
    app.processEvents()

    # 进标注页，画上序号 / 填充矩形 / 手绘 / 填充椭圆
    ed.reload(0)
    ed.ribbon.setCurrentIndex(1)
    ed._enter_annot()
    app.processEvents()
    cv = ed._canvas
    col = cv.color
    cv.color.setNamedColor("#1d8a52")
    for i, (x, y) in enumerate([(430, 200), (430, 300), (430, 400)]):
        cv.anns.append({"type": "number", "x": x, "y": y, "n": i + 1,
                        "color": "#1d8a52", "size": 54})
    cv.anns.append({"type": "rect", "box": [520, 200, 620, 200],
                    "color": "#e67e22", "width": 5,
                    "fill": "#ffe082", "fill_alpha": 120})
    import math
    pts = [[1150 + k * 4.0, 300 + 120 * math.sin(k / 12.0) - k * 1.6]
           for k in range(48)]
    cv.anns.append({"type": "path", "points": pts, "color": "#e74c3c", "width": 6})
    cv.anns.append({"type": "ellipse", "box": [560, 470, 300, 210],
                    "color": "#2277cc", "width": 5,
                    "fill": "#4fc3f7", "fill_alpha": 90})
    cv.update()
    app.processEvents()
    p1 = os.path.join(OUT, "preview_annot_tools.png")
    ed.grab().save(p1)
    print("标注新工具 ->", p1)

    # 退出标注，回到列表：多选第 1、3 页
    ed._finish_annot(True)
    app.processEvents()
    ed.ribbon.setCurrentIndex(0)
    lst = ed.list
    lst.clearSelection()
    lst.item(0).setSelected(True)
    lst.item(2).setSelected(True)
    app.processEvents()
    p2 = os.path.join(OUT, "preview_step_multiselect.png")
    ed.grab().save(p2)
    print("步骤多选 ->", p2)
    ed.close()

    # 资料库：多选两份教程
    for extra in ("客户培训教程", "售后排查手册"):
        gg = storage.Guide(name=extra, category="产品手册")
        gg.save()
        for i in (1, 2):
            n = "step_%03d.png" % i
            fake_app(800, 450, extra, (34, 118, 190)).save(
                os.path.join(gg.steps_dir, n))
            gg.add_step(storage.Step(idx=i, image=n, title="步骤 %d" % i))
    mw = MainWindow()
    mw.resize(1180, 760)
    mw.show()
    mw.switch_page(1)          # 切到「资料库」
    app.processEvents()
    rows = [mw.guide_list.item(i) for i in range(mw.guide_list.count())
            if mw.guide_list.item(i).data(Qt.UserRole)]
    mw.guide_list.clearSelection()
    rows[0].setSelected(True)
    rows[2].setSelected(True)
    app.processEvents()
    p3 = os.path.join(OUT, "preview_library_multiselect.png")
    mw.grab().save(p3)
    print("资料库多选 ->", p3, "选中", len(mw._selected_guids()), "份")
    mw.close()

    g.delete()
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    main()
