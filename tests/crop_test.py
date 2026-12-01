# -*- coding: utf-8 -*-
"""截图裁切 + 标注时按 Esc 回到「指针」工具。

覆盖：
1. Step.crop 存取往返（guide.json）
2. render_step_image / image_size 按裁切框缩小
3. 页面合成尺寸不变（画布还是原尺寸），导出三格式都不报错
4. 重新烘焙（重排编号）后裁切仍然生效
5. 编辑器 _apply_crop：写 crop、重烘焙、shot_box 按新比例重算、落盘
6. 整图还原（crop 清空）
7. 标注画布按 Esc → 工具自动回到 pointer，并同步编辑器的按钮
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_crop_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import exporters, render, storage  # noqa: E402
from app.ui.editor import StepEditor  # noqa: E402
from app.ui.theme import QSS  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-48s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def make_raw(path, w=1000, h=700):
    img = Image.new("RGB", (w, h), (238, 241, 239))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w, 40], fill=(46, 174, 106))       # 顶部要裁掉的标题栏
    d.rectangle([60, 90, w - 60, h - 90], fill=(255, 255, 255))
    d.rectangle([0, h - 30, w, h], fill=(60, 70, 64))     # 底部要裁掉的任务栏
    d.text((80, 120), "demo", fill=(30, 30, 30))
    img.save(path)


def main():
    app = QApplication([])
    app.setStyleSheet(QSS)

    g = storage.Guide(name="裁切测试", category="__test__")
    g.save()
    make_raw(os.path.join(g.steps_dir, "raw_001.png"))
    st = storage.Step(idx=1, image="step_001.png", title="步骤 1",
                      raw="raw_001.png", keys="Ctrl + S",
                      clicks=[{"x": 500, "y": 350, "n": 1}],
                      canvas={"w": 1600, "h": 900, "bg": "#ffffff"})
    st.shot_box = render.fit_box(1600, 900, 1000, 700)
    g.add_step(st)
    check("初始烘焙成功", render.rebake_clicks(g, st))
    check("初始尺寸 1000x700", render.image_size(g, st) == (1000, 700),
          str(render.image_size(g, st)))

    # ---------- 2. 裁切生效 ----------
    print("\n== 1. 裁切后的渲染尺寸 ==")
    st.crop = [60, 40, 880, 600]
    render.rebake_clicks(g, st)
    try:
        size = render.render_step_image(g, st).size
    except Exception as exc:
        size = ("ERR", str(exc))
    check("render_step_image = 880x600", size == (880, 600), str(size))
    check("image_size = 880x600", render.image_size(g, st) == (880, 600),
          str(render.image_size(g, st)))
    page = render.render_page_image(g, st)
    check("整页仍是画布尺寸 1600x900", page.size == (1600, 900), str(page.size))

    # ---------- 3. 导出 ----------
    print("\n== 2. 裁切页导出三格式 ==")
    out = os.path.join(TMP, "out")
    os.makedirs(out, exist_ok=True)
    ok_all = True
    for kind, fn in (("pptx", exporters.export_pptx), ("pdf", exporters.export_pdf),
                     ("html", exporters.export_html)):
        try:
            p = fn(g, os.path.join(out, "crop." + kind))
            assert os.path.getsize(p) > 1000
        except Exception as exc:
            ok_all = False
            print("    %s 失败: %s" % (kind, exc))
    check("pptx / pdf / html 都能导出", ok_all)

    # ---------- 4. 重新烘焙后仍裁切 ----------
    print("\n== 3. 重排编号后裁切仍在 ==")
    st.clicks.append({"x": 300, "y": 200, "n": 2})
    render.rebake_all(g)
    check("rebake_all 后 crop 保留", render.crop_rect(st) == [60, 40, 880, 600],
          str(st.crop))
    check("重新烘焙后仍是 880x600",
          render.render_step_image(g, st).size == (880, 600))

    # ---------- 5. 数据往返 ----------
    print("\n== 4. crop 写进 guide.json ==")
    g.save()
    back = storage.Guide.load(g.guid)
    check("读回来 crop 一致", back.steps[0].crop == [60, 40, 880, 600],
          str(back.steps[0].crop))
    check("老数据没有 crop 也不报错",
          storage.Step.from_dict({"idx": 1, "image": "a.png"}).crop == [])

    # ---------- 6. 编辑器应用裁切 ----------
    print("\n== 5. 编辑器里裁切 ==")
    ed = StepEditor(g.guid)
    ed.show()
    app.processEvents()
    ed.current = 0
    ed._apply_crop(ed.guide.steps[0], [100, 60, 700, 480])
    est = ed.guide.steps[0]
    check("crop 写入编辑器步骤", est.crop == [100, 60, 700, 480], str(est.crop))
    tw, th = render.image_size(ed.guide, est)
    check("画布内截图按新比例重算", (tw, th) == (700, 480), str((tw, th)))
    bw, bh = est.shot_box[2], est.shot_box[3]
    check("shot_box 是 700:480 的比例",
          abs(bw / float(bh) - 700 / 480.0) < 0.02, "%dx%d" % (bw, bh))
    check("shot_box 完整落在画布内",
          est.shot_box[0] >= 0 and est.shot_box[1] >= 0
          and est.shot_box[0] + bw <= 1600 and est.shot_box[1] + bh <= 900,
          str(est.shot_box))
    check("落盘后仍是新 crop",
          storage.Guide.load(g.guid).steps[0].crop == [100, 60, 700, 480])

    print("\n== 6. 整图还原 ==")
    ed._apply_crop(est, [])
    check("crop 已清空", est.crop == [], str(est.crop))
    check("还原后尺寸回到原图", render.image_size(g, ed.guide.steps[0]) == (1000, 700),
          str(render.image_size(g, ed.guide.steps[0])))

    # ---------- 7. Esc 回指针 ----------
    print("\n== 7. 标注编辑按 Esc ==")
    ed.current = 0
    ed._enter_annot()
    app.processEvents()
    assert ed._canvas is not None, "标注画布未进入"
    ed._set_tool("rect")
    check("先切到矩形工具", ed._canvas.tool == "rect", ed._canvas.tool)
    check("矩形按钮已选中", ed._tool_buttons["rect"].isChecked())
    ev = QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier)
    ed._canvas.keyPressEvent(ev)
    check("Esc 后工具=pointer", ed._canvas.tool == "pointer", ed._canvas.tool)
    check("指针按钮同步选中", ed._tool_buttons["pointer"].isChecked())
    check("矩形按钮已取消", not ed._tool_buttons["rect"].isChecked())
    # 再按一次 Esc（已在指针）不应报错
    ed._canvas.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    check("重复按 Esc 不报错", ed._canvas.tool == "pointer")
    # 已选中对象时 Esc 先取消选中，同时仍回指针
    ed._canvas.anns.append({"type": "rect", "box": [20, 20, 200, 100],
                            "color": "#e74c3c", "width": 4})
    ed._canvas._sel = 0
    ed._set_tool("ellipse")
    ed._canvas.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    check("Esc 同时清掉选中", ed._canvas._sel is None and ed._canvas.tool == "pointer")

    ed.close()
    g.delete()
    print("\n%s" % ("CROP TEST OK" if not FAILS else "FAILED: %s" % FAILS))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
