# -*- coding: utf-8 -*-
"""点击编号规则：**每页各自从 1 开始，不继承前页**。

1. 录制三页，每页的第一个点击都是 1
2. 同一页里多点：1、2、3… 只在本页内递增
3. 新建/插入页面：新页从 1 开始，旧页编号不变
4. 删除/重排页面：其它页编号原样不动
5. 老数据（全教程连续 1..M）load 时自动迁移成每页 1..k，并重烘焙成片图
6. renumber_clicks 幂等、clicks_need_fix 判定正确
"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_num_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402

from app.core import render, storage  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-46s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def shot(path, tone=0, w=900, h=520):
    """tone 不同 → 画面指纹不同，用来模拟"换页"。"""
    img = Image.new("RGB", (w, h), (246 - tone % 40, 248, 247))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w, 40], fill=(46, 174, 106))
    d.rectangle([30, 60, w - 30, h - 30], fill=(255, 255, 255),
                outline=(214, 220, 216), width=2)
    d.rectangle([60 + tone * 7, 90, 300 + tone * 7, 200], fill=(230 - tone % 30, 236, 234))
    img.save(path)


def main():
    print("\n== 1. Guide 层规则 ==")
    g = storage.Guide(name="编号规则", category="__test__")
    g.save()
    g.steps = [
        storage.Step(idx=1, image="a.png"),
        storage.Step(idx=2, image="b.png"),
        storage.Step(idx=3, image="c.png"),
    ]
    # 模拟老数据：全教程连续 1、2、3
    g.steps[0].clicks = [{"x": 10, "y": 10, "n": 1}]
    g.steps[1].clicks = [{"x": 20, "y": 20, "n": 2}]
    g.steps[2].clicks = [{"x": 30, "y": 30, "n": 3}]
    check("老数据确实需要修", g.clicks_need_fix() is True)
    changed = g.renumber_clicks()
    check("renumber 返回有变化", changed is True)
    check("每页都从 1 开始",
          [[c["n"] for c in s.clicks] for s in g.steps] == [[1], [1], [1]],
          str([[c["n"] for c in s.clicks] for s in g.steps]))
    check("再跑一次没变化（幂等）", g.renumber_clicks() is False)
    check("修好后 need_fix 为假", g.clicks_need_fix() is False)
    g.steps[1].clicks = [{"x": 1, "y": 1, "n": 1}, {"x": 2, "y": 2, "n": 5}]
    g.renumber_clicks()
    check("页内多点按 1..k 排",
          [c["n"] for c in g.steps[1].clicks] == [1, 2],
          str([c["n"] for c in g.steps[1].clicks]))
    g.delete()

    print("\n== 2. 录制三页：每页第一个编号都是 1 ==")
    import app.core.capture as cap

    class FakeShot:
        def __init__(self, img):
            self.size = img.size
            self.rgb = img.convert("RGB").tobytes()

    class FakeCtx:
        def __init__(self, img):
            self.img = img
            self.monitors = [{"left": 0, "top": 0,
                              "width": img.width, "height": img.height}]

        def grab(self, _mon):
            return FakeShot(self.img)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    g2 = storage.Guide(name="录制编号", category="__test__")
    g2.save()
    p0 = os.path.join(g2.steps_dir, "_src.png")
    shot(p0, 0)
    img0 = Image.open(p0)
    cap.mss.mss = lambda: FakeCtx(img0)

    eng = cap.CaptureEngine()
    eng._guide = g2
    eng.running = True
    # 手工构造的引擎没走 start()/refresh_settings()，这些字段要自己补
    eng.refresh_settings = lambda: None   # 避免读真实配置把 _beep 又打开
    eng._beep = False                     # 测试时别响铃
    eng._paused = False
    eng._merge = True
    eng._diff_tol = 0.004
    eng.insert_index = None
    eng.marker_opts = render.marker_options({"marker_color": "#e74c3c"})
    eng._page_sig = None
    eng._page_row = None

    eng._capture(keys="", click=[100, 100], manual=True)
    eng._capture(keys="", click=[200, 120], manual=True)     # 同页第 2 下
    eng._capture(keys="", click=[300, 140], manual=True)     # 同页第 3 下
    nums = [[c["n"] for c in s.clicks] for s in g2.steps]
    check("第 1 页编号 1,2,3", nums == [[1, 2, 3]], str(nums))

    # 换画面 → 新页
    p1 = os.path.join(g2.steps_dir, "_src2.png")
    shot(p1, 12)
    cap.mss.mss = lambda: FakeCtx(Image.open(p1))
    eng._capture(keys="", click=[120, 160], manual=True)
    nums = [[c["n"] for c in s.clicks] for s in g2.steps]
    check("新页从 1 开始（不是 4）", nums == [[1, 2, 3], [1]], str(nums))

    p2 = os.path.join(g2.steps_dir, "_src3.png")
    shot(p2, 24)
    cap.mss.mss = lambda: FakeCtx(Image.open(p2))
    eng._capture(keys="", click=[140, 180], manual=True)
    eng._capture(keys="", click=[160, 200], manual=True)
    nums = [[c["n"] for c in s.clicks] for s in g2.steps]
    check("第 3 页 1,2", nums == [[1, 2, 3], [1], [1, 2]], str(nums))

    print("\n== 3. 插入 / 删除 / 重排都不影响别的页 ==")
    before = [[c["n"] for c in s.clicks] for s in g2.steps]
    g2.insert_step(1, storage.Step(idx=2, image="x.png", title="步骤 2"))
    after = [[c["n"] for c in s.clicks] for s in g2.steps]
    check("插入空白页不改动其它页编号",
          after == [before[0], [], before[1], before[2]], str(after))
    g2.remove_step(1)
    check("删掉后回到原样",
          [[c["n"] for c in s.clicks] for s in g2.steps] == before)
    g2.reorder([2, 0, 1])
    nums = [[c["n"] for c in s.clicks] for s in g2.steps]
    check("重排后各页编号跟着自己的页面走",
          nums == [before[2], before[0], before[1]], str(nums))
    check("重排后每页仍从 1 开始", all(r and r[0] == 1 for r in nums), str(nums))

    print("\n== 4. 老教程 load 时自动迁移 ==")
    g3 = storage.Guide(name="老教程", category="__test__")
    g3.save()
    for i in (1, 2, 3):
        n = "step_%03d.png" % i
        raw = "raw_%03d.png" % i
        shot(os.path.join(g3.steps_dir, n), i * 9)
        shot(os.path.join(g3.steps_dir, raw), i * 9)
        g3.add_step(storage.Step(idx=i, image=n, raw=raw, title="步骤 %d" % i,
                                 canvas={"w": 900, "h": 520, "bg": "#ffffff"},
                                 shot_box=[0, 0, 900, 520],
                                 clicks=[{"x": 200 + i * 40, "y": 200, "n": i}]))
    g3.save()
    render.rebake_all(g3)            # 先烘焙成"全教程连续"的样子
    imgs_before = [open(g3.image_path(s), "rb").read() for s in g3.steps]
    check("迁移前 guide.json 里是 1,2,3",
          [[c["n"] for c in s.clicks] for s in g3.steps] == [[1], [2], [3]])

    g4 = storage.Guide.load(g3.guid)
    check("load 后每页都是 1",
          [[c["n"] for c in s.clicks] for s in g4.steps] == [[1], [1], [1]],
          str([[c["n"] for c in s.clicks] for s in g4.steps]))
    with open(os.path.join(g3.dir, "guide.json"), encoding="utf-8") as f:
        disk = json.load(f)
    check("迁移已写回磁盘",
          [[c["n"] for c in s["clicks"]] for s in disk["steps"]] == [[1], [1], [1]],
          str([[c["n"] for c in s["clicks"]] for s in disk["steps"]]))
    imgs_after = [open(g3.image_path(s), "rb").read() for s in g4.steps]
    check("成片图已重新烘焙（第 2、3 页变了）",
          imgs_after[1] != imgs_before[1] and imgs_after[2] != imgs_before[2])
    # 再次 load 不应再改动文件
    m1 = [os.path.getmtime(g3.image_path(s)) for s in g3.steps]
    storage.Guide.load(g3.guid)
    m2 = [os.path.getmtime(g3.image_path(s)) for s in g3.steps]
    check("第二次 load 不再重复烘焙", m1 == m2)

    g2.delete()
    g3.delete()
    print("\n%s" % ("CLICK NUMBER TEST OK" if not FAILS else "FAILED: %s" % FAILS))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
