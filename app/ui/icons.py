# -*- coding: utf-8 -*-
"""图标加载：本目录 icons/ 下的 Material Symbols SVG，按颜色着色。"""
import os

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

ICON_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons")
_CACHE = {}


def icon(name: str, color: str = "#4b5563", size: int = 20) -> QIcon:
    key = (name, color, size)
    if key in _CACHE:
        return _CACHE[key]
    path = os.path.join(ICON_DIR, name + ".svg")
    if not os.path.isfile(path):
        return QIcon()

    dpr = 2
    renderer = QSvgRenderer(path)
    pm = QPixmap(size * dpr, size * dpr)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    renderer.render(p)
    p.end()

    tinted = QPixmap(pm.size())
    tinted.fill(Qt.transparent)
    p2 = QPainter(tinted)
    p2.drawPixmap(0, 0, pm)
    p2.setCompositionMode(QPainter.CompositionMode_SourceIn)
    p2.fillRect(tinted.rect(), QColor(color))
    p2.end()

    ic = QIcon(tinted)
    _CACHE[key] = ic
    return ic


def pixmap(name: str, color: str = "#4b5563", size: int = 20) -> QPixmap:
    ic = icon(name, color, size)
    return ic.pixmap(QSize(size, size))


def app_icon_path() -> str:
    return os.path.join(ICON_DIR, "photo_camera.svg")
