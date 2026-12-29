from __future__ import annotations

import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import models as models_api
from app.services.paper_account import PaperAccount


@pytest.fixture
def env(tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(models_api.router)
    app.state.repo = types.SimpleNamespace(
        store=types.SimpleNamespace(data_dir=tmp_path))
    prices: dict[str, float] = {}

    monkeypatch.setattr("app.services.price_lookup.last_close_prices",
                        lambda _repo, codes: {c: prices[c] for c in codes if c in prices})
    return TestClient(app), tmp_path, prices


def _make_model(data_dir, mid="m_ep", cap=100_000.0):
    """与 test_intraday_model_filter._model 同款构造(genome 需 strategy_id)。"""
    from app.services.quant_models import Genome, ModelMetrics, ModelStore, QuantModel
    m = QuantModel(id=mid, name="端点测试", source="test",
                   genome=Genome(strategy_id="example_ma_golden_cross", params={},
                                 max_positions=5, max_exposure_pct=0.8),
                   metrics=ModelMetrics(), initial_capital=cap)
    ModelStore(str(data_dir)).save(m)
    return m


def test_list_endpoint_feeds_latest_prices_into_live_metrics(env):
    """核心接线: 端点必须把持仓最新价喂进 live_metrics, 否则收益恒为假 0。"""
    client, dd, prices = env
    m = _make_model(dd)
    acc = PaperAccount(str(dd), initial_cash=m.initial_capital,
                       account_id=f"model_{m.id}")
    assert acc.buy("600000", 10.0, 1000)["status"] == "ok"
    prices["600000"] = 5.0

    r = client.get("/api/models")
    assert r.status_code == 200
    lm = next(x for x in r.json()["models"] if x["id"] == m.id)["live_metrics"]
    assert lm is not None and lm["has_live"] is True
    assert lm["total_return"] < -0.04, \
        f"端点没把现价喂进去 → 收益按成本价算成 {lm['total_return']}"
    assert lm["max_drawdown"] > 0.04, "持仓浮亏必须进回撤"
    assert lm["valuation_status"] == "priced"


def test_list_endpoint_marks_cost_fallback_when_price_missing(env):
    """取不到价时用成本价是保守做法, 但端点必须把这件事标出来。"""
    client, dd, prices = env
    m = _make_model(dd)
    acc = PaperAccount(str(dd), initial_cash=m.initial_capital,
                       account_id=f"model_{m.id}")
    acc.buy("600000", 10.0, 1000)


    lm = next(x for x in client.get("/api/models").json()["models"]
              if x["id"] == m.id)["live_metrics"]
    assert lm["valuation_status"] == "cost_fallback"
    assert "600000" in lm["missing_prices"]


def test_list_endpoint_survives_model_without_account(env):
    """没账户的模型不能让整个列表 500(批量取价那步要能容忍缺文件)。"""
    client, dd, _ = env
    m = _make_model(dd)
    r = client.get("/api/models")
    assert r.status_code == 200
    assert next(x for x in r.json()["models"] if x["id"] == m.id)["live_metrics"] is None
