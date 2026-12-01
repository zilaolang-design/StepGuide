# -*- coding: utf-8 -*-
"""预览：新建画布页 + 录屏专页 + 蓝色标识（离屏，用临时目录，不动真实数据）。"""
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_prevcanvas_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import annotate, render, storage  # noqa: E402
from app.ui.editor import StepEditor  # noqa: E402
from app.ui.theme import QSS  # noqa: E402

OUT = os.path.dirname(os.path.abspath(__file__))


def fake_ui(w=1600, h=900, accent=(46, 174, 106), title="主界面"):
    img = Image.new("RGB", (w, h), (244, 246, 245))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w, 46], fill=accent)
    d.rectangle([0, 46, 300, h - 60], fill=(236, 240, 238))
    d.rectangle([330, 90, w - 40, h - 200], fill=(255, 255, 255),
                outline=(214, 220, 216), width=2)
    d.rectangle([0, h - 48, w, h], fill=(38, 42, 40))
    for i in range(6):
        d.rectangle([360, 130 + i * 70, 360 + 520, 170 + i * 70], fill=(232, 236, 234))
    d.text((340, 60), title, fill=(30, 40, 35))
    return img


def main():
    app = QApplication([])
    app.setStyleSheet(QSS)

    g = storage.Guide(name="画布功能预览", category="__preview__")
    g.save()
    for i, (accent, title) in enumerate([((46, 174, 106), "步骤一：打开设置"),
                                        ((34, 118, 190), "步骤二：选择项目")], 1):
        name = "step_%03d.png" % i
        raw = "raw_%03d.png" % i
        fake_ui(1600, 900, accent, title).save(os.path.join(g.steps_dir, raw))
        fake_ui(1600, 900, accent, title).save(os.path.join(g.steps_dir, name))
        g.add_step(storage.Step(idx=i, image=name, title="步骤 %d" % i, raw=raw,
                                clicks=[{"x": 620 + i * 60, "y": 420, "n": i}],
                                canvas={"w": 1600, "h": 900, "bg": "#ffffff"},
                                shot_box=[0, 0, 1600, 900]))
    render.rebake_all(g, render.marker_options({"marker_color": "#1e90ff"}))

    ed = StepEditor(g.guid)
    ed.resize(1400, 900)
    ed.show()
    app.processEvents()
    ed.current = 0
    ed.reload(0)
    app.processEvents()
    p1 = os.path.join(OUT, "preview_editor_newcanvas.png")
    ed.grab().save(p1)
    print("编辑器（蓝色标识 + 左侧「新建画布」按钮）->", p1)

    # 插一张空白画布页，并放一段录屏上去（演示「视频独占一页」）
    ed._add_canvas_page()
    app.processEvents()
    blank = [s for s in ed.guide.steps if getattr(s, "kind", "") == "canvas"][0]
    ed.current = ed.guide.steps.index(blank)
    poster = "clip_demo_poster.png"
    fake_ui(1440, 810, (222, 82, 34), "录屏片段（铺满整页）").save(
        os.path.join(g.clips_dir, poster))
    ed._clip_new_step = False
    ed._prev_opacity = 1.0
    ed._on_rec_finished({"video": "clip_demo.mp4", "gif": "", "poster": poster,
                         "duration": 4.6})
    app.processEvents()
    ed.reload(ed.current)
    app.processEvents()
    p2 = os.path.join(OUT, "preview_editor_canvas_page.png")
    ed.grab().save(p2)
    print("空白画布 + 录屏铺满 ->", p2)

    print("步骤结构:", [(s.idx, getattr(s, "kind", ""), s.canvas,
                        s.shot_box, s.clip_box) for s in ed.guide.steps])
    ed.close()
    g.delete()
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    main()
