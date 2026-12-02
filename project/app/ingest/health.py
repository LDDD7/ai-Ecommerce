"""数据体检：这套库能算出多少指标、哪些根因根本没法判断。

只读，不改任何数据。给「数据导入」页顶部的体检区块用。

一个数据集「有没有」很容易看（行数），但真正影响诊断的是四件事：

1. 在不在（缺流量 → 曝光类根因直接失效）；
2. 覆盖多长（只有 7 天，7d vs 28d 的双窗口就没有基线）；
3. 中间断没断（断 5 天，同比窗口对不齐，z 值会虚高）；
4. 新不新（上次导入 30 天前，诊断结论说的是上个月）。

这四条都落在现有表上，不需要新 schema。
"""

from __future__ import annotations

import sqlite3
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

# 每个数据集：表名、日期列（None 表示是维表）、它能支撑的指标。
DATASETS: tuple[dict, ...] = (
    {
        "key": "orders",
        "label": "订单",
        "table": "fact_orders",
        "dt": "dt",
        "metrics": ("gmv", "paid_orders", "aov", "unit_price", "gross_margin", "pay_buyers"),
    },
    {
        "key": "traffic",
        "label": "流量",
        "table": "fact_traffic_daily",
        "dt": "dt",
        "metrics": (
            "uv", "pv", "impressions", "clicks", "ctr", "cvr",
            "detail_uv", "add_cart_uv", "add_cart_rate",
        ),
    },
    {
        "key": "refunds",
        "label": "退款",
        "table": "fact_refunds",
        "dt": "dt",
        "metrics": ("refund_rate", "return_rate"),
    },
    {
        "key": "products",
        "label": "商品",
        "table": "dim_sku",
        "dt": None,
        "metrics": (),
    },
    {
        "key": "reviews",
        "label": "评价",
        "table": "fact_reviews",
        "dt": "dt",
        "metrics": ("neg_review_rate", "dsr", "review_cnt"),
    },
    {
        "key": "inventory",
        "label": "库存",
        "table": "inventory_snapshot",
        "dt": "dt",
        "metrics": ("stockout_rate",),
    },
    {
        "key": "ads",
        "label": "投放",
        "table": "fact_ads",
        "dt": "dt",
        "metrics": ("ad_spend", "roi", "cpc"),
    },
)

# 每个根因至少需要哪些指标才能成立（与 diagnose/hypothesis.py 的 METRIC_RULES 对齐）。
ROOT_CAUSES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("R1", "竞品降价战", ("cvr", "unit_price")),
    ("R2", "主图素材衰减", ("ctr",)),
    ("R3", "热销断货", ("stockout_rate", "paid_orders")),
    ("R4", "尺码与描述不符", ("refund_rate", "return_rate")),
    ("R5", "投放 ROI 恶化", ("roi",)),
    ("R6", "差评爆发", ("dsr",)),
    ("R7", "大促后透支", ("impressions", "paid_orders")),
    ("R8", "竞争加剧 / 流量下滑", ("impressions", "ctr")),
    ("R9", "价格带错配", ("aov",)),
    ("R10", "物流时效恶化", ("refund_rate",)),
)

# 行数少于这个数就认为「有，但太薄」
MIN_ROWS = {"orders": 100, "traffic": 100, "refunds": 20, "products": 10, "reviews": 20, "inventory": 100, "ads": 20}
# 断档超过这么多天才算问题（少 1 天可能是商家真的停业）
GAP_TOLERANCE = 2
# 数据最新日期超过这么多天算「陈旧」
STALE_DAYS = 30
# 体检分权重
W_COVERAGE, W_GAPS, W_FRESH = 70, 15, 15


@dataclass(frozen=True)
class DatasetHealth:
    key: str
    label: str
    table: str
    rows: int
    exists: bool
    span: dict | None
    gap_days: int
    gap_samples: list[list[str]]
    stale_days: int | None
    last_run: dict | None
    status: str
    problems: list[str]
    metrics: list[str]

    def as_dict(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "table": self.table,
            "rows": self.rows,
            "exists": self.exists,
            "span": self.span,
            "gap_days": self.gap_days,
            "gap_samples": self.gap_samples,
            "stale_days": self.stale_days,
            "last_run": self.last_run,
            "status": self.status,
            "problems": self.problems,
            "metrics": list(self.metrics),
        }


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return bool(
        conn.execute("select 1 from sqlite_master where type='table' and name=?", (name,)).fetchone()
    )


def _count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"select count(*) from {table}").fetchone()[0])


def _date_span(conn: sqlite3.Connection, table: str, dt_col: str) -> dict | None:
    row = conn.execute(f"select min({dt_col}), max({dt_col}) from {table}").fetchone()
    if not row or not row[0]:
        return None
    start, end = str(row[0]), str(row[1])
    try:
        days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    except ValueError:
        return None
    return {"start": start, "end": end, "days": days}


def _find_gaps(conn: sqlite3.Connection, table: str, dt_col: str) -> tuple[int, list[list[str]]]:
    """返回（缺失天数, 最多 5 段缺失区间）。跨度上限 800 天，避免历史库扫太狠。"""
    rows = conn.execute(f"select distinct {dt_col} from {table} where {dt_col} is not null").fetchall()
    have = {str(r[0]) for r in rows}
    if not have:
        return 0, []
    try:
        start = date.fromisoformat(min(have))
        end = date.fromisoformat(max(have))
    except ValueError:
        return 0, []
    span = (end - start).days + 1
    if span > 800:
        return 0, []

    missing: list[date] = []
    cursor = start
    while cursor <= end:
        if cursor.isoformat() not in have:
            missing.append(cursor)
        cursor += timedelta(days=1)

    samples: list[list[str]] = []
    run: list[date] = []
    for day in missing:
        if run and (day - run[-1]).days == 1:
            run.append(day)
        else:
            if run:
                samples.append([run[0].isoformat(), run[-1].isoformat()])
            run = [day]
    if run:
        samples.append([run[0].isoformat(), run[-1].isoformat()])
    return len(missing), samples[:5]


def _last_run(conn: sqlite3.Connection, dataset: str) -> dict | None:
    if not _table_exists(conn, "ingest_run"):
        return None
    row = conn.execute(
        "select run_id, filename, verdict, created_at, status from ingest_run "
        "where dataset = ? order by created_at desc limit 1",
        (dataset,),
    ).fetchone()
    if not row:
        return None
    return {"run_id": row[0], "file": row[1], "verdict": row[2], "at": row[3], "status": row[4]}


def _promo_days(conn: sqlite3.Connection) -> int:
    if not _table_exists(conn, "dim_date"):
        return 0
    try:
        return int(conn.execute("select count(*) from dim_date where is_promo = 1").fetchone()[0])
    except sqlite3.Error:
        return 0


def _dataset_health(conn: sqlite3.Connection, spec: dict, today: date) -> DatasetHealth:
    key = spec["key"]
    table = spec["table"]
    metrics = list(spec["metrics"])
    exists = _table_exists(conn, table)
    rows = _count(conn, table) if exists else 0
    problems: list[str] = []

    span: dict | None = None
    gap_days, gap_samples = 0, []
    stale_days: int | None = None
    if exists and spec["dt"] and rows:
        span = _date_span(conn, table, spec["dt"])
        gap_days, gap_samples = _find_gaps(conn, table, spec["dt"])
        if span:
            try:
                # 退货/评价的日期可能晚于「今天」（售后单、追评），负值没有意义，按 0 处理。
                stale_days = max(0, (today - date.fromisoformat(span["end"])).days)
            except ValueError:
                stale_days = None

    if not exists:
        status = "empty"
        problems.append(f"没有 {table} 表")
    elif rows == 0:
        status = "empty"
        problems.append("表是空的")
    else:
        status = "ok"

    if rows and rows < MIN_ROWS.get(key, 20):
        status = "warn"
        problems.append(f"只有 {rows} 行，样本太薄")
    if gap_days >= GAP_TOLERANCE:
        status = "warn"
        head = "、".join(f"{a}~{b}" for a, b in gap_samples[:3])
        problems.append(f"有 {gap_days} 天没有数据（{head}），同比窗口会对不齐")
    if stale_days is not None and stale_days > STALE_DAYS:
        status = "warn"
        problems.append(f"最新数据停在 {span['end']}（{stale_days} 天前），诊断说的是旧情况")
    if status == "ok" and rows and span is None and spec["dt"]:
        status = "warn"
        problems.append("没有可用的日期")

    return DatasetHealth(
        key=key,
        label=spec["label"],
        table=table,
        rows=rows,
        exists=exists,
        span=span,
        gap_days=gap_days,
        gap_samples=gap_samples,
        stale_days=stale_days,
        last_run=_last_run(conn, key) if exists else None,
        status=status,
        problems=problems,
        metrics=metrics,
    )


def health(db_path: str | Path) -> dict:
    """体检结果：逐数据集状态 + 指标可用性 + 根因可用性 + 总分。"""
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(f"数据库不存在：{path}")

    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        today = date.today()
        items = [_dataset_health(conn, spec, today) for spec in DATASETS]
        present = {item.key for item in items if item.rows > 0}

        ready_metrics: list[str] = []
        missing_metrics: list[str] = []
        for item in items:
            for metric in item.metrics:
                (ready_metrics if item.rows > 0 else missing_metrics).append(metric)

        promo_days = _promo_days(conn)
        metric_ready = {metric: True for metric in ready_metrics}
        causes: list[dict] = []
        for code, name, needs in ROOT_CAUSES:
            missing = [n for n in needs if not metric_ready.get(n)]
            if code == "R7" and promo_days == 0:
                missing.append("促销日历")
            causes.append(
                {
                    "code": code,
                    "name": name,
                    "needs": list(needs) + (["促销日历"] if code == "R7" else []),
                    "ready": not missing,
                    "missing": missing,
                }
            )

        coverage = W_COVERAGE * len(present) / len(DATASETS)
        gap_penalty = sum(1 for item in items if item.gap_days >= GAP_TOLERANCE)
        gaps_score = max(0, W_GAPS - 5 * gap_penalty)
        fresh_days = [
            item.stale_days for item in items if item.stale_days is not None and item.rows > 0
        ]
        worst_stale = max(fresh_days) if fresh_days else None
        if worst_stale is None:
            fresh_score = 0
        elif worst_stale <= 7:
            fresh_score = W_FRESH
        elif worst_stale <= STALE_DAYS:
            fresh_score = W_FRESH // 2
        else:
            fresh_score = 0
        score = round(coverage + gaps_score + fresh_score)

        notes: list[str] = []
        if len(present) < len(DATASETS):
            names = [item.label for item in items if item.rows == 0]
            notes.append(f"缺 {'、'.join(names)}：相关指标与根因不可用")
        blocked = [c["code"] for c in causes if not c["ready"]]
        if blocked:
            notes.append(f"{len(blocked)} 个根因判断不了：{'、'.join(blocked)}")
        if worst_stale is not None and worst_stale > STALE_DAYS:
            notes.append(f"数据已 {worst_stale} 天没更新，建议重新导入")
        if not notes:
            notes.append("数据齐、跨度够、没有断档")

        return {
            "score": score,
            "grade": "A" if score >= 90 else "B" if score >= 75 else "C" if score >= 60 else "D",
            "datasets": [item.as_dict() for item in items],
            "metrics": {
                "ready": ready_metrics,
                "missing": missing_metrics,
                "ready_count": len(ready_metrics),
                "total": len(ready_metrics) + len(missing_metrics),
            },
            "root_causes": causes,
            "promo_days": promo_days,
            "worst_stale_days": worst_stale,
            "notes": notes,
            "thresholds": {
                "min_rows": MIN_ROWS,
                "gap_tolerance": GAP_TOLERANCE,
                "stale_days": STALE_DAYS,
                "weights": {"coverage": W_COVERAGE, "gaps": W_GAPS, "fresh": W_FRESH},
            },
        }
    finally:
        conn.close()


if __name__ == "__main__":
    import json

    sys.stdout.reconfigure(encoding="utf-8")
    db = sys.argv[1] if len(sys.argv) > 1 else "data/store.db"
    print(json.dumps(health(db), ensure_ascii=False, indent=2))
