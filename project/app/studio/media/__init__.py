"""生图 provider 注册表。

P1 只有 `local`（PIL 合成）。百炼/万相（`dashscope`）按双域方案是 M2 的事，
这里先把名字占住：前端 `GET /api/studio/providers` 能告诉用户「现在能用什么、为什么不能用」，
而不是让一个选项点下去才报错。
"""

from __future__ import annotations

from typing import Any

from app.studio.media.base import ImageProvider, ImageResult, ImageSpec, MediaError
from app.studio.media.local import LocalProvider

DEFAULT_PROVIDER = "local"

_REGISTRY: dict[str, ImageProvider] = {"local": LocalProvider()}


def get_provider(name: str | None = None) -> ImageProvider:
    key = (name or DEFAULT_PROVIDER).strip().lower()
    provider = _REGISTRY.get(key)
    if provider is None:
        raise MediaError(f"还不支持这个生图通道：{key}（当前可用：{', '.join(_REGISTRY)}）")
    ok, reason = provider.available()
    if not ok:
        raise MediaError(reason)
    return provider


def list_providers() -> list[dict[str, Any]]:
    """所有「用户可能想要」的通道，含没实现的——这样界面不用猜。"""
    items: list[dict[str, Any]] = []
    for name, provider in _REGISTRY.items():
        ok, reason = provider.available()
        items.append({"name": name, "available": ok, "reason": reason, "ready": ok})
    items.append(
        {
            "name": "dashscope",
            "available": False,
            "ready": False,
            "reason": "百炼生图需要在「设置 → 生图」填写 key 后使用，按张计费",
        }
    )
    return items


__all__ = [
    "DEFAULT_PROVIDER",
    "ImageProvider",
    "ImageResult",
    "ImageSpec",
    "LocalProvider",
    "MediaError",
    "get_provider",
    "list_providers",
]
