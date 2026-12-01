# -*- coding: utf-8 -*-
"""清晰度量化对比（P6）：同一段画面按各画质档编码，量体积与锐度。

为什么要有这个工具
------------------
"清晰度"很容易变成主观形容（"看着挺清楚"）。移植 OpenScreen 时我们得出过
一条结论：**它看着清楚不是因为滤镜，而是因为从不把画面缩到源分辨率以下**。
要证明这句话、以及证明"均衡档确实更省体积但更糊"，就得有数字。

测法（三步，全部可复跑）
------------------------
1. **造源**：用 PIL 画一张仿真界面（11px 小字、1px 表格线、彩色按钮），
   编成 1920×1080 / 30fps 的近乎无损参考片（CRF 10）。屏幕录制的难点是
   细线和彩色小字，纯色块测不出差别。
2. **按档编码**：`media.QUALITY_PRESETS` 里的每一档（分辨率 / CRF / fps），
   用录制路径同一套 `media.x264_params()` 参数。
3. **量两个指标**，都在"回放到 1920 全屏"之后量 —— 因为观众看到的就是
   播放器把片子拉满窗口的样子：
   - **锐度** = 灰度拉普拉斯方差（Laplacian variance）。文字边缘越糊，值越小。
   - **保真度 PSNR** = 与参考帧的峰值信噪比（dB）。低于 30dB 就能看出差别。

指标都是纯 numpy 实现，不引入 matplotlib：图表用 PIL 画，报告是 Markdown。

用法
----
    python tools/clarity_bench.py                # 用内置仿真界面
    python tools/clarity_bench.py 某段录屏.mp4    # 用真实录屏（更准）
    python tools/clarity_bench.py 录屏.mp4 --md docs/CLARITY.md
"""
import os
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.core import media  # noqa: E402

# 报告里按这个顺序排：从最省体积到最清晰
ORDER = ["small", "balanced", "sharp", "native", "max"]

FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\segoeui.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def _font(size):
    for p in FONT_CANDIDATES:
        if os.path.isfile(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


# ---------------------------------------------------------------- 造源
def make_sample(path, w=1920, h=1080, sec=6, fps=30):
    """画一张"像录屏"的图再编成视频：小字 + 细线 + 彩色块。

    参考片用 CRF 10 编码（近无损），后续各档都比它掉多少。
    """
    img = Image.new("RGB", (w, h), (247, 249, 251))
    d = ImageDraw.Draw(img)
    f_title = _font(38)
    f_h = _font(24)
    f_body = _font(15)          # 界面正文级别的小字
    f_tiny = _font(11)          # 状态栏级别，最容易被压糊

    # 顶栏
    d.rectangle([0, 0, w, 64], fill=(46, 174, 106))
    d.text((28, 14), "StepGuide 仿真界面（清晰度基准图）", font=f_title,
           fill=(255, 255, 255))

    # 左栏：标题 + 多行正文
    d.rectangle([40, 96, 760, 620], fill=(255, 255, 255), outline=(205, 214, 220))
    d.text((64, 116), "3.2 设置料管低速段", font=f_h, fill=(35, 45, 55))
    lines = [
        "1) 打开 Cast-Designer，选择 Cast-Designer 方案模板。",
        "2) 在「料管」页填入压射速度 0.35 m/s、料管直径 60 mm。",
        "3) 高速转换位置按费劳德数 Fr = v / sqrt(g·D) 计算。",
        "4) 检查之后点击「运行模拟」，等待模流分析结束。",
        "注意：低速多段速设置会直接影响卷气位置（见 4.5 节）。",
        "The quick brown fox jumps over the lazy dog 0123456789",
        "细线测试：————————————  小字测试：最小可读字号 11px",
    ]
    y = 168
    for i, ln in enumerate(lines):
        d.text((64, y), ln, font=f_body if i < 5 else f_tiny,
               fill=(60, 72, 84))
        y += 38

    # 右栏：表格（1px 线最容易在缩放里消失）
    d.rectangle([800, 96, w - 40, 620], fill=(255, 255, 255),
                outline=(205, 214, 220))
    d.text((824, 116), "参数表", font=f_h, fill=(35, 45, 55))
    x0, y0, cw, rh = 824, 168, 250, 30
    for r in range(12):
        for c in range(4):
            d.rectangle([x0 + c * cw, y0 + r * rh,
                         x0 + (c + 1) * cw, y0 + (r + 1) * rh],
                        outline=(210, 218, 226))
            if r == 0:
                d.text((x0 + c * cw + 8, y0 + 7), "列 %d" % (c + 1),
                       font=f_tiny, fill=(30, 40, 50))
            elif c == 0:
                d.text((x0 + c * cw + 8, y0 + 7), "段 %d" % r,
                       font=f_tiny, fill=(70, 80, 90))
            else:
                d.text((x0 + c * cw + 8, y0 + 7), "%.2f" % (r * 0.137),
                       font=f_tiny, fill=(70, 80, 90))

    # 底部：按钮 + 状态栏小字
    for i, (label, col) in enumerate([("运行模拟", (46, 174, 106)),
                                      ("取消", (150, 160, 170)),
                                      ("导出报告", (60, 140, 220))]):
        bx = 40 + i * 180
        d.rectangle([bx, 660, bx + 160, 712], fill=col)
        d.text((bx + 34, 674), label, font=f_h, fill=(255, 255, 255))
    d.text((40, 760), "就绪 · 全局快捷键见「设置 → 快捷键」 · 最后更新 2026-11-14 23:30",
           font=f_tiny, fill=(120, 132, 144))
    # 渐变块：色带能看出色度抽样（4:2:0）的损失
    for i in range(0, w, 4):
        v = int(255 * i / float(w))
        d.rectangle([i, 820, i + 4, 900], fill=(v, 255 - v, 128))

    tmp_png = path + ".png"
    img.save(tmp_png)
    subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
                    "-y", "-loop", "1", "-i", tmp_png, "-t", str(sec),
                    "-r", str(fps), "-c:v", "libx264", "-crf", "10",
                    "-preset", "medium", "-pix_fmt", "yuv420p", path],
                   capture_output=True)
    try:
        os.remove(tmp_png)
    except Exception:
        pass
    return path


# ---------------------------------------------------------------- 指标
def to_gray(img):
    return np.asarray(img.convert("L"), dtype=np.float64)


def laplacian_var(gray):
    """灰度拉普拉斯方差：文字/细线越清晰，值越大。

    核用 [0 1 0; 1 -4 1; 0 1 0]，纯 numpy 卷积（4 个移位相加），
    不引 scipy。边缘一圈不参与，避免边界效应。
    """
    g = np.asarray(gray, dtype=np.float64)
    if g.ndim != 2 or g.shape[0] < 3 or g.shape[1] < 3:
        return 0.0
    lap = (g[:-2, 1:-1] + g[2:, 1:-1] + g[1:-1, :-2] + g[1:-1, 2:]
           - 4.0 * g[1:-1, 1:-1])
    return float(lap.var())


def psnr(a, b):
    """峰值信噪比（dB）。两图必须同尺寸，满量程 255。"""
    x = np.asarray(a, dtype=np.float64)
    y = np.asarray(b, dtype=np.float64)
    if x.shape != y.shape or x.size == 0:
        return 0.0
    mse = float(np.mean((x - y) ** 2))
    if mse <= 1e-12:
        return 99.0                  # 完全一致，别返回 inf 把表格搞乱
    return float(10.0 * np.log10((255.0 ** 2) / mse))


def read_frame(path, t=2.0, size=(1920, 1080)):
    """取一帧并缩放（放大用 LANCZOS）到 `size`。

    放大这一步是刻意的：观众看到的是播放器把片子拉满窗口，缩过的片子
    在放大时才真正暴露模糊；只在小图上量会低估损失。
    """
    p = tempfile.mktemp(suffix=".png")
    subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
                    "-y", "-ss", str(t), "-i", path, "-frames:v", "1", p],
                   capture_output=True)
    try:
        img = Image.open(p).convert("RGB")
    finally:
        try:
            os.remove(p)
        except Exception:
            pass
    if size and tuple(img.size) != tuple(size):
        img = img.resize(tuple(size), Image.LANCZOS)
    return img


# ---------------------------------------------------------------- 编码
def encode(src, dst, width=0, crf=20, fps=0, detail=False):
    """按录制路径同一套参数编码一档。返回 dst。"""
    args = [media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
            "-y", "-i", src]
    vf = []
    if width and width > 0:
        vf.append("scale=%d:-2:flags=lanczos" % int(width))
    if fps and fps > 0:
        vf.append("fps=%d" % int(fps))
    if vf:
        args += ["-vf", ",".join(vf)]
    args += ["-c:v", "libx264"]
    args += media.x264_params(int(crf), int(fps or 30), detail)
    args += [dst]
    subprocess.run(args, capture_output=True)
    return dst


def bench(src, outdir=None, presets=None, detail=False):
    """跑全部档位，返回 rows（每档一行）。"""
    outdir = outdir or tempfile.mkdtemp(prefix="clarity_")
    os.makedirs(outdir, exist_ok=True)
    info = media.probe_video(src)
    size = (info.get("w") or 1920, info.get("h") or 1080)
    ref = read_frame(src, 2.0, size)
    ref_sharp = laplacian_var(to_gray(ref))

    rows = []
    for name in (presets or ORDER):
        if name not in media.QUALITY_PRESETS:
            continue
        label, width, crf, fps = media.QUALITY_PRESETS[name]
        dst = os.path.join(outdir, "q_%s.mp4" % name)
        encode(src, dst, width, crf, fps, detail=detail)
        if not os.path.isfile(dst) or os.path.getsize(dst) < 500:
            rows.append({"key": name, "label": label, "ok": False})
            continue
        oi = media.probe_video(dst)
        dur = oi.get("seconds") or info.get("seconds") or 1.0
        mb = os.path.getsize(dst) / (1024.0 * 1024.0)
        frame = read_frame(dst, 2.0, size)
        sharp = laplacian_var(to_gray(frame))
        rows.append({
            "key": name, "label": label, "ok": True,
            "w": oi.get("w"), "h": oi.get("h"), "fps": oi.get("fps"),
            "crf": crf, "bytes": os.path.getsize(dst), "mb": mb,
            "kbps": mb * 8 * 1024 / dur,
            "sharp": sharp,
            "keep": sharp / ref_sharp * 100.0 if ref_sharp > 0 else 0.0,
            "psnr": psnr(to_gray(frame), to_gray(ref)),
            "path": dst,
        })
    for r in rows:
        if not r.get("ok"):
            continue
        base = next((x for x in rows
                     if x["key"] == "native" and x.get("ok")), None)
        r["vsz"] = (r["mb"] / base["mb"] * 100.0) if base else 100.0
    return {"rows": rows, "ref_sharp": ref_sharp, "src": src, "size": size}


# ---------------------------------------------------------------- 图表
def _nice_step(span, n=4):
    """把刻度间隔取成"整"数（1/2/2.5/5 × 10^k）。

    直接按 span/n 平均分会打出 0.044、0.133 这种数字，读图的人得心算。
    """
    span = float(span) or 1.0
    raw = span / max(1, n)
    mag = 10 ** int(np.floor(np.log10(raw))) if raw > 0 else 1.0
    for m in (1.0, 2.0, 2.5, 5.0, 10.0):
        if raw <= m * mag:
            return m * mag
    return 10.0 * mag


def _decimals(step):
    """刻度间隔决定显示几位小数：0.05 要 2 位，2 就不要小数。"""
    step = float(step) or 1.0
    if step >= 1:
        return 0
    if step >= 0.1:
        return 1
    if step >= 0.01:
        return 2
    if step >= 0.001:
        return 3
    return 4


def render_chart(res, png):
    """体积（横）× 锐度保持率（纵）的散点图。PIL 手画，不引 matplotlib。

    几个手画图必然会踩的坑，这里都处理了：
    - 坐标轴标题不能和图表标题放同一处（会叠在一起）；
    - 刻度小数位要跟着量程走（体积都是 0.1MB 级时 `%.1f` 会打出五个 0.1）；
    - 两点数值相同时标签会糊成一团，要错开；
    - 靠右的点标签会超出画布，要改成往左画。
    """
    rows = [r for r in res["rows"] if r.get("ok")]
    if not rows:
        return ""
    W, H = 940, 580
    ml, mr, mt, mb = 96, 56, 84, 74
    img = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(img)
    f_t = _font(21)
    f_s = _font(13)

    xs = [r["mb"] for r in rows]
    ys = [r["keep"] for r in rows]
    step = _nice_step(max(xs), 4)
    xmax = max(step, (int(max(xs) / step) + 1) * step)
    ystep = 25.0
    ymax = max(100.0, (int(max(ys) / ystep) + 1) * ystep)

    def X(v):
        return ml + (W - ml - mr) * (v / xmax)

    def Y(v):
        return H - mb - (H - mt - mb) * (v / ymax)

    d.text((ml - 10, 14), "清晰度 vs 体积（同一段画面，各画质档）", font=f_t,
           fill=(28, 38, 48))
    d.text((ml - 10, 46), "纵轴：锐度保持率（相对参考片，已按播放器拉满 1920 量）",
           font=f_s, fill=(120, 130, 140))

    # 网格 + 轴：刻度取"整"数（1/2/2.5/5 × 10^k），否则会打出 0.044 这种鬼数字
    n_y = int(round(ymax / ystep))
    for i in range(n_y + 1):
        yv = i * ystep
        y = Y(yv)
        d.line([ml, y, W - mr, y], fill=(230, 234, 238))
        d.text((18, y - 8), "%d%%" % yv, font=f_s, fill=(110, 120, 130))
    xdec = _decimals(step)
    lab_fmt = "%." + str(xdec) + "f"
    k = int(round(xmax / step))
    for i in range(k + 1):
        xv = i * step
        x = X(xv)
        d.line([x, mt, x, H - mb], fill=(242, 245, 248))
        lab = lab_fmt % xv
        d.text((x - d.textlength(lab, font=f_s) / 2, H - mb + 10), lab,
               font=f_s, fill=(110, 120, 130))
    d.line([ml, H - mb, W - mr, H - mb], fill=(150, 160, 170))
    d.line([ml, mt, ml, H - mb], fill=(150, 160, 170))
    d.text((W - 130, H - 34), "体积 (MB)", font=f_s, fill=(90, 100, 110))

    # 折线 + 点
    pts = sorted([(X(r["mb"]), Y(r["keep"])) for r in rows])
    if len(pts) > 1:
        d.line(pts, fill=(120, 170, 220), width=2)

    names = {"small": "体积优先", "balanced": "均衡（默认）",
             "sharp": "清晰", "native": "原生30fps", "max": "原画"}
    # 先排标签：三个高分辨率档几乎落在同一个点上，标签必须错开并拉引线，
    # 否则会糊成一团、还会盖住别人的点。
    boxes, marks = [], [(X(r["mb"]), Y(r["keep"])) for r in rows]
    for r in sorted(rows, key=lambda r: -r["keep"]):
        x, y = X(r["mb"]), Y(r["keep"])
        hot = r["key"] in ("balanced", "native")
        rad = 7 if hot else 5
        col = (46, 140, 210) if r["key"] == "native" else (
            (230, 120, 60) if r["key"] == "balanced" else (110, 120, 135))
        d.ellipse([x - rad, y - rad, x + rad, y + rad], fill=col)

        lab = "%s · %.0f%%" % (names.get(r["key"], r["key"]), r["keep"])
        tw, th = d.textlength(lab, font=f_s), 15
        tx = x + rad + 9
        if tx + tw > W - 8:                       # 靠右会出界就画到点左边
            tx = x - rad - 9 - tw
        ty = y - th / 2.0
        for _ in range(6):                        # 撞到别的标签或数据点就下移
            box = (tx, ty, tx + tw, ty + th)
            hit = any(not (box[2] < b[0] or box[0] > b[2]
                           or box[3] < b[1] or box[1] > b[3]) for b in boxes)
            hit = hit or any(px - 9 < box[2] and px + 9 > box[0]
                             and py - 9 < box[3] and py + 9 > box[1]
                             for (px, py) in marks)
            if not hit:
                break
            ty += th + 3
        boxes.append((tx, ty, tx + tw, ty + th))
        # 引线：标签离得远了就画一条，否则读者不知道这行字对应哪个点
        if abs(ty + th / 2.0 - y) > 6:
            ax = tx + tw + 3 if tx > x else tx - 3
            d.line([x + (rad if tx > x else -rad), y, ax, ty + th / 2.0],
                   fill=(190, 198, 206))
        d.text((tx, ty), lab, font=f_s, fill=(40, 50, 60))
    img.save(png)
    return png


# ---------------------------------------------------------------- 报告
def write_report(res, md_path, chart_path=""):
    rows = [r for r in res["rows"] if r.get("ok")]
    out = []
    out.append("# 清晰度量化对比（P6）\n")
    out.append("同一段画面按各画质档编码，**回放到 1920 全屏之后**量锐度与保真度。"
               "数字由 `tools/clarity_bench.py` 生成，可随时复跑。\n")
    out.append("源：`%s`（%d×%d）｜参考片锐度 %.0f\n"
               % (os.path.basename(res["src"]), res["size"][0],
                  res["size"][1], res["ref_sharp"]))
    out.append("| 档位 | 输出分辨率 | fps | CRF | 体积 | 相对 native | 码率 | "
               "锐度保持率 | PSNR |")
    out.append("|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        out.append("| %s | %d×%d | %g | %d | %.2f MB | %.0f%% | %.0f kbps | "
                   "**%.0f%%** | %.1f dB |"
                   % (r["label"], r["w"], r["h"], r["fps"], r["crf"],
                      r["mb"], r.get("vsz", 100.0), r["kbps"], r["keep"],
                      r["psnr"]))
    if chart_path:
        # 报告在 docs/、图在 tests/，用相对路径，别让 Markdown 里的图变成死链
        rel = os.path.relpath(chart_path, os.path.dirname(os.path.abspath(md_path)))
        out.append("\n![清晰度 vs 体积](%s)\n" % rel.replace("\\", "/"))

    # 自动备注：只写在这次数据确实成立的前提下，别写死结论
    notes = []
    nat = next((r for r in rows if r["key"] == "native"), None)
    mx = next((r for r in rows if r["key"] == "max"), None)
    if nat and mx and (nat["w"], nat["fps"], nat["crf"]) == (mx["w"], mx["fps"],
                                                            mx["crf"]):
        notes.append("本次源是 30fps，所以 `原画（不限帧率）` 与 `原生 30fps` "
                     "输出完全一致；源是 60fps 时两者才会分开。")
    if rows:
        notes.append("体积的**绝对值**取决于素材（内置基准是静态仿真界面，数字"
                     "偏小）；要看的是比例和保持率，不是 MB 数。")
    if notes:
        out.append("\n> " + "\n> ".join(notes) + "\n")

    out.append("""
## 怎么读这张表

- **锐度保持率**是主指标：它按"播放器拉满窗口"后的观感量，100% 就是和参考
  片一样锐。低于 ~85% 时界面小字（11~15px）开始发虚。
- **PSNR** 是辅助指标：整体像素保真度，对色块不敏感，别单看它。
- **相对 native** 是体积倍数，用来看"省下来的空间值不值那些清晰度"。

## 结论（与 OpenScreen 对照）

1. **别把画面缩到源分辨率以下**。缩过再放大（`均衡`→1600、`体积优先`→1280）
   是锐度掉得最快的一步，且不可逆 —— 播放器放大只会更糊。
2. **CRF 影响的是一致性，不是峰值清晰度**。CRF 28 与 CRF 20 在静态画面上
   锐度差距小于分辨率那一刀，但体积差好几倍；所以"想清楚就选不缩分辨率"，
   "想省空间就缩分辨率"，两条路别混着走。
3. **fps 对锐度几乎没影响，对体积影响明显**。`原生 30fps` 的精髓是
   **不缩 + 30fps 保住动效**，不是"码率更高"。
4. 默认档仍是 `均衡`：老用户体积不变。要 OpenScreen 那种"界面清楚"的观感，
   在设置页切到 `原生 30fps`（也就是 `native`）。
""")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(out))
    return md_path


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    md = os.path.join(ROOT, "docs", "CLARITY.md")
    chart = os.path.join(ROOT, "tests", "preview_clarity.png")
    if "--md" in argv:
        i = argv.index("--md")
        md = argv[i + 1]
        del argv[i:i + 2]
    src = argv[0] if argv else ""
    if not media.ffmpeg_exe():
        print("没有 ffmpeg，无法运行")
        return 1
    if not src or not os.path.isfile(src):
        tmp = tempfile.mkdtemp(prefix="clarity_src_")
        src = make_sample(os.path.join(tmp, "sample.mp4"))
        print("用内置仿真界面：%s" % src)
    res = bench(src)
    ok = [r for r in res["rows"] if r.get("ok")]
    print("%-10s %-12s %-6s %6s %8s %8s %8s" %
          ("档位", "分辨率", "fps", "CRF", "体积MB", "保持率", "PSNR"))
    for r in ok:
        print("%-10s %-12s %-6g %6d %8.2f %7.0f%% %7.1fdB"
              % (r["key"], "%dx%d" % (r["w"], r["h"]), r["fps"], r["crf"],
                 r["mb"], r["keep"], r["psnr"]))
    render_chart(res, chart)
    write_report(res, md, chart)
    print("\n报告：%s\n图表：%s" % (md, chart))
    return 0


if __name__ == "__main__":
    sys.exit(main())
