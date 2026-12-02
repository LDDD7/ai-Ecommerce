"""口碑观察（R6 的降级版，明确「不下结论」）。

背景：R6「差评爆发」在 180 天合成数据里不可检出——300 个 SKU 全是「女装/连衣裙」，
类目聚合等于全店聚合；10 个注入 SKU 分散在 5 个款式 / 5 个供应商，
单 SKU 每周只有 ~3.8 条评价，14 天窗口里 3~8 条，跌 1 分也分不清是货的问题还是噪声。
（证据见 `project/docs/eval-report.md` §9.6 与 `.tmp/r6_*.py` 四个只读脚本。）

这里的定位不是「诊断」，是「观察」：
- 只比平均星级（比负评条数稳），窗口 14 天 vs 前 28 天；
- 样本不足直接不出现（MIN_REVIEWS=8）；
- 输出措辞固定为「仅供留意」，不写根因、不进诊断卡、不参与精度统计。

如果哪天真的接入了评价量充足的真实店铺数据，可以把它升级成候选信号，
再交给 `hypothesis.py` 去打根因分——现在不做。
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any

MIN_REVIEWS = 8
MIN_BASE_REVIEWS = 20
MIN_DROP = 0.40
MAX_ITEMS = 10
DISCLAIMER = "这不是诊断结论：样本量足够提示「值得看一眼」，根因仍需人工核对。"


def _connect_ro(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _bounds(
    as_of: str | date, *, window_days: int, baseline_days: int
) -> tuple[str, str, str, str]:
    # 路由层传的是 date，工具脚本传的是字符串，这里统一收口
    end = as_of if isinstance(as_of, date) else date.fromisoformat(as_of)
    start = end - timedelta(days=window_days - 1)
    base_end = start - timedelta(days=1)
    base_start = base_end - timedelta(days=baseline_days - 1)
    return start.isoformat(), end.isoformat(), base_start.isoformat(), base_end.isoformat()


def observe(
    db_path: str | Path,
    *,
    as_of: str | date,
    window_days: int = 14,
    baseline_days: int = 28,
    min_reviews: int = MIN_REVIEWS,
    min_drop: float = MIN_DROP,
    limit: int = MAX_ITEMS,
) -> dict[str, Any]:
    """近 `window_days` 天平均星级明显低于前 `baseline_days` 天的 SKU 清单。"""
    if not 7 <= window_days <= 60:
        raise ValueError("窗口要在 7~60 天之间")
    if not 14 <= baseline_days <= 180:
        raise ValueError("基线要在 14~180 天之间")

    start, end, base_start, base_end = _bounds(
        as_of, window_days=window_days, baseline_days=baseline_days
    )
    conn = _connect_ro(db_path)
    try:
        rows = conn.execute(
            "SELECT sku_id,"
            " SUM(CASE WHEN dt BETWEEN ? AND ? THEN 1 ELSE 0 END) AS n_cur,"
            " SUM(CASE WHEN dt BETWEEN ? AND ? THEN rating ELSE 0 END) AS sum_cur,"
            " SUM(CASE WHEN dt BETWEEN ? AND ? THEN 1 ELSE 0 END) AS n_base,"
            " SUM(CASE WHEN dt BETWEEN ? AND ? THEN rating ELSE 0 END) AS sum_base"
            " FROM fact_reviews GROUP BY sku_id",
            (start, end, start, end, base_start, base_end, base_start, base_end),
        ).fetchall()
        titles = {
            r["sku_id"]: r["title"]
            for r in conn.execute("SELECT sku_id, title FROM dim_sku")
        }
    finally:
        conn.close()

    items: list[dict[str, Any]] = []
    for row in rows:
        n_cur = int(row["n_cur"] or 0)
        n_base = int(row["n_base"] or 0)
        if n_cur < min_reviews or n_base < MIN_BASE_REVIEWS:
            continue
        cur = float(row["sum_cur"] or 0) / n_cur
        base = float(row["sum_base"] or 0) / n_base
        drop = round(base - cur, 2)
        if drop < min_drop:
            continue
        items.append(
            {
                "sku_id": row["sku_id"],
                "title": titles.get(row["sku_id"], ""),
                "rating_now": round(cur, 2),
                "rating_before": round(base, 2),
                "drop": drop,
                "reviews_now": n_cur,
                "reviews_before": n_base,
                "text": f"近 {window_days} 天均分 {cur:.2f}，前 {baseline_days} 天 {base:.2f}（低 {drop:.2f} 分，{n_cur} 条评价）",
            }
        )

    items.sort(key=lambda item: item["drop"], reverse=True)
    items = items[: max(1, min(int(limit), 50))]
    return {
        "as_of": as_of,
        "window_days": window_days,
        "baseline_days": baseline_days,
        "min_reviews": min_reviews,
        "min_drop": min_drop,
        "count": len(items),
        "items": items,
        "disclaimer": DISCLAIMER,
    }
