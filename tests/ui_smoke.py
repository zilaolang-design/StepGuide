# -*- coding: utf-8 -*-
"""界面冒烟测试：编辑命令栏、内嵌标注、补拍追加、录屏（gif/不限时长）。

用临时数据目录，不会改动真实教程。
运行：QT_QPA_PLATFORM=offscreen python tests/ui_smoke.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_ui_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import storage  # noqa: E402
from app.ui.editor import StepEditor  # noqa: E402
from app.ui.theme import QSS  # noqa: E402


def shot(text, size=(1200, 700)):
    img = Image.new("RGB", size, (246, 248, 247))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, size[0], 56], fill=(46, 174, 106))
    d.text((22, 18), text, fill=(255, 255, 255))
    return img


def main():
    g = storage.Guide(name="界面测试", category="测试")
    g.save()
    for i in (1, 2):
        name = "step_%03d.png" % i
        shot("步骤 %d 截图" % i).save(os.path.join(g.steps_dir, name))
        g.add_step(storage.Step(idx=i, image=name, title="步骤 %d" % i,
                                caption="说明 %d" % i, keys="Ctrl + S" if i == 2 else ""))

    app = QApplication([])
    app.setStyleSheet(QSS)
    w = StepEditor(g.guid)
    w.show()

    # 1. Ribbon 功能区 + 左侧大按钮
    tabs = [w.ribbon.tabText(i) for i in range(w.ribbon.count())]
    assert tabs == ["开始", "录屏", "标注编辑", "AI 助手", "导出与发布"], \
        "功能区页签不对：%s" % tabs
    assert not w.btn_continue_big.icon().isNull(), "继续录制按钮图标未加载"
    assert not w.btn_add_shot.icon().isNull(), "补拍截图按钮图标未加载"
    print("功能区 OK（%d 页：%s + 左侧大按钮）" % (len(tabs), " / ".join(tabs)))

    # 2. 内嵌标注（不新开窗口）
    w._select(0)
    w._enter_annot()
    assert w._canvas is not None, "标注画布未嵌入"
    assert w.stack.currentWidget() is w._canvas
    assert len(app.topLevelWidgets()) <= 6, "标注不应打开新窗口"
    w._set_tool("rect")
    w._canvas.anns.append({"type": "rect", "box": [20, 20, 200, 100],
                           "color": "#e74c3c", "width": 4})
    w._finish_annot(True)
    assert w._canvas is None and len(w.guide.steps[0].annotations) == 1
    print("内嵌标注 OK（保存 1 个标注）")

    # 3. 补拍追加新步骤（全自动截图，跳过倒计时）
    before = len(w.guide.steps)
    w._do_capture("append")
    assert len(w.guide.steps) == before + 1, "补拍未新增步骤"
    print("补拍追加 OK（%d -> %d 步）" % (before, len(w.guide.steps)))

    # 4. 重截当前步骤
    w._select(0)
    old = w.guide.steps[0].image
    w._do_capture("replace")
    assert w.guide.steps[0].image != old
    assert w.guide.steps[0].annotations == [], "重截后标注应清空"
    print("重截本步 OK")

    # 5. 录屏（GIF 格式、不限时长、1.5 秒后手动停止）
    w._select(len(w.guide.steps) - 1)
    w._clip_new_step = True
    w._clip_fmt = "gif"
    w._clip_seconds = None
    w._phase = "record"
    w.recorder.start(w.guide, None, 12, "gif")
    QTimer.singleShot(1500, w.recorder.stop)

    done = {"ok": False}

    def check():
        if not w.recorder.running:
            app.quit()
            done["ok"] = True

    t = QTimer()
    t.timeout.connect(check)
    t.start(400)
    QTimer.singleShot(12000, app.quit)
    app.exec()

    steps = w.guide.steps
    last = steps[-1]
    gif_path = w.guide.clip_path(last.gif)
    assert last.gif and os.path.isfile(gif_path), "未生成 GIF 片段"
    print("录屏 GIF OK：%.1fs，%d KB，时长字段=%.1f"
          % (last.duration, os.path.getsize(gif_path) // 1024, last.duration))
    print("总步骤数:", len(steps))

    # 6. 导出仍可用
    from app.core import exporters
    out = os.path.join(TMP, "ui_test.html")
    exporters.export_html(w.guide, out)
    txt = open(out, encoding="utf-8").read()
    assert "data:image/gif;base64" in txt, "HTML 未内嵌 GIF 片段"
    print("导出 HTML OK（含 GIF）")
    print("UI SMOKE OK")


if __name__ == "__main__":
    main()
