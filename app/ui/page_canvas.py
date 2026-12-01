# -*- coding: utf-8 -*-
"""页面画布控件：把一页教程按图层画出来，并支持拖动 / 缩放各层。

图层（下 → 上）：画布 → 截图 → 录屏 → 标注
- 选中「截图」或「录屏」后：拖动移动，拖四角缩放（等比，不会拉变形）
- 双击截图层进入标注编辑；双击录屏层播放片段
- 方向键微调 1px，Shift+方向键 10px
"""
from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from ..core import render

HANDLE = 9          # 四角控制点半径（屏幕像素）
MIN_SIDE = 60       # 图层最小边长（画布像素）
ACCENT = "#2eae6a"
LAYERS = ("canvas", "shot", "clip", "annot")


def _rgb(s):
    c = QColor(s or "#ffffff")
    return c if c.isValid() else QColor("#ffffff")


def _resample(pm: QPixmap, w: int, h: int) -> QPixmap:
    """高质量缩放：先转 PIL 用 LANCZOS（缩小时明显比 Qt 的快速采样锐利）。

    Qt 自带的 smooth 缩放本质是双线性，1920→880 这种 2 倍以上缩小时文字会发虚；
    LANCZOS 做过窗函数加权，缩完再放大仍是清楚的。
    """
    try:
        from PIL import Image
        img = pm.toImage().convertToFormat(QImage.Format_RGBA8888)
        buf = img.constBits().tobytes()
        pil = Image.frombytes("RGBA", (img.width(), img.height()), buf)
        small = pil.resize((max(1, w), max(1, h)), Image.LANCZOS)
        return QPixmap.fromImage(render.pil_to_qimage(small.convert("RGB")))
    except Exception:
        return pm.scaled(max(1, w), max(1, h), Qt.IgnoreAspectRatio,
                         Qt.SmoothTransformation)


class PageCanvas(QWidget):
    changed = Signal()             # 图层几何改了，需要落盘
    layer_selected = Signal(str)   # 当前选中的图层
    annotate_requested = Signal()
    clip_play_requested = Signal()
    wheel_page = Signal(int)       # 预览区滚轮翻页：+1 下一页 / -1 上一页

    def wheelEvent(self, e):
        d = e.angleDelta().y()
        if d:
            self.wheel_page.emit(1 if d < 0 else -1)
            e.accept()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.guide = None
        self.step = None
        self.zoom = 1.0
        self.sel = "shot"
        self._mode = None          # None / move / resize
        self._handle = None
        self._drag_start = None
        self._orig = None
        self._shot_src = None
        self._clip_src = None
        self._sc = {}              # 缩放缓存：(tag, w, h) -> QPixmap
        self._cw, self._ch, self._bg = 1280, 720, "#ffffff"
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)

    # ---------------- 数据 ----------------
    def set_page(self, guide, step):
        self.guide = guide
        self.step = step
        self._shot_src = None
        self._clip_src = None
        self._sc = {}
        if step is None:
            self._cw, self._ch = 1280, 720
            self.setFixedSize(640, 360)
            self.update()
            return
        render.materialize(guide, step)
        self._cw = int(step.canvas.get("w") or 1280)
        self._ch = int(step.canvas.get("h") or 720)
        self._bg = step.canvas.get("bg") or "#ffffff"
        self.set_selected(self.sel if self._has_layer(self.sel) else "shot")
        self._apply_size()

    def reload(self):
        if self.step is not None:
            self.set_page(self.guide, self.step)

    def set_zoom(self, z: float):
        self.zoom = max(0.1, min(4.0, float(z)))
        self._sc = {}
        self._apply_size()

    def set_selected(self, name):
        if not self._has_layer(name):
            name = "shot"
        self.sel = name
        self.layer_selected.emit(name)
        self.update()

    def _has_layer(self, name):
        if self.step is None:
            return name == "shot"
        if name == "clip":
            return bool(self.step.clip_box) and bool(self.step.video or self.step.gif)
        return name in ("canvas", "shot", "annot")

    def _apply_size(self):
        w = max(1, int(round(self._cw * self.zoom)))
        h = max(1, int(round(self._ch * self.zoom)))
        self.setFixedSize(w, h)
        self.update()

    def sizeHint(self):
        return QSize(int(self._cw * self.zoom), int(self._ch * self.zoom))

    # ---------------- 坐标 ----------------
    def _to_canvas(self, pos):
        return (pos.x() / self.zoom, pos.y() / self.zoom)

    def _screen_box(self, box):
        return QRect(int(box[0] * self.zoom), int(box[1] * self.zoom),
                     max(1, int(box[2] * self.zoom)), max(1, int(box[3] * self.zoom)))

    def _box_of(self, name):
        if self.step is None:
            return None
        if name == "shot":
            return self.step.shot_box
        if name == "clip" and self.step.clip_box and (self.step.video or self.step.gif):
            return self.step.clip_box
        return None

    # ---------------- 绘制 ----------------
    def _ensure_pixmaps(self):
        """缓存原始尺寸的图源，绘制时按目标矩形缩放（拖动/缩放时零重采样）。"""
        g, st = self.guide, self.step
        if g is None or st is None:
            return
        if self._shot_src is None:
            try:
                img = render.render_step_image(g, st)
                self._shot_src = QPixmap.fromImage(render.pil_to_qimage(img))
            except Exception:
                self._shot_src = QPixmap()
        if self._clip_src is None and (st.video or st.gif):
            frame = render.clip_frame(g, st)
            if frame is not None:
                self._clip_src = QPixmap.fromImage(render.pil_to_qimage(frame))

    def _scaled(self, src: QPixmap, tw: int, th: int, tag: str):
        """按 DPR 预缩放到物理像素，画的时候 1:1 贴，不做二次重采样。"""
        if src is None or src.isNull() or tw < 1 or th < 1:
            return None
        dpr = float(self.devicePixelRatioF() or 1.0)
        pw, ph = max(1, int(round(tw * dpr))), max(1, int(round(th * dpr)))
        key = (tag, pw, ph)
        hit = self._sc.get(key)
        if hit is not None:
            return hit
        if (pw, ph) == (src.width(), src.height()):
            pm = src
        else:
            pm = _resample(src, pw, ph)
        pm.setDevicePixelRatio(dpr)
        self._sc = {key: pm}          # 只留最近一张，避免缓存无限增长
        return pm

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        # 缩放时用平滑重采样：预览里的小字才不会糊成一团
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        if self.step is None:
            p.fillRect(self.rect(), QColor("#ffffff"))
            p.setPen(QColor("#9aa5a0"))
            p.drawText(self.rect(), Qt.AlignCenter, "选择左侧步骤查看")
            return

        self._ensure_pixmaps()
        # 画布（底层）
        page = QRect(0, 0, int(self._cw * self.zoom), int(self._ch * self.zoom))
        p.fillRect(page, _rgb(self._bg))

        # 截图层
        sb = self._screen_box(self.step.shot_box)
        shot_pm = self._scaled(self._shot_src, sb.width(), sb.height(), "shot")
        if shot_pm is not None:
            p.drawPixmap(sb.topLeft(), shot_pm)
        else:
            p.fillRect(sb, QColor("#f0f2f1"))

        # 录屏层
        cb = None
        if self.step.clip_box and (self.step.video or self.step.gif):
            cb = self._screen_box(self.step.clip_box)
            clip_pm = self._scaled(self._clip_src, cb.width(), cb.height(), "clip")
            if clip_pm is not None:
                p.drawPixmap(cb.topLeft(), clip_pm)
            else:
                p.fillRect(cb, QColor("#1a1f1c"))
            self._paint_play_badge(p, cb)

        # 选中框
        self._paint_selection(p, page, sb, cb)

        # 画布边框（务必清掉上一轮残留的实心笔刷，否则会糊住整页）
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor("#c9d3ce"), 1))
        p.drawRect(page.adjusted(0, 0, -1, -1))

    def _paint_play_badge(self, p, cb: QRect):
        r = max(12, int(min(cb.width(), cb.height()) * 0.16))
        c = cb.center()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(12, 16, 14, 170))
        p.drawEllipse(c, r, r)
        p.setBrush(QColor(255, 255, 255, 235))
        from PySide6.QtGui import QPolygonF
        from PySide6.QtCore import QPointF
        tri = QPolygonF([QPointF(c.x() - r * 0.32, c.y() - r * 0.46),
                         QPointF(c.x() - r * 0.32, c.y() + r * 0.46),
                         QPointF(c.x() + r * 0.50, c.y())])
        p.drawPolygon(tri)

    def _paint_selection(self, p, page: QRect, sb: QRect, cb):
        name = self.sel
        if name == "canvas":
            pen = QPen(QColor(ACCENT), 2, Qt.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawRect(page.adjusted(1, 1, -2, -2))
            return
        box = sb if name == "shot" else cb
        if box is None:
            return
        color = QColor(ACCENT) if name == "shot" else QColor("#3b82f6")
        p.setPen(QPen(color, 2, Qt.DashLine))
        p.setBrush(Qt.NoBrush)
        p.drawRect(box.adjusted(0, 0, -1, -1))
        # 四角控制点
        p.setPen(QPen(QColor("#ffffff"), 1.5))
        p.setBrush(color)
        for pt in (box.topLeft(), box.topRight(), box.bottomLeft(), box.bottomRight()):
            p.drawRect(QRect(pt.x() - HANDLE // 2, pt.y() - HANDLE // 2,
                             HANDLE, HANDLE))
        p.setBrush(Qt.NoBrush)

    # ---------------- 交互 ----------------
    def _corner_at(self, pos, box: QRect):
        for name, pt in (("tl", box.topLeft()), ("tr", box.topRight()),
                         ("bl", box.bottomLeft()), ("br", box.bottomRight())):
            if (pos - pt).manhattanLength() <= HANDLE * 2:
                return name
        return None

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton or self.step is None:
            return
        pos = e.position().toPoint()
        box = self._box_of(self.sel)
        if box is not None:
            r = self._screen_box(box)
            corner = self._corner_at(pos, r)
            if corner:
                self._mode = "resize"
                self._handle = corner
                self._orig = list(box)
                self._drag_start = self._to_canvas(pos)
                return

        if self._has_layer("clip"):
            r = self._screen_box(self.step.clip_box)
            if r.contains(pos):
                self.set_selected("clip")
                self._begin_move(pos)
                return
        r = self._screen_box(self.step.shot_box)
        if r.contains(pos):
            self.set_selected("shot")
            self._begin_move(pos)
            return
        self.set_selected("canvas")

    def _begin_move(self, pos):
        self._mode = "move"
        self._orig = list(self._box_of(self.sel))
        self._drag_start = self._to_canvas(pos)

    def mouseMoveEvent(self, e):
        pos = e.position().toPoint()
        if self._mode and self._orig:
            cx, cy = self._to_canvas(pos)
            dx = cx - self._drag_start[0]
            dy = cy - self._drag_start[1]
            box = self._box_of(self.sel)
            if box is None:
                return
            if self._mode == "move":
                nx = self._orig[0] + dx
                ny = self._orig[1] + dy
                nx = max(-self._orig[2] + 48, min(nx, self._cw - 48))
                ny = max(-self._orig[3] + 48, min(ny, self._ch - 48))
                box[0], box[1] = int(round(nx)), int(round(ny))
            else:
                self._resize_to(box, cx, cy)
            self.update()
            return
        # hover 光标
        box = self._box_of(self.sel)
        if box is not None and self._corner_at(pos, self._screen_box(box)):
            self.setCursor(Qt.SizeFDiagCursor)
        elif self._has_layer("clip") and \
                self._screen_box(self.step.clip_box).contains(pos):
            self.setCursor(Qt.SizeAllCursor)
        elif self._screen_box(self.step.shot_box).contains(pos):
            self.setCursor(Qt.SizeAllCursor)
        else:
            self.setCursor(Qt.ArrowCursor)

    def _resize_to(self, box, cx, cy):
        ox, oy, ow, oh = self._orig
        ratio = ow / float(oh) if oh else 1.6
        anchors = {"tl": (ox + ow, oy + oh), "tr": (ox, oy + oh),
                   "bl": (ox + ow, oy), "br": (ox, oy)}
        ax, ay = anchors[self._handle]
        w = abs(cx - ax)
        h = abs(cy - ay)
        # 等比：以较大的那一维为准
        if w / ratio >= h:
            h = w / ratio
        else:
            w = h * ratio
        w = max(MIN_SIDE, w)
        h = max(MIN_SIDE, h)
        nx = ax - w if cx < ax else ax
        ny = ay - h if cy < ay else ay
        box[0], box[1], box[2], box[3] = (int(round(nx)), int(round(ny)),
                                          int(round(w)), int(round(h)))

    def mouseReleaseEvent(self, e):
        if self._mode:
            self._mode = None
            self._handle = None
            self._orig = None
            if self.guide is not None and self.step is not None:
                render.materialize(self.guide, self.step)
                self.step.canvas = {"w": self._cw, "h": self._ch, "bg": self._bg}
                self.guide.save()
            self.changed.emit()
            self.update()

    def mouseDoubleClickEvent(self, e):
        if self.step is None:
            return
        pos = e.position().toPoint()
        if self._has_layer("clip") and \
                self._screen_box(self.step.clip_box).contains(pos):
            self.clip_play_requested.emit()
        elif self._screen_box(self.step.shot_box).contains(pos):
            self.annotate_requested.emit()

    def keyPressEvent(self, e):
        if self.step is None or self.sel not in ("shot", "clip"):
            return super().keyPressEvent(e)
        step = 10 if (e.modifiers() & Qt.ShiftModifier) else 1
        d = {Qt.Key_Left: (-step, 0), Qt.Key_Right: (step, 0),
             Qt.Key_Up: (0, -step), Qt.Key_Down: (0, step)}.get(e.key())
        if not d:
            return super().keyPressEvent(e)
        box = self._box_of(self.sel)
        if box is None:
            return
        box[0] += d[0]
        box[1] += d[1]
        if self.guide is not None:
            self.guide.save()
        self.changed.emit()
        self.update()

    # ---------------- 常用动作 ----------------
    def fit_shot(self):
        """截图按原始比例塞进画布（留白居中）。"""
        if self.step is None:
            return
        iw, ih = render.image_size(self.guide, self.step)
        s = min(self._cw / float(iw), self._ch / float(ih))
        w, h = int(iw * s), int(ih * s)
        self.step.shot_box = [(self._cw - w) // 2, (self._ch - h) // 2, w, h]
        self._commit()

    def fill_shot(self):
        """截图铺满画布（裁掉多余部分的比例，仍等比）。"""
        if self.step is None:
            return
        self.step.shot_box = [0, 0, self._cw, self._ch]
        self._commit()

    def center_shot(self):
        if self.step is None:
            return
        b = self.step.shot_box
        b[0] = (self._cw - b[2]) // 2
        b[1] = (self._ch - b[3]) // 2
        self._commit()

    def reset_clip(self):
        if self.step is None:
            return
        self.step.clip_box = render.default_clip_box(self._cw, self._ch)
        self._commit()

    def fill_clip(self):
        """录屏铺满整页（独立画布页要的效果）。"""
        if self.step is None:
            return
        self.step.clip_box = [0, 0, self._cw, self._ch]
        self._commit()

    def set_canvas(self, w, h, bg=None):
        if self.step is None:
            return
        old_w, old_h = self._cw, self._ch
        self._cw, self._ch = int(w), int(h)
        if bg:
            self._bg = bg
        self.step.canvas = {"w": self._cw, "h": self._ch, "bg": self._bg}
        # 画布变大时把截图等比放大到适配，变小则等比缩小
        if old_w and old_h and (old_w, old_h) != (self._cw, self._ch):
            s = min(self._cw / float(old_w), self._ch / float(old_h))
            b = self.step.shot_box
            b[2] = max(MIN_SIDE, int(b[2] * s))
            b[3] = max(MIN_SIDE, int(b[3] * s))
            b[0] = int(b[0] * s)
            b[1] = int(b[1] * s)
        if self.step.clip_box:
            s = min(self._cw / float(old_w or self._cw),
                    self._ch / float(old_h or self._ch))
            b = self.step.clip_box
            b[0], b[1] = int(b[0] * s), int(b[1] * s)
            b[2], b[3] = int(b[2] * s), int(b[3] * s)
        self._apply_size()
        self._commit()

    def _commit(self):
        if self.guide is not None and self.step is not None:
            render.materialize(self.guide, self.step)
            self.guide.save()
        self.changed.emit()
        self.update()
