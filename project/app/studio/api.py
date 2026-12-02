"""Studio 接口。

P2 起可用：
- `GET  /api/studio/health`                    就绪状态 + 各表行数（登录可见）
- `POST /api/studio/briefs`                    建工单（manager 及以上）
- `GET  /api/studio/briefs`                    列表
- `GET  /api/studio/briefs/{id}`               详情
- `POST /api/studio/briefs/{id}/run`           跑生成链：需求 → 规划 → 出图 → 质检（manager）
- `POST /api/studio/briefs/{id}/generate`      `/run` 的旧名字，保留兼容
- `POST /api/studio/briefs/{id}/copy`          出文案：规则稿 +（可选）模型润色（manager）
- `POST /api/studio/briefs/{id}/listings`      组装上架草稿；合规不过返回 422（manager）
- `GET  /api/studio/assets?brief_id=`          某张工单的素材
- `GET  /api/studio/assets/{id}`               素材详情（含质检历史）
- `POST /api/studio/assets/{id}/review`        重跑质检（manager）
- `POST /api/studio/assets/{id}/accept`        采纳：生成 swap_creative 待审动作（manager）
- `GET  /api/studio/listings`                  上架草稿列表
- `GET  /api/studio/listings/{id}`             草稿详情（含合规报告）
- `PATCH /api/studio/listings/{id}`            改状态（manager）
- `POST /api/studio/listings/{id}/recheck`     改完文案重跑合规（manager）
- `GET  /api/studio/listings/{id}/export.csv`  导出 CSV（带 BOM，Excel 直接打开）
- `GET  /api/studio/providers`                 可用的生图通道，以及不能用的原因
- `POST /api/studio/kb/docs`                   上传资料（md/txt/html/pdf/docx/csv/xlsx，manager）
- `POST /api/studio/kb/url`                    抓一个网页进知识库（manager）
- `GET  /api/studio/kb/docs`                   资料列表（含块数）
- `GET  /api/studio/kb/docs/{id}`              资料详情（含切块）
- `DELETE /api/studio/kb/docs/{id}`            删除资料（连带切块，manager）
- `POST /api/studio/kb/ask`                    带引用的问答（检索 + 摘句；有 key 时模型润色）

P3 起全部可用，没有 501 占位了。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import get_settings
from app.core.guards import actor_of, current_user, require_role
from app.studio import ports, service, store
from app.studio.kb import service as kb_service
from app.studio.kb.extract import KbError
from app.studio.media import MediaError, list_providers

router = APIRouter()


class BriefCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku_id: str = Field(pattern=r"^SKU\d{4}$")
    goal: str = Field(min_length=1, max_length=300)
    channel: str = Field(default="", max_length=40)
    style: str = Field(default="", max_length=40)
    size: int = Field(default=800, ge=400, le=1600)
    constraints: dict[str, Any] = Field(default_factory=dict)


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=300)
    evidence_ids: list[str] = Field(default_factory=list, max_length=20)


class KbUrlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=8, max_length=500, pattern=r"^https?://")
    title: str = Field(default="", max_length=80)


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    must_fix: list[str] = Field(default_factory=list, max_length=10)


class AcceptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="", max_length=80)


class CopyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: str = Field(default="", max_length=64)
    use_llm: bool | None = None


class ListingCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: str = Field(default="", max_length=64)
    use_llm: bool | None = None
    price: float | None = Field(default=None, ge=0, le=1_000_000)
    stock: int = Field(default=0, ge=0, le=1_000_000)
    category: str = Field(default="", max_length=40)
    title: str | None = Field(default=None, max_length=60)
    bullets: list[str] | None = Field(default=None, max_length=5)
    description: str | None = Field(default=None, max_length=2000)
    keywords: list[str] | None = Field(default=None, max_length=10)


class ListingPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str = Field(pattern=r"^(draft|ready|exported)$")


def _db():
    return get_settings().db_path


def _not_ready(phase: str, message: str) -> HTTPException:
    return HTTPException(status_code=501, detail={"code": "not_ready", "phase": phase, "message": message})


def _not_found(code: str, message: str) -> HTTPException:
    return HTTPException(status_code=404, detail={"code": code, "message": message})


def _bad(code: str, message: str) -> HTTPException:
    return HTTPException(status_code=400, detail={"code": code, "message": message})


@router.get("/studio/health")
def studio_health(_: Any = Depends(current_user)) -> dict[str, Any]:
    counts = store.stats(_db())
    return {
        "status": "ready" if all(ports.READY.values()) else "partial",
        "phase": "P3",
        "ready": dict(ports.READY),
        "counts": counts,
        "tables": list(counts.keys()),
    }


@router.post("/studio/briefs", status_code=201)
def create_brief(payload: BriefCreate, request: Request, _: Any = Depends(require_role("manager"))) -> dict[str, Any]:
    actor = actor_of(request, fallback="系统")
    try:
        return ports.request_creative(payload.model_dump(), db_path=_db(), actor=actor)
    except ValueError as exc:
        raise _bad("invalid_brief", str(exc)) from exc


@router.get("/studio/briefs")
def list_briefs(limit: int = 20, _: Any = Depends(current_user)) -> dict[str, Any]:
    items = store.list_briefs(_db(), limit=limit)
    return {"items": items, "count": len(items)}


@router.get("/studio/briefs/{brief_id}")
def get_brief(brief_id: str, _: Any = Depends(current_user)) -> dict[str, Any]:
    try:
        return store.get_brief(_db(), brief_id)
    except LookupError as exc:
        raise _not_found("brief_not_found", "没有这张工单") from exc


@router.post("/studio/briefs/{brief_id}/run")
def run(brief_id: str, _: Any = Depends(require_role("manager"))) -> dict[str, Any]:
    try:
        return service.run_brief(_db(), brief_id)
    except LookupError as exc:
        raise _not_found("brief_not_found", "没有这张工单") from exc
    except ValueError as exc:
        raise _bad("invalid_brief", str(exc)) from exc
    except MediaError as exc:
        raise HTTPException(status_code=502, detail={"code": "media_error", "message": str(exc)}) from exc


@router.post("/studio/briefs/{brief_id}/generate")
def generate(brief_id: str, _: Any = Depends(require_role("manager"))) -> dict[str, Any]:
    """旧名字，等价于 `/run`；P0 时这里返回 501，现在通了。"""
    return run(brief_id)


@router.get("/studio/assets")
def list_assets(brief_id: str = "", limit: int = 20, _: Any = Depends(current_user)) -> dict[str, Any]:
    if not brief_id:
        raise _bad("missing_brief_id", "要按工单查素材：请带上 brief_id")
    items = store.list_assets(_db(), brief_id)[-max(1, min(limit, 100)) :]
    return {"items": items, "count": len(items), "brief_id": brief_id}


@router.get("/studio/assets/{asset_id}")
def get_asset(asset_id: str, _: Any = Depends(current_user)) -> dict[str, Any]:
    try:
        return ports.creative_result(asset_id, db_path=_db())
    except LookupError as exc:
        raise _not_found("asset_not_found", "没有这个素材") from exc


@router.get("/studio/assets/{asset_id}/file")
def asset_file(asset_id: str, _: Any = Depends(current_user)) -> Response:
    """把生成图发出去给前端预览。只允许读 studio 目录下的文件。"""
    from pathlib import Path

    from fastapi.responses import FileResponse

    try:
        asset = store.get_asset(_db(), asset_id)
    except LookupError as exc:
        raise _not_found("asset_not_found", "没有这个素材") from exc
    if asset.get("kind") != "image" or not asset.get("path"):
        raise _not_found("asset_not_found", "这个素材没有图片")
    root = Path(_db()).resolve().parent / "studio"
    path = Path(str(asset["path"])).resolve()
    if root not in path.parents or not path.exists():
        raise _not_found("asset_not_found", "图片文件不在了")
    return FileResponse(path, media_type="image/png", filename=path.name)


@router.post("/studio/assets/{asset_id}/review")
def review(asset_id: str, payload: ReviewRequest, _: Any = Depends(require_role("manager"))) -> dict[str, Any]:
    try:
        return service.review_existing(_db(), asset_id, must_fix=payload.must_fix)
    except LookupError as exc:
        raise _not_found("asset_not_found", "没有这个素材") from exc


@router.post("/studio/assets/{asset_id}/accept")
def accept(asset_id: str, payload: AcceptRequest, request: Request, _: Any = Depends(require_role("manager"))) -> dict[str, Any]:
    actor = actor_of(request, fallback="系统")
    try:
        return service.accept_asset(_db(), asset_id, actor=actor, reason=payload.reason)
    except LookupError as exc:
        raise _not_found("asset_not_found", "没有这个素材") from exc
    except ValueError as exc:
        raise _bad("invalid_asset", str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail={"code": "action_unavailable", "message": str(exc)}) from exc


@router.get("/studio/providers")
def providers(_: Any = Depends(current_user)) -> dict[str, Any]:
    return {"items": list_providers(), "default": "local"}


@router.post("/studio/briefs/{brief_id}/copy")
def copy_brief(
    brief_id: str, payload: CopyRequest, _: Any = Depends(require_role("manager"))
) -> dict[str, Any]:
    try:
        return service.copy_for_brief(
            _db(), brief_id, asset_id=payload.asset_id or None, use_llm=payload.use_llm
        )
    except LookupError as exc:
        raise _not_found("brief_not_found", "没有这张工单") from exc
    except ValueError as exc:
        raise _bad("invalid_brief", str(exc)) from exc


@router.post("/studio/briefs/{brief_id}/listings", status_code=201)
def create_listing(
    brief_id: str,
    payload: ListingCreate,
    request: Request,
    _: Any = Depends(require_role("manager")),
) -> dict[str, Any]:
    try:
        return service.create_listing(
            _db(),
            brief_id,
            asset_id=payload.asset_id or None,
            use_llm=payload.use_llm,
            price=payload.price,
            stock=payload.stock,
            category=payload.category,
            title=payload.title,
            bullets=payload.bullets,
            description=payload.description,
            keywords=payload.keywords,
            actor=actor_of(request, fallback="系统"),
        )
    except service.ComplianceError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "compliance_failed",
                "message": str(exc),
                "report": exc.report,
                "draft": exc.draft,
            },
        ) from exc
    except LookupError as exc:
        raise _not_found("brief_not_found", "没有这张工单") from exc
    except ValueError as exc:
        raise _bad("invalid_listing", str(exc)) from exc


@router.get("/studio/listings")
def list_listings(
    status: str = "", limit: int = 50, offset: int = 0, _: Any = Depends(current_user)
) -> dict[str, Any]:
    items = store.list_listings(_db(), limit=limit, status=status or None, offset=offset)
    total = store.count_listings(_db(), status=status or None)
    return {
        "items": items,
        "count": len(items),
        "total": total,
        "offset": max(0, int(offset)),
        "has_more": max(0, int(offset)) + len(items) < total,
    }


@router.get("/studio/listings/{listing_id}")
def get_listing(listing_id: str, _: Any = Depends(current_user)) -> dict[str, Any]:
    try:
        return store.get_listing(_db(), listing_id)
    except LookupError as exc:
        raise _not_found("listing_not_found", "没有这条上架草稿") from exc


@router.patch("/studio/listings/{listing_id}")
def patch_listing(
    listing_id: str, payload: ListingPatch, _: Any = Depends(require_role("manager"))
) -> dict[str, Any]:
    try:
        return store.set_listing_status(_db(), listing_id, payload.status)
    except LookupError as exc:
        raise _not_found("listing_not_found", "没有这条上架草稿") from exc
    except ValueError as exc:
        raise _bad("invalid_status", str(exc)) from exc


@router.post("/studio/listings/{listing_id}/recheck")
def recheck_listing(listing_id: str, _: Any = Depends(require_role("manager"))) -> dict[str, Any]:
    try:
        return service.recheck_listing(_db(), listing_id)
    except LookupError as exc:
        raise _not_found("listing_not_found", "没有这条上架草稿") from exc


@router.get("/studio/listings/{listing_id}/export.csv")
def export_listing(listing_id: str, _: Any = Depends(current_user)) -> Response:
    try:
        body = service.export_listing_csv(_db(), listing_id)
    except LookupError as exc:
        raise _not_found("listing_not_found", "没有这条上架草稿") from exc
    return Response(
        content=body.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{listing_id}.csv"'},
    )


@router.get("/studio/kb/docs")
def list_kb_docs(limit: int = 50, offset: int = 0, _: Any = Depends(current_user)) -> dict[str, Any]:
    items = store.list_kb_docs(_db(), limit=limit, offset=offset)
    stats = store.kb_stats(_db())
    return {
        "items": items,
        "count": len(items),
        "total": int(stats.get("docs", 0)),
        "offset": max(0, int(offset)),
        "has_more": max(0, int(offset)) + len(items) < int(stats.get("docs", 0)),
        "stats": stats,
    }


@router.post("/studio/kb/docs", status_code=201)
async def upload_kb_doc(
    request: Request,
    file: UploadFile = File(...),
    title: str = Form(default=""),
    _: Any = Depends(require_role("manager")),
) -> dict[str, Any]:
    data = await file.read()
    try:
        doc = kb_service.ingest_document(
            _db(),
            filename=file.filename or "upload",
            data=data,
            title=title,
            actor=actor_of(request, fallback="系统"),
        )
    except KbError as exc:
        raise _bad("kb_rejected", str(exc)) from exc
    return doc


@router.post("/studio/kb/url", status_code=201)
def ingest_kb_url(payload: KbUrlRequest, request: Request, _: Any = Depends(require_role("manager"))) -> dict[str, Any]:
    try:
        return kb_service.ingest_url(
            _db(),
            payload.url,
            title=payload.title,
            actor=actor_of(request, fallback="系统"),
        )
    except KbError as exc:
        raise _bad("kb_rejected", str(exc)) from exc


@router.get("/studio/kb/docs/{doc_id}")
def get_kb_doc(doc_id: str, _: Any = Depends(current_user)) -> dict[str, Any]:
    try:
        return store.get_kb_doc(_db(), doc_id)
    except LookupError as exc:
        raise _not_found("doc_not_found", "没有这份文档") from exc


@router.delete("/studio/kb/docs/{doc_id}")
def delete_kb_doc(doc_id: str, _: Any = Depends(require_role("manager"))) -> dict[str, Any]:
    if not store.delete_kb_doc(_db(), doc_id):
        raise _not_found("doc_not_found", "没有这份文档")
    return {"deleted": doc_id}


@router.post("/studio/kb/ask")
def ask(payload: AskRequest, _: Any = Depends(current_user)) -> dict[str, Any]:
    try:
        return kb_service.ask(_db(), payload.question, evidence_ids=payload.evidence_ids)
    except ValueError as exc:
        raise _bad("invalid_question", str(exc)) from exc
