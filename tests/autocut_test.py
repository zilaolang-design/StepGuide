# -*- coding: utf-8 -*-
"""自动剪辑的量化回归：四类检测器 + 安全线。

判据全部是"给定明确输入，必须切在这里"：
  - 静音：合成一段已知静音位置的 wav，误差不超过 1 帧；
  - 连点：3 次才算重复、2 次（双击）不能剪；
  - 无变化点击：靠真实图像指纹（diffimg），不是打桩；
  - 重复过程：同一串操作走两遍才提案，走一遍不许提案；
  - 安全线：一次最多剪 70%，且成片至少留 1 秒。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_autocut_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from app.core import autocut, clicksfx, diffimg, edits as E  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-56s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def near(a, b, tol=0.05):
    return abs(a - b) <= tol


def make_wav(path, blocks, total=20.0, rate=16000):
    """blocks = [(start, end, 是否有人说话), ...]"""
    a = np.zeros(int(total * rate), dtype=np.int16)
    for s, e, loud in blocks:
        i, j = int(s * rate), int(e * rate)
        if loud:
            t = np.arange(j - i) / float(rate)
            a[i:j] = (np.sin(2 * np.pi * 440 * t) * 8000).astype(np.int16)
    clicksfx.write_wav(path, a, rate)
    return path


def test_silence():
    print("== 1. 静音检测 ==")
    p = os.path.join(TMP, "v.wav")
    make_wav(p, [(0, 2, True),          # 0~2  说话
                 (2, 5, False),         # 2~5  静音 3 秒 ← 应剪
                 (5, 7, True),
                 (7, 7.4, False),       # 0.4 秒，太短 ← 不剪
                 (7.4, 10, True),
                 (10, 12, False),       # 2 秒 ← 应剪
                 (12, 14, True)])
    ps = autocut.detect_silence(p, duration=20.0)
    check("找出 2 段静音", len(ps) == 2, str(ps))
    if len(ps) == 2:
        check("第一段两端各留 0.12 秒气口", near(ps[0].start, 2.12, 0.03)
              and near(ps[0].end, 4.88, 0.03),
              "%.2f-%.2f" % (ps[0].start, ps[0].end))
        check("第二段在 10~12", near(ps[1].start, 10.12, 0.03)
              and near(ps[1].end, 11.88, 0.03),
              "%.2f-%.2f" % (ps[1].start, ps[1].end))
        check("理由写清楚了时长", "静音" in ps[0].reason, ps[0].reason)
    check("0.4 秒的静音不剪（太短）",
          all(abs(x.start - 7.0) > 0.3 for x in ps))

    # 首尾的空白不能剪：一上来就掐断，观众以为卡了
    p2 = os.path.join(TMP, "v2.wav")
    make_wav(p2, [(0, 3, False), (3, 6, True), (6, 10, False)])
    ps2 = autocut.detect_silence(p2, duration=10.0)
    check("开头 3 秒静音不剪", all(x.start > 0.35 for x in ps2), str(ps2))
    check("结尾 4 秒静音不剪", all(x.end < 9.6 for x in ps2), str(ps2))

    check("文件不存在时返回空表", autocut.detect_silence(
        os.path.join(TMP, "nope.wav")) == [])


def test_rapid():
    print("== 2. 无用连点 ==")
    ev = [{"t": 1.0, "x": 100, "y": 100}, {"t": 1.2, "x": 102, "y": 99},
          {"t": 1.4, "x": 101, "y": 101}]
    ps = autocut.detect_rapid(ev)
    check("同位置连点 3 次 → 1 条提案", len(ps) == 1, str(ps))
    if ps:
        check("从第 2 次开始剪", near(ps[0].start, 1.10, 0.02),
              "%.2f" % ps[0].start)
        check("理由写明次数", "3 次" in ps[0].reason, ps[0].reason)

    dbl = [{"t": 1.0, "x": 100, "y": 100}, {"t": 1.15, "x": 101, "y": 100}]
    check("双击（2 次）不剪", autocut.detect_rapid(dbl) == [])

    far = [{"t": 1.0, "x": 100, "y": 100}, {"t": 1.2, "x": 400, "y": 100},
           {"t": 1.4, "x": 100, "y": 100}]
    check("位置不同不算连点", autocut.detect_rapid(far) == [])

    slow = [{"t": 1.0, "x": 10, "y": 10}, {"t": 2.5, "x": 10, "y": 10},
            {"t": 4.0, "x": 10, "y": 10}]
    check("间隔太久的重复点击不算连点", autocut.detect_rapid(slow) == [])


def frame_img(phase):
    """phase=0 白底黑块在左；phase=1 黑块在右（肉眼可辨的大变化）。"""
    im = Image.new("RGB", (400, 300), (250, 250, 250))
    x0 = 40 if phase == 0 else 210
    for x in range(x0, x0 + 150):
        for y in range(60, 240):
            im.putpixel((x, y), (20, 20, 20))
    return im


def test_noop():
    print("== 3. 点了但画面没变 ==")
    frames = []
    for i in range(0, 40):                 # 0~4 秒，每 0.1 秒一帧
        t = round(i * 0.1, 2)
        phase = 0 if t < 3.0 else 1        # 3 秒时画面才真的变了
        frames.append({"t": t, "sig": diffimg.signature(frame_img(phase))})
    ev = [{"t": 1.0, "x": 50, "y": 50},    # 画面没变 ← 无变化
          {"t": 3.0, "x": 60, "y": 60}]    # 正是变化那一刻 ← 正常
    ps = autocut.detect_noop(ev, frames)
    check("只认出 1 次无变化点击", len(ps) == 1, str(ps))
    if ps:
        check("切点在那次点击附近", near(ps[0].start, 0.88, 0.05)
              and ps[0].end >= 1.2, "%.2f-%.2f" % (ps[0].start, ps[0].end))
        check("理由说明画面没变", "没变化" in ps[0].reason, ps[0].reason)
    check("没有帧数据时不瞎猜", autocut.detect_noop(ev, []) == [])

    # 连续两次无变化点击 → 合成一段，而不是两条重叠提案
    ev2 = [{"t": 1.0, "x": 50, "y": 50}, {"t": 1.4, "x": 52, "y": 51}]
    ps2 = autocut.detect_noop(ev2, frames)
    check("连续无变化点击并成 1 段", len(ps2) == 1, str(ps2))
    if ps2:
        check("覆盖两次点击", ps2[0].end >= 1.6, "%.2f" % ps2[0].end)


def test_idle():
    print("== 4. 长停顿 ==")
    ev = [{"t": 1.0, "x": 10, "y": 10}, {"t": 8.0, "x": 20, "y": 20}]
    ps = autocut.detect_idle(ev)
    check("7 秒空转 → 1 条提案", len(ps) == 1, str(ps))
    if ps:
        check("前面留 0.6 秒", near(ps[0].start, 1.6, 0.02), "%.2f" % ps[0].start)
        check("后面留 0.25 秒", near(ps[0].end, 7.75, 0.02), "%.2f" % ps[0].end)
        check("理由给出秒数", "空转" in ps[0].reason, ps[0].reason)
    ev2 = [{"t": 1.0}, {"t": 2.0}]
    check("2 次操作之间 1 秒不算停顿", autocut.detect_idle(ev2) == [])


def test_repeat():
    print("== 5. 重复过程 ==")
    seq = [{"t": 1.0, "x": 100, "y": 100, "window": "记事本"},
           {"t": 1.6, "x": 300, "y": 100, "window": "记事本"},
           {"t": 2.2, "x": 500, "y": 200, "window": "记事本"}]
    once = autocut.detect_repeat(seq)
    check("只走一遍不提案", once == [], str(once))

    twice = seq + [{"t": 8.0, "x": 100, "y": 100, "window": "记事本"},
                   {"t": 8.6, "x": 300, "y": 100, "window": "记事本"},
                   {"t": 9.2, "x": 500, "y": 200, "window": "记事本"}]
    ps = autocut.detect_repeat(twice)
    check("同一串操作走第二遍 → 提案", len(ps) >= 1, str(ps))
    if ps:
        check("剪的是第二遍（不是第一遍）", ps[0].start >= 7.5,
              "%.2f" % ps[0].start)
        check("理由说明是重复", "重复" in ps[0].reason, ps[0].reason)

    other_win = seq + [{"t": 8.0, "x": 100, "y": 100, "window": "浏览器"},
                       {"t": 8.6, "x": 300, "y": 100, "window": "浏览器"},
                       {"t": 9.2, "x": 500, "y": 200, "window": "浏览器"}]
    check("换了窗口就不算同一串操作",
          autocut.detect_repeat(other_win) == [])


def test_analyze_and_apply():
    print("== 6. 汇总与安全线 ==")
    length = 60.0
    ev = []
    for i in range(12):                    # 12 次独立操作，间隔 5 秒
        ev.append({"t": 1.0 + i * 5.0, "x": 100 + i * 3, "y": 200,
                   "window": "窗口%d" % i})
    ps = autocut.analyze(events=ev, duration=length)
    check("空转全部被找出来", len(ps) == 11, str(len(ps)))
    check("提案按时间排序",
          all(ps[i].start <= ps[i + 1].start for i in range(len(ps) - 1)))

    ed = E.Edits(length)
    ed, picked = autocut.apply(ed, ps)
    check("安全线：剪掉不超过 70%",
          ed.cut_seconds() <= length * autocut.MAX_CUT_RATIO + 0.01,
          "%.1f 秒" % ed.cut_seconds())
    check("成片至少留 1 秒", ed.output_duration() >= autocut.MIN_RESULT,
          "%.1f 秒" % ed.output_duration())
    check("返回的 picked 与实际剪刀数量一致",
          len(picked) <= len(ed.cuts), "%d vs %d" % (len(picked), len(ed.cuts)))
    check("剪刀全部标记为自动", all(c.origin == "auto" for c in ed.cuts))
    check("摘要能读", ed.summary() != "", ed.summary())

    ed2 = E.Edits(length)
    ed2, picked2 = autocut.apply(ed2, ps, kinds={"silence"})
    check("按类型过滤：只应用静音（这里没有）", picked2 == [])


def main():
    for fn in (test_silence, test_rapid, test_noop, test_idle, test_repeat,
               test_analyze_and_apply):
        fn()
    print()
    if FAILS:
        print("AUTOCUT TEST FAILED:", len(FAILS), FAILS)
        return 1
    print("AUTOCUT TEST OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
