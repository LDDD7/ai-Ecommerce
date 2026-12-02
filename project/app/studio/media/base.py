"""生图能力的契约层（P1）。

Studio 只能依赖 kernel（`core`/`data`/`metrics`/`ingest`/`vision`），不能 import 分析域的
`app.creative`——所以生图能力在 Studio 内部重新定义一层，而不是复用那边已经写好的渲染器。
两边长得像，是「同一个问题的两个实现」；真正需要合并时，应该把渲染原语下沉到 `app/core`，
而不是让两域互相 import。

契约只有两个：
- `ImageSpec`：要画什么（提示词、尺寸、文案点、是否要尺码表/水印、文字预算）；
- `ImageResult`：画成了什么（文件路径、尺寸、provider、以及**可被质检复核的实测属性**）。

`meta` 里的 `text_coverage` / `has_size_chart` / `has_watermark` / `has_model` / `scene` 不是
「provider 自称」，而是渲染时量出来的值——质检直接拿它们复核，避免「说的和画的不一致」。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class MediaError(RuntimeError):
    """生图失败（不可用、超时、返回非法图片）。路由层统一转 502/503。"""


@dataclass(frozen=True)
class ImageSpec:
    """一张要画的图。字段都可有默认值，便于测试只关心自己那部分。"""

    prompt: str = ""
    size: int = 800
    color: str = "#8a6f5f"
    scene: str = "纯白底"
    texts: tuple[str, ...] = ()
    size_chart: bool = False
    watermark: bool = False
    target_coverage: float = 0.18

    def as_dict(self) -> dict[str, Any]:
        return {
            "prompt": self.prompt,
            "size": self.size,
            "color": self.color,
            "scene": self.scene,
            "texts": list(self.texts),
            "size_chart": self.size_chart,
            "watermark": self.watermark,
            "target_coverage": self.target_coverage,
        }


@dataclass(frozen=True)
class ImageResult:
    path: str
    width: int
    height: int
    provider: str
    meta: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "width": self.width,
            "height": self.height,
            "provider": self.provider,
            "meta": dict(self.meta),
        }


class ImageProvider(Protocol):
    name: str

    def available(self) -> tuple[bool, str]:
        """返回 (可用, 原因)。不可用时原因要能直接给用户看。"""

    def generate(self, spec: ImageSpec) -> ImageResult:
        ...
