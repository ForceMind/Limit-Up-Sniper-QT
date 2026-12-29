from __future__ import annotations

import asyncio

from app.api.remote.tasks import Ctx, register


def _run_async(coro):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@register("news_sync")
def news_sync(c: Ctx) -> dict:
    # 与 api/news.py 的 `POST /sync` **逐行等价**(仅 `_data_dir(request)` →
    # `c.dd`, `await` 换成自建事件循环跑到底)——手动拉取最新快讯并做AI分析。
    from app.services.ai_provider import ai_configured
    from app.services.news_ai import analyze_news_batch, persist_analysis
    from app.services.news_sync import fetch_all_sources, sync_news

    dd = str(c.dd)
    total_news = sync_news(dd)

    analyzed = 0
    ai_on = ai_configured()
    if ai_on:
        df = fetch_all_sources(pages=1)
        if not df.is_empty():
            records = _run_async(analyze_news_batch(df.to_dicts()[:80]))
            analyzed = persist_analysis(dd, records)

    return {"task": c.task, "status": "ok", "total_news": total_news,
            "analyzed": analyzed, "ai_enabled": ai_on}


@register("news_analyze_pending")
def news_analyze_pending(c: Ctx) -> dict:
    # 与 api/news.py 的 `POST /analyze_pending` **逐行等价**——对库中尚未AI
    # 分析的新闻批量补跑(最多 limit 条, 最新优先)。
    import polars as pl

    from app.services.ai_provider import ai_configured
    from app.services.news_ai import analyze_news_batch, load_analysis, persist_analysis
    from app.services.news_sync import load_news

    try:
        limit = max(1, min(200, int(c.q("limit", 60))))
    except (TypeError, ValueError):
        limit = 60

    if not ai_configured():
        return {"task": c.task, "status": "error",
                "reason": "未配置 AI(DeepSeek), 请在设置页配置"}
    dd = c.dd
    news = load_news(dd)
    if news.is_empty():
        return {"task": c.task, "status": "ok", "analyzed": 0, "pending": 0}

    ai = load_analysis(dd)          # 唯一读出口(archive+delta), 与HTTP端点同一真源
    done_ids = set(ai["news_id"].cast(pl.Utf8).to_list()) if not ai.is_empty() else set()
    if "time" in news.columns:
        news = news.sort("time", descending=True)
    pending = [r for r in news.to_dicts() if str(r.get("id", "")) not in done_ids]
    batch = pending[:limit]
    analyzed = 0
    for i in range(0, len(batch), 25):   # DeepSeek单次上下文有限, 每25条一批
        records = _run_async(analyze_news_batch(batch[i:i + 25]))
        analyzed += persist_analysis(str(dd), records)
    return {"task": c.task, "status": "ok", "analyzed": analyzed,
            "pending": max(0, len(pending) - len(batch))}
