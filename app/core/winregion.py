# -*- coding: utf-8 -*-
"""窗口 / 区域录制：枚举可选窗口 + 抓屏矩形的规范化。

纯 ctypes，不引入 pywin32。全部坐标都是**虚拟桌面物理像素**（和 mss 一致）：
mss.grab({"left":..,"top":..,"width":..,"height":..}) 接受任意矩形，所以
只要把 region 换成抓屏 mon，光标换算、换页检测、点击环就都自动跟着走
（recorder._run 里把它们统一绑在 mon 上）。

非 Windows 平台只保留纯数学部分（normalize_region / region_from_cfg），
list_windows() 返回空列表，调用方自动退回「录整块屏」。
"""
import os
import sys

MIN_W = 160
MIN_H = 120


def _even(v: int) -> int:
    """向下取偶数：H.264 yuv420p 拒绝奇数宽高（整段录屏会作废）。

    副屏可能在主屏左边，虚拟桌面原点会是负数；`v - (v % 2)` 对负数也
    正确（-1901 → -1902），不能写成 `max(0, v-1)`（会把负坐标钳成 0）。
    """
    v = int(v)
    return v - (v % 2)


def virtual_bounds():
    """虚拟桌面物理像素 (left, top, right, bottom)，失败给个保守默认。"""
    if sys.platform == "win32":
        try:
            import ctypes
            u = ctypes.windll.user32
            x = u.GetSystemMetrics(76)       # SM_XVIRTUALSCREEN
            y = u.GetSystemMetrics(77)       # SM_YVIRTUALSCREEN
            w = u.GetSystemMetrics(78)       # SM_CXVIRTUALSCREEN
            h = u.GetSystemMetrics(79)       # SM_CYVIRTUALSCREEN
            if w > 0 and h > 0:
                return (int(x), int(y), int(x + w), int(y + h))
        except Exception:
            pass
    return (0, 0, 4096, 4096)


def normalize_region(rect, bounds=None, min_w=MIN_W, min_h=MIN_H):
    """任意来源的矩形 → 合法抓屏矩形 (left, top, width, height)，失败 None。

    - 支持 (l,t,w,h) / [l,t,w,h] / {"left","top","width","height"} /
      (l,t,r,b) 且 r>l,b>t 的 dict 用 "right"/"bottom" 键；
    - 宽高一律向下取偶数，起点也取偶数（x264 更稳）；
    - 太小 / 越出虚拟桌面就夹回去，夹完还太小就返回 None。
    """
    if rect is None:
        return None
    try:
        if isinstance(rect, dict):
            if "width" in rect and "height" in rect:
                l, t = int(rect.get("left", 0)), int(rect.get("top", 0))
                w, h = int(rect["width"]), int(rect["height"])
            else:
                l, t = int(rect.get("left", 0)), int(rect.get("top", 0))
                w = int(rect.get("right", 0)) - l
                h = int(rect.get("bottom", 0)) - t
        else:
            vals = list(rect)
            if len(vals) == 4:
                l, t, w, h = (int(v) for v in vals)
            else:
                return None
    except (TypeError, ValueError, KeyError):
        return None
    if w <= 0 or h <= 0:
        return None
    bx0, by0, bx1, by1 = bounds or virtual_bounds()
    # 靠边框选时**平移起点**而不是把宽高裁掉：用户在右下角拖了一个
    # 800×600 的框，应该原样保留 800×600，只是往里挪一点，不能变成
    # 120×80 然后被"太小"拒绝。
    w = min(w, bx1 - bx0)
    h = min(h, by1 - by0)
    l = max(bx0, min(bx1 - w, l))
    t = max(by0, min(by1 - h, t))
    l, t = _even(l), _even(t)
    w, h = _even(w), _even(h)
    if l + w > bx1:
        l = max(bx0, _even(bx1 - w))
    if t + h > by1:
        t = max(by0, _even(by1 - h))
    if w < min_w or h < min_h or l < bx0 or t < by0 \
            or l + w > bx1 or t + h > by1:
        return None
    return (l, t, w, h)


def region_from_cfg(value):
    """配置项（list / dict / None）→ 合法 region 或 None。

    存进 config.json 的是 JSON 友好的 [l, t, w, h]；旧版本没有这个键时
    返回 None，录制线程继续走原来「录哪块屏」的路径，行为一字不改。
    """
    if not value:
        return None
    return normalize_region(value)


def qt_rect_to_physical(qrect, dpr=1.0, virt=None, logical_origin=None,
                        bounds=None):
    """Qt 逻辑坐标 → 虚拟桌面物理像素 (l, t, w, h)。

    框选覆盖层用 Qt 逻辑坐标画，mss 要物理像素。单屏 / 同 DPI 多屏下精确；
    混合 DPI 多屏时用覆盖层所在屏的 dpr 做整体换算，再由
    normalize_region() 夹回虚拟桌面，不会出现黑边。
    """
    try:
        dpr = float(dpr)
    except (TypeError, ValueError):
        dpr = 1.0
    if not (0.5 <= dpr <= 4.0):
        dpr = 1.0
    vx, vy = (int(virt[0]), int(virt[1])) if virt else (0, 0)
    lx, ly = logical_origin if logical_origin else (0, 0)
    l = vx + int(round((int(qrect[0]) - lx) * dpr))
    t = vy + int(round((int(qrect[1]) - ly) * dpr))
    w = int(round(int(qrect[2]) * dpr))
    h = int(round(int(qrect[3]) * dpr))
    return normalize_region((l, t, w, h), bounds=bounds)


# -------------------------------- Windows --------------------------------
def _win32():
    """尽量让进程按物理像素看窗口，返回 user32 或 None。"""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        u = ctypes.windll.user32
        # 已由 Qt 设过会失败，无害；没设过时让 GetWindowRect 与 mss 对齐
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
        return u
    except Exception:
        return None


def list_windows(max_items=60):
    """列出可录的可见窗口：[{hwnd,title,cls,rect,width,height}]。

    排除：无标题、最小化/隐藏、太小、以及 StepGuide 自己的窗口（录制工具条
    和主窗口不该出现在候选里）。返回按标题排序。
    """
    u = _win32()
    if u is None:
        return []
    try:
        import ctypes
        from ctypes import wintypes

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND,
                                  wintypes.LPARAM)
        me = os.getpid()
        out = []

        def cb(hwnd, _lp):
            try:
                if not u.IsWindowVisible(hwnd):
                    return True
                n = u.GetWindowTextLengthW(hwnd)
                if n < 2:
                    return True
                buf = ctypes.create_unicode_buffer(n + 1)
                u.GetWindowTextW(hwnd, buf, n + 1)
                title = buf.value.strip()
                if not title:
                    return True
                pid = wintypes.DWORD()
                u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if int(pid.value) == me:
                    return True
                r = RECT()
                if not u.GetWindowRect(hwnd, ctypes.byref(r)):
                    return True
                w, h = int(r.right - r.left), int(r.bottom - r.top)
                if w < MIN_W or h < MIN_H:
                    return True
                cls = ctypes.create_unicode_buffer(256)
                u.GetClassNameW(hwnd, cls, 256)
                out.append({
                    "hwnd": int(hwnd), "title": title[:120],
                    "cls": cls.value,
                    "rect": (int(r.left), int(r.top), w, h),
                    "width": w, "height": h,
                })
            except Exception:
                pass
            return True

        p = PROC(cb)
        u.EnumWindows(p, 0)
        out.sort(key=lambda d: d["title"])
        return out[:max_items]
    except Exception:
        return []


def window_region(hwnd):
    """按 hwnd 现场重取一次矩形（窗口可能已经移动/缩放）。"""
    u = _win32()
    if u is None or not hwnd:
        return None
    try:
        import ctypes

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        r = RECT()
        if not u.GetWindowRect(int(hwnd), ctypes.byref(r)):
            return None
        return normalize_region((int(r.left), int(r.top),
                                 int(r.right - r.left),
                                 int(r.bottom - r.top)))
    except Exception:
        return None
