"""Studio P0：六张表、最小读写、三个跨域口、骨架路由。

P0 只验证「结构对、隔离对、该报 501 的真的报 501」，不验证任何生成能力。
"""

from __future__ import annotations

import asyncio
import sqlite3
import uuid
from pathlib import Path

import httpx
import pytest

from app.core.config import get_settings
from app.main import create_app
from app.studio import ports, schema, store

DB = Path(__file__).resolve().parents[1] / ".tmp" / "studio_tests"


@pytest.fixture()
def studio_db() -> Path:
    DB.mkdir(parents=True, exist_ok=True)
    path = DB / f"{uuid.uuid4().hex[:8]}.db"
    schema.ensure_schema(path)
    return path


@pytest.fixture()
def api(studio_db: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DB_PATH", str(studio_db))
    get_settings.cache_clear()
    return create_app()


def _call(app, method: str, url: str, **kwargs):
    """每次调用新开一个客户端：ASGITransport 的 client 一旦退出就不能再用。"""

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, url, **kwargs)

    return asyncio.run(run())


def test_ensure_schema_creates_six_tables(studio_db: Path) -> None:
    conn = sqlite3.connect(str(studio_db))
    try:
        names = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND (name LIKE 'studio_%' OR name LIKE 'kb_%')"
            )
        }
    finally:
        conn.close()
    assert names == set(schema.TABLES)
    # 幂等：再调一次不报错、不多表
    assert schema.ensure_schema(studio_db) == sorted(schema.TABLES)


def test_brief_roundtrip_and_status(studio_db: Path) -> None:
    brief = store.create_brief(
        studio_db,
        sku_id="SKU0292",
        goal="主图加尺码表，文字压到 20% 以内",
        channel="主图",
        style="通勤",
        constraints={"max_text_coverage": 0.2},
        created_by="小王",
    )
    assert brief["status"] == "draft"
    assert brief["constraints"] == {"max_text_coverage": 0.2}
    assert brief["created_by"] == "小王"

    same = store.get_brief(studio_db, brief["brief_id"])
    assert same["goal"].startswith("主图加尺码表")

    listed = store.list_briefs(studio_db)
    assert [b["brief_id"] for b in listed] == [brief["brief_id"]]

    moved = store.set_brief_status(studio_db, brief["brief_id"], "planned")
    assert moved["status"] == "planned"

    with pytest.raises(ValueError):
        store.set_brief_status(studio_db, brief["brief_id"], "乱写")
    with pytest.raises(LookupError):
        store.set_brief_status(studio_db, "brf_none", "planned")
    with pytest.raises(LookupError):
        store.get_brief(studio_db, "brf_none")


def test_asset_review_and_usable(studio_db: Path) -> None:
    brief = store.create_brief(studio_db, sku_id="SKU0001", goal="换一张更干净的主图")
    asset = store.add_asset(
        studio_db,
        brief_id=brief["brief_id"],
        kind="image",
        path="data/studio/SKU0001/v1.png",
        prompt="白底、完整人物、左侧 15% 文字",
        model="local",
        meta={"seed": 7},
    )
    assert asset["meta"] == {"seed": 7}
    assert [a["asset_id"] for a in store.list_assets(studio_db, brief["brief_id"])] == [asset["asset_id"]]

    review = store.add_review(
        studio_db,
        asset_id=asset["asset_id"],
        verdict="pass",
        score=0.91,
        issues=[],
        reviewer="质检",
    )
    assert review["verdict"] == "pass"
    assert store.list_reviews(studio_db, asset["asset_id"])[0]["score"] == 0.91

    with pytest.raises(ValueError):
        store.add_asset(studio_db, brief_id=brief["brief_id"], kind="video")
    with pytest.raises(ValueError):
        store.add_review(studio_db, asset_id=asset["asset_id"], verdict="maybe")


def test_asset_requires_existing_brief(studio_db: Path) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        store.add_asset(studio_db, brief_id="brf_missing", kind="image")


def test_kb_doc_dedupes_by_sha(studio_db: Path) -> None:
    first = store.add_kb_doc(
        studio_db, title="尺码对照表", source_type="md", sha256="a" * 64, size_bytes=120
    )
    again = store.add_kb_doc(
        studio_db, title="尺码对照表（重复上传）", source_type="md", sha256="a" * 64, size_bytes=999
    )
    assert again["doc_id"] == first["doc_id"]
    assert again["size_bytes"] == 120
    assert len(store.list_kb_docs(studio_db)) == 1

    with pytest.raises(ValueError):
        store.add_kb_doc(studio_db, title="x", source_type="exe", sha256="b" * 64)


def test_ports_request_creative_validates_and_returns_ready(studio_db: Path) -> None:
    out = ports.request_creative(
        {"sku_id": "SKU0292", "goal": "补尺码表"}, db_path=studio_db, actor="分析域"
    )
    assert out["status"] == "draft"
    assert out["ready"]["brief"] is True
    assert out["ready"]["image"] is True  # P1 起生图已就绪（P0 时这里是 False）
    assert store.get_brief(studio_db, out["brief_id"])["created_by"] == "分析域"

    with pytest.raises(ValueError):
        ports.request_creative({"goal": "没有 sku"}, db_path=studio_db)
    with pytest.raises(ValueError):
        ports.request_creative({"sku_id": "SKU0001"}, db_path=studio_db)


def test_ports_creative_result_and_unavailable_qa(studio_db: Path) -> None:
    brief = store.create_brief(studio_db, sku_id="SKU0001", goal="换图")
    asset = store.add_asset(studio_db, brief_id=brief["brief_id"], path="")
    result = ports.creative_result(asset["asset_id"], db_path=studio_db)
    assert result["usable"] is False  # 没有图、没有质检

    store.add_asset  # 保持导入被使用
    with pytest.raises(LookupError):
        ports.creative_result("ast_missing", db_path=studio_db)

    qa = ports.answer_with_evidence("断货了怎么办", evidence_ids=["ev_1"], db_path=studio_db)
    # P3 起知识库真的会检索：库是空的，所以诚实地说「没找到」，并把证据编号带回去。
    assert qa["status"] == "not_found"
    assert qa["answer"]
    assert qa["evidence_ids"] == ["ev_1"]
    assert qa["citations"] == []
    assert ports.answer_with_evidence("", db_path=studio_db)["status"] == "empty"


def test_api_health_and_brief_flow(api) -> None:
    health = _call(api, "GET", "/api/studio/health")
    assert health.status_code == 200
    body = health.json()
    assert body["phase"] == "P3"
    assert body["ready"]["brief"] is True
    assert set(body["counts"]) == set(schema.TABLES)

    created = _call(
        api,
        "POST",
        "/api/studio/briefs",
        json={"sku_id": "SKU0292", "goal": "补尺码表 + 压文字", "channel": "主图"},
    )
    assert created.status_code == 201
    brief_id = created.json()["brief_id"]

    listed = _call(api, "GET", "/api/studio/briefs")
    assert listed.status_code == 200
    assert listed.json()["count"] == 1

    detail = _call(api, "GET", f"/api/studio/briefs/{brief_id}")
    assert detail.status_code == 200
    assert detail.json()["sku_id"] == "SKU0292"

    missing = _call(api, "GET", "/api/studio/briefs/brf_none")
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "brief_not_found"


def test_api_not_ready_endpoints_are_honest(api) -> None:
    created = _call(api, "POST", "/api/studio/briefs", json={"sku_id": "SKU0001", "goal": "换图"})
    brief_id = created.json()["brief_id"]

    # P1 起 `/generate` 已通（等价 `/run`），不再是 501；只验证它真的产出了素材。
    gen = _call(api, "POST", f"/api/studio/briefs/{brief_id}/generate")
    assert gen.status_code == 200, gen.text
    assert gen.json()["asset"]["kind"] == "image"

    # P3 起问答已通：空知识库应回 not_found，而不是 501。
    ask = _call(api, "POST", "/api/studio/kb/ask", json={"question": "尺码怎么选"})
    assert ask.status_code == 200
    assert ask.json()["status"] == "not_found"

    asset = _call(api, "GET", "/api/studio/assets/ast_none")
    assert asset.status_code == 404


def test_api_rejects_bad_brief(api) -> None:
    bad_sku = _call(api, "POST", "/api/studio/briefs", json={"sku_id": "0292", "goal": "补图"})
    assert bad_sku.status_code == 400

    extra = _call(
        api,
        "POST",
        "/api/studio/briefs",
        json={"sku_id": "SKU0001", "goal": "换图", "unknown_field": 1},
    )
    assert extra.status_code == 400
