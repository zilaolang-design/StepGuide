# -*- coding: utf-8 -*-
"""AI 剪辑代理：让模型直接读写 `edits.Edits`。

为什么不用 function calling / LangChain
--------------------------------------
StepGuide 的 AI 走的是"用户自带 Key、任何 OpenAI 兼容端点"这条路
（`ai.chat()` 只发一个通用 chat/completions），很多国产/自建端点对
`tools` 字段支持不一致。所以这里用**JSON 工具协议**：模型每次只回一个
`{"tool": ..., "args": {...}}`，运行时执行、把结果塞回去、再问下一轮。
语义和 function calling 等价，实现不需要任何新依赖。

提示词是照 OpenScreen 2.2.2 的编辑代理改写的（原版 445 行，见
`docs/OPENSCREEN_PORT.md` 第五节），保留它最值钱的三条：

1. **只有一根时钟（源时间）**：剪刀/变速/镜头全用录像自己的秒数，成片时间只给播放器用；
2. **只做能满足要求的最小改动**，别顺手重排整个时间线；
3. **删就是删**（`remove_cut`），不许用"加一个 0 长度对象"来假装删除。

还有一条它写在源码注释里、我们照抄的教训：

> 不要写"用户说 X 就调 Y"的映射表。那张表换来的只是查表，模型的语言理解
> 被丢掉了，而且只覆盖我们恰好列出的说法——中文的说法比英文还多。

所以下面的工具描述写的是"这个工具是干什么的"，不是"听到什么词调它"。
"""
import json

from . import edits as E

MAX_TURNS = 8

# ---------------------------------------------------------------- 提示词
SYSTEM = """你是 StepGuide 的剪辑助手，在一段屏幕录制里帮用户剪出干净的教程视频。

剪辑文档（Edits）是唯一真相来源，你只能通过工具修改它。

时间只有一根时钟：**录像自己的时钟（秒）**。cuts、speeds、zooms 的 start/end
都是"录像第几秒"，不要用成片里的时间。剪刀是在这根时钟上"打个洞"：洞里不播，
但洞里前后所有对象的坐标都不变。所以：
- 你给的时间永远是原录像是第几秒；
- 剪掉一段后，后面的画面在成片里会提前出现，但你不需要、也不许去改任何
  已有对象的坐标；
- 成片多长由程序自己算，你不用给。

工具（每次只调一个，参数用 JSON）：

- add_trims {ranges: [{start, end, reason}], } —— 剪掉若干段（源时间）。
  静音、空转、点了没反应的等待，都属于"该剪掉的时间"。一次把你知道的
  区间一起传，比连续调很多次好。
- remove_cut {id} —— 撤销某一刀。
- set_speed {start, end, factor} —— 区间变速。factor > 1 是快放（用来压缩
  冗长的滚动、加载），< 1 是慢放（用来强调某个瞬间）。没有明确要求就别改。
- add_zoom {start, end, cx, cy, scale} —— 在录像第 start~end 秒给一个镜头。cx/cy 是
  0~1 的画面比例（0.5,0.5 是正中），scale 是放大倍数（1.2~2.0 比较自然）。
  观众要看清某个按钮、某行小字时用它。
- remove_zoom {id} —— 删掉一个镜头。
- done {say} —— 改完了，用一句中文告诉用户你做了什么。

规则：

- 只做能满足要求的最小改动。用户说"去掉开头那段等待"，就剪那一段，
  不要顺手重排其它内容。
- 删除用 remove_cut / remove_zoom，不要用"加一个长度为 0 的对象"来假装删除。
- 引用时间时用秒，保留一位小数。给出的区间必须在 0 到源时长之间。
- 你不确定的地方不要动。宁可少剪一刀，也不要剪掉用户真正想展示的操作。
- 每次回复只输出一个 JSON 对象，不要解释、不要 Markdown 代码块。"""


def _tool_doc():
    return ("可用工具：add_trims / remove_cut / set_speed / add_zoom / "
            "remove_zoom / done")


# ---------------------------------------------------------------- 快照
def snapshot(ed: E.Edits, events=None, steps=None, max_events=200):
    """给模型看的文档快照。刻意做得小：只给它做判断必需的信息。

    `events` 是录制事件（{"t","x","y","btn","window"}），用来判断"哪次点击
    是白点的"。给全量会爆上下文，所以按时间等距抽样并标注总数。
    """
    ev = list(events or [])
    if len(ev) > max_events:
        step = len(ev) / float(max_events)
        ev = [ev[int(i * step)] for i in range(max_events)]
        note = "（共 %d 个事件，这里按时间等距抽样 %d 个）" % (len(events), len(ev))
    else:
        note = "（共 %d 个事件）" % len(ev)
    return {
        "duration_sec": round(ed.duration, 2),
        "output_sec": round(ed.output_duration(), 2),
        "cuts": [c.to_dict() for c in ed.cuts],
        "speeds": [s.to_dict() for s in ed.speeds],
        "zooms": [z.to_dict() for z in ed.zooms],
        "events_note": note,
        "events": [{"t": round(float(e.get("t", 0)), 2),
                    "x": int(e.get("x", 0)), "y": int(e.get("y", 0)),
                    "btn": e.get("btn", "left"),
                    "win": str(e.get("window") or "")[:24]} for e in ev],
        "steps": steps or [],
    }


# ---------------------------------------------------------------- 执行
class EditSession:
    """一轮编辑会话：解析模型回复 → 改文档 → 把结果喂回去。"""

    def __init__(self, ed: E.Edits, events=None, steps=None,
                 allow_write=True, max_turns=MAX_TURNS):
        self.edits = ed
        self.events = events
        self.steps = steps
        self.allow_write = allow_write
        self.max_turns = max_turns
        self.log = []                 # 每轮的 (tool, args, result)
        self.messages = [{"role": "system", "content": SYSTEM}]

    # -- 对外 --
    def run(self, ask, user_text):
        """`ask(messages) -> str` 由调用方注入（生产环境是 `ai.chat`）。

        返回 {"ok", "say", "turns", "log"}；失败也返回，不抛异常——
        AI 出错不该让整个编辑器崩掉。
        """
        snap = snapshot(self.edits, self.events, self.steps)
        self.messages.append({"role": "user", "content":
                              "剪辑文档：\n%s\n\n用户要求：%s"
                              % (json.dumps(snap, ensure_ascii=False),
                                 user_text)})
        for turn in range(1, self.max_turns + 1):
            try:
                raw = ask(self.messages)
            except Exception as ex:                     # 网络/Key 错误
                return {"ok": False, "say": "调用模型失败：%s" % ex,
                        "turns": turn, "log": self.log}
            call = parse_call(raw)
            if call is None:
                return {"ok": False,
                        "say": "模型回的不是有效工具调用：%s" % str(raw)[:120],
                        "turns": turn, "log": self.log}
            if call["tool"] == "done":
                return {"ok": True, "say": call["args"].get("say", "已改好。"),
                        "turns": turn, "log": self.log}

            res = self.execute(call["tool"], call["args"])
            self.log.append({"tool": call["tool"], "args": call["args"],
                             "result": res})
            self.messages.append({"role": "assistant",
                                  "content": json.dumps(call, ensure_ascii=False)})
            self.messages.append({"role": "user", "content":
                                  "执行结果：%s\n当前文档：%s"
                                  % (json.dumps(res, ensure_ascii=False),
                                     json.dumps(snapshot(self.edits, None),
                                                ensure_ascii=False))})
        return {"ok": False,
                "say": "改了 %d 轮还没结束，先停在这里，你可以继续下指令。"
                       % self.max_turns,
                "turns": self.max_turns, "log": self.log}

    # -- 工具执行 --
    def execute(self, name, args):
        """执行一个工具。返回 {ok, error?, summary?} —— 错误信息要具体，

        否则模型只能瞎猜（"失败" 三个字让它下一轮继续瞎试）。
        """
        args = args or {}
        if name == "done":
            # 收尾动作不写文档，只读模式也允许；单独在这里返回，
            # 免得它掉进下面的 if 链被当成"未知工具"。
            return {"ok": True, "summary": str(args.get("say") or "已改好")}
        if not self.allow_write:
            return {"ok": False, "error": "当前是只读模式，不能修改文档"}
        ed = self.edits
        try:
            if name == "add_trims":
                rs = args.get("ranges") or []
                if not isinstance(rs, list) or not rs:
                    return {"ok": False, "error": "ranges 必须是非空数组"}
                made = []
                for r in rs:
                    a, b = float(r.get("start", 0)), float(r.get("end", 0))
                    if b <= a:
                        return {"ok": False,
                                "error": "区间 end 必须大于 start：%s" % r}
                    c = ed.add_cut(a, b, reason=str(r.get("reason") or "AI 剪辑"))
                    made.append(c.id)
                return {"ok": True, "cutIds": made,
                        "summary": "剪了 %d 段，成片 %.1f 秒"
                                   % (len(made), ed.output_duration())}

            if name == "remove_cut":
                cid = str(args.get("id") or "")
                if not cid:
                    return {"ok": False, "error": "缺少 id"}
                if not ed.remove_cut(cid):
                    return {"ok": False,
                            "error": "没有这个 id：%s（当前有 %s）"
                                     % (cid, [c.id for c in ed.cuts])}
                return {"ok": True, "summary": "撤销了一刀，成片 %.1f 秒"
                                               % ed.output_duration()}

            if name == "set_speed":
                a = float(args.get("start", 0))
                b = float(args.get("end", 0))
                f = float(args.get("factor", 1) or 1)
                if b <= a:
                    return {"ok": False, "error": "区间 end 必须大于 start"}
                if not (0.1 <= f <= 10):
                    return {"ok": False, "error": "factor 必须在 0.1~10 之间"}
                s = ed.set_speed(a, b, f, reason="AI 变速")
                return {"ok": True, "speedId": s.id,
                        "summary": "%.1f~%.1f 秒按 %.1f 倍速" % (a, b, f)}

            if name == "add_zoom":
                a = float(args.get("start", 0))
                b = float(args.get("end", 0))
                if b - a < E.MIN_ZOOM:
                    return {"ok": False,
                            "error": "镜头至少 %.1f 秒" % E.MIN_ZOOM}
                z = ed.add_zoom(a, b, float(args.get("cx", 0.5)),
                                float(args.get("cy", 0.5)),
                                float(args.get("scale", 1.5)),
                                reason="AI 镜头")
                return {"ok": True, "zoomId": z.id,
                        "summary": "加了一个 %.1f 倍镜头" % z.scale}

            if name == "remove_zoom":
                zid = str(args.get("id") or "")
                n = len(ed.zooms)
                ed.zooms = [z for z in ed.zooms if z.id != zid]
                if len(ed.zooms) == n:
                    return {"ok": False, "error": "没有这个镜头 id：%s" % zid}
                return {"ok": True, "summary": "删掉一个镜头"}

            return {"ok": False,
                    "error": "未知工具 %s。%s" % (name, _tool_doc())}
        except Exception as ex:
            return {"ok": False, "error": "参数不合法：%s" % ex}


def parse_call(raw):
    """从模型回复里取出 {"tool","args"}。容忍代码块和前后废话。"""
    if not raw:
        return None
    txt = str(raw).strip()
    if txt.startswith("```"):
        txt = txt.strip("`")
        if txt.lower().startswith("json"):
            txt = txt[4:]
    a, b = txt.find("{"), txt.rfind("}")
    if a < 0 or b <= a:
        return None
    try:
        d = json.loads(txt[a:b + 1])
    except Exception:
        return None
    if not isinstance(d, dict):
        return None
    tool = d.get("tool") or d.get("name")
    if not tool:
        return None
    args = d.get("args") or d.get("arguments") or {}
    if not isinstance(args, dict):
        args = {}
    return {"tool": str(tool), "args": args}


def dry_run(ed, events=None, steps=None, user_text="", ask=None,
            max_turns=MAX_TURNS):
    """只提案不落地：在副本上跑，返回 (提案后的 Edits, 会话结果, 会话对象)。

    给"先看看 AI 会怎么剪"用 —— 和 OpenScreen 的 cut 建议一样，
    用户点确认才生效。注意副本是深拷贝，原文档一个字节都不动。
    """
    tmp = E.Edits.from_dict(ed.to_dict())
    s = EditSession(tmp, events=events, steps=steps, max_turns=max_turns)
    res = s.run(ask, user_text)
    return tmp, res, s
