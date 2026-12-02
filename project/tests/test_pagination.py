"""列表分页契约：动作 / 效果 / 上架草稿 / 知识库。

背景（M3）：50 人日常使用时，执行台、链路、上架草稿、知识库的列表都会超过一屏。
统一口径是 `limit + offset`，响应里带 `total` 与 `has_more`，前端只按这两个字段决定「还有没有下一页」。

隔离约定：`db_path` 是 session 级小库；每个用例写入自己前缀的数据，结束时按前缀清理。
"""

from __future__ import annotations

import sqlite3
import uuid

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings


@pytest.fixture()
def api(db_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(db_path))
    get_settings.cache_clear()
    from app.main import app

    client = TestClient(app)
    yield {"http": client, "db": db_path, "prefix": f"zz_{uuid.uuid4().hex[:8]}"}
    get_settings.cache_clear()


def _seed_actions(db_path, prefix: str, n: int = 5) -> list[str]:
    ids = []
    conn = sqlite3.connect(str(db_path))
    try:
        for i in range(n):
            aid = f"{prefix}_act_{i}"
            ids.append(aid)
            conn.execute(
                "INSERT INTO action_log (action_id, trace_id, store_id, type, sku_id, payload_json,"
                " risk_level, status, idempotency_key, approver, executed_at, rollback_of, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    aid,
                    "tr_page_test",
                    "store_001",
                    "adjust_price",
                    "SKU0001",
                    '{"params": {"new_price": 199.0}, "baseline": {"price": 219.0}}',
                    0,
                    "drafted",
                    f"idem_{aid}",
                    None,
                    None,
                    None,
                    f"2026-12-01T09:0{i}:00+08:00",
                ),
            )
        conn.commit()
    finally:
        conn.close()
    return ids


def _cleanup(db_path, prefix: str) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("DELETE FROM action_log WHERE action_id LIKE ?", (f"{prefix}%",))
        for table, column in (
            ("action_effect", "action_id"),
            ("studio_listing", "listing_id"),
            ("kb_doc", "doc_id"),
        ):
            try:
                conn.execute(f"DELETE FROM {table} WHERE {column} LIKE ?", (f"{prefix}%",))
            except sqlite3.OperationalError:
                pass
        conn.commit()
    finally:
        conn.close()


def test_actions_pagination(api) -> None:
    ids = _seed_actions(api["db"], api["prefix"], n=5)
    try:
        page1 = api["http"].get("/api/actions", params={"limit": 2, "offset": 0}).json()
        page2 = api["http"].get("/api/actions", params={"limit": 2, "offset": 2}).json()
        assert page1["limit"] == 2 and page1["offset"] == 0
        assert len(page1["items"]) == 2
        assert page1["has_more"] is True
        assert {i["action_id"] for i in page1["items"]} & {i["action_id"] for i in page2["items"]} == set()
        # 最后一页 has_more 为 False
        last = api["http"].get("/api/actions", params={"limit": 50, "offset": 0}).json()
        assert last["has_more"] is False
        assert {i["action_id"] for i in last["items"]} >= set(ids)
    finally:
        _cleanup(api["db"], api["prefix"])


def test_effects_pagination(api) -> None:
    from app.actions import effect as effect_mod

    ids = _seed_actions(api["db"], api["prefix"], n=3)
    effect_mod.ensure_schema(api["db"])
    conn = sqlite3.connect(str(api["db"]))
    try:
        for i, aid in enumerate(ids):
            conn.execute(
                "INSERT INTO action_effect (action_id, computed_at, day, metric, verdict, delta, windows_json)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (aid, f"2026-12-01T10:0{i}:00+08:00", "2026-11-20", "cvr", "pending", None, "{}"),
            )
        conn.commit()
    finally:
        conn.close()
    try:
        body = api["http"].get("/api/effects", params={"limit": 2, "offset": 0}).json()
        assert body["has_more"] is True
        assert len(body["items"]) <= 2
        assert body["total"] >= 3
    finally:
        _cleanup(api["db"], api["prefix"])


def test_kb_docs_pagination(api) -> None:
    from app.studio import store as studio_store

    studio_store.ensure_schema(api["db"])
    conn = sqlite3.connect(str(api["db"]))
    try:
        for i in range(3):
            doc = f"{api['prefix']}_doc_{i}"
            conn.execute(
                "INSERT INTO kb_doc (doc_id, title, source_type, source_ref, sha256, size_bytes,"
                " status, meta_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (doc, f"资料 {i}", "md", "x.md", f"sha_{api['prefix']}_{i}", 10, "ready", "{}",
                 f"2026-12-01T09:0{i}:00+08:00"),
            )
        conn.commit()
    finally:
        conn.close()
    try:
        body = api["http"].get("/api/studio/kb/docs", params={"limit": 2, "offset": 0}).json()
        assert body["limit"] if "limit" in body else True
        assert len(body["items"]) == 2
        assert body["has_more"] is True
        assert body["total"] >= 3
    finally:
        _cleanup(api["db"], api["prefix"])
