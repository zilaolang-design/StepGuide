# -*- coding: utf-8 -*-
"""录音：边操作边讲解，并按页面自动切段。

采样统一为 16kHz / 单声道 / 16bit PCM（vosk 与多数语音引擎的标准输入，
一份音频既能直接转写，也能在编辑器里试听）。

切段逻辑（与截图节奏同步）：
  start(guide)         开始采集，缓冲区从 0 起算
  mark(row)            新增了一页 → 把「此刻之前」的声音归给上一页，
                       从此刻起算作新一页的声音
  stop()               收尾，写出整段 wav + 每个步骤各自的 wav

落盘策略（v1.7 起为流式写盘）：整段 wav 在 start() 时就打开，音频回调里
每来一块就追加写入磁盘——内存里永远只保留当前 100ms 的块（约 6KB），
录几个小时内存占用也不增长。切段只是在收尾时按字节区间从磁盘流式拷出，
不再把整段 PCM 攒在内存里（旧版录 1 小时要占 ~115MB）。磁盘打开失败时
自动退回旧的内存缓冲模式。


产物（教程目录 voice/ 下）：
  voice_HHMMSS.wav              整段录音（可整段试听 / 手动下载转写）
  voice_003_HHMMSS.wav          第 3 页对应的那一段（文件名里带行号便于排查）
"""
import os
import threading
import time
import wave

import numpy as np
from PySide6.QtCore import QObject, Signal

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPWIDTH = 2          # 16bit
BLOCK_MS = 100
MIN_SEG_SEC = 0.35     # 短于这个时长的分段丢弃（避免一声「咔」也存一页）
MAX_SECONDS = 3 * 3600  # 安全上限
SAFETY_FRAMES = SAMPLE_RATE * MAX_SECONDS
COPY_CHUNK = 1 << 18   # 从磁盘切段时的拷贝块（256KB）


def input_devices():
    """返回 [(index, name, is_default), ...]；sounddevice 不可用时返回空表。"""
    try:
        import sounddevice as sd
        try:
            default_in = sd.default.device[0]
        except Exception:
            default_in = None
        out = []
        for i, d in enumerate(sd.query_devices()):
            if int(d.get("max_input_channels", 0)) <= 0:
                continue
            name = d.get("name", "输入设备 %d" % i)
            out.append((i, name, i == default_in))
        return out
    except Exception:
        return []


def default_device_index():
    for i, _name, is_def in input_devices():
        if is_def:
            return i
    devs = input_devices()
    return devs[0][0] if devs else None


def read_wav(path: str) -> bytes:
    """读取 16k 单声道 16bit wav 的原始 PCM。"""
    with wave.open(path, "rb") as wf:
        return wf.readframes(wf.getnframes())


def wav_seconds(path: str) -> float:
    try:
        with wave.open(path, "rb") as wf:
            return round(wf.getnframes() / float(wf.getframerate() or SAMPLE_RATE), 2)
    except Exception:
        return 0.0


class VoiceRecorder(QObject):
    """录音器：线程安全的音频缓冲 + 与页面同步的分段。"""

    tick = Signal(float)          # 已录秒数
    finished = Signal(dict)       # {"full":文件名, "total":秒, "segments":[{row,file,start,dur}]}
    failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.running = False
        self._stream = None
        self._chunks = []
        self._frames = 0
        self._lock = threading.Lock()
        self._segs = []          # [{row, start, end}]（帧偏移）
        self._cur = None         # 当前正在累积的分段
        self._guide = None
        self._device = None
        self._started_at = 0.0
        self._rms = 0.0          # 供界面显示音量
        # ---- 流式落盘 ----
        self._full_name = ""     # 整段 wav 文件名（磁盘模式）
        self._wf = None          # wave 写句柄（磁盘模式）
        self._disk = False       # True=边录边写盘；False=内存缓冲（降级）

    # ---------------- 控制 ----------------
    @property
    def level(self) -> float:
        """当前音量 0..1（界面定时读取，不做信号推送）。"""
        return self._rms

    @property
    def seconds(self) -> float:
        return self._frames / float(SAMPLE_RATE)

    def start(self, guide, device=None) -> bool:
        if self.running:
            return True
        try:
            import sounddevice as sd
        except Exception as exc:
            self.failed.emit("未安装 sounddevice，无法录音：%s" % exc)
            return False
        self._guide = guide
        self._device = default_device_index() if device is None else device
        with self._lock:
            self._chunks = []
            self._frames = 0
            self._segs = []
            self._cur = None
            self._rms = 0.0
            self._full_name = ""
            self._wf = None
            self._disk = False
        # 整段录音立刻落到磁盘上：内存只留当前块，录多久都不涨
        self._open_disk()
        try:
            self._stream = sd.InputStream(
                samplerate=SAMPLE_RATE, channels=CHANNELS, dtype="int16",
                blocksize=int(SAMPLE_RATE * BLOCK_MS / 1000),
                device=self._device, callback=self._on_audio)
            self._stream.start()
        except Exception as exc:
            self._stream = None
            self.failed.emit("打开麦克风失败：%s" % exc)
            return False
        self._started_at = time.time()
        self.running = True
        self.tick.emit(0.0)
        return True

    def mark(self, row):
        """页面切换：结束上一段（归上一页），从此刻起算新一页。"""
        if not self.running:
            return
        with self._lock:
            pos = self._frames
            if self._cur is not None:
                self._cur["end"] = pos
                self._segs.append(self._cur)
            self._cur = {"row": int(row), "start": pos, "end": None}

    def stop(self):
        if not self.running:
            return
        self.running = False
        try:
            if self._stream is not None:
                self._stream.stop()
                self._stream.close()
        except Exception:
            pass
        self._stream = None
        self._write_all()

    # ---------------- 磁盘直写 ----------------
    def _open_disk(self):
        """打开整段录音的 wav 文件（边录边写）。失败则退回内存模式。"""
        g = self._guide
        if g is None:
            return
        self._full_name = "voice_%s.wav" % time.strftime("%H%M%S")
        try:
            os.makedirs(g.voice_dir, exist_ok=True)
            self._wf = wave.open(os.path.join(g.voice_dir, self._full_name), "wb")
            self._wf.setnchannels(CHANNELS)
            self._wf.setsampwidth(SAMPWIDTH)
            self._wf.setframerate(SAMPLE_RATE)
            self._disk = True
        except Exception as exc:
            print("[voice] 磁盘直写不可用，改用内存缓冲:", exc)
            self._wf = None
            self._full_name = ""
            self._disk = False

    def _close_disk(self):
        wf, self._wf = self._wf, None
        if wf is not None:
            try:
                wf.close()          # close 时 wave 会回填正确的长度头
            except Exception:
                pass

    # ---------------- 采集回调（音频线程） ----------------
    def _on_audio(self, indata, frames, time_info, status):
        if not self.running:
            return
        buf = np.frombuffer(bytes(indata), dtype=np.int16)
        if buf.size == 0:
            return
        # 音量（界面用），仅取块内峰值，代价极小
        try:
            peak = float(np.abs(buf).max()) / 32768.0
        except Exception:
            peak = 0.0
        with self._lock:
            if self._frames >= SAFETY_FRAMES:
                return
            if self._disk and self._wf is not None:
                try:
                    self._wf.writeframes(buf.tobytes())   # 直接追加到磁盘
                except Exception:
                    self._disk = False                     # 写盘失败退回内存
                else:
                    self._frames += buf.size
                    self._rms = self._rms * 0.6 + peak * 0.4
                    return
            self._chunks.append(buf.copy())
            self._frames += buf.size
            self._rms = self._rms * 0.6 + peak * 0.4

    # ---------------- 落盘 ----------------
    def _pcm(self) -> bytes:
        with self._lock:
            if not self._chunks:
                return b""
            return np.concatenate(self._chunks).tobytes()

    def _write_wav(self, path, pcm):
        with wave.open(path, "wb") as wf:
            wf.setnchannels(CHANNELS)
            wf.setsampwidth(SAMPWIDTH)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(pcm)

    def _write_all(self):
        g = self._guide
        disk_mode = self._disk and bool(self._full_name)
        self._disk = False            # 本次会话结束，复位到非直写状态
        if disk_mode:
            self._close_disk()
            full_path = os.path.join(g.voice_dir, self._full_name) if g else ""
            total = wav_seconds(full_path) if full_path else 0.0
        else:
            pcm = self._pcm()
            total = round(len(pcm) / float(SAMPWIDTH) / SAMPLE_RATE, 2)
            full_path = ""
        if g is None or total <= 0:
            self.finished.emit({"full": "", "total": total, "segments": []})
            return

        if disk_mode:
            stamp = os.path.splitext(self._full_name)[0].replace("voice_", "", 1)
            full_name = self._full_name
        else:
            stamp = time.strftime("%H%M%S")
            full_name = "voice_%s.wav" % stamp
            try:
                self._write_wav(os.path.join(g.voice_dir, full_name), pcm)
            except Exception as exc:
                self.failed.emit("录音保存失败：%s" % exc)
                return

        # 收尾当前分段
        with self._lock:
            if self._cur is not None:
                self._cur["end"] = self._frames
                self._segs.append(self._cur)
                self._cur = None
            segs = list(self._segs)

        out = []
        for s in segs:
            t0 = max(0, int(s.get("start") or 0))
            t1 = int(s.get("end") or 0)
            if t1 <= t0:
                continue
            dur = (t1 - t0) / float(SAMPLE_RATE)
            if dur < MIN_SEG_SEC:
                continue
            name = "voice_%03d_%s.wav" % (int(s["row"]) + 1, stamp)
            try:
                if disk_mode:
                    self._slice_wav(full_path, t0, t1,
                                    os.path.join(g.voice_dir, name))
                else:
                    self._write_wav(os.path.join(g.voice_dir, name),
                                    pcm[t0 * SAMPWIDTH:t1 * SAMPWIDTH])
            except Exception as exc:
                print("[voice] 分段保存失败:", exc)
                continue
            out.append({"row": int(s["row"]), "file": name,
                        "start": round(t0 / float(SAMPLE_RATE), 2),
                        "dur": round(dur, 2)})

        self.finished.emit({"full": full_name, "total": total, "segments": out})

    @staticmethod
    def _slice_wav(src: str, f0: int, f1: int, dst: str):
        """从整段 wav 里把 [f0, f1) 帧区间流式拷出（256KB 一块，不占内存）。"""
        with wave.open(src, "rb") as rd:
            rd.setpos(min(f0, rd.getnframes() - 1))
            left = min(f1, rd.getnframes()) - f0
            with wave.open(dst, "wb") as wf:
                wf.setnchannels(CHANNELS)
                wf.setsampwidth(SAMPWIDTH)
                wf.setframerate(SAMPLE_RATE)
                while left > 0:
                    n = min(left, COPY_CHUNK // SAMPWIDTH)
                    data = rd.readframes(n)
                    if not data:
                        break
                    wf.writeframes(data)
                    left -= len(data) // SAMPWIDTH


def transcribe_wav(path: str, model, on_tick=None) -> str:
    """用 vosk 把一段 wav 转成文字；model 为已加载的 vosk.Model。"""
    import json as _json
    from vosk import KaldiRecognizer
    rec = KaldiRecognizer(model, SAMPLE_RATE)
    rec.SetWords(False)
    parts = []
    with wave.open(path, "rb") as wf:
        while True:
            data = wf.readframes(4000)
            if not data:
                break
            if rec.AcceptWaveform(data):
                txt = _json.loads(rec.Result()).get("text", "")
                if txt:
                    parts.append(txt)
    tail = _json.loads(rec.FinalResult()).get("text", "")
    if tail:
        parts.append(tail)
    text = " ".join(p.strip() for p in parts if p.strip()).strip()
    return clean_text(text)


def clean_text(text: str) -> str:
    """vosk 中文结果按词加空格，这里去掉汉字之间的空格并做基本断句。"""
    import re
    if not text:
        return ""
    text = re.sub(r"\s+", " ", text).strip()
    # 汉字之间不需要空格
    text = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", text)
    # 英文/数字与汉字之间保留一个空格
    text = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[A-Za-z0-9])", " ", text)
    text = re.sub(r"(?<=[A-Za-z0-9])\s+(?=[\u4e00-\u9fff])", " ", text)
    return text
