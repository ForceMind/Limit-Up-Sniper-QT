'资金偏离度分析(CapMap移植, 队列#7)'
from __future__ import annotations

import logging
import time

logger = logging.getLogger(__name__)
_cache: dict = {"data": None, "ts": 0.0, "days": 0}


def divergence_ranking(repo, days: int = 5, top: int = 20, *, force: bool = False) -> dict:
    """近N日偏离度排行: 个股累计涨跌 - 市场中位, 按成交额加权。"""
    now = time.time()
    if not force and _cache["data"] is not None and _cache["days"] == days and now - _cache["ts"] < 300:
        return _cache["data"]
    try:
        rows = repo.execute_all(f"""
            WITH recent AS (
              SELECT symbol, date, close, amount,
                     ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) rn
              FROM kline_daily
            ),
            span AS (
              SELECT symbol,
                     MAX(CASE WHEN rn=1 THEN close END) AS c_now,
                     MAX(CASE WHEN rn={days} THEN close END) AS c_then,
                     AVG(amount) AS avg_amt
              FROM recent WHERE rn <= {days} GROUP BY symbol
            )
            SELECT symbol, (c_now/c_then - 1)*100 AS ret, avg_amt
            FROM span WHERE c_then > 0 AND c_now > 0
        """)
    except Exception:
        # 不再回 {"up":[],"down":[]} 冒充"没有吸筹/出货": 唯一调用方 /api/quant/divergence
        # 把异常转成 503(user_bff.common.unavailable)。失败不进下面的缓存。
        logger.warning("divergence 查询失败", exc_info=True)
        raise
    if not rows:
        return {"up": [], "down": [], "median_ret": None, "days": days}
    rets = sorted(r[1] for r in rows)
    median = rets[len(rets) // 2]
    # 股票名称(用户端只显示代码看不懂是谁 —— 批E2): instruments 一次查全, 查不到留空
    names: dict[str, str] = {}
    try:
        for sym, nm in repo.execute_all("SELECT symbol, name FROM instruments"):
            names[str(sym)] = nm or ""
            names[str(sym).split(".")[0]] = nm or ""
    except Exception:
        pass
    items = [{"code": r[0], "name": names.get(str(r[0]), ""),
              "ret": round(r[1], 2), "excess": round(r[1] - median, 2),
              "avg_amount": round(float(r[2] or 0) / 1e8, 2)} for r in rows]
    # 大成交额(前30%)才算主力级
    amt_thr = sorted((x["avg_amount"] for x in items), reverse=True)[max(0, int(len(items) * 0.3))] if items else 0
    big = [x for x in items if x["avg_amount"] >= amt_thr]
    up = sorted([x for x in big if x["excess"] > 0], key=lambda x: -x["excess"])[:top]
    down = sorted([x for x in big if x["excess"] < 0], key=lambda x: x["excess"])[:top]
    out = {"up": up, "down": down, "median_ret": round(median, 2), "days": days}
    _cache.update(data=out, ts=now, days=days)
    return out
