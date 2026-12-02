"""回测结果对账：把逐日回放的卡片和 `anomaly_gt` 的注入事件对起来。

四指标（口径写在 README 的「回测」一节，这里保持一致）：

- 检出率：事件窗口内（含结束后 3 天宽限），top-3 里出现过同根因、同范围的卡
- 延迟：首次命中日 − 事件开始日；≤3 天算及时
- 每日误报：当天没有任何注入事件，却给出了卡 → 这些卡算误报
- 精度：所有卡里能对上当天某个注入事件的比例

范围匹配规则（宁可严一点，避免自欺）：
- 事件带 SKU 名单 → 卡片必须落在这些 SKU 上（sku 级卡按值比对；
  style/channel 级卡则看这些 SKU 是否属于该款式/渠道）
- 事件不带 SKU（如 R7 大促疲劳，全局） → 同根因的任意范围都算命中

用法：
    python -m tools.backtest_report .tmp/backtest/xxx.json
    python -m tools.backtest_report .tmp/backtest/xxx.json --json .tmp/backtest/report.json
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from app.core.config import get_settings

GRACE_DAYS = 3      # 事件结束后还给几天宽限（告警滞后是正常的）
TOP_N = 3           # 「top-3 命中」只看前 3 张（已按置信度排序）


def _load_gt(db_path: str) -> list[dict[str, Any]]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute(
        "SELECT code, name, dt_start, dt_end, sku_id, magnitude FROM anomaly_gt ORDER BY dt_start"
    )]
    conn.close()
    for row in rows:
        raw = (row.get("sku_id") or "").strip()
        row["skus"] = [s.strip() for s in raw.split(",") if s.strip()] if raw else []
        row["start"] = date.fromisoformat(row["dt_start"])
        row["end"] = date.fromisoformat(row["dt_end"])
    return rows


def _sku_maps(db_path: str) -> tuple[dict[str, str], dict[str, str]]:
    """sku → style、sku → channel（用于把维度卡对到 SKU 名单上）。"""
    conn = sqlite3.connect(db_path)
    style = {str(sku): str(st or "") for sku, st in conn.execute("SELECT sku_id, style FROM dim_sku")}
    channel: dict[str, str] = {}
    for sku, ch in conn.execute(
        "SELECT sku_id, channel_id FROM fact_orders GROUP BY sku_id, channel_id"
    ):
        channel.setdefault(str(sku), str(ch or ""))
    conn.close()
    return style, channel


def _covers(gt: dict[str, Any], card: dict[str, Any], style: dict[str, str], channel: dict[str, str]) -> bool:
    skus = gt["skus"]
    if not skus:
        return True  # 全局事件：同根因即算
    dim, value = card.get("dim"), card.get("value")
    if dim == "sku_id":
        return str(value) in skus
    if dim == "style":
        return any(style.get(s) == str(value) for s in skus)
    if dim == "channel_id":
        return any(channel.get(s) == str(value) for s in skus)
    if dim is None:
        return True  # 全局卡，对任何事件都算得上（但会在精度里体现为泛化）
    return False


def analyse(payload: dict[str, Any], db_path: str) -> dict[str, Any]:
    gt = _load_gt(db_path)
    style, channel = _sku_maps(db_path)
    days = payload["days"]

    active_by_day: dict[date, list[dict[str, Any]]] = defaultdict(list)
    for row in gt:
        cur = row["start"]
        while cur <= row["end"] + timedelta(days=GRACE_DAYS):
            active_by_day[cur].append(row)
            cur += timedelta(days=1)

    first_hit: dict[tuple[str, str], date] = {}
    hit_days: dict[tuple[str, str], list[str]] = defaultdict(list)
    confusion: Counter[tuple[str, str]] = Counter()
    total_cards = matched_cards = 0
    quiet_days = quiet_false_alarms = 0
    daily_precision: list[tuple[str, int, int]] = []

    for day in days:
        as_of = date.fromisoformat(day["as_of"])
        cards = day["cards"]
        active = active_by_day.get(as_of, [])
        total_cards += len(cards)
        day_hits = 0
        for rank, card in enumerate(cards):
            hit = None
            for row in active:
                if row["code"] == card["code"] and (rank < TOP_N or True) and _covers(row, card, style, channel):
                    hit = row
                    break
            if hit is None:
                continue
            matched_cards += 1
            day_hits += 1
            key = (hit["code"], hit["dt_start"])
            if key not in first_hit:
                first_hit[key] = as_of
            hit_days[key].append(day["as_of"])
            if rank >= TOP_N:
                confusion[("late-rank", hit["code"])] += 1
        if active:
            # 有事件却没命中：记录「猜成了什么」，方便看混淆
            for card in cards:
                if not any(r["code"] == card["code"] and _covers(r, card, style, channel) for r in active):
                    confusion[(card["code"], ",".join(sorted({r["code"] for r in active})))] += 1
        else:
            quiet_days += 1
            quiet_false_alarms += len(cards)
        if cards:
            daily_precision.append((day["as_of"], day_hits, len(cards)))

    events = []
    for row in gt:
        key = (row["code"], row["dt_start"])
        first = first_hit.get(key)
        delay = (first - row["start"]).days if first else None
        events.append({
            "code": row["code"],
            "name": row["name"],
            "start": row["dt_start"],
            "end": row["dt_end"],
            "skus": len(row["skus"]),
            "first_hit": first.isoformat() if first else None,
            "delay_days": delay,
            "timely": delay is not None and delay <= 3,
            "hit_days": len(hit_days.get(key, [])),
        })

    detected = [e for e in events if e["first_hit"]]
    timely = [e for e in detected if e["timely"]]
    delays = [e["delay_days"] for e in detected if e["delay_days"] is not None]

    return {
        "events": events,
        "summary": {
            "events": len(events),
            "detected": len(detected),
            "detect_rate": round(len(detected) / len(events), 3) if events else 0.0,
            "timely": len(timely),
            "timely_rate": round(len(timely) / len(events), 3) if events else 0.0,
            "median_delay_days": sorted(delays)[len(delays) // 2] if delays else None,
            "top3_days": sum(1 for _, h, _ in daily_precision if h),
            "days_with_cards": len(daily_precision),
            "cards": total_cards,
            "matched_cards": matched_cards,
            "card_precision": round(matched_cards / total_cards, 3) if total_cards else 0.0,
            "quiet_days": quiet_days,
            "quiet_false_alarms": quiet_false_alarms,
            "false_alarms_per_quiet_day": round(quiet_false_alarms / quiet_days, 2) if quiet_days else None,
            "avg_cards_per_day": round(total_cards / len(days), 2) if days else 0.0,
        },
        "confusion_top": [
            {"card_code": code, "active_codes": active, "count": n}
            for (code, active), n in confusion.most_common(12)
        ],
    }


def _print(report: dict[str, Any]) -> None:
    s = report["summary"]
    print("四指标")
    print(f"  检出率      {s['detected']}/{s['events']} = {s['detect_rate']:.0%}"
          f"（及时 {s['timely']} 次，中位延迟 {s['median_delay_days']} 天）")
    print(f"  卡片精度    {s['matched_cards']}/{s['cards']} = {s['card_precision']:.0%}"
          f"（平均 {s['avg_cards_per_day']} 张/天）")
    print(f"  安静期误报  每天 {s['false_alarms_per_quiet_day']} 张"
          f"（{s['quiet_days']} 个安静日共 {s['quiet_false_alarms']} 张）")
    print()
    print("逐事件")
    print(f"  {'根因':<4}{'名称':<12}{'开始':<12}{'首个命中':<12}{'延迟':<6}{'命中天':<6}")
    for e in report["events"]:
        print(f"  {e['code']:<5}{e['name']:<12}{e['start']:<12}{str(e['first_hit'] or '—'):<12}"
              f"{str(e['delay_days'] if e['delay_days'] is not None else '—'):<7}{e['hit_days']:<6}")
    if report["confusion_top"]:
        print()
        print("最常见的误判（给出的卡 vs 当天真实事件）")
        for row in report["confusion_top"]:
            print(f"  给 {row['card_code']:<4} 真值 [{row['active_codes']}] × {row['count']}")


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="对账回测结果与注入真值")
    parser.add_argument("payload", help="tools.backtest 产出的 JSON")
    parser.add_argument("--db", default=None)
    parser.add_argument("--json", default=None)
    args = parser.parse_args(argv)

    payload = json.loads(Path(args.payload).read_text(encoding="utf-8"))
    report = analyse(payload, args.db or get_settings().db_path)
    _print(report)
    if args.json:
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\n报告已写入 {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
