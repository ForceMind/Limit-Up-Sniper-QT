from __future__ import annotations

import pytest

from app.services import paper_account as pa
from app.services.paper_account import PaperAccount, fee_detail


def test_impact_cost_included_in_total():
    d = fee_detail("BUY", 100_000.0)
    assert d["impact"] == pytest.approx(100_000 * 12.4 / 1e4, abs=0.01)
    assert d["total"] == pytest.approx(
        d["commission"] + d["stamp"] + d["transfer"] + d["impact"], abs=0.01)


def test_both_sides_charged_impact():
    """买卖两侧都吃价差 —— 只算一边会让换手成本低估一半。"""
    buy, sell = fee_detail("BUY", 100_000.0), fee_detail("SELL", 100_000.0)
    assert buy["impact"] == sell["impact"] > 0
    assert buy["stamp"] == 0 and sell["stamp"] > 0


def test_total_matches_backtest_convention():
    """与回测口径对齐: 买≈15bp, 卖≈20bp(佣金最低5元在大额下不生效)。"""
    amt = 100_000.0
    assert fee_detail("BUY", amt)["total"] / amt * 1e4 == pytest.approx(15.0, abs=0.5)
    assert fee_detail("SELL", amt)["total"] / amt * 1e4 == pytest.approx(20.0, abs=0.5)


def test_can_revert_to_legacy_rate(monkeypatch):
    """设 0 即退回"只算显性费率"的旧口径(出问题时的回退开关)。"""
    monkeypatch.setattr(pa, "IMPACT_COST_RATE", 0.0)
    d = fee_detail("BUY", 100_000.0)
    assert d["impact"] == 0.0
    assert d["total"] / 100_000 * 1e4 == pytest.approx(2.6, abs=0.2)


def test_trade_record_carries_breakdown(tmp_path):
    """成交记录带 fee_detail, 前端才能单列"预估冲击成本"给用户看。"""
    acc = PaperAccount(str(tmp_path), initial_cash=1_000_000.0, account_id="t1")
    r = acc.buy("000001", 10.0, 1000, name="测试")
    assert r["status"] == "ok"
    fd = r["trade"]["fee_detail"]
    assert fd["impact"] > 0
    assert fd["total"] == r["trade"]["fee"]


def test_impact_reduces_realized_pnl(tmp_path):
    """平价买卖应亏掉两侧费用(含冲击成本), 而不是持平 —— 这正是"不自欺"的点。"""
    acc = PaperAccount(str(tmp_path), initial_cash=1_000_000.0, account_id="t2")
    acc.buy("000001", 10.0, 1000, as_of="2026-07-27", allow_history=True)
    acc.mark_available("000001")
    r = acc.sell("000001", 10.0, 1000, as_of="2026-07-28", allow_history=True)
    assert r["status"] == "ok"

    assert r["trade"]["realized_pnl"] < -20
