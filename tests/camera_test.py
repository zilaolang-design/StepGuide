# -*- coding: utf-8 -*-
"""v2.13 点击自动放大 + 光标轨迹平滑的量化回归。

重点钉住三件最容易错的事：
  1. 默认关闭时输出帧必须和原图**逐像素相同**（旧功能一个不丢）；
  2. zoom 之后光标 / 点击环的坐标必须经 _View.rel 反算，否则光标会飘；
  3. crop 宽高必须偶数、输出尺寸必须恒定（x264 yuv420p 会拒奇数）。
"""
import inspect
import math
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_camera_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image  # noqa: E402

from app.core import camera, cursor, recorder  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-54s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def sample():
    """白底 + 中心 20×20 红块 + 一些细线（模拟界面小字）。"""
    im = Image.new("RGB", (400, 300), (250, 250, 250))
    for x in range(190, 210):
        for y in range(140, 160):
            im.putpixel((x, y), (230, 40, 40))
    for x in range(0, 400, 7):
        im.putpixel((x, 20), (20, 20, 20))
    return im


def red_count(im):
    raw = im.tobytes()
    return sum(1 for i in range(0, len(raw), 3)
               if raw[i] > 180 and raw[i + 1] < 100 and raw[i + 2] < 100)


def settle(cam, t_end, cursor=(200, 150), t0=0.0, n=26):
    """从 t0 匀速推进到 t_end，让 zoom / center 收敛。"""
    for i in range(1, n + 1):
        cam.step(t0 + (t_end - t0) * i / float(n), cursor)


def test_config():
    print("[1] 放大倍数范围的唯一来源")
    check("最小 1.10 / 最大 2.40", camera.MIN_DEPTH == 1.10
          and camera.MAX_DEPTH == 2.40)
    cases = [(1.5, 1.5), (0.5, 1.10), (9.0, 2.40),
             (None, 1.50), ("abc", 1.50), (float("nan"), 1.50)]
    for raw, want in cases:
        got = camera.clamp_depth(raw)
        check("clamp_depth(%r) → %.2f" % (raw, want),
              abs(got - want) < 1e-6, "%.2f" % got)


def test_segments():
    print("[2] 点击分组 / 开场保持全景 / 合并连续操作")
    cam = camera.ClickCamera((400, 300), depth=1.6, head=1.2)
    check("开场 1.2s 内的点击不推近", not cam.add_click(0.5, 200, 150))
    check("1.2s 之后才建立段", cam.add_click(1.5, 100, 100)
          and len(cam.segments) == 1, str(len(cam.segments)))
    s0 = cam.segments[0]
    check("段尾 = 点击 + hold", abs(s0["t1"] - (1.5 + cam.hold)) < 1e-6)
    cam.add_click(1.9, 300, 220)
    check("间隔 < gap 的两次点击合并", len(cam.segments) == 1)
    check("合并后中心取包围盒中心",
          abs(cam.segments[0]["cx"] - 200) < 1e-6
          and abs(cam.segments[0]["cy"] - 160) < 1e-6,
          str((cam.segments[0]["cx"], cam.segments[0]["cy"])))
    cam.add_click(9.0, 50, 50)
    check("间隔大的点击另起一段", len(cam.segments) == 2)
    check("点击计数正确", cam.clicks == 3, str(cam.clicks))


def test_zoom_curve():
    print("[3] zoom 曲线：全景 → 缓动推近 → 保持 → 缓动拉回")
    cam = camera.ClickCamera((400, 300), depth=2.0, head=0.0,
                             hold=1.25, fade_in=0.34, fade_out=0.52)
    cam.add_click(1.0, 200, 150)
    _, seg = cam._target(0.5)
    check("点击前保持全景", seg is None and abs(cam._target(0.5)[0] - 1.0) < 1e-9)
    z_half = cam._target(1.17)[0]
    z_mid = cam._target(1.70)[0]
    z_out = cam._target(2.20)[0]
    check("推近中点介于 1 和 depth 之间", 1.0 < z_half < 2.0, "%.3f" % z_half)
    check("hold 内达到满倍率", abs(z_mid - 2.0) < 1e-9, "%.3f" % z_mid)
    check("拉回过程中倍率下降", 1.0 < z_out < 2.0, "%.3f" % z_out)
    check("段结束后回到全景", abs(cam._target(2.30)[0] - 1.0) < 1e-9)
    cam2 = camera.ClickCamera((400, 300), depth=2.0, head=0.0)
    cam2.add_click(1.0, 200, 150)
    last = 1.0
    ok = True
    for i in range(1, 70):
        t = 1.0 + i * 0.02
        z, _cx, _cy = cam2.step(t, (200, 150))
        ok = ok and 0.99 <= z <= 2.01 and math.isfinite(z)
        if i < 40:
            ok = ok and z >= last - 0.02       # 推近阶段单调不回落
        last = z
    check("逐帧 zoom 连续、有界、推近不抖", ok, "last=%.3f" % last)
    check("段结束后回到 1.0", abs(last - 1.0) < 0.02, "%.3f" % last)


def test_process_identity():
    print("[4] 默认关闭 / 无点击：逐像素零改动")
    src = sample()
    cam_off = camera.ClickCamera(src.size, enabled=False)
    out, view = cam_off.process(src, 0.5, (200, 150))
    check("关闭时返回原图对象", out is src)
    check("关闭时 View 是 identity", not view.active and view.z == 1.0)
    check("关闭时像素完全相同", out.tobytes() == src.tobytes())
    cam = camera.ClickCamera(src.size, depth=1.8)
    out2, view2 = cam.process(src, 0.2, (200, 150))
    check("开场全景不做任何重采样", out2 is src and not view2.active)
    check("identity.rel 等价于 x/k",
          view.rel(180, 90, 0.5) == (360.0, 180.0))
    check("identity.visible 按帧范围判断",
          view.visible(399, 299) and not view.visible(400, 10))


def test_process_zoom():
    print("[5] 推近：画面真放大 / 尺寸恒定 / 偶数 crop")
    src = sample()
    cam = camera.ClickCamera(src.size, depth=1.8, head=0.0, hold=1.6,
                             follow=0.0)
    cam.add_click(0.10, 200, 150)
    settle(cam, 0.75, (200, 150), t0=0.10)
    out, view = cam.process(src, 0.78, (200, 150))
    check("输出尺寸与输入完全一致", out.size == src.size, str(out.size))
    check("镜头已激活", view.active and view.z > 1.3, "z=%.3f" % view.z)
    check("crop 宽高都是偶数",
          view.cw % 2 == 0 and view.ch % 2 == 0,
          "%d×%d" % (view.cw, view.ch))
    check("crop 起点是偶数",
          view.x0 % 2 == 0 and view.y0 % 2 == 0,
          "%d,%d" % (view.x0, view.y0))
    check("crop 不越界",
          0 <= view.x0 and view.x0 + view.cw <= src.width
          and 0 <= view.y0 and view.y0 + view.ch <= src.height)
    n0, n1 = red_count(src), red_count(out)
    check("红块确实被放大（红像素变多）", n1 > n0 * 1.5,
          "%d → %d" % (n0, n1))
    edge_ok, edge_info = test_edge_click()
    check("靠边点击也不会裁出黑边", edge_ok, edge_info)


def test_edge_click():
    src = sample()
    cam = camera.ClickCamera(src.size, depth=2.0, head=0.0, hold=2.0,
                             follow=0.0)
    cam.add_click(0.10, 5, 5)
    settle(cam, 0.80, (5, 5), t0=0.10)
    out, view = cam.process(src, 0.82, (5, 5))
    ok = (out.size == src.size and view.x0 == 0 and view.y0 == 0
          and view.x0 + view.cw <= src.width
          and view.y0 + view.ch <= src.height)
    return ok, "%d,%d %d×%d" % (view.x0, view.y0, view.cw, view.ch)


def test_view_mapping():
    print("[6] _View.rel：光标 / 点击环坐标必须跟着镜头走")
    src = sample()
    cam = camera.ClickCamera(src.size, depth=2.0, head=0.0, hold=2.0,
                             fade_in=0.05, fade_out=0.05, follow=0.0)
    cam.add_click(0.10, 200, 150)
    settle(cam, 0.60, (200, 150), t0=0.10)
    _out, view = cam.process(src, 0.63, (200, 150))
    for fx, fy in ((200, 150), (260, 190), (view.x0, view.y0)):
        for k in (1.0, 0.5, 0.8):
            rx, ry = view.rel(fx, fy, k)
            gotx, goty = rx * k, ry * k
            wantx, wanty = (fx - view.x0) * view.z, (fy - view.y0) * view.z
            check("rel(%.0f,%.0f,k=%.1f) 落点精确" % (fx, fy, k),
                  abs(gotx - wantx) < 1e-6 and abs(goty - wanty) < 1e-6,
                  "%.1f,%.1f" % (gotx, goty))
    check("视口内的点 visible", view.visible(200, 150))
    check("视口外的点 invisible", not view.visible(0, 0))
    # 端到端：compose 在映射后的坐标附近确实画出了东西
    rx, ry = view.rel(200, 150, 1.0)
    frame = cursor.compose(Image.new("RGB", src.size, (255, 255, 255)),
                           (rx, ry), size=28, scale=1.0,
                           spot_color="", clicks=None)
    hit = 0
    for yy in range(max(0, int(ry) - 3), min(frame.height, int(ry) + 34)):
        for xx in range(max(0, int(rx) - 3), min(frame.width, int(rx) + 34)):
            r, g, b = frame.getpixel((xx, yy))
            if r < 100 and g < 100 and b < 100:
                hit += 1
    check("compose 后光标画在镜头换算后的位置", hit > 20, "%d px" % hit)
    check("compose 返回 RGB 帧", frame.mode == "RGB")


def test_smoother():
    print("[7] 光标平滑：慢速去抖 / 快速跟得上 / 瞬移不拖尾")
    s = camera.CursorSmoother()
    check("首帧原样返回", s.update(100, 100, 0.0) == (100.0, 100.0))
    x, y = s.update(104, 100, 0.08)
    check("慢速小抖动被平滑", 100 < x < 104, "x=%.2f" % x)
    for i in range(1, 12):
        x, y = s.update(100 + i * 60, 100, 0.08 + i * 0.08)
    check("快速移动跟得上（误差 < 40px）",
          abs(x - (100 + 11 * 60)) < 40, "x=%.1f" % x)
    x, y = s.update(0, 0, 1.10)
    check("超过 snap 的瞬移直接跟上", abs(x) < 1e-6 and abs(y) < 1e-6)
    s.reset()
    check("reset 后重新初始化", s.update(300, 200, 2.0) == (300.0, 200.0))
    # 静止时光标要收敛，不能一直飘
    s2 = camera.CursorSmoother()
    s2.update(0, 0, 0.0)
    px = 0.0
    for i in range(1, 20):
        px, _py = s2.update(100, 100, i * 0.08)
    check("静止目标下收敛", abs(px - 100) < 1.0, "x=%.3f" % px)


def test_recorder_wiring():
    print("[8] recorder 接线：默认关闭、旧链路保留")
    src = inspect.getsource(recorder)
    check("顶层导入 camera（不在子线程里 import）",
          "from . import camera as camera_mod" in src)
    check("默认读 clip_zoom 且关闭",
          'cfg.get("clip_zoom", False)' in src)
    check("默认读 clip_cursor_smooth 且关闭",
          'cfg.get("clip_cursor_smooth", False)' in src)
    check("镜头在 _shrink 之后、compose 之前",
          src.index("cam.process") > src.index("img, k = _shrink")
          and src.index("cam.process") < src.index("cursor_mod.compose"))
    check("光标坐标经 view.rel 换算",
          "view.rel(frame_cur[0]" in src and "view.rel((x - mon_l)" in src)
    check("视口外不画光标", "view.visible(frame_cur[0]" in src)
    check("旧的 _shrink / compose / 键帽链路全在",
          all(t in src for t in ("img, k = _shrink(img, max_w)",
                                 "cursor_mod.compose(", "keycap.compose(",
                                 "self._check_page(img, mon")))
    check("start() 可显式覆盖开关与区域",
          all(t in src for t in ("zoom=None", "cursor_smooth=None",
                                 "region=None", "self._region = region")))


def main():
    for fn in (test_config, test_segments, test_zoom_curve,
               test_process_identity, test_process_zoom, test_view_mapping,
               test_smoother, test_recorder_wiring):
        fn()
    print()
    if FAILS:
        print("FAILED %d 项：" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("CAMERA / CURSOR SMOOTH TEST OK")


if __name__ == "__main__":
    main()
