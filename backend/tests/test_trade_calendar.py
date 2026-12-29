"""交易日历回归(梳理P1#7 测试补盲: 盘中/盘后调度的判断依据, 之前零测试)。

判错交易日 → 模型在非交易日跑或漏跑。锁死: 周末/法定假日/用户覆盖/时段/前后交易日。
"""
from __future__ import annotations

from datetime import date, datetime

import pytest

from app.services import trade_calendar as tc


@pytest.fixture(autouse=True)
def _no_custom(monkeypatch):


    monkeypatch.setattr(tc, "_custom", lambda data_dir=None: {})
    yield


def test_weekend_is_not_trading():
    assert tc.is_trading_day(date(2026, 7, 18)) is False
    assert tc.is_trading_day(date(2026, 7, 19)) is False


def test_weekday_is_trading():
    assert tc.is_trading_day(date(2026, 7, 20)) is True


def test_statutory_holiday_closed():
    assert tc.is_trading_day(date(2026, 1, 1)) is False
    assert tc.is_trading_day(date(2026, 2, 17)) is False


def test_user_add_holiday(monkeypatch):
    monkeypatch.setattr(tc, "_custom", lambda data_dir=None: {"add_holidays": ["2026-07-20"]})
    assert tc.is_trading_day(date(2026, 7, 20)) is False


def test_user_remove_holiday_makeup(monkeypatch):
    '调休上班的周六: remove_holidays 覆盖周末规则前'

    monkeypatch.setattr(tc, "_custom",
                        lambda data_dir=None: {"remove_holidays": ["2026-02-17"]})
    assert tc.is_trading_day(date(2026, 2, 17)) is True


def test_str_and_none_input(monkeypatch):
    assert tc.is_trading_day("2026-07-18") is False

    assert isinstance(tc.is_trading_day(None), bool)


def test_is_trading_time_sessions(monkeypatch):
    monday = date(2026, 7, 20)
    def _at(h, m):
        return datetime(monday.year, monday.month, monday.day, h, m)
    assert tc.is_trading_time(_at(10, 0)) is True
    assert tc.is_trading_time(_at(14, 0)) is True
    assert tc.is_trading_time(_at(12, 0)) is False
    assert tc.is_trading_time(_at(9, 20)) is False
    assert tc.is_trading_time(_at(15, 30)) is False

    assert tc.is_trading_time(datetime(2026, 7, 18, 10, 0)) is False


def test_next_and_prev_trading_day():

    assert tc.next_trading_day(date(2026, 7, 17)) == date(2026, 7, 20)

    assert tc.prev_trading_day(date(2026, 7, 20)) == date(2026, 7, 17)


def test_auction_time():
    monday = date(2026, 7, 20)
    assert tc.is_auction_time(datetime(monday.year, monday.month, monday.day, 9, 20)) is True
    assert tc.is_auction_time(datetime(monday.year, monday.month, monday.day, 9, 30)) is False
