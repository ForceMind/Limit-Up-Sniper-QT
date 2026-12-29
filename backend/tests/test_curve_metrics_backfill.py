'净值曲线补算 sharpe/max_drawdown 回归测试'
from __future__ import annotations

_CURVE = [{"date": f"2026-01-{d:02d}", "equity": e} for d, e in
          [(1, 100), (2, 110), (3, 105), (4, 120), (5, 115), (6, 130), (7, 128), (8, 140)]]


def test_sharpe_maxdd_from_curve():
    from app.services.quant_models import sharpe_maxdd_from_curve
    s, dd = sharpe_maxdd_from_curve(_CURVE)
    assert s != 0.0, "上升曲线应算出非0 sharpe"
    assert dd < 0.0, "曲线有回撤, max_drawdown 应为负"

    assert sharpe_maxdd_from_curve([{"date": "2026-01-01", "equity": 100}]) == (0.0, 0.0)
    assert sharpe_maxdd_from_curve([]) == (0.0, 0.0)


def _mk(mid, sharpe, mdd):
    from app.services.quant_models import QuantModel
    return QuantModel.from_json({
        "id": mid, "name": "t", "source": "evolution",
        "genome": {"strategy_id": "intraday_news", "params": {}},
        "metrics": {"sharpe": sharpe, "max_drawdown": mdd,
                    "total_return": 0.4, "n_trades": 205},
        "backtest_curve": _CURVE, "initial_capital": 30000,
    })


def test_save_backfills_zero_metrics(tmp_path):
    from app.services.quant_models import ModelStore
    store = ModelStore(tmp_path)
    store.save(_mk("m_zero", 0.0, 0.0))
    got = store.get("m_zero")
    assert got.metrics.sharpe != 0.0, "save 应从曲线补算 sharpe"
    assert got.metrics.max_drawdown < 0.0, "save 应从曲线补算 max_drawdown"


def test_save_does_not_override_real_metrics(tmp_path):
    from app.services.quant_models import ModelStore
    store = ModelStore(tmp_path)
    store.save(_mk("m_real", 1.5, -0.2))
    got = store.get("m_real")
    assert got.metrics.sharpe == 1.5, "已有真值不应被曲线补算覆盖"
    assert got.metrics.max_drawdown == -0.2


def test_save_backfills_only_missing(tmp_path):
    """混合: sharpe=0 缺失但 max_drawdown 已有真值 → 只补 sharpe, 保留回撤。

    正是盘中进化模型的情形(算了回撤没算 sharpe), "两者都为0才补"会漏。
    """
    from app.services.quant_models import ModelStore
    store = ModelStore(tmp_path)
    store.save(_mk("m_mixed", 0.0, -0.2))
    got = store.get("m_mixed")
    assert got.metrics.sharpe != 0.0, "缺失的 sharpe 应补算"
    assert got.metrics.max_drawdown == -0.2, "已有的 max_drawdown 应原样保留"
