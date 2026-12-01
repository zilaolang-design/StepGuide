# -*- coding: utf-8 -*-
import os, sys, tempfile
sys.path.insert(0, ".")
TMP = tempfile.mkdtemp(prefix="sg_shot_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PIL import Image, ImageDraw
from PySide6.QtWidgets import QApplication
from app.core import storage
from app.ui.editor import StepEditor, TAB_REC
from app.ui.main_window import MainWindow
from app.ui.theme import QSS

app = QApplication([]); app.setStyleSheet(QSS)
g = storage.Guide(name="录屏功能预览", category="C3P-Cast"); g.save()
for i in range(3):
    img = Image.new("RGB", (1600, 900), (240, 244, 247))
    d = ImageDraw.Draw(img); d.rectangle([0, 0, 1600, 52], fill=(46, 174, 106))
    d.rectangle([60, 100, 1540, 840], fill=(255, 255, 255), outline=(205, 214, 220), width=3)
    d.text((80, 130), "StepGuide demo page %d" % (i + 1), fill=(110, 125, 140))
    name = g.unique_step_file(); raw = g.raw_name_of(name)
    img.save(os.path.join(g.steps_dir, raw), "PNG"); img.save(os.path.join(g.steps_dir, name), "PNG")
    g.steps.append(storage.Step(idx=i+1, image=name, title="步骤 %d" % (i+1), raw=raw,
                                canvas={"w": 1920, "h": 1080, "bg": "#ffffff"},
                                shot_box=[160, 90, 1600, 900]))
g.save()
ed = StepEditor(g.guid)
ed.resize(1400, 860)
ed.ribbon.setCurrentIndex(TAB_REC)
ed.show(); app.processEvents()
ed.grab().save("tests/preview_editor_record_tab.png")
print("editor shot ok", ed.size())

mw = MainWindow(); mw.resize(1200, 820); mw.show(); app.processEvents()
mw.switch_page(3); app.processEvents()   # 设置（顶栏第 4 项）
# 设置 → 录屏
for i in range(mw.settings_nav.count()):
    if mw.settings_nav.item(i).text() == "录屏":
        mw.settings_nav.setCurrentRow(i); break
app.processEvents()
mw.grab().save("tests/preview_settings_record.png")
print("settings shot ok")
