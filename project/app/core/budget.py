"""LLM 日预算：按「人 × 天」计次，超额直接拒绝，由调用方降级到规则版。

为什么放在 SQLite 而不是内存：
- 崩溃重启不该把额度清零（内存计数一重启就复位，等于没有上限）；
- 单进程单实例，写入量是「每次真实模型调用一行」，不构成压力。

口径：
- 只统计**真实调用**，缓存命中不计次（缓存是省钱，不该惩罚）；
- 每次调用先 `reserve`（原子 `INSERT ... ON CONFLICT DO UPDATE`），再发请求；
- 超额抛 :class:`BudgetExceeded`，调用方把它当 `LLMError` 处理，回退规则版。
"""

from __future__ import annotations

import sqlite3
import time
from contextvars import ContextVar
from datetime import date
from pathlib import Path
from typing import Any

BUDGET_DDL = """
CREATE TABLE IF NOT EXISTS llm_usage (
    day TEXT NOT NULL,
    actor TEXT NOT NULL,
    calls INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (day, actor)
);
"""

# 当前请求的「操作人」。中间件设置，工具线程里读（anyio 会复制 context）。
ACTOR: ContextVar[str] = ContextVar("llm_actor", default="system")


class BudgetExceeded(RuntimeError):
    """今日额度用完（调用方应回退规则版，而不是报错给用户）。"""


def today() -> str:
    return date.today().isoformat()


def ensure_schema(db_path: str | Path) -> None:
    conn = sqlite3.connect(db_path, timeout=5.0)
    try:
        conn.execute(BUDGET_DDL)
        conn.commit()
    finally:
        conn.close()


def _conn(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def reserve(
    db_path: str | Path,
    actor: str,
    *,
    user_limit: int,
    total_limit: int,
    day: str | None = None,
) -> dict[str, Any]:
    """占一次额度；超额抛 `BudgetExceeded`。

    返回 `{day, actor, calls, total_calls, user_limit, total_limit}`。
    """
    day = day or today()
    who = (actor or "system").strip()[:40] or "system"
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT calls FROM llm_usage WHERE day=? AND actor=?", (day, who)
        ).fetchone()
        mine = int(row["calls"]) if row else 0
        total = int(
            conn.execute("SELECT COALESCE(SUM(calls),0) FROM llm_usage WHERE day=?", (day,)).fetchone()[0]
        )
        if user_limit > 0 and mine >= user_limit:
            conn.rollback()
            raise BudgetExceeded(
                f"今天的模型调用额度用完了（{mine}/{user_limit} 次）——先按规则版跑，明天再来。"
            )
        if total_limit > 0 and total >= total_limit:
            conn.rollback()
            raise BudgetExceeded(
                f"全店今天的模型调用额度用完了（{total}/{total_limit} 次）——先按规则版跑。"
            )
        conn.execute(
            "INSERT INTO llm_usage (day, actor, calls, updated_at) VALUES (?, ?, 1, ?)"
            " ON CONFLICT(day, actor) DO UPDATE SET calls = calls + 1, updated_at = excluded.updated_at",
            (day, who, time.strftime("%Y-%m-%dT%H:%M:%S")),
        )
        conn.commit()
        return {
            "day": day,
            "actor": who,
            "calls": mine + 1,
            "total_calls": total + 1,
            "user_limit": user_limit,
            "total_limit": total_limit,
        }
    finally:
        conn.close()


def record_tokens(
    db_path: str | Path,
    actor: str,
    *,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    day: str | None = None,
) -> None:
    """调用成功后记 token（次数已在 reserve 里记过，这里不重复加）。"""
    if prompt_tokens <= 0 and completion_tokens <= 0:
        return
    day = day or today()
    who = (actor or "system").strip()[:40] or "system"
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        conn.execute(
            "INSERT INTO llm_usage (day, actor, calls, prompt_tokens, completion_tokens, updated_at)"
            " VALUES (?, ?, 0, ?, ?, ?)"
            " ON CONFLICT(day, actor) DO UPDATE SET"
            " prompt_tokens = prompt_tokens + excluded.prompt_tokens,"
            " completion_tokens = completion_tokens + excluded.completion_tokens,"
            " updated_at = excluded.updated_at",
            (day, who, max(0, prompt_tokens), max(0, completion_tokens), time.strftime("%Y-%m-%dT%H:%M:%S")),
        )
        conn.commit()
    finally:
        conn.close()


def peek(
    db_path: str | Path,
    *,
    user_limit: int,
    total_limit: int,
    day: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """只读：今天用了多少、还剩多少、按人拆开。"""
    day = day or today()
    if not Path(db_path).exists():
        return {
            "day": day,
            "calls": 0,
            "total_calls": 0,
            "user_limit": user_limit,
            "total_limit": total_limit,
            "remaining_user": max(0, user_limit),
            "remaining_total": max(0, total_limit),
            "by_actor": [],
            "enabled": True,
        }
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        rows = conn.execute(
            "SELECT actor, calls, prompt_tokens, completion_tokens FROM llm_usage"
            " WHERE day=? ORDER BY calls DESC",
            (day,),
        ).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        conn.close()
    by_actor = [dict(r) for r in rows]
    mine = 0
    if actor:
        mine = next((r["calls"] for r in by_actor if r["actor"] == actor), 0)
    total = sum(r["calls"] for r in by_actor)
    return {
        "day": day,
        "calls": mine,
        "total_calls": total,
        "user_limit": user_limit,
        "total_limit": total_limit,
        "remaining_user": max(0, user_limit - mine) if user_limit > 0 else None,
        "remaining_total": max(0, total_limit - total) if total_limit > 0 else None,
        "by_actor": by_actor,
        "enabled": True,
    }
