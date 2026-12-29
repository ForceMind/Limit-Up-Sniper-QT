'新闻 AI 因子'
from __future__ import annotations

import logging
import time

import polars as pl

logger = logging.getLogger(__name__)

_CACHE: dict = {"df": None, "ts": 0.0, "dir": ""}
_TTL = 300.0

_SENT_SIGN = {"利好": 1.0, "利空": -1.0, "中性": 0.2}


def news_daily_features(data_dir) -> pl.DataFrame:
    """全量 (date, symbol, news_score, news_count)。空数据返回空DF。"""
    dd = str(data_dir)
    now = time.time()
    if _CACHE["df"] is not None and _CACHE["dir"] == dd and now - _CACHE["ts"] < _TTL:
        return _CACHE["df"]

    try:
        from app.services.news_ai import load_analysis
        from app.services.news_sync import load_news
        ai = load_analysis(data_dir)      # 唯一读出口(archive+delta)
        if ai.is_empty():
            return pl.DataFrame()
        news = load_news(data_dir)   # archive+delta 合并(梳理P2)
    except Exception as e:
        logger.warning("news features 读取失败: %s", e)
        return pl.DataFrame()

    # news_id → 日期(取新闻时间;缺失回退分析时间列若有)
    tmap = {}
    if not news.is_empty() and "id" in news.columns and "time" in news.columns:
        for r in news.select(["id", "time"]).to_dicts():
            tmap[str(r["id"])] = str(r.get("time") or "")[:10]

    rows = []
    for r in ai.to_dicts():
        d = tmap.get(str(r.get("news_id", "")), "") or str(r.get("time") or "")[:10]
        if not d or not d[0].isdigit():
            continue
        sign = _SENT_SIGN.get(str(r.get("sentiment") or "中性"), 0.0)
        # AI 相关度评分加权: 无score(旧prompt None)/score=0(显式低相关)均不贡献方向分,
        # 只让高相关新闻驱动因子(advisor: unknown=no signal, 与低相关一致; 别让None盖过score0)。
        sc = r.get("score")
        try:
            importance = float(sc) if sc is not None else 0.0
        except (TypeError, ValueError):
            importance = 0.0
        w = sign * importance
        for code in str(r.get("codes", "")).split(","):
            code = code.strip()
            if code:
                rows.append({"date": d, "symbol": code[:6], "w": w})
    if not rows:
        return pl.DataFrame()
    df = (
        pl.DataFrame(rows)
        .group_by(["date", "symbol"])
        .agg([pl.col("w").sum().alias("news_score"), pl.len().alias("news_count")])
    )
    _CACHE.update(df=df, ts=now, dir=dd)
    logger.info("news features: %d (date,symbol) 组, 日期 %s ~ %s",
                df.height, df["date"].min(), df["date"].max())
    return df


def news_window_scores(data_dir, as_of: str, window_days: int = 3) -> dict[str, dict]:
    """截至 as_of(含)近 window_days 天的聚合: {symbol: {score, count}}。

    时间衰减: 距今 k 天权重 1/(1+k)。无数据返回 {} —— 调用方回退纯因子。
    """
    df = news_daily_features(data_dir)
    if df.is_empty():
        return {}
    from datetime import date as _d
    from datetime import timedelta as _td
    try:
        end = _d.fromisoformat(as_of)
    except ValueError:
        return {}
    days = [(end - _td(days=k)).isoformat() for k in range(window_days)]
    sub = df.filter(pl.col("date").is_in(days))
    if sub.is_empty():
        return {}
    out: dict[str, dict] = {}
    for r in sub.to_dicts():
        k = (end - _d.fromisoformat(r["date"])).days
        decay = 1.0 / (1.0 + k)
        a = out.setdefault(r["symbol"], {"score": 0.0, "count": 0})
        a["score"] += float(r["news_score"]) * decay
        a["count"] += int(r["news_count"])
    return out
