'分析域: 每日推荐、操作计划、AI 诊股'
from __future__ import annotations

import logging
import threading
from datetime import date

from fastapi import Body, HTTPException, Query, Request

logger = logging.getLogger(__name__)
from app.api.user_bff.common import (
    _recommendations_payload,
    router,
    unavailable,
)

_DIAG_INFLIGHT: set[str] = set()
_DIAG_LOCK = threading.Lock()
_DIAG_MAX = 3


@router.get("/api/quant/recommendations")
def quant_recommendations(request: Request, as_of: str = Query(default="")):
    try:
        return _recommendations_payload(request, as_of)
    except Exception as e:
        raise unavailable("盘中信号读取失败, 请稍后重试") from e


@router.get("/api/quant/daily_plan")
def quant_daily_plan(request: Request, as_of: str = Query(default="")):
    try:
        return _recommendations_payload(request, as_of)
    except Exception as e:
        raise unavailable("盘中信号读取失败, 请稍后重试") from e


@router.post("/api/quant/diagnose")
async def quant_diagnose(request: Request, payload: dict = Body(default_factory=dict)):
    '个股 AI 诊断(用户端, Bearer 登录) — 复用后台四维分析, NDJSON 流式'
    import json as _json
    import re as _re

    from fastapi.responses import StreamingResponse

    from app.services import stock_reports
    from app.services.stock_analyzer import analyze_stock_stream

    symbol = str(payload.get("symbol") or "").strip().split(".")[0]
    if not _re.match(r"^\d{6}$", symbol):
        raise HTTPException(status_code=400, detail="symbol 须为6位股票代码")
    # 用户端**强制忽略 focus**(评审五轮P1-3): 缓存按(symbol,日期)全局共享,
    # 自定义 focus 会把定制内容写进共享报告池污染其他用户; 定制分析走后台诊股页。
    payload = {**payload, "focus": ""}
    repo = request.app.state.repo


    today = date.today().isoformat()
    force_refresh = bool(payload.get("force_refresh"))
    cached = None if force_refresh else next(
        (r for r in stock_reports.list_reports()
         if r.get("symbol") == symbol
         and str(r.get("created_at", ""))[:10] == today


         and not str(r.get("focus") or "").strip()
         and r.get("content")), None)

    async def replay_gen():


        from app.services.ai_provider import replay_cached_text
        yield _json.dumps({"type": "meta", "summary": cached.get("summary", ""),
                           "levels": cached.get("levels"), "close": cached.get("close"),
                           "cached": True,
                           "generated_at": cached.get("created_at")},
                          ensure_ascii=False) + "\n"
        async for piece in replay_cached_text(str(cached.get("content") or "")):
            yield _json.dumps({"type": "delta", "content": piece},
                              ensure_ascii=False) + "\n"
        yield _json.dumps({"type": "done"}, ensure_ascii=False) + "\n"

    # single-flight + 并发上限(评审五轮P1-3): 同键并发穿透会各自烧一次LLM;
    # 全局同时生成 ≤3 防额度被并发耗尽。缓存回放不占额度不受限。
    if not cached:
        flight_key = f"{symbol}:{today}"
        with _DIAG_LOCK:
            if flight_key in _DIAG_INFLIGHT:
                raise HTTPException(status_code=429,
                                    detail="该股票诊断正在生成, 请稍后刷新查看")
            if len(_DIAG_INFLIGHT) >= _DIAG_MAX:
                raise HTTPException(status_code=429, detail="诊断并发已满, 请稍后再试")
            _DIAG_INFLIGHT.add(flight_key)

    async def stream_gen():
        meta: dict = {}
        parts: list[str] = []
        try:
            async for chunk in analyze_stock_stream(repo, repo.store.data_dir, symbol,
                                                    str(payload.get("focus") or "")):
                try:
                    j = _json.loads(chunk)
                    if j.get("type") == "meta":
                        meta = j
                    elif j.get("type") == "delta":
                        parts.append(j.get("content") or "")
                except Exception:
                    pass
                yield chunk + "\n"
            # 完整生成后写入共享报告池(下个人/后台当日再看不花钱)
            content = "".join(parts)
            if content:
                try:
                    stock_reports.save_report({
                        "symbol": symbol, "name": str(payload.get("name") or ""),
                        "focus": str(payload.get("focus") or ""), "content": content,
                        "summary": meta.get("summary", ""), "close": meta.get("close"),
                        "levels": meta.get("levels"),
                    })
                except Exception:
                    pass
        finally:
            with _DIAG_LOCK:
                _DIAG_INFLIGHT.discard(flight_key)

    return StreamingResponse(replay_gen() if cached else stream_gen(),
                             media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})
