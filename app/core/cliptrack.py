# -*- coding: utf-8 -*-
"""录制事件轨迹的侧车文件（`clip_xxx_events.json`）。

为什么需要它
------------
自动剪辑（`autocut.py`）要知道"第几秒点了哪里、点了什么键、什么时候换了
窗口"，否则只能从像素里反推 —— 那是 OpenScreen 的做法（它靠指针遥测），
我们明明在录制时就有精确事件，不该丢掉。

录制线程里这些数据只在内存（`Recorder._marks`），窗口一关就没了。所以在
收尾时落一份 JSON 到视频旁边，文件名跟视频一一对应。

格式（保持扁平、人能读、坏了大不了重录）：

    {
      "ver": 1,
      "duration": 42.3,                 # 视频真实时长（秒）
      "clicks": [[1.234, 800, 450, "left"], ...],   # 相对视频开头的秒
      "keys":   [["Ctrl + C", 5.6], ...],           # 键帽串 + 时刻
      "pages":  [[2.1, "另存为"], ...]              # 换页时刻 + 窗口标题
    }

读回来时 `to_events()` 直接喂给 `autocut.analyze(events=...)`。
"""
import json
import os

VER = 1


def sidecar_path(video_path: str) -> str:
    """视频 → 侧车 JSON 路径（同目录、同基名）。"""
    if not video_path:
        return ""
    base = os.path.splitext(video_path)[0]
    return base + "_events.json"


def save(video_path, clicks=None, keys=None, pages=None, duration=0.0):
    """写侧车。失败返回 ""（录制收尾绝不能因为写日志挂掉）。"""
    p = sidecar_path(video_path)
    if not p:
        return ""
    data = {"ver": VER, "duration": round(float(duration or 0.0), 3),
            "clicks": [list(c) for c in (clicks or [])],
            "keys": [list(k) for k in (keys or [])],
            "pages": [list(g) for g in (pages or [])]}
    try:
        with open(p, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        return p
    except Exception:
        return ""


def load(video_path):
    """读侧车；没有/坏了都返回 None（调用方据此降级成"只能按静音剪"）。"""
    p = sidecar_path(video_path)
    if not p or not os.path.isfile(p):
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return None
    if not isinstance(d, dict) or d.get("ver") != VER:
        return None
    return d


def to_events(track, base_t=0.0, window_of=None):
    """侧车 → `autocut` 要的事件列表（dict 形式）。

    `base_t`：只取这一刻之后的事件（分段录制的第 2 段要从自己的起点算）。
    `window_of(t)`：可选，按时刻查当时的窗口标题（换页表推出来）。
    """
    out = []
    if not track:
        return out
    for row in track.get("clicks") or []:
        try:
            t, x, y = float(row[0]), int(row[1]), int(row[2])
            btn = row[3] if len(row) > 3 else "left"
        except Exception:
            continue
        if t < base_t:
            continue
        tt = round(t - base_t, 3)
        out.append({"t": tt, "x": x, "y": y, "btn": btn,
                    "kind": "click",
                    "window": (window_of(tt) if window_of else "")})
    for row in track.get("pages") or []:
        try:
            t, title = float(row[0]), str(row[1] or "")
        except Exception:
            continue
        if t < base_t:
            continue
        out.append({"t": round(t - base_t, 3), "kind": "page", "window": title,
                    "x": 0, "y": 0})
    out.sort(key=lambda e: e["t"])
    return out


def window_lookup(track):
    """由换页表造一个 `t -> 窗口标题` 的查表函数（点事件补窗口用）。"""
    pages = []
    for row in (track or {}).get("pages") or []:
        try:
            pages.append((float(row[0]), str(row[1] or "")))
        except Exception:
            continue
    pages.sort()

    def lookup(t):
        cur = ""
        for pt, title in pages:
            if pt <= t:
                cur = title
            else:
                break
        return cur

    return lookup
