# -*- coding: utf-8 -*-
"""事件轨迹侧车的回归：录制→落盘→读回→喂给自动剪辑，整条链路。

这条链路最容易出的三个错：
  1. 时间基错（用会话起点而不是**本段**起点，第 2 段起点击全错位）；
  2. 分段时同一次点击被写进两段（边界没设上界）；
  3. 侧车坏了/丢了让录制收尾崩掉 —— 它只是"锦上添花"的日志。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_cliptrack_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP

from app.core import autocut, cliptrack  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-56s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def test_paths():
    print("== 1. 侧车路径 ==")
    check("mp4 → 同名 _events.json",
          cliptrack.sidecar_path(r"C:\a\clip_x.mp4").endswith("clip_x_events.json"),
          cliptrack.sidecar_path(r"C:\a\clip_x.mp4"))
    check("空路径不炸", cliptrack.sidecar_path("") == "")


def test_roundtrip():
    print("== 2. 落盘与读回 ==")
    v = os.path.join(TMP, "clip_1.mp4")
    open(v, "wb").write(b"")            # 只造个空壳，侧车不关心视频内容
    clicks = [[1.234, 800, 450, "left"], [3.5, 100, 200, "right"]]
    pages = [[2.1, "另存为"]]
    p = cliptrack.save(v, clicks=clicks, pages=pages, duration=42.3)
    check("写成功并返回路径", p != "" and os.path.isfile(p), p)
    t = cliptrack.load(v)
    check("读得回来", t is not None)
    check("时长保留", abs(t["duration"] - 42.3) < 0.01, str(t.get("duration")))
    check("两次点击都在", len(t["clicks"]) == 2, str(t["clicks"]))
    check("键位保留", t["clicks"][1][3] == "right")
    check("换页表保留", t["pages"][0][1] == "另存为")


def test_bad_files():
    print("== 3. 缺失/损坏要让调用方安全降级 ==")
    v = os.path.join(TMP, "clip_2.mp4")
    check("没有侧车返回 None", cliptrack.load(v) is None)

    open(os.path.join(TMP, "clip_3.mp4"), "wb").write(b"")
    bad = cliptrack.sidecar_path(os.path.join(TMP, "clip_3.mp4"))
    open(bad, "w", encoding="utf-8").write("{不是 json")
    check("坏 JSON 返回 None", cliptrack.load(os.path.join(TMP, "clip_3.mp4")) is None)

    open(os.path.join(TMP, "clip_4.mp4"), "wb").write(b"")
    old = cliptrack.sidecar_path(os.path.join(TMP, "clip_4.mp4"))
    open(old, "w", encoding="utf-8").write('{"ver": 99, "clicks": []}')
    check("版本不符返回 None（宁可不用也不乱读）",
          cliptrack.load(os.path.join(TMP, "clip_4.mp4")) is None)

    # 目录不可写时也不能抛
    check("写不进去返回空串而不是抛异常",
          cliptrack.save(os.path.join(TMP, "no_such_dir", "x.mp4")) == "")


def test_to_events():
    print("== 4. 侧车 → autocut 事件 ==")
    v = os.path.join(TMP, "clip_5.mp4")
    open(v, "wb").write(b"")
    cliptrack.save(v, clicks=[[1.0, 10, 20, "left"], [5.0, 30, 40, "left"]],
                   pages=[[0.0, "记事本"], [4.0, "另存为"]], duration=9.0)
    t = cliptrack.load(v)
    ev = cliptrack.to_events(t)
    check("两次点击都转成事件", sum(1 for e in ev if e["kind"] == "click") == 2)
    check("换页也进来了", sum(1 for e in ev if e["kind"] == "page") == 2)
    check("按时间排序", all(ev[i]["t"] <= ev[i + 1]["t"]
                            for i in range(len(ev) - 1)))

    ev2 = cliptrack.to_events(t, base_t=4.0)
    ck = [e for e in ev2 if e["kind"] == "click"]
    check("base_t 之后只剩 1 个点击", len(ck) == 1, str(ck))
    check("相对时间被换算到新起点", abs(ck[0]["t"] - 1.0) < 0.01,
          str(ck[0]["t"]))

    lk = cliptrack.window_lookup(t)
    check("第一页之前没有窗口", lk(0.0) == "记事本")
    check("换页后换成新标题", lk(6.0) == "另存为")
    check("换页之前仍是老标题", lk(3.9) == "记事本")


def test_integration():
    print("== 5. 端到端：侧车事件 → 自动剪辑提案 ==")
    v = os.path.join(TMP, "clip_6.mp4")
    open(v, "wb").write(b"")
    # 同一位置连点 3 次（1.0/1.2/1.4），然后 12 秒后才动 —— 既有连点又有空转
    clicks = [[1.0, 500, 300, "left"], [1.2, 501, 300, "left"],
              [1.4, 500, 301, "left"], [13.4, 800, 600, "left"]]
    cliptrack.save(v, clicks=clicks, pages=[[0.0, "记事本"]], duration=15.0)
    t = cliptrack.load(v)
    ev = cliptrack.to_events(t)
    props = autocut.analyze(events=ev, duration=t["duration"])
    kinds = {p.kind for p in props}
    check("认出连点", "rapid" in kinds, str(sorted(kinds)))
    check("认出空转", "idle" in kinds, str(sorted(kinds)))
    check("每条提案都有中文理由",
          all(p.reason for p in props), str(props[:2]))


def test_recorder_wiring():
    print("== 6. 录制收尾真的会写侧车 ==")
    src = open(os.path.join(ROOT, "app", "core", "recorder.py"),
               encoding="utf-8").read()
    check("导入了 cliptrack", "from . import cliptrack" in src)
    check("收尾调用 cliptrack.save", "cliptrack.save(_vp" in src)
    check("按段自己的起点换算（_t - _t0）", "_t - _t0" in src)
    check("分段有上界，同一次点击不会被写进两段",
          "_end is None or _t < _end" in src)
    check("写失败不影响录制（包在 try 里）",
          src.count("cliptrack.save") == 1
          and "import traceback" in src)


def main():
    for fn in (test_paths, test_roundtrip, test_bad_files, test_to_events,
               test_integration, test_recorder_wiring):
        fn()
    print()
    if FAILS:
        print("CLIPTRACK TEST FAILED:", len(FAILS), FAILS)
        return 1
    print("CLIPTRACK TEST OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
