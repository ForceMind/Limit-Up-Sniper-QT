"""第二批清理回归(梳理P2): 分钟K取数合并 + capital_tiers 激活为单一真源。"""
from __future__ import annotations

from datetime import date

import polars as pl

from app.services import kline_sync


class _Repo:
    def __init__(self, df):
        self._df = df

    def get_minute(self, symbol, td):
        return self._df


def test_load_minute_local_hit(monkeypatch):
    """本地有完整数据 → 不触发实时回退。"""
    local = pl.DataFrame({"datetime": ["2026-07-20 09:35:00"], "close": [10.0]})
    called = []
    monkeypatch.setattr(kline_sync, "fetch_minute_single",
                        lambda s, d: called.append(1) or pl.DataFrame())
    out = kline_sync.load_minute_with_fallback(_Repo(local), "600519", date(2026, 7, 20))
    assert out.height == 1 and not called, "本地命中不应回退实时"


def test_load_minute_empty_falls_back(monkeypatch):
    live = pl.DataFrame({"datetime": ["2026-07-20 09:35:00"], "close": [11.0]})
    monkeypatch.setattr(kline_sync, "fetch_minute_single", lambda s, d: live)
    out = kline_sync.load_minute_with_fallback(_Repo(pl.DataFrame()), "600519", date(2026, 7, 20))
    assert out.height == 1 and out["close"][0] == 11.0, "本地空应回退实时"


def test_load_minute_min_complete_triggers_fallback(monkeypatch):
    """本地行数不足 min_complete → 视为不完整触发回退(kline.get_minute 场景)。"""
    local = pl.DataFrame({"datetime": ["t1"], "close": [10.0]})
    live = pl.DataFrame({"datetime": [f"t{i}" for i in range(200)], "close": [1.0] * 200})
    monkeypatch.setattr(kline_sync, "fetch_minute_single", lambda s, d: live)
    out = kline_sync.load_minute_with_fallback(_Repo(local), "x", date(2026, 7, 20), min_complete=216)
    assert out.height == 200, "不足 min_complete 应回退"


def test_load_minute_repo_error_falls_back(monkeypatch):
    class _BadRepo:
        def get_minute(self, s, d):
            raise RuntimeError("db down")
    live = pl.DataFrame({"datetime": ["t"], "close": [9.0]})
    monkeypatch.setattr(kline_sync, "fetch_minute_single", lambda s, d: live)
    out = kline_sync.load_minute_with_fallback(_BadRepo(), "x", date(2026, 7, 20))
    assert out.height == 1, "repo 异常也应回退实时"


def test_capital_tiers_single_source():
    """subscriptions/plan 走 KEY_TIERS 单一真源, 不再硬编码。"""
    from app.services.capital_tiers import CAPITAL_TIERS, KEY_TIERS
    assert 30_000 in KEY_TIERS and 500_000 in KEY_TIERS
    assert set(KEY_TIERS).issubset(set(CAPITAL_TIERS))
    assert len(CAPITAL_TIERS) == 18
