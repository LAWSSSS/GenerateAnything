"""V2 蒙版绘制: 生成旋转椭圆 mask（模拟人工画笔涂鸦）。

与 v1 的矩形 mask 不同，v2 产出的椭圆 mask 可以有任意旋转角度，
使 ComfyUI 生成的迁移物体呈现不同姿态和融合效果。
"""

from __future__ import annotations

import logging
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

logger = logging.getLogger(__name__)


def generate_brush_mask(
    canvas_w: int,
    canvas_h: int,
    cx: int,
    cy: int,
    ellipse_w: int,
    ellipse_h: int,
    angle: float = 0.0,
    blur_radius: int = 15,
) -> Image.Image:
    """生成旋转椭圆 mask 图片 (RGBA, 白色=mask区域)。

    Args:
        canvas_w, canvas_h: 最终 mask 画布尺寸（= 背景图尺寸）
        cx, cy: 椭圆中心在画布上的坐标
        ellipse_w, ellipse_h: 椭圆未旋转时的宽、高
        angle: 顺时针旋转角度（度）
        blur_radius: 边缘高斯模糊半径，模拟画笔软边

    Returns:
        RGBA Image，mask 区域为白色不透明，其余透明。
    """
    ellipse_w = max(10, ellipse_w)
    ellipse_h = max(10, ellipse_h)
    pad = blur_radius * 2 + 4
    local_w = ellipse_w + pad * 2
    local_h = ellipse_h + pad * 2

    local = Image.new("L", (local_w, local_h), 0)
    draw = ImageDraw.Draw(local)
    x0 = pad
    y0 = pad
    draw.ellipse([x0, y0, x0 + ellipse_w, y0 + ellipse_h], fill=255)

    if abs(angle) > 0.5:
        local = local.rotate(-angle, resample=Image.BICUBIC, expand=True)

    if blur_radius > 0:
        local = local.filter(ImageFilter.GaussianBlur(blur_radius))

    rw, rh = local.size
    paste_x = cx - rw // 2
    paste_y = cy - rh // 2

    canvas_l = Image.new("L", (canvas_w, canvas_h), 0)

    src_x0 = max(0, -paste_x)
    src_y0 = max(0, -paste_y)
    dst_x0 = max(0, paste_x)
    dst_y0 = max(0, paste_y)
    copy_w = min(rw - src_x0, canvas_w - dst_x0)
    copy_h = min(rh - src_y0, canvas_h - dst_y0)

    if copy_w <= 0 or copy_h <= 0:
        logger.warning("椭圆 mask 完全超出画布边界: center=(%d,%d)", cx, cy)
        return _to_rgba(canvas_l)

    region = local.crop((src_x0, src_y0, src_x0 + copy_w, src_y0 + copy_h))
    canvas_l.paste(region, (dst_x0, dst_y0))

    return _to_rgba(canvas_l)


def _to_rgba(grayscale: Image.Image) -> Image.Image:
    """灰度 mask → RGBA (白色 + alpha=灰度值)。"""
    arr = np.array(grayscale)
    rgba = np.zeros((*arr.shape, 4), dtype=np.uint8)
    rgba[..., 0] = 255
    rgba[..., 1] = 255
    rgba[..., 2] = 255
    rgba[..., 3] = arr
    return Image.fromarray(rgba, "RGBA")


def mask_to_coverage(mask_img: Image.Image, threshold: int = 30) -> np.ndarray:
    """从 RGBA mask 图片提取 bool coverage map。

    alpha > threshold 的像素视为已覆盖。
    """
    arr = np.array(mask_img)
    if arr.ndim == 3 and arr.shape[2] == 4:
        return arr[:, :, 3] > threshold
    return arr > threshold
