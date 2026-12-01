# -*- coding: utf-8 -*-
"""v1.8 标注交互验证：右键回指针 / 框选多选 / 全选 / 就地文字 / 填充色改选中 / 滚轮翻页。

1. 画完对象保持当前工具（可连续画）；按右键回到指针，且新对象保持选中
2. 指针在空白处拖拽 = 框选；与选框相交的对象全部选中；多选可整体拖动、一次删除
3. select_all / Ctrl+A 全选
4. 文字工具点击页面 → 出现就地输入框（QTextEdit 子类），提交后成为 text 标注
5. apply_fill_to_selection / apply_color_to_selection / 填充透明度只改选中对象
6. PageCanvas 滚轮 → wheel_page 信号（+1 下一页 / -1 上一页）
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image  # noqa: E402
from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent, QColor  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.ui.annotate_window import AnnotationCanvas, _InlineText  # noqa: E402
from app.ui.page_canvas import PageCanvas  # noqa: E402

app = QApplication([])
FAILS = []


def check(label, ok, extra=""):
    print("  %-48s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def tmp_img():
    p = os.path.join(tempfile.mkdtemp(prefix="sg_ux_"), "page.png")
    Image.new("RGB", (1280, 720), (245, 247, 246)).save(p)
    return p


def press(cv, x, y, btn=Qt.LeftButton, mods=Qt.NoModifier):
    cv.mousePressEvent(QMouseEvent(QEvent.MouseButtonPress, QPointF(x, y),
                                   btn, btn, mods))


def move(cv, x, y, btn=Qt.LeftButton, mods=Qt.NoModifier):
    cv.mouseMoveEvent(QMouseEvent(QEvent.MouseMove, QPointF(x, y),
                                  btn, Qt.NoButton, mods))


def release(cv, x, y, btn=Qt.LeftButton, mods=Qt.NoModifier):
    cv.mouseReleaseEvent(QMouseEvent(QEvent.MouseButtonRelease, QPointF(x, y),
                                     btn, Qt.NoButton, mods))


def key(cv, k, mods=Qt.NoModifier):
    from PySide6.QtGui import QKeyEvent
    cv.keyPressEvent(QKeyEvent(QEvent.KeyPress, k, mods))


def new_canvas():
    cv = AnnotationCanvas(tmp_img(), [], tempfile.mkdtemp(prefix="sg_assets_"))
    cv.resize(1280, 720)
    return cv


def test_right_click_returns_pointer():
    print("== 1. 画完保持工具，右键回指针 ==")
    cv = new_canvas()
    cv.set_tool("rect")
    press(cv, 100, 100); move(cv, 300, 250); release(cv, 300, 250)
    check("矩形已插入", len(cv.anns) == 1)
    check("画完保持工具（可连续画）", cv.tool == "rect")
    press(cv, 500, 100); move(cv, 700, 220); release(cv, 700, 220)
    check("可以连续画第二个", len(cv.anns) == 2)
    check("画完仍保持工具", cv.tool == "rect")
    press(cv, 400, 400, btn=Qt.RightButton)      # 右键 → 回指针
    check("右键后回到指针", cv.tool == "pointer")
    check("右键不清空已画对象", len(cv.anns) == 2)
    check("新对象保持选中（指针下可见控制点）", cv._sels == [1])


def test_band_select():
    print("== 2. 框选多选 + 整组拖动/删除 ==")
    cv = new_canvas()
    for tool, (x0, y0, x1, y1) in (("rect", (50, 50, 200, 150)),
                                   ("rect", (300, 60, 480, 180)),
                                   ("ellipse", (600, 300, 800, 450))):
        cv.set_tool(tool)
        press(cv, x0, y0); move(cv, x1, y1); release(cv, x1, y1)
    check("三个对象已画好", len(cv.anns) == 3)
    cv.set_tool("pointer")
    # 框住前两个（第三个在框外）
    press(cv, 10, 10); move(cv, 500, 200); release(cv, 500, 200)
    check("框选选中相交的 2 个", sorted(cv._sels) == [0, 1], str(cv._sels))
    # 整组拖动
    old0 = list(cv.anns[0]["box"]); old1 = list(cv.anns[1]["box"])
    press(cv, 100, 100); move(cv, 160, 140); release(cv, 160, 140)
    check("整组移动生效", cv.anns[0]["box"][0] - old0[0] == 60
          and cv.anns[1]["box"][0] - old1[0] == 60)
    cv.select_all()
    check("全选 3 个", sorted(cv._sels) == [0, 1, 2])
    cv.delete_selected()
    check("一次删光", len(cv.anns) == 0 and cv._sels == [])


def test_ctrl_a_and_esc():
    print("== 3. Ctrl+A 全选 / Esc 清空 ==")
    cv = new_canvas()
    cv.set_tool("rect")
    press(cv, 40, 40); move(cv, 140, 120); release(cv, 140, 120)
    cv.set_tool("pointer")
    key(cv, Qt.Key_A, Qt.ControlModifier)
    check("Ctrl+A 全选", sorted(cv._sels) == [0])
    key(cv, Qt.Key_Escape)
    check("Esc 清空选择", cv._sels == [])


def test_inline_text():
    print("== 4. 文字就地输入 ==")
    cv = new_canvas()
    cv.set_tool("text")
    press(cv, 200, 150)
    check("点击后出现就地输入框", isinstance(cv._editor, _InlineText))
    cv._editor.setPlainText("产品无法拖拽到画布")
    cv._end_text(True)
    check("提交后生成 text 标注", len(cv.anns) == 1
          and cv.anns[0]["type"] == "text"
          and cv.anns[0]["text"] == "产品无法拖拽到画布")
    check("输入框已关闭", cv._editor is None)
    # Esc 取消
    cv.set_tool("text")
    press(cv, 300, 300)
    cv._editor.setPlainText("不要这段")
    cv._end_text(False)
    check("Esc 取消不落对象", len(cv.anns) == 1)
    # 切工具时未完成的文字自动提交
    cv.set_tool("text")
    press(cv, 400, 400)
    cv._editor.setPlainText("切走也要落下")
    cv.set_tool("pointer")
    check("切工具自动提交文字", len(cv.anns) == 2
          and cv.anns[1]["text"] == "切走也要落下")


def test_text_reedit():
    print("== 4b. 已有文字可再编辑（v1.9）==")
    cv = new_canvas()
    cv.set_tool("text")
    press(cv, 200, 150)
    cv._editor.setPlainText("修改一下元素高度")
    cv._end_text(True)
    cv.apply_color_to_selection(QColor("#ff5500"))
    cv.anns[0]["size"] = 40
    cv.set_tool("pointer")
    box = cv._bounds(cv.anns[0])
    cx, cy = box.center().x(), box.center().y()

    # ① 指针双击文字 → 开输入框，预填原文、沿用原字号
    dbl = QMouseEvent(QEvent.MouseButtonDblClick, QPointF(cx, cy),
                      Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    cv.mouseDoubleClickEvent(dbl)
    check("双击文字弹出输入框", isinstance(cv._editor, _InlineText))
    check("输入框预填原文", cv._editor.toPlainText() == "修改一下元素高度")
    check("改的是已有那条（不是新建）", cv._ed_idx == 0)
    cv._editor.setPlainText("修改一下元素高度，缩小")
    cv._end_text(True)
    check("提交后就地改掉原文", len(cv.anns) == 1
          and cv.anns[0]["text"] == "修改一下元素高度，缩小")
    check("颜色/字号保持不变",
          cv.anns[0]["color"] == "#ff5500" and cv.anns[0]["size"] == 40)
    check("改完保持选中", cv._sels == [0])

    # ② 文字工具点已有文字：改它，而不是再叠一条
    cv.set_tool("text")
    box = cv._bounds(cv.anns[0])
    press(cv, box.center().x(), box.center().y())
    check("文字工具点已有文字 = 进入修改", cv._ed_idx == 0)
    cv._editor.setPlainText("方向反了")
    cv._end_text(True)
    check("没有多出一条文字", len(cv.anns) == 1 and cv.anns[0]["text"] == "方向反了")

    # ③ 文字工具点空白处仍然新建
    press(cv, 900, 600)
    check("点空白处仍是新建", cv._ed_idx is None)
    cv._editor.setPlainText("新增一条")
    cv._end_text(True)
    check("新建成功", len(cv.anns) == 2 and cv.anns[1]["text"] == "新增一条")

    # ④ 选中后按 F2 / 回车
    cv.set_tool("pointer")
    cv._set_selection([1])
    key(cv, Qt.Key_F2)
    check("F2 进入修改", cv._ed_idx == 1)
    cv._editor.setPlainText("回车也能改")
    cv._end_text(True)
    cv._set_selection([1])
    key(cv, Qt.Key_Return)
    check("回车进入修改", cv._ed_idx == 1)
    cv._editor.setPlainText("回车改好了")
    cv._end_text(True)
    check("F2/回车改完就落盘", cv.anns[1]["text"] == "回车改好了")

    # ⑤ Esc 取消：原文不变
    cv._set_selection([1])
    key(cv, Qt.Key_F2)
    cv._editor.setPlainText("这段不要")
    cv._end_text(False)
    check("Esc 取消不改原文", cv.anns[1]["text"] == "回车改好了" and len(cv.anns) == 2)

    # ⑥ 清空提交 = 删掉这条文字
    cv._set_selection([1])
    key(cv, Qt.Key_F2)
    cv._editor.setPlainText("   ")
    cv._end_text(True)
    check("清空文字 = 删除该对象", len(cv.anns) == 1 and cv.anns[0]["text"] == "方向反了")

    # ⑦ 没有选中文字时 F2 不捣乱
    cv._set_selection([])
    key(cv, Qt.Key_F2)
    check("没选中时 F2 不开输入框", cv._editor is None)

    # ⑧ 撤销能回到改之前
    cv.set_tool("pointer")
    cv._set_selection([0])
    key(cv, Qt.Key_F2)
    cv._editor.setPlainText("再改一次")
    cv._end_text(True)
    cv.undo()
    check("撤销回到改之前", cv.anns[0]["text"] == "方向反了")


def test_fill_edit_after_insert():
    print("== 5. 填充色/描边色插入后可编辑 ==")
    cv = new_canvas()
    cv.set_tool("rect")
    press(cv, 50, 50); move(cv, 250, 180); release(cv, 250, 180)
    check("矩形保持选中", cv._sels == [0])
    n = cv.apply_fill_to_selection(QColor("#3f8cff"))
    check("填充色应用到选中对象", n == 1 and cv.anns[0].get("fill") == "#3f8cff")
    n = cv.apply_fill_alpha_to_selection(80)
    check("填充透明度应用到选中对象", n == 1 and cv.anns[0]["fill_alpha"] == 80)
    cv.apply_fill_alpha_to_selection(80)   # 无 fill 变化的调用仍安全
    n = cv.apply_color_to_selection(QColor("#222222"))
    check("描边色应用到选中对象", n == 1 and cv.anns[0]["color"] == "#222222")
    # 没有选中时不误改
    cv._set_selection([])
    n = cv.apply_fill_to_selection(QColor("#123456"))
    check("无选中时不改动", n == 0 and cv.anns[0]["fill"] == "#3f8cff")


def test_wheel_paging():
    print("== 6. 预览区滚轮翻页信号 ==")
    page = PageCanvas()
    got = []
    page.wheel_page.connect(got.append)
    from PySide6.QtGui import QWheelEvent
    e = QWheelEvent(QPointF(10, 10), QPointF(10, 10),
                    __import__("PySide6.QtCore", fromlist=["QPoint"]).QPoint(0, 0),
                    __import__("PySide6.QtCore", fromlist=["QPoint"]).QPoint(0, 120),
                    Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
    page.wheelEvent(e)
    e2 = QWheelEvent(QPointF(10, 10), QPointF(10, 10),
                     __import__("PySide6.QtCore", fromlist=["QPoint"]).QPoint(0, 0),
                     __import__("PySide6.QtCore", fromlist=["QPoint"]).QPoint(0, -120),
                     Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
    page.wheelEvent(e2)
    check("滚轮上/下 → -1/+1", got == [-1, 1], str(got))


def main():
    print("StepGuide v1.8 标注交互验证")
    test_right_click_returns_pointer()
    test_band_select()
    test_ctrl_a_and_esc()
    test_inline_text()
    test_text_reedit()
    test_fill_edit_after_insert()
    test_wheel_paging()
    print()
    if FAILS:
        print("FAIL (%d):" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
