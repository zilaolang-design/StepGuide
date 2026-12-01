# -*- coding: utf-8 -*-
"""「键盘 + 鼠标」组合操作抓取（v2.11.7）。

典型操作：Ctrl+点击（多选）、Shift+点击（范围选择）、Ctrl+C 后立刻点目标、
按住 Alt 右键。以前要么只抓到点击、要么把快捷键单独记成一步，两者对不上。

做法：按下真快捷键后挂起 0.45 秒；窗口内来点击 → 合并成同一步
（键帽串「Ctrl + C + 右键」＋彩色点击编号）；超时没有点击 → 才提交
为纯快捷键步骤。键帽串统一由 keycap.mouse_combo() 拼接。
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_combo_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from pynput import keyboard as kb  # noqa: E402
from pynput import mouse as ms  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-52s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def make_engine():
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
    return eng, got


def test_mouse_combo():
    print("[1] keycap.mouse_combo：键帽串拼法")
    from app.core import keycap
    cases = [
        ("", "left", ""),
        ("", "right", ""),
        ("Ctrl", "left", "Ctrl + 左键"),
        ("Ctrl + Shift", "right", "Ctrl + Shift + 右键"),
        ("Ctrl + C", "middle", "Ctrl + C + 中键"),
        ("Ctrl + C + 右键", "right", "Ctrl + C + 右键"),   # 不重复追加
    ]
    for keys, btn, want in cases:
        got = keycap.mouse_combo(keys, btn)
        check("%-18s + %-6s" % (keys or "(无)", btn), got == want,
              "'%s'" % got)
    check("中文标签统一", keycap.MOUSE_LABELS ==
          {"left": "左键", "right": "右键", "middle": "中键"})


def test_modifier_click():
    print("[2] 按住修饰键点击：Ctrl+左键 / Ctrl+Shift+右键")
    eng, got = make_engine()
    eng._on_press(kb.Key.ctrl_l)
    eng._on_click(200, 160, ms.Button.left, True)
    check("Ctrl+左键合成一步", len(got) == 1
          and got[0]["keys"] == "Ctrl + 左键"
          and got[0]["click"] == [200, 160, "left"], str(got))
    eng._on_release(kb.Key.ctrl_l)

    eng, got = make_engine()
    eng._on_press(kb.Key.ctrl_l)
    eng._on_press(kb.Key.shift_l)
    eng._on_click(300, 200, ms.Button.right, True)
    check("Ctrl+Shift+右键合成一步", len(got) == 1
          and got[0]["keys"] == "Ctrl + Shift + 右键"
          and got[0]["click"][2] == "right", str(got))
    eng._on_release(kb.Key.ctrl_l)
    eng._on_release(kb.Key.shift_l)


def test_pending_merge():
    print("[3] 先按快捷键再点击：合并成一步，且不再生成独立步骤")
    eng, got = make_engine()
    eng._on_press(kb.Key.ctrl_l)
    eng._on_press(kb.KeyCode.from_char("c"))
    eng._on_release(kb.Key.ctrl_l)
    check("按下后先挂起（还没生成步骤）", len(got) == 0, str(got))
    check("挂起内容是完整组合键", eng._pending
          and eng._pending[0] == "Ctrl + C", str(eng._pending))
    eng._on_click(400, 240, ms.Button.right, True)
    check("键盘+鼠标合成一步", len(got) == 1
          and got[0]["keys"] == "Ctrl + C + 右键"
          and got[0]["click"] == [400, 240, "right"], str(got))
    time.sleep(0.6)   # 定时器已取消，不应再补一步
    check("超时后不再生成独立快捷键步骤", len(got) == 1, str(got))

    print("[4] 超时没点击 → 提交纯快捷键步骤；之后点击不重复挂")
    eng, got = make_engine()
    eng._on_press(kb.Key.ctrl_l)
    eng._on_press(kb.KeyCode.from_char("s"))
    eng._on_release(kb.Key.ctrl_l)
    time.sleep(0.6)
    check("超时自动提交纯快捷键步骤", len(got) == 1
          and got[0]["keys"] == "Ctrl + S" and got[0]["click"] is None,
          str(got))
    eng._on_click(120, 90, ms.Button.left, True)
    check("紧随点击不重复挂上一步的组合键",
          len(got) == 2 and got[-1]["keys"] == "", str(got[-1]))

    print("[5] 打字 + 点击 仍是纯点击；停止后不再补步骤")
    eng, got = make_engine()
    eng._on_press(kb.KeyCode.from_char("a"))
    eng._on_click(120, 90, ms.Button.left, True)
    check("打字不会混进键帽", got and got[-1]["keys"] == "", str(got))
    eng._on_press(kb.Key.f5)
    eng.running = False
    eng._cancel_pending()
    eng._flush_pending("F5")
    check("停止录制后不补挂起的步骤", len(got) == 1, str(got))


def test_consecutive_shortcuts():
    print("[5b] 连按两个快捷键：旧的不能凭空丢掉")
    eng, got = make_engine()
    eng._on_press(kb.Key.ctrl_l)
    eng._on_press(kb.KeyCode.from_char("c"))
    eng._on_press(kb.KeyCode.from_char("v"))
    eng._on_release(kb.Key.ctrl_l)
    check("旧组合键立即独立提交", len(got) == 1
          and got[0]["keys"] == "Ctrl + C" and got[0]["click"] is None,
          str(got))
    check("新组合键继续挂起等点击", eng._pending
          and eng._pending[0] == "Ctrl + V", str(eng._pending))
    eng._on_click(210, 130, ms.Button.right, True)
    time.sleep(0.6)
    check("新串与点击合成一步、旧串不重复", len(got) == 2
          and got[1]["keys"] == "Ctrl + V + 右键", str(got))

    eng, got = make_engine()
    eng._on_press(kb.Key.ctrl_l)
    eng._on_press(kb.KeyCode.from_char("c"))
    eng._on_press(kb.KeyCode.from_char("v"))
    eng._on_release(kb.Key.ctrl_l)
    time.sleep(0.6)
    check("都不点鼠标 → 两条纯快捷键步骤", len(got) == 2
          and [g["keys"] for g in got] == ["Ctrl + C", "Ctrl + V"]
          and all(g["click"] is None for g in got), str(got))

    # 挂起窗口内就按 F9 停止：这一步不能被丢掉
    eng, got = make_engine()
    eng._on_press(kb.Key.ctrl_l)
    eng._on_press(kb.KeyCode.from_char("s"))
    eng._on_release(kb.Key.ctrl_l)
    check("停止前仍挂起", len(got) == 0 and bool(eng._pending), str(got))
    eng.stop()
    check("立刻停止会补上挂起的快捷键步骤", len(got) == 1
          and got[0]["keys"] == "Ctrl + S" and got[0]["click"] is None,
          str(got))
    time.sleep(0.6)
    check("停止后定时器不再补第二步", len(got) == 1, str(got))


def test_semi_f10():
    print("[6] 半自动 F10：按住 Ctrl 右键点击后抓拍")
    from app.core.capture import SEMI
    eng, got = make_engine()
    eng.mode = SEMI
    eng._on_press(kb.Key.ctrl_l)
    eng._on_click(260, 170, ms.Button.right, True)
    check("SEMI 点击只记位置，不立即抓拍", len(got) == 0, str(got))
    eng._manual_capture()
    check("F10 合成 Ctrl + 右键", len(got) == 1
          and got[0]["keys"] == "Ctrl + 右键"
          and got[0]["click"] == [260, 170, "right"], str(got))
    eng._on_release(kb.Key.ctrl_l)


def test_live_step_and_image():
    print("[7] 录屏现场步骤 + 成品图：键帽与彩色点击同框")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)
    from app.core import storage
    from app.ui.editor import StepEditor
    g = storage.Guide(name="组合操作", category="__test__")
    g.save()
    ed = StepEditor(g.guid)
    ed.reload(0)
    app.processEvents()
    ed.recorder._keys.append((time.time(), "Ctrl + Shift + S"))
    img = Image.new("RGB", (640, 360), (250, 250, 250))
    ImageDraw.Draw(img).rectangle([20, 20, 620, 340],
                                  fill=(255, 255, 255))
    ed._on_clip_page(img, [[300, 180, "right"]])
    gg = ed.guide
    check("现场步骤已建", len(gg.steps) == 1)
    st = gg.steps[0]
    check("键帽串含键盘+鼠标",
          st.keys == "Ctrl + Shift + S + 右键", st.keys)
    check("点击仍带按钮名", st.clicks[0].get("btn") == "right")
    path = os.path.join(gg.steps_dir, st.image)
    out = Image.open(path).convert("RGB")
    # 左下角深色键帽 + 点击区紫色标识
    dark = purple = 0
    for x in range(0, 400):
        for y in range(280, 360):
            r, gc, b = out.getpixel((x, y))
            if r < 90 and gc < 100 and b < 110:
                dark += 1
    for x in range(200, 420):
        for y in range(100, 280):
            r, gc, b = out.getpixel((x, y))
            if 100 < r < 190 and gc < 120 and b > 140:
                purple += 1
    check("成品图左下角有键帽", dark > 300, str(dark))
    check("成品图点击标识是右键紫", purple > 50, str(purple))
    ed.close()


def main():
    test_mouse_combo()
    test_modifier_click()
    test_pending_merge()
    test_consecutive_shortcuts()
    test_semi_f10()
    test_live_step_and_image()
    print()
    if FAILS:
        print("FAIL (%d):" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
