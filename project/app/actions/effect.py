"""动作效果回看：执行后 3 / 7 / 14 天，对比动作自己的 effect_metric。

设计取舍
--------
1. **只读事实表**：效果值全部来自 `fact_*` 的只读视图（走 metrics 编译器），
   不读 `store_state`——`store_state` 是「动作改了哪一行」，不是「生意有没有变好」。
2. **前窗口固定 7 天**：执行日往后看，执行日当天不计入（当天已经受动作影响）。
3. **三档结论**：改善 ≥ +10% 算「有效」，≤ -10% 算「变差」，中间算「无明显变化」；
   窗口还没走完、或数据只到执行日之前，就是「待观察」。
4. **缓存**：算过的结论写 `action_effect`，重复打开动作抽屉不再重复查库；
   `refresh()` 供「重算」按钮/定时任务用。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from app.actions.schema import spec_of
from app.metrics.compiler import run as run_query
from app.metrics.spec import Filter, QuerySpec, TimeRange

EFFECT_WINDOWS: tuple[int, ...] = (3, 7, 14)
BASELINE_DAYS = 7
MIN_MOVE = 0.10
LOWER_IS_BETTER = frozenset({"stockout_rate", "refund_rate", "return_rate", "cpc"})
VERDICT_LABEL = {
    "effective": "有效",
    "no_effect": "无明显变化",
    "worse": "变差",
    "pending": "待观察",
}
_EFFECT_DDL = """
CREATE TABLE IF NOT EXISTS action_effect (
    action_id   TEXT PRIMARY KEY,
    computed_at TEXT NOT NULL,
    day         TEXT,
    metric      TEXT NOT NULL,
    verdict     TEXT NOT NULL,
    delta       REAL,
    windows_json TEXT NOT NULL
)
"""


class EffectError(ValueError):
    """动作不存在或参数不支持。"""


def _conn(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def ensure_schema(db_path: str | Path) -> None:
    conn = _conn(db_path)
    try:
        conn.execute(_EFFECT_DDL)
        conn.commit()
    finally:
        conn.close()


def _executed_day(action: dict[str, Any]) -> date | None:
    raw = action.get("executed_at") or ""
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw).date()
    except ValueError:
        return None


def _max_dt(db_path: str | Path) -> date | None:
    conn = _conn(db_path)
    try:
        row = conn.execute("SELECT MAX(dt) FROM fact_orders").fetchone()
    finally:
        conn.close()
    if not row or not row[0]:
        return None
    try:
        return date.fromisoformat(str(row[0])[:10])
    except ValueError:
        return None


def _value(db_path: str | Path, metric: str, *, sku_id: str | None,
           start: date, end: date) -> float | None:
    """单指标、单 SKU、闭区间的聚合值；查不到（或区间为空）返回 None。"""
    if end < start:
        return None
    spec = QuerySpec(
        metrics=[metric],
        dimensions=[],
        time=TimeRange(start=start, end=end),
        filters=[Filter(field="sku_id", op="=", value=sku_id)] if sku_id else [],
        limit=1,
    )
    result = run_query(spec, db_path)
    if not result.rows:
        return None
    value = result.rows[0][0]
    return float(value) if value is not None else None


def _verdict(delta: float | None, metric: str) -> str:
    if delta is None:
        return "pending"
    improve = -delta if metric in LOWER_IS_BETTER else delta
    if improve >= MIN_MOVE:
        return "effective"
    if improve <= -MIN_MOVE:
        return "worse"
    return "no_effect"


def _window(db_path: str | Path, metric: str, sku_id: str | None, *,
            day: date, days: int, data_end: date) -> dict[str, Any]:
    before_start = day - timedelta(days=BASELINE_DAYS)
    before_end = day - timedelta(days=1)
    after_start = day + timedelta(days=1)
    after_end = day + timedelta(days=days)
    ready = after_end <= data_end
    before = _value(db_path, metric, sku_id=sku_id, start=before_start, end=before_end)
    # 数据没走到的窗口不查库：查了也是 0，不如明确「还没数」
    after = (
        _value(db_path, metric, sku_id=sku_id, start=after_start, end=min(after_end, data_end))
        if after_start <= data_end
        else None
    )
    delta = None
    verdict = "pending"
    note = ""
    if before is not None and after is not None:
        if abs(before) <= 1e-9:
            # 基准是 0（例如断货率本来就是 0）：算不了百分比，但「从 0 变成有」方向是明确的
            note = "基准是 0，算不了变化率"
            if abs(after) <= 1e-9:
                verdict = "no_effect"
            else:
                verdict = "worse" if metric in LOWER_IS_BETTER else "effective"
        else:
            delta = round((after - before) / abs(before), 4)
            verdict = _verdict(delta, metric)
    return {
        "days": days,
        "ready": ready,
        "before": round(before, 4) if before is not None else None,
        "after": round(after, 4) if after is not None else None,
        "delta": delta,
        "verdict": verdict if ready else "pending",
        "note": note,
        "window": {
            "before": [before_start.isoformat(), before_end.isoformat()],
            "after": [after_start.isoformat(), min(after_end, data_end).isoformat()],
        },
    }


def evaluate(db_path: str | Path, action: dict[str, Any], *,
             today: date | None = None) -> dict[str, Any]:
    """算一个动作的效果；不写缓存。"""
    spec = spec_of(str(action.get("type") or ""))
    metric = spec.effect_metric
    day = _executed_day(action)
    data_end = min(filter(None, [_max_dt(db_path), today or date.today()]), default=date.today())
    if str(action.get("status") or "") != "executed":
        return {
            "action_id": action.get("action_id"),
            "type": action.get("type"),
            "metric": metric,
            "day": day.isoformat() if day else None,
            "verdict": "pending",
            "windows": [],
            "note": f"动作当前状态是「{action.get('status')}」，只有已执行的动作才算效果",
        }
    if day is None:
        return {
            "action_id": action.get("action_id"),
            "type": action.get("type"),
            "metric": metric,
            "day": None,
            "verdict": "pending",
            "windows": [],
            "note": "动作还没有执行时间，效果无法回看",
        }
    windows = [
        _window(db_path, metric, action.get("sku_id"), day=day, days=n, data_end=data_end)
        for n in EFFECT_WINDOWS
    ]
    done = [w for w in windows if w["ready"]]
    if day > data_end:
        verdict = "pending"
        note = f"动作在 {day.isoformat()} 执行，但库里最新数据只到 {data_end.isoformat()}，还没有效果数据"
    elif not done:
        verdict = "pending"
        note = "执行后还没走完 3 天窗口，先观察"
    else:
        latest = done[-1]
        verdict = latest["verdict"]
        note = f"按执行后 {latest['days']} 天对比（前 {BASELINE_DAYS} 天为基准）"
    return {
        "action_id": action.get("action_id"),
        "type": action.get("type"),
        "metric": metric,
        "metric_label": metric,
        "day": day.isoformat(),
        "verdict": verdict,
        "verdict_label": VERDICT_LABEL.get(verdict, verdict),
        "windows": windows,
        "note": note,
    }


def _get_action(db_path: str | Path, action_id: str) -> dict[str, Any]:
    conn = _conn(db_path)
    try:
        row = conn.execute("SELECT * FROM action_log WHERE action_id=?", (action_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        raise EffectError(f"没有这个动作：{action_id}")
    return dict(row)


def save(db_path: str | Path, result: dict[str, Any]) -> dict[str, Any]:
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        conn.execute(
            "INSERT INTO action_effect (action_id, computed_at, day, metric, verdict, delta, windows_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(action_id) DO UPDATE SET computed_at=excluded.computed_at, day=excluded.day,"
            " metric=excluded.metric, verdict=excluded.verdict, delta=excluded.delta,"
            " windows_json=excluded.windows_json",
            (
                result["action_id"],
                datetime.now().astimezone().isoformat(timespec="seconds"),
                result.get("day"),
                result.get("metric") or "",
                result.get("verdict") or "pending",
                (result.get("windows") or [{}])[-1].get("delta") if result.get("windows") else None,
                json.dumps(result, ensure_ascii=False),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return result


def compute(db_path: str | Path, action_id: str, *, today: date | None = None) -> dict[str, Any]:
    action = _get_action(db_path, action_id)
    result = evaluate(db_path, action, today=today)
    return save(db_path, result)


def cached(db_path: str | Path, action_id: str) -> dict[str, Any] | None:
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        row = conn.execute(
            "SELECT windows_json, computed_at FROM action_effect WHERE action_id=?", (action_id,)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    data = json.loads(row["windows_json"])
    data["computed_at"] = row["computed_at"]
    return data


def refresh(db_path: str | Path, *, today: date | None = None) -> dict[str, Any]:
    """重算所有已执行动作的效果，返回汇总。"""
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        rows = conn.execute("SELECT * FROM action_log WHERE status='executed'").fetchall()
    finally:
        conn.close()
    results = [save(db_path, evaluate(db_path, dict(r), today=today)) for r in rows]
    counts: dict[str, int] = {}
    for item in results:
        counts[item["verdict"]] = counts.get(item["verdict"], 0) + 1
    return {"computed": len(results), "counts": counts, "items": results}


def summary(db_path: str | Path, *, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """已算过的效果列表 + 按结论计数（不触发重算）。"""
    ensure_schema(db_path)
    conn = _conn(db_path)
    try:
        rows = conn.execute(
            "SELECT action_id, verdict, metric, day, computed_at, delta FROM action_effect"
            " ORDER BY computed_at DESC, rowid DESC LIMIT ? OFFSET ?",
            (max(1, min(int(limit), 200)), max(0, int(offset))),
        ).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM action_effect").fetchone()[0]
    finally:
        conn.close()
    items = [dict(r) for r in rows]
    counts: dict[str, int] = {}
    for item in items:
        counts[item["verdict"]] = counts.get(item["verdict"], 0) + 1
    return {
        "items": items,
        "counts": counts,
        "total": int(total),
        "limit": max(1, min(int(limit), 200)),
        "offset": max(0, int(offset)),
        "has_more": max(0, int(offset)) + len(items) < int(total),
    }
