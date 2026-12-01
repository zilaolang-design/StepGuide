# -*- coding: utf-8 -*-
"""生成录音相关界面的预览图（离屏渲染，不动真实数据）。

产物：
  tests/preview_settings_voice.png   设置 → 录音
  tests/preview_editor_voice.png     编辑器右侧「试听 / 录音转文字」
"""
import os
import sys
import tempfile
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_voice_ui_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import storage, voice  # noqa: E402
from app.ui.editor import StepEditor  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402
from app.ui.theme import QSS  # noqa: E402

OUT = os.path.dirname(os.path.abspath(__file__))


def fake_shot(text, size=(1200, 700)):
    img = Image.new("RGB", size, (246, 248, 247))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, size[0], 56], fill=(46, 174, 106))
    d.rectangle([40, 90, 560, 640], fill=(255, 255, 255), outline=(214, 220, 216), width=2)
    d.rectangle([600, 90, 1160, 640], fill=(255, 255, 255), outline=(214, 220, 216), width=2)
    d.text((60, 110), text, fill=(60, 74, 68))
    return img


def write_wav(path, seconds=2.4):
    n = int(voice.SAMPLE_RATE * seconds)
    t = np.arange(n) / float(voice.SAMPLE_RATE)
    data = (np.sin(2 * np.pi * 220 * t) * 6000).astype(np.int16)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(voice.SAMPLE_RATE)
        wf.writeframes(data.tobytes())


def main():
    app = QApplication([])
    app.setStyleSheet(QSS)

    # ---------- 设置 → 录音 ----------
    mw = MainWindow()
    mw.resize(1120, 760)
    mw.switch_page(2)
    mw.settings_nav.setCurrentRow(3)
    mw.show()
    app.processEvents()
    p1 = os.path.join(OUT, "preview_settings_voice.png")
    mw.grab().save(p1)
    print("设置页 ->", p1)
    print("  状态行：", mw.lbl_sp_status.text())

    # ---------- 编辑器：带录音的一页 ----------
    g = storage.Guide(name="录音示例教程", category="示例")
    g.save()
    for i in (1, 2):
        name = "step_%03d.png" % i
        fake_shot("步骤 %d" % i).save(os.path.join(g.steps_dir, name))
        st = storage.Step(idx=i, image=name, title="步骤 %d" % i,
                          caption="", keys="Ctrl + S" if i == 2 else "")
        if i == 1:
            wav = "voice_001_demo.wav"
            write_wav(g.voice_path(wav))
            st.voice = wav
            st.voice_dur = 2.4
            st.caption = "先打开文件菜单，再点导出选项。"
        g.add_step(st)

    ed = StepEditor(g.guid)
    ed.resize(1220, 820)
    ed.show()
    app.processEvents()
    ed._select(0)
    app.processEvents()
    p2 = os.path.join(OUT, "preview_editor_voice.png")
    ed.grab().save(p2)
    print("编辑器 ->", p2)
    print("  录音行：", ed.lbl_voice.text())
    print("  试听可用：", ed.btn_vplay.isEnabled(), " 转文字可用：", ed.btn_vtext.isEnabled())
    ed._select(1)
    app.processEvents()
    print("  无录音页：", ed.lbl_voice.text(),
          "按钮", ed.btn_vplay.isEnabled(), ed.btn_vtext.isEnabled())

    mw.close()
    ed.close()
    print("PREVIEW OK")


if __name__ == "__main__":
    main()
