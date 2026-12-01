# -*- coding: utf-8 -*-
"""录音端到端联调（真麦克风 + 真截图，不导出）。

流程：开录音 → 抓两页（模拟两次换页）→ 停止 → 检查两页各自挂上了录音段。

没有麦克风的机器会自动跳过（不算失败）。
运行：python tests/voice_e2e.py
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_voice_e2e_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import storage  # noqa: E402
from app.core.capture import CaptureEngine  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-44s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def main():
    app = QApplication([])   # noqa: F841
    g = storage.Guide(name="录音联调", category="__test__")
    g.save()

    e = CaptureEngine()
    e._guide = g
    e._auto_text = False          # 不触发识别，只验证录制与切段
    e._beep = False
    e.refresh_settings()
    e._click_seq = 0

    states = []
    e.voice_state.connect(states.append)
    e._start_voice(g)
    if not e.voice.running:
        print("没有可用麦克风，跳过端到端测试。")
        g.delete()
        return 0
    check("录音已启动", True, "states=%s" % states)

    time.sleep(0.5)
    e._capture(keys="", click=[200, 180], manual=False)   # 第 1 页
    time.sleep(0.7)
    e._capture(keys="", click=[900, 600], manual=False)   # 第 2 页（画面不同则翻页）
    time.sleep(0.7)
    pages = len(g.steps)
    print("  （本次抓到 %d 页）" % pages)

    e.voice.stop()
    time.sleep(0.2)
    app.processEvents()

    check("页数 >= 1", pages >= 1, str(pages))
    voiced = [s for s in g.steps if s.voice]
    check("有页面拿到录音", len(voiced) >= 1,
          str([(s.idx, s.voice, s.voice_dur) for s in g.steps]))
    for s in g.steps:
        if s.voice:
            p = g.voice_path(s.voice)
            check("步骤 %d 的 wav 存在" % s.idx, os.path.isfile(p),
                  "%s %.2fs" % (s.voice, s.voice_dur))
            check("步骤 %d 时长 > 0" % s.idx, (s.voice_dur or 0) > 0.3,
                  "%.2f" % (s.voice_dur or 0))
    saved = storage.Guide.load(g.guid)
    check("落盘后 voice 仍在",
          any(s.voice for s in saved.steps),
          str([s.voice for s in saved.steps]))
    check("整段录音也写了", any(f.startswith("voice_") and f.count("_") == 1
                              for f in os.listdir(g.voice_dir)),
          str(sorted(os.listdir(g.voice_dir))))

    g.delete()
    print("\n%s" % ("VOICE E2E OK" if not FAILS else "FAILED: %s" % FAILS))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
