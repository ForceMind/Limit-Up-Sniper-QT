'A股交易日历'
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta, timezone
from datetime import time as dtime
from pathlib import Path

logger = logging.getLogger(__name__)

_CN_TZ = timezone(timedelta(hours=8))   # 北京时间(不依赖容器TZ)


def cn_now() -> datetime:
    return datetime.now(_CN_TZ)


HOLIDAYS: set[str] = {
    # 2026 元旦
    "2026-01-01", "2026-01-02",


    "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19", "2026-02-20",
    "2026-02-23",
    # 2026 清明
    "2026-04-06",
    # 2026 劳动节
    "2026-05-01", "2026-05-04", "2026-05-05",
    # 2026 端午
    "2026-06-19",
    # 2026 中秋+国庆
    "2026-09-25", "2026-10-01", "2026-10-02", "2026-10-05",
    "2026-10-06", "2026-10-07",
    # 2027 元旦(预估, 待官方公告确认)
    "2027-01-01",
}

_SESSIONS = ((dtime(9, 30), dtime(11, 30)), (dtime(13, 0), dtime(15, 0)))
_AUCTION = (dtime(9, 15), dtime(9, 25))


def close_hms() -> str:
    '收盘时刻 "HH:MM:SS"'
    return _SESSIONS[-1][1].strftime("%H:%M:%S")

_custom_cache: dict | None = None   # {data_dir: 覆盖表}; 见 _custom 的键控说明


def _custom(data_dir=None) -> dict:
    '用户覆盖表 data/trade_calendar.json: {"add_holidays": [...], "remove_holidays": [...]}'
    global _custom_cache
    key = str(data_dir or "data")
    if not isinstance(_custom_cache, dict) or key not in _custom_cache:
        if not isinstance(_custom_cache, dict):
            _custom_cache = {}
        try:
            p = Path(key) / "trade_calendar.json"
            _custom_cache[key] = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        except Exception:
            _custom_cache[key] = {}
    return _custom_cache[key]


def market_holidays(data_dir=None) -> list[str]:
    """管理端日期选择使用与服务端一致的休市日，周末单独判断。"""
    overrides = _custom(data_dir)
    holidays = set(HOLIDAYS).union(overrides.get("add_holidays", []))
    return sorted(holidays.difference(overrides.get("remove_holidays", [])))


def is_trading_day(d: date | str | None = None, data_dir=None, repo=None) -> bool:
    '是否交易日'
    if d is None:
        d = cn_now().date()
    if isinstance(d, str):
        d = date.fromisoformat(d[:10])
    # 1) 周末必休(含调休上班的周六日)
    if d.weekday() >= 5:
        return False
    ds = d.isoformat()
    # 2) 法定休市表(+用户覆盖)
    cus = _custom(data_dir)
    if ds in set(cus.get("remove_holidays", [])):
        return True
    if ds in HOLIDAYS or ds in set(cus.get("add_holidays", [])):
        return False

    if repo is not None and d < date.today():
        try:
            r = repo.execute_one("SELECT 1 FROM kline_daily WHERE date=? LIMIT 1", [ds])
            return bool(r)
        except Exception:
            pass
    return True


def is_trading_time(now: datetime | None = None, data_dir=None) -> bool:

    now = now or cn_now()
    if not is_trading_day(now.date(), data_dir=data_dir):
        return False
    t = now.time()
    return any(a <= t <= b for a, b in _SESSIONS)


def is_auction_time(now: datetime | None = None) -> bool:
    now = now or cn_now()
    if not is_trading_day(now.date()):
        return False
    return _AUCTION[0] <= now.time() <= _AUCTION[1]


def next_trading_day(d: date | None = None, data_dir=None) -> date:
    d = d or cn_now().date()
    for i in range(1, 30):
        nd = d + timedelta(days=i)
        if is_trading_day(nd, data_dir=data_dir):
            return nd
    return d + timedelta(days=1)


def trading_days_between(start: date | str, end: date | str, data_dir=None) -> int:
    """[start, end] 闭区间内的交易日天数(同一天=1天)。用于"持有天数(交易日)"展示,
    不能用自然日相减 —— 跨周末/假期会把非交易日也算进持有期。"""
    if isinstance(start, str):
        start = date.fromisoformat(start[:10])
    if isinstance(end, str):
        end = date.fromisoformat(end[:10])
    if end < start:
        return 0
    n = 0
    d = start
    while d <= end:
        if is_trading_day(d, data_dir=data_dir):
            n += 1
        d += timedelta(days=1)
    return n


def prev_trading_day(d: date | None = None, data_dir=None, repo=None) -> date:
    d = d or cn_now().date()
    for i in range(1, 30):
        pd_ = d - timedelta(days=i)
        if is_trading_day(pd_, data_dir=data_dir, repo=repo):
            return pd_
    return d - timedelta(days=1)


# A股一年的法定休市日(元旦/春节/清明/劳动/端午/中秋/国庆)历年都在 20 天上下。
# 明显少于这个数 = 该年的表还没补, 不是"那年休市少"。
_MIN_HOLIDAYS_PER_YEAR = 12
# 提前多久开始提醒下一年(国务院通常在前一年 11~12 月公布)
_LOOKAHEAD_DAYS = 75


def coverage_warning(data_dir=None, today: date | None = None) -> str:
    '休市表是否够用'
    d = today or cn_now().date()
    extra = set(_custom(data_dir).get("add_holidays") or [])
    years = {d.year, (d + timedelta(days=_LOOKAHEAD_DAYS)).year}
    msgs = []
    for year in sorted(years):
        p = str(year)
        n = len({h for h in HOLIDAYS if h.startswith(p)}
                | {str(h) for h in extra if str(h).startswith(p)})
        if n < _MIN_HOLIDAYS_PER_YEAR:
            when = "当年" if year == d.year else "下一年"
            msgs.append(f"{year}年休市表仅{n}天({when}), 疑似未补 —— "
                        f"未补则休市日会被当成交易日照常跑任务/下单")
    return "; ".join(msgs)


def calendar_info(data_dir=None) -> dict:
    """给前端/API 的日历摘要。"""
    today = cn_now().date()
    return {
        "today": today.isoformat(),
        "is_trading_day": is_trading_day(today, data_dir=data_dir),
        "is_trading_time": is_trading_time(data_dir=data_dir),
        "is_auction_time": is_auction_time(),
        "next_trading_day": next_trading_day(today, data_dir=data_dir).isoformat(),
        "holidays_year": sorted(h for h in HOLIDAYS if h.startswith(str(today.year))),
        "custom_overrides": _custom(data_dir),
        # 休市表缺失告警(空串=正常)。手工维护的常量必须有人盯, 否则到期静默失效。
        "coverage_warning": coverage_warning(data_dir, today),
    }
