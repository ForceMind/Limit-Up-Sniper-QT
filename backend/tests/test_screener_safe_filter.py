from __future__ import annotations

import polars as pl
import pytest

from app.services.screener import (
    _build_safe_filter,
    _parse_safe_order,
)

COLS = {"symbol", "name", "close", "open", "change_pct", "ma20", "volume"}


def test_valid_single_condition():
    flt = _build_safe_filter(["change_pct > 5"], COLS)
    df = pl.DataFrame({"change_pct": [3.0, 6.0, 9.0]})
    assert df.filter(flt)["change_pct"].to_list() == [6.0, 9.0]


def test_valid_column_vs_column():
    flt = _build_safe_filter(["close > ma20"], COLS)
    df = pl.DataFrame({"close": [10.0, 8.0], "ma20": [9.0, 9.0]})
    assert df.filter(flt).height == 1


def test_valid_and_chain_and_equals_normalized():

    flt = _build_safe_filter(["close >= 10", "volume = 100"], COLS)
    df = pl.DataFrame({"close": [10.0, 12.0], "volume": [100, 200]})
    assert df.filter(flt).height == 1


def test_all_operators():
    for op in [">", ">=", "<", "<=", "==", "!="]:
        assert _build_safe_filter([f"close {op} 10"], COLS) is not None


@pytest.mark.parametrize("bad", [
    "close > 5; DROP TABLE x",
    "1=1 UNION SELECT * FROM read_text('VERSION')",
    "close > (SELECT 1)",
    "close IN (1,2,3)",
    "close > 5 OR 1=1",
    "read_text('VERSION') > 0",
])
def test_injection_rejected(bad):
    with pytest.raises(ValueError):
        _build_safe_filter([bad], COLS)


def test_unknown_left_column_rejected():
    with pytest.raises(ValueError):
        _build_safe_filter(["evil_col > 1"], COLS)


def test_unknown_right_value_rejected():
    with pytest.raises(ValueError):
        _build_safe_filter(["close > nonexistent_col"], COLS)


def test_too_many_conditions_rejected():
    with pytest.raises(ValueError):
        _build_safe_filter([f"close > {i}" for i in range(17)], COLS)


def test_order_valid():
    assert _parse_safe_order("change_pct desc", COLS) == ("change_pct", True)
    assert _parse_safe_order("close", COLS) == ("close", False)
    assert _parse_safe_order("close ASC", COLS) == ("close", False)


@pytest.mark.parametrize("bad", [
    "close; DROP TABLE x",
    "change_pct desc, close asc",
    "evil_col desc",
    "(SELECT 1)",
])
def test_order_injection_rejected(bad):
    with pytest.raises(ValueError):
        _parse_safe_order(bad, COLS)
