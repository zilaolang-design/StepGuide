# -*- coding: utf-8 -*-
"""真桌面诊断：浮动条的黑块到底有没有被遮罩盖掉。

**必须用真实平台跑**（不要 QT_QPA_PLATFORM=offscreen）：
  .venv/Scripts/python.exe tests/diag_mask_live.py

它会：弹出真实的 RecordOverlay（右下角固定位置）→ 标定 BarMask → 用 mss 抓一帧
→ 分别检查「标定前 / apply 之后 / scrub 之后 / grab_clean 拿到的那帧」里，
工具条那块是不是纯黑 / 是不是桌面内容。全程约 3 秒，跑完自动关窗口。
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.pop("QT_QPA_PLATFORM", None)

from PIL import Image, ImageStat  # noqa: E402

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

APP = QApplication.instance() or QApplication([])

from app.core import mask as maskmod  # noqa: E402
from app.core.capture import capture_monitor  # noqa: E402
from app.ui import theme  # noqa: E402
from app.ui.overlay import RecordOverlay  # noqa: E402

APP.setStyleSheet(theme.QSS)


def stat(img, box, label):
    c = img.crop(box).convert("L")
    st = ImageStat.Stat(c)
    hist = c.histogram()
    dark = sum(hist[:21]) / float(c.width * c.height)
    print("    %-26s mean=%6.1f std=%6.1f  近黑占比=%.2f  %s"
          % (label, st.mean[0], st.stddev[0], dark,
             "  <<< 纯黑块！" if dark > 0.45 else ""))
    return dark


def main():
    print("== 环境 ==")
    scr = APP.primaryScreen()
    print("  primaryScreen geometry=%s  dpr=%.3f"
          % (scr.geometry(), scr.devicePixelRatio()))
    print("  逻辑尺寸=%s  物理应为=%d x %d"
          % (scr.geometry().size(),
             round(scr.geometry().width() * scr.devicePixelRatio()),
             round(scr.geometry().height() * scr.devicePixelRatio())))
    print("  mask_toolbar 配置 =", (__import__(
        "app.core.storage", fromlist=["x"]).load_config() or {}).get("mask_toolbar"))

    mon = capture_monitor()
    print("  capture_monitor =", mon)

    ov = RecordOverlay()
    ov.setAttribute(Qt.WA_DontShowOnScreen, False)
    ov.show()
    ov.raise_()
    APP.processEvents()
    # 固定放到主屏中部偏上，方便量（不用 place_*，避免依赖屏幕几何）
    g = scr.geometry()
    ov.move(g.x() + 120, g.y() + 80)
    APP.processEvents()
    time.sleep(0.25)
    APP.processEvents()

    print("\n== 窗口 ==")
    print("  overlay frameGeometry =", ov.frameGeometry())
    print("  overlay rect_of(Win32) =", maskmod.BarMask.rect_of(ov))
    print("  isVisible =", ov.isVisible())

    bm = maskmod.BarMask().bind(ov)
    bm.set_frame_monitor(mon)

    print("\n== 标定 ==")
    t0 = time.time()
    ok = bm.calibrate(mon)
    print("  calibrate -> %s  用时 %.2fs  last_error=%r"
          % (ok, time.time() - t0, bm.last_error))
    print("  describe =", bm.describe() if hasattr(bm, "describe") else "-")
    if not ok:
        print("!! 标定失败，后面的贴片检查没意义 —— 这就是根因")
        ov.close()
        return

    box = bm._inner_box()
    print("  _box   =", bm._box)
    print("  _inner =", bm._inner)
    print("  _inner_box(帧坐标) =", box)
    print("  _frame_size =", bm._frame_size)
    print("  _patch.size =", bm._patch.size if bm._patch else None)

    print("\n== 真实抓一帧（和录制时同一条路径）==")
    img = bm._grab_frame(mon)
    if img is None:
        print("!! 抓帧失败")
        ov.close()
        return
    print("  frame size =", img.size)
    stat(img, box, "原始帧（工具条那块）")

    out = bm.apply(img.copy())
    d2 = stat(out, box, "apply() 之后")
    out2 = bm.scrub(out.copy())
    d3 = stat(out2, box, "scrub() 之后")

    # 逐边看：黑块有没有比 _inner 大（贴片只贴 inner，边缘会留一圈黑）
    x0, y0, x1, y1 = box
    print("\n== 黑块真实范围 vs 贴片范围 ==")
    xs, ys = [], []
    g0 = img.convert("L").crop((0, 0, img.width, min(img.height, y1 + 120)))
    w, h = g0.size
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            if g0.getpixel((x, y)) <= 8:
                xs.append(x)
                ys.append(y)
    if xs:
        print("  纯黑像素 bbox = (%d,%d)-(%d,%d)  共 %d 个采样点"
              % (min(xs), min(ys), max(xs), max(ys), len(xs)))
        print("  贴片范围      = (%d,%d)-(%d,%d)" % (x0, y0, x1, y1))
        dx0 = min(xs) - x0
        dy0 = min(ys) - y0
        dx1 = x1 - max(xs)
        dy1 = y1 - max(ys)
        print("  差：左%d 上%d 右%d 下%d （正数=黑块跑到贴片外面了）"
              % (dx0, dy0, dx1, dy1))
    else:
        print("  这一帧里没有纯黑像素（说明工具条没被系统排除成黑块）")

    print("\n== grab_clean（物理隐藏后抓）==")
    t0 = time.time()
    clean = bm.grab_clean(mon)
    print("  grab_clean -> %s  用时 %.2fs"
          % ("None" if clean is None else clean.size, time.time() - t0))
    if clean is not None and clean.size == img.size:
        stat(clean, box, "隐藏后抓到的帧")

    ov.close()
    APP.processEvents()
    print("\n诊断结束。")


if __name__ == "__main__":
    main()
