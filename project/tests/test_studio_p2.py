"""Studio P2：文案（规则 + 可选模型）→ 合规检查 → 上架草稿 → CSV 导出。

同样全离线：模型用假客户端，图用本地 provider，断言的是「写出来的字」和「拦下来的理由」。
"""

from __future__ import annotations

import asyncio
import csv
import io
import sqlite3
import uuid
from pathlib import Path

import httpx
import pytest

from app.core.config import get_settings
from app.main import create_app
from app.studio import schema, service, store
from app.studio.agents import compliance as compliance_agent
from app.studio.agents import copy as copy_agent

DB = Path(__file__).resolve().parents[1] / ".tmp" / "studio_p2_tests"


def _seed_sku(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS dim_sku (
                sku_id TEXT PRIMARY KEY, title TEXT, category_l1 TEXT, category_l2 TEXT,
                price_tag REAL, cost REAL, launch_date TEXT, image_version TEXT,
                supplier TEXT, style TEXT, fabric TEXT, color TEXT, price_band TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO dim_sku
                (sku_id, title, category_l1, category_l2, price_tag, cost, style, fabric, color, price_band)
            VALUES ('SKU0001', '甜美收腰连衣裙', '女装', '连衣裙', 299.0, 96.0, '甜美', '雪纺', '雾霾蓝', '200-499')
            """
        )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture()
def studio_db() -> Path:
    DB.mkdir(parents=True, exist_ok=True)
    path = DB / f"{uuid.uuid4().hex[:8]}.db"
    schema.ensure_schema(path)
    _seed_sku(path)
    return path


@pytest.fixture()
def api(studio_db: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DB_PATH", str(studio_db))
    get_settings.cache_clear()
    return create_app()


def _call(app, method: str, url: str, **kwargs):
    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, url, **kwargs)

    return asyncio.run(run())


def _brief(db: Path, **kwargs) -> dict:
    payload = {
        "sku_id": "SKU0001",
        "goal": "换一张主图，把尺码表和文字都改掉",
        "constraints": {"must_fix": ["NO_SIZE_CHART", "TEXT_HEAVY"]},
    }
    payload.update(kwargs)
    return store.create_brief(db, **payload)


def _with_image(db: Path, brief_id: str) -> dict:
    return service.run_brief(db, brief_id)


class FakeLLM:
    def __init__(self, payload: dict | None = None, exc: Exception | None = None) -> None:
        self.payload = payload or {}
        self.exc = exc
        self.calls = 0

    def chat_json(self, messages, **kwargs):
        self.calls += 1
        if self.exc:
            raise self.exc
        return dict(self.payload)


# ---------------------------------------------------------------- 文案


def test_rules_copy_is_complete(studio_db: Path) -> None:
    brief = _brief(studio_db)
    sku = copy_agent.load_sku(studio_db, "SKU0001")
    draft = copy_agent.draft_copy(brief, sku, must_fix=("NO_SIZE_CHART", "TEXT_HEAVY"))

    assert draft.source == "rules-v1"
    assert 0 < len(draft.title) <= copy_agent.MAX_TITLE
    assert 3 <= len(draft.bullets) <= copy_agent.MAX_BULLETS
    assert len(draft.description) <= copy_agent.MAX_DESC
    assert len(draft.keywords) >= 3
    assert "雪纺" in draft.title or "雪纺" in " ".join(draft.bullets)
    assert any("尺码" in line for line in draft.bullets)


def test_rules_copy_avoids_banned_words(studio_db: Path) -> None:
    brief = _brief(studio_db)
    sku = copy_agent.load_sku(studio_db, "SKU0001")
    draft = copy_agent.draft_copy(brief, sku)
    text = draft.title + " ".join(draft.bullets) + draft.description
    for word in ("最", "第一", "100%", "绝对"):
        assert word not in text


def test_copy_llm_accepted_when_valid(studio_db: Path) -> None:
    brief = _brief(studio_db)
    sku = copy_agent.load_sku(studio_db, "SKU0001")
    base = copy_agent.draft_copy(brief, sku)
    fake = FakeLLM(
        {
            "title": "雾霾蓝雪纺连衣裙 甜美收腰",
            "bullets": ["雪纺垂顺", "收腰显瘦", "尺码 S-XXL"],
            "description": "适合通勤与约会的一条裙子。",
            "keywords": ["连衣裙", "雪纺", "甜美"],
        }
    )
    draft = copy_agent.draft_copy_llm(brief, sku, fallback=base, llm=fake)
    assert draft.source == "llm"
    assert draft.title.startswith("雾霾蓝")
    assert fake.calls == 1


def test_copy_llm_falls_back_on_error(studio_db: Path) -> None:
    brief = _brief(studio_db)
    sku = copy_agent.load_sku(studio_db, "SKU0001")
    base = copy_agent.draft_copy(brief, sku)
    draft = copy_agent.draft_copy_llm(brief, sku, fallback=base, llm=FakeLLM(exc=TimeoutError("boom")))
    assert draft.source == "rules-v1"
    assert any("模型未用" in note for note in draft.notes)


def test_copy_llm_falls_back_on_invalid_payload(studio_db: Path) -> None:
    brief = _brief(studio_db)
    sku = copy_agent.load_sku(studio_db, "SKU0001")
    base = copy_agent.draft_copy(brief, sku)
    draft = copy_agent.draft_copy_llm(brief, sku, fallback=base, llm=FakeLLM({"title": "太长" * 40}))
    assert draft.source == "rules-v1"
    assert any("回退" in note for note in draft.notes)


def test_copy_for_brief_stores_asset(studio_db: Path) -> None:
    brief = _brief(studio_db)
    out = service.copy_for_brief(studio_db, brief["brief_id"], use_llm=False)
    assert out["asset"]["kind"] == "copy"
    assert out["asset"]["meta"]["draft"]["title"]
    assets = store.list_assets(studio_db, brief["brief_id"])
    assert any(item["kind"] == "copy" for item in assets)


# ---------------------------------------------------------------- 合规


def _draft(**kwargs) -> dict:
    base = {
        "title": "雾霾蓝雪纺连衣裙",
        "bullets": ["雪纺垂顺", "收腰显瘦"],
        "description": "适合通勤与约会。",
        "keywords": ["连衣裙", "雪纺", "甜美"],
        "price": 299.0,
    }
    base.update(kwargs)
    return base


def _image_asset(path: Path) -> dict:
    return {
        "asset_id": "ast_test",
        "kind": "image",
        "meta": {"measured": {"text_coverage": 0.12, "has_watermark": False, "has_size_chart": True}},
    }


def test_compliance_passes_clean_draft() -> None:
    report = compliance_agent.check_listing(_draft(), asset=_image_asset(Path(".")))
    assert report["verdict"] == "pass"
    assert report["blockers"] == []
    assert report["score"] == 1.0


def test_compliance_flags_extreme_word() -> None:
    report = compliance_agent.check_listing(
        _draft(title="全网最低价连衣裙"), asset=_image_asset(Path("."))
    )
    assert report["verdict"] == "fail"
    assert "EXTREME_WORD" in report["blockers"]
    assert report["checks"][0]["where"] == "title"


def test_compliance_flags_contact_and_link() -> None:
    report = compliance_agent.check_listing(
        _draft(description="加微信 vx123 看更多，或访问 https://example.com"),
        asset=_image_asset(Path(".")),
    )
    assert report["verdict"] == "fail"
    assert {"CONTACT_INFO", "EXTERNAL_LINK"}.issubset(set(report["blockers"]))


def test_compliance_warns_but_not_blocks() -> None:
    report = compliance_agent.check_listing(
        _draft(description="x" * 900, price=None), asset=_image_asset(Path("."))
    )
    assert report["verdict"] == "warn"
    assert report["blockers"] == []
    assert 0 < report["score"] < 1


def test_compliance_requires_image() -> None:
    report = compliance_agent.check_listing(_draft(), asset=None)
    assert report["verdict"] == "fail"
    assert "NO_IMAGE" in report["blockers"]


def test_compliance_watermark_fails() -> None:
    asset = {"asset_id": "a", "kind": "image", "meta": {"measured": {"has_watermark": True}}}
    report = compliance_agent.check_listing(_draft(), asset=asset)
    assert "IMAGE_WATERMARK" in report["blockers"]


def test_compliance_size_chart_when_required() -> None:
    asset = {"asset_id": "a", "kind": "image", "meta": {"measured": {"has_size_chart": False}}}
    report = compliance_agent.check_listing(_draft(), asset=asset, must_fix=("NO_SIZE_CHART",))
    assert "IMAGE_SIZE_CHART_MISSING" in report["blockers"]


# ---------------------------------------------------------------- 上架草稿


def test_create_listing_success(studio_db: Path) -> None:
    brief = _brief(studio_db)
    _with_image(studio_db, brief["brief_id"])
    out = service.create_listing(studio_db, brief["brief_id"], use_llm=False)
    listing = out["listing"]
    assert listing["status"] == "draft"
    assert listing["sku_id"] == "SKU0001"
    assert listing["asset_id"]
    assert listing["compliance"]["verdict"] in {"pass", "warn"}
    assert listing["price"] == 299.0


def test_create_listing_blocked_by_compliance(studio_db: Path) -> None:
    brief = _brief(studio_db)
    _with_image(studio_db, brief["brief_id"])
    with pytest.raises(service.ComplianceError) as info:
        service.create_listing(studio_db, brief["brief_id"], title="全网最低价连衣裙")
    assert info.value.report["verdict"] == "fail"
    assert "EXTREME_WORD" in info.value.report["blockers"]
    assert store.list_listings(studio_db) == []


def test_create_listing_without_image_raises(studio_db: Path) -> None:
    brief = _brief(studio_db)
    with pytest.raises(ValueError):
        service.create_listing(studio_db, brief["brief_id"])


def test_listing_roundtrip_and_status(studio_db: Path) -> None:
    brief = _brief(studio_db)
    _with_image(studio_db, brief["brief_id"])
    listing = service.create_listing(studio_db, brief["brief_id"])["listing"]
    assert store.get_listing(studio_db, listing["listing_id"])["title"] == listing["title"]
    ready = store.set_listing_status(studio_db, listing["listing_id"], "ready")
    assert ready["status"] == "ready"
    updated = store.update_listing(studio_db, listing["listing_id"], title="改过的标题")
    assert updated["title"] == "改过的标题"
    with pytest.raises(ValueError):
        store.set_listing_status(studio_db, listing["listing_id"], "bogus")
    with pytest.raises(LookupError):
        store.get_listing(studio_db, "lst_missing")


def test_recheck_listing_updates_report(studio_db: Path) -> None:
    brief = _brief(studio_db)
    _with_image(studio_db, brief["brief_id"])
    listing = service.create_listing(studio_db, brief["brief_id"])["listing"]
    store.update_listing(studio_db, listing["listing_id"], title="全网最低价连衣裙")
    out = service.recheck_listing(studio_db, listing["listing_id"])
    assert out["compliance"]["verdict"] == "fail"
    assert out["listing"]["compliance"]["verdict"] == "fail"


def test_export_csv_has_bom_and_header(studio_db: Path) -> None:
    brief = _brief(studio_db)
    _with_image(studio_db, brief["brief_id"])
    listing = service.create_listing(studio_db, brief["brief_id"])["listing"]
    body = service.export_listing_csv(studio_db, listing["listing_id"])
    assert body.startswith("\ufeff")
    rows = list(csv.reader(io.StringIO(body.lstrip("\ufeff"))))
    assert rows[0][:3] == ["sku_id", "title", "price"]
    assert rows[1][0] == "SKU0001"
    assert store.get_listing(studio_db, listing["listing_id"])["status"] == "exported"


def test_listing_migration_adds_p2_columns() -> None:
    DB.mkdir(parents=True, exist_ok=True)
    path = DB / f"legacy_{uuid.uuid4().hex[:8]}.db"
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            """
            CREATE TABLE studio_listing (
                listing_id TEXT PRIMARY KEY, brief_id TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',
                bullets_json TEXT NOT NULL DEFAULT '[]', description TEXT NOT NULL DEFAULT '',
                price REAL, compliance_json TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'draft',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )
            """
        )
        conn.commit()
    finally:
        conn.close()
    store.ensure_schema(path)
    conn = sqlite3.connect(str(path))
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(studio_listing)")}
    finally:
        conn.close()
    assert {"sku_id", "asset_id", "keywords_json", "category", "stock", "meta_json"}.issubset(columns)


# ---------------------------------------------------------------- HTTP


def test_http_copy_listing_export(api, studio_db: Path) -> None:
    brief = _brief(studio_db)
    _with_image(studio_db, brief["brief_id"])

    copied = _call(api, "POST", f"/api/studio/briefs/{brief['brief_id']}/copy", json={"use_llm": False})
    assert copied.status_code == 200
    assert copied.json()["copy"]["source"] == "rules-v1"

    created = _call(api, "POST", f"/api/studio/briefs/{brief['brief_id']}/listings", json={"use_llm": False})
    assert created.status_code == 201
    listing = created.json()["listing"]

    listed = _call(api, "GET", "/api/studio/listings")
    assert listed.status_code == 200
    assert listed.json()["count"] == 1

    patched = _call(api, "PATCH", f"/api/studio/listings/{listing['listing_id']}", json={"status": "ready"})
    assert patched.status_code == 200 and patched.json()["status"] == "ready"

    exported = _call(api, "GET", f"/api/studio/listings/{listing['listing_id']}/export.csv")
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("text/csv")
    assert exported.content.decode("utf-8").startswith("\ufeff")


def test_http_listing_compliance_422(api, studio_db: Path) -> None:
    brief = _brief(studio_db)
    _with_image(studio_db, brief["brief_id"])
    resp = _call(
        api,
        "POST",
        f"/api/studio/briefs/{brief['brief_id']}/listings",
        json={"title": "全网最低价连衣裙"},
    )
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["code"] == "compliance_failed"
    assert "EXTREME_WORD" in detail["report"]["blockers"]


def test_http_listing_404_and_health_phase(api) -> None:
    assert _call(api, "GET", "/api/studio/listings/lst_missing").status_code == 404
    assert _call(api, "PATCH", "/api/studio/listings/lst_missing", json={"status": "ready"}).status_code == 404
    health = _call(api, "GET", "/api/studio/health").json()
    assert health["phase"] == "P3"
    assert health["ready"]["copy"] is True and health["ready"]["listing"] is True
