"""Studio 的用例层：跑一张工单 = 需求 → 规划 → 出图 → 质检 →（可选）采纳。

这里只做编排，不写业务规则：
- 规则在 `agents/`（requirement / planner / review）；
- 渲染在 `media/`（local 或以后 dashscope）；
- 落库在 `store.py`。

「采纳」这一步会创建一条待审批动作（`swap_creative`），但 Studio **不允许** import
`app.actions`——动作工厂由组装根（`app/main.py`）注入。这样两域是「通过契约协作」，
而不是「Studio 偷偷依赖分析域」。工厂没注册时直接报错，不静默降级：静默失败会让人
以为素材已经进了审批队列。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from app.studio import store
from app.studio.agents.image import generate_image
from app.studio.agents.planner import plan_brief
from app.studio.agents.requirement import parse_brief
from app.studio.agents.review import review_asset

ActionFactory = Callable[..., dict[str, Any]]
_ACTION_FACTORY: ActionFactory | None = None


def register_action_factory(factory: ActionFactory | None) -> None:
    """由 `app/main.py` 在启动时注入 `actions.store.create_action`。"""
    global _ACTION_FACTORY
    _ACTION_FACTORY = factory


def _factory() -> ActionFactory:
    if _ACTION_FACTORY is None:
        raise RuntimeError("采纳动作的动作工厂还没注册（应由 app.main 注入 create_action）")
    return _ACTION_FACTORY


def run_brief(
    db_path: str | Path,
    brief_id: str,
    *,
    provider: str | None = None,
    actor: str = "system",
) -> dict[str, Any]:
    """跑完整条生成链。任何一步失败都会把工单置为 `failed` 并抛出。"""
    brief = store.get_brief(db_path, brief_id)
    req = parse_brief(brief)
    if not req.sku_id:
        raise ValueError("工单缺少 sku_id")

    plan = plan_brief(req)
    store.set_brief_status(db_path, brief_id, "planned")
    try:
        store.set_brief_status(db_path, brief_id, "generating")
        asset = generate_image(db_path, brief, plan, provider=provider, actor=actor)
        store.set_brief_status(db_path, brief_id, "reviewing")
        review = review_asset(asset, must_fix=list(req.must_fix))
        stored_review = store.add_review(
            db_path,
            asset_id=asset["asset_id"],
            verdict=review["verdict"],
            score=review["score"],
            issues=review["findings"],
            reviewer="review-rules-v1",
        )
    except Exception:
        store.set_brief_status(db_path, brief_id, "failed")
        raise

    final = "ready" if review["verdict"] != "fail" else "failed"
    store.set_brief_status(db_path, brief_id, final)
    return {
        "brief": store.get_brief(db_path, brief_id),
        "requirement": req.as_dict(),
        "plan": plan.as_dict(),
        "asset": asset,
        "review": stored_review,
        "verdict": review["verdict"],
        "score": review["score"],
    }


def review_existing(
    db_path: str | Path,
    asset_id: str,
    *,
    must_fix: list[str] | None = None,
    reviewer: str = "review-rules-v1",
) -> dict[str, Any]:
    """重跑质检（比如人工改了图之后）。不改工单状态。"""
    asset = store.get_asset(db_path, asset_id)
    review = review_asset(asset, must_fix=must_fix)
    stored = store.add_review(
        db_path,
        asset_id=asset_id,
        verdict=review["verdict"],
        score=review["score"],
        issues=review["findings"],
        reviewer=reviewer,
    )
    return {"asset": asset, "review": stored, "verdict": review["verdict"], "score": review["score"]}


def accept_asset(
    db_path: str | Path,
    asset_id: str,
    *,
    actor: str = "system",
    reason: str = "",
) -> dict[str, Any]:
    """采纳素材：登记状态 + 生成一条 `swap_creative` 待审动作。"""
    asset = store.get_asset(db_path, asset_id)
    brief = store.get_brief(db_path, str(asset["brief_id"]))
    if asset.get("kind") != "image":
        raise ValueError("只有图片素材能采纳换素材动作")

    reviews = store.list_reviews(db_path, asset_id)
    verdict = (reviews[-1]["verdict"] if reviews else "") or "unknown"

    action = _factory()(
        db_path,
        type="swap_creative",
        params={
            "creative_id": asset_id,
            "image_path": str(asset.get("path") or ""),
            "reason": (reason or "Studio 生成素材采纳")[:80],
        },
        sku_id=brief.get("sku_id"),
        actor=actor,
        reason=f"采纳生成素材（质检 {verdict}）",
    )
    store.set_asset_status(db_path, asset_id, "accepted")
    store.set_brief_status(db_path, str(brief["brief_id"]), "ready")
    return {
        "asset": store.get_asset(db_path, asset_id),
        "action": action,
        "brief_id": brief["brief_id"],
        "verdict": verdict,
    }


def copy_for_brief(
    db_path: str | Path,
    brief_id: str,
    *,
    asset_id: str | None = None,
    use_llm: bool | None = None,
    actor: str = "system",
) -> dict[str, Any]:
    """出文案：规则稿先出，允许时再用模型润色。文案本身存成一条 `kind="copy"` 的素材。"""
    from app.core import runtime
    from app.studio.agents import copy as copy_agent

    brief = store.get_brief(db_path, brief_id)
    req = parse_brief(brief)
    plan = plan_brief(req)
    sku = copy_agent.load_sku(db_path, req.sku_id)
    draft = copy_agent.draft_copy(brief, sku, plan=plan.as_dict(), must_fix=req.must_fix)

    want_llm = runtime.llm_active() == "real" if use_llm is None else bool(use_llm)
    if want_llm:
        draft = copy_agent.draft_copy_llm(
            brief, sku, fallback=draft, plan=plan.as_dict()
        )

    image = None
    if asset_id:
        image = store.get_asset(db_path, asset_id)
    meta = {"draft": draft.as_dict(), "must_fix": list(req.must_fix), "asset_id": (image or {}).get("asset_id", "")}
    stored = store.add_asset(
        db_path,
        brief_id=brief_id,
        kind="copy",
        path="",
        prompt=draft.title,
        model=draft.source,
        meta=meta,
        status="generated",
    )
    return {"brief": brief, "requirement": req.as_dict(), "copy": draft.as_dict(), "asset": stored}


def _latest_image(db_path: str | Path, brief_id: str) -> dict[str, Any] | None:
    assets = [item for item in store.list_assets(db_path, brief_id) if item.get("kind") == "image"]
    for item in assets:
        if item.get("status") == "accepted":
            return item
    return assets[0] if assets else None


def _latest_copy(db_path: str | Path, brief_id: str) -> dict[str, Any] | None:
    assets = [item for item in store.list_assets(db_path, brief_id) if item.get("kind") == "copy"]
    return assets[0] if assets else None


class ComplianceError(ValueError):
    """合规没过：带完整报告，前端照着改，不用去猜哪句话有问题。"""

    def __init__(self, report: dict[str, Any], draft: dict[str, Any] | None = None) -> None:
        super().__init__("合规检查没通过，先改文案/换图再上架")
        self.report = report
        self.draft = draft or {}


def create_listing(
    db_path: str | Path,
    brief_id: str,
    *,
    asset_id: str | None = None,
    use_llm: bool | None = None,
    price: float | None = None,
    stock: int = 0,
    category: str = "",
    title: str | None = None,
    bullets: list[str] | None = None,
    description: str | None = None,
    keywords: list[str] | None = None,
    actor: str = "system",
) -> dict[str, Any]:
    """把「图 + 文案 + 价格」组装成上架草稿；合规不过直接拒绝，不落库。"""
    from app.studio.agents import compliance as compliance_agent
    from app.studio.agents import copy as copy_agent

    brief = store.get_brief(db_path, brief_id)
    req = parse_brief(brief)
    image = store.get_asset(db_path, asset_id) if asset_id else _latest_image(db_path, brief_id)
    if image is None:
        raise ValueError("还没有主图，先跑生成链或选一张素材")

    existing = _latest_copy(db_path, brief_id)
    draft = (existing or {}).get("meta", {}).get("draft") or {}
    if not draft or title or bullets:
        draft = copy_for_brief(db_path, brief_id, asset_id=image["asset_id"], use_llm=use_llm, actor=actor)["copy"]

    sku = copy_agent.load_sku(db_path, req.sku_id)
    listing_draft = {
        "title": (title or draft.get("title") or "").strip(),
        "bullets": list(bullets or draft.get("bullets") or []),
        "description": description if description is not None else str(draft.get("description") or ""),
        "keywords": list(keywords or draft.get("keywords") or []),
        "price": price if price is not None else sku.get("price_tag"),
        "category": category or str(sku.get("category_l2") or sku.get("category_l1") or ""),
        "stock": int(stock),
    }
    report = compliance_agent.check_listing(listing_draft, asset=image, must_fix=req.must_fix)
    if report["verdict"] == "fail":
        raise ComplianceError(report, listing_draft)

    listing = store.add_listing(
        db_path,
        brief_id=brief_id,
        sku_id=req.sku_id,
        asset_id=image["asset_id"],
        title=listing_draft["title"],
        bullets=listing_draft["bullets"],
        description=listing_draft["description"],
        keywords=listing_draft["keywords"],
        price=listing_draft["price"],
        category=listing_draft["category"],
        stock=listing_draft["stock"],
        compliance=report,
        meta={"copy_asset_id": (existing or {}).get("asset_id", ""), "must_fix": list(req.must_fix)},
    )
    return {"listing": listing, "compliance": report}


def recheck_listing(db_path: str | Path, listing_id: str) -> dict[str, Any]:
    """改了文案之后重新跑合规，结果写回草稿。"""
    from app.studio.agents import compliance as compliance_agent

    listing = store.get_listing(db_path, listing_id)
    brief = store.get_brief(db_path, str(listing["brief_id"]))
    req = parse_brief(brief)
    asset = store.get_asset(db_path, str(listing["asset_id"])) if listing.get("asset_id") else None
    report = compliance_agent.check_listing(listing, asset=asset, must_fix=req.must_fix)
    updated = store.update_listing(db_path, listing_id, compliance=report)
    return {"listing": updated, "compliance": report}


def export_listing_csv(db_path: str | Path, listing_id: str) -> str:
    """导出一行 CSV（带 BOM，Excel 双击不乱码）。"""
    import csv
    import io

    listing = store.get_listing(db_path, listing_id)
    asset = store.get_asset(db_path, str(listing["asset_id"])) if listing.get("asset_id") else {}
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["sku_id", "title", "price", "stock", "category", "bullets", "description", "keywords", "image_path"])
    writer.writerow(
        [
            listing["sku_id"],
            listing["title"],
            "" if listing.get("price") is None else f"{listing['price']:.2f}",
            listing.get("stock", 0),
            listing.get("category", ""),
            " | ".join(str(item) for item in (listing.get("bullets") or [])),
            str(listing.get("description") or "").replace("\n", " "),
            " ".join(str(item) for item in (listing.get("keywords") or [])),
            str((asset or {}).get("path") or ""),
        ]
    )
    store.set_listing_status(db_path, listing_id, "exported")
    return "\ufeff" + buffer.getvalue()


__all__ = [
    "ComplianceError",
    "accept_asset",
    "copy_for_brief",
    "create_listing",
    "export_listing_csv",
    "recheck_listing",
    "register_action_factory",
    "review_existing",
    "run_brief",
]
