from __future__ import annotations

from app.backtest.execution import BROKER_FEES, trade_fee


def test_stamp_duty_only_on_sell():
    """印花税只在卖出收 —— 买入侧不该被加上。"""
    amt = 100_000.0
    buy, sell = trade_fee(amt, "BUY"), trade_fee(amt, "SELL")
    assert sell - buy == amt * BROKER_FEES["stamp_duty_rate"]


def test_independent_path_sell_includes_stamp():
    """独立候选路径的卖出成本率必须含印花税(源码级断言, 防再次漏)。"""
    import inspect

    from app.backtest.engine import BacktestEngine
    src = inspect.getsource(BacktestEngine.simulate_independent_candidates)
    assert "stamp_duty_rate" in src, "卖出成本未含印花税"

    buy_line = next(ln for ln in src.splitlines() if "buy_cost_pct =" in ln)
    assert "stamp" not in buy_line, f"买入侧误加了印花税: {buy_line}"


def test_portfolio_path_uses_real_fees():
    """组合路径必须走 trade_fee(含最低5元佣金), 而不是百分比近似。"""
    import inspect

    from app.backtest.engine import BacktestEngine
    src = inspect.getsource(BacktestEngine.simulate_portfolio)
    assert "trade_fee(" in src, "组合路径未使用真实费用函数"


def test_min_commission_matters_for_small_orders():
    '最低5元佣金在单笔<2万时生效'
    small = trade_fee(10_000.0, "BUY") / 10_000.0 * 1e4
    large = trade_fee(100_000.0, "BUY") / 100_000.0 * 1e4
    assert small > large * 1.5, f"最低佣金未生效: 小额{small:.2f}bp vs 大额{large:.2f}bp"
    assert abs(small - 5.10) < 0.05, f"1万元一笔应约 5.1bp, 实际 {small:.2f}"


def test_zero_fees_means_zero_cost_baseline():
    'fees_pct=0 是"零成本理论基准"的明确表达'
    import inspect

    from app.backtest.engine import BacktestEngine
    src = inspect.getsource(BacktestEngine.simulate_independent_candidates)
    assert "config.fees_pct > 0" in src, "印花税未受 fees_pct 开关约束"
