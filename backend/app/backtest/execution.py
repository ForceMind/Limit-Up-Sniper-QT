"""A 股回测和模拟交易的费用、滑点和成交约束。"""
from __future__ import annotations

from typing import Any

# 模拟交易采用的默认费率。
BROKER_FEES = {
    "commission_rate": 0.00025,
    "min_commission": 5.0,
    "stamp_duty_rate": 0.0005,
    "transfer_fee_rate": 0.00001,
}
DEFAULT_SLIPPAGE_BPS = 10.0
DAILY_MATCHER_SLIPPAGE_BPS = 5.0


def trade_fee(amount: float, side: str) -> float:
    """单边费用(元)。amount=成交金额。"""
    commission = max(BROKER_FEES["min_commission"], amount * BROKER_FEES["commission_rate"])
    stamp = amount * BROKER_FEES["stamp_duty_rate"] if str(side).upper() == "SELL" else 0.0
    transfer = amount * BROKER_FEES["transfer_fee_rate"]
    return round(commission + stamp + transfer, 2)


def slip_price(price: float, side: str, slippage_bps: float = DEFAULT_SLIPPAGE_BPS) -> float:
    """滑点后的实际成交价: 买更贵、卖更便宜。"""
    s = max(0.0, slippage_bps) / 10000.0
    return price * (1.0 + s) if str(side).upper() == "BUY" else price * (1.0 - s)


def is_one_way_board(row: dict, side: str, prev_close: Any = None) -> bool:
    '一字板无法成交判定(旧平台单一真理源, 含惰性求值优化)'
    if not row:
        return False
    def _f(v):
        try:
            return float(v or 0)
        except (TypeError, ValueError):
            return 0.0
    high, low, close = _f(row.get("high")), _f(row.get("low")), _f(row.get("close"))
    if high <= 0 or low <= 0 or close <= 0:
        return False
    if high > low:      # 盘中有价差 → 可成交(热路径短路)
        return False
    prev = _f(prev_close() if callable(prev_close) else prev_close)
    if prev <= 0:
        return False
    side_u = str(side).upper()
    if side_u == "BUY":
        return close > prev    # 一字涨停: 买不进
    if side_u == "SELL":
        return close < prev    # 一字跌停: 卖不出
    return False


def is_etf(code: str) -> bool:
    'A股ETF识别'
    from app.services import universe
    return universe.asset_type_of(code) == "etf"


def is_t0(code: str) -> bool:
    """T+0品种: 跨境ETF(513xx)/债券ETF(511xx)当日可回转; 普通A股ETF仍T+1。"""
    c = str(code or "").strip()[:3]
    return c in ("513", "511")
