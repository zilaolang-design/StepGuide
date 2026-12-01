# -*- coding: utf-8 -*-
"""剪辑页 UI 回归（P3）：时间线几何、交互信号、页面接线。

offscreen 下能验的都验，不依赖肉眼：
  1. 时间 ↔ 像素换算必须可逆（否则拖出来的剪刀和看到的不是同一段）；
  2. 拖选区 / 双击 真的会发出加刀信号，右键会发撤刀；
  3. 打开片段后时长、按钮状态、提案表、汇总文字都对；
  4. 应用/撤销自动剪辑后 `Edits` 与时间线同步；
  5. 没有媒体源时构造/绘制不崩（用户刚进页面就是这个状态）。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_editpage_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import subprocess  # noqa: E402

from PySide6.QtCore import QPoint, Qt, QPointF  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QMenu  # noqa: E402

# offscreen + 沙箱下 QMenu.exec 会开原生 Win32 弹窗循环，进程会被连坐硬杀
# （实测：断言都打印完了、进程在两个测试段之间被外部 SIGTERM）。打桩让 exec
# 直接返回——菜单照样构建，动态项的覆盖不减，只是不走原生事件循环。
QMenu.exec = lambda self, *a, **k: None

from app.core import cliptrack, edits as E, media  # noqa: E402
from app.ui.edit_page import (EditPage, TimelineWidget,  # noqa: E402
                              _kind_label)

app = QApplication.instance() or QApplication([])

FAILS = []


def check(label, ok, extra=""):
    print("  %-56s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def near(a, b, tol=0.02):
    return abs(a - b) <= tol


def mouse(widget, kind, x, y, button=Qt.LeftButton):
    """给控件直接投递鼠标事件（比 QTest 的坐标换算更可控）。"""
    ev = QMouseEvent(kind, QPointF(x, y), QPointF(x, y), button,
                     button, Qt.NoModifier)
    if kind == QMouseEvent.MouseButtonPress:
        widget.mousePressEvent(ev)
    elif kind == QMouseEvent.MouseMove:
        widget.mouseMoveEvent(ev)
    elif kind == QMouseEvent.MouseButtonRelease:
        widget.mouseReleaseEvent(ev)
    elif kind == QMouseEvent.MouseButtonDblClick:
        widget.mouseDoubleClickEvent(ev)


def test_geometry():
    print("== 1. 时间线几何：时间 ↔ 像素可逆 ==")
    w = TimelineWidget()
    w.resize(500, 96)
    ed = E.Edits(60.0)
    ed.add_cut(10.0, 20.0)
    w.set_edits(ed)
    check("0 秒在左留白处", near(w.x_of(0.0), 10.0), "%.1f" % w.x_of(0.0))
    check("60 秒在右留白处", near(w.x_of(60.0), 490.0), "%.1f" % w.x_of(60.0))
    bad = []
    for t in (0.0, 7.3, 15.0, 33.3, 59.9):
        back = w.t_of(w.x_of(t))
        if not near(back, t, 0.2):
            bad.append((t, back))
    check("5 个采样点往返误差 < 0.2 秒", not bad, str(bad[:2]))
    check("超出右边界会被夹住", near(w.t_of(9999), 60.0))
    check("左侧越界夹到 0", near(w.t_of(-50), 0.0))
    check("空文档时不除零", TimelineWidget().t_of(100) == 0.0)


def test_paint():
    print("== 2. 绘制不崩（含空文档）==")
    w = TimelineWidget()
    w.resize(400, 96)
    try:
        pm = w.grab()                     # 触发 paintEvent
        check("空文档能画", not pm.isNull())
    except Exception as ex:
        check("空文档能画", False, str(ex))
    ed = E.Edits(30.0)
    ed.add_cut(2.0, 5.0)
    ed.set_speed(8.0, 12.0, 2.0)
    ed.add_zoom(1.0, 3.0)
    w.set_edits(ed)
    w.set_position(6.0)
    try:
        pm = w.grab()
        check("有刀/变速/镜头也能画", not pm.isNull() and pm.width() >= 400,
              "%dx%d" % (pm.width(), pm.height()))
    except Exception as ex:
        check("有刀/变速/镜头也能画", False, str(ex))


def test_interactions():
    print("== 3. 交互信号 ==")
    w = TimelineWidget()
    w.resize(500, 96)
    w.set_edits(E.Edits(20.0))
    got = {"seek": [], "cut": [], "rm": []}
    w.seekRequested.connect(lambda t: got["seek"].append(t))
    w.cutRequested.connect(lambda a, b: got["cut"].append((a, b)))
    w.cutRemoveRequested.connect(lambda t: got["rm"].append(t))

    x = lambda t: int(w.x_of(t))          # noqa: E731
    mouse(w, QMouseEvent.MouseButtonPress, x(4.0), 40)
    mouse(w, QMouseEvent.MouseButtonRelease, x(4.0), 40)
    check("单击发出定位", len(got["seek"]) == 1 and near(got["seek"][0], 4.0, 0.2),
          str(got["seek"]))

    mouse(w, QMouseEvent.MouseButtonPress, x(6.0), 40)
    mouse(w, QMouseEvent.MouseMove, x(9.0), 40)
    mouse(w, QMouseEvent.MouseButtonRelease, x(9.0), 40)
    check("拖选区发出加刀", len(got["cut"]) == 1, str(got["cut"]))
    if got["cut"]:
        a, b = got["cut"][0]
        check("剪刀范围与拖动一致（6~9 秒）",
              near(a, 6.0, 0.3) and near(b, 9.0, 0.3), "%.2f-%.2f" % (a, b))

    mouse(w, QMouseEvent.MouseButtonDblClick, x(12.0), 40)
    check("双击空白处 = 剪 1 秒（±0.5）", len(got["cut"]) == 2, str(got["cut"]))
    if len(got["cut"]) == 2:
        a, b = got["cut"][1]
        check("双击成刀时长约 1 秒", near(b - a, 1.0, 0.15), "%.2f" % (b - a))

    w.set_edits(E.Edits(20.0))
    ed = w.ed
    ed.add_cut(2.0, 5.0)
    w.set_edits(ed)
    mouse(w, QMouseEvent.MouseButtonDblClick, x(3.0), 40)
    check("双击已有的刀 = 撤掉这一刀（不再加刀）",
          len(got["cut"]) == 2 and len(got["rm"]) == 1, str(got["rm"]))
    # 右键这条只验证"事件路由到撤刀信号"。真实弹 QMenu 会被沙箱异步硬杀
    # （offscreen 下原生弹窗资源一析构就炸，连断言都来不及跑完），所以把
    # _context_menu 打桩成直接发信号——菜单内容的动态项由 basic_edit_test
    # 的源码断言覆盖，真桌面弹菜单没有问题。
    w._context_menu = lambda pos, t: w.cutRemoveRequested.emit(t)
    mouse(w, QMouseEvent.MouseButtonPress, x(3.0), 40, Qt.RightButton)
    check("右键也发撤刀", len(got["rm"]) == 2, str(got["rm"]))
    w._context_menu = None


def make_clip(path):
    """3 秒纯色小视频（够验证接线，不需要长片）。"""
    subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
                    "-y", "-f", "lavfi", "-i",
                    "color=c=gray:s=160x120:d=3:r=15",
                    "-pix_fmt", "yuv420p", path], capture_output=True)
    return path


def test_page():
    print("== 4. 页面接线：打开 / 分析 / 应用 / 撤销 ==")
    page = EditPage()
    page.resize(900, 700)
    check("初始状态：按钮灰着",
          not page.b_auto.isEnabled() and not page.b_export.isEnabled())
    check("初始时间线是空的", page.ed.duration == 0.0)
    page.grab()
    check("空页面能画", True)

    clip = make_clip(os.path.join(TMP, "c.mp4"))
    ok = page.load_clip(clip)
    check("打开成功", ok)
    check("读出时长 3 秒", near(page.ed.duration, 3.0, 0.2),
          "%.2f" % page.ed.duration)
    check("按钮亮了", page.b_auto.isEnabled() and page.b_export.isEnabled())
    check("标题带上文件名", "c.mp4" in page.lb_title.text(), page.lb_title.text())

    # 没有侧车 → 分析结果为空，且不能崩
    props = page.analyze()
    check("没有事件时分析结果为空", props == [], str(props))
    check("提示里说明了原因", "没有事件" in page.lb_sum.text(), page.lb_sum.text())

    # 造一份带连点的侧车，再分析
    cliptrack.save(clip, clicks=[[0.5, 100, 100, "left"],
                                 [0.7, 101, 100, "left"],
                                 [0.9, 100, 101, "left"]],
                   pages=[[0.0, "记事本"]], duration=3.0)
    page.load_clip(clip)
    props = page.analyze()
    check("有侧车后能认出连点", any(p.kind == "rapid" for p in props),
          str([p.kind for p in props]))
    check("表格行数与提案数一致", page.table.rowCount() == len(props),
          "%d vs %d" % (page.table.rowCount(), len(props)))
    check("理由列不是空的",
          page.table.item(0, 3).text() != "", page.table.item(0, 3).text())

    page.apply_selected()
    check("应用后真的有刀", len(page.ed.cuts) >= 1, str(page.ed.cuts))
    check("成片时长变短", page.ed.output_duration() < page.ed.duration,
          "%.2f" % page.ed.output_duration())
    check("时间线同步了新剪辑", page.timeline.ed is page.ed)
    check("汇总文字有内容", "刀" in page.lb_sum.text(), page.lb_sum.text())

    n_before = len(page.ed.cuts)
    page.clear_auto()
    check("撤销自动剪辑清空 auto 刀", len(page.ed.cuts) < n_before,
          "%d → %d" % (n_before, len(page.ed.cuts)))

    page._add_cut(1.0, 1.8)
    check("手动加刀标记为 manual",
          any(c.origin == "manual" for c in page.ed.cuts), str(page.ed.cuts))
    page._remove_cut_at(1.4)
    check("按时间点撤刀", not any(c.start <= 1.4 <= c.end for c in page.ed.cuts))

    check("kind 中文标签齐了",
          all(_kind_label(k) != k for k in
              ("silence", "rapid", "noop", "repeat", "idle")))


def test_playback_skip():
    print("== 5. 预览跳过被剪段 ==")
    page = EditPage()
    page.load_clip(make_clip(os.path.join(TMP, "d.mp4")))
    page.ed.add_cut(1.0, 2.0)
    page.timeline.set_edits(page.ed)
    skipped = []
    page._skip_to = lambda t: skipped.append(t)     # 打桩，别真去 seek
    page._on_pos(1500)                              # 1.5 秒落在洞里
    app.processEvents()                             # 跳转是用 singleShot 排的
    check("播放头进洞会触发跳转", len(skipped) == 1 and near(skipped[0], 2.0, 0.05),
          str(skipped))
    page._on_pos(500)                               # 洞外
    check("洞外不跳", len(skipped) == 1, str(skipped))
    page._seeking = False


def test_entry_from_clips():
    print("== 6. 素材库「剪辑这一段」入口 ==")
    from app.ui.clips_page import ClipsPage
    cp = ClipsPage()
    got = []
    cp.edit_requested.connect(lambda p: got.append(p))
    cp._rec = {}                       # 没选中
    cp._request_edit()
    check("没选中时只提示、不发信号", got == [])

    clip = make_clip(os.path.join(TMP, "e.mp4"))
    cp._rec = {"path": clip, "id": "x"}
    cp._request_edit()
    check("选中后把路径发出去", got == [clip], str(got))
    check("素材库页确实有这个信号",
          hasattr(cp, "edit_requested"))


def test_zoom_axis():
    print("== 7. 镜头画在源轴上（前面挖洞也不漂移）==")
    w = TimelineWidget()
    w.resize(500, 96)
    ed = E.Edits(60.0)
    ed.add_cut(10.0, 20.0)            # 前面挖掉 10 秒
    ed.add_zoom(30.0, 40.0, scale=2.0)
    w.set_edits(ed)
    pm = w.grab()
    img = pm.toImage()
    dpr = pm.devicePixelRatio() or 1.0

    def px(t):
        x = int(w.x_of(t) * dpr)
        y = int((w.height() - 14) * dpr)
        return img.pixelColor(min(x, img.width() - 1),
                              min(y, img.height() - 1))

    mid = px(35.0)
    check("镜头条落在源 30~40 秒（紫色）",
          mid.red() > 100 and mid.blue() > 120 and mid.green() < 110,
          mid.name())
    out = px(25.0)
    check("镜头之外没有紫条（没被 source_of 提前 10 秒）",
          not (out.red() > 100 and out.blue() > 120), out.name())
    head = px(15.0)
    check("洞那段仍是红的（没有被镜头盖掉）",
          head.red() > 150 and head.blue() < 110, head.name())


def main():
    if not media.ffmpeg_exe():
        print("没有 ffmpeg，跳过页面测试")
        return 0
    for fn in (test_geometry, test_paint, test_interactions, test_page,
               test_playback_skip, test_entry_from_clips, test_zoom_axis):
        fn()
    print()
    if FAILS:
        print("EDIT PAGE TEST FAILED:", len(FAILS), FAILS)
        return 1
    print("EDIT PAGE TEST OK")
    return 0


if __name__ == "__main__":
    rc = main()
    # offscreen 下 Qt 页面（视频/菜单）退出清理会段错误（与 seg_test 同族的
    # 已知销毁坑）——断言到这里已经全部跑完，硬退出把退出码钉成真实结果。
    sys.stdout.flush()
    os._exit(rc)
