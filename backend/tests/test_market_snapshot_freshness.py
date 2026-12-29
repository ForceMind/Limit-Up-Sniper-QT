'全市场快照新鲜度 + single-flight 回归(评审R3 #1/#2/#5)'
from __future__ import annotations

import threading
import time

import app.services.market_snapshot as ms


def _valid_rows(n=500):
    return [{"symbol": f"{600000 + i}.SH", "ext": {"change_pct": 1.0, "turnover_rate": 3.0},
             "amount": 1000.0} for i in range(n)]


def test_single_flight_only_one_fetch(monkeypatch):
    ms._CACHE.update(ts=0.0, rows=[])
    calls = {"n": 0}

    class _Prov:
        def get_market_snapshot(self):
            calls["n"] += 1
            time.sleep(0.2)
            return _valid_rows()

    monkeypatch.setattr("app.data_providers.registry.get_provider", lambda name: _Prov())
    results = []
    barrier = threading.Barrier(12)

    def worker():
        barrier.wait()
        results.append(len(ms.get_snapshot()))

    ts = [threading.Thread(target=worker) for _ in range(12)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert calls["n"] == 1, f"缓存击穿: 拉取了 {calls['n']} 次(应=1)"
    assert all(r == 500 for r in results)


def test_hard_stale_returns_none(monkeypatch):
    monkeypatch.setattr(ms, "get_snapshot", lambda: _valid_rows())
    monkeypatch.setattr(ms, "snapshot_age_s", lambda: ms._MAX_USABLE + 100)
    assert ms.realtime_breadth() is None


def test_soft_stale_flags_but_returns_data(monkeypatch):
    monkeypatch.setattr(ms, "get_snapshot", lambda: _valid_rows())
    monkeypatch.setattr(ms, "snapshot_age_s", lambda: ms._STALE_AFTER + 20)
    out = ms.realtime_breadth()
    assert out is not None and out["stale"] is True and out["total"] == 500


def test_fresh_not_stale(monkeypatch):
    monkeypatch.setattr(ms, "get_snapshot", lambda: _valid_rows())
    monkeypatch.setattr(ms, "snapshot_age_s", lambda: 10.0)
    out = ms.realtime_breadth()
    assert out is not None and out["stale"] is False and out["age_s"] == 10


def test_usable_rows_below_500_returns_none(monkeypatch):

    rows = [{"symbol": f"{600000 + i}.SH", "ext": {}} for i in range(499)]
    rows.append({"symbol": "600999.SH", "ext": {"change_pct": 1.0}, "amount": 100.0})
    monkeypatch.setattr(ms, "get_snapshot", lambda: rows)
    monkeypatch.setattr(ms, "snapshot_age_s", lambda: 10.0)
    assert ms.realtime_breadth() is None
