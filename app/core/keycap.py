# -*- coding: utf-8 -*-
"""录屏时把「刚按下的快捷键」画进画面（键帽样式，会自动淡出）。

为什么需要：录屏讲"按 Ctrl+Shift+S 另存为"时，光看鼠标不知道你按了什么；
把按键实时贴到画面角落，看视频的人一眼就跟上了（和光标、点击高亮同一思路）。

实现要点：
- 键帽是 4 倍超采样画完再按面积平均（BOX）缩小的，边缘和文字都干净，
  透明区也不会留下 LANCZOS 的彩色振铃毛边；
- 每个组合显示成 `Ctrl` `+` `Shift` `+` `S` 一串键帽，不是一行小字；
- 只保留最近 3 条、2.4 秒后开始淡出——不会糊住画面；
- 尺寸随帧缩放比缩放（录屏压过分辨率，键帽也跟着缩，比例才对）。
"""
import os
import time

from PIL import Image, ImageDraw, ImageFont

from . import resample

HOLD = 2.4          # 一条按键提示显示多久（秒）
FADE = 0.7          # 最后多少秒用来淡出
MAX_ROWS = 3        # 同时最多显示几条
MAX_CACHE = 64

_CACHE = {}


# ==================================================================
# 按键名（与 capture.py 共用同一套说法）
# ==================================================================
def _maps():
    """延迟构造 pynput 的映射表（没装 pynput 也要能用纯文本兜底）。

    pynput 各版本的名字不完全一样（有的没有 prt_sc / scroll_lock），
    所以一律用 getattr 兜着取，取不到就跳过。
    """
    mod, names = {}, {}
    try:
        from pynput import keyboard
    except Exception:
        return mod, names
    K = keyboard.Key

    def put(table, spec):
        for attr, label in spec:
            k = getattr(K, attr, None)
            if k is not None:
                table[k] = label

    put(mod, (("ctrl", "Ctrl"), ("ctrl_l", "Ctrl"), ("ctrl_r", "Ctrl"),
              ("alt", "Alt"), ("alt_l", "Alt"), ("alt_r", "Alt"),
              ("alt_gr", "Alt"),
              ("shift", "Shift"), ("shift_l", "Shift"), ("shift_r", "Shift"),
              ("cmd", "Win"), ("cmd_l", "Win"), ("cmd_r", "Win")))
    put(names, (("enter", "Enter"), ("esc", "Esc"), ("space", "Space"),
                ("tab", "Tab"), ("backspace", "Backspace"),
                ("delete", "Delete"), ("caps_lock", "CapsLock"),
                ("page_up", "PageUp"), ("page_down", "PageDown"),
                ("home", "Home"), ("end", "End"), ("insert", "Insert"),
                ("up", "↑"), ("down", "↓"), ("left", "←"), ("right", "→"),
                ("prt_sc", "PrtSc"), ("print_screen", "PrtSc"),
                ("pause", "Pause"), ("num_lock", "NumLock"),
                ("scroll_lock", "ScrLock")))
    for i in range(1, 13):
        k = getattr(K, "f%d" % i, None)
        if k is not None:
            names[k] = "F%d" % i
    return mod, names


_MOD_MAP, _KEY_NAMES = _maps()
MOD_ORDER = ("Ctrl", "Alt", "Shift", "Win")
MOUSE_LABELS = {"left": "左键", "right": "右键", "middle": "中键"}


def label(key) -> str:
    """单个按键 → 显示文本：修饰键给 Ctrl/Alt/Shift/Win，其余给名字。"""
    try:
        if key in _MOD_MAP:
            return _MOD_MAP[key]
        if key in _KEY_NAMES:
            return _KEY_NAMES[key]
    except TypeError:
        pass
    name = getattr(key, "name", None)
    if name:
        if len(name) > 1 and name[0] == "f" and name[1:].isdigit():
            return name.upper()
        return name.capitalize()
    ch = getattr(key, "char", None)
    if ch:
        return ch.upper() if ch.isalpha() else ch
    vk = getattr(key, "vk", None)
    return ("Key%d" % vk) if vk is not None else "?"


def is_modifier(name: str) -> bool:
    return name in MOD_ORDER


def solo_names() -> frozenset:
    """单按（不带 Ctrl/Alt/Win）也值得记一步的功能键标签集合。

    只含 Enter/Esc/方向键/F1~F12 这类**功能键**；字母、数字、符号单按
    通常是在打字，绝不能每敲一个键就生成一步（教程会被打字刷爆）。
    Space 故意不在此列：它是打字里最高频的键，宁可少记也不刷屏
    （Ctrl + Space 之类的组合仍照常记录）。
    """
    return frozenset(_KEY_NAMES.values()) - {"Space"}


def is_typing(name: str) -> bool:
    """单字符可打印键（字母/数字/标点/空格）——打字，不是快捷键。"""
    s = str(name or "")
    if len(s) != 1:
        return False
    return s.isalnum() or s in " .,;:/\\'\"[]{}()-+_=!@#$%^&*<>?|`~"


def is_shortcut(text: str) -> bool:
    """一条按键文字是否值得展示/记录（组合键、功能键、F 键）。"""
    t = str(text or "").strip()
    if not t:
        return False
    if " + " in t:              # Ctrl + Shift + S 这类组合键
        parts = [p.strip() for p in t.split(" + ")]
        # Shift + A 只是打了个大写字母，不是快捷键；Ctrl/Alt/Win 组合才算
        if len(parts) >= 2 and is_typing(parts[-1]) \
                and all(m == "Shift" for m in parts[:-1]):
            return False
        return True
    if t in solo_names():
        return True
    return len(t) > 1 and t[0] == "F" and t[1:].isdigit()


def mouse_combo(keys_text: str, btn: str = "left") -> str:
    """把键盘按键和鼠标键拼成一条键帽串（「键盘 + 鼠标」组合操作）。

    · 纯左键点击、没有按键 → ""（画面保持干净，点击编号已经够了）
    · 按着 Ctrl 点击 → "Ctrl + 左键"；Ctrl+C 后紧跟点击 → "Ctrl + C + 左键"
    · 纯点击（没有按键）→ ""：彩色点击点/键名签已经说明是哪个鼠标键
    · 已经带过鼠标键的串不重复追加
    """
    t = str(keys_text or "").strip()
    name = MOUSE_LABELS.get(str(btn or "left"), "左键")
    if t.endswith(name):
        return t
    if not t:
        return ""
    return t + " + " + name


def recent_shortcuts(marks, now=None, window: float = 2.0, limit: int = 3):
    """从 [(ts, text), ...] 里挑出最近的「真快捷键」：去重、忽略打字、最新优先。"""
    now = time.time() if now is None else now
    out, seen = [], set()
    for ts, txt in reversed(list(marks or [])[-40:]):
        try:
            if now - float(ts) > window:
                continue
        except Exception:
            continue
        t = str(txt or "").strip()
        if not t or t in seen or not is_shortcut(t):
            continue
        seen.add(t)
        out.append((float(ts), t))
        if len(out) >= limit:
            break
    return out


def combo(mods, key_name: str) -> str:
    """把「按住的修饰键 + 主键」拼成 Ctrl + Shift + S（顺序固定，避免抖）。"""
    parts = [m for m in MOD_ORDER if m in (mods or ())]
    if key_name and not is_modifier(key_name):
        parts.append(key_name)
    return " + ".join(parts)


# ==================================================================
# 键帽渲染
# ==================================================================
def _font(px: int):
    for p in ("C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/msyh.ttc",
              "C:/Windows/Fonts/simhei.ttf"):
        if os.path.isfile(p):
            try:
                return ImageFont.truetype(p, px, index=0)
            except Exception:
                continue
    return ImageFont.load_default()


def _hex(color: str, alpha: int = 255):
    c = (color or "#20242a").lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    try:
        r, g, b = (int(c[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        r, g, b = 32, 36, 42
    return (r, g, b, max(0, min(255, int(alpha))))


def _chip(text: str, px: int, ink: str = "#ffffff"):
    """一个键帽（4× 超采样，带描边与投影）。返回 RGBA 图。

    做成**深色**键帽：教程画面多半是浅色软件界面，白键帽贴上去几乎看不见；
    深灰键帽 + 白字在浅底、深底上都清楚，也更像"按键提示"而不是页面内容。
    """
    key = ("chip", text, px, ink)
    if key in _CACHE:
        return _CACHE[key]
    k = resample.SSAA_TEXT
    fs = max(11, int(round(px))) * k
    f = _font(fs)
    try:
        tw = float(f.getlength(text))
    except Exception:
        tw = float(fs) * 0.6 * len(text)
    pad_x = int(fs * 0.40)
    pad_y = int(fs * 0.26)
    w = max(fs, int(round(tw)) + pad_x * 2)
    h = fs + pad_y * 2
    sh = max(2, int(fs * 0.10))            # 底部厚度（键帽立体感）

    im = Image.new("RGBA", (w + 2 * k, h + sh + 2 * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    radius = int(fs * 0.26)
    # 投影
    d.rounded_rectangle([k, k + sh, w + k, h + k + sh], radius=radius,
                        fill=(0, 0, 0, 110))
    # 键帽底面（更深的厚度）
    d.rounded_rectangle([k, k + sh, w + k, h + k], radius=radius,
                        fill=(26, 31, 36, 252))
    # 键帽正面
    d.rounded_rectangle([k, k, w + k, h + k - 1], radius=radius,
                        fill=(44, 51, 58, 246),
                        outline=(126, 137, 146, 255), width=max(1, k))
    d.text((k + pad_x, k + h / 2.0), text, font=f, fill=_hex(ink, 255),
           anchor="lm")
    out = resample.downsample_rgba(
        im, (max(1, (w + 2 * k) // k), max(1, (h + sh + 2 * k) // k)))
    if len(_CACHE) > MAX_CACHE:
        _CACHE.clear()
    _CACHE[key] = out
    return out


def _row(text: str, px: int, ink: str = "#ffffff"):
    """一行组合键 → 拼接好的 RGBA 图（键帽之间画一个 +）。"""
    key = ("row", text, px, ink)
    if key in _CACHE:
        return _CACHE[key]
    tokens = [s.strip() for s in (text or "").split(" + ") if s.strip()]
    if not tokens:
        tokens = ["?"]
    chips = [_chip(t, px, ink) for t in tokens]
    gap = max(3, int(px * 0.22))
    plus_w = int(px * 0.45)
    width = sum(c.width for c in chips) + plus_w * (len(chips) - 1) + gap * 2 * (len(chips) - 1)
    height = max(c.height for c in chips)
    im = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    x = 0
    f = _font(max(11, int(px * 0.72)) * 3)
    d = None
    for i, c in enumerate(chips):
        if i:
            if d is None:
                d = ImageDraw.Draw(im)
            # 中灰的 +：浅底深底都看得见（纯白在浅色界面上会"消失"）
            d.text((x + gap + plus_w / 2.0, height / 2.0), "+", font=f,
                   fill=(140, 150, 158, 240), anchor="mm")
            x += gap + plus_w + gap
        im.alpha_composite(c, (x, height - c.height))
        x += c.width
    if len(_CACHE) > MAX_CACHE:
        _CACHE.clear()
    _CACHE[key] = im
    return im


def rows_of(marks, now=None, size: int = 26, scale: float = 1.0):
    """把按键记录整理成「要画的行」：[(图, 透明度), ...]，最新的在前。"""
    now = time.time() if now is None else now
    px = max(11, int(round(size * max(0.6, scale))))
    out, seen = [], set()
    for ts, text in reversed(list(marks or [])[-12:]):
        age = now - float(ts)
        if age < 0 or age > HOLD:
            continue
        if text in seen:            # 同一条已经在更近的位置显示过了
            continue
        seen.add(text)
        alpha = 1.0
        if age > HOLD - FADE:
            alpha = max(0.0, (HOLD - age) / FADE)
        out.append((_row(text, px), alpha))
        if len(out) >= MAX_ROWS:
            break
    return out


def compose(img, marks, now=None, size: int = 26, scale: float = 1.0,
            corner: str = "bl", ink: str = "#ffffff"):
    """把按键提示贴到帧上（返回新图）。corner: bl/br/tl/tr。"""
    rows = rows_of(marks, now=now, size=size, scale=scale)
    if not rows:
        return img
    frame = img.convert("RGBA")
    fw, fh = frame.size
    margin = max(10, int(round(size * max(0.6, scale) * 0.85)))
    gap = max(4, int(round(size * max(0.6, scale) * 0.22)))
    total_h = sum(r.height for r, _a in rows) + gap * (len(rows) - 1)
    bottom = corner in ("bl", "br")
    y = (fh - margin - total_h) if bottom else margin
    for r, alpha in rows:
        if alpha <= 0.02:
            continue
        if alpha < 0.995:
            r = r.copy()
            r.putalpha(r.getchannel("A").point(lambda v, _a=alpha: int(v * _a)))
        x = margin if corner in ("bl", "tl") else (fw - margin - r.width)
        if -r.width < x < fw and -r.height < y < fh:
            frame.alpha_composite(r, (max(0, x), max(0, y)))
        y += r.height + gap
    return frame.convert("RGB")
