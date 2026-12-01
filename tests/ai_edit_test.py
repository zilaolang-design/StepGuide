# -*- coding: utf-8 -*-
"""AI 剪辑代理的回归：不联网，用脚本化的假模型跑完整循环。

要钉住的是"协议与安全边界"，不是模型聪不聪明：
  1. 模型回复的 JSON 解析要宽容（代码块、前后废话、缺 args）；
  2. 工具改的是真文档，且**只改它该改的那一项**；
  3. 错误信息必须具体到能让模型自我纠正（不能只说 failed）；
  4. 只读模式真的拦得住写操作；
  5. `dry_run` 不许动原文档 —— 这是"提案"和"应用"的分界线。
"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_aiedit_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP

from app.core import ai_edit, edits as E  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-56s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def near(a, b, tol=0.02):
    return abs(a - b) <= tol


def scripted(*replies):
    """按顺序返回预设回复的假模型；用完后一直返回 done。"""
    box = {"i": 0, "seen": []}

    def ask(messages):
        box["seen"].append(messages[-1]["content"])
        i = box["i"]
        box["i"] += 1
        if i < len(replies):
            return replies[i]
        return json.dumps({"tool": "done", "args": {"say": "好了"}})

    return ask, box


def test_parse():
    print("== 1. 回复解析要宽容 ==")
    r = ai_edit.parse_call('{"tool":"add_trims","args":{"ranges":[]}}')
    check("裸 JSON", r and r["tool"] == "add_trims")
    r = ai_edit.parse_call('```json\n{"tool":"done","args":{"say":"ok"}}\n```')
    check("Markdown 代码块", r and r["tool"] == "done")
    r = ai_edit.parse_call('好的，我来剪：{"tool":"add_zoom","args":{"start":1}}')
    check("前后带废话", r and r["args"]["start"] == 1)
    r = ai_edit.parse_call('{"tool":"done"}')
    check("缺 args 也不崩", r and r["args"] == {})
    check("纯文本返回 None", ai_edit.parse_call("我觉得应该剪掉") is None)
    check("空返回 None", ai_edit.parse_call("") is None)
    check("数组不是工具调用", ai_edit.parse_call("[1,2]") is None)


def test_snapshot():
    print("== 2. 文档快照 ==")
    ed = E.Edits(30.0)
    ed.add_cut(2.0, 4.0, reason="静音")
    ev = [{"t": i * 0.1, "x": i, "y": 2 * i, "btn": "left", "window": "记事本"}
          for i in range(1000)]
    snap = ai_edit.snapshot(ed, ev)
    check("带上源时长与成片时长",
          near(snap["duration_sec"], 30.0) and near(snap["output_sec"], 28.0),
          "%s/%s" % (snap["duration_sec"], snap["output_sec"]))
    check("带上已有剪刀", len(snap["cuts"]) == 1)
    check("事件抽样到 200 条（不让上下文爆掉）", len(snap["events"]) == 200,
          str(len(snap["events"])))
    check("抽样时说明了总数", "1000" in snap["events_note"],
          snap["events_note"])
    check("快照能被 JSON 序列化", json.dumps(snap) is not None)


def test_happy_path():
    print("== 3. 正常一轮：剪两段 → 收尾 ==")
    ed = E.Edits(20.0)
    ask, box = scripted(
        json.dumps({"tool": "add_trims",
                    "args": {"ranges": [
                        {"start": 2.0, "end": 5.0, "reason": "空转"},
                        {"start": 12.0, "end": 13.0, "reason": "点了没反应"}]}}),
        json.dumps({"tool": "done", "args": {"say": "剪掉了两段等待"}}))
    s = ai_edit.EditSession(ed)
    res = s.run(ask, "把等待剪掉")
    check("会话成功", res["ok"], res["say"])
    check("成片从 20 秒变 16 秒（剪 3 秒 + 1 秒）",
          near(ed.output_duration(), 16.0), "%.2f" % ed.output_duration())
    check("两刀都落了", len(ed.cuts) == 2, str(ed.cuts))
    check("理由来自模型，不是默认值",
          ed.cuts[0].reason == "空转", ed.cuts[0].reason)
    check("日志记录了一次工具调用", len(res["log"]) == 1, str(res["log"]))
    check("第二轮拿到了执行结果", "剪了 2 段" in box["seen"][1],
          box["seen"][1][:60])
    check("刀是自动来源（可一键清空）",
          all(c.origin == "auto" for c in ed.cuts))


def test_errors_are_specific():
    print("== 4. 报错要具体到能让模型自我纠正 ==")
    ed = E.Edits(10.0)
    a = ai_edit.EditSession(ed)
    r = a.execute("nope", {})
    check("未知工具列出可用工具",
          r["ok"] is False and "add_trims" in r["error"], r["error"][:60])

    r = a.execute("add_trims", {"ranges": []})
    check("空 ranges 被拒", r["ok"] is False and "非空" in r["error"], r["error"])

    r = a.execute("add_trims", {"ranges": [{"start": 5, "end": 3}]})
    check("end < start 被拒", r["ok"] is False and "大于" in r["error"])

    r = a.execute("remove_cut", {"id": "cut_dead"})
    check("不存在的 id 会把现有 id 列出来",
          r["ok"] is False and "没有这个 id" in r["error"], r["error"][:50])

    r = a.execute("set_speed", {"start": 1, "end": 2, "factor": 99})
    check("变速倍率越界被拒", r["ok"] is False and "0.1~10" in r["error"])

    r = a.execute("add_zoom", {"start": 1, "end": 1.05})
    check("镜头太短被拒", r["ok"] is False and "至少" in r["error"])

    r = a.execute("add_trims", {"ranges": [{"start": "x", "end": 2}]})
    check("参数类型不对不抛异常而是返回错误", r["ok"] is False, str(r)[:60])
    check("出错后文档没被改脏", ed.cuts == [] and ed.speeds == [])


def test_readonly():
    print("== 5. 只读模式 ==")
    ed = E.Edits(10.0)
    s = ai_edit.EditSession(ed, allow_write=False)
    r = s.execute("add_trims", {"ranges": [{"start": 1, "end": 2}]})
    check("写操作被拦住", r["ok"] is False and "只读" in r["error"], r["error"])
    check("文档没变", ed.cuts == [])
    check("done 仍然允许（只读也能回话）",
          s.execute("done", {"say": "x"})["ok"] is True)


def test_dry_run():
    print("== 6. dry_run 只提案，不动原文档 ==")
    ed = E.Edits(20.0)
    ed.add_cut(1.0, 2.0, reason="原本就有的")
    ask, _ = scripted(
        json.dumps({"tool": "add_trims",
                    "args": {"ranges": [{"start": 8.0, "end": 9.0}]}}),
        json.dumps({"tool": "done", "args": {"say": "ok"}}))
    tmp, res, _s = ai_edit.dry_run(ed, events=[], user_text="剪一下", ask=ask)
    check("会话成功", res["ok"])
    check("副本多了这一刀", len(tmp.cuts) == 2 and near(tmp.output_duration(), 18.0))
    check("原文档一刀没多", len(ed.cuts) == 1 and near(ed.output_duration(), 19.0),
          str(ed.cuts))
    check("原文档那刀的理由没被覆盖", ed.cuts[0].reason == "原本就有的")


def test_turns_and_failure():
    print("== 7. 轮数上限与调用失败 ==")
    ed = E.Edits(60.0)
    # 模型一直要求剪同一段 → 必须停在上限，不能死循环
    ask, _ = scripted(*[json.dumps({"tool": "add_trims",
                                    "args": {"ranges": [
                                        {"start": 1, "end": 1.5}]}})] * 20)
    s = ai_edit.EditSession(ed, max_turns=3)
    res = s.run(ask, "剪")
    check("到上限就停", res["turns"] == 3 and res["ok"] is False, str(res["turns"]))
    check("超时也把话说清楚", "3 轮" in res["say"], res["say"])

    def boom(_m):
        raise RuntimeError("401 invalid api key")

    res2 = ai_edit.EditSession(E.Edits(5.0)).run(boom, "剪")
    check("调用失败不抛异常", res2["ok"] is False)
    check("失败原因透传", "invalid api key" in res2["say"], res2["say"])

    res3 = ai_edit.EditSession(E.Edits(5.0)).run(lambda m: "我不知道", "剪")
    check("回复不是 JSON 时给出提示", res3["ok"] is False
          and "不是有效" in res3["say"], res3["say"])


def test_prompt_quality():
    print("== 8. 提示词守住了 OpenScreen 的三条硬规矩 ==")
    p = ai_edit.SYSTEM
    # 时间口径只能有一个：源秒。早先版本在同一段里既说"标尺总长不变"又说
    # "位置会比源时间早"，自相矛盾，模型必然给出漂移的镜头。
    check("讲清只有一根时钟（源时间）",
          "录像自己的时钟" in p and "不要用成片里的时间" in p)
    check("不再出现第二根时钟的说法", "标尺时间" not in p)
    check("讲清剪刀是打洞不是删除",
          "打个洞" in p and "坐标都不变" in p)
    check("要求最小改动", "最小改动" in p)
    check("删除是一等公民", "remove_cut" in p and "假装删除" in p)
    check("只输出 JSON", "只输出一个 JSON" in p)
    check("没有写「用户说 X 就调 Y」的映射表",
          "如果用户说" not in p and "when the user says" not in p.lower())


def main():
    for fn in (test_parse, test_snapshot, test_happy_path,
               test_errors_are_specific, test_readonly, test_dry_run,
               test_turns_and_failure, test_prompt_quality):
        fn()
    print()
    if FAILS:
        print("AI EDIT TEST FAILED:", len(FAILS), FAILS)
        return 1
    print("AI EDIT TEST OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
