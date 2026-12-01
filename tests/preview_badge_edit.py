# -*- coding: utf-8 -*-
"""预览：步骤编号在标注画布里可选中/拖动/重排（出图到 tests/_pv_*.png）。

跑法：QT_QPA_PLATFORM=offscreen python tests/preview_badge_edit.py
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp(prefix="stepguide_pvbadge_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw                                    # noqa: E402
from PySide6.QtWidgets import QApplication                          # noqa: E402

from app.core import render, storage                                # noqa: E402
from app.ui.editor import TAB_DRAW, StepEditor                      # noqa: E402
from app.ui.theme import QSS                                        # noqa: E402

APP = QApplication.instance() or QApplication([])
APP.setStyleSheet(QSS)
OUT = os.path.dirname(os.path.abspath(__file__))


def pump(sec=0.05):
    end = time.time() + sec
    while time.time() < end:
        APP.processEvents()
        time.sleep(0.01)


def main():
    g = storage.Guide(name="编号编辑预览", category="__test__")
    g.save()
    img = Image.new("RGB", (1600, 900), (248, 250, 251))
    d = ImageDraw.Draw(img)
    d.rectangle([60, 60, 1540, 840], fill=(255, 255, 255), outline=(206, 213, 209))
    for i in range(3):
        d.rectangle([260 + i * 380, 300, 520 + i * 380, 380],
                    fill=(238, 242, 246), outline=(190, 200, 210))
        d.text((300 + i * 380, 330), "Command %d" % (i + 1), fill=(70, 80, 92))
    fn = g.unique_step_file()
    raw = g.raw_name_of(fn)
    img.save(os.path.join(g.steps_dir, raw), "PNG")
    clicks = [{"x": c[0], "y": c[1], "n": i + 1}
              for i, c in enumerate([(390, 340), (770, 340), (1150, 340)])]
    st = storage.Step(idx=1, image=fn, title="步骤 1", raw=raw,
                      canvas={"w": 1920, "h": 1080, "bg": "#ffffff"},
                      shot_box=[160, 90, 1600, 900], clicks=clicks,
                      click=[clicks[0]["x"], clicks[0]["y"]])
    g.steps.append(st)
    g.save()
    render.rebake_clicks(g, st)

    ed = StepEditor(g.guid)
    ed.resize(1280, 800)
    ed.show()
    pump(0.2)
    ed.ribbon.setCurrentIndex(TAB_DRAW)
    pump(0.3)
    cv = ed._canvas
    cv.grab()
    pump(0.05)
    p1 = os.path.join(OUT, "_pv_badge_before.png")
    cv.grab().save(p1)

    # 选中第 2 个编号 + 删掉它 → 3、4 自动补成 2
    cv._sel_badge = 1
    cv.update()
    pump(0.05)
    p2 = os.path.join(OUT, "_pv_badge_selected.png")
    cv.grab().save(p2)
    cv.delete_badge_selected()
    pump(0.3)
    p3 = os.path.join(OUT, "_pv_badge_after_delete.png")
    cv.grab().save(p3)
    print("已出图：")
    for p in (p1, p2, p3):
        print("  " + p)
    ed.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
