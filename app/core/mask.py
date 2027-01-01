# -*- coding: utf-8 -*-
"""把 StepGuide 自己的浮动窗口从截图 / 录屏里去掉。

======================= 需求（先说清楚，再谈算法） =======================
N1 成品画面里**绝不能**出现工具条、悬浮条或它的残影。
N2 **绝不能**出现贴图伪影（白条、黑块、错位色带）。两者冲突时，宁可让
   工具条原样留在画面里 —— 露一块工具条是"没擦干净"，糊一块白条是"画坏了"。
N3 任意显示器、任意 DPI 缩放、任意窗口位置都成立。
N4 单帧（截图 / 抓拍）允许 0.2s 的隐藏代价；连续录屏不能闪烁、不能掉帧。

======================= 为什么以前的方法是错的 =======================
旧实现：录制开始前把"工具条盖住的那块桌面"抓下来存成底片(plate)，之后每帧
按**窗口的虚拟桌面绝对坐标**把底片贴回去。三个致命假设全都不成立：
  1. 帧的坐标空间 == 虚拟桌面坐标空间。v2.6 起帧改成"某一块屏的本地像素"
     （`grab(mon)`），而底片仍按绝对坐标贴 → 贴到画面里完全无关的位置，
     这就是用户看到的**白条**（条子里还带着别的窗口的黑边）。
  2. 合并虚拟桌面的尺寸 == 各屏尺寸之和。混 DPI 时并不成立（本机合并报
     3748×2520，两块屏却是 1920×1080 + 2560×1440），按绝对坐标裁/贴必错。
  3. 工具条几何不变。计时文字一变宽，条子就长，底片永远追不上。

======================= 现在的算法 =======================
**绝不使用任何跨坐标空间的几何换算。**两种情形分别处理：

① 单帧（截图 / F7 抓拍）—— 物理法，零伪影
   `grab_clean(mon)`：真 hide() 工具条 → 连抓直到画面静止（连续两帧一致且
   ≥0.12s）→ `grab(mon)` → 恢复。抓到的就是"没有工具条的那块屏"，尺寸天然
   等于录屏帧，不需要任何裁剪或补丁。代价 ~0.2s，一次一帧完全可接受。

② 连续录屏 —— 像素自标定 + 接缝校验
   每帧隐藏会闪，所以用底片，但底片的位置**不靠算，靠量**：
   `calibrate(mon)` 在同一个像素空间里连抓两张 —— 先隐藏工具条抓 P，
   再显示后抓 S —— `|P - S|` 的差异包围盒就是工具条在画面里的真实矩形
   （不管几个屏、什么 DPI、窗口被拖到哪，全部自动成立）。把 P 的这块
   （外扩一圈）存成 patch，连同它在画面里的坐标一起记下来。
   之后每帧 `apply(frame)`：
     · 帧尺寸必须和标定时一致（换屏/换分辨率 → 拒绝贴，重新标定）；
     · **接缝校验**：patch 里"工具条以外的那圈"跟当前帧同位置比，不一致就说
       明桌面已经变了（滚动/切窗），这帧不贴 —— 见 N2；
     · 只贴 patch 的**内部**（真正的工具条区域），外圈不动，避免旧像素盖掉
       后来出现的新内容。
"""
import ctypes
import threading
import time

from PIL import Image, ImageChops, ImageStat

try:                     # Windows 专用；其它平台上自动降级为空操作
    import ctypes.wintypes as _wt
except Exception:        # pragma: no cover
    _wt = None

WDA_EXCLUDEFROMCAPTURE = 0x00000011

# 标定与校验参数
_SEAM_BAND = 4           # 接缝带宽（px）
_SEAM_TOL = 10.0         # 接缝平均通道差超过它就认为桌面变了
_MAX_REGION = 0.55       # 差异包围盒超过整屏这个比例 → 判定标定失败（多半是别的东西在动）
_DIFF_LEVEL = 18         # 像素差超过它才算"变了"


class BarMask:
    """把若干浮动窗口所在区域从抓帧结果里去掉（见模块文档的算法说明）。"""

    def __init__(self, pad_x: int = 10, pad_y: int = 10):
        self.enabled = True
        self.pad_x = int(pad_x)          # 标定时在工具条外扩一圈，给接缝校验留样本
        self.pad_y = int(pad_y)
        self._wins = []                  # 需要遮盖的窗口（QWidget）
        self._mon = None                 # 帧来自哪块屏（mss 的 monitor dict）
        self._frame_size = None          # 标定时那帧的尺寸 (w, h)
        self._box = None                 # patch 在画面里的位置 (x0, y0, x1, y1)
        self._inner = None               # 工具条在 patch 里的位置 (dx, dy, dw, dh)
        self._patch = None               # PIL 图：无工具条的桌面（含外圈）
        self.last_error = ""
        self.seam_fails = 0              # 连续接缝失败次数（超过阈值请求重标定）
        self.stale = False               # 底片过时了（接缝对不上）→ 交给 UI 层重标定
        self.calibrated = False
        self._seam_detail = (0, 0, [])   # (通过边数, 非空边数, 各边均值差)
        # 录制线程 apply / 主线程 calibrate(heal)、clear 可能并发，保护底片状态。
        # 只在读写状态时短暂持有；calibrate 隐藏窗口、抓屏、processEvents 的
        # 慢过程不持锁，否则录制线程的 apply 会被卡住，且 processEvents 期间
        # 若有代码等待录制线程就可能死锁。
        self._lock = threading.RLock()
        # 每次 clear / 换屏失效 / 开始新一轮标定都会 +1；标定结束提交结果前
        # 若代号已变，说明期间被清掉或被更新的一轮标定取代，丢弃本次结果。
        self._calib_gen = 0

    # ---------------- 绑定 ----------------
    def bind(self, *wins):
        self._wins = [w for w in wins if w is not None]
        return self

    def bind_more(self, *wins):
        for w in wins:
            if w is not None and w not in self._wins:
                self._wins.append(w)
        return self

    # ---------------- 几何 / 状态 ----------------
    @staticmethod
    def rect_of(w):
        """窗口在屏幕上的物理像素矩形 [x, y, w, h]（只用于日志/诊断）。"""
        try:
            hwnd = int(w.winId())
            r = _wt.RECT()
            if ctypes.windll.user32.GetWindowRect(ctypes.c_void_p(hwnd),
                                                 ctypes.byref(r)):
                if r.right > r.left and r.bottom > r.top:
                    return [int(r.left), int(r.top),
                            int(r.right - r.left), int(r.bottom - r.top)]
        except Exception:
            pass
        try:                  # 兜底：Qt 逻辑坐标 × DPR
            g = w.frameGeometry()
            k = float(w.devicePixelRatioF() or 1.0)
            return [int(round(g.x() * k)), int(round(g.y() * k)),
                    int(round(g.width() * k)), int(round(g.height() * k))]
        except Exception:
            return None

    def rects(self):
        out = []
        for w in self._wins:
            try:
                if w.isVisible():
                    r = self.rect_of(w)
                    if r:
                        out.append(tuple(r))
            except Exception:
                continue
        return out

    def set_frame_monitor(self, mon):
        """告诉 mask 之后的帧来自哪块屏（尺寸变了会自动要求重新标定）。"""
        self._set_frame_monitor(mon, invalidate=True)

    def _set_frame_monitor(self, mon, invalidate=True):
        if not mon:
            return
        with self._lock:
            if self._mon is None or (int(mon.get("width") or 0),
                                     int(mon.get("height") or 0)) != \
                    (int(self._mon.get("width") or 0), int(self._mon.get("height") or 0)):
                self.calibrated = False
                self._patch = None
                if invalidate:
                    # 外部换屏：让正在进行的标定结果作废
                    self._calib_gen += 1
            self._mon = dict(mon)
            self._mons_cache = None          # 显示器拓扑可能变了，重取

    def covers(self) -> bool:
        """工具条是否已经被可靠地"擦"掉了（等价于：标定成功且未失效）。"""
        return bool(self.enabled and self.calibrated and self._patch is not None)

    # ---------------- 标定 ----------------
    def refresh(self, mon=None) -> bool:
        """兼容旧调用名：等于 calibrate()。"""
        return self.calibrate(mon)

    @staticmethod
    def _screen_size(wins):
        """窗口所在屏的**物理像素**尺寸（= 该屏帧的尺寸）；取不到返回 None。"""
        for w in wins:
            try:
                scr = w.screen()
                geo = scr.geometry()
                dpr = float(w.devicePixelRatioF() or 1.0)
                return (int(round(geo.width() * dpr)),
                        int(round(geo.height() * dpr)))
            except Exception:
                continue
        return None

    def _qt_rects(self, frame_size):
        """把窗口的 Qt 几何换算成"这块屏的帧本地物理像素"矩形。

        这是整套算法的地基：Qt 知道窗口在哪块屏（screen.geometry 是逻辑坐标）、
        这块屏的 DPR；`(窗口逻辑坐标 - 屏幕逻辑原点) × DPR` 就是**该屏物理像素**
        —— 也就是 `grab(mon)` 抓出来的那张图的坐标系。全程不碰 mss 的虚拟桌面
        坐标，所以负原点、混 DPI 都不会错位。
        两条路径：
          1. 窗口所在屏的物理尺寸 == 帧尺寸 → 直接换算（录单块屏，最常见）；
          2. 帧尺寸 == mss 合并虚拟桌面（mons[0]，录"全部屏幕"）→ 先找到窗口
             所在屏对应的 mss 单屏矩形（按物理尺寸匹配），再用
             `mss矩形原点 + (窗口逻辑偏移 × mss宽/逻辑宽)` 映射进合并坐标。
             mss 的合并图里每块单屏矩形就是它在合并坐标系里的真实位置，
             所以这个映射对负原点、混合 DPI 同样成立。
        帧尺寸两条都对不上 → 说明窗口不在正在抓的画面里（跳过，走 diff 兜底）。
        """
        out = []
        mons = None
        for w in self._wins:
            if not self._visible(w):
                continue
            try:
                scr = w.screen()
                geo = scr.geometry()
                dpr = float(w.devicePixelRatioF() or 1.0)
                sw, sh = int(round(geo.width() * dpr)), int(round(geo.height() * dpr))
                g = w.frameGeometry()
                if frame_size and (sw, sh) == (int(frame_size[0]), int(frame_size[1])):
                    x0 = int(round((g.x() - geo.x()) * dpr))
                    y0 = int(round((g.y() - geo.y()) * dpr))
                    x1 = x0 + int(round(g.width() * dpr))
                    y1 = y0 + int(round(g.height() * dpr))
                    if x1 - x0 >= 2 and y1 - y0 >= 2:
                        out.append((x0, y0, x1, y1))
                    continue
                # ---- 合并虚拟桌面映射 ----
                if mons is None:
                    mons = self._mss_monitors()
                if not mons or not frame_size:
                    continue
                m0 = mons[0]
                if (int(m0.get("width") or 0), int(m0.get("height") or 0)) != \
                        (int(frame_size[0]), int(frame_size[1])):
                    continue                    # 帧既不是单屏也不是合并桌面
                hit = None
                for m in mons[1:]:
                    if (int(m.get("width") or 0), int(m.get("height") or 0)) == (sw, sh):
                        hit = m
                        break
                if hit is None:
                    continue                    # 找不到窗口所在屏对应的 mss 矩形
                kx = (int(hit["width"]) / float(geo.width())) or dpr
                ky = (int(hit["height"]) / float(geo.height())) or dpr
                x0 = int(round(int(hit["left"]) + (g.x() - geo.x()) * kx))
                y0 = int(round(int(hit["top"]) + (g.y() - geo.y()) * ky))
                x1 = x0 + int(round(g.width() * kx))
                y1 = y0 + int(round(g.height() * ky))
                if x1 - x0 >= 2 and y1 - y0 >= 2:
                    out.append((x0, y0, x1, y1))
            except Exception:
                continue
        return out

    def _mss_monitors(self):
        """mss 的显示器列表（[0] 是合并虚拟桌面），带缓存。"""
        cache = getattr(self, "_mons_cache", None)
        if cache:
            return cache
        try:
            import mss
            with mss.mss() as s:
                self._mons_cache = [dict(m) for m in s.monitors]
        except Exception:
            self._mons_cache = []
        return self._mons_cache

    def calibrate(self, mon=None, attempts: int = 3) -> bool:
        """量出工具条在画面里的真实位置，并存下那块"没有工具条"的桌面。

        位置来源有两条，优先第一条：
          1. **Qt 几何**（首选）：screen.geometry + DPR 换算到该屏物理像素，
             确定性、不受任何别的窗口影响；
          2. **像素差兜底**：隐藏抓 P、显示抓 S，|P-S| 的包围盒（分块过滤 +
             多次取交集）。只在拿不到 Qt 几何时用 —— 桌面一直在动，差值法
             很容易被浏览器/播放器/焦点变化污染。
        最后隐藏工具条抓一张 P 存成 patch（内容必须是没有工具条的桌面）。
        必须在 Qt 主线程调用（要 hide/show 窗口）。返回是否标定成功。
        """
        with self._lock:
            self._calib_gen += 1
            gen = self._calib_gen
            # 与旧行为一致：一开始就作废旧底片，标定期间 apply 不贴
            self.calibrated = False
            self._patch = None
            self.last_error = ""
            self.seam_fails = 0
        try:
            result = self._calibrate_measure(mon, attempts)
        except Exception:
            # 异常照旧向上抛；本轮若仍是最新的，保持"未标定"
            with self._lock:
                if gen == self._calib_gen:
                    self.calibrated = False
                    self._patch = None
            raise
        with self._lock:
            if gen != self._calib_gen:
                # 期间被 clear / 换屏 / 新一轮标定取代：不覆盖更新的状态
                return False
            if result is None:
                self.calibrated = False
                self._patch = None
                return False
            self._box, self._inner, self._patch, self._frame_size = result
            self.seam_fails = 0
            self.calibrated = True
            return True

    def _calibrate_measure(self, mon, attempts):
        """calibrate 的测量部分：隐藏/显示窗口、抓屏，耗时且会 processEvents。

        不持有 _lock，也不改已发布的底片状态；成功返回
        (_box, _inner, _patch, _frame_size)，失败返回 None。
        """
        if not self.enabled:
            self.last_error = "遮盖已关闭"
            return None
        if mon:
            self._set_frame_monitor(mon, invalidate=False)
        wins = [w for w in self._wins if self._visible(w)]
        if not wins:
            self.last_error = "工具条不可见，无需遮盖"
            return None

        plate = None
        box = None
        # 几何必须在**窗口还显示着**的时候算：一旦 hide()，有些平台会把它从原屏幕
        # 上摘下来（screen() 变成默认屏），换算就废了。
        # 帧可能来自三种空间：mon 指定的屏 / 工具条所在屏 / 合并虚拟桌面——
        # 抓到 plate 之前不知道到底是哪个，所以各备一份矩形，抓到后按尺寸取用。
        rects_by_size = {}
        rects = []
        try:
            cands = []
            if mon and int(mon.get("width") or 0) > 0:
                cands.append((int(mon["width"]), int(mon["height"])))
            ss = self._screen_size(wins)
            if ss and ss not in cands:
                cands.append(ss)
            mons = self._mss_monitors()
            if mons:
                m0 = (int(mons[0].get("width") or 0),
                      int(mons[0].get("height") or 0))
                if m0[0] > 0 and m0 not in cands:
                    cands.append(m0)
            for c in cands:
                rects_by_size[c] = self._qt_rects(c)
            # ---- P：隐藏工具条，等画面静止后抓一张（patch 的内容来自它）----
            plate = self._grab_with_hidden(mon)
            if plate is None:
                self.last_error = "抓不到屏幕"
                return None
            rects = rects_by_size.get((plate.width, plate.height), [])
            if not rects:
                # Qt 几何对**任何候选帧空间**都量不出窗口（离屏/无 screen 信息的
                # 替身窗口）→ 只能交给 diff 兜底。
                if not any(rects_by_size.values()):
                    self.last_error = "拿不到窗口几何，交给 diff 兜底"
                elif (plate.width, plate.height) in rects_by_size:
                    # 几何可用、且明确说工具条不在这块画面里 → 确定性结论，
                    # **不许**再问 diff（真桌面上 diff 必被无关窗口的重绘污染，
                    # 糊一块垃圾 patch 出来就是伪影，见 N2）。
                    self.last_error = "工具条不在这一块屏上"
                    return None
                else:
                    self.last_error = "帧空间未知（%dx%d），交给 diff 兜底" % (
                        plate.width, plate.height)
        finally:
            for w in wins:
                try:
                    w.show()
                    w.raise_()
                except Exception:
                    pass
            _flush()

        if rects:
            box = (min(r[0] for r in rects), min(r[1] for r in rects),
                   max(r[2] for r in rects), max(r[3] for r in rects))
            # DPR 取整可能差 1~2px：外扩一点，别在边缘漏一条
            box = (max(0, box[0] - 2), max(0, box[1] - 2),
                   min(plate.width, box[2] + 2), min(plate.height, box[3] + 2))
        else:
            box = self._measure_by_diff(wins, mon, plate, attempts)
        if not box:
            return None
        x0, y0, x1, y1 = box
        # 外扩一圈：patch 里留出真实桌面内容做接缝校验
        px, py = self.pad_x, self.pad_y
        bx0 = max(0, x0 - px)
        by0 = max(0, y0 - py)
        bx1 = min(plate.width, x1 + px)
        by1 = min(plate.height, y1 + py)
        if bx1 - bx0 < 4 or by1 - by0 < 4:
            self.last_error = "工具条不在这一块屏上"
            return None
        box_p = (bx0, by0, bx1, by1)
        inner = (x0 - bx0, y0 - by0, x1 - x0, y1 - y0)
        patch = plate.crop(box_p).convert("RGB")
        return box_p, inner, patch, plate.size

    def _measure_by_diff(self, wins, mon, plate, attempts):
        """兜底：靠"隐藏/显示"两次抓屏的差异量位置（分块过滤 + 多次取交集）。

        第一次尝试直接复用 calibrate 传入的 plate（已经是"隐藏着抓的"），
        省掉一整轮稳定性等待——diff 兜底本身就是慢路径，能省则省。
        """
        boxes = []
        for i in range(max(1, int(attempts))):
            if i == 0 and plate is not None:
                p2 = plate
            else:
                p2 = self._grab_with_hidden(mon)
            if p2 is None:
                continue
            for w in wins:
                try:
                    w.show()
                    w.raise_()
                except Exception:
                    pass
            _flush()
            time.sleep(0.06)
            _flush()
            shown = self._grab_frame(mon)
            if shown is None or shown.size != p2.size:
                continue
            b = _diff_box(p2, shown)
            if b is None:
                continue
            if (b[2] - b[0]) * (b[3] - b[1]) > _MAX_REGION * p2.width * p2.height:
                continue
            boxes.append(b)
            if len(boxes) >= 2 and _near_box(boxes[-1], boxes[-2], 6) \
                    and (b[2] - b[0]) * (b[3] - b[1]) <= 0.08 * p2.width * p2.height:
                break
        if not boxes:
            self.last_error = "标定失败：拿不到窗口几何，像素差也测不出"
            return None
        box = boxes[0]
        for b in boxes[1:]:
            inter = _intersect(box, b)
            if inter is None:
                break
            box = inter
        if box is None or (box[2] - box[0]) < 4 or (box[3] - box[1]) < 4:
            small = min(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
            if (small[2] - small[0]) * (small[3] - small[1]) > 0.08 * \
                    plate.width * plate.height:
                self.last_error = "标定不可靠（多次差异区域不重合）"
                return None
            box = small
        return box

    def _grab_frame(self, mon=None):
        import mss
        try:
            from . import screen_grab
            with mss.mss() as s:
                target = mon if mon else (self._mon or s.monitors[0])
                return screen_grab.grab_monitor(target, sctx=s)
        except Exception:
            return None

    def _grab_with_hidden(self, mon=None):
        """隐藏所有浮动窗口 → 等画面静止 → 抓一张 → （保持隐藏，由调用方恢复）。"""
        wins = [w for w in self._wins if self._visible(w)]
        for w in wins:
            try:
                w.hide()
            except Exception:
                pass
        _flush()
        prev = None
        t0 = time.time()
        best = None
        for _ in range(14):
            _flush()
            time.sleep(0.035)
            _flush()
            cur = self._grab_frame(mon)
            if cur is None:
                continue
            if prev is not None and _same_image(prev, cur, tol=0.06) \
                    and (time.time() - t0) >= 0.12:
                return cur
            best = cur
            prev = cur
        return best

    # ---------------- 每帧应用 ----------------
    def _inner_box(self):
        """工具条真正占的那块矩形（帧坐标）；没标定时返回 None。"""
        if not self._box or not self._inner:
            return None
        x0, y0 = self._box[0], self._box[1]
        dx, dy, dw, dh = self._inner
        return (x0 + dx, y0 + dy, x0 + dx + dw, y0 + dy + dh)

    def scrub(self, img):
        """兜底清洗：抓到的图里工具条那块若是**纯黑块**就用底片盖掉。

        `WDA_EXCLUDEFROMCAPTURE` 被合成器排除的窗口，在某些抓屏路径（GDI /
        第三方截图工具 / 部分显卡驱动）上不是"透明"，而是**一整块纯黑**。
        黑块比工具条本身更糟：既挡内容，又像画坏了。凡是尺寸对得上、那块又
        确实是黑的，就用底片盖回去。
        """
        with self._lock:
            if img is None or not self.enabled or self._patch is None:
                return img
            if self._frame_size is None or (img.width, img.height) != self._frame_size:
                return img
            box = self._inner_box()
            if not box or not _looks_black(img, box):
                return img
            try:
                dx, dy, dw, dh = self._inner
                x0, y0 = self._box[0], self._box[1]
                piece = self._patch.crop((dx, dy, dx + dw, dy + dh))
                img.paste(piece, (x0 + dx, y0 + dy))
            except Exception as exc:
                self.last_error = str(exc)
            return img

    def apply(self, img):
        """把工具条那块用"没有工具条的桌面"盖回去；不确定就原样返回。

        只贴 patch 内部（工具条自己占的地方）；先做接缝校验，桌面变了就不贴，
        宁可这帧露出工具条 —— 见模块文档 N2。

        **例外（v2.11.1）**：接缝不符、但工具条那块在帧里是**纯黑块**时照样贴。
        那种黑块是系统"排除捕获"留下的，不是桌面内容 —— 露出黑块违背 N2 的本意
        （黑块比原样露出工具条难看得多，还挡住底下的内容）。此时贴一块略旧的
        桌面，最多是内容停了一帧，不会有人注意到。
        """
        with self._lock:
            if not self.enabled or not self.calibrated or self._patch is None:
                return img
            if self._frame_size is None or (img.width, img.height) != self._frame_size:
                # 帧尺寸和标定时不一样（换屏 / 改分辨率）：不再瞎贴
                self.seam_fails += 1
                self.stale = True
                return img
            box = self._inner_box()
            if box is None:                 # 标定数据不全：宁可不贴
                self.stale = True
                return img
            if not self._seam_ok(img):
                self.seam_fails += 1
                self.stale = True
                if not (box and _looks_black(img, box)):
                    return img          # 桌面真变了：按 N2 原样返回
                # 否则是"排除捕获"留下的黑块 → 继续往下贴底片
            self.seam_fails = 0
            try:
                dx, dy, dw, dh = self._inner
                piece = self._patch.crop((dx, dy, dx + dw, dy + dh))
                img.paste(piece, (box[0], box[1]))
            except Exception as exc:
                self.last_error = str(exc)
            return img

    def _seam_ok(self, img) -> bool:
        """接缝校验：patch 里工具条**以外**的那圈，和当前帧同位置是否还一致。

        v2.14 修复：以前只要任意一条边对得上就放行，顶部居中的计时条
        有三条边可校验，旧底片（例如标定时背后的桌面/便签窗口）偶尔
        只有一条边颜色相近就会被整块贴回来，形成截图里的“草地横带”。
        现在要求绝大多数非空接缝都一致：3 条边最多错 1 条，1~2 条边
        必须全部一致；任何一条明显不符都宁可露出工具条，也不贴旧底片。
        """
        try:
            x0, y0, x1, y1 = self._box
            dx, dy, dw, dh = self._inner
            crop = img.crop(self._box).convert("RGB")
            rings = [
                (0, 0, crop.width, dy),                          # 上
                (0, dy + dh, crop.width, crop.height),           # 下
                (0, dy, dx, dy + dh),                            # 左
                (dx + dw, dy, crop.width, dy + dh),              # 右
            ]
            diffs = []
            for r in rings:
                if r[2] - r[0] < 1 or r[3] - r[1] < 1:
                    continue
                diffs.append(_ring_diff_mean(crop, self._patch, r))
            total = len(diffs)
            good = sum(1 for d in diffs if d <= _SEAM_TOL)
            self._seam_detail = (good, total, diffs)
            if total == 0:
                return False
            if total <= 2:
                return good == total
            return good >= total - 1
        except Exception:
            self._seam_detail = (0, 0, [])
            return False

    def apply_clean(self, img, fallback_grab=None):
        """先试贴片；贴不了（没标定 / 接缝不符）就调 fallback 抓一张干净的。"""
        if self.covers():
            return self.apply(img)
        if fallback_grab is not None:
            try:
                got = fallback_grab()
                if got is not None:
                    return got
            except Exception:
                pass
        return img

    # ---------------- 物理隐藏抓帧（单帧用） ----------------
    def grab_clean(self, mon=None):
        """抓一张"工具条真正不在画面里"的截图（截图 / 抓拍专用）。

        真 hide() → 等合成器撤干净（连续两帧一致且 ≥0.12s）→ `grab(mon)` →
        恢复。抓到的尺寸天然等于该屏尺寸，不做任何裁剪或补丁。
        必须在 Qt 主线程调用（要 hide/show 窗口）。
        """
        wins = [w for w in self._wins if self._visible(w)]
        if not wins:
            return None
        img = None
        try:
            img = self._grab_with_hidden(mon)
            img = self.scrub(img)      # 万一 hide 没生效，至少把黑块盖成桌面
        finally:
            for w in wins:
                try:
                    w.show()
                    w.raise_()
                except Exception:
                    pass
            _flush()
        return img

    def clear(self):
        with self._lock:
            self._calib_gen += 1
            self._patch = None
            self.calibrated = False
            self._frame_size = None
            self._box = None
            self._inner = None
            self.seam_fails = 0
            self._seam_detail = (0, 0, [])

    # ---------------- 内部 ----------------
    @staticmethod
    def _visible(w):
        try:
            return bool(w.isVisible())
        except Exception:
            return False

    def describe(self):
        """给测试/日志用：当前标定状态。"""
        return {
            "calibrated": self.calibrated,
            "frame": self._frame_size,
            "box": self._box,
            "inner": self._inner,
            "seam_fails": self.seam_fails,
            "seam": self._seam_detail,
            "error": self.last_error,
        }


def _ring_diff_mean(crop, patch, r):
    """接缝带平均通道差。优先 numpy（录制热路径）；失败回退 ImageStat。"""
    try:
        import numpy as np
        a = np.asarray(crop.crop(r), dtype=np.int16)
        b = np.asarray(patch.crop(r), dtype=np.int16)
        if a.size == 0 or a.shape != b.shape:
            return 999.0
        return float(np.mean(np.abs(a - b)))
    except Exception:
        a = crop.crop(r)
        b = patch.crop(r)
        st = ImageStat.Stat(ImageChops.difference(a, b))
        return sum(st.mean) / max(1, len(st.mean))


def _flush():
    try:
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None:
            app.processEvents()
    except Exception:
        pass


def _diff_box(a, b, block: int = 8, need: float = 0.25):
    """两张同尺寸图的变化包围盒。

    先按 8×8 分块求"有多少比例变了"，只有整块大部分都变才算数 —— 桌面上
    随时有空光标闪烁、时钟跳秒、视频动一下，逐像素取包围盒会被一个孤立像素
    拉到整屏那么大（实测会被拉到 1915×828，交集法也救不回来）。
    """
    try:
        if a is None or b is None or a.size != b.size:
            return None
        diff = ImageChops.difference(a.convert("RGB"), b.convert("RGB"))
        mask = diff.convert("L").point(lambda v: 255 if v >= _DIFF_LEVEL else 0)
        w, h = mask.size
        bw, bh = max(1, w // block), max(1, h // block)
        small = mask.resize((bw, bh), Image.BOX)
        small = small.point(lambda v: 255 if v >= need * 255 else 0)
        bb = small.getbbox()
        if not bb:
            return None
        return (max(0, bb[0] * block - block),
                max(0, bb[1] * block - block),
                min(w, bb[2] * block + block),
                min(h, bb[3] * block + block))
    except Exception:
        return None


def _intersect(a, b):
    if a is None or b is None:
        return None
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[2], b[2]), min(a[3], b[3])
    if x1 - x0 < 2 or y1 - y0 < 2:
        return None
    return (x0, y0, x1, y1)


def _near_box(a, b, tol=6) -> bool:
    if a is None or b is None:
        return False
    return all(abs(int(a[i]) - int(b[i])) <= tol for i in range(4))


def _looks_black(img, box, thr: float = 20.0, frac: float = 0.45) -> bool:
    """这块是不是"排除捕获"留下的纯黑块。

    判据是**近黑像素占比**，不是整块均值 —— 标定出来的内框总比真实黑块大一圈
    （两侧各留了 pad，见 `_inner_box`），那圈桌面内容会把均值抬到 110 以上，
    纯黑块反而判不出来（v2.11.1 实测：黑块占 55%、均值 112，按均值判必漏）。
    真正的黑块是系统直接填 0，几乎没有"半黑"的过渡色，所以用低阈值数像素更稳。

    宁可多认：认错的代价只是把一小块略旧的桌面贴上去（一帧内就被 stale 纠正），
    漏判的代价是一整块纯黑进步骤图。
    """
    try:
        crop = img.crop(box).convert("L")
        if crop.width < 8 or crop.height < 8:
            return False
        total = crop.width * crop.height
        dark = sum(crop.histogram()[:int(thr) + 1])
        return (dark / float(total)) >= frac
    except Exception:
        return False


def _same_image(a, b, tol=0.02) -> bool:
    """两张图是否"基本一致"（抽稀后逐像素比，允许少量抖动）。"""
    try:
        if a.size != b.size:
            return False
        sa = a.convert("RGB")
        sb = b.convert("RGB")
        if sa.width > 240:
            h = max(1, int(sa.height * 240 / sa.width))
            sa = sa.resize((240, h), Image.NEAREST)
            sb = sb.resize((240, h), Image.NEAREST)
        pa, pb = sa.tobytes(), sb.tobytes()
        n = len(pa)
        if n == 0 or n != len(pb):
            return False
        # 只比 R 通道（与旧实现 range(0,n,3) 一致）；memoryview 避免 list() 爆内存
        va, vb = memoryview(pa), memoryview(pb)
        bad = 0
        pixels = n // 3
        for i in range(0, n, 3):
            if abs(va[i] - vb[i]) > 12:
                bad += 1
        return bad <= tol * float(pixels)
    except Exception:
        return False


# 兼容旧名字（测试/老代码里出现过）
def _same_plates(a, b, tol=0.02):
    try:
        ia = a[0][1] if a else None
        ib = b[0][1] if b else None
        if ia is None or ib is None:
            return False
        return _same_image(ia, ib, tol)
    except Exception:
        return False


def _removed_paste_helper_guard():
    """占位：旧版 _paste_clipped 已不再需要（不再跨坐标空间贴图）。"""
    return None
