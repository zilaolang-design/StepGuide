# -*- coding: utf-8 -*-
"""切到「标注编辑」页签应自动进入绘制状态。

用户反馈：点「标注编辑」后页面还是选中/移动状态，得再点一次工具才能画。
根因是两个：
  1. `_on_ribbon_changed` 里写成了 `idx == 1`，而 1 是「录屏」页签，
     切到标注（TAB_DRAW=2）反而走了"退出标注"分支；
  2. 就算进了标注，默认工具是「指针」，看起来仍像只是选中/可拖动。
这里同时回归这两点。
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_annot_tab_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw                                   # noqa: E402
from PySide6.QtWidgets import QApplication                         # noqa: E402

from app.core import storage                                       # noqa: E402
from app.ui.editor import TAB_DRAW, TAB_REC, TAB_START, StepEditor  # noqa: E402
from app.ui.theme import QSS                                       # noqa: E402

FAILS = []
APP = QApplication.instance() or QApplication([])
APP.setStyleSheet(QSS)


def check(label, ok, extra=""):
    print("  %-52s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def pump(sec=0.05):
    end = time.time() + sec
    while time.time() < end:
        APP.processEvents()
        time.sleep(0.01)


def make_guide():
    g = storage.Guide(name="标注页签验证", category="__test__")
    g.save()
    img = Image.new("RGB", (1600, 900), (244, 246, 248))
    ImageDraw.Draw(img).text((60, 120), "step 1", fill=(90, 100, 110))
    fn = g.unique_step_file()
    raw = g.raw_name_of(fn)
    img.save(os.path.join(g.steps_dir, raw), "PNG")
    img.save(os.path.join(g.steps_dir, fn), "PNG")
    g.steps.append(storage.Step(
        idx=1, image=fn, title="步骤 1", raw=raw,
        canvas={"w": 1920, "h": 1080, "bg": "#ffffff"},
        shot_box=[160, 90, 1600, 900]))
    g.save()
    return g


def main():
    g = make_guide()
    ed = StepEditor(g.guid)
    ed.show()
    pump(0.15)

    print("[1] 切到「标注编辑」= 进入编辑且工具是绘制类")
    check("初始不在标注画布", ed._canvas is None)
    ed.ribbon.setCurrentIndex(TAB_DRAW)
    pump(0.15)
    check("已进入标注画布", ed._canvas is not None)
    tool = getattr(ed._canvas, "tool", None) if ed._canvas is not None else None
    check("默认工具不是「指针」", tool not in (None, "pointer"), "tool=%s" % tool)
    check("默认工具是箭头", tool == "arrow", "tool=%s" % tool)
    check("松开鼠标就能直接画（画布处于编辑态）",
          bool(getattr(ed._canvas, "anns", None) is not None))

    print("[2] 换工具后记住，下次进标注仍用它")
    ed._set_tool("rect")
    pump(0.05)
    check("当前工具是矩形", ed._canvas.tool == "rect")
    ed.ribbon.setCurrentIndex(TAB_START)
    pump(0.1)
    check("离开标注页后画布已收", ed._canvas is None)
    ed.ribbon.setCurrentIndex(TAB_DRAW)
    pump(0.15)
    check("再进标注沿用上次工具", ed._canvas is not None
          and ed._canvas.tool == "rect", "tool=%s" % (
              ed._canvas.tool if ed._canvas else None))
    check("配置里记住了 annot_tool_last",
          storage.load_config().get("annot_tool_last") == "rect",
          str(storage.load_config().get("annot_tool_last")))

    print("[3] 回归：切「录屏」页不能误进标注（老 bug：idx==1）")
    ed.ribbon.setCurrentIndex(TAB_START)
    pump(0.1)
    ed.ribbon.setCurrentIndex(TAB_REC)
    pump(0.12)
    check("录屏页没有创建标注画布", ed._canvas is None)
    check("录屏页签索引确实是 1", TAB_REC == 1, "TAB_REC=%d" % TAB_REC)

    print("[4] 指针不写入「上次工具」（避免又回到画不了的状态）")
    ed.ribbon.setCurrentIndex(TAB_DRAW)
    pump(0.15)
    ed._set_tool("pointer")
    pump(0.05)
    check("配置没被指针覆盖",
          storage.load_config().get("annot_tool_last") == "rect",
          str(storage.load_config().get("annot_tool_last")))

    ed.close()
    pump(0.05)

    print()
    if FAILS:
        print("失败 %d 项：" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        return 1
    print("ALL OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
