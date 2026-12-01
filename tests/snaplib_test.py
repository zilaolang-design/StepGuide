# -*- coding: utf-8 -*-
"""v2.8 抓拍库 / 高级截图回归：
1. snaplib：入库/查询/改名/AI 结果/删除；标注烘焙（六种工具）；矩形/异形裁切
2. AI：snap_ai_messages 四种识别（消息结构、带图）、结果入库
3. 覆盖层逻辑：选区→标注→保存入库、异形透明、撤销、AI 先落库
4. 主窗口集成：导航页/托盘/全局热键行/独立录屏抓拍入库
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_snaplib_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import ai, snaplib, storage  # noqa: E402

FAILS = []
APP = QApplication.instance() or QApplication([])


def check(label, ok, extra=""):
    print("  %-52s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def base_img(w=800, h=500):
    img = Image.new("RGB", (w, h), (245, 247, 249))
    d = ImageDraw.Draw(img)
    d.rectangle([40, 40, 760, 460], fill=(255, 255, 255),
                outline=(210, 216, 220), width=2)
    d.rectangle([70, 70, 300, 130], fill=(228, 233, 236))
    return img


def press(widget, x, y, btn=Qt.LeftButton):
    e = QMouseEvent(QEvent.MouseButtonPress, QPointF(x, y), QPointF(x, y),
                    btn, btn, Qt.NoModifier)
    widget.mousePressEvent(e)


def release(widget, x, y, btn=Qt.LeftButton):
    e = QMouseEvent(QEvent.MouseButtonRelease, QPointF(x, y), QPointF(x, y),
                    btn, btn, Qt.NoModifier)
    widget.mouseReleaseEvent(e)


def move(widget, x, y):
    e = QMouseEvent(QEvent.MouseMove, QPointF(x, y), QPointF(x, y),
                    Qt.NoButton, Qt.NoButton, Qt.NoModifier)
    widget.mouseMoveEvent(e)


print("== [1] snaplib 基础 ==")
n0 = len(snaplib.list_snaps())
rec = snaplib.add_image(base_img(), title="测试截图一", source="tray")
check("入库返回记录", bool(rec.get("id")) and rec.get("file", "").startswith("snap_"))
check("宽高正确", rec.get("w") == 800 and rec.get("h") == 500)
check("列表 +1", len(snaplib.list_snaps()) == n0 + 1)
g = snaplib.get(rec["id"])
check("get 找得到且 path 有效", bool(g) and os.path.isfile(g["path"]))
check("list 附带 path/size", bool(g.get("path")) and g.get("size", 0) > 0)
check("搜索命中", len(snaplib.list_snaps("测试")) == 1)
check("搜索不命中", len(snaplib.list_snaps("不存在的词")) == 0)
snaplib.rename(rec["id"], "改名后的截图")
check("改名生效", snaplib.get(rec["id"])["title"] == "改名后的截图")
snaplib.set_ai(rec["id"], "ocr", "识别出的文字")
snaplib.set_ai(rec["id"], "translate", "翻译文字")
check("AI 结果入库", snaplib.get(rec["id"])["ai"].get("ocr") == "识别出的文字"
      and snaplib.get(rec["id"])["ai"].get("translate") == "翻译文字")
check("total_size > 0", snaplib.total_size() > 0)
sid = rec["id"]
check("删除", snaplib.remove(sid) and snaplib.get(sid) is None
      and not os.path.isfile(g["path"]))
check("删除后列表复原", len(snaplib.list_snaps()) == n0)

print("== [2] 标注烘焙 ==")
img = base_img()
anns = [
    {"type": "rect", "box": [10, 10, 200, 90]},
    {"type": "ellipse", "box": [220, 10, 380, 90]},
    {"type": "arrow", "a": [400, 50], "b": [560, 50]},
    {"type": "pen", "pts": [[600, 20], [640, 60], [700, 30]]},
    {"type": "text", "box": [10, 110, 400, 0], "text": "这是标注文字\n第二行"},
    {"type": "num", "at": [500, 150], "n": 2},
]
out = snaplib.apply_annotations(img, anns)
px_red = 0
for x in range(5, 205):
    p = out.getpixel((x, 10))
    if p[0] > 180 and p[1] < 120:
        px_red += 1
check("矩形描边画上了", px_red > 100, "%d px" % px_red)
check("箭头终点变了", img.getpixel((560, 50)) != out.getpixel((560, 50)))
# v2.12：4× 超采样后数字笔画更精确，圆心单点可能正落在白色「2」上，
# 所以按整块圆标区域统计红色像素，而不是赌一个像素。
badge_red = sum(1 for x in range(488, 513) for y in range(138, 163)
                if (lambda p: p[0] > 180 and p[1] < 120)(out.getpixel((x, y))))
check("序号圆标盖上去", badge_red > 100, "%d px" % badge_red)
check("空标注原样返回（不复制）", snaplib.apply_annotations(img, []) is img)
check("文字标注渲染不抛异常", out is not None and out.size == img.size)

print("== [3] 裁切 ==")
c = snaplib.crop_region(img, [50, 60, 400, 300])
check("矩形裁切尺寸", c.size == (350, 240))
c2 = snaplib.crop_region(img, [-10, -10, 99999, 40])
check("越界裁切收敛", c2 is not None and c2.width <= img.width)
check("过小裁切返回 None", snaplib.crop_region(img, [10, 10, 11, 11]) is None)
poly = [(100, 100), (400, 100), (100, 300), (100, 100)]
l = snaplib.crop_lasso(img, poly)
check("异形裁切尺寸=包围盒", l.size == (301, 201))
check("异形外透明", l.mode == "RGBA" and l.getpixel((290, 190))[3] == 0)
check("异形内不透明", l.getpixel((50, 50))[3] == 255)
check("点数不足返回 None", snaplib.crop_lasso(img, [(1, 1), (2, 2)]) is None)

print("== [4] AI 识别消息 ==")
tmp_png = os.path.join(TMP, "ai_probe.png")
base_img(640, 400).save(tmp_png)
for kind, kw in (("ocr", "识别这张截图里的所有文字"),
                 ("translate", "翻译成简体中文"),
                 ("table", "Markdown 表格"),
                 ("formula", "LaTeX")):
    msgs = ai.snap_ai_messages(kind, tmp_png)
    ok = (len(msgs) == 2 and msgs[0]["role"] == "system"
          and msgs[1]["role"] == "user"
          and isinstance(msgs[1]["content"], list)
          and any(c.get("type") == "image_url" for c in msgs[1]["content"])
          and kw in msgs[1]["content"][0]["text"])
    check("snap_ai_messages(%s)" % kind, ok)
check("未知 kind 兜底为 ocr",
      "所有文字" in ai.snap_ai_messages("nope", tmp_png)[1]["content"][0]["text"])

print("== [5] 覆盖层逻辑（offscreen）==")
from app.ui.snap_overlay import (PALETTE, SnapOverlay, TOOLS,  # noqa: E402
                                 PinnedSnap)

ov = SnapOverlay()
ov._img = base_img(640, 400)
ov.resize(640, 400)
ov._sel_img = [50, 40, 450, 340]
ov._lasso_sel = False
ov._enter_annot()
check("进入标注阶段", ov._phase == "annot")
check("工具条两行都在", ov.bar.height() > 40 and len(ov.bar._tool_btns) == len(TOOLS))
check("九种标注工具齐全", set(ov.bar._tool_btns) == set(TOOLS)
      and "mosaic" in TOOLS and "marker" in TOOLS)
check("色板 8 色", len(ov.bar._sw_btns) == 8
      and ov.bar._sw_btns[0].toolTip() == PALETTE[0])
ov._set_tool("rect")
check("工具选中", ov._tool == "rect")
ov._set_tool("rect")
check("再点同工具=取消", ov._tool == "")
# 序号标注
ov._set_tool("num")
press(ov, 200, 200)
check("序号点一下 +1", len(ov._anns) == 1 and ov._anns[0]["n"] == 1
      and ov._num_next == 2)
press(ov, 260, 220)
check("序号再点 +1", len(ov._anns) == 2 and ov._anns[1]["n"] == 2)
ov._undo()
check("撤销序号", len(ov._anns) == 1 and ov._num_next == 2)
ov._redo_last()
check("重做序号", len(ov._anns) == 2 and ov._num_next == 3)
ov._undo()
# 矩形标注（坐标存 image 空间，widget=1:1 时等于点击坐标）
ov._set_tool("rect")
press(ov, 100, 100)
move(ov, 180, 150)
release(ov, 180, 150)
check("矩形标注落库（image 坐标）", len(ov._anns) == 2
      and ov._anns[-1]["type"] == "rect"
      and abs(ov._anns[-1]["box"][0] - 100) < 2
      and abs(ov._anns[-1]["box"][2] - 180) < 2, str(ov._anns[-1]))
# 直线
ov._set_tool("line")
press(ov, 200, 60)
move(ov, 260, 90)
release(ov, 260, 90)
check("直线标注", ov._anns[-1]["type"] == "line")
# 箭头
ov._set_tool("arrow")
press(ov, 120, 120)
move(ov, 160, 160)
release(ov, 160, 160)
check("箭头标注", ov._anns[-1]["type"] == "arrow")
# 画笔
ov._set_tool("pen")
press(ov, 130, 130)
for x, y in ((140, 140), (150, 150), (160, 160)):
    move(ov, x, y)
release(ov, 160, 160)
check("画笔标注多点", ov._anns[-1]["type"] == "pen"
      and len(ov._anns[-1]["pts"]) == 4)
# 荧光笔（半透明粗线）
ov._set_tool("marker")
press(ov, 200, 200)
move(ov, 240, 200)
release(ov, 240, 200)
check("荧光笔半透明", ov._anns[-1]["type"] == "marker"
      and ov._anns[-1].get("alpha") == 90)
# 马赛克
ov._set_tool("mosaic")
press(ov, 300, 250)
move(ov, 380, 310)
release(ov, 380, 310)
check("马赛克标注", ov._anns[-1]["type"] == "mosaic"
      and ov._anns[-1].get("block") == 12)
# 填充 + 虚线样式作用到图形
ov._style_changed("fill", True)
ov._style_changed("dash", True)
ov._style_changed("color", PALETTE[4])
ov._set_tool("ellipse")
press(ov, 60, 60)
move(ov, 140, 120)
release(ov, 140, 120)
last = ov._anns[-1]
check("填充/虚线/颜色进元数据", last.get("fill") and last.get("dash")
      and last["color"] == PALETTE[4], str(last))
ov._style_changed("fill", False)
ov._style_changed("dash", False)
# 文字工具：就地输入框（v2.10 修：外部 QInputDialog 会被全屏置顶覆盖层挡住）
ov._set_tool("text")
press(ov, 140, 140)
check("点文字工具弹出就地输入框", ov._text_edit is not None)
check("输入框挂在覆盖层上（一定可见）",
      ov._text_edit is not None and ov._text_edit.parent() is ov)
if ov._text_edit is not None:
    check("输入框位置在点击处",
          abs(ov._text_edit.x() - 140) <= 2 and abs(ov._text_edit.y() - 140) <= 2,
          "(%d,%d)" % (ov._text_edit.x(), ov._text_edit.y()))
    ov._text_edit.setPlainText("标注文字内容")
    ov._commit_text_editor(True)
check("文字标注落库", ov._anns[-1]["type"] == "text"
      and ov._anns[-1]["text"] == "标注文字内容")
check("文字坐标存 image 空间（框宽 >0）",
      ov._anns[-1]["box"][2] > ov._anns[-1]["box"][0])
check("确认后输入框已关闭", ov._text_edit is None)
# Esc = 取消，不落库
n_txt = len(ov._anns)
press(ov, 200, 260)
ov._text_edit.setPlainText("这段不要")
ov._commit_text_editor(False)
check("取消不落库", len(ov._anns) == n_txt)
# 空内容确认 = 不落库
press(ov, 200, 300)
ov._commit_text_editor(True)
check("空文字不落库", len(ov._anns) == n_txt)
ov._set_tool("")
# 清除所有标注 + 烘焙尺寸
n_before = len(ov._anns)
ov._clear_anns()
check("清除所有标注", not ov._anns and ov._num_next == 1, n_before)
ov._set_tool("num")
press(ov, 120, 120)
ov._set_tool("")
baked = ov._bake()
check("烘焙出图", baked is not None and baked.size == (400, 300))

print("== [6] 选框控制点 / 移动 / 标注不漂 ==")
ov3 = SnapOverlay()
ov3._img = base_img(640, 400)
ov3.resize(640, 400)
ov3._sel_img = [100.0, 100.0, 300.0, 260.0]
ov3._enter_annot()
check("8 个缩放控制点", len(ov3._handle_pts()) == 8)
check("命中右下角控制点", ov3._handle_at(QPointF(300, 260)) == "se")
check("命中左边中点", ov3._handle_at(QPointF(100, 180)) == "w")
check("选框外不误判", ov3._handle_at(QPointF(500, 380)) is None)
press(ov3, 300, 260)
move(ov3, 380, 320)
release(ov3, 380, 320)
check("拖角放大选框", abs(ov3._sel_img[2] - 380) < 3
      and abs(ov3._sel_img[3] - 320) < 3, str(ov3._sel_img))
# 选中"无工具"状态下拖内部 = 移动选框，标注保持原位（image 坐标）
ov3._set_tool("num")
press(ov3, 200, 200)
ov3._set_tool("")
num_at = list(ov3._anns[0]["at"])
press(ov3, 250, 200)
move(ov3, 280, 200)
release(ov3, 280, 200)
check("拖选框内部=移动", abs(ov3._sel_img[0] - 130) < 4, str(ov3._sel_img))
check("标注坐标不随选框漂移", ov3._anns[0]["at"] == num_at,
      str(ov3._anns[0]["at"]))
check("选框尺寸有上限保护", ov3._sel_img[2] <= 640 and ov3._sel_img[3] <= 400)
# 贴图窗口
pin = PinnedSnap(base_img(200, 120))
check("贴图窗口创建", pin.isVisible() and pin._zoom == 1.0)
pin._set_zoom(2.0)
check("贴图缩放", abs(pin._zoom - 2.0) < 0.01)
pin.close()

print("== [7] 异形选区保存 ==")
ov2 = SnapOverlay()
ov2._img = base_img(640, 400)
ov2._sel_img = [[100.0, 100.0], [400.0, 100.0], [100.0, 300.0], [100.0, 100.0]]
ov2._lasso_sel = True
ov2._enter_annot()
lrec = {}
ov2.finished_ok.connect(lambda r: lrec.update(r or {}))
ov2._do_save()
lp = snaplib.path_of(lrec) if lrec else ""
ok = bool(lp)
if ok:
    li = Image.open(lp)
    ok = li.mode == "RGBA" and li.getpixel((290, 190))[3] == 0
check("异形保存=透明 PNG", ok)
if lrec:
    snaplib.remove(lrec["id"])

print("== [7b] 保存 / AI 先落库 ==")
got = {}
ov4 = SnapOverlay()
ov4._img = base_img(640, 400)
ov4.resize(640, 400)
ov4._sel_img = [50, 40, 450, 340]
ov4._enter_annot()
ov4._set_tool("rect")
press(ov4, 80, 80)
move(ov4, 200, 140)
release(ov4, 200, 140)
ov4._set_tool("")
ov4.finished_ok.connect(lambda r: got.update(r or {}))
baked2 = ov4._bake()
check("烘焙尺寸=选区", baked2 is not None and baked2.size == (400, 300))
px = baked2.getpixel((60, 40))
check("烘焙后矩形描边落在裁切图本地坐标", px[0] > 150 and px[1] < 130, str(px))
ov4._do_save()
check("保存发信号+入库", bool(got.get("id"))
      and snaplib.get(got["id"]) is not None)
rec2 = ov4._persist(ov4._bake())
check("AI 场景复用同一记录", rec2.get("id") == got.get("id"))
ov4.ai_done("ocr", got.get("id"), "AI 识别结果文本")
check("AI 结果随抓拍入库",
      snaplib.get(got["id"])["ai"].get("ocr") == "AI 识别结果文本")
check("记录里带标注元数据", len(snaplib.get(got["id"]).get("anns") or []) >= 1)
snaplib.remove(got["id"])

print("== [7c] 清晰度：超采样抗锯齿 + 1:1 显示 ==")
# v2.12：倍数按单条标注的 ROI 面积算，不再按整屏分辨率降级
check("局部小 ROI 用 4 倍超采样", snaplib._ssaa_factor((900, 560)) == 4.0)
check("中等 ROI 自动降到 3 倍", snaplib._ssaa_factor((1200, 800)) == 3.0)
check("大 ROI 仍保底 2 倍（旧版只有 1.5）",
      snaplib._ssaa_factor((4000, 3000)) == 2.0)
check("极端整屏 ROI 才降到 1 倍（内存兜底）",
      snaplib._ssaa_factor((9000, 6000)) == 1.0)
bench = Image.new("RGB", (400, 260), (250, 250, 250))
arrow = [{"type": "arrow", "a": [40, 200], "b": [360, 60],
          "color": "#e74c3c", "width": 4, "head": "solid"}]


def tones(im):
    c = im.convert("RGB").crop((100, 120, 300, 220))
    return len(c.getcolors(maxcolors=200000) or [])


ss = snaplib.apply_annotations(bench, arrow)
old_factor = snaplib._ssaa_factor
snaplib._ssaa_factor = lambda size: 1.0
flat = snaplib.apply_annotations(bench, arrow)
snaplib._ssaa_factor = old_factor
check("斜线边缘出现抗锯齿过渡色", tones(ss) > 8, "%d 种色" % tones(ss))
check("比 1 倍明显更平滑", tones(ss) > tones(flat) * 3,
      "%d vs %d" % (tones(ss), tones(flat)))
check("不标注的区域一像素不动（底图无损）",
      ss.convert("RGB").getpixel((5, 5)) == (250, 250, 250))
ov_src = open(os.path.join(ROOT, "app", "ui", "snap_overlay.py"),
              encoding="utf-8").read()
check("冻结帧按屏 DPR 设 1:1（不再双重缩放）",
      "setDevicePixelRatio" in ov_src and "devicePixelRatio()" in ov_src)
check("paintEvent 零缩放贴图", "drawPixmap(QPointF(0, 0), self._pm)" in ov_src)
check("放大镜从原图 LANCZOS 取景", "_PILImage.LANCZOS" in ov_src)
check("文字标注不用外部对话框（会被置顶覆盖层挡住）",
      "QInputDialog" not in ov_src and "_open_text_editor" in ov_src)
check("保存前会把输入中的文字落地", "self._commit_text_editor(True)" in ov_src)
r_src = open(os.path.join(ROOT, "app", "core", "render.py"),
             encoding="utf-8").read()
check("抓拍进教程的画布不缩小原图", "def canvas_for_image" in r_src)
check("抓拍步骤用 canvas_for_image", "render.canvas_for_image" in open(
    os.path.join(ROOT, "app", "ui", "editor.py"), encoding="utf-8").read())

print("== [8] 主窗口集成 ==")
from app.ui.main_window import (MainWindow, NAV_ITEMS,  # noqa: E402
                                NAV_SNAPS)

check("导航含抓拍库（v2.14 起共 6 页，剪辑追加在最后）",
      len(NAV_ITEMS) == 6 and NAV_ITEMS[NAV_SNAPS][0] == "抓拍库"
      and NAV_ITEMS[-1][0] == "剪辑")
win = MainWindow()
check("抓拍库页存在", hasattr(win, "snap_page"))
check("托盘存在", getattr(win, "tray", None) is not None)
check("全局热键监听已启动", getattr(win, "_snap_listener", None) is not None)
check("全局截图键默认 f1",
      (win.cfg.get("hotkeys") or {}).get("snap") == "f1")
win.engine.running = True
win._on_snap_hotkey()
check("录制中全局热键让位", win.snap_overlay is None)
win.engine.running = False
fake = base_img(320, 200)
check("录屏抓拍走主功能入口（start_recording_snap）",
      hasattr(win, "start_recording_snap"))
check("编辑器抓拍落步骤入口存在",
      hasattr(__import__("app.ui.editor", fromlist=["StepEditor"]).StepEditor,
              "_insert_snap_step"))
win._on_snap_done({"title": "录屏抓拍", "path": tmp_png, "w": 320, "h": 200})
check("录屏抓拍完成提示不崩", True)
win._on_snap_ai("ocr", "", tmp_png)
check("AI 未配置不崩", True)
src = open(os.path.join(ROOT, "app", "ui", "main_window.py"),
           encoding="utf-8").read()
check("设置页有全局截图行", "全局截图（任意时候，不录也能按）" in src)
check("托盘菜单有截图", 'm_snap = menu.addMenu("截图")' in src)
check("关闭=缩托盘", "min_to_tray" in src and "showMessage" in src)
check("独立录屏带抓拍键", "snap_key=str((cfg.get" in src
      and "btn_snap.setVisible(True)" in src)

win._snap_listener.stop()
win.tray.hide()
win.close()

print()
if FAILS:
    print("FAIL: %d 项 -> %s" % (len(FAILS), FAILS))
    sys.exit(1)
print("ALL PASS (%s)" % storage.data_root())
