# -*- coding: utf-8 -*-
"""抓拍提示音：内存 WAV + 异步播放，零延迟、不阻塞界面。"""
import math
import struct

try:
    import winsound
except Exception:      # 非 Windows 环境
    winsound = None

_SR = 22050
_DATA = None


def _make_wav(freq=1500.0, dur_ms=34, volume=0.32):
    """生成一个带快速包络的短促“咔”声（PCM 16bit 单声道）。"""
    n = int(_SR * dur_ms / 1000)
    fade = max(1, int(_SR * 0.006))     # 6ms 淡入淡出，避免爆音
    frames = bytearray()
    for i in range(n):
        env = min(1.0, i / fade, (n - i) / fade)
        v = int(32767 * volume * env * math.sin(2 * math.pi * freq * i / _SR))
        frames += struct.pack("<h", v)
    data = bytes(frames)
    header = b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt "
    header += struct.pack("<IHHIIHH", 16, 1, 1, _SR, _SR * 2, 2, 16)
    header += b"data" + struct.pack("<I", len(data))
    return header + data


def _ensure():
    global _DATA
    if _DATA is None and winsound is not None:
        try:
            _DATA = _make_wav()
        except Exception:
            _DATA = b""
    return _DATA


def click():
    """立即异步播放抓拍声（不阻塞调用线程）。"""
    if winsound is None:
        return
    data = _ensure()
    if not data:
        return
    try:
        winsound.PlaySound(data, winsound.SND_MEMORY | winsound.SND_ASYNC |
                           winsound.SND_NODEFAULT)
    except Exception:
        try:
            winsound.MessageBeep(-1)
        except Exception:
            pass


def click_variant(btn="left"):
    """录制时实时播放对应鼠标键的点击声（v2.13，可选开关，默认关）。

    与 clicksfx.py 后期混进视频音轨的是**两件事**：这个只给操作者当场听，
    会被麦克风一同收进去；所以默认不开，避免和后期音效叠成双份。
    """
    if winsound is None:
        return
    freq = {"left": 1500.0, "right": 1150.0,
            "middle": 1850.0}.get(str(btn or "left"), 1500.0)
    try:
        data = _make_wav(freq=freq, dur_ms=30, volume=0.22)
        winsound.PlaySound(data, winsound.SND_MEMORY | winsound.SND_ASYNC |
                           winsound.SND_NODEFAULT)
    except Exception:
        pass


def warmup():
    """提前生成 WAV 数据，首次抓拍不做任何计算。"""
    _ensure()
