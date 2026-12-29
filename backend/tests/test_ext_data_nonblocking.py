from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from app.api import ext_data as ext_data_api
from app.services.ext_data import ExtConfig, ExtConfigStore, ExtField, PullConfig

BLOCKING = 0.4


def _fake_request(tmp_path):
    """仿 FastAPI Request: 两个接口都只取 request.app.state.repo.store.*。"""
    ns = SimpleNamespace
    return ns(app=ns(state=ns(repo=ns(store=ns(data_dir=tmp_path)))))


def _slow_refresh_views(request):
    time.sleep(BLOCKING)


async def _run_with_heartbeat(coro):
    """与被测协程并发跑一个 10ms 心跳, 记录相邻两次心跳的间隔。"""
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


def test_run_pull_does_not_block_event_loop(tmp_path, monkeypatch):
    store = ExtConfigStore(tmp_path)
    cfg = ExtConfig(
        id="t1", label="测试表", mode="snapshot",
        fields=[ExtField("symbol", "string")],
        pull=PullConfig(url="http://fake.invalid/x", enabled=False),
    )
    store.upsert(cfg)

    async def _fake_fetch_and_ingest(config, data_dir):
        return 5, "2026-08-31"


    monkeypatch.setattr(ext_data_api, "fetch_and_ingest", _fake_fetch_and_ingest)
    monkeypatch.setattr(ext_data_api, "_refresh_views", _slow_refresh_views)

    req = _fake_request(tmp_path)

    async def _call():
        return await ext_data_api.run_pull(req, "t1")   # type: ignore[arg-type]

    result, gaps = asyncio.run(_run_with_heartbeat(_call()))
    assert result["status"] == "ok" and result["rows"] == 5
    _assert_responsive(gaps)


    updated = store.get("t1")
    assert updated.pull.last_status == "success"
    assert updated.pull.last_rows == 5


def test_run_pull_error_path_still_writes_status(tmp_path, monkeypatch):
    """既有行为回归: fetch_and_ingest 失败时仍写回 error 状态(不因 to_thread 改动破坏)。"""
    store = ExtConfigStore(tmp_path)
    cfg = ExtConfig(
        id="t2", label="测试表", mode="snapshot",
        fields=[ExtField("symbol", "string")],
        pull=PullConfig(url="http://fake.invalid/x", enabled=False),
    )
    store.upsert(cfg)

    async def _boom(config, data_dir):
        raise ValueError("模拟拉取失败")

    monkeypatch.setattr(ext_data_api, "fetch_and_ingest", _boom)
    monkeypatch.setattr(ext_data_api, "_refresh_views", _slow_refresh_views)

    req = _fake_request(tmp_path)
    try:
        asyncio.run(ext_data_api.run_pull(req, "t2"))   # type: ignore[arg-type]
        raise AssertionError("应抛出 HTTPException")
    except Exception as e:
        assert "模拟拉取失败" in str(e)

    updated = store.get("t2")
    assert updated.pull.last_status == "error"


def test_fetch_preset_data_does_not_block_event_loop(tmp_path, monkeypatch):
    from app.services import ext_presets

    async def _fake_fetch_preset(config_id, data_dir):
        return 7

    monkeypatch.setattr(ext_presets, "fetch_preset", _fake_fetch_preset)
    monkeypatch.setattr(ext_data_api, "_refresh_views", _slow_refresh_views)

    req = _fake_request(tmp_path)

    async def _call():
        return await ext_data_api.fetch_preset_data(req, "ext_gn_ths")   # type: ignore[arg-type]

    result, gaps = asyncio.run(_run_with_heartbeat(_call()))
    assert result["status"] == "ok" and result["rows"] == 7
    _assert_responsive(gaps)
