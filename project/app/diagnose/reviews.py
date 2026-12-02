"""多日累计差评压力检测（R6：差评爆发）。

背景
----
``fact_reviews`` 里单个 SKU 每天只有 1~2 条评价。若只看一天或一周，
两比例 z 检验的样本量远远不够，R6 几乎不可能被检出；即使把窗口
拉长到多天，单个 SKU 的样本量仍然很小。本模块因此不追求「单点显著」，
而是把当前窗口与紧邻的历史基线各自累计，做精确二项右尾检验，
返回候选点供诊断层做二次确认。

窗口定义
--------
- 当前窗口：``[as_of - window_days + 1, as_of]``，含首尾两天。
- 基线窗口：``[当前窗口.start - baseline_days, 当前窗口.start - 1]``，
  紧邻当前窗口且不重叠。
- 所有日期以 ISO 字符串与 ``dt`` 比较，不做时区/时间解析。

判定
----
- 当前样本 ``n_cur >= MIN_REVIEWS`` 且基线样本 ``n_base >= MIN_BASE_REVIEWS``，
  否则 :func:`review_pressure` 返回 ``None``（样本不够，不做判断）。
- 负评率 ``rate_cur >= MIN_NEG_RATE``、相对基线比率 ``rate_ratio >= RATE_RATIO``、
  精确二项右尾 ``p_value <= P_VALUE_MAX``，三者同时满足才 ``significant=True``。
- 基线比例下限 ``p0 = max(rate_base, 0.02)``：既避免除零，也避免基线
  0 差评时把 p 值压到不合理的 0。

实测结论（project/data/store.db，数据截至 2026-11-30）
----------------------------------------------------
用本模块扫描 R6 注入的 10 个 SKU（2026-08-05~08-20 的 10 个真值 SKU）：

    2026-08-06：R6 候选 0/10，全库候选 0
    2026-08-12：R6 候选 0/10，全库候选 1
    2026-08-19：R6 候选 0/10，全库候选 0

这不是实现漏检，而是样本量问题：R6 的 10 个 SKU 在 2026-08-05~08-20
合计只有 30 条评价、14 条差评，摊到单个 SKU 后，上述三个窗口里 14 天
当前样本最多 10 条、28 天基线最多 19 条，基线全部低于
``MIN_BASE_REVIEWS=25``，``review_pressure`` 直接返回 ``None``。这是重要
的负面结论：在当前数据密度下，「单 SKU 多日累计 + 二项检验」依然无法
可靠触发 R6；R6 需要跨 SKU 聚合或换检测粒度。

全库唯一的候选出现在 2026-08-12：SKU0116，p=0.0194，rate_cur=0.50
（6/12），rate_base=0.20（7/35）。它不在任何真值组，在相邻两个观测日
也没有再出现，说明单日候选会受窗口切分影响。合成数据上 30 个负评率
稳定在 15%~25% 的 SKU 产生 0 个候选，说明阈值不会「大量」产噪，但
也不承诺零误报。本模块的价值是提供可配置、可复现的机制和噪声可控的
候选列表，而不是硬凑出显著结果。

只读、无第三方依赖；SQLite 以 ``mode=ro`` 打开，异常向上抛出。
"""

from __future__ import annotations

import math
import sqlite3
from datetime import date, timedelta
from pathlib import Path

# 默认参数：R6 检测的推荐配置。
WINDOW_DAYS = 14
BASELINE_DAYS = 28
MIN_REVIEWS = 8
MIN_BASE_REVIEWS = 25
MIN_NEG_RATE = 0.35
RATE_RATIO = 1.8
P_VALUE_MAX = 0.05

# 基线差评率的下限，防止基线为 0 时除零，也避免 p 值被压到 0。
_MIN_BASE_RATE = 0.02

# 差评定义：评分 <= 3。
_NEG_RATING_MAX = 3


def _connect_ro(db_path: str | Path) -> sqlite3.Connection:
    """以只读 URI 打开 SQLite；数据库不存在时由 sqlite3 抛异常。"""
    path = Path(db_path)
    con = sqlite3.connect(
        f"file:{path.as_posix()}?mode=ro",
        uri=True,
        timeout=5,
    )
    return con


def _window_bounds(
    as_of: date,
    window_days: int,
    baseline_days: int,
) -> tuple[date, date, date, date]:
    """返回 (当前起, 当前止, 基线起, 基线止)，两个窗口均含首尾。"""
    if window_days < 1:
        raise ValueError("window_days 必须 >= 1")
    if baseline_days < 1:
        raise ValueError("baseline_days 必须 >= 1")

    cur_end = as_of
    cur_start = as_of - timedelta(days=window_days - 1)
    base_end = cur_start - timedelta(days=1)
    base_start = base_end - timedelta(days=baseline_days - 1)
    return cur_start, cur_end, base_start, base_end


def _count_reviews(
    con: sqlite3.Connection,
    sku_id: str,
    start: date,
    end: date,
) -> tuple[int, int]:
    """统计 [start, end] 内的 (评价数, 差评数)。"""
    row = con.execute(
        """
        SELECT
            COUNT(*) AS n,
            COALESCE(SUM(CASE WHEN rating <= ? THEN 1 ELSE 0 END), 0) AS neg
        FROM fact_reviews
        WHERE sku_id = ? AND dt >= ? AND dt <= ?
        """,
        (_NEG_RATING_MAX, sku_id, start.isoformat(), end.isoformat()),
    ).fetchone()
    # COUNT/SUM 一定返回一行，row 不会为 None。
    assert row is not None
    return int(row[0]), int(row[1])


def _binomial_right_tail(k: int, n: int, p: float) -> float:
    """精确二项右尾 P(X >= k)，其中 X ~ B(n, p)。

    用 ``math.comb`` 直接求和，不依赖 scipy。n 为窗口内评价数，
    实盘中通常只有几十到几百，直接求和足够快。
    """
    if k <= 0:
        return 1.0
    if k > n:
        return 0.0

    p = min(max(p, 0.0), 1.0)
    q = 1.0 - p
    total = 0.0
    for i in range(k, n + 1):
        total += math.comb(n, i) * (p**i) * (q ** (n - i))
    return min(max(total, 0.0), 1.0)


def _build_pressure(
    sku_id: str,
    cur_start: date,
    cur_end: date,
    base_start: date,
    base_end: date,
    n_cur: int,
    neg_cur: int,
    n_base: int,
    neg_base: int,
) -> dict[str, object] | None:
    """按已统计好的四个计数构造结果；样本不足返回 None。"""
    if n_cur < MIN_REVIEWS or n_base < MIN_BASE_REVIEWS:
        return None

    rate_cur = neg_cur / n_cur
    rate_base = neg_base / n_base
    p0 = max(rate_base, _MIN_BASE_RATE)
    rate_ratio = rate_cur / p0
    p_value = _binomial_right_tail(neg_cur, n_cur, p0)

    significant = (
        rate_cur >= MIN_NEG_RATE
        and rate_ratio >= RATE_RATIO
        and p_value <= P_VALUE_MAX
    )

    return {
        "sku_id": sku_id,
        "window": {
            "start": cur_start.isoformat(),
            "end": cur_end.isoformat(),
        },
        "baseline": {
            "start": base_start.isoformat(),
            "end": base_end.isoformat(),
        },
        "n_cur": n_cur,
        "neg_cur": neg_cur,
        "rate_cur": rate_cur,
        "n_base": n_base,
        "neg_base": neg_base,
        "rate_base": rate_base,
        "rate_ratio": rate_ratio,
        "p_value": p_value,
        "significant": significant,
    }


def _pressure_for_sku(
    con: sqlite3.Connection,
    sku_id: str,
    as_of: date,
    window_days: int,
    baseline_days: int,
) -> dict[str, object] | None:
    """在已有连接上计算单个 SKU 的压力；当前样本不足时提前返回。"""
    cur_start, cur_end, base_start, base_end = _window_bounds(
        as_of, window_days, baseline_days
    )

    n_cur, neg_cur = _count_reviews(con, sku_id, cur_start, cur_end)
    if n_cur < MIN_REVIEWS:
        return None

    n_base, neg_base = _count_reviews(con, sku_id, base_start, base_end)
    return _build_pressure(
        sku_id,
        cur_start,
        cur_end,
        base_start,
        base_end,
        n_cur,
        neg_cur,
        n_base,
        neg_base,
    )


def review_pressure(
    db_path: str,
    *,
    as_of: date,
    sku_id: str,
    window_days: int = WINDOW_DAYS,
    baseline_days: int = BASELINE_DAYS,
) -> dict[str, object] | None:
    """计算单个 SKU 在 ``as_of`` 当天的多日累计差评压力。

    当前窗口为 ``[as_of - window_days + 1, as_of]``，基线窗口紧邻其前
    ``baseline_days`` 天。当前样本少于 ``MIN_REVIEWS`` 或基线样本少于
    ``MIN_BASE_REVIEWS`` 时返回 ``None``；否则返回完整统计与
    ``significant`` 标记。

    参数
    ----
    db_path: SQLite 路径，内部以只读方式打开。
    as_of: 观测截止日（含当天）。
    sku_id: 单个 SKU。
    window_days: 当前窗口天数，默认 14。
    baseline_days: 基线窗口天数，默认 28。

    异常
    ----
    数据库不存在、表不存在、SQL 错误等均向上抛出，不做吞异常处理。
    """
    con = _connect_ro(db_path)
    try:
        return _pressure_for_sku(con, sku_id, as_of, window_days, baseline_days)
    finally:
        con.close()


def review_candidates(
    db_path: str,
    *,
    as_of: date,
    limit: int = 20,
) -> list[dict[str, object]]:
    """扫描全库，返回 ``as_of`` 当天满足 R6 阈值的候选 SKU。

    只扫描当前窗口内有评价的 SKU；按 ``p_value`` 升序、``rate_cur``
    降序排列，最多返回 ``limit`` 条。样本不足的 SKU（``review_pressure``
    返回 ``None``）直接跳过。

    这是纯只读查询：不写库、不改任何全局状态，异常向上抛出。
    """
    if limit <= 0:
        return []

    cur_start, cur_end, _, _ = _window_bounds(as_of, WINDOW_DAYS, BASELINE_DAYS)
    con = _connect_ro(db_path)
    try:
        rows = con.execute(
            """
            SELECT DISTINCT sku_id
            FROM fact_reviews
            WHERE dt >= ? AND dt <= ? AND sku_id IS NOT NULL
            ORDER BY sku_id
            """,
            (cur_start.isoformat(), cur_end.isoformat()),
        ).fetchall()

        found: list[dict[str, object]] = []
        for (sku_id,) in rows:
            item = _pressure_for_sku(
                con,
                str(sku_id),
                as_of,
                WINDOW_DAYS,
                BASELINE_DAYS,
            )
            if item is not None and bool(item["significant"]):
                found.append(item)

        found.sort(
            key=lambda item: (
                float(item["p_value"]),
                -float(item["rate_cur"]),
            )
        )
        return found[:limit]
    finally:
        con.close()
