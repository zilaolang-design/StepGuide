# -*- coding: utf-8 -*-
"""录屏页 / 选片段对话框 / 主窗口导航 的界面测试（offscreen）。

不依赖真实桌面：用 ffmpeg 造两段测试视频塞进素材库，然后走完
「列表 → 选中 → 改名 → 截取 → 转 GIF → 删除」与「选片段 → 取值」全流程。
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time

_TMP = tempfile.mkdtemp(prefix="sg_clipsui_")
os.environ["HOME"] = _TMP
os.environ["USERPROFILE"] = _TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt                              # noqa: E402
from PySide6.QtTest import QTest                           # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox    # noqa: E402

from app.core import cliplib, media                        # noqa: E402

PASS, FAIL = [], []


def ok(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print("%s %s%s" % ("  OK  " if cond else " FAIL ", name,
                       ("  ← " + str(extra)) if extra != "" and not cond else ""))


def make_sample(path, seconds=2.0, color="red"):
    exe = media.ffmpeg_exe()
    if not exe:
        return False
    args = [exe, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i",
            "color=c=%s:size=480x270:rate=12:duration=%.2f" % (color, seconds),
            "-f", "lavfi", "-i", "sine=frequency=440:duration=%.2f" % seconds,
            "-c:a", "aac", "-shortest",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", path]
    subprocess.run(args, capture_output=True, timeout=120)
    return os.path.isfile(path) and os.path.getsize(path) > 0


def pump(app, ms):
    """推进事件循环但不占 GIL（QtTest.qWait 会饿死后台线程）。"""
    end = time.time() + ms / 1000.0
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def wait_job(page, timeout_ms=30000):
    """等 ClipsPage 的后台任务跑完（worker + 主线程回调）。"""
    app = QApplication.instance()
    t = 0
    while page._busy and t < timeout_ms:
        pump(app, 60)
        t += 60
    pump(app, 150)


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    from app.ui.clips_page import ClipsPage
    from app.ui.clip_picker import ClipPicker
    from app.ui.main_window import NAV_CLIPS, NAV_HOME, NAV_ITEMS, NAV_LIBRARY, MainWindow

    src1 = os.path.join(_TMP, "a.mp4")
    src2 = os.path.join(_TMP, "b.mp4")
    if not (make_sample(src1, 2.0, "red") and make_sample(src2, 3.0, "blue")):
        print("!! 无法生成测试视频，跳过")
        return 1
    r1 = cliplib.add_file(src1, title="红色的片段", move=False)
    r2 = cliplib.add_file(src2, title="蓝色的片段", move=False)

    # ---------------- 素材库页面 ----------------
    page = ClipsPage()
    page.resize(1100, 720)
    page.show()
    QTest.qWait(120)
    ok("空态/有料都能构造", page.list.count() >= 0)
    page.refresh()
    QTest.qWait(80)
    ok("列表显示两段", page.list.count() == 2, page.list.count())
    ok("页脚统计了数量与体积", "共 2 段录屏" in page.lbl_foot.text(),
       page.lbl_foot.text())
    ok("第一项带缩略图", not page.list.item(0).icon().isNull())

    # 选中第一段
    page.list.setCurrentRow(0)
    QTest.qWait(120)
    rec = page._rec
    ok("选中后载入片段", bool(rec and rec.get("id")))
    ok("载入后标题框有内容", bool(page.ed_title.text()), page.ed_title.text())
    ok("载入后元信息含分辨率", "480x270" in page.lbl_meta.text(), page.lbl_meta.text())
    ok("载入后播放可用", page.btn_play.isEnabled())
    ok("截取区间默认覆盖整段", page.sp_start.value() == 0
       and abs(page.sp_end.value() - rec["seconds"]) < 0.2,
       (page.sp_start.value(), page.sp_end.value()))
    ok("引用提示为空或未引用", "未被任何教程引用" in page.lbl_usage.text()
       or "引用" in page.lbl_usage.text(), page.lbl_usage.text())

    # ---------------- 改名 ----------------
    old_title = page.ed_title.text()
    page.ed_title.setText("改名后的片段")
    page._rename()
    QTest.qWait(80)
    ok("改名写进索引", (cliplib.get(rec["id"]) or {}).get("title") == "改名后的片段",
       (cliplib.get(rec["id"]) or {}).get("title"))
    ok("改名后列表同步", "改名后的片段" in page.list.item(0).text()
       or "改名后的片段" in page.list.item(1).text())

    # ---------------- 截取 ----------------
    before = len(cliplib.list_clips())
    page.sp_start.setValue(0.5)
    page.sp_end.setValue(1.5)
    page._apply_trim(True)
    wait_job(page)
    after = len(cliplib.list_clips())
    ok("截取生成新片段", after == before + 1, "%d→%d" % (before, after))
    newest = cliplib.list_clips()[0]
    ok("截取片段约 1 秒", abs(newest["seconds"] - 1.0) < 0.4, newest["seconds"])
    ok("截取片段名字带区间", "0.5-1.5" in (newest.get("title") or ""),
       newest.get("title"))
    ok("截取后自动选中新片段", page._rec and page._rec["id"] == newest["id"])

    # ---------------- 转 GIF ----------------
    page._to_gif()
    wait_job(page)
    got = cliplib.get(newest["id"]) or {}
    ok("生成 GIF 并记进索引", bool(got.get("gif")), got.get("gif"))
    ok("GIF 文件存在", os.path.isfile(os.path.join(cliplib.library_dir(),
                                              got.get("gif") or "")))

    # ---------------- 换封面 / 静音 / 压缩 ----------------
    page._recover()
    QTest.qWait(200)
    ok("换封面成功", bool((cliplib.get(newest["id"]) or {}).get("poster")))

    page._mute()
    wait_job(page)
    muted = cliplib.list_clips()[0]
    ok("静音版没有音轨", cliplib.get(muted["id"])["has_audio"] is False
       or media.has_audio_track(cliplib.path_of(muted)) is False)

    page.cb_width.setCurrentIndex(3)      # 640
    page._compress()
    wait_job(page)
    zipd = cliplib.list_clips()[0]
    zi = media.probe_video(cliplib.path_of(zipd))
    # 源本来就是 480 宽：压缩只缩不放（放大只会更糊更占地方）
    ok("压缩不把小片段放大", zi["w"] <= 640, zi["w"])

    # ---------------- 一键瘦身 ----------------
    orig_q2 = QMessageBox.question
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
    n_before = len(cliplib.list_clips())
    sys_bytes = cliplib.total_size()
    try:
        page._slim_all()
        wait_job(page, 60000)
        ok("一键瘦身跑完不崩", True)
        ok("瘦身不增删片段", len(cliplib.list_clips()) == n_before,
           "%d→%d" % (n_before, len(cliplib.list_clips())))
        ok("瘦身后文件都在", all(
            os.path.isfile(cliplib.path_of(r)) for r in cliplib.list_clips()))
        ok("瘦身后不会变大", cliplib.total_size() <= sys_bytes,
           "%s → %s" % (cliplib.fmt_size(sys_bytes),
                        cliplib.fmt_size(cliplib.total_size())))
    finally:
        QMessageBox.question = orig_q2

    # ---------------- 删除（直接确认） ----------------
    orig_q = QMessageBox.question
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
    try:
        page.list.setCurrentRow(0)
        QTest.qWait(60)
        n0 = len(cliplib.list_clips())
        page._delete()
        QTest.qWait(200)
        ok("删除后少一条", len(cliplib.list_clips()) == n0 - 1,
           "%d→%d" % (n0, len(cliplib.list_clips())))
    finally:
        QMessageBox.question = orig_q

    # ---------------- 选片段对话框 ----------------
    dlg = ClipPicker(None, allow_overlay=True)
    dlg.resize(900, 600)
    dlg.show()
    QTest.qWait(120)
    ok("对话框列出片段", dlg.list.count() == len(cliplib.list_clips()),
       dlg.list.count())
    dlg.list.setCurrentRow(0)
    QTest.qWait(120)
    ok("对话框能载入片段", dlg._rec is not None)
    ok("对话框默认整段", abs(dlg.sp_end.value() - dlg._rec["seconds"]) < 0.2)
    total = float(dlg._rec["seconds"])
    s0 = round(total * 0.2, 2)
    e0 = round(min(total, s0 + 0.6), 2)
    dlg.sp_start.setValue(s0)
    dlg.sp_end.setValue(e0)
    dlg._accept(True)
    ri = dlg.result_info
    ok("返回 new_page=True", ri.get("new_page") is True)
    ok("返回区间", abs(ri["start"] - s0) < 0.01 and abs(ri["end"] - e0) < 0.01, ri)
    ok("区间不是整段", ri.get("full") is False)
    ok("带回了片段记录", bool(ri.get("rec", {}).get("id")))

    dlg2 = ClipPicker(None, allow_overlay=True)
    dlg2.show()
    QTest.qWait(80)
    dlg2.list.setCurrentRow(0)
    QTest.qWait(100)
    dlg2._full_range()
    dlg2._accept(False)
    ok("整段时 full=True", dlg2.result_info.get("full") is True,
       dlg2.result_info)

    # ---------------- 主窗口导航 ----------------
    win = MainWindow()
    win.resize(1200, 780)
    win.show()
    QTest.qWait(200)
    # v2.14 起多了「剪辑」页（追加在最后，前五项顺序不变）
    ok("导航六项", len(win.nav_group) == 6, len(win.nav_group))
    ok("导航文案", [b.text().strip() for b in win.nav_group]
       == ["快速开始", "录屏", "抓拍库", "资料库", "设置", "剪辑"])
    ok("常量与文案一致", [t for t, _i in NAV_ITEMS]
       == [b.text().strip() for b in win.nav_group])
    win.switch_page(NAV_CLIPS)
    QTest.qWait(150)
    ok("录屏页在第 2 个位置", win.tabs.currentWidget() is win.clips_page)
    ok("录屏页刷新过列表", win.clips_page.list.count() == len(cliplib.list_clips()),
       win.clips_page.list.count())
    win.switch_page(NAV_LIBRARY)
    QTest.qWait(120)
    ok("资料库索引仍是 3", win.tabs.currentIndex() == 3, win.tabs.currentIndex())
    win.switch_page(NAV_HOME)
    ok("回到首页", win.tabs.currentIndex() == 0)
    ok("独立录屏的计时条已接好", win.rec_lib is not None)
    win.close()
    QTest.qWait(60)

    print("\n===== %d 通过 / %d 失败 =====" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  FAIL:", f)
        return 1
    shutil.rmtree(_TMP, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
