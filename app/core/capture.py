# -*- coding: utf-8 -*-
"""录制引擎：全局鼠标/键盘监听 + 自动/半自动抓拍。

三种触发方式：
1. 全自动模式（auto）：鼠标左键每点击一次，自动截图一步
2. 半自动模式（semi）：仅在按下抓拍热键 F10 时截图一步（可精确控制节奏）
3. 任意模式下，按下含 Ctrl/Alt/Win 的快捷键，自动记一步并显示快捷键
4. 全自动模式下，F10 也可手动补抓一步（记录最近 3 秒内的点击位置）

画面去重：窗口内容没变化时，不再新增页面，只把这次点击登记到当前页面的
点击序列里（编号连续），鼠标标识画在同一张图上。

全局热键：F9 = 开始/停止录制，F10 = 抓拍一步
"""
import ctypes
import os
import threading
import time
from collections import deque

from PySide6.QtCore import QObject, Qt, QThread, Signal

import mss
from PIL import Image
from pynput import keyboard, mouse

from . import asr, diffimg, keycap, recorder, render, sound, speech, storage
from .annotate import DEFAULT_SIZE, DEFAULT_STYLE, annotate
from .recorder import ClipRecorder
from .voice import VoiceRecorder

AUTO = "auto"
SEMI = "semi"

_MOD_MAP = {
    keyboard.Key.ctrl: "Ctrl", keyboard.Key.ctrl_l: "Ctrl", keyboard.Key.ctrl_r: "Ctrl",
    keyboard.Key.alt: "Alt", keyboard.Key.alt_l: "Alt", keyboard.Key.alt_r: "Alt",
    keyboard.Key.alt_gr: "Alt",
    keyboard.Key.shift: "Shift", keyboard.Key.shift_l: "Shift", keyboard.Key.shift_r: "Shift",
    keyboard.Key.cmd: "Win", keyboard.Key.cmd_l: "Win", keyboard.Key.cmd_r: "Win",
}
_KEY_NAMES = {
    keyboard.Key.enter: "Enter", keyboard.Key.esc: "Esc", keyboard.Key.space: "Space",
    keyboard.Key.tab: "Tab", keyboard.Key.backspace: "Backspace",
    keyboard.Key.delete: "Delete", keyboard.Key.caps_lock: "CapsLock",
    keyboard.Key.page_up: "PageUp", keyboard.Key.page_down: "PageDown",
    keyboard.Key.home: "Home", keyboard.Key.end: "End",
    keyboard.Key.up: "↑", keyboard.Key.down: "↓", keyboard.Key.left: "←",
    keyboard.Key.right: "→",
}
_MOD_ORDER = ["Ctrl", "Alt", "Shift", "Win"]
_RECENT_WINDOW = 2.0   # 秒：抓拍时把最近一次「真快捷键」并进键帽徽标
_CLICK_WINDOW = 3.0    # 秒：半自动抓拍时，最近的点击位置用于画红圈
_COMBO_WINDOW = 0.45   # 秒：按下快捷键后等一等，紧跟着的点击合并成同一步

# 单按也值得记一步的功能键统一由 keycap.is_shortcut() 判定（打字过滤、
# Shift+字母排除、组合键归一化都在那里），避免两套说法不一致。


def _key_label(key):
    """按键→显示文本：和录屏键帽用同一套（keycap.label），不再各说各话。"""
    return keycap.label(key)


def active_window_title() -> str:
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buf, 512)
        return buf.value
    except Exception:
        return ""


def _configured_monitor() -> int:
    """截图用哪块屏：配置 cap_monitor；-1 = 跟随录屏的 clip_monitor。"""
    try:
        cfg = storage.load_config() or {}
        cap = int(cfg.get("cap_monitor", -1))
        if cap >= 0:
            return cap
        return max(0, int(cfg.get("clip_monitor", 0)))
    except Exception:
        return 0


def grab_fullscreen(max_width=None, monitor=None):
    """截取屏幕，返回 PIL 图像（供编辑器补拍/重截使用）。

    monitor=None 时按配置选屏（cap_monitor，-1 跟随录屏的「录哪块屏」）；
    显式传 mss 的显示器序号则优先。接投屏后截的就是选中的那一块。
    """
    import mss
    from PIL import Image
    from . import screen_grab
    if monitor is None:
        monitor = _configured_monitor()
    with mss.mss() as sctx:
        mon = recorder._pick_monitor(sctx.monitors, monitor)
        img = screen_grab.grab_monitor(mon, sctx=sctx)
    if max_width and img.width > max_width:
        img = img.resize((max_width, int(img.height * max_width / img.width)),
                         Image.LANCZOS)
    return img


def capture_monitor():
    """当前"截图 / 抓拍"会截哪块屏（mss 的 monitor dict）；取不到返回 None。

    遮盖标定必须针对同一块屏：帧是这块屏的本地像素，标定也在同一空间量。
    """
    try:
        with mss.mss() as sctx:
            return recorder._pick_monitor(sctx.monitors, _configured_monitor())
    except Exception:
        return None


def parse_hotkey(s):
    """把配置里的快捷键字符串（如 'f9'、's'、'delete'）解析成 pynput 键。"""
    s = (s or "").strip().lower()
    if not s:
        return None
    if hasattr(keyboard.Key, s):
        return getattr(keyboard.Key, s)
    if len(s) == 1:
        return keyboard.KeyCode.from_char(s)
    return None


class CaptureEngine(QObject):
    step_captured = Signal(dict)   # 新步骤已捕获
    state_changed = Signal(bool)   # True=录制中
    finished = Signal()            # 已停止
    clip_state = Signal(bool)      # True=正在录屏片段
    clip_tick = Signal(float)      # 录屏已录秒数
    clip_saved = Signal(dict)      # 录屏片段已附加到步骤
    voice_state = Signal(bool)     # True=正在录音
    voice_tick = Signal(float)     # 已录秒数
    voice_saved = Signal(dict)     # {full,total,segments}
    voice_text = Signal(int, str)  # (行号, 识别出的文字)
    voice_hint = Signal(str)       # 录音/识别的提示信息
    paused_changed = Signal(bool)  # True=鼠标停在浮动条上，录制暂停
    capture_failed = Signal(str)   # 一步截图失败（抓屏或写盘），界面据此提示
    # 内部用：请主线程隐藏工具条抓一张干净屏（截屏线程不能碰 Qt 窗口）
    _clean_grab_req = Signal()
    _calib_req = Signal()

    FLUSH_SECONDS = 3.0     # 定时把进度强制落盘的间隔
    CLIP_SECONDS = None   # 录屏时长不限，再按一次 F8 结束

    def __init__(self, parent=None):
        super().__init__(parent)
        self.running = False
        self.mode = AUTO
        self._guide = None
        self.insert_index = None   # None=追加到末尾；数字=插到该行之前（继续录制）
        self._last_row = None      # 最近一步所在行（录屏片段附加目标）
        self._busy = False
        self._pressed = {}            # label -> 按下次数（不用 id(key)：某些
                                      # pynput 后端 press/release 不是同一对象）
        self._recent = deque(maxlen=10)   # (ts, "Ctrl + S") 完整组合键文字
        self._pending = None          # (combo, ts, Timer)：等待「键盘+鼠标」
        self._flushed = ("", 0.0)    # 已独立提交的组合键（防重复挂到点击步）
        self._combo_lock = threading.Lock()
        self._last_click = None       # (ts, x, y)
        self._mlistener = None
        self._klistener = None
        # ---- 同页合并 ----
        self._page_sig = None      # 当前页面的画面指纹
        self._page_row = None      # 当前页面在 steps 里的行号
        self._merge = True
        self._diff_tol = diffimg.level_value("mid")
        # _capture 在读配置之前就要判断响铃，所以这里给个默认值（之后
        # refresh_settings() 会按设置覆盖），避免「还没 start 就抓拍」时报 AttributeError
        self._beep = True
        # 浮动工具条遮盖（由主窗口注入）：抓到画面后先把它涂掉，再做指纹/标注
        self.mask = None
        self._clean_mon = None
        self._clean_holder = None
        self._clean_grab_req.connect(
            self._on_clean_grab_req, Qt.BlockingQueuedConnection)
        self._calib_req.connect(self._on_calib_req, Qt.BlockingQueuedConnection)
        self._calib_mon = None
        self._calib_holder = None
        self._calib_at = 0.0        # 上次标定尝试的时间（限频）
        self.marker_opts = {"color": "#e74c3c", "style": DEFAULT_STYLE,
                            "size": DEFAULT_SIZE, "custom": ""}
        self.clip = ClipRecorder(self)
        self.clip.tick.connect(self.clip_tick.emit)
        self.clip.finished.connect(self._on_clip_done)
        self.clip.failed.connect(self._on_clip_failed)
        # ---- 同时录屏（新建教程勾选「同时录屏」）----
        self._session_clip = False   # 这次录屏是不是「同时录屏」（全程录像）
        self._clip_t0 = 0.0          # 同时录屏开始的墙钟（录制器给不出时兜底）
        self._clip_guide = None      # 这段录屏属于哪份教程（防「新开项目」串号）
        # ---- 讲解录音 ----
        self.voice = VoiceRecorder(self)
        self.voice.tick.connect(self.voice_tick.emit)
        self.voice.finished.connect(self._on_voice_done)
        self.voice.failed.connect(self._on_voice_failed)
        self._voice = bool(storage.load_config().get("record_voice", True))
        self._auto_text = bool(storage.load_config().get("auto_transcribe", True))
        self._tw = None
        self._tw_thread = None
        # ---- 暂停（鼠标停在浮动工具条上时不抓拍） ----
        self._paused = False
        self._manual_pause = False    # 用户点「暂停」按钮：与悬停暂停叠加
        self.hover_check = None   # 由主窗口提供：() -> bool，指针是否在浮动条上
        # ---- 定时落盘（后台线程）：页面每步即时写盘、录音流式写盘，
        #      这里再兜底定期把 guide.json 刷一遍，异常断电也不丢已录步骤 ----
        self._flush_stop = threading.Event()
        self._flush_thread = None

    # ---------------- 设置 ----------------
    def refresh_settings(self):
        """从配置读取提示音 / 标记样式 / 去重阈值（录制中改设置即时生效）。"""
        cfg = storage.load_config()
        self.marker_opts = render.marker_options(cfg)
        self._beep = bool(cfg.get("beep", True))
        self._merge = bool(cfg.get("merge_same_page", True))
        self._diff_tol = diffimg.level_value(cfg.get("merge_level", "mid"))
        self._voice = bool(cfg.get("record_voice", True))
        self._auto_text = bool(cfg.get("auto_transcribe", True))

    # ---------------- 生命周期 ----------------
    def start(self, guide: storage.Guide, mode: str = AUTO, insert_index=None):
        if self.running:
            return
        self._guide = guide
        self.mode = mode
        self.insert_index = insert_index
        self._last_row = None
        self._session_clip = False
        self._clip_t0 = 0.0
        self._clip_guide = None
        self._pressed.clear()
        self._recent.clear()
        self._cancel_pending()
        self._flushed = ("", 0.0)
        self._last_click = None
        self._paused = False
        self._manual_pause = False
        # 快捷键与标记样式来自设置（可自定义）
        cfg = storage.load_config()
        hk = cfg.get("hotkeys", {})
        self._hk_start = parse_hotkey(hk.get("start_stop", "f9")) or keyboard.Key.f9
        self._hk_capture = parse_hotkey(hk.get("capture", "f10")) or keyboard.Key.f10
        self._hk_clip = parse_hotkey(hk.get("clip", "f8")) or keyboard.Key.f8
        self.refresh_settings()
        # 同页合并：新会话从空白状态开始。点击编号是「本页第几次点击」，
        # 每页各自从 1 开始，所以这里不需要接着全教程的总数往下排。
        self._page_sig = None
        self._page_row = None
        sound.warmup()
        self.running = True
        self._start_flush()
        self._mlistener = mouse.Listener(on_click=self._on_click)
        self._klistener = keyboard.Listener(on_press=self._on_press,
                                            on_release=self._on_release)
        self._mlistener.start()
        self._klistener.start()
        self.state_changed.emit(True)
        # 讲解录音与截图同时开始（设置里可关）
        self._start_voice(guide)

    def _start_voice(self, guide):
        if not self._voice:
            self.voice_state.emit(False)
            return
        dev = storage.load_config().get("voice_device")
        if self.voice.start(guide, dev):
            self.voice_state.emit(True)
        else:
            self.voice_state.emit(False)

    def stop(self):
        if not self.running:
            return
        # 收尾：按下快捷键后 0.45s 内就按了 F9，挂起还没等到点击。
        # 先按「纯快捷键步骤」补上（此时仍在录制中，能正常截图），再停；
        # 否则这一步会凭空消失。
        self._drain_pending()
        self.running = False
        self._cancel_pending()       # 双保险：定时器可能刚好已经开跑
        self._paused = False
        self._manual_pause = False
        self._stop_flush()
        if self.clip.running:
            self.clip.stop()
        if self.voice.running:
            self.voice.stop()      # 收尾：写整段 + 按页切段
        for ln in (self._mlistener, self._klistener):
            try:
                if ln:
                    ln.stop()
            except Exception:
                pass
        self._mlistener = self._klistener = None
        self.state_changed.emit(False)
        self.finished.emit()

    @property
    def guide(self):
        return self._guide

    # ---------------- 定时落盘 ----------------
    def _start_flush(self):
        self._flush_stop.clear()
        self._flush_thread = threading.Thread(
            target=self._flush_loop, name="stepguide-flush", daemon=True)
        self._flush_thread.start()

    def _stop_flush(self):
        self._flush_stop.set()
        self._flush_thread = None

    def _flush_loop(self):
        while not self._flush_stop.wait(self.FLUSH_SECONDS):
            g = self._guide
            if g is None or not g.steps:
                continue
            try:
                g.save()   # 带 IO 锁，与 UI 线程的写入互斥
            except Exception as exc:
                print("[capture] 定时落盘失败:", exc)

    # ---------------- 暂停 / 恢复 ----------------
    @property
    def paused(self) -> bool:
        """有效暂停 = 手动暂停 或 鼠标悬停在工具条上。"""
        return self._paused or self._manual_pause

    def set_manual_pause(self, on: bool):
        """用户点悬浮条「暂停/继续」：与悬停暂停互不干扰。"""
        on = bool(on)
        if self._manual_pause == on:
            return self.paused
        self._manual_pause = on
        if not on:
            self._last_click = None
        self.paused_changed.emit(self.paused)
        return self.paused

    def toggle_manual_pause(self) -> bool:
        return self.set_manual_pause(not self._manual_pause)

    def set_paused(self, on: bool):
        """鼠标移到浮动工具条上 → 暂停抓拍（避免把点工具条当成步骤）。"""
        on = bool(on)
        if self._paused == on:
            return
        self._paused = on
        if not on and not self._manual_pause:
            # 恢复时清掉指针在工具条上的点击记录，第一下真实点击才算数
            self._last_click = None
        self.paused_changed.emit(self.paused)

    def _over_toolbar(self) -> bool:
        """兜底判断：即使没收到 enter 事件，只要指针压在浮动条上也不抓拍。"""
        f = self.hover_check
        if f is None:
            return False
        try:
            return bool(f())
        except Exception:
            return False

    # ---------------- 键盘 ----------------
    def _on_press(self, key):
        if key == self._hk_start:
            self.stop()
            return
        if key == self._hk_capture:
            self._manual_capture()
            return
        if key == self._hk_clip:
            self.toggle_clip()
            return
        label = keycap.label(key)
        # 计数式状态：左右 Ctrl 同名、press/release 对象不同都不会漏
        self._pressed[label] = int(self._pressed.get(label, 0)) + 1
        if keycap.is_modifier(label):
            return
        mods = self._mods()
        combo = self._combo(mods, label)
        self._recent.append((time.time(), combo))
        # 智能：只有「真快捷键」才记一步——组合键（Ctrl+C）/功能键（F5、
        # Enter、方向键）。打字（字母、数字、标点、空格）一律不记。
        # v2.11.7：先挂起一小会儿。若用户紧接着点了鼠标，就把按键和点击
        # 合成「键盘 + 鼠标」的一步（Ctrl+点击、Ctrl+C 后点目标等）；
        # 超时没有点击才提交成纯快捷键步骤。
        if self.mode == AUTO and not self.paused and not self._over_toolbar() \
                and keycap.is_shortcut(combo):
            self._queue_combo(combo)

    def _on_release(self, key):
        lab = keycap.label(key)
        n = int(self._pressed.get(lab, 0)) - 1
        if n <= 0:
            self._pressed.pop(lab, None)
        else:
            self._pressed[lab] = n

    def _mods(self):
        return {lab for lab, n in self._pressed.items()
                if n > 0 and keycap.is_modifier(lab)}

    def _combo(self, mods, extra=None):
        parts = [m for m in _MOD_ORDER if m in mods]
        if extra and not keycap.is_modifier(str(extra)):
            parts.append(str(extra))
        return " + ".join(parts)

    # ---------------- 「键盘 + 鼠标」组合操作 ----------------
    def _queue_combo(self, combo):
        """按下快捷键后挂起，等一次可能的点击来合并。

        窗口内又按下另一串快捷键时，不能把旧的直接丢掉（Ctrl+C 紧跟
        Ctrl+V 是两步操作）：旧的立刻独立提交，新的继续挂起等点击。
        """
        t = threading.Timer(_COMBO_WINDOW, self._flush_pending, args=(combo,))
        t.daemon = True
        with self._combo_lock:
            old = self._pending
            self._pending = (combo, time.time(), t)
        if old and len(old) > 2 and old[2] is not None:
            try:
                old[2].cancel()
            except Exception:
                pass
        if old and old[0] != combo:
            # 旧定时器可能刚好已经开跑：_flush_pending 看到 _pending 已换成
            # 新串会自行返回，所以这里提交恰好一次，不会重复。
            self._commit_combo(old[0])
        t.start()

    def _commit_combo(self, combo):
        """把一串组合键作为「纯快捷键步骤」提交（不带点击）。"""
        if not self.running:
            return
        # 「挂起已被消费」要先记下来，再交给 _capture：后者自己会判断
        # guide / busy / paused 并可能静默跳过（比如正好有另一张截图在跑）。
        # 若把 _guide 判断放在这里，guide 尚未注入时 _flushed 不更新，
        # 紧接着的一次点击又会把这串组合键挂到新步骤上，出现重复。
        self._flushed = (combo, time.time())
        self._capture(keys=combo, click=None, manual=False)

    def _flush_pending(self, combo):
        """挂起超时：没有等到点击 → 提交为纯快捷键步骤。"""
        with self._combo_lock:
            p = self._pending
            if not p or p[0] != combo:
                return
            self._pending = None
        self._commit_combo(combo)

    def _take_pending(self):
        """点击来了：取走挂起的组合键并取消它的独立步骤。"""
        with self._combo_lock:
            p = self._pending
            self._pending = None
            if p and len(p) > 2 and p[2] is not None:
                try:
                    p[2].cancel()
                except Exception:
                    pass
            return p[0] if p else None

    def _cancel_pending(self):
        with self._combo_lock:
            p, self._pending = self._pending, None
        if p and len(p) > 2 and p[2] is not None:
            try:
                p[2].cancel()
            except Exception:
                pass

    def _drain_pending(self):
        """录制收尾：挂起中的组合键没等来点击，补成纯快捷键步骤，别丢。"""
        combo = self._take_pending()
        if combo:
            self._commit_combo(combo)

    def _recent_key(self, window=None):
        """最近一次「真快捷键」（忽略打字、去重）；F10 抓拍/点击时并进键帽。"""
        w = _RECENT_WINDOW if window is None else float(window)
        rows = keycap.recent_shortcuts(self._recent, window=w, limit=1)
        return rows[0][1] if rows else None

    def _keys_for_click(self, btn="left"):
        """这一步的键帽串：键盘 + 鼠标合成一条（Ctrl + 左键 / Ctrl+C + 右键）。"""
        pending = self._take_pending()
        if pending:
            return keycap.mouse_combo(pending, btn)
        mods = self._mods()
        if mods:
            return keycap.mouse_combo(self._combo(mods), btn)
        recent = self._recent_key(1.0)
        # 已独立提交过的组合键不再挂到点击步（那已经是上一步了）
        if recent and recent == self._flushed[0] \
                and time.time() - self._flushed[1] < 1.5:
            return ""
        return keycap.mouse_combo(recent or "", btn)

    # ---------------- 鼠标 ----------------
    _CLICK_BTNS = ("left", "right", "middle")

    def _on_click(self, x, y, button, pressed):
        # v2.11.4：左/右/中键都算操作。右键（弹菜单）在教程里同样是一步。
        if not self.running or not pressed:
            return
        btn = getattr(button, "name", "")
        if btn not in self._CLICK_BTNS:
            return
        # 指针在浮动工具条上：这次点击属于工具条，不是教程步骤
        if self.paused or self._over_toolbar():
            return
        self._last_click = (time.time(), x, y, btn)
        if self.mode != AUTO or self._busy:
            return
        keys = self._keys_for_click(btn)
        self._capture(keys=keys, click=[x, y, btn], manual=False)

    def _manual_capture(self):
        """F10 抓拍：半自动模式的主要方式；自动模式作为补抓。"""
        if not self.running or self._busy:
            return
        pending = self._take_pending()
        mods = self._mods()
        base = pending or (self._combo(mods) if mods
                           else (self._recent_key() or ""))
        click = None
        if self.mode == SEMI and self._last_click and \
                time.time() - self._last_click[0] <= _CLICK_WINDOW:
            click = [self._last_click[1], self._last_click[2],
                     self._last_click[3] if len(self._last_click) > 3
                     else "left"]
        # 只有真的带点击位置才拼鼠标键：F10 在自动模式补抓 / 半自动没点过
        # 鼠标时，凭空显示一个「左键」键帽是错的。
        keys = keycap.mouse_combo(base, click[2]) if click else base
        self._capture(keys=keys, click=click, manual=True)

    # ---------------- 录屏片段 ----------------
    def toggle_clip(self):
        """F8：开始/结束一段录屏，录完自动插入到最近一步。"""
        if not self.running or self._guide is None:
            return
        if self.clip.running:
            self.clip.stop()
            return
        # 片段是给某一步用的短片：不按体积分段（超长录制用编辑器/独立录屏）
        self._clip_guide = self._guide
        self.clip.start(self._guide, self.CLIP_SECONDS, 12, "mp4", mask=self.mask,
                        seg_mb=0)
        self.clip_state.emit(True)

    def start_session_clip(self):
        """「同时录屏」（新建教程勾选）：从开始录制一直录到教程结束。

        与 F8 片段录屏的区别：不挂到某一步，而是整段对应整份教程——
        录完收进素材库、单独成「全程录屏」页，每个步骤还记下自己在录像里的
        起始秒（Step.clip_at），编辑器里点「播放」就能从对应时刻看起。
        启动失败（缺 ffmpeg 等）只影响录屏，不影响截步骤。
        """
        if not self.running or self._guide is None or self.clip.running:
            return False
        if self.clip._thread is not None and self.clip._thread.is_alive():
            return False             # 上一段还在收尾（封装/合音轨），别抢文件
        try:
            cfg = storage.load_config()
            fps = max(1, min(60, int(cfg.get("clip_fps", 12) or 12)))
        except Exception:
            cfg, fps = {}, 12
        self._clip_guide = self._guide
        self._session_clip = True
        self._clip_t0 = time.time()
        try:
            # 全程录像不限时长、不按体积分段（停在教程结束）；其余选项
            # （光标/键帽/音效/增强/录哪块屏）与原录屏完全一致。默认只录画面，
            # 讲解交给「同时录音」，不重复抢麦克风（clip_audio 勾了才带声音）。
            self.clip.start(self._guide, None, fps, "mp4", mask=self.mask,
                            audio=bool(cfg.get("clip_audio", False)),
                            cursor=bool(cfg.get("clip_cursor", True)),
                            seg_mb=0,
                            monitor=int(cfg.get("clip_monitor", 0) or 0),
                            snap_key=str((cfg.get("hotkeys") or {}).get(
                                "clip_snap") or ""))
        except Exception as exc:
            print("[clip] 同时录屏启动失败:", exc)
            self._session_clip = False
            self._clip_guide = None
            return False
        self.clip_state.emit(True)
        return True

    def _clip_offset(self) -> float:
        """当前时刻在这段录屏里的秒数（没在录返回 -1）。"""
        if not self.clip.running:
            return -1.0
        t0 = float(getattr(self.clip, "started_at", 0.0) or 0.0) or self._clip_t0
        if t0 <= 0:
            return -1.0
        return max(0.0, round(time.time() - t0, 3))

    def _on_clip_failed(self, msg):
        self._session_clip = False
        self._clip_guide = None
        self.clip_state.emit(False)

    def _on_clip_done(self, info):
        g = self._clip_guide or self._guide
        session = bool(self._session_clip)
        self._session_clip = False
        self._clip_guide = None
        self.clip_state.emit(False)
        if g is None:
            return
        if not g.steps and not session:
            return                      # F8 片段：一页都没有就没处挂
        # 片段统一收编进录屏素材库（失败就留在教程目录里，功能不受影响）
        try:
            from . import cliplib
            title = ("%s · 全程录屏" % g.name) if session else ""
            info = cliplib.adopt_info(g, info, title=title)
        except Exception as exc:
            print("[clip] 入库失败:", exc)
        if session:
            # 整段录像挂在教程上：编辑器/导出据此知道「这份教程的全程录屏是哪条」
            g.session_rec = {
                "clip_id": info.get("clip_id") or "",
                "file": info.get("video") or "",
                "gif": info.get("gif") or "",
                "poster": info.get("poster") or "",
                "seconds": float(info.get("duration") or 0.0),
                "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
        row = self._last_row
        if row is None or not (0 <= row < len(g.steps)):
            row = len(g.steps) - 1
        # 录屏默认单独占一页（视频铺满画布）；关掉这个开关就退回「叠在最近一页」。
        # 同时录屏的全程录像一律单独成页：整份教程的录像叠到最后一页没有意义。
        try:
            new_page = session or bool(
                storage.load_config().get("clip_new_page", True))
        except Exception:
            new_page = True
        if new_page:
            title = (("全程录屏 %.1f 秒" % float(info.get("duration") or 0.0))
                     if session else "")
            st = render.clip_page_step(g, info, idx=row + 2, title=title)
            g.insert_step(row + 1, st)
            g.mark_badge_dirty(row + 1)
            g.save()
            self.clip_saved.emit({
                "idx": st.idx, "duration": st.duration, "video": st.video,
                "new_page": True, "guid": g.guid, "session": session,
            })
            return
        step = g.steps[row]
        step.video = info.get("video", "")
        step.gif = info.get("gif", "")
        step.poster = info.get("poster", "")
        step.duration = info.get("duration", 0.0)
        g.save()
        self.clip_saved.emit({
            "idx": step.idx, "duration": step.duration, "video": step.video,
            "new_page": False, "guid": g.guid, "session": False,
        })

    # ---------------- 讲解录音 ----------------
    def _on_voice_failed(self, msg):
        self.voice_state.emit(False)
        self.voice_hint.emit(msg)

    def _on_voice_done(self, info):
        """录音结束：按页把 wav 挂到步骤上，再视设置自动转文字。"""
        self.voice_state.emit(False)
        g = self._guide
        if g is None:
            return
        segs = info.get("segments") or []
        jobs = []
        for s in segs:
            row = int(s.get("row", -1))
            if not (0 <= row < len(g.steps)):
                continue
            st = g.steps[row]
            st.voice = s.get("file", "")
            st.voice_dur = float(s.get("dur") or 0.0)
            jobs.append((row, g.voice_path(st.voice)))
        if segs:
            g.save()
        self.voice_saved.emit(info)
        if not jobs:
            return
        if not self._auto_text:
            self.voice_hint.emit(
                "已保存 %d 段录音（共 %.1fs）。需要文字时在编辑器里点「录音转文字」。"
                % (len(jobs), info.get("total") or 0))
            return
        ok, msg = speech.status()
        use_api = asr.engine_name() == "api" and asr.is_api_ready()
        if not (ok or use_api):
            self.voice_hint.emit("已保存 %d 段录音。%s" % (len(jobs), msg))
            return
        self.transcribe(jobs)

    def transcribe(self, jobs):
        """后台线程转写：jobs=[(行号, wav 路径)]。

        识别引擎按设置走：本机 vosk，或外部大模型（asr.transcribe）。
        """
        if not jobs:
            return
        if self._tw_thread is not None and self._tw_thread.isRunning():
            self.voice_hint.emit("上一批录音还在识别，请稍候再试。")
            return
        fn = None
        if asr.engine_name() == "api":
            if not asr.is_api_ready():
                self.voice_hint.emit(asr.ready_reason())
                return
            fn = asr.transcribe
        worker = speech.TranscribeWorker(jobs, fn=fn)   # 不能带 parent，否则无法 moveToThread
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.one_done.connect(self._on_voice_text)
        worker.progress.connect(
            lambda i, n, txt: self.voice_hint.emit(txt))
        worker.failed.connect(self.voice_hint.emit)
        worker.finished.connect(thread.quit)
        worker.finished.connect(
            lambda ok: self.voice_hint.emit("语音识别完成，%d 段已填入说明栏。" % ok))
        self._tw = worker
        self._tw_thread = thread
        thread.start()

    def _on_voice_text(self, row, text):
        g = self._guide
        if g is None or not (0 <= int(row) < len(g.steps)) or not text:
            return
        row = int(row)
        st = g.steps[row]
        st.caption = (st.caption + "\n" + text).strip() if st.caption else text
        g.save()
        self.voice_text.emit(row, text)

    # ---------------- 截图 + 标注 + 保存 ----------------
    def _page_step(self, g):
        """当前页面（上一次真正新增的那页）。"""
        r = self._page_row
        if r is not None and 0 <= r < len(g.steps):
            return g.steps[r]
        return None

    def _insert_step(self, g, row, step):
        """插入步骤：步骤号顺延，受影响页面的「第 N 步」徽标只记脏标记，
        等停止录制 / 打开编辑器 / 导出前再统一重画（rebake_pending）。

        旧版在这里同步 rebake_all：教程越长，每次点击卡得越久
        （40 页时每抓一屏要先重画 40 张 1080p 再截下一屏）。
        """
        g.insert_step(row, step)
        g.mark_badge_dirty(row)

    # ---------------- 物理隐藏抓一张干净屏（跨线程） ----------------
    def _grab_clean(self, mon):
        """请主线程把浮动条真隐藏后抓一张；失败返回 None。

        截屏是 pynput 线程 / 定时器触发的，hide/show Qt 窗口必须回主线程：
        用 BlockingQueuedConnection 阻塞等（~0.2s，一次一帧，调用方可接受）。
        """
        mk = self.mask
        if mk is None:
            return None
        if threading.current_thread() is threading.main_thread():
            try:
                return mk.grab_clean(mon)
            except Exception:
                return None
        self._clean_mon = mon
        holder = []
        self._clean_holder = holder
        try:
            self._clean_grab_req.emit()
        except Exception:
            return None
        finally:
            self._clean_holder = None
        return holder[0] if holder else None

    def _on_clean_grab_req(self):
        """主线程槽：真正执行隐藏抓屏。"""
        holder = self._clean_holder
        try:
            img = self.mask.grab_clean(self._clean_mon) if self.mask else None
        except Exception as exc:
            print("[capture] 干净抓屏失败:", exc)
            img = None
        if holder is not None:
            holder.append(img)

    def _calibrate(self, mon, min_gap=4.0):
        """给这块屏标定一次遮罩（限频），返回是否可用。"""
        if self.mask is None:
            return False
        if time.time() - self._calib_at < min_gap:
            return bool(self.mask.covers())
        self._calib_at = time.time()
        if threading.current_thread() is threading.main_thread():
            try:
                return bool(self.mask.calibrate(mon))
            except Exception:
                return False
        self._calib_mon = mon
        holder = []
        self._calib_holder = holder
        try:
            self._calib_req.emit()
        except Exception:
            return False
        finally:
            self._calib_holder = None
        return bool(holder and holder[0])

    def _on_calib_req(self):
        holder = self._calib_holder
        ok = False
        try:
            if self.mask is not None:
                ok = bool(self.mask.calibrate(self._calib_mon))
        except Exception as exc:
            print("[capture] 遮罩标定失败:", exc)
        if holder is not None:
            holder.append(ok)

    def _capture(self, keys, click, manual):
        g = self._guide
        if g is None or self._busy:
            return
        # 暂停期间只接受显式抓拍（F10 / 点工具条上的「抓拍」）
        if not manual and (self.paused or self._over_toolbar()):
            return
        self._busy = True
        # 在真正截屏之前先响铃：点击 → 声音零延迟，不阻塞
        if self._beep:
            sound.click()
        try:
            self.refresh_settings()
            from . import screen_grab
            with mss.mss() as sctx:
                # 多屏 / 投屏：只截配置选中的那一块（cap_monitor，-1 跟随录屏）
                mon = recorder._pick_monitor(sctx.monitors, _configured_monitor())
                img = screen_grab.grab_monitor(mon, sctx=sctx)
            # 先把浮动工具条擦掉，再做画面指纹：否则工具条上的计时/计数
            # 每秒都在变，会被当成"换页"，一秒钟截出一堆重复页面。
            # 帧是"这块屏的本地像素"，mask 的标定也在同一空间里量，直接 apply；
            # 接缝对不上（桌面刚滚过）→ 这一帧改用"物理隐藏"重抓一张：
            # 宁可多花 0.2s，也不把白条/工具条封进步骤图。
            if self.mask is not None:
                try:
                    self.mask.set_frame_monitor(mon)
                    if not self.mask.covers():
                        # 还没针对这块屏标定过（刚开录 / 刚换屏）→ 现标一次
                        self._calibrate(mon)
                    if self.mask.covers():
                        img = self.mask.apply(img)
                        if int(getattr(self.mask, "seam_fails", 0)) > 0:
                            clean = self._grab_clean(mon)
                            if clean is not None and clean.size == img.size:
                                img = clean
                    else:
                        # 没标定上（刚开录 / 刚换屏）：绝不把带工具条的帧当成品。
                        # 工具条被系统"排除捕获"后在这帧里是**纯黑块**，比露出
                        # 工具条难看得多 —— 直接物理隐藏重抓一张。
                        clean = self._grab_clean(mon)
                        if clean is not None and clean.size == img.size:
                            img = clean
                except Exception:
                    pass
            rel = None
            btn = ""
            if click:
                rel = [int(click[0] - mon["left"]), int(click[1] - mon["top"])]
                btn = str(click[2]) if len(click) > 2 else "left"
                if btn not in ("left", "right", "middle"):
                    btn = "left"

            sig = diffimg.signature(img)
            prev = self._page_step(g)
            unchanged = bool(
                prev is not None and self._page_sig is not None
                and g.rebakeable(prev)
                and diffimg.same_page(self._page_sig, sig, self._diff_tol))

            # ---------- 窗口没变化：只记这次点击，不新增页面 ----------
            if unchanged and self._merge:
                if rel is None:
                    # 没有点击位置、画面也没变：最多更新快捷键徽标
                    if keys and keys != prev.keys:
                        prev.keys = keys
                        render.rebake_clicks(g, prev, self.marker_opts)
                        g.save()
                        self.step_captured.emit({"idx": prev.idx, "merged": True,
                                                 "clicks": len(prev.clicks),
                                                 "row": self._page_row})
                    return
                # 本页第几次点击：编号在本页内递增，不受前几页影响
                cd = {"x": rel[0], "y": rel[1], "n": len(prev.clicks) + 1}
                if btn != "left":
                    cd["btn"] = btn            # 右键/中键：标注画键名签
                prev.clicks.append(cd)
                if keys:
                    prev.keys = keys
                if not prev.click:
                    prev.click = rel
                prev.kind = "click"
                g.renumber_clicks()          # 兜底：保证本页是 1..k
                render.rebake_clicks(g, prev, self.marker_opts)
                g.save()
                self.step_captured.emit({"idx": prev.idx, "merged": True,
                                         "clicks": len(prev.clicks),
                                         "row": self._page_row})
                return

            # ---------- 画面变了：新增一页（新页的编号从 1 开始）----------
            cd = ({"x": rel[0], "y": rel[1], "n": 1} if rel is not None else None)
            if cd is not None and btn != "left":
                cd["btn"] = btn
            clicks = [cd] if cd is not None else []
            # 步骤号：追加=末尾+1；继续录制=插到 insert_index 位置
            if self.insert_index is None:
                n = len(g.steps) + 1
            else:
                n = self.insert_index + 1
            fname = g.unique_step_file()
            raw = g.raw_name_of(fname)
            # 原始截图留一份：之后重排/删除步骤时可重新烘焙编号
            img.save(os.path.join(g.steps_dir, raw), "PNG", compress_level=1)
            out = annotate(img, clicks=clicks, number=n, keys_text=keys,
                           **self.marker_opts)
            out.save(os.path.join(g.steps_dir, fname), "PNG", compress_level=3)
            # 画布默认 16:9，整屏截图等比放进去（多出来的留边）
            cw, ch = render.canvas_16_9(img.width, img.height)
            step = storage.Step(
                idx=n, image=fname, title="步骤 %d" % n, caption="",
                click=rel, keys=keys, window=active_window_title(),
                kind="click" if rel else "hotkey",
                raw=raw, clicks=clicks,
                canvas={"w": cw, "h": ch, "bg": "#ffffff"},
                shot_box=render.fit_box(cw, ch, img.width, img.height),
            )
            if self._session_clip and self.clip.running:
                # 同时录屏在跑：记下这一页在录像里的起始秒（对应关系）
                step.clip_at = self._clip_offset()
            if self.insert_index is None:
                g.add_step(step)
                row = len(g.steps) - 1
            else:
                row = self.insert_index
                self._insert_step(g, self.insert_index, step)
                self.insert_index += 1
            self._last_row = row
            self._page_row = row
            self._page_sig = sig
            # 录音同步切段：此刻之前的声音归上一页，之后归这一页
            if self.voice.running:
                self.voice.mark(row)
            self.step_captured.emit(step.to_dict())
        except Exception as exc:  # 不让异常打断监听线程
            print("[capture] 截图失败:", exc)
            try:
                self.capture_failed.emit(str(exc))
            except Exception:
                pass
        finally:
            self._busy = False
