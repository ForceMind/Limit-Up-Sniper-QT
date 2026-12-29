'新闻驱动 API — 涨停狙击手核心支柱'
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

import polars as pl
from fastapi import APIRouter, Query, Request

from app.services.news_ai import load_analysis as _load_analysis
from app.services.news_dedup import split_sources
from app.services.news_sync import load_news

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/news", tags=["news"])


_HOT_STOCKS_TTL = 60.0
_hot_stocks_cache: dict = {"key": None, "ts": 0.0, "data": None}


def _data_dir(request: Request) -> Path:
    return Path(request.app.state.repo.store.data_dir)


def _read_parquet(path: Path) -> pl.DataFrame:
    if not path.exists():
        return pl.DataFrame()
    try:
        return pl.read_parquet(path)
    except Exception as e:
        logger.warning("读取 parquet 失败 %s: %s", path, e)
        return pl.DataFrame()


@router.get("/sources")
def news_sources():
    """新闻源清单(已启用/待接入)。"""
    from app.services.news_sync import NEWS_SOURCES
    return {"items": [{"id": k, **v} for k, v in NEWS_SOURCES.items()]}


def hot_stocks_data(dd: Path, days: int, limit: int, *, force: bool = False) -> dict:
    """股票新闻热度榜: 近N天 AI 分析中被提及的个股按次数排序(含情绪分布)。force=True 跳过命中。"""
    from datetime import date as _date
    from datetime import timedelta as _td

    cache_key = (str(dd), days, limit)
    now = time.time()
    if (not force and _hot_stocks_cache["data"] is not None and _hot_stocks_cache["key"] == cache_key
            and now - _hot_stocks_cache["ts"] < _HOT_STOCKS_TTL):
        return _hot_stocks_cache["data"]

    ai = _load_analysis(dd)          # 唯一读出口(archive+delta)
    news = load_news(dd)
    if ai.is_empty():
        out = {"items": [], "days": days}
        _hot_stocks_cache.update(key=cache_key, ts=now, data=out)
        return out
    time_by_id: dict[str, str] = {}
    if not news.is_empty():
        for r in news.select(["id", "time"]).to_dicts():
            time_by_id[str(r["id"])] = str(r.get("time") or "")
    cutoff = (_date.today() - _td(days=days)).isoformat()
    agg: dict[str, dict] = {}
    for r in ai.to_dicts():
        t = time_by_id.get(str(r.get("news_id", "")), "")
        if t and t[:10] < cutoff:
            continue
        codes = [c for c in str(r.get("codes", "")).split(",") if c]
        names = [n for n in str(r.get("names", "")).split(",") if n]
        sent = str(r.get("sentiment") or "中性")
        for i, code in enumerate(codes):
            a = agg.setdefault(code, {"code": code, "name": "", "count": 0,
                                      "positive": 0, "negative": 0, "neutral": 0})
            a["count"] += 1
            if i < len(names) and names[i]:
                a["name"] = names[i]
            key = "positive" if sent == "利好" else "negative" if sent == "利空" else "neutral"
            a[key] += 1
    items = sorted(agg.values(), key=lambda x: -x["count"])[:limit]
    out = {"items": items, "days": days}
    _hot_stocks_cache.update(key=cache_key, ts=now, data=out)
    return out


@router.get("/hot_stocks")
def hot_stocks(request: Request, days: int = Query(default=3, ge=1, le=30),
               limit: int = Query(default=20, ge=1, le=50)):
    """股票新闻热度榜: 近N天 AI 分析中被提及的个股按次数排序(含情绪分布)。"""
    return hot_stocks_data(_data_dir(request), days, limit)


@router.get("")
def list_news(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    search: str = Query(default=""),
    sentiment: str = Query(default=""),
    source: str = Query(default=""),
    category: str = Query(default=""),
    analyzed: str = Query(default="", description="yes/no 按AI分析状态筛选"),
):
    """快讯列表 + 合并 AI 分析(涉及个股/情绪/理由)。"""
    dd = _data_dir(request)
    news = load_news(dd)
    if news.is_empty():
        return {"items": [], "total": 0, "analyzed": 0}

    ai = _load_analysis(dd)          # 唯一读出口(archive+delta)
    ai_map: dict[str, dict] = {}
    if not ai.is_empty():
        for r in ai.to_dicts():
            ai_map[str(r.get("news_id", ""))] = r

    # 按时间倒序
    if "time" in news.columns:
        news = news.sort("time", descending=True)

    rows = news.to_dicts()
    # 当日AI分析覆盖率(批D): 后台头部显示, 区分"历史积压未分析"与"今日没跟上"
    from app.services.trade_calendar import cn_now
    _today = cn_now().strftime("%Y-%m-%d")
    today_total = sum(1 for r in rows if str(r.get("time", ""))[:10] == _today)
    today_analyzed = sum(1 for r in rows
                         if str(r.get("time", ""))[:10] == _today and str(r.get("id", "")) in ai_map)
    kw = search.strip()
    if kw:
        rows = [r for r in rows if kw in str(r.get("title", "")) or kw in str(r.get("content", ""))]
    if source.strip():
        rows = [r for r in rows if str(r.get("source", "")) == source.strip()]

    items = []
    analyzed_count = 0
    for r in rows:
        nid = str(r.get("id", ""))
        a = ai_map.get(nid)
        if a:
            analyzed_count += 1
        sent = (a or {}).get("sentiment", "")
        item = {
            "id": nid,
            "time": r.get("time", ""),
            "title": r.get("title", ""),
            "content": r.get("content", ""),
            "source": r.get("source", ""),
            # 多源合并(news_dedup): sources=参与合并的源 key 列表, source_count=家数。
            # 与本接口的 source 口径一致(原始 key, 不做中文映射)。
            "sources": split_sources(r.get("sources"), str(r.get("source") or "")),
            "source_count": int(r.get("source_count") or 1),
            "analyzed": bool(a),
            "sentiment": sent,
            "codes": [c for c in str((a or {}).get("codes", "")).split(",") if c],
            "names": [n for n in str((a or {}).get("names", "")).split(",") if n],
            "reason": (a or {}).get("reason", ""),
            "category": (a or {}).get("category", ""),
        }
        items.append(item)

    if sentiment.strip():
        items = [it for it in items if it["sentiment"] == sentiment.strip()]
    if category.strip():
        items = [it for it in items if it.get("category") == category.strip()]
    if analyzed.strip() == "yes":
        items = [it for it in items if it["analyzed"]]
    elif analyzed.strip() == "no":
        items = [it for it in items if not it["analyzed"]]

    total = len(items)
    page = items[offset: offset + limit]
    return {"items": page, "total": total, "analyzed": analyzed_count,
            "today_total": today_total, "today_analyzed": today_analyzed}


@router.post("/analyze_pending")
def analyze_pending(request: Request, limit: int = Query(default=60, ge=1, le=200)):
    '对库中尚未 AI 分析的新闻批量补跑分析(每次最多 limit 条, 最新优先)'
    from app.services.ai_provider import ai_configured
    from app.services.job_runner import submit_or_run

    if not ai_configured():
        return {"status": "error", "reason": "未配置 AI(DeepSeek), 请在设置页配置"}

    def _run():
        from app.services.news_ai import run_backlog_analysis
        dd = str(_data_dir(request))
        pending, added = run_backlog_analysis(dd, max_batches=1, batch_size=limit)
        return {"status": "ok", "analyzed": added, "pending": max(0, pending - added)}

    return submit_or_run(request, "news_analyze_pending", {"limit": limit}, _run)


@router.post("/sync")
def sync(request: Request):
    '手动拉取最新快讯并做 AI 分析(盘后调度器也会自动做)'
    from app.services.job_runner import submit_or_run

    def _run():
        from app.services.ai_provider import ai_configured
        from app.services.news_ai import analyze_news_batch, persist_analysis
        from app.services.news_sync import fetch_all_sources, sync_news

        dd = str(_data_dir(request))
        total_news = sync_news(dd)
        analyzed = 0
        if ai_configured():
            df = fetch_all_sources(pages=1)
            if not df.is_empty():
                loop = asyncio.new_event_loop()
                try:
                    records = loop.run_until_complete(analyze_news_batch(df.to_dicts()[:80]))
                finally:
                    loop.close()
                analyzed = persist_analysis(dd, records)
        return {"status": "ok", "total_news": total_news, "analyzed": analyzed,
                "ai_enabled": ai_configured()}

    return submit_or_run(request, "news_sync", {}, _run)
