from __future__ import annotations

import types

import polars as pl
import pytest

from app.services import daily_sync_guard as guard
from app.services import kline_sync


def _df(symbols):
    return pl.DataFrame(
        {
            "symbol": symbols,
            "date": ["2026-10-19"] * len(symbols),
            "open": [1.0] * len(symbols),
            "high": [1.0] * len(symbols),
            "low": [1.0] * len(symbols),
            "close": [1.0] * len(symbols),
            "volume": [1.0] * len(symbols),
            "amount": [1.0] * len(symbols),
        }
    )


class _Prov:
    """dead 永远失败(模拟退市 404); flaky 前 flaky_calls 次失败, 之后正常。"""

    def __init__(self, dead=(), flaky=(), flaky_calls=0):
        self.dead, self.flaky, self.flaky_calls = set(dead), set(flaky), flaky_calls
        self.calls = 0
        self.last_failed_symbols = []

    def get_daily(self, chunk, start, end, asset_type):
        self.calls += 1
        bad = [
            s
            for s in chunk
            if s in self.dead or (s in self.flaky and self.calls <= self.flaky_calls)
        ]
        self.last_failed_symbols = bad
        ok = [s for s in chunk if s not in bad]
        return _df(ok) if ok else pl.DataFrame()


@pytest.fixture
def patched(monkeypatch):
    slept = []
    monkeypatch.setattr(guard.time, "sleep", slept.append)
    holder = {}

    def _use(prov):
        holder["p"] = prov
        monkeypatch.setattr("app.data_providers.registry.get_provider", lambda *_a, **_k: prov)

    _use.slept = slept
    return _use


SYMS = [f"{i:06d}.SZ" for i in range(200)]


def _run(**kw):
    return kline_sync.sync_daily_batch(SYMS, batch_size=50, **kw)


def test_dead_symbols_ignored_when_known_inactive(patched):
    dead = SYMS[:30]
    patched(_Prov(dead=dead))
    df = _run(retry_rounds=1, known_inactive=set(dead))
    assert df["symbol"].n_unique() == 170, "退市代码不算失败, 其余必须全部落下"


def test_old_behavior_reproduced_partial_error_carries_pulled_rows(patched):
    patched(_Prov(dead=SYMS[:30]))
    with pytest.raises(kline_sync.PartialSyncError) as ei:
        _run()
    assert ei.value.partial is not None and ei.value.partial["symbol"].n_unique() == 170
    assert len(ei.value.failed) == 30


def test_transient_failures_are_retried_after_cooldown(patched):
    prov = _Prov(flaky=SYMS[:10], flaky_calls=4)
    patched(prov)
    df = _run(retry_rounds=2)
    assert df["symbol"].n_unique() == 200
    assert patched.slept and patched.slept[0] >= 30, "重试前必须等过熔断冷却(30s)"


class _Repo:
    def __init__(self, live):
        self.live, self.appended = live, []
        self.store = types.SimpleNamespace(
            data_dir=types.SimpleNamespace(as_posix=lambda: "/nonexistent")
        )

    def get_instruments(self):
        return pl.DataFrame({"symbol": self.live})

    def append_daily(self, df):
        self.appended.append(df)

    def register_parquet_view(self, *a, **k):
        pass


_CAPS = types.SimpleNamespace(
    has=lambda cap: True, limits=lambda cap: types.SimpleNamespace(batch=50, rpm=None)
)


def test_persist_before_raise_when_many_live_symbols_fail(patched):
    live = SYMS[:150]
    patched(_Prov(dead=SYMS[100:150]))
    repo = _Repo(live)
    with pytest.raises(kline_sync.PartialSyncError):
        kline_sync.sync_and_persist_daily_batch(SYMS, repo, _CAPS)

    assert repo.appended and repo.appended[0]["symbol"].n_unique() == 100, (
        "已拉到的必须先落盘, 不能整批丢弃"
    )


def test_few_live_gaps_are_tolerated_and_data_saved(patched):
    patched(_Prov(dead=SYMS[:3] + SYMS[150:]))
    repo = _Repo(SYMS[:150])
    n = kline_sync.sync_and_persist_daily_batch(SYMS, repo, _CAPS)
    assert n == 147 and repo.appended[0]["symbol"].n_unique() == 147


def test_small_manual_batches_stay_strict(patched):
    prov = _Prov(dead=["000001.SZ"])
    patched(prov)
    repo = _Repo([])
    with pytest.raises(kline_sync.PartialSyncError):
        kline_sync.sync_and_persist_daily_batch(["000001.SZ", "000002.SZ"], repo, _CAPS)
    assert prov.calls == 1, "小批手动调用不重试"


def test_inactive_symbols_empty_when_instruments_unreadable():
    class _Bad:
        def get_instruments(self):
            raise RuntimeError("boom")

    assert guard.inactive_symbols(SYMS, _Bad()) == set(), "读不到维表时宁可严格, 不乱忽略"
