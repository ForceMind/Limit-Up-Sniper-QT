'市场宽度'
from __future__ import annotations

import logging
import re as _re
import time

logger = logging.getLogger(__name__)

_cache: dict = {}
# market_regime(days=10)先缓存后, breadth(days=60)在TTL内错拿10日结果

_DATE_RE = _re.compile(r"^\d{4}-\d{2}-\d{2}$")


def market_breadth(repo, days: int = 60, as_of: str | None = None, *, force: bool = False) -> list[dict]:
    '近N交易日全市场宽度序列'
    if as_of is not None and not _DATE_RE.match(as_of):
        raise ValueError(f"as_of 非法(需 YYYY-MM-DD): {as_of!r}")
    if as_of is None:
        now = time.time()
        ent = None if force else _cache.get(int(days))     # force: SWR 后台刷新, 跳过命中重算并写回
        if ent is not None and now - ent[0] < 300:
            return ent[1]
    # as_of 已过正则校验(仅 \d{4}-\d{2}-\d{2}), 拼进 SQL 安全(无注入面)。
    upper_bound = f"AND date <= '{as_of}'" if as_of else ""
    try:
        rows = repo.execute_all(f"""
            WITH recent_dates AS (
              SELECT DISTINCT date FROM kline_daily WHERE 1=1 {upper_bound}
              ORDER BY date DESC LIMIT {int(days) + 5}
            ),
            k AS (
              SELECT date, symbol, close FROM kline_daily
              WHERE date >= (SELECT MIN(date) FROM recent_dates) {upper_bound}
            ),
            chg AS (
              SELECT date, symbol,
                     close / LAG(close) OVER (PARTITION BY symbol ORDER BY date) - 1 AS pct
              FROM k
            )
            SELECT date,
                   COUNT(*) AS total,
                   SUM(CASE WHEN pct > 0 THEN 1 ELSE 0 END) AS up,
                   SUM(CASE WHEN pct < 0 THEN 1 ELSE 0 END) AS down,
                   SUM(CASE WHEN pct > 0.098 THEN 1 ELSE 0 END) AS limit_up,
                   SUM(CASE WHEN pct < -0.098 THEN 1 ELSE 0 END) AS limit_down,
                   AVG(pct) AS avg_chg,
                   MEDIAN(pct) AS median_chg
            FROM chg WHERE pct IS NOT NULL
            GROUP BY date ORDER BY date DESC LIMIT {int(days)}
        """)
    except Exception as e:
        logger.warning("market_breadth 查询失败: %s", e)
        return []
    out = []
    adl = 0.0
    for r in reversed(rows):   # 时间正序累计ADL
        net = int(r[2]) - int(r[3])
        adl += net
        out.append({"date": str(r[0]), "total": int(r[1]), "up": int(r[2]),
                    "down": int(r[3]), "limit_up": int(r[4]), "limit_down": int(r[5]),
                    "avg_chg": round(float(r[6] or 0) * 100, 3),
                    "median_chg": round(float(r[7] or 0) * 100, 3),
                    "net_advances": net, "adl": adl})
    # 剔除"盘中未收盘完整"的薄数据日: 今日EOD前 kline_daily 只有实时同步的少数股票
    # (如 total=4), 会把市场宽度显示和 regime 判定带偏。剔除 total 远低于窗口典型值的日。
    if out:
        max_total = max(d["total"] for d in out)
        floor = max(50, int(max_total * 0.3))
        filtered = [d for d in out if d["total"] >= floor]
        if filtered:                       # 保护: 全被剔除时(如全库只有薄数据)保留原样
            out = filtered
    if as_of is None:
        _cache[int(days)] = (now, out)
    return out


def market_regime(repo, as_of: str | None = None, *, force: bool = False) -> dict:
    """当前(或 `as_of` 指定的历史某天)市场环境判定: 近5日中位涨跌/涨跌比。"""
    b = market_breadth(repo, days=10, as_of=as_of, force=force)
    if not b:
        return {"regime": "unknown"}
    recent = b[-5:]
    med = sum(x["median_chg"] for x in recent) / len(recent)
    ratio = sum(x["up"] for x in recent) / max(1, sum(x["down"] for x in recent))
    regime = "strong" if med > 0 and ratio > 1 else ("weak" if med < 0 and ratio < 1 else "neutral")
    return {"regime": regime, "median_chg_5d": round(med, 3), "up_down_ratio_5d": round(ratio, 2),
            "latest": b[-1]}


def market_regime_series(repo, start: str, end: str) -> list[dict]:

    if not _DATE_RE.match(start) or not _DATE_RE.match(end):
        raise ValueError(f"start/end 非法(需 YYYY-MM-DD): start={start!r} end={end!r}")
    try:
        rows = repo.execute_all(
            "SELECT DISTINCT date FROM kline_daily WHERE date >= ? AND date <= ? "
            "ORDER BY date", [start, end])
    except Exception as e:
        logger.warning("market_regime_series 查询交易日列表失败: %s", e)
        return []
    out = []
    for (d,) in rows:
        day = str(d)
        reg = market_regime(repo, as_of=day)
        out.append({"date": day, **reg})
    return out
