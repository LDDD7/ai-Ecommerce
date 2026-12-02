"""Studio（生产域）的数据契约与建表（spec §30 / 双域方案）。

一句话：**分析域负责「哪里有问题」，Studio 负责「把问题变成能上的素材与文案」**。

两条结构性约束（P0 只落地这两条，其余分期）：

1. **两域不互相 import**。Studio 只依赖 kernel（`core` / `data` / `metrics` / `ingest` /
   `vision`），不碰 `diagnose` / `orchestrator` / `actions` / `query` / `playbook`；分析域要
   调 Studio，只能走 `app.studio.ports` 的三个函数。`tests/test_domain_boundaries.py`
   用 AST 扫 import 来守住这条，改坏了会直接红。
2. **表都以 `studio_` / `kb_` 开头**。现有 26 张表属于分析域，不掺进来；将来要把 Studio
   单独拆库，迁移面只有这六张表。

P0 只建表和最小读写，不生成任何素材——生图链在 P1。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

# 工单状态：起草 → 规划 → 生成 → 质检 → 就绪；失败单独一档，便于重试。
BRIEF_STATUSES = ("draft", "planned", "generating", "reviewing", "ready", "failed")
ASSET_KINDS = ("image", "copy")
REVIEW_VERDICTS = ("pass", "warn", "fail")
LISTING_STATUSES = ("draft", "ready", "exported")
KB_STATUSES = ("pending", "ready", "failed")
KB_SOURCE_TYPES = ("md", "txt", "html", "pdf", "docx", "csv", "xlsx", "url")

MAX_TITLE = 120
MAX_GOAL = 300

SCHEMA_DDL = (
    """
    CREATE TABLE IF NOT EXISTS studio_brief (
        brief_id     TEXT PRIMARY KEY,
        sku_id       TEXT NOT NULL,
        goal         TEXT NOT NULL,
        channel      TEXT NOT NULL DEFAULT '',
        style        TEXT NOT NULL DEFAULT '',
        size         INTEGER NOT NULL DEFAULT 800,
        constraints_json TEXT NOT NULL DEFAULT '{}',
        status       TEXT NOT NULL DEFAULT 'draft',
        created_by   TEXT NOT NULL DEFAULT 'system',
        created_at   TEXT NOT NULL,
        updated_at   TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_studio_brief_sku ON studio_brief(sku_id, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS ix_studio_brief_status ON studio_brief(status)",
    """
    CREATE TABLE IF NOT EXISTS studio_asset (
        asset_id   TEXT PRIMARY KEY,
        brief_id   TEXT NOT NULL,
        kind       TEXT NOT NULL DEFAULT 'image',
        path       TEXT NOT NULL DEFAULT '',
        prompt     TEXT NOT NULL DEFAULT '',
        model      TEXT NOT NULL DEFAULT '',
        meta_json  TEXT NOT NULL DEFAULT '{}',
        status     TEXT NOT NULL DEFAULT 'draft',
        created_at TEXT NOT NULL,
        FOREIGN KEY (brief_id) REFERENCES studio_brief(brief_id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_studio_asset_brief ON studio_asset(brief_id, created_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS studio_review (
        review_id  TEXT PRIMARY KEY,
        asset_id   TEXT NOT NULL,
        verdict    TEXT NOT NULL,
        score      REAL NOT NULL DEFAULT 0,
        issues_json TEXT NOT NULL DEFAULT '[]',
        reviewer   TEXT NOT NULL DEFAULT 'system',
        created_at TEXT NOT NULL,
        FOREIGN KEY (asset_id) REFERENCES studio_asset(asset_id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_studio_review_asset ON studio_review(asset_id, created_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS studio_listing (
        listing_id     TEXT PRIMARY KEY,
        brief_id       TEXT NOT NULL,
        sku_id         TEXT NOT NULL DEFAULT '',
        asset_id       TEXT NOT NULL DEFAULT '',
        title          TEXT NOT NULL DEFAULT '',
        bullets_json   TEXT NOT NULL DEFAULT '[]',
        description    TEXT NOT NULL DEFAULT '',
        keywords_json  TEXT NOT NULL DEFAULT '[]',
        price          REAL,
        category       TEXT NOT NULL DEFAULT '',
        stock          INTEGER NOT NULL DEFAULT 0,
        compliance_json TEXT NOT NULL DEFAULT '{}',
        meta_json      TEXT NOT NULL DEFAULT '{}',
        status         TEXT NOT NULL DEFAULT 'draft',
        created_at     TEXT NOT NULL,
        updated_at     TEXT NOT NULL,
        FOREIGN KEY (brief_id) REFERENCES studio_brief(brief_id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_studio_listing_brief ON studio_listing(brief_id)",
    """
    CREATE TABLE IF NOT EXISTS kb_doc (
        doc_id      TEXT PRIMARY KEY,
        title       TEXT NOT NULL,
        source_type TEXT NOT NULL,
        source_ref  TEXT NOT NULL DEFAULT '',
        sha256      TEXT NOT NULL,
        size_bytes  INTEGER NOT NULL DEFAULT 0,
        status      TEXT NOT NULL DEFAULT 'pending',
        meta_json   TEXT NOT NULL DEFAULT '{}',
        created_at  TEXT NOT NULL
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_kb_doc_sha ON kb_doc(sha256)",
    """
    CREATE TABLE IF NOT EXISTS kb_chunk (
        chunk_id   TEXT PRIMARY KEY,
        doc_id     TEXT NOT NULL,
        ordinal    INTEGER NOT NULL,
        text       TEXT NOT NULL,
        tokens     INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        FOREIGN KEY (doc_id) REFERENCES kb_doc(doc_id) ON DELETE CASCADE
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_kb_chunk_doc ON kb_chunk(doc_id, ordinal)",
)


def ensure_schema(db_path: str | Path) -> list[str]:
    """建好六张表，返回建过的表名（幂等，可反复调用）。"""
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        for ddl in SCHEMA_DDL:
            conn.execute(ddl)
        conn.commit()
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND (name LIKE 'studio_%' OR name LIKE 'kb_%')"
        ).fetchall()
        return sorted(row[0] for row in rows)
    finally:
        conn.close()


TABLES = (
    "studio_brief",
    "studio_asset",
    "studio_review",
    "studio_listing",
    "kb_doc",
    "kb_chunk",
)
