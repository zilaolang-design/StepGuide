# -*- coding: utf-8 -*-
"""截图裁切对话框：拖框选区域，四角/四边可调，确认后只保留框内内容。

用法：
    rect = CropDialog.get_rect(pil_image, current_crop, parent)
    # rect -> [x, y, w, h]（原图像素坐标）；None = 用户取消

坐标约定：内部一律用「原图像素」，显示时再按缩放映射到控件坐标，
所以无论窗口多大、图多小，返回的值都能直接写进 guide.json。
"""
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from . import pixmap_util

ACCENT = "#2eae6a"
MIN_SIDE = 24.0          # 最小裁切边长（原图像素）
HANDLE = 9               # 控制点视觉大小（屏幕像素）
CORNER_HIT = 12          # 控制点命中半径（屏幕像素）


class CropView(QWidget):
    """显示整图 + 可拖动的裁切框。"""

    rect_changed = Signal()

    def __init__(self, image: QImage, rect=None, parent=None):
        super().__init__(parent)
        self.img = image
        self.iw = max(1, image.width())
        self.ih = max(1, image.height())
        r = list(rect or [])
        if len(r) == 4 and r[2] > 0 and r[3] > 0:
            self.sel = QRectF(float(r[0]), float(r[1]), float(r[2]), float(r[3]))
        else:
            self.sel = QRectF(0, 0, self.iw, self.ih)
        self._mode = None        # new / move / tl|t|tr|r|br|b|bl|l
        self._start = None       # 按下时的图像坐标
        self._orig = None        # 按下时的选框
        self.setMinimumSize(640, 380)
        self.setMouseTracking(True)
        self.setCursor(Qt.CrossCursor)

    # ---------------- 坐标映射 ----------------
    def _scale(self):
        s = min(self.width() / float(self.iw), self.height() / float(self.ih))
        ox = (self.width() - self.iw * s) / 2.0
        oy = (self.height() - self.ih * s) / 2.0
        return s, ox, oy

    def _v2i(self, p: QPointF):
        s, ox, oy = self._scale()
        return QPointF((p.x() - ox) / s, (p.y() - oy) / s)

    def _i2v(self, r: QRectF):
        s, ox, oy = self._scale()
        return QRectF(ox + r.x() * s, oy + r.y() * s, r.width() * s, r.height() * s)

    # ---------------- 选框约束 ----------------
    def _set_xyxy(self, x0, y0, x1, y1):
        x0, x1 = sorted((x0, x1))
        y0, y1 = sorted((y0, y1))
        x0 = max(0.0, min(x0, self.iw))
        x1 = max(0.0, min(x1, self.iw))
        y0 = max(0.0, min(y0, self.ih))
        y1 = max(0.0, min(y1, self.ih))
        if x1 - x0 < MIN_SIDE:
            x1 = min(self.iw, x0 + MIN_SIDE)
            x0 = max(0.0, x1 - MIN_SIDE)
        if y1 - y0 < MIN_SIDE:
            y1 = min(self.ih, y0 + MIN_SIDE)
            y0 = max(0.0, y1 - MIN_SIDE)
        self.sel = QRectF(x0, y0, x1 - x0, y1 - y0)
        self.update()
        self.rect_changed.emit()

    def set_full(self):
        self._set_xyxy(0, 0, self.iw, self.ih)

    def set_ratio_16_9(self):
        """居中取最大的 16:9 区域（配合 16:9 画布用）。"""
        r = 16 / 9.0
        w, h = self.iw, self.iw / r
        if h > self.ih:
            h, w = self.ih, self.ih * r
        x = (self.iw - w) / 2.0
        y = (self.ih - h) / 2.0
        self._set_xyxy(x, y, x + w, y + h)

    def result_rect(self):
        """返回 [x,y,w,h] 整数；整图时返回 []（表示不裁）。"""
        x = int(round(self.sel.x()))
        y = int(round(self.sel.y()))
        w = int(round(self.sel.width()))
        h = int(round(self.sel.height()))
        if w >= self.iw and h >= self.ih and x <= 0 and y <= 0:
            return []
        return [x, y, max(1, min(w, self.iw - x)), max(1, min(h, self.ih - y))]

    # ---------------- 命中 ----------------
    def _handle_at(self, vp: QPointF):
        vr = self._i2v(self.sel)
        pts = {
            "tl": vr.topLeft(), "t": QPointF(vr.center().x(), vr.top()),
            "tr": vr.topRight(), "r": QPointF(vr.right(), vr.center().y()),
            "br": vr.bottomRight(), "b": QPointF(vr.center().x(), vr.bottom()),
            "bl": vr.bottomLeft(), "l": QPointF(vr.left(), vr.center().y()),
        }
        for name, p in pts.items():
            if abs(vp.x() - p.x()) <= CORNER_HIT and abs(vp.y() - p.y()) <= CORNER_HIT:
                return name
        if vr.contains(vp):
            return "move"
        return None

    # ---------------- 绘制 ----------------
    def _display_image(self, w, h):
        """v2.12：LANCZOS 预缩放到物理像素，paintEvent 1:1 贴，避免 Qt 双线性糊图。"""
        dpr = float(self.devicePixelRatioF() or 1.0)
        key = (int(w), int(h), dpr,
               getattr(self.img, "cacheKey", lambda: 0)())
        if getattr(self, "_disp_key", None) == key \
                and getattr(self, "_disp_img", None) is not None:
            return self._disp_img
        self._disp_img = pixmap_util.scaled_qimage(self.img, w, h, dpr)
        self._disp_key = key
        return self._disp_img

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform, False)
        p.fillRect(self.rect(), QColor("#20242a"))

        s, ox, oy = self._scale()
        target = QRectF(ox, oy, self.iw * s, self.ih * s)
        p.drawImage(target, self._display_image(
            max(1, int(round(self.iw * s))),
            max(1, int(round(self.ih * s)))))

        sel_v = self._i2v(self.sel)
        # 框外压暗
        dim = QColor(18, 20, 24, 150)
        p.fillRect(QRectF(target.left(), target.top(),
                          target.width(), sel_v.top() - target.top()), dim)
        p.fillRect(QRectF(target.left(), sel_v.bottom(),
                          target.width(), target.bottom() - sel_v.bottom()), dim)
        p.fillRect(QRectF(target.left(), sel_v.top(),
                          sel_v.left() - target.left(), sel_v.height()), dim)
        p.fillRect(QRectF(sel_v.right(), sel_v.top(),
                          target.right() - sel_v.right(), sel_v.height()), dim)

        # 白框 + 绿色细框
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 240), 2))
        p.drawRect(sel_v)
        p.setPen(QPen(QColor(ACCENT), 1))
        p.drawRect(sel_v.adjusted(1, 1, -1, -1))

        # 三分线
        p.setPen(QPen(QColor(255, 255, 255, 90), 1, Qt.DashLine))
        for i in (1, 2):
            x = sel_v.left() + sel_v.width() * i / 3.0
            y = sel_v.top() + sel_v.height() * i / 3.0
            p.drawLine(QPointF(x, sel_v.top()), QPointF(x, sel_v.bottom()))
            p.drawLine(QPointF(sel_v.left(), y), QPointF(sel_v.right(), y))

        # 控制点
        p.setBrush(QColor("#ffffff"))
        p.setPen(QPen(QColor(ACCENT), 1.5))
        half = HANDLE / 2.0
        for pt in (sel_v.topLeft(), QPointF(sel_v.center().x(), sel_v.top()),
                   sel_v.topRight(), QPointF(sel_v.right(), sel_v.center().y()),
                   sel_v.bottomRight(), QPointF(sel_v.center().x(), sel_v.bottom()),
                   sel_v.bottomLeft(), QPointF(sel_v.left(), sel_v.center().y())):
            p.drawRect(QRectF(pt.x() - half, pt.y() - half, HANDLE, HANDLE))

        # 角上提示尺寸
        txt = "%d × %d" % (int(round(self.sel.width())), int(round(self.sel.height())))
        f = QFont("Microsoft YaHei UI")
        f.setPixelSize(12)
        f.setBold(True)
        p.setFont(f)
        tx = sel_v.left() + 8
        ty = max(18, sel_v.top() - 8)
        p.setBrush(QColor(20, 24, 22, 190))
        p.setPen(Qt.NoPen)
        w = p.fontMetrics().horizontalAdvance(txt) + 14
        p.drawRoundedRect(QRectF(tx, ty - 15, w, 20), 5, 5)
        p.setPen(QColor(255, 255, 255))
        p.drawText(QRectF(tx + 7, ty - 15, w, 20), Qt.AlignVCenter | Qt.AlignLeft, txt)
        p.end()

    # ---------------- 交互 ----------------
    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        vp = e.position()
        ip = self._v2i(vp)
        hit = self._handle_at(vp)
        self._orig = QRectF(self.sel)
        self._start = ip
        if hit in ("tl", "t", "tr", "r", "br", "b", "bl", "l"):
            self._mode = hit
        elif hit == "move":
            self._mode = "move"
        else:
            self._mode = "new"
            self._set_xyxy(ip.x(), ip.y(), ip.x(), ip.y())

    def mouseMoveEvent(self, e):
        vp = e.position()
        if self._mode is None:
            hit = self._handle_at(vp)
            curs = {
                "tl": Qt.SizeFDiagCursor, "br": Qt.SizeFDiagCursor,
                "tr": Qt.SizeBDiagCursor, "bl": Qt.SizeBDiagCursor,
                "t": Qt.SizeVerCursor, "b": Qt.SizeVerCursor,
                "l": Qt.SizeHorCursor, "r": Qt.SizeHorCursor,
                "move": Qt.SizeAllCursor,
            }.get(hit)
            self.setCursor(curs or Qt.CrossCursor)
            return

        ip = self._v2i(vp)
        o = self._orig
        if self._mode == "new":
            self._set_xyxy(self._start.x(), self._start.y(), ip.x(), ip.y())
        elif self._mode == "move":
            dx = ip.x() - self._start.x()
            dy = ip.y() - self._start.y()
            dx = max(-o.x(), min(dx, self.iw - o.right()))
            dy = max(-o.y(), min(dy, self.ih - o.bottom()))
            self.sel = QRectF(o.x() + dx, o.y() + dy, o.width(), o.height())
            self.update()
            self.rect_changed.emit()
        else:
            x0, y0, x1, y1 = o.left(), o.top(), o.right(), o.bottom()
            if "l" in self._mode:
                x0 = ip.x()
            if "r" in self._mode:
                x1 = ip.x()
            if "t" in self._mode:
                y0 = ip.y()
            if "b" in self._mode:
                y1 = ip.y()
            self._set_xyxy(x0, y0, x1, y1)

    def mouseReleaseEvent(self, e):
        self._mode = None
        self._orig = None
        self.update()


class CropDialog(QDialog):
    """裁切对话框：包一层标题、按钮与尺寸提示。"""

    def __init__(self, image: QImage, crop=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("裁切截图")
        self.resize(880, 580)
        self.result = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)

        tip = QLabel("在图上拖出要保留的范围；拖四角/四边微调，拖框内可整体移动。"
                     "裁切只保留框内内容，标注和编号会一起保留。")
        tip.setWordWrap(True)
        lay.addWidget(tip)

        self.view = CropView(image, crop)
        lay.addWidget(self.view, 1)

        self.lbl = QLabel("")
        lay.addWidget(self.lbl)

        row = QHBoxLayout()
        b_full = QPushButton("整图（不裁）")
        b_full.clicked.connect(self.view.set_full)
        b_169 = QPushButton("取 16:9")
        b_169.setToolTip("居中取一块 16:9 区域，正好铺满 16:9 画布")
        b_169.clicked.connect(self.view.set_ratio_16_9)
        row.addWidget(b_full)
        row.addWidget(b_169)
        row.addStretch(1)
        lay.addLayout(row)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("应用裁切")
        bb.button(QDialogButtonBox.Cancel).setText("取消")
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

        self.view.rect_changed.connect(self._sync_label)
        self._sync_label()

    def _sync_label(self):
        r = self.view.result_rect()
        if not r:
            txt = "原图 %d × %d（未裁切）" % (self.view.iw, self.view.ih)
        else:
            txt = "裁切后 %d × %d　（原图 %d × %d，去掉 %.0f%% 的面积）" % (
                r[2], r[3], self.view.iw, self.view.ih,
                100.0 * (1 - (r[2] * r[3]) / float(self.view.iw * self.view.ih)))
        self.lbl.setText(txt)

    def _accept(self):
        self.result = self.view.result_rect()
        self.accept()

    # ---------------- 便捷入口 ----------------
    @staticmethod
    def get_rect(pil_image, crop=None, parent=None):
        """弹出对话框，返回 [x,y,w,h] / []（整图）/ None（取消）。"""
        from ..core.render import pil_to_qimage
        dlg = CropDialog(pil_to_qimage(pil_image), crop, parent)
        if dlg.exec() == QDialog.Accepted:
            return dlg.result
        return None
