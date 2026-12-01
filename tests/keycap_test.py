# -*- coding: utf-8 -*-
"""快捷键键帽渲染测试（录屏时把按下的组合键画进画面）。

跑法：.venv/Scripts/python.exe tests/keycap_test.py
全部通过打印 "ALL OK"。
"""
import os
import sys

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import keycap  # noqa: E402

OK = 0
FAIL = 0


def ok(cond, name, extra=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("  ok   %s%s" % (name, ("  ← " + str(extra)) if extra != "" else ""))
    else:
        FAIL += 1
        print("  FAIL %s%s" % (name, ("  ← " + str(extra)) if extra != "" else ""))


class FakeKey:
    """模拟 pynput 的 KeyCode（没有 pynput 时也能测）。"""

    def __init__(self, char=None, name=None, vk=None):
        self.char, self.name, self.vk = char, name, vk


def main():
    print("=" * 66)
    print("快捷键键帽 测试")
    print("=" * 66)

    # ---------- 1. 按键名 ----------
    print("\n[1] 按键名")
    ok(keycap.label(FakeKey(char="s")) == "S", "小写字母转大写", keycap.label(FakeKey(char="s")))
    ok(keycap.label(FakeKey(char="1")) == "1", "数字原样")
    ok(keycap.label(FakeKey(name="space")) == "Space", "Space")
    ok(keycap.label(FakeKey(name="enter")) == "Enter", "Enter")
    ok(keycap.label(FakeKey(name="f5")) == "F5", "功能键 F5")
    ok(keycap.label(FakeKey(name="shift")) == "Shift", "shift → Shift")
    ok(keycap.label(FakeKey(vk=190)) == "Key190", "未知键兜底", keycap.label(FakeKey(vk=190)))

    # ---------- 2. 组合键 ----------
    print("\n[2] 组合键拼接")
    ok(keycap.combo({"Ctrl"}, "S") == "Ctrl + S", "Ctrl + S")
    ok(keycap.combo({"Shift", "Ctrl"}, "S") == "Ctrl + Shift + S",
       "顺序固定（不随按下顺序抖）")
    ok(keycap.combo({"Win", "Alt", "Shift", "Ctrl"}, "S") == "Ctrl + Alt + Shift + Win + S",
       "四键全上")
    ok(keycap.combo({"Ctrl"}, "Ctrl") == "Ctrl", "主键本身是修饰键时只显示一次")
    ok(keycap.combo(set(), "Esc") == "Esc", "无修饰键")
    ok(keycap.is_modifier("Ctrl") and not keycap.is_modifier("S"), "修饰键判定")

    # ---------- 3. 显示时长 / 淡出 / 去重 ----------
    print("\n[3] 行整理（淡出、去重、条数上限）")
    now = 1000.0
    ok(keycap.rows_of([], now=now) == [], "没有按键就不画")
    rows = keycap.rows_of([(now, "Ctrl + S")], now=now + 0.1)
    ok(len(rows) == 1 and abs(rows[0][1] - 1.0) < 0.01, "刚按下时不透明", rows[0][1] if rows else None)
    mid = keycap.rows_of([(now, "Ctrl + S")], now=now + keycap.HOLD - keycap.FADE / 2)
    ok(len(mid) == 1 and 0.3 < mid[0][1] < 0.7, "淡出区间透明度居中", mid[0][1] if mid else None)
    ok(keycap.rows_of([(now, "Ctrl + S")], now=now + keycap.HOLD + 0.1) == [],
       "超过显示时长就消失")
    dup = keycap.rows_of([(now, "Ctrl + S"), (now + 0.4, "Ctrl + S")], now=now + 0.5)
    ok(len(dup) == 1, "同样的组合键只显示一条", len(dup))
    many = [(now + i * 0.01, "Ctrl + %d" % i) for i in range(6)]
    ok(len(keycap.rows_of(many, now=now + 0.1)) == keycap.MAX_ROWS,
       "最多显示 %d 条" % keycap.MAX_ROWS)
    rev = keycap.rows_of([(now, "A"), (now + 0.5, "B")], now=now + 0.6)
    ok(len(rev) == 2, "两条都在")

    # ---------- 4. 尺寸 ----------
    print("\n[4] 尺寸随字号与缩放比")
    small = keycap._row("Ctrl + S", 20)
    big = keycap._row("Ctrl + S", 34)
    ok(big.width > small.width and big.height > small.height,
       "字号大 → 键帽大", "%dx%d vs %dx%d" % (small.width, small.height,
                                             big.width, big.height))
    r1 = keycap.rows_of([(now, "Ctrl + S")], now=now + 0.1, size=26, scale=1.0)
    r2 = keycap.rows_of([(now, "Ctrl + S")], now=now + 0.1, size=26, scale=0.5)
    ok(r2[0][0].width < r1[0][0].width, "录屏缩过分辨率时键帽同比缩小",
       "%d vs %d" % (r2[0][0].width, r1[0][0].width))
    one = keycap._row("F5", 26)
    two = keycap._row("Ctrl + F5", 26)
    ok(two.width > one.width, "多一个键帽就更宽", "%d > %d" % (two.width, one.width))

    # ---------- 5. 贴到画面 ----------
    print("\n[5] 合成到帧上")
    frame = Image.new("RGB", (640, 360), (255, 255, 255))
    same = keycap.compose(frame, [], now=now)
    ok(same is frame, "没有按键时原样返回（不额外拷贝）")
    out = keycap.compose(frame, [(now, "Ctrl + S")], now=now + 0.1, size=26)
    ok(out.size == frame.size, "尺寸不变")
    dark = sum(1 for p in out.getdata() if p[0] < 200)
    ok(dark > 200, "画面上多了键帽像素", dark)
    # 左下角应该变，右上角不该变
    bl = out.crop((0, out.height - 70, 200, out.height))
    tr = out.crop((out.width - 200, 0, out.width, 70))
    ok(sum(1 for p in bl.getdata() if p[0] < 200) > 100, "键帽落在左下角")
    ok(sum(1 for p in tr.getdata() if p[0] < 200) == 0, "右上角没被碰")
    out2 = keycap.compose(frame, [(now, "Ctrl + S")], now=now + 0.1, size=26,
                          corner="tr")
    tr2 = out2.crop((out2.width - 200, 0, out2.width, 70))
    ok(sum(1 for p in tr2.getdata() if p[0] < 200) > 100, "corner=tr 时落在右上角")

    # ---------- 6. 缓存不炸 ----------
    print("\n[6] 缓存")
    for i in range(keycap.MAX_CACHE + 10):
        keycap._chip("K%d" % i, 18)
    ok(True, "连续生成 %d 个键帽不报错" % (keycap.MAX_CACHE + 10))

    print("\n" + "=" * 66)
    print("通过 %d 项，失败 %d 项" % (OK, FAIL))
    if FAIL == 0:
        print("ALL OK")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
