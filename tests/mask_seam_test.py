# -*- coding: utf-8 -*-
"""BarMask 接缝校验回归（v2.14，无需真实桌面 / 可 offscreen 运行）。

用户原话："啊，又出现了这种bug，需要处理！"（截图顶部出现一条标定时背后的
草地/便签横带，位置正是顶部居中的录屏计时条）。

根因：旧 `_seam_ok()` 只要**任意一条**接缝对得上就放行。顶部居中的计时条
只有三条边可校验（上边在画面外），旧底片（标定时背后的桌面）偶尔只有一条
边颜色相近，就会被整块贴回来，形成"草地横带"。

钉住的行为：
  1. 3 条边时：仅 1 条匹配 → 拒绝贴旧底片（画面保持原样，不出现横带）；
  2. 3 条边时：2 条及以上匹配 → 允许贴；
  3. 2 条边时：必须全部匹配，错 1 条也拒绝；
  4. 没有任何可校验边（total == 0）→ 拒绝；
  5. `_seam_detail` 记录 (通过边数, 非空边数, 各边均值差)，describe() 带出，
     clear() 复位；
  6. 接缝失败但工具条那块是纯黑块（系统"排除捕获"）→ 仍贴底片（旧例外保留）；
  7. 帧尺寸变化 → 不贴并累计 seam_fails / stale。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image, ImageDraw  # noqa: E402

from app.core.mask import BarMask  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-52s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


BASE = (70, 80, 95)          # 当前桌面（CAST-Designer 一类的灰蓝界面）
OLD = (62, 148, 66)          # 旧底片里的草地
BAR = (226, 82, 42)          # 工具条红块


def build(frame_size=(160, 90), box=(20, 0, 140, 44), inner=(10, 0, 100, 30),
          patch_ring=BASE, frame_ring=BASE, frame_bar=BAR):
    """构造一个已标定的 BarMask + 一帧带工具条的当前画面。

    patch_ring / frame_ring 可以是颜色元组或 callable(ring_name) -> 颜色，
    用来逐边制造"匹配 / 不匹配"。
    """
    w, h = frame_size
    frame = Image.new("RGB", (w, h), BASE)
    patch = Image.new("RGB", (w, h), BASE)

    # 逐边涂色（四条边：top / bottom / left / right）
    x0, y0, x1, y1 = box
    dx, dy, dw, dh = inner
    rings = {
        "top": (x0, y0, x1, y0 + dy),
        "bottom": (x0, y0 + dy + dh, x1, y1),
        "left": (x0, y0 + dy, x0 + dx, y0 + dy + dh),
        "right": (x0 + dx + dw, y0 + dy, x1, y0 + dy + dh),
    }
    pr = patch_ring if callable(patch_ring) else (lambda _n: patch_ring)
    fr = frame_ring if callable(frame_ring) else (lambda _n: frame_ring)
    for name, r in rings.items():
        if r[2] - r[0] < 1 or r[3] - r[1] < 1:
            continue
        ImageDraw.Draw(frame).rectangle(
            (r[0], r[1], r[2] - 1, r[3] - 1), fill=fr(name))
        ImageDraw.Draw(patch).rectangle(
            (r[0], r[1], r[2] - 1, r[3] - 1), fill=pr(name))

    # 工具条区域：patch 里是旧桌面（草地），当前帧里是工具条红块
    ix0, iy0 = x0 + dx, y0 + dy
    ImageDraw.Draw(patch).rectangle(
        (ix0, iy0, ix0 + dw - 1, iy0 + dh - 1), fill=OLD)
    ImageDraw.Draw(frame).rectangle(
        (ix0, iy0, ix0 + dw - 1, iy0 + dh - 1), fill=frame_bar)

    mk = BarMask(pad_x=10, pad_y=10)
    mk._box = box
    mk._inner = inner
    mk._patch = patch.crop(box)
    mk._frame_size = (w, h)
    mk.calibrated = True
    return mk, frame


def main():
    print("== 1. 顶部居中计时条：3 条可校验边（上边在画面外）==")
    box = (20, 0, 140, 44)          # y0=0 → top 边为空
    inner = (10, 0, 100, 30)        # dy=0 → top 边为空
    mk, frame = build(box=box, inner=inner)
    ok = mk._seam_ok(frame)
    check("三条边全匹配 → 放行", ok, "detail=%s" % (mk._seam_detail,))
    check("_seam_detail 记录 3/3", mk._seam_detail[:2] == (3, 3),
          "detail=%s" % (mk._seam_detail,))

    # 复现用户截图：旧底片是草地，当前是 CAST 灰蓝界面；
    # 只有一条边恰好颜色相近（例如右边），旧代码会整块贴回草地横带。
    def frame_ring(name):
        return OLD if name == "right" else (30, 40, 60)

    mk, frame = build(box=box, inner=inner, patch_ring=OLD,
                      frame_ring=frame_ring)
    before = frame.tobytes()
    ok = mk._seam_ok(frame)
    check("仅 1 条边匹配 → 拒绝（旧代码会误贴草地横带）", not ok,
          "detail=%s" % (mk._seam_detail,))
    check("_seam_detail 记录 1/3", mk._seam_detail[:2] == (1, 3),
          "detail=%s" % (mk._seam_detail,))
    mk.apply(frame)
    check("apply 后画面原样不动（不贴旧底片）", frame.tobytes() == before)
    check("apply 累计 seam_fails=1 且标记 stale",
          mk.seam_fails == 1 and mk.stale is True,
          "fails=%d stale=%s" % (mk.seam_fails, mk.stale))

    # 2 条边匹配、1 条不匹配 → 放行（容忍单边轻微变化）
    def frame_ring2(name):
        return (30, 40, 60) if name == "bottom" else OLD

    mk, frame = build(box=box, inner=inner, patch_ring=OLD,
                      frame_ring=frame_ring2)
    ok = mk._seam_ok(frame)
    check("2 条边匹配、1 条不符 → 放行", ok, "detail=%s" % (mk._seam_detail,))
    mk.apply(frame)
    ix0, iy0 = box[0] + inner[0], box[1] + inner[1]
    px = frame.getpixel((ix0 + 5, iy0 + 5))
    check("放行时确实贴了底片", px == OLD, "pixel=%s" % (px,))

    print("\n== 2. 两条可校验边（左右贯通）==")
    box2 = (20, 0, 140, 44)
    inner2 = (10, 0, 100, 44)       # dy=0, dh=44 → top/bottom 都为空
    mk, frame = build(box=box2, inner=inner2)
    check("两条边都匹配 → 放行", mk._seam_ok(frame) and
          mk._seam_detail[:2] == (2, 2), "detail=%s" % (mk._seam_detail,))

    def frame_ring3(name):
        return (30, 40, 60) if name == "left" else OLD

    mk, frame = build(box=box2, inner=inner2, patch_ring=OLD,
                      frame_ring=frame_ring3)
    before = frame.tobytes()
    check("两条边错 1 条 → 拒绝", not mk._seam_ok(frame) and
          mk._seam_detail[:2] == (1, 2), "detail=%s" % (mk._seam_detail,))
    mk.apply(frame)
    check("拒绝后画面原样不动", frame.tobytes() == before)

    print("\n== 3. 没有可校验边 ==")
    mk, frame = build(box=(20, 0, 140, 44), inner=(0, 0, 120, 44))
    check("total == 0 → 拒绝", not mk._seam_ok(frame) and
          mk._seam_detail[:2] == (0, 0), "detail=%s" % (mk._seam_detail,))

    print("\n== 4. 纯黑块例外（系统排除捕获）仍保留 ==")
    mk, frame = build(box=box, inner=inner, patch_ring=OLD,
                      frame_ring=frame_ring, frame_bar=(0, 0, 0))
    before = frame.tobytes()
    mk.apply(frame)
    check("接缝失败但工具条是纯黑块 → 仍贴底片（不留黑块）",
          frame.tobytes() != before and mk.seam_fails == 0,
          "fails=%d" % mk.seam_fails)
    check("贴上去的是底片内容", frame.getpixel((box[0] + inner[0] + 5,
                                                box[1] + inner[1] + 5)) == OLD)

    print("\n== 5. 帧尺寸变化 ==")
    mk, frame = build()
    small = frame.resize((100, 60))
    before = small.tobytes()
    mk.apply(small)
    check("帧尺寸不一致 → 不贴 + stale + 计数",
          small.tobytes() == before and mk.stale and mk.seam_fails == 1)

    print("\n== 6. describe / clear ==")
    mk, frame = build()
    mk._seam_ok(frame)
    d = mk.describe()
    check("describe 带出 seam 字段", "seam" in d and d["seam"][:2] == (3, 3),
          "seam=%s" % (d.get("seam"),))
    mk.clear()
    check("clear 复位 seam 明细",
          mk.describe()["seam"] == (0, 0, []) and not mk.calibrated)

    print("\n%s" % ("MASK SEAM TEST OK" if not FAILS else
                    "FAILED: %s" % FAILS))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
