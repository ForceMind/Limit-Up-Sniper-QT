from __future__ import annotations

import pytest

from app.services.model_metadata import (
    MIN_CURVE_POINTS,
    MetadataUpdateError,
    apply_backtest_curve,
    update_display_text,
)
from app.services.quant_models import Genome, ModelStore, QuantModel


def _curve(n: int = 120, step: float = 0.002) -> list[dict]:

    from datetime import date, timedelta
    d0 = date(2023, 1, 3)
    return [{"date": (d0 + timedelta(days=i)).isoformat(),
             "equity": round(1.0 * (1 + step) ** i, 6)} for i in range(n)]


@pytest.fixture()
def store(tmp_path):
    st = ModelStore(tmp_path)
    m = QuantModel(id="m_test", name="测试模型", source="manual",
                   genome=Genome(strategy_id="bar_nn_portfolio",
                                 params={"form": "演示说明 A", "in_rank": 7,
                                         "out_rank": 11, "scoring": "example_provider",
                                         "model_kind": "bar_nn_portfolio"}),
                   window={"start": "2015-01-01", "end": "2015-12-31"})
    st.save(m)
    return st


def test_curve_drives_metrics_and_window(store):
    res = apply_backtest_curve(store, "m_test", _curve())
    m = store.get("m_test")
    assert len(m.backtest_curve) == 120

    assert m.metrics.total_return > 0.2
    assert m.metrics.annual_return > 0.2
    assert m.metrics.sharpe > 0

    assert m.metrics.max_drawdown == 0.0

    assert m.window == {"start": "2023-01-03", "end": m.backtest_curve[-1]["date"]}
    assert res["before"]["window"] == {"start": "2015-01-01", "end": "2015-12-31"}


def test_recompute_overwrites_stale_metrics(store):

    apply_backtest_curve(store, "m_test", _curve(step=0.004))
    high = store.get("m_test").metrics.total_return
    apply_backtest_curve(store, "m_test", _curve(step=0.0005))
    low = store.get("m_test").metrics.total_return
    assert low < high, "重传更差的曲线, 指标却没跟着降 = 静默过期"


def test_drawdown_is_derived_from_dip(store):
    c = _curve(60)
    for i in range(30, 40):
        c[i]["equity"] = round(c[i]["equity"] * 0.85, 6)
    apply_backtest_curve(store, "m_test", c)
    assert store.get("m_test").metrics.max_drawdown < -0.1


@pytest.mark.parametrize("bad, why", [
    ("notalist", "curve 必须是数组"),
    ([1, 2, 3], "不是对象"),
    ([{"date": "2023-13-99", "equity": 1.0}] * 40, "date 非法"),
    ([{"date": "2023-01-03", "equity": "abc"}], "非数字"),
    ([{"date": "2023-01-03", "equity": 0.0}], "必须 >0"),
    ([{"date": "2023-01-03", "equity": -1.0}], "必须 >0"),
])
def test_bad_curve_rejected(store, bad, why):
    with pytest.raises(MetadataUpdateError) as e:
        apply_backtest_curve(store, "m_test", bad)
    assert why in str(e.value)

    assert store.get("m_test").backtest_curve == []


def test_non_finite_equity_rejected(store):

    c = _curve(40)
    c[7]["equity"] = float("inf")
    with pytest.raises(MetadataUpdateError) as e:
        apply_backtest_curve(store, "m_test", c)
    msg = str(e.value)
    assert "curve[7]" in msg and "有限" in msg, f"报错要说清是哪一点、为什么: {msg}"
    assert store.get("m_test").backtest_curve == []


def test_nan_equity_still_rejected(store):

    c = _curve(40)
    c[3]["equity"] = float("nan")
    with pytest.raises(MetadataUpdateError, match="有限"):
        apply_backtest_curve(store, "m_test", c)


def test_infinity_reachable_from_raw_json(store):

    import json
    body = json.loads('{"date": "2023-01-03", "equity": Infinity}')
    assert body["equity"] == float("inf")
    with pytest.raises(MetadataUpdateError, match="有限"):
        apply_backtest_curve(store, "m_test", _curve(40)[:-1] + [body])


def test_infinity_would_forge_full_drawdown(store):

    import math

    from app.services.quant_models import returns_from_curve, sharpe_maxdd_from_curve
    mid = _curve(40)
    mid[7]["equity"] = float("inf")
    assert sharpe_maxdd_from_curve(mid)[1] == -1.0, \
        "前提变了: inf 不再推出 -1.0 回撤, 本用例的锁定对象要重看"
    tail = _curve(40)
    tail[-1]["equity"] = float("inf")
    assert not math.isfinite(returns_from_curve(tail)[1])
    for polluted in (mid, tail):
        with pytest.raises(MetadataUpdateError):
            apply_backtest_curve(store, "m_test", polluted)


def test_normal_curve_unaffected_by_finite_check(store):

    c = _curve(40)
    c[-1]["equity"] = 1e12
    apply_backtest_curve(store, "m_test", c)
    m = store.get("m_test")
    assert len(m.backtest_curve) == 40
    assert m.metrics.total_return > 0
    assert m.metrics.max_drawdown > -1.0


def test_too_short_curve_rejected(store):
    with pytest.raises(MetadataUpdateError, match="不足以推导"):
        apply_backtest_curve(store, "m_test", _curve(MIN_CURVE_POINTS - 1))


def test_duplicate_dates_collapse_like_helpers(store):

    c = _curve(40)
    c.append({"date": c[0]["date"], "equity": 9.9})
    apply_backtest_curve(store, "m_test", c)
    saved = store.get("m_test").backtest_curve
    assert len({p["date"] for p in saved}) == len(saved)
    assert saved[0]["equity"] == 9.9
    assert saved == sorted(saved, key=lambda p: p["date"])


def test_missing_model_raises_lookup(store):
    with pytest.raises(LookupError):
        apply_backtest_curve(store, "m_nope", _curve())
    with pytest.raises(LookupError):
        update_display_text(store, "m_nope", {"note": "x"})


def test_display_text_updates_note_and_form(store):
    res = update_display_text(store, "m_test",
                              {"form": "新说明(不含数字)", "note": "口径说明"})
    m = store.get("m_test")
    assert m.genome.params["form"] == "新说明(不含数字)"
    assert m.note == "口径说明"

    assert m.genome.params["in_rank"] == 7
    assert m.genome.params["out_rank"] == 11
    assert res["before"]["form"] == "演示说明 A"


def test_display_text_updates_scoring_label(store):

    update_display_text(store, "m_test", {"scoring": "server_numpy"})
    m = store.get("m_test")
    assert m.genome.params["scoring"] == "server_numpy"
    assert m.genome.params["form"] == "演示说明 A"


@pytest.mark.parametrize("patch", [
    {"in_rank": 5},
    {"out_rank": 999},
    {"strategy_id": "x"},
    {"listed": True},

    {"model_kind": "something_else"},
    {"engine": "intraday_engine"},
])
def test_display_text_rejects_non_whitelisted(store, patch):
    with pytest.raises(MetadataUpdateError, match="不允许修改的字段"):
        update_display_text(store, "m_test", patch)
    p = store.get("m_test").genome.params
    assert p["in_rank"] == 7
    assert p["model_kind"] == "bar_nn_portfolio"


@pytest.mark.parametrize("patch", [
    {"annual_return": 0.9},
    {"total_return": 9.9},
    {"max_drawdown": 0.0},
    {"sharpe": 5.0},
    {"metrics": {"sharpe": 5.0}},
    {"window": {"start": "2000-01-01"}},
])
def test_metrics_cannot_be_hand_written(store, patch):

    with pytest.raises(MetadataUpdateError, match="由回测曲线推导"):
        update_display_text(store, "m_test", patch)
    assert store.get("m_test").metrics.annual_return == 0.0


def test_empty_patch_rejected(store):
    with pytest.raises(MetadataUpdateError, match="未指定"):
        update_display_text(store, "m_test", {})


def test_note_can_be_set_with_curve(store):
    apply_backtest_curve(store, "m_test", _curve(), note="口径: 可交易宇宙+择时+15/20bp")
    assert "可交易宇宙" in store.get("m_test").note


def _sparse_curve(n=80, step=5):

    from datetime import date, timedelta
    d0, v, out = date(2025, 5, 13), 1.0, []
    for i in range(n):
        v *= 1 + (0.03, -0.01, 0.02, -0.015, 0.025)[i % 5]
        out.append({"date": (d0 + timedelta(days=i * step)).isoformat(),
                    "equity": round(v, 8)})
    return out


def _intraday_model(mid, sharpe, listed=False):
    m = QuantModel(id=mid, name=f"盘中{mid}", source="evolution",
                   genome=Genome(strategy_id="intraday_news",
                                 params={"engine": "intraday_engine"}),
                   listed=listed)
    m.backtest_curve = _sparse_curve()
    m.metrics.sharpe = sharpe
    m.metrics.max_drawdown = -0.05
    m.metrics.total_return = 1.451
    m.metrics.annual_return = 1.188
    return m


def test_recompute_only_touches_intraday_and_lowers_sharpe(store):
    from app.services.model_metadata import recompute_intraday_sharpe
    store.save(_intraday_model("m_intra", 6.54, listed=True))
    daily = QuantModel(id="m_daily", name="日线", source="evolution",
                       genome=Genome(strategy_id="example_boll_breakout"))
    daily.backtest_curve = _sparse_curve()
    daily.metrics.sharpe = 6.54
    store.save(daily)

    res = recompute_intraday_sharpe(store, dry_run=False)
    ids = {c["id"] for c in res["changed"]}
    assert ids == {"m_intra"}, "只该动盘中模型; 日线引擎的夏普是真日频, 碰它是引入误差"
    assert store.get("m_intra").metrics.sharpe < 6.54
    assert store.get("m_daily").metrics.sharpe == 6.54


def test_recompute_does_not_touch_returns(store):

    from app.services.model_metadata import recompute_intraday_sharpe
    store.save(_intraday_model("m_intra", 6.54))
    recompute_intraday_sharpe(store, dry_run=False)
    m = store.get("m_intra")
    assert m.metrics.total_return == 1.451
    assert m.metrics.annual_return == 1.188


def test_recompute_does_not_touch_drawdown(store):

    from app.services.model_metadata import recompute_intraday_sharpe
    m = _intraday_model("m_intra", 6.54)
    m.metrics.max_drawdown = -0.0925
    store.save(m)
    res = recompute_intraday_sharpe(store, dry_run=False)
    assert store.get("m_intra").metrics.max_drawdown == -0.0925

    assert res["changed"][0]["max_drawdown_kept"] == -0.0925


def test_recompute_dry_run_changes_nothing(store):
    from app.services.model_metadata import recompute_intraday_sharpe
    store.save(_intraday_model("m_intra", 6.54))
    res = recompute_intraday_sharpe(store)
    assert res["dry_run"] is True
    assert res["n_changed"] == 1
    assert store.get("m_intra").metrics.sharpe == 6.54, "dry_run 不该落库"


def test_recompute_skips_models_without_curve(store):
    from app.services.model_metadata import recompute_intraday_sharpe
    m = _intraday_model("m_nocurve", 6.54)
    m.backtest_curve = []
    store.save(m)
    res = recompute_intraday_sharpe(store)
    assert res["n_changed"] == 0
    assert res["n_skipped_no_curve"] >= 1


def _flat_curve(n=80, step=5):

    from datetime import date, timedelta
    d0 = date(2025, 5, 13)
    return [{"date": (d0 + timedelta(days=i * step)).isoformat(), "equity": 1.0}
            for i in range(n)]


def test_recompute_writes_legitimate_zero_sharpe(store):

    from app.services.model_metadata import recompute_intraday_sharpe
    m = _intraday_model("m_flat", 6.54)
    m.backtest_curve = _flat_curve()
    store.save(m)
    res = recompute_intraday_sharpe(store, dry_run=False)
    assert res["n_skipped_no_curve"] == 0, "它有曲线, 不该被记成没曲线"
    assert res["n_sharpe_zero"] == 1
    assert {c["id"] for c in res["changed"]} == {"m_flat"}
    assert store.get("m_flat").metrics.sharpe == 0.0, "虚高的 6.54 必须被真值 0 覆盖"


def test_recompute_zero_sharpe_dry_run_still_dry(store):
    from app.services.model_metadata import recompute_intraday_sharpe
    m = _intraday_model("m_flat", 6.54)
    m.backtest_curve = _flat_curve()
    store.save(m)
    res = recompute_intraday_sharpe(store)
    assert res["n_changed"] == 1 and res["n_sharpe_zero"] == 1
    assert store.get("m_flat").metrics.sharpe == 6.54


def test_recompute_counts_too_few_points_as_no_curve(store):

    from app.services.model_metadata import recompute_intraday_sharpe
    m = _intraday_model("m_short", 6.54)
    m.backtest_curve = _sparse_curve()[:2]
    store.save(m)
    res = recompute_intraday_sharpe(store)
    assert res["n_changed"] == 0
    assert res["n_skipped_no_curve"] == 1
    assert res["n_sharpe_zero"] == 0


def test_recompute_is_idempotent(store):
    from app.services.model_metadata import recompute_intraday_sharpe
    store.save(_intraday_model("m_intra", 6.54))
    recompute_intraday_sharpe(store, dry_run=False)
    first = store.get("m_intra").metrics.sharpe
    again = recompute_intraday_sharpe(store, dry_run=False)
    assert again["n_changed"] == 0, "第二次不该再报变更"
    assert store.get("m_intra").metrics.sharpe == first
