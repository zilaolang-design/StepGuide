# -*- coding: utf-8 -*-
"""录屏片段录制器：整屏录制一小段操作动画。

产物（都放在教程目录 clips/ 下）：
  clip_HHMMSS.mp4          H.264 视频（带麦克风音轨，HTML / PPT 里都能出声）
  clip_HHMMSS.gif          同段动画 GIF（无声音，PPT 里可直接动起来）
  clip_HHMMSS_poster.png   封面帧（PDF / 预览用）

音频：录制时同步打开麦克风，录完用 ffmpeg 把 wav 合成进 MP4（视频流直接复制，
所以不额外消耗编码时间）。没有麦克风 / ffmpeg 时自动降级成无声视频，不阻塞录制。
"""
import os
import queue
import threading
import time
import wave
from collections import deque

import imageio.v2 as imageio      # 顶层导入：绝不在子线程里 import
import mss                        # 同上：子线程 import 会与主线程的导入锁互锁
import numpy as np
from PIL import Image, ImageFilter
from PySide6.QtCore import QObject, Qt, Signal

from . import diffimg, media, storage   # storage 顶层导入：子线程 import 会卡死
from . import cursor as cursor_mod
from . import keycap
from . import camera as camera_mod      # 点击自动放大 / 光标平滑（v2.13）
from . import clicksfx                 # 点击音效（v2.13）
from . import sound                    # 录制时实时点击声（可选）
from . import winregion                # 窗口/区域录制的矩形规范化（v2.13）
from . import loopback                  # 系统声音回环采集（v2.13，可降级）
from . import cliptrack                 # 事件轨迹侧车（v2.14，自动剪辑要用）

try:                                   # 可选依赖：没装也能录无声视频
    import sounddevice as _sd
except Exception:                      # pragma: no cover
    _sd = None

MAX_WIDTH = 0           # 录制分辨率上限（0=保持屏幕原尺寸，最清晰）
GIF_WIDTH = 960         # GIF 宽度（低于 mp4，控制体积；960 已足够看清文字）
GIF_FPS = 6
AUDIO_RATE = 16000      # 与 voice.py 保持一致：16k 单声道 16bit
_SILENCE_PEAK = 120     # 采样峰值噪声门（约 -48dBFS）：全程低于它=没录到声音
AUDIO_BLOCK = 1600
PAGE_SETTLE = 0.5       # 点击后等待界面动画稳定的秒数，再判断是否换页
CURSOR_SIZE = 28        # 画面里光标箭头的高度（像素）
KEYS_SIZE = 26          # 画面里快捷键键帽的字号（像素）
CLICK_RING = 0.45       # 点击高亮环持续秒数
CLICK_FX_SEC = 0.22     # v2.13 按下瞬间白闪 / 箭头放大的持续秒数
WRITE_QUEUE = 6         # 写盘队列深度（≈0.5 秒）：满了丢帧，绝不拖住抓屏
FLUSH_EVERY = 24        # 每多少帧把编码器管道刷一次（定时落盘）
SEG_MB_DEFAULT = 120    # 按体积分段：每段约 120MB（0=不分段；配置 clip_seg_mb）
SIZE_CHECK_EVERY = 10   # 每多少帧查一次当前段体积（getsize 有开销）


def list_monitors():
    """列出可录的屏幕：[{index,label,left,top,width,height,primary}]。

    mss 的 monitors[0] 是"所有屏幕合并成的大矩形"，1..n 才是单块屏。
    投屏 / 扩展屏就是在 1..n 里多出来的那几块。
    """
    out = []
    try:
        import mss
        with mss.MSS() as s:
            mons = list(s.monitors)
    except Exception:
        return out
    if not mons:
        return out
    total = len(mons) - 1
    for i, m in enumerate(mons):
        if i == 0:
            label = "全部屏幕（合并 %d×%d）" % (m["width"], m["height"])
        else:
            # 屏幕序号按 mss 顺序；主屏通常在 (0,0)
            primary = (m["left"] == 0 and m["top"] == 0)
            label = "显示器 %d · %d×%d%s" % (
                i, m["width"], m["height"], "（主屏）" if primary else "")
        out.append({"index": i, "label": label,
                    "left": int(m["left"]), "top": int(m["top"]),
                    "width": int(m["width"]), "height": int(m["height"]),
                    "virtual": i == 0, "count": total})
    return out


def _pick_monitor(mons, index: int):
    """按序号取 monitors 里的一块；越界就退回"全部屏幕"。"""
    try:
        idx = int(index)
    except Exception:
        idx = 0
    if 0 <= idx < len(mons):
        return mons[idx]
    return mons[0]


def _crop_to_monitor(img, mon, virt=None, mons=None):
    """把整屏图裁成"正在录的那块屏"（多屏/投屏时抓拍必须对齐录屏画面）。

    grab_clean 抓的是合并虚拟桌面（monitors[0]），这块图的像素空间和单块屏的
    坐标**不是同一套**：
      · 副屏在主屏左侧时，mon 的 left 是负数（虚拟原点 ≠ 0）；
      · 混 DPI 缩放时合并图尺寸也不等于各屏尺寸之和（本机 1920+2560 的横排，
        合并图却报 3748×2520）。
    直接拿 mon 的绝对坐标去 crop 会因为越界校验失败而原样返回整张合并图 ——
    用户看到的"抓拍又是合并屏"就是这里。所以先算所有屏的包围盒，再把 mon 的
    矩形按 img 尺寸等比映射进去（负原点、缩放差异一并解决）。
    """
    try:
        if img is None or not mon:
            return img
        bw, bh, bx, by = img.width, img.height, 0, 0
        rects = []
        for m in (mons or []):
            try:
                rects.append((int(m["left"]), int(m["top"]),
                              int(m["width"]), int(m["height"])))
            except Exception:
                continue
        if rects:
            bx = min(r[0] for r in rects)
            by = min(r[1] for r in rects)
            bw = max(r[0] + r[2] for r in rects) - bx
            bh = max(r[1] + r[3] for r in rects) - by
        elif virt:
            bx = int(virt.get("left") or 0)
            by = int(virt.get("top") or 0)
            bw = int(virt.get("width") or 0) or img.width
            bh = int(virt.get("height") or 0) or img.height
        if bw <= 0 or bh <= 0:
            bw, bh = img.width, img.height
        sx = img.width / float(bw)
        sy = img.height / float(bh)
        w = int(mon.get("width") or 0)
        h = int(mon.get("height") or 0)
        if w <= 0 or h <= 0:
            return img
        x = int(round((int(mon.get("left") or 0) - bx) * sx))
        y = int(round((int(mon.get("top") or 0) - by) * sy))
        cw = int(round(w * sx))
        ch = int(round(h * sy))
        if abs(sx - 1.0) < 1e-3 and abs(sy - 1.0) < 1e-3 \
                and x == 0 and y == 0 and cw >= img.width and ch >= img.height:
            return img                      # 已经是这块屏（单屏合并/全屏）
        box = (x, y, x + cw, y + ch)
        if box[0] < 0 or box[1] < 0 or box[2] > img.width or box[3] > img.height:
            return img                      # 几何对不上就整张返回，别裁出黑边
        return img.crop(box)
    except Exception:
        return img


def _even(v: int) -> int:
    """H.264(yuv420p) 要求宽高都是偶数，奇数会直接拒绝编码（整段录屏作废）。"""
    v = int(v)
    return v if v % 2 == 0 else v - 1


def _shrink(img, max_w: int):
    """把帧缩到 max_w 宽，返回 (新图, 缩放比 k)。

    v2.12：真正的算法移到 ``resample.frame_resize()`` —— 整数倍 reduce
    之后**只做一次 LANCZOS**。旧版第二段用 BILINEAR，两段重采样把界面
    小字糊掉了。这里保留同名包装，老测试/调用方不用改。
    """
    from . import resample
    return resample.frame_resize(img, max_w)


_SENTINEL = object()


class _FrameWriter(threading.Thread):
    """独立写盘线程：抓屏线程只负责把帧丢进队列，编码/落盘在这里做。

    为什么必须有这一层：
    - imageio 的 append_data 是**同步**写 ffmpeg 管道的，编码跟不上时抓屏线程
      会被卡住，表现就是录屏卡顿、掉帧、时间戳越拖越偏；
    - 队列限长（默认 6 帧）后，编码再慢也只是丢几帧，抓屏节奏纹丝不动；
    - 每帧都立刻进管道、每 24 帧 flush 一次，所以内存占用恒定（不囤帧），
      磁盘上随时都有已写入的数据，进程被强杀也只损失最后不到 1 秒。
    """

    def __init__(self, path, fps, quality=8, maxsize=WRITE_QUEUE, crf=0,
                 detail=False):
        super().__init__(daemon=True, name="clip-writer")
        self.path = path
        self.fps = max(1, int(fps))
        self.quality = quality
        self.crf = int(crf or 0)
        self.detail = bool(detail)      # v2.13 细节保持编码（默认 False）
        self.q = queue.Queue(maxsize=max(2, int(maxsize)))
        self.dropped = 0        # 因编码跟不上而丢掉的帧
        self.frames = 0         # 真正写进视频的帧
        self.error = ""
        self._writer = None
        self._closing = False

    # ---------- 给抓屏线程用（全部非阻塞） ----------
    def push(self, arr) -> bool:
        if self._closing or self.error:
            return False
        try:
            self.q.put_nowait(arr)
            return True
        except queue.Full:
            self.dropped += 1
            return False

    def close(self, timeout=180):
        """把队列里剩下的帧写完再收尾（阻塞，但只在停止录制时调一次）。"""
        if self._closing:
            self.join(timeout)
            return
        self._closing = True
        try:
            self.q.put(_SENTINEL, timeout=10)
        except queue.Full:
            try:
                self.q.get_nowait()
                self.q.put_nowait(_SENTINEL)
            except Exception:
                pass
        self.join(timeout)

    # ---------- 写盘线程 ----------
    def run(self):
        # quality=None + 自己给 output_params：imageio 的 quality 档位太粗，
        # quality=8 会翻成 -crf 10（近无损），录屏能录出每分钟 30MB。这里直接
        # 指定 CRF，体积差 4~8 倍，界面文字仍然清楚。
        kw = {"fps": self.fps, "codec": "libx264", "macro_block_size": None,
              "ffmpeg_log_level": "error"}
        if self.crf:
            kw["quality"] = None
            kw["output_params"] = media.x264_params(
                self.crf, self.fps, detail=self.detail)
        else:
            kw["quality"] = self.quality
        try:
            self._writer = imageio.get_writer(self.path, **kw)
        except Exception as exc:
            self.error = "编码器启动失败：%s" % exc
            self._drain()
            return
        while True:
            item = self.q.get()
            if item is _SENTINEL:
                break
            try:
                self._writer.append_data(item)
                self.frames += 1
                if self.frames % FLUSH_EVERY == 0:
                    self._flush()
            except Exception as exc:
                self.error = "写入视频失败：%s" % exc
                break
        self._flush()
        try:
            if self._writer is not None:
                self._writer.close()
        except Exception:
            pass
        self._writer = None
        self._drain()

    def _flush(self):
        """把 ffmpeg 子进程的 stdin 缓冲推出去，让数据真正落到磁盘。"""
        try:
            proc = getattr(self._writer, "_proc", None)
            if proc is not None and proc.stdin is not None:
                proc.stdin.flush()
        except Exception:
            pass

    def _drain(self):
        """吞掉队列里剩下的帧，避免 push 端或 close 端卡死。"""
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                return


class _AudioTap:
    """录制期间临时占用麦克风，PCM **边录边写盘**（失败就静默降级）。

    老实现把整段 PCM 攒在内存里，10 分钟就是 19MB，还要在停止时一次性
    join+写盘（尖峰）。现在回调里直接 writeframes 追加到 wav：
    内存恒定在几个块，磁盘上随时都是完整可播的 wav。
    """

    def __init__(self, device=None):
        self.device = device
        self.error = ""
        self._stream = None
        self._wf = None
        self._path = ""
        self._lock = threading.Lock()
        self._frames = 0
        self.peak = 0               # 采样峰值（int16，32768=满幅）：判断是不是静音

    @property
    def seconds(self) -> float:
        return self._frames / float(AUDIO_RATE)

    def start(self, wav_path: str = "") -> bool:
        sd = _sd
        if sd is None:
            self.error = "未安装 sounddevice（或加载失败）"
            return False
        if self.device is None:
            try:
                from .voice import default_device_index
                self.device = default_device_index()
            except Exception:
                self.device = None

        if wav_path:
            try:
                self._path = wav_path
                self._wf = wave.open(wav_path, "wb")
                self._wf.setnchannels(1)
                self._wf.setsampwidth(2)
                self._wf.setframerate(AUDIO_RATE)
            except Exception as exc:
                self._wf = None
                self.error = "无法创建录音文件：%s" % exc
                return False

        def _cb(indata, frames, time_info, status):
            try:
                buf = bytes(indata)
            except Exception:
                return
            if not buf:
                return
            self._note_peak(buf)
            with self._lock:
                if self._wf is None:
                    return
                try:
                    self._wf.writeframes(buf)      # 直接追加进磁盘，不攒内存
                    self._frames += len(buf) // 2
                except Exception:
                    pass

        try:
            self._stream = sd.InputStream(
                samplerate=AUDIO_RATE, channels=1, dtype="int16",
                blocksize=AUDIO_BLOCK, device=self.device, callback=_cb)
            self._stream.start()
        except Exception as exc:
            self._stream = None
            self.error = "打开麦克风失败：%s" % exc
            self._close_wav()
            return False
        return True

    def _note_peak(self, buf: bytes):
        """采样峰值统计（每 8 个样本抽 1 个）：判断整段是不是静音用。"""
        try:
            mv = 0
            for i in range(0, len(buf) - 1, 16):
                v = int.from_bytes(buf[i:i + 2], "little", signed=True)
                if v < 0:
                    v = -v
                if v > mv:
                    mv = v
            if mv > self.peak:
                self.peak = mv
        except Exception:
            pass

    def _close_wav(self):
        with self._lock:
            wf, self._wf = self._wf, None
        if wf is not None:
            try:
                wf.close()
            except Exception:
                pass

    def stop(self, wav_path: str = "") -> float:
        try:
            if self._stream is not None:
                self._stream.stop()
                self._stream.close()
        except Exception:
            pass
        self._stream = None
        self._close_wav()
        sec = round(self._frames / float(AUDIO_RATE), 2)
        return sec


class ClipRecorder(QObject):
    tick = Signal(float)        # 已录制秒数
    finished = Signal(dict)     # {video,gif,poster,duration,has_audio,audio_sec}
    failed = Signal(str)
    # 录屏时点了鼠标且页面变了：emit(PIL 图像, [[x,y],..] 相对虚拟桌面原点，
    # 是换页前静默窗口里的全部点击)
    page_changed = Signal(object, list)
    # 录屏时点了鼠标但页面没变：emit(PIL 图像, [[x,y],..])——编辑器把点击
    # 合并进当前页的现场步骤（同页多点编号），和「录制教程」的自动模式一致
    page_clicked = Signal(object, list)
    # 录屏中请求抓拍（v2.10 起换主功能抓拍）：通知 UI 层弹「高级截图」
    # 覆盖层（SnapOverlay）——冻结帧、标注、贴图、AI 全走主功能那套；
    # UI 层收到后一般用 host.start_recording_snap() 打开覆盖层，
    # 教程录制把成品落成新步骤，独立录屏落进抓拍库
    snap_ui_requested = Signal()
    # 内部用：请主线程补抓遮罩底片（录制线程不能碰 Qt 窗口）
    _mask_refresh_req = Signal()
    # 内部用：录屏开始时给目标屏做一次像素标定（BlockingQueuedConnection 阻塞）
    _mask_calib_req = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.running = False
        self._stop_flag = threading.Event()
        self._thread = None
        self._guide = None
        self._mask = None
        self.audio_error = ""
        # ---- 点击驱动的换页检测（track_pages=True 时启用） ----
        self._track = False
        self._clicks = deque()      # (ts, x, y, btn)  btn: left/right/middle
        self._marks = []            # 全部点击（不被换页检测吃掉，用来画高亮环）
        self._mlistener = None
        self._last_sig = None
        self._cursor_on = True
        self._out_dir = ""
        # 本次录制时间轴的零点（墙钟秒）：视频第 0 秒对应的「现在」。
        # 主功能「同时录屏」靠它把每个步骤的时刻对齐到录像里的秒数。
        self.started_at = 0.0
        # ---- 快捷键提示（录屏时把按下的组合键画进画面） ----
        self._keys = []             # [(时间戳, "Ctrl + Shift + S")]
        self._mods = set()          # 当前按住的修饰键
        self._klistener = None
        self._keys_on = False
        self._keys_size = KEYS_SIZE
        self._keys_corner = "bl"
        # 抓拍请求（悬浮条按钮 / 快捷键置位，录制线程下一帧消费）
        self._snap_flag = False
        self._snap_key = ""             # 抓拍快捷键名（如 "f7"；空=不启用）
        # ---- 暂停 ----
        self._pause_ev = threading.Event()
        self._mask_refresh_req.connect(self._on_mask_refresh_req)
        # 标定：阻塞式跨线程调用（录制线程 emit 后等主线程量完再继续）
        self._mask_calib_req.connect(
            self._on_mask_calib_req, Qt.BlockingQueuedConnection)
        # ---- 按体积分段（MB；0=不分段） ----
        self._seg_mb = SEG_MB_DEFAULT
        self._monitor = 0               # 录哪块屏（mss monitors 下标）
        # ---- v2.13 镜头增强（全部默认关闭，None=跟随设置页） ----
        self._zoom_override = None      # True/False 覆盖 clip_zoom
        self._smooth_override = None    # True/False 覆盖 clip_cursor_smooth
        self._region = None             # (left, top, width, height) 窗口/区域录制
        self._region_clear = False      # 本次强制整屏（忽略设置里的区域）
        self._sys_override = None       # 本次是否录系统声音（None=跟随设置）
        self._detail_override = None    # 本次是否开细节保持（None=跟随设置）
        # 点击音效 / 特效（全部默认关；_click_events 只记墙钟秒与按键名）
        self._sfx_on = False
        self._fx_on = False
        self._sfx_live = False
        self._click_events = []

    # ---------------- 控制 ----------------
    def start(self, guide, max_seconds=None, fps: int = 12, fmt: str = "mp4",
              audio: bool = True, device=None, mask=None, track_pages: bool = False,
              cursor: bool = True, out_dir: str = "", show_keys=None,
              snap_key: str = "", seg_mb: float = -1, monitor: int = -1,
              zoom=None, cursor_smooth=None, region=None,
              click_sfx=None, click_fx=None, region_clear=False,
              system_audio=None, detail=None):
        """max_seconds=None 表示不限时长，由用户手动停止（不再有安全上限，
        超长录制按体积分段：每段约 seg_mb MB，文件名 _p01/_p02 自动排序）。
        fmt: "mp4" / "gif" / "both"
        audio=True 时同时采集麦克风并合成进 MP4。
        mask：BarMask，逐帧把浮动工具条涂掉（None=不处理）。
        track_pages=True 时监听鼠标：点击后页面变了就发 page_changed，
        编辑器据此在录制过程中现场生成步骤（不用等录完再补截图）。
        cursor=True 时把鼠标光标（以及点击高亮）画进画面——mss 抓屏不含光标。
        show_keys=None 时读配置 clip_keys；True 时把按下的快捷键画成键帽贴到
        画面左下角（录"按 Ctrl+S 保存"这类操作时看的人一眼就跟上了）。
        snap_key：抓拍快捷键名（如 "f7"；空=不启用）。按下的瞬间本线程
        发 snap_ui_requested 信号——UI 层弹出主功能高级截图。
        seg_mb：单段体积上限（MB）。-1=读配置 clip_seg_mb（默认 120，0=不分段）。
        monitor：显示器序号（mss 的 monitors 下标；0=所有屏幕合并，1..n=单屏）。
        -1=读配置 clip_monitor。接投屏/多屏时用它指定录哪一块。
        out_dir：产物落盘目录（空=教程自己的 clips/，non-empty 用素材库目录
        做独立录屏时传入）。
        zoom / cursor_smooth：v2.13 的「点击自动放大」「光标平滑」显式开关，
        None=跟随设置页（默认都是关）。录制选项对话框可以逐次覆盖。
        region：(left, top, width, height) 虚拟桌面像素，指定窗口/区域录制；
        None=沿用原来的「录哪块屏」。
        click_sfx / click_fx：v2.13 的「点击音效」「按下瞬间特效」显式开关，
        None=跟随设置页（默认都是关）。
        system_audio / detail：「系统声音」「细节保持编码」显式开关，
        None=跟随设置页。录制选项对话框可以逐次覆盖，不写回全局配置。
        """
        if self.running:
            return
        self.running = True
        self._zoom_override = None if zoom is None else bool(zoom)
        self._smooth_override = None if cursor_smooth is None \
            else bool(cursor_smooth)
        self._region = region
        self._region_clear = bool(region_clear)
        self._sys_override = None if system_audio is None \
            else bool(system_audio)
        self._detail_override = None if detail is None else bool(detail)
        self.audio_error = ""
        self._stop_flag.clear()
        self._pause_ev.clear()
        self._snap_flag = False
        self._snap_key = str(snap_key or "").lower()
        if seg_mb >= 0:
            self._seg_mb = float(seg_mb)
        else:
            try:
                self._seg_mb = max(0.0, float(storage.load_config().get(
                    "clip_seg_mb", SEG_MB_DEFAULT)))
            except Exception:
                self._seg_mb = SEG_MB_DEFAULT
        self._guide = guide
        self._mask = mask
        # 录哪块屏：显式给了就用，否则跟随设置（接投屏时最常改这一项）
        if monitor is not None and int(monitor) >= 0:
            self._monitor = int(monitor)
        else:
            try:
                self._monitor = max(0, int(storage.load_config().get(
                    "clip_monitor", 0)))
            except Exception:
                self._monitor = 0
        self._out_dir = out_dir or ""
        self._clicks.clear()
        self._marks = []
        self.started_at = 0.0
        self._events = []          # 现场步骤事件（抓拍/换页），收尾按它切讲解录音
        self._last_sig = None
        self._cursor_on = bool(cursor)
        # 快捷键提示：配置里有两个开关（是否画 / 字号）
        try:
            cfg = storage.load_config() or {}
        except Exception:
            cfg = {}
        self._keys_on = bool(cfg.get("clip_keys", True) if show_keys is None
                             else show_keys)
        try:
            self._keys_size = max(14, min(48, int(cfg.get("clip_keys_size",
                                                          KEYS_SIZE) or KEYS_SIZE)))
        except Exception:
            self._keys_size = KEYS_SIZE
        self._keys_corner = str(cfg.get("clip_keys_corner") or "bl")
        # v2.13 点击音效 / 特效：默认全关；显式参数可逐次覆盖
        self._sfx_on = bool(cfg.get("clip_click_sfx", False)
                            if click_sfx is None else click_sfx)
        self._fx_on = bool(cfg.get("clip_click_fx", False)
                           if click_fx is None else click_fx)
        self._sfx_live = bool(cfg.get("clip_click_sfx_live", False))
        # 窗口/区域录制：显式给了就用，否则跟随设置页存的 clip_region。
        # 旧配置没有这个键 → None，录制线程原样走「录哪块屏」。
        if self._region is None and not self._region_clear:
            try:
                self._region = winregion.region_from_cfg(
                    cfg.get("clip_region"))
            except Exception:
                self._region = None
        self._click_events = []
        self._keys = []
        self._mods = set()
        # 预热：ffmpeg 可执行文件的探测/校验（imageio_ffmpeg 用 lru_cache + 子进程
        # 校验）必须在主线程先做一次——放到写盘线程里首次调用会卡死在子进程上，
        # 表现就是"点结束没反应"。
        try:
            media.ffmpeg_exe()
        except Exception:
            pass
        # 光标要画：即使不做换页检测也要监听点击（高亮环要用）。
        # v2.13：只开点击音效/特效、不画光标时同样必须监听点击。
        self._start_click_listener(
            track_pages or self._cursor_on or self._sfx_on or self._fx_on
            or self._sfx_live, track_pages)
        # 键盘监听：键帽提示要用；抓拍快捷键也要用（两者任一开启即启动）
        self._start_key_listener(self._keys_on or bool(self._snap_key))
        self._thread = threading.Thread(
            target=self._safe_run,
            args=(guide, max_seconds, fps, fmt, audio, device, self._cursor_on),
            daemon=True)
        self._thread.start()

    # ---------------- 暂停 / 继续 ----------------
    def pause(self):
        """暂停录制：画面不抓、计时冻结（麦克风继续，收尾时按段对齐音轨）。"""
        self._pause_ev.set()

    def resume(self):
        self._pause_ev.clear()

    @property
    def is_paused(self) -> bool:
        return self._pause_ev.is_set()

    def _start_click_listener(self, listen: bool, pages: bool = False):
        self._track = False
        self._mlistener = None
        if not listen:
            return
        try:
            from pynput import mouse
        except Exception as exc:
            print("[clip] 换页检测不可用（缺 pynput）:", exc)
            return

        def on_click(x, y, button, pressed):
            # v2.11.4：左/右/中键都算操作（右键弹菜单同样是教程步骤）。
            # 其余键（侧键等）忽略——通常不属于教学动作。
            if not pressed:
                return
            btn = ""
            if button == mouse.Button.left:
                btn = "left"
            elif button == mouse.Button.right:
                btn = "right"
            elif button == mouse.Button.middle:
                btn = "middle"
            if not btn:
                return
            ts = time.time()
            self._clicks.append((ts, int(x), int(y), btn))
            if len(self._marks) < 4000:
                self._marks.append((ts, int(x), int(y), btn))
            # v2.13：回调里只记两个数，音频渲染全部留到收尾（回调必须轻）
            if self._sfx_on and len(self._click_events) < 4000:
                self._click_events.append((ts, btn))
            if self._sfx_live:
                try:
                    sound.click_variant(btn)
                except Exception:
                    pass

        try:
            self._mlistener = mouse.Listener(on_click=on_click)
            self._mlistener.start()
            self._track = bool(pages)      # 只有要检测换页时才算真
        except Exception as exc:
            print("[clip] 换页检测启动失败:", exc)

    def _stop_click_listener(self):
        ln, self._mlistener = self._mlistener, None
        self._track = False
        if ln is not None:
            try:
                ln.stop()
            except Exception:
                pass

    # ---------------- 键盘监听（画快捷键用） ----------------
    def _key_down(self, name: str):
        """按下一个键：修饰键只记状态，普通键拼成组合键存进提示队列。

        做成独立方法（不放闭包里）是为了能被测试直接调用——全局键盘钩子在
        自动化测试里没法可靠注入。
        """
        if keycap.is_modifier(name):
            self._mods.add(name)
            return
        txt = keycap.combo(self._mods, name)
        if not txt:
            return
        # 智能：打字（单字母/数字/标点/空格）不进键帽队列，避免录屏时
        # 每敲一个字就弹一排键帽；组合键与功能键才显示。
        if not keycap.is_shortcut(txt):
            return
        self._keys.append((time.time(), txt))
        if len(self._keys) > 80:                  # 只留最近一小段，内存恒定
            del self._keys[:-40]

    def _key_up(self, name: str):
        if keycap.is_modifier(name):
            self._mods.discard(name)

    def _start_key_listener(self, on: bool):
        self._klistener = None
        if not on:
            return
        try:
            from pynput import keyboard
        except Exception as exc:
            print("[clip] 快捷键提示不可用（缺 pynput）:", exc)
            return

        # 抓拍快捷键（如 F7）：命中直接置抓拍标志，不进键帽提示
        # 支持 F 键这类特殊键，也支持单个字母/数字（如 S、D）
        snap_obj = None
        if self._snap_key:
            snap_obj = getattr(keyboard.Key, self._snap_key, None)
            if snap_obj is None and len(self._snap_key) == 1:
                try:
                    snap_obj = keyboard.KeyCode.from_char(self._snap_key)
                except Exception:
                    snap_obj = None
            if snap_obj is None:
                print("[clip] 抓拍快捷键无法识别:", self._snap_key)

        def on_press(key):
            try:
                if snap_obj is not None and key == snap_obj:
                    self._snap_flag = True
                    return
                self._key_down(keycap.label(key))
            except Exception:
                pass

        def on_release(key):
            try:
                self._key_up(keycap.label(key))
            except Exception:
                pass

        try:
            self._klistener = keyboard.Listener(on_press=on_press,
                                                on_release=on_release)
            self._klistener.start()
        except Exception as exc:
            print("[clip] 快捷键监听启动失败:", exc)
            self._klistener = None

    def _stop_key_listener(self):
        ln, self._klistener = self._klistener, None
        self._mods = set()
        if ln is not None:
            try:
                ln.stop()
            except Exception:
                pass

    def stop(self):
        if self.running:
            self._stop_flag.set()
            self._pause_ev.clear()      # 暂停中点结束也要能立刻收尾

    def request_snapshot(self):
        """录屏中请求抓拍一帧（线程安全：只置标志，录制线程下一帧消费）。"""
        self._snap_flag = True

    # ---------------- 录制线程 ----------------
    def _safe_run(self, *args):
        """录制线程总兜底：收尾段（合音轨/收段/发信号）抛任何异常都不能把
        线程闷死——否则 running 永远为 True，界面「点结束没反应」。"""
        try:
            self._run(*args)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            self._stop_click_listener()
            self._stop_key_listener()
            if self.running:
                self.running = False
                try:
                    self.failed.emit("录屏失败：%s" % exc)
                except Exception:
                    pass

    def _request_mask_refresh(self):
        """请遮罩补抓底片（必须在 Qt 主线程做，录制线程只能投递请求）。

        注意：不能用 QTimer.singleShot —— 从非主线程调 Qt 定时器是未定义行为。
        走 queued signal，由主线程的槽去执行。
        """
        try:
            self._mask_refresh_req.emit()
        except Exception:
            pass

    def _on_mask_refresh_req(self):
        mk = getattr(self, "_mask", None)
        if mk is None or not self.running:
            return
        try:
            mk.calibrate(getattr(self, "_calib_mon", None))
        except Exception:
            pass

    def _on_mask_calib_req(self):
        """主线程：给"正在录的那块屏"做一次像素标定（录制线程阻塞等它）。"""
        holder = getattr(self, "_calib_holder", None)
        mk = getattr(self, "_mask", None)
        ok = False
        try:
            if mk is not None:
                ok = bool(mk.calibrate(getattr(self, "_calib_mon", None)))
        except Exception as exc:
            print("[clip] 遮罩标定失败:", exc)
        if holder is not None:
            holder.append(ok)

    @staticmethod
    def _usable_mask(mk) -> bool:
        """遮罩现在能不能可靠擦掉工具条（判得保守：宁可露出来，不可贴错）。"""
        if mk is None:
            return False
        try:
            return bool(getattr(mk, "covers", lambda: False)())
        except Exception:
            return False

    def _run(self, guide, max_seconds, fps, fmt, want_audio=True, device=None,
             draw_cursor=True):
        # 时长不再设安全上限：手动停止即止；显式给了 max_seconds 就按它来。
        # 超长录制靠按体积分段兜底（每段约 _seg_mb MB）。
        limit = max_seconds if max_seconds else None
        want_mp4 = fmt in ("mp4", "both")
        want_gif = fmt in ("gif", "both")
        # 只要 GIF 也要先落一个 mp4：GIF 由它二次生成（不占内存、调色板更稳），
        # 生成完再把中间 mp4 删掉——用户看到的还是"只有 GIF"。
        need_video = bool(want_mp4 or want_gif)
        seg_bytes = max(0.0, float(self._seg_mb)) * 1024 * 1024
        # 分辨率 / 画质 / GIF 宽度取设置（画质档位决定 CRF 与默认宽度）
        try:
            cfg = storage.load_config()
        except Exception:
            cfg = {}
        q = media.quality_of(cfg)
        max_w = int(q.get("width") or 0)
        crf = int(q.get("crf") or 0)
        cap = int(q.get("fps") or 0)
        if cap:
            fps = max(5, min(int(fps), cap))     # 档位会压低帧率（省空间）
        gif_w = int(cfg.get("gif_width", GIF_WIDTH) or GIF_WIDTH)
        try:
            cur_size = max(12, min(64, int(cfg.get("clip_cursor_size", CURSOR_SIZE))))
        except Exception:
            cur_size = CURSOR_SIZE
        # 光标高亮色斑（默认开）：半透明柔光斑，讲解时一眼看到鼠标在哪
        try:
            spot_color = (cfg.get("clip_spot_color") or "#ffd24a") \
                if bool(cfg.get("clip_spot", True)) else ""
            spot_size = cursor_mod.clamp_spot_size(
                cfg.get("clip_spot_size", 150))
            spot_alpha = max(0, min(170, int(cfg.get("clip_spot_alpha", 70))))
        except Exception:
            spot_color, spot_size, spot_alpha = "#ffd24a", 150, 70
        # ---- v2.13 镜头增强：默认全关，旧行为一字不改 ----
        zoom_on = bool(self._zoom_override) if self._zoom_override is not None \
            else bool(cfg.get("clip_zoom", False))
        smooth_on = bool(self._smooth_override) \
            if self._smooth_override is not None \
            else bool(cfg.get("clip_cursor_smooth", False))
        try:
            zoom_depth = camera_mod.clamp_depth(
                cfg.get("clip_zoom_depth", camera_mod.DEFAULT_DEPTH))
        except Exception:
            zoom_depth = camera_mod.DEFAULT_DEPTH
        cam = None                       # 首帧才知道帧尺寸，延迟建立
        smoother = camera_mod.CursorSmoother() if smooth_on else None
        consumed_marks = 0              # 已经喂给镜头的点击数（增量，不重复）
        fx_on = bool(self._fx_on)       # 点击特效（只影响画面，不碰音轨）
        # v2.13 细节保持：默认关，CRF / 分辨率 / 帧率一个都不动
        detail_on = bool(self._detail_override) \
            if self._detail_override is not None \
            else bool(cfg.get("clip_detail", False))

        clips = self._out_dir or guide.clips_dir
        os.makedirs(clips, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        base = "clip_%s" % stamp
        n = 1
        while os.path.exists(os.path.join(clips, base + ".mp4")):
            n += 1
            base = "clip_%s_%d" % (stamp, n)   # 同一秒内录两段也不撞名
        video_name = base + ".mp4"
        gif_name = base + ".gif"
        poster_name = base + "_poster.png"
        voice_name = base + "_voice.wav"
        video_path = os.path.join(clips, video_name)
        gif_path = os.path.join(clips, gif_name)
        poster_path = os.path.join(clips, poster_name)
        voice_path = os.path.join(clips, voice_name)
        mux_path = os.path.join(clips, base + "_mux.mp4")
        has_audio = False
        audio_sec = 0.0

        # 先开麦克风，再起画面：音频略长一点没关系，合成时用 -shortest 对齐视频
        tap = None
        if want_mp4 and want_audio and media.ffmpeg_exe():
            tap = _AudioTap(device)
            if not tap.start(voice_path):     # 边录边写盘（内存恒定）
                self.audio_error = tap.error
                tap = None
        # v2.13 系统声音：没有 WASAPI 回环后端时明确降级，绝不中断录屏。
        # 采集线程与麦克风并行，收尾再叠成一条音轨。
        sys_tap = None
        sys_wav = ""
        sys_started = None
        sys_on = bool(self._sys_override) if self._sys_override is not None \
            else bool(cfg.get("clip_system_audio", False))
        if want_mp4 and sys_on and media.ffmpeg_exe():
            sys_wav = os.path.join(clips, base + "_sys.wav")
            sys_tap = loopback.LoopbackTap()
            if not sys_tap.start(sys_wav):
                self.audio_error = self.audio_error or \
                    "系统声音不可用（%s），本次仅录麦克风" % sys_tap.error
                sys_tap = None
            else:
                sys_started = sys_tap.started_at

        writer = None
        poster = None
        i = 0
        started = time.time()
        self.started_at = started
        audio_started = started
        # ---- 按体积分段状态：segs=[(文件名, 帧数, 该段开始的墙钟时间)] ----
        segs = []                 # 已完成的段（不含当前正在写的）
        seg_frames = 0            # 当前段已 push 的帧数
        seg_t0 = started          # 当前段开始的墙钟时间（音轨对齐用）
        pause_since = None
        heal_at = 0.0             # 上次补抓遮罩底片的时间（限频用）
        pushed = 0                # 总共已写帧数（含补帧，用于对齐真实时间）
        last_frame = None         # 上一帧（落后时补写它，画面不许快进）
        gif_from_video = bool(want_gif and need_video and media.ffmpeg_exe())
        try:
            with mss.mss() as sctx:
                mon = _pick_monitor(sctx.monitors, self._monitor)
                # v2.13 窗口/区域录制：mon 既是抓屏矩形，也是「帧局部坐标」的
                # 原点/尺寸来源。给了 region 就整体替换，后面的光标换算、
                # 换页检测、点击环都不用再改（全都跟着 mon 走）。
                reg = getattr(self, "_region", None)
                region_mode = False
                try:
                    region_mode = bool(reg and len(reg) >= 4
                                       and int(reg[2]) >= winregion.MIN_W
                                       and int(reg[3]) >= winregion.MIN_H)
                except Exception:
                    region_mode = False
                if region_mode:
                    mon_l, mon_t = int(reg[0]), int(reg[1])
                    rect_w, rect_h = _even(int(reg[2])), _even(int(reg[3]))
                    mon = {"left": mon_l, "top": mon_t,
                           "width": rect_w, "height": rect_h}
                else:
                    mon_l = int(mon.get("left") or 0)
                    mon_t = int(mon.get("top") or 0)
                    rect_w = int(mon.get("width") or 0)
                    rect_h = int(mon.get("height") or 0)
                # 遮罩按"正在录的这块屏"重新标定一次：帧是这块屏的本地像素，
                # 标定也在同一空间里量，两者天然对齐（不再做任何坐标换算）。
                # 区域录制时帧只是一块裁剪矩形，遮罩底片的 Qt 几何换算不再
                # 对齐（贴错位置反而会多出黑块）——直接停用，工具条通常也在
                # 区域之外。这条只在 region 模式下生效，旧链路一字不改。
                mk0 = None if region_mode else getattr(self, "_mask", None)
                if mk0 is not None:
                    try:
                        mk0.set_frame_monitor(mon)
                    except Exception:
                        pass
                    if not self._usable_mask(mk0) and \
                            threading.current_thread() is not threading.main_thread():
                        self._calib_mon = mon
                        self._calib_holder = []
                        try:
                            self._mask_calib_req.emit()   # BlockingQueuedConnection
                        except Exception:
                            pass
                        self._calib_holder = None
                # 标定耗时不算进时间轴：hide→抓底片→show 可能要一秒多，
                # 算进 elapsed 会让收尾补帧把视频拉长、时长虚高。
                # 音频仍从 audio_started 起算（标定期间的声音照录，
                # mux 按「段开始墙钟 - audio_started」延迟对齐，不受影响）。
                started = time.time()
                self.started_at = started     # 标定完成后才是真正的第 0 帧时刻
                seg_t0 = started
                want_cursor = bool(draw_cursor and cursor_mod.available())
                if need_video:
                    # 独立写盘线程：抓屏永远不等编码（队列满就丢帧）
                    writer = _FrameWriter(video_path, fps, crf=crf,
                                          detail=detail_on)
                    writer.start()
                while not self._stop_flag.is_set():
                    # ---- 暂停：不抓屏、不计数，恢复后把暂停时长从时间轴上扣掉 ----
                    if self._pause_ev.is_set():
                        if pause_since is None:
                            pause_since = time.time()
                        time.sleep(0.05)
                        continue
                    if pause_since is not None:
                        started += time.time() - pause_since
                        # 暂停时长同样从「步骤 ↔ 录像时间」的基准里扣掉，
                        # 否则暂停后截的步骤会对不上录像里的真实时刻。
                        self.started_at = started
                        pause_since = None
                    elapsed = time.time() - started
                    if limit and elapsed >= limit:
                        break
                    from . import screen_grab
                    img = screen_grab.grab_monitor(mon, sctx=sctx)
                    # 浮动工具条：先用底片涂掉，再进编码（否则录进去一块黑条/工具条）
                    mk = None if region_mode else getattr(self, "_mask", None)
                    if mk is not None:
                        try:
                            img = mk.apply(img)
                        except Exception:
                            pass
                        # 自愈：没标定上 / 接缝连续对不上（桌面滚动了、条子挪了位置），
                        # 就重新标定一次。标定要隐藏窗口，很重，限频 3 秒一次，
                        # 而且要轮到主线程空闲时做（Qt 窗口操作不能跨线程）。
                        # v2.14：接缝校验收紧后，桌面一变 apply 会拒绝贴旧底片
                        # （这帧会露出工具条），所以这里也要更快重新标定：
                        # 每 6 帧检查一次，连续 4 帧接缝失败（约 0.2~0.4 秒）就补抓。
                        if i % 6 == 0 and time.time() - heal_at > 3.0:
                            try:
                                bad = (not self._usable_mask(mk)) or \
                                    int(getattr(mk, "seam_fails", 0)) > 3
                            except Exception:
                                bad = False
                            if bad:
                                heal_at = time.time()
                                self._calib_mon = mon
                                self._request_mask_refresh()
                    # ---- 抓拍请求：通知 UI 层弹主功能高级截图（覆盖层自己
                    #      抓冻结帧，录制不停；这里只记事件时刻） ----
                    if self._snap_flag:
                        self._snap_flag = False
                        try:
                            self._events.append((time.time(), "snap"))
                        except Exception:
                            pass
                        try:
                            self.snap_ui_requested.emit()
                        except Exception:
                            pass
                    # ---- 点击驱动的换页检测：点击 0.5s 后画面变了才发 ----
                    if self._track:
                        try:
                            self._check_page(img, mon, started)
                        except Exception:
                            pass
                    if max_w and img.width > max_w:
                        img, k = _shrink(img, max_w)
                    else:
                        k = 1.0
                    # v2.13 细节保持：只在帧真的被压过分辨率时做一次极轻度
                    # unsharp（一次 LANCZOS 之后小字边缘会略软）。默认关；
                    # 开启时也只在缩放帧上做，绝不二次锐化 zoom 放大后的画面。
                    # threshold=8 让噪点/渐变不被放大，只锐化细线与小字边缘；
                    # 产物主体是 H.264 视频（实测体积还略降），poster 是单张
                    # PNG 封面，锐化最多让它多几十 KB，不影响整体空间占用。
                    if detail_on and k < 1.0:
                        try:
                            img = img.filter(ImageFilter.UnsharpMask(
                                radius=0.6, percent=45, threshold=8))
                        except Exception:
                            pass
                    now_ts = time.time()
                    # ---- 光标采样提前：镜头推近与轨迹平滑共用同一坐标 ----
                    rel = None
                    frame_cur = None
                    if want_cursor:
                        try:
                            pos = cursor_mod.position()
                            if pos is not None:
                                rx, ry = pos[0] - mon_l, pos[1] - mon_t
                                if 0 <= rx < rect_w and 0 <= ry < rect_h:
                                    rel = (rx, ry)
                        except Exception:
                            rel = None
                    if rel is not None:
                        frame_cur = (rel[0] * k, rel[1] * k)
                        if smoother is not None:
                            frame_cur = smoother.update(
                                frame_cur[0], frame_cur[1], now_ts)
                    # ---- 点击自动放大：先喂新点击，再 crop + LANCZOS 推近 ----
                    view = None
                    if zoom_on:
                        if cam is None:
                            cam = camera_mod.ClickCamera(
                                (img.width, img.height), enabled=True,
                                depth=zoom_depth)
                        try:
                            while consumed_marks < len(self._marks):
                                _t, _x, _y, _b = self._marks[consumed_marks]
                                consumed_marks += 1
                                cam.add_click(_t - started,
                                              (_x - mon_l) * k,
                                              (_y - mon_t) * k, _b)
                        except Exception:
                            pass
                        img, view = cam.process(img, now_ts - started,
                                                frame_cur)
                    # ---- 鼠标光标 / 点击高亮 / 按下特效 ----
                    if want_cursor or fx_on:
                        try:
                            rel_c = None
                            if frame_cur is not None:
                                if view is not None:
                                    if view.visible(frame_cur[0], frame_cur[1]):
                                        rel_c = view.rel(frame_cur[0],
                                                         frame_cur[1], k)
                                else:
                                    rel_c = (frame_cur[0] / k,
                                             frame_cur[1] / k)
                            marks = None
                            if self._marks and (rel is not None or fx_on or
                                                (view is not None and view.active)):
                                marks = []
                                for t, x, y, btn in self._marks[-8:]:
                                    if view is not None:
                                        mx, my = view.rel((x - mon_l) * k,
                                                          (y - mon_t) * k, k)
                                    else:
                                        mx, my = x - mon_l, y - mon_t
                                    marks.append((t, mx, my, btn))
                            img = cursor_mod.compose(
                                img, rel_c, size=cur_size, scale=k,
                                clicks=marks, now=now_ts,
                                ring_sec=CLICK_RING,
                                spot_color=spot_color,
                                spot_size=spot_size,
                                spot_alpha=spot_alpha,
                                presses=marks if fx_on else None,
                                fx_sec=CLICK_FX_SEC)
                        except Exception:
                            pass
                    # ---- 快捷键键帽：贴到画面角落，2.4 秒后淡出 ----
                    if self._keys_on and self._keys:
                        try:
                            img = keycap.compose(
                                img, self._keys, now=time.time(),
                                size=self._keys_size, scale=k,
                                corner=self._keys_corner)
                            if len(self._keys) > 40:      # 顺手丢掉过期的
                                cut = time.time() - keycap.HOLD
                                self._keys = [m for m in self._keys if m[0] >= cut]
                        except Exception:
                            pass
                    if writer is not None:
                        # 最后一道保险：yuv420p 要求偶数宽高，奇数直接让 x264
                        # 拒绝编码（当次录制整个作废）。不缩放的档位也会踩到。
                        if img.width % 2 or img.height % 2:
                            img = img.crop((0, 0, _even(img.width),
                                            _even(img.height)))
                        # Pillow 的 convert("RGB") 即使原本就是 RGB 也会整帧复制。
                        # np.asarray 已经会把像素拷成独立数组，这一次复制没有必要。
                        arr = np.asarray(
                            img if img.mode == "RGB" else img.convert("RGB"))
                        writer.push(arr)
                        pushed += 1
                        seg_frames += 1
                        last_frame = arr
                        # ---- 按真实时间补帧 ----
                        # 4K 屏抓一帧要 100ms 以上，跟不上 fps 时如果只是少写帧，
                        # 视频会按 fps 匀速播放 → 成品看着像"快进"、和讲解音轨对不上。
                        # 这里按"已经过去多少秒就该有多少帧"补齐重复帧，宁可卡住
                        # 画面也不许时间轴跑快。每帧最多补 6 帧，避免整段卡死。
                        want = int(round(elapsed * fps))
                        dup = min(6, want - pushed)
                        for _ in range(max(0, dup)):
                            writer.push(last_frame)
                            pushed += 1
                            seg_frames += 1
                    if poster is None:
                        poster = img.copy()
                    i += 1
                    self.tick.emit(round(elapsed, 1))
                    # ---- 按体积分段：当前段写够 seg_bytes 就收段开新段 ----
                    # （_seg_mb=0 时不分段；轮转时有 1~2 秒的收段空隙，属预期）
                    if seg_bytes and writer is not None and \
                            i % SIZE_CHECK_EVERY == 0:
                        try:
                            sz = os.path.getsize(video_path)
                        except OSError:
                            sz = 0
                        if sz >= seg_bytes:
                            self._finish_writer(writer)
                            done = "%s_p%02d.mp4" % (base, len(segs) + 1)
                            seg_poster = os.path.join(
                                clips, done[:-4] + "_poster.png")
                            if poster is not None:
                                try:
                                    poster.save(seg_poster, "PNG",
                                                compress_level=6)
                                except Exception:
                                    seg_poster = ""
                            try:
                                os.replace(video_path, os.path.join(clips, done))
                            except OSError:
                                done = video_name      # 改名失败就不改，照样收段
                            segs.append((done, seg_frames, seg_t0, seg_poster))
                            video_name = "%s_p%02d.mp4" % (base, len(segs) + 1)
                            video_path = os.path.join(clips, video_name)
                            writer = _FrameWriter(video_path, fps, crf=crf,
                                          detail=detail_on)
                            writer.start()
                            seg_frames = 0
                            seg_t0 = time.time()
                            poster = None      # 新段重新取首帧当封面
                    # 按目标帧率节流
                    wait = started + i / fps - time.time()
                    if wait > 0:
                        time.sleep(min(wait, 0.2))
        except Exception as exc:
            self._finish_writer(writer)
            self._stop_click_listener()
            self._stop_key_listener()
            if tap is not None:
                tap.stop()
            if sys_tap is not None:
                sys_tap.stop()
            self.running = False
            self.failed.emit("录屏失败：%s" % exc)
            return

        self._finish_writer(writer)
        self._stop_click_listener()
        self._stop_key_listener()
        dropped = getattr(writer, "dropped", 0)
        if getattr(writer, "error", ""):
            self.audio_error = writer.error           # 编码错误：交给下面统一判定

        # ---- 收最后一帧所在段：改名为 _pNN、存该段封面 ----
        last_writer_err = getattr(writer, "error", "")
        if segs and seg_frames < 1:
            # 刚收完段、一拍就停：最后这个新段一帧都没有。删掉空壳文件回退到
            # 上一段——否则会多出一个 0 帧的空段，甚至把整场录制判成"没抓到"
            try:
                if os.path.isfile(video_path):
                    os.remove(video_path)
            except OSError:
                pass
            video_name = segs[-1][0]
            video_path = os.path.join(clips, video_name)
            seg_frames = int(segs[-1][1] or 0)
            poster = None
        if segs:
            done = "%s_p%02d.mp4" % (base, len(segs) + 1)
            seg_poster = os.path.join(clips, done[:-4] + "_poster.png")
            if poster is not None:
                try:
                    poster.save(seg_poster, "PNG", compress_level=6)
                except Exception:
                    seg_poster = ""
            try:
                os.replace(video_path, os.path.join(clips, done))
            except OSError:
                done = video_name
            segs.append((done, seg_frames, seg_t0, seg_poster))
            video_name = done
            video_path = os.path.join(clips, done)
            poster = None        # 封面已按段落盘
        else:
            segs.append((video_name, seg_frames, seg_t0, poster_path))

        # 时长按真正写进视频的帧数算（暂停期间不计）
        seg_durs = [round(fr / float(fps), 1) for _n, fr, _t, _p in segs]
        duration = round(sum(seg_durs), 1)
        poster_name_final = segs[0][3] or poster_path

        # ---- v2.13 点击音效：收尾生成「麦克风 + 点击声」的混入轨 ----
        # 原 voice wav 一个字节都不改：编辑器还要拿它按现场步骤切每页讲解。
        # 没有麦克风时基础轨就是静音，只有点击声也能成一条有声视频。
        sfx_path = ""
        mux_audio_src = voice_path
        sfx_events = [(round(t - audio_started, 4), b)
                      for t, b in (getattr(self, "_click_events", None) or [])]
        if self._sfx_on and sfx_events and want_mp4 and media.ffmpeg_exe():
            sfx_path = os.path.join(clips, base + "_sfx.wav")
            sfx_sec = clicksfx.mix_clicks(voice_path, sfx_events, sfx_path)
            if sfx_sec > 0:
                mux_audio_src = sfx_path
                if tap is None:
                    audio_sec = sfx_sec
            else:
                sfx_path = ""          # 生成失败就当没开，绝不拖累原录音
        has_sfx = bool(sfx_path)

        # ---- v2.13 系统声音：按启动偏移把回环轨叠进最终音轨 ----
        # 采集线程比麦克风晚启动几十毫秒，offsets 负责把两条轨对齐。
        mix_path = ""
        sys_peak = 0
        if sys_tap is not None:
            sys_sec = sys_tap.stop()
            sys_peak = int(getattr(sys_tap, "peak", 0))
            if sys_sec >= 0.20 and os.path.isfile(sys_wav):
                mix_path = os.path.join(clips, base + "_mix.wav")
                off = max(0.0, (sys_started or audio_started) - audio_started)
                mixed = loopback.mix_tracks([sys_wav, mux_audio_src],
                                            mix_path, offsets=[off, 0.0])
                if mixed > 0:
                    mux_audio_src = mix_path
                    audio_sec = max(audio_sec, mixed)
                else:
                    mix_path = ""
            else:
                self.audio_error = self.audio_error or \
                    "没采到系统声音（可能全程静音），本次保留麦克风音轨"

        # ---- 收尾麦克风：逐段合成音轨（每段的延迟 = 段开始墙钟 - 录音开始） ----
        if tap is not None or has_sfx or sys_tap is not None:
            if tap is not None:
                audio_sec = max(audio_sec, tap.stop())
            # 全程静音（峰值低于噪声门）→ 不合成音轨、不留 wav：
            # 用户没开麦/麦是静音的，成品就不该带一条空音轨。
            # v2.13：麦克风静音但开了点击音效 / 采到系统声音时仍要出声轨。
            mic_peak = int(getattr(tap, "peak", 0)) if tap is not None else 0
            silent = (mic_peak < _SILENCE_PEAK
                      and sys_peak < _SILENCE_PEAK and not has_sfx)
            if silent:
                self.audio_error = self.audio_error or \
                    "没录到声音（麦克风可能静音或没选对设备），已保存无声录屏"
            if audio_sec >= 0.25 and not silent:
                all_ok = True
                for _n, _fr, t0, _p in segs:
                    vp = os.path.join(clips, _n)
                    if not os.path.isfile(vp):
                        continue
                    delay = max(0.0, t0 - audio_started)
                    ok = media.mux_audio(vp, mux_audio_src, mux_path,
                                         delay=delay)
                    if ok:
                        try:
                            os.replace(mux_path, vp)
                        except Exception:
                            ok = False
                    all_ok = all_ok and ok
                has_audio = all_ok and os.path.isfile(video_path)
                if not has_audio:
                    self.audio_error = self.audio_error or \
                        "合成音轨失败，已保留无声视频与独立 wav"
            elif not silent:
                self.audio_error = self.audio_error or "没采集到声音"
            # 录制中有现场步骤（抓拍/换页）→ wav 留给编辑器按步骤切成
            # 每页的讲解录音（切完由编辑器删），不能在这里删掉。
            keep_wav = not silent and bool(getattr(self, "_events", None)) \
                and os.path.isfile(voice_path)
            if has_audio and os.path.isfile(voice_path) and not keep_wav:
                try:
                    os.remove(voice_path)      # 已合成进 MP4，不留重复文件
                    voice_name = ""
                except Exception:
                    pass
            elif not has_audio and (audio_sec < 0.25 or silent) \
                    and os.path.isfile(voice_path):
                try:
                    os.remove(voice_path)
                    voice_name = ""
                except Exception:
                    pass
        for p in (mux_path, sfx_path, mix_path, sys_wav):
            if p and os.path.isfile(p):
                try:
                    os.remove(p)
                except Exception:
                    pass

        # 判定"有没有抓到画面"要看**全部段**的帧数之和——只盯最后一段的话，
        # 分段录制正好在收段后停手（最后一段 0~1 帧）会把已录好的段全删掉
        total_frames = sum(int(_fr or 0) for _n, _fr, _t, _p in segs)
        if i < 2 or total_frames < 2 or not os.path.isfile(video_path):
            # 没抓到有效画面：清掉这一场录制的所有产物
            self.running = False
            err = last_writer_err
            self.failed.emit("录制时间太短，没有抓到画面。" if not err
                             else "录屏失败：%s" % err)
            for _n, _fr, _t, _p in segs:
                for p in (os.path.join(clips, _n),
                          _p if isinstance(_p, str) and _p else "",
                          gif_path, voice_path):
                    if p and os.path.isfile(p):
                        try:
                            os.remove(p)
                        except Exception:
                            pass
            return

        # 单段录制的封面（分段录制的每段封面已在收段时落盘）
        if poster is not None:
            try:
                poster.save(poster_path, "PNG", compress_level=6)
            except Exception:
                pass

        if want_gif:
            # GIF 一律由 ffmpeg 从 mp4 二次生成（不占录制内存、调色板质量更好）。
            # 分了段的超长录制就不出 GIF 了（每段几十分钟的动图没有意义）。
            if len(segs) == 1:
                gif_ok = bool(gif_from_video and os.path.isfile(video_path)
                              and media.make_gif(video_path, gif_path,
                                                 width=gif_w, fps=GIF_FPS))
                if not gif_ok:
                    gif_name = ""
            else:
                gif_name = ""

        # 只要 GIF 的录制：中间 mp4 用完即删，不给用户留多余文件
        if want_gif and not want_mp4 and len(segs) == 1 and \
                os.path.isfile(video_path):
            try:
                os.remove(video_path)
            except Exception:
                pass

        seg_names = [n for n, _f, _t, _p in segs]

        # ---- v2.14 事件轨迹侧车：把点击/换页时刻落到每个视频旁边 ----
        # 自动剪辑（autocut）靠它判断"哪次点击是白点的、哪段是空转"；不落盘
        # 的话这些数据录制一结束就没了，只能像 OpenScreen 那样从像素里反推。
        # 分段录制时每段各写一份，时间以**该段自己的起点**为 0。
        # 整个过程包在 try 里：写日志失败绝不能影响已经录好的视频。
        try:
            for _si, (_n, _fr, _t0, _pv) in enumerate(segs):
                _vp = os.path.join(clips, _n)
                if not os.path.isfile(_vp):
                    continue
                _end = (segs[_si + 1][2] if _si + 1 < len(segs) else None)
                _ck = [[round(_t - _t0, 3), int(_x), int(_y), _b]
                       for _t, _x, _y, _b in self._marks
                       if _t >= _t0 and (_end is None or _t < _end)]
                _pg = [[round(_t - _t0, 3), str(_k)]
                       for _t, _k in self._events
                       if _t >= _t0 and (_end is None or _t < _end)]
                cliptrack.save(_vp, clicks=_ck, pages=_pg,
                               duration=round(int(_fr or 0) / float(fps), 3))
        except Exception:
            import traceback          # 只在失败路径导入：正常录制零开销
            traceback.print_exc()

        self.running = False
        self.finished.emit({
            "video": video_name if want_mp4 and os.path.isfile(video_path) else "",
            "gif": gif_name if gif_name and os.path.isfile(gif_path) else "",
            "poster": poster_name_final if os.path.isfile(
                os.path.join(clips, poster_name_final)) else "",
            "duration": duration,
            "segments": seg_names if want_mp4 else [],   # 分段产物（按顺序）
            "seg_durs": seg_durs if want_mp4 else [],
            "has_audio": has_audio,
            "audio_sec": audio_sec,
            "voice": voice_name if voice_name and os.path.isfile(voice_path) else "",
            # 现场步骤的讲解录音切片素材：wav 全文 + 各步骤的时刻
            #（相对录音开始的秒数；编辑器按事件逐段切给 live 步骤）
            "voice_wav": voice_path
            if (getattr(self, "_events", None) and os.path.isfile(voice_path))
            else "",
            "events": [(round(t - audio_started, 3), k)
                       for t, k in getattr(self, "_events", None) or []],
            "audio_started": audio_started,   # 编辑器自己记的事件按它换算偏移
            "dir": clips,          # 产物目录（独立录屏时是素材库）
            "frames": total_frames,   # 真正写进视频的帧数（各段之和）
            "dropped": dropped,    # 编码跟不上而丢掉的帧数
        })

    def _check_page(self, img, mon, _started):
        """处理已到期的点击（0.5s 静默窗口，批次内全部点击一起发）：

        - 页面指纹变了 → page_changed（现场生成新步骤，全部点击画编号）；
        - 页面没变   → page_clicked（编辑器把点击合并进当前页的现场步骤，
          和「录制教程」自动模式一致：同页点击逐个叠加编号标识）。
        """
        now = time.time()
        due = [c for c in self._clicks if now - c[0] >= PAGE_SETTLE]
        if not due:
            return
        ts_max = due[-1][0]
        for _t in list(self._clicks):
            if _t[0] <= ts_max:
                self._clicks.remove(_t)    # 更早的合并掉
        sig = diffimg.signature(img)
        if self._last_sig is None:
            self._last_sig = sig           # 第一帧是基准，不算换页
            return
        ml, mt = int(mon.get("left") or 0), int(mon.get("top") or 0)
        rels = [[int(cx - ml), int(cy - mt), btn]
                for _ts, cx, cy, btn in due[-8:]]
        try:
            self._events.append((time.time(), "click"))
        except Exception:
            pass
        if diffimg.same_page(self._last_sig, sig):
            self.page_clicked.emit(img.copy(), rels)   # 页面没变：同页点击
            return
        self._last_sig = sig
        self._events[-1] = (self._events[-1][0], "page")
        self.page_changed.emit(img.copy(), rels)

    @staticmethod
    def _finish_writer(writer):
        """等写盘线程把队列里剩下的帧写完再关闭（只在停止时调一次）。"""
        try:
            if writer is not None:
                writer.close()
        except Exception:
            pass

