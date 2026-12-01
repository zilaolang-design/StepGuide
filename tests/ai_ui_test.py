# -*- coding: utf-8 -*-
"""AI 界面冒烟测试（offscreen + 本地 mock 服务器）。

覆盖：
- 主窗口「设置 → AI 助手」页控件齐全、切服务商自动填地址/模型、保存进 config.json
- 「测试连接」按钮走 mock 服务器返回成功
- 编辑器「AI 助手」页签渲染、未启用/已接入两种状态提示、四个 AI 按钮在位

跑法：.venv/Scripts/python.exe tests/ai_ui_test.py
全部通过打印 "ALL OK"。
"""
import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_TMP = tempfile.mkdtemp(prefix="sg_aiui_")
os.environ["HOME"] = _TMP
os.environ["USERPROFILE"] = _TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image, ImageDraw                                # noqa: E402
from PySide6.QtWidgets import QApplication                      # noqa: E402

from app.core import ai, asr, storage                                # noqa: E402

PASS, FAIL = [], []


def ok(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print("%s %s%s" % ("  OK  " if cond else " FAIL ", name,
                       ("  ← " + str(extra)) if extra != "" and not cond else ""))


# ---------- mock 服务器 ----------
class _Handler(BaseHTTPRequestHandler):

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            pass
        body = json.dumps({"choices": [{"message": {"role": "assistant",
                                                    "content": "成功"}}]},
                          ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


SRV = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
threading.Thread(target=SRV.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:%d/v1" % SRV.server_port


def pump(app, ms):
    end = time.time() + ms / 1000.0
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def make_guide():
    g = storage.Guide(name="AI 界面测试", category="__test__")
    g.save()
    img = Image.new("RGB", (640, 360), (245, 246, 248))
    d = ImageDraw.Draw(img)
    d.text((30, 30), "第一页", fill=(30, 30, 30))
    p = os.path.join(g.steps_dir, "step_001.png")
    img.save(p)
    st = storage.Step(idx=1, image="step_001.png", title="标题一",
                      caption="说明一。", clicks=[],
                      canvas={"w": 640, "h": 360, "bg": "#ffffff"},
                      shot_box=[0, 0, 640, 360])
    g.add_step(st)
    g.save()
    return g


def main():
    app = QApplication.instance() or QApplication(sys.argv)

    print("=" * 66)
    print("AI 界面冒烟 测试（mock @ %s）" % BASE)
    print("=" * 66)

    # ---------- 1. 设置页：控件齐全 ----------
    print("\n[1] 设置 → AI 助手 控件")
    from app.ui.main_window import MainWindow
    win = MainWindow()
    page = win._set_ai()
    ok(page is not None, "AI 设置页能构建")
    for attr in ("chk_ai_on", "cb_ai_provider", "ed_ai_url", "ed_ai_key",
                 "cb_ai_model", "sp_ai_temp", "chk_ai_vision",
                 "btn_ai_test", "lbl_ai_test"):
        ok(hasattr(win, attr), "控件在位：%s" % attr)
    ok(win.cb_ai_provider.count() == len(ai.PROVIDER_ORDER),
       "服务商下拉 = 预设表", win.cb_ai_provider.count())
    ok(win.ed_ai_key.echoMode() != 0, "Key 输入框默认密文")

    # ---------- 2. 切服务商自动填预设 ----------
    print("\n[2] 服务商预设联动")
    idx = win.cb_ai_provider.findData("dashscope")
    win.cb_ai_provider.setCurrentIndex(idx)
    win._on_ai_provider_changed(idx)
    ok(win.ed_ai_url.text() == ai.PROVIDERS["dashscope"][1],
       "切通义 → 地址自动填", win.ed_ai_url.text())
    ok(win.cb_ai_model.currentText() == ai.PROVIDERS["dashscope"][2],
       "切通义 → 推荐模型自动填", win.cb_ai_model.currentText())

    # ---------- 3. 保存进 config.json ----------
    print("\n[3] 设置保存")
    win.chk_ai_on.setChecked(True)
    win.ed_ai_url.setText(BASE)
    win.ed_ai_key.setText("sk-ui-test")
    win.cb_ai_model.setCurrentText("mock-model")
    win.sp_ai_temp.setValue(0.4)
    win._on_ai_changed()
    cfg = storage.load_config()
    ok(cfg.get("ai_enabled") is True, "ai_enabled 已保存")
    ok(cfg.get("ai_base_url") == BASE, "地址已保存", cfg.get("ai_base_url"))
    ok(cfg.get("ai_api_key") == "sk-ui-test", "Key 已保存")
    ok(cfg.get("ai_model") == "mock-model", "模型已保存")
    ok(abs(float(cfg.get("ai_temperature")) - 0.4) < 1e-6, "温度已保存")
    ok(ai.is_ready(), "全局配置 ready（编辑器提示会用它）")

    # ---------- 4. 测试连接（走 mock 服务器） ----------
    print("\n[4] 测试连接")
    win.btn_ai_test.click()
    t0 = time.time()
    while getattr(win, "_ai_testing", False) and time.time() - t0 < 20:
        pump(app, 80)
    pump(app, 200)
    txt = win.lbl_ai_test.text()
    ok("连接成功" in txt and "成功" in txt, "测试连接成功提示", txt)

    # ---------- 5. 编辑器 AI 页签 ----------
    print("\n[5] 编辑器 → AI 助手 页签")
    from app.ui.editor import StepEditor, TAB_AI
    ok(TAB_AI == 3, "TAB_AI 常量 = 3", TAB_AI)
    g = make_guide()

    # 先测「未启用」状态：清掉配置
    storage.save_config({"ai_enabled": False})
    ed = StepEditor(g.guid)
    ed.resize(1280, 860)
    ed.show()
    app.processEvents()
    ok(ed.ribbon.tabText(TAB_AI) == "AI 助手", "页签名", ed.ribbon.tabText(TAB_AI))
    ok(ed.ribbon.height() <= 100,
       "功能区紧凑（页签条 + 一行按钮 ≤100px）", ed.ribbon.height())
    ok(ed.ribbon.widget(2).horizontalScrollBar().maximum() >= 0,
       "标注页用横向滚动兜住窄窗口")
    ed.ribbon.setCurrentIndex(TAB_AI)
    app.processEvents()
    hint0 = ed._ai_hint.text()
    ok("未启用" in hint0 or "AI 未" in hint0, "未启用提示", hint0)

    # 「已接入」状态
    storage.save_config({"ai_enabled": True, "ai_provider": "custom",
                         "ai_base_url": BASE, "ai_api_key": "sk-ui-test",
                         "ai_model": "mock-model", "ai_vision": True})
    ed._refresh_ai_hint()
    hint1 = ed._ai_hint.text()
    ok(hint1.startswith("已接入"), "已接入提示", hint1)
    ok("上帝之眼开" in hint1, "看图状态显示", hint1)

    ed.close()
    app.processEvents()

    # ---------- 6. AI 任务通道（递归 bug 回归） ----------
    print("\n[6] AI 任务通道")
    from app.ui import ai_widgets as aw
    from app.ui.editor import StepEditor, TAB_AI
    from PySide6.QtWidgets import QDialog
    g = make_guide()
    ed = StepEditor(g.guid)
    ed.resize(1280, 860)
    ed.show()
    app.processEvents()

    got = []
    ed._ai_run(lambda w: {"kind": "probe", "items": []},
               lambda r: got.append(r), "测试任务…")
    t0 = time.time()
    while not got and time.time() - t0 < 15:
        pump(app, 60)
    ok(got == [{"kind": "probe", "items": []}],
       "完成回调只跑一次（修掉 on_done 自我递归）", got)

    # 应用润色（对话框自动确认）
    aw.AiPreviewDialog.exec = lambda self: QDialog.Accepted
    ed._ai_apply_polish({"kind": "polish", "items": [{
        "idx": 0, "title": "AI 改过的标题", "caption": "AI 改过的说明。",
        "old_title": "标题一", "old_caption": "说明一。", "changed": True}]})
    ok(ed.guide.steps[0].title == "AI 改过的标题",
       "润色结果落到教程里", ed.guide.steps[0].title)

    # 新入口都在
    texts = [b.text() for b in ed.ribbon.widget(TAB_AI).findChildren(object)
             if hasattr(b, "text")]
    for name in ("教程质检", "自动分章", "出考题", "整理讲解", "润色本页",
                 "提炼步骤名"):
        ok(any(name in t for t in texts), "AI 页签有「%s」" % name)
    ok(hasattr(ed, "_ai_polish") and hasattr(ed, "_transcribe_all"),
       "润色本页 / 全部转写 的实现都在")
    ok(hasattr(ed, "btn_vall"), "编辑器有「全部转写」按钮")

    # 提炼步骤名：预览勾选后只改标题、不动说明
    ed._ai_apply_titles({"kind": "titles", "items": [
        {"idx": 0, "step": 1, "title": "打开参数面板",
         "old_title": "标题一", "caption": "说明一。", "changed": True}]})
    ok(ed.guide.steps[0].title == "打开参数面板"
       and ed.guide.steps[0].caption == "说明一。",
       "提炼的步骤名落库且说明原样保留",
       (ed.guide.steps[0].title, ed.guide.steps[0].caption))

    # 章节与考题写进教程后，导出网页能带上
    ed.guide.chapters = [{"title": "准备", "from": 1, "to": 1, "summary": "s"}]
    ed.guide.quiz = [{"q": "Q?", "options": ["a", "b"], "answer": 0,
                      "explain": "", "step": 1}]
    ed.guide.save()
    ed2 = StepEditor(g.guid)
    ok(ed2.guide.chapters and ed2.guide.quiz, "章节/考题随教程持久化")

    ed.close()
    ed2.close()
    app.processEvents()

    # ---------- 7. 设置 → 录音：大模型识别 ----------
    print("\n[7] 设置 → 录音 → 大模型识别")
    vp = win._set_voice()
    ok(vp is not None, "录音设置页能构建")
    for attr in ("cb_asr_engine", "cb_asr_provider", "ed_asr_url", "ed_asr_key",
                 "cb_asr_model", "cb_asr_lang", "ed_asr_hint", "btn_asr_test",
                 "chk_asr_reuse", "btn_asr_groq"):
        ok(hasattr(win, attr), "控件在位：%s" % attr)
    win.cb_asr_engine.setCurrentIndex(1)          # → 外部大模型
    win._on_asr_engine_changed()
    ok(win._asr_box.isVisibleTo(win._asr_box.parentWidget()),
       "选大模型后 API 输入区展开")
    ok(win.chk_asr_reuse.isChecked(), "默认复用 AI 助手（不用重新设置）")
    ok(not win.ed_asr_url.isEnabled() and win.ed_asr_url.text() == BASE,
       "复用态：地址取自 AI 助手且置灰", win.ed_asr_url.text())
    ok(win.btn_asr_groq.isVisible(),
       "AI 服务商没有语音接口 → 出现「改用 Groq」")
    ok(win.cb_asr_provider.currentData() == "__ai__"
       and "跟随" in win.cb_asr_provider.currentText(),
       "复用态服务商显示「跟随 AI 助手」，不冒充成 Groq",
       win.cb_asr_provider.currentText())
    ok(not win._sp_box.isVisibleTo(win._sp_box.parentWidget()),
       "选大模型时藏起本机模型下载卡")
    ok(win.cb_asr_model.currentText().strip() == "",
       "无语音接口时模型不假装选中第一项", win.cb_asr_model.currentText())

    win._asr_switch_groq()
    ok(not win.chk_asr_reuse.isChecked(), "一键切 Groq 会取消复用")
    ok(win.ed_asr_url.text().startswith("https://api.groq.com"),
       "Groq 地址自动填好", win.ed_asr_url.text())
    ok(win.ed_asr_url.isEnabled(), "独立模式下地址可编辑")
    ok(win.cb_asr_provider.findData("__ai__") < 0,
       "取消复用后「跟随 AI 助手」临时项被清掉")

    win.ed_asr_url.setText(BASE)
    win.ed_asr_key.setText("sk-asr-ui")
    win.cb_asr_model.setCurrentText("whisper-mock")
    win.ed_asr_hint.setText("压铸, 料管")
    win._on_asr_changed()
    cfg = storage.load_config()
    ok(cfg.get("asr_engine") == "api" and cfg.get("asr_base_url") == BASE
       and cfg.get("asr_use_ai") is False,
       "独立识别配置已保存",
       (cfg.get("asr_engine"), cfg.get("asr_base_url"), cfg.get("asr_use_ai")))
    ok(cfg.get("asr_hint") == "压铸, 料管", "术语提示已保存")
    ok(asr.is_api_ready(), "识别配置 ready（编辑器转写会走 API）")

    # 再切回复用：把 AI 助手换成支持语音的 OpenAI
    idx = win.cb_ai_provider.findData("openai")
    win.cb_ai_provider.setCurrentIndex(idx)
    win._on_ai_provider_changed(idx)
    win.chk_asr_reuse.setChecked(True)
    win._on_asr_reuse_changed()
    win._refresh_asr_ui()
    ok(win.ed_asr_url.text() == ai.PROVIDERS["openai"][1],
       "复用后地址跟着 AI 助手走", win.ed_asr_url.text())
    ok(not win.btn_asr_groq.isVisible(), "服务商支持语音后不再报警")
    ok(not win.ed_asr_url.isEnabled(), "复用态地址仍置灰（防两处不一致）")

    SRV.shutdown()
    print("\n" + "=" * 66)
    if not FAIL:
        print("ALL OK  (%d checks)" % len(PASS))
        return 0
    print("FAILED  %d / %d" % (len(FAIL), len(PASS) + len(FAIL)))
    return 1


if __name__ == "__main__":
    sys.exit(main())
