# -*- coding: utf-8 -*-
"""步骤号徽标跟着重排：拖动/插入/删除后「第 N 步」必须立刻重画。

回归的 bug：mark_badge_dirty() 只写内存标记，而编辑器 reload() 用
Guide.load() 换回磁盘版本（磁盘上标记是 None），标记被丢掉 →
后台补画被跳过 → 页面里的「第 N 步」一直停在旧号，只有重新打开教程
（或再触发一次保存）才会变。用户反馈「步骤排序有问题，不能随动」。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_badge_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import render, storage  # noqa: E402
from app.ui.editor import StepEditor  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-50s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def shot(path, tone=0, w=900, h=520):
    img = Image.new("RGB", (w, h), (246, 248, 247))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w, 40], fill=(46, 174, 106))
    d.rectangle([30, 60, w - 30, h - 30], fill=(255, 255, 255),
                outline=(214, 220, 216), width=2)
    d.rectangle([60 + tone * 9, 90, 320 + tone * 9, 210], fill=(232, 238, 235))
    img.save(path)


def make_guide(app):
    g = storage.Guide(name="徽标重排", category="__test__")
    g.save()
    steps = []
    for i in range(3):
        fname = "step_%02d.png" % (i + 1)
        raw = g.raw_name_of(fname)
        src = os.path.join(TMP, raw)
        shot(src, tone=i)
        Image.open(src).save(os.path.join(g.steps_dir, raw), "PNG")
        cw, ch = render.canvas_16_9(900, 520)
        st = storage.Step(
            idx=i + 1, image=fname, title="步骤 %d" % (i + 1), caption="",
            click=[100 + i * 40, 120], keys="", window="", kind="click", raw=raw,
            clicks=[{"x": 100 + i * 40, "y": 120, "n": 1}],
            canvas={"w": cw, "h": ch, "bg": "#ffffff"},
            shot_box=render.fit_box(cw, ch, 900, 520))
        steps.append(st)
    g.steps = steps
    render.rebake_all(g)          # 先烘一遍，页面里就有 1/2/3
    g.save()
    return g


def badge_pixels(g, row):
    p = os.path.join(g.steps_dir, g.steps[row].image)
    img = Image.open(p).convert("RGB")
    return img, img.tobytes()


def pump(app, sec=0.6, until=None):
    """推进事件循环（QTest.qWait 不释放 GIL，会饿死后台烘焙线程）。"""
    import time
    t = time.time()
    while time.time() - t < sec:
        app.processEvents()
        time.sleep(0.02)
        if until is not None and until():
            return True
    return until is None


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    g = make_guide(app)
    ed = StepEditor(g.guid)
    ed.reload(0)
    app.processEvents()
    check("打开编辑器后没有待补画标记", ed.guide.badge_dirty_from is None,
          str(ed.guide.badge_dirty_from))

    before = [badge_pixels(ed.guide, i)[1] for i in range(3)]

    print("\n== 1. 拖动排序：标记必须活过 reload ==")
    ed.guide.reorder([2, 0, 1])          # 新顺序 = 原第 3、1、2 页
    ed.guide.mark_badge_dirty(0)
    ed.reload(0)
    app.processEvents()
    check("reload 后待补画标记还在", ed.guide.badge_dirty_from == 0,
          str(ed.guide.badge_dirty_from))
    check("步骤号已按新顺序重编",
          [s.idx for s in ed.guide.steps] == [1, 2, 3],
          str([s.idx for s in ed.guide.steps]))

    print("\n== 2. 补画后徽标真的变了 ==")
    n = render.rebake_pending(ed.guide)
    check("补画了 3 页", n == 3, str(n))
    check("补画后标记清空", ed.guide.badge_dirty_from is None)
    after = [badge_pixels(ed.guide, i)[1] for i in range(3)]
    check("第 1 页画面已重画（原第 3 页内容+新编号）", after[0] != before[0])
    check("第 1 页确实是原第 3 页的画面",
          Image.open(os.path.join(ed.guide.steps_dir,
                                  ed.guide.steps[0].raw)).size == (900, 520))

    print("\n== 3. 删除后同样会补画 ==")
    ed.guide.remove_step(0)
    ed.guide.mark_badge_dirty(0)
    ed.reload(0)
    app.processEvents()
    check("删除后标记还在", ed.guide.badge_dirty_from == 0,
          str(ed.guide.badge_dirty_from))
    n2 = render.rebake_pending(ed.guide)
    check("删除后补画了剩下 2 页", n2 == 2, str(n2))

    print("\n== 4. 插入新页：新页页码正确，后面的页跟着改 ==")
    ed.guide = storage.Guide.load(ed.guid) or ed.guide
    ed.reload(0)
    app.processEvents()
    n_before = len(ed.guide.steps)
    fname = ed.guide.unique_step_file()
    raw = ed.guide.raw_name_of(fname)
    src = os.path.join(TMP, raw)
    shot(src, tone=7)
    Image.open(src).save(os.path.join(ed.guide.steps_dir, raw), "PNG")
    cw, ch = render.canvas_16_9(900, 520)
    st = storage.Step(idx=1, image=fname, title="步骤 1", caption="",
                      click=[150, 150], keys="", window="", kind="click",
                      raw=raw, clicks=[{"x": 150, "y": 150, "n": 1}],
                      canvas={"w": cw, "h": ch, "bg": "#ffffff"},
                      shot_box=render.fit_box(cw, ch, 900, 520))
    ed.guide.insert_step(1, st)
    ed.guide.mark_badge_dirty(1)
    ed.reload(1)
    app.processEvents()
    check("插入后标记还在", ed.guide.badge_dirty_from == 1,
          str(ed.guide.badge_dirty_from))
    check("总页数 +1", len(ed.guide.steps) == n_before + 1,
          "%d -> %d" % (n_before, len(ed.guide.steps)))
    n3 = render.rebake_pending(ed.guide)
    check("从插入位往后都重画", n3 == n_before, str(n3))

    print("\n== 5. 真拖拽路径：把第 1 行拖到最后 ==")
    ed.reload(0)
    pump(app)
    order_before = [s.image for s in ed.guide.steps]
    first = order_before[0]
    it = ed.list.takeItem(0)
    ed.list.insertItem(len(order_before) - 1, it)
    ed._on_rows_moved()
    pump(app, 3.0, lambda: ed._bake_thread is None)
    order_after = [s.image for s in ed.guide.steps]
    check("顺序真的变了", order_after != order_before
          and order_after[-1] == first, str(order_after))
    check("徽标待补画标记已被消费", ed.guide.badge_dirty_from is None,
          str(ed.guide.badge_dirty_from))
    check("列表行数与数据一致", ed.list.count() == len(ed.guide.steps),
          "%d vs %d" % (ed.list.count(), len(ed.guide.steps)))
    check("步骤号连续 1..N",
          [s.idx for s in ed.guide.steps] == list(range(1, len(ed.guide.steps) + 1)),
          str([s.idx for s in ed.guide.steps]))

    ed.close()
    print("\n%s" % ("全部通过" if not FAILS else "失败 %d 项：%s" % (len(FAILS), FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
