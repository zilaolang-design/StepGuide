# -*- coding: utf-8 -*-
"""AI 助手服务层：把主流大模型接进 StepGuide。

设计原则：
- **OpenAI 兼容协议**一个打全部：DeepSeek / 通义千问(兼容模式) / Kimi / 智谱 GLM /
  OpenAI / Ollama(本地) / 各家中转站，都走同一套 `/chat/completions`，
  换厂商只是换 base_url + key + 模型名，不改一行代码。
- 只用标准库 urllib，不新增依赖（打包体积、误报都少一件事）。
- 所有网络错误翻译成人话（AIError），界面层直接展示，不用再包一层。
- Key 明文存在本机 config.json 里（跟浏览器存扩展 token 一个级别），绝不出本机——
  请求只发往用户自己填的服务商地址。

界面层常用的入口：
    ai.ai_cfg()          读配置（补全预设 base_url / model）
    ai.is_ready()        配好了没有
    ai.chat(messages)    发起对话（自动重试、超时、错误翻译）
    ai.parse_json(text)  容错解析模型返回的 JSON
    ai.image_content(p)  把截图变成 vision 消息（base64 data url）
"""
import base64
import io
import json
import re
import time
import urllib.error
import urllib.request

from . import storage


class AIError(Exception):
    """带人话的错误信息，界面层直接 str(e) 展示。"""


# ==================================================================
# 服务商预设（name, base_url, 默认模型, 是否支持看图）
# ==================================================================
PROVIDERS = {
    "deepseek": ("DeepSeek 深度求索", "https://api.deepseek.com/v1",
                 "deepseek-chat", False),
    "dashscope": ("阿里云通义千问", "https://dashscope.aliyuncs.com/compatible-mode/v1",
                  "qwen-vl-plus", True),
    "moonshot": ("月之暗面 Kimi", "https://api.moonshot.cn/v1",
                 "moonshot-v1-8k-vision-preview", True),
    "zhipu": ("智谱 GLM", "https://open.bigmodel.cn/api/paas/v4",
              "glm-4v-flash", True),
    "openai": ("OpenAI", "https://api.openai.com/v1",
               "gpt-4o-mini", True),
    "ollama": ("Ollama（本机模型）", "http://127.0.0.1:11434/v1",
               "qwen2.5:7b", True),
    "custom": ("自定义（OpenAI 兼容接口）", "", "", True),
}
PROVIDER_ORDER = ("deepseek", "dashscope", "moonshot", "zhipu",
                  "openai", "ollama", "custom")

DEFAULTS = {
    "ai_enabled": False,
    "ai_provider": "deepseek",
    "ai_base_url": "",
    "ai_api_key": "",
    "ai_model": "",
    "ai_temperature": 0.3,
    "ai_vision": True,          # 允许把截图发给视觉模型（上帝之眼）
    "ai_max_image_px": 1280,    # 发图前压到这个宽度（省钱省流量）
}


def ai_cfg(cfg=None) -> dict:
    """读出 AI 配置并补全预设值。返回 dict：enabled/provider/base_url/api_key/
    model/temperature/vision/max_image_px/supports_vision。"""
    cfg = dict(cfg or {}) or storage.load_config()
    out = dict(DEFAULTS)
    for k in DEFAULTS:
        if cfg.get(k) is not None:
            out[k] = cfg[k]
    name = str(out.get("ai_provider") or "deepseek")
    if name not in PROVIDERS:
        name = "deepseek"
    out["ai_provider"] = name
    label, purl, pmodel, pvision = PROVIDERS[name]
    out["provider_label"] = label
    out["supports_vision"] = pvision
    if name != "custom":
        # 预设厂商：base_url 用预设，模型默认也用预设（用户填了就用用户的）
        out["ai_base_url"] = out.get("ai_base_url") or purl
        out["ai_model"] = out.get("ai_model") or pmodel
    try:
        out["ai_temperature"] = max(0.0, min(1.5, float(out.get("ai_temperature") or 0.3)))
    except Exception:
        out["ai_temperature"] = 0.3
    try:
        out["ai_max_image_px"] = max(480, min(2048, int(out.get("ai_max_image_px") or 1280)))
    except Exception:
        out["ai_max_image_px"] = 1280
    out["ai_vision"] = bool(out.get("ai_vision")) and pvision
    return out


def is_ready(cfg=None) -> bool:
    """能不能发请求（enabled + base_url + model；Ollama/中转可以没有 key）。"""
    c = ai_cfg(cfg)
    if not c.get("ai_enabled"):
        return False
    return bool(c.get("ai_base_url") and c.get("ai_model"))


def ready_reason(cfg=None) -> str:
    """没配好的原因（给界面提示用），配好了返回空串。"""
    c = ai_cfg(cfg)
    if not c.get("ai_enabled"):
        return "还没开启 AI 助手（设置 → AI 助手）。"
    if not c.get("ai_base_url"):
        return "还没填接口地址（设置 → AI 助手）。"
    if not c.get("ai_model"):
        return "还没填模型名（设置 → AI 助手）。"
    if c.get("ai_provider") not in ("ollama", "custom") and not c.get("ai_api_key"):
        return "还没填 API Key（设置 → AI 助手）。"
    return ""


# ==================================================================
# 底层请求
# ==================================================================
def _post_chat(payload: dict, c: dict, timeout: float) -> str:
    """发一次 /chat/completions，返回回复文本。失败抛 AIError。"""
    url = c["ai_base_url"].rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if c.get("ai_api_key"):
        headers["Authorization"] = "Bearer " + str(c["ai_api_key"])
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "ignore"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "ignore")[:300]
        except Exception:
            pass
        if e.code == 401:
            raise AIError("API Key 不对或已过期（401）。%s" % detail)
        if e.code == 429:
            raise AIError("请求太频繁或余额不足（429）。%s" % detail)
        raise AIError("服务商返回错误（HTTP %d）：%s" % (e.code, detail))
    except urllib.error.URLError as e:
        raise AIError("连不上服务商（%s）。请检查网络 / 接口地址。" % e.reason)
    except Exception as e:
        raise AIError("请求失败：%s" % e)
    try:
        msg = data["choices"][0]["message"]
        txt = msg.get("content") or ""
    except Exception:
        raise AIError("返回格式不认识：%s" % json.dumps(data, ensure_ascii=False)[:300])
    if not txt.strip():
        raise AIError("模型返回了空内容。")
    return txt


def chat(messages, cfg=None, json_mode: bool = False, timeout: float = 120.0,
         max_tokens: int = None, retries: int = 2) -> str:
    """发一轮对话。messages: [{"role","content"}]（content 可为 vision 数组）。

    json_mode=True 时带 response_format={"type":"json_object"}（不支持的
    服务商会报 4xx，自动去掉重发一次——兼容老接口）。
    网络类错误自动重试 retries 次（指数退避），API 错误（401/429）不重试。
    """
    c = ai_cfg(cfg)
    if not is_ready(c):
        raise AIError(ready_reason(c) or "AI 助手未配置。")
    payload = {
        "model": c["ai_model"],
        "messages": messages,
        "temperature": c["ai_temperature"],
    }
    if max_tokens:
        payload["max_tokens"] = int(max_tokens)
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    last = None
    for attempt in range(retries + 1):
        try:
            return _post_chat(payload, c, timeout)
        except AIError as e:
            last = e
            s = str(e)
            # 这些是"再试也没用"的错：直接抛
            if ("401" in s or "429" in s or "Key" in s or "格式不认识" in s):
                raise
            # json_mode 不被支持：去掉再试一次
            if "HTTP 400" in s and "response_format" in payload:
                payload.pop("response_format")
                continue
            if attempt < retries:
                time.sleep(1.2 * (attempt + 1))
                continue
    raise last or AIError("请求失败。")


def test_connection(cfg=None):
    """设置页的「测试连接」。返回 (ok, 人话结果)。"""
    try:
        c = ai_cfg(cfg)
        if not c.get("ai_base_url") or not c.get("ai_model"):
            return False, "请先填接口地址和模型名。"
        txt = chat([{"role": "user", "content": "只回复两个字：成功"}],
                   cfg=c, timeout=30, retries=0, max_tokens=2000)
        return True, "连接成功，模型回复：%s" % txt.strip()[:40]
    except AIError as e:
        return False, str(e)


# ==================================================================
# 视觉输入 / JSON 解析
# ==================================================================
def image_content(path: str, max_px: int = None) -> dict:
    """把截图压成 vision 消息的 image_url 片段（JPEG base64，省钱）。"""
    from PIL import Image
    c = ai_cfg()
    limit = max_px or c.get("ai_max_image_px") or 1280
    img = Image.open(path).convert("RGB")
    if img.width > limit:
        h = int(img.height * limit / img.width)
        img = img.resize((limit, h), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=82)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return {"type": "image_url",
            "image_url": {"url": "data:image/jpeg;base64," + b64}}


def parse_json(text: str):
    """容错解析模型返回的 JSON：剥 ``` 围栏、截取第一个平衡的 {} / []。"""
    if not text:
        raise AIError("模型没有返回内容。")
    s = text.strip()
    s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
    s = re.sub(r"```\s*$", "", s).strip()
    try:
        return json.loads(s)
    except Exception:
        pass
    for opener, closer in (("{", "}"), ("[", "]")):
        start = s.find(opener)
        if start < 0:
            continue
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(s)):
            ch = s[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(s[start:i + 1])
                    except Exception:
                        break
    raise AIError("模型返回的不是有效 JSON：%s" % text.strip()[:200])


# ==================================================================
# 截图 AI（PixPin 式抓拍的高级功能）：识文字 / 翻译 / 表格 / 公式
# ==================================================================
SNAP_AI_KINDS = ("ocr", "translate", "table", "formula")

SNAP_AI_LABELS = {
    "ocr": "识别文字",
    "translate": "翻译",
    "table": "识别成表格",
    "formula": "识别公式",
}

_SNAP_AI_PROMPTS = {
    "ocr": (
        "识别这张截图里的所有文字内容，按原始阅读顺序输出纯文本。"
        "保持原有分段与行结构；界面按钮/菜单名照抄原文；不要添加任何解释。"),
    "translate": (
        "识别这张截图里的文字并全部翻译成简体中文。"
        "按原文结构输出：原文一行译一行不够直观，直接输出译文即可；"
        "界面术语翻译要符合中文软件的通用叫法。"),
    "table": (
        "识别这张截图里的表格，输出 Markdown 表格。"
        "表头照原表；没有表格就把看起来成行列的数据整理成合理的表格。"
        "只输出 Markdown 表格，不要解释。"),
    "formula": (
        "识别这张截图里的数学公式，逐条输出对应的 LaTeX 源码。"
        "每条公式一行、用 $$ 包裹（例如 $$E=mc^2$$）；"
        "多条公式按原顺序排列；不要解释。"),
}


def snap_ai_messages(kind: str, png_path: str) -> list:
    """抓拍截图的 AI 识别消息（带视觉输入）。kind 见 SNAP_AI_KINDS。"""
    if kind not in SNAP_AI_KINDS:
        kind = "ocr"
    sys_p = ("你是精确的图像内容识别助手。只依据图片里真实存在的内容回答，"
             "看不清或不存在的内容直说，绝不编造。")
    user = {"role": "user", "content": [
        {"type": "text", "text": _SNAP_AI_PROMPTS[kind]},
        image_content(png_path),
    ]}
    return [{"role": "system", "content": sys_p}, user]


# ==================================================================
# 业务提示词（教程场景的"教材"都集中在这里，想改文风改这里就行）
# ==================================================================
STYLE_HINTS = {
    "standard": "简明、准确、面向新手，一句一步，不堆形容词。",
    "friendly": "亲切口语化，像同事在旁边带着做，可用「点一下」「选好」这类说法。",
    "formal": "正式书面，用于对外培训文档，术语规范、句式完整。",
}

SYSTEM_TUTOR = (
    "你是资深软件教学文档作者，擅长把「软件操作截图 + 简略笔记」整理成清晰易懂的操作教程。"
    "严格遵守：只依据给出的信息和截图内容来写，绝不编造截图里不存在的按钮、菜单或结果；"
    "中文简体；不用 markdown 标记。"
)


def polish_step_messages(step_ctx: dict, style: str = "standard",
                         image_path: str = "") -> list:
    """润色/撰写一步教程（标题 + 说明）。

    step_ctx: {"idx","title","caption","window","keys","transcript"(语音转写),
               "neighbors"(前后步骤标题列表)}
    image_path 非空时附带截图（视觉模型）——这就是"上帝之眼"：
    模型看着真实界面来写，而不是靠用户那半句笔记。
    """
    c = ai_cfg()
    style_hint = STYLE_HINTS.get(style, STYLE_HINTS["standard"])
    parts = ["请根据下面这一步的操作信息，写出这一步的教程标题和说明。",
             "风格要求：" + style_hint,
             "",
             "步骤序号：第 %s 步" % step_ctx.get("idx", "?"),
             "现有标题：%s" % (step_ctx.get("title") or "（无）"),
             "现有说明：%s" % (step_ctx.get("caption") or "（无）"),
             "操作窗口：%s" % (step_ctx.get("window") or "（未知）"),
             "键盘操作：%s" % (step_ctx.get("keys") or "（无）"),
             "语音转写：%s" % (step_ctx.get("transcript") or "（无）")]
    nb = step_ctx.get("neighbors") or []
    if nb:
        parts.append("前后步骤（帮助你衔接，不要写进正文）：" + " ｜ ".join(nb))
    parts += ["",
              "只输出 JSON：{\"title\": \"不超过 20 字的标题\", "
              "\"caption\": \"1~3 句说明，讲清这一步做什么、要点是什么\"}"]
    content = "\n".join(parts)
    if image_path and c.get("ai_vision"):
        content = ("下面附有这一步操作时的真实界面截图，请以截图为准描述界面元素，"
                   "但不要描述与操作无关的内容。\n\n" + content)
        return [{"role": "system", "content": SYSTEM_TUTOR},
                {"role": "user", "content": [content, image_content(image_path)]}]
    return [{"role": "system", "content": SYSTEM_TUTOR},
            {"role": "user", "content": content}]


def summary_messages(guide_ctx: dict) -> list:
    """生成整份教程的摘要（放封面 / HTML 头部）。"""
    steps = guide_ctx.get("steps") or []
    body = "\n".join("%d. %s — %s" % (i + 1, t, (cp or "")[:120])
                     for i, (t, cp) in enumerate(steps))
    return [{"role": "system", "content": SYSTEM_TUTOR},
            {"role": "user", "content":
             "教程名称：%s\n适用软件：%s\n共 %d 步：\n%s\n\n"
             "请输出 JSON：{\"summary\": \"80~150 字的教程简介，说清这套流程做什么、"
             "适合谁、做完能得到什么\"}" % (
                 guide_ctx.get("name") or "未命名教程",
                 guide_ctx.get("app_name") or "未知软件",
                 len(steps), body)}]


def transcript_clean_messages(text: str, ctx: str = "") -> list:
    """把语音识别的口语转写整理成书面说明。"""
    return [{"role": "system", "content": SYSTEM_TUTOR},
            {"role": "user", "content":
             "下面是操作时随口讲解的语音转写原文（可能有错别字、语气词、重复），"
             "请整理成通顺的书面说明，保留所有实际信息，不要扩写编造。"
             "%s\n\n转写原文：\n%s\n\n只输出 JSON：{\"text\": \"整理后的说明\"}"
             % (("这一步的上下文：" + ctx) if ctx else "", text or "（空）")}]


def dedup_messages(pairs_ctx: list) -> list:
    """确认疑似重复页该不该合并、合并后怎么写。pairs_ctx: [{a:{idx,title,caption},b:{...}}]"""
    body = "\n".join(
        "组%d：A(第%s步「%s」：%s) vs B(第%s步「%s」：%s)"
        % (i + 1, p["a"].get("idx"), p["a"].get("title"), (p["a"].get("caption") or "")[:60],
           p["b"].get("idx"), p["b"].get("title"), (p["b"].get("caption") or "")[:60])
        for i, p in enumerate(pairs_ctx))
    return [{"role": "system", "content": SYSTEM_TUTOR},
            {"role": "user", "content":
             "下面每组是画面高度相似的两步截图页。请判断是否属于「重复动作/误截」"
             "可以合并成一步（same=true），并给出合并后这一步的标题与说明；"
             "如果是流程上确实要连续做两次的（例如反复修改参数），判 same=false 并说明原因。\n\n"
             + body +
             "\n\n只输出 JSON：{\"groups\":[{\"same\": true/false, "
             "\"title\": \"...\", \"caption\": \"...\", \"reason\": \"一句话原因\"}]}"}
            ]


def _steps_digest(steps, caption_chars=160) -> str:
    """步骤清单的紧凑文本（提示词里反复用）。"""
    lines = []
    for s in steps:
        bits = ["%d. %s" % (s.get("idx"), s.get("title") or "（无标题）")]
        cp = (s.get("caption") or "").replace("\n", " ").strip()
        if cp:
            bits.append("说明：" + cp[:caption_chars])
        if s.get("keys"):
            bits.append("快捷键：" + str(s["keys"]))
        if s.get("has_voice"):
            bits.append("有讲解录音")
        lines.append(" ｜ ".join(bits))
    return "\n".join(lines)


def guide_head(guide_ctx: dict) -> str:
    return ("教程名称：%s\n适用软件：%s\n共 %d 步：\n"
            % (guide_ctx.get("name") or "未命名教程",
               guide_ctx.get("app_name") or "未知软件",
               len(guide_ctx.get("steps") or [])))


def review_messages(guide_ctx: dict) -> list:
    """教程质检：挑出对读者有害的问题（缺步骤、跳跃、文案与画面不符、术语不一）。

    只报告"会让跟着做的人做不下去"的问题，不报风格偏好——否则 AI 会把
    每份教程都写成"建议补充细节"的空话。
    """
    steps = guide_ctx.get("steps") or []
    return [{"role": "system", "content": SYSTEM_TUTOR},
            {"role": "user", "content":
             guide_head(guide_ctx) + _steps_digest(steps) +
             "\n\n请以「要照着这份教程动手做」的读者视角审一遍，只挑**真会影响操作**的问题：\n"
             "1) 缺步骤：上一个操作的结果和下一个操作接不上（例如点了按钮但没说要看什么）；\n"
             "2) 跳跃：步骤之间漏了关键动作；\n"
             "3) 文案不符：说明里说的东西在截图/操作用词里明显对不上；\n"
             "4) 术语不一：同一个按钮/面板前后叫法不同；\n"
             "5) 重复：连续两步其实是同一个动作。\n"
             "不要报告排版、语气、篇幅这类偏好问题；没有问题就返回空数组。\n\n"
             "只输出 JSON：{\"issues\":[{\"step\": 步骤号整数, "
             "\"level\": \"high|mid|low\", \"kind\": \"缺步骤|跳跃|文案不符|术语不一|重复\", "
             "\"detail\": \"具体问题，一句话\", \"fix\": \"怎么改，一句话\"}]}"
             }]


def chapters_messages(guide_ctx: dict, max_chapters: int = 8) -> list:
    """把长教程按操作阶段分章（用于导出网页的章节目录）。"""
    steps = guide_ctx.get("steps") or []
    return [{"role": "system", "content": SYSTEM_TUTOR},
            {"role": "user", "content":
             (guide_head(guide_ctx) + _steps_digest(steps, 90) +
              "\n\n请把这份教程按操作阶段分成 2~%d 章（例如：准备/环境设置、导入素材、"
              "参数设置、运行与观察、结果检查）。要求：每章的步骤号必须连续、不重叠、"
              "合起来覆盖全部步骤；章名 4~12 字，动宾结构。\n\n"
              "只输出 JSON：{\"chapters\":[{\"title\": \"章名\", \"from\": 起始步骤号, "
              "\"to\": 结束步骤号, \"summary\": \"一句话说明这章做什么\"}]}"
              ) % max_chapters}]


def quiz_messages(guide_ctx: dict, count: int = 5) -> list:
    """按教程出培训考核题（单选题，答案带解释）。"""
    steps = guide_ctx.get("steps") or []
    return [{"role": "system", "content": SYSTEM_TUTOR},
            {"role": "user", "content":
             (guide_head(guide_ctx) + _steps_digest(steps, 200) +
              "\n\n请据此出 %d 道单选题，用来检查学员是否真的学会了这套操作。要求："
              "题目必须能从教程内容推出答案，不要考记忆里的通用知识；"
              "四个选项只有一个正确，干扰项要像真的（常见错误操作）；"
              "每题给一句解释并注明对应的步骤号。\n\n"
              "只输出 JSON：{\"questions\":[{\"q\": \"题干\", \"options\": [\"A\",\"B\",\"C\",\"D\"], "
              "\"answer\": 正确项下标(0~3), \"explain\": \"为什么\", \"step\": 步骤号}]}"
              ) % count}]


def titles_messages(guide_ctx: dict) -> list:
    """给每一步提炼一个简短步骤名（整份教程一次请求，便宜）。

    只根据步骤清单文字（现名 / 说明 / 快捷键），不看截图——
    要「AI 看着截图重写标题和说明」请用润色；这里只做批量改名。
    """
    steps = guide_ctx.get("steps") or []
    return [{"role": "system", "content": SYSTEM_TUTOR},
            {"role": "user", "content":
             guide_head(guide_ctx) + _steps_digest(steps, 160) +
             "\n\n请给每一步提炼一个简短准确的步骤名（用于左侧步骤列表和导出目录）。要求：\n"
             "1) 4~12 字，动宾结构（如「设置压射参数」「导入模具模型」），"
             "像操作手册的目录条目，不要写成句子；\n"
             "2) 依据这一步的说明/快捷键/录音转写判断它真正做了什么，"
             "现名已经足够好就原样保留；\n"
             "3) 前后步骤的名称不要雷同，能区分出这一步的独特动作；\n"
             "4) 不要加序号、句号、感叹号。\n\n"
             "只输出 JSON：{\"titles\":[{\"idx\": 步骤号整数, \"title\": \"新步骤名\"}]}，"
             "每一步都要有一条。"}]
