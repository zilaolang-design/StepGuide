# -*- coding: utf-8 -*-
"""一键成片（P7）回归：分析 → 采用 → 导出，一条路径走完。

钉住四件事：
  1. 成片默认落在原片旁边，**绝不覆盖**（重名往后编号）；
  2. 真的有刀：靠侧车事件认出连点，成片比原片短；
  3. 没有事件数据时也能出片（没东西可剪就原样导出，不能报错）；
  4. 一键成片**不弹模态框**（弹了就把"一键"变成"一键+一次点击"，
     offscreen 下还会直接把测试挂死 —— 所以测试能跑完本身就是证据）。
"""
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_oneclick_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import cliptrack, media  # noqa: E402
from app.ui.clips_page import ClipsPage  # noqa: E402
from app.ui.edit_page import EditPage  # noqa: E402

app = QApplication.instance() or QApplication([])

FAILS = []


def check(label, ok, extra=""):
    print("  %-56s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def near(a, b, tol=0.25):
    return abs(a - b) <= tol


def make_clip(path, sec=6):
    subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
                    "-y", "-f", "lavfi",
                    "-i", "color=c=teal:s=320x240:d=%d:r=15" % sec,
                    "-pix_fmt", "yuv420p", path], capture_output=True)
    return path


def wait_export(p, tries=600):
    for _ in range(tries):
        app.processEvents()
        if p._worker is not None and p._worker.isFinished():
            app.processEvents()          # 把 done 信号派发了
            return True
        time.sleep(0.02)
    return False


def test_out_path():
    print("== 1. 成片路径：原片旁边、不覆盖 ==")
    src = os.path.join(TMP, "教程A.mp4")
    p = EditPage._auto_out_path(src)
    check("默认叫 xxx_成片.mp4", p.endswith("教程A_成片.mp4"), p)
    check("落在原片同一目录", os.path.dirname(p) == os.path.dirname(src), p)
    open(src + "", "wb").close()          # 只是占位，原片本身不参与
    open(os.path.splitext(src)[0] + "_成片.mp4", "wb").close()
    p2 = EditPage._auto_out_path(src)
    check("同名已存在 → 编号 2", p2.endswith("教程A_成片2.mp4"), p2)
    open(os.path.splitext(src)[0] + "_成片2.mp4", "wb").close()
    check("再撞 → 编号 3",
          EditPage._auto_out_path(src).endswith("教程A_成片3.mp4"))


def test_one_click_with_events():
    print("== 2. 有事件：真的剪了，成片在原片旁边 ==")
    src = make_clip(os.path.join(TMP, "rec.mp4"))
    # 同一位置连点三次 → 自动剪辑的"无用连点"检测器会提案
    cliptrack.save(src,
                   clicks=[[2.0, 100, 120, "left"], [2.2, 101, 121, "left"],
                           [2.4, 100, 120, "left"]],
                   pages=[[0.0, "首页"]], duration=6.0)
    src_size = os.path.getsize(src)

    p = EditPage()
    dst = os.path.join(TMP, "out1.mp4")
    res = p.one_click(src, dst=dst)
    check("一键成片起了头", res.get("ok"), res.get("msg", ""))
    check("认出了提案", res.get("props", 0) >= 1, str(res.get("props")))
    check("不弹模态框（_modal_export 为 False）", p._modal_export is False)
    check("导出线程跑完了", wait_export(p))

    check("成片存在且非空",
          os.path.isfile(dst) and os.path.getsize(dst) > 1000,
          "%s" % (os.path.getsize(dst) if os.path.isfile(dst) else "缺失"))
    oi = media.probe_video(dst)
    check("成片比原片短（说明真剪了）", oi["seconds"] < 5.9,
          "%.2f 秒" % oi["seconds"])
    check("原片一个字节没动", os.path.getsize(src) == src_size)
    check("时间线同步（界面上也能看到刀）", len(p.timeline.ed.cuts) >= 1,
          str(p.timeline.ed.cuts))
    check("完成后出现「打开文件夹」", p.b_open_out.isVisibleTo(p))
    check("状态行写明导到哪了", "导出到" in p.lb_sum.text() or
          "导出完成" in p.lb_sum.text(), p.lb_sum.text())


def test_one_click_without_events():
    print("== 3. 没事件：没东西可剪也要能出片 ==")
    src = make_clip(os.path.join(TMP, "plain.mp4"))
    p = EditPage()
    dst = os.path.join(TMP, "out2.mp4")
    res = p.one_click(src, dst=dst)
    check("没有提案也不失败", res.get("ok"), res.get("msg", ""))
    check("提案数 0", res.get("props") == 0, str(res.get("props")))
    check("导出跑完", wait_export(p))
    check("成片存在", os.path.isfile(dst))
    check("没剪就等于原样复制（字节一致）",
          os.path.getsize(dst) == os.path.getsize(src),
          "%d vs %d" % (os.path.getsize(dst), os.path.getsize(src)))


def test_default_path_used():
    print("== 4. 不给路径就落在原片旁边，绝不覆盖原片 ==")
    src = make_clip(os.path.join(TMP, "rec2.mp4"))
    before = os.path.getsize(src)
    p = EditPage()
    res = p.one_click(src)
    check("返回的路径自动生成", res.get("out", "").endswith("rec2_成片.mp4"),
          res.get("out", ""))
    wait_export(p)
    check("默认路径上真有文件", os.path.isfile(res.get("out", "")))
    check("原片没被覆盖", os.path.getsize(src) == before)
    # 再点一次：不能把上一次的成片覆盖掉
    p2 = EditPage()
    res2 = p2.one_click(src)
    check("第二次换个名字", res2.get("out", "").endswith("rec2_成片2.mp4"),
          res2.get("out", ""))
    wait_export(p2)


def test_clips_button():
    print("== 5. 素材库入口 ==")
    cp = ClipsPage()
    check("有 finish_requested 信号", hasattr(cp, "finish_requested"))
    got = []
    cp.finish_requested.connect(lambda p: got.append(p))
    cp._rec = None
    cp._request_finish()
    check("没选中时不发信号、只提示", got == [])
    fake = os.path.join(TMP, "rec.mp4")      # 已存在
    cp._rec = {"path": fake}
    cp._request_finish()
    check("选中后把路径发出去", got == [fake], str(got))

    src = open(os.path.join(ROOT, "app", "ui", "main_window.py"),
               encoding="utf-8").read()
    check("主窗口把信号接到一键成片",
          "finish_requested.connect(self.one_click_finish)" in src)
    check("一键成片不弹确认框（注释里写明了理由）",
          "不弹确认框" in src)


def main():
    if not media.ffmpeg_exe():
        print("没有 ffmpeg，跳过")
        return 0
    for fn in (test_out_path, test_one_click_with_events,
               test_one_click_without_events, test_default_path_used,
               test_clips_button):
        fn()
    print()
    if FAILS:
        print("ONECLICK TEST FAILED:", len(FAILS), FAILS)
        return 1
    print("ONECLICK TEST OK")
    return 0


if __name__ == "__main__":
    rc = main()
    # offscreen 下 Qt 页面（QMediaPlayer/QVideoWidget）退出清理会段错误
    # （rc=139/127，与 seg_test 同族的已知销毁坑）——断言到这里已全部跑完，
    # 硬退出把退出码钉成真实结果。
    sys.stdout.flush()
    os._exit(rc)
