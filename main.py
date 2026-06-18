#!/usr/bin/env python3
"""万物迁移 24h 全自动生成系统 - 主入口。

用法:
    python main.py                    # 使用默认 config.yaml
    python main.py --config my.yaml   # 指定配置文件
    AI_API_KEY=xxx python main.py     # 通过环境变量传入 AI Key
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import sys
import time
from datetime import datetime
from pathlib import Path

import yaml
from PIL import Image

from ai_vision.provider import create_provider
from gradio_api.client import MigrationClient
from mask.tracker import MaskTracker, Region
import numpy as np
from utils.image_utils import (
    get_image_size,
    image_to_base64,
    save_generation_result,
    save_mask_overlay,
    save_single_mask,
    scan_images,
)

logger = logging.getLogger("gradio_auto")


def setup_logging(log_level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[
            logging.StreamHandler(sys.stdout),
        ],
    )


def load_config(config_path: Path) -> dict:
    config_path = config_path.resolve()
    config_dir = config_path.parent

    with open(config_path, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)

    # 替换 ${ENV_VAR} 引用
    ai_key = cfg.get("ai_vision", {}).get("api_key", "")
    if ai_key.startswith("${") and ai_key.endswith("}"):
        env_name = ai_key[2:-1]
        cfg["ai_vision"]["api_key"] = os.environ.get(env_name, "")

    # 将相对路径解析为基于 config.yaml 所在目录的绝对路径
    for key in ("original_images", "migration_images", "output"):
        p = cfg.get("paths", {}).get(key, "")
        if p and not Path(p).is_absolute():
            cfg["paths"][key] = str((config_dir / p).resolve())

    return cfg


def append_log(output_dir: Path, entry: dict) -> None:
    """追加一条 JSONL 运行日志。"""
    log_file = output_dir / "run_log.jsonl"
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _validate_result_aspect(
    result_path: Path,
    expected_w: int,
    expected_h: int,
    tolerance: float = 0.3,
) -> bool:
    """校验结果图宽高比是否与背景图一致，过滤服务器返回的错误图。"""
    try:
        with Image.open(result_path) as img:
            rw, rh = img.size
        result_ar = rw / max(rh, 1)
        expected_ar = expected_w / max(expected_h, 1)
        ratio = result_ar / max(expected_ar, 0.01)
        ok = (1 - tolerance) < ratio < (1 + tolerance)
        if not ok:
            logger.warning(
                "结果验证失败: 结果 %dx%d (ar=%.2f) vs 背景 %dx%d (ar=%.2f), 判定为服务器错误图",
                rw, rh, result_ar, expected_w, expected_h, expected_ar,
            )
        return ok
    except Exception:
        return False


def _validate_and_place_region(
    region: dict[str, int],
    img_w: int,
    img_h: int,
    coverage_map: np.ndarray,
    ratio_min: float = 0.15,
    ratio_max: float = 0.25,
) -> dict[str, int]:
    """验证区域大小，并将其放置在覆盖率最低的位置。"""
    total_area = img_w * img_h
    target_ratio = (ratio_min + ratio_max) / 2

    x1, y1, x2, y2 = region["x1"], region["y1"], region["x2"], region["y2"]
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(img_w, x2), min(img_h, y2)
    cur_ratio = (x2 - x1) * (y2 - y1) / total_area if total_area > 0 else 0

    if cur_ratio > ratio_max or cur_ratio < ratio_min:
        target_area = total_area * target_ratio
        aspect = max((x2 - x1) / max(y2 - y1, 1), 0.5)
        aspect = min(aspect, 2.0)
        new_h = int((target_area / aspect) ** 0.5)
        new_w = int(new_h * aspect)
        new_w = max(20, min(new_w, img_w))
        new_h = max(20, min(new_h, img_h))
    else:
        new_w, new_h = x2 - x1, y2 - y1

    best_x, best_y, best_score = 0, 0, float("inf")
    step = max(img_w // 8, 10)
    for cy in range(new_h // 2, img_h - new_h // 2 + 1, step):
        for cx in range(new_w // 2, img_w - new_w // 2 + 1, step):
            tx1 = cx - new_w // 2
            ty1 = cy - new_h // 2
            tx2 = tx1 + new_w
            ty2 = ty1 + new_h
            overlap = coverage_map[ty1:ty2, tx1:tx2].mean()
            if overlap < best_score:
                best_score = overlap
                best_x, best_y = tx1, ty1

    x1, y1 = best_x, best_y
    x2, y2 = x1 + new_w, y1 + new_h
    new_ratio = new_w * new_h / total_area

    logger.info(
        "区域放置: %.1f%% 面积, 位置 (%d,%d)-(%d,%d), 已覆盖重叠=%.0f%%",
        new_ratio * 100, x1, y1, x2, y2, best_score * 100,
    )
    return {"x1": x1, "y1": y1, "x2": x2, "y2": y2}


def _decide_mask_v1(vision, tracker, bg_img, bg_w, bg_h, gen_cfg):
    """V1: AI 看背景图 → 矩形 mask。返回 (mask_path, region_dict) 或 (None, None)。"""
    overlay = tracker.get_overlay_image(bg_img)
    overlay_b64 = image_to_base64(overlay)

    region_dict = None
    for attempt in range(gen_cfg["max_retries"]):
        region_dict = vision.decide_next_region(
            overlay_b64, bg_w, bg_h,
            ratio_min=gen_cfg.get("region_ratio_min", 0.15),
            ratio_max=gen_cfg.get("region_ratio_max", 0.25),
        )
        if region_dict is not None:
            break
        logger.warning("AI 决策失败 (第 %d 次), 重试...", attempt + 1)
        time.sleep(2)

    if region_dict is None:
        logger.warning("AI 决策全部失败, 使用网格 fallback")
        fallback = tracker.get_fallback_region()
        if fallback is None:
            return None, None
        region_dict = {
            "x1": fallback.x1, "y1": fallback.y1,
            "x2": fallback.x2, "y2": fallback.y2,
        }

    region_dict = _validate_and_place_region(
        region_dict, bg_w, bg_h, tracker.coverage_map,
        ratio_min=gen_cfg.get("region_ratio_min", 0.15),
        ratio_max=gen_cfg.get("region_ratio_max", 0.25),
    )
    region = Region(**region_dict)
    mask_path = tracker.generate_mask_image(region)
    return mask_path, region_dict


def _find_best_center(
    ai_cx: int, ai_cy: int, ew: int, eh: int,
    img_w: int, img_h: int, coverage_map: np.ndarray,
) -> tuple[int, int]:
    """保持椭圆大小，搜索覆盖率最低的中心位置。"""
    half_w, half_h = ew // 2, eh // 2
    best_cx, best_cy, best_score = ai_cx, ai_cy, float("inf")
    step = max(img_w // 10, 10)

    for cy in range(half_h, img_h - half_h + 1, step):
        for cx in range(half_w, img_w - half_w + 1, step):
            y0, y1 = cy - half_h, cy + half_h
            x0, x1 = cx - half_w, cx + half_w
            overlap = coverage_map[y0:y1, x0:x1].mean()
            if overlap < best_score:
                best_score = overlap
                best_cx, best_cy = cx, cy

    if best_score < 0.5:
        logger.info(
            "位置优化: AI建议(%d,%d) → 最优(%d,%d), 重叠=%.0f%%",
            ai_cx, ai_cy, best_cx, best_cy, best_score * 100,
        )
        return best_cx, best_cy

    return max(half_w, min(ai_cx, img_w - half_w)), max(half_h, min(ai_cy, img_h - half_h))


def _decide_mask_v2(
    vision, tracker, object_path, bg_img, bg_w, bg_h, gen_cfg,
    history: list[dict] | None = None,
):
    """V2: AI 看物体+干净背景 → 旋转椭圆 mask。

    独立模式: AI 始终看到干净背景图（无红色累积），内部 coverage_map 仅用于位置优化。
    返回 (mask_path, placement_dict) 或 (None, None)。
    """
    import math

    obj_w, obj_h = get_image_size(object_path)
    obj_b64 = image_to_base64(Image.open(object_path))
    bg_b64 = image_to_base64(bg_img)

    ai_only = gen_cfg.get("ai_only", False)
    cooldown = gen_cfg.get("ai_retry_cooldown", 10)

    placement = None
    for attempt in range(gen_cfg["max_retries"]):
        placement = vision.decide_brush_placement(
            obj_b64, bg_b64,
            obj_w, obj_h, bg_w, bg_h,
            ratio_min=gen_cfg.get("region_ratio_min", 0.05),
            ratio_max=gen_cfg.get("region_ratio_max", 0.12),
            history=history,
        )
        if placement is not None:
            break
        logger.warning("AI brush 决策失败 (第 %d 次), 重试...", attempt + 1)
        time.sleep(cooldown if ai_only else 2)

    if placement is None:
        if ai_only:
            logger.warning("AI brush 决策全部失败 (ai_only模式, 不使用fallback)")
            return None, None
        logger.warning("AI brush 决策全部失败, 使用 fallback")
        fallback = tracker.get_fallback_region()
        if fallback is None:
            return None, None
        placement = {
            "cx": (fallback.x1 + fallback.x2) // 2,
            "cy": (fallback.y1 + fallback.y2) // 2,
            "w": fallback.width, "h": fallback.height,
            "angle": 0.0,
        }

    ew = max(20, min(placement["w"], bg_w))
    eh = max(20, min(placement["h"], bg_h))
    angle = max(-90, min(90, placement["angle"]))

    obj_ratio = obj_w / max(obj_h, 1)
    current_ratio = ew / max(eh, 1)
    if abs(current_ratio - obj_ratio) / max(obj_ratio, 1e-6) > 0.05:
        if current_ratio > obj_ratio:
            eh = max(20, int(round(ew / obj_ratio)))
        else:
            ew = max(20, int(round(eh * obj_ratio)))

    max_dim_ratio = gen_cfg.get("max_dim_ratio", 0.3)
    ew = min(ew, int(bg_w * max_dim_ratio))
    eh = min(eh, int(bg_h * max_dim_ratio))

    total_area = bg_w * bg_h
    ratio_min = gen_cfg.get("region_ratio_min", 0.05)
    ratio_max = gen_cfg.get("region_ratio_max", 0.12)
    ellipse_area = math.pi * (ew / 2) * (eh / 2)
    ratio = ellipse_area / total_area
    if ratio < ratio_min or ratio > ratio_max:
        target = (ratio_min + ratio_max) / 2
        scale = (target / max(ratio, 1e-6)) ** 0.5
        ew = max(20, min(int(ew * scale), int(bg_w * max_dim_ratio)))
        eh = max(20, min(int(eh * scale), int(bg_h * max_dim_ratio)))

    cx, cy = _find_best_center(
        placement["cx"], placement["cy"], ew, eh,
        bg_w, bg_h, tracker.coverage_map,
    )

    blur_r = gen_cfg.get("brush_blur_radius", 15)
    mask_path = tracker.generate_brush_mask_image(cx, cy, ew, eh, angle, blur_r)

    placement_clamped = {"cx": cx, "cy": cy, "w": ew, "h": eh, "angle": angle}
    logger.info(
        "brush 放置: center=(%d,%d) size=%dx%d angle=%.1f° blur=%d",
        cx, cy, ew, eh, angle, blur_r,
    )
    return mask_path, placement_clamped


def _make_single_overlay(bg_img: Image.Image, mask_path: Path) -> Image.Image:
    """生成仅本次迭代的 mask 叠加可视化（背景 + 单个红色椭圆）。"""
    from mask.brush_painter import mask_to_coverage
    overlay = bg_img.copy().convert("RGBA")
    mask_img = Image.open(mask_path)
    cov = mask_to_coverage(mask_img, threshold=30)
    w, h = bg_img.size
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    layer_data = np.array(layer)
    ch, cw = min(cov.shape[0], h), min(cov.shape[1], w)
    layer_data[:ch, :cw][cov[:ch, :cw]] = [255, 60, 60, 128]
    layer = Image.fromarray(layer_data)
    return Image.alpha_composite(overlay, layer).convert("RGB")


def process_one_pair(
    client: MigrationClient,
    vision,
    object_path: Path,
    background_path: Path,
    output_dir: Path,
    cfg: dict,
) -> int:
    """处理一对 (待迁移物体, 背景图), 返回本轮生成次数。

    术语对照:
      - object_path   → images/originals/ → 迁移图 (img_a): 待迁移的物体
      - background_path → images/migrations/ → 原图(蒙版绘制) (img_b): 背景场景
    蒙版画在背景图上, 表示将物体迁移到背景图的哪个区域。
    """
    gen_cfg = cfg["generation"]
    gradio_cfg = cfg["gradio"]
    mode = gen_cfg.get("mode", "mask")
    ai_only = gen_cfg.get("ai_only", False)
    max_consecutive_skip = gen_cfg.get("max_consecutive_skip", 5)

    bg_w, bg_h = get_image_size(background_path)
    tracker = MaskTracker(bg_w, bg_h)
    bg_img = Image.open(background_path)

    obj_stem = object_path.stem
    bg_stem = background_path.stem
    gen_index = 0
    consecutive_skips = 0
    history: list[dict] = []

    logger.info(
        "== 开始处理 [%s模式%s]: 迁移物体=%s, 背景图=%s (%dx%d) ==",
        mode, " ai_only" if ai_only else "",
        obj_stem, bg_stem, bg_w, bg_h,
    )

    while tracker.get_coverage() < gen_cfg["coverage_threshold"]:
        gen_index += 1
        coverage_before = tracker.get_coverage()

        # --- 1. AI 决策 + 生成 mask（分 v1/v2）---
        if mode == "brush":
            mask_path, info_dict = _decide_mask_v2(
                vision, tracker, object_path, bg_img, bg_w, bg_h, gen_cfg,
                history=history[-5:] if history else None,
            )
        else:
            mask_path, info_dict = _decide_mask_v1(
                vision, tracker, bg_img, bg_w, bg_h, gen_cfg,
            )

        if mask_path is None:
            if ai_only:
                consecutive_skips += 1
                logger.warning(
                    "[%03d] AI 决策失败, 跳过 (%d/%d 连续跳过)",
                    gen_index, consecutive_skips, max_consecutive_skip,
                )
                if consecutive_skips >= max_consecutive_skip:
                    logger.warning("连续 %d 次跳过, 暂停 60 秒...", consecutive_skips)
                    time.sleep(60)
                    consecutive_skips = 0
                continue
            logger.info("无可用区域, 视为覆盖完成")
            break

        logger.info("[%03d] mask 已生成 (%s模式)", gen_index, mode)

        # --- 2. 调用 Gradio API（两种模式共用）---
        result_path = None
        bad_result_extra = 3
        max_attempts = gen_cfg["max_retries"] + bad_result_extra
        for attempt in range(max_attempts):
            try:
                candidate = client.run_migration(
                    migration_img=object_path,
                    original_img=background_path,
                    mask_img=mask_path,
                    invert=gradio_cfg.get("invert", False),
                    threshold=gradio_cfg.get("threshold", 8),
                )
                if not _validate_result_aspect(candidate, bg_w, bg_h):
                    logger.warning(
                        "[%03d] 服务器返回错误图(宽高比不匹配), 重试 (%d/%d)...",
                        gen_index, attempt + 1, max_attempts,
                    )
                    time.sleep(5)
                    continue
                result_path = candidate
                break
            except Exception as e:
                logger.error("API 调用失败 (第 %d 次): %s", attempt + 1, e)
                if attempt < max_attempts - 1:
                    time.sleep(gen_cfg.get("retry_delay", 5))
                    client.reconnect()

        if result_path is None:
            logger.error("API 调用 %d 次全部失败或结果均无效, 跳过本次", max_attempts)
            continue

        consecutive_skips = 0

        # --- 3. 记录累积 mask（仅内部 coverage_map，用于位置优化）---
        if mode == "brush":
            tracker.add_mask_image(mask_path)
        else:
            tracker.add_region(Region(**info_dict))
        coverage_after = tracker.get_coverage()

        if info_dict:
            history.append(info_dict)

        # --- 4. 保存结果 ---
        save_generation_result(
            result_path, output_dir, obj_stem, bg_stem, gen_index
        )
        single_overlay = _make_single_overlay(bg_img, mask_path)
        save_mask_overlay(
            single_overlay, output_dir, obj_stem, bg_stem, gen_index
        )
        save_single_mask(
            mask_path, output_dir, obj_stem, bg_stem, gen_index
        )

        # --- 5. 日志 ---
        append_log(output_dir, {
            "timestamp": datetime.now().isoformat(),
            "mode": mode,
            "object": obj_stem,
            "background": bg_stem,
            "gen_index": gen_index,
            "placement": info_dict,
            "coverage_before": round(coverage_before, 4),
            "coverage_after": round(coverage_after, 4),
        })

        logger.info(
            "[%03d] 完成. 覆盖率: %.1f%% -> %.1f%%",
            gen_index, coverage_before * 100, coverage_after * 100,
        )

    logger.info(
        "== 完成: %s + %s, 共生成 %d 张, 最终覆盖率 %.1f%% ==",
        obj_stem, bg_stem, gen_index, tracker.get_coverage() * 100,
    )
    return gen_index


_LOCK_FILE = Path(__file__).parent / ".run.lock"


def _acquire_lock():
    """获取文件锁，防止多实例同时运行导致服务器结果混乱。"""
    lock_fp = open(_LOCK_FILE, "w")
    if platform.system().lower() == "windows":
        try:
            import msvcrt
            msvcrt.locking(lock_fp.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            logger.error("另一个 main.py 实例正在运行！同时运行多个实例会导致服务器返回混乱结果。")
            sys.exit(1)
    else:
        import fcntl
        try:
            fcntl.flock(lock_fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            logger.error("另一个 main.py 实例正在运行！同时运行多个实例会导致服务器返回混乱结果。")
            sys.exit(1)
    lock_fp.write(str(os.getpid()))
    lock_fp.flush()
    return lock_fp


def main() -> None:
    parser = argparse.ArgumentParser(description="万物迁移 24h 全自动生成")
    parser.add_argument(
        "--config", type=Path, default=Path(__file__).parent / "config.yaml",
        help="配置文件路径",
    )
    parser.add_argument("--log-level", default="INFO", help="日志级别")
    args = parser.parse_args()

    setup_logging(args.log_level)

    lock_fp = _acquire_lock()
    logger.info("进程锁已获取 (pid=%d)", os.getpid())

    cfg = load_config(args.config)

    # 初始化组件
    client = MigrationClient(
        url=cfg["gradio"]["url"],
        api_name=cfg["gradio"].get("api_name", "/_run_2"),
    )
    vision = create_provider(
        provider_name=cfg["ai_vision"]["provider"],
        api_key=cfg["ai_vision"].get("api_key"),
        base_url=cfg["ai_vision"].get("base_url"),
        model=cfg["ai_vision"].get("model"),
    )

    mode = cfg["generation"].get("mode", "mask")
    logger.info("运行模式: %s (%s)", mode,
                "v1矩形mask" if mode == "mask" else "v2智能蒙版绘制")

    paths_cfg = cfg["paths"]
    output_dir = Path(paths_cfg["output"])
    output_dir.mkdir(parents=True, exist_ok=True)

    round_num = 0
    while True:
        round_num += 1
        logger.info("===== 第 %d 轮开始 =====", round_num)

        objects = scan_images(Path(paths_cfg["original_images"]))
        backgrounds = scan_images(Path(paths_cfg["migration_images"]))

        if not objects:
            logger.error("待迁移物体文件夹为空: %s", paths_cfg["original_images"])
            break
        if not backgrounds:
            logger.error("背景图文件夹为空: %s", paths_cfg["migration_images"])
            break

        logger.info("待迁移物体 %d 张, 背景图 %d 张", len(objects), len(backgrounds))

        total_gen = 0
        for obj_path in objects:
            for bg_path in backgrounds:
                try:
                    count = process_one_pair(
                        client, vision, obj_path, bg_path,
                        output_dir, cfg,
                    )
                    total_gen += count
                except Exception as e:
                    logger.exception(
                        "处理异常: %s + %s: %s",
                        obj_path.name, bg_path.name, e,
                    )
                    time.sleep(10)

        logger.info(
            "===== 第 %d 轮完成, 共生成 %d 张 =====", round_num, total_gen
        )

        if not cfg["generation"].get("loop_forever", False):
            logger.info("loop_forever=false, 程序退出")
            break

        logger.info("loop_forever=true, 10 秒后开始下一轮...")
        time.sleep(10)


if __name__ == "__main__":
    main()
