# -*- coding: utf-8 -*-
"""Windows 抓屏补救：GPU / CAD 3D 视口空白时读取真实合成画面。

历史根因（2026-12-30）：
  mss 走 GDI BitBlt，对 OpenGL / DirectX flip-model 的 3D 视口会抓成纯白/纯黑。
  第一版用 PrintWindow(hwnd, hdc, PW_RENDERFULLCONTENT=2) 让 DWM 重绘整窗，
  能拿到真实模型，但连续录屏时逐帧调用会让 CAST-Designer 界面闪屏。

现行策略：
  1. 照旧用 mss 抓屏，正常画面零额外开销；
  2. 只在检出大片纯白/纯黑时，优先用 DXGI Desktop Duplication（dxcam）
     读取 GPU 合成后的桌面像素。它不向目标窗口发重绘消息，因此不会闪屏；
  3. dxcam 不可用/失败时才回退 PrintWindow，并做全局冷却，避免逐帧重绘；
  4. 任何异常都静默回退 mss，绝不把画面弄黑/弄崩。

设置 gpu_capture_fix：
  auto    = 发现空白才读 GPU 画面（默认）
  always  = 总是读 GPU 画面（auto 漏检时用；不再是强制 PrintWindow）
  off     = 关闭补救，只用原 mss
"""
import ctypes
import ctypes.wintypes as wt
import os
import threading
import time

import mss
from PIL import Image

_MIN_W, _MIN_H = 240, 160
_MIN_COVER = 0.25        # 窗口至少覆盖抓屏面积的 25% 才考虑
_MIN_BLANK = 0.18        # mss 里至少 18% 纯白/纯黑才怀疑 GPU 视口空白
_MIN_GAIN = 0.10         # GPU 画面至少多出 10% 非空白才采用
_BLANK_WHITE = 245
_BLANK_BLACK = 10

# PrintWindow 是“最后手段”：即使 dxcam 不可用，也绝不允许录制循环逐帧
# 触发目标窗口重绘。两次调用至少间隔这么久（秒）。
_PRINT_WINDOW_MIN_GAP = 2.0
_PRINT_WINDOW_LOCK = threading.Lock()
_PRINT_WINDOW_LAST = 0.0

# dxcam 的 DXFactory / DXCamera 都不是线程安全的；录屏、截图、遮罩可能同时
# 调用，统一加锁。状态惰性初始化，普通软件永远不 import dxcam。
_DXGI_LOCK = threading.RLock()
_DXGI_STATE = None
_DXGI_DISABLED = False
# DXGI 成功但与 mss 相同时，短暂记住该窗口：避免大面积白色 UI 每帧都读一次
# DXGI。真出现 3D 白屏时 DXGI 会明显更有内容，不会进入这条跳过路径。
_DXGI_NO_GAIN_UNTIL = {}
_DXGI_NO_GAIN_GAP = 2.0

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
        # 测试里会打桩 mss.mss 返回假上下文（假图像），只对真 mss 做 GPU 补救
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
    """按 Z 序找覆盖 mon 的最上层「非本进程」可见窗口。"""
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
        return False

    try:
        _user32.EnumWindows(cb, 0)
    except Exception:
        return None
    return found[0] if found else None


def _target_window_in(mon):
    """优先前台窗口；前台是 StepGuide 自己时退回 Z 序最上层外窗。"""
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


# ---------------- DXGI Desktop Duplication（首选，不触发目标窗口重绘） ----------------

def _dxgi_init():
    """惰性枚举 DXGI 输出；失败一次后本次进程不再反复尝试。"""
    global _DXGI_STATE, _DXGI_DISABLED
    if _DXGI_DISABLED:
        return None
    with _DXGI_LOCK:
        if _DXGI_STATE is not None:
            return _DXGI_STATE
        try:
            import dxcam
            factory = dxcam.DXFactory()
            outputs = []
            for didx, device_outputs in enumerate(factory.outputs):
                for oidx, out in enumerate(device_outputs):
                    try:
                        out.update_desc()
                        d = out.desc.DesktopCoordinates
                        outputs.append({
                            "device": didx, "output": oidx,
                            "left": int(d.left), "top": int(d.top),
                            "right": int(d.right), "bottom": int(d.bottom),
                        })
                    except Exception:
                        continue
            if not outputs:
                raise RuntimeError("no DXGI outputs")
            _DXGI_STATE = {"dxcam": dxcam, "outputs": outputs, "cams": {}}
            return _DXGI_STATE
        except Exception:
            _DXGI_DISABLED = True
            return None


def _dxgi_release(cam):
    """尽力释放 dxcam 相机，避免启动失败或相机已失效后泄漏 GPU 资源。"""
    if cam is None:
        return
    try:
        if getattr(cam, "is_capturing", False):
            cam.stop()
    except Exception:
        pass
    try:
        cam.release()
    except Exception:
        pass


def _dxgi_camera(state, info, region):
    """取/建某 DXGI 输出的相机；region 是相对该输出的 (l,t,r,b)。

    区域变化时不原地改 cam.region（捕获线程仍在读它，可能吐出旧尺寸/旧缓冲），
    而是 stop()（dxcam 会 join 捕获线程并清空旧帧缓冲）再 start(region=新区域)。
    dxcam 0.3 对同一 device/output/backend 返回同一个相机实例，release 后再
    create 会新建并固定等待约 100ms，所以区域变化时复用相机，不释放重建。
    """
    key = (info["device"], info["output"])
    region = tuple(region)
    cam = state["cams"].get(key)
    try:
        if cam is not None and getattr(cam, "is_released", False):
            # 已释放的实例不能再用；dxcam 工厂会在下次 create 时丢弃它
            state["cams"].pop(key, None)
            cam = None
        if cam is None:
            cam = state["dxcam"].create(
                device_idx=info["device"], output_idx=info["output"],
                region=region, output_color="RGB", max_buffer_len=2,
                processor_backend="numpy")
        if tuple(getattr(cam, "region", ()) or ()) != region:
            # 新建时若工厂返回了别处留下的同输出实例，它的区域可能不是请求的区域
            if cam.is_capturing:
                cam.stop()
            cam.start(region=region)
        elif not cam.is_capturing:
            cam.start()
        state["cams"][key] = cam
        return cam
    except Exception:
        _dxgi_release(cam)
        state["cams"].pop(key, None)
        return None


def _dxgi_grab_rect(rect):
    """读取虚拟桌面矩形 (l,t,r,b) 的 GPU 合成画面；跨屏自动拼接。

    返回 PIL RGB；dxcam 不可用、首帧未到、矩形未被输出完整覆盖时返回 None。
    """
    if os.name != "nt":
        return None
    x0, y0, x1, y1 = map(int, rect)
    rw, rh = x1 - x0, y1 - y0
    if rw < _MIN_W or rh < _MIN_H:
        return None
    with _DXGI_LOCK:
        state = _dxgi_init()
        if state is None:
            return None
        canvas = Image.new("RGB", (rw, rh), (0, 0, 0))
        covered = 0
        for info in state["outputs"]:
            ix0, iy0 = max(x0, info["left"]), max(y0, info["top"])
            ix1, iy1 = min(x1, info["right"]), min(y1, info["bottom"])
            iw, ih = ix1 - ix0, iy1 - iy0
            if iw <= 0 or ih <= 0:
                continue
            region = (ix0 - info["left"], iy0 - info["top"],
                      ix1 - info["left"], iy1 - info["top"])
            cam = _dxgi_camera(state, info, region)
            if cam is None:
                return None
            frame = None
            # 首帧最多等 60ms；连续录制时通常立刻就有最新帧。
            for _ in range(3):
                frame = cam.get_latest_frame()
                if frame is not None:
                    break
                time.sleep(0.02)
            if frame is None:
                return None
            try:
                im = Image.fromarray(frame, "RGB")
            except Exception:
                return None
            if im.width < iw or im.height < ih:
                return None
            if im.size != (iw, ih):
                im = im.crop((0, 0, iw, ih))
            canvas.paste(im, (ix0 - x0, iy0 - y0))
            covered += iw * ih
        if covered < rw * rh * 0.98:
            return None
        return canvas


# ---------------- PrintWindow（仅回退，带全局冷却） ----------------

def _print_window_allowed():
    global _PRINT_WINDOW_LAST
    now = time.monotonic()
    with _PRINT_WINDOW_LOCK:
        if now - _PRINT_WINDOW_LAST < _PRINT_WINDOW_MIN_GAP:
            return False
        _PRINT_WINDOW_LAST = now
        return True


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
    hdc_mem = None
    hbm = None
    old_obj = None
    try:
        hdc_mem = _gdi32.CreateCompatibleDC(hdc_screen)
        if not hdc_mem:
            return None
        hbm = _gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
        if not hbm:
            return None
        old_obj = _gdi32.SelectObject(hdc_mem, hbm)
        if not _user32.PrintWindow(hwnd, hdc_mem, 2):
            return None
        bi = BITMAPINFO()
        bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.bmiHeader.biWidth = w
        bi.bmiHeader.biHeight = -h
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 32
        bi.bmiHeader.biCompression = 0
        buf = ctypes.create_string_buffer(w * h * 4)
        if _gdi32.GetDIBits(hdc_mem, hbm, 0, h, buf,
                            ctypes.byref(bi), 0) != h:
            return None
        img = Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", w * 4, 1)
        return r[0], r[1], img.copy()
    except Exception:
        return None
    finally:
        # 逐步释放：前一步失败不影响后面的释放，避免 GDI 句柄泄漏
        try:
            if hdc_mem and old_obj:
                _gdi32.SelectObject(hdc_mem, old_obj)
        except Exception:
            pass
        try:
            if hbm:
                _gdi32.DeleteObject(hbm)
        except Exception:
            pass
        try:
            if hdc_mem:
                _gdi32.DeleteDC(hdc_mem)
        except Exception:
            pass
        _user32.ReleaseDC(0, hdc_screen)


def _gpu_mode():
    """auto=发现空白才读 GPU 画面 / always=总是读 / off=关闭。"""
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


def _better_gpu_frame(blank_before, candidate):
    """candidate 必须明显更有内容，且不能把正常画面换成废帧。"""
    if candidate is None:
        return False
    blank_after = _blank_ratio(candidate)
    if blank_after >= 0.95 and blank_before < 0.95:
        return False
    return blank_before - blank_after >= _MIN_GAIN or blank_after < 0.05


def _patch_blank_gpu(img, mon):
    """发现大片纯白/纯黑时优先 DXGI，失败才低频 PrintWindow。"""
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

        candidate = None
        dxgi_failed = False
        skip_key = (hwnd, r)
        # 首选 DXGI：读取 GPU 合成后的桌面，不向 CAST-Designer 发重绘消息。
        if mode in ("auto", "always"):
            if mode == "auto" and _DXGI_NO_GAIN_UNTIL.get(skip_key, 0.0) > time.monotonic():
                return img
            candidate = _dxgi_grab_rect((x0, y0, x1, y1))
            dxgi_failed = candidate is None

        # 只有 DXGI 确实读取失败（None）才回退 PrintWindow。DXGI 成功但画面
        # 与 mss 相同，说明本来就没抓白，绝不能因此再触发一次窗口重绘。
        if dxgi_failed and _print_window_allowed():
            out = _print_window(hwnd)
            if out is not None:
                pl, pt, pimg = out
                pw_crop = pimg.crop((x0 - pl, y0 - pt, x1 - pl, y1 - pt))
                if mode == "always" or _better_gpu_frame(blank_mss, pw_crop):
                    candidate = pw_crop

        if candidate is None:
            return img
        if mode == "always":
            # always 表示“总是采用 GPU 合成画面”，但仍要挡住全黑/全白废帧。
            if _blank_ratio(candidate) >= 0.95 and blank_mss < 0.95:
                return img
        elif not _better_gpu_frame(blank_mss, candidate):
            if len(_DXGI_NO_GAIN_UNTIL) > 64:
                # 先清过期项；仍过多时只丢最早写入的一批，保留仍有效的跳过记录
                now = time.monotonic()
                for k in [k for k, t in _DXGI_NO_GAIN_UNTIL.items() if t <= now]:
                    _DXGI_NO_GAIN_UNTIL.pop(k, None)
                while len(_DXGI_NO_GAIN_UNTIL) > 32:
                    _DXGI_NO_GAIN_UNTIL.pop(next(iter(_DXGI_NO_GAIN_UNTIL)))
            _DXGI_NO_GAIN_UNTIL[skip_key] = time.monotonic() + _DXGI_NO_GAIN_GAP
            return img
        else:
            _DXGI_NO_GAIN_UNTIL.pop(skip_key, None)
        patched = img.copy()
        patched.paste(candidate, (x0 - ml, y0 - mt))
        return patched
    except Exception:
        return img
