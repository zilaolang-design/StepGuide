# -*- coding: utf-8 -*-
"""v2.13 设置页 UI 冒烟：控件真的能构造、能写回配置、能选区域。

设置页八个子页在 MainWindow 构造时**一次性全部建好**，所以新增控件只要
有一个运行时错误，整个主窗口就起不来。这套测试直接实例化主窗口并操作
新控件，比只看源码断言更实在。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_v213_ui_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import storage  # noqa: E402
from app.ui import main_window as mw  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-54s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def main():
    app = QApplication.instance() or QApplication([])
    print("[1] 主窗口构造（设置页 8 个子页一次性建好）")
    win = mw.MainWindow()
    app.processEvents()
    check("MainWindow 构造成功", win is not None)
    need = ("chk_clip_zoom", "cb_zoom_depth", "chk_clip_smooth",
            "chk_click_fx", "chk_click_sfx", "chk_click_live",
            "chk_clip_sys", "chk_clip_detail", "lbl_clip_region",
            "lbl_sys_audio")
    check("录屏增强控件齐全", all(hasattr(win, n) for n in need),
          str([n for n in need if not hasattr(win, n)]))
    check("全新配置下全部默认关闭",
          not any(getattr(win, n).isChecked() for n in
                  ("chk_clip_zoom", "chk_clip_smooth", "chk_click_fx",
                   "chk_click_sfx", "chk_click_live", "chk_clip_sys",
                   "chk_clip_detail")))
    check("区域标签默认显示录整屏", "整块屏幕" in win.lbl_clip_region.text(),
          win.lbl_clip_region.text())

    print("[2] 开关写回配置 / 放大倍数钳制")
    win.chk_clip_zoom.setChecked(True)
    app.processEvents()
    check("点击放大写回内存配置", win.cfg.get("clip_zoom") is True)
    check("点击放大落盘",
          storage.load_config().get("clip_zoom") is True)
    win.cb_zoom_depth.setCurrentIndex(win.cb_zoom_depth.findData(2.0))
    app.processEvents()
    check("放大倍数写回 2.0",
          abs(float(win.cfg.get("clip_zoom_depth", 0)) - 2.0) < 1e-6,
          str(win.cfg.get("clip_zoom_depth")))
    win.chk_clip_smooth.setChecked(True)
    win.chk_clip_detail.setChecked(True)
    app.processEvents()
    check("光标平滑 / 细节保持都写回",
          storage.load_config().get("clip_cursor_smooth") is True
          and storage.load_config().get("clip_detail") is True)

    print("[3] 录制范围：选窗口 / 框区域 / 恢复整屏")
    fake_win = (100, 120, 800, 600)
    fake_reg = (200, 240, 640, 480)
    old_w, old_r = mw.pick_window, mw.pick_region
    mw.pick_window = lambda *_a: fake_win
    mw.pick_region = lambda *_a: fake_reg
    try:
        win._on_pick_window()
        app.processEvents()
        check("选窗口把 region 写进 cfg",
              list(win.cfg.get("clip_region") or []) == list(fake_win),
              str(win.cfg.get("clip_region")))
        check("区域标签更新", "800×600" in win.lbl_clip_region.text(),
              win.lbl_clip_region.text())
        win._on_pick_region()
        app.processEvents()
        check("框选区域覆盖上一次",
              list(win.cfg.get("clip_region") or []) == list(fake_reg),
              str(win.cfg.get("clip_region")))
        check("框选后 cfg 落盘",
              list(storage.load_config().get("clip_region") or [])
              == list(fake_reg))
    finally:
        mw.pick_window, mw.pick_region = old_w, old_r
    win._on_clear_region()
    app.processEvents()
    check("恢复整屏会清掉 cfg 里的区域",
          "clip_region" not in storage.load_config())
    check("恢复整屏后标签正确", "整块屏幕" in win.lbl_clip_region.text())

    print("[4] 系统声音可用性提示 / 录制选项对话框联动")
    win.chk_clip_sys.setChecked(True)
    app.processEvents()
    check("系统声音开关给出可用性说明",
          len(win.lbl_sys_audio.text()) > 6, win.lbl_sys_audio.text()[:48])
    check("系统声音写回配置",
          storage.load_config().get("clip_system_audio") is True)
    win.chk_clip_sys.setChecked(False)
    app.processEvents()
    check("关掉后提示清空", win.lbl_sys_audio.text() == "")
    # 设置页是全局默认值来源：对话框初始值应跟随刚才写回的配置
    from app.ui.record_dialog import RecordOptionsDialog
    d = RecordOptionsDialog()
    enh = d.values()["enhance"]
    check("对话框初始值跟随设置页",
          enh["zoom"] is True and enh["smooth"] is True
          and enh["detail"] is True and enh["system_audio"] is False,
          str(enh))
    d.deleteLater()

    win.close()
    print()
    if FAILS:
        print("FAILED %d 项：" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("V2.13 UI SMOKE TEST OK")


if __name__ == "__main__":
    main()
