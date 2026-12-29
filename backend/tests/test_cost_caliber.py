'成本口径对照'
from __future__ import annotations

import pytest

from app.services import cost_caliber as cc
from app.services.quant_models import Genome, ModelMetrics, QuantModel


def _model(strategy_id="example_ma_golden_cross", hold=5, params=None):
    return QuantModel(id="m_c", name="口径测试", source="test",
                      genome=Genome(strategy_id=strategy_id, holding_days=hold,
                                    params=params or {}),
                      metrics=ModelMetrics(), initial_capital=300_000.0)


def test_live_caliber_follows_fee_constants(monkeypatch):

    before = cc._live_bp()
    monkeypatch.setattr("app.services.paper_account.IMPACT_COST_RATE", 0.0)
    after = cc._live_bp()
    assert after[0] < before[0], "冲击成本归零后实盘买入口径必须变低"
    assert round(before[0] - after[0], 1) == 12.4, "差值应恰为冲击成本 12.4bp"


def test_sell_side_carries_stamp_duty():
    """卖出比买入多 5bp 印花税 —— 三套口径都应满足。"""
    for fn in (cc._live_bp, cc._daily_backtest_bp, cc._intraday_backtest_bp):
        buy, sell = fn()
        assert round(sell - buy, 1) == 5.0, f"{fn.__name__} 卖出侧印花税不对"


def test_shorter_holding_means_bigger_gap():
    """持有期越短往返越多, 口径差被放大 —— 这正是要标注的核心信息。"""
    d5 = cc.describe(_model(hold=5))
    d1 = cc.describe(_model(hold=1))
    assert d1["annual_gap_pp"] > d5["annual_gap_pp"] * 4
    assert d1["roundtrip_gap_bp"] == d5["roundtrip_gap_bp"], "单次往返差与持有期无关"


def test_gap_is_positive_backtest_is_optimistic():

    for m in (_model(), _model("intraday_news", hold=1)):
        assert cc.describe(m)["annual_gap_pp"] > 0


def test_intraday_uses_its_own_caliber():

    intra = cc.describe(_model("intraday_news", hold=1))
    daily = cc.describe(_model(hold=1))
    assert intra["backtest_label"] == "盘中回测"
    assert intra["roundtrip_gap_bp"] < daily["roundtrip_gap_bp"]


def test_unknown_caliber_returns_none_not_a_guess():
    """bar级NN 走离线研究回测(自带成本模型), 硬套平台口径等于编数字。"""
    assert cc.describe(_model(params={"engine": "external_rebalance"})) is None


def test_note_is_human_readable():
    note = cc.describe(_model(hold=5))["note"]
    for frag in ("日线回测", "实盘", "bp", "持有约5日", "pp"):
        assert frag in note


@pytest.mark.parametrize("bad", [None, object()])
def test_malformed_model_does_not_raise(bad):
    """模型结构异常时返回 None 而不是炸掉整个列表端点。"""
    assert cc.describe(bad) is None
