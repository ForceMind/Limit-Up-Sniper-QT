'行情状态 / 实时推送 API'
from __future__ import annotations

import asyncio
import json
import logging
import time

from fastapi import APIRouter, Query, Request, WebSocket, WebSocketDisconnect
from sse_starlette.sse import EventSourceResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/intraday", tags=["quotes"])


_CHANNEL_STATS = {"ws_opened": 0, "ws_active": 0, "ws_rejected": 0,
                  "sse_opened": 0, "sse_active": 0}


def channel_stats() -> dict:
    '推送通道计数快照(只读)'
    from app.services.quote_service import ws_drop_count, ws_drop_counts
    return {**_CHANNEL_STATS, "ws_dropped": ws_drop_count(),
            "ws_dropped_by_kind": ws_drop_counts()}


def _get_quote_service(request: Request):
    """获取全局 QuoteService。"""
    return getattr(request.app.state, "quote_service", None)


def _fallback_index_quotes_from_daily(request: Request, symbols: list[str] | None = None) -> list[dict]:
    """实时指数缓存为空时，从本地指数日 K 取最近收盘价作为兜底。"""
    repo = getattr(request.app.state, "repo", None)
    if not repo:
        return []

    params: list[str] = []
    symbol_filter = ""
    if symbols:
        placeholders = ", ".join("?" for _ in symbols)
        symbol_filter = f"WHERE symbol IN ({placeholders})"
        params.extend(symbols)

    try:
        rows = repo.execute_all(
            f"""
            WITH ranked AS (
                SELECT symbol, date, close,
                       row_number() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
                FROM kline_index_daily
                {symbol_filter}
            ), latest AS (
                SELECT symbol,
                       max(CASE WHEN rn = 1 THEN date END) AS date,
                       max(CASE WHEN rn = 1 THEN close END) AS last_price,
                       max(CASE WHEN rn = 2 THEN close END) AS prev_close
                FROM ranked
                WHERE rn <= 2
                GROUP BY symbol
            )
            SELECT latest.symbol, latest.date, latest.last_price, latest.prev_close
            FROM latest
            ORDER BY latest.symbol
            """,
            params,
        )
    except Exception:
        return []

    out: list[dict] = []
    for symbol, dt, last_price, prev_close in rows:
        change_amount = None
        change_pct = None
        if last_price is not None and prev_close not in (None, 0):
            change_amount = float(last_price) - float(prev_close)
            change_pct = change_amount / float(prev_close) * 100   # 百分数制=指数接口约定(与quote_service主路径一致, 勿改小数制)
        out.append({
            "symbol": symbol,
            "name": None,
            "date": str(dt) if dt else None,
            "last_price": float(last_price) if last_price is not None else None,
            "close": float(last_price) if last_price is not None else None,
            "prev_close": float(prev_close) if prev_close is not None else None,
            "change_amount": change_amount,
            "change_pct": change_pct,
            "source": "index_daily",
        })
    return out


@router.get("/status")
def status(request: Request):
    """行情状态 (来自全局 QuoteService)。"""
    qs = _get_quote_service(request)
    if qs:
        return qs.status()
    return {"enabled": False, "running": False, "symbol_count": 0, "index_symbol_count": 0,
            "quote_age_ms": None, "is_trading_hours": False, "last_fetch_ms": None}


@router.get("/indices")
def index_quotes(
    request: Request,
    symbols: str | None = Query(None, description="逗号分隔的指数 symbol 列表"),
):
    """返回实时指数行情缓存，不触发上游请求。"""
    symbol_list = [s.strip() for s in symbols.split(",") if s.strip()] if symbols else None
    qs = _get_quote_service(request)
    if not qs:
        rows = _fallback_index_quotes_from_daily(request, symbol_list)
        return {"rows": rows, "count": len(rows), "source": "index_daily"}
    df = qs.get_index_quotes(symbol_list)
    rows = df.to_dicts() if not df.is_empty() else []
    if not rows:
        rows = _fallback_index_quotes_from_daily(request, symbol_list)
        return {"rows": rows, "count": len(rows), "source": "index_daily"}
    return {"rows": rows, "count": len(rows), "source": "realtime"}


@router.get("/stream")
async def quote_stream(request: Request):
    'SSE 端点: 行情更新 + 告警 + 五档修正 + 复盘进度'
    qs = _get_quote_service(request)

    async def event_generator():


        queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=256)
        loop = asyncio.get_running_loop()
        _CHANNEL_STATS["sse_opened"] += 1
        _CHANNEL_STATS["sse_active"] += 1
        try:
            if qs:
                qs.ws_subscribe(loop, queue)
            while True:
                try:
                    # 30s 无事件也醒一次, 让 generator 有机会响应取消/断线
                    # (心跳本身由 EventSourceResponse 的独立 ping 任务负责, 不用自己发)
                    env = await asyncio.wait_for(queue.get(), timeout=30.0)
                except TimeoutError:
                    continue

                kind = env.get("kind")
                data = env.get("data") or {}
                if kind == "alert":
                    alerts = data.get("alerts") or []
                    for i in range(0, len(alerts), 20):
                        yield {
                            "event": "strategy_alert",
                            "data": json.dumps({
                                "ts": int(time.time() * 1000),
                                "alerts": alerts[i:i + 20],
                            }, ensure_ascii=False),
                        }
                elif kind == "review":
                    # 事件已是 recap_market_stream 产出的 JSON 字符串, 原样转发,
                    # 前端 reviewStore 直接消费
                    evt_json = data.get("event_json")
                    if evt_json:
                        yield {"event": "review_progress", "data": evt_json}
                elif kind == "quote":
                    yield {
                        "event": "quotes_updated",
                        "data": json.dumps({
                            "ts": int(time.time() * 1000),
                            "symbol_count": qs._symbol_count if qs else 0,
                        }),
                    }
                elif kind == "depth_updated":
                    # 五档修正完成 — 前端刷新连板梯队封单数据
                    yield {
                        "event": "depth_updated",
                        "data": json.dumps({"ts": int(time.time() * 1000)}),
                    }
        finally:
            _CHANNEL_STATS["sse_active"] -= 1
            if qs:
                qs.ws_unsubscribe(queue)

    return EventSourceResponse(event_generator())


@router.websocket("/ws")
async def quote_ws(websocket: WebSocket):


    from app.api import auth as auth_api
    from app.services import auth as auth_service
    if auth_service.is_configured():
        token = websocket.cookies.get(auth_api.COOKIE_NAME)
        if not (token and auth_service.is_valid_session(token)):
            _CHANNEL_STATS["ws_rejected"] += 1
            await websocket.close(code=1008)      # policy violation
            return
    elif not auth_api._is_direct_local(websocket):


        _CHANNEL_STATS["ws_rejected"] += 1
        await websocket.close(code=1008)
        return

    await websocket.accept()
    _CHANNEL_STATS["ws_opened"] += 1
    _CHANNEL_STATS["ws_active"] += 1
    qs = getattr(websocket.app.state, "quote_service", None)
    loop = asyncio.get_running_loop()


    queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=256)
    if qs:
        qs.ws_subscribe(loop, queue)
    try:
        while True:
            try:
                # 30s 无事件也醒一次: 发心跳兼探测断线(等价 SSE 的 ping)
                env = await asyncio.wait_for(queue.get(), timeout=30.0)
            except TimeoutError:
                await websocket.send_json({"event": "ping", "ts": int(time.time() * 1000)})
                continue

            kind = env.get("kind")
            data = env.get("data") or {}
            seq = env.get("seq")
            if kind == "alert":
                alerts = data.get("alerts") or []
                for i in range(0, len(alerts), 20):
                    await websocket.send_json({
                        "event": "strategy_alert", "seq": seq,
                        "data": {"ts": int(time.time() * 1000), "alerts": alerts[i:i + 20]},
                    })
            elif kind == "review":
                try:
                    payload = json.loads(data.get("event_json") or "")
                except Exception:
                    payload = None
                if payload is not None:
                    await websocket.send_json({"event": "review_progress", "seq": seq,
                                               "data": payload})
            elif kind == "quote":
                await websocket.send_json({
                    "event": "quotes_updated", "seq": seq,
                    "data": {"ts": int(time.time() * 1000),
                             "symbol_count": qs._symbol_count if qs else 0},
                })
            elif kind == "depth_updated":
                await websocket.send_json({
                    "event": "depth_updated", "seq": seq,
                    "data": {"ts": int(time.time() * 1000)},
                })
    except WebSocketDisconnect:
        pass
    except Exception as e:      # 断线/网络异常不该刷爆日志
        logger.debug("行情 WS 断开: %s", str(e)[:120])
    finally:
        _CHANNEL_STATS["ws_active"] -= 1
        if qs:
            qs.ws_unsubscribe(queue)


@router.post("/refresh")
def refresh_quotes(request: Request):
    """手动刷新一次行情数据。"""
    qs = _get_quote_service(request)
    if qs:
        return qs.refresh()
    return {"error": "QuoteService not available"}
