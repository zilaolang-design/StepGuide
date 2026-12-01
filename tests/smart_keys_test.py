# -*- coding: utf-8 -*-
"""智能键盘处理 + 中/右键专属颜色 + 步骤图键帽（v2.11.6）。

用户反馈「中键、右键、键盘按键快捷键抓取还是不正常」，要求：
  · 中键、右键用不同颜色标识（不再是同一个红）；
  · 键盘快捷键「智能处理」：只认真快捷键，打字不刷屏，组合键顺序统一，
    半自动抓拍能带回最近一次快捷键，同一操作不重复挂键帽。
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_smartkeys_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from pynput import keyboard as kb  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-52s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def sheet(w=800, h=500):
    img = Image.new("RGB", (w, h), (248, 249, 250))
    ImageDraw.Draw(img).rectangle([30, 30, w - 30, h - 30],
                                  fill=(255, 255, 255),
                                  outline=(220, 224, 228), width=2)
    return img


def count_color(img, box, pred):
    x0, y0, x1, y1 = [int(v) for v in box]
    px = img.crop((x0, y0, x1, y1)).convert("RGB").tobytes()
    return sum(1 for i in range(0, len(px) - 2, 3)
               if pred(px[i], px[i + 1], px[i + 2]))


# ======================================================================
# 1. 智能判定
# ======================================================================
def test_smart_rules():
    print("[1] keycap 智能判定：真快捷键 vs 打字")
    from app.core import keycap
    cases = [
        ("A", False), ("1", False), (" ", False), ("Space", False),
        ("Shift + A", False), ("Shift + B", False),
        ("Enter", True), ("F5", True), ("Delete", True), ("↑", True),
        ("Ctrl + S", True), ("Ctrl + Shift + S", True),
        ("Alt + F4", True), ("Win + D", True), ("Shift + Enter", True),
    ]
    for txt, want in cases:
        check("%-20s → %s" % (txt, want),
              keycap.is_shortcut(txt) == want, str(keycap.is_shortcut(txt)))
    now = 10.0
    marks = [(9.9, "A"), (9.8, " "), (9.5, "Ctrl + C"),
             (9.2, "Ctrl + C"), (8.8, "F5")]
    rows = keycap.recent_shortcuts(marks, now=now, window=2.0, limit=3)
    check("近期键过滤打字并去重",
          [t for _ts, t in rows] == ["F5", "Ctrl + C"], str(rows))
    check("窗口外的键被丢掉",
          keycap.recent_shortcuts(marks, now=20.0, window=2.0) == [])


# ======================================================================
# 2. capture：组合键、修饰键状态、F10 智能回带、防重复
# ======================================================================
def test_capture_smart():
    print("[2] capture：组合键顺序 / 打字不刷 / 半自动回带 / 不重复")
    from app.core.capture import AUTO, SEMI, CaptureEngine
    eng = CaptureEngine()
    eng.running = True
    eng.mode = AUTO
    eng._busy = False
    eng._beep = False
    eng._hk_start = eng._hk_capture = eng._hk_clip = None
    got = []
    eng._capture = lambda keys, click, manual: got.append(
        {"keys": keys, "click": click, "manual": manual})
    # 组合键默认挂起等点击；这里同步提交，专测智能判定（挂起合并由
    # combo_ops_test.py 覆盖）
    eng._queue_combo = lambda combo: got.append(
        {"keys": combo, "click": None, "manual": False})

    # Ctrl + Shift + S：按住两个修饰键，顺序固定
    eng._on_press(kb.Key.ctrl_l)
    eng._on_press(kb.Key.shift_l)
    eng._on_press(kb.KeyCode.from_char("s"))
    check("组合键顺序统一",
          len(got) == 1 and got[0]["keys"] == "Ctrl + Shift + S", str(got))
    eng._on_release(kb.Key.ctrl_l)
    eng._on_release(kb.Key.shift_l)
    check("修饰键全部松开", eng._mods() == set(), str(eng._mods()))

    # 打字：字母、空格、标点、Shift+字母 都不记
    n0 = len(got)
    for key in (kb.KeyCode.from_char("h"), kb.Key.space,
                kb.KeyCode.from_char("i"), kb.KeyCode.from_char("!")):
        eng._on_press(key)
    check("打字（含空格/标点）不记步骤", len(got) == n0, str(len(got) - n0))
    eng._on_press(kb.Key.left)      # 方向键是操作
    check("方向键单按记一步",
          len(got) == n0 + 1 and got[-1]["keys"] == "←", str(got[-1:]))

    # 按了组合键又立刻点击 → 键帽串把键盘和鼠标合成一条（v2.11.7）
    eng._on_press(kb.Key.ctrl_l)
    eng._on_press(kb.KeyCode.from_char("v"))
    eng._on_release(kb.Key.ctrl_l)
    eng._on_click(200, 150, __import__("pynput").mouse.Button.left, True)
    check("键盘+鼠标合成一步",
          got[-1]["click"] is not None
          and got[-1]["keys"] == "Ctrl + V + 左键", str(got[-1]))

    # 半自动 F10：2 秒窗口内最近一次真快捷键自动并进抓拍
    eng.mode = SEMI
    eng._recent.clear()
    eng._recent.append((time.time() - 1.2, "Ctrl + Shift + S"))
    eng._last_click = None
    eng._manual_capture()
    check("F10 抓拍智能回带最近快捷键",
          got[-1]["keys"] == "Ctrl + Shift + S", str(got[-1]))
    eng._recent.clear()
    eng._recent.append((time.time() - 1.2, "A"))
    eng._manual_capture()
    check("F10 不会把打字字母带进键帽", got[-1]["keys"] == "", str(got[-1]))


# ======================================================================
# 3. recorder / editor：录屏键帽与现场步骤的智能过滤
# ======================================================================
def test_recorder_smart():
    print("[3] recorder/editor：打字不弹键帽、组合键写进现场步骤")
    from app.core.recorder import ClipRecorder
    rec = ClipRecorder()
    for name in ("A", " ", "1", "S"):
        rec._key_down(name)
    check("打字不进键帽队列", rec._keys == [], str(rec._keys))
    rec._key_down("Ctrl")
    rec._key_down("S")
    rec._key_up("Ctrl")
    check("组合键进键帽队列",
          rec._keys and rec._keys[-1][1] == "Ctrl + S", str(rec._keys))
    rec._key_down("Enter")
    check("功能键进键帽队列",
          rec._keys and rec._keys[-1][1] == "Enter", str(rec._keys))

    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)
    from app.core import storage
    from app.ui.editor import StepEditor
    g = storage.Guide(name="智能键", category="__test__")
    g.save()
    ed = StepEditor(g.guid)
    ed.reload(0)
    app.processEvents()
    ed.recorder._keys = [(time.time() - 0.2, "A"), (time.time() - 0.1, " ")]
    check("打字不会被写进现场步骤 keys", ed._clip_recent_keys() == "",
          ed._clip_recent_keys())
    ed.recorder._keys.append((time.time(), "Ctrl + P"))
    check("真快捷键被写进现场步骤 keys",
          ed._clip_recent_keys() == "Ctrl + P", ed._clip_recent_keys())
    ed.close()


# ======================================================================
# 4. 颜色区分 + 步骤图键帽
# ======================================================================
def test_colors_and_keycaps():
    print("[4] 右键紫 / 中键青蓝 / 左键主题红；左下角真键帽")
    from app.core.annotate import BTN_COLORS, _btn_tag_layer, annotate
    check("右键与中键颜色不同",
          BTN_COLORS["right"] != BTN_COLORS["middle"],
          str(BTN_COLORS))
    tag = _btn_tag_layer("右键", 16, color=BTN_COLORS["right"])
    check("键名签尺寸正常（宽高单位不混用）",
          tag.width >= 40 and tag.height >= 20, str(tag.size))
    img = sheet()
    zone = (240, 100, 520, 380)
    out_r = annotate(img, clicks=[{"x": 380, "y": 240, "n": 1,
                                   "btn": "right"}])
    out_m = annotate(img, clicks=[{"x": 380, "y": 240, "n": 1,
                                   "btn": "middle"}])
    out_l = annotate(img, clicks=[{"x": 380, "y": 240, "n": 1}])
    # 紫：R~142 G~68 B~173；青蓝：R~22 G~135 B~196
    purple = lambda r, g, b: 100 < r < 190 and g < 120 and b > 140
    cyan = lambda r, g, b: r < 90 and 90 < g < 190 and b > 150
    check("右键标识是紫色", count_color(out_r, zone, purple) > 60,
          str(count_color(out_r, zone, purple)))
    check("中键标识是青蓝色", count_color(out_m, zone, cyan) > 60,
          str(count_color(out_m, zone, cyan)))
    check("左键仍是主题红（没有专属色）",
          count_color(out_l, zone, purple) < 10
          and count_color(out_l, zone, cyan) < 10)
    check("同一页两种键颜色互不串",
          count_color(out_r, zone, cyan) < 20
          and count_color(out_m, zone, purple) < 20)

    # 键帽徽标：Ctrl / + / S 三个深色键帽（而不是一个橙色文字牌）
    out_k = annotate(img, clicks=[], number=1, keys_text="Ctrl + S")
    out_step = annotate(img, clicks=[], number=1)
    left_bottom = (0, 380, 420, 500)
    dark = lambda r, g, b: r < 90 and g < 100 and b < 110
    orange = lambda r, g, b: r > 170 and 40 < g < 130 and b < 90
    check("快捷键显示成深色键帽串",
          count_color(out_k, left_bottom, dark) > 400,
          str(count_color(out_k, left_bottom, dark)))
    check("默认「第 N 步」仍是橙色文字牌",
          count_color(out_step, left_bottom, orange) > 400
          and count_color(out_step, left_bottom, dark) < 100,
          "%d/%d" % (count_color(out_step, left_bottom, orange),
                     count_color(out_step, left_bottom, dark)))


def main():
    test_smart_rules()
    test_capture_smart()
    test_recorder_smart()
    test_colors_and_keycaps()
    print()
    if FAILS:
        print("FAIL (%d):" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
