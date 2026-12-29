from datetime import datetime

from app.services.ai_peak import parse_windows as _parse_peak_windows
from app.services.news_ai import backlog_should_defer

SPEC = "09:00-12:00,14:00-18:00"


def _at(hh, mm):


    return datetime(2026, 8, 17, hh, mm)


def test_parse_windows():
    assert _parse_peak_windows(SPEC) == [(540, 720), (840, 1080)]
    assert _parse_peak_windows("") == []
    assert _parse_peak_windows("垃圾,25:00-26:00,10:00-09:00,a-b") == []
    assert _parse_peak_windows("垃圾段,09:30-10:00") == [(570, 600)]


def test_weekend_peak_defers():
    defer, why = backlog_should_defer(_at(15, 0), trading_day=False, peak_spec=SPEC)
    assert defer and "让路" in why


def test_weekend_offpeak_runs():
    for hh, mm in ((12, 0), (13, 30), (18, 0), (8, 59), (23, 0)):
        defer, _ = backlog_should_defer(_at(hh, mm), trading_day=False, peak_spec=SPEC)
        assert not defer, f"{hh}:{mm:02d} 是空闲时段, 不该让路"


def test_trading_day_before_1645_never_defers():

    for hh, mm in ((9, 30), (10, 0), (11, 59), (14, 0), (15, 30), (16, 44)):
        defer, _ = backlog_should_defer(_at(hh, mm), trading_day=True, peak_spec=SPEC)
        assert not defer, f"交易日 {hh}:{mm:02d} 是交易依赖窗口, 不许为省钱让路"


def test_trading_day_after_1645_defers_in_peak():
    assert backlog_should_defer(_at(16, 45), trading_day=True, peak_spec=SPEC)[0]
    assert backlog_should_defer(_at(17, 30), trading_day=True, peak_spec=SPEC)[0]

    assert not backlog_should_defer(_at(18, 0), trading_day=True, peak_spec=SPEC)[0]


def test_peak_boundary_left_closed_right_open():
    assert backlog_should_defer(_at(9, 0), trading_day=False, peak_spec=SPEC)[0]
    assert not backlog_should_defer(_at(12, 0), trading_day=False, peak_spec=SPEC)[0]


def test_empty_or_broken_spec_falls_back_to_always_run():

    for spec in ("", "乱写的", "25:00-99:00"):
        defer, why = backlog_should_defer(_at(15, 0), trading_day=False, peak_spec=spec)
        assert not defer and why == ""
