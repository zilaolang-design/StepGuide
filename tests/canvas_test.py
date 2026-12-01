# -*- coding: utf-8 -*-
"""空白画布页 + 录屏专页 + 标识颜色可设置。

覆盖：
1. 「新建画布」：在当前步后插入空白页（尺寸继承当前画布、铺满、有图有 raw）
2. 插入后步骤号重排，且「第 N 步」徽标重新烘焙
3. 录屏「新增」→ 独立画布页，视频铺满整页（canvas = 录制尺寸，clip_box 全屏）
4. 普通页面加录屏仍是右下角小窗（不受影响）
5. 标识颜色：annotate 用新颜色能画出该颜色的像素；rebake_all 后成品图真的变了
6. 空白画布页上再录一段，clip_box 自动铺满（不缩到右下角）
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_canvas_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import annotate, render, storage  # noqa: E402
from app.ui.editor import StepEditor  # noqa: E402
from app.ui.theme import QSS  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-50s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def make_shot(path, w=1600, h=900, title="shot"):
    img = Image.new("RGB", (w, h), (246, 248, 247))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w, 46], fill=(46, 174, 106))
    d.rectangle([60, 90, w - 60, h - 60], fill=(255, 255, 255),
                outline=(214, 220, 216), width=2)
    d.text((90, 120), title + " %dx%d" % (w, h), fill=(40, 50, 45))
    img.save(path)


def main():
    app = QApplication([])
    app.setStyleSheet(QSS)

    g = storage.Guide(name="画布测试", category="__test__")
    g.save()
    for i in (1, 2):
        name = "step_%03d.png" % i
        raw = "raw_%03d.png" % i
        make_shot(os.path.join(g.steps_dir, name), 1600, 900, "step%d" % i)
        make_shot(os.path.join(g.steps_dir, raw), 1600, 900, "step%d" % i)
        g.add_step(storage.Step(idx=i, image=name, title="步骤 %d" % i, raw=raw,
                                clicks=[{"x": 600 + i * 40, "y": 400, "n": i}],
                                keys="", canvas={"w": 1600, "h": 900, "bg": "#ffffff"},
                                shot_box=[0, 0, 1600, 900]))

    ed = StepEditor(g.guid)
    ed.resize(1280, 860)
    ed.show()
    app.processEvents()
    ed.current = 0

    # ---------- 1. 新建画布 ----------
    print("\n== 1. 新建空白画布页 ==")
    n0 = len(ed.guide.steps)
    ed._add_canvas_page()
    check("步骤数 +1", len(ed.guide.steps) == n0 + 1, str(len(ed.guide.steps)))
    new = ed.guide.steps[1]
    check("插在当前步之后", new.idx == 2, str(new.idx))
    check("kind = canvas", getattr(new, "kind", "") == "canvas", new.kind)
    check("画布继承当前页尺寸 1600x900",
          (new.canvas.get("w"), new.canvas.get("h")) == (1600, 900), str(new.canvas))
    check("截图铺满画布", new.shot_box == [0, 0, 1600, 900], str(new.shot_box))
    p_img = ed.guide.image_path(new)
    p_raw = ed.guide.raw_path(new)
    check("空白 PNG 已写盘", os.path.isfile(p_img) and os.path.getsize(p_img) > 500)
    check("同时留了 raw", bool(p_raw) and os.path.isfile(p_raw))
    check("原始图可重新烘焙", ed.guide.rebakeable(new))
    check("空白图是白底像素", Image.open(p_img).convert("RGB").getpixel((5, 5)) == (255, 255, 255),
          str(Image.open(p_img).convert("RGB").getpixel((5, 5))))

    print("\n== 2. 步骤号重排 ==")
    check("后续步骤号顺延",
          [s.idx for s in ed.guide.steps] == [1, 2, 3],
          str([s.idx for s in ed.guide.steps]))
    # 每页的点击编号各自从 1 开始，所以这一步的编号仍是 1（不继承上一页）
    st3 = ed.guide.steps[2]
    check("每页编号从 1 开始", st3.clicks and st3.clicks[0].get("n") == 1,
          str(st3.clicks))

    # ---------- 3. 录屏专页 ----------
    print("\n== 3. 录屏新增：独立画布 + 铺满 ==")
    poster_name = "clip_demo_poster.png"
    make_shot(os.path.join(ed.guide.clips_dir, poster_name), 1440, 810, "clip")
    ed.current = 0
    ed._clip_new_step = True
    ed._prev_opacity = 1.0
    ed._on_rec_finished({"video": "clip_demo.mp4", "gif": "", "poster": poster_name,
                         "duration": 3.2})
    ed._clip_new_step = False
    vp = [s for s in ed.guide.steps if getattr(s, "kind", "") == "clip"]
    check("生成了录屏页", len(vp) == 1, str(len(vp)))
    if vp:
        v = vp[0]
        check("画布 = 录制画面 1440x810",
              (v.canvas.get("w"), v.canvas.get("h")) == (1440, 810), str(v.canvas))
        check("clip_box 铺满整页", v.clip_box == [0, 0, 1440, 810], str(v.clip_box))
        check("shot_box 也是整页", v.shot_box == [0, 0, 1440, 810], str(v.shot_box))
        cw, ch, bg, sbox, cbox = render.page_geometry(ed.guide, v)
        check("page_geometry 仍给出满屏 clip", cbox == [0, 0, cw, ch], str(cbox))
        page = render.render_page_image(ed.guide, v)
        check("整页尺寸 = 画布", page.size == (1440, 810), str(page.size))

    print("\n== 4. 普通页加录屏仍是右下角小窗 ==")
    plain = storage.Step(idx=99, image="step_001.png", video="x.mp4",
                         kind="click", canvas={"w": 1600, "h": 900, "bg": "#fff"})
    cw, ch, bg, sbox, cbox = render.page_geometry(ed.guide, plain)
    check("不铺满（右下角小窗）", cbox != [0, 0, cw, ch], str(cbox))
    check("宽度约 36%", 0.3 < cbox[2] / float(cw) < 0.45, "%.2f" % (cbox[2] / float(cw)))

    print("\n== 5. 空白画布上再录一段 → 自动铺满 ==")
    # 注意：测试 3 已插入录屏页，列表顺序变了，必须按 kind 找回那张空白画布
    blanks = [s for s in ed.guide.steps if getattr(s, "kind", "") == "canvas"]
    check("空白画布页还在", len(blanks) == 1, str(len(blanks)))
    blank = blanks[0]
    ed.current = ed.guide.steps.index(blank)
    ed._clip_new_step = False
    ed._prev_opacity = 1.0
    ed._on_rec_finished({"video": "clip_on_canvas.mp4", "gif": "",
                         "poster": poster_name, "duration": 1.5})
    b2 = [s for s in ed.guide.steps if getattr(s, "kind", "") == "canvas"][0]
    check("clip_box 变成整页", b2.clip_box == [0, 0, 1600, 900], str(b2.clip_box))
    cw5, ch5, bg5, sbox5, cbox5 = render.page_geometry(ed.guide, b2)
    check("page_geometry 给满屏 clip", cbox5 == [0, 0, 1600, 900], str(cbox5))
    check("画布尺寸没被视频尺寸覆盖",
          (b2.canvas.get("w"), b2.canvas.get("h")) == (1600, 900), str(b2.canvas))
    check("录屏独占：截图区不缩成小窗", sbox5 == [0, 0, 1600, 900], str(sbox5))

    # ---------- 6. 标识颜色 ----------
    print("\n== 6. 标识颜色可设置 ==")
    base = Image.new("RGB", (900, 560), (250, 251, 252))
    d = ImageDraw.Draw(base)
    d.rectangle([40, 60, 860, 500], fill=(255, 255, 255))
    blue = annotate.annotate(base, clicks=[{"x": 420, "y": 280, "n": 1}],
                             number=1, keys_text="Ctrl + S", color="#1e90ff")
    px = list(blue.getdata())
    blueish = sum(1 for c in px if c[2] > 170 and c[0] < 120)
    check("蓝色标识确实画出来了", blueish > 200, "blue=%d" % blueish)
    # 只看标识所在区域（左下角快捷键徽标本来就是橙红底，不能算进判据）
    zone = blue.crop((300, 160, 540, 400))
    zpx = list(zone.getdata())
    z_blue = sum(1 for c in zpx if c[2] > 170 and c[0] < 120)
    z_red = sum(1 for c in zpx if c[0] > 170 and c[2] < 120)
    check("标识区域的红色成分退位", z_blue > z_red * 3,
          "zone blue=%d red=%d" % (z_blue, z_red))
    green = annotate.annotate(base, clicks=[{"x": 420, "y": 280, "n": 1}],
                              number=1, keys_text="", color="#22aa66")
    gpx = list(green.getdata())
    greenish = sum(1 for c in gpx if c[1] > 120 and c[0] < 100 and c[2] < 120)
    check("换绿色也生效", greenish > 150, "green=%d" % greenish)

    opts = render.marker_options({"marker_color": "#1e90ff"})
    check("marker_options 读到颜色", opts.get("color") == "#1e90ff", str(opts.get("color")))
    # 挑一张真的有点击序列的页面来验证「重新烘焙会换色」
    targets = [s for s in ed.guide.steps
               if s.clicks and getattr(s, "kind", "") not in ("canvas", "clip")]
    check("找到带点击的普通页", len(targets) >= 1, str(len(targets)))
    tgt = targets[0]
    before = open(ed.guide.image_path(tgt), "rb").read()
    n = render.rebake_all(ed.guide, opts)
    after = open(ed.guide.image_path(tgt), "rb").read()
    check("rebake_all 处理了页面", n >= 1, str(n))
    check("重新烘焙后成品图变了（颜色已应用）", before != after)
    img_after = Image.open(ed.guide.image_path(tgt)).convert("RGB")
    # 只在点击点附近取样，避开左下角橙红徽标
    cx0 = max(0, int(tgt.clicks[0]["x"]) - 90)
    cy0 = max(0, int(tgt.clicks[0]["y"]) - 90)
    near = img_after.crop((cx0, cy0, cx0 + 180, cy0 + 180))
    blueish2 = sum(1 for c in near.getdata() if c[2] > 170 and c[0] < 120)
    check("成品图里出现蓝色标识", blueish2 > 60, "blue=%d" % blueish2)
    # 复原成默认色，避免污染后面别的测试
    render.rebake_all(ed.guide, render.marker_options({"marker_color": "#e74c3c"}))

    ed.close()
    g.delete()
    print("\n%s" % ("CANVAS TEST OK" if not FAILS else "FAILED: %s" % FAILS))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
