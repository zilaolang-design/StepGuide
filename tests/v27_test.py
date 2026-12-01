# -*- coding: utf-8 -*-
"""v2.7 四件套回归：
1. 录屏点击换页：静默窗口里的**每一次点击**都进步骤图（多次点击展示）
2. 录屏现场步骤（抓拍/换页）按事件时刻切讲解录音（每页一段）
3. 快捷键全可配置：settings 有「录屏中抓拍」行、编辑器读 hotkeys.clip_snap、
   字母类抓拍键能被识别、悬浮条提示跟随配置
4. AI 提炼步骤名：支持单页/多页/全部（范围外的返回一律丢弃）
"""
import json
import os
import sys
import tempfile
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_v27_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import storage, voice  # noqa: E402
from app.core.recorder import ClipRecorder  # noqa: E402

FAILS = []
APP = QApplication.instance() or QApplication([])


def check(label, ok, extra=""):
    print("  %-52s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def make_guide(nsteps=3):
    g = storage.Guide(name="v27", category="__test__")
    g.save()
    for i in range(nsteps):
        img = Image.new("RGB", (800, 450), (240, 242, 245))
        d = ImageDraw.Draw(img)
        d.text((40, 60), "page %d" % (i + 1), fill=(60, 70, 80))
        fn = g.unique_step_file()
        raw = g.raw_of(fn) if hasattr(g, "raw_of") else g.raw_name_of(fn)
        img.save(os.path.join(g.steps_dir, raw), "PNG")
        img.save(os.path.join(g.steps_dir, fn), "PNG")
        g.steps.append(storage.Step(
            idx=i + 1, image=fn, title="步骤 %d" % (i + 1), raw=raw,
            canvas={"w": 1920, "h": 1080, "bg": "#ffffff"},
            shot_box=[160, 90, 1600, 900]))
    g.save()
    return g


# ============ 1. 多次点击 ============
print("[1] 录屏点击换页：多次点击展示")
rec = ClipRecorder()
rec._track = True
rec._events = []
rec._clicks.clear()
rec._last_sig = None
mon = {"left": 100, "top": 50, "width": 800, "height": 450}

got = []
got_same = []
rec.page_changed.connect(lambda img, rels: got.append(rels))
rec.page_clicked.connect(lambda img, rels: got_same.append(rels))

img0 = Image.new("RGB", (800, 450), (250, 250, 250))
img1 = Image.new("RGB", (800, 450), (60, 120, 200))

# v2.11.4 起 _clicks 是 (ts, x, y, btn) 四元组，rels 是 [x, y, btn]
rec._clicks.append((1.0, 200, 150, "left"))
rec._check_page(img0, mon, 0.0)
check("第一帧只当基准，不发步骤", got == [] and got_same == [])

rec._clicks.append((2.0, 300, 160, "left"))
rec._check_page(img0, mon, 0.0)
check("页面没变 → 发同页点击（不换页）",
      got == [] and len(got_same) == 1
      and got_same[0] == [[200, 110, "left"]], (got, got_same))
check("同页点击事件记为 click",
      rec._events and rec._events[-1][1] == "click", rec._events)

# 同一批（0.5s 静默窗口内）多次点击 + 换页 → 全部发出（含混合鼠标键）
rec._clicks.extend([(3.0, 120, 200, "left"),
                    (3.2, 340, 260, "right"),
                    (3.4, 500, 300, "middle")])
rec._check_page(img1, mon, 0.0)
check("换页时发出全部 3 个点击位置", len(got) == 1 and len(got[0]) == 3,
      got)
if got:
    check("坐标换算成帧内坐标（减屏幕原点）",
          got[0] == [[20, 150, "left"], [240, 210, "right"],
                     [400, 250, "middle"]], got[0])
    check("鼠标键名跟着 rels 透传",
          [p[2] for p in got[0]] == ["left", "right", "middle"], got[0])
check("点击已消费（不重复发）", not rec._clicks)
check("换页事件改记为 page",
      rec._events[-1][1] == "page", rec._events)

# ============ 1b. 编辑器把多点画成编号 ============
from app.ui.editor import StepEditor  # noqa: E402

g = make_guide()
ed = StepEditor(g.guid, host=None)
gg = ed.guide                       # 编辑器内部 reload 后的对象，断言要用它
got_steps = []
gg.insert_step = lambda row, st, _orig=gg.insert_step: (
    got_steps.append((row, st)), _orig(row, st))[1]
ed._clip_insert_row = 3
ed._clip_live = []
ed._on_clip_page(img1, [[20, 150], [240, 210], [400, 250]])
row, st = got_steps[-1]
check("现场步骤挂了 3 个编号点击",
      len(st.clicks) == 3 and [c["n"] for c in st.clicks] == [1, 2, 3],
      st.clicks)
check("主点击是第 1 个", list(st.click) == [20, 150], st.click)
check("标注图真的画了 3 个标识", os.path.isfile(gg.image_path(st)))

# ---- 同页点击：先建成一步，再逐次合并编号 ----
gg2 = ed.guide
check("现场步骤成为当前页（同页点击并入它）", ed._clip_page_row == 3,
      ed._clip_page_row)
img_same = Image.new("RGB", (800, 450), (60, 120, 200))
ed._on_clip_click(img_same, [[60, 80]])          # 同页第 2 次点击
st3 = gg2.steps[3]
check("同页点击并入现有步骤（不新建）",
      len(gg2.steps) == 4 and len(st3.clicks) == 4, len(st3.clicks))
check("编号接着排（本页第 4 个）",
      [c["n"] for c in st3.clicks] == [1, 2, 3, 4],
      [c["n"] for c in st3.clicks])
img_after = Image.open(gg2.image_path(st3))
check("成品图已重新烘焙（带新标识）", img_after.size == img_same.size)
ed._on_clip_click(img_same, [[70, 90]])          # 同页第 3 次点击
check("再次同页点击继续叠加",
      len(gg2.steps[3].clicks) == 5 and gg2.steps[3].clicks[-1]["n"] == 5,
      len(gg2.steps[3].clicks))
ed.close()

# ============ 2. 现场步骤切讲解录音 ============
print("[2] 录屏现场步骤按事件切讲解录音")
g = make_guide(4)
ed = StepEditor(g.guid, host=None)
gg = ed.guide
ed._clip_live = [1, 2]          # 两个现场步骤（行号 1、2）
t0 = time.time()
ed._clip_events = [t0 + 1.0, t0 + 2.0]   # 编辑器自己记的创建时刻

os.makedirs(gg.clips_dir, exist_ok=True)
wav_path = os.path.join(gg.clips_dir, "test_voice.wav")
with wave.open(wav_path, "wb") as wf:
    wf.setnchannels(voice.CHANNELS)
    wf.setsampwidth(voice.SAMPWIDTH)
    wf.setframerate(voice.SAMPLE_RATE)
    wf.writeframes(b"\x00\x01" * voice.SAMPLE_RATE * 3)   # 3 秒

info = {"voice_wav": wav_path, "has_audio": True,
        "audio_started": t0, "dir": gg.clips_dir}
ed._attach_step_voices(info)

s1, s2 = gg.steps[1], gg.steps[2]
check("步骤 2 拿到录音", bool(s1.voice) and os.path.isfile(gg.voice_path(s1.voice)),
      (s1.voice, s1.voice_dur))
check("步骤 3 拿到录音", bool(s2.voice) and os.path.isfile(gg.voice_path(s2.voice)),
      (s2.voice, s2.voice_dur))
check("步骤 2 的段是 0~1s（创建前的讲解归它）",
      abs((s1.voice_dur or 0) - 1.0) < 0.05, s1.voice_dur)
check("步骤 3 的段是 1~2s",
      abs((s2.voice_dur or 0) - 1.0) < 0.05, s2.voice_dur)
check("步骤 1/4（非现场步骤）没有录音",
      not gg.steps[0].voice and not gg.steps[3].voice)
check("切完整条 wav 已删（音轨已进 mp4）", not os.path.isfile(wav_path))
check("guide 已保存（voice 落盘）",
      bool(storage.Guide.load(gg.guid).steps[1].voice))
ed.close()

# ============ 3. 快捷键全可配置 ============
print("[3] 快捷键全可配置")
cfg = storage.load_config()
cfg.setdefault("hotkeys", {})
cfg["hotkeys"]["clip_snap"] = "d"
storage.save_config(cfg)

src = open(os.path.join(ROOT, "app", "ui", "main_window.py"),
           encoding="utf-8").read()
check("设置页有「录屏中抓拍」可改", "clip_snap" in src and "录屏中抓拍成新步骤" in src)
src_e = open(os.path.join(ROOT, "app", "ui", "editor.py"),
             encoding="utf-8").read()
check("编辑器录屏抓拍键读 hotkeys.clip_snap", '"clip_snap"' in src_e)
src_r = open(os.path.join(ROOT, "app", "core", "recorder.py"),
             encoding="utf-8").read()
check("字母/数字抓拍键可识别（KeyCode.from_char）",
      "KeyCode.from_char" in src_r)

from app.ui.overlay import RecordOverlay  # noqa: E402
ov = RecordOverlay()
ov.set_keys("f2", "f3", "f4")
check("悬浮条提示跟随配置的键", "F2 抓拍" in ov.tip.text() and "F4 结束" in ov.tip.text())
ov.set_paused(True)
ov.set_paused(False)
check("暂停恢复后提示仍是配置的键", "F2 抓拍" in ov.tip.text())
ov.close()

# ============ 4. AI 提炼步骤名：单页/多页/全部 ============
print("[4] AI 提炼步骤名按范围")


class _Handler(BaseHTTPRequestHandler):

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) or b"{}"
        try:
            payload = json.loads(raw)
        except Exception:
            payload = {}
        srv = self.server
        srv.seen.append(payload)
        body = json.dumps({"id": "mock", "object": "chat.completion",
                           "choices": [{"index": 0,
                                        "message": {"role": "assistant",
                                                    "content": srv.content}}]},
                          ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class MockServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.seen = []
        self.content = "{}"

    @property
    def base(self):
        return "http://127.0.0.1:%d/v1" % self.server_port


SRV = MockServer()
threading.Thread(target=SRV.serve_forever, daemon=True).start()

from app.ui.ai_widgets import job_titles  # noqa: E402


class DummyWorker:
    stop_flag = False

    def gauge(self, *a):
        return False


cfg = storage.load_config()
cfg.update({"ai_enabled": True, "ai_provider": "custom",
            "ai_base_url": SRV.base, "ai_api_key": "sk-test-123",
            "ai_model": "mock-model", "ai_temperature": 0.2,
            "ai_vision": False})
storage.save_config(cfg)

g = make_guide(3)
for i, t in enumerate(["第 1 步", "第 2 步", "第 3 步"]):
    g.steps[i].title = t
    g.steps[i].caption = "说明 %d" % (i + 1)
g.save()

# 全部：3 步都进上下文
SRV.content = json.dumps({"titles": [{"idx": 1, "title": "A1"},
                                     {"idx": 2, "title": "A2"},
                                     {"idx": 3, "title": "A3"}]},
                         ensure_ascii=False)
res = job_titles(g)(DummyWorker())
check("全部提炼：3 步全在提案里", len(res["items"]) == 3, res["items"])
body = SRV.seen[0]["messages"][1]["content"]
check("全部提炼上下文含全部步骤", all(("说明 %d" % i) in body for i in (1, 2, 3)))

# 单页：只给第 2 页
SRV.seen.clear()
SRV.content = json.dumps({"titles": [{"idx": 2, "title": "B2"},
                                     {"idx": 1, "title": "越权的应丢弃"}]},
                         ensure_ascii=False)
res = job_titles(g, rows=[1])(DummyWorker())
check("单页提炼：只返回该页", len(res["items"]) == 1
      and res["items"][0]["idx"] == 1 and res["items"][0]["title"] == "B2",
      res["items"])
body = SRV.seen[0]["messages"][1]["content"]
check("单页上下文只有这一步", "说明 2" in body and "说明 1" not in body)

# 多页：给第 1、3 页，模型答了范围外的第 2 页
SRV.seen.clear()
SRV.content = json.dumps({"titles": [{"idx": 1, "title": "C1"},
                                     {"idx": 3, "title": "C3"},
                                     {"idx": 2, "title": "范围外丢弃"}]},
                         ensure_ascii=False)
res = job_titles(g, rows=[0, 2])(DummyWorker())
rows_out = sorted(it["idx"] for it in res["items"])
check("多页提炼：只留范围内的两页", rows_out == [0, 2], res["items"])
body = SRV.seen[0]["messages"][1]["content"]
check("多页上下文只含这两步", "说明 1" in body and "说明 3" in body
      and "说明 2" not in body)

# ============ 5. 暂停反馈 + 静音音频不保留 + 窗口最小化 ============
print("[5] 暂停反馈 / 静音检测 / 窗口最小化")
from app.core.recorder import _AudioTap, _SILENCE_PEAK  # noqa: E402

tap = _AudioTap()
tap._note_peak(b"\x00\x00" * 64)                      # 全零=静音
check("静音采样峰值低于噪声门", tap.peak < _SILENCE_PEAK, tap.peak)
tap2 = _AudioTap()
tap2._note_peak((b"\x00\x40" + b"\x00\x00" * 63) * 2)  # 有声（0x4000≈0.25 幅度）
check("有声采样峰值超过噪声门", tap2.peak >= _SILENCE_PEAK, tap2.peak)
src_r = open(os.path.join(ROOT, "app", "core", "recorder.py"),
             encoding="utf-8").read()
check("收尾时静音→跳过合成音轨", "silent" in src_r and "_SILENCE_PEAK" in src_r)

ed = StepEditor(g.guid, host=None)
rec = ed.recorder
rec.running = True
ed.clip_bar.set_tip("F7 抓拍成新步骤 · 「暂停」冻结计时 · 点「结束」停止")
ed.clip_bar.btn_pause.click()
check("暂停后按钮变「继续」、提示明确", ed.clip_bar.btn_pause.text() == "继续"
      and "已暂停" in ed.clip_bar.tip.text(),
      (ed.clip_bar.btn_pause.text(), ed.clip_bar.tip.text()))
ed.clip_bar.btn_pause.click()                          # 双击场景：第一次生效
ed.clip_bar.btn_pause.click()                          # 0.3s 内的第二下应被忽略
check("连点两下不会立刻反转（去抖）",
      ed.clip_bar.btn_pause.text() == "继续" and rec.is_paused,
      (ed.clip_bar.btn_pause.text(), rec.is_paused))
ed.clip_bar.reset_pause()
check("复位后按钮回「暂停」、提示还原", ed.clip_bar.btn_pause.text() == "暂停"
      and "F7 抓拍" in ed.clip_bar.tip.text(), ed.clip_bar.tip.text())
src_e = open(os.path.join(ROOT, "app", "ui", "editor.py"),
             encoding="utf-8").read()
check("开始录制时窗口自动最小化（编辑器+主窗口）",
      "showMinimized" in src_e and "host.showMinimized" in src_e)
rec.running = False
ed.close()

print()
if FAILS:
    print("==== %d 项失败 ====" % len(FAILS))
    for f in FAILS:
        print("  FAIL:", f)
    sys.exit(1)
print("ALL OK")
