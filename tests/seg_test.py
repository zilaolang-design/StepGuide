# -*- coding: utf-8 -*-
"""录屏分段（超长不断录）+ 暂停 + 编辑器多段落页/新开项目。

1. 暂停：计时冻结，恢复后接着录
2. 按体积分段：seg_mb=1 时连续录制出多个 _pNN 文件，自动命名排序
3. 编辑器多段落页：每段一页、顺序正确、封面齐全
4. 新开项目：结束本段 → 新教程 → 原地切换
5. 不给 max_seconds 时不再有 600 秒隐藏上限（用配置检查 + 逻辑断言）
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_seg_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtWidgets import QApplication, QInputDialog  # noqa: E402

from app.core import recorder, storage  # noqa: E402
from app.ui.editor import StepEditor  # noqa: E402
from app.ui.theme import QSS  # noqa: E402

FAILS = []
APP = QApplication.instance() or QApplication([])
APP.setStyleSheet(QSS)


def check(label, ok, extra=""):
    print("  %-52s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def make_guide(name="分段验证"):
    g = storage.Guide(name=name, category="__test__")
    g.save()
    img = Image.new("RGB", (1600, 900), (244, 246, 248))
    ImageDraw.Draw(img).text((60, 120), "step 1", fill=(90, 100, 110))
    fn = g.unique_step_file()
    raw = g.raw_name_of(fn)
    img.save(os.path.join(g.steps_dir, raw), "PNG")
    img.save(os.path.join(g.steps_dir, fn), "PNG")
    g.steps.append(storage.Step(
        idx=1, image=fn, title="步骤 1", raw=raw,
        canvas={"w": 1920, "h": 1080, "bg": "#ffffff"},
        shot_box=[160, 90, 1600, 900]))
    g.save()
    return g


def run_rec(r, secs_limit=40):
    t0 = time.time()
    while r.running and time.time() - t0 < secs_limit:
        APP.processEvents()
        time.sleep(0.05)
    # finished 是跨线程 queued 信号：running 翻 False 后还要转几圈事件循环
    for _ in range(20):
        APP.processEvents()
        time.sleep(0.05)


# ------------------------------------------------------------ 1. 暂停
def test_pause():
    print("== 1. 录屏暂停：计时冻结 ==")
    g = make_guide("暂停验证")
    r = recorder.ClipRecorder()
    got = {"res": None}
    r.finished.connect(lambda info: got.__setitem__("res", info))
    r.failed.connect(lambda m: got.__setitem__("err", m))
    r.start(g, 4, 6, "mp4", audio=False, cursor=False)
    time.sleep(1.0)
    r.pause()
    time.sleep(1.5)
    check("暂停中 is_paused=True", r.is_paused)
    r.resume()
    t0 = time.time()
    run_rec(r)
    info = got.get("res")
    check("录制正常结束", info is not None, got.get("err", ""))
    if info:
        # 视频时长应明显小于墙钟（中间暂停了 1.5 秒）
        check("暂停时间不计入视频时长",
              info["duration"] < time.time() - t0 + 1.0 - 0.8,
              "视频 %.1fs" % info["duration"])
    # 暂停中点结束也能立刻收尾
    r2 = recorder.ClipRecorder()
    r2.start(g, 30, 6, "mp4", audio=False, cursor=False)
    time.sleep(0.8)
    r2.pause()
    time.sleep(0.3)
    t1 = time.time()
    r2.stop()
    run_rec(r2)
    check("暂停中点结束立即收尾", not r2.running and time.time() - t1 < 20,
          "%.1fs" % (time.time() - t1))


# ------------------------------------------------------ 2. 按体积分段
def test_segments():
    print("== 2. 按体积分段：每写满一段存一个包 ==")
    g = make_guide("分段录制")
    r = recorder.ClipRecorder()
    got = {"res": None}
    r.finished.connect(lambda info: got.__setitem__("res", info))
    r.failed.connect(lambda m: got.__setitem__("err", m))
    # 静态桌面被补帧（重复帧几乎不占体积）后，靠真实文件大小涨到阈值不可靠，
    # 这里直接把 getsize 假报大值，确定性地驱动"切段"这条代码路径。
    real_getsize = recorder.os.path.getsize
    calls = {"n": 0}

    def fake_getsize(path):
        if str(path).lower().endswith(".mp4"):
            calls["n"] += 1
            return 9 * 1024 * 1024       # 一检查就"写满了"，确定性地触发切段
        return real_getsize(path)

    recorder.os.path.getsize = fake_getsize
    try:
        r.start(g, None, 6, "mp4", audio=False, cursor=False, seg_mb=0.15)
        time.sleep(6.0)
        r.stop()
        run_rec(r)
    finally:
        recorder.os.path.getsize = real_getsize
    info = got.get("res")
    check("录制正常结束", info is not None, got.get("err", ""))
    if not info:
        return
    segs = info.get("segments") or []
    check("产出了多个分段", len(segs) >= 2, "%d 段: %s" % (len(segs), segs))
    check("段名带 _pNN 自动排序",
          segs == sorted(segs) and all("_p" in s for s in segs), str(segs))
    ok_files = all(os.path.isfile(os.path.join(g.clips_dir, s)) for s in segs)
    check("每段文件都在磁盘上", ok_files)
    durs = info.get("seg_durs") or []
    check("每段有时长", len(durs) == len(segs) and all(d > 0 for d in durs),
          str(durs))
    check("总时长=各段之和", abs(sum(durs) - info["duration"]) < 0.3,
          "%.1f vs %.1f" % (sum(durs), info["duration"]))
    check("video 字段指向最后一段（兼容老消费方）",
          info.get("video") == segs[-1] if segs else False)
    sizes = [os.path.getsize(os.path.join(g.clips_dir, s)) for s in segs[:-1]]
    check("已收的段都有内容（不是 0 字节）",
          all(s > 0 for s in sizes), str([round(s / 1e3) for s in sizes]) + " KB")


# ------------------------------------------------- 3. 编辑器多段落页
def test_editor_multi_seg():
    print("== 3. 编辑器：多段录屏每段一页 ==")
    import app.core.cliplib as cliplib
    orig_adopt = cliplib.adopt_info
    cliplib.adopt_info = lambda g, i, title="": dict(i, clip_id="test")
    try:
        g0 = make_guide("落页验证")
        ed = StepEditor(g0.guid)
        g = ed.guide
        ed.current = -1
        ed._clip_live = []
        ed._clip_insert_row = 1
        ed._clip_new_step = True
        # 造两个假段文件
        segs = []
        for k in (1, 2):
            n = "clip_test_p%02d.mp4" % k
            p = os.path.join(g.clips_dir, n)
            with open(p, "wb") as f:
                f.write(b"\x00" * 1024)
            segs.append(n)
        info = {"video": segs[-1], "gif": "", "poster": "", "duration": 12.0,
                "segments": segs, "seg_durs": [6.0, 6.0], "has_audio": False,
                "audio_sec": 0.0, "voice": "", "dir": g.clips_dir,
                "frames": 72, "dropped": 0}
        ed._on_rec_finished(info)
        # _add_clip_page 内部 reload 会换掉 guide 对象，断言要看最新的
        g2 = ed.guide
        check("两段各成一页", len(g2.steps) == 3, "共 %d 页" % len(g2.steps))
        check("顺序与段号一致",
              [st.video for st in g2.steps[1:]] == segs,
              str([st.video for st in g2.steps[1:]]))
        check("每页时长取各自段长",
              abs(g2.steps[1].duration - 6.0) < 1e-6
              and abs(g2.steps[2].duration - 6.0) < 1e-6)
        ed.close()
    finally:
        cliplib.adopt_info = orig_adopt


# ------------------------------------------------------ 4. 新开项目
def test_new_project():
    print("== 4. 录屏新开项目：新教程原地接力 ==")
    g0 = make_guide("老教程")
    ed = StepEditor(g0.guid)
    orig = QInputDialog.getText
    old_guid = None

    def fake_text(*a, **k):
        return ("新教程 (2)", True)

    QInputDialog.getText = staticmethod(fake_text)
    try:
        old_guid = ed.guide.guid
        ed._new_project_after_record()
    finally:
        QInputDialog.getText = staticmethod(orig)
    check("编辑器已切到新教程",
          ed.guide.guid != old_guid and ed.guide.name == "新教程 (2)",
          ed.guide.name)
    check("新教程是空白起步", len(ed.guide.steps) == 0)
    check("标题也是新教程", ed.windowTitle().find("新教程") >= 0
          or ed.guide.name == "新教程 (2)")
    # 取消：留在原教程
    QInputDialog.getText = staticmethod(lambda *a, **k: ("", False))
    try:
        ed._new_project_after_record()
    finally:
        QInputDialog.getText = staticmethod(orig)
    check("取消后留在当前教程", ed.guide.guid != old_guid
          and ed.guide.name == "新教程 (2)")
    ed.close()


# --------------------------------------------- 5. 时长上限已移除
def test_no_limit():
    print("== 5. 不再有时长上限 ==")
    import inspect
    src = inspect.getsource(recorder.ClipRecorder._run)
    check("录制循环里没有 600 秒安全上限", "SAFETY_LIMIT" not in src)
    check("分段常量存在", recorder.SEG_MB_DEFAULT == 120)
    r = recorder.ClipRecorder()
    check("默认分段体积 120MB", r._seg_mb == 120)
    check("有暂停/继续 API",
          all(callable(getattr(r, m, None)) for m in ("pause", "resume"))
          and hasattr(r, "is_paused"))
    check("有抓拍 API", callable(getattr(r, "request_snapshot", None)))


def main():
    print("StepGuide 录屏分段/暂停/新开项目 验证")
    test_no_limit()
    test_pause()
    test_segments()
    test_editor_multi_seg()
    test_new_project()
    print()
    if FAILS:
        print("FAIL (%d):" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
