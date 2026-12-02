"""出图：按规划调用 provider，落盘并登记素材。

素材文件放 `data/studio/<brief_id>/<asset_id>.png`——和诊断用的 `data/images` 分开，
避免「生成的图」混进「店铺现有主图」里被素材诊断当真值。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.studio import store
from app.studio.agents.planner import Plan
from app.studio.media import ImageSpec, get_provider


def asset_dir(db_path: str | Path, brief_id: str) -> Path:
    return Path(db_path).resolve().parent / "studio" / brief_id


def generate_image(
    db_path: str | Path,
    brief: dict[str, Any],
    plan: Plan,
    *,
    provider: str | None = None,
    actor: str = "system",
) -> dict[str, Any]:
    engine = get_provider(provider)
    asset_id = store.new_id("ast")
    out_path = asset_dir(db_path, str(brief["brief_id"])) / f"{asset_id}.png"

    spec = ImageSpec(
        prompt=plan.prompt,
        size=int(brief.get("size") or 800),
        color=plan.color,
        scene=plan.scene,
        texts=plan.texts,
        size_chart=plan.size_chart,
        watermark=plan.watermark,
        target_coverage=plan.target_coverage,
    )
    result = engine.generate(spec, out_path=out_path)

    meta = {
        "spec": spec.as_dict(),
        "plan": plan.as_dict(),
        "measured": {
            **dict(result.meta),
            "width": result.width,
            "height": result.height,
            "size": int(brief.get("size") or 800),
        },
        "engine": result.provider,
    }
    return store.add_asset(
        db_path,
        brief_id=str(brief["brief_id"]),
        kind="image",
        path=result.path,
        prompt=plan.prompt,
        model=result.provider,
        meta=meta,
        status="generated",
    )


__all__ = ["asset_dir", "generate_image"]
