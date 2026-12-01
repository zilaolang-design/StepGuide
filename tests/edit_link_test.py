# -*- coding: utf-8 -*-
"""剪辑页与素材库录屏自动关联的回归。

用户的原话是"剪辑时候没有画面！需要与录屏资源进行自动关联"。这钉住两件事：
  1. **自动关联**：进剪辑页（没手动开过文件）就自动载入库里最新的一条录屏，
     「录屏资源」下拉框列出库内全部片段，可随时切换；已载入的文档绝不能被
     一次刷新/切页清掉（幂等）。
  2. **有画面**：QMediaPlayer 停着不渲染任何帧——刚载入时预览区一片黑，
     看起来像"坏了"。载入后必须立刻有一帧海报（复用素材库封面，或临时抽帧），
     播放/seek 时切回真画面。
"""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_editlink_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QUrl  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import cliplib, media  # noqa: E402
from app.ui.edit_page import EditPage  # noqa: E402

app = QApplication.instance() or QApplication([])

FAILS = []


def check(label, ok, extra=""):
    print("  %-56s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def make_mp4(name):
    p = os.path.join(TMP, name)
    subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
                    "-y", "-f", "lavfi", "-i", "color=c=gray:s=320x240:d=6:r=15",
                    "-pix_fmt", "yuv420p", p], capture_output=True)
    return p


# ---- 造两条库内录屏：第二条 created 更新，理应排最前 ----
rec_a = cliplib.add_file(make_mp4("a.mp4"), title="第一条", move=False)
rec_b = cliplib.add_file(make_mp4("b.mp4"), title="第二条", move=False)
cliplib.update(rec_b["id"], created="2027-01-02 10:00:00")


def test_combo():
    print("== 1. 录屏资源下拉框 ==")
    p = EditPage()
    clips = p.refresh_library_combo()
    check("库里两条都能列出", len(clips) == 2, str(len(clips)))
    check("新的在前（第二条排第一）", clips[0]["id"] == rec_b["id"])
    check("下拉框有占位行 + 两条", p.cb_clip.count() == 3,
          str(p.cb_clip.count()))
    check("占位行 data 为空（选中不触发载入）",
          p.cb_clip.itemData(0) in ("", None))
    check("下拉第二项就是最新一条", p.cb_clip.itemData(1) == rec_b["id"])
    return p


def test_auto_associate(p):
    print("== 2. 空页自动关联最新一条 ==")
    got = p.auto_associate()
    check("返回了最新一条的路径", os.path.realpath(got) == os.path.realpath(rec_b["path"]),
          got)
    check("时长读到了", p.ed.duration > 5, "%.1f" % p.ed.duration)
    check("素材库 id 已关联", p.clip_id == rec_b["id"], p.clip_id)
    check("下拉框选中了这一条",
          p.cb_clip.currentData() == rec_b["id"])
    return p


def test_poster(p):
    print("== 3. 载入后预览有画面（海报层）==")
    check("当前显示的是海报层", p.stage.currentIndex() == 1,
          str(p.stage.currentIndex()))
    check("海报 pixmap 非空", not p.poster.pixmap().isNull())
    check("素材库封面被复用", bool(rec_b.get("poster")))
    # 播放状态切回真画面
    from PySide6.QtMultimedia import QMediaPlayer
    p._on_play_state(QMediaPlayer.PlayingState)
    check("播放开始切回真画面", p.stage.currentIndex() == 0)
    p._on_play_state(QMediaPlayer.StoppedState)
    check("停止后海报盖回来", p.stage.currentIndex() == 1)


def test_idempotent(p):
    print("== 4. 幂等：正在剪的文档不被自动关联清掉 ==")
    p.ed.add_cut(1.0, 2.0, reason="测试")
    p.timeline.set_edits(p.ed)
    got = p.auto_associate()
    check("返回值还是这条片", os.path.realpath(got) == os.path.realpath(rec_b["path"]))
    check("刚加的刀还在", len(p.ed.cuts) == 1, str(len(p.ed.cuts)))


def test_load_link():
    print("== 5. load_clip 按文件名反查素材库 ==")
    p = EditPage()
    p.load_clip(rec_a["path"])
    check("关联到第一条", p.clip_id == rec_a["id"], p.clip_id)
    check("下拉框选中第一条", p.cb_clip.currentData() == rec_a["id"])
    check("海报层在显示", p.stage.currentIndex() == 1)


def test_missing_file():
    print("== 6. 已载入文件被外部删掉 → 自动补最新 ==")
    outside = make_mp4("outside.mp4")          # 库外的文件（find_by_file 查不到）
    check("库外文件不在素材库里", cliplib.find_by_file(outside) is None)
    # 注意：这里**不**用 load_clip 真打开——Windows 的 QMediaPlayer 会握住
    # 文件句柄到进程结束，测"文件丢失"就得绕开播放器，直接摆已载入状态。
    p = EditPage()
    p.clip_path = outside
    os.remove(outside)
    got = p.auto_associate()
    check("自动补上了库里最新一条", os.path.realpath(got) == os.path.realpath(rec_b["path"]),
          got)
    check("时长正常", p.ed.duration > 5)


def test_empty_library():
    print("== 7. 素材库为空 → 不崩、给提示 ==")
    os.environ["USERPROFILE"] = tempfile.mkdtemp(prefix="stepguide_editlink_empty_")
    os.environ["HOME"] = os.environ["USERPROFILE"]
    p = EditPage()
    got = p.auto_associate()
    check("返回空路径", got == "")
    check("下拉框只有占位行", p.cb_clip.count() == 1)
    check("占位行说明库里没片子", "还没有录屏" in p.cb_clip.itemText(0))


test_combo()
p = test_auto_associate(EditPage())
test_poster(p)
test_idempotent(p)
test_load_link()
test_missing_file()
test_empty_library()

print()
if FAILS:
    print("EDIT LINK TEST FAILED: %d 处" % len(FAILS))
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("EDIT LINK TEST OK")
sys.stdout.flush()
os._exit(0)          # 钉退出码：Qt teardown 在 offscreen 下会段错误
