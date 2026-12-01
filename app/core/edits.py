# -*- coding: utf-8 -*-
"""剪辑文档模型：把"剪过的视频"表示成一份可读写的 JSON。

为什么单独一层（而不是直接写 ffmpeg filter）
------------------------------------------------
OpenScreen（`getopenscreen/openscreen`）的核心设计是让 *文档* 成为单一真相
来源，AI、时间线 UI、导出三条路都读写同一份数据。它把时间分成两个概念：

* **源时间（source time）**：录像自己的时钟。
* **成片时间（output time）**：观众看到的顺序，洞已经跳过、变速已经压缩。

关键约定（照抄它的语义，不自己发明）：

1. **三种剪辑全部用源时间**：`Cut`、`Speed`、`Zoom` 的 start/end 都是"录像
   第几秒"。用户拖时间线、AI 说"第 8 秒推近"、自动剪辑给出的洞 —— 全都指
   录像的同一根时钟，没有第二种坐标。
2. **裁剪不是删除，是"在标尺上打个洞"**。标尺（= 源时间轴）总长不变，洞里
   的内容不播。于是剪一刀，**后面所有镜头/变速的坐标都不用重算**；而且镜头
   仍然跟着它当初对准的那个画面走。
3. **成片时间只在播放器和导出里出现**，由 `output_duration()` / `virtual_of()`
   / `source_of()` 现算。**不要拿成片时间去调 `add_zoom`** —— 那会让镜头随
   剪刀漂移。

这条区分是本模块最容易写错的地方：早先 `render_spans()` 拿镜头时间去比成片
时间，一旦有洞，镜头就整体前移了。现在镜头时间的唯一解释是源秒。

模块内只做纯计算（不碰 Qt、不碰 ffmpeg），这样能被单测逐条钉住。
渲染层（`render_edit.py`）只需要读 `render_spans()`，别的都不碰。
"""
import uuid

# 太短的刀和太短的保留段都没有意义，反而会让播放器卡顿/爆音。
MIN_CUT = 0.08          # 短于 80ms 的剪刀直接丢弃
MIN_ZOOM = 0.30         # 镜头最短 0.3 秒（再短观众看不清）
EPS = 1e-6


def _new_id(prefix: str) -> str:
    return "%s_%s" % (prefix, uuid.uuid4().hex[:8])


def _clamp(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


class Cut:
    """一段被剪掉的内容（源时间，秒）。"""

    __slots__ = ("start", "end", "reason", "origin", "id")

    def __init__(self, start, end, reason="", origin="auto", id=None):
        self.start = float(start)
        self.end = float(end)
        self.reason = reason or ""
        self.origin = origin          # "auto" 自动提案 / "manual" 手动剪
        self.id = id or _new_id("cut")

    def to_dict(self):
        return {"id": self.id, "start": round(self.start, 3),
                "end": round(self.end, 3), "reason": self.reason,
                "origin": self.origin}

    @staticmethod
    def from_dict(d):
        return Cut(d.get("start", 0.0), d.get("end", 0.0),
                   reason=d.get("reason", ""), origin=d.get("origin", "auto"),
                   id=d.get("id"))

    def __repr__(self):
        return "Cut(%.2f-%.2f %s)" % (self.start, self.end, self.reason)


class Speed:
    """一段变速（源时间区间 + 倍率）。倍率 >1 是快放，<1 是慢放。"""

    __slots__ = ("start", "end", "factor", "reason", "id")

    def __init__(self, start, end, factor, reason="", id=None):
        self.start = float(start)
        self.end = float(end)
        self.factor = float(factor)
        self.reason = reason or ""
        self.id = id or _new_id("spd")

    def to_dict(self):
        return {"id": self.id, "start": round(self.start, 3),
                "end": round(self.end, 3), "factor": round(self.factor, 3),
                "reason": self.reason}

    @staticmethod
    def from_dict(d):
        return Speed(d.get("start", 0.0), d.get("end", 0.0),
                     d.get("factor", 1.0), reason=d.get("reason", ""),
                     id=d.get("id"))

    def __repr__(self):
        return "Speed(%.2f-%.2f x%.2f)" % (self.start, self.end, self.factor)


class Zoom:
    """一个镜头（源时间，秒）。中心用画面比例 0~1，缩放用倍数。

    `ease_in` / `ease_out` 是"片头片外"的过渡时长：镜头在 start 之前就
    开始推近、在 end 之后才拉回，否则一到切点画面会跳。
    """

    __slots__ = ("start", "end", "cx", "cy", "scale", "ease_in", "ease_out",
                 "reason", "id")

    def __init__(self, start, end, cx=0.5, cy=0.5, scale=1.5,
                 ease_in=0.34, ease_out=0.52, reason="", id=None):
        self.start = float(start)
        self.end = float(end)
        self.cx = _clamp(float(cx), 0.0, 1.0)
        self.cy = _clamp(float(cy), 0.0, 1.0)
        self.scale = max(1.0, float(scale))
        self.ease_in = max(0.0, float(ease_in))
        self.ease_out = max(0.0, float(ease_out))
        self.reason = reason or ""
        self.id = id or _new_id("zoom")

    def to_dict(self):
        return {"id": self.id, "start": round(self.start, 3),
                "end": round(self.end, 3), "cx": round(self.cx, 4),
                "cy": round(self.cy, 4), "scale": round(self.scale, 3),
                "ease_in": round(self.ease_in, 3),
                "ease_out": round(self.ease_out, 3), "reason": self.reason}

    @staticmethod
    def from_dict(d):
        return Zoom(d.get("start", 0.0), d.get("end", 0.0), d.get("cx", 0.5),
                    d.get("cy", 0.5), d.get("scale", 1.5),
                    d.get("ease_in", 0.34), d.get("ease_out", 0.52),
                    reason=d.get("reason", ""), id=d.get("id"))

    def __repr__(self):
        return "Zoom(%.2f-%.2f x%.2f @%.2f,%.2f)" % (
            self.start, self.end, self.scale, self.cx, self.cy)


class Edits:
    """一份剪辑（源时长 + 剪刀 + 变速 + 镜头）。"""

    def __init__(self, duration=0.0, cuts=None, speeds=None, zooms=None):
        self.duration = max(0.0, float(duration))
        self.cuts = list(cuts or [])
        self.speeds = list(speeds or [])
        self.zooms = list(zooms or [])

    # ------------------------------------------------------------------ 维护
    def normalize(self):
        """把三类数据修成合法状态：夹进 [0, duration]、合并重叠、丢掉碎片。

        为什么每次都修：AI 编辑 / 拖动 UI / 自动提案三条路都会往里塞区间，
        谁也不能保证合法。**在这里统一修，而不是在每个调用点各写一遍**。
        """
        d = self.duration
        # ---- 剪刀：夹紧、排序、合并重叠或相邻 ----
        cuts = []
        for c in self.cuts:
            a, b = sorted((_clamp(c.start, 0.0, d), _clamp(c.end, 0.0, d)))
            if b - a < MIN_CUT:
                continue
            c.start, c.end = a, b
            cuts.append(c)
        cuts.sort(key=lambda c: (c.start, c.end))
        merged = []
        for c in cuts:
            if merged and c.start <= merged[-1].end + EPS:
                # 重叠就并成一段，理由留第一条（用户看到的是"为什么剪这里"）
                if c.end > merged[-1].end:
                    merged[-1].end = c.end
                if c.reason and c.reason not in merged[-1].reason:
                    merged[-1].reason = (merged[-1].reason + "；" + c.reason
                                         ).strip("；")
            else:
                merged.append(c)
        self.cuts = merged

        # ---- 变速：夹紧、排序，重叠时后写的赢（用户后拖的那段说了算）----
        sp = []
        for s in self.speeds:
            a, b = sorted((_clamp(s.start, 0.0, d), _clamp(s.end, 0.0, d)))
            if b - a < MIN_CUT or abs(s.factor - 1.0) < 1e-3:
                continue                 # 1x 的变速段等于没写，别留在文档里
            s.start, s.end = a, b
            s.factor = _clamp(s.factor, 0.1, 10.0)
            sp.append(s)
        sp.sort(key=lambda s: (s.start, s.end))
        out = []
        for s in sp:
            if out and s.start < out[-1].end - EPS:
                out[-1].end = s.start      # 前一段被后一段截断
                if out[-1].end - out[-1].start < MIN_CUT:
                    out.pop()
            out.append(s)
        self.speeds = out

        # ---- 镜头：夹进**源**时长，保证时长足够 ----
        # 注意边界是 duration（源）不是 output_duration()（成片）：镜头时间是
        # 源秒，拿成片时长去夹会把靠后的镜头整段吃掉（42 秒的片子剪到 25.8 秒，
        # 33 秒处的镜头就会被夹成 0 长直接丢掉）。
        zs = []
        for z in self.zooms:
            a = _clamp(z.start, 0.0, d)
            b = _clamp(z.end, 0.0, d)
            if b - a < MIN_ZOOM:
                continue
            z.start, z.end = a, b
            zs.append(z)
        zs.sort(key=lambda z: z.start)
        self.zooms = zs
        return self

    # ------------------------------------------------------------------ 换算
    def segments(self):
        """把源时间轴切成"同质"小段：[(src_start, src_end, factor, kept), ...]。

        这是全模块的地基：`virtual_of` / `source_of` / 渲染 / 波形都从它派生，
        所以**只在这里算一次分界**，别处不许再各算一遍。
        """
        d = self.duration
        if d <= 0:
            return []
        marks = {0.0, d}
        for c in self.cuts:
            marks.add(_clamp(c.start, 0.0, d))
            marks.add(_clamp(c.end, 0.0, d))
        for s in self.speeds:
            marks.add(_clamp(s.start, 0.0, d))
            marks.add(_clamp(s.end, 0.0, d))
        xs = sorted(marks)
        segs = []
        for a, b in zip(xs, xs[1:]):
            if b - a < EPS:
                continue
            mid = (a + b) * 0.5
            cut = any(c.start <= mid < c.end for c in self.cuts)
            factor = 1.0
            for s in self.speeds:            # 已排序，后写的覆盖前面的
                if s.start <= mid < s.end:
                    factor = s.factor
            segs.append((a, b, factor, not cut))
        return segs

    def output_duration(self):
        """剪完之后的真实时长（秒）。"""
        total = 0.0
        for a, b, f, kept in self.segments():
            if kept:
                total += (b - a) / f
        return total

    def virtual_of(self, t):
        """源时间 → 成片时间（播放器进度条用的那个时间）。

        落在洞里就返回洞口的成片位置 —— 播放到洞口会停在同一帧。
        剪辑本身的坐标不要用这个，镜头/变速都是源时间。
        """
        t = _clamp(float(t), 0.0, self.duration)
        acc = 0.0
        for a, b, f, kept in self.segments():
            if t <= a:
                return acc
            if t < b:
                return acc if not kept else acc + (t - a) / f
            if kept:
                acc += (b - a) / f
        return acc

    def source_of(self, v):
        """成片时间 → 源时间（洞被跳过，所以可能不连续）。"""
        v = max(0.0, float(v))
        acc = 0.0
        for a, b, f, kept in self.segments():
            if not kept:
                continue
            span = (b - a) / f
            if v <= acc + span:
                return a + (v - acc) * f
            acc += span
        return self.duration

    def keep_intervals(self):
        """保留下来的源区间 [(start, end), ...]，用于渲染时按段 seek。"""
        return [(a, b) for a, b, _f, kept in self.segments() if kept and b - a > EPS]

    def render_spans(self):
        """给渲染用的最终分段：在 `segments()` 基础上按**镜头包络**再切细。

        为什么要在镜头边界再切：ffmpeg 的 `zoompan` 一个滤镜实例只能表达一条
        时间曲线。如果一段里跨了两个镜头，表达式就得嵌套到不可维护。切成
        "每段最多一个镜头"之后，每段的 z/x/y 表达式都只引用一个 Zoom，
        既好生成也好核对。

        包络（而不是 start/end）才是切点：镜头在 start 之前就开始推、在 end
        之后才拉回，切在 start 上会把推镜过程劈成两半。

        返回 [{a, b, factor, v0, v1, zoom}]：
        - a/b 是**源**时间（喂 trim）
        - v0/v1 是**输出**时间（成片里的秒数，已跳过洞、已按速度压过），
          只用于调试/核对总长，别拿它跟镜头时间比
        - zoom 为 None 表示这一段不放大；否则是个 dict：
          {scale, cx, cy, in0, in1, hold, out1}，**四个时间都是段内输出秒**
          （段内 ffmpeg 的 `time` 从 0 开始），可以直接喂 `_zoom_expr`。

        **镜头时间是"标尺时间"，也就是源时间轴**（洞保留位置、变速不拉伸）：
        时间线 UI 就是按源轴画的，用户/AI 说"第 8 秒推近"指的就是录像的第
        8 秒。所以这里必须拿 zoom.start 去比**源**轴，换算成段内秒只能在
        切完之后做 —— 早先版本直接拿它比 v0/v1（输出轴），一旦有洞或变速，
        镜头就会整体前移，成片里推错了地方。
        """
        spans = []
        acc = 0.0
        for a, b, f, kept in self.segments():
            if not kept:
                continue
            vlen = (b - a) / f
            v0, v1 = acc, acc + vlen
            acc = v1
            if not self.zooms:
                spans.append({"a": a, "b": b, "factor": f, "v0": v0,
                              "v1": v1, "zoom": None})
                continue
            # 切点全在**源**轴上算：包络两端 clip 到本段
            marks = {a, b}
            for z in self.zooms:
                e0 = max(0.0, z.start - z.ease_in)
                e1 = z.end + z.ease_out
                if e1 <= a + EPS or e0 >= b - EPS:
                    continue
                marks.add(min(max(e0, a), b))
                marks.add(min(max(e1, a), b))
            xs = sorted(marks)
            for p, q in zip(xs, xs[1:]):
                if q - p < EPS:
                    continue
                mid = (p + q) * 0.5
                act = None
                for z in self.zooms:        # 已排序，后写的覆盖前面的
                    e0 = max(0.0, z.start - z.ease_in)
                    e1 = z.end + z.ease_out
                    if e0 <= mid < e1:
                        act = z
                zc = None
                if act is not None:
                    # 源秒 → 段内输出秒：本**子段**起点 p 对应 time=0
                    # （不是外层的 a —— 一个 segments() 段会被拆成好几截，
                    #   用 a 算会让后面那截的镜头整体提前）
                    zc = {"scale": act.scale, "cx": act.cx, "cy": act.cy,
                          "in0": (act.start - act.ease_in - p) / f,
                          "in1": (act.start - p) / f,
                          "hold": (act.end - p) / f,
                          "out1": (act.end + act.ease_out - p) / f}
                spans.append({"a": p, "b": q, "factor": f,
                              "v0": v0 + (p - a) / f, "v1": v0 + (q - a) / f,
                              "zoom": zc})
        return spans

    def cut_seconds(self):
        return sum(c.end - c.start for c in self.cuts)

    # ------------------------------------------------------------- 增删改查
    def add_cut(self, start, end, reason="", origin="auto"):
        c = Cut(start, end, reason=reason, origin=origin)
        self.cuts.append(c)
        self.normalize()
        return c

    def remove_cut(self, cut_id):
        n = len(self.cuts)
        self.cuts = [c for c in self.cuts if c.id != cut_id]
        return len(self.cuts) != n

    def clear_cuts(self, origin=None):
        self.cuts = [c for c in self.cuts if origin and c.origin != origin]

    def set_speed(self, start, end, factor, reason=""):
        s = Speed(start, end, factor, reason=reason)
        self.speeds.append(s)
        self.normalize()
        return s

    def add_zoom(self, start, end, cx=0.5, cy=0.5, scale=1.5, reason=""):
        z = Zoom(start, end, cx=cx, cy=cy, scale=scale, reason=reason)
        self.zooms.append(z)
        self.normalize()
        return z

    # ------------------------------------------------------------------ 序列
    def to_dict(self):
        return {"duration": round(self.duration, 3),
                "cuts": [c.to_dict() for c in self.cuts],
                "speeds": [s.to_dict() for s in self.speeds],
                "zooms": [z.to_dict() for z in self.zooms]}

    @staticmethod
    def from_dict(d):
        d = d or {}
        e = Edits(d.get("duration", 0.0),
                  [Cut.from_dict(x) for x in d.get("cuts") or []],
                  [Speed.from_dict(x) for x in d.get("speeds") or []],
                  [Zoom.from_dict(x) for x in d.get("zooms") or []])
        return e.normalize()

    def summary(self):
        """一句中文说明，给 UI 状态栏和 AI 回话用。"""
        if not self.cuts and not self.speeds:
            return "未剪裁，原片 %.1f 秒" % self.duration
        out = self.output_duration()
        bits = ["剪掉 %.1f 秒（%d 刀）" % (self.cut_seconds(), len(self.cuts))]
        if self.speeds:
            bits.append("%d 段变速" % len(self.speeds))
        bits.append("%.1f 秒 → %.1f 秒" % (self.duration, out))
        return "，".join(bits)

    def __repr__(self):
        return "Edits(%.1fs, cuts=%d, speeds=%d, zooms=%d)" % (
            self.duration, len(self.cuts), len(self.speeds), len(self.zooms))
