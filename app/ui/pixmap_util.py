# -*- coding: utf-8 -*-
"""预览控件共用的高质量 QPixmap 缩放（v2.12 清晰度优化）。

问题：Qt 的 ``SmoothTransformation`` / ``SmoothPixmapTransform`` 本质是
双线性，把 1920×1080 的界面截图缩到 400×225 时，菜单小字会糊成一团；
而且给 QLabel 一个「逻辑尺寸」的 pixmap，HiDPI 屏上 Qt 还会再放大一次，
等于两次重采样。

做法：用 Pillow 的 LANCZOS **一次**缩到目标「物理像素」尺寸
（w*dpr × h*dpr），再 ``setDevicePixelRatio(dpr)``。这样 QLabel / 画笔
按逻辑尺寸 1:1 贴图，中间不再有第二次缩放。

失败时自动退回 Qt 缩放，预览功能不会因为 Pillow 异常而白屏。
"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap

from ..core import resample

try:
    from PIL import Image
except Exception:                                    # pragma: no cover
    Image = None


def _qpixmap_to_pil(pm: QPixmap):
    img = pm.toImage().convertToFormat(QImage.Format_RGBA8888)
    buf = img.constBits().tobytes()
    return Image.frombytes("RGBA", (img.width(), img.height()), buf)


def _pil_to_qpixmap(pil, dpr: float) -> QPixmap:
    if pil.mode == "RGBA":
        data = pil.tobytes("raw", "RGBA")
        qimg = QImage(data, pil.width, pil.height, pil.width * 4,
                      QImage.Format_RGBA8888).copy()
    else:
        rgb = pil.convert("RGB")
        data = rgb.tobytes("raw", "RGB")
        qimg = QImage(data, rgb.width, rgb.height, rgb.width * 3,
                      QImage.Format_RGB888).copy()
    out = QPixmap.fromImage(qimg)
    if dpr > 1.0:
        out.setDevicePixelRatio(dpr)
    return out


def scaled(pm: QPixmap, w: int, h: int, dpr: float = 1.0,
           expand: bool = False, exact: bool = False) -> QPixmap:
    """把 pm 缩到逻辑尺寸 (w,h) 以内/填满，返回 HiDPI 就绪的 QPixmap。

    - expand=False（默认）：KeepAspectRatio，结果不超过 w×h；
    - expand=True：KeepAspectRatioByExpanding，结果至少覆盖 w×h；
    - exact=True：IgnoreAspectRatio，强制精确 w×h。
    """
    dpr = max(1.0, float(dpr or 1.0))
    w, h = max(1, int(w)), max(1, int(h))
    if pm is None or pm.isNull() or pm.width() < 1 or pm.height() < 1:
        return pm
    if exact:
        lw, lh = w, h
    else:
        s = max(w / float(pm.width()), h / float(pm.height())) if expand \
            else min(w / float(pm.width()), h / float(pm.height()))
        lw = max(1, int(round(pm.width() * s)))
        lh = max(1, int(round(pm.height() * s)))
    tw = max(1, int(round(lw * dpr)))
    th = max(1, int(round(lh * dpr)))
    if Image is None:
        mode = (Qt.IgnoreAspectRatio if exact else
                (Qt.KeepAspectRatioByExpanding if expand
                 else Qt.KeepAspectRatio))
        return pm.scaled(tw, th, mode, Qt.SmoothTransformation)
    try:
        pil = _qpixmap_to_pil(pm)
        # 不透明帧统一走 resample（单次 LANCZOS）；带 alpha 的异形截图
        # 也用 LANCZOS 放大/缩小，这里不是标注图层，不存在透明渗色问题。
        small = resample.downsample_rgb(pil, (tw, th))
        return _pil_to_qpixmap(small, dpr)
    except Exception:
        mode = (Qt.IgnoreAspectRatio if exact else
                (Qt.KeepAspectRatioByExpanding if expand
                 else Qt.KeepAspectRatio))
        return pm.scaled(tw, th, mode, Qt.SmoothTransformation)


def scaled_qimage(qimg: QImage, w: int, h: int, dpr: float = 1.0,
                  exact: bool = True) -> QImage:
    """给 paintEvent 用：返回「物理像素 LANCZOS 预缩放 + 带 DPR」的 QImage。

    ``p.drawImage(QRectF(0, 0, w, h), img)`` 时，Qt 会按 img 的
    devicePixelRatio 把物理像素换回逻辑尺寸，于是正好 1:1 贴图，
    不会再触发 QPainter 的双线性缩放。
    """
    dpr = max(1.0, float(dpr or 1.0))
    pm = QPixmap.fromImage(qimg)
    out = scaled(pm, w, h, dpr, exact=exact)
    img = out.toImage()
    try:
        img.setDevicePixelRatio(dpr)
    except Exception:
        pass
    return img
