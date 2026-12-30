# -*- coding: utf-8 -*-
"""GPU 3D 视口白屏补救的回归（CAST-Designer / OpenGL / DirectX 抓屏空白）。

用户 2026-12-30 反馈：新建教程截步骤时，CAST-Designer 的 3D 视口一片白。
第一版用 PrintWindow 让 DWM 重绘整窗能拿到模型，但连续录屏时界面闪屏。
现行实现优先用 DXGI Desktop Duplication 读取 GPU 合成画面，不触发目标窗口
重绘；PrintWindow 只作带全局冷却的最后回退。

这套测试钉住「DXGI 优先、普通画面零开销、回退低频、auto/always/off 三档」。
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_gpucap_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import screen_grab as sg, storage  # noqa: E402

app = QApplication.instance() or QApplication([])

FAILS = []
MON = {"left": 0, "top": 0, "width": 800, "height": 600}
HIT = (12345, (-8, -8, 808, 608), (0, 0, 800, 600))   # (hwnd, rect, overlap)


def check(label, ok, extra=""):
    print("  %-56s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def solid(size, color):
    im = Image.new("RGB", size, color)
    return im


def content(size):
    """带彩色块和灰底的图片：模拟真实 3D 视口（非纯白/纯黑）。"""
    im = Image.new("RGB", size, (130, 140, 170))
    d = ImageDraw.Draw(im)
    d.polygon([(100, 100), (700, 200), (500, 500)], fill=(0, 150, 120))
    d.rectangle((200, 250, 600, 400), fill=(220, 0, 200))
    return im


def test_blank_ratio():
    print("== 1. 空白判定 ==")
    check("纯白算 100% 空白", abs(sg._blank_ratio(solid((200, 200), (255, 255, 255))) - 1.0) < 1e-6)
    check("纯黑算 100% 空白", abs(sg._blank_ratio(solid((200, 200), (0, 0, 0))) - 1.0) < 1e-6)
    check("彩色内容接近 0 空白", sg._blank_ratio(content((200, 200))) < 0.05,
          str(sg._blank_ratio(content((200, 200)))))
    check("纯白 + 彩色混合居中", 0.3 < sg._blank_ratio(_half_blank()) < 0.7,
          str(sg._blank_ratio(_half_blank())))


def _half_blank():
    im = content((200, 200))
    ImageDraw.Draw(im).rectangle((0, 0, 200, 99), fill=(255, 255, 255))
    return im


def test_mode():
    print("== 2. 设置三档解析 ==")
    cfg = storage.load_config()
    for v, want in ((None, "auto"), (True, "auto"), (False, "off"),
                    ("auto", "auto"), ("always", "always"), ("off", "off")):
        if v is None:
            cfg.pop("gpu_capture_fix", None)
        else:
            cfg["gpu_capture_fix"] = v
        storage.save_config(cfg)
        check("gpu_capture_fix=%r → %s" % (v, want), sg._gpu_mode() == want,
              sg._gpu_mode())
    cfg.pop("gpu_capture_fix", None)
    storage.save_config(cfg)


def test_patch(monkeypatch_mode="auto"):
    print("== 3. 补救策略（%s）==" % monkeypatch_mode)
    cfg = storage.load_config()
    cfg["gpu_capture_fix"] = monkeypatch_mode
    storage.save_config(cfg)
    old_target, old_pw = sg._target_window_in, sg._print_window
    old_dxgi = sg._dxgi_grab_rect
    calls = []
    sg._PRINT_WINDOW_LAST = 0.0
    sg._DXGI_NO_GAIN_UNTIL.clear()

    try:
        sg._target_window_in = lambda mon: HIT
        # 本组专测 PrintWindow 回退；DXGI 优先与冷却另有专项测试。
        sg._dxgi_grab_rect = lambda rect: None
        sg._print_window = lambda hwnd: (
            calls.append(hwnd) or (-8, -8, content((808, 608))))

        mss_white = solid((800, 600), (255, 255, 255))
        out = sg._patch_blank_gpu(mss_white, MON)
        patched = sg._blank_ratio(out) < 0.2
        if monkeypatch_mode == "off":
            check("关闭时白屏也不补救", not patched and not calls)
        else:
            check("白屏时补回真实 3D 内容", patched and calls == [12345],
                  "blank=%.3f calls=%s" % (sg._blank_ratio(out), calls))

        # 正常画面：auto 不该去调 PrintWindow；always 仍会重绘
        calls.clear()
        sg._PRINT_WINDOW_LAST = 0.0
        mss_ok = content((800, 600))
        out = sg._patch_blank_gpu(mss_ok, MON)
        if monkeypatch_mode == "auto":
            check("正常画面零开销（不调 PrintWindow）", not calls
                  and sg._blank_ratio(out) < 0.1)
        elif monkeypatch_mode == "always":
            check("强制模式连正常画面也重绘", calls == [12345])

        # PrintWindow 也是空白：绝不能用废帧覆盖
        calls.clear()
        sg._print_window = lambda hwnd: (
            calls.append(hwnd) or (-8, -8, solid((808, 608), (0, 0, 0))))
        out = sg._patch_blank_gpu(solid((800, 600), (255, 255, 255)), MON)
        check("PrintWindow 返回全黑废帧时保持原图",
              sg._blank_ratio(out) > 0.9, str(sg._blank_ratio(out)))

        # PrintWindow 抛异常：静默回退原图
        def boom(hwnd):
            raise RuntimeError("PrintWindow failed")
        sg._print_window = boom
        out = sg._patch_blank_gpu(solid((800, 600), (255, 255, 255)), MON)
        check("PrintWindow 异常时静默回退 mss", sg._blank_ratio(out) > 0.9)
    finally:
        sg._target_window_in, sg._print_window = old_target, old_pw
        sg._dxgi_grab_rect = old_dxgi
        cfg.pop("gpu_capture_fix", None)
        storage.save_config(cfg)


def test_dxgi_priority():
    print("== 4. DXGI 优先（不触发窗口重绘） ==")
    cfg = storage.load_config()
    cfg["gpu_capture_fix"] = "auto"
    storage.save_config(cfg)
    old_target = sg._target_window_in
    old_dxgi = sg._dxgi_grab_rect
    old_pw = sg._print_window
    dxgi_calls, pw_calls = [], []
    sg._DXGI_NO_GAIN_UNTIL.clear()
    try:
        sg._target_window_in = lambda mon: HIT
        sg._dxgi_grab_rect = lambda rect: (
            dxgi_calls.append(rect) or content((800, 600)))
        sg._print_window = lambda hwnd: pw_calls.append(hwnd)

        out = sg._patch_blank_gpu(solid((800, 600), (255, 255, 255)), MON)
        check("空白画面优先走 DXGI", sg._blank_ratio(out) < 0.2
              and dxgi_calls == [(0, 0, 800, 600)])
        check("DXGI 成功时不调用 PrintWindow", not pw_calls)

        # DXGI 成功但与 mss 相同（例如大面积白色 UI）：这不是失败，不能回退重绘。
        pw_calls.clear()
        sg._dxgi_grab_rect = lambda rect: solid((800, 600), (255, 255, 255))
        out = sg._patch_blank_gpu(solid((800, 600), (255, 255, 255)), MON)
        check("DXGI 画面与 mss 相同时不再回退 PrintWindow", not pw_calls
              and sg._blank_ratio(out) > 0.9)

        sg._dxgi_grab_rect = lambda rect: (
            dxgi_calls.append(rect) or content((800, 600)))
        dxgi_calls.clear()
        out = sg._patch_blank_gpu(content((800, 600)), MON)
        check("auto 正常画面不读 DXGI", not dxgi_calls
              and sg._blank_ratio(out) < 0.1)

        cfg["gpu_capture_fix"] = "always"
        storage.save_config(cfg)
        out = sg._patch_blank_gpu(content((800, 600)), MON)
        check("always 正常画面也读 DXGI", dxgi_calls == [(0, 0, 800, 600)]
              and sg._blank_ratio(out) < 0.1)
        check("always 也不会调用 PrintWindow", not pw_calls)

        cfg["gpu_capture_fix"] = "auto"
        storage.save_config(cfg)
        sg._PRINT_WINDOW_LAST = 0.0
        sg._DXGI_NO_GAIN_UNTIL.clear()
        sg._dxgi_grab_rect = lambda rect: None
        sg._print_window = lambda hwnd: (
            pw_calls.append(hwnd) or (-8, -8, content((808, 608))))
        out = sg._patch_blank_gpu(solid((800, 600), (255, 255, 255)), MON)
        check("DXGI 失败才回退 PrintWindow", pw_calls == [12345]
              and sg._blank_ratio(out) < 0.2)
    finally:
        sg._target_window_in, sg._dxgi_grab_rect = old_target, old_dxgi
        sg._print_window = old_pw
        cfg.pop("gpu_capture_fix", None)
        storage.save_config(cfg)


def test_print_cooldown():
    print("== 5. PrintWindow 回退全局冷却 ==")
    old_last = sg._PRINT_WINDOW_LAST
    try:
        sg._PRINT_WINDOW_LAST = 0.0
        check("首次回退允许调用", sg._print_window_allowed())
        check("冷却期内禁止再次重绘", not sg._print_window_allowed())
        sg._PRINT_WINDOW_LAST = time.monotonic() - sg._PRINT_WINDOW_MIN_GAP - 0.1
        check("冷却结束后恢复允许", sg._print_window_allowed())
    finally:
        sg._PRINT_WINDOW_LAST = old_last


def test_dxgi_stitch():
    print("== 6. DXGI 跨屏拼接 ==")
    old_init = sg._dxgi_init
    old_cam = sg._dxgi_camera

    class FakeCam:
        def __init__(self, region, output_idx):
            self.region = region
            self.output_idx = output_idx
            self.is_capturing = True
        def get_latest_frame(self):
            w, h = self.region[2] - self.region[0], self.region[3] - self.region[1]
            color = (255, 0, 0) if self.output_idx == 0 else (0, 0, 255)
            return np.full((h, w, 3), color, dtype=np.uint8)

    state = {"outputs": [
        {"device": 0, "output": 0, "left": 0, "top": 0, "right": 400, "bottom": 300},
        {"device": 0, "output": 1, "left": 400, "top": 0, "right": 800, "bottom": 300},
    ], "cams": {}}
    try:
        sg._dxgi_init = lambda: state
        sg._dxgi_camera = lambda st, info, region: FakeCam(region, info["output"])
        im = sg._dxgi_grab_rect((0, 0, 800, 300))
        check("跨两块 DXGI 输出拼成完整矩形", im is not None and im.size == (800, 300))
        if im is not None:
            check("左屏像素来自第一块输出", im.getpixel((100, 100)) == (255, 0, 0))
            check("右屏像素来自第二块输出", im.getpixel((600, 100)) == (0, 0, 255))
    finally:
        sg._dxgi_init, sg._dxgi_camera = old_init, old_cam


def test_wiring():
    print("== 7. 所有抓屏入口都走补救 ==")
    files = {
        "app/core/capture.py": 2,
        "app/core/recorder.py": 1,
        "app/core/mask.py": 1,
        "app/ui/snap_overlay.py": 1,
    }
    for path, n in files.items():
        src = open(os.path.join(ROOT, path), encoding="utf-8").read()
        check("%s 接入 screen_grab.grab_monitor（%d 处）" % (path, n),
              src.count("screen_grab.grab_monitor(") >= n,
              str(src.count("screen_grab.grab_monitor(")))


def test_settings_ui():
    print("== 8. 设置页「3D / CAD 画面补救」==")
    from app.ui import main_window as mw
    win = mw.MainWindow()
    app.processEvents()
    try:
        check("截图设置页有三档下拉框", hasattr(win, "cb_gpu_fix"))
        check("默认是 auto（自动补救）",
              win.cb_gpu_fix.currentData() == "auto",
              str(win.cb_gpu_fix.currentData()))
        win.cb_gpu_fix.setCurrentIndex(
            win.cb_gpu_fix.findData("always"))
        app.processEvents()
        check("切到强制模式写回配置",
              storage.load_config().get("gpu_capture_fix") == "always")
        win.cb_gpu_fix.setCurrentIndex(win.cb_gpu_fix.findData("auto"))
        app.processEvents()
        check("切回自动写回配置",
              storage.load_config().get("gpu_capture_fix") == "auto")
    finally:
        win.close()
        try:
            ln = getattr(win, "_snap_listener", None)
            if ln:
                ln.stop()
        except Exception:
            pass


def main():
    test_blank_ratio()
    test_mode()
    test_patch("auto")
    test_patch("always")
    test_patch("off")
    test_dxgi_priority()
    test_print_cooldown()
    test_dxgi_stitch()
    test_wiring()
    test_settings_ui()
    print()
    if FAILS:
        print("FAILED %d 项：" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        return 1
    print("GPU CAPTURE TEST OK")
    return 0


if __name__ == "__main__":
    rc = main()
    sys.stdout.flush()
    sys.exit(rc)
