'WebSocket 广播负载'
from __future__ import annotations

import asyncio

import pytest

from app.services.quote_service import QuoteService


class _Loop:
    """替身事件循环: call_soon_threadsafe 直接同步执行(单测无需真跑 loop)。"""

    def call_soon_threadsafe(self, fn, *a):
        fn(*a)


def _svc() -> QuoteService:
    return QuoteService.__new__(QuoteService)


def _init(qs: QuoteService) -> None:
    import threading
    qs._ws_lock = threading.Lock()
    qs._ws_subscribers = []
    qs._ws_seq = 0


def _drain(q: asyncio.Queue) -> list[dict]:
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


def test_every_subscriber_gets_full_payload():
    """核心: 两个连接必须收到完全相同的完整告警内容, 而不是一个有一个空。"""
    qs = _svc()
    _init(qs)
    q1, q2 = asyncio.Queue(maxsize=16), asyncio.Queue(maxsize=16)
    qs.ws_subscribe(_Loop(), q1)
    qs.ws_subscribe(_Loop(), q2)

    alerts = [{"symbol": "600000", "message": "涨停", "severity": "warn"},
              {"symbol": "000001", "message": "放量", "severity": "info"}]
    qs.ws_publish("alert", {"alerts": alerts})

    e1, e2 = _drain(q1), _drain(q2)
    assert len(e1) == 1 and len(e2) == 1
    assert e1[0]["kind"] == e2[0]["kind"] == "alert"
    assert e1[0]["data"]["alerts"] == alerts
    assert e2[0]["data"]["alerts"] == alerts, "第二个订阅者拿到空负载 = 缺陷复现"
    assert e1[0]["seq"] == e2[0]["seq"], "同一次广播的 seq 必须一致"


def test_seq_is_monotonic():
    """seq 用于排障/去重, 必须单调递增。"""
    qs = _svc()
    _init(qs)
    q = asyncio.Queue(maxsize=16)
    qs.ws_subscribe(_Loop(), q)
    for _ in range(3):
        qs.ws_publish("quote")
    seqs = [e["seq"] for e in _drain(q)]
    assert seqs == sorted(seqs) and len(set(seqs)) == 3


def test_review_payload_travels_with_event():
    """复盘进度同样是有内容的事件, 不能只发通知。"""
    qs = _svc()
    _init(qs)
    import threading
    qs._lock = threading.Lock()
    qs._pending_review = []
    qs._max_pending_review = 200
    qs._review_event = threading.Event()
    q1, q2 = asyncio.Queue(maxsize=16), asyncio.Queue(maxsize=16)
    qs.ws_subscribe(_Loop(), q1)
    qs.ws_subscribe(_Loop(), q2)

    qs.push_review_event('{"type":"delta","text":"第一段"}')
    for q in (q1, q2):
        ev = _drain(q)
        assert len(ev) == 1 and ev[0]["kind"] == "review"
        assert "第一段" in ev[0]["data"]["event_json"]


def test_unsubscribe_stops_delivery():
    qs = _svc()
    _init(qs)
    q1, q2 = asyncio.Queue(maxsize=16), asyncio.Queue(maxsize=16)
    qs.ws_subscribe(_Loop(), q1)
    qs.ws_subscribe(_Loop(), q2)
    qs.ws_unsubscribe(q1)
    qs.ws_publish("alert", {"alerts": [{"symbol": "600000"}]})
    assert _drain(q1) == [] and len(_drain(q2)) == 1


def test_full_queue_does_not_break_other_subscribers():
    """一个慢消费者队列打满, 不能影响其他订阅者收事件(背压隔离)。"""
    qs = _svc()
    _init(qs)
    slow, fast = asyncio.Queue(maxsize=1), asyncio.Queue(maxsize=16)
    qs.ws_subscribe(_Loop(), slow)
    qs.ws_subscribe(_Loop(), fast)
    for _ in range(3):
        qs.ws_publish("quote")
    assert len(_drain(fast)) == 3, "慢订阅者不应拖累快订阅者"


@pytest.mark.parametrize("kind", ["alert", "review", "quote", "depth_updated"])
def test_envelope_shape_is_uniform(kind):
    """契约: 所有事件都是 {kind, seq, data}, 端点据此分派。"""
    qs = _svc()
    _init(qs)
    q = asyncio.Queue(maxsize=16)
    qs.ws_subscribe(_Loop(), q)
    qs.ws_publish(kind, {"x": 1})
    env = _drain(q)[0]
    assert set(env) == {"kind", "seq", "data"} and env["kind"] == kind
