# -*- coding: utf-8 -*-
"""页面渲染（分层）：

    画布 canvas  →  截图 shot_box  →  录屏 clip_box  →  标注（烘焙在截图上）

- 画布：整页底色与尺寸；
- 截图：一张图片，可移动、可缩放（标注跟着它走）；
- 录屏：一段视频/GIF，可移动、可缩放（静态格式里显示封面帧 + 播放角标）；
- 标注：矢量图层，绘制在截图之上（导出时烘焙）。
"""
import os

from PIL import Image, ImageDraw
from PySide6.QtGui import QImage

from . import resample, storage
from .annotate import (DEFAULT_SIZE, DEFAULT_STYLE, annotate,
                       apply_annotations)


# ==================================================================
# 设置
# ==================================================================
def marker_options(cfg=None) -> dict:
    """从设置里取出鼠标标识的绘制参数。"""
    cfg = cfg if cfg is not None else storage.load_config()
    try:
        size = int(cfg.get("marker_size", DEFAULT_SIZE))
    except Exception:
        size = DEFAULT_SIZE
    return {
        "color": cfg.get("marker_color") or "#e74c3c",
        "style": cfg.get("marker_style") or DEFAULT_STYLE,
        "size": size,
        "custom": cfg.get("marker_image") or "",
    }


def _hex_rgb(s, default=(255, 255, 255)):
    s = (s or "").strip()
    if s.startswith("#") and len(s) in (7, 4):
        try:
            if len(s) == 7:
                return tuple(int(s[i:i + 2], 16) for i in (1, 3, 5))
            return tuple(int(c * 2, 16) for c in s[1:])
        except Exception:
            pass
    return default


# ==================================================================
# 页面几何
# ==================================================================
def fit_box(cw: int, ch: int, iw: int, ih: int, margin: int = 0):
    """把 iw×ih 的图等比放进 cw×ch 的画布，居中返回 [x, y, w, h]。"""
    aw, ah = max(1, cw - margin * 2), max(1, ch - margin * 2)
    s = min(aw / float(iw or 1), ah / float(ih or 1))
    w, h = max(1, int(round(iw * s))), max(1, int(round(ih * s)))
    return [(cw - w) // 2, (ch - h) // 2, w, h]


def canvas_16_9(iw: int, ih: int):
    """按截图宽度生成 16:9 画布尺寸。"""
    cw = int(iw)
    ch = int(round(iw * 9 / 16.0))
    return max(320, cw), max(180, ch)


def canvas_for_image(iw: int, ih: int):
    """给一张现成的图挑画布：优先 16:9，但**绝不把图缩小**。

    抓拍是用户框选的一小块（常是方块或竖长条），按 16:9 塞进去要缩
    （600×400 塞进 600×338 就缩 15%）——像素本来就不多，一缩就糊。
    这里在 16:9 基础上按需把画布撑大，图始终 1:1 放进去。
    """
    cw, ch = canvas_16_9(iw, ih)
    if ih > ch:
        ch = int(ih)
        cw = max(cw, int(round(ch * 16 / 9.0)))
    if iw > cw:
        cw = int(iw)
    return max(320, cw), max(180, ch)


def default_clip_box(cw: int, ch: int):
    """录屏默认放在右下角，宽约 36%，16:9。"""
    w = int(cw * 0.36)
    h = int(round(w * 9 / 16.0))
    if h > ch * 0.55:
        h = int(ch * 0.55)
        w = int(round(h * 16 / 9.0))
    m = int(min(cw, ch) * 0.035) or 8
    return [cw - w - m, ch - h - m, max(1, w), max(1, h)]


def clip_page_step(guide, info, idx=1, title="", fill=None):
    """把一段录屏做成「视频独占整页画布」的步骤（kind="clip"）。

    info 来自 `ClipRecorder.finished`：{video,gif,poster,duration,voice,...}。
    页面图用封面帧（导出 PDF / 静态预览时看到的就是第一帧），录屏框铺满画布；
    画布尺寸默认取封面帧原始尺寸，也可以由 fill=(w, h) 指定。
    """
    import shutil

    poster = guide.clip_path(info.get("poster") or "")
    img = None
    if poster and os.path.isfile(poster):
        try:
            img = Image.open(poster).convert("RGB")
        except Exception:
            img = None
    if img is None:
        w0, h0 = (fill or (1920, 1080))
        img = Image.new("RGB", (int(w0), int(h0)), (10, 14, 18))
    cw, ch = (int(fill[0]), int(fill[1])) if fill else img.size
    cw, ch = max(160, cw), max(90, ch)

    name = guide.unique_step_file()
    raw = guide.raw_name_of(name)
    p_raw = os.path.join(guide.steps_dir, raw) if raw else ""
    try:
        if p_raw:
            img.save(p_raw, "PNG", compress_level=3)
            shutil.copyfile(p_raw, os.path.join(guide.steps_dir, name))
        else:
            img.save(os.path.join(guide.steps_dir, name), "PNG", compress_level=3)
    except Exception:
        name, raw = "", ""

    dur = float(info.get("duration") or 0.0)
    if not title:
        title = ("录屏 %.1f 秒" % dur) if dur else "录屏片段"
    return storage.Step(
        idx=idx, image=name, title=title,
        video=info.get("video", ""), gif=info.get("gif", ""),
        poster=info.get("poster", ""), duration=dur,
        raw=raw, clicks=[], kind="clip",
        canvas={"w": cw, "h": ch, "bg": "#000000"},
        shot_box=[0, 0, cw, ch], clip_box=[0, 0, cw, ch],
        voice=info.get("voice", ""), voice_dur=float(info.get("audio_sec") or 0.0))


def detach_clip(step):
    """把页面上的录屏摘下来（片段文件留着），返回原信息供搬到新页。"""
    info = {"video": step.video, "gif": step.gif, "poster": step.poster,
            "duration": step.duration, "voice": getattr(step, "voice", ""),
            "audio_sec": getattr(step, "voice_dur", 0.0)}
    step.video = ""
    step.gif = ""
    step.poster = ""
    step.duration = 0.0
    step.clip_box = []
    return info


def image_size(guide, step):
    """截图在页面上的实际尺寸（已按裁切框缩小的部分算）。"""
    p = guide.image_path(step)
    try:
        with Image.open(p) as im:
            fw, fh = im.size
    except Exception:
        fw, fh = 1280, 720
    r = crop_rect(step)
    if r:
        x, y, w, h = r
        return (max(1, min(w, fw - max(0, x))), max(1, min(h, fh - max(0, y))))
    return (fw, fh)


def page_geometry(guide, step):
    """返回 (canvas_w, canvas_h, bg, shot_box, clip_box)；缺省值按截图尺寸补。"""
    iw, ih = image_size(guide, step)
    c = step.canvas or {}
    try:
        cw = int(c.get("w") or iw)
        ch = int(c.get("h") or ih)
    except Exception:
        cw, ch = iw, ih
    bg = c.get("bg") or "#ffffff"
    box = list(step.shot_box) if step.shot_box else [0, 0, cw, ch]
    if len(box) != 4 or box[2] <= 0 or box[3] <= 0:
        box = [0, 0, cw, ch]
    clip = list(step.clip_box) if step.clip_box else []
    if (len(clip) != 4 or clip[2] <= 0) and (step.video or step.gif):
        if getattr(step, "kind", "") in ("canvas", "clip"):
            # 空白画布 / 录屏专页：视频铺满整张画布
            clip = [0, 0, cw, ch]
        else:
            clip = default_clip_box(cw, ch)
        step.clip_box = clip
    elif len(clip) != 4:
        clip = []
    return cw, ch, bg, box, clip


def materialize(guide, step):
    """把默认几何写回步骤对象（老数据/新建页面都补齐）。"""
    cw, ch, bg, box, clip = page_geometry(guide, step)
    step.canvas = {"w": cw, "h": ch, "bg": bg}
    step.shot_box = box
    step.clip_box = clip
    return step.canvas, step.shot_box, step.clip_box


# ==================================================================
# 各图层
# ==================================================================
def crop_rect(step):
    """步骤的裁切框 [x,y,w,h]（原图像素）；没裁或非法返回 None。"""
    c = getattr(step, "crop", None) or []
    if len(c) != 4:
        return None
    try:
        x, y, w, h = [int(round(float(v))) for v in c]
    except Exception:
        return None
    if w <= 0 or h <= 0:
        return None
    return [x, y, w, h]


def apply_crop(img: Image.Image, step) -> Image.Image:
    """按 step.crop 裁掉多余部分（坐标以未裁切的原图为基准）。"""
    r = crop_rect(step)
    if not r:
        return img
    x, y, w, h = r
    x = max(0, min(x, img.width - 1))
    y = max(0, min(y, img.height - 1))
    box = (x, y, min(img.width, x + w), min(img.height, y + h))
    if box[2] - box[0] < 8 or box[3] - box[1] < 8:
        return img
    return img.crop(box)


def render_step_image(guide, step, skip_text=False) -> Image.Image:
    """截图图层：打开步骤图并烘焙标注，最后按需裁切（原生尺寸）。

    skip_text=True：不把文字/文本框烤进图里（导出时改画成真正的文本对象）。
    """
    path = guide.image_path(step)
    img = Image.open(path).convert("RGB")
    if getattr(step, "annotations", None):
        img = apply_annotations(img, step.annotations, assets_dir=guide.assets_dir,
                                text_style=storage.text_style(),
                                skip_text=skip_text)
    return apply_crop(img, step)


def clip_frame(guide, step):
    """录屏图层的静态一帧（封面帧优先，其次 GIF 首帧）。"""
    for name in (step.poster, step.gif):
        if not name:
            continue
        p = guide.clip_path(name)
        if not os.path.isfile(p):
            continue
        try:
            im = Image.open(p)
            im.seek(0)
            return im.convert("RGB")
        except Exception:
            continue
    return None


def _play_badge_layer(size, box):
    """录屏封面中央的播放角标（v2.12：局部 4× 超采样，圆弧/三角不再有台阶）。

    旧版在整页 RGBA 图层上 1:1 直接 ellipse + polygon，导出图放大看边缘
    全是锯齿。这里只在角标那一小块画 k 倍瓦片，再按面积平均缩回，
    既不整屏放大，也不会有 LANCZOS 的透明区色晕。
    """
    x, y, w, h = [int(v) for v in box]
    r = max(14, int(min(w, h) * 0.16))
    cx, cy = x + w // 2, y + h // 2
    pad = r + 4
    x0, y0 = max(0, cx - pad), max(0, cy - pad)
    x1, y1 = min(size[0], cx + pad + 1), min(size[1], cy + pad + 1)
    tw, th = x1 - x0, y1 - y0
    if tw < 4 or th < 4:
        return None
    k = resample.SSAA_BADGE
    tile = Image.new("RGBA", (tw * k, th * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(tile)
    lx, ly, rr = (cx - x0) * k, (cy - y0) * k, r * k
    d.ellipse([lx - rr, ly - rr, lx + rr, ly + rr], fill=(12, 16, 14, 165))
    d.polygon([(lx - rr * 0.34, ly - rr * 0.48),
               (lx - rr * 0.34, ly + rr * 0.48),
               (lx + rr * 0.52, ly)], fill=(255, 255, 255, 235))
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    layer.alpha_composite(resample.downsample_rgba(tile, (tw, th)), (x0, y0))
    return layer


def _draw_play_badge(d, box, cw, ch):
    """兼容旧调用：把超采样角标叠加到 d 所属的 RGBA 图层上。"""
    layer = _play_badge_layer((cw, ch), box)
    img = getattr(d, "_image", None)
    if layer is None or img is None:
        return
    img.paste(Image.alpha_composite(img.convert("RGBA"), layer), (0, 0))


def _measure_text(text, size, bold=True, family="微软雅黑"):
    """用 PIL 量文字尺寸（原始像素）：返回 (宽, 行高, 行列表)。"""
    from PIL import ImageDraw

    from .annotate import _tfont
    font, _stroke = _tfont(family, max(6, int(size)), bool(bold))
    d = ImageDraw.Draw(Image.new("RGB", (4, 4)))
    lines = (text or "").split("\n")
    w = max([d.textlength(s, font=font) for s in lines] or [0])
    ascent, descent = font.getmetrics()
    return w, ascent + descent, lines


def text_objects(guide, step, style=None):
    """页面上的「文字 / 文本框」→ 画布坐标下的文本对象（给 PPT/PDF/HTML 画真文本）。

    返回值每项：text, x, y, w, h（画布像素）, size（画布像素字号）, color, bold,
    align, valign, line, bg, bg_alpha, font（字体名）, pad, radius。
    坐标已经处理了「截图裁切」与「截图在画布上的缩放/偏移」。
    """
    anns = [a for a in (getattr(step, "annotations", None) or [])
            if isinstance(a, dict) and a.get("type") in ("text", "tbox")]
    if not anns:
        return []

    from .annotate import DEFAULT_TEXT_STYLE, _tbox_style
    st_all = dict(DEFAULT_TEXT_STYLE)
    if style:
        st_all.update({k: v for k, v in style.items() if v is not None})

    cw, ch, _bg, box, _clip = page_geometry(guide, step)
    iw, ih = image_size(guide, step)
    sx, sy, sw, sh = [float(v) for v in box]
    fx, fy = sw / float(iw or 1), sh / float(ih or 1)
    cr = crop_rect(step) or [0, 0, iw, ih]
    ox, oy = float(cr[0]), float(cr[1])

    out = []
    for a in anns:
        st = _tbox_style(a, st_all)
        text = str(a.get("text") or "")
        size0 = float(st.get("size") or DEFAULT_TEXT_STYLE["size"])
        color = st.get("color") or DEFAULT_TEXT_STYLE["color"]
        bold = bool(st.get("bold", True))
        fam = str(st.get("font") or DEFAULT_TEXT_STYLE["font"])
        if a.get("type") == "tbox":
            bx, by, bw, bh = [float(v) for v in (a.get("box") or [0, 0, 1, 1])]
        else:
            # 单行文字：按字体实测尺寸当框，左上角对齐
            tw, th, lines = _measure_text(text, size0, bold, fam)
            bx, by = float(a.get("x", 0)), float(a.get("y", 0))
            bw, bh = tw + 4, th * max(1, len(lines))
        if bw < 1 or bh < 1:
            continue
        out.append({
            "text": text,
            "x": sx + (bx - ox) * fx,
            "y": sy + (by - oy) * fy,
            "w": bw * fx,
            "h": bh * fy,
            "size": max(4.0, size0 * fy),
            "color": color,
            "bold": bold,
            "align": str(st.get("align") or "left"),
            "valign": str(st.get("valign") or "top"),
            "line": float(st.get("line") or 1.3),
            "bg": st.get("bg") or "",
            "bg_alpha": int(st.get("bg_alpha", 235)),
            "font": fam,
            # 单行「文字」在画布上没有内边距，导出时也不能留（否则整体偏右下 10px）
            "pad": (float(st.get("pad") or 0) * fx
                    if a.get("type") == "tbox" else 0.0),
            "radius": float(st.get("radius") or 0) * fx,
            # 单行「文字」是自动宽度，导出时不该按框宽再折行（否则会被硬切成两行）
            "wrap": a.get("type") == "tbox",
        })
    return out


def render_page_image(guide, step, skip_text=False) -> Image.Image:
    """合成整页：画布 → 截图 → 录屏 → 标注（标注已在截图里烘焙）。"""
    cw, ch, bg, sbox, cbox = page_geometry(guide, step)
    base = Image.new("RGB", (cw, ch), _hex_rgb(bg))

    # --- 截图图层 ---
    shot = render_step_image(guide, step, skip_text=skip_text)
    sw, sh = max(1, int(sbox[2])), max(1, int(sbox[3]))
    if (sw, sh) != shot.size:
        shot = resample.downsample_rgb(shot, (sw, sh))
    base.paste(shot, (int(sbox[0]), int(sbox[1])))

    # --- 录屏图层 ---
    if cbox:
        frame = clip_frame(guide, step)
        if frame is not None:
            fw, fh = max(1, int(cbox[2])), max(1, int(cbox[3]))
            if (fw, fh) != frame.size:
                frame = resample.downsample_rgb(frame, (fw, fh))
            base.paste(frame, (int(cbox[0]), int(cbox[1])))
        overlay = _play_badge_layer(base.size, cbox)
        if overlay is not None:
            base = Image.alpha_composite(
                base.convert("RGBA"), overlay).convert("RGB")
    return base


# ==================================================================
# 烘焙 / 导出辅助
# ==================================================================
def rebake_clicks(guide, step, opts=None) -> bool:
    """用原始截图 + 点击序列重新生成带标识的成品图（重排/删除步骤后更新编号）。"""
    if not guide.rebakeable(step):
        return False
    opts = opts or marker_options()
    img = Image.open(guide.raw_path(step)).convert("RGB")
    out = annotate(img, clicks=step.clicks, number=step.idx,
                   keys_text=step.keys, **opts)
    # 成品图仍存完整画面（裁切在渲染时按 step.crop 生效），
    # 这样以后调整裁切框不需要重新截屏，原始信息也不丢
    out.save(os.path.join(guide.steps_dir, step.image), "PNG", compress_level=3)
    return True


def rebake_all(guide, opts=None) -> int:
    """把所有页面重新烘焙一遍，返回成功张数。"""
    return rebake_from(guide, 0, opts)


def rebake_from(guide, start_row: int, opts=None) -> int:
    """从第 start_row 页开始往后重新烘焙（编号后移时只补受影响的部分）。"""
    opts = opts or marker_options()
    n = 0
    for s in guide.steps[max(0, int(start_row)):]:
        try:
            if rebake_clicks(guide, s, opts):
                n += 1
        except Exception:
            continue
    return n


def rebake_pending(guide, opts=None) -> int:
    """补画 mark_badge_dirty 记下的页面，然后清掉标记并保存。

    录制中插入/删除页面只改数据不重烘焙（保证抓拍线程零等待），
    重画推迟到：录制结束打开编辑器 / 导出前调用本函数。
    """
    row = getattr(guide, "badge_dirty_from", None)
    if row is None:
        return 0
    guide.badge_dirty_from = None   # 先清标记：异常时不至于无限重触发
    n = rebake_from(guide, row, opts)
    try:
        guide.save()
    except Exception:
        pass
    return n


def pil_to_qimage(img: Image.Image) -> QImage:
    rgb = img.convert("RGB")
    data = rgb.tobytes("raw", "RGB")
    return QImage(data, rgb.width, rgb.height, rgb.width * 3,
                  QImage.Format_RGB888).copy()


def render_step_qimage(guide, step) -> QImage:
    """整页（分层合成后）转成 Qt 图像。"""
    return pil_to_qimage(render_page_image(guide, step))


