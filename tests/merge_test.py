# -*- coding: utf-8 -*-
"""同页合并 + 点击编号 + 鼠标标识样式 的自动化验证。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw

from app.core import capture as cap
from app.core import diffimg, render, storage
from app.core.annotate import MARKER_STYLES, annotate


def make_shot(kind="A"):
    """造两张"看起来不同"的窗口截图。"""
    img = Image.new("RGB", (1280, 720), (250, 250, 252))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([60, 60, 1220, 660], radius=14, fill=(255, 255, 255),
                        outline=(210, 216, 212), width=3)
    d.rectangle([120, 140, 520, 200], fill=(228, 233, 236))
    d.rectangle([120, 260, 700, 300], fill=(222, 228, 232))
    if kind == "B":
        d.rectangle([120, 360, 900, 520], fill=(60, 130, 200))   # 明显的结构变化
    return img


class FakeShot:
    def __init__(self, img):
        self.size = img.size
        self.rgb = img.tobytes()


class FakeCtx:
    monitors = [{"left": 0, "top": 0, "width": 1280, "height": 720}]

    def __init__(self, img):
        self.img = img

    def grab(self, _mon):
        return FakeShot(self.img)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def new_engine(guide, current_img):
    cap.mss.mss = lambda: FakeCtx(current_img)
    e = cap.CaptureEngine()
    e._guide = guide
    e.running = True
    e._beep = False
    e._merge = True
    e._diff_tol = diffimg.level_value("mid")
    e.marker_opts = {"color": "#e74c3c", "style": "cursor", "size": 72, "custom": ""}
    e.refresh_settings = lambda: None
    e._click_seq = guide.click_count()
    e._page_sig = None
    e._page_row = None
    return e


print("== 1. 画面变化判定 ==")
a, b = make_shot("A"), make_shot("B")
sa, sb = diffimg.signature(a), diffimg.signature(b)
r_aa, _ = diffimg.difference(sa, sa)
r_ab, _ = diffimg.difference(sa, sb)
print("  相同画面差异占比 = %.4f" % r_aa)
print("  不同画面差异占比 = %.4f" % r_ab)
assert diffimg.same_page(sa, sa), "同一画面应判定为同页"
assert not diffimg.same_page(sa, sb), "结构性变化应判定为换页"
# 鼠标移动 / hover 这类细节变化
noisy = a.copy()
ImageDraw.Draw(noisy).rectangle([300, 400, 316, 416], fill=(200, 205, 210))
r_noise, _ = diffimg.difference(sa, diffimg.signature(noisy))
print("  局部小改动差异占比 = %.4f -> 同页=%s" % (r_noise, diffimg.same_page(sa, diffimg.signature(noisy))))
assert diffimg.same_page(sa, diffimg.signature(noisy)), "小范围变化仍应算同页"
print("  变化判定 OK")

print("\n== 2. 录制合并 ==")
g = storage.Guide(name="合并测试", category="测试")
g.save()
e = new_engine(g, a)

e._capture(keys="", click=[200, 180], manual=False)      # 第 1 次点击 -> 新页
assert len(g.steps) == 1, len(g.steps)
s1 = g.steps[0]
print("  第1页：clicks=%s" % [c["n"] for c in s1.clicks])
assert [c["n"] for c in s1.clicks] == [1]
assert os.path.isfile(g.raw_path(s1)), "应保存原始图"

e._capture(keys="", click=[420, 260], manual=False)      # 同页第 2 次点击
e._capture(keys="", click=[640, 300], manual=False)      # 同页第 3 次点击
assert len(g.steps) == 1, "窗口没变化时不应新增页面，实际 %d 页" % len(g.steps)
print("  连续点击后仍是 %d 页，clicks=%s" % (len(g.steps), [c["n"] for c in s1.clicks]))
assert [c["n"] for c in s1.clicks] == [1, 2, 3]

# 换页：画面明显变化
cap.mss.mss = lambda: FakeCtx(b)
e._capture(keys="", click=[700, 420], manual=False)
assert len(g.steps) == 2, len(g.steps)
s2 = g.steps[1]
print("  画面变化后新增第 2 页，clicks=%s" % [c["n"] for c in s2.clicks])
assert [c["n"] for c in s2.clicks] == [1], "新页编号必须从 1 重新开始"

e._capture(keys="", click=[820, 460], manual=False)      # 第 2 页内的第 2 次点击
assert len(g.steps) == 2
assert [c["n"] for c in s2.clicks] == [1, 2], "只在本页内递增"
print("  第 2 页合并后 clicks=%s" % [c["n"] for c in s2.clicks])
print("  合并逻辑 OK")

print("\n== 3. 关闭合并开关 ==")
e._merge = False
e._capture(keys="", click=[900, 500], manual=False)
assert len(g.steps) == 3, len(g.steps)
print("  关闭后每次点击都新增页面：%d 页 OK" % len(g.steps))

print("\n== 4. 删除页面不影响别的页编号 ==")
before = [[c["n"] for c in s.clicks] for s in g.steps[1:]]
g.remove_step(0)                     # 删掉第 1 页（编号 1/2/3）
render.rebake_all(g, e.marker_opts)
nums = [[c["n"] for c in s.clicks] for s in g.steps]
print("  删页后各页编号：%s" % nums)
assert nums == before, (nums, before)
assert nums[0] == [1, 2], nums          # 原第 2 页本来就是 1/2
assert nums[1] == [1], nums             # 原第 3 页本来就是 1

print("\n== 5. 鼠标标识样式 ==")
for style, label in MARKER_STYLES:
    out = annotate(a, clicks=[{"x": 300, "y": 300, "n": 1}], number=1,
                   style=style, size=72, color="#e74c3c", custom="")
    assert out.size == a.size
    print("  %-12s %s OK" % (style, label))
# 自定义图片
custom_png = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_cursor.png")
Image.new("RGBA", (48, 64), (255, 0, 0, 255)).save(custom_png)
out = annotate(a, clicks=[{"x": 300, "y": 300, "n": 9}], number=9,
               style="custom", size=72, custom=custom_png)
assert out.size == a.size
print("  custom(自定义图片) OK")
# 多点击同页
out = annotate(a, clicks=[{"x": 200, "y": 200, "n": 1},
                          {"x": 400, "y": 260, "n": 2},
                          {"x": 600, "y": 320, "n": 3}], number=1, style="cursor")
out.save(os.path.join(os.path.dirname(os.path.abspath(__file__)), "preview_merged.png"))
print("  同页多点编号 OK -> tests/preview_merged.png")

os.remove(custom_png)
g.delete()
print("\nMERGE TEST OK")

print("\n== 6. 继续录制（中间插入）时编号各自从 1 开始 ==")
g2 = storage.Guide(name="插入测试", category="测试")
g2.save()
e2 = new_engine(g2, make_shot("A"))
e2._capture(keys="", click=[100, 100], manual=False)     # 页1 点击1
cap.mss.mss = lambda: FakeCtx(make_shot("B"))
e2._capture(keys="", click=[100, 100], manual=False)     # 页2 点击（本页第1次）
assert [len(s.clicks) for s in g2.steps] == [1, 1]
assert [[c["n"] for c in s.clicks] for s in g2.steps] == [[1], [1]]
e2.insert_index = 1                                      # 插到第 1 页之后
cap.mss.mss = lambda: FakeCtx(make_shot("C"))
e2._capture(keys="", click=[100, 100], manual=False)     # 页1.5 点击
nums = [[c["n"] for c in s.clicks] for s in g2.steps]
print("  插入后各页编号：%s（共 %d 页）" % (nums, len(g2.steps)))
assert len(g2.steps) == 3
assert nums == [[1], [1], [1]], nums
# 插进来的那一页再点一次，应合并到它自己并递增到 2
cap.mss.mss = lambda: FakeCtx(make_shot("C"))
e2._capture(keys="", click=[300, 300], manual=False)
nums2 = [[c["n"] for c in s.clicks] for s in g2.steps]
print("  合并后各页编号：%s" % nums2)
assert nums2[1] == [1, 2], nums2
assert nums2[2] == [1], nums2
g2.delete()
print("  继续录制编号 OK")
