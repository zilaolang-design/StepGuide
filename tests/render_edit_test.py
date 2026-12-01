# -*- coding: utf-8 -*-
"""EDL → mp4 渲染的回归（P4）。

用**合成片**验，不靠肉眼：
  - 造一段 6 秒的 红→绿→蓝（各 2 秒）视频，剪掉 1~2 秒；
  - 逐帧取色，验证"剪完后 1.5 秒处是绿色"（源里那是 2.5 秒的位置）；
  - 变速 2 倍后 0.8 秒处仍是红色（源里的 1.6 秒），且总时长 5 秒。

另外钉住三件容易错的事：
  1. `atempo` 超出 0.5~2.0 必须串联（4 倍速要两个 2.0，否则音画越走越偏）；
  2. 没有剪刀/变速/镜头时**不重编码**（直接拷流，省时间也不掉画质）；
  3. 剪光了要明确报错，不能产出 0 字节文件。

镜头单独用第 7 段量：白底正中放一个 40×40 黑块，放大 2 倍黑块就该变 80×80。
这是唯一能"看见" zoompan 是否真的作用在画面上的办法 —— 纯色片量不出来。
"""
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_render_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from app.core import edits as E, media, render_edit as R  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-56s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def near(a, b, tol=0.18):
    return abs(a - b) <= tol


def make_src(path, with_audio=True):
    """6 秒：0~2 红、2~4 绿、4~6 蓝。"""
    exe = media.ffmpeg_exe()
    args = [exe, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=red:s=320x240:d=2:r=30",
            "-f", "lavfi", "-i", "color=c=lime:s=320x240:d=2:r=30",
            "-f", "lavfi", "-i", "color=c=blue:s=320x240:d=2:r=30"]
    if with_audio:
        args += ["-f", "lavfi", "-i", "sine=frequency=440:duration=6"]
    args += ["-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
             "-map", "[v]", "-pix_fmt", "yuv420p"]
    if with_audio:
        args += ["-map", "3:a", "-shortest"]
    args += [path]
    subprocess.run(args, capture_output=True)
    return path


def color_at(video, t):
    """取某一时刻的平均色（R,G,B）。"""
    p = os.path.join(TMP, "probe.png")
    subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
                    "-y", "-ss", str(t), "-i", video, "-frames:v", "1", p],
                   capture_output=True)
    try:
        a = np.array(Image.open(p).convert("RGB").resize((8, 8)))
    except Exception:
        return (255, 255, 255)
    return tuple(int(v) for v in a.reshape(-1, 3).mean(axis=0))


def is_red(c):
    return c[0] > 180 and c[1] < 90 and c[2] < 90


def is_green(c):
    return c[1] > 180 and c[0] < 90 and c[2] < 90


def is_blue(c):
    return c[2] > 180 and c[0] < 90 and c[1] < 90


def make_block_src(path):
    """6 秒白底 + 正中 40×40 黑块（30fps）。

    用来量镜头：zoompan 是"裁一块再拉回来"，所以放大 2 倍时黑块应该变成
    80×80 左右。纯色片量不出这个，必须有个已知尺寸的图形。
    """
    subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
                    "-y", "-f", "lavfi",
                    "-i", "color=c=white:s=320x240:d=6:r=30",
                    "-vf", "drawbox=x=140:y=100:w=40:h=40:color=black:t=fill",
                    "-pix_fmt", "yuv420p", path], capture_output=True)
    return path


def block_bbox(video, t):
    """量某一时刻黑块的 (x, y, w, h)；量不到返回全 0。"""
    p = os.path.join(TMP, "probe_block.png")
    subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
                    "-y", "-ss", str(t), "-i", video, "-frames:v", "1", p],
                   capture_output=True)
    try:
        a = np.array(Image.open(p).convert("L"))
    except Exception:
        return (0, 0, 0, 0)
    mask = a < 100
    if not mask.any():
        return (0, 0, 0, 0)
    ys, xs = np.where(mask)
    return (int(xs.min()), int(ys.min()),
            int(xs.max() - xs.min() + 1), int(ys.max() - ys.min() + 1))


def test_atempo():
    print("== 1. atempo 串联（超范围必须拆）==")
    check("1.5 倍 → 单个", R.atempo_chain(1.5) == [1.5], str(R.atempo_chain(1.5)))
    check("2 倍 → 单个", R.atempo_chain(2) == [2.0])
    check("4 倍 → 两个 2.0", R.atempo_chain(4) == [2.0, 2.0],
          str(R.atempo_chain(4)))
    check("0.5 倍 → 单个", R.atempo_chain(0.5) == [0.5])
    check("0.25 倍 → 两个 0.5", R.atempo_chain(0.25) == [0.5, 0.5],
          str(R.atempo_chain(0.25)))
    prod = 1.0
    for p in R.atempo_chain(3.7):
        prod *= p
    check("串联后的乘积等于原倍率", abs(prod - 3.7) < 1e-6, "%.4f" % prod)


def test_filter_string():
    print("== 2. 滤镜串构造（不跑 ffmpeg 也能核对）==")
    ed = E.Edits(10.0)
    ed.add_cut(2.0, 4.0)
    f, n, dur = R.build_filter(ed)
    check("剪一刀 → 两段", n == 2, str(n))
    check("预计输出 8 秒", near(dur, 8.0, 0.01), "%.2f" % dur)
    check("洞没有出现在任何 trim 里",
          "start=2.000:end=4.000" not in f, "（剪掉的区间不该被 trim）")
    check("video 和 audio 都按段 trim",
          f.count("[0:v]trim") == 2 and f.count("[0:a]atrim") == 2)
    check("最后 concat 两个流",
          "concat=n=2:v=1:a=1[outv][outa]" in f)

    ed2 = E.Edits(6.0)
    ed2.set_speed(0.0, 2.0, 4.0)
    f2, _n, d2 = R.build_filter(ed2)
    check("4 倍速在视频侧写成 /4", "setpts=(PTS-STARTPTS)/4.0000" in f2)
    check("4 倍速在音频侧串两个 atempo", "atempo=2,atempo=2" in f2, f2[:160])
    check("变速后预计 4.5 秒（6-2+2/4）", near(d2, 6 - 2 + 2 / 4.0, 0.01), "%.2f" % d2)

    f3, _n, _d = R.build_filter(E.Edits(5.0), has_audio=False)
    check("无音轨时不生成 [0:a]", "[0:a]" not in f3 and "concat=n=1:v=1:a=0" in f3)


def test_cut_render():
    print("== 3. 真渲染：剪一刀，内容必须对位 ==")
    src = make_src(os.path.join(TMP, "src.mp4"))
    info = media.probe_video(src)
    check("合成片 6 秒有音轨", near(info["seconds"], 6.0, 0.1)
          and info["audio"], str(info["seconds"]))

    ed = E.Edits(info["seconds"])
    ed.add_cut(1.0, 2.0, reason="空转")
    out = os.path.join(TMP, "out_cut.mp4")
    res = R.render(src, out, ed, crf=20)
    check("渲染成功", res["ok"], res.get("msg", ""))
    check("产物存在且非空", os.path.isfile(out) and os.path.getsize(out) > 2000)
    oi = media.probe_video(out)
    check("输出约 5 秒", near(oi["seconds"], 5.0), "%.2f" % oi["seconds"])
    check("音轨保住了", oi["audio"])
    check("0.5 秒处仍是红", is_red(color_at(out, 0.5)), str(color_at(out, 0.5)))
    check("1.5 秒处已是绿（源里 2.5 秒的位置）",
          is_green(color_at(out, 1.5)), str(color_at(out, 1.5)))
    check("4.0 秒处是蓝", is_blue(color_at(out, 4.0)), str(color_at(out, 4.0)))
    check("没有留下 .part 中间文件",
          not any(x.endswith(".part.mp4") for x in os.listdir(TMP)),
          str(os.listdir(TMP)))


def test_speed_render():
    print("== 4. 真渲染：2 倍速 ==")
    src = os.path.join(TMP, "src.mp4")
    ed = E.Edits(6.0)
    ed.set_speed(0.0, 2.0, 2.0, reason="快放")
    out = os.path.join(TMP, "out_spd.mp4")
    res = R.render(src, out, ed)
    check("渲染成功", res["ok"], res.get("msg", ""))
    oi = media.probe_video(out)
    check("时长约 5 秒（2 秒压成 1 秒）", near(oi["seconds"], 5.0),
          "%.2f" % oi["seconds"])
    check("0.8 秒处还是红（源 1.6 秒）", is_red(color_at(out, 0.8)),
          str(color_at(out, 0.8)))
    # 别踩 3.0 —— 那正好是绿/蓝的段边界，ffmpeg 7 和 9 的取整会差一帧
    check("2.8 秒处还是绿（源 2~4 的段）", is_green(color_at(out, 2.8)),
          str(color_at(out, 2.8)))
    check("3.2 秒处已是蓝", is_blue(color_at(out, 3.2)), str(color_at(out, 3.2)))


def test_passthrough_and_edges():
    print("== 5. 不剪就拷流 / 边界情况 ==")
    src = os.path.join(TMP, "src.mp4")
    out = os.path.join(TMP, "out_copy.mp4")
    res = R.render(src, out, E.Edits(6.0))
    check("没有剪刀时成功", res["ok"], res.get("msg", ""))
    check("说明写的是直接复制", "复制" in res["msg"], res["msg"])
    check("文件大小与源一致（真的没重编码）",
          os.path.getsize(out) == os.path.getsize(src),
          "%d vs %d" % (os.path.getsize(out), os.path.getsize(src)))

    ed = E.Edits(6.0)
    ed.add_cut(0.0, 6.0)
    r2 = R.render(src, os.path.join(TMP, "out_none.mp4"), ed)
    check("全剪光要报错而不是产出空文件",
          r2["ok"] is False and "没有内容" in r2["msg"], r2["msg"])

    r3 = R.render(os.path.join(TMP, "nope.mp4"), os.path.join(TMP, "x.mp4"),
                  E.Edits(1.0))
    check("源文件不存在时报错", r3["ok"] is False and "不存在" in r3["msg"])

    # 无音轨的源也必须能渲染（很多截图式录屏没有声音）
    silent = make_src(os.path.join(TMP, "silent.mp4"), with_audio=False)
    ed2 = E.Edits(6.0)
    ed2.add_cut(1.0, 2.0)
    r4 = R.render(silent, os.path.join(TMP, "out_mute.mp4"), ed2)
    check("无音轨源也能剪", r4["ok"], r4.get("msg", ""))
    check("输出确实没有音轨",
          media.probe_video(os.path.join(TMP, "out_mute.mp4"))["audio"] is False)
    check("无音轨时视频侧照样剪对",
          is_green(color_at(os.path.join(TMP, "out_mute.mp4"), 1.5)))

    # 镜头会改画面 → 必须重编码，不能再拷流（否则镜头等于没加）
    edz = E.Edits(6.0)
    edz.add_zoom(1.0, 2.5, scale=1.5)
    outz = os.path.join(TMP, "out_zoomonly.mp4")
    rz = R.render(src, outz, edz)
    check("只有镜头时也能导出（不报错）", rz["ok"], rz.get("msg", ""))
    check("只有镜头也会重编码（不是拷流）",
          "复制" not in rz["msg"], rz["msg"])
    check("文件大小变了（说明真的重编码了）",
          os.path.getsize(outz) != os.path.getsize(src),
          "%d vs %d" % (os.path.getsize(outz), os.path.getsize(src)))
    check("尺寸能读到 → 不该有 warn", not rz.get("warn"), str(rz.get("warn")))
    check("时长没被 zoompan 改掉（仍是 6 秒左右）",
          near(media.probe_video(outz)["seconds"], 6.0, 0.25),
          "%.2f" % media.probe_video(outz)["seconds"])


def test_multiple_cuts():
    print("== 6. 多刀连剪（段数多了也要对位）==")
    src = os.path.join(TMP, "src.mp4")
    ed = E.Edits(6.0)
    ed.add_cut(0.5, 1.0, reason="a")
    ed.add_cut(2.5, 3.0, reason="b")
    ed.add_cut(5.2, 5.8, reason="c")
    out = os.path.join(TMP, "out_multi.mp4")
    res = R.render(src, out, ed)
    check("渲染成功", res["ok"], res.get("msg", ""))
    oi = media.probe_video(out)
    expect = 6.0 - 0.5 - 0.5 - 0.6
    check("时长 = 4.4 秒", near(oi["seconds"], expect), "%.2f" % oi["seconds"])
    # 源 1.0~2.5 是红（0.5~1.0 被剪）→ 输出 0.5~2.0 应是红
    check("0.8 秒处仍是红", is_red(color_at(out, 0.8)), str(color_at(out, 0.8)))
    check("2.5 秒处已是绿（源 3.0 之后）", is_green(color_at(out, 2.6)),
          str(color_at(out, 2.6)))


def test_zoom_render():
    print("== 7. 真渲染：镜头（zoompan）按时间推近再拉回 ==")
    src = make_block_src(os.path.join(TMP, "block.mp4"))
    b0 = block_bbox(src, 1.0)
    check("合成片里黑块本来是 40×40", near(b0[2], 40, 5) and near(b0[3], 40, 5),
          str(b0))

    ed = E.Edits(6.0)
    ed.add_zoom(2.0, 3.0, cx=0.5, cy=0.5, scale=2.0, reason="强调")
    out = os.path.join(TMP, "out_zoom.mp4")
    res = R.render(src, out, ed)
    check("渲染成功", res["ok"], res.get("msg", ""))
    check("镜头要切成 3 段（推镜前/中/拉回后）",
          res.get("segments") == 3, str(res.get("segments")))
    check("时长仍是 6 秒（zoompan 不加 fps 会变成 7.2 秒）",
          near(media.probe_video(out)["seconds"], 6.0, 0.25),
          "%.2f" % media.probe_video(out)["seconds"])

    before = block_bbox(out, 1.0)
    hold = block_bbox(out, 2.5)
    after = block_bbox(out, 5.0)
    check("推镜之前还是原尺寸", near(before[2], 40, 8), str(before))
    check("保持段放大到约 80×80", near(hold[2], 80, 8) and near(hold[3], 80, 8),
          str(hold))
    check("拉回之后复原", near(after[2], 40, 8), str(after))
    check("镜头是绕画面中心放大的（黑块中心不跑）",
          near(hold[0] + hold[2] / 2.0, 160, 12)
          and near(hold[1] + hold[3] / 2.0, 120, 12),
          "中心 (%.0f, %.0f)" % (hold[0] + hold[2] / 2.0,
                                 hold[1] + hold[3] / 2.0))

    # 不看画面也要能核对表达式：不能出现 `t=`（zoompan 会报 -22）
    f, n, _d = R.build_filter(ed, src={"w": 320, "h": 240, "fps": 30})
    check("滤镜串里有 zoompan", "zoompan=" in f)
    check("s 用的是输入尺寸（不能改尺寸，否则 concat 失败）",
          "s=320x240" in f, f[f.find("zoompan"):f.find("zoompan") + 40])
    check("显式给了 fps", ":fps=30" in f)
    zs = f.split("z='", 1)[1].split("'", 1)[0]
    # 只认独立出现的 `t`：zoompan 不认它（rc=-22），但 time/if/lt 里的字母不影响
    check("表达式用 time，不用独立变量 t",
          "time" in zs and not re.search(r"(?<![a-zA-Z_])t(?![a-zA-Z_])", zs),
          zs[:60])

    # 读不到画面尺寸时必须明说镜头没渲染，不能静默丢
    f2, _n2, _d2 = R.build_filter(ed)
    check("没有 src 时不生成 zoompan（不会瞎猜尺寸）", "zoompan" not in f2)

    # 镜头时间用"标尺时间"（= 源时间轴，洞保留位置），所以剪了以后要换算：
    # 剪掉 0.5~1.5 后，成片 1.7 秒 = 源 2.7 秒 = 镜头保持段中间
    ed2 = E.Edits(6.0)
    ed2.add_cut(0.5, 1.5)
    ed2.add_zoom(2.2, 3.2, cx=0.5, cy=0.5, scale=2.0)
    out2 = os.path.join(TMP, "out_zoom_cut.mp4")
    r2 = R.render(src, out2, ed2)
    check("剪 + 镜头一起渲染成功", r2["ok"], r2.get("msg", ""))
    check("时长 = 5 秒（洞 1 秒）",
          near(media.probe_video(out2)["seconds"], 5.0, 0.25),
          "%.2f" % media.probe_video(out2)["seconds"])
    b2 = block_bbox(out2, 1.7)
    check("洞和镜头共存时保持段仍放大约 80×80", near(b2[2], 80, 10), str(b2))
    b3 = block_bbox(out2, 0.3)       # 源 0.3 秒，镜头还没开始
    check("洞前面的段落没被误放大", near(b3[2], 40, 8), str(b3))


def main():
    if not media.ffmpeg_exe():
        print("没有 ffmpeg，跳过")
        return 0
    for fn in (test_atempo, test_filter_string, test_cut_render,
               test_speed_render, test_passthrough_and_edges,
               test_multiple_cuts, test_zoom_render):
        fn()
    print()
    if FAILS:
        print("RENDER EDIT TEST FAILED:", len(FAILS), FAILS)
        return 1
    print("RENDER EDIT TEST OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
