# -*- coding: utf-8 -*-
"""录屏素材库：跨教程共享的录屏片段（mp4 / gif / 封面）索引与管理。

为什么要独立成库（而不是留在各教程的 clips/ 下）：
- 「录屏」是与「截图生成教程」同级的功能，素材要能脱离某一份教程独立存在；
- 一段录屏可以被多个教程、多个步骤重复引用，不必复制多份几百 MB 的文件；
- 素材库统一管理（重命名 / 删除 / 修剪 / 转 GIF / 换音轨）时，只要一个索引。

目录：<数据根>/clips/
  index.json          片段索引（id、文件名、时长、宽高、帧率、体积、来源…）
  clip_<id>.mp4       视频
  clip_<id>.gif       同段 GIF（可选）
  clip_<id>_poster.png 封面帧（可选）

兼容老数据：教程自己目录下的 guides/<guid>/clips/ 仍优先查找（见
`storage.Guide.clip_path`），不改动任何历史文件。
"""
import json
import os
import shutil
import threading
import time
import uuid

from . import media, storage

INDEX_NAME = "index.json"
INDEX_VER = 2
PREFIX = "clip_"

_LOCK = threading.RLock()
_CACHE = {"mtime": None, "data": None}


# ==================================================================
# 目录与索引
# ==================================================================
def library_dir() -> str:
    """素材库目录（跟随设置里的存储位置）。"""
    d = os.path.join(storage.data_root(), "clips")
    os.makedirs(d, exist_ok=True)
    return d


def index_path() -> str:
    return os.path.join(library_dir(), INDEX_NAME)


def _empty_index() -> dict:
    return {"version": INDEX_VER, "clips": []}


def load_index() -> dict:
    """读索引（带 mtime 缓存：素材列表会被反复刷新）。"""
    p = index_path()
    try:
        m = os.path.getmtime(p)
    except OSError:
        m = -1
    if _CACHE["mtime"] == m and _CACHE["data"] is not None:
        return {"version": _CACHE["data"].get("version", INDEX_VER),
                "clips": [dict(c) for c in _CACHE["data"]["clips"]]}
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
    data.setdefault("clips", [])
    _CACHE["mtime"] = m
    _CACHE["data"] = data
    return {"version": data["version"], "clips": [dict(c) for c in data["clips"]]}


def save_index(data: dict) -> None:
    """原子写索引（先写 .tmp 再 replace，任何时刻磁盘上都是完整 JSON）。"""
    with _LOCK:
        p = index_path()
        tmp = p + ".tmp"
        data = {"version": INDEX_VER, "clips": list(data.get("clips") or [])}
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


# ==================================================================
# 查询
# ==================================================================
def path_of(rec: dict) -> str:
    """片段的视频绝对路径（不存在返回空串）。"""
    name = (rec or {}).get("file") or ""
    if not name:
        return ""
    p = name if os.path.isabs(name) else os.path.join(library_dir(), name)
    return p if os.path.isfile(p) else ""


def gif_of(rec: dict) -> str:
    name = (rec or {}).get("gif") or ""
    if not name:
        return ""
    return os.path.join(library_dir(), name) if os.path.isfile(
        os.path.join(library_dir(), name)) else ""


def poster_of(rec: dict) -> str:
    name = (rec or {}).get("poster") or ""
    if not name:
        return ""
    return os.path.join(library_dir(), name) if os.path.isfile(
        os.path.join(library_dir(), name)) else ""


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


def fmt_seconds(s: float) -> str:
    s = float(s or 0)
    if s < 60:
        return "%.1f 秒" % s
    return "%d:%04.1f" % (int(s // 60), s % 60)


def list_clips(search: str = "") -> list:
    """列出片段（新的在前）：跳过文件已丢失的条目，并按实际文件补齐体积。"""
    out = []
    q = (search or "").strip().lower()
    for rec in load_index().get("clips", []):
        p = path_of(rec)
        if not p:
            continue                      # 文件被外部删掉：不在列表里显示鬼影
        rec = dict(rec)
        rec["path"] = p
        rec["size"] = size_of(p)
        if not rec.get("seconds"):
            rec["seconds"] = media.media_seconds(p)
        if q and q not in (rec.get("title") or "").lower() \
                and q not in os.path.basename(p).lower():
            continue
        out.append(rec)
    out.sort(key=lambda r: (r.get("created") or "", r.get("id") or ""), reverse=True)
    return out


def get(cid: str):
    for rec in load_index().get("clips", []):
        if rec.get("id") == cid:
            rec = dict(rec)
            rec["path"] = path_of(rec)
            rec["size"] = size_of(rec["path"])
            return rec
    return None


def find_by_file(name: str):
    """按文件名反查片段（教程里存的就是文件名）。"""
    base = os.path.basename(name or "")
    if not base:
        return None
    for rec in load_index().get("clips", []):
        if rec.get("file") == base:
            return dict(rec)
    return None


def total_size() -> int:
    return sum(size_of(path_of(r)) + size_of(gif_of(r)) + size_of(poster_of(r))
               for r in load_index().get("clips", []))


# ==================================================================
# 引用关系（删除前要确认没有教程在用）
# ==================================================================
def referenced() -> dict:
    """{文件名: [(guid, 教程名, 步骤号), ...]} —— 扫描所有教程的步骤引用。"""
    refs = {}
    try:
        guides = storage.Guide.list_all()
    except Exception:
        return refs
    for g in guides:
        for st in g.steps:
            for name in (st.video, st.gif, st.poster):
                if name:
                    refs.setdefault(os.path.basename(name), []).append(
                        (g.guid, g.name, st.idx, st.title))
    return refs


def usage_of(rec: dict) -> list:
    """某个片段被哪些步骤引用。"""
    refs = referenced()
    out = []
    for name in ((rec or {}).get("file"), (rec or {}).get("gif"),
                 (rec or {}).get("poster")):
        if name:
            out.extend(refs.get(os.path.basename(name), []))
    # 去重（同一段视频 + 封面可能挂在同一页）
    seen, uniq = set(), []
    for r in out:
        if r not in seen:
            seen.add(r)
            uniq.append(r)
    return uniq


# ==================================================================
# 入库 / 修改 / 删除
# ==================================================================
def _unique_file(ext: str) -> tuple:
    """生成不与现有文件冲突的 (id, 文件名)。"""
    d = library_dir()
    for _ in range(200):
        cid = new_id()
        name = "%s%s%s" % (PREFIX, cid, ext)
        if not os.path.exists(os.path.join(d, name)):
            return cid, name
    cid = uuid.uuid4().hex
    return cid, "%s%s%s" % (PREFIX, cid, ext)


def add_file(src: str, title: str = "", move: bool = True,
             make_poster: bool = True, source: str = "", cid: str = "") -> dict:
    """把一个视频文件收进素材库，返回记录（失败返回 {}）。

    move=True 时移动（教程自己的临时文件收编进库），False 时复制（导入外部视频）。
    元信息由 ffmpeg 探测；封面帧取第 1 秒附近（避开片头黑场）。
    """
    if not src or not os.path.isfile(src):
        return {}
    if cid:
        name = "%s%s.mp4" % (PREFIX, cid)
    else:
        cid, name = _unique_file(".mp4")
    dst = os.path.join(library_dir(), name)
    try:
        if os.path.abspath(src) == os.path.abspath(dst):
            pass
        elif move:
            shutil.move(src, dst)
        else:
            shutil.copyfile(src, dst)
    except Exception:
        return {}

    info = media.probe_video(dst)
    rec = {
        "id": cid,
        "file": name,
        "gif": "",
        "poster": "",
        "title": (title or os.path.splitext(os.path.basename(src))[0]).strip(),
        "seconds": float(info.get("seconds") or 0.0),
        "w": int(info.get("w") or 0),
        "h": int(info.get("h") or 0),
        "fps": float(info.get("fps") or 0.0),
        "has_audio": bool(info.get("audio")),
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": source,
    }
    if make_poster:
        pname = "%s%s_poster.png" % (PREFIX, cid)
        ppath = os.path.join(library_dir(), pname)
        at = min(1.0, max(0.0, rec["seconds"] * 0.15))
        out = media.extract_frame(dst, ppath, at=at, width=1280)
        if out:
            rec["poster"] = pname

    with _LOCK:
        data = load_index()
        data["clips"].append(rec)
        save_index(data)
    return dict(rec, path=dst, size=size_of(dst))


def make_gif(rec: dict, width: int = 960, fps: int = 6,
             start=None, end=None) -> str:
    """给片段生成/重生成 GIF，返回 gif 文件名（失败空串）。"""
    src = path_of(rec)
    if not src:
        return ""
    cid = rec.get("id") or new_id()
    name = "%s%s.gif" % (PREFIX, cid)
    out = os.path.join(library_dir(), name)
    s = 0.0 if start is None else max(0.0, float(start))
    e = float(rec.get("seconds") or 0.0) if end is None else max(s, float(end))
    ok = media.gif_range(src, out, start=s, end=e, width=width, fps=fps)
    if not ok:
        return ""
    update(cid, gif=name)
    return name


def shrink(rec: dict, max_width: int = 0, crf: int = 27, fps: int = 0) -> dict:
    """把库里已经有的一段视频**原地**瘦身（重编码覆盖原文件）。

    老版本录屏用 imageio 的 quality=8（换算成 CRF 10，近无损）录出来的片段
    动辄每分钟 30MB。这里按当前画质档位重新编码一遍：
    - 只有确实变小了才替换（重编码后反而更大就丢弃，绝不让文件变大）；
    - 覆盖后刷新索引里的宽高/帧率，封面帧保留（还是同一段画面）。

    返回 {before, after, ok}；失败 ok=False，原文件不动。
    """
    src = path_of(rec)
    if not src:
        return {"before": 0, "after": 0, "ok": False}
    before = size_of(src)
    tmp = os.path.join(library_dir(), "_shrink_%s.mp4" % (rec.get("id") or "tmp"))
    try:
        if not media.transcode(src, tmp, width=max_width, fps=fps, crf=crf):
            return {"before": before, "after": before, "ok": False}
        after = size_of(tmp)
        if after <= 0 or after >= before * 0.95:      # 没省下 5% 就当没做
            return {"before": before, "after": after, "ok": False}
        os.replace(tmp, src)
    except Exception:
        return {"before": before, "after": before, "ok": False}
    finally:
        if os.path.isfile(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    info = media.probe_video(src)
    update(rec.get("id"), w=int(info.get("w") or 0), h=int(info.get("h") or 0),
           fps=float(info.get("fps") or 0.0),
           seconds=float(info.get("seconds") or rec.get("seconds") or 0.0))
    return {"before": before, "after": after, "ok": True}


def update(cid: str, **kw) -> dict:
    with _LOCK:
        data = load_index()
        rec = None
        for c in data["clips"]:
            if c.get("id") == cid:
                rec = c
                break
        if rec is None:
            return {}
        rec.update({k: v for k, v in kw.items() if v is not None})
        save_index(data)
    return dict(rec)


def rename(cid: str, title: str) -> bool:
    return bool(update(cid, title=(title or "").strip() or "未命名片段"))


def remove(cid: str, delete_files: bool = True) -> bool:
    """从库里删除一条（默认连文件一起删）。"""
    with _LOCK:
        data = load_index()
        keep, rec = [], None
        for c in data["clips"]:
            if c.get("id") == cid:
                rec = c
            else:
                keep.append(c)
        if rec is None:
            return False
        data["clips"] = keep
        save_index(data)
    if delete_files and rec:
        d = library_dir()
        for name in (rec.get("file"), rec.get("gif"), rec.get("poster")):
            if not name:
                continue
            try:
                os.remove(name if os.path.isabs(name) else os.path.join(d, name))
            except OSError:
                pass
    return True


def _src_of(guide, name: str, fallback_dir: str = "") -> str:
    """定位录制产物：有教程走教程的 clip_path，没有就按 info["dir"] 找。"""
    if not name:
        return ""
    if guide is not None:
        return guide.clip_path(name)
    if os.path.isabs(name):
        return name
    return os.path.join(fallback_dir or library_dir(), name)


def adopt(guide, info: dict, title: str = "") -> dict:
    """把录制产物收编进素材库，返回片段记录。

    录制器把文件写在某个 clips/ 目录里，这里搬到库里统一命名（clip_<id>.mp4）。
    guide=None 表示独立录屏（没有教程），此时按 info["dir"] 定位文件。
    失败时返回空字典，调用方继续用原文件（不阻塞功能）。
    """
    fb = (info or {}).get("dir") or ""
    src = _src_of(guide, (info or {}).get("video") or "", fb)
    if not src or not os.path.isfile(src):
        return {}
    rec = add_file(src, title=title, move=True,
                   source=(guide.guid if guide is not None else ""))
    if not rec:
        return {}
    # GIF / 封面若已生成，一并搬进库并沿用同一 id 命名
    cid = rec["id"]
    for key, suffix in (("gif", ".gif"), ("poster", "_poster.png")):
        old = (info or {}).get(key) or ""
        p = _src_of(guide, old, fb)
        if p and os.path.isfile(p):
            new_name = "%s%s%s" % (PREFIX, cid, suffix)
            try:
                shutil.move(p, os.path.join(library_dir(), new_name))
                update(cid, **{key: new_name})
            except Exception:
                pass
    return get(cid) or rec


def adopt_info(guide, info: dict, title: str = "") -> dict:
    """录制结束后调用：把产物收编进素材库，返回替换了文件名的 info。

    收编失败（磁盘满 / 权限）时原样返回，录屏仍然可用——只是文件留在教程
    自己的 clips/ 目录里（老行为），不影响任何功能。
    """
    out = dict(info or {})
    rec = adopt(guide, out, title=title)
    if not rec:
        return out
    out["video"] = rec.get("file") or ""
    out["gif"] = rec.get("gif") or ""
    out["poster"] = rec.get("poster") or ""
    out["clip_id"] = rec.get("id") or ""
    return out


def organize_orphans() -> int:
    """把教程目录里还没入库的片段（老录屏）收编进库，返回处理数量。

    只在用户主动点「整理」时调用：静默搬动历史文件风险太高。
    """
    n = 0
    try:
        guides = storage.Guide.list_all()
    except Exception:
        return 0
    known = {r.get("file") for r in load_index().get("clips", [])}
    for g in guides:
        d = g.clips_dir
        if not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            if not name.lower().endswith(".mp4") or name in known:
                continue
            src = os.path.join(d, name)
            rec = add_file(src, title=os.path.splitext(name)[0],
                           move=True, source=g.guid)
            if not rec:
                continue
            n += 1
            # 教程里引用的是文件名：改名后要把步骤里的引用也换掉
            new_name = rec["file"]
            cid = rec["id"]
            gif_old = os.path.join(d, name[:-4] + ".gif")
            gif_new = ""
            if os.path.isfile(gif_old):
                gif_name = "%s%s.gif" % (PREFIX, cid)
                try:
                    shutil.move(gif_old, os.path.join(library_dir(), gif_name))
                    gif_new = gif_name
                    update(cid, gif=gif_name)
                except Exception:
                    pass
            poster_old = os.path.join(d, name[:-4] + "_poster.png")
            poster_new = ""
            if os.path.isfile(poster_old):
                poster_name = "%s%s_poster.png" % (PREFIX, cid)
                try:
                    shutil.move(poster_old, os.path.join(library_dir(), poster_name))
                    poster_new = poster_name
                    update(cid, poster=poster_new)
                except Exception:
                    pass
            changed = False
            for st in g.steps:
                if st.video == name:
                    st.video = new_name
                    changed = True
                if gif_new and st.gif == name[:-4] + ".gif":
                    st.gif = gif_new
                    changed = True
                if poster_new and st.poster == name[:-4] + "_poster.png":
                    st.poster = poster_new
                    changed = True
            if changed:
                g.save()
    return n
