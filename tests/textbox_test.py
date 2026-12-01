# -*- coding: utf-8 -*-
"""文本框（tbox）：画布上建框/编辑/缩放，导出按全局样式折行排版。

1. wrap_text：显式换行保留、按像素宽折行、每行不超宽
2. apply_annotations 烘焙：文字颜色/底色/对齐、框外不溢出、字号影响行数
3. 画布：拖框即建 + 立刻进编辑；双击再改；缩放宽高文字重排；删除
4. 全局样式：storage.text_style 合并配置；字号笔刷应用到选中文本框
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-50s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def test_wrap():
    print("== 1. 折行规则 ==")
    from app.core.annotate import _tfont, wrap_text

    f, _s = _tfont("微软雅黑", 30, True)
    d = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    measure = lambda s: d.textlength(s, font=f)      # noqa: E731

    lines = wrap_text("第一行\n第二行", 1000, measure)
    check("显式换行保留", lines == ["第一行", "第二行"], str(lines))

    long = "把元素高度改小一点，然后点一下确认按钮，再看导出的效果是否正常。"
    lines = wrap_text(long, 240, measure)
    check("长句折成多行", len(lines) >= 3, "行数=%d" % len(lines))
    check("每行都不超宽", all(measure(s) <= 245 for s in lines),
          "最大行宽=%.0f" % max(measure(s) for s in lines))
    check("内容没丢字", "".join(lines) == long)

    lines = wrap_text("hello world this is a long english sentence", 120, measure)
    check("英文尽量整词换行", all(not s.startswith(" ") for s in lines), str(lines))

    check("空文本返回一个空行", wrap_text("", 100, measure) == [""])


def test_bake():
    print("== 2. 烘焙：颜色 / 底色 / 对齐 / 字号 ==")
    from app.core.annotate import DEFAULT_TEXT_STYLE, apply_annotations

    base = Image.new("RGB", (640, 400), (255, 255, 255))
    st = dict(DEFAULT_TEXT_STYLE, color="#e74c3c", size=28, bg="", bold=True,
              align="left", line=1.3, pad=10)
    ann = {"type": "tbox", "box": [40, 40, 300, 160], "text": "修改一下元素高度，缩小"}
    out = apply_annotations(base, [ann], text_style=st)

    def reddish(im, box):
        n = 0
        for x in range(box[0], box[2]):
            for y in range(box[1], box[3]):
                r, g, b = im.getpixel((x, y))[:3]
                if r > 150 and g < 140 and b < 140:
                    n += 1
        return n

    inside = reddish(out, (40, 40, 340, 200))
    outside = reddish(out, (360, 40, 640, 400))
    check("框内画出了红字", inside > 300, "红色像素=%d" % inside)
    check("文字没有溢出框外", outside == 0, "框外红色=%d" % outside)

    wide = apply_annotations(base, [{"type": "tbox", "box": [40, 40, 560, 200],
                                     "text": "修改一下元素高度，缩小"}],
                             text_style=st)
    n_wide = sum(1 for y in range(40, 240) if reddish(wide, (40, y, 600, y + 1)) > 2)
    n_narrow = sum(1 for y in range(40, 240) if reddish(out, (40, y, 340, y + 1)) > 2)
    check("框窄了会折行（文字行数变多）", n_narrow > n_wide,
          "窄=%d 行 宽=%d 行" % (n_narrow, n_wide))

    bg = apply_annotations(base, [{"type": "tbox", "box": [40, 40, 300, 160],
                                   "text": "白底"}],
                           text_style=dict(st, bg="#203040", bg_alpha=255,
                                           color="#ffffff"))
    px = bg.getpixel((335, 195))[:3]
    check("底色铺满整框", all(abs(px[i] - (32, 48, 64)[i]) < 12 for i in range(3)),
          str(px))
    check("无底色时框内没有色块",
          out.getpixel((335, 195))[:3] == (255, 255, 255))

    right = apply_annotations(base, [{"type": "tbox", "box": [40, 40, 300, 120],
                                      "text": "短"}],
                              text_style=dict(st, align="right"))
    xs_r = [x for x in range(40, 340) for y in range(40, 160)
            if reddish(right, (x, y, x + 1, y + 1))]
    xs_l = [x for x in range(40, 340) for y in range(40, 160)
            if reddish(out, (x, y, x + 1, y + 1))]
    check("右对齐文字贴右边", xs_r and max(xs_r) > max(xs_l) - 12,
          "右=%s 左=%s" % (max(xs_r) if xs_r else "-", max(xs_l) if xs_l else "-"))


def test_overflow():
    print("== 3. 文字撑出框时不应被瓦片切掉 ==")
    from app.core.annotate import (DEFAULT_TEXT_STYLE, _tfont,
                                   apply_annotations, wrap_text)

    base = Image.new("RGB", (640, 400), (255, 255, 255))
    st = dict(DEFAULT_TEXT_STYLE, color="#e74c3c", size=28, bg="", bold=True,
              align="left", line=1.3, pad=10)
    txt = "修改一下元素高度，缩小画布尺寸以后文字会重新折行，行数变多就会撑出这个很矮的框"
    box = [40, 40, 300, 80]
    out = apply_annotations(base, [{"type": "tbox", "box": box, "text": txt}],
                            text_style=st)

    def row_hits(y):
        n = 0
        for x in range(40, 340):
            r, g, b = out.getpixel((x, y))[:3]
            if r > 150 and g < 140 and b < 140:
                n += 1
        return n

    rows = [y for y in range(40, out.height) if row_hits(y) > 2]
    check("框里画出了字", bool(rows))
    if not rows:
        return

    # 墨迹按行切成段：段数 = 实际画出的行数
    segs = []
    for y in rows:
        if segs and y - segs[-1][1] <= 2:
            segs[-1][1] = y
        else:
            segs.append([y, y])

    probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
    font, _stroke = _tfont(st["font"], st["size"], True)
    inner = box[2] - 2 * st["pad"]          # box = [x, y, w, h]
    lines = wrap_text(txt, inner, lambda s: probe.textlength(s, font=font))
    check("这段文字确实会被折成多行", len(lines) >= 3, "行数=%d" % len(lines))
    check("每一行都画出来了（撑出框的没被切）", len(segs) == len(lines),
          "画出 %d 行 / 应画 %d 行" % (len(segs), len(lines)))
    check("最低一行落在框外", segs[-1][1] > box[1] + box[3],
          "最低 y=%d，框底 y=%d" % (segs[-1][1], box[1] + box[3]))


def test_canvas():
    print("== 4. 画布：建框 / 改字 / 缩放 ==")
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication

    from app.core.annotate import DEFAULT_TEXT_STYLE
    from app.ui.annotate_window import AnnotationCanvas, _InlineText

    QApplication.instance() or QApplication([])
    p = os.path.join(tempfile.mkdtemp(prefix="sg_tbox_"), "page.png")
    Image.new("RGB", (1280, 720), (245, 247, 246)).save(p)
    cv = AnnotationCanvas(p, [], tempfile.mkdtemp(prefix="sg_assets_"))
    cv.resize(1280, 720)
    cv.text_style = dict(DEFAULT_TEXT_STYLE, size=30, color="#e74c3c", bg="")

    def press(x, y, btn=Qt.LeftButton):
        cv.mousePressEvent(QMouseEvent(QEvent.MouseButtonPress, QPointF(x, y),
                                       btn, btn, Qt.NoModifier))

    def move(x, y):
        cv.mouseMoveEvent(QMouseEvent(QEvent.MouseMove, QPointF(x, y),
                                      Qt.LeftButton, Qt.NoButton, Qt.NoModifier))

    def release(x, y):
        cv.mouseReleaseEvent(QMouseEvent(QEvent.MouseButtonRelease, QPointF(x, y),
                                         Qt.LeftButton, Qt.NoButton, Qt.NoModifier))

    cv.set_tool("tbox")
    press(120, 120)
    move(420, 300)
    release(420, 300)
    check("拖框后生成 tbox 对象", len(cv.anns) == 1
          and cv.anns[0]["type"] == "tbox")
    bx = cv.anns[0]["box"]
    check("框的大小与拖拽一致",
          abs(bx[0] - 120) < 2 and abs(bx[2] - 300) < 2, str(bx))
    check("立刻进入就地编辑", isinstance(cv._editor, _InlineText)
          and cv._ed_idx == 0)
    check("输入框宽度贴合框宽", abs(cv._editor.width() - 300) <= 6,
          "%dpx" % cv._editor.width())
    cv._editor.setPlainText("修改一下元素高度，缩小")
    cv._end_text(True)
    check("提交后文字存进框里", cv.anns[0]["text"] == "修改一下元素高度，缩小")
    check("框位置尺寸没被改掉", cv.anns[0]["box"] == bx)

    # 双击再改
    cv.set_tool("pointer")
    dbl = QMouseEvent(QEvent.MouseButtonDblClick, QPointF(300, 220),
                      Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    cv.mouseDoubleClickEvent(dbl)
    check("双击框内可以继续改", isinstance(cv._editor, _InlineText)
          and cv._editor.toPlainText() == "修改一下元素高度，缩小")
    cv._editor.setPlainText("高度改小")
    cv._end_text(True)
    check("改完覆盖原文字", len(cv.anns) == 1 and cv.anns[0]["text"] == "高度改小")

    # 拖右下角放大 → 框变大（文字自动重排由渲染负责）
    cv._set_selection([0])
    b0 = list(cv.anns[0]["box"])
    press(b0[0] + b0[2], b0[1] + b0[3])   # 右下角控制点
    move(b0[0] + b0[2] + 120, b0[1] + b0[3] + 60)
    release(b0[0] + b0[2] + 120, b0[1] + b0[3] + 60)
    b1 = cv.anns[0]["box"]
    check("拖角能放大文本框", b1[2] > b0[2] + 100 and b1[3] > b0[3] + 40,
          "%s → %s" % (b0, b1))

    # 移动
    cv._set_selection([0])
    press(b1[0] + 40, b1[1] + 30)
    move(b1[0] + 140, b1[1] + 90)
    release(b1[0] + 140, b1[1] + 90)
    b2 = cv.anns[0]["box"]
    check("文本框能整体拖动", abs(b2[0] - b1[0] - 100) < 6 and abs(b2[1] - b1[1] - 60) < 6,
          "%s → %s" % (b1, b2))

    # 字号刷应用到选中
    cv._set_selection([0])
    n = cv.apply_text_size_to_selection(44)
    check("字号应用到选中文本框", n == 1 and cv.anns[0]["size"] == 44)

    # 空框 Esc 取消 → 不留空对象
    cv.set_tool("tbox")
    press(700, 500)
    release(700, 500)
    n_before = len(cv.anns)
    cv._end_text(False)
    check("空文本框取消后不残留", len(cv.anns) == n_before - 1,
          "%d → %d" % (n_before, len(cv.anns)))

    # 删除
    cv.set_tool("pointer")
    cv._set_selection([0])
    cv.delete_selected()
    check("文本框可以删除", len(cv.anns) == 0)

    # 单击（不拖）也给一个默认大小的框
    cv.set_tool("tbox")
    press(200, 200)
    release(200, 200)
    check("单击也建出默认大小的框",
          len(cv.anns) == 1 and cv.anns[0]["box"][2] >= 300
          and cv.anns[0]["box"][3] >= 150, str(cv.anns[0]["box"]))
    cv._end_text(True)


def test_global_style():
    print("== 5. 全局样式 ==")
    import json

    from app.core import storage
    from app.core.annotate import DEFAULT_TEXT_STYLE

    tmp = tempfile.mkdtemp(prefix="sg_cfg_")
    os.environ["USERPROFILE"] = tmp
    os.environ["HOME"] = tmp
    cfg = storage.load_config()
    cfg["text_style"] = {"font": "黑体", "size": 42, "color": "#1f6feb",
                         "align": "center", "line": 1.5, "bg": "#ffffff"}
    storage.save_config(cfg)
    st = storage.text_style()
    check("全局样式被读出来", st["font"] == "黑体" and st["size"] == 42
          and st["align"] == "center" and st["bg"] == "#ffffff")
    check("缺项自动补默认", st["pad"] == DEFAULT_TEXT_STYLE["pad"])
    check("配置真的写进文件",
          json.load(open(storage.config_path(), encoding="utf-8"))["text_style"]["size"] == 42)

    # 单条覆盖优先
    from app.core.annotate import _tbox_style
    a = {"type": "tbox", "box": [0, 0, 10, 10], "text": "x", "size": 20}
    merged = _tbox_style(a, st)
    check("单条覆盖优先于全局", merged["size"] == 20 and merged["font"] == "黑体")


def main():
    print("StepGuide 文本框验证")
    test_wrap()
    test_bake()
    test_overflow()
    test_canvas()
    test_global_style()
    print()
    if FAILS:
        print("FAIL (%d):" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
