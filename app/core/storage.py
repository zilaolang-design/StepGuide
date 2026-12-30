# -*- coding: utf-8 -*-
"""数据存储层：教程（Guide）与步骤（Step）模型、JSON 持久化、分类管理。

数据目录：~/.stepguide/
  guides/<guide_id>/guide.json      教程元数据与步骤列表
  guides/<guide_id>/steps/xxx.png   步骤截图
"""
import json
import os
import shutil
import threading
import time
import uuid


def default_root() -> str:
    """默认数据目录（每次现算，不在 import 时定死——否则测试改了 HOME 也写进真目录）。"""
    return os.path.join(os.path.expanduser("~"), ".stepguide")


DEFAULT_ROOT = default_root()      # 仅供界面展示用，真正的读写路径走 default_root()


def config_path() -> str:
    """配置文件固定放在默认目录下，才能记住自定义的存储位置。"""
    root = default_root()
    os.makedirs(root, exist_ok=True)
    return os.path.join(root, "config.json")


_CFG_CACHE = {"mtime": None, "data": {}}


def load_config() -> dict:
    """读配置（带 mtime 缓存：录制时每次点击都会读一遍，没必要反复解析 JSON）。"""
    p = config_path()
    try:
        m = os.path.getmtime(p)
    except OSError:
        m = -1
    if _CFG_CACHE["mtime"] == m:
        return dict(_CFG_CACHE["data"])
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = {}
    _CFG_CACHE["mtime"] = m
    _CFG_CACHE["data"] = data
    return dict(data)


def save_config(cfg: dict) -> None:
    with open(config_path(), "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    try:
        m = os.path.getmtime(config_path())
    except OSError:
        m = -1
    _CFG_CACHE["mtime"] = m
    _CFG_CACHE["data"] = dict(cfg)


def text_style() -> dict:
    """文本框的全局样式（字体/字号/颜色/对齐/背景…缺项补默认）。"""
    from .annotate import DEFAULT_TEXT_STYLE      # 延迟导入，避免循环
    st = dict(DEFAULT_TEXT_STYLE)
    st.update({k: v for k, v in (load_config().get("text_style") or {}).items()
               if v is not None})
    return st


def data_root() -> str:
    """当前数据根目录（可在设置里改）。"""
    root = load_config().get("data_dir") or default_root()
    try:
        os.makedirs(root, exist_ok=True)
    except Exception:
        root = default_root()
        os.makedirs(root, exist_ok=True)
    return root


def base_dir() -> str:
    return data_root()


def guides_dir() -> str:
    d = os.path.join(data_root(), "guides")
    os.makedirs(d, exist_ok=True)
    return d


def set_data_root(new_root: str, migrate: bool = True) -> str:
    """切换存储位置；migrate=True 时把现有教程复制到新位置。"""
    new_root = os.path.abspath(new_root)
    old_root = os.path.abspath(data_root())
    os.makedirs(new_root, exist_ok=True)

    if migrate and old_root != new_root:
        # guides + clips（录屏素材库）一起搬，否则换存储位置后录屏全"丢失"
        for sub in ("guides", "clips"):
            src = os.path.join(old_root, sub)
            dst = os.path.join(new_root, sub)
            if not os.path.isdir(src):
                continue
            os.makedirs(dst, exist_ok=True)
            for name in os.listdir(src):
                s = os.path.join(src, name)
                d = os.path.join(dst, name)
                try:
                    if os.path.isdir(s):
                        shutil.copytree(s, d, dirs_exist_ok=True)
                    else:
                        shutil.copy2(s, d)
                except Exception:
                    pass

    cfg = load_config()
    cfg["data_dir"] = new_root
    save_config(cfg)
    return new_root


class Step:
    """一页教程（分层结构）：

    图层自下而上：画布（canvas）→ 截图（shot_box 里的图片）
    → 录屏（clip_box 里的视频）→ 标注（烘焙在截图上）
    """

    def __init__(self, idx, image, title="", caption="", click=None,
                 keys="", window="", kind="click", annotations=None,
                 video="", gif="", poster="", duration=0.0,
                 raw="", clicks=None, canvas=None, shot_box=None,
                 clip_box=None, voice="", voice_dur=0.0, crop=None,
                 clip_at=-1.0):
        self.idx = idx            # 步骤序号（1 起）
        self.image = image        # 截图文件名（位于 steps/ 下，已烘焙鼠标标识）
        self.title = title
        self.caption = caption
        self.click = click        # [x, y] 首个点击位置；键盘步骤为 None
        self.keys = keys          # 例如 "Ctrl + O"；无则空串
        self.window = window      # 点击时前台窗口标题（辅助信息）
        self.kind = kind          # "click" 鼠标点击 / "hotkey" 纯快捷键
        self.annotations = annotations or []   # 标注图层（矢量，可再次编辑）
        self.video = video        # 录屏片段文件名（clips/ 下，mp4）
        self.gif = gif            # 同段录屏的 GIF（PPT 里可直接播放动画）
        self.poster = poster      # 视频封面帧
        self.duration = duration  # 片段时长（秒）
        self.raw = raw            # 原始截图（未烘焙标识），用于重排后重新编号
        self.clicks = clicks or []  # 本页所有点击 [{"x":..,"y":..,"n":..}]
        # ---- 画布与图层 ----
        self.canvas = canvas or {}      # {"w":..,"h":..,"bg":"#ffffff"}
        self.shot_box = shot_box or []  # [x, y, w, h] 截图在画布上的位置
        self.clip_box = clip_box or []  # [x, y, w, h] 录屏在画布上的位置
        # ---- 讲解录音 ----
        self.voice = voice              # 本页对应的录音（voice/ 下 wav）
        self.voice_dur = voice_dur      # 该段录音时长（秒）
        # ---- 截图裁切：[x, y, w, h]，原始图像素坐标；空 = 不裁 ----
        self.crop = crop or []
        # ---- 同时录屏（全程录像）对应关系 ----
        # 本页在「全程录屏」里的起始秒（-1 = 没关联）；本页片段到下一页的
        # clip_at（或录像结尾）为止。老教程没有这个字段，读进来是 -1。
        self.clip_at = float(clip_at) if clip_at is not None else -1.0

    def to_dict(self):
        return {
            "idx": self.idx, "image": self.image, "title": self.title,
            "caption": self.caption, "click": self.click, "keys": self.keys,
            "window": self.window, "kind": self.kind,
            "annotations": self.annotations,
            "video": self.video, "gif": self.gif, "poster": self.poster,
            "duration": self.duration, "raw": self.raw, "clicks": self.clicks,
            "canvas": self.canvas, "shot_box": self.shot_box,
            "clip_box": self.clip_box,
            "voice": self.voice, "voice_dur": self.voice_dur,
            "crop": self.crop, "clip_at": self.clip_at,
        }

    @staticmethod
    def from_dict(d):
        return Step(
            idx=d.get("idx", 0), image=d.get("image", ""),
            title=d.get("title", ""), caption=d.get("caption", ""),
            click=d.get("click"), keys=d.get("keys", ""),
            window=d.get("window", ""), kind=d.get("kind", "click"),
            annotations=d.get("annotations") or [],
            video=d.get("video", ""), gif=d.get("gif", ""),
            poster=d.get("poster", ""), duration=d.get("duration", 0.0),
            raw=d.get("raw", ""), clicks=d.get("clicks") or [],
            canvas=d.get("canvas") or {}, shot_box=d.get("shot_box") or [],
            clip_box=d.get("clip_box") or [],
            voice=d.get("voice", ""), voice_dur=d.get("voice_dur", 0.0),
            crop=d.get("crop") or [], clip_at=d.get("clip_at", -1.0),
        )


class Guide:
    """一份操作教程。"""

    _IO_LOCK = threading.Lock()   # guide.json 写入互斥（后台 flush 与 UI 并发）
    # 烘焙排版版本：成品图是照哪个版本的规则画的。
    #   2 = 编号防重叠 + 引线（v1.9，只有被推开的编号才补引线）
    #   3 = **每一次点击都画「点＋引线」**（v2.11.2）
    # 老教程读出来版本号对不上就标脏（badge_dirty_from=0），打开编辑器 / 导出前
    # 由 rebake_pending 统一重画 —— 不这么做，用户会看到一页里 1、2 带点带线、
    # 3、4、5 只有一个光秃秃的圆（就是 v2.11.2 用户报的那张图）。
    LAYOUT_VER = 3

    def __init__(self, guid=None, name="未命名教程", category="默认分类",
                 created=None, app_name="StepGuide 步骤宝"):
        self.guid = guid or uuid.uuid4().hex[:12]
        self.name = name
        self.category = category
        self.created = created or time.strftime("%Y-%m-%d %H:%M:%S")
        self.app_name = app_name
        self.steps = []
        # 烘焙排版版本：和 Guide.LAYOUT_VER 不一致说明成品图还是老排版
        self.layout_ver = Guide.LAYOUT_VER
        # 「第 N 步」徽标需要重画的最早行（None=无需重画）。
        # 录制中插入页面时只记标记，不在抓拍线程里同步重烘焙整棵树——
        # 否则教程越长每次点击越卡。真正的重画放到停止后/打开编辑器/导出前。
        self.badge_dirty_from = None
        # AI 助手生成的教程摘要（可为空；导出时放封面/HTML 头部）
        self.ai_summary = ""
        # AI 自动分章：[{title, from, to, summary}]（导出网页生成目录用）
        self.chapters = []
        # AI 培训考题：[{q, options[], answer, explain, step}]
        self.quiz = []
        # 新建教程「同时录屏」的全程录像：
        #   {clip_id, file, gif, poster, seconds, created}；没录 = {}
        # 每页在录像里的起始秒记在 Step.clip_at 上。
        self.session_rec = {}

    # ---------- 路径 ----------
    @property
    def dir(self) -> str:
        return os.path.join(guides_dir(), self.guid)

    @property
    def steps_dir(self) -> str:
        d = os.path.join(self.dir, "steps")
        os.makedirs(d, exist_ok=True)
        return d

    def image_path(self, step: Step) -> str:
        return os.path.join(self.steps_dir, step.image)

    @property
    def assets_dir(self) -> str:
        """用户插入到截图里的外部图片，统一拷贝到这里。"""
        d = os.path.join(self.dir, "assets")
        os.makedirs(d, exist_ok=True)
        return d

    @property
    def clips_dir(self) -> str:
        """录屏片段（mp4 / gif / 封面）存放目录。"""
        d = os.path.join(self.dir, "clips")
        os.makedirs(d, exist_ok=True)
        return d

    def clip_path(self, name: str) -> str:
        """录屏媒体文件的绝对路径。

        先在教程自己的 clips/ 里找（v1.9 及以前的老数据都在这里），
        找不到就去共享素材库（v2.0 起录屏统一入库，教程步骤按文件名引用）。
        这样老教程不用搬迁文件也能继续导出，新录屏又能跨教程复用。
        """
        if not name:
            return ""
        if os.path.isabs(name):
            return name
        p = os.path.join(self.clips_dir, name)
        if os.path.isfile(p):
            return p
        try:
            from . import cliplib          # 延迟导入：cliplib 依赖 storage
            alt = os.path.join(cliplib.library_dir(), name)
            if os.path.isfile(alt):
                return alt
        except Exception:
            pass
        return p

    def session_video_path(self) -> str:
        """「同时录屏」全程录像的绝对路径（没有录/文件丢了返回空串）。"""
        rec = getattr(self, "session_rec", None) or {}
        p = self.clip_path(rec.get("file") or "")
        return p if p and os.path.isfile(p) else ""

    @property
    def voice_dir(self) -> str:
        """讲解录音（wav）存放目录。"""
        d = os.path.join(self.dir, "voice")
        os.makedirs(d, exist_ok=True)
        return d

    def voice_path(self, name: str) -> str:
        return os.path.join(self.voice_dir, name) if name else ""

    # ---------- 持久化 ----------
    def save(self):
        with Guide._IO_LOCK:
            os.makedirs(self.dir, exist_ok=True)
            data = {
                "guid": self.guid, "name": self.name, "category": self.category,
                "created": self.created, "app_name": self.app_name,
                "badge_dirty_from": self.badge_dirty_from,
                "layout_ver": self.layout_ver,
                "ai_summary": getattr(self, "ai_summary", "") or "",
                "chapters": getattr(self, "chapters", None) or [],
                "quiz": getattr(self, "quiz", None) or [],
                "session_rec": getattr(self, "session_rec", None) or {},
                "steps": [s.to_dict() for s in self.steps],
            }
            tmp = os.path.join(self.dir, "guide.json.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            # 先写临时文件再替换：任何时刻磁盘上都有一份完整的 guide.json
            os.replace(tmp, os.path.join(self.dir, "guide.json"))

    @staticmethod
    def load(guid: str):
        p = os.path.join(guides_dir(), guid, "guide.json")
        if not os.path.isfile(p):
            return None
        try:
            with open(p, "r", encoding="utf-8") as f:
                d = json.load(f)
            g = Guide(guid=d.get("guid"), name=d.get("name", "未命名教程"),
                      category=d.get("category", "默认分类"),
                      created=d.get("created", ""))
            g.app_name = d.get("app_name", "StepGuide 步骤宝")
            g.steps = [Step.from_dict(x) for x in d.get("steps", [])]
            g.badge_dirty_from = d.get("badge_dirty_from")
            g.layout_ver = int(d.get("layout_ver", 1) or 1)
            g.ai_summary = d.get("ai_summary", "") or ""
            g.chapters = d.get("chapters") or []
            g.quiz = d.get("quiz") or []
            g.session_rec = d.get("session_rec") or {}
            if g.layout_ver < Guide.LAYOUT_VER:
                # 老教程的成品图是旧排版（编号会叠在一起）：标脏，
                # 打开编辑器 / 导出前由 rebake_pending 统一补画，不阻塞列表
                g.layout_ver = Guide.LAYOUT_VER
                g.badge_dirty_from = 0
            g._migrate_click_numbers()
            return g
        except Exception:
            return None

    def _migrate_click_numbers(self):
        """老教程的点击编号是「全教程连续 1..M」，现在改成「每页 1..k」。

        发现不符合新规则的（读进来的老数据），就地改好并把成片重新烘焙一次，
        这样导出用的图片与 guide.json 里的编号一致；没有 raw 可重烘焙的页会跳过，
        数据仍然是每页从 1 开始（下次重截/换图后自然就对了）。
        """
        try:
            if not self.clicks_need_fix():
                return False
        except Exception:
            return False
        self.renumber_clicks()
        try:
            from . import render          # 延迟导入：storage 不能反向依赖 render
            render.rebake_all(self)
        except Exception:
            pass
        self.save()
        return True

    @staticmethod
    def list_all():
        out = []
        if not os.path.isdir(guides_dir()):
            return out
        for name in os.listdir(guides_dir()):
            g = Guide.load(name)
            if g:
                out.append(g)
        out.sort(key=lambda x: x.created, reverse=True)
        return out

    def categories():
        return sorted({g.category for g in Guide.list_all()})

    # ---------- 步骤操作 ----------
    def next_step_file(self) -> str:
        return "step_%03d.png" % (len(self.steps) + 1)

    def unique_step_file(self) -> str:
        """不与现有文件冲突的截图文件名。"""
        n = len(self.steps) + 1
        while os.path.exists(os.path.join(self.steps_dir, "step_%03d.png" % n)):
            n += 1
        return "step_%03d.png" % n

    @staticmethod
    def raw_name_of(image_name: str) -> str:
        """由 step_003.png 推出原始图 raw_003.png。"""
        base = os.path.basename(image_name or "")
        return ("raw_" + base[5:]) if base.startswith("step_") else ""

    def raw_path(self, step: Step) -> str:
        return os.path.join(self.steps_dir, step.raw) if step.raw else ""

    def rebakeable(self, step: Step) -> bool:
        """能否用原始图重新烘焙（有原图、且原图与成品不是同一个文件）。"""
        if not step.raw or step.raw == step.image:
            return False
        p = os.path.join(self.steps_dir, step.raw)
        return os.path.isfile(p)

    def mark_badge_dirty(self, row: int):
        """记录「从这里往后，页面的步骤号徽标需要重画」（取最早受影响的行）。"""
        try:
            row = int(row)
        except Exception:
            return
        if row < 0:
            row = 0
        if self.badge_dirty_from is None or row < self.badge_dirty_from:
            self.badge_dirty_from = row

    # ---------- 点击序号 ----------
    def click_count(self) -> int:
        """全教程已记录的点击次数（只用于统计显示，不再用于续编号）。"""
        n = 0
        for s in self.steps:
            n += len(s.clicks) if s.clicks else (1 if s.click else 0)
        return n

    def renumber_clicks(self) -> bool:
        """把每页的点击编号重排成 1..k（**每页各自从 1 开始，跨页不连续**）。

        编号是「这一页里的第几次点击」，所以新建/插入/重排页面都不会影响
        其它页的编号，也不需要因此重新烘焙别的页面。
        """
        changed = False
        for s in self.steps:
            for i, c in enumerate(s.clicks or [], 1):
                if c.get("n") != i:
                    c["n"] = i
                    changed = True
        return changed

    def clicks_need_fix(self) -> bool:
        """是否有页面的编号不是「本页 1..k」（老数据/手工改乱时用来触发迁移）。"""
        for s in self.steps:
            for i, c in enumerate(s.clicks or [], 1):
                if c.get("n") != i:
                    return True
        return False

    def add_step(self, step: Step):
        self.steps.append(step)
        self.save()

    def insert_step(self, index: int, step: Step):
        """在指定位置插入步骤（插到当前步骤之后用于"追加"）。"""
        index = max(0, min(index, len(self.steps)))
        self.steps.insert(index, step)
        self._renumber()
        self.save()

    def remove_step(self, row: int):
        if 0 <= row < len(self.steps):
            self.steps.pop(row)
            self._renumber()
            self.save()

    def move_step(self, row: int, delta: int):
        j = row + delta
        if 0 <= row < len(self.steps) and 0 <= j < len(self.steps):
            self.steps[row], self.steps[j] = self.steps[j], self.steps[row]
            self._renumber()
            self.save()

    def reorder(self, order) -> bool:
        """按「旧下标顺序」重排步骤（列表拖拽排序用）。

        order 是旧位置的排列，例如 [2, 0, 1] 表示新的第 1 页是原来的第 3 页。
        重排后统一重编步骤号与点击编号；顺序非法时返回 False 且不改动数据。
        """
        n = len(self.steps)
        try:
            order = [int(v) for v in order]
        except Exception:
            return False
        if len(order) != n or sorted(order) != list(range(n)):
            return False
        self.steps = [self.steps[i] for i in order]
        self._renumber()
        self.save()
        return True

    def _renumber(self):
        for i, s in enumerate(self.steps):
            s.idx = i + 1
            if not s.title or s.title.startswith("步骤 "):
                s.title = "步骤 %d" % (i + 1)
        self.renumber_clicks()

    def delete(self):
        if os.path.isdir(self.dir):
            shutil.rmtree(self.dir, ignore_errors=True)
