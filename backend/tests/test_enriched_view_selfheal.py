'kline_enriched DuckDB 视图冷启动自愈回归(评审P1)'
from __future__ import annotations

from datetime import date

import polars as pl

from app.datacore.repository import DataStore, KlineRepository


def test_enriched_view_selfheals_after_empty_startup(tmp_path):
    '启动时 kline_daily_enriched 为空目录(视图注册被 IOException 跳过) →'
    store = DataStore(tmp_path)
    repo = KlineRepository(store)


    df0, date0 = repo.get_enriched_latest()
    assert df0.is_empty()
    assert date0 is None


    df0b, date0b = repo.get_enriched_latest()
    assert df0b.is_empty()
    assert date0b is None


    d = date(2026, 7, 15)
    df = pl.DataFrame({
        "symbol": ["600519"],
        "date": [d],
        "open": [1700.0], "high": [1720.0], "low": [1690.0], "close": [1710.0],
        "volume": [100000.0], "amount": [1.7e8],
        "raw_close": [1710.0], "raw_high": [1720.0], "raw_low": [1690.0],
        "prev_close": [1700.0],
        "turnover_rate": [0.5],
        "consecutive_limit_ups": [0],
        "consecutive_limit_downs": [0],
    })
    repo.append_enriched(df)


    got, got_date = repo.get_enriched_latest()
    assert got_date == d, f"视图应在下一次查询时自愈并读到新写入的日期, 实际={got_date}"
    assert not got.is_empty(), "自愈后应能读到新写入的数据, 而不是继续返回空"
    assert got["symbol"].to_list() == ["600519"]


def test_latest_enriched_date_duckdb_selfheals_directly(tmp_path):

    store = DataStore(tmp_path)
    repo = KlineRepository(store)


    assert repo._latest_enriched_date_duckdb() is None

    d = date(2026, 7, 20)
    df = pl.DataFrame({
        "symbol": ["000001"],
        "date": [d],
        "open": [10.0], "high": [10.5], "low": [9.8], "close": [10.2],
        "volume": [5000.0], "amount": [51000.0],
        "raw_close": [10.2], "raw_high": [10.5], "raw_low": [9.8],
        "prev_close": [10.0],
        "turnover_rate": [0.3],
        "consecutive_limit_ups": [0],
        "consecutive_limit_downs": [0],
    })
    repo.append_enriched(df)


    assert repo._latest_enriched_date_duckdb() == d
