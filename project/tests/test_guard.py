"""硬门槛（`app.diagnose.guard`）的单元测试。

门槛的每条规则都对应 180 天回测里的一个真实误报：
- 7 月没有促销日却报「大促后透支」；
- 单 SKU 一周只有几条评价就报「差评爆发」；
- 曝光小跌、点击率大跌（素材问题）却报「流量下滑」。
所以这里不测「函数能跑」，而是逐条测「该拦的拦住、不该拦的放过」。
"""

from __future__ import annotations

import shutil
import sqlite3
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.diagnose import guard

AS_OF = date(2026, 11, 17)

# `%TEMP%` 在本机 ACL 异常（SQLite 建不了 -wal），所以临时库一律放工作区。
WORK = Path(__file__).resolve().parents[1] / ".tmp" / "guard_tests"


@pytest.fixture()
def tmp_dir():
    path = WORK / uuid.uuid4().hex[:8]
    path.mkdir(parents=True, exist_ok=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _db(
    tmp_dir: Path,
    *,
    promo_days: int,
    reviews: int = 40,
    recent: bool = True,
) -> Path:
    """造一个只有 dim_date / fact_reviews 的小库。

    `recent=True` 把促销日放在最后（贴着 AS_OF），`False` 放在最早（模拟
    「促销早就结束了」——7 月初看 618 就是这种情形）。
    """
    path = tmp_dir / "guard.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE dim_date (dt TEXT PRIMARY KEY, is_promo INTEGER DEFAULT 0);
        CREATE TABLE fact_reviews (
            review_id TEXT PRIMARY KEY, dt TEXT, sku_id TEXT, rating INTEGER
        );
        """
    )
    for offset in range(30):
        day = date(2026, 10, 19).toordinal() + offset
        if recent:
            flag = 1 if offset >= 30 - promo_days else 0
        else:
            flag = 1 if offset < promo_days else 0
        conn.execute(
            "INSERT INTO dim_date (dt, is_promo) VALUES (?, ?)",
            (date.fromordinal(day).isoformat(), flag),
        )
    for index in range(reviews):
        conn.execute(
            "INSERT INTO fact_reviews (review_id, dt, sku_id, rating) VALUES (?, ?, ?, ?)",
            (f"rv{index}", "2026-11-15", "SKU0001", 3),
        )
    conn.commit()
    conn.close()
    return path


def _card(code: str, *, dim: str = "sku_id", value: str = "SKU0001", evidence: list | None = None) -> dict:
    return {
        "card_id": f"card_{code}",
        "code": code,
        "title": code,
        "scope": {"dim": dim, "dim_value": value},
        "evidence": evidence or [],
        # 默认给高置信度：这些用例测的是证据规则，不该被置信度门槛先拦掉。
        "confidence": 0.90,
    }


def _ev(metric: str, delta: float) -> dict:
    return {"metric": metric, "delta_pct": delta}


def test_promo_days_counts_window(tmp_dir: Path) -> None:
    db = _db(tmp_dir, promo_days=3)
    assert guard.promo_days(db, AS_OF) == 3
    assert guard.promo_days(db, AS_OF, lookback=2) == 2


def test_promo_days_ignores_stale_promo(tmp_dir: Path) -> None:
    """促销在 30 天前结束：10 天窗口里应该一天都没有。"""
    db = _db(tmp_dir, promo_days=9, recent=False)
    assert guard.promo_days(db, AS_OF) == 0
    assert guard.promo_days(db, AS_OF, lookback=40) == 9


def test_r7_without_promo_is_rejected(tmp_dir: Path) -> None:
    db = _db(tmp_dir, promo_days=0)
    reason = guard.check(_card("R7", dim="style", value="甜美"), db_path=db, as_of=AS_OF)
    assert reason is not None and "促销" in reason


def test_r7_with_stale_promo_is_rejected(tmp_dir: Path) -> None:
    """618 结束半个月后不能再报「大促后透支」——这正是 7 月 9 张 R7 全错的根因。"""
    db = _db(tmp_dir, promo_days=9, recent=False)
    reason = guard.check(_card("R7", dim="style", value="甜美"), db_path=db, as_of=AS_OF)
    assert reason is not None and "促销" in reason


def test_r7_with_promo_passes(tmp_dir: Path) -> None:
    db = _db(tmp_dir, promo_days=5)
    assert guard.check(_card("R7", dim="style", value="甜美"), db_path=db, as_of=AS_OF) is None


def test_r6_thin_sample_is_rejected(tmp_dir: Path) -> None:
    db = _db(tmp_dir, promo_days=0, reviews=5)
    reason = guard.check(_card("R6"), db_path=db, as_of=AS_OF)
    assert reason is not None and "样本太少" in reason


def test_r6_enough_reviews_passes(tmp_dir: Path) -> None:
    db = _db(tmp_dir, promo_days=0, reviews=40)
    assert guard.check(_card("R6"), db_path=db, as_of=AS_OF) is None


def test_r8_creative_shaped_drop_is_rejected(tmp_dir: Path) -> None:
    """曝光跌 10%、点击率跌 9% → 素材问题，不该说成流量下滑。"""
    db = _db(tmp_dir, promo_days=0)
    card = _card("R8", evidence=[_ev("impressions", -0.10), _ev("ctr", -0.09)])
    reason = guard.check(card, db_path=db, as_of=AS_OF)
    assert reason is not None and "曝光" in reason


def test_r8_traffic_shaped_drop_passes(tmp_dir: Path) -> None:
    """曝光跌 40%、点击率只跌 5% → 确实是流量问题。"""
    db = _db(tmp_dir, promo_days=0)
    card = _card("R8", evidence=[_ev("impressions", -0.40), _ev("ctr", -0.05)])
    assert guard.check(card, db_path=db, as_of=AS_OF) is None


def test_apply_reports_counts_and_reasons(tmp_dir: Path) -> None:
    db = _db(tmp_dir, promo_days=0, reviews=5)
    cards = [
        _card("R7", dim="style", value="甜美"),
        _card("R6"),
        _card("R3", evidence=[_ev("stockout_rate", 0.55)]),
    ]
    kept, dropped, meta = guard.apply(cards, db_path=db, as_of=AS_OF)
    assert [c["code"] for c in kept] == ["R3"]
    assert {d["code"] for d in dropped} == {"R7", "R6"}
    assert all(d["reason"] for d in dropped)
    assert meta["dropped"] == 2
    assert meta["by_code"] == {"R7": 1, "R6": 1}
    assert meta["rules"]["R8_traffic_ratio"] == 2.0


def test_r8_without_ctr_evidence_passes(tmp_dir: Path) -> None:
    """只有曝光证据时不能凭空判成素材问题。"""
    db = _db(tmp_dir, promo_days=0)
    card = _card("R8", evidence=[_ev("impressions", -0.30)])
    assert guard.check(card, db_path=db, as_of=AS_OF) is None


def test_r5_without_roi_is_rejected(tmp_dir: Path) -> None:
    """花费涨、点击贵，不等于投放 ROI 恶化——回测里 23 张 R5 误判卡全是这一类。"""
    db = _db(tmp_dir, promo_days=0)
    card = _card("R5", evidence=[_ev("ad_spend", 0.30), _ev("cpc", 0.22)])
    reason = guard.check(card, db_path=db, as_of=AS_OF)
    assert reason is not None and "roi" in reason


def test_r5_with_roi_drop_passes(tmp_dir: Path) -> None:
    db = _db(tmp_dir, promo_days=0)
    card = _card("R5", evidence=[_ev("roi", -0.27), _ev("ad_spend", 0.30)])
    assert guard.check(card, db_path=db, as_of=AS_OF) is None


def test_r2_without_ctr_is_rejected(tmp_dir: Path) -> None:
    """没有点击率证据就把下滑归因到素材，等于把流量问题当素材问题。"""
    db = _db(tmp_dir, promo_days=0)
    card = _card("R2", evidence=[_ev("impressions", -0.30)])
    reason = guard.check(card, db_path=db, as_of=AS_OF)
    assert reason is not None and "点击率" in reason


def test_other_codes_untouched(tmp_dir: Path) -> None:
    db = _db(tmp_dir, promo_days=0, reviews=0)
    evidence = {
        "R2": [_ev("ctr", -0.18)],
        "R3": [_ev("stockout_rate", 0.55)],
        "R4": [_ev("return_rate", 0.20)],
        "R5": [_ev("roi", -0.20)],
        "R9": [],
        "R10": [],
    }
    for code, rows in evidence.items():
        assert guard.check(_card(code, evidence=rows), db_path=db, as_of=AS_OF) is None


def test_confidence_floor_rejects_weak_card(tmp_dir: Path) -> None:
    db = _db(tmp_dir, promo_days=0)
    card = _card("R5", evidence=[_ev("roi", -0.4)])
    card["confidence"] = 0.30
    reason = guard.check(card, db_path=db, as_of=AS_OF)
    assert reason is not None and "门槛" in reason


def test_confidence_floor_allows_strong_card(tmp_dir: Path) -> None:
    db = _db(tmp_dir, promo_days=0)
    card = _card("R5", evidence=[_ev("roi", -0.4)])
    card["confidence"] = 0.62
    assert guard.check(card, db_path=db, as_of=AS_OF) is None


def test_confidence_floor_is_lower_for_r4(tmp_dir: Path) -> None:
    """R4 的主证据是低频退货事件，置信度整体偏低，门槛单独给到 0.45。

    0.45 是 171 天回测的第二轮网格结果：0.40 → 0.45 砍掉 4 张误判、精度
    51%→54%，检出不变；再抬到 0.50 会丢掉 R4 事件本身（检出 7→6）。
    """
    db = _db(tmp_dir, promo_days=0)
    card = _card("R4", evidence=[_ev("return_rate", 0.20)])
    card["confidence"] = 0.46
    assert guard.check(card, db_path=db, as_of=AS_OF) is None
    card["confidence"] = 0.44
    assert guard.check(card, db_path=db, as_of=AS_OF) is not None
