"""逐日回放评测（walk-forward backtest）。

为什么需要它：真实店铺数据还没进来，唯一能证明「诊断在时间上站得住」的办法，
是把库里 180 天的历史一天一天回放——第 d 天只允许用 d 之前的数据做诊断，
再和 `anomaly_gt`（当初注入的 10 个根因）比对。

和 `tools.eval` 的区别：评测集（`app/eval`）是「某一天的快照题」，这里是
「连续 180 天的时间外推」，能暴露快照测不出来的问题（卡片赖着不走、两个事件
互相干扰、事件结束后还在报警）。

用法：
    python -m tools.backtest                      # 默认 2026-06-01 ~ 2026-11-18
    python -m tools.backtest --start 2026-09-01   # 只跑后半段（调试用）
    python -m tools.backtest --workers 4          # 并发跑（SQLite 只读，安全）

产物：`project/.tmp/backtest/<stamp>.json`
    {params, days: [{as_of, cards: [{code, dim, value, confidence, verdict}], wall_ms}], summary}

注意：这个脚本只读库，不写业务表；并发只用于压缩等待时间，不影响结果。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from app.core.config import get_settings
from app.diagnose.diagnosis import build_diagnosis

DEFAULT_START = "2026-06-01"
DEFAULT_END = "2026-11-18"
OUT_DIR = Path(__file__).resolve().parent.parent / ".tmp" / "backtest"


def _dates(start: date, end: date) -> list[date]:
    out = []
    cur = start
    while cur <= end:
        out.append(cur)
        cur += timedelta(days=1)
    return out


def _run_day(db_path: str, as_of: date, window: int, max_cards: int) -> dict[str, Any]:
    """跑一天，返回这一天能看到的卡片（只保留判断需要的字段）。"""
    t0 = time.perf_counter()
    try:
        result = build_diagnosis(db_path, as_of=as_of, window_days=window, max_cards=max_cards)
        cards = []
        for card in result.get("cards") or []:
            scope = card.get("scope") or {}
            critic = card.get("critic") or {}
            cards.append(
                {
                    "code": str(card.get("code") or ""),
                    "dim": scope.get("dim"),
                    "value": scope.get("dim_value"),
                    "confidence": card.get("confidence"),
                    "verdict": critic.get("verdict"),
                    "title": card.get("title"),
                }
            )
        return {
            "as_of": as_of.isoformat(),
            "cards": cards,
            "wall_ms": round((time.perf_counter() - t0) * 1000, 1),
            "error": None,
        }
    except Exception as exc:  # 单天失败不该毁掉整轮回放
        return {
            "as_of": as_of.isoformat(),
            "cards": [],
            "wall_ms": round((time.perf_counter() - t0) * 1000, 1),
            "error": f"{type(exc).__name__}: {exc}",
        }


def run(
    db_path: str,
    *,
    start: date,
    end: date,
    window: int = 7,
    max_cards: int = 5,
    workers: int = 1,
) -> dict[str, Any]:
    days = _dates(start, end)
    out: list[dict[str, Any]] = []
    started = time.perf_counter()

    if workers <= 1:
        for i, day in enumerate(days, 1):
            out.append(_run_day(db_path, day, window, max_cards))
            if i % 10 == 0 or i == len(days):
                done = time.perf_counter() - started
                eta = done / i * (len(days) - i)
                print(f"  [{i}/{len(days)}] {day} 已完成，已用 {done:.0f}s，预计还剩 {eta:.0f}s", flush=True)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_run_day, db_path, d, window, max_cards): d for d in days}
            for i, fut in enumerate(as_completed(futures), 1):
                out.append(fut.result())
                if i % 10 == 0 or i == len(days):
                    done = time.perf_counter() - started
                    eta = done / i * (len(days) - i)
                    print(f"  [{i}/{len(days)}] 已完成，已用 {done:.0f}s，预计还剩 {eta:.0f}s", flush=True)
        out.sort(key=lambda item: item["as_of"])

    errors = [item for item in out if item["error"]]
    card_counts = [len(item["cards"]) for item in out]
    by_code: dict[str, int] = {}
    for item in out:
        for card in item["cards"]:
            by_code[card["code"]] = by_code.get(card["code"], 0) + 1

    summary = {
        "days": len(out),
        "errors": len(errors),
        "error_samples": [item["error"] for item in errors[:5]],
        "avg_cards": round(sum(card_counts) / len(card_counts), 2) if card_counts else 0.0,
        "max_cards_per_day": max(card_counts) if card_counts else 0,
        "days_without_card": sum(1 for n in card_counts if n == 0),
        "cards_by_code": dict(sorted(by_code.items(), key=lambda kv: -kv[1])),
        "avg_wall_ms": round(sum(item["wall_ms"] for item in out) / len(out), 1) if out else 0.0,
        "elapsed_s": round(time.perf_counter() - started, 1),
    }
    return {"params": {"db": db_path, "start": start.isoformat(), "end": end.isoformat(),
                       "window": window, "max_cards": max_cards, "workers": workers},
            "days": out, "summary": summary}


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="逐日回放评测（只读，不写业务表）")
    parser.add_argument("--db", default=None, help="库路径，默认用配置里的 DB_PATH")
    parser.add_argument("--start", default=DEFAULT_START)
    parser.add_argument("--end", default=DEFAULT_END)
    parser.add_argument("--window", type=int, default=7)
    parser.add_argument("--max-cards", type=int, default=5)
    parser.add_argument("--workers", type=int, default=1, help="并发天数（只读，安全）")
    parser.add_argument("--json", default=None, help="输出文件，缺省写到 .tmp/backtest/<stamp>.json")
    args = parser.parse_args(argv)

    db_path = args.db or get_settings().db_path
    start = date.fromisoformat(args.start)
    end = date.fromisoformat(args.end)
    if end < start:
        print("结束日不能早于开始日", file=sys.stderr)
        return 2

    print(f"回放 {start} ~ {end}（{(end - start).days + 1} 天），窗口 {args.window} 天，最多 {args.max_cards} 张卡")
    result = run(db_path, start=start, end=end, window=args.window,
                 max_cards=args.max_cards, workers=args.workers)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = Path(args.json) if args.json else OUT_DIR / f"{uuid.uuid4().hex[:8]}.json"
    payload = {"stamp": time.strftime("%Y-%m-%d %H:%M:%S"), **result}
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    s = result["summary"]
    print("\n汇总")
    print(f"  天数 {s['days']}，失败 {s['errors']}，平均 {s['avg_cards']} 张卡/天，"
          f"单日最多 {s['max_cards_per_day']}，无卡天数 {s['days_without_card']}")
    print(f"  平均耗时 {s['avg_wall_ms']:.0f}ms/天，总耗时 {s['elapsed_s']}s")
    print(f"  卡片分布：{s['cards_by_code']}")
    if s["error_samples"]:
        print(f"  失败样例：{s['error_samples']}")
    print(f"  结果已写入 {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
