"""为模拟账户的「已清仓」视图聚合每个持仓周期。

累计持仓数量归零时，将建仓、加减仓与清仓的所有成交归到一条记录。
"""
from __future__ import annotations

import logging

from app.services.trade_calendar import trading_days_between
from app.services.trade_reversal import exclude_reversed

logger = logging.getLogger(__name__)


def build_closed_positions(trades_chrono: list[dict], data_dir=None) -> list[dict]:

    trades_chrono = exclude_reversed(trades_chrono)
    by_code: dict[str, list[dict]] = {}
    for t in trades_chrono:
        by_code.setdefault(str(t.get("code", "")), []).append(t)

    closed: list[dict] = []
    for code, ts in by_code.items():
        qty = 0
        cycle: list[dict] = []
        for t in ts:
            side = str(t.get("side", "")).upper()
            q = int(t.get("qty", 0) or 0)
            if side == "BUY":
                cycle.append(t)
                qty += q
            elif side == "SELL":
                cycle.append(t)
                qty -= q
                if qty <= 0:
                    # cycle 里一笔 BUY 都没有 = 建仓那笔被传入的展示窗口截断在外
                    # (成交记录只保留最近400笔, 见 compat.py _account_payload)。
                    # entry_date/total_buy_amount 会算出错误的半条记录, 宁缺毋滥不收口。
                    if any(str(x.get("side", "")).upper() == "BUY" for x in cycle):
                        closed.append(_summarize_cycle(code, cycle, data_dir))
                    cycle = []
                    qty = 0   # 防御: 脏数据导致 qty<0 时不让负值污染下一轮累计
    closed.sort(key=lambda c: (c["exit_date"], c.get("exit_time", "")), reverse=True)
    return closed


def _summarize_cycle(code: str, cycle: list[dict], data_dir=None) -> dict:
    buys = [t for t in cycle if str(t.get("side", "")).upper() == "BUY"]
    sells = [t for t in cycle if str(t.get("side", "")).upper() == "SELL"]
    entry = buys[0] if buys else cycle[0]
    exit_ = sells[-1] if sells else cycle[-1]
    total_buy = round(sum(float(t.get("amount", 0) or 0) for t in buys), 2)
    total_sell = round(sum(float(t.get("amount", 0) or 0) for t in sells), 2)
    total_fee = round(sum(float(t.get("total_fee", t.get("fee", 0)) or 0) for t in cycle), 2)
    # 净盈亏真源=账本 realized_pnl(sell 时按加权平均成本法写入), 不在此重算(与项目
    # "指标一律由曲线/账本推导"的纪律一致, 不允许展示层另起一套算法产生第二个真相)。
    net_pnl = round(sum(float(t.get("realized_pnl", 0) or 0) for t in sells), 2)
    entry_date, exit_date = str(entry.get("date", "")), str(exit_.get("date", ""))
    holding_days = None
    if entry_date and exit_date:
        try:
            holding_days = trading_days_between(entry_date, exit_date, data_dir)
        except ValueError:


            logger.warning("holding_days 算不出(脏日期 entry=%r exit=%r): 该记录仍会展示,"
                           " 只是这一格是 None", entry_date, exit_date)
    return {
        "code": code,
        "name": str(entry.get("name") or exit_.get("name") or ""),
        "entry_date": entry_date,
        "entry_time": str(entry.get("time", "")),
        "exit_date": exit_date,
        "exit_time": str(exit_.get("time", "")),
        "holding_days": holding_days,
        "buy_count": len(buys),
        "sell_count": len(sells),
        "total_buy_amount": total_buy,
        "total_sell_amount": total_sell,
        "total_fee": total_fee,
        "net_pnl": net_pnl,
        # 决策依据: 建仓/清仓各自的原因(手动交易账本本无 reason 字段, 忠实留空而非编造)
        "entry_reason": str(entry.get("reason", "") or ""),
        "exit_reason": str(exit_.get("reason", "") or ""),
        # 逐笔成交明细供交割单展示。
        "trades": [{"date": str(t.get("date", "")), "time": str(t.get("time", "")),
                    "side": str(t.get("side", "")).upper(), "price": t.get("price"),
                    "qty": t.get("qty"), "amount": t.get("amount")} for t in cycle],
    }
