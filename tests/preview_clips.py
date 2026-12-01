# -*- coding: utf-8 -*-
"""生成录屏页 / 选片段对话框 / 主窗口导航 的预览截图。

用临时数据根造几段示例片段，截图存到 tests/preview_*.png。
"""
import os
import subprocess
import sys
import tempfile

_TMP = tempfile.mkdtemp(prefix="sg_preview_")
os.environ["HOME"] = _TMP
os.environ["USERPROFILE"] = _TMP

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtTest import QTest                           # noqa: E402
from PySide6.QtWidgets import QApplication                 # noqa: E402

from app.core import cliplib, media                        # noqa: E402


def sample(path, seconds, color, text):
    exe = media.ffmpeg_exe()
    vf = ("drawtext=text='%s':fontcolor=white:fontsize=64:x=(w-text_w)/2:"
          "y=(h-text_h)/2" % text)
    subprocess.run(
        [exe, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "color=c=%s:size=960x540:rate=15:duration=%.1f"
         % (color, seconds),
         "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast",
         "-pix_fmt", "yuv420p", path], capture_output=True, timeout=180)
    return os.path.isfile(path)


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    from app.ui.theme import QSS
    app.setStyleSheet(QSS)
    from app.ui.clips_page import ClipsPage
    from app.ui.clip_picker import ClipPicker
    from app.ui.main_window import MainWindow

    here = os.path.dirname(os.path.abspath(__file__))
    made = []
    for i, (sec, color, text) in enumerate(
            [(6.0, "0x1f6f4a", "Cast-Designer 料管设置"),
             (3.5, "0x2f4858", "导出 PPT"),
             (9.0, "0x5b3a29", "模流分析结果")]):
        p = os.path.join(_TMP, "s%d.mp4" % i)
        if sample(p, sec, color, text):
            r = cliplib.add_file(p, title=["料管低速段设置演示",
                                          "导出 PPT 步骤回放",
                                          "模流充型动画"][i], move=False)
            if r:
                made.append(r)
    print("示例片段：", len(made))

    page = ClipsPage()
    page.resize(1180, 800)
    page.show()
    QTest.qWait(300)
    page.list.setCurrentRow(0)
    QTest.qWait(400)                 # 选中即显示封面帧（QVideoWidget 抓不到画面）
    page.player.setPosition(1200)
    QTest.qWait(200)
    out = os.path.join(here, "preview_clips_page.png")
    page.grab().save(out)
    print("已保存", out)

    dlg = ClipPicker(None, allow_overlay=True)
    dlg.resize(980, 660)
    dlg.show()
    QTest.qWait(250)
    dlg.list.setCurrentRow(0)
    QTest.qWait(150)
    dlg.sp_start.setValue(0.5)
    dlg.sp_end.setValue(4.5)
    QTest.qWait(400)
    out2 = os.path.join(here, "preview_clip_picker.png")
    dlg.grab().save(out2)
    print("已保存", out2)

    win = MainWindow()
    win.resize(1240, 820)
    win.show()
    QTest.qWait(400)
    win.switch_page(1)
    QTest.qWait(300)
    if win.clips_page.list.count():
        win.clips_page.list.setCurrentRow(0)
        QTest.qWait(1000)
    out3 = os.path.join(here, "preview_main_clips.png")
    win.grab().save(out3)
    print("已保存", out3)
    win.close()


if __name__ == "__main__":
    main()
