# -*- coding: utf-8 -*-
"""v2.13 点击音效 + 按下瞬间画面特效回归。

核心约束：这两个开关默认都关，关闭时 compose() / mux 的旧行为必须逐像素、
逐字节不变；开启时也不能污染编辑器用来切讲解录音的原始 voice wav。
"""
import inspect
import os
import sys
import tempfile
import wave

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_clickfx_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image  # noqa: E402

from app.core import clicksfx, cursor, recorder, sound  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-54s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def crossings(a):
    return int(np.sum(np.diff(np.sign(a.astype(np.int32))) != 0))


def make_wav(path, seconds=2.0, rate=16000, fill=0):
    n = int(seconds * rate)
    arr = np.zeros(n, dtype="<i2")
    if fill:
        arr[::100] = fill
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(arr.tobytes())
    return path


def test_tone():
    print("[1] 点击音：音高区分 / 包络 / 幅值")
    tones = {b: clicksfx.tone(b) for b in ("left", "right", "middle")}
    check("34ms @16k → 544 样本",
          all(len(t) == 544 for t in tones.values()),
          str([len(t) for t in tones.values()]))
    check("三种按键音高各不相同",
          len({crossings(t) for t in tones.values()}) == 3,
          str({b: crossings(t) for b, t in tones.items()}))
    check("低音(右键)零交叉最少、高音(中键)最多",
          crossings(tones["right"]) < crossings(tones["left"])
          < crossings(tones["middle"]))
    check("首尾淡入淡出，不爆音",
          all(abs(int(t[0])) < 300 and abs(int(t[-1])) < 300
              for t in tones.values()))
    check("峰值不削波", all(int(np.abs(t.astype(np.int32)).max()) <= 32767
                          for t in tones.values()))
    check("音量 0 → 全静音",
          int(np.abs(clicksfx.tone("left", volume=0).astype(np.int32)).max()) == 0)
    check("未知按键回落到左键", clicksfx.freq_of("weird")
          == clicksfx.freq_of("left"))


def test_wav_roundtrip():
    print("[2] wav 读写与重采样")
    p = os.path.join(TMP, "round.wav")
    clicksfx.write_wav(p, np.array([0, 1000, -1000, 32767], dtype="<i2"))
    a = clicksfx.read_wav(p)
    check("写入后能读回", a is not None and len(a) == 4, str(a))
    check("数值无损", a is not None and list(a) == [0, 1000, -1000, 32767])
    check("缺文件返回 None", clicksfx.read_wav(os.path.join(TMP, "no.wav"))
          is None)
    check("峰值工具正确", clicksfx.peak_of(p) == 32767,
          str(clicksfx.peak_of(p)))


def test_mix():
    print("[3] 混音：点击落在正确时刻 / 原音轨保留 / 不削波")
    src = make_wav(os.path.join(TMP, "voice.wav"), 2.0)
    dst = os.path.join(TMP, "sfx.wav")
    sec = clicksfx.mix_clicks(src, [(0.5, "left"), (1.2, "right")], dst)
    a = clicksfx.read_wav(dst)
    check("返回落盘秒数", sec >= 2.0, str(sec))
    check("长度覆盖最后一次点击 + 尾音", len(a) >= int(1.7 * 16000),
          str(len(a)))
    check("点击前静音", int(np.abs(a[int(0.4 * 16000):int(0.49 * 16000)]
                                .astype(np.int32)).max()) == 0)
    check("0.50s 处有点击声", int(np.abs(a[int(0.50 * 16000):int(0.53 * 16000)]
                                     .astype(np.int32)).max()) > 3000)
    check("1.20s 处有第二次点击声",
          int(np.abs(a[int(1.20 * 16000):int(1.23 * 16000)]
                     .astype(np.int32)).max()) > 3000)
    check("两次点击之间保持静音",
          int(np.abs(a[int(0.7 * 16000):int(1.1 * 16000)]
                     .astype(np.int32)).max()) == 0)
    check("混合后不削波", int(np.abs(a.astype(np.int32)).max()) <= 32767)
    check("原始 voice wav 未被改写",
          int(np.abs(clicksfx.read_wav(src).astype(np.int32)).max()) == 0)

    # 没有麦克风：纯点击轨也要能生成
    only = os.path.join(TMP, "only.wav")
    sec2 = clicksfx.mix_clicks(os.path.join(TMP, "none.wav"),
                               [(0.2, "middle")], only)
    b = clicksfx.read_wav(only)
    check("无麦克风时生成纯点击轨", sec2 > 0.5 and b is not None
          and int(np.abs(b.astype(np.int32)).max()) > 3000, str(sec2))
    check("空事件返回 0（不生成空文件）",
          clicksfx.mix_clicks(src, [], os.path.join(TMP, "empty.wav")) == 0.0)
    check("非法事件被跳过而不是崩溃",
          clicksfx.mix_clicks(src, [("x", "left"), (-5, "right")],
                              os.path.join(TMP, "bad.wav")) > 0)


def nonwhite(im, box=None):
    x0, y0, x1, y1 = box or (0, 0, im.width, im.height)
    n = 0
    for y in range(y0, y1):
        for x in range(x0, x1):
            r, g, b = im.getpixel((x, y))
            if (r, g, b) != (255, 255, 255):
                n += 1
    return n


def test_cursor_fx():
    print("[4] 画面特效：默认零改动 / 开启才画 / 过期自动消失")
    base = Image.new("RGB", (240, 180), (255, 255, 255))
    now = 100.0
    marks = [(99.95, 120, 90, "left")]
    old = cursor.compose(base, (120, 90), size=26, scale=1.0,
                         clicks=marks, now=now, ring_sec=0.45)
    old2 = cursor.compose(base, (120, 90), size=26, scale=1.0,
                          clicks=marks, now=now, ring_sec=0.45,
                          presses=None)
    check("不传 presses 与传 None 逐像素相同", old.tobytes() == old2.tobytes())
    fx = cursor.compose(base, (120, 90), size=26, scale=1.0,
                        clicks=marks, now=now, ring_sec=0.45,
                        presses=marks, fx_sec=0.22)
    check("开启特效后画面多出内容", nonwhite(fx) > nonwhite(old),
          "%d → %d" % (nonwhite(old), nonwhite(fx)))
    late = cursor.compose(base, (120, 90), size=26, scale=1.0,
                          clicks=[], now=now, ring_sec=0.45,
                          presses=[(99.0, 120, 90, "left")], fx_sec=0.22)
    check("过期点击不再有特效（只剩光标）",
          nonwhite(late) < nonwhite(fx), "%d < %d" % (nonwhite(late),
                                                      nonwhite(fx)))
    off = cursor.compose(base, (120, 90), size=26, scale=1.0,
                         clicks=[], now=now, presses=marks, fx_sec=0)
    check("fx_sec=0 等于关闭", off.tobytes() == cursor.compose(
        base, (120, 90), size=26, scale=1.0, clicks=[], now=now).tobytes())
    check("rel=None 且无特效 → 原图直出",
          cursor.compose(base, None, clicks=marks, now=now) is base)
    only_fx = cursor.compose(base, None, clicks=[], now=now,
                             presses=marks, fx_sec=0.22)
    check("只开特效不画光标也能画闪环", only_fx is not base
          and nonwhite(only_fx) > 20, "%d px" % nonwhite(only_fx))
    # 右键 / 中键的特效取各自专属颜色
    for btn, tag in (("right", "purple"), ("middle", "blue")):
        m = [(99.95, 120, 90, btn)]
        got = cursor.compose(base, (120, 90), size=26, scale=1.0,
                             clicks=[], now=now, presses=m, fx_sec=0.22)
        check("%s 键特效正常绘制" % tag, nonwhite(got) > 20,
              "%d px" % nonwhite(got))
    check("原有的 spot / ring / 键名签函数都还在",
          all(hasattr(cursor, n) for n in ("_spot", "_ring", "_click_tag",
                                           "spot_diameter", "clamp_spot_size")))


def test_wiring():
    print("[5] recorder 接线 / 旧音频链路零丢失")
    src = inspect.getsource(recorder)
    check("顶层导入 clicksfx 与 sound",
          "from . import clicksfx" in src and "from . import sound" in src)
    check("点击音效默认关闭", 'cfg.get("clip_click_sfx", False)' in src)
    check("点击特效默认关闭", 'cfg.get("clip_click_fx", False)' in src)
    check("回调只记 (墙钟秒, 按键名)",
          "self._click_events.append((ts, btn))" in src)
    check("只开音效/特效也会启动鼠标监听",
          "or self._sfx_on or self._fx_on" in src)
    check("收尾生成独立混入轨，不改原 voice wav",
          "sfx_path = os.path.join(clips, base + \"_sfx.wav\")" in src
          and "mux_audio_src = voice_path" in src)
    check("mux 用混入轨",
          "media.mux_audio(vp, mux_audio_src, mux_path" in src)
    check("麦克风静音但有点击声仍出音轨",
          "and not has_sfx" in src
          and "if tap is not None or has_sfx or sys_tap is not None:" in src)
    check("compose 传 presses / fx_sec",
          "presses=marks if fx_on else None" in src and "fx_sec=CLICK_FX_SEC" in src)
    check("旧的 voice_wav / events / 分段 mux 逻辑保留",
          all(t in src for t in ("\"voice_wav\": voice_path",
                                 "\"events\":", "seg_durs",
                                 "keep_wav", "media.mux_audio(")))
    check("sound.click() 旧入口仍在",
          hasattr(sound, "click") and hasattr(sound, "click_variant")
          and hasattr(sound, "warmup"))


def main():
    for fn in (test_tone, test_wav_roundtrip, test_mix, test_cursor_fx,
               test_wiring):
        fn()
    print()
    if FAILS:
        print("FAILED %d 项：" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("CLICK SFX / FX TEST OK")


if __name__ == "__main__":
    main()
