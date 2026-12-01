# -*- coding: utf-8 -*-
"""标注重叠修复的验证 + 前后对比图。

1) 编号圆标两两不重叠（同页密集点击）；
2) 被推开的编号有引线拉回真实点击点；
3) 编号不压在别的鼠标标识上；
4) 极端情况（同一点连点 3 次）也能分开；
5) 出对比图：老逻辑（固定偏移直接叠）/ 新逻辑。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import math

from PIL import Image, ImageDraw

from app.core import annotate as A

OK = 0
FAIL = 0


def check(name, cond, extra=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("  OK   %s %s" % (name, extra))
    else:
        FAIL += 1
        print("  FAIL %s %s" % (name, extra))


def min_gap(layout):
    """所有编号圆标里最小的一对间距（圆心距离 - 两半径和）。"""
    worst = 1e9
    pts = [(it["bx"], it["by"], it["r"]) for it in layout]
    for i in range(len(pts)):
        for j in range(i + 1, len(pts)):
            d = math.hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1])
            worst = min(worst, d - pts[i][2] - pts[j][2])
    return worst


def main():
    S = 72
    size = (1280, 720)

    print("\n== 1. 同页密集点击：编号不许重叠 ==")
    marks = [(400 + 9 * i, 300 + 6 * i, i + 1) for i in range(6)]   # 6 次点击挤在 50px 内
    lay = A._layout_badges(marks, "cursor", S, "", size)
    gap = min_gap(lay)
    check("6 次密集点击编号互不重叠", gap > -1.0, "最小间隙=%.1fpx" % gap)
    check("间距留了余量（>=2px）", gap >= 2.0, "最小间隙=%.1fpx" % gap)
    check("确实把编号推开了（至少 3 颗带引线）",
          sum(1 for it in lay if it["leader"]) >= 3,
          "引线数=%d" % sum(1 for it in lay if it["leader"]))
    check("编号都在画面内",
          all(0 <= it["bx"] <= size[0] and 0 <= it["by"] <= size[1] for it in lay))
    check("密集点击只留 1 个鼠标箭头", sum(1 for it in lay if not it["dot"]) == 1,
          "箭头数=%d" % sum(1 for it in lay if not it["dot"]))
    check("其余点击退化成小圆点", sum(1 for it in lay if it["dot"]) == 5)

    print("\n== 2. 极端：同一点连点 3 次 ==")
    same = [(500, 300, n) for n in (1, 2, 3)]
    lay2 = A._layout_badges(same, "cursor", S, "", size)
    check("完全重合的编号也能分开", min_gap(lay2) >= 2.0,
          "最小间隙=%.1fpx" % min_gap(lay2))

    print("\n== 3. 编号不压别人的鼠标标识 ==")
    # 拉开一点：三颗都是完整箭头（不在同一个 0.85s 半径内）
    marks3 = [(300, 400, 1), (400, 402, 2), (500, 404, 3)]
    lay3 = A._layout_badges(marks3, "cursor", S, "", size)
    bad = 0
    for i, it in enumerate(lay3):
        for j, (mx, my, mn) in enumerate(marks3):
            if i == j:
                continue
            ox, oy, orad = A._marker_obstacle(mx, my, "cursor", S, "",
                                              dot_only=lay3[j]["dot"])
            if math.hypot(it["bx"] - ox, it["by"] - oy) < it["r"] + orad - 1.0:
                bad += 1
    check("没有编号落在别的箭头上", bad == 0, "违规=%d" % bad)
    check("分散的点击都保留完整箭头",
          all(not it["dot"] for it in lay3))

    print("\n== 4. 单点不位移（不能平白无故跑偏） ==")
    lay4 = A._layout_badges([(640, 360, 1)], "cursor", S, "", size)
    d0 = A._default_badge_center(640, 360, "cursor", S, "")
    check("单击时编号仍在默认位置",
          abs(lay4[0]["bx"] - d0[0]) < 1.5 and abs(lay4[0]["by"] - d0[1]) < 1.5,
          "偏移=(%.1f, %.1f)" % (lay4[0]["bx"] - d0[0], lay4[0]["by"] - d0[1]))
    check("单击不画引线", not lay4[0]["leader"])

    print("\n== 5. 各样式都能跑通 ==")
    base = Image.new("RGB", size, (255, 255, 255))
    for st, _label in A.MARKER_STYLES:
        out = A.annotate(base, clicks=[{"x": 400 + 8 * i, "y": 300, "n": i + 1}
                                       for i in range(4)],
                         number=1, color="#e74c3c", style=st, size=S)
        check("样式 %s 渲染正常" % st,
              out.size == size and out.mode == "RGB")

    print("\n== 6. 截图边界：贴着右下角的点击不许把编号挤出画面 ==")
    lay6 = A._layout_badges([(1270, 712, 1), (1272, 714, 2), (1268, 710, 3)],
                            "cursor", S, "", size)
    check("贴边编号仍完整在画面内",
          all(it["bx"] + it["r"] <= size[0] + 0.6 and
              it["by"] + it["r"] <= size[1] + 0.6 and
              it["bx"] - it["r"] >= -0.6 and it["by"] - it["r"] >= -0.6
              for it in lay6))

    print("\n== 7. 快捷键徽标避开点击 ==")
    # 点击就在左下角徽标的位置
    img7 = Image.new("RGB", size, (255, 255, 255))
    out7 = A.annotate(img7, clicks=[{"x": 60, "y": 676, "n": 1}],
                      number=1, keys_text="Ctrl+S", style="cursor", size=S)
    reg = out7.crop((0, 620, 200, 720))
    # 徽标底色（#de5222）被抬走后，原位置不该再有大片橙色
    orange = sum(1 for c in reg.getdata()
                 if c[0] > 180 and 60 < c[1] < 130 and c[2] < 90)
    check("徽标被点击挤开（原位置橙色变少）", orange < 2600, "橙色像素=%d" % orange)

    # ---- 前后对比图 ----
    print("\n== 8. 老教程自动补画（layout_ver 迁移） ==")
    import json
    import tempfile

    tmp = tempfile.mkdtemp(prefix="stepguide_layout_")
    os.environ["USERPROFILE"] = tmp
    os.environ["HOME"] = tmp
    from app.core import storage

    gdir = os.path.join(storage.guides_dir(), "abc123def456")
    os.makedirs(gdir, exist_ok=True)
    old = {"guid": "abc123def456", "name": "老教程", "category": "默认分类",
           "created": "2026-10-01 10:00:00", "app_name": "StepGuide 步骤宝",
           "badge_dirty_from": None,
           "steps": [{"idx": 1, "image": "step_001.png", "raw": "",
                      "clicks": [{"x": 300, "y": 300, "n": 1}]}]}
    with open(os.path.join(gdir, "guide.json"), "w", encoding="utf-8") as f:
        json.dump(old, f, ensure_ascii=False)
    g_old = storage.Guide.load("abc123def456")
    check("老教程读入后标记为最新排版",
          g_old is not None and g_old.layout_ver == storage.Guide.LAYOUT_VER,
          "layout_ver=%s" % (g_old.layout_ver if g_old else "-"))
    check("老教程被标脏（等打开编辑器时重画）",
          g_old is not None and g_old.badge_dirty_from == 0,
          "dirty=%s" % (g_old.badge_dirty_from if g_old else "-"))

    g_new = storage.Guide(name="新教程", category="__t__")
    g_new.save()
    g_new2 = storage.Guide.load(g_new.guid)
    check("新教程不会被误标脏",
          g_new2.layout_ver == storage.Guide.LAYOUT_VER and
          g_new2.badge_dirty_from is None)

    print("\n== 9. 生成前后对比图 ==")
    shot = Image.new("RGB", (1100, 620), (246, 247, 249))
    d = ImageDraw.Draw(shot)
    d.rounded_rectangle([60, 60, 1040, 560], radius=12, fill=(255, 255, 255),
                        outline=(214, 219, 226), width=2)
    d.rectangle([60, 60, 1040, 108], fill=(238, 241, 245))
    d.text((84, 76), "StepGuide  -  同一页连点 5 次", fill=(90, 98, 108))
    for i, y in enumerate((150, 220, 290)):
        d.rectangle([110, y, 380, y + 34], outline=(206, 212, 220))
    clicks = [{"x": 300 + 10 * i, "y": 300 + 7 * i, "n": i + 1} for i in range(5)]

    # 老逻辑：固定偏移直接叠（手工模拟）
    old = Image.new("RGBA", shot.size, (0, 0, 0, 0))
    lay = A._layout_badges([(c["x"], c["y"], c["n"]) for c in clicks],
                           "cursor", A.DEFAULT_SIZE, "", shot.size)
    for c in clicks:
        A._draw_marker(ImageDraw.Draw(old), old, shot.width, shot.height,
                       c["x"], c["y"], c["n"], "cursor", A.DEFAULT_SIZE,
                       "#e74c3c", "")
    old_img = Image.alpha_composite(shot.convert("RGBA"), old).convert("RGB")
    new_img = A.annotate(shot, clicks=clicks, number=1, keys_text="第 5 步",
                         style="cursor", size=A.DEFAULT_SIZE)

    pad = 24
    canvas = Image.new("RGB", (shot.width, shot.height * 2 + pad), (255, 255, 255))
    canvas.paste(old_img, (0, 0))
    canvas.paste(new_img, (0, shot.height + pad))
    lab = ImageDraw.Draw(canvas)
    lab.rectangle([0, shot.height, shot.width, shot.height + pad], fill=(30, 32, 36))
    lab.text((12, shot.height + 5), "v1.8 之前：编号固定偏移，密集点击糊成一团",
             fill=(255, 255, 255))
    lab.rectangle([0, 0, 300, 20], fill=(30, 32, 36))
    lab.text((8, 3), "v1.9 之后：编号互相让开 + 引线", fill=(255, 255, 255))
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_overlap_compare.png")
    canvas.save(p)
    check("对比图已生成", os.path.isfile(p), p)

    print("\n%d OK / %d FAIL" % (OK, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
