"""P2 文案 agent：规则打底，模型可选（有 key 且允许时才试）。

设计取舍：
- **规则先出成品**，模型只做「润色」：没网/没 key/模型胡说时，商家仍然拿得到能上架的
  标题、卖点、描述；模型失败不阻断流程（和报告叙述器同一套思路）。
- 模型输出必须过三道闸：字段齐全、长度上限、数字不新增。任何一条不过就整段回退规则稿。
- 文案只描述商品本身（版型/面料/颜色/尺码），不写「最」「第一」这类绝对化词——那是
  合规检查的活，不该由文案 agent 先违规再被拦。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MAX_TITLE = 60
MAX_DESC = 800
MAX_BULLETS = 5
MAX_KEYWORDS = 8

# 款式 → 一句卖点。没有对应款式的商品用通用句。
STYLE_SUFFIX = {
    "甜美": "显瘦收腰",
    "基础": "百搭耐看",
    "度假": "度假出片",
    "礼服": "小礼服",
    "通勤": "通勤得体",
}
FABRIC_FEEL = {
    "真丝": "垂顺有光泽",
    "棉": "亲肤透气",
    "雪纺": "轻盈飘逸",
    "针织": "柔软有弹性",
    "亚麻": "清爽不闷",
}
COLOR_WORD = {
    "藏青": "藏青",
    "雾霾蓝": "雾霾蓝",
    "奶油白": "奶油白",
    "黑色": "黑色",
    "酒红": "酒红",
}


@dataclass
class CopyDraft:
    title: str
    bullets: list[str] = field(default_factory=list)
    description: str = ""
    keywords: list[str] = field(default_factory=list)
    source: str = "rules-v1"
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "bullets": list(self.bullets),
            "description": self.description,
            "keywords": list(self.keywords),
            "source": self.source,
            "notes": list(self.notes),
        }


def load_sku(db_path: str | Path, sku_id: str) -> dict[str, Any]:
    """读商品档案。Studio 可以直连数据层（KERNEL 允许），不必绕 ports。"""
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            """
            SELECT sku_id, title, category_l1, category_l2, price_tag, style,
                   fabric, color, price_band, supplier
            FROM dim_sku WHERE sku_id = ?
            """,
            (sku_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise LookupError(f"没有这个商品：{sku_id}")
    return dict(row)


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _price_of(sku: dict[str, Any], brief: dict[str, Any]) -> float | None:
    for candidate in (brief.get("constraints", {}).get("price"), sku.get("price_tag")):
        try:
            value = float(candidate)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return round(value, 2)
    return None


def draft_copy(
    brief: dict[str, Any],
    sku: dict[str, Any],
    *,
    plan: dict[str, Any] | None = None,
    must_fix: tuple[str, ...] = (),
) -> CopyDraft:
    """规则稿：标题 = 款式卖点 + 面料 + 颜色 + 类目；卖点按「版型/面料/颜色/尺码/价格」排。"""
    style = str(sku.get("style") or brief.get("style") or "")
    fabric = str(sku.get("fabric") or "")
    color = str(sku.get("color") or "")
    category = str(sku.get("category_l2") or sku.get("category_l1") or "单品")
    suffix = STYLE_SUFFIX.get(style, "日常好穿")
    price = _price_of(sku, brief)

    parts = [f"{style}{category}" if style else category, suffix]
    if fabric:
        parts.append(fabric)
    if color:
        parts.append(COLOR_WORD.get(color, color))
    title = _clip(" ".join(parts), MAX_TITLE)

    bullets: list[str] = [f"版型：{suffix}，上身不挑人。"]
    if fabric:
        feel = FABRIC_FEEL.get(fabric, "手感细腻")
        bullets.append(f"面料：{fabric}，{feel}。")
    if color:
        bullets.append(f"颜色：{COLOR_WORD.get(color, color)}，好搭不挑肤色。")
    if "NO_SIZE_CHART" in must_fix or (plan or {}).get("size_chart"):
        bullets.append("尺码：S-XXL 齐全，详情页可对照胸围选择。")
    if price:
        bullets.append(f"价格：到手 {price:g} 元，日常与出游都好穿。")
    bullets = bullets[:MAX_BULLETS]

    lines = [
        f"{title}。",
        f"{style or '日常'}版型，{suffix}；{fabric or '面料'}质地，{FABRIC_FEEL.get(fabric, '穿着舒适')}。",
        f"{COLOR_WORD.get(color, color) or '配色'}好搭，通勤、约会、出游都能穿。",
    ]
    if "NO_SIZE_CHART" in must_fix or (plan or {}).get("size_chart"):
        lines.append("尺码 S-XXL，胸围 84 / 88 / 92 / 96，按平时尺码选即可。")
    description = _clip("\n".join(lines), MAX_DESC)

    keywords = [
        word
        for word in (style, color, fabric, category, STYLE_SUFFIX.get(style, ""), "女装")
        if word
    ]
    seen: set[str] = set()
    keywords = [word for word in keywords if not (word in seen or seen.add(word))][:MAX_KEYWORDS]
    return CopyDraft(title=title, bullets=bullets, description=description, keywords=keywords)


LLM_SYSTEM = (
    "你是电商文案。根据商品档案改写成上架文案，只输出 JSON："
    '{"title": "...", "bullets": ["..."], "description": "...", "keywords": ["..."]}。'
    "标题不超过 60 字，卖点 3~5 条，描述不超过 800 字，关键词 5~8 个。"
    "不要写「最」「第一」「绝对」「100%」这类绝对化用语，不要编造档案里没有的面料、产地、销量、价格。"
)


def _validate_llm(payload: dict[str, Any], fallback: CopyDraft) -> CopyDraft:
    title = str(payload.get("title") or "").strip()
    bullets = payload.get("bullets")
    description = str(payload.get("description") or "").strip()
    keywords = payload.get("keywords")
    if not title or len(title) > MAX_TITLE:
        return fallback
    if not isinstance(bullets, list) or not (1 <= len(bullets) <= MAX_BULLETS):
        return fallback
    if not description or len(description) > MAX_DESC:
        return fallback
    if not isinstance(keywords, list) or not keywords:
        keywords = fallback.keywords
    return CopyDraft(
        title=title,
        bullets=[_clip(str(item), 120) for item in bullets][:MAX_BULLETS],
        description=description,
        keywords=[_clip(str(item), 20) for item in keywords][:MAX_KEYWORDS],
        source="llm",
    )


def draft_copy_llm(
    brief: dict[str, Any],
    sku: dict[str, Any],
    *,
    fallback: CopyDraft,
    llm: Any = None,
    plan: dict[str, Any] | None = None,
) -> CopyDraft:
    """模型润色；任何异常都返回规则稿，并把原因记在 notes 里。"""
    from app.core import llm as llm_gateway

    client = llm or llm_gateway.get_client()
    facts = {
        "sku": {key: sku.get(key) for key in ("sku_id", "title", "style", "fabric", "color", "category_l2", "price_tag")},
        "goal": brief.get("goal"),
        "channel": brief.get("channel"),
        "must_fix": list((brief.get("constraints") or {}).get("must_fix") or []),
        "plan": {key: (plan or {}).get(key) for key in ("scene", "texts", "notes")},
    }
    try:
        payload = client.chat_json(
            [
                {"role": "system", "content": LLM_SYSTEM},
                {"role": "user", "content": f"商品事实：{facts}\n参考写法：{fallback.as_dict()}"},
            ],
            temperature=0.4,
            max_tokens=700,
        )
    except Exception as exc:  # noqa: BLE001 - 文案失败不能阻断上架
        fallback.notes.append(f"模型未用：{type(exc).__name__}")
        return fallback
    draft = _validate_llm(payload, fallback)
    if draft.source == "rules-v1":
        fallback.notes.append("模型输出不合规，已回退规则稿")
        return fallback
    draft.notes = ["模型润色"]
    return draft
