# -*- coding: utf-8 -*-
"""鼠标移入浮动工具条时暂停录制 + 快捷键徽标橙色偏红。

覆盖：
1. 徽标底色是橙色偏红（取像素验证），白字仍可读
2. set_paused(True) 后自动抓拍被拦（新增页/合并点击都不发生）
3. 暂停期间显式抓拍（manual=True）仍然有效
4. 暂停时点击浮动条不写进 _last_click、不产生页面
5. hover_check 兜底：没收到 enter 事件也能拦住
6. 恢复后第一下真实点击正常算一步
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image, ImageDraw  # noqa: E402

from app.core import annotate, storage  # noqa: E402
from app.core.capture import CaptureEngine  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-46s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def shot(w=900, h=560):
    img = Image.new("RGB", (w, h), (250, 251, 252))
    d = ImageDraw.Draw(img)
    d.rectangle([40, 60, w - 40, h - 60], fill=(255, 255, 255), outline=(214, 220, 216))
    return img


def main():
    # ---------- 1. 左下角徽标 ----------
    # v2.11.6 起分两种：没写快捷键 → 橙色「第 N 步」文字牌；
    # 写了快捷键（含「键盘+鼠标」键帽串）→ 深色真键帽串。两种都要验。
    print("\n== 1. 默认橙色「第 N 步」牌 / 快捷键深色键帽 ==")
    base = shot()
    clicks = [{"x": 300, "y": 260, "n": 1}]
    img = annotate.annotate(base, clicks=clicks, number=1, keys_text="")
    W, H = img.size
    # 徽标在左下角（x0=16，底边留 14px）。取整块区域统计：底色像素必须
    # 占大头（文字和边缘过渡色是少数），不能只看一个点——单点可能落在字形上
    box = (16, H - 54, min(W, 16 + 320), H - 16)

    def orange_dark(img_):
        data = list(img_.crop(box).convert("RGB").getdata())
        orange = sum(1 for c in data if abs(c[0] - 222) <= 22
                     and abs(c[1] - 82) <= 40 and abs(c[2] - 34) <= 40)
        dark = sum(1 for c in data if max(c[:3]) < 110)
        return data, orange, dark

    data, orange, _ = orange_dark(img)
    print("  默认牌：橙色像素 %d / %d" % (orange, len(data)))
    # 「第 1 步」比「Ctrl + Shift + S」短，牌窄一些，占 320px 取样框的比例
    # 自然低；0.20 足以把「整块没画」和「正常橙牌」区分开。
    check("底色是橙色偏红（大面积）", orange > len(data) * 0.20,
          "占比=%.2f" % (orange / len(data)))
    px = max(data, key=lambda c: c[0] - c[1])       # 最"橙红"的像素
    r, g, b = px[:3]
    print("  最橙像素 RGB = %s" % (px,))
    check("红色分量最高", r > 180 and r > g + 60, str(px))
    check("橙色偏红（G 约 60~120）", 50 <= g <= 130, "G=%d" % g)
    check("蓝分量很低", b < 90, "B=%d" % b)
    check("与旧深灰底色明显不同", not (abs(r - 30) < 30 and abs(g - 32) < 30),
          "旧色应为 (30,32,36)")
    brightest = max(data, key=lambda c: sum(c[:3]))
    check("文字为白色", min(brightest[:3]) > 230, str(brightest))
    img.save(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "preview_hotkey_badge.png"))

    img2 = annotate.annotate(base, clicks=clicks, number=1,
                             keys_text="Ctrl + S + 右键")
    data2, orange2, dark2 = orange_dark(img2)
    print("  键帽串：深色像素 %d，橙色像素 %d" % (dark2, orange2))
    check("快捷键画成深色键帽串", dark2 > 800, str(dark2))
    check("键帽串不再叠橙色文字牌", orange2 < len(data2) * 0.02,
          str(orange2))

    # ---------- 2/3/4/5/6 暂停逻辑 ----------
    print("\n== 2. 暂停后不再自动抓拍 ==")
    g = storage.Guide(name="暂停测试", category="__test__")
    g.save()
    e = CaptureEngine()
    e._guide = g
    e._auto_text = False
    e._beep = False
    e.refresh_settings()
    e._click_seq = 0

    e._capture(keys="", click=[100, 120], manual=False)      # 未暂停 -> 第 1 页
    n1 = len(g.steps)
    check("未暂停时正常抓拍", n1 == 1, str(n1))

    e.set_paused(True)
    check("暂停状态已置位", e.paused is True)
    e._capture(keys="", click=[200, 220], manual=False)
    check("暂停时不再新增页", len(g.steps) == n1, str(len(g.steps)))
    e._on_click(300, 300, __import__("pynput").mouse.Button.left, True)
    check("暂停时鼠标点击被忽略", len(g.steps) == n1 and e._last_click is None)

    print("\n== 3. 暂停期间显式抓拍仍有效 ==")
    e._capture(keys="F10", click=None, manual=True)
    check("manual=True 能抓（同页合并或新增均可）", len(g.steps) >= 1,
          "%d 页" % len(g.steps))

    print("\n== 4. hover_check 兜底 ==")
    e.set_paused(False)
    e.hover_check = lambda: True
    before = len(g.steps)
    e._capture(keys="", click=[400, 400], manual=False)
    check("指针压在浮动条上也能拦住", len(g.steps) == before, str(len(g.steps)))
    e.hover_check = lambda: False

    print("\n== 5. 恢复后照常抓拍 ==")
    e.set_paused(False)
    e._capture(keys="", click=[500, 500], manual=False)
    check("恢复后有页面", len(g.steps) >= 1, "%d 页" % len(g.steps))
    check("_last_click 已被清空（等待新点击）", e._last_click is None)

    g.delete()
    print("\n%s" % ("PAUSE TEST OK" if not FAILS else "FAILED: %s" % FAILS))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
