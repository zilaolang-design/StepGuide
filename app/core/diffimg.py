# -*- coding: utf-8 -*-
"""画面变化检测：判断前后两张截图是否属于"同一页面"（窗口内容没变）。

做法：缩到 96x54 灰度，逐像素比较。
- 鼠标移动、按钮 hover 高亮这类细节差异只占极小比例，会被阈值吃掉；
- 打开菜单、切换页面、弹出对话框这类结构性变化，差异比例会远超阈值。
"""
from PIL import Image

GRAY_SIZE = (96, 54)      # 缩略尺寸：够快，也够敏感
PIXEL_TOL = 12            # 单像素灰度差超过它才算"变了"
MEAN_TOL = 16.0           # 全图平均灰度差上限，防止整体亮度漂移被误判

# 灵敏度档位 -> (差异像素占比阈值, 中文说明)
LEVELS = {
    "low": 0.0025,        # 低：只有非常明显的改动才算换页（合并更多）
    "mid": 0.0060,        # 标准
    "high": 0.0150,       # 高：轻微改动也算换页（合并更少）
}


def signature(img: Image.Image) -> bytes:
    """把截图压成固定尺寸灰度指纹（bytes，便于快速比较）。"""
    return img.convert("L").resize(GRAY_SIZE, Image.BILINEAR).tobytes()


def difference(a: bytes, b: bytes):
    """返回 (差异像素占比 0~1, 平均灰度差 0~255)。"""
    if not a or not b or len(a) != len(b):
        return 1.0, 255.0
    try:
        import numpy as np
        x = np.frombuffer(a, dtype=np.uint8).astype(np.int16)
        y = np.frombuffer(b, dtype=np.uint8).astype(np.int16)
        d = np.abs(x - y)
        return float((d > PIXEL_TOL).mean()), float(d.mean())
    except Exception:
        n = len(a)
        big = 0
        total = 0
        for i in range(n):
            v = abs(a[i] - b[i])
            total += v
            if v > PIXEL_TOL:
                big += 1
        return big / float(n), total / float(n)


def same_page(a: bytes, b: bytes, tol: float = 0.006) -> bool:
    """两张截图是否属于同一页面（窗口没变化）。"""
    ratio, mean = difference(a, b)
    return ratio <= tol and mean <= MEAN_TOL


def level_value(level: str) -> float:
    return LEVELS.get(level, LEVELS["mid"])
