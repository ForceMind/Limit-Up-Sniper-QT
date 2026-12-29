'成本口径对照'
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

TRADING_DAYS_PER_YEAR = 252   # 与 engine.py 的年化折算口径一致


def _live_bp() -> tuple[float, float]:

    from app.services.paper_account import fee_detail
    notional = 1_000_000.0
    buy = fee_detail("BUY", notional)["total"] / notional * 1e4
    sell = fee_detail("SELL", notional)["total"] / notional * 1e4
    return round(buy, 1), round(sell, 1)


def _daily_backtest_bp() -> tuple[float, float]:
    """日线回测单边成本(bp) = fees_pct + slippage(+ 卖出印花税)。"""
    from app.backtest.engine import MatcherConfig
    from app.backtest.execution import BROKER_FEES
    c = MatcherConfig()
    base = c.fees_pct * 1e4 + c.slippage_bps
    return round(base, 1), round(base + BROKER_FEES["stamp_duty_rate"] * 1e4, 1)


def _intraday_backtest_bp() -> tuple[float, float]:
    """盘中回测单边成本(bp) = slippage + 券商费率(+ 卖出印花税)。"""
    from app.backtest.execution import BROKER_FEES, DEFAULT_SLIPPAGE_BPS
    broker = (BROKER_FEES["commission_rate"] + BROKER_FEES["transfer_fee_rate"]) * 1e4
    buy = DEFAULT_SLIPPAGE_BPS + broker
    return round(buy, 1), round(buy + BROKER_FEES["stamp_duty_rate"] * 1e4, 1)


def describe(model) -> dict | None:
    '某模型的成本口径对照'
    from app.services.quant_models import is_external_rebalance_model, is_intraday_model
    try:
        _ = (model.genome.params or {}) if model.genome else {}
    except AttributeError:
        return None

    if is_external_rebalance_model(model):
        # bar级NN 走的是离线研究回测(自带成本模型), 不是平台这两条回测路径。
        # 硬套一个口径等于编数字 —— 宁可不标。
        return None

    if is_intraday_model(model):
        bt_buy, bt_sell = _intraday_backtest_bp()
        label, hold = "盘中回测", 1
    else:
        bt_buy, bt_sell = _daily_backtest_bp()
        label = "日线回测"
        try:
            hold = max(1, int(model.genome.holding_days or 1))
        except (AttributeError, TypeError, ValueError):
            hold = 1

    lv_buy, lv_sell = _live_bp()
    gap_bp = (lv_buy + lv_sell) - (bt_buy + bt_sell)          # 每次往返的差
    round_trips = TRADING_DAYS_PER_YEAR / hold
    return {
        "backtest_label": label,
        "backtest_bp": [bt_buy, bt_sell],
        "live_bp": [lv_buy, lv_sell],
        "roundtrip_gap_bp": round(gap_bp, 1),
        "hold_days": hold,
        "annual_gap_pp": round(gap_bp * round_trips / 100, 1),
        "note": (f"{label} {bt_buy}/{bt_sell}bp、实盘 {lv_buy}/{lv_sell}bp; "
                 f"持有约{hold}日 → 实盘口径年化约低 {round(gap_bp * round_trips / 100, 1)}pp"),
    }
