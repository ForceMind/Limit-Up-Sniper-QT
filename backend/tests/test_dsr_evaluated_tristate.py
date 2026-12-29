'DSR「算没算过」必须是**三态**, 不能压成两态'
from __future__ import annotations

import json
from datetime import date

import pytest

from app.services.overfit_stats import deflated_sharpe_ratio
from app.services.quant_models import (
    Genome,
    ModelMetrics,
    ModelStore,
    QuantModel,
    evaluate_model,
)


SYNTHETIC_SHARPE = -0.1
SYNTHETIC_SR0 = 0.35
SYNTHETIC_TRIALS = 100
SYNTHETIC_OBS = 252


@pytest.fixture()
def store(tmp_path) -> ModelStore:
    return ModelStore(str(tmp_path))


def _mk(mid: str = "m_t", **kw) -> QuantModel:
    return QuantModel(id=mid, name="测试模型", source="evolution",
                      genome=Genome(strategy_id="example_ma_golden_cross"), **kw)


def test_default_metrics_means_not_evaluated():
    """默认构造 = 没算过。旧平台导入(api/models.py)就走这条, 不传 dsr。"""
    assert ModelMetrics().dsr_evaluated is False
    assert ModelMetrics().dsr == 0.0


def test_backtest_failure_marks_not_evaluated(store):
    """回测失败 → DSR 根本没机会算, 必须显式 False(而不是靠默认值蒙混)。"""
    class _Failing:
        def run(self, cfg):
            return type("R", (), {"error": "无行情数据", "stats": {}, "equity_curve": []})()

    m = evaluate_model(_mk(), backtest_service=_Failing(),
                       start=date(2025, 1, 1), end=date(2025, 6, 30), n_trials=7)
    assert m.metrics.dsr_evaluated is False
    assert m.metrics.dsr == 0.0
    assert m.metrics.n_trials == 7


def test_round_punches_synthetic_dsr_through_to_zero():
    '先钉住前提: 真实数值下原始 DSR > 0, 但 round(x, 4) 就是 0.0'
    res = deflated_sharpe_ratio(SYNTHETIC_SHARPE, n_trials=SYNTHETIC_TRIALS,
                                n_observations=SYNTHETIC_OBS, sr0=SYNTHETIC_SR0)
    assert res.deflated_sharpe > 0.0
    assert res.deflated_sharpe == pytest.approx(5.736e-13, rel=0.02)
    assert round(float(res.deflated_sharpe), 4) == 0.0
    assert res.significant is False


def test_deflated_to_zero_still_counts_as_evaluated(store):
    """亏损策略被打折打穿 → dsr 落库 0.0, 但 dsr_evaluated 必须是 True。

    这就是"最该被红牌罚下"的那一类: 前端不能再把它和"从没量过"混为一谈。
    """

    curve = [{"date": f"d{i}", "value": 1_000_000.0 * (0.999 ** i) + (i % 3)}
             for i in range(SYNTHETIC_OBS + 1)]

    class _Losing:
        def run(self, cfg):
            return type("R", (), {
                "error": None,
                "stats": {"sharpe": -0.8, "total_return": -0.22, "annual_return": -0.3,
                          "max_drawdown": -0.25, "win_rate": 0.31, "n_trades": 140},
                "equity_curve": curve,
            })()

    m = evaluate_model(_mk(), backtest_service=_Losing(),
                       start=date(2025, 1, 1), end=date(2025, 12, 31), n_trials=SYNTHETIC_TRIALS)
    assert m.metrics.dsr == 0.0
    assert m.metrics.dsr_evaluated is True
    assert m.metrics.dsr_significant is False


def test_evolution_requires_user_provider(store, monkeypatch):
    import pytest
    from app.services.nn_resolver import PrivateModelUnavailable
    from app.services.quant_evolution import evolve
    monkeypatch.delenv("QT_PRIVATE_MODELS_PACKAGE", raising=False)
    with pytest.raises(PrivateModelUnavailable):
        evolve(store=store, strategy_engine=None, backtest_service=None,
               start=date(2025, 1, 1), end=date(2025, 4, 10),
               generations=1, population_size=6, keep_top=2, seed=1)


def _legacy(dsr: float, **extra) -> dict:
    """一条 dsr_evaluated 字段上线**之前**落库的模型 JSON。"""
    m = {"sharpe": 1.2, "total_return": 0.3, "annual_return": 0.2, "max_drawdown": -0.1,
         "win_rate": 0.5, "n_trades": 50, "dsr": dsr, "dsr_significant": False,
         "n_trials": 48}
    m.update(extra)
    return {"id": "m_legacy", "name": "存量模型", "source": "evolution",
            "genome": {"strategy_id": "example_ma_golden_cross"}, "metrics": m}


def test_legacy_positive_dsr_is_proven_evaluated():
    '存量 dsr>0 → True'
    m = QuantModel.from_json(_legacy(0.4139))
    assert m.metrics.dsr_evaluated is True


def test_legacy_zero_dsr_is_unknown_not_false():
    '存量 dsr==0.0 → None(未知)'
    m = QuantModel.from_json(_legacy(0.0))
    assert m.metrics.dsr_evaluated is None


@pytest.mark.parametrize("stored,expect", [(True, True), (False, False), (None, None)])
def test_explicit_flag_round_trips(stored, expect):
    """字段在就原样采信, 显式 null 保持 None(不被默认值改写成"没算过")。"""
    m = QuantModel.from_json(_legacy(0.0, dsr_evaluated=stored))
    assert m.metrics.dsr_evaluated is expect


def test_unknown_is_sticky_through_save_and_reload(store):
    """未知必须**黏住**: 存量记录存回去再读出来, 仍然是 None 而不是 False。

    否则一次无关的保存(改个备注/上架)就把"未知"洗成"没算过"。
    """
    m = QuantModel.from_json(_legacy(0.0))
    store.save(m)
    raw = json.loads((store.dir / "m_legacy.json").read_text(encoding="utf-8"))
    assert raw["metrics"]["dsr_evaluated"] is None
    assert store.get("m_legacy").metrics.dsr_evaluated is None


def test_legacy_positive_dsr_upgraded_on_save(store):
    """存量 dsr>0 落盘时补上 True —— 这条推断有证据, 可以固化。"""
    m = QuantModel.from_json(_legacy(0.4139))
    store.save(m)
    raw = json.loads((store.dir / "m_legacy.json").read_text(encoding="utf-8"))
    assert raw["metrics"]["dsr_evaluated"] is True


def test_to_json_carries_tristate():
    """/api/models 直接返回 to_json() —— 三态必须在 metrics 里。"""
    for flag in (True, False, None):
        j = _mk(metrics=ModelMetrics(dsr=0.0, dsr_evaluated=flag)).to_json()
        assert j["metrics"]["dsr_evaluated"] is flag


def test_front_payload_carries_tristate(tmp_path):
    """用户端 compat 载荷同样要带 —— 否则那一侧还是两态。"""
    from app.api.compat import _model_to_front

    for flag in (True, False, None):
        m = _mk(metrics=ModelMetrics(dsr=0.0, dsr_evaluated=flag))
        assert _model_to_front(m, tmp_path)["metrics"]["dsr_evaluated"] is flag


class _FakeEngine:
    def __init__(self, known: set[str]):
        self._known = known

    def has(self, strategy_id: str) -> bool:
        return strategy_id in self._known


def _model_with(mid: str, strategy_id: str, dsr_evaluated: bool | None) -> QuantModel:
    return QuantModel(id=mid, name="测试模型", source="evolution",
                      genome=Genome(strategy_id=strategy_id),
                      metrics=ModelMetrics(dsr_evaluated=dsr_evaluated))


def test_unsupported_strategy_engine_excluded_from_targets():

    supported = _model_with("m_ok", "example_ma_golden_cross", dsr_evaluated=None)
    unsupported = _model_with("m_bar_nn", "bar_nn_portfolio", dsr_evaluated=None)
    eng = _FakeEngine({"example_ma_golden_cross"})

    from app.services.quant_models import dsr_backfill_targets
    targets, skipped = dsr_backfill_targets([supported, unsupported], eng)

    assert [m.id for m in targets] == ["m_ok"]
    assert skipped == 1


def test_already_known_dsr_not_reconsidered_regardless_of_engine():
    """dsr_evaluated 已经是 True/False(不是None)的模型不该再被挑中——不管引擎支不支持。"""
    already_true = _model_with("m_a", "bar_nn_portfolio", dsr_evaluated=True)
    already_false = _model_with("m_b", "example_ma_golden_cross", dsr_evaluated=False)
    eng = _FakeEngine({"example_ma_golden_cross", "bar_nn_portfolio"})

    from app.services.quant_models import dsr_backfill_targets
    targets, skipped = dsr_backfill_targets([already_true, already_false], eng)

    assert targets == []
    assert skipped == 0


def test_limit_caps_target_count():
    models = [_model_with(f"m_{i}", "example_ma_golden_cross", dsr_evaluated=None) for i in range(15)]
    eng = _FakeEngine({"example_ma_golden_cross"})

    from app.services.quant_models import dsr_backfill_targets
    targets, skipped = dsr_backfill_targets(models, eng, limit=10)

    assert len(targets) == 10
    assert skipped == 0


def test_evaluation_failed_true_after_backtest_error(store):
    """回测失败(dsr_evaluated 显式 False) → evaluation_failed 说"该跳过写回"。"""
    from app.services.quant_models import evaluation_failed

    class _Failing:
        def run(self, cfg):
            return type("R", (), {"error": "无行情数据", "stats": {}, "equity_curve": []})()

    m = evaluate_model(_mk(), backtest_service=_Failing(),
                       start=date(2025, 1, 1), end=date(2025, 6, 30), n_trials=7)
    assert evaluation_failed(m) is True


def test_evaluation_not_failed_after_success(store):
    """回测成功(哪怕 dsr 打折打穿成0.0) → evaluation_failed 说"可以写回"。"""
    from app.services.quant_models import evaluation_failed

    class _Succeeding:
        def run(self, cfg):
            return type("R", (), {
                "error": None, "stats": {"sharpe": -0.052},
                "equity_curve": [{"date": "2025-01-02", "equity": 1_000_000.0 * (1 + i * 1e-6)}
                                 for i in range(260)],
            })()

    m = evaluate_model(_mk(), backtest_service=_Succeeding(),
                       start=date(2025, 1, 1), end=date(2025, 12, 31), n_trials=100)
    assert m.metrics.dsr_evaluated is True
    assert evaluation_failed(m) is False


def test_evaluation_not_failed_when_never_evaluated():
    """从没跑过评估(默认/未知) → 不该被当成"失败", 只是没数据可判——
    调用方不会拿一个从没评估过的模型去问这个闸门, 但闸门本身的语义不能反。"""
    from app.services.quant_models import evaluation_failed

    assert evaluation_failed(_mk(metrics=ModelMetrics(dsr_evaluated=None))) is False
