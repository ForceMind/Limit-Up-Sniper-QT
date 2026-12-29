"""除权日 change_pct 根治: 用真实前收盘(必盈pc)而非 close.shift(1)。"""
from __future__ import annotations

import polars as pl

from app.indicators.pipeline import compute_enriched


def _pct(enr, d):
    row = enr.filter(pl.col("date") == pl.lit(d).str.to_date())
    return round(row.row(0, named=True)["change_pct"] * 100, 2) if row.height else None


def test_exrights_change_pct_uses_prev_close():
    """除权日: close从10跳到5(10转10), 但pc=5(调整后基准) → 真实涨跌幅按pc算, 非-48%假跌。"""
    raw = pl.DataFrame({
        "symbol": ["000001"] * 3,
        "date": pl.Series(["2025-01-02", "2025-01-03", "2025-01-06"]).str.to_date(),
        "open": [9.9, 10.0, 5.0], "high": [10.1, 10.2, 5.3],
        "low": [9.8, 9.9, 4.9], "close": [10.0, 10.0, 5.2],
        "volume": [1e6, 1e6, 1e6], "amount": [1e7, 1e7, 5e6],

        "prev_close": [9.9, 10.0, 5.0],
    })
    enr = compute_enriched(raw, factors=None, instruments=None)
    assert _pct(enr, "2025-01-03") == 0.0
    assert _pct(enr, "2025-01-06") == 4.0


def test_no_prev_close_falls_back_to_shift():
    """无 prev_close 列(旧数据/其他源)→ 回退 close.shift(1), 向后兼容不炸。"""
    raw = pl.DataFrame({
        "symbol": ["000001"] * 2,
        "date": pl.Series(["2025-01-02", "2025-01-03"]).str.to_date(),
        "open": [9.9, 10.0], "high": [10.1, 10.5], "low": [9.8, 9.9],
        "close": [10.0, 10.5], "volume": [1e6, 1e6], "amount": [1e7, 1e7],
    })
    enr = compute_enriched(raw, factors=None, instruments=None)
    assert _pct(enr, "2025-01-03") == 5.0
