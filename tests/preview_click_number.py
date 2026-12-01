# -*- coding: utf-8 -*-
"""预览图：点击编号「每页从 1 开始」——三页并排，看每页第一个都是 ①。

同时生成一张「改造前 vs 改造后」对照图，方便确认语义差异。
离屏渲染，使用临时目录，不动真实数据。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_prevnum_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from app.core import render, storage  # noqa: E402

OUT = os.path.dirname(os.path.abspath(__file__))
W, H = 1280, 720


def _font(size=14, bold=False):
    """优先用系统的微软雅黑，PIL 默认位图字体不含中文。"""
    cands = [r"C:\Windows\Fonts\msyhbd.ttc" if bold else r"C:\Windows\Fonts\msyh.ttc",
             r"C:\Windows\Fonts\msyh.ttc",
             r"C:\Windows\Fonts\simhei.ttf"]
    for p in cands:
        if os.path.isfile(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


FONT = _font(15)
FONT_B = _font(16, bold=True)



def fake_app(title, accent):
    """造一张"软件窗口"截图。"""
    img = Image.new("RGB", (W, H), (244, 246, 245))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, 40], fill=accent)
    d.rectangle([0, 40, 260, H], fill=(236, 240, 238))
    d.rectangle([300, 80, W - 40, H - 80], fill=(255, 255, 255),
                outline=(214, 220, 216), width=2)
    for i in range(4):
        d.rectangle([330, 120 + i * 90, 330 + 520, 175 + i * 90], fill=(232, 236, 234))
    d.text((330, 50), title, fill=(30, 40, 35), font=FONT)
    return img


def build_guide(pages):
    """pages = [(标题, 副色, [点坐标...]), ...]，返回烘焙好的 Guide。"""
    g = storage.Guide(name="编号演示", category="__preview__")
    g.save()
    for i, (title, accent, pts) in enumerate(pages, 1):
        name = "step_%03d.png" % i
        raw = "raw_%03d.png" % i
        img = fake_app(title, accent)
        img.save(os.path.join(g.steps_dir, raw))
        img.save(os.path.join(g.steps_dir, name))
        g.add_step(storage.Step(
            idx=i, image=name, raw=raw, title="步骤 %d" % i,
            clicks=[{"x": x, "y": y, "n": n} for n, (x, y) in enumerate(pts, 1)],
            canvas={"w": W, "h": H, "bg": "#ffffff"},
            shot_box=[0, 0, W, H]))
    render.rebake_all(g)
    return g


def strip(g, scale=0.42, label_h=34, gap=14):
    """把教程各页横排拼成一张长图，页上方写「第 N 页 编号 x,y,z」。"""
    tiles = []
    for s in g.steps:
        im = Image.open(g.image_path(s))
        tiles.append(im.resize((int(im.width * scale), int(im.height * scale)),
                               Image.LANCZOS))
    tw, th = tiles[0].size
    w = gap + len(tiles) * (tw + gap)
    canvas = Image.new("RGB", (w, th + label_h + gap * 2), (250, 251, 250))
    d = ImageDraw.Draw(canvas)
    for i, (t, s) in enumerate(zip(tiles, g.steps)):
        x = gap + i * (tw + gap)
        d.text((x + 4, gap - 4), "第 %d 页   编号 %s" % (
            i + 1, "/".join(str(c["n"]) for c in s.clicks) or "—"),
               fill=(60, 70, 65), font=FONT_B)
        canvas.paste(t, (x, label_h + gap))
    return canvas


def main():
    pages = [
        ("设置面板 — 打开首选项", (46, 174, 106),
         [(520, 200), (760, 300), (980, 420)]),
        ("导出对话框 — 选格式", (34, 118, 190),
         [(600, 260)]),
        ("保存位置 — 确认", (222, 82, 34),
         [(500, 300), (820, 380)]),
    ]
    new = build_guide(pages)
    img_new = strip(new)
    p_new = os.path.join(OUT, "preview_click_number.png")
    img_new.save(p_new)
    print("每页从 1 开始 -> %s  %dx%d" % (p_new, img_new.width, img_new.height))
    print("各页编号：%s" % [[c["n"] for c in s.clicks] for s in new.steps])

    # ---- 对照：模拟旧版"全教程连续"的编号 ----
    import json
    p = os.path.join(new.dir, "guide.json")
    with open(p, encoding="utf-8") as f:
        d = json.load(f)
    seq = 0
    for s in d["steps"]:
        for c in s["clicks"]:
            seq += 1
            c["n"] = seq
    with open(p, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    old = storage.Guide.load(new.guid)
    print("旧编号：%s" % [[c["n"] for c in s.clicks] for s in old.steps])
    # load 会自动迁移 -> 重新排成每页 1..k，这里为了出对照图，临时按旧值画
    for i, s in enumerate(old.steps):
        seqs = list(range(sum(len(x.clicks) for x in old.steps[:i]) + 1,
                          sum(len(x.clicks) for x in old.steps[:i + 1]) + 1))
        for c, n in zip(s.clicks, seqs):
            c["n"] = n
    render.rebake_all(old)
    img_old = strip(old)
    p_old = os.path.join(OUT, "preview_click_number_old.png")
    img_old.save(p_old)
    print("改造前（全教程连续）-> %s" % p_old)

    # 上下拼成一张对照
    cmp_img = Image.new("RGB", (max(img_old.width, img_new.width),
                                img_old.height + img_new.height + 60), (255, 255, 255))
    d2 = ImageDraw.Draw(cmp_img)
    d2.text((14, 8), "改造前：编号跨页连续，第 2 页从 4 开始", fill=(190, 60, 40), font=FONT_B)
    cmp_img.paste(img_old, (0, 28))
    d2.text((14, img_old.height + 36), "改造后：每页各自从 1 开始，不继承前页", fill=(30, 130, 80), font=FONT_B)
    cmp_img.paste(img_new, (0, img_old.height + 56))
    p_cmp = os.path.join(OUT, "preview_click_number_compare.png")
    cmp_img.save(p_cmp)
    print("对照图 -> %s  %dx%d" % (p_cmp, cmp_img.width, cmp_img.height))

    new.delete()
    old.delete()


if __name__ == "__main__":
    main()
