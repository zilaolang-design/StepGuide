# -*- coding: utf-8 -*-
"""录屏体积回归测试：确认编码参数真的把文件压下来了。

背景：v2.0 之前 `_FrameWriter` 给 imageio 传 quality=8，imageio 会把它换算成
`-crf 10`（近无损）——22 秒能录出 10MB。改成显式 CRF 之后，同样的画面应该小
3 倍以上，而界面文字仍然清楚。

跑法：.venv/Scripts/python.exe tests/encode_size_test.py
全部通过打印 "ALL OK"。
"""
import os
import shutil
import sys
import time
import tempfile

import imageio.v2 as imageio
import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import media  # noqa: E402
from app.core.recorder import _FrameWriter  # noqa: E402

OK = 0
FAIL = 0


def ok(cond, name, extra=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("  ok   %s%s" % (name, ("  ← " + str(extra)) if extra != "" else ""))
    else:
        FAIL += 1
        print("  FAIL %s%s" % (name, ("  ← " + str(extra)) if extra != "" else ""))


def _font(px):
    for p in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf"):
        if os.path.isfile(p):
            try:
                return ImageFont.truetype(p, px, index=0)
            except Exception:
                pass
    return ImageFont.load_default()


def fake_screen(w=1920, h=1080, i=0):
    """造一张像界面的图：浅底 + 一堆文字行 + 会动的光标块。"""
    img = Image.new("RGB", (w, h), (250, 250, 248))
    d = ImageDraw.Draw(img)
    f = _font(19)
    f2 = _font(15)
    d.rectangle([0, 0, w, 46], fill=(46, 174, 106))
    d.text((18, 14), "StepGuide 步骤宝 · 录屏体积测试", font=f, fill=(255, 255, 255))
    for r in range(28):
        y = 70 + r * 34
        d.text((60, y), "%02d  压铸料管费劳德数计算 · 低速多段速 · 高速转换位置"
                        " · 冲头速度曲线 · NADCA 标准校验" % r, font=f2, fill=(40, 44, 48))
        d.text((1500, y), "%d ms" % (r * 13), font=f2, fill=(120, 130, 126))
    # 移动元素：光标 + 一块滚动的高亮
    cx = 120 + (i * 37) % (w - 240)
    cy = 120 + (i * 19) % (h - 260)
    d.polygon([(cx, cy), (cx, cy + 26), (cx + 8, cy + 19), (cx + 18, cy + 30),
               (cx + 24, cy + 25), (cx + 14, cy + 14), (cx + 25, cy + 12)],
              fill=(30, 34, 38), outline=(255, 255, 255))
    d.rectangle([700, 200 + (i * 7) % 700, 1100, 240 + (i * 7) % 700],
                outline=(46, 174, 106), width=3)
    return img


def write(path, frames, fps, quality=None, output_params=None):
    kw = {"fps": fps, "codec": "libx264", "macro_block_size": None,
          "ffmpeg_log_level": "error"}
    if quality is not None:
        kw["quality"] = quality
    if output_params:
        kw["quality"] = None
        kw["output_params"] = output_params
    wr = imageio.get_writer(path, **kw)
    for fr in frames:
        wr.append_data(np.asarray(fr))
    wr.close()
    return os.path.getsize(path) if os.path.isfile(path) else 0


def main():
    print("=" * 66)
    print("录屏体积 / 编码参数 回归测试")
    print("=" * 66)
    tmp = tempfile.mkdtemp(prefix="sg_enc_")
    try:
        # ---------- 1. 档位表 ----------
        print("\n[1] 画质档位")
        q = media.quality_of({})
        ok(q["name"] == "balanced", "默认档位是均衡", q["name"])
        ok(q["width"] == 1600 and q["crf"] == 28, "均衡 = 1600 宽 / CRF 28", q)
        ok(media.quality_of({})["crf"] > media.quality_of(
            {"clip_quality": "sharp"})["crf"], "均衡比清晰档 CRF 更大（更省）")
        ok(media.quality_of({"clip_quality": "small"})["width"] == 1280,
           "体积优先 = 1280 宽")
        ok(media.quality_of({"clip_quality": "max"})["width"] == 0,
           "原画档 = 屏幕原尺寸")
        ok(media.quality_of({"clip_max_width": 1280})["width"] == 1280,
           "显式分辨率覆盖档位")
        ok(media.quality_of({"clip_quality": "乱写"})["name"] == "balanced",
           "未知档位回退到均衡")
        ok(media.quality_of({"clip_crf": 99})["crf"] == 34, "CRF 被夹到安全范围")
        ok(media.quality_of({"clip_quality": "max"})["crf"] == 20,
           "原画档仍是近无损 CRF 20（比旧版省一半）")
        ok(media.quality_of({"clip_quality": "small"})["fps"] == 10,
           "体积优先档带 10 帧上限")

        # ---------- 2. 编码参数 ----------
        print("\n[2] x264 参数")
        p = media.x264_params(28, 12)
        ok("-crf" in p and p[p.index("-crf") + 1] == "28", "带 -crf 28", p)
        ok("stillimage" in p, "带 tune stillimage（屏幕画面更省）")
        ok("veryfast" in p, "preset veryfast（写盘线程跟得上实时）")
        ok("+faststart" in p, "movflags +faststart（网页边下边播）")
        ok(p[p.index("-g") + 1] == "24", "关键帧 = 2×fps")

        # ---------- 3. 实测体积 ----------
        print("\n[3] 同画面两种编码对比（模拟界面 + 移动光标）")
        fps, n = 12, 24
        frames = [fake_screen(i=i) for i in range(n)]
        small = [f.resize((1600, 900), Image.LANCZOS) for f in frames]

        old = write(os.path.join(tmp, "old_crf10.mp4"), frames, fps, quality=8)
        new = write(os.path.join(tmp, "new_bal.mp4"), small, fps,
                    output_params=media.x264_params(28, fps))
        ratio = (old / float(new)) if new else 0
        ok(old > 0 and new > 0, "两版都编码成功",
           "旧 %s / 新 %s" % (old, new))
        ok(ratio >= 2.5, "均衡档至少省 2.5 倍（真实桌面录屏实测 4~5 倍）",
           "×%.2f" % ratio)

        # 原尺寸 + CRF 27：证明拉开差距的主要是 CRF，不只是缩分辨率
        new_full = write(os.path.join(tmp, "new_full.mp4"), frames, fps,
                         output_params=media.x264_params(28, fps))
        ratio2 = (old / float(new_full)) if new_full else 0
        ok(ratio2 >= 2.2, "同分辨率下 CRF 27 也至少省 2 倍", "×%.2f" % ratio2)
        ok(ratio > ratio2, "再叠加 1600 宽会更省", "×%.2f > ×%.2f" % (ratio, ratio2))

        # ---------- 4. 老片段原地瘦身 ----------
        print("\n[4] 历史片段原地瘦身")
        big = os.path.join(tmp, cliplib_name())
        shutil.copyfile(os.path.join(tmp, "old_crf10.mp4"), big)
        before = os.path.getsize(big)
        # 直接走 transcode（shrink 内部就是这么做的）
        out = os.path.join(tmp, "slim.mp4")
        ok(media.transcode(big, out, width=1600, crf=28), "重编码成功")
        ok(os.path.getsize(out) < before * 0.5, "瘦身版不到原来一半",
           "%d → %d" % (before, os.path.getsize(out)))
        info = media.probe_video(out)
        ok(info["w"] == 1600 and info["fps"] == fps, "瘦身后宽高/帧率正确", info)
        ok(info["seconds"] > 1.0, "时长没丢", info["seconds"])

        # ---------- 5. 录制器写盘 ----------
        print("\n[5] _FrameWriter 走显式 CRF")
        path = os.path.join(tmp, "writer.mp4")
        wr = _FrameWriter(path, fps, crf=28)
        wr.start()
        for f in small:
            wr.push(np.asarray(f.convert("RGB")))
            time.sleep(1.0 / fps)      # 按真实录制节奏喂帧（队列满才丢帧）
        wr.close(timeout=90)
        size = os.path.getsize(path) if os.path.isfile(path) else 0
        ok(wr.frames >= n - 2, "帧基本都写进去了", "%d/%d，丢 %d"
           % (wr.frames, n, wr.dropped))
        ok(not wr.error, "没报错", wr.error)
        ok(size > 0 and size < old * 0.7, "写盘线程产出的文件也不到旧版 70%",
           "%d vs %d" % (size, old))
        ok(media.probe_video(path)["w"] == 1600, "写盘线程按传入帧尺寸编码")

        # 不传 crf 时保持老行为（兼容）
        wr2 = _FrameWriter(os.path.join(tmp, "writer_old.mp4"), fps)
        ok(wr2.crf == 0, "crf=0 时回退到 imageio 的 quality 档位")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 66)
    print("通过 %d 项，失败 %d 项" % (OK, FAIL))
    if FAIL == 0:
        print("ALL OK")
    return 1 if FAIL else 0


def cliplib_name():
    return "clip_test_big.mp4"


if __name__ == "__main__":
    sys.exit(main())
