# -*- coding: utf-8 -*-
"""音视频小工具（基于 imageio-ffmpeg 自带的 ffmpeg，无需用户另装）。

用途：
- 录屏时把麦克风采集的声音合成进 MP4（成片自带音轨）；
- 导出 PPT 时判断视频有没有声音、把 wav 转成 PowerPoint 更喜欢的 m4a；
- 生成 PPT 里音频对象的封面小图（喇叭 + 时长）。

所有函数都不抛异常，失败返回 False / ""，由调用方降级处理。
"""
import os
import subprocess
import wave

_SAMPLE_RATE = 16000
_SAMPWIDTH = 2

# ==================================================================
# 录屏画质档位
# ==================================================================
# 为什么要有这张表：录屏是"整屏界面 + 光标点点点"，和电影完全不是一类画面。
# 按电影的思路给高画质（CRF 10）会得到每分钟 30MB+ 的怪物文件，而界面文字
# 在 CRF 26~28 下依然清楚——肉眼区别只在放大 200% 时能看出来。
#
# 每一档：(显示名, 最大宽度(0=原尺寸), CRF, 帧率上限)
#   CRF 越大文件越小、画质越差；屏幕录制经验值：20 近无损 / 24 高 / 28 好 /
#   30 够看。
# 实测基准（1920×1080 桌面 + 浏览器，34 秒，CRF 10 的旧版 = 8.19 MB）：
#   1280/CRF30 = 1.03 MB   1600/CRF28 = 1.79 MB
#   1440/CRF28 = 1.50 MB   1920/CRF24 = 3.29 MB
# 播放器把 1600 宽拉到全屏看，界面小字仍然清楚——这就是均衡档的由来。
QUALITY_PRESETS = {
    "small":    ("体积优先", 1280, 30, 10),
    "balanced": ("均衡", 1600, 28, 12),
    "sharp":    ("清晰", 1920, 24, 15),
    # v2.14：对齐 OpenScreen 的清晰度档 —— 不缩分辨率、CRF 20、30fps。
    # 拆解 OpenScreen 2.2.2 后的结论（docs/OPENSCREEN_PORT.md 第四节）：
    # 它"看着清楚"不是因为有滤镜，而是**从不把画面缩到源分辨率以下**、
    # 且一次合成一次编码。旧默认 "均衡" 会把 1920 缩到 1600 存，播放器再
    # 拉回 1920 全屏 —— 等于两次重采样，界面小字正好糊在这条路上。
    # 这一档不改变任何算法，只是把"别缩"这个选项摆到用户面前。
    "native":   ("原生 30fps（对齐 OpenScreen）", 0, 20, 30),
    "max":      ("原画（不限帧率）", 0, 20, 0),
}
QUALITY_DEFAULT = "balanced"
QUALITY_ORDER = ("small", "balanced", "sharp", "native", "max")

# 清晰度优先时推荐的档位（设置页"一键对齐 OpenScreen"用）
QUALITY_CRISP = "native"


def quality_of(cfg) -> dict:
    """把配置翻译成编码参数：{name,label,width,crf,fps}。

    - 档位决定默认值；用户在「录屏分辨率」里显式选过就更宽度；
    - fps=0 表示不限制（跟随设置的帧率）。
    """
    cfg = cfg or {}
    name = str(cfg.get("clip_quality") or QUALITY_DEFAULT)
    if name not in QUALITY_PRESETS:
        name = QUALITY_DEFAULT
    label, width, crf, fps = QUALITY_PRESETS[name]
    try:
        w = int(cfg.get("clip_max_width", -1))
    except Exception:
        w = -1
    if w >= 0:                       # 显式指定（含 0=原尺寸）优先
        width = w
    try:
        crf = int(cfg.get("clip_crf", crf) or crf)
    except Exception:
        pass
    crf = max(12, min(34, crf))
    return {"name": name, "label": label, "width": width,
            "crf": crf, "fps": int(fps or 0)}


def x264_params(crf: int = 27, fps: int = 12, detail: bool = False) -> list:
    """录屏编码器参数（给 imageio 的 output_params 用）。

    - preset veryfast：写盘线程必须跟得上实时抓屏（慢一档就开始丢帧）；
    - tune stillimage：屏幕画面大片静止区域，这一档会把码率让给文字边缘；
    - -g 2fps：关键帧密一点，拖进度条/截取片段时定位快；
    - +faststart：moov 前置，网页 <video> 边下边播。

    v2.12 清晰度：屏幕录制的痛点是**彩色小字 / 标识**在 4:2:0 色度抽样下
    发虚。改用 yuv444p 会明显涨体积且部分播放器不认，所以保持 yuv420p，
    只让色度平面比亮度少压一点（chroma-qp-offset=-2），再把码率偏向平坦
    区域的细节（aq-mode=2）。CRF、分辨率、帧率一律不动 —— 码率因此几乎不变。

    v2.13 ``detail=True``（设置页「细节保持编码」，默认关）：不改 CRF /
    分辨率 / 帧率，只把自适应量化的强度略抬高、把码率在帧间分配得更均匀，
    并降低 psy-rd 以减少文字边缘的振铃。这是纯编码器侧调整，体积基本不变。
    注意 x264-params 用 ``:`` 分隔键值，psy-rd 的两个值必须用 ``,``，
    写成 ``psy-rd=0.4:0.0`` 会被当成非法参数直接让编码器起不来。
    """
    fps = max(5, int(fps or 12))
    params = "aq-mode=2:chroma-qp-offset=-2"
    if detail:
        params = ("aq-mode=2:aq-strength=1.1:chroma-qp-offset=-2:"
                  "psy-rd=0.4,0.0:qcomp=0.7")
    return ["-preset", "veryfast", "-tune", "stillimage",
            "-crf", str(int(crf)), "-g", str(fps * 2),
            "-pix_fmt", "yuv420p",
            "-x264-params", params,
            "-movflags", "+faststart"]


def ffmpeg_exe() -> str:
    """返回可用的 ffmpeg 路径；找不到返回空串。"""
    try:
        import imageio_ffmpeg
        p = imageio_ffmpeg.get_ffmpeg_exe()
        return p if p and os.path.isfile(p) else ""
    except Exception:
        return ""


def _run(args, timeout=180) -> bool:
    if not args:
        return False
    try:
        r = subprocess.run(
            args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.returncode == 0
    except Exception:
        return False


def _stderr_of(args, timeout=30) -> str:
    """跑一条 ffmpeg 命令，把 stderr 文本拿回来（解析元信息用）。"""
    try:
        r = subprocess.run(
            args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.stderr.decode("utf-8", "ignore")
    except Exception:
        return ""


def probe_video(path: str) -> dict:
    """一次 ffmpeg 调用读全元信息：{w, h, fps, seconds, audio, vcodec}。

    失败返回空字典（调用方按 0 处理，不抛异常）。
    """
    out = {"w": 0, "h": 0, "fps": 0.0, "seconds": 0.0, "audio": False,
           "vcodec": ""}
    exe = ffmpeg_exe()
    if not exe or not path or not os.path.isfile(path):
        return out
    txt = _stderr_of([exe, "-hide_banner", "-i", path])
    if not txt:
        return out
    for line in txt.splitlines():
        s = line.strip()
        if "Duration:" in s:
            try:
                part = s.split("Duration:")[1].split(",")[0].strip()
                h, m, sec = part.split(":")
                out["seconds"] = round(int(h) * 3600 + int(m) * 60 + float(sec), 3)
            except Exception:
                pass
        if "Video:" in s and not out["w"]:
            try:
                out["vcodec"] = s.split("Video:")[1].split()[0].strip(",")
            except Exception:
                pass
            for tok in s.replace(",", " ").split():
                if "x" in tok and tok.replace("x", "").isdigit():
                    try:
                        w, h = tok.split("x")
                        out["w"], out["h"] = int(w), int(h)
                        break
                    except Exception:
                        continue
            # 帧率：形如 "30 fps" / "29.97 fps"（原行里是 "15 fps,"，逗号先去掉）
            toks = s.replace(",", " ").split()
            for i, tok in enumerate(toks):
                if tok == "fps" and i > 0:
                    try:
                        out["fps"] = round(float(toks[i - 1]), 3)
                    except Exception:
                        pass
                    break
        if "Audio:" in s:
            out["audio"] = True
    return out


def _even(n: int) -> int:
    n = int(n)
    return n - (n % 2) if n % 2 else n


def trim(src: str, out: str, start: float = 0.0, end: float = 0.0,
         accurate: bool = True, crf: int = 26) -> bool:
    """截取 [start, end) 段（end <= start 表示到结尾）。

    accurate=True 重新编码（逐帧精确，切片点不会跑到关键帧上）；
    accurate=False 直接 -c:v copy（瞬间完成，但起点会吸附到最近的关键帧）。
    有音轨时音频转 AAC 一起带走，保证成片能出声。
    """
    exe = ffmpeg_exe()
    if not exe or not os.path.isfile(src):
        return False
    info = probe_video(src)
    dur = info.get("seconds") or 0.0
    s = max(0.0, float(start or 0.0))
    if dur and s >= dur - 0.05:
        return False
    span = (float(end) - s) if (end and float(end) > s + 0.05) else (dur - s if dur else 0.0)
    args = [exe, "-y", "-hide_banner", "-loglevel", "error"]
    if s > 0.01:
        args += ["-ss", "%.3f" % s]
    args += ["-i", src]
    if span > 0:
        args += ["-t", "%.3f" % span]
    if accurate:
        args += ["-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage",
                 "-crf", str(int(crf)), "-pix_fmt", "yuv420p"]
    else:
        args += ["-c:v", "copy"]
    if info.get("audio"):
        args += ["-c:a", "aac", "-b:a", "64k"]
    else:
        args += ["-an"]
    args += ["-movflags", "+faststart", out]
    return _run(args, timeout=600) and os.path.isfile(out) and os.path.getsize(out) > 0


def transcode(src: str, out: str, width: int = 0, fps: int = 0,
              crf: int = 27, mute: bool = False, preset: str = "veryfast") -> bool:
    """转码：可选限宽（等比、高度取偶数）、限帧率、去音轨。

    限宽只缩不放：源比目标窄时原样留着（放大只会更糊更占地方）。
    """
    exe = ffmpeg_exe()
    if not exe or not os.path.isfile(src):
        return False
    vf = []
    if width and width > 0:
        sw = int((probe_video(src) or {}).get("w") or 0)
        if not sw or sw > width:          # 只有比目标宽才缩
            vf.append("scale=%d:-2:flags=lanczos" % _even(width))
    if fps and fps > 0:
        vf.append("fps=%d" % int(fps))
    args = [exe, "-y", "-hide_banner", "-loglevel", "error", "-i", src]
    if vf:
        args += ["-vf", ",".join(vf)]
    args += ["-c:v", "libx264", "-preset", preset, "-tune", "stillimage",
             "-crf", str(int(crf)), "-pix_fmt", "yuv420p"]
    if mute:
        args += ["-an"]
    else:
        args += ["-c:a", "aac", "-b:a", "64k"]
    args += ["-movflags", "+faststart", out]
    return _run(args, timeout=900) and os.path.isfile(out) and os.path.getsize(out) > 0


def strip_audio(src: str, out: str) -> bool:
    """去掉音轨（视频流直接复制，几乎瞬间完成）。"""
    exe = ffmpeg_exe()
    if not exe or not os.path.isfile(src):
        return False
    return _run([exe, "-y", "-hide_banner", "-loglevel", "error", "-i", src,
                 "-c:v", "copy", "-an", "-movflags", "+faststart", out]) \
        and os.path.isfile(out) and os.path.getsize(out) > 0


def extract_frame(src: str, out: str, at: float = 0.0, width: int = 0) -> bool:
    """抽一帧存成 PNG（封面 / 缩略图）。"""
    exe = ffmpeg_exe()
    if not exe or not os.path.isfile(src):
        return False
    args = [exe, "-y", "-hide_banner", "-loglevel", "error"]
    if at and at > 0.01:
        args += ["-ss", "%.3f" % float(at)]
    args += ["-i", src, "-frames:v", "1"]
    if width and width > 0:
        args += ["-vf", "scale=%d:-2:flags=lanczos" % _even(width)]
    args += [out]
    return _run(args) and os.path.isfile(out) and os.path.getsize(out) > 0


def gif_range(src: str, out: str, start: float = 0.0, end: float = 0.0,
              width: int = 960, fps: int = 6) -> bool:
    """按区间生成 GIF（两遍调色板，一次成型，不占内存囤帧）。"""
    exe = ffmpeg_exe()
    if not exe or not os.path.isfile(src):
        return False
    args = [exe, "-y", "-hide_banner", "-loglevel", "error"]
    if start and start > 0.01:
        args += ["-ss", "%.3f" % float(start)]
    args += ["-i", src]
    if end and end > start + 0.05:
        args += ["-t", "%.3f" % (float(end) - float(start))]
    args += ["-vf", ("fps=%d,scale=%d:-2:flags=lanczos,"
                     "split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse"
                     % (int(fps), _even(width))),
             "-loop", "0", out]
    try:
        r = subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                           timeout=600,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        ok = r.returncode == 0
    except Exception:
        ok = False
    if not ok:
        try:
            if os.path.isfile(out):
                os.remove(out)
        except Exception:
            pass
        return False
    return os.path.isfile(out) and os.path.getsize(out) > 0


def replace_audio(video: str, audio: str, out: str) -> bool:
    """用新音频替换视频音轨（视频流复制）。"""
    return mux_audio(video, audio, out, delay=0.0)


def wav_seconds(path: str) -> float:
    """wav 时长（秒）；读不出来返回 0。"""
    try:
        with wave.open(path, "rb") as wf:
            return round(wf.getnframes() / float(wf.getframerate() or _SAMPLE_RATE), 2)
    except Exception:
        return 0.0


def media_seconds(path: str) -> float:
    """任意音视频时长（秒）：wav 直接读头，其它交给 ffmpeg 解析。"""
    if not path or not os.path.isfile(path):
        return 0.0
    if path.lower().endswith(".wav"):
        d = wav_seconds(path)
        if d > 0:
            return d
    exe = ffmpeg_exe()
    if not exe:
        return 0.0
    try:
        r = subprocess.run([exe, "-hide_banner", "-i", path],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                           timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        txt = r.stderr.decode("utf-8", "ignore")
    except Exception:
        return 0.0
    for line in txt.splitlines():
        if "Duration:" in line:
            try:
                part = line.split("Duration:")[1].split(",")[0].strip()
                h, m, s = part.split(":")
                return round(int(h) * 3600 + int(m) * 60 + float(s), 2)
            except Exception:
                return 0.0
    return 0.0


_AUDIO_CACHE = {}


def has_audio_track(path: str) -> bool:
    """媒体文件里是否有音轨（带缓存，导出时同一文件不重复探测）。"""
    if not path or not os.path.isfile(path):
        return False
    try:
        key = (os.path.abspath(path), os.path.getsize(path), os.path.getmtime(path))
    except Exception:
        key = None
    if key is not None and key in _AUDIO_CACHE:
        return _AUDIO_CACHE[key]
    exe = ffmpeg_exe()
    if not exe:
        return False
    ok = False
    try:
        r = subprocess.run([exe, "-hide_banner", "-i", path],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                           timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        txt = r.stderr.decode("utf-8", "ignore")
        ok = "Audio:" in txt
    except Exception:
        ok = False
    if key is not None:
        _AUDIO_CACHE[key] = ok
    return ok


def save_pcm_wav(path: str, pcm: bytes, sample_rate: int = _SAMPLE_RATE,
                 channels: int = 1, sampwidth: int = _SAMPWIDTH) -> float:
    """把原始 PCM 写成 wav，返回时长（秒）。"""
    if not pcm:
        return 0.0
    try:
        with wave.open(path, "wb") as wf:
            wf.setnchannels(channels)
            wf.setsampwidth(sampwidth)
            wf.setframerate(sample_rate)
            wf.writeframes(pcm)
    except Exception:
        return 0.0
    return round(len(pcm) / float(sampwidth * channels * max(1, sample_rate)), 2)


def mux_audio(video: str, audio: str, out: str, delay: float = 0.0) -> bool:
    """把 audio 合成到 video 里（视频流直接复制，音频转 AAC）。

    - 音频比视频短：apad 补静音，用 -t 卡住视频时长（比 -shortest 可靠，
      -shortest 配无限 apad 会让 ffmpeg 卡死）；
    - delay > 0：音频整体延后（录屏启动比采集稍晚时对齐用）。
    """
    exe = ffmpeg_exe()
    if not exe or not os.path.isfile(video) or not os.path.isfile(audio):
        return False
    dur = media_seconds(video)
    filt = "apad"
    if delay and delay > 0.02:
        filt = "adelay=%d|%d,apad" % (int(delay * 1000), int(delay * 1000))
    args = [exe, "-y", "-hide_banner", "-loglevel", "error",
            "-i", video, "-i", audio,
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
            "-af", filt]
    if dur > 0.05:
        # 以视频长度为准截断（音频长了被裁、短了被补静音）
        args += ["-t", "%.3f" % dur]
    else:
        args += ["-shortest", "-fflags", "+shortest", "-max_interleave_delta", "0"]
    args += ["-movflags", "+faststart", out]
    if _run(args, timeout=120):
        return os.path.isfile(out) and os.path.getsize(out) > 0
    return False


def make_gif(video: str, out: str, width: int = 960, fps: int = 6) -> bool:
    """用 ffmpeg 的两遍调色板从 mp4 生成高质量 GIF。

    比"逐帧抓屏攒在内存里再拼 GIF"好两点：
    1. 录屏期间不用为 GIF 留几百帧的内存（长录屏能省下几百 MB）；
    2. palettegen 全局调色板 + stats_mode=diff，色彩更稳、文件更小。
    """
    exe = ffmpeg_exe()
    if not exe or not os.path.isfile(video):
        return False
    args = [
        exe, "-y", "-i", video,
        "-vf", ("fps=%d,scale=%d:-2:flags=lanczos,"
                "split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse"
                % (int(fps), int(width))),
        "-loop", "0", out,
    ]
    try:
        subprocess.run(args, capture_output=True, timeout=300)
        return os.path.isfile(out) and os.path.getsize(out) > 0
    except Exception:
        try:
            if os.path.isfile(out):
                os.remove(out)
        except Exception:
            pass
        return False


def wav_to_m4a(wav: str, out: str) -> bool:
    """wav → AAC(m4a)：PowerPoint 对音频型媒体对象兼容性更好。"""
    exe = ffmpeg_exe()
    if not exe or not os.path.isfile(wav):
        return False
    args = [exe, "-y", "-hide_banner", "-loglevel", "error",
            "-i", wav, "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart", out]
    return _run(args) and os.path.isfile(out) and os.path.getsize(out) > 0


def audio_poster(out_path: str, seconds: float = 0.0, label: str = "讲解",
                 width: int = 480, height: int = 180) -> str:
    """给 PPT 里的音频对象画一张封面小图（喇叭图标 + 时长）。"""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return ""
    img = Image.new("RGB", (width, height), (255, 255, 255))
    d = ImageDraw.Draw(img)
    accent = (46, 174, 106)
    d.rounded_rectangle([2, 2, width - 3, height - 3], radius=18,
                        fill=(244, 249, 246), outline=accent, width=3)
    # 喇叭图形
    cx, cy = 74, height // 2
    d.rounded_rectangle([cx - 34, cy - 16, cx - 12, cy + 16], radius=5, fill=accent)
    d.polygon([(cx - 12, cy - 16), (cx + 20, cy - 40), (cx + 20, cy + 40),
               (cx - 12, cy + 16)], fill=accent)
    for k, r in enumerate((26, 42)):
        d.arc([cx + 20 - r, cy - r, cx + 20 + r, cy + r], start=-52, end=52,
              fill=accent, width=5 + k)
    # 文字
    font_paths = ("C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/msyh.ttc",
                  "C:/Windows/Fonts/simhei.ttf")
    f1 = f2 = None
    for p in font_paths:
        if os.path.isfile(p):
            try:
                f1 = ImageFont.truetype(p, 40, index=0)
                f2 = ImageFont.truetype(p, 26, index=0)
                break
            except Exception:
                continue
    if f1 is None:
        f1 = f2 = ImageFont.load_default()
    d.text((132, height // 2 - 34), "▶ 点击播放%s" % label, font=f1, fill=(30, 40, 35))
    if seconds > 0:
        d.text((134, height // 2 + 20), "时长 %.1f 秒" % seconds, font=f2,
               fill=(110, 125, 118))
    try:
        img.save(out_path, "PNG")
        return out_path
    except Exception:
        return ""
