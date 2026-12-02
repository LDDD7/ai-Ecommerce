"""Studio P1：生成链（需求 → 规划 → 出图 → 质检 → 采纳）。

这些测试**不用网络也不用模型**：本地 provider 是确定性的 PIL 渲染，
所以「画出来的东西」和「质检的判断」都能逐项断言，而不是只看「没报错」。
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from pathlib import Path

import httpx
import pytest

from app.core.config import get_settings
from app.main import create_app
from app.studio import schema, service, store
from app.studio.agents.image import generate_image
from app.studio.agents.planner import plan_brief
from app.studio.agents.requirement import parse_brief
from app.studio.agents.review import flags_of, review_asset
from app.studio.media import ImageSpec, MediaError, get_provider, list_providers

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


@pytest.fixture()
def out_png(tmp_path_like: Path) -> Path:
    return tmp_path_like / "a.png"


@pytest.fixture()
def tmp_path_like(studio_db: Path) -> Path:
    path = studio_db.parent / f"img_{studio_db.stem}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _call(app, method: str, url: str, **kwargs):
    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, url, **kwargs)

    return asyncio.run(run())


# ---------------------------------------------------------------- 媒体层


def test_local_provider_renders_800_and_reports_measured(out_png: Path) -> None:
    provider = get_provider("local")
    available, reason = provider.available()
    assert available is True and reason

    spec = ImageSpec(texts=("甜美显瘦", "新色上新"), size=800, scene="居家", size_chart=True)
    result = provider.generate(spec, out_path=out_png)
    assert (result.width, result.height) == (800, 800)
    assert out_png.exists() and out_png.stat().st_size > 5_000
    assert 0 < result.meta["text_coverage"] <= spec.target_coverage
    assert result.meta["has_size_chart"] is True
    assert result.meta["has_model"] is True


def test_local_provider_is_deterministic(out_png: Path, studio_db: Path) -> None:
    provider = get_provider("local")
    spec = ImageSpec(texts=("通勤显瘦",), size=800, scene="室内", size_chart=True)
    first = provider.generate(spec, out_path=out_png)
    second = provider.generate(spec, out_path=out_png.with_name("b.png"))
    digests = {
        hashlib.sha256(Path(item.path).read_bytes()).hexdigest() for item in (first, second)
    }
    assert len(digests) == 1


def test_local_provider_rejects_bad_size(out_png: Path) -> None:
    with pytest.raises(MediaError):
        get_provider("local").generate(ImageSpec(size=200), out_path=out_png)


def test_unknown_provider_explains_itself() -> None:
    with pytest.raises(MediaError) as err:
        get_provider("dashscope")
    assert "dashscope" in str(err.value)
    assert any(item["name"] == "dashscope" and item["ready"] is False for item in list_providers())


# ---------------------------------------------------------------- 需求与规划


def test_requirement_normalizes_must_fix_and_angle() -> None:
    req = parse_brief(
        {
            "sku_id": "SKU0292",
            "goal": "主图点击率太低，重做首图",
            "style": "甜美",
            "constraints": {"must_fix": ["no_size_chart", " TEXT_HEAVY "]},
            "size": 900,
        }
    )
    assert req.angle == "main_image"
    assert req.must_fix == ("NO_SIZE_CHART", "TEXT_HEAVY")
    assert req.size == 900


def test_planner_fixes_each_problem_code() -> None:
    plan = plan_brief(parse_brief({"sku_id": "SKU0001", "goal": "换图", "style": "通勤", "constraints": {"must_fix": ["NO_SIZE_CHART"]}}))
    assert plan.size_chart is True
    assert any("尺码" in text for text in plan.texts)
    assert plan.scene != "纯白底"

    heavy = plan_brief(parse_brief({"sku_id": "SKU0001", "goal": "换图", "style": "通勤", "constraints": {"must_fix": ["TEXT_HEAVY"]}}))
    assert len(heavy.texts) <= 2
    assert heavy.target_coverage <= 0.12

    clean = plan_brief(parse_brief({"sku_id": "SKU0001", "goal": "换图", "style": "通勤", "constraints": {"must_fix": ["WATERMARK"]}}))
    assert clean.watermark is False


def test_planner_keeps_unknown_code_as_note() -> None:
    plan = plan_brief(parse_brief({"sku_id": "SKU0001", "goal": "换图", "constraints": {"must_fix": ["ALIEN"]}}))
    assert plan.applied == ()
    assert any("ALIEN" in note for note in plan.notes)


# ---------------------------------------------------------------- 质检


def _dress_asset(db: Path, *, must_fix: list[str]) -> dict:
    brief = store.create_brief(db, sku_id="SKU0292", goal="补尺码表", style="甜美", constraints={"must_fix": must_fix})
    plan = plan_brief(parse_brief(brief))
    return generate_image(db, brief, plan)


def test_review_passes_when_must_fix_is_satisfied(studio_db: Path) -> None:
    asset = _dress_asset(studio_db, must_fix=["NO_SIZE_CHART"])
    review = review_asset(asset, must_fix=["NO_SIZE_CHART"])
    assert review["verdict"] == "pass", review
    assert review["score"] >= 0.85
    assert review["checked"]["must_fix"] == ["NO_SIZE_CHART"]
    assert review["checked"]["max_coverage"] == 0.35


def test_review_fails_when_must_fix_survives(studio_db: Path) -> None:
    asset = _dress_asset(studio_db, must_fix=[])
    assert "NO_SIZE_CHART" in flags_of(asset)
    review = review_asset(asset, must_fix=["NO_SIZE_CHART"])
    assert review["verdict"] == "fail"
    assert any(f.get("code") == "NO_SIZE_CHART" and f["level"] == "fail" for f in review["findings"])


def test_review_flags_text_overflow() -> None:
    asset = {
        "meta": {
            "measured": {
                "text_coverage": 0.52,
                "has_size_chart": True,
                "has_watermark": False,
                "has_model": True,
                "scene": "室内",
                "width": 800,
                "height": 800,
                "size": 800,
            }
        }
    }
    review = review_asset(asset, must_fix=["TEXT_HEAVY"])
    assert review["verdict"] == "fail"
    assert "TEXT_HEAVY" in review["checked"]["flags"]


# ---------------------------------------------------------------- 编排与采纳


def test_run_brief_end_to_end(studio_db: Path) -> None:
    brief = store.create_brief(
        studio_db, sku_id="SKU0292", goal="主图加尺码表", style="甜美", constraints={"must_fix": ["NO_SIZE_CHART"]}
    )
    result = service.run_brief(studio_db, brief["brief_id"])
    assert result["verdict"] == "pass"
    assert result["asset"]["meta"]["measured"]["has_size_chart"] is True
    assert result["review"]["verdict"] == "pass"
    assert store.get_brief(studio_db, brief["brief_id"])["status"] == "ready"
    assert len(store.list_assets(studio_db, brief["brief_id"])) == 1


def test_run_brief_unknown_id(studio_db: Path) -> None:
    with pytest.raises(LookupError):
        service.run_brief(studio_db, "brf_none")


def test_accept_needs_action_factory(studio_db: Path) -> None:
    asset = _dress_asset(studio_db, must_fix=["NO_SIZE_CHART"])
    service.register_action_factory(None)
    with pytest.raises(RuntimeError):
        service.accept_asset(studio_db, asset["asset_id"])


def test_accept_creates_swap_action(studio_db: Path) -> None:
    asset = _dress_asset(studio_db, must_fix=["NO_SIZE_CHART"])
    calls: list[dict] = []

    def fake_factory(db, **kwargs):
        calls.append({"db": db, **kwargs})
        return {"action_id": "act_fake", "type": kwargs["type"], "status": "drafted"}

    service.register_action_factory(fake_factory)
    try:
        result = service.accept_asset(studio_db, asset["asset_id"], actor="小王", reason="补尺码表")
    finally:
        service.register_action_factory(None)

    assert calls and calls[0]["type"] == "swap_creative"
    assert calls[0]["params"]["creative_id"] == asset["asset_id"]
    assert calls[0]["sku_id"] == "SKU0292"
    assert result["action"]["action_id"] == "act_fake"
    assert store.get_asset(studio_db, asset["asset_id"])["status"] == "accepted"


# ---------------------------------------------------------------- HTTP


def test_api_run_and_asset_flow(api, studio_db: Path) -> None:
    created = _call(api, "POST", "/api/studio/briefs", json={"sku_id": "SKU0292", "goal": "换图", "style": "通勤"})
    assert created.status_code == 201, created.text
    brief_id = created.json()["brief_id"]

    run = _call(api, "POST", f"/api/studio/briefs/{brief_id}/run")
    assert run.status_code == 200, run.text
    body = run.json()
    asset_id = body["asset"]["asset_id"]
    assert body["verdict"] in ("pass", "warn", "fail")
    assert body["plan"]["source"] == "rules-v1"

    listed = _call(api, "GET", f"/api/studio/assets?brief_id={brief_id}")
    assert listed.status_code == 200
    assert listed.json()["count"] == 1

    detail = _call(api, "GET", f"/api/studio/assets/{asset_id}")
    assert detail.status_code == 200
    assert detail.json()["reviews"]

    again = _call(api, "POST", f"/api/studio/assets/{asset_id}/review", json={"must_fix": []})
    assert again.status_code == 200
    assert again.json()["score"] >= 0

    # 采纳会建分析域的动作；这里用假工厂，避免依赖分析域的表结构。
    # 真实的工厂注入由 test_main_registers_real_action_factory 覆盖。
    service.register_action_factory(lambda db, **kw: {"action_id": "act_fake", "type": kw["type"]})
    try:
        accepted = _call(api, "POST", f"/api/studio/assets/{asset_id}/accept", json={"reason": "ok"})
    finally:
        service.register_action_factory(None)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["action"]["type"] == "swap_creative"


def test_api_providers_and_missing_brief(api) -> None:
    providers = _call(api, "GET", "/api/studio/providers")
    assert providers.status_code == 200
    assert providers.json()["default"] == "local"

    run = _call(api, "POST", "/api/studio/briefs/brf_none/run")
    assert run.status_code == 404
    assert run.json()["detail"]["code"] == "brief_not_found"

    listed = _call(api, "GET", "/api/studio/assets")
    assert listed.status_code == 400
    assert listed.json()["detail"]["code"] == "missing_brief_id"


def test_api_health_reports_p1(api) -> None:
    health = _call(api, "GET", "/api/studio/health")
    assert health.status_code == 200
    body = health.json()
    assert body["phase"] == "P3"
    assert body["ready"]["image"] is True


def test_main_registers_real_action_factory(api) -> None:
    """组装根必须把分析域的 create_action 注入 Studio（两域只经契约协作）。"""
    from app.actions.store import create_action

    assert service._ACTION_FACTORY is create_action
