# -*- coding: utf-8 -*-
"""编辑器页面列表：拖动换顺序 + Shift/Ctrl 多选删页。

1. Guide.reorder 按旧下标重排，步骤号 / 默认标题 / 点击编号一起重排；非法顺序不动数据
2. 列表拖动后 _on_rows_moved 把视觉顺序写回数据，并保持「当前页」跟着走
3. 多选（不连续 / 连续）后 _selected_rows 正确，_delete 一次删多页并重编号
4. 单选删除仍然只删一页
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_list_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from app.core import storage  # noqa: E402
from app.ui.editor import StepEditor  # noqa: E402
from app.ui.theme import QSS  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-46s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def make_shot(path, w=1280, h=720, title="shot"):
    img = Image.new("RGB", (w, h), (246, 248, 247))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w, 40], fill=(46, 174, 106))
    d.rectangle([40, 80, w - 40, h - 50], fill=(255, 255, 255))
    d.text((60, 110), title, fill=(40, 50, 45))
    img.save(path)


def build(app, n=4):
    g = storage.Guide(name="列表测试", category="__test__")
    g.save()
    for i in range(1, n + 1):
        name = "step_%03d.png" % i
        raw = "raw_%03d.png" % i
        make_shot(os.path.join(g.steps_dir, name), title="步骤 %d" % i)
        make_shot(os.path.join(g.steps_dir, raw), title="步骤 %d" % i)
        g.add_step(storage.Step(idx=i, image=name, raw=raw, title="步骤 %d" % i,
                                clicks=[{"x": 400, "y": 300, "n": i}],
                                canvas={"w": 1280, "h": 720, "bg": "#ffffff"},
                                shot_box=[0, 0, 1280, 720]))
    ed = StepEditor(g.guid)
    ed.resize(1280, 860)
    ed.show()
    app.processEvents()
    return ed, g


def main():
    app = QApplication([])
    app.setStyleSheet(QSS)

    print("\n== 1. Guide.reorder ==")
    g = storage.Guide(name="reorder", category="__test__")
    g.save()
    for i in range(1, 5):
        g.add_step(storage.Step(idx=i, image="", title="步骤 %d" % i,
                                clicks=[{"x": 1, "y": 1, "n": i}]))
    ids = [id(s) for s in g.steps]
    ok = g.reorder([2, 0, 1, 3])
    check("return True", ok)
    check("顺序按旧下标重排",
          [id(s) for s in g.steps] == [ids[2], ids[0], ids[1], ids[3]])
    check("步骤号 1..4", [s.idx for s in g.steps] == [1, 2, 3, 4],
          str([s.idx for s in g.steps]))
    check("默认标题跟着重排",
          [s.title for s in g.steps] == ["步骤 1", "步骤 2", "步骤 3", "步骤 4"],
          str([s.title for s in g.steps]))
    check("每页编号都是 1（每页独立，不跨页连续）",
          [s.clicks[0]["n"] for s in g.steps] == [1, 1, 1, 1],
          str([s.clicks[0]["n"] for s in g.steps]))
    before = [id(s) for s in g.steps]
    check("非法顺序返回 False", g.reorder([0, 0, 1, 2]) is False)
    check("非法顺序不改数据", [id(s) for s in g.steps] == before)
    check("长度不符也拒绝", g.reorder([0, 1]) is False)
    g.delete()

    ed, g = build(app, 4)
    print("\n== 2. 拖动排序 ==")
    # 模拟一次拖动：把第 4 页挪到最前面（直接搬 item，再发 order_changed）
    lst = ed.list
    it = lst.takeItem(3)
    lst.insertItem(0, it)
    ed.current = 2                       # 当前停在第 3 行
    cur_step = ed.guide.steps[2]
    lst.order_changed.emit()
    app.processEvents()
    check("数据顺序已更新",
          [s.image for s in ed.guide.steps]
          == ["step_004.png", "step_001.png", "step_002.png", "step_003.png"],
          str([s.image for s in ed.guide.steps]))
    check("步骤号重排 1..4", [s.idx for s in ed.guide.steps] == [1, 2, 3, 4],
          str([s.idx for s in ed.guide.steps]))
    # reload 会从磁盘重新加载 Guide，所以按图片名比对而不是对象身份
    check("当前页跟着原来那张走",
          ed.guide.steps[ed.current].image == cur_step.image,
          "current=%d image=%s" % (ed.current, ed.guide.steps[ed.current].image))
    check("列表也跟着重排",
          lst.count() == 4 and ed.guide.steps[0].idx == 1, str(lst.count()))
    check("重排后每页编号仍是 1",
          [s.clicks[0]["n"] for s in ed.guide.steps] == [1, 1, 1, 1],
          str([s.clicks[0]["n"] for s in ed.guide.steps]))

    print("\n== 3. 多选删页 ==")
    lst.clearSelection()
    lst.item(0).setSelected(True)
    lst.item(2).setSelected(True)
    rows = ed._selected_rows()
    check("不连续多选认得出来", rows == [0, 2], str(rows))
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
    n0 = len(ed.guide.steps)
    ed._delete()
    app.processEvents()
    check("一次删掉 2 页", len(ed.guide.steps) == n0 - 2, str(len(ed.guide.steps)))
    check("剩下的步骤号仍连续",
          [s.idx for s in ed.guide.steps] == list(range(1, len(ed.guide.steps) + 1)),
          str([s.idx for s in ed.guide.steps]))
    check("被删页面的图已清理",
          not os.path.isfile(os.path.join(ed.guide.steps_dir, "step_004.png")))

    print("\n== 4. 单选删除 ==")
    lst.clearSelection()
    lst.setCurrentRow(0)
    n1 = len(ed.guide.steps)
    ed._delete()
    app.processEvents()
    check("只删一页", len(ed.guide.steps) == n1 - 1, str(len(ed.guide.steps)))

    ed.close()
    g.delete()
    print("\n%s" % ("LIST MULTI TEST OK" if not FAILS else "FAILED: %s" % FAILS))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
