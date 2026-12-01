# -*- coding: utf-8 -*-
"""给 AI 页签拍几张预览图（offscreen，不弹窗）。"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = tempfile.mkdtemp(prefix="sg_aishot_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw                       # noqa: E402
from PySide6.QtWidgets import QApplication            # noqa: E402

from app.core import storage                          # noqa: E402
from app.ui.editor import StepEditor, TAB_AI           # noqa: E402
from app.ui.main_window import MainWindow             # noqa: E402
from app.ui.theme import QSS                          # noqa: E402

app = QApplication([])
app.setStyleSheet(QSS)

storage.save_config({"ai_enabled": True, "ai_provider": "deepseek",
                     "ai_model": "deepseek-chat", "ai_api_key": "sk-demo",
                     "ai_vision": True, "asr_engine": "local"})

g = storage.Guide(name="镁合金半固态压铸", category="压铸方案")
g.save()
for i in range(3):
    img = Image.new("RGB", (1600, 900), (238, 242, 245))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 1600, 52], fill=(46, 174, 106))
    d.rectangle([60, 100, 1540, 840], fill=(255, 255, 255),
                outline=(205, 214, 220), width=3)
    d.text((90, 140), "Cast-Designer demo page %d" % (i + 1), fill=(110, 125, 140))
    name = g.unique_step_file()
    raw = g.raw_name_of(name)
    img.save(os.path.join(g.steps_dir, raw), "PNG")
    img.save(os.path.join(g.steps_dir, name), "PNG")
    g.steps.append(storage.Step(
        idx=i + 1, image=name, raw=raw, title="设置压射参数 %d" % (i + 1),
        caption="讲解转写原文：这里要把料管的低速段调到 0.3 米每秒然后再看充型。" * 2,
        canvas={"w": 1920, "h": 1080, "bg": "#ffffff"},
        shot_box=[160, 90, 1600, 900]))
g.chapters = [{"title": "准备与导入", "from": 1, "to": 2, "summary": "先把模型导进来"}]
g.quiz = [{"q": "料管低速段一般控制在多少？",
           "options": ["0.1 m/s", "0.3 m/s", "1.5 m/s", "3 m/s"],
           "answer": 1, "explain": "低速段typically 0.2~0.5 m/s", "step": 1}]
g.save()

ed = StepEditor(g.guid)
ed.resize(1400, 900)
ed.show()
app.processEvents()
ed.ribbon.setCurrentIndex(TAB_AI)
app.processEvents()
ed.grab().save("preview_editor_ai_tab.png")

BASE = {"ai_enabled": True, "ai_model": "gpt-4o-mini", "ai_api_key": "sk-demo",
        "asr_engine": "api", "asr_use_ai": True, "asr_model": ""}


def shot_voice(name, **cfg):
    c = dict(BASE)
    c.update(cfg)
    storage.save_config(c)
    w = MainWindow()
    w.resize(1200, 880)
    w.show()
    app.processEvents()
    page = w._set_voice()
    w.switch_page(w.NAV_SETTINGS if hasattr(w, "NAV_SETTINGS") else 5)
    app.processEvents()
    page.grab().save(name)
    w.close()
    app.processEvents()


# 1) 本机 vosk（API 区收起）
shot_voice("preview_settings_asr.png", asr_engine="local", ai_provider="deepseek",
           ai_model="deepseek-chat")
# 2) 外部大模型 + 复用 AI 助手（OpenAI：有语音接口，正常）
shot_voice("preview_settings_asr_api.png", ai_provider="openai",
           ai_base_url="https://api.openai.com/v1")
# 3) 复用 AI 助手（DeepSeek：没有语音接口 → 提示 + 一键切 Groq）
shot_voice("preview_settings_asr_warn.png", ai_provider="deepseek",
           ai_model="deepseek-chat", ai_base_url="https://api.deepseek.com")
print("saved preview_editor_ai_tab.png / preview_settings_asr{,_api,_warn}.png")
