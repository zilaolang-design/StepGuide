# -*- coding: utf-8 -*-
"""遮罩（工具条遮盖）回归：像素自标定 + 接缝校验 + 物理隐藏。

历史坑（写在这里免得再犯）：
  · 旧实现按"窗口的虚拟桌面绝对坐标"把底片贴回去。v2.6 起帧是**单块屏的本地
    像素**，于是贴到画面里完全无关的位置 —— 用户看到的就是一条白条。
  · 混 DPI 时合并虚拟桌面尺寸 ≠ 各屏尺寸之和（本机 3748×2520 vs 1920×1080 +
    2560×1440），任何跨坐标空间的换算都会错。
  → 现在的位置**不靠算，靠量**：隐藏抓 P、显示抓 S，|P-S| 的包围盒就是工具条
    在画面里的真实位置；每帧贴片前再做接缝校验，桌面变了就不贴（宁可露工具条）。
"""
import inspect
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_mask_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402

from app.core import mask as maskmod  # noqa: E402

OK = []


def check(label, ok, extra=""):
    OK.append((label, bool(ok)))
    print("  %-48s %s %s" % (label, "OK" if ok else "FAIL", extra))


# ---------------- 素材 ----------------
BAR = (40, 60, 200, 88)          # 工具条在画面里的位置


def base_frame(w=320, h=200):
    img = Image.new("RGB", (w, h), (238, 242, 240))
    d = ImageDraw.Draw(img)
    for i in range(5):
        y = 20 + i * 30
        d.rectangle([12, y, w - 12, y + 18], fill=(255, 255, 255),
                    outline=(214, 222, 218))
    return img


def with_bar(base):
    img = base.copy()
    ImageDraw.Draw(img).rectangle(list(BAR), fill=(196, 44, 44))
    return img


class FakeWin:
    """够用的窗口替身：hide/show 会真的改 visible（抓图器按它返回不同画面）。"""

    def __init__(self):
        self.visible = True

    def isVisible(self):
        return self.visible

    def hide(self):
        self.visible = False

    def show(self):
        self.visible = True

    def raise_(self):
        pass


class Grabber:
    """模拟抓屏：工具条没隐藏 → 抓到"带条子"的画面；隐藏了 → 抓到干净的。"""

    def __init__(self, plate, shown):
        self.plate = plate
        self.shown = shown
        self.win = None
        self.calls = 0

    def __call__(self, mon=None):
        self.calls += 1
        if self.win is not None and self.win.visible:
            return self.shown.copy()
        return self.plate.copy()


def make_mask(plate=None, shown=None, pad=10):
    plate = plate or base_frame()
    shown = shown or with_bar(plate)
    win = FakeWin()
    bm = maskmod.BarMask(pad_x=pad, pad_y=pad).bind(win)
    g = Grabber(plate, shown)
    g.win = win
    bm._grab_frame = g
    return bm, win, plate, shown


MON = {"left": 0, "top": 0, "width": 320, "height": 200}


# ---------------- 用例 ----------------
def test_calibrate():
    print("[1] 标定：隐藏抓 P、显示抓 S，差异包围盒=工具条真实位置")
    bm, win, plate, shown = make_mask(pad=10)
    ok = bm.calibrate(MON)
    check("标定成功", ok, bm.last_error)
    check("帧尺寸记下来了", bm._frame_size == (320, 200), str(bm._frame_size))
    # 兜底路径（无 Qt 几何）：8×8 分块 + 两端各外扩一块 → 测得框必须**罩住**工具条，
    # 且不至于把整屏都算进来（这里 320×200，框应在 200×80 以内）
    x0, y0, w, h = bm._inner
    bx0, by0 = bm._box[0], bm._box[1]
    gx0, gy0 = bx0 + x0, by0 + y0
    check("测得框罩住工具条", gx0 <= BAR[0] and gy0 <= BAR[1]
          and gx0 + w >= BAR[2] and gy0 + h >= BAR[3], str(bm._box))
    check("测得框没有夸大", w <= 220 and h <= 90, "%dx%d" % (w, h))
    check("covers() 为真", bm.covers())
    check("标定后工具条已恢复显示", win.visible)


def test_apply():
    print("[2] 贴片：只替换工具条那块，画面其它地方一个像素都不动")
    bm, win, plate, shown = make_mask()
    bm.calibrate(MON)
    frame = shown.copy()
    out = bm.apply(frame)
    inside = (BAR[0] + 20, BAR[1] + 10)
    outside = (300, 190)
    check("工具条位置被换成桌面内容",
          out.getpixel(inside) == plate.getpixel(inside),
          "%s vs %s" % (out.getpixel(inside), plate.getpixel(inside)))
    check("远处像素原样保留", out.getpixel(outside) == shown.getpixel(outside))
    check("接缝通过后计数清零", bm.seam_fails == 0, str(bm.seam_fails))


def test_seam_reject():
    print("[3] 接缝校验：桌面变了（滚动/切窗）就绝不贴，宁可露出工具条")
    bm, win, plate, shown = make_mask()
    bm.calibrate(MON)
    # 模拟滚动：整幅内容上下错 12px，工具条区域还在原来的地方
    changed = shown.transform(shown.size, Image.AFFINE,
                              (1, 0, 0, 0, 1, 12), resample=Image.NEAREST)
    before = changed.tobytes()
    out = bm.apply(changed)
    check("接缝不符 → 不贴（画面不改）", out.tobytes() == before)
    check("seam_fails 累加", bm.seam_fails >= 1, str(bm.seam_fails))


def test_wrong_size():
    print("[4] 帧尺寸和标定时不一致（换屏/改分辨率）→ 拒绝贴")
    bm, win, plate, shown = make_mask()
    bm.calibrate(MON)
    small = Image.new("RGB", (160, 100), (255, 255, 255))
    before = small.tobytes()
    out = bm.apply(small)
    check("不改小图", out.tobytes() == before)
    check("标记需要重新标定", bm.seam_fails >= 1)


def test_grab_clean():
    print("[5] 单帧物理隐藏：抓到的必须是没有工具条的画面，且抓完恢复显示")
    bm, win, plate, shown = make_mask()
    img = bm.grab_clean(MON)
    check("抓到图", img is not None)
    check("抓到的就是隐藏时那张（无工具条）",
          img is not None and img.getpixel((BAR[0] + 5, BAR[1] + 5))
          == plate.getpixel((BAR[0] + 5, BAR[1] + 5)))
    check("抓完工具条恢复显示", win.visible)


def test_bad_calibration():
    print("[6] 标定防线：差异区域过大（别的东西在动）→ 判废，不瞎贴")
    plate = base_frame()
    busy = Image.effect_noise((320, 200), 120).convert("RGB")
    bm, win, _p, _s = make_mask(plate=plate, shown=busy)
    ok = bm.calibrate(MON)
    check("标定被判废", not ok, bm.last_error)
    check("covers() 为假", not bm.covers())
    frame = busy.copy()
    before = frame.tobytes()
    check("没标定时 apply 什么都不做", bm.apply(frame).tobytes() == before)


def test_refresh_alias_and_clear():
    print("[7] 兼容：refresh()=calibrate()，clear() 撤销标定")
    bm, win, plate, shown = make_mask()
    check("refresh 返回成功", bm.refresh(MON))
    check("refresh 后 covers", bm.covers())
    bm.clear()
    check("clear 后不再覆盖", not bm.covers())


def test_no_geometry_math():
    print("[8] 源码层面：标定/贴片不再使用窗口绝对坐标")
    src = inspect.getsource(maskmod.BarMask.calibrate)
    check("calibrate 不用 rect_of / GetWindowRect",
          "rect_of" not in src and "GetWindowRect" not in src)
    src_apply = inspect.getsource(maskmod.BarMask.apply)
    check("apply 只用标定测出来的 box",
          "_box" in src_apply and "rect_of" not in src_apply)


def test_wiring():
    print("[9] 接线：录屏/截图都先告诉 mask「这帧是哪块屏」，并走物理隐藏兜底")
    from app.core import capture, recorder
    src = inspect.getsource(recorder.ClipRecorder._run)
    check("录屏按目标屏设置帧空间", "set_frame_monitor(mon)" in src)
    check("开录时按目标屏标定", "_mask_calib_req" in src)
    check("自愈按接缝失败重标定", "seam_fails" in src)
    src_cap = inspect.getsource(capture.CaptureEngine._capture)
    check("截图按目标屏设置帧空间", "set_frame_monitor(mon)" in src_cap)
    check("截图没标定就先标定", "_calibrate(mon)" in src_cap)
    check("截图接缝失败 → 物理隐藏重抓", "_grab_clean(mon)" in src_cap)
    src_clean = inspect.getsource(capture.CaptureEngine._grab_clean)
    check("干净抓屏用阻塞队列连主线程", "_clean_grab_req.emit" in src_clean)
    # v2.10：录屏抓拍换成主功能高级截图——录制线程只发 UI 请求，
    # 冻结帧由 SnapOverlay 用 grab_clean 抓（接线检查挪到主窗口/覆盖层）
    check("录制器已无旧的直拍 _snap_image",
          not hasattr(recorder.ClipRecorder, "_snap_image"))
    src_ui = inspect.getsource(recorder.ClipRecorder._run)
    check("抓拍改为发 snap_ui_requested", "snap_ui_requested.emit" in src_ui)
    src_mw = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "app", "ui", "main_window.py"),
        encoding="utf-8").read()
    check("主窗口录屏抓拍走 grab_clean 冻结帧",
          "grab_clean" in src_mw and "start_recording_snap" in src_mw)


def test_qt_geometry():
    print("[10] 首选路径：用 Qt 几何（屏幕原点 + DPR）换算出帧内物理矩形")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QLabel
    app = QApplication.instance() or QApplication([])
    w = QLabel("bar")
    w.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint)
    w.resize(200, 60)
    w.move(100, 80)
    w.show()
    app.processEvents()
    scr = w.screen()
    dpr = float(w.devicePixelRatioF() or 1.0)
    size = (int(round(scr.geometry().width() * dpr)),
            int(round(scr.geometry().height() * dpr)))
    bm = maskmod.BarMask().bind(w)
    rects = bm._qt_rects(size)
    check("给出了帧内矩形", len(rects) == 1, str(rects))
    if rects:
        x0, y0, x1, y1 = rects[0]
        check("宽度=窗口宽×DPR", abs((x1 - x0) - 200 * dpr) <= 2,
              "%d vs %.1f" % (x1 - x0, 200 * dpr))
        check("位置相对屏幕原点", x0 >= 0 and y0 >= 0, str(rects[0]))
    check("帧尺寸对不上 → 判为不在该屏",
          bm._qt_rects((size[0] + 16, size[1])) == [])

    # 标定走这条路径：抓图器给全黑同尺寸图，位置仍应从 Qt 几何来
    plate = Image.new("RGB", size, (20, 20, 20))
    bm._grab_frame = lambda mon=None: plate.copy()
    check("标定成功（几何路径）", bm.calibrate(None), bm.last_error)
    check("位置来自几何而不是像素差",
          bm._inner[0] <= int(round(100 * dpr)) + 4
          and bm._inner[2] >= int(round(200 * dpr)) - 4, str(bm._inner))
    w.close()


def main():
    test_calibrate()
    test_apply()
    test_seam_reject()
    test_wrong_size()
    test_grab_clean()
    test_bad_calibration()
    test_refresh_alias_and_clear()
    test_no_geometry_math()
    test_wiring()
    test_qt_geometry()
    bad = [n for n, ok in OK if not ok]
    print("\n%d 项，通过 %d，失败 %d" % (len(OK), len(OK) - len(bad), len(bad)))
    if bad:
        print("失败项：")
        for n in bad:
            print("  -", n)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
