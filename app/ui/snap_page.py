# -*- coding: utf-8 -*-
"""抓拍库页面：与「录屏 / 资料库」平级的截图画廊。

网格缩略图 + 搜索 + 双击查看大图 + 右键（改名 / 复制 / 删除 / 打开文件夹 /
查看 AI 结果）。缩略图直接由原图缩放（截图不像录屏有几百 MB，PNG 都不大）。

试过用 QImageReader.setScaledSize() 做"定量解码"，实测 PNG 插件不认这个设置：
照样全尺寸解码再缩，4K 反而慢到 63ms（原来的 QPixmap 路径 2ms）。所以这里
保留 QPixmap 路径——快的那个才是对的。
"""
import os

from PySide6.QtCore import QSize, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon, QImage, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QFileDialog,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMenu,
                               QMessageBox, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from ..core import snaplib
from . import icons, pixmap_util

THUMB_W, THUMB_H = 220, 132


class SnapViewer(QDialog):
    """大图查看：按窗口缩放显示，Esc / 双击关闭。"""

    def __init__(self, rec, parent=None):
        super().__init__(parent)
        self.setWindowTitle("%s — %d × %d" % (rec.get("title") or "抓拍",
                                              rec.get("w") or 0, rec.get("h") or 0))
        self.resize(1000, 720)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lbl = QLabel()
        lbl.setAlignment(Qt.AlignCenter)
        self._lbl = lbl
        self._src = QPixmap(rec.get("path") or "")
        if self._src.isNull():
            lbl.setText("图片无法显示")
        lay.addWidget(lbl, 1)
        info = QLabel("%s · %s · %s"
                      % (rec.get("title") or "", rec.get("created") or "",
                         snaplib.fmt_size(rec.get("size") or 0)))
        info.setObjectName("Hint")
        info.setAlignment(Qt.AlignCenter)
        lay.addWidget(info)
        self._fit()

    def _fit(self):
        """v2.12：按当前窗口 + DPR 重新做一次 LANCZOS 缩放。

        旧版只在 __init__ 里按固定尺寸算一次，窗口最大化后看到的是被
        Qt 双线性拉伸过的糊图。
        """
        if self._src.isNull():
            return
        w = max(1, self.width() - 24)
        h = max(1, self.height() - 80)
        self._lbl.setPixmap(pixmap_util.scaled(
            self._src, w, h, self.devicePixelRatioF()))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()


class SnapPage(QWidget):
    """抓拍库画廊。"""

    message = Signal(str)
    snap_requested = Signal()   # 「开始截图」按钮 → 主窗口启动截图覆盖层

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 18, 24, 16)
        lay.setSpacing(12)

        top = QHBoxLayout()
        t = QLabel("抓拍库")
        t.setObjectName("SectionTitle")
        top.addWidget(t)
        top.addSpacing(12)
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("搜索截图…")
        self.ed_search.setMaximumWidth(360)
        self.ed_search.textChanged.connect(self.refresh)
        top.addWidget(self.ed_search)
        top.addStretch(1)
        self.lbl_stat = QLabel("")
        self.lbl_stat.setObjectName("Hint")
        top.addWidget(self.lbl_stat)
        b_dir = QPushButton(" 打开文件夹…")
        b_dir.setIcon(icons.icon("folder"))
        b_dir.clicked.connect(lambda: QDesktopServices.openUrl(
            QUrl.fromLocalFile(snaplib.library_dir())))
        top.addWidget(b_dir)
        b_new = QPushButton(" 开始截图")
        b_new.setObjectName("Primary")
        b_new.setIcon(icons.icon("crop", "#ffffff"))
        b_new.clicked.connect(self.snap_requested.emit)
        top.addWidget(b_new)
        lay.addLayout(top)

        self.grid = QListWidget()
        self.grid.setObjectName("SnapGrid")
        self.grid.setViewMode(QListWidget.IconMode)
        self.grid.setResizeMode(QListWidget.Adjust)
        self.grid.setMovement(QListWidget.Static)
        self.grid.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.grid.setIconSize(QSize(220, 132))
        self.grid.setGridSize(QSize(236, 190))
        self.grid.setSpacing(10)
        self.grid.setWordWrap(True)
        self.grid.setUniformItemSizes(False)
        self.grid.setContextMenuPolicy(Qt.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self._menu)
        self.grid.itemDoubleClicked.connect(self._open_item)
        self.lbl_empty = QLabel(
            "还没有截图。\n点右上角「开始截图」，框选后保存进抓拍库，或另存为图片。")
        self.lbl_empty.setObjectName("Hint")
        self.lbl_empty.setAlignment(Qt.AlignCenter)
        self.lbl_empty.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.lbl_empty.setWordWrap(True)
        grid_box = QVBoxLayout()
        grid_box.setContentsMargins(0, 0, 0, 0)
        grid_box.addWidget(self.lbl_empty)
        grid_box.addWidget(self.grid, 1)
        lay.addLayout(grid_box, 1)

        hint = QLabel("双击查看大图 · 右键改名 / 复制 / 删除 · 抓拍来自托盘截图、"
                      "全局快捷键或录屏中的抓拍，全部存在这里")
        hint.setObjectName("Hint")
        lay.addWidget(hint)

    def refresh(self):
        self.grid.clear()
        snaps = snaplib.list_snaps(self.ed_search.text())
        total = snaplib.fmt_size(snaplib.total_size())
        self.lbl_stat.setText("共 %d 张 · 占用 %s" % (len(snaps), total))
        searching = bool(self.ed_search.text().strip())
        if not snaps:
            self.lbl_empty.setText(
                "没有找到匹配的截图。" if searching else
                "还没有截图。\n点右上角「开始截图」，框选后保存进抓拍库，或另存为图片。")
            self.lbl_empty.show()
            self.grid.hide()
        else:
            self.lbl_empty.hide()
            self.grid.show()
        for rec in snaps:
            item = QListWidgetItem(rec.get("title") or "未命名截图")
            item.setData(Qt.UserRole, rec.get("id"))
            item.setToolTip("%s\n%d × %d · %s"
                            % (rec.get("path") or "", rec.get("w") or 0,
                               rec.get("h") or 0,
                               snaplib.fmt_size(rec.get("size") or 0)))
            pm = QPixmap(rec.get("path") or "")
            if not pm.isNull():
                item.setIcon(QIcon(pixmap_util.scaled(
                    pm, THUMB_W, THUMB_H, self.devicePixelRatioF(),
                    expand=True)))
            else:
                item.setIcon(icons.icon("image"))
            item.setSizeHint(QSize(236, 190))
            self.grid.addItem(item)

    def _selected(self):
        out = []
        for it in self.grid.selectedItems():
            sid = it.data(Qt.UserRole)
            rec = snaplib.get(sid) if sid else None
            if rec:
                out.append(rec)
        return out

    def _open_item(self, item):
        rec = snaplib.get(item.data(Qt.UserRole)) if item else None
        if rec:
            dlg = SnapViewer(rec, self)
            dlg.exec()

    def _menu(self, pos):
        item = self.grid.itemAt(pos)
        if not item:
            return
        if not item.isSelected():
            self.grid.clearSelection()
            item.setSelected(True)
        picked = self._selected()
        rec = picked[0] if picked else None
        menu = QMenu(self)
        menu.addAction("查看大图", lambda: self._open_item(item))
        menu.addAction("复制到剪贴板", lambda: self._copy(rec))
        menu.addAction("另存为图片…", lambda: self._export(rec))
        menu.addAction("重命名…", lambda: self._rename(rec))
        menu.addSeparator()
        menu.addAction("打开所在文件夹", lambda: QDesktopServices.openUrl(
            QUrl.fromLocalFile(os.path.dirname(rec.get("path") or "."))))
        menu.addAction("删除", self._delete)
        menu.exec(self.grid.mapToGlobal(pos))

    def _copy(self, rec):
        if not rec:
            return
        im = QImage(rec.get("path") or "")
        if im.isNull():
            return
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setImage(im)
        self.message.emit("已复制「%s」到剪贴板。" % (rec.get("title") or ""))

    def _export(self, rec):
        """把库里的截图另存到用户选的位置。PNG 直接复制原文件，不二次压缩。"""
        if not rec:
            return
        src = rec.get("path") or ""
        if not src or not os.path.isfile(src):
            self.message.emit("另存失败：找不到这张截图的文件。")
            return
        dlg = QFileDialog(self, "另存为图片")
        dlg.setAcceptMode(QFileDialog.AcceptSave)
        dlg.setNameFilters(["PNG 图片 (*.png)", "JPEG 图片 (*.jpg)"])
        base = (rec.get("title") or "截图").strip() or "截图"
        for ch in '\\/:*?"<>|':
            base = base.replace(ch, "_")
        dlg.selectFile(base)
        dlg.setDefaultSuffix("png")
        dlg.filterSelected.connect(
            lambda filt: dlg.setDefaultSuffix(
                "jpg" if "JPEG" in (filt or "") else "png"))
        if dlg.exec() != QFileDialog.Accepted:
            return
        files = dlg.selectedFiles()
        path = files[0] if files else ""
        if not path:
            return
        selected = dlg.selectedNameFilter() or ""
        ext = os.path.splitext(path)[1].lower()
        if ext not in (".png", ".jpg", ".jpeg"):
            path += ".jpg" if "JPEG" in selected else ".png"
            ext = os.path.splitext(path)[1].lower()
        try:
            if ext in (".jpg", ".jpeg"):
                from PIL import Image
                img = Image.open(src)
                img.load()
                if img.mode == "RGBA":
                    bg = Image.new("RGB", img.size, (255, 255, 255))
                    bg.paste(img, mask=img.getchannel("A"))
                    img = bg
                elif img.mode != "RGB":
                    img = img.convert("RGB")
                img.save(path, "JPEG", quality=92, subsampling=0, optimize=True)
            else:
                import shutil
                shutil.copyfile(src, path)
        except Exception as exc:
            self.message.emit("另存失败：%s" % exc)
            return
        try:
            from PIL import Image
            w, h = Image.open(path).size
        except Exception:
            w, h = rec.get("w") or 0, rec.get("h") or 0
        self.message.emit("已另存为 %s（%d × %d）" % (path, w, h))

    def _rename(self, rec):
        if not rec:
            return
        name, ok = QInputDialog.getText(self, "重命名截图", "名称：",
                                        text=rec.get("title") or "")
        if ok and name.strip():
            snaplib.rename(rec["id"], name.strip())
            self.refresh()

    def _delete(self):
        picked = self._selected()
        if not picked:
            return
        if len(picked) == 1:
            text = "确定删除「%s」吗？此操作不可恢复。" % (picked[0].get("title") or "")
        else:
            text = "确定删除这 %d 张截图吗？此操作不可恢复。" % len(picked)
        if QMessageBox.question(self, "删除截图", text) != QMessageBox.Yes:
            return
        for rec in picked:
            snaplib.remove(rec["id"])
        self.refresh()
        self.message.emit("已删除 %d 张截图。" % len(picked))
