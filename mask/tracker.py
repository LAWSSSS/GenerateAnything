"""Mask 生成、累积跟踪与覆盖率管理。

职责:
1. 用 PIL 生成 RGBA mask 图片 (白色矩形 = v1 涂鸦区域)
2. 用旋转椭圆生成 RGBA mask (v2 brush 模式)
3. 维护 numpy bool 数组跟踪累积已涂鸦区域
4. 计算覆盖率
5. 提供网格 fallback (AI 失败时)
6. 生成 原图+mask 叠加可视化图
"""

from __future__ import annotations

import logging
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from mask.brush_painter import generate_brush_mask, mask_to_coverage

logger = logging.getLogger(__name__)


@dataclass
class Region:
    x1: int
    y1: int
    x2: int
    y2: int

    @property
    def width(self) -> int:
        return self.x2 - self.x1

    @property
    def height(self) -> int:
        return self.y2 - self.y1

    @property
    def area(self) -> int:
        return self.width * self.height

    def clamp(self, img_w: int, img_h: int) -> "Region":
        return Region(
            x1=max(0, min(self.x1, img_w)),
            y1=max(0, min(self.y1, img_h)),
            x2=max(0, min(self.x2, img_w)),
            y2=max(0, min(self.y2, img_h)),
        )


class MaskTracker:
    """跟踪累积涂鸦区域并生成 mask 图片。"""

    def __init__(self, width: int, height: int, tmp_dir: Path | None = None):
        self.width = width
        self.height = height
        self.coverage_map = np.zeros((height, width), dtype=bool)
        self._tmp_dir = tmp_dir or Path(tempfile.mkdtemp(prefix="mask_"))
        self._tmp_dir.mkdir(parents=True, exist_ok=True)
        self._region_count = 0

        # 网格 fallback 状态
        self._grid_rows = 4
        self._grid_cols = 4
        self._grid_index = 0

    def generate_mask_image(self, region: Region) -> Path:
        """生成 RGBA mask 图片: 指定矩形区域白色不透明, 其余全透明。"""
        region = region.clamp(self.width, self.height)
        img = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rectangle(
            [region.x1, region.y1, region.x2, region.y2],
            fill=(255, 255, 255, 255),
        )
        self._region_count += 1
        path = self._tmp_dir / f"mask_{self._region_count:04d}.png"
        img.save(path, "PNG")
        logger.debug("mask 图片已生成: %s (区域: %s)", path, region)
        return path

    def generate_brush_mask_image(
        self,
        cx: int,
        cy: int,
        ellipse_w: int,
        ellipse_h: int,
        angle: float,
        blur_radius: int = 15,
    ) -> Path:
        """V2: 生成旋转椭圆 mask 图片。"""
        mask_img = generate_brush_mask(
            self.width, self.height,
            cx, cy, ellipse_w, ellipse_h,
            angle=angle, blur_radius=blur_radius,
        )
        self._region_count += 1
        path = self._tmp_dir / f"mask_{self._region_count:04d}.png"
        mask_img.save(path, "PNG")
        logger.debug(
            "brush mask 已生成: %s (center=(%d,%d) size=%dx%d angle=%.1f)",
            path, cx, cy, ellipse_w, ellipse_h, angle,
        )
        return path

    def add_region(self, region: Region) -> None:
        """记录已涂鸦区域到累积 map (v1 矩形)。"""
        r = region.clamp(self.width, self.height)
        self.coverage_map[r.y1 : r.y2, r.x1 : r.x2] = True

    def add_mask_image(self, mask_path: Path) -> None:
        """从 mask 图片更新累积 coverage (v2 椭圆)。"""
        mask_img = Image.open(mask_path)
        cov = mask_to_coverage(mask_img, threshold=30)
        h, w = cov.shape[:2]
        mh, mw = self.coverage_map.shape
        ch, cw = min(h, mh), min(w, mw)
        self.coverage_map[:ch, :cw] |= cov[:ch, :cw]

    def get_coverage(self) -> float:
        """当前覆盖率 (0.0 ~ 1.0)。"""
        return float(self.coverage_map.sum() / self.coverage_map.size)

    def get_overlay_image(self, original: Image.Image) -> Image.Image:
        """生成 原图 + 半透明红色 mask 叠加图。

        用途:
        1. 发送给 AI 视觉 API 分析哪些区域未覆盖
        2. 保存为每次迭代的 mask 标注记录
        """
        overlay = original.copy().convert("RGBA")

        mask_layer = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 0))
        mask_data = np.array(mask_layer)
        mask_data[self.coverage_map, :] = [255, 60, 60, 128]  # 半透明红色
        mask_layer = Image.fromarray(mask_data)

        overlay = Image.alpha_composite(overlay, mask_layer)
        return overlay.convert("RGB")

    def get_fallback_region(self) -> Region | None:
        """网格扫描: AI 失败时按顺序选择第一个未被充分覆盖的网格块。"""
        cell_h = self.height // self._grid_rows
        cell_w = self.width // self._grid_cols
        total_cells = self._grid_rows * self._grid_cols

        for _ in range(total_cells):
            idx = self._grid_index % total_cells
            self._grid_index += 1

            row = idx // self._grid_cols
            col = idx % self._grid_cols

            y1 = row * cell_h
            x1 = col * cell_w
            y2 = min(y1 + cell_h, self.height)
            x2 = min(x1 + cell_w, self.width)

            cell_coverage = self.coverage_map[y1:y2, x1:x2]
            if cell_coverage.mean() < 0.5:
                return Region(x1=x1, y1=y1, x2=x2, y2=y2)

        return None

    def reset(self) -> None:
        """切换迁移图时重置累积状态。"""
        self.coverage_map[:] = False
        self._grid_index = 0
        logger.info("mask 累积已重置")
