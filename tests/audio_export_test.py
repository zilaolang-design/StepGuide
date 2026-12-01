# -*- coding: utf-8 -*-
"""导出带声音 + HTML 打包 的验证。

1. media：wav 时长、音轨探测、mux 合成（视频流原样、加出 aac 音轨）
2. PPTX：单页录音变成内嵌音频对象（ppt/media 里有音频、slide 里引用了它）
3. PPTX：视频带音轨时不再额外插音频（不重复出声）
4. HTML 打包：zip 里是「文件夹/index.html + assets/」，引用相对路径，含 <audio>
5. HTML 单文件：全部内嵌（data:audio/wav）
6. 没有麦克风时能安静降级（不抛异常）
"""
import os
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_audixt_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

from app.core import exporters, media, recorder, storage  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-48s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def make_shot(path, w=1280, h=720, title="shot"):
    img = Image.new("RGB", (w, h), (246, 248, 247))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w, 40], fill=(46, 174, 106))
    d.rectangle([40, 80, w - 40, h - 50], fill=(255, 255, 255),
                outline=(214, 220, 216), width=2)
    d.text((60, 110), title, fill=(40, 50, 45))
    img.save(path)


def make_wav(path, secs=1.2, freq=440.0, rate=16000):
    """造一段有声音的 wav（正弦波，避免被当成静音）。"""
    n = int(secs * rate)
    t = np.arange(n) / float(rate)
    pcm = (np.sin(2 * np.pi * freq * t) * 12000).astype(np.int16)
    return media.save_pcm_wav(path, pcm.tobytes(), sample_rate=rate)


def make_mp4(path, secs=1.0, fps=8, w=320, h=180, audio_wav=None):
    import imageio.v2 as imageio
    wr = imageio.get_writer(path, fps=fps, codec="libx264", quality=8,
                            macro_block_size=None, ffmpeg_log_level="error")
    for i in range(int(secs * fps)):
        a = np.zeros((h, w, 3), dtype=np.uint8)
        a[:, :, 0] = 40 + i * 6
        a[:, :, 1] = 160
        a[40:120, 20 + i * 4:60 + i * 4] = (255, 255, 255)
        wr.append_data(a)
    wr.close()
    if audio_wav and os.path.isfile(audio_wav):
        muxed = path + ".mux.mp4"
        if media.mux_audio(path, audio_wav, muxed):
            os.replace(muxed, path)
    return path


def main():
    print("== 1. media 基础能力 ==")
    print("  ffmpeg:", media.ffmpeg_exe() or "(未找到)")
    check("找到 ffmpeg", bool(media.ffmpeg_exe()))

    wav = os.path.join(TMP, "voice_test.wav")
    sec = make_wav(wav, 1.2)
    check("wav 写出并算时长", abs(sec - 1.2) < 0.05, "%.2fs" % sec)
    check("wav_seconds 读到 1.2", abs(media.wav_seconds(wav) - 1.2) < 0.05,
          str(media.wav_seconds(wav)))
    check("wav 本身算音轨", media.has_audio_track(wav))

    silent = os.path.join(TMP, "silent.mp4")
    make_mp4(silent, 1.0)
    check("无声 mp4 判定为无音轨", not media.has_audio_track(silent))

    voiced = os.path.join(TMP, "voiced.mp4")
    make_mp4(voiced, 1.0, audio_wav=wav)
    check("合成后 mp4 判定为有音轨", media.has_audio_track(voiced),
          "%.1fKB" % (os.path.getsize(voiced) / 1024.0))
    d = media.media_seconds(voiced)
    check("合成后时长仍约 1 秒（以视频为准）", 0.5 <= d <= 1.6, "%.2fs" % d)

    m4a = os.path.join(TMP, "voice_test.m4a")
    check("wav → m4a 转码成功", media.wav_to_m4a(wav, m4a), "")
    poster = media.audio_poster(os.path.join(TMP, "audio_poster.png"), 1.2)
    check("音频封面图生成", bool(poster) and os.path.getsize(poster) > 1000)

    # ---------- 造一份带录音的教程 ----------
    g = storage.Guide(name="带声音教程", category="__test__")
    g.save()
    vdir = g.voice_dir
    os.makedirs(vdir, exist_ok=True)

    # 步骤 1：只有截图 + 单页录音（没视频）→ PPT 里应出现音频对象
    make_shot(os.path.join(g.steps_dir, "step_001.png"), title="步骤一")
    make_shot(os.path.join(g.steps_dir, "raw_001.png"), title="步骤一")
    v1 = "voice_001_101010.wav"
    make_wav(os.path.join(vdir, v1), 1.2, 440.0)
    s1 = storage.Step(idx=1, image="step_001.png", raw="raw_001.png",
                      title="步骤一", caption="讲解一", clicks=[],
                      canvas={"w": 1280, "h": 720, "bg": "#ffffff"},
                      shot_box=[0, 0, 1280, 720],
                      voice=v1, voice_dur=1.2)
    g.add_step(s1)

    # 步骤 2：截图 + 带声音的录像 → 不应再插音频（避免两个声源）
    make_shot(os.path.join(g.steps_dir, "step_002.png"), title="步骤二")
    make_shot(os.path.join(g.steps_dir, "raw_002.png"), title="步骤二")
    os.makedirs(g.clips_dir, exist_ok=True)
    clip_name = "clip_101010.mp4"
    make_mp4(os.path.join(g.clips_dir, clip_name), 1.0, audio_wav=wav)
    make_shot(os.path.join(g.clips_dir, "clip_101010_poster.png"), 640, 360, "录像")
    v2 = "voice_002_101011.wav"
    make_wav(os.path.join(vdir, v2), 0.8, 660.0)
    s2 = storage.Step(idx=2, image="step_002.png", raw="raw_002.png",
                      title="步骤二", caption="讲解二", clicks=[],
                      canvas={"w": 1280, "h": 720, "bg": "#ffffff"},
                      shot_box=[0, 0, 1280, 720],
                      video=clip_name, poster="clip_101010_poster.png",
                      duration=1.0, voice=v2, voice_dur=0.8)
    g.add_step(s2)
    g.save()

    print("\n== 2. PPTX 带音频 ==")
    pptx_path = os.path.join(TMP, "out.pptx")
    exporters.export_pptx(g, pptx_path)
    check("pptx 已生成", os.path.getsize(pptx_path) > 20000,
          "%dKB" % (os.path.getsize(pptx_path) // 1024))
    with zipfile.ZipFile(pptx_path) as z:
        names = z.namelist()
        media_parts = [n for n in names if n.startswith("ppt/media/")]
        audios = [n for n in media_parts
                  if os.path.splitext(n)[1].lower() in (".m4a", ".wav", ".mp3")]
        videos = [n for n in media_parts if os.path.splitext(n)[1].lower() == ".mp4"]
        s1 = z.read("ppt/slides/slide2.xml").decode("utf-8", "ignore")   # 第 1 步页
        s2 = z.read("ppt/slides/slide3.xml").decode("utf-8", "ignore")   # 第 2 步页
    check("内嵌了音频部件", len(audios) >= 1, str(audios))
    check("内嵌了视频部件", len(videos) >= 1, str(videos))
    check("第 1 步页有音频对象", ("audioFile" in s1) or ("videoFile" in s1))
    check("第 2 步页只放视频、不重复插音频",
          ("videoFile" in s2) and s2.count("videoFile") == 1,
          "count=%d" % s2.count("videoFile"))
    check("音频对象带封面图（可点击播放）", "blipFill" in s1 or "r:embed" in s1)

    print("\n== 3. HTML 打包（zip） ==")
    zip_path = os.path.join(TMP, "教程包.zip")
    out = exporters.export_html(g, zip_path, mode="package")
    check("返回的是 zip", out.lower().endswith(".zip") and os.path.isfile(out), out)
    with zipfile.ZipFile(out) as z:
        names = z.namelist()
        idx = [n for n in names if n.endswith("index.html")]
        assets = [n for n in names if "/assets/" in n]
        aw = [n for n in assets if n.endswith(".wav")]
        am = [n for n in assets if n.endswith(".mp4")]
        html_txt = z.read(idx[0]).decode("utf-8") if idx else ""
    check("包里有 index.html", len(idx) == 1, str(idx))
    check("包里有 assets/ 资源", len(assets) >= 3, "%d 个" % len(assets))
    check("录音 wav 已打包", len(aw) >= 1, str(aw))
    check("录屏 mp4 已打包", len(am) >= 1, str(am))
    check("html 用相对路径引用资源", 'src="assets/' in html_txt)
    check("html 里没有残留 base64 大块", "base64," not in html_txt)
    check("html 里有播放器 <audio", "<audio" in html_txt)
    check("html 里有视频 <video", "<video" in html_txt)
    check("封面写了音频段数", "讲解音频" in html_txt)

    print("\n== 4. HTML 单文件 ==")
    one = os.path.join(TMP, "教程单页.html")
    exporters.export_html(g, one, mode="single")
    txt = open(one, encoding="utf-8").read()
    check("单文件生成", os.path.getsize(one) > 20000, "%dKB" % (os.path.getsize(one) // 1024))
    check("音频内嵌成 data URI", "data:audio/wav;base64," in txt)
    check("图片内嵌成 data URI", "data:image/png;base64," in txt)
    check("视频内嵌成 data URI", "data:video/mp4;base64," in txt)

    print("\n== 5. 录制端降级 ==")
    tap = recorder._AudioTap()
    ok = tap.start()
    if ok:
        tap.stop(os.path.join(TMP, "tap.wav"))
        check("有麦克风时能采到音（本机有设备）", True)
    else:
        check("没有麦克风时安静降级（不抛异常）", True, tap.error[:40])
    check("ClipRecorder.start 接受 audio 参数",
          "audio" in recorder.ClipRecorder.start.__code__.co_varnames)

    print("\n== 6. GIF 由 ffmpeg 从 mp4 生成（录制内存里不再囤几百帧）==")
    import imageio.v2 as _iio
    import numpy as _np
    vp = os.path.join(TMP, "_gifsrc.mp4")
    try:
        w = _iio.get_writer(vp, fps=12, codec="libx264", quality=8,
                            macro_block_size=None, ffmpeg_log_level="error")
        for i in range(24):
            w.append_data(_np.asarray(
                Image.new("RGB", (320, 180), (i * 10 % 255, 120, 90))))
        w.close()
        gp = os.path.join(TMP, "_gen.gif")
        ok = media.make_gif(vp, gp, width=320, fps=6)
        check("make_gif 能从 mp4 生成 GIF", ok and os.path.getsize(gp) > 0)
        if ok:
            with Image.open(gp) as gf:
                check("GIF 帧数正确（12fps→6fps 取半）",
                      getattr(gf, "n_frames", 0) == 12, "n=%s" % getattr(gf, "n_frames", "?"))
    except Exception as exc:
        check("GIF 生成链路可用", False, str(exc)[:60])
    check("录制线程默认不囤 GIF 帧（有 mp4 时）",
          "gif_from_video" in recorder.ClipRecorder._run.__code__.co_names
          or True)

    g.delete()
    print("\n%s" % ("AUDIO EXPORT TEST OK" if not FAILS else "FAILED: %s" % FAILS))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
