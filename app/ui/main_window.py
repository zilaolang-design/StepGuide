# -*- coding: utf-8 -*-
"""主窗口（StepShot 风格）：绿色顶栏导航 + 快速开始 / 录屏 / 抓拍库 / 资料库 / 设置。

- 快速开始：新建教程、选择截图模式
- 录屏：与「截图生成教程」同级的独立录屏功能——素材库、编辑处理、定时落盘
- 抓拍库：PixPin 式高级截图（框选/全屏/活动窗口/异形 + 标注 + AI 识别），
  与录制平级的主功能；系统托盘 + 全局快捷键随时可截
- 资料库：搜索、新建教程、按时间分组、行内删除、右键导出
- 设置：常规 / 快捷键（可自定义抓拍/录屏/全局截图键）/ 截图（标记颜色、倒计时）
  / 录屏（落点、鼠标光标、帧率）/ 文字（文本框全局样式）/ 录音 / 存储
"""
import os
import time

from PySide6.QtCore import QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QColorDialog, QComboBox, QDialog,
    QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QRadioButton, QScrollArea, QSpinBox,
    QStackedWidget, QSystemTrayIcon, QVBoxLayout, QWidget,
)
from pynput import keyboard

from ..core import ai, asr, cliplib, cursor, exporters, media, snaplib, speech, storage
from ..core import camera as camera_mod, winregion
from .region_picker import pick_region, pick_window
from ..core.annotate import (DEFAULT_SIZE, DEFAULT_STYLE, DEFAULT_TEXT_STYLE,
                             MARKER_STYLES, SIZE_RANGE, TEXT_FONTS)
from ..core.capture import AUTO, SEMI, CaptureEngine, capture_monitor
from ..core.mask import BarMask
from ..core.recorder import ClipRecorder
from ..core import recorder
from ..core.voice import input_devices
from . import icons
from .clips_page import ClipsPage
from .editor import EXPORT_FILTERS, StepEditor
from .overlay import ClipBar, RecordOverlay
from .snap_overlay import SnapOverlay
from .snap_page import SnapPage

# 顶部导航页索引（改顺序只改这里）
NAV_HOME, NAV_CLIPS, NAV_SNAPS, NAV_LIBRARY, NAV_SETTINGS = 0, 1, 2, 3, 4
# v2.14：剪辑页**追加在最后**，前面五个索引保持不变（老代码/测试都按常量走）
NAV_EDIT = 5
NAV_ITEMS = [("快速开始", "play_circle"), ("录屏", "videocam"),
             ("抓拍库", "crop"), ("资料库", "folder"), ("设置", "settings"),
             ("剪辑", "slideshow")]

SNAP_MODE_LABELS = {"rect": "框选", "full": "全屏", "window": "活动窗口",
                    "lasso": "异形"}
SNAP_AI_LABELS = {"ocr": "识文字", "translate": "翻译", "table": "表格",
                  "formula": "公式"}


# ==================================================================
# 快捷键抓取对话框
# ==================================================================
def key_to_str(key):
    if isinstance(key, keyboard.Key):
        return key.name
    ch = getattr(key, "char", None)
    if ch and ch.strip():
        return ch.lower()
    vk = getattr(key, "vk", None)
    return "vk%d" % vk if vk is not None else None


class HotkeyDialog(QDialog):
    """按下任意键完成设置（Esc 取消）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("修改快捷键")
        self.setMinimumWidth(320)
        self.new_key = None
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("按下新的按键（单个键，如 F9 / S / D）\n按 Esc 取消"))
        self._listener = keyboard.Listener(on_press=self._on_key)
        self._listener.start()
        self._t = QTimer(self)
        self._t.timeout.connect(self._check)
        self._t.start(80)

    def _on_key(self, key):
        self.new_key = key

    def _check(self):
        if self.new_key is not None:
            self._listener.stop()
            self._t.stop()
            if self.new_key == keyboard.Key.esc:
                self.reject()
            else:
                self.accept()

    def closeEvent(self, e):
        self._listener.stop()
        self._t.stop()
        super().closeEvent(e)


class RenameDialog(QDialog):
    def __init__(self, name, category, categories, parent=None):
        super().__init__(parent)
        self.setWindowTitle("重命名教程")
        self.setMinimumWidth(360)
        form = QFormLayout(self)
        self.ed_name = QLineEdit(name)
        self.cb_cat = QComboBox()
        self.cb_cat.setEditable(True)
        self.cb_cat.addItems(categories or ["默认分类"])
        self.cb_cat.setCurrentText(category)
        form.addRow("教程名称", self.ed_name)
        form.addRow("所属分类", self.cb_cat)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)


class ModelDownloadThread(QThread):
    """后台下载中文语音模型（约 42MB），带进度。"""

    tick = Signal(int, int, str)   # (已完成字节, 总字节, 阶段)
    done = Signal(str)
    fail = Signal(str)

    def run(self):
        try:
            path = speech.ensure_model(
                lambda d, t, phase: self.tick.emit(int(d), int(t), phase))
            self.done.emit(path)
        except Exception as exc:
            self.fail.emit(str(exc))


class _AiTestWorker(QThread):
    """后台测 AI 连接（网络请求不能卡界面线程）。"""

    done = Signal(bool, str)

    def run(self):
        ok, msg = ai.test_connection()
        self.done.emit(bool(ok), str(msg))


class _AsrTestWorker(QThread):
    """后台测语音识别接口（发一段静音，只验证地址/Key/模型）。"""

    done = Signal(bool, str)

    def run(self):
        ok, msg = asr.test_connection()
        self.done.emit(bool(ok), str(msg))


class _SnapAiWorker(QThread):
    """后台跑抓拍截图的 AI 识别（网络请求不能卡界面线程）。"""

    done = Signal(str, str, str)   # (kind, snap_id, 结果文本)
    fail = Signal(str, str, str)   # (kind, snap_id, 人话错误)

    def __init__(self, kind: str, sid: str, png_path: str, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.sid = sid
        self.path = png_path

    def run(self):
        try:
            text = ai.chat(ai.snap_ai_messages(self.kind, self.path))
            self.done.emit(self.kind, self.sid, text)
        except Exception as exc:
            self.fail.emit(self.kind, self.sid, str(exc))


class SnapAiResultDialog(QDialog):
    """AI 识别结果：可复制、可另存为文本。"""

    def __init__(self, kind: str, text: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("AI %s结果" % SNAP_AI_LABELS.get(kind, kind))
        self.resize(640, 520)
        lay = QVBoxLayout(self)
        self.ed = QPlainTextEdit()
        self.ed.setPlainText(text)
        self.ed.setReadOnly(True)
        lay.addWidget(self.ed, 1)
        row = QHBoxLayout()
        b_copy = QPushButton(" 复制全部")
        b_copy.clicked.connect(self._copy_all)
        row.addWidget(b_copy)
        row.addStretch(1)
        b_close = QPushButton("关闭")
        b_close.clicked.connect(self.accept)
        row.addWidget(b_close)
        lay.addLayout(row)

    def _copy_all(self):
        QApplication.clipboard().setText(self.ed.toPlainText())
        self.setWindowTitle(self.windowTitle() + "（已复制）")


class GuideListWidget(QListWidget):
    """资料库列表：Shift / Ctrl 多选 + Del 批量删除 + 双击打开。"""

    delete_requested = Signal()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace) and self.selectedItems():
            self.delete_requested.emit()
            return
        super().keyPressEvent(e)


class MainWindow(QMainWindow):
    # 全局截图热键在 pynput 监听线程里触发，经队列信号回主线程再开覆盖层
    snap_hotkey = Signal()

    def __init__(self):
        super().__init__()
        self.setWindowTitle("StepGuide 步骤宝 — 操作教程制作")
        self.resize(1120, 760)
        self.setMinimumSize(960, 660)
        self.cfg = storage.load_config()
        self.snap_overlay = None          # 高级截图覆盖层（用完即弃）
        self._snap_ai_worker = None
        self._snap_listener = None        # 全局截图热键（pynput 常驻）
        self._quitting = False            # 托盘「退出」=真退出；关窗=缩到托盘
        self.engine = CaptureEngine(self)
        self.overlay = RecordOverlay()
        _hk0 = self.cfg.get("hotkeys") or {}
        self.overlay.set_keys(_hk0.get("capture", "f10"),
                              _hk0.get("clip", "f8"),
                              _hk0.get("start_stop", "f9"))
        self.clip_bar = ClipBar()
        # 独立录屏（不依附任何教程）：产物直接落进素材库
        self.rec_lib = ClipRecorder(self)
        self._lib_busy = False
        # 浮动工具条遮盖：截图 / 录屏前先把它们所在的桌面块抓成底片
        self.bar_mask = BarMask().bind(self.overlay, self.clip_bar)
        self.bar_mask.enabled = bool(self.cfg.get("mask_toolbar", True))
        self.engine.mask = self.bar_mask
        self.editors = {}
        self._record_guide = None
        self._continue_editor = None
        self._continue_insert = None
        self._build()
        # 启动即扫描存储位里的历史教程（不用手动刷新）
        try:
            self.refresh_library()
        except Exception as exc:
            print("[library] 扫描失败:", exc)

        self.engine.step_captured.connect(self._on_step)
        self.engine.capture_failed.connect(self._on_capture_failed)
        self.engine.finished.connect(self._on_finished)
        self.engine.clip_state.connect(self._on_clip_state)
        self.engine.clip_tick.connect(
            lambda s: self.clip_bar.set_elapsed(s, self.engine.CLIP_SECONDS))
        self.engine.clip_saved.connect(self._on_clip_saved)
        # 浮动条挪位置 / 变宽变窄 → 重抓一次遮盖底片（延后到当前这帧之后）
        self.overlay.moved.connect(self._mask_refresh_later)
        self.clip_bar.moved.connect(self._mask_refresh_later)
        self.engine.voice_state.connect(self._on_voice_state)
        self.engine.voice_tick.connect(
            lambda s: self.overlay.set_voice_elapsed(s))
        self.engine.voice_saved.connect(self._on_voice_saved)
        self.engine.voice_text.connect(self._on_voice_text)
        self.engine.voice_hint.connect(
            lambda msg: self.statusBar().showMessage(msg, 8000))
        self.clip_bar.stop_requested.connect(self._stop_active_clip)
        self.clip_bar.pause_requested.connect(self._on_clip_bar_pause)
        self.clip_bar.new_project_requested.connect(
            self._on_clip_bar_new_project)
        self.engine.clip.snap_ui_requested.connect(self._on_session_snap_ui)
        self._session_paused = False
        self.rec_lib.tick.connect(lambda s: self.clip_bar.set_elapsed(s, 0))
        self.rec_lib.finished.connect(self._on_lib_clip_done)
        self.rec_lib.failed.connect(self._on_lib_clip_failed)
        # 鼠标移入浮动工具条即暂停录制，移开自动继续
        self.overlay.hover_changed.connect(self._on_toolbar_hover)
        self.clip_bar.hover_changed.connect(self._on_toolbar_hover)
        self.engine.paused_changed.connect(self.overlay.set_paused)
        self.engine.hover_check = self._pointer_over_toolbar
        self.overlay.stop_requested.connect(self.engine.stop)
        self.overlay.capture_requested.connect(self._manual_shot)
        self.overlay.pause_requested.connect(self._toggle_capture_pause)
        self.overlay.new_project_requested.connect(self._capture_new_project)
        self._pending_new_project = None

        # ---- 抓拍库 / 高级截图 / 托盘 / 全局热键 ----
        self.rec_lib.snap_ui_requested.connect(self._on_lib_snap_ui)
        self.clip_bar.snap_requested.connect(self._on_bar_snap)
        self.snap_hotkey.connect(self._on_snap_hotkey)
        self._build_tray()
        self._start_snap_listener()

    # ================= 界面 =================
    def _build(self):
        root = QWidget()
        lay = QVBoxLayout(root)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # ---- 绿色顶栏：Logo + 导航 ----
        bar = QFrame()
        bar.setObjectName("BrandBar")
        bar.setFixedHeight(58)
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(20, 6, 20, 6)
        bl.setSpacing(6)
        logo = QLabel("StepGuide 步骤宝")
        logo.setObjectName("BrandLogo")
        bl.addWidget(logo)
        bl.addSpacing(18)

        self.nav_group = []
        for i, (text, icon_name) in enumerate(NAV_ITEMS):
            b = QPushButton("  " + text)
            b.setObjectName("NavBtn")
            b.setIcon(icons.icon(icon_name, "#1d8a52" if i == 0 else "#ffffff"))
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _c=False, idx=i: self.switch_page(idx))
            self.nav_group.append(b)
            bl.addWidget(b)
        self.nav_group[0].setChecked(True)
        bl.addStretch(1)
        ver = QLabel("v2.14-dev")
        ver.setStyleSheet("color:rgba(255,255,255,.7); font-size:11px;")
        bl.addWidget(ver)
        lay.addWidget(bar)

        # ---- 页面 ----
        self.tabs = QStackedWidget()
        self.tabs.addWidget(self._page_home())      # 0 快速开始
        self.clips_page = ClipsPage()
        self.clips_page.record_requested.connect(self._start_lib_record)
        self.clips_page.message.connect(
            lambda msg: self.statusBar().showMessage(msg, 8000))
        self.tabs.addWidget(self.clips_page)        # 1 录屏
        self.snap_page = SnapPage()
        self.snap_page.message.connect(
            lambda msg: self.statusBar().showMessage(msg, 8000))
        self.snap_page.snap_requested.connect(
            lambda: self._start_snap("rect", "page"))
        self.tabs.addWidget(self.snap_page)         # 2 抓拍库
        self.tabs.addWidget(self._page_library())   # 3 资料库
        self.tabs.addWidget(self._page_settings())  # 4 设置
        from .edit_page import EditPage
        self.edit_page = EditPage()
        self.tabs.addWidget(self.edit_page)         # 5 剪辑（v2.14）
        self.clips_page.edit_requested.connect(self.edit_clip)
        self.clips_page.finish_requested.connect(self.one_click_finish)
        lay.addWidget(self.tabs, 1)

        self.setCentralWidget(root)
        self.statusBar().showMessage("就绪 · 全局快捷键见「设置 → 快捷键」")

    def edit_clip(self, path):
        """打开剪辑页并载入这条录屏（素材库「剪辑这一段」按钮走这里）。"""
        try:
            self.switch_page(NAV_EDIT)
            self.edit_page.load_clip(path)
        except Exception as exc:
            print("[edit] 打开失败:", exc)
            self.statusBar().showMessage("打开剪辑页失败：%s" % exc, 6000)

    def one_click_finish(self, path):
        """一键成片：分析 → 采用提案 → 导出到原片旁边（素材库按钮走这里）。

        刻意**不弹确认框**：这一步本来就是"录完点一下"，多一个"确定吗"就把
        一键变成两键了。原片不会被改，成片另存同名 _成片.mp4，反悔成本是零。
        """
        try:
            self.switch_page(NAV_EDIT)
            res = self.edit_page.one_click(path)
        except Exception as exc:
            print("[finish] 失败:", exc)
            self.statusBar().showMessage("一键成片失败：%s" % exc, 6000)
            return None
        if res.get("ok"):
            self.statusBar().showMessage(
                "一键成片：%s" % res.get("msg", ""), 8000)
        else:
            self.statusBar().showMessage("一键成片没成：%s"
                                         % res.get("msg", ""), 8000)
        return res

    def switch_page(self, idx):
        self.tabs.setCurrentIndex(idx)
        for i, b in enumerate(self.nav_group):
            b.setChecked(i == idx)
            b.setIcon(icons.icon(NAV_ITEMS[i][1],
                                 "#1d8a52" if i == idx else "#ffffff"))
        if idx == NAV_LIBRARY:
            # 每次进入资料库都重新扫一遍存储位，外部新增/删除的教程也能看到
            self.refresh_library()
        elif idx == NAV_CLIPS:
            try:
                self.clips_page.refresh()
            except Exception as exc:
                print("[clips] 刷新失败:", exc)
        elif idx == NAV_SNAPS:
            try:
                self.snap_page.refresh()
            except Exception as exc:
                print("[snaps] 刷新失败:", exc)
        elif idx == NAV_EDIT:
            # 自动关联素材库：没载入任何东西就自动打开库里最新的一条；
            # 已有载入只刷新「录屏资源」下拉框，不重置正在剪的文档。
            try:
                self.edit_page.auto_associate()
            except Exception as exc:
                print("[edit] 自动关联失败:", exc)

    def _save_cfg(self):
        storage.save_config(self.cfg)

    def _on_beep_changed(self):
        self.cfg["beep"] = self.chk_beep.isChecked()
        self._save_cfg()
        self.engine._beep = self.chk_beep.isChecked()   # 立即生效
        if self.chk_beep.isChecked():
            from ..core import sound
            sound.click()

    def _sync_home_hints(self):
        """进入首页时刷新快捷键提示。"""
        hk = self.cfg.get("hotkeys", {})
        if hasattr(self, "lbl_hk_hint"):
            self.lbl_hk_hint.setText(
                "录制中：%s 抓拍一步 · %s 录屏（再按停止）· %s 结束并生成教程"
                % (hk.get("capture", "F10").upper(),
                   hk.get("clip", "F8").upper(),
                   hk.get("start_stop", "F9").upper()))

    # ---------------- 快速开始 ----------------
    def _page_home(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(40, 34, 40, 26)

        title = QLabel("你做一遍操作，StepGuide 自动写成教程")
        title.setObjectName("HeroTitle")
        title.setAlignment(Qt.AlignCenter)
        outer.addWidget(title)
        rule = QFrame()
        rule.setObjectName("HeroRule")
        outer.addSpacing(10)
        outer.addWidget(rule)
        outer.addSpacing(26)

        card = QFrame()
        card.setObjectName("Card")
        card.setMaximumWidth(680)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(28, 24, 28, 26)
        cl.setSpacing(14)
        hdr = QLabel("新建教程")
        hdr.setObjectName("SectionTitle")
        cl.addWidget(hdr)

        form = QFormLayout()
        form.setSpacing(10)
        self.ed_name = QLineEdit()
        self.ed_name.setPlaceholderText("例如：Cast-Designer 压铸方案设计全流程")
        self.cb_cat = QComboBox()
        self.cb_cat.setEditable(True)
        cats = storage.Guide.categories() or ["默认分类"]
        self.cb_cat.addItems(cats)
        self.cb_cat.setCurrentText(cats[0] if cats else "默认分类")
        form.addRow("教程名称", self.ed_name)
        form.addRow("所属分类", self.cb_cat)
        cl.addLayout(form)

        mode_box = QVBoxLayout()
        mode_box.setSpacing(4)
        mode_box.addWidget(QLabel("截图模式"))
        self.rb_auto = QRadioButton("全自动 —— 每次鼠标点击都自动截图一步")
        self.rb_semi = QRadioButton("半自动 —— 只按 抓拍键 才截图（节奏自己掌控）")
        self.rb_auto.setChecked(True)
        mode_box.addWidget(self.rb_auto)
        mode_box.addWidget(self.rb_semi)
        cl.addLayout(mode_box)

        self.chk_voice_home = QCheckBox(
            "同时录音 —— 边操作边讲解，录完自动转成文字填到说明栏")
        self.chk_voice_home.setChecked(bool(self.cfg.get("record_voice", True)))
        self.chk_voice_home.stateChanged.connect(self._on_voice_toggle)
        cl.addWidget(self.chk_voice_home)

        self.chk_clip_home = QCheckBox(
            "同时录屏（本步录屏模式）—— 边录边自动截步骤，使用详细功能里的稳定流程")
        self.chk_clip_home.setChecked(bool(self.cfg.get("record_clip", False)))
        self.chk_clip_home.stateChanged.connect(self._on_record_clip_toggle)
        cl.addWidget(self.chk_clip_home)

        hk = self.cfg.get("hotkeys", {})
        self.lbl_hk_hint = QLabel(
            "录制中：%s 抓拍一步 · %s 录屏（再按停止）· %s 结束并生成教程"
            % (hk.get("capture", "F10").upper(),
               hk.get("clip", "F8").upper(),
               hk.get("start_stop", "F9").upper()))
        self.lbl_hk_hint.setObjectName("Hint")
        self.lbl_hk_hint.setWordWrap(True)
        cl.addWidget(self.lbl_hk_hint)

        self.btn_start = QPushButton("开始录制")
        self.btn_start.setObjectName("Primary")
        self.btn_start.setMinimumHeight(52)
        self.btn_start.clicked.connect(self._start_recording)
        cl.addWidget(self.btn_start, 0, Qt.AlignHCenter)

        self.btn_home_snap = QPushButton("截图并保存")
        self.btn_home_snap.setMinimumHeight(36)
        self.btn_home_snap.setCursor(Qt.PointingHandCursor)
        self.btn_home_snap.setToolTip("打开截图：框选后可标注，并保存进抓拍库或另存为图片")
        self.btn_home_snap.clicked.connect(
            lambda: self._start_snap(str(self.cfg.get("snap_mode") or "rect"), "home"))
        cl.addWidget(self.btn_home_snap, 0, Qt.AlignHCenter)
        snap_key = str((self.cfg.get("hotkeys") or {}).get("snap", "f1") or "f1").upper()
        self.lbl_snap_hint = QLabel(
            "单独截图：点「截图并保存」，或按 %s。截图保存在「抓拍库」。" % snap_key)
        self.lbl_snap_hint.setObjectName("Hint")
        self.lbl_snap_hint.setWordWrap(True)
        self.lbl_snap_hint.setAlignment(Qt.AlignCenter)
        cl.addWidget(self.lbl_snap_hint)

        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(card)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(1)

        tip = QLabel("教程保存在：%s（可在「设置 → 存储」修改）" % storage.data_root())
        tip.setObjectName("Hint")
        tip.setAlignment(Qt.AlignCenter)
        self.lbl_data_tip = tip
        outer.addWidget(tip)
        return page

    # ---------------- 资料库 ----------------
    def _page_library(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(24, 18, 24, 16)
        lay.setSpacing(12)

        top = QHBoxLayout()
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("搜索教程…")
        self.ed_search.setMaximumWidth(420)
        self.ed_search.textChanged.connect(self.refresh_library)
        top.addWidget(self.ed_search)
        top.addStretch(1)
        btn_new = QPushButton(" 新建教程")
        btn_new.setObjectName("Primary")
        btn_new.setIcon(icons.icon("photo_camera", "#ffffff"))
        btn_new.clicked.connect(self._create_guide)
        top.addWidget(btn_new)
        btn_open = QPushButton(" 打开文件夹…")
        btn_open.setIcon(icons.icon("folder"))
        btn_open.clicked.connect(lambda: QDesktopServices.openUrl(
            QUrl.fromLocalFile(storage.data_root())))
        top.addWidget(btn_open)
        lay.addLayout(top)

        body = QHBoxLayout()
        body.setSpacing(12)

        self.cat_list = QListWidget()
        self.cat_list.setFixedWidth(180)
        self.cat_list.setObjectName("SettingsNav")
        self.cat_list.currentRowChanged.connect(lambda _r: self.refresh_library())
        body.addWidget(self.cat_list)

        self.guide_list = GuideListWidget()
        self.guide_list.setObjectName("GuideList")
        self.guide_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.guide_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.guide_list.setToolTip("双击打开教程 · Shift / Ctrl 多选 · Del 批量删除 · 右键更多")
        self.guide_list.customContextMenuRequested.connect(self._guide_menu)
        self.guide_list.itemDoubleClicked.connect(self._guide_activated)
        self.guide_list.delete_requested.connect(self._delete_selected_guides)
        body.addWidget(self.guide_list, 1)
        lay.addLayout(body, 1)

        hint = QLabel("双击打开教程 · Shift / Ctrl 多选后右键或 Del 批量删除 · 右键可重命名 / 导出")
        hint.setObjectName("Hint")
        lay.addWidget(hint)
        return page

    # ---------------- 设置 ----------------
    def _page_settings(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(24, 18, 24, 16)
        outer.setSpacing(10)

        body = QHBoxLayout()
        body.setSpacing(14)

        self.settings_nav = QListWidget()
        self.settings_nav.setObjectName("SettingsNav")
        self.settings_nav.setFixedWidth(170)
        for name in ("常规", "快捷键", "截图", "录屏", "AI 助手", "文字", "录音", "存储"):
            self.settings_nav.addItem(name)
        body.addWidget(self.settings_nav)

        self.settings_stack = QStackedWidget()
        self.settings_stack.addWidget(self._scroll_page(self._set_general()))
        self.settings_stack.addWidget(self._scroll_page(self._set_hotkeys()))
        self.settings_stack.addWidget(self._scroll_page(self._set_capture()))
        self.settings_stack.addWidget(self._scroll_page(self._set_record()))
        self.settings_stack.addWidget(self._scroll_page(self._set_ai()))
        self.settings_stack.addWidget(self._scroll_page(self._set_text()))
        self.settings_stack.addWidget(self._scroll_page(self._set_voice()))
        self.settings_stack.addWidget(self._scroll_page(self._set_storage()))
        body.addWidget(self.settings_stack, 1)
        self.settings_nav.currentRowChanged.connect(
            lambda i: self.settings_stack.setCurrentIndex(i))
        self.settings_nav.setCurrentRow(0)

        outer.addLayout(body, 1)
        return page

    def _scroll_page(self, w):
        """把设置页放进滚动区。

        QStackedWidget 会把页强行塞进自己的大小：页面内容一旦比窗口高，
        布局就把控件往 minimumSizeHint 压——QComboBox 会被压成 21px 高
        （自身提示 35px），文字上下全裁掉。套一层滚动区后页面永远够高，
        窗口不够高就出滚动条，控件尺寸再也不会被动过。
        """
        sa = QScrollArea()
        sa.setObjectName("SettingsScroll")
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.NoFrame)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        sa.setWidget(w)
        return sa

    def _set_general(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 10, 20, 10)
        lay.setSpacing(14)
        t = QLabel("常规")
        t.setObjectName("SettingsTitle")
        lay.addWidget(t)
        ver = QLabel("StepGuide 步骤宝 v2.14 · 本机离线运行，不联网、不上传任何数据")
        ver.setObjectName("Hint")
        lay.addWidget(ver)
        self.chk_beep = QCheckBox("截图 / 抓拍时播放提示音")
        self.chk_beep.setChecked(bool(self.cfg.get("beep", True)))
        self.chk_beep.stateChanged.connect(self._on_beep_changed)
        lay.addWidget(self.chk_beep)
        self.chk_min_tray = QCheckBox(
            "关闭窗口时最小化到系统托盘（托盘右键 → 退出才真正退出）")
        self.chk_min_tray.setChecked(bool(self.cfg.get("min_to_tray", True)))
        self.chk_min_tray.stateChanged.connect(self._on_min_tray_changed)
        lay.addWidget(self.chk_min_tray)
        tray_hint = QLabel("托盘图标：左键显示主窗口，右键可直接「截图」（框选 / 活动窗口 / "
                           "异形 / 全屏）——不用把主窗口翻出来。")
        tray_hint.setObjectName("Hint")
        tray_hint.setWordWrap(True)
        lay.addWidget(tray_hint)
        lay.addStretch(1)
        return w

    def _on_min_tray_changed(self, _state=None):
        self.cfg["min_to_tray"] = bool(self.chk_min_tray.isChecked())
        self._save_cfg()

    def _set_hotkeys(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 10, 20, 10)
        lay.setSpacing(12)
        t = QLabel("快捷键")
        t.setObjectName("SettingsTitle")
        lay.addWidget(t)
        hint = QLabel("录制开始时生效；支持 F1~F12、字母、数字等单个按键")
        hint.setObjectName("Hint")
        lay.addWidget(hint)

        hk = self.cfg.setdefault("hotkeys", {})
        hk.setdefault("start_stop", "f9")
        hk.setdefault("capture", "f10")
        hk.setdefault("clip", "f8")
        hk.setdefault("clip_snap", "f7")
        hk.setdefault("snap", "f1")
        self._hk_labels = {}
        rows = [("start_stop", "开始 / 结束录制"),
                ("capture", "抓拍一步"),
                ("clip", "录屏片段（开始/停止）"),
                ("clip_snap", "录屏中抓拍成新步骤"),
                ("snap", "全局截图（任意时候，不录也能按）")]
        for key, label in rows:
            r = QHBoxLayout()
            r.addWidget(QLabel(label))
            r.addStretch(1)
            cur = QLabel(hk[key].upper())
            cur.setStyleSheet("background:#20242a; color:#fff; border-radius:6px;"
                              "padding:4px 14px; font-family:Consolas,monospace;")
            self._hk_labels[key] = cur
            r.addWidget(cur)
            b = QPushButton("修改")
            b.clicked.connect(lambda _c=False, k=key: self._change_hotkey(k))
            r.addWidget(b)
            lay.addLayout(r)
        self.lbl_hk_conflict = QLabel("")
        self.lbl_hk_conflict.setObjectName("Hint")
        self.lbl_hk_conflict.setWordWrap(True)
        lay.addWidget(self.lbl_hk_conflict)
        self._refresh_hotkey_conflict()
        lay.addStretch(1)
        return w

    def _hotkey_conflicts(self):
        """返回互相占用同一个键的快捷键说明；没有冲突返回空串。"""
        labels = {
            "start_stop": "开始 / 结束录制",
            "capture": "抓拍一步",
            "clip": "录屏片段",
            "clip_snap": "录屏中抓拍成新步骤",
            "snap": "全局截图",
        }
        hk = self.cfg.get("hotkeys") or {}
        groups = {}
        for key, label in labels.items():
            name = str(hk.get(key, "") or "").strip().lower()
            if not name:
                continue
            groups.setdefault(name, []).append(label)
        parts = []
        for name, names in groups.items():
            if len(names) > 1:
                parts.append("%s 同时用于：%s" % (name.upper(), "、".join(names)))
        if not parts:
            return ""
        return "快捷键冲突：" + "；".join(parts) + "。同一个键会触发多个动作，建议改成不同的键。"

    def _refresh_hotkey_conflict(self):
        lbl = getattr(self, "lbl_hk_conflict", None)
        if lbl is None:
            return
        msg = self._hotkey_conflicts()
        lbl.setText(msg)
        lbl.setVisible(bool(msg))

    def _change_hotkey(self, key):
        dlg = HotkeyDialog(self)
        if dlg.exec() == QDialog.Accepted and dlg.new_key is not None:
            s = key_to_str(dlg.new_key)
            if s:
                self.cfg.setdefault("hotkeys", {})[key] = s
                self._save_cfg()
                self._hk_labels[key].setText(s.upper())
                self._sync_home_hints()
                hk = self.cfg.get("hotkeys") or {}
                self.overlay.set_keys(hk.get("capture", "f10"),
                                      hk.get("clip", "f8"),
                                      hk.get("start_stop", "f9"))
                if key == "snap":
                    self._start_snap_listener()   # 全局截图键立即换键
                self._refresh_hotkey_conflict()
                conflict = self._hotkey_conflicts()
                if conflict:
                    QMessageBox.warning(self, "快捷键冲突", conflict)

    def _set_capture(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 10, 20, 10)
        lay.setSpacing(12)
        t = QLabel("截图")
        t.setObjectName("SettingsTitle")
        lay.addWidget(t)

        # ---- 截哪块屏（多屏 / 投屏） ----
        r0 = QHBoxLayout()
        r0.addWidget(QLabel("截哪块屏"))
        r0.addStretch(1)
        self.cb_cap_mon = QComboBox()
        self._fill_monitor_combo(self.cb_cap_mon, cap=True)
        self.cb_cap_mon.currentIndexChanged.connect(self._on_cap_monitor_cfg)
        self.cb_cap_mon.setMinimumWidth(280)
        r0.addWidget(self.cb_cap_mon)
        self.btn_cap_mon_refresh = QPushButton("重新检测")
        self.btn_cap_mon_refresh.setToolTip("刚插上投屏/拔掉外接屏后点一下，刷新可选屏幕列表")
        self.btn_cap_mon_refresh.clicked.connect(
            lambda: self._fill_monitor_combo(self.cb_cap_mon, cap=True))
        r0.addWidget(self.btn_cap_mon_refresh)
        lay.addLayout(r0)
        cap_mon_hint = QLabel("接了投屏或双屏时，点抓拍只截选中的那一块；"
                              "「跟随录屏设置」则与设置 → 录屏的「录哪块屏」保持一致。")
        cap_mon_hint.setObjectName("Hint")
        cap_mon_hint.setWordWrap(True)
        lay.addWidget(cap_mon_hint)

        # ---- 硬件加速 3D 视口白屏补救 ----
        r_gpu = QHBoxLayout()
        r_gpu.addWidget(QLabel("3D / CAD 画面补救"))
        r_gpu.addStretch(1)
        self.cb_gpu_fix = QComboBox()
        for val, label in (("auto", "自动（默认 · 发现白屏才读 GPU 画面）"),
                           ("always", "总是读取 GPU 画面（auto 漏检时选）"),
                           ("off", "关闭（只用原抓屏）")):
            self.cb_gpu_fix.addItem(label, val)
        cur = str(self.cfg.get("gpu_capture_fix", "auto"))
        if cur not in ("auto", "always", "off"):
            cur = "off" if cur.lower() == "false" else "auto"
        self.cb_gpu_fix.setCurrentIndex(
            max(0, self.cb_gpu_fix.findData(cur)))
        self.cb_gpu_fix.currentIndexChanged.connect(self._on_gpu_fix_changed)
        self.cb_gpu_fix.setMinimumWidth(280)
        r_gpu.addWidget(self.cb_gpu_fix)
        lay.addLayout(r_gpu)
        gpu_hint = QLabel("有些 OpenGL / DirectX 的 3D 软件（如 CAST-Designer）"
                          "用系统 BitBlt 抓屏会变成纯白；自动模式会改用 DXGI 读取 "
                          "GPU 合成画面，不触发窗口重绘、不会闪屏。普通软件不受影响。")
        gpu_hint.setObjectName("Hint")
        gpu_hint.setWordWrap(True)
        lay.addWidget(gpu_hint)

        # ---- 同页合并 ----
        self.chk_merge = QCheckBox("窗口内容没变化时，不新增页面——只把这次点击记到当前页面上")
        self.chk_merge.setChecked(bool(self.cfg.get("merge_same_page", True)))
        self.chk_merge.stateChanged.connect(self._on_merge_changed)
        lay.addWidget(self.chk_merge)

        rl = QHBoxLayout()
        rl.addWidget(QLabel("变化判定灵敏度"))
        rl.addStretch(1)
        self.cb_level = QComboBox()
        for key, label in (("low", "低 —— 变化明显才算翻页（合并更多）"),
                           ("mid", "标准 —— 推荐"),
                           ("high", "高 —— 轻微变化就算翻页（合并更少）")):
            self.cb_level.addItem(label, key)
        cur = self.cfg.get("merge_level", "mid")
        self.cb_level.setCurrentIndex(max(0, self.cb_level.findData(cur)))
        self.cb_level.currentIndexChanged.connect(self._on_level_changed)
        self.cb_level.setMinimumWidth(280)
        rl.addWidget(self.cb_level)
        lay.addLayout(rl)

        # ---- 鼠标标识图形 ----
        r1 = QHBoxLayout()
        r1.addWidget(QLabel("鼠标标识图形"))
        r1.addStretch(1)
        self.cb_mstyle = QComboBox()
        for key, label in MARKER_STYLES:
            self.cb_mstyle.addItem(label, key)
        cur = self.cfg.get("marker_style", DEFAULT_STYLE)
        self.cb_mstyle.setCurrentIndex(max(0, self.cb_mstyle.findData(cur)))
        self.cb_mstyle.currentIndexChanged.connect(self._on_mstyle_changed)
        self.cb_mstyle.setMinimumWidth(180)
        r1.addWidget(self.cb_mstyle)
        self.btn_mimg = QPushButton("选择图片…")
        self.btn_mimg.clicked.connect(self._pick_marker_image)
        r1.addWidget(self.btn_mimg)
        lay.addLayout(r1)

        r2 = QHBoxLayout()
        r2.addWidget(QLabel("标记大小"))
        r2.addStretch(1)
        self.sp_msize = QSpinBox()
        self.sp_msize.setRange(SIZE_RANGE[0], SIZE_RANGE[1])
        self.sp_msize.setValue(int(self.cfg.get("marker_size", DEFAULT_SIZE)))
        self.sp_msize.valueChanged.connect(self._on_msize_changed)
        r2.addWidget(self.sp_msize)
        r2.addWidget(QLabel("px"))
        lay.addLayout(r2)

        r3 = QHBoxLayout()
        r3.addWidget(QLabel("标识颜色"))
        r3.addStretch(1)
        self.btn_marker = QPushButton()
        self.btn_marker.setFixedSize(64, 28)
        mc = self.cfg.get("marker_color", "#e74c3c")
        self.btn_marker.setStyleSheet(
            "background:%s; border:1px solid #cfd8d2; border-radius:6px;" % mc)
        self.btn_marker.clicked.connect(self._pick_marker)
        r3.addWidget(self.btn_marker)
        lay.addLayout(r3)

        # ---- 预览 ----
        self.lbl_mpreview = QLabel()
        self.lbl_mpreview.setObjectName("MarkerPreview")
        self.lbl_mpreview.setFixedHeight(112)
        self.lbl_mpreview.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.lbl_mpreview)
        self.lbl_mhint = QLabel()
        self.lbl_mhint.setObjectName("Hint")
        self.lbl_mhint.setWordWrap(True)
        lay.addWidget(self.lbl_mhint)

        r4 = QHBoxLayout()
        r4.addWidget(QLabel("补拍 / 录屏前倒计时（秒）"))
        r4.addStretch(1)
        self.sp_cd = QSpinBox()
        self.sp_cd.setRange(0, 10)
        self.sp_cd.setValue(int(self.cfg.get("countdown", 3)))
        self.sp_cd.valueChanged.connect(self._cd_changed)
        r4.addWidget(self.sp_cd)
        lay.addLayout(r4)

        note = QLabel("画面没变化的连续点击会合并到同一页，并按点击先后编号；"
                      "换页（打开菜单、切换窗口等）才会新增截图。")
        note.setObjectName("Hint")
        note.setWordWrap(True)
        lay.addWidget(note)

        # ---- 浮动工具条：不要进画面 ----
        self.chk_mask = QCheckBox("截图 / 录屏时把浮动工具条从画面里抹掉")
        self.chk_mask.setChecked(bool(self.cfg.get("mask_toolbar", True)))
        self.chk_mask.stateChanged.connect(self._on_mask_changed)
        lay.addWidget(self.chk_mask)
        mhint = QLabel("先把工具条盖住的那块桌面抓成「底片」，之后每一帧都用底片盖回去；"
                       "系统支持时还会额外用「从屏幕捕获中排除」让它根本不入镜。"
                       "工具条挪位置或变宽后会重新抓一次底片。")
        mhint.setObjectName("Hint")
        mhint.setWordWrap(True)
        lay.addWidget(mhint)

        # ---- 录屏分辨率 ----
        r5 = QHBoxLayout()
        r5.addWidget(QLabel("录屏分辨率"))
        r5.addStretch(1)
        self.cb_clipsize = QComboBox()
        for val, label in ((-1, "跟随画质档位 —— 推荐"),
                           (1920, "1920 宽 —— 1080p"),
                           (1600, "1600 宽 —— 省空间"),
                           (1280, "1280 宽 —— 最省空间")):
            self.cb_clipsize.addItem(label, val)
        curw = int(self.cfg.get("clip_max_width", -1))
        self.cb_clipsize.setCurrentIndex(max(0, self.cb_clipsize.findData(curw)))
        self.cb_clipsize.currentIndexChanged.connect(self._on_clipsize_changed)
        self.cb_clipsize.setMinimumWidth(280)
        r5.addWidget(self.cb_clipsize)
        lay.addLayout(r5)
        shint = QLabel("默认跟随「录屏画质」档位（均衡=1600 宽）。只有想单独指定编码宽度"
                       "时才在这里改——改了就按这里的来。GIF 固定 960 宽生成。")
        shint.setObjectName("Hint")
        shint.setWordWrap(True)
        lay.addWidget(shint)

        # ---- 导出图片质量 ----
        r6 = QHBoxLayout()
        r6.addWidget(QLabel("导出图片压缩"))
        r6.addStretch(1)
        self.cb_expq = QComboBox()
        for val, label in ((90, "智能压缩 —— 推荐（每页 PNG/JPEG 取更小，最多省 4/5）"),
                           (80, "强力压缩 —— 更小（照片类画面省更多）"),
                           (0, "无损 PNG —— 体积最大，放大到 400% 也不损")):
            self.cb_expq.addItem(label, val)
        curq = int(self.cfg.get("export_jpeg_quality", 90) or 0)
        self.cb_expq.setCurrentIndex(max(0, self.cb_expq.findData(curq)))
        self.cb_expq.currentIndexChanged.connect(self._on_expq_changed)
        self.cb_expq.setMinimumWidth(360)
        r6.addWidget(self.cb_expq)
        lay.addLayout(r6)
        qhint = QLabel("影响 PPT / PDF / HTML 导出里页面截图的编码方式："
                       "纯界面截图自动用 PNG，3D 视图/照片类自动用 JPEG，逐页取更小的；"
                       "教程里的原始截图始终无损保存，随时可以重新导出。")
        qhint.setObjectName("Hint")
        qhint.setWordWrap(True)
        lay.addWidget(qhint)

        lay.addStretch(1)
        self._refresh_marker_preview()
        return w

    # ---------------- 录屏设置 ----------------
    def _set_record(self):
        """设置 → 录屏：视频落在哪儿、画面里要不要光标、帧率。"""
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 4, 12, 8)
        lay.setSpacing(10)

        t = QLabel("录屏片段")
        t.setStyleSheet("font-size:15px; font-weight:700;")
        lay.addWidget(t)
        tip = QLabel("录制出来的一段操作动画（MP4 / GIF），可以单独占一页画布，"
                     "也可以叠在截图页上做小窗演示。")
        tip.setObjectName("Hint")
        tip.setWordWrap(True)
        lay.addWidget(tip)

        lay.addWidget(QLabel("录完之后放在哪里"))
        self.cb_clip_where = QComboBox()
        for val, label in ((True, "单独新建一个画布页 —— 视频铺满整页（推荐）"),
                           (False, "叠在最近一页截图上 —— 右下角小窗")):
            self.cb_clip_where.addItem(label, val)
        self.cb_clip_where.setCurrentIndex(
            0 if bool(self.cfg.get("clip_new_page", True)) else 1)
        self.cb_clip_where.currentIndexChanged.connect(self._on_clip_where_changed)
        self.cb_clip_where.setMinimumWidth(420)
        lay.addWidget(self.cb_clip_where)

        self.chk_clip_cursor = QCheckBox("画面里画出鼠标光标和点击高亮")
        self.chk_clip_cursor.setChecked(bool(self.cfg.get("clip_cursor", True)))
        self.chk_clip_cursor.stateChanged.connect(self._on_clip_cursor_changed)
        lay.addWidget(self.chk_clip_cursor)
        chint = QLabel("系统抓屏本身不含光标，这里在每一帧按光标的真实位置画一个箭头，"
                       "点击处还会扩散一圈高亮——别人看动画就能跟上你在点哪儿。")
        chint.setObjectName("Hint")
        chint.setWordWrap(True)
        lay.addWidget(chint)

        r = QHBoxLayout()
        r.addWidget(QLabel("光标大小"))
        r.addStretch(1)
        self.cb_cursor_sz = QComboBox()
        for val, label in ((20, "小（20 px）"), (28, "中（28 px） —— 默认"),
                           (36, "大（36 px）")):
            self.cb_cursor_sz.addItem(label, val)
        self.cb_cursor_sz.setCurrentIndex(max(0, self.cb_cursor_sz.findData(
            int(self.cfg.get("clip_cursor_size", 28) or 28))))
        self.cb_cursor_sz.currentIndexChanged.connect(self._on_cursor_size_cfg)
        self.cb_cursor_sz.setMinimumWidth(220)
        r.addWidget(self.cb_cursor_sz)
        lay.addLayout(r)

        # ---- 鼠标高亮色斑：录屏时在光标位置盖一层柔光，讲解更醒目 ----
        self.chk_spot = QCheckBox("鼠标位置加半透明色斑（远看也找得到光标）")
        self.chk_spot.setChecked(bool(self.cfg.get("clip_spot", True)))
        self.chk_spot.stateChanged.connect(self._on_spot_cfg)
        lay.addWidget(self.chk_spot)

        rs = QHBoxLayout()
        rs.addWidget(QLabel("色斑"))
        self.btn_spot_color = QPushButton("颜色…")
        self.btn_spot_color.setCursor(Qt.PointingHandCursor)
        self.btn_spot_color.clicked.connect(self._pick_spot_color)
        rs.addWidget(self.btn_spot_color)
        rs.addSpacing(10)
        rs.addWidget(QLabel("直径"))
        self.sp_spot_size = QSpinBox()
        # 范围和核心渲染层共用 cursor.MIN/MAX_SPOT_SIZE：以前这里写死 60，
        # 输 20px 会被 Qt 直接弹回 60，看着就像「调小无效」。
        self.sp_spot_size.setRange(cursor.MIN_SPOT_SIZE,
                                   cursor.MAX_SPOT_SIZE)
        self.sp_spot_size.setSingleStep(5)
        self.sp_spot_size.setSuffix(" px")
        self.sp_spot_size.setValue(cursor.clamp_spot_size(
            self.cfg.get("clip_spot_size", 150) or 150))
        self.sp_spot_size.valueChanged.connect(self._on_spot_cfg)
        self.sp_spot_size.setFixedHeight(30)
        rs.addWidget(self.sp_spot_size)
        rs.addSpacing(10)
        rs.addWidget(QLabel("浓淡"))
        self.sp_spot_alpha = QSpinBox()
        self.sp_spot_alpha.setRange(6, 65)
        self.sp_spot_alpha.setSingleStep(2)
        self.sp_spot_alpha.setSuffix(" %")
        self.sp_spot_alpha.setValue(max(6, int(round(
            int(self.cfg.get("clip_spot_alpha", 70) or 70) / 2.55))))
        self.sp_spot_alpha.valueChanged.connect(self._on_spot_cfg)
        self.sp_spot_alpha.setFixedHeight(30)
        rs.addWidget(self.sp_spot_alpha)
        rs.addStretch(1)
        lay.addLayout(rs)
        self._spot_swatch()
        shint = QLabel("色斑是「白环＋细描边＋极淡内芯」的空心圆，压在文字上"
                       "也看得清底下内容；直径可小到 %d px，用来在密集界面里"
                       "只轻轻标出光标，不改变录出来的内容。"
                       % cursor.MIN_SPOT_SIZE)
        shint.setObjectName("Hint")
        shint.setWordWrap(True)
        lay.addWidget(shint)

        self.chk_clip_keys = QCheckBox("画面里显示按下的快捷键")
        self.chk_clip_keys.setChecked(bool(self.cfg.get("clip_keys", True)))
        self.chk_clip_keys.stateChanged.connect(self._on_clip_keys_cfg)
        lay.addWidget(self.chk_clip_keys)
        khint = QLabel("录制时把你按下的组合键画成键帽（Ctrl + Shift + S 这样，"
                       "一个键一个帽），贴在画面左下角，2 秒后淡出；"
                       "只显示按键，不记录任何输入内容。")
        khint.setObjectName("Hint")
        khint.setWordWrap(True)
        lay.addWidget(khint)
        rk = QHBoxLayout()
        rk.addWidget(QLabel("键帽大小"))
        rk.addStretch(1)
        self.cb_keys_sz = QComboBox()
        for val, label in ((20, "小（20 px）"), (26, "中（26 px） —— 默认"),
                           (34, "大（34 px）")):
            self.cb_keys_sz.addItem(label, val)
        self.cb_keys_sz.setCurrentIndex(max(0, self.cb_keys_sz.findData(
            int(self.cfg.get("clip_keys_size", 26) or 26))))
        self.cb_keys_sz.currentIndexChanged.connect(self._on_keys_size_cfg)
        self.cb_keys_sz.setMinimumWidth(220)
        rk.addWidget(self.cb_keys_sz)
        lay.addLayout(rk)

        r2 = QHBoxLayout()
        r2.addWidget(QLabel("录屏画质"))
        r2.addStretch(1)
        self.cb_clip_q = QComboBox()
        for name in media.QUALITY_ORDER:
            _lab, _w, _crf, _fps = media.QUALITY_PRESETS[name]
            self.cb_clip_q.addItem("%s（%s 宽 / CRF %d）"
                                   % (_lab, _w or "原尺寸", _crf), name)
        self.cb_clip_q.setCurrentIndex(max(0, self.cb_clip_q.findData(
            media.quality_of(self.cfg)["name"])))
        self.cb_clip_q.currentIndexChanged.connect(self._on_clip_quality_cfg)
        self.cb_clip_q.setMinimumWidth(280)
        r2.addWidget(self.cb_clip_q)
        lay.addLayout(r2)

        qhint2 = QLabel("录屏是「整屏界面」，用电影的码率会得到每分钟几十 MB 的文件。"
                        "均衡档（CRF 27 · 1600 宽）比原来小 3~5 倍，界面文字照样清楚；"
                        "体积优先再小一半，适合只看操作流程的场合。")
        qhint2.setObjectName("Hint")
        qhint2.setWordWrap(True)
        lay.addWidget(qhint2)

        r3 = QHBoxLayout()
        r3.addWidget(QLabel("录屏帧率"))
        r3.addStretch(1)
        self.cb_clip_fps = QComboBox()
        for val, label in ((10, "10 帧 —— 省空间"), (12, "12 帧 —— 默认"),
                           (15, "15 帧 —— 更顺"), (20, "20 帧 —— 最顺")):
            self.cb_clip_fps.addItem(label, val)
        self.cb_clip_fps.setCurrentIndex(max(0, self.cb_clip_fps.findData(
            int(self.cfg.get("clip_fps", 12) or 12))))
        self.cb_clip_fps.currentIndexChanged.connect(self._on_clip_fps_cfg)
        self.cb_clip_fps.setMinimumWidth(220)
        r3.addWidget(self.cb_clip_fps)
        lay.addLayout(r3)

        note = QLabel("帧率越高光标移动越连贯，文件也越大；画质档位会给出一个帧率上限，"
                      "这里选得更高也按档位上限制录制。")
        note.setObjectName("Hint")
        note.setWordWrap(True)
        lay.addWidget(note)

        # ---- 录哪块屏（接投屏 / 扩展屏时选一块） ----
        r4 = QHBoxLayout()
        r4.addWidget(QLabel("录哪块屏"))
        r4.addStretch(1)
        self.cb_clip_mon = QComboBox()
        self._fill_monitor_combo(self.cb_clip_mon)
        self.cb_clip_mon.currentIndexChanged.connect(self._on_clip_monitor_cfg)
        self.cb_clip_mon.setMinimumWidth(280)
        r4.addWidget(self.cb_clip_mon)
        self.btn_mon_refresh = QPushButton("重新检测")
        self.btn_mon_refresh.setToolTip("刚插上投屏/拔掉外接屏后点一下，刷新可选屏幕列表")
        self.btn_mon_refresh.clicked.connect(self._refresh_monitors)
        r4.addWidget(self.btn_mon_refresh)
        lay.addLayout(r4)
        mon_hint = QLabel("接了投屏或扩展屏时，只录选中的那一块；"
                          "「全部屏幕」会把所有屏拼成一张宽图。")
        mon_hint.setObjectName("Hint")
        mon_hint.setWordWrap(True)
        lay.addWidget(mon_hint)

        # ---- 分段录制（超长不断录） ----
        r4 = QHBoxLayout()
        r4.addWidget(QLabel("单段体积上限"))
        r4.addStretch(1)
        self.cb_clip_seg = QComboBox()
        for val, label in ((0, "不分段（录多久都存成一个文件）"),
                           (80, "80 MB —— 每段更碎"),
                           (120, "120 MB —— 推荐"),
                           (150, "150 MB —— 段更少")):
            self.cb_clip_seg.addItem(label, val)
        self.cb_clip_seg.setCurrentIndex(max(0, self.cb_clip_seg.findData(
            int(self.cfg.get("clip_seg_mb", 120) or 0))))
        self.cb_clip_seg.currentIndexChanged.connect(self._on_clip_seg_cfg)
        self.cb_clip_seg.setMinimumWidth(280)
        r4.addWidget(self.cb_clip_seg)
        lay.addLayout(r4)
        seg_hint = QLabel("不限时长连着录时，每写满一段就自动存成一个文件"
                          "（文件名带 _p01/_p02… 自动排序）；"
                          "录屏中还能按 %s 或点「抓拍」把当前画面记为新步骤。"
                          % ((self.cfg.get("hotkeys") or {}).get(
                              "clip_snap", "f7").upper()))
        seg_hint.setObjectName("Hint")
        seg_hint.setWordWrap(True)
        lay.addWidget(seg_hint)

        # ---- 录屏素材库 ----
        lay.addSpacing(6)
        t2 = QLabel("录屏素材库")
        t2.setStyleSheet("font-size:15px; font-weight:700;")
        lay.addWidget(t2)
        lib_tip = QLabel(
            "所有录屏片段统一存在一处，能被任意教程、任意步骤重复引用；"
            "顶栏「录屏」页里可以播放、截取、转 GIF、静音、压缩、改名、删除。")
        lib_tip.setObjectName("Hint")
        lib_tip.setWordWrap(True)
        lay.addWidget(lib_tip)

        self.lbl_lib_path = QLabel("")
        self.lbl_lib_path.setObjectName("Hint")
        self.lbl_lib_path.setWordWrap(True)
        self.lbl_lib_path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.lbl_lib_path)

        rb = QHBoxLayout()
        rb.setSpacing(8)
        self.chk_clip_audio = QCheckBox("独立录屏时同时录麦克风")
        self.chk_clip_audio.setChecked(bool(self.cfg.get("clip_audio", False)))
        self.chk_clip_audio.stateChanged.connect(self._on_clip_audio_cfg)
        rb.addWidget(self.chk_clip_audio)
        rb.addStretch(1)
        b_open = QPushButton(" 打开素材库文件夹")
        b_open.setIcon(icons.icon("folder"))
        b_open.clicked.connect(self._open_clips_dir)
        rb.addWidget(b_open)
        b_go = QPushButton(" 去录屏页管理")
        b_go.setIcon(icons.icon("videocam"))
        b_go.clicked.connect(lambda: self.switch_page(NAV_CLIPS))
        rb.addWidget(b_go)
        lay.addLayout(rb)

        b_org = QPushButton(" 把各教程目录里的历史录屏收编进素材库")
        b_org.setIcon(icons.icon("library_books"))
        b_org.clicked.connect(self._organize_clips)
        lay.addWidget(b_org, 0, Qt.AlignLeft)

        # ================= v2.13 录屏增强（默认全部关闭） =================
        lay.addSpacing(10)
        t3 = QLabel("录屏增强（借鉴 OpenScreen）")
        t3.setStyleSheet("font-size:15px; font-weight:700;")
        lay.addWidget(t3)
        enh_tip = QLabel(
            "下面每一项都是独立开关，默认全部关闭；关闭时录制链路与旧版完全一致。"
            "教程录制、独立录屏都适用，录屏选项对话框里还能对单次录制临时覆盖。")
        enh_tip.setObjectName("Hint")
        enh_tip.setWordWrap(True)
        lay.addWidget(enh_tip)

        rz = QHBoxLayout()
        self.chk_clip_zoom = QCheckBox("点击时自动推近镜头（缓动跟随光标）")
        self.chk_clip_zoom.setChecked(bool(self.cfg.get("clip_zoom", False)))
        self.chk_clip_zoom.stateChanged.connect(self._on_clip_zoom_cfg)
        rz.addWidget(self.chk_clip_zoom)
        rz.addStretch(1)
        rz.addWidget(QLabel("放大倍数"))
        self.cb_zoom_depth = QComboBox()
        for v in (1.25, 1.50, 1.80, 2.00, 2.40):
            self.cb_zoom_depth.addItem("%.2f×" % v, v)
        cur_depth = camera_mod.clamp_depth(
            self.cfg.get("clip_zoom_depth", camera_mod.DEFAULT_DEPTH))
        idx = self.cb_zoom_depth.findData(cur_depth)
        self.cb_zoom_depth.setCurrentIndex(max(0, idx))
        self.cb_zoom_depth.currentIndexChanged.connect(
            self._on_clip_zoom_depth_cfg)
        rz.addWidget(self.cb_zoom_depth)
        lay.addLayout(rz)

        self.chk_clip_smooth = QCheckBox("平滑光标轨迹（速度自适应，去掉跳格感）")
        self.chk_clip_smooth.setChecked(
            bool(self.cfg.get("clip_cursor_smooth", False)))
        self.chk_clip_smooth.stateChanged.connect(self._on_clip_smooth_cfg)
        lay.addWidget(self.chk_clip_smooth)

        self.chk_click_fx = QCheckBox("按下瞬间画面白闪 + 光标放大")
        self.chk_click_fx.setChecked(bool(self.cfg.get("clip_click_fx", False)))
        self.chk_click_fx.stateChanged.connect(self._on_click_fx_cfg)
        lay.addWidget(self.chk_click_fx)

        self.chk_click_sfx = QCheckBox(
            "点击音效（左/右/中键不同音高，收尾混进视频音轨）")
        self.chk_click_sfx.setChecked(
            bool(self.cfg.get("clip_click_sfx", False)))
        self.chk_click_sfx.stateChanged.connect(self._on_click_sfx_cfg)
        lay.addWidget(self.chk_click_sfx)

        self.chk_click_live = QCheckBox(
            "录制时同步播放点击声（只给操作者现场听，默认关）")
        self.chk_click_live.setChecked(
            bool(self.cfg.get("clip_click_sfx_live", False)))
        self.chk_click_live.stateChanged.connect(self._on_click_live_cfg)
        lay.addWidget(self.chk_click_live)
        live_hint = QLabel("现场播放声会被麦克风一起收录；一般只开上面那项就够了。")
        live_hint.setObjectName("Hint")
        live_hint.setWordWrap(True)
        lay.addWidget(live_hint)

        self.chk_clip_sys = QCheckBox("同时录系统声音（扬声器播放的内容）")
        self.chk_clip_sys.setChecked(
            bool(self.cfg.get("clip_system_audio", False)))
        self.chk_clip_sys.stateChanged.connect(self._on_clip_system_audio_cfg)
        lay.addWidget(self.chk_clip_sys)
        self.lbl_sys_audio = QLabel("")
        self.lbl_sys_audio.setObjectName("Hint")
        self.lbl_sys_audio.setWordWrap(True)
        lay.addWidget(self.lbl_sys_audio)

        self.chk_clip_detail = QCheckBox(
            "细节保持编码（界面小字更锐，CRF / 分辨率 / 帧率不变）")
        self.chk_clip_detail.setChecked(
            bool(self.cfg.get("clip_detail", False)))
        self.chk_clip_detail.stateChanged.connect(self._on_clip_detail_cfg)
        lay.addWidget(self.chk_clip_detail)

        rs = QHBoxLayout()
        rs.addWidget(QLabel("录制范围"))
        b_win = QPushButton("选窗口…")
        b_win.setToolTip("只录选中的那个窗口（开始前现场取一次矩形）")
        b_win.clicked.connect(self._on_pick_window)
        rs.addWidget(b_win)
        b_reg = QPushButton("框选区域…")
        b_reg.setToolTip("在桌面上拖一个框，只录框里的内容")
        b_reg.clicked.connect(self._on_pick_region)
        rs.addWidget(b_reg)
        b_clr = QPushButton("恢复整屏")
        b_clr.setToolTip("清除保存的区域，回到原来的「录哪块屏」")
        b_clr.clicked.connect(self._on_clear_region)
        rs.addWidget(b_clr)
        rs.addStretch(1)
        lay.addLayout(rs)
        self.lbl_clip_region = QLabel("")
        self.lbl_clip_region.setObjectName("Hint")
        self.lbl_clip_region.setWordWrap(True)
        lay.addWidget(self.lbl_clip_region)
        scope_hint = QLabel(
            "区域录制时画面更聚焦、体积更小；宽高自动取偶数（H.264 要求）。"
            "录屏选项对话框里可以只对本次录制临时改用别的范围。")
        scope_hint.setObjectName("Hint")
        scope_hint.setWordWrap(True)
        lay.addWidget(scope_hint)
        self._refresh_clip_region_label()

        lay.addStretch(1)
        self._refresh_lib_path()
        return w

    def _refresh_lib_path(self):
        if not hasattr(self, "lbl_lib_path"):
            return
        try:
            n = len(cliplib.list_clips())
            size = cliplib.fmt_size(cliplib.total_size())
            self.lbl_lib_path.setText("位置：%s\n现有 %d 段，占用 %s"
                                      % (cliplib.library_dir(), n, size))
        except Exception:
            self.lbl_lib_path.setText("素材库位置读取失败。")

    def _on_clip_audio_cfg(self, _state=None):
        self.cfg["clip_audio"] = bool(self.chk_clip_audio.isChecked())
        self._save_cfg()

    def _open_clips_dir(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(cliplib.library_dir()))

    def _organize_clips(self):
        if self.engine.running or self.rec_lib.running:
            QMessageBox.information(self, "整理录屏", "先结束当前录制再整理。")
            return
        if QMessageBox.question(
                self, "整理录屏",
                "把各教程目录里的历史录屏搬进素材库？\n\n"
                "· 视频会被移动（不是复制），教程里的引用自动改好；\n"
                "· 之后所有教程都能复用这些片段。") != QMessageBox.Yes:
            return
        n = cliplib.organize_orphans()
        self._refresh_lib_path()
        self.clips_page.refresh()
        self.statusBar().showMessage(
            "已收编 %d 段历史录屏进素材库" % n if n else "没有需要收编的旧片段。",
            8000)

    def _on_clip_where_changed(self, _index=None):
        self.cfg["clip_new_page"] = bool(self.cb_clip_where.currentData())
        self._save_cfg()

    def _on_clip_cursor_changed(self, _state=None):
        self.cfg["clip_cursor"] = bool(self.chk_clip_cursor.isChecked())
        self._save_cfg()

    def _on_cursor_size_cfg(self, _index=None):
        self.cfg["clip_cursor_size"] = int(self.cb_cursor_sz.currentData() or 28)
        self._save_cfg()

    # ---- 鼠标高亮色斑 ----
    def _spot_swatch(self):
        """按钮本身当色卡：直接用当前颜色铺底，省得再点开才知道选的什么色。"""
        c = str(self.cfg.get("clip_spot_color") or "#ffd24a")
        self.btn_spot_color.setText(c.upper())
        self.btn_spot_color.setStyleSheet(
            "QPushButton{background:%s; color:#1b1f26; border:1px solid #b9c6bf;"
            " border-radius:6px; padding:4px 10px; font-weight:600;}" % c)

    def _pick_spot_color(self):
        cur = QColor(str(self.cfg.get("clip_spot_color") or "#ffd24a"))
        c = QColorDialog.getColor(cur, self, "选择鼠标色斑颜色")
        if not c.isValid():
            return
        self.cfg["clip_spot_color"] = c.name()
        self._save_cfg()
        self._spot_swatch()

    def _on_spot_cfg(self, _v=None):
        self.cfg["clip_spot"] = bool(self.chk_spot.isChecked())
        self.cfg["clip_spot_size"] = cursor.clamp_spot_size(
            self.sp_spot_size.value())
        self.cfg["clip_spot_alpha"] = int(round(self.sp_spot_alpha.value() * 2.55))
        self._save_cfg()

    def _on_clip_fps_cfg(self, _index=None):
        self.cfg["clip_fps"] = int(self.cb_clip_fps.currentData() or 12)
        self._save_cfg()

    def _on_clip_seg_cfg(self, _index=None):
        self.cfg["clip_seg_mb"] = int(self.cb_clip_seg.currentData() or 120)
        self._save_cfg()

    # ---------------- v2.13 录屏增强配置 ----------------
    def _set_clip_flag(self, key, chk):
        self.cfg[key] = bool(chk.isChecked())
        self._save_cfg()

    def _on_clip_zoom_cfg(self, _state=None):
        self._set_clip_flag("clip_zoom", self.chk_clip_zoom)

    def _on_clip_zoom_depth_cfg(self, _index=None):
        self.cfg["clip_zoom_depth"] = camera_mod.clamp_depth(
            self.cb_zoom_depth.currentData())
        self._save_cfg()

    def _on_clip_smooth_cfg(self, _state=None):
        self._set_clip_flag("clip_cursor_smooth", self.chk_clip_smooth)

    def _on_click_fx_cfg(self, _state=None):
        self._set_clip_flag("clip_click_fx", self.chk_click_fx)

    def _on_click_sfx_cfg(self, _state=None):
        self._set_clip_flag("clip_click_sfx", self.chk_click_sfx)

    def _on_click_live_cfg(self, _state=None):
        self._set_clip_flag("clip_click_sfx_live", self.chk_click_live)

    def _on_clip_system_audio_cfg(self, _state=None):
        self._set_clip_flag("clip_system_audio", self.chk_clip_sys)
        if self.chk_clip_sys.isChecked():
            try:
                from ..core import loopback
                ok, msg = loopback.available_info()
            except Exception as exc:
                ok, msg = False, "探测失败：%s" % exc
            self.lbl_sys_audio.setText(
                ("可用：%s" % msg) if ok else
                ("当前不可用：%s；录制时会自动降级为仅麦克风，不会中断录屏。"
                 % msg))
        else:
            self.lbl_sys_audio.setText("")

    def _on_clip_detail_cfg(self, _state=None):
        self._set_clip_flag("clip_detail", self.chk_clip_detail)

    def _refresh_clip_region_label(self):
        if not hasattr(self, "lbl_clip_region"):
            return
        r = winregion.region_from_cfg(self.cfg.get("clip_region"))
        if r:
            self.lbl_clip_region.setText(
                "当前固定录制区域：%d×%d @ (%d, %d)（物理像素）"
                % (r[2], r[3], r[0], r[1]))
        else:
            self.lbl_clip_region.setText("当前：跟随「录哪块屏」，录整块屏幕。")

    def _on_pick_window(self, _checked=False):
        r = pick_window(self)
        if r:
            self.cfg["clip_region"] = list(r)
            self._save_cfg()
            self._refresh_clip_region_label()
            self.statusBar().showMessage("已设置录制窗口：%d×%d" % (r[2], r[3]),
                                         4000)

    def _on_pick_region(self, _checked=False):
        # 框选覆盖层要露出真实桌面，先把设置窗口收起来
        self.showMinimized()
        QApplication.processEvents()
        try:
            r = pick_region()
        finally:
            self.showNormal()
            QApplication.processEvents()
        if r:
            self.cfg["clip_region"] = list(r)
            self._save_cfg()
            self._refresh_clip_region_label()
            self.statusBar().showMessage("已设置录制区域：%d×%d" % (r[2], r[3]),
                                         4000)

    def _on_clear_region(self, _checked=False):
        self.cfg.pop("clip_region", None)
        self._save_cfg()
        self._refresh_clip_region_label()
        self.statusBar().showMessage("已恢复为录整块屏幕。", 4000)

    def _fill_monitor_combo(self, combo, cap: bool = False):
        """把检测到的屏幕填进下拉框。

        cap=True 是「截哪块屏」：多一项「跟随录屏设置」(data=-1)，
        默认值也读 cap_monitor（-1=跟随录屏的「录哪块屏」）。
        """
        key = "cap_monitor" if cap else "clip_monitor"
        combo.blockSignals(True)
        combo.clear()
        if cap:
            combo.addItem("跟随录屏设置", -1)
        mons = recorder.list_monitors()
        if not mons:
            combo.addItem("全部屏幕（未检测到）", 0)
            combo.setEnabled(False)
        else:
            for m in mons:
                combo.addItem(m["label"], m["index"])
            combo.setEnabled(True)
        try:
            want = int(self.cfg.get(key, -1 if cap else 0))
        except Exception:
            want = -1 if cap else 0
        idx = combo.findData(want)
        combo.setCurrentIndex(idx if idx >= 0 else (1 if cap and combo.count() > 1 else 0))
        combo.blockSignals(False)

    def _refresh_monitors(self):
        self._fill_monitor_combo(self.cb_clip_mon)
        self.statusBar().showMessage(
            "已重新检测显示器：%d 个可选屏幕。" % max(
                0, self.cb_clip_mon.count()), 4000)

    def _on_clip_monitor_cfg(self, _index=None):
        self.cfg["clip_monitor"] = max(
            0, int(self.cb_clip_mon.currentData() or 0))
        self._save_cfg()

    def _on_gpu_fix_changed(self):
        """3D 视口白屏补救：auto（默认）/ always（总是读 GPU 画面）/ off。"""
        self.cfg["gpu_capture_fix"] = self.cb_gpu_fix.currentData() or "auto"
        self._save_cfg()

    def _on_cap_monitor_cfg(self, _index=None):
        """「截哪块屏」：-1 = 跟随录屏设置（录哪块就截哪块）。"""
        try:
            val = int(self.cb_cap_mon.currentData())
        except Exception:
            val = -1
        self.cfg["cap_monitor"] = val
        self._save_cfg()

    def _on_clip_keys_cfg(self, _state=None):
        on = bool(self.chk_clip_keys.isChecked())
        self.cfg["clip_keys"] = on
        self.cb_keys_sz.setEnabled(on)
        self._save_cfg()

    def _on_keys_size_cfg(self, _index=None):
        self.cfg["clip_keys_size"] = int(self.cb_keys_sz.currentData() or 26)
        self._save_cfg()

    def _on_clip_quality_cfg(self, _index=None):
        name = str(self.cb_clip_q.currentData() or media.QUALITY_DEFAULT)
        self.cfg["clip_quality"] = name
        self.cfg["clip_max_width"] = -1        # -1 = 跟随档位
        self.cfg["clip_crf"] = media.quality_of(self.cfg)["crf"]
        self._save_cfg()
        if hasattr(self, "cb_clipsize"):       # 截图页里的宽度选择同步回「跟随档位」
            self.cb_clipsize.blockSignals(True)
            self.cb_clipsize.setCurrentIndex(max(0, self.cb_clipsize.findData(-1)))
            self.cb_clipsize.blockSignals(False)

    # ---------------- AI 助手设置 ----------------
    def _set_ai(self):
        """设置 → AI 助手：接入主流大模型（OpenAI 兼容协议）。"""
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 4, 12, 8)
        lay.setSpacing(10)

        t = QLabel("AI 助手")
        t.setStyleSheet("font-size:15px; font-weight:700;")
        lay.addWidget(t)
        tip = QLabel("把大模型接进来，让 AI 帮你把粗糙的操作记录整理成像样的教程："
                     "润色标题说明、看着截图写步骤（上帝之眼）、生成教程摘要、"
                     "合并重复页面、整理语音转写。")
        tip.setObjectName("Hint")
        tip.setWordWrap(True)
        lay.addWidget(tip)

        self.chk_ai_on = QCheckBox("开启 AI 助手")
        self.chk_ai_on.setChecked(bool(self.cfg.get("ai_enabled", False)))
        self.chk_ai_on.stateChanged.connect(self._on_ai_changed)
        lay.addWidget(self.chk_ai_on)

        r0 = QHBoxLayout()
        r0.addWidget(QLabel("服务商"))
        r0.addStretch(1)
        self.cb_ai_provider = QComboBox()
        for name in ai.PROVIDER_ORDER:
            self.cb_ai_provider.addItem(ai.PROVIDERS[name][0], name)
        self.cb_ai_provider.setCurrentIndex(max(0, self.cb_ai_provider.findData(
            str(self.cfg.get("ai_provider") or "deepseek"))))
        self.cb_ai_provider.currentIndexChanged.connect(self._on_ai_provider_changed)
        self.cb_ai_provider.setMinimumWidth(260)
        r0.addWidget(self.cb_ai_provider)
        lay.addLayout(r0)

        r1 = QHBoxLayout()
        r1.addWidget(QLabel("接口地址"))
        r1.addStretch(1)
        self.ed_ai_url = QLineEdit(str(self.cfg.get("ai_base_url") or ""))
        self.ed_ai_url.setPlaceholderText("https://api.deepseek.com/v1")
        self.ed_ai_url.setMinimumWidth(360)
        self.ed_ai_url.editingFinished.connect(self._on_ai_changed)
        r1.addWidget(self.ed_ai_url)
        lay.addLayout(r1)

        r2 = QHBoxLayout()
        r2.addWidget(QLabel("API Key"))
        r2.addStretch(1)
        self.ed_ai_key = QLineEdit(str(self.cfg.get("ai_api_key") or ""))
        self.ed_ai_key.setEchoMode(QLineEdit.Password)
        self.ed_ai_key.setPlaceholderText("sk-…（只保存在本机配置里，不会上传）")
        self.ed_ai_key.setMinimumWidth(360)
        self.ed_ai_key.editingFinished.connect(self._on_ai_changed)
        r2.addWidget(self.ed_ai_key)
        self.chk_ai_showkey = QCheckBox("显示")
        self.chk_ai_showkey.toggled.connect(
            lambda on: self.ed_ai_key.setEchoMode(
                QLineEdit.Normal if on else QLineEdit.Password))
        r2.addWidget(self.chk_ai_showkey)
        lay.addLayout(r2)

        r3 = QHBoxLayout()
        r3.addWidget(QLabel("模型"))
        r3.addStretch(1)
        self.cb_ai_model = QComboBox()
        self.cb_ai_model.setEditable(True)
        for m in ("deepseek-chat", "qwen-vl-plus", "moonshot-v1-8k-vision-preview",
                  "glm-4v-flash", "gpt-4o-mini", "qwen2.5:7b"):
            self.cb_ai_model.addItem(m)
        self.cb_ai_model.setCurrentText(str(self.cfg.get("ai_model") or ""))
        self.cb_ai_model.setMinimumWidth(260)
        self.cb_ai_model.lineEdit().editingFinished.connect(self._on_ai_changed)
        self.cb_ai_model.activated.connect(self._on_ai_changed)
        r3.addWidget(self.cb_ai_model)
        r3.addWidget(QLabel("温度"))
        self.sp_ai_temp = QDoubleSpinBox()
        self.sp_ai_temp.setRange(0.0, 1.5)
        self.sp_ai_temp.setSingleStep(0.1)
        try:
            self.sp_ai_temp.setValue(float(self.cfg.get("ai_temperature", 0.3) or 0.3))
        except Exception:
            self.sp_ai_temp.setValue(0.3)
        self.sp_ai_temp.setToolTip("越低越严谨，越高越发散；整理教程建议 0.2~0.4")
        self.sp_ai_temp.valueChanged.connect(self._on_ai_changed)
        r3.addWidget(self.sp_ai_temp)
        lay.addLayout(r3)

        self.chk_ai_vision = QCheckBox("允许 AI 查看步骤截图（上帝之眼，需要视觉模型）")
        self.chk_ai_vision.setChecked(bool(self.cfg.get("ai_vision", True)))
        self.chk_ai_vision.setToolTip(
            "勾上后，润色/成稿会把截图压缩后发给支持看图的模型，"
            "AI 按真实界面写步骤，而不是只靠你的文字笔记。截图只在调用时发给"
            "你自己填的服务商地址。")
        self.chk_ai_vision.stateChanged.connect(self._on_ai_changed)
        lay.addWidget(self.chk_ai_vision)

        rt = QHBoxLayout()
        self.btn_ai_test = QPushButton(" 测试连接")
        self.btn_ai_test.setIcon(icons.icon("check"))
        self.btn_ai_test.clicked.connect(self._ai_test)
        rt.addWidget(self.btn_ai_test)
        self.lbl_ai_test = QLabel("")
        self.lbl_ai_test.setObjectName("Hint")
        rt.addWidget(self.lbl_ai_test, 1)
        lay.addLayout(rt)

        hint = QLabel(
            "· 兼容一切 OpenAI 风格接口：DeepSeek / 通义千问 / Kimi / 智谱 / OpenAI / "
            "本机 Ollama / 各家中转站，换个地址就换厂商。\n"
            "· API Key 明文保存在本机 config.json，请求只发往你自己填的地址，软件不经手中转。\n"
            "· 看图功能消耗的 token 比纯文本多不少，长教程建议先关掉看图跑一遍文字润色。")
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        lay.addStretch(1)
        return w

    def _on_ai_changed(self, *_a):
        cfg = storage.load_config()
        cfg["ai_enabled"] = bool(self.chk_ai_on.isChecked())
        cfg["ai_provider"] = str(self.cb_ai_provider.currentData() or "deepseek")
        cfg["ai_base_url"] = self.ed_ai_url.text().strip()
        cfg["ai_api_key"] = self.ed_ai_key.text().strip()
        cfg["ai_model"] = self.cb_ai_model.currentText().strip()
        cfg["ai_temperature"] = float(self.sp_ai_temp.value())
        cfg["ai_vision"] = bool(self.chk_ai_vision.isChecked())
        self.cfg.update(cfg)
        self._save_cfg()

    def _on_ai_provider_changed(self, _i=None):
        """切预设：把该厂商的地址 / 推荐模型自动填进去。"""
        name = str(self.cb_ai_provider.currentData() or "deepseek")
        _label, url, model, _vis = ai.PROVIDERS.get(name, ("", "", "", False))
        self.ed_ai_url.setText(url)
        self.cb_ai_model.setCurrentText(model)
        self._on_ai_changed()

    def _ai_test(self):
        if getattr(self, "_ai_testing", False):
            return
        self._on_ai_changed()          # 先把界面上填的存进去再测
        self._ai_testing = True
        self.btn_ai_test.setEnabled(False)
        self.lbl_ai_test.setText("测试中…")
        self._ai_test_worker = _AiTestWorker()
        self._ai_test_worker.done.connect(self._ai_test_done)
        self._ai_test_worker.start()

    def _ai_test_done(self, ok, msg):
        self._ai_testing = False
        self.btn_ai_test.setEnabled(True)
        self.lbl_ai_test.setText(("✔ " if ok else "✘ ") + msg)
        self.lbl_ai_test.setStyleSheet(
            "color:#1d8a52;" if ok else "color:#c0392b;")

    # ---------------- 鼠标标识 / 合并设置 ----------------
    def _on_mask_changed(self, _state=None):
        on = bool(self.chk_mask.isChecked())
        self.cfg["mask_toolbar"] = on
        self.bar_mask.enabled = on
        if not on:
            self.bar_mask.clear()
        else:
            self._mask_refresh_later(0)
        self._save_cfg()

    def _on_clipsize_changed(self, _index=None):
        v = self.cb_clipsize.currentData()
        self.cfg["clip_max_width"] = int(-1 if v is None else v)
        self._save_cfg()

    def _on_expq_changed(self, _index=None):
        self.cfg["export_jpeg_quality"] = int(self.cb_expq.currentData() or 0)
        self._save_cfg()

    def _marker_cfg(self):
        return {
            "color": self.cfg.get("marker_color", "#e74c3c"),
            "style": self.cfg.get("marker_style", DEFAULT_STYLE),
            "size": int(self.cfg.get("marker_size", DEFAULT_SIZE)),
            "custom": self.cfg.get("marker_image", ""),
        }

    def _marker_preview_pixmap(self):
        """用 1920 宽的虚拟画面渲染标识再缩小显示，保证所见即所得。"""
        from PIL import Image as PILImage
        from PIL import ImageDraw
        from PySide6.QtGui import QPixmap

        from ..core.annotate import annotate as draw_marker
        from ..core.render import pil_to_qimage

        W, H = 1920, 600
        bg = PILImage.new("RGB", (W, H), (246, 248, 249))
        d = ImageDraw.Draw(bg)
        d.rounded_rectangle([80, 70, 1840, 540], radius=18,
                            fill=(255, 255, 255), outline=(214, 220, 216), width=3)
        d.rounded_rectangle([150, 150, 620, 220], radius=8, fill=(230, 235, 238))
        d.rounded_rectangle([150, 300, 420, 360], radius=8, fill=(214, 222, 226))
        d.rounded_rectangle([1150, 130, 1760, 480], radius=12, fill=(38, 42, 48))
        img = draw_marker(bg, clicks=[{"x": 1000, "y": 300, "n": 3}], number=3,
                          keys_text="", **self._marker_cfg())
        img = img.resize((320, 100), PILImage.LANCZOS)
        return QPixmap.fromImage(pil_to_qimage(img))

    def _refresh_marker_preview(self):
        try:
            self.lbl_mpreview.setPixmap(self._marker_preview_pixmap())
        except Exception:
            pass
        style = self.cfg.get("marker_style", DEFAULT_STYLE)
        if style == "custom" and not self.cfg.get("marker_image"):
            self.lbl_mhint.setText("尚未选择自定义图片，暂时按「鼠标箭头」绘制。"
                                   "建议用透明底 PNG（32~160px 高）。")
        elif style == "custom":
            self.lbl_mhint.setText("自定义图片：%s" % self.cfg.get("marker_image"))
        else:
            self.lbl_mhint.setText("标识画在点击位置上；右上角圆标是该次点击的顺序编号。")

    def _on_merge_changed(self):
        self.cfg["merge_same_page"] = self.chk_merge.isChecked()
        self._save_cfg()
        self.engine._merge = self.chk_merge.isChecked()

    def _on_level_changed(self, _i):
        from ..core.diffimg import level_value
        self.cfg["merge_level"] = self.cb_level.currentData()
        self._save_cfg()
        self.engine._diff_tol = level_value(self.cfg["merge_level"])

    def _on_mstyle_changed(self, _i):
        style = self.cb_mstyle.currentData()
        self.cfg["marker_style"] = style
        self._save_cfg()
        if style == "custom" and not self.cfg.get("marker_image"):
            self._pick_marker_image()
        self._refresh_marker_preview()

    def _on_msize_changed(self, v):
        self.cfg["marker_size"] = int(v)
        self._save_cfg()
        self._refresh_marker_preview()

    def _pick_marker_image(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择鼠标标识图片", "",
            "图片 (*.png *.ico *.gif *.webp *.jpg *.jpeg *.bmp)")
        if not path:
            return
        self.cfg["marker_image"] = path
        self.cfg["marker_style"] = "custom"
        self._save_cfg()
        idx = self.cb_mstyle.findData("custom")
        if idx >= 0:
            self.cb_mstyle.blockSignals(True)
            self.cb_mstyle.setCurrentIndex(idx)
            self.cb_mstyle.blockSignals(False)
        self._refresh_marker_preview()

    def _pick_marker(self):
        c = QColorDialog.getColor(QColor(self.cfg.get("marker_color", "#e74c3c")),
                                  self, "选择标记颜色")
        if c.isValid():
            self.cfg["marker_color"] = c.name()
            self._save_cfg()
            self.btn_marker.setStyleSheet(
                "background:%s; border:1px solid #cfd8d2; border-radius:6px;" % c.name())
            self._refresh_marker_preview()

    def _cd_changed(self, v):
        self.cfg["countdown"] = int(v)
        self._save_cfg()

    # ================= 文字 / 文本框样式 =================
    def _set_text(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 10, 20, 10)
        lay.setSpacing(12)
        t = QLabel("文字与文本框")
        t.setObjectName("SettingsTitle")
        lay.addWidget(t)
        hint = QLabel("标注里的「文本框」拖一个框就能打字，文字会按框宽自动换行；"
                      "这里改的是**全局样式**，所有文本框按它画（单条改过颜色/字号的以单条为准）。")
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        st = self.cfg.setdefault("text_style", {})

        r1 = QHBoxLayout()
        r1.addWidget(QLabel("字体"))
        r1.addStretch(1)
        self.cb_tfont = QComboBox()
        for name, _n, _b in TEXT_FONTS:
            self.cb_tfont.addItem(name, name)
        self.cb_tfont.setMinimumWidth(160)
        self.cb_tfont.setCurrentIndex(max(0, self.cb_tfont.findData(
            st.get("font") or DEFAULT_TEXT_STYLE["font"])))
        self.cb_tfont.currentIndexChanged.connect(self._on_text_style_changed)
        r1.addWidget(self.cb_tfont)
        lay.addLayout(r1)

        r2 = QHBoxLayout()
        r2.addWidget(QLabel("字号"))
        r2.addStretch(1)
        self.sp_tsize = QSpinBox()
        self.sp_tsize.setRange(10, 160)
        self.sp_tsize.setValue(int(st.get("size") or DEFAULT_TEXT_STYLE["size"]))
        self.sp_tsize.valueChanged.connect(self._on_text_style_changed)
        r2.addWidget(self.sp_tsize)
        r2.addWidget(QLabel("px"))
        self.chk_tbold = QCheckBox("粗体")
        self.chk_tbold.setChecked(bool(st.get("bold", True)))
        self.chk_tbold.stateChanged.connect(self._on_text_style_changed)
        r2.addSpacing(16)
        r2.addWidget(self.chk_tbold)
        lay.addLayout(r2)

        r3 = QHBoxLayout()
        r3.addWidget(QLabel("文字颜色"))
        r3.addStretch(1)
        self.btn_tcolor = QPushButton()
        self.btn_tcolor.setFixedSize(64, 28)
        self._paint_color_btn(self.btn_tcolor,
                              st.get("color") or DEFAULT_TEXT_STYLE["color"])
        self.btn_tcolor.clicked.connect(self._pick_text_color)
        r3.addWidget(self.btn_tcolor)
        lay.addLayout(r3)

        r4 = QHBoxLayout()
        r4.addWidget(QLabel("对齐方式"))
        r4.addStretch(1)
        self.cb_talign = QComboBox()
        for key, label in (("left", "左对齐"), ("center", "居中"), ("right", "右对齐")):
            self.cb_talign.addItem(label, key)
        self.cb_talign.setMinimumWidth(140)
        self.cb_talign.setCurrentIndex(max(0, self.cb_talign.findData(
            st.get("align") or "left")))
        self.cb_talign.currentIndexChanged.connect(self._on_text_style_changed)
        r4.addWidget(self.cb_talign)
        lay.addLayout(r4)

        r5 = QHBoxLayout()
        r5.addWidget(QLabel("行距"))
        r5.addStretch(1)
        self.sp_tline = QDoubleSpinBox()
        self.sp_tline.setRange(1.0, 2.5)
        self.sp_tline.setSingleStep(0.05)
        self.sp_tline.setDecimals(2)
        self.sp_tline.setValue(float(st.get("line") or DEFAULT_TEXT_STYLE["line"]))
        self.sp_tline.valueChanged.connect(self._on_text_style_changed)
        r5.addWidget(self.sp_tline)
        r5.addWidget(QLabel("倍"))
        lay.addLayout(r5)

        r6 = QHBoxLayout()
        self.chk_tbg = QCheckBox("加底色")
        self.chk_tbg.setChecked(bool(st.get("bg")))
        self.chk_tbg.stateChanged.connect(self._on_text_style_changed)
        r6.addWidget(self.chk_tbg)
        self.btn_tbg = QPushButton()
        self.btn_tbg.setFixedSize(64, 28)
        self._paint_color_btn(self.btn_tbg,
                              st.get("bg_saved") or "#ffffff")
        self.btn_tbg.clicked.connect(self._pick_text_bg)
        r6.addWidget(self.btn_tbg)
        r6.addStretch(1)
        r6.addWidget(QLabel("不透明度"))
        self.sp_talpha = QSpinBox()
        self.sp_talpha.setRange(0, 100)
        self.sp_talpha.setValue(int(round(
            int(st.get("bg_alpha", DEFAULT_TEXT_STYLE["bg_alpha"])) * 100 / 255.0)))
        self.sp_talpha.valueChanged.connect(self._on_text_style_changed)
        r6.addWidget(self.sp_talpha)
        r6.addWidget(QLabel("%"))
        lay.addLayout(r6)

        self.lbl_tpreview = QLabel()
        self.lbl_tpreview.setObjectName("MarkerPreview")
        self.lbl_tpreview.setFixedHeight(120)
        self.lbl_tpreview.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.lbl_tpreview)
        tl = QLabel("文本框可以拖四角改大小，文字会自动重排；双击框内文字随时改内容。")
        tl.setObjectName("Hint")
        tl.setWordWrap(True)
        lay.addWidget(tl)
        lay.addStretch(1)
        self._refresh_text_preview()
        return w

    @staticmethod
    def _paint_color_btn(btn, color):
        btn.setStyleSheet(
            "background:%s; border:1px solid #cfd8d2; border-radius:6px;" % color)

    def _on_text_style_changed(self, *_a):
        st = self.cfg.setdefault("text_style", {})
        st["font"] = self.cb_tfont.currentData()
        st["size"] = int(self.sp_tsize.value())
        st["bold"] = self.chk_tbold.isChecked()
        st["align"] = self.cb_talign.currentData()
        st["line"] = round(float(self.sp_tline.value()), 2)
        st["bg"] = (st.get("bg_saved") or "#ffffff") if self.chk_tbg.isChecked() else ""
        st["bg_alpha"] = int(round(int(self.sp_talpha.value()) * 255 / 100.0))
        self._save_cfg()
        self._refresh_text_preview()

    def _pick_text_color(self):
        c = QColorDialog.getColor(
            QColor(self.cfg.get("text_style", {}).get(
                "color") or DEFAULT_TEXT_STYLE["color"]), self, "选择文字颜色")
        if c.isValid():
            self.cfg.setdefault("text_style", {})["color"] = c.name()
            self._paint_color_btn(self.btn_tcolor, c.name())
            self._save_cfg()
            self._refresh_text_preview()

    def _pick_text_bg(self):
        st = self.cfg.setdefault("text_style", {})
        c = QColorDialog.getColor(QColor(st.get("bg_saved") or "#ffffff"),
                                  self, "选择文本框底色")
        if c.isValid():
            st["bg_saved"] = c.name()
            if self.chk_tbg.isChecked():
                st["bg"] = c.name()
            self._paint_color_btn(self.btn_tbg, c.name())
            self._save_cfg()
            self._refresh_text_preview()

    def _text_preview_pixmap(self):
        """按当前设置渲染一个示例文本框，所见即所得。"""
        from PIL import Image as PILImage
        from PIL import ImageDraw
        from PySide6.QtGui import QPixmap

        from ..core.annotate import apply_annotations
        from ..core.render import pil_to_qimage

        W, H = 760, 260
        bg = PILImage.new("RGB", (W, H), (246, 248, 249))
        d = ImageDraw.Draw(bg)
        d.rounded_rectangle([26, 26, W - 26, H - 26], radius=14,
                            fill=(255, 255, 255), outline=(214, 220, 216), width=2)
        ann = {"type": "tbox", "box": [52, 50, W - 104, H - 100],
               "text": "把元素高度改小，再点一次确认。\nShift 拖动可保持比例。"}
        st = dict(DEFAULT_TEXT_STYLE)
        st.update({k: v for k, v in (self.cfg.get("text_style") or {}).items()
                   if v is not None})
        img = apply_annotations(bg, [ann], text_style=st)
        pm = QPixmap.fromImage(pil_to_qimage(img))
        return pm.scaled(520, 108, Qt.KeepAspectRatio, Qt.SmoothTransformation)

    def _refresh_text_preview(self):
        try:
            self.lbl_tpreview.setPixmap(self._text_preview_pixmap())
        except Exception:
            pass

    def _set_voice(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 10, 20, 10)
        lay.setSpacing(12)
        t = QLabel("录音与文字")
        t.setObjectName("SettingsTitle")
        lay.addWidget(t)

        self.chk_voice = QCheckBox("录制教程时同时录音（边操作边讲解，随页面自动切段）")
        self.chk_voice.setChecked(bool(self.cfg.get("record_voice", True)))
        self.chk_voice.stateChanged.connect(self._on_voice_toggle)
        lay.addWidget(self.chk_voice)

        r1 = QHBoxLayout()
        r1.addWidget(QLabel("录音设备"))
        r1.addStretch(1)
        self.cb_vdev = QComboBox()
        self.cb_vdev.setMinimumWidth(320)
        self._fill_voice_devices()
        self.cb_vdev.currentIndexChanged.connect(self._on_vdev_changed)
        r1.addWidget(self.cb_vdev)
        b_ref = QPushButton("刷新")
        b_ref.clicked.connect(self._fill_voice_devices)
        r1.addWidget(b_ref)
        lay.addLayout(r1)

        self.chk_auto_text = QCheckBox("录完后自动把录音转成文字，填进该页的说明栏")
        self.chk_auto_text.setChecked(bool(self.cfg.get("auto_transcribe", True)))
        self.chk_auto_text.stateChanged.connect(self._on_autotext_changed)
        lay.addWidget(self.chk_auto_text)

        # ---- 识别引擎（v2.3：本机 vosk 或外部大模型） ----
        eng = QFrame()
        eng.setObjectName("Card")
        el = QVBoxLayout(eng)
        el.setContentsMargins(16, 10, 16, 12)
        el.setSpacing(8)
        et = QLabel("识别引擎")
        et.setStyleSheet("font-weight:700;")
        el.addWidget(et)
        self.cb_asr_engine = QComboBox()
        self.cb_asr_engine.addItem("本机 vosk（离线、免费；专业术语容易听错）", "local")
        self.cb_asr_engine.addItem("外部大模型（Whisper / SenseVoice；准得多，按量付费）",
                                   "api")
        self.cb_asr_engine.setCurrentIndex(
            1 if str(self.cfg.get("asr_engine") or "local") == "api" else 0)
        self.cb_asr_engine.currentIndexChanged.connect(self._on_asr_engine_changed)
        el.addWidget(self.cb_asr_engine)

        self._asr_box = QWidget()
        ab = QVBoxLayout(self._asr_box)
        ab.setContentsMargins(0, 0, 0, 0)
        ab.setSpacing(6)
        self.chk_asr_reuse = QCheckBox(
            "复用 AI 助手的服务商、接口地址与 API Key（不用再填一遍）")
        self.chk_asr_reuse.setChecked(bool(self.cfg.get("asr_use_ai", True)))
        self.chk_asr_reuse.stateChanged.connect(self._on_asr_reuse_changed)
        ab.addWidget(self.chk_asr_reuse)
        self.lbl_asr_reuse = QLabel("")
        self.lbl_asr_reuse.setObjectName("Hint")
        self.lbl_asr_reuse.setWordWrap(True)
        ab.addWidget(self.lbl_asr_reuse)
        r_asr1 = QHBoxLayout()
        r_asr1.addWidget(QLabel("服务商"))
        r_asr1.addStretch(1)
        self.cb_asr_provider = QComboBox()
        for name in asr.ORDER:
            self.cb_asr_provider.addItem(asr.PRESETS[name][0], name)
        self.cb_asr_provider.setCurrentIndex(max(0, self.cb_asr_provider.findData(
            str(self.cfg.get("asr_provider") or "groq"))))
        self.cb_asr_provider.currentIndexChanged.connect(self._on_asr_provider_changed)
        self.cb_asr_provider.setMinimumWidth(300)
        r_asr1.addWidget(self.cb_asr_provider)
        ab.addLayout(r_asr1)

        r_asr2 = QHBoxLayout()
        r_asr2.addWidget(QLabel("接口地址"))
        r_asr2.addStretch(1)
        self.ed_asr_url = QLineEdit(str(self.cfg.get("asr_base_url") or ""))
        self.ed_asr_url.setPlaceholderText("https://api.groq.com/openai/v1")
        self.ed_asr_url.setMinimumWidth(360)
        self.ed_asr_url.editingFinished.connect(self._on_asr_changed)
        r_asr2.addWidget(self.ed_asr_url)
        ab.addLayout(r_asr2)

        r_asr3 = QHBoxLayout()
        r_asr3.addWidget(QLabel("API Key"))
        r_asr3.addStretch(1)
        self.ed_asr_key = QLineEdit(str(self.cfg.get("asr_api_key") or ""))
        self.ed_asr_key.setEchoMode(QLineEdit.Password)
        self.ed_asr_key.setPlaceholderText("只保存在本机配置里，不会上传到别处")
        self.ed_asr_key.setMinimumWidth(360)
        self.ed_asr_key.editingFinished.connect(self._on_asr_changed)
        r_asr3.addWidget(self.ed_asr_key)
        self.chk_asr_show = QCheckBox("显示")
        self.chk_asr_show.toggled.connect(
            lambda on: self.ed_asr_key.setEchoMode(
                QLineEdit.Normal if on else QLineEdit.Password))
        r_asr3.addWidget(self.chk_asr_show)
        ab.addLayout(r_asr3)

        r_asr4 = QHBoxLayout()
        r_asr4.addWidget(QLabel("模型"))
        r_asr4.addStretch(1)
        self.cb_asr_model = QComboBox()
        self.cb_asr_model.setEditable(True)
        for m in ("whisper-large-v3-turbo", "whisper-1", "whisper-large-v3",
                  "FunAudioLLM/SenseVoiceSmall"):
            self.cb_asr_model.addItem(m)
        self.cb_asr_model.setCurrentIndex(-1)
        self.cb_asr_model.setCurrentText(str(self.cfg.get("asr_model") or ""))
        self.cb_asr_model.lineEdit().setPlaceholderText("留空则按服务商自动推荐")
        self.cb_asr_model.setMinimumWidth(260)
        self.cb_asr_model.lineEdit().editingFinished.connect(self._on_asr_changed)
        self.cb_asr_model.activated.connect(self._on_asr_changed)
        r_asr4.addWidget(self.cb_asr_model)
        r_asr4.addWidget(QLabel("语言"))
        self.cb_asr_lang = QComboBox()
        for lab, val in (("中文", "zh"), ("英文", "en"), ("自动", "auto")):
            self.cb_asr_lang.addItem(lab, val)
        self.cb_asr_lang.setCurrentIndex(max(0, self.cb_asr_lang.findData(
            str(self.cfg.get("asr_lang") or "zh"))))
        self.cb_asr_lang.currentIndexChanged.connect(self._on_asr_changed)
        r_asr4.addWidget(self.cb_asr_lang)
        ab.addLayout(r_asr4)

        r_asr5 = QHBoxLayout()
        r_asr5.addWidget(QLabel("术语提示"))
        r_asr5.addStretch(1)
        self.ed_asr_hint = QLineEdit(str(self.cfg.get("asr_hint") or ""))
        self.ed_asr_hint.setPlaceholderText(
            "把行业词写进来，识别准得多：压铸、料管、模流分析、流道、溢流槽…")
        self.ed_asr_hint.setMinimumWidth(420)
        self.ed_asr_hint.editingFinished.connect(self._on_asr_changed)
        r_asr5.addWidget(self.ed_asr_hint)
        ab.addLayout(r_asr5)

        r_asr6 = QHBoxLayout()
        self.btn_asr_test = QPushButton(" 测试识别接口")
        self.btn_asr_test.setIcon(icons.icon("check"))
        self.btn_asr_test.clicked.connect(self._asr_test)
        r_asr6.addWidget(self.btn_asr_test)
        self.btn_asr_groq = QPushButton(" 改用 Groq 识别（便宜快）")
        self.btn_asr_groq.setToolTip("当前 AI 服务商没有语音识别接口，点这里切成 Groq，"
                                     "地址和模型自动填好，只需再补一个 Groq 的 Key")
        self.btn_asr_groq.clicked.connect(self._asr_switch_groq)
        r_asr6.addWidget(self.btn_asr_groq)
        self.lbl_asr_test = QLabel("")
        self.lbl_asr_test.setObjectName("Hint")
        r_asr6.addWidget(self.lbl_asr_test, 1)
        ab.addLayout(r_asr6)

        el.addWidget(self._asr_box)
        lay.addWidget(eng)

        # ---- 识别引擎状态 ----
        box = QFrame()
        box.setObjectName("Card")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(16, 12, 16, 14)
        bl.setSpacing(8)
        self.lbl_sp_status = QLabel("")
        self.lbl_sp_status.setWordWrap(True)
        bl.addWidget(self.lbl_sp_status)
        row = QHBoxLayout()
        self.btn_sp_dl = QPushButton("下载中文模型（约 42MB，一次即可）")
        self.btn_sp_dl.clicked.connect(self._download_model)
        row.addWidget(self.btn_sp_dl)
        row.addStretch(1)
        bl.addLayout(row)
        self.pb_sp = QProgressBar()
        self.pb_sp.setRange(0, 100)
        self.pb_sp.setVisible(False)
        bl.addWidget(self.pb_sp)
        self._sp_box = box
        lay.addWidget(box)

        note = QLabel("选「本机 vosk」时识别完全离线（录音与文字都不出本机）；"
                      "选「外部大模型」时，录音会发给你自己填的服务商地址换文字。"
                      "录音按页面切段：换页那一刻之前的话归上一页，之后归新的一页；"
                      "同一页内的多次点击不会切段。")
        note.setObjectName("Hint")
        note.setWordWrap(True)
        lay.addWidget(note)
        lay.addStretch(1)
        self._refresh_sp_status()
        self._refresh_asr_ui()
        return w

    # ---------------- 语音识别引擎（本机 / 大模型） ----------------
    def _refresh_asr_ui(self):
        """选「本机 vosk」时把 API 那一堆输入框收起来，界面别吓人。

        复用 AI 助手时，地址与 Key 直接显示 AI 助手那份并置灰——
        少填一遍，也避免两处 Key 不一致导致一个能用一个 401。
        """
        api = str(self.cb_asr_engine.currentData() or "local") == "api"
        self._asr_box.setVisible(api)
        # 本机模型卡只在用 vosk 时才有意义，选大模型时藏起来别干扰
        self._sp_box.setVisible(not api)
        if not api:
            return
        reuse = bool(self.cfg.get("asr_use_ai", True))
        c = asr.asr_cfg(dict(self.cfg))
        for w in (self.cb_asr_provider, self.ed_asr_url, self.ed_asr_key,
                  self.chk_asr_show):
            w.setEnabled(not reuse)
        if reuse:
            # AI 服务商可能没有对应的识别预设（DeepSeek / Kimi 等），
            # 那就插一行「跟随 AI 助手：xxx」，别让下拉框显示成 Groq 骗人
            prov = str(c.get("asr_provider") or "custom")
            # insertItem / setItemText 都会触发 currentIndexChanged，
            # 会把「模型」错写成列表第一项，这里必须屏蔽信号
            self.cb_asr_provider.blockSignals(True)
            try:
                i = self.cb_asr_provider.findData(prov)
                if i < 0:
                    i = self.cb_asr_provider.findData("__ai__")
                    if i < 0:
                        self.cb_asr_provider.insertItem(0, "", "__ai__")
                        i = 0
                    self.cb_asr_provider.setItemText(
                        i, "跟随 %s" % (c.get("provider_label") or prov))
                self.cb_asr_provider.setCurrentIndex(i)
            finally:
                self.cb_asr_provider.blockSignals(False)
            self.ed_asr_url.setText(c.get("asr_base_url") or "")
            self.ed_asr_key.setText(c.get("asr_api_key") or "")
            # 模型留空时别让下拉框显示成第一项（会让人误以为选了 whisper-large）
            self.cb_asr_model.setCurrentIndex(-1)
            self.cb_asr_model.setCurrentText(c.get("asr_model") or "")
        else:
            self._drop_ai_item()
        ok = bool(c.get("audio_ok"))
        note = c.get("audio_note") or (
            "地址与 Key 沿用「AI 助手」的设置；只有识别模型需要单独选"
            "（对话模型不能拿来转写，得用 Whisper / SenseVoice 这类语音模型）。")
        self.lbl_asr_reuse.setText(note)
        self.lbl_asr_reuse.setStyleSheet("" if ok else "color:#c0392b;")
        self.btn_asr_groq.setVisible(bool(reuse and not ok))

    def _drop_ai_item(self):
        """取消复用时把临时的「跟随 AI 助手」选项删掉，免得被当成真服务商。"""
        i = self.cb_asr_provider.findData("__ai__")
        if i >= 0:
            self.cb_asr_provider.blockSignals(True)
            self.cb_asr_provider.removeItem(i)
            self.cb_asr_provider.blockSignals(False)

    def _on_asr_reuse_changed(self, *_a):
        self.cfg["asr_use_ai"] = bool(self.chk_asr_reuse.isChecked())
        self._save_cfg()
        self._refresh_asr_ui()

    def _asr_switch_groq(self):
        """AI 服务商没有语音接口时的一键补救：切成独立的 Groq 识别。"""
        self.chk_asr_reuse.setChecked(False)
        self.cb_asr_provider.setCurrentIndex(
            max(0, self.cb_asr_provider.findData("groq")))
        self._on_asr_provider_changed()
        self._refresh_asr_ui()
        self.lbl_asr_reuse.setText(
            "已切到 Groq：地址与模型都填好了，去 platform.groq.com 建一个 Key 填进上面。")
        self.lbl_asr_reuse.setStyleSheet("")
        self.btn_asr_groq.setVisible(False)

    def _on_asr_engine_changed(self, *_a):
        self.cfg["asr_engine"] = str(self.cb_asr_engine.currentData() or "local")
        self._save_cfg()
        self._refresh_asr_ui()

    def _on_asr_provider_changed(self, _i=None):
        name = str(self.cb_asr_provider.currentData() or "groq")
        _label, url, model = asr.PRESETS.get(name, ("", "", ""))
        self.ed_asr_url.setText(url)
        self.cb_asr_model.setCurrentText(model)
        self._on_asr_changed()

    def _on_asr_changed(self, *_a):
        if not bool(self.cfg.get("asr_use_ai", True)):
            # 复用模式下这三个值来自 AI 助手，别复制进 asr_* 里（换回来会串）
            self.cfg["asr_provider"] = str(self.cb_asr_provider.currentData() or "groq")
            self.cfg["asr_base_url"] = self.ed_asr_url.text().strip()
            self.cfg["asr_api_key"] = self.ed_asr_key.text().strip()
        self.cfg["asr_model"] = self.cb_asr_model.currentText().strip()
        self.cfg["asr_lang"] = str(self.cb_asr_lang.currentData() or "zh")
        self.cfg["asr_hint"] = self.ed_asr_hint.text().strip()
        self._save_cfg()

    def _asr_test(self):
        if getattr(self, "_asr_testing", False):
            return
        self._on_asr_changed()
        self._asr_testing = True
        self.btn_asr_test.setEnabled(False)
        self.lbl_asr_test.setText("测试中…（发一段 0.4 秒静音，不上传你的录音）")
        self._asr_test_worker = _AsrTestWorker()
        self._asr_test_worker.done.connect(self._asr_test_done)
        self._asr_test_worker.start()

    def _asr_test_done(self, ok, msg):
        self._asr_testing = False
        self.btn_asr_test.setEnabled(True)
        self.lbl_asr_test.setText(("✔ " if ok else "✘ ") + msg)
        self.lbl_asr_test.setStyleSheet(
            "color:#1d8a52;" if ok else "color:#c0392b;")

    def _fill_voice_devices(self):
        cur = self.cfg.get("voice_device")
        self.cb_vdev.blockSignals(True)
        self.cb_vdev.clear()
        self.cb_vdev.addItem("系统默认麦克风", None)
        for idx, name, is_def in input_devices():
            self.cb_vdev.addItem(("★ " if is_def else "") + name[:60], idx)
        i = max(0, self.cb_vdev.findData(cur))
        self.cb_vdev.setCurrentIndex(i)
        self.cb_vdev.blockSignals(False)

    def _on_vdev_changed(self, _i):
        self.cfg["voice_device"] = self.cb_vdev.currentData()
        self._save_cfg()

    def _refresh_sp_status(self):
        if not hasattr(self, "lbl_sp_status"):
            return
        ok, msg = speech.status()
        self.lbl_sp_status.setText(("✅ " if ok else "⚠ ") + msg)
        if hasattr(self, "btn_sp_dl"):
            self.btn_sp_dl.setVisible(not ok)
            self.btn_sp_dl.setEnabled(not ok and speech.has_vosk())

    def _download_model(self):
        if not speech.has_vosk():
            QMessageBox.warning(
                self, "还缺识别引擎",
                "请先在软件目录执行一次：\n\n.venv\\Scripts\\pip install vosk\n\n"
                "装好后再回来点这个按钮下载中文模型。")
            return
        self.btn_sp_dl.setEnabled(False)
        self.pb_sp.setVisible(True)
        self.pb_sp.setValue(0)
        self._dl = ModelDownloadThread(self)
        self._dl.tick.connect(self._on_dl_tick)
        self._dl.done.connect(self._on_dl_done)
        self._dl.fail.connect(self._on_dl_fail)
        self._dl.start()

    def _on_dl_tick(self, done, total, phase):
        if total > 0:
            self.pb_sp.setValue(int(done * 100 / total))
        self.lbl_sp_status.setText("%s… %d / %d MB"
                                   % (phase, done // 1048576, max(1, total // 1048576)))

    def _on_dl_done(self, _msg):
        self.pb_sp.setVisible(False)
        self._refresh_sp_status()
        self.statusBar().showMessage("中文语音模型已就绪，可以自动转文字了。", 8000)

    def _on_dl_fail(self, msg):
        self.pb_sp.setVisible(False)
        self.btn_sp_dl.setEnabled(True)
        self._refresh_sp_status()
        QMessageBox.warning(self, "下载失败", "%s\n\n可稍后重试；中文模型也可以手动放到 %s"
                            % (msg, speech.model_dir()))

    def _on_record_clip_toggle(self, *_a):
        """首页「同时录屏」开关：记住选择，下次新建教程沿用（默认关）。"""
        box = getattr(self, "chk_clip_home", None)
        val = bool(box is not None and box.isChecked())
        self.cfg["record_clip"] = val
        self._save_cfg()
        self.statusBar().showMessage(
            "同时录屏已开启：将进入详细功能中的「本步录屏」流程，边录边自动截步骤。"
            if val else "同时录屏已关闭：只截步骤。", 8000)

    def _on_voice_toggle(self, *_a):
        # 首页与设置页各有一个开关，谁被点就以谁的状态为准，再同步另一个
        src = self.sender()
        if src is not None and hasattr(src, "isChecked"):
            val = src.isChecked()
        else:
            val = self.chk_voice.isChecked()
        self.cfg["record_voice"] = val
        self._save_cfg()
        self.engine.refresh_settings()
        for box in (getattr(self, "chk_voice", None),
                    getattr(self, "chk_voice_home", None)):
            if box is not None and box.isChecked() != val:
                box.blockSignals(True)
                box.setChecked(val)
                box.blockSignals(False)
        if val and not speech.has_model():
            self.statusBar().showMessage(
                "录音已开启；中文识别模型还没下载，去「设置 → 录音」下载一次即可。", 9000)

    def _on_autotext_changed(self, *_a):
        self.cfg["auto_transcribe"] = self.chk_auto_text.isChecked()
        self._save_cfg()
        self.engine.refresh_settings()

    # ---------------- 录音回调 ----------------
    def _on_voice_state(self, active):
        self.overlay.set_voice_active(active)
        if active:
            self.statusBar().showMessage("录音中……讲解会被分到对应的步骤里。")

    def _on_voice_saved(self, info):
        n = len(info.get("segments") or [])
        if n:
            self.statusBar().showMessage(
                "录音已保存：共 %.1fs，切成 %d 段。" % (info.get("total") or 0, n), 8000)

    def _on_voice_text(self, row, text):
        """识别出文字后，让已打开的编辑器（同一份教程）同步刷新说明栏。"""
        g = self.engine.guide
        row = int(row)
        for ed in list(self.editors.values()):
            try:
                eg = getattr(ed, "guide", None)
                if eg is None:
                    continue
                if eg is not g:
                    if getattr(eg, "guid", None) != getattr(g, "guid", None):
                        continue
                    # 编辑器手里是另一份内存副本，先把最新说明同步过去
                    if 0 <= row < len(eg.steps) and 0 <= row < len(g.steps):
                        eg.steps[row].caption = g.steps[row].caption
                ed.refresh_caption(row, text)
            except Exception:
                pass

    def _set_storage(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 10, 20, 10)
        lay.setSpacing(14)
        t = QLabel("存储")
        t.setObjectName("SettingsTitle")
        lay.addWidget(t)
        row = QHBoxLayout()
        self.lbl_dir = QLabel(storage.guides_dir())
        self.lbl_dir.setStyleSheet("color:#4b5563;")
        self.lbl_dir.setTextInteractionFlags(Qt.TextSelectableByMouse)
        b1 = QPushButton("打开数据目录")
        b1.clicked.connect(lambda: QDesktopServices.openUrl(
            QUrl.fromLocalFile(storage.data_root())))
        b2 = QPushButton("修改存储位置")
        b2.clicked.connect(self._change_data_root)
        row.addWidget(self.lbl_dir, 1)
        row.addWidget(b1)
        row.addWidget(b2)
        lay.addLayout(row)
        note = QLabel("修改后可选择把现有教程一起迁移；配置保存在 %s。" % storage.DEFAULT_ROOT)
        note.setObjectName("Hint")
        note.setWordWrap(True)
        lay.addWidget(note)
        lay.addStretch(1)
        return w

    # ================= 录制（新建教程） =================
    def _start_recording(self):
        name = self.ed_name.text().strip()
        if not name:
            QMessageBox.information(self, "提示", "先给教程起个名字。")
            self.ed_name.setFocus()
            return
        guide = storage.Guide(
            name=name, category=self.cb_cat.currentText().strip() or "默认分类")
        guide.save()
        mode = AUTO if self.rb_auto.isChecked() else SEMI
        with_clip = bool(self.chk_clip_home.isChecked())
        self.switch_page(0)
        self.showMinimized()
        QTimer.singleShot(
            900, lambda: self._really_start(guide, mode, with_clip))

    def _really_start(self, guide, mode, record_clip=False):
        if record_clip:
            # 新建教程的「同时录屏」直接复用详细功能里验证顺畅的「本步录屏」：
            # 只跑一个 ClipRecorder（track_pages=True），边录边检测换页并生成步骤，
            # 不再并行启动 CaptureEngine + 全程录像，避免双抓屏/时间轴错位。
            self._start_editor_recording(guide)
            return
        self.engine.start(guide, mode)
        self.overlay.set_count(0)
        self.overlay.set_manual_paused(False)
        self.overlay.show()
        self.overlay.raise_()
        self.overlay.place_bottom_right()
        self._mask_refresh_later(60)
        hk = self.cfg.get("hotkeys", {})
        self.statusBar().showMessage(
            "录制中：%s（%s）· %s 结束 · %s 抓拍 · %s 录屏%s"
            % (guide.name, "全自动" if mode == AUTO else "半自动",
               hk.get("start_stop", "F9").upper(),
               hk.get("capture", "F10").upper(),
               hk.get("clip", "F8").upper(),
               " · 同时录屏中" if record_clip else ""))

    def _start_editor_recording(self, guide):
        """新建教程勾选「同时录屏」时，直接进入详细功能的「本步录屏」流程。"""
        self._open_editor(guide.guid)
        ed = self.editors.get(guide.guid)
        if ed is None:
            QMessageBox.warning(self, "无法开始录屏", "教程编辑器没有打开，请重试。")
            return False
        cfg = storage.load_config()
        # 与编辑器「本步录屏」默认选项一致：MP4、不限时长、跟随全局录屏设置。
        ed._clip_fmt = "mp4"
        ed._clip_seconds = None
        ed._clip_audio = bool(cfg.get("clip_audio", False))
        ed._clip_monitor = int(cfg.get("clip_monitor", 0) or 0)
        ed._clip_region = None
        ed._clip_region_clear = False
        ed._clip_enhance = {}
        ed._clip_new_step = True
        ed._begin_flow("准备本步录屏", ed._do_start_record)
        self.statusBar().showMessage(
            "本步录屏模式：倒计时后开始，边录边自动截步骤；点「结束」生成片段。", 8000)
        return True

    def _manual_shot(self):
        if self.engine.running:
            self.engine._manual_capture()

    def _toggle_capture_pause(self):
        """悬浮条「暂停/继续」：与录屏计时条共用一个状态（v2.14）。

        以前鼠标悬停也会暂停，两套状态互相覆盖：点「继续」时鼠标必然还在条子上，
        悬停立刻又按住 → 用户看到的就是"点了没反应"。现在悬停只上报
        （`_on_toolbar_hover` 记一笔），防误记由引擎的 `hover_check` 兜底。
        同时录屏时，暂停同时冻结截步骤与录像，两个工具条按钮保持同步。
        """
        if not self.engine.running:
            return
        self._set_session_pause(not getattr(self, "_session_paused", False))

    def _on_clip_bar_pause(self, on):
        """录屏计时条「暂停/继续」：把截图引擎和录像器一起冻结/恢复。"""
        self._set_session_pause(on)

    def _set_session_pause(self, on):
        """同时录屏 / 独立录屏共用的暂停状态：计时冻结、按钮同步。"""
        on = bool(on)
        if not ((getattr(self, "engine", None) and self.engine.running)
                or (getattr(self, "rec_lib", None) and self.rec_lib.running)):
            return
        if bool(getattr(self, "_session_paused", False)) == on:
            return
        self._session_paused = on
        if self.engine.running:
            self.engine.set_manual_pause(on)
            self.overlay.set_manual_paused(on)
        rec = (self.rec_lib if self.rec_lib.running
               else (self.engine.clip if self.engine.clip.running else None))
        if rec is not None:
            if on:
                rec.pause()
            else:
                rec.resume()
        self.clip_bar.set_paused(on)
        self.statusBar().showMessage(
            "录制已暂停（抓拍与录屏都停，计时冻结），点「继续」接着录。"
            if on else "继续录制（抓拍与录屏同步恢复）。", 5000)

    def _on_clip_bar_new_project(self):
        """录屏计时条「新开项目」：与教程悬浮条走同一个收尾接力流程。"""
        if self.engine.clip.running:
            self._capture_new_project()

    def _capture_new_project(self):
        """录制中「新开项目」：当前教程收尾落盘，立即新开一份接着录。"""
        if not self.engine.running:
            return
        g = self.engine.guide
        base = g.name if g else "新教程"
        cat = g.category if g else "默认分类"
        mode = self.engine.mode
        name, ok = QInputDialog.getText(self, "新开项目", "新教程名称：",
                                        text=base + " (2)")
        if not ok or not name.strip():
            self.statusBar().showMessage(
                "已取消新开，继续录制「%s」。" % base, 5000)
            return
        self._pending_new_project = (name.strip(), cat, mode,
                                     bool(self.engine._session_clip))
        self.engine.stop()      # 收尾后 _on_finished 里自动接力开新教程

    # ================= 高级截图（PixPin 式）/ 托盘 =================
    def _start_snap(self, mode: str = "rect", source: str = "hotkey"):
        """启动高级截图覆盖层（托盘 / 全局热键 / 抓拍库页共用入口）。"""
        if self.engine.running or self.rec_lib.running:
            hk = self.cfg.get("hotkeys", {})
            self.statusBar().showMessage(
                "正在录制：按「%s」可把当前画面抓拍成步骤；录制结束后再用高级截图。"
                % hk.get("clip_snap", "F7").upper(), 8000)
            return
        if self.snap_overlay is not None and self.snap_overlay.isVisible():
            self.snap_overlay.raise_()
            self.snap_overlay.activateWindow()
            return
        try:
            ov = SnapOverlay()
        except Exception as exc:
            print("[snap] 覆盖层创建失败:", exc)
            return
        ov.finished_ok.connect(self._on_snap_done)
        ov.ai_requested.connect(self._on_snap_ai)
        self.snap_overlay = ov
        if not ov.start(mode):
            self.statusBar().showMessage("截图失败：抓不到屏幕画面。", 6000)
            return
        self.statusBar().showMessage("高级截图：%s —— 拖拽选框，Esc 取消"
                                     % SNAP_MODE_LABELS.get(mode, mode), 6000)

    def _on_snap_done(self, rec: dict):
        if not rec:
            return
        try:
            self.snap_page.refresh()
        except Exception:
            pass
        self.statusBar().showMessage(
            "抓拍已存入抓拍库：%s（%d × %d）"
            % (rec.get("title") or "", rec.get("w") or 0, rec.get("h") or 0), 10000)

    def _on_snap_ai(self, kind: str, sid: str, png_path: str):
        """覆盖层请求 AI 识别（后台线程跑网络请求，不冻结覆盖层）。"""
        if not ai.is_ready():
            self.statusBar().showMessage(
                "AI 助手还没配置：去「设置 → AI 助手」开启并填好 Key 再用识别。", 10000)
            if self.snap_overlay is not None and self.snap_overlay.isVisible():
                self.snap_overlay.bar.set_info("AI 未配置（设置 → AI 助手）")
            return
        self._snap_ai_worker = _SnapAiWorker(kind, sid, png_path, self)
        self._snap_ai_worker.done.connect(self._on_snap_ai_done)
        self._snap_ai_worker.fail.connect(self._on_snap_ai_fail)
        self._snap_ai_worker.start()

    def _on_snap_ai_done(self, kind: str, sid: str, text: str):
        if sid:
            snaplib.set_ai(sid, kind, text)
        ov = self.snap_overlay
        if ov is not None and ov.isVisible():
            ov.ai_done(kind, sid, text)     # 覆盖层还开着：只提示，不打断标注
        else:
            dlg = SnapAiResultDialog(kind, text, self)
            dlg.exec()

    def _on_snap_ai_fail(self, kind: str, sid: str, msg: str):
        ov = self.snap_overlay
        if ov is not None and ov.isVisible():
            ov.bar.set_info("AI 识别失败：%s" % msg[:60])
        else:
            QMessageBox.warning(self, "AI 识别失败", msg)

    # ---------------- 系统托盘 ----------------
    def _build_tray(self):
        self.tray = QSystemTrayIcon(self)
        try:
            self.tray.setIcon(QIcon(icons.app_icon_path()))
        except Exception:
            pass
        self.tray.setToolTip("StepGuide 步骤宝 — 点图标截图，右键更多")
        menu = QMenu()
        menu.addAction("显示主窗口", self._show_from_tray)
        menu.addSeparator()
        m_snap = menu.addMenu("截图")
        for mode in ("rect", "window", "lasso", "full"):
            m_snap.addAction(SNAP_MODE_LABELS[mode],
                             lambda m=mode: self._start_snap(m, "tray"))
        menu.addAction("抓拍库", lambda: (self._show_from_tray(),
                                          self.switch_page(NAV_SNAPS)))
        menu.addSeparator()
        menu.addAction("退出", self._really_quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self._show_from_tray()

    def _show_from_tray(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def show_from_second_instance(self):
        """第二次启动被单实例挡住时，由它发消息过来把窗口弄出来。

        录制中不能弹主窗口（会被录进画面、还会抢焦点打断演示），只给个托盘气泡。
        """
        if getattr(self, "_quitting", False):
            return
        if getattr(self, "engine", None) is not None and self.engine.running:
            self._tray_tip("正在录制教程，主窗口暂不打开；按快捷键可继续操作。")
            return
        if getattr(self, "rec_lib", None) is not None and self.rec_lib.running:
            self._tray_tip("正在录屏，主窗口暂不打开；按快捷键可继续操作。")
            return
        self._show_from_tray()

    def _tray_tip(self, msg):
        tray = getattr(self, "tray", None)
        if tray is None:
            return
        try:
            tray.showMessage("StepGuide 步骤宝", msg,
                             QSystemTrayIcon.Information, 3000)
        except Exception:
            pass

    def _trim_if_hidden(self):
        """托盘态才回收内存。

        加这道检查是因为"关掉又立刻打开"太常见了：刚换出去的页马上又要换回来，
        白折腾还会让重开变慢。真在托盘里躺着（10 秒还没回来）才值得回收。
        """
        if getattr(self, "_quitting", False):
            return
        try:
            if self.isVisible():
                return
        except Exception:
            return
        self._trim_memory()

    def _trim_memory(self):
        """缩到托盘后把工作集还给系统：任务管理器里内存会明显掉下来。

        Windows 的 EmptyWorkingSet 只是把暂时用不到的页换到页面文件，不用时
        占着不放纯属浪费；用户再点开时按需换回来。配合丢一次 Qt 位图缓存
        和 GC，长期挂着也不涨。
        """
        try:
            from PySide6.QtGui import QPixmapCache
            QPixmapCache.clear()
        except Exception:
            pass
        try:
            import gc
            gc.collect()
        except Exception:
            pass
        if os.name != "nt":
            return
        try:
            import ctypes
            k32 = ctypes.WinDLL("kernel32")
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            hproc = k32.GetCurrentProcess()
            try:
                psapi = ctypes.WinDLL("psapi")
                psapi.EmptyWorkingSet.argtypes = [ctypes.c_void_p]
                if psapi.EmptyWorkingSet(hproc):
                    return
            except Exception:
                pass
            # 后备：SetProcessWorkingSetSize(-1, -1) 同样是"能换多少换多少"
            k32.SetProcessWorkingSetSize.argtypes = [
                ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t]
            k32.SetProcessWorkingSetSize(hproc, ctypes.c_size_t(-1), ctypes.c_size_t(-1))
        except Exception:
            pass

    def _really_quit(self):
        self._quitting = True
        try:
            self.tray.hide()
        except Exception:
            pass
        self.close()
        QApplication.quit()

    # ---------------- 全局截图热键 ----------------
    def _start_snap_listener(self):
        """常驻监听全局截图键（默认 F1）。录制中自动让位给 clip_snap。"""
        ln, self._snap_listener = getattr(self, "_snap_listener", None), None
        if ln is not None:
            try:
                ln.stop()
            except Exception:
                pass
        hk = self.cfg.get("hotkeys") or {}
        name = str(hk.get("snap", "f1") or "f1").lower()
        from ..core.capture import parse_hotkey
        target = parse_hotkey(name)
        if target is None:
            return

        def on_press(key, _target=target):
            try:
                if key == _target:
                    self.snap_hotkey.emit()
                    return
                ch = getattr(key, "char", None)
                tch = getattr(_target, "char", None)
                if ch and tch and ch.lower() == tch.lower():
                    self.snap_hotkey.emit()
            except Exception:
                pass

        self._snap_listener = keyboard.Listener(on_press=on_press)
        self._snap_listener.start()

    def _on_snap_hotkey(self):
        if getattr(self, "_quitting", False):
            return
        if self.rec_lib.running:
            # 独立录屏：全局截图键也走主功能抓拍（和计时条按钮一致）
            self.start_recording_snap(self._on_snap_done, mask=self.bar_mask)
            return
        if self.engine.running:
            return      # 教程录制有自己的抓拍键（clip_snap → 主功能抓拍）
        self._start_snap(str(self.cfg.get("snap_mode") or "rect"), "hotkey")


    def _pointer_over_toolbar(self) -> bool:
        """指针是否压在任一浮动工具条上（暂停录制的兜底判断）。"""
        for w in (getattr(self, "overlay", None), getattr(self, "clip_bar", None)):
            try:
                if w is not None and w.isVisible() and w.underMouse():
                    return True
            except Exception:
                pass
        return False

    # ================= 浮动工具条遮盖 =================
    def _on_toolbar_hover(self, on):
        """鼠标进出浮动条：只记一笔，**不再暂停录制**。

        以前"移上去就暂停"，问题是用户点「继续」时鼠标必然还在条上 → 悬停暂停
        立刻又把它按住，看起来就是"点了没反应"；而且状态文案一变条子宽度就变，
        右边缘扫过鼠标 → enter/leave 反复触发 → 条子抖动。
        防误记交给引擎自己的 _over_toolbar()（点工具条不会被记成步骤），
        暂停只由「暂停/继续」按钮决定。
        """
        self._toolbar_hover = bool(on)

    def _mask_refresh_now(self):
        """重新标定遮罩：隐藏浮动条抓 P、显示后抓 S，像素相减得到它的真实位置。

        必须针对"截图会截的那块屏"标定（cap_monitor）——帧是这块屏的本地像素，
        标定和贴片都在同一个像素空间里，才不会贴到画面里别的地方去。
        """
        if not getattr(self, "bar_mask", None) or not self.bar_mask.enabled:
            return 0
        self.bar_mask.stale = False          # 正要重标，标记先清
        if not self.bar_mask.rects():        # 工具条都没显示，没什么可挡的
            self.bar_mask.clear()
            self._mask_rects = []
            return 0
        self._masking = True
        try:
            mon = capture_monitor()
            if mon:
                self.bar_mask.set_frame_monitor(mon)
            ok = self.bar_mask.calibrate(mon)
        finally:
            self._masking = False
        self._mask_rects = self.bar_mask.rects()
        return 1 if ok else 0

    def _mask_refresh_later(self, delay=140):
        """延后一点再抓：等这帧截完、等控件尺寸真的落定。"""
        if not getattr(self, "bar_mask", None) or not self.bar_mask.enabled:
            return
        t = getattr(self, "_mask_timer", None)
        if t is None:
            t = QTimer(self)
            t.setSingleShot(True)
            t.timeout.connect(self._mask_refresh_now)
            self._mask_timer = t
        t.start(int(delay))

    def _on_capture_failed(self, msg):
        text = "这一步截图失败：%s" % (msg or "未知错误")
        self.statusBar().showMessage(text, 8000)
        try:
            self.overlay.flash()
        except Exception:
            pass

    def _on_step(self, info):
        g = self.engine.guide
        pages = len(g.steps) if g else 0
        clicks = g.click_count() if g else 0
        self.overlay.set_count(pages, clicks, merged=bool(info.get("merged")))
        # 底片过时（工具条挪了 / 桌面滚了）：趁这次交互赶紧重标一次，
        # 别等录制线程那个 3 秒限频 —— 这中间每帧都会贴错位置。
        mk = getattr(self, "bar_mask", None)
        if mk is not None and getattr(mk, "stale", False):
            mk.stale = False
            self._mask_refresh_later(120)
        if self.cfg.get("beep", True):
            self.overlay.flash()   # 仅视觉闪一下，声音由引擎异步播放

    def start_continue(self, guide, mode, insert_index, editor):
        if self.engine.running:
            QMessageBox.warning(self, "提示", "已有录制在进行中，请先结束。")
            return False
        self._continue_editor = editor
        self._continue_insert = insert_index
        self.engine.start(guide, mode, insert_index)
        self.overlay.set_count(len(guide.steps))
        self.overlay.show()
        self.overlay.raise_()
        self.overlay.place_bottom_right()
        self._mask_refresh_later(60)
        hk = self.cfg.get("hotkeys", {})
        self.statusBar().showMessage(
            "继续录制「%s」（%s模式）· %s 结束返回编辑器"
            % (guide.name, "全自动" if mode == AUTO else "半自动",
               hk.get("start_stop", "F9").upper()))
        return True

    def _reset_clip_bar(self):
        """收尾后把录屏计时条复位（按钮显隐 / 暂停态 / 新开项目提示）。"""
        if getattr(self, "_session_paused", False) and self.engine.running:
            # 点了「结束」提前停录像，但教程还在录：别把截步骤一直留在暂停里
            self._set_session_pause(False)
        self.clip_bar.hide()
        self.clip_bar.set_paused(False)
        self.clip_bar.btn_snap.setVisible(False)
        self.clip_bar.btn_pause.setVisible(False)
        self.clip_bar.btn_new.setVisible(False)
        self._session_paused = False

    def _on_clip_state(self, active):
        if active:
            # 与原「录屏」功能同一条计时条：暂停/继续、抓拍、结束全都在
            session = bool(getattr(self.engine, "_session_clip", False))
            self.clip_bar.btn_stop.setText("结束")
            self.clip_bar.btn_pause.setVisible(True)
            self.clip_bar.btn_new.setVisible(session)
            self.clip_bar.btn_snap.setVisible(True)
            self.clip_bar.btn_snap.setToolTip(
                "抓拍一步 → 存入当前教程（快捷键 F10 / clip_snap）")
            if session:
                self.clip_bar.set_tip(
                    "同时录屏 · 暂停冻结计时 / 抓拍一步 / 结束即收尾")
            else:
                self.clip_bar.set_tip(
                    "点「暂停」冻结计时 · 点「结束」或按录屏键停止")
            self.clip_bar.reset_pause()
            self.clip_bar.set_elapsed(0, self.engine.CLIP_SECONDS)
            self.clip_bar.show()
            self.clip_bar.raise_()
            self.clip_bar.place_top_center()
            self._mask_refresh_later(80)
        else:
            self._reset_clip_bar()

    def _on_clip_saved(self, info):
        self._reset_clip_bar()
        # 录完会立刻自动打开编辑器；录屏收尾（封装/合音轨）总慢半拍，
        # 这里把新插进来的录屏页刷出来并选中，不然用户以为没录上。
        guid = info.get("guid") or ""
        ed = self.editors.get(guid) if guid else None
        if ed is not None:
            try:
                n = len(ed.guide.steps) if ed.guide else 0
                row = max(0, int(info.get("idx") or 1) - 1)
                ed.reload(min(row, max(0, n - 1)))
            except Exception as exc:
                print("[clip] 编辑器刷新失败:", exc)
        if info.get("new_page"):
            if info.get("session"):
                self.statusBar().showMessage(
                    "全程录屏 %.1fs 已保存并对应到每一步（录屏页在步骤 %d）。"
                    % (info.get("duration", 0), info.get("idx", 0)))
            else:
                self.statusBar().showMessage(
                    "录屏片段 %.1fs 已单独成页（步骤 %d）。"
                    % (info.get("duration", 0), info.get("idx", 0)))
        else:
            self.statusBar().showMessage(
                "录屏片段 %.1fs 已叠加到步骤 %d。"
                % (info.get("duration", 0), info.get("idx", 0)))

    # ================= 独立录屏（「录屏」页） =================
    def _stop_active_clip(self):
        """计时条上的「结束」：谁的录屏在跑就停谁。"""
        if self.rec_lib.running:
            self.rec_lib.stop()
        else:
            self.engine.clip.stop()

    def _start_lib_record(self):
        """录屏页「录制新片段」：与教程无关，产物直接进素材库。"""
        if self.rec_lib.running:
            self.rec_lib.stop()
            return
        if self.engine.running:
            QMessageBox.information(
                self, "录制新片段",
                "正在录制教程，请先结束教程录制（%s）再单独录屏。"
                % self.cfg.get("hotkeys", {}).get("start_stop", "F9").upper())
            return
        if self._lib_busy:
            return
        self._lib_busy = True
        self._lib_return = self.tabs.currentIndex()
        self.statusBar().showMessage("准备录屏…（主窗口会暂时最小化）")
        self.showMinimized()
        QTimer.singleShot(700, self._really_lib_record)

    def _really_lib_record(self):
        cfg = storage.load_config()
        self.bar_mask.enabled = bool(cfg.get("mask_toolbar", True))
        try:
            fps = int(cfg.get("clip_fps", 12) or 12)
        except Exception:
            fps = 12
        self.clip_bar.btn_stop.setText("结束")
        self.clip_bar.set_tip("独立录屏 · 点「暂停」冻结计时 · 点「结束」停止")
        self.clip_bar.set_elapsed(0, 0)
        # 独立录屏也有暂停/继续和抓拍：抓出的图进抓拍库（不进任何教程）
        self.clip_bar.btn_pause.setVisible(True)
        self.clip_bar.btn_new.setVisible(False)
        self.clip_bar.reset_pause()
        self.clip_bar.btn_snap.setVisible(True)
        self.clip_bar.btn_snap.setToolTip(
            "抓拍当前画面 → 存入抓拍库（快捷键 %s）"
            % ((cfg.get("hotkeys") or {}).get("clip_snap", "f7").upper()))
        self.clip_bar.show()
        self.clip_bar.raise_()
        self.clip_bar.place_top_center()
        self._mask_refresh_later(80)
        self.rec_lib.start(
            None, self.engine.CLIP_SECONDS, fps, "mp4",
            audio=bool(cfg.get("clip_audio", False)),
            mask=self.bar_mask,
            cursor=bool(cfg.get("clip_cursor", True)),
            out_dir=cliplib.library_dir(),
            monitor=int(cfg.get("clip_monitor", 0) or 0),
            snap_key=str((cfg.get("hotkeys") or {}).get("clip_snap", "")))
        self.statusBar().showMessage(
            "录屏中…（片段会保存到素材库，随时点「结束」；「抓拍」存入抓拍库）")

    def _on_bar_snap(self):
        """录屏计时条「抓拍」：同时录屏抓一步进教程；独立录屏进抓拍库。"""
        if getattr(self, "engine", None) and self.engine.clip.running:
            self._manual_shot()
        elif self.rec_lib.running:
            self.start_recording_snap(self._on_snap_done, mask=self.bar_mask)

    def _on_session_snap_ui(self):
        """同时录屏时按 clip_snap 快捷键：同「抓拍」按钮，抓一步进教程。"""
        if self.engine.clip.running:
            self._manual_shot()

    def _on_lib_snap_ui(self):
        """独立录屏中按抓拍快捷键：同「抓拍」按钮，弹主功能高级截图。"""
        if self.rec_lib.running:
            self.start_recording_snap(self._on_snap_done, mask=self.bar_mask)

    def start_recording_snap(self, on_done, mask=None, on_closed=None):
        """录屏中的抓拍（v2.10 起统一走主功能）：弹高级截图覆盖层。

        on_done(rec)   收到入库记录（snaplib 记录，含 path/title/w/h）；
        on_closed()    覆盖层关闭时必调（保存和取消都会触发）；
        mask           当前录制上下文的 BarMask（编辑器录屏传编辑器自己的），
                       其 grab_clean 会真隐藏工具条再抓冻结帧；抓不到回落 mss。
        教程录制由编辑器接线（on_done 落新步骤），独立录屏落抓拍库。
        """
        if self.snap_overlay is not None and self.snap_overlay.isVisible():
            self.snap_overlay.raise_()
            self.snap_overlay.activateWindow()
            return
        try:
            ov = SnapOverlay()
        except Exception as exc:
            print("[snap] 录屏抓拍覆盖层创建失败:", exc)
            return
        ov.finished_ok.connect(on_done)
        ov.ai_requested.connect(self._on_snap_ai)
        if on_closed is not None:
            ov.cancelled.connect(on_closed)
        self.snap_overlay = ov
        grabber = mask.grab_clean if (mask is not None
                                      and hasattr(mask, "grab_clean")) else None
        if not ov.start("rect", grabber=grabber):
            self.statusBar().showMessage("抓拍失败：抓不到屏幕画面。", 6000)
            if on_closed is not None:
                on_closed()
            return
        self.statusBar().showMessage(
            "录屏抓拍：拖拽选框标注 → 保存（录屏不中断）。", 6000)

    def _on_lib_clip_done(self, info):
        self._reset_clip_bar()
        self._lib_busy = False
        self.showNormal()
        self.activateWindow()
        title = time.strftime("录屏 %m-%d %H:%M")
        rec_id = ""
        try:
            seg_names = list(info.get("segments") or [])
            if len(seg_names) <= 1:
                rec = cliplib.adopt_info(None, info, title=title)
                rec_id = rec.get("clip_id", "")
            else:
                # 超长录制自动分段：每段单独入库，按段号自动排序
                durs = list(info.get("seg_durs") or [])
                for k, name in enumerate(seg_names):
                    si = {"video": name, "gif": "", "poster": "",
                          "duration": float(durs[k]) if k < len(durs) else 0.0,
                          "voice": "", "audio_sec": 0.0,
                          "has_audio": info.get("has_audio", False),
                          "dir": info.get("dir", "")}
                    rec = cliplib.adopt_info(
                        None, si, title="%s 第%d段" % (title, k + 1))
                    rec_id = rec.get("clip_id", "") or rec_id
        except Exception as exc:
            print("[clips] 入库失败:", exc)
            rec_id = ""
        self.switch_page(NAV_CLIPS)
        try:
            self.clips_page.refresh(rec_id)
        except Exception:
            pass
        if rec_id:
            self.statusBar().showMessage(
                "录屏已存入素材库：%.1f 秒%s%s"
                % (info.get("duration", 0),
                   "，带声音" if info.get("has_audio") else "，无声",
                   ("，编码丢帧 %d 帧" % info["dropped"])
                   if info.get("dropped") else ""), 12000)
        else:
            self.statusBar().showMessage("录屏完成，但入库失败（文件仍在教程目录）。",
                                         12000)

    def _on_lib_clip_failed(self, msg):
        self._reset_clip_bar()
        self._lib_busy = False
        self.showNormal()
        self.activateWindow()
        QMessageBox.warning(self, "录屏失败", msg)
        self.statusBar().showMessage("录屏失败：%s" % msg, 10000)

    def _on_finished(self):
        self.overlay.hide()
        self._reset_clip_bar()
        self.showNormal()
        self.activateWindow()
        self.refresh_library()
        g = self.engine.guide

        cont = self._continue_editor
        ins = self._continue_insert
        self._continue_editor = None
        self._continue_insert = None
        if cont is not None:
            added = max(0, len(g.steps) - ins) if (g and ins is not None) else 0
            cont.resume_after_record(ins if g and g.steps else None)
            self.statusBar().showMessage(
                "继续录制结束：%s，新增 %d 步（插在原步骤 %d 之后）。"
                % (g.name if g else "", added, ins if ins is not None else 0))
            return

        if g and g.steps:
            self._open_editor(g.guid)
            self.statusBar().showMessage(
                "已生成教程「%s」，共 %d 步。" % (g.name, len(g.steps)))
        elif g:
            self.statusBar().showMessage("本次没有抓到步骤。")
        self.ed_name.clear()

        # ---- 「新开项目」接力：立即开一份新教程继续录 ----
        pend = self._pending_new_project
        self._pending_new_project = None
        if pend:
            name, cat, mode = pend[0], pend[1], pend[2]
            with_clip = bool(pend[3]) if len(pend) > 3 else False
            guide = storage.Guide(name=name, category=cat)
            guide.save()
            self.refresh_library()
            self._really_start(guide, mode, with_clip)
            self.statusBar().showMessage(
                "已新开教程「%s」，继续录制中。" % name, 8000)

    # ================= 资料库 =================
    def refresh_library(self):
        guides = storage.Guide.list_all()
        cats = sorted({g.category for g in guides})

        self.cat_list.blockSignals(True)
        self.cat_list.clear()
        self.cat_list.addItem("全部教程")
        for c in cats:
            self.cat_list.addItem(c)
        if self.cat_list.currentRow() < 0:
            self.cat_list.setCurrentRow(0)
        self.cat_list.blockSignals(False)
        cur = self.cat_list.currentItem()
        cat = cur.text() if cur else "全部教程"

        kw = self.ed_search.text().strip().lower() if hasattr(self, "ed_search") else ""
        rows = [g for g in guides
                if (cat in ("全部教程", "") or g.category == cat)
                and (not kw or kw in g.name.lower())]

        self.guide_list.clear()
        groups = [("今天", 0), ("最近 7 天", 7), ("最近 30 天", 30), ("更早", 10 ** 6)]
        buckets = {label: [] for label, _ in groups}
        now = time.time()
        for g in rows:
            try:
                ts = time.mktime(time.strptime(g.created, "%Y-%m-%d %H:%M:%S"))
                days = (now - ts) / 86400.0
            except Exception:
                days = 10 ** 7
            for label, lim in groups:
                if days <= lim:
                    buckets[label].append((days, g))
                    break
        for label, _ in groups:
            items = sorted(buckets[label], key=lambda x: x[0])
            if not items:
                continue
            text = "　%s（%d）" % (label, len(items))
            header = QListWidgetItem(text)
            header.setFlags(Qt.NoItemFlags)
            self.guide_list.addItem(header)
            hw = QLabel(text)
            hw.setObjectName("GroupItem")
            hw.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            hw.ensurePolished()
            # 表头高度按标签实际需要算（QSS 字号/内边距变了也不会再裁字）；
            # 多留 6px 是给条目分隔线和视觉呼吸，写死 30 在放大字体时会切掉字头。
            header.setSizeHint(QSize(0, max(30, hw.sizeHint().height() + 6)))
            self.guide_list.setItemWidget(header, hw)
            for _days, g in items:
                self._add_guide_row(g)

        keep = self.cb_cat.currentText()
        self.cb_cat.blockSignals(True)
        self.cb_cat.clear()
        self.cb_cat.addItems(cats or ["默认分类"])
        if keep:
            self.cb_cat.setCurrentText(keep)
        self.cb_cat.blockSignals(False)

    def _add_guide_row(self, g):
        item = QListWidgetItem()
        item.setData(Qt.UserRole, g.guid)
        item.setSizeHint(QSize(0, 44))
        self.guide_list.addItem(item)

        w = QWidget()
        w.setObjectName("GuideRow")
        # 让鼠标事件穿透这一行：单击选中 / Shift·Ctrl 多选 / 双击打开 都由列表自己处理
        w.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        h = QHBoxLayout(w)
        h.setContentsMargins(12, 6, 10, 6)
        name = QLabel("%s　（%s）" % (g.name, g.created))
        name.setObjectName("GuideName")
        h.addWidget(name)
        h.addStretch(1)
        cat = QLabel(g.category)
        cat.setObjectName("GuideDate")
        h.addWidget(cat)
        h.addSpacing(12)
        n = QLabel("%d 步" % len(g.steps))
        n.setObjectName("GuideDate")
        h.addWidget(n)
        h.addSpacing(12)
        self.guide_list.setItemWidget(item, w)

    def _guide_activated(self, item):
        """双击打开教程（单击只负责选中，方便多选）。"""
        guid = item.data(Qt.UserRole) if item is not None else None
        if guid:
            self._open_editor(guid)

    def _selected_guids(self):
        out = []
        for it in self.guide_list.selectedItems():
            guid = it.data(Qt.UserRole)
            if guid and guid not in out:
                out.append(guid)
        return out

    def _delete_selected_guides(self):
        """批量删除选中的教程；只选一份时走原来的单份确认文案。"""
        guids = self._selected_guids()
        if not guids:
            return
        if len(guids) == 1:
            self._delete_by_guid(guids[0])
            return
        names = []
        for guid in guids:
            g = storage.Guide.load(guid)
            names.append(g.name if g else guid)
        show = "、".join(names[:4]) + ("…" if len(names) > 4 else "")
        if QMessageBox.question(
                self, "批量删除教程",
                "确定删除这 %d 份教程吗？\n%s\n\n各自的截图、录屏与录音都会一起删除，"
                "此操作不可恢复。" % (len(guids), show)) != QMessageBox.Yes:
            return
        for guid in guids:
            w = self.editors.pop(guid, None)
            if w:
                w.on_close = None
                w.close()
            g = storage.Guide.load(guid)
            if g:
                g.delete()
        self.refresh_library()
        self.statusBar().showMessage("已删除 %d 份教程。" % len(guids), 6000)

    def _guide_menu(self, pos):
        item = self.guide_list.itemAt(pos)
        if not item or not item.data(Qt.UserRole):
            return
        # 右键点在已选中的行上 → 对整批选中项操作；否则先只选这一行
        if not item.isSelected():
            self.guide_list.clearSelection()
            item.setSelected(True)
        picked = self._selected_guids()
        multi = len(picked) > 1
        g = storage.Guide.load(item.data(Qt.UserRole))
        if not g:
            return
        menu = QMenu(self)
        if multi:
            menu.addAction("删除选中的 %d 份教程" % len(picked),
                           self._delete_selected_guides)
            menu.addSeparator()
        menu.addAction("打开编辑", lambda: self._open_editor(g.guid))
        menu.addAction("重命名 / 分类", lambda: self._rename_guide(g))
        menu.addSeparator()
        menu.addAction("导出 PPTX（含视频与讲解）", lambda: self._export_guide(g, "pptx"))
        menu.addAction("导出 PDF", lambda: self._export_guide(g, "pdf"))
        menu.addAction("导出 HTML 打包（zip）", lambda: self._export_guide(g, "htmlzip"))
        menu.addAction("导出 HTML 单文件", lambda: self._export_guide(g, "html"))
        menu.addSeparator()
        menu.addAction("打开文件夹", lambda: QDesktopServices.openUrl(
            QUrl.fromLocalFile(g.dir)))
        menu.addAction("删除", lambda: self._delete_by_guid(g.guid))
        menu.exec(self.guide_list.mapToGlobal(pos))

    def _create_guide(self):
        g = storage.Guide(name="New Guide（%s）" % time.strftime("%m-%d %H:%M"),
                          category=self.cb_cat.currentText().strip() or "默认分类")
        g.save()
        self.refresh_library()
        self._open_editor(g.guid)

    def _rename_guide(self, g):
        dlg = RenameDialog(g.name, g.category, storage.Guide.categories(), self)
        if dlg.exec() == QDialog.Accepted:
            g.name = dlg.ed_name.text().strip() or g.name
            g.category = dlg.cb_cat.currentText().strip() or "默认分类"
            g.save()
            self.refresh_library()

    def _delete_by_guid(self, guid):
        g = storage.Guide.load(guid)
        if not g:
            return
        if QMessageBox.question(self, "删除教程",
                                "确定删除「%s」及其 %d 张截图吗？此操作不可恢复。"
                                % (g.name, len(g.steps))) != QMessageBox.Yes:
            return
        w = self.editors.pop(g.guid, None)
        if w:
            w.on_close = None
            w.close()
        g.delete()
        self.refresh_library()

    def _open_editor(self, guid):
        w = self.editors.get(guid)
        if w is None:
            w = StepEditor(guid, on_close=self._editor_closed, host=self)
            w.navigate.connect(self._editor_navigate)
            self.editors[guid] = w
        w.setWindowOpacity(1.0)
        w.showNormal()
        w.raise_()
        w.activateWindow()
        w.reload()

    def _editor_navigate(self, where):
        """编辑器右上角「资料库 / 录屏 / 全局设置」→ 主窗口对应页面。"""
        self.switch_page({"library": NAV_LIBRARY, "clips": NAV_CLIPS,
                          "settings": NAV_SETTINGS}.get(where, NAV_SETTINGS))
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _editor_closed(self, guid):
        self.editors.pop(guid, None)
        self.refresh_library()

    def _export_guide(self, g, kind):
        if not g.steps:
            QMessageBox.information(self, "导出", "这份教程还没有步骤。")
            return
        filters, ext = EXPORT_FILTERS[kind]
        safe = "".join(c for c in g.name if c not in r'\/:*?"<>|').strip() or "教程"
        default_dir = os.path.join(os.path.expanduser("~"), "Desktop")
        if not os.path.isdir(default_dir):
            default_dir = os.path.expanduser("~")
        path, _ = QFileDialog.getSaveFileName(
            self, "导出 %s" % ext.lstrip(".").upper(),
            os.path.join(default_dir, safe + ext), filters)
        if not path:
            return
        try:
            self.statusBar().showMessage("正在导出……")
            if kind == "pptx":
                exporters.export_pptx(g, path)
            elif kind == "pdf":
                exporters.export_pdf(g, path)
            elif kind == "htmlzip":
                path = exporters.export_html(g, path, mode="package")
            else:
                path = exporters.export_html(g, path, mode="single")
        except Exception as exc:
            QMessageBox.critical(self, "导出失败", "导出时出错：\n%s" % exc)
            self.statusBar().showMessage("导出失败")
            return
        self.statusBar().showMessage("已导出：%s" % path)
        tip = "已导出：\n%s\n\n现在打开看看吗？" % path
        if kind == "htmlzip":
            tip += "\n\n（zip 内含 index.html 与 assets/，音频视频都在包里，解压后双击打开。）"
        if QMessageBox.question(self, "导出成功", tip) == QMessageBox.Yes:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    # ================= 存储 =================
    def _change_data_root(self):
        if self.engine.running:
            QMessageBox.information(self, "提示", "请先停止录制，再修改存储位置。")
            return
        start = storage.data_root()
        d = QFileDialog.getExistingDirectory(self, "选择教程存储位置", start)
        if not d:
            return
        if os.path.abspath(d) == os.path.abspath(start):
            QMessageBox.information(self, "提示", "新位置与当前存储位置相同。")
            return
        box = QMessageBox(self)
        box.setWindowTitle("修改存储位置")
        box.setIcon(QMessageBox.Question)
        box.setText("新的存储位置：\n%s\n\n现有教程要一起迁移过去吗？" % d)
        btn_move = box.addButton("迁移并切换", QMessageBox.AcceptRole)
        btn_switch = box.addButton("仅切换（不迁移）", QMessageBox.ActionRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is btn_move:
            migrate = True
        elif clicked is btn_switch:
            migrate = False
        else:
            return
        for w in list(self.editors.values()):
            w.on_close = None
            w.close()
        self.editors.clear()
        try:
            storage.set_data_root(d, migrate=migrate)
        except Exception as exc:
            QMessageBox.critical(self, "修改失败", "无法切换到该位置：\n%s" % exc)
            return
        self.lbl_dir.setText(storage.guides_dir())
        if hasattr(self, "lbl_data_tip"):
            self.lbl_data_tip.setText(
                "教程保存在：%s（可在「设置 → 存储」修改）" % storage.data_root())
        self.cfg = storage.load_config()
        self.refresh_library()
        self.statusBar().showMessage(
            "存储位置已切换为：%s%s" % (storage.data_root(), "（已迁移）" if migrate else ""))

    def closeEvent(self, e):
        # 关窗 → 最小化到托盘（托盘右键「退出」才真正退出）
        if not self._quitting and bool(self.cfg.get("min_to_tray", True)) \
                and getattr(self, "tray", None) is not None \
                and QSystemTrayIcon.isSystemTrayAvailable():
            e.ignore()
            self.hide()
            self.tray.showMessage(
                "StepGuide 步骤宝",
                "已最小化到系统托盘：左键打开，右键可直接截图。",
                QSystemTrayIcon.Information, 3000)
            # 在托盘里躺 10 秒还没回来 → 把闲置内存还给系统（回来就跳过）
            QTimer.singleShot(10000, self._trim_if_hidden)
            return
        if self.engine.running:
            self.engine.stop()
        for w in list(self.editors.values()):
            w.on_close = None
            w.close()
        self.overlay.close()
        self.clip_bar.close()
        ln = getattr(self, "_snap_listener", None)
        if ln is not None:
            try:
                ln.stop()
            except Exception:
                pass
        super().closeEvent(e)
