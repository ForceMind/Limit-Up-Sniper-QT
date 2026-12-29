'build_max_hold_exits: 信号回测的"持有 N 天强制退出"矩阵(不装 vectorbt 也要能测)'
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.services.backtest import build_max_hold_exits


def _entries(n_rows: int, cols: list[str], trues: dict[str, list[int]]) -> pd.DataFrame:
    df = pd.DataFrame(False, index=range(n_rows), columns=cols)
    for col, rows in trues.items():
        for r in rows:
            df.iloc[r, df.columns.get_loc(col)] = True
    return df


def test_exit_lands_exactly_n_days_after_entry():
    e = _entries(10, ["A"], {"A": [2]})
    x = build_max_hold_exits(e, 3)
    assert x.iloc[5]["A"], "买在第2行、持有3天, 卖点应落在第5行"
    assert x.values.sum() == 1, f"应只有 1 个卖点, 实际 {x.values.sum()}"


def test_entry_itself_is_not_an_exit():
    """bug① 的回归: 买点本身绝不能是卖点(同 bar 买卖会被 vectorbt 抵消掉这笔买入)。"""
    e = _entries(10, ["A"], {"A": [2]})
    x = build_max_hold_exits(e, 3)
    assert not x.iloc[2]["A"], "买点自己被标成了卖点 —— 旧 bug① 复活"


def test_writes_actually_land():
    """bug② 的回归: 矩阵必须真的被写入(链式赋值在 pandas 3 下一格都写不进)。"""
    e = _entries(6, ["A", "B"], {"A": [0], "B": [1]})
    x = build_max_hold_exits(e, 2)
    assert x.values.sum() == 2, "强制退出点没有写进矩阵 —— 旧 bug② 复活"
    assert x.iloc[2]["A"] and x.iloc[3]["B"]


def test_clamped_to_last_row():
    e = _entries(5, ["A"], {"A": [3]})
    x = build_max_hold_exits(e, 10)
    assert x.iloc[4]["A"], "越界应钳制到最后一行"
    assert x.values.sum() == 1


def test_entry_on_last_row_produces_no_exit():
    e = _entries(5, ["A"], {"A": [4]})
    x = build_max_hold_exits(e, 3)
    assert x.values.sum() == 0, "买在最后一根 bar, 无从退出, 不应产生卖点"


def test_multiple_entries_multiple_columns():
    e = _entries(12, ["A", "B"], {"A": [0, 6], "B": [2]})
    x = build_max_hold_exits(e, 4)
    assert x.iloc[4]["A"] and x.iloc[10]["A"] and x.iloc[6]["B"]
    assert x.values.sum() == 3


def test_shape_index_columns_preserved():
    e = _entries(8, ["X", "Y", "Z"], {"Y": [1]})
    x = build_max_hold_exits(e, 2)
    assert x.shape == e.shape
    assert list(x.columns) == ["X", "Y", "Z"]
    assert (x.index == e.index).all()
    assert x.dtypes.eq(bool).all()


@pytest.mark.parametrize("bad", [0, -1])
def test_non_positive_hold_days_rejected(bad):
    e = _entries(5, ["A"], {"A": [0]})
    with pytest.raises(ValueError):
        build_max_hold_exits(e, bad)


def test_chained_assignment_pitfall_is_documented_by_behavior():

    import contextlib
    import warnings
    df = pd.DataFrame(False, index=range(3), columns=["A"])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with contextlib.suppress(Exception):
            df.iloc[1]["A"] = True
    assert not df["A"].any(), "链式赋值居然写进去了 —— pandas 行为变了, 复核相关注释"


def test_numpy_types_accepted():
    """entries 常由 vectorbt/numpy 布尔阵转来, 混合 dtype 也要能处理。"""
    e = pd.DataFrame(np.zeros((6, 1), dtype=bool), columns=["A"])
    e.iloc[1, 0] = True
    x = build_max_hold_exits(e, 2)
    assert x.iloc[3]["A"]
