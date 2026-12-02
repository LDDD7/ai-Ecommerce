"""P2 合规检查：上架前把「会被平台驳回」和「会被投诉」的话挑出来。

判定口径是保守的：**只要出现一处绝对化用语/医疗功效/联系方式就 fail**（平台上这类
是最常见的驳回原因），描述过长、缺价格这类只 warn。图片侧只检查我们自己能测出来的
三件事（有没有图、文字占比、水印），不假装能做 OCR 审图。

每条结果都带 `text`（给人看的解释）与 `where`（title/bullets/description/keywords/image），
商家照着改就行，不需要理解规则名。
"""

from __future__ import annotations

import re
from typing import Any

TITLE_MAX = 60
DESC_MAX = 800
MIN_KEYWORDS = 3
IMAGE_TEXT_MAX = 0.35

# (正则, 码, 级别, 说明)。顺序即命中顺序。
RULES: tuple[tuple[str, str, str, str], ...] = (
    (r"最(?:低|高|好|佳|强|大|小|新|先进|便宜|实惠|划算|专业|专业级)", "EXTREME_WORD", "fail",
     "「最…」属于绝对化用语，平台会驳回"),
    (r"第一|No\.?1|NO\.?1|top\s*1", "EXTREME_WORD", "fail", "「第一 / No.1」属于绝对化用语"),
    (r"100%|百分百|绝对|永久|万能|全网(?:最|唯一)|国家级|独家", "EXTREME_WORD", "fail",
     "绝对化承诺（100%/绝对/永久/万能/国家级/全网最）"),
    (r"治疗|根治|药效|疗程|抗菌|杀菌|消炎|降血压|减肥|瘦身|燃脂", "MEDICAL_CLAIM", "fail",
     "医疗/功效类表述属于禁用词"),
    (r"微信|vx|VX|薇信|扣扣|QQ号|加我|私聊|电话|手机号", "CONTACT_INFO", "fail",
     "站外联系方式会被判定为导流"),
    (r"1[3-9]\d{9}", "CONTACT_INFO", "fail", "正文里出现手机号"),
    (r"https?://|www\.|淘宝链接|拼多多链接|抖音链接", "EXTERNAL_LINK", "fail", "站外链接/平台链接"),
    (r"原价|划线价|全网最低|限时秒杀|最后一天|史低", "PROMO_CLAIM", "warn",
     "价格类承诺需要与后台价格一致，平台可能要求凭证"),
    (r"纯手工|原单|尾单|外贸原单|高仿|复刻", "BRAND_RISK", "warn", "来源类表述容易被判侵权"),
)

_COMPILED = tuple((re.compile(pattern), code, level, text) for pattern, code, level, text in RULES)


def _scan(text: str, where: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for regex, code, level, message in _COMPILED:
        match = regex.search(text)
        if match:
            found.append(
                {
                    "code": code,
                    "level": level,
                    "text": f"{message}（命中「{match.group(0)}」）",
                    "where": where,
                }
            )
    return found


def draft_text(listing: dict[str, Any]) -> dict[str, str]:
    bullets = "；".join(str(item) for item in (listing.get("bullets") or []))
    keywords = "，".join(str(item) for item in (listing.get("keywords") or []))
    return {
        "title": str(listing.get("title") or ""),
        "bullets": bullets,
        "description": str(listing.get("description") or ""),
        "keywords": keywords,
    }


def check_listing(
    listing: dict[str, Any],
    *,
    asset: dict[str, Any] | None = None,
    must_fix: tuple[str, ...] = (),
) -> dict[str, Any]:
    """`listing` 可以是待落库的草稿 dict；`asset` 是选中的素材（可为 None）。"""
    checks: list[dict[str, Any]] = []
    texts = draft_text(listing)
    for where, body in texts.items():
        checks.extend(_scan(body, where))

    title = texts["title"]
    if len(title) > TITLE_MAX:
        checks.append({"code": "TITLE_TOO_LONG", "level": "fail", "where": "title",
                       "text": f"标题 {len(title)} 字，超过 {TITLE_MAX} 字上限"})
    if len(texts["description"]) > DESC_MAX:
        checks.append({"code": "DESC_TOO_LONG", "level": "warn", "where": "description",
                       "text": f"描述 {len(texts['description'])} 字，超过 {DESC_MAX} 字建议值"})
    keywords = [item for item in (listing.get("keywords") or []) if str(item).strip()]
    if len(keywords) < MIN_KEYWORDS:
        checks.append({"code": "KEYWORDS_FEW", "level": "warn", "where": "keywords",
                       "text": f"关键词只有 {len(keywords)} 个，建议至少 {MIN_KEYWORDS} 个"})
    if listing.get("price") is None:
        checks.append({"code": "PRICE_MISSING", "level": "warn", "where": "price",
                       "text": "还没填售价，上架前需要补"})

    measured = ((asset or {}).get("meta") or {}).get("measured") or {}
    if not asset or asset.get("kind") != "image":
        checks.append({"code": "NO_IMAGE", "level": "fail", "where": "image",
                       "text": "还没有选中的主图"})
    else:
        coverage = measured.get("text_coverage")
        if isinstance(coverage, (int, float)) and coverage > IMAGE_TEXT_MAX:
            checks.append({"code": "IMAGE_TEXT_HEAVY", "level": "warn", "where": "image",
                           "text": f"主图文字占比 {coverage:.0%}，超过 {IMAGE_TEXT_MAX:.0%} 会压转化"})
        if measured.get("has_watermark"):
            checks.append({"code": "IMAGE_WATERMARK", "level": "fail", "where": "image",
                           "text": "主图带水印，平台通常不允许"})
        if "NO_SIZE_CHART" in must_fix and not measured.get("has_size_chart"):
            checks.append({"code": "IMAGE_SIZE_CHART_MISSING", "level": "fail", "where": "image",
                           "text": "要求补尺码表，但主图里没有"})

    fails = [item for item in checks if item["level"] == "fail"]
    warns = [item for item in checks if item["level"] == "warn"]
    score = max(0.0, 1.0 - 0.35 * len(fails) - 0.10 * len(warns))
    verdict = "fail" if fails else ("warn" if warns else "pass")
    return {
        "verdict": verdict,
        "score": round(score, 3),
        "checks": checks,
        # 一条文案可能同时命中两条规则（「全网最低」既是绝对化又是价格承诺），
        # 但给商家看的「必须改」清单按码去重，不然只会让人以为有两处问题。
        "blockers": list(dict.fromkeys(item["code"] for item in fails)),
        "counts": {"fail": len(fails), "warn": len(warns)},
    }
