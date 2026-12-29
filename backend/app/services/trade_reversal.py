'停牌误卖冲正配对'
from __future__ import annotations


_RESTORE_PREFIX = "restore_"


def excluded_trade_ids(trades: list[dict]) -> set[str]:
    '扫描 trades, 返回"停牌误卖冲正"配对里应在统计聚合中排除的'
    excluded: set[str] = set()
    for t in trades:
        sid = str(t.get("source_action_id") or "")
        if sid.startswith(_RESTORE_PREFIX) and str(t.get("side", "")).upper() == "BUY":
            excluded.add(sid)
            excluded.add(sid[len(_RESTORE_PREFIX):])
    return excluded


def exclude_reversed(trades: list[dict]) -> list[dict]:
    """便捷封装: 过滤掉冲正配对的两笔(误卖 SELL + 冲正 BUY), 其余原样返回,
    相对顺序不变。没有冲正记录时原样返回同一个列表(不做无意义的复制)。"""
    excluded = excluded_trade_ids(trades)
    if not excluded:
        return trades
    return [t for t in trades if str(t.get("source_action_id") or "") not in excluded]
