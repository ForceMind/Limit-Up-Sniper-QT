from __future__ import annotations

import threading
from datetime import date as _date

import polars as pl

from app.datacore.repository import DataStore, KlineRepository, _atomic_write_parquet


def test_atomic_write_readable_and_no_leftover_tmp(tmp_path):
    out = tmp_path / "date=2026-07-15" / "part.parquet"
    df = pl.DataFrame({"symbol": ["600519"], "date": [_date(2026, 7, 15)], "close": [10.0]})
    _atomic_write_parquet(df, out)
    assert out.exists()
    assert pl.read_parquet(out)["symbol"].to_list() == ["600519"]

    assert not list(out.parent.glob(".*.tmp"))


def test_tmp_not_matched_by_view_glob(tmp_path):
    """tmp 命名不被视图 glob '**/*.parquet' 命中(发布前对 DuckDB 读者不可见)。"""
    out = tmp_path / "date=2026-07-15" / "part.parquet"
    _atomic_write_parquet(
        pl.DataFrame({"symbol": ["x"], "date": [_date(2026, 7, 15)]}), out)

    hits = list(tmp_path.glob("**/*.parquet"))
    assert hits == [out]


def test_concurrent_merge_no_lost_update(tmp_path):
    """12 线程各 merge 一个不同 symbol 到同一日期分区 → 锁序列化后 12 个全在(不丢更新)。"""
    store = DataStore(tmp_path)
    repo = KlineRepository(store)
    d = _date(2026, 7, 15)
    errs: list = []
    barrier = threading.Barrier(12)

    def _w(i):
        code = f"{600000 + i:06d}"
        df = pl.DataFrame({"symbol": [code], "date": [d], "close": [10.0 + i]})
        barrier.wait()
        try:
            repo.merge_live_daily_asset("stock", df)
        except Exception as e:
            errs.append(repr(e))

    ts = [threading.Thread(target=_w, args=(i,)) for i in range(12)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()

    assert not errs, errs[:3]
    part = tmp_path / "kline_daily" / f"date={d.isoformat()}" / "part.parquet"
    back = pl.read_parquet(part)
    assert back.height == 12, f"应保留全部12个symbol, 实际{back.height}(丢更新=锁失效)"
    assert not list(part.parent.glob(".*.tmp"))
