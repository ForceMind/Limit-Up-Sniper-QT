from __future__ import annotations

import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import models as models_api
from app.services.quant_models import Genome, ModelMetrics, ModelStore, QuantModel


class _FailingBacktest:
    """总是失败的假回测服务(数据源故障的最简复现)。"""
    def run(self, cfg):
        return type("R", (), {"error": "无行情数据", "stats": {}, "equity_curve": []})()


REAL_SHARPE = 1.23
REAL_RETURN = 0.42
REAL_TRADES = 88


def _mk_evaluated_model(mid: str) -> QuantModel:
    """一个**已经有真实历史指标**的模型(模拟"之前回测成功过,现在要再跑一次")。"""
    return QuantModel(
        id=mid, name="真实指标模型", source="evolution",
        genome=Genome(strategy_id="example_macd_golden"),
        metrics=ModelMetrics(sharpe=REAL_SHARPE, total_return=REAL_RETURN,
                             n_trades=REAL_TRADES, dsr_evaluated=True),
    )


@pytest.fixture
def env(tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(models_api.router)
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path), db=None)
    app.state.strategy_engine = types.SimpleNamespace()

    monkeypatch.setattr(models_api, "_backtest_service", lambda request: _FailingBacktest())
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path)


def test_manual_backtest_endpoint_keeps_old_metrics_on_failure(env):
    """手动回测按钮(/api/models/{id}/backtest): 失败时保留原指标, 报 422 不是 200。"""
    m = _mk_evaluated_model("m_manual")
    ModelStore(str(env.dd)).save(m)

    r = env.client.post("/api/models/m_manual/backtest")
    assert r.status_code == 422, r.text
    assert "回测失败" in r.json()["detail"]

    reloaded = ModelStore(str(env.dd)).get("m_manual")
    assert reloaded.metrics.sharpe == REAL_SHARPE, "失败的回测不该把真实sharpe清零覆盖"
    assert reloaded.metrics.total_return == REAL_RETURN
    assert reloaded.metrics.n_trades == REAL_TRADES
    assert reloaded.metrics.dsr_evaluated is True, "原本'已评估过'的状态不该被失败的这次翻成False"


def test_manual_backtest_endpoint_rejects_intraday_model_before_calling_backtest_service(env):
    '`/backtest` 端点对盘中/外部调仓模型必须在**调用回测服务之前**就拒绝'
    m = QuantModel(
        id="m_intraday", name="盘中模型", source="evolution",
        genome=Genome(strategy_id="intraday_news"),
        metrics=ModelMetrics(sharpe=REAL_SHARPE, total_return=REAL_RETURN,
                             n_trades=REAL_TRADES, dsr_evaluated=True),
    )
    ModelStore(str(env.dd)).save(m)

    r = env.client.post("/api/models/m_intraday/backtest")

    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert "日线" in detail, detail
    assert "无行情数据" not in detail, (
        f"detail 里出现了假回测服务的错误文案, 说明请求跑进了 evaluate_model,"
        f" 新判据没有在那之前拦下它: {detail}"
    )

    reloaded = ModelStore(str(env.dd)).get("m_intraday")
    assert reloaded.metrics.sharpe == REAL_SHARPE, "被拦下的请求不该动到模型的真实指标"
    assert reloaded.metrics.dsr_evaluated is True, "不该被判定成'评估过, 失败了'"
    assert reloaded.note in ("", None), "不该写入任何'回测失败'类 note"


def test_seed_backtest_keeps_old_metrics_on_failure(env, monkeypatch):
    '种子播种时的自动回测(/api/models/seed): 同一道闸, 失败不写回'
    from app.services.quant_models import evaluate_model, evaluation_failed
    m = QuantModel(id="m_seed", name="种子模型", source="seed",
                   genome=Genome(strategy_id="example_macd_golden"))
    assert m.metrics.dsr_evaluated is False
    from datetime import date, timedelta
    evaluate_model(m, backtest_service=_FailingBacktest(),
                   start=date.today() - timedelta(days=365), end=date.today(), n_trials=1)
    assert evaluation_failed(m) is True, "失败必须能被判定出来, 调用方才有依据不写回"


def test_remote_backtest_task_keeps_old_metrics_on_failure(env, monkeypatch):
    """remote task backtest: 同一道闸, 走 X-API-Key 白名单任务分发。"""
    import app.api.remote as remote_api
    m = _mk_evaluated_model("m_remote")
    ModelStore(str(env.dd)).save(m)

    monkeypatch.setattr(
        "app.backtest.strategy.StrategyBacktestService",
        lambda engine, se: _FailingBacktest())

    app = FastAPI()
    app.include_router(remote_api.router)
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=env.dd), db=None)
    app.state.strategy_engine = types.SimpleNamespace()
    client = TestClient(app)

    import os
    monkeypatch.setenv("REMOTE_API_KEY", "test-key-for-backtest-guard")
    r = client.post("/api/remote/task", params={"task": "backtest", "model_id": "m_remote"},
                    headers={"X-API-Key": os.environ["REMOTE_API_KEY"]})
    assert r.status_code == 422, r.text

    reloaded = ModelStore(str(env.dd)).get("m_remote")
    assert reloaded.metrics.sharpe == REAL_SHARPE
    assert reloaded.metrics.dsr_evaluated is True
