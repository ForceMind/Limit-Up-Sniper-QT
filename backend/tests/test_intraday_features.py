"""模拟入场的行情时间边界和可选特征接口。"""
import copy
from collections import OrderedDict
from datetime import datetime, timedelta

import pytest

from app.backtest.intraday_features import compute_features, find_entry_bar
from app.services.nn_resolver import PrivateModelUnavailable


def make_bars(n_days: int = 3, per_day: int = 48) -> dict:
    times, o, h, low_, c, v = [], [], [], [], [], []
    day_idx: OrderedDict = OrderedDict()
    base = datetime(2025, 6, 2, 9, 35)
    k = 0
    for d in range(n_days):
        day0 = (base + timedelta(days=d)).replace(hour=9, minute=35)
        for j in range(per_day):
            t = day0 + timedelta(minutes=5 * j)
            times.append(t)
            px = 10.0 + 0.01 * k + 0.05 * ((k % 7) - 3)
            o.append(round(px, 3)); c.append(round(px + 0.02, 3))
            h.append(round(px + 0.06, 3)); low_.append(round(px - 0.05, 3))
            v.append(1000 + (k % 13) * 50)
            day_idx.setdefault(t.date(), []).append(k)
            k += 1
    return {"times": times, "open": o, "high": h, "low": low_, "close": c, "vol": v,
            "days": list(day_idx.keys()), "day_idx": day_idx}


def poison_future(b: dict, i: int) -> dict:
    p = copy.deepcopy(b)
    for j in range(i, len(p["times"])):
        p["high"][j] = 9999.0
        p["low"][j] = -9999.0
        p["close"][j] = 9999.0
        p["vol"][j] = 10 ** 9
        if j > i:
            p["open"][j] = 9999.0
    return p


def test_no_leakage_across_entry_points():
    bars = make_bars()
    for index in (48, 60, 95, 120):
        event_time = bars["times"][index] - timedelta(minutes=1)
        result = find_entry_bar(bars, event_time, sym="600001")
        assert result["ok"] is True and result["entry_i"] == index
        assert result == find_entry_bar(poison_future(bars, index), event_time, sym="600001")


def test_entry_uses_the_open_and_not_current_close():
    bars = make_bars()
    index = 60
    event_time = bars["times"][index] - timedelta(minutes=1)
    original = find_entry_bar(bars, event_time, sym="600001")
    modified = copy.deepcopy(bars)
    modified["open"][index] += 0.01
    again = find_entry_bar(modified, event_time, sym="600001")
    assert original["ok"] and again["ok"]
    assert again["entry_price"] == pytest.approx(original["entry_price"] + 0.01)


def test_optional_features_require_plugin(monkeypatch):
    monkeypatch.delenv("QT_PRIVATE_MODELS_PACKAGE", raising=False)
    with pytest.raises(PrivateModelUnavailable):
        compute_features(make_bars(), 60)


def test_explicit_feature_provider_receives_bars_and_requested_index(monkeypatch):
    bars = make_bars()

    def component(name, symbol):
        assert (name, symbol) == ("intraday_features", "compute_features")
        def compute(actual_bars, index):
            assert actual_bars is bars
            return {"open": actual_bars["open"][index]}
        return compute

    monkeypatch.setattr("app.services.nn_resolver.private_model_callable", component)
    assert compute_features(bars, 60) == {"open": bars["open"][60]}
