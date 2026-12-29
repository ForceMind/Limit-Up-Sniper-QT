from __future__ import annotations

from app.services.quant_models import (
    Genome,
    ModelStore,
    QuantModel,
    returns_from_curve,
)


def _curve(pairs):
    return [{"date": d, "equity": v} for d, v in pairs]


def test_returns_from_curve_basic():
    """半年翻倍 → 年化应接近 300%((1+1)^2-1)。"""
    tot, ann = returns_from_curve(_curve([
        ("2026-01-01", 1.0), ("2026-04-01", 1.5), ("2026-07-01", 2.0)]))
    assert abs(tot - 1.0) < 1e-6
    assert 2.5 < ann < 3.5, ann


def test_short_span_does_not_extrapolate():
    """跨度不足 7 天不外推年化 —— 否则 3 天涨 5% 会算出天文数字。"""
    tot, ann = returns_from_curve(_curve([
        ("2026-07-01", 1.0), ("2026-07-02", 1.03), ("2026-07-03", 1.05)]))
    assert abs(tot - 0.05) < 1e-6
    assert ann == 0.0, f"短跨度不该外推年化, 得到 {ann}"


def test_edge_cases():
    assert returns_from_curve([]) == (0.0, 0.0)
    assert returns_from_curve(_curve([("2026-07-01", 1.0)])) == (0.0, 0.0)
    assert returns_from_curve(_curve([
        ("2026-01-01", 0.0), ("2026-04-01", 1.0), ("2026-07-01", 2.0)])) == (0.0, 0.0)


def test_save_backfills_annual_return(tmp_path):

    store = ModelStore(str(tmp_path))
    m = QuantModel(id="m_x", name="盘中进化·测试", source="evolution",
                   genome=Genome(strategy_id="intraday"))
    m.metrics.sharpe = 5.3
    m.metrics.n_trades = 331
    m.metrics.annual_return = 0.0
    m.backtest_curve = _curve([("2026-01-01", 1.0), ("2026-04-01", 1.3), ("2026-07-01", 1.6)])
    store.save(m)

    got = store.get("m_x")
    assert got.metrics.annual_return != 0.0, "年化仍是 0, 兜底没生效"
    assert got.metrics.total_return != 0.0
    assert got.metrics.sharpe == 5.3, "不该覆盖引擎已算出的真值"


def test_save_does_not_overwrite_real_values(tmp_path):
    """引擎已算出年化时不能被曲线估算覆盖(口径可能不同)。"""
    store = ModelStore(str(tmp_path))
    m = QuantModel(id="m_y", name="日线模型", source="seed",
                   genome=Genome(strategy_id="daily"))
    m.metrics.annual_return = 0.977
    m.metrics.total_return = 0.5
    m.backtest_curve = _curve([("2026-01-01", 1.0), ("2026-07-01", 9.9)])
    store.save(m)
    got = store.get("m_y")
    assert got.metrics.annual_return == 0.977
    assert got.metrics.total_return == 0.5
