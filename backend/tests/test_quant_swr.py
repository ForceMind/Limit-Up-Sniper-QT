from __future__ import annotations

import threading
import time

import pytest

from app.services import quant_swr as q


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    c = Clock()
    monkeypatch.setattr(q, "_now", c)
    q.clear()
    yield c
    q.clear()


def _wait(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.005)
    return False


def _counter(values):
    box = {"n": 0}

    def compute(force=False):
        box["n"] += 1
        return values[min(box["n"], len(values)) - 1]
    return compute, box


def test_hit_within_ttl_computes_once_and_reports_age(_clean):
    compute, box = _counter([{"v": 1}])
    v1, a1 = q.get("k", compute, ttl=300, max_stale=900)
    _clean.t += 100
    v2, a2 = q.get("k", compute, ttl=300, max_stale=900)
    assert (v1, a1) == ({"v": 1}, 0.0)
    assert v2 == {"v": 1} and a2 == 100.0 and box["n"] == 1


def test_expired_returns_stale_immediately_and_starts_exactly_one_refresh(_clean, monkeypatch):
    q._store("k", {"v": "old"})
    _clean.t += 400
    gate, started = threading.Event(), threading.Event()
    calls, made = [], []
    base_thread = threading.Thread

    class Counting(base_thread):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            if k.get("target") is q._refresh_bg:
                made.append(1)
    monkeypatch.setattr(threading, "Thread", Counting)

    def slow(force=False):
        calls.append(1)
        started.set()
        gate.wait(5)
        return {"v": "new"}

    outs = [q.get("k", slow, ttl=300, max_stale=900) for _ in range(5)]
    assert all(o[0] == {"v": "old"} and o[1] == 400.0 for o in outs)
    assert started.wait(2)
    assert len(calls) == 1
    assert len(made) == 1
    gate.set()
    assert _wait(lambda: q._entries["k"][1] == {"v": "new"})
    assert q.get("k", slow, ttl=300, max_stale=900)[0] == {"v": "new"}
    assert len(calls) == 1


def test_refresh_failure_keeps_stale_value(_clean):
    q._store("k", {"v": "old"})
    _clean.t += 400

    def boom(force=False):
        raise RuntimeError("查询失败")
    assert q.get("k", boom, ttl=300, max_stale=900)[0] == {"v": "old"}
    assert _wait(lambda: "k" not in q._refreshing)
    assert q._entries["k"][1] == {"v": "old"}


def test_refresh_notcacheable_does_not_overwrite_good_value(_clean):
    q._store("k", {"v": "good"})
    _clean.t += 400

    def empty(force=False):
        raise q.NotCacheable({"v": "empty"})
    q.get("k", empty, ttl=300, max_stale=900)
    assert _wait(lambda: "k" not in q._refreshing)
    assert q._entries["k"][1] == {"v": "good"}


def test_beyond_max_stale_recomputes_synchronously(_clean):
    q._store("k", {"v": "old"})
    _clean.t += 1000
    compute, box = _counter([{"v": "new"}])
    v, age = q.get("k", compute, ttl=300, max_stale=900)
    assert v == {"v": "new"} and age == 0.0 and box["n"] == 1


def test_beyond_max_stale_cold_failure_propagates_not_stale(_clean):
    q._store("k", {"v": "old"})
    _clean.t += 1000

    def boom(force=False):
        raise RuntimeError("查询失败")
    with pytest.raises(RuntimeError):
        q.get("k", boom, ttl=300, max_stale=900)


def test_cold_start_is_single_flight(_clean):
    calls, gate = [], threading.Event()

    def slow(force=False):
        calls.append(1)
        gate.wait(5)
        return {"v": 1}
    outs = [None] * 8
    barrier = threading.Barrier(8)

    def worker(i):
        barrier.wait()
        outs[i] = q.get("k", slow, ttl=300, max_stale=900)
    ts = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    [t.start() for t in ts]
    assert _wait(lambda: len(calls) >= 1)
    time.sleep(0.15)
    gate.set()
    [t.join(5) for t in ts]
    assert len(calls) == 1 and all(o[0] == {"v": 1} for o in outs)


def test_cold_notcacheable_returns_value_without_caching(_clean):
    def empty(force=False):
        raise q.NotCacheable({"items": []})
    assert q.get("k", empty, ttl=300, max_stale=900) == ({"items": []}, 0.0)
    assert "k" not in q._entries


def test_background_refreshes_are_serialized(_clean):
    q._store("a", 1)
    q._store("b", 2)
    _clean.t += 400
    live, peak, done = [0], [0], []
    lock = threading.Lock()

    def make(name):
        def compute(force=False):
            with lock:
                live[0] += 1
                peak[0] = max(peak[0], live[0])
            time.sleep(0.15)
            with lock:
                live[0] -= 1
            done.append(name)
            return name
        return compute
    q.get("a", make("a"), ttl=300, max_stale=900)
    q.get("b", make("b"), ttl=300, max_stale=900)
    assert _wait(lambda: len(done) == 2)
    assert peak[0] == 1


def test_max_stale_follows_trading_window(monkeypatch):
    import app.services.intraday_signal as sig
    monkeypatch.setattr(sig, "in_trading_window", lambda *_a, **_k: True)
    assert q._max_stale() == q.MAX_STALE_TRADING
    monkeypatch.setattr(sig, "in_trading_window", lambda *_a, **_k: False)
    assert q._max_stale() == q.MAX_STALE_OFF_HOURS


def test_default_max_stale_is_used_when_not_given(monkeypatch, _clean):
    import app.services.intraday_signal as sig
    monkeypatch.setattr(sig, "in_trading_window", lambda *_a, **_k: True)
    q._store("k", {"v": "old"})
    _clean.t += q.MAX_STALE_TRADING + 1
    compute, box = _counter([{"v": "new"}])
    assert q.get("k", compute, ttl=300)[0] == {"v": "new"} and box["n"] == 1


def test_enabled_switch(monkeypatch):
    monkeypatch.delenv("QUANT_SWR", raising=False)
    assert q.enabled() is True
    for off in ("0", "false", "OFF", " No "):
        monkeypatch.setenv("QUANT_SWR", off)
        assert q.enabled() is False, off
    monkeypatch.setenv("QUANT_SWR", "1")
    assert q.enabled() is True


def test_prewarm_stores_value_and_swallows_failures(_clean):
    q.prewarm("ok", lambda force: {"v": 1}, ttl=300)
    assert q._entries["ok"][1] == {"v": 1}

    def boom(force=False):
        raise RuntimeError("x")
    q.prewarm("bad", boom, ttl=300)
    assert "bad" not in q._entries

    def empty(force=False):
        raise q.NotCacheable({"items": []})
    q.prewarm("empty", empty, ttl=300)
    assert "empty" not in q._entries


def test_cold_lock_registry_is_bounded(_clean):
    for i in range(q._MAX_KEYS):
        q._cold_lock(f"k{i}")
    with pytest.raises(RuntimeError):
        q._cold_lock("one-too-many")


def test_force_is_false_on_cold_path_and_true_on_refresh_and_prewarm(_clean):
    seen = []

    def compute(force):
        seen.append(force)
        return {"v": len(seen)}
    q.get("cold", compute, ttl=300, max_stale=900)
    q.prewarm("warm", compute, ttl=300)
    q._store("bg", {"v": "old"})
    _clean.t += 400
    q.get("bg", compute, ttl=300, max_stale=900)
    assert _wait(lambda: "bg" not in q._refreshing)
    assert seen == [False, True, True]


def test_prewarm_and_cold_get_compute_once(_clean):
    """预热进行中来了冷请求: 冷请求等预热的结果, 不能再并发算一份(hot_stocks 全量新闻会在内存里有两份)。"""
    calls, gate, started = [], threading.Event(), threading.Event()

    def slow(force):
        calls.append(force)
        started.set()
        gate.wait(5)
        return {"v": 1}
    t = threading.Thread(target=q.prewarm, args=("k", slow), kwargs={"ttl": 300})
    t.start()
    assert started.wait(2)
    out = []
    t2 = threading.Thread(target=lambda: out.append(q.get("k", slow, ttl=300, max_stale=900)))
    t2.start()
    time.sleep(0.15)
    gate.set()
    t.join(5)
    t2.join(5)
    assert calls == [True] and out and out[0][0] == {"v": 1}


def test_background_refresh_and_cold_path_after_max_stale_compute_once(_clean):
    """刷新还没算完时数据又超过 max_stale: 冷路径要等刷新结果, 不能并发跑第二份。"""
    q._store("k", {"v": "old"})
    _clean.t += 400
    calls, gate, started = [], threading.Event(), threading.Event()

    def slow(force):
        calls.append(force)
        started.set()
        gate.wait(5)
        return {"v": "new"}
    q.get("k", slow, ttl=300, max_stale=900)
    assert started.wait(2)
    _clean.t += 700
    out = []
    t = threading.Thread(target=lambda: out.append(q.get("k", slow, ttl=300, max_stale=900)))
    t.start()
    time.sleep(0.15)
    gate.set()
    t.join(5)
    assert _wait(lambda: not q._refreshing)
    assert calls == [True] and out[0][0] == {"v": "new"}


def test_prewarm_skips_compute_when_already_fresh(_clean):
    q._store("k", {"v": "fresh"})
    calls = []
    q.prewarm("k", lambda force: calls.append(force), ttl=300)
    assert calls == [] and q._entries["k"][1] == {"v": "fresh"}


def test_refresh_thread_start_failure_does_not_leak_or_break_request(_clean, monkeypatch):
    q._store("k", {"v": "old"})
    _clean.t += 400

    class Boom:
        def __init__(self, *a, **k):
            pass

        def start(self):
            raise RuntimeError("can't start new thread")
    monkeypatch.setattr(q.threading, "Thread", Boom)
    v, age = q.get("k", lambda force: {"v": "new"}, ttl=300, max_stale=900)
    assert v == {"v": "old"} and age >= 400
    assert "k" not in q._refreshing


def test_background_refresh_skips_when_cold_path_already_refreshed_while_it_waited(_clean):
    """刷新线程等冷锁期间, 冷路径已经算好并写入: 拿到锁后不能再算一遍。"""
    q._store("k", {"v": "old"})
    _clean.t += 400
    calls = []
    lk = q._cold_lock("k")
    lk.acquire()
    q.get("k", lambda force: calls.append(force) or {"v": "x"}, ttl=300, max_stale=900)
    time.sleep(0.1)
    q._store("k", {"v": "fresh-from-cold-path"})
    lk.release()
    assert _wait(lambda: "k" not in q._refreshing)
    assert calls == []
    assert q._entries["k"][1] == {"v": "fresh-from-cold-path"}


def test_heartbeat_interval_by_session(monkeypatch):
    from datetime import datetime

    import app.services.trade_calendar as cal
    monkeypatch.setattr(cal, "is_trading_day", lambda d, *a, **k: d.weekday() < 5)
    wed = lambda h, m=0: datetime(2026, 9, 30, h, m)           # noqa: E731  周三
    assert q.heartbeat_interval(wed(10)) == q.HEARTBEAT_TRADING_S
    assert q.heartbeat_interval(wed(9, 0)) == q.HEARTBEAT_TRADING_S
    assert q.heartbeat_interval(wed(16, 59)) == q.HEARTBEAT_TRADING_S
    assert q.heartbeat_interval(wed(8, 59)) == q.HEARTBEAT_OFF_S
    assert q.heartbeat_interval(wed(17, 0)) == q.HEARTBEAT_OFF_S
    assert q.heartbeat_interval(datetime(2026, 10, 3, 11)) == q.HEARTBEAT_OFF_S


def test_heartbeat_enabled_switch(monkeypatch):
    monkeypatch.delenv("QUANT_SWR_HEARTBEAT", raising=False)
    assert q.heartbeat_enabled() is True
    for off in ("0", "false", "OFF", " No "):
        monkeypatch.setenv("QUANT_SWR_HEARTBEAT", off)
        assert q.heartbeat_enabled() is False, off


def _run_hb(warm, rounds):
    stop, calls = threading.Event(), []

    def wrapped():
        calls.append(1)
        if len(calls) >= rounds:
            stop.set()
        return warm(len(calls))
    t = threading.Thread(target=q.run_heartbeat, args=(wrapped,), kwargs={"interval_fn": lambda: 0.01, "stop": stop})
    t.start()
    t.join(5)
    assert not t.is_alive(), "心跳线程没有在 stop 后退出"
    return calls


def test_heartbeat_calls_warm_every_period_and_stops():
    assert len(_run_hb(lambda n: 0, 3)) == 3


def test_heartbeat_survives_failures():
    def warm(n):
        if n < 3:
            raise RuntimeError("查询失败")
        return 1
    assert len(_run_hb(warm, 4)) == 4


def test_prewarm_returns_whether_it_recomputed(_clean):
    assert q.prewarm("a", lambda force: {"v": 1}, ttl=300) is True
    assert q.prewarm("a", lambda force: {"v": 2}, ttl=300) is False
    _clean.t += 400
    assert q.prewarm("a", lambda force: {"v": 3}, ttl=300) is True
    assert q._entries["a"][1] == {"v": 3}

    def boom(force):
        raise RuntimeError("x")

    def empty(force):
        raise q.NotCacheable({})
    assert q.prewarm("b", boom, ttl=300) is False and q.prewarm("c", empty, ttl=300) is False
