from __future__ import annotations

from datetime import datetime

import pytest

from app.services import ai_audit, ai_peak
from app.services.news_ai import backlog_should_defer

SPEC = "09:00-12:00,14:00-18:00"
PEAK_AT = datetime(2026, 8, 17, 10, 0)


@pytest.fixture
def peak_off(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "ai_peak_pricing", False)


@pytest.fixture
def peak_on(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "ai_peak_pricing", True)
    monkeypatch.setattr(settings, "ai_peak_windows", SPEC)


def test_on_charges_peak_rate(peak_on):
    assert ai_peak.tier(PEAK_AT) == "peak"
    p = ai_audit._price_for("/tmp/nonexistent", "deepseek-v4-flash", at=PEAK_AT)
    assert (p["in"], p["out"], p["cache_in"]) == (2.0, 8.0, 0.04)


def test_off_charges_base_rate_even_inside_peak_window(peak_off):
    """① 开关关掉后, 即使时刻落在原高峰窗内也按基准价。"""
    assert ai_peak.is_peak(PEAK_AT) is False
    assert ai_peak.tier(PEAK_AT) == "flat"
    p = ai_audit._price_for("/tmp/nonexistent", "deepseek-v4-flash", at=PEAK_AT)
    assert (p["in"], p["out"], p["cache_in"]) == (1.0, 4.0, 0.02)


def test_flat_and_off_are_same_price_but_distinguishable(peak_on, monkeypatch):
    """"flat" 与 "off" 取价相同但**审计里分得清** —— 混成一个字, 换供应商后
    就说不清历史账单是按什么口径记的。"""
    off_at = datetime(2026, 8, 17, 13, 0)
    p_off = ai_audit._price_for("/tmp/nonexistent", "m", at=off_at)
    assert ai_peak.tier(off_at) == "off"
    from app.config import settings
    monkeypatch.setattr(settings, "ai_peak_pricing", False)
    p_flat = ai_audit._price_for("/tmp/nonexistent", "m", at=off_at)
    assert p_off == p_flat and ai_peak.tier(off_at) == "flat"


def test_off_disables_scheduling_deferral(peak_off):
    """② 关掉后周末高峰时段也不再让路(没差价就没有让路的理由)。"""
    defer, why = backlog_should_defer(PEAK_AT, trading_day=False, peak_spec=SPEC)
    assert defer is False and why == ""


def test_on_still_defers(peak_on):
    assert backlog_should_defer(PEAK_AT, trading_day=False, peak_spec=SPEC)[0] is True


def test_status_tells_the_truth_about_the_switch(tmp_path, peak_off):
    """③ 状态接口不许在关掉后还回显窗口。"""
    from app.services import ai_budget
    st = ai_budget.status(tmp_path)
    assert st["peak_pricing"] is False
    assert st["peak_windows"] == ""
    assert st["price_tier_now"] == "flat"


WEEKEND_PEAK_AT = datetime(2026, 8, 22, 10, 0)
WEEKDAY_PEAK_AT = datetime(2026, 8, 19, 10, 0)


def test_weekend_is_never_peak_even_inside_window(peak_on):
    """周末统一低谷价: 即使时刻落在配置的高峰窗内, 也不算高峰。"""
    assert ai_peak.is_peak(WEEKEND_PEAK_AT) is False
    assert ai_peak.tier(WEEKEND_PEAK_AT) == "off"


def test_weekday_same_time_still_peaks(peak_on):
    """回归: 工作日同一时刻、同一窗口, 行为不受周末判断影响。"""
    assert ai_peak.is_peak(WEEKDAY_PEAK_AT) is True
    assert ai_peak.tier(WEEKDAY_PEAK_AT) == "peak"


def test_switch_off_beats_weekend_too(peak_off):
    """回归: 总开关关闭时, 不论周几 tier 都是 "flat"(既有行为, 不因新增周末
    判断而改变)。"""
    assert ai_peak.tier(WEEKEND_PEAK_AT) == "flat"
    assert ai_peak.tier(WEEKDAY_PEAK_AT) == "flat"
