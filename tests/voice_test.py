# -*- coding: utf-8 -*-
"""录音功能测试（不需要真麦克风、不需要语音模型）。

覆盖：
1. 按页面切段：3 页 → 3 个 wav，时长各自正确，总时长一致
2. 过短的分段被丢弃
3. Step.voice 字段存取往返（guide.json）
4. 引擎把分段挂到步骤上（voice_saved + step.voice/voice_dur）
5. 转写文本清洗（vosk 词间空格 → 中文无空格）
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import storage, voice  # noqa: E402
from app.core.capture import CaptureEngine  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-46s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def feed(vr, seconds):
    """直接往录音器塞合成音频（0.1s 一块）。"""
    block = np.zeros(int(voice.SAMPLE_RATE * 0.1), dtype=np.int16)
    chunk = block.tobytes()
    for _ in range(int(round(seconds / 0.1))):
        vr._on_audio(chunk, len(block), None, None)


def main():
    g = storage.Guide(name="录音分段测试", category="__test__")
    g.save()

    # ---------- 1. 三段录音 ----------
    print("\n== 1. 按页面切段 ==")
    vr = voice.VoiceRecorder()
    vr._guide = g
    vr.running = True
    vr.mark(0)          # 第 1 页出现，从此刻起算第 1 页的讲解
    feed(vr, 1.0)
    vr.mark(1)
    feed(vr, 1.2)
    vr.mark(2)
    feed(vr, 0.8)
    got = {}
    vr.finished.connect(lambda info: got.update(info))
    vr.stop()

    segs = got.get("segments") or []
    check("切出 3 段", len(segs) == 3, str([s["row"] for s in segs]))
    check("分段行号为 0/1/2", [s["row"] for s in segs] == [0, 1, 2])
    durs = [round(s["dur"], 1) for s in segs]
    check("各段时长 1.0/1.2/0.8", durs == [1.0, 1.2, 0.8], str(durs))
    check("总时长 3.0s", abs((got.get("total") or 0) - 3.0) < 0.15,
          "%.2f" % (got.get("total") or 0))
    check("整段 wav 已生成",
          os.path.isfile(g.voice_path(got.get("full", ""))))
    check("每段 wav 都在磁盘上",
          all(os.path.isfile(g.voice_path(s["file"])) for s in segs))
    check("分段时长之和 ≈ 总时长",
          abs(sum(s["dur"] for s in segs) - (got.get("total") or 0)) < 0.15)

    # ---------- 2. 过短分段丢弃 ----------
    print("\n== 2. 极短分段丢弃 ==")
    vr2 = voice.VoiceRecorder()
    vr2._guide = g
    vr2.running = True
    vr2.mark(0)
    feed(vr2, 1.0)
    vr2.mark(1)
    feed(vr2, 0.1)          # 0.1s，低于 MIN_SEG_SEC
    got2 = {}
    vr2.finished.connect(lambda info: got2.update(info))
    vr2.stop()
    kept = got2.get("segments") or []
    check("只保留 1 段（0.1s 被丢）", len(kept) == 1, str(len(kept)))
    check("保留的是 1.0s 那段", kept and abs(kept[0]["dur"] - 1.0) < 0.06,
          str(kept[0]["dur"] if kept else None))

    # ---------- 3. 字段持久化 ----------
    print("\n== 3. Step.voice 存取往返 ==")
    g2 = storage.Guide(name="字段往返", category="__test__")
    g2.save()
    st = storage.Step(idx=1, image="step_001.png", title="步骤 1",
                      voice="voice_001_123456.wav", voice_dur=4.25)
    g2.add_step(st)
    back = storage.Guide.load(g2.guid)
    check("voice 字段回来了", back.steps[0].voice == "voice_001_123456.wav")
    check("voice_dur 回来了", abs(back.steps[0].voice_dur - 4.25) < 1e-6)
    check("老数据没有 voice 也不报错",
          storage.Step.from_dict({"idx": 1, "image": "a.png"}).voice == "")

    # ---------- 4. 引擎挂接分段 ----------
    print("\n== 4. 引擎把分段挂到步骤 ==")
    for i in range(3):
        g.steps.append(storage.Step(idx=i + 1, image="step_%03d.png" % (i + 1),
                                    title="步骤 %d" % (i + 1)))
    g.save()
    eng = CaptureEngine()
    eng._guide = g
    eng._auto_text = False       # 不触发语音识别
    hints = []
    eng.voice_hint.connect(hints.append)
    info = {"full": "voice_x.wav", "total": 3.0, "segments": segs}
    eng._on_voice_done(info)
    check("第 1 步有 voice", bool(g.steps[0].voice), g.steps[0].voice)
    check("第 1 步 voice_dur=1.0", abs(g.steps[0].voice_dur - 1.0) < 1e-6)
    check("第 3 步 voice_dur=0.8", abs(g.steps[2].voice_dur - 0.8) < 1e-6)
    check("有提示信息", any("录音" in h for h in hints), str(hints[:1]))
    reload_g = storage.Guide.load(g.guid)
    check("落盘后仍有 voice", bool(reload_g.steps[1].voice))

    # ---------- 5. 文本清洗 ----------
    print("\n== 5. 识别文本清洗 ==")
    raw = "现 在 打开 菜单 然后 选择 导出 选项"
    clean = voice.clean_text(raw)
    check("汉字之间空格去掉", clean == "现在打开菜单然后选择导出选项", clean)
    mixed = voice.clean_text("点击 File 菜单")
    check("中英之间保留单空格", mixed == "点击 File菜单" or mixed == "点击 File 菜单", mixed)
    check("空输入不报错", voice.clean_text("") == "")

    # ---------- 6. 识别文字写进说明栏 ----------
    print("\n== 6. 文字追加到说明栏 ==")
    eng._on_voice_text(0, "先打开文件菜单")
    check("空说明被填上", g.steps[0].caption == "先打开文件菜单",
          g.steps[0].caption)
    eng._on_voice_text(0, "再点导出")
    check("已有说明则追加一行",
          g.steps[0].caption == "先打开文件菜单\n再点导出", repr(g.steps[0].caption))
    eng._on_voice_text(99, "越界不炸")
    check("越界行号被忽略", len(g.steps) == 3)

    # ---------- 7. 转写工作者（打桩，不用真模型） ----------
    print("\n== 7. 批量转写工作者 ==")
    from app.core import speech
    real_model_get = speech.get_model
    real_trans = speech.transcribe_file
    speech.get_model = lambda: object()
    speech.transcribe_file = lambda p: ("识别结果 " + os.path.basename(p)
                                        if "voice_001" in p else "")
    try:
        jobs = [(0, g.voice_path(g.steps[0].voice)),
                (2, g.voice_path(g.steps[2].voice))]
        tw = speech.TranscribeWorker(jobs)
        got3 = {}
        tw.one_done.connect(lambda k, t: got3.__setitem__(k, t))
        prog = []
        tw.progress.connect(lambda i, n, s: prog.append((i, n)))
        done = []
        tw.finished.connect(done.append)
        tw.run()
        check("逐段回调（有文字的才回调）", list(got3.keys()) == [0], str(got3))
        check("回调文字来自对应文件",
              got3.get(0, "").startswith("识别结果 voice_001"), got3.get(0, ""))
        check("进度推进到满", prog and prog[-1] == (2, 2), str(prog))
        check("finished 报成功条数", done == [1], str(done))
    finally:
        speech.get_model = real_model_get
        speech.transcribe_file = real_trans

    # 清理
    g.delete()
    g2.delete()
    print("\n%s" % ("VOICE TEST OK" if not FAILS else "FAILED: %s" % FAILS))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
