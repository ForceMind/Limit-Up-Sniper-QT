from __future__ import annotations

import polars as pl

from app.indicators.pipeline import _resolve_realtime_prev_close


def test_null_prev_close_falls_back_to_close_right():
    df = pl.DataFrame({
        "symbol": ["A", "B", "C"],
        "close": [11.0, 22.0, 33.0],
        "close_right": [10.0, 20.0, 30.0],
        "prev_close": [10.5, None, None],
    })
    out = _resolve_realtime_prev_close(df)
    pc = out["prev_close"].to_list()
    assert pc[0] == 10.5
    assert pc[1] == 20.0
    assert pc[2] == 30.0

    out2 = out.with_columns((pl.col("close") / pl.col("prev_close") - 1).alias("cp"))
    assert out2["cp"].null_count() == 0


def test_null_prev_close_no_close_right_falls_back_to_close():
    df = pl.DataFrame({
        "symbol": ["A"], "close": [11.0], "prev_close": [None],
    })
    out = _resolve_realtime_prev_close(df)
    assert out["prev_close"].to_list() == [11.0]


def test_prev_close_column_absent_uses_close_right():
    df = pl.DataFrame({"symbol": ["A"], "close": [11.0], "close_right": [10.0]})
    out = _resolve_realtime_prev_close(df)
    assert out["prev_close"].to_list() == [10.0]


def test_adj_factor_applied_and_raw_kept():
    df = pl.DataFrame({
        "symbol": ["A"], "close": [11.0], "close_right": [10.0],
        "prev_close": [10.0], "_adj_factor": [1.1],
    })
    out = _resolve_realtime_prev_close(df)
    assert abs(out["prev_close"][0] - 11.0) < 1e-9
    assert out["_prev_close_raw"][0] == 10.0


def test_null_prev_close_with_adj_factor_still_falls_back():
    df = pl.DataFrame({
        "symbol": ["A"], "close": [11.0], "close_right": [20.0],
        "prev_close": [None], "_adj_factor": [1.1],
    })
    out = _resolve_realtime_prev_close(df)
    assert out["prev_close"][0] == 20.0
