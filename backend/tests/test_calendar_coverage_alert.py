'休市表缺失提醒'
from __future__ import annotations

import json
from datetime import date

import pytest

from app.services import trade_calendar as tc


@pytest.fixture(autouse=True)
def _reset_custom_cache():
    """覆盖表是进程内缓存的, 不清会串测试。"""
    tc._custom_cache = None
    yield
    tc._custom_cache = None


def test_well_covered_year_is_silent():
    """2026 表是齐的 —— 不能误报, 否则告警会被当噪音忽略。"""
    assert tc.coverage_warning(today=date(2026, 3, 1)) == ""


def test_incomplete_year_is_flagged():
    """2027 只有 1 天 → 当年必须告警。"""
    w = tc.coverage_warning(today=date(2027, 3, 1))
    assert "2027" in w and "当年" in w


def test_next_year_flagged_in_advance():
    """提前约 75 天预警 —— 国务院通常前一年 11~12 月公布, 要留出补表时间。"""
    w = tc.coverage_warning(today=date(2026, 11, 20))
    assert "2027" in w and "下一年" in w
    assert tc.coverage_warning(today=date(2026, 6, 1)) == "", "半年前就报会变成长期噪音"


def test_custom_holidays_satisfy_coverage(tmp_path):

    days = [f"2027-02-{d:02d}" for d in range(1, 16)]
    (tmp_path / "trade_calendar.json").write_text(
        json.dumps({"add_holidays": days}), encoding="utf-8")
    assert tc.coverage_warning(data_dir=tmp_path, today=date(2027, 3, 1)) == ""


def test_calendar_info_exposes_warning():
    """字段要在 API 摘要里, 后台才看得见。"""
    assert "coverage_warning" in tc.calendar_info()


def test_warning_names_the_consequence():
    """告警要说清后果 —— 只说"表不全"没人会动。"""
    w = tc.coverage_warning(today=date(2027, 3, 1))
    assert "交易日" in w and ("下单" in w or "任务" in w)
