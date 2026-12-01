# -*- coding: utf-8 -*-
"""抓拍 e2e（主功能高级截图）：真桌面 + 真工具条窗口 + 多屏。

验证目标（v2.10 录屏抓拍统一走主功能）：
  1. 录制线程按抓拍键后发出 snap_ui_requested（UI 层据此弹覆盖层）；
  2. SnapOverlay.start(grabber=grab_clean) 抓到的冻结帧尺寸 == 正在录的
     那块屏（不是合并屏、也不是另一块屏）；
  3. 冻结帧不是空白/纯色（工具条已被 grab_clean 真隐藏）。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# 注意：这里要真实桌面（不要 offscreen），否则 mss 抓不到画面、工具条也上不了屏

_TMP = os.path.join(os.environ.get("TEMP", "."), "stepguide_snape2e")
os.makedirs(_TMP, exist_ok=True)
os.environ["HOME"] = _TMP
os.environ["USERPROFILE"] = _TMP

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel

app = QApplication(sys.argv)

from app.core import recorder, storage          # noqa: E402
from app.core.mask import BarMask               # noqa: E402
from app.ui.snap_overlay import SnapOverlay     # noqa: E402

OK = []


def check(name, ok, extra=""):
    OK.append((name, bool(ok), extra))
    print(("  OK   " if ok else "  FAIL ") + name + ("  " + str(extra) if extra else ""))


def pump(sec):
    t = time.time()
    while time.time() - t < sec:
        app.processEvents()
        time.sleep(0.02)


mons = recorder.list_monitors()
print("屏幕：", [m["label"] for m in mons])
target = recorder._pick_monitor(mons, 2 if len(mons) > 2 else 0)

# 假的录制工具条（红底白字，抓拍图里一眼能看出来）
bar = QLabel("REC 00:03")
bar.setStyleSheet("background:#c0392b; color:#fff; font-size:20px; padding:8px;")
bar.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.Tool)
bar.setGeometry(120, 120, 260, 60)
bar.show()
pump(0.4)

g = storage.Guide(name="snapmon")
g.save()

rec = recorder.ClipRecorder()
mask = BarMask().bind(bar)
ui_req = []


def on_ui_req():
    ui_req.append(1)


rec.snap_ui_requested.connect(on_ui_req)

rec.start(g, max_seconds=4, fps=8, fmt="mp4", monitor=int(target["index"]),
          mask=mask, audio=False)
pump(0.8)
rec.request_snapshot()
for _ in range(60):
    pump(0.1)
    if ui_req:
        break
rec.stop()
pump(1.2)

# 信号到了 → 按主窗口/编辑器的真实流程弹主功能抓拍
# （start_recording_snap → SnapOverlay.start(grabber=grab_clean)）
ov = None
try:
    check("录制线程发了抓拍 UI 请求", bool(ui_req), "收到 %d 次" % len(ui_req))
    ov = SnapOverlay()
    ok = ov.start("rect", mon_index=int(target["index"]),
                  grabber=mask.grab_clean)
    check("覆盖层抓到冻结帧", bool(ok) and ov._img is not None)
    if ov._img is not None:
        img = ov._img
        check("冻结帧不是合并屏（尺寸=所选屏）",
              (img.width, img.height) == (target["width"], target["height"]),
              "%dx%d vs %dx%d" % (img.width, img.height,
                                  target["width"], target["height"]))
        check("冻结帧不是空白/纯色",
              len(set(img.resize((40, 40)).tobytes())) > 5,
              str(len(set(img.resize((40, 40)).tobytes()))))
finally:
    try:
        if ov is not None:
            ov.close()
    except Exception:
        pass
    try:
        bar.close()
    except Exception:
        pass

bad = [n for n, ok, _ in OK if not ok]
print("\n%d 项，通过 %d，失败 %d" % (len(OK), len(OK) - len(bad), len(bad)))
sys.exit(1 if bad else 0)
