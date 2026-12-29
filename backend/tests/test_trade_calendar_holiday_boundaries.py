'交易日历: 每段节假日的首日/尾日/开市日**显式**回归测试'
from __future__ import annotations

from datetime import date

import pytest

from app.services.trade_calendar import is_trading_day


_SEGMENTS = [
    ("元旦 1/1(四)~1/3(六)休, 1/5(一)开",
     ["2026-01-01", "2026-01-02"], "2026-01-05"),
    ("春节 2/15(日)~2/23(一)休, 2/24(二)开 —— 2/23 就是当年漏掉的那天",
     ["2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19", "2026-02-20",
      "2026-02-23"], "2026-02-24"),
    ("清明 4/4(六)~4/6(一)休, 4/7(二)开",
     ["2026-04-06"], "2026-04-07"),
    ("劳动节 5/1(五)~5/5(二)休, 5/6(三)开",
     ["2026-05-01", "2026-05-04", "2026-05-05"], "2026-05-06"),
    ("端午 6/19(五)~6/21(日)休, 6/22(一)开",
     ["2026-06-19"], "2026-06-22"),
    ("中秋 9/25(五)~9/27(日)休, 9/28(一)开",
     ["2026-09-25"], "2026-09-28"),
    ("国庆 10/1(四)~10/7(三)休, 10/8(四)开",
     ["2026-10-01", "2026-10-02", "2026-10-05", "2026-10-06", "2026-10-07"],
     "2026-10-08"),
]


@pytest.mark.parametrize("desc,closed,reopen", _SEGMENTS,
                         ids=[s[0].split(" ")[0] for s in _SEGMENTS])
def test_holiday_segment_boundaries(desc, closed, reopen, tmp_path):


    for d in closed:
        assert not is_trading_day(date.fromisoformat(d), data_dir=tmp_path), \
            f"{desc}: {d} 应休市, 内置表却判为交易日"
    assert is_trading_day(date.fromisoformat(reopen), data_dir=tmp_path), \
        f"{desc}: 节后开市日 {reopen} 被误判为休市"


def test_2026_02_23_regression(tmp_path):

    assert not is_trading_day(date(2026, 2, 23), data_dir=tmp_path)
    assert is_trading_day(date(2026, 2, 24), data_dir=tmp_path)


def test_weekday_shifted_workday_saturday_still_closed(tmp_path):
    '调休上班的周六 A 股也不开市(第 1 层规则)——拿春节后调休周六抽查'
    assert not is_trading_day(date(2026, 2, 14), data_dir=tmp_path)
    assert not is_trading_day(date(2026, 2, 28), data_dir=tmp_path)


def test_plain_weekdays_are_trading_days(tmp_path):
    """普通周内日照常开市 —— 防"把整月加进休市表"这类反向错误。"""
    for d in ("2026-03-02", "2026-07-15", "2026-11-10"):
        assert is_trading_day(date.fromisoformat(d), data_dir=tmp_path), f"{d} 应为交易日"
