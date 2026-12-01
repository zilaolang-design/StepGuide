# -*- coding: utf-8 -*-
"""录屏选项对话框：格式 / 时长 / 声音 / 录哪块屏，一屏问完。

为什么不用一串 QInputDialog：接投屏时"录哪块屏"是必选项，一项一项弹窗既烦
又容易点错顺序；而且选项之间有关联（GIF 没有音轨、时长"不限"时不能填秒数），
放在一个面板里更好讲清楚。
"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFormLayout, QGridLayout, QHBoxLayout, QLabel,
                               QPushButton, QVBoxLayout)

from ..core import storage
from .region_picker import pick_region, pick_window


class RecordOptionsDialog(QDialog):
    """返回 dict：{fmt, secs, audio, monitor}（exec() 为 Accepted 时才有效）。"""

    def __init__(self, parent=None, fmt="mp4", secs=None, audio=True,
                 monitor=0, monitors=None, title="录屏选项",
                 extra_note=""):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(420)
        self._monitors = list(monitors or [])

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(10)

        head = QLabel("录屏设置")
        head.setStyleSheet("font-size:15px;font-weight:600;")
        lay.addWidget(head)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(9)

        # ---- 输出格式 ----
        self.cb_fmt = QComboBox()
        self._fmts = [("MP4（推荐：PPT / HTML 可内嵌播放）", "mp4"),
                      ("GIF（动图）", "gif"),
                      ("MP4 + GIF", "both")]
        for label, _k in self._fmts:
            self.cb_fmt.addItem(label)
        keys = [k for _l, k in self._fmts]
        self.cb_fmt.setCurrentIndex(keys.index(fmt) if fmt in keys else 0)
        form.addRow("输出格式", self.cb_fmt)

        # ---- 录制时长 ----
        self.cb_dur = QComboBox()
        self._durs = [("不限（点「结束」停止）", None), ("5 秒", 5),
                      ("10 秒", 10), ("15 秒", 15), ("30 秒", 30),
                      ("60 秒", 60)]
        for label, _s in self._durs:
            self.cb_dur.addItem(label)
        idx = 0
        for i, (_label, s) in enumerate(self._durs):
            if s == secs:
                idx = i
                break
        self.cb_dur.setCurrentIndex(idx)
        form.addRow("录制时长", self.cb_dur)

        # ---- 声音 ----
        self.ck_audio = QCheckBox("同时录麦克风讲解（视频带声音）")
        self.ck_audio.setChecked(bool(audio))
        form.addRow("声音", self.ck_audio)

        # ---- 录哪块屏 ----
        self.cb_mon = QComboBox()
        if self._monitors:
            for m in self._monitors:
                self.cb_mon.addItem(m["label"], m["index"])
            for i in range(self.cb_mon.count()):
                if self.cb_mon.itemData(i) == monitor:
                    self.cb_mon.setCurrentIndex(i)
                    break
        else:
            self.cb_mon.addItem("全部屏幕（未检测到显示器信息）", 0)
            self.cb_mon.setEnabled(False)
        self.cb_mon.setToolTip("接了投屏 / 扩展屏时，在这里指定只录哪一块屏幕")
        form.addRow("录哪块屏", self.cb_mon)

        # ---- v2.13 录制范围：窗口 / 框选区域（默认沿用全局设置） ----
        self._region = None
        self._region_clear = False
        scope = QHBoxLayout()
        self.cb_scope = QComboBox()
        self._scopes = [("跟随全局设置（默认）", "auto"),
                        ("本次录整块屏幕", "screen"),
                        ("指定窗口…", "window"),
                        ("框选区域…", "region")]
        for label, _k in self._scopes:
            self.cb_scope.addItem(label)
        self.cb_scope.setToolTip("只录一个窗口或一块区域，画面更聚焦、体积更小")
        scope.addWidget(self.cb_scope, 1)
        self.b_scope_clear = QPushButton("恢复全屏")
        self.b_scope_clear.setToolTip("本次强制录整块屏幕，忽略设置里的区域")
        scope.addWidget(self.b_scope_clear)
        form.addRow("录制范围", scope)
        self.lb_scope = QLabel("")
        self.lb_scope.setWordWrap(True)
        self.lb_scope.setStyleSheet("color:#15803d;font-size:12px;")
        form.addRow("", self.lb_scope)
        lay.addLayout(form)

        # ---- v2.13 本次录制增强 ----
        # 初始值来自设置页（所以默认就是「跟随设置」），在这里改动只作用于
        # 这一次录制，绝不写回全局配置；设置页仍是全局默认值的唯一来源。
        try:
            ecfg = storage.load_config() or {}
        except Exception:
            ecfg = {}
        self._enh_defs = [
            ("zoom", "点击自动放大", "clip_zoom"),
            ("smooth", "光标平滑", "clip_cursor_smooth"),
            ("click_fx", "点击特效", "clip_click_fx"),
            ("click_sfx", "点击音效", "clip_click_sfx"),
            ("system_audio", "系统声音", "clip_system_audio"),
            ("detail", "细节保持", "clip_detail"),
        ]
        enh_title = QLabel("本次录制增强")
        enh_title.setStyleSheet("font-size:13px;font-weight:600;")
        lay.addWidget(enh_title)
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        self._enh = {}
        for i, (key, label, cfg_key) in enumerate(self._enh_defs):
            cb = QCheckBox(label)
            cb.setChecked(bool(ecfg.get(cfg_key, False)))
            cb.setToolTip("初始值跟随设置页；这里的改动只对本次录制生效")
            self._enh[key] = cb
            grid.addWidget(cb, i // 3, i % 3)
        lay.addLayout(grid)

        hint = QLabel("接投屏或双屏时选「显示器 N」只录那一块；选「全部屏幕」"
                      "会把所有屏拼成一张（画面会很宽）。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#6b7280;font-size:12px;")
        lay.addWidget(hint)

        if extra_note:
            n = QLabel(extra_note)
            n.setWordWrap(True)
            n.setStyleSheet("color:#6b7280;font-size:12px;")
            lay.addWidget(n)

        row = QHBoxLayout()
        row.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("开始")
        bb.button(QDialogButtonBox.Cancel).setText("取消")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        row.addWidget(bb)
        lay.addLayout(row)

        self.cb_fmt.currentIndexChanged.connect(self._sync_audio)
        self.cb_scope.currentIndexChanged.connect(self._on_scope)
        self.b_scope_clear.clicked.connect(self._clear_scope)

    # ---------------- 内部 ----------------
    def _update_scope_label(self):
        if self._region:
            l, t, w, h = self._region
            self.lb_scope.setText("本次录制区域：%d×%d @ (%d, %d)"
                                  % (w, h, l, t))
        elif self._region_clear:
            self.lb_scope.setText("本次录整块屏幕（忽略设置里的区域）")
        else:
            self.lb_scope.setText("")

    def _on_scope(self, _index=None):
        key = self._scopes[self.cb_scope.currentIndex()][1]
        if key == "auto":
            self._region, self._region_clear = None, False
        elif key == "screen":
            self._region, self._region_clear = None, True
        else:
            # 选项对话框本身是模态且铺在桌面上，会挡住框选覆盖层 / 目标窗口，
            # 所以先藏起来，选完再恢复。
            self.hide()
            try:
                r = pick_window() if key == "window" else pick_region()
            finally:
                self.show()
            if r:
                self._region, self._region_clear = r, False
            else:
                self._region, self._region_clear = None, False
                self.cb_scope.blockSignals(True)
                self.cb_scope.setCurrentIndex(0)
                self.cb_scope.blockSignals(False)
        self._update_scope_label()

    def _clear_scope(self):
        self._region, self._region_clear = None, True
        self.cb_scope.blockSignals(True)
        self.cb_scope.setCurrentIndex(1)
        self.cb_scope.blockSignals(False)
        self._update_scope_label()

    def _sync_audio(self):
        """GIF 没有音轨：选了纯 GIF 就把声音开关灰掉（保留勾选状态）。"""
        fmt = self.fmt()
        gif_only = fmt == "gif"
        self.ck_audio.setEnabled(not gif_only)
        if gif_only:
            self.ck_audio.setToolTip("GIF 动图没有音轨")
        else:
            self.ck_audio.setToolTip("")

    # ---------------- 取值 ----------------
    def fmt(self) -> str:
        return self._fmts[self.cb_fmt.currentIndex()][1]

    def secs(self):
        return self._durs[self.cb_dur.currentIndex()][1]

    def audio(self) -> bool:
        return bool(self.ck_audio.isChecked()) and self.fmt() != "gif"

    def monitor(self) -> int:
        data = self.cb_mon.currentData()
        try:
            return max(0, int(data))
        except Exception:
            return 0

    def region(self):
        """本次录制区域 (l,t,w,h)；None = 跟随设置。"""
        return self._region

    def region_clear(self) -> bool:
        """True = 本次强制录整块屏幕，忽略设置里存的区域。"""
        return bool(self._region_clear)

    def enhance(self) -> dict:
        """本次录制的 v2.13 增强开关（初始值来自设置页，不写回配置）。"""
        return {k: bool(cb.isChecked()) for k, cb in self._enh.items()}

    def values(self) -> dict:
        return {"fmt": self.fmt(), "secs": self.secs(),
                "audio": self.audio(), "monitor": self.monitor(),
                "region": self.region(),
                "region_clear": self.region_clear(),
                "enhance": self.enhance()}

    def exec_values(self):
        """Accepted 返回 dict，取消返回 None。"""
        self._sync_audio()
        self._update_scope_label()
        if self.exec() != QDialog.Accepted:
            return None
        return self.values()
