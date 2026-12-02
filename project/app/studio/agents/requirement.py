"""需求理解：把一张工单翻译成「这张图要满足什么」。

P1 不调模型——工单里的字段本来就是人写的（goal / style / constraints），
硬要模型再解释一遍只会引入不确定性。这里做的是**归一化**：
把「主图 / 点击率 / 显瘦」这类词归到固定角度，把 `must_fix` 里的问题码原样带下去，
供规划器决定怎么改。

模型理解放到 P2（文案）和 P3（知识库问答）更合适：那里才是自然语言输入。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

ANGLES = {
    "main_image": ("主图", "点击率", "ctr", "首图"),
    "conversion": ("转化", "详情", "cvr", "下单"),
    "refresh": ("换季", "上新", "焕新", "重做"),
}

DEFAULT_SIZE = 800


@dataclass(frozen=True)
class Requirement:
    sku_id: str
    goal: str
    angle: str
    channel: str = ""
    style: str = ""
    size: int = DEFAULT_SIZE
    must_fix: tuple[str, ...] = ()
    raw_constraints: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "goal": self.goal,
            "angle": self.angle,
            "channel": self.channel,
            "style": self.style,
            "size": self.size,
            "must_fix": list(self.must_fix),
        }


def classify_angle(goal: str) -> str:
    text = (goal or "").lower()
    for angle, words in ANGLES.items():
        if any(word in text for word in words):
            return angle
    return "main_image"


def parse_brief(brief: dict[str, Any]) -> Requirement:
    """工单 → 需求。`constraints.must_fix` / `constraints.issues` 都接受。"""
    constraints = brief.get("constraints") or {}
    if not isinstance(constraints, dict):
        constraints = {}
    raw_fix = constraints.get("must_fix") or constraints.get("issues") or []
    if isinstance(raw_fix, str):
        raw_fix = [raw_fix]
    must_fix = tuple(str(code).strip().upper() for code in raw_fix if str(code).strip())

    size = brief.get("size") or constraints.get("size") or DEFAULT_SIZE
    try:
        size = int(size)
    except (TypeError, ValueError):
        size = DEFAULT_SIZE

    return Requirement(
        sku_id=str(brief.get("sku_id") or "").strip(),
        goal=str(brief.get("goal") or "").strip(),
        angle=classify_angle(str(brief.get("goal") or "")),
        channel=str(brief.get("channel") or ""),
        style=str(brief.get("style") or ""),
        size=size,
        must_fix=must_fix,
        raw_constraints=constraints,
    )
