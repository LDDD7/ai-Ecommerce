"""诊断卡出口前的硬门槛（gate）。

为什么要有这一层：回测（`tools.backtest`）发现卡片精度只有 21%——大量卡
「方向对、根因错」，还有一批在完全不该报的时段报出来（7 月没有促销日却报
「大促后透支」）。Critic 是在卡生成之后做「反驳」，它不掌握「这个时段到底有
没有促销」「这个 SKU 这周有没有足够评价」这类外部事实，所以需要一层只读的
硬门槛：不满足就直接不出卡，而不是降一点置信度继续展示。

三条门槛（都由 180 天回测驱动，参数写死在这里，改之前先跑回测）：

1. `R7 大促后透支`：**近 10 天**促销日 < 3 天 → 不出。没有大促就没有「透支」。
   窗口只取 10 天而不是 21 天：7 月初离 618 已过 10 天，用 21 天会把 618 的
   促销日算进来，于是 7 月 1~9 号仍能报出 R7（回测里 9 张全错）。
2. `R6 差评爆发`：单 SKU 近 7 天评价数 < 30 → 不出。稀疏评价上的差评率是噪声
   （回测里 65 张 R6 卡命中 0）。
3. `R8 竞争/流量下滑`：曝光跌幅必须显著大于点击率跌幅（≥2 倍），否则更可能是
   主图/素材问题（R2），不出 R8。

边界：只读库、不改卡内容；返回被拦下的原因，交给 `meta.guard` 展示，
让「没出卡」也有据可查。
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable

PROMO_LOOKBACK_DAYS = 10
PROMO_MIN_DAYS = 3
R6_MIN_REVIEWS = 30
R6_LOOKBACK_DAYS = 7
R8_TRAFFIC_RATIO = 2.0
# 主证据门槛：结论指向哪个指标，卡片就必须带着那个指标的足够跌幅/升幅。
# 回测里 R8 的 24 张误判卡全是「只有详情页 UV 跌 20%」——没有曝光证据却报
# 「竞争加剧」，所以要按根因检查主证据，而不是只检查「有没有证据」。
# R2 必须有点击率证据、R5 必须有 roi 证据：这两条来自误判卡证据级归因
# （`.tmp/fp_analysis.md`），合计砍掉 41 张误判、0 张真卡。
PRIMARY_MIN_MOVE: dict[str, float] = {
    "R3": 0.30,  # 断货率至少抬 30%
    "R4": 0.15,  # 退货率至少抬 15 个百分点（小数 0.15）
    "R8": 0.20,  # 曝光至少跌 20%——15% 太松：18 张误判卡全落在 15.3%~21.1%，
    #             11 张真卡全部 ≥20%（证据级归因见 .tmp/fp_analysis.md）
}
# R4 的退路：没有退货率证据时，退款率至少要涨这么多（+50%）才认。
PRIMARY_MIN_MOVE_REFUND = 0.50
# 分流：曝光与点击率都要跌，且跌幅差 ≥2 倍，才改判。两边都只跌一点点时
# 说明不了是谁的问题，宁可保持原判（改判也是「有依据的改判」）。
RECLASSIFY_RATIO = 2.0
RECLASSIFY_MIN_MOVE = 0.15
# 出卡置信度门槛：低于门槛的卡不进版面。
# 少数根因（R4 尺码、R8 流量、R7 大促）证据天然弱一些——它们的主证据是
# 低频事件（退货/曝光/促销日），置信度分布整体偏低，单独给低一点的门槛。
# 这组数字来自 171 天回测的两轮网格搜索：精度 54%、误报 0.26 张/天、检出 7/10。
# R4 抬到 0.45 砍 4 张误判（0.40 时 R4 是最大的误判来源）；R10 抬到 0.60 再砍 3 张；
# 两者都不伤检出。再抬 R4 到 0.50 会丢掉 R4 事件本身（检出 7→6），不做。
MIN_CONFIDENCE = 0.58
MIN_CONFIDENCE_BY_CODE: dict[str, float] = {
    "R4": 0.45,
    "R8": 0.45,
    "R7": 0.50,
    "R10": 0.60,
}


def publish_floor(code: str) -> float:
    """某个根因的「出卡」置信度门槛（对最终展示的置信度生效）。"""
    return MIN_CONFIDENCE_BY_CODE.get(str(code or ""), MIN_CONFIDENCE)

SEEN_DDL = """
CREATE TABLE IF NOT EXISTS diagnosis_seen (
    card_key   TEXT PRIMARY KEY,
    code       TEXT NOT NULL,
    dim        TEXT NOT NULL,
    value      TEXT NOT NULL,
    last_as_of TEXT NOT NULL
)
"""


def ensure_schema(db_path: str | Path) -> None:
    with _conn(db_path) as conn:
        conn.executescript(SEEN_DDL)


def card_key(card: dict[str, Any]) -> str:
    scope = card.get("scope") or card
    dim = scope.get("dim") or ""
    value = str(scope.get("dim_value") or "")
    return f"{card.get('code')}|{dim}|{value}"


def has_history(db_path: str | Path) -> bool:
    """库里有没有「昨天/更早」的卡片记录。全新库第一次跑时不做确认，否则首屏空白。"""
    try:
        with _conn(db_path) as conn:
            row = conn.execute("SELECT 1 FROM diagnosis_seen LIMIT 1").fetchone()
        return row is not None
    except sqlite3.OperationalError:
        return False


def previous_keys(db_path: str | Path, as_of: date) -> set[str]:
    """昨天出现过、或今天已经出过的卡片 key。

    把「今天」也算进来是为了幂等：同一天第二次调用不应该因为
    「今天还没记录」而把卡撤掉。
    """
    stamps = (as_of.isoformat(), (as_of - timedelta(days=1)).isoformat())
    try:
        with _conn(db_path) as conn:
            rows = conn.execute(
                "SELECT card_key FROM diagnosis_seen WHERE last_as_of IN (?, ?)", stamps
            ).fetchall()
    except sqlite3.OperationalError:
        return set()
    return {row["card_key"] for row in rows}


def record_seen(db_path: str | Path, as_of: date, cards: list[dict[str, Any]]) -> None:
    """记下今天展示出去的卡，供明天判断「是不是还在」。"""
    if not cards:
        return
    ensure_schema(db_path)
    stamp = as_of.isoformat()
    with _conn(db_path) as conn:
        for card in cards:
            scope = card.get("scope") or {}
            conn.execute(
                """
                INSERT INTO diagnosis_seen (card_key, code, dim, value, last_as_of)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(card_key) DO UPDATE SET last_as_of = excluded.last_as_of
                """,
                (
                    card_key(card),
                    str(card.get("code") or ""),
                    str(scope.get("dim") or ""),
                    str(scope.get("dim_value") or ""),
                    stamp,
                ),
            )


def _conn(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def promo_days(db_path: str | Path, as_of: date, *, lookback: int = PROMO_LOOKBACK_DAYS) -> int:
    """近 `lookback` 天里有几天是促销日（含当天）。"""
    start = (as_of - timedelta(days=lookback - 1)).isoformat()
    with _conn(db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM dim_date WHERE is_promo = 1 AND dt BETWEEN ? AND ?",
            (start, as_of.isoformat()),
        ).fetchone()
    return int(row[0] or 0)


def review_count(db_path: str | Path, sku_id: str, as_of: date, *, lookback: int = R6_LOOKBACK_DAYS) -> int:
    start = (as_of - timedelta(days=lookback - 1)).isoformat()
    with _conn(db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM fact_reviews WHERE sku_id = ? AND dt BETWEEN ? AND ?",
            (str(sku_id), start, as_of.isoformat()),
        ).fetchone()
    return int(row[0] or 0)


def _delta(card: dict[str, Any], metric: str) -> float | None:
    """取证据里某个指标的变化率（小数，-0.5 = -50%）。"""
    for item in card.get("evidence") or []:
        if item.get("metric") == metric:
            value = item.get("delta_pct")
            if value is None:
                return None
            return float(value)
    return None


def _scope(card: dict[str, Any]) -> tuple[str | None, str | None]:
    scope = card.get("scope") or {}
    return scope.get("dim"), scope.get("dim_value")


def _ctr_delta(card: dict[str, Any]) -> float | None:
    """点击率变化：有直接的 ctr 证据就用它，否则用点击/曝光两个变化率推。

    卡片的证据是「贡献较大的几个指标」，常常没有 ctr 这一行（7 月那两张卡
    只带了 clicks / detail_uv / impressions / gmv），但点击和曝光都在，
    点击率变化就能算：(1+clicks%) / (1+imp%) - 1。
    """
    direct = _delta(card, "ctr")
    if direct is not None:
        return direct
    clicks = _delta(card, "clicks")
    impressions = _delta(card, "impressions")
    if clicks is None or impressions is None or impressions <= -1:
        return None
    return (1.0 + clicks) / (1.0 + impressions) - 1.0


def reclassify(cards: Iterable[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """R2 / R8 分流：用「曝光 vs 点击率谁跌得多」改判，返回（卡, 改判记录）。

    依据是两者的定义差：流量下滑（R8）是曝光先掉、点击率基本不动；
    素材衰减（R2）是曝光不变、点击率掉。回测里 7 月那次 20 个 SKU 曝光
    -39%、点击率只 -5%，系统却全判 R2——曝光证据就在同一张卡里，只是没被用上。
    """
    out: list[dict[str, Any]] = []
    changes: list[dict[str, Any]] = []
    for card in cards:
        code = str(card.get("code") or "")
        if code not in ("R2", "R8"):
            out.append(card)
            continue
        imp = _delta(card, "impressions")
        ctr = _ctr_delta(card)
        if imp is None or ctr is None or imp >= 0 or ctr >= 0:
            out.append(card)
            continue
        if max(abs(imp), abs(ctr)) < RECLASSIFY_MIN_MOVE:
            out.append(card)
            continue
        target = code
        if abs(imp) >= RECLASSIFY_RATIO * abs(ctr):
            target = "R8"
        elif abs(ctr) >= RECLASSIFY_RATIO * abs(imp):
            target = "R2"
        if target == code:
            out.append(card)
            continue
        updated = dict(card)
        updated["code"] = target
        updated["title"] = title_of(target)
        out.append(updated)
        changes.append(
            {
                "card_id": card.get("card_id"),
                "from": code,
                "to": target,
                "impressions": round(imp, 4),
                "ctr": round(ctr, 4),
            }
        )
    return out, changes


def title_of(code: str) -> str:
    """避免在这里再抄一份根因中文名。"""
    from app.diagnose.hypothesis import CODE_TITLES

    return CODE_TITLES.get(code, code)


def check(
    card: dict[str, Any],
    *,
    db_path: str | Path,
    as_of: date,
    promo: int | None = None,
) -> str | None:
    """返回拒绝原因；通过返回 None。"""
    code = str(card.get("code") or "")
    dim, value = _scope(card)
    confidence = float(card.get("confidence") or 0.0)
    floor = MIN_CONFIDENCE_BY_CODE.get(code, MIN_CONFIDENCE)
    if confidence < floor:
        return f"置信度 {confidence:.2f} 低于 {code or '该根因'} 的出卡门槛 {floor:.2f}"

    if code == "R7":
        days = promo_days(db_path, as_of) if promo is None else promo
        if days < PROMO_MIN_DAYS:
            return f"近 {PROMO_LOOKBACK_DAYS} 天只有 {days} 天促销，无法构成「大促透支」"

    if code == "R6":
        if dim == "sku_id" and value:
            n = review_count(db_path, str(value), as_of)
            if n < R6_MIN_REVIEWS:
                return f"近 {R6_LOOKBACK_DAYS} 天只有 {n} 条评价，样本太少"

    if code == "R8":
        imp = _delta(card, "impressions")
        ctr = _delta(card, "ctr")
        # R8 是「流量/竞争」结论，必须有曝光证据。只看详情页 UV 或点击量下跌就报
        # 「竞争加剧」，会把单 SKU 一周的正常波动（detail_uv ±20%）当成竞争——
        # 回测里 R6 事件期间 24 张 R8 误判卡全是这一类。
        if imp is None:
            return "卡片里没有曝光证据，无法把下滑归因到流量/竞争"
        if abs(imp) < PRIMARY_MIN_MOVE["R8"]:
            return f"曝光只变化 {imp:.1%}，不到 {PRIMARY_MIN_MOVE['R8']:.0%}，不足以说明流量下滑"
        if ctr is not None and imp < 0 and ctr < 0:
            if abs(imp) < R8_TRAFFIC_RATIO * abs(ctr):
                return (
                    "点击率跌幅与曝光跌幅相当（曝光 "
                    f"{imp:.0%} / 点击率 {ctr:.0%}），更像素材问题而不是流量问题"
                )

    if code == "R5":
        # R5 是「投放 ROI 恶化」。花费涨、点击贵，都不等于 ROI 恶化——回测里 43
        # 张 R5 卡中主指标是 ad_spend/cpc 的 23 张全错，且没有一条 roi 证据。
        roi = _delta(card, "roi")
        if roi is None:
            return "卡片里没有 roi 证据，花费/点击成本上涨不等于投放 ROI 恶化"
        if roi > 0:
            return f"roi 是上升的（{roi:+.1%}），不构成投放恶化"

    if code == "R2":
        # R2 是「主图素材衰减」：必须看到点击率下滑。只有曝光/成交下滑归因到
        # 素材上，是把流量问题当成素材问题。
        ctr = _delta(card, "ctr")
        if ctr is None:
            return "卡片里没有点击率证据，无法把下滑归因到素材"

    if code == "R3":
        stock = _delta(card, "stockout_rate")
        if stock is None:
            return "卡片里没有断货率证据，无法把下滑归因到断货"
        if stock < PRIMARY_MIN_MOVE["R3"]:
            return f"断货率只上升 {stock:.1%}，不足以解释成交下滑"

    if code == "R4":
        # 尺码/描述问题既可能表现为退货率抬升，也可能只体现为退款率暴涨
        # （合成库里 R4 事件的主证据就是 refund_rate +221%），两者取其一即可。
        ret = _delta(card, "return_rate")
        refund = _delta(card, "refund_rate")
        if (ret is not None and ret >= PRIMARY_MIN_MOVE["R4"]) or (
            refund is not None and refund >= PRIMARY_MIN_MOVE_REFUND
        ):
            return None
        detail = []
        if ret is not None:
            detail.append(f"退货率 {ret:+.1%}")
        if refund is not None:
            detail.append(f"退款率 {refund:+.1%}")
        seen = "、".join(detail) or "没有退货率/退款率证据"
        return f"{seen}，不足以说明尺码/描述问题"

    return None


def apply(
    cards: Iterable[dict[str, Any]],
    *,
    db_path: str | Path,
    as_of: date,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """过一遍门槛。返回（保留的卡, 被拦下的记录, 统计）。"""
    promo = promo_days(db_path, as_of)
    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    by_code: dict[str, int] = {}
    for card in cards:
        reason = check(card, db_path=db_path, as_of=as_of, promo=promo)
        if reason is None:
            kept.append(card)
            continue
        dim, value = _scope(card)
        dropped.append({"dim": dim, "value": str(value), "code": card.get("code"), "reason": reason})
        code = str(card.get("code") or "")
        by_code[code] = by_code.get(code, 0) + 1
    meta = {
        "enabled": True,
        "promo_days": promo,
        "dropped": len(dropped),
        "by_code": by_code,
        "rules": {
            "R7_promo_min_days": PROMO_MIN_DAYS,
            "R6_min_reviews": R6_MIN_REVIEWS,
            "R8_traffic_ratio": R8_TRAFFIC_RATIO,
        },
    }
    return kept, dropped, meta
