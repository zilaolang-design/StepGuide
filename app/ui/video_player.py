# -*- coding: utf-8 -*-
"""软件内视频播放器（不再交给系统的第三方播放器）。

为什么自己做一个：原来编辑器里点「播放录屏」是 `QDesktopServices.openUrl`，
系统播放器会弹到最前面、抢焦点——讲课时来回切窗口很难受，全屏看细节也做不到。
这里用 QtMultimedia 内嵌播放：

- 双击画面 / F11 / 右下角按钮 = 全屏；Esc 退出全屏，再按 Esc 关闭
- 空格播放暂停，← → 后退/前进 5 秒，↑ ↓ 调音量
- 底部可拖动的进度条 + 时间 + 音量 + 循环
- GIF 片段走 QMovie（Qt 的多媒体后端放不了动图）

同一套控件给「录屏素材库」和「编辑器播放录屏」共用，避免两处行为不一致。
"""
import os

from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtGui import QMovie
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QSlider,
                               QVBoxLayout, QWidget)

from . import icons


def fmt_ms(ms) -> str:
    """毫秒 → 1:05 / 1:02:03"""
    try:
        s = max(0, int(ms) // 1000)
    except Exception:
        s = 0
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    return ("%d:%02d:%02d" % (h, m, s)) if h else ("%d:%02d" % (m, s))


class VideoPlayerDialog(QWidget):
    """内嵌播放器窗口：自带全屏切换，关掉自己 deleteLater。"""

    def __init__(self, parent=None, path: str = "", title: str = "播放录屏",
                 autoplay: bool = True, fullscreen: bool = False,
                 start_ms: int = 0, on_close=None):
        super().__init__(parent, Qt.Window)
        self.setWindowTitle(title or os.path.basename(path or ""))
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.resize(1040, 640)
        self._path = path or ""
        self._start_ms = max(0, int(start_ms or 0))
        self._seeked = False
        self._on_close = on_close
        self._is_gif = self._path.lower().endswith(".gif")
        self._movie = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # ---- 画面 ----
        self._stage = QWidget()
        self._stage.setStyleSheet("background:#0b0f0d;")
        sl = QVBoxLayout(self._stage)
        sl.setContentsMargins(0, 0, 0, 0)
        self.video = QVideoWidget()
        self.video.setStyleSheet("background:#0b0f0d;")
        self.video.setAspectRatioMode(Qt.KeepAspectRatio)
        sl.addWidget(self.video)
        self.poster = QLabel()
        self.poster.setAlignment(Qt.AlignCenter)
        self.poster.setStyleSheet("background:#0b0f0d; color:#8b968f;")
        sl.addWidget(self.poster)
        self.poster.hide()
        lay.addWidget(self._stage, 1)

        # ---- 控制条 ----
        self._bar = QWidget()
        self._bar.setObjectName("PlayerBar")
        self._bar.setStyleSheet(
            "#PlayerBar{background:#141a16;}"
            "#PlayerBar QLabel{color:#e6ece8;}"
            "#PlayerBar QPushButton{background:transparent; border:none;"
            " border-radius:6px; padding:4px;}"
            "#PlayerBar QPushButton:hover{background:#243029;}"
            "#PlayerBar QSlider::groove:horizontal{height:4px; background:#39463d;"
            " border-radius:2px;}"
            "#PlayerBar QSlider::sub-page:horizontal{background:#2eae6a;"
            " border-radius:2px;}"
            "#PlayerBar QSlider::handle:horizontal{width:12px; height:12px;"
            " margin:-5px 0; border-radius:6px; background:#ffffff;}")
        bl = QHBoxLayout(self._bar)
        bl.setContentsMargins(12, 8, 12, 10)
        bl.setSpacing(8)

        self.btn_play = QPushButton()
        self.btn_play.setFixedSize(36, 30)
        self.btn_play.setIcon(icons.icon("play_arrow", "#ffffff", 22))
        self.btn_play.setIconSize(QSize(22, 22))
        self.btn_play.setToolTip("播放 / 暂停（空格）")
        self.btn_play.clicked.connect(self.toggle_play)
        bl.addWidget(self.btn_play)

        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.sliderMoved.connect(self._on_slider_moved)
        self.slider.sliderReleased.connect(self._on_slider_released)
        bl.addWidget(self.slider, 1)

        self.lbl_time = QLabel("0:00 / 0:00")
        self.lbl_time.setStyleSheet("color:#e6ece8; font-variant-numeric:tabular-nums;")
        bl.addWidget(self.lbl_time)

        self.btn_vol = QPushButton()
        self.btn_vol.setFixedSize(32, 30)
        self.btn_vol.setIcon(icons.icon("volume_up", "#ffffff", 20))
        self.btn_vol.setIconSize(QSize(20, 20))
        self.btn_vol.setToolTip("静音 / 恢复")
        self.btn_vol.setCheckable(True)
        self.btn_vol.clicked.connect(self._toggle_mute)
        bl.addWidget(self.btn_vol)

        self.slider_vol = QSlider(Qt.Horizontal)
        self.slider_vol.setRange(0, 100)
        self.slider_vol.setFixedWidth(76)
        self.slider_vol.setValue(85)
        self.slider_vol.valueChanged.connect(self._on_volume)
        bl.addWidget(self.slider_vol)

        self.btn_fs = QPushButton()
        self.btn_fs.setFixedSize(32, 30)
        self.btn_fs.setIcon(icons.icon("fullscreen", "#ffffff", 20))
        self.btn_fs.setIconSize(QSize(20, 20))
        self.btn_fs.setToolTip("全屏（F11 / 双击画面）")
        self.btn_fs.clicked.connect(self.toggle_fullscreen)
        bl.addWidget(self.btn_fs)

        self.btn_close = QPushButton()
        self.btn_close.setFixedSize(32, 30)
        self.btn_close.setIcon(icons.icon("close", "#ffffff", 18))
        self.btn_close.setIconSize(QSize(18, 18))
        self.btn_close.setToolTip("关闭（Esc）")
        self.btn_close.clicked.connect(self.close)
        bl.addWidget(self.btn_close)
        lay.addWidget(self._bar)

        # ---- 播放器 ----
        self._audio = None
        self.player = None
        if self._is_gif:
            self._setup_gif()
        else:
            self._setup_video()

        if fullscreen:
            self.showFullScreen()
        if autoplay:
            self.play()

    # ---------- 初始化 ----------
    def _setup_video(self):
        self.poster.hide()
        self.video.show()
        self.player = QMediaPlayer(self)
        self._audio = QAudioOutput(self)
        self._audio.setVolume(0.85)
        self.player.setAudioOutput(self._audio)
        self.player.setVideoOutput(self.video)
        self.player.positionChanged.connect(self._on_position)
        self.player.durationChanged.connect(self._on_duration)
        self.player.playbackStateChanged.connect(self._on_state)
        self.player.errorOccurred.connect(self._on_error)
        self.player.setSource(QUrl.fromLocalFile(self._path))

    def _setup_gif(self):
        self.video.hide()
        self.poster.show()
        self._movie = QMovie(self._path)
        self._movie.setCacheMode(QMovie.CacheAll)
        self._movie.frameChanged.connect(lambda _n: self._show_gif_frame())
        # GIF 没有音轨，也没有可靠时长：把音量那条收起来，进度条退化成「播放/暂停」
        self.slider_vol.hide()
        self.btn_vol.hide()
        self.slider.setEnabled(False)
        self.lbl_time.setText("GIF 动图")

    def _show_gif_frame(self):
        pm = self._movie.currentPixmap()
        if not pm.isNull():
            self.poster.setPixmap(pm.scaled(self.poster.size(), Qt.KeepAspectRatio,
                                            Qt.SmoothTransformation))

    # ---------- 基本控制 ----------
    def play(self):
        if self._movie is not None:
            self._movie.start()
            self.btn_play.setIcon(icons.icon("pause", "#ffffff", 22))
            return
        if self.player is not None:
            self.player.play()

    def pause(self):
        if self._movie is not None:
            self._movie.setPaused(True)
            self.btn_play.setIcon(icons.icon("play_arrow", "#ffffff", 22))
            return
        if self.player is not None:
            self.player.pause()

    def toggle_play(self):
        if self._movie is not None:
            if self._movie.state() == QMovie.Running:
                self.pause()
            else:
                self.play()
            return
        if self.player is None:
            return
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def _on_state(self, st):
        playing = st == QMediaPlayer.PlayingState
        self.btn_play.setIcon(icons.icon("pause" if playing else "play_arrow",
                                         "#ffffff", 22))

    def _on_duration(self, dur):
        if dur > 0:
            self.slider.setRange(0, int(dur))
            # 从「当前位置」开全屏：时长一出来就先跳到那儿，再播
            if self._start_ms and not self._seeked:
                self._seeked = True
                self.player.setPosition(min(self._start_ms, int(dur) - 200))
            self._on_position(self.player.position())

    def _on_position(self, pos):
        if not self.slider.isSliderDown():
            self.slider.setValue(int(pos))
        dur = self.player.duration() if self.player else 0
        self.lbl_time.setText("%s / %s" % (fmt_ms(pos), fmt_ms(dur)))

    def _on_slider_moved(self, val):
        """拖动时只更新时间显示，松手才真的跳（不然会卡）。"""
        dur = self.player.duration() if self.player else 0
        self.lbl_time.setText("%s / %s" % (fmt_ms(val), fmt_ms(dur)))

    def _on_slider_released(self):
        if self.player is not None:
            self.player.setPosition(self.slider.value())

    def _on_volume(self, val):
        if self._audio is not None:
            self._audio.setVolume(val / 100.0)
        self.btn_vol.setChecked(val == 0)

    def _toggle_mute(self, on):
        if self._audio is None:
            return
        self._audio.setMuted(bool(on))
        self.btn_vol.setToolTip("已静音（点一下恢复）" if on else "静音 / 恢复")

    def _on_error(self, *_a):
        msg = self.player.errorString() if self.player else "未知错误"
        self.poster.setText("这段视频播不了：%s\n%s" % (msg, self._path))
        self.poster.show()
        self.video.hide()

    # ---------- 全屏 ----------
    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
            self.btn_fs.setIcon(icons.icon("fullscreen", "#ffffff", 20))
            self.btn_fs.setToolTip("全屏（F11 / 双击画面）")
        else:
            self.showFullScreen()
            self.btn_fs.setIcon(icons.icon("fullscreen_exit", "#ffffff", 20))
            self.btn_fs.setToolTip("退出全屏（Esc）")

    # ---------- 事件 ----------
    def mouseDoubleClickEvent(self, e):
        if self._stage.geometry().contains(e.pos()):
            self.toggle_fullscreen()
            e.accept()
            return
        super().mouseDoubleClickEvent(e)

    def keyPressEvent(self, e):
        k = e.key()
        if k == Qt.Key_Escape:
            if self.isFullScreen():
                self.toggle_fullscreen()
            else:
                self.close()
            e.accept()
            return
        if k in (Qt.Key_F11, Qt.Key_F):
            self.toggle_fullscreen()
            e.accept()
            return
        if k == Qt.Key_Space:
            self.toggle_play()
            e.accept()
            return
        if self.player is not None and k in (Qt.Key_Left, Qt.Key_Right):
            step = 5000 if k == Qt.Key_Right else -5000
            self.player.setPosition(max(0, self.player.position() + step))
            e.accept()
            return
        if self._audio is not None and k in (Qt.Key_Up, Qt.Key_Down):
            v = self.slider_vol.value() + (5 if k == Qt.Key_Up else -5)
            self.slider_vol.setValue(max(0, min(100, v)))
            e.accept()
            return
        super().keyPressEvent(e)

    def closeEvent(self, e):
        # 先停再放：Qt 在播放中析构播放器会偶发崩溃
        try:
            if self.player is not None:
                self.player.stop()
                self.player.setVideoOutput(None)
            if self._movie is not None:
                self._movie.stop()
        except Exception:
            pass
        if callable(self._on_close):
            try:
                self._on_close()
            except Exception:
                pass
        super().closeEvent(e)


def play_file(parent, path: str, title: str = "播放录屏", fullscreen: bool = False,
              start_ms: int = 0):
    """打开内嵌播放器（非阻塞）。返回值留着防止被垃圾回收。"""
    dlg = VideoPlayerDialog(parent, path, title, autoplay=True, fullscreen=fullscreen,
                            start_ms=start_ms)
    dlg.show()
    return dlg
