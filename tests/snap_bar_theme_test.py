# -*- coding: utf-8 -*-
"""截图/抓拍工具条的高亮底色（v2.11.5）。

用户反馈：白色工具条在浅色画面上几乎看不见（"截图、抓拍的工具栏需要
高亮背景"）。改成浅绿高亮面板 + 绿描边 + 投影；模式条（框选/全屏/活动
窗口/异形）同步同一套配色，选中项绿底白字。

这里把「不能退回纯白」钉成断言：面板底色像素占比、选中态实心高亮。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_snaptheme_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

FAILS = []


def check(label, ok, extra=""):
    print("  %-50s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


PANEL = (0xe9, 0xf6, 0xef)     # 浅绿高亮底
GREEN = (0x2e, 0xae, 0x6a)     # 选中态实心


def near(c, ref, tol=18):
    return all(abs(c[i] - ref[i]) <= tol for i in range(3))


def colors(img):
    out = {}
    for x in range(img.width()):
        for y in range(img.height()):
            c = img.pixelColor(x, y)
            out[(c.red(), c.green(), c.blue())] = \
                out.get((c.red(), c.green(), c.blue()), 0) + 1
    return out


def main():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)
    from app.ui.snap_overlay import _SnapBar
    from app.ui.theme import QSS
    app.setStyleSheet(QSS)

    print("[1] 工具条面板：高亮底 + 投影边距")
    bar = _SnapBar()
    bar.set_tool("rect")
    bar.show()
    app.processEvents()
    check("有内部面板 QFrame", hasattr(bar, "_panel")
          and bar._panel.objectName() == "SnapPanel")
    check("面板带投影效果", bar._panel.graphicsEffect() is not None)
    img = bar.grab().toImage()
    cnt = colors(img)
    total = img.width() * img.height()
    hi = sum(n for c, n in cnt.items()
             if near(c, PANEL, 10) or near(c, PANEL, 4))
    check("面板底色是高亮浅绿（占比≥25%）", hi / total >= 0.25,
          "%.0f%%" % (100.0 * hi / total))
    white = sum(n for c, n in cnt.items() if near(c, (255, 255, 255), 4))
    check("不再是纯白面板（白占比<12%）", white / total < 0.12,
          "%.0f%%" % (100.0 * white / total))

    print("[2] 选中工具：实心绿高亮仍醒目")
    btn = bar._tool_btns["rect"]
    if not btn.isChecked():
        bar.set_tool("rect")
        app.processEvents()
    bg = btn.grab().toImage()
    c = bg.pixelColor(3, bg.height() // 2)      # 按钮左侧内缘（避开图标）
    got = (c.red(), c.green(), c.blue())
    check("选中按钮底色是实心绿", near(got, GREEN, 26), str(got))
    bar.set_tool("arrow")
    app.processEvents()
    check("切工具后只高亮一个",
          sum(1 for b in bar._tool_btns.values() if b.isChecked()) == 1)
    bar.close()

    print("[3] 模式条：同款高亮底，选中项绿底白字")
    from app.ui.snap_overlay import SnapOverlay
    ov = SnapOverlay()
    mb = ov.modebar
    check("模式条样式含高亮底",
          "#e9f6ef" in mb.styleSheet().lower(), "")
    check("模式条选中项实心绿", "background:#2eae6a" in
          mb.styleSheet().lower().replace(" ", ""))
    ov._mode = "rect"
    for m, b in ov._mode_btns.items():
        b.setChecked(m == "rect")
    mb.show()
    app.processEvents()
    mi = mb.grab().toImage()
    cnt = colors(mi)
    tot = mi.width() * mi.height()
    green = sum(n for c, n in cnt.items() if near(c, GREEN, 30))
    check("模式条上有绿色选中块", green / tot > 0.02,
          "%.1f%%" % (100.0 * green / tot))
    ov.close()

    print()
    if FAILS:
        print("FAIL (%d):" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
