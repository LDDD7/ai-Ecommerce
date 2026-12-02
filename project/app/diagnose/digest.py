"""每日巡检摘要（digest）：把「今天要看的几张卡」压成一段话 + 结构化列表。

为什么需要：诊断页是「按需点开」的，运营不会每天早上主动刷新。巡检摘要的
用途是给「早上第一眼看」和后续的企业微信推送（m14039 用户说后续再加）留一个
稳定出口：一段文字 + 几条卡片摘要，字数可控、可直接贴群。

`is_new` 用 `diagnosis_seen` 表判断：这个 `card_key` 昨天（或更早）出现过就是
老问题，第一次出现就是新问题。这张表本来是为「确认机制」建的，机制撤了，
但表保留了——正好给「新/老」标签用（见 guard.py 的说明）。
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from app.diagnose import feedback

MAX_LINES = 6


def _conn(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def _seen_before(db_path: str | Path, as_of: date) -> set[str]:
    """昨天及更早出现过的 card_key 集合（今天的不算）。"""
    try:
        with _conn(db_path) as conn:
            rows = conn.execute(
                "SELECT card_key FROM diagnosis_seen WHERE last_as_of < ?",
                (as_of.isoformat(),),
            ).fetchall()
    except sqlite3.Error:
        return set()
    return {row["card_key"] for row in rows}


def build(
    db_path: str | Path,
    *,
    as_of: date,
    cards: list[dict[str, Any]],
    accuracy_days: int = 30,
) -> dict[str, Any]:
    """把一次诊断的结果压成巡检摘要（不重新跑诊断）。"""
    seen = _seen_before(db_path, as_of)
    items: list[dict[str, Any]] = []
    for card in cards:
        key = card.get("card_key") or ""
        items.append(
            {
                "card_key": key,
                "code": card.get("code"),
                "title": card.get("title"),
                "scope": card.get("scope"),
                "confidence": card.get("confidence"),
                "wording": card.get("wording") or feedback.wording(card.get("confidence")),
                "is_new": bool(key) and key not in seen,
                "gmv_impact": card.get("gmv_impact"),
            }
        )
    items.sort(key=lambda item: -(abs(float(item.get("gmv_impact") or 0.0))))

    new_count = sum(1 for item in items if item["is_new"])
    firm = sum(1 for item in items if item["wording"]["tier"] == "firm")
    accuracy = feedback.summary(db_path, days=accuracy_days, as_of=as_of)

    head = f"{as_of.isoformat()} 店铺巡检：{len(items)} 个问题"
    if items:
        head += f"，其中 {new_count} 个是新的，{firm} 个可以确定"
    else:
        head += "，没有值得报的问题"
    lines = [head]
    for item in items[:MAX_LINES]:
        scope = item.get("scope") or {}
        where = f"{scope.get('dim')}={scope.get('dim_value')}" if scope else ""
        tag = "新" if item["is_new"] else "持续"
        lines.append(
            f"- [{tag}][{item['wording']['label']}] {item['title']}"
            + (f"（{where}）" if where else "")
            + f"，置信度 {float(item.get('confidence') or 0):.2f}"
        )
    if len(items) > MAX_LINES:
        lines.append(f"- 另有 {len(items) - MAX_LINES} 个问题，见诊断页")
    if accuracy.get("total"):
        acc = accuracy.get("accuracy")
        tail = f"人工判断 {accuracy['total']} 次"
        if acc is not None:
            tail += f"，准确率 {acc:.0%}"
        lines.append(tail)

    return {
        "as_of": as_of.isoformat(),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "counts": {"total": len(items), "new": new_count, "firm": firm},
        "items": items,
        "accuracy": {
            "total": accuracy.get("total", 0),
            "accuracy": accuracy.get("accuracy"),
            "window_days": accuracy_days,
        },
        "text": "\n".join(lines),
    }
