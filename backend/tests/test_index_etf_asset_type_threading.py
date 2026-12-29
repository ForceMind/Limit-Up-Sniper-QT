'bug1b 端到端回归: index_sync.py 的两个批量同步函数必须把正确的 asset_type 传给'
from __future__ import annotations

from datetime import date, datetime

import polars as pl
import pytest

from app.services import index_sync, kline_sync


class _FakeStore:
    def __init__(self, tmp_path):
        self.data_dir = tmp_path


class _FakeRepo:
    """只实现 sync_and_persist_index_daily/etf_daily 会用到的那几个方法。"""

    def __init__(self, tmp_path):
        self.store = _FakeStore(tmp_path)
        self.appended_index = 0
        self.appended_etf = 0

    def append_index_daily(self, df):
        self.appended_index += df.height

    def append_index_enriched(self, df):
        pass

    def append_etf_daily(self, df):
        self.appended_etf += df.height

    def append_etf_enriched(self, df):
        pass

    def refresh_index_views(self):
        pass


class _FakeCapSet:
    def has(self, cap):
        return True

    def limits(self, cap):
        return None


@pytest.fixture
def _recorder(monkeypatch):
    received: list[str] = []

    def _fake_sync_daily_batch(chunk, count=None, batch_size=None, rpm=None,
                               start_time=None, end_time=None,
                               on_chunk_done=None, asset_type="stock"):
        received.append(asset_type)
        n = len(chunk)
        return pl.DataFrame({
            "symbol": chunk, "date": [date(2026, 8, 1)] * n,
            "open": [1.0] * n, "high": [1.0] * n, "low": [1.0] * n, "close": [1.0] * n,
            "volume": [1.0] * n, "amount": [1.0] * n,
        })

    monkeypatch.setattr(kline_sync, "sync_daily_batch", _fake_sync_daily_batch)
    return received


def test_sync_and_persist_index_daily_uses_index_asset_type(tmp_path, _recorder):
    repo = _FakeRepo(tmp_path)
    n = index_sync.sync_and_persist_index_daily(
        repo, _FakeCapSet(), symbols_override=["000001.SH"],
        start_date=datetime(2026, 8, 1), end_date=datetime(2026, 8, 2))
    assert _recorder == ["index"], f"index 同步没有把 asset_type=index 传给 sync_daily_batch: {_recorder}"
    assert n == 1 and repo.appended_index == 1


def test_sync_and_persist_etf_daily_uses_etf_asset_type(tmp_path, _recorder):
    repo = _FakeRepo(tmp_path)
    n = index_sync.sync_and_persist_etf_daily(
        repo, _FakeCapSet(), symbols_override=["510300.SH"],
        start_date=datetime(2026, 8, 1), end_date=datetime(2026, 8, 2))
    assert _recorder == ["etf"], f"ETF 同步没有把 asset_type=etf 传给 sync_daily_batch: {_recorder}"
    assert n == 1 and repo.appended_etf == 1
