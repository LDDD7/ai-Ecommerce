"""LLM 日预算：占额度、限额、记账、接口。"""

from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core import budget
from app.main import app

WORK = Path(__file__).resolve().parents[1] / ".tmp" / "budget_tests"


@pytest.fixture()
def db() -> Path:
    WORK.mkdir(parents=True, exist_ok=True)
    path = WORK / f"{uuid.uuid4().hex[:8]}.db"
    budget.ensure_schema(path)
    yield path
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def test_reserve_counts_up(db: Path) -> None:
    first = budget.reserve(db, "小王", user_limit=5, total_limit=100, day="2026-12-02")
    second = budget.reserve(db, "小王", user_limit=5, total_limit=100, day="2026-12-02")
    assert first["calls"] == 1 and second["calls"] == 2
    assert second["total_calls"] == 2


def test_user_limit_blocks(db: Path) -> None:
    for _ in range(2):
        budget.reserve(db, "小王", user_limit=2, total_limit=100, day="2026-12-02")
    with pytest.raises(budget.BudgetExceeded) as exc:
        budget.reserve(db, "小王", user_limit=2, total_limit=100, day="2026-12-02")
    assert "额度用完" in str(exc.value)
    # 别人不受影响
    assert budget.reserve(db, "店长", user_limit=2, total_limit=100, day="2026-12-02")["calls"] == 1


def test_total_limit_blocks(db: Path) -> None:
    budget.reserve(db, "a", user_limit=10, total_limit=2, day="2026-12-02")
    budget.reserve(db, "b", user_limit=10, total_limit=2, day="2026-12-02")
    with pytest.raises(budget.BudgetExceeded) as exc:
        budget.reserve(db, "c", user_limit=10, total_limit=2, day="2026-12-02")
    assert "全店" in str(exc.value)


def test_zero_means_unlimited(db: Path) -> None:
    out = budget.reserve(db, "a", user_limit=0, total_limit=0, day="2026-12-02")
    assert out["calls"] == 1


def test_day_is_isolated(db: Path) -> None:
    budget.reserve(db, "a", user_limit=1, total_limit=10, day="2026-12-02")
    with pytest.raises(budget.BudgetExceeded):
        budget.reserve(db, "a", user_limit=1, total_limit=10, day="2026-12-02")
    assert budget.reserve(db, "a", user_limit=1, total_limit=10, day="2026-12-03")["calls"] == 1


def test_record_tokens_accumulates_without_extra_calls(db: Path) -> None:
    budget.reserve(db, "a", user_limit=5, total_limit=100, day="2026-12-02")
    budget.record_tokens(db, "a", prompt_tokens=120, completion_tokens=40, day="2026-12-02")
    budget.record_tokens(db, "a", prompt_tokens=80, completion_tokens=10, day="2026-12-02")
    snap = budget.peek(db, user_limit=5, total_limit=100, day="2026-12-02", actor="a")
    assert snap["calls"] == 1
    row = snap["by_actor"][0]
    assert row["prompt_tokens"] == 200
    assert row["completion_tokens"] == 50


def test_peek_remaining(db: Path) -> None:
    budget.reserve(db, "a", user_limit=3, total_limit=10, day="2026-12-02")
    snap = budget.peek(db, user_limit=3, total_limit=10, day="2026-12-02", actor="a")
    assert snap["remaining_user"] == 2
    assert snap["remaining_total"] == 9


def test_peek_on_missing_db() -> None:
    snap = budget.peek(WORK / "definitely-missing.db", user_limit=5, total_limit=10, actor="a")
    assert snap["calls"] == 0 and snap["by_actor"] == []


def test_usage_endpoint() -> None:
    client = TestClient(app)
    body = client.get("/api/llm/usage").json()
    assert "total_calls" in body and "user_limit" in body
    assert body["actor"] in ("system", "admin", "系统")


def test_schema_is_idempotent(db: Path) -> None:
    budget.ensure_schema(db)
    budget.ensure_schema(db)
    conn = sqlite3.connect(db)
    try:
        n = conn.execute("SELECT COUNT(*) FROM llm_usage").fetchone()[0]
    finally:
        conn.close()
    assert n == 0


def test_llm_client_turns_budget_into_one_llm_error(db: Path, monkeypatch) -> None:
    """超额时 llm.chat 抛 LLMError（而不是 BudgetExceeded），调用方才能统一回退规则版。"""
    from types import SimpleNamespace

    from app.core import llm as llm_mod
    from app.core.config import get_settings

    class Boom:
        def create(self, **kwargs):  # pragma: no cover - 不应该被调用
            raise AssertionError("额度用完后不应该发请求")

    fake = SimpleNamespace(chat=SimpleNamespace(completions=Boom()))
    client = llm_mod.LLMClient(
        base_url="http://x", api_key="sk-test", client=fake, db_path=db, cache=False, max_retries=0
    )

    settings = get_settings()
    monkeypatch.setattr(settings, "llm_budget_enabled", True)
    monkeypatch.setattr(settings, "llm_daily_user_calls", 1)
    monkeypatch.setattr(settings, "llm_daily_total_calls", 100)
    # 测试环境默认 LLM_MODE=mock，这里伪装成真调用，才能走到预算闸
    from app.core import runtime as runtime_mod

    monkeypatch.setattr(runtime_mod, "llm_active", lambda: "real")
    budget.ACTOR.set("测试员")
    budget.reserve(db, "测试员", user_limit=1, total_limit=100)

    with pytest.raises(llm_mod.LLMError) as exc:
        client.chat([{"role": "user", "content": "hi"}], model="m", use_cache=False)
    assert "额度用完" in str(exc.value)
    budget.ACTOR.set("system")

