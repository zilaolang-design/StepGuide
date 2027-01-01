# -*- coding: utf-8 -*-
"""StepGuideStudio 优化回归（遮罩锁 / 接缝计算 / DXGI 相机复用 / PrintWindow 资源释放）。

可在项目根目录或 tests/ 目录直接运行：
    .venv\\Scripts\\python.exe tests\\patch_regression_test.py
不依赖真实桌面，不读写用户数据。
"""
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PIL import Image, ImageChops, ImageStat  # noqa: E402

from app.core import mask  # noqa: E402
from app.core import screen_grab  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print("  %-56s %s %s" % (name, "OK" if cond else "FAIL", detail))
    if not cond:
        FAILS.append(name)


# ---------------------------------------------------------------- mask 计算
def test_same_image():
    print("== _same_image ==")
    a = Image.new("RGB", (300, 200), (10, 20, 30))
    check("相同图", mask._same_image(a, a.copy()))
    c = Image.new("RGB", (300, 200), (200, 20, 30))
    check("明显不同", not mask._same_image(a, c))
    # 少量像素变化（< 容差）仍视为相同；大量变化视为不同
    d = a.copy()
    for x in range(0, 300, 50):
        d.putpixel((x, 5), (250, 250, 250))
    check("极少量像素变化仍相同", mask._same_image(a, d))
    e = a.copy()
    for x in range(0, 300):
        for y in range(0, 200, 2):
            e.putpixel((x, y), (250, 250, 250))
    check("大面积变化判为不同", not mask._same_image(a, e))
    # 只有 G/B 通道变化：旧实现只比较 R 通道，新实现必须保持一致
    f = a.copy()
    px = f.load()
    for x in range(300):
        for y in range(200):
            px[x, y] = (10, 250, 250)
    check("仅 G/B 变化（只比 R 通道）仍相同", mask._same_image(a, f))


def _ref_ring(crop, patch, r):
    a = crop.crop(r)
    b = patch.crop(r)
    st = ImageStat.Stat(ImageChops.difference(a, b))
    return sum(st.mean) / max(1, len(st.mean))


def test_ring_diff():
    print("== _ring_diff_mean 与旧 ImageStat 实现一致 ==")
    import random
    rnd = random.Random(7)
    worst = 0.0
    for i in range(12):
        crop = Image.new("RGB", (60, 40))
        patch = Image.new("RGB", (60, 40))
        crop.putdata([tuple(rnd.randrange(256) for _ in range(3)) for _ in range(60 * 40)])
        patch.putdata([tuple(rnd.randrange(256) for _ in range(3)) for _ in range(60 * 40)])
        for r in [(0, 0, 60, 6), (0, 34, 60, 40), (0, 6, 8, 34), (52, 6, 60, 34)]:
            worst = max(worst, abs(_ref_ring(crop, patch, r) - mask._ring_diff_mean(crop, patch, r)))
    check("随机图各边均值差与旧实现一致", worst < 1e-6, "max|diff|=%g" % worst)
    z = Image.new("RGB", (40, 40), (0, 0, 0))
    check("全同接缝差=0", abs(mask._ring_diff_mean(z, z.copy(), (0, 0, 40, 4))) < 1e-9)
    p = Image.new("RGB", (40, 40), (30, 10, 50))
    d = mask._ring_diff_mean(z, p, (0, 0, 40, 4))
    check("接缝差=(30+10+50)/3=30", abs(d - 30.0) < 1e-6, "d=%s" % d)


# ---------------------------------------------------------------- mask 锁
class FakeWin:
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


MON = {"left": 0, "top": 0, "width": 200, "height": 100}


def make_mask():
    mk = mask.BarMask()
    mk.bind(FakeWin())
    mk._screen_size = lambda wins: None
    mk._mss_monitors = lambda: []
    mk._qt_rects = lambda size: [(40, 10, 120, 40)]
    return mk


def calibrated_state(mk):
    mk._box = (30, 0, 130, 50)
    mk._inner = (10, 10, 80, 30)
    mk._patch = Image.new("RGB", (100, 50), (1, 2, 3))
    mk._frame_size = (200, 100)
    mk.calibrated = True


def lock_free_from_other_thread(mk, timeout=1.0):
    got = []

    def probe():
        ok = mk._lock.acquire(timeout=timeout)
        got.append(ok)
        if ok:
            mk._lock.release()

    t = threading.Thread(target=probe)
    t.start()
    t.join(timeout + 2)
    return bool(got and got[0])


def test_lock_not_held_during_calibration():
    print("== calibrate 慢过程不持锁 ==")
    mk = make_mask()
    plate = Image.new("RGB", (200, 100), (9, 9, 9))
    seen = {}

    def slow_grab(mon=None):
        time.sleep(0.05)
        seen["lock_free"] = lock_free_from_other_thread(mk)
        # 录制线程此时 apply：不应被标定阻塞
        t0 = time.perf_counter()
        mk.apply(Image.new("RGB", (200, 100), (9, 9, 9)))
        seen["apply_ms"] = (time.perf_counter() - t0) * 1000
        time.sleep(0.3)
        return plate

    mk._grab_with_hidden = slow_grab
    ok = mk.calibrate(MON)
    check("标定成功", ok and mk.covers(), "err=%s" % mk.last_error)
    check("抓屏期间其他线程能拿到锁", seen.get("lock_free") is True)
    check("标定期间 apply 不被阻塞(<100ms)", seen.get("apply_ms", 1e9) < 100,
          "apply=%.1fms" % seen.get("apply_ms", -1))
    check("标定结果已提交", mk._frame_size == (200, 100) and mk._patch is not None)


def test_clear_during_calibration():
    print("== 标定期间 clear 不被旧结果覆盖 ==")
    mk = make_mask()
    plate = Image.new("RGB", (200, 100), (9, 9, 9))

    def grab_then_clear(mon=None):
        mk.clear()
        return plate

    mk._grab_with_hidden = grab_then_clear
    ok = mk.calibrate(MON)
    check("期间 clear 后标定返回 False", ok is False)
    check("clear 后仍为未标定", not mk.calibrated and mk._patch is None)


def test_newer_calibration_wins():
    print("== 嵌套/更新的一轮标定优先 ==")
    mk = make_mask()
    plate_old = Image.new("RGB", (200, 100), (10, 10, 10))
    plate_new = Image.new("RGB", (200, 100), (200, 200, 200))
    depth = {"n": 0}

    def grab(mon=None):
        depth["n"] += 1
        if depth["n"] == 1:
            # 模拟 processEvents 期间又触发一次标定
            mk._grab_with_hidden = lambda mon=None: plate_new
            inner_ok = mk.calibrate(MON)
            depth["inner_ok"] = inner_ok
            return plate_old
        return plate_new

    mk._grab_with_hidden = grab
    outer_ok = mk.calibrate(MON)
    check("内层标定成功", depth.get("inner_ok") is True)
    check("外层旧结果被丢弃", outer_ok is False)
    px = mk._patch.getpixel((50, 25)) if mk._patch is not None else None
    check("保留内层新底片", px == (200, 200, 200), "px=%s" % (px,))


def test_apply_clear_concurrent():
    print("== apply / clear 并发不抛异常、不死锁 ==")
    mk = make_mask()
    calibrated_state(mk)
    errors = []
    stop = threading.Event()

    def applier():
        try:
            while not stop.is_set():
                mk.apply(Image.new("RGB", (200, 100), (1, 2, 3)))
                mk.scrub(Image.new("RGB", (200, 100), (0, 0, 0)))
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc))

    t = threading.Thread(target=applier)
    t.start()
    try:
        for _ in range(200):
            mk.clear()
            calibrated_state(mk)
    finally:
        stop.set()
        t.join(3)
    check("并发期间无异常", not errors, str(errors[:2]))
    check("并发线程已结束（无死锁）", not t.is_alive())
    mk.clear()
    mk.clear()
    check("clear 后状态复位", not mk.calibrated and mk._patch is None
          and mk.describe()["seam"] == (0, 0, []))


def test_monitor_change_invalidates():
    print("== 换屏使进行中的标定作废 ==")
    mk = make_mask()
    mk.set_frame_monitor({"width": 200, "height": 100})
    plate = Image.new("RGB", (200, 100), (9, 9, 9))

    def grab(mon=None):
        mk.set_frame_monitor({"width": 300, "height": 100})
        return plate

    mk._grab_with_hidden = grab
    ok = mk.calibrate(MON)
    check("标定中外部换屏 → 结果丢弃", ok is False and not mk.calibrated)


# ---------------------------------------------------------------- DXGI
class Camera:
    def __init__(self, region):
        self.region = tuple(region)
        self.is_capturing = False
        self.is_released = False
        self.buffer = None
        self.fail_start = False
        self.starts = []

    def start(self, region=None):
        if self.is_released:
            raise RuntimeError("released")
        if self.is_capturing:
            raise RuntimeError("Capture is already running. Call stop() first.")
        if self.fail_start:
            raise RuntimeError("start failed")
        if region is not None:
            self.region = tuple(region)
        self.is_capturing = True
        self.starts.append(self.region)

    def stop(self):
        self.is_capturing = False
        self.buffer = None

    def release(self):
        self.stop()
        self.is_released = True


class Factory:
    """模拟 dxcam 0.3：同一输出只保留一个未释放实例，create 返回已有实例。"""

    def __init__(self):
        self.created = []
        self.fail_next = False
        self.live = None

    def create(self, region, **kwargs):
        if self.live is not None and not self.live.is_released:
            return self.live
        c = Camera(region)
        c.fail_start = self.fail_next
        self.fail_next = False
        self.created.append(c)
        self.live = c
        return c


def test_dxgi():
    print("== DXGI 相机复用与释放 ==")
    factory = Factory()
    state = {"dxcam": factory, "cams": {}}
    info = {"device": 0, "output": 0}
    a = (0, 0, 800, 600)
    b = (10, 10, 500, 400)

    first = screen_grab._dxgi_camera(state, info, a)
    check("首次创建并启动", first is not None and first.is_capturing and first.region == a)
    first.buffer = "old frame"
    again = screen_grab._dxgi_camera(state, info, a)
    check("相同区域复用且不清空缓冲", again is first and again.buffer == "old frame")
    changed = screen_grab._dxgi_camera(state, info, b)
    check("区域变化复用相机并清除旧帧",
          changed is first and changed.region == b and changed.buffer is None
          and changed.is_capturing and len(factory.created) == 1)
    changed.stop()
    restarted = screen_grab._dxgi_camera(state, info, b)
    check("停止后重新启动", restarted is first and restarted.is_capturing)

    changed.fail_start = True
    failed = screen_grab._dxgi_camera(state, info, a)
    check("切换失败释放相机", failed is None and changed.is_released and not state["cams"])
    recovered = screen_grab._dxgi_camera(state, info, a)
    check("失败后按新区域恢复", recovered is not None and recovered is not changed
          and recovered.region == a and recovered.is_capturing)

    recovered.stop()
    recovered.fail_start = True
    failed = screen_grab._dxgi_camera(state, info, a)
    check("重启失败释放相机", failed is None and recovered.is_released and not state["cams"])

    factory.fail_next = True
    failed = screen_grab._dxgi_camera(state, info, b)
    check("初始启动失败释放相机", failed is None and factory.created[-1].is_released
          and not state["cams"])

    last = screen_grab._dxgi_camera(state, info, a)
    last.release()
    fresh = screen_grab._dxgi_camera(state, info, b)
    check("已释放相机按需重建", fresh is not None and fresh is not last
          and fresh.region == b and fresh.is_capturing)

    # 工厂里还留着别处创建、正在捕获、区域不同的同输出实例：create 返回它
    factory2 = Factory()
    stray = factory2.create(region=a)
    stray.start()
    st2 = {"dxcam": factory2, "cams": {}}
    got = screen_grab._dxgi_camera(st2, info, b)
    check("新建时复用的实例区域不同 → 按请求区域重启",
          got is stray and stray.region == b and stray.is_capturing
          and len(factory2.created) == 1)
    st3 = {"dxcam": factory2, "cams": {}}
    got = screen_grab._dxgi_camera(st3, info, b)
    check("新建时复用的实例已在捕获且区域相同 → 不再 start",
          got is stray and stray.is_capturing and not stray.is_released)


# ---------------------------------------------------------------- PrintWindow
class FakeGdi:
    def __init__(self, fail=None):
        self.fail = fail or set()
        self.calls = []

    def CreateCompatibleDC(self, hdc):
        self.calls.append("CreateCompatibleDC")
        return 0 if "dc" in self.fail else 11

    def CreateCompatibleBitmap(self, hdc, w, h):
        self.calls.append("CreateCompatibleBitmap")
        return 0 if "bmp" in self.fail else 22

    def SelectObject(self, hdc, obj):
        self.calls.append(("SelectObject", obj))
        if obj == 22 and "select" in self.fail:
            raise OSError("select failed")
        return 33

    def DeleteObject(self, obj):
        self.calls.append(("DeleteObject", obj))
        if "delobj" in self.fail:
            raise OSError("delete failed")
        return 1

    def DeleteDC(self, hdc):
        self.calls.append(("DeleteDC", hdc))
        return 1

    def GetDIBits(self, *a):
        return 0


class FakeUser:
    def __init__(self, pw=True):
        self.pw = pw
        self.released = []

    def GetDC(self, hwnd):
        return 1

    def ReleaseDC(self, hwnd, hdc):
        self.released.append(hdc)
        return 1

    def PrintWindow(self, hwnd, hdc, flags):
        return self.pw


def test_print_window_cleanup():
    print("== PrintWindow GDI 资源释放 ==")
    if os.name != "nt" and not hasattr(screen_grab, "_gdi32"):
        print("  （非 Windows：注入假的 GDI 接口）")
    saved = {k: getattr(screen_grab, k, None) for k in ("_gdi32", "_user32", "_rect_of")}
    try:
        screen_grab._rect_of = lambda hwnd: (0, 0, 400, 300)

        def run(fail=None, pw=True):
            g, u = FakeGdi(fail), FakeUser(pw)
            screen_grab._gdi32, screen_grab._user32 = g, u
            out = screen_grab._print_window(123)
            return out, g.calls, u.released

        out, calls, rel = run(pw=False)
        check("PrintWindow 失败 → None，位图/DC 均释放",
              out is None and ("DeleteObject", 22) in calls and ("DeleteDC", 11) in calls
              and rel == [1], str(calls))
        out, calls, rel = run(fail={"bmp"})
        check("创建位图失败 → 释放已建 DC",
              out is None and ("DeleteDC", 11) in calls and rel == [1], str(calls))
        out, calls, rel = run(fail={"dc"})
        check("创建 DC 失败 → 不误删，释放屏幕 DC",
              out is None and not any(isinstance(c, tuple) and c[0] == "DeleteDC" for c in calls)
              and rel == [1], str(calls))
        out, calls, rel = run(fail={"select"})
        check("SelectObject 抛异常 → 位图和 DC 仍释放",
              out is None and ("DeleteObject", 22) in calls and ("DeleteDC", 11) in calls
              and rel == [1], str(calls))
        out, calls, rel = run(fail={"delobj"}, pw=False)
        check("DeleteObject 抛异常 → DC 仍释放",
              ("DeleteDC", 11) in calls and rel == [1], str(calls))
        out, calls, rel = run(pw=True)
        check("GetDIBits 失败路径也释放", ("DeleteObject", 22) in calls
              and ("DeleteDC", 11) in calls and rel == [1], str(calls))
    finally:
        for k, v in saved.items():
            if v is None:
                if hasattr(screen_grab, k):
                    delattr(screen_grab, k)
            else:
                setattr(screen_grab, k, v)


def test_no_gain_cache():
    print("== DXGI 无收益缓存淘汰 ==")
    import inspect
    src = inspect.getsource(screen_grab._patch_blank_gpu)
    check("不再整表清空", "_DXGI_NO_GAIN_UNTIL.clear()" not in src)


def main():
    test_same_image()
    test_ring_diff()
    test_lock_not_held_during_calibration()
    test_clear_during_calibration()
    test_newer_calibration_wins()
    test_apply_clear_concurrent()
    test_monitor_change_invalidates()
    test_dxgi()
    test_print_window_cleanup()
    test_no_gain_cache()
    print("")
    print("PATCH REGRESSION OK" if not FAILS else "FAILED: %s" % FAILS)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
