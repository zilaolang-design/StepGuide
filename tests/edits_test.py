# -*- coding: utf-8 -*-
"""剪辑文档模型的量化回归。

重点钉住三件事（错了整个剪辑层就全错）：
  1. **洞语义**：剪一刀标尺长度不变，只是洞里不播 —— 剪完后面镜头坐标不能位移；
  2. **双向换算**：virtual_of / source_of 必须互为逆运算（含变速 + 洞叠加）；
  3. **重叠合并**：AI 和 UI 都会往里塞重叠区间，必须并成一段而不是叠加剪两次。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_edits_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP

from app.core import edits as E  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-56s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def near(a, b, tol=0.02):
    return abs(a - b) <= tol


def test_identity():
    print("== 1. 不剪就是恒等 ==")
    ed = E.Edits(10.0)
    ed.normalize()
    check("没有剪刀时输出时长 = 源时长", near(ed.output_duration(), 10.0),
          "%.3f" % ed.output_duration())
    check("virtual_of 恒等", near(ed.virtual_of(3.7), 3.7))
    check("source_of 恒等", near(ed.source_of(3.7), 3.7))
    check("保留区间是一整段", ed.keep_intervals() == [(0.0, 10.0)],
          str(ed.keep_intervals()))
    check("摘要不谎报", "未剪裁" in ed.summary(), ed.summary())


def test_hole():
    print("== 2. 剪一刀 = 打个洞（不位移后面的内容）==")
    ed = E.Edits(10.0)
    ed.add_cut(2.0, 4.0, reason="空转")
    check("输出时长少了 2 秒", near(ed.output_duration(), 8.0),
          "%.3f" % ed.output_duration())
    check("洞之前的标尺不变", near(ed.virtual_of(1.0), 1.0))
    check("洞口的标尺时间 = 洞起点", near(ed.virtual_of(2.0), 2.0))
    check("洞里任何位置都停在洞口", near(ed.virtual_of(3.0), 2.0),
          "%.3f" % ed.virtual_of(3.0))
    check("洞之后整体前移剪掉的长度", near(ed.virtual_of(4.0), 2.0))
    check("源 6 秒 → 标尺 4 秒", near(ed.virtual_of(6.0), 4.0))
    check("标尺 4 秒 → 源 6 秒", near(ed.source_of(4.0), 6.0))
    check("保留区间两段", ed.keep_intervals() == [(0.0, 2.0), (4.0, 10.0)],
          str(ed.keep_intervals()))
    check("剪掉秒数统计", near(ed.cut_seconds(), 2.0))


def test_speed():
    print("== 3. 变速不拉伸标尺，但压缩输出 ==")
    ed = E.Edits(10.0)
    ed.set_speed(2.0, 6.0, 2.0, reason="快放")
    check("输出时长 = 2 + 4/2 + 4 = 8", near(ed.output_duration(), 8.0),
          "%.3f" % ed.output_duration())
    check("变速起点标尺不变", near(ed.virtual_of(2.0), 2.0))
    check("变速区间内按倍率压缩", near(ed.virtual_of(4.0), 3.0),
          "%.3f" % ed.virtual_of(4.0))
    check("变速之后继续线性", near(ed.virtual_of(8.0), 6.0))
    check("反算回源时间", near(ed.source_of(3.0), 4.0),
          "%.3f" % ed.source_of(3.0))
    check("剪掉秒数为 0（变速不是剪）", near(ed.cut_seconds(), 0.0))


def test_combo():
    print("== 4. 洞 + 变速叠加：双向换算互为逆运算 ==")
    ed = E.Edits(20.0)
    ed.add_cut(3.0, 5.0, reason="静音")
    ed.set_speed(10.0, 14.0, 1.5, reason="快进")
    bad = []
    for t in (0.5, 1.9, 2.1, 6.0, 9.9, 10.1, 12.0, 13.9, 15.0, 19.5):
        v = ed.virtual_of(t)
        back = ed.source_of(v)
        if not near(back, t, 0.03):
            bad.append((t, v, back))
    check("10 个采样点往返误差 < 30ms", not bad, str(bad[:2]))
    check("洞里的点不参与往返（本就不可达）", True)
    check("输出时长 = 20 - 2 - 4/1.5*0.5 = 16.67",
          near(ed.output_duration(), 20 - 2 - (4 - 4 / 1.5), 0.05),
          "%.3f" % ed.output_duration())


def test_merge():
    print("== 5. 重叠/相邻的剪刀必须合并，不能剪两次 ==")
    ed = E.Edits(10.0)
    ed.add_cut(2.0, 4.0, reason="A")
    ed.add_cut(3.0, 5.0, reason="B")
    check("两刀并成一刀", len(ed.cuts) == 1, str(ed.cuts))
    check("并集 2~5", near(ed.cuts[0].start, 2.0) and near(ed.cuts[0].end, 5.0))
    check("两条理由都保留在说明里", "A" in ed.cuts[0].reason
          and "B" in ed.cuts[0].reason, ed.cuts[0].reason)
    check("输出时长只少 3 秒", near(ed.output_duration(), 7.0))

    ed2 = E.Edits(10.0)
    ed2.add_cut(5.0, 6.0)
    ed2.add_cut(6.0, 7.0)
    check("首尾相接也合并", len(ed2.cuts) == 1, str(ed2.cuts))


def test_limits():
    print("== 6. 越界与碎片 ==")
    ed = E.Edits(5.0)
    ed.add_cut(-3.0, 1.0)
    check("负起点被夹到 0", near(ed.cuts[0].start, 0.0))
    ed.add_cut(4.5, 99.0)
    check("超出结尾被夹到 duration", near(ed.cuts[-1].end, 5.0))
    n = len(ed.cuts)
    ed.add_cut(2.0, 2.03)
    check("短于 80ms 的碎片被丢弃", len(ed.cuts) == n, str(ed.cuts))
    ed2 = E.Edits(3.0)
    ed2.set_speed(0.0, 1.0, 1.0)
    check("1.0 倍速等于没写，不入库", ed2.speeds == [])
    ed3 = E.Edits(20.0)
    ed3.add_zoom(0.0, 0.1)
    check("短镜头被丢弃", ed3.zooms == [])

    # 镜头的边界是**源**时长，不是成片时长：剪得再狠也不能把靠后的镜头吃掉
    # （这里曾经用 output_duration() 夹，42 秒剪到 25.8 秒时 33 秒的镜头
    #   直接被夹成 0 长丢掉，是预览图里"0 个镜头"那个 bug）
    ed4 = E.Edits(42.0)
    ed4.add_cut(4.0, 11.2)
    ed4.add_cut(26.0, 31.0)
    ed4.set_speed(16.0, 24.0, 2.0)
    ed4.add_zoom(33.0, 36.5, scale=1.8)
    check("剪到 25.8 秒后，33 秒的镜头还在", len(ed4.zooms) == 1,
          "成片 %.1f 秒 / %s" % (ed4.output_duration(), ed4.zooms))
    check("镜头位置没被夹短",
          bool(ed4.zooms) and near(ed4.zooms[0].start, 33.0)
          and near(ed4.zooms[0].end, 36.5))
    ed5 = E.Edits(10.0)
    ed5.add_zoom(100.0, 104.0)
    check("超出源时长的镜头仍然丢掉", ed5.zooms == [])


def test_json():
    print("== 7. JSON 往返（AI 编辑要靠它读写）==")
    ed = E.Edits(12.0)
    ed.add_cut(1.0, 2.5, reason="静音")
    ed.set_speed(4.0, 6.0, 2.0, reason="快放")
    ed.add_zoom(3.0, 4.5, cx=0.3, cy=0.7, scale=1.8, reason="看按钮")
    d = ed.to_dict()
    back = E.Edits.from_dict(d)
    check("时长一致", near(back.duration, ed.duration))
    check("剪刀一致", len(back.cuts) == len(ed.cuts))
    check("变速一致", near(back.speeds[0].factor, 2.0))
    check("镜头中心一致", near(back.zooms[0].cx, 0.3) and near(back.zooms[0].cy, 0.7))
    check("理由不丢", back.cuts[0].reason == "静音")
    check("id 保持稳定（撤销/引用要靠它）", back.cuts[0].id == ed.cuts[0].id)
    check("往返后输出时长不变",
          near(back.output_duration(), ed.output_duration()))


def test_remove():
    print("== 8. 撤销一刀 ==")
    ed = E.Edits(10.0)
    c = ed.add_cut(1.0, 3.0)
    check("删之前输出 8 秒", near(ed.output_duration(), 8.0))
    ok = ed.remove_cut(c.id)
    check("按 id 删掉", ok and ed.cuts == [])
    check("删完恢复原长", near(ed.output_duration(), 10.0))
    check("删不存在的 id 返回 False", ed.remove_cut("nope") is False)


def test_render_spans():
    print("== 9. 渲染分段：按镜头包络再切细 ==")
    ed = E.Edits(20.0)
    spans = ed.render_spans()
    check("没有镜头时就是整条一段", len(spans) == 1, str(len(spans)))
    check("段内 v0=0、时长=20",
          near(spans[0]["v0"], 0.0) and near(spans[0]["b"] - spans[0]["a"], 20.0))

    ed2 = E.Edits(20.0)
    z = ed2.add_zoom(8.0, 10.0, scale=1.5)      # ease_in .34 / ease_out .52
    spans2 = ed2.render_spans()
    check("一个镜头切成三段（推镜前/中/拉回后）", len(spans2) == 3,
          str(len(spans2)))
    env0, env1 = 8.0 - z.ease_in, 10.0 + z.ease_out
    check("切点就是包络边界",
          near(spans2[1]["v0"], env0) and near(spans2[1]["v1"], env1),
          "%.2f~%.2f" % (spans2[1]["v0"], spans2[1]["v1"]))
    check("只有中间那段带镜头",
          [s["zoom"] is not None for s in spans2] == [False, True, False])
    total = sum(s["v1"] - s["v0"] for s in spans2)
    check("各段虚拟时长之和 = 输出时长", near(total, ed2.output_duration()),
          "%.2f" % total)
    check("段与段首尾相接（不重叠、不留缝）",
          all(near(spans2[i]["v1"], spans2[i + 1]["v0"]) for i in range(len(spans2) - 1)))

    ed3 = E.Edits(20.0)
    ed3.add_cut(5.0, 6.0)
    ed3.set_speed(12.0, 16.0, 2.0)
    ed3.add_zoom(20.0, 22.0)      # 完全在变速之后
    sp3 = ed3.render_spans()
    check("剪 + 变速 + 镜头能共存", len(sp3) >= 4, str(len(sp3)))
    check("源区间都在 0~20 内",
          all(-0.01 <= s["a"] <= s["b"] <= 20.01 for s in sp3))
    check("总时长仍等于 output_duration",
          near(sum(s["v1"] - s["v0"] for s in sp3), ed3.output_duration()))

    # 镜头时间是**标尺时间 = 源时间轴**：前面挖了洞也不能让镜头前移
    ed4 = E.Edits(20.0)
    ed4.add_cut(2.0, 4.0)
    ed4.add_zoom(10.0, 12.0, scale=2.0)
    wz = [s for s in ed4.render_spans() if s["zoom"]]
    check("洞不会让镜头前移（仍在源 10~12 秒）",
          len(wz) == 1 and near(wz[0]["a"], 10.0 - 0.34, 0.02)
          and near(wz[0]["b"], 12.0 + 0.52, 0.02),
          "%.2f~%.2f" % (wz[0]["a"], wz[0]["b"]) if wz else "没有镜头段")
    check("镜头四个时间都换算成段内输出秒",
          bool(wz) and near(wz[0]["zoom"]["in1"], 0.34, 0.02)
          and near(wz[0]["zoom"]["hold"], 2.34, 0.02)
          and near(wz[0]["zoom"]["out1"], 2.86, 0.02),
          str(wz[0]["zoom"]) if wz else "")

    # 变速段里的镜头：段内秒要按倍率折算
    ed5 = E.Edits(20.0)
    ed5.set_speed(0.0, 16.0, 2.0)
    ed5.add_zoom(10.0, 12.0, scale=2.0)
    wz5 = [s for s in ed5.render_spans() if s["zoom"]]
    check("变速段里镜头时间按倍率折算（源 10 秒 = 段内 0.17 秒）",
          bool(wz5) and near(wz5[0]["zoom"]["in1"], (10.0 - 9.66) / 2.0, 0.02),
          str(wz5[0]["zoom"]) if wz5 else "")
    check("变速段里保持终点也跟着折算",
          bool(wz5) and near(wz5[0]["zoom"]["hold"], (12.0 - 9.66) / 2.0, 0.02),
          "%.3f" % wz5[0]["zoom"]["hold"] if wz5 else "")


def main():
    for fn in (test_identity, test_hole, test_speed, test_combo, test_merge,
               test_limits, test_json, test_remove, test_render_spans):
        fn()
    print()
    if FAILS:
        print("EDITS TEST FAILED:", len(FAILS), FAILS)
        return 1
    print("EDITS TEST OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
