from __future__ import annotations

import pytest

from app.services import ai_peak, preferences


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    """把偏好文件指到 tmp —— 绝不碰真实 data/user_data/preferences.json。"""
    from app.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    yield


def test_falls_back_to_env_when_never_set():

    d = preferences.get_ai_cost_settings()
    assert set(d["source"].values()) == {"env"}
    from app.config import settings
    assert d["values"]["ai_daily_budget_cny"] == settings.ai_daily_budget_cny
    assert d["values"]["ai_peak_windows"] == settings.ai_peak_windows


def test_preference_overrides_env_and_marks_source():
    """①⑤ 设过的项走偏好, 且 source 如实标出来。"""
    preferences.set_ai_cost_settings({"ai_daily_budget_cny": 12.5})
    d = preferences.get_ai_cost_settings()
    assert d["values"]["ai_daily_budget_cny"] == 12.5
    assert d["source"]["ai_daily_budget_cny"] == "preference"
    assert d["source"]["ai_daily_max_calls"] == "env", "没设过的项不该被带成偏好"


def test_budget_gate_sees_new_limit_immediately():
    """② 额度闸**立刻**看到新上限 —— 不需要重启进程。"""
    from app.services import ai_budget
    preferences.set_ai_cost_settings({"ai_daily_budget_cny": 99.0,
                                      "ai_daily_max_calls": 42})
    lim = ai_budget.limits()
    assert lim["budget_cny"] == 99.0 and lim["max_calls"] == 42


def test_peak_switch_and_windows_take_effect_immediately():
    """② 峰谷开关与时段也立刻生效(计价与调度让路共用这个真源)。"""
    from datetime import datetime
    at = datetime(2026, 8, 18, 10, 0)
    preferences.set_ai_cost_settings({"ai_peak_pricing": True,
                                      "ai_peak_windows": "09:00-12:00"})
    assert ai_peak.is_peak(at) is True and ai_peak.tier(at) == "peak"

    preferences.set_ai_cost_settings({"ai_peak_windows": "20:00-22:00"})
    assert ai_peak.is_peak(at) is False, "改了时段就该立刻按新窗判定"

    preferences.set_ai_cost_settings({"ai_peak_pricing": False})
    assert ai_peak.tier(at) == "flat", "关掉开关后一律 flat(该供应商不分峰谷)"


@pytest.mark.parametrize("bad,why", [
    ({"ai_peak_windows": "9点到12点"}, "时段格式不对"),
    ({"ai_peak_windows": "25:00-26:00"}, "非法时刻"),
    ({"ai_deferrable_ratio": 0}, "比例必须 >0"),
    ({"ai_deferrable_ratio": 1.5}, "比例必须 ≤1"),
    ({"ai_daily_budget_cny": -1}, "上限不能为负"),
    ({"ai_daily_max_calls": -5}, "次数不能为负"),
    ({"ai_peak_pricing": "yes"}, "开关必须是布尔"),
])
def test_bad_values_rejected(bad, why):
    with pytest.raises(ValueError):
        preferences.set_ai_cost_settings(bad)


def test_rejection_is_all_or_nothing():
    """③ 一坏全拒: 不许"好的写进去、坏的忽略" —— 那会让调用方以为全成功了。"""
    preferences.set_ai_cost_settings({"ai_daily_budget_cny": 8.0})
    with pytest.raises(ValueError):
        preferences.set_ai_cost_settings({"ai_daily_budget_cny": 20.0,
                                          "ai_peak_windows": "乱写"})
    assert preferences.get_ai_cost_settings()["values"]["ai_daily_budget_cny"] == 8.0, (
        "整批拒绝失败: 坏值那批里的好值被写进去了")


def test_non_whitelisted_key_rejected():
    """④ 不许经这条通道改别的偏好。"""
    with pytest.raises(ValueError):
        preferences.set_ai_cost_settings({"realtime_quotes_enabled": False})


def test_empty_windows_means_no_peak():
    """时段留空 = 没有高峰窗 → 全天空闲价(配置坏了不改变既有行为的同一条)。"""
    from datetime import datetime
    preferences.set_ai_cost_settings({"ai_peak_pricing": True, "ai_peak_windows": ""})
    assert ai_peak.is_peak(datetime(2026, 8, 18, 10, 0)) is False
