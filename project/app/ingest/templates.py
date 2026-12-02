"""映射模板：把「这份导出文件的第几列对应我们的哪个字段」存下来复用。

商家第一次导入某个平台的导出文件时要手动改几列，第二次就不该再改一遍。
模板只保存 `字段名 → 表头` 的对应关系，不存数据本身，所以可以安全地长期保留。

约定：
- 同一数据集下模板名唯一，重名即覆盖（`ON CONFLICT(dataset, name)`）；
- `suggest()` 用表头重合度打分，≥ 0.5 才推荐，避免乱弹；
- `apply()` 只取「文件里真的存在」的表头，平台改列名时会退化成部分映射，
  由调用方（预览）继续检查必需字段是否齐全。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from app.ingest.canonical import DATASETS

TEMPLATE_DDL = """
CREATE TABLE IF NOT EXISTS ingest_template (
    template_id TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    dataset     TEXT NOT NULL,
    mapping_json TEXT NOT NULL,
    headers_json TEXT NOT NULL,
    created_by  TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    UNIQUE(dataset, name)
)
"""

MAX_NAME = 40
MAX_HEADERS = 200
MIN_SCORE = 0.5


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _conn(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def ensure_schema(db_path: str) -> None:
    with _conn(db_path) as conn:
        conn.execute(TEMPLATE_DDL)


def normalize(header: str) -> str:
    """表头归一：去 BOM/空白、转小写、全角括号转半角。"""
    text = str(header or "").replace("\ufeff", "")
    text = text.replace("（", "(").replace("）", ")").replace(" ", "").replace("\t", "")
    return text.strip().lower()


def _norm_set(headers: Iterable[str]) -> set[str]:
    return {normalize(h) for h in headers if normalize(h)}


def _validate(dataset: str, mapping: dict[str, str], headers: list[str]) -> None:
    if dataset not in DATASETS:
        raise ValueError(f"未知数据集：{dataset}")
    fields = {f.name for f in DATASETS[dataset].fields}
    unknown = [k for k in mapping if k not in fields]
    if unknown:
        raise ValueError("这些字段不属于该数据集：" + "、".join(sorted(unknown)))
    if not mapping:
        raise ValueError("映射不能为空")
    if not headers:
        raise ValueError("缺少表头")
    if len(headers) > MAX_HEADERS:
        raise ValueError(f"表头超过 {MAX_HEADERS} 列")


def save_template(
    db_path: str,
    *,
    name: str,
    dataset: str,
    mapping: dict[str, str],
    headers: list[str],
    actor: str = "system",
) -> dict[str, Any]:
    clean_name = str(name or "").strip()
    if not clean_name:
        raise ValueError("模板名不能为空")
    if len(clean_name) > MAX_NAME:
        raise ValueError(f"模板名不能超过 {MAX_NAME} 个字")
    clean_mapping = {str(k): str(v) for k, v in mapping.items() if str(v).strip()}
    clean_headers = [str(h) for h in headers if str(h).strip()]
    _validate(dataset, clean_mapping, clean_headers)

    ensure_schema(db_path)
    stamp = _now()
    with _conn(db_path) as conn:
        row = conn.execute(
            "SELECT template_id FROM ingest_template WHERE dataset = ? AND name = ?",
            (dataset, clean_name),
        ).fetchone()
        if row:
            template_id = str(row["template_id"])
            conn.execute(
                "UPDATE ingest_template SET mapping_json = ?, headers_json = ?,"
                " created_by = ?, updated_at = ? WHERE template_id = ?",
                (
                    json.dumps(clean_mapping, ensure_ascii=False),
                    json.dumps(clean_headers, ensure_ascii=False),
                    actor,
                    stamp,
                    template_id,
                ),
            )
            created = False
        else:
            template_id = "tpl_" + uuid.uuid4().hex[:10]
            conn.execute(
                "INSERT INTO ingest_template (template_id, name, dataset, mapping_json,"
                " headers_json, created_by, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    template_id,
                    clean_name,
                    dataset,
                    json.dumps(clean_mapping, ensure_ascii=False),
                    json.dumps(clean_headers, ensure_ascii=False),
                    actor,
                    stamp,
                    stamp,
                ),
            )
            created = True
    return {
        "template_id": template_id,
        "name": clean_name,
        "dataset": dataset,
        "mapping": clean_mapping,
        "headers": clean_headers,
        "created": created,
    }


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "template_id": row["template_id"],
        "name": row["name"],
        "dataset": row["dataset"],
        "mapping": json.loads(row["mapping_json"]),
        "headers": json.loads(row["headers_json"]),
        "created_by": row["created_by"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_templates(db_path: str, *, dataset: str | None = None) -> list[dict[str, Any]]:
    ensure_schema(db_path)
    with _conn(db_path) as conn:
        if dataset:
            rows = conn.execute(
                "SELECT * FROM ingest_template WHERE dataset = ? ORDER BY updated_at DESC",
                (dataset,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM ingest_template ORDER BY updated_at DESC"
            ).fetchall()
    return [_row_to_dict(r) for r in rows]


def get_template(db_path: str, template_id: str) -> dict[str, Any]:
    ensure_schema(db_path)
    with _conn(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM ingest_template WHERE template_id = ?", (template_id,)
        ).fetchone()
    if not row:
        raise LookupError("没有这个映射模板")
    return _row_to_dict(row)


def delete_template(db_path: str, template_id: str) -> bool:
    ensure_schema(db_path)
    with _conn(db_path) as conn:
        cur = conn.execute("DELETE FROM ingest_template WHERE template_id = ?", (template_id,))
    return cur.rowcount > 0


def score_headers(template_headers: list[str], file_headers: list[str]) -> float:
    """Jaccard：模板表头与文件表头的重合度，0~1。"""
    a, b = _norm_set(template_headers), _norm_set(file_headers)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def suggest(
    db_path: str,
    headers: list[str],
    *,
    dataset: str | None = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """按表头重合度推荐模板，分数低于 0.5 的不返回。"""
    scored: list[dict[str, Any]] = []
    for item in list_templates(db_path, dataset=dataset):
        score = score_headers(item["headers"], headers)
        if score < MIN_SCORE:
            continue
        matched = sorted(_norm_set(item["headers"]) & _norm_set(headers))
        scored.append(
            {
                "template_id": item["template_id"],
                "name": item["name"],
                "dataset": item["dataset"],
                "score": round(score, 3),
                "matched": matched,
            }
        )
    scored.sort(key=lambda x: (-x["score"], x["name"]))
    return scored[: max(1, int(limit))]


def apply(template: dict[str, Any], headers: list[str]) -> dict[str, str]:
    """把模板落到当前文件上：只保留文件里存在的表头。"""
    present = {normalize(h): h for h in headers}
    out: dict[str, str] = {}
    for field, header in (template.get("mapping") or {}).items():
        key = normalize(header)
        if key in present:
            out[str(field)] = present[key]
    return out


def template_path_note() -> str:
    """给文档和报错用的说明，避免各处重写同一句话。"""
    return str(Path(".tmp") / "ingest" / "previews")
