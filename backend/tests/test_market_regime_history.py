from __future__ import annotations

import duckdb
import pytest

from app.services import market_breadth as mb

N_SYMS = 60
UP_DAYS = [f"2026-01-{d:02d}" for d in range(1, 11)]
DOWN_DAYS = [f"2026-02-{d:02d}" for d in range(1, 11)]
ALL_DAYS = UP_DAYS + DOWN_DAYS


def _build_conn():
    conn = duckdb.connect(":memory:")
    conn.execute("CREATE TABLE kline_daily(date VARCHAR, symbol VARCHAR, close DOUBLE)")
    rows = []
    for i in range(N_SYMS):
        sym = f"{600000 + i:06d}"
        price = 10.0
        for d in UP_DAYS:
            price *= 1.03
            rows.append((d, sym, round(price, 4)))
        for d in DOWN_DAYS:
            price *= 0.97
            rows.append((d, sym, round(price, 4)))
    conn.executemany("INSERT INTO kline_daily VALUES (?, ?, ?)", rows)
    return conn


class _Repo:
    def __init__(self, conn):
        self.db = conn

    def execute_all(self, sql, params=None):
        return self.db.execute(sql, params or []).fetchall()


@pytest.fixture(autouse=True)
def _clear_cache():
    mb._cache.clear()
    yield
    mb._cache.clear()


@pytest.fixture
def repo():
    return _Repo(_build_conn())


def test_as_of_in_up_phase_is_strong(repo):
    """涨段第8天(前面已有7个交易日全涨) → 近5日全涨 → strong。"""
    reg = mb.market_regime(repo, as_of="2026-01-08")
    assert reg["regime"] == "strong", reg


def test_as_of_in_down_phase_is_weak(repo):
    """跌段第8天 → 近5日全跌 → weak。"""
    reg = mb.market_regime(repo, as_of="2026-02-08")
    assert reg["regime"] == "weak", reg


def test_as_of_does_not_leak_future_data(repo):

    reg = mb.market_regime(repo, as_of="2026-01-10")
    assert reg["regime"] == "strong", (
        f"未来数据泄漏了: as_of=01-10 时不该看到02月的下跌段, 实际 {reg}")
    assert reg["latest"]["date"] == "2026-01-10"


def test_market_breadth_asof_bounds_dates(repo):
    """market_breadth 本身(不只是 regime)的 as_of 边界: 返回的所有日期都 <= as_of。"""
    out = mb.market_breadth(repo, days=20, as_of="2026-01-05")
    assert out, "应该有数据"
    assert all(d["date"] <= "2026-01-05" for d in out), (
        f"as_of 边界没挡住未来日期: {[d['date'] for d in out]}")


def test_no_as_of_uses_latest_unchanged(repo):
    """不传 as_of(默认None) —— 行为与改动前一致: 以表里最新数据为基准。"""
    reg = mb.market_regime(repo)
    assert reg["latest"]["date"] == "2026-02-10", "应该看到表里最新的一天, 不受历史回算影响"
    assert reg["regime"] == "weak"


def test_illegal_as_of_raises_not_silently_falls_back(repo):
    """非法 as_of 必须报错, 不能静默退回"最新"(那样调用方会误以为查到了历史值)。"""
    with pytest.raises(ValueError):
        mb.market_breadth(repo, as_of="not-a-date")
    with pytest.raises(ValueError):
        mb.market_regime(repo, as_of="2026/01/08")


def test_series_covers_whole_range_and_matches_pointwise(repo):
    """market_regime_series 逐日结果必须与单独调用 market_regime(as_of=当天) 一致
    (同一份口径, 不是另起一套算法), 且覆盖区间内全部有数据的交易日。"""
    series = mb.market_regime_series(repo, "2026-01-05", "2026-02-05")
    dates = [r["date"] for r in series]
    assert dates == sorted(dates)
    assert "2026-01-05" in dates and "2026-02-05" in dates
    assert len(dates) == len(set(dates))

    by_date = {r["date"]: r for r in series}
    assert by_date["2026-01-08"]["regime"] == "strong"

    direct = mb.market_regime(repo, as_of="2026-01-08")
    assert by_date["2026-01-08"]["regime"] == direct["regime"]
    assert by_date["2026-01-08"]["median_chg_5d"] == direct["median_chg_5d"]


def test_series_illegal_range_raises(repo):
    with pytest.raises(ValueError):
        mb.market_regime_series(repo, "bad", "2026-02-01")
