# -*- coding: utf-8 -*-
"""剪辑页（P3）：时间线 + 自动剪辑提案 + 边播边跳过被剪段。

设计取舍
--------
**为什么不用"拼接式"时间线**：OpenScreen 的标尺上，剪掉的地方是"洞"——
位置还在、只是不播。洞的好处是剪一刀不用移动后面的镜头和字幕。这里的时间线
就把洞画成一整块斜纹红区，用户一眼能看出"这里被剪了多长"，而不是"内容变短了"。

**预览为什么能边播边跳过**：`QMediaPlayer.positionChanged` 里发现播放头落进
洞里就 seek 到洞尾。这样不用先渲染就能看剪辑效果，和 OpenScreen "预览与导出
同一条渲染路径"的目标一致（我们是"同一条 EDL"，预览只是近似，导出才是准的）。

**为什么导出放在线程里**：一条 5 分钟的录屏要编码几十秒，卡住 UI 会让用户以为
程序死了。渲染是纯计算（`render_edit.render` 不碰 Qt），丢进 QThread 最省事。

**AI 剪辑为什么只给"提案"不给"自动执行"**：`ai_edit.dry_run()` 在文档副本上
跑，结果跟当前文档 diff 出一行行变更，用户点「采用」才替换文档。模型再听话也
会误判，直接改用户的时间线是不可接受的（而且没法跟"我以为它会剪那里"解释）。
"""
import os
import tempfile

from PySide6.QtCore import Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter, QPen, \
    QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog,
                               QDialogButtonBox, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QMessageBox, QPushButton, QMenu,
                               QSplitter, QStackedLayout, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from ..core import ai, ai_edit, autocut, cliplib, cliptrack, edits as E, \
    media, render_edit
from . import icons, pixmap_util, theme


# 时间线配色（深色底，因为要画彩色区块；浅色底上红/绿都发灰）
TL_BG = "#20242b"
TL_KEEP = "#2eae6a"
TL_CUT = "#d94b4b"
TL_SPEED = "#3c8cdc"
TL_ZOOM = "#8e44ad"
TL_RULER = "#8b94a3"

PAD = 10          # 时间线左右留白（像素）
H_RULER = 18      # 顶部刻度带高度


class TimelineWidget(QWidget):
    """源时间轴：画洞、画变速、画镜头、拖选区加刀。"""

    seekRequested = Signal(float)      # 源时间（秒）
    cutRequested = Signal(float, float)  # 加一刀：start, end
    cutRemoveRequested = Signal(float)   # 删覆盖这一点的刀
    speedAddRequested = Signal(float)    # 右键：在这附近变速…（给对话框带默认起点）
    speedRemoveRequested = Signal(float)  # 右键：撤掉覆盖这一点的变速
    zoomAddRequested = Signal(float)      # 右键：在这里加镜头
    zoomRemoveRequested = Signal(float)   # 右键：撤掉覆盖这一点的镜头

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(96)
        self.setMouseTracking(True)
        self.ed = E.Edits(0.0)
        self.pos = 0.0
        self._sel = None            # (t0, t1) 拖动中的选区
        self._drag_from = None

    # ---------------- 数据 ----------------
    def set_edits(self, ed: E.Edits):
        self.ed = ed or E.Edits(0.0)
        self.update()

    def set_position(self, t):
        self.pos = max(0.0, float(t))
        self.update()

    # ---------------- 坐标换算 ----------------
    def _w(self):
        return max(1, self.width() - PAD * 2)

    def x_of(self, t):
        d = self.ed.duration or 1.0
        return PAD + self._w() * max(0.0, min(1.0, t / d))

    def t_of(self, x):
        d = self.ed.duration
        if d <= 0:
            return 0.0
        return max(0.0, min(d, (x - PAD) / float(self._w()) * d))

    # ---------------- 绘制 ----------------
    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor(TL_BG))

        d = self.ed.duration
        if d <= 0:
            p.setPen(QColor(TL_RULER))
            p.drawText(self.rect(), Qt.AlignCenter, "选中一条录屏后在这里剪辑")
            return

        y0, y1 = H_RULER + 4, h - 12
        # 1) 保留段：整条先铺绿，再把洞盖成红
        p.fillRect(PAD, y0, int(self.x_of(d)) - PAD, y1 - y0, QColor(TL_KEEP))
        for c in self.ed.cuts:
            x0, x1 = self.x_of(c.start), self.x_of(c.end)
            p.fillRect(int(x0), y0, max(1, int(x1 - x0)), y1 - y0,
                       QColor(TL_CUT))
            self._hatch(p, x0, y0, x1, y1)
        # 2) 变速：蓝色半透明带 + 倍率文字
        for s in self.ed.speeds:
            x0, x1 = self.x_of(s.start), self.x_of(s.end)
            p.fillRect(int(x0), y0, max(1, int(x1 - x0)), 14,
                       QColor(TL_SPEED))
            p.setPen(QColor("#eaf2ff"))
            p.setFont(QFont("Segoe UI", 7))
            p.drawText(int(x0) + 2, y0 + 11, "%.2g×" % s.factor)
        # 3) 镜头：顶部紫色小三角
        # 镜头时间是**源时间**，跟刻度/剪刀/变速同一根时钟，所以直接 x_of；
        # 早先套了一层 source_of()（成片→源），有洞时会把镜头画到错位置。
        for z in self.ed.zooms:
            x0, x1 = self.x_of(z.start), self.x_of(z.end)
            p.fillRect(int(x0), y1 - 6, max(2, int(x1 - x0)), 6,
                       QColor(TL_ZOOM))
        # 4) 刻度：按总长自动选步长
        step = self._step(d)
        p.setPen(QPen(QColor(TL_RULER), 1))
        p.setFont(QFont("Segoe UI", 7))
        t = 0.0
        while t <= d + 1e-6:
            x = int(self.x_of(t))
            p.drawLine(x, H_RULER, x, y0 - 1)
            p.drawText(x + 2, H_RULER - 4, _tick_label(t, step))
            t += step
        # 5) 拖动选区
        if self._sel:
            a, b = self._sel
            x0, x1 = int(self.x_of(min(a, b))), int(self.x_of(max(a, b)))
            p.fillRect(x0, y0, max(1, x1 - x0), y1 - y0,
                       QColor(255, 255, 255, 46))
            p.setPen(QPen(QColor("#ffffff"), 1, Qt.DashLine))
            p.drawRect(x0, y0, max(1, x1 - x0), y1 - y0)
        # 6) 播放头
        x = int(self.x_of(self.pos))
        p.setPen(QPen(QColor("#ffffff"), 2))
        p.drawLine(x, H_RULER - 6, x, y1)

    def _hatch(self, p, x0, y0, x1, y1):
        """剪掉的地方画斜纹：一眼区分"空"和"坏"。"""
        p.save()
        p.setClipRect(int(x0), int(y0), max(1, int(x1 - x0)), int(y1 - y0))
        p.setPen(QPen(QColor(255, 255, 255, 46), 1))
        step = 8
        x = int(x0) - int(y1 - y0)
        while x < int(x1) + int(y1 - y0):
            p.drawLine(x, int(y1), x + int(y1 - y0), int(y0))
            x += step
        p.restore()

    @staticmethod
    def _step(d):
        for s in (0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600):
            if d / s <= 12:
                return s
        return 900

    # ---------------- 交互 ----------------
    def mousePressEvent(self, e):
        if self.ed.duration <= 0:
            return
        t = self.t_of(e.position().x())
        if e.button() == Qt.LeftButton:
            self._drag_from = t
            self._sel = None
            self.seekRequested.emit(t)
            self.set_position(t)
        elif e.button() == Qt.RightButton:
            self._context_menu(e.position().toPoint(), t)

    def _context_menu(self, pos, t):
        """右键菜单：原来只有"撤刀"，现在把变速/镜头的增删都收进来。

        菜单项按"这一秒上有什么"动态出现 —— 列一堆灰菜单项只会让人找不到
        能用的那个。
        """
        m = QMenu(self)
        m.addAction("在这里加镜头（1.8×）",
                    lambda: self.zoomAddRequested.emit(t))
        m.addAction("这一段变速…", lambda: self.speedAddRequested.emit(t))
        m.addSeparator()
        has = False
        if any(c.start <= t <= c.end for c in self.ed.cuts):
            m.addAction("撤掉这里的刀",
                        lambda: self.cutRemoveRequested.emit(t))
            has = True
        if any(s.start <= t <= s.end for s in self.ed.speeds):
            m.addAction("撤掉这里的变速",
                        lambda: self.speedRemoveRequested.emit(t))
            has = True
        if any(z.start <= t <= z.end for z in self.ed.zooms):
            m.addAction("撤掉这里的镜头",
                        lambda: self.zoomRemoveRequested.emit(t))
            has = True
        if not has:
            empty = m.addAction("（这里没有可撤销的剪辑）")
            empty.setEnabled(False)
        m.exec(self.mapToGlobal(pos))

    def mouseMoveEvent(self, e):
        if self._drag_from is None:
            return
        t = self.t_of(e.position().x())
        if abs(t - self._drag_from) * 60 > 3:      # 拖过 3 帧才算选区
            self._sel = (self._drag_from, t)
            self.update()

    def mouseReleaseEvent(self, e):
        if self._drag_from is None:
            return
        sel, self._sel, start = self._sel, None, self._drag_from
        self._drag_from = None
        if sel and abs(sel[0] - sel[1]) >= 0.15:
            self.cutRequested.emit(min(sel), max(sel))
        elif sel:
            self.seekRequested.emit(start)
        self.update()

    def mouseDoubleClickEvent(self, e):
        """双击：有刀就撤掉这一刀，没刀就在双击处剪 1 秒。"""
        if self.ed.duration <= 0:
            return
        t = self.t_of(e.position().x())
        for c in self.ed.cuts:
            if c.start <= t <= c.end:
                self.cutRemoveRequested.emit(t)
                return
        self.cutRequested.emit(max(0.0, t - 0.5),
                               min(self.ed.duration, t + 0.5))


def _tick_label(t, step):
    if step >= 60:
        return "%d:%02d" % (int(t) // 60, int(t) % 60)
    return "%.0f" % t if abs(t - round(t)) < 0.01 else "%.1f" % t


class _RenderWorker(QThread):
    done = Signal(dict)

    def __init__(self, src, dst, ed, parent=None):
        super().__init__(parent)
        self.src, self.dst, self.ed = src, dst, ed

    def run(self):
        try:
            res = render_edit.render(self.src, self.dst, self.ed)
        except Exception as ex:                  # 线程里绝不能抛出去
            res = {"ok": False, "msg": str(ex)}
        self.done.emit(res)


class _AiWorker(QThread):
    """跑一轮 AI 提案。模型调用是阻塞的（几秒到几十秒），必须离开 UI 线程。"""

    done = Signal(object)      # (rows, res)

    def __init__(self, page, text, parent=None):
        super().__init__(parent)
        self.page, self.text = page, text

    def run(self):
        try:
            rows, res = self.page.ai_plan(self.text)
        except Exception as ex:                  # 线程里绝不能抛出去
            rows, res = [], {"ok": False, "say": "AI 剪辑出错：%s" % ex}
        self.done.emit((rows, res))


class _SpeedDialog(QDialog):
    """手动变速的小对话框：区间 + 倍率。给默认值，用户多半只点确定。"""

    def __init__(self, parent, dur, start=0.0, end=2.0, factor=2.0):
        super().__init__(parent)
        self.setWindowTitle("变速")
        self.setMinimumWidth(300)
        form = QFormLayout(self)
        self.sp_a = QDoubleSpinBox()
        self.sp_b = QDoubleSpinBox()
        for sp in (self.sp_a, self.sp_b):
            sp.setRange(0.0, max(0.1, dur))
            sp.setDecimals(2)
            sp.setSuffix(" 秒")
        self.sp_a.setValue(start)
        self.sp_b.setValue(min(end, dur))
        form.addRow("起点", self.sp_a)
        form.addRow("终点", self.sp_b)
        self.sp_f = QDoubleSpinBox()
        self.sp_f.setRange(0.25, 4.0)
        self.sp_f.setSingleStep(0.25)
        self.sp_f.setDecimals(2)
        self.sp_f.setSuffix("×")
        self.sp_f.setValue(factor)
        form.addRow("倍率（>1 快放，<1 慢放）", self.sp_f)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def values(self):
        a, b = sorted((self.sp_a.value(), self.sp_b.value()))
        return a, min(b, self.sp_b.maximum()), self.sp_f.value()


class _ZoomDialog(QDialog):
    """手动镜头的小对话框：区间 + 倍数 + 中心点（画面比例 0~1）。"""

    def __init__(self, parent, dur, start=0.0, end=1.5, scale=1.8,
                 cx=0.5, cy=0.5):
        super().__init__(parent)
        self.setWindowTitle("加镜头")
        self.setMinimumWidth(300)
        form = QFormLayout(self)
        self.sp_a = QDoubleSpinBox()
        self.sp_b = QDoubleSpinBox()
        for sp in (self.sp_a, self.sp_b):
            sp.setRange(0.0, max(0.1, dur))
            sp.setDecimals(2)
            sp.setSuffix(" 秒")
        self.sp_a.setValue(start)
        self.sp_b.setValue(min(end, dur))
        form.addRow("起点", self.sp_a)
        form.addRow("终点", self.sp_b)
        self.sp_s = QDoubleSpinBox()
        self.sp_s.setRange(1.1, 3.0)
        self.sp_s.setSingleStep(0.1)
        self.sp_s.setDecimals(2)
        self.sp_s.setSuffix("×")
        self.sp_s.setValue(scale)
        form.addRow("放大倍数（1.2~2.0 比较自然）", self.sp_s)
        self.sp_cx = QDoubleSpinBox()
        self.sp_cy = QDoubleSpinBox()
        for sp in (self.sp_cx, self.sp_cy):
            sp.setRange(0.0, 1.0)
            sp.setSingleStep(0.05)
            sp.setDecimals(2)
        self.sp_cx.setValue(cx)
        self.sp_cy.setValue(cy)
        form.addRow("中心 X（0 左 ~ 1 右）", self.sp_cx)
        form.addRow("中心 Y（0 上 ~ 1 下）", self.sp_cy)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def values(self):
        a, b = sorted((self.sp_a.value(), self.sp_b.value()))
        return (a, min(b, self.sp_b.maximum()), self.sp_cx.value(),
                self.sp_cy.value(), self.sp_s.value())


def diff_edits(before, after):
    """列出 `after` 相对 `before` 改了什么：[(kind, start, end, text)]。

    为什么不让 AI 自己报"我改了什么"：模型对自己刚做的事记不准（尤其多轮之后），
    而两份文档都在手上，diff 出来的才是真的。用 `id` 配对 —— 这是 `Edits` 里
    唯一稳定的身份，位置会被 normalize 挪动，不能用来配对。
    """
    rows = []

    def by_id(items):
        return {x.id: x for x in items}

    bc, ac = by_id(before.cuts), by_id(after.cuts)
    for k, c in ac.items():
        if k not in bc:
            why = "（%s）" % c.reason if c.reason else ""
            rows.append(("cut+", c.start, c.end,
                         "剪掉 %.2f–%.2f%s" % (c.start, c.end, why)))
    for k, c in bc.items():
        if k not in ac:
            rows.append(("cut-", c.start, c.end,
                         "撤销这一刀 %.2f–%.2f" % (c.start, c.end)))

    bs, as_ = by_id(before.speeds), by_id(after.speeds)
    for k, s in as_.items():
        old = bs.get(k)
        if old is None:
            rows.append(("speed+", s.start, s.end,
                         "%.2f–%.2f 变速 %.2g×" % (s.start, s.end, s.factor)))
        elif abs(old.factor - s.factor) > 1e-6:
            rows.append(("speed~", s.start, s.end,
                         "%.2f–%.2f 倍率改成 %.2g×"
                         % (s.start, s.end, s.factor)))
    for k, s in bs.items():
        if k not in as_:
            rows.append(("speed-", s.start, s.end,
                         "撤销变速 %.2f–%.2f" % (s.start, s.end)))

    bz, az = by_id(before.zooms), by_id(after.zooms)
    for k, z in az.items():
        old = bz.get(k)
        if old is None:
            rows.append(("zoom+", z.start, z.end,
                         "%.2f–%.2f 加镜头 %.2g×" % (z.start, z.end, z.scale)))
        elif abs(old.scale - z.scale) > 1e-6:
            rows.append(("zoom~", z.start, z.end,
                         "%.2f–%.2f 镜头改成 %.2g×"
                         % (z.start, z.end, z.scale)))
    for k, z in bz.items():
        if k not in az:
            rows.append(("zoom-", z.start, z.end,
                         "撤掉 %.2f–%.2f 的镜头" % (z.start, z.end)))

    rows.sort(key=lambda r: (r[1], r[2], r[0]))
    return rows


class EditPage(QWidget):
    """一整个剪辑工作区：预览 + 提案 + 时间线 + 导出。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.clip_path = ""
        self.clip_id = ""            # 素材库关联的片段 id（找不到就空）
        self.ed = E.Edits(0.0)
        self.track = None
        self.props = []
        self._worker = None
        self._seeking = False
        self._out_path = ""          # 最近一次导出的成片（供"打开文件夹"）
        self._modal_export = True    # 手动导出才弹窗；一键成片只更新状态行
        self._undo = []              # to_dict 快照栈（撤销）
        self._redo = []
        self.setFocusPolicy(Qt.StrongFocus)   # 收键盘快捷键（空格/方向键/Ctrl+Z）
        # AI 提案状态：_ai_doc 是"如果采用会变成的文档"，_ai_base 是提提案时
        # 文档长什么样（用来发现"AI 出结果前用户又改了东西"）
        self.ai_ask = None           # 注入用：测试传假模型，生产留 None 走 ai.chat
        self._ai_doc = None
        self._ai_base = None
        self._ai_rows = []
        self._ai_worker = None
        self._build()

    # ---------------- UI ----------------
    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 12)
        lay.setSpacing(10)

        # 工具条
        bar = QHBoxLayout()
        self.lb_title = QLabel("剪辑")
        self.lb_title.setStyleSheet("font-size:15px;font-weight:600;")
        bar.addWidget(self.lb_title)
        bar.addStretch(1)
        # 录屏资源下拉框：剪辑页跟素材库（cliplib）自动关联。
        # 用户不想在文件对话框里翻目录——录完的片子就在库里，下拉直接挑。
        bar.addWidget(QLabel("录屏资源"))
        self.cb_clip = QComboBox()
        self.cb_clip.setFixedWidth(230)
        self.cb_clip.setToolTip("素材库里的录屏片段（新的在前）；"
                                "进剪辑页会自动选中最新一条")
        self.cb_clip.currentIndexChanged.connect(self._on_clip_combo)
        bar.addWidget(self.cb_clip)
        self.b_open = QPushButton("打开录屏…")
        self.b_open.clicked.connect(self._pick_file)
        bar.addWidget(self.b_open)
        self.b_auto = QPushButton("自动分析")
        self.b_auto.clicked.connect(self.analyze)
        self.b_auto.setEnabled(False)
        bar.addWidget(self.b_auto)
        self.b_apply = QPushButton("应用选中")
        self.b_apply.clicked.connect(self.apply_selected)
        self.b_apply.setEnabled(False)
        bar.addWidget(self.b_apply)
        self.b_undo = QPushButton("撤销全部自动剪辑")
        self.b_undo.clicked.connect(self.clear_auto)
        bar.addWidget(self.b_undo)
        self.b_export = QPushButton("导出成片…")
        self.b_export.clicked.connect(self.export)
        self.b_export.setEnabled(False)
        bar.addWidget(self.b_export)
        self.b_open_out = QPushButton("打开文件夹")
        self.b_open_out.setToolTip("打开成片所在目录（一键成片之后最常用的下一步）")
        self.b_open_out.clicked.connect(self.open_out_dir)
        self.b_open_out.setVisible(False)
        bar.addWidget(self.b_open_out)
        lay.addLayout(bar)

        # 基础剪辑工具行：撤销/重做 + 手动变速/镜头 + 跳转。
        # 都走"改文档前先 _push_undo"，所以 Ctrl+Z 对每一步都管用。
        erow = QHBoxLayout()
        self.b_undo = QPushButton(" 撤销")
        self.b_undo.setIcon(icons.icon("undo"))
        self.b_undo.setToolTip("撤销上一步剪辑（Ctrl+Z）")
        self.b_undo.clicked.connect(self.undo)
        self.b_undo.setEnabled(False)
        erow.addWidget(self.b_undo)
        self.b_redo = QPushButton(" 重做")
        self.b_redo.setIcon(icons.icon("restart_alt"))
        self.b_redo.setToolTip("重做（Ctrl+Y / Ctrl+Shift+Z）")
        self.b_redo.clicked.connect(self.redo)
        self.b_redo.setEnabled(False)
        erow.addWidget(self.b_redo)
        erow.addSpacing(12)
        self.b_speed = QPushButton(" 变速…")
        self.b_speed.setIcon(icons.icon("horizontal_rule"))
        self.b_speed.setToolTip("给一段区间设倍率（快放压缩冗长段，慢放强调瞬间）")
        self.b_speed.clicked.connect(self.show_speed_dialog)
        self.b_speed.setEnabled(False)
        erow.addWidget(self.b_speed)
        self.b_zoom = QPushButton(" 加镜头…")
        self.b_zoom.setIcon(icons.icon("zoom_in"))
        self.b_zoom.setToolTip("放大一段区间（默认从播放头开始 1.5 秒、1.8×）")
        self.b_zoom.clicked.connect(self.show_zoom_dialog)
        self.b_zoom.setEnabled(False)
        erow.addWidget(self.b_zoom)
        erow.addSpacing(12)
        erow.addWidget(QLabel("跳到"))
        self.sp_seek = QDoubleSpinBox()
        self.sp_seek.setDecimals(2)
        self.sp_seek.setSuffix(" 秒")
        self.sp_seek.setFixedWidth(96)
        self.sp_seek.setToolTip("回车跳到指定时间；左右方向键 ±1 秒（加 Shift ±0.1 秒）")
        self.sp_seek.editingFinished.connect(
            lambda: self.seek(self.sp_seek.value()))
        erow.addWidget(self.sp_seek)
        erow.addStretch(1)
        lay.addLayout(erow)

        # AI 剪辑（P5）：一句话 → 提案 → 采用/放弃。
        # 引擎在 `ai_edit`，这里只负责收一句人话、把 diff 摆出来、等用户点头。
        arow = QHBoxLayout()
        self.ai_in = QLineEdit()
        self.ai_in.setPlaceholderText(
            "用一句话说怎么剪：去掉开头的等待 / 滚动那段快放两倍 / 最后一步放大一点")
        self.ai_in.returnPressed.connect(self._run_ai)
        arow.addWidget(self.ai_in, 1)
        self.b_ai = QPushButton("AI 剪辑")
        self.b_ai.setToolTip("让 AI 看这条录屏，先给方案；你点「采用」才生效")
        self.b_ai.clicked.connect(self._run_ai)
        self.b_ai.setEnabled(False)
        arow.addWidget(self.b_ai)
        self.b_ai_apply = QPushButton("采用")
        self.b_ai_apply.clicked.connect(self._ai_apply)
        self.b_ai_apply.setVisible(False)
        arow.addWidget(self.b_ai_apply)
        self.b_ai_drop = QPushButton("放弃")
        self.b_ai_drop.clicked.connect(self._ai_drop)
        self.b_ai_drop.setVisible(False)
        arow.addWidget(self.b_ai_drop)
        lay.addLayout(arow)

        self.lb_ai = QLabel("")
        self.lb_ai.setWordWrap(True)
        self.lb_ai.setStyleSheet("color:%s;font-size:12px;" % theme.MUTED)
        lay.addWidget(self.lb_ai)

        # 预览。视频层之上盖一层"海报"（首帧抽帧）：QMediaPlayer 停着不渲染
        # 画面，刚载入时预览区是一片黑——用户第一反应是"坏了/没画面"。
        # 有海报就能立刻看到这条录屏拍的是什么，真正播放时再切回视频层。
        self.video = QVideoWidget()
        self.video.setMinimumHeight(220)
        self.video.setStyleSheet("background:#111418;")
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.video)
        self.player.positionChanged.connect(self._on_pos)
        self.player.playbackStateChanged.connect(self._on_play_state)
        self.poster = QLabel()
        self.poster.setAlignment(Qt.AlignCenter)
        self.poster.setStyleSheet("background:#0b0f0d; border-radius:9px;")
        stage_in = QWidget()
        self.stage = QStackedLayout(stage_in)
        self.stage.setContentsMargins(0, 0, 0, 0)
        self.stage.addWidget(self.video)      # 0 真画面
        self.stage.addWidget(self.poster)     # 1 海报
        self.stage.setCurrentIndex(0)
        self.lb_time = QLabel("00:00 / 00:00")
        self.lb_time.setStyleSheet("color:%s;" % theme.MUTED)
        prow = QHBoxLayout()
        self.b_play = QPushButton("播放")
        self.b_play.clicked.connect(self.toggle_play)
        self.b_play.setEnabled(False)
        prow.addWidget(self.b_play)
        prow.addWidget(self.lb_time)
        prow.addStretch(1)
        pcol = QVBoxLayout()
        pcol.addWidget(stage_in, 1)
        pcol.addLayout(prow)

        # 提案表
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["", "时间", "类型", "为什么建议剪"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 30)
        hh.setSectionResizeMode(1, QHeaderView.Fixed)
        self.table.setColumnWidth(1, 108)
        hh.setSectionResizeMode(2, QHeaderView.Fixed)
        self.table.setColumnWidth(2, 76)
        hh.setSectionResizeMode(3, QHeaderView.Stretch)
        self.lb_sum = QLabel("还没有打开录屏")
        self.lb_sum.setStyleSheet("color:%s;" % theme.MUTED)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(QLabel("自动剪辑建议（勾选后点「应用选中」）"))
        rl.addWidget(self.table, 1)
        rl.addWidget(self.lb_sum)

        split = QSplitter(Qt.Horizontal)
        lw = QWidget()
        lw.setLayout(pcol)
        split.addWidget(lw)
        split.addWidget(right)
        split.setSizes([520, 420])
        lay.addWidget(split, 1)

        # 时间线
        self.timeline = TimelineWidget()
        self.timeline.seekRequested.connect(self.seek)
        self.timeline.cutRequested.connect(self._add_cut)
        self.timeline.cutRemoveRequested.connect(self._remove_cut_at)
        self.timeline.speedAddRequested.connect(self.show_speed_dialog)
        self.timeline.speedRemoveRequested.connect(self._remove_speed_at)
        self.timeline.zoomAddRequested.connect(self.show_zoom_dialog)
        self.timeline.zoomRemoveRequested.connect(self._remove_zoom_at)
        lay.addWidget(self.timeline)

        self.lb_hint = QLabel(
            "时间线：单击定位 · 拖出选区＝剪掉 · 双击＝剪 1 秒 / 撤刀 · "
            "右键＝菜单（加镜头 / 变速 / 撤销）｜ "
            "键盘：空格播放 · ←→ ±1 秒（Shift ±0.1）· Ctrl+Z 撤销 · Ctrl+Y 重做")
        self.lb_hint.setStyleSheet("color:%s;font-size:12px;" % theme.MUTED)
        lay.addWidget(self.lb_hint)

    # ---------------- 载入 ----------------
    def load_clip(self, path):
        """打开一条录屏：读时长、读事件侧车、重置剪辑。

        同时尝试跟素材库关联（`cliplib.find_by_file` 按文件名反查）：关联上
        的片子会出现在「录屏资源」下拉框里并被选中，海报也能复用素材库封面。
        """
        if not path or not os.path.isfile(path):
            self.lb_sum.setText("文件不存在：%s" % path)
            return False
        self.clip_path = path
        rec = cliplib.find_by_file(path)          # 素材库关联（查不到也不拦）
        self.clip_id = rec["id"] if rec else ""
        info = media.probe_video(path)
        dur = float(info.get("seconds") or 0)
        self.ed = E.Edits(dur)
        self.track = cliptrack.load(path)
        self.props = []
        self.table.setRowCount(0)
        self.timeline.set_edits(self.ed)
        self.timeline.set_position(0)
        self.lb_title.setText("剪辑 · %s" % os.path.basename(path))
        self.player.setSource(QUrl.fromLocalFile(path))
        self.refresh_library_combo()      # 下拉框先有内容才能选中这条
        self._sync_clip_combo()
        self._show_poster(rec)
        for b in (self.b_auto, self.b_export, self.b_ai,
                  self.b_speed, self.b_zoom):
            b.setEnabled(dur > 0)
        self.b_apply.setEnabled(False)
        self._undo.clear()
        self._redo.clear()
        self._sync_undo_buttons()
        self.sp_seek.setRange(0.0, max(0.1, dur))
        self._ai_reset()
        self.ai_in.clear()
        if not ai.is_ready():
            # 不把按钮做成死的：点下去要能告诉用户"去哪配 Key"，而不是没反应
            self.lb_ai.setText("AI 剪辑还没配 Key（%s）—— 设置页 → AI 助手"
                               % ai.ready_reason())
        self._update_sum()
        return True

    def _pick_file(self):
        p, _ = QFileDialog.getOpenFileName(self, "选择录屏", "",
                                           "视频 (*.mp4 *.mov *.mkv *.webm)")
        if p:
            self.load_clip(p)

    # ---------------- 与素材库自动关联 ----------------
    def refresh_library_combo(self):
        """把素材库里的片段灌进「录屏资源」下拉框（新的在前）。

        只刷列表，不动当前选中的剪辑文档——用户正在剪的东西绝不能被一次
        刷新清掉。库空时给一条占位项让下拉框不至于是个空壳。
        """
        clips = cliplib.list_clips()
        self.cb_clip.blockSignals(True)
        self.cb_clip.clear()
        self.cb_clip.addItem("（%d 段录屏）" % len(clips) if clips
                             else "（素材库还没有录屏）", "")
        for rec in clips:
            label = "%s · %s" % (rec.get("title") or "未命名片段",
                                 os.path.basename(rec.get("path") or ""))
            self.cb_clip.addItem(label, rec["id"])
        self.cb_clip.blockSignals(False)
        return clips

    def _sync_clip_combo(self):
        """当前载入的文件若是库里的片段，下拉框选中它（无则停在占位行）。"""
        self.cb_clip.blockSignals(True)
        idx = self.cb_clip.findData(self.clip_id) if self.clip_id else -1
        self.cb_clip.setCurrentIndex(idx if idx >= 0 else 0)
        self.cb_clip.blockSignals(False)

    def _on_clip_combo(self, idx):
        """下拉框选中一条 → 直接载入。占位行（data 为空）不触发。"""
        cid = self.cb_clip.itemData(idx)
        if not cid:
            return
        rec = cliplib.get(str(cid))
        if rec and rec.get("path"):
            self.load_clip(rec["path"])

    def auto_associate(self):
        """进剪辑页时的自动关联：没载入任何东西就自动打开库里最新的一条。

        幂等设计——已有载入且文件还在 → 只刷下拉框（不打断正在剪的文档）；
        已载入但文件被外部删了 → 清掉残状态并自动补上最新一条。测试直接调
        这个方法，showEvent 只是生产环境的一个入口。
        """
        clips = self.refresh_library_combo()
        gone = self.clip_path and not os.path.isfile(self.clip_path)
        if gone:
            self.clip_path = ""
            self.clip_id = ""
        if self.clip_path:                       # 已有：只补下拉框选中态
            self._sync_clip_combo()
            return self.clip_path
        if clips:
            rec = clips[0]                       # list_clips 新的在前
            if rec.get("path") and os.path.isfile(rec["path"]):
                self.load_clip(rec["path"])
                return self.clip_path
        return ""

    def _show_poster(self, rec=None):
        """在预览区显示一帧画面（播放之前不至于一片黑）。

        素材库关联过的片子优先复用它的封面（多半已经抽好了，零开销）；
        没有关联就抽首帧到临时文件——抽帧失败就静默留在视频层，不报错。
        """
        path = ""
        if rec and rec.get("poster"):
            cand = cliplib.poster_of(rec)
            if cand and os.path.isfile(cand):
                path = cand
        if not path and self.clip_path:
            tmp = os.path.join(tempfile.gettempdir(), "stepguide_edit_poster.png")
            if media.extract_frame(self.clip_path, tmp, at=0.1, width=960):
                path = tmp
        pm = QPixmap(path) if path else QPixmap()
        if pm.isNull():
            return
        w = max(320, self.poster.width() or self.video.width() or 640)
        h = max(180, self.poster.height() or self.video.height() or 360)
        self.poster.setPixmap(pixmap_util.scaled(
            pm, w, h, self.devicePixelRatioF()))
        self.stage.setCurrentIndex(1)

    def showEvent(self, e):
        super().showEvent(e)
        self.auto_associate()

    def _on_play_state(self, st):
        """播放开始就切到真画面；停止回 0 点时把海报再盖回来。"""
        if st == QMediaPlayer.PlayingState:
            self.stage.setCurrentIndex(0)
        elif st == QMediaPlayer.StoppedState:
            self.stage.setCurrentIndex(1)

    # ---------------- 分析 / 应用 ----------------
    def _events(self):
        """录制事件（点击时刻/坐标）。有侧车才有，没有就是空表。"""
        if not self.track:
            return []
        return cliptrack.to_events(self.track,
                                   window_of=cliptrack.window_lookup(self.track))

    def analyze(self):
        if not self.clip_path:
            return []
        wav = ""
        cand = os.path.splitext(self.clip_path)[0] + "_voice.wav"
        if os.path.isfile(cand):
            wav = cand
        self.props = autocut.analyze(events=self._events(), wav_path=wav,
                                     duration=self.ed.duration)
        self._fill_table()
        self.b_apply.setEnabled(bool(self.props))
        if not self.props:
            self.lb_sum.setText("没找到可剪的地方（这条录屏可能没有事件数据）")
        return self.props

    def _fill_table(self):
        self.table.setRowCount(len(self.props))
        for i, p in enumerate(self.props):
            cb = QCheckBox()
            cb.setChecked(True)
            holder = QWidget()
            hl = QHBoxLayout(holder)
            hl.setContentsMargins(6, 0, 0, 0)
            hl.addWidget(cb)
            self.table.setCellWidget(i, 0, holder)
            self.table.setItem(i, 1, QTableWidgetItem(
                "%.2f–%.2f" % (p.start, p.end)))
            self.table.setItem(i, 2, QTableWidgetItem(_kind_label(p.kind)))
            self.table.setItem(i, 3, QTableWidgetItem(p.reason))
        self._update_sum()

    def apply_selected(self):
        picked = []
        for i, p in enumerate(self.props):
            holder = self.table.cellWidget(i, 0)
            cb = holder.findChild(QCheckBox) if holder else None
            if cb is None or cb.isChecked():
                picked.append(p)
        if not picked:
            self.lb_sum.setText("一条都没勾选")
            return
        self._push_undo()
        self.ed, used = autocut.apply(self.ed, picked)
        self.timeline.set_edits(self.ed)
        # 应用完把"剪成什么样"直接写在同一行：用户点完最想知道的就是这个，
        # 不要让他再去表里数刀数。
        self.lb_sum.setText("已应用 %d 条建议 ｜ %s" % (len(used), self.ed.summary()))

    def clear_auto(self):
        self._push_undo()
        self.ed.clear_cuts(origin="auto")
        self.ed.normalize()
        self.timeline.set_edits(self.ed)
        self._update_sum()

    def _update_sum(self):
        if self.ed.duration <= 0:
            return
        self.lb_sum.setText(
            "%s ｜ 共 %d 刀、%d 段变速、%d 个镜头"
            % (self.ed.summary(), len(self.ed.cuts), len(self.ed.speeds),
               len(self.ed.zooms)))

    # ---------------- AI 剪辑（P5）----------------
    def ai_plan(self, text, ask=None):
        """跑一轮 AI 提案，返回 (rows, res)。**不改 self.ed**。

        worker 线程和测试都走这一个入口：能同步调用才好测，UI 那条路只是
        把它丢进 QThread。
        """
        text = (text or "").strip()
        if not text:
            return [], {"ok": False, "say": "先说一句你想怎么剪"}
        if not self.clip_path or self.ed.duration <= 0:
            return [], {"ok": False, "say": "先打开一条录屏"}
        ask = ask or self.ai_ask or (lambda m: ai.chat(m))
        self._ai_base = self.ed.to_dict()
        tmp, res, _sess = ai_edit.dry_run(self.ed, events=self._events(),
                                         user_text=text, ask=ask)
        rows = diff_edits(self.ed, tmp) if tmp is not None else []
        self._ai_rows = rows
        self._ai_doc = tmp if rows else None
        return rows, res

    def _run_ai(self):
        if self._ai_worker is not None and self._ai_worker.isRunning():
            return
        text = self.ai_in.text().strip()
        if not text:
            self.lb_ai.setText("先说一句你想怎么剪，比如「去掉开头的等待，"
                               "滚动那段快放两倍」")
            return
        if not ai.is_ready():
            self.lb_ai.setText("AI 剪辑还没配 Key（%s）—— 设置页 → AI 助手"
                               % ai.ready_reason())
            return
        self._ai_reset()
        self.b_ai.setEnabled(False)
        self.b_ai.setText("AI 思考中…")
        self.lb_ai.setText("AI 正在看这条录屏，最多 8 轮工具调用…")
        self._ai_worker = _AiWorker(self, text, self)
        self._ai_worker.done.connect(self._on_ai_done)
        self._ai_worker.start()

    def _on_ai_done(self, payload):
        rows, res = payload
        self.b_ai.setEnabled(self.ed.duration > 0)
        self.b_ai.setText("AI 剪辑")
        if not res.get("ok"):
            self.lb_ai.setText("AI 没改成功：%s" % (res.get("say") or "未知原因"))
            self._ai_reset(keep_text=True)
            return
        # 出结果这段时间里用户可能自己剪了两刀：那份建议已经对不上现在的文档，
        # 直接作废比"覆盖掉用户刚做的"安全。
        if self._ai_base is not None and self.ed.to_dict() != self._ai_base:
            self.lb_ai.setText("AI 出结果前你又改了文档，这次建议作废"
                               "（再点一次「AI 剪辑」）")
            self._ai_reset(keep_text=True)
            return
        if not rows:
            self.lb_ai.setText("AI 说：%s（但没改动文档，可能这条录屏没什么可剪的）"
                               % (res.get("say") or "没找到可剪的地方"))
            self._ai_reset(keep_text=True)
            return
        brief = "；".join(r[3] for r in rows[:4])
        if len(rows) > 4:
            brief += "；…等 %d 处" % len(rows)
        self.lb_ai.setText("AI 建议：%s　→ 点「采用」生效" % brief)
        self.lb_ai.setToolTip("\n".join(r[3] for r in rows))
        self.b_ai_apply.setVisible(True)
        self.b_ai_drop.setVisible(True)

    def _ai_apply(self):
        """把 AI 方案整份换成当前文档（先深拷贝，免得后续编辑污染这份方案）。"""
        if self._ai_doc is None:
            return
        self._push_undo()
        self.ed = E.Edits.from_dict(self._ai_doc.to_dict())
        self.timeline.set_edits(self.ed)
        self.lb_ai.setText("已采用 AI 方案：%s" % self.ed.summary())
        self._update_sum()
        self._ai_reset(keep_text=True)

    def _ai_drop(self):
        self.lb_ai.setText("已放弃 AI 建议，文档没动")
        self._ai_reset(keep_text=True)

    def _ai_reset(self, keep_text=False):
        self._ai_doc = None
        self._ai_base = None
        self._ai_rows = []
        self.b_ai_apply.setVisible(False)
        self.b_ai_drop.setVisible(False)
        if not keep_text:
            self.lb_ai.setToolTip("")
            self.lb_ai.setText("")

    # ---------------- 手工剪 ----------------
    def _add_cut(self, a, b):
        self._push_undo()
        self.ed.add_cut(a, b, reason="手动", origin="manual")
        self.timeline.set_edits(self.ed)
        self._update_sum()

    def _remove_cut_at(self, t):
        if not any(c.start <= t <= c.end for c in self.ed.cuts):
            return
        self._push_undo()
        for c in list(self.ed.cuts):
            if c.start <= t <= c.end:
                self.ed.remove_cut(c.id)
        self.ed.normalize()
        self.timeline.set_edits(self.ed)
        self._update_sum()

    def _remove_speed_at(self, t):
        """撤掉覆盖这一点的变速（右键菜单）。"""
        hit = [x for x in self.ed.speeds if x.start <= t <= x.end]
        if not hit:
            return
        self._push_undo()
        self.ed.speeds = [x for x in self.ed.speeds if x not in hit]
        self.ed.normalize()
        self.timeline.set_edits(self.ed)
        self._update_sum()

    def _remove_zoom_at(self, t):
        """撤掉覆盖这一点的镜头（右键菜单）。"""
        hit = [x for x in self.ed.zooms if x.start <= t <= x.end]
        if not hit:
            return
        self._push_undo()
        self.ed.zooms = [x for x in self.ed.zooms if x not in hit]
        self.ed.normalize()
        self.timeline.set_edits(self.ed)
        self._update_sum()

    # ---------------- 撤销 / 重做 ----------------
    UNDO_LIMIT = 60                 # 快照很小（几百字节），60 步足够

    def _push_undo(self):
        """改文档前调用。撤销的是"文档状态"而不是"操作"——快照比对操作
        更可靠（一条提案可能含多刀，撤销就该一次全回来）。"""
        self._undo.append(self.ed.to_dict())
        if len(self._undo) > self.UNDO_LIMIT:
            self._undo.pop(0)
        self._redo.clear()          # 新动作让重做分支作废
        self._sync_undo_buttons()

    def undo(self, checked=False):
        if not self._undo:
            return False
        self._redo.append(self.ed.to_dict())
        self.ed = E.Edits.from_dict(self._undo.pop())
        self._after_doc_swap()
        return True

    def redo(self, checked=False):
        if not self._redo:
            return False
        self._undo.append(self.ed.to_dict())
        self.ed = E.Edits.from_dict(self._redo.pop())
        self._after_doc_swap()
        return True

    def _after_doc_swap(self):
        """撤销/重做之后把界面拉回与新文档一致的状态。"""
        self.timeline.set_edits(self.ed)
        self._sync_undo_buttons()
        self._update_sum()
        # AI 还挂着一份没采用的方案？文档一变它就对不上了，作废最安全
        if self._ai_doc is not None and self.ed.to_dict() != self._ai_base:
            self.lb_ai.setText("文档变了，AI 建议已作废（再点一次「AI 剪辑」）")
            self._ai_reset(keep_text=True)

    def _sync_undo_buttons(self):
        self.b_undo.setEnabled(bool(self._undo))
        self.b_redo.setEnabled(bool(self._redo))

    # ---------------- 手动变速 / 手动镜头 ----------------
    def show_speed_dialog(self, start=None):
        if self.ed.duration <= 0:
            return
        if start is None or isinstance(start, bool) \
                or not isinstance(start, (int, float)):
            start = self.timeline.pos        # 播放头：播放与点击都同步到这里
        start = float(min(max(0.0, start), self.ed.duration))
        end = min(start + 2.0, self.ed.duration)
        dlg = _SpeedDialog(self, self.ed.duration, start, end, factor=2.0)
        if dlg.exec() != QDialog.Accepted:
            return
        a, b, f = dlg.values()
        if b - a < E.MIN_CUT or abs(f - 1.0) < 1e-3:
            self.lb_sum.setText("变速没加：区间太短或倍率是 1.0×（等于没改）")
            return
        self._push_undo()
        self.ed.set_speed(a, b, f, reason="手动变速")
        self.timeline.set_edits(self.ed)
        self._update_sum()

    def show_zoom_dialog(self, start=None):
        if self.ed.duration <= 0:
            return
        if start is None or isinstance(start, bool) \
                or not isinstance(start, (int, float)):
            start = self.timeline.pos        # 同上：以时间线播放头为准
        start = float(min(max(0.0, start), self.ed.duration))
        dlg = _ZoomDialog(self, self.ed.duration, start,
                          min(start + 1.5, self.ed.duration), scale=1.8)
        if dlg.exec() != QDialog.Accepted:
            return
        a, b, cx, cy, sc = dlg.values()
        if b - a < E.MIN_ZOOM:
            self.lb_sum.setText("镜头没加：区间太短（至少 %.1f 秒）" % E.MIN_ZOOM)
            return
        self._push_undo()
        self.ed.add_zoom(a, b, cx=cx, cy=cy, scale=sc, reason="手动镜头")
        self.timeline.set_edits(self.ed)
        self._update_sum()

    # ---------------- 播放（自动跳过剪掉的段）----------------
    def toggle_play(self):
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
            self.b_play.setText("播放")
        else:
            self.player.play()
            self.b_play.setText("暂停")

    def keyPressEvent(self, e):
        """键盘：空格播放/暂停、Ctrl+Z/Y 撤销重做、←→ 快进快退、Home/End。

        放在页面上而不是窗口上：剪辑页获得焦点才生效，不影响其它页面。
        """
        k, m = e.key(), e.modifiers()
        if k == Qt.Key_Space:
            self.toggle_play()
            return
        if m & Qt.ControlModifier and k == Qt.Key_Z:
            self.redo() if m & Qt.ShiftModifier else self.undo()
            return
        if m & Qt.ControlModifier and k == Qt.Key_Y:
            self.redo()
            return
        if k in (Qt.Key_Left, Qt.Key_Right):
            step = 0.1 if m & Qt.ShiftModifier else 1.0
            t = self.timeline.pos            # 与对话框同一基准：时间线播放头
            t += step if k == Qt.Key_Right else -step
            # 夹的是"加完步长"的结果：在 0 处按 ← 应该停在 0，而不是发 -1
            self.seek(max(0.0, min(self.ed.duration, t)))
            return
        if k == Qt.Key_Home:
            self.seek(0.0)
            return
        if k == Qt.Key_End:
            self.seek(self.ed.duration)
            return
        super().keyPressEvent(e)

    def seek(self, t):
        dur = int(self.ed.duration * 1000)
        self.player.setPosition(int(max(0.0, min(self.ed.duration, t)) * 1000))
        self.timeline.set_position(t)
        self.stage.setCurrentIndex(0)       # 海报让位：seek 之后画面就在这
        self.lb_time.setText("%s / %s" % (_mmss(t), _mmss(dur / 1000.0)))
        self.sp_seek.blockSignals(True)     # 程序驱动的赋值别触发回车跳转
        self.sp_seek.setValue(max(0.0, min(self.ed.duration, t)))
        self.sp_seek.blockSignals(False)

    def _on_pos(self, ms):
        t = ms / 1000.0
        self.timeline.set_position(t)
        self.lb_time.setText("%s / %s" % (_mmss(t), _mmss(self.ed.duration)))
        # 落进洞里就跳到洞尾：不渲染也能看到"剪完的效果"
        for c in self.ed.cuts:
            if c.start <= t < c.end - 0.02:
                if not self._seeking:
                    self._seeking = True
                    QTimer.singleShot(0, lambda e=c.end: self._skip_to(e))
                return

    def _skip_to(self, t):
        self.player.setPosition(int(t * 1000))
        self._seeking = False

    # ---------------- 导出 ----------------
    def export(self):
        if not self.clip_path or self.ed.duration <= 0:
            return
        base = os.path.splitext(os.path.basename(self.clip_path))[0]
        dst, _ = QFileDialog.getSaveFileName(
            self, "导出成片", base + "_剪辑.mp4", "视频 (*.mp4)")
        if not dst:
            return
        self._modal_export = True          # 手动导出：完成后弹窗说结果
        self._start_export(dst)

    def _start_export(self, dst, modal=False):
        """真正起导出线程。手动导出和一键成片都走这里，别各写一份。"""
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.information(self, "稍等", "上一次导出还没结束")
            return False
        self._modal_export = modal
        self._out_path = dst
        self.b_export.setEnabled(False)
        self.b_export.setText("导出中…")
        self._worker = _RenderWorker(self.clip_path, dst, self.ed, self)
        self._worker.done.connect(self._on_export_done)
        self._worker.start()
        return True

    def _on_export_done(self, res):
        self.b_export.setEnabled(True)
        self.b_export.setText("导出成片…")
        modal, self._modal_export = getattr(self, "_modal_export", True), False
        if res.get("ok"):
            # warn 现在只代表一种情况：探测不到原片尺寸，镜头没法算裁剪窗口。
            # 能渲染时要明确告诉用户"镜头已经进成片"，否则他看不到差别又以为坏了。
            extra = ""
            if res.get("warn"):
                extra = ("\n\n注意：读不到原视频的画面尺寸，%d 个镜头没有渲染进成片。"
                         % len(self.ed.zooms))
            elif self.ed.zooms:
                extra = "\n\n已把 %d 处镜头（放大）渲染进成片。" % len(self.ed.zooms)
            self.lb_sum.setText("导出完成：%s（%.1f 秒）%s"
                                % (res.get("out", ""), res.get("seconds", 0),
                                   "｜有镜头未渲染" if res.get("warn") else ""))
            self.b_open_out.setVisible(bool(res.get("out")))
            self._out_path = res.get("out") or self._out_path
            if modal:
                QMessageBox.information(
                    self, "导出完成",
                    "已导出：\n%s\n\n时长 %.1f 秒%s"
                    % (res.get("out", ""), res.get("seconds", 0), extra))
        else:
            self.lb_sum.setText("导出失败：%s" % res.get("msg", ""))
            if modal:
                QMessageBox.warning(self, "导出失败", res.get("msg", "未知错误"))

    def open_out_dir(self):
        """打开成片所在文件夹并选中它（一键成片之后用户最常做的下一件事）。"""
        p = getattr(self, "_out_path", "")
        if not p or not os.path.isfile(p):
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(p)))

    # ---------------- 一键成片（P7）----------------
    def one_click(self, path, dst=None):
        """一键成片：载入 → 自动分析 → 采用全部提案 → 导出到同目录。

        只有一步是自动的：用自动剪辑的提案（它们本来就有置信度过滤和安全线）。
        AI 那条路不自动跑 —— 它要花用户的钱，必须用户自己按。

        返回 {"ok","out","props","msg"}；导出是异步的，返回时只是"已开始"。
        """
        if not path or not os.path.isfile(path):
            return {"ok": False, "msg": "找不到这条录屏"}
        if not self.load_clip(path):
            return {"ok": False, "msg": "打不开这条录屏"}
        props = self.analyze() or []
        if props:
            self.apply_selected()
            # 没勾选任何一条时 apply_selected 会提示"一条都没勾选"，
            # 那种情况不该继续导出（否则用户以为剪过，其实原样复制）。
            if not self.ed.cuts and not self.ed.speeds:
                return {"ok": False, "props": len(props),
                        "msg": "自动剪辑没应用成功：%s" % self.lb_sum.text()}
        dst = dst or self._auto_out_path(path)
        self._start_export(dst, modal=False)
        self.lb_sum.setText("一键成片：%s ｜ 导出到 %s"
                            % (self.ed.summary(), os.path.basename(dst)))
        return {"ok": True, "out": dst, "props": len(props),
                "msg": self.lb_sum.text()}

    @staticmethod
    def _auto_out_path(src):
        """成片默认落在原片旁边：`xxx_成片.mp4`，重名就往后编号，绝不覆盖。"""
        stem = os.path.splitext(src)[0]
        p = stem + "_成片.mp4"
        i = 2
        while os.path.exists(p):
            p = "%s_成片%d.mp4" % (stem, i)
            i += 1
        return p

    # ---------------- 供外部嵌入 ----------------
    def open_with(self, path):
        return self.load_clip(path)


def _kind_label(kind):
    return {"silence": "静音", "rapid": "连点", "noop": "无变化",
            "repeat": "重复", "idle": "空转"}.get(kind, kind)


def _mmss(sec):
    s = max(0, int(sec))
    return "%02d:%02d" % (s // 60, s % 60)
