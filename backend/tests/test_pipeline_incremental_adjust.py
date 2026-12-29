from __future__ import annotations

from datetime import date, timedelta

import polars as pl

from app.indicators.pipeline import (
    _prepare_adjusted,
    _select_storage_cols,
    compute_all,
    compute_enriched,
)


def _raw(n_days: int, upto: date) -> pl.DataFrame:
    days = [upto - timedelta(days=n_days - 1 - i) for i in range(n_days)]
    rows = []
    for i, d in enumerate(days):
        c = 10.0 + i * 0.13
        rows.append({"symbol": "600001", "date": d, "open": c, "high": c + 0.2,
                     "low": c - 0.2, "close": c, "volume": 1000 + i,
                     "amount": (1000 + i) * c, "prev_close": c - 0.05})
    return pl.DataFrame(rows), days


def _factors() -> pl.DataFrame:

    return pl.DataFrame({"symbol": ["600001"],
                         "trade_date": [date(2026, 6, 5)], "ex_factor": [0.9]})


def _row(df: pl.DataFrame, d: date) -> dict:
    return df.filter((pl.col("symbol") == "600001") & (pl.col("date") == d)).to_dicts()[0]


def test_incremental_ma_matches_full_recompute_with_factors():
    upto = date(2026, 7, 8)
    raw, days = _raw(66, upto)
    factors = _factors()
    new_day = days[-1]


    full = compute_enriched(raw, factors=factors)
    full_new = _row(full, new_day)


    hist_full = compute_enriched(raw.filter(pl.col("date") < new_day), factors=factors)
    hist_narrow = _select_storage_cols(hist_full)
    prepared_new = _prepare_adjusted(raw.filter(pl.col("date") == new_day), factors)
    combined = (pl.concat([hist_narrow, prepared_new], how="diagonal_relaxed")
                .unique(subset=["symbol", "date"], keep="last").sort(["symbol", "date"]))
    inc = compute_all(combined)
    inc_new = _row(inc, new_day)


    cols = ["close", "ma5", "ma20", "ma60", "change_pct", "momentum_20d"]
    for col in cols:
        assert col in full_new, f"全量结果缺列 {col}"
        assert col in inc_new, f"增量结果缺列 {col}"
        a, b = full_new[col], inc_new[col]
        if a is not None and b is not None:
            assert abs(a - b) < 1e-6, f"{col}: 增量={b} != 全量={a}(疑似双重复权)"


    assert full_new["ma60"] is not None and inc_new["ma60"] is not None
