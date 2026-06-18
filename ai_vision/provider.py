"""AI 视觉 API 统一接口: 智能决策下一个涂鸦区域。

支持两种模式:
  - v1 (mask):  AI 只看背景 → 输出 {x1,y1,x2,y2} 矩形坐标
  - v2 (brush): AI 看物体+背景 → 输出 {cx,cy,w,h,angle} 旋转椭圆参数

所有 provider 都使用 OpenAI 兼容的 chat/completions 接口。
"""

from __future__ import annotations

import json
import logging
import os
import re
from abc import ABC, abstractmethod

import httpx

logger = logging.getLogger(__name__)

REGION_PROMPT_TEMPLATE = """你是一个图像区域选择助手。

这张图片是一张背景场景图（可能是废钢、工业场景等）。图中红色半透明区域表示已处理过的区域。
请在**未被红色覆盖**的区域中选择一个矩形区域，用于将物体"迁移"到此位置。

语义约束:
- 请根据场景语义决定合理位置，不要只寻找最大空白区域

要求:
1. 选择的矩形区域尽量不与红色区域重叠
2. 矩形面积约占整张图片面积的 {ratio_min:.0%} ~ {ratio_max:.0%}
3. 优先选择较大的连续未覆盖区域
4. 透视与尺度：物体大小要与背景中的真实物体协调，不要过大或过小
5. 尽量让放置结果看起来真实存在于该场景中

图片尺寸: {width} x {height} 像素
坐标系: 左上角为 (0,0)，x 向右增大，y 向下增大

请严格按以下 JSON 格式返回（不要包含其他文字）:
{{"x1": <左上角x>, "y1": <左上角y>, "x2": <右下角x>, "y2": <右下角y>}}"""


def _parse_region(text: str) -> dict[str, int] | None:
    """从 AI 返回文本中提取区域坐标 JSON。

    尝试两种解析策略:
    1. 直接 json.loads
    2. 正则提取 JSON 对象
    """
    text = text.strip()

    # 策略 1: 直接解析
    try:
        data = json.loads(text)
        if all(k in data for k in ("x1", "y1", "x2", "y2")):
            return {k: int(data[k]) for k in ("x1", "y1", "x2", "y2")}
    except (json.JSONDecodeError, ValueError, TypeError):
        pass

    # 策略 2: 正则提取 JSON 块
    pattern = r'\{[^{}]*"x1"\s*:\s*(\d+)[^{}]*"y1"\s*:\s*(\d+)[^{}]*"x2"\s*:\s*(\d+)[^{}]*"y2"\s*:\s*(\d+)[^{}]*\}'
    match = re.search(pattern, text)
    if match:
        return {
            "x1": int(match.group(1)),
            "y1": int(match.group(2)),
            "x2": int(match.group(3)),
            "y2": int(match.group(4)),
        }

    # 策略 3: 宽松提取四个数字
    numbers = re.findall(r"\d+", text)
    if len(numbers) >= 4:
        x1, y1, x2, y2 = [int(n) for n in numbers[:4]]
        if x2 > x1 and y2 > y1:
            return {"x1": x1, "y1": y1, "x2": x2, "y2": y2}

    logger.warning("无法从 AI 返回中解析区域坐标: %s", text[:200])
    return None


# --------------- V2 Brush Prompt & Parser ---------------

BRUSH_PROMPT_TEMPLATE = """你是一个物体摆放规划助手。

第一张图是【待迁移物体】，第二张图是【背景场景图】。
请先理解背景的工业语义，再决定将该物体放入背景图的**位置、大小和旋转角度**，使其自然融入场景。

语义约束:
- 背景可能是废钢场、工业堆场、装卸区、仓库、车斗、地面堆放区
- 如果场景中出现煤气罐、气瓶、压力容器、易燃易爆危险品、钢瓶等，请将它们视为危险品，避免靠近火源、热源、边缘、碰撞区和拥挤堆叠区
- 废钢、金属件、机械件应放在更稳固、更合理的承载区域
- 位置选择要符合物理常识，不要只追求空白区域最大

要求:
- 根据场景语义决定合理的摆放角度（物体在车斗/地面上可能倾斜，不一定竖直）
- 迁移物体必须保持原始形状与比例，不允许拉伸、压扁或改变轮廓
- 只允许等比缩放和旋转，不允许非等比变形
- 物体大小必须与背景场景协调，不能过大也不能过小
- 请根据物体原始尺寸 {obj_w} x {obj_h} 和背景尺寸 {bg_w} x {bg_h} 主动估计合适的最终显示尺寸
- 目标物体在背景中应像真实存在的实物，不要明显超出常识比例
- 椭圆宽高不得超过图片宽高的 30%
- 每次请给出**不同于以下已用过的位置**的新位置（分散到图片不同区域）
{history_text}
背景图尺寸: {bg_w} x {bg_h} 像素
物体原始尺寸: {obj_w} x {obj_h} 像素
建议面积占比: {ratio_min:.0%} ~ {ratio_max:.0%}
坐标系: 左上角为 (0,0)，x 向右增大，y 向下增大

请严格按以下 JSON 格式返回（不要包含其他文字）:
{{"cx": <中心x>, "cy": <中心y>, "w": <椭圆宽度>, "h": <椭圆高度>, "angle": <顺时针旋转角度，-90到90度>}}"""


def _format_history(history: list[dict] | None) -> str:
    """将历史位置列表格式化为 prompt 中的文本。"""
    if not history:
        return ""
    lines = ["已用过的位置（请避开）:"]
    for h in history:
        lines.append(f"  - center=({h.get('cx',0)},{h.get('cy',0)}) size={h.get('w',0)}x{h.get('h',0)}")
    return "\n".join(lines) + "\n"


def _parse_brush_placement(text: str) -> dict | None:
    """从 AI 返回中提取 {cx, cy, w, h, angle}。"""
    text = text.strip()

    try:
        data = json.loads(text)
        if all(k in data for k in ("cx", "cy", "w", "h", "angle")):
            return {
                "cx": int(data["cx"]),
                "cy": int(data["cy"]),
                "w": int(data["w"]),
                "h": int(data["h"]),
                "angle": float(data["angle"]),
            }
    except (json.JSONDecodeError, ValueError, TypeError):
        pass

    pattern = (
        r'\{[^{}]*"cx"\s*:\s*(-?\d+)[^{}]*"cy"\s*:\s*(-?\d+)'
        r'[^{}]*"w"\s*:\s*(\d+)[^{}]*"h"\s*:\s*(\d+)'
        r'[^{}]*"angle"\s*:\s*(-?[\d.]+)[^{}]*\}'
    )
    match = re.search(pattern, text)
    if match:
        return {
            "cx": int(match.group(1)),
            "cy": int(match.group(2)),
            "w": int(match.group(3)),
            "h": int(match.group(4)),
            "angle": float(match.group(5)),
        }

    numbers = re.findall(r"-?(?:\d+\.\d+|\d+)", text)
    if len(numbers) >= 5:
        cx, cy, w, h, angle = numbers[:5]
        try:
            w_i, h_i = int(float(w)), int(float(h))
            if w_i > 0 and h_i > 0:
                return {
                    "cx": int(float(cx)),
                    "cy": int(float(cy)),
                    "w": w_i,
                    "h": h_i,
                    "angle": float(angle),
                }
        except ValueError:
            pass

    logger.warning("无法从 AI 返回中解析 brush 参数: %s", text[:200])
    return None


class VisionProvider(ABC):
    """AI 视觉 provider 抽象基类。"""

    @abstractmethod
    def decide_next_region(
        self,
        overlay_base64: str,
        width: int,
        height: int,
        ratio_min: float = 0.15,
        ratio_max: float = 0.25,
    ) -> dict[str, int] | None:
        """决定下一个涂鸦区域。

        Args:
            overlay_base64: 原图+红色mask叠加图的 base64
            width: 图片宽度
            height: 图片高度
            ratio_min: 区域面积最小占比
            ratio_max: 区域面积最大占比

        Returns:
            {"x1", "y1", "x2", "y2"} 或 None (解析失败)
        """

    @abstractmethod
    def decide_brush_placement(
        self,
        object_base64: str,
        overlay_base64: str,
        obj_w: int,
        obj_h: int,
        bg_w: int,
        bg_h: int,
        ratio_min: float = 0.05,
        ratio_max: float = 0.12,
        history: list[dict] | None = None,
    ) -> dict | None:
        """V2: 决定物体在背景图上的放置参数。

        Returns:
            {"cx", "cy", "w", "h", "angle"} 或 None
        """


class OpenAICompatibleProvider(VisionProvider):
    """OpenAI 兼容接口的通用 provider (GLM/Kimi/MiniMax 都支持)。"""

    def __init__(self, base_url: str, api_key: str, model: str):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model

    def decide_next_region(
        self,
        overlay_base64: str,
        width: int,
        height: int,
        ratio_min: float = 0.15,
        ratio_max: float = 0.25,
    ) -> dict[str, int] | None:
        prompt = REGION_PROMPT_TEMPLATE.format(
            width=width,
            height=height,
            ratio_min=ratio_min,
            ratio_max=ratio_max,
        )

        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/png;base64,{overlay_base64}"
                            },
                        },
                    ],
                }
            ],
            "max_tokens": 256,
            "temperature": 0.3,
        }

        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        logger.debug("调用 AI 视觉 API: %s model=%s", url, self.model)

        try:
            resp = httpx.post(url, json=payload, headers=headers, timeout=60)
            resp.raise_for_status()
            data = resp.json()
            msg = data["choices"][0]["message"]
            text = (msg.get("content") or "").strip()
            reasoning = (msg.get("reasoning_content") or "").strip()
            logger.debug("AI content: [%s]", text[:200] if text else "(空)")
            if reasoning:
                logger.debug("AI reasoning: [%s]", reasoning[:200])

            result = _parse_region(text) if text else None
            if result is None and reasoning:
                logger.info("content 为空, 尝试从 reasoning_content 提取坐标")
                result = _parse_region(reasoning)
            return result
        except httpx.HTTPError as e:
            logger.error("AI API 请求失败: %s", e)
            return None
        except (KeyError, IndexError) as e:
            logger.error("AI API 返回格式异常: %s", e)
            return None

    def decide_brush_placement(
        self,
        object_base64: str,
        overlay_base64: str,
        obj_w: int,
        obj_h: int,
        bg_w: int,
        bg_h: int,
        ratio_min: float = 0.05,
        ratio_max: float = 0.12,
        history: list[dict] | None = None,
    ) -> dict | None:
        prompt = BRUSH_PROMPT_TEMPLATE.format(
            bg_w=bg_w, bg_h=bg_h,
            obj_w=obj_w, obj_h=obj_h,
            ratio_min=ratio_min, ratio_max=ratio_max,
            history_text=_format_history(history),
        )

        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/png;base64,{object_base64}",
                            },
                        },
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/png;base64,{overlay_base64}",
                            },
                        },
                    ],
                }
            ],
            "max_tokens": 512,
            "temperature": 0.2,
        }

        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        try:
            resp = httpx.post(url, json=payload, headers=headers, timeout=90)
            resp.raise_for_status()
            data = resp.json()
            msg = data["choices"][0]["message"]
            text = (msg.get("content") or "").strip()
            reasoning = (msg.get("reasoning_content") or "").strip()

            result = _parse_brush_placement(text) if text else None
            if result is None and reasoning:
                logger.info("brush content 为空, 尝试从 reasoning_content 提取")
                result = _parse_brush_placement(reasoning)
            return result
        except httpx.HTTPError as e:
            logger.error("AI API (brush) 请求失败: %s", e)
            return None
        except (KeyError, IndexError) as e:
            logger.error("AI API (brush) 返回格式异常: %s", e)
            return None


# ---------- 具体 Provider 工厂 ----------

_PROVIDER_CONFIGS = {
    "glm": {
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4v-plus",
    },
    "kimi": {
        "base_url": "https://api.moonshot.cn/v1",
        "model": "moonshot-v1-8k-vision-preview",
    },
    "minimax": {
        "base_url": "https://api.minimax.chat/v1/text",
        "model": "abab6.5s-chat",
    },
}


def create_provider(
    provider_name: str,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
) -> VisionProvider:
    """根据名称创建 provider 实例。

    Args:
        provider_name: "glm" / "kimi" / "minimax"
        api_key: API Key, 为 None 时从环境变量 AI_API_KEY 读取
        base_url: 覆盖默认 base_url
        model: 覆盖默认 model
    """
    if api_key is None:
        api_key = os.environ.get("AI_API_KEY", "")
    if not api_key or api_key.startswith("${"):
        raise ValueError(
            "AI API Key 未设置。请设置环境变量 AI_API_KEY 或在 config.yaml 中配置。"
        )

    defaults = _PROVIDER_CONFIGS.get(provider_name, {})
    return OpenAICompatibleProvider(
        base_url=base_url or defaults.get("base_url", ""),
        api_key=api_key,
        model=model or defaults.get("model", ""),
    )
