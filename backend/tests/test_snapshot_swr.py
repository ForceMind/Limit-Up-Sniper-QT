'前端快照 stale-while-revalidate 缓存回归(services/front_snapshot, 梳理P2 下沉后)'
from __future__ import annotations

import threading
import time

import pytest

from app.services import front_snapshot as fs


@pytest.fixture(autouse=True)
def _clean():
    fs.clear()
    yield
    fs.clear()


def test_fresh_hit_no_recompute():
    calls = []
    def _compute():
        calls.append(1)
        return {"v": len(calls)}
    r1 = fs.get_or_stale("k", _compute)
    r2 = fs.get_or_stale("k", _compute)
    assert r1 == r2 == {"v": 1}
    assert len(calls) == 1


def test_stale_returns_old_and_refreshes_in_bg():
    started = threading.Event()
    release = threading.Event()
    calls = []

    def _slow_compute():
        calls.append(1)
        if len(calls) > 1:
            started.set()
            release.wait(3)
        return {"v": len(calls)}

    fs.get_or_stale("k", _slow_compute)

    ts, val = fs._CACHE["k"]
    fs._CACHE["k"] = (ts - fs.DEFAULT_TTL - 1, val)

    t0 = time.perf_counter()
    r = fs.get_or_stale("k", _slow_compute)
    elapsed = time.perf_counter() - t0
    assert r == {"v": 1}, "过期时应返回旧缓存, 不等重算"
    assert elapsed < 0.5, f"请求路径不应被重算阻塞, 实际 {elapsed:.2f}s"
    assert started.wait(2), "应触发后台刷新线程"

    r2 = fs.get_or_stale("k", _slow_compute)
    assert r2 == {"v": 1}
    assert len(calls) == 2, "同 key 同时只允许一个后台刷新(去重)"

    release.set()
    for _ in range(50):
        if fs._CACHE["k"][1] == {"v": 2}:
            break
        time.sleep(0.05)
    assert fs._CACHE["k"][1] == {"v": 2}, "后台刷新完成后缓存应更新"
    assert "k" not in fs._REFRESHING


def test_cold_miss_computes_sync():
    r = fs.get_or_stale("cold", lambda: {"cold": True})
    assert r == {"cold": True}


def test_bg_refresh_failure_keeps_old_cache():
    calls = []

    def _compute():
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("boom")
        return {"v": 1}

    fs.get_or_stale("k", _compute)
    ts, val = fs._CACHE["k"]
    fs._CACHE["k"] = (ts - fs.DEFAULT_TTL - 1, val)
    r = fs.get_or_stale("k", _compute)
    assert r == {"v": 1}
    for _ in range(50):
        if "k" not in fs._REFRESHING:
            break
        time.sleep(0.05)
    assert fs._CACHE["k"][1] == {"v": 1}, "刷新失败保留旧缓存"
    assert "k" not in fs._REFRESHING, "失败也要释放刷新标记(否则永不再刷)"


def test_prewarm_fills_cache():
    fs.prewarm("today", lambda: {"warmed": True})
    calls = []
    r = fs.get_or_stale("today", lambda: calls.append(1) or {"cold": True})
    assert r == {"warmed": True} and not calls, "预热后首击应命中, 不冷算"


def test_lru_bounded():
    for i in range(fs._MAX_KEYS + 5):
        fs.get_or_stale(f"k{i}", lambda i=i: {"v": i})
    assert len(fs._CACHE) <= fs._MAX_KEYS


def test_cold_start_single_flight():

    import threading
    calls = []
    start = threading.Barrier(8)

    def _slow_compute():
        calls.append(1)
        time.sleep(0.2)
        return {"v": 1}

    results = []
    def _worker():
        start.wait()
        results.append(fs.get_or_stale("cold_key", _slow_compute))

    ts = [threading.Thread(target=_worker) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert all(r == {"v": 1} for r in results)
    assert len(calls) == 1, f"冷启动应只算一次(single-flight), 实际算了{len(calls)}次"
