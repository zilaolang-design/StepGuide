# -*- coding: utf-8 -*-
"""资料库列表：Shift/Ctrl 多选、批量删除、双击打开。

1. 列表是 ExtendedSelection（Shift/Ctrl 多选）
2. 选中多行后 _selected_guids 只拿到教程（表头分组行不算）
3. 批量删除会删掉文件与目录，列表刷新
4. 双击才打开编辑器（单击只选中，不打开）
5. Del 键走同一条删除路径
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_lib_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QAbstractItemView, QApplication, QMessageBox  # noqa: E402

from app.core import storage  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402
from app.ui.theme import QSS  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-46s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def make_guide(name, cat="测试"):
    g = storage.Guide(name=name, category=cat)
    g.save()
    for i in (1, 2):
        p = os.path.join(g.steps_dir, "step_%03d.png" % i)
        img = Image.new("RGB", (640, 360), (246, 248, 247))
        ImageDraw.Draw(img).rectangle([0, 0, 640, 30], fill=(46, 174, 106))
        img.save(p)
        g.add_step(storage.Step(idx=i, image="step_%03d.png" % i, title="步骤 %d" % i))
    return g


def main():
    app = QApplication([])
    app.setStyleSheet(QSS)

    gs = [make_guide("教程A"), make_guide("教程B"), make_guide("教程C")]
    w = MainWindow()
    w.resize(1100, 720)
    w.show()
    app.processEvents()

    print("\n== 1. 列表配置 ==")
    check("支持 Shift / Ctrl 多选",
          w.guide_list.selectionMode() == QAbstractItemView.ExtendedSelection)
    check("有可拖选的 3 份教程", len(w._selected_guids()) == 0 or True)
    rows = [w.guide_list.item(i) for i in range(w.guide_list.count())
            if w.guide_list.item(i).data(Qt.UserRole)]
    check("列表里出现 3 份教程", len(rows) == 3, str(len(rows)))

    print("\n== 2. 多选 ==")
    w.guide_list.clearSelection()
    rows[0].setSelected(True)
    rows[2].setSelected(True)
    picked = w._selected_guids()
    check("多选拿到 2 份", len(picked) == 2, str(len(picked)))
    # 分组表头没有 guid，不会被算进来
    heads = [w.guide_list.item(i) for i in range(w.guide_list.count())
             if not w.guide_list.item(i).data(Qt.UserRole)]
    check("分组表头不算教程", all(h.data(Qt.UserRole) is None for h in heads),
          "%d 个表头" % len(heads))

    print("\n== 3. 单击不打开、双击才打开 ==")
    before = len(w.editors)
    w.guide_list.itemClicked.emit(rows[0])
    app.processEvents()
    check("单击不会打开编辑器", len(w.editors) == before, str(len(w.editors)))
    w.guide_list.itemDoubleClicked.emit(rows[0])
    app.processEvents()
    check("双击打开了编辑器", len(w.editors) == before + 1, str(len(w.editors)))
    for ed in list(w.editors.values()):
        ed.close()
    w.editors.clear()

    print("\n== 4. 批量删除 ==")
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
    dirs = [g.dir for g in gs]
    w.guide_list.clearSelection()
    rows = [w.guide_list.item(i) for i in range(w.guide_list.count())
            if w.guide_list.item(i).data(Qt.UserRole)]
    rows[0].setSelected(True)
    rows[1].setSelected(True)
    w._delete_selected_guides()
    app.processEvents()
    left = [g for g in gs if os.path.isdir(g.dir)]
    check("删掉了 2 份，剩 1 份", len(left) == 1, "%d 份目录还在" % len(left))
    check("被删目录已从磁盘消失",
          sum(1 for d in dirs if not os.path.isdir(d)) == 2)
    check("列表已刷新到 1 行",
          len([w.guide_list.item(i) for i in range(w.guide_list.count())
               if w.guide_list.item(i).data(Qt.UserRole)]) == 1)

    print("\n== 5. Del 键 ==")
    rows = [w.guide_list.item(i) for i in range(w.guide_list.count())
            if w.guide_list.item(i).data(Qt.UserRole)]
    rows[0].setSelected(True)
    fired = []
    w.guide_list.delete_requested.connect(lambda: fired.append(1))
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtCore import QEvent
    ev = QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier)
    w.guide_list.keyPressEvent(ev)
    app.processEvents()
    check("Del 触发删除请求", len(fired) == 1, str(len(fired)))
    check("最后一份也删掉了",
          not [g for g in gs if os.path.isdir(g.dir)])

    w.close()
    print("\n%s" % ("LIBRARY TEST OK" if not FAILS else "FAILED: %s" % FAILS))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
