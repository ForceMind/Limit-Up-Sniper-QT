from __future__ import annotations

import asyncio
import threading

from app.services.quote_service import QuoteService


def test_publish_from_worker_thread_reaches_queue():

    async def main():
        qs = QuoteService()
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=16)
        qs.ws_subscribe(loop, q)

        threading.Thread(target=lambda: qs.ws_publish("quote"), daemon=True).start()
        got = await asyncio.wait_for(q.get(), timeout=3.0)


        assert got["kind"] == "quote"

        qs.ws_unsubscribe(q)
        threading.Thread(target=lambda: qs.ws_publish("quote"), daemon=True).start()
        await asyncio.sleep(0.05)
        assert q.empty(), "退订后不该再收到事件(否则连接关闭后仍在投递=泄漏)"

    asyncio.run(main())


def test_publish_never_blocks_producer():

    async def main():
        qs = QuoteService()
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=1)
        qs.ws_subscribe(loop, q)

        done = threading.Event()

        def flood():
            for _ in range(500):
                qs.ws_publish("quote")
            done.set()

        threading.Thread(target=flood, daemon=True).start()
        await asyncio.sleep(0.3)
        assert done.is_set(), "队列满时生产者被阻塞了 —— 会拖住行情轮询线程"

    asyncio.run(main())


def test_multiple_subscribers_all_get_event():
    """多个后台标签页同时开着 —— 每个都要收到。"""
    async def main():
        qs = QuoteService()
        loop = asyncio.get_running_loop()
        qs_list = [asyncio.Queue() for _ in range(3)]
        for q in qs_list:
            qs.ws_subscribe(loop, q)
        qs.ws_publish("depth_updated")
        await asyncio.sleep(0.05)
        for q in qs_list:
            assert q.get_nowait()["kind"] == "depth_updated"

    asyncio.run(main())


def test_ws_endpoint_requires_session():

    import inspect

    from app.api import intraday
    src = inspect.getsource(intraday.quote_ws)
    assert "is_valid_session" in src, "WS 端点未自验会话 = 推送通道对未认证用户公开"
    assert "websocket.close(code=1008)" in src, "未通过鉴权时应关闭连接"


class _StubQS:
    """订阅时立刻投一条事件 —— 让"连上了"这件事可被客户端观测到。"""
    _symbol_count = 7

    def ws_subscribe(self, loop, q):
        q.put_nowait({"kind": "quote", "seq": 1, "data": {}})

    def ws_unsubscribe(self, q):
        pass


def _ws_client(peer_ip: str):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import intraday

    app = FastAPI()
    app.include_router(intraday.router)
    app.state.quote_service = _StubQS()
    return TestClient(app, client=(peer_ip, 12345))


def _ws_accepted(client, cookies: dict | None = None) -> bool:
    """握手是否被放行。被拒时 starlette 在进入上下文时抛 WebSocketDisconnect。"""
    from starlette.websockets import WebSocketDisconnect

    for k, v in (cookies or {}).items():
        client.cookies.set(k, v)
    try:
        with client.websocket_connect("/api/intraday/ws") as ws:
            ws.receive_json()
        return True
    except WebSocketDisconnect:
        return False


def test_ws_unconfigured_allows_direct_loopback(monkeypatch):

    from app.services import auth as auth_service
    monkeypatch.setattr(auth_service, "is_configured", lambda: False)
    assert _ws_accepted(_ws_client("127.0.0.1")) is True


def test_ws_unconfigured_rejects_public(monkeypatch):
    """未配置密码 + 非回环 → 拒绝, 与 HTTP 的 403 NOT_INITIALIZED 同口径。

    这一条是缺陷本体: 曾经未配置就无条件 accept(), 公网可直接订阅推送。
    """
    from app.services import auth as auth_service
    monkeypatch.setattr(auth_service, "is_configured", lambda: False)
    assert _ws_accepted(_ws_client("8.8.8.8")) is False


def test_ws_configured_rejects_without_valid_cookie(monkeypatch):
    """已配置密码 + 无有效会话 → 拒绝(回环也不例外, 回环豁免只在未配置态)。"""
    from app.services import auth as auth_service
    monkeypatch.setattr(auth_service, "is_configured", lambda: True)
    monkeypatch.setattr(auth_service, "is_valid_session", lambda t: False)
    assert _ws_accepted(_ws_client("127.0.0.1")) is False
    assert _ws_accepted(_ws_client("8.8.8.8")) is False


def test_ws_configured_allows_valid_cookie(monkeypatch):
    """已配置密码 + 有效会话 cookie → 放行。"""
    from app.api import auth as auth_api
    from app.services import auth as auth_service
    monkeypatch.setattr(auth_service, "is_configured", lambda: True)
    monkeypatch.setattr(auth_service, "is_valid_session", lambda t: t == "good-token")
    assert _ws_accepted(_ws_client("8.8.8.8"),
                        {auth_api.COOKIE_NAME: "good-token"}) is True


def test_queue_full_drops_cleanly_and_is_counted():
    '队列满时必须**干净丢弃**: 事件循环里不能留未处理异常, 且丢弃要可观测'
    from app.services import quote_service as qs_mod

    async def main():
        qs = QuoteService()
        loop = asyncio.get_running_loop()
        leaked: list[dict] = []
        loop.set_exception_handler(lambda lp, ctx: leaked.append(ctx))

        q: asyncio.Queue[dict] = asyncio.Queue(maxsize=1)
        qs.ws_subscribe(loop, q)

        before = qs_mod.ws_drop_count()
        n = 5

        t = threading.Thread(target=lambda: [qs.ws_publish("alert") for _ in range(n)])
        t.start()
        t.join()
        await asyncio.sleep(0.2)

        assert not leaked, (
            "事件循环里泄漏了未处理异常(修复前是 QueueFull), "
            f"丢弃不干净会刷 traceback 污染日志: {leaked[:1]}"
        )

        assert qs_mod.ws_drop_count() - before == n - 1, "丢弃未被计数 = 不可观测"

    asyncio.run(main())


def test_events_published_on_all_producers():

    import inspect

    from app.api import alerts
    from app.services import quote_service
    src = inspect.getsource(quote_service)
    for kind in ("quote", "alert", "depth_updated", "review"):
        assert f'ws_publish("{kind}"' in src, f"{kind} 事件未接入 WS 通道"


    assert 'ws_publish("alert"' in inspect.getsource(alerts), \
        "手动告警端点未接入 WS 通道"

    from app.services import depth_service
    assert 'ws_publish("alert"' in inspect.getsource(depth_service), \
        "depth 接管通知未接入 WS 通道"
