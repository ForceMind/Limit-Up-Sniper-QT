from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from app.services import ext_pull
from app.services.ext_data import ExtConfig, ExtField, PullConfig

BLOCKING = 0.3


class _FakeResp:
    def raise_for_status(self) -> None:
        pass

    def json(self):
        return [{"symbol": "000001.SZ", "v": 1}, {"symbol": "000002.SZ", "v": 2}]


class _FakeAsyncClient:
    """替身 httpx.AsyncClient: 跳过真实网络, 只验证写入腿的 to_thread 包装。"""

    def __init__(self, *a, **kw) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def request(self, method, url, **kw):
        return _FakeResp()


async def _run_with_heartbeat(coro):
    gaps: list[float] = []

    async def _heartbeat():
        last = time.perf_counter()
        while True:
            await asyncio.sleep(0.01)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    hb = asyncio.create_task(_heartbeat())
    result = await coro
    hb.cancel()
    return result, gaps


def _assert_responsive(gaps: list[float]) -> None:
    assert gaps, "心跳未运行"
    assert max(gaps) < BLOCKING * 0.5, (
        f"事件循环被同步阻塞: 最大心跳间隔 {max(gaps) * 1000:.0f}ms "
        f"(模拟阻塞 {BLOCKING * 1000:.0f}ms) —— 同步段必须 asyncio.to_thread")


def test_fetch_and_ingest_does_not_block_event_loop(tmp_path, monkeypatch):
    monkeypatch.setattr(ext_pull, "httpx", SimpleNamespace(AsyncClient=_FakeAsyncClient))

    def _slow_rows_to_parquet(rows, config, data_dir, snapshot_date=None):
        time.sleep(BLOCKING)
        return len(rows)

    monkeypatch.setattr(ext_pull, "rows_to_parquet", _slow_rows_to_parquet)

    cfg = ExtConfig(
        id="t1", label="测试表", mode="snapshot",
        fields=[ExtField("symbol", "string")],
        pull=PullConfig(url="http://fake.invalid/x", method="GET", response_path=""),
    )

    async def _call():
        return await ext_pull.fetch_and_ingest(cfg, tmp_path)

    (n, d), gaps = asyncio.run(_run_with_heartbeat(_call()))
    assert n == 2 and d
    _assert_responsive(gaps)
