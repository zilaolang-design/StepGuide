# -*- coding: utf-8 -*-
"""渲染裁切对话框的预览图（离屏，不动真实数据）。"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core.render import pil_to_qimage  # noqa: E402
from app.ui.crop_dialog import CropDialog  # noqa: E402
from app.ui.theme import QSS  # noqa: E402

OUT = os.path.dirname(os.path.abspath(__file__))


def fake_screenshot(w=1600, h=900):
    img = Image.new("RGB", (w, h), (244, 246, 245))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w, 46], fill=(46, 174, 106))            # 标题栏
    d.rectangle([0, 46, 300, h - 60], fill=(236, 240, 238))     # 侧栏
    d.rectangle([330, 90, w - 40, h - 200], fill=(255, 255, 255),
                outline=(214, 220, 216), width=2)
    d.rectangle([0, h - 48, w, h], fill=(38, 42, 40))          # 任务栏
    for i in range(6):
        d.rectangle([360, 130 + i * 70, 360 + 520, 170 + i * 70], fill=(232, 236, 234))
    d.ellipse([w - 420, 150, w - 120, 450], fill=(255, 236, 232), outline=(231, 76, 60), width=4)
    return img


def main():
    app = QApplication([])
    app.setStyleSheet(QSS)
    img = fake_screenshot()
    # 演示：已经框走了顶部标题栏和底部任务栏
    dlg = CropDialog(pil_to_qimage(img), [0, 46, 1600, 806])
    dlg.resize(900, 600)
    dlg.show()
    app.processEvents()
    p = os.path.join(OUT, "preview_crop_dialog.png")
    dlg.grab().save(p)
    print("裁切对话框 ->", p)
    print("当前选框:", dlg.view.result_rect(), " 提示:", dlg.lbl.text())


if __name__ == "__main__":
    main()
