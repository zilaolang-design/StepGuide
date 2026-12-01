# -*- coding: utf-8 -*-
"""统一重采样 / 超采样算法（v2.12 清晰度优化）。

以前四条链路各写各的：标注层用 LANCZOS 缩回、录屏帧用 BILINEAR、
预览用 Qt 双线性、超采样倍数随分辨率升高反而降到 1×。这里把底层规则
收敛成唯一入口，规则本身按图像类型分两类：

1. **带 alpha 的标注图层** → ``downsample_rgba()`` 用 ``BOX`` 面积平均。
   LANCZOS 有负 lobe，做 k 倍 → 1 倍缩回时会在**完全透明的区域**留下
   带颜色的振铃像素（实测 160×160 的圆有 230+ 个），叠到截图上就是
   用户说的「毛边 / 彩色亮边」。BOX 是纯粹的覆盖率平均，数学上正是
   超采样抗锯齿该有的结果，振铃为 0、色偏也最小。锐度靠提高 k 补，
   不靠锐化滤镜补。

2. **不透明的照片/截图帧** → ``downsample_rgb()`` 用 ``LANCZOS``。
   没有 alpha 就没有渗色问题，保留小字和细线的锐度更重要。

录屏帧另有 ``frame_resize()``：整数倍 ``reduce()`` 之后只做**一次**
LANCZOS，取代原来的 ``reduce + BILINEAR`` 两段重采样。

所有函数只改变内存里的像素，不改分辨率档位、不改码率，因此对最终
PNG / MP4 的体积几乎无影响。
"""
from PIL import Image

# 超采样倍数：够高才能把斜线/圆弧的覆盖率量化得细。
# 以前形状/文字固定 2×、播放角标 1×，放大看就是台阶。
SSAA_SHAPE = 4      # 矩形/椭圆/线/箭头/画笔/序号圆
SSAA_TEXT = 4       # 手打文字、文本框、键帽（对锯齿最敏感）
SSAA_MARKER = 3     # 自动点击标记瓦片（瓦片较大，3× 兼顾内存）
SSAA_BADGE = 4      # 播放角标等小图标

# 单张超采样图层的像素预算：超过就按标注包围盒裁 ROI，而不是整屏放大。
# 这样 4K/8K 也能保持高倍数，不会退化到 1×，内存也不爆。
ROI_PIXEL_BUDGET = 12_000_000


def downsample_rgba(layer, size, filt=None):
    """把 k 倍大的 RGBA 标注层缩回 size，默认 BOX 面积平均（无振铃毛边）。

    Pillow 对 ``RGBA`` 模式的 resize 会先在内部转成预乘 alpha（RGBa）再算，
    所以边缘像素的 RGB 会保持标注本色，不会被透明像素的 (0,0,0) 拉成灰边
    —— **千万不要再手工 premultiply 一次**，那会把边缘冲成白色（实测色偏
    从 1.3 飙到 63）。透明区预乘 RGB 恒为 0，BOX 平均后仍是 0，既没有暗边
    也没有 LANCZOS 负 lobe 留下的彩色振铃。

    ``filt`` 只给对比实验用（例如传 Image.LANCZOS 复现旧行为）；生产路径
    一律走默认 BOX。不引入 numpy 等额外依赖，录屏帧循环里也很快。
    """
    size = (max(1, int(size[0])), max(1, int(size[1])))
    if layer.size == size:
        return layer
    return layer.resize(size, filt if filt is not None else Image.BOX)


def downsample_rgb(img, size, filt=None):
    """不透明帧的缩放：单次 LANCZOS，保留小字锐度。"""
    size = (max(1, int(size[0])), max(1, int(size[1])))
    if img.size == size:
        return img
    return img.resize(size, filt if filt is not None else Image.LANCZOS)


def resize_rgba(layer, size, filt=None):
    """带 alpha 的图片任意缩放（自定义光标 / 插入图片）。

    缩小走 BOX（面积平均，透明区不渗色）；放大走 LANCZOS（源图本身已有
    抗锯齿，放大不会凭空造出覆盖不到的透明像素，锐度优先）。
    """
    size = (max(1, int(size[0])), max(1, int(size[1])))
    if layer.size == size:
        return layer
    if size[0] < layer.width or size[1] < layer.height:
        return downsample_rgba(layer, size, filt)
    return layer.resize(size, filt if filt is not None else Image.LANCZOS)


def ssaa_factor(area_px: int, k: int = SSAA_SHAPE) -> int:
    """按**实际需要绘制的区域面积**挑倍数，不再按整屏面积降级。

    返回 2~k 的整数倍；区域大到会超内存预算时才降，且最低 2（绝不再
    退回 1× 那种完全没有抗锯齿的状态）。
    """
    k = max(2, int(k))
    px = max(1, int(area_px))
    while k > 2 and px * k * k > ROI_PIXEL_BUDGET:
        k -= 1
    return k


def frame_resize(img, target_w: int):
    """录屏帧高质量降采样，返回 (新图, 缩放比 k)。

    4K→1600 直接 LANCZOS 要 ~130ms/帧（12fps 只有 83ms 预算），所以先用
    ``Image.reduce(n)`` 做整数倍面积平均（几毫秒），剩下那段非整数缩放
    **只做一次 LANCZOS**。旧版第二段用 BILINEAR，界面小字会明显发虚。

    宽高一律取偶数：yuv420p 要求偶数尺寸，奇数会让 x264 直接拒绝编码。
    """
    def _even(v):
        v = int(v)
        return v if v % 2 == 0 else v - 1

    if not target_w or img.width <= target_w:
        w, h = _even(img.width), _even(img.height)
        if (w, h) != img.size:
            return img.crop((0, 0, w, h)), 1.0
        return img, 1.0

    tw = _even(target_w)
    try:
        factor = int(img.width // tw)
        small = img.reduce(factor) if factor >= 2 else img
        h = _even(max(2, int(round(small.height * tw / float(small.width)))))
        if small.size != (tw, h):
            small = downsample_rgb(small, (tw, h))
        return small, tw / float(img.width)
    except Exception:
        h = _even(max(2, int(round(img.height * tw / float(img.width)))))
        return downsample_rgb(img, (tw, h)), tw / float(img.width)


def union_bbox(anns, pad: int = 12, limit=None):
    """所有矢量标注的包围盒并集（给 ROI 超采样用），clip 到画面内。"""
    xs0, ys0, xs1, ys1 = [], [], [], []
    for a in anns or []:
        boxes = []
        box = a.get("box")
        if box and len(box) >= 4:
            b = [float(v) for v in box[:4]]
            boxes.append((min(b[0], b[2]), min(b[1], b[3]),
                          max(b[0], b[2]), max(b[1], b[3])))
        for key in ("a", "b", "at"):
            p = a.get(key)
            if p and len(p) >= 2:
                x, y = float(p[0]), float(p[1])
                boxes.append((x, y, x, y))
        for p in (a.get("pts") or []):
            if len(p) >= 2:
                x, y = float(p[0]), float(p[1])
                boxes.append((x, y, x, y))
        for b in boxes:
            xs0.append(b[0]); ys0.append(b[1]); xs1.append(b[2]); ys1.append(b[3])
    if not xs0:
        return None
    x0 = max(0, int(min(xs0) - pad))
    y0 = max(0, int(min(ys0) - pad))
    x1 = int(max(xs1) + pad)
    y1 = int(max(ys1) + pad)
    if limit:
        x1 = min(limit[0], x1)
        y1 = min(limit[1], y1)
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1)


def shift_ann(a, dx: float, dy: float):
    """把一条标注的所有坐标平移到 ROI 局部坐标系（浅拷贝，不改原数据）。"""
    b = dict(a)
    for key in ("box",):
        v = b.get(key)
        if v and len(v) >= 4:
            b[key] = [float(v[0]) - dx, float(v[1]) - dy,
                      float(v[2]) - dx, float(v[3]) - dy]
    for key in ("a", "b", "at"):
        v = b.get(key)
        if v and len(v) >= 2:
            b[key] = [float(v[0]) - dx, float(v[1]) - dy] + list(v[2:])
    pts = b.get("pts")
    if pts:
        b["pts"] = [[float(p[0]) - dx, float(p[1]) - dy] + list(p[2:])
                    for p in pts if len(p) >= 2]
    return b
