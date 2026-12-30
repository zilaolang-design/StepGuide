# -*- coding: utf-8 -*-
"""GPU 3D 视口白屏补救的回归（CAST-Designer / OpenGL / DirectX 抓屏空白）。

用户 2026-12-30 反馈：新建教程截步骤时，CAST-Designer 的 3D 视口一片白，
只有工具栏/树面板和 1、2、3 点击标识。根因是 mss 走 GDI BitBlt，抓不到
硬件加速的 3D 视口；PrintWindow(..., PW_RENDERFULLCONTENT=2) 能让 DWM
重绘整窗并拿到真实模型（实测绿色/品红铸件模型完整出现）。

这套测试钉住「只在确有空白且 PrintWindow 明显更有内容时才补画面」，
以及 auto / always / off 三档设置，确保普通软件抓屏零副作用。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_gpucap_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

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
    calls = []

    try:
        sg._target_window_in = lambda mon: HIT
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
        cfg.pop("gpu_capture_fix", None)
        storage.save_config(cfg)


def test_wiring():
    print("== 4. 所有抓屏入口都走补救 ==")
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
    print("== 5. 设置页「3D / CAD 画面补救」==")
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
