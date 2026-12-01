# -*- coding: utf-8 -*-
"""v2.11.1 回归：①工具条"排除捕获"留下黑块 ②工具栏选中态高亮 ③编号点工具。

三个坑，写在这里免得再犯：

  1. **黑块不是透明。** `WDA_EXCLUDEFROMCAPTURE` 被合成器排除的窗口，在部分抓屏
     路径（GDI / 第三方截图工具 / 某些驱动）上会渲染成**一整块纯黑**。旧逻辑
     “接缝不符就原样返回”会把这块黑直接封进步骤图 —— 比露出工具条难看得多。
     现在：接缝不符但该区域是纯黑 → 照样贴底片；`scrub()` 再兜一层。

  2. **`#RibbonBtn:checked` 原来一条样式都没有。** 按钮 checked 了，但画面上跟
     没选中一模一样 → 用户说“激活了看不出来”。现在实心主题色 + 白字 + 白图标。

  3. **“编号点”藏在标注页的动作栏深处**，用户根本找不到。现在直接摆进绘图
     工具行第 2 位（紧跟指针），并且 `_check_tool()` 统一点亮。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_v2111_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402

OK = []


def check(label, ok, extra=""):
    OK.append((label, bool(ok)))
    print("  %-50s %s %s" % (label, "OK" if ok else "FAIL", extra))


# ====================================================================
# 1. 主题：选中态必须有实心底色（否则 checked 看不出来）
# ====================================================================
def test_theme_checked():
    print("[1] 主题 QSS：「工具行选中」和「抓拍条选中」都要有实心底色")
    from app.ui import theme
    qss = theme.QSS
    i = qss.find("#RibbonBtn:checked")
    check("#RibbonBtn:checked 有样式", i >= 0)
    if i >= 0:
        block = qss[i:i + 200]
        check("选中底色是主题色", theme.ACCENT in block.split("}")[0],
              block.split("}")[0].strip().replace("\n", " ")[:60])
        check("选中文字是白色", "#ffffff" in block.split("}")[0])
    check("悬停时底色变深", "#RibbonBtn:checked:hover" in qss
          and theme.ACCENT_DARK in qss[qss.find("#RibbonBtn:checked:hover"):][:120])

    # 抓拍条（SnapOverlay 自己带样式表，不在全局 QSS 里）
    src = open(os.path.join(ROOT, "app", "ui", "snap_overlay.py"),
               encoding="utf-8").read()
    check("抓拍条选中底色是主题色", "SnapBtn:checked{background:#2eae6a" in src)
    check("抓拍条样式没有被拼到同一行", '}""QPushButton' not in src)


# ====================================================================
# 2. 工具行：编号点进得来、点亮得着、图标会染色
# ====================================================================
def _make_guide():
    from app.core import storage
    g = storage.Guide(name="v2111", category="__test__")
    g.save()
    img = Image.new("RGB", (1600, 900), (244, 246, 248))
    d = ImageDraw.Draw(img)
    d.rectangle([80, 120, 700, 300], fill=(255, 255, 255), outline=(210, 218, 224))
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


def _icon_white_ratio(btn):
    """按钮图标里接近白色的像素占比（染色成功的判据）。"""
    try:
        pm = btn.icon().pixmap(btn.iconSize())
        if pm.isNull():
            return 0.0
        im = pm.toImage()
        w, h = im.width(), im.height()
        if w < 2 or h < 2:
            return 0.0
        hit = tot = 0
        for y in range(0, h, 2):
            for x in range(0, w, 2):
                c = im.pixelColor(x, y)
                if c.alpha() < 24:
                    continue
                tot += 1
                if c.red() > 230 and c.green() > 230 and c.blue() > 230:
                    hit += 1
        return (hit / float(tot)) if tot else 0.0
    except Exception:
        return 0.0


def test_tool_row():
    print("[2] 工具行：「编号点」在第 2 位，点亮后图标染白、其余熄灭")
    from PySide6.QtWidgets import QApplication
    from app.ui import editor as edmod

    app = QApplication.instance() or QApplication([])
    keys = [k for k, _i, _t in edmod.ANNOT_TOOLS]
    check("ANNOT_TOOLS 含 badge", "badge" in keys)
    check("badge 紧跟指针（第 2 位）", keys[:2] == ["pointer", "badge"], str(keys[:3]))
    check("badge 图标 badge_dot 存在",
          os.path.exists(os.path.join(ROOT, "app", "ui", "icons", "badge_dot.svg")))

    g = _make_guide()
    ed = edmod.StepEditor(g.guid)
    ed.show()
    app.processEvents()

    bad = ed._tool_buttons.get("badge")
    check("工具行里真有这个按钮", bad is not None)
    if bad is not None:
        check("图标不是空图", not bad.icon().isNull())
        check("提示文案说清「不是画序号」", "不是画序号" in bad.toolTip(),
              bad.toolTip()[:30])

    # 选中 badge
    ed._set_tool("badge")
    app.processEvents()
    check("badge 被点亮", bad is not None and bad.isChecked())
    others = [k for k, b in ed._tool_buttons.items() if b.isChecked() and k != "badge"]
    check("其余工具全部熄灭", not others, str(others))
    if bad is not None:
        ratio = _icon_white_ratio(bad)
        check("选中图标染成白色", ratio > 0.25, "白占比 %.2f" % ratio)

    # 切回指针：badge 熄灭、图标复原
    ed._set_tool("pointer")
    app.processEvents()
    check("切走后 badge 熄灭", bad is not None and not bad.isChecked())
    if bad is not None:
        ratio2 = _icon_white_ratio(bad)
        check("图标颜色复原（不再全白）", ratio2 < 0.25, "白占比 %.2f" % ratio2)

    # 画布也要跟着换工具（避免"按钮亮了但画布还在画箭头"）
    ed.ribbon.setCurrentIndex(edmod.TAB_DRAW)
    app.processEvents()
    ed._set_tool("badge")
    app.processEvents()
    tool = getattr(ed._canvas, "tool", None) if ed._canvas is not None else None
    check("画布工具同步为 badge", tool == "badge", "tool=%s" % tool)
    ed._set_tool("arrow")
    app.processEvents()
    ed.close()


# ====================================================================
# 3. 黑块判定 / 清洗 / 贴片例外
# ====================================================================
BAR = (40, 60, 200, 88)          # 工具条在 320×200 画面里的位置
MON = {"left": 0, "top": 0, "width": 320, "height": 200}


def _plate(w=320, h=200):
    img = Image.new("RGB", (w, h), (238, 242, 240))
    d = ImageDraw.Draw(img)
    for i in range(5):
        y = 20 + i * 30
        d.rectangle([12, y, w - 12, y + 18], fill=(255, 255, 255),
                    outline=(214, 222, 218))
    return img


def _with_bar(base):
    img = base.copy()
    ImageDraw.Draw(img).rectangle(list(BAR), fill=(196, 44, 44))
    return img


def _with_black(base):
    img = base.copy()
    ImageDraw.Draw(img).rectangle(list(BAR), fill=(0, 0, 0))
    return img


class FakeWin:
    def __init__(self):
        self.visible = True

    def isVisible(self):
        return self.visible

    def hide(self):
        self.visible = False

    def show(self):
        self.visible = True

    def raise_(self):
        pass


class Grabber:
    def __init__(self, plate, shown):
        self.plate, self.shown, self.win = plate, shown, None

    def __call__(self, mon=None):
        if self.win is not None and self.win.visible:
            return self.shown.copy()
        return self.plate.copy()


def make_mask(plate=None, shown=None, pad=10):
    from app.core import mask as maskmod
    plate = plate or _plate()
    shown = shown or _with_bar(plate)
    win = FakeWin()
    bm = maskmod.BarMask(pad_x=pad, pad_y=pad).bind(win)
    g = Grabber(plate, shown)
    g.win = win
    bm._grab_frame = g
    return bm, win, plate, shown


def test_looks_black():
    print("[3] _looks_black：纯黑块认得出，正常画面不误判")
    from app.core.mask import _looks_black
    plate = _plate()
    check("纯黑块 → True", _looks_black(_with_black(plate), BAR))
    check("正常画面 → False", not _looks_black(plate, BAR))
    check("彩色工具条 → False", not _looks_black(_with_bar(plate), BAR))
    # 白底黑字（大片黑但只是笔画）：黑像素占比很低，不能当黑块
    doc = Image.new("RGB", (320, 200), (252, 252, 250))
    d = ImageDraw.Draw(doc)
    for i in range(8):
        d.line([(20, 24 + i * 20), (300, 24 + i * 20)], fill=(0, 0, 0), width=2)
    check("白底黑字 → False", not _looks_black(doc, (0, 0, 320, 200)))
    # 标定出的内框总比真实黑块大一圈：只要黑占多数就要认（这是 v2.11.1 的核心）
    bigger = (BAR[0] - 8, BAR[1] - 8, BAR[2] + 8, BAR[3] + 8)
    check("框比黑块大一圈 → 仍认得出", _looks_black(_with_black(plate), bigger))
    check("太小的框 → False", not _looks_black(plate, (10, 10, 12, 12)))


def test_apply_black_exception():
    print("[4] 贴片例外：接缝不符但区域是黑块 → 照样贴底片")
    bm, win, plate, shown = make_mask()
    bm.calibrate(MON)
    # 桌面滚动了（接缝必然不符），工具条那块被系统填成纯黑
    rolled = _with_black(shown).transform(shown.size, Image.AFFINE,
                                         (1, 0, 0, 0, 1, 12), resample=Image.NEAREST)
    ImageDraw.Draw(rolled).rectangle(list(BAR), fill=(0, 0, 0))   # 滚完还是黑块
    out = bm.apply(rolled.copy())
    inside = (BAR[0] + 20, BAR[1] + 10)
    check("黑块被底片盖掉",
          out.getpixel(inside) != (0, 0, 0), str(out.getpixel(inside)))
    check("盖上去的是桌面内容（不是黑）",
          sum(out.getpixel(inside)) > 300, str(out.getpixel(inside)))
    check("标记了 stale（好让 UI 重标定）", bm.stale)


def test_apply_normal_reject():
    print("[5] 贴片照旧：接缝不符且不是黑块 → 原样返回（N2 不倒退）")
    bm, win, plate, shown = make_mask()
    bm.calibrate(MON)
    changed = shown.transform(shown.size, Image.AFFINE,
                              (1, 0, 0, 0, 1, 12), resample=Image.NEAREST)
    before = changed.tobytes()
    out = bm.apply(changed)
    check("画面一个像素都没改", out.tobytes() == before)
    check("stale 也被标记", bm.stale)


def test_scrub():
    print("[6] scrub：hide 没生效时，黑块也要被盖成桌面")
    bm, win, plate, shown = make_mask()
    bm.calibrate(MON)
    black = _with_black(plate)
    out = bm.scrub(black.copy())
    inside = (BAR[0] + 20, BAR[1] + 10)
    check("黑块被盖成桌面", out.getpixel(inside) == plate.getpixel(inside),
          "%s vs %s" % (out.getpixel(inside), plate.getpixel(inside)))
    check("远处像素不动", out.getpixel((300, 190)) == black.getpixel((300, 190)))
    # 非黑块：一个像素都不许动（否则正常画面也被"洗"了）
    normal = _with_bar(plate)
    before = normal.tobytes()
    out2 = bm.scrub(normal.copy())
    check("非黑块原样返回", out2.tobytes() == before)
    # 尺寸对不上：不碰
    odd = _with_black(Image.new("RGB", (640, 400), (200, 200, 200)))
    before3 = odd.tobytes()
    check("帧尺寸不符 → 不碰", bm.scrub(odd).tobytes() == before3)


# ====================================================================
# 4. capture：没标定上时要走物理隐藏重抓，绝不把工具条/黑块当成品
# ====================================================================
class FakeShot:
    def __init__(self, img):
        self.size = img.size
        self.rgb = img.tobytes()


class FakeSct:
    def __init__(self, img):
        self.img = img
        self.monitors = [dict(MON), dict(MON)]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def grab(self, mon):
        return FakeShot(self.img)


class FakeMask:
    """没标定上的遮罩：covers() 恒 False，只能物理隐藏抓。"""

    def __init__(self, clean):
        self.clean = clean
        self.grabs = 0
        self.seam_fails = 0

    def set_frame_monitor(self, mon):
        pass

    def covers(self):
        return False

    def calibrate(self, mon):
        return False

    def apply(self, img):
        return img

    def grab_clean(self, mon=None):
        self.grabs += 1
        return self.clean.copy()


def test_capture_uncalibrated():
    print("[7] capture：没标定上 → 物理隐藏重抓，落盘的图里没有黑块")
    from PySide6.QtWidgets import QApplication
    from app.core import capture as capmod

    QApplication.instance() or QApplication([])
    g = _make_guide()
    clean = _plate()                 # 工具条真隐藏后抓到的（干净的）画面
    dirty = _with_black(clean)       # 实际抓屏拿到的（带黑块的）
    fm = FakeMask(clean)

    eng = capmod.CaptureEngine()
    eng._guide = g
    eng.mask = fm
    eng._beep = False
    eng._busy = False
    eng._paused = False
    eng._manual_pause = False

    orig = capmod.mss.mss
    capmod.mss.mss = lambda *a, **k: FakeSct(dirty)
    try:
        eng._capture(None, None, True)     # manual=True：跳过暂停/工具条判定
    finally:
        capmod.mss.mss = orig

    check("确实走了物理隐藏抓", fm.grabs >= 1, "grabs=%d" % fm.grabs)
    check("新增了一页", len(g.steps) == 2, "steps=%d" % len(g.steps))
    if len(g.steps) == 2:
        st = g.steps[-1]
        raw = Image.open(os.path.join(g.steps_dir, st.raw)).convert("RGB")
        inside = (BAR[0] + 20, BAR[1] + 10)
        px = raw.getpixel(inside)
        check("落盘的原图里黑块没了", sum(px) > 300, str(px))
        check("落盘的成品图也干净", os.path.exists(
            os.path.join(g.steps_dir, st.image)))


# ====================================================================
def main():
    test_theme_checked()
    test_tool_row()
    test_looks_black()
    test_apply_black_exception()
    test_apply_normal_reject()
    test_scrub()
    test_capture_uncalibrated()

    bad = [l for l, ok in OK if not ok]
    print("\n%d 项，通过 %d，失败 %d" % (len(OK), len(OK) - len(bad), len(bad)))
    if bad:
        for l in bad:
            print("  FAIL:", l)
        print("V2111 TEST FAILED")
        return 1
    print("V2111 TEST OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
