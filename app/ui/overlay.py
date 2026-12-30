# -*- coding: utf-8 -*-
"""录制悬浮条：显示录制状态与步骤数，提供抓拍/停止按钮。

使用 SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE) 让悬浮条尽量不出现在截图里。
"""
import ctypes
import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

WDA_EXCLUDEFROMCAPTURE = 0x00000011


class RecordOverlay(QWidget):
    stop_requested = Signal()
    capture_requested = Signal()
    pause_requested = Signal()     # 手动暂停/继续（与悬停暂停互不干扰）
    new_project_requested = Signal()   # 结束当前教程并立即开一份新的
    hover_changed = Signal(bool)   # 鼠标进入/离开浮动工具条（用于暂停录制）
    moved = Signal()               # 位置/尺寸变了，需要重抓遮盖底片

    def __init__(self, parent=None):
        super().__init__(None)
        self.setObjectName("Overlay")
        self.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint |
                            Qt.Tool | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground, False)
        self.setFixedHeight(52)
        self._drag = None
        self._last_pos = None      # 用户拖到哪儿，下次录制还放哪儿（v2.11）
        self._paused = False
        self._pages = 0
        self._clicks = 0
        self._merged = False
        self._voice_on = False
        self._voice_secs = 0.0
        self._keys = {"capture": "F10", "clip": "F8", "start_stop": "F9"}

        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 8, 12, 8)
        lay.setSpacing(10)

        self.dot = QLabel("●")
        self.dot.setObjectName("RecDot")
        self.text = QLabel("录制中 · 0 步")
        self.text.setStyleSheet("font-size:13px; font-weight:600;")
        # 麦克风计时并进 text 标签（不再单独占一个控件）：单独控件的显隐会改变
        # 整条宽度，右对齐的条子一变宽，右边缘就扫过鼠标 → enter/leave 抖动。
        self.mic = QLabel("")
        self.mic.setVisible(False)
        self.tip = QLabel("%s 抓拍 · %s 录屏/再按停止 · %s 结束"
                          % (self._keys["capture"], self._keys["clip"],
                             self._keys["start_stop"]))
        self.tip.setStyleSheet("color:rgba(255,255,255,.6); font-size:11px;")
        self.btn_shot = QPushButton("抓拍")
        self.btn_pause = QPushButton("暂停")
        self.btn_new = QPushButton("新开项目")
        self.btn_new.setToolTip("结束当前教程并立即开始录制一份新教程")
        self.btn_stop = QPushButton("停止")

        lay.addWidget(self.dot)
        lay.addWidget(self.text)
        lay.addWidget(self.tip)
        lay.addStretch(1)
        lay.addWidget(self.btn_shot)
        lay.addWidget(self.btn_pause)
        lay.addWidget(self.btn_new)
        lay.addWidget(self.btn_stop)

        self.btn_shot.clicked.connect(self.capture_requested.emit)
        self.btn_pause.clicked.connect(self.pause_requested.emit)
        self.btn_new.clicked.connect(self.new_project_requested.emit)
        self.btn_stop.clicked.connect(self.stop_requested.emit)

        self._refresh_text()
        self._lock_geometry()

    # ---- 几何锁定：条子一旦显示，宽高就再也不变 ----
    def _lock_geometry(self, remeasure=False):
        """按「最长可能文案」把宽度一次算死。

        这是"鼠标放上去条子乱跳"的根治办法：状态文字一变（录制中→已暂停、
        页数从 9 变 10、麦克风计时出现）宽度就跟着变，而窗口左上角是固定的，
        于是**右边缘**来回扫过鼠标 —— enter/leave 反复触发，看起来就是抖动，
        顺带把遮罩底片也拖得反复重抓。
        """
        try:
            if remeasure:
                self.setMinimumWidth(0)
                self.setMaximumWidth(16777215)
            fm = self.text.fontMetrics()
            tw = max(fm.horizontalAdvance(s) for s in (
                "录制中 · 888 页 / 88888 点击",
                "已暂停 · 888 页 / 88888 点击",
                "＋1 点击（同页）· 888 页 / 88888 点击",
                "已暂停 · 888 页 / 88888 点击　🎤 88:88",
            )) + 12
            self.text.setMinimumWidth(tw)
            self.text.setMaximumWidth(tw)
            fm2 = self.tip.fontMetrics()
            self.tip.setMinimumWidth(fm2.horizontalAdvance(self.tip.text()) + 10)
            self.tip.setMaximumWidth(fm2.horizontalAdvance(self.tip.text()) + 10)
        except Exception:
            pass
        self.setFixedHeight(52)
        self.adjustSize()
        self.setFixedWidth(self.width())

    # 让悬浮条尽可能不进入截图
    def showEvent(self, e):
        super().showEvent(e)
        try:
            hwnd = int(self.winId())
            user32 = ctypes.windll.user32
            if not user32.SetWindowDisplayAffinity(ctypes.c_void_p(hwnd), WDA_EXCLUDEFROMCAPTURE):
                user32.SetWindowDisplayAffinity(ctypes.c_void_p(hwnd), 0x00000001)
        except Exception:
            pass

    def _refresh_text(self):
        """状态文字（页码/点击数/麦克风计时）——只改文本，几何已锁死。"""
        pages, clicks = self._pages, self._clicks
        if self._paused:
            s = "已暂停 · %d 步" % pages
            if clicks:
                s = "已暂停 · %d 页 / %d 点击" % (pages, clicks)
        elif self._merged and clicks:
            s = "＋1 点击（同页）· %d 页 / %d 点击" % (pages, clicks)
        elif clicks:
            s = "录制中 · %d 页 / %d 点击" % (pages, clicks)
        else:
            s = "录制中 · %d 步" % pages
        if self._voice_on:
            secs = int(self._voice_secs)
            s += "　🎤 %d:%02d" % (secs // 60, secs % 60)
        self.text.setText(s)

    def set_count(self, pages: int, clicks: int = 0, merged: bool = False):
        old = (self.width(), self.height())
        self._pages, self._clicks, self._merged = pages, clicks, merged
        self._refresh_text()
        if (self.width(), self.height()) != old:
            self.moved.emit()          # 宽度已锁死，正常情况不会触发

    def set_keys(self, capture: str, clip: str, start_stop: str):
        """快捷键来自设置：悬浮条提示跟着显示（改过键就不再是 F10/F8/F9）。"""
        self._keys = {"capture": (capture or "F10").upper(),
                      "clip": (clip or "F8").upper(),
                      "start_stop": (start_stop or "F9").upper()}
        self.tip.setText("%s 抓拍 · %s 录屏/再按停止 · %s 结束"
                         % (self._keys["capture"], self._keys["clip"],
                            self._keys["start_stop"]))
        self._lock_geometry(remeasure=True)

    def set_paused(self, paused: bool):
        """暂停状态唯一的 UI 入口：圆点、状态文字、按钮文案一起变。

        以前「悬停暂停」和「手动暂停」各改一半，两边互相覆盖，用户点了
        「继续」看到还是暂停中 —— 现在只认手动状态，一处改全。
        """
        self._paused = bool(paused)
        if self._paused:
            self.dot.setText("⏸")
            self.dot.setStyleSheet("color:#ffd166; font-size:15px;")
        else:
            self.dot.setText("●")
            self.dot.setStyleSheet("")
        self.btn_pause.setText("继续" if self._paused else "暂停")
        self._refresh_text()

    def set_manual_paused(self, on: bool):
        """兼容旧调用：手动暂停就是暂停（悬停不再参与）。"""
        self.set_paused(on)

    # ---- 鼠标进入/离开：只上报，不改变录制状态 ----
    def enterEvent(self, e):
        super().enterEvent(e)
        self.hover_changed.emit(True)

    def leaveEvent(self, e):
        super().leaveEvent(e)
        self.hover_changed.emit(False)

    def set_voice_active(self, active: bool):
        """录音开关：麦克风计时并进状态文字（不额外占控件，宽度不变）。"""
        self._voice_on = bool(active)
        if self._voice_on:
            self._voice_secs = 0.0
        self._refresh_text()

    def set_voice_elapsed(self, secs: float):
        if not self._voice_on:
            return
        self._voice_secs = float(secs)
        self._refresh_text()

    def place_bottom_right(self):
        """默认右下角；用户拖过就回到他拖到的位置（v2.11 和计时条一致）。"""
        scr = self.screen().availableGeometry() if self.screen() else None
        if scr is None:
            return
        lp = self._last_pos
        if lp is not None and scr.left() - 8 <= lp.x() <= scr.right() - self.width() + 8 \
                and scr.top() - 8 <= lp.y() <= scr.bottom() - self.height() + 8:
            self.move(lp)
            return
        self.move(scr.right() - self.width() - 28, scr.bottom() - self.height() - 28)

    def flash(self):
        """视觉提示（声音由 CaptureEngine 在截图瞬间异步播放）。"""
        if self._paused:
            return
        self.dot.setText("◉")
        from PySide6.QtCore import QTimer
        QTimer.singleShot(140, lambda: self.dot.setText(
            "⏸" if self._paused else "●"))

    # 支持拖动
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._drag and (e.buttons() & Qt.LeftButton):
            self.move(e.globalPosition().toPoint() - self._drag)
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        moved = self._drag is not None
        self._drag = None
        super().mouseReleaseEvent(e)
        if moved:
            self._last_pos = self.pos()
            self.moved.emit()


class ClipBar(QWidget):
    """录屏计时条：显示已录时长与停止按钮。"""

    stop_requested = Signal()
    snap_requested = Signal()   # 抓拍当前画面 → 教程里生成一个新步骤
    pause_requested = Signal(bool)  # True=暂停 / False=继续
    new_project_requested = Signal()  # 结束本段录屏并新开一份教程继续录
    hover_changed = Signal(bool)
    moved = Signal()

    def __init__(self):
        super().__init__(None)
        self.setObjectName("Overlay")
        self.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint |
                            Qt.Tool | Qt.WindowDoesNotAcceptFocus)
        self.setFixedHeight(52)
        self._drag = None
        self._last_pos = None      # 用户拖到哪儿，下一段录屏还放哪儿
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 8, 12, 8)
        lay.setSpacing(10)

        self.dot = QLabel("●")
        self.dot.setObjectName("RecDot")
        self.text = QLabel("录屏 0.0s / 15s")
        self.text.setStyleSheet("font-size:13px; font-weight:600;")
        self.tip = QLabel("F8 或点「结束」停止")
        self.tip.setStyleSheet("color:rgba(255,255,255,.6); font-size:11px;")
        self.btn_stop = QPushButton("结束")
        # 抓拍按钮：只有教程录屏（编辑器）会用，独立录屏时保持隐藏
        self.btn_snap = QPushButton("抓拍")
        self.btn_snap.setToolTip("抓拍当前画面 → 立即生成一个新步骤（快捷键 F7）")
        self.btn_snap.setVisible(False)
        # 暂停/新开项目：同样只在教程录屏时显示
        self.btn_pause = QPushButton("暂停")
        self.btn_pause.setToolTip("暂停录屏（计时冻结），再点一次继续")
        self.btn_pause.setVisible(False)
        self.btn_new = QPushButton("新开项目")
        self.btn_new.setToolTip("结束当前录屏并存入教程，随即新开一份教程接着录")
        self.btn_new.setVisible(False)
        self._pause_on = False
        lay.addWidget(self.dot)
        lay.addWidget(self.text)
        lay.addWidget(self.tip)
        lay.addStretch(1)
        lay.addWidget(self.btn_snap)
        lay.addWidget(self.btn_pause)
        lay.addWidget(self.btn_new)
        lay.addWidget(self.btn_stop)
        self.btn_snap.clicked.connect(self.snap_requested.emit)
        self.btn_pause.clicked.connect(self._toggle_pause)
        self.btn_new.clicked.connect(self.new_project_requested.emit)
        self.btn_stop.clicked.connect(self.stop_requested.emit)

    def _toggle_pause(self):
        # 双击只算一次：连点两下暂停=又恢复了，看起来就像"点了没反应"
        now = time.time()
        if now - getattr(self, "_last_toggle", 0.0) < 0.3:
            return
        self._last_toggle = now
        self.set_paused(not self._pause_on)
        self.pause_requested.emit(self._pause_on)

    def set_paused(self, on: bool):
        """外部（如教程悬浮条的暂停键）同步暂停态，不重复发 pause_requested。"""
        on = bool(on)
        self._pause_on = on
        self.btn_pause.setText("继续" if on else "暂停")
        self.tip.setText("已暂停 · 计时冻结，点「继续」接着录"
                         if on else (getattr(self, "_tip_text", "") or " "))

    def reset_pause(self):
        """新一场录制开始前把暂停状态复位。"""
        self._pause_on = False
        self.btn_pause.setText("暂停")
        self.tip.setText(getattr(self, "_tip_text", "") or " ")

    def showEvent(self, e):
        super().showEvent(e)
        try:
            hwnd = int(self.winId())
            user32 = ctypes.windll.user32
            if not user32.SetWindowDisplayAffinity(ctypes.c_void_p(hwnd),
                                                   WDA_EXCLUDEFROMCAPTURE):
                user32.SetWindowDisplayAffinity(ctypes.c_void_p(hwnd), 0x00000001)
        except Exception:
            pass

    def set_elapsed(self, secs: float, limit: int = None):
        txt = "录屏 %.1fs" % secs
        if limit:
            txt += " / %ds" % limit
        # 关键：录屏期间工具条宽度必须恒定！计时文字每 0.1s 都在变宽，
        # 若跟着 adjustSize，遮罩底片永远追不上条子的真实矩形 —— 画面顶部
        # 就会漏出一条白条。这里按最大可能的文本宽度把标签宽度锁死，
        # 之后整个录制过程中条子的几何再也不变。
        if not getattr(self, "_elapsed_locked", False):
            try:
                fm = self.text.fontMetrics()
                w = max(fm.horizontalAdvance("录屏 8888.8s / 88888s"),
                        fm.horizontalAdvance("准备录屏：88888 秒后开始…")) + 8
                self.text.setFixedWidth(max(120, w))
            except Exception:
                pass
            self._elapsed_locked = True
        old = (self.width(), self.height())
        self.text.setText(txt)
        self.adjustSize()
        self.setFixedHeight(52)
        if (self.width(), self.height()) != old:
            self.moved.emit()

    def enterEvent(self, e):
        super().enterEvent(e)
        self.hover_changed.emit(True)

    def leaveEvent(self, e):
        super().leaveEvent(e)
        self.hover_changed.emit(False)

    def set_tip(self, text: str):
        self._tip_text = text
        if not getattr(self, "_pause_on", False):
            self.tip.setText(text)

    def place_top_center(self):
        """默认放顶部中间；用户拖过就回到他拖到的位置（默认位置常挡住窗口标题栏）。"""
        scr = self.screen().availableGeometry() if self.screen() else None
        if scr is None:
            return
        p = self._last_pos
        if p is not None:
            # 拖到的位置还在屏里（插拔投屏后可能跑到画面外）就沿用
            if scr.left() - 8 <= p.x() <= scr.right() - self.width() + 8 and \
                    scr.top() - 8 <= p.y() <= scr.bottom() - self.height() + 8:
                self.move(p)
                return
        self.move(scr.center().x() - self.width() // 2, scr.top() + 24)

    # 支持拖动：顶部中间那条正好压住标题栏/菜单栏，必须能挪开
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._drag and (e.buttons() & Qt.LeftButton):
            self.move(e.globalPosition().toPoint() - self._drag)
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        moved = self._drag is not None
        self._drag = None
        super().mouseReleaseEvent(e)
        if moved:
            self._last_pos = self.pos()
            self.moved.emit()
