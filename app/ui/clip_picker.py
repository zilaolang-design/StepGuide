# -*- coding: utf-8 -*-
"""「选用录屏片段」对话框：从素材库里挑一段，可选起止区间，插进教程步骤。

两个出口：
- 「插入到当前页」：作为录屏图层叠在当前页上（老功能的对等物）；
- 「新建录屏页」：视频独占一张画布（默认，推荐）。
"""
import os

from PySide6.QtCore import QSize, Qt, QTime, QUrl
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDoubleSpinBox, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QSlider,
    QStackedLayout, QVBoxLayout, QWidget,
)

from ..core import cliplib
from . import icons, pixmap_util


class ClipPicker(QDialog):
    """选片段 → 预览 → 定区间 → 插入。"""

    def __init__(self, parent=None, allow_overlay=True):
        super().__init__(parent)
        self.setWindowTitle("选用录屏片段")
        self.resize(940, 620)
        self._rec = None
        self._items = {}
        self._allow_overlay = bool(allow_overlay)
        self.result_info = {}
        self._build()
        self.refresh()

    # ---------------- 界面 ----------------
    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 12)
        outer.setSpacing(10)

        top = QHBoxLayout()
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("搜索片段名…")
        self.ed_search.setMaximumWidth(300)
        self.ed_search.textChanged.connect(lambda _t: self.refresh())
        top.addWidget(self.ed_search)
        top.addStretch(1)
        btn_import = QPushButton(" 导入视频…")
        btn_import.setIcon(icons.icon("videocam"))
        btn_import.clicked.connect(self._import)
        top.addWidget(btn_import)
        outer.addLayout(top)

        body = QHBoxLayout()
        body.setSpacing(12)

        self.list = QListWidget()
        self.list.setObjectName("GuideList")
        self.list.setIconSize(QSize(108, 60))
        self.list.setSpacing(3)
        self.list.setMinimumWidth(330)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.currentItemChanged.connect(lambda cur, _p: self._on_select(cur))
        body.addWidget(self.list, 1)

        right = QVBoxLayout()
        right.setSpacing(8)
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setVolume(0.85)
        self.player.setAudioOutput(self.audio)
        stage = QFrame()
        stage.setObjectName("ClipStage")
        sl = QVBoxLayout(stage)
        sl.setContentsMargins(0, 0, 0, 0)
        self.video = QVideoWidget()
        self.video.setMinimumHeight(210)
        self.player.setVideoOutput(self.video)
        self.poster_label = QLabel()
        self.poster_label.setAlignment(Qt.AlignCenter)
        self.poster_label.setStyleSheet("background:#0b0f0d; border-radius:9px;")
        inner = QWidget()
        self.stage = QStackedLayout(inner)
        self.stage.setContentsMargins(0, 0, 0, 0)
        self.stage.addWidget(self.video)
        self.stage.addWidget(self.poster_label)
        self.stage.setCurrentIndex(1)
        sl.addWidget(inner)
        right.addWidget(stage, 1)

        row = QHBoxLayout()
        self.btn_play = QPushButton()
        self.btn_play.setFixedWidth(38)
        self.btn_play.setIcon(icons.icon("play_arrow"))
        self.btn_play.clicked.connect(self._toggle_play)
        row.addWidget(self.btn_play)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.sliderMoved.connect(lambda v: self.player.setPosition(int(v)))
        row.addWidget(self.slider, 1)
        self.lbl_time = QLabel("0:00 / 0:00")
        row.addWidget(self.lbl_time)
        right.addLayout(row)

        self.player.positionChanged.connect(self._on_pos)
        self.player.durationChanged.connect(
            lambda ms: self.slider.setRange(0, max(0, int(ms))))

        meta = QFrame()
        meta.setObjectName("Card")
        ml = QVBoxLayout(meta)
        ml.setContentsMargins(12, 10, 12, 10)
        ml.setSpacing(6)
        self.lbl_meta = QLabel("—")
        self.lbl_meta.setObjectName("Hint")
        self.lbl_meta.setWordWrap(True)
        ml.addWidget(self.lbl_meta)

        rr = QHBoxLayout()
        rr.addWidget(QLabel("只用这一段"))
        self.sp_start = QDoubleSpinBox()
        self.sp_start.setRange(0, 36000)
        self.sp_start.setDecimals(2)
        self.sp_start.setSuffix(" 秒")
        self.sp_start.setFixedWidth(92)
        rr.addWidget(self.sp_start)
        rr.addWidget(QLabel("→"))
        self.sp_end = QDoubleSpinBox()
        self.sp_end.setRange(0, 36000)
        self.sp_end.setDecimals(2)
        self.sp_end.setSuffix(" 秒")
        self.sp_end.setFixedWidth(92)
        rr.addWidget(self.sp_end)
        b_s = QPushButton("起点=当前")
        b_s.clicked.connect(lambda: self._mark(True))
        rr.addWidget(b_s)
        b_e = QPushButton("终点=当前")
        b_e.clicked.connect(lambda: self._mark(False))
        rr.addWidget(b_e)
        b_all = QPushButton("整段")
        b_all.clicked.connect(self._full_range)
        rr.addWidget(b_all)
        rr.addStretch(1)
        ml.addLayout(rr)
        right.addWidget(meta)
        body.addLayout(right, 2)
        outer.addLayout(body, 1)

        foot = QHBoxLayout()
        self.lbl_hint = QLabel("")
        self.lbl_hint.setObjectName("Hint")
        foot.addWidget(self.lbl_hint, 1)
        self.btn_new = QPushButton(" 新建录屏页")
        self.btn_new.setObjectName("Primary")
        self.btn_new.setIcon(icons.icon("add_photo_alternate", "#ffffff"))
        self.btn_new.clicked.connect(lambda: self._accept(True))
        foot.addWidget(self.btn_new)
        self.btn_over = QPushButton(" 插入到当前页")
        self.btn_over.setIcon(icons.icon("videocam"))
        self.btn_over.clicked.connect(lambda: self._accept(False))
        self.btn_over.setVisible(self._allow_overlay)
        foot.addWidget(self.btn_over)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        foot.addWidget(btn_cancel)
        outer.addLayout(foot)

    # ---------------- 数据 ----------------
    def refresh(self):
        self.list.blockSignals(True)
        self.list.clear()
        self._items = {}
        for rec in cliplib.list_clips(self.ed_search.text()):
            it = QListWidgetItem("%s    %s" % (rec.get("title") or "未命名",
                                               cliplib.fmt_seconds(rec.get("seconds"))))
            it.setData(Qt.UserRole, rec["id"])
            p = cliplib.poster_of(rec)
            if p and os.path.isfile(p):
                pm = pixmap_util.scaled(
                    QPixmap(p), 120, 68, self.devicePixelRatioF(), expand=True)
                it.setIcon(QIcon(pm))
            else:
                it.setIcon(icons.icon("videocam", "#9fb3a8"))
            self.list.addItem(it)
            self._items[rec["id"]] = it
        self.list.blockSignals(False)
        if self.list.count():
            self.list.setCurrentRow(0)
        else:
            self._on_select(None)

    def _on_select(self, item):
        self.player.stop()
        if item is None:
            self._rec = None
            self.lbl_meta.setText("素材库里还没有片段。先「录制新片段」，"
                                  "或点上面的「导入视频…」。")
            self.lbl_hint.setText("")
            return
        rec = cliplib.get(item.data(Qt.UserRole))
        self._rec = rec
        if not rec:
            return
        self.player.setSource(QUrl.fromLocalFile(rec["path"]))
        self._show_poster(cliplib.poster_of(rec))
        secs = float(rec.get("seconds") or 0)
        self.sp_start.setRange(0, max(0.1, secs))
        self.sp_end.setRange(0, max(0.1, secs))
        self.sp_start.setValue(0)
        self.sp_end.setValue(secs)
        self.slider.setValue(0)
        bits = [cliplib.fmt_seconds(secs)]
        if rec.get("w"):
            bits.append("%dx%d" % (rec["w"], rec["h"]))
        bits.append(cliplib.fmt_size(rec.get("size")))
        bits.append("带声音" if rec.get("has_audio") else "无声")
        self.lbl_meta.setText(" · ".join(bits))
        use = cliplib.usage_of(rec)
        self.lbl_hint.setText("这段已被 %d 处引用" % len(use) if use
                              else "还没被任何教程用过")

    def _show_poster(self, path):
        pm = QPixmap(path) if path else QPixmap()
        if pm.isNull():
            self.stage.setCurrentIndex(0)
            return
        w = max(320, self.poster_label.width() or self.video.width() or 640)
        h = max(180, self.poster_label.height() or self.video.height() or 360)
        self.poster_label.setPixmap(pixmap_util.scaled(
            pm, w, h, self.devicePixelRatioF()))
        self.stage.setCurrentIndex(1)

    def _toggle_play(self):
        if self._rec is None:
            return
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
            self.btn_play.setIcon(icons.icon("play_arrow"))
        else:
            self.stage.setCurrentIndex(0)
            self.player.play()
            self.btn_play.setIcon(icons.icon("fiber_manual_record", "#2eae6a"))

    def _on_pos(self, ms):
        if not self.slider.isSliderDown():
            self.slider.setValue(int(ms))
        total = self.slider.maximum()
        self.lbl_time.setText("%s / %s"
                              % (QTime(0, 0).addSecs(int(ms / 1000)).toString("m:ss"),
                                 QTime(0, 0).addSecs(int(total / 1000)).toString("m:ss")))

    def _mark(self, start: bool):
        pos = self.player.position() / 1000.0
        if start:
            self.sp_start.setValue(min(pos, max(0.0, self.sp_end.value() - 0.1)))
        else:
            self.sp_end.setValue(max(pos, self.sp_start.value() + 0.1))

    def _full_range(self):
        if self._rec:
            self.sp_start.setValue(0)
            self.sp_end.setValue(float(self._rec.get("seconds") or 0))

    def _import(self):
        from PySide6.QtWidgets import QFileDialog, QMessageBox
        files, _f = QFileDialog.getOpenFileNames(
            self, "导入视频", "", "视频 (*.mp4 *.mov *.mkv *.avi *.webm *.m4v)")
        if not files:
            return
        bad = []
        for p in files:
            if not cliplib.add_file(p, move=False):
                bad.append(os.path.basename(p))
        self.refresh()
        if bad:
            QMessageBox.warning(self, "导入", "这些文件导入失败：\n" + "\n".join(bad))

    def _accept(self, new_page: bool):
        if not self._rec:
            return
        s = float(self.sp_start.value())
        e = float(self.sp_end.value())
        total = float(self._rec.get("seconds") or 0)
        if e <= s + 0.05:
            e = total
        self.result_info = {"rec": self._rec, "start": s, "end": e,
                            "new_page": bool(new_page),
                            "full": (s <= 0.05 and e >= total - 0.1)}
        self.player.stop()
        self.accept()
