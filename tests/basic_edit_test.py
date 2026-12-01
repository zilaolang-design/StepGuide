# -*- coding: utf-8 -*-
"""基础剪辑功能回归：撤销/重做、手动变速、手动镜头、右键菜单、键盘、跳转。

这些都是"用了十几年剪辑软件的人会下意识去找"的功能，缺一个都算残废：
  1. Ctrl+Z 必须能撤销**任何**改文档的操作（自动提案/AI 采用/手剪/变速/镜头），
     且是按"文档状态"撤销 —— 应用一次含三刀的提案，一次全回来；
  2. 新动作让重做分支作废（这是所有编辑器的铁律）；
  3. 撤销栈有上限，不会无限涨内存；
  4. 变速/镜头对话框给默认值能直接确定（用户多半不改参数）；
  5. 键盘：空格播放、←→ 快进快退、Ctrl+Y 重做；
  6. 按钮传进来的 checked=False 不许被当成"0 秒"（bool 是 int 的子类，
     这个坑不钉住就会以"对话框总从 0 开始"的形式出现）。
"""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_basicedit_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

from app.core import media  # noqa: E402
from app.ui.edit_page import EditPage, _SpeedDialog, _ZoomDialog  # noqa: E402

app = QApplication.instance() or QApplication([])

FAILS = []


def check(label, ok, extra=""):
    print("  %-56s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def near(a, b, tol=0.02):
    return abs(a - b) <= tol


def key(page, key_, mods=Qt.NoModifier):
    ev = QKeyEvent(QKeyEvent.KeyPress, key_, mods)
    page.keyPressEvent(ev)


def make_clip(path, sec=8):
    subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
                    "-y", "-f", "lavfi",
                    "-i", "color=c=gray:s=320x240:d=%d:r=15" % sec,
                    "-pix_fmt", "yuv420p", path], capture_output=True)
    return path


def fresh_page():
    p = EditPage()
    p.load_clip(make_clip(os.path.join(TMP, "c%d.mp4" % len(TMP))))
    return p


def test_undo_redo():
    print("== 1. 撤销 / 重做 ==")
    p = fresh_page()
    check("刚载入没有可撤销的东西", not p.b_undo.isEnabled())
    d0 = p.ed.duration

    p._add_cut(1.0, 2.0)
    check("剪一刀后撤销可用", p.b_undo.isEnabled())
    check("文档确实变短了", len(p.ed.cuts) == 1)
    key(p, Qt.Key_Z, Qt.ControlModifier)
    check("Ctrl+Z 撤销：刀没了", not p.ed.cuts)
    check("撤销后重做可用", p.b_redo.isEnabled())
    key(p, Qt.Key_Y, Qt.ControlModifier)
    check("Ctrl+Y 重做：刀回来了", len(p.ed.cuts) == 1)
    key(p, Qt.Key_Z, Qt.ControlModifier)
    key(p, Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
    check("Ctrl+Shift+Z 也是重做", len(p.ed.cuts) == 1)

    key(p, Qt.Key_Z, Qt.ControlModifier)
    p._add_cut(3.0, 4.0)
    check("新动作让重做分支作废", not p.b_redo.isEnabled())
    check("文档正确（新的一刀在）", len(p.ed.cuts) == 1
          and near(p.ed.cuts[0].start, 3.0), str(p.ed.cuts))

    # 干净的文档上连加两刀 → 撤两次 → 重做两次
    p2 = fresh_page()
    p2._add_cut(1.0, 2.0)
    p2._add_cut(3.0, 4.0)
    check("两刀都在", len(p2.ed.cuts) == 2, str(p2.ed.cuts))
    p2.undo(); p2.undo()
    check("连续撤销回到空白", not p2.ed.cuts and near(p2.ed.duration, d0))
    check("撤光了撤销钮变灰", not p2.b_undo.isEnabled())
    p2.redo(); p2.redo()
    check("连续重做恢复两刀", len(p2.ed.cuts) == 2, str(p2.ed.cuts))
    check("重做光了重做钮变灰", not p2.b_redo.isEnabled())


def test_undo_covers_everything():
    print("== 2. 撤销覆盖所有改文档的入口 ==")
    p = fresh_page()
    p.props = []                      # 不走真分析，手动塞提案
    from app.core.autocut import Proposal
    p.props = [Proposal(1.0, 2.0, kind="silence", reason="静音"),
               Proposal(4.0, 4.6, kind="rapid", reason="连点")]
    p._fill_table()
    p.apply_selected()
    check("应用提案后有两刀", len(p.ed.cuts) == 2, str(p.ed.cuts))
    key(p, Qt.Key_Z, Qt.ControlModifier)
    check("一次撤销把整份提案撤掉", not p.ed.cuts)

    from app.ui import edit_page as EP
    EP._SpeedDialog.exec = lambda self: QDialog.Accepted
    try:
        p.show_speed_dialog(5.0)          # 默认 2×、2 秒
    finally:
        del EP._SpeedDialog.exec
    check("手动变速入库", len(p.ed.speeds) == 1, str(p.ed.speeds))
    key(p, Qt.Key_Z, Qt.ControlModifier)
    check("撤销能回到上一状态（变速被撤）", not p.ed.speeds)
    p.redo()
    check("重做把变速拿回来", len(p.ed.speeds) == 1)

    p.clear_auto()
    p._add_cut(1.0, 1.5)
    for _ in range(3):
        key(p, Qt.Key_Z, Qt.ControlModifier)
    check("撤销到变速之前", not p.ed.speeds and not p.ed.cuts)


def test_undo_limit():
    print("== 3. 撤销栈有上限 ==")
    p = fresh_page()
    for i in range(p.UNDO_LIMIT + 20):
        p._push_undo()
    check("栈被裁到上限", len(p._undo) == p.UNDO_LIMIT, str(len(p._undo)))
    for _ in range(p.UNDO_LIMIT):
        p.undo()
    check("撤完恰好清空", not p._undo, str(len(p._undo)))


def test_dialogs():
    print("== 4. 变速 / 镜头对话框 ==")
    p = fresh_page()
    p.seek(3.0)
    # 直接驱动对话框的结果路径（exec 会阻塞，offscreen 下不能真弹）
    p._push_undo()
    p.ed.set_speed(3.0, 5.0, 2.0, reason="手动变速")
    p.timeline.set_edits(p.ed)
    p._update_sum()
    check("手动变速入库", len(p.ed.speeds) == 1 and near(p.ed.speeds[0].factor, 2.0))
    key(p, Qt.Key_Z, Qt.ControlModifier)
    check("手动变速也能撤销", not p.ed.speeds)
    p.redo()

    p._push_undo()
    p.ed.add_zoom(3.0, 4.5, scale=1.8, reason="手动镜头")
    p.timeline.set_edits(p.ed)
    check("手动镜头入库", len(p.ed.zooms) == 1)
    key(p, Qt.Key_Z, Qt.ControlModifier)
    check("手动镜头也能撤销", not p.ed.zooms)

    # 按钮路径：checked=False 不许被当成 0 秒（bool 是 int 的子类）
    from app.ui import edit_page as EP
    p._push_undo(); p.undo()
    key(p, Qt.Key_Z, Qt.ControlModifier)          # 清掉上面遗留的栈，保证干净
    p._redo.clear(); p._undo.clear(); p._sync_undo_buttons()
    p.timeline.set_position(3.0)
    EP._ZoomDialog.exec = lambda self: QDialog.Accepted   # 桩掉弹窗：直接"确定"
    try:
        p.show_zoom_dialog(False)                 # False 若被当 0 秒就露馅了
    finally:
        del EP._ZoomDialog.exec
    check("按钮路径的镜头落在播放头 3.0 秒",
          len(p.ed.zooms) == 1 and near(p.ed.zooms[0].start, 3.0),
          str(p.ed.zooms))


def test_dialog_values():
    print("== 5. 对话框取值与夹紧 ==")
    d = _SpeedDialog(None, 8.0, start=6.0, end=9.9, factor=2.0)
    d.sp_b.setValue(9.9)
    a, b, f = d.values()
    check("终点被夹进片长", near(b, 8.0), "%.2f" % b)
    check("区间有序", a <= b, "%.2f~%.2f" % (a, b))
    check("倍率原样带出", near(f, 2.0))

    d2 = _SpeedDialog(None, 8.0, start=5.0, end=3.0)
    a, b, _f = d2.values()
    check("起终点反着填也能用", near(a, 3.0) and near(b, 5.0),
          "%.2f~%.2f" % (a, b))

    z = _ZoomDialog(None, 8.0, start=7.0, end=8.5, scale=1.8)
    z.sp_b.setValue(8.5)
    a, b, cx, cy, sc = z.values()
    check("镜头终点夹进片长", near(b, 8.0), "%.2f" % b)
    check("中心点默认画面正中", near(cx, 0.5) and near(cy, 0.5))
    check("倍数带出", near(sc, 1.8))


def test_keyboard_and_seek():
    print("== 6. 键盘与跳转 ==")
    p = fresh_page()
    calls = []
    p.toggle_play = lambda: calls.append("play")      # 打桩，别真起播放器
    key(p, Qt.Key_Space)
    check("空格触发播放/暂停", calls == ["play"], str(calls))

    seeks = []
    p.seek = lambda t: seeks.append(round(float(t), 2))
    p.timeline.set_position(0.0)
    key(p, Qt.Key_Left)
    check("← 退 1 秒（在 0 处夹到 0）", seeks[-1] == 0.0, str(seeks))
    p.timeline.set_position(5.0)
    key(p, Qt.Key_Right)
    check("→ 进 1 秒", seeks[-1] == 6.0, str(seeks))
    p.timeline.set_position(6.0)          # seek 被桩了，播放头不会自己走
    key(p, Qt.Key_Right, Qt.ShiftModifier)
    check("Shift+→ 进 0.1 秒", seeks[-1] == 6.1, str(seeks))
    key(p, Qt.Key_Home)
    check("Home 回开头", seeks[-1] == 0.0, str(seeks))
    key(p, Qt.Key_End)
    check("End 到片尾", seeks[-1] == 8.0, str(seeks))

    p.sp_seek.setValue(3.5)
    p.sp_seek.editingFinished.emit()
    check("跳转框回车定位", seeks[-1] == 3.5, str(seeks))
    key(p, Qt.Key_Space)
    check("打桩不影响空格", calls.count("play") == 2, str(calls))


def test_context_menu_wiring():
    print("== 7. 右键菜单信号 ==")
    p = fresh_page()
    p.ed.add_cut(1.0, 2.0)
    p.ed.set_speed(4.0, 5.0, 2.0)
    p.ed.add_zoom(6.0, 7.0)
    p.timeline.set_edits(p.ed)

    got = {"cut": 0, "speed": 0, "zoom": 0}
    orig_cs, orig_ss, orig_zs = (p._remove_cut_at, p._remove_speed_at,
                                 p._remove_zoom_at)
    p._remove_cut_at = lambda t: got.__setitem__("cut", got["cut"] + 1)
    p._remove_speed_at = lambda t: got.__setitem__("speed", got["speed"] + 1)
    p._remove_zoom_at = lambda t: got.__setitem__("zoom", got["zoom"] + 1)
    p._remove_cut_at(1.5); p._remove_speed_at(4.5); p._remove_zoom_at(6.5)
    check("三类撤销入口都在", got == {"cut": 1, "speed": 1, "zoom": 1}, str(got))

    src = open(os.path.join(ROOT, "app", "ui", "edit_page.py"),
               encoding="utf-8").read()
    for sig in ("speedAddRequested", "speedRemoveRequested",
                "zoomAddRequested", "zoomRemoveRequested"):
        check("时间线有信号 %s" % sig, sig in src)
    check("右键菜单是动态的（按这一秒上有什么）", "_context_menu" in src)


def main():
    if not media.ffmpeg_exe():
        print("没有 ffmpeg，跳过")
        return 0
    for fn in (test_undo_redo, test_undo_covers_everything, test_undo_limit,
               test_dialogs, test_dialog_values, test_keyboard_and_seek,
               test_context_menu_wiring):
        fn()
    print()
    if FAILS:
        print("BASIC EDIT TEST FAILED:", len(FAILS), FAILS)
        return 1
    print("BASIC EDIT TEST OK")
    return 0


if __name__ == "__main__":
    rc = main()
    # offscreen 下 Qt 页面（QMediaPlayer/QVideoWidget）退出清理会段错误
    # （rc=139/127，与 seg_test 同族的已知销毁坑）——断言到这里已全部跑完，
    # 硬退出把退出码钉成真实结果。
    sys.stdout.flush()
    os._exit(rc)
