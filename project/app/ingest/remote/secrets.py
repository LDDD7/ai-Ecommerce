"""远程采集用的密钥存储。

为什么不复用 ``app_setting``：那里是「大模型/生图」的固定字段白名单，平台令牌是
「每个来源一组、字段由配置声明」的开放集合，混在一起会让白名单失控。单独一张表，
只存本机，接口只回掩码。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

SECRET_DDL = """
CREATE TABLE IF NOT EXISTS ingest_secret (
    profile_id TEXT NOT NULL,
    name       TEXT NOT NULL,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (profile_id, name)
)
"""

VAR_DDL = """
CREATE TABLE IF NOT EXISTS ingest_profile_var (
    profile_id TEXT NOT NULL,
    name       TEXT NOT NULL,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (profile_id, name)
)
"""


def ensure_schema(db_path: str | Path) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(SECRET_DDL)
        conn.execute(VAR_DDL)
        conn.commit()


def mask(secret: str | None) -> str:
    text = (secret or "").strip()
    if not text:
        return ""
    if len(text) <= 8:
        return "*" * len(text)
    return f"{text[:4]}…{text[-4:]}"


def set_secret(db_path: str | Path, profile_id: str, name: str, value: str) -> None:
    ensure_schema(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO ingest_secret(profile_id, name, value, updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(profile_id, name) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (profile_id, name, value.strip(), datetime.now().isoformat(timespec="seconds")),
        )
        conn.commit()


def delete_secret(db_path: str | Path, profile_id: str, name: str) -> bool:
    ensure_schema(db_path)
    with sqlite3.connect(db_path) as conn:
        cursor = conn.execute(
            "DELETE FROM ingest_secret WHERE profile_id=? AND name=?", (profile_id, name)
        )
        conn.commit()
        return cursor.rowcount > 0


def get_secrets(db_path: str | Path, profile_id: str) -> dict[str, str]:
    ensure_schema(db_path)
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT name, value FROM ingest_secret WHERE profile_id=?", (profile_id,)
        ).fetchall()
    return {name: value for name, value in rows}


def secret_status(db_path: str | Path, profile_id: str, names: list[str]) -> dict[str, dict]:
    """给前端看：配没配、掩码是什么。绝不回明文。"""
    stored = get_secrets(db_path, profile_id)
    result: dict[str, dict] = {}
    for name in names:
        value = stored.get(name, "")
        result[name] = {"configured": bool(value), "masked": mask(value)}
    return result


def set_var(db_path: str | Path, profile_id: str, name: str, value: str) -> None:
    ensure_schema(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO ingest_profile_var(profile_id, name, value, updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(profile_id, name) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (profile_id, name, value.strip(), datetime.now().isoformat(timespec="seconds")),
        )
        conn.commit()


def get_vars(db_path: str | Path, profile_id: str) -> dict[str, str]:
    ensure_schema(db_path)
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT name, value FROM ingest_profile_var WHERE profile_id=?", (profile_id,)
        ).fetchall()
    return {name: value for name, value in rows}

