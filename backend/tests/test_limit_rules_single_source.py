from __future__ import annotations

import polars as pl
import pytest

from app.services.limit_rules import (
    BOARD_PCT,
    bare_code,
    board_of,
    board_pct_expr,
    is_at_limit_down,
    is_at_limit_up,
    limit_line,
    limit_pct,
)


_CASES = [
    ("main", "600000", 0.10), ("main", "000001", 0.10), ("main", "002716", 0.10),
    ("main", "603619", 0.10), ("main", "001360", 0.10),
    ("gem_star", "300750", 0.20), ("gem_star", "301282", 0.20),
    ("gem_star", "688981", 0.20), ("gem_star", "689009", 0.20),
    ("bse", "830799", 0.30), ("bse", "430047", 0.30), ("bse", "920819", 0.30),
]


def _dialects(board: str, code: str) -> list[str]:
    """同一标的的三种方言写法: 裸码 / 前缀 EX.CODE / 后缀 CODE.EX。"""
    ex = "BJ" if board == "bse" else ("SZ" if code[0] in "0123" else "SH")
    return [code, f"{ex}.{code}", f"{code}.{ex}"]


@pytest.mark.parametrize(("board", "code", "want"), _CASES)
def test_three_dialects_agree(board: str, code: str, want: float):
    """三方言必须得到同一个板块与同一个幅度 —— 后缀方言曾整片误判成主板。"""
    for sym in _dialects(board, code):
        assert board_of(sym) == board, f"{sym} 板块判错: {board_of(sym)} != {board}"
        assert limit_pct(sym) == want, f"{sym} 法定幅度判错: {limit_pct(sym)} != {want}"
        assert limit_line(sym) == round(want - 0.005, 4), f"{sym} 判定线不对"


def test_bare_code_extracts_digits_from_any_dialect():
    assert bare_code("300750") == "300750"
    assert bare_code("SZ.300750") == "300750"
    assert bare_code("300750.SZ") == "300750"
    assert bare_code("BJ.430047") == "430047"
    assert bare_code("430047.BJ") == "430047"


def test_board_pct_expr_parity():
    'Polars 表达式版与纯函数版逐代码一致'
    codes: list[str] = []
    for board, code, _ in _CASES:
        codes.extend(_dialects(board, code))
    got = pl.DataFrame({"symbol": codes}).with_columns(
        board_pct_expr().alias("pct"))["pct"].to_list()
    want = [limit_pct(c) for c in codes]
    assert got == want, f"表达式与纯函数分叉: {[(c, g, w) for c, g, w in zip(codes, got, want) if g != w]}"


def test_st_is_no_longer_a_dimension():

    import inspect
    for fn in (limit_pct, limit_line, board_of):
        params = list(inspect.signature(fn).parameters)
        assert params == ["sym"], f"{fn.__name__} 多了参数 {params} —— ST 特判想回来?"

    assert limit_pct("000610") == BOARD_PCT["main"] == 0.10

    assert limit_pct("300273") == BOARD_PCT["gem_star"] == 0.20


def test_limit_up_down_symmetry_uses_same_line():
    """涨停/跌停判定共用同一条板块线(方向相反)。"""
    assert is_at_limit_up(11.0, 10.0, "600000") is True
    assert is_at_limit_up(10.9, 10.0, "600000") is False
    assert is_at_limit_down(9.0, 10.0, "600000") is True
    assert is_at_limit_up(11.0, 10.0, "300750") is False
    assert is_at_limit_up(12.0, 10.0, "300750") is True


def test_mutation_split_from_end_would_misjudge_suffix_dialect():
    '变异: 把 bare_code 打回 `split(".")[-1]`(收口前的写法) → 后缀方言必须'
    def _pre_fix_board(sym: str) -> str:
        code = sym.split(".")[-1]
        if code.startswith(("30", "68")):
            return "gem_star"
        if sym.startswith("BJ.") or code.startswith(("8", "4", "9")):
            return "bse"
        return "main"


    assert _pre_fix_board("300750.SZ") == "main", "变异没复现出误判, 用例失去意义"
    assert _pre_fix_board("688981.SH") == "main"
    assert _pre_fix_board("830799.BJ") == "main"

    assert board_of("300750.SZ") == "gem_star"
    assert board_of("688981.SH") == "gem_star"
    assert board_of("830799.BJ") == "bse"


def test_mutation_st_5pct_branch_would_break_parity():
    """变异: 把 ST→5% 分支加回表达式侧(消费方各自演化的形状) → parity 必须变红。"""
    st_expr = (
        pl.when(pl.col("name").str.contains("(?i)ST").fill_null(False))
        .then(pl.lit(0.05))
        .otherwise(board_pct_expr())
    )
    df = pl.DataFrame({"symbol": ["000610", "600000"], "name": ["*ST西旅", "浦发银行"]})
    mutated = df.with_columns(st_expr.alias("pct"))["pct"].to_list()
    truth = [limit_pct(c) for c in df["symbol"]]
    assert mutated != truth, "ST→5% 分支加回来居然还和真源一致? parity 测试是假的"
    assert mutated[0] == 0.05 and truth[0] == 0.10
