# -*- coding: utf-8 -*-
"""右键/中键/键盘按键展示（v2.11.4）。

之前只有左键会被记录、标注和展示；右键（弹菜单）和中键在教程里同样是
操作，键盘按键（Enter/Esc/F5/方向键…）也该在步骤图和录屏画面里露出。

覆盖：
1. annotate：clicks 带 btn=right/middle → 点击点旁画深色键名签；left/旧数据不画；
2. cursor.compose：录屏点击环旁贴键名签（随环消失）；
3. recorder._check_page：换页事件 rels 带按钮名（现场步骤透传用）；
4. capture：三键都记步骤（click 带 btn）；AUTO 模式功能单键也记一步，
   纯打字（字母）不记、Shift+Enter 组合正确；
5. editor._on_clip_page：现场步骤透传 btn + 把最近按键写进 Step.keys。
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_btnkey_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from pynput import keyboard as kb  # noqa: E402
from pynput import mouse as ms  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-50s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def pump(app, sec=0.4):
    t = time.time()
    while time.time() - t < sec:
        app.processEvents()
        time.sleep(0.02)


def base_img(w=800, h=500):
    img = Image.new("RGB", (w, h), (250, 250, 250))
    ImageDraw.Draw(img).rectangle([40, 40, w - 40, h - 40],
                                  fill=(255, 255, 255),
                                  outline=(220, 224, 228), width=2)
    return img


def tag_in(img, box):
    """区域里是否存在右键紫 / 中键青蓝（专属标识色；排除主题红与白底）。

    v2.12 起标识层是 4× BOX 面积平均缩回，边缘像素会和白描边混合：
    右键 ``#8e44ad`` 纯色 B-R=31 只比旧的 30 阈值多 1，实测最紫的成品
    像素是 (151,85,179)，B-R=28，旧判据会把「签明明画上了」误判成失败。
    改成「明显偏冷」判据：蓝分量显著高于红、绿，且足够亮。实测
    左键 0 命中、右键 / 中键各 1600~2500 命中，区分度反而更好。
    """
    x0, y0, x1, y1 = [int(v) for v in box]
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(img.width, x1), min(img.height, y1)
    if x1 <= x0 or y1 <= y0:
        return False
    px = img.crop((x0, y0, x1, y1)).convert("RGB").tobytes()
    return any(px[i + 2] > px[i] + 12 and px[i + 2] > 130
               and px[i + 2] > px[i + 1] + 20
               for i in range(0, len(px) - 2, 3))


# ======================================================================
# 1. annotate 键名签
# ======================================================================
def test_annotate_tags():
    print("[1] annotate：右键/中键点击点旁有键名签，左键/旧数据没有")
    from app.core.annotate import annotate
    img = base_img()
    X, Y = 380, 240
    out_l = annotate(img, clicks=[{"x": X, "y": Y, "n": 1}])
    out_r = annotate(img, clicks=[{"x": X, "y": Y, "n": 1, "btn": "right"}])
    out_m = annotate(img, clicks=[{"x": X, "y": Y, "n": 1, "btn": "middle"}])
    # 签在点击点上/下 s*0.42 处（s≈54 → 中心偏移约 ±23，签高约 26）
    zone = (X - 120, Y - 110, X + 120, Y + 110)
    check("右键签出现", tag_in(out_r, zone), "")
    check("中键签出现", tag_in(out_m, zone))
    check("左键无签（画面干净）", not tag_in(out_l, zone))
    check("旧数据（无 btn）无签", not tag_in(out_l, zone))
    # 同页多击：编号 1 左键、编号 2 右键 → 只有一个签
    out2 = annotate(img, clicks=[{"x": 250, "y": 200, "n": 1},
                                 {"x": X, "y": Y, "n": 2, "btn": "right"}])
    check("混合点击只给右键画签", tag_in(out2, zone))


# ======================================================================
# 2. cursor.compose 录屏点击环旁的键名签
# ======================================================================
def test_cursor_tag():
    print("[2] cursor：右键点击环旁贴键名签，左键没有")
    from app.core import cursor
    img = base_img()
    now = time.time()
    out_l = cursor.compose(img, (500, 400), clicks=[(now, 200, 200)],
                           now=now, ring_sec=0.45)
    out_r = cursor.compose(img, (500, 400), clicks=[(now, 200, 200, "right")],
                           now=now, ring_sec=0.45)
    # 环半径 10→36 变化，签贴在环右上；扫环周围一圈
    zone = (200 - 120, 200 - 130, 200 + 120, 200 + 40)
    check("右键签出现", tag_in(out_r, zone))
    check("左键无签", not tag_in(out_l, zone))
    out_m = cursor.compose(img, (500, 400), clicks=[(now, 200, 200, "middle")],
                           now=now, ring_sec=0.45)
    check("中键签出现", tag_in(out_m, zone))
    # 环过期后签也消失（2 元组旧格式走 age 判断）
    out_old = cursor.compose(img, (500, 400), clicks=[(now - 5, 200, 200, "right")],
                             now=now, ring_sec=0.45)
    check("环过期签消失", not tag_in(out_old, zone))


# ======================================================================
# 3. recorder 换页事件带按钮名
# ======================================================================
def test_recorder_rels():
    print("[3] recorder：page_changed 的 rels 带按钮名")
    from app.core import diffimg
    from app.core.recorder import ClipRecorder
    rec = ClipRecorder()
    got = []
    rec.page_changed.connect(lambda img, rels: got.append(rels))
    img0 = base_img(320, 200)
    img1 = img0.copy()
    ImageDraw.Draw(img1).rectangle([10, 10, 300, 180], fill=(30, 90, 60))
    rec._track = True
    rec._last_sig = diffimg.signature(img0)
    rec._events = []
    rec._clicks.append((time.time() - 2.0, 105, 66, "right"))
    rec._check_page(img1, {"left": 0, "top": 0, "width": 320, "height": 200},
                    0.0)
    check("发出换页事件", len(got) == 1, str(len(got)))
    check("rels 是 [x, y, 'right']",
          got and got[0] == [[105, 66, "right"]], str(got))
    # 中键也走同一链路
    rec._last_sig = diffimg.signature(img0)
    rec._events = []
    rec._clicks.clear()
    rec._clicks.append((time.time() - 2.0, 70, 90, "middle"))
    rec._check_page(img1, {"left": 0, "top": 0, "width": 320, "height": 200},
                    0.0)
    check("中键 rels", len(got) == 2 and got[1] == [[70, 90, "middle"]],
          str(got))


# ======================================================================
# 4. capture：三键 + 功能单键
# ======================================================================
def test_capture():
    print("[4] capture：右/中键记步骤；功能单键记一步、打字不记")
    from app.core import storage
    from app.core.capture import AUTO, CaptureEngine
    eng = CaptureEngine()
    eng.running = True
    eng.mode = AUTO
    eng._busy = False
    eng._beep = False
    eng._hk_start = eng._hk_capture = eng._hk_clip = None
    got = []
    eng._capture = lambda keys, click, manual: got.append(
        {"keys": keys, "click": click, "manual": manual})
    # 组合键默认挂起等点击；这里同步提交，专测按键判定（挂起合并由
    # combo_ops_test.py 覆盖）
    eng._queue_combo = lambda combo: got.append(
        {"keys": combo, "click": None, "manual": False})

    eng._on_click(500, 300, ms.Button.left, True)
    eng._on_click(500, 300, ms.Button.right, True)
    eng._on_click(500, 300, ms.Button.middle, True)
    eng._on_click(500, 300, ms.Button.x2, True)      # 侧键忽略
    eng._on_click(500, 300, ms.Button.right, False)  # 松开不算
    check("三键各记一步、侧键/松开忽略", len(got) == 3, str(len(got)))
    check("click 带按钮名",
          [g["click"][2] for g in got] == ["left", "right", "middle"],
          str([g["click"] for g in got]))
    check("_last_click 记按钮", eng._last_click is not None
          and eng._last_click[3] == "middle", str(eng._last_click))

    got.clear()
    eng._on_press(kb.Key.enter)
    check("Enter 单按记一步", len(got) == 1 and got[0]["keys"] == "Enter",
          str(got))
    eng._on_press(kb.KeyCode.from_char("a"))
    check("打字（字母）不记", len(got) == 1, str(len(got)))
    eng._pressed["Shift"] = 1          # 计数式状态（不是 id(key)）
    eng._on_press(kb.KeyCode.from_char("b"))
    check("Shift+字母（打字）不记", len(got) == 1)
    eng._on_press(kb.Key.enter)
    check("Shift+Enter 组合正确",
          len(got) == 2 and got[-1]["keys"] == "Shift + Enter", str(got))
    check("Shift 状态没被 press/release 弄丢", eng._mods() == {"Shift"},
          str(eng._mods()))
    eng._on_release(kb.Key.shift_l)
    check("松开 Shift 后修饰键干净", eng._mods() == set(), str(eng._mods()))
    eng._on_press(kb.Key.f5)
    check("F5 单按记一步", len(got) == 3 and got[-1]["keys"] == "F5")


# ======================================================================
# 5. editor 现场步骤：btn 透传 + 按键写进 keys
# ======================================================================
def test_editor_live_step():
    print("[5] editor：现场步骤带右键 btn 与键帽 keys")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)
    from app.core import render, storage
    from app.ui.editor import StepEditor
    g = storage.Guide(name="三键", category="__test__")
    g.save()
    ed = StepEditor(g.guid)
    ed.reload(0)
    app.processEvents()
    ed.recorder._keys.append((time.time(), "Ctrl + S"))

    img = base_img(640, 360)
    ed._on_clip_page(img, [[300, 180, "right"]])
    pump(app, 0.2)
    gg = ed.guide          # reload 后编辑器里是另一个 Guide 对象
    check("现场步骤已建", len(gg.steps) == 1, str(len(gg.steps)))
    st = gg.steps[0]
    check("clicks 透传 btn", st.clicks and st.clicks[0].get("btn") == "right",
          str(st.clicks))
    # v2.11.7：录屏现场步骤把「键盘 + 鼠标」合成一条键帽串
    check("按键与鼠标合成一条键帽串", st.keys == "Ctrl + S + 右键", st.keys)
    out_path = os.path.join(gg.steps_dir, st.image)
    check("成品图已落盘", os.path.isfile(out_path))
    if os.path.isfile(out_path):
        out = Image.open(out_path).convert("RGB")
        check("成品图上有键名签", tag_in(out, (150, 100, 450, 320)))
    # 同页点击（右键）并入
    ed._on_clip_click(img, [[320, 200, "middle"]])
    pump(app, 0.2)
    check("同页中键并入", len(st.clicks) == 2
          and st.clicks[1].get("btn") == "middle", str(st.clicks))
    ed.close()


def main():
    test_annotate_tags()
    test_cursor_tag()
    test_recorder_rels()
    test_capture()
    test_editor_live_step()
    print()
    if FAILS:
        print("FAIL (%d):" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
