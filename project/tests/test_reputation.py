"""口碑观察（R6 降级版）的测试。

口径强调：这是「观察」不是「诊断」——
- 样本不足（近 14 天 <8 条）绝不出现；
- 输出带固定的免责声明；
- 不返回根因、不写诊断卡。
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.diagnose import reputation

WORK = Path(__file__).resolve().parents[1] / ".tmp" / "reputation_tests"


def _make_db() -> Path:
    WORK.mkdir(parents=True, exist_ok=True)
    path = WORK / f"{uuid.uuid4().hex[:8]}.db"
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE dim_sku (sku_id TEXT PRIMARY KEY, title TEXT, category_l1 TEXT,"
            " category_l2 TEXT, style TEXT)"
        )
        conn.execute(
            "CREATE TABLE fact_reviews (review_id TEXT PRIMARY KEY, dt TEXT, sku_id TEXT,"
            " rating INTEGER, size_fit TEXT, text_tag TEXT, has_image INTEGER)"
        )
        conn.execute("INSERT INTO dim_sku (sku_id, title) VALUES ('SKU0001', '一号')")
        conn.execute("INSERT INTO dim_sku (sku_id, title) VALUES ('SKU0002', '二号')")
        conn.commit()
    finally:
        conn.close()
    return path


@pytest.fixture()
def rep_db() -> Path:
    path = _make_db()
    yield path
    for suffix in ("", "-wal", "-shm"):
        try:
            (WORK / (path.name + suffix)).unlink()
        except FileNotFoundError:
            pass


def _add_reviews(path: Path, sku: str, start: str, days: int, rating: int) -> None:
    conn = sqlite3.connect(path)
    d0 = date.fromisoformat(start)
    try:
        for i in range(days):
            conn.execute(
                "INSERT INTO fact_reviews VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    f"RV{uuid.uuid4().hex[:10]}",
                    (d0 + timedelta(days=i)).isoformat(),
                    sku,
                    rating,
                    "合适",
                    "质量",
                    0,
                ),
            )
        conn.commit()
    finally:
        conn.close()


def test_drop_is_reported(rep_db: Path) -> None:
    # 基线：07-01~08-14 每天 1 条 4 分；近 14 天 SKU0002 换成 8 条 2 分
    _add_reviews(rep_db, "SKU0001", "2026-07-01", 45, 4)
    _add_reviews(rep_db, "SKU0002", "2026-07-01", 45, 4)
    _add_reviews(rep_db, "SKU0002", "2026-08-15", 8, 2)

    out = reputation.observe(rep_db, as_of="2026-08-28")
    ids = [item["sku_id"] for item in out["items"]]
    assert "SKU0002" in ids
    item = next(i for i in out["items"] if i["sku_id"] == "SKU0002")
    assert item["drop"] >= 1.0
    assert "均分" in item["text"]
    assert out["disclaimer"]


def test_small_sample_is_ignored(rep_db: Path) -> None:
    _add_reviews(rep_db, "SKU0001", "2026-07-01", 45, 4)
    _add_reviews(rep_db, "SKU0001", "2026-08-15", 3, 1)  # 只有 3 条差评

    out = reputation.observe(rep_db, as_of="2026-08-28")
    assert out["items"] == []
    assert out["count"] == 0


def test_sorted_by_drop(rep_db: Path) -> None:
    _add_reviews(rep_db, "SKU0001", "2026-07-01", 45, 4)
    _add_reviews(rep_db, "SKU0002", "2026-07-01", 45, 4)
    _add_reviews(rep_db, "SKU0001", "2026-08-15", 8, 3)
    _add_reviews(rep_db, "SKU0002", "2026-08-15", 8, 1)

    items = reputation.observe(rep_db, as_of="2026-08-28")["items"]
    assert [i["sku_id"] for i in items][:2] == ["SKU0002", "SKU0001"]


def test_invalid_window(rep_db: Path) -> None:
    with pytest.raises(ValueError):
        reputation.observe(rep_db, as_of="2026-08-28", window_days=3)
    with pytest.raises(ValueError):
        reputation.observe(rep_db, as_of="2026-08-28", baseline_days=5)


def test_http_endpoint(rep_db: Path, monkeypatch) -> None:
    _add_reviews(rep_db, "SKU0001", "2026-07-01", 45, 4)
    monkeypatch.setenv("DB_PATH", str(rep_db))
    get_settings.cache_clear()
    from app.main import app

    client = TestClient(app)
    body = client.get("/api/diagnose/reputation", params={"as_of": "2026-08-28"}).json()
    assert body["as_of"] == "2026-08-28"
    assert body["window_days"] == 14
    assert "disclaimer" in body
    bad = client.get(
        "/api/diagnose/reputation", params={"as_of": "2026-08-28", "window_days": 3}
    )
    assert bad.status_code == 400
    get_settings.cache_clear()
