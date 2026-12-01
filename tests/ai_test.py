# -*- coding: utf-8 -*-
"""AI 助手功能测试（本地 mock 服务器，全程不依赖真实网络）。

用 http.server 在本机随机端口模拟 OpenAI 兼容的 /chat/completions，
覆盖：配置解析（预设补全/夹取/视觉与门）/ chat 重试与错误翻译 /
JSON 容错解析 / 单页润色 / 教程摘要 / 重复页预筛与 AI 确认 /
预览对话框勾选 / AiWorker 线程成功与失败两条路。

跑法：.venv/Scripts/python.exe tests/ai_test.py
全部通过打印 "ALL OK"。
"""
import base64
import io
import json
import os
import sys
import tempfile
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_TMP = tempfile.mkdtemp(prefix="sg_ai_")
os.environ["HOME"] = _TMP
os.environ["USERPROFILE"] = _TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image, ImageDraw                                # noqa: E402
from PySide6.QtCore import Qt                                   # noqa: E402
from PySide6.QtWidgets import QApplication                      # noqa: E402

from app.core import ai, ai_docs, asr, exporters, storage       # noqa: E402
from app.ui.ai_widgets import (AiPreviewDialog, AiWorker,       # noqa: E402
                               duplicate_candidates, job_chapters,
                               job_clean, job_dedup, job_polish, job_quiz,
                               job_review, job_summary, job_titles,
                               job_transcribe)

OK = 0
FAIL = 0


def ok(cond, name, extra=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("  ok   %s%s" % (name, ("  ← " + str(extra)) if extra != "" else ""))
    else:
        FAIL += 1
        print("  FAIL %s%s" % (name, ("  ← " + str(extra)) if extra != "" else ""))


# ==================================================================
# 本地 mock 服务器：模拟 OpenAI 兼容 /chat/completions
# ==================================================================
class _Handler(BaseHTTPRequestHandler):

    def log_message(self, *a):        # 静音
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) or b"{}"
        srv = self.server
        try:
            payload = json.loads(raw)
        except Exception:
            payload = {}
        if self.path.rstrip("/").endswith("/audio/transcriptions"):
            srv.asr_count += 1
            srv.asr_seen.append(raw)
            self._reply_asr(srv)
            return
        srv.count += 1
        srv.seen.append(payload)
        srv.last_auth = self.headers.get("Authorization") or ""
        self._reply(srv.mode, payload)

    def _reply_asr(self, srv):
        def send(code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        mode = srv.asr_mode
        if mode == "unauthorized":
            send(401, {"error": {"message": "bad key"}})
        elif mode == "rate":
            send(429, {"error": {"message": "quota"}})
        elif mode == "empty":
            send(200, {"text": ""})
        else:
            send(200, {"text": srv.asr_text})

    def _reply(self, mode, payload):
        srv = self.server

        def send(code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def good(content):
            send(200, {"id": "mock", "object": "chat.completion",
                       "choices": [{"index": 0,
                                    "message": {"role": "assistant",
                                                "content": content}}]})

        if mode == "unauthorized":
            send(401, {"error": {"message": "Incorrect API key"}})
        elif mode == "rate":
            send(429, {"error": {"message": "insufficient balance"}})
        elif mode == "flaky":
            if srv.count <= srv.fail_n:
                send(500, {"error": {"message": "internal boom"}})
            else:
                good(srv.next_content())
        elif mode == "nojsonformat":
            # 带 response_format 就报 400（老接口不认识 json_mode）
            if "response_format" in payload:
                send(400, {"error": {"message": "response_format is not supported"}})
            else:
                good(srv.next_content())
        elif mode == "badformat":
            send(200, {"error": "unknown response shape"})
        elif mode == "empty":
            good("   ")
        else:                                     # ok / fence / noisy
            c = srv.next_content()
            if mode == "fence":
                c = "```json\n%s\n```" % c
            elif mode == "noisy":
                c = "好的，下面是整理结果：\n%s\n如有问题请告诉我。" % c
            good(c)


class MockServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.mode = "ok"
        self.count = 0
        self.fail_n = 0
        self.seen = []                # 依次收到的请求 payload
        self.last_auth = ""
        self.contents = []            # 依次取用的回复正文（JSON 字符串）
        self.default_content = json.dumps({"title": "默认标题",
                                           "caption": "默认说明。"},
                                          ensure_ascii=False)
        # ---- 语音识别（/audio/transcriptions） ----
        self.asr_mode = "ok"
        self.asr_text = "这是识别出来的讲解文字"
        self.asr_count = 0
        self.asr_seen = []

    def next_content(self):
        return self.contents.pop(0) if self.contents else self.default_content

    @property
    def base(self):
        return "http://127.0.0.1:%d/v1" % self.server_port

    def reset(self, mode="ok"):
        self.mode = mode
        self.count = 0
        self.fail_n = 0
        self.seen = []
        self.contents = []

    def reset_asr(self, mode="ok"):
        self.asr_mode = mode
        self.asr_count = 0
        self.asr_seen = []


SRV = MockServer()
threading.Thread(target=SRV.serve_forever, daemon=True).start()


def mcfg(**over):
    """指向 mock 服务器的 custom 服务商配置。"""
    c = {"ai_enabled": True, "ai_provider": "custom",
         "ai_base_url": SRV.base, "ai_api_key": "sk-test-123",
         "ai_model": "mock-model", "ai_temperature": 0.2, "ai_vision": False}
    c.update(over)
    return c


def acfg(**over):
    """指向 mock 服务器的语音识别配置（独立模式，不复用 AI 助手）。"""
    c = {"asr_engine": "api", "asr_use_ai": False, "asr_provider": "custom",
         "asr_base_url": SRV.base, "asr_api_key": "sk-asr-1",
         "asr_model": "whisper-mock", "asr_lang": "zh",
         "asr_hint": "压铸, 料管, 模流分析"}
    c.update(over)
    return c


def _make_wav(path, seconds=0.2, rate=16000):
    """生成一段静音 wav（够 multipart 上传与识别调用）。"""
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x00\x00" * int(rate * seconds))


class DummyWorker:
    """job_* 闭包的最小 worker（不启动线程，直接同步跑）。"""
    stop_flag = False

    def gauge(self, done, total, text=""):
        return False


# ==================================================================
# 测试素材
# ==================================================================
def make_shot(path, text, w=640, h=360, shift=0):
    img = Image.new("RGB", (w, h), (245, 246, 248))
    d = ImageDraw.Draw(img)
    d.text((30, 30), text, fill=(30, 30, 30))
    # 左下角色块随 shift 移动：shift 不同 → 指纹差异明显（超过 tol=0.002）
    d.rectangle([20 + shift, h - 60, 60 + shift, h - 20], fill=(200, 60, 60))
    img.save(path)


def make_guide(n=2, same_pair=False, titles=None):
    """造一份带截图的临时教程；same_pair=True 时前两页画面完全一样。"""
    g = storage.Guide(name="AI 测试教程", category="__test__")
    g.save()
    for i in range(n):
        name = "step_%03d.png" % (i + 1)
        text = ("第 1 页" if (same_pair and i == 1) else "第 %d 页" % (i + 1))
        shift = 0 if (same_pair and i == 1) else 40 * i
        make_shot(os.path.join(g.steps_dir, name), text, shift=shift)
        t = titles[i] if titles else "标题%d" % (i + 1)
        st = storage.Step(idx=i + 1, image=name, title=t,
                          caption="说明%d，操作要点。" % (i + 1), clicks=[],
                          canvas={"w": 640, "h": 360, "bg": "#ffffff"},
                          shot_box=[0, 0, 640, 360])
        g.add_step(st)
    g.save()
    return g


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    app.processEvents()           # AiPreviewDialog 需要 QApplication 存在

    print("=" * 66)
    print("AI 助手 测试（mock 服务器 @ %s）" % SRV.base)
    print("=" * 66)

    # ---------- 1. 配置解析 ----------
    print("\n[1] ai_cfg 配置解析")
    c = ai.ai_cfg({})
    ok(c["ai_provider"] == "deepseek", "缺省厂商 deepseek", c["ai_provider"])
    ok(c["ai_base_url"] == ai.PROVIDERS["deepseek"][1], "预设地址自动补全", c["ai_base_url"])
    ok(c["ai_model"] == ai.PROVIDERS["deepseek"][2], "预设模型自动补全", c["ai_model"])
    ok(c["supports_vision"] is False and c["ai_vision"] is False,
       "DeepSeek 不支持看图 → 视觉与门关掉")
    c = ai.ai_cfg(mcfg(ai_vision=True))
    ok(c["ai_vision"] is True and c["supports_vision"] is True,
       "custom + 允许看图 → 视觉开启")
    c = ai.ai_cfg(mcfg(ai_temperature=9))
    ok(c["ai_temperature"] == 1.5, "温度上夹 1.5", c["ai_temperature"])
    c = ai.ai_cfg(mcfg(ai_temperature=-3))
    ok(c["ai_temperature"] == 0.0, "温度下夹 0.0", c["ai_temperature"])
    c = ai.ai_cfg(mcfg(ai_temperature="abc"))
    ok(c["ai_temperature"] == 0.3, "温度非法回 0.3", c["ai_temperature"])
    c = ai.ai_cfg(mcfg(ai_max_image_px=100))
    ok(c["ai_max_image_px"] == 480, "图片宽度下夹 480", c["ai_max_image_px"])
    c = ai.ai_cfg(mcfg(ai_max_image_px=9999))
    ok(c["ai_max_image_px"] == 2048, "图片宽度上夹 2048", c["ai_max_image_px"])
    c = ai.ai_cfg(mcfg(ai_provider="no-such"))
    ok(c["ai_provider"] == "deepseek", "未知厂商回退 deepseek", c["ai_provider"])
    ok(not ai.is_ready({"ai_enabled": False}), "未开启 → 不 ready")
    ok("开启" in ai.ready_reason({"ai_enabled": False}), "未开启原因提示")
    ok("Key" in ai.ready_reason(mcfg(ai_provider="deepseek",
                                     ai_api_key="")),
       "DeepSeek 缺 Key 原因提示")
    ok(ai.ready_reason(mcfg()) == "", "custom 不强制 Key")
    ok(ai.is_ready(mcfg()), "mock 配置 ready")

    # ---------- 2. parse_json 容错解析 ----------
    print("\n[2] parse_json 容错解析")
    d = ai.parse_json('{"title":"T","caption":"C"}')
    ok(d == {"title": "T", "caption": "C"}, "纯 JSON")
    d = ai.parse_json('```json\n{"title":"T2","caption":"C2"}\n```')
    ok(d.get("title") == "T2", "剥 ``` 围栏")
    d = ai.parse_json('好的，结果如下：\n{"title":"T3","caption":"含}花括号"}\n以上。')
    ok(d.get("title") == "T3" and d.get("caption") == "含}花括号",
       "前后杂文 + 字符串里带闭括号也能截对")
    d = ai.parse_json('前言 [1, 2, 3] 后记')
    ok(d == [1, 2, 3], "数组也能截")
    try:
        ai.parse_json("完全不是 JSON")
        ok(False, "非 JSON 抛 AIError")
    except ai.AIError:
        ok(True, "非 JSON 抛 AIError")
    try:
        ai.parse_json("")
        ok(False, "空串抛 AIError")
    except ai.AIError:
        ok(True, "空串抛 AIError")

    # ---------- 3. chat 基本行为 ----------
    print("\n[3] chat 请求 / 重试 / 错误翻译")
    SRV.reset("ok")
    SRV.contents = ["你好，我是模型"]
    txt = ai.chat([{"role": "user", "content": "在吗"}], cfg=mcfg(), retries=0)
    ok(txt == "你好，我是模型", "正常返回", txt)
    ok(SRV.count == 1, "只发了一次请求", SRV.count)
    ok(SRV.last_auth == "Bearer sk-test-123", "带 Authorization 头", SRV.last_auth)
    ok(SRV.seen[0]["model"] == "mock-model", "payload 带模型名")
    ok(abs(SRV.seen[0]["temperature"] - 0.2) < 1e-6, "payload 带温度")

    SRV.reset("unauthorized")
    try:
        ai.chat([{"role": "user", "content": "x"}], cfg=mcfg(), retries=2)
        ok(False, "401 抛 AIError")
    except ai.AIError as e:
        ok("401" in str(e), "401 抛 AIError", str(e)[:40])
    ok(SRV.count == 1, "401 不重试", SRV.count)

    SRV.reset("rate")
    try:
        ai.chat([{"role": "user", "content": "x"}], cfg=mcfg(), retries=2)
        ok(False, "429 抛 AIError")
    except ai.AIError as e:
        ok("429" in str(e), "429 抛 AIError", str(e)[:40])
    ok(SRV.count == 1, "429 不重试", SRV.count)

    SRV.reset("flaky")
    SRV.fail_n = 1
    SRV.contents = ["第二次成功"]
    txt = ai.chat([{"role": "user", "content": "x"}], cfg=mcfg(), retries=1)
    ok(txt == "第二次成功" and SRV.count == 2, "500 后自动重试成功", SRV.count)

    SRV.reset("flaky")
    SRV.fail_n = 3
    try:
        ai.chat([{"role": "user", "content": "x"}], cfg=mcfg(), retries=1)
        ok(False, "重试耗尽抛 AIError")
    except ai.AIError as e:
        ok("500" in str(e), "重试耗尽抛 AIError", str(e)[:40])
    ok(SRV.count == 2, "重试次数正确（1+1）", SRV.count)

    SRV.reset("nojsonformat")
    SRV.contents = ['{"ok":1}']
    txt = ai.chat([{"role": "user", "content": "x"}], cfg=mcfg(),
                  json_mode=True, retries=2)
    ok(txt == '{"ok":1}' and SRV.count == 2,
       "json_mode 不被支持 → 去掉 response_format 重发", SRV.count)
    ok("response_format" in SRV.seen[0] and "response_format" not in SRV.seen[1],
       "第二次请求不再带 response_format")

    SRV.reset("badformat")
    try:
        ai.chat([{"role": "user", "content": "x"}], cfg=mcfg(), retries=1)
        ok(False, "返回格式不认识抛 AIError")
    except ai.AIError as e:
        ok("格式不认识" in str(e), "返回格式不认识抛 AIError", str(e)[:40])
    ok(SRV.count == 1, "格式错误不重试", SRV.count)

    SRV.reset("empty")
    try:
        ai.chat([{"role": "user", "content": "x"}], cfg=mcfg(), retries=0)
        ok(False, "空回复抛 AIError")
    except ai.AIError as e:
        ok("空" in str(e), "空回复抛 AIError", str(e)[:40])

    try:
        ai.chat([{"role": "user", "content": "x"}],
                cfg=mcfg(ai_enabled=False), retries=0)
        ok(False, "未配置抛 AIError")
    except ai.AIError as e:
        ok("开启" in str(e), "未配置抛 AIError（人话）", str(e)[:40])

    # ---------- 4. image_content ----------
    print("\n[4] image_content 视觉消息")
    big = os.path.join(_TMP, "big.png")
    make_shot(big, "宽 2000 的截图", w=2000, h=500)
    frag = ai.image_content(big, max_px=800)
    ok(frag["type"] == "image_url", "片段类型 image_url")
    url = frag["image_url"]["url"]
    ok(url.startswith("data:image/jpeg;base64,"), "data url 前缀")
    img = Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1])))
    ok(img.width == 800, "宽度压到 800", img.size)

    # ---------- 5. job_polish 单页润色 ----------
    print("\n[5] job_polish 润色")
    # job_* 闭包内部用全局配置（storage.load_config），先把 AI 配置写进临时 HOME
    storage.save_config(mcfg())
    g = make_guide(2)
    SRV.reset("ok")
    SRV.contents = [
        json.dumps({"title": "AI 写的标题", "caption": "AI 写的说明。"},
                   ensure_ascii=False),
        json.dumps({"title": "标题2", "caption": "说明2，操作要点。"},
                   ensure_ascii=False),
    ]
    res = job_polish(g, [0, 1], "standard", False)(DummyWorker())
    ok(res["kind"] == "polish" and len(res["items"]) == 2, "两页都出提案")
    it0, it1 = res["items"]
    ok(it0["title"] == "AI 写的标题" and it0["changed"] is True,
       "第 1 页有改动", it0["title"])
    ok(it0["old_title"] == "标题1", "保留旧标题供预览对比", it0["old_title"])
    ok(it1["changed"] is False and it1["title"] == "标题2",
       "模型原样返回 → changed=False")
    ok(isinstance(SRV.seen[0]["messages"][1]["content"], str),
       "关看图 → 纯文本消息")
    ok(SRV.seen[0]["messages"][0]["role"] == "system", "带 system 提示词")

    w = DummyWorker()
    w.stop_flag = True
    SRV.reset("ok")
    res = job_polish(g, [0, 1], "standard", False)(w)
    ok(res["items"] == [] and res["stopped"] is True, "stop_flag → 立即收工")

    SRV.reset("ok")
    SRV.contents = ["这不是 JSON，抱歉"]
    try:
        job_polish(g, [0], "standard", False)(DummyWorker())
        ok(False, "模型返回非 JSON → 抛 AIError")
    except ai.AIError:
        ok(True, "模型返回非 JSON → 抛 AIError")

    # ---------- 6. job_summary 教程摘要 ----------
    print("\n[6] job_summary 教程摘要")
    SRV.reset("ok")
    SRV.contents = [json.dumps({"summary": "这份教程演示了两个步骤的操作流程。"},
                               ensure_ascii=False)]
    res = job_summary(g)(DummyWorker())
    ok(res["kind"] == "summary" and res["summary"].startswith("这份教程"),
       "摘要把关", res["summary"][:20])
    ok("AI 测试教程" in SRV.seen[0]["messages"][1]["content"],
       "请求里带教程名与步骤清单")

    # ---------- 7. duplicate_candidates + job_dedup ----------
    print("\n[7] 重复页预筛与 AI 确认")
    g2 = make_guide(3, same_pair=True)
    pairs = duplicate_candidates(g2)
    ok(pairs == [(0, 1)], "前两页画面相同 → 疑似重复", pairs)
    SRV.reset("ok")
    SRV.contents = [json.dumps(
        {"groups": [{"same": True, "title": "合并后的标题",
                     "caption": "合并后的说明。", "reason": "完全重复的动作"}]},
        ensure_ascii=False)]
    res = job_dedup(g2, pairs)(DummyWorker())
    ok(res["kind"] == "dedup" and len(res["items"]) == 1, "AI 确认可合并")
    it = res["items"][0]
    ok(it["idx"] == 0 and it["dup_idx"] == 1 and it["changed"] is True,
       "提案指向 0/1 页", (it["idx"], it["dup_idx"]))
    ok(it["title"] == "合并后的标题" and it["reason"] == "完全重复的动作",
       "带合并标题与原因")

    # 画面不同的页不会入围
    g3 = make_guide(2)
    ok(duplicate_candidates(g3) == [], "画面不同 → 不算疑似重复")

    # ---------- 8. AiPreviewDialog 预览对话框 ----------
    print("\n[8] AiPreviewDialog 预览勾选")
    items = [
        {"idx": 1, "title": "新标题一", "old_title": "旧标题一",
         "caption": "新说明。", "old_caption": "旧说明。", "changed": True},
        {"idx": 2, "title": "没变", "old_title": "没变",
         "caption": "一样", "old_caption": "一样", "changed": False},
    ]
    dlg = AiPreviewDialog(None, "AI 提案预览", items)
    got = dlg.checked_items()
    ok(got == [items[0]], "默认只勾有改动的", [x["idx"] for x in got])
    dlg._boxes[0].setChecked(False)
    ok(dlg.checked_items() == [], "取消勾选 → 空列表")
    dlg._boxes[0].setChecked(True)
    ok(dlg.checked_items() == [items[0]], "重新勾上")
    ok(not dlg._boxes[1].isEnabled(), "无改动条目禁用勾选")
    ditems = [{"idx": 3, "title": "合并标题", "old_title": "原标题",
               "caption": "合并说明", "old_caption": "原说明",
               "reason": "重复动作", "changed": True}]
    dlg2 = AiPreviewDialog(None, "去重预览", ditems)
    ok(dlg2.checked_items() == ditems, "去重提案可勾选应用")

    # ---------- 9. AiWorker 线程 ----------
    print("\n[9] AiWorker 线程成功 / 失败")
    done_box, fail_box = [], []
    wk = AiWorker(lambda w: {"kind": "polish", "items": [1], "stopped": False})
    wk.done.connect(lambda r: done_box.append(r), Qt.DirectConnection)
    wk.failed.connect(lambda s: fail_box.append(s), Qt.DirectConnection)
    wk.start()
    wk.wait(10000)
    ok(done_box and done_box[0]["items"] == [1] and not fail_box,
       "线程正常完成并带结果", done_box)

    done_box, fail_box = [], []
    def _boom(w):
        raise ai.AIError("连接被拒绝")
    wk2 = AiWorker(_boom)
    wk2.done.connect(lambda r: done_box.append(r), Qt.DirectConnection)
    wk2.failed.connect(lambda s: fail_box.append(s), Qt.DirectConnection)
    wk2.start()
    wk2.wait(10000)
    ok(not done_box and fail_box and fail_box[0] == "连接被拒绝",
       "AIError 原样送到 failed", fail_box)

    # ---------- 10. 质检 / 分章 / 考题 / 整理讲解 ----------
    print("\n[10] 质检 · 分章 · 考题 · 整理讲解")
    g = make_guide(3)
    SRV.reset("ok")
    SRV.contents = [json.dumps({"issues": [
        {"step": 2, "level": "high", "kind": "跳跃",
         "detail": "第 2 步没说点了哪个按钮", "fix": "补上按钮名"},
        {"step": 99, "level": "mid", "kind": "缺步骤",
         "detail": "对不上页面的问题应被丢弃", "fix": "-"},
    ]}, ensure_ascii=False)]
    res = job_review(g)(DummyWorker())
    ok(res["kind"] == "review" and len(res["items"]) == 1,
       "质检：对不上页面的问题被丢掉", len(res["items"]))
    it = res["items"][0]
    ok(it["idx"] == 1 and it["step"] == 2 and it["level"] == "high",
       "质检：问题定位到列表行号", (it["idx"], it["step"]))
    ok("缺步骤" in SRV.seen[0]["messages"][1]["content"],
       "质检提示词带了四类问题清单")

    SRV.reset("ok")
    SRV.contents = [json.dumps({"chapters": [
        {"title": "准备环境", "from": 2, "to": 3, "summary": "先准备好"},
        {"title": "越界章节", "from": 5, "to": 9, "summary": "应被丢弃"},
    ]}, ensure_ascii=False)]
    res = job_chapters(g)(DummyWorker())
    chs = res["chapters"]
    ok(len(chs) == 1 and chs[0]["title"] == "准备环境" and chs[0]["from"] == 2,
       "分章：越界章节被丢弃", chs)

    SRV.reset("ok")
    SRV.contents = [json.dumps({"questions": [
        {"q": "第一步做什么？", "options": ["A 打开软件", "B 关闭软件",
                                            "C 重启电脑", "D 什么都不做"],
         "answer": 0, "explain": "第一步是打开软件", "step": 1},
        {"q": "答案下标越界的题", "options": ["x", "y"], "answer": 9,
         "explain": "", "step": 2},
    ]}, ensure_ascii=False)]
    res = job_quiz(g, 5)(DummyWorker())
    qs = res["questions"]
    ok(len(qs) == 2 and qs[1]["answer"] == 1, "考题：答案下标被夹回范围", qs[1]["answer"])
    html = ai_docs.quiz_html(qs)
    ok("quiz-q" in html and "看答案" in html and "A 打开软件" in html,
       "考题 HTML 含题目与折叠答案")
    ok(ai_docs.quiz_plain_text(qs).startswith("1. 第一步做什么？"),
       "考题纯文本版可用")

    SRV.reset("ok")
    SRV.contents = [json.dumps({"text": "整理后的书面说明。"}, ensure_ascii=False)]
    res = job_clean(g, [0])(DummyWorker())
    ok(res["items"][0]["changed"] is True
       and res["items"][0]["caption"] == "整理后的书面说明。",
       "整理讲解：产出书面版", res["items"][0]["caption"])

    # ---------- 10b. 提炼步骤名 ----------
    print("\n[10b] 提炼步骤名")
    g.steps[0].title = "第 1 步"
    g.steps[0].caption = "点开左上角的参数面板，把压射速度调到 0.3 米每秒。"
    SRV.reset("ok")
    SRV.contents = [json.dumps({"titles": [
        {"idx": 1, "title": "调整压射速度"},
        {"idx": 2, "title": "标题2"},
        {"idx": 99, "title": "对不上页面的应被丢弃"},
        {"idx": 2, "title": ""},
    ]}, ensure_ascii=False)]
    res = job_titles(g)(DummyWorker())
    its = res["items"]
    ok(len(its) == 1 and its[0]["idx"] == 0 and its[0]["step"] == 1,
       "提炼步骤名：只留有改动且对得上页面的", its)
    ok(its[0]["title"] == "调整压射速度"
       and its[0]["old_title"] == "第 1 步"
       and its[0]["caption"] == g.steps[0].caption,
       "提案只动标题，说明原样带过去", (its[0]["title"], its[0]["caption"]))
    ok("动宾结构" in SRV.seen[0]["messages"][1]["content"]
       and "titles" in SRV.seen[0]["messages"][1]["content"],
       "提示词写明步骤名要求与输出格式")

    # ---------- 11. 外部大模型语音识别 ----------
    print("\n[11] 语音识别（/audio/transcriptions）")
    # 复用 AI 助手：地址/Key 沿用，模型单独给
    c = asr.asr_cfg({"asr_use_ai": True, "asr_engine": "api",
                     "ai_provider": "openai",
                     "ai_base_url": "https://api.openai.com/v1",
                     "ai_api_key": "sk-ai-openai", "ai_model": "gpt-4o-mini"})
    ok(c["asr_base_url"] == "https://api.openai.com/v1",
       "复用 AI 助手：地址沿用", c["asr_base_url"])
    ok(c["asr_api_key"] == "sk-ai-openai", "复用 AI 助手：Key 沿用")
    ok(c["asr_model"] == "whisper-1" and c["audio_ok"],
       "复用 OpenAI → 自动推荐 whisper-1", c["asr_model"])
    ok(asr.is_api_ready({"asr_use_ai": True, "asr_engine": "api",
                         "ai_provider": "openai",
                         "ai_base_url": "https://api.openai.com/v1",
                         "ai_api_key": "sk"}),
       "复用模式 ready")
    c = asr.asr_cfg({"asr_use_ai": True, "asr_engine": "api",
                     "ai_provider": "deepseek",
                     "ai_base_url": "https://api.deepseek.com/v1",
                     "ai_api_key": "sk-ai-ds"})
    ok(c["audio_ok"] is False and "没有语音识别接口" in c["audio_note"],
       "DeepSeek 没有语音接口 → 明确提示（不再是神秘 404）", c["audio_note"][:38])
    ok(not asr.is_api_ready({"asr_use_ai": True, "asr_engine": "api",
                             "ai_provider": "deepseek",
                             "ai_base_url": "https://api.deepseek.com/v1",
                             "ai_api_key": "sk"}),
       "DeepSeek 复用态不算 ready")
    ok("没有语音识别接口" in asr.ready_reason(
        {"asr_use_ai": True, "asr_engine": "api", "ai_provider": "deepseek",
         "ai_base_url": "https://api.deepseek.com/v1", "ai_api_key": "sk"}),
       "ready_reason 给人话原因")

    c = asr.asr_cfg(acfg())
    ok(c["asr_base_url"] == SRV.base, "独立模式用自己的地址", c["asr_base_url"])
    ok(c["audio_ok"] is True, "独立模式可用")
    c = asr.asr_cfg({"asr_use_ai": False, "asr_provider": "groq"})
    ok(c["asr_base_url"].startswith("https://api.groq.com"),
       "ASR 预设地址自动补全", c["asr_base_url"])
    ok(c["asr_model"] == "whisper-large-v3-turbo", "ASR 预设模型", c["asr_model"])
    ok("Key" in asr.ready_reason({"asr_use_ai": False, "asr_provider": "groq",
                                  "asr_base_url": "http://x/v1",
                                  "asr_model": "m", "asr_api_key": ""}),
       "ASR 缺 Key 提示")
    ok(asr.is_api_ready(acfg()), "ASR mock 配置 ready")

    wav = os.path.join(_TMP, "v.wav")
    _make_wav(wav, 0.2)
    SRV.reset_asr()
    txt = asr.transcribe(wav, cfg=acfg())
    ok(txt == SRV.asr_text, "识别返回文本", txt)
    body = SRV.asr_seen[0]
    ok(b'name="model"' in body and acfg()["asr_model"].encode() in body,
       "multipart 带模型名")
    ok(b'name="language"' in body and b"\r\nzh\r\n" in body, "multipart 带语言")
    ok(b"audio/wav" in body and b"RIFF" in body, "音频按 wav 上传")
    ok("压铸".encode("utf-8") in body, "术语提示进 prompt")

    SRV.reset_asr("unauthorized")
    try:
        asr.transcribe(wav, cfg=acfg())
        ok(False, "ASR 401 抛 AIError")
    except ai.AIError as e:
        ok("401" in str(e), "ASR 401 抛 AIError", str(e)[:40])
    ok(SRV.asr_count == 1, "ASR 401 不重试", SRV.asr_count)

    SRV.reset_asr("empty")
    try:
        asr.transcribe(wav, cfg=acfg())
        ok(False, "ASR 空结果抛 AIError")
    except ai.AIError as e:
        ok("空内容" in str(e), "ASR 空结果抛 AIError", str(e)[:40])

    SRV.reset_asr()
    ok_flag, msg = asr.test_connection(acfg())
    ok(ok_flag and "连接成功" in msg, "测试识别接口", msg)

    # job_transcribe：把识别结果挂到步骤上
    gv = make_guide(1)
    os.makedirs(gv.voice_dir, exist_ok=True)
    vname = "voice_001_test.wav"
    _make_wav(os.path.join(gv.voice_dir, vname), 0.2)
    gv.steps[0].voice = vname
    gv.save()
    cfg = storage.load_config()
    cfg.update(mcfg())
    cfg.update(acfg())
    storage.save_config(cfg)
    SRV.reset_asr()
    res = job_transcribe(gv, [0])(DummyWorker())
    ok(res["items"][0]["text"] == SRV.asr_text and not res["items"][0]["error"],
       "job_transcribe 走 API", res["items"][0])

    # ---------- 12. 导出：章节 + 考题 ----------
    print("\n[12] 导出的章节目录与考题附录")
    ge = make_guide(3)
    ge.chapters = [{"title": "准备阶段", "from": 1, "to": 2, "summary": "先准备"}]
    ge.quiz = [{"q": "第一题？", "options": ["对", "错"], "answer": 0,
                "explain": "因为对", "step": 1}]
    ge.ai_summary = "这是一份测试教程的摘要。"
    out = os.path.join(_TMP, "t.html")
    exporters.export_html(ge, out, mode="single")
    doc = open(out, encoding="utf-8").read()
    ok("chap-head" in doc and "准备阶段" in doc, "HTML 插入章节标题")
    ok("toc-chap" in doc, "HTML 目录里有章节分组")
    ok("培训考核" in doc and "quiz-q" in doc, "HTML 末尾附考题")
    ok("这是一份测试教程的摘要。" in doc, "封面带 AI 摘要")

    ppt = os.path.join(_TMP, "t.pptx")
    exporters.export_pptx(ge, ppt)
    from pptx import Presentation
    pres = Presentation(ppt)
    all_text = []
    notes = []
    for sl in pres.slides:
        for sh in sl.shapes:
            if getattr(sh, "has_text_frame", False):
                all_text.append(sh.text_frame.text)
        if sl.has_notes_slide:
            notes.append(sl.notes_slide.notes_text_frame.text)
    joined = "\n".join(all_text)
    ok("培训考核" in joined and "第一题？" in joined, "PPT 追加考核页")
    ok(any("答案：A" in n for n in notes), "答案写进演讲者备注", notes[:2])
    ok(len(pres.slides) >= len(ge.steps) + 3,
       "幻灯片数 = 封面 + 步骤 + 考核页", len(pres.slides))


    # ---------- 收尾 ----------
    SRV.shutdown()
    print("\n" + "=" * 66)
    if FAIL == 0:
        print("ALL OK  (%d checks)" % OK)
        return 0
    print("FAILED  %d / %d" % (FAIL, OK + FAIL))
    return 1


if __name__ == "__main__":
    sys.exit(main())
