#!/usr/bin/env python3
"""冒烟测试: 验证 Gradio API 连通 + 单次万物迁移调用。

用法:
    python smoke_test.py

会创建测试图片, 调用 /_run_2, 验证返回结果。
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw


def create_test_images(tmp_dir: Path) -> tuple[Path, Path, Path]:
    """创建测试用的原图、迁移图和 mask 图。"""
    # 原图: 640x480 蓝色渐变
    original = Image.new("RGB", (640, 480), (30, 60, 120))
    draw = ImageDraw.Draw(original)
    for y in range(0, 480, 20):
        draw.rectangle([0, y, 640, y + 10], fill=(50, 100 + y // 4, 180))
    original_path = tmp_dir / "test_original.png"
    original.save(original_path)

    # 迁移图: 640x480 橙色
    migration = Image.new("RGB", (640, 480), (220, 140, 50))
    draw2 = ImageDraw.Draw(migration)
    for x in range(0, 640, 30):
        draw2.rectangle([x, 0, x + 15, 480], fill=(240, 180, 80))
    migration_path = tmp_dir / "test_migration.png"
    migration.save(migration_path)

    # mask: RGBA, 中心区域白色不透明, 其余透明
    mask = Image.new("RGBA", (640, 480), (0, 0, 0, 0))
    draw3 = ImageDraw.Draw(mask)
    draw3.rectangle([160, 120, 480, 360], fill=(255, 255, 255, 255))
    mask_path = tmp_dir / "test_mask.png"
    mask.save(mask_path)

    return original_path, migration_path, mask_path


def test_gradio_connection():
    """测试 1: 验证 gradio_client 能连接。"""
    print("=" * 50)
    print("[测试 1] 连接 Gradio 服务...")
    try:
        from gradio_client import Client
        client = Client("http://10.180.34.13:7860")
        print(f"  连接成功! API endpoints: {len(client.view_api(return_format='dict').get('named_endpoints', {}))}")
        return True
    except Exception as e:
        print(f"  连接失败: {e}")
        return False


def test_single_migration():
    """测试 2: 执行单次万物迁移 API 调用。"""
    print("=" * 50)
    print("[测试 2] 执行单次万物迁移...")

    with tempfile.TemporaryDirectory(prefix="smoke_") as tmp:
        tmp_dir = Path(tmp)
        original_path, migration_path, mask_path = create_test_images(tmp_dir)
        print(f"  测试图片已创建: {tmp_dir}")

        try:
            from gradio_api.client import MigrationClient
            client = MigrationClient("http://10.180.34.13:7860")
            result = client.run_migration(
                migration_img=migration_path,
                original_img=original_path,
                mask_img=mask_path,
            )
            print(f"  生成成功! 结果路径: {result}")
            print(f"  文件存在: {result.exists()}, 大小: {result.stat().st_size} bytes")
            return True
        except Exception as e:
            print(f"  生成失败: {e}")
            import traceback
            traceback.print_exc()
            return False


def test_mask_tracker():
    """测试 3: 验证 mask 生成和覆盖率计算。"""
    print("=" * 50)
    print("[测试 3] 验证 mask 生成和覆盖率...")

    from mask.tracker import MaskTracker, Region

    tracker = MaskTracker(640, 480)
    assert tracker.get_coverage() == 0.0, "初始覆盖率应为 0"

    region = Region(x1=100, y1=100, x2=300, y2=300)
    mask_path = tracker.generate_mask_image(region)
    tracker.add_region(region)

    coverage = tracker.get_coverage()
    expected = (200 * 200) / (640 * 480)
    print(f"  mask 图片: {mask_path}")
    print(f"  覆盖率: {coverage:.4f} (预期: {expected:.4f})")
    assert abs(coverage - expected) < 0.001, f"覆盖率不符: {coverage} vs {expected}"

    # 测试网格 fallback
    fallback = tracker.get_fallback_region()
    assert fallback is not None, "应能返回 fallback 区域"
    print(f"  网格 fallback: ({fallback.x1},{fallback.y1})-({fallback.x2},{fallback.y2})")

    # 测试叠加图
    original = Image.new("RGB", (640, 480), (100, 100, 100))
    overlay = tracker.get_overlay_image(original)
    print(f"  叠加图尺寸: {overlay.size}")

    print("  全部通过!")
    return True


def main():
    print("\n万物迁移自动化 - 冒烟测试\n")

    results = {}
    results["mask_tracker"] = test_mask_tracker()
    results["gradio_connection"] = test_gradio_connection()

    if results["gradio_connection"]:
        results["single_migration"] = test_single_migration()
    else:
        results["single_migration"] = False
        print("\n[测试 2] 跳过 (Gradio 连接失败)")

    print("\n" + "=" * 50)
    print("测试结果汇总:")
    for name, passed in results.items():
        status = "PASS" if passed else "FAIL"
        print(f"  [{status}] {name}")

    all_passed = all(results.values())
    print(f"\n{'全部通过!' if all_passed else '有测试失败, 请检查上方输出。'}")
    sys.exit(0 if all_passed else 1)


if __name__ == "__main__":
    main()
