# -*- coding: utf-8 -*-
"""把 `edits.Edits` 渲染成真的 mp4（P4）。

思路：**逐段 trim + 变速，再 concat**
--------------------------------------
`Edits.segments()` 已经把源时间轴切成了"同质小段"（每段要么保留、要么是洞，
且整段共用一个速度倍率）。所以渲染只需要：

    洞 → 直接不输出这一段
    保留段 → trim=start..end → setpts 归零 → setpts/factor → fps 归一到目标帧率
    音频   → atrim 同理 → atempo（>2 或 <0.5 时串联多个）
    最后 concat 拼起来

**为什么不用 select/setpts 一把梭**：`select` 只能表达"哪些帧保留"，表达不了
"这一段 1.5 倍速、那一段 2 倍速"，也没法同步处理音频；而且表达式一长就没法
调试。分段虽然 filter 长一点，但每一段都能对着 `segments()` 逐条核对。

**为什么不用 concat demuxer（-f concat）**：那要求每段先单独编码落盘，一段
就是一个中间文件，既慢又会多一次压缩（正是 OpenScreen 明确避免的事）。

音频注意：`atempo` 单实例只接受 0.5~2.0，超出要串联（1.5 倍就一个，4 倍要
`atempo=2,atempo=2`）。少串一个，音画就会越走越偏。

镜头（zoom）注意：`zoompan` 一个实例只能表达一条时间曲线，所以 `render_spans()`
会按镜头包络把段再切细，保证每段最多一个镜头。镜头时间在 `edits` 里是
**标尺时间（源轴）**，段内秒由 `render_spans()` 换算好，这里不要自己算。
"""
import os
import shutil
import subprocess
import tempfile

from . import edits as E
from . import media

# 渲染用的默认值：跟"原生"档一致（不缩分辨率、CRF 20、跟随源帧率）
DEFAULT_CRF = 20
DEFAULT_PRESET = "medium"       # 导出比录制更值得花时间


def atempo_chain(factor):
    """把任意倍率拆成若干个 0.5~2.0 的 atempo。

    ffmpeg 的 atempo 单个实例只吃 0.5~2.0；4 倍速必须写两个 2.0。
    少于 1 倍同理（0.25 → 0.5,0.5）。
    """
    f = float(factor)
    if f <= 0:
        return []
    parts = []
    while f > 2.0 + 1e-9:
        parts.append(2.0)
        f /= 2.0
    while f < 0.5 - 1e-9:
        parts.append(0.5)
        f /= 0.5
    parts.append(round(f, 6))
    return parts


def build_filter(ed: E.Edits, fps=0.0, width=0, has_audio=True,
                 crf=DEFAULT_CRF, src=None):
    """生成 (filter_complex 字符串, 段数, 预计输出秒数)。

    纯字符串构造，不碰 ffmpeg —— 单测可以逐字符核对，不用等编码。
    `src` 传 {"w","h","fps"}（`media.probe_video` 的结果）才能渲染镜头：
    zoompan 要知道输入尺寸才能算出裁剪窗口。
    """
    spans = [s for s in ed.render_spans() if (s["b"] - s["a"]) > 0.02]
    if not spans:
        return "", 0, 0.0

    sw = int((src or {}).get("w") or 0)
    sh = int((src or {}).get("h") or 0)
    sfps = float((src or {}).get("fps") or 0) or 30.0
    out_fps = float(fps or sfps)

    chains = []
    pads = []
    out_dur = 0.0
    for i, sp in enumerate(spans):
        a, b, factor = sp["a"], sp["b"], sp["factor"]
        v = "[0:v]trim=start=%.3f:end=%.3f,setpts=PTS-STARTPTS" % (a, b)
        if abs(factor - 1.0) > 1e-6:
            v += ",setpts=(PTS-STARTPTS)/%.4f" % factor
        if fps and fps > 0:
            v += ",fps=%s" % _num(fps)
        if sp["zoom"] is not None and sw > 0 and sh > 0:
            v += "," + _zoompan(sp["zoom"], sw, sh, out_fps)
        if width and width > 0:
            # 只给宽，高度按比例并强制偶数（yuv420p 不接受奇数）
            v += (",scale=%d:-2:flags=lanczos" % int(width))
        v += ",format=yuv420p,setsar=1"
        chains.append("%s[v%d]" % (v, i))

        if has_audio:
            astr = "[0:a]atrim=start=%.3f:end=%.3f,asetpts=PTS-STARTPTS" % (a, b)
            if abs(factor - 1.0) > 1e-6:
                for piece in atempo_chain(factor):
                    astr += ",atempo=%s" % _num(piece)
            chains.append("%s[a%d]" % (astr, i))
            pads.append("[v%d][a%d]" % (i, i))
        else:
            pads.append("[v%d]" % i)

        out_dur += (b - a) / factor

    n = len(spans)
    if has_audio:
        chains.append("%sconcat=n=%d:v=1:a=1[outv][outa]" % ("".join(pads), n))
    else:
        chains.append("%sconcat=n=%d:v=1:a=0[outv]" % ("".join(pads), n))
    return ";".join(chains), n, out_dur


def _f(v):
    """表达式里的数字：一律带足够小数位，避免 1e-05 这种科学计数法。"""
    return ("%.5f" % float(v)).rstrip("0").rstrip(".") or "0"


def _sm(u):
    """smoothstep：0→0、1→1、两端导数为 0（缓入缓出，不生硬）。"""
    return "(%s*%s*(3-2*%s))" % (u, u, u)


def _zoom_expr(zc):
    """镜头倍率随**段内输出时间**变化的表达式（段内 `time` 从 0 开始）。

    `zc` 是 `edits.render_spans()` 给的 {scale, cx, cy, in0, in1, hold, out1}，
    四个时间都已经换算成段内秒了 —— 渲染层不再自己算时间轴，免得又算错一次。

    四段折线，用嵌套 if 从后往前拼：
        time < in0      → 1                      （还没开始推）
        in0..in1        → 1 + (S-1)·smoothstep    （推近）
        in1..hold       → S                      （保持）
        hold..out1      → S - (S-1)·smoothstep    （拉回）
        else            → 1
    这么拼（而不是反着写）是因为 if 的 else 分支只会往里套，不会出现
    条件顺序颠倒。
    """
    S = float(zc["scale"])
    D = S - 1.0
    in0, in1 = zc["in0"], zc["in1"]
    hold, out1 = zc["hold"], zc["out1"]

    expr = "1"
    if out1 - hold > 1e-6:
        u = "(time-%s)/%s" % (_f(hold), _f(out1 - hold))
        expr = "if(lt(time,%s),%s-%s*%s,%s)" % (
            _f(out1), _f(S), _f(D), _sm(u), expr)
    else:
        expr = "if(lt(time,%s),%s,%s)" % (_f(out1), _f(S), expr)
    expr = "if(lt(time,%s),%s,%s)" % (_f(hold), _f(S), expr)
    if in1 - in0 > 1e-6:
        u = "(time-%s)/%s" % (_f(in0), _f(in1 - in0))
        expr = "if(lt(time,%s),1+%s*%s,%s)" % (_f(in1), _f(D), _sm(u), expr)
        expr = "if(lt(time,%s),1,%s)" % (_f(in0), expr)
    return expr


def _zoompan(zc, w, h, fps):
    """把一个镜头变成 zoompan 滤镜。

    三个必须写对的点：
    1. `fps` 必须显式给 —— 不给的话 zoompan 默认按 25fps 重排时间戳，
       6 秒的片子会变成 7.2 秒（实测）。
    2. 表达式里能用的时间变量是 `time`，**不是 `t`**（`t` 会让 zoompan
       直接报 -22 退出）。
    3. `s` 必须是输入尺寸：zoompan 是"裁一块再拉回原尺寸"，输出尺寸一变，
       concat 就会因为尺寸不一致而失败。
    """
    cx = min(1.0, max(0.0, float(zc["cx"])))
    cy = min(1.0, max(0.0, float(zc["cy"])))
    zexpr = _zoom_expr(zc)
    xexpr = "clip(iw*%s-(iw/zoom)/2,0,iw-iw/zoom)" % _f(cx)
    yexpr = "clip(ih*%s-(ih/zoom)/2,0,ih-ih/zoom)" % _f(cy)
    return ("zoompan=z='%s':x='%s':y='%s':d=1:s=%dx%d:fps=%s"
            % (zexpr, xexpr, yexpr, w, h, _num(fps)))


def _num(v):
    """数字格式化：整数不带小数点，小数最多 4 位（filter 里别出现 1e-05）。"""
    f = float(v)
    if abs(f - round(f)) < 1e-9:
        return str(int(round(f)))
    return ("%.4f" % f).rstrip("0").rstrip(".")


def render(src, dst, ed: E.Edits, crf=DEFAULT_CRF, fps=0.0, width=0,
           detail=True, timeout=1800):
    """渲染。返回 dict：{ok, out, seconds, msg, filter}。

    - `fps=0` 跟随源帧率；`width=0` 不缩分辨率（OpenScreen 的口径）；
    - 没有任何剪刀/变速时**直接复制流**，不重编码（省时间也不掉画质）；
    - 失败不抛异常，把 ffmpeg 的 stderr 尾部带回去（用户能看懂哪一步错）。
    """
    if not src or not os.path.isfile(src):
        return {"ok": False, "msg": "源视频不存在：%s" % src}
    exe = media.ffmpeg_exe()
    if not exe:
        return {"ok": False, "msg": "找不到 ffmpeg"}

    info = media.probe_video(src)
    has_audio = bool(info.get("audio"))

    # 镜头要改画面，必须重编码；只有"没剪、没变速、也没镜头"才能拷流。
    warn = ""
    if ed.zooms and not (info.get("w") and info.get("h")):
        warn = "（读不到画面尺寸，%d 个镜头没渲染）" % len(ed.zooms)

    if not ed.cuts and not ed.speeds and not (ed.zooms and not warn):
        # 什么都没改：拷流，不重编码
        if os.path.abspath(src) != os.path.abspath(dst):
            try:
                shutil.copy2(src, dst)
            except Exception as ex:
                return {"ok": False, "msg": "复制失败：%s" % ex}
        return {"ok": True, "out": dst, "seconds": ed.duration,
                "msg": "未改动，直接复制" + warn, "warn": bool(warn),
                "filter": ""}

    fstr, n, out_dur = build_filter(ed, fps=fps, width=width,
                                    has_audio=has_audio, crf=crf,
                                    src={"w": info.get("w", 0),
                                         "h": info.get("h", 0),
                                         "fps": info.get("fps", 0)})
    if n == 0:
        return {"ok": False, "msg": "剪完没有内容了（所有区间都被剪掉）"}

    # filter 写文件：Windows 上 -filter_complex 里的冒号/反斜杠极易被命令行
    # 解析吃掉（路径里一有 "C:" 就完蛋）。写脚本文件一劳永逸。
    fd, fpath = tempfile.mkstemp(prefix="sgfilter_", suffix=".txt")
    os.close(fd)
    tmp_out = dst + ".part.mp4"
    # ffmpeg 8 起移除了 `-filter_complex_script`，换成 `-/filter_complex <文件>`
    # （"从文件读选项值"，7.0 就有了）。两种都试：老版本认旧语法，新版本认新
    # 语法 —— imageio-ffmpeg 随 pip 拉到哪个版本都别让导出直接废掉。
    # （2026-11-14 实测：imageio-ffmpeg 0.6.2 带 ffmpeg 9.0.2，旧语法直接
    #   "Unrecognized option"，StepGuide 旧 venv 是 7.1 没事。）
    filter_args = ["-filter_complex_script", fpath]
    try:
        with open(fpath, "w", encoding="utf-8") as f:
            f.write(fstr)

        def _base_args(fargs):
            args = [exe, "-hide_banner", "-loglevel", "error", "-y",
                    "-i", src,
                    *fargs,
                    "-map", "[outv]"]
            if has_audio:
                args += ["-map", "[outa]", "-c:a", "aac", "-b:a", "160k"]
            else:
                args += ["-an"]
            # GOP 长度按**输出**帧率算：跟随源帧率时用探测值，指定了就用指定的
            gop_fps = int(round(fps or info.get("fps") or 30))
            args += media.x264_params(int(crf), gop_fps, detail=detail)
            # preset 换成 medium：导出值得多花一点时间（x264_params 里是 veryfast）
            _swap_preset(args, DEFAULT_PRESET)
            args += [tmp_out]
            return args

        args = _base_args(filter_args)
        try:
            r = subprocess.run(args, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return {"ok": False, "msg": "渲染超时（%d 秒）" % timeout}
        err = (r.stderr or b"").decode("utf-8", "replace").strip()
        if r.returncode != 0 and "filter_complex_script" in err:
            # 老语法不认 → 换 ffmpeg 7+ 的新语法再试一次
            filter_args = ["-/filter_complex", fpath]
            args = _base_args(filter_args)
            try:
                r = subprocess.run(args, capture_output=True, timeout=timeout)
            except subprocess.TimeoutExpired:
                return {"ok": False, "msg": "渲染超时（%d 秒）" % timeout}
            err = (r.stderr or b"").decode("utf-8", "replace").strip()
        if r.returncode != 0 or not os.path.isfile(tmp_out):
            return {"ok": False, "msg": "ffmpeg 失败：%s" % (err[-400:] or
                                                            "退出码 %d" % r.returncode),
                    "filter": fstr}
        try:
            os.replace(tmp_out, dst)
        except Exception as ex:
            return {"ok": False, "msg": "写目标文件失败：%s" % ex}
        return {"ok": True, "out": dst, "seconds": round(out_dur, 3),
                "segments": n, "msg": "渲染完成" + warn, "warn": bool(warn),
                "filter": fstr}
    finally:
        for p in (fpath, tmp_out):
            try:
                if p and os.path.isfile(p):
                    os.remove(p)
            except Exception:
                pass


def _swap_preset(args, preset):
    """把 x264_params 里的 -preset 就地换掉（不在 media 里另开一套参数）。"""
    try:
        i = args.index("-preset")
        args[i + 1] = preset
    except (ValueError, IndexError):
        pass
