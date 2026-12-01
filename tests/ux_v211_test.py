# -*- coding: utf-8 -*-
"""v2.11 交互修复的回归（用户这一轮报的 5 个问题 + 2 个追加需求）。

1. 右下角工具条鼠标落上去「经常性跳动」→ 宽度按最长文案锁死，状态怎么变都不动
2. 「暂停 / 继续」不能顺畅转换 → 只留手动状态，一个入口改全 UI，幂等
3. 录屏时上部中间工具条拖不动 → 能拖、拖完记住位置，下一段还放那儿
4. 步骤编辑器 / 标注编辑里不能粘贴 → Ctrl+V 粘图成新步骤 / 贴成图片标注
5. 序号遮住点击的图标/命令 → 默认「点 + 引线 + 序号」，点击处只一个小点
6. 视频页在列表里显示成「视频页」
7. 录屏鼠标色斑：可开关、白环硬边（v2.11.2 起不再是高斯糊）、只影响光标附近
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_ux211_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw                                   # noqa: E402
from PySide6.QtCore import QEvent, QPointF, Qt                      # noqa: E402
from PySide6.QtGui import QColor, QImage, QMouseEvent                # noqa: E402
from PySide6.QtWidgets import QApplication                          # noqa: E402

from app.core import annotate, cursor, storage                      # noqa: E402
from app.ui.editor import TAB_DRAW, StepEditor                      # noqa: E402
from app.ui.overlay import ClipBar, RecordOverlay                   # noqa: E402
from app.ui.theme import QSS                                        # noqa: E402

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


def make_guide(with_raw=True):
    g = storage.Guide(name="ux 验证", category="__test__")
    g.save()
    img = Image.new("RGB", (1200, 700), (247, 249, 250))
    ImageDraw.Draw(img).rectangle([60, 60, 1140, 640], fill=(255, 255, 255),
                                  outline=(208, 214, 211))
    fn = g.unique_step_file()
    raw = g.raw_name_of(fn) if with_raw else ""
    img.save(os.path.join(g.steps_dir, raw or fn), "PNG")
    if raw:
        img.save(os.path.join(g.steps_dir, fn), "PNG")
    g.steps.append(storage.Step(
        idx=1, image=fn, title="步骤 1", raw=raw,
        canvas={"w": 1920, "h": 1080, "bg": "#ffffff"},
        shot_box=[160, 90, 1200, 700]))
    g.save()
    return g


# ======================================================================
# 1. 悬浮条不跳动
# ======================================================================
def t_bar_geometry():
    print("\n[1] 悬浮条宽度锁死（鼠标压上去不再抖）")
    ov = RecordOverlay()
    ov.show()
    pump(0.15)
    w0, h0 = ov.width(), ov.height()
    check("显示后有宽度", w0 > 100, str(w0))
    check("文字宽度也被锁死",
          ov.text.minimumWidth() == ov.text.maximumWidth() == ov.text.width(),
          "%d/%d" % (ov.text.minimumWidth(), ov.text.maximumWidth()))

    states = [(1, 0, False), (9, 0, False), (10, 1, False), (99, 12, True),
              (999, 88888, False)]
    bad = []
    for pages, clicks, merged in states:
        ov.set_count(pages, clicks, merged)
        pump(0.03)
        if (ov.width(), ov.height()) != (w0, h0):
            bad.append((pages, clicks, merged, ov.width(), ov.height()))
    check("页数/点击数怎么变宽度都不变", not bad, str(bad[:2]))

    ov.set_paused(True)
    pump(0.03)
    check("暂停后宽度不变", (ov.width(), ov.height()) == (w0, h0),
          "%dx%d" % (ov.width(), ov.height()))
    ov._voice_on = True
    ov._voice_secs = 3725
    ov._refresh_text()
    pump(0.03)
    check("麦克风计时并进来后宽度不变", (ov.width(), ov.height()) == (w0, h0),
          "%dx%d" % (ov.width(), ov.height()))
    check("麦克风信息真的进了状态文字", "🎤" in ov.text.text(), ov.text.text()[:40])
    ov.close()


# ======================================================================
# 2. 暂停 / 继续
# ======================================================================
def t_pause_state():
    print("\n[2] 暂停 ↔ 继续（一个入口，点了就变）")
    ov = RecordOverlay()
    ov.show()
    pump(0.1)
    ov.set_count(4, 2, False)
    check("初始是「暂停」", ov.btn_pause.text() == "暂停", ov.btn_pause.text())
    ov.set_paused(True)
    pump(0.03)
    check("暂停后按钮变「继续」", ov.btn_pause.text() == "继续", ov.btn_pause.text())
    check("暂停后圆点变 ⏸", ov.dot.text() == "⏸", ov.dot.text())
    check("暂停后文字说明写清楚", "已暂停" in ov.text.text(), ov.text.text())
    ov.set_paused(True)
    pump(0.02)
    check("重复暂停不会反转", ov.btn_pause.text() == "继续", ov.btn_pause.text())
    ov.set_paused(False)
    pump(0.03)
    check("继续后按钮回「暂停」", ov.btn_pause.text() == "暂停", ov.btn_pause.text())
    check("继续后文字恢复「录制中」", "录制中" in ov.text.text(), ov.text.text())
    ov.set_manual_paused(True)
    pump(0.02)
    check("旧接口等于手动暂停", ov.btn_pause.text() == "继续", ov.btn_pause.text())

    import inspect
    from app.ui.main_window import MainWindow
    src = inspect.getsource(MainWindow._on_toolbar_hover)
    check("悬停不再暂停录制（只记一笔）", "pause" not in src.lower(), src.strip()[:40])
    from app.core import capture
    check("防误记交给引擎的 hover_check 兜底",
          "hover_check" in inspect.getsource(capture))
    ov.close()


# ======================================================================
# 3. 录屏工具条能拖动
# ======================================================================
def send_mouse(w, typ, local, button, buttons):
    ev = QMouseEvent(typ, QPointF(local[0], local[1]),
                     QPointF(w.x() + local[0], w.y() + local[1]),
                     button, buttons, Qt.NoModifier)
    if typ == QEvent.MouseButtonPress:
        w.mousePressEvent(ev)
    elif typ == QEvent.MouseMove:
        w.mouseMoveEvent(ev)
    else:
        w.mouseReleaseEvent(ev)


def t_clipbar_drag():
    print("\n[3] 录屏计时条能拖走（不再压着标题栏）")
    cb = ClipBar()
    cb.show()
    pump(0.1)
    cb.place_top_center()
    pump(0.05)
    p0 = cb.pos()
    send_mouse(cb, QEvent.MouseButtonPress, (20, 20), Qt.LeftButton, Qt.LeftButton)
    send_mouse(cb, QEvent.MouseMove, (20, 120), Qt.NoButton, Qt.LeftButton)
    pump(0.03)
    send_mouse(cb, QEvent.MouseButtonRelease, (20, 120), Qt.LeftButton, Qt.NoButton)
    pump(0.03)
    p1 = cb.pos()
    check("条子被拖动了", p1 != p0, "%s → %s" % (p0, p1))
    check("拖完记住位置", cb._last_pos is not None and cb._last_pos == p1,
          str(cb._last_pos))
    cb.set_elapsed(0.4)          # 第一帧先按最长文案把宽度锁死
    pump(0.05)
    w_before = cb.width()
    cb.set_elapsed(12.7, 15)
    pump(0.03)
    cb.set_elapsed(8888.8, 88888)
    pump(0.03)
    check("计时数字怎么涨，条子宽度都不变", cb.width() == w_before,
          "%d → %d" % (w_before, cb.width()))
    check("计时文字宽度也锁死了",
          cb.text.minimumWidth() == cb.text.maximumWidth() and cb.text.width() > 0,
          "%d/%d" % (cb.text.minimumWidth(), cb.text.maximumWidth()))
    cb.place_top_center()
    pump(0.03)
    check("再显示时回到用户拖到的位置", cb.pos() == p1,
          "%s vs %s" % (cb.pos(), p1))

    # 右下角那条（录制抓拍用）同理：拖过就记住，别每次都弹回默认角
    ov = RecordOverlay()
    ov.show()
    pump(0.1)
    ov.place_bottom_right()
    pump(0.03)
    q0 = ov.pos()
    send_mouse(ov, QEvent.MouseButtonPress, (20, 20), Qt.LeftButton, Qt.LeftButton)
    send_mouse(ov, QEvent.MouseMove, (0, 60), Qt.NoButton, Qt.LeftButton)
    pump(0.03)
    send_mouse(ov, QEvent.MouseButtonRelease, (0, 60), Qt.LeftButton, Qt.NoButton)
    pump(0.03)
    check("右下角条也能拖走", ov.pos() != q0, "%s → %s" % (q0, ov.pos()))
    q1 = ov.pos()
    check("拖完记住位置", ov._last_pos == q1, str(ov._last_pos))
    ov.place_bottom_right()
    pump(0.03)
    # 离屏环境下 screen() 几何是 0,0,800×800，坐标可能是负的；
    # 落在屏外就回默认角，这是设计行为，两种都算对。
    check("再录制时回到拖到的位置（屏外则回默认角）",
          ov.pos() == q1 or ov.pos() == q0, "%s / 拖到 %s / 默认 %s"
          % (ov.pos(), q1, q0))
    ov.close()
    cb.close()


# ======================================================================
# 4. 粘贴
# ======================================================================
def t_paste():
    print("\n[4] Ctrl+V 粘图（步骤编辑器 / 标注画布）")
    g = make_guide()
    ed = StepEditor(g.guid)
    ed.show()
    pump(0.15)
    ed.ribbon.setCurrentIndex(TAB_DRAW)
    pump(0.15)
    cv = ed._canvas
    check("已进标注画布", cv is not None)
    cv.grab()

    qi = QImage(320, 200, QImage.Format_RGB32)
    qi.fill(QColor("#3b6ea5"))
    APP.clipboard().setImage(qi)
    pump(0.03)
    n0 = len(ed.guide.steps)
    check("标注画布 Ctrl+V 贴上图片标注", cv._paste_clipboard() is True)
    imgs = [a for a in cv.anns if a.get("type") == "image"]
    check("画布里多了一个 image 标注", len(imgs) == 1, str(len(imgs)))
    if imgs:
        check("图片落在画布中央附近",
              abs(imgs[0]["box"][0] + imgs[0]["box"][2] / 2
                  - cv.base_img.width() / 2) < 200)

    ed.ribbon.setCurrentIndex(0)      # 回「开始」页（离开标注）
    pump(0.15)
    APP.clipboard().setImage(qi)
    pump(0.03)
    check("编辑器 Ctrl+V 变成新的一步", ed._paste_image_step() is True)
    check("步骤数 +1", len(ed.guide.steps) == n0 + 1,
          "%d → %d" % (n0, len(ed.guide.steps)))
    pasted = [s for s in ed.guide.steps if s.kind == "canvas"]
    check("新步骤是画布页", bool(pasted), str([s.kind for s in ed.guide.steps]))
    if pasted:
        p = Image.open(ed.guide.image_path(pasted[0]))
        check("粘图不被缩小（320×200 原样）", p.size == (320, 200), str(p.size))
        check("画布撑得下整张图",
              pasted[0].canvas["w"] >= 320 and pasted[0].canvas["h"] >= 200,
              str((pasted[0].canvas["w"], pasted[0].canvas["h"])))
    ed.close()
    pump(0.05)


# ======================================================================
# 5. 点 + 引线 + 序号
# ======================================================================
def t_pointer_marker():
    print("\n[5] 编号不再遮住点击的图标（点 + 引线 + 序号）")
    check("默认标识样式就是 pointer", annotate.DEFAULT_STYLE == "pointer",
          annotate.DEFAULT_STYLE)
    check("样式表第一项是「点 + 引线 + 序号」",
          annotate.MARKER_STYLES[0][0] == "pointer",
          str(annotate.MARKER_STYLES[0]))

    W, H = 900, 480
    ICON = (38, 62, 92)
    base = Image.new("RGB", (W, H), (250, 251, 252))
    d = ImageDraw.Draw(base)
    d.rectangle([200, 140, 460, 280], fill=ICON)     # 一颗"图标/按钮"
    click = (330, 210)                              # 点击点正好在它中心

    def coverage(out):
        """点击点周围 61×61 里，有多少像素不再是原来的图标色（=被标识盖住）。"""
        lost = 0
        for px in range(click[0] - 30, click[0] + 31):
            for py in range(click[1] - 30, click[1] + 31):
                c = out.getpixel((px, py))
                if not (abs(c[0] - ICON[0]) < 26 and abs(c[1] - ICON[1]) < 26
                        and abs(c[2] - ICON[2]) < 26):
                    lost += 1
        return lost / 3721.0

    outs = {}
    for style in ("pointer", "cursor"):
        outs[style] = annotate.annotate(base.copy(),
                                        clicks=[{"x": click[0], "y": click[1],
                                                 "n": 1}],
                                        style=style, size=72)
    cov_ptr, cov_cur = coverage(outs["pointer"]), coverage(outs["cursor"])
    check("pointer 只盖住很小一块（<12%%）", cov_ptr < 0.12,
          "%.1f%%" % (cov_ptr * 100))
    check("pointer 明显比旧 cursor 样式挡得少",
          cov_ptr < cov_cur * 0.6,
          "%.1f%% vs %.1f%%" % (cov_ptr * 100, cov_cur * 100))

    lay = annotate.badge_layout([(click[0], click[1], 1)], "pointer", 72,
                                "", (W, H))[0]
    bx, by = int(round(lay["bx"])), int(round(lay["by"]))
    out = outs["pointer"]
    import math

    def reddish(px):
        return px[0] > 150 and px[1] < 130

    # 圆心那一格被白色数字占着，往四周一个半径处取 4 个点更靠谱
    rr = max(6, int(lay["r"] * 0.7))
    ring = [out.getpixel((bx + dx, by + dy))
            for dx, dy in ((0, -rr), (0, rr), (-rr, 0), (rr, 0))]
    check("编号圆画在布局算出的位置（红底）",
          sum(1 for p in ring if reddish(p)) >= 3, str(ring))
    check("编号圆里是白字（圆心是白的）",
          min(out.getpixel((bx, by))) > 200, str(out.getpixel((bx, by))))
    check("编号圆离点击点足够远（图标露出来）",
          math.hypot(bx - click[0], by - click[1]) > 40,
          "%.0f px" % math.hypot(bx - click[0], by - click[1]))
    check("点击点本身仍是个小红点（看得出点在哪）",
          reddish(out.getpixel(click)), str(out.getpixel(click)))
    # 引线：从点击点到编号圆之间取 10 个点，至少要有一半是红的
    hits = 0
    for i in range(1, 11):
        t = i / 11.0
        px = int(round(click[0] + (bx - click[0]) * t))
        py = int(round(click[1] + (by - click[1]) * t))
        if any(reddish(out.getpixel((px + dx, py + dy)))
               for dx, dy in ((0, 0), (0, 1), (1, 0), (0, -1), (-1, 0))):
            hits += 1
    check("引线把点和编号连起来", hits >= 6, "%d/10" % hits)


# ======================================================================
# 6. 视频页标签
# ======================================================================
def t_video_label():
    print("\n[6] 视频页在列表里明确标成「视频页」")
    g = make_guide()
    g.steps.append(storage.Step(idx=2, image="x.png", title="", video="v.mp4",
                                canvas={"w": 1920, "h": 1080, "bg": "#fff"}))
    g.steps.append(storage.Step(idx=3, image="y.png", title="我自己起的名字",
                                video="w.mp4",
                                canvas={"w": 1920, "h": 1080, "bg": "#fff"}))
    g.save()
    ed = StepEditor(g.guid)
    ed.show()
    pump(0.1)
    plain = ed._label(ed.guide.steps[0])
    vid = ed._label(ed.guide.steps[1])
    named = ed._label(ed.guide.steps[2])
    check("普通截图页以步号开头", plain.startswith("01"), plain)
    check("没标题的录屏页直接叫「视频页」", "视频页" in vid and "▶ 视频页" not in vid, vid)
    check("有标题的录屏页追加「▶ 视频页」",
          "我自己起的名字" in named and "▶ 视频页" in named, named)
    ed.close()
    pump(0.05)


# ======================================================================
# 7. 鼠标色斑
# ======================================================================
def t_spot():
    print("\n[7] 录屏鼠标色斑（可关、硬边白环、只在光标附近）")
    base = Image.new("RGB", (400, 300), (120, 122, 126))
    off = cursor.compose(base.copy(), (200, 150), size=26)
    on = cursor.compose(base.copy(), (200, 150), size=26,
                        spot_color="#ffd24a", spot_size=160, spot_alpha=90)
    check("关闭时不画色斑", list(off.getdata()) != list(on.getdata()))
    far = on.getpixel((6, 6))
    check("远处像素不受影响", far == base.getpixel((6, 6)), str(far))
    near = on.getpixel((200 + 55, 150))
    check("光标附近被染成暖色", near[0] - near[2] >= 6, str(near))
    # v2.11.2 起不再是高斯柔边，改成和序号徽标一样的「白环 + 硬边」：
    # 半径 0.45D 处是白描边，再往外 1~2px 直接透明（旧版糊会渗到 20px 外）
    ring = on.getpixel((200 + 72, 150))
    check("外圈是白描边", min(ring) > 190, str(ring))
    # 抗锯齿允许最外 1px 有少量过渡，但 5px 之外必须一个像素都不差
    edge = on.getpixel((200 + 85, 150))
    check("边界是硬的（外面立刻回到背景）", edge == base.getpixel((6, 6)), str(edge))
    # 参数极端值也不该崩
    try:
        cursor.compose(base.copy(), (10, 10), size=26, spot_color="#ff0000",
                       spot_size=8, spot_alpha=255)
        ok = True
    except Exception:
        ok = False
    check("色斑参数取极值不崩", ok)


def main():
    t_bar_geometry()
    t_pause_state()
    t_clipbar_drag()
    t_paste()
    t_pointer_marker()
    t_video_label()
    t_spot()

    print()
    if FAILS:
        print("失败 %d 项：" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        return 1
    print("UX V211 TEST OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
