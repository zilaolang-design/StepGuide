# -*- coding: utf-8 -*-
"""自动剪辑：从录屏的**事件流**里找出"该剪掉的地方"，给出可审阅的提案。

和 OpenScreen 的关系
--------------------
OpenScreen 的 `addAutoZooms` 靠从录像里反推的指针遥测来规划镜头；它的
"剪静音/剪口头禅"靠本地 Whisper 转写 + AI 判断。我们两边都更省事：
StepGuide 录制时**本来就有结构化事件**（每次点击的时间/坐标/键位、换页标记、
同步的讲解录音），不需要从像素里猜。

所以这里做四件事，全部基于事实而不是猜测：

============  ==========================================================
检测器         判据
============  ==========================================================
静音           讲解录音的能量低于门限且持续够久（能量 VAD）
无用连点        同一位置（±半径）在 0.9 秒内连点 3 次以上 —— 双击/三击是
               有效操作，不算
无变化点击      点击前后的画面指纹相同（`diffimg.same_page`）——点了没反应
重复过程        同样的「窗口 + 点击位置」序列又出现了一遍（反复滚动/反复
               点同一个菜单）
长停顿         两次操作之间空转太久
============  ==========================================================

**只提案，不自动应用**：误剪一段的返工成本远高于点一下"应用"。
每条提案都带中文理由，UI 上直接显示给用户看（"这里为什么建议剪"）。
"""
import os

from . import diffimg

# ---- 默认参数（都可被调用方覆盖；改之前先想清楚会不会误剪）----
SILENCE_DB = -38.0        # 门限：低于它算静音（dBFS）
SILENCE_MIN = 0.65        # 静音至少这么长才值得剪
SILENCE_PAD = 0.12        # 静音两端各留一点，避免切掉字头字尾的气口
FRAME_MS = 20             # 能量分析帧长

CLICK_GAP = 0.90          # 连点判定窗口
CLICK_RADIUS = 10         # "同一位置"的像素半径
CLICK_MIN_COUNT = 3       # 连点几次才算"重复点击"（2 次可能是双击）

NOOP_BEFORE = 0.15        # 取点击前多久的画面当"点击前"
NOOP_AFTER = 0.70         # 取点击后多久的画面当"点击后"
NOOP_HOLD = 0.35          # 无变化点击之后再多剪一点，把等待也带走

IDLE_MIN = 2.50           # 空转超过这么久算"长停顿"
IDLE_KEEP_HEAD = 0.60     # 停顿前保留
IDLE_KEEP_TAIL = 0.25     # 停顿后保留（下一个操作之前的铺垫）

REPEAT_LEN = 3            # 重复过程的序列长度（3 个点击）
REPEAT_RADIUS = 12
REPEAT_MAX = 3            # 同样一段最多剪几次，避免把正常循环操作全剪了

MAX_CUT_RATIO = 0.70      # 安全线：最多剪掉全片的 70%
MIN_RESULT = 1.00         # 剪完至少留 1 秒


class Proposal:
    """一条剪辑建议。UI 里一行一条，用户勾选后才生效。"""

    __slots__ = ("start", "end", "kind", "reason", "confidence")

    def __init__(self, start, end, kind, reason, confidence=0.8):
        self.start = float(start)
        self.end = float(end)
        self.kind = kind            # silence / rapid / noop / repeat / idle
        self.reason = reason
        self.confidence = float(confidence)

    @property
    def length(self):
        return max(0.0, self.end - self.start)

    def to_dict(self):
        return {"start": round(self.start, 3), "end": round(self.end, 3),
                "kind": self.kind, "reason": self.reason,
                "confidence": round(self.confidence, 2),
                "length": round(self.length, 2)}

    def __repr__(self):
        return "Proposal(%s %.2f-%.2f %.0f%%)" % (
            self.kind, self.start, self.end, self.confidence * 100)


# ---------------------------------------------------------------- 静音
def detect_silence(wav_path, duration=None, thresh_db=SILENCE_DB,
                   min_len=SILENCE_MIN, pad=SILENCE_PAD, frame_ms=FRAME_MS):
    """能量 VAD：把讲解录音里"没人说话"的段落找出来。

    只剪**中间**的静音；开头留 0.3 秒起手，结尾留 0.4 秒收尾（全剪掉会显得
    视频一上来就掐断，观众会以为播放器卡了）。
    """
    from .clicksfx import read_wav
    import numpy as np

    a = read_wav(wav_path)
    if a is None or len(a) == 0:
        return []
    rate = 16000                                  # read_wav 已统一到 16k
    n = max(1, int(rate * frame_ms / 1000.0))
    frames = len(a) // n
    if frames <= 0:
        return []
    pcm = a[:frames * n].astype(np.float32).reshape(frames, n)
    rms = np.sqrt((pcm ** 2).mean(axis=1)) + 1e-9
    db = 20.0 * np.log10(rms / 32768.0)
    loud = db > thresh_db

    out = []
    i = 0
    while i < frames:
        if loud[i]:
            i += 1
            continue
        j = i
        while j < frames and not loud[j]:
            j += 1
        t0, t1 = i * frame_ms / 1000.0, j * frame_ms / 1000.0
        i = j
        # 两端各留 pad，太短的不值得剪
        a0, a1 = t0 + pad, t1 - pad
        if a1 - a0 < min_len:
            continue
        out.append(Proposal(a0, a1, "silence",
                            "这段没人说话（静音 %.1f 秒）" % (a1 - a0), 0.85))
    # 首尾不剪：开头的空白和结尾的收尾都留着，观感更自然
    if duration:
        out = [p for p in out if p.start > 0.35 and p.end < duration - 0.4]
    return out


# ---------------------------------------------------------------- 连点
def detect_rapid(events, gap=CLICK_GAP, radius=CLICK_RADIUS,
                 min_count=CLICK_MIN_COUNT):
    """同一位置短时间连点：第 2 次之后都是白点（画面早就不动了）。"""
    out = []
    clicks = [e for e in events if e.get("kind", "click") == "click"]
    i = 0
    while i < len(clicks):
        base = clicks[i]
        j = i + 1
        while j < len(clicks):
            c = clicks[j]
            if c["t"] - clicks[j - 1]["t"] > gap:
                break
            if abs(c.get("x", 0) - base.get("x", 0)) > radius:
                break
            if abs(c.get("y", 0) - base.get("y", 0)) > radius:
                break
            if c.get("btn", "left") != base.get("btn", "left"):
                break
            j += 1
        n = j - i
        if n >= min_count:
            t0 = clicks[i + 1]["t"] - 0.10
            t1 = clicks[j - 1]["t"] + 0.35
            out.append(Proposal(t0, t1, "rapid",
                                "同一位置连点 %d 次（后 %d 次没有意义）"
                                % (n, n - 1), 0.9))
        i = j if n > 1 else i + 1
    return out


# ---------------------------------------------------------------- 无变化点击
def detect_noop(events, frames, before=NOOP_BEFORE, after=NOOP_AFTER,
                tol=0.006, hold=NOOP_HOLD):
    """点了但画面没变 —— 十有八九是没点中/功能没反应，这一段是废片。

    `frames`：[("t": 秒, "sig": diffimg.signature() 的 bytes), ...]，按时间升序。
    签名由调用方（编辑器）在录制时/打开时采样，本模块不碰图像，保持可测。
    """
    if not frames:
        return []
    sigs = sorted(frames, key=lambda f: f["t"])
    ts = [f["t"] for f in sigs]

    def sig_at(t):
        """取时间上最接近 t 的那一帧。"""
        if t <= ts[0]:
            return sigs[0]["sig"]
        if t >= ts[-1]:
            return sigs[-1]["sig"]
        import bisect
        k = bisect.bisect_left(ts, t)
        return sigs[min(k, len(ts) - 1)]["sig"]

    noops = []
    for e in events:
        if e.get("kind", "click") != "click":
            continue
        t = float(e["t"])
        if t - before < ts[0] or t + after > ts[-1]:
            continue
        if diffimg.same_page(sig_at(t - before), sig_at(t + after), tol):
            noops.append(t)
    if not noops:
        return []

    # 连续的无变化点击并成一段；终点取"下一个有变化的操作"之前
    acts = [float(e["t"]) for e in events
            if e.get("kind", "click") == "click" and float(e["t"]) > noops[0]]
    out = []
    i = 0
    while i < len(noops):
        j = i
        while j + 1 < len(noops) and noops[j + 1] - noops[j] <= 1.5:
            j += 1
        t0 = noops[i] - 0.12
        t1 = noops[j] + hold
        nxt = [a for a in acts if a > noops[j]]
        if nxt:
            t1 = min(t1, nxt[0] - 0.05)
        if t1 - t0 >= 0.20:
            out.append(Proposal(t0, t1, "noop",
                                "点了 %d 次画面都没变化" % (j - i + 1), 0.75))
        i = j + 1
    return out


# ---------------------------------------------------------------- 长停顿
def detect_idle(events, min_idle=IDLE_MIN, head=IDLE_KEEP_HEAD,
                tail=IDLE_KEEP_TAIL):
    """操作之间空转太久：剪到只剩一口气，节奏立刻紧凑。"""
    ts = sorted(float(e["t"]) for e in events if "t" in e)
    out = []
    for a, b in zip(ts, ts[1:]):
        if b - a < min_idle:
            continue
        t0, t1 = a + head, b - tail
        if t1 - t0 < 0.5:
            continue
        out.append(Proposal(t0, t1, "idle",
                            "空转 %.1f 秒没有操作" % (b - a), 0.6))
    return out


# ---------------------------------------------------------------- 重复过程
def detect_repeat(events, n=REPEAT_LEN, radius=REPEAT_RADIUS,
                  max_repeat=REPEAT_MAX):
    """同样的「窗口 + 点击位置」序列又走了一遍 —— 反复滚动、反复点同一个菜单。

    做法：把每个点击归一成 (窗口标题, 坐标分桶, 键位)，取长度 n 的滑动窗口
    当指纹；同一指纹第二次出现时，把**后一次**的整段标为可剪。
    """
    clicks = [e for e in events if e.get("kind", "click") == "click"]
    if len(clicks) < n * 2:
        return []

    def key_of(e):
        return (str(e.get("window") or "")[:40],
                int(round(float(e.get("x", 0)) / radius)),
                int(round(float(e.get("y", 0)) / radius)),
                e.get("btn", "left"))

    seen, out = {}, []
    hits = 0
    for i in range(len(clicks) - n + 1):
        k = tuple(key_of(e) for e in clicks[i:i + n])
        if k in seen:
            prev = seen[k]
            # 离得太近的是连点/快速操作，交给 detect_rapid，别重复提案
            if clicks[i]["t"] - clicks[prev]["t"] > 1.5 and hits < max_repeat:
                t0 = clicks[i]["t"] - 0.20
                t1 = clicks[i + n - 1]["t"] + 0.45
                out.append(Proposal(t0, t1, "repeat",
                                    "同一串操作重复了一遍（%d 步）" % n, 0.7))
                hits += 1
        else:
            seen[k] = i
    return out


# ---------------------------------------------------------------- 汇总
def analyze(events=None, wav_path=None, frames=None, duration=None,
            opts=None):
    """跑全部检测器，返回按时间排序、已去掉碎片的提案列表。"""
    o = dict(opts or {})
    props = []
    if wav_path and os.path.isfile(wav_path):
        props += detect_silence(wav_path, duration=duration,
                                **{k: v for k, v in o.items()
                                   if k in ("thresh_db", "min_len", "pad")})
    if events:
        props += detect_rapid(events, **{k: v for k, v in o.items()
                                         if k in ("gap", "radius", "min_count")})
        props += detect_noop(events, frames or [])
        props += detect_idle(events, **{k: v for k, v in o.items()
                                        if k in ("min_idle", "head", "tail")})
        props += detect_repeat(events)
    # 太短的碎片不要（剪了也看不出来，只会让时间线很脏）
    props = [p for p in props if p.length >= 0.20]
    if duration:
        for p in props:
            p.start = max(0.0, min(p.start, duration))
            p.end = max(0.0, min(p.end, duration))
        props = [p for p in props if p.length >= 0.20]
    props.sort(key=lambda p: (p.start, p.end))
    return props


def apply(edits, proposals, kinds=None, guard=True):
    """把提案写进 `Edits`（重叠的由 `Edits.normalize()` 自动合并）。

    `kinds`：只应用这些类型（UI 上按类型开关）。None = 全应用。
    `guard`：安全线 —— 一次别剪掉超过 70%，否则按置信度从低到高撤回。
    返回 (edits, 实际生效的提案列表)。
    """
    picked = [p for p in proposals if kinds is None or p.kind in kinds]
    if guard:
        room = max(0.0, edits.duration * MAX_CUT_RATIO)
        used = edits.cut_seconds()
        # 置信度高的先占额度，确保"最该剪的"不会被撤
        keep = []
        for p in sorted(picked, key=lambda p: -p.confidence):
            if used + p.length <= room:
                keep.append(p)
                used += p.length
        picked = keep
        # 留够最短成片长度
        total_cut = sum(p.length for p in picked)
        while picked and edits.duration - total_cut < MIN_RESULT:
            drop = min(picked, key=lambda p: p.confidence)
            picked.remove(drop)
            total_cut -= drop.length
        picked.sort(key=lambda p: p.start)

    for p in picked:
        edits.add_cut(p.start, p.end, reason=p.reason, origin="auto")
    return edits, picked
