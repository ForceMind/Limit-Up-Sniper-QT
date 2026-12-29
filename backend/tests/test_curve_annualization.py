'夏普年化必须按曲线**自己的点频**, 不能硬编码 √252'
from __future__ import annotations

import math
from datetime import date, timedelta

import pytest

from app.services.quant_models import (
    MAX_PERIODS_PER_YEAR,
    periods_per_year,
    sharpe_maxdd_from_curve,
)


def _curve(n: int, step_days: int, rets: list[float] | None = None) -> list[dict]:
    """n 个点、每点间隔 step_days 天的净值曲线。"""
    d0 = date(2024, 1, 2)
    eq, v = [], 1.0
    for i in range(n):
        if i and rets:
            v *= 1 + rets[(i - 1) % len(rets)]
        eq.append({"date": (d0 + timedelta(days=i * step_days)).isoformat(),
                   "equity": round(v, 8)})
    return eq


def test_periods_per_year_daily_curve():
    dates = [(date(2024, 1, 1) + timedelta(days=i)).isoformat() for i in range(366)]
    assert periods_per_year(dates) == pytest.approx(MAX_PERIODS_PER_YEAR)


def test_periods_per_year_weekly_curve():
    """每 5 天一个点 → 约 73 个/年, 不是 252。"""
    dates = [(date(2024, 1, 1) + timedelta(days=5 * i)).isoformat() for i in range(53)]
    assert periods_per_year(dates) == pytest.approx(73.0, abs=1.0)


def test_periods_per_year_capped_for_short_dense_window():
    """短窗口天天有点会外推成 365/年 —— 必须被 252 封顶。"""
    dates = [(date(2024, 1, 1) + timedelta(days=i)).isoformat() for i in range(45)]
    assert periods_per_year(dates) == MAX_PERIODS_PER_YEAR


@pytest.mark.parametrize("bad", [[], ["not-a-date", "也不是"], ["2024-13-40", "2024-99-99"]])
def test_periods_per_year_falls_back_on_bad_dates(bad):
    """异常数据回退日频而不是抛错(兜底函数不该炸掉调用方)。"""
    assert periods_per_year(bad) == MAX_PERIODS_PER_YEAR


def test_sparse_curve_sharpe_is_not_inflated():

    rets = [0.03, -0.01, 0.02, -0.015, 0.025]
    sparse = _curve(80, 5, rets)
    sharpe, _ = sharpe_maxdd_from_curve(sparse)


    eq = [p["equity"] for p in sparse]
    r = [eq[i] / eq[i - 1] - 1 for i in range(1, len(eq))]
    mean = sum(r) / len(r)
    sd = math.sqrt(sum((x - mean) ** 2 for x in r) / len(r))
    old = mean / sd * math.sqrt(252)
    assert sharpe < old
    assert old / sharpe == pytest.approx(math.sqrt(252 / 73), rel=0.05)


def test_daily_curve_sharpe_unchanged():
    """日频曲线不受影响 —— 修的是稀疏曲线, 不该顺手改动存量日频模型的数。"""
    rets = [0.01, -0.008, 0.012, -0.006]
    daily = _curve(300, 1, rets)
    sharpe, _ = sharpe_maxdd_from_curve(daily)
    eq = [p["equity"] for p in daily]
    r = [eq[i] / eq[i - 1] - 1 for i in range(1, len(eq))]
    mean = sum(r) / len(r)
    sd = math.sqrt(sum((x - mean) ** 2 for x in r) / len(r))
    assert sharpe == pytest.approx(round(mean / sd * math.sqrt(252), 2), abs=0.01)


def test_maxdd_unaffected_by_annualization():
    """回撤与年化无关, 修夏普不能碰它。"""
    c = _curve(40, 5, [0.05, -0.2, 0.03])
    _, mdd = sharpe_maxdd_from_curve(c)
    assert mdd < -0.15


def test_too_short_curve_still_returns_zeros():
    assert sharpe_maxdd_from_curve([{"date": "2024-01-01", "equity": 1.0}]) == (0.0, 0.0)
    assert sharpe_maxdd_from_curve([]) == (0.0, 0.0)
