# -*- coding: utf-8 -*-
"""探针：mss(GDI BitBlt) 抓屏时，带 WDA_EXCLUDEFROMCAPTURE 的窗口会变成什么？

- 若该区域是纯黑  -> 说明"排除"实际是画黑块，必须换成别的过滤方案
- 若该区域画面正常 -> 说明排除没生效（窗口被截进去了）
- 若该区域是桌面原样 -> 说明排除真的生效了
"""
import ctypes
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "windows")

import mss  # noqa: E402
from PIL import Image  # noqa: E402
from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

WDA_EXCLUDEFROMCAPTURE = 0x00000011
OUT = os.path.dirname(os.path.abspath(__file__))


def make_win(color, text, x, y, w=260, h=90):
    lab = QLabel(text)
    lab.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.Tool)
    lab.setStyleSheet("background:%s; color:#fff; font-size:20px; font-weight:700;" % color)
    lab.setAlignment(Qt.AlignCenter)
    lab.resize(w, h)
    lab.move(x, y)
    lab.show()
    return lab


def grab():
    with mss.mss() as s:
        mon = s.monitors[0]
        shot = s.grab(mon)
        return Image.frombytes("RGB", shot.size, shot.rgb), mon


def stats(img, box, tag):
    x, y, w, h = box
    reg = img.crop((x, y, x + w, y + h))
    px = list(reg.getdata())
    n = len(px)
    avg = tuple(sum(c[i] for c in px) // n for i in range(3))
    dark = sum(1 for c in px if max(c) < 12) / float(n)
    print("  %-22s avg=%s  近黑占比=%.3f" % (tag, avg, dark))
    return avg, dark


def main():
    app = QApplication([])
    scr = app.primaryScreen().geometry()
    print("屏幕：%dx%d" % (scr.width(), scr.height()))

    # A：正常窗口（对照）
    a = make_win("#1e6fd9", "CONTROL 普通窗口", 80, 120)
    # B：带 WDA_EXCLUDEFROMCAPTURE
    b = make_win("#e0522a", "WDA 排除窗口", 80, 260)
    # C：带 WDA + 半透明（悬浮条常见形态）
    c = make_win("#25a06a", "WDA 半透明", 80, 400)
    c.setWindowOpacity(0.92)

    app.processEvents()

    res = {}

    def run():
        for w, name in ((a, "A"), (b, "B"), (c, "C")):
            hwnd = int(w.winId())
            user32 = ctypes.windll.user32
            ok = user32.SetWindowDisplayAffinity(ctypes.c_void_p(hwnd),
                                                 WDA_EXCLUDEFROMCAPTURE) if name != "A" else None
            print("  SetWindowDisplayAffinity %s -> %s  hwnd=%s" % (name, ok, hex(hwnd)))
        app.processEvents()
        img, mon = grab()
        print("抓到：%dx%d  (monitor left=%d top=%d)" % (
            img.width, img.height, mon["left"], mon["top"]))
        for w, name in ((a, "A 普通窗口"), (b, "B WDA 排除"), (c, "C WDA 半透明")):
            g = w.frameGeometry()
            box = (g.x() - mon["left"] + 20, g.y() - mon["top"] + 20,
                   max(1, g.width() - 40), max(1, g.height() - 40))
            res[name] = stats(img, box, name)
        img.crop((0, 60, 460, 540)).save(os.path.join(OUT, "_wda_probe.png"))

        # 再把 B 隐藏，看这块区域恢复成什么（作为"清洁底片"对照）
        b.hide()
        app.processEvents()
        img2, _ = grab()
        g = b.frameGeometry()
        stats(img2, (g.x() - mon["left"] + 20, g.y() - mon["top"] + 20,
                     max(1, g.width() - 40), max(1, g.height() - 40)), "B 隐藏后（底片）")
        img2.crop((0, 60, 460, 540)).save(os.path.join(OUT, "_wda_probe_hidden.png"))
        print("  图片：tests/_wda_probe.png / _wda_probe_hidden.png")
        app.quit()

    QTimer.singleShot(900, run)
    app.exec()


if __name__ == "__main__":
    main()
