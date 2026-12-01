# -*- coding: utf-8 -*-
"""软件内播放器 测试（v2.4）

要点：
1. 「播放录屏」不再交给系统第三方播放器（曾经的 QDesktopServices.openUrl）；
2. 全屏切换 / Esc 退出全屏 / 空格播放暂停；
3. 录屏页有全屏播放入口，并且从当前位置接着放；
4. GIF 走 QMovie，不硬塞给多媒体后端。
"""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = tempfile.mkdtemp(prefix="sg_player_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image                                            # noqa: E402
from PySide6.QtCore import Qt                                    # noqa: E402
from PySide6.QtGui import QKeyEvent                              # noqa: E402
from PySide6.QtWidgets import QApplication                       # noqa: E402

from app.core import storage                                     # noqa: E402
from app.ui import video_player                                  # noqa: E402
from app.ui.theme import QSS                                     # noqa: E402

OK = 0
FAIL = 0


def ok(cond, name, extra=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("  OK   %s" % name)
    else:
        FAIL += 1
        print("  FAIL %s%s" % (name, ("  ← " + str(extra)) if extra != "" else ""))


def pump(app, ms=60):
    end = time.time() + ms / 1000.0
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


def key(w, code):
    w.keyPressEvent(QKeyEvent(QKeyEvent.KeyPress, code, Qt.NoModifier))


def make_video(path):
    """占位 mp4（不用真能解码，只验证路径判断与窗口行为）。"""
    with open(path, "wb") as f:
        f.write(b"\x00" * 2048)


def main():
    app = QApplication([])
    app.setStyleSheet(QSS)
    print("=" * 66)
    print("软件内播放器 测试")
    print("=" * 66)

    # ---------- 1. 时间格式 ----------
    print("\n[1] 时间格式")
    ok(video_player.fmt_ms(0) == "0:00", "0ms → 0:00", video_player.fmt_ms(0))
    ok(video_player.fmt_ms(65400) == "1:05", "65.4s → 1:05", video_player.fmt_ms(65400))
    ok(video_player.fmt_ms(3_725_000) == "1:02:05", "含小时",
       video_player.fmt_ms(3_725_000))
    ok(video_player.fmt_ms(None) == "0:00" and video_player.fmt_ms(-9) == "0:00",
       "空值/负数兜底")

    # ---------- 2. 播放器窗口 ----------
    print("\n[2] 播放器窗口")
    clip = os.path.join(TMP, "clip_demo.mp4")
    make_video(clip)
    d = video_player.VideoPlayerDialog(None, clip, "第 2 步 录屏", autoplay=False)
    d.show()
    pump(app)
    ok(d.windowTitle().startswith("第 2 步"), "标题带步骤名", d.windowTitle())
    ok(d.player is not None and d._movie is None, "mp4 走 QMediaPlayer")
    ok(d.btn_fs.isVisible() and d.btn_play.isVisible(), "控制条上有播放/全屏按钮")
    ok(not d.isFullScreen(), "默认不是全屏")

    d.toggle_fullscreen()
    pump(app)
    ok(d.isFullScreen(), "点全屏按钮进入全屏")
    d.toggle_fullscreen()
    pump(app)
    ok(not d.isFullScreen(), "再点一次回到窗口")

    d.toggle_fullscreen()
    pump(app)
    key(d, Qt.Key_Escape)                 # 全屏时 Esc 只退出全屏
    pump(app)
    ok(not d.isFullScreen(), "全屏时 Esc 退出全屏（不关窗）")

    key(d, Qt.Key_F11)
    pump(app)
    ok(d.isFullScreen(), "F11 也能全屏")
    key(d, Qt.Key_F11)
    pump(app)
    ok(not d.isFullScreen(), "F11 再按退出全屏")

    # 空格 = 播放/暂停（假文件播不了，只验证不抛异常、按钮状态可切换）
    key(d, Qt.Key_Space)
    pump(app, 120)
    key(d, Qt.Key_Space)
    pump(app, 80)
    ok(True, "空格播放暂停不抛异常")

    key(d, Qt.Key_Escape)                 # 窗口态 Esc = 关闭
    pump(app, 200)
    try:
        closed = not d.isVisible()
    except RuntimeError:
        closed = True                     # WA_DeleteOnClose 已经把窗口回收了
    ok(closed, "窗口态 Esc 关闭播放器")

    # ---------- 3. 缺文件不炸 ----------
    print("\n[3] 异常路径")
    try:
        d2 = video_player.VideoPlayerDialog(None, "", "空", autoplay=False)
        d2.show()
        pump(app)
        d2.close()
        pump(app)
        ok(True, "空路径也能建窗口（不崩）")
    except Exception as e:                # noqa: BLE001
        ok(False, "空路径也能建窗口（不崩）", e)

    # ---------- 4. GIF 走 QMovie ----------
    print("\n[4] GIF")
    gif = os.path.join(TMP, "clip_demo.gif")
    frames = [Image.new("RGB", (64, 40), c) for c in ((255, 0, 0), (0, 128, 0))]
    frames[0].save(gif, save_all=True, append_images=frames[1:], duration=120, loop=0)
    dg = video_player.VideoPlayerDialog(None, gif, "gif", autoplay=False)
    dg.show()
    pump(app)
    ok(dg._movie is not None and dg.player is None, "gif 用 QMovie 而不是 QMediaPlayer")
    ok(not dg.slider_vol.isVisible(), "gif 隐藏音量（没有音轨）")
    dg.close()
    pump(app)

    # ---------- 5. 编辑器「播放录屏」不再跳第三方 ----------
    print("\n[5] 编辑器播放录屏")
    from app.ui.editor import StepEditor

    g = storage.Guide(name="播放测试", category="__test__")
    g.save()
    img = Image.new("RGB", (800, 500), (240, 244, 242))
    name = g.unique_step_file()
    raw = g.raw_name_of(name)
    img.save(os.path.join(g.steps_dir, raw), "PNG")
    img.save(os.path.join(g.steps_dir, name), "PNG")
    vname = "clip_live.mp4"
    os.makedirs(g.clips_dir, exist_ok=True)
    make_video(os.path.join(g.clips_dir, vname))
    g.steps.append(storage.Step(idx=1, image=name, raw=raw, title="设置压射参数",
                                canvas={"w": 1920, "h": 1080, "bg": "#fff"},
                                shot_box=[0, 0, 1920, 1080], video=vname))
    g.save()

    ed = StepEditor(g.guid)
    ed.resize(1200, 800)
    ed.show()
    pump(app)

    opened = []
    orig_play = video_player.play_file
    video_player.play_file = lambda parent, p, t="", **kw: (
        opened.append((p, t, kw)) or video_player.VideoPlayerDialog(parent, p, t))
    try:
        ed._play_clip()
        pump(app, 150)
    finally:
        video_player.play_file = orig_play
    ok(len(opened) == 1 and opened[0][0].endswith("clip_live.mp4"),
       "播放交给软件内播放器（不是系统播放器）", opened)
    ok("第 1 步" in opened[0][1] if opened else False,
       "播放器标题带第几步", opened[0][1] if opened else "")
    # 源码层面防回归：_play_clip 里不许再出现 openUrl（交系统播放器）
    import inspect
    src = inspect.getsource(type(ed)._play_clip)
    ok("openUrl" not in src, "「播放录屏」里没有 openUrl 调用", src[:120])

    # 没录屏时给提示、不弹播放器
    ed.guide.steps[0].video = ""
    ed.guide.save()
    ed.reload(0)
    pump(app, 100)
    warned = []
    from PySide6.QtWidgets import QMessageBox
    orig_info = QMessageBox.information
    QMessageBox.information = lambda *a, **k: warned.append(a[2] if len(a) > 2 else "")
    try:
        ed._play_clip()
    finally:
        QMessageBox.information = orig_info
    ok(warned and "没有录屏" in warned[0], "没有录屏时只提示，不打开播放器", warned)

    # 关掉可能残留的播放器窗口
    for w in app.topLevelWidgets():
        if isinstance(w, video_player.VideoPlayerDialog):
            w.close()
    pump(app, 120)
    ed.close()
    pump(app)

    # ---------- 6. 录屏库：全屏播放入口 ----------
    print("\n[6] 录屏素材库全屏播放")
    from app.core import cliplib
    rec = cliplib.add_file(os.path.join(g.clips_dir, vname), title="演示片段",
                           move=False, make_poster=False)
    ok(bool(rec.get("id")), "素材入库成功", rec.get("id"))
    import app.ui.clips_page as cp
    page = cp.ClipsPage()
    page.resize(1100, 700)
    page.show()
    pump(app, 200)
    ok(hasattr(page, "btn_fs") and page.btn_fs.isVisible(),
       "播放器旁边有全屏按钮")
    page._rec = {"path": rec["path"], "title": "演示片段"}
    fs_calls = []
    orig_pf = cp.video_player.play_file
    cp.video_player.play_file = lambda parent, p, t="", **kw: (
        fs_calls.append((p, kw)) or video_player.VideoPlayerDialog(parent, p, t))
    try:
        page._play_fullscreen()
        pump(app, 120)
    finally:
        cp.video_player.play_file = orig_pf
    ok(len(fs_calls) == 1 and fs_calls[0][1].get("fullscreen") is True,
       "全屏按钮 → 以全屏方式打开播放器", fs_calls)
    ok("start_ms" in (fs_calls[0][1] if fs_calls else {}),
       "全屏从当前位置接着放（带 start_ms）")
    for w in app.topLevelWidgets():
        if isinstance(w, video_player.VideoPlayerDialog):
            w.close()
    pump(app, 120)
    page.close()

    print("\n" + "=" * 66)
    if FAIL == 0:
        print("ALL OK  (%d checks)" % OK)
        return 0
    print("FAILED  %d / %d" % (FAIL, OK + FAIL))
    return 1


if __name__ == "__main__":
    sys.exit(main())
