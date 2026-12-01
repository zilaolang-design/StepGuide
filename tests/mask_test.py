# -*- coding: utf-8 -*-
"""浮动工具条遮盖（真桌面）：截图 / 录屏里不许出现工具条，也不许出现贴图伪影。

会显示一个红色小窗并真的抓屏。验证：
1. calibrate() 用"隐藏抓 P / 显示抓 S 相减"量出工具条在画面里的位置；
2. apply() 之后那块区域恢复成桌面原样（没有红块、没有黑块、没有白条）；
3. 除工具条那块以外，画面**一个像素都不许变**（这就是"贴错地方"的判据）；
4. 关掉开关后 apply 是空操作；
5. 工具条文字变了，抹掉后两帧仍判为"同页"；
6. 挪位置后重新标定，新位置也能擦干净。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "windows")

import mss  # noqa: E402
from PIL import Image, ImageChops, ImageStat  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from app.core import diffimg  # noqa: E402
from app.core.mask import BarMask  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-46s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def pick_mon():
    with mss.mss() as s:
        mons = list(s.monitors)
    return mons[1] if len(mons) > 1 else mons[0]


def grab_local(mon):
    with mss.mss() as s:
        shot = s.grab(mon)
    return Image.frombytes("RGB", shot.size, shot.rgb)


def red_ratio(img, box):
    x0, y0, x1, y1 = box
    reg = img.crop((x0, y0, x1, y1)).convert("RGB")
    px = list(reg.tobytes())
    n = max(1, len(px) // 3)
    red = 0
    for i in range(0, len(px), 3):
        r, g, b = px[i], px[i + 1], px[i + 2]
        if r > 170 and g < 130 and b < 120:
            red += 1
    return red / float(n)


def mean_diff(a, b, box):
    x0, y0, x1, y1 = box
    st = ImageStat.Stat(ImageChops.difference(a.crop((x0, y0, x1, y1)),
                                              b.crop((x0, y0, x1, y1))))
    return sum(st.mean) / max(1, len(st.mean))


def main():
    app = QApplication([])
    mon = pick_mon()
    print("目标屏：%dx%d @ (%d,%d)" % (mon["width"], mon["height"],
                                       mon["left"], mon["top"]))

    lab = QLabel("录制中 · 0 步")
    lab.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.Tool)
    lab.setStyleSheet("background:rgb(226,82,42); color:#fff; font-size:16px;")
    lab.setAlignment(Qt.AlignCenter)
    lab.setFixedSize(420, 60)
    lab.move(mon["left"] + 260, mon["top"] + 240)
    lab.show()
    app.processEvents()
    time.sleep(0.25)
    app.processEvents()

    print("\n== 1. 标定（隐藏抓 P / 显示抓 S，相减得位置）==")
    mask = BarMask().bind(lab)
    check("标定成功", mask.calibrate(mon), mask.last_error)
    box = mask._box
    inner = mask._inner
    check("量到了工具条（有包围盒）", bool(box and inner), "%s / %s" % (box, inner))

    print("\n== 2. 遮盖效果 ==")
    time.sleep(0.2)
    app.processEvents()
    img = grab_local(mon)
    x0, y0, x1, y1 = box
    ix0, iy0 = x0 + inner[0], y0 + inner[1]
    ix1, iy1 = ix0 + inner[2], iy0 + inner[3]
    bar_box = (ix0, iy0, ix1, iy1)
    check("没遮盖时工具条确实在画面里", red_ratio(img, bar_box) > 0.5,
          "红占比=%.2f" % red_ratio(img, bar_box))
    before = img.copy()
    mask.apply(img)
    check("遮盖后不再有工具条", red_ratio(img, bar_box) < 0.02,
          "红占比=%.3f" % red_ratio(img, bar_box))
    # 关键判据：工具条区域之外必须一个像素都没动（贴错地方会在这里暴露）
    ring = []
    if iy0 > 0:
        ring.append((0, 0, img.width, iy0))
    if iy1 < img.height:
        ring.append((0, iy1, img.width, img.height))
    if ix0 > 0:
        ring.append((0, iy0, ix0, iy1))
    if ix1 < img.width:
        ring.append((ix1, iy0, img.width, iy1))
    worst = max((mean_diff(before, img, r) for r in ring), default=0.0)
    check("工具条以外画面零改动（无贴图伪影）", worst < 0.5, "最大差=%.2f" % worst)
    # 同一次抓屏的"物理隐藏"结果做参照，差别应该只在噪声级别
    ref = mask.grab_clean(mon)
    app.processEvents()
    if ref is not None and ref.size == img.size:
        d = mean_diff(ref, img, bar_box)
        check("与物理隐藏的画面基本一致", d < 12.0, "差=%.1f" % d)

    print("\n== 3. 关掉开关 ==")
    mask.enabled = False
    img2 = grab_local(mon)
    snap = img2.tobytes()
    mask.apply(img2)
    check("关闭后 apply 是空操作", img2.tobytes() == snap)
    mask.enabled = True

    print("\n== 4. 工具条文字变化不再算换页 ==")
    lab.setText("录制中 · 12 页 / 34 点击")
    app.processEvents()
    time.sleep(0.2)
    f1 = grab_local(mon)
    mask.apply(f1)
    lab.setText("录制中 · 13 页 / 35 点击")
    app.processEvents()
    time.sleep(0.2)
    f2 = grab_local(mon)
    mask.apply(f2)
    diff = diffimg.difference(diffimg.signature(f1), diffimg.signature(f2))
    check("抹掉后两帧判定为同页",
          diffimg.same_page(diffimg.signature(f1), diffimg.signature(f2)),
          "差异=%.5f" % (diff[0] if isinstance(diff, tuple) else diff))

    print("\n== 5. 挪位置后重新标定 ==")
    lab.move(mon["left"] + 520, mon["top"] + 420)
    app.processEvents()
    time.sleep(0.25)
    check("挪位置后能重新标定", mask.calibrate(mon), mask.last_error)
    img3 = grab_local(mon)
    mask.apply(img3)
    b3 = mask._box
    i3 = mask._inner
    bar3 = (b3[0] + i3[0], b3[1] + i3[1],
            b3[0] + i3[0] + i3[2], b3[1] + i3[1] + i3[3])
    check("新位置也擦干净了", red_ratio(img3, bar3) < 0.02,
          "红占比=%.3f" % red_ratio(img3, bar3))

    lab.close()
    print("\n%s" % ("MASK TEST OK" if not FAILS else "FAILED: %s" % FAILS))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
