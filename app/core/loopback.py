# -*- coding: utf-8 -*-
"""系统声音（扬声器 WASAPI loopback）采集 + 多音轨混合。

Windows 上「录到电脑播放的声音」必须有回环采集能力。这里按优先级探测三种
后端，都没有就**明确降级**——绝不让录屏失败、也绝不影响原有麦克风录音：

  1. ``soundcard``：纯 Python + WASAPI，``get_microphone(include_loopback=True)``
     直接拿默认输出设备的回环流（最可靠，pip install soundcard 即可）；
  2. ``pyaudiowpatch``：PyAudio 的 WASAPI 分支，能枚举 isLoopbackDevice；
  3. ``sounddevice``：某些 PortAudio 构建会把「立体声混音 / Stereo Mix」暴露成
     普通输入设备，能找到就用。

采集和写盘都在独立线程里，PCM 边录边落盘（内存恒定），与 _AudioTap 同款。
收尾用 mix_tracks() 把「系统声音」「麦克风」「点击音效」按各自起始时刻叠成
一条音轨再交给 ffmpeg mux；原始 wav 一个字节都不改，编辑器仍可用它按步骤
切讲解录音。
"""
import os
import threading
import time
import wave

import numpy as np

from . import clicksfx

# 可选依赖延迟导入（v2.14 启动优化）：
# soundcard 在导入时会做 WASAPI COM 初始化（实测 ~85ms，连带 numpy 共 ~450ms），
# 而"系统声音"只占全部用户的一小部分。放在模块顶层会让每个用户都为它买单。
# 真正要用时才 import，缓存结果；没装的可选依赖也不会在启动时探测。
_SC_CACHE = {}
_SC_LOADED = False


def _lazy(mod_name):
    """按名延迟导入可选依赖，返回模块或 None（每个模块只试一次）。"""
    global _SC_LOADED
    if mod_name in _SC_CACHE:
        return _SC_CACHE[mod_name]
    try:
        m = __import__(mod_name)
    except Exception:                  # pragma: no cover - 没装是正常降级
        m = None
    _SC_CACHE[mod_name] = m
    return m


def _sc():
    return _lazy("soundcard")


def _pawp():
    return _lazy("pyaudiowpatch")


def _sd():
    return _lazy("sounddevice")

RATE = 16000
BLOCK = 1600
HINT_INSTALL = ("未检测到可用的回环采集后端；在 .venv 里执行 "
                "pip install soundcard 即可启用，或在 Windows 声音设置里"
                "启用「立体声混音」输入设备")


def _sd_loopback_device():
    """sounddevice 里找立体声混音/loopback 输入，返回 (index, name) 或 None。"""
    if _sd() is None:
        return None
    try:
        sd = _sd()
        apis = sd.query_hostapis()
        for i, d in enumerate(sd.query_devices()):
            if int(d.get("max_input_channels", 0)) < 1:
                continue
            name = str(d.get("name", ""))
            low = name.lower()
            api = ""
            try:
                api = str(apis[int(d.get("hostapi", 0))]["name"]).lower()
            except Exception:
                pass
            if ("loopback" in low or "stereo mix" in low or "立体声混音" in name
                    or "wasapi" in api and "loopback" in low):
                return (i, name)
    except Exception:
        pass
    return None


def _probe_sd(idx) -> bool:
    """sounddevice 里「看得到」不等于「打得开」：WDM-KS 的立体声混音常在被
    禁用 / 驱动不支持时仍列在设备表里，直接开流才会报 Invalid device。
    探测阶段用回调模式试开一次（几毫秒），失败就不把它算作可用后端。
    """
    if _sd() is None:
        return False
    try:
        with _sd().InputStream(samplerate=RATE, channels=1, dtype="float32",
                             device=int(idx), blocksize=BLOCK,
                             callback=lambda *_a: None):
            pass
        return True
    except Exception:
        return False


def _pawp_loopback_device():
    if _pawp() is None:
        return None
    try:
        pawp = _pawp()
        api = pawp.get_host_api_info_by_type(pawp.paWASAPI)
        for i in range(int(api.get("deviceCount", 0))):
            d = pawp.get_device_info_by_host_api_device_index(
                int(api["index"]), i)
            if int(d.get("maxInputChannels", 0)) > 0 and \
                    bool(d.get("isLoopbackDevice", False)):
                return (i, str(d.get("name", "")))
    except Exception:
        pass
    return None


def _pick_backend():
    """返回 (backend, detail)；没有可用后端返回 ("", 提示)。"""
    if _sc() is not None:
        try:
            sp = _sc().default_speaker()
            if sp is not None:
                return ("soundcard", str(getattr(sp, "name", "默认输出设备")))
        except Exception:
            pass
    dev = _pawp_loopback_device()
    if dev:
        return ("pyaudiowpatch", dev[1])
    dev = _sd_loopback_device()
    if dev and _probe_sd(dev[0]):
        return ("sounddevice", dev[1])
    return ("", HINT_INSTALL)


def available_info():
    """给设置页用：(是否能采, 说明文字)。不启动任何流，纯探测。"""
    backend, detail = _pick_backend()
    if not backend:
        return False, HINT_INSTALL
    return True, "%s · %s" % (backend, detail)


class LoopbackTap:
    """系统声音采集：独立线程边录边写 16k/16bit/单声道 wav。"""

    def __init__(self):
        self.error = ""
        self.peak = 0
        self.started_at = 0.0
        self.backend = ""
        self._stop = threading.Event()
        self._thread = None
        self._wf = None
        self._path = ""
        self._frames = 0
        self._lock = threading.Lock()

    @property
    def seconds(self):
        return self._frames / float(RATE)

    def start(self, wav_path: str = "") -> bool:
        backend, detail = _pick_backend()
        if not backend:
            self.error = HINT_INSTALL
            return False
        self.backend = backend
        try:
            self._path = wav_path
            self._wf = wave.open(wav_path, "wb") if wav_path else None
            if self._wf is not None:
                self._wf.setnchannels(1)
                self._wf.setsampwidth(2)
                self._wf.setframerate(RATE)
        except Exception as exc:
            self.error = "无法创建系统声音文件：%s" % exc
            self._close()
            return False
        self._stop.clear()
        self.started_at = time.time()
        self._thread = threading.Thread(target=self._run_loop,
                                        args=(backend, detail),
                                        daemon=True, name="clip-loopback")
        self._thread.start()
        return True

    def _run_loop(self, backend, detail):
        try:
            if backend == "soundcard":
                self._pump_soundcard()
            elif backend == "pyaudiowpatch":
                self._pump_pawp(detail)
            else:
                self._pump_sounddevice()
        except Exception as exc:
            self.error = "系统声音采集中断：%s" % exc
        finally:
            self._close()

    def _pump_soundcard(self):
        sc = _sc()
        if sc is None:                      # 延迟导入失败（没装/加载异常）
            raise RuntimeError("soundcard 后端不可用")
        sp = sc.default_speaker()
        mic = sc.get_microphone(id=str(sp.name), include_loopback=True)
        with mic.recorder(samplerate=RATE, channels=1) as rec:
            while not self._stop.is_set():
                data = rec.record(numframes=BLOCK)
                self._write(data)

    def _pump_sounddevice(self):
        dev = _sd_loopback_device()
        if not dev:
            self.error = "回环设备已消失"
            return

        def _cb(indata, frames, _time_info, _status):
            self._write(indata)

        with _sd().InputStream(samplerate=RATE, channels=1, dtype="float32",
                             device=dev[0], blocksize=BLOCK, callback=_cb):
            while not self._stop.is_set():
                time.sleep(0.05)

    def _pump_pawp(self, _detail):
        dev = _pawp_loopback_device()
        if not dev:
            self.error = "回环设备已消失"
            return
        p = _pawp().PyAudio()
        try:
            stream = p.open(format=_pawp().paFloat32, channels=1, rate=RATE,
                            input=True, input_device_index=dev[0],
                            frames_per_buffer=BLOCK)
            try:
                while not self._stop.is_set():
                    raw = stream.read(BLOCK, exception_on_overflow=False)
                    self._write(np.frombuffer(raw, dtype="<f4"))
            finally:
                stream.stop_stream()
                stream.close()
        finally:
            p.terminate()

    def _write(self, arr):
        """float32（可能多声道）→ int16 单声道，直接追加写盘。"""
        try:
            a = np.asarray(arr, dtype=np.float32)
            if a.ndim > 1 and a.shape[-1] > 1:
                a = a.mean(axis=-1)
            a = a.reshape(-1)
            if not a.size:
                return
            pcm = np.clip(a * 32767.0, -32767.0, 32767.0).astype("<i2")
            pk = int(np.abs(pcm.astype(np.int32)).max())
            if pk > self.peak:
                self.peak = pk
            with self._lock:
                if self._wf is None:
                    return
                self._wf.writeframes(pcm.tobytes())
                self._frames += len(pcm)
        except Exception as exc:
            self.error = self.error or "写系统声音失败：%s" % exc

    def _close(self):
        with self._lock:
            wf, self._wf = self._wf, None
        if wf is not None:
            try:
                wf.close()
            except Exception:
                pass

    def stop(self) -> float:
        self._stop.set()
        th = self._thread
        if th is not None:
            try:
                th.join(timeout=2.5)
            except Exception:
                pass
        self._close()
        return round(self._frames / float(RATE), 2)


def mix_tracks(tracks, dst, offsets=None, rate=RATE, tail=0.0):
    """把多条 wav 按各自起始偏移叠成一条，写 dst；返回秒数（失败 0）。

    tracks 里不存在的路径按空轨处理；offsets[i] > 0 表示这条轨晚开始
    （系统声音线程比麦克风晚启动几十毫秒时用得上）。软限幅防爆音。
    """
    items = []
    for i, p in enumerate(tracks or []):
        a = clicksfx.read_wav(p, rate)
        if a is None:
            a = np.zeros(0, dtype="<i2")
        off = 0.0
        if offsets and i < len(offsets):
            try:
                off = max(0.0, float(offsets[i]))
            except (TypeError, ValueError):
                off = 0.0
        items.append((off, a))
    if not items:
        return 0.0
    n = max(int((off + len(a) / float(rate)) * rate) for off, a in items)
    n = max(n + int(tail * rate), rate // 2)
    buf = np.zeros(n, dtype=np.float32)
    for off, a in items:
        s = int(round(off * rate))
        e = min(n, s + len(a))
        if e > s:
            buf[s:e] += a[:e - s].astype(np.float32)
    np.clip(buf, -32767.0, 32767.0, out=buf)
    if not os.path.isdir(os.path.dirname(dst) or "."):
        return 0.0
    return clicksfx.write_wav(dst, buf.astype(np.int16), rate)
