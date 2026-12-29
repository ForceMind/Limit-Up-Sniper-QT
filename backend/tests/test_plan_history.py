"""每日成交复盘(history_days)构建回归: FIFO 匹配买→卖算每单收益, 未平仓用现价浮盈。"""
from __future__ import annotations

from app.api.compat import _build_plan_history


def test_matched_buy_sell_realized_pnl():
    trades = [
        {"date": "2026-07-15", "side": "BUY", "code": "600519", "name": "茅台",
         "price": 100.0, "qty": 100, "time": "10:30:00", "reason": "盘中信号"},
        {"date": "2026-07-16", "side": "SELL", "code": "600519", "name": "茅台",
         "price": 110.0, "qty": 100, "reason": "止盈"},
    ]
    days = _build_plan_history(trades, {})
    assert len(days) == 1
    d = days[0]
    assert d["date"] == "2026-07-15"
    assert d["signal_count"] == 1 and d["sold_count"] == 1 and d["holding_count"] == 0
    oc = d["signals"][0]["outcome"]
    assert oc["status"] == "已卖出"
    assert oc["sell_price"] == 110.0
    assert oc["pnl_pct"] == 10.0
    assert oc["pnl"] == 1000.0
    assert d["avg_sold_pnl_pct"] == 10.0
    assert d["realized_pnl"] == 1000.0 and d["float_pnl"] == 0.0 and d["total_pnl"] == 1000.0


def test_realized_pnl_prefers_ledger_value():
    """卖单账本带 realized_pnl(含费用)时优先用它, 不用价差估。"""
    trades = [
        {"date": "2026-07-15", "side": "BUY", "code": "A", "price": 100.0, "qty": 100},
        {"date": "2026-07-16", "side": "SELL", "code": "A", "price": 110.0, "qty": 100,
         "realized_pnl": 985.5},
    ]
    d = _build_plan_history(trades, {})[0]
    assert d["signals"][0]["outcome"]["pnl"] == 985.5
    assert d["realized_pnl"] == 985.5


def test_open_position_floating_pnl():
    trades = [{"date": "2026-07-16", "side": "BUY", "code": "600000", "name": "浦发",
               "price": 10.0, "qty": 100, "time": "09:35:00", "reason": "x"}]
    days = _build_plan_history(trades, {"600000": 11.0})
    oc = days[0]["signals"][0]["outcome"]
    assert oc["status"] == "持有中"
    assert oc["pnl_pct"] == 10.0
    assert days[0]["holding_count"] == 1 and days[0]["sold_count"] == 0


def test_fifo_partial_and_grouping_by_date():
    trades = [
        {"date": "2026-07-15", "side": "BUY", "code": "A", "price": 10, "qty": 100},
        {"date": "2026-07-15", "side": "BUY", "code": "A", "price": 12, "qty": 100},
        {"date": "2026-07-16", "side": "SELL", "code": "A", "price": 15, "qty": 100},
    ]
    days = _build_plan_history(trades, {"A": 13})

    assert [d["date"] for d in days] == ["2026-07-15"]
    day = days[0]
    assert day["signal_count"] == 2
    outs = sorted(s["outcome"]["pnl_pct"] for s in day["signals"])

    assert 50.0 in outs
    assert any(abs(p - 8.33) < 0.1 for p in outs)


def test_empty():
    assert _build_plan_history([], {}) == []
