"""动作效果回看（M2）的契约测试。

覆盖四层：

- `_verdict()`：改善 10% 算有效、恶化 10% 算变差、中间算无明显变化、缺数算待观察；
- `evaluate()`：窗口就绪判断（前 7 天、后 3/7/14 天）、未执行/已回滚不参与；
- `compute()/cached()/summary()`：缓存落库、重复读取、汇总计数；
- HTTP：`GET /api/actions/{id}/effect`、`GET /api/effects`、`POST /api/effects/refresh`。

隔离约定：`db_path` 是 session 级小库（20 SKU / 30 天 / 到 2026-11-18），
每个用例插入自己前缀的动作行，结束时按前缀清理 `action_log` 与 `action_effect`。
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.actions import effect as effect_store
from app.core.config import get_settings

DONE_DAY = "2026-11-04"  # 到 11-18 正好走完 14 天窗口
LATE_DAY = "2026-11-18"  # 数据最后一天，任何窗口都走不完


def _insert(
    db_path,
    action_id: str,
    *,
    sku_id: str,
    executed_at: str | None,
    status: str = "executed",
    type_: str = "adjust_price",
) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO action_log (action_id, trace_id, store_id, type, sku_id, payload_json,"
            " risk_level, status, idempotency_key, approver, executed_at, rollback_of, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                action_id,
                "tr_effect_test",
                "store_001",
                type_,
                sku_id,
                "{}",
                0,
                status,
                f"idem_{action_id}",
                "测试",
                executed_at,
                None,
                executed_at or "2026-11-01T09:00:00+08:00",
            ),
        )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture()
def bench(db_path):
    prefix = f"zz_{uuid.uuid4().hex[:10]}"
    conn = sqlite3.connect(str(db_path))
    try:
        sku = conn.execute("SELECT sku_id FROM dim_sku ORDER BY sku_id LIMIT 1").fetchone()[0]
    finally:
        conn.close()
    yield {"db": db_path, "prefix": prefix, "sku": sku}
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("DELETE FROM action_log WHERE action_id LIKE ?", (f"{prefix}%",))
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='action_effect'"
        ).fetchone():
            conn.execute("DELETE FROM action_effect WHERE action_id LIKE ?", (f"{prefix}%",))
        conn.commit()
    finally:
        conn.close()


def _action(db_path, action_id: str):
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        return dict(conn.execute("SELECT * FROM action_log WHERE action_id=?", (action_id,)).fetchone())
    finally:
        conn.close()


# --------------------------------------------------------------------------- 纯函数


def test_verdict_mapping() -> None:
    assert effect_store._verdict(0.25, "cvr") == "effective"
    assert effect_store._verdict(-0.25, "cvr") == "worse"
    assert effect_store._verdict(0.02, "cvr") == "no_effect"
    assert effect_store._verdict(None, "cvr") == "pending"
    # 越低越好的指标，方向要反过来
    assert effect_store._verdict(-0.25, "stockout_rate") == "effective"
    assert effect_store._verdict(0.25, "stockout_rate") == "worse"


# --------------------------------------------------------------------------- 窗口


def test_windows_ready_and_pending(bench) -> None:
    done = f"{bench['prefix']}_done"
    late = f"{bench['prefix']}_late"
    _insert(bench["db"], done, sku_id=bench["sku"], executed_at=f"{DONE_DAY}T10:00:00+08:00")
    _insert(bench["db"], late, sku_id=bench["sku"], executed_at=f"{LATE_DAY}T10:00:00+08:00")

    result = effect_store.evaluate(bench["db"], _action(bench["db"], done))
    assert [w["days"] for w in result["windows"]] == [3, 7, 14]
    assert all(w["ready"] for w in result["windows"])
    assert result["verdict"] in {"effective", "no_effect", "worse"}
    # 基线与效果窗口的边界：前一天结束、后一天开始
    first = result["windows"][0]["window"]
    assert first["before"] == ["2026-10-28", "2026-11-03"]
    assert first["after"] == ["2026-11-05", "2026-11-07"]

    pending = effect_store.evaluate(bench["db"], _action(bench["db"], late))
    assert pending["verdict"] == "pending"
    assert all(not w["ready"] for w in pending["windows"])
    assert "还没走完 3 天窗口" in pending["note"]


def test_non_executed_action_is_pending(bench) -> None:
    action_id = f"{bench['prefix']}_draft"
    _insert(bench["db"], action_id, sku_id=bench["sku"], executed_at=None, status="drafted")
    result = effect_store.evaluate(bench["db"], _action(bench["db"], action_id))
    assert result["verdict"] == "pending"
    assert "drafted" in result["note"]


def test_unknown_action_raises(bench) -> None:
    with pytest.raises(effect_store.EffectError):
        effect_store.compute(bench["db"], "act_does_not_exist")


# --------------------------------------------------------------------------- 缓存


def test_compute_caches_and_summarises(bench) -> None:
    action_id = f"{bench['prefix']}_cache"
    _insert(bench["db"], action_id, sku_id=bench["sku"], executed_at=f"{DONE_DAY}T10:00:00+08:00")

    first = effect_store.compute(bench["db"], action_id)
    hit = effect_store.cached(bench["db"], action_id)
    assert hit is not None
    assert hit["verdict"] == first["verdict"]
    assert hit["computed_at"]

    listed = effect_store.summary(bench["db"], limit=200)
    ids = [item["action_id"] for item in listed["items"]]
    assert action_id in ids
    assert listed["counts"].get(first["verdict"], 0) >= 1


# --------------------------------------------------------------------------- HTTP


def test_effect_endpoints(bench, monkeypatch) -> None:
    action_id = f"{bench['prefix']}_http"
    _insert(bench["db"], action_id, sku_id=bench["sku"], executed_at=f"{DONE_DAY}T10:00:00+08:00")
    monkeypatch.setenv("DB_PATH", str(bench["db"]))
    get_settings.cache_clear()
    try:
        from app.main import app

        client = TestClient(app)
        one = client.get(f"/api/actions/{action_id}/effect")
        assert one.status_code == 200
        body = one.json()
        assert body["action_id"] == action_id
        assert len(body["windows"]) == 3

        again = client.get(f"/api/actions/{action_id}/effect?refresh=true")
        assert again.status_code == 200
        assert again.json()["verdict"] == body["verdict"]

        listed = client.get("/api/effects")
        assert listed.status_code == 200
        assert listed.json()["total"] >= 1

        refreshed = client.post("/api/effects/refresh")
        assert refreshed.status_code == 200
        assert refreshed.json()["computed"] >= 1

        missing = client.get("/api/actions/act_missing_effect/effect")
        assert missing.status_code == 404
    finally:
        get_settings.cache_clear()


def test_zero_baseline_still_has_direction(monkeypatch) -> None:
    """基准是 0（断货率本来为 0）时算不了百分比，但方向要能判：从 0 变成有 = 变差。"""
    # 基准窗口在 10 月（值为 0），效果窗口在 11 月（值为 0.5）
    monkeypatch.setattr(effect_store, "_value", lambda *a, **k: 0.0 if k["start"].month == 10 else 0.5)
    # _window 内部用同一个 _value，所以这里直接走窗口层
    window = effect_store._window(
        "unused",
        "stockout_rate",
        "SKU_X",
        day=date(2026, 11, 5),
        days=3,
        data_end=date(2026, 11, 18),
    )
    assert window["delta"] is None
    assert "基准是 0" in window["note"]
    assert window["verdict"] == "worse"


def test_effect_window_on_empty_stream_is_pending(bench) -> None:
    """SKU 在窗口内没有成交时，结论必须是「待观察」而不是「无效」。"""
    action_id = f"{bench['prefix']}_empty"
    _insert(
        bench["db"],
        action_id,
        sku_id="SKU_NOT_IN_DB",
        executed_at=f"{DONE_DAY}T10:00:00+08:00",
        type_="swap_creative",
    )
    result = effect_store.evaluate(bench["db"], _action(bench["db"], action_id))
    assert result["metric"] == "ctr"
    assert all(w["delta"] is None for w in result["windows"])
    assert result["verdict"] == "pending"
