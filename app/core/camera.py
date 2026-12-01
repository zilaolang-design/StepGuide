# -*- coding: utf-8 -*-
"""录制期镜头：点击自动放大（auto-zoom）+ 光标轨迹平滑。

借鉴 OpenScreen 的「点击处自动推近」，但 StepGuide 是**实时**录制，不能像
离线工具那样在点击前 0.4 秒就预推（彼时还不知道用户会点哪里）。这里的做法是：
点击发生的瞬间建立一段缓动推近 → 停留 → 缓动拉回，配合一阶平滑跟随光标，
观感接近离线版本，而且不引入任何帧缓冲/延迟，分段、补帧、音轨对齐全部照旧。

坐标约定（**整个模块只认「缩放后帧坐标」**）：
    recorder._run() 先 _shrink() 得到 W×H 的帧，光标 / 点击都换算成这张帧
    上的像素坐标 (fx, fy) 再传进来。crop 放大后输出仍是 W×H，于是
    `_View.rel(fx, fy, k)` 把点反算回 `cursor.compose()` 期待的「屏幕局部
    坐标」——compose 内部会再乘一次 k，两者必须严格对上，否则光标会飘。

纯 Python、无 Qt / mss 依赖，方便 tests/camera_test.py 直接跑。
"""
import math

from . import resample

# 放大倍数的唯一范围来源（设置页 / 录制线程都从这里取）
MIN_DEPTH = 1.10
MAX_DEPTH = 2.40
DEFAULT_DEPTH = 1.50

DEFAULT_HOLD = 1.25        # 点击后保持放大的秒数
DEFAULT_FADE_IN = 0.34     # 推近缓动时长
DEFAULT_FADE_OUT = 0.52    # 拉回缓动时长
DEFAULT_GAP = 0.85         # 间隔小于它的点击合并成同一段（连续操作不来回拉）
DEFAULT_HEAD = 1.20        # 开场保持全景的秒数（别把点「开始录制」也放大）
DEFAULT_FOLLOW = 0.45      # 段内中心跟随光标的权重（0=死盯点击点，1=死盯光标）


def clamp_depth(value) -> float:
    """配置里的放大倍数 → 合法值。"""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return DEFAULT_DEPTH
    if not math.isfinite(v):
        return DEFAULT_DEPTH
    return max(MIN_DEPTH, min(MAX_DEPTH, v))


def clamp01(value, default=0.5) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(v):
        return default
    return max(0.0, min(1.0, v))


def _even_floor(v: int) -> int:
    """向下取偶数（x264 的 yuv420p 要偶数尺寸；crop 起点取偶数更安全）。"""
    v = int(v)
    return v if v % 2 == 0 else max(0, v - 1)


def _ease(u: float) -> float:
    """smoothstep：两端一阶导为 0，推近/拉回没有突兀的起步与刹车。"""
    u = max(0.0, min(1.0, float(u)))
    return u * u * (3.0 - 2.0 * u)


class _View:
    """一帧的镜头变换：把帧坐标映射到输出帧，并反算 compose() 需要的 rel。"""

    __slots__ = ("x0", "y0", "cw", "ch", "fw", "fh", "z", "active")

    def __init__(self, fw, fh, x0=0, y0=0, cw=0, ch=0, z=1.0, active=False):
        self.fw, self.fh = int(fw), int(fh)
        self.x0, self.y0 = int(x0), int(y0)
        self.cw, self.ch = int(cw or fw), int(ch or fh)
        self.z = float(z)
        self.active = bool(active)

    def visible(self, fx, fy) -> bool:
        """点是否落在这一帧的可见范围内（镜头拉走时别把光标画到画面里）。"""
        if fx is None or fy is None:
            return False
        if not self.active:
            return 0 <= fx < self.fw and 0 <= fy < self.fh
        return (self.x0 <= fx <= self.x0 + self.cw
                and self.y0 <= fy <= self.y0 + self.ch)

    def rel(self, fx, fy, k=1.0):
        """帧坐标 → 传给 cursor.compose() 的屏幕局部坐标。

        compose 内部会算 `x = rel[0] * scale`，所以这里要把「输出帧上的
        像素位置」除以 scale 还原回去。identity 时正好等于 x/k（= 屏幕局部）。
        """
        k = float(k) if k and k > 0 else 1.0
        if not self.active:
            return (fx / k, fy / k)
        return (((fx - self.x0) * self.z) / k,
                ((fy - self.y0) * self.z) / k)


class ClickCamera:
    """按点击分组生成 zoom 段，逐帧给出 (图, View)。

    enabled=False 时 process() 直接原图 + identity View，调用方无需分支。
    """

    def __init__(self, frame_size, enabled=True, depth=DEFAULT_DEPTH,
                 hold=DEFAULT_HOLD, fade_in=DEFAULT_FADE_IN,
                 fade_out=DEFAULT_FADE_OUT, gap=DEFAULT_GAP,
                 head=DEFAULT_HEAD, follow=DEFAULT_FOLLOW, t0=0.0):
        self.fw, self.fh = int(frame_size[0]), int(frame_size[1])
        self.enabled = bool(enabled)
        self.depth = clamp_depth(depth)
        self.hold = max(0.20, float(hold))
        self.fade_in = max(0.05, float(fade_in))
        self.fade_out = max(0.05, float(fade_out))
        self.gap = max(0.05, float(gap))
        self.head = max(0.0, float(head))
        self.follow = clamp01(follow, DEFAULT_FOLLOW)
        self.t_start = float(t0)
        self.segments = []          # 只留最近几段，长录屏不会无限涨
        self.zoom = 1.0
        self.cx = self.fw / 2.0
        self.cy = self.fh / 2.0
        self._last_t = None
        self.clicks = 0            # 统计：测试与收尾诊断用

    # ---------------- 点击事件 ----------------
    def add_click(self, t, fx, fy, btn="left"):
        """记一次点击。返回 True 表示确实生成/延长了 zoom 段。"""
        if not self.enabled or self.head and t < self.t_start + self.head:
            return False
        try:
            fx, fy = float(fx), float(fy)
        except (TypeError, ValueError):
            return False
        fx = max(0.0, min(self.fw - 1.0, fx))
        fy = max(0.0, min(self.fh - 1.0, fy))
        self.clicks += 1
        s = self.segments[-1] if self.segments else None
        if s is not None and t - s["t1"] <= self.gap and t >= s["t0"]:
            # 连续操作：合并成一段，中心取这批点击的包围盒中心，尾端顺延
            s["t1"] = max(s["t1"], t + self.hold)
            s["x0"], s["y0"] = min(s["x0"], fx), min(s["y0"], fy)
            s["x1"], s["y1"] = max(s["x1"], fx), max(s["y1"], fy)
            s["cx"], s["cy"] = (s["x0"] + s["x1"]) / 2.0, \
                               (s["y0"] + s["y1"]) / 2.0
            s["last"] = t
        else:
            self.segments.append({
                "t0": t, "t1": t + self.hold,
                "x0": fx, "y0": fy, "x1": fx, "y1": fy,
                "cx": fx, "cy": fy, "last": t,
            })
            if len(self.segments) > 24:
                self.segments = self.segments[-8:]
        return True

    # ---------------- 每帧状态 ----------------
    def _target(self, t):
        """当前时刻的目标 zoom 与中心（段外 = 1.0 / 画面中心）。"""
        u, seg = 0.0, None
        for s in self.segments:
            if t < s["t0"] or t > s["t1"]:
                continue
            a, b = t - s["t0"], s["t1"] - t
            if a < self.fade_in:
                uu = _ease(a / self.fade_in)
            elif b < self.fade_out:
                uu = _ease(b / self.fade_out)
            else:
                uu = 1.0
            if uu >= u:
                u, seg = uu, s
        return 1.0 + (self.depth - 1.0) * u, seg

    def step(self, t, cursor=None):
        """推进一帧，返回 (zoom, cx, cy)；不做图像处理，纯状态便于测试。"""
        t = float(t)
        dt = 0.033 if self._last_t is None else max(0.001, min(0.5, t - self._last_t))
        self._last_t = t
        target_z, seg = self._target(t)
        # 目标曲线本身已经缓动；再叠一层短时常数，段与段交接时不会跳。
        # 段已结束（seg is None）时收敛更快并吸附到 1.0：否则会长时间停在
        # 1.02 这种"看得出来但说不清"的轻微放大上， exporter 也会跟着抖。
        tau = 0.10 if seg is not None else 0.06
        self.zoom += (target_z - self.zoom) * (1.0 - math.exp(-dt / tau))
        if seg is None and abs(self.zoom - 1.0) < 0.01:
            self.zoom = 1.0
        if seg is not None:
            tcx, tcy = seg["cx"], seg["cy"]
            if cursor is not None:
                tcx = tcx * (1.0 - self.follow) + float(cursor[0]) * self.follow
                tcy = tcy * (1.0 - self.follow) + float(cursor[1]) * self.follow
        else:
            tcx, tcy = self.fw / 2.0, self.fh / 2.0
        a = 1.0 - math.exp(-dt / 0.18)
        self.cx += (tcx - self.cx) * a
        self.cy += (tcy - self.cy) * a
        return self.zoom, self.cx, self.cy

    def process(self, img, t, cursor=None):
        """返回 (帧, View)。没有可用的放大时原图直出（零额外开销）。"""
        if not self.enabled:
            return img, _View(img.width, img.height)
        z, cx, cy = self.step(t, cursor)
        W, H = img.width, img.height
        if z <= 1.002 or W < 8 or H < 8:
            return img, _View(W, H)
        # crop 宽高按同一比例，避免画面被拉伸；全部取偶数
        cw = max(2, _even_floor(int(round(W / z))))
        ch = max(2, _even_floor(int(round(H * cw / float(W)))))
        cw, ch = min(cw, W), min(ch, H)
        z_eff = W / float(cw)
        x0 = _even_floor(max(0, min(W - cw, int(round(cx - cw / 2.0)))))
        y0 = _even_floor(max(0, min(H - ch, int(round(cy - ch / 2.0)))))
        # 边界保护：偶数化可能让 x0 + cw 越过右/下边
        x0 = min(x0, max(0, W - cw))
        y0 = min(y0, max(0, H - ch))
        box = (x0, y0, x0 + cw, y0 + ch)
        try:
            out = resample.downsample_rgb(img.crop(box), (W, H))
        except Exception:
            return img, _View(W, H)
        return out, _View(W, H, x0, y0, cw, ch, z_eff, True)


class CursorSmoother:
    """光标轨迹一阶平滑（速度自适应）。

    录屏只有 10~15fps，鼠标快速移动会在帧与帧之间「跳格子」。alpha 随速度
    增大：慢速移动平滑掉抖动，快速移动跟得住不拖尾；超过 snap 像素的瞬移
    （切屏、拖到另一块屏）直接跟上，绝不留下一条长长的幽灵轨迹。
    """

    def __init__(self, tau=0.11, snap=260.0):
        self.tau = max(0.01, float(tau))
        self.snap = max(20.0, float(snap))
        self._x = self._y = None
        self._t = None

    def reset(self):
        self._x = self._y = self._t = None

    def update(self, x, y, t):
        try:
            x, y, t = float(x), float(y), float(t)
        except (TypeError, ValueError):
            return (x, y)
        if self._x is None:
            self._x, self._y, self._t = x, y, t
            return (x, y)
        dt = max(0.001, min(0.5, t - self._t))
        d = math.hypot(x - self._x, y - self._y)
        if d >= self.snap:
            a = 1.0
        else:
            v = d / dt                               # 像素/秒
            tau = 0.025 + self.tau / (1.0 + v / 900.0)
            a = 1.0 - math.exp(-dt / tau)
        self._x += (x - self._x) * a
        self._y += (y - self._y) * a
        self._t = t
        return (self._x, self._y)
