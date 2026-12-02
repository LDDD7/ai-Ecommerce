"""诊断卡的人工反馈（「对 / 错 / 说不清」）与措辞分档。

为什么要有这一层：回测只能证明「在合成数据的真值上」准不准（52%），
但店里真实发生的问题没有 `anomaly_gt`。上了真实数据之后，唯一能积累的
准确率来自运营在卡上点的三个按钮。所以：

1. 每张卡带 `card_key`（`code|dim|value`），按钮点下去按 (card_key, as_of) 落库，
   同一天重复点覆盖（改主意不算新样本）。
2. `accuracy()` 按最近 N 天汇总，按根因分组——哪一类问题系统老说错，一目了然。
3. `wording()` 把置信度折成三档措辞，让「确定的事」和「只能给方向的事」在
   文案上就能分开，而不是所有卡都用同一副笃定的语气。

三档措辞的边界不是拍脑袋：0.75 以上回测里几乎不错（R3/R5 的高分卡），
0.55~0.75 是「方向对、细节可能要修」，0.55 以下只给方向（R4/R8 的低分卡）。
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

VERDICTS = ("correct", "wrong", "unclear")
VERDICT_LABEL = {
    "correct": "对",
    "wrong": "错",
    "unclear": "说不清",
}
FEEDBACK_DDL = """
CREATE TABLE IF NOT EXISTS diagnosis_feedback (
    card_key   TEXT NOT NULL,
    as_of      TEXT NOT NULL,
    verdict    TEXT NOT NULL,
    note       TEXT NOT NULL DEFAULT '',
    actor      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (card_key, as_of)
)
"""

# 措辞分档：置信度 → 语气。数字与 `guard.MIN_CONFIDENCE*` 对齐：
# 出卡门槛 0.58 附近刚好是「倾向」的下沿，0.75 以上才算「确定」。
FIRM_MIN = 0.75
LEAN_MIN = 0.55


def _conn(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_schema(db_path: str | Path) -> None:
    with _conn(db_path) as conn:
        conn.executescript(FEEDBACK_DDL)


def wording(confidence: float | None) -> dict[str, Any]:
    """置信度 → 措辞档位。UI 用它决定标题前的标签与提示语气。"""
    value = float(confidence or 0.0)
    if value >= FIRM_MIN:
        return {
            "tier": "firm",
            "label": "确定",
            "hint": "证据充分、方向明确，可以直接按这个结论行动",
        }
    if value >= LEAN_MIN:
        return {
            "tier": "lean",
            "label": "倾向",
            "hint": "方向大概率对，幅度或范围可能还要看两天",
        }
    return {
        "tier": "lead",
        "label": "只能给方向",
        "hint": "证据偏弱，建议先人工核实再动手",
    }


def record(
    db_path: str | Path,
    *,
    card_key: str,
    as_of: date | str,
    verdict: str,
    note: str = "",
    actor: str = "",
) -> dict[str, Any]:
    """记录一次人工判断；同 (card_key, as_of) 覆盖。"""
    key = str(card_key or "").strip()
    if not key:
        raise ValueError("缺少 card_key")
    if verdict not in VERDICTS:
        raise ValueError(f"verdict 只能是 {'/'.join(VERDICTS)}")
    day = as_of.isoformat() if isinstance(as_of, date) else str(as_of)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    ensure_schema(db_path)
    with _conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO diagnosis_feedback (card_key, as_of, verdict, note, actor, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(card_key, as_of) DO UPDATE SET
                verdict = excluded.verdict,
                note = excluded.note,
                actor = excluded.actor,
                created_at = excluded.created_at
            """,
            (key, day, verdict, note[:200], actor[:40], now),
        )
    return {"card_key": key, "as_of": day, "verdict": verdict, "note": note[:200]}


def _code_of(card_key: str) -> str:
    return str(card_key or "").split("|", 1)[0]


def summary(
    db_path: str | Path,
    *,
    days: int = 30,
    as_of: date | None = None,
) -> dict[str, Any]:
    """最近 N 天的人工判断汇总（整体 + 分根因）。"""
    ensure_schema(db_path)
    end = as_of or date.today()
    start = end - timedelta(days=max(1, days) - 1)
    with _conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT card_key, as_of, verdict, note, actor, created_at
            FROM diagnosis_feedback
            WHERE as_of BETWEEN ? AND ?
            ORDER BY as_of DESC, created_at DESC
            """,
            (start.isoformat(), end.isoformat()),
        ).fetchall()

    total = len(rows)
    counts = {v: 0 for v in VERDICTS}
    by_code: dict[str, dict[str, int]] = {}
    for row in rows:
        verdict = row["verdict"]
        counts[verdict] = counts.get(verdict, 0) + 1
        code = _code_of(row["card_key"])
        bucket = by_code.setdefault(code, {v: 0 for v in VERDICTS})
        bucket[verdict] = bucket.get(verdict, 0) + 1

    judged = counts["correct"] + counts["wrong"]
    accuracy = round(counts["correct"] / judged, 4) if judged else None

    def _rate(bucket: dict[str, int]) -> float | None:
        done = bucket["correct"] + bucket["wrong"]
        return round(bucket["correct"] / done, 4) if done else None

    return {
        "window": {"start": start.isoformat(), "end": end.isoformat(), "days": days},
        "total": total,
        "counts": counts,
        "accuracy": accuracy,
        "by_code": {
            code: {**bucket, "accuracy": _rate(bucket)}
            for code, bucket in sorted(by_code.items())
        },
        "recent": [dict(row) for row in rows[:20]],
    }


def attach(cards: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """给诊断卡补 `card_key` 与 `wording`（就地修改并返回）。"""
    from app.diagnose.guard import card_key

    out: list[dict[str, Any]] = []
    for card in cards:
        card["card_key"] = card_key(card)
        card["wording"] = wording(card.get("confidence"))
        out.append(card)
    return out
