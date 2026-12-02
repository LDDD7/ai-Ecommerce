"""规划器：决定这张图长什么样。

**先规则，模型以后再说**。理由：P1 的输入是结构化工单（款式 + 问题码 + 目标），
规则能 100% 覆盖，且结果可复现；引入模型只会让「同一张工单两次跑出不同图」，
反而破坏质检分的意义。P2 加文案时可以只让模型写「文案」这一小步。

规则形状是 `问题码 → 修改动作`，和 `app/vision/schema.py` 的六个码一一对应：
这保证了「诊断说哪里有问题」和「生成怎么修」用的是同一套词，不会各说各话。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from app.studio.agents.requirement import Requirement

STYLE_TEXTS: dict[str, tuple[str, str]] = {
    "甜美": ("甜美显瘦", "新色上新"),
    "通勤": ("通勤显瘦", "垂感面料"),
    "度假": ("度假穿搭", "轻盈透气"),
    "礼服": ("礼服质感", "年会首选"),
    "基础": ("基础百搭", "显瘦版型"),
}
STYLE_SCENE = {"甜美": "居家", "通勤": "室内", "度假": "度假", "礼服": "室内", "基础": "街拍"}
STYLE_COLOR = {
    "甜美": "#e8b4b8",
    "通勤": "#8a6f5f",
    "度假": "#7fb3c8",
    "礼服": "#3b3f4a",
    "基础": "#cfc8bd",
}
DEFAULT_TEXTS = ("品质优选", "今日上新")

# 每个问题码对应的「改法」：文案、场景、文字占比、尺码表、水印。
FIX_RULES: dict[str, dict[str, Any]] = {
    "NO_SIZE_CHART": {"texts": ("尺码 S-XXL",), "size_chart": True, "note": "补尺码表，并把尺码写进主图文案"},
    "TEXT_HEAVY": {"max_texts": 2, "target_coverage": 0.12, "note": "文字压到 2 行、占比不超过 12%"},
    "PLAIN_WHITE": {"scene_by_style": True, "note": "换掉纯白底，给场景"},
    "NO_MODEL": {"texts": ("模特上身",), "note": "加模特上身，突出穿着效果"},
    "WATERMARK": {"watermark": False, "note": "去掉水印"},
    "COLLAGE": {"texts": ("单张实拍",), "note": "改单张实拍，不做拼贴"},
}


@dataclass(frozen=True)
class Plan:
    scene: str
    color: str
    texts: tuple[str, ...]
    size_chart: bool
    watermark: bool
    target_coverage: float
    prompt: str
    notes: tuple[str, ...] = ()
    source: str = "rules-v1"
    applied: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["texts"] = list(self.texts)
        data["notes"] = list(self.notes)
        data["applied"] = list(self.applied)
        return data


def plan_brief(req: Requirement) -> Plan:
    style = req.style.strip()
    texts = list(STYLE_TEXTS.get(style, DEFAULT_TEXTS))
    scene = "纯白底"
    color = STYLE_COLOR.get(style, "#8a6f5f")
    size_chart = False
    # 生成出来的是「要给店铺用的干净素材」，默认不该带水印；WATERMARK 那条规则也是关掉它。
    watermark = False
    coverage = 0.18
    notes: list[str] = []
    applied: list[str] = []

    for code in req.must_fix:
        rule = FIX_RULES.get(code)
        if rule is None:
            notes.append(f"未知问题码 {code}：先不动，交给人工判断")
            continue
        applied.append(code)
        if "texts" in rule:
            texts = list(rule["texts"]) + [text for text in texts if text not in rule["texts"]]
        if rule.get("max_texts"):
            texts = texts[: int(rule["max_texts"])]
        if "target_coverage" in rule:
            coverage = float(rule["target_coverage"])
        if rule.get("scene_by_style"):
            scene = STYLE_SCENE.get(style, "室内")
        if "size_chart" in rule:
            size_chart = bool(rule["size_chart"])
        if "watermark" in rule:
            watermark = bool(rule["watermark"])
        notes.append(f"{code}：{rule['note']}")

    # 没有指定场景时，按款式给一个（纯白底也算一种选择，只是最朴素）
    if scene == "纯白底" and style in STYLE_SCENE:
        scene = STYLE_SCENE[style]

    texts = tuple(dict.fromkeys(texts))[:4]
    prompt = (
        f"{style or '基础'}款 {req.sku_id} 主图：{scene}场景，模特上身，"
        f"文案「{' / '.join(texts)}」，{'含' if size_chart else '不含'}尺码表"
        f"{'，无水印' if not watermark else ''}。目标：{req.goal or '提升点击率'}"
    )
    return Plan(
        scene=scene,
        color=color,
        texts=texts,
        size_chart=size_chart,
        watermark=watermark,
        target_coverage=coverage,
        prompt=prompt,
        notes=tuple(notes),
        applied=tuple(applied),
    )
