# -*- coding: utf-8 -*-
"""实证：录出来的视频里确实有光标（同一屏，关 / 开各录一段，抽帧对比）。"""
import os, subprocess, sys, tempfile, time
sys.path.insert(0, ".")
TMP = tempfile.mkdtemp(prefix="sg_curvid_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw, ImageFont
from PySide6.QtWidgets import QApplication
from app.core import cursor, media, recorder, storage

APP = QApplication.instance() or QApplication([])
g = storage.Guide(name="光标视频验证", category="__test__"); g.save()

def rec(with_cursor, tag):
    r = recorder.ClipRecorder()
    r.start(g, 2, 10, "mp4", audio=False, cursor=with_cursor)
    t0 = time.time()
    while r.running and time.time() - t0 < 30:
        APP.processEvents(); time.sleep(0.05)
    files = sorted([f for f in os.listdir(g.clips_dir) if f.endswith(".mp4")])
    return os.path.join(g.clips_dir, files[-1])

def grab_frame(video, out):
    ff = media.ffmpeg_exe()
    subprocess.run([ff, "-y", "-loglevel", "error", "-ss", "0.4", "-i", video,
                    "-frames:v", "1", out], check=True)
    return Image.open(out).convert("RGB")

pos = cursor.position() or (900, 500)
print("光标位置", pos)
v_off = rec(False, "off")
off = grab_frame(v_off, os.path.join(TMP, "off.png"))
v_on = rec(True, "on")
on = grab_frame(v_on, os.path.join(TMP, "on.png"))
print("两段视频:", os.path.basename(v_off), os.path.basename(v_on), off.size, on.size)

box = (max(0, pos[0] - 90), max(0, pos[1] - 90),
       min(off.width, pos[0] + 90), min(off.height, pos[1] + 90))
a = off.crop(box); b = on.crop(box)
k = 3
a = a.resize((a.width * k, a.height * k), Image.LANCZOS)
b = b.resize((b.width * k, b.height * k), Image.LANCZOS)
W = a.width + b.width + 20
out = Image.new("RGB", (W, a.height + 32), (255, 255, 255))
bar = Image.new("RGB", (W, 32), (24, 28, 34))
f = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 17)
d = ImageDraw.Draw(bar)
d.text((10, 6), "关掉光标（老样子）", font=f, fill=(240, 244, 248))
d.text((a.width + 30, 6), "现在：光标 + 点击高亮", font=f, fill=(240, 244, 248))
out.paste(bar, (0, 0)); out.paste(a, (0, 32)); out.paste(b, (a.width + 20, 32))
out.save("tests/_clip_cursor_proof.png")

def dark(im):
    return sum(1 for p in im.getdata() if sum(p) < 330)
print("暗像素 关=%d 开=%d" % (dark(a), dark(b)))
print("saved tests/_clip_cursor_proof.png")
