# -*- coding: utf-8 -*-
"""v2.11.1 预览图：工具行「选中态实心高亮」+ 抓拍条选中态。

跑法：.venv/Scripts/python.exe tests/preview_v2111.py
出图：tests/_out/v2111_ribbon_badge.png / v2111_ribbon_arrow.png / v2111_snapbar.png

注意：**不要**用 QT_QPA_PLATFORM=offscreen 跑这个脚本 —— offscreen 平台下中文字体
回退不上，出的图全是方块。这里用真实平台 + WA_DontShowOnScreen（窗口不上屏，
但字体/样式都是真的）。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_prev2111_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.pop("QT_QPA_PLATFORM", None)

from PIL import Image, ImageDraw  # noqa: E402

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QColor, QPainter, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

APP = QApplication.instance() or QApplication([])

from app.core import storage  # noqa: E402
from app.ui import theme  # noqa: E402
from app.ui.editor import TAB_DRAW, StepEditor  # noqa: E402

APP.setStyleSheet(theme.QSS)

OUT = os.path.join(ROOT, "tests", "_out")
os.makedirs(OUT, exist_ok=True)


def make_guide():
    g = storage.Guide(name="预览 v2111", category="__test__")
    g.save()
    img = Image.new("RGB", (1600, 900), (246, 248, 250))
    d = ImageDraw.Draw(img)
    d.rectangle([80, 60, 1520, 120], fill=(255, 255, 255), outline=(208, 216, 222))
    d.text((110, 84), "Cast-Designer  /  Die Casting  /  Runner Design",
           fill=(70, 82, 94))
    for i in range(4):
        y = 170 + i * 150
        d.rectangle([80, y, 700, y + 110], fill=(255, 255, 255),
                    outline=(214, 222, 228))
        d.text((110, y + 46), "parameter %d" % (i + 1), fill=(96, 108, 120))
        d.rectangle([760, y, 1520, y + 110], fill=(250, 252, 250),
                    outline=(214, 222, 228))
    fn = g.unique_step_file()
    raw = g.raw_name_of(fn)
    img.save(os.path.join(g.steps_dir, raw), "PNG")
    img.save(os.path.join(g.steps_dir, fn), "PNG")
    g.steps.append(storage.Step(
        idx=1, image=fn, title="步骤 1", raw=raw,
        canvas={"w": 1920, "h": 1080, "bg": "#ffffff"},
        shot_box=[160, 90, 1600, 900]))
    g.save()
    return g


def save_widget(w, name, pad=10, bg=QColor("#ffffff")):
    pm = w.grab()
    out = QPixmap(pm.width() + pad * 2, pm.height() + pad * 2)
    out.fill(bg)
    p = QPainter(out)
    p.drawPixmap(pad, pad, pm)
    p.end()
    dst = os.path.join(OUT, name)
    out.save(dst, "PNG")
    print("  ->", dst, "%dx%d" % (out.width(), out.height()))
    return dst


def main():
    g = make_guide()
    ed = StepEditor(g.guid)
    ed.setAttribute(Qt.WA_DontShowOnScreen, True)   # 上屏但不可见：布局/字体都是真的
    ed.resize(1500, 900)
    ed.show()
    APP.processEvents()
    ed.ribbon.setCurrentIndex(TAB_DRAW)
    APP.processEvents()

    ribbon = ed.ribbon

    # 1) 「编号点」选中
    ed._set_tool("badge")
    APP.processEvents()
    save_widget(ribbon, "v2111_ribbon_badge.png")

    # 2) 「箭头」选中（对照：证明换工具时高亮跟着走）
    ed._set_tool("arrow")
    APP.processEvents()
    save_widget(ribbon, "v2111_ribbon_arrow.png")

    # 3) 整窗（看高亮在实际界面里的分量）
    ed._set_tool("text")
    APP.processEvents()
    save_widget(ed, "v2111_window.png", pad=0)

    # 4) 抓拍条选中态
    try:
        from app.ui import snap_overlay as so
        bar = so._SnapBar()
        bar.setAttribute(Qt.WA_DontShowOnScreen, True)
        bar.show()
        APP.processEvents()
        if hasattr(bar, "set_tool"):
            bar.set_tool("rect")
            APP.processEvents()
        save_widget(bar, "v2111_snapbar.png", pad=12, bg=QColor("#e8edf2"))
    except Exception as exc:
        print("  [warn] 抓拍条预览失败:", exc)

    ed.close()
    print("preview done")


if __name__ == "__main__":
    main()
