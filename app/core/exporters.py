# -*- coding: utf-8 -*-
"""导出器：PPTX / PDF / HTML。

三者都按「一步一页」输出。每一页都是分层合成的结果：
画布 → 截图 → 录屏 → 标注。PPTX 与 HTML 会把录屏按它在画布上的位置
叠成真正可播放的视频；PDF 是静态格式，显示封面帧 + 播放角标。

声音：
- 录屏 MP4 在录制时已把麦克风合成进音轨，PPT / HTML 播放视频就自带讲解；
- 单页录音（voice/*.wav）在 PPT 里作为音频对象嵌入，在 HTML 里用 <audio> 播放。

HTML 两种形态：
- package（默认）：导出 zip，里面是 index.html + assets/（图片、mp4、wav），
  体积小、可整包发给别人，音频/视频走真实文件流；
- single：单个 html，所有资源 base64 内嵌，适合贴到聊天窗口或内网单页存档。
"""
import base64
import html
import mimetypes
import os
import shutil
import tempfile
import time
import zipfile

from PIL import Image

from . import media
from . import render as _render
from .annotate import wrap_text

ACCENT = (46, 174, 106)      # 品牌绿
DARK = (30, 32, 36)

_TMP = ""


def _tmpdir() -> str:
    """本次导出共用的临时目录。"""
    global _TMP
    if not _TMP or not os.path.isdir(_TMP):
        _TMP = tempfile.mkdtemp(prefix="stepguide_export_")
    return _TMP


def _jpeg_quality() -> int:
    """页面图压缩质量：0 = 只用 PNG；1~100 = 允许 JPEG（默认 90）。

    实测发现没有一种格式永远赢：纯 UI 截图（大块纯色 + 文字）PNG 往往更小，
    3D 视图 / 照片类画面 JPEG 能小到 1/5。所以每页两种都编一遍，取小的那个。
    """
    try:
        from .storage import load_config
        q = int(load_config().get("export_jpeg_quality", 90) or 0)
    except Exception:
        q = 90
    return max(0, min(100, q))


def _save_page_image(img, base_path: str, quality: int) -> str:
    """按质量设置编码页面图，自动选更小的那种格式，返回实际路径。"""
    png = base_path + ".png"
    if quality <= 0:
        img.save(png, "PNG", compress_level=6)
        return png
    jpg = base_path + ".jpg"
    try:
        # 4:4:4（subsampling=0）：彩字边缘不发虚
        img.save(jpg, "JPEG", quality=quality, optimize=True, subsampling=0)
    except Exception:
        img.save(png, "PNG", compress_level=6)
        return png
    try:
        img.save(png, "PNG", compress_level=6)
    except Exception:
        return jpg
    return jpg if os.path.getsize(jpg) <= os.path.getsize(png) else png


def _mime_of(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    return {
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".gif": "image/gif", ".webp": "image/webp",
        ".mp4": "video/mp4", ".m4a": "audio/mp4", ".mp3": "audio/mpeg",
        ".wav": "audio/wav",
    }.get(ext) or (mimetypes.guess_type(path)[0] or "application/octet-stream")


def _pages_with_paths(guide, skip_text=False):
    """返回 [(step, 整页合成图路径, (cw, ch), clip_box)]。

    skip_text=True：文字/文本框不烤进图里，由各导出器另画成真文本对象。
    """
    # 导出前把录制期间欠下的「步骤号徽标」补画完（通常为空，瞬间跳过）
    try:
        from .render import rebake_pending
        rebake_pending(guide)
    except Exception:
        pass
    from .render import page_geometry, render_page_image

    q = _jpeg_quality()
    out = []
    for s in guide.steps:
        if not os.path.isfile(guide.image_path(s)):
            continue
        cw, ch, _bg, _sbox, cbox = page_geometry(guide, s)
        base = os.path.join(_tmpdir(), "page_%03d" % (s.idx or 0))
        try:
            path = _save_page_image(render_page_image(guide, s, skip_text=skip_text),
                                    base, q)
        except Exception:
            continue
        out.append((s, path, (cw, ch), (cbox or [])))
    return out


# ==================== 文字层（导出成真文本，不是图片） ====================
def _rgb255(color, fallback=(231, 76, 60)):
    """'#rrggbb' → (r, g, b)。"""
    try:
        s = str(color or "").strip()
        if s.startswith("#") and len(s) == 7:
            return tuple(int(s[i:i + 2], 16) for i in (1, 3, 5))
        if s.startswith("#") and len(s) == 4:
            return tuple(int(c * 2, 16) for c in s[1:])
    except Exception:
        pass
    return fallback


def _text_objs(guide, step):
    """本页要导出成真文本的对象（画布坐标）；出错时退回空列表（图里已烘焙）。"""
    try:
        from . import storage
        return _render.text_objects(guide, step, storage.text_style())
    except Exception:
        return []


def _pptx_text_layer(slide, objs, left, top, cw, ch, pw, ph):
    """把文字/文本框加成 PowerPoint **原生文本框**：能选中、能改字、能改字号。"""
    if not objs:
        return 0
    from pptx.dml.color import RGBColor
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.oxml.ns import qn
    from pptx.util import Emu, Pt

    kx = pw / float(cw or 1)
    ky = ph / float(ch or 1)
    n = 0
    for o in objs:
        l = int(left + o["x"] * kx)
        t = int(top + o["y"] * ky)
        w = max(1, int(o["w"] * kx))
        h = max(1, int(o["h"] * ky))
        shp = slide.shapes.add_textbox(Emu(l), Emu(t), Emu(w), Emu(h))
        tf = shp.text_frame
        tf.word_wrap = bool(o["wrap"])
        try:
            tf.auto_size = None            # 不要自动缩小字号
        except Exception:
            pass
        pad_x = int(max(0.0, o["pad"]) * kx)
        pad_y = int(max(0.0, o["pad"]) * ky)
        tf.margin_left = Emu(pad_x)
        tf.margin_right = Emu(pad_x)
        tf.margin_top = Emu(pad_y)
        tf.margin_bottom = Emu(pad_y)
        tf.vertical_anchor = {"middle": MSO_ANCHOR.MIDDLE,
                              "bottom": MSO_ANCHOR.BOTTOM}.get(o["valign"],
                                                                MSO_ANCHOR.TOP)

        if o["bg"]:
            try:
                shp.fill.solid()
                shp.fill.fore_color.rgb = RGBColor(*_rgb255(o["bg"], (255, 255, 255)))
                a = max(0, min(255, int(o["bg_alpha"])))
                if a < 255:
                    clr = shp.fill.fore_color._xFill.find(qn("a:srgbClr"))
                    if clr is not None:
                        el = clr.makeelement(qn("a:alpha"),
                                             {"val": str(int(a * 100000 / 255))})
                        clr.append(el)
            except Exception:
                pass
        else:
            try:
                shp.fill.background()
            except Exception:
                pass
        try:
            shp.line.fill.background()
        except Exception:
            pass

        pt = max(4.0, float(o["size"]) * ky / 12700.0)      # 画布像素 → 磅
        fg = _rgb255(o["color"])
        align = {"center": PP_ALIGN.CENTER,
                 "right": PP_ALIGN.RIGHT}.get(o["align"], PP_ALIGN.LEFT)
        lines = (o["text"] or "").split("\n") or [""]
        for i, line in enumerate(lines):
            para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            para.text = line
            para.alignment = align
            try:
                para.line_spacing = max(0.8, float(o["line"]))
            except Exception:
                pass
            f = para.font
            f.name = o["font"]
            f.size = Pt(pt)
            f.bold = bool(o["bold"])
            f.color.rgb = RGBColor(*fg)
            # 中文字体要写进 a:ea，否则 PowerPoint 用默认宋体渲染
            for run in para.runs:
                try:
                    rPr = run._r.get_or_add_rPr()
                    ea = rPr.find(qn("a:ea"))
                    if ea is None:
                        ea = rPr.makeelement(qn("a:ea"), {})
                        rPr.append(ea)
                    ea.set("typeface", o["font"])
                except Exception:
                    pass
        n += 1
    return n


def _pdf_text_layer(c, objs, x0, y0, dw, dh, cw, ch, font_name):
    """PDF 里画**矢量文字**（可选中、可复制、可搜索），不是图片。"""
    if not objs:
        return 0
    from reportlab.pdfbase import pdfmetrics

    kx = dw / float(cw or 1)
    ky = dh / float(ch or 1)
    n = 0
    for o in objs:
        size = max(3.0, float(o["size"]) * ky)
        box_w = max(2.0, o["w"] * kx)
        box_h = max(2.0, o["h"] * ky)
        pad = max(0.0, o["pad"] * kx)
        inner = max(4.0, box_w - 2 * pad) if o["wrap"] else 1e9
        lines = wrap_text(o["text"], inner,
                          lambda s: pdfmetrics.stringWidth(s, font_name, size))
        lh = size * max(1.0, float(o["line"]))
        block = lh * len(lines)
        bx = x0 + o["x"] * kx
        by_top = y0 + dh - o["y"] * ky

        if o["bg"]:
            try:
                c.saveState()
                c.setFillColorRGB(*[v / 255.0 for v in _rgb255(o["bg"], (255, 255, 255))])
                c.setFillAlpha(max(0.0, min(1.0, o["bg_alpha"] / 255.0)))
                c.roundRect(bx, by_top - box_h, box_w, box_h,
                            max(0.0, o["radius"] * kx), stroke=0, fill=1)
                c.restoreState()
            except Exception:
                pass

        valign = o["valign"]
        if valign == "middle":
            block_top = by_top - (box_h - block) / 2.0
        elif valign == "bottom":
            block_top = by_top - box_h + pad
        else:
            block_top = by_top - pad

        c.setFillColorRGB(*[v / 255.0 for v in _rgb255(o["color"])])
        c.setFont(font_name, size)
        for i, line in enumerate(lines):
            if not line:
                continue
            lw = pdfmetrics.stringWidth(line, font_name, size)
            if o["align"] == "center":
                lx = bx + (box_w - lw) / 2.0
            elif o["align"] == "right":
                lx = bx + box_w - pad - lw
            else:
                lx = bx + pad
            baseline = block_top - i * lh - size * 0.82
            c.drawString(lx, baseline, line)
        n += 1
    return n


def _html_text_layer(objs, cw, ch):
    """HTML 里用绝对定位的 div 画文字：浏览器里可选中、可复制、可搜索。"""
    if not objs or not cw or not ch:
        return ""
    parts = []
    for o in objs:
        r, g, b = _rgb255(o["color"])
        style = ("left:%.3f%%;top:%.3f%%;width:%.3f%%;height:%.3f%%;"
                 "color:#%02x%02x%02x;font-family:'%s';"
                 "font-size:%.4fcqw;line-height:%.2f;font-weight:%s;"
                 "text-align:%s;padding:%.4fcqw;"
                 % (o["x"] * 100.0 / cw, o["y"] * 100.0 / ch,
                    o["w"] * 100.0 / cw, o["h"] * 100.0 / ch,
                    r, g, b, html.escape(o["font"]), o["size"] * 100.0 / cw,
                    float(o["line"]), "700" if o["bold"] else "400",
                    o["align"], max(0.0, o["pad"]) * 100.0 / cw))
        if o["bg"]:
            br, bg_, bb = _rgb255(o["bg"], (255, 255, 255))
            style += ("background:rgba(%d,%d,%d,%.3f);border-radius:%.4fcqw;"
                      % (br, bg_, bb, max(0.0, min(1.0, o["bg_alpha"] / 255.0)),
                         max(0.0, o["radius"]) * 100.0 / cw))
        just = {"middle": "center", "bottom": "flex-end"}.get(o["valign"], "flex-start")
        if not o["wrap"]:
            style += "white-space:pre;width:auto;height:auto;"
        parts.append(
            '<div class="ann-text" style="%s;justify-content:%s">%s</div>'
            % (style, just, html.escape(o["text"]).replace("\n", "<br>")))
    return "\n        ".join(parts)


def _ai_summary_html(guide) -> str:
    """AI 摘要 → 封面头部的小段（没生成过就返回空串）。"""
    s = (getattr(guide, "ai_summary", "") or "").strip()
    if not s:
        return ""
    return ('<div class="sub" style="margin-top:14px;max-width:820px;'
            'line-height:1.7">%s</div>' % html.escape(s))


def _quiz_section(guide) -> str:
    """AI 培训考题 → 网页末尾的考核区（答案默认收起）。"""
    qs = getattr(guide, "quiz", None) or []
    if not qs:
        return ""
    from .ai_docs import quiz_html
    return ('\n  <section class="quiz-wrap" id="quiz">\n'
            '    <h2>培训考核</h2>\n'
            '    <p class="quiz-note">看完教程做一遍，检查是否真的学会了。'
            '点「看答案」展开。</p>\n'
            '    %s\n  </section>' % quiz_html(qs))


def _voice_of(guide, step) -> str:
    """本页的单页录音 wav 路径（没有返回空串）。"""
    name = getattr(step, "voice", "") or ""
    if not name:
        return ""
    p = guide.voice_path(name)
    return p if os.path.isfile(p) else ""



# ============================ PPTX ============================
def export_pptx(guide, out_path: str) -> str:
    from pptx import Presentation
    from pptx.util import Emu, Inches, Pt
    from pptx.dml.color import RGBColor

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]
    W, H = prs.slide_width, prs.slide_height

    # ---- 封面 ----
    slide = prs.slides.add_slide(blank)
    from pptx.enum.shapes import MSO_SHAPE
    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, W, Inches(0.12))
    bar.fill.solid()
    bar.fill.fore_color.rgb = RGBColor(*ACCENT)
    bar.line.fill.background()

    tb = slide.shapes.add_textbox(Inches(0.9), Inches(2.3), W - Inches(1.8), Inches(1.6))
    tf = tb.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = guide.name
    p.font.size = Pt(44)
    p.font.bold = True
    p.font.color.rgb = RGBColor(0x22, 0x22, 0x22)

    tb2 = slide.shapes.add_textbox(Inches(0.95), Inches(3.9), W - Inches(1.9), Inches(1.6))
    tf2 = tb2.text_frame
    tf2.word_wrap = True
    p2 = tf2.paragraphs[0]
    p2.text = "分类：%s　|　共 %d 步　|　%s" % (
        guide.category, len(guide.steps), guide.created)
    p2.font.size = Pt(18)
    p2.font.color.rgb = RGBColor(0x66, 0x66, 0x66)
    p3 = tf2.add_paragraph()
    p3.text = "由 StepGuide 步骤宝自动生成"
    p3.font.size = Pt(14)
    p3.font.color.rgb = RGBColor(0x99, 0x99, 0x99)
    if getattr(guide, "ai_summary", ""):
        tb3 = slide.shapes.add_textbox(Inches(0.95), Inches(4.9),
                                       W - Inches(1.9), Inches(2.0))
        tf3 = tb3.text_frame
        tf3.word_wrap = True
        p4 = tf3.paragraphs[0]
        p4.text = guide.ai_summary
        p4.font.size = Pt(14)
        p4.font.color.rgb = RGBColor(0x44, 0x44, 0x44)

    # ---- 步骤页 ----
    pages = _pages_with_paths(guide, skip_text=True)
    for i, (step, img_path, (cw, ch), cbox) in enumerate(pages):
        s = prs.slides.add_slide(blank)
        audio_shape = None   # 记住音频对象，最后挪到最上层

        clip = guide.clip_path(step.video) if step.video else ""
        gif = guide.clip_path(step.gif) if step.gif else ""
        poster = guide.clip_path(step.poster) if step.poster else ""

        box_w = W - Inches(0.6)
        box_h = H - Inches(1.05)
        scale = min(box_w / cw, box_h / ch)
        pw, ph = int(cw * scale), int(ch * scale)
        left = int((W - pw) / 2)
        top = int(Inches(0.28) + (box_h - ph) / 2)

        # 整页合成图（画布 + 截图 + 标注 + 录屏封面）
        s.shapes.add_picture(img_path, Emu(left), Emu(top), Emu(pw), Emu(ph))

        # 录屏图层：按画布坐标映射到幻灯片坐标，叠在对应位置
        video_has_sound = False
        if cbox and len(cbox) == 4:
            sx = pw / float(cw or 1)
            sy = ph / float(ch or 1)
            vl = int(left + cbox[0] * sx)
            vt = int(top + cbox[1] * sy)
            vw = int(cbox[2] * sx)
            vh = int(cbox[3] * sy)
            if clip and os.path.isfile(clip):
                # PowerPoint 里直接嵌入视频，放映时可播放（有声时声音一起播）
                video_has_sound = media.has_audio_track(clip)
                s.shapes.add_movie(
                    clip, Emu(vl), Emu(vt), Emu(vw), Emu(vh),
                    poster_frame_image=poster if os.path.isfile(poster) else None,
                    mime_type="video/mp4")
            elif gif and os.path.isfile(gif):
                s.shapes.add_picture(gif, Emu(vl), Emu(vt), Emu(vw), Emu(vh))

        # 文字 / 文本框：加成 PowerPoint 原生文本框（可选中改字，不是图片）
        _pptx_text_layer(s, _text_objs(guide, step), left, top, cw, ch, pw, ph)

        # 讲解音频：视频本身带声音就不重复放；只有单页录音时才单独插一个音频对象
        voice = _voice_of(guide, step)
        had_voice = False
        if voice and not video_has_sound:
            ap, amime = voice, "audio/wav"
            try:
                m4a = os.path.join(_tmpdir(), "voice_%03d.m4a" % (step.idx or 0))
                if media.wav_to_m4a(voice, m4a):
                    ap, amime = m4a, "audio/mp4"
            except Exception:
                pass
            secs = float(getattr(step, "voice_dur", 0) or 0) or media.wav_seconds(voice)
            poster_a = media.audio_poster(
                os.path.join(_tmpdir(), "voice_%03d_poster.png" % (step.idx or 0)),
                secs, "讲解")
            aw, ah = Inches(1.95), Inches(0.6)
            al = int(W - aw - Inches(0.16))
            at = int(H - ah - Inches(0.1))
            try:
                audio_shape = s.shapes.add_movie(
                    ap, Emu(al), Emu(at), Emu(aw), Emu(ah),
                    poster_frame_image=poster_a or None, mime_type=amime)
                had_voice = True
            except Exception:
                had_voice = False

        # 底部信息条
        strip = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, H - Inches(0.62), W, Inches(0.62))
        strip.fill.solid()
        strip.fill.fore_color.rgb = RGBColor(0xF4, 0xF6, 0xF5)
        strip.line.fill.background()

        badge = s.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.28),
                                   H - Inches(0.5), Inches(0.86), Inches(0.32))
        badge.fill.solid()
        badge.fill.fore_color.rgb = RGBColor(*ACCENT)
        badge.line.fill.background()
        btf = badge.text_frame
        btf.margin_left = btf.margin_right = 0
        bp = btf.paragraphs[0]
        bp.text = "步骤 %d" % step.idx
        bp.font.size = Pt(13)
        bp.font.bold = True
        bp.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        from pptx.enum.text import PP_ALIGN
        bp.alignment = PP_ALIGN.CENTER

        reserve = int(Inches(2.15)) if had_voice else 0
        cap = s.shapes.add_textbox(Inches(1.3), H - Inches(0.56),
                                   W - Inches(1.6) - reserve, Inches(0.5))
        ctf = cap.text_frame
        ctf.word_wrap = True
        ctf.margin_top = 0
        ctf.margin_bottom = 0
        cp = ctf.paragraphs[0]
        title = step.title or ("步骤 %d" % step.idx)
        txt = title
        if step.keys:
            txt += "　[%s]" % step.keys
        if step.video:
            txt += "　▶ 录屏 %.1fs" % (step.duration or 0)
            if video_has_sound:
                txt += "（带声音）"
        if had_voice:
            txt += "　♪ 讲解"
        cp.text = txt
        cp.font.size = Pt(14)
        cp.font.bold = True
        cp.font.color.rgb = RGBColor(0x22, 0x22, 0x22)

        # 说明（讲解/备注）写进 PowerPoint 的「页面备注」：
        # 放映时不占版面，演讲者视图里可见，打印讲义也带出来
        notes = (step.caption or "").strip()
        if notes:
            try:
                s.notes_slide.notes_text_frame.text = notes
            except Exception:
                pass

        # 录音播放按钮压到所有形状之上：底部信息条/文字框后画会盖住它，
        # 把它的 XML 节点挪到形状树末尾 = z 序最顶层，保证可以点到
        if audio_shape is not None:
            try:
                spTree = s.shapes._spTree
                el = audio_shape._element
                spTree.remove(el)
                spTree.append(el)
            except Exception:
                pass

    # ---- 培训考核（AI 出的题）：一页封面 + 每题一页，答案写在备注里 ----
    quiz = getattr(guide, "quiz", None) or []
    if quiz:
        s = prs.slides.add_slide(blank)
        bar = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, W, Inches(0.12))
        bar.fill.solid()
        bar.fill.fore_color.rgb = RGBColor(*ACCENT)
        bar.line.fill.background()
        tq = s.shapes.add_textbox(Inches(0.9), Inches(2.6), W - Inches(1.8),
                                  Inches(1.2))
        tq.text_frame.word_wrap = True
        pq = tq.text_frame.paragraphs[0]
        pq.text = "培训考核"
        pq.font.size = Pt(44)
        pq.font.bold = True
        pq.font.color.rgb = RGBColor(0x22, 0x22, 0x22)
        sq = s.shapes.add_textbox(Inches(0.95), Inches(3.9), W - Inches(1.9),
                                  Inches(1.0))
        sq.text_frame.word_wrap = True
        ps = sq.text_frame.paragraphs[0]
        ps.text = "共 %d 题　·　答案在本页备注与每题备注里" % len(quiz)
        ps.font.size = Pt(18)
        ps.font.color.rgb = RGBColor(0x66, 0x66, 0x66)

        for i, q in enumerate(quiz, 1):
            s = prs.slides.add_slide(blank)
            tbq = s.shapes.add_textbox(Inches(0.7), Inches(0.6), W - Inches(1.4),
                                       Inches(1.3))
            tbq.text_frame.word_wrap = True
            pq = tbq.text_frame.paragraphs[0]
            pq.text = "%d. %s" % (i, q.get("q") or "")
            pq.font.size = Pt(26)
            pq.font.bold = True
            pq.font.color.rgb = RGBColor(0x22, 0x22, 0x22)

            tbo = s.shapes.add_textbox(Inches(0.9), Inches(2.1), W - Inches(1.8),
                                       Inches(4.2))
            tf_o = tbo.text_frame
            tf_o.word_wrap = True
            for j, o in enumerate(q.get("options") or []):
                par = tf_o.paragraphs[0] if j == 0 else tf_o.add_paragraph()
                par.text = "%s. %s" % ("ABCDEFGH"[j] if j < 8 else "?", o)
                par.font.size = Pt(20)
                par.font.color.rgb = RGBColor(0x33, 0x33, 0x33)
            ans = int(q.get("answer") or 0)
            note = "答案：%s\n%s" % (
                "ABCDEFGH"[ans] if 0 <= ans < 8 else "?",
                (q.get("explain") or "").strip())
            try:
                s.notes_slide.notes_text_frame.text = note
            except Exception:
                pass

    prs.save(out_path)
    return out_path


# ============================ PDF ============================
def export_pdf(guide, out_path: str) -> str:
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas

    font_name = "Helvetica"
    for path in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf"):
        if os.path.isfile(path):
            try:
                pdfmetrics.registerFont(TTFont("CJK", path, subfontIndex=0))
                font_name = "CJK"
                break
            except Exception:
                continue

    page_w, page_h = landscape(A4)
    c = canvas.Canvas(out_path, pagesize=(page_w, page_h))
    c.setTitle(guide.name)

    # 封面
    c.setFillColorRGB(0.18, 0.68, 0.42)
    c.rect(0, page_h - 10, page_w, 10, stroke=0, fill=1)
    c.setFillColorRGB(0.13, 0.13, 0.13)
    c.setFont(font_name, 34)
    c.drawString(56, page_h - 150, guide.name[:40])
    c.setFillColorRGB(0.4, 0.4, 0.4)
    c.setFont(font_name, 13)
    c.drawString(58, page_h - 190, "分类：%s   |   共 %d 步   |   %s" % (
        guide.category, len(guide.steps), guide.created))
    c.drawString(58, page_h - 214, "由 StepGuide 步骤宝自动生成")
    c.showPage()

    pairs = _pages_with_paths(guide, skip_text=True)
    for step, img_path, (cw, ch), _cbox in pairs:
        with Image.open(img_path) as im:
            iw, ih = im.size
        bar_h = 54
        avail_w, avail_h = page_w - 56, page_h - bar_h - 40
        scale = min(avail_w / iw, avail_h / ih)
        dw, dh = iw * scale, ih * scale
        x = (page_w - dw) / 2
        y = bar_h + 14 + (avail_h - dh) / 2
        c.drawImage(ImageReader(img_path), x, y, dw, dh, mask=None)

        # 文字 / 文本框：画成矢量文字（可选中、可复制）
        _pdf_text_layer(c, _text_objs(guide, step), x, y, dw, dh, cw, ch, font_name)

        # 底部信息条
        c.setFillColorRGB(0.96, 0.97, 0.96)
        c.rect(0, 0, page_w, bar_h, stroke=0, fill=1)
        c.setFillColorRGB(0.18, 0.68, 0.42)
        c.roundRect(24, bar_h - 34, 74, 22, 4, stroke=0, fill=1)
        c.setFillColorRGB(1, 1, 1)
        c.setFont(font_name, 10)
        c.drawCentredString(61, bar_h - 28, "步骤 %d" % step.idx)
        c.setFillColorRGB(0.13, 0.13, 0.13)
        c.setFont(font_name, 12)
        txt = step.title or ("步骤 %d" % step.idx)
        if step.keys:
            txt += "   [%s]" % step.keys
        if step.video:
            txt += "   ▶ 含 %.1fs 录屏片段（HTML / PPT 版可播放）" % (step.duration or 0)
        c.drawString(112, bar_h - 28, txt[:90])
        if step.caption:
            c.setFillColorRGB(0.42, 0.42, 0.42)
            c.setFont(font_name, 9)
            c.drawString(112, 10, step.caption[:120])
        c.showPage()

    c.save()
    return out_path


# ============================ HTML ============================
class _AssetBox:
    """把资源放进包内 assets/ 或内嵌成 data URI。"""

    def __init__(self, root: str, single: bool):
        self.single = single
        self.dir = os.path.join(root, "assets")
        if not single:
            os.makedirs(self.dir, exist_ok=True)
        self.n = 0

    def put(self, path: str) -> str:
        if not path or not os.path.isfile(path):
            return ""
        self.n += 1
        base = os.path.basename(path)
        if self.single:
            with open(path, "rb") as f:
                b = base64.b64encode(f.read()).decode("ascii")
            return "data:%s;base64,%s" % (_mime_of(path), b)
        name = "%03d_%s" % (self.n, base)
        shutil.copyfile(path, os.path.join(self.dir, name))
        return "assets/" + name


def export_html(guide, out_path: str, mode: str = "auto",
                progress=None) -> str:
    """导出网页教程。

    mode="package"：生成 zip，内含 index.html + assets/（图片 / mp4 / wav），
                    体积小、音视频走真实文件，可整包分发；
    mode="single" ：生成单个 html，全部资源 base64 内嵌（音频同样内嵌）；
    mode="auto"   ：按扩展名判断——.zip 打包，其余按单文件（兼容老调用）。
    """
    if mode == "auto":
        mode = "package" if out_path.lower().endswith(".zip") else "single"
    single = (mode == "single")
    safe = "".join(c for c in guide.name if c not in r'\/:*?"<>|').strip() or "教程"
    root = os.path.join(tempfile.mkdtemp(prefix="stepguide_html_"), safe)
    os.makedirs(root, exist_ok=True)
    box = _AssetBox(root, single)

    pairs = _pages_with_paths(guide, skip_text=True)
    cards = []
    toc = []
    n_audio = 0
    # 章节（AI 自动分章）：按起始步骤号索引，进到那一页前插一个章节标题
    chapters = [c for c in (getattr(guide, "chapters", None) or [])
                if isinstance(c, dict)]
    chap_at = {}
    for n, c in enumerate(chapters, 1):
        try:
            chap_at[int(c.get("from"))] = (n, c)
        except Exception:
            continue
    for i, (step, img_path, (cw, ch), cbox) in enumerate(pairs):
        if progress:
            try:
                progress(i, len(pairs), step.idx)
            except Exception:
                pass
        img_src = box.put(img_path)
        title = html.escape(step.title or ("步骤 %d" % step.idx))
        caption = html.escape(step.caption or "")
        keybadge = ('<span class="kbd">%s</span>' % html.escape(step.keys)) if step.keys else ""
        anchor = "s%d" % step.idx

        # 录屏图层：按画布上的位置叠在页面里
        clip_html = ""
        video_sound = False
        if cbox and len(cbox) == 4 and cw and ch:
            pos = ("left:%.3f%%;top:%.3f%%;width:%.3f%%;height:%.3f%%"
                   % (cbox[0] * 100.0 / cw, cbox[1] * 100.0 / ch,
                      cbox[2] * 100.0 / cw, cbox[3] * 100.0 / ch))
            vp = guide.clip_path(step.video) if step.video else ""
            gp = guide.clip_path(step.gif) if step.gif else ""
            if vp and os.path.isfile(vp):
                video_sound = media.has_audio_track(vp)
                vsrc = box.put(vp)
                poster_attr = ""
                pp = guide.clip_path(step.poster) if step.poster else ""
                if pp and os.path.isfile(pp):
                    poster_attr = ' poster="%s"' % box.put(pp)
                clip_html = ('<video class="clip-layer" style="%s" controls playsinline '
                             'preload="metadata"%s>'
                             '<source src="%s" type="video/mp4">'
                             '你的浏览器不支持视频播放。</video>'
                             % (pos, poster_attr, vsrc))
            elif gp and os.path.isfile(gp):
                clip_html = ('<img class="clip-layer" style="%s" src="%s" alt="录屏动画">'
                             % (pos, box.put(gp)))

        # 讲解音频：视频自带声音就不重复放
        voice_html = ""
        voice = _voice_of(guide, step)
        if voice and not video_sound:
            secs = float(getattr(step, "voice_dur", 0) or 0) or media.wav_seconds(voice)
            n_audio += 1
            voice_html = (
                '<div class="voice"><span class="vk">♪ 讲解</span>'
                '<audio controls preload="metadata" src="%s"></audio>'
                '<span class="vs">%.1f 秒</span></div>'
                % (box.put(voice), secs))
        elif video_sound:
            n_audio += 1

        # 注意：这里千万别再用 ch 这个变量名——它上面是画布高度，
        # v2.3 加章节时一度写成 ch = chap_at.get(...)，把高度覆盖成 None，
        # 结果 HTML 导出的文字层整块消失、aspect-ratio 也失效。
        chap = chap_at.get(step.idx)
        if chap:
            n_ch, c = chap
            ch_title = html.escape(str(c.get("title") or "第 %d 章" % n_ch))
            ch_sum = html.escape(str(c.get("summary") or ""))
            toc.append('<li class="toc-chap"><a href="#chap%d"><i>第 %d 章</i>%s</a></li>'
                       % (n_ch, n_ch, ch_title))
            cards.append(f"""
    <section class="chap-head" id="chap{n_ch}">
      <span class="chap-no">第 {n_ch} 章　第 {c.get('from')}–{c.get('to')} 步</span>
      <h2>{ch_title}</h2>
      {f'<p class="chap-sum">{ch_sum}</p>' if ch_sum else ''}
    </section>""")

        toc.append('<li><a href="#%s"><b>%02d</b>%s</a></li>' % (anchor, step.idx, title))
        text_html = _html_text_layer(_text_objs(guide, step), cw, ch)
        cards.append(f"""
    <section class="step" id="{anchor}">
      <div class="step-head">
        <span class="num">{step.idx:02d}</span>
        <h2>{title}</h2>
        {keybadge}
      </div>
      <div class="shot" style="aspect-ratio:{cw}/{ch}">
        <img class="page-img" loading="lazy" src="{img_src}" alt="{title}">
        {clip_html}
        {text_html}
      </div>
      {f'<p class="cap">{caption}</p>' if caption else ''}
      {voice_html}
      <div class="meta">来源窗口：{html.escape(step.window or '—')}</div>
    </section>""")


    if getattr(guide, "quiz", None):
        toc.append('<li><a href="#quiz"><b>★</b>培训考核</a></li>')

    doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(guide.name)} — 操作教程</title>
<style>
  :root {{
    --accent:#2eae6a; --ink:#20242a; --muted:#6b7280;
    --bg:#f6f8f7; --card:#ffffff; --line:#e4e9e6;
  }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--ink);
         font-family:"PingFang SC","Microsoft YaHei","Segoe UI",system-ui,sans-serif;
         line-height:1.65; }}
  header.cover {{ padding:56px 48px 40px; background:linear-gradient(135deg,#2eae6a,#1d8a52); color:#fff; }}
  header.cover .tag {{ display:inline-block; font-size:12px; letter-spacing:.12em;
         text-transform:uppercase; opacity:.85; border:1px solid rgba(255,255,255,.5);
         padding:4px 10px; border-radius:99px; }}
  header.cover h1 {{ margin:18px 0 10px; font-size:38px; line-height:1.25; }}
  header.cover .sub {{ opacity:.92; font-size:14px; }}
  .layout {{ display:grid; grid-template-columns:260px 1fr; gap:32px;
             max-width:1240px; margin:0 auto; padding:32px 24px 80px; }}
  nav.toc {{ position:sticky; top:24px; align-self:start; background:var(--card);
             border:1px solid var(--line); border-radius:14px; padding:16px; }}
  nav.toc h3 {{ margin:0 0 10px; font-size:13px; color:var(--muted);
                letter-spacing:.08em; text-transform:uppercase; }}
  nav.toc ol {{ list-style:none; margin:0; padding:0; max-height:70vh; overflow:auto; }}
  nav.toc a {{ display:flex; gap:8px; padding:7px 8px; border-radius:8px;
               color:var(--ink); text-decoration:none; font-size:13.5px; }}
  nav.toc a:hover {{ background:#f0f5f2; }}
  nav.toc a b {{ color:var(--accent); font-variant-numeric:tabular-nums; min-width:20px; }}
  nav.toc .toc-chap a {{ margin-top:8px; font-weight:700; font-size:12.5px;
                        color:#1d8a52; background:#eef7f2; }}
  nav.toc .toc-chap a i {{ font-style:normal; opacity:.7; margin-right:6px; }}
  .chap-head {{ margin:8px 0 22px; padding:20px 24px; border-radius:16px;
                background:linear-gradient(135deg,#eaf6ef,#f7fbf9);
                border:1px solid #d5ebdf; }}
  .chap-head .chap-no {{ font-size:12px; letter-spacing:.08em; color:#1d8a52; }}
  .chap-head h2 {{ margin:6px 0 0; font-size:24px; }}
  .chap-head .chap-sum {{ margin:8px 0 0; color:var(--muted); font-size:14px; }}
  .quiz-wrap {{ background:var(--card); border:1px solid var(--line);
                border-radius:16px; padding:24px; margin-top:8px; }}
  .quiz-wrap h2 {{ margin:0 0 6px; font-size:22px; }}
  .quiz-note {{ color:var(--muted); font-size:13px; margin:0 0 14px; }}
  .quiz-q {{ border-top:1px solid var(--line); padding:14px 0 4px; }}
  .quiz-q:first-child {{ border-top:none; }}
  .quiz-title {{ font-weight:700; margin-bottom:6px; }}
  .quiz-step {{ font-weight:400; color:var(--muted); font-size:12px; }}
  .quiz-opts {{ margin:6px 0 8px 22px; padding:0; }}
  .quiz-opts li {{ margin:3px 0; }}
  .quiz-opts li.ok {{ color:#1d8a52; font-weight:700; }}
  .quiz-ans {{ margin-top:6px; background:#f2f8f5; border:1px solid #d9ebe1;
               border-radius:8px; padding:8px 10px; font-size:13.5px; }}
  details summary {{ cursor:pointer; color:#1d8a52; font-size:13px; }}
  main {{ min-width:0; }}
  .step {{ background:var(--card); border:1px solid var(--line); border-radius:16px;
           padding:22px; margin-bottom:26px; box-shadow:0 1px 2px rgba(16,24,20,.04); }}
  .step-head {{ display:flex; align-items:center; gap:12px; margin-bottom:14px; }}
  .step-head .num {{ background:var(--accent); color:#fff; font-weight:700; font-size:14px;
                     border-radius:10px; padding:6px 11px; font-variant-numeric:tabular-nums; }}
  .step-head h2 {{ font-size:18px; margin:0; flex:1; }}
  .kbd {{ font-family:ui-monospace,Consolas,monospace; font-size:12px; background:#20242a;
          color:#fff; padding:5px 10px; border-radius:7px; white-space:nowrap; }}
  .shot {{ position:relative; border:1px solid var(--line); border-radius:12px;
           overflow:hidden; background:#fafbfa; line-height:0;
           container-type:size; }}
  .shot .page-img {{ display:block; width:100%; height:auto; }}
  .ann-text {{ position:absolute; box-sizing:border-box; display:flex;
               white-space:pre-wrap; line-height:1.3; overflow:visible; }}
  .clip-layer {{ position:absolute; border-radius:8px; background:#0f1411;
                 box-shadow:0 6px 18px rgba(12,18,15,.28); }}
  video.clip-layer {{ object-fit:cover; }}
  .cap {{ margin:14px 2px 0; font-size:14.5px; }}
  .voice {{ display:flex; align-items:center; gap:10px; margin-top:12px;
            background:#f2f8f5; border:1px solid #d9ebe1; border-radius:10px;
            padding:8px 12px; }}
  .voice .vk {{ font-size:13px; font-weight:700; color:#1d8a52; white-space:nowrap; }}
  .voice audio {{ flex:1; height:34px; min-width:180px; }}
  .voice .vs {{ font-size:12px; color:var(--muted); white-space:nowrap; }}
  .meta {{ margin-top:8px; font-size:12px; color:var(--muted); }}
  footer {{ text-align:center; color:var(--muted); font-size:12px; padding:24px 0 48px; }}
  @media (max-width:900px) {{ .layout {{ grid-template-columns:1fr; }} nav.toc {{ display:none; }} }}
  @media print {{
    body {{ background:#fff; }}
    nav.toc {{ display:none; }}
    .layout {{ display:block; padding:0; }}
    .step {{ break-inside:avoid; page-break-inside:avoid; box-shadow:none; border:none;
             padding:0 0 18px; margin:0 0 18px; }}
    header.cover {{ background:#1d8a52 !important; -webkit-print-color-adjust:exact;
                    print-color-adjust:exact; }}
  }}
</style>
</head>
<body>
<header class="cover">
  <span class="tag">操作教程</span>
  <h1>{html.escape(guide.name)}</h1>
  <div class="sub">分类：{html.escape(guide.category)}　·　共 {len(guide.steps)} 步　·　创建于 {html.escape(guide.created)}{'　·　%d 段讲解音频' % n_audio if n_audio else ''}</div>
  {_ai_summary_html(guide)}
</header>
<div class="layout">
  <nav class="toc">
    <h3>步骤目录</h3>
    <ol>{''.join(toc)}</ol>
  </nav>
  <main>
  {''.join(cards)}
  {_quiz_section(guide)}
  </main>
</div>
<footer>由 StepGuide 步骤宝生成 · {time.strftime('%Y-%m-%d %H:%M')}{' · 含 %d 段讲解音频' % n_audio if n_audio else ''}</footer>
</body>
</html>"""

    index = os.path.join(root, "index.html")
    with open(index, "w", encoding="utf-8") as f:
        f.write(doc)

    if single:
        # 单文件：直接把 index.html 落到用户选的位置
        if os.path.abspath(out_path) != os.path.abspath(index):
            shutil.copyfile(index, out_path)
        shutil.rmtree(os.path.dirname(root), ignore_errors=True)
        return out_path

    # 打包：zip 里保留一个同名文件夹，解压即得「文件夹 + index.html + assets/」
    if not out_path.lower().endswith(".zip"):
        out_path = os.path.splitext(out_path)[0] + ".zip"
    base_dir = os.path.dirname(os.path.abspath(out_path))
    if base_dir and not os.path.isdir(base_dir):
        os.makedirs(base_dir, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for cur, _dirs, files in os.walk(root):
            for fn in files:
                p = os.path.join(cur, fn)
                arc = os.path.join(safe, os.path.relpath(p, root))
                try:
                    z.write(p, arc)
                except Exception:
                    continue
    shutil.rmtree(os.path.dirname(root), ignore_errors=True)
    return out_path
