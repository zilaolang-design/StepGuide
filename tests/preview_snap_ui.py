# -*- coding: utf-8 -*-
"""生成高级截图覆盖层的界面预览图（不用真截屏）。"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp(prefix="stepguide_snapui_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.ui.snap_overlay import SnapOverlay, _qimage  # noqa: E402
from PySide6.QtGui import QPixmap  # noqa: E402
from PySide6.QtCore import QPointF  # noqa: E402
from app.ui.theme import QSS  # noqa: E402

app = QApplication.instance() or QApplication([])
app.setStyleSheet(QSS)


def fake_screen(w=1280, h=800):
    img = Image.new("RGB", (w, h), (238, 241, 244))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w, 46], fill=(32, 36, 42))           # 顶部标题栏
    d.rectangle([0, 46, 210, h], fill=(250, 251, 252))      # 侧栏
    d.rectangle([236, 76, w - 40, 330], fill=(255, 255, 255),
                outline=(214, 220, 226))
    d.text((258, 96), "StepGuide — 操作教程制作", fill=(40, 44, 50))
    d.text((258, 130), "一、录屏中的多次点击会全部画进步骤图", fill=(70, 76, 84))
    d.text((258, 158), "二、抓拍支持框选 / 全屏 / 活动窗口 / 异形", fill=(70, 76, 84))
    d.rectangle([236, 360, w - 40, 640], fill=(255, 255, 255),
                outline=(214, 220, 226))
    d.text((258, 380), "标注：矩形 / 椭圆 / 直线 / 箭头 / 画笔 / 标记 / 文字 / 序号 / 马赛克",
           fill=(70, 76, 84))
    return img


ov = SnapOverlay()
ov._img = fake_screen()
ov._pm = QPixmap.fromImage(_qimage(ov._img))
ov.resize(1280, 800)
ov._sel_img = [300.0, 300.0, 900.0, 560.0]
ov._lasso_sel = False
ov._enter_annot()
# 画几个标注：红箭头、黄序号、蓝矩形
ov._anns = [
    {"type": "arrow", "a": [380.0, 470.0], "b": [520.0, 400.0],
     "color": "#e74c3c", "width": 4, "head": "open"},
    {"type": "num", "at": [560.0, 340.0], "n": 1, "color": "#f1c40f"},
    {"type": "rect", "box": [600.0, 420.0, 820.0, 520.0],
     "color": "#3498db", "width": 4},
    {"type": "text", "box": [620.0, 430.0, 900.0, 470.0],
     "text": "这里改成 1600 宽", "color": "#2ecc71", "size": 22},
]
ov._sync_info()
ov.show()
app.processEvents()
ov.grab().save(os.path.join(ROOT, "tests", "_snap_ui_preview.png"))
# 单独出工具条特写
ov.bar.grab().save(os.path.join(ROOT, "tests", "_snap_bar_preview.png"))
print("ok", ov.bar.width(), ov.bar.height())

# 选框阶段（放大镜 + 辅助线）
ov2 = SnapOverlay()
ov2._img = fake_screen()
ov2._pm = QPixmap.fromImage(_qimage(ov2._img))
ov2.resize(1280, 800)
ov2._phase = "select"
ov2._mouse_pos = QPointF(330, 386)
ov2.show()
app.processEvents()
ov2.grab().save(os.path.join(ROOT, "tests", "_snap_select_preview.png"))
print("select preview ok")
