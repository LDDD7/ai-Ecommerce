"""诊断反馈（对/错/说不清）、准确率汇总与每日巡检摘要的测试。"""

from __future__ import annotations

import uuid
from datetime import date
from pathlib import Path

import pytest

from app.diagnose import digest, feedback

WORK = Path(__file__).resolve().parents[1] / ".tmp" / "feedback_tests"
AS_OF = date(2026, 11, 17)


@pytest.fixture()
def db(tmp_dir: Path) -> Path:
    return tmp_dir / "store.db"


@pytest.fixture()
def tmp_dir() -> Path:
    path = WORK / uuid.uuid4().hex
    path.mkdir(parents=True, exist_ok=True)
    return path


def test_wording_three_tiers() -> None:
    assert feedback.wording(0.90)["tier"] == "firm"
    assert feedback.wording(0.60)["tier"] == "lean"
    assert feedback.wording(0.40)["tier"] == "lead"
    assert feedback.wording(None)["tier"] == "lead"
    assert feedback.wording(0.75)["label"] == "确定"


def test_record_and_summary(db: Path) -> None:
    feedback.record(db, card_key="R3|sku_id|SKU0001", as_of=AS_OF, verdict="correct", actor="店长")
    feedback.record(db, card_key="R7|style|甜美", as_of=AS_OF, verdict="wrong", note="那次是竞品")
    result = feedback.summary(db, as_of=AS_OF)
    assert result["total"] == 2
    assert result["counts"] == {"correct": 1, "wrong": 1, "unclear": 0}
    assert result["accuracy"] == 0.5
    assert result["by_code"]["R3"]["accuracy"] == 1.0
    assert result["by_code"]["R7"]["accuracy"] == 0.0
    assert result["recent"][0]["card_key"]


def test_same_day_overwrites(db: Path) -> None:
    feedback.record(db, card_key="R3|sku_id|SKU0001", as_of=AS_OF, verdict="wrong")
    feedback.record(db, card_key="R3|sku_id|SKU0001", as_of=AS_OF, verdict="correct")
    result = feedback.summary(db, as_of=AS_OF)
    assert result["total"] == 1
    assert result["counts"]["correct"] == 1


def test_unclear_excluded_from_accuracy(db: Path) -> None:
    feedback.record(db, card_key="R2|sku_id|SKU0002", as_of=AS_OF, verdict="unclear")
    result = feedback.summary(db, as_of=AS_OF)
    assert result["total"] == 1
    assert result["accuracy"] is None
    assert result["counts"]["unclear"] == 1


def test_window_excludes_old_feedback(db: Path) -> None:
    feedback.record(db, card_key="R3|sku_id|SKU0001", as_of=date(2026, 9, 1), verdict="correct")
    feedback.record(db, card_key="R3|sku_id|SKU0001", as_of=AS_OF, verdict="wrong")
    result = feedback.summary(db, days=30, as_of=AS_OF)
    assert result["total"] == 1
    assert result["counts"]["wrong"] == 1


def test_bad_verdict_and_missing_key(db: Path) -> None:
    with pytest.raises(ValueError):
        feedback.record(db, card_key="R3|x|y", as_of=AS_OF, verdict="maybe")
    with pytest.raises(ValueError):
        feedback.record(db, card_key="", as_of=AS_OF, verdict="correct")


def test_attach_adds_key_and_wording() -> None:
    cards = [{"code": "R3", "confidence": 0.9, "scope": {"dim": "sku_id", "dim_value": "SKU1"}}]
    out = feedback.attach(cards)
    assert out[0]["card_key"] == "R3|sku_id|SKU1"
    assert out[0]["wording"]["label"] == "确定"


def test_digest_text_and_new_flags(db: Path, tmp_dir: Path) -> None:
    from app.diagnose import guard

    guard.ensure_schema(db)
    with guard._conn(db) as conn:  # noqa: SLF001 - 测试里直接造两张历史卡
        conn.execute(
            "INSERT INTO diagnosis_seen (card_key, code, dim, value, last_as_of) VALUES (?,?,?,?,?)",
            ("R3|sku_id|SKU0001", "R3", "sku_id", "SKU0001", "2026-11-16"),
        )
    cards = [
        {"card_key": "R3|sku_id|SKU0001", "code": "R3", "title": "热销断货", "confidence": 0.9,
         "scope": {"dim": "sku_id", "dim_value": "SKU0001"}, "gmv_impact": -5000,
         "wording": feedback.wording(0.9)},
        {"card_key": "R7|style|甜美", "code": "R7", "title": "大促后透支", "confidence": 0.6,
         "scope": {"dim": "style", "dim_value": "甜美"}, "gmv_impact": -3000,
         "wording": feedback.wording(0.6)},
    ]
    out = digest.build(db, as_of=AS_OF, cards=cards)
    assert out["counts"] == {"total": 2, "new": 1, "firm": 1}
    assert out["items"][0]["card_key"] == "R3|sku_id|SKU0001"  # 按影响金额排序
    assert out["items"][0]["is_new"] is False
    assert out["items"][1]["is_new"] is True
    assert "2 个问题" in out["text"]
    assert "1 个是新的" in out["text"]
    assert "[持续]" in out["text"] and "[新]" in out["text"]


def test_digest_without_cards(db: Path) -> None:
    out = digest.build(db, as_of=AS_OF, cards=[])
    assert out["counts"]["total"] == 0
    assert "没有值得报的问题" in out["text"]


def test_digest_truncates_long_lists(db: Path) -> None:
    cards = [
        {"card_key": f"R3|sku_id|SKU{i:04d}", "code": "R3", "title": "热销断货",
         "confidence": 0.9, "scope": {"dim": "sku_id", "dim_value": f"SKU{i:04d}"},
         "gmv_impact": -100 * (i + 1), "wording": feedback.wording(0.9)}
        for i in range(9)
    ]
    out = digest.build(db, as_of=AS_OF, cards=cards)
    assert "另有 3 个问题" in out["text"]
