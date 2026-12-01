# -*- coding: utf-8 -*-
"""录屏页：素材库列表 + 播放预览 + 通用编辑处理（与「截图生成教程」同级）。

左边是库里所有录屏片段（缩略图 + 标题 + 时长 + 体积），右边是播放器与
一排处理工具：截取区间、转 GIF、静音、压缩分辨率、换封面、改名、删除。
所有耗时操作（ffmpeg）都丢到子线程里跑，界面不假死。
"""
import os

from PySide6.QtCore import QSize, Qt, QThread, QTime, QUrl, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDoubleSpinBox, QFileDialog, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMessageBox, QProgressBar, QPushButton, QSlider, QSplitter,
    QStackedLayout, QVBoxLayout, QWidget,
)

from ..core import cliplib, media, storage
from . import icons, pixmap_util, video_player

THUMB_W = 200
THUMB_H = 112
# 「偏大」的判据：每秒超过这么多字节就该压了。
# 均衡档（CRF 27 · 1600 宽 · 12 帧）录界面通常只有 40~70 KB/s；
# 老版本 CRF 10 能到 300 KB/s 以上，所以 160 KB/s 是个安全的警戒线。
BPS_LIMIT = 160 * 1024


class _Worker(QThread):
    """跑一个耗时函数（ffmpeg 转码 / 截取 / GIF），完成后回主线程。"""

    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self):
        try:
            self.done.emit(self._fn())
        except Exception as exc:
            self.failed.emit(str(exc))


class ClipsPage(QWidget):
    """录屏素材库页面。"""

    record_requested = Signal()      # 请求主窗口发起「独立录屏」（窗口要先隐藏）
    edit_requested = Signal(str)     # v2.14：请求剪辑当前片段（参数是视频路径）
    finish_requested = Signal(str)   # v2.14：一键成片（分析→采用→导出）
    message = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rec = None             # 当前选中的片段
        self._items = {}             # id -> QListWidgetItem
        self._worker = None
        self._busy = False
        self._build()
        self._timer_on = False
        try:
            self.refresh()               # 页面建好就有内容（不依赖外部调 refresh）
        except Exception as exc:
            print("[clips] 首次刷新失败:", exc)

    # ================= 界面 =================
    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 18, 24, 16)
        outer.setSpacing(12)

        # ---- 顶部工具行 ----
        top = QHBoxLayout()
        top.setSpacing(8)
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("搜索录屏片段…")
        self.ed_search.setMaximumWidth(360)
        self.ed_search.textChanged.connect(lambda _t: self.refresh())
        top.addWidget(self.ed_search)
        top.addStretch(1)
        self.btn_rec = QPushButton(" 录制新片段")
        self.btn_rec.setObjectName("Primary")
        self.btn_rec.setIcon(icons.icon("fiber_manual_record", "#ffffff"))
        self.btn_rec.clicked.connect(self.record_requested.emit)
        top.addWidget(self.btn_rec)
        btn_import = QPushButton(" 导入视频…")
        btn_import.setIcon(icons.icon("videocam"))
        btn_import.clicked.connect(self._import)
        top.addWidget(btn_import)
        btn_org = QPushButton(" 整理旧片段")
        btn_org.setIcon(icons.icon("library_books"))
        btn_org.setToolTip("把各教程自己的 clips/ 目录里的老录屏收编进素材库")
        btn_org.clicked.connect(self._organize)
        top.addWidget(btn_org)
        btn_dir = QPushButton(" 打开文件夹")
        btn_dir.setIcon(icons.icon("folder"))
        btn_dir.clicked.connect(lambda: os.startfile(cliplib.library_dir()))
        top.addWidget(btn_dir)
        outer.addLayout(top)

        # ---- 左右分栏 ----
        body = QSplitter(Qt.Horizontal)
        body.setChildrenCollapsible(False)

        self.list = QListWidget()
        self.list.setObjectName("GuideList")
        self.list.setViewMode(QListWidget.IconMode)
        self.list.setIconSize(QSize(THUMB_W, THUMB_H))
        self.list.setGridSize(QSize(THUMB_W + 26, THUMB_H + 66))
        self.list.setResizeMode(QListWidget.Adjust)
        self.list.setMovement(QListWidget.Static)
        self.list.setWordWrap(True)
        self.list.setSpacing(6)
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.setToolTip("单击预览 · Shift/Ctrl 多选 · Del 删除")
        self.list.currentItemChanged.connect(lambda cur, _p: self._on_select(cur))
        self.list.setMinimumWidth(240)
        body.addWidget(self.list)

        body.addWidget(self._build_right())
        body.setStretchFactor(0, 1)
        body.setStretchFactor(1, 2)
        body.setSizes([300, 700])
        outer.addWidget(body, 1)

        self.lbl_foot = QLabel("")
        self.lbl_foot.setObjectName("Hint")
        outer.addWidget(self.lbl_foot)

    def _build_right(self):
        panel = QWidget()
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        # ---- 播放器 ----
        holder = QFrame()
        holder.setObjectName("Card")
        hl = QVBoxLayout(holder)
        hl.setContentsMargins(10, 10, 10, 8)
        hl.setSpacing(6)
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setVolume(0.85)
        self.player.setAudioOutput(self.audio)
        stage = QFrame()                 # 深色舞台：没画面时也是黑的，不会闪白
        stage.setObjectName("ClipStage")
        sl = QVBoxLayout(stage)
        sl.setContentsMargins(0, 0, 0, 0)
        self.video = QVideoWidget()
        self.video.setMinimumHeight(240)
        self.video.setAspectRatioMode(Qt.KeepAspectRatio)
        self.player.setVideoOutput(self.video)
        # 没播之前显示封面帧（比黑乎乎一片友好，也能看出选的是哪段）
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
        hl.addWidget(stage, 1)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_play = QPushButton()
        self.btn_play.setFixedWidth(40)
        self.btn_play.setIcon(icons.icon("play_arrow", size=20))
        self.btn_play.setIconSize(QSize(20, 20))
        self.btn_play.clicked.connect(self._toggle_play)
        row.addWidget(self.btn_play)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.sliderMoved.connect(self._seek)
        row.addWidget(self.slider, 1)
        self.lbl_time = QLabel("0:00 / 0:00")
        self.lbl_time.setStyleSheet("font-variant-numeric: tabular-nums;")
        row.addWidget(self.lbl_time)

        # 全屏播放（v2.4）：软件内全屏，不交给系统播放器；双击画面同效
        self.btn_fs = QPushButton()
        self.btn_fs.setFixedWidth(40)
        self.btn_fs.setIcon(icons.icon("fullscreen", size=20))
        self.btn_fs.setIconSize(QSize(20, 20))
        self.btn_fs.setToolTip("全屏播放（F11 或双击画面）")
        self.btn_fs.clicked.connect(self._play_fullscreen)
        row.addWidget(self.btn_fs)
        hl.addLayout(row)
        lay.addWidget(holder)

        # ---- 标题 + 元信息 ----
        info = QFrame()
        info.setObjectName("Card")
        il = QVBoxLayout(info)
        il.setContentsMargins(14, 12, 14, 12)
        il.setSpacing(8)
        tr = QHBoxLayout()
        self.ed_title = QLineEdit()
        self.ed_title.setPlaceholderText("片段名称")
        self.ed_title.editingFinished.connect(self._rename)
        tr.addWidget(QLabel("名称"))
        tr.addWidget(self.ed_title, 1)
        il.addLayout(tr)
        self.lbl_meta = QLabel("—")
        self.lbl_meta.setObjectName("Hint")
        self.lbl_meta.setWordWrap(True)
        il.addWidget(self.lbl_meta)
        lay.addWidget(info)

        # ---- 编辑工具 ----
        tools = QFrame()
        tools.setObjectName("Card")
        tl = QVBoxLayout(tools)
        tl.setContentsMargins(14, 12, 14, 12)
        tl.setSpacing(9)

        cap = QLabel("编辑处理")
        cap.setObjectName("SectionTitle")
        tl.addWidget(cap)

        # 截取
        r1 = QHBoxLayout()
        r1.setSpacing(6)
        r1.addWidget(QLabel("截取"))
        self.sp_start = QDoubleSpinBox()
        self.sp_start.setRange(0, 36000)
        self.sp_start.setDecimals(2)
        self.sp_start.setSuffix(" 秒")
        self.sp_start.setFixedWidth(96)
        r1.addWidget(self.sp_start)
        r1.addWidget(QLabel("→"))
        self.sp_end = QDoubleSpinBox()
        self.sp_end.setRange(0, 36000)
        self.sp_end.setDecimals(2)
        self.sp_end.setSuffix(" 秒")
        self.sp_end.setFixedWidth(96)
        r1.addWidget(self.sp_end)
        b_here = QPushButton("起点=当前位置")
        b_here.clicked.connect(lambda: self._mark_pos(True))
        r1.addWidget(b_here)
        b_here2 = QPushButton("终点=当前位置")
        b_here2.clicked.connect(lambda: self._mark_pos(False))
        r1.addWidget(b_here2)
        b_trim = QPushButton(" 截取为新片段")
        b_trim.setIcon(icons.icon("crop"))
        b_trim.clicked.connect(lambda: self._apply_trim(False))
        r1.addWidget(b_trim)
        b_edit = QPushButton(" 剪辑这一段")
        b_edit.setIcon(icons.icon("slideshow", "#1d8a52"))
        b_edit.setToolTip("跳到「剪辑」页：自动去掉空转/连点/重复操作，再导出成片")
        b_edit.clicked.connect(self._request_edit)
        r1.addWidget(b_edit)
        b_finish = QPushButton(" 一键成片")
        b_finish.setIcon(icons.icon("check", "#1d8a52"))
        b_finish.setToolTip("自动去掉空转/连点/重复操作，直接导出成片到原片旁边"
                            "（xxx_成片.mp4），不覆盖原片")
        b_finish.clicked.connect(self._request_finish)
        r1.addWidget(b_finish)
        r1.addStretch(1)
        tl.addLayout(r1)

        # 处理
        r2 = QHBoxLayout()
        r2.setSpacing(6)
        b_gif = QPushButton(" 生成 GIF")
        b_gif.setIcon(icons.icon("slideshow"))
        b_gif.setToolTip("按上面的截取区间生成 GIF（用于 PPT 自动播放 / 网页）")
        b_gif.clicked.connect(self._to_gif)
        r2.addWidget(b_gif)
        b_mute = QPushButton(" 静音版")
        b_mute.setIcon(icons.icon("line_weight"))
        b_mute.setToolTip("去掉音轨，生成一个新片段")
        b_mute.clicked.connect(self._mute)
        r2.addWidget(b_mute)
        r2.addWidget(QLabel("压缩到"))
        self.cb_width = QComboBox()
        for w in (1920, 1280, 960, 640):
            self.cb_width.addItem("%d 宽" % w, w)
        self.cb_width.setCurrentIndex(1)
        r2.addWidget(self.cb_width)
        b_zip = QPushButton(" 压缩")
        b_zip.setIcon(icons.icon("zoom_in"))
        b_zip.setToolTip("按上面选的宽度重新编码，另存为一个新片段")
        b_zip.clicked.connect(self._compress)
        r2.addWidget(b_zip)
        b_slim = QPushButton(" 一键瘦身")
        b_slim.setIcon(icons.icon("arrow_downward"))
        b_slim.setToolTip(
            "把素材库里所有「按现在的画质档位明显偏大」的片段原地重编码，"
            "体积通常能降到 1/3~1/5（老版本录的片子尤其明显）")
        b_slim.clicked.connect(self._slim_all)
        r2.addWidget(b_slim)
        b_cover = QPushButton(" 换封面")
        b_cover.setIcon(icons.icon("image"))
        b_cover.setToolTip("把当前位置的画面设为封面（列表缩略图 / 静态导出用）")
        b_cover.clicked.connect(self._recover)
        r2.addWidget(b_cover)
        r2.addStretch(1)
        b_del = QPushButton(" 删除片段")
        b_del.setIcon(icons.icon("delete"))
        b_del.clicked.connect(self._delete)
        r2.addWidget(b_del)
        tl.addLayout(r2)

        self.lbl_usage = QLabel("")
        self.lbl_usage.setObjectName("Hint")
        tl.addWidget(self.lbl_usage)

        lay.addWidget(tools)

        # 进度条（跑 ffmpeg 时显示）
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.setFixedHeight(4)
        self.bar.setTextVisible(False)
        self.bar.setVisible(False)
        lay.addWidget(self.bar)
        lay.addStretch(1)
        return panel

    # ================= 列表 =================
    def refresh(self, select_id: str = ""):
        keep = select_id or (self._rec or {}).get("id", "")
        self.list.blockSignals(True)
        self.list.clear()
        self._items = {}
        clips = cliplib.list_clips(self.ed_search.text())
        for rec in clips:
            it = QListWidgetItem()
            it.setData(Qt.UserRole, rec["id"])
            it.setText("%s\n%s · %s" % (rec.get("title") or "未命名片段",
                                        cliplib.fmt_seconds(rec.get("seconds")),
                                        cliplib.fmt_size(rec.get("size"))))
            it.setToolTip(rec.get("file", ""))
            it.setSizeHint(QSize(THUMB_W + 20, THUMB_H + 60))
            it.setIcon(QIcon(self._thumb(rec)))
            self.list.addItem(it)
            self._items[rec["id"]] = it
        self.list.blockSignals(False)

        total = cliplib.total_size()
        self.lbl_foot.setText(
            "共 %d 段录屏 · 占用 %s · 存放于 %s"
            % (len(clips), cliplib.fmt_size(total), cliplib.library_dir()))

        if keep and keep in self._items:
            self.list.setCurrentItem(self._items[keep])
        elif self.list.count():
            self.list.setCurrentRow(0)
        else:
            self._load(None)

    def _thumb(self, rec):
        pm = QPixmap()
        p = cliplib.poster_of(rec)
        dpr = self.devicePixelRatioF()
        if p and pm.load(p):
            return pixmap_util.scaled(pm, THUMB_W, THUMB_H, dpr, expand=True)
        ic = icons.pixmap("videocam", "#9fb3a8", 48)
        canvas = QPixmap(THUMB_W, THUMB_H)
        canvas.fill(Qt.transparent)
        return canvas if ic.isNull() else pixmap_util.scaled(
            ic, THUMB_W, THUMB_H, dpr)

    def _on_select(self, item):
        if item is None:
            self._load(None)
            return
        cid = item.data(Qt.UserRole)
        self._load(cliplib.get(cid))

    # ================= 载入 =================
    def _load(self, rec):
        self._rec = rec
        running = self.player.playbackState() == QMediaPlayer.PlayingState
        self.player.stop()
        if not rec or not rec.get("path"):
            self.ed_title.setText("")
            self.lbl_meta.setText("还没有录屏片段。点右上角「录制新片段」，"
                                  "或用「导入视频…」把已有视频收进素材库。")
            self.lbl_usage.setText("")
            self.slider.setRange(0, 0)
            self.lbl_time.setText("0:00 / 0:00")
            self.btn_play.setEnabled(False)
            return
        self.btn_play.setEnabled(True)
        self._show_poster(cliplib.poster_of(rec))
        self.player.setSource(QUrl.fromLocalFile(rec["path"]))
        self.ed_title.setText(rec.get("title") or "")
        secs = float(rec.get("seconds") or 0)
        self.slider.setRange(0, int(secs * 1000))
        self.slider.setValue(0)
        self.lbl_time.setText("0:00 / %s" % QTime(0, 0).addSecs(int(secs)).toString("m:ss"))
        self.sp_start.setRange(0, max(0.1, secs))
        self.sp_end.setRange(0, max(0.1, secs))
        self.sp_start.setValue(0)
        self.sp_end.setValue(secs)
        bits = [cliplib.fmt_seconds(secs)]
        if rec.get("w"):
            bits.append("%dx%d" % (rec["w"], rec["h"]))
        if rec.get("fps"):
            bits.append("%.0f fps" % rec["fps"])
        bits.append(cliplib.fmt_size(rec.get("size")))
        bits.append("带声音" if rec.get("has_audio") else "无声")
        bits.append("创建于 %s" % (rec.get("created") or "—"))
        self.lbl_meta.setText(" · ".join(bits))

        use = cliplib.usage_of(rec)
        if use:
            names = ["《%s》第 %d 页" % (u[1], u[2]) for u in use[:4]]
            more = "" if len(use) <= 4 else " 等 %d 处" % len(use)
            self.lbl_usage.setText("正在被 %s%s 引用（该片段不会被物理删除前提示）"
                                   % ("、".join(names), more))
        else:
            self.lbl_usage.setText("未被任何教程引用。")
        if running:
            self._toggle_play()

    def _show_poster(self, path):
        """在播放器位置显示封面帧（真的播放时再切回视频画面）。"""
        pm = QPixmap(path) if path else QPixmap()
        if pm.isNull():
            self.stage.setCurrentIndex(0)
            return
        w = max(320, self.poster_label.width() or self.video.width() or 640)
        h = max(180, self.poster_label.height() or self.video.height() or 360)
        self.poster_label.setPixmap(pixmap_util.scaled(
            pm, w, h, self.devicePixelRatioF()))
        self.stage.setCurrentIndex(1)

    # ================= 播放 =================
    def _toggle_play(self):
        if self._rec is None:
            return
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
            self.btn_play.setIcon(icons.icon("play_arrow"))
        else:
            self.stage.setCurrentIndex(0)      # 切到真实画面
            self.player.play()
            self.btn_play.setIcon(icons.icon("fiber_manual_record", "#2eae6a"))
        if not self._timer_on:
            self.player.positionChanged.connect(self._on_pos)
            self.player.durationChanged.connect(self._on_dur)
            self._timer_on = True

    def _play_fullscreen(self):
        """全屏播放当前片段（软件内播放器，从当前位置接着放）。"""
        rec = self._rec or {}
        p = rec.get("path") or ""
        if not p or not os.path.isfile(p):
            return
        pos = int(self.player.position() or 0)
        title = "全屏播放 · %s" % (rec.get("title") or os.path.basename(p))
        self._fs_win = video_player.play_file(
            self, p, title, fullscreen=True, start_ms=pos)

    def mouseDoubleClickEvent(self, e):
        # 双击画面直接全屏（找按钮太慢）
        if self._rec and self._rec.get("path"):
            w = self.childAt(e.pos())
            if w in (self.video, self.poster_label) or (
                    w is not None and self.video.isAncestorOf(w)):
                self._play_fullscreen()
                e.accept()
                return
        super().mouseDoubleClickEvent(e)

    def _on_dur(self, ms):
        if ms > 0:
            self.slider.setRange(0, int(ms))

    def _on_pos(self, ms):
        if not self.slider.isSliderDown():
            self.slider.setValue(int(ms))
        total = self.slider.maximum()
        self.lbl_time.setText("%s / %s"
                              % (QTime(0, 0).addSecs(int(ms / 1000)).toString("m:ss"),
                                 QTime(0, 0).addSecs(int(total / 1000)).toString("m:ss")))

    def _seek(self, ms):
        self.player.setPosition(int(ms))

    def _mark_pos(self, start: bool):
        pos = self.player.position() / 1000.0
        if start:
            self.sp_start.setValue(min(pos, self.sp_end.value() - 0.1))
        else:
            self.sp_end.setValue(max(pos, self.sp_start.value() + 0.1))

    # ================= 任务框架 =================
    def _run_job(self, label, fn, on_done):
        if self._busy:
            self.message.emit("上一个处理还没结束，稍等一下…")
            return
        self._busy = True
        self.bar.setVisible(True)
        self.setEnabled(False)
        self.message.emit(label + " …")

        w = _Worker(fn, self)
        self._worker = w

        def _done(res):
            self._finish_job()
            on_done(res)

        def _fail(msg):
            self._finish_job()
            QMessageBox.warning(self, "处理失败", "%s\n\n%s" % (label, msg))

        w.done.connect(_done)
        w.failed.connect(_fail)
        w.start()

    def _finish_job(self):
        self._busy = False
        self.bar.setVisible(False)
        self.setEnabled(True)
        self._worker = None

    # ================= 各项处理 =================
    def _region(self):
        s = float(self.sp_start.value())
        e = float(self.sp_end.value())
        if e <= s + 0.05:
            return s, float(self._rec.get("seconds") or 0)
        return s, e

    def _apply_trim(self, accurate=True):
        rec = self._rec
        if not rec:
            return
        s, e = self._region()
        src = rec["path"]
        tmp = os.path.join(cliplib.library_dir(), "_trim_tmp.mp4")
        title = "%s（截取 %.1f-%.1fs）" % (rec.get("title") or "片段", s, e)

        def job():
            if not media.trim(src, tmp, s, e, accurate=accurate):
                raise RuntimeError("ffmpeg 截取失败（起点是否超出片段长度？）")
            return cliplib.add_file(tmp, title=title, move=True,
                                    source=rec.get("source") or "")

        def done(new):
            self.refresh(new.get("id", ""))
            self.message.emit("已截取为新片段（%.1f 秒）：%s"
                              % (new.get("seconds", 0), new.get("title")))

        self._run_job("截取片段", job, done)

    def _to_gif(self):
        rec = self._rec
        if not rec:
            return
        s, e = self._region()
        name = "%s（GIF）" % (rec.get("title") or "片段")

        def job():
            gif = cliplib.make_gif(rec, width=960, fps=8, start=s, end=e)
            if not gif:
                raise RuntimeError("GIF 生成失败")
            return gif

        def done(gif):
            self.message.emit("已生成 GIF：%s（%s）"
                              % (os.path.basename(gif),
                                 cliplib.fmt_size(cliplib.size_of(
                                     os.path.join(cliplib.library_dir(), gif)))))
            self.refresh(rec["id"])

        self._run_job("生成 GIF（%s）" % name, job, done)

    def _mute(self):
        rec = self._rec
        if not rec:
            return
        src = rec["path"]
        tmp = os.path.join(cliplib.library_dir(), "_mute_tmp.mp4")
        title = "%s（静音）" % (rec.get("title") or "片段")

        def job():
            if not media.strip_audio(src, tmp):
                raise RuntimeError("去音轨失败")
            return cliplib.add_file(tmp, title=title, move=True)

        self._run_job("生成静音版", job,
                      lambda new: (self.refresh(new.get("id", "")),
                                   self.message.emit("已生成静音版片段")))

    def _compress(self):
        rec = self._rec
        if not rec:
            return
        width = int(self.cb_width.currentData() or 1280)
        src = rec["path"]
        tmp = os.path.join(cliplib.library_dir(), "_zip_tmp.mp4")
        title = "%s（%d 宽）" % ((rec.get("title") or "片段").split("（")[0], width)

        def job():
            if not media.transcode(src, tmp, width=width):
                raise RuntimeError("压缩失败")
            return cliplib.add_file(tmp, title=title, move=True)

        def done(new):
            self.refresh(new.get("id", ""))
            self.message.emit("已压缩为 %d 宽（%s → %s）"
                              % (width, cliplib.fmt_size(rec.get("size")),
                                 cliplib.fmt_size(new.get("size"))))

        self._run_job("压缩到 %d 宽" % width, job, done)

    def _slim_all(self):
        """一键瘦身：把明显偏大的片段按当前画质档位原地重编码。

        为什么要这个按钮：v2.0 之前的录制器用的是 imageio 的 quality 档位，
        换算出来是 CRF 10（近无损），界面录屏动辄每分钟几十 MB。这里把历史
        片段统一按当前档位压一遍，体积通常降到 1/3~1/5，画面肉眼看不出差别。
        """
        recs = cliplib.list_clips()
        if not recs:
            self.message.emit("素材库里还没有片段。")
            return
        q = media.quality_of(storage.load_config())
        target = int(q.get("width") or 0)
        need = []
        for r in recs:
            sec = float(r.get("seconds") or 0.0) or 1.0
            bps = float(r.get("size") or 0) / sec
            too_wide = bool(target and int(r.get("w") or 0) > target + 2)
            too_fat = bps > BPS_LIMIT
            if too_wide or too_fat:
                need.append(r)
        if not need:
            self.message.emit("没有需要瘦身的片段（都已在 %s 档位以内）。" % q["label"])
            return
        cost = sum(int(r.get("size") or 0) for r in need)
        if QMessageBox.question(
                self, "一键瘦身",
                "有 %d 段片段偏大（合计 %s），按「%s」档位重新编码？\n\n"
                "· 目标：%s宽 / CRF %d\n"
                "· 原地替换原文件，封面与教程里的引用都不受影响；\n"
                "· 只有确实变小才替换，绝不把文件变大。"
                % (len(need), cliplib.fmt_size(cost), q["label"],
                   target or "屏幕原尺寸", q["crf"])) != QMessageBox.Yes:
            return

        def job():
            saved, done_n, skipped = 0, 0, 0
            for r in need:
                res = cliplib.shrink(r, max_width=target, crf=q["crf"])
                if res.get("ok"):
                    saved += res["before"] - res["after"]
                    done_n += 1
                else:
                    skipped += 1
            return {"saved": saved, "n": done_n, "skip": skipped}

        def done(res):
            self.refresh()
            if res["n"]:
                self.message.emit("瘦身完成：%d 段，共省下 %s%s"
                                  % (res["n"], cliplib.fmt_size(res["saved"]),
                                     ("，%d 段已是最省" % res["skip"]) if res["skip"] else ""))
            else:
                self.message.emit("这些片段已经是当前档位的最省状态，没有再变小。")

        self._run_job("瘦身 %d 段片段" % len(need), job, done)

    def _recover(self):
        rec = self._rec
        if not rec:
            return
        at = self.player.position() / 1000.0
        src = rec["path"]
        out = os.path.join(cliplib.library_dir(),
                           "%s%s_poster.png" % (cliplib.PREFIX, rec["id"]))
        if media.extract_frame(src, out, at=at, width=1280):
            cliplib.update(rec["id"], poster=os.path.basename(out))
            self.refresh(rec["id"])
            self.message.emit("已把 %0.1f 秒处设为封面" % at)
        else:
            QMessageBox.warning(self, "换封面", "抽帧失败，请换一个时间点再试。")

    def _rename(self):
        rec = self._rec
        if not rec:
            return
        new = (self.ed_title.text() or "").strip()
        if not new or new == (rec.get("title") or ""):
            return
        cliplib.rename(rec["id"], new)
        self.refresh(rec["id"])
        self.message.emit("已重命名为「%s」" % new)

    def _delete(self):
        ids = [it.data(Qt.UserRole) for it in self.list.selectedItems()]
        if not ids:
            return
        recs = [cliplib.get(i) for i in ids]
        recs = [r for r in recs if r]
        used = []
        for r in recs:
            u = cliplib.usage_of(r)
            if u:
                used.append("%s（%d 处引用）" % (r.get("title") or r["file"], len(u)))
        msg = "删除 %d 段录屏？文件会一起从素材库删除。" % len(recs)
        if used:
            msg += "\n\n注意：以下片段正在被教程引用，删除后教程里将没有视频：\n  " + \
                   "\n  ".join(used)
        if QMessageBox.question(self, "删除录屏片段", msg,
                                QMessageBox.Yes | QMessageBox.No) != QMessageBox.Yes:
            return
        n = sum(1 for r in recs if cliplib.remove(r["id"]))
        self.refresh()
        self.message.emit("已删除 %d 段录屏" % n)

    def _import(self):
        files, _f = QFileDialog.getOpenFileNames(
            self, "导入视频到录屏素材库", "",
            "视频 (*.mp4 *.mov *.mkv *.avi *.webm *.m4v *.wmv);;所有文件 (*.*)")
        if not files:
            return
        ok, bad = 0, []
        for p in files:
            rec = cliplib.add_file(p, move=False)
            if rec:
                ok += 1
            else:
                bad.append(os.path.basename(p))
        self.refresh()
        self.message.emit("已导入 %d 个视频%s"
                          % (ok, ("，失败：" + "、".join(bad)) if bad else ""))

    def _organize(self):
        if QMessageBox.question(
                self, "整理旧片段",
                "把各教程自己目录里的历史录屏搬进素材库统一管理？\n\n"
                "· 视频文件会被移动（不是复制），教程里的引用会自动改好；\n"
                "· 之后所有教程都能复用这些片段。",
                QMessageBox.Yes | QMessageBox.No) != QMessageBox.Yes:
            return
        n = cliplib.organize_orphans()
        self.refresh()
        self.message.emit("已收编 %d 段旧录屏进素材库" % n if n
                          else "没有需要收编的旧片段。")

    # ================= 外部调用 =================
    def selected_id(self):
        return (self._rec or {}).get("id", "")

    def _request_edit(self):
        """把当前片段的路径交给主窗口（剪辑页需要真实文件）。"""
        p = (self._rec or {}).get("path") or ""
        if not p or not os.path.isfile(p):
            self.message.emit("先选中一条已录好的片段")
            return
        self.edit_requested.emit(p)

    def _request_finish(self):
        """一键成片：把路径交给主窗口，由剪辑页跑完整条链路。"""
        p = (self._rec or {}).get("path") or ""
        if not p or not os.path.isfile(p):
            self.message.emit("先选中一条已录好的片段")
            return
        self.finish_requested.emit(p)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Delete:
            self._delete()
            return
        super().keyPressEvent(e)
