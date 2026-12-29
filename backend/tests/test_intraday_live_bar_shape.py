"""交易日分钟索引和盘中回放的跨交易日边界。"""

from datetime import date, datetime, time, timedelta

import pytest

from app.backtest.intraday_engine import IntradayConfig, run_intraday_backtest
from app.backtest.intraday_features import attach_day_index, first_bar_of_day


PREVIOUS = date(2026, 1, 5)
ENTRY_DAY = date(2026, 1, 6)
EXIT_DAY = date(2026, 1, 7)
CODE = "600001"


def _make_bars(entry_day_bars):
    times = (
        [datetime.combine(PREVIOUS, time(15))]
        + [datetime.combine(ENTRY_DAY, time(9, 35)) + timedelta(minutes=5 * i)
           for i in range(entry_day_bars)]
        + [datetime.combine(EXIT_DAY, time(9, 35))]
    )
    prices = [11.0] + [10.0] * entry_day_bars + [9.5]
    return attach_day_index(
        {"times": times, "open": prices, "high": prices, "low": prices, "close": prices},
    )


@pytest.mark.parametrize("entry_day_bars", [48, 49])
def test_next_open_exit_uses_first_bar_of_following_session(monkeypatch, entry_day_bars):
    bars = _make_bars(entry_day_bars)
    monkeypatch.setattr("app.backtest.intraday_engine.MinuteBars.get", lambda _, code: bars)

    assert first_bar_of_day(bars, EXIT_DAY) == entry_day_bars + 1
    report = run_intraday_backtest(
        [{"code": CODE, "dt": datetime.combine(ENTRY_DAY, time(9, 30))}],
        IntradayConfig(slippage_bps=0.0),
        ".",
    )
    assert report["stats"]["n_trades"] == 1
    trade = report["trades"][0]
    assert trade["entry_time"] == "2026-01-06 09:35"
    assert trade["exit_time"] == "2026-01-07 09:35"
    assert trade["entry_price"] == 10.0
    assert trade["exit_price"] == 9.5


def test_trade_day_index_is_derived_when_not_supplied():
    bars = _make_bars(49)
    raw = {"times": bars["times"]}
    assert first_bar_of_day(raw, ENTRY_DAY) == 1
    assert first_bar_of_day(raw, EXIT_DAY) == 50
    assert first_bar_of_day(raw, date(2026, 1, 8)) is None


def test_replay_reserves_fees_and_fills_largest_affordable_lot(monkeypatch):
    bars = _make_bars(48)
    monkeypatch.setattr("app.backtest.intraday_engine.MinuteBars.get", lambda _, code: bars)
    cfg = IntradayConfig(initial_capital=50_000.0, max_positions=1, slippage_bps=0.0)
    report = run_intraday_backtest(
        [{"code": CODE, "dt": datetime.combine(ENTRY_DAY, time(9, 30))}], cfg, ".",
    )
    assert report["stats"]["n_trades"] == 1
    trade = report["trades"][0]
    assert trade["shares"] == 4900
    assert trade["entry_value"] > 4900 * 10
    assert trade["entry_value"] <= cfg.initial_capital
