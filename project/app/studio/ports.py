"""两域之间唯一的通信口（P0 只有壳）。

规则（`tests/test_domain_boundaries.py` 会扫 import 强制）：

- 分析域**只能**从 `app.studio.ports` 拿东西，不许 import `app.studio.store` / `app.studio.api`；
- Studio **只能**依赖 kernel（`core` / `data` / `metrics` / `ingest` / `vision`），
  不许 import `diagnose` / `orchestrator` / `actions` / `query` / `playbook` / `creative`。

三个函数对应三条跨域用例：

1. `request_creative(brief)` —— 分析域说「SKU0292 缺尺码表，帮我出一版主图」→ 建工单。
2. `creative_result(asset_id)` —— 分析域回来取结果（图在哪、质检过没过）。
3. `answer_with_evidence(question, evidence_ids)` —— 分析域把诊断证据递给 Studio，
   让知识库只能基于这些证据作答（P3 才有内容）。

P0 的诚实边界：`request_creative` 只建工单不生成；`creative_result` 能查已存在的素材
（P1 之后才会有）；`answer_with_evidence` 返回 `status="unavailable"` 而不是抛异常——
分析域拿到「暂时给不出答案」比拿到 500 更好处理。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.core.config import get_settings
from app.studio import store

# Studio 各能力的就绪状态。分析域和前端都读这个，别各自猜。
READY: dict[str, bool] = {
    "brief": True,  # P0：建工单
    "image": True,  # P1：生图 + 质检
    "copy": True,  # P2：文案 + 合规
    "listing": True,  # P2：上架草稿 + CSV 导出
    "kb": True,  # P3：知识库上传 + 带引用问答
}


def _db(db_path: str | Path | None) -> str | Path:
    return db_path if db_path is not None else get_settings().db_path


def request_creative(
    brief: dict[str, Any],
    *,
    db_path: str | Path | None = None,
    actor: str = "system",
) -> dict[str, Any]:
    """分析域入口：递一张「我要什么」的工单。返回 `{brief_id, status, ready}`。"""
    sku_id = str(brief.get("sku_id") or "").strip()
    goal = str(brief.get("goal") or "").strip()
    if not sku_id:
        raise ValueError("缺少 sku_id")
    if not goal:
        raise ValueError("缺少 goal（想做什么）")
    row = store.create_brief(
        _db(db_path),
        sku_id=sku_id,
        goal=goal,
        channel=str(brief.get("channel") or ""),
        style=str(brief.get("style") or ""),
        size=int(brief.get("size") or 800),
        constraints=dict(brief.get("constraints") or {}),
        created_by=actor,
    )
    return {
        "brief_id": row["brief_id"],
        "sku_id": row["sku_id"],
        "status": row["status"],
        "ready": dict(READY),
        "note": "工单已建；用 POST /api/studio/briefs/{id}/run 跑生成链",
    }


def creative_result(
    asset_id: str,
    *,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """分析域入口：取一张素材的结果。没有就抛 `LookupError`（路由层转 404）。"""
    db = _db(db_path)
    asset = store.get_asset(db, asset_id)
    reviews = store.list_reviews(db, asset_id)
    latest = reviews[0] if reviews else None
    return {
        "asset": asset,
        "reviews": reviews,
        "verdict": (latest or {}).get("verdict"),
        "usable": bool(asset["path"]) and (latest or {}).get("verdict") in {"pass", "warn"},
    }


def answer_with_evidence(
    question: str,
    *,
    evidence_ids: list[str] | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """分析域入口：带证据的问答。答不出来返回 `status="not_found"`，不抛异常。"""
    q = str(question or "").strip()
    if not q:
        return {"status": "empty", "answer": None, "reason": "问题为空"}
    from app.studio.kb import service as kb_service

    result = kb_service.ask(_db(db_path), q, evidence_ids=evidence_ids)
    return {
        "status": result["status"],
        "answer": result["answer"],
        "citations": result.get("citations", []),
        "evidence_ids": list(evidence_ids or []),
        "source": result.get("source", "rules"),
        "note": result.get("note", ""),
    }
