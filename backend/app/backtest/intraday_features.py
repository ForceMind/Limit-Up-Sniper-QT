"""分钟行情索引和模拟入场行情校验。"""

from __future__ import annotations

import bisect
from collections import OrderedDict
from math import isfinite


def build_day_index(times) -> OrderedDict:
    """按交易日索引各根分钟行情。"""
    day_idx: OrderedDict = OrderedDict()
    for index, time in enumerate(times):
        day_idx.setdefault(time.date(), []).append(index)
    return day_idx


def attach_day_index(b: dict) -> dict:
    """给分钟行情补齐交易日索引。"""
    day_idx = build_day_index(b["times"])
    b["day_idx"] = day_idx
    b["days"] = list(day_idx)
    return b


def first_bar_of_day(b: dict, day) -> int | None:
    """返回指定交易日的第一根行情下标。"""
    idx = b.get("day_idx") or build_day_index(b["times"])
    bars = idx.get(day)
    return bars[0] if bars else None


def prev_day_close(b: dict, i: int) -> float | None:
    """返回指定分钟行情所在交易日的前一交易日收盘价。"""
    times = b.get("times") or []
    if not 0 <= i < len(times):
        return None
    idx = b.get("day_idx") or build_day_index(times)
    days = list(idx)
    try:
        pos = days.index(times[i].date())
    except ValueError:
        return None
    if pos == 0:
        return None
    prev_bars = idx[days[pos - 1]]
    return b["close"][prev_bars[-1]] if prev_bars else None


def is_limit_board_entry(b: dict, i: int, sym: str) -> bool:
    """按模拟入场开盘价及昨收检查涨停价。"""
    from app.services.limit_rules import is_at_limit_up

    if not sym:
        raise TypeError("判断涨停价需要证券代码")
    prev_close = prev_day_close(b, i)
    if prev_close is None or not isfinite(prev_close) or prev_close <= 0:
        raise ValueError("判断涨停价需要前一交易日的收盘价")
    return is_at_limit_up(b["open"][i], prev_close, sym)


def find_entry_bar(
    b: dict | None,
    dt,
    entry_delay: int = 0,
    *,
    sym: str,
    min_history_bars: int = 0,
) -> dict:
    """定位同日事件后的开盘行情，拒绝缺少基准价或触及涨停价的入场。"""
    if entry_delay < 0 or min_history_bars < 0:
        raise ValueError("分钟行情的延迟和历史下限必须为非负整数")
    if not b or not b.get("times"):
        return {"ok": False, "reason": "no_data"}
    times = b["times"]
    i = bisect.bisect_right(times, dt) + entry_delay
    if i >= len(times) or i < min_history_bars or times[i].date() != dt.date():
        return {"ok": False, "reason": "no_bar"}
    px = b["open"][i]
    if px is None or not isfinite(px) or px <= 0:
        return {"ok": False, "reason": "bad_price"}
    entry = {"entry_i": i, "entry_price": px, "entry_time": times[i].strftime("%H:%M:%S")}
    try:
        at_limit = is_limit_board_entry(b, i, sym)
    except ValueError:
        return {"ok": False, "reason": "no_prev_close", **entry}
    if at_limit:
        return {"ok": False, "reason": "limit_board", **entry}
    return {"ok": True, "reason": "", **entry}


def compute_features(b: dict, i: int) -> dict:
    """调用显式配置的盘中特征提供方。"""
    from app.services.nn_resolver import private_model_callable

    compute = private_model_callable("intraday_features", "compute_features")
    return compute(b, i)
