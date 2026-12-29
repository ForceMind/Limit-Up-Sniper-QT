"""模型目录兼容旧盘中标识和标准引擎字段。"""
from __future__ import annotations

from app.services.quant_models import (
    Genome,
    ModelMetrics,
    ModelStore,
    QuantModel,
    is_intraday_model,
)


def _model(mid, strategy_id, *, listed=True, engine=None, initial_capital=500000.0):
    params = {"engine": engine} if engine else {}
    g = Genome(strategy_id=strategy_id, params=params, max_positions=5, max_exposure_pct=0.8)
    return QuantModel(id=mid, name=mid, source="test", genome=g,
                      metrics=ModelMetrics(), listed=listed,
                      initial_capital=initial_capital)


def test_is_intraday_model_by_strategy_id():

    assert is_intraday_model(_model("m1", "intraday_news")) is True


def test_is_intraday_model_by_engine_param_forward_compat():

    assert is_intraday_model(_model("m2", "whatever", engine="intraday_engine")) is True


def test_daily_model_not_intraday():
    assert is_intraday_model(_model("m3", "example_ma_golden_cross")) is False


def test_listed_intraday_filter_selects_only_intraday(tmp_path):
    """复现 _auto_trade_intraday 的过滤: 上架盘中模型应被选中(旧 engine 过滤会选0个)。"""
    store = ModelStore(str(tmp_path))
    store.save(_model("m_intra", "intraday_news", listed=True))
    store.save(_model("m_daily", "example_ma_golden_cross", listed=True))
    store.save(_model("m_intra_unlisted", "intraday_news", listed=False))
    selected = [m for m in store.list() if m.listed and is_intraday_model(m)]
    assert [m.id for m in selected] == ["m_intra"]
