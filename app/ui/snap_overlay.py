# -*- coding: utf-8 -*-
"""PixPin 式高级截图覆盖层（v2.9 全面升级）。

界面结构照 PixPin：
  ① 选框阶段：冻结帧 + 顶部模式条（框选 / 全屏 / 活动窗口 / 异形）
  ② 标注阶段：选框蓝色描边 + 8 个缩放控制点 + 尺寸标签；
     选框下方白色两行工具条：
       第一行  拖动柄 · 矩形 椭圆 直线 箭头 画笔 荧光笔 文字 序号 马赛克 |
               撤销 重做 | AI 识别 | 贴图 复制 保存 关闭 | 更多
       第二行  填充开关 · 线宽 · 线型 · 8 色色板 · 自定义颜色
  ③ 右键菜单：复制 / 保存 / 撤销 / 重做 / 清除所有标注 / AI 识文字 /
     翻译 / 表格 / 公式 / 贴图 / 另存为 / 取消
  ④ 贴图（Ctrl+T）：把截出来的图钉在屏幕上（置顶、可拖动、滚轮缩放）

「冻结屏幕」思路不变：启动瞬间抓下整屏成图，之后全屏显示这张图，
底下窗口怎么变都不会让选框和画面错位。

坐标空间：
  widget 坐标 = 覆盖层窗口逻辑像素（鼠标事件、绘制）
  image  坐标 = 冻结帧物理像素（裁切、标注元数据）
  标注元数据统一存 **image 坐标**，保存时才整体平移到裁切图本地坐标——
  这样拖动/缩放选框后标注不会跟着漂。
"""
import ctypes
import math
import os
import tempfile
import time

from PySide6.QtCore import (QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt,
                            QTimer, Signal)
from PySide6.QtGui import (QColor, QFont, QIcon, QImage, QPainter, QPainterPath,
                           QPen, QPixmap, QPolygonF)
from PySide6.QtWidgets import (QApplication, QButtonGroup, QColorDialog,
                               QFileDialog, QFrame, QGraphicsDropShadowEffect,
                               QHBoxLayout, QLabel,
                               QMenu, QPushButton, QTextEdit, QVBoxLayout,
                               QWidget)

from ..core import snaplib
from . import icons, pixmap_util

MODES = ("rect", "full", "window", "lasso")
MODE_LABELS = {"rect": "框选", "full": "全屏", "window": "活动窗口", "lasso": "异形"}

TOOLS = ("rect", "ellipse", "line", "arrow", "pen", "marker", "text", "num",
         "mosaic")
TOOL_LABELS = {"rect": "矩形", "ellipse": "椭圆", "line": "直线", "arrow": "箭头",
               "pen": "画笔", "marker": "荧光笔", "text": "文字", "num": "序号",
               "mosaic": "马赛克"}
TOOL_ICONS = {"rect": "crop_square", "ellipse": "circle", "line": "horizontal_rule",
              "arrow": "near_me", "pen": "draw", "marker": "gesture",
              "text": "text_fields", "num": "format_list_numbered",
              "mosaic": "blur_on"}

PALETTE = ("#e74c3c", "#f39c12", "#f1c40f", "#2ecc71",
           "#3498db", "#9b59b6", "#2c3e50", "#ffffff")
WIDTHS = (2, 4, 6, 10)
ACCENT = "#1668dc"
INK = "#2b2f36"
GA_ROOT = 2

# 录制中也会弹截图 UI：让截图窗口（覆盖层 / 贴图）从录屏画面里消失
WDA_EXCLUDEFROMCAPTURE = 0x00000011


def _exclude_from_capture(w):
    """SetWindowDisplayAffinity：录屏 / 抓屏里排除本窗口。

    WDA_EXCLUDEFROMCAPTURE（Win10 2004+）直接从采集里抠掉；老系统退
    WDA_MONITOR（采到黑块，总比截图 UI 露在教程视频里强）。
    非 Windows / 无 winId 时静默跳过。
    """
    try:
        hwnd = int(w.winId())
        user32 = ctypes.windll.user32
        if not user32.SetWindowDisplayAffinity(ctypes.c_void_p(hwnd),
                                               WDA_EXCLUDEFROMCAPTURE):
            user32.SetWindowDisplayAffinity(ctypes.c_void_p(hwnd), 0x00000001)
    except Exception:
        pass


def window_rect_at(x, y):
    """光标处顶层窗口的物理像素矩形（拿不到返回 None）。"""
    try:
        user32 = ctypes.windll.user32

        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        pt = POINT(int(x), int(y))
        hwnd = user32.WindowFromPoint(pt)
        if not hwnd:
            return None
        hwnd = user32.GetAncestor(hwnd, GA_ROOT) or hwnd
        rc = RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rc)):
            return None
        return (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
    except Exception:
        return None


# ==================================================================
# 小工具：自定义图标
# ==================================================================
def _copy_icon(color=INK, size=18):
    """两个叠起来的方框 = 复制（Material 没有现成的，自己画）。"""
    pm = QPixmap(size * 2, size * 2)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setPen(QPen(QColor(color), 3))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(QRectF(9, 9, 18, 18), 3, 3)
    p.drawRoundedRect(QRectF(15, 15, 18, 18), 3, 3)
    p.end()
    return QIcon(pm)


def _dots_icon(color=INK, size=18):
    """三点「更多」。"""
    pm = QPixmap(size * 2, size * 2)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    for i in (-1, 0, 1):
        p.drawEllipse(QPointF(size + i * 9, size), 2.6, 2.6)
    p.end()
    return QIcon(pm)


def _line_icon(width=4, dashed=False, color=INK, size=18):
    """按当前线宽/线型画的横线图标（线宽、虚线按钮用）。"""
    pm = QPixmap(size * 2, size * 2)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    pen = QPen(QColor(color), max(1, int(width)))
    if dashed:
        pen.setStyle(Qt.DashLine)
    p.setPen(pen)
    p.drawLine(5, size, size * 2 - 5, size)
    p.end()
    return QIcon(pm)


class _Grip(QLabel):
    """工具条最左边的拖动柄（按住可把工具条挪走）。"""

    def __init__(self, bar):
        super().__init__("⋮⋮", bar)
        self.bar = bar
        self.setCursor(Qt.SizeAllCursor)
        self.setStyleSheet("color:#9aa4af; font-size:12px; padding:0 2px;")
        self._g0 = None
        self._p0 = None

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._g0 = e.globalPosition().toPoint()
            self._p0 = self.bar.pos()

    def mouseMoveEvent(self, e):
        if self._g0 is not None and self._p0 is not None:
            d = e.globalPosition().toPoint() - self._g0
            self.bar.move(self._p0 + d)

    def mouseReleaseEvent(self, e):
        self._g0 = None
        self._p0 = None


# ==================================================================
# 工具条（两行，PixPin 布局）
# ==================================================================
class _SnapBar(QWidget):
    save_clicked = Signal()
    copy_clicked = Signal()
    undo_clicked = Signal()
    redo_clicked = Signal()
    cancel_clicked = Signal()
    pin_clicked = Signal()
    clear_clicked = Signal()
    savefile_clicked = Signal()
    tool_clicked = Signal(str)
    ai_clicked = Signal(str)
    style_changed = Signal(str, object)

    def __init__(self):
        super().__init__(None)
        self.setObjectName("SnapBarRoot")
        # v2.11.5：整条面板要有醒目底色（用户：白条在浅色界面上几乎看不见）。
        # 浅绿高亮底 + 绿描边 + 投影 —— 深色/浅色画面上都能一眼找到工具条。
        self.setStyleSheet(
            "#SnapPanel{background:#e9f6ef; border:1px solid #a9d8c2;"
            " border-radius:11px;}"
            "QPushButton#SnapBtn{background:transparent; border:none;"
            " border-radius:6px;}"
            "QPushButton#SnapBtn:hover{background:#cfe9db;}"
            "QPushButton#SnapBtn:checked{background:#2eae6a; border-radius:6px;}"
            "QPushButton#SnapBtn:checked:hover{background:#258c56;}"
            "QPushButton#SnapSw{border:2px solid #ffffff; border-radius:11px;}"
            "QPushButton#SnapSw:checked{border:2px solid #1668dc;}")
        # 投影要画在 widget 之外 → 外层留一圈透明边距，面板用内部 QFrame 承载
        self._panel = QFrame(self)
        self._panel.setObjectName("SnapPanel")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(9, 8, 9, 12)      # 底部多留一点给投影
        outer.setSpacing(0)
        outer.addWidget(self._panel)
        eff = QGraphicsDropShadowEffect(self._panel)
        eff.setBlurRadius(18)
        eff.setOffset(0, 3)
        eff.setColor(QColor(22, 38, 30, 84))
        self._panel.setGraphicsEffect(eff)
        root = QVBoxLayout(self._panel)
        root.setContentsMargins(6, 4, 6, 4)
        root.setSpacing(2)

        # ---- 第一行：工具 ----
        row1 = QHBoxLayout()
        row1.setSpacing(1)
        row1.addWidget(_Grip(self))
        self._tool_btns = {}
        for t in TOOLS:
            b = self._btn(TOOL_LABELS[t], TOOL_ICONS[t], checkable=True)
            b.clicked.connect(lambda _c=False, k=t: self.tool_clicked.emit(k))
            self._tool_btns[t] = b
            row1.addWidget(b)
        row1.addWidget(self._sep())
        self.btn_undo = self._btn("撤销（Ctrl+Z）", "undo")
        self.btn_undo.clicked.connect(self.undo_clicked.emit)
        self.btn_redo = self._btn("重做（Ctrl+Y）", "restart_alt")
        self.btn_redo.clicked.connect(self.redo_clicked.emit)
        row1.addWidget(self.btn_undo)
        row1.addWidget(self.btn_redo)
        row1.addWidget(self._sep())
        self.btn_ai = self._btn("AI 识别：文字 / 翻译 / 表格 / 公式", "fact_check")
        self._ai_menu = QMenu(self.btn_ai)
        for kind, label in (("ocr", "识别文字"), ("translate", "翻译成中文"),
                            ("table", "识别成表格"), ("formula", "识别公式")):
            self._ai_menu.addAction(label, lambda k=kind: self.ai_clicked.emit(k))
        self.btn_ai.setMenu(self._ai_menu)
        row1.addWidget(self.btn_ai)
        row1.addWidget(self._sep())
        self.btn_pin = self._btn("贴图：钉在屏幕上（Ctrl+T）", "bookmarks")
        self.btn_pin.clicked.connect(self.pin_clicked.emit)
        self.btn_copy = self._btn("复制到剪贴板（Ctrl+C）", icon=_copy_icon())
        self.btn_copy.clicked.connect(self.copy_clicked.emit)
        self.btn_save = self._btn("保存进抓拍库（Ctrl+S）", "check")
        self.btn_save.clicked.connect(self.save_clicked.emit)
        self.btn_close = self._btn("取消（Esc）", "close")
        self.btn_close.clicked.connect(self.cancel_clicked.emit)
        row1.addWidget(self.btn_pin)
        row1.addWidget(self.btn_copy)
        row1.addWidget(self.btn_save)
        row1.addWidget(self.btn_close)
        self.btn_more = self._btn("更多", icon=_dots_icon())
        self._more_menu = QMenu(self.btn_more)
        self._more_menu.addAction("另存为图片…", self.savefile_clicked.emit)
        self._more_menu.addAction("清除所有标注", self.clear_clicked.emit)
        self.btn_more.setMenu(self._more_menu)
        row1.addWidget(self.btn_more)
        root.addLayout(row1)

        # ---- 第二行：样式 ----
        row2 = QHBoxLayout()
        row2.setSpacing(3)
        self.btn_fill = self._btn("填充图形（矩形 / 椭圆）", "format_color_fill",
                                  checkable=True)
        self.btn_fill.toggled.connect(
            lambda on: self.style_changed.emit("fill", bool(on)))
        row2.addWidget(self.btn_fill)
        self.btn_width = self._btn("线宽", icon=_line_icon(4))
        self._w_menu = QMenu(self.btn_width)
        for w in WIDTHS:
            self._w_menu.addAction("%d px" % w, lambda v=w: self._set_width(v))
        self.btn_width.setMenu(self._w_menu)
        row2.addWidget(self.btn_width)
        self.btn_dash = self._btn("虚线", icon=_line_icon(2, True), checkable=True)
        self.btn_dash.toggled.connect(
            lambda on: self.style_changed.emit("dash", bool(on)))
        row2.addWidget(self.btn_dash)
        row2.addWidget(self._sep())
        self._sw_btns = []
        self._sw_group = QButtonGroup(self)
        self._sw_group.setExclusive(True)
        for i, c in enumerate(PALETTE):
            b = QPushButton()
            b.setObjectName("SnapSw")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setFixedSize(22, 22)
            b.setToolTip(c)
            # 白/浅色色板必须有描边，否则在白面板上看不见
            edge = "#b9c0c8" if c.lower() in ("#ffffff", "#f1c40f") else c
            ring = "#0b3f86" if c.lower() == "#3498db" else "#1668dc"
            b.setStyleSheet(
                "QPushButton{background:%s; border:2px solid %s;"
                " border-radius:11px;}"
                "QPushButton:checked{border:2px solid %s;}" % (c, edge, ring))
            b.clicked.connect(lambda _c=False, col=c: self._pick_color(col))
            self._sw_group.addButton(b, i)
            self._sw_btns.append(b)
            row2.addWidget(b)
        self._sw_btns[0].setChecked(True)
        b_more = self._btn("自定义颜色…", text="+")
        b_more.clicked.connect(self._custom_color)
        row2.addWidget(b_more)
        row2.addStretch(1)
        self.lbl = QLabel("")
        self.lbl.setStyleSheet("color:#6b7280; font-size:11px; padding:0 4px;")
        row2.addWidget(self.lbl)
        root.addLayout(row2)
        self.adjustSize()

    # ---------------- 构造辅助 ----------------
    def _btn(self, tip, icon_name=None, icon=None, text="", checkable=False, size=18):
        b = QPushButton(text)
        b.setObjectName("SnapBtn")
        b.setToolTip(tip)
        b.setCursor(Qt.PointingHandCursor)
        b.setIconSize(QSize(size, size))
        if icon is not None:
            b.setIcon(icon)
        elif icon_name:
            b.setIcon(icons.icon(icon_name, INK, size))
        b.setFixedSize(QSize(42, 30) if text else QSize(30, 30))
        b.setCheckable(checkable)
        return b

    def _sep(self):
        lab = QLabel("│")
        lab.setStyleSheet("color:#dfe4ea; padding:0 2px;")
        return lab

    def _pick_color(self, col):
        self.style_changed.emit("color", col)

    def _custom_color(self):
        c = QColorDialog.getColor(QColor(self._cur_color()), self, "标注颜色")
        if c.isValid():
            self.style_changed.emit("color", c.name())

    def _cur_color(self):
        for b in self._sw_btns:
            if b.isChecked():
                return b.toolTip()
        return PALETTE[0]

    def _set_width(self, w):
        self.btn_width.setIcon(_line_icon(w))
        self.style_changed.emit("width", int(w))

    # ---------------- 状态同步 ----------------
    def set_info(self, text):
        self.lbl.setText(text)
        self.adjustSize()

    def set_tool(self, tool):
        for t, b in self._tool_btns.items():
            on = (t == tool)
            b.setChecked(on)
            b.setIcon(icons.icon(TOOL_ICONS[t], "#ffffff" if on else INK))

    def set_style(self, style):
        """外部改样式时同步按钮外观（不触发信号）。"""
        col = str(style.get("color") or PALETTE[0]).lower()
        for b in self._sw_btns:
            b.setChecked(b.toolTip().lower() == col)
        for w in (self.btn_fill, self.btn_dash):
            w.blockSignals(True)
            w.setChecked(bool(style.get("fill" if w is self.btn_fill else "dash")))
            w.blockSignals(False)
        self.btn_width.setIcon(_line_icon(int(style.get("width") or 4)))


# ==================================================================
# 贴图窗口：把截图钉在屏幕上
# ==================================================================
_PINS = []


class PinnedSnap(QWidget):
    """置顶贴图：拖动移动，滚轮缩放，双击 / Esc 关闭。"""

    def __init__(self, img, at=None):
        super().__init__(None)
        self.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint |
                            Qt.Tool)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self._img = img
        self._zoom = 1.0
        self._drag = None
        self.lbl = QLabel(self)
        self.lbl.setStyleSheet("border:2px solid %s; background:#fff;" % ACCENT)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.lbl)
        self._render()
        if at is not None:
            self.move(at)
        self.show()
        _PINS.append(self)

    def _render(self):
        pm = QPixmap.fromImage(_qimage(self._img))
        w = max(40, int(pm.width() * self._zoom))
        h = max(30, int(pm.height() * self._zoom))
        self.lbl.setPixmap(pixmap_util.scaled(
            pm, w, h, self.devicePixelRatioF(), exact=True))
        self.adjustSize()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag = (e.globalPosition().toPoint() - self.pos())
        elif e.button() == Qt.RightButton:
            m = QMenu(self)
            m.addAction("复制", self._copy)
            m.addAction("原始大小", lambda: self._set_zoom(1.0))
            m.addAction("关闭", self.close)
            m.exec(e.globalPosition().toPoint())

    def mouseMoveEvent(self, e):
        if self._drag is not None:
            self.move(e.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, e):
        self._drag = None

    def mouseDoubleClickEvent(self, e):
        self.close()

    def wheelEvent(self, e):
        step = 1.1 if e.angleDelta().y() > 0 else 1 / 1.1
        self._set_zoom(self._zoom * step)

    def _set_zoom(self, z):
        self._zoom = max(0.15, min(6.0, z))
        self._render()

    def showEvent(self, e):
        super().showEvent(e)
        _exclude_from_capture(self)     # 贴图也别进录屏画面

    def _copy(self):
        QApplication.clipboard().setImage(_qimage(self._img))

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(e)

    def closeEvent(self, e):
        try:
            _PINS.remove(self)
        except ValueError:
            pass
        super().closeEvent(e)


def _qimage(pil_img):
    rgba = pil_img.convert("RGBA")
    return QImage(rgba.tobytes(), rgba.width, rgba.height,
                  rgba.width * 4, QImage.Format_RGBA8888).copy()


# ==================================================================
# 覆盖层
# ==================================================================
class SnapOverlay(QWidget):
    """全屏截图覆盖层（一次一个实例，用完即关）。"""

    finished_ok = Signal(dict)          # 入库后的记录
    cancelled = Signal()
    ai_requested = Signal(str, str, str)   # (kind, snap_id, png 路径)

    def __init__(self):
        super().__init__(None)
        self.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint |
                            Qt.Tool)
        self.setCursor(Qt.CrossCursor)
        self.setMouseTracking(True)
        self._img = None                 # 冻结帧（PIL，物理像素）
        self._pm = None                  # 冻结帧 QPixmap
        self._mon = None                 # mss monitor dict（物理原点）
        self._mode = "rect"
        self._phase = "idle"             # idle / select / annot
        # 选框
        self._origin = None
        self._cur = None
        self._pts = []
        self._hover = None
        self._sel_img = None             # [x0,y0,x1,y1] 或套索 [[x,y],...]
        self._lasso_sel = False
        self._drag = None                # None / ("move",) / ("resize", name)
        self._drag_from = None
        self._mouse_pos = None           # 选框阶段的放大镜位置
        # 标注
        self._anns = []                  # image 坐标
        self._redo = []
        self._tool = ""
        self._draw_origin = None
        self._draw_cur = None
        self._pen_pts = []
        self._text_edit = None           # 文字标注的就地输入框（子控件）
        self._num_next = 1
        self._style = {"color": PALETTE[0], "width": 4, "dash": False,
                       "fill": False, "head": "open"}
        # 结果
        self._saved_id = ""
        self._copied = False

        self.bar = _SnapBar()
        self.bar.setParent(self)
        self.bar.hide()
        self.bar.save_clicked.connect(self._do_save)
        self.bar.copy_clicked.connect(self._do_copy)
        self.bar.undo_clicked.connect(self._undo)
        self.bar.redo_clicked.connect(self._redo_last)
        self.bar.tool_clicked.connect(self._set_tool)
        self.bar.ai_clicked.connect(self._do_ai)
        self.bar.pin_clicked.connect(self._do_pin)
        self.bar.clear_clicked.connect(self._clear_anns)
        self.bar.savefile_clicked.connect(self._save_as)
        self.bar.cancel_clicked.connect(self.close)
        self.bar.style_changed.connect(self._style_changed)
        self.bar.set_style(self._style)

        self.modebar = QWidget(self)
        self.modebar.setObjectName("SnapModeBar")
        # 与工具条同一套高亮底色：截图刚开始就能一眼看到模式条
        self.modebar.setStyleSheet(
            "#SnapModeBar{background:#e9f6ef; border:1px solid #a9d8c2;"
            " border-radius:8px;}"
            "QPushButton{background:transparent; border:none; border-radius:5px;"
            " padding:4px 10px; font-size:12px; color:#2b2f36;}"
            "QPushButton:hover{background:#cfe9db;}"
            "QPushButton:checked{background:#2eae6a; color:#ffffff;}"
            "QLabel{color:#5c6b63; font-size:11px;}")
        ml = QHBoxLayout(self.modebar)
        ml.setContentsMargins(8, 3, 10, 3)
        ml.setSpacing(2)
        self._mode_btns = {}
        for m in MODES:
            b = QPushButton(MODE_LABELS[m])
            b.setCursor(Qt.PointingHandCursor)
            b.setCheckable(True)
            b.clicked.connect(lambda _c=False, k=m: self.set_mode(k))
            self._mode_btns[m] = b
            ml.addWidget(b)
        hint = QLabel("　拖拽框选 · 双击全屏 · Esc 取消")
        ml.addWidget(hint)
        self.modebar.adjustSize()

    # ---------------- 启动 ----------------
    def start(self, mode: str = "rect", mon_index: int = None, grabber=None):
        """抓冻结帧并显示覆盖层。mon_index=None 走「截哪块屏」配置。

        grabber(mon) 可选：录制中由调用方传入「干净屏」抓取函数
        （BarMask.grab_clean——真隐藏工具条再抓，多屏/混 DPI 已对齐），
        抓不到或抛异常再回落 mss 直抓。
        """
        import mss
        from PIL import Image
        from ..core import capture
        try:
            with mss.mss() as sctx:
                idx = mon_index
                if idx is None:
                    idx = capture._configured_monitor()
                try:
                    from ..core import recorder as _rec
                    mon = _rec._pick_monitor(sctx.monitors, idx)
                except Exception:
                    mon = (sctx.monitors[1] if len(sctx.monitors) > 1
                           else sctx.monitors[0])
                img = None
                if grabber is not None:
                    try:
                        img = grabber(mon)
                    except Exception as exc:
                        print("[snap] grabber 抓帧失败，回落 mss:", exc)
                        img = None
                if img is None:
                    from ..core import screen_grab
                    img = screen_grab.grab_monitor(mon, sctx=sctx)
                self._img = img
                self._mon = dict(mon)
        except Exception:
            self._img = None
            self._mon = None
            return False

        self._pm = QPixmap.fromImage(_qimage(self._img))
        self._mode = mode if mode in MODES else "rect"
        self._phase = "select"
        self._origin = None
        self._cur = None
        self._pts = []
        self._hover = None
        self._sel_img = None
        self._anns = []
        self._redo = []
        self._text_edit = None
        self._tool = ""
        self._num_next = 1
        self._saved_id = ""
        self._copied = False
        self.bar.set_tool("")
        for m, b in self._mode_btns.items():
            b.setChecked(m == self._mode)

        scr = self._screen_for_mon()
        if scr is not None:
            self.setGeometry(scr.geometry())
        # ---- 冻结帧按物理像素 1:1 显示（清晰度关键）----
        # 冻结帧是 mss 抓的**物理像素**（如 1920×1080），窗口却是**逻辑像素**
        # （Windows 105% 缩放 → 1825 宽）。不声明 DPR 的话 drawPixmap 会把
        # 1920 缩到 1825 再被系统放大回 1920 —— 两次重采样，文字边缘发虚。
        # 给 pixmap 设上该屏的 devicePixelRatio，逻辑尺寸正好等于窗口尺寸，
        # 绘制时零缩放。
        try:
            dpr = float(scr.devicePixelRatio() or 1.0) if scr is not None else 1.0
        except Exception:
            dpr = 1.0
        if dpr > 0:
            self._pm.setDevicePixelRatio(dpr)
        self.showFullScreen()
        self.raise_()
        self.activateWindow()
        self._place_modebar()
        if self._mode == "full":
            QTimer.singleShot(120, self._confirm_full)
        return True

    def showEvent(self, e):
        super().showEvent(e)
        _exclude_from_capture(self)     # 录屏中弹截图：画面里不能露出覆盖层

    def _place_modebar(self):
        self.modebar.adjustSize()
        bw = self.modebar.width()
        self.modebar.move(max(8, (self.width() - bw) // 2), 16)

    def _screen_for_mon(self):
        try:
            scr = QApplication.screenAt(
                QPoint(self._mon["left"] + self._mon["width"] // 2,
                       self._mon["top"] + self._mon["height"] // 2))
            return scr or QApplication.primaryScreen()
        except Exception:
            return QApplication.primaryScreen()

    def set_mode(self, mode):
        if mode not in MODES:
            return
        self._mode = mode
        for m, b in self._mode_btns.items():
            b.setChecked(m == mode)
        if mode == "full" and self._phase == "select" and self.isVisible():
            QTimer.singleShot(80, self._confirm_full)
        self.update()

    # ---------------- 坐标转换 ----------------
    def _scale(self):
        """widget 逻辑像素 → 冻结帧物理像素 的比例。"""
        if self._img is None or self.width() < 2:
            return 1.0
        return self._img.width / float(self.width())

    def _to_img(self, p):
        s = self._scale()
        return QPointF(p.x() * s, p.y() * s)

    def _to_widget(self, p):
        s = self._scale()
        return QPointF(p[0] / s, p[1] / s)

    # ---------------- 选框 ----------------
    def _confirm_full(self):
        if self._phase != "select" or self._img is None:
            return
        self._sel_img = [0.0, 0.0, float(self._img.width),
                         float(self._img.height)]
        self._lasso_sel = False
        self._enter_annot()

    def _enter_annot(self):
        self._phase = "annot"
        self._mouse_pos = None
        self.modebar.hide()
        self.setCursor(Qt.ArrowCursor)
        self._place_bar()
        self.bar.show()
        self.bar.raise_()
        self._sync_info()
        self.update()

    def _sel_rect_w(self) -> QRect:
        """选区在 widget 坐标系里的矩形（异形取包围盒）。"""
        if self._lasso_sel:
            xs = [p[0] for p in self._sel_img]
            ys = [p[1] for p in self._sel_img]
            a = self._to_widget([min(xs), min(ys)])
            b = self._to_widget([max(xs), max(ys)])
        else:
            a = self._to_widget(self._sel_img[:2])
            b = self._to_widget(self._sel_img[2:])
        return QRect(int(min(a.x(), b.x())), int(min(a.y(), b.y())),
                     int(abs(b.x() - a.x())), int(abs(b.y() - a.y())))

    def _handle_pts(self) -> dict:
        r = self._sel_rect_w()
        cx, cy = r.center().x(), r.center().y()
        return {"nw": QPointF(r.left(), r.top()),
                "n": QPointF(cx, r.top()),
                "ne": QPointF(r.right(), r.top()),
                "e": QPointF(r.right(), cy),
                "se": QPointF(r.right(), r.bottom()),
                "s": QPointF(cx, r.bottom()),
                "sw": QPointF(r.left(), r.bottom()),
                "w": QPointF(r.left(), cy)}

    def _handle_at(self, pos):
        for name, p in self._handle_pts().items():
            if abs(pos.x() - p.x()) <= 7 and abs(pos.y() - p.y()) <= 7:
                return name
        return None

    def _place_bar(self):
        """工具条放选框正下方（贴底则放上方）。"""
        if self._sel_img is None:
            return
        r = self._sel_rect_w()
        self.bar.adjustSize()
        bw = self.bar.width()
        bh = self.bar.height()
        x = r.left() + (r.width() - bw) // 2
        x = max(6, min(self.width() - bw - 6, x))
        y = r.bottom() + 10
        if y + bh > self.height() - 6:
            y = r.top() - bh - 10
        y = max(6, y)
        self.bar.move(int(x), int(y))

    def _sel_size(self):
        if self._lasso_sel:
            xs = [p[0] for p in self._sel_img]
            ys = [p[1] for p in self._sel_img]
            return int(max(xs) - min(xs)), int(max(ys) - min(ys))
        return (int(abs(self._sel_img[2] - self._sel_img[0])),
                int(abs(self._sel_img[3] - self._sel_img[1])))

    def _sync_info(self):
        w, h = self._sel_size()
        self.bar.set_info("%d × %d · %d 个标注" % (w, h, len(self._anns)))

    # ---------------- 鼠标 ----------------
    def mousePressEvent(self, e):
        if self._phase == "select":
            if e.button() == Qt.RightButton:
                self.close()          # 选框阶段右键 = 取消（PixPin 同）
                return
            if e.button() != Qt.LeftButton:
                return
            p = e.position()
            if self._mode == "lasso":
                self._pts = [self._to_img(p)]
            else:
                self._origin = p
                self._cur = QRect(int(p.x()), int(p.y()), 1, 1)
            self.update()
            return

        if self._phase != "annot":
            return
        if e.button() == Qt.RightButton:
            self._context_menu(e.globalPosition().toPoint())
            return
        if e.button() != Qt.LeftButton:
            return
        pos = e.position()
        if self._tool:
            ip = self._to_img(pos)
            if self._tool == "num":
                self._anns.append({"type": "num", "at": [ip.x(), ip.y()],
                                   "n": self._num_next,
                                   "color": self._style["color"]})
                self._redo.clear()
                self._num_next += 1
                self._sync_info()
                self.update()
                return
            if self._tool == "text":
                self._open_text_editor(pos)
                return
            self._draw_origin = ip
            self._draw_cur = ip
            self._pen_pts = [ip] if self._tool in ("pen", "marker") else []
            return
        # 无工具：缩放 / 移动 / 重新框选
        name = self._handle_at(pos)
        if name:
            self._drag = ("resize", name)
            self._drag_from = QPointF(pos)
            return
        if self._sel_rect_w().contains(pos.toPoint()):
            self._drag = ("move",)
            self._drag_from = QPointF(pos)
            return
        # 点到选框外 → 重新框选（标注存 image 坐标，不会丢）
        self._phase = "select"
        self.bar.hide()
        self.modebar.show()
        self._place_modebar()
        self._origin = pos
        self._cur = QRect(int(pos.x()), int(pos.y()), 1, 1)
        self.update()

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self._phase == "select":
            self._mouse_pos = QPointF(pos)
            if self._mode == "window":
                ip = self._to_img(pos)
                r = window_rect_at(self._mon["left"] + ip.x(),
                                   self._mon["top"] + ip.y())
                if r:
                    a = self._to_widget([r[0] - self._mon["left"],
                                         r[1] - self._mon["top"]])
                    b = self._to_widget([r[2] - self._mon["left"],
                                         r[3] - self._mon["top"]])
                    self._hover = QRect(int(min(a.x(), b.x())),
                                        int(min(a.y(), b.y())),
                                        int(abs(b.x() - a.x())),
                                        int(abs(b.y() - a.y())))
                else:
                    self._hover = None
                self.update()
            elif self._origin is not None:
                self._cur = QRect(QPoint(int(self._origin.x()),
                                         int(self._origin.y())),
                                  QPoint(int(pos.x()), int(pos.y()))).normalized()
                self.update()
            elif self._pts:
                self._pts.append(self._to_img(pos))
                self.update()
            else:
                self.update()      # 只是移动鼠标：放大镜跟着走
            return

        if self._phase != "annot":
            return
        if not self._tool:
            name = self._handle_at(pos)
            cursors = {"nw": Qt.SizeFDiagCursor, "se": Qt.SizeFDiagCursor,
                       "ne": Qt.SizeBDiagCursor, "sw": Qt.SizeBDiagCursor,
                       "n": Qt.SizeVerCursor, "s": Qt.SizeVerCursor,
                       "e": Qt.SizeHorCursor, "w": Qt.SizeHorCursor}
            if name in cursors:
                self.setCursor(cursors[name])
            elif self._sel_rect_w().contains(pos.toPoint()):
                self.setCursor(Qt.SizeAllCursor)
            else:
                self.setCursor(Qt.ArrowCursor)
        else:
            self.setCursor(Qt.CrossCursor)

        if self._drag and self._drag[0] == "move":
            d = self._to_img(pos) - self._to_img(self._drag_from)
            self._drag_from = QPointF(pos)
            self._shift_sel(d.x(), d.y())
            self._place_bar()
            self.update()
            return
        if self._drag and self._drag[0] == "resize":
            d = self._to_img(pos) - self._to_img(self._drag_from)
            self._drag_from = QPointF(pos)
            self._resize_sel(self._drag[1], d.x(), d.y())
            self._place_bar()
            self.update()
            return
        if self._draw_origin is not None:
            self._draw_cur = self._to_img(pos)
            if self._tool in ("pen", "marker"):
                self._pen_pts.append(self._draw_cur)
            self.update()

    def mouseReleaseEvent(self, e):
        if self._phase == "select":
            if e.button() != Qt.LeftButton:
                return
            if self._mode == "lasso":
                if len(self._pts) >= 3:
                    self._sel_img = list(self._pts)
                    self._lasso_sel = True
                    self._enter_annot()
                else:
                    self._pts = []
                    self.update()
                return
            if self._mode == "window" and self._hover is not None:
                self._cur = QRect(self._hover)
            if self._cur is None or self._cur.width() < 4 or self._cur.height() < 4:
                self._cur = None
                self._origin = None
                self.update()
                return
            a = self._to_img(QPointF(self._cur.topLeft()))
            b = self._to_img(QPointF(self._cur.bottomRight()))
            x0, x1 = sorted((a.x(), b.x()))
            y0, y1 = sorted((a.y(), b.y()))
            self._sel_img = [x0, y0, x1, y1]
            self._lasso_sel = False
            self._enter_annot()
            return

        if self._phase != "annot":
            return
        if self._drag:
            self._drag = None
            self._sync_info()
            return
        if self._draw_origin is not None:
            self._finish_draw()

    def mouseDoubleClickEvent(self, e):
        if self._phase == "select":
            self._confirm_full()

    # ---------------- 选框编辑 ----------------
    def _shift_sel(self, dx, dy):
        if self._lasso_sel:
            xs = [p[0] for p in self._sel_img]
            ys = [p[1] for p in self._sel_img]
            dx = max(-min(xs), min(dx, self._img.width - max(xs)))
            dy = max(-min(ys), min(dy, self._img.height - max(ys)))
            self._sel_img = [[p[0] + dx, p[1] + dy] for p in self._sel_img]
            return
        x0, y0, x1, y1 = self._sel_img
        w, h = x1 - x0, y1 - y0
        nx = max(0.0, min(x0 + dx, self._img.width - w))
        ny = max(0.0, min(y0 + dy, self._img.height - h))
        self._sel_img = [nx, ny, nx + w, ny + h]

    def _resize_sel(self, name, dx, dy):
        if self._lasso_sel:
            return          # 异形选区不支持拉角（避免顶点混乱）
        x0, y0, x1, y1 = self._sel_img
        if "w" in name:
            x0 += dx
        if "e" in name:
            x1 += dx
        if "n" in name:
            y0 += dy
        if "s" in name:
            y1 += dy
        x0, x1 = sorted((max(0.0, min(x0, self._img.width)),
                         max(0.0, min(x1, self._img.width))))
        y0, y1 = sorted((max(0.0, min(y0, self._img.height)),
                         max(0.0, min(y1, self._img.height))))
        if x1 - x0 < 8 or y1 - y0 < 8:
            return
        self._sel_img = [x0, y0, x1, y1]

    # ---------------- 标注 ----------------
    def _style_changed(self, key, value):
        self._style[key] = value

    def _set_tool(self, tool):
        self._commit_text_editor(True)      # 切工具前先收掉文字输入
        self._tool = "" if self._tool == tool else tool
        self.bar.set_tool(self._tool)
        self.setCursor(Qt.CrossCursor if self._tool else Qt.ArrowCursor)

    # ---------------- 文字标注：就地输入框 ----------------
    def _open_text_editor(self, wpos):
        """在点击处开一个**就地输入框**（覆盖层的子控件）。

        以前用系统的模态输入对话框：覆盖层是 WindowStaysOnTopHint 的
        全屏窗口，对话框被压在它下面，用户只看到冻结画面、以为程序
        卡死（对话框其实在等输入）。子控件永远在覆盖层之上，也不阻塞
        事件循环，输入法 / 换行都正常。
        """
        self._commit_text_editor(True)      # 上一个没收的先收掉
        if self._text_edit is not None:
            return
        scale = self._scale()
        fs = max(12, int(round(22 / max(0.2, scale))))   # 与烘焙字号一致
        box = QTextEdit(self)
        box.setObjectName("SnapTextEdit")
        box.setStyleSheet(
            "#SnapTextEdit{background:rgba(255,255,255,0.97);"
            " border:2px solid %s; border-radius:6px; color:#1b1f26;"
            " padding:6px; font-size:%dpx;"
            " selection-background-color:#bcd7ff;}"
            % (ACCENT, fs))
        box.setPlaceholderText("输入文字…（Ctrl+Enter 确认 / Esc 取消）")
        w, h = 340, 104
        x = min(max(2, int(wpos.x())), max(2, self.width() - w - 2))
        y = min(max(2, int(wpos.y())), max(2, self.height() - h - 2))
        box.setGeometry(x, y, w, h)
        box.installEventFilter(self)
        box.show()
        box.raise_()
        box.setFocus(Qt.MouseFocusReason)
        self._text_edit = box
        self._sync_info()

    def eventFilter(self, obj, ev):
        """就地输入框的键处理：Esc 取消、Ctrl+Enter 确认、失焦即确认。"""
        if obj is self._text_edit:
            t = ev.type()
            if t == QEvent.KeyPress:
                key = ev.key()
                if key == Qt.Key_Escape:
                    self._commit_text_editor(False)
                    return True
                if key in (Qt.Key_Return, Qt.Key_Enter) and \
                        (ev.modifiers() & Qt.ControlModifier):
                    self._commit_text_editor(True)
                    return True
            elif t == QEvent.FocusOut:
                self._commit_text_editor(True)
        return super().eventFilter(obj, ev)

    def _commit_text_editor(self, commit=True):
        """收掉就地输入框；commit=True 且有内容时落成 text 标注。

        幂等：先把 self._text_edit 清空再处理，FocusOut 重入时直接返回。
        """
        box = self._text_edit
        if box is None:
            return
        self._text_edit = None
        try:
            txt = box.toPlainText().strip()
            g = box.geometry()
        except Exception:
            txt, g = "", QRect()
        try:
            box.hide()
            box.deleteLater()
        except Exception:
            pass
        if commit and txt:
            p0 = self._to_img(QPointF(g.x(), g.y()))
            p1 = self._to_img(QPointF(g.right(), g.bottom()))
            self._anns.append({
                "type": "text",
                "box": [p0.x(), p0.y(), p1.x(), p1.y()],
                "text": txt, "color": self._style["color"], "size": 22})
            self._redo.clear()
        self._sync_info()
        self.update()

    def _finish_draw(self):
        a, b = self._draw_origin, self._draw_cur
        tool = self._tool
        pen_pts = list(self._pen_pts)
        self._draw_origin = None
        self._draw_cur = None
        self._pen_pts = []
        if a is None or b is None:
            return
        col = self._style["color"]
        w = int(self._style["width"])
        dash = bool(self._style["dash"])
        if tool in ("pen", "marker"):
            if len(pen_pts) >= 2:
                self._anns.append({"type": tool,
                                   "pts": [[p.x(), p.y()] for p in pen_pts],
                                   "color": col, "width": w,
                                   "alpha": 90 if tool == "marker" else 255})
        else:
            box = [min(a.x(), b.x()), min(a.y(), b.y()),
                   max(a.x(), b.x()), max(a.y(), b.y())]
            if tool in ("line", "arrow"):
                # 直线/箭头按长度判：斜着拖时包围盒宽高都可能很小
                if math.hypot(b.x() - a.x(), b.y() - a.y()) < 6:
                    return
            elif box[2] - box[0] < 3 and box[3] - box[1] < 3:
                return
            if tool in ("rect", "ellipse", "mosaic"):
                ann = {"type": tool, "box": box, "color": col, "width": w,
                       "dash": dash}
                if tool == "mosaic":
                    ann["block"] = 12
                elif self._style.get("fill"):
                    ann["fill"] = True
                self._anns.append(ann)
            elif tool == "line":
                self._anns.append({"type": "line", "a": [a.x(), a.y()],
                                   "b": [b.x(), b.y()], "color": col,
                                   "width": w, "dash": dash})
            elif tool == "arrow":
                self._anns.append({"type": "arrow", "a": [a.x(), a.y()],
                                   "b": [b.x(), b.y()], "color": col,
                                   "width": w, "head": "open"})
        self._redo.clear()
        self._sync_info()
        self.update()

    def _undo(self):
        self._commit_text_editor(True)      # 正在输入的文字先落地，再撤销别的
        if self._anns:
            self._redo.append(self._anns.pop())
            self._renumber()
            self._sync_info()
            self.update()

    def _redo_last(self):
        if self._redo:
            self._anns.append(self._redo.pop())
            self._renumber()
            self._sync_info()
            self.update()

    def _renumber(self):
        """撤销/重做后序号重新从 1 排（避免出现 1、3 这种跳号）。"""
        n = 1
        for a in self._anns:
            if a.get("type") == "num":
                a["n"] = n
                n += 1
        self._num_next = n

    def _clear_anns(self):
        self._commit_text_editor(False)     # 输入框里的东西也别留
        if self._anns:
            self._redo = []
            self._anns = []
            self._num_next = 1
            self._sync_info()
            self.update()

    # ---------------- 保存 / 复制 / AI / 贴图 ----------------
    def _sel_offset(self):
        if self._lasso_sel:
            xs = [p[0] for p in self._sel_img]
            ys = [p[1] for p in self._sel_img]
            return [min(xs), min(ys)]
        return [min(self._sel_img[0], self._sel_img[2]),
                min(self._sel_img[1], self._sel_img[3])]

    def _bake(self):
        """按当前选区裁切并烘焙标注，返回 PIL 成品图（失败 None）。"""
        self._commit_text_editor(True)      # 正打着字就点保存：先落地
        if self._img is None or self._sel_img is None:
            return None
        if self._lasso_sel:
            out = snaplib.crop_lasso(self._img, self._sel_img)
        else:
            out = snaplib.crop_region(self._img, self._sel_img)
        if out is None:
            return None
        off = self._sel_offset()
        local = snaplib.shift_anns(self._anns, -off[0], -off[1])
        return snaplib.apply_annotations(out, local,
                                         color=self._style["color"],
                                         width=int(self._style["width"]))

    def _local_anns(self):
        off = self._sel_offset()
        return snaplib.shift_anns(self._anns, -off[0], -off[1])

    def _persist(self, img) -> dict:
        if self._saved_id:
            return snaplib.get(self._saved_id) or {}
        rec = snaplib.add_image(img, source=self._mode, anns=self._local_anns())
        self._saved_id = rec.get("id", "")
        return rec

    def _do_save(self):
        img = self._bake()
        if img is None:
            # 选区无效时不要悄悄关掉，否则用户以为已经保存
            self.bar.set_info("没有可保存的选区，请重新框选")
            return
        rec = self._persist(img)
        if not rec or not rec.get("id"):
            self.bar.set_info("保存失败：截图没有写入抓拍库")
            return
        self.finished_ok.emit(rec)
        self.close()

    def _save_as(self):
        img = self._bake()
        if img is None:
            return
        dlg = QFileDialog(self, "另存为图片")
        dlg.setAcceptMode(QFileDialog.AcceptSave)
        dlg.setNameFilters(["PNG 图片 (*.png)", "JPEG 图片 (*.jpg)"])
        dlg.selectFile(time.strftime("截图_%Y%m%d_%H%M%S"))
        dlg.setDefaultSuffix("png")

        def _suffix_for_filter(filt):
            dlg.setDefaultSuffix("jpg" if "JPEG" in (filt or "") else "png")

        dlg.filterSelected.connect(_suffix_for_filter)
        if dlg.exec() != QFileDialog.Accepted:
            return
        files = dlg.selectedFiles()
        path = files[0] if files else ""
        selected = dlg.selectedNameFilter()
        if not path:
            return
        # 默认文件名不带后缀，后缀跟当前筛选走：选了 JPEG 就存 .jpg，
        # 避免对话框仍沿用 .png 却按扩展名写成 PNG。
        ext = os.path.splitext(path)[1].lower()
        if ext not in (".png", ".jpg", ".jpeg"):
            path += ".jpg" if "JPEG" in (selected or "") else ".png"
        try:
            if path.lower().endswith((".jpg", ".jpeg")):
                # v2.12：4:4:4 不做色度二次采样，红色细线/小字不会拖出彩边；
                # optimize 只改熵编码，不损失画质，体积还略小。
                img.convert("RGB").save(path, "JPEG", quality=92,
                                        subsampling=0, optimize=True)
            else:
                img.save(path, "PNG")
            self.bar.set_info("已保存到 %s" % os.path.basename(path))
        except Exception as exc:
            self.bar.set_info("保存失败：%s" % exc)

    def _do_copy(self):
        img = self._bake()
        if img is None:
            return
        im = _qimage(img)
        if not im.isNull():
            QApplication.clipboard().setImage(im)
            self._copied = True
            self.bar.set_info("已复制到剪贴板 · %d × %d"
                              % (img.width, img.height))

    def _do_pin(self):
        img = self._bake()
        if img is None:
            return
        at = self.mapToGlobal(self._sel_rect_w().topLeft()) + QPoint(24, 24)
        PinnedSnap(img, at=at)
        self.close()

    def _do_ai(self, kind):
        img = self._bake()
        if img is None:
            return
        rec = self._persist(img)     # AI 结果要跟抓拍一起入库：先落库
        tmp = os.path.join(tempfile.gettempdir(),
                           "stepguide_snap_ai_%d.png" % int(time.time() * 1000))
        try:
            img.save(tmp, "PNG")
        except Exception:
            return
        self.bar.set_info("AI 识别中：%s…"
                          % {"ocr": "文字", "translate": "翻译", "table": "表格",
                             "formula": "公式"}.get(kind, kind))
        self.ai_requested.emit(kind, rec.get("id", ""), tmp)

    def ai_done(self, kind: str, sid: str, text: str):
        """主窗口拿到 AI 结果后回调（结果入库 + 工具条提示）。"""
        if sid:
            snaplib.set_ai(sid, kind, text)
        self.bar.set_info("AI %s 完成，结果已入抓拍库"
                          % {"ocr": "识文字", "translate": "翻译",
                             "table": "表格", "formula": "公式"}.get(kind, kind))

    def _context_menu(self, gpos):
        m = QMenu(self)
        m.addAction("复制　Ctrl+C", self._do_copy)
        m.addAction("保存进抓拍库　Ctrl+S", self._do_save)
        m.addSeparator()
        m.addAction("撤销　Ctrl+Z", self._undo)
        m.addAction("重做　Ctrl+Y", self._redo_last)
        m.addAction("清除所有标注", self._clear_anns)
        m.addSeparator()
        m.addAction("AI 识文字", lambda: self._do_ai("ocr"))
        m.addAction("AI 翻译成中文", lambda: self._do_ai("translate"))
        m.addAction("AI 识别成表格", lambda: self._do_ai("table"))
        m.addAction("AI 识别公式", lambda: self._do_ai("formula"))
        m.addSeparator()
        m.addAction("贴图（钉在屏幕上）　Ctrl+T", self._do_pin)
        m.addAction("另存为图片…", self._save_as)
        m.addSeparator()
        m.addAction("取消　Esc", self.close)
        m.exec(gpos)

    # ---------------- 绘制 ----------------
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        if self._pm is not None:
            # DPR 已按屏设好：逻辑尺寸与窗口一致时直接 1:1 贴（零重采样，锐利）；
            # 只有跨屏/缩放变化导致对不齐时才退回整窗拉伸兜底。
            try:
                pm_w = self._pm.width() / max(0.01, self._pm.devicePixelRatio())
            except Exception:
                pm_w = 0
            if abs(pm_w - self.width()) <= 2:
                p.drawPixmap(QPointF(0, 0), self._pm)
            else:
                p.drawPixmap(self.rect(), self._pm)
        else:
            p.fillRect(self.rect(), QColor(20, 22, 26))

        if self._phase == "select":
            p.fillRect(self.rect(), QColor(0, 0, 0, 96))
            if self._mode == "window" and self._hover is not None:
                self._stroke(p, QRectF(self._hover))
                self._size_chip(p, self._hover)
            elif self._cur is not None:
                r = self._cur.normalized()
                self._stroke(p, QRectF(r))
                self._size_chip(p, r)
            elif self._pts:
                poly = QPolygonF([self._to_widget(pt) for pt in self._pts])
                p.setPen(QPen(QColor(ACCENT), 2))
                p.setBrush(Qt.NoBrush)
                p.drawPolyline(poly)
            if self._mouse_pos is not None:
                self._paint_guides(p, self._mouse_pos)
                self._paint_loupe(p, self._mouse_pos)
        elif self._phase == "annot":
            self._dim_outside(p)
            self._paint_anns(p)
            r = self._sel_rect_w()
            self._stroke(p, QRectF(r))
            self._paint_handles(p)
            self._size_chip(p, r, inside=True)
        p.end()

    @staticmethod
    def _stroke(p, rect):
        p.setPen(QPen(QColor(ACCENT), 1.6))
        p.setBrush(Qt.NoBrush)
        p.drawRect(rect)

    def _paint_guides(self, p, pos):
        """十字辅助线（虚到边上，方便对准控件边缘）。"""
        pen = QPen(QColor(22, 104, 220, 150), 1, Qt.DashLine)
        p.setPen(pen)
        p.drawLine(QPointF(0, pos.y()), QPointF(self.width(), pos.y()))
        p.drawLine(QPointF(pos.x(), 0), QPointF(pos.x(), self.height()))

    def _paint_loupe(self, p, pos):
        """放大镜：光标右下方一个圆形取景器（4 倍），带坐标读数。

        取的是**冻结帧原图**（物理像素）的一小块，用 LANCZOS 放大——
        比 QPainter 直接拉伸锐利，也不受 pixmap 的 DPR 影响。
        """
        if self._img is None:
            return
        from PIL import Image as _PILImage
        R = 56
        scale = self._scale()
        src_r = R / 4.0 / max(0.05, scale)     # 4 倍放大
        sx = pos.x() * scale - src_r
        sy = pos.y() * scale - src_r
        box = (int(round(sx)), int(round(sy)),
               int(round(sx + src_r * 2)), int(round(sy + src_r * 2)))
        cx = pos.x() + R + 26
        cy = pos.y() + R + 26
        if cx + R > self.width() - 6:
            cx = pos.x() - R - 26
        if cy + R > self.height() - 6:
            cy = pos.y() - R - 26
        cx = max(R + 6, min(self.width() - R - 6, cx))
        cy = max(R + 6, min(self.height() - R - 6, cy))
        center = QPointF(cx, cy)

        # 越界收敛：裁小于取景框时按比例贴，四周补黑
        bx0, by0 = max(0, box[0]), max(0, box[1])
        bx1, by1 = min(self._img.width, box[2]), min(self._img.height, box[3])
        tile_pm = None
        tile_rect = QRectF(cx - R, cy - R, R * 2, R * 2)
        if bx1 - bx0 >= 2 and by1 - by0 >= 2:
            bw = max(1, box[2] - box[0])
            k = (R * 2) / float(bw)
            tw = max(1, int(round((bx1 - bx0) * k)))
            th = max(1, int(round((by1 - by0) * k)))
            try:
                tile = self._img.crop((bx0, by0, bx1, by1)).resize(
                    (tw, th), _PILImage.LANCZOS)
                tile_pm = QPixmap.fromImage(_qimage(tile))
                tile_rect = QRectF(cx - R + (bx0 - box[0]) * k,
                                   cy - R + (by0 - box[1]) * k, tw, th)
            except Exception:
                tile_pm = None

        p.save()
        path = QPainterPath()
        path.addEllipse(center, R, R)
        p.setClipPath(path)
        p.fillRect(QRectF(cx - R, cy - R, R * 2, R * 2), QColor("#000000"))
        if tile_pm is not None:
            p.drawPixmap(tile_rect, tile_pm, QRectF(0, 0, tile_pm.width(),
                                                    tile_pm.height()))
        # 取景器中央十字
        p.setPen(QPen(QColor(255, 255, 255, 220), 1))
        p.drawLine(QPointF(cx - R, cy), QPointF(cx + R, cy))
        p.drawLine(QPointF(cx, cy - R), QPointF(cx, cy + R))
        p.restore()
        p.setPen(QPen(QColor(ACCENT), 2))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(center, R, R)

        ip = self._to_img(pos)
        txt = "%d, %d" % (int(ip.x()), int(ip.y()))
        f = QFont()
        f.setPixelSize(11)
        p.setFont(f)
        tw = p.fontMetrics().horizontalAdvance(txt) + 14
        chip = QRectF(cx - tw / 2, cy + R - 12, tw, 18)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(22, 104, 220, 235))
        p.drawRoundedRect(chip, 4, 4)
        p.setPen(QPen(QColor("#ffffff")))
        p.drawText(chip, Qt.AlignCenter, txt)

    def _size_chip(self, p, rect, inside=False):
        txt = "%d × %d" % (rect.width(), rect.height())
        f = QFont()
        f.setPixelSize(11)
        p.setFont(f)
        tw = p.fontMetrics().horizontalAdvance(txt) + 12
        y = rect.top() + 4 if inside or rect.top() < 26 else rect.top() - 22
        x = rect.left() + (4 if inside else 0)
        chip = QRectF(x, y, tw, 18)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(22, 104, 220, 230))
        p.drawRoundedRect(chip, 4, 4)
        p.setPen(QPen(QColor("#ffffff")))
        p.drawText(chip, Qt.AlignCenter, txt)

    def _paint_handles(self, p):
        """8 个白色小方块（蓝边），PixPin 同款缩放控制点。"""
        for pt in self._handle_pts().values():
            box = QRectF(pt.x() - 4, pt.y() - 4, 8, 8)
            p.setPen(QPen(QColor(ACCENT), 1.4))
            p.setBrush(QColor("#ffffff"))
            p.drawRect(box)

    def _dim_outside(self, p):
        if self._sel_img is None:
            return
        from PySide6.QtGui import QRegion
        if self._lasso_sel:
            poly = QPolygonF([self._to_widget(pt) for pt in self._sel_img])
            region = QRegion(poly.toPolygon())
        else:
            region = QRegion(self._sel_rect_w())
        p.save()
        p.setClipRegion(QRegion(self.rect()).subtracted(region))
        p.fillRect(self.rect(), QColor(0, 0, 0, 96))
        p.restore()

    def _paint_anns(self, p):
        for a in self._anns:
            self._paint_one(p, a)
        if self._draw_origin is not None and self._draw_cur is not None:
            self._paint_live(p)

    def _ann_pen(self, a):
        col = QColor(a.get("color") or PALETTE[0])
        col.setAlpha(int(a.get("alpha") or 255))
        w = max(1, int(a.get("width") or 4))
        if a.get("type") == "marker":
            w = max(2, int(w * 3.5))
        pen = QPen(col, w)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        if a.get("dash"):
            pen.setStyle(Qt.DashLine)
        return pen

    def _paint_one(self, p, a):
        t = a.get("type")
        p.setBrush(Qt.NoBrush)
        if t in ("rect", "ellipse"):
            p.setPen(self._ann_pen(a))
            box = a.get("box") or [0, 0, 0, 0]
            r = QRectF(self._to_widget(box[:2]),
                       self._to_widget(box[2:])).normalized()
            if a.get("fill"):
                c = QColor(a.get("color") or PALETTE[0])
                c.setAlpha(46)
                p.setBrush(c)
            if t == "rect":
                p.drawRect(r)
            else:
                p.drawEllipse(r)
        elif t == "mosaic":
            self._paint_mosaic(p, snaplib._norm_box(a.get("box")))
        elif t in ("line", "arrow"):
            pen = self._ann_pen(a)
            p.setPen(pen)
            aw = self._to_widget(a.get("a") or [0, 0])
            bw = self._to_widget(a.get("b") or [0, 0])
            p.drawLine(aw, bw)
            if t == "arrow":
                self._arrow_head(p, aw, bw, pen.color(),
                                 max(2, int(a.get("width") or 4)),
                                 a.get("head") or "open")
        elif t in ("pen", "marker"):
            pts = [self._to_widget(q) for q in (a.get("pts") or [])]
            if len(pts) >= 2:
                p.setPen(self._ann_pen(a))
                for i in range(1, len(pts)):
                    p.drawLine(pts[i - 1], pts[i])
        elif t == "text":
            w0 = self._to_widget(a["box"][:2])
            w1 = self._to_widget(a["box"][2:])
            f = QFont()
            f.setPixelSize(max(10, int(22 / self._scale())))
            p.setFont(f)
            p.setPen(QPen(QColor(a.get("color") or PALETTE[0])))
            p.drawText(QRectF(w0, QPointF(w1.x(), w1.y() + 600)).toRect(),
                       Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap,
                       str(a.get("text") or ""))
        elif t == "num":
            self._paint_badge(p, a)

    def _paint_badge(self, p, a):
        w0 = self._to_widget(a.get("at") or [0, 0])
        p.setPen(QPen(QColor("#ffffff"), 1))
        p.setBrush(QColor(a.get("color") or PALETTE[0]))
        p.drawEllipse(w0, 11, 11)
        f = QFont()
        f.setPixelSize(12)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QPen(QColor("#ffffff")))
        p.drawText(QRectF(w0.x() - 11, w0.y() - 11, 22, 22), Qt.AlignCenter,
                   str(a.get("n") or 1))

    def _paint_mosaic(self, p, box):
        """马赛克预览：把冻结帧按块采样成色块。"""
        if self._pm is None:
            return
        r = QRectF(self._to_widget(box[:2]),
                   self._to_widget(box[2:])).normalized().toRect()
        r = r.intersected(self.rect())
        if r.width() < 2 or r.height() < 2:
            return
        img = self._pm.toImage()
        step = min(24, max(6, int(12 / max(0.2, self._scale()))))
        scale = self._scale()
        for y in range(r.top(), r.bottom(), step):
            for x in range(r.left(), r.right(), step):
                c = img.pixelColor(min(img.width() - 1, int(x * scale)),
                                   min(img.height() - 1, int(y * scale)))
                p.fillRect(QRect(x, y, step, step), c)

    def _paint_live(self, p):
        a, b = self._draw_origin, self._draw_cur
        if a is None or b is None:
            return
        tool = self._tool
        col = QColor(self._style["color"])
        w = max(1, int(self._style["width"]))
        if tool == "marker":
            col.setAlpha(90)
            w = max(2, int(w * 3.5))
        pen = QPen(col, w)
        pen.setCapStyle(Qt.RoundCap)
        if self._style.get("dash") and tool in ("rect", "line"):
            pen.setStyle(Qt.DashLine)
        if tool == "mosaic":
            box = [min(a.x(), b.x()), min(a.y(), b.y()),
                   max(a.x(), b.x()), max(a.y(), b.y())]
            self._paint_mosaic(p, box)
            p.setPen(QPen(QColor(ACCENT), 1, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawRect(QRectF(self._to_widget(box[:2]),
                              self._to_widget(box[2:])).normalized())
            return
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        aw = self._to_widget([a.x(), a.y()])
        bw = self._to_widget([b.x(), b.y()])
        if tool in ("pen", "marker"):
            pts = [self._to_widget([q.x(), q.y()]) for q in self._pen_pts]
            for i in range(1, len(pts)):
                p.drawLine(pts[i - 1], pts[i])
        elif tool in ("rect", "ellipse"):
            r = QRectF(aw, bw).normalized()
            if self._style.get("fill"):
                c = QColor(self._style["color"])
                c.setAlpha(46)
                p.setBrush(c)
            if tool == "rect":
                p.drawRect(r)
            else:
                p.drawEllipse(r)
        elif tool == "line":
            p.drawLine(aw, bw)
        elif tool == "arrow":
            p.drawLine(aw, bw)
            self._arrow_head(p, aw, bw, pen.color(),
                             max(2, int(self._style["width"])), "open")

    @staticmethod
    def _arrow_head(p, a, b, col, w, style="open"):
        ang = math.atan2(b.y() - a.y(), b.x() - a.x())
        L = max(10, w * 4)
        p1 = QPointF(b.x() + L * math.cos(ang + math.radians(152)),
                     b.y() + L * math.sin(ang + math.radians(152)))
        p2 = QPointF(b.x() + L * math.cos(ang - math.radians(152)),
                     b.y() + L * math.sin(ang - math.radians(152)))
        if style == "solid":
            p.setBrush(col)
            p.drawPolygon(QPolygonF([b, p1, p2]))
            p.setBrush(Qt.NoBrush)
        else:
            p.drawLine(b, p1)
            p.drawLine(b, p2)

    # ---------------- 键盘 ----------------
    def keyPressEvent(self, e):
        mod = e.modifiers()
        key = e.key()
        if key == Qt.Key_Escape:
            self.close()
        elif key in (Qt.Key_Return, Qt.Key_Enter):
            if self._phase == "select":
                self._confirm_full()
            else:
                self._do_save()
        elif mod & Qt.ControlModifier and key == Qt.Key_C:
            self._do_copy()
        elif mod & Qt.ControlModifier and key == Qt.Key_S:
            self._do_save()
        elif mod & Qt.ControlModifier and key == Qt.Key_T:
            self._do_pin()
        elif mod & Qt.ControlModifier and mod & Qt.ShiftModifier and key == Qt.Key_Z:
            self._redo_last()
        elif mod & Qt.ControlModifier and key == Qt.Key_Z:
            self._undo()
        elif mod & Qt.ControlModifier and key == Qt.Key_Y:
            self._redo_last()
        else:
            super().keyPressEvent(e)

    def closeEvent(self, e):
        self._commit_text_editor(False)     # 关掉覆盖层：输入框一并丢弃
        self._phase = "idle"
        self.cancelled.emit()
        super().closeEvent(e)
