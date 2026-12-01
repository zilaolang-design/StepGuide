# -*- coding: utf-8 -*-
"""录制范围选择：框选一块区域，或从可见窗口列表里挑一个。

只在「开始录制之前」弹出，录制过程中绝不出现（工具条遮罩、点击监听都不受影响）。
选完返回虚拟桌面**物理像素**的 (left, top, width, height)，交给
recorder.ClipRecorder.start(region=...)；取消返回 None。
"""
from PySide6.QtCore import QEventLoop, QRect, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QApplication, QDialog, QDialogButtonBox,
                               QLabel, QListWidget, QVBoxLayout, QWidget)

from ..core import winregion


class RegionPicker(QWidget):
    """半透明全屏覆盖层：拖一个框，Enter 确认 / Esc 取消。"""

    done = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint |
                            Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setCursor(Qt.CrossCursor)
        screen = QApplication.primaryScreen()
        self._vg = screen.virtualGeometry() if screen else QRect(0, 0, 1920, 1080)
        self.setGeometry(self._vg)
        self._start = None
        self._end = None
        self.value = None

    def _sel(self):
        if self._start is None or self._end is None:
            return None
        return QRect(self._start, self._end).normalized()

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self._start = self._end = ev.position().toPoint()
            self.update()
        else:
            self._cancel()

    def mouseMoveEvent(self, ev):
        if self._start is not None:
            self._end = ev.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, ev):
        if self._start is not None:
            self._end = ev.position().toPoint()
            self.update()

    def mouseDoubleClickEvent(self, ev):
        self._accept()

    def keyPressEvent(self, ev):
        if ev.key() in (Qt.Key_Escape,):
            self._cancel()
        elif ev.key() in (Qt.Key_Return, Qt.Key_Enter):
            self._accept()
        else:
            super().keyPressEvent(ev)

    def _accept(self):
        sel = self._sel()
        if sel is None or sel.width() < 8 or sel.height() < 8:
            self._cancel()
            return
        self.value = winregion.qt_rect_to_physical(
            (sel.left(), sel.top(), sel.width(), sel.height()),
            self.devicePixelRatioF(),
            virt=winregion.virtual_bounds(),
            logical_origin=(self._vg.left(), self._vg.top()))
        self.done.emit()

    def _cancel(self):
        self.value = None
        self.done.emit()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(8, 15, 25, 120))
        sel = self._sel()
        if sel is not None and sel.width() > 2 and sel.height() > 2:
            # 挖空选区：让底下的桌面原样透出来，方便对准窗口边缘
            p.setCompositionMode(QPainter.CompositionMode_Clear)
            p.fillRect(sel, Qt.transparent)
            p.setCompositionMode(QPainter.CompositionMode_SourceOver)
            p.setPen(QPen(QColor("#22c55e"), 2))
            p.drawRect(sel.adjusted(0, 0, -1, -1))
            p.setPen(QColor("#ffffff"))
            p.drawText(sel.left() + 6, max(18, sel.top() - 8),
                       "录制区域 %d × %d　（Enter 确认 / Esc 取消）"
                       % (sel.width(), sel.height()))
        else:
            p.setPen(QColor("#ffffff"))
            p.drawText(24, 36, "拖拽框选录制区域　·　Esc 取消")
        p.end()


class WindowPickerDialog(QDialog):
    """窗口列表：选中后按 hwnd 现场重取矩形（窗口可能刚移动过）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("选择要录制的窗口")
        self.setModal(True)
        self.setMinimumWidth(520)
        self.value = None
        self._wins = winregion.list_windows()
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("只列可见、有标题、尺寸够大的窗口（已排除 StepGuide 自身）"))
        self.lst = QListWidget()
        for w in self._wins:
            self.lst.addItem("%s　·　%d×%d" %
                             (w["title"], w["width"], w["height"]))
        if not self._wins:
            self.lst.addItem("（没有检测到可选窗口，请用「框选区域」）")
        lay.addWidget(self.lst)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("录这个窗口")
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.lst.itemDoubleClicked.connect(lambda _it: self._ok())

    def _ok(self):
        i = self.lst.currentRow()
        if 0 <= i < len(self._wins):
            w = self._wins[i]
            self.value = winregion.window_region(w["hwnd"]) or \
                winregion.normalize_region(w["rect"])
            if self.value is None:
                self.reject()
                return
            self.accept()
        else:
            self.reject()


def pick_region(parent=None):
    """同步返回 region 或 None；调用方负责在录制开始前调用。"""
    w = RegionPicker(parent)
    loop = QEventLoop()
    w.done.connect(loop.quit)
    w.show()
    w.activateWindow()
    loop.exec()
    val = w.value
    w.hide()
    w.deleteLater()
    return val


def pick_window(parent=None):
    d = WindowPickerDialog(parent)
    if d.exec() != QDialog.Accepted:
        return None
    return d.value
