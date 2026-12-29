"""模拟交易与回测共用的涨跌停规则。"""
from __future__ import annotations


BOARD_PCT: dict[str, float] = {
    "main": 0.10,        # 沪深主板(含 ST)
    "gem_star": 0.20,    # 创业板 / 科创板(含 ST)
    "bse": 0.30,         # 北交所(含 ST)
}


_LINE_MARGIN = 0.005
LINE_PCT: dict[str, float] = {k: round(v - _LINE_MARGIN, 4) for k, v in BOARD_PCT.items()}


def bare_code(sym: str) -> str:

    for part in str(sym).split("."):
        if part.isdigit():
            return part
    return str(sym).split(".")[-1]


def board_of(sym: str) -> str:
    """标的所属板块(`BOARD_PCT`/`LINE_PCT` 的键)。三方言均可。"""
    code = bare_code(sym)
    if code.startswith(("30", "68")):
        return "gem_star"                       # 创业板 300/301 / 科创板 688/689

    if "BJ" in str(sym).split(".") or code.startswith(("8", "4", "9")):
        return "bse"
    return "main"


def limit_pct(sym: str) -> float:
    """该标的的**法定**涨跌停幅度(申报围栏/理论涨停价用)。"""
    return BOARD_PCT[board_of(sym)]


def limit_line(sym: str) -> float:
    """该标的的涨停**判定线**(涨幅 ≥ 此值即视为涨停)。三方言均可。"""
    return LINE_PCT[board_of(sym)]


def board_pct_expr(symbol_col: str = "symbol"):
    'Polars 表达式版的 `limit_pct()`'
    import polars as pl
    col = pl.col(symbol_col)
    bare = col.str.extract(r"(\d{6})", 1)        # 三方言取纯数字段, 同 bare_code
    return (
        pl.when(bare.str.starts_with("30") | bare.str.starts_with("68"))
        .then(pl.lit(BOARD_PCT["gem_star"]))
        .when(col.str.contains(r"(?:^BJ\.|\.BJ$)")
              | bare.str.starts_with("8") | bare.str.starts_with("4")
              | bare.str.starts_with("9"))
        .then(pl.lit(BOARD_PCT["bse"]))
        .otherwise(pl.lit(BOARD_PCT["main"]))
    )


def is_at_limit_up(price: float, prev_close: float, sym: str) -> bool:
    """`price` 相对 `prev_close` 是否已达涨停。前收缺失/非正 → False(不猜)。"""
    if not prev_close or prev_close <= 0 or not price or price <= 0:
        return False
    return (price / prev_close - 1.0) >= limit_line(sym)


def is_at_limit_down(price: float, prev_close: float, sym: str) -> bool:
    '`price` 相对 `prev_close` 是否已达跌停'
    if not prev_close or prev_close <= 0 or not price or price <= 0:
        return False
    return (price / prev_close - 1.0) <= -limit_line(sym)


LIMIT_UP_POLICY = "reject"     # "reject"=已涨停一律拒单(当前) | "queue"=排板(保留, 未实现)


def check_buy(sym: str, price: float, prev_close: float) -> dict:
    '买入前的涨停闸: 返回 `{"allow": bool, "at_limit": bool, "reason": str}`'
    if not is_at_limit_up(price, prev_close, sym):
        return {"allow": True, "at_limit": False, "reason": ""}
    if LIMIT_UP_POLICY == "queue":
        return {"allow": False, "at_limit": True, "reason": "涨停排板功能未实现"}
    return {"allow": False, "at_limit": True,
            "reason": "已涨停不可买入(涨停价买单需排板, 当前策略不排板)"}
