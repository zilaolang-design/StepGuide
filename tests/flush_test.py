# -*- coding: utf-8 -*-
"""v1.7 优化验证：录制落盘 / 内存 / 徽标延迟重烘焙 / PPT 备注与音频置顶。

1. 录音流式写盘：音频块直接追加到磁盘 wav，内存不再囤 PCM；
   收尾按字节区间从磁盘流式切出每页的 wav
2. 徽标脏标记：插入页只记 badge_dirty_from（持久化），rebake_pending
   只补受影响的页、清标记；再调一次是空操作
3. 录制引擎：_insert_step 不再同步 rebake_all；定时落盘线程能启动/停止
4. PPT：step.caption 写进页面备注（notes）；单页录音对象在形状树最顶层
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_flush_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

from app.core import capture, media, render, storage  # noqa: E402
from app.core.exporters import export_pptx  # noqa: E402
from app.core.voice import VoiceRecorder, wav_seconds  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-48s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def make_shot(path, w=1280, h=720, fill=(246, 248, 247), tag=""):
    img = Image.new("RGB", (w, h), fill)
    d = ImageDraw.Draw(img)
    d.rectangle([40, 80, w - 40, h - 50], fill=(255, 255, 255),
                outline=(214, 220, 216), width=2)
    d.text((60, 110), tag or str(fill), fill=(40, 50, 45))
    img.save(path)


def make_wav(path, secs=1.0, freq=440.0, rate=16000):
    n = int(secs * rate)
    t = np.arange(n) / float(rate)
    pcm = (np.sin(2 * np.pi * freq * t) * 12000).astype(np.int16)
    return media.save_pcm_wav(path, pcm.tobytes(), sample_rate=rate)


def new_guide(n_steps=3):
    g = storage.Guide(name="落盘测试")
    for i in range(n_steps):
        name = g.unique_step_file()
        raw = g.raw_name_of(name)
        make_shot(os.path.join(g.steps_dir, raw), tag="raw %d" % i)
        make_shot(os.path.join(g.steps_dir, name), tag="step %d" % i)
        g.steps.append(storage.Step(
            idx=i + 1, image=name, title="步骤 %d" % i, raw=raw,
            canvas={"w": 1280, "h": 720, "bg": "#ffffff"},
            shot_box=[0, 0, 1280, 720]))
    g.save()
    return g


def test_voice_stream():
    print("== 1. 录音流式落盘 ==")
    g = new_guide(1)
    vr = VoiceRecorder()
    vr._guide = g
    vr.running = True
    vr._open_disk()
    check("打开磁盘直写", vr._disk and vr._wf is not None)
    block = np.zeros(1600, dtype=np.int16)      # 100ms
    for _ in range(10):                          # 第 1 秒
        vr._on_audio(block, None, None, None)
    check("写盘后内存不囤块", len(vr._chunks) == 0 and vr._frames == 16000)
    full_path = os.path.join(g.voice_dir, vr._full_name)
    check("整段 wav 已在磁盘增长", os.path.isfile(full_path)
          and os.path.getsize(full_path) > 32000)
    vr.mark(0)                                   # 从此刻归第 1 页
    for _ in range(10):                          # 第 2 秒
        vr._on_audio(block, None, None, None)
    vr.stop()
    check("收尾后句柄已关", vr._wf is None and not vr._disk)
    total = wav_seconds(full_path)
    check("整段时长 ≈ 2s", abs(total - 2.0) < 0.1, "%.2fs" % total)
    segs = [f for f in os.listdir(g.voice_dir)
            if f.startswith("voice_001_")]
    # mark(0) 在第 1 秒末：这一页的分段 = 第 2 秒那一整秒
    check("切出第 1 页分段 wav", len(segs) == 1
          and abs(wav_seconds(os.path.join(g.voice_dir, segs[0])) - 1.0) < 0.15,
          segs)


def test_badge_dirty():
    print("== 2. 徽标脏标记 + rebake_pending ==")
    g = new_guide(3)
    g.mark_badge_dirty(1)
    check("脏标记取最早行", g.badge_dirty_from == 1)
    g.mark_badge_dirty(2)
    check("再次标记取更早", g.badge_dirty_from == 1)
    g.save()
    g2 = storage.Guide.load(g.guid)
    check("脏标记随 guide.json 持久化", g2.badge_dirty_from == 1)

    m0 = os.path.getmtime(g.image_path(g.steps[0]))
    time.sleep(0.02)
    n = render.rebake_pending(g2)
    check("只补受影响的页（第 2 行起 = 2 页）", n == 2, "rebaked=%d" % n)
    check("标记已清", g2.badge_dirty_from is None)
    check("未受影响的第 1 页没重画",
          os.path.getmtime(g.image_path(g.steps[0])) == m0)
    d = __import__("json").load(
        open(os.path.join(g2.dir, "guide.json"), encoding="utf-8"))
    check("guide.json 不再带脏标记", d.get("badge_dirty_from") is None)
    check("重复调用是空操作", render.rebake_pending(g2) == 0)


def test_capture_insert():
    print("== 3. 录制插入页不再同步重烘焙 ==")
    orig = capture.render.rebake_all

    def boom(*a, **k):
        raise AssertionError("rebake_all 不应在录制路径被调用")

    capture.render.rebake_all = boom
    try:
        eng = capture.CaptureEngine()
        eng.refresh_settings = lambda: None
        g = new_guide(2)
        st = storage.Step(idx=0, image="", title="x", raw="",
                          canvas={"w": 1280, "h": 720},
                          shot_box=[0, 0, 1280, 720])
        eng._insert_step(g, 1, st)
        check("_insert_step 未触发 rebake_all", True)
        check("插入后记录脏标记", g.badge_dirty_from == 1)
        check("步骤已插入", len(g.steps) == 3 and g.steps[1] is st)
    except AssertionError as exc:
        check(str(exc) or "_insert_step 异常", False)
    finally:
        capture.render.rebake_all = orig

    # 定时落盘线程
    g.save()
    eng2 = capture.CaptureEngine()
    eng2.FLUSH_SECONDS = 0.1
    eng2._guide = g
    eng2._start_flush()
    time.sleep(0.45)
    eng2._stop_flush()
    check("定时落盘线程正常退出", not eng2._flush_stop.is_set() is False
          or eng2._flush_thread is None)


def test_pptx_notes_and_top():
    print("== 4. PPT 页面备注 + 录音按钮置顶 ==")
    g = new_guide(2)
    g.steps[0].caption = "这是第一页的讲解说明，应该出现在 PPT 备注里。"
    g.steps[1].caption = "第二页说明。"
    make_wav(os.path.join(g.voice_dir, "voice_001.wav"), 1.0)
    g.steps[0].voice = "voice_001.wav"
    g.steps[0].voice_dur = 1.0
    g.save()
    out = os.path.join(TMP, "notes.pptx")
    export_pptx(g, out)
    check("导出成功", os.path.isfile(out) and os.path.getsize(out) > 10000)

    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    prs = Presentation(out)
    slides = [s for s in prs.slides]
    # slide0=封面，slide1=步骤1（有 voice），slide2=步骤2
    s1 = slides[1]
    check("步骤页有备注页", s1.has_notes_slide)
    txt = s1.notes_slide.notes_text_frame.text if s1.has_notes_slide else ""
    check("备注内容 = 页面说明", "讲解说明" in txt, txt[:20])
    shapes = list(s1.shapes)
    last = shapes[-1]
    check("音频对象在形状树最顶层",
          last.shape_type == MSO_SHAPE_TYPE.MEDIA, str(last.shape_type))
    # 步骤 2 没有录音：幻灯片正文不再出现 caption 文字
    s2 = slides[2]
    body_text = "\n".join(sh.text_frame.text for sh in s2.shapes
                          if sh.has_text_frame)
    check("说明不再挤在幻灯片正文", "第二页说明" not in body_text)
    # 音频确实嵌进文件
    import zipfile
    with zipfile.ZipFile(out) as z:
        media_files = [n for n in z.namelist()
                       if n.startswith("ppt/media/") and
                       (n.endswith(".wav") or n.endswith(".m4a"))]
    check("音频文件已内嵌", len(media_files) == 1, media_files)


def main():
    print("StepGuide v1.7 落盘/内存/导出 验证")
    test_voice_stream()
    test_badge_dirty()
    test_capture_insert()
    test_pptx_notes_and_top()
    print()
    if FAILS:
        print("FAIL (%d):" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
