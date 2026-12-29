'推送通道计数'
from __future__ import annotations

import asyncio

import pytest

from app.api import intraday


@pytest.fixture(autouse=True)
def _reset_stats():


    before = {k: v for k, v in intraday._CHANNEL_STATS.items()}
    for k in intraday._CHANNEL_STATS:
        intraday._CHANNEL_STATS[k] = 0
    yield
    for k, v in before.items():
        intraday._CHANNEL_STATS[k] = v


def test_channel_stats_returns_copy():
    """快照必须是副本, 否则调用方能改到计数本体。"""
    snap = intraday.channel_stats()
    snap["ws_opened"] = 999
    snap["ws_dropped_by_kind"]["quote"] = 999
    assert intraday.channel_stats()["ws_opened"] == 0
    assert intraday.channel_stats()["ws_dropped_by_kind"].get("quote") != 999


def _counted_wrapper(items):
    '复刻 quote_stream 里 event_generator 的 finally: 结束时把 sse_active 减回去'
    async def gen():
        for it in items:
            yield it

    async def counted(g):
        try:
            async for item in g:
                yield item
        finally:
            intraday._CHANNEL_STATS["sse_active"] -= 1

    return counted(gen())


def test_sse_active_decrements_on_normal_completion():
    intraday._CHANNEL_STATS["sse_active"] += 1

    async def run():
        async for _ in _counted_wrapper([1, 2, 3]):
            pass

    asyncio.run(run())
    assert intraday.channel_stats()["sse_active"] == 0


def test_sse_active_decrements_when_consumer_abandons():
    """消费方提前走(客户端断开就是这个形状)也必须减回去。"""
    intraday._CHANNEL_STATS["sse_active"] += 1

    async def run():
        g = _counted_wrapper([1, 2, 3])
        async for _ in g:
            break
        await g.aclose()

    asyncio.run(run())
    assert intraday.channel_stats()["sse_active"] == 0


def test_stats_keys_are_stable():

    assert set(intraday.channel_stats()) == {
        "ws_opened", "ws_active", "ws_rejected", "sse_opened", "sse_active",
        "ws_dropped", "ws_dropped_by_kind"}


    assert set(intraday.channel_stats()["ws_dropped_by_kind"]) >= {
        "quote", "alert", "review", "depth_updated"}


def test_ws_dropped_surfaces_service_side_drops():
    '背压丢弃发生在 quote_service 的 loop 回调里, 但必须从这个统一口子看得见'
    from app.services import quote_service as qs_mod

    before = intraday.channel_stats()["ws_dropped"]
    assert before == qs_mod.ws_drop_count()

    full: asyncio.Queue[dict] = asyncio.Queue(maxsize=1)
    full.put_nowait({"kind": "quote"})
    qs_mod._put_or_drop(full, {"kind": "quote"})

    assert intraday.channel_stats()["ws_dropped"] == before + 1


def test_drops_are_attributed_to_event_kind():
    '丢弃必须按事件类型归因'
    from app.services import quote_service as qs_mod

    before = qs_mod.ws_drop_counts()
    before_total = qs_mod.ws_drop_count()

    full: asyncio.Queue[dict] = asyncio.Queue(maxsize=1)
    full.put_nowait({"kind": "quote"})
    for kind in ("quote", "review", "review", "alert", "depth_updated"):
        qs_mod._put_or_drop(full, {"kind": kind, "seq": 1, "data": {}})

    after = intraday.channel_stats()["ws_dropped_by_kind"]
    assert after["review"] - before.get("review", 0) == 2
    assert after["quote"] - before.get("quote", 0) == 1
    assert after["alert"] - before.get("alert", 0) == 1
    assert after["depth_updated"] - before.get("depth_updated", 0) == 1

    assert sum(after.values()) - sum(before.values()) == 5
    assert qs_mod.ws_drop_count() - before_total == 5


def test_drop_of_unknown_kind_does_not_explode():
    """归因是在事件循环回调里做的 —— 那里抛任何异常都会变成未处理异常打 traceback,
    正是 _put_or_drop 当初要消灭的东西。缺 kind 的 envelope 归到 unknown 桶。"""
    from app.services import quote_service as qs_mod

    full: asyncio.Queue[dict] = asyncio.Queue(maxsize=1)
    full.put_nowait({"kind": "quote"})
    before = qs_mod.ws_drop_counts().get("unknown", 0)
    qs_mod._put_or_drop(full, {"seq": 1})
    assert qs_mod.ws_drop_counts()["unknown"] == before + 1
