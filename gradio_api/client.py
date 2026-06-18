"""Gradio 万物迁移 API 客户端 — 基于 httpx 直接调用 REST API。

绕过 gradio_client 库（不兼容该服务器的 api_prefix=/gradio_api），
直接通过 HTTP 上传文件 + 调用 /gradio_api/run/_run_2 端点。

关键发现: ImageEditor 的 composite 字段必须提供，否则服务器忽略 mask。
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

logger = logging.getLogger(__name__)

_UPLOAD_ENDPOINT = "/gradio_api/upload"
_RUN_ENDPOINT_TPL = "/gradio_api/run{api_name}"


class MigrationClient:
    """封装对 Gradio 万物迁移 API 的调用。"""

    def __init__(self, url: str, api_name: str = "/_run_2", timeout: float = 600):
        self.base_url = url.rstrip("/")
        self.api_name = api_name
        self.timeout = timeout
        self.session_hash = uuid.uuid4().hex[:12]
        self._http = httpx.Client(timeout=timeout)
        logger.info("Gradio session: %s", self.session_hash)

    def _upload_file(self, filepath: Path) -> str:
        """上传单个文件，返回服务器端路径。"""
        with open(filepath, "rb") as f:
            resp = self._http.post(
                f"{self.base_url}{_UPLOAD_ENDPOINT}",
                files={"files": (filepath.name, f, "image/png")},
            )
        resp.raise_for_status()
        paths = resp.json()
        return paths[0]

    @staticmethod
    def _make_composite(original_path: Path, mask_path: Path) -> Path:
        """将原图和 mask 合成为 composite 图（服务器依赖此字段识别 mask 区域）。"""
        bg = Image.open(original_path).convert("RGBA")
        layer = Image.open(mask_path).convert("RGBA")
        composite = Image.alpha_composite(bg, layer)
        tmp = Path(tempfile.mkdtemp(prefix="composite_"))
        out = tmp / "composite.png"
        composite.save(out, "PNG")
        return out

    def run_migration(
        self,
        migration_img: Path,
        original_img: Path,
        mask_img: Path,
        *,
        invert: bool = False,
        threshold: int = 8,
    ) -> Path:
        """执行一次万物迁移。

        Returns:
            生成结果图下载到本地的临时路径。
        """
        composite_path = self._make_composite(original_img, mask_img)

        logger.info(
            "上传文件: 迁移图=%s, 原图=%s, mask=%s",
            migration_img.name, original_img.name, mask_img.name,
        )
        migration_ref = self._upload_file(migration_img)
        original_ref = self._upload_file(original_img)
        mask_ref = self._upload_file(mask_img)
        composite_ref = self._upload_file(composite_path)

        _fd = lambda path: {"path": path, "meta": {"_type": "gradio.FileData"}}

        img_a_data = _fd(migration_ref)
        img_b_data = {
            "background": _fd(original_ref),
            "layers": [_fd(mask_ref)],
            "composite": _fd(composite_ref),
        }

        run_url = f"{self.base_url}{_RUN_ENDPOINT_TPL.format(api_name=self.api_name)}"
        payload: dict[str, Any] = {
            "data": [img_a_data, img_b_data, invert, threshold],
            "session_hash": self.session_hash,
        }

        logger.info("调用 %s …", run_url)
        resp = self._http.post(run_url, json=payload)
        resp.raise_for_status()
        result = resp.json()

        data_list = result.get("data", [])
        if not data_list:
            raise RuntimeError(f"API 返回空 data: {result}")

        if len(data_list) >= 2 and isinstance(data_list[1], str):
            logger.info("服务器反馈: %s", data_list[1])

        first = data_list[0]
        if isinstance(first, dict):
            file_url = first.get("url") or first.get("path", "")
        elif isinstance(first, str):
            file_url = first
        else:
            raise RuntimeError(f"无法解析返回的文件路径: {first}")

        if file_url.startswith("http"):
            dl_url = file_url
        elif file_url.startswith("/"):
            dl_url = f"{self.base_url}{file_url}"
        else:
            dl_url = f"{self.base_url}/{file_url}"

        logger.info("下载结果图: %s", dl_url)
        dl_resp = self._http.get(dl_url)
        dl_resp.raise_for_status()

        tmp = Path(tempfile.mkdtemp(prefix="gradio_result_"))
        ext = Path(file_url).suffix or ".png"
        local_path = tmp / f"result{ext}"
        local_path.write_bytes(dl_resp.content)
        logger.info("生成完成: %s (%d bytes)", local_path, len(dl_resp.content))
        return local_path

    def reconnect(self) -> None:
        """重建 HTTP 客户端（保留 session_hash）。"""
        self._http.close()
        self._http = httpx.Client(timeout=self.timeout)
        logger.info("HTTP 客户端已重建, session=%s", self.session_hash)

    def save_result(self, result_path: Path, save_to: Path) -> Path:
        """将结果图复制到目标路径。"""
        save_to.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(result_path, save_to)
        logger.info("结果已保存: %s", save_to)
        return save_to
