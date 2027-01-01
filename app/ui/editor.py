# -*- coding: utf-8 -*-
"""步骤编辑器（StepShot 风格）：

- 顶部功能区：开始 / 绘图工具 / 导出与发布
- 左栏：「继续录制」「补拍截图」大按钮 + 步骤缩略图列表
- 右侧：大图预览（可缩放）+ 标题 + 说明
- 状态条：第 X / N 步 · 缩放滑块
- 全程单窗口：标注内嵌、补拍/录屏时窗口透明
"""
import json
import os
import shutil
import time
import traceback

from PIL import Image
from PySide6.QtCore import QObject, QSize, Qt, QTimer, QThread, QUrl, Signal
from PySide6.QtGui import (QColor, QDesktopServices, QIcon, QImage,
                           QImageReader, QKeySequence, QPainter, QPixmap)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QColorDialog,
    QStyledItemDelegate, QStyle,
    QComboBox, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
    QInputDialog, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox,
    QPlainTextEdit, QProgressDialog, QPushButton, QScrollArea, QSizePolicy,
    QSlider, QSpinBox, QStackedWidget, QTabWidget, QToolButton, QVBoxLayout,
    QWidget,
)

from ..core import ai, ai_docs, cliplib, exporters, media, render, storage, voice
from ..core.annotate import annotate
from ..core.capture import AUTO, SEMI, grab_fullscreen
from ..core.mask import BarMask
from ..core import recorder as recorder_mod
from ..core.recorder import ClipRecorder
from ..core.render import render_step_qimage
from . import icons, pixmap_util, video_player
from .ai_widgets import (AiDocDialog, AiPreviewDialog, AiReviewDialog, AiWorker,
                         duplicate_candidates, job_chapters, job_clean,
                         job_dedup, job_polish, job_quiz, job_review,
                         job_summary, job_titles, job_transcribe)
from .annotate_window import AnnotationCanvas
from .overlay import ClipBar
from .page_canvas import PageCanvas
from .record_dialog import RecordOptionsDialog

# 功能区页签顺序（改顺序时只改这里，别处都用常量）
TAB_START, TAB_REC, TAB_DRAW, TAB_AI, TAB_EXPORT = 0, 1, 2, 3, 4

# 功能区统一尺寸（v2.4 紧凑化）。
# QTabWidget 的高度取「所有页里最高的那一页」，所以任何一页长高都会把
# 全部页签一起顶高——按钮、下拉、复选都必须守这个高度，否则整条功能区
# 白占一截（用户反馈「每个卡片都太高」）。
RB_H = 46           # 按钮 / 卡片行高
RB_W = 72           # 开始、导出页按钮宽
RB_TOOL_W = 52      # 绘图工具按钮宽（13 个挤一行）
RB_ICON = 18        # 图标边长
RB_ROW_H = 21       # 卡片里单行下拉/输入的高度

EXPORT_FILTERS = {
    "pptx": ("PowerPoint 演示文稿 (*.pptx)", ".pptx"),
    "pdf": ("PDF 文档 (*.pdf)", ".pdf"),
    "htmlzip": ("网页教程打包 (*.zip)", ".zip"),
    "html": ("网页单文件 (*.html)", ".html"),
}

ANNOT_TOOLS = [
    ("pointer", "near_me", "指针"),
    ("badge", "badge_dot", "编号点"),      # 改步骤编号（加/删/拖），不是画序号
    ("number", "format_list_numbered", "序号"),
    ("rect", "crop_square", "矩形框"),
    ("rect_fill", "rect_fill", "填充矩形"),
    ("ellipse", "circle", "椭圆"),
    ("ellipse_fill", "ellipse_fill", "填充椭圆"),
    ("line", "horizontal_rule", "直线"),
    ("arrow", "arrow_forward", "箭头"),
    ("path", "gesture", "手绘笔"),
    ("text", "text_fields", "文字"),
    ("tbox", "text_box", "文本框"),
    ("mosaic", "blur_on", "马赛克"),
    ("image", "add_photo_alternate", "插图"),
]


class _RibbonScroll(QScrollArea):
    """功能区页的横向滚动容器：窗口变窄时用滚轮就能翻到右边被藏起来的按钮。"""

    def wheelEvent(self, e):
        bar = self.horizontalScrollBar()
        if bar.maximum() > bar.minimum():
            step = e.angleDelta().y() or e.angleDelta().x()
            bar.setValue(bar.value() - step)
            e.accept()
            return
        super().wheelEvent(e)


class StepItemDelegate(QStyledItemDelegate):
    """步骤缩略图下面显示编号和标题。

    默认列表把文字画在图标右侧。左栏只有约 252px，图标宽 216px，
    「01  步骤 1」会被挤成「0...」，看不出是哪一步。
    """

    LABEL_H = 24

    def sizeHint(self, option, index):
        return QSize(228, 158)

    def paint(self, painter, option, index):
        opt = option
        self.initStyleOption(opt, index)
        text = opt.text
        icon = QIcon(opt.icon)
        opt.text = ""
        opt.icon = QIcon()
        widget = opt.widget
        style = widget.style() if widget is not None else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, widget)

        rect = option.rect.adjusted(8, 6, -8, -4)
        icon_h = max(1, rect.height() - self.LABEL_H)
        pm = QPixmap()
        if not icon.isNull():
            pm = icon.pixmap(QSize(216, 122))
        if not pm.isNull():
            x = rect.left() + max(0, (rect.width() - pm.width()) // 2)
            y = rect.top() + max(0, (icon_h - pm.height()) // 2)
            painter.drawPixmap(x, y, pm)
        painter.save()
        painter.setPen(option.palette.color(option.palette.ColorRole.Text))
        label_rect = rect.adjusted(0, icon_h, 0, 0)
        elided = option.fontMetrics.elidedText(text, Qt.ElideRight, label_rect.width())
        painter.drawText(label_rect, Qt.AlignHCenter | Qt.AlignVCenter, elided)
        painter.restore()


class StepList(QListWidget):
    """步骤列表：支持拖动换顺序（放完发 order_changed）与 Shift/Ctrl 多选。

    QListWidget 的 InternalMove 在不同 Qt 版本里是「删了再插」还是 moveRows
    并不一致，所以这里不监听 model 的 rowsMoved，统一在 dropEvent 里收尾，
    兼容性最好。
    """

    order_changed = Signal()
    delete_requested = Signal()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace) and self.selectedIndexes():
            self.delete_requested.emit()
            return
        super().keyPressEvent(e)

    def dropEvent(self, e):
        super().dropEvent(e)
        self.order_changed.emit()

    def dropMimeData(self, index, data, action):
        ok = super().dropMimeData(index, data, action)
        self.order_changed.emit()
        return ok


class _BakeWorker(QObject):
    """后台补画「第 N 步」徽标：录制时只记脏标记，不阻塞抓拍。"""
    done = Signal(int)

    def __init__(self, guide):
        super().__init__()
        self.guide = guide

    def run(self):
        try:
            n = render.rebake_pending(self.guide)
        except Exception:
            n = 0
        self.done.emit(n)


class StepEditor(QMainWindow):
    navigate = Signal(str)   # 右上角「资料库 / 全局设置」→ 主窗口切页
    def __init__(self, guide_guid: str, on_close=None, host=None):
        super().__init__()
        self.guid = guide_guid
        self.on_close = on_close
        self.host = host
        self.guide = storage.Guide.load(guide_guid)
        self.current = -1
        self.zoom = 100
        self._fit_mode = True   # 默认「适应窗口」，整页可见

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self._commit)

        self.recorder = ClipRecorder(self)
        self.clip_bar = ClipBar()
        # 录屏时把计时条从画面里抹掉（编辑器自己也会变成全透明，这条是兜底）
        self.bar_mask = BarMask().bind(self.clip_bar)
        self.bar_mask.enabled = bool(
            storage.load_config().get("mask_toolbar", True))
        self.recorder.tick.connect(self._on_rec_tick)
        self.recorder.finished.connect(self._on_rec_finished)
        self.recorder.failed.connect(self._on_rec_failed)
        # 录屏时点鼠标且页面变了 → 现场生成一步（不等录完）
        self.recorder.page_changed.connect(self._on_clip_page)
        # 录屏时点鼠标但页面没变 → 点击合并进当前页的现场步骤（编号叠加）
        self.recorder.page_clicked.connect(self._on_clip_click)
        # 录屏中抓拍（悬浮条按钮 / 抓拍快捷键）→ 主功能高级截图，
        # 确认后落成新步骤（v2.10 起不再由录制线程直接交帧）
        self.recorder.snap_ui_requested.connect(self._on_snap_ui)
        self.clip_bar.stop_requested.connect(self._on_bar_stop)
        self.clip_bar.snap_requested.connect(self._on_snap_clicked)
        self.clip_bar.pause_requested.connect(self._on_bar_pause)
        self.clip_bar.new_project_requested.connect(self._on_bar_new_project)
        # 录制中拖动计时条 → 遮罩必须跟着重标（v2.11.3）：否则贴片还停在
        # 标定时的旧位置，新位置整条露出 WDA 黑块（与主窗口同一套机制）
        self.clip_bar.moved.connect(self._mask_refresh_later)
        # 后台补徽标
        self._bake_thread = None
        self._bake_worker = None
        # 本次录屏会话现场新增的行 + 下一步插入位置
        self._clip_live = []
        self._clip_insert_row = None
        # 现场步骤创建时刻（切讲解录音用）+ 当前页对应的现场步骤行
        self._clip_events = []
        self._clip_page_row = None

        self._phase = None
        self._cd_action = None
        self._cd_left = 0
        self._prev_opacity = None
        self._clip_new_step = False
        self._clip_audio = False
        self._list_busy = False
        self._clip_seconds = None
        self._clip_fmt = "mp4"
        self._clip_monitor = -1      # -1 = 跟随设置里的「录哪块屏」
        self._canvas = None
        self._tool_buttons = {}
        self._thumb_cache = {}   # 缩略图缓存：(图路径, mtime, 内容指纹) -> QPixmap
        self._continue_insert = None

        self.setWindowTitle("步骤编辑 — StepGuide 步骤宝")
        self.resize(1220, 820)
        self.setMinimumSize(980, 660)
        self._build()

    # ================= 小部件 =================
    @staticmethod
    def _ribbon_scroll(page):
        """把一页功能区包进横向滚动条。

        标注编辑那一页按钮多、最小宽度一千三往上，QTabWidget 会把「所有页里
        最宽的那页」当成自己的最小宽度，于是窗口再也缩不小、右端按钮被裁掉。
        包一层横向滚动后：宽窗口照旧一屏显示，窄窗口自动出滚动条，谁都不裁。
        """
        sa = _RibbonScroll()
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.NoFrame)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        sa.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # QScrollArea 默认纵向 Expanding，会把功能区撑到占满剩余高度
        sa.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        sa.setStyleSheet("QScrollArea{background:transparent;}"
                         "QScrollArea>QWidget>QWidget{background:transparent;}")
        sa.setWidget(page)
        return sa

    def _fit_ribbon(self):
        """把功能区高度钉死 = 页签条 + 最高的一页 + 8px（留给横向滚动条）。

        不钉死的话：滚动页的最小高度会带上滚动条高度，QTabWidget 取「所有页
        最小的最大值」，功能区就多出一截空白；钉死之后每页高度一视同仁。
        """
        h = 0
        for i in range(self.ribbon.count()):
            sa = self.ribbon.widget(i)
            inner = sa.widget() if isinstance(sa, QScrollArea) else sa
            if inner is not None:
                h = max(h, inner.sizeHint().height())
        if h:
            self.ribbon.setFixedHeight(
                h + self.ribbon.tabBar().sizeHint().height() + 10)

    def _ribbon_btn(self, name, text, slot, color="#3f4a44"):
        b = QToolButton()
        b.setObjectName("RibbonBtn")
        b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        b.setIcon(icons.icon(name, color))
        b.setIconSize(QSize(RB_ICON, RB_ICON))
        b.setText(text)
        b.setFixedSize(RB_W, RB_H)
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(slot)
        return b

    @staticmethod
    def _vline():
        s = QFrame()
        s.setFrameShape(QFrame.VLine)
        s.setStyleSheet("color:#e2e8e4;")
        return s

    @staticmethod
    def _ribbon_spin(prefix, lo, hi, val, slot, suffix=""):
        """卡片里的紧凑数字框：定高一行，避免把整条功能区顶高。"""
        sp = QSpinBox()
        sp.setRange(lo, hi)
        sp.setValue(val)
        sp.setPrefix(prefix)
        sp.setSuffix(suffix)
        sp.setMinimumWidth(84)
        sp.setFixedHeight(RB_ROW_H)
        sp.valueChanged.connect(slot)
        return sp

    # ---------- 录屏选项的小下拉（格子排，省宽度） ----------
    def _cb_cursor_size(self, cfg0):
        self.cb_cursor_size = QComboBox()
        for val, label in ((20, "小"), (28, "中"), (36, "大")):
            self.cb_cursor_size.addItem(label, val)
        self.cb_cursor_size.setCurrentIndex(max(0, self.cb_cursor_size.findData(
            int(cfg0.get("clip_cursor_size", 28) or 28))))
        self.cb_cursor_size.setToolTip("光标 / 键帽在画面里的相对大小")
        self.cb_cursor_size.setFixedHeight(RB_ROW_H)
        self.cb_cursor_size.setMinimumWidth(76)
        self.cb_cursor_size.currentIndexChanged.connect(self._on_cursor_size_changed)
        return self.cb_cursor_size

    def _cb_keys_size(self, cfg0):
        self.cb_keys_size = QComboBox()
        for val, label in ((20, "小"), (26, "中"), (34, "大")):
            self.cb_keys_size.addItem(label, val)
        self.cb_keys_size.setCurrentIndex(max(0, self.cb_keys_size.findData(
            int(cfg0.get("clip_keys_size", 26) or 26))))
        self.cb_keys_size.setToolTip("快捷键键帽的字号（画面里的显示大小）")
        self.cb_keys_size.setFixedHeight(RB_ROW_H)
        self.cb_keys_size.setMinimumWidth(76)
        self.cb_keys_size.currentIndexChanged.connect(self._on_keys_size_changed)
        return self.cb_keys_size

    def _cb_fps(self, cfg0):
        self.cb_fps = QComboBox()
        for val, label in ((10, "10 帧"), (12, "12 帧"), (15, "15 帧"), (20, "20 帧")):
            self.cb_fps.addItem(label, val)
        self.cb_fps.setCurrentIndex(max(0, self.cb_fps.findData(
            int(cfg0.get("clip_fps", 12) or 12))))
        self.cb_fps.setToolTip("帧率越高动画越顺，文件也越大")
        self.cb_fps.setFixedHeight(RB_ROW_H)
        self.cb_fps.setMinimumWidth(76)
        self.cb_fps.currentIndexChanged.connect(self._on_clip_fps_changed)
        return self.cb_fps

    def _cb_quality(self, cfg0):
        self.cb_quality = QComboBox()
        for name in media.QUALITY_ORDER:
            self.cb_quality.addItem(media.QUALITY_PRESETS[name][0], name)
        self.cb_quality.setCurrentIndex(max(0, self.cb_quality.findData(
            media.quality_of(cfg0)["name"])))
        self.cb_quality.setToolTip(
            "录屏体积的总开关：\n"
            "· 体积优先 1280 宽 / CRF 30 —— 最省，只看流程用\n"
            "· 均衡 1600 宽 / CRF 28 —— 默认，界面文字仍清楚\n"
            "· 清晰 1920 宽 / CRF 24 —— 要放大看细节\n"
            "· 原画 屏幕原尺寸 / CRF 20 —— 近无损，体积最大")
        self.cb_quality.setFixedHeight(RB_ROW_H)
        self.cb_quality.setMinimumWidth(76)
        self.cb_quality.currentIndexChanged.connect(self._on_clip_quality_changed)
        return self.cb_quality

    def _build_ribbon_corner(self):
        """标签行右侧的常驻入口：资料库 / 录屏库 / 全局设置（随时可离开编辑器）。"""
        corner = QWidget()
        cl = QHBoxLayout(corner)
        cl.setContentsMargins(0, 0, 10, 2)
        cl.setSpacing(2)
        for name, icon, where in (("资料库", "library_books", "library"),
                                  ("录屏库", "videocam", "clips"),
                                  ("全局设置", "settings", "settings")):
            b = QToolButton()
            b.setObjectName("RibbonBtn")
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setIcon(icons.icon(icon))
            b.setIconSize(QSize(16, 16))
            b.setText(name)
            b.setToolTip("回到主窗口的%s" % name)
            b.setFixedHeight(30)
            b.setCursor(Qt.PointingHandCursor)
            b.setStyleSheet(
                "QToolButton{border:none; border-radius:4px; padding:2px 8px;}"
                "QToolButton:hover{background:#e3efe8;}")
            b.clicked.connect(lambda _c=False, w=where: self.navigate.emit(w))
            cl.addWidget(b)
        self.ribbon.setCornerWidget(corner, Qt.TopRightCorner)

    # ================= 界面 =================
    def _build(self):
        if not self.guide:
            central = QWidget()
            lay = QVBoxLayout(central)
            lay.addWidget(QLabel("教程不存在或已被删除。"))
            self.setCentralWidget(central)
            return

        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(10, 8, 10, 6)
        root.setSpacing(6)

        # ---------- 标题行 ----------
        head = QHBoxLayout()
        tl = QVBoxLayout()
        tl.setSpacing(0)
        self.lbl_name = QLabel(self.guide.name)
        self.lbl_name.setStyleSheet("font-size:18px; font-weight:700;")
        self.lbl_meta = QLabel("分类：%s · 共 %d 步 · %s" % (
            self.guide.category, len(self.guide.steps), self.guide.created))
        self.lbl_meta.setObjectName("Hint")
        tl.addWidget(self.lbl_name)
        tl.addWidget(self.lbl_meta)
        head.addLayout(tl)
        head.addStretch(1)
        root.addLayout(head)

        # ---------- 功能区（Ribbon） ----------
        self.ribbon = QTabWidget()
        self.ribbon.setObjectName("Ribbon")
        root.addWidget(self.ribbon)
        self._build_ribbon_corner()

        # --- 开始 ---
        page_start = QWidget()
        sl = QHBoxLayout(page_start)
        sl.setContentsMargins(8, 2, 8, 4)
        sl.setSpacing(2)
        sl.addWidget(self._ribbon_btn("fiber_manual_record", "继续录制",
                                      self._continue_record, "#d9534f"))
        sl.addWidget(self._vline())
        sl.addWidget(self._ribbon_btn("photo_camera", "补拍截图", self._flow_add_shot))
        sl.addWidget(self._ribbon_btn("add", "新建画布", self._add_canvas_page))
        sl.addWidget(self._ribbon_btn("videocam", "录屏新增", lambda: self._record_flow(True)))
        sl.addWidget(self._vline())
        sl.addWidget(self._ribbon_btn("restart_alt", "重截本步", self._flow_reshot))
        sl.addWidget(self._ribbon_btn("image", "替换图片", self._replace_image))
        sl.addWidget(self._ribbon_btn("videocam", "本步录屏", lambda: self._record_flow(False)))
        b_play0 = self._ribbon_btn("play_circle", "播放录屏", self._play_clip)
        b_play0.setToolTip("在软件内播放本步录屏（双击画面或 F11 全屏）")
        sl.addWidget(b_play0)
        sl.addWidget(self._vline())
        sl.addWidget(self._ribbon_btn("palette", "标识颜色", self._pick_marker_color))
        sl.addWidget(self._vline())
        self.btn_up = self._ribbon_btn("arrow_upward", "上移", lambda: self._move(-1))
        self.btn_down = self._ribbon_btn("arrow_downward", "下移", lambda: self._move(1))
        self.btn_del = self._ribbon_btn("delete", "删除本步", self._delete, "#d9534f")
        self.btn_del.setToolTip("删除选中页面（列表里 Shift / Ctrl 可多选，一次删多页）")
        for b in (self.btn_up, self.btn_down, self.btn_del):
            sl.addWidget(b)
        sl.addStretch(1)
        hint = QLabel("拖动列表可换顺序 · Shift / Ctrl 多选 · 双击进入标注")
        hint.setObjectName("Hint")
        sl.addWidget(hint)

        # --- 绘图工具 ---
        page_draw = QWidget()
        dl = QHBoxLayout(page_draw)
        dl.setContentsMargins(8, 2, 8, 4)
        dl.setSpacing(2)
        self._tool_group = QButtonGroup(self)
        self._tool_group.setExclusive(True)
        for key, ic, tip in ANNOT_TOOLS:
            b = QToolButton()
            b.setObjectName("RibbonBtn")
            b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            b.setIcon(icons.icon(ic))
            b._icon_name = ic                 # 选中时按这个重新着色
            b.setIconSize(QSize(RB_ICON, RB_ICON))
            b.setText(tip)
            b.setToolTip(tip)
            # 4 个字（填充矩形/填充椭圆）按字数加宽，别让它们显示成「填…形」
            b.setFixedSize(max(RB_TOOL_W, 12 + 12 * len(tip)), RB_H)
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _c=False, k=key: self._set_tool(k))
            self._tool_group.addButton(b)
            self._tool_buttons[key] = b
            dl.addWidget(b)
        # 序号直接落点、手绘笔一笔成形，都不需要拖拽，给一句提示
        self._tool_buttons["number"].setToolTip(
            "点一下落一个序号（1、2、3…自动递增，删掉再点不会重号）")
        self._tool_buttons["path"].setToolTip("按住拖动，画一笔自由曲线")
        self._tool_buttons["badge"].setToolTip(
            "改步骤编号（不是画序号）：点一下加一个编号，自动接在最后；"
            "指针工具下点中编号可拖动、按 Delete 删掉，后面的编号自动往前排")
        self._tool_buttons["rect_fill"].setToolTip("带填充色的矩形（填充色可单独设置）")
        self._tool_buttons["ellipse_fill"].setToolTip("带填充色的椭圆（填充色可单独设置）")
        dl.addWidget(self._vline())
        self.btn_color = QToolButton()
        self.btn_color.setObjectName("RibbonBtn")
        self.btn_color.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        self.btn_color.setIcon(icons.icon("palette", "#e74c3c"))
        self.btn_color.setIconSize(QSize(RB_ICON, RB_ICON))
        self.btn_color.setText("颜色")
        self.btn_color.setFixedSize(RB_TOOL_W, RB_H)
        self.btn_color.setToolTip("线条 / 文字 / 序号的颜色")
        self.btn_color.clicked.connect(self._pick_color)
        dl.addWidget(self.btn_color)

        self.btn_fill = QToolButton()
        self.btn_fill.setObjectName("RibbonBtn")
        self.btn_fill.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        self.btn_fill.setIcon(icons.icon("format_color_fill", "#ffd54f"))
        self.btn_fill.setIconSize(QSize(RB_ICON, RB_ICON))
        self.btn_fill.setText("填充色")
        self.btn_fill.setFixedSize(RB_TOOL_W, RB_H)
        self.btn_fill.setToolTip("填充图形（矩形 / 椭圆）的填充颜色")
        self.btn_fill.clicked.connect(self._pick_fill_color)
        dl.addWidget(self.btn_fill)

        vw = QWidget()
        vl = QVBoxLayout(vw)
        vl.setContentsMargins(4, 1, 4, 1)
        vl.setSpacing(2)
        self.sp_width = self._ribbon_spin("线宽 ", 1, 24, 4, self._width_changed)
        self.sp_font = self._ribbon_spin("字号 ", 10, 96, 32, self._font_changed)
        vl.addWidget(self.sp_width)
        vl.addWidget(self.sp_font)
        dl.addWidget(vw)

        vw2 = QWidget()
        vl2 = QVBoxLayout(vw2)
        vl2.setContentsMargins(4, 1, 4, 1)
        vl2.setSpacing(2)
        self.sp_badge = self._ribbon_spin("序号 ", 16, 200, 46, self._badge_changed)
        self.sp_badge.setToolTip("序号的圆标大小（像素）")
        self.sp_alpha = self._ribbon_spin("填充 ", 5, 100, 43, self._alpha_changed,
                                          suffix=" %")
        self.sp_alpha.setToolTip("填充图形的透明度（越小越透）")
        vl2.addWidget(self.sp_badge)
        vl2.addWidget(self.sp_alpha)
        dl.addWidget(vw2)

        dl.addWidget(self._vline())
        dl.addWidget(self._ribbon_btn("undo", "撤销", self._annot_undo))
        self.btn_selall = self._ribbon_btn("select_all", "全选", self._ann_select_all)
        self.btn_selall.setToolTip("选中本页所有标注（Ctrl+A），可整组移动 / 删除")
        dl.addWidget(self.btn_selall)
        dl.addWidget(self._ribbon_btn("delete", "删除选中", self._ann_delete, "#d9534f"))
        dl.addStretch(1)
        self.btn_annot_cancel = QPushButton(" 取消")
        self.btn_annot_cancel.setIcon(icons.icon("close"))
        self.btn_annot_cancel.clicked.connect(lambda: self._finish_annot(False))
        self.btn_annot_ok = QPushButton(" 完成")
        self.btn_annot_ok.setObjectName("Primary")
        self.btn_annot_ok.setIcon(icons.icon("check", "#ffffff"))
        self.btn_annot_ok.clicked.connect(lambda: self._finish_annot(True))
        dl.addWidget(self.btn_annot_cancel)
        dl.addWidget(self.btn_annot_ok)

        # --- 导出与发布 ---
        page_export = QWidget()
        el = QHBoxLayout(page_export)
        el.setContentsMargins(8, 2, 8, 4)
        el.setSpacing(2)
        self.btn_pptx = self._ribbon_btn("slideshow", "PPTX", lambda: self._export("pptx"))
        self.btn_pdf = self._ribbon_btn("picture_as_pdf", "PDF", lambda: self._export("pdf"))
        self.btn_html = self._ribbon_btn("folder_zip", "HTML 打包", lambda: self._export("htmlzip"))
        self.btn_html1 = self._ribbon_btn("html", "HTML 单页", lambda: self._export("html"))
        for b in (self.btn_pptx, self.btn_pdf, self.btn_html, self.btn_html1):
            el.addWidget(b)
        self.btn_html.setToolTip("打包成 zip：index.html + assets/（图片、MP4、录音），音视频走真实文件")
        self.btn_html1.setToolTip("单个 html：所有资源内嵌，适合单页存档或贴到聊天里")
        el.addWidget(self._vline())
        self.btn_reload = self._ribbon_btn("undo", "重新载入", self.reload)
        self.btn_folder = self._ribbon_btn("folder", "打开文件夹", self._open_folder)
        el.addWidget(self.btn_reload)
        el.addWidget(self.btn_folder)
        el.addStretch(1)
        tip = QLabel("PPT 内嵌可播放视频（带声音）与讲解音频 · HTML 打包含资源 · PDF 一步一页")
        tip.setObjectName("Hint")
        el.addWidget(tip)

        # --- 录屏（大类：录制 / 片段 / 选项）---
        page_rec = QWidget()
        rl = QHBoxLayout(page_rec)
        rl.setContentsMargins(8, 2, 8, 4)
        rl.setSpacing(2)
        self.btn_rec_new = self._ribbon_btn("videocam", "录屏新画布",
                                            lambda: self._record_flow(True), "#1d8a52")
        self.btn_rec_new.setToolTip(
            "录一段操作动画，**单独占一页画布**（视频铺满整页）")
        rl.addWidget(self.btn_rec_new)
        self.btn_rec_here = self._ribbon_btn("add", "叠到本页",
                                             lambda: self._record_flow(False))
        self.btn_rec_here.setToolTip("录一段动画，叠在当前页截图的右下角（小窗）")
        rl.addWidget(self.btn_rec_here)
        rl.addWidget(self._ribbon_btn("fiber_manual_record", "继续录制",
                                      self._continue_record, "#d9534f"))
        self.btn_clip_pick = self._ribbon_btn("library_books", "选用片段",
                                              self._pick_clip, "#1d8a52")
        self.btn_clip_pick.setToolTip(
            "从录屏素材库里挑一段插进教程（可以只取其中一段），不用现场重录")
        rl.addWidget(self.btn_clip_pick)
        rl.addWidget(self._vline())
        rl.addWidget(self._ribbon_btn("close", "结束录制", self._stop_record, "#d9534f"))
        self.btn_rec_play = self._ribbon_btn("play_circle", "播放", self._play_clip)
        self.btn_rec_play.setToolTip("在软件内播放（双击画面或 F11 全屏，Esc 返回）")
        rl.addWidget(self.btn_rec_play)
        self.btn_rec_split = self._ribbon_btn("blank_page", "拆成独立页",
                                             self._clip_to_page)
        self.btn_rec_split.setToolTip("把本页的录屏搬到新的画布页，视频独占整页")
        rl.addWidget(self.btn_rec_split)
        rl.addWidget(self._ribbon_btn("delete", "移除录屏", self._remove_clip))
        self.btn_clip_del = self._ribbon_btn("folder_zip", "删除片段",
                                             self._delete_clip_from_lib)
        self.btn_clip_del.setToolTip(
            "从录屏素材库里把这段视频删掉（连文件一起删）；"
            "如果别的教程/别的页还在用它，会先告诉你再让你决定")
        rl.addWidget(self.btn_clip_del)
        rl.addWidget(self._vline())

        # 选项：两行格子排（复选框和下拉同一格），高度守 RB_H，别把功能区顶高
        cfg0 = storage.load_config()
        ov = QWidget()
        ol = QVBoxLayout(ov)
        ol.setContentsMargins(4, 1, 4, 1)
        ol.setSpacing(0)

        self.chk_cursor = QCheckBox("画光标")
        self.chk_cursor.setChecked(bool(cfg0.get("clip_cursor", True)))
        self.chk_cursor.setToolTip(
            "抓屏本身不含光标，勾上后按光标真实位置画箭头，点击处还会闪光圈")
        self.chk_cursor.stateChanged.connect(self._on_clip_cursor_toggled)
        self.chk_cursor.setFixedHeight(RB_ROW_H)

        self.chk_keys = QCheckBox("快捷键键帽")
        self.chk_keys.setChecked(bool(cfg0.get("clip_keys", True)))
        self.chk_keys.setToolTip(
            "录制时把你按下的组合键（如 Ctrl + Shift + S）画成键帽贴在左下角，"
            "2 秒后淡出——看视频的人不用猜你按了什么")
        self.chk_keys.stateChanged.connect(self._on_clip_keys_toggled)
        self.chk_keys.setFixedHeight(RB_ROW_H)

        grid = QGridLayout()
        grid.setHorizontalSpacing(4)
        grid.setVerticalSpacing(2)
        grid.addWidget(self.chk_cursor, 0, 0)
        grid.addWidget(QLabel("光标"), 0, 1)
        grid.addWidget(self._cb_cursor_size(cfg0), 0, 2)
        grid.addWidget(QLabel("帧率"), 0, 3)
        grid.addWidget(self._cb_fps(cfg0), 0, 4)
        grid.addWidget(self.chk_keys, 1, 0)
        grid.addWidget(QLabel("键帽"), 1, 1)
        grid.addWidget(self._cb_keys_size(cfg0), 1, 2)
        grid.addWidget(QLabel("画质"), 1, 3)
        grid.addWidget(self._cb_quality(cfg0), 1, 4)
        grid.setColumnMinimumWidth(1, 26)
        grid.setColumnMinimumWidth(3, 26)
        ol.addLayout(grid)
        rl.addWidget(ov)

        rl.addStretch(1)
        rec_hint = QLabel("录屏默认单独占一页画布 · 视频独占整页\n"
                          "需要小窗演示时用「叠到本页」")
        rec_hint.setObjectName("Hint")
        rec_hint.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        rl.addWidget(rec_hint, 1)

        # ---------- AI 助手 ----------
        page_ai = QWidget()
        page_ai.setMinimumWidth(0)
        al = QVBoxLayout(page_ai)
        al.setContentsMargins(8, 2, 8, 2)
        al.setSpacing(0)

        # v2.4：单行 9 按钮（原来两行会把整条功能区顶到 120+ 高）。
        # 布局要点：状态标签必须用 Ignored 的横向策略，否则那串
        # 「已接入 xxx（模型）· 纯文本」会把最小宽度撑到窗口之外（v2.3 教训）。
        arow = QHBoxLayout()
        arow.setSpacing(4)
        arow.setContentsMargins(0, 0, 0, 0)
        for ic, text, slot, tip in (
                ("text_fields", "润色本页", self._ai_polish_current,
                 "AI 重写本页的标题与说明，写完先预览再应用"),
                ("format_list_numbered", "润色全教程", self._ai_polish_all,
                 "AI 逐页重写标题与说明（可开「上帝之眼」看着截图写），"
                 "写完先预览再应用"),
                ("title", "提炼步骤名", self._ai_titles,
                 "AI 通读全部步骤，给每步提炼一个简短准确的步骤名，"
                 "只改步骤名不动说明"),
                ("text_box", "教程摘要", self._ai_summary,
                 "AI 通读全部步骤，写一段放封面/网页头部的教程简介"),
                ("select_all", "智能去重", self._ai_dedup,
                 "本地先找出画面几乎相同的连续页，AI 确认哪些能合并，"
                 "合并前先预览"),
                ("fact_check", "教程质检", self._ai_review,
                 "AI 通读全教程，挑出缺步骤/跳跃/文案与画面对不上/"
                 "叫法不一致的地方，给一份能点着跳过去的问题清单"),
                ("bookmarks", "自动分章", self._ai_chapters,
                 "把长教程按操作阶段分章（准备/设置/运行/查看结果），"
                 "导出的网页会自动生成章节目录"),
                ("quiz", "出考题", self._ai_quiz,
                 "根据教程出培训考核题（选择题 + 答案），导出网页时附在末尾"),
                ("record_voice_over", "整理讲解", self._ai_clean,
                 "把语音转写出来的口语原文（含错别字、语气词）"
                 "整理成通顺的书面说明，先预览再应用")):
            b = self._ribbon_btn(ic, text, slot, "#7a4fd0")
            b.setToolTip(tip)
            arow.addWidget(b)
        arow.addStretch(1)
        self._ai_hint = QLabel("")
        self._ai_hint.setObjectName("Hint")
        self._ai_hint.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._ai_hint.setMinimumWidth(60)
        arow.addWidget(self._ai_hint, 1)
        al.addLayout(arow)
        self._refresh_ai_hint()

        for page, name in ((page_start, "开始"), (page_rec, "录屏"),
                           (page_draw, "标注编辑"), (page_ai, "AI 助手"),
                           (page_export, "导出与发布")):
            self.ribbon.addTab(self._ribbon_scroll(page), name)
        self._fit_ribbon()
        self._tab_busy = False
        self.ribbon.currentChanged.connect(self._on_ribbon_changed)

        # ---------- 主体 ----------
        body = QHBoxLayout()
        body.setSpacing(10)

        left = QWidget()
        left.setFixedWidth(252)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(8)
        self.btn_continue_big = QPushButton("  继续录制")
        self.btn_continue_big.setObjectName("SideBtn")
        self.btn_continue_big.setIcon(icons.icon("fiber_manual_record", "#ffffff"))
        self.btn_continue_big.setIconSize(QSize(18, 18))
        self.btn_continue_big.setCursor(Qt.PointingHandCursor)
        self.btn_continue_big.clicked.connect(self._continue_record)
        ll.addWidget(self.btn_continue_big)

        self.btn_add_shot = QPushButton("  补拍截图")
        self.btn_add_shot.setObjectName("SideBtn")
        self.btn_add_shot.setIcon(icons.icon("photo_camera", "#1d8a52"))
        self.btn_add_shot.setIconSize(QSize(18, 18))
        self.btn_add_shot.setCursor(Qt.PointingHandCursor)
        self.btn_add_shot.clicked.connect(self._flow_add_shot)
        ll.addWidget(self.btn_add_shot)

        self.list = StepList()
        self.list.setObjectName("GuideList")
        self.list.setIconSize(QSize(216, 122))
        self.list.setItemDelegate(StepItemDelegate(self.list))
        self.list.setSpacing(0)
        # 拖动换顺序 + Shift/Ctrl 多选
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.setDragDropMode(QAbstractItemView.InternalMove)
        self.list.setDefaultDropAction(Qt.MoveAction)
        self.list.setDragEnabled(True)
        self.list.setAcceptDrops(True)
        self.list.setDropIndicatorShown(True)
        self.list.setToolTip("拖动可调整页面顺序 · Shift / Ctrl 多选 · 双击进入标注编辑")
        self.list.order_changed.connect(self._on_rows_moved)
        self.list.delete_requested.connect(self._delete)
        ll.addWidget(self.list, 1)

        self.btn_new_canvas = QPushButton("  新建画布")
        self.btn_new_canvas.setObjectName("SideBtn")
        self.btn_new_canvas.setIcon(icons.icon("add", "#1d8a52"))
        self.btn_new_canvas.setIconSize(QSize(18, 18))
        self.btn_new_canvas.setCursor(Qt.PointingHandCursor)
        self.btn_new_canvas.setToolTip(
            "在当前步之后插入一张空白画布页（16:9，可放图片 / 视频 / 标注）")
        self.btn_new_canvas.clicked.connect(self._add_canvas_page)
        ll.addWidget(self.btn_new_canvas)
        body.addWidget(left)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(8)

        # ---- 图层面板：画布 / 截图 / 录屏 / 标注 ----
        rl.addWidget(self._build_layer_bar())

        self.stack = QStackedWidget()
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(False)
        self.scroll.setAlignment(Qt.AlignCenter)
        self.scroll.setStyleSheet("QScrollArea{border:1px solid #e2e8e4;"
                                  "border-radius:10px;background:#eef1ef;}")
        self.page = PageCanvas()
        self.page.changed.connect(self._on_page_changed)
        self.page.layer_selected.connect(self._on_layer_selected)
        self.page.annotate_requested.connect(self._enter_annot)
        self.page.clip_play_requested.connect(self._play_clip)
        self.page.wheel_page.connect(self._wheel_page)
        self.page.setToolTip("拖动移动图层 · 拖四角缩放 · 双击截图进入标注 · 滚轮翻页")
        self.scroll.setWidget(self.page)
        self.stack.addWidget(self.scroll)
        rl.addWidget(self.stack, 1)

        self.edit_title = QLineEdit()
        self.edit_title.setPlaceholderText("Type title Here —— 这一步在做什么？")
        rl.addWidget(self.edit_title)
        self.edit_cap = QPlainTextEdit()
        self.edit_cap.setPlaceholderText("补充说明（可选）：填参数、注意事项、常见错误……")
        self.edit_cap.setFixedHeight(72)
        rl.addWidget(self.edit_cap)

        # ---- 讲解录音：试听 / 转文字 ----
        vrow = QHBoxLayout()
        vrow.setSpacing(6)
        self.lbl_voice = QLabel("")
        self.lbl_voice.setObjectName("Hint")
        self.lbl_voice.setWordWrap(True)
        vrow.addWidget(self.lbl_voice, 1)
        self.btn_vplay = QPushButton(" 试听")
        self.btn_vplay.setIcon(icons.icon("play_arrow", "#3c4a42"))
        self.btn_vplay.setCursor(Qt.PointingHandCursor)
        self.btn_vplay.setToolTip("播放本页对应的讲解录音")
        self.btn_vplay.clicked.connect(self._play_voice)
        self.btn_vtext = QPushButton(" 录音转文字")
        self.btn_vtext.setIcon(icons.icon("mic", "#3c4a42"))
        self.btn_vtext.setCursor(Qt.PointingHandCursor)
        self.btn_vtext.setToolTip("把本页录音识别成文字，追加到上面的说明栏\n"
                                  "识别引擎在「设置 → 录音」里选：本机 vosk 或大模型 API")
        self.btn_vtext.clicked.connect(self._voice_to_text)
        self.btn_vall = QPushButton(" 全部转写")
        self.btn_vall.setIcon(icons.icon("mic", "#3c4a42"))
        self.btn_vall.setCursor(Qt.PointingHandCursor)
        self.btn_vall.setToolTip("把全教程所有讲解录音一次识别完（长教程建议用大模型识别）")
        self.btn_vall.clicked.connect(self._transcribe_all)
        vrow.addWidget(self.btn_vplay)
        vrow.addWidget(self.btn_vtext)
        vrow.addWidget(self.btn_vall)
        rl.addLayout(vrow)
        self.lbl_info = QLabel("")
        self.lbl_info.setObjectName("Hint")
        rl.addWidget(self.lbl_info)
        self.lbl_layer = QLabel("")
        self.lbl_layer.setObjectName("Hint")
        rl.addWidget(self.lbl_layer)
        body.addWidget(right, 1)

        root.addLayout(body, 1)
        self.setCentralWidget(central)

        # ---------- 状态条 ----------
        self.lbl_pos = QLabel("第 0 / 0 步")
        self.statusBar().addWidget(self.lbl_pos)
        self.statusBar().showMessage("编辑内容自动保存 · 双击缩略图进入标注")
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(10, 200)
        self.slider.setValue(100)
        self.slider.setFixedWidth(160)
        self.slider.valueChanged.connect(self._zoom_changed)
        self.lbl_zoom = QLabel("100%")
        self.statusBar().addPermanentWidget(QLabel("缩放"))
        self.statusBar().addPermanentWidget(self.slider)
        self.statusBar().addPermanentWidget(self.lbl_zoom)

        self.list.currentRowChanged.connect(self._select)
        self.list.doubleClicked.connect(lambda _i: self._enter_annot())
        self.edit_title.editingFinished.connect(self._commit)
        self.edit_cap.textChanged.connect(lambda: self._save_timer.start(500))

        self.reload()

    # ================= 图层面板 =================
    def _build_layer_bar(self):
        bar = QFrame()
        bar.setObjectName("LayerBar")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(8, 4, 8, 4)
        lay.setSpacing(6)

        self.layer_btns = {}
        self.layer_group = QButtonGroup(self)
        self.layer_group.setExclusive(True)
        specs = [("canvas", "palette", "画布"),
                 ("shot", "image", "截图"),
                 ("clip", "videocam", "录屏"),
                 ("annot", "draw", "标注")]
        for key, ic, label in specs:
            b = QToolButton()
            b.setObjectName("LayerBtn")
            b.setText(" %s" % label)
            b.setIcon(icons.icon(ic, "#3c4a42"))
            b.setIconSize(QSize(15, 15))
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _c=False, k=key: self._on_layer_click(k))
            # 选中时图标转白，和绿色胶囊底一致
            b.toggled.connect(
                lambda on, btn=b, ic=ic: btn.setIcon(
                    icons.icon(ic, "#ffffff" if on else "#3c4a42")))
            self.layer_group.addButton(b)
            self.layer_btns[key] = b
            lay.addWidget(b)
        self.layer_btns["shot"].setChecked(True)

        lay.addStretch(1)
        self.btn_fit = QPushButton("适应窗口")
        self.btn_fit.setObjectName("LayerAct")
        self.btn_fit.setCursor(Qt.PointingHandCursor)
        self.btn_fit.setToolTip("整页缩放到刚好可见（拖动下方缩放滑块可手动放大）")
        self.btn_fit.clicked.connect(self._fit_window)
        lay.addWidget(self.btn_fit)
        self.act_stack = QStackedWidget()
        self.act_stack.addWidget(self._acts_canvas())
        self.act_stack.addWidget(self._acts_shot())
        self.act_stack.addWidget(self._acts_clip())
        self.act_stack.addWidget(self._acts_annot())
        lay.addWidget(self.act_stack)
        return bar

    def _act_btn(self, parent, text, slot, tip=""):
        b = QPushButton(text)
        b.setObjectName("LayerAct")
        b.setCursor(Qt.PointingHandCursor)
        if tip:
            b.setToolTip(tip)
        b.clicked.connect(slot)
        return b

    def _acts_canvas(self):
        w = QWidget()
        l = QHBoxLayout(w)
        l.setContentsMargins(0, 0, 0, 0)
        l.setSpacing(6)
        l.addWidget(self._act_btn(w, "画布尺寸…", self._canvas_size_dialog,
                                  "整页画布的宽高"))
        l.addWidget(self._act_btn(w, "底色…", self._canvas_bg_dialog))
        l.addWidget(self._act_btn(w, "贴合截图尺寸", self._canvas_fit_shot,
                                  "把画布改成截图的原始尺寸"))
        return w

    def _acts_shot(self):
        w = QWidget()
        l = QHBoxLayout(w)
        l.setContentsMargins(0, 0, 0, 0)
        l.setSpacing(6)
        self.btn_crop = self._act_btn(w, "裁切…", self._crop_image,
                                      "裁掉截图多余部分（任务栏、其它窗口、空白边）")
        l.addWidget(self.btn_crop)
        l.addWidget(self._act_btn(w, "居中", lambda: self.page.center_shot()))
        l.addWidget(self._act_btn(w, "铺满画布", lambda: self.page.fill_shot()))
        l.addWidget(self._act_btn(w, "等比适配", lambda: self.page.fit_shot()))
        return w

    def _acts_clip(self):
        w = QWidget()
        l = QHBoxLayout(w)
        l.setContentsMargins(0, 0, 0, 0)
        l.setSpacing(6)
        self.btn_clip_play = self._act_btn(w, "播放", self._play_clip,
                                           "在软件内播放（双击画面或 F11 全屏）")
        l.addWidget(self.btn_clip_play)
        l.addWidget(self._act_btn(w, "铺满整页", lambda: self.page.fill_clip(),
                                  "录屏铺满整个画布（独立画布页就是这个效果）"))
        l.addWidget(self._act_btn(w, "右下角小窗", lambda: self.page.reset_clip()))
        l.addWidget(self._act_btn(w, "拆成独立页", self._clip_to_page))
        l.addWidget(self._act_btn(w, "移除录屏", self._remove_clip))
        l.addWidget(self._act_btn(w, "从素材库删除", self._delete_clip_from_lib,
                                  "连视频文件一起删掉（会先检查有没有别处在用）"))
        return w

    def _acts_annot(self):
        w = QWidget()
        l = QHBoxLayout(w)
        l.setContentsMargins(0, 0, 0, 0)
        l.setSpacing(6)
        b = self._act_btn(w, "编辑标注", self._enter_annot,
                          "在截图上加矩形/箭头/文字/马赛克")
        b.setToolTip("标注绘制在截图之上，跟着截图一起移动")
        l.addWidget(b)
        # ---- 点击编号（步骤序号）的增删 ----
        l.addWidget(self._vline())
        b = self._act_btn(w, "加编号点", self._badge_tool,
                          "在截图上点一下加一个步骤编号，自动接在最后")
        b.setToolTip("录屏时鼠标点过的位置就是编号点。这里可以手动补一个，"
                     "或者在指针工具下拖动已有的编号改位置。")
        l.addWidget(b)
        l.addWidget(self._act_btn(w, "删编号", self._badge_delete,
                                  "删掉选中的编号（没选中就删最后一个），后面的自动往前排"))
        l.addWidget(self._act_btn(w, "清空编号", self._badge_clear,
                                  "把本页的点击编号全部去掉"))
        b = self._act_btn(w, "重画全部编号", self._rebake_all_badges,
                          "按当前的标识样式把**所有页**重画一遍")
        b.setToolTip("老教程升级后编号可能不是「点＋引线」（当年是按旧样式烘焙的），"
                     "点这里统一重画；纯画布页 / 粘贴的图没有点击记录，会跳过。")
        l.addWidget(b)
        return w

    def _rebake_all_badges(self):
        """按当前标识样式把整本教程重画一遍（老页面统一成点＋引线）。"""
        if not self.guide.steps:
            return
        n = render.rebake_all(self.guide, render.marker_options())
        skip = len(self.guide.steps) - n
        self.reload(self.current)
        self.page.reload()
        msg = "已按当前样式重画 %d 页编号。" % n
        if skip:
            msg += "另有 %d 页没有原始截图（纯画布 / 粘贴的图），跳过。" % skip
        self.statusBar().showMessage(msg, 10000)

    def _badge_tool(self):
        """切到「编号点」工具：点一下就在那里加一个步骤编号。"""
        if self._canvas is None:
            if self.ribbon.currentIndex() != TAB_DRAW:
                self.ribbon.setCurrentIndex(TAB_DRAW)      # 会触发 _enter_annot
            else:
                self._enter_annot()
        if self._canvas is None:
            return
        self._set_tool("badge")      # 点亮工具行里的「编号点」
        self.statusBar().showMessage(
            "编号点：在图上点一下加一个编号（自动接在最后）；"
            "换个工具回来，或在指针工具下点中编号后可拖动、Delete 删除（后面自动往前挪）。",
            10000)

    def _badge_delete(self):
        """删编号（功能区按钮）：优先删选中的，没选就删最后一个。"""
        if not (0 <= self.current < len(self.guide.steps)):
            return
        if self._canvas is None:
            self._enter_annot()
        if self._canvas is None:
            return
        if not self._canvas.clicks:
            self.statusBar().showMessage(
                "这一步没有点击编号（纯画布页 / 粘贴的图没有点击记录）。", 6000)
            return
        if self._canvas.delete_badge_selected():
            self.statusBar().showMessage(
                "已删掉一个编号，后面的自动往前排（底图已重画，Ctrl+Z 可撤销）。", 6000)

    def _badge_clear(self):
        if not (0 <= self.current < len(self.guide.steps)):
            return
        if self._canvas is None:
            self._enter_annot()
        if self._canvas is None or not self._canvas.clicks:
            self.statusBar().showMessage("这一步没有点击编号。", 6000)
            return
        if QMessageBox.question(
                self, "清空编号",
                "把这一页的 %d 个点击编号全部去掉？\n"
                "（只影响编号标识，截图本身不动；可用 Ctrl+Z 撤销）"
                % len(self._canvas.clicks)) != QMessageBox.Yes:
            return
        self._canvas.clear_badges()
        self.statusBar().showMessage("已清空本页编号，底图已重画（Ctrl+Z 可撤销）。", 6000)

    def _on_layer_click(self, key):
        if key == "annot":
            if self.ribbon.currentIndex() != TAB_DRAW:
                self.ribbon.setCurrentIndex(TAB_DRAW)
            else:
                self._enter_annot()
            return
        if not (0 <= self.current < len(self.guide.steps)):
            return
        if key == "clip" and not (self.guide.steps[self.current].video
                                  or self.guide.steps[self.current].gif):
            self.statusBar().showMessage(
                "这一步还没有录屏片段。用「开始」页的录屏按钮或录制时按 %s 添加。"
                % ((storage.load_config().get("hotkeys") or {}).get(
                    "clip", "f8").upper()))
            self.layer_btns["clip"].setChecked(False)
            self.layer_btns["shot"].setChecked(True)
            key = "shot"
        self.page.set_selected(key)

    def _on_layer_selected(self, name):
        idx = {"canvas": 0, "shot": 1, "clip": 2, "annot": 3}.get(name, 1)
        self.act_stack.setCurrentIndex(idx)
        b = self.layer_btns.get(name)
        if b is not None and not b.isChecked():
            b.setChecked(True)

    def _on_page_changed(self):
        self.refresh_row()
        st = self.guide.steps[self.current] if 0 <= self.current < len(self.guide.steps) else None
        if st is not None:
            self._update_layer_info(st)

    def _update_layer_info(self, st):
        cw = int(st.canvas.get("w") or 0)
        ch = int(st.canvas.get("h") or 0)
        b = st.shot_box or [0, 0, 0, 0]
        txt = "画布 %d×%d　截图 %d×%d @(%d, %d)" % (cw, ch, b[2], b[3], b[0], b[1])
        cr = render.crop_rect(st)
        if cr:
            txt += "　裁切 %d×%d @(%d, %d)" % (cr[2], cr[3], cr[0], cr[1])
        if st.clip_box and (st.video or st.gif):
            c = st.clip_box
            txt += "　录屏 %d×%d @(%d, %d)" % (c[2], c[3], c[0], c[1])
        if not (st.video or st.gif):
            at = float(getattr(st, "clip_at", -1.0))
            if at >= 0:
                txt += "　归属全程录屏 %d:%04.1f 起" % (int(at // 60), at % 60)
        self.lbl_layer.setText(txt)

    # ---- 截图裁切 ----
    def _crop_source_image(self, st):
        """给裁切对话框用的「未裁切且已带标识/标注」的图。"""
        from ..core.annotate import annotate as draw_markers
        from ..core.annotate import apply_annotations as draw_annots

        if self.guide.rebakeable(st):
            try:
                img = Image.open(self.guide.raw_path(st)).convert("RGB")
            except Exception:
                return None
            try:
                img = draw_markers(img, clicks=st.clicks, number=st.idx,
                                   keys_text=st.keys, **render.marker_options())
            except Exception:
                pass
            if st.annotations:
                try:
                    img = draw_annots(img, st.annotations, self.guide.assets_dir,
                                      text_style=storage.text_style())
                except Exception:
                    pass
            return img
        p = self.guide.image_path(st)
        if not os.path.isfile(p):
            return None
        try:
            return Image.open(p).convert("RGB")
        except Exception:
            return None

    def _crop_image(self):
        if not (0 <= self.current < len(self.guide.steps)):
            return
        self._commit()
        st = self.guide.steps[self.current]
        src = self._crop_source_image(st)
        if src is None:
            QMessageBox.information(self, "裁切", "这一步没有可用的截图。")
            return
        from .crop_dialog import CropDialog
        rect = CropDialog.get_rect(src, render.crop_rect(st), self)
        if rect is None:
            return
        self._apply_crop(st, rect)

    def _apply_crop(self, st, rect):
        """把裁切框写进步骤，并重新烘焙成品图、按新比例贴合画布。"""
        # 原图尺寸（裁切框的坐标系基准）
        iw = ih = 0
        p = self.guide.raw_path(st) if self.guide.rebakeable(st) \
            else self.guide.image_path(st)
        try:
            with Image.open(p) as im:
                iw, ih = im.size
        except Exception:
            pass
        rect = [int(v) for v in (rect or []) if v is not None]
        if len(rect) != 4:
            rect = []
        if rect and (rect[2] <= 0 or rect[3] <= 0):
            rect = []
        if rect and iw and ih and rect[0] <= 0 and rect[1] <= 0 \
                and rect[2] >= iw and rect[3] >= ih:
            rect = []          # 框住整图 == 不裁
        if self.guide.rebakeable(st):
            st.crop = rect
            try:
                if not render.rebake_clicks(self.guide, st):
                    print("[crop] 重新烘焙被跳过")
            except Exception as exc:
                print("[crop] 重新烘焙失败:", exc)
        elif rect:
            # 老教程没有原始图：只能直接裁成品图（之后仍可再裁，但不可恢复）
            try:
                p = self.guide.image_path(st)
                im = Image.open(p).convert("RGB")
                x, y, w, h = rect
                im.crop((x, y, x + w, y + h)).save(p, "PNG", compress_level=3)
            except Exception as exc:
                print("[crop] 裁切文件失败:", exc)
            st.crop = []
        else:
            st.crop = []
        # 按裁切后的比例重新贴合画布
        cw = int(st.canvas.get("w") or 0)
        ch = int(st.canvas.get("h") or 0)
        if cw > 0 and ch > 0:
            tw, th = render.image_size(self.guide, st)
            st.shot_box = render.fit_box(cw, ch, tw, th)
        self.guide.save()
        self.page.reload()
        self._render_preview(st)
        self.refresh_row()
        if rect:
            self.statusBar().showMessage(
                "已裁切：保留 %d×%d（原图 %d×%d）。点「裁切…」可重新框选或整图恢复。"
                % (rect[2], rect[3], iw, ih), 9000)
        else:
            self.statusBar().showMessage("已恢复整图。", 6000)

    # ---- 画布动作 ----
    def _canvas_size_dialog(self):
        if not (0 <= self.current < len(self.guide.steps)):
            return
        st = self.guide.steps[self.current]
        cur = "%d x %d" % (int(st.canvas.get("w") or 0), int(st.canvas.get("h") or 0))
        presets = [cur, "1920 x 1080", "1600 x 900", "1440 x 1080", "1280 x 720",
                   "1080 x 1440", "自定义…"]
        item, ok = QInputDialog.getItem(self, "画布尺寸", "选择画布尺寸：", presets, 0, False)
        if not ok:
            return
        if item.endswith("…"):
            text, ok = QInputDialog.getText(self, "自定义画布尺寸", "宽 x 高（像素）：",
                                            text="1920 x 1080")
            if not ok:
                return
            item = text
        try:
            w, h = [int(v.strip()) for v in item.lower().replace("*", "x").split("x")]
        except Exception:
            QMessageBox.information(self, "画布尺寸", "格式应为「宽 x 高」，例如 1920 x 1080。")
            return
        if w < 200 or h < 200:
            QMessageBox.information(self, "画布尺寸", "宽高至少 200 像素。")
            return
        self.page.set_canvas(w, h)
        self.refresh_row()

    def _canvas_bg_dialog(self):
        if not (0 <= self.current < len(self.guide.steps)):
            return
        st = self.guide.steps[self.current]
        c = QColorDialog.getColor(QColor(st.canvas.get("bg") or "#ffffff"),
                                  self, "选择画布底色")
        if c.isValid():
            self.page.set_canvas(int(st.canvas.get("w") or 1280),
                                 int(st.canvas.get("h") or 720), c.name())
            self.refresh_row()

    def _canvas_fit_shot(self):
        if not (0 <= self.current < len(self.guide.steps)):
            return
        st = self.guide.steps[self.current]
        iw, ih = render.image_size(self.guide, st)
        self.page.set_canvas(iw, ih)
        self.page.fill_shot()
        self.refresh_row()

    def _remove_clip(self):
        if not (0 <= self.current < len(self.guide.steps)):
            return
        st = self.guide.steps[self.current]
        if not (st.video or st.gif):
            return
        if QMessageBox.question(self, "移除录屏",
                                "把这一步的录屏从页面上移除？（片段文件保留）") != QMessageBox.Yes:
            return
        st.clip_box = []
        self.guide.save()
        self.page.reload()
        self.refresh_row()
        self._select(self.current)

    def _clip_record(self):
        """本页录屏对应的素材库记录（找不到返回 None）。

        双路兼容：先按 v2.0 的 clips/index.json 找文件名，再按教程自带
        clips/ 目录里的文件名反查——老教程的片段可能还没收编进库。
        """
        if not (0 <= self.current < len(self.guide.steps)):
            return None
        st = self.guide.steps[self.current]
        name = st.video or ""
        if not name:
            return None
        try:
            rec = cliplib.find_by_file(os.path.basename(name.lstrip("/\\")))
        except Exception:
            rec = None
        return rec

    def _delete_clip_from_lib(self):
        """从素材库彻底删除本页的录屏（文件 + 索引），并清空页面引用。"""
        if not (0 <= self.current < len(self.guide.steps)):
            return
        st = self.guide.steps[self.current]
        if not (st.video or st.gif):
            QMessageBox.information(self, "删除片段", "这一页没有录屏。")
            return
        rec = self._clip_record()
        if rec is None:
            # 不在素材库里：只清页面引用，文件留在教程目录（不擅自动文件）
            if QMessageBox.question(
                    self, "删除片段",
                    "这段录屏还没进素材库（在教程自己的 clips/ 里）。\n\n"
                    "要把这一页的录屏引用去掉吗？文件会留在教程目录。") != QMessageBox.Yes:
                return
            st.video = ""
            st.gif = ""
            st.poster = ""
            st.duration = 0.0
            st.clip_box = []
            self.guide.save()
            self.page.reload()
            self.refresh_row()
            self._select(self.current)
            self.statusBar().showMessage("已移除本页录屏引用（文件保留在教程目录）", 6000)
            return

        cid = rec.get("id") or ""
        title = rec.get("title") or "未命名片段"
        uses = []
        try:
            uses = cliplib.usage_of(rec) or []
        except Exception:
            uses = []
        others = [(g, t, row, ti) for (g, t, row, ti) in uses
                  if not (g == getattr(self.guide, "guid", "") and row == self.current + 1)]
        size = cliplib.fmt_size(cliplib.size_of(cliplib.path_of(rec) or ""))
        msg = "从素材库删除「%s」（%s）？\n\n文件会被永久删除。" % (title, size)
        if others:
            lines = ["· %s 第 %s 步 %s" % (t, row, ti) for (_g, t, row, ti) in others[:6]]
            msg += ("\n\n还有 %d 处在用它：\n%s\n\n继续删除的话，"
                    "那些页面会变成没有录屏的空白页。" % (len(others), "\n".join(lines)))
        if QMessageBox.question(self, "删除片段", msg) != QMessageBox.Yes:
            return
        ok = False
        try:
            ok = cliplib.remove(cid, delete_files=True)
        except Exception as exc:
            QMessageBox.warning(self, "删除片段", "删除失败：%s" % exc)
            return
        # 页面上的引用一并清掉（GIF / 封面 / 时长都归零，否则会指向不存在的文件）
        st.video = ""
        st.gif = ""
        st.poster = ""
        st.duration = 0.0
        st.clip_box = []
        self.guide.save()
        self.page.reload()
        self.refresh_row()
        self._select(self.current)
        self.statusBar().showMessage(
            "已从素材库删除「%s」%s" % (title, "（文件已删除）" if ok else ""), 6000)

    # ================= AI 助手 =================
    def _refresh_ai_hint(self):
        try:
            if ai.is_ready():
                c = ai.ai_cfg()
                vision = " · 上帝之眼开" if c.get("ai_vision") else " · 纯文本"
                self._ai_hint.setText("已接入 %s（%s）%s"
                                      % (c.get("provider_label"),
                                         c.get("ai_model"), vision))
            else:
                self._ai_hint.setText("AI 未启用（设置 → AI 助手 填好 Key 后，"
                                      "这里可以润色/成稿/去重）")
        except Exception:
            self._ai_hint.setText("AI 未启用")

    def _ai_guard(self) -> bool:
        if getattr(self, "_ai_busy", False):
            self.statusBar().showMessage("上一个 AI 任务还没结束，稍等一下…", 5000)
            return False
        if self.recorder is not None and self.recorder.running:
            QMessageBox.information(self, "AI 助手", "先结束录制再用 AI。")
            return False
        if ai.is_ready():
            return True
        QMessageBox.warning(self, "AI 助手",
                            ai.ready_reason() + "\n\n入口：主窗口 → 设置 → AI 助手。")
        return False

    def _ai_run(self, job, apply_fn, busy_text: str):
        """AI 任务的统一跑法：进度对话框（可停止）→ 完成回调 apply_fn(结果)。

        坑（v2.2 修）：这里原来把完成回调写成 `def on_done(res)`，与参数
        `on_done` 同名——Python 里内层函数名会遮蔽外层同名参数，于是
        `on_done(res)` 变成了**调用自己**，一有结果就 RecursionError
        （界面表现：「应用结果失败：maximum recursion depth exceeded」）。
        内层函数一律不与参数同名。
        """
        self._ai_busy = True
        prog = QProgressDialog(busy_text, "停止", 0, 0, self)
        prog.setWindowModality(Qt.WindowModal)
        prog.setMinimumDuration(0)
        prog.setValue(0)
        prog.setMinimumWidth(380)
        self._ai_prog = prog
        self._ai_worker = AiWorker(job, self)

        def _progress(done, total, text):
            if total > 0:
                prog.setRange(0, total)
                prog.setValue(min(done, total))
            prog.setLabelText(text or busy_text)

        def _cleanup():
            prog.reset()
            prog.deleteLater()
            self._ai_busy = False

        def _finished(res):
            _cleanup()
            try:
                apply_fn(res)
            except Exception as e:
                traceback.print_exc()
                QMessageBox.warning(self, "AI 助手", "应用结果失败：%s" % e)

        def _failed(msg):
            _cleanup()
            QMessageBox.warning(self, "AI 助手", msg)

        self._ai_worker.progress.connect(_progress)
        self._ai_worker.done.connect(_finished)
        self._ai_worker.failed.connect(_failed)
        prog.canceled.connect(self._ai_worker.stop)
        self._ai_worker.start()

    def _ai_polish_current(self):
        if not self._ai_guard() or not self.guide.steps:
            return
        self._ai_polish([self.current if self.current >= 0 else 0])

    def _ai_polish_all(self):
        if not self._ai_guard() or not self.guide.steps:
            return
        styles = ("标准（简明准确）", "亲切（口语化）", "正式（对外文档）")
        style, ok = QInputDialog.getItem(
            self, "润色全教程", "文风：", list(styles), 0, False)
        if not ok:
            return
        style_key = {"标准（简明准确）": "standard",
                     "亲切（口语化）": "friendly",
                     "正式（对外文档）": "formal"}.get(style, "standard")
        c = ai.ai_cfg()
        n = len(self.guide.steps)
        msg = ("AI 将逐页重写全部 %d 页的标题与说明%s，\n每页一次请求（%s），"
               "写完先预览再应用。" %
               (n, "（开着上帝之眼，AI 会看每页截图）" if c.get("ai_vision") else "",
                c.get("provider_label")))
        if QMessageBox.question(self, "润色全教程", msg) != QMessageBox.Yes:
            return
        self._ai_run(job_polish(self.guide, list(range(n)), style_key,
                                bool(c.get("ai_vision"))),
                     self._ai_apply_polish, "正在请 AI 润色…")

    def _ai_polish(self, indices):
        """润色指定的几页（「润色本页」走这里：一页一次请求，默认标准文风）。"""
        if not self._ai_guard() or not self.guide.steps:
            return
        c = ai.ai_cfg()
        self._ai_run(job_polish(self.guide, list(indices), "standard",
                                bool(c.get("ai_vision"))),
                     self._ai_apply_polish, "正在请 AI 润色…")

    # ---------------- 提炼步骤名 ----------------
    def _ai_titles(self):
        if not self._ai_guard() or not self.guide.steps:
            return
        c = ai.ai_cfg()
        choices = ["全部教程", "当前页", "选中的页（列表 Shift/Ctrl 多选）"]
        scope, ok = QInputDialog.getItem(
            self, "提炼步骤名", "给哪些步骤提炼：", choices, 0, False)
        if not ok:
            return
        n = len(self.guide.steps)
        if scope == choices[1]:
            rows = [self.current] if 0 <= self.current < n else []
        elif scope == choices[2]:
            rows = self._selected_rows()
        else:
            rows = list(range(n))
        if not rows:
            QMessageBox.information(self, "提炼步骤名", "没有选中任何步骤。")
            return
        rng = ("全部 %d 步" % n) if len(rows) == n \
            else ("第 %s 步" % "、".join(str(self.guide.steps[r].idx)
                                        for r in rows[:12])
                  + ("…" if len(rows) > 12 else ""))
        msg = ("AI 将通读%s的说明与快捷键，给每步提炼一个简短步骤名"
               "（一次请求，%s），只改步骤名、不动说明，写完先预览再应用。"
               % (rng, c.get("provider_label")))
        if QMessageBox.question(self, "提炼步骤名", msg) != QMessageBox.Yes:
            return
        self._ai_run(job_titles(self.guide, rows), self._ai_apply_titles,
                     "正在提炼步骤名…")

    def _ai_apply_titles(self, res):
        items = res.get("items") or []
        if not items:
            self.statusBar().showMessage("AI 认为现在的步骤名已经够好，没有改动。", 6000)
            return
        dlg = AiPreviewDialog(
            self, "AI 提炼的步骤名（%d 条）" % len(items), items,
            "AI 依据每步的说明/快捷键/录音转写提炼步骤名（只改步骤名，不动说明），"
            "勾选要应用的条目。")
        if dlg.exec() != QDialog.Accepted:
            self.statusBar().showMessage("已放弃 AI 提炼的步骤名。", 6000)
            return
        picked = dlg.checked_items()
        for it in picked:
            if 0 <= it["idx"] < len(self.guide.steps):
                self.guide.steps[it["idx"]].title = it["title"]
        if picked:
            self.guide.save()
            cur = self.current if self.current >= 0 else 0
            self.reload(min(cur, max(len(self.guide.steps) - 1, 0)))
        self.statusBar().showMessage("已更新 %d 个步骤名。" % len(picked), 6000)

    # ---------------- 教程质检 ----------------
    def _ai_review(self):
        if not self._ai_guard() or not self.guide.steps:
            return
        self._ai_run(job_review(self.guide), self._ai_show_review, "正在质检…")

    def _ai_show_review(self, res):
        dlg = AiReviewDialog(self, res.get("items") or [],
                             on_jump=self._ai_jump, guide_name=self.guide.name)
        dlg.exec()

    def _ai_jump(self, row):
        """质检报告里「跳到第 N 步」：翻到那一页（顺带收起报告后的刷新）。"""
        if 0 <= row < len(self.guide.steps):
            self.list.setCurrentRow(row)
            self._select(row)
            self.statusBar().showMessage(
                "已跳到第 %d 步，改完再质检一次。" % (row + 1), 6000)

    # ---------------- 自动分章 ----------------
    def _ai_chapters(self):
        if not self._ai_guard() or len(self.guide.steps) < 3:
            QMessageBox.information(self, "自动分章", "至少 3 步才需要分章。")
            return
        self._ai_run(job_chapters(self.guide), self._ai_show_chapters, "正在分章…")

    def _ai_show_chapters(self, res):
        chs = res.get("chapters") or []
        if not chs:
            QMessageBox.information(self, "自动分章", "AI 没能给出可用的章节，请重试。")
            return
        dlg = AiDocDialog(
            self, "自动分章（%d 章）" % len(chs), ai_docs.chapters_html(chs),
            note="确认后写进教程：导出 HTML 时左栏会自动生成章节目录，"
                 "每章第一页前插入章节标题。")
        if dlg.exec() != QDialog.Accepted:
            return
        self.guide.chapters = chs
        self.guide.save()
        self.statusBar().showMessage(
            "已保存 %d 章；导出网页时会带上章节目录。" % len(chs), 8000)

    # ---------------- 培训考题 ----------------
    def _ai_quiz(self):
        if not self._ai_guard() or len(self.guide.steps) < 2:
            QMessageBox.information(self, "出考题", "至少 2 步才能出题。")
            return
        opts = ["3 题", "5 题", "8 题", "10 题"]
        pick, ok = QInputDialog.getItem(self, "培训考题", "题量：", opts, 1, False)
        if not ok:
            return
        n = int(pick.split()[0])
        self._ai_run(job_quiz(self.guide, n), self._ai_show_quiz, "正在出题…")

    def _ai_show_quiz(self, res):
        qs = res.get("questions") or []
        if not qs:
            QMessageBox.information(self, "出考题", "AI 没有给出题目，请重试。")
            return
        dlg = AiDocDialog(
            self, "培训考题（%d 题）" % len(qs), ai_docs.quiz_html(qs),
            note="确认后存进教程：导出 HTML 时附在末尾，答案默认收起。"
                 "想贴到别处可从「复制纯文本」拿一份。")
        if dlg.exec() != QDialog.Accepted:
            return
        self.guide.quiz = qs
        self.guide.save()
        self._last_quiz_text = ai_docs.quiz_plain_text(qs)
        self.statusBar().showMessage(
            "已保存 %d 道题（导出 HTML 会附在末尾）；纯文本版已放剪贴板。" % len(qs),
            8000)
        QApplication.clipboard().setText(self._last_quiz_text)

    # ---------------- 整理讲解（口语 → 书面） ----------------
    def _ai_clean(self):
        if not self._ai_guard() or not self.guide.steps:
            return
        rows = [i for i, st in enumerate(self.guide.steps)
                if (st.caption or "").strip()]
        if not rows:
            QMessageBox.information(
                self, "整理讲解", "教程里还没有文字说明。先用「录音转文字」把讲解转出来。")
            return
        opts = ["只整理当前页", "整理全部 %d 页有文字的页" % len(rows)]
        pick, ok = QInputDialog.getItem(self, "整理讲解", "范围：", opts, 0, False)
        if not ok:
            return
        idxs = [self.current if self.current >= 0 else rows[0]]
        if pick == opts[1]:
            idxs = rows
        idxs = [i for i in idxs if 0 <= i < len(self.guide.steps)]
        self._ai_run(job_clean(self.guide, idxs), self._ai_apply_polish,
                     "正在把口语整理成书面说明…")

    # ---------------- 语音识别（本机 / 大模型） ----------------
    def _ai_transcribe(self, rows):
        """转写指定页的录音；引擎按设置走（本机 vosk 或外部大模型）。"""
        rows = [r for r in rows if 0 <= r < len(self.guide.steps)]
        if not rows:
            QMessageBox.information(self, "录音转文字", "这些页面没有讲解录音。")
            return
        from ..core import asr
        name = ("大模型" if asr.engine_name() == "api" else "本机识别")
        self._ai_run(job_transcribe(self.guide, rows), self._ai_apply_transcribe,
                     "正在用%s识别 %d 段录音…" % (name, len(rows)))

    def _ai_apply_transcribe(self, res):
        items = res.get("items") or []
        done, errs, empty = 0, [], 0
        for it in items:
            i = it.get("idx")
            if not (0 <= i < len(self.guide.steps)):
                continue
            if it.get("error"):
                errs.append("第 %d 步：%s" % (self.guide.steps[i].idx, it["error"]))
                continue
            txt = (it.get("text") or "").strip()
            if not txt:
                empty += 1
                continue
            st = self.guide.steps[i]
            st.caption = (st.caption + "\n" + txt).strip() if st.caption else txt
            done += 1
        if done:
            self.guide.save()
            self.reload(self.current)
        msg = "识别完成 %d 段" % done
        if empty:
            msg += "（%d 段没有识别出内容）" % empty
        self.statusBar().showMessage(msg + "。可用「整理讲解」把它们改成书面语。", 9000)
        if errs:
            QMessageBox.warning(self, "录音转文字", "\n".join(errs[:6]))

    def _transcribe_all(self):
        if not self.guide.steps:
            return
        rows = [i for i, st in enumerate(self.guide.steps)
                if getattr(st, "voice", "")]
        if not rows:
            QMessageBox.information(self, "全部转写", "教程里还没有讲解录音。")
            return
        if QMessageBox.question(
                self, "全部转写",
                "要识别全部 %d 段讲解录音吗？\n识别结果会追加到每页的说明栏。" % len(rows)
                ) != QMessageBox.Yes:
            return
        self._commit()
        self._ai_transcribe(rows)

    def _ai_apply_polish(self, res):
        items = [it for it in (res.get("items") or []) if it.get("changed")]
        if not items:
            self.statusBar().showMessage("AI 认为现在的标题说明已经够好，没有改动。", 6000)
            return
        dlg = AiPreviewDialog(
            self, "AI 润色结果（%d 页有改动）" % len(items), items,
            "AI 只依据你的笔记%s写出了下面的版本，勾选要应用的条目。"
            % ("和截图" if ai.ai_cfg().get("ai_vision") else ""))
        if dlg.exec() != QDialog.Accepted:
            self.statusBar().showMessage("已放弃 AI 润色结果。", 6000)
            return
        picked = dlg.checked_items()
        for it in picked:
            if 0 <= it["idx"] < len(self.guide.steps):
                st = self.guide.steps[it["idx"]]
                st.title = it["title"]
                st.caption = it["caption"]
        if picked:
            self.guide.save()
            self.reload(min(self.current if self.current >= 0 else 0,
                            max(len(self.guide.steps) - 1, 0)))
        self.statusBar().showMessage("已应用 AI 润色 %d 处。" % len(picked), 6000)

    def _ai_summary(self):
        if not self._ai_guard() or not self.guide.steps:
            return
        self._ai_run(job_summary(self.guide), self._ai_apply_summary,
                     "正在请 AI 通读教程…")

    def _ai_apply_summary(self, res):
        text = str(res.get("summary") or "").strip()
        if not text:
            QMessageBox.information(self, "教程摘要", "AI 没有给出摘要，请重试。")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("教程摘要（将显示在导出的封面 / 网页头部）")
        dlg.resize(620, 320)
        lay = QVBoxLayout(dlg)
        ed = QPlainTextEdit(text)
        ed.setPlaceholderText("可以在这里手动修改后再保存")
        lay.addWidget(ed)
        row = QHBoxLayout()
        row.addStretch(1)
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(dlg.reject)
        row.addWidget(b_cancel)
        b_ok = QPushButton("保存到教程")
        b_ok.setObjectName("Primary")
        b_ok.clicked.connect(dlg.accept)
        row.addWidget(b_ok)
        lay.addLayout(row)
        if dlg.exec() != QDialog.Accepted:
            return
        self.guide.ai_summary = ed.toPlainText().strip()
        self.guide.save()
        self.statusBar().showMessage("教程摘要已保存（导出 PPT 备注页与 HTML 头部会带上）。", 6000)

    def _ai_dedup(self):
        if not self._ai_guard() or len(self.guide.steps) < 2:
            return
        pairs = duplicate_candidates(self.guide)
        if not pairs:
            QMessageBox.information(
                self, "智能去重", "没有发现画面几乎相同的连续页，不用合并。")
            return
        if QMessageBox.question(
                self, "智能去重",
                "本地比对发现 %d 组画面几乎相同的连续页。\n"
                "要请 AI 逐组确认（%s）哪些是重复动作、给出合并后的写法吗？"
                % (len(pairs), ai.ai_cfg().get("provider_label"))) != QMessageBox.Yes:
            return
        self._ai_run(job_dedup(self.guide, pairs), self._ai_apply_dedup,
                     "正在请 AI 确认重复页…")

    def _ai_apply_dedup(self, res):
        items = res.get("items") or []
        if not items:
            QMessageBox.information(
                self, "智能去重",
                "AI 判断这些相似页面都是流程里确实要重复做的操作，不建议合并。")
            return
        dlg = AiPreviewDialog(
            self, "AI 去重结果（%d 组可合并）" % len(items), items,
            "勾选要合并的组：合并 = 保留前一步（改用合并后的标题说明），删除后一步"
            "（那一步的截图/录屏/录音一并删除，不可撤销）。")
        if dlg.exec() != QDialog.Accepted:
            return
        picked = dlg.checked_items()
        if not picked:
            return
        if QMessageBox.question(
                self, "确认合并",
                "将合并 %d 组、删除 %d 页，确定吗？" % (len(picked), len(picked))
                ) != QMessageBox.Yes:
            return
        rows = sorted({it["dup_idx"] for it in picked}, reverse=True)
        min_row = min(rows) if rows else 0
        for row in rows:
            if 0 <= row < len(self.guide.steps):
                self._remove_files(self.guide.steps[row])
                self.guide.remove_step(row)
        # 合并后的标题说明落到保留的那一页
        for it in picked:
            i = it["idx"]
            if 0 <= i < len(self.guide.steps):
                self.guide.steps[i].title = it["title"]
                if it.get("caption"):
                    self.guide.steps[i].caption = it["caption"]
        if rows:
            self.guide.mark_badge_dirty(min_row)
            self.guide.save()
        self.reload(min(min_row, max(len(self.guide.steps) - 1, 0)))
        self.statusBar().showMessage("已合并 %d 组重复页。" % len(picked), 6000)

    # ================= 视图 =================
    def _thumb_fit(self, pm):
        """v2.12：缓存里直接存「物理像素 1:1」的缩略图。

        旧版链路是 render_page_image(LANCZOS) → QPixmap.scaled(Qt 双线性)
        → HiDPI 再放大，三次重采样把小字糊没了。现在一次 LANCZOS 到
        216×122×DPR 并存起来，列表直接贴。
        """
        return pixmap_util.scaled(pm, 216, 122, self.devicePixelRatioF())

    def _pixmap_for(self, step):
        """缩略图 = 整页合成（画布 + 截图 + 录屏 + 标注）。带缓存：一页的合成
        要开图、烘焙、叠层，几十页的教程每次 reload 都重来一遍太浪费。"""
        p = self.guide.image_path(step)
        key = None
        if os.path.isfile(p):
            try:
                # 标注是矢量存的（图文件不变、内容也会变），做个轻量指纹
                ann_sig = 0
                if step.annotations:
                    ann_sig = hash(json.dumps(step.annotations, sort_keys=True,
                                              default=str))
                key = (p, os.path.getmtime(p), step.video or "", step.gif or "",
                       ann_sig, tuple(step.crop or []),
                       step.keys or "", step.idx)
            except OSError:
                key = None
        if key is not None and key in self._thumb_cache:
            return self._thumb_cache[key]
        # 快路径：纯截图页（无标注/录屏/裁切）直接小尺寸解码成品图，
        # 不用做整页合成——几十页的教程 reload 时差距非常明显
        if key is not None and not (step.annotations or step.video
                                    or step.gif or step.crop):
            try:
                rd = QImageReader(p)
                rd.setScaledSize(QSize(432, 244))
                im = rd.read()
                if not im.isNull():
                    pm = self._thumb_fit(QPixmap.fromImage(im))
                    if len(self._thumb_cache) > 300:
                        self._thumb_cache.clear()
                    self._thumb_cache[key] = pm
                    return pm
            except Exception:
                pass
        try:
            pm = QPixmap.fromImage(render_step_qimage(self.guide, step))
        except Exception:
            pm = QPixmap(p)
        pm = self._thumb_fit(pm)
        if key is not None:
            if len(self._thumb_cache) > 300:      # 兜底，防止无限增长
                self._thumb_cache.clear()
            self._thumb_cache[key] = pm
        return pm

    def _label(self, st):
        """列表里的一行文字。视频页明确标成「视频页」，一眼能和截图页分开。"""
        is_video = bool(getattr(st, "video", "")) or \
            getattr(st, "kind", "") == "clip"
        title = (st.title or "").strip()
        if not title and is_video:
            title = "视频页"
        label = "%02d  %s" % (st.idx, title)
        if st.keys:
            label += "  [%s]" % st.keys
        if st.annotations:
            label += "  ✎%d" % len(st.annotations)
        if is_video:
            if title != "视频页":
                label += "  ▶ 视频页"
        elif st.gif:
            label += "  ▶gif"
        return label

    def reload(self, keep_row=None):
        was_annot = self.ribbon.currentIndex() == TAB_DRAW
        if self._canvas is not None:
            self._finish_annot(True, back=False)
        row = keep_row if keep_row is not None else max(self.current, 0)
        # 「徽标待补画」标记是内存态（mark_badge_dirty 不落盘），而 reload 会
        # 用磁盘版本换掉 guide —— 不搬过去的话紧接着的 _ensure_badges() 什么都
        # 不做，页面里的「第 N 步」永远停在旧号（排序/插入/删除后不跟着重排）。
        dirty = getattr(self.guide, "badge_dirty_from", None) \
            if self.guide is not None else None
        g = storage.Guide.load(self.guid) or self.guide
        if dirty is not None and g is not self.guide:
            cur = getattr(g, "badge_dirty_from", None)
            g.badge_dirty_from = dirty if cur is None else min(cur, dirty)
        self.guide = g
        self.list.blockSignals(True)
        self.list.clear()
        for i, st in enumerate(self.guide.steps):
            item = QListWidgetItem(self._label(st))
            pm = self._pixmap_for(st)
            if not pm.isNull():
                item.setIcon(QIcon(pm))
            item.setSizeHint(QSize(228, 158))
            item.setToolTip(self._label(st))
            # 记住「这一行对应 reload 时 guide.steps 里的第几个」，
            # 拖动排序后靠它把视觉顺序翻译回数据顺序
            item.setData(Qt.UserRole, i)
            self.list.addItem(item)
        self.list.blockSignals(False)
        if self.guide.steps:
            row = min(max(row, 0), len(self.guide.steps) - 1)
            self.list.setCurrentRow(row)
            self._select(row)
        else:
            self.current = -1
            self.page.set_page(None, None)
            self.lbl_layer.setText("还没有步骤。点左侧「补拍截图」或「继续录制」开始。")
        self.lbl_name.setText(self.guide.name)
        self.lbl_meta.setText("分类：%s · 共 %d 步 · %s" % (
            self.guide.category, len(self.guide.steps), self.guide.created))
        self._update_pos()
        if was_annot and self.guide.steps and self._canvas is None:
            QTimer.singleShot(0, self._enter_annot)
        # 有录制期间欠下的「步骤号」重画 → 后台补，不阻塞界面
        self._ensure_badges()

    def refresh_row(self, row=None):
        row = self.current if row is None else row
        if not (0 <= row < len(self.guide.steps)):
            return
        st = self.guide.steps[row]
        item = self.list.item(row)
        if item:
            item.setText(self._label(st))
            pm = self._pixmap_for(st)
            if not pm.isNull():
                item.setIcon(QIcon(pm))

    def _update_pos(self):
        n = len(self.guide.steps) if self.guide else 0
        cur = self.current + 1 if 0 <= self.current < n else 0
        self.lbl_pos.setText("第 %d / %d 步" % (cur, n))

    def _wheel_page(self, step):
        """预览区滚轮翻页：下滚下一页，上滚上一页（不循环）。"""
        if self._canvas is not None or not self.guide or not self.guide.steps:
            return
        row = min(max(self.current + int(step), 0),
                  len(self.guide.steps) - 1)
        if row != self.current:
            self.list.setCurrentRow(row)   # 触发 _select → 预览刷新

    def _render_preview(self, st):
        self.page.set_page(self.guide, st)
        self.page.set_zoom(self.zoom / 100.0)
        self._apply_fit()
        self._update_layer_info(st)

    # ---- 缩放：适应窗口 / 手动 ----
    def _fit_zoom(self):
        """算出「整页刚好放进预览区」的缩放比。"""
        cw = max(1, getattr(self.page, "_cw", 1))
        ch = max(1, getattr(self.page, "_ch", 1))
        vp = self.scroll.viewport().size()
        vw = max(120, vp.width() - 12)
        vh = max(80, vp.height() - 12)
        return max(0.10, min(2.0, min(vw / float(cw), vh / float(ch))))

    def _apply_fit(self):
        if not self._fit_mode:
            return
        z = self._fit_zoom()
        self.zoom = int(round(z * 100))
        self.slider.blockSignals(True)
        self.slider.setValue(max(self.slider.minimum(),
                                 min(self.slider.maximum(), self.zoom)))
        self.slider.blockSignals(False)
        self.lbl_zoom.setText("%d%%%s" % (self.zoom, "" if self.zoom > 0 else ""))
        self.page.set_zoom(z)

    def _fit_window(self):
        self._fit_mode = True
        self._apply_fit()

    def _show_preview(self, st):
        self._render_preview(st)

    def _zoom_changed(self, v):
        self._fit_mode = False
        self.zoom = int(v)
        self.lbl_zoom.setText("%d%%" % self.zoom)
        self.page.set_zoom(self.zoom / 100.0)

    def showEvent(self, e):
        super().showEvent(e)
        if not getattr(self, "_ribbon_fitted", False):
            # 建界面时样式还没落到控件上，sizeHint 偏大；等真显示时再钉一次
            self._fit_ribbon()
            self._ribbon_fitted = True

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if getattr(self, "_fit_mode", False) and getattr(self, "page", None):
            QTimer.singleShot(0, self._apply_fit)

    def _select(self, row):
        if self._canvas is not None:
            self._finish_annot(True, back=False)
            if self.ribbon.currentIndex() == TAB_DRAW and not self._canvas:
                QTimer.singleShot(0, self._enter_annot)
        self.current = row
        self._update_pos()
        if not (0 <= row < len(self.guide.steps)):
            return
        st = self.guide.steps[row]
        self._render_preview(st)
        self._on_layer_selected(self.page.sel)
        for w in (self.edit_title, self.edit_cap):
            w.blockSignals(True)
        self.edit_title.setText(st.title)
        self.edit_cap.setPlainText(st.caption)
        for w in (self.edit_title, self.edit_cap):
            w.blockSignals(False)
        self._update_voice_ui(st)

        info = "快捷键：%s" % (st.keys or "—")
        if st.clicks:
            nums = "→".join(str(c.get("n", "?")) for c in st.clicks)
            info += "　本页点击：%d 次（%s）" % (len(st.clicks), nums)
        elif st.click:
            info += "　点击坐标：(%d, %d)" % (st.click[0], st.click[1])
        if st.annotations:
            info += "　标注：%d 个" % len(st.annotations)
        if st.video:
            info += "　录屏：%.1fs（mp4）" % (st.duration or 0)
        elif st.gif:
            info += "　录屏：%.1fs（gif）" % (st.duration or 0)
        if st.window:
            info += "　窗口：%s" % st.window
        self.lbl_info.setText(info)

    # ================= 讲解录音 =================
    def _update_voice_ui(self, st=None):
        if st is None:
            n = len(self.guide.steps) if self.guide else 0
            st = self.guide.steps[self.current] if 0 <= self.current < n else None
        path = self.guide.voice_path(st.voice) if (st and st.voice) else ""
        has = bool(path) and os.path.isfile(path)
        self.btn_vplay.setEnabled(has)
        self.btn_vtext.setEnabled(has)
        if has:
            self.lbl_voice.setText("🎤 本页讲解录音 %.1fs · %s"
                                   % (st.voice_dur or 0.0, os.path.basename(path)))
        else:
            self.lbl_voice.setText("🎤 本页没有录音（录制时勾选「同时录音」才会保存）")

    def _play_voice(self):
        if not (0 <= self.current < len(self.guide.steps)):
            return
        st = self.guide.steps[self.current]
        path = self.guide.voice_path(st.voice)
        if not (path and os.path.isfile(path)):
            return
        try:
            import winsound
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)
            self.statusBar().showMessage("正在播放本页录音……", 4000)
        except Exception as exc:
            QMessageBox.information(self, "试听", "无法播放录音：%s" % exc)

    def _voice_to_text(self):
        if not (0 <= self.current < len(self.guide.steps)):
            return
        row = self.current
        st = self.guide.steps[row]
        path = self.guide.voice_path(st.voice)
        if not (path and os.path.isfile(path)):
            return
        from ..core import asr
        self._commit()
        if asr.engine_name() == "api":
            # 外部大模型识别：走统一的 AI 任务通道（后台 + 进度 + 可停止）
            if not asr.is_api_ready():
                QMessageBox.information(self, "录音转文字", asr.ready_reason())
                return
            self._ai_transcribe([row])
            return
        from ..core import speech
        ok, msg = speech.status()
        if not ok:
            QMessageBox.information(self, "录音转文字", msg)
            return
        engine = getattr(self.host, "engine", None)
        if engine is not None:
            engine.transcribe([(row, path)])
        else:
            from ..core.speech import TranscribeWorker
            self._local_tw = TranscribeWorker([(row, path)])
            self._local_tw.one_done.connect(self._on_local_text)
            self._local_tw.failed.connect(
                lambda m: QMessageBox.warning(self, "录音转文字", m))
            self._local_tw.run()
            return
        self.statusBar().showMessage("正在离线识别本页录音……")

    def _on_local_text(self, row, text):
        st = self.guide.steps[int(row)]
        st.caption = (st.caption + "\n" + text).strip() if st.caption else text
        self.guide.save()
        self.refresh_caption(int(row), text)

    def refresh_caption(self, row, text=""):
        """说明栏被后台识别更新后，在当前页同步显示。"""
        if not (0 <= row < len(self.guide.steps)) or row != self.current:
            return
        self.edit_cap.blockSignals(True)
        self.edit_cap.setPlainText(self.guide.steps[row].caption)
        self.edit_cap.blockSignals(False)
        self._update_voice_ui(self.guide.steps[row])
        self.statusBar().showMessage("已把第 %d 步的录音转成文字，填入说明栏。" % (row + 1), 6000)

    # ================= 标注（内嵌，切到标签页即进入编辑） =================
    def _on_ribbon_changed(self, idx):
        if getattr(self, "_tab_busy", False):
            return
        # 注意：这里必须用常量！曾经写成 idx == 1，而 1 是「录屏」页签，
        # 结果切到「标注编辑」（TAB_DRAW=2）反而走了"退出标注"分支，
        # 页面停在可选中/可拖动的状态，用户点了标注却画不了。
        if idx == TAB_DRAW:
            self._enter_annot()
        elif self._canvas is not None:
            self._finish_annot(True, back=False)

    def _enter_annot(self):
        if not self.guide.steps:
            QMessageBox.information(self, "标注编辑", "这份教程还没有步骤，先补拍或录制。")
            if self.ribbon.currentIndex() == TAB_DRAW:
                self._tab_busy = True
                self.ribbon.setCurrentIndex(TAB_START)
                self._tab_busy = False
            return
        if not (0 <= self.current < len(self.guide.steps)):
            self.list.setCurrentRow(0)
            if not (0 <= self.current < len(self.guide.steps)):
                return
        if self._canvas is not None:
            return
        self._commit()
        st = self.guide.steps[self.current]
        # 能重烘焙的页面底图里已经画好了点击标识，画布只负责"选中/拖动"，
        # 不再重复画一遍编号（否则会叠出两个 1、两个 2）；改完立刻重烘焙换图。
        rebakeable = self.guide.rebakeable(st)
        self._canvas = AnnotationCanvas(self.guide.image_path(st), st.annotations,
                                        self.guide.assets_dir,
                                        crop=render.crop_rect(st),
                                        clicks=st.clicks,
                                        marker=render.marker_options(),
                                        show_badges=not rebakeable)
        self._canvas.tool_changed.connect(self._on_canvas_tool)
        self._canvas.badges_changed.connect(self._on_badges_changed)
        # 工具条上的参数下发给画布（序号大小 / 填充透明度也跟着走）
        self._canvas.badge_size = int(self.sp_badge.value())
        self._canvas.fill_alpha = int(round(self.sp_alpha.value() * 255 / 100.0))
        self._canvas.line_width = int(self.sp_width.value())
        self._canvas.font_size = int(self.sp_font.value())
        self._canvas.text_style = storage.text_style()   # 文本框用全局样式
        self.stack.addWidget(self._canvas)
        self.stack.setCurrentWidget(self._canvas)
        # 切到标注编辑就该"能画"：自动选中上次用过的绘制工具（首次默认箭头）。
        # 停在指针会让人以为页面只是选中/可拖动，实际要再点一次工具才能画。
        self._set_tool(self._annot_last_tool())
        self.statusBar().showMessage(
            "标注编辑：拖拽绘制；画完**保持工具可连续画**，按右键回到指针；"
            "空白处拖拽=框选多选；「文字」直接输入、「文本框」拖一个框再打字，**双击可修改**；"
            "选中后改颜色/填充色直接改对象；"
            "点进编号用功能区「加编号点 / 删编号」（指针下可拖编号），离开本页自动保存。")

    def _finish_annot(self, save: bool, back: bool = True):
        if self._canvas is None:
            return
        try:
            self._canvas._end_text(True)   # 就地输入的文字先落下来
        except Exception:
            pass
        st = None
        if 0 <= self.current < len(self.guide.steps):
            st = self.guide.steps[self.current]
        if save and st is not None:
            st.annotations = [dict(a) for a in self._canvas.anns]
            self._apply_badges(rebake=True)   # 编号增删/拖动在这里落盘并重烘焙
            self.guide.save()
            try:
                self.page.reload()
                self.refresh_row()
            except Exception:
                pass
        self.stack.setCurrentWidget(self.scroll)
        self.stack.removeWidget(self._canvas)
        self._canvas.deleteLater()
        self._canvas = None
        if back and self.ribbon.currentIndex() != TAB_START:
            self._tab_busy = True
            self.ribbon.setCurrentIndex(TAB_START)
            self._tab_busy = False
        if st is not None:
            self.refresh_row()
            if save:
                self._render_preview(st)
                self.statusBar().showMessage(
                    "步骤 %d 的标注已保存（%d 个），导出时自动烘焙。"
                    % (st.idx, len(st.annotations)))

    # ---- 点击编号（步骤序号）的增删 ----
    @staticmethod
    def _clicks_of(canvas):
        """画布上的编号点 → 步骤里存的 clicks（编号一律按顺序重排 1..N）。"""
        return [{"x": int(round(c.get("x", 0))),
                 "y": int(round(c.get("y", 0))),
                 "n": i + 1}
                for i, c in enumerate(getattr(canvas, "clicks", []) or [])]

    def _apply_badges(self, rebake=True, quiet=False):
        """把画布上的编号写回当前步骤；重烘焙底图 + 刷新页面。"""
        if self._canvas is None or not (0 <= self.current < len(self.guide.steps)):
            return False
        st = self.guide.steps[self.current]
        new_clicks = self._clicks_of(self._canvas)
        old = [{"x": int(round(c.get("x", 0))), "y": int(round(c.get("y", 0))),
                "n": int(c.get("n", 0))} for c in (st.clicks or [])]
        if new_clicks == old:
            return False
        st.clicks = new_clicks
        st.click = [new_clicks[0]["x"], new_clicks[0]["y"]] if new_clicks else None
        self.guide.save()
        if rebake:
            try:
                ok = render.rebake_clicks(self.guide, st)
            except Exception:
                ok = False
                traceback.print_exc()
            if ok:
                self._canvas.reload_image(self.guide.image_path(st))
        try:
            self.page.reload()
            self.refresh_row()
        except Exception:
            pass
        if not quiet:
            self.statusBar().showMessage(
                "编号已更新：本页共 %d 个（后续编号自动顺延，底图已重画）。"
                % len(new_clicks), 5000)
        return True

    def _on_badges_changed(self):
        """画布加/删/拖完编号 → 立刻落盘并重烘焙（所见即所得）。"""
        self._apply_badges(rebake=True)

    def _ann_delete(self):
        if self._canvas is not None:
            self._canvas.delete_selected()
        else:
            self.statusBar().showMessage("先进入「标注编辑」并选中一个对象。")

    def _annot_last_tool(self) -> str:
        """进标注编辑时自动选中的工具：记住上次画图用的，默认箭头。

        只记"绘图类"工具（指针不算），否则上次回指针就又会回到"点了画不了"。
        """
        try:
            cfg = storage.load_config()
        except Exception:
            cfg = {}
        key = str(cfg.get("annot_tool_last") or "arrow")
        # 只记"绘图类"工具；指针和「编号点」都不记 —— 记住编号点会让下次进来
        # 一点就加编号，属于误操作。
        valid = [k for k, _i, _n in ANNOT_TOOLS if k not in ("pointer", "badge")]
        if key not in valid:
            key = "arrow"
        return key

    def _remember_annot_tool(self, key):
        if key in ("pointer", "badge"):
            return
        try:
            cfg = storage.load_config()
            if cfg.get("annot_tool_last") != key:
                cfg["annot_tool_last"] = key
                storage.save_config(cfg)
        except Exception:
            pass

    def _set_tool(self, key):
        if self._canvas is not None:
            self._canvas.set_tool(key)
        self._check_tool(key)
        self._tool_hint(key)
        self._remember_annot_tool(key)

    def _check_tool(self, key):
        """把某个工具按钮点亮，其余熄灭；选中的图标染白（配实心底色才看得清）。"""
        for k, b in self._tool_buttons.items():
            on = (k == key)
            if b.isChecked() != on:
                b.setChecked(on)
            name = getattr(b, "_icon_name", "")
            if name:
                b.setIcon(icons.icon(name, "#ffffff" if on else "#4b5563"))

    def _on_canvas_tool(self, key):
        """画布自己切换了工具（Esc 回指针）：只同步按钮，不再回调画布。"""
        self._check_tool(key)
        self._tool_hint(key)

    def _tool_hint(self, key):
        """每个工具给一句"怎么用"，免得点亮了还不知道点哪儿。"""
        if key == "pointer":
            self.statusBar().showMessage(
                "已回到「指针」：可点选 / 框选对象，整组移动或删除。", 6000)
        elif key == "tbox":
            self.statusBar().showMessage(
                "文本框：拖出一个框（或直接点一下）就开始打字；"
                "之后双击即可再改，拖四角改大小、文字会自动换行。", 8000)
        elif key == "badge":
            self.statusBar().showMessage(
                "编号点：在画布上点一下加一个步骤编号（自动接在最后，后面的"
                "编号会跟着变）；指针工具下点中编号可拖动、按 Delete 删掉。", 9000)

    def _pick_color(self):
        if self._canvas is None:
            return
        c = QColorDialog.getColor(self._canvas.color, self, "选择标注颜色")
        if c.isValid():
            self._canvas.color = c
            self.btn_color.setIcon(icons.icon("palette", c.name()))
            n = self._canvas.apply_color_to_selection(c)
            if n:
                self.statusBar().showMessage(
                    "已把描边色应用到选中的 %d 个对象。" % n, 5000)

    def _pick_fill_color(self):
        if self._canvas is None:
            return
        c = QColorDialog.getColor(self._canvas.fill_color, self, "选择填充颜色")
        if c.isValid():
            self._canvas.fill_color = c
            self.btn_fill.setIcon(icons.icon("format_color_fill", c.name()))
            n = self._canvas.apply_fill_to_selection(c)
            if n:
                self.statusBar().showMessage(
                    "已把填充色应用到选中的 %d 个图形（可再调填充透明度）。" % n, 5000)
            else:
                self.statusBar().showMessage(
                    "填充色已设为默认；选中图形后再点一次可改它的填充色。", 5000)

    def _badge_changed(self, v):
        if self._canvas is not None:
            self._canvas.badge_size = int(v)

    def _alpha_changed(self, v):
        if self._canvas is not None:
            self._canvas.fill_alpha = int(round(int(v) * 255 / 100.0))
            n = self._canvas.apply_fill_alpha_to_selection(
                self._canvas.fill_alpha)
            if n:
                self.statusBar().showMessage(
                    "已把填充透明度应用到选中的 %d 个图形。" % n, 4000)

    def _ann_select_all(self):
        if self._canvas is not None:
            self._canvas.select_all()
            self._canvas.update()
            self.statusBar().showMessage(
                "已全选本页 %d 个标注：可整组拖动，Del 一次删光。"
                % self._canvas.selection_count(), 5000)
        else:
            self.statusBar().showMessage("先进入「标注编辑」再全选。")

    def _width_changed(self, v):
        if self._canvas is not None:
            self._canvas.line_width = int(v)

    def _font_changed(self, v):
        if self._canvas is not None:
            self._canvas.font_size = int(v)
            n = self._canvas.apply_text_size_to_selection(int(v))
            if n:
                self.statusBar().showMessage(
                    "已把字号 %d 应用到选中的 %d 个文字/文本框。" % (int(v), n), 4000)

    def _annot_undo(self):
        if self._canvas is not None:
            self._canvas.undo()

    # ================= 透明捕获 =================
    def _set_window_invisible(self):
        self._prev_opacity = self.windowOpacity()
        self.setWindowOpacity(0.0)
        # 窗口自动最小化：光透明还不够——任务栏里它还在，而且有的抓屏路径
        # 对分层窗口仍可能抓到框。最小化对编辑器和主窗口都生效。
        self.showMinimized()
        if self.host is not None and self.host.isVisible():
            self.host.showMinimized()
        QApplication.processEvents()

    def _restore_window(self):
        self.setWindowOpacity(self._prev_opacity if self._prev_opacity is not None else 1.0)
        self._prev_opacity = None
        self.showNormal()
        self.raise_()
        if self.host is not None and self.host.isMinimized():
            self.host.showNormal()

    def _begin_flow(self, label, action):
        if self._phase:
            return
        if self._canvas is not None:
            self._finish_annot(True)
        self._phase = "countdown"
        self._cd_action = action
        self._cd_left = int(storage.load_config().get("countdown", 3))
        self._set_window_invisible()
        self.clip_bar.btn_stop.setText("取消")
        self.clip_bar.set_tip("倒计时中，点「取消」可终止")
        self.clip_bar.text.setText("%s：%d 秒后开始…" % (label, self._cd_left))
        self.clip_bar.show()
        self.clip_bar.raise_()
        self.clip_bar.place_top_center()
        # 先把计时标签宽度锁死（见 ClipBar.set_elapsed）：让倒计时和正式录制
        # 期间条子几何一致，遮罩底片抓一次就能一直盖住
        try:
            self.clip_bar.set_elapsed(0, None)
        except Exception:
            pass
        QTimer.singleShot(1000, self._cd_tick)

    def _cd_tick(self):
        self._cd_left -= 1
        if self._cd_left > 0:
            self.clip_bar.text.setText("倒计时 %d 秒…" % self._cd_left)
            QTimer.singleShot(1000, self._cd_tick)
            return
        self._phase = None
        cb = self._cd_action
        self._cd_action = None
        if cb:
            cb()

    def _on_bar_stop(self):
        if self._phase == "countdown":
            self._phase = None
            self._cd_action = None
            self.clip_bar.hide()
            self._restore_window()
            self.statusBar().showMessage("已取消。")
        elif self.recorder.running:
            self.recorder.stop()

    def _abort_flow(self, msg=None):
        self._phase = None
        self.clip_bar.hide()
        self.clip_bar.btn_snap.setVisible(False)
        self._restore_window()
        if msg:
            QMessageBox.warning(self, "操作失败", msg)

    # ================= 继续录制 =================
    def _continue_record(self):
        if self.host is None:
            QMessageBox.information(self, "继续录制", "请从主窗口打开本教程后再使用。")
            return
        if self.host.engine.running:
            return
        self._commit()
        _hk = (storage.load_config().get("hotkeys") or {}) \
            if hasattr(storage, "load_config") else {}
        _kc = (_hk.get("capture") or "f10").upper()
        _ks = (_hk.get("start_stop") or "f9").upper()
        pos = (self.current + 1) if self.current >= 0 else len(self.guide.steps)
        modes = ["全自动（点击即截图）", "半自动（按 %s 抓拍）" % _kc]
        m, ok = QInputDialog.getItem(
            self, "继续录制",
            "将从「步骤 %d」之后继续录制新操作，请选择模式：" % pos, modes, 0, False)
        if not ok:
            return
        mode = AUTO if modes.index(m) == 0 else SEMI
        self._continue_insert = pos
        if not self.host.start_continue(self.guide, mode, pos, editor=self):
            return
        self._set_window_invisible()
        self.statusBar().showMessage("继续录制中……按 %s 结束后自动回到编辑器。" % _ks)

    def resume_after_record(self, focus_row=None):
        self._restore_window()
        self.reload(focus_row)
        self._continue_insert = None

    # ================= 补拍 / 替换 =================
    def _flow_add_shot(self):
        self._begin_flow("补拍截图", lambda: self._do_capture("append"))

    def _flow_reshot(self):
        if not (0 <= self.current < len(self.guide.steps)):
            QMessageBox.information(self, "重截本步", "先选中一个步骤。")
            return
        self._begin_flow("重截本步", lambda: self._do_capture("replace"))

    def _save_pair(self, img, name):
        """保存成品图，同时留一份原始图（原始图供后续合并点击 / 重排重编号）。"""
        raw = self.guide.raw_name_of(name)
        p_img = os.path.join(self.guide.steps_dir, name)
        if raw:
            p_raw = os.path.join(self.guide.steps_dir, raw)
            img.save(p_raw, "PNG", compress_level=3)
            shutil.copyfile(p_raw, p_img)
        else:
            img.save(p_img, "PNG", compress_level=3)
        return raw

    def _do_capture(self, mode):
        try:
            img = grab_fullscreen()
        except Exception as exc:
            self._abort_flow("截图失败：%s" % exc)
            return
        self.clip_bar.hide()
        self._restore_window()

        if mode == "append":
            name = self.guide.unique_step_file()
            raw = self._save_pair(img, name)
            idx = (self.current + 1) if self.current >= 0 else len(self.guide.steps)
            st = storage.Step(idx=idx + 1, image=name, title="步骤 %d" % (idx + 1),
                              kind="click", raw=raw, clicks=[])
            self.guide.insert_step(idx, st)
            self.reload(idx)
            self.statusBar().showMessage("已新增截图步骤 %d。" % (idx + 1))
        else:
            st = self.guide.steps[self.current]
            old = st.image
            old_raw = st.raw
            name = self.guide.unique_step_file()
            raw = self._save_pair(img, name)
            st.image = name
            st.raw = raw
            st.click = None
            st.clicks = []
            st.annotations = []
            self.guide.save()
            for p in (old, old_raw):
                if p and p != name and p != raw:
                    try:
                        os.remove(os.path.join(self.guide.steps_dir, p))
                    except Exception:
                        pass
            self.reload(self.current)
            self.statusBar().showMessage("已重截步骤 %d（标注已清空）。" % st.idx)

    def _replace_image(self):
        if not (0 <= self.current < len(self.guide.steps)):
            QMessageBox.information(self, "替换图片", "先选中一个步骤。")
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "选择替换本步的图片", "", "图片 (*.png *.jpg *.jpeg *.bmp *.webp)")
        if not path:
            return
        try:
            img = Image.open(path).convert("RGB")
        except Exception as exc:
            QMessageBox.warning(self, "替换失败", "图片无法读取：%s" % exc)
            return
        st = self.guide.steps[self.current]
        old, old_raw = st.image, st.raw
        name = self.guide.unique_step_file()
        raw = self._save_pair(img, name)
        st.image = name
        st.raw = raw
        st.click = None
        st.clicks = []
        st.annotations = []
        self.guide.save()
        for p in (old, old_raw):
            if p and p != name and p != raw:
                try:
                    os.remove(os.path.join(self.guide.steps_dir, p))
                except Exception:
                    pass
        self.reload(self.current)
        self.statusBar().showMessage("已替换步骤 %d 的截图。" % st.idx)

    # ================= 录屏 =================
    def _clip_fps(self) -> int:
        """录屏帧率（设置里可调，默认 12；光标要看得顺就调高一点）。"""
        try:
            return max(5, min(30, int(storage.load_config().get("clip_fps", 12))))
        except Exception:
            return 12

    def _ask_record_options(self):
        """一个面板问完：格式 / 时长 / 声音 / 录哪块屏（接投屏时选显示器）。"""
        cfg = storage.load_config()
        dlg = RecordOptionsDialog(
            self,
            fmt=str(cfg.get("clip_fmt", "mp4")),
            secs=None,
            audio=bool(cfg.get("clip_audio", True)),
            monitor=int(cfg.get("clip_monitor", 0) or 0),
            monitors=recorder_mod.list_monitors(),
            title="录屏选项")
        vals = dlg.exec_values()
        if not vals:
            return None
        cfg["clip_fmt"] = vals["fmt"]
        cfg["clip_audio"] = bool(vals["audio"])
        cfg["clip_monitor"] = int(vals["monitor"])
        try:
            storage.save_config(cfg)
        except Exception:
            pass
        return vals

    def _record_flow(self, new_step: bool):
        if self.recorder.running:
            self.recorder.stop()
            return
        if not new_step and not (0 <= self.current < len(self.guide.steps)):
            QMessageBox.information(self, "录制动画", "先选中一个步骤，或改用「录屏新增」。")
            return
        opts = self._ask_record_options()
        if not opts:
            return
        self._clip_fmt = opts["fmt"]
        self._clip_seconds = opts["secs"]
        self._clip_audio = opts["audio"]
        self._clip_monitor = opts["monitor"]
        # v2.13：录制选项里逐次指定的窗口/区域（None=跟随全局设置）
        self._clip_region = opts.get("region")
        self._clip_region_clear = bool(opts.get("region_clear", False))
        self._clip_enhance = dict(opts.get("enhance") or {})
        self._clip_new_step = new_step
        self._commit()
        self._begin_flow("准备录屏", self._do_start_record)

    def _do_start_record(self):
        self._phase = "record"
        self.clip_bar.btn_stop.setText("结束")
        _hk = (storage.load_config().get("hotkeys") or {}) \
            if hasattr(storage, "load_config") else {}
        _ksnap = (_hk.get("clip_snap") or "f7").upper()
        self.clip_bar.set_tip("%s 抓拍成新步骤 · 「暂停」冻结计时 · 点「结束」停止"
                              % _ksnap)
        self.clip_bar.set_elapsed(0, self._clip_seconds)
        self.clip_bar.btn_snap.setVisible(True)
        self.clip_bar.btn_pause.setVisible(True)
        self.clip_bar.btn_new.setVisible(True)
        self.clip_bar.reset_pause()
        # 录屏中点击 → 现场生成/合并步骤；插入位置从当前页之后算起
        self._clip_live = []
        self._clip_events = []     # 每个现场步骤创建的时刻（切讲解录音用）
        self._clip_page_row = None  # 当前页对应的现场步骤行（同页点击合并进它）
        self._clip_insert_row = (self.current + 1) if self.current >= 0 \
            else len(self.guide.steps)
        # 标定：量出计时条在**正在录的那块屏**里的真实位置（隐藏抓 P、显示抓 S，
        # 两张像素相减得包围盒），并记下那块没有工具条的桌面。不靠任何坐标换算，
        # 所以接了投屏 / 混 DPI / 条子换位置都不会再贴错地方。
        cfg = storage.load_config()
        self.bar_mask.enabled = bool(cfg.get("mask_toolbar", True))
        # 区域录制时帧只是一块裁剪矩形，遮罩的 Qt 几何标定不再对齐；
        # 录制线程也会自动停用遮罩，这里就别白标一次了。
        region = getattr(self, "_clip_region", None)
        region_mode = bool(region and len(region) >= 4)
        mon = None
        try:
            mons = recorder_mod.list_monitors()
            idx = int(getattr(self, "_clip_monitor", -1))
            if idx < 0:
                idx = int(cfg.get("clip_monitor", 0) or 0)
            mon = recorder_mod._pick_monitor(mons, idx) if mons else None
        except Exception:
            mon = None
        if mon and not region_mode:
            self.bar_mask.set_frame_monitor(mon)
        for _try in range(0 if region_mode else 2):
            try:
                self.clip_bar.adjustSize()
                QApplication.processEvents()
            except Exception:
                pass
            if self.bar_mask.calibrate(mon):
                break
            QApplication.processEvents()
        # 录制选项对话框里的增强开关只作用于本次；没走过对话框（例如继续
        # 录制）时 dict 为空，start() 各项都会自动回落到设置页配置。
        enh = dict(getattr(self, "_clip_enhance", {}) or {})
        self.recorder.start(self.guide, self._clip_seconds, self._clip_fps(),
                            self._clip_fmt,
                            audio=getattr(self, "_clip_audio", False),
                            mask=self.bar_mask, track_pages=True,
                            cursor=bool(cfg.get("clip_cursor", True)),
                            snap_key=str((cfg.get("hotkeys") or {}).get(
                                "clip_snap") or cfg.get("clip_snap_key", "f7")),
                            monitor=int(getattr(self, "_clip_monitor", -1)),
                            region=getattr(self, "_clip_region", None),
                            region_clear=bool(getattr(
                                self, "_clip_region_clear", False)),
                            zoom=enh.get("zoom"),
                            cursor_smooth=enh.get("smooth"),
                            click_sfx=enh.get("click_sfx"),
                            click_fx=enh.get("click_fx"),
                            system_audio=enh.get("system_audio"),
                            detail=enh.get("detail"))

    # ---------------- 遮罩重标定（录制中拖动计时条时触发，v2.11.3） ----------------

    def _mask_refresh_later(self, delay=140):
        """延后一点再重标：等拖动真正落定、等这帧截完（与主窗口同款节流）。"""
        if not getattr(self, "bar_mask", None) or not self.bar_mask.enabled:
            return
        t = getattr(self, "_mask_timer", None)
        if t is None:
            t = QTimer(self)
            t.setSingleShot(True)
            t.timeout.connect(self._mask_refresh_now)
            self._mask_timer = t
        t.start(int(delay))

    def _clip_frame_monitor(self):
        """编辑器录屏的帧来自哪块屏（与 _do_start_record 同一套选取逻辑）。"""
        try:
            mons = recorder_mod.list_monitors()
            idx = int(getattr(self, "_clip_monitor", -1))
            if idx < 0:
                idx = int(storage.load_config().get("clip_monitor", 0) or 0)
            return recorder_mod._pick_monitor(mons, idx) if mons else None
        except Exception:
            return None

    def _mask_refresh_now(self):
        """重新标定遮罩：隐藏计时条抓 P、显示后抓 S，像素相减出新位置。"""
        mk = getattr(self, "bar_mask", None)
        if mk is None or not mk.enabled:
            return
        if not mk.rects():                   # 计时条都没显示，没什么可挡的
            mk.clear()
            return
        mon = self._clip_frame_monitor()
        if mon:
            mk.set_frame_monitor(mon)
        try:
            mk.calibrate(mon)
        except Exception:
            traceback.print_exc()

    def _on_clip_page(self, img, rels):
        """录屏时点击后页面变了：立刻把这一页写成正式步骤（截图+标识+落盘）。

        rels 是换页前静默窗口里的全部点击位置（帧内坐标）——
        每一次点击都画上编号标识，第 1 个是主点击。
        """
        g = self.guide
        row = self._clip_insert_row
        if row is None or not (0 <= row <= len(g.steps)):
            row = len(g.steps)
        n = row + 1
        fname = g.unique_step_file()
        raw = g.raw_name_of(fname)
        pts = [list(p) for p in (rels or [])
               if isinstance(p, (list, tuple)) and len(p) >= 2]
        clicks = []
        for i, p in enumerate(pts):
            cd = {"x": int(p[0]), "y": int(p[1]), "n": i + 1}
            b = str(p[2]) if len(p) > 2 else "left"
            if b in ("right", "middle"):
                cd["btn"] = b           # 右键/中键：标注画键名签
            clicks.append(cd)
        keys = self._clip_recent_keys()
        if keys:
            from ..core import keycap
            b0 = str(pts[0][2]) if pts and len(pts[0]) > 2 else "left"
            keys = keycap.mouse_combo(keys, b0)   # 「键盘 + 鼠标」合成一条键帽
        try:
            img.save(os.path.join(g.steps_dir, raw), "PNG", compress_level=1)
            out = annotate(img, clicks=clicks, number=n,
                           keys_text=keys, **render.marker_options())
            out.save(os.path.join(g.steps_dir, fname), "PNG", compress_level=3)
        except Exception as exc:
            print("[clip] 现场步骤保存失败:", exc)
            return
        cw, ch = render.canvas_16_9(img.width, img.height)
        st = storage.Step(
            idx=n, image=fname, title="步骤 %d" % n, caption="",
            click=([pts[0][0], pts[0][1]] if pts else None),
            keys=keys, window="", kind="click",
            raw=raw, clicks=clicks,
            canvas={"w": cw, "h": ch, "bg": "#ffffff"},
            shot_box=render.fit_box(cw, ch, img.width, img.height))
        g.insert_step(row, st)
        g.mark_badge_dirty(row)     # 徽标延后统一重画，不阻塞录屏
        self._clip_live.append(row)
        self._clip_events.append(time.time())
        self._clip_page_row = row   # 之后同页的点击合并进这一步
        self._clip_insert_row = row + 1
        self.statusBar().showMessage(
            "录屏中检测到新页面 → 已记为步骤 %d。" % n, 4000)

    def _clip_recent_keys(self, window=2.0):
        """录屏现场最近一次「真快捷键」（组合键/功能键），写进现场步骤键帽。

        打字（单字母、空格）会被 keycap 的智能筛选丢掉，不会把 "A"、" "
        这种东西挂到步骤图上。
        """
        rec = getattr(self, "recorder", None)
        keys = getattr(rec, "_keys", None) if rec is not None else None
        if not keys:
            return ""
        from ..core import keycap
        rows = keycap.recent_shortcuts(keys, window=window, limit=1)
        return rows[0][1] if rows else ""

    def _on_clip_click(self, img, rels):
        """录屏时点了鼠标但页面没变：把点击合并进当前页的现场步骤。

        和「录制教程」自动模式一致——同页的每次点击都叠一个编号标识
        （本页第 1、2、3 次点击…），从原始截图重新烘焙成品图。
        当前页还没有现场步骤时（录制开始后的第一组点击），直接建成一步。
        """
        g = self.guide
        pts = [list(p) for p in (rels or [])
               if isinstance(p, (list, tuple)) and len(p) >= 2]
        if not pts:
            return
        row = getattr(self, "_clip_page_row", None)
        if row is None or not (0 <= row < len(g.steps)):
            self._on_clip_page(img, rels)      # 当前页还没有步骤 → 建一步
            return
        st = g.steps[row]
        if not getattr(st, "raw", ""):
            return                             # 没有原始截图，重烘不了
        for p in pts:
            cd = {"x": int(p[0]), "y": int(p[1]), "n": len(st.clicks) + 1}
            b = str(p[2]) if len(p) > 2 else "left"
            if b in ("right", "middle"):
                cd["btn"] = b
            st.clicks = (st.clicks or []) + [cd]
        if not st.click:
            st.click = [pts[0][0], pts[0][1]]
        nk = self._clip_recent_keys()
        if nk:
            from ..core import keycap
            b0 = str(pts[0][2]) if pts and len(pts[0]) > 2 else "left"
            st.keys = keycap.mouse_combo(nk, b0)
        st.kind = "click"
        g.renumber_clicks()
        try:
            render.rebake_clicks(g, st, render.marker_options())
        except Exception as exc:
            print("[clip] 同页点击重烘失败:", exc)
            return
        g.save()
        n = len(st.clicks)
        self.statusBar().showMessage(
            "同页点击 → 已并入步骤 %d（本页第 %d 次点击）。" % (st.idx, n), 3000)

    def _on_snap_clicked(self):
        """悬浮条「抓拍」：走主功能高级截图（请录制线程发 snap_ui_requested）。"""
        if self.recorder.running:
            self.recorder.request_snapshot()

    def _on_snap_ui(self):
        """录屏中抓拍请求：弹主功能高级截图覆盖层，确认后落成新步骤。"""
        host = getattr(self, "host", None)
        if host is None or not hasattr(host, "start_recording_snap"):
            # 没有主窗口（测试 / 独立运行）：旧的直拍流程已删，
            # 这里不能回 request_snapshot（会再次发请求死循环）
            self.statusBar().showMessage("抓拍需要主窗口接管（高级截图）。", 4000)
            return
        # 覆盖层打开期间，鼠标点击都落在截图 UI 上——不能算成页面点击
        # （否则标注动作会被并进步骤图、误判换页）。关层后恢复原状。
        self._snap_ui_track0 = bool(getattr(self.recorder, "_track", False))
        try:
            self.recorder._track = False
        except Exception:
            pass
        host.start_recording_snap(self._on_snap_saved, mask=self.bar_mask,
                                  on_closed=self._on_snap_ui_closed)

    def _on_snap_ui_closed(self):
        """截图覆盖层关掉（保存或取消都会走这里）：恢复点击换页检测。"""
        try:
            self.recorder._track = bool(getattr(self, "_snap_ui_track0", False))
        except Exception:
            pass

    def _on_snap_saved(self, rec):
        """主功能抓拍确认完成：成品图（裁切+标注已烘焙）插入步骤流。"""
        path = (rec or {}).get("path", "")
        try:
            from PIL import Image as _PILImage
            img = _PILImage.open(path)
            img.load()
        except Exception as exc:
            print("[clip] 抓拍成品读取失败:", exc)
            return
        self._insert_snap_step(img)

    def _insert_snap_step(self, img):
        """把一张抓拍图立即记为一个新步骤（无点击标识）。"""
        g = self.guide
        row = self._clip_insert_row
        if row is None or not (0 <= row <= len(g.steps)):
            row = len(g.steps)
        n = row + 1
        fname = g.unique_step_file()
        raw = g.raw_name_of(fname)
        try:
            img.save(os.path.join(g.steps_dir, raw), "PNG", compress_level=1)
            img.save(os.path.join(g.steps_dir, fname), "PNG", compress_level=3)
        except Exception as exc:
            print("[clip] 抓拍保存失败:", exc)
            return
        # 抓拍图绝不缩小（裁切区域常是方块/长条，按 16:9 硬塞会缩糊）
        cw, ch = render.canvas_for_image(img.width, img.height)
        st = storage.Step(
            idx=n, image=fname, title="抓拍 %d" % n, caption="",
            click=None, keys="", window="", kind="click", raw=raw,
            clicks=[],
            canvas={"w": cw, "h": ch, "bg": "#ffffff"},
            shot_box=render.fit_box(cw, ch, img.width, img.height))
        g.insert_step(row, st)
        g.mark_badge_dirty(row)
        self._clip_live.append(row)
        self._clip_events.append(time.time())
        self._clip_page_row = row   # 抓拍也算当前页：之后同页点击并入它
        self._clip_insert_row = row + 1
        self.statusBar().showMessage(
            "已抓拍 → 新步骤 %d（录屏继续中）。" % n, 4000)

    def keyPressEvent(self, e):
        """Ctrl+V 粘图：剪贴板里的截图/图片直接变成新的一步。

        焦点在标题/说明输入框时事件不会冒泡到这儿，输入框自己的粘贴照常工作。
        """
        if e.matches(QKeySequence.Paste) or (
                e.key() == Qt.Key_V and (e.modifiers() & Qt.ControlModifier)):
            if self._paste_image_step():
                return
        super().keyPressEvent(e)

    def _clipboard_image(self):
        """从剪贴板取一张图：优先位图，其次复制的图片文件。"""
        cb = QApplication.clipboard()
        if cb is None:
            return None
        try:
            img = cb.image()
            if img is not None and not img.isNull():
                return img
            md = cb.mimeData()
            for u in (md.urls() if md is not None else []):
                p = u.toLocalFile()
                if p and os.path.isfile(p) and p.lower().endswith(
                        (".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif")):
                    qi = QImage(p)
                    if not qi.isNull():
                        return qi
        except Exception:
            pass
        return None

    def _paste_image_step(self):
        """把剪贴板里的图插成当前页后面的一步（无点击标识，编号不占号）。"""
        if self.guide is None:
            return False
        img = self._clipboard_image()
        if img is None:
            return False
        g = self.guide
        row = self.current + 1 if self.current >= 0 else len(g.steps)
        row = max(0, min(row, len(g.steps)))
        n = row + 1
        fname = g.unique_step_file()
        raw = g.raw_name_of(fname)
        p_raw = os.path.join(g.steps_dir, raw)
        p_out = os.path.join(g.steps_dir, fname)
        try:
            os.makedirs(g.steps_dir, exist_ok=True)
            if not img.save(p_raw, "PNG"):
                return False
            shutil.copy2(p_raw, p_out)
        except Exception as exc:
            QMessageBox.warning(self, "粘贴失败", "图片存不下来：\n%s" % exc)
            return False
        # 粘贴进来的图不缩小（可能是一小块截图，按 16:9 硬塞会糊）
        cw, ch = render.canvas_for_image(img.width(), img.height())
        st = storage.Step(
            idx=n, image=fname, title="粘贴 %d" % n, caption="",
            click=None, keys="", window="", kind="canvas", raw=raw,
            clicks=[],
            canvas={"w": cw, "h": ch, "bg": "#ffffff"},
            shot_box=render.fit_box(cw, ch, img.width(), img.height()))
        g.insert_step(row, st)
        g.mark_badge_dirty(row)
        self.reload(keep_row=row)
        self.statusBar().showMessage("已粘贴为新步骤 %d（Ctrl+V 随时可用）" % n, 5000)
        return True

    def _on_bar_pause(self, on):
        """悬浮条「暂停/继续」：画面不抓、计时冻结。"""
        if not self.recorder.running:
            return
        if on:
            self.recorder.pause()
            self.statusBar().showMessage("录屏已暂停（计时冻结），点「继续」接着录。")
        else:
            self.recorder.resume()
            self.statusBar().showMessage("继续录屏。")

    def _on_bar_new_project(self):
        """录屏中「新开项目」：结束本段录屏存进当前教程，随即新开一份教程接着录。"""
        if not self.recorder.running:
            return
        self._clip_new_project = True
        self.recorder.stop()        # 走正常收尾，_on_rec_finished 里接力

    def _switch_guide(self, guid):
        """编辑器原地换一份教程（新开项目用）。"""
        self.guid = guid
        self._clip_live = []
        self._clip_events = []
        self._clip_page_row = None
        self._clip_insert_row = None
        self.current = -1
        self.reload(0)

    def _attach_step_voices(self, info):
        """录屏中现场生成的步骤（抓拍/换页）按事件时刻切讲解录音，一页一段。

        录屏音轨是一整条（合成进 mp4 的同时留着 wav），录制器为每个现场
        步骤记一个时刻；这里按「某步创建之后说的话归这一步」切给各步骤——
        与「录制教程」模式的 mark() 切段语义一致。切完整条 wav 删除
        （mp4 里已有同样的音轨，不留重复文件）。
        """
        wav = info.get("voice_wav") or ""
        rows = list(getattr(self, "_clip_live", None) or [])
        a0 = float(info.get("audio_started") or 0.0)
        # 优先用编辑器自己记的创建时刻（与现场步骤严格一一对应），
        # 取不到再退回录制器的事件表
        own = sorted(getattr(self, "_clip_events", None) or [])
        if own and a0 > 0:
            evs = [(max(0.0, t - a0), "step") for t in own]
        else:
            evs = sorted((float(t), str(k)) for t, k in (info.get("events") or []))
        if not wav or not os.path.isfile(wav) or not rows or not evs:
            return
        try:
            total = float(voice.wav_seconds(wav) or 0.0)
        except Exception:
            total = 0.0
        if total <= 0.05:
            return
        k = min(len(rows), len(evs))
        if k <= 0:
            return
        rows = rows[-k:]                       # 数量对不上就从末尾对齐
        bounds = [t for t, _k in evs[-k:]] + [total]
        stamp = time.strftime("%Y%m%d_%H%M%S")
        min_frames = int(voice.MIN_SEG_SEC * voice.SAMPLE_RATE)
        made = 0
        for i, row in enumerate(rows):
            if not (0 <= row < len(self.guide.steps)):
                continue
            f0 = int(bounds[i] * voice.SAMPLE_RATE)
            f1 = int(bounds[i + 1] * voice.SAMPLE_RATE)
            if f1 - f0 < min_frames:
                continue                       # 段太短，没有讲解价值
            name = "voice_%s_%03d.wav" % (stamp, i + 1)
            try:
                voice.VoiceRecorder._slice_wav(wav, f0, f1,
                                               self.guide.voice_path(name))
            except Exception as exc:
                print("[clip] 录音切片失败:", exc)
                continue
            st = self.guide.steps[row]
            st.voice = name
            st.voice_dur = round((f1 - f0) / float(voice.SAMPLE_RATE), 2)
            made += 1
        if info.get("has_audio"):
            try:
                os.remove(wav)          # 音轨已合成进 mp4，切片完就删整条 wav
            except Exception:
                pass                    # 合成失败时 wav 还被 info["voice"] 引用，留着
        if made:
            self.guide.save()
            self.statusBar().showMessage(
                "已把讲解录音切给 %d 个现场步骤（导出时会带上）。" % made, 6000)

    def _on_rec_tick(self, secs):
        self.clip_bar.set_elapsed(secs, self._clip_seconds)

    def _on_rec_failed(self, msg):
        self._abort_flow(msg)

    def _on_rec_finished(self, info):
        self._phase = None
        self.clip_bar.hide()
        self.clip_bar.btn_snap.setVisible(False)
        self.clip_bar.btn_pause.setVisible(False)
        self.clip_bar.btn_new.setVisible(False)
        self.clip_bar.reset_pause()
        self._restore_window()
        self._attach_step_voices(info)

        from ..core import cliplib
        # ---- 分段录制（超长自动打包）：每段单独收编，之后每段一页 ----
        seg_names = list(info.get("segments") or [])
        seg_durs = list(info.get("seg_durs") or [])
        seg_infos = []
        if len(seg_names) <= 1:
            # 片段统一收编进录屏素材库：录屏从此是可复用的素材，
            # 能被别的教程、别的步骤再挑一次（失败则留在本教程目录里，不影响功能）。
            try:
                info = cliplib.adopt_info(self.guide, info)
            except Exception as exc:
                print("[clip] 入库失败:", exc)
            seg_infos = [info]
        else:
            for k, name in enumerate(seg_names):
                si = {"video": name, "gif": "", "poster": "",
                      "duration": float(seg_durs[k]) if k < len(seg_durs) else 0.0,
                      "voice": info.get("voice", ""),
                      "audio_sec": info.get("audio_sec", 0.0),
                      "has_audio": info.get("has_audio", False),
                      "dir": info.get("dir", "")}
                try:
                    si = cliplib.adopt_info(self.guide, si)
                except Exception as exc:
                    print("[clip] 第 %d 段入库失败:" % (k + 1), exc)
                seg_infos.append(si)
            # 第 2 段起没有现成封面：从视频里抽首帧补一张
            for k, si in enumerate(seg_infos):
                if k == 0 or not si.get("video"):
                    continue
                vp = self.guide.clip_path(si["video"])
                pp = ""
                if vp and os.path.isfile(vp):
                    pp = os.path.join(self.guide.clips_dir,
                                      si["video"][:-4] + "_poster.png")
                    try:
                        if not media.extract_frame(vp, pp, at=0.0):
                            pp = ""
                    except Exception:
                        pp = ""
                si["poster"] = pp or (info.get("poster") or "")

        # 录屏一律「单独一个画布页」：视频铺满整页；分了段的每段一页（自动排序）。
        # 录制过程中现场生成的截图页原样保留，视频排在它们后面。
        if self._clip_new_step or len(seg_infos) > 1 or \
                not (0 <= self.current < len(self.guide.steps)):
            row = self._clip_insert_row
            for si in seg_infos:
                row = self._add_clip_page(si, row)
                row = row + 1 if row is not None else None
            if getattr(self, "_clip_new_project", False):
                self._clip_new_project = False
                self._new_project_after_record()
            return

        # 「本步录屏」= 叠在当前页（老功能，保留；分段录制不会走到这里）
        target_row = self.current
        st = self.guide.steps[target_row]
        st.video = info.get("video", "")
        st.gif = info.get("gif", "")
        st.poster = info.get("poster", "")
        st.duration = info.get("duration", 0.0)
        if info.get("voice"):
            st.voice = info.get("voice", "")
            st.voice_dur = float(info.get("audio_sec") or 0.0)
        # 空白画布页放视频时铺满整页，不用默认的右下角小窗
        if getattr(st, "kind", "") == "canvas":
            cw = int(st.canvas.get("w") or 0) or 1920
            ch = int(st.canvas.get("h") or 0) or 1080
            st.clip_box = [0, 0, cw, ch]
        self.guide.save()
        self.reload(self._clip_live[-1] if self._clip_live else self.current)
        self._ensure_badges()
        self.statusBar().showMessage(
            "步骤 %d 已更新录屏（%.1f 秒，%s%s）%s。想让它独占一页，用「录屏」页的"
            "「拆成独立画布页」。"
            % (st.idx, st.duration, "mp4" if st.video else "gif",
               "，带声音" if info.get("has_audio") else "",
               "，录屏中新增 %d 页" % len(self._clip_live)
               if self._clip_live else ""))
        if getattr(self, "_clip_new_project", False):
            self._clip_new_project = False
            self._new_project_after_record()

    def _new_project_after_record(self):
        """录屏「新开项目」接力：问名字 → 建新教程 → 原地切换 → 接着录。"""
        base = self.guide.name or "新教程"
        name, ok = QInputDialog.getText(self, "新开项目", "新教程名称：",
                                        text=base + " (2)")
        if not ok or not name.strip():
            self.statusBar().showMessage("已留在「%s」，可随时再录。" % base)
            return
        g = storage.Guide(name=name.strip(), category=self.guide.category)
        g.save()
        self._switch_guide(g.guid)
        self.statusBar().showMessage("已新开教程「%s」，正在接着录屏…" % g.name)
        self._begin_flow("准备录屏", self._do_start_record)

    def _add_clip_page(self, info, row=None):
        """新建一个「视频独占整页」的画布页，插在 index=row 的位置（默认末尾）。"""
        g = self.guide
        if row is None or not (0 <= row <= len(g.steps)):
            row = len(g.steps)
        st = render.clip_page_step(g, info, idx=row + 1)
        g.insert_step(row, st)
        g.mark_badge_dirty(row)
        g.save()
        self.reload(row)
        self._ensure_badges()
        self.statusBar().showMessage(
            "已新建录屏页 %d（%.1f 秒，%s%s）——视频独占这个画布。"
            % (st.idx, st.duration, "mp4" if st.video else "gif",
               "，带声音" if info.get("has_audio") else ""), 9000)
        return row

    def _clip_to_page(self):
        """把当前页上的录屏拆到独立画布页（老教程也能一键整理）。"""
        if not (0 <= self.current < len(self.guide.steps)):
            return
        st = self.guide.steps[self.current]
        if not (st.video or st.gif):
            QMessageBox.information(self, "拆成独立画布页",
                                    "这一页没有录屏片段。")
            return
        n = len(self.guide.steps)
        if QMessageBox.question(
                self, "拆成独立画布页",
                "把这一页的录屏拆到新的画布页（视频独占整页）？\n"
                "原页只保留截图与标注。",
                QMessageBox.Yes | QMessageBox.No) != QMessageBox.Yes:
            return
        info = render.detach_clip(st)
        g = self.guide
        g.save()
        row = self._add_clip_page(info, self.current + 1)
        self.statusBar().showMessage(
            "已把录屏拆成第 %d 页（共 %d 页）。" % (row + 1, n), 7000)

    def _stop_record(self):
        if self.recorder.running:
            self.recorder.stop()
            self.statusBar().showMessage("正在收尾并生成片段…")
        else:
            self.statusBar().showMessage("当前没有在录屏。", 4000)

    # ---------------- 从素材库选用片段 ----------------
    def _pick_clip(self):
        """「选用片段」：素材库里挑一段（可截取其中一段）插进教程。"""
        from .clip_picker import ClipPicker
        dlg = ClipPicker(self, allow_overlay=bool(self.guide.steps))
        if dlg.exec() != QDialog.Accepted or not dlg.result_info:
            return
        ri = dlg.result_info
        rec = ri.get("rec") or {}
        if not rec:
            return
        info = {"video": rec.get("file", ""), "gif": rec.get("gif", ""),
                "poster": rec.get("poster", ""),
                "duration": float(rec.get("seconds") or 0.0),
                "has_audio": bool(rec.get("has_audio")), "audio_sec": 0.0}
        if not ri.get("full"):
            sliced = self._slice_clip(rec, ri.get("start", 0.0), ri.get("end", 0.0))
            if not sliced:
                return
            info = sliced

        if ri.get("new_page") or not (0 <= self.current < len(self.guide.steps)):
            row = self._add_clip_page(info, self.current + 1 if self.current >= 0
                                      else len(self.guide.steps))
            self.statusBar().showMessage(
                "已从素材库插入录屏页 %d（%.1f 秒）。" % (row + 1, info["duration"]), 9000)
            return

        # 叠到当前页（小窗）
        st = self.guide.steps[self.current]
        st.video = info.get("video", "")
        st.gif = info.get("gif", "")
        st.poster = info.get("poster", "")
        st.duration = info.get("duration", 0.0)
        if getattr(st, "kind", "") == "canvas":
            cw = int(st.canvas.get("w") or 0) or 1920
            ch = int(st.canvas.get("h") or 0) or 1080
            st.clip_box = [0, 0, cw, ch]
        self.guide.save()
        self.reload(self.current)
        self._ensure_badges()
        self.statusBar().showMessage(
            "步骤 %s 已挂上素材库片段（%.1f 秒）。"
            % (st.title or st.idx, st.duration), 9000)

    def _slice_clip(self, rec, start: float, end: float):
        """把片段的一段截成新素材，返回可直接用的 info（失败空字典）。"""
        src = rec.get("path") or cliplib.path_of(rec)
        if not src:
            return {}
        tmp = os.path.join(cliplib.library_dir(), "_slice_tmp.mp4")
        title = "%s（%.1f-%.1f 秒）" % ((rec.get("title") or "片段").split("（")[0],
                                       start, end)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            if not media.trim(src, tmp, start, end):
                QMessageBox.warning(self, "截取片段", "ffmpeg 截取失败，换一段试试。")
                return {}
            new = cliplib.add_file(tmp, title=title, move=True)
        finally:
            QApplication.restoreOverrideCursor()
        if not new:
            QMessageBox.warning(self, "截取片段", "截取后入库失败。")
            return {}
        return {"video": new.get("file", ""), "gif": "", "poster": new.get("poster", ""),
                "duration": float(new.get("seconds") or 0.0),
                "has_audio": bool(new.get("has_audio")), "audio_sec": 0.0}

    def _on_clip_cursor_toggled(self, on):
        cfg = storage.load_config()
        cfg["clip_cursor"] = bool(on)
        try:
            storage.save_config(cfg)
        except Exception:
            pass
        self.statusBar().showMessage(
            "录屏时%s画鼠标光标。" % ("会" if on else "不"), 5000)

    def _on_cursor_size_changed(self, _index=None):
        cfg = storage.load_config()
        cfg["clip_cursor_size"] = int(self.cb_cursor_size.currentData() or 28)
        try:
            storage.save_config(cfg)
        except Exception:
            pass

    def _on_clip_fps_changed(self, _index=None):
        cfg = storage.load_config()
        cfg["clip_fps"] = int(self.cb_fps.currentData() or 12)
        try:
            storage.save_config(cfg)
        except Exception:
            pass

    def _on_clip_keys_toggled(self, on):
        cfg = storage.load_config()
        cfg["clip_keys"] = bool(on)
        try:
            storage.save_config(cfg)
        except Exception:
            pass
        self.statusBar().showMessage(
            "录屏时%s把按下的快捷键画进画面。" % ("会" if on else "不再"), 5000)

    def _on_keys_size_changed(self, _index=None):
        cfg = storage.load_config()
        cfg["clip_keys_size"] = int(self.cb_keys_size.currentData() or 26)
        try:
            storage.save_config(cfg)
        except Exception:
            pass

    def _on_clip_quality_changed(self, _index=None):
        """切档位：同时把「显式分辨率」清掉，让档位自带的宽度生效。"""
        name = str(self.cb_quality.currentData() or media.QUALITY_DEFAULT)
        cfg = storage.load_config()
        cfg["clip_quality"] = name
        cfg["clip_max_width"] = -1          # -1 = 跟随档位
        q = media.quality_of(cfg)
        cfg["clip_crf"] = q["crf"]
        try:
            storage.save_config(cfg)
        except Exception:
            pass
        self.statusBar().showMessage(
            "录屏画质：%s（%s宽 · CRF %d）" % (q["label"],
                                             q["width"] or "屏幕原尺寸", q["crf"]), 6000)

    # ---------------- 后台补画步骤号徽标 ----------------
    def _ensure_badges(self):
        """录制/插页期间欠下的徽标重画，放到后台线程，不卡界面。"""
        if self.guide is None or self.guide.badge_dirty_from is None:
            return
        if self._bake_thread is not None and self._bake_thread.isRunning():
            return
        self._bake_worker = _BakeWorker(self.guide)
        self._bake_thread = QThread()          # 不带 parent 才能 moveToThread
        w = self._bake_worker
        w.moveToThread(self._bake_thread)
        self._bake_thread.started.connect(w.run)
        w.done.connect(self._on_badges_done)
        self._bake_thread.start()

    def _on_badges_done(self, n):
        if self._bake_thread is not None:
            self._bake_thread.quit()
            self._bake_thread.wait(3000)
        self._bake_thread = None
        self._bake_worker = None
        if n > 0:
            self.statusBar().showMessage("已更新 %d 页的步骤号徽标。" % n, 4000)
            # 正在标注时不打断画布，其余情况刷新缩略图
            if self._canvas is None:
                self.reload()

    # ================= 新建画布页 / 标识颜色 =================
    def _add_canvas_page(self):
        """在当前步之后插入一张空白画布页（可放图片、视频或标注）。"""
        self._commit()
        cur = self.guide.steps[self.current] \
            if 0 <= self.current < len(self.guide.steps) else None
        if cur is not None:
            cw = int(cur.canvas.get("w") or 0) or 1920
            ch = int(cur.canvas.get("h") or 0) or 1080
            bg = (cur.canvas.get("bg") or "#ffffff").strip() or "#ffffff"
        else:
            cw, ch, bg = 1920, 1080, "#ffffff"
        cw, ch = max(160, cw), max(90, ch)

        name = self.guide.unique_step_file()
        raw = self.guide.raw_name_of(name)
        from ..core.render import _hex_rgb
        blank = Image.new("RGB", (cw, ch), _hex_rgb(bg))
        try:
            blank.save(os.path.join(self.guide.steps_dir, raw), "PNG", compress_level=1)
            blank.save(os.path.join(self.guide.steps_dir, name), "PNG", compress_level=3)
        except Exception as exc:
            QMessageBox.warning(self, "新建画布", "写入空白画布失败：%s" % exc)
            return

        idx = (self.current + 1) if self.current >= 0 else len(self.guide.steps)
        st = storage.Step(idx=idx + 1, image=name, title="步骤 %d" % (idx + 1),
                          kind="canvas", raw=raw, clicks=[],
                          canvas={"w": cw, "h": ch, "bg": bg},
                          shot_box=[0, 0, cw, ch])
        self.guide.insert_step(idx, st)
        self.guide.mark_badge_dirty(idx)   # 徽标后台补画，不阻塞界面
        self.reload(idx)
        self.statusBar().showMessage(
            "已插入空白画布（%d×%d）：可「替换图片」放图、录一段视频，或直接标注。" % (cw, ch), 9000)

    def _pick_marker_color(self):
        """改鼠标标识颜色，并把本教程所有页面重新烘焙一遍。"""
        cfg = storage.load_config()
        cur = QColor(cfg.get("marker_color", "#e74c3c"))
        c = QColorDialog.getColor(cur, self, "鼠标标识颜色")
        if not c.isValid() or c.name() == cur.name():
            return
        cfg["marker_color"] = c.name()
        storage.save_config(cfg)
        n = render.rebake_all(self.guide, render.marker_options(cfg))
        self.reload(self.current)
        self.page.reload()
        self.statusBar().showMessage(
            "标识颜色已改为 %s，重新烘焙了 %d 页（新录制也会用这个颜色）。" % (c.name(), n), 9000)

    def _play_clip(self):
        if not (0 <= self.current < len(self.guide.steps)):
            return
        st = self.guide.steps[self.current]
        name = st.video or st.gif
        p = self.guide.clip_path(name)
        if not name or not os.path.isfile(p):
            # 本页没有自己的片段：退回教程「同时录屏」的全程录像，
            # 从本页对应的起始秒（Step.clip_at）接着播。
            sp = self.guide.session_video_path()
            at = float(getattr(st, "clip_at", -1.0))
            if sp and at >= 0:
                self._player_win = video_player.play_file(
                    self, sp,
                    "对应录屏 · 第 %d 步（从 %d:%04.1f 开始）"
                    % (st.idx, int(at // 60), at % 60),
                    start_ms=int(at * 1000))
                return
            QMessageBox.information(self, "播放录屏", "这一步还没有录屏片段。")
            return
        # 软件内播放（v2.4）：原来交给系统播放器，会弹到最前面抢焦点，
        # 全屏看细节也做不到；现在内嵌播放，双击画面或 F11 直接全屏。
        self._player_win = video_player.play_file(
            self, p, "播放录屏 · 第 %d 步 %s" % (st.idx, st.title or ""))

    def _open_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.guide.dir))

    # ================= 文本 / 排序 / 删除 =================
    def _commit(self):
        if not (0 <= self.current < len(self.guide.steps)):
            return
        st = self.guide.steps[self.current]
        st.title = self.edit_title.text().strip() or ("步骤 %d" % st.idx)
        st.caption = self.edit_cap.toPlainText().strip()
        self.guide.save()
        self.refresh_row()

    def _move(self, delta):
        if self.current < 0:
            return
        self._commit()
        row = min(self.current, self.current + delta)
        self.guide.move_step(self.current, delta)
        self.guide.mark_badge_dirty(row)  # 徽标后台补画
        self.reload(self.current + delta)

    # ---- 拖动排序 ----
    def _selected_rows(self):
        """列表里选中的行号（升序，去重）。"""
        rows = sorted({i.row() for i in self.list.selectedIndexes()})
        if not rows and 0 <= self.current < len(self.guide.steps):
            rows = [self.current]
        return rows

    def _on_rows_moved(self, *_args):
        """列表拖动结束后：把视觉顺序写回 guide.steps，并重排步骤号。"""
        if getattr(self, "_list_busy", False):
            return
        order = []
        for i in range(self.list.count()):
            it = self.list.item(i)
            v = it.data(Qt.UserRole) if it is not None else None
            if v is None:
                return                    # 不是按 reload 建的列表，放弃处理
            order.append(int(v))
        n = len(self.guide.steps)
        if sorted(order) != list(range(n)) or order == list(range(n)):
            return                        # 顺序没变 / 数据对不上，不动
        self._list_busy = True
        try:
            self._commit()
            keep_step = self.guide.steps[self.current] \
                if 0 <= self.current < n else None
            if not self.guide.reorder(order):
                return
            self.guide.mark_badge_dirty(0)    # 顺序全变了，徽标后台补画
            keep = self.guide.steps.index(keep_step) if keep_step in self.guide.steps else 0
            self.reload(keep)
            self.statusBar().showMessage(
                "顺序已更新，步骤号已重排（共 %d 步；每页的点击编号各自从 1 开始，不受影响）。" % len(self.guide.steps), 7000)
        finally:
            self._list_busy = False

    def _delete(self):
        """删除选中页面：单选走原逻辑，多选一次删多页。"""
        rows = self._selected_rows()
        if not rows:
            return
        if len(rows) == 1:
            self.current = rows[0]
            self._delete_one()
            return
        ok = QMessageBox.question(
            self, "删除步骤",
            "确定删除选中的 %d 页吗？对应的截图、录屏、录音也会一起删除。" % len(rows))
        if ok != QMessageBox.Yes:
            return
        # 从后往前删，前面的行号就不会跳
        for row in sorted(rows, reverse=True):
            if 0 <= row < len(self.guide.steps):
                self._remove_files(self.guide.steps[row])
                self.guide.remove_step(row)
        self.guide.mark_badge_dirty(min(rows))   # 徽标后台补画
        first = min(rows)
        self.reload(min(first, max(len(self.guide.steps) - 1, 0)))
        self.statusBar().showMessage("已删除 %d 页。" % len(rows), 6000)

    def _delete_one(self):
        if self.current < 0:
            return
        st = self.guide.steps[self.current]
        ok = QMessageBox.question(
            self, "删除步骤", "确定删除「步骤 %d」吗？对应的截图与录屏也会一起删除。" % st.idx)
        if ok != QMessageBox.Yes:
            return
        self._remove_files(st)
        self.guide.remove_step(self.current)
        self.guide.mark_badge_dirty(self.current)   # 徽标后台补画
        self.reload(min(self.current, max(len(self.guide.steps) - 1, 0)))

    def _remove_files(self, st):
        paths = [self.guide.image_path(st), self.guide.raw_path(st)]
        own = os.path.abspath(self.guide.clips_dir).lower()
        for name in (st.video, st.gif, st.poster):
            if not name:
                continue
            p = self.guide.clip_path(name)
            # 素材库里的片段是跨教程共享的资源：删一页不能把别处还在用的视频删了，
            # 只有本教程自己 clips/ 目录下的文件才跟着页面一起清理。
            if p and os.path.dirname(os.path.abspath(p)).lower() == own:
                paths.append(p)
        if getattr(st, "voice", ""):
            paths.append(self.guide.voice_path(st.voice))
        for p in paths:
            try:
                if p and os.path.isfile(p):
                    os.remove(p)
            except Exception:
                pass

    # ================= 导出 =================
    def _export(self, kind):
        self._commit()
        if not self.guide.steps:
            QMessageBox.information(self, "导出", "教程里还没有步骤。")
            return
        filters, ext = EXPORT_FILTERS[kind]
        safe = "".join(c for c in self.guide.name if c not in r'\/:*?"<>|').strip() or "教程"
        default_dir = os.path.join(os.path.expanduser("~"), "Desktop")
        if not os.path.isdir(default_dir):
            default_dir = os.path.expanduser("~")
        path, _ = QFileDialog.getSaveFileName(
            self, "导出 %s" % ext.lstrip(".").upper(),
            os.path.join(default_dir, safe + ext), filters)
        if not path:
            return
        try:
            self.statusBar().showMessage("正在导出，请稍候……")
            if kind == "pptx":
                exporters.export_pptx(self.guide, path)
            elif kind == "pdf":
                exporters.export_pdf(self.guide, path)
            elif kind == "htmlzip":
                path = exporters.export_html(self.guide, path, mode="package")
            else:
                path = exporters.export_html(self.guide, path, mode="single")
        except Exception as exc:
            QMessageBox.critical(self, "导出失败", "导出时出错：\n%s" % exc)
            self.statusBar().showMessage("导出失败")
            return
        self.statusBar().showMessage("已导出：%s" % path)
        tip = "已导出：\n%s\n\n现在打开看看吗？" % path
        if kind == "htmlzip":
            tip += "\n\n（zip 里是「%s」文件夹，含 index.html 与 assets/，" \
                   "解压后双击 index.html 即可，音频视频都在里面。）" % self.guide.name
        if QMessageBox.question(self, "导出成功", tip) == QMessageBox.Yes:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def closeEvent(self, e):
        if self.recorder.running:
            self.recorder.stop()
        if self._canvas is not None:
            self._finish_annot(True)
        self._commit()
        # 后台补徽标的线程：等它收完尾再退，否则退出时会崩（exit 127）
        if self._bake_thread is not None and self._bake_thread.isRunning():
            self._bake_thread.quit()
            self._bake_thread.wait(5000)
        if self.on_close:
            self.on_close(self.guid)
        # 关教程页面绝不带走主界面：万一主窗口此时不可见（被关掉/最小化），
        # 把它拉回前台——教程窗口只是从属页面，主界面必须始终留着。
        host = self.host
        if host is not None:
            try:
                if not host.isVisible():
                    host.showNormal()
                host.raise_()
                host.activateWindow()
            except RuntimeError:
                pass        # 主窗口已被销毁（极端情况），无能为力
        super().closeEvent(e)
