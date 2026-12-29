from __future__ import annotations

import polars as pl
import pytest

from app.data_providers import biying_provider as bp


class _FakeResp:
    """假的必盈返回: t 是字符串, 与真实接口一致。"""

    ROWS = [
        {"t": "2026-07-31 09:35:00", "o": 11.1, "h": 11.3, "l": 11.0, "c": 11.2, "v": 100, "a": 1110.0},
        {"t": "2026-07-31 09:40:00", "o": 11.2, "h": 11.4, "l": 11.1, "c": 11.3, "v": 120, "a": 1350.0},
    ]


@pytest.fixture
def provider(monkeypatch):
    """license 是只读属性(动态解析 env→secrets→settings), 从 settings 那一层灌值。"""
    from app.config import settings
    monkeypatch.setattr(settings, "biying_license", "x" * 36, raising=False)
    p = bp.BiyingProvider()
    monkeypatch.setattr(p, "_history", lambda *a, **k: _FakeResp.ROWS)
    return p


def _minute(provider):
    from datetime import datetime
    return provider.get_minute(["SZ.000001"], datetime(2026, 7, 31), datetime(2026, 7, 31),
                               "stock", freq="5m")


def test_datetime_column_is_temporal(provider):
    """datetime 列必须是时间类型 —— 是 str 的话下游 .dt 全线崩。"""
    df = _minute(provider)
    assert df.height == 2, "假数据没进来"
    dt = df.schema["datetime"]
    assert dt != pl.Utf8, "datetime 仍是文本, 下游 .dt.date() 会抛 'expected Datetime or Date, got str'"
    assert dt in (pl.Datetime, pl.Datetime("us"), pl.Datetime("ms"), pl.Datetime("ns")), \
        f"datetime 类型应为 Datetime, 实际 {dt}"


def test_downstream_dt_date_works(provider):
    """复现下游真实用法: 取交易日。这行原来正是崩溃点。"""
    df = _minute(provider)
    out = df.with_columns(pl.col("datetime").dt.date().alias("_trade_date"))
    assert out["_trade_date"].to_list()[0].isoformat() == "2026-07-31"


def test_datetime_values_preserved(provider):
    """转类型不能把时间转错。"""
    df = _minute(provider)
    got = [str(x) for x in df["datetime"].to_list()]
    assert got[0].startswith("2026-07-31 09:35"), got[0]
    assert got[1].startswith("2026-07-31 09:40"), got[1]


def test_bad_timestamp_does_not_crash(provider, monkeypatch):
    """脏时间不能让整批炸掉 —— 该行丢弃, 其余照常入库。"""
    monkeypatch.setattr(provider, "_history", lambda *a, **k: [
        {"t": "不是时间", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1, "a": 1},
        _FakeResp.ROWS[0],
    ])
    df = _minute(provider)
    assert df.schema["datetime"] != pl.Utf8
    assert df.height >= 1, "脏数据把好数据一起丢了"
