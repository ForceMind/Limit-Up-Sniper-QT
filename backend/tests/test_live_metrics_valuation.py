from __future__ import annotations

from app.services.live_metrics import compute
from app.services.paper_account import PaperAccount


class _M:
    def __init__(self, mid="m_t", cap=100_000.0):
        self.id = mid
        self.initial_capital = cap


def _acc_with_position(tmp_path, mid="m_t", cap=100_000.0):
    acc = PaperAccount(str(tmp_path), initial_cash=cap, account_id=f"model_{mid}")
    assert acc.buy("600000", 10.0, 1000)["status"] == "ok"
    return acc


def test_open_position_loss_shows_in_return(tmp_path):
    """成本10元、现价5元 —— 不传价时收益恒0(假值), 传价后必须是真实亏损。"""
    _acc_with_position(tmp_path)
    m = _M()
    no_price = compute(tmp_path, m)
    priced = compute(tmp_path, m, last_prices={"600000": 5.0})
    assert priced["total_return"] < -0.04, f"腰斩应体现为负收益, 实得 {priced['total_return']}"
    assert priced["total_return"] < no_price["total_return"], \
        "不传价=按成本估值, 必然比真实价格乐观"


def test_open_position_loss_counts_into_drawdown(tmp_path):
    """未平仓浮亏必须进回撤 —— 原实现只看已实现盈亏, 这里恒为 0。"""
    _acc_with_position(tmp_path)
    r = compute(tmp_path, _M(), last_prices={"600000": 5.0})
    assert r["max_drawdown"] > 0.04, f"持仓腰斩回撤不应为 {r['max_drawdown']}"


def test_valuation_status_flags_cost_fallback(tmp_path):
    """缺价时用成本价顶替是保守做法, 但必须**可见**, 不能静默当成准确市值。"""
    _acc_with_position(tmp_path)
    m = _M()
    assert compute(tmp_path, m)["valuation_status"] == "cost_fallback"
    assert "600000" in compute(tmp_path, m)["missing_prices"]
    ok = compute(tmp_path, m, last_prices={"600000": 9.0})
    assert ok["valuation_status"] == "priced" and ok["missing_prices"] == []


def test_realized_drawdown_still_counted(tmp_path):
    """已实现亏损原本就算 —— 加了盯市点之后不能把它弄丢。"""
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_rz")
    acc.buy("600000", 10.0, 1000, as_of="2026-07-20", allow_history=True)
    acc.mark_available("600000")
    acc.sell("600000", 6.0, 1000, as_of="2026-07-21", allow_history=True)
    r = compute(tmp_path, _M("rz"))
    assert r["realized_pnl"] < -3000
    assert r["max_drawdown"] > 0.03
    assert r["positions"] == 0 and r["valuation_status"] == "priced"


def test_profit_does_not_create_fake_drawdown(tmp_path):
    """只涨不跌的账户回撤必须是 0(防止新加的盯市点算错方向)。"""
    _acc_with_position(tmp_path)
    r = compute(tmp_path, _M(), last_prices={"600000": 20.0})
    assert r["total_return"] > 0.09
    assert r["max_drawdown"] == 0.0, f"一路上涨不应有回撤, 实得 {r['max_drawdown']}"
