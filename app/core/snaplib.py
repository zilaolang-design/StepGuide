# -*- coding: utf-8 -*-
"""抓拍库：PixPin 式高级截图的存储、索引与标注渲染。

为什么要独立成库（与录屏素材库 cliplib 同一套思路）：
- 「抓拍截图」是与「录制教程 / 录屏」同级的主功能，截图不属于任何一份教程；
- 截图可以带标注（矩形/椭圆/箭头/画笔/文字/序号）与 AI 结果（识文字/翻译/
  表格/公式），这些元数据跟着截图一起存、一起删；
- 抓拍库页面、系统托盘截图、全局热键、录屏中抓拍都往这一处落。

目录：<数据根>/snapshots/
  index.json              截图索引
  snap_<id>.png           原图（含标注烘焙后的成品；raw 仅存内存期使用）

标注元数据（与画布矢量思路一致：存元数据，保存时烘焙）：
    {"type": "rect"|"ellipse", "box": [x0,y0,x1,y1]}
    {"type": "arrow", "a": [x,y], "b": [x,y]}
    {"type": "pen", "pts": [[x,y],...]}
    {"type": "text", "box": [x0,y0,x1,y1], "text": "..."}
    {"type": "num", "at": [x,y], "n": 3}
所有坐标都是**截取区域内的本地像素**；颜色/线宽可选，缺省红 #e74c3c、3px。
"""
import io
import json
import os
import threading
import time
import uuid

from PIL import Image, ImageDraw

from . import storage

INDEX_NAME = "index.json"
INDEX_VER = 1
PREFIX = "snap_"
DEFAULT_COLOR = "#e74c3c"
DEFAULT_WIDTH = 4

_LOCK = threading.RLock()
_CACHE = {"mtime": None, "data": None}


# ==================================================================
# 目录与索引（照抄 cliplib 的原子写 + mtime 缓存）
# ==================================================================
def library_dir() -> str:
    """抓拍库目录（跟随设置里的存储位置）。"""
    d = os.path.join(storage.data_root(), "snapshots")
    os.makedirs(d, exist_ok=True)
    return d


def index_path() -> str:
    return os.path.join(library_dir(), INDEX_NAME)


def _empty_index() -> dict:
    return {"version": INDEX_VER, "snaps": []}


def load_index() -> dict:
    p = index_path()
    try:
        m = os.path.getmtime(p)
    except OSError:
        m = -1
    if _CACHE["mtime"] == m and _CACHE["data"] is not None:
        return {"version": _CACHE["data"].get("version", INDEX_VER),
                "snaps": [dict(s) for s in _CACHE["data"]["snaps"]]}
    if m < 0:
        data = _empty_index()
    else:
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                data = _empty_index()
        except Exception:
            data = _empty_index()
    data.setdefault("version", INDEX_VER)
    data.setdefault("snaps", [])
    _CACHE["mtime"] = m
    _CACHE["data"] = data
    return {"version": data["version"], "snaps": [dict(s) for s in data["snaps"]]}


def save_index(data: dict) -> None:
    with _LOCK:
        p = index_path()
        tmp = p + ".tmp"
        data = {"version": INDEX_VER, "snaps": list(data.get("snaps") or [])}
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
        try:
            _CACHE["mtime"] = os.path.getmtime(p)
        except OSError:
            _CACHE["mtime"] = None
        _CACHE["data"] = data


def new_id() -> str:
    return uuid.uuid4().hex[:10]


def path_of(rec: dict) -> str:
    name = (rec or {}).get("file") or ""
    if not name:
        return ""
    p = name if os.path.isabs(name) else os.path.join(library_dir(), name)
    return p if os.path.isfile(p) else ""


def size_of(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def fmt_size(n: int) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024.0
    return "%.1f GB" % n


def list_snaps(search: str = "") -> list:
    """列出截图（新的在前），跳过文件已被外部删除的条目。"""
    out = []
    q = (search or "").strip().lower()
    for rec in load_index().get("snaps", []):
        p = path_of(rec)
        if not p:
            continue
        rec = dict(rec)
        rec["path"] = p
        rec["size"] = size_of(p)
        if q and q not in (rec.get("title") or "").lower() \
                and q not in os.path.basename(p).lower():
            continue
        out.append(rec)
    out.sort(key=lambda r: (r.get("created") or "", r.get("id") or ""), reverse=True)
    return out


def get(sid: str):
    for rec in load_index().get("snaps", []):
        if rec.get("id") == sid:
            rec = dict(rec)
            rec["path"] = path_of(rec)
            rec["size"] = size_of(rec["path"])
            return rec
    return None


def total_size() -> int:
    return sum(size_of(path_of(r)) for r in load_index().get("snaps", []))


# ==================================================================
# 入库 / 修改 / 删除
# ==================================================================
def _unique_file(ext: str) -> tuple:
    d = library_dir()
    for _ in range(200):
        sid = new_id()
        name = "%s%s%s" % (PREFIX, sid, ext)
        if not os.path.exists(os.path.join(d, name)):
            return sid, name
    sid = uuid.uuid4().hex
    return sid, "%s%s%s" % (PREFIX, sid, ext)


def add_image(img, title: str = "", source: str = "", anns=None) -> dict:
    """把一张 PIL 图收进抓拍库，返回记录（失败返回 {}）。

    img: PIL.Image（已经烘焙好标注的成品图）
    anns: 标注元数据列表（原样存进索引，方便以后参考；成品图以烘焙为准）
    """
    if img is None:
        return {}
    sid, name = _unique_file(".png")
    dst = os.path.join(library_dir(), name)
    try:
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
        img.save(dst, "PNG")
    except Exception:
        return {}
    rec = {
        "id": sid,
        "file": name,
        "title": (title or time.strftime("抓拍 %m-%d %H:%M:%S")).strip(),
        "w": int(img.width),
        "h": int(img.height),
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": source,          # "tray" / "hotkey" / "clip" / "record"
        "anns": list(anns or []),
        "ai": {},                  # {"ocr": "...", "translate": ...}
    }
    with _LOCK:
        data = load_index()
        data["snaps"].append(rec)
        save_index(data)
    return dict(rec, path=dst, size=size_of(dst))


def add_file(src: str, title: str = "", source: str = "") -> dict:
    """把磁盘上已有的一张图收进库（录屏抓拍等场景）。"""
    if not src or not os.path.isfile(src):
        return {}
    try:
        img = Image.open(src)
        img.load()
    except Exception:
        return {}
    return add_image(img, title=title, source=source)


def update(sid: str, **kw) -> dict:
    with _LOCK:
        data = load_index()
        rec = None
        for s in data["snaps"]:
            if s.get("id") == sid:
                rec = s
                break
        if rec is None:
            return {}
        rec.update({k: v for k, v in kw.items() if v is not None})
        save_index(data)
    return dict(rec)


def rename(sid: str, title: str) -> bool:
    return bool(update(sid, title=(title or "").strip() or "未命名截图"))


def set_ai(sid: str, kind: str, text: str) -> dict:
    """保存一次 AI 识别结果（ocr / translate / table / formula）。"""
    with _LOCK:
        data = load_index()
        rec = None
        for s in data["snaps"]:
            if s.get("id") == sid:
                rec = s
                break
        if rec is None:
            return {}
        ai = dict(rec.get("ai") or {})
        ai[kind] = text
        rec["ai"] = ai
        save_index(data)
    return dict(rec)


def remove(sid: str, delete_files: bool = True) -> bool:
    with _LOCK:
        data = load_index()
        keep, rec = [], None
        for s in data["snaps"]:
            if s.get("id") == sid:
                rec = s
            else:
                keep.append(s)
        if rec is None:
            return False
        data["snaps"] = keep
        save_index(data)
    if delete_files and rec:
        p = path_of(rec)
        if p:
            try:
                os.remove(p)
            except OSError:
                pass
    return True


# ==================================================================
# 标注渲染（PIL；坐标=截取区域本地像素）
# ==================================================================
def _font(size: int = 20, bold: bool = True):
    from PIL import ImageFont
    for name in ("msyhbd.ttc", "msyh.ttc", "simhei.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _rgba(color: str, alpha: int = 255):
    from PIL import ImageColor
    try:
        r, g, b = ImageColor.getrgb(color)[:3]
    except Exception:
        r, g, b = (231, 76, 60)
    return (r, g, b, alpha)


def apply_annotations(img, anns: list, color: str = DEFAULT_COLOR,
                      width: int = DEFAULT_WIDTH):
    """把标注元数据烘焙进图里，返回新图（RGBA 输入保持 RGBA）。

    标注类型（PixPin 同款能力）：
      rect / ellipse  矩形、椭圆（可填充 fill，可虚线 dash）
      line            直线
      arrow           箭头（head="solid" 实心三角 / "open" 单线箭头）
      pen             画笔（随手画）
      marker          荧光笔（半透明粗线，alpha≈90）
      text            文字（按框宽自动折行）
      num             序号圆标
      mosaic          马赛克（把该区域像素化）

    线宽 width、颜色 color、虚线 dash 都按单条元数据来，缺省用函数参数。

    **抗锯齿（v2.12）**：PIL 的 ImageDraw 一点抗锯齿都没有。旧版把**整张
    底图**放大 K 倍画一层再缩回，于是 4K 降到 1.5×、8K 直接 1×（等于没抗锯
    齿），而且 LANCZOS 缩回会在全透明区留下带色振铃像素，就是标识周围的
    「毛边 / 彩色亮边」。

    现在改为**逐条标注的局部 ROI**：只把这一条标注的包围盒放大 4 倍画，
    按面积平均（BOX）缩回，再贴回原坐标。倍数只看 ROI 面积，与整屏分辨率
    无关；透明区零渗色，底图一个像素都不动。马赛克直接改底图，不参与。
    """
    if not anns:
        return img
    from . import resample

    work = img.convert("RGBA")
    vector = []
    for a in anns:
        if str(a.get("type") or "") == "mosaic":
            work = _pixelate(work, a.get("box"), int(a.get("block") or 12))
        else:
            vector.append(a)
    if not vector:
        return work

    out = work.copy()
    for a in vector:
        # 文字会按框宽折行、可能向下撑出框，求包围盒时先把这部分预留出来
        b = dict(a)
        if str(b.get("type") or "") == "text":
            bx = [float(v) for v in (b.get("box") or [0, 0, 0, 0])]
            fs = max(12.0, float(b.get("size") or 22))
            bw = max(40.0, bx[2] - bx[0])
            nlines = max(1, int(len(str(b.get("text") or "")) * fs * 0.6 / bw) + 1)
            bx[3] = float(bx[3]) + nlines * fs * 1.45 + fs
            b["box"] = bx
        # 箭头头、荧光笔粗细、序号圆都要留边
        pad = max(28, int(max(width, 4) * 8))
        roi = resample.union_bbox([b], pad=pad, limit=work.size)
        if not roi:
            continue
        rx0, ry0, rx1, ry1 = roi
        rw, rh = rx1 - rx0, ry1 - ry0
        k = max(1, int(_ssaa_factor((rw, rh))))
        if k > 1:
            big = Image.new("RGBA", (rw * k, rh * k), (0, 0, 0, 0))
            _paint_anns(ImageDraw.Draw(big),
                        [resample.shift_ann(a, rx0, ry0)],
                        color, width, float(k))
            tile = resample.downsample_rgba(big, (rw, rh))
        else:
            tile = Image.new("RGBA", (rw, rh), (0, 0, 0, 0))
            _paint_anns(ImageDraw.Draw(tile),
                        [resample.shift_ann(a, rx0, ry0)],
                        color, width, 1.0)
        out.alpha_composite(tile, (rx0, ry0))
    return out


# v2.12：倍数只按「这一条标注的包围盒面积」挑，不再按整屏面积降级。
# 兼容旧调用与对比脚本（tests/preview_snap_sharp.py 会把它打桩成 1.0
# 来模拟改造前的无超采样效果）。
SSAA_MAX_PIXELS = 6_000_000       # 保留常量名，老代码/测试引用得到
SSAA_MID_PIXELS = 20_000_000
_HARD_PIXELS = 48_000_000         # 单块超采样图层的像素硬上限（约 192MB）


def _ssaa_factor(size):
    from . import resample
    px = max(1, int(size[0]) * int(size[1]))
    k = resample.ssaa_factor(px, resample.SSAA_SHAPE)
    # ssaa_factor 下限是 2；单条标注本身就接近整屏时再兜一层，避免爆内存。
    # 这种大矩形的边是水平/垂直线，本来就没有斜线锯齿，降倍损失极小。
    while k > 1 and px * k * k > _HARD_PIXELS:
        k -= 1
    return float(k)


def _paint_anns(d, anns, color, width, k: float = 1.0):
    """把标注画进图层；k = 超采样倍数（几何量全部 ×k）。"""
    for a in anns:
        t = str(a.get("type") or "")
        c = _rgba(a.get("color") or color, int(a.get("alpha") or 255))
        w = max(1, int(round(float(a.get("width") or width) * k)))
        dash = bool(a.get("dash"))
        dpat = (10 * k, 7 * k)
        if t in ("rect", "ellipse"):
            box = [v * k for v in _norm_box(a.get("box"))]
            if a.get("fill"):
                d.rectangle(box, fill=_rgba(a.get("color") or color, 46))
                if t == "ellipse":
                    d.ellipse(box, fill=_rgba(a.get("color") or color, 46))
            if dash and t == "rect":
                _dash_rect(d, box, c, w, dpat)
            elif t == "rect":
                d.rectangle(box, outline=c, width=w)
            elif dash:
                _dash_ellipse(d, box, c, w, steps=int(round(72 * k)))
            else:
                d.ellipse(box, outline=c, width=w)
        elif t == "line":
            ax, ay = (a.get("a") or [0, 0])[:2]
            bx, by = (a.get("b") or [0, 0])[:2]
            ax, ay, bx, by = ax * k, ay * k, bx * k, by * k
            if dash:
                _dash_line(d, (ax, ay), (bx, by), c, w, dpat)
            else:
                d.line([ax, ay, bx, by], fill=c, width=w)
        elif t == "arrow":
            ax, ay = (a.get("a") or [0, 0])[:2]
            bx, by = (a.get("b") or [0, 0])[:2]
            ax, ay, bx, by = ax * k, ay * k, bx * k, by * k
            d.line([ax, ay, bx, by], fill=c, width=w)
            _arrow_head(d, ax, ay, bx, by, c, w,
                        a.get("head") or "open", k)
        elif t in ("pen", "marker"):
            pts = [(float(p[0]) * k, float(p[1]) * k)
                   for p in (a.get("pts") or [])]
            if len(pts) >= 2:
                lw = max(2, int(round(w * 3.5))) if t == "marker" else w
                d.line(pts, fill=c, width=lw, joint="curve")
                r = lw / 2.0
                for pt in (pts[0], pts[-1]):
                    d.ellipse([pt[0] - r, pt[1] - r, pt[0] + r, pt[1] + r],
                              fill=c)
        elif t == "text":
            box = [float(v) for v in (a.get("box") or [0, 0, 0, 0])]
            txt = str(a.get("text") or "")
            if txt:
                _draw_text(d, box, txt, c, float(a.get("size") or 22), k)
        elif t == "num":
            x, y = (a.get("at") or [0, 0])[:2]
            _draw_badge(d, x * k, y * k, int(a.get("n") or 1), c, k)


def _norm_box(box):
    b = [float(v) for v in (box or [0, 0, 0, 0])]
    if b[2] < b[0]:
        b[0], b[2] = b[2], b[0]
    if b[3] < b[1]:
        b[1], b[3] = b[3], b[1]
    return b


def _dash_line(d, p0, p1, col, w, dash=(10, 7)):
    """手绘虚线（PIL 没有虚线样式，按段拆）。"""
    import math
    x0, y0 = p0
    x1, y1 = p1
    total = math.hypot(x1 - x0, y1 - y0)
    if total < 1:
        return
    ux, uy = (x1 - x0) / total, (y1 - y0) / total
    on, off = dash
    pos = 0.0
    while pos < total:
        seg = min(on, total - pos)
        d.line([x0 + ux * pos, y0 + uy * pos,
                x0 + ux * (pos + seg), y0 + uy * (pos + seg)], fill=col, width=w)
        pos += on + off


def _dash_rect(d, box, col, w, dash=(10, 7)):
    x0, y0, x1, y1 = box
    _dash_line(d, (x0, y0), (x1, y0), col, w, dash)
    _dash_line(d, (x1, y0), (x1, y1), col, w, dash)
    _dash_line(d, (x1, y1), (x0, y1), col, w, dash)
    _dash_line(d, (x0, y1), (x0, y0), col, w, dash)


def _dash_ellipse(d, box, col, w, steps=72):
    """虚线椭圆：按角度拆段。"""
    import math
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    rx, ry = (x1 - x0) / 2.0, (y1 - y0) / 2.0
    prev = None
    for i in range(steps + 1):
        ang = 2 * math.pi * i / steps
        p = (cx + rx * math.cos(ang), cy + ry * math.sin(ang))
        if prev is not None and (i // 2) % 2 == 0:
            d.line([prev, p], fill=col, width=w)
        prev = p


def _pixelate(img, box, block=12):
    """把 box 区域像素化成马赛克（块越大越糊）。"""
    if not box:
        return img
    x0, y0, x1, y1 = [int(round(v)) for v in _norm_box(box)]
    x0, x1 = max(0, x0), min(img.width, x1)
    y0, y1 = max(0, y0), min(img.height, y1)
    if x1 - x0 < 2 or y1 - y0 < 2:
        return img
    block = max(4, int(block))
    region = img.crop((x0, y0, x1, y1))
    small = region.resize((max(1, (x1 - x0) // block),
                           max(1, (y1 - y0) // block)), Image.BILINEAR)
    region = small.resize(region.size, Image.NEAREST)
    out = img.copy()
    out.paste(region, (x0, y0))
    return out


def _arrow_head(d, ax, ay, bx, by, col, w, style="open", k=1.0):
    import math
    ang = math.atan2(by - ay, bx - ax)
    L = max(12 * k, w * 4)
    if style == "solid":
        pts = [(bx, by)]
        for da in (math.radians(155), math.radians(-155)):
            pts.append((bx + L * math.cos(ang + da), by + L * math.sin(ang + da)))
        d.polygon(pts, fill=col)
        return
    for da in (math.radians(152), math.radians(-152)):
        x = bx + L * math.cos(ang + da)
        y = by + L * math.sin(ang + da)
        d.line([bx, by, x, y], fill=col, width=w)


def shift_anns(anns, dx, dy):
    """把标注元数据的坐标整体平移（冻结帧坐标 → 裁切图本地坐标）。"""
    out = []
    for a in anns or []:
        b = dict(a)
        t = b.get("type")
        if t in ("rect", "ellipse", "text", "mosaic") and b.get("box"):
            bx = [float(v) for v in b["box"]]
            b["box"] = [bx[0] + dx, bx[1] + dy, bx[2] + dx, bx[3] + dy]
        elif t in ("line", "arrow"):
            for key in ("a", "b"):
                if b.get(key):
                    p = b[key]
                    b[key] = [p[0] + dx, p[1] + dy]
        elif t in ("pen", "marker") and b.get("pts"):
            b["pts"] = [[p[0] + dx, p[1] + dy] for p in b["pts"]]
        elif t == "num" and b.get("at"):
            p = b["at"]
            b["at"] = [p[0] + dx, p[1] + dy]
        out.append(b)
    return out


def _wrap_lines(d, raw, f, maxw):
    """折行：**优先在空格处断**，单词本身超宽才按字符硬拆。

    纯逐字折行会把 "PDF" 拆成 "P" + "DF"，中文段落没有空格，
    整段当"一个词"→ 自然退回逐字折行（与旧行为一致）。
    """
    lines = []
    for para in (str(raw).splitlines() or [""]):
        cur = ""
        for word in para.split(" "):
            cand = word if not cur else cur + " " + word
            if d.textlength(cand, font=f) <= maxw:
                cur = cand
                continue
            if cur:
                lines.append(cur)
                cur = ""
            if d.textlength(word, font=f) <= maxw:
                cur = word
                continue
            for ch in word:                 # 超长英文/URL：按字符拆
                if cur and d.textlength(cur + ch, font=f) > maxw:
                    lines.append(cur)
                    cur = ch
                else:
                    cur += ch
        lines.append(cur)
    return lines


def _draw_text(d, box, txt, col, size, k=1.0):
    f = _font(int(max(12.0, float(size)) * k))
    x, y = box[0] * k, box[1] * k
    maxw = max(40.0, (box[2] - box[0]) if box[2] > box[0] else 10 ** 6) * k
    line_h = int(size * 1.45 * k)
    for line in _wrap_lines(d, txt, f, maxw):
        d.text((x, y), line, font=f, fill=col)
        y += line_h


def _draw_badge(d, x, y, n, col, k=1.0):
    r = 13.0 * k
    d.ellipse([x - r, y - r, x + r, y + r], fill=col)
    f = _font(int(15 * k))
    s = str(n)
    tw = d.textlength(s, font=f)
    d.text((x - tw / 2, y - 9 * k), s, font=f, fill=(255, 255, 255, 255))


def crop_region(img, box):
    """矩形裁切（屏幕冻结帧坐标 → 成品图）。"""
    x0, y0, x1, y1 = [int(round(v)) for v in box]
    x0, x1 = sorted((max(0, x0), min(img.width, x1)))
    y0, y1 = sorted((max(0, y0), min(img.height, y1)))
    if x1 - x0 < 2 or y1 - y0 < 2:
        return None
    return img.crop((x0, y0, x1, y1))


def crop_lasso(img, pts):
    """异形（多边形套索）裁切：框外像素转透明，返回 RGBA 成品。"""
    if len(pts or []) < 3:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    x0, y0 = int(min(xs)), int(min(ys))
    x1, y1 = int(max(xs)) + 1, int(max(ys)) + 1
    x0, x1 = max(0, x0), min(img.width, x1)
    y0, y1 = max(0, y0), min(img.height, y1)
    if x1 - x0 < 2 or y1 - y0 < 2:
        return None
    region = img.crop((x0, y0, x1, y1)).convert("RGBA")
    from PIL import ImageDraw as _D
    mask = Image.new("L", region.size, 0)
    md = _D.Draw(mask)
    md.polygon([(px - x0, py - y0) for px, py in pts], fill=255)
    region.putalpha(mask)
    return region


def png_bytes(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()
