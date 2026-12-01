# -*- coding: utf-8 -*-
"""文字标注就地输入框：离屏预览 + 烘焙验证。

产出：
  tests/_snap_text_editor.png   输入框出现在覆盖层上的样子（子控件一定可见）
  tests/_snap_text_baked.png    确认后文字真的烘进图里
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtGui import QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.ui.snap_overlay import SnapOverlay, _qimage  # noqa: E402
from app.ui.theme import QSS  # noqa: E402

APP = QApplication.instance() or QApplication([])
APP.setStyleSheet(QSS)


def fake_screen(w=900, h=560):
    img = Image.new("RGB", (w, h), (248, 249, 251))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w, 44], fill=(238, 241, 246))
    for i in range(8):
        y = 80 + i * 48
        d.rectangle([30, y, 30 + 150 + (i % 3) * 50, y + 16],
                    fill=(140, 148, 160))
    d.rectangle([420, 90, 860, 430], fill=(255, 255, 255), outline=(206, 212, 222))
    return img


def main():
    ov = SnapOverlay()
    ov._img = fake_screen()
    ov.resize(900, 560)
    ov._pm = QPixmap.fromImage(_qimage(ov._img))     # 冻结帧背景（start() 里做的事）
    ov._sel_img = [40, 60, 880, 500]
    ov._lasso_sel = False
    ov._enter_annot()
    ov.show()                      # 离屏也要 show，否则子控件不参与 grab
    APP.processEvents()

    ov._set_tool("text")
    ov._open_text_editor(type("P", (), {"x": lambda s: 470, "y": lambda s: 140})())
    APP.processEvents()
    box = ov._text_edit
    assert box is not None, "输入框没出来"
    box.setPlainText("这里要说明：先点「导出」再选 PDF")
    APP.processEvents()

    shot = ov.grab()
    shot.save(os.path.join(ROOT, "tests", "_snap_text_editor.png"), "PNG")
    print("输入框快照：tests/_snap_text_editor.png  输入框可见=%s 父=覆盖层" % box.isVisible())

    ov._commit_text_editor(True)
    APP.processEvents()
    print("标注数：%d，最后一条：%s" % (len(ov._anns), ov._anns[-1] if ov._anns else None))

    baked = ov._bake()
    assert baked is not None
    baked.convert("RGB").save(os.path.join(ROOT, "tests", "_snap_text_baked.png"), "PNG")
    # 标注色 #e74c3c：数"明显偏红"的像素证明文字真的进图了
    red = sum(1 for r, g, b in baked.convert("RGB").getdata()
              if r > 170 and g < 130 and b < 130)
    print("烘焙图：tests/_snap_text_baked.png  %s  红色文字像素=%d" % (baked.size, red))
    assert red > 200, "文字似乎没烘进去"

    # 切工具 / 撤销 / 保存 都会先落地输入中的文字
    ov._set_tool("text")
    ov._open_text_editor(type("P", (), {"x": lambda s: 470, "y": lambda s: 250})())
    ov._text_edit.setPlainText("切工具应自动收下这句")
    ov._set_tool("rect")
    ok = any(a.get("text") == "切工具应自动收下这句" for a in ov._anns)
    print("切工具自动提交：", ok)
    assert ok

    ov.close()
    print("OK")


if __name__ == "__main__":
    main()
