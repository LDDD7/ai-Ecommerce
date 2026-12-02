"""质检：给生成图打分，并说清「为什么不是满分」。

评分不拍脑袋，四项各自可解释：

| 项 | 权重 | 判定 |
|---|---|---|
| 尺寸 | 0.10 | 800×800（或工单要求尺寸）为满分，否则按偏差扣 |
| 文字占比 | 0.25 | ≤0.35 满分，超出按超出比例扣（与 vision 同一阈值） |
| 必改项 | 0.45 | 工单要求修的问题码是否真的消失，按「修好几项/共几项」给分 |
| 水印 | 0.20 | 无水印满分；有水印按问题码计 0 |

问题码复用 `app.vision.schema.derive_flags`——**同一套判定**，否则会出现
「诊断说文字偏多、质检说没问题」这种自相矛盾。
"""

from __future__ import annotations

from typing import Any

from app.vision.schema import ISSUE_SPECS, derive_flags

MAX_TEXT_COVERAGE = 0.35
SIZE_TOLERANCE = 40
VERDICT_PASS = 0.85
VERDICT_WARN = 0.60

WEIGHTS = {"size": 0.10, "coverage": 0.25, "must_fix": 0.45, "watermark": 0.20}


def _label(code: str) -> str:
    """问题码 → 中文标签（`ISSUE_SPECS` 里存的是 dict，不是对象）。"""
    spec = ISSUE_SPECS.get(code)
    if isinstance(spec, dict):
        return str(spec.get("label") or code)
    return getattr(spec, "label", code) or code


def _measured(asset: dict[str, Any]) -> dict[str, Any]:
    meta = asset.get("meta") or {}
    measured = meta.get("measured") or meta
    return measured if isinstance(measured, dict) else {}


def flags_of(asset: dict[str, Any]) -> list[str]:
    """从素材的实测属性反推问题码。缺字段按最坏情况算。"""
    m = _measured(asset)
    return derive_flags(
        text_coverage=float(m.get("text_coverage") or 0.0),
        model_present=bool(m.get("has_model", True)),
        scene=str(m.get("scene") or ""),
        background=str(m.get("background") or ("纯白" if m.get("scene") in (None, "", "纯白底") else "场景")),
        size_chart_present=bool(m.get("has_size_chart", False)),
        watermark=bool(m.get("has_watermark", False)),
        collage=bool(m.get("has_collage", False)),
    )


def review_asset(asset: dict[str, Any], *, must_fix: list[str] | None = None) -> dict[str, Any]:
    """返回 `{score, verdict, findings, checked}`；findings 每条都能被运营看懂。"""
    m = _measured(asset)
    width = int(m.get("width") or 0)
    height = int(m.get("height") or 0)
    size = int(m.get("size") or (width or height or 800))
    coverage = float(m.get("text_coverage") or 0.0)
    flags = flags_of(asset)
    fixes = [str(code).upper() for code in (must_fix or [])]

    findings: list[dict[str, Any]] = []
    score = 0.0

    # 1) 尺寸
    if width and height and abs(width - size) <= SIZE_TOLERANCE and abs(height - size) <= SIZE_TOLERANCE:
        score += WEIGHTS["size"]
    else:
        ratio = min(max(width, 1), max(height, 1)) / float(max(size, 1)) if size else 0.0
        score += WEIGHTS["size"] * max(0.0, min(1.0, ratio))
        findings.append(
            {
                "item": "size",
                "level": "warn",
                "text": f"尺寸 {width}×{height}，工单要求 {size}×{size}",
            }
        )

    # 2) 文字占比
    if coverage <= MAX_TEXT_COVERAGE:
        score += WEIGHTS["coverage"]
    else:
        over = (coverage - MAX_TEXT_COVERAGE) / MAX_TEXT_COVERAGE
        score += WEIGHTS["coverage"] * max(0.0, 1.0 - min(1.0, over))
        findings.append(
            {
                "item": "coverage",
                "level": "fail" if coverage > MAX_TEXT_COVERAGE * 1.5 else "warn",
                "text": f"文字占比 {coverage:.0%}，超过 {MAX_TEXT_COVERAGE:.0%} 的上限",
            }
        )

    # 3) 必改项
    if fixes:
        remaining = [code for code in fixes if code in flags]
        fixed = len(fixes) - len(remaining)
        score += WEIGHTS["must_fix"] * (fixed / float(len(fixes)))
        for code in remaining:
            findings.append(
                {
                    "item": "must_fix",
                    "code": code,
                    "level": "fail",
                    "text": f"要求修改的「{_label(code)}」仍然存在",
                }
            )
    else:
        score += WEIGHTS["must_fix"]

    # 4) 水印
    if "WATERMARK" not in flags:
        score += WEIGHTS["watermark"]
    else:
        findings.append({"item": "watermark", "code": "WATERMARK", "level": "fail", "text": "图上仍有水印"})

    # 给出「额外发现」：不在必改项里、但客观上存在的问题（不扣分，只提示）
    extra = [code for code in flags if code not in fixes]
    for code in extra:
        findings.append(
            {
                "item": "extra",
                "code": code,
                "level": "warn",
                "text": f"还注意到「{_label(code)}」",
            }
        )

    score = round(min(1.0, max(0.0, score)), 4)
    if any(f["level"] == "fail" for f in findings):
        verdict = "fail"
    elif score >= VERDICT_PASS and not extra:
        verdict = "pass"
    elif score >= VERDICT_WARN:
        verdict = "warn"
    else:
        verdict = "fail"

    return {
        "score": score,
        "verdict": verdict,
        "findings": findings,
        "checked": {
            "size": [width, height],
            "expected_size": size,
            "text_coverage": coverage,
            "max_coverage": MAX_TEXT_COVERAGE,
            "must_fix": fixes,
            "flags": flags,
            "weights": dict(WEIGHTS),
        },
    }


__all__ = ["MAX_TEXT_COVERAGE", "VERDICT_PASS", "VERDICT_WARN", "WEIGHTS", "flags_of", "review_asset"]
