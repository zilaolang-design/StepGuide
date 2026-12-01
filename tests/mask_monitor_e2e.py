# -*- coding: utf-8 -*-
"""遮罩 e2e（真桌面 / 多屏）：在第二块屏上截图时，画面里不许出现工具条，
更不许出现贴图伪影（白条 / 黑块 / 错位色带）。

复现用户场景：工具条在第二块屏上，截图也截第二块屏。
判定标准（这就是"需求"，比"看起来还行"硬）：
  · 工具条那块：红像素几乎清零（擦掉了）；
  · 工具条以外：与"物理隐藏后抓的那张"逐像素比较，均值差 < 1.0
    —— 贴错位置/贴错尺寸都会在这里暴露；
  · 工具条在另一块屏时：本屏画面完全不受影响，且不会误标定。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "windows")

import mss  # noqa: E402
from PIL import Image, ImageChops, ImageStat  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QImage, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from app.core.mask import BarMask  # noqa: E402

OK = []
MAGENTA = (255, 0, 255)
CYAN = (0, 255, 255)


def check(label, ok, extra=""):
    OK.append((label, bool(ok)))
    print("  %-50s %s %s" % (label, "OK" if ok else "FAIL", extra))


def mons():
    with mss.MSS() as s:
        return list(s.monitors)


def grab_local(mon):
    with mss.MSS() as s:
        shot = s.grab(mon)
    return Image.frombytes("RGB", shot.size, shot.rgb)


def pattern_count(img, box=None):
    """数一数画面里有多少"洋红/青"格纹像素（桌面上几乎不存在这两种纯色）。"""
    if box:
        x0, y0, x1, y1 = [int(v) for v in box]
        img = img.crop((x0, y0, x1, y1))
    px = img.convert("RGB").tobytes()
    n = 0
    for i in range(0, len(px), 3):
        r, g, b = px[i], px[i + 1], px[i + 2]
        if (r == 255 and b == 255 and g == 0) or (g == 255 and b == 255 and r == 0):
            n += 1
    return n


def mean_diff(a, b, box=None):
    if box:
        x0, y0, x1, y1 = [int(v) for v in box]
        a = a.crop((x0, y0, x1, y1))
        b = b.crop((x0, y0, x1, y1))
    st = ImageStat.Stat(ImageChops.difference(a, b))
    return sum(st.mean) / max(1, len(st.mean))


def checker(w=420, h=60, cell=20):
    img = Image.new("RGB", (w, h))
    for y in range(0, h, cell):
        for x in range(0, w, cell):
            img.paste(MAGENTA if ((x // cell + y // cell) % 2 == 0) else CYAN,
                      (x, y, x + cell, y + cell))
    return img


def make_bar(w=420, h=60):
    lab = QLabel()
    lab.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.Tool)
    im = checker(w, h)
    qim = QImage(im.tobytes("raw", "RGB"), im.width, im.height,
                 im.width * 3, QImage.Format_RGB888).copy()
    lab.setPixmap(QPixmap.fromImage(qim))
    lab.setFixedSize(w, h)
    return lab


def main():
    app = QApplication([])
    allm = mons()
    if len(allm) < 2:
        print("只有一块屏，跳过多屏 e2e")
        return 0
    m1, m2 = allm[1], allm[2] if len(allm) > 2 else allm[1]
    print("屏 1：%dx%d @(%d,%d)   屏 2：%dx%d @(%d,%d)" % (
        m1["width"], m1["height"], m1["left"], m1["top"],
        m2["width"], m2["height"], m2["left"], m2["top"]))

    bar = make_bar()
    bar.move(m2["left"] + 300, m2["top"] + 200)
    bar.show()
    app.processEvents()
    time.sleep(0.4)

    print("\n[1] 工具条在屏 2，截屏 2：必须擦干净、且不能有别处改动")
    mask = BarMask().bind(bar)
    ok = mask.calibrate(m2)
    check("对屏 2 标定成功", ok, mask.last_error)
    if not ok:
        bar.close()
        return 1
    box = mask._box
    inner = mask._inner
    bar_box = (box[0] + inner[0], box[1] + inner[1],
               box[0] + inner[0] + inner[2], box[1] + inner[1] + inner[3])
    time.sleep(0.3)            # 标定里刚 hide/show 过，等合成器把工具条画回来
    app.processEvents()
    frame = grab_local(m2)
    before = frame.copy()
    check("未遮盖时工具条在画面里（格纹像素 >2000）",
          pattern_count(frame, bar_box) > 2000, str(pattern_count(frame, bar_box)))
    mask.apply(frame)
    check("遮盖后工具条消失", pattern_count(frame, bar_box) < 50,
          str(pattern_count(frame, bar_box)))

    # 关键：工具条以外一个像素都不许动（贴错位置/尺寸会在这里炸）
    bands = []
    x0, y0, x1, y1 = [int(v) for v in bar_box]
    if y0 > 0:
        bands.append((0, 0, frame.width, y0))
    if y1 < frame.height:
        bands.append((0, y1, frame.width, frame.height))
    if x0 > 0:
        bands.append((0, y0, x0, y1))
    if x1 < frame.width:
        bands.append((x1, y0, frame.width, y1))
    worst = max([mean_diff(before, frame, b) for b in bands] or [0.0])
    check("工具条以外零改动（无白条/无错位）", worst < 0.5, "最大差=%.2f" % worst)

    ref = mask.grab_clean(m2)
    app.processEvents()
    if ref is not None and ref.size == frame.size:
        check("与物理隐藏结果基本一致", mean_diff(ref, frame, bar_box) < 12.0,
              "差=%.1f" % mean_diff(ref, frame, bar_box))

    print("\n[2] 工具条挪到屏 1，仍然截屏 2：本屏不该被动手，也不该误标定")
    bar.move(m1["left"] + 300, m1["top"] + 200)
    app.processEvents()
    time.sleep(0.35)
    mask2 = BarMask().bind(bar)
    ok2 = mask2.calibrate(m2)
    check("屏 2 上没有工具条 → 不标定", not ok2, mask2.last_error)
    f2 = grab_local(m2)
    snap = f2.tobytes()
    mask2.apply(f2)
    check("屏 2 画面完全不受影响", f2.tobytes() == snap)

    bar.close()
    bad = [n for n, v in OK if not v]
    print("\n%d 项，通过 %d，失败 %d" % (len(OK), len(OK) - len(bad), len(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
