from __future__ import annotations

import asyncio
import time

from app.services import ext_presets
from app.services.ext_data import ExtConfig, ExtField, PullConfig

BLOCKING = 0.3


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


def test_seed_one_does_not_block_event_loop(tmp_path, monkeypatch):
    async def _fake_fetch_json(url):
        return [{"symbol": "000001.SZ"}, {"symbol": "000002.SZ"}]

    def _slow_rows_to_parquet(rows, config, data_dir, snapshot_date=None):
        time.sleep(BLOCKING)
        return len(rows)

    monkeypatch.setattr(ext_presets, "_fetch_json", _fake_fetch_json)
    monkeypatch.setattr(ext_presets, "rows_to_parquet", _slow_rows_to_parquet)

    cfg = ExtConfig(
        id="ext_gn_ths", label="扩展概念", mode="snapshot",
        fields=[ExtField("symbol", "string")],
        pull=PullConfig(url="http://fake.invalid/concepts"),
    )

    async def _call():
        return await ext_presets._seed_one(cfg, lambda raw: raw, tmp_path)

    n, gaps = asyncio.run(_run_with_heartbeat(_call()))
    assert n == 2
    _assert_responsive(gaps)
