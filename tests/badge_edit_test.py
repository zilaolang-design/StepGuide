# -*- coding: utf-8 -*-
"""截屏上的步骤编号可编辑（增加 / 删除 / 拖动），改完后续编号自动重排。

用户原话：「截屏上的步骤编号做成可以编辑（增加、删除）、在增加或删除后
可以自动改变后续编号的模式！」

覆盖：
  1. 画布布局与导出同一套算法（半径 / 落点一致，所见即所得）
  2. 「加编号点」工具：点一下加一个，编号自动接在最后
  3. 删中间一个 → 后面的往前补号（位置不变、序号重排）
  4. Delete 键删选中编号；Ctrl+Z 撤销
  5. 指针工具下拖动编号改位置（拖动过程不写盘，松手才重烘焙）
  6. 清空编号
  7. 改完立刻重烘焙底图 + 写回 guide（下次打开还是新的）
  8. 「编号点」不进「上次工具」记忆
"""
import hashlib
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_badge_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw                                   # noqa: E402
from PySide6.QtCore import QPoint, Qt                              # noqa: E402
from PySide6.QtTest import QTest                                   # noqa: E402
from PySide6.QtWidgets import QApplication                         # noqa: E402

from app.core import annotate, render, storage                     # noqa: E402
from app.ui.editor import TAB_DRAW, TAB_START, StepEditor          # noqa: E402
from app.ui.theme import QSS                                       # noqa: E402

FAILS = []
APP = QApplication.instance() or QApplication([])
APP.setStyleSheet(QSS)

CLICKS = [{"x": 320, "y": 240, "n": 1},
          {"x": 640, "y": 300, "n": 2},
          {"x": 900, "y": 420, "n": 3}]


def check(label, ok, extra=""):
    print("  %-50s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def pump(sec=0.05):
    end = time.time() + sec
    while time.time() < end:
        APP.processEvents()
        time.sleep(0.01)


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:12]


def make_guide():
    """一页带 3 个点击点的步骤（raw + 烘焙好的成品图）。"""
    g = storage.Guide(name="编号编辑验证", category="__test__")
    g.save()
    img = Image.new("RGB", (1600, 900), (246, 248, 249))
    d = ImageDraw.Draw(img)
    for i in range(4):
        d.rectangle([120 + i * 320, 180, 380 + i * 320, 300],
                    fill=(255, 255, 255), outline=(206, 214, 210))
        d.text((130 + i * 320, 230), "Button %d" % (i + 1), fill=(90, 100, 110))
    fn = g.unique_step_file()
    raw = g.raw_name_of(fn)
    img.save(os.path.join(g.steps_dir, raw), "PNG")
    st = storage.Step(idx=1, image=fn, title="步骤 1", raw=raw,
                      canvas={"w": 1920, "h": 1080, "bg": "#ffffff"},
                      shot_box=[160, 90, 1600, 900],
                      clicks=[dict(c) for c in CLICKS],
                      click=[CLICKS[0]["x"], CLICKS[0]["y"]])
    g.steps.append(st)
    g.save()
    render.rebake_clicks(g, st)          # 成品图先画上 1/2/3
    return g


def main():
    g = make_guide()
    ed = StepEditor(g.guid)
    ed.show()
    pump(0.15)
    ed.ribbon.setCurrentIndex(TAB_DRAW)
    pump(0.2)
    cv = ed._canvas
    check("已进入标注画布", cv is not None)
    if cv is None:
        return 1
    cv.grab()
    pump(0.05)

    def scr(x, y):
        # 每次都读最新的 _scale/_off：重烘焙换底图后画布可能重新适配过
        return QPoint(int(cv._off.x() + x * cv._scale),
                      int(cv._off.y() + y * cv._scale))

    print("\n[1] 布局与导出一致（所见即所得）")
    check("画布读到 3 个编号点", len(cv.clicks) == 3, str(len(cv.clicks)))
    check("底图已烘焙 → 画布不再重复画编号", cv.show_badges is False)
    lay = cv._layout()
    check("布局算出 3 个落点", len(lay) == 3, str(len(lay)))
    s_px = annotate.marker_scale(1600, 72)      # 大屏按宽度等比放大
    want_r = max(9.0, s_px * 0.26) + 4.0
    check("编号圆半径与导出一致", abs(lay[0]["r"] - want_r) < 0.01,
          "%.2f vs %.2f" % (lay[0]["r"], want_r))
    check("编号圆不在点击点上（引到外侧）",
          abs(lay[0]["bx"] - lay[0]["x"]) > 5 and abs(lay[0]["by"] - lay[0]["y"]) > 5)
    check("靠右上角的点会翻转方向",
          lay[2]["bx"] < 1600 - 4, "bx=%.0f" % lay[2]["bx"])

    print("\n[2] 加编号点：点一下加一个，编号接在最后")
    ed._badge_tool()
    pump(0.05)
    check("已切到「编号点」工具", cv.tool == "badge", "tool=%s" % cv.tool)
    before_sha = sha(g.image_path(ed.guide.steps[0]))
    n_before = len(cv.clicks)
    QTest.mouseClick(cv, Qt.LeftButton, Qt.NoModifier, scr(1200, 560))
    pump(0.2)
    check("多了一个编号点", len(cv.clicks) == n_before + 1, str(len(cv.clicks)))
    check("新编号是 4", cv.clicks[-1]["n"] == 4, str(cv.clicks[-1]["n"]))
    check("落点对得上点击位置",
          abs(cv.clicks[-1]["x"] - 1200) < 4 and abs(cv.clicks[-1]["y"] - 560) < 4,
          "%.0f,%.0f" % (cv.clicks[-1]["x"], cv.clicks[-1]["y"]))
    st = ed.guide.steps[0]
    check("已写回 guide（4 个）", len(st.clicks or []) == 4, str(len(st.clicks or [])))
    check("底图已重烘焙（文件变了）", sha(g.image_path(st)) != before_sha)
    check("配置不影响：加完还在编号点工具", cv.tool == "badge")
    baked = Image.open(g.image_path(st)).convert("RGB")
    check("新编号真的画进了成品图（1200,560 附近有红）",
          any(px[0] > 150 and px[1] < 120
              for px in [baked.getpixel((1200 + dx, 560 + dy))
                         for dx in (-6, 0, 6) for dy in (-6, 0, 6)]))

    print("\n[3] 删中间一个 → 后面的自动往前排")
    lay = cv._layout()
    target = lay[1]
    cv.set_tool("pointer")
    pump(0.05)
    QTest.mouseClick(cv, Qt.LeftButton, Qt.NoModifier,
                     scr(target["bx"], target["by"]))
    pump(0.1)
    check("点中编号圆 = 选中它", cv._sel_badge == 1, str(cv._sel_badge))
    keep = (cv.clicks[2]["x"], cv.clicks[2]["y"])
    QTest.keyClick(cv, Qt.Key_Delete)
    pump(0.2)
    check("删掉后剩 3 个", len(cv.clicks) == 3, str(len(cv.clicks)))
    check("编号重排成 1,2,3", [c["n"] for c in cv.clicks] == [1, 2, 3],
          str([c["n"] for c in cv.clicks]))
    check("原第 3 个原地补成第 2 个",
          abs(cv.clicks[1]["x"] - keep[0]) < 0.5
          and abs(cv.clicks[1]["y"] - keep[1]) < 0.5)
    check("guide 里的序号也重排",
          [c["n"] for c in (ed.guide.steps[0].clicks or [])] == [1, 2, 3],
          str([c["n"] for c in (ed.guide.steps[0].clicks or [])]))

    print("\n[4] Ctrl+Z 撤销回 4 个")
    cv.undo()
    pump(0.2)
    check("撤销后回到 4 个", len(cv.clicks) == 4, str(len(cv.clicks)))
    check("guide 也跟着回到 4 个", len(ed.guide.steps[0].clicks or []) == 4,
          str(len(ed.guide.steps[0].clicks or [])))

    print("\n[5] 指针下拖动编号改位置")
    lay = cv._layout()
    p0 = lay[0]
    x0, y0 = cv.clicks[0]["x"], cv.clicks[0]["y"]
    QTest.mousePress(cv, Qt.LeftButton, Qt.NoModifier, scr(p0["bx"], p0["by"]))
    pump(0.05)
    check("按住编号进入拖动", cv._mode == "badge" and cv._badge_drag == 0,
          "mode=%s" % cv._mode)
    check("拖动记的是点击点位置（不是编号圆）",
          abs(cv._badge_from[0] - x0) < 0.5 and abs(cv._badge_from[1] - y0) < 0.5,
          str(cv._badge_from))
    # QTest.mouseMove 在 offscreen 下给的坐标不稳（会少走十几像素），
    # 这里直接喂拖动接口：参数是"鼠标现在在图像坐标的哪儿"，
    # 相对按下点位移多少，编号点就挪多少。
    sx, sy = cv._drag_start
    tx, ty = x0 + 60, y0 + 45
    cv._drag_object(sx + 60, sy + 45)
    pump(0.05)
    check("编号点跟着鼠标移动了",
          abs(cv.clicks[0]["x"] - tx) < 0.5 and abs(cv.clicks[0]["y"] - ty) < 0.5,
          "%.0f,%.0f" % (cv.clicks[0]["x"], cv.clicks[0]["y"]))
    before_release = sha(g.image_path(ed.guide.steps[0]))
    QTest.mouseRelease(cv, Qt.LeftButton, Qt.NoModifier,
                       scr(p0["bx"] + 60, p0["by"] + 45))
    pump(0.25)
    check("松手才重烘焙（拖动过程不写盘）",
          sha(g.image_path(ed.guide.steps[0])) != before_release)
    check("guide 收到新位置",
          abs((ed.guide.steps[0].clicks or [{}])[0].get("x", -1) - tx) <= 1,
          str((ed.guide.steps[0].clicks or [{}])[0].get("x")))
    cv.undo()
    pump(0.15)
    check("撤销拖动回到原位",
          abs(cv.clicks[0]["x"] - x0) < 0.5 and abs(cv.clicks[0]["y"] - y0) < 0.5,
          "%.0f,%.0f" % (cv.clicks[0]["x"], cv.clicks[0]["y"]))

    print("\n[6] 清空编号")
    cv.clear_badges()
    pump(0.25)
    check("画布上清空", len(cv.clicks) == 0, str(len(cv.clicks)))
    check("guide 里也清空", not (ed.guide.steps[0].clicks or []))
    check("step.click 一并清掉", ed.guide.steps[0].click is None,
          str(ed.guide.steps[0].click))
    cv.undo()
    pump(0.2)
    check("撤销后编号回来", len(cv.clicks) == 4, str(len(cv.clicks)))

    print("\n[7] 「编号点」不进「上次工具」记忆")
    ed._set_tool("rect")
    pump(0.05)
    ed._set_tool("badge")
    pump(0.05)
    check("配置仍是 rect", storage.load_config().get("annot_tool_last") == "rect",
          str(storage.load_config().get("annot_tool_last")))

    print("\n[8] 离开标注页后数据仍一致")
    ed.ribbon.setCurrentIndex(TAB_START)
    pump(0.2)
    st = ed.guide.steps[0]
    check("clicks 存了 4 个", len(st.clicks or []) == 4, str(len(st.clicks or [])))
    check("重新载入 guide 还是 4 个",
          len((storage.Guide.load(g.guid).steps[0].clicks or [])) == 4)
    check("成品图有 4 号（1200,560 附近有红）",
          any(px[0] > 150 and px[1] < 120
              for px in [Image.open(g.image_path(st)).convert("RGB").getpixel(
                  (1200 + dx, 560 + dy)) for dx in (-6, 0, 6) for dy in (-6, 0, 6)]))

    ed.close()
    pump(0.05)

    print()
    if FAILS:
        print("失败 %d 项：" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        return 1
    print("BADGE EDIT TEST OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
