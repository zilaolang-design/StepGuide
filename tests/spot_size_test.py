# -*- coding: utf-8 -*-
"""录屏色斑直径调到 60px 以下必须真的生效（v2.11.8）。

旧链路有三层各自为政的下限：
  · 设置页 QSpinBox.setRange(60, 420) → 输 20 被 Qt 直接弹回 60；
  · recorder 里 max(40, min(420, ...)) → 手改配置成 20 也被抬到 40；
  · compose 里 max(16, size * max(0.55, scale)) → 帧被压过分辨率时，
    12~29px 的设置全被钳成 16px，看起来又是「调了没变化」。

现在统一到 cursor.MIN/MAX_SPOT_SIZE + clamp_spot_size()/spot_diameter()，
设置页、录屏线程、帧渲染共用一套。这里把每一层都钉成断言。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_spotsize_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image  # noqa: E402

from app.core import cursor, storage  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-52s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def test_range_and_clamp():
    print("[1] 直径范围的唯一来源 / 配置钳制")
    check("最小直径已经低于 60", cursor.MIN_SPOT_SIZE < 60,
          str(cursor.MIN_SPOT_SIZE))
    check("上限仍是 420", cursor.MAX_SPOT_SIZE == 420)
    cases = [(20, 20), (60, 60), (150, 150), (8, cursor.MIN_SPOT_SIZE),
             (999, 420), (-5, cursor.MIN_SPOT_SIZE),
             (None, 150), ("abc", 150)]
    for raw, want in cases:
        got = cursor.clamp_spot_size(raw)
        check("clamp(%r) → %d" % (raw, want), got == want, str(got))


def test_diameter():
    print("[2] 配置直径 → 本帧实际像素（按缩放比等比缩）")
    cases = [
        (20, 1.0, 20), (60, 1.0, 60), (12, 1.0, 12),
        (20, 0.5, 12), (30, 0.5, 15), (60, 0.5, 30),
        (8, 0.2, cursor.MIN_SPOT_SIZE),
    ]
    for size, scale, want in cases:
        got = cursor.spot_diameter(size, scale)
        check("size=%-4s scale=%-4s → %d" % (size, scale, want),
              got == want, str(got))
    # 旧版 max(0.55, scale) 让 20 和 30 在压缩帧里都变成 16
    check("压缩帧里 20 和 30 不再被钳成同一个值",
          cursor.spot_diameter(20, 0.5) != cursor.spot_diameter(30, 0.5),
          "%d vs %d" % (cursor.spot_diameter(20, 0.5),
                        cursor.spot_diameter(30, 0.5)))
    check("20px 明显小于 60px", cursor.spot_diameter(20, 1.0)
          < cursor.spot_diameter(60, 1.0))


def test_render():
    print("[3] 真的画出来：小色斑就是小色斑")
    for d in (12, 20, 60):
        sp = cursor._spot(d, "#ffd24a", 90)
        bbox = sp.getchannel("A").getbbox()
        check("_spot(%d) 输出尺寸正确" % d,
              sp.size == (d, d) and bbox is not None
              and (bbox[2] - bbox[0]) >= d - 3,
              "%s bbox=%s" % (sp.size, bbox))

    base = Image.new("RGB", (300, 300), (100, 100, 100))

    def changed(img):
        return sum(1 for p in img.getdata() if p != (100, 100, 100))

    small = cursor.compose(base.copy(), (150, 150), size=26,
                           spot_color="#ffd24a", spot_size=20, spot_alpha=90)
    big = cursor.compose(base.copy(), (150, 150), size=26,
                         spot_color="#ffd24a", spot_size=60, spot_alpha=90)
    cs, cb = changed(small), changed(big)
    check("20px 改动像素远少于 60px", cs < cb * 0.6, "%d vs %d" % (cs, cb))
    # 极值（含极小 scale）不能崩，也不能改变帧尺寸
    try:
        edge = cursor.compose(base.copy(), (10, 10), size=26,
                              spot_color="#ff0000", spot_size=8,
                              spot_alpha=255, scale=0.2)
        ok = edge.size == base.size
    except Exception:
        ok = False
    check("极小直径 + 极小缩放不崩", ok)


def test_alpha_low_end():
    print("[4] 顺带修的同类问题：低浓度不再被抬到 30")
    low = cursor._spot(40, "#ff0000", 15).getpixel((20, 20))
    high = cursor._spot(40, "#ff0000", 90).getpixel((20, 20))
    check("6% 浓度的内芯比 35% 更淡", low[3] < high[3],
          "%d vs %d" % (low[3], high[3]))


def test_settings_ui():
    print("[5] 设置页：能输入 60 以下，并正确写回配置")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])

    # 配置里存一个小值，构造窗口时不能被弹回 60
    cfg = storage.load_config()
    cfg["clip_spot_size"] = 25
    storage.save_config(cfg)

    from app.ui.main_window import MainWindow
    win = MainWindow()
    app.processEvents()
    spin = win.sp_spot_size
    check("SpinBox 下限来自 cursor.MIN_SPOT_SIZE",
          spin.minimum() == cursor.MIN_SPOT_SIZE, str(spin.minimum()))
    check("SpinBox 上限来自 cursor.MAX_SPOT_SIZE",
          spin.maximum() == cursor.MAX_SPOT_SIZE, str(spin.maximum()))
    check("配置里的 25 被正确显示", spin.value() == 25, str(spin.value()))

    spin.setValue(20)
    app.processEvents()
    check("调到 20 不再被弹回 60", spin.value() == 20, str(spin.value()))
    check("20 写回内存配置", win.cfg.get("clip_spot_size") == 20,
          str(win.cfg.get("clip_spot_size")))
    check("20 落盘", storage.load_config().get("clip_spot_size") == 20,
          str(storage.load_config().get("clip_spot_size")))

    spin.setValue(cursor.MIN_SPOT_SIZE)
    app.processEvents()
    check("最小值也能设", spin.value() == cursor.MIN_SPOT_SIZE,
          str(spin.value()))
    win.close()

    # 录屏线程不许再出现写死的 40 下限
    src = open(os.path.join(ROOT, "app", "core", "recorder.py"),
               encoding="utf-8").read()
    check("录屏线程改用 clamp_spot_size",
          "cursor_mod.clamp_spot_size" in src
          and "max(40, min(420" not in src)


def main():
    test_range_and_clamp()
    test_diameter()
    test_render()
    test_alpha_low_end()
    test_settings_ui()
    print()
    if FAILS:
        print("FAIL (%d):" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
