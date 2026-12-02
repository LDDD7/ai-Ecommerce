"""数据导入接口：上传 → 预览（不动库）→ 确认入库。

商家侧只有三个动作：选文件、改几个字段映射、点「确认入库」。
接口按同样顺序排：`/schema`（要什么）、`/preview`（认出了什么）、`/commit`（写进去）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from app.core import auth
from app.core.config import get_settings
from app.core.guards import require_role
from app.ingest import health, quality, service, store, templates
from app.ingest.remote import profiles as remote_profiles
from app.ingest.remote import service as remote_service

router = APIRouter(tags=["ingest"])


def _root() -> Path:
    return Path(get_settings().db_path).resolve().parents[1]


def _db() -> str:
    return str(get_settings().db_path)


@router.get("/ingest/schema")
def ingest_schema() -> dict[str, Any]:
    """四个数据集、各自的字段与中文别名，前端用来渲染映射表。"""
    return service.schema_payload()


@router.post("/ingest/preview")
async def ingest_preview(
    file: UploadFile = File(...),
    dataset: str | None = Form(default=None),
    mapping: str | None = Form(default=None),
    template_id: str | None = Form(default=None),
    _: auth.User = Depends(require_role("owner")),
) -> dict[str, Any]:
    data = await file.read()
    parsed: dict[str, str] | None = None
    if mapping:
        try:
            raw = json.loads(mapping)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail="invalid_mapping") from exc
        if not isinstance(raw, dict):
            raise HTTPException(status_code=400, detail="invalid_mapping")
        parsed = {str(k): str(v) for k, v in raw.items()}
    try:
        return service.save_preview(
            data,
            file.filename or "upload.csv",
            dataset=dataset or None,
            mapping=parsed,
            template_id=template_id or None,
            db_path=_db(),
            root=_root(),
        )
    except service.PreviewError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/ingest/commit")
def ingest_commit(
    payload: dict[str, Any], _: auth.User = Depends(require_role("owner"))
) -> dict[str, Any]:
    token = str(payload.get("token") or "")
    if not token:
        raise HTTPException(status_code=400, detail="missing_token")
    try:
        return service.commit_preview(
            token,
            db_path=_db(),
            root=_root(),
            allow_warn=bool(payload.get("allow_warn", True)),
            confirm_changes=bool(payload.get("confirm_changes", False)),
        )
    except store.ChangesNeedConfirm as exc:
        # 409 而不是 400：不是请求错了，是「需要你再点一次确认」
        raise HTTPException(
            status_code=409,
            detail={
                "code": "changes_need_confirm",
                "message": str(exc),
                "diff": exc.diff,
            },
        ) from exc
    except service.PreviewError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/ingest/undo")
def ingest_undo(
    payload: dict[str, Any], _: auth.User = Depends(require_role("owner"))
) -> dict[str, Any]:
    run_id = str(payload.get("run_id") or "")
    if not run_id:
        raise HTTPException(status_code=400, detail="missing_run_id")
    try:
        return service.undo_run(run_id, db_path=_db())
    except LookupError as exc:
        raise HTTPException(status_code=404, detail={"code": "run_not_found", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail={"code": "undo_refused", "message": str(exc)}) from exc


@router.get("/ingest/runs")
def ingest_runs(limit: int = 20) -> dict[str, Any]:
    items = store.recent_runs(_db(), limit=max(1, min(int(limit), 100)))
    return {"items": items, "count": len(items)}


@router.get("/ingest/capabilities")
def ingest_capabilities() -> dict[str, Any]:
    """当前库里有哪些数据、还缺哪些指标——入库后立刻能看到「多了什么」。"""
    return quality.capabilities(_db())


@router.get("/ingest/health")
def ingest_health() -> dict[str, Any]:
    """数据体检：每个数据集的覆盖/断档/新鲜度，以及哪些指标与根因因此不可用。"""
    try:
        return health.health(_db())
    except FileNotFoundError as exc:
        raise HTTPException(status_code=503, detail={"code": "db_missing", "message": str(exc)}) from exc


@router.get("/ingest/templates")
def ingest_templates(dataset: str | None = None) -> dict[str, Any]:
    items = templates.list_templates(_db(), dataset=dataset or None)
    return {"items": items, "count": len(items)}


@router.post("/ingest/templates")
def ingest_template_save(
    payload: dict[str, Any], user: auth.User = Depends(require_role("owner"))
) -> dict[str, Any]:
    name = str(payload.get("name") or "")
    dataset = str(payload.get("dataset") or "")
    mapping = payload.get("mapping") or {}
    headers = payload.get("headers") or []
    if not isinstance(mapping, dict) or not isinstance(headers, list):
        raise HTTPException(status_code=400, detail="invalid_template")
    try:
        return templates.save_template(
            _db(),
            name=name,
            dataset=dataset,
            mapping={str(k): str(v) for k, v in mapping.items()},
            headers=[str(h) for h in headers],
            actor=user.name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/ingest/templates/{template_id}")
def ingest_template_delete(
    template_id: str, _: auth.User = Depends(require_role("owner"))
) -> dict[str, Any]:
    if not templates.delete_template(_db(), template_id):
        raise HTTPException(status_code=404, detail="template_not_found")
    return {"deleted": template_id}


# ---------- L2：平台直连（配置驱动） ----------


@router.get("/ingest/profiles")
def ingest_profiles() -> dict[str, Any]:
    """有哪些平台配置、各自缺什么（密钥只回掩码）。"""
    items = remote_service.list_described(_db())
    return {"items": items, "count": len(items)}


@router.get("/ingest/profiles/{profile_id}")
def ingest_profile(profile_id: str) -> dict[str, Any]:
    try:
        return remote_service.verify_secret(profile_id, _db())
    except remote_profiles.ProfileError as exc:
        raise HTTPException(status_code=404, detail={"code": "profile_not_found", "message": str(exc)}) from exc


@router.put("/ingest/profiles/{profile_id}/config")
def ingest_profile_config(
    profile_id: str,
    payload: dict[str, Any],
    _: auth.User = Depends(require_role("owner")),
) -> dict[str, Any]:
    variables = payload.get("vars") or {}
    secrets = payload.get("secrets") or {}
    if not isinstance(variables, dict) or not isinstance(secrets, dict):
        raise HTTPException(status_code=400, detail="invalid_config")
    try:
        return remote_service.configure(
            profile_id,
            _db(),
            variables={str(k): str(v) for k, v in variables.items()},
            secrets={str(k): str(v) for k, v in secrets.items()},
        )
    except remote_profiles.ProfileError as exc:
        raise HTTPException(status_code=400, detail={"code": "invalid_profile", "message": str(exc)}) from exc


@router.post("/ingest/pull")
def ingest_pull(
    payload: dict[str, Any], _: auth.User = Depends(require_role("owner"))
) -> dict[str, Any]:
    """从平台拉一批数据：默认只预览（dry_run），确认后再写库。"""
    profile_id = str(payload.get("profile_id") or "")
    if not profile_id:
        raise HTTPException(status_code=400, detail={"code": "missing_profile", "message": "缺少 profile_id"})
    dataset = str(payload.get("dataset") or "orders")
    try:
        return remote_service.pull(
            _db(),
            profile_id,
            dataset=dataset,
            variables={str(k): str(v) for k, v in (payload.get("vars") or {}).items()},
            since=(str(payload["since"]) if payload.get("since") else None),
            until=(str(payload["until"]) if payload.get("until") else None),
            dry_run=bool(payload.get("dry_run", True)),
            max_pages=int(payload.get("max_pages") or 20),
            root=_root(),
        )
    except remote_profiles.ProfileError as exc:
        raise HTTPException(status_code=400, detail={"code": "invalid_profile", "message": str(exc)}) from exc
    except remote_service.MissingSecret as exc:
        raise HTTPException(status_code=400, detail={"code": "missing_secret", "message": str(exc)}) from exc
    except remote_service.RemoteError as exc:
        raise HTTPException(status_code=502, detail={"code": "remote_error", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"code": "pull_failed", "message": str(exc)}) from exc
