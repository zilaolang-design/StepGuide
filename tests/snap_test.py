# -*- coding: utf-8 -*-
"""录屏抓拍（主功能高级截图）+ 关教程不关主界面。

1. ClipBar「抓拍」按钮：默认隐藏、点了发 snap_requested
2. ClipRecorder.request_snapshot：录制中真的会发 snap_ui_requested（UI 层弹主功能截图）
3. 编辑器 _insert_snap_step / _on_snap_saved：抓拍成品 → 插入新步骤（无点击标识）
4. 关教程编辑器：主窗口必须还在（不被一起带走）
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_snap_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import recorder, storage  # noqa: E402
from app.ui.editor import StepEditor  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402
from app.ui.overlay import ClipBar  # noqa: E402
from app.ui.theme import QSS  # noqa: E402

FAILS = []
APP = QApplication.instance() or QApplication([])
APP.setStyleSheet(QSS)


def check(label, ok, extra=""):
    print("  %-50s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def make_guide(name="抓拍验证"):
    g = storage.Guide(name=name, category="__test__")
    g.save()
    img = Image.new("RGB", (1600, 900), (244, 246, 248))
    ImageDraw.Draw(img).text((60, 120), "step 1", fill=(90, 100, 110))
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


# ------------------------------------------------------------- 1. 悬浮条
def test_clipbar():
    print("== 1. ClipBar：抓拍按钮 ==")
    bar = ClipBar()
    check("有抓拍按钮", hasattr(bar, "btn_snap"))
    check("默认隐藏（独立录屏不显示）", not bar.btn_snap.isVisible())
    hit = []
    bar.snap_requested.connect(lambda: hit.append(1))
    bar.btn_snap.click()
    check("点了按钮发 snap_requested", hit == [1])


# ------------------------------------ 2. 录制线程发抓拍 UI 请求
def test_recorder_snapshot():
    print("== 2. ClipRecorder：录制中抓拍请求 ==")
    g = make_guide("信号验证")
    r = recorder.ClipRecorder()
    got = []
    r.snap_ui_requested.connect(lambda: got.append(1))
    check("不再有旧的直拍 snapshot 信号", not hasattr(r, "snapshot"))
    r.start(g, 4, 6, "gif", audio=False, cursor=False, track_pages=False)
    time.sleep(0.6)
    APP.processEvents()
    r.request_snapshot()
    time.sleep(0.4)
    r.request_snapshot()
    t0 = time.time()
    while r.running and time.time() - t0 < 30:
        APP.processEvents()
        time.sleep(0.05)
    check("录制跑完了", not r.running)
    check("抓拍 UI 请求发出来了（2 次请求至少 1 次）", len(got) >= 1,
          "收到 %d 次" % len(got))
    check("每次请求各发一次", len(got) <= 2, "收到 %d 次" % len(got))


# ------------------------------------------------------ 3. 编辑器里落步骤
def test_editor_snapshot():
    print("== 3. 编辑器：抓拍成品生成新步骤 ==")
    g0 = make_guide("落页验证")
    ed = StepEditor(g0.guid)
    g = ed.guide
    ed.current = 0
    ed._clip_live = []
    ed._clip_insert_row = 1
    n0 = len(g.steps)
    img = Image.new("RGB", (1600, 900), (30, 40, 52))
    ed._insert_snap_step(img)
    check("多了一页", len(g.steps) == n0 + 1, "%d → %d" % (n0, len(g.steps)))
    st = g.steps[1]
    check("插在指定位置", g.steps.index(st) == 1)
    check("无点击标识", st.clicks == [] and st.click is None,
          "%r %r" % (st.clicks, st.click))
    check("标题是抓拍", "抓拍" in st.title, st.title)
    check("页面图落盘了", os.path.isfile(os.path.join(g.steps_dir, st.image)))
    check("原始图也落盘了", bool(st.raw)
          and os.path.isfile(os.path.join(g.steps_dir, st.raw)))
    check("画布按截图宽 16:9", (st.canvas["w"], st.canvas["h"]) == (1600, 900),
          str((st.canvas["w"], st.canvas["h"])))
    check("插入位置推进", ed._clip_insert_row == 2)
    check("记进了本次录屏的新页清单", ed._clip_live == [1])

    # 主功能抓拍成品（裁切+标注已烘焙的 PNG）→ _on_snap_saved 也落步骤
    n1 = len(g.steps)
    sp = os.path.join(TMP, "snap_saved.png")
    Image.new("RGB", (900, 500), (12, 60, 90)).save(sp, "PNG")
    ed._on_snap_saved({"path": sp, "title": "x", "w": 900, "h": 500})
    check("_on_snap_saved 也插了一页", len(g.steps) == n1 + 1)
    check("坏路径不崩", (ed._on_snap_saved({"path": ""}), True)[1])
    ed._on_snap_saved(None)
    check("None 记录不崩", True)

    # 没有主窗口时 _on_snap_ui 退回直拍请求（没在录屏 → 安全空操作）
    ed.recorder.running = False
    ed._on_snap_ui()
    check("没在录屏时抓拍请求安全", True)
    ed._on_snap_ui_closed()
    check("关层恢复不崩", True)
    ed.close()


# --------------------------------------------- 4. 关教程不关主界面
def test_close_keeps_main():
    print("== 4. 关教程编辑器：主窗口必须留下 ==")
    g = make_guide("关窗验证")
    win = MainWindow()
    win.show()
    APP.processEvents()
    ed = StepEditor(g.guid, host=win)
    ed.show()
    APP.processEvents()
    check("打开教程后两窗都在", win.isVisible() and ed.isVisible())
    ed.close()
    APP.processEvents()
    check("教程页关了", not ed.isVisible())
    check("主窗口还开着", win.isVisible())
    try:
        win.close()
    except Exception:
        pass


def main():
    print("StepGuide 录屏抓拍 + 关窗行为验证")
    test_clipbar()
    test_recorder_snapshot()
    test_editor_snapshot()
    test_close_keeps_main()
    print()
    if FAILS:
        print("FAIL (%d):" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
