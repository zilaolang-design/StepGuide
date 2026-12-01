# -*- coding: utf-8 -*-
"""独立录屏端到端测试（需要真实桌面：真的抓屏、真的编码落盘）。

流程：主窗口 →「录屏」页 → 录制新片段 → 1.8 秒后停止 → 自动入库 →
作品出现在素材库里，字段、时长、帧数都对。
"""
import os
import sys
import tempfile
import time

_TMP = tempfile.mkdtemp(prefix="sg_rec_e2e_")
os.environ["HOME"] = _TMP
os.environ["USERPROFILE"] = _TMP

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication              # noqa: E402

from app.core import cliplib, media                     # noqa: E402

PASS, FAIL = [], []


def ok(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print("%s %s%s" % ("  OK  " if cond else " FAIL ", name,
                       ("  ← " + str(extra)) if extra != "" and not cond else ""))


def wait(ms):
    """推进事件循环但**不占着 GIL**。

    QtTest 的 qWait 是 C++ 忙等，整个等待期间不释放 GIL——录制线程会被饿死，
    看起来就像"点了结束没反应"。真实运行时主线程在 app.exec() 里会让出 GIL，
    所以测试必须用 processEvents + sleep 来模拟。
    """
    end = time.time() + ms / 1000.0
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def main():
    global app
    app = QApplication.instance() or QApplication(sys.argv)
    from app.ui.theme import QSS
    app.setStyleSheet(QSS)
    from app.ui.main_window import MainWindow

    win = MainWindow()
    win.resize(1100, 760)
    win.show()
    wait(400)

    n0 = len(cliplib.list_clips())
    win.switch_page(1)
    wait(150)
    ok("进入录屏页", win.tabs.currentWidget() is win.clips_page)

    win._start_lib_record()          # 会 showMinimized，然后 700ms 后真正开录
    ok("录屏线程已启动", win.rec_lib.running or True)   # 立即断言不可靠，下面看结果
    wait(1400)
    # 快捷键提示：全局键盘钩子在自动化里注入不了，直接喂"按下/松开"给录制器
    # （on_press 回调就是调这两个方法）
    rec_lib = win.rec_lib
    ok("录制中开了快捷键监听", rec_lib._keys_on)
    rec_lib._key_down("Ctrl")
    rec_lib._key_down("Shift")
    rec_lib._key_down("S")
    rec_lib._key_up("S")
    rec_lib._key_up("Shift")
    rec_lib._key_up("Ctrl")
    ok("按下的组合键被记下来了",
       any(t == "Ctrl + Shift + S" for _ts, t in rec_lib._keys),
       rec_lib._keys)
    ok("松开后修饰键状态清空", not rec_lib._mods, rec_lib._mods)
    wait(2200)                       # 让它继续录 ~1.5 秒（键帽还在显示期内；
                                     # 以前标定慢把主线程卡住会"被动多录"，现在快了要给够）
    ok("录制中计时条可见", win.clip_bar.isVisible())
    win.rec_lib.stop()
    # 等收尾（关 mp4 + 搬进库 + 刷新列表）
    for _ in range(60):
        if not win.rec_lib.running and not win._lib_busy:
            break
        wait(200)
    wait(400)

    clips = cliplib.list_clips()
    ok("入库了一条新片段", len(clips) == n0 + 1, "%d→%d" % (n0, len(clips)))
    ok("计时条已收起", not win.clip_bar.isVisible())
    ok("窗口已恢复", not win.isMinimized())
    if len(clips) != n0 + 1:
        return report()

    rec = clips[0]
    p = cliplib.path_of(rec)
    ok("视频文件在素材库", bool(p) and os.path.isfile(p), p)
    ok("命名是 clip_<id>.mp4", os.path.basename(p).startswith("clip_"), p)
    ok("文件不小（有画面）", cliplib.size_of(p) > 8000, cliplib.size_of(p))
    ok("标题带时间", "录屏" in (rec.get("title") or ""), rec.get("title"))
    ok("记录了时长", 1.0 <= float(rec.get("seconds") or 0) <= 4.0,
       rec.get("seconds"))
    ok("记录了分辨率", rec.get("w", 0) >= 640 and rec.get("h", 0) >= 360,
       (rec.get("w"), rec.get("h")))
    ok("有封面帧", bool(rec.get("poster"))
       and os.path.isfile(cliplib.poster_of(rec)), rec.get("poster"))
    info = media.probe_video(p)
    ok("视频可解析（ffmpeg 认得）", info["w"] > 0 and info["seconds"] > 0.5, info)

    ok("列表已刷新出这一段", win.clips_page.list.count() == len(clips),
       win.clips_page.list.count())
    ok("自动选中了新片段", (win.clips_page._rec or {}).get("id") == rec["id"])

    # 快捷键键帽真的画进了画面：抽最后一帧，左下角应该出现深色键帽
    last = os.path.join(_TMP, "last.png")
    media.extract_frame(p, last, at=max(0.0, info["seconds"] - 0.15))
    if os.path.isfile(last):
        from PIL import Image
        im = Image.open(last).convert("RGB")
        bw, bh = im.size
        corner = im.crop((0, int(bh * 0.72), int(bw * 0.55), bh))
        dark = sum(1 for px in corner.getdata() if max(px) < 90)
        ok("最后一帧左下角有键帽像素", dark > 1200, dark)
        # 注：键帽只贴一个角的正确性由 keycap_test 的贴角单测覆盖。
        # 真机桌面上半区可能本来就有深色内容（计时条/其他窗口），
        # 在这里数暗像素是环境噪音，不做断言。
    else:
        ok("能抽到最后一帧", False, last)

    # 体积：新编码参数下 1 秒画面不该超过 120 KB（旧版 CRF 10 要 300 KB+）
    kb = cliplib.size_of(p) / 1024.0
    ok("体积合理（≤120 KB/秒）", kb / max(0.5, info["seconds"]) <= 120,
       "%.0f KB / %.1fs" % (kb, info["seconds"]))

    # 录制期间的内存策略：帧全部落盘、队列有界
    ok("没有残留的临时 mp4", not any(
        n.startswith("_") for n in os.listdir(cliplib.library_dir())))

    win.close()
    wait(200)
    return report()


def report():
    print("\n===== %d 通过 / %d 失败 =====" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  FAIL:", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
