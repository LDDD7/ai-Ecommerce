"""app.diagnose.reviews 的离线单元测试。

测试库固定建在 ``project/.tmp/reviews_tests/<uuid>``，不使用 pytest 的
``tmp_path``（本机 %TEMP% ACL 异常，会触发 PermissionError）。
"""

from __future__ import annotations

import atexit
import shutil
import sqlite3
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.diagnose.reviews import review_candidates, review_pressure

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TMP_ROOT = PROJECT_ROOT / ".tmp" / "reviews_tests"

AS_OF = date(2026, 8, 20)


def _cleanup() -> None:
    """整个测试模块跑完后清掉本次的临时库目录。"""
    shutil.rmtree(TMP_ROOT, ignore_errors=True)


atexit.register(_cleanup)


def _new_db() -> str:
    """建一个只含 fact_reviews 的空库，返回路径字符串。"""
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    path = TMP_ROOT / uuid.uuid4().hex
    con = sqlite3.connect(path)
    try:
        con.execute(
            """
            CREATE TABLE fact_reviews (
                review_id TEXT PRIMARY KEY,
                dt TEXT,
                sku_id TEXT,
                rating INTEGER,
                size_fit TEXT,
                text_tag TEXT,
                has_image INTEGER
            )
            """
        )
        con.commit()
    finally:
        con.close()
    return str(path)


def _spread(start: date, days: int, count: int) -> list[date]:
    """在 [start, start+days-1] 内均匀铺 count 条评价（允许同日多条）。"""
    assert count > 0
    return [start + timedelta(days=(i * days) // count) for i in range(count)]


def _insert(db: str, sku: str, dates: list[date], neg: int, tag: str) -> None:
    """插入评价；前 neg 条 rating=2（差评），其余 rating=5。"""
    rows = [
        (f"{tag}-{i}", d.isoformat(), sku, 2 if i < neg else 5, None, None, 0)
        for i, d in enumerate(dates)
    ]
    con = sqlite3.connect(db)
    try:
        con.executemany(
            "INSERT INTO fact_reviews VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        con.commit()
    finally:
        con.close()


def _seed_standard(
    db: str,
    sku: str,
    *,
    cur_n: int = 20,
    cur_neg: int = 12,
    base_n: int = 40,
    base_neg: int = 8,
) -> None:
    """按 AS_OF 的默认 14/28 天窗口铺当前与基线评价。"""
    cur_start = AS_OF - timedelta(days=13)
    base_start = cur_start - timedelta(days=28)
    _insert(db, sku, _spread(cur_start, 14, cur_n), cur_neg, f"{sku}-cur")
    _insert(db, sku, _spread(base_start, 28, base_n), base_neg, f"{sku}-base")


def test_burst_is_detected() -> None:
    """14 天 20 条 12 差评、基线 40 条 8 差评：必须命中。"""
    db = _new_db()
    _seed_standard(db, "SKU_BURST")

    result = review_pressure(db, as_of=AS_OF, sku_id="SKU_BURST")

    assert result is not None
    assert result["sku_id"] == "SKU_BURST"
    assert result["window"] == {"start": "2026-08-07", "end": "2026-08-20"}
    assert result["baseline"] == {"start": "2026-07-10", "end": "2026-08-06"}
    assert result["n_cur"] == 20
    assert result["neg_cur"] == 12
    assert result["rate_cur"] == pytest.approx(0.6)
    assert result["n_base"] == 40
    assert result["neg_base"] == 8
    assert result["rate_base"] == pytest.approx(0.2)
    assert result["rate_ratio"] == pytest.approx(3.0)
    assert result["p_value"] == pytest.approx(0.00010172876515704842, rel=1e-12)
    assert result["significant"] is True


def test_small_current_sample_is_ignored() -> None:
    """当前只有 3 条 2 差评：样本不足，返回 None。"""
    db = _new_db()
    _seed_standard(db, "SKU_SMALL", cur_n=3, cur_neg=2)

    assert review_pressure(db, as_of=AS_OF, sku_id="SKU_SMALL") is None


def test_zero_or_tiny_baseline_is_ignored() -> None:
    """基线没有评价、或只有 5 条评价：都不做判断。"""
    db = _new_db()
    cur_start = AS_OF - timedelta(days=13)
    base_start = cur_start - timedelta(days=28)

    # 基线完全为空。
    _insert(db, "SKU_NO_BASE", _spread(cur_start, 14, 20), 12, "SKU_NO_BASE-cur")
    assert review_pressure(db, as_of=AS_OF, sku_id="SKU_NO_BASE") is None

    # 基线只有 5 条，低于 MIN_BASE_REVIEWS。
    _insert(db, "SKU_TINY_BASE", _spread(cur_start, 14, 20), 12, "SKU_TINY_BASE-cur")
    _insert(db, "SKU_TINY_BASE", _spread(base_start, 28, 5), 1, "SKU_TINY_BASE-base")
    assert review_pressure(db, as_of=AS_OF, sku_id="SKU_TINY_BASE") is None


def test_rate_rise_below_neg_rate_threshold_is_not_significant() -> None:
    """负评率 0.30 虽高于基线 0.10 且 p 显著，但未过 0.35，不算命中。"""
    db = _new_db()
    cur_start = AS_OF - timedelta(days=13)
    base_start = cur_start - timedelta(days=28)
    _insert(db, "SKU_BELOW_RATE", _spread(cur_start, 14, 20), 6, "below-cur")
    _insert(db, "SKU_BELOW_RATE", _spread(base_start, 28, 100), 10, "below-base")

    result = review_pressure(db, as_of=AS_OF, sku_id="SKU_BELOW_RATE")

    assert result is not None
    assert result["rate_cur"] == pytest.approx(0.30)
    assert result["rate_ratio"] == pytest.approx(3.0)
    assert result["p_value"] == pytest.approx(0.01125313416450901, rel=1e-12)
    assert result["significant"] is False
    assert review_candidates(db, as_of=AS_OF) == []


def test_candidates_are_sorted_by_p_then_rate() -> None:
    """候选按 p 升序、rate 降序；低负评率 SKU 被过滤，limit 生效。"""
    db = _new_db()
    # 相同基线 40/8，当前差评数越多 p 越小。
    _seed_standard(db, "SKU_A", cur_neg=14)
    _seed_standard(db, "SKU_B", cur_neg=12)
    _seed_standard(db, "SKU_C", cur_neg=10)
    _seed_standard(db, "SKU_D", cur_neg=4)  # rate 0.20，不达标
    _seed_standard(db, "SKU_E", cur_neg=13)

    found = review_candidates(db, as_of=AS_OF)

    assert [item["sku_id"] for item in found] == [
        "SKU_A",
        "SKU_E",
        "SKU_B",
        "SKU_C",
    ]
    assert all(item["significant"] is True for item in found)
    p_values = [item["p_value"] for item in found]
    assert p_values == sorted(p_values)
    rates = [item["rate_cur"] for item in found]
    assert rates == sorted(rates, reverse=True)

    limited = review_candidates(db, as_of=AS_OF, limit=2)
    assert [item["sku_id"] for item in limited] == ["SKU_A", "SKU_E"]
    assert review_candidates(db, as_of=AS_OF, limit=0) == []


def test_empty_database_returns_no_candidates() -> None:
    """空库返回空列表。"""
    db = _new_db()

    assert review_candidates(db, as_of=AS_OF) == []
    assert review_pressure(db, as_of=AS_OF, sku_id="SKU_NONE") is None


def test_window_includes_both_endpoints() -> None:
    """当前窗口含首尾日；窗口前一天归入基线，不重复计数。"""
    db = _new_db()
    cur_start = date(2026, 8, 7)
    base_start = date(2026, 7, 10)

    cur_dates = [cur_start, AS_OF] + _spread(date(2026, 8, 8), 12, 6)
    _insert(db, "SKU_EDGE", cur_dates, 6, "edge-cur")

    base_dates = [base_start, date(2026, 8, 6)] + _spread(
        date(2026, 7, 11), 26, 23
    )
    _insert(db, "SKU_EDGE", base_dates, 5, "edge-base")

    result = review_pressure(db, as_of=AS_OF, sku_id="SKU_EDGE")

    assert result is not None
    assert result["n_cur"] == 8  # 8/7 和 8/20 都被算入，8/6 不在内
    assert result["n_base"] == 25  # 7/10 和 8/6 都被算入
    assert result["window"] == {"start": "2026-08-07", "end": "2026-08-20"}
    assert result["baseline"] == {"start": "2026-07-10", "end": "2026-08-06"}


def test_custom_window_sizes_and_p_value() -> None:
    """自定义 7/14 天窗口：日期边界与 p 值都要正确。"""
    db = _new_db()
    as_of = date(2026, 9, 30)
    _insert(
        db,
        "SKU_CUSTOM",
        _spread(date(2026, 9, 24), 7, 8),
        6,
        "custom-cur",
    )
    _insert(
        db,
        "SKU_CUSTOM",
        _spread(date(2026, 9, 10), 14, 30),
        6,
        "custom-base",
    )

    result = review_pressure(
        db,
        as_of=as_of,
        sku_id="SKU_CUSTOM",
        window_days=7,
        baseline_days=14,
    )

    assert result is not None
    assert result["window"] == {"start": "2026-09-24", "end": "2026-09-30"}
    assert result["baseline"] == {"start": "2026-09-10", "end": "2026-09-23"}
    assert result["n_cur"] == 8
    assert result["n_base"] == 30
    assert result["p_value"] == pytest.approx(0.0012313600000000008, rel=1e-12)
    assert result["significant"] is True


def test_stable_noise_skus_produce_no_candidates() -> None:
    """30 个负评率稳定在 15%~25% 的 SKU：不应产生任何候选。"""
    db = _new_db()
    for i in range(30):
        _seed_standard(
            db,
            f"SKU_NOISE_{i:02d}",
            cur_n=20,
            cur_neg=3 + (i % 3),
            base_n=40,
            base_neg=8,
        )

    assert review_candidates(db, as_of=AS_OF) == []


def test_missing_table_raises_instead_of_swallowing() -> None:
    """表不存在时异常向上抛，不返回空结果掩盖问题。"""
    db = _new_db()
    con = sqlite3.connect(db)
    try:
        con.execute("DROP TABLE fact_reviews")
        con.commit()
    finally:
        con.close()

    with pytest.raises(sqlite3.OperationalError):
        review_pressure(db, as_of=AS_OF, sku_id="SKU_BURST")
