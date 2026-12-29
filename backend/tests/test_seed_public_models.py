"""公开示例播种和旧策略标识隔离。"""
from pathlib import Path
from types import SimpleNamespace

import polars as pl
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.models import router
from app.services.quant_models import Genome, ModelMetrics, ModelStore, QuantModel, seed_models
from app.strategy.engine import StrategyEngine


def test_public_examples_seed_once_and_keep_existing_model(tmp_path):
    builtin = Path(__file__).resolve().parents[1] / "app" / "strategy" / "builtin"
    engine = StrategyEngine(lambda day: pl.DataFrame(), strategy_dirs=[builtin])
    store = ModelStore(tmp_path)
    legacy = QuantModel(
        id="m_imported", name="已导入模型", source="manual",
        genome=Genome(strategy_id="ma_golden_cross"),
        metrics=ModelMetrics(sharpe=1.25, dsr_evaluated=True))
    store.save(legacy)

    seeds = seed_models(store, engine)
    assert {model.genome.strategy_id for model in seeds} == {
        "example_ma_golden_cross", "example_macd_golden", "example_boll_breakout",
        "example_oversold_bounce", "example_close_above_ma20", "example_bullish_alignment",
    }
    assert all(model.name == engine.get(model.genome.strategy_id).meta["name"] for model in seeds)
    assert not engine.has(legacy.genome.strategy_id)
    assert store.get(legacy.id).metrics.sharpe == 1.25

    app = FastAPI()
    app.include_router(router)
    app.state.repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    app.state.strategy_engine = engine
    response = TestClient(app).post("/api/models/seed")
    assert response.status_code == 200
    assert response.json() == {"created": [], "count": 0, "note": "没有新的公开示例模型可创建"}
