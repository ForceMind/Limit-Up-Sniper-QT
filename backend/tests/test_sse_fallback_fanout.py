from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.api import intraday
from app.services.quote_service import QuoteService


async def _open_stream(qs):
    '打开一条 SSE 连接, 返回 generator 本体'
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(quote_service=qs)))
    response = await intraday.quote_stream(request)
    return response.body_iterator


def _emit_alert(qs, alerts: list[dict]) -> None:

    with qs._lock:
        qs._pending_alerts.extend(alerts)
    qs._alert_event.set()
    qs.ws_publish("alert", {"alerts": list(alerts)})


async def _both_receive(qs, emit):
    """两条连接同时挂着, 触发一次事件, 返回各自收到的第一条(超时=没收到)。"""
    g1 = await _open_stream(qs)
    g2 = await _open_stream(qs)
    t1 = asyncio.ensure_future(g1.__anext__())
    t2 = asyncio.ensure_future(g2.__anext__())
    try:
        await asyncio.sleep(0.2)
        emit()
        out = []
        for task, label in ((t1, "第一条"), (t2, "第二条")):
            try:
                out.append(await asyncio.wait_for(task, timeout=6.0))
            except TimeoutError:
                pytest.fail(f"{label} SSE 连接没收到事件 —— 内容被另一条取走了"
                            "(全局 list 先到先得)")
        return out
    finally:
        for t in (t1, t2):
            t.cancel()
        for g in (g1, g2):
            await g.aclose()


def test_two_sse_connections_both_get_review_events():
    '复盘流式 delta 必须广播到每条连接'
    async def main():
        qs = QuoteService()
        payload = '{"type": "delta", "text": "\\u590d\\u76d8\\u4e2d"}'
        r1, r2 = await _both_receive(qs, lambda: qs.push_review_event(payload))
        assert r1["event"] == r2["event"] == "review_progress"
        assert r1["data"] == r2["data"] == payload

    asyncio.run(main())


def test_two_sse_connections_both_get_alerts():
    """告警 toast 同理 —— 只有一个标签页会弹, 另一个静默。"""
    async def main():
        qs = QuoteService()
        alerts = [{"symbol": "000001.SZ", "message": "涨停"}]
        r1, r2 = await _both_receive(qs, lambda: _emit_alert(qs, alerts))
        assert r1["event"] == r2["event"] == "strategy_alert"
        assert "000001.SZ" in r1["data"] and "000001.SZ" in r2["data"]

    asyncio.run(main())


def test_sse_unsubscribes_on_close():
    """连接结束必须退订, 否则队列永远留在广播列表里 = 每次 publish 都往死队列投。"""
    async def main():
        qs = QuoteService()
        g = await _open_stream(qs)
        t = asyncio.ensure_future(g.__anext__())
        await asyncio.sleep(0.2)
        qs.ws_publish("quote")
        await asyncio.wait_for(t, timeout=6.0)
        await g.aclose()
        assert qs._ws_subscribers == [], "SSE generator 结束后没退订"

    asyncio.run(main())


def test_sse_does_not_burn_thread_pool_workers():
    '回退通道不得再用 asyncio.to_thread 阻塞等 threading.Event'
    def _names(code) -> set[str]:
        """函数体(含内嵌 generator)实际引用的名字。用 co_names 而不是 getsource:
        源码里的注释/docstring 就写着 to_thread 的来龙去脉, 文本匹配会自己打自己。"""
        out = set(code.co_names)
        for const in code.co_consts:
            if hasattr(const, "co_names"):
                out |= _names(const)
        return out

    assert "to_thread" not in _names(intraday.quote_stream.__code__), \
        "SSE 回退通道又开始占线程池 worker 了"
