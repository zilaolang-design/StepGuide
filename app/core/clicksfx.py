# -*- coding: utf-8 -*-
"""点击音效：把短促的「咔」声按点击时刻混进录屏音轨。

借鉴 OpenScreen 的 click-sfx，但做法更适合 StepGuide 的实时录制：

* 录制期间只记 ``(墙钟秒, btn)``，不做任何音频处理（pynput 回调必须轻）；
* 收尾时把点击事件按「相对录音开始的偏移」渲染成一条 PCM，叠加到麦克风
  wav 上，写成一个**新的**混入 wav 专门给 mux 用；
* 原来的 voice wav 一个字节都不动 —— 编辑器还要拿它按现场步骤切讲解录音，
  混进点击声会污染每页的配音。

左/右/中键用不同音高，配合画面上的按键颜色，听也能听出是哪种点击。
没有麦克风时也能工作：此时基础轨就是一段静音，只有点击声。
"""
import math
import os
import wave

import numpy as np

RATE = 16000              # 与 recorder.AUDIO_RATE / voice.py 一致
DUR_MS = 34               # 短促，别盖住讲解
DEFAULT_VOLUME = 0.34
FREQS = {"left": 1500.0, "right": 1150.0, "middle": 1850.0}


def freq_of(btn) -> float:
    return FREQS.get(str(btn or "left"), FREQS["left"])


def tone(btn="left", volume=DEFAULT_VOLUME, rate=RATE, dur_ms=DUR_MS):
    """生成一段带快速包络的点击音（int16 ndarray）。

    基频 + 一点二次谐波 =「咔」而不是「嘟」；4ms 淡入 / 8ms 淡出防爆音。
    """
    rate = int(rate)
    n = max(1, int(rate * dur_ms / 1000.0))
    i = np.arange(n, dtype=np.float64)
    fi = max(1.0, rate * 0.004)
    fo = max(1.0, rate * 0.008)
    env = np.minimum(1.0, np.minimum(i / fi, (n - 1 - i) / fo))
    env = np.clip(env, 0.0, 1.0)
    f = freq_of(btn)
    sig = (0.80 * np.sin(2.0 * math.pi * f * i / rate)
           + 0.20 * np.sin(2.0 * math.pi * f * 2.1 * i / rate))
    return (sig * env * max(0.0, float(volume)) * 32767.0).astype(np.int16)


def read_wav(path, rate=RATE):
    """读成 int16 ndarray；采样率不同就线性重采样。失败返回 None。"""
    if not path or not os.path.isfile(path):
        return None
    try:
        with wave.open(path, "rb") as wf:
            ch, sw, sr = wf.getnchannels(), wf.getsampwidth(), wf.getframerate()
            raw = wf.readframes(wf.getnframes())
    except Exception:
        return None
    if sw != 2 or not raw:
        return None
    a = np.frombuffer(raw, dtype="<i2").astype(np.float32)
    if ch > 1:
        a = a[::ch]            # 只取左声道（录音本来就是单声道）
    if sr != rate and len(a) > 1:
        x = np.linspace(0.0, len(a) - 1, max(2, int(len(a) * rate / float(sr))))
        a = np.interp(x, np.arange(len(a)), a)
    return a.astype(np.int16)


def write_wav(path, arr, rate=RATE):
    """写 16bit 单声道 wav；返回落盘秒数（失败返回 0）。"""
    try:
        with wave.open(path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(int(rate))
            wf.writeframes(np.asarray(arr, dtype="<i2").tobytes())
        return round(len(arr) / float(rate), 2)
    except Exception:
        return 0.0


def mix_clicks(src_wav, events, dst_wav, volume=DEFAULT_VOLUME,
               rate=RATE, tail=0.45):
    """把 events=[(offset_sec, btn)] 混进 src_wav，写到 dst_wav。

    - src_wav 为空 / 不存在：造一条纯静音基础轨（只有点击声也能成片）；
    - 末尾自动留 tail 秒，保证最后一次点击的尾音不被截断；
    - 叠加后软限幅到 int16，绝不削波爆音；
    - 返回写入秒数；失败返回 0.0。
    """
    rate = int(rate)
    base = read_wav(src_wav, rate)
    ev = []
    for e in (events or []):
        try:
            t = max(0.0, float(e[0]))
            btn = str(e[1]) if len(e) > 1 else "left"
        except (TypeError, ValueError, IndexError):
            continue
        ev.append((t, btn))
    if not ev:
        return 0.0
    n = len(base) if base is not None else 0
    last = max(t for t, _b in ev)
    n = max(n, int((last + tail) * rate), rate // 2)
    buf = np.zeros(n, dtype=np.float32)
    if base is not None and len(base):
        buf[:min(n, len(base))] = base[:min(n, len(base))].astype(np.float32)
    for t, btn in ev:
        s = int(round(t * rate))
        if s >= n:
            continue
        seg = tone(btn, volume, rate)
        e = min(n, s + len(seg))
        if e > s:
            buf[s:e] += seg[:e - s].astype(np.float32)
    np.clip(buf, -32767.0, 32767.0, out=buf)
    return write_wav(dst_wav, buf.astype(np.int16), rate)


def peak_of(path):
    """整段音频的绝对值峰值（判断是不是全程静音）。"""
    a = read_wav(path)
    if a is None or not len(a):
        return 0
    return int(np.abs(a.astype(np.int32)).max())
