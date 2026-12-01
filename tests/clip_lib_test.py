# -*- coding: utf-8 -*-
"""录屏素材库 + 媒体处理 单元测试。

覆盖：
1. media.probe_video / trim / transcode / strip_audio / extract_frame / gif_range
2. cliplib 入库、搜索、改名、GIF、删除、引用统计
3. Guide.clip_path 对「教程内老文件」与「素材库新文件」的双路解析
4. recorder._FrameWriter 的限长队列（编码跟不上时丢帧而不是卡抓屏）
5. recorder._AudioTap 边录边写盘（没有麦克风时跳过）
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time

# ---- 先把 HOME 指到临时目录：绝不能污染真实配置与素材库 ----
_TMP = tempfile.mkdtemp(prefix="sg_cliplib_")
os.environ["HOME"] = _TMP
os.environ["USERPROFILE"] = _TMP

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import cliplib, media, recorder, storage      # noqa: E402

PASS = []
FAIL = []


def ok(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print("%s %s%s" % ("  OK  " if cond else " FAIL ", name,
                       ("  ← " + str(extra)) if extra != "" and not cond else ""))


def make_sample(path, seconds=3.0, w=640, h=360, audio=True):
    """用 ffmpeg 的测试源造一段视频（有音轨时带 440Hz 正弦）。"""
    exe = media.ffmpeg_exe()
    if not exe:
        return False
    args = [exe, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=%dx%d:rate=15:duration=%.2f"
            % (w, h, seconds)]
    if audio:
        args += ["-f", "lavfi", "-i", "sine=frequency=440:duration=%.2f" % seconds]
        args += ["-c:a", "aac", "-b:a", "96k", "-shortest"]
    args += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", path]
    try:
        subprocess.run(args, capture_output=True, timeout=120)
    except Exception:
        return False
    return os.path.isfile(path) and os.path.getsize(path) > 0


def main():
    print("数据根目录:", storage.data_root())
    ok("数据根在临时目录", _TMP.replace("\\", "/").lower()
       in storage.data_root().replace("\\", "/").lower(), storage.data_root())

    src = os.path.join(_TMP, "sample.mp4")
    if not make_sample(src):
        print("!! 无法用 ffmpeg 生成测试视频，跳过媒体相关用例")
        return report()

    # ---------------- media ----------------
    info = media.probe_video(src)
    ok("probe 宽度", info["w"] == 640, info)
    ok("probe 高度", info["h"] == 360, info)
    ok("probe 帧率", abs(info["fps"] - 15) < 0.6, info)
    ok("probe 时长", abs(info["seconds"] - 3.0) < 0.4, info)
    ok("probe 有音轨", info["audio"] is True, info)
    ok("probe 视频编码", "264" in info["vcodec"], info)

    # ---------------- 入库 ----------------
    rec = cliplib.add_file(src, title="压铸料管演示", move=False)
    ok("入库返回记录", bool(rec.get("id")), rec)
    ok("入库文件在库目录", os.path.isfile(cliplib.path_of(rec)), cliplib.path_of(rec))
    ok("入库文件名为 clip_<id>.mp4",
       os.path.basename(rec.get("file", "")).startswith("clip_"), rec.get("file"))
    ok("入库记录了时长", abs(rec.get("seconds", 0) - 3.0) < 0.4, rec.get("seconds"))
    ok("入库记录了分辨率", (rec.get("w"), rec.get("h")) == (640, 360), rec.get("w"))
    ok("入库生成了封面", bool(rec.get("poster")) and os.path.isfile(
        cliplib.poster_of(rec)), rec.get("poster"))
    ok("入库源文件还在（move=False）", os.path.isfile(src))

    # move=True：源文件被搬走
    src2 = os.path.join(_TMP, "sample2.mp4")
    shutil.copyfile(src, src2) if os.path.isfile(src) else None
    rec2 = cliplib.add_file(src2, title="搬移测试", move=True) if os.path.isfile(src2) else {}
    if rec2:
        ok("move=True 搬走源文件", not os.path.isfile(src2))

    # ---------------- 列表 / 搜索 ----------------
    lst = cliplib.list_clips()
    ok("列表返回两条以上", len(lst) >= 2, len(lst))
    ok("列表带 path/size", bool(lst[0].get("path")) and lst[0].get("size", 0) > 0)
    hit = cliplib.list_clips("压铸")
    ok("搜索命中标题", len(hit) == 1 and hit[0]["id"] == rec["id"], len(hit))
    ok("搜索无结果", cliplib.list_clips("不存在的东西zzz") == [])
    ok("按文件名反查", (cliplib.find_by_file(rec["file"]) or {}).get("id") == rec["id"])

    # ---------------- 改名 ----------------
    ok("改名成功", cliplib.rename(rec["id"], "料管高速转换"))
    ok("改名生效", cliplib.get(rec["id"])["title"] == "料管高速转换")

    # ---------------- GIF ----------------
    gif_name = cliplib.make_gif(cliplib.get(rec["id"]), width=320, fps=6)
    ok("生成 GIF", bool(gif_name) and os.path.isfile(
        os.path.join(cliplib.library_dir(), gif_name)), gif_name)
    ok("GIF 记进索引", cliplib.get(rec["id"]).get("gif") == gif_name)

    # 区间 GIF（只取 0.5~1.5 秒）
    out_gif = os.path.join(_TMP, "range.gif")
    ok("区间 GIF 生成", media.gif_range(cliplib.path_of(rec), out_gif,
                                        start=0.5, end=1.5, width=320, fps=8))

    # ---------------- 裁剪 ----------------
    trimmed = os.path.join(_TMP, "trim.mp4")
    ok("截取 0.5→1.5 秒", media.trim(cliplib.path_of(rec), trimmed, 0.5, 1.5))
    ti = media.probe_video(trimmed)
    ok("截取后时长约 1 秒", abs(ti["seconds"] - 1.0) < 0.35, ti["seconds"])
    ok("截取后保留音轨", ti["audio"] is True)
    ok("截取非法区间被拒", media.trim(cliplib.path_of(rec), trimmed, 9.0, 10.0) is False)

    # ---------------- 转码 / 静音 / 抽帧 ----------------
    small = os.path.join(_TMP, "small.mp4")
    ok("压缩到 320 宽", media.transcode(cliplib.path_of(rec), small, width=320))
    si = media.probe_video(small)
    ok("压缩后宽度为 320", si["w"] == 320, si["w"])
    ok("压缩后高度等比（偶数）", si["h"] % 2 == 0, si["h"])

    muted = os.path.join(_TMP, "muted.mp4")
    ok("去掉音轨", media.strip_audio(cliplib.path_of(rec), muted))
    ok("去音轨后无音轨", media.probe_video(muted)["audio"] is False)
    ok("去音轨后时长不变", abs(media.probe_video(muted)["seconds"] - 3.0) < 0.4)

    frame = os.path.join(_TMP, "frame.png")
    ok("抽封面帧", media.extract_frame(cliplib.path_of(rec), frame, at=1.0, width=480))
    from PIL import Image
    with Image.open(frame) as im:
        ok("封面宽度为 480", im.size[0] == 480, im.size)

    # ---------------- 教程引用 ----------------
    g = storage.Guide(name="引用测试")
    st = storage.Step(idx=1, image="", title="步骤 1", kind="clip",
                      video=rec["file"], gif=gif_name,
                      poster=rec.get("poster", ""))
    g.steps = [st]
    g.save()

    ok("clip_path 解析到素材库",
       os.path.abspath(g.clip_path(rec["file"])).lower()
       == os.path.abspath(cliplib.path_of(rec)).lower(), g.clip_path(rec["file"]))
    ok("clip_path 兼容教程内文件",
       g.clip_path("nonexist.mp4").replace("\\", "/").endswith("clips/nonexist.mp4"))

    use = cliplib.usage_of(cliplib.get(rec["id"]))
    ok("能查到片段被哪一页引用", any(u[0] == g.guid for u in use), use)
    refs = cliplib.referenced()
    ok("引用表收录了该文件", rec["file"] in refs, list(refs)[:3])

    # ---------------- 收编（adopt）----------------
    tmp_clip = os.path.join(g.clips_dir, "clip_local.mp4")
    shutil.copyfile(cliplib.path_of(rec), tmp_clip)
    poster_local = os.path.join(g.clips_dir, "clip_local_poster.png")
    shutil.copyfile(cliplib.poster_of(rec), poster_local)
    info = {"video": "clip_local.mp4", "gif": "", "poster": "clip_local_poster.png",
            "duration": 3.0}
    new_info = cliplib.adopt_info(g, info)
    ok("adopt 换成库文件名", new_info.get("video", "").startswith("clip_")
       and new_info.get("video") != "clip_local.mp4", new_info.get("video"))
    ok("adopt 后原文件已搬走", not os.path.isfile(tmp_clip))
    ok("adopt 后能按名字解析到库", os.path.isfile(
        g.clip_path(new_info["video"])))
    ok("adopt 记录了 clip_id", bool(new_info.get("clip_id")), new_info.get("clip_id"))
    ok("adopt 搬走了封面", os.path.isfile(
        g.clip_path(new_info.get("poster", ""))))

    # ---------------- 删除 ----------------
    dead_path = cliplib.path_of(cliplib.get(rec["id"]))
    ok("删除片段", cliplib.remove(rec["id"]))
    ok("删除后索引里没有", cliplib.get(rec["id"]) is None)
    ok("删除后文件已清理", not os.path.isfile(dead_path))
    ok("删除后列表少一条", all(c["id"] != rec["id"] for c in cliplib.list_clips()))

    # ---------------- _FrameWriter 限长队列 ----------------
    import numpy as np
    vpath = os.path.join(_TMP, "writer.mp4")
    fw = recorder._FrameWriter(vpath, 10, maxsize=3)
    ok("队列深度受控", fw.q.maxsize == 3)
    fw.start()
    frame_arr = np.zeros((120, 160, 3), dtype=np.uint8)
    pushed = dropped = 0
    # 疯狂推 60 帧但不睡：队列满就必须丢，而不是把调用方卡死
    t0 = time.time()
    for i in range(60):
        frame_arr[:, :, 0] = (i * 4) % 255
        if fw.push(frame_arr):
            pushed += 1
        else:
            dropped += 1
    cost = time.time() - t0
    ok("队列满时丢帧而不是阻塞", dropped > 0, "pushed=%d dropped=%d" % (pushed, dropped))
    ok("推 60 帧耗时极短（<2s）", cost < 2.0, "%.2fs" % cost)
    fw.close()
    ok("写盘线程已退出", not fw.is_alive())
    wi = media.probe_video(vpath)
    ok("落盘帧数与统计一致", fw.frames >= 1 and abs(wi["seconds"] * 10
                                                - fw.frames) <= 3,
       "frames=%d dur=%.2f" % (fw.frames, wi["seconds"]))
    ok("丢帧计数被记录", fw.dropped == dropped, "%d/%d" % (fw.dropped, dropped))

    # 队列深度 6（默认）时正常节奏不丢帧
    vpath2 = os.path.join(_TMP, "writer2.mp4")
    fw2 = recorder._FrameWriter(vpath2, 10)
    fw2.start()
    for i in range(20):
        frame_arr[:, :, 1] = (i * 8) % 255
        fw2.push(frame_arr)
        time.sleep(0.03)
    fw2.close()
    ok("正常节奏 20 帧全部落盘", fw2.frames == 20, fw2.frames)
    ok("正常节奏不丢帧", fw2.dropped == 0, fw2.dropped)

    # ---------------- _AudioTap 流式写盘 ----------------
    tap = recorder._AudioTap()
    wav = os.path.join(_TMP, "tap.wav")
    if tap.start(wav):
        time.sleep(0.8)
        sec = tap.stop()
        ok("音频边录边写盘", os.path.isfile(wav) and os.path.getsize(wav) > 1000,
           os.path.getsize(wav) if os.path.isfile(wav) else -1)
        ok("音频时长合理", 0.2 < sec < 3.0, sec)
        ok("wav 头时长与统计一致",
           abs(media.wav_seconds(wav) - sec) < 0.3, media.wav_seconds(wav))
    else:
        print("  --   没有麦克风，跳过音频用例：%s" % tap.error)

    return report()


def report():
    print("\n===== %d 通过 / %d 失败 =====" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  FAIL:", f)
        return 1
    shutil.rmtree(_TMP, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
