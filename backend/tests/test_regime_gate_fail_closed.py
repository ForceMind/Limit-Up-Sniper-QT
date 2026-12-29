"""市场宽度闸门对盘中开仓与退出的约束。"""
from __future__ import annotations

import asyncio
import logging
import types
from datetime import datetime

import pytest

from app.services.nn_resolver import PrivateModelUnavailable

from app.services import intraday_signal, market_state

NORMAL_KEYS = {"status", "new_news", "analyzed", "signals"}


@pytest.fixture
def poll(tmp_path, monkeypatch):
    market_state.invalidate()
    monkeypatch.setitem(market_state._last_good, "regime", None)
    monkeypatch.setitem(market_state._last_good, "day", None)
    monkeypatch.setitem(market_state._alarmed, "day", None)
    calls = {"trade": 0, "exit": 0}

    def _exit(*a, **k):
        calls["exit"] += 1

    def _trade(*a, **k):
        calls["trade"] += 1
        return {"status": "ok", "new_news": 0, "analyzed": 0, "signals": 0}

    def component(name, interface):
        assert name == "intraday_signal"
        if interface == "poll_once":
            return _trade
        if interface == "close_positions":
            return _exit
        raise PrivateModelUnavailable(interface)

    monkeypatch.setattr(intraday_signal, "private_model_callable", component)
    alarms: list[tuple] = []
    from app.services import ops_notify
    monkeypatch.setattr(ops_notify, "alarm", lambda kind, title, detail, **kw: alarms.append((kind, title)))
    day = {"now": datetime(2026, 10, 30, 10, 0)}
    monkeypatch.setattr("app.services.trade_calendar.cn_now", lambda: day["now"])
    reg = {"v": "neutral"}

    def _regime(repo):
        if isinstance(reg["v"], Exception):
            raise reg["v"]
        return reg["v"]

    monkeypatch.setattr(market_state, "regime", _regime)

    def run():
        return asyncio.run(intraday_signal.poll_once(types.SimpleNamespace(repo=None), str(tmp_path)))

    return types.SimpleNamespace(run=run, calls=calls, alarms=alarms, reg=reg, day=day)


def test_unavailable_pauses_new_positions_and_alarms_once_per_day(poll):
    poll.reg["v"] = "unknown"
    r = poll.run()
    assert poll.calls["trade"] == 0, f"弱市闸算不出仍在开新仓: {r}"
    assert r["signals"] == 0 and r["regime"] == "unknown" and r["regime_source"] == "unavailable"
    assert "暂停开新仓" in r["reason"]
    assert poll.calls["exit"] == 1, "出场不能被弱市闸拦住"
    assert poll.alarms == [("regime", "弱市闸算不出, 已暂停开新仓")]
    poll.run()
    assert poll.calls["trade"] == 0 and len(poll.alarms) == 1, "同一天不许每个 tick 都告警"


def test_exception_no_longer_treated_as_neutral(poll):
    poll.reg["v"] = RuntimeError("宽度查询炸了")
    r = poll.run()
    assert poll.calls["trade"] == 0, "闸门异常仍按中性放行开新仓"
    assert r["regime_source"] == "unavailable"


def test_live_non_weak_unchanged(poll):
    for v in ("neutral", "strong"):
        poll.reg["v"] = v
        r = poll.run()
        assert set(r) == NORMAL_KEYS, f"正常日返回体变了: {r}"
    assert poll.calls["trade"] == 2 and poll.alarms == []


def test_live_weak_still_pauses_with_same_shape(poll):
    poll.reg["v"] = "weak"
    r = poll.run()
    assert r == {"status": "ok", "new_news": 0, "analyzed": 0, "signals": 0, "regime": "weak"}
    assert poll.calls["trade"] == 0 and poll.calls["exit"] == 1


def test_last_good_same_day_is_reused_with_source_and_warning(poll, caplog):
    poll.reg["v"] = "neutral"
    poll.run()
    poll.reg["v"] = "unknown"
    with caplog.at_level(logging.WARNING):
        r = poll.run()
    assert poll.calls["trade"] == 2, "今天已有可信判定(中性), 算不出时应沿用并照常开仓"
    assert r["regime"] == "neutral" and r["regime_source"] == "last_good"
    assert "沿用今日最后一次成功判定" in caplog.text and poll.alarms == []


def test_last_good_weak_same_day_keeps_pausing(poll):
    poll.reg["v"] = "weak"
    poll.run()
    poll.reg["v"] = RuntimeError("又炸了")
    r = poll.run()
    assert poll.calls["trade"] == 0
    assert r["regime"] == "weak" and r["regime_source"] == "last_good"


def test_last_good_expires_across_days(poll):
    poll.reg["v"] = "strong"
    poll.run()
    poll.day["now"] = datetime(2026, 11, 2, 9, 35)
    poll.reg["v"] = "unknown"
    r = poll.run()
    assert r["regime_source"] == "unavailable", "昨天的判定不许延续到今天"
    assert poll.calls["trade"] == 1


def test_gate_regime_sources(poll):
    poll.reg["v"] = "unknown"
    assert market_state.gate_regime(None) == ("unknown", "unavailable")
    poll.reg["v"] = "weak"
    assert market_state.gate_regime(None) == ("weak", "live")
    poll.reg["v"] = "unknown"
    assert market_state.gate_regime(None) == ("weak", "last_good")
