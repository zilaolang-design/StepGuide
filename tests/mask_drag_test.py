# -*- coding: utf-8 -*-
"""编辑器录屏中拖动计时条 → 遮罩必须跟着重标（v2.11.3）。

回归的 bug：v2.11 给编辑器的 ClipBar 加了拖动，但 `moved` 信号只有
main_window 接了（重标定遮罩），编辑器里没人接 —— 用户在编辑器里录屏
时把计时条拖到别处，贴片还停在标定时的旧位置，新位置整条露出
WDA_EXCLUDEFROMCAPTURE 的纯黑块（接缝校验还恰好通过：桌面没变，只是
条子挪了 → 旧代码完全不救）。

测试思路：注入动态抓屏器（条子画在窗口当前位置，隐藏时是干净桌面），
走真实 calibrate 的 Qt 几何路径；拖动后 emit moved → 编辑器的
_mask_refresh_later（140ms 节流）→ _mask_refresh_now 重标定 →
新贴片必须盖住新位置的黑块。
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_maskdrag_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import render, storage  # noqa: E402
from app.core import recorder as recorder_mod  # noqa: E402
from app.ui.editor import StepEditor  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-52s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def pump(app, sec=0.6, until=None):
    t = time.time()
    while time.time() - t < sec:
        app.processEvents()
        time.sleep(0.02)
        if until is not None and until():
            return True
    return until is None


def frame_size_of(win):
    """窗口所在屏的物理像素尺寸（= 注入抓屏器返回的帧尺寸）。"""
    scr = win.screen().geometry()
    dpr = float(win.devicePixelRatioF() or 1.0)
    return (int(round(scr.width() * dpr)), int(round(scr.height() * dpr)))


def bar_rect_in_frame(win):
    """窗口在帧（该屏本地物理像素）里的矩形。"""
    scr = win.screen().geometry()
    dpr = float(win.devicePixelRatioF() or 1.0)
    fg = win.frameGeometry()
    x = int(round((fg.x() - scr.x()) * dpr))
    y = int(round((fg.y() - scr.y()) * dpr))
    w = int(round(fg.width() * dpr))
    h = int(round(fg.height() * dpr))
    return x, y, w, h


def make_plate(size):
    """干净的"桌面"底图：浅灰底 + 几条卡片，避免整片同色影响接缝。"""
    w, h = size
    img = Image.new("RGB", (w, h), (238, 242, 240))
    d = ImageDraw.Draw(img)
    for i in range(6):
        y = 18 + i * 40
        d.rectangle([12, y, w - 12, y + 26], fill=(255, 255, 255),
                    outline=(214, 222, 218))
    return img


class LiveGrabber:
    """注入 BarMask._grab_frame 的动态抓屏器。

    窗口隐藏 → 干净桌面；窗口显示 → 桌面 + 窗口当前位置的红条
    （模拟"工具条被合成器正常渲染"）。位置完全跟 Qt 几何走，
    所以 move() 之后抓到的条子也跟着挪。
    """

    def __init__(self, win):
        self.win = win
        self._plate_cache = None

    def _plate(self):
        size = frame_size_of(self.win)
        if self._plate_cache is None or self._plate_cache.size != size:
            self._plate_cache = make_plate(size)
        return self._plate_cache

    def __call__(self, mon=None):
        base = self._plate()
        if not self.win.isVisible():
            return base.copy()
        img = base.copy()
        x, y, w, h = bar_rect_in_frame(self.win)
        ImageDraw.Draw(img).rectangle(
            [max(0, x - 2), max(0, y - 2),
             min(img.width - 1, x + w + 1), min(img.height - 1, y + h + 1)],
            fill=(196, 44, 44))
        return img


def black_bar_frame(mask, plate):
    """真实故障帧：桌面上工具条新位置是一块 WDA 纯黑。"""
    img = plate.copy()
    x, y, w, h = bar_rect_in_frame(mask._wins[0])
    ImageDraw.Draw(img).rectangle([x, y, x + w, y + h], fill=(0, 0, 0))
    return img, (x, y, x + w, y + h)


def inner_center(mask):
    b = mask._inner_box()
    return ((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)


def make_guide():
    g = storage.Guide(name="遮罩拖动", category="__test__")
    g.save()
    fname = "step_01.png"
    raw = g.raw_name_of(fname)
    src = os.path.join(TMP, raw)
    Image.new("RGB", (640, 360), (246, 248, 247)).save(src)
    Image.open(src).save(os.path.join(g.steps_dir, raw), "PNG")
    cw, ch = render.canvas_16_9(640, 360)
    g.steps = [storage.Step(
        idx=1, image=fname, title="步骤 1", caption="", click=[80, 60],
        keys="", window="", kind="click", raw=raw,
        clicks=[{"x": 80, "y": 60, "n": 1}],
        canvas={"w": cw, "h": ch, "bg": "#ffffff"},
        shot_box=render.fit_box(cw, ch, 640, 360))]
    g.save()
    return g


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    g = make_guide()
    ed = StepEditor(g.guid)
    ed.reload(0)
    app.processEvents()

    bar = ed.clip_bar
    mask = ed.bar_mask

    print("\n== 0. 前置：moved 信号已接到重标定 ==")
    bar.show()
    bar.move(30, 30)
    bar.adjustSize()
    app.processEvents()
    check("_mask_refresh_later 存在", hasattr(ed, "_mask_refresh_later"))
    check("_mask_refresh_now 存在", hasattr(ed, "_mask_refresh_now"))
    check("_clip_frame_monitor 存在", hasattr(ed, "_clip_frame_monitor"))
    ed._mask_refresh_later(1)
    check("节流计时器已启动", getattr(ed, "_mask_timer", None) is not None
          and ed._mask_timer.isActive())
    pump(app, 0.2)

    print("\n== 1. 初始位置标定（Qt 几何路径） ==")
    grabber = LiveGrabber(bar)
    mask._grab_frame = grabber          # 注入动态抓屏器
    mask.enabled = True
    ok = mask.calibrate(None)
    check("标定成功", ok, mask.last_error)
    check("帧尺寸 = 所在屏物理尺寸",
          mask._frame_size == frame_size_of(bar),
          "%s vs %s" % (mask._frame_size, frame_size_of(bar)))
    ic = inner_center(mask)
    bx, by, bw, bh = bar_rect_in_frame(bar)
    check("贴片中心落在工具条内",
          bx <= ic[0] <= bx + bw and by <= ic[1] <= by + bh,
          str((ic, (bx, by, bw, bh))))

    plate = grabber._plate()

    print("\n== 2. 拖到新位置：旧贴片盖不住（bug 重现） ==")
    k = float(bar.devicePixelRatioF() or 1.0)
    sw, sh = frame_size_of(bar)          # 物理帧尺寸
    fw = bar.frameGeometry().width()     # 以下是逻辑尺寸
    fh = bar.frameGeometry().height()
    nx = max(2, int(sw / k) - fw - 12)   # 物理不出界的逻辑目标位
    ny = max(2, int(sh / k) - fh - 12)
    bar.move(nx, ny)
    app.processEvents()
    frame, blk = black_bar_frame(mask, plate)
    cx, cy = (blk[0] + blk[2]) // 2, (blk[1] + blk[3]) // 2
    out = mask.apply(frame)
    check("新位置是纯黑块（故障帧构造正确）",
          sum(out.getpixel((cx, cy))) < 30,
          str(out.getpixel((cx, cy))))
    check("旧贴片不覆盖新位置（黑块露出 = 用户看到的 bug）",
          sum(out.getpixel((cx, cy))) < 30)

    print("\n== 3. emit moved → 编辑器自动重标定 → 新位置被盖住 ==")
    bar.moved.emit()
    pump(app, 0.9, until=lambda: mask._inner_box() is not None
         and abs(mask._inner_box()[0] - (blk[0] - mask.pad_x)) < 40
         and abs(mask._inner_box()[1] - (blk[1] - mask.pad_y)) < 40)
    check("重标定成功", mask.calibrated, mask.last_error)
    ic2 = inner_center(mask)
    check("贴片中心跟到了新位置",
          blk[0] <= ic2[0] <= blk[2] and blk[1] <= ic2[1] <= blk[3],
          str((ic2, blk)))
    frame2, blk2 = black_bar_frame(mask, plate)
    out2 = mask.apply(frame2)
    px = plate.getpixel((cx, cy))
    check("新位置黑块被盖掉", sum(out2.getpixel((cx, cy))) > sum(px) - 30,
          "%s -> %s (底片 %s)" % ("黑", out2.getpixel((cx, cy)), px))

    print("\n== 4. 拖回老位置再拖一次，第二次重标定仍然跟手 ==")
    bar.move(60, 40)
    bar.moved.emit()
    pump(app, 0.9)
    check("再次重标定成功", mask.calibrated, mask.last_error)
    ic3 = inner_center(mask)
    bx3, by3, bw3, bh3 = bar_rect_in_frame(bar)
    check("贴片中心回到老位置",
          bx3 <= ic3[0] <= bx3 + bw3 and by3 <= ic3[1] <= by3 + bh3,
          str((ic3, (bx3, by3, bw3, bh3))))

    print("\n== 5. _clip_frame_monitor 选取逻辑 ==")
    fake = {"left": 0, "top": 0, "width": 800, "height": 600}
    orig = recorder_mod.list_monitors
    try:
        recorder_mod.list_monitors = lambda: [fake, dict(fake, left=800)]
        ed._clip_monitor = 1
        m = ed._clip_frame_monitor()
        check("idx=1 选第二块屏", m is not None and m.get("left") == 800, str(m))
        ed._clip_monitor = -1
        storage.save_config({"clip_monitor": 0})
        m = ed._clip_frame_monitor()
        check("idx=-1 跟随配置 clip_monitor=0", m is not None
              and m.get("left") == 0, str(m))
        recorder_mod.list_monitors = lambda: []
        check("无显示器时返回 None", ed._clip_frame_monitor() is None)
    finally:
        recorder_mod.list_monitors = orig
        storage.save_config({"clip_monitor": 0})

    bar.hide()
    app.processEvents()

    print()
    if FAILS:
        print("FAIL (%d):" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
