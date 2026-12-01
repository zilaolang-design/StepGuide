# -*- coding: utf-8 -*-
"""步骤图标注编辑器：矩形、椭圆、填充形状、直线、箭头、序号、手绘、文字、马赛克、插入图片。

标注以矢量形式保存在 guide.json 的 step.annotations 中，随时可再次编辑；
导出 PPTX / PDF / HTML 时自动烘焙进截图。

对象编辑：指针工具下可点选任意标注对象，拖动移动、拖角缩放
（直线/箭头拖端点），Del 删除选中对象。

v1.8 交互改进：
- 画完一个对象（松开鼠标）自动切回指针，可直接选中/调整刚画的东西；
- 指针工具在空白处拖拽 = **框选**多个对象，支持整组拖动、整组删除；
- Ctrl+A / 「全选」按钮一次选中本页所有标注；
- 文字工具不再弹对话框，直接在页面上出现输入框（Ctrl+Enter / 点别处完成，Esc 取消）；
- **文字可再编辑**（v1.9）：文字工具点已有文字、指针工具双击文字、或选中后按 F2/回车，
  输入框预填原文并沿用原字号原颜色，提交后就地改掉（清空 = 删掉这条）；
- 选中对象后改颜色/填充色会**直接改这个对象**（填充色对已插入的图形也生效）；
- 右键任意时刻回到指针状态。

新增工具：
- 序号 number：选中后每点一次自动落一个 1、2、3… 递增的圆标
  （next_number 会在撤销/删除后自动按现有最大值 +1，不会重号）；
- 填充形状 rect/ellipse + "fill"/"fill_alpha"：可选填充色与透明度；
- 手绘 path：按住拖出一笔自由曲线，点序列存 "points"。
"""
import copy
import math
import os
import shutil
import time

from PySide6.QtCore import QLineF, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QAction, QColor, QFont, QFontMetrics, QImage, QPainter, QPen, QPolygonF,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QLabel, QMainWindow, QMessageBox, QPushButton,
    QSpinBox, QTextEdit, QToolBar, QWidget,
)

from ..core.annotate import DEFAULT_TEXT_STYLE, wrap_text
from . import pixmap_util

TOOLS = [
    ("pointer", "指针"),
    ("number", "序号"),
    ("rect", "矩形"),
    ("rect_fill", "填充矩形"),
    ("ellipse", "椭圆"),
    ("ellipse_fill", "填充椭圆"),
    ("line", "直线"),
    ("arrow", "箭头"),
    ("path", "手绘笔"),
    ("text", "文字"),
    ("tbox", "文本框"),
    ("mosaic", "马赛克"),
    ("image", "插图"),
]
DEFAULT_COLOR = "#e74c3c"
DEFAULT_FILL = "#ffd54f"
BOX_TYPES = ("rect", "ellipse", "mosaic", "image", "tbox")
LINE_TYPES = ("line", "arrow")
FILL_TOOL_MAP = {"rect_fill": "rect", "ellipse_fill": "ellipse"}
_MIN_SIZE = 8.0
BADGE_R = 13.0          # 编号圆兜底半径（图像素；实际用 core.annotate 的算法）


class _InlineText(QTextEdit):
    """页面内就地文字输入框：Ctrl+Enter 或失焦完成，Esc 取消。"""

    done = Signal(bool)      # True=提交，False=取消

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.done.emit(False)
            return
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and \
                (e.modifiers() & Qt.ControlModifier):
            self.done.emit(True)
            return
        super().keyPressEvent(e)

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self.done.emit(True)



class AnnotationCanvas(QWidget):
    changed = Signal()
    tool_changed = Signal(str)     # 工具被画布自己切换（例如按 Esc 回到指针）
    badges_changed = Signal()      # 编号点被增删/拖完（编辑者据此重新烘焙底图）

    def __init__(self, image_path, annotations, assets_dir, crop=None,
                 clicks=None, marker=None, show_badges=True, parent=None):
        super().__init__(parent)
        self.base_img = QImage(image_path)
        self.anns = [dict(a) for a in (annotations or [])]
        # 本页的点进编号（录制时自动生成）：这里可增删，改完自动重排 1..N
        self.clicks = [{"x": float(c.get("x", 0)), "y": float(c.get("y", 0)),
                        "n": int(c.get("n", i + 1)),
                        "btn": str(c.get("btn") or "left")}
                       for i, c in enumerate(clicks or [])]
        self._sel_badge = -1           # 选中的编号点（-1=没选）
        self._badge_drag = -1          # 正在拖动的编号点（-1=没在拖）
        self._badge_pushed = False     # 本次拖动是否已压过一次撤销
        self._badge_from = None        # 拖动起点（图像坐标）
        # 编号标识的绘制参数（和导出同一套：设置里的标识样式 / 大小 / 自定义图）
        self.marker = dict(marker or {})
        self.show_badges = bool(show_badges)
        self._badge_cache = None       # (签名, 布局) 缓存
        self.assets_dir = assets_dir
        self.crop = list(crop) if crop else []
        self.tool = "pointer"
        self.color = QColor(DEFAULT_COLOR)
        self.fill_color = QColor(DEFAULT_FILL)
        self.fill_alpha = 110          # 填充透明度（0-255），默认半透明
        self.line_width = 4
        self.font_size = 32
        self.text_style = {}           # 文本框全局样式（编辑器从设置里塞进来）
        self.badge_size = 46           # 序号的圆标直径（图像素）
        self._draft = None
        self._undo = []
        self._scale = 1.0
        self._off = QPointF(0, 0)
        self._asset_cache = {}
        # 对象编辑状态
        self._sel = None        # 单选时的对象下标（多选时为 None）
        self._sels = []         # 多选集合（框选 / Ctrl 点选 / 全选）
        self._mode = None       # None / "move" / "resize" / "endpoint"
        self._handle = None     # "tl"/"tr"/"bl"/"br" 或 "p0"/"p1"
        self._drag_start = None
        self._orig = None
        self._orig_list = None  # 多选拖动时的原始副本 {下标: dict}
        self._band = None       # 框选橡皮筋 (x0, y0, x1, y1)
        self._band_add = False  # 框选是否叠加到已有选择
        self._editor = None     # 就地文字输入框
        self._ed_xy = None      # 文字输入框对应的图像坐标
        self._ed_idx = None     # 正在改的已有文字（None=新建）
        self._path_pts = None   # 手绘进行中的点序列
        self.setMinimumSize(640, 400)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)

    # ---------- 序号 ----------
    def next_number(self) -> int:
        """下一个序号 = 现有最大序号 + 1（删了中间某个也不会重号）。"""
        mx = 0
        for a in self.anns:
            if a.get("type") == "number":
                try:
                    mx = max(mx, int(a.get("n", 0)))
                except Exception:
                    continue
        for a in (self._draft,):
            if a and a.get("type") == "number":
                try:
                    mx = max(mx, int(a.get("n", 0)))
                except Exception:
                    pass
        return mx + 1


    # ---------- 视图变换 ----------
    def _fit(self):
        iw, ih = self.base_img.width(), self.base_img.height()
        if iw <= 0 or ih <= 0:
            return 1.0, QPointF(0, 0)
        s = min(self.width() / iw, self.height() / ih)
        return s, QPointF((self.width() - iw * s) / 2, (self.height() - ih * s) / 2)

    def _to_img(self, pos: QPointF):
        return ((pos.x() - self._off.x()) / self._scale,
                (pos.y() - self._off.y()) / self._scale)

    def _asset(self, src):
        if not src:
            return QImage()
        if src in self._asset_cache:
            return self._asset_cache[src]
        p = src if os.path.isabs(src) else os.path.join(self.assets_dir, src)
        img = QImage(p) if os.path.isfile(p) else QImage()
        self._asset_cache[src] = img
        return img

    # ---------- 文本框 ----------
    def _tbox_style(self, a=None):
        """全局文本框样式 + 这条对象的覆盖项（和导出时的合并规则一致）。"""
        st = dict(DEFAULT_TEXT_STYLE)
        if self.text_style:
            st.update({k: v for k, v in self.text_style.items() if v is not None})
        if a:
            for k in ("font", "size", "color", "bold", "align", "valign",
                      "line", "bg", "bg_alpha", "pad", "radius"):
                if k in a and a[k] not in (None, ""):
                    st[k] = a[k]
        return st

    def _draw_tbox(self, p: QPainter, a, box: QRectF):
        """画文本框：底色 + 按宽度折行的文字（折行算法与导出完全一致）。"""
        st = self._tbox_style(a)
        text = a.get("text") or ""
        size = max(6, int(st.get("size", self.font_size)))
        pad = max(0, int(st.get("pad", 10)))
        p.save()
        if st.get("bg"):
            bg = QColor(st["bg"])
            bg.setAlpha(int(st.get("bg_alpha", 235)))
            p.setPen(Qt.NoPen)
            p.setBrush(bg)
            r = float(st.get("radius", 6))
            p.drawRoundedRect(box, r, r)
            p.setBrush(Qt.NoBrush)

        f = QFont(str(st.get("font") or "微软雅黑"))
        f.setPixelSize(size)
        f.setBold(bool(st.get("bold", True)))
        p.setFont(f)
        fm = QFontMetrics(f)
        lines = wrap_text(text, max(8.0, box.width() - 2 * pad),
                          fm.horizontalAdvance)
        lh = (fm.ascent() + fm.descent()) * float(st.get("line", 1.3))
        block = lh * len(lines)
        valign = str(st.get("valign", "top"))
        top = box.top() + pad
        if valign == "middle":
            top = box.top() + (box.height() - block) / 2.0
        elif valign == "bottom":
            top = box.bottom() - pad - block

        p.setPen(QPen(QColor(st.get("color") or DEFAULT_COLOR)))
        align = str(st.get("align", "left"))
        for i, line in enumerate(lines):
            if not line:
                continue
            lw = fm.horizontalAdvance(line)
            if align == "center":
                lx = box.left() + (box.width() - lw) / 2.0
            elif align == "right":
                lx = box.right() - pad - lw
            else:
                lx = box.left() + pad
            p.drawText(QPointF(lx, top + i * lh + fm.ascent()), line)

        if not text.strip() and not st.get("bg"):
            # 空文本框：画个虚线框和提示，不然根本看不见也选不中
            p.setPen(QPen(QColor("#2eae6a"), 1.2 / max(self._scale, 0.01),
                          Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawRect(box)
            p.setPen(QPen(QColor(120, 130, 125)))
            f2 = QFont("Microsoft YaHei")
            f2.setPixelSize(max(11, int(14 / max(self._scale, 0.01))))
            p.setFont(f2)
            p.drawText(box.adjusted(6, 4, -6, -4),
                       int(Qt.AlignCenter), "双击输入文字")
        p.restore()

    # ---------- 对象边界 ----------
    def _bounds(self, a):
        t = a.get("type")
        if t in BOX_TYPES:
            if "box" in a:
                x, y, w, h = a["box"]
                return QRectF(x, y, w, h)
            r = QRectF(QPointF(*a.get("p0", [0, 0])), QPointF(*a.get("p1", [0, 0]))).normalized()
            return r
        if t in LINE_TYPES:
            r = QRectF(QPointF(*a.get("p0", [0, 0])), QPointF(*a.get("p1", [0, 0]))).normalized()
            pad = max(6, a.get("width", 4)) + 3
            return r.adjusted(-pad, -pad, pad, pad)
        if t == "text":
            f = QFont("Microsoft YaHei")
            f.setPixelSize(int(a.get("size", 32)))
            f.setBold(True)
            fm = QFontMetrics(f)
            # 注意：QFontMetrics.boundingRect 只认 QRect（传 QRectF 会 TypeError，
            # 那样文字永远命中不了、也就点不中改不了）
            r = fm.boundingRect(
                QRect(int(a.get("x", 0)), int(a.get("y", 0)), 100000, 100000),
                int(Qt.AlignLeft | Qt.AlignTop), a.get("text", ""))
            return QRectF(r)
        if t == "path":
            pts = a.get("points") or []
            if not pts:
                return QRectF()
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            pad = max(6, int(a.get("width", 4))) + 3
            return QRectF(min(xs) - pad, min(ys) - pad,
                          max(xs) - min(xs) + pad * 2, max(ys) - min(ys) + pad * 2)
        if t == "number":
            r = float(a.get("size", 46)) / 2.0 + 4
            return QRectF(a.get("x", 0) - r, a.get("y", 0) - r, r * 2, r * 2)
        return QRectF()

    def _hit(self, pos: QPointF):
        """返回 (下标, (类别, 名字))；类别: corner/end/None。"""
        hs = 7.0 / max(self._scale, 0.01)
        if self._sel is not None and 0 <= self._sel < len(self.anns):
            a = self.anns[self._sel]
            if a.get("type") in LINE_TYPES:
                for name in ("p0", "p1"):
                    if QLineF(pos, QPointF(*a[name])).length() <= hs * 1.5:
                        return self._sel, ("end", name)
            b = self._bounds(a)
            if b.width() > 1 and b.height() > 1:
                for name, pt in (("tl", b.topLeft()), ("tr", b.topRight()),
                                 ("bl", b.bottomLeft()), ("br", b.bottomRight())):
                    if QLineF(pos, pt).length() <= hs:
                        return self._sel, ("corner", name)
        for i in range(len(self.anns) - 1, -1, -1):
            if self._bounds(self.anns[i]).contains(pos):
                return i, (None, None)
        return None, (None, None)

    # ---------- 选择 ----------
    def _set_selection(self, idxs):
        """设置选中集合；只有一个时才有缩放控制点。"""
        n = len(self.anns)
        self._sels = sorted({int(i) for i in idxs if 0 <= int(i) < n})
        self._sel = self._sels[0] if len(self._sels) == 1 else None

    def _toggle_selection(self, idx):
        s = set(self._sels)
        if idx in s:
            s.discard(int(idx))
        else:
            s.add(int(idx))
        self._set_selection(s)

    def select_all(self):
        self._set_selection(range(len(self.anns)))

    def selection_count(self) -> int:
        return len(self._sels)

    # ---------- 绘制 ----------
    def _display_image(self, w, h):
        """v2.12：底图先用 LANCZOS 缩到目标物理像素，paintEvent 再 1:1 贴。

        旧版让 QPainter 直接把整张 1920/4K 截图双线性缩到画布里，
        界面小字会糊；HiDPI 下还要再放大一次。这里按 (尺寸, DPR) 缓存。
        """
        dpr = float(self.devicePixelRatioF() or 1.0)
        key = (int(w), int(h), dpr,
               getattr(self.base_img, "cacheKey", lambda: 0)())
        if getattr(self, "_disp_key", None) == key \
                and getattr(self, "_disp_img", None) is not None:
            return self._disp_img
        self._disp_img = pixmap_util.scaled_qimage(
            self.base_img, w, h, dpr)
        self._disp_key = key
        return self._disp_img

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#dfe5e2"))
        s, off = self._fit()
        self._scale, self._off = s, off
        iw, ih = self.base_img.width(), self.base_img.height()
        target = QRectF(off.x(), off.y(), iw * s, ih * s)
        p.setRenderHint(QPainter.SmoothPixmapTransform, False)
        p.drawImage(target, self._display_image(
            max(1, int(round(iw * s))), max(1, int(round(ih * s)))))

        # 已裁切时把框外压暗：提示这部分不会出现在页面/导出里
        if self.crop and len(self.crop) == 4:
            c = self.crop
            keep = QRectF(off.x() + c[0] * s, off.y() + c[1] * s, c[2] * s, c[3] * s)
            dim = QColor(18, 20, 24, 130)
            p.fillRect(QRectF(target.left(), target.top(),
                              target.width(), keep.top() - target.top()), dim)
            p.fillRect(QRectF(target.left(), keep.bottom(),
                              target.width(), target.bottom() - keep.bottom()), dim)
            p.fillRect(QRectF(target.left(), keep.top(),
                              keep.left() - target.left(), keep.height()), dim)
            p.fillRect(QRectF(keep.right(), keep.top(),
                              target.right() - keep.right(), keep.height()), dim)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor("#ffffff"), 2))
            p.drawRect(keep)
            p.setPen(QPen(QColor("#2eae6a"), 1, Qt.DashLine))
            p.drawRect(keep.adjusted(1, 1, -1, -1))

        p.save()
        p.translate(off)
        p.scale(s, s)
        for i, a in enumerate(self.anns):
            if i == self._ed_idx:
                continue          # 正在就地改的那条文字先藏起来，别和输入框叠着显示
            self._draw_ann(p, a)
        if self._draft:
            self._draw_ann(p, self._draft)
        self._draw_badges(p)      # 点进编号画在标注之上（导出时也是压顶层）
        if self._sels and self.tool == "pointer" and not self._draft:
            for i in self._sels:
                if 0 <= i < len(self.anns):
                    self._draw_selection(p, self.anns[i], primary=(i == self._sel))
        if self._band:
            x0, y0, x1, y1 = self._band
            band = QRectF(QPointF(x0, y0), QPointF(x1, y1)).normalized()
            p.setBrush(QColor(46, 174, 106, 40))
            p.setPen(QPen(QColor("#2eae6a"), 1.2 / max(self._scale, 0.01),
                          Qt.DashLine))
            p.drawRect(band)
            p.setBrush(Qt.NoBrush)
        p.restore()
        p.end()

    # ---------- 点进编号（可增删，改完自动重排） ----------
    def _badge_r(self):
        """编号圆半径（图像素）：与导出同一套算法，最小给到能在屏幕上点中。"""
        return max(9.0, 10.0 / max(self._scale or 1.0, 0.01))

    def _marker_px_size(self):
        """标识在图像素里的大小（和导出一致的那个 k 缩放）。"""
        try:
            from ..core.annotate import marker_scale
            return marker_scale(self.base_img.width() or 1920,
                                self.marker.get("size") or 72)
        except Exception:
            return float(self.marker.get("size") or 72)

    def _layout(self):
        """编号落点：直接复用导出那套（防重叠 + 靠边翻转），所见即所得。"""
        key = tuple((round(c["x"], 1), round(c["y"], 1), int(c["n"]))
                    for c in self.clicks)
        if self._badge_cache is not None and self._badge_cache[0] == key:
            return self._badge_cache[1]
        iw = self.base_img.width() or 1920
        ih = self.base_img.height() or 1080
        style = str(self.marker.get("style") or "pointer")
        size = int(self.marker.get("size") or 72)
        custom = str(self.marker.get("custom") or "")
        marks = [(c["x"], c["y"], int(c["n"])) for c in self.clicks]
        out = []
        try:
            from ..core.annotate import badge_layout
            out = badge_layout(marks, style, size, custom, (iw, ih))
        except Exception:
            out = []
        if len(out) != len(marks):        # 兜底：算法变了也别让预览崩掉
            s = self._marker_px_size()
            out = [{"x": x, "y": y, "n": n,
                    "bx": x + s * 0.78, "by": y - s * 0.72,
                    "r": max(9.0, s * 0.26) + 4.0,
                    "leader": True, "dot": True}
                   for (x, y, n) in marks]
        self._badge_cache = (key, out)
        return out

    def _badge_geom(self, x, y):
        """兼容旧调用：给某个点击点算编号圆位置（找不到就用默认斜位）。"""
        for it in self._layout():
            if abs(it["x"] - x) < 0.5 and abs(it["y"] - y) < 0.5:
                return it["bx"], it["by"]
        size = int(self.marker.get("size") or 72)
        return x + size * 0.78, y - size * 0.72

    def _renumber(self):
        for i, c in enumerate(self.clicks):
            c["n"] = i + 1
        self._badge_cache = None

    def reload_image(self, path) -> bool:
        """底图重烘焙后换一张（保留当前缩放/平移，编号缓存作废）。"""
        img = QImage(path)
        if img.isNull():
            return False
        self.base_img = img
        self._badge_cache = None
        self.update()
        return True

    def _add_badge(self, x, y):
        """在点击位置加一个编号点（追加到末尾，编号自动顺延）。"""
        self._push_undo()
        self.clicks.append({"x": float(x), "y": float(y),
                            "n": len(self.clicks) + 1})
        self._sel_badge = len(self.clicks) - 1
        self._renumber()
        self.changed.emit()
        self.badges_changed.emit()
        self.update()

    def _delete_badge(self, i) -> bool:
        """删掉一个编号点，后面的自动往前挪（3、4 变成 2、3）。"""
        if not (0 <= i < len(self.clicks)):
            return False
        self._push_undo()
        self.clicks.pop(i)
        self._renumber()
        self._sel_badge = -1
        self.changed.emit()
        self.badges_changed.emit()
        self.update()
        return True

    def delete_badge_selected(self) -> bool:
        """删掉选中的编号点（功能区按钮用）；没选就删最后一个。"""
        if not self.clicks:
            return False
        i = self._sel_badge if 0 <= self._sel_badge < len(self.clicks) \
            else len(self.clicks) - 1
        return self._delete_badge(i)

    def clear_badges(self) -> bool:
        """一次清光本页的点击编号（确认由调用方做）。"""
        if not self.clicks:
            return False
        self._push_undo()
        self.clicks = []
        self._sel_badge = -1
        self._renumber()
        self.changed.emit()
        self.badges_changed.emit()
        self.update()
        return True

    def _badge_hit(self, x, y):
        """点到哪个编号点（编号圆或点击点本身都算）。"""
        size = float(self._marker_px_size())
        dot_r = max(9.0, size * 0.13) + 4.0
        for i, it in enumerate(self._layout()):
            r = max(float(it["r"]), 10.0 / max(self._scale or 1.0, 0.01)) + 5
            if (x - it["bx"]) ** 2 + (y - it["by"]) ** 2 <= r * r:
                return i
            if (x - it["x"]) ** 2 + (y - it["y"]) ** 2 <= dot_r * dot_r:
                return i
        return -1

    def _draw_btn_tag(self, p: QPainter, x, y, btn, size, badge_xy):
        """点击键名签（右键/中键）：深色圆角 + 白字，与导出 annotate 同款。"""
        from ..core import keycap
        text = keycap.MOUSE_LABELS.get(str(btn)) if str(btn) != "left" else None
        if not text:
            return
        from ..core.annotate import BTN_COLORS
        ink = QColor(BTN_COLORS.get(str(btn), "#262c32"))
        fs = max(13.0, size * 0.30)
        f = QFont("Microsoft YaHei")
        f.setPixelSize(int(fs))
        f.setBold(True)
        p.setFont(f)
        fm = QFontMetrics(f)
        tw = fm.horizontalAdvance(text)
        pw = tw + fs * 0.84
        ph = fs + fs * 0.60
        below = badge_xy is not None and badge_xy[1] < y - size * 0.2
        ty = y + size * 0.42 if below else y - size * 0.42 - ph
        tx = x - pw / 2.0
        rect = QRectF(tx, ty, pw, ph)
        p.setPen(QPen(QColor(255, 255, 255, 205),
                      1.2 / max(self._scale or 1.0, 0.01)))
        p.setBrush(ink)
        p.drawRoundedRect(rect, fs * 0.34, fs * 0.34)
        p.setPen(QColor(255, 255, 255, 242))
        p.drawText(rect, Qt.AlignCenter, text)

    def _draw_badges(self, p: QPainter):
        if not self.clicks:
            return
        p.setRenderHint(QPainter.Antialiasing, True)
        from ..core.annotate import BTN_COLORS
        base = self.marker.get("color") or "#e74c3c"
        size = float(self._marker_px_size())
        inv = 1.0 / max(self._scale or 1.0, 0.01)
        lw = max(1.6, size * 0.055) * inv
        for i, it in enumerate(self._layout()):
            x, y = float(it["x"]), float(it["y"])
            bx, by = float(it["bx"]), float(it["by"])
            r = max(9.0, float(it["r"]) - 4.0)
            btn = (self.clicks[i].get("btn") or "left") \
                if i < len(self.clicks) else "left"
            col = QColor(BTN_COLORS.get(btn, base))   # 中/右键各用专属色
            if self.show_badges:
                # 键名签（右键/中键）：和导出同一套观感
                self._draw_btn_tag(p, x, y, btn, size, (bx, by))
                # 底图没烘焙过标识（粘贴的图 / 纯画布页）：这里补画出来。
                # 和导出保持一致：**每一次点击**都画「点 + 引线」，不是只有被推开的才画。
                dr = max(4.0, size * 0.13)
                if math.hypot(bx - x, by - y) > dr * 1.8:
                    p.setBrush(Qt.NoBrush)
                    p.setPen(QPen(QColor(col.red(), col.green(), col.blue(), 165), lw))
                    p.drawLine(QPointF(x, y), QPointF(bx, by))
                p.setPen(QPen(QColor(255, 255, 255, 235), 2 * inv))
                p.setBrush(col)
                p.drawEllipse(QPointF(x, y), dr, dr)
                p.drawEllipse(QPointF(bx, by), r, r)
                f = QFont("Microsoft YaHei")
                f.setPixelSize(max(8, int(r * 1.45)))
                f.setBold(True)
                p.setFont(f)
                p.setPen(QColor("#ffffff"))
                p.drawText(QRectF(bx - r, by - r, r * 2, r * 2),
                           Qt.AlignCenter, str(it["n"]))
            if i == self._sel_badge:
                # 选中：绿色虚线环（底图已烘焙时也能一眼看出选了哪个）
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor("#2eae6a"), 1.8 * inv, Qt.DashLine))
                p.drawEllipse(QPointF(bx, by), r + 4 * inv, r + 4 * inv)
                dr = max(7.0, size * 0.13) + 4 * inv
                p.drawEllipse(QPointF(x, y), dr, dr)
        p.setBrush(Qt.NoBrush)

    def _draw_selection(self, p: QPainter, a, primary=True):
        b = self._bounds(a)
        hs = 7.0 / max(self._scale, 0.01)
        p.setPen(QPen(QColor("#2eae6a"), 1.5 / max(self._scale, 0.01), Qt.DashLine))
        p.setBrush(Qt.NoBrush)
        p.drawRect(b)
        if not primary:
            return                      # 多选时只有主对象显示控制点
        p.setBrush(QColor("#ffffff"))
        p.setPen(QPen(QColor("#2eae6a"), 1.2 / max(self._scale, 0.01)))
        if a.get("type") in LINE_TYPES:
            for name in ("p0", "p1"):
                c = QPointF(*a[name])
                p.drawRect(QRectF(c.x() - hs, c.y() - hs, hs * 2, hs * 2))
        else:
            for pt in (b.topLeft(), b.topRight(), b.bottomLeft(), b.bottomRight()):
                p.drawRect(QRectF(pt.x() - hs, pt.y() - hs, hs * 2, hs * 2))

    def _draw_ann(self, p: QPainter, a):
        t = a.get("type")
        color = QColor(a.get("color", DEFAULT_COLOR))
        w = max(1, int(a.get("width", 4)))
        pen = QPen(color, w)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)

        if t in BOX_TYPES:
            if "box" in a:
                x, y, bw, bh = a["box"]
                box = QRectF(x, y, bw, bh)
            else:
                box = QRectF(QPointF(*a.get("p0", [0, 0])),
                             QPointF(*a.get("p1", [0, 0]))).normalized()
        # 填充色：有 fill 就先铺一层（可选透明度）
        fill_qc = None
        if t in ("rect", "ellipse") and a.get("fill"):
            fill_qc = QColor(a["fill"])
            fill_qc.setAlpha(int(a.get("fill_alpha", 110)))
        if fill_qc is not None:
            p.setBrush(fill_qc)
        if t == "rect":
            p.drawRect(box)
        elif t == "ellipse":
            p.drawEllipse(box)
        elif t == "tbox":
            self._draw_tbox(p, a, box)
        p.setBrush(Qt.NoBrush)
        if t == "line":
            p.drawLine(QPointF(*a.get("p0", [0, 0])), QPointF(*a.get("p1", [0, 0])))
        elif t == "arrow":
            p0, p1 = a.get("p0", [0, 0]), a.get("p1", [0, 0])
            dx, dy = p1[0] - p0[0], p1[1] - p0[1]
            length = math.hypot(dx, dy) or 1.0
            ux, uy = dx / length, dy / length
            head = max(16.0, w * 4.5)
            half = max(9.0, w * 2.8)
            bx, by = p1[0] - ux * head, p1[1] - uy * head
            p.drawLine(QPointF(*p0), QPointF(bx, by))
            p.setBrush(color)
            p.drawPolygon(QPolygonF([
                QPointF(p1[0], p1[1]),
                QPointF(bx - uy * half, by + ux * half),
                QPointF(bx + uy * half, by - ux * half),
            ]))
            p.setBrush(Qt.NoBrush)
        elif t == "text":
            f = QFont("Microsoft YaHei")
            f.setPixelSize(int(a.get("size", 32)))
            f.setBold(bool(a.get("bold", True)))
            p.setFont(f)
            p.setPen(QPen(color))
            p.drawText(QRectF(a.get("x", 0), a.get("y", 0), 100000, 100000),
                       Qt.AlignLeft | Qt.AlignTop | Qt.TextDontClip,
                       a.get("text", ""))
        elif t == "mosaic":
            if box.width() < 2 or box.height() < 2:
                return
            block = max(4, int(a.get("block", 14)))
            sw, sh = max(1, int(box.width() // block)), max(1, int(box.height() // block))
            crop = self.base_img.copy(int(box.x()), int(box.y()),
                                      int(box.width()), int(box.height()))
            small = crop.scaled(QSize(sw, sh), Qt.IgnoreAspectRatio, Qt.FastTransformation)
            # 马赛克要的是"方块"，这里必须关掉平滑，否则又糊回去了
            p.setRenderHint(QPainter.SmoothPixmapTransform, False)
            p.drawImage(box, small)
            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        elif t == "image":
            qi = self._asset(a.get("src", ""))
            if not qi.isNull() and box.width() > 2:
                p.drawImage(box, qi)
        elif t == "path":
            pts = a.get("points") or []
            if len(pts) >= 2:
                poly = QPolygonF([QPointF(x, y) for x, y in pts])
                p.setBrush(Qt.NoBrush)
                p.drawPolyline(poly)
            elif len(pts) == 1:
                p.setBrush(color)
                p.drawEllipse(QPointF(pts[0][0], pts[0][1]), w / 2.0, w / 2.0)
                p.setBrush(Qt.NoBrush)
        elif t == "number":
            cx, cy = a.get("x", 0), a.get("y", 0)
            r = float(a.get("size", 46)) / 2.0
            # 白色外圈 + 主题色实心 + 白字，和录制时自动打的编号同一套视觉
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 235))
            p.drawEllipse(QPointF(cx, cy), r + 2.5, r + 2.5)
            p.setBrush(color)
            p.drawEllipse(QPointF(cx, cy), r, r)
            f = QFont("Microsoft YaHei")
            f.setPixelSize(max(10, int(r * 1.28)))
            f.setBold(True)
            p.setFont(f)
            p.setPen(QPen(QColor("#ffffff")))
            txt = str(a.get("n", 1))
            fm = QFontMetrics(f)
            tw = fm.horizontalAdvance(txt)
            th = fm.ascent()
            p.drawText(QPointF(cx - tw / 2.0, cy + th / 2.0 - fm.descent() / 2.0), txt)
            p.setBrush(Qt.NoBrush)

    # ---------- 工具 ----------
    def set_tool(self, name):
        if self._editor is not None:
            self._end_text(True)      # 切工具时把正在输入的文字落下来
        changed = (name != self.tool)
        self.tool = name
        self._sel_badge = -1
        if name != "pointer":
            self._sels = []
            self._sel = None
            self._mode = None
            self.setCursor(Qt.CrossCursor)
        else:
            self.setCursor(Qt.ArrowCursor)
        self.update()
        if changed:
            self.tool_changed.emit(name)

    def _back_to_pointer(self, msg=""):
        """画完一个对象后回到指针状态（新对象保持选中，可直接调整）。"""
        if self.tool != "pointer":
            self.set_tool("pointer")
        if msg:
            self.tool_changed.emit("pointer")

    def apply_color_to_selection(self, qcolor) -> int:
        """把描边色应用到选中对象（无选中返回 0）。"""
        if not self._sels:
            return 0
        self._push_undo()
        n = 0
        for i in self._sels:
            if 0 <= i < len(self.anns):
                self.anns[i]["color"] = qcolor.name()
                n += 1
        if n:
            self.changed.emit()
            self.update()
        return n

    def apply_text_size_to_selection(self, size) -> int:
        """改选中「文字 / 文本框」的字号（拖工具条字号时用）。"""
        if not self._sels:
            return 0
        targets = [i for i in self._sels
                   if 0 <= i < len(self.anns)
                   and self.anns[i].get("type") in ("text", "tbox")]
        if not targets:
            return 0
        self._push_undo()
        for i in targets:
            self.anns[i]["size"] = max(8, int(size))
        self.changed.emit()
        self.update()
        return len(targets)

    def apply_fill_to_selection(self, qcolor) -> int:
        """把填充色应用到选中的矩形/椭圆（支持给原本无填充的图形补上填充）。"""
        if not self._sels:
            return 0
        self._push_undo()
        n = 0
        for i in self._sels:
            if not (0 <= i < len(self.anns)):
                continue
            a = self.anns[i]
            if a.get("type") not in ("rect", "ellipse"):
                continue
            a["fill"] = qcolor.name()
            a.setdefault("fill_alpha", int(self.fill_alpha))
            n += 1
        if n:
            self.changed.emit()
            self.update()
        return n

    def apply_fill_alpha_to_selection(self, alpha: int) -> int:
        """改选中图形的填充透明度（0-255）。"""
        if not self._sels:
            return 0
        n = 0
        for i in self._sels:
            if 0 <= i < len(self.anns) and self.anns[i].get("fill"):
                self.anns[i]["fill_alpha"] = int(alpha)
                n += 1
        if n:
            self.changed.emit()
            self.update()
        return n

    def _push_undo(self):
        # 编号点（点击编号）也进撤销栈：加/删/拖动都能 Ctrl+Z 退回来
        self._undo.append({"anns": [dict(x) for x in self.anns],
                           "clicks": [dict(c) for c in self.clicks]})
        if len(self._undo) > 60:
            self._undo.pop(0)

    def undo(self):
        if not self._undo:
            return
        snap = self._undo.pop()
        before = [dict(c) for c in self.clicks]
        if isinstance(snap, dict):
            self.anns = snap.get("anns") or []
            self.clicks = snap.get("clicks") or []
            self._renumber()
            self._sel_badge = -1
        else:                      # 兼容旧格式（只有标注列表）
            self.anns = snap
        self._sel = None
        self._sels = []
        self._mode = None
        self.changed.emit()
        self.update()
        if self.clicks != before:
            self.badges_changed.emit()      # 撤销把编号也退回来了 → 底图要重画

    def clear_all(self):
        if not self.anns:
            return
        self._push_undo()
        self.anns = []
        self._sel = None
        self._sels = []
        self.changed.emit()
        self.update()

    def delete_selected(self):
        """删除选中对象（支持多选，从后往前删不影响下标）。"""
        if not self._sels:
            return
        self._push_undo()
        for i in sorted(self._sels, reverse=True):
            if 0 <= i < len(self.anns):
                self.anns.pop(i)
        self._sel = None
        self._sels = []
        self._mode = None
        self.changed.emit()
        self.update()

    # ---------- 就地文字输入 ----------
    def _begin_text(self, x, y, edit_idx=None):
        """在点击位置直接弹出输入框（不弹对话框）。

        edit_idx 不为 None 时是**改已有的那条文字**：输入框预填原文、
        用原字号，提交后原地改掉它（清空则删掉这条）。
        """
        self._end_text(True)
        s = self._scale or 1.0
        a = None
        if edit_idx is not None and 0 <= edit_idx < len(self.anns):
            if self.anns[edit_idx].get("type") in ("text", "tbox"):
                a = self.anns[edit_idx]
        is_tbox = bool(a is not None and a.get("type") == "tbox")

        if a is not None:
            if is_tbox:
                st = self._tbox_style(a)
                x, y = float(a["box"][0]), float(a["box"][1])
                size = max(10, int(st.get("size", self.font_size)))
                color = st.get("color") or self.color.name()
            else:
                x, y = float(a.get("x", x)), float(a.get("y", y))
                size = max(10, int(a.get("size", self.font_size)))
                color = a.get("color") or self.color.name()
            txt = a.get("text", "")
        else:
            edit_idx = None
            size = int(self.font_size)
            color = self.color.name()
            txt = ""

        ed = _InlineText(self)
        ed.setStyleSheet(
            "QTextEdit{background:#ffffff; border:2px solid #2eae6a;"
            " border-radius:4px; padding:2px 4px; color:%s;}"
            % color)
        f = QFont("Microsoft YaHei")
        f.setPixelSize(max(10, int(size * s)))
        f.setBold(True)
        ed.setFont(f)
        ed.setPlaceholderText("输入文字…（Ctrl+Enter 或点别处完成，Esc 取消）")
        ed.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        ed.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        if txt:
            ed.setPlainText(txt)          # 预填原文，光标停在末尾接着改
            ed.moveCursor(QTextCursor.End)
        if is_tbox:
            # 输入框就摆在框里、宽度一致，折行位置和成品图对得上
            bx, by, bw, bh = a["box"]
            ed.setGeometry(int(self._off.x() + bx * s), int(self._off.y() + by * s),
                           max(60, int(bw * s)), max(36, int(bh * s)))
        else:
            # 宽度尽量贴合文字本身，改一行短字时不会糊一大片白框
            fm = QFontMetrics(f)
            tw = fm.boundingRect(QRect(0, 0, 100000, 100000),
                                 int(Qt.AlignLeft | Qt.AlignTop),
                                 txt or "输入文字…").width()
            w = int(min(max(200, self.width() - 24), max(180, tw + 40)))
            h = max(int(size * s) + 22, 46)
            ed.setGeometry(int(self._off.x() + x * s) - 4,
                           int(self._off.y() + y * s) - 3, w, h)
        ed.done.connect(self._end_text)
        ed.show()
        ed.setFocus()
        self._editor = ed
        self._ed_xy = (x, y)
        self._ed_idx = edit_idx

    def _end_text(self, ok=True):
        ed, self._editor = self._editor, None
        if ed is None:
            return
        txt = ed.toPlainText().strip()
        ed.hide()
        ed.deleteLater()
        xy, self._ed_xy = self._ed_xy, None
        idx, self._ed_idx = self._ed_idx, None
        self.setFocus()

        # ---- 改已有文字 / 文本框：原地替换（清空 = 删掉这条）----
        if idx is not None and 0 <= idx < len(self.anns) and \
                self.anns[idx].get("type") in ("text", "tbox"):
            is_box = self.anns[idx].get("type") == "tbox"
            if not ok:
                # 取消：刚建的空文本框留着也没用，直接撤掉
                if is_box and not (self.anns[idx].get("text") or "").strip():
                    self.anns.pop(idx)
                    self._set_selection([])
                    self.changed.emit()
                self.update()
                return
            self._push_undo()
            if txt:
                self.anns[idx]["text"] = txt
                self._set_selection([idx])
            elif is_box:
                self.anns[idx]["text"] = ""      # 文本框留空框，方便以后填
                self._set_selection([idx])
            else:
                self.anns.pop(idx)
                self._set_selection([])
            self.changed.emit()
            self.update()
            return

        if ok and txt and xy is not None:
            self._push_undo()
            self.anns.append({"type": "text", "x": xy[0], "y": xy[1], "text": txt,
                              "color": self.color.name(),
                              "size": int(self.font_size), "bold": True})
            self._set_selection([len(self.anns) - 1])
            self.changed.emit()
        self.update()

    def _edit_selected_text(self):
        """F2 / 回车：改选中的那条文字（没选中文字就不管）。"""
        if len(self._sels) == 1 and 0 <= self._sels[0] < len(self.anns):
            a = self.anns[self._sels[0]]
            if a.get("type") in ("text", "tbox"):
                self._begin_text(float(a.get("x", 0)), float(a.get("y", 0)),
                                 edit_idx=self._sels[0])
                self.update()
                return True
        return False

    # ---------- 交互 ----------
    def mousePressEvent(self, e):
        if e.button() == Qt.RightButton:
            # 右键：取消正在画的对象 / 结束文字输入，回到指针
            self._draft = None
            self._band = None
            if self._editor is not None:
                self._end_text(True)
            self._back_to_pointer()
            self.update()
            return
        if e.button() != Qt.LeftButton:
            return
        x, y = self._to_img(e.position())
        pos = QPointF(x, y)
        mods = e.modifiers()

        if self.tool == "pointer":
            bi = self._badge_hit(x, y)
            if bi >= 0:
                # 点中编号：选中它（Delete 删除）+ 可以按住拖动改位置
                self._sel_badge = bi
                self._set_selection([])
                self._badge_drag = bi
                self._badge_pushed = False
                # 记的是「点击点」的位置（不是编号圆的位置）：拖起来才不会跳
                self._badge_from = (self.clicks[bi]["x"], self.clicks[bi]["y"])
                self._drag_start = (x, y)
                self._mode = "badge"
                self.update()
                return
            self._sel_badge = -1
            idx, (kind, name) = self._hit(pos)
            if idx is None:
                # 空白处按下：开始框选（Ctrl/Shift 时叠加到已有选择）
                if not (mods & (Qt.ControlModifier | Qt.ShiftModifier)):
                    self._set_selection([])
                self._band = [x, y, x, y]
                self._band_add = bool(mods & (Qt.ControlModifier | Qt.ShiftModifier))
                self._mode = None
                self.update()
                return
            if mods & Qt.ControlModifier:
                self._toggle_selection(idx)     # Ctrl 点选：加减单个对象
                self.update()
                return
            if idx not in self._sels:
                self._set_selection([idx])
            self._sel = idx if len(self._sels) <= 1 else None
            self._push_undo()
            self._orig = copy.deepcopy(self.anns[idx])
            self._orig_list = {i: copy.deepcopy(self.anns[i]) for i in self._sels}
            self._drag_start = (x, y)
            if len(self._sels) > 1:
                self._mode, self._handle = "move", None   # 多选只整体移动
            elif kind == "corner":
                self._mode, self._handle = "resize", name
            elif kind == "end":
                self._mode, self._handle = "endpoint", name
            else:
                self._mode, self._handle = "move", None
            self.update()
            return

        if self.tool == "badge":
            # 「编号点」工具：点一下就在这里加一个点进编号
            self._add_badge(x, y)
            return
        if self.tool == "tbox":
            # 拖出一个文本框（只点一下则给一个默认大小的框），松手就进编辑
            self._draft = {"type": "tbox", "p0": [x, y], "p1": [x, y]}
            self.update()
            return
        if self.tool == "text":
            # 点在已有文字/文本框上 = 改那条（不另叠一条新的）；空白处 = 新建
            idx, _h = self._hit(pos)
            if idx is not None and self.anns[idx].get("type") in ("text", "tbox"):
                self._set_selection([idx])
                self._begin_text(x, y, edit_idx=idx)
                self.update()
                return
            self._begin_text(x, y)      # 就地输入，不再弹对话框
            return
        if self.tool == "image":
            path, _ = QFileDialog.getOpenFileName(
                self, "插入图片", "",
                "图片 (*.png *.jpg *.jpeg *.bmp *.gif *.webp)")
            if path:
                self._insert_image(path, x, y)
            return
        if self.tool == "number":
            # 每点一次落一个序号，自动 +1（不需要拖拽；序号保持连续放置）
            self._push_undo()
            self.anns.append({"type": "number", "x": x, "y": y,
                              "n": self.next_number(),
                              "color": self.color.name(),
                              "size": int(self.badge_size)})
            self._set_selection([len(self.anns) - 1])
            self.changed.emit()
            self.update()
            return
        if self.tool == "path":
            # 手绘：按下开始收集点，移动时不断追加
            self._start = (x, y)
            self._path_pts = [[x, y]]
            self._draft = {"type": "path", "points": self._path_pts,
                           "color": self.color.name(),
                           "width": int(self.line_width)}
            self.update()
            return

        ann_type = FILL_TOOL_MAP.get(self.tool, self.tool)
        self._start = (x, y)
        self._draft = {
            "type": ann_type, "p0": [x, y], "p1": [x, y],
            "color": self.color.name(), "width": int(self.line_width),
            "block": 14,
        }
        if self.tool in FILL_TOOL_MAP:
            self._draft["fill"] = self.fill_color.name()
            self._draft["fill_alpha"] = int(self.fill_alpha)
        self.update()

    def mouseMoveEvent(self, e):
        x, y = self._to_img(e.position())
        if self._band is not None:
            self._band[2], self._band[3] = x, y
            self.update()
            return
        if self._draft:
            if self._draft.get("type") == "path":
                pts = self._draft.setdefault("points", [])
                lx, ly = (pts[-1] if pts else (x, y))
                if abs(x - lx) >= 2 or abs(y - ly) >= 2:   # 抽稀，避免点太密
                    pts.append([x, y])
            else:
                self._draft["p1"] = [x, y]
            self.update()
            return
        if self.tool == "pointer" and self._mode:
            self._drag_object(x, y)
            self.update()
            return
        if self.tool == "text" and self._editor is None:
            # 鼠标停在已有文字上时换成工字光标：提示"这里是能改的文字"
            idx, _h = self._hit(QPointF(x, y))
            over = idx is not None and self.anns[idx].get("type") == "text"
            want = Qt.IBeamCursor if over else Qt.CrossCursor
            if self.cursor().shape() != want:
                self.setCursor(want)

    @staticmethod
    def _moved_copy(o, dx, dy):
        """对象副本整体平移 (dx, dy)。"""
        a = copy.deepcopy(o)
        t = a.get("type")
        if t in BOX_TYPES and "box" in a:
            bx, by, bw, bh = a["box"]
            a["box"] = [bx + dx, by + dy, bw, bh]
        elif t in LINE_TYPES:
            a["p0"] = [a["p0"][0] + dx, a["p0"][1] + dy]
            a["p1"] = [a["p1"][0] + dx, a["p1"][1] + dy]
        elif t in ("text", "number"):
            a["x"] = a.get("x", 0) + dx
            a["y"] = a.get("y", 0) + dy
        elif t == "path":
            a["points"] = [[px + dx, py + dy] for px, py in (a.get("points") or [])]
        return a

    def _drag_object(self, x, y):
        if self._mode is None or self._drag_start is None:
            return
        sx, sy = self._drag_start
        dx, dy = x - sx, y - sy

        # ---- 拖动编号点（指针工具下按住编号圆/圆点）----
        if self._mode == "badge":
            i = self._badge_drag
            if not (0 <= i < len(self.clicks)) or self._badge_from is None:
                return
            if abs(dx) < 1.5 and abs(dy) < 1.5:
                return                  # 只是点了一下，别压撤销栈
            if not self._badge_pushed:
                self._push_undo()
                self._badge_pushed = True
            ox, oy = self._badge_from
            iw = self.base_img.width() or 1920
            ih = self.base_img.height() or 1080
            self.clicks[i]["x"] = min(max(0.0, ox + dx), float(iw))
            self.clicks[i]["y"] = min(max(0.0, oy + dy), float(ih))
            self.changed.emit()
            return

        # ---- 整体移动（单选 / 多选都走这里）----
        if self._mode == "move":
            for i, o in (self._orig_list or {}).items():
                if 0 <= i < len(self.anns):
                    self.anns[i] = self._moved_copy(o, dx, dy)
            self.changed.emit()
            return

        if self._sel is None or not (0 <= self._sel < len(self.anns)):
            return
        a = self.anns[self._sel]
        o = self._orig
        t = a.get("type")
        if self._mode == "resize" and t in BOX_TYPES and "box" in o:
            ox, oy, ow, oh = o["box"]
            ax, ay = {"br": (ox, oy), "tl": (ox + ow, oy + oh),
                      "tr": (ox, oy + oh), "bl": (ox + ow, oy)}[self._handle]
            w = max(_MIN_SIZE, abs(x - ax))
            h = max(_MIN_SIZE, abs(y - ay))
            nx = ax if x >= ax else ax - w
            ny = ay if y >= ay else ay - h
            a["box"] = [nx, ny, w, h]
        elif self._mode == "resize" and t == "text":
            ob = self._bounds(o)
            ox, oy = o.get("x", 0), o.get("y", 0)
            ax, ay = {"br": (ox, oy), "tl": (ox + ob.width(), oy + ob.height()),
                      "tr": (ox, oy + ob.height()), "bl": (ox + ob.width(), oy)}[self._handle]
            w = max(_MIN_SIZE, abs(x - ax))
            h = max(_MIN_SIZE, abs(y - ay))
            nx = ax if x >= ax else ax - w
            ny = ay if y >= ay else ay - h
            scale = min(w / max(ob.width(), 1), h / max(ob.height(), 1))
            a["size"] = max(10, int(o.get("size", 32) * scale))
            a["x"], a["y"] = nx, ny
        elif self._mode == "endpoint" and t in LINE_TYPES:
            a[self._handle] = [x, y]
        elif self._mode == "resize" and t == "path":
            ob = self._bounds(o)
            pts = o.get("points") or []
            if pts and ob.width() > 1 and ob.height() > 1:
                fx = max(0.05, abs(x - ob.x()) / max(ob.width(), 1))
                fy = max(0.05, abs(y - ob.y()) / max(ob.height(), 1))
                ox, oy = ob.x(), ob.y()
                a["points"] = [[ox + (px - ox) * fx, oy + (py - oy) * fy]
                               for px, py in pts]
        elif self._mode == "resize" and t == "number":
            dist = math.hypot(x - o.get("x", 0), y - o.get("y", 0))
            a["size"] = max(16, min(220, int(dist * 2)))
        self.changed.emit()

    def mouseDoubleClickEvent(self, e):
        """双击文字 = 就地改文字（指针工具下最顺手的方式）。"""
        if e.button() != Qt.LeftButton:
            super().mouseDoubleClickEvent(e)
            return
        x, y = self._to_img(e.position())
        idx, _h = self._hit(QPointF(x, y))
        if idx is not None and self.anns[idx].get("type") in ("text", "tbox"):
            self._mode = None
            self._orig = None
            self._orig_list = None
            self._band = None
            self._set_selection([idx])
            self._begin_text(x, y, edit_idx=idx)
            self.update()
            return
        super().mouseDoubleClickEvent(e)

    def mouseReleaseEvent(self, e):
        if self._draft:
            d = self._draft
            self._draft = None
            if d.get("type") == "path":
                pts = d.get("points") or []
                self._path_pts = None
                if len(pts) < 2:
                    self.update()
                    return
                # 一笔太短（只是点了一下）就不落对象
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                if max(xs) - min(xs) < 3 and max(ys) - min(ys) < 3:
                    self.update()
                    return
                self._push_undo()
                self.anns.append(d)
                self._set_selection([len(self.anns) - 1])
                self.changed.emit()
                self.update()
                return
            x0, y0 = d["p0"]
            x1, y1 = d["p1"]
            if d.get("type") == "tbox":
                # 拖出多大就多大；只点一下给 320×160 的默认框
                if abs(x1 - x0) < 40 or abs(y1 - y0) < 28:
                    x1, y1 = x0 + 320.0, y0 + 160.0
                bx, by = min(x0, x1), min(y0, y1)
                bw, bh = abs(x1 - x0), abs(y1 - y0)
                iw = self.base_img.width() or 1920
                ih = self.base_img.height() or 1080
                bw = min(bw, iw - bx)
                bh = min(bh, ih - by)
                self._push_undo()
                self.anns.append({"type": "tbox",
                                  "box": [bx, by, max(60.0, bw), max(30.0, bh)],
                                  "text": ""})
                idx = len(self.anns) - 1
                self._set_selection([idx])
                self.changed.emit()
                self._begin_text(bx, by, edit_idx=idx)   # 建完直接打字
                self.update()
                return
            if abs(x1 - x0) < 3 and abs(y1 - y0) < 3:
                self.update()
                return
            if d["type"] in ("rect", "ellipse", "mosaic"):
                d["box"] = [min(x0, x1), min(y0, y1), abs(x1 - x0), abs(y1 - y0)]
            self._push_undo()
            self.anns.append(d)
            self._set_selection([len(self.anns) - 1])
            self.changed.emit()
            self.update()
            return
        if self._band is not None:
            # ---- 框选结束：与选框相交的对象全部选中 ----
            x0, y0, x1, y1 = self._band
            self._band = None
            band = QRectF(QPointF(x0, y0), QPointF(x1, y1)).normalized()
            if band.width() < 3 and band.height() < 3:
                self.update()          # 只是点了一下空白：保持原选择
                return
            picked = [i for i, a in enumerate(self.anns)
                      if self._bounds(a).intersects(band)]
            if self._band_add:
                picked = list(set(self._sels) | set(picked))
            self._set_selection(picked)
            self.update()
            return
        if self._mode:
            dragged_badge = (self._mode == "badge" and self._badge_pushed)
            self._mode = None
            self._orig = None
            self._orig_list = None
            self._badge_drag = -1
            self._badge_from = None
            self._badge_pushed = False
            self.changed.emit()
            if dragged_badge:
                self.badges_changed.emit()      # 拖完才重烘焙，拖动过程不写盘
            self.update()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            # 选中编号点时删编号（后面的自动重排），否则删标注对象
            if self._sel_badge >= 0:
                self._delete_badge(self._sel_badge)
            else:
                self.delete_selected()
        elif e.key() == Qt.Key_Escape:
            # Esc：先取消正在画的对象 / 取消选中，并把工具切回「指针」
            if self._editor is not None:
                self._end_text(False)
            if self._draft:
                self._draft = None
            self._sel = None
            self._sels = []
            self._sel_badge = -1
            self._mode = None
            if self.tool != "pointer":
                self.set_tool("pointer")
            self.update()
        elif e.modifiers() & Qt.ControlModifier and e.key() == Qt.Key_A:
            if self.tool == "pointer":
                self.select_all()
                self.update()
        elif e.modifiers() & Qt.ControlModifier and e.key() == Qt.Key_Z:
            self.undo()
        elif e.modifiers() & Qt.ControlModifier and e.key() == Qt.Key_V:
            # 粘贴剪贴板里的图（截图、复制的图片都能用）→ 作为图片标注放在画布中央
            if not self._paste_clipboard():
                super().keyPressEvent(e)
        elif e.key() in (Qt.Key_F2, Qt.Key_Return, Qt.Key_Enter):
            # F2 / 回车：改选中的文字；没选中文字就交给默认处理
            if not self._edit_selected_text():
                super().keyPressEvent(e)
        else:
            super().keyPressEvent(e)

    def _paste_clipboard(self):
        """Ctrl+V：剪贴板里的图贴成图片标注（放在画布中央，可拖动缩放）。

        文字粘贴交给文本框自己处理（那是 QTextEdit，原生支持），这里只认图。
        """
        cb = QApplication.clipboard()
        if cb is None:
            return False
        try:
            qi = cb.image()
            if qi is None or qi.isNull():
                md = cb.mimeData()
                for u in (md.urls() if md is not None else []):
                    p = u.toLocalFile()
                    if p and os.path.isfile(p) and p.lower().endswith(
                            (".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif")):
                        qi = QImage(p)
                        break
            if qi is None or qi.isNull():
                return False
            os.makedirs(self.assets_dir, exist_ok=True)
            name = "%d_paste.png" % int(time.time() * 1000)
            dst = os.path.join(self.assets_dir, name)
            if not qi.save(dst, "PNG"):
                QMessageBox.warning(self, "粘贴失败", "图片存不下来。")
                return False
            self._insert_image(dst, self.base_img.width() / 2.0,
                               self.base_img.height() / 2.0)
            return True
        except Exception as exc:
            QMessageBox.warning(self, "粘贴失败", str(exc))
            return False

    def _insert_image(self, path, x, y):
        try:
            os.makedirs(self.assets_dir, exist_ok=True)
            base = os.path.basename(path)
            name = "%d_%s" % (int(time.time()), base)
            dst = os.path.join(self.assets_dir, name)
            shutil.copy2(path, dst)
            qi = QImage(dst)
            if qi.isNull():
                QMessageBox.warning(self, "插入失败", "这个图片无法读取。")
                return
            max_w = self.base_img.width() * 0.4
            w = min(qi.width(), max_w)
            h = w * qi.height() / max(1, qi.width())
            self._push_undo()
            self.anns.append({
                "type": "image", "src": name,
                "box": [x - w / 2, y - h / 2, w, h],
            })
            self._set_selection([len(self.anns) - 1])
            self.changed.emit()
            self.update()
        except Exception as exc:
            QMessageBox.warning(self, "插入失败", str(exc))


class AnnotationWindow(QMainWindow):
    """独立标注窗口（保留备用；编辑器内已内嵌画布）。"""

    saved = Signal(object)

    def __init__(self, guide, step, on_saved=None):
        super().__init__()
        self.guide = guide
        self.step = step
        self.on_saved = on_saved
        self.setWindowTitle("标注图片 — 步骤 %d" % step.idx)
        self.resize(1180, 800)

        self.canvas = AnnotationCanvas(guide.image_path(step), step.annotations,
                                       guide.assets_dir)
        self.setCentralWidget(self.canvas)

        tb = QToolBar("工具")
        tb.setMovable(False)
        self.addToolBar(tb)
        for key, label in TOOLS:
            b = QPushButton(label)
            b.setCheckable(True)
            b.setChecked(key == "pointer")
            b.clicked.connect(lambda _c=False, k=key: self.canvas.set_tool(k))
            tb.addWidget(b)

        tb.addWidget(QLabel(" 线宽 "))
        self.sp_width = QSpinBox()
        self.sp_width.setRange(1, 24)
        self.sp_width.setValue(4)
        self.sp_width.valueChanged.connect(lambda v: setattr(self.canvas, "line_width", int(v)))
        tb.addWidget(self.sp_width)
        tb.addWidget(QLabel(" 字号 "))
        self.sp_font = QSpinBox()
        self.sp_font.setRange(10, 96)
        self.sp_font.setValue(32)
        self.sp_font.valueChanged.connect(lambda v: setattr(self.canvas, "font_size", int(v)))
        tb.addWidget(self.sp_font)

        act_save = QAction("保存标注", self)
        act_save.triggered.connect(self._save)
        tb.addAction(act_save)
        self.statusBar().showMessage("选择工具后在图上拖拽；指针工具可选中对象移动/缩放/删除。")

    def _save(self):
        self.step.annotations = [dict(a) for a in self.canvas.anns]
        self.guide.save()
        self.statusBar().showMessage("标注已保存（共 %d 个）" % len(self.step.annotations))
        if self.on_saved:
            self.on_saved(self.step)
