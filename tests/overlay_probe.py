# -*- coding: utf-8 -*-
"""探针 2：真实的 RecordOverlay / ClipBar 在 mss 抓屏里长什么样？

结论用来决定"过滤浮动工具条"的方案：
- 区域 == 隐藏时的底片      -> WDA 生效，抓不到（现在就不用改）
- 区域 == 纯黑             -> WDA 生效但被 GDI 画成黑块（必须抹掉）
- 区域 == 悬浮条原样        -> WDA 没生效（必须抹掉）
"""
import ctypes
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "windows")

import mss  # noqa: E402
from PIL import Image  # noqa: E402
from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import storage  # noqa: E402
from app.ui.overlay import ClipBar, RecordOverlay  # noqa: E402
from app.ui.theme import QSS  # noqa: E402

OUT = os.path.dirname(os.path.abspath(__file__))


def win_rect(hwnd):
    r = ctypes.wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(r))
    return (r.left, r.top, r.right - r.left, r.bottom - r.top)


def grab():
    with mss.mss() as s:
        mon = s.monitors[0]
        shot = s.grab(mon)
        return Image.frombytes("RGB", shot.size, shot.rgb), mon


def stat(img, box, tag):
    x, y, w, h = box
    reg = img.crop((x, y, x + w, y + h))
    data = list(reg.getdata())
    n = len(data)
    avg = tuple(sum(c[i] for c in data) // n for i in range(3))
    dark = sum(1 for c in data if max(c) < 20) / float(n)
    print("  %-18s box=%s avg=%s 深色占比=%.2f" % (tag, box, avg, dark))
    return avg, dark


def main():
    import ctypes.wintypes  # noqa: F401  (Windows 专用)
    app = QApplication([])
    app.setStyleSheet(QSS)

    ov = RecordOverlay()
    ov.set_count(3, 5)
    ov.show()
    ov.place_bottom_right()
    cb = ClipBar()
    cb.set_elapsed(12.3, 15)
    cb.show()
    cb.place_top_center()
    app.processEvents()
    QTimer.singleShot(700, lambda: run(app, ov, cb))
    app.exec()


def run(app, ov, cb):
    img, mon = grab()
    print("抓到 %dx%d" % img.size)
    for w, name in ((ov, "RecordOverlay"), (cb, "ClipBar")):
        box = win_rect(int(w.winId()))
        plate_with = img.crop((box[0], box[1], box[0] + box[2], box[1] + box[3]))
        plate_with.save(os.path.join(OUT, "_ov_%s_visible.png" % name))
        stat(img, box, name + " 显示中")
    # 隐藏后再抓一次（底片）
    ov.hide()
    cb.hide()
    app.processEvents()
    img2, _ = grab()
    for w, name in ((ov, "RecordOverlay"), (cb, "ClipBar")):
        box = win_rect(int(w.winId()))
        stat(img2, box, name + " 隐藏后")
        img2.crop((box[0], box[1], box[0] + box[2], box[1] + box[3])).save(
            os.path.join(OUT, "_ov_%s_hidden.png" % name))

    # 截图对比图（左：显示中，右：隐藏后）
    a = Image.open(os.path.join(OUT, "_ov_RecordOverlay_visible.png"))
    b = Image.open(os.path.join(OUT, "_ov_RecordOverlay_hidden.png"))
    cmp_img = Image.new("RGB", (a.width, a.height * 2 + 10), (255, 255, 255))
    cmp_img.paste(a, (0, 0))
    cmp_img.paste(b, (0, a.height + 10))
    cmp_img.save(os.path.join(OUT, "_ov_compare.png"))
    print("  对比图：tests/_ov_compare.png（上=抓到的，下=隐藏时底片）")
    app.quit()


if __name__ == "__main__":
    import ctypes.wintypes  # noqa: F401
    main()
