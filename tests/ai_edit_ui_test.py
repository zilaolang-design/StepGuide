# -*- coding: utf-8 -*-
"""AI 剪辑接线回归（P5）：一句话 → 提案 diff → 采用 / 放弃。

不联网、不调模型：`EditPage.ai_ask` 是注入点，测试塞一个"照剧本回话"的假模型。
钉住五件事，每件都是"错了会静默毁掉用户剪辑"的那种：

1. `dry_run` 跑完**原文档一个字节都不动**（AI 只提案）；
2. diff 只报真实差异（加刀/撤刀/变速/镜头/改倍率），不靠模型自述；
3. 点「采用」才替换文档，点「放弃」绝不改；
4. AI 出结果期间用户自己剪了刀 → 那份建议作废，不许覆盖；
5. 没配 Key / 没输入 / 没打开录屏时，给的是人话提示，不是死按钮。
"""
import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_aiui_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import ai, edits as E, media  # noqa: E402
from app.ui.edit_page import EditPage, diff_edits  # noqa: E402

app = QApplication.instance() or QApplication([])

FAILS = []


def check(label, ok, extra=""):
    print("  %-56s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def near(a, b, tol=0.02):
    return abs(a - b) <= tol


def make_clip(path, sec=6):
    subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
                    "-y", "-f", "lavfi",
                    "-i", "color=c=gray:s=320x240:d=%d:r=15" % sec,
                    "-pix_fmt", "yuv420p", path], capture_output=True)
    return path


def fake_ask(*replies):
    """按剧本依次回话的假模型；用完就重复最后一条。"""
    box = {"i": 0}

    def ask(_messages):
        i = min(box["i"], len(replies) - 1)
        box["i"] += 1
        return json.dumps(replies[i], ensure_ascii=False) if isinstance(
            replies[i], dict) else replies[i]

    return ask


def test_diff():
    print("== 1. diff 只报真实差异 ==")
    a = E.Edits(20.0)
    check("什么都没改 → 空 diff",
          diff_edits(a, E.Edits.from_dict(a.to_dict())) == [])
    b = E.Edits.from_dict(a.to_dict())
    b.add_cut(2.0, 4.0, reason="空转")
    rows = diff_edits(a, b)
    check("加了一刀能被认出来", len(rows) == 1 and rows[0][0] == "cut+",
          str(rows))
    check("理由也带出来了", "空转" in rows[0][3], rows[0][3])

    # 把一刀换成另一刀：对"换之前"的文档做 diff，才该是一加一减
    d1 = E.Edits(20.0)
    cid = d1.add_cut(2.0, 4.0, reason="旧的").id
    d2 = E.Edits.from_dict(d1.to_dict())
    d2.remove_cut(cid)
    d2.add_cut(5.0, 6.0, reason="新的")
    rows = diff_edits(d1, d2)
    check("换了一刀 → 一加一减", sorted(r[0] for r in rows) == ["cut+", "cut-"],
          str([r[0] for r in rows]))
    check("按时间排序", rows[0][1] <= rows[1][1], str(rows))

    d = E.Edits(20.0)
    d.set_speed(0.0, 3.0, 2.0)
    d.add_zoom(8.0, 10.0, scale=1.6)
    rows = diff_edits(E.Edits(20.0), d)
    kinds = sorted(r[0] for r in rows)
    check("变速和镜头各一条", kinds == ["speed+", "zoom+"], str(kinds))
    check("变速文字带倍率", "2×" in [r for r in rows if r[0] == "speed+"][0][3],
          [r for r in rows if r[0] == "speed+"][0][3])
    check("镜头文字带倍数", "1.6×" in [r for r in rows if r[0] == "zoom+"][0][3],
          [r for r in rows if r[0] == "zoom+"][0][3])

    # 同一刀移动位置：id 不变就不该报成"加+减"
    e = E.Edits(20.0)
    e.add_cut(2.0, 4.0)
    f = E.Edits.from_dict(e.to_dict())
    f.cuts[0].start, f.cuts[0].end = 3.0, 5.0
    check("同一刀挪位置不算新增/删除", diff_edits(e, f) == [],
          str(diff_edits(e, f)))


def test_plan_does_not_touch_doc():
    print("== 2. AI 只提案，原文档不动 ==")
    p = EditPage()
    clip = make_clip(os.path.join(TMP, "c1.mp4"))
    p.load_clip(clip)
    before = p.ed.to_dict()
    ask = fake_ask({"tool": "add_trims",
                    "args": {"ranges": [{"start": 1.0, "end": 2.0,
                                         "reason": "开头在等"}]}},
                   {"tool": "done", "args": {"say": "剪掉了开头 1 秒"}})
    rows, res = p.ai_plan("去掉开头的等待", ask=ask)
    check("会话成功", res["ok"], res.get("say", ""))
    check("diff 出一条剪刀", len(rows) == 1 and rows[0][0] == "cut+", str(rows))
    check("**原文档没被改**", p.ed.to_dict() == before and not p.ed.cuts,
          str(p.ed.to_dict()))
    check("方案存在 _ai_doc 里", p._ai_doc is not None and len(p._ai_doc.cuts) == 1)
    check("时间线还没跟着变", not p.timeline.ed.cuts)


def test_apply_and_drop():
    print("== 3. 采用 / 放弃 ==")
    p = EditPage()
    clip = make_clip(os.path.join(TMP, "c2.mp4"))
    p.load_clip(clip)
    script = [{"tool": "add_trims",
               "args": {"ranges": [{"start": 1.0, "end": 2.5,
                                    "reason": "等待"}]}},
              {"tool": "add_zoom", "args": {"start": 3.0, "end": 4.5,
                                            "scale": 1.8}},
              {"tool": "done", "args": {"say": "好了"}}]
    rows, _res = p.ai_plan("剪掉等待，然后放大一下", ask=fake_ask(*script))
    check("一轮里两条改动都记下", len(rows) == 2,
          str([r[0] for r in rows]))

    p._on_ai_done((rows, {"ok": True, "say": "好了"}))
    check("建议出现后才有「采用」按钮", p.b_ai_apply.isVisibleTo(p))

    p._ai_drop()
    check("放弃后文档仍为空", not p.ed.cuts and not p.ed.zooms)
    check("放弃后按钮收起", not p.b_ai_apply.isVisibleTo(p))
    check("放弃给了明确提示", "没动" in p.lb_ai.text(), p.lb_ai.text())

    # 假模型是按剧本走的，重跑必须给一份新剧本（计数器已经用完了）
    rows, _res = p.ai_plan("剪掉等待，然后放大一下", ask=fake_ask(*script))
    p._on_ai_done((rows, {"ok": True, "say": "好了"}))
    p._ai_apply()
    check("采用后真的有刀", len(p.ed.cuts) == 1, str(p.ed.cuts))
    check("采用后真的有镜头", len(p.ed.zooms) == 1, str(p.ed.zooms))
    check("时间线同步", len(p.timeline.ed.cuts) == 1)
    check("采用后按钮收起", not p.b_ai_apply.isVisibleTo(p))
    # 深拷贝：之后再改文档，不该反向污染那份方案
    p.ed.add_cut(0.2, 0.3)
    check("采用后编辑不会污染 AI 方案（已断开引用）",
          p._ai_doc is None or len(p._ai_doc.cuts) == 1)


def test_stale_plan_is_discarded():
    print("== 4. AI 出结果前用户又改了文档 → 建议作废 ==")
    p = EditPage()
    clip = make_clip(os.path.join(TMP, "c3.mp4"))
    p.load_clip(clip)
    ask = fake_ask({"tool": "add_trims",
                    "args": {"ranges": [{"start": 1.0, "end": 2.0}]}},
                   {"tool": "done", "args": {"say": "好"}})
    rows, _res = p.ai_plan("剪一点", ask=ask)
    p.ed.add_cut(4.0, 4.5, reason="用户自己剪的")
    p._on_ai_done((rows, {"ok": True, "say": "好"}))
    check("作废提示", "作废" in p.lb_ai.text(), p.lb_ai.text())
    check("用户那一刀还在、AI 方案没覆盖",
          len(p.ed.cuts) == 1 and near(p.ed.cuts[0].start, 4.0),
          str(p.ed.cuts))
    check("「采用」没有出现", not p.b_ai_apply.isVisibleTo(p))


def test_guards():
    print("== 5. 边界：没输入 / 没配 Key / 没打开片子 ==")
    p = EditPage()
    rows, res = p.ai_plan("", ask=fake_ask({"tool": "done", "args": {}}))
    check("空输入直接拒绝", not rows and "先说一句" in res["say"], res["say"])
    rows, res = p.ai_plan("剪一下", ask=fake_ask({"tool": "done", "args": {}}))
    check("没打开录屏时拒绝", not rows and "先打开" in res["say"], res["say"])

    old = ai.is_ready
    ai.is_ready = lambda cfg=None: False
    ai.ready_reason = lambda cfg=None: "还没有填 API Key"
    try:
        clip = make_clip(os.path.join(TMP, "c4.mp4"))
        p.load_clip(clip)
        check("没配 Key 时页面上直接写原因",
              "配 Key" in p.lb_ai.text(), p.lb_ai.text())
        p.ai_in.setText("剪掉开头")
        p._run_ai()
        check("没配 Key 时不发请求、给出去哪配",
              p._ai_worker is None and "配 Key" in p.lb_ai.text(),
              p.lb_ai.text())
        check("按钮没被永久禁用（配好 Key 回来还能用）", p.b_ai.isEnabled())
    finally:
        ai.is_ready = old


def test_wiring():
    print("== 6. 接线（源码级，防改着改着接丢了）==")
    p = EditPage()
    clip = make_clip(os.path.join(TMP, "c5.mp4"))
    p.load_clip(clip)
    check("有输入框", p.ai_in is not None and p.ai_in.placeholderText() != "")
    check("有 AI 按钮", p.b_ai is not None and p.b_ai.text() == "AI 剪辑")
    check("有采用/放弃两个按钮",
          p.b_ai_apply.text() == "采用" and p.b_ai_drop.text() == "放弃")
    p.ai_in.setText("   ")
    p._run_ai()
    check("全空格等于没输入", "先说一句" in p.lb_ai.text(), p.lb_ai.text())

    src = open(os.path.join(ROOT, "app", "ui", "edit_page.py"),
               encoding="utf-8").read()
    check("ai_plan 用的是 dry_run（不是直接改文档）",
          "ai_edit.dry_run(" in src and "ai_edit.EditSession(" not in src)
    check("AI 调用跑在线程里", "_AiWorker" in src and "QThread" in src)


def test_thread_path():
    print("== 7. 线程路径：按钮真跑起来，结果回到界面上 ==")
    p = EditPage()
    p.load_clip(make_clip(os.path.join(TMP, "c6.mp4")))
    p.ai_ask = fake_ask({"tool": "add_trims",
                         "args": {"ranges": [{"start": 1.0, "end": 2.0,
                                              "reason": "等"}]}},
                        {"tool": "done", "args": {"say": "剪好了"}})
    old_ready, old_reason = ai.is_ready, ai.ready_reason
    ai.is_ready = lambda cfg=None: True
    try:
        p.ai_in.setText("剪掉开头")
        p._run_ai()
        check("按钮进入思考态", p.b_ai.text() == "AI 思考中…", p.b_ai.text())
        for _ in range(300):                  # 单次 qWait 会饿死线程，用轮询
            app.processEvents()
            if p._ai_worker is not None and p._ai_worker.isFinished():
                break
            time.sleep(0.02)
        app.processEvents()
        check("建议回到了界面上", "AI 建议" in p.lb_ai.text(), p.lb_ai.text())
        check("按钮恢复可用", p.b_ai.text() == "AI 剪辑" and p.b_ai.isEnabled())
        check("「采用」出现了", p.b_ai_apply.isVisibleTo(p))
        check("悬停能看到完整清单", "剪掉 1.00–2.00" in p.lb_ai.toolTip(),
              p.lb_ai.toolTip())
        p._ai_apply()
        check("采用后文档真的变了", len(p.ed.cuts) == 1, str(p.ed.cuts))
    finally:
        ai.is_ready, ai.ready_reason = old_ready, old_reason
        if p._ai_worker is not None:
            p._ai_worker.wait(3000)


def main():
    if not media.ffmpeg_exe():
        print("没有 ffmpeg，跳过")
        return 0
    for fn in (test_diff, test_plan_does_not_touch_doc, test_apply_and_drop,
               test_stale_plan_is_discarded, test_guards, test_wiring,
               test_thread_path):
        fn()
    print()
    if FAILS:
        print("AI EDIT UI TEST FAILED:", len(FAILS), FAILS)
        return 1
    print("AI EDIT UI TEST OK")
    return 0


if __name__ == "__main__":
    rc = main()
    # offscreen 下 Qt 页面（QMediaPlayer/QVideoWidget）退出清理会段错误
    # （rc=139/127，与 seg_test 同族的已知销毁坑）——断言到这里已全部跑完，
    # 硬退出把退出码钉成真实结果。
    sys.stdout.flush()
    os._exit(rc)
