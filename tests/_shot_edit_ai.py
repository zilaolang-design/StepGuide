# -*- coding: utf-8 -*-
"""出剪辑页预览图（AI 条 + 时间线），人工看排版用。

不能用 offscreen：中文会变方块。用真实平台 + WA_DontShowOnScreen。
"""
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = tempfile.mkdtemp(prefix="sg_shot_ai_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import media  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402
from app.ui.theme import QSS  # noqa: E402

app = QApplication([])
app.setStyleSheet(QSS)

clip = os.path.join(TMP, "demo.mp4")
subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=s=960x600:d=42:r=15",
                "-pix_fmt", "yuv420p", clip], capture_output=True)

mw = MainWindow()
mw.resize(1280, 880)
mw.setAttribute(Qt.WA_DontShowOnScreen, True)
mw.show()
app.processEvents()

mw.switch_page(5)                 # 剪辑
mw.edit_page.load_clip(clip)
p = mw.edit_page
p.ed.add_cut(4.0, 11.2, reason="开头在等页面加载")
p.ed.add_cut(26.0, 31.0, reason="重复点了三次同一个按钮")
p.ed.set_speed(16.0, 24.0, 2.0, reason="滚动太长")
p.ed.add_zoom(33.0, 36.5, cx=0.42, cy=0.55, scale=1.8, reason="看清这一行")
p.timeline.set_edits(p.ed)
p.timeline.set_position(18.0)
p.ai_in.setText("去掉开头的等待，滚动那段快放两倍，最后一步放大一点")
p.lb_ai.setText("AI 建议：剪掉 4.00–11.20（开头在等页面加载）；"
                "16.00–24.00 变速 2×；33.00–36.50 加镜头 1.8×　→ 点「采用」生效")
p.b_ai_apply.setVisible(True)
p.b_ai_drop.setVisible(True)
p.lb_ai.setToolTip("剪掉 4.00–11.20（开头在等页面加载）\n"
                   "16.00–24.00 变速 2×\n33.00–36.50 加镜头 1.8×")
p._update_sum()

p.timeline.set_position(18.0)
p.b_undo.setEnabled(False); p.b_redo.setEnabled(False)

app.processEvents()
app.processEvents()

out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "preview_edit_ai.png")
mw.grab().save(out)
print("saved", out, mw.size())
