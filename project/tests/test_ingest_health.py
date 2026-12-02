"""数据体检（`/api/ingest/health`）：覆盖、断档、新鲜度、指标与根因可用性。

原则：测试只碰库的副本，不动 session 级测试库。
注意：本机 `%TEMP%` 不可用（见 docs/tech-compat.md），所以不用 `tmp_path`。
"""

from __future__ import annotations

import shutil
import sqlite3
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.ingest import health as health_mod
from app.promo import store as promo_store

WORK = Path(__file__).resolve().parents[1] / ".tmp" / "health_tests"


@pytest.fixture()
def copy_db(db_path: Path):
    WORK.mkdir(parents=True, exist_ok=True)
    root = WORK / uuid.uuid4().hex[:8]
    root.mkdir(parents=True)
    target = root / "store.db"
    shutil.copy2(db_path, target)
    try:
        yield target
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _exec(db: Path, sql: str, params: tuple = ()) -> None:
    with sqlite3.connect(db) as conn:
        conn.execute(sql, params)
        conn.commit()


def test_health_shape_and_grade(db_path: Path):
    result = health_mod.health(db_path)

    assert [d["key"] for d in result["datasets"]] == [
        "orders",
        "traffic",
        "refunds",
        "products",
        "reviews",
        "inventory",
        "ads",
    ]
    assert 0 <= result["score"] <= 100
    assert result["grade"] in {"A", "B", "C", "D"}
    assert result["metrics"]["total"] == 24 == len(result["metrics"]["ready"]) + len(
        result["metrics"]["missing"]
    )
    assert len(result["root_causes"]) == 10
    assert result["notes"]
    # 退货/评价可能带未来日期的单据，新鲜度不该出现负数
    assert all(d["stale_days"] is None or d["stale_days"] >= 0 for d in result["datasets"])


def test_datasets_carry_span_and_metrics(db_path: Path):
    result = health_mod.health(db_path)
    orders = next(d for d in result["datasets"] if d["key"] == "orders")

    assert orders["rows"] > 0
    assert orders["span"]["days"] >= 25
    assert orders["status"] in {"ok", "warn"}
    assert "gmv" in orders["metrics"]


def test_missing_dataset_blocks_metrics_and_root_causes(copy_db: Path):
    _exec(copy_db, "DROP TABLE fact_ads")
    result = health_mod.health(copy_db)

    ads = next(d for d in result["datasets"] if d["key"] == "ads")
    assert ads["status"] == "empty"
    assert ads["rows"] == 0
    assert "ad_spend" in result["metrics"]["missing"]

    r5 = next(c for c in result["root_causes"] if c["code"] == "R5")
    assert r5["ready"] is False
    assert "roi" in r5["missing"]
    assert any("投放" in note for note in result["notes"])


def test_gap_detection_marks_warn_and_lowers_score(copy_db: Path, db_path: Path):
    baseline = health_mod.health(db_path)["score"]
    row = sqlite3.connect(copy_db).execute("select max(dt) from fact_orders").fetchone()[0]
    end = date.fromisoformat(row)
    start = end - timedelta(days=12)
    stop = end - timedelta(days=9)
    with sqlite3.connect(copy_db) as conn:
        conn.execute(
            "delete from fact_orders where dt between ? and ?",
            (start.isoformat(), stop.isoformat()),
        )
        conn.commit()

    result = health_mod.health(copy_db)
    orders = next(d for d in result["datasets"] if d["key"] == "orders")

    assert orders["gap_days"] >= 4
    assert orders["status"] == "warn"
    assert any("天没有数据" in p for p in orders["problems"])
    assert result["score"] < baseline


def test_stale_data_warns(copy_db: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(health_mod, "STALE_DAYS", 1)
    result = health_mod.health(copy_db)

    flagged = [d for d in result["datasets"] if d["stale_days"] is not None and d["stale_days"] > 1]
    assert flagged
    assert any("最新数据停在" in p for d in flagged for p in d["problems"])
    assert any("天没更新" in note for note in result["notes"])


def test_thin_dataset_warns(copy_db: Path):
    with sqlite3.connect(copy_db) as conn:
        conn.execute("delete from fact_orders where rowid not in (select rowid from fact_orders limit 5)")
        conn.commit()

    result = health_mod.health(copy_db)
    orders = next(d for d in result["datasets"] if d["key"] == "orders")

    assert orders["status"] == "warn"
    assert any("样本太薄" in p for p in orders["problems"])


def test_r7_needs_promo_calendar(copy_db: Path):
    promo_store.ensure_schema(copy_db)
    promo_store.create_period(
        copy_db, name="双 11", kind="campaign", start_dt="2026-11-01", end_dt="2026-11-12"
    )
    with_calendar = health_mod.health(copy_db)
    r7 = next(c for c in with_calendar["root_causes"] if c["code"] == "R7")
    assert with_calendar["promo_days"] > 0
    assert r7["ready"] is True

    with sqlite3.connect(copy_db) as conn:
        conn.execute("delete from promo_calendar")
        conn.execute("update dim_date set is_promo = 0, promo_name = null")
        conn.commit()
    without = health_mod.health(copy_db)
    r7_off = next(c for c in without["root_causes"] if c["code"] == "R7")
    assert without["promo_days"] == 0
    assert r7_off["ready"] is False
    assert "促销日历" in r7_off["missing"]


def test_health_missing_db_raises():
    WORK.mkdir(parents=True, exist_ok=True)
    missing = WORK / f"missing_{uuid.uuid4().hex[:6]}.db"
    with pytest.raises(FileNotFoundError):
        health_mod.health(missing)


def test_health_http_ok(db_path: Path):
    from app.main import app

    with TestClient(app) as client:
        response = client.get("/api/ingest/health")

    assert response.status_code == 200
    body = response.json()
    assert body["score"] >= 0
    assert len(body["datasets"]) == 7
    assert "root_causes" in body


def test_score_is_additive_and_bounded(copy_db: Path):
    full = health_mod.health(copy_db)
    _exec(copy_db, "DROP TABLE fact_reviews")
    after = health_mod.health(copy_db)

    assert after["score"] < full["score"]
    assert 0 <= after["score"] <= 100
