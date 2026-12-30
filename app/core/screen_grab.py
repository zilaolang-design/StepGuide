# -*- coding: utf-8 -*-
"""Windows 抓屏补救：mss(BitBlt) 抓不到硬件加速 3D 视口时，用 PrintWindow 补回画面。

根因（2026-12-30 用户反馈 CAST-Designer 截出的步骤图 3D 视口一片白）：
mss 走 GDI BitBlt，对 OpenGL / DirectX flip-model 的 3D 视口会抓成纯白/纯黑，
而工具栏、树面板等普通窗口内容照常。PrintWindow(hwnd, hdc, PW_RENDERFULLCONTENT=2)
让 DWM 重绘整个窗口，能拿到真实的 GPU 渲染内容（实测 CAST-Designer 的绿色/品红
3D 铸件模型完整出现）。

策略（普通场景零副作用、零额外开销）：
  1. 照旧用 mss 抓整块屏；
  2. 仅在 Windows 上按 Z 序找到覆盖本块屏的最上层「别的进程」可见窗口
     （跳过 StepGuide 自己的悬浮条/遮罩层）；
  3. 对该窗口与抓屏矩形的交集做低成本抽样，判断是否大片纯白/纯黑；
  4. 只有确实存在大片空白时才调 PrintWindow 抓同一窗口，再比一次空白比例；
     PrintWindow 明显更有内容才把它贴回，否则原样返回；
  5. 任何异常都静默回退 mss，绝不把画面弄黑/弄崩。
  6. 设置里 `gpu_capture_fix = False` 可直接关掉补救（默认开）。
"""
import ctypes
import ctypes.wintypes as wt
import os

import mss
from PIL import Image

_MIN_W, _MIN_H = 240, 160
_MIN_COVER = 0.25        # 窗口至少覆盖抓屏面积的 25% 才考虑
_MIN_BLANK = 0.18        # mss 里至少 18% 纯白/纯黑才怀疑 GPU 视口空白
_MIN_GAIN = 0.10         # PrintWindow 至少多出 10% 非空白才采用
_BLANK_WHITE = 245
_BLANK_BLACK = 10

if os.name == "nt":
    _user32 = ctypes.windll.user32
    _gdi32 = ctypes.windll.gdi32
    _user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    _user32.GetWindowRect.restype = wt.BOOL
    _user32.GetWindowThreadProcessId.argtypes = [
        wt.HWND, ctypes.POINTER(wt.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wt.DWORD
    _user32.IsWindowVisible.argtypes = [wt.HWND]
    _user32.IsWindowVisible.restype = wt.BOOL
    _user32.IsIconic.argtypes = [wt.HWND]
    _user32.IsIconic.restype = wt.BOOL
    _user32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
    _user32.PrintWindow.restype = wt.BOOL
    _user32.GetDC.argtypes = [wt.HWND]
    _user32.GetDC.restype = wt.HDC
    _user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int
    _gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
    _gdi32.CreateCompatibleDC.restype = wt.HDC
    _gdi32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
    _gdi32.CreateCompatibleBitmap.restype = wt.HBITMAP
    _gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
    _gdi32.SelectObject.restype = wt.HGDIOBJ
    _gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
    _gdi32.DeleteObject.restype = wt.BOOL
    _gdi32.DeleteDC.argtypes = [wt.HDC]
    _gdi32.DeleteDC.restype = wt.BOOL
    _gdi32.GetDIBits.argtypes = [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT,
                                 ctypes.c_void_p, ctypes.c_void_p, wt.UINT]
    _gdi32.GetDIBits.restype = ctypes.c_int


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD), ("biBitCount", wt.WORD),
        ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
        ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


def grab_monitor(mon, sctx=None):
    """抓 mon 矩形，返回 PIL RGB；遇到 GPU 空白视口自动补画面。

    传 sctx 可复用已打开的 mss.MSS（录制循环每帧都抓，避免反复创建）。
    """
    if sctx is None:
        with mss.mss() as s:
            shot = s.grab(mon)
        real = True
    else:
        shot = sctx.grab(mon)
        # 测试里会打桩 mss.mss 返回假上下文（假图像），只对真 mss 做 DWM 补救
        real = isinstance(sctx, mss.MSS)
    img = Image.frombytes("RGB", shot.size, shot.rgb)
    if real and os.name == "nt" and img.width >= _MIN_W and img.height >= _MIN_H:
        return _patch_blank_gpu(img, mon)
    return img


def _blank_ratio(img):
    """抽样算纯白 + 纯黑比例（numpy 每 8 像素取一个，<1ms）。"""
    import numpy as np
    a = np.asarray(img)[::8, ::8, :3]
    if not a.size:
        return 0.0
    r, g, b = a[:, :, 0], a[:, :, 1], a[:, :, 2]
    white = ((r >= _BLANK_WHITE) & (g >= _BLANK_WHITE) & (b >= _BLANK_WHITE))
    black = ((r <= _BLANK_BLACK) & (g <= _BLANK_BLACK) & (b <= _BLANK_BLACK))
    return float((white | black).mean())


def _rect_of(hwnd):
    r = wt.RECT()
    if not _user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    return (r.left, r.top, r.right, r.bottom)


def _top_window_in(mon):
    """按 Z 序找覆盖 mon 的最上层「非本进程」可见窗口。

    EnumWindows 按 Z 序自顶向下枚举；跳过 StepGuide 自己的悬浮条/遮罩层
    （它们本来就被 WDA 排除捕获），拿到真正被录进去的那个应用窗口。
    """
    ml = int(mon.get("left", 0))
    mt = int(mon.get("top", 0))
    mw = int(mon.get("width", 0))
    mh = int(mon.get("height", 0))
    area = float(max(1, mw * mh))
    pid = os.getpid()
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, _lp):
        if not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd):
            return True
        p = wt.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value == pid:
            return True
        r = _rect_of(hwnd)
        if r is None:
            return True
        x0, y0 = max(r[0], ml), max(r[1], mt)
        x1, y1 = min(r[2], ml + mw), min(r[3], mt + mh)
        w, h = x1 - x0, y1 - y0
        if w < _MIN_W or h < _MIN_H or w * h < area * _MIN_COVER:
            return True
        found.append((hwnd, r, (x0, y0, x1, y1)))
        return False      # 第一个就是最上层，停

    try:
        _user32.EnumWindows(cb, 0)
    except Exception:
        return None
    return found[0] if found else None


def _print_window(hwnd):
    """PW_RENDERFULLCONTENT 抓整窗，返回 (left, top, PIL Image) 或 None。"""
    r = _rect_of(hwnd)
    if r is None:
        return None
    w, h = r[2] - r[0], r[3] - r[1]
    if w < _MIN_W or h < _MIN_H or w > 12000 or h > 12000:
        return None
    hdc_screen = _user32.GetDC(0)
    if not hdc_screen:
        return None
    hdc_mem = _gdi32.CreateCompatibleDC(hdc_screen)
    hbm = _gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
    old = _gdi32.SelectObject(hdc_mem, hbm)
    try:
        if not _user32.PrintWindow(hwnd, hdc_mem, 2):   # 2 = PW_RENDERFULLCONTENT
            return None
        bi = BITMAPINFO()
        bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.bmiHeader.biWidth = w
        bi.bmiHeader.biHeight = -h          # top-down DIB
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 32
        bi.bmiHeader.biCompression = 0      # BI_RGB
        buf = ctypes.create_string_buffer(w * h * 4)
        if _gdi32.GetDIBits(hdc_mem, hbm, 0, h, buf,
                            ctypes.byref(bi), 0) != h:
            return None
        # stride 必须为正 w*4：负 stride 会把画面水平镜像
        img = Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", w * 4, 1)
        return r[0], r[1], img.copy()
    except Exception:
        return None
    finally:
        try:
            if hdc_mem:
                _gdi32.SelectObject(hdc_mem, old)
                _gdi32.DeleteObject(hbm)
                _gdi32.DeleteDC(hdc_mem)
        except Exception:
            pass
        _user32.ReleaseDC(0, hdc_screen)


def _target_window_in(mon):
    """优先前台窗口；前台是 StepGuide 自己（悬浮条/遮罩）时退回 Z 序最上层外窗。"""
    pid = os.getpid()
    try:
        fg = _user32.GetForegroundWindow()
        if fg and not _user32.IsIconic(fg):
            p = wt.DWORD()
            _user32.GetWindowThreadProcessId(fg, ctypes.byref(p))
            if p.value != pid and _user32.IsWindowVisible(fg):
                ml, mt = int(mon.get("left", 0)), int(mon.get("top", 0))
                mw, mh = int(mon.get("width", 0)), int(mon.get("height", 0))
                r = _rect_of(fg)
                if r:
                    x0, y0 = max(r[0], ml), max(r[1], mt)
                    x1, y1 = min(r[2], ml + mw), min(r[3], mt + mh)
                    w, h = x1 - x0, y1 - y0
                    if (w >= _MIN_W and h >= _MIN_H
                            and w * h >= mw * mh * _MIN_COVER):
                        return (fg, r, (x0, y0, x1, y1))
    except Exception:
        pass
    return _top_window_in(mon)


def _gpu_mode():
    """设置：auto=发现空白才补救（默认）/ always=总是 DWM 重绘 / off=关闭。"""
    try:
        from . import storage
        v = storage.load_config().get("gpu_capture_fix", "auto")
    except Exception:
        return "auto"
    if v is True:
        return "auto"
    if v is False:
        return "off"
    return str(v or "auto")


def _patch_blank_gpu(img, mon):
    """发现大片纯白/纯黑且 PrintWindow 明显更有内容时补回，否则原样返回。"""
    try:
        mode = _gpu_mode()
        if mode == "off":
            return img
        hit = _target_window_in(mon)
        if hit is None:
            return img
        hwnd, r, (x0, y0, x1, y1) = hit
        ml = int(mon.get("left", 0))
        mt = int(mon.get("top", 0))
        crop = img.crop((x0 - ml, y0 - mt, x1 - ml, y1 - mt))
        blank_mss = _blank_ratio(crop)
        if mode != "always" and blank_mss < _MIN_BLANK:
            return img
        out = _print_window(hwnd)
        if out is None:
            return img
        pl, pt, pimg = out
        pw_crop = pimg.crop((x0 - pl, y0 - pt, x1 - pl, y1 - pt))
        blank_pw = _blank_ratio(pw_crop)
        if mode == "always":
            # 强制模式也要挡住 PrintWindow 返回全黑/全白的废帧
            if blank_pw >= 0.95 and blank_mss < 0.95:
                return img
        elif blank_mss - blank_pw < _MIN_GAIN:
            return img
        patched = img.copy()      # 不就地改调用方持有的帧（录制器会留 last_frame）
        patched.paste(pw_crop, (x0 - ml, y0 - mt))
        return patched
    except Exception:
        return img
