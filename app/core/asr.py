# -*- coding: utf-8 -*-
"""外部大模型语音识别（ASR）：把讲解录音交给 Whisper 一类的接口转文字。

为什么要它：本机 vosk 小模型（中文）在专业术语上错得厉害——"压铸""料管"
"模流"常被识别成别的词，转出来像乱码。Whisper 系列对术语和口音容忍度高
一个量级，而且可以直接给「提示词」把行业词表塞进去。

协议同样是 OpenAI 兼容的 `POST /audio/transcriptions`（multipart/form-data），
所以 Groq / OpenAI / 硅基流动 / 各家中转站都走同一段代码，换地址即可。
依然只用标准库（urllib + wave + uuid），不新增依赖。

界面层入口：
    asr.asr_cfg()        读配置（补全预设地址/模型）
    asr.engine_name()    "local"（vosk）还是 "api"
    asr.is_api_ready()   配好了没有
    asr.transcribe(p)    转写一个 wav/mp3/m4a，返回文本
    asr.test_connection() 设置页「测试」
"""
import io
import json
import os
import time
import urllib.error
import urllib.request
import uuid
import wave

from . import ai, storage

# 预设：name → (显示名, base_url, 默认模型)
PRESETS = {
    "groq": ("Groq Whisper（快、便宜）", "https://api.groq.com/openai/v1",
             "whisper-large-v3-turbo"),
    "openai": ("OpenAI Whisper", "https://api.openai.com/v1", "whisper-1"),
    "siliconflow": ("硅基流动 SenseVoice", "https://api.siliconflow.cn/v1",
                    "FunAudioLLM/SenseVoiceSmall"),
    "custom": ("自定义（OpenAI 兼容 /audio/transcriptions）", "", ""),
}
ORDER = ("groq", "openai", "siliconflow", "custom")

# 复用 AI 助手时，哪些服务商真的能转写（对话模型一律不行，DeepSeek 连
# /audio/transcriptions 接口都没有，直接 404）
AI_AUDIO_RECOMMEND = {
    "openai": "whisper-1",
    "custom": "",          # 中转站 / 硅基流动一类：地址支持音频就能用，模型自己填
}

DEFAULTS = {
    "asr_engine": "local",        # local = 本机 vosk；api = 外部大模型
    "asr_use_ai": True,           # 复用 AI 助手的服务商 / 地址 / Key（少填一遍）
    "asr_provider": "groq",
    "asr_base_url": "",
    "asr_api_key": "",
    "asr_model": "",
    "asr_lang": "zh",             # zh / en / auto（空）
    "asr_hint": "",               # 术语提示：把行业词表写进来，识别准得多
}


def asr_cfg(cfg=None) -> dict:
    """读出 ASR 配置并补全。

    asr_use_ai=True（默认）：地址、Key 全部沿用 AI 助手那一套（同一账号只填一次），
    只有「识别模型」需要单独给——对话模型不能拿来转写。
    这时如果 AI 助手选的是 DeepSeek / 通义 / Kimi / 智谱 / Ollama，
    它们**没有** /audio/transcriptions 接口，audio_ok=False 并在界面上直接说清楚。
    """
    raw = dict(cfg or {}) or storage.load_config()
    out = dict(DEFAULTS)
    for k in DEFAULTS:
        if raw.get(k) is not None:
            out[k] = raw[k]
    out["asr_engine"] = "api" if str(out.get("asr_engine")) == "api" else "local"
    out["asr_use_ai"] = bool(out.get("asr_use_ai"))

    if out["asr_use_ai"]:
        a = ai.ai_cfg(raw)
        prov = str(a.get("ai_provider") or "deepseek")
        label = str(a.get("provider_label") or prov)
        out["asr_provider"] = prov
        out["provider_label"] = "AI 助手：" + label
        out["asr_base_url"] = str(a.get("ai_base_url") or "")
        out["asr_api_key"] = str(a.get("ai_api_key") or "")
        rec = AI_AUDIO_RECOMMEND.get(prov, "")
        if not out.get("asr_model") and rec:
            out["asr_model"] = rec
        out["audio_ok"] = bool(rec) or prov == "custom"
        out["audio_note"] = "" if out["audio_ok"] else (
            "%s 没有语音识别接口，对话模型不能拿来转写（请求会 404）。"
            "请在下面取消「复用 AI 助手」，改选 Groq / OpenAI / 硅基流动，"
            "或把 AI 助手也换成支持语音的服务商。" % label)
        out["ai_provider"] = prov
        out["ai_model"] = str(a.get("ai_model") or "")
    else:
        name = str(out.get("asr_provider") or "groq")
        if name not in PRESETS:
            name = "groq"
        out["asr_provider"] = name
        label, url, model = PRESETS[name]
        out["provider_label"] = label
        if name != "custom":
            out["asr_base_url"] = out.get("asr_base_url") or url
            out["asr_model"] = out.get("asr_model") or model
        out["audio_ok"] = True
        out["audio_note"] = ""
    return out


def engine_name() -> str:
    return asr_cfg().get("asr_engine", "local")


def is_api_ready(cfg=None) -> bool:
    c = asr_cfg(cfg)
    return bool(c.get("asr_engine") == "api" and c.get("audio_ok")
                and c.get("asr_base_url") and c.get("asr_model"))


def ready_reason(cfg=None) -> str:
    c = asr_cfg(cfg)
    if c.get("asr_engine") == "api" and not c.get("audio_ok"):
        return c.get("audio_note") or "当前服务商没有语音识别接口。"
    if not c.get("asr_base_url"):
        return "还没填语音识别接口地址（设置 → 录音 → 识别引擎）。"
    if not c.get("asr_model"):
        return "还没填语音识别模型名（设置 → 录音 → 识别引擎）。"
    if c.get("asr_provider") != "custom" and not c.get("asr_api_key"):
        return "还没填语音识别的 API Key（设置 → 录音 → 识别引擎）。"
    return ""


# ==================================================================
# multipart 编码（标准库没有，手写一份够用的）
# ==================================================================
def _multipart(fields, file_name, file_bytes, mime="audio/wav"):
    """返回 (body_bytes, content_type)。fields 是 [(name, value)]。"""
    boundary = "----StepGuideASR" + uuid.uuid4().hex
    out = io.BytesIO()
    for k, v in fields:
        if v is None or v == "":
            continue
        out.write(("--%s\r\n" % boundary).encode())
        out.write(('Content-Disposition: form-data; name="%s"\r\n\r\n' % k).encode())
        out.write(str(v).encode("utf-8"))
        out.write(b"\r\n")
    out.write(("--%s\r\n" % boundary).encode())
    out.write(('Content-Disposition: form-data; name="file"; filename="%s"\r\n'
               % file_name).encode("utf-8"))
    out.write(("Content-Type: %s\r\n\r\n" % mime).encode())
    out.write(file_bytes)
    out.write(b"\r\n")
    out.write(("--%s--\r\n" % boundary).encode())
    return out.getvalue(), "multipart/form-data; boundary=%s" % boundary


def _mime_of(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    return {".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4",
            ".mp4": "audio/mp4", ".webm": "audio/webm", ".ogg": "audio/ogg",
            ".flac": "audio/flac", ".aac": "audio/aac"}.get(ext, "application/octet-stream")


# ==================================================================
# 请求
# ==================================================================
def _post_file(path: str, c: dict, timeout: float) -> str:
    url = c["asr_base_url"].rstrip("/") + "/audio/transcriptions"
    with open(path, "rb") as f:
        data = f.read()
    lang = (c.get("asr_lang") or "").strip()
    fields = [("model", c.get("asr_model")),
              ("response_format", "json"),
              ("language", "" if lang in ("", "auto") else lang),
              ("prompt", (c.get("asr_hint") or "").strip())]
    body, ctype = _multipart(fields, os.path.basename(path), data,
                             _mime_of(path))
    headers = {"Content-Type": ctype, "Accept": "application/json"}
    if c.get("asr_api_key"):
        headers["Authorization"] = "Bearer " + str(c["asr_api_key"])
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "ignore")[:300]
        except Exception:
            pass
        if e.code == 401:
            raise ai.AIError("语音识别的 API Key 不对或已过期（401）。%s" % detail)
        if e.code == 413:
            raise ai.AIError("录音文件太大（413），建议先切成小段再识别。")
        if e.code == 429:
            raise ai.AIError("语音识别请求太频繁或余额不足（429）。%s" % detail)
        raise ai.AIError("语音识别服务返回错误（HTTP %d）：%s" % (e.code, detail))
    except urllib.error.URLError as e:
        raise ai.AIError("连不上语音识别服务（%s）。请检查网络 / 接口地址。" % e.reason)
    except Exception as e:
        raise ai.AIError("语音识别请求失败：%s" % e)

    txt = ""
    try:
        data_obj = json.loads(raw)
        if isinstance(data_obj, dict):
            txt = data_obj.get("text") or ""
    except Exception:
        txt = raw                       # 少数中转站直接回纯文本
    txt = (txt or "").strip()
    if not txt:
        raise ai.AIError("语音识别返回了空内容（录音可能是静音，或模型不支持中文）。")
    return txt


def transcribe(path: str, cfg=None, timeout: float = 300.0,
               retries: int = 1) -> str:
    """转写一个音频文件。失败抛 ai.AIError（与 AI 助手同一套人话错误）。"""
    c = asr_cfg(cfg)
    if not is_api_ready(c):
        raise ai.AIError(ready_reason(c) or "语音识别未配置。")
    if not os.path.isfile(path):
        raise ai.AIError("录音文件不存在：%s" % path)
    last = None
    for attempt in range(retries + 1):
        try:
            return _post_file(path, c, timeout)
        except ai.AIError as e:
            last = e
            s = str(e)
            if "401" in s or "429" in s or "413" in s or "Key" in s:
                raise
            if attempt < retries:
                time.sleep(1.0 * (attempt + 1))
    raise last or ai.AIError("语音识别失败。")


def _probe_wav(seconds: float = 0.4) -> bytes:
    """生成一小段 16k 单声道静音 wav（测试连接用，不上传用户录音）。"""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * int(16000 * seconds))
    return buf.getvalue()


def test_connection(cfg=None):
    """设置页「测试」：发一段 0.4 秒静音，只验证地址/Key/模型通不通。"""
    try:
        c = asr_cfg(cfg)
        if not is_api_ready(c):
            return False, ready_reason(c) or "请先填接口地址与模型名。"
        tmp = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "_asr_probe.wav")
        try:
            with open(tmp, "wb") as f:
                f.write(_probe_wav())
            txt = _post_file(tmp, c, 30)
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        return True, "连接成功（识别结果：%s）" % (txt.strip()[:30] or "（静音）")
    except ai.AIError as e:
        if "空内容" in str(e):
            return True, "接口可用（静音测试没有可识别内容，属正常）"
        return False, str(e)
