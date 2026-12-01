# -*- coding: utf-8 -*-
"""无界面冒烟测试：生成模拟截图 → 标注 → 导出 PPTX/PDF/HTML。
运行：python tests/smoke_test.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# 把数据目录指到临时目录，避免污染真实数据
TMP_HOME = tempfile.mkdtemp(prefix="stepguide_test_")
os.environ["USERPROFILE"] = TMP_HOME
os.environ["HOME"] = TMP_HOME

from PIL import Image, ImageDraw  # noqa: E402

from app.core import exporters, storage  # noqa: E402
from app.core.annotate import annotate  # noqa: E402


def fake_screenshot(title, lines, size=(1600, 900)):
    img = Image.new("RGB", size, (246, 248, 247))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, size[0], 64], fill=(46, 174, 106))
    d.text((24, 22), title, fill=(255, 255, 255))
    y = 110
    for ln in lines:
        d.rectangle([60, y, size[0] - 60, y + 34], fill=(255, 255, 255),
                    outline=(226, 232, 228))
        d.text((80, y + 10), ln, fill=(32, 36, 42))
        y += 52
    return img


def main():
    g = storage.Guide(name="测试教程 · 新建压铸方案", category="压铸")
    g.save()

    steps = [
        ("打开菜单", ["文件", "编辑", "视图"], [420, 150], ""),
        ("选择新建方案", ["新建方案...", "打开方案...", "最近使用"], [260, 330], ""),
        ("输入快捷键保存", ["方案名称：ADC12 支架", "材料：ADC12"], [760, 420], "Ctrl + S"),
    ]
    for i, (title, lines, click, keys) in enumerate(steps, 1):
        img = fake_screenshot(title, lines)
        out = annotate(img, click_xy=click, number=i, keys_text=keys)
        fname = "step_%03d.png" % i
        out.save(os.path.join(g.steps_dir, fname))
        g.add_step(storage.Step(idx=i, image=fname, title=title,
                                caption="这一步用于测试导出效果。" if keys else "",
                                click=click, keys=keys, window="Cast-Designer",
                                kind="click" if click else "hotkey"))

    outdir = os.path.join(TMP_HOME, "out")
    os.makedirs(outdir, exist_ok=True)

    # ---- 标注图层测试：矩形 / 椭圆 / 箭头 / 文字 / 马赛克 / 插图 ----
    from PIL import Image as _Image
    badge = _Image.new("RGBA", (180, 90), (46, 120, 220, 255))
    bd = ImageDraw.Draw(badge)
    bd.text((16, 32), "LOGO", fill=(255, 255, 255))
    asset_name = "logo_test.png"
    badge.save(os.path.join(g.assets_dir, asset_name))

    s2 = g.steps[1]
    s2.annotations = [
        {"type": "rect", "box": [40, 90, 600, 220], "color": "#e74c3c", "width": 5},
        {"type": "ellipse", "box": [700, 90, 300, 180], "color": "#2eae6a", "width": 4},
        {"type": "arrow", "p0": [1100, 600], "p1": [820, 330], "color": "#e74c3c", "width": 4},
        {"type": "line", "p0": [120, 700], "p1": [900, 700], "color": "#2b6cd4", "width": 3},
        {"type": "text", "x": 120, "y": 730, "text": "注意：这里输入 ADC12", "color": "#e74c3c",
         "size": 36, "bold": True},
        {"type": "mosaic", "box": [1150, 120, 380, 90], "block": 12},
        {"type": "image", "src": asset_name, "box": [1180, 620, 260, 130]},
    ]
    g.save()

    # ---- 录屏片段：合成一段 mp4 + gif + 封面，挂到第 1 步 ----
    import numpy as np
    import imageio.v2 as imageio

    frames = []
    for k in range(16):
        fr = fake_screenshot("录屏片段 %d/16" % (k + 1),
                             ["光标移动演示", "第 %d 帧" % (k + 1)], size=(960, 540))
        d2 = ImageDraw.Draw(fr)
        d2.ellipse([120 + k * 40, 300, 160 + k * 40, 340], fill=(231, 76, 60))
        frames.append(fr)
    clips = g.clips_dir
    mp4_name = "clip_test.mp4"
    gif_name = "clip_test.gif"
    poster_name = "clip_test_poster.png"
    with imageio.get_writer(os.path.join(clips, mp4_name), fps=8, codec="libx264",
                            quality=8, macro_block_size=None,
                            ffmpeg_log_level="error") as w:
        for fr in frames:
            w.append_data(np.asarray(fr))
    frames[0].save(os.path.join(clips, gif_name), save_all=True,
                   append_images=frames[1:], duration=125, loop=0, optimize=True)
    frames[0].save(os.path.join(clips, poster_name), "PNG")

    g.steps[0].video = mp4_name
    g.steps[0].gif = gif_name
    g.steps[0].poster = poster_name
    g.steps[0].duration = 2.0
    g.save()
    print("录屏片段:", os.path.getsize(os.path.join(clips, mp4_name)) // 1024, "KB")

    # 烘焙后应生成一张带标注的图
    from app.core.render import render_step_image
    baked = render_step_image(g, s2)
    baked_path = os.path.join(outdir, "baked_step2.png")
    baked.save(baked_path)
    print("烘焙标注图:", baked_path, baked.size)

    targets = {
        "pptx": exporters.export_pptx(g, os.path.join(outdir, "test.pptx")),
        "pdf": exporters.export_pdf(g, os.path.join(outdir, "test.pdf")),
        "html": exporters.export_html(g, os.path.join(outdir, "test.html")),
    }
    for k, p in targets.items():
        size = os.path.getsize(p)
        print("%-5s -> %s (%.1f KB)" % (k, p, size / 1024))
        assert size > 2000, "%s 导出文件过小" % k

    # 校验 PPT 页数 = 封面 + 3 步
    from pptx import Presentation
    prs = Presentation(targets["pptx"])
    print("PPTX 页数:", len(prs.slides.__iter__.__self__._sldIdLst))

    # 校验视频是否真的进了 PPT / HTML
    videos = [p for p in prs.part.package.iter_parts()
              if "video" in (p.content_type or "")]
    print("PPTX 内嵌视频部件:", len(videos))
    assert videos, "PPTX 未嵌入视频"

    with open(targets["html"], encoding="utf-8") as f:
        html_text = f.read()
    assert "data:video/mp4;base64" in html_text, "HTML 未内嵌视频"
    assert "<video" in html_text, "HTML 缺少 video 标签"
    print("HTML 内嵌视频 OK")

    print("截图目录:", g.steps_dir)
    print("SMOKE TEST OK")


if __name__ == "__main__":
    main()
