# -*- coding: utf-8 -*-
"""分层页面验证：画布 / 截图 / 录屏 / 标注 的合成、拖动缩放与导出位置。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw

from app.core import exporters, render, storage

SW, SH = 1600, 900


def make_step_assets(g):
    img = Image.new("RGB", (SW, SH), (252, 253, 253))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, SW, 60], fill=(46, 174, 106))
    d.rectangle([80, 120, 760, 220], fill=(228, 233, 236))
    d.rectangle([80, 280, 520, 340], fill=(222, 228, 232))
    img.save(os.path.join(g.steps_dir, "step_001.png"), "PNG")

    # 一段假录屏（GIF）+ 封面帧
    frames = []
    for i in range(6):
        f = Image.new("RGB", (640, 360), (18, 24, 20))
        ImageDraw.Draw(f).rectangle([40 + i * 30, 150, 240 + i * 30, 210],
                                    fill=(46, 174, 106))
        frames.append(f)
    gif = os.path.join(g.clips_dir, "clip_120000.gif")
    frames[0].save(gif, save_all=True, append_images=frames[1:], duration=100, loop=0)
    poster = os.path.join(g.clips_dir, "clip_120000_poster.png")
    frames[0].save(poster, "PNG")

    st = storage.Step(idx=1, image="step_001.png", title="步骤 1",
                      video="", gif="clip_120000.gif",
                      poster="clip_120000_poster.png", duration=3.4,
                      annotations=[{"type": "rect", "box": [90, 130, 660, 80],
                                    "color": "#e74c3c", "width": 4}])
    g.add_step(st)
    return st


print("== 1. 默认几何 ==")
g = storage.Guide(name="图层测试", category="测试")
g.save()
st = make_step_assets(g)
cw, ch, bg, sbox, cbox = render.page_geometry(g, st)
print("  画布 %dx%d 底色 %s" % (cw, ch, bg))
print("  截图 %s" % sbox)
print("  录屏 %s" % cbox)
assert (cw, ch) == (SW, SH)
assert sbox == [0, 0, SW, SH]
assert cbox and cbox[2] < cw, "录屏应默认放进右下角且小于画布"

print("\n== 2. 合成顺序：画布 → 截图 → 录屏 ==")
img = render.render_page_image(g, st)
assert img.size == (SW, SH), img.size
# 截图里的绿条（顶部）还在
assert img.getpixel((800, 30))[1] > 120, "截图内容应可见"
# 录屏位置上有播放角标（中央偏亮的白点）
cx = cbox[0] + cbox[2] // 2
cy = cbox[1] + cbox[3] // 2
r, gg, b = img.getpixel((cx, cy))
print("  录屏区域中心像素 = (%d, %d, %d)" % (r, gg, b))
assert r > 200 and gg > 200 and b > 200, "录屏区域应有白色播放角标"

print("\n== 3. 改画布 / 缩小截图 ==")
st.canvas = {"w": 1920, "h": 1080, "bg": "#eef3f0"}
st.shot_box = [60, 60, 1200, 675]
img2 = render.render_page_image(g, st)
assert img2.size == (1920, 1080)
edge = img2.getpixel((5, 5))
print("  画布边缘像素（应为底色 #eef3f0）= %s" % (edge,))
assert abs(edge[0] - 0xEE) < 4 and abs(edge[1] - 0xF3) < 4 and abs(edge[2] - 0xF0) < 4
# 录屏跟着画布放大
print("  录屏层仍在页内：", st.clip_box)
assert st.clip_box[0] + st.clip_box[2] <= 1920

print("\n== 4. 导出位置（PPTX / HTML）==")
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sample")
os.makedirs(out, exist_ok=True)
pptx = exporters.export_pptx(g, os.path.join(out, "layer.pptx"))
html_p = exporters.export_html(g, os.path.join(out, "layer.html"))
pdf_p = exporters.export_pdf(g, os.path.join(out, "layer.pdf"))

from pptx import Presentation
from pptx.util import Emu
prs = Presentation(pptx)
sl = prs.slides[1]
movies = [sh for sh in sl.shapes if sh.shape_type == 16 or
          getattr(sh, "has_video", False) or "video" in str(getattr(sh, "name", "")).lower()]
print("  幻灯片形状：%s" % [sh.name for sh in sl.shapes])
pics = [sh for sh in sl.shapes if sh.shape_type == 13]
assert pics, "应有整页合成图"
page_pic = max(pics, key=lambda s: s.width * s.height)
print("  整页图 %.2fx%.2f 英寸" % (page_pic.width / 914400, page_pic.height / 914400))
layers = [p for p in pics if p is not page_pic]
assert layers, "录屏应作为独立图层叠在页面上"
lp = layers[0]
rel_x = (lp.left - page_pic.left) / float(page_pic.width)
rel_y = (lp.top - page_pic.top) / float(page_pic.height)
rel_w = lp.width / float(page_pic.width)
print("  录屏图层相对位置 x=%.3f y=%.3f w=%.3f" % (rel_x, rel_y, rel_w))
exp_x = 993 / 1920.0   # 本节画布宽 1920
assert abs(rel_x - exp_x) < 0.02, (rel_x, exp_x)
assert rel_w < 0.5, "录屏图层应小于整页（是页面上的视频，不是整页视频）"

with open(html_p, encoding="utf-8") as f:
    doc = f.read()
assert "clip-layer" in doc, "HTML 里录屏应作为图层叠加"
import re
m = re.search(r'class="clip-layer" style="([^"]+)"', doc)
print("  HTML 录屏层样式：%s" % (m.group(1) if m else "—"))
assert m and "left:" in m.group(1) and "width:" in m.group(1)
assert os.path.getsize(pdf_p) > 3000
print("  导出 OK：pptx / html / pdf")

print("\n== 5. 编辑器里的拖动与缩放 ==")
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication
from app.ui.editor import StepEditor

app = QApplication.instance() or QApplication([])
e = StepEditor(g.guid)
e.resize(1360, 860)
e.show()
app.processEvents()
st = e.guide.steps[0]
render.materialize(e.guide, st)
before = list(st.shot_box)
pc = e.page
pc.set_zoom(0.25)
app.processEvents()


def press(x, y):
    pc.mousePressEvent(QMouseEvent(QEvent.MouseButtonPress, QPointF(x, y),
                                   Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))


def move(x, y):
    pc.mouseMoveEvent(QMouseEvent(QEvent.MouseMove, QPointF(x, y),
                                  Qt.NoButton, Qt.LeftButton, Qt.NoModifier))


def release(x, y):
    pc.mouseReleaseEvent(QMouseEvent(QEvent.MouseButtonRelease, QPointF(x, y),
                                     Qt.LeftButton, Qt.NoButton, Qt.NoModifier))


# 选中截图层并拖动
pc.set_selected("shot")
cx = int((before[0] + before[2] / 2) * pc.zoom)
cy = int((before[1] + before[3] / 2) * pc.zoom)
press(cx, cy)
assert pc._mode == "move", pc._mode
move(cx + 20, cy + 12)
release(cx + 20, cy + 12)
app.processEvents()
after = st.shot_box
dx = after[0] - before[0]
dy = after[1] - before[1]
print("  拖动截图：(%d,%d) -> (%d,%d)，位移 (%d,%d)" % (before[0], before[1], after[0], after[1], dx, dy))
assert abs(dx - 20 / pc.zoom) <= 4 and abs(dy - 12 / pc.zoom) <= 4, (dx, dy)

# 拖右下角缩放
b = list(st.shot_box)
rx = int((b[0] + b[2]) * pc.zoom)
ry = int((b[1] + b[3]) * pc.zoom)
press(rx, ry)
assert pc._mode == "resize" and pc._handle == "br", (pc._mode, pc._handle)
move(rx + 40, ry + 20)
release(rx + 40, ry + 20)
app.processEvents()
b2 = st.shot_box
print("  缩放截图：%dx%d -> %dx%d" % (b[2], b[3], b2[2], b2[3]))
assert b2[2] > b[2] and b2[3] > b[3]
ratio0 = b[2] / float(b[3])
ratio1 = b2[2] / float(b2[3])
assert abs(ratio0 - ratio1) < 0.02, "缩放应保持比例"

# 选中录屏层并移动
pc.set_selected("clip")
cb = list(st.clip_box)
mx = int((cb[0] + cb[2] / 2) * pc.zoom)
my = int((cb[1] + cb[3] / 2) * pc.zoom)
press(mx, my)
assert pc.sel == "clip"
move(mx - 30, my - 20)
release(mx - 30, my - 20)
app.processEvents()
print("  移动录屏：(%d,%d) -> (%d,%d)" % (cb[0], cb[1], st.clip_box[0], st.clip_box[1]))
assert st.clip_box[0] != cb[0] or st.clip_box[1] != cb[1]

# 保存后再读回
saved = storage.Guide.load(g.guid).steps[0]
print("  落盘：canvas=%s shot=%s clip=%s" % (saved.canvas, saved.shot_box, saved.clip_box))
assert saved.canvas.get("w") == 1600 and saved.shot_box == st.shot_box

# 图层按钮切换
e._on_layer_click("canvas")
app.processEvents()
assert e.page.sel == "canvas" and e.act_stack.currentIndex() == 0
e._on_layer_click("shot")
assert e.act_stack.currentIndex() == 1
print("  图层面板切换 OK")

e.close()
g.delete()
print("\nLAYER TEST OK")
