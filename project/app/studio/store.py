"""Studio 的最小读写层（P0）。

只做三件事：工单、素材/质检、知识库文档的增删查。**不生成任何内容**——P1 的生图、
P2 的文案、P3 的检索都会在这层之上加，而不是改这层。

所有函数都接 `db_path` 显式传库（和 `app/ingest/store.py` 一致），不读全局配置：
这样测试可以随便开临时库，也便于将来把 Studio 单独拆出去。
"""

from __future__ import annotations

import json
import math
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from app.studio import schema


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _conn(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def _loads(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return fallback


def ensure_schema(db_path: str | Path) -> list[str]:
    created = schema.ensure_schema(db_path)
    # P2 给 studio_listing 加了列：老库要按需补齐，否则升级后一写就报错。
    _migrate_listing(db_path)
    return created


# ---------------------------------------------------------------- 工单


def create_brief(
    db_path: str | Path,
    *,
    sku_id: str,
    goal: str,
    channel: str = "",
    style: str = "",
    size: int = 800,
    constraints: dict[str, Any] | None = None,
    created_by: str = "system",
) -> dict[str, Any]:
    """建一张工单。`goal` 是「想干什么」，不是「怎么做」——怎么拆是 P1 规划器的事。"""
    ensure_schema(db_path)
    brief_id = new_id("brf")
    now = _now()
    conn = _conn(db_path)
    try:
        conn.execute(
            """
            INSERT INTO studio_brief
                (brief_id, sku_id, goal, channel, style, size, constraints_json,
                 status, created_by, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?)
            """,
            (
                brief_id,
                sku_id,
                goal,
                channel,
                style,
                int(size),
                json.dumps(constraints or {}, ensure_ascii=False),
                created_by,
                now,
                now,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM studio_brief WHERE brief_id = ?", (brief_id,)).fetchone()
    finally:
        conn.close()
    return _to_brief(row)


def _to_brief(row: sqlite3.Row | None) -> dict[str, Any]:
    data = _row(row)
    if data is None:
        raise LookupError("没有这张工单")
    return {
        "brief_id": data["brief_id"],
        "sku_id": data["sku_id"],
        "goal": data["goal"],
        "channel": data["channel"],
        "style": data["style"],
        "size": data["size"],
        "constraints": _loads(data["constraints_json"], {}),
        "status": data["status"],
        "created_by": data["created_by"],
        "created_at": data["created_at"],
        "updated_at": data["updated_at"],
    }


def get_brief(db_path: str | Path, brief_id: str) -> dict[str, Any]:
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        row = conn.execute("SELECT * FROM studio_brief WHERE brief_id = ?", (brief_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        raise LookupError("没有这张工单")
    return _to_brief(row)


def list_briefs(db_path: str | Path, *, limit: int = 20) -> list[dict[str, Any]]:
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM studio_brief ORDER BY created_at DESC LIMIT ?",
            (max(1, min(int(limit), 100)),),
        ).fetchall()
    finally:
        conn.close()
    return [_to_brief(row) for row in rows]


def set_brief_status(db_path: str | Path, brief_id: str, status: str) -> dict[str, Any]:
    if status not in schema.BRIEF_STATUSES:
        raise ValueError(f"未知状态：{status}")
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        cur = conn.execute(
            "UPDATE studio_brief SET status = ?, updated_at = ? WHERE brief_id = ?",
            (status, _now(), brief_id),
        )
        conn.commit()
        if cur.rowcount == 0:
            raise LookupError("没有这张工单")
    finally:
        conn.close()
    return get_brief(db_path, brief_id)


# ---------------------------------------------------------------- 素材与质检


def add_asset(
    db_path: str | Path,
    *,
    brief_id: str,
    kind: str = "image",
    path: str = "",
    prompt: str = "",
    model: str = "",
    meta: dict[str, Any] | None = None,
    status: str = "draft",
) -> dict[str, Any]:
    if kind not in schema.ASSET_KINDS:
        raise ValueError(f"未知素材类型：{kind}")
    ensure_schema(db_path)
    asset_id = new_id("ast")
    conn = _conn(db_path)
    try:
        conn.execute(
            """
            INSERT INTO studio_asset (asset_id, brief_id, kind, path, prompt, model, meta_json, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                asset_id,
                brief_id,
                kind,
                path,
                prompt,
                model,
                json.dumps(meta or {}, ensure_ascii=False),
                status,
                _now(),
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM studio_asset WHERE asset_id = ?", (asset_id,)).fetchone()
    finally:
        conn.close()
    return _to_asset(row)


def _to_asset(row: sqlite3.Row | None) -> dict[str, Any]:
    data = _row(row)
    if data is None:
        raise LookupError("没有这个素材")
    return {
        "asset_id": data["asset_id"],
        "brief_id": data["brief_id"],
        "kind": data["kind"],
        "path": data["path"],
        "prompt": data["prompt"],
        "model": data["model"],
        "meta": _loads(data["meta_json"], {}),
        "status": data["status"],
        "created_at": data["created_at"],
    }


def get_asset(db_path: str | Path, asset_id: str) -> dict[str, Any]:
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        row = conn.execute("SELECT * FROM studio_asset WHERE asset_id = ?", (asset_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        raise LookupError("没有这个素材")
    return _to_asset(row)


def set_asset_status(db_path: str | Path, asset_id: str, status: str) -> dict[str, Any]:
    if status not in ("draft", "generated", "accepted", "rejected"):
        raise ValueError(f"未知素材状态：{status}")
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        conn.execute("UPDATE studio_asset SET status = ? WHERE asset_id = ?", (status, asset_id))
        conn.commit()
    finally:
        conn.close()
    return get_asset(db_path, asset_id)


def list_assets(db_path: str | Path, brief_id: str) -> list[dict[str, Any]]:
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM studio_asset WHERE brief_id = ? ORDER BY created_at ASC",
            (brief_id,),
        ).fetchall()
    finally:
        conn.close()
    return [_to_asset(row) for row in rows]


def add_review(
    db_path: str | Path,
    *,
    asset_id: str,
    verdict: str,
    score: float = 0.0,
    issues: list[dict[str, Any]] | None = None,
    reviewer: str = "system",
) -> dict[str, Any]:
    if verdict not in schema.REVIEW_VERDICTS:
        raise ValueError(f"未知质检结论：{verdict}")
    ensure_schema(db_path)
    review_id = new_id("rev")
    conn = _conn(db_path)
    try:
        conn.execute(
            """
            INSERT INTO studio_review (review_id, asset_id, verdict, score, issues_json, reviewer, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                review_id,
                asset_id,
                verdict,
                float(score),
                json.dumps(issues or [], ensure_ascii=False),
                reviewer,
                _now(),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return {
        "review_id": review_id,
        "asset_id": asset_id,
        "verdict": verdict,
        "score": float(score),
        "issues": list(issues or []),
        "reviewer": reviewer,
    }


def list_reviews(db_path: str | Path, asset_id: str) -> list[dict[str, Any]]:
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM studio_review WHERE asset_id = ? ORDER BY created_at DESC",
            (asset_id,),
        ).fetchall()
    finally:
        conn.close()
    return [
        {
            "review_id": row["review_id"],
            "asset_id": row["asset_id"],
            "verdict": row["verdict"],
            "score": row["score"],
            "issues": _loads(row["issues_json"], []),
            "reviewer": row["reviewer"],
            "created_at": row["created_at"],
        }
        for row in rows
    ]


# ---------------------------------------------------------------- 知识库


def add_kb_doc(
    db_path: str | Path,
    *,
    title: str,
    source_type: str,
    sha256: str,
    source_ref: str = "",
    size_bytes: int = 0,
    status: str = "pending",
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按 `sha256` 去重：同一份文件重复上传返回已有记录，不重复入库。"""
    if source_type not in schema.KB_SOURCE_TYPES:
        raise ValueError(f"不支持的类型：{source_type}")
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        existing = conn.execute("SELECT * FROM kb_doc WHERE sha256 = ?", (sha256,)).fetchone()
        if existing is not None:
            return _to_kb_doc(existing)
        doc_id = new_id("doc")
        conn.execute(
            """
            INSERT INTO kb_doc (doc_id, title, source_type, source_ref, sha256, size_bytes, status, meta_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                doc_id,
                title[: schema.MAX_TITLE],
                source_type,
                source_ref,
                sha256,
                int(size_bytes),
                status,
                json.dumps(meta or {}, ensure_ascii=False),
                _now(),
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM kb_doc WHERE doc_id = ?", (doc_id,)).fetchone()
    finally:
        conn.close()
    return _to_kb_doc(row)


def _to_kb_doc(row: sqlite3.Row | None) -> dict[str, Any]:
    data = _row(row)
    if data is None:
        raise LookupError("没有这份文档")
    return {
        "doc_id": data["doc_id"],
        "title": data["title"],
        "source_type": data["source_type"],
        "source_ref": data["source_ref"],
        "sha256": data["sha256"],
        "size_bytes": data["size_bytes"],
        "status": data["status"],
        "meta": _loads(data["meta_json"], {}),
        "created_at": data["created_at"],
    }


def list_kb_docs(db_path: str | Path, *, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM kb_doc ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (max(1, min(int(limit), 200)), max(0, int(offset))),
        ).fetchall()
        counts = {
            row["doc_id"]: row["n"]
            for row in conn.execute("SELECT doc_id, COUNT(*) AS n FROM kb_chunk GROUP BY doc_id")
        }
    finally:
        conn.close()
    docs = [_to_kb_doc(row) for row in rows]
    for doc in docs:
        doc["chunks"] = int(counts.get(doc["doc_id"], 0))
    return docs


def find_kb_doc_by_sha(db_path: str | Path, sha256: str) -> dict[str, Any] | None:
    """按内容哈希找文档：用于「这份文件是不是已经传过」。"""
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        row = conn.execute("SELECT * FROM kb_doc WHERE sha256 = ?", (sha256,)).fetchone()
    finally:
        conn.close()
    return _to_kb_doc(row) if row is not None else None


def get_kb_doc(db_path: str | Path, doc_id: str) -> dict[str, Any]:
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        row = conn.execute("SELECT * FROM kb_doc WHERE doc_id = ?", (doc_id,)).fetchone()
        if row is None:
            raise LookupError("没有这份文档")
        chunks = conn.execute(
            "SELECT * FROM kb_chunk WHERE doc_id = ? ORDER BY ordinal", (doc_id,)
        ).fetchall()
    finally:
        conn.close()
    doc = _to_kb_doc(row)
    doc["chunks"] = [
        {"chunk_id": item["chunk_id"], "ordinal": item["ordinal"], "text": item["text"], "tokens": item["tokens"]}
        for item in chunks
    ]
    return doc


def delete_kb_doc(db_path: str | Path, doc_id: str) -> bool:
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        conn.execute("DELETE FROM kb_chunk WHERE doc_id = ?", (doc_id,))
        cursor = conn.execute("DELETE FROM kb_doc WHERE doc_id = ?", (doc_id,))
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()


def replace_kb_chunks(db_path: str | Path, doc_id: str, chunks: list[tuple[str, int]]) -> int:
    """用新块替换这份文档的全部旧块（重试入库时不会重复）。"""
    ensure_schema(db_path)
    conn = _conn(db_path)
    now = _now()
    try:
        conn.execute("DELETE FROM kb_chunk WHERE doc_id = ?", (doc_id,))
        for ordinal, (text, tokens) in enumerate(chunks):
            conn.execute(
                """
                INSERT INTO kb_chunk (chunk_id, doc_id, ordinal, text, tokens, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (new_id("chk"), doc_id, ordinal, text, int(tokens), now),
            )
        conn.commit()
    finally:
        conn.close()
    return len(chunks)


def search_kb_chunks(
    db_path: str | Path,
    terms: list[str],
    *,
    limit: int = 6,
    doc_id: str | None = None,
) -> list[dict[str, Any]]:
    """按关键词给块打分。

    刻意不用 FTS5：中文两字词（「尺码」）在 trigram 索引上查不出来，
    SQL LIKE 也会被交给三元组索引导致恒 0 行（`app/retrieval/fts.py` 踩过）。
    知识库通常是几十份文档，全量扫 + 子串计数既简单又准。
    """
    words = [word.strip().lower() for word in terms if word and word.strip()]
    if not words:
        return []
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        sql = "SELECT c.chunk_id, c.doc_id, c.ordinal, c.text, d.title FROM kb_chunk c JOIN kb_doc d ON d.doc_id = c.doc_id"
        params: list[Any] = []
        if doc_id:
            sql += " WHERE c.doc_id = ?"
            params.append(doc_id)
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()

    scored: list[dict[str, Any]] = []
    total = len(rows)
    # 稀有的词更值钱：「尺码」只在一份文档里出现，比「连衣裙」有信息量。
    weights: dict[str, float] = {}
    for word in words:
        df = sum(1 for row in rows if word in str(row["text"]).lower() or word in str(row["title"]).lower())
        weights[word] = round(1.0 + math.log((total + 1) / (df + 1)), 3)

    for row in rows:
        text = str(row["text"]).lower()
        title = str(row["title"]).lower()
        hits = sum(text.count(word) * weights[word] for word in words)
        title_hits = sum(title.count(word) * weights[word] for word in words)
        if hits == 0 and title_hits == 0:
            continue
        score = hits + 2.0 * title_hits
        scored.append(
            {
                "chunk_id": row["chunk_id"],
                "doc_id": row["doc_id"],
                "doc_title": row["title"],
                "ordinal": row["ordinal"],
                "text": row["text"],
                "score": float(round(score, 3)),
            }
        )
    scored.sort(key=lambda item: (-item["score"], item["doc_id"], item["ordinal"]))
    return scored[: max(1, min(int(limit), 50))]


def kb_stats(db_path: str | Path) -> dict[str, Any]:
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        docs = conn.execute("SELECT COUNT(*) AS n FROM kb_doc").fetchone()["n"]
        chunks = conn.execute("SELECT COUNT(*) AS n FROM kb_chunk").fetchone()["n"]
        chars = conn.execute("SELECT COALESCE(SUM(LENGTH(text)), 0) AS n FROM kb_chunk").fetchone()["n"]
    finally:
        conn.close()
    return {"docs": int(docs), "chunks": int(chunks), "chars": int(chars)}


_LISTING_EXTRA_COLUMNS = {
    "sku_id": "TEXT NOT NULL DEFAULT ''",
    "asset_id": "TEXT NOT NULL DEFAULT ''",
    "keywords_json": "TEXT NOT NULL DEFAULT '[]'",
    "category": "TEXT NOT NULL DEFAULT ''",
    "stock": "INTEGER NOT NULL DEFAULT 0",
    "meta_json": "TEXT NOT NULL DEFAULT '{}'",
}


def _migrate_listing(db_path: str | Path) -> None:
    """老库的 studio_listing 没有 P2 新增的列——按需 ALTER，别让升级变成手工操作。"""
    conn = _conn(db_path)
    try:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(studio_listing)")}
        for name, ddl in _LISTING_EXTRA_COLUMNS.items():
            if name not in columns:
                conn.execute(f"ALTER TABLE studio_listing ADD COLUMN {name} {ddl}")
        conn.commit()
    finally:
        conn.close()


def stats(db_path: str | Path) -> dict[str, int]:
    """工位数等，只给健康检查用。"""
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        out: dict[str, int] = {}
        for table in schema.TABLES:
            out[table] = conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
    finally:
        conn.close()
    return out


# ---------------------------------------------------------------- 上架草稿


def add_listing(
    db_path: str | Path,
    *,
    brief_id: str,
    title: str,
    sku_id: str = "",
    asset_id: str = "",
    bullets: list[str] | None = None,
    description: str = "",
    keywords: list[str] | None = None,
    price: float | None = None,
    category: str = "",
    stock: int = 0,
    compliance: dict[str, Any] | None = None,
    meta: dict[str, Any] | None = None,
    status: str = "draft",
) -> dict[str, Any]:
    ensure_schema(db_path)
    if status not in schema.LISTING_STATUSES:
        raise ValueError(f"未知状态：{status}")
    listing_id = new_id("lst")
    now = _now()
    conn = _conn(db_path)
    try:
        conn.execute(
            """
            INSERT INTO studio_listing
                (listing_id, brief_id, sku_id, asset_id, title, bullets_json, description,
                 keywords_json, price, category, stock, compliance_json, meta_json,
                 status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                listing_id,
                brief_id,
                sku_id,
                asset_id,
                title[: schema.MAX_TITLE],
                json.dumps(bullets or [], ensure_ascii=False),
                description,
                json.dumps(keywords or [], ensure_ascii=False),
                price,
                category,
                int(stock),
                json.dumps(compliance or {}, ensure_ascii=False),
                json.dumps(meta or {}, ensure_ascii=False),
                status,
                now,
                now,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM studio_listing WHERE listing_id = ?", (listing_id,)).fetchone()
    finally:
        conn.close()
    return _to_listing(row)


def _to_listing(row: sqlite3.Row | None) -> dict[str, Any]:
    data = _row(row)
    if data is None:
        raise LookupError("没有这条上架草稿")
    return {
        "listing_id": data["listing_id"],
        "brief_id": data["brief_id"],
        "sku_id": data["sku_id"],
        "asset_id": data["asset_id"],
        "title": data["title"],
        "bullets": _loads(data["bullets_json"], []),
        "description": data["description"],
        "keywords": _loads(data["keywords_json"], []),
        "price": data["price"],
        "category": data["category"],
        "stock": data["stock"],
        "compliance": _loads(data["compliance_json"], {}),
        "meta": _loads(data["meta_json"], {}),
        "status": data["status"],
        "created_at": data["created_at"],
        "updated_at": data["updated_at"],
    }


def get_listing(db_path: str | Path, listing_id: str) -> dict[str, Any]:
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        row = conn.execute("SELECT * FROM studio_listing WHERE listing_id = ?", (listing_id,)).fetchone()
    finally:
        conn.close()
    return _to_listing(row)


def list_listings(
    db_path: str | Path, *, limit: int = 50, status: str | None = None, offset: int = 0
) -> list[dict[str, Any]]:
    ensure_schema(db_path)
    sql = "SELECT * FROM studio_listing"
    params: list[Any] = []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    sql += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
    params.append(max(1, min(int(limit), 200)))
    params.append(max(0, int(offset)))
    conn = _conn(db_path)
    try:
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()
    return [_to_listing(row) for row in rows]


def count_listings(db_path: str | Path, *, status: str | None = None) -> int:
    ensure_schema(db_path)
    sql = "SELECT COUNT(*) FROM studio_listing"
    params: list[Any] = []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    conn = _conn(db_path)
    try:
        return int(conn.execute(sql, params).fetchone()[0])
    finally:
        conn.close()


def set_listing_status(db_path: str | Path, listing_id: str, status: str) -> dict[str, Any]:
    if status not in schema.LISTING_STATUSES:
        raise ValueError(f"未知状态：{status}")
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        cur = conn.execute(
            "UPDATE studio_listing SET status = ?, updated_at = ? WHERE listing_id = ?",
            (status, _now(), listing_id),
        )
        conn.commit()
        if cur.rowcount == 0:
            raise LookupError("没有这条上架草稿")
        row = conn.execute("SELECT * FROM studio_listing WHERE listing_id = ?", (listing_id,)).fetchone()
    finally:
        conn.close()
    return _to_listing(row)


def update_listing(
    db_path: str | Path,
    listing_id: str,
    *,
    title: str | None = None,
    bullets: list[str] | None = None,
    description: str | None = None,
    keywords: list[str] | None = None,
    price: float | None = None,
    category: str | None = None,
    stock: int | None = None,
    compliance: dict[str, Any] | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """合规不过时商家会改标题/卖点再试——只更新传进来的字段。"""
    ensure_schema(db_path)
    fields: list[str] = []
    params: list[Any] = []
    if title is not None:
        fields.append("title = ?")
        params.append(title[: schema.MAX_TITLE])
    if bullets is not None:
        fields.append("bullets_json = ?")
        params.append(json.dumps(bullets, ensure_ascii=False))
    if description is not None:
        fields.append("description = ?")
        params.append(description)
    if keywords is not None:
        fields.append("keywords_json = ?")
        params.append(json.dumps(keywords, ensure_ascii=False))
    if price is not None:
        fields.append("price = ?")
        params.append(float(price))
    if category is not None:
        fields.append("category = ?")
        params.append(category)
    if stock is not None:
        fields.append("stock = ?")
        params.append(int(stock))
    if compliance is not None:
        fields.append("compliance_json = ?")
        params.append(json.dumps(compliance, ensure_ascii=False))
    if meta is not None:
        fields.append("meta_json = ?")
        params.append(json.dumps(meta, ensure_ascii=False))
    if not fields:
        return get_listing(db_path, listing_id)
    fields.append("updated_at = ?")
    params.append(_now())
    params.append(listing_id)
    conn = _conn(db_path)
    try:
        cur = conn.execute(f"UPDATE studio_listing SET {', '.join(fields)} WHERE listing_id = ?", params)
        conn.commit()
        if cur.rowcount == 0:
            raise LookupError("没有这条上架草稿")
        row = conn.execute("SELECT * FROM studio_listing WHERE listing_id = ?", (listing_id,)).fetchone()
    finally:
        conn.close()
    return _to_listing(row)
