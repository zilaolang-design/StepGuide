# -*- coding: utf-8 -*-
"""v2.13 窗口 / 区域录制回归。

关键防线：
  * 抓屏矩形宽高必须是偶数（x264 yuv420p 会拒奇数，整段录屏作废）；
  * region 必须夹在虚拟桌面内，不能裁出黑边；
  * 没有设置区域时，录制线程必须原样走旧的「录哪块屏」路径；
  * 录制选项对话框新增的字段不能破坏旧调用方。
"""
import inspect
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_region_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.core import recorder, winregion  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-54s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def test_normalize():
    print("[1] 抓屏矩形规范化 / 偶数 / 边界")
    b = (0, 0, 1920, 1080)
    cases = [
        ((100, 100, 800, 600), (100, 100, 800, 600)),
        ((101, 101, 801, 601), (100, 100, 800, 600)),
        ([10, 20, 640, 480], (10, 20, 640, 480)),
        ({"left": 30, "top": 40, "width": 600, "height": 400},
         (30, 40, 600, 400)),
        ({"left": 30, "top": 40, "right": 630, "bottom": 440},
         (30, 40, 600, 400)),
    ]
    for raw, want in cases:
        got = winregion.normalize_region(raw, bounds=b)
        check("normalize(%r)" % (raw,), got == want, str(got))
    check("None → None", winregion.normalize_region(None, bounds=b) is None)
    for bad in ([], (1, 2, 3), (0, 0, -10, 200), (0, 0, 10, 10),
                "abc", (0, 0, 0, 0)):
        check("非法/过小矩形被拒 %r" % (bad,),
              winregion.normalize_region(bad, bounds=b) is None)
    r = winregion.normalize_region((1800, 1000, 800, 600), bounds=b)
    check("越界自动夹回虚拟桌面", r is not None
          and r[0] + r[2] <= b[2] and r[1] + r[3] <= b[3], str(r))
    check("夹回后仍是偶数", r is not None and r[2] % 2 == 0
          and r[3] % 2 == 0)
    check("负虚拟原点也能处理",
          winregion.normalize_region((-1900, -20, 800, 600),
                                     bounds=(-1920, -100, 1920, 1080))
          is not None)


def test_cfg_and_physical():
    print("[2] 配置读取 / Qt 逻辑坐标 → 物理像素")
    check("旧配置没有 clip_region → None",
          winregion.region_from_cfg(None) is None
          and winregion.region_from_cfg([]) is None)
    r = winregion.region_from_cfg([100, 100, 800, 600])
    check("JSON list 能还原成矩形", r == (100, 100, 800, 600), str(r))
    check("非法配置返回 None",
          winregion.region_from_cfg({"left": 1}) is None)
    b = (0, 0, 1920, 1080)
    check("dpr=1 原样",
          winregion.qt_rect_to_physical((100, 100, 800, 600), 1.0,
                                        virt=b[:2]) == (100, 100, 800, 600))
    big = (0, 0, 3840, 2160)
    check("dpr=2 翻倍",
          winregion.qt_rect_to_physical((100, 100, 800, 600), 2.0,
                                        virt=b[:2], bounds=big)
          == (200, 200, 1600, 1200),
          str(winregion.qt_rect_to_physical((100, 100, 800, 600), 2.0,
                                            virt=b[:2], bounds=big)))
    left = (-1920, -100, 1920, 1080)
    check("副屏在左侧时负原点不被钳成 0",
          winregion.qt_rect_to_physical((10, 10, 400, 300), 1.0,
                                        virt=(-1920, -100), bounds=left)
          == (-1910, -90, 400, 300),
          str(winregion.qt_rect_to_physical((10, 10, 400, 300), 1.0,
                                            virt=(-1920, -100),
                                            bounds=left)))
    check("逻辑原点偏移与虚拟原点抵消",
          winregion.qt_rect_to_physical((210, 110, 400, 300), 1.0,
                                        virt=(-1920, -100),
                                        logical_origin=(-1920, -100),
                                        bounds=left)
          == (210, 110, 400, 300))
    check("异常 dpr 回落到 1",
          winregion.qt_rect_to_physical((10, 10, 400, 300), 99.0,
                                        virt=b[:2]) == (10, 10, 400, 300))
    vb = winregion.virtual_bounds()
    check("虚拟桌面边界格式正确",
          len(vb) == 4 and vb[2] > vb[0] and vb[3] > vb[1], str(vb))


def test_win32():
    print("[3] Win32 窗口枚举（缺环境也不许崩）")
    wins = winregion.list_windows()
    check("返回 list", isinstance(wins, list), "%d 个" % len(wins))
    ok = True
    for w in wins:
        ok = ok and all(k in w for k in ("hwnd", "title", "rect",
                                         "width", "height"))
        ok = ok and w["width"] >= winregion.MIN_W \
            and w["height"] >= winregion.MIN_H
    check("每项字段与尺寸合法", ok)
    check("无效 hwnd 返回 None", winregion.window_region(0) is None)
    check("纯数学部分不依赖 Windows",
          winregion.normalize_region((0, 0, 640, 480),
                                     bounds=(0, 0, 1920, 1080))
          == (0, 0, 640, 480))


def test_recorder_wiring():
    print("[4] recorder：region 换矩形 / 默认走旧路径 / 遮罩安全")
    src = inspect.getsource(recorder)
    check("顶层导入 winregion", "from . import winregion" in src)
    check("start() 支持 region 与 region_clear",
          "region=None" in src and "region_clear=False" in src)
    check("没给 region 才读全局 clip_region",
          'cfg.get("clip_region")' in src
          and "if self._region is None and not self._region_clear:" in src)
    check("region 直接替换抓屏 mon",
          'mon = {"left": mon_l, "top": mon_t,' in src)
    check("宽高走 _even（H.264 偶数要求）",
          "rect_w, rect_h = _even(int(reg[2])), _even(int(reg[3]))" in src)
    check("光标可见范围改用 rect_w / rect_h",
          "0 <= rx < rect_w and 0 <= ry < rect_h" in src)
    check("区域模式下停用遮罩（避免贴错位黑块）",
          "mk0 = None if region_mode else" in src
          and "mk = None if region_mode else" in src)
    check("旧的 _pick_monitor / _check_page / 偶数保险都在",
          all(t in src for t in ("_pick_monitor(sctx.monitors",
                                 "self._check_page(img, mon",
                                 "if img.width % 2 or img.height % 2")))


def test_dialog():
    print("[5] 录制选项对话框：新字段 + 旧字段不丢")
    from PySide6.QtWidgets import QApplication
    from app.ui import record_dialog as rd

    app = QApplication.instance() or QApplication([])
    d = rd.RecordOptionsDialog(monitors=[{"index": 0, "label": "全部屏幕"}])
    v = d.values()
    check("旧字段齐全",
          all(k in v for k in ("fmt", "secs", "audio", "monitor")))
    check("新字段默认 None / False",
          v["region"] is None and v["region_clear"] is False, str(v))
    d._clear_scope()
    check("恢复全屏 → region_clear=True", d.values()["region_clear"] is True)
    # 打桩窗口/区域选择，避免 offscreen 下真的弹覆盖层
    fake = (100, 200, 800, 600)
    old_win, old_reg = rd.pick_window, rd.pick_region
    rd.pick_window = lambda: fake
    rd.pick_region = lambda: fake
    try:
        d.cb_scope.blockSignals(True)
        d.cb_scope.setCurrentIndex(0)
        d.cb_scope.blockSignals(False)
        d._on_scope()
        check("切回「跟随设置」清掉区域", d.values()["region"] is None)
        d.cb_scope.setCurrentIndex(2)
        check("选窗口后 region 生效", d.values()["region"] == fake,
              str(d.values()["region"]))
        d.cb_scope.setCurrentIndex(0)
        d.cb_scope.setCurrentIndex(3)
        check("框选区域后 region 生效", d.values()["region"] == fake)
    finally:
        rd.pick_window, rd.pick_region = old_win, old_reg
    check("区域说明标签已更新", "录制区域" in d.lb_scope.text(),
          d.lb_scope.text())
    d.deleteLater()
    _ = app


def test_settings_wiring():
    print("[6] 设置页 / 编辑器接线")
    from PySide6.QtWidgets import QApplication
    from app.ui import region_picker
    from app.ui import main_window as mw
    from app.ui import editor as ed

    _app = QApplication.instance() or QApplication([])
    s = inspect.getsource(mw)
    check("设置页有全部新开关",
          all(t in s for t in ("chk_clip_zoom", "cb_zoom_depth",
                               "chk_clip_smooth", "chk_click_fx",
                               "chk_click_sfx", "chk_clip_sys",
                               "chk_clip_detail", "lbl_clip_region")))
    check("设置页区域按钮接了 pick_window / pick_region",
          "pick_window(self)" in s and "pick_region()" in s)
    check("设置页有 cfg 写回回调",
          all(t in s for t in ("_on_clip_zoom_cfg", "_on_clip_zoom_depth_cfg",
                               "_on_pick_window", "_on_clear_region",
                               "_refresh_clip_region_label")))
    e = inspect.getsource(ed)
    check("编辑器把单次 region 传给 recorder",
          'region=getattr(self, "_clip_region", None)' in e
          and "region_clear=bool(getattr(" in e)
    check("区域模式下跳过遮罩标定",
          "range(0 if region_mode else 2)" in e)
    check("选择覆盖层可导入",
          hasattr(region_picker, "RegionPicker")
          and hasattr(region_picker, "WindowPickerDialog")
          and hasattr(region_picker, "pick_region"))
    rp = region_picker.RegionPicker()
    check("RegionPicker 可构造且初始 value=None", rp.value is None)
    rp.deleteLater()


def main():
    for fn in (test_normalize, test_cfg_and_physical, test_win32,
               test_recorder_wiring, test_dialog, test_settings_wiring):
        fn()
    print()
    if FAILS:
        print("FAILED %d 项：" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("WINDOW / REGION RECORD TEST OK")


if __name__ == "__main__":
    main()
