# -*- coding: utf-8 -*-
"""多显示器 / 投屏录屏测试。

用户诉求：接了投屏（第二块屏 4K）时要能选"录哪一块"。这里验证：
  1. list_monitors 能列出 全部屏幕 + 每块单屏；
  2. _pick_monitor 越界能退回全部屏幕；
  3. 录屏真的按 monitor 参数抓那块屏（输出分辨率/比例对得上）；
  4. 抓拍图裁到同一块屏（否则多屏时步骤图跟视频对不上）；
  5. _shrink 快速降采样：宽度、比例、缩放比都对。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_TMP = os.path.join(os.environ.get("TEMP", "."), "stepguide_montest")
os.makedirs(_TMP, exist_ok=True)
os.environ["HOME"] = _TMP
os.environ["USERPROFILE"] = _TMP

from PySide6.QtWidgets import QApplication                    # noqa: E402
from PIL import Image                                         # noqa: E402

from app.core import recorder, storage, media                 # noqa: E402

APP = QApplication.instance() or QApplication([])
OK = []


def check(name, cond, extra=""):
    OK.append((name, bool(cond), extra))
    print(("  OK   " if cond else "  FAIL ") + name + ("  " + extra if extra else ""))


def pump(sec=0.05):
    end = time.time() + sec
    while time.time() < end:
        APP.processEvents()
        time.sleep(0.01)


def test_list():
    print("[1] 显示器枚举")
    mons = recorder.list_monitors()
    check("至少 1 项", len(mons) >= 1, "n=%d" % len(mons))
    if not mons:
        return []
    check("第 0 项是全部屏幕", mons[0]["index"] == 0 and mons[0]["virtual"])
    check("包含宽高", all(m["width"] > 0 and m["height"] > 0 for m in mons))
    labels = [m["label"] for m in mons]
    check("第 0 项标签含「全部屏幕」", "全部屏幕" in labels[0], labels[0])
    for m in mons[1:]:
        check("显示器标签带尺寸", "×" in m["label"], m["label"])
    return mons


def test_pick(mons):
    print("[2] 序号越界兜底")
    m1 = recorder._pick_monitor(mons, 1)
    check("index=1 取到第 1 项", m1 is mons[1])
    m99 = recorder._pick_monitor(mons, 99)
    check("index=99 退回全部屏幕", m99 is mons[0])
    mneg = recorder._pick_monitor(mons, -5)
    check("负数退回全部屏幕", mneg is mons[0])
    mbad = recorder._pick_monitor(mons, "abc")
    check("非法值退回全部屏幕", mbad is mons[0])


def test_crop():
    print("[3] 抓拍图裁到录屏那块屏")
    full = Image.new("RGB", (400, 200), (10, 10, 10))
    # 第二块屏在 (200,0) 200x200
    sub = recorder._crop_to_monitor(full, {"left": 200, "top": 0,
                                          "width": 200, "height": 200})
    check("裁出子区域尺寸", sub.size == (200, 200), str(sub.size))
    # 全部屏幕（0,0 覆盖整图）→ 原样返回
    same = recorder._crop_to_monitor(full, {"left": 0, "top": 0,
                                           "width": 400, "height": 200})
    check("全屏时原样返回", same.size == (400, 200))
    # 几何超出画面 → 原样返回（不能裁出黑边）
    out = recorder._crop_to_monitor(full, {"left": 0, "top": 0,
                                          "width": 1920, "height": 1080})
    check("几何对不上时原样返回", out.size == (400, 200))
    check("None 图安全", recorder._crop_to_monitor(None, {"width": 10}) is None)

    # 副屏在主屏左侧：虚拟桌面原点为负，屏幕坐标 left=-1920
    # grab_clean 抓的合并图以虚拟原点为 (0,0)，裁剪必须减掉原点偏移，
    # 否则校验不过会原样返回整张合并图（用户看到"抓拍又是合并屏"）
    virt = {"left": -1920, "top": 0, "width": 3840, "height": 1080}
    # 合并图里：左半张 = 屏幕 x∈[-1920,0) 的那块（负原点屏），右半张 = 屏幕 x∈[0,1920)
    big = Image.new("RGB", (3840, 1080), (30, 30, 30))
    big.paste((200, 200, 200), (0, 0, 1920, 1080))       # 左半张染亮
    left_mon = {"left": -1920, "top": 0, "width": 1920, "height": 1080}
    a = recorder._crop_to_monitor(big, left_mon, virt)
    check("负原点：左屏裁出 1920×1080", a.size == (1920, 1080), str(a.size))
    check("负原点：左屏取到左半张", a.getpixel((10, 10))[0] > 150,
          str(a.getpixel((10, 10))))
    b = recorder._crop_to_monitor(big, {"left": 0, "top": 0,
                                       "width": 1920, "height": 1080}, virt)
    check("负原点：右屏取到右半张", b.size == (1920, 1080)
          and b.getpixel((10, 10))[0] < 100, str(b.getpixel((10, 10))))
    # 不传 virt 时保持老行为（单屏 / 原点为 0）
    d = recorder._crop_to_monitor(big, {"left": 0, "top": 0,
                                       "width": 1920, "height": 1080})
    check("不传 virt 时按原点 0 处理", d.size == (1920, 1080))

    # 混合 DPI 上下排列：合并图 3748×2520，两屏各自 1920×1080 / 2560×1440
    # （本机真实几何）——按包围盒等比映射后必须能裁出下面那块屏
    merged = Image.new("RGB", (3748, 2520), (40, 40, 40))
    mons = [{"left": 0, "top": 0, "width": 1920, "height": 1080},
            {"left": 0, "top": 1080, "width": 2560, "height": 1440}]
    virt0 = {"left": 0, "top": 0, "width": 3748, "height": 2520}
    e = recorder._crop_to_monitor(merged, mons[1], virt0, mons)
    check("合并图等比映射：下面那块屏", e.size != merged.size and e.height == 1440,
          str(e.size))
    f = recorder._crop_to_monitor(merged, mons[0], virt0, mons)
    check("合并图等比映射：上面那块屏", f.size != merged.size, str(f.size))


def test_shrink():
    print("[4] 快速降采样 _shrink")
    img = Image.new("RGB", (3840, 2160), (80, 80, 80))
    out, k = recorder._shrink(img, 1600)
    check("宽度命中上限", out.width == 1600, "w=%d" % out.width)
    check("比例保持 16:9", out.height == 900, "h=%d" % out.height)
    check("缩放比正确", abs(k - 1600 / 3840.0) < 1e-6, "k=%.3f" % k)
    # 小图不放大
    small = Image.new("RGB", (800, 600), (0, 0, 0))
    out2, k2 = recorder._shrink(small, 1600)
    check("小图不放大", out2.size == (800, 600) and k2 == 1.0)
    # 非整数倍：3840 → 1920 恰好 2 倍 reduce；1920 → 1600 走 BILINEAR
    out3, _ = recorder._shrink(img, 1920)
    check("4K→1920 整数倍路径", out3.size == (1920, 1080), str(out3.size))


def test_record_monitor(mons):
    print("[5] 按指定显示器录屏（真抓屏）")
    if len(mons) < 2:
        print("  跳过：只有一块屏")
        return
    target = mons[-1]              # 用最后一块（通常是投屏/外接屏）
    g = storage.Guide(name="montest")
    g.save()
    rec = recorder.ClipRecorder()
    info = {}
    rec.finished.connect(lambda i: info.update(i))
    rec.failed.connect(lambda m: info.update({"failed": m}))
    rec.start(g, 1.6, 8, "mp4", audio=False, monitor=target["index"])
    t0 = time.time()
    while rec.running and time.time() - t0 < 25:
        pump(0.02)
    for _ in range(40):
        pump(0.01)
    name = info.get("video", "")
    check("录出了视频", bool(name), info.get("failed") or name)
    if not name:
        return
    path = os.path.join(g.clips_dir, name)
    p = media.probe_video(path)
    ratio_src = target["width"] / float(target["height"])
    ratio_out = p["w"] / float(p["h"])
    check("输出比例与所选屏一致", abs(ratio_src - ratio_out) < 0.02,
          "%.3f vs %.3f" % (ratio_src, ratio_out))
    # 录制时长应接近真实时长（掉帧要补帧，不能快进）
    check("时长接近真实 1.6s", p["seconds"] >= 1.0,
          "%.1fs" % p["seconds"])
    # 抓拍对齐所选屏：v2.10 起由 SnapOverlay(grabber=grab_clean) 负责，
    # 真桌面链路见 tests/snap_monitor_e2e.py


def test_grab_fullscreen_monitor():
    print("[6] 截图也按所选屏抓（cap_monitor，-1 跟随录屏）")
    from app.core import capture
    mons = recorder.list_monitors()
    if len(mons) < 2:
        print("  跳过：只有一块屏")
        return
    # 显式指定第 2 块屏
    img = capture.grab_fullscreen(monitor=mons[-1]["index"])
    check("指定屏尺寸一致", img.size == (mons[-1]["width"], mons[-1]["height"]),
          "%s vs %dx%d" % (img.size, mons[-1]["width"], mons[-1]["height"]))
    # cap_monitor 生效
    cfg = storage.load_config()
    cfg["cap_monitor"] = mons[1]["index"]
    cfg["clip_monitor"] = mons[-1]["index"]
    storage.save_config(cfg)
    img1 = capture.grab_fullscreen()
    check("cap_monitor 指向屏 1", img1.size == (mons[1]["width"], mons[1]["height"]),
          "%s vs %dx%d" % (img1.size, mons[1]["width"], mons[1]["height"]))
    # cap_monitor=-1 → 跟随 clip_monitor（录哪块截哪块）
    cfg["cap_monitor"] = -1
    storage.save_config(cfg)
    img2 = capture.grab_fullscreen()
    check("-1 跟随录屏设置", img2.size == (mons[-1]["width"], mons[-1]["height"]),
          "%s vs %dx%d" % (img2.size, mons[-1]["width"], mons[-1]["height"]))


def test_snap_target():
    print("[7] 抓拍对齐所选屏（v2.10 起冻结帧由主功能覆盖层用 grab_clean 抓）")
    import inspect
    from app.core import mask as mask_mod
    src = inspect.getsource(recorder.ClipRecorder._run)
    check("录制线程只发抓拍 UI 请求", "snap_ui_requested.emit" in src)
    check("已无旧的直拍 _snap_image",
          not hasattr(recorder.ClipRecorder, "_snap_image"))
    src3 = inspect.getsource(mask_mod.BarMask.grab_clean)
    check("grab_clean 支持指定显示器", "def grab_clean(self, mon=None)" in src3)
    check("grab_clean 按 mon 抓屏", "_grab_with_hidden(mon)" in src3)
    src4 = inspect.getsource(mask_mod.BarMask._grab_frame)
    check("抓帧按 mon 取块", "mon if mon else" in src4)
    ov_src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "app", "ui", "snap_overlay.py"),
        encoding="utf-8").read()
    check("覆盖层支持 grabber 注入（grab_clean 冻结帧）",
          "grabber" in ov_src and "grabber(mon)" in ov_src)


def main():
    mons = test_list()
    if mons:
        test_pick(mons)
    test_crop()
    test_shrink()
    test_snap_target()
    try:
        test_record_monitor(mons)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        check("录屏测试未抛异常", False, str(exc))
    try:
        test_grab_fullscreen_monitor()
    except Exception as exc:
        import traceback
        traceback.print_exc()
        check("截图选屏测试未抛异常", False, str(exc))

    bad = [n for n, ok, _ in OK if not ok]
    print("\n%d 项，通过 %d，失败 %d" % (len(OK), len(OK) - len(bad), len(bad)))
    if bad:
        print("失败项：")
        for n in bad:
            print("  -", n)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
