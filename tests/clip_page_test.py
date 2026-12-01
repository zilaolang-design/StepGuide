# -*- coding: utf-8 -*-
"""录屏：独占画布页 + 画面里画鼠标光标。

1. 光标模块：取坐标、画箭头、点击高亮环、画面外不画
2. 录屏 → 单独一页（kind="clip"，视频铺满整页），老页面不动
3. 「叠到本页」老功能还在
4. 「拆成独立页」把已有的叠加录屏搬到新页
5. 录制线程真的每帧都在贴光标（用 monkeypatch 数调用次数）
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_clip_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from app.core import cursor, recorder, render, storage  # noqa: E402
from app.ui.editor import StepEditor  # noqa: E402
from app.ui.theme import QSS  # noqa: E402

FAILS = []
APP = QApplication.instance() or QApplication([])
APP.setStyleSheet(QSS)


def check(label, ok, extra=""):
    print("  %-50s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def make_guide(name="录屏验证"):
    g = storage.Guide(name=name, category="__test__")
    g.save()
    for i in range(2):
        img = Image.new("RGB", (1600, 900), (244, 246, 248))
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, 1600, 50], fill=(46, 174, 106))
        d.text((60, 120), "screenshot %d" % (i + 1), fill=(90, 100, 110))
        name2 = g.unique_step_file()
        raw = g.raw_name_of(name2)
        img.save(os.path.join(g.steps_dir, raw), "PNG")
        img.save(os.path.join(g.steps_dir, name2), "PNG")
        g.steps.append(storage.Step(
            idx=i + 1, image=name2, title="步骤 %d" % (i + 1), raw=raw,
            canvas={"w": 1920, "h": 1080, "bg": "#ffffff"},
            shot_box=[160, 90, 1600, 900]))
    g.save()
    return g


def fake_clip(g, dur=3.5):
    """造一套「录完了」的产物：封面帧 + 假 mp4 文件名。"""
    poster = "clip_120000_poster.png"
    img = Image.new("RGB", (1280, 720), (30, 40, 52))
    ImageDraw.Draw(img).text((40, 40), "clip poster", fill=(210, 220, 230))
    img.save(os.path.join(g.clips_dir, poster), "PNG")
    return {"video": "clip_120000.mp4", "gif": "", "poster": poster,
            "duration": dur, "voice": "", "audio_sec": 0.0, "has_audio": False}


# ---------------------------------------------------------------- 1. 光标
def test_cursor():
    print("== 1. 光标：坐标 / 箭头 / 点击环 ==")
    check("能用 Win32 取光标坐标", cursor.available())
    pos = cursor.position()
    check("取到的是一个坐标点", isinstance(pos, tuple) and len(pos) == 2, str(pos))

    base = Image.new("RGB", (400, 300), (255, 255, 255))
    out = cursor.compose(base, (200, 150))
    dark = sum(1 for y in range(120, 200) for x in range(180, 240)
               if sum(out.getpixel((x, y))) < 330)
    check("箭头画在指定位置", dark > 60, "深色像素=%d" % dark)
    far = out.crop((0, 0, 120, 100))
    check("别处不受影响", sum(1 for p in far.getdata() if sum(p) < 750) == 0,
          "左上角非白像素=%d" % sum(1 for p in far.getdata() if sum(p) < 750))

    now = time.time()
    ring = cursor.compose(base, (200, 150), clicks=[(now - 0.1, 200, 150)], now=now)
    yellow = sum(1 for p in ring.crop((170, 120, 230, 180)).getdata()
                 if p[0] > 200 and p[1] > 160 and p[2] < 150)
    check("点击处有高亮环", yellow > 30, "黄色像素=%d" % yellow)
    old = cursor.compose(base, (200, 150), clicks=[(now - 3.0, 200, 150)], now=now)
    check("过期的点击不再高亮",
          sum(1 for p in old.crop((170, 120, 230, 180)).getdata()
              if p[0] > 200 and p[1] > 160 and p[2] < 150) == 0)

    none = cursor.compose(base, None)
    check("光标在画面外时原样返回", none.tobytes() == base.tobytes())

    small = cursor.compose(base, (200, 150), size=28, scale=0.5)
    n_small = sum(1 for y in range(120, 200) for x in range(180, 240)
                  if sum(small.getpixel((x, y))) < 330)
    check("缩小画面时光标跟着变小", n_small < dark, "%d < %d" % (n_small, dark))


# ---------------------------------------------------------- 2. 独占画布页
def test_clip_page():
    print("== 2. 录屏页：视频独占整页画布 ==")
    g = make_guide()
    info = fake_clip(g)
    st = render.clip_page_step(g, info, idx=3)
    check("kind 是 clip", st.kind == "clip", st.kind)
    check("画布取封面帧尺寸", (st.canvas["w"], st.canvas["h"]) == (1280, 720),
          str(st.canvas))
    check("录屏框铺满整页", st.clip_box == [0, 0, 1280, 720], str(st.clip_box))
    check("截图框也铺满（封面帧当底图）", st.shot_box == [0, 0, 1280, 720])
    check("视频/封面/时长都挂上了",
          st.video == "clip_120000.mp4" and st.poster and abs(st.duration - 3.5) < 1e-6)
    check("标题带时长", "3.5" in st.title, st.title)
    check("页面图真的落盘了",
          os.path.isfile(os.path.join(g.steps_dir, st.image)))

    # 老页面不动
    g.steps.append(st)
    g.save()
    check("原页面仍是普通截图页", g.steps[0].kind == "click" and not g.steps[0].video)


# ------------------------------------------------------ 3. 编辑器里的落点
def test_editor_flow():
    print("== 3. 编辑器：录完插入新页 / 叠到本页 / 拆成独立页 ==")
    g0 = make_guide("落点验证")
    ed = StepEditor(g0.guid)
    g = ed.guide                     # 编辑器自己 load 了一份，断言要看它
    ed.current = 0
    n0 = len(g.steps)

    row = ed._add_clip_page(fake_clip(g), 1)
    check("新页插在当前页之后", row == 1 and len(g.steps) == n0 + 1,
          "row=%d 共%d页" % (row, len(g.steps)))
    st = g.steps[1]
    check("新页是独立的录屏画布", st.kind == "clip" and bool(st.video) and not st.clicks,
          "%s/%s" % (st.kind, st.video))
    check("原页没被改", g.steps[0].kind == "click" and not g.steps[0].video)
    check("步骤号自动重排", [x.idx for x in g.steps] == [1, 2, 3],
          str([x.idx for x in g.steps]))
    check("录屏页铺满画布", st.clip_box == [0, 0, st.canvas["w"], st.canvas["h"]],
          str(st.clip_box))

    # 叠到本页（老功能）：直接给第 1 页挂视频
    # 注意 reload() 会从磁盘重新 load，编辑器里 g 已经换成新对象了
    g = ed.guide
    st0 = g.steps[0]
    st0.video = "clip_120000.mp4"
    st0.poster = "clip_120000_poster.png"
    st0.duration = 3.5
    st0.clip_box = render.default_clip_box(1920, 1080)
    g.save()
    check("老功能：视频能叠在截图页上",
          bool(st0.clip_box) and st0.clip_box[2] < 1920)

    # 拆成独立页
    orig = QMessageBox.question
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
    try:
        ed.current = 0
        before = len(g.steps)
        ed._clip_to_page()
    finally:
        QMessageBox.question = orig
    check("拆成独立页会多一页", len(ed.guide.steps) == before + 1,
          "%d → %d" % (before, len(ed.guide.steps)))
    check("原页的录屏被摘掉了",
          not ed.guide.steps[0].video and not ed.guide.steps[0].clip_box,
          "%r %r" % (ed.guide.steps[0].video, ed.guide.steps[0].clip_box))
    check("新页拿到了视频", ed.guide.steps[1].video == "clip_120000.mp4"
          and ed.guide.steps[1].kind == "clip")


# ------------------------------------------------- 4. 录制线程真的贴光标
def test_recorder_cursor():
    print("== 4. 录制线程：每帧都贴光标 ==")
    g = make_guide("光标录制")
    calls = {"n": 0, "pos": []}
    real_compose = cursor.compose

    def spy(img, rel, **kw):
        calls["n"] += 1
        calls["pos"].append(rel)
        return real_compose(img, rel, **kw)

    cursor.compose = spy
    try:
        r = recorder.ClipRecorder()
        r.start(g, 2, 6, "gif", audio=False, cursor=True)
        t0 = time.time()
        while r.running and time.time() - t0 < 25:
            APP.processEvents()
            time.sleep(0.05)
    finally:
        cursor.compose = real_compose
    check("录制跑完了", not r.running)
    check("compose 被逐帧调用", calls["n"] >= 4, "调用 %d 次" % calls["n"])
    check("用的是真实光标坐标（不是 None）",
          any(p is not None for p in calls["pos"]),
          str(calls["pos"][:3]))
    clips = [f for f in os.listdir(g.clips_dir) if f.endswith(".gif")]
    check("GIF 生成成功", bool(clips), str(clips))
    if clips:
        p = os.path.join(g.clips_dir, clips[0])
        with Image.open(p) as im:
            n = getattr(im, "n_frames", 1)
        check("GIF 是多帧动画", n >= 2, "%d 帧" % n)


def main():
    print("StepGuide 录屏（独立画布 + 鼠标光标）验证")
    test_cursor()
    test_clip_page()
    test_editor_flow()
    test_recorder_cursor()
    print()
    if FAILS:
        print("FAIL (%d):" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
