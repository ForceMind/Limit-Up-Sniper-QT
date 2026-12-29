from __future__ import annotations

import datetime as _dt

import polars as pl
import pytest

from app.backtest.factor import FactorBacktestService, FactorConfig


def _cfg(**over):
    base = dict(factor_name="f", symbols=None, start=_dt.date(2026, 1, 1),
               end=_dt.date(2026, 3, 1))
    base.update(over)
    return FactorConfig(**base)


def test_ic_is_deterministic_with_ties():
    """构造大量并列值(直接触发 tie-break), 反复算必须逐位相同。"""
    panel = pl.DataFrame({
        "date": ["2026-01-01"] * 6,
        "f": [1.0, 1.0, 1.0, 2.0, 2.0, 2.0],
        "_next_return": [0.01, 0.01, 0.02, 0.03, 0.03, 0.04],
    })
    results = {tuple(FactorBacktestService._calc_ic(panel, "f")["ic"].to_list())
              for _ in range(20)}
    assert len(results) == 1, f"同一份数据反复算出不同 IC(带随机数): {results}"


def test_ic_uses_average_rank_not_random():
    '只扫**代码**, 不扫 docstring'
    import inspect
    src = inspect.getsource(FactorBacktestService._calc_ic)
    code = src.split('"""', 2)[-1] if src.count('"""') >= 2 else src
    assert 'method="random"' not in code, "IC 排名又带随机 tie-break 了"
    assert code.count('method="average"') == 2, "两处 rank() 应该都用 average"


def test_weekly_rebalance_survives_a_holiday_monday():

    dates = ["2026-01-06", "2026-01-07", "2026-01-08",
            "2026-01-12", "2026-01-13"]
    panel = pl.DataFrame({
        "date": [_dt.date.fromisoformat(d) for d in dates],
        "symbol": ["600000"] * len(dates),
        "close": [10.0, 10.1, 10.2, 10.3, 10.4],
    })
    out = FactorBacktestService._calc_period_return(panel, "weekly")
    marked_dates = out.filter(pl.col("_next_return").is_not_null())["date"].to_list()
    assert _dt.date(2026, 1, 6) in marked_dates, (
        "周一是假期时, 那一周完全没有产生调仓日(整周消失)")


def test_weekly_rebalance_one_date_per_iso_week():
    """每个自然周恰好一个调仓日(不会因为改成"周内最早交易日"就多产生)。"""
    dates = ["2026-01-05", "2026-01-06", "2026-01-07",
            "2026-01-12", "2026-01-13", "2026-01-14"]
    panel = pl.DataFrame({
        "date": [_dt.date.fromisoformat(d) for d in dates],
        "symbol": ["600000"] * len(dates),
        "close": [10.0 + i * 0.1 for i in range(len(dates))],
    })
    out = FactorBacktestService._calc_period_return(panel, "weekly")
    marked = out.filter(pl.col("_next_return").is_not_null())["date"].to_list()
    assert len(marked) == 1, f"应恰好1个调仓日(第2周没有下个调仓日不计), 实际 {marked}"
    assert marked == [_dt.date(2026, 1, 5)]


def _two_group_panel():
    """两组×两个调仓日, 组内收益率明确不同, 便于断言。"""
    rows = []
    for d, sym, grp, ret, fval in [
        ("2026-01-01", "A", "Q1", 0.05, 1.0),
        ("2026-01-01", "B", "Q1", 0.03, 3.0),
        ("2026-01-01", "C", "Q2", -0.02, 5.0),
        ("2026-01-01", "D", "Q2", -0.04, 9.0),
    ]:
        rows.append({"date": _dt.date.fromisoformat(d), "symbol": sym, "f": fval,
                     "_group": grp, "_next_return": ret})
    return pl.DataFrame(rows)


def test_fees_and_slippage_reduce_group_return():
    panel = _two_group_panel()
    zero_cost = FactorBacktestService._calc_group_nav(
        panel, _cfg(fees_pct=0.0, slippage_bps=0.0))
    with_cost = FactorBacktestService._calc_group_nav(
        panel, _cfg(fees_pct=0.001, slippage_bps=10.0))
    assert zero_cost and with_cost
    for c in ("Q1", "Q2"):
        assert with_cost[0][c] < zero_cost[0][c], (
            f"{c} 组净值没有因为费用/滑点变差 —— 参数没有参与计算")


def test_fees_and_slippage_match_engine_convention():
    """成本口径必须与 engine.py 一致(买卖双边): fees_pct*2 + slippage_bps/1e4*2。"""
    panel = _two_group_panel()
    fees_pct, slippage_bps = 0.001, 10.0
    out = FactorBacktestService._calc_group_nav(panel, _cfg(fees_pct=fees_pct,
                                                            slippage_bps=slippage_bps))
    zero = FactorBacktestService._calc_group_nav(panel, _cfg(fees_pct=0, slippage_bps=0))
    expected_cost = fees_pct * 2 + slippage_bps / 10000.0 * 2

    diff = zero[0]["Q1"] - out[0]["Q1"]
    assert abs(diff - expected_cost) < 1e-9, f"成本扣除量与 engine.py 口径不一致: {diff} vs {expected_cost}"


def test_factor_weight_differs_from_equal_weight():
    """factor_weight 模式下, 组内收益率不同的两只股票加权结果不该等于简单平均。"""
    panel = _two_group_panel()
    equal = FactorBacktestService._calc_group_nav(panel, _cfg(weight="equal", fees_pct=0, slippage_bps=0))
    weighted = FactorBacktestService._calc_group_nav(panel, _cfg(weight="factor_weight", fees_pct=0, slippage_bps=0))

    assert weighted[0]["Q1"] != equal[0]["Q1"], "factor_weight 与 equal 结果一样 —— 参数没有参与计算"
    assert weighted[0]["Q1"] < equal[0]["Q1"], "factor_weight 应偏向组内因子值更大的那只(权重更高)"


def test_weight_and_cost_params_are_read_in_group_nav():
    """源码棘轮: 防止以后有人重构时又把这几个参数改回只回显不计算。"""
    import inspect
    src = inspect.getsource(FactorBacktestService._calc_group_nav)
    for token in ("config.weight", "config.fees_pct", "config.slippage_bps"):
        assert token in src, f"{token} 不在 _calc_group_nav 里 —— 又变成只回显了"


def test_n_groups_validated_at_api_boundary():
    from pydantic import ValidationError

    from app.api.backtest import FactorBacktestRequest
    with pytest.raises(ValidationError):
        FactorBacktestRequest(factor_name="f", n_groups=0)
    with pytest.raises(ValidationError):
        FactorBacktestRequest(factor_name="f", n_groups=1)

    FactorBacktestRequest(factor_name="f", n_groups=5)
