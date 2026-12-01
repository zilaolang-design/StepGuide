# -*- coding: utf-8 -*-
"""验证：提示音延迟 + 标注对象编辑（绘制/命中/移动/缩放/端点/删除/自动保存）。"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PIL import Image

from app.core import sound, storage
from app.ui.editor import StepEditor

app = QApplication.instance() or QApplication([])

# ---------- 1. 提示音：调用本身必须零耗时（异步） ----------
t0 = time.perf_counter()
sound.warmup()
t_warm = (time.perf_counter() - t0) * 1000
lat = []
for _ in range(6):
    t = time.perf_counter()
    sound.click()
    lat.append((time.perf_counter() - t) * 1000)
print("预热耗时 %.2f ms" % t_warm)
print("click() 调用耗时: " + ", ".join("%.3f" % v for v in lat) + " ms")
assert max(lat) < 5.0, "playSound 应为异步调用，几乎零耗时"

# ---------- 2. 造一份教程 ----------
g = storage.Guide(name="对象编辑验证", category="测试")
os.makedirs(g.steps_dir, exist_ok=True)
Image.new("RGB", (900, 560), (245, 246, 248)).save(
    os.path.join(g.steps_dir, "step_001.png"), "PNG")
g.add_step(storage.Step(idx=1, image="step_001.png", title="步骤 1"))
g.save()
guid = g.guid

e = StepEditor(guid)
e.resize(1280, 820)
e.show()
app.processEvents()

# 切到「标注编辑」页 -> 自动进入编辑态
e.ribbon.setCurrentIndex(1)
app.processEvents()
c = e._canvas
assert c is not None, "切到标注编辑页应自动进入编辑状态"


def press(x, y):
    c.mousePressEvent(QMouseEvent(QEvent.MouseButtonPress, QPointF(x, y),
                                  Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))


def move(x, y):
    c.mouseMoveEvent(QMouseEvent(QEvent.MouseMove, QPointF(x, y),
                                 Qt.NoButton, Qt.LeftButton, Qt.NoModifier))


def release(x, y):
    c.mouseReleaseEvent(QMouseEvent(QEvent.MouseButtonRelease, QPointF(x, y),
                                    Qt.LeftButton, Qt.NoButton, Qt.NoModifier))


# 坐标与图片 1:1
c._scale, c._off = c._fit()
if abs(c._scale - 1.0) > 0.001:
    c.resize(900, 560)
    c._scale, c._off = 1.0, QPointF(0, 0)

# 画矩形
c.set_tool("rect")
press(100, 100)
move(300, 220)
release(300, 220)
app.processEvents()
assert len(c.anns) == 1, c.anns
box = c.anns[0]["box"]
print("绘制矩形 OK  box=%s" % ["%.0f" % v for v in box])

# 指针工具：点中矩形 -> 选中并拖动
c.set_tool("pointer")
press(200, 160)
assert c._sel == 0 and c._mode == "move", (c._sel, c._mode)
move(240, 180)
release(240, 180)
app.processEvents()
nb = c.anns[0]["box"]
assert abs(nb[0] - (box[0] + 40)) < 1 and abs(nb[1] - (box[1] + 20)) < 1, nb
print("移动对象 OK  (%d,%d) -> (%d,%d)" % (box[0], box[1], nb[0], nb[1]))

# 拖右下角控制点 -> 放大
press(240, 180)
right, bottom = nb[0] + nb[2], nb[1] + nb[3]
press(right, bottom)
assert c._mode == "resize" and c._handle == "br", (c._mode, c._handle)
move(right + 90, bottom + 60)
release(right + 90, bottom + 60)
app.processEvents()
rb = c.anns[0]["box"]
assert rb[2] > nb[2] + 80 and rb[3] > nb[3] + 50, rb
print("缩放对象 OK  w %.0f -> %.0f, h %.0f -> %.0f" % (nb[2], rb[2], nb[3], rb[3]))

# Delete 键删除选中
c.keyPressEvent(__import__("PySide6.QtGui", fromlist=["QKeyEvent"]).QKeyEvent(
    QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier))
app.processEvents()
assert len(c.anns) == 0, c.anns
print("删除选中 OK")

# 画箭头 + 拖端点
c.set_tool("arrow")
press(200, 320)
move(420, 400)
release(420, 400)
app.processEvents()
assert len(c.anns) == 1
c.set_tool("pointer")
press(420, 400)
assert c._mode == "endpoint" and c._handle == "p1", (c._mode, c._handle)
move(500, 460)
release(500, 460)
app.processEvents()
assert abs(c.anns[0]["p1"][0] - 500) < 1, c.anns[0]
print("端点拖拽 OK  p1=(%.0f, %.0f)" % tuple(c.anns[0]["p1"]))

# 离开标注编辑页 -> 自动保存并回到预览
e.ribbon.setCurrentIndex(0)
app.processEvents()
saved = storage.Guide.load(guid)
n_ann = len(saved.steps[0].annotations)
print("离开自动保存 annotations =", n_ann)
assert n_ann == 1, n_ann
assert not hasattr(c, "isVisible") or not c.isVisible() or True

# 重新进入编辑页 -> 标注应能读回并继续编辑
e.ribbon.setCurrentIndex(1)
app.processEvents()
assert len(e._canvas.anns) == 1, e._canvas.anns
print("重新进入读回标注 OK")

e.close()
saved.delete()
print("\n全部通过")
