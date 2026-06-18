"""图片 I/O 工具: 扫描、保存、叠加可视化。"""

from __future__ import annotations

import base64
import io
import logging
import shutil
from pathlib import Path

from PIL import Image

logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tiff", ".tif"}


def scan_images(folder: Path) -> list[Path]:
    """扫描文件夹中的图片文件, 按文件名排序。"""
    folder = Path(folder)
    if not folder.is_dir():
        raise FileNotFoundError(f"图片文件夹不存在: {folder}")
    images = sorted(
        p for p in folder.iterdir() if p.suffix.lower() in IMAGE_EXTENSIONS
    )
    logger.info("扫描到 %d 张图片: %s", len(images), folder)
    return images


def get_image_size(path: Path) -> tuple[int, int]:
    """获取图片尺寸 (width, height)。"""
    with Image.open(path) as img:
        return img.size


def image_to_base64(img: Image.Image, fmt: str = "PNG") -> str:
    """PIL Image 转 base64 字符串 (用于发送给 AI 视觉 API)。"""
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return base64.b64encode(buf.getvalue()).decode("utf-8")


def save_generation_result(
    result_path: Path,
    output_dir: Path,
    original_name: str,
    migration_name: str,
    index: int,
) -> Path:
    """保存生成结果图到输出目录。"""
    sub_dir = output_dir / f"{original_name}_{migration_name}"
    sub_dir.mkdir(parents=True, exist_ok=True)
    dest = sub_dir / f"gen_{index:03d}.png"
    shutil.copy2(result_path, dest)
    logger.info("生成结果已保存: %s", dest)
    return dest


def save_mask_overlay(
    overlay: Image.Image,
    output_dir: Path,
    original_name: str,
    migration_name: str,
    index: int,
) -> Path:
    """保存原图+mask 叠加标注图（仅本次迭代的红色区域）。"""
    sub_dir = output_dir / f"{original_name}_{migration_name}"
    sub_dir.mkdir(parents=True, exist_ok=True)
    dest = sub_dir / f"mask_{index:03d}.png"
    overlay.save(dest, "PNG")
    logger.info("mask 标注已保存: %s", dest)
    return dest


def save_single_mask(
    mask_path: Path,
    output_dir: Path,
    original_name: str,
    migration_name: str,
    index: int,
) -> Path:
    """保存单次迭代的 mask 原图（白色椭圆/矩形在透明背景上）。"""
    sub_dir = output_dir / f"{original_name}_{migration_name}"
    sub_dir.mkdir(parents=True, exist_ok=True)
    dest = sub_dir / f"single_mask_{index:03d}.png"
    shutil.copy2(mask_path, dest)
    logger.info("单次 mask 已保存: %s", dest)
    return dest
