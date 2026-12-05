# -*- coding: utf-8 -*-
"""性能诊断基准：用合成素材量化四个常见卡顿场景。

跑法（在项目根目录）：
    ./.venv/Scripts/python.exe tools/perf_bench.py

输出每一项耗时/吞吐，用来判断瓶颈在哪一层（抓屏 / 编码 / 渲染 / 导入）。
不碰用户真实教程数据，临时文件全放系统 temp。
"""
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_perf_")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.core import media  # noqa: E402

FF = media.ffmpeg_exe()


def human(t):
    return "%.2fs" % t if t < 60 else "%.1fm" % (t / 60)


def make_source(path, w=1920, h=1080, sec=10, fps=30):
    """造一段有文字/按钮/渐变的仿真界面片（比纯色更接近真实录屏编码难度）。"""
    args = [FF, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i",
            "nullsrc=s=%dx%d:d=%d:r=%d,geq="
            "r='80+40*sin(X/50)':g='120+60*cos(Y/60)':b='150+30*sin((X+Y)/80)'"
            % (w, h, sec, fps),
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
            "-pix_fmt", "yuv420p", path]
    subprocess.run(args, capture_output=True)
    return path


def bench_encode():
    """编码吞吐：默认档 balanced(1600/CRF28/12fps) vs native(源/CRF20/30fps)。"""
    print("\n== 1. 录制编码吞吐（10 秒仿真界面 → 不同画质档）==")
    src = make_source(os.path.join(TMP, "src.mp4"))
    q = media.quality_of({})
    cases = [("balanced 默认", q), ("native 原生30", media.quality_of({"clip_quality": "native"}))]
    for name, cfg in cases:
        dst = os.path.join(TMP, "enc_%s.mp4" % name.split()[0])
        t0 = time.time()
        args = [FF, "-y", "-hide_banner", "-loglevel", "error", "-i", src,
                "-vf", "scale=%d:-2" % cfg["width"] if cfg["width"] else "null",
                "-r", str(cfg["fps"] or 30), "-c:v", "libx264"]
        args += media.x264_params(cfg["crf"], cfg["fps"] or 30, detail=False)
        args += [dst]
        r = subprocess.run(args, capture_output=True)
        dt = time.time() - t0
        size = os.path.getsize(dst) / 1024 / 1024 if os.path.isfile(dst) else 0
        print("  %-16s 耗时 %-8s 实时倍率 %5.1fx  体积 %.1fMB  rc=%d"
              % (name, human(dt), 10 / dt if dt else 0, size, r.returncode))


def bench_render():
    """剪辑渲染：无剪辑(拷流) / 剪两刀 / 加镜头。"""
    print("\n== 2. 成片渲染（10 秒源）==")
    from app.core import edits as E
    from app.core.render_edit import render
    src = make_source(os.path.join(TMP, "rsrc.mp4"))
    cases = [
        ("无剪辑", E.Edits(10.0)),
        ("剪两刀", None),
        ("加镜头", None),
    ]
    for name, ed in cases:
        if ed is None:
            ed = E.Edits(10.0)
            if name == "剪两刀":
                ed.add_cut(2.0, 4.0, "bench")
                ed.add_cut(6.0, 7.0, "bench")
            else:
                ed.add_zoom(3.0, 5.0, scale=1.8)
        dst = os.path.join(TMP, "out_%s.mp4" % ("plain" if name == "无剪辑" else
                                               "cut" if name == "剪两刀" else "zoom"))
        t0 = time.time()
        try:
            r = render(src, dst, ed, timeout=180)
            dt = time.time() - t0
            print("  %-10s 耗时 %-8s 实时倍率 %5.1fx  %s"
                  % (name, human(dt), 10 / dt if dt else 0,
                     r.get("msg", "OK")[:40] if isinstance(r, dict) else "OK"))
        except Exception as exc:
            print("  %-10s 失败 %s" % (name, exc))


def bench_import():
    """模块导入耗时（启动慢常见根因）。"""
    print("\n== 3. 冷启动关键模块导入 ==")
    mods = [
        ("PySide6.QtWidgets", "from PySide6 import QtWidgets"),
        ("PySide6.QtMultimedia", "from PySide6 import QtMultimedia"),
        ("app.ui.main_window", "import app.ui.main_window"),
        ("app.ui.edit_page", "import app.ui.edit_page"),
        ("app.core.recorder", "import app.core.recorder"),
        ("numpy", "import numpy"),
    ]
    for name, code in mods:
        snippet = ("import sys;sys.path.insert(0,%r);"
                   "t=__import__('time').time();%s;"
                   "print('X%%.3f'%%(__import__('time').time()-t))" % (ROOT, code))
        r = subprocess.run([sys.executable, "-c", snippet],
                           capture_output=True, text=True, cwd=ROOT)
        val = [l for l in r.stdout.splitlines() if l.startswith("X")]
        print("  %-24s %s" % (name, (val[-1][1:] + "s") if val else "失败"))


if __name__ == "__main__":
    if not FF:
        sys.exit("没有 ffmpeg，无法跑基准")
    print("临时目录:", TMP)
    bench_encode()
    bench_render()
    bench_import()
    print("\n完成。")
