"""Offline screening and simulated fills using synthetic market data."""
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import polars as pl
import pytest

from app.backtest.engine import BacktestEngine
from app.backtest.strategy import StrategyBacktestConfig, StrategyBacktestService
from app.strategy.engine import StrategyEngine


@pytest.mark.parametrize("strategy", [
    "example_boll_breakout", "example_bullish_alignment", "example_ma_golden_cross",
    "example_macd_golden", "example_oversold_bounce", "example_close_above_ma20",
])
def test_example_round_trip(strategy, monkeypatch):
    builtin = Path(__file__).resolve().parents[1] / "app" / "strategy" / "builtin"
    start = date(2024, 1, 8)
    dates = [start + timedelta(days=i) for i in range(5)]
    panel = pl.DataFrame({
        "date": dates, "symbol": ["600001.SH"] * 5, "name": ["DEMO"] * 5,
        "open": [9.8, 10., 10.1, 10.2, 10.3], "close": [10., 10.1, 10.2, 10.3, 10.4],
        "low": [9.7] * 5, "high": [10.5] * 5, "volume": [2000000] * 5,
        "rsi_14": [20.] + [65.] * 4, "ma5": [10.] + [8.] * 4, "ma10": [9.9] * 5,
        "ma20": [9.8, 10.1, 10.3, None, 10.5], "ma60": [9.7] * 5, "change_pct": [1.] * 5,
        **{key: [True, False, False, False, False] for key in
           ("signal_boll_breakout_upper", "signal_ma_golden_5_20", "signal_macd_golden")},
        **{key: [False, False, True, False, False] for key in
           ("signal_boll_breakdown_lower", "signal_ma_dead_5_20", "signal_macd_dead",
            "signal_ma20_breakdown")},
    })
    engine = StrategyEngine(lambda d: panel.filter(pl.col("date") == d), strategy_dirs=[builtin])
    assert engine.run(strategy, start).total == 1
    assert engine.run(strategy, dates[1]).total == 0
    repo = SimpleNamespace(get_index_daily=lambda *a, **kw: pl.DataFrame())
    matcher = BacktestEngine(repo)
    monkeypatch.setattr(matcher, "load_panel", lambda *a, **kw: panel)
    result = StrategyBacktestService(matcher, engine).run(
        StrategyBacktestConfig(strategy, None, start, dates[-1]))
    assert not result.error, result.error
    assert result.trades and len(result.equity_curve) == len(dates)
    assert result.trades[0]["symbol"] == "600001.SH"


def test_displayed_examples_have_strategy_details(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api import screener, strategy

    builtin = Path(__file__).resolve().parents[1] / "app" / "strategy" / "builtin"
    app = FastAPI()
    app.include_router(screener.router)
    app.include_router(strategy.router)
    app.state.repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    engine = StrategyEngine(lambda _: pl.DataFrame(), strategy_dirs=[builtin])
    app.state.strategy_engine = engine
    client = TestClient(app)
    presets = client.get("/api/screener/strategies").json()["presets"]
    assert len(presets) == 6
    assert {p["id"] for p in presets} == {s["id"] for s in engine.list_strategies()}
    for p in presets:
        response = client.get(f"/api/strategies/{p['id']}")
        assert response.status_code == 200
        assert response.json()["name"] == p["name"]
